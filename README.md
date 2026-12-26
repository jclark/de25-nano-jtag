# DE25-Nano JTAG boot

This program boots a Terasic DE25-Nano over JTAG from a Linux PC.
It uses the same USB cable as the serial console.
You don't need Quartus.

Normally the board reads its boot image from QSPI flash when you turn it on.
With JTAG you can supply the image from your PC instead, leaving the flash alone.
I've used this to [get the board going again](EVIDENCE.md#warm-restart-after-a-quartus-jtag-boot-26-december-2026)
when it hung on reboot, without having to cycle the power.
You can also try a different version of the first stage of U-Boot (the SPL)
without having to write it to flash.

One reason I find this interesting is that the boot image determines
whether Linux on the board has access to the flash itself.
With Terasic's factory image it doesn't.
With the HPS (Hard Processor System) image from
[de25-nano-debian](https://github.com/jclark/de25-nano-debian)
the flash is available to Linux as `/dev/mtd0`.
So even on a board with the factory image still in flash,
it should be possible to boot the HPS image over JTAG,
start Debian from the SD card and [write the flash from Linux](EVIDENCE.md#factory-or-damaged-qspi-contents).

## Building from source

On Debian or Ubuntu you can build it with

```
sudo apt install build-essential pkg-config libusb-1.0-0-dev
make
```

The executable is `build/de25-nano-jtag`.
There's also an earlier [Python version](python/de25-nano-jtag.py)
which handles only HPS-first RBF files.

To run the tests, install [uv](https://docs.astral.sh/uv/) and do `make check`.
This runs Ruff, ty and pytest. You don't need a board.

## Boot images

The examples use what Altera calls HPS-first boot.
The HPS image includes the SPL, which initializes DDR memory and loads
the rest of U-Boot from the SD card.
U-Boot then loads the FPGA core and boots Linux, both from the SD card.

The file used here is `de25-nano-hps-image-base_0.4.hps.jic` from
[release v0.5 of de25-nano-debian](https://github.com/jclark/de25-nano-debian/releases/tag/v0.5).

```
build/de25-nano-jtag inspect de25-nano-hps-image-base_0.4.hps.jic
```

This should print

```
JIC, HPS-first, 868352 JTAG bytes
```

The JIC file is what you would give Quartus to program the flash.
If you give it to `de25-nano-jtag boot`, it will extract the 868352 bytes needed to boot over JTAG
and send them to the board without writing the flash.
To get those same bytes in a file you can do

```
build/de25-nano-jtag extract de25-nano-hps-image-base_0.4.hps.jic boot.hps.rbf
```

Both `inspect` and `extract` work without a board connected.
Use an image you trust. The program checks the file layout but can't tell whether the image will work on your board.

You can also boot from an RBF file containing the SPL,
an RPD file or a [dump of the flash](PROTOCOL.md#from-flash-to-a-jtag-image).
You can't use a SOF file or the `fpga.rbf` file on the Debian SD card.
The latter contains just the FPGA core, which U-Boot loads later.

I've also used this program to [boot the board over JTAG with Terasic's factory image](EVIDENCE.md#fpga-first-boot-over-jtag-26-december-2026).
This includes the FPGA core, so the FPGA is already configured when the SPL starts.
Altera calls this FPGA-first boot.

## Boot procedure

Plug a USB data cable from your PC into the USB Blaster III connector on the board.
It's the USB-C connector next to the RJ45 Ethernet socket.

You need read and write access to the USB device with vendor ID `09fb` and product ID `6026`.
Make sure nothing else is using interface 0.

```
build/de25-nano-jtag scan
```

On my board this prints the serial number followed by

```
1  4BA06477  ARM CoreSight SOC-600
2  4362C0DD  Agilex 5
```

Depending on what's loaded into the FPGA, you may see only the Agilex 5.
You can boot in either case.
The `status` command, which reads the configuration status, needs both devices.
If you have more than one board connected, use `--serial` followed by the serial number
after `scan`, `status` or `boot`.

Open the serial console at 115200 baud.
It's on interface 2 of the same USB device.

If you're using the de25-nano-debian SD card, there are two things to check first.

* Make sure there's no `write-on-boot.rpd` on the FIRMWARE partition.
  The U-Boot script on the card can write this to flash.
* For HPS-first boot, the HPS IO hash of the FPGA core on the card must match that of the HPS image you're going to use.
  The boot script checks against the image in flash, which may be different.
  Versions 0.3 and 0.4 of the HPS image have the same hash.

With Terasic's factory image still in flash, the v0.5 boot script
will skip the FPGA core when it reads the factory image and carry on booting Linux.
If you get access to `/dev/mtd0` this way, save the factory contents before replacing them.
The automatic backup is made by U-Boot and you won't get it if you write the flash from Linux.

Booting over JTAG stops the Arm processors.
If the board has hung at `Restarting system`, go straight to the `boot` command below.
If Linux is still running, first log in to the board and do

```
sudo systemctl halt
```

Wait for `System halted` on the serial console and leave the power on.

On the PC do

```
build/de25-nano-jtag boot de25-nano-hps-image-base_0.4.hps.jic
```

The image is transferred at 15 MHz by default. Use `--mhz 1` to transfer it at 1 MHz.

You should see the U-Boot SPL banner on the serial console, followed by
`DDR: init success` and `Trying to boot from MMC1`.

On my board I had version 0.3 of the HPS image in flash.
I could tell which SPL had run from the build date in the banner.
It was Nov 26 2026 for the SPL in flash and Jun 27 2025 for the one loaded over JTAG.
The second U-Boot banner was the same in both cases, since that copy of U-Boot came from the SD card.

Check the serial console even if the program reports an error.
The SPL may already be running.

## Reverse engineering

To work out the [protocol](PROTOCOL.md), I ran the Quartus programmer against
a [simulated FPGA](EVIDENCE.md#quartus-simulation-separate-from-the-board-measurements)
and [captured the USB traffic](EVIDENCE.md#evidence) when it programmed the board.
I also looked at the [JAM files generated by Quartus](EVIDENCE.md#jam-investigation-26-december-2026)
to see what to send when the FPGA says it's busy.

I used AI extensively in the investigation and in writing the code, tests and documentation.

[cramt's patch](https://github.com/cramt/agilex5-re/blob/8a740ca/tools/board/openfpgaloader-a5eb013b.patch)
identified the USB-Blaster settings and the
[Agilex code in openFPGALoader](https://github.com/trabucayre/openFPGALoader/blob/6fa658bc3976357ec0602d74a9c22cab791223a6/src/altera.cpp#L1038-L1304)
helped with understanding flow control.
