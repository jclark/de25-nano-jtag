#include "image.h"
#include "common.h"

#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

enum {
    SLOT = 512 * 1024, FLASH_BODY = 4 * SLOT, FLASH_SIZE = 16 * 1024 * 1024,
    MAX_INPUT = FLASH_SIZE + 4096  /* room for the JIC wrapper */
};

static int read_all(struct image *image, FILE *in)
{
    /* Require EOF even on a pipe. Do not start configuring while an
       upstream process is still producing or decompressing the image. */
    image->data = malloc(MAX_INPUT + 1);
    if (!image->data)
        return fail("cannot allocate image buffer");
    image->size = fread(image->data, 1, MAX_INPUT + 1, in);
    if (ferror(in))
        return fail("error reading image");
    if (!image->size || image->size > MAX_INPUT)
        return fail("empty or oversized image");
    return 0;
}

static int read_file(struct image *image, const char *path)
{
    if (!strcmp(path, "-"))
        return read_all(image, stdin);
    int fd = open(path, O_RDONLY | O_NONBLOCK | O_NOCTTY);
    if (fd < 0) {
        perror(path);
        return -1;
    }
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size <= 0 || st.st_size > MAX_INPUT) {
        close(fd);
        return fail("expected a nonempty regular image file or - for stdin");
    }
    FILE *file = fdopen(fd, "rb");
    if (!file) {
        perror(path);
        close(fd);
        return -1;
    }
    int rc = read_all(image, file);
    fclose(file);
    if (!rc && image->size != (size_t)st.st_size)
        return fail("image size changed while reading");
    return rc;
}

static unsigned le16(const uint8_t *p)
{
    return p[0] | (unsigned)p[1] << 8;
}

static void reverse_bits(uint8_t *data, size_t size)
{
    for (size_t i = 0; i < size; ++i) {
        uint8_t v = data[i];
        v = (v & 0x55) << 1 | (v >> 1 & 0x55);
        v = (v & 0x33) << 2 | (v >> 2 & 0x33);
        data[i] = v << 4 | v >> 4;
    }
}

/* The three device strings occur in release, Terasic and Quartus
   readback files respectively. Only the single MT25QU128 layout fits. */
static bool known_device(const uint8_t *p, size_t n)
{
    static const char *const devices[] = {"A5EB013BB23BCS", "A5EB013BB23B", "A5EA013BB23B"};
    for (size_t i = 0; i < COUNT(devices); ++i)
        if (n == strlen(devices[i]) + 1 && !memcmp(p, devices[i], n))
            return true;
    return false;
}

static int unpack_jic(struct image *image)
{
    uint8_t *data = image->data;
    size_t size = image->size;
    if (size < 12 || le32(data + 4) || le32(data + 8) != 8)
        return fail("unsupported JIC header");

    unsigned tags[8];
    bool device = false, flash = false;
    uint8_t *payload = NULL;
    size_t pos = 12;
    for (size_t i = 0; i < COUNT(tags); ++i) {
        if (size - pos < 6)
            return fail("truncated JIC field header");
        unsigned tag = le16(data + pos);
        size_t n = le32(data + pos + 2);
        pos += 6;
        if (n > size - pos)
            return fail("truncated JIC field %u", tag);
        for (size_t j = 0; j < i; ++j)
            if (tag == tags[j])
                return fail("duplicate JIC field %u", tag);
        tags[i] = tag;
        uint8_t *p = data + pos;
        if (tag == 2)
            device = known_device(p, n);
        if (tag == 27)
            flash = n == sizeof("MT25QU128") && !memcmp(p, "MT25QU128", n);
        if (tag == 28) {
            if (n != FLASH_SIZE + 12 || le16(p) || le32(p + 2) ||
                le32(p + 6) != FLASH_SIZE * 8 || le16(p + 10) != 1)
                return fail("unsupported JIC flash range");
            payload = p + 12;
        }
        pos += n;
    }
    if (pos != size || !device || !flash || !payload)
        return fail("expected a single DE25-Nano MT25QU128 JIC");
    memmove(data, payload, FLASH_SIZE);
    image->size = FLASH_SIZE;
    reverse_bits(data, image->size);
    return 0;
}

static bool erased(const uint8_t *p, size_t n)
{
    for (size_t i = 0; i < n; ++i)
        if (p[i] != 0xff)
            return false;
    return true;
}

static int section(const struct image *image, size_t *pos, const char *name)
{
    /* The CMF length includes the 1024 bytes preceding its header. */
    size_t hdr = *pos ? *pos : 0x400;
    if (hdr + 16 > image->size)
        return fail("missing %.4s section at %#zx", name, hdr);
    const uint8_t *p = image->data + hdr;
    size_t n = le32(p + 8);
    if (le32(p) != 0x97566593 || memcmp(p + 12, name, 4) ||
        !n || n % 4096 || n > image->size - *pos || (!*pos && n > SLOT))
        return fail("invalid %.4s section at %#zx", name, hdr);
    *pos += n;
    return 0;
}

static int normalize(struct image *image)
{
    uint8_t *data = image->data;
    bool jic = image->size >= 4 && !memcmp(data, "JIC\0", 4);
    if (jic)
        TRY(unpack_jic(image));
    else if (image->size > FLASH_SIZE)
        return fail("expected a regular image of at most 16 MiB or a JIC");
    else if (image->size >= 4 && !memcmp(data, "SOF\0", 4))
        return fail("SOF is unsupported, supply a bootable RBF, RPD or JIC");
    else if ((image->size >= 2 && !memcmp(data, "\x1f\x8b", 2)) ||
             (image->size >= 6 && !memcmp(data, "\xfd""7zXZ\0", 6)))
        return fail("compressed input or SOF, decompress externally or supply a bootable RBF");

    /* RPD exports can have either bit order. Only accept a reversed
       image after validating the entire flash structure below. */
    bool reversed = !jic && image->size >= 0x404 &&
                    !memcmp(data + 0x400, "\xc9\xa6\x6a\xe9", 4);
    if (reversed)
        reverse_bits(data, image->size);
    size_t cmf = 0;
    TRY(section(image, &cmf, "CMF"));
    bool flash = jic || reversed || (image->size > FLASH_BODY &&
                                     le32(data + cmf) != 0x97566593);
    size_t body = flash ? FLASH_BODY : cmf;
    if (flash) {
        if (image->size <= FLASH_BODY || !erased(data + cmf, SLOT - cmf))
            return fail("invalid flash CMF padding");
        for (size_t i = SLOT; i < FLASH_BODY; i += SLOT)
            if (memcmp(data, data + i, SLOT))
                return fail("inconsistent flash CMF copies");
    }

    size_t pos = body;
    if (image->size - pos >= 16 && !memcmp(data + pos + 12, "IO\0\0", 4)) {
        image->order = FPGA_FIRST;
        TRY(section(image, &pos, "IO\0"));
        if (image->size - pos >= 16 && !memcmp(data + pos + 12, "CORE", 4))
            return fail("core-only image has no HPS boot section");
        TRY(section(image, &pos, "HPS"));
        TRY(section(image, &pos, "CORE"));
    } else {
        image->order = HPS_FIRST;
        TRY(section(image, &pos, "HPIO"));
        TRY(section(image, &pos, "HPS"));
    }
    if (pos != image->size && (!flash || image->size != FLASH_SIZE ||
                               !erased(data + pos, image->size - pos)))
        return fail("unexpected trailing data or incomplete flash dump");

    image->format = jic ? "JIC" : reversed ? "bit-reversed RPD" : flash ? "raw flash/RPD" : "RBF";
    if (flash)
        memmove(data + cmf, data + body, pos - body);
    image->size = cmf + pos - body;
    return 0;
}

int image_read(struct image *image, const char *path)
{
    TRY(read_file(image, path));
    return normalize(image);
}

int image_write(const struct image *image, const char *path)
{
    FILE *out = fopen(path, "wbx");
    if (!out) {
        perror(path);
        return -1;
    }
    size_t n = fwrite(image->data, 1, image->size, out);
    if (fclose(out) || n != image->size) {
        unlink(path);
        return fail("could not write complete RBF");
    }
    return 0;
}
