/* Test executable only. Pipe USB requests to sim/native.py. No libusb. */
#include "usb.h"
#include "common.h"

#include <stdlib.h>
#include <signal.h>
#include <string.h>
#include <sys/random.h>

struct usb { FILE *requests; };
static struct usb fake;

int __real_main(int argc, char **argv);
int __wrap_main(int argc, char **argv)
{
    /* A production executable rejects this invocation before opening USB. */
    if (argc < 4 || strcmp(argv[1], "--offline"))
        return 2;
    fake.requests = fdopen(atoi(argv[2]), "wb");
    if (!fake.requests)
        return 2;
    return __real_main(argc - 2, argv + 2);
}

ssize_t __real_getrandom(void *, size_t, unsigned);
ssize_t __wrap_getrandom(void *buf, size_t size, unsigned flags)
{
    const char *sync = getenv("DE25_REPLAY_SYNC");
    if (!sync || size != sizeof(uint32_t))
        return __real_getrandom(buf, size, flags);
    uint32_t token = strtoul(sync, NULL, 0);
    memcpy(buf, &token, size);
    return size;
}

struct usb *usb_open(uint16_t vid, uint16_t pid, const char *serial, unsigned interface)
{
    if (vid != 0x09fb || pid != 0x6026 || interface || serial)
        return NULL;
    fputs("open\n", fake.requests);
    return &fake;
}

int usb_close(struct usb *u)
{
    fputs("close\n", u->requests);
    return fclose(u->requests);
}

int usb_control(struct usb *u, uint8_t request, uint16_t value, uint16_t index)
{
    fprintf(u->requests, "control %u %u %u\n", request, value, index);
    return 0;
}

int usb_write(struct usb *u, uint8_t ep, const uint8_t *data, size_t size)
{
    if (ep != 2)
        return fail("wrong USB output endpoint");
    const char *fault = getenv("DE25_WRITE_FAULT");
    if (size > 4096 && fault) {
        if (!strcmp(fault, "short")) {
            fputs("partial\n", u->requests);
            return fail("simulated partial USB write");
        }
        if (!strcmp(fault, "interrupt"))
            raise(SIGINT);
    }
    fprintf(u->requests, "write %zu\n", size);
    if (fwrite(data, 1, size, u->requests) != size)
        return -1;
    return fflush(u->requests);
}

int usb_read(struct usb *u, uint8_t ep, uint8_t *data, size_t size, unsigned timeout_ms)
{
    if (ep != 0x81 || size != 512 || !timeout_ms || timeout_ms > 2000)
        return fail("invalid USB read");
    fputs("read\n", u->requests);
    fflush(u->requests);
    uint8_t header[2];
    if (fread(header, 1, 2, stdin) != 2)
        return fail("missing simulated packet");
    size_t n = header[0] | header[1] << 8;
    if (n > size || fread(data, 1, n, stdin) != n)
        return fail("bad simulated packet");
    return (int)n;
}
