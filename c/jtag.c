#include "jtag.h"
#include "mpsse.h"
#include "common.h"

/* Patterns are in clock order starting at the least significant bit. */
static int enter_shift(struct jtag *j, enum reg reg)
{
    return reg == JTAG_IR ? mpsse_tms(j->engine, 4, 3, false, NULL, 0)
                          : mpsse_tms(j->engine, 3, 1, false, NULL, 0);
}

int jtag_scan(struct jtag *j, enum reg reg, unsigned width, uint64_t tx, uint64_t *rx)
{
    if (!width || width > 64 || j->count == COUNT(j->scans) || !rx)
        return fail("invalid JTAG scan or batch full");
    TRY(enter_shift(j, reg));
    TRY(mpsse_bits(j->engine, width - 1, tx, rx));
    /* Shift the last bit on the transition to Exit1, then Update, Idle. */
    TRY(mpsse_tms(j->engine, 3, 3, (tx >> (width - 1)) & 1, rx, width - 1));
    j->scans[j->count].word = rx;
    j->scans[j->count++].width = width;
    return 0;
}

int jtag_idle(struct jtag *j, unsigned clocks)
{
    while (clocks) {
        unsigned n = clocks > 6 ? 6 : clocks;
        TRY(mpsse_tms(j->engine, n, 0, false, NULL, 0));
        clocks -= n;
    }
    return 0;
}

int jtag_run(struct jtag *j)
{
    size_t count = j->count;
    j->count = 0;
    TRY(mpsse_run(j->engine));
    /* Discard the TDO samples taken in Exit1 and Update. */
    for (size_t i = 0; i < count; ++i)
        *j->scans[i].word &= UINT64_MAX >> (64 - j->scans[i].width);
    return 0;
}

int jtag_probe(struct jtag *j, const uint8_t tx[16], uint8_t rx[16])
{
    /* Reproduce the discovery waveform, including two discarded TMS reads.
       Reset selects IDCODE. Return to reset and then idle after the marker. */
    uint64_t discard;
    TRY(mpsse_tms(j->engine, 6, 0x3f, true, &discard, 0));
    TRY(mpsse_tms(j->engine, 6, 0x0b, true, &discard, 0));
    TRY(mpsse_bytes(j->engine, tx, rx, 16));
    TRY(mpsse_tms(j->engine, 6, 0x3f, true, NULL, 0));
    TRY(mpsse_tms(j->engine, 1, 0, false, NULL, 0));
    return jtag_run(j);
}

int jtag_stream(struct jtag *j, const uint8_t *data, size_t size,
                unsigned tail_bits, uint8_t tail, unsigned idle)
{
    if (!tail_bits || tail_bits > 8)
        return fail("invalid JTAG stream tail");
    TRY(enter_shift(j, JTAG_DR));
    /* Stay in Shift-DR across USB writes. No readback for image data. */
    while (size) {
        size_t n = size > 32768 ? 32768 : size;
        TRY(mpsse_bytes(j->engine, data, NULL, n));
        TRY(jtag_run(j));
        data += n;
        size -= n;
    }
    TRY(mpsse_bits(j->engine, tail_bits - 1, tail, NULL));
    TRY(mpsse_tms(j->engine, 3, 3, (tail >> (tail_bits - 1)) & 1, NULL, 0));
    TRY(jtag_idle(j, idle));
    return jtag_run(j);
}

int jtag_clock(struct jtag *j, unsigned mhz)
{
    return mpsse_clock(j->engine, mhz);
}
