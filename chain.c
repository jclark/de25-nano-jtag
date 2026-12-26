#include "chain.h"
#include "jtag.h"
#include "common.h"

#include <errno.h>
#include <string.h>

int chain_probe(struct chain *c, unsigned retry_ms)
{
    static const uint8_t marker[16] = {
        0xff, 0xc0, 0xec, 0x0f, 0xff, 0xff, 0xff, 0xff,
        0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff
    };
    uint8_t rx[16];
    int64_t end = now_ms() + retry_ms;
    do {
        if (retry_ms) {
            struct timespec wait = { .tv_nsec = 50000000 };
            while (nanosleep(&wait, &wait) < 0)
                if (errno != EINTR)
                    return fail("chain rescan delay failed");
        }
        TRY(jtag_probe(c->tap, marker, rx));
        bool arm = le32(rx + 4) == ARM_ID;
        size_t delay = arm ? 8 : 4;
        if (le32(rx) == FPGA_ID && !memcmp(rx + delay, marker, sizeof(rx) - delay)) {
            c->arm = arm;
            return 0;
        }
    } while (now_ms() < end);
    return fail("unknown JTAG chain or marker delay (%08x %08x)", le32(rx), le32(rx + 4));
}

int chain_clock(struct chain *c, unsigned mhz)
{
    return jtag_clock(c->tap, mhz);
}

int chain_exchange(struct chain *c, int opcode, unsigned idle,
                   unsigned width, unsigned clocks, struct scan *scans, size_t n)
{
    uint64_t ir = 0;
    if (opcode < KEEP_IR || opcode >= 1024 || !width || width > 64 ||
        clocks > 64 || clocks < width + c->arm)
        return fail("invalid FPGA scan");
    uint64_t mask = UINT64_MAX >> (64 - width);
    for (size_t i = 0; i < n; ++i)
        if (scans[i].data & ~mask)
            return fail("value exceeds FPGA register width");
    if (opcode != KEEP_IR) {
        unsigned instruction = (unsigned)opcode | (c->arm ? 0xf << 10 : 0);
        TRY(jtag_scan(c->tap, JTAG_IR, c->arm ? 14 : 10, instruction, &ir));
        TRY(jtag_idle(c->tap, idle));
    }

    /* Extra clocks precede the FPGA input and the bypass bit follows it.
       The FPGA is nearest TDO, so its output always starts at bit zero. */
    unsigned pad = clocks - width - c->arm;
    for (size_t i = 0; i < n; ++i) {
        TRY(jtag_scan(c->tap, JTAG_DR, clocks, scans[i].data << pad, &scans[i].data));
        TRY(jtag_idle(c->tap, scans[i].pause));
    }
    if (n)
        TRY(jtag_idle(c->tap, idle));
    TRY(jtag_run(c->tap));
    if (opcode != KEEP_IR && ir != (c->arm ? 0x401u : 1u))
        return fail("unexpected Capture-IR %#llx for instruction %#x",
                    (unsigned long long)ir, opcode);
    for (size_t i = 0; i < n; ++i)
        scans[i].data &= mask;
    return 0;
}

int chain_stream(struct chain *c, const uint8_t *bytes, size_t size, bool last, unsigned idle)
{
    /* The optional second tail bit is zero for ARM BYPASS. */
    return jtag_stream(c->tap, bytes, size, 1 + c->arm, last, idle);
}
