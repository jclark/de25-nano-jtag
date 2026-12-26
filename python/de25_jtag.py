"""DE25-Nano USB-Blaster III, channel A. IDCODE and CONFIG_STATUS."""

from __future__ import annotations

import ctypes as c
import os
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

VID_PID = b"\xfb\x09\x26\x60"
FPGA = 0x4362C0DD
ARM = 0x4BA06477
NAMES = {FPGA: "Agilex 5", ARM: "ARM CoreSight SOC-600"}
# The last 16 bytes shifted in by Quartus during its IDCODE query. The
# marker comes back delayed by the number of bits in the chain.
MARKER = bytes.fromhex("ff c0 ec 0f") + b"\xff" * 12
QUERY = (
    b"\x6b\x05\xbf"  # six TMS ones, put the TAPs in Test-Logic-Reset
    b"\x6b\x05\x8b"  # TMS 110100 in time order, ending in Shift-DR
    b"\x39\x0f\x00" + MARKER
)
# Exit Shift-DR through Update-DR, return to TAP reset, then idle.
FINISH = bytes.fromhex("4b 05 bf 4b 00 00 87")


def decode_ids(reply: bytes) -> list[int]:
    """Decode the two TMS replies and 128 Shift-DR bits in cable order."""
    if len(reply) != 18:
        raise ValueError(f"expected 18 scan bytes, got {len(reply)}")
    data = reply[2:]
    for ids in ([FPGA], [FPGA, ARM]):
        prefix = b"".join(x.to_bytes(4, "little") for x in ids)
        if data == prefix + MARKER[: -len(prefix)]:
            return ids[::-1]  # nearest TDI first, like jtagconfig
    raise ValueError(f"unexpected ID codes or chain delay: {data.hex(' ')}")


def packet_data(buf: bytes) -> bytes:
    """The high-speed FT4232H prepends status to each 512-byte IN packet."""
    result = bytearray()
    for pos in range(0, len(buf), 512):
        packet = buf[pos : pos + 512]
        if len(packet) < 2:
            raise ValueError("short FTDI status")
        result += packet[2:]
    return bytes(result)


def device(serial: str | None) -> tuple[str, str]:
    matches = []
    for p in Path("/sys/bus/usb/devices").glob("*-*"):
        if (
            (p / "idVendor").is_file()
            and (p / "idVendor").read_text().strip() == "09fb"
            and (p / "idProduct").read_text().strip() == "6026"
        ):
            name = (p / "serial").read_text().strip()
            if serial is None or serial == name:
                matches.append((p, name))
    if len(matches) != 1:
        raise ValueError(f"{len(matches)} matching DE25-Nano cables, expected one (use --serial)")
    p, name = matches[0]
    if int((p / "speed").read_text()) != 480:
        raise ValueError("connect the DE25-Nano at USB high speed")
    bus = int((p / "busnum").read_text())
    addr = int((p / "devnum").read_text())
    return name, f"/dev/bus/usb/{bus:03}/{addr:03}"


class CableIO(Protocol):
    """Operations shared by the USB cable and the simulator."""

    def control(self, request: int, value: int, /) -> None: ...
    def write(self, data: bytes, /) -> None: ...
    def read(self, size: int, /) -> bytes: ...


class Cable:
    """Synchronous libusb transfers with timeouts. Only interface 0 is claimed."""

    def __init__(self) -> None:
        self.lib = c.CDLL("libusb-1.0.so.0")
        self.lib.libusb_error_name.restype = c.c_char_p
        self.handle = c.c_void_p()

    def check(self, result: int) -> int:
        if result < 0:
            raise OSError(self.lib.libusb_error_name(result).decode())
        return result

    @contextmanager
    def claim(self, serial: str | None) -> Generator[str, None, None]:
        name, path = device(serial)
        with open(path, "r+b", buffering=0) as file:
            if os.pread(file.fileno(), 18, 0)[8:12] != VID_PID or device(name) != (name, path):
                raise ValueError("USB identity changed")
            ctx = c.c_void_p()
            self.check(self.lib.libusb_init(c.byref(ctx)))
            try:
                self.check(
                    self.lib.libusb_wrap_sys_device(
                        ctx, c.c_ssize_t(file.fileno()), c.byref(self.handle)
                    )
                )
                try:
                    self.check(self.lib.libusb_claim_interface(self.handle, 0))
                    try:
                        yield name
                    finally:
                        self.check(self.lib.libusb_release_interface(self.handle, 0))
                finally:
                    self.lib.libusb_close(self.handle)
            finally:
                self.lib.libusb_exit(ctx)

    def control(self, request: int, value: int) -> None:
        self.check(
            self.lib.libusb_control_transfer(self.handle, 0x40, request, value, 1, None, 0, 1000)
        )

    def transfer(self, endpoint: int, buf: bytes | c.Array[c.c_char], timeout: int = 1000) -> int:
        actual = c.c_int()
        self.check(
            self.lib.libusb_bulk_transfer(
                self.handle, endpoint, buf, len(buf), c.byref(actual), timeout
            )
        )
        return actual.value

    def write(self, data: bytes) -> None:
        if self.transfer(0x02, data) != len(data):
            raise OSError("short USB write")

    def read(self, size: int) -> bytes:
        deadline = time.monotonic() + 2
        data = bytearray()
        buf = c.create_string_buffer(512)
        while len(data) < size:
            ms = int((deadline - time.monotonic()) * 1000)
            if ms <= 0:
                raise TimeoutError(f"FTDI returned {len(data)} of {size} bytes")
            n = self.transfer(0x81, buf, ms)
            data.extend(packet_data(buf.raw[:n]))
        if len(data) != size:
            raise ValueError(f"unexpected FTDI response length {len(data)}")
        return bytes(data)


@contextmanager
def connected(cable: CableIO) -> Generator[list[int], None, None]:
    # Channel A SIO reset, purge TX/RX, latency 2 ms, reset bit mode,
    # then enable MPSSE. No USB device reset or kernel driver detach.
    for request, value in [(0, 0), (0, 2), (0, 1), (9, 2), (11, 0), (11, 0x200)]:
        cable.control(request, value)
    cable.write(b"\x84\xaa")
    if cable.read(2) != b"\xfa\xaa":
        raise ValueError("MPSSE did not acknowledge sync")
    try:
        # Quartus GPIO direction and enable, 60 MHz / (2 * 30) = 1 MHz.
        cable.write(bytes.fromhex("97 8a 8d 80 ba 5b 86 1d 00 85"))
        cable.write(QUERY + FINISH)
        yield decode_ids(cable.read(18))
    finally:
        cable.write(bytes.fromhex("80 6a 9b"))  # disable JTAG as Quartus does


def scan(cable: CableIO) -> list[int]:
    with connected(cable) as ids:
        return ids


# Quartus gives the ARM TAP BYPASS (IR 0xf) and shifts 39 DR bits.
# Four leading zero bits, 34 FPGA bits, one ARM bypass bit on TDI.
# On TDO the 34 FPGA bits come first. Each transaction starts and ends idle.
IDLE7 = bytes.fromhex("4b 05 00 4b 00 00")
COMMAND = 0x201
RESPONSE = 0x202


def instruction(op: int) -> bytes:
    if op not in (COMMAND, RESPONSE):
        raise ValueError("unsupported instruction")
    # Select-DR, Select-IR, Capture-IR, Shift-IR. Clock the final one
    # with TMS high, then Update-IR and Run-Test/Idle.
    return (
        bytes.fromhex("4b 03 03 3b 07")
        + bytes([op & 255])
        + bytes.fromhex("3b 04 1e 6b 02 83")
        + IDLE7
    )


def data_scan(value: int) -> bytes:
    raw = (value << 4).to_bytes(5, "little")
    return (
        bytes.fromhex("4b 02 01 39 03 00")
        + raw[:4]
        + bytes([0x3B, 5, raw[4]])
        + bytes.fromhex("6b 02 03")
    )


def exchange(cable: CableIO, op: int, words: list[int]) -> list[int]:
    """Batch 39-bit scans. Return the 34 FPGA bits for each scan."""
    request = instruction(op)
    for i, word in enumerate(words):
        request += data_scan(word)
        # Pause after the initial zero and the last command word.
        # The two acknowledgement scans are consecutive.
        if op == COMMAND and i in (0, len(words) - 3):
            request += IDLE7
    cable.write(request + IDLE7 + b"\x87")
    reply = cable.read(3 + 6 * len(words))
    if reply[0] != 1 or (reply[1] >> 3) != 4 or reply[2] & 0x20:
        raise ValueError(f"unexpected Capture-IR {reply[:3].hex()}")
    # Four complete bytes, six left-aligned bits and the TMS reply.
    return [
        int.from_bytes(reply[i : i + 4], "little") | ((reply[i + 4] >> 2 & 3) << 32)
        for i in range(3, len(reply), 6)
    ]


def query(cable: CableIO, command: list[int]) -> list[int]:
    samples = exchange(cable, COMMAND, [0, *command, 0, 0])
    words = []
    for _ in range(4):
        batch = exchange(cable, RESPONSE, [0] * 128)
        for raw in batch:
            if raw & 1:
                words.append(raw >> 2)
                if raw & 2:
                    return words
    raise TimeoutError(
        f"incomplete SDM reply after 512 polls, last scan {batch[-1]:#x}, "
        f"command register {samples}"
    )


def status(cable: CableIO) -> list[int]:
    """Read CONFIG_STATUS on the observed ARM + FPGA chain."""
    with connected(cable) as ids:
        if ids != [ARM, FPGA]:
            raise ValueError("status requires the ARM + FPGA chain")
        # Drain an old SYNC reply left by an interrupted read. Refuse any
        # other pending data before submitting a new command.
        pending = [x for x in exchange(cable, RESPONSE, [0] * 32) if x & 1]
        if pending and not (
            len(pending) == 2 and pending[0] == 0x3C0004001 and pending[1] & 3 == 3
        ):
            raise ValueError("unexpected pending SDM response")
        token = int.from_bytes(os.urandom(4), "little")
        if query(cable, [0x1F0001001, 0x200000000 | token]) != [0xF0001000, token]:
            raise ValueError("SDM SYNC echo mismatch")
        result = query(cable, [0x200000004])
        if len(result) != 7 or result[0] != 0x6000:
            raise ValueError("unexpected CONFIG_STATUS: " + " ".join(f"{x:08x}" for x in result))
        return result
