#include "hps_boot.h"
#include "agilex.h"
#include "chain.h"
#include "common.h"

#include <fcntl.h>
#include <unistd.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

enum { MIN_BLOCK = 4096, MAX_BLOCK = 512 * 1024, MAX_IMAGE = 16 * 1024 * 1024 };

/* Validate the converter's HPS-first layout before opening the cable.
   These checks cannot establish board compatibility or authenticity. */
static int check_layout(const struct image *image)
{
    static const char names[][5] = {"CMF", "HPIO", "HPS"};
    size_t pos = 0;
    for (size_t i = 0; i < COUNT(names); ++i) {
        size_t hdr = i ? pos : 0x400;
        if (hdr + 16 > image->size)
            return fail("short HPS RBF header at %#zx", hdr);
        const uint8_t *p = image->data + hdr;
        uint32_t n = le32(p + 8);
        if (le32(p) != 0x97566593 || memcmp(p + 12, names[i], 4) ||
            !n || n % 4096 || n > image->size - pos || (!i && n > 512 * 1024))
            return fail("invalid %.4s section at %#zx", names[i], hdr);
        pos += n;
    }
    if (pos != image->size)
        return fail("trailing HPS RBF data");
    return 0;
}

int hps_read_image(struct image *image, const char *path)
{
    struct stat st;
    /* A nonblocking open also lets us reject a FIFO with no writer. */
    int fd = open(path, O_RDONLY | O_NONBLOCK | O_NOCTTY);
    if (fd < 0) {
        perror(path);
        return -1;
    }
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) ||
        st.st_size <= 0 || st.st_size > MAX_IMAGE) {
        close(fd);
        return fail("expected a regular HPS RBF of at most 16 MiB");
    }
    FILE *file = fdopen(fd, "rb");
    if (!file) {
        perror(path);
        close(fd);
        return -1;
    }
    image->size = (size_t)st.st_size;
    image->data = malloc(image->size);
    if (!image->data || fread(image->data, 1, image->size, file) != image->size ||
        fgetc(file) != EOF || ferror(file)) {
        fclose(file);
        return fail("cannot read complete HPS RBF");
    }
    fclose(file);
    return check_layout(image);
}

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
    return agilex_finish(c, status);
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
