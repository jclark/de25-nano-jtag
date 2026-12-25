# JTAG on the DE25-Nano

The operation JTAG gives a driver is a **scan**. The driver supplies a
bit vector of length *n* and gets back a bit vector of the same length.
The interesting state is **which hardware register is currently connected
to the serial data path**. An instruction scan changes that selection.
A data scan exchanges bits with the selected register.

JTAG has no bit-addressing operation. Suppose a device defines a 32-bit
read-only status register whose bit 7 indicates readiness. Once the
driver has selected that register, it can read it with `status = scan_dr(0, 32)`
and compute `ready = (status >> 7) & 1`. The zero supplies 32 input bits
that this register ignores. The index 7 appears only in host code.

## The interface a driver uses

Consider one JTAG test access port (TAP) in isolation. The TAP contains
a state machine, an instruction register (IR) and a set of data registers
(DRs). A reasonable API for a driver that hides the state machine is

```text
scan_ir(opcode, nbits) -> captured_ir
scan_dr(value, nbits)  -> captured_data
```

An instruction is an opcode decoded by the TAP hardware. Among other
things, the opcode controls a multiplexer that connects one of the data
registers between the serial input and output. That instruction remains
active across successive data scans until another instruction is installed
or the TAP is reset. The driver needs to know the opcode assignments and
register widths for the target.

An IR opcode has a different role from a memory address. For example,
one opcode can select a command FIFO. The driver can then issue a series
of data scans, each submitting another word to that same FIFO. If one of
those commands addresses memory, the address is part of the command
format defined by the device.

A data scan has three phases.

1. **Capture.** The selected hardware function supplies the initial
   contents of its shift register. For a status register this might be a
   snapshot of some signals. For a receive FIFO it might be the next word
   plus a validity flag.
2. **Shift.** On each clock the register shifts one bit out at one end
   and accepts one bit at the other. With a 32-bit register, after 32
   clocks the host has the captured value and the register holds the
   host's input.
3. **Update.** The target can act on the value just shifted in. A
   read-only register can ignore it. A command register can submit it
   to a hardware subsystem.

An instruction scan has the same phases. The old instruction remains
active during shifting. The new opcode takes effect at Update-IR. The
bits returned by Capture-IR need not be the old opcode.

This timing matters. If Update-DR submits a command, the data captured
at the start of that scan predates the submission. A synchronous-looking
API such as `get_config_status()` must implement a request and a later
reply on top of these full-duplex transfers.

## Where the protocols terminate

Two physical links connect the host program to the target. USB runs
from the PC to an **FTDI FT4232H** on the DE25-Nano. JTAG runs from
that adapter across the PCB to the **Altera Agilex 5**. USB-Blaster III
is Altera's name for the programming adapter, which Terasic has built
into the board.

| Interface | What the host software specifies | What interprets it |
|---|---|---|
| USB bulk transfers | Buffers of bytes sent to and received from an endpoint | USB controller in the FT4232H |
| FTDI MPSSE | Sequences of clocks, output bits and input samples | Serial engine in the FT4232H |
| JTAG (IEEE 1149.1) | Instruction and data scans | TAP controllers in the Agilex 5 |
| Altera configuration protocol | Mailbox messages, image blocks and flow control | FPGA configuration logic and Secure Device Manager (SDM) in the Agilex 5 |
| Arm debug protocol | Debug port and access port transactions | Arm CoreSight debug hardware in the Agilex 5 |

The last two rows are alternative uses of JTAG. Switching from FPGA
configuration to CPU debugging changes the target protocol. Replacing
the FTDI adapter with a different make of JTAG probe changes the host
transport and adapter driver. In either case the abstraction of an IR
scan followed by one or more DR scans survives.

## A concrete transaction

Our loader asks the SDM for configuration status. Three numbers occur
in the implementation, each with a distinct interpretation.

- `0x201` is the FPGA TAP instruction that selects the mailbox command register.
- `4` is the SDM command number for `CONFIG_STATUS`.
- `0x202` is the FPGA TAP instruction that selects the mailbox response register.

Here is the logical transaction for the FPGA port alone. It omits
synchronization, idle clocks, padding, the other TAP and USB batching.
The field layout comes from our [board captures](PROTOCOL.md#sdm-mailbox-on-the-two-device-chain).

```python
scan_ir(0x201, 10)
scan_dr((2 << 32) | 4, 34)       # final command word, payload 4

scan_ir(0x202, 10)
words = []
for _ in range(poll_limit):
    r = scan_dr(0, 34)
    if r & 1:                     # valid word
        words.append(r >> 2)
        if r & 2:                 # end of reply
            break
else:
    raise TimeoutError
```

For example, we captured `0x18001` as the first valid response. The low
two bits are `01`, so this is a valid, non-final word. The payload is
`0x6000`, a successful reply header announcing six more words. The next
scan returned `0x1`, a valid payload of zero. Testing the payload for
nonzero would have discarded the word reporting that the SDM was idle.

Our Python driver turns each group of scans into FTDI commands. The FT4232H
executes them and buffers the sampled bits for the next USB read.
[de25_jtag.py](de25_jtag.py) implements this in `instruction()`,
`data_scan()`, `exchange()` and `query()`.

## Why the driver has to know the chain

The Agilex 5 exposes two TAPs on our running board. Serial data passes
through the Arm debug TAP first, then through the FPGA TAP and back to
the adapter. Both TAPs see the same clock and state transitions. An
instruction scan therefore loads both instruction registers in one
operation.

The Arm IR is four bits wide and the FPGA IR is ten. To select the FPGA
command register, the host shifts the ten bits of `0x201` first so they
propagate through the Arm TAP into the FPGA TAP. It then shifts four
ones to leave the Arm TAP executing BYPASS. Packed least significant
bit first, the combined 14-bit instruction is `(0xf << 10) | 0x201`,
or `0x3e01`.

BYPASS selects a one-bit data register in the Arm TAP. The next data
scan therefore traverses 1 + 34 = 35 bits of storage. Our adapter code
actually clocks 39 bits, following Quartus. The four leading padding
bits it transmits have already shifted out when Update-DR occurs.
The 34 FPGA response bits emerge first because the FPGA TAP is nearest
the adapter's input.

During reconfiguration the Arm TAP disappears from the chain. The
FPGA instruction register is still ten bits wide, but the total IR
scan length changes from 14 to 10. This is why [the boot loader](hps_boot.py)
reads the device IDs again after the SDM accepts the configuration request.

## Below the scan API

The FT4232H drives the clock (TCK), state-machine input (TMS) and serial
data input (TDI) of the Agilex 5. The Agilex 5 drives the serial data
output (TDO) back to the FT4232H. On each rising clock edge the TAP
controller uses its current state and TMS to determine its next state.
For example, in Shift-DR, TMS low means shift and stay in Shift-DR.
TMS high means shift the final bit and leave Shift-DR. The value on
TDI is independent of that decision.

The FTDI engine can execute many such transitions from one USB buffer.
That is why the Python driver can run JTAG at 15 MHz without scheduling
a Python operation per clock.

## What a JTAG boot replaces

The SDM normally reads the initial processor configuration and U-Boot
SPL from QSPI flash. Our driver supplies a temporary image over JTAG
instead. The SDM can accept it while the Arm CPUs are stopped. The SPL
then runs on an Arm core, initializes external RAM and loads full U-Boot
from the SD card. The kernel choice still belongs to U-Boot.

The U-Boot prompt uses a separate UART connected to another channel of
the FT4232H. Interrupting autoboot and choosing an [earlier kernel](RECOVERY.md)
are serial console operations. They share the USB cable with JTAG and
require U-Boot to be running.
