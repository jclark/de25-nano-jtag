#ifndef DE25_FTDI_H
#define DE25_FTDI_H

#include "usb.h"

/* Channel A. Read and write payloads exclude FTDI packet status bytes. */
int ftdi_enable_mpsse(struct usb *u);
int ftdi_write(struct usb *u, const uint8_t *data, size_t size);
int ftdi_read(struct usb *u, uint8_t *data, size_t size);

#endif
