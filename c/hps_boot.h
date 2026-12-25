#ifndef DE25_HPS_BOOT_H
#define DE25_HPS_BOOT_H

#include "image.h"

struct chain;
struct config_status;

int hps_boot(struct chain *c, const struct image *image, unsigned mhz,
             struct config_status *status);

#endif
