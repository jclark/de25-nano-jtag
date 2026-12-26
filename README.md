# JTAG boot on the Terasic DE25-Nano

We used AI extensively to investigate the protocol, write the code and
tests, and prepare this documentation. See the [protocol reference](PROTOCOL.md)
for the wire format and the [investigation log](EVIDENCE.md) for the
hardware measurements, simulator results and their limitations.

This experimental Linux program can boot the Arm processors on a
DE25-Nano from an image supplied over the board's USB-Blaster III.
It needs no Quartus installation to load an existing image. The C
implementation uses libusb and leaves QSPI flash unchanged.

We got interested in this because a board that keeps booting the same
broken software is hard to recover remotely. Warm restarts stalled before
the first bootloader message after two Python JTAG boots and also
[after a Quartus JTAG boot](EVIDENCE.md#warm-restart-after-a-quartus-jtag-boot-26-december-2026).
In all three cases the JTAG chain still responded and a temporary load
brought Debian back without a power cycle. The cause remains open.

## What works

| Operation | Evidence |
|---|---|
| Scan for the Agilex 5 and optional Arm debug port | [Hardware](EVIDENCE.md#idcode-and-config_status). The Arm port can disappear during configuration. |
| Read SDM configuration status | [Hardware](EVIDENCE.md#idcode-and-config_status). All seven words matched Quartus. Standalone `status` requires both devices. |
| HPS-first boot | [Hardware](EVIDENCE.md#volatile-c-boot-after-the-stalled-restart-26-december-2026). SPL started, DDR initialized, U-Boot loaded from SD and Debian booted. |
| FPGA-first boot with the complete Terasic factory design | [Simulation only](EVIDENCE.md#terasic-fpga-first-factory-image-offline-verification). We verified the image bytes and host transfer. A physical boot remains to be demonstrated. |

The host sends a configuration image to the Agilex Secure Device Manager
(SDM). In an HPS-first boot the image includes the I/O configuration
for the hard processor system (HPS) and U-Boot SPL, the first code to
run on the Arm boot core. On our system SPL loads full U-Boot from SD.
U-Boot then loads the matching FPGA fabric image and Linux. With an
FPGA-first image the SDM configures the fabric before releasing the HPS.

## Build and test offline

Build with a C11 compiler, GNU Make, pkg-config and the libusb-1.0
development package. On Debian or Ubuntu the following also installs
the Python dependencies for the offline tests.

```sh
sudo apt install build-essential pkg-config libusb-1.0-0-dev python3 python3-serial
make
make check
python3 -m sim.native scan
python3 -m sim.native status
```

The tests use a software model and synthetic images. They need no
board, Quartus or recorded USB traffic. The executable in `build/`
is the C program. The top-level `./de25-nano-jtag` is the earlier
Python implementation and supports HPS-first RBFs only.

## Inspect an image

Supply a trusted boot image for your board. This repository contains
no bitstreams. The C program recognises bootable RBFs and the
[DE25-Nano flash layouts](PROTOCOL.md#from-flash-to-a-jtag-image)
we have seen in RPD, raw flash dumps and single-flash JIC files. It
rejects SOF and fabric-only images. Layout checks cannot establish
authenticity or compatibility with your hardware.

These commands run offline. Substitute your own filenames.

```sh
build/de25-nano-jtag inspect boot.hps.rbf
xz -dc factory-readback.bin.xz | build/de25-nano-jtag inspect -
build/de25-nano-jtag extract image.jic extracted.rbf
python3 -m sim.native boot --mhz 15 boot.hps.rbf
```

`extract` creates a new file containing the bytes that `boot` would
transfer. All three C image commands accept `-` for standard input.
The program reads to EOF before opening USB. Check compressed archives
before a live load because the reader cannot see the decompressor's
exit status.

## Using the board

Connect the USB-Blaster III port with a data cable. The user running
the program needs permission to claim interface 0 of USB device
`09fb:6026`. Close any other program using that interface. Use
`--serial SERIAL` to select a particular board.

```sh
build/de25-nano-jtag scan
build/de25-nano-jtag status
```

**Boot interrupts the running CPU. A failed load or a later warm
restart may require physical recovery.** Stop Linux cleanly first.
We normally interrupt autoboot at the U-Boot prompt. Monitor the HPS
serial console at 115200 baud on USB interface 2.

Check what the SD boot script will do. In our setup a pending
`write-on-boot.rpd` can cause U-Boot to write flash. Our script also
checks core compatibility against flash, which can differ from the
temporary image. Verify the match independently for an HPS-first boot.
For FPGA-first, avoid a second fabric load.

With the board prepared, a live HPS-first load is

```sh
build/de25-nano-jtag boot --mhz 15 boot.hps.rbf
```

Discovery and the configuration request run at 1 MHz. The optional
15 MHz setting applies to the transfer. Check the console for the SPL
banner, DDR initialization and U-Boot. The program reports the SDM's
configuration result and cannot tell whether Linux started.

## Implementation and evidence

The [protocol stack](PROTOCOL.md#protocol-stack) maps the layers to
the C and Python sources. For the configuration sequence, start with
[the chain](c/chain.c), [the SDM mailbox](c/agilex.c) and [the block
transfer loop](c/hps_boot.c). The [offline tests](tests/) cover chain
changes, delayed replies, partial acceptance and error handling.

The [openFPGALoader Agilex implementation](https://github.com/trabucayre/openFPGALoader/blob/6fa658bc3976357ec0602d74a9c22cab791223a6/src/altera.cpp#L1038-L1304)
helped us interpret the flow register. [cramt's DE25-Nano patch](https://github.com/cramt/agilex5-re/blob/8a740ca/tools/board/openfpgaloader-a5eb013b.patch)
identified the adapter settings. We compared our implementation with
Quartus USB traffic and exercised Quartus against a simulated JTAG chain.
The [experiment log](EVIDENCE.md#evidence) records the results. The
original captures are private.
