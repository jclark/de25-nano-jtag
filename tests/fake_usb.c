/* Test executable only. Pipe USB requests to python/sim/native.py. No libusb. */
#include <libusb.h>
#include "common.h"

#include <stdlib.h>
#include <signal.h>
#include <string.h>
#include <sys/random.h>

static FILE *requests, *replies;
static const char *scenario;
static int handles;
struct libusb_device { const char *name; };
struct libusb_device_handle { libusb_device *device; bool claimed; };
static struct libusb_device devices[] = {{"first"}, {"second"}};
static struct libusb_device_handle cables[2];

int __real_main(int argc, char **argv);
int __wrap_main(int argc, char **argv)
{
    /* A production executable rejects this invocation before opening USB. */
    if (argc < 5 || strcmp(argv[1], "--offline"))
        return 2;
    requests = fdopen(atoi(argv[2]), "wb");
    replies = fdopen(atoi(argv[3]), "rb");
    if (!requests || !replies)
        return 2;
    scenario = getenv("DE25_USB_FAULT");
    if (!scenario)
        scenario = "";
    int result = __real_main(argc - 3, argv + 3);
    fclose(requests);
    fclose(replies);
    if (handles)
        abort();
    return result;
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

const char *libusb_error_name(int code)
{
    return code == LIBUSB_ERROR_ACCESS ? "access" : "simulated USB error";
}

int libusb_init(libusb_context **ctx)
{
    *ctx = NULL;
    return 0;
}

void libusb_exit(libusb_context *ctx) { (void)ctx; }

ssize_t libusb_get_device_list(libusb_context *ctx, libusb_device ***list)
{
    (void)ctx;
    static libusb_device *available[] = {devices, devices + 1, NULL};
    *list = available;
    if (!strcmp(scenario, "none"))
        return 0;
    return !strcmp(scenario, "multiple") || !strcmp(scenario, "denied") ? 2 : 1;
}

void libusb_free_device_list(libusb_device **list, int unref)
{
    (void)list;
    (void)unref;
}

int libusb_get_device_descriptor(libusb_device *dev, struct libusb_device_descriptor *d)
{
    (void)dev;
    *d = (struct libusb_device_descriptor){.idVendor = 0x09fb, .idProduct = 0x6026,
                                          .iSerialNumber = 1};
    return 0;
}

int libusb_get_device_speed(libusb_device *dev)
{
    (void)dev;
    return !strcmp(scenario, "slow") ? LIBUSB_SPEED_FULL : LIBUSB_SPEED_HIGH;
}

int libusb_open(libusb_device *dev, libusb_device_handle **h)
{
    if (dev == devices && !strcmp(scenario, "denied"))
        return LIBUSB_ERROR_ACCESS;
    *h = &cables[dev - devices];
    (*h)->device = dev;
    ++handles;
    return 0;
}

int libusb_get_string_descriptor_ascii(libusb_device_handle *h, uint8_t index,
                                       unsigned char *name, int len)
{
    if (index != 1)
        abort();
    return snprintf((char *)name, len, "%s", h->device->name);
}

int libusb_claim_interface(libusb_device_handle *h, int interface)
{
    if (interface || !strcmp(scenario, "busy-cable"))
        return LIBUSB_ERROR_BUSY;
    h->claimed = true;
    fputs("open\n", requests);
    return 0;
}

int libusb_release_interface(libusb_device_handle *h, int interface)
{
    if (interface || !h->claimed)
        abort();
    h->claimed = false;
    fputs("close\n", requests);
    return 0;
}

void libusb_close(libusb_device_handle *h)
{
    if (h->claimed)
        abort();
    --handles;
}

int libusb_control_transfer(libusb_device_handle *h, uint8_t type, uint8_t request,
                            uint16_t value, uint16_t index, unsigned char *buf,
                            uint16_t n, unsigned timeout)
{
    if (!h->claimed || type != 0x40 || buf || n || timeout != 1000)
        abort();
    fprintf(requests, "control %u %u %u\n", request, value, index);
    return 0;
}

static int write_packet(const uint8_t *data, int size, int *actual)
{
    if (size > 4096) {
        if (!strcmp(scenario, "short")) {
            fputs("partial\n", requests);
            *actual = size / 2;
            return 0;
        }
        if (!strcmp(scenario, "interrupt"))
            raise(SIGINT);
    }
    fprintf(requests, "write %d\n", size);
    if (fwrite(data, 1, size, requests) != (size_t)size)
        abort();
    *actual = size;
    return fflush(requests);
}

int libusb_bulk_transfer(libusb_device_handle *h, unsigned char ep, unsigned char *data,
                         int size, int *actual, unsigned timeout)
{
    if (!h->claimed)
        abort();
    if (ep == 2 && timeout == 1000)
        return write_packet(data, size, actual);
    if (ep != 0x81 || size != 512 || !timeout || timeout > 2000)
        abort();
    if (!strcmp(scenario, "timeout"))
        return LIBUSB_ERROR_TIMEOUT;
    fputs("read\n", requests);
    fflush(requests);
    uint8_t header[2];
    if (fread(header, 1, 2, replies) != 2)
        abort();
    *actual = header[0] | header[1] << 8;
    if (*actual > size || fread(data, 1, *actual, replies) != (size_t)*actual)
        abort();
    return 0;
}
