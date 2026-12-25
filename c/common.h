#ifndef DE25_COMMON_H
#define DE25_COMMON_H

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>

#define COUNT(a) (sizeof(a) / sizeof((a)[0]))
#define TRY(call) do { if ((call) < 0) return -1; } while (0)

/* Report errors at the layer that can describe them. Callers propagate -1. */
#define fail(...) (fprintf(stderr, __VA_ARGS__), fputc('\n', stderr), -1)

static inline int64_t now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static inline uint32_t le32(const uint8_t *p)
{
    return p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

#endif
