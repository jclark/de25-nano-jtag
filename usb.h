#ifndef DE25_USB_H
#define DE25_USB_H

#include <stdint.h>
#include <stddef.h>

/* A claimed USB interface. Only usb.c depends on libusb. */
struct usb;
struct usb *usb_open(uint16_t vid, uint16_t pid, const char *serial, unsigned interface);
int usb_close(struct usb *u);
int usb_control(struct usb *u, uint8_t request, uint16_t value, uint16_t index);
int usb_write(struct usb *u, uint8_t ep, const uint8_t *data, size_t size);
int usb_read(struct usb *u, uint8_t ep, uint8_t *data, size_t size, unsigned timeout_ms);

#endif
