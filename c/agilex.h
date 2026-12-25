#ifndef DE25_AGILEX_H
#define DE25_AGILEX_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

struct chain;
struct config_status {
    uint32_t words[7];
};

int agilex_status(struct chain *c, struct config_status *status);
int agilex_request_config(struct chain *c);
int agilex_flow(struct chain *c, bool first, uint64_t *offset, bool *busy);
int agilex_program(struct chain *c, const uint8_t *data, size_t size, bool extra);
int agilex_finish(struct chain *c, struct config_status *status, bool require_init);

#endif
