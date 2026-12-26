# Choosing an earlier kernel or U-Boot

Resetting the board leaves the SD card's boot choices intact. Intervene
one step before the part that failed. Arrange permission and serial
capture before a live session. Follow the [board setup instructions](README.md#using-the-board)
to check image compatibility and pending flash updates. Both normal boot
and `bootd` can run a pending flash update. Keep the serial console available.

## When full U-Boot works

Send a space during the five-second countdown on the HPS serial console
(115200 baud). At a fresh `SOCFPGA_AGILEX5 #` prompt, choose a kernel
for this boot. On the menu inspected on 25 December, `l0` was the newest
kernel and `l1` was the December 18 release candidate. The first character
is lowercase L. **Check the menu again after any kernel package change.**

```
setenv pxe_label_override l1
bootd
```

If the labels are unknown, use this alternative at the fresh prompt.
It adds the prompt flag to this board's normal menu command, keeping
the usual boot script and device tree setup. Enter the displayed
**number** and press Return within the menu timeout (three seconds here).

```
setenv boot_extlinux 'sysboot -p mmc 0:2 any ${scriptaddr} /boot/extlinux/extlinux.conf'
bootd
```

Both changes are in RAM. Omit `saveenv`. A missing override label falls
back to the default. U-Boot can try other entries if a file fails to
load. Once Linux starts, confirm the version with `uname -r`.

To change subsequent boots from Debian, inspect the label to kernel
mapping with `grep -E '^(label|[[:space:]]+linux) ' /boot/extlinux/extlinux.conf`.
Set `U_BOOT_DEFAULT="l1"` in `/etc/default/u-boot` for that example,
run `sudo u-boot-update` and verify the generated default and its kernel
path. The label is positional. For experiments, leave a working default
and select a trial kernel once. The menu is regenerated on package changes.

## When full U-Boot itself fails

The usual SPL opens `u-boot.itb` before any of the commands above can
run. The Debian package saves its previous copy as `u-boot-previous.itb`
on FAT partition 1 when upgrading a different file. Verify that backup
exists and is suitable before relying on it.

`./build-previous` builds a separate temporary HPS image with the SPL's
payload filename set to that backup. It uses the sibling v0.5 source
commit, cached Terasic source, base SOF, local de25-nano-uboot Docker
image and Quartus 26.3. It creates a fresh directory under work/ and
prints the path to previous.hps.rbf. For an approved recovery use this
file in place of v0.5.hps.rbf in the JTAG boot procedure. Expect
`U-Boot SPL 2025.01-previous`. Catch the full U-Boot prompt and choose
the kernel as above. The normal U-Boot file, environment, boot script
and kernel menu remain on the card. This only changes which FIT file
the temporary SPL opens. A broken boot script needs separate attention.

## Offline checks, 25 December 2026

U-Boot 2025.01 sandbox with the board's menu selected the December 21
kernel by default and December 18 with either override l1 or prompted
choice 2. The test observed the first requested kernel filename using
a local FAT image. The sandbox also read the 1,021,800-byte previous
FIT by its long filename. U-Boot, BL31 and FDT payload CRCs matched
the FIT. The alternate SPL binary contains the intended filename,
the firmware and HPIO prefix matched v0.5, and the JTAG model accepted
868,352 bytes. The model does not execute SPL. A hardware recovery
trial requires a separate approved restart and load.
