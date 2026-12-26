#include "agilex.h"
#include "chain.h"
#include "common.h"

#include <stdlib.h>
#include <string.h>
#include <sys/random.h>

/* FPGA instructions. Short transactions on this adapter clock 39 bits
   regardless of the active chain and register width. */
enum { PROGRAM = 0x002, PREPARE = 0x017, COMMAND = 0x201, RESPONSE = 0x202, FLOW = 0x208 };
enum { IDLE = 7, CLOCKS = 39, POLLS = 128 };

static int submit(struct chain *c, uint64_t first, uint64_t last)
{
    /* A leading zero, one or two command words, then two acknowledgement
       scans. Only the response register reliably indicates acceptance. */
    struct scan scans[5] = {0};
    size_t n = 0;
    scans[n++].pause = IDLE;
    if (first)
        scans[n++].data = first;
    scans[n++] = (struct scan){last, IDLE};
    return chain_exchange(c, COMMAND, IDLE, 34, CLOCKS, scans, n + 2);
}

static int bad_reply(const char *reason, const uint32_t *words, size_t count)
{
    fprintf(stderr, "%s (%zu words)", reason, count);
    for (size_t i = 0; i < count; ++i)
        fprintf(stderr, " %08x", words[i]);
    fputc('\n', stderr);
    return -1;
}

static int receive(struct chain *c, uint32_t *words, size_t count, bool boot)
{
    int64_t deadline = now_ms() + 3000;
    size_t used = 0;
    uint64_t last = 0;
    for (unsigned batch = 0; batch < (boot ? 128u : 4u); ++batch) {
        /* Command 5 can remove ARM while polling. Do not load another
           instruction using a potentially obsolete chain length. */
        struct scan polls[POLLS] = {0};
        int op = boot && batch ? KEEP_IR : RESPONSE;
        TRY(chain_exchange(c, op, IDLE, 34, CLOCKS, polls, POLLS));
        for (size_t i = 0; i < POLLS; ++i) {
            uint64_t v = polls[i].data;
            last = v;
            if (!(v & 1))
                continue;
            if (used == count)
                return bad_reply("SDM reply too long", words, used);
            words[used++] = v >> 2;
            if (v & 2) {
                if (used != count)
                    return bad_reply("short SDM reply", words, used);
                return 0;
            }
        }
        if (now_ms() >= deadline)
            break;
    }
    return fail("SDM timeout after %zu reply words, last scan %#llx",
                used, (unsigned long long)last);
}

static int sync_mailbox(struct chain *c, bool boot)
{
    uint32_t token, echo[2];
    if (getrandom(&token, sizeof(token), 0) != sizeof(token))
        return fail("cannot generate SDM SYNC token");
    TRY(submit(c, 0x1f0001001, 0x200000000 | token));
    TRY(receive(c, echo, COUNT(echo), boot));
    if (echo[0] != 0xf0001000 || echo[1] != token)
        return fail("SDM SYNC echo mismatch");
    return 0;
}

static int config_status(struct chain *c, struct config_status *status, bool boot)
{
    TRY(submit(c, 0, 0x200000004));
    TRY(receive(c, status->words, COUNT(status->words), boot));
    if (status->words[0] != 0x6000)
        return bad_reply("invalid CONFIG_STATUS", status->words, COUNT(status->words));
    return 0;
}

int agilex_status(struct chain *c, struct config_status *status)
{
    if (!c->arm)
        return fail("standalone status requires the ARM + FPGA chain");
    /* An interrupted session can leave a complete old SYNC response. */
    struct scan drain[32] = {0};
    TRY(chain_exchange(c, RESPONSE, IDLE, 34, CLOCKS, drain, COUNT(drain)));
    unsigned valid = 0;
    for (size_t i = 0; i < COUNT(drain); ++i) {
        uint64_t v = drain[i].data;
        if (!(v & 1))
            continue;
        if (valid >= 2 || (valid == 0 ? v != 0x3c0004001 : !(v & 2)))
            return fail("unexpected pending SDM reply");
        valid++;
    }
    if (valid == 1)
        return fail("incomplete pending SDM reply");
    TRY(sync_mailbox(c, false));
    return config_status(c, status, false);
}

int agilex_request_config(struct chain *c)
{
    /* The semantics of IR 017 and this initial pair remain undocumented. */
    for (int i = 0; i < 2; ++i) {
        struct scan s = {0};
        TRY(chain_exchange(c, PREPARE, IDLE, 32, CLOCKS, &s, 1));
    }
    TRY(submit(c, 0x300000000, 0x200000000));
    struct scan drain[POLLS] = {0};
    TRY(chain_exchange(c, RESPONSE, IDLE, 34, CLOCKS, drain, POLLS));
    TRY(sync_mailbox(c, true));

    uint32_t response;
    TRY(submit(c, 0, 0x200000005));
    TRY(receive(c, &response, 1, true));
    if (response)
        return fail("configuration request rejected (%#x)", response);
    return chain_probe(c, 3000);
}

int agilex_flow(struct chain *c, bool first, uint64_t *offset, bool *busy)
{
    int64_t deadline = now_ms() + 3000;
    uint64_t last = 0;
    for (int i = 0; i < 512; ++i) {
        /* JAM repeats 7 at startup. After a block only a busy reply
           with bits 36..32 clear calls for a 1 on the next scan. */
        struct scan scan = {.data = first ? 7 : (i && !(last >> 32))};
        TRY(chain_exchange(c, FLOW, IDLE, 37, CLOCKS, &scan, 1));
        last = scan.data;
        if (scan.data & 2)
            return fail("configuration flow error %#llx", (unsigned long long)scan.data);
        if (!(scan.data & 1)) {
            *offset = scan.data & 0xfffffffc;  /* word count in bits 31..2, in bytes */
            *busy = i != 0;
            return 0;
        }
        if (now_ms() >= deadline)
            break;
    }
    return fail("configuration busy timeout, last flow %#llx", (unsigned long long)last);
}

int agilex_program(struct chain *c, const uint8_t *data, size_t size, bool extra)
{
    static const uint8_t prefix[] = {0xff, 0xff, 0xff, 0xff, 0, 0x2a, 0x7e, 0xa1};
    /* Validate Capture-IR before sending a single byte of the image. */
    TRY(chain_exchange(c, PROGRAM, IDLE, 1, CLOCKS, NULL, 0));
    if (size > SIZE_MAX - sizeof(prefix))
        return fail("program block too large");
    uint8_t *block = malloc(sizeof(prefix) + size);
    if (!block)
        return fail("program block allocation failed");
    memcpy(block, prefix, sizeof(prefix));
    memcpy(block + sizeof(prefix), data, size);
    int rc = chain_stream(c, block, sizeof(prefix) + size, extra, IDLE);
    free(block);
    return rc;
}

int agilex_finish(struct chain *c, struct config_status *status, bool require_init)
{
    /* FPGA-first may still be initializing once the last byte has been
       accepted. Only repeat the status query, never the image transfer. */
    const uint32_t config = 0x10000000, nstatus = 1u << 31;
    const uint32_t conf_done = 1u, init_done = 2u, seu_error = 1u << 3;
    int64_t deadline = now_ms() + 3000;
    for (;;) {
        TRY(config_status(c, status, true));
        const uint32_t *w = status->words;
        if ((w[1] && w[1] != config) || !(w[3] & nstatus) || (w[4] & seu_error))
            return bad_reply("failed CONFIG_STATUS", w, COUNT(status->words));
        if ((w[4] & conf_done) && (!require_init || (w[4] & init_done)))
            return 0;
        if (!require_init || now_ms() >= deadline)
            return bad_reply("incomplete CONFIG_STATUS", w, COUNT(status->words));
        struct timespec delay = {.tv_nsec = 10000000};
        nanosleep(&delay, NULL);
    }
}
