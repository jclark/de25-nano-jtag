#ifndef DE25_MPSSE_H
#define DE25_MPSSE_H

#include <stdbool.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>

struct usb;

/* Commands accumulate until run. Captured bits are packed LSB first into
   the supplied words, which must remain live until then. NULL is write-only. */
struct mpsse {
    struct usb *usb;
    const volatile sig_atomic_t *cancel;
    bool desynced;
    uint8_t tx[32768 + 32];
    size_t used, expected, count;
    struct {
        uint64_t *word;
        uint8_t *bytes;
        unsigned offset, width;
    } reads[512];
};

int mpsse_start(struct mpsse *m, struct usb *u);
int mpsse_stop(struct mpsse *m);
int mpsse_clock(struct mpsse *m, unsigned mhz);
int mpsse_tms(struct mpsse *m, unsigned n, uint8_t pattern, bool tdi,
              uint64_t *result, unsigned offset);
int mpsse_bits(struct mpsse *m, unsigned n, uint64_t value, uint64_t *result);
int mpsse_bytes(struct mpsse *m, const uint8_t *tx, uint8_t *rx, size_t size);
int mpsse_run(struct mpsse *m);

#endif
