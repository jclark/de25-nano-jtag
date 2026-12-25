#include "ftdi.h"
#include "common.h"
#include <string.h>

int ftdi_enable_mpsse(struct usb *u)
{
    /* Channel A only. The serial console on C must stay up. */
    TRY(usb_control(u, 0, 0, 1));       /* SIO reset */
    TRY(usb_control(u, 0, 2, 1));       /* purge TX */
    TRY(usb_control(u, 0, 1, 1));       /* purge RX */
    TRY(usb_control(u, 9, 2, 1));       /* latency timer in ms */
    TRY(usb_control(u, 11, 0, 1));      /* reset bit mode */
    return usb_control(u, 11, 0x200, 1);
}

int ftdi_write(struct usb *u, const uint8_t *data, size_t size)
{
    return usb_write(u, 0x02, data, size);
}

int ftdi_read(struct usb *u, uint8_t *data, size_t size)
{
    /* Read one high-speed packet at a time, including status-only packets. */
    int64_t deadline = now_ms() + 2000;
    while (size) {
        uint8_t packet[512];
        int64_t remaining = deadline - now_ms();
        if (remaining <= 0)
            return fail("FTDI read timed out with %zu bytes outstanding", size);
        int n = usb_read(u, 0x81, packet, sizeof(packet), (unsigned)remaining);
        if (n < 0)
            return -1;
        if (n < 2 || (size_t)(n - 2) > size)
            return fail("invalid FTDI packet length %d, expected %zu payload bytes", n, size);
        memcpy(data, packet + 2, n - 2);
        data += n - 2;
        size -= n - 2;
    }
    return 0;
}
