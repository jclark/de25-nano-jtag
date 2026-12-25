#include "usb.h"
#include "common.h"

#include <libusb.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>

struct usb {
    libusb_context *ctx;
    libusb_device_handle *handle;
    unsigned interface;
    char name[256];
    int selection_error;
};

static int usb_error(const char *action, int rc)
{
    return fail("%s: %s", action, libusb_error_name(rc));
}

/* Match and claim the same open handle, even if the device re-enumerates. */
static int match(struct usb *u, libusb_device *dev, uint16_t vid, uint16_t pid,
                 const char *serial)
{
    unsigned char name[256];
    struct libusb_device_descriptor d;
    int rc = libusb_get_device_descriptor(dev, &d);
    if (rc < 0)
        return usb_error("USB descriptor", rc);
    if (d.idVendor != vid || d.idProduct != pid)
        return 0;

    libusb_device_handle *h;
    rc = libusb_open(dev, &h);
    if (rc >= 0) {
        rc = d.iSerialNumber
            ? libusb_get_string_descriptor_ascii(h, d.iSerialNumber, name, sizeof(name))
            : LIBUSB_ERROR_NOT_FOUND;
        if (rc >= (int)sizeof(name))
            rc = LIBUSB_ERROR_OVERFLOW;
        if (rc <= 0)
            libusb_close(h);
    }
    if (rc <= 0) {
        /* An explicit serial can still match another accessible cable.
           Without it, an unreadable candidate makes selection ambiguous. */
        u->selection_error = rc ? rc : LIBUSB_ERROR_NOT_FOUND;
        return serial ? 0 : usb_error("identifying USB cable", u->selection_error);
    }
    if (serial && strcmp((const char *)name, serial)) {
        libusb_close(h);
        return 0;
    }
    if (u->handle || libusb_get_device_speed(dev) != LIBUSB_SPEED_HIGH) {
        libusb_close(h);
        return fail("%s", u->handle ? "multiple matching cables, specify --serial"
                                   : "cable requires high-speed USB");
    }
    u->handle = h;
    memcpy(u->name, name, (size_t)rc);
    u->name[rc] = 0;
    return 0;
}

struct usb *usb_open(uint16_t vid, uint16_t pid, const char *serial, unsigned interface)
{
    struct usb *u = calloc(1, sizeof(*u));
    if (!u) {
        perror("USB allocation");
        return NULL;
    }
    u->interface = interface;
    int rc = libusb_init(&u->ctx);
    if (rc < 0) {
        usb_error("libusb_init", rc);
        free(u);
        return NULL;
    }
    libusb_device **devices;
    ssize_t n = libusb_get_device_list(u->ctx, &devices);
    if (n < 0) {
        usb_error("enumerating USB devices", (int)n);
        goto error;
    }
    for (ssize_t i = 0; i < n; ++i) {
        rc = match(u, devices[i], vid, pid, serial);
        if (rc < 0)
            break;
    }
    libusb_free_device_list(devices, 1);
    if (rc < 0)
        goto error;
    if (!u->handle) {
        if (u->selection_error)
            usb_error("no matching accessible USB cable", u->selection_error);
        else
            fprintf(stderr, "no matching USB cable\n");
        goto error;
    }
    rc = libusb_claim_interface(u->handle, interface);
    if (rc == 0) {
        printf("DE25-Nano %s\n", u->name);
        fflush(stdout);
        return u;
    }
    usb_error("claiming USB interface", rc);
error:
    if (u->handle)
        libusb_close(u->handle);
    libusb_exit(u->ctx);
    free(u);
    return NULL;
}

int usb_close(struct usb *u)
{
    int rc = libusb_release_interface(u->handle, u->interface);
    libusb_close(u->handle);
    libusb_exit(u->ctx);
    free(u);
    return rc < 0 ? usb_error("releasing USB interface", rc) : 0;
}

int usb_control(struct usb *u, uint8_t request, uint16_t value, uint16_t index)
{
    int rc = libusb_control_transfer(u->handle, 0x40, request, value, index, NULL, 0, 1000);
    return rc < 0 ? usb_error("USB vendor request", rc) : 0;
}

int usb_write(struct usb *u, uint8_t ep, const uint8_t *data, size_t size)
{
    int actual;
    if (size > INT_MAX)
        return fail("oversized USB write");
    int rc = libusb_bulk_transfer(u->handle, ep, (uint8_t *)data, (int)size, &actual, 1000);
    if (rc < 0)
        return usb_error("USB write", rc);
    if ((size_t)actual != size)
        return fail("short USB write (%d of %zu)", actual, size);
    return 0;
}

int usb_read(struct usb *u, uint8_t ep, uint8_t *data, size_t size, unsigned timeout_ms)
{
    int actual;
    if (size > INT_MAX)
        return fail("oversized USB read");
    int rc = libusb_bulk_transfer(u->handle, ep, data, (int)size, &actual, timeout_ms);
    return rc < 0 ? usb_error("USB read", rc) : actual;
}
