#ifndef DE25_IMAGE_H
#define DE25_IMAGE_H

#include <stddef.h>
#include <stdint.h>

enum boot_order { HPS_FIRST, FPGA_FIRST };

/* Always a single, contiguous, JTAG-ready RBF after image_read succeeds. */
struct image {
    uint8_t *data;
    size_t size;
    enum boot_order order;
    const char *format;
};

/* "-" reads stdin. The caller frees image->data, including on error. */
int image_read(struct image *image, const char *path);
int image_write(const struct image *image, const char *path);

#endif
