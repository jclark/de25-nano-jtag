#include "mpsse.h"
#include "ftdi.h"
#include "common.h"
#include <string.h>

/* Negative edge out, positive edge in, low bit first. */
enum { BYTES = 0x19, BITS = 0x1b, READ = 0x20, TMS = 0x4b, SEND_NOW = 0x87 };

static int send(struct mpsse *m, const uint8_t *data, size_t size)
{
    if (m->desynced)
        return -1;
    if (ftdi_write(m->usb, data, size) < 0) {
        m->desynced = true;
        return -1;
    }
    return 0;
}

static int sync_engine(struct usb *u)
{
    TRY(ftdi_enable_mpsse(u));
    static const uint8_t sync[] = {0x84, 0xaa};
    uint8_t reply[2];
    TRY(ftdi_write(u, sync, sizeof(sync)));
    TRY(ftdi_read(u, reply, sizeof(reply)));
    if (reply[0] != 0xfa || reply[1] != 0xaa)
        return fail("MPSSE sync failed");

    return 0;
}

int mpsse_start(struct mpsse *m, struct usb *u)
{
    m->usb = u;
    m->desynced = false;
    m->used = m->expected = m->count = 0;
    TRY(sync_engine(u));
    /* Disable adaptive, divide-by-5 and three-phase clocking. Enable the
       DE25-Nano mux, set 1 MHz and disable internal loopback. */
    static const uint8_t init[] = {0x97, 0x8a, 0x8d, 0x80, 0xba, 0x5b,
                                   0x86, 29, 0, 0x85};
    if (send(m, init, sizeof(init)) < 0) {
        mpsse_stop(m);
        return -1;
    }
    return 0;
}

int mpsse_stop(struct mpsse *m)
{
    if (m->desynced) {
        /* A short write can leave the adapter waiting for more payload.
           Reset just channel A through control transfers and require a
           fresh sync before issuing any further MPSSE commands. */
        TRY(sync_engine(m->usb));
        static const uint8_t recover[] = {0x8a, 0x86, 29, 0, 0x85, 0x80, 0x6a, 0x9b};
        return ftdi_write(m->usb, recover, sizeof(recover));
    }
    static const uint8_t disable[] = {0x80, 0x6a, 0x9b};
    return ftdi_write(m->usb, disable, sizeof(disable));
}

int mpsse_clock(struct mpsse *m, unsigned mhz)
{
    if (m->used || !mhz || 30 % mhz)
        return fail("invalid MPSSE clock change");
    /* 60 MHz / (2 * (divisor + 1)). */
    uint8_t cmd[] = {0x86, 30 / mhz - 1, 0};
    return send(m, cmd, sizeof(cmd));
}

static int capture(struct mpsse *m, uint64_t *word, unsigned offset, unsigned width)
{
    if (!word)
        return 0;
    if (m->count == COUNT(m->reads) || offset >= 64)
        return fail("MPSSE capture limit exceeded");
    m->reads[m->count].word = word;
    m->reads[m->count].bytes = NULL;
    m->reads[m->count].offset = offset;
    m->reads[m->count].width = width;
    m->count++;
    m->expected += (width + 7) / 8;
    return 0;
}

static int emit(struct mpsse *m, uint8_t op, uint8_t a, uint8_t b,
                const uint8_t *data, size_t size)
{
    /* Reserve a final byte for SEND_NOW. */
    if (size + 4 > sizeof(m->tx) - m->used)
        return fail("MPSSE command buffer full");
    m->tx[m->used++] = op;
    m->tx[m->used++] = a;
    m->tx[m->used++] = b;
    if (size) {
        memcpy(m->tx + m->used, data, size);
        m->used += size;
    }
    return 0;
}

int mpsse_tms(struct mpsse *m, unsigned n, uint8_t pattern, bool tdi,
              uint64_t *result, unsigned offset)
{
    if (n < 1 || n > 7 || pattern >= (1u << n))
        return fail("invalid TMS sequence");
    TRY(capture(m, result, offset, n));
    return emit(m, TMS | (result ? READ : 0), n - 1, pattern | (tdi << 7), NULL, 0);
}

int mpsse_bits(struct mpsse *m, unsigned n, uint64_t value, uint64_t *result)
{
    if (n > 64)
        return fail("MPSSE word too long");
    unsigned bytes = n / 8, bits = n % 8;
    uint8_t read = result ? READ : 0;
    if (bytes) {
        uint8_t payload[8];
        for (unsigned i = 0; i < bytes; i++) {
            payload[i] = value;
            value >>= 8;
        }
        TRY(capture(m, result, 0, bytes * 8));
        TRY(emit(m, BYTES | read, bytes - 1, 0, payload, bytes));
    }
    if (bits) {
        TRY(capture(m, result, 8 * bytes, bits));
        TRY(emit(m, BITS | read, bits - 1, value, NULL, 0));
    }
    return 0;
}

int mpsse_bytes(struct mpsse *m, const uint8_t *tx, uint8_t *rx, size_t size)
{
    if (!size || size > 32768)
        return fail("invalid bulk shift size");
    if (rx) {
        if (m->count == COUNT(m->reads))
            return fail("MPSSE capture limit exceeded");
        m->reads[m->count].bytes = rx;
        m->reads[m->count++].width = 8 * size;
        m->expected += size;
    }
    return emit(m, BYTES | (rx ? READ : 0), size - 1, (size - 1) >> 8, tx, size);
}

int mpsse_run(struct mpsse *m)
{
    uint8_t rx[1024];
    /* Consume the batch even on failure. Never replay a partially sent
       command, and allow the caller to restore the clock on the way out. */
    size_t used = m->used, expected = m->expected, count = m->count;
    m->used = m->expected = m->count = 0;
    if (m->cancel && *m->cancel)
        return fail("JTAG interrupted");
    if (expected > sizeof(rx))
        return fail("MPSSE reply buffer full");
    if (expected)
        m->tx[used++] = SEND_NOW;
    TRY(send(m, m->tx, used));
    TRY(ftdi_read(m->usb, rx, expected));

    size_t pos = 0;
    for (size_t i = 0; i < count; ++i) {
        unsigned width = m->reads[i].width;
        if (m->reads[i].bytes) {
            memcpy(m->reads[i].bytes, rx + pos, width / 8);
            pos += width / 8;
            continue;
        }
        unsigned offset = m->reads[i].offset;
        uint64_t value = 0;
        for (unsigned bit = 0; bit < width; bit += 8)
            value |= (uint64_t)rx[pos++] << bit;
        /* MPSSE returns partial bytes left aligned. */
        if (width < 8)
            value >>= 8 - width;
        if (!offset)
            *m->reads[i].word = value;
        else
            *m->reads[i].word |= value << offset;
    }
    return 0;
}
