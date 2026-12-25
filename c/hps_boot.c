#include "hps_boot.h"
#include "agilex.h"
#include "chain.h"
#include "common.h"

enum { MIN_BLOCK = 4096, MAX_BLOCK = 512 * 1024 };

static int transfer(struct chain *c, const struct image *image, unsigned mhz,
                    struct config_status *status)
{
    uint64_t accepted;
    bool busy;
    TRY(agilex_flow(c, true, &accepted, &busy));
    if (accepted)
        return fail("nonzero initial configuration offset");

    size_t offset = 0, block = MIN_BLOCK;
    unsigned stalls = 0;
    /* At 1 MHz even a single pass over 16 MiB takes 134 seconds. Allow
       retransmissions while keeping the existing limit for small images. */
    int64_t wire_ms = ((int64_t)image->size * 8 + mhz * 1000 - 1) / (mhz * 1000);
    int64_t deadline = now_ms() + (wire_ms > 40000 ? 3 * wire_ms : 120000);
    while (offset < image->size) {
        size_t end = offset + block;
        if (end > image->size)
            end = image->size;
        bool extra = end < image->size && (image->data[end] & 1);
        TRY(agilex_program(c, image->data + offset, end - offset, extra));
        TRY(agilex_flow(c, false, &accepted, &busy));

        /* The SDM returns an absolute offset. It can accept a prefix of
           a block, even when the next offset is not page aligned. */
        if (accepted < offset || accepted > end)
            return fail("SDM offset %#llx outside %#zx..%#zx",
                        (unsigned long long)accepted, offset, end);
        stalls = accepted == offset ? stalls + 1 : 0;
        if (stalls >= 8 || now_ms() >= deadline)
            return fail("HPS transfer stalled at %#zx", offset);
        if (busy || stalls) {
            if (block > MIN_BLOCK)
                block /= 2;
        } else if (block < MAX_BLOCK) {
            block *= 2;
        }
        offset = (size_t)accepted;
    }
    return agilex_finish(c, status, image->order == FPGA_FIRST);
}

int hps_boot(struct chain *c, const struct image *image, unsigned mhz,
             struct config_status *status)
{
    if (mhz != 1 && mhz != 15)
        return fail("unsupported transfer clock");
    TRY(agilex_request_config(c));
    if (mhz == 1)
        return transfer(c, image, mhz, status);

    /* Keep discovery, command 5 and rediscovery at 1 MHz. */
    TRY(chain_clock(c, mhz));
    int rc = transfer(c, image, mhz, status);
    TRY(chain_clock(c, 1));
    return rc;
}
