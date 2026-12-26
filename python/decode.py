#!/usr/bin/env python3
"""Offline decoder for recorded DE25-Nano channel A scans. No USB access."""

import argparse
import struct
from collections.abc import Iterable, Iterator
from pathlib import Path

from capture import check_capture
from de25_jtag import packet_data
from hps_boot import PREFIX, check_image

Scan = tuple[str, int, int, int | None, int]
Buffer = bytes | bytearray


def streams(path: Path) -> tuple[bytearray, bytearray]:
    """Use completed URBs only. Concatenate across USB and FTDI packet boundaries."""
    sent, received = bytearray(), bytearray()
    pending = {}
    with path.open("rb") as src:
        size = {189: 48, 220: 64}[struct.unpack_from("=I", src.read(24), 20)[0]]
        while rec := src.read(16):
            block = src.read(struct.unpack_from("=I", rec, 8)[0])
            key, event, _, ep = struct.unpack_from("=QcBB", block)
            if ep not in (2, 0x81):
                continue
            status, length = struct.unpack_from("=iI", block, 28)
            if event == b"S":
                if key in pending:
                    raise ValueError("duplicate URB submission")
                pending[key] = block[size:]
                continue
            payload = pending.pop(key)
            if status == -108:  # ESHUTDOWN when Quartus closes the interface
                continue
            if event != b"C" or status:
                raise ValueError(f"USB error {status} on {ep:#x}")
            if ep == 2:
                if len(payload) != length:
                    raise ValueError("short bulk write")
                sent.extend(payload)
            else:
                received.extend(packet_data(block[size:]))
    if pending:
        raise ValueError("incomplete channel A transfers")
    return sent, received


def clocks(tx: Buffer, rx: Buffer) -> Iterator[tuple[int, int, int | None]]:
    """Yield TMS, TDI, TDO for the MPSSE commands observed so far."""
    i = j = 0
    while i < len(tx):
        op = tx[i]
        i += 1
        if op in (0x84, 0x85, 0x87, 0x97, 0x8A, 0x8D):
            continue
        if op in (0x80, 0x86):
            i += 2
            continue
        if op == 0xAA:
            if rx[j : j + 2] != b"\xfa\xaa":
                raise ValueError("bad MPSSE sync")
            j += 2
            continue
        if op in (0x19, 0x39):
            count = 1 + int.from_bytes(tx[i : i + 2], "little")
            i += 2
            for _ in range(count):
                for bit in range(8):
                    yield 0, tx[i] >> bit & 1, rx[j] >> bit & 1 if op == 0x39 else None
                i += 1
                j += op == 0x39
        elif op in (0x1B, 0x3B, 0x6B, 0x4B):
            n, value = tx[i] + 1, tx[i + 1]
            i += 2
            # A partial read is left aligned. For TMS commands bit 7 holds TDI.
            reading = bool(op & 0x20)
            reply = rx[j] >> (8 - n) if reading else 0
            j += reading
            for bit in range(n):
                v = value >> bit & 1
                tms, tdi = (v, value >> 7) if op & 0x40 else (0, v)
                yield tms, tdi, reply >> bit & 1 if reading else None
        else:
            raise ValueError(f"unknown MPSSE opcode {op:#04x} at byte {i - 1}")
    if j != len(rx) or i != len(tx):
        raise ValueError(f"unmatched bytes OUT {len(tx) - i} IN {len(rx) - j}")


# Each pair is the next TAP state for TMS 0 and 1. DR and IR paths are alike.
NEXT = {"reset": ("idle", "reset"), "idle": ("idle", "selectDR")}
for reg in ("DR", "IR"):
    NEXT.update(
        {
            "select" + reg: ("capture" + reg, "selectIR" if reg == "DR" else "reset"),
            "capture" + reg: ("shift" + reg, "exit1" + reg),
            "shift" + reg: ("shift" + reg, "exit1" + reg),
            "exit1" + reg: ("pause" + reg, "update" + reg),
            "pause" + reg: ("pause" + reg, "exit2" + reg),
            "exit2" + reg: ("shift" + reg, "update" + reg),
            "update" + reg: ("idle", "selectDR"),
        }
    )


def scans(tx: Buffer, rx: Buffer) -> Iterator[Scan]:
    state = "reset"
    count = idle = 0
    for tms, tdi, tdo in clocks(tx, rx):
        if state.startswith("capture"):
            count = 0
            sent, received = bytearray(), bytearray()
        elif state.startswith("shift"):
            # Do not shift a growing multi-megabit integer at each clock.
            bit = count % 8
            if bit == 0:
                sent.append(0)
                if received is not None:
                    received.append(0)
            sent[-1] |= tdi << bit
            if tdo is None:
                received = None
            elif received is not None:
                received[-1] |= tdo << bit
            count += 1
        elif state == "idle" and not tms:
            idle += 1
        state = NEXT[state][tms]
        if state.startswith("update"):
            reply = None if received is None else int.from_bytes(received, "little")
            yield state[-2:], count, int.from_bytes(sent, "little"), reply, idle
            idle = 0


def verify_transfer(rows: Iterable[Scan], image: bytes) -> int:
    """Match every transmitted block, including any retransmitted suffix."""
    op = None
    offset = limit = blocks = 0
    for reg, n, tx, rx, _ in rows:
        if reg == "IR":
            op = tx & 1023 if n in (10, 14) else None
            bypass = int(n == 14)
        elif op == 2:
            payload_bits = n - 65 - bypass
            if payload_bits < 8 or offset != limit:
                raise ValueError("short block or missing flow reply")
            length, pad = divmod(payload_bits, 8)
            data = ((tx >> pad) & ((1 << (64 + 8 * length)) - 1)).to_bytes(8 + length, "little")
            if data[:8] != PREFIX or data[8:] != image[offset : offset + length]:
                raise ValueError(f"program block mismatch at RBF offset {offset:#x}")
            limit += length
            blocks += 1
        elif op == 0x208 and rx is not None:
            if rx & 2:
                raise ValueError(f"flow error {rx:#x}")
            if not rx & 1:
                accepted = rx & 0xFFFFFFFC
                if not offset <= accepted <= limit:
                    raise ValueError(f"inconsistent flow offset {accepted:#x}")
                offset = limit = accepted
    if not blocks or offset != len(image):
        raise ValueError(f"incomplete RBF, reached {offset} of {len(image)} bytes")
    return blocks


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--image", type=Path, help="verify RBF blocks and accepted offsets")
    args = parser.parse_args()
    check_capture(args.directory)
    rows = scans(*streams(args.directory / "usb.pcap"))
    if args.image:
        image = args.image.read_bytes()
        check_image(image)
        blocks = verify_transfer(rows, image)
        print(f"{blocks} matching blocks, final offset {len(image)}")
        return
    for reg, n, tx, rx, idle in rows:
        # Display the first 64 shifted bits of long discovery shifts.
        mask = (1 << min(64, n)) - 1
        result = "-" if rx is None else f"{rx & mask:016x}"
        print(f"{reg} {n:5}  in {tx & mask:016x}  out {result}  idle {idle}")


if __name__ == "__main__":
    main()
