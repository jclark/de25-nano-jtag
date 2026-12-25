#ifndef DE25_HPS_BOOT_H
#define DE25_HPS_BOOT_H

#include <stdint.h>
#include <stddef.h>

struct chain;
struct config_status;
struct image {
    uint8_t *data;
    size_t size;
};

int hps_read_image(struct image *image, const char *path);
int hps_boot(struct chain *c, const struct image *image, unsigned mhz,
             struct config_status *status);

#endif
