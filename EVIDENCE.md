# DE25-Nano JTAG investigation log

This file records how we established the [protocol](PROTOCOL.md).
It covers one DE25-Nano and software models. The original USB and
serial captures stay on the development PC.

* [USB captures](#evidence) and [mailbox traces](#scan-and-mailbox-traces)
* [Quartus simulation](#quartus-simulation-separate-from-the-board-measurements)
* [Quartus boot](#live-quartus-hps-boot-25-december-2026) and [Python boot](#live-standalone-hps-boot-25-december-2026)
* [C replay](#native-driver-replay) and [hardware results](#native-driver-on-hardware)
* [Warm restart after Quartus](#warm-restart-after-a-quartus-jtag-boot-26-december-2026)
* Terasic factory image [extraction](#terasic-fpga-first-factory-image-offline-verification) and [FPGA-first boot](#fpga-first-boot-over-jtag-26-december-2026)
* [JAM investigation](#jam-investigation-26-december-2026)

## Evidence

Quartus Pro 26.3 build 114 on Linux, one Terasic DE25-Nano, Debian running
from SD. Each recording below is a directory under /var/tmp/de25-nano-jtag/
on the development PC. The raw files are private. Each contains usb.pcap,
board.txt, tcpdump.log and console.log. The serial console was quiet during the scan and status reads.

| Recording | Operation | USB records | Result |
|---|---|---:|---|
| 20261225-185848-evw3x77d | Quartus jtagconfig -n | 2,018 | two devices |
| 20261225-190126-9gxbnlo1 | standalone scan | 1,794 | same 18 reply bytes |
| 20261225-190245-dfnypz8e | Quartus CONFIG_STATUS on device 2 | 2,766 | seven words, user mode |
| 20261225-190612-4f0arv0f | standalone status, first attempt | 2,240 | stopped after submitting SYNC |
| 20261225-190702-xijkv96f | standalone status, fresh SYNC | 1,910 | previous echo, new echo and all seven words |
| 20261225-192307-sxo95l7f | Quartus HPS boot | 7,674 | 18 blocks, SPL and U-Boot |
| 20261225-192610-m_w2u4ic | standalone HPS boot | 4,828 | 16 blocks, SPL, U-Boot and Debian |
| 20261225-194023-rt58uuw_ | standalone 15 MHz boot after stalled restart | 3,690 | 18 blocks, SPL, U-Boot and Debian |

All captures passed the length checks with zero kernel drops.
Run `uv run --project python python/decode.py DIRECTORY` to check and decode one offline. Output
shows the whole chain. "in" is TDI, "out" is TDO, with bit 0 shifted first.
For long scans the display is limited to the first 64 bits. Idle counts
are extra clocks spent in Run-Test/Idle before the scan.

### Reading captures

Pair usbmon submissions and completions by URB ID. Use successful OUT
submissions and IN completion data. Quartus opens and closes the cable
several times. Seven early writes in the discovery trace completed with
-108 (ESHUTDOWN), even though the submitted sizes were reported. Exclude
these from a reconstruction. Remove two status bytes at the start of
**every** 512-byte FTDI IN packet, including a final short packet. A
two-byte packet carries no MPSSE data. Commands and replies can cross
URB boundaries. In the status capture a single group of reads spans
records 1945 and 1946, with 510 and 393 data bytes respectively.

## Scan and mailbox traces

Records 1406 and 1408 of the Quartus discovery capture contain the
[IDCODE exchange](PROTOCOL.md#idcode-read). The status trace below
uses the same two-device chain.

### SDM mailbox on the two-device chain

Quartus command `quartus_pgm -c 1 -m jtag --device=2 --status --status_type=CONFIG`.
See [Altera's status command](https://docs.altera.com/r/docs/813773/25.3.1/device-configuration-user-guide-agilextm-5-fpgas-and-socs/understanding-configuration-status-using-quartus_pgm-command).
USB records 1904 through 1946 contain the mailbox exchange.

* IR shifts total 14 bits. Capture-IR returned 0401. Quartus shifts 3e01
  to submit commands and 3e02 to read replies. Bits 13..10 put ARM in
  BYPASS. The low ten bits select FPGA instruction 201 or 202.
* Each observed DR shift totals **39 bits**. The useful 34 command bits
  begin at TDI bit 4. The last bit is zero. This is consistent with four
  padding bits before the FPGA word and one ARM bypass bit. The reply
  begins at TDO bit 0. The trace establishes this alignment for this
  chain, not a requirement to shift exactly four padding bits.
* With IR 201, a zero scan carries no command. With IR 202, ignore
  the payload unless TDO bit 0 is set. For a valid word bit 1
  marks the final word and bits 33..2 contain the 32-bit value. For IR
  201 the return data means something different. Mixing the two inserts
  a spurious zero before the CONFIG_STATUS header.

| Step | Observed transfer in hex | Interpretation |
|---|---|---|
| Drain | IR 202, 32 zero scans | all returned zero |
| SYNC | IR 201, 1f0001001 then 261689db5 | first word and final argument, after removing padding |
| Command register | IR 201 returns 2 then 0 | sampled after the two SYNC words |
| Reply | IR 202, 3c0004001 then 185a276d7 | header f0001000 and echoed 61689db5 |
| CONFIG_STATUS | IR 201, 200000004 | one final word, command 4 |
| Command register | IR 201 returns 1 then 0 | sampled after the CONFIG_STATUS word |
| Reply | IR 202, 43 empty scans then seven valid words | 128 polls total in this batch |

Quartus puts seven extra idle clocks around groups of scans, with no
extra idle clocks between adjacent reply polls. The trace does not
establish a minimum. A timeout must bound polling. The observed 43 is
a measurement, not a fixed offset. SYNC looks like client 15 with one
argument.

### The command register is not a reliable acceptance count

Replaying the Quartus replies offline gave the same 302 IR and DR shifts,
including idle clocks. The first standalone attempt at 1 MHz used a fresh
SYNC argument. For the sequence zero, header, argument, zero, zero, the
IR 201 returns were 0,0,1,0,0. Quartus at 15 MHz had seen 0,0,0,2,0.
The first implementation stopped here because it expected a fixed 2.
Clock speed and USB batching both differed. Neither is established as the
cause. Check the echoed argument under IR 202 instead. A previous attempt
can leave a reply buffered if the host stopped before reading it.

The second standalone run proves that the first SYNC was accepted.
The first two polls at the start of the second run returned 3c0004001
and 36b8b758f. Shifting the latter right two gives dae2dd63, the
previous run's argument. The pending reply survived closing and
reopening the USB interface and resetting the TAP. Starting a fresh
session must account for this. The new argument 695418da returned as
1a550636b, confirming that the echo follows the argument.

CONFIG_STATUS succeeded with **all zeros** from IR 201. On the standalone
run the first IR 202 poll already held the status header. After the
seven words, 121 polls read 00680c00. These have bit 0 clear even
though the value is nonzero. Conversely, 00000001 is a valid zero
payload. The reader tests bit 0 first, then bit 1 for end of message.
The standalone status command uses 32 drain scans, then up to four batches of 128
polls per reply. These are host choices. Neither trace hit the bounds.

### Decoded CONFIG_STATUS

The standalone result matches all seven values in the Quartus log.
The final valid raw scan is 3f, i.e.
the data word 0f with both low flags set.

Offline verification used the captured SYNC arguments. The Python code
reproduced all 4,948 outgoing MPSSE bytes and consumed 1,817 incoming
bytes after stripping FTDI status from the standalone recording. With
the Quartus argument, the generated mailbox scans matched all 302 IR/DR
shifts and their idle counts. The USB batching and per-clock MPSSE
commands differ between the programs.

See the [decoded status words](PROTOCOL.md#decoded-config_status).

## Quartus simulation, separate from the board measurements

Quartus Pro 26.3 includes a Simulator cable. The scripts in python/sim/ run
the real programmer against a software TAP using private loopback, no
USB nodes and a separate jtagd with hardware discovery disabled.
The simulated cable protocol starts with RQ3. Replying 3 selects a
working character-per-clock exchange. Characters 0 through 3 give
`2*TMS + TDI`. The peer returns one ASCII TDO bit per clock. Space is
a delimiter. `#` and `*` recirculate TDO to TDI, with `*` raising TMS.

With a single modelled FPGA, Quartus identifies 4362c0dd. Its status
query uses exactly 10 IR and 34 DR bits, with no leading padding.
It sends the same SYNC and CONFIG_STATUS framing seen on hardware.
This establishes what Quartus sends for this model. The peer supplies
the seven status words from the real recording.

### Simulated temporary boot, command phase

With the v0.5 HPS RBF, Quartus selects IR 006 for IDCODE, reads IR
017 twice with 32 DR clocks and sends 300000000 and 200000000 under
201, preceded by a zero. The model ignores that pair. Quartus then
does SYNC with a changing argument and submits 200000005. With no
reply to command 5 Quartus reports that the device did not accept
the configuration request. Supplying one final zero response word
(raw 3) leads to a chain rescan and IR 208 with 37 DR clocks.

### Flow control and image framing

The initial IR 208 DR scan has **37 bits**, input 7. A modelled zero
reply works. The first crude model used a one-bit bypass register by
mistake, returning the input delayed by one clock. This set the error
bit. The [openFPGALoader implementation](https://github.com/trabucayre/openFPGALoader/blob/6fa658bc3976357ec0602d74a9c22cab791223a6/src/altera.cpp#L1200-L1304)
provided the starting hypothesis. Quartus behaviour below was measured
by changing the simulator's replies.

Quartus shifts IR 002, then DR with 64 prefix bits, the RBF data and
one more bit. The prefix bytes in shift order are ff ff ff ff 00 2a 7e a1.
Each byte shifts low bit first. In the first seven blocks the extra bit
equals bit zero of the next RBF byte. It is zero on the final block.
There are seven idle clocks after the IR update and after the DR update.
Quartus then reads IR 208 with 37 DR clocks and input zero.

| Start (bytes) | RBF bytes | Extra bit | Next offset supplied |
|---:|---:|---:|---:|
| 0 | 4096 | 1 | 4096 |
| 4096 | 8192 | 1 | 12288 |
| 12288 | 16384 | 1 | 28672 |
| 28672 | 32768 | 0 | 61440 |
| 61440 | 65536 | 1 | 126976 |
| 126976 | 131072 | 1 | 258048 |
| 258048 | 262144 | 0 | 520192 |
| 520192 | 348160 | 0 | 868352 |

Removing the prefix and extra bit and concatenating the eight scans
recovers the complete v0.5 RBF. Its SHA-256 is
bf3372d9311de9b14fdd7a7db73bcf38d9d3e96901a3070840ab1d0d10e835d7.
The transfer crosses CMF, HPIO and HPS boundaries without special framing.

* Short acceptance (short). After sending 8192 bytes at offset 4096,
  the model reported 8192 instead of 12288. Quartus next sent 16384
  bytes from 8192, including the unaccepted suffix. Thus the reply
  gives an absolute byte position. Block growth continued.
* Busy (busy). Setting bit 0 twice per block causes Quartus to poll
  again with input 1, reselecting IR 208 each time. Blocks shrank from
  4096 to 2048, 1024 and so on. Eventually a two-byte block made the
  model's byte offset overlap bit 1, terminating the test. Use
  word-aligned sizes and bound retries in a standalone implementation.
* Error (error). Returning 1002 after the first 4096 bytes ended the
  transfer with Quartus error 18951. Quartus read CONFIG_STATUS even
  on this path. A successful status read alone cannot prove success.
* Changing chain (dual). With the ARM port initially present and the
  file targeted at @2, the simulated cable shifts 14 IR bits and **35**
  mailbox bits (34 followed by ARM bypass). The real cable used 39,
  so the padding differs between the two observed paths. Removing ARM when
  the programmer reconnects after command 5 led it to retarget index 1
  and transfer the entire image using the single FPGA framing above.

After the last offset Quartus requests CONFIG_STATUS and reads IR 017
again. The model supplies the status words recorded on a running board
and zero under 017. Success here shows what the host accepts in simulation.
It does not establish the actual phase 1 status or an SPL start.

### Additional checks and implementation choices

* With ARM present throughout (static), Quartus keeps device index 2.
  The flow register gets 38 clocks, and each program block gets one
  extra bypass clock. With busy asserted only for the first two polls
  of the first block (once), Quartus sent 4096, 2048, 4096, 8192 bytes
  and continued growing. Both cases completed in simulation.
* The standalone Python loader defaults to 1 MHz, a 4096-byte minimum block
  and a 524288-byte cap. It chunks long MPSSE writes at 32768 bytes
  while keeping Shift-DR active. It uses 39 clocks per mailbox
  scan on both chains. Pad the 34-bit TDI word with four leading zeros
  and one trailing ARM bypass bit, or five leading zeros for FPGA alone.
  It requests the ID codes again after command 5. The initial IDCODE
  scan, exact pause lengths, command batching and final checks differ
  from Quartus. The original code required IDLE. The
  [phase 1 completion checks](PROTOCOL.md#7-hps-boot) now also cover CONFIG. The purpose of IR 017 remains open.
* Run `python/de25-nano-jtag.py boot --simulate v0.5.hps.rbf` for the Python
  cable model, or `python/sim/isolated /sim/probe boot dual` to observe the
  actual Quartus programmer driving the Simulator cable. The latter
  saves each block in a private work/ subdirectory. Both paths share
  the same model of SDM replies. Agreement on the outgoing image
  establishes framing, not how long a hardware SDM will take to reply.
* Final Quartus reruns for dual, single and static completed with the
  full 868352-byte image. Quartus reported removal of the ARM device
  in the dual run. The Python model also accepted the 843776-byte
  rescue image. The offline decoder matched all eight blocks from the
  Python MPSSE stream and rejected a corrupted first byte.

### Recovery and remaining questions

Terasic's DE25-Nano rev B user manual, sections 3.4 and 3.8.3, shows
KEY3 for HPS cold reset and the FT4232H for USB-Blaster and UART.
[Altera's configuration flow](https://docs.altera.com/r/docs/813773/26.3/device-configuration-user-guide-agilex-5-fpgas-and-socs/configuration-flow-diagram)
describes reconfiguration by nCONFIG. The available board documentation
does not establish a way to drive nCONFIG or interrupt the 5 V supply
over this USB cable. Quartus --initcfg concerns configuration after
programming a configuration device. It is not a demonstrated recovery
command for a stalled HPS load.

## Live Quartus HPS boot, 25 December 2026

Capture under /var/tmp/de25-nano-jtag/20261225-192307-sxo95l7f,
after a clean restart stopped at U-Boot (20261225-192231-hcwvcqy9).
The initial chain was ARM then FPGA. Quartus targeted @2. Command 5
returned a valid final zero on poll 770. It kept IR 0x3e02 selected
across seven batches of 128 DR scans. The low 34 bits on polls 769
and 770 were 2 and 3. Bit 1 alone is insufficient. The next IR was
10 bits wide, consistent with ARM leaving during the handshake.
The standalone loader now preserves the instruction between batches
and bounds polling by elapsed time and number of scans.

All 18 blocks matched v0.5.hps.rbf through 0xd4000. The last status
was 00006000 00000000 001A0300 C0000089 00000001 00000000 0000000F.
CONF_DONE was set and INIT_DONE clear. The Jun 27 2025 SPL ran, DDR
calibration succeeded and U-Boot loaded from MMC1 to its prompt.
The USB capture had 7674 records and zero drops.


## Live standalone HPS boot, 25 December 2026

The standalone run began at the preceding U-Boot prompt. Files in
`20261225-192610-m_w2u4ic` include loader.log, console.log and resume.log.
The loader used libusb on channel A at 1 MHz. No Quartus process was
needed to send the image. The recorder used the separate HPS UART.

* The two IR 017 reads preceded the pair 300000000, 200000000 under
  IR 201. The first IR 202 poll returned raw 3 for the pair. A fresh
  SYNC succeeded. For command 5 the valid zero arrived on **poll 2110**,
  following a zero on poll 2109. The loader allows 128 batches of 128
  with a three-second deadline checked between batches. A fixed limit
  of 512 would have failed on both real runs.
* The ID marker delay fell from 64 to 32 bits. The first rescan follows
  a 50 ms host pause. These observations bracket the change in the
  chain. They do not identify the exact clock on which ARM left.
* With just the FPGA, IR 208 selects flow control. Its 37-bit word is
  shifted with two leading TDI zeros in a 39-clock transaction. Start
  with 7, send 0 after each block, and poll with 1 while busy. For
  example, after sending 262144 bytes at 0x3f000, the replies were
  0x69041, 0x69041 and 0x69040. Resume at byte **0x69040** even though
  the attempted block ended at 0x7f000. Other short accepts in this
  run ended at 0x6a040, 0x6c040, 0xae040 and 0xb0040. Each came after
  two busy replies. The offset is absolute and can fall inside a page.
* IR 002 used 8N + 65 clocks in the standalone run. Quartus used
  8N + 71, with six leading zero bits. Both worked. The standalone
  write-only shifts avoided reading back the entire payload. Run
  `uv run --project python python/decode.py DIRECTORY --image v0.5.hps.rbf` to verify each
  block against the source at its accepted offset. Both runs finished
  at 0xd4000. The standalone run shifted 1,421,184 payload bytes with
  retransmissions for an 868,352-byte image. The USB capture contained
  11,487,384 JTAG clocks, equivalent to 11.487 s at 1 MHz. First to
  last channel A bulk record took 11.615 s. The corresponding Quartus
  bulk interval was 1.604 s.
  Decoding the MPSSE divisor commands (86) and counting clocks at each
  setting gives the following breakdown. Quartus used divisor 1 for
  bulk programming. The standalone loader kept divisor 29 throughout.

  | Loader | Clocks at 1 MHz | Clocks at 15 MHz | Clock time | Resent RBF bytes |
  |---|---:|---:|---:|---:|
  | Standalone | 11,487,384 | 0 | 11.487 s | 552,832 |
  | Quartus | 11,494 | 11,558,570 | 0.782 s | 565,120 |

  The measured bulk intervals differ by a factor of 7.24. Clock time
  assumes continuous shifting at each programmed rate. The remaining
  0.128 s and 0.822 s respectively include gaps between shifts, USB
  and device waits. They cannot be attributed to host CPU time alone.
* The phase 1 status matched Quartus exactly. The Jun 27 SPL reported
  a cold reset, 1024 MiB of LPDDR4, successful calibration and init,
  then MMC1 and successful hashes for the boot configuration, BL31,
  U-Boot and device tree. Both serial captures reached the prompt.
  This is separate evidence from the SDM status.

### Image layout and return to Debian

| Section | Start in v0.5.hps.rbf | Bytes |
|---|---:|---:|
| CMF, configuration firmware | 0 | 434176 |
| HPIO, HPS I/O configuration | 0x6a000 | 278528 |
| HPS, includes U-Boot SPL | 0xae000 | 155648 |

The HPS section size includes its container. The complete RBF is phase 1.
In resume.log, `bootd` ran boot.scr from SD. It read the HPIO header from
flash, matched 32 bytes, loaded the timing core and configured EMAC0 PTP.
The script returns to U-Boot to continue scanning. Its stock message
`SCRIPT FAILED: continuing...` is expected here, as documented in the
sibling project's packages/boot/boot.cmd. U-Boot then found extlinux.conf
on partition 2 and booted Debian. SSH confirmed systemd running, no
failed units, the timing core active and flash base 0.3 still installed.
There was no write-on-boot.rpd before or after the test. The temporary
image and installed flash shared the same HPS I/O hash. A different
image needs a separate compatibility check before allowing phase 2.

## Factory or damaged QSPI contents

The hardware trials used working HPS-first flash. The factory trial
supplied Terasic's image over JTAG. The case of interest here is the
reverse, with Terasic's image in flash and the Debian HPS image supplied
over JTAG. The following checks were offline.

The v0.5 boot.scr and u-boot.itb from de25-nano-u-boot 0.9 match the
files on the test card by SHA-256. There are two separate decisions.

* [boot.cmd](https://github.com/jclark/de25-nano-debian/blob/v0.5/packages/boot/boot.cmd)
  uses the QSPI clock reported by the SPL to decide whether the SDM
  kept the flash. Only in that case does it act on `write-on-boot.rpd`.
  With direct flash access it checks the SD core against the image
  **in flash**. Terasic's image has IO at 0x200000 where the script
  expects HPIO. A successful read therefore skips the core and its
  overlays and continues to the Linux menu. If the probe or read fails
  the script tries the core unchecked.
* [ft_board_setup](https://github.com/jclark/de25-nano-debian/blob/v0.5/u-boot/qspi-flash.patch)
  enables QSPI in the Linux device tree if it has a clock rate and
  the flash responds to a probe. This does not depend on loading
  the core. The remaining hardware question is whether Linux gets a
  working `/dev/mtd0` in this combination.

On 26 December I ran the v0.5 [de25-fpga](https://github.com/jclark/de25-nano-debian/blob/v0.5/packages/fpga-tools/de25-fpga)
with `DE25_TEST_ROOT` and a regular file containing the archived 16 MiB
factory readback in place of `/dev/mtd0`. `flash-write base` took the
direct path. All 2,531,328 bytes matched the packaged hps.rpd.
It neither staged a write for U-Boot nor saved the original flash
contents. The automatic backup is part of the U-Boot path.
This test starts with the device present and exercises the tool's
file backend, not the flash hardware.

A possible JTAG-specific boot path would associate the temporary HPS
image's HPS I/O hash with this boot only, check the SD core against it
and exclude the flash update path. Keep the normal QSPI boot checks
intact. A persistent SD marker alone could go stale on the next power-on.

## 15 MHz transfer and recovery from a stalled restart

The restart **before** the fast trial differed from the initial reboot
from flash-started Debian. After the 1 MHz JTAG boot and normal operation
of the timing core, Linux detached the filesystems, synced and printed
`Restarting system` (20261225-193910-97sku96e/restart.log). No new SPL
banner appeared during more than 40 seconds of monitoring. SSH timed out.
A standalone scan still found 4ba06477 and 4362c0dd. The stall preceded
the first change to 15 MHz. A single observation cannot identify its cause.

In 20261225-194023-rt58uuw_, `boot --mhz 15` completed from that state.
The reply to command 5 came on poll 2058. The loader completed the
chain rescan at 1 MHz, sent `86 01 00` before the initial flow query and
restored `86 1d 00` after CONFIG_STATUS. These are MPSSE clock divisors
1 and 29. All 18 blocks matched the RBF, including the short acceptance
at 0x2040 seen with Quartus. The final offset was 0xd4000. The loader
sent 1,433,472 payload bytes, the same as Quartus.

| Channel A bulk interval | Standalone 1 MHz | Standalone 15 MHz | Quartus |
|---|---:|---:|---:|
| First to last record | 11.615 s | 1.002 s | 1.604 s |
| Continuous clock time | 11.487 s | 0.874 s | 0.782 s |
| Remaining time | 0.128 s | 0.128 s | 0.822 s |

The fast capture had 108,432 clocks at 1 MHz and 11,477,752 at 15 MHz.
The divisor writes bracketed 0.829 s of the 1.001883 s bulk interval.
The largest gap between bulk records was 50.571 ms, consistent with the
deliberate 50 ms pause before rescanning. These intervals exclude Linux
shutdown, serial boot and tool startup. One sample per configuration
measures this board and host. The intervals do not isolate Python CPU cost.

Status word 4 was 0x11, previously 0x01. The extra bit 4 is recorded
without assigning a cause. CONF_DONE was set, INIT_DONE and SEU_ERROR
clear. The serial log shows the Jun 27 SPL, successful DDR initialization
and SD boot to U-Boot. After `bootd`, Debian returned with no failed units,
timing active, PTP at 400 MHz, unchanged boot file hashes and flash base
0.3. No power cycle or flash write was needed. This demonstrates recovery
from this restart stall while JTAG remained responsive.

## Native driver replay

The C implementation was exercised offline against the standalone USB
recordings in this document. To reproduce on the development PC, run

```sh
make check
uv run --directory python -m sim.replay_native /var/tmp/de25-nano-jtag ../v0.5.hps.rbf
```

The replay supplies the captured SYNC token through a test-only link
wrapper and feeds the recorded bulk IN packets to the C FTDI layer,
including the packet status bytes. The live binary gets a new token
from the kernel. The comparisons below cover the concatenated bulk OUT
stream and consume every recorded bulk IN packet.

| Operation | Outgoing comparison | Incoming payload bytes |
|---|---|---:|
| Scan | 47 identical bytes | 20 |
| Status | 13,413 identical JTAG clocks | 1,817 |
| Boot at 1 MHz | 1,464,908 identical bytes | 15,839 |
| Python boot at 15 MHz | 1,477,456 identical bytes | 15,881 |
| C boot at 15 MHz | 1,479,511 identical bytes | 16,649 |

The Python status path encodes the first eight instruction bits using
MPSSE bit mode. The C encoder uses byte mode for complete bytes, as the
Python boot path does. Decoding both status streams yielded identical
TMS, TDI and sampled TDO values at every clock, including idle clocks.

All three boot replays include the delay before the reply to command 5, the
change in chain length and the offsets at which the SDM requested a
partial retransmission. Replay tests the driver's response to those
inputs. The UART recording below establishes that SPL started.

### Standalone checks after the JAM investigation

Across the four original boots (Quartus, Python at both speeds and C),
all 120 flow replies had bits 36..32 clear. All four initial requests
returned ready at zero. All 46 busy replies came after a block and the
next request was always 1. Replay after the flow changes reproduced
the comparisons above. The [two later boots](#fpga-first-boot-over-jtag-26-december-2026)
exercised the nonzero high field. Initial busy remains a simulator case.

These examples use the offline C binary built by `make check`.

```sh
uv run --directory python -m sim.native boot --mode drop --pair-ack --request-poll 2232 ../v0.5.hps.rbf
uv run --directory python -m sim.native boot --mode high ../v0.5.hps.rbf
uv run --directory python -m sim.native boot --mode phase1 --status-gap 130 ../v0.5.hps.rbf
```

* `drop` removes Arm on the first command 5 response poll. The original
  `dual` mode waits for reset. The initial pair remains silent unless
  `--pair-ack` selects raw 3. `rejected` returns raw 7 for command 5.
* `high` returns two busy replies with high fields 31 and 0, then ready
  with high field 31, both at startup and after accepting only `0x840`
  bytes. Both loaders sent 7, 7, 7 then 0, 0, 1 and resumed at `0x840`.
  `stall`, `backward` and `ahead` test the progress and interval checks.
* `phase1` supplies the seven words from the C boot below. `init-wait`
  supplies them once, then IDLE with both done bits set. `--status-gap`
  inserts empty polls before word 4. Only FPGA-first needed a second
  status query in the delayed INIT_DONE test.
* The [peer](python/sim/peer.py) accepts a `trailing` argument of `lookahead`
  (default), `zero` or `retained` for JAM's reused buffer. Each checks
  the prefix, every payload byte, the extra bit and the scan length
  including any Arm bypass bit.

## Native driver on hardware

### IDCODE and CONFIG_STATUS

With the C driver at `ba8a030`, recording `20261225-234244-h9ca8bdb`
covers two invocations, an IDCODE scan and a status query. The chain
was Arm `4ba06477`, FPGA `4362c0dd`. The seven returned words were
`00006000 00000000 001a0300 c0000089 00000003 00000000 0000000f`,
matching both the Python and Quartus readings in user mode. The
recording contained 4,600 USB records with zero kernel drops, 5,000
bytes out and 1,837 payload bytes in. The serial console stayed quiet
and the Linux boot ID was unchanged.

### A second warm restart after a JTAG boot

The system was running from the earlier **Python** 15 MHz load.
Before restart the 32-byte HPIO hash at HPIO + 0x348 in v0.5.hps.rbf
equalled the hash at IO + 0x374 in the selected timing core. Firmware
partition 1 held no pending write-on-boot request.

Recording `20261225-234420-qgyljvln` shows Debian unmounting all
filesystems, syncing and printing `reboot: Restarting system` at
23:44:42 local time. The console stayed silent for more than 40 seconds.
The recorder captured 9,310 USB records, zero drops and zero channel A
payload bytes. This repeats the earlier stall after a JTAG-started Linux
session. Both stalls followed a Python load, one at 1 MHz and one at
15 MHz. Neither observation identifies the failing reset stage.

### Volatile C boot after the stalled restart, 26 December 2026

After the clean shutdown recorded above, the UART remained silent
and SSH timed out. The stopped system had already logged the shutdown
of ssh.service before the last restart message. At 04:10 local time
a single `build/de25-nano-jtag boot --mhz 15` invocation with v0.5.hps.rbf
recovered the board. Recording `20261226-041018-_d3oa30q` has 3,680 USB
records and zero kernel drops. Command 5 replied on poll 2,232. All
18 blocks matched the file at their accepted offsets. They carried
1,433,472 bytes including retransmissions, with a final accepted
offset of 868,352. The first to last channel A bulk record spanned
0.993218 seconds.

The final CONFIG_STATUS reply was

    00006000 10000000 001a0300 c0000089 00000001 00000000 0000000f

The executable at `ba8a030` reported a failure because it required
IDLE. The UART recorded the June 2025 SPL, successful calibration
and initialization of 1 GiB LPDDR4, successful FIT checks and full
U-Boot from MMC1. This establishes a successful phase 1 boot with
state CONFIG and INIT_DONE clear. The updated C and Python checks
use the same completion criteria. The C replay accepted this reply
with exactly the recorded outgoing bytes.

The FAT listing at the prompt confirmed no pending flash request.
After `bootd`, the UART showed a 1 Gbps link and the Debian 13 login
prompt. SSH confirmed a new Linux boot ID, zero failed units, timing
core 0.14, PTP at 400 MHz and flash base 0.3. The SHA-256 hashes of
fpga.rbf, u-boot.itb and boot.scr were unchanged. The session needed
no power cycle or flash write.

## Warm restart after a Quartus JTAG boot, 26 December 2026

**Quartus reproduced the stall.** The two earlier stalls followed Python
loads. For this trial Quartus Pro 26.3 build 114 performed the entire
JTAG load. The same symptom can occur without the standalone loader.
The trial does not identify which part of the reset path failed.

* `20261226-104225-ej0pfuzq` recorded the two-device scan and clean Linux
  halt. The selected timing core's IO hash matched the temporary HPIO
  hash. There was no pending flash request.
* `20261226-104316-e8of7qct` recorded one volatile Quartus load of
  `v0.5.hps.rbf@2`. Command 5 replied on poll 770. All 18 blocks matched
  the RBF through byte count 868352. Status was IDLE with CONF_DONE set
  and INIT_DONE clear. The UART showed the June 2025 SPL, DDR calibration
  and initialization, MMC1, successful FIT checks and the U-Boot prompt.
  After checking the FAT directory, `bootd` started Debian. SSH showed a
  new boot ID, healthy systemd, timing 0.14, PTP at 400 MHz, flash base
  0.3 and unchanged hashes for fpga.rbf, u-boot.itb and boot.scr.
* `20261226-104446-1_undywv` recorded a passive UART session across
  `sudo systemctl reboot`. Linux unmounted and synced the filesystems.
  At 10:45:16 Bangkok time the console ended with
  `reboot: Restarting system`. USB endpoint 85 continued returning
  packets for 70.268 seconds without another UART byte. SSH timed out.
  There were 12,378 USB records and zero channel A payload bytes.
  All three captures had zero kernel drops.

For comparison, in `20261225-192231-hcwvcqy9` the first SPL banner
from flash followed the restart line by 0.512 seconds. Both intervals
use USB completion timestamps. Both shutdowns printed
`watchdog0: watchdog did not stop!`, so that message alone cannot
distinguish the outcomes. The observed silence does not establish
whether the processor reached SPL before UART initialization.

### Recovery after the Quartus trial

The standalone scan in `20261226-104817-sng1nkrk` found both TAPs.
One volatile C load of the same v0.5 image at 15 MHz succeeded
(`20261226-104838-1qwe049d`, 3,084 records, zero drops). All 18 blocks
matched through 868,352 bytes. The updated loader accepted CONFIG with
CONF_DONE set and INIT_DONE clear, the same seven words as the earlier
C boot. The console confirmed SPL, 1 GiB DDR initialization and U-Boot
from MMC1. The FAT listing showed no pending flash request. After
`bootd`, SSH confirmed a new boot ID, no failed units, timing 0.14,
PTP at 400 MHz, flash base 0.3 and unchanged SD boot file hashes.
No flash write or power cycle was needed.

## Terasic FPGA-first factory image, offline verification

The older `de25-fpga restore` test on 14 November recorded the backup
as `saved-f2447995.rpd`. The current `de25-fpga flash-restore` searches
the mounted FAT partition for that naming pattern when no path is given.
The current test card has no such file. The archived 16 MiB readback
in `../de25-nano-notes/factory/factory-readback.bin.xz` decompresses
to the same bytes as `../de25-nano-notes/flash/factory-readback.bin`.
CRC32 is `f2447995`. SHA-256 is
`165afd94489af66ba86160d47b3d404263b4cb4a0c10a7a2a007a4f340cb7fc6`.
Reversing the bits in each byte of the payload starting at byte 162
of Terasic's `factory-golden_top_hps.jic` reproduced that entire readback.

The factory flash contains four identical CMF slots padded to 512 KiB.
Keep one unpadded copy including the first 1,024 bytes, then append the
IO, HPS and CORE sections in order. Offsets here refer to the raw 16 MiB
readback, without bit reversal.

| Section | Flash offset | Bytes |
|---|---:|---:|
| CMF | 0 | 425,984 |
| IO | 0x200000 | 413,696 |
| HPS | 0x265000 | 155,648 |
| CORE | 0x28b000 | 765,952 |

The remaining bytes from 0x346000 are all FF. The resulting RBF is
1,761,280 bytes, SHA-256
`526462fb209c18ecc94e8fe12dbbbfed6e43b35be87bba1c6afc9641b8f7150a`.
Quartus Pro 26.3 `quartus_pfg -i` identified device 4362c0dd, configuration
order HPS_AFTER_INIT_DONE, SDM ownership of QSPI and HPS DAP disabled.

In the isolated Quartus Simulator run `work/factory-test/work/boot-dual.PlgUOkkX`,
Quartus accepted `factory.rbf` at device 2, sent SYNC and command 5,
then used IR 208 and 002 with the same block prefix as HPS-first.
The nine recorded payloads reconstructed the complete RBF byte for byte.
The model supplied the chain change and successful reply. This verifies
the host transfer only.

Native `extract` reproduced the RBF above byte for byte from Terasic's
JIC, the archived raw readback and the Quartus readback JIC. The latter
two came from `xz -dc` over standard input. All three passed native
boot simulation. For HPS-first, the release JIC matched the 868,352-byte
v0.5 reference and the local RPD and JIC produced identical 843,776-byte
images.

## FPGA-first boot over JTAG, 26 December 2026

After a clean Linux halt I used the C program at 15 MHz to boot the
factory RBF above. Recording `20261226-111216-bbxwhxlq` starts with
both TAPs. Command 5 replied on poll 2,376. Only the FPGA was visible
on rediscovery. All 26 blocks matched the RBF through byte 1,761,280.
The two CONFIG_STATUS replies show why the loader waits for INIT_DONE.

```
00006000 10000000 00190101 C0000089 00000001 00000000 0000000F
00006000 00000000 00190101 C0000089 00000003 00000000 0000000F
```

The first reply had CONF_DONE set in CONFIG. The second had both
CONF_DONE and INIT_DONE set in IDLE. The console showed Terasic's SPL
(`Jun 27 2025 - 09:44:12 +0800`), 1 GiB LPDDR4, successful DDR
initialization and all four FIT checks passing on the boot from MMC1.
I stopped autoboot at the U-Boot prompt before the SD boot script ran.

I then loaded `v0.5.hps.rbf` at 15 MHz (`20261226-111258-ayl7gr8z`).
Only the FPGA was visible both before and after command 5, which replied
on poll 2,220. All 22 blocks matched through byte 868,352. The first
CONFIG_STATUS reply had CONF_DONE set and INIT_DONE clear in CONFIG.
After checking the FAT directory for a pending flash write I ran `bootd`.
Debian came up with the timing 0.14 core, PTP at 400 MHz and no failed
units. Flash still held base 0.3. The hashes of fpga.rbf, boot.scr and
u-boot.itb were unchanged. Neither load needed a retry or a power cycle.

Both recordings exercised the two [JAM retry cases](#flow-and-program-loop).
The initial flow query returned ready at offset zero. After a block,
the next request depended on bits 36..32 of the busy reply.

| Bits 36..32 | Next request | Factory | HPS-first |
|---|---:|---:|---:|
| 0x10 | 0 | 147 | 162 |
| 0 | 1 | 18 | 16 |

The first busy reply in both was `0x1000002041`. These runs show that
the rule works on the board. They don't establish what bit 36 means.
The captures had 5,622 and 4,242 USB records respectively, with zero
kernel drops. Replaying the recorded replies with `sim.replay_native.verify`
and SYNC tokens `0xaebc4ad8` and `0x61d501e7` reproduced all 2,478,141
and 1,568,749 outgoing MPSSE bytes respectively.

## JAM investigation, 26 December 2026

**The same configuration algorithm covers both boot orders and the
FPGA-only design.** The differences that matter here are the chain
during reconfiguration and what counts as completion. JAM itself has
no boot-order branch for either. This comparison covers Quartus Pro
26.3.0 build 114, JAM 2.0 algorithm 68, the [peer](python/sim/peer.py),
[mailbox](agilex.c) and [transfer loop](hps_boot.c) at `61f16b315fac` and
[OFL](https://github.com/trabucayre/openFPGALoader/blob/6fa658bc3976357ec0602d74a9c22cab791223a6/src/altera.cpp#L1038-L1304)
at `6fa658bc3976`. All new runs were offline. Board results below are
from the earlier recordings.

The later local OFL integration revision `3037a4f30b33` adds DE25 and
Arm detection, preserves RBF bit order in verbose mode and propagates
Agilex programming failures to the CLI. The mailbox, flow and completion
routines compared below are unchanged. In particular, the caller can
only propagate a status failure if the completion routine detects it.

### Generating and checking the inputs

[Altera's JTAG notes, section 5.7.3.1](https://docs.altera.com/r/docs/813773/26.3/device-configuration-user-guide-agilex-5-fpgas-and-socs/jtag-implementation-considerations?contentId=e64CBz_hQYTUzS18~exl0g)
list JAM and JBC as JTAG alternatives and call for CONFIG_STATUS.
`quartus_pfg -l` distinguishes ASCII JAM from binary JBC. Use PFG.
`quartus_cpf --help=jam` lists SOF, POF, CDF, JIC and EKP, but CPF
rejected these A5EB013B SOFs (20687) and both RBFs (213023).

From the repository root with the archived readback and native binary
above, the following reproduces the two primary comparisons.

```sh
export PATH="$HOME/altera/26.3/quartus/bin:$PATH"
mkdir -p work
d=$(mktemp -d "$PWD/work/jam.XXXXXXXX")
cp v0.5.hps.rbf "$d/"
xz -dc ../de25-nano-notes/factory/factory-readback.bin.xz |
    build/de25-nano-jtag extract - "$d/factory.rbf"
cd "$d"
export TMPDIR="$PWD"
for f in v0.5.hps.rbf factory.rbf; do
    quartus_pfg -i "$f"
    quartus_pfg -c "$f" "pfg-$f.jam"
    bits=$((8 * $(stat -c %s "$f")))
    grep -Fx "BOOLEAN J2[$bits] = @" "pfg-$f.jam" || exit 1
done
```

**Check the payload even on exit 0.** In this build environment, with
`TMPDIR` unset, PFG reported success but emitted 31 KiB scripts with
the correct byte count and an empty `J2[0]` for both RBFs and the
blink SOF. Repeating the release conversion with the scratch directory
as `TMPDIR` gave all 6946816 bits. The declaration check catches this
failure. It does not verify the contents.

| RBF | PFG part and order | Sections | Bytes | SHA-256 prefix |
|---|---|---|---:|---|
| `v0.5.hps.rbf` | A5EB013BB23BE4SCS, HPS_FIRST | CMF HPIO HPS | 868352 | `bf3372d9311d` |
| `factory.rbf` | same, HPS_AFTER_INIT_DONE | CMF IO HPS CORE | 1761280 | `526462fb209c` |
| `blink.rbf` | same, HPS absent | CMF IO CORE | 974848 | `29e43e6cdcc5` |
| `m16.rbf` | A5EC008BM16AE4S, HPS absent | CMF IO CORE | 974848 | `16e0b175e5cf` |

For the controls, copy the A5EB013B `blink.{sof,qsf,sv,sdc}` files
into the scratch directory. The design is a 27-bit free-running counter
with bit 26 on an LED, a 10 ns input clock and a false path to the LED.
The existing SOF and the M16 rebuild used the same RTL and SDC.
The M16 project used Agilex 5, the part above, 3.3-V LVCMOS clock
(termination off), 1.1-V output and linear power format N = −12.
The fitter's AH27 and B10 were assigned explicitly to clock and LED
for file generation only. This is an offline test design without
Reset Release IP or verified AXE5000 wiring. The part matches OFL's
`4369c0dd` entry. The build needed host licence access.

```sh
quartus_pfg -c blink.sof blink.rbf
quartus_pfg -c blink.sof blink.jam
mkdir m16
cp blink.sv blink.sdc m16/
echo 'PROJECT_REVISION = "blink"' > m16/blink.qpf
sed -e 's/A5EB013BB23BE4SCS/A5EC008BM16AE4S/' -e '/^set_location_assignment/d' \
    blink.qsf > m16/blink.qsf
echo 'set_location_assignment PIN_AH27 -to pll_refclk_100' >> m16/blink.qsf
echo 'set_location_assignment PIN_B10 -to fpga_user_leds[0]' >> m16/blink.qsf
(cd m16 && quartus_sh --flow compile blink)
quartus_pfg -c m16/blink.sof m16.rbf
quartus_pfg -c m16/blink.sof m16-sof.jam
quartus_pfg -c m16.rbf m16.jam
```

Checked `quartus_pfg -i` against the JAM target, `J1` byte count and
`J2` bit length. Decoding `J2` (ACA, six-bit characters low bits first,
then the STAPL decompression used in Linux `drivers/misc/altera-stapl/altera-comp.c`)
gave byte-for-byte RBF matches, including both SOF conversions. Comparing
from `DATA TEMP_DATA` to EOF left only the SYNC request, echo and CRC
different. Regenerating the same RBF changed the token too.

Additional conversion checks with the baseline SOF in
[build-previous](build-previous) copied to `base.sof` and the sibling
Debian build's `out/u-boot/u-boot-spl-dtb.hex` copied to `spl.hex`:

```sh
quartus_pfg -c base.sof embedded.jam -o hps_path=spl.hex
quartus_pfg -c base.sof split.rbf -o hps_path=spl.hex -o hps=on
quartus_pfg -c split.hps.rbf split-hps.jam
quartus_pfg -c split.core.rbf split-core.jam
```

Both `embedded.jam` and `split-hps.jam` carried the same local phase 1
(843776 bytes, `65042580b2e3`), different from the release. `split-core.jam` carried the
1171456-byte phase 2 (`4cd8fd356834`), still marked HPS_FIRST.
The bare SOF lacked an SPL (19192). Combining `hps=on` with JAM
output failed (19511). A complete FPGA-first SOF also worked directly
(`quartus_pfg -c golden.sof pfg-golden.sof.jam`, restored
`golden_top_hps.sof`, RBF `853874db9dfb`). PFG rejected the raw
factory BIN (19516). `quartus_pfg -c factory.jic factory.jic.jam` on
Terasic's JIC generated flash actions and a 454656-byte CMF/IO helper
for CONFIGURE. Extract the factory RBF for a volatile boot comparison.

### Running the algorithm and identifying the target

For playback, copy the setup from [python/sim/probe](python/sim/probe) into the
private work directory and run the copy with `python/sim/isolated`. Keep its
Simulator-only cable check. In that namespace substitute
`quartus_jli -c 1 -a CONFIGURE /work/<dir>/pfg-v0.5.hps.rbf.jam` for
the programmer line. For the native comparison use the original
`quartus_pgm` command with the corresponding RBF. `python/sim/series` alone
runs only that native path.

In a private copy of the peer, select the matching RBF for byte checks,
log the extra bit instead of requiring lookahead, and count IR 202 DRs.
For JAM, use the ID in the JAM, reply to the initial pair with raw 3
and use the seven-word IDLE reply from the live Quartus boot (word 4
= 1). Vary one reply at a time below. Native tests used the PFG IDs
and normally left the pair unanswered. Full-accept JAM runs had 17,
30 and 18 blocks for release, factory and M16 respectively. Native
runs had 8, 9 and 8. All matched the corresponding bytes. These are
host tests with synthetic replies, with no evidence of SPL execution.

1. `CONFIGURE` runs `L20` then `L27`. `L39/L108` selects IR 006,
   waits 5 µs in IR pause, goes idle, waits three clocks and reads
   IDCODE. The JAMs expect `c362c0dd` and `c369c0dd`. PFG reports
   `4362c0dd` and `4369c0dd`. The installed `devices/programmer/pgm_parts.txt`
   lists the high-bit-set IDs with `7fffffff`, but `L108` compares
   the complete entry. Simulating the DE25's actual ID caused JAM
   exit 6 before any mailbox command. Changing just bit 31 passed.
   Enabling `-e DO_IGNORE_IDCODE_ERRORS` also passed in simulation.
   Do not disable identification in a loader.
2. `L27` selects the generated target and calls `DJ0`. There is no
   IR 017 in this path. Native Quartus read it twice before the pair
   and once after status, even on M16. The two initial reads each
   returned `b0100181` in the Quartus, 1 MHz standalone and C boot
   recordings. Substituting all ones for either initial zero in the
   single-TAP peer still let native Quartus finish. This leaves the
   register's function and possible side effects open.
3. `J61/J62` build IR and DR from a fixed device list. For two TAPs
   use `quartus_pfg -c dual.cdf chain-dual.cdf.jam`, with a JESD32A
   JTAG CDF, default manufacturer 6E, `ARM_CORESIGHT_SOC_600` first
   (Ign, OpMask 0), `A5EB013BB23BCS` second (Cfg, OpMask 1,
   `./v0.5.hps.rbf`). This also worked with `blink.sof`. The initial
   IR was `3806` with a 64-bit ID read. Thereafter static Arm BYPASS
   gave 14 IR, 35 mailbox, 38 flow and `8N + 66` program bits.
   One TAP gave 10, 34, 37 and `8N + 65`. There is no FTDI padding
   in these counts. Dropping Arm at the first response capture after
   selecting 202 for command 5 still delivered the reply. JAM then
   sent 14-bit `3e08`, selecting `3e0` on the remaining 10-bit TAP,
   and failed (10). It never rescanned. This injected timing differs
   from `peer.py` dual mode, which removes Arm on a later reset.

### Mailbox in transmission order

`DJ0` calls `J88` for each exchange. `J89` selects 201, scans zero
and interprets the low 12 captured bits as occupancy, sending up to
`16 − occupancy` words before checking again. The data writes have
no capture test. `J97` selects 202 **once** and shifts zeros throughout
the reply. Both routines request 16 idle clocks after each IR and DR.
Values below are raw 34-bit words, low slice of each JAM array first.

| Exchange | TDI after space check | Expected TDO / mask | Initial budget |
|---|---|---|---:|
| Initial pair | `300000000 200000000` | `3 / 3fdfffffd` | 50 |
| SYNC | `1f0001001` then `200000000 OR token` | `3c0004001 / 3fdfffffd` then `((token << 2) OR 3) / 3fffffffd` | 50 |
| Request | `200000005` | `3 / 3fdfffffd` | 300 |
| Status | `200000004` | five comparisons below | 75 |

* No separate pre-drain. For the pair and SYNC, a valid mismatch
  consumes budget like an empty poll. A stale raw 7 before the pair's
  3 was skipped. A stale matching word could satisfy the test.
  The masks require valid, ignore final and, except for the echo,
  ignore raw bit 25. Raw `2000001` alone passed the pair. SYNC uses
  a token fixed at generation, e.g. `c08cf114` then `22859e06` in
  two conversions of v0.5. Only the 32-bit echo payload must match
  exactly.
* Each space probe and each retryable miss decrements the same
  budget. A match advances without decrement. Retryable reply misses
  with budget left wait 20000 µs each. With one space probe, silence
  gave 49 polls for the pair and 74 per status. Command 5 thus allows
  299 empty polls with 298 such waits (5.96 s requested), independent
  of clock and host overhead. Exhaustion gives 23 without valid data,
  11 with it. These are script choices, not timing requirements.
* Command 5 accepted raw 1 (no final flag) and also `2, 0, 3` in
  sequence. A valid mismatch such as raw 7 immediately sets 11 and
  drains to the first invalid scan, without the retry budget or
  20 ms wait. No program data followed. Native Quartus reported
  18952 on this rejection without a status query.
* JAM silence on the pair stopped SYNC and led to diagnostic status
  and exit 23. Native Quartus instead proceeded after 6400 polls
  with silence, 6528 with raw 7 followed by silence, or 128 with raw
  3. The board returned 3 on poll one. These results show a native
  wait with a way to continue. They do not establish what the pair
  does inside the SDM.

### Flow and program loop

`J127` calls `J125` before sending data and after each block. Every
call reselects IR 208, shifts **37 bits**, tests error bit 1 first
(exit 10), then busy bit 0. Bits 31..2 give an absolute word count.
Multiply by four for bytes. Bits 36..32 form a separate field whose
meaning is open. The first TDI is 7, repeated on initial busy. Later
start with 0. After busy send 1 if the high field was zero, otherwise
0. Setting just bit 32 on a busy reply changed that retry from 1 to
0. The script allows 6000 flow scans before a timeout (23), resetting
the count after every program scan.

On ready, stop at exact image length. Otherwise resume at the reported
offset. A nonzero initial 4096 skipped the first 4096 bytes in the
model. JAM starts at 4096 bytes, halves once after busy down to 4096,
doubles after a non-busy query up to 65536 (`J120` is in bits), and
clips to remaining data. After sending 8192 at 4096, a short reply of
8192 led to 16384 at 8192. An unchanged 4096 led to 16384 at 4096.
There is no explicit interval check, stall bound or overall deadline.
Busy timeout alone cannot bound repeated ready replies without progress.

IR 002 uses the [program prefix](PROTOCOL.md#flow-and-program-registers). `J127` copies exactly the selected
RBF bits into `J121` on one TAP, then extends the scan by one without
assigning that bit. All 17 release extra bits were zero on full
acceptance, even though the next byte after block one was odd.
Injecting busy once at `0x5f000` shrank the next block to 32768.
Its extra bit was **one**, retained from `0x57000` in the preceding
65536-byte block. The next file byte at `0x67000` had bit 0 clear.
Native Quartus instead matched lookahead on all 18 recorded board
blocks, including retransmissions, with zero at EOF. No test here
isolates what hardware requires of this bit.

### Status and error exits

`DJ0` saves the earlier result, clears it for `DJ21` diagnostics even
after a mailbox or flow failure, then restores any earlier error.
`DJ21/DJ31` issue up to 15 status requests, waiting 100000 µs **before
each**, including the first. `J97` compares the first five valid scans
in order. Word indices include the header.

| Word | Raw expected / mask | Effective check |
|---|---|---|
| 0 | `4001 / 3fc003ffd` | Valid, header zero outside raw bits 14..25. Length need not be six |
| 1 | `1 / 3fffffffd` | Valid, state IDLE |
| 2, 3 | `1 / 1` each | Valid only, no version or nSTATUS test |
| 4 | `7 / 5` | Valid and CONF_DONE, no INIT_DONE or SEU_ERROR test |

A valid mismatch fails that comparison immediately. On mismatch or
after five matches, drain valid scans to the first invalid one. There
is no explicit limit on this drain. Final bits never delimit the
message here. Seven words took eight scans. Five words under the same
header also passed. Clearing the pin word or setting SEU_ERROR each
passed separately. `DJ31` copies just five words into `DJ38`. Later
references to slots 5 and 6 cannot supply fresh error details.

`DJ55` ends on a match. Otherwise `DJ31` clears the comparison error
and `DJ56/DJ59` fail early with 11 if header length bits 24..14
(raw) are nonzero and state is not CONFIG. Thus IDLE with CONF_DONE
clear failed on the first ordinary seven-word reply. CONFIG followed
by IDLE succeeded on request two. Repeating the **exact seven words**
from the successful C boot gave 15 requests and exit 11, despite
CONF_DONE being set. Native Quartus also made 15 requests on that
constant reply and reported 18948. A persistent simulated state
does not tell us how long the board stayed in CONFIG.

On the last mismatch `DJ58` tests only for nonzero state before calling
`DJ61` (CONF_DONE diagnostic, 11). Fourteen CONFIG replies followed
by IDLE with CONF_DONE **still clear** yielded exit 0. Total status
silence in the release run produced 15 queries and exit 11. Beware
stale data since `J97` writes only valid captures into the shared
`J82`. None of these retries resubmitted command 5 or the payload.
`J127` leaves idle with 16 extra clocks. `L93/L458` selects BYPASS
(`3ff`) on ordinary success and error paths, reports the result and
`L27` exits. No automatic reload or rollback was seen.

### Implications for OFL

| Point | Generated JAM | Native Quartus and board evidence | Standalone C | OFL at `6fa658bc` |
|---|---|---|---|---|
| Start | No 017, requires pair match | Two 017 reads, waits but tolerates silent model, board returned 3 | Reads 017, discards 128 pair polls | No 017, requires match |
| SYNC and request | Generated token, timed retries, stays on 202 | Changing token, board request poll 770 | Random token, framed replies, board poll 2232 | Fixed `7e2da938`, JAM masks, 50 polls per early word and 300 for request, 16 clocks per scan |
| Chain | Static | Rediscovery, Arm disappeared | Keeps 202 then reprobes | Keeps 202 but no reprobe in Agilex path |
| Flow | 37 throughout, 4–64 KiB, busy controls size | 37 on one TAP, 38 with Arm, 39 padded on board. Grew beyond 64 KiB | 37 in 39, 4–512 KiB, bounded stalls | First 34 unchecked, then 37, 4–64 KiB based on full acceptance, no busy or stall limit |
| Completion | IDLE and CONF_DONE comparison with retry exceptions | Native accepted IDLE and word 4 = 1 on all three models. Recorded SPL also ran with CONFIG | [Section 7](PROTOCOL.md#transfer-and-completion), INIT_DONE additionally for FPGA-first | Loops while valid, stops on first invalid even before header, selects BYPASS and returns success |

**General fixes.** Use and check 37 bits from the first flow scan.
Separate flags and high field from the offset, bound busy and stalls,
validate the accepted range and resend from the exact offset. Keep
202 selected, use a fresh echo, account for pending words, bound waits
by elapsed time as well as scans and surface rejection. Parse a complete
status reply and preserve transfer errors through diagnostics and cleanup.
The board poll counts exceed 300 at the recorded rates. They cannot
predict OFL's elapsed time per poll.

**SoC work.** Rediscover the chain after acceptance before issuing a
new IR. Distinguish phase 1 from FPGA-first and phase 2 when interpreting
completion. Retain the demonstrated CONFIG allowance for HPS-first.
**Hardware follow-up.** The [FPGA-first trial](#fpga-first-boot-over-jtag-26-december-2026)
confirmed INIT_DONE and SPL output on the UART. Measure Arm removal
timing and isolate the need for 017, the pair,
the extra bit and specific delays before relaxing or imposing them.
OFL shares code with Agilex 3. The evidence here covers Agilex 5 only.
