# DE25-Nano USB-Blaster III and Agilex 5 JTAG

This reference describes how to identify the DE25-Nano JTAG chain,
read configuration status and send a volatile boot image to the Agilex 5
Secure Device Manager (SDM) through the on-board USB-Blaster III.
The JTAG load interrupts the processor and leaves QSPI flash intact.

See the [README](README.md) for board setup and the
[investigation log](EVIDENCE.md) for captures, tests and open questions.

## Protocol stack

The host builds a sequence of operations from the top down. On a status
read the SDM returns a message, the FPGA TAP shifts it out, the FT4232H
samples the bits, and the USB endpoint returns packets to the host.
Each layer below defines the units used by the next one. Hexadecimal
values in packet and scan examples are in transmission order unless
shown as integers.

| Layer | Interface | Native implementation | Python reference |
|---|---|---|---|
| [1. USB](#1-usb-transport) | Control requests and bulk transfers | [usb.c](usb.c) | [Cable](python/de25_jtag.py) |
| [2. FTDI](#2-ftdi-channel-a) | Channel setup and payload stream | [ftdi.c](ftdi.c) | `connected`, `packet_data` |
| [3. MPSSE](#3-mpsse-command-stream) | Clock sequences and sampled bits | [mpsse.c](mpsse.c) | `connected`, [shift and sample](python/hps_boot.py) |
| [4. JTAG](#4-jtag-scans) | Whole-chain IR and DR scans | [jtag.c](jtag.c) | `shift`, `instruction`, `data_scan` |
| [5. Chain](#5-de25-nano-chain) | FPGA instructions and register values | [chain.c](chain.c) | `decode_ids`, `Loader.select`, `Loader.scans` |
| [6. Agilex](#6-agilex-configuration) | SDM requests, flow control and program blocks | [agilex.c](agilex.c) | `query`, `Loader.command`, `flow`, `block` |
| [7. HPS boot](#7-hps-boot) | Image layout, transfer and completion for both boot orders | [image.c](image.c), [hps_boot.c](hps_boot.c) | HPS-first only, `check_image`, `Loader.transfer`, `boot` |

The scan lengths below distinguish FPGA register bits, Arm bypass bits
and adapter padding. Clock rates, idle counts, block sizes and timeouts
describe the standalone loaders. Hardware limits may differ.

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
mux. Use the following setup and teardown sequence.

1. Send `84 aa`. Require `fa aa` after the FTDI status bytes.
2. Send `97 8a 8d 80 ba 5b 86 1d 00 85`. The GPIO pair ba/5b drives
   ADBUS4 high. TCK is 60 MHz divided by twice (divisor + 1).
   Use `86 1d 00` for 1 MHz and `86 01 00` for 15 MHz.
3. After the scan send `80 6a 9b`, the GPIO state observed at close.
   This drives ADBUS4 low. The assignment of this pin to JTAG enable
   agrees with the [board patch](https://github.com/cramt/agilex5-re/blob/8a740ca/tools/board/openfpgaloader-a5eb013b.patch).
   Preserve the other GPIO settings. Some pin functions remain unknown.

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
An interrupt takes effect between batches. Resetting the adapter
cannot undo a partially loaded image.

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

The first two MPSSE commands clock TMS with TDI high. Six ones reset
the TAPs. Then `110100` takes them to Shift-DR. Command `39` shifts
16 bytes, least significant bit first.
Append `4b 05 bf 4b 00 00 87` to exit through Update-DR, reset the
TAPs, enter idle and flush the reply. Reset selects IDCODE directly.

    OUT  6b 05 bf 6b 05 8b 39 0f 00 ff c0 ec 0f ff ff ff ff ff ff ff ff ff ff ff ff
    IN   fc ff dd c0 62 43 77 64 a0 4b ff c0 ec 0f ff ff ff ff

The first two IN bytes are TMS samples. The next eight give 4362c0dd
(Agilex 5) then 4ba06477 (ARM CoreSight SOC-600), little endian.
The input marker returns after 64 bits. Quartus numbers devices from
TDI, so ARM is 1 and FPGA is 2. Test the marker as well as the IDs.
With the FPGA alone, expect only `4362c0dd` followed by the marker
after 32 bits. Reject unknown IDs, unexpected order or incorrect marker
delay. Arm can disappear during command 5 and reappear after the load.
Rediscover the chain before selecting another instruction after command 5.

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
| `017` | 32 | Two reads before configuration in native Quartus and this loader, absent in JAM. Semantics unknown |
| `201` | 34 | Send SDM mailbox words |
| `202` | 34 | Poll for SDM replies |
| `208` | 37 | Query configuration flow control |
| `002` | Variable | Stream a program block |

### SDM mailbox

Use IR `201` for commands and IR `202` for replies. Both registers are
34 bits wide. The table shows FPGA words before adapter padding. On a
two-device chain the combined IR values are `3e01` and `3e02`, and a
39-clock DR scan places the command at TDI bits 37..4. The reply starts
at TDO bit 0 on either chain.

| Operation | Command words on TDI, in order | Expected reply on IR `202` |
|---|---|---|
| Initial pair | `300000000`, `200000000` | Drain one batch. The loader ignores the result. |
| SYNC | `1f0001001`, then `200000000 OR token` | Payloads `f0001000`, then the exact 32-bit token |
| Request configuration (5) | `200000005` | One final zero payload (raw `3`) |
| CONFIG_STATUS (4) | `200000004` | Seven payloads beginning with `00006000` |

For each command, select IR `201`, scan a leading zero, send the
listed words and scan two trailing zeros. Insert seven idle clocks
after the instruction, leading zero, last command word and final
trailing zero. A zero scan submits no word. The value captured under
`201` can vary even for a successful command. Use only `202` to
determine the result.

Select IR `202` and shift zeros to poll. Decode each raw reply in order.

| Bits | Meaning |
|---|---|
| 0 | Valid. If clear, ignore the entire scan, including bit 1. |
| 1 | Final word of a valid reply |
| 33..2 | Unsigned 32-bit payload, `raw >> 2` |

For example, raw `2` is empty, `1` carries a non-final zero, and `3`
carries a final zero. Empty scans can occur between valid words. Keep
partial replies across batches of 128 polls. Check the expected word
count and final flag before using a reply. During boot, keep `202`
selected between batches and limit each reply to 128 batches with a
three-second deadline checked between batches.

### Standalone status read

The standalone status command requires the Arm and FPGA chain. A
pending SYNC reply can survive a TAP reset and reopening the USB
interface. Drain 32 scans under `202` before issuing a new command.
Accept silence or a complete old SYNC reply (raw `3c0004001` followed
by one valid final word). Reject other pending data.

Send SYNC with a fresh random token and check both reply words. Then
issue CONFIG_STATUS. Standalone status allows four batches of 128
polls per reply. The boot sequence below has its own initial drain.

### Decoded CONFIG_STATUS

The header counts the six following words. Indices include the
header. The example shows an initialized FPGA. The final data word
`0f` is raw `3f` with both low flags set.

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

1. Select IR `017`, send a 32-bit zero and discard the result. Repeat
   once. The register's function is unknown.
2. Submit the initial pair under `201` and drain 128 polls under `202`.
   The pair's function is also unknown.
3. Perform SYNC with a fresh token and require the exact echo.
4. Send command 5. Keep `202` selected until the reply arrives because
   Arm can leave the chain during polling. Stop on rejection or timeout.
5. After acceptance, wait 50 ms and repeat IDCODE discovery. Retry an
   unrecognized chain for up to three seconds. Use the new chain length
   for all subsequent IR and DR scans.

### Flow and program registers

Send 7 under IR `208` before the first block and 0 after each block.
Bit 1 indicates failure. While bit 0 indicates busy, reselect the
instruction. Repeat 7 during startup. After a block, retry with 1 if
bits 36..32 of the preceding busy reply were zero, otherwise 0. Limit
each query to 512 attempts and check a three-second deadline between
attempts. On ready, bits 31..2 count 32-bit words. The absolute byte
offset is therefore `raw & 0xfffffffc`. The meaning of bits 36..32
remains open. The retry rule follows [JAM](EVIDENCE.md#flow-and-program-loop).

Select IR `002` and verify Capture-IR before sending the block. Shift
`ff ff ff ff 00 2a 7e a1`, followed by the image bytes and bit 0 of
the next byte (zero at end of image). Append an Arm bypass bit if
needed. An N-byte block therefore occupies `8N + 65 + a` DR clocks.
Remain in Shift-DR across the driver's 32 KiB USB chunks.
The loader uses the same lookahead bit as Quartus. Whether the device
requires this value is unknown.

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

Keep discovery, configuration request and rediscovery at 1 MHz. By
default both loaders switch to 15 MHz for the transfer and restore
1 MHz after the final status read. With `--mhz 1` the clock stays at
1 MHz throughout. Require an
initial offset of zero. Start with 4 KiB blocks and double on progress
up to 512 KiB. Halve on busy or no progress, with a 4 KiB floor. Reject
offsets outside the submitted interval. Resume at the exact accepted
offset, retransmitting any unaccepted suffix. Stop after eight consecutive
stalls or when the transfer deadline expires between blocks. Both
loaders allow the greater of 120 seconds and three times the nominal
image shift time rounded up to milliseconds. At 1 MHz, shifting 16 MiB
takes 134.2 seconds before retransmissions and the limit is 402.654 seconds.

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
