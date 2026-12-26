#ifndef DE25_JTAG_H
#define DE25_JTAG_H

#include <stdint.h>
#include <stddef.h>

struct mpsse;
struct jtag {
    struct mpsse *engine;
    struct {
        uint64_t *word;
        unsigned width;
    } scans[129];
    size_t count;
};

enum reg { JTAG_IR, JTAG_DR };

/* All queued scans start and end in Run-Test/Idle. Capture storage must
   survive through jtag_run. A failed batch terminates the session. */
int jtag_scan(struct jtag *j, enum reg reg, unsigned width, uint64_t tx, uint64_t *rx);
int jtag_idle(struct jtag *j, unsigned clocks);
int jtag_run(struct jtag *j);
int jtag_probe(struct jtag *j, const uint8_t tx[16], uint8_t rx[16]);
int jtag_stream(struct jtag *j, const uint8_t *data, size_t size,
                unsigned tail_bits, uint8_t tail, unsigned idle);
int jtag_clock(struct jtag *j, unsigned mhz);

#endif
