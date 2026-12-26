"""Experimental, volatile HPS-first transfer. No flash operations."""

import os
import struct
import time
from typing import Generic, TypeVar

from de25_jtag import (
    ARM,
    COMMAND,
    FINISH,
    FPGA,
    IDLE7,
    QUERY,
    RESPONSE,
    CableIO,
    connected,
    decode_ids,
)

DEFAULT_MHZ = 15
FLOW, PROGRAM = 0x208, 0x002
PREFIX = bytes.fromhex("ff ff ff ff 00 2a 7e a1")
DR = bytes.fromhex("4b 02 01")
IR = bytes.fromhex("4b 03 03")
FLUSH = b"\x87"


def check_image(image: bytes | bytearray) -> None:
    """Require the CMF, HPIO, HPS layout produced by hps-rbf.py."""
    pos = 0
    for section in (b"CMF\0", b"HPIO", b"HPS\0"):
        hdr = pos if pos else 0x400
        if hdr + 16 > len(image):
            raise ValueError("short HPS RBF header")
        magic, length, kind = struct.unpack_from("<I4xI4s", image, hdr)
        if (
            magic != 0x97566593
            or section != kind
            or not length
            or length % 4096
            or (pos == 0 and length > 512 * 1024)
        ):
            raise ValueError(f"expected {section!r} at {hdr:#x}")
        pos += length
    if pos != len(image):
        raise ValueError("truncated HPS image or extra data")


def shift(path: bytes, bits: int, value: int) -> bytes:
    """Small scan from Idle to Idle. Shift the last bit while exiting."""
    n, rem = divmod(bits - 1, 8)
    raw = value.to_bytes(n + 1, "little")
    cmd = path + b"\x39" + (n - 1).to_bytes(2, "little") + raw[:n]
    if rem:
        cmd += bytes([0x3B, rem - 1, raw[n]])
    return cmd + bytes([0x6B, 2, 3 | ((value >> (bits - 1) & 1) << 7)])


def sample(reply: bytes, bits: int) -> int:
    n, rem = divmod(bits - 1, 8)
    word = int.from_bytes(reply[:n], "little")
    if rem:
        word |= (reply[n] >> (8 - rem)) << (8 * n)
    return word | ((reply[-1] >> 5 & 1) << (bits - 1))


C = TypeVar("C", bound=CableIO)


class Loader(Generic[C]):
    def __init__(self, cable: C, ids: list[int]) -> None:
        self.cable = cable
        self.arm = int(ids == [ARM, FPGA])

    def select(self, op: int) -> bytes:
        return shift(IR, 10 + 4 * self.arm, op | (0x3C00 if self.arm else 0)) + IDLE7

    def scans(self, op: int, width: int, values: list[int], select: bool = True) -> list[int]:
        bits = 39
        pad = bits - width - self.arm
        step = (bits + 6) // 8 + 1
        cmd = bytearray(self.select(op) if select else b"")
        for i, v in enumerate(values):
            cmd += shift(DR, bits, v << pad)
            if op == COMMAND and i in (0, len(values) - 3):
                cmd += IDLE7
        self.cable.write(bytes(cmd) + IDLE7 + FLUSH)
        start = 3 if select else 0
        rx = self.cable.read(start + step * len(values))
        if select and sample(rx[:3], 10 + 4 * self.arm) != (0x401 if self.arm else 1):
            raise ValueError(f"unexpected IR capture under {op:#x}: {rx[:3].hex()}")
        return [
            sample(rx[i : i + step], bits) & ((1 << width) - 1) for i in range(start, len(rx), step)
        ]

    def command(self, words: list[int], drain: bool = False) -> list[int] | None:
        self.scans(COMMAND, 34, [0, *words, 0, 0])
        data = []
        # The ARM TAP can leave the chain while polling command 5.
        # Quartus kept RESPONSE selected through all 770 polls.
        deadline = time.monotonic() + 3
        for attempt in range(128):
            batch = self.scans(RESPONSE, 34, [0] * 128, select=attempt == 0)
            if drain:
                return None
            for v in batch:
                if v & 1:
                    data.append(v >> 2)
                    if v & 2:
                        return data
            if time.monotonic() >= deadline:
                break
        raise TimeoutError(f"SDM timeout on {words[0]:#x}, last reply {batch[-1]:#x}")

    def request(self) -> None:
        for _ in range(2):
            self.scans(0x017, 32, [0])
        self.command([0x300000000, 0x200000000], drain=True)
        tag = int.from_bytes(os.urandom(4), "little")
        if self.command([0x1F0001001, 0x200000000 | tag]) != [0xF0001000, tag]:
            raise ValueError("SYNC echo mismatch before configuration")
        response = self.command([0x200000005])
        if response != [0]:
            raise ValueError(f"configuration request rejected: {response}")
        # ARM can disappear after the SDM accepts command 5. Require a
        # recognised chain and a matching marker before shifting the RBF.
        deadline = time.monotonic() + 3
        while True:
            time.sleep(0.05)
            self.cable.write(QUERY + FINISH)
            reply = self.cable.read(18)
            try:
                self.arm = int(decode_ids(reply) == [ARM, FPGA])
                return
            except ValueError:
                if time.monotonic() >= deadline:
                    raise

    def flow(self, first: int) -> tuple[int, bool]:
        deadline = time.monotonic() + 3
        request = first
        for i in range(512):
            (value,) = self.scans(FLOW, 37, [request])
            if value & 2:
                raise ValueError(f"configuration error, flow {value:#x}")
            if not value & 1:
                return value & 0xFFFFFFFC, bool(i)
            # JAM repeats 7 at startup. Only post-block retries use the high field.
            request = first or int(value >> 32 == 0)
            if time.monotonic() >= deadline:
                break
        raise TimeoutError(f"configuration busy, last flow {value:#x}")

    def block(self, payload: bytes | bytearray, extra: int) -> None:
        self.cable.write(self.select(PROGRAM) + FLUSH)
        if sample(self.cable.read(3), 10 + 4 * self.arm) != (0x401 if self.arm else 1):
            raise ValueError("chain changed before programming block")
        # Write-only shifts avoid saturating the FTDI receive queue.
        # Each USB write is bounded. Keep the TAP in Shift-DR between writes.
        data = PREFIX + payload
        for pos in range(0, len(data), 32768):
            part = data[pos : pos + 32768]
            self.cable.write(
                (DR if pos == 0 else b"") + b"\x19" + (len(part) - 1).to_bytes(2, "little") + part
            )
        if self.arm:
            self.cable.write(bytes([0x1B, 0, extra]))
            extra = 0
        self.cable.write(bytes([0x4B, 2, 3 | (extra << 7)]) + IDLE7)

    def transfer(self, image: bytes | bytearray, mhz: int = DEFAULT_MHZ) -> list[int]:
        offset, _ = self.flow(7)
        if offset:
            raise ValueError(f"unexpected initial offset {offset:#x}")
        size, stalled = 4096, 0
        # Match the C loader. Even one pass over 16 MiB takes 134 s at 1 MHz.
        bits_per_ms = mhz * 1000
        wire_ms = (len(image) * 8 + bits_per_ms - 1) // bits_per_ms
        deadline = time.monotonic() + max(120, 3 * wire_ms / 1000)
        while offset < len(image):
            end = min(offset + size, len(image))
            self.block(image[offset:end], image[end] & 1 if end < len(image) else 0)
            accepted, busy = self.flow(0)
            if not offset <= accepted <= end:
                raise ValueError(f"offset {accepted:#x} outside {offset:#x}..{end:#x}")
            stalled = stalled + 1 if accepted == offset else 0
            if stalled >= 8 or time.monotonic() >= deadline:
                raise TimeoutError(f"transfer stalled at {accepted:#x}")
            size = max(4096, size // 2) if busy or stalled else min(524288, size * 2)
            offset = accepted
        status = self.command([0x200000004])
        assert status is not None
        # Phase 1 may still report CONFIG. Require nSTATUS and CONF_DONE
        # with SEU_ERROR clear. INIT_DONE belongs to the later fabric load.
        if (
            len(status) != 7
            or status[0] != 0x6000
            or status[1] not in (0, 0x10000000)
            or not status[3] & (1 << 31)
            or not status[4] & 1
            or status[4] & 8
        ):
            raise ValueError("check CONFIG_STATUS: " + " ".join(f"{x:08X}" for x in status))
        return status


def boot(cable: CableIO, image: bytes | bytearray, *, mhz: int = DEFAULT_MHZ) -> list[int]:
    if mhz not in (1, 15):
        raise ValueError("transfer clock must be 1 or 15 MHz")
    check_image(image)
    with connected(cable) as ids:
        loader = Loader(cable, ids)
        loader.request()
        # Keep discovery, command 5 and the chain rescan at 1 MHz.
        if mhz == 1:
            return loader.transfer(image, mhz)
        # FTDI MPSSE TCK = 60 MHz / (2 * (divisor + 1)).
        cable.write(b"\x86\x01\x00")
        try:
            return loader.transfer(image, mhz)
        finally:
            cable.write(b"\x86\x1d\x00")
