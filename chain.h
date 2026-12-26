#ifndef DE25_CHAIN_H
#define DE25_CHAIN_H

#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>

#define FPGA_ID 0x4362c0ddu
#define ARM_ID  0x4ba06477u

/* Board topology in TDI order: optional ARM TAP, then FPGA. Operations
   address the FPGA, leaving any upstream ARM TAP in BYPASS. */
struct chain {
    struct jtag *tap;
    bool arm;
};

struct scan {
    uint64_t data;          /* replaced with the captured value */
    unsigned pause;         /* additional Run-Test/Idle clocks */
};

#define KEEP_IR (-1)
int chain_probe(struct chain *c, unsigned retry_ms);
int chain_clock(struct chain *c, unsigned mhz);
int chain_exchange(struct chain *c, int opcode, unsigned idle,
                   unsigned width, unsigned clocks, struct scan *scans, size_t n);
int chain_stream(struct chain *c, const uint8_t *bytes, size_t size, bool last, unsigned idle);

#endif
