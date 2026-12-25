# DE25-Nano USB-Blaster III and Agilex 5 JTAG

Working notes, 25–26 December 2026. Both Quartus and the standalone
loader booted a temporary HPS image on the board without writing QSPI.
See [HANDOFF.md](HANDOFF.md) for the boot sequence and prerequisites.

## Protocol stack

The host builds a sequence of operations from the top down. On a status
read the SDM returns a message, the FPGA TAP shifts it out, the FT4232H
samples the bits, and the USB endpoint returns packets to the host.
Each layer below defines the units used by the next one. Hexadecimal
values in packet and scan examples are in transmission order unless
shown as integers.

| Layer | Interface | Native implementation | Python reference |
|---|---|---|---|
| [1. USB](#1-usb-transport) | Control requests and bulk transfers | [usb.c](c/usb.c) | [Cable](de25_jtag.py) |
| [2. FTDI](#2-ftdi-channel-a) | Channel setup and payload stream | [ftdi.c](c/ftdi.c) | `connected`, `packet_data` |
| [3. MPSSE](#3-mpsse-command-stream) | Clock sequences and sampled bits | [mpsse.c](c/mpsse.c) | `connected`, [shift and sample](hps_boot.py) |
| [4. JTAG](#4-jtag-scans) | Whole-chain IR and DR scans | [jtag.c](c/jtag.c) | `shift`, `instruction`, `data_scan` |
| [5. Chain](#5-de25-nano-chain) | FPGA instructions and register values | [chain.c](c/chain.c) | `decode_ids`, `Loader.select`, `Loader.scans` |
| [6. Agilex](#6-agilex-configuration) | SDM requests, flow control and program blocks | [agilex.c](c/agilex.c) | `query`, `Loader.command`, `flow`, `block` |
| [7. HPS boot](#7-hps-boot) | Image layout, transfer and completion for both boot orders | [image.c](c/image.c), [hps_boot.c](c/hps_boot.c) | HPS-first only, `check_image`, `Loader.transfer`, `boot` |

The reference describes the standalone driver. Observations from Quartus,
the simulator and live runs are distinguished in the [experiment log](#evidence).
Clock counts, polling limits and block sizes reproduce working host
behaviour. They have not been established as hardware minima or maxima.

## 1. USB transport

The 09fb:6026 bridge exposes the JTAG engine on interface 0, FTDI channel
A. Bulk OUT is 02, IN is 81. The HPS serial console is interface 2 at
115200 baud. The standalone scanner claims interface 0 only.

Match exactly one high-speed device by VID/PID and optional serial.
Claim interface 0 without resetting the device or detaching any kernel
driver. Send vendor control requests with bmRequestType 40 and wIndex
1. A short bulk write fails the session. Repeating it could shift a
prefix twice. The host sets a one-second write timeout and bounds each
logical read at two seconds.

## 2. FTDI channel A

Every high-speed IN packet begins with two status bytes, even when
there is no payload. Strip them from **each packet**, including short
packets. Accumulate the remaining bytes until the expected response
length is reached. MPSSE command boundaries need not coincide with USB
transfers.

Send these six vendor requests in order. The pairs are
`(bRequest, wValue)` in hex. They reset channel A, purge TX and RX,
set latency to 2 ms, reset bit mode and select MPSSE.

    (00,0000) (00,0002) (00,0001) (09,0002) (0b,0000) (0b,0200)

## 3. MPSSE command stream

After enabling MPSSE, verify synchronization before enabling the JTAG
mux. The setup and teardown bytes below follow the standalone capture.

1. Send `84 aa`. Require `fa aa` after the FTDI status bytes.
2. Send `97 8a 8d 80 ba 5b 86 1d 00 85`. The GPIO pair ba/5b drives
   ADBUS4 high. The clock divisor 29 gives 1 MHz. Quartus also uses
   divisor 1 (15 MHz) during discovery. The lower speed sufficed.
3. After the scan send `80 6a 9b`, the GPIO state observed at close.
   This drives ADBUS4 low. The assignment of this pin to JTAG enable
   agrees with the [board patch](https://github.com/cramt/agilex5-re/blob/8a740ca/tools/board/openfpgaloader-a5eb013b.patch).
   We have not isolated the roles of all the other GPIO pins.

The engine samples on the rising edge and transmits least significant
bit first. Byte commands carry a little-endian 16-bit count minus one,
then that many data bytes. Bit commands carry a one-byte count minus
one and one data byte. Partial replies are left aligned in a byte.

| Write | Write and sample | Unit |
|---|---|---|
| `19` | `39` | Whole bytes on TDI |
| `1b` | `3b` | Remaining bits on TDI |
| `4b` | `6b` | TMS sequence in bits 0–6, constant TDI in bit 7 |

`87` requests immediate delivery of buffered input. A batch of 128
polls plus one instruction produces 771 payload bytes, which span at
least two USB packets. Programming uses write-only shifts so the FTDI
receive queue cannot fill with discarded samples.

A partial OUT transfer may leave the adapter expecting more data.
The native driver then resets and purges channel A, verifies MPSSE
sync again, and only then sends the clock and mux cleanup commands.
An interrupt takes effect between batches. These cleanup paths are
tested by fault injection. They cannot undo a partially loaded image.

## 4. JTAG scans

A scan exchanges a bit vector with a shift register. It starts by
capturing the target value. Each shift clock accepts one input bit
and returns one captured bit. Update-IR installs an instruction that
selects the data register for subsequent DR scans. Update-DR commits
the submitted data according to that instruction. The corresponding
capture took place before the update, so a command reply requires a
later scan.

The table gives TMS in chronological order. Ordinary scans start and
end in Run-Test/Idle.

| Operation | TMS | Effect |
|---|---|---|
| Enter Shift-IR | `1100` | Select DR, select IR, capture IR, shift IR |
| Enter Shift-DR | `100` | Select DR, capture DR, shift DR |
| Shift all but the last bit | `0` per clock | Stay in the shift state |
| Finish either scan | `110` | Shift the final bit into Exit1, update, return to idle |

Of the three samples on exit, only the first belongs to the register.
For a 39-bit scan the adapter receives four complete bytes, six bits
in a partial byte and three samples on exit. The standalone driver
inserts seven idle clocks after an instruction and after a scan group.
It can queue an entire batch before requesting input.

## 5. DE25-Nano chain

Serial data goes from the adapter through the optional Arm TAP and
then the FPGA TAP back to the adapter. Both TAPs follow the same TMS
sequence. IDCODEs emerge in the reverse of this physical order.

### IDCODE read

Quartus scan records 1406 and 1408. The first two MPSSE commands clock
TMS with TDI high. Six ones reset the TAPs. Then 1,1,0,1,0,0 takes them
to Shift-DR. Command 39 shifts 16 bytes, least significant bit first.
The standalone scanner ends via Update-DR, TAP reset and idle. No
instruction register write is needed to identify the devices.

    OUT  6b 05 bf 6b 05 8b 39 0f 00 ff c0 ec 0f ff ff ff ff ff ff ff ff ff ff ff ff
    IN   fc ff dd c0 62 43 77 64 a0 4b ff c0 ec 0f ff ff ff ff

The first two IN bytes are TMS samples. The next eight give 4362c0dd
(Agilex 5) then 4ba06477 (ARM CoreSight SOC-600), little endian.
The input marker returns after 64 bits. Quartus numbers devices from
TDI, so ARM is 1 and FPGA is 2. Test the marker as well as the IDs.
After command 5 the standalone scan returned just 4362c0dd and the
marker after 32 bits. Quartus saw ARM back after the transfer.

### Targeting the FPGA

The FPGA IR is 10 bits. With Arm present, append four ones to the
instruction to select Arm BYPASS. This gives 14 bits of IR storage and
a captured IR of `0x401`. The FPGA alone returns `1`. BYPASS adds one
bit of DR storage. For example, FPGA instruction `0x201` becomes
`(0xf << 10) | 0x201 = 0x3e01`.

For the standalone driver's short DR scans, let `a` be 1 when Arm is
present and 0 otherwise. A register of width `w` uses 39 clocks. Shift
in `value << (39 - w - a)` low bit first, then extract the low `w` bits
of the result. This accounts for leading padding and the trailing Arm
bypass bit. Long program scans use their own length.

## 6. Agilex configuration

| FPGA IR | DR width | Purpose |
|---|---|---|
| `017` | 32 | Two reads before configuration, semantics unknown |
| `201` | 34 | Send SDM mailbox words |
| `202` | 34 | Poll for SDM replies |
| `208` | 37 | Query configuration flow control |
| `002` | Variable | Stream a program block |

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

| Word | Value | Quartus interpretation |
|---|---|---|
| 0 | 00006000 | OK, six following words |
| 1 | 00000000 | IDLE |
| 2 | 001a0300 | version |
| 3 | c0000089 | AS_FAST_POR, nSTATUS and nCONFIG high, OSC_CLK_1 |
| 4 | 00000003 | CONF_DONE and INIT_DONE high, SEU_ERROR clear |
| 5 | 00000000 | error location |
| 6 | 0000000f | error details, present even on this successful read |

### Requesting configuration

Read IR `017` twice with zero DR inputs. Submit `300000000` and
`200000000` under IR `201`, then drain 128 reply scans. The meaning of
the initial pair is unresolved. Perform SYNC with a fresh token and
require an exact echo. Send `200000005` and require a single final
zero word. Keep IR `202` selected between batches because the Arm TAP
can disappear before the reply. The boot path allows 128 batches of
128 scans with a three-second deadline checked between batches.
After acceptance wait 50 ms and repeat IDCODE discovery. Retry an
unrecognized chain for up to three seconds before failing.

### Flow and program registers

Send 7 under IR `208` before the first block and 0 after each block.
Bit 1 indicates failure. While bit 0 indicates busy, reselect the same
instruction and send 1. Limit each query to 512 attempts and check a
three-second deadline between attempts. When both flags are clear the
result is the absolute byte offset accepted by the SDM.

Select IR `002` and verify Capture-IR before sending the block. Shift
`ff ff ff ff 00 2a 7e a1`, followed by the image bytes and bit 0 of
the next byte (zero at end of image). Append an Arm bypass bit if
needed. An N-byte block therefore occupies `8N + 65 + a` DR clocks.
Remain in Shift-DR across the driver's 32 KiB USB chunks.

## 7. HPS boot

The native program converts the input into one contiguous RBF before
opening USB. The boot order follows from the section sequence.

| Order | RBF sections | Fabric configuration |
|---|---|---|
| HPS-first | CMF, HPIO, HPS | U-Boot supplies the matching core later on this SD card. |
| FPGA-first | CMF, IO, HPS, CORE | The SDM configures the fabric before starting the HPS. |

The Python reference takes an HPS-first RBF directly. Both programs
limit the RBF to 16 MiB. A core-only file lacks the HPS section. The
first header is at offset `0x400` within CMF, subsequent headers at
the start of each section. The little-endian magic is `0x97566593`,
the length is at +8 and the four-byte tag at +12. Lengths must be
nonzero multiples of 4 KiB and exactly cover the file. CMF is at most
512 KiB. Use trusted images. These checks establish the layout only.

### From flash to a JTAG image

For a raw dump or RPD, the first 2 MiB must contain four identical
512 KiB CMF slots padded with FF. Section data resumes at `0x200000`.
Reverse the bits in each byte if the header magic indicates the opposite
bit order. Accept a file ending exactly at the last section or a complete
16 MiB flash image with an erased FF tail. Keep one CMF up to its declared
length and append the sections from `0x200000`. The RBF contains neither
the redundant copies nor any flash padding.

The supported JIC wrapper starts with `JIC\0`, a little-endian 32-bit
version of zero and a 32-bit field count of eight. Each distinct field
has a 16-bit tag and a 32-bit byte length followed by its value. The
native reader accepts up to 4096 bytes of wrapper overhead.

| Tag | Observed value required by the reader |
|---|---|
| 2 | NUL-terminated `A5EB013BB23BCS` (release), `A5EB013BB23B` (Terasic) or `A5EA013BB23B` (readback) |
| 27 | NUL-terminated `MT25QU128` |
| 28 | Little-endian values 0, 0, 134217728 and 1 of widths 16, 32, 32 and 16 bits, then 16 MiB of flash data |

Reverse the bits in each payload byte before applying the raw dump
rules. These constraints describe the files examined here. The reader
does not authenticate them or validate container checksums.

### Transfer and completion

Keep discovery, configuration request and rediscovery at 1 MHz. The
transfer may switch to 15 MHz until the final status read. Require an
initial offset of zero. Start with 4 KiB blocks and double on progress
up to 512 KiB. Halve on busy or no progress, with a 4 KiB floor. Reject
offsets outside the submitted interval. Resume at the exact accepted
offset, retransmitting any unaccepted suffix. Stop after eight consecutive
stalls or when the transfer deadline expires between blocks. Python
uses 120 seconds. C uses the greater of 120 seconds and three times
the nominal image shift time. At 1 MHz the 16 MiB limit already
requires 134.2 seconds before retransmissions.

After the whole file is accepted, read CONFIG_STATUS. Require seven
words including header `0x6000`. For phase 1, apply the checks from
[Altera TF-A](https://github.com/altera-fpga/arm-trusted-firmware/blob/09c4dc6628810d8570af69db43918d344f9e80e9/plat/altera/soc/common/drivers/mailbox/socfpga_mailbox_client.c#L228-L258)
with `init_done` false. Indices here include the mailbox header.

| Word | Required value |
|---|---|
| 1, state | IDLE (`0`) or CONFIG (`0x10000000`) |
| 3, pins | nSTATUS (bit 31) set |
| 4, functions | CONF_DONE (bit 0) set and SEU_ERROR (bit 3) clear |

For HPS-first, INIT_DONE (bit 1 of word 4) can still be clear when SPL
starts. For FPGA-first, C additionally requires INIT_DONE. While waiting
for CONF_DONE or INIT_DONE it sleeps 10 ms between CONFIG_STATUS requests,
checking a three-second deadline between calls. Invalid state, low
nSTATUS or SEU_ERROR fails immediately. Polling never resends the image.
Confirm SPL, DDR and the SD boot independently on the UART. The later SD
boot script may consult QSPI even though this load leaves flash intact.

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
Run `python3 decode.py DIRECTORY` to check and decode one offline. Output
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

## Quartus simulation, separate from the board measurements

Quartus Pro 26.3 includes a Simulator cable. The scripts in sim/ run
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
  [phase 1 completion checks](#7-hps-boot) now also cover CONFIG. The purpose of IR 017 remains open.
* Run `./de25-nano-jtag boot --simulate v0.5.hps.rbf` for the Python
  cable model, or `sim/isolated /sim/probe boot dual` to observe the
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
  `python3 decode.py DIRECTORY --image v0.5.hps.rbf` to verify each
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

The following is inferred from the boot script. The hardware trials used
working project flash. A volatile HPS load requires the SDM to respond
over JTAG. It can supply phase 1 without repairing the stored image.
Full U-Boot and Debian still require working SD boot files in this setup.

In the sibling project's `packages/boot/boot.cmd`, a nonzero QSPI clock
indicates direct flash access. If the script reads flash successfully,
it expects HPIO at 0x200000. The factory image has IO there instead
(see `how-it-works.md`), so the script skips the core even if it matches
the temporary HPS image. If the probe or read fails the script attempts
the core unchecked. With SDM ownership it skips the core and a pending
`write-on-boot.rpd` can trigger a flash write. Check for that file first.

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
python3 -m sim.replay_native /var/tmp/de25-nano-jtag v0.5.hps.rbf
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

## Native driver on hardware

### IDCODE and CONFIG_STATUS

With the C driver at `2ffbdad`, recording `20261225-234244-h9ca8bdb`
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

The executable at `2ffbdad` reported a failure because it required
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
the host transfer only. No factory image was loaded on hardware.

Native `extract` reproduced the RBF above byte for byte from Terasic's
JIC, the archived raw readback and the Quartus readback JIC. The latter
two came from `xz -dc` over standard input. All three passed native
boot simulation. For HPS-first, the release JIC matched the 868,352-byte
v0.5 reference and the local RPD and JIC produced identical 843,776-byte
images.

For a live factory test, stop at U-Boot to avoid loading a second core.
With the Arm debug port disabled, the FPGA may be the only visible TAP.
Native `scan` and `boot` accept this chain. Standalone `status` still
requires both TAPs.
