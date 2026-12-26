#!/usr/bin/env python3
"""Record a DE25-Nano experiment on the Linux host. No JTAG or power commands.

Load usbmon with sudo modprobe usbmon, then run python3 capture.py SERIAL
as the normal user with sudo access to tcpdump. Wait for "Ready" before
starting the experiment in a second terminal. Ctrl-C ends the recording.
"""

import argparse
import os
import re
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import BinaryIO

import serial


def identify(serial_number: str) -> tuple[int, int, str]:
    devices = Path("/sys/bus/usb/devices")
    matches = [
        p
        for p in devices.glob("*-*")
        if (p / "idVendor").is_file()
        and (p / "idVendor").read_text().strip() == "09fb"
        and (p / "idProduct").read_text().strip() == "6026"
        and (p / "serial").read_text().strip() == serial_number
    ]
    if len(matches) != 1:
        raise ValueError("expected one matching USB-Blaster III")
    board = matches[0]
    ports = list((board / (board.name + ":1.2")).glob("ttyUSB*"))
    if len(ports) != 1:
        raise ValueError("expected one serial port on USB interface 2")
    return (
        int((board / "busnum").read_text()),
        int((board / "devnum").read_text()),
        "/dev/" + ports[0].name,
    )


def private_directory() -> Path:
    base = Path("/var/tmp/de25-nano-jtag")
    base.mkdir(mode=0o700, exist_ok=True)
    info = base.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"{base} must be a private directory owned by you")
    return Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=base))


def check_capture(dest: Path, preflight: bool = False) -> None:
    """Check classic pcap from tcpdump on this host, including usbmon lengths."""
    _, bus, dev, _ = (dest / "board.txt").read_text().split()
    address = int(bus), int(dev)
    stats = (dest / "tcpdump.log").read_text()
    if not re.search(r"^0 packets? dropped by kernel$", stats, re.M):
        raise ValueError("tcpdump drops or missing drop count")
    counts = Counter()
    with (dest / "usb.pcap").open("rb") as source:
        header = source.read(24)
        if len(header) != 24 or header[:4] != struct.pack("=I", 0xA1B2C3D4):
            raise ValueError("expected native tcpdump pcap")
        size = {189: 48, 220: 64}.get(struct.unpack_from("=I", header, 20)[0])
        if not size:
            raise ValueError("expected Linux usbmon records")
        while record := source.read(16):
            if len(record) != 16:
                raise ValueError("short pcap record header")
            saved, original = struct.unpack_from("=II", record, 8)
            if saved != original or not size <= saved <= 262144:
                raise ValueError("truncated or invalid pcap record")
            packet = source.read(saved)
            if len(packet) != saved:
                raise ValueError("short pcap record")
            event, transfer, ep, device, number, setup, data = struct.unpack_from(
                "=cBBBHBB", packet, 8
            )
            if (number, device) != address:
                raise ValueError("capture includes another USB device")
            length, captured = struct.unpack_from("=II", packet, 32)
            if captured != saved - size:
                raise ValueError("inconsistent usbmon payload length")
            if transfer == 2 and event == b"S":
                if setup:
                    raise ValueError("missing USB setup data")
                counts["setup"] += 1
            # Only OUT submissions and IN completions carry the transfer data.
            if event == (b"C" if ep & 0x80 else b"S") and length:
                if data or captured != length:
                    raise ValueError(f"missing data on endpoint {ep:#04x}")
                counts[ep] += captured
            counts["records"] += 1
    if not counts["records"] or not re.search(
        rf"^{counts['records']} packets? captured$", stats, re.M
    ):
        raise ValueError("empty capture or tcpdump record count mismatch")
    print(
        f"{counts['records']} records, {counts['setup']} setup packets, "
        f"channel A sent {counts[2]} bytes and received {counts[0x81]} bytes"
    )
    if preflight:
        if not counts["setup"] or not counts[0x85]:
            raise ValueError("missing console setup or serial USB traffic")
    elif not counts[2] or not counts[0x81]:
        raise ValueError("no two-way channel A traffic")


def console(
    port: serial.Serial, log: BinaryIO, capture: subprocess.Popen[bytes], stop_autoboot: bool
) -> None:
    tail = b""
    countdown = b"Hit any key to stop autoboot:"
    while capture.poll() is None:
        chunk = port.read(port.in_waiting or 1)
        if not chunk:
            continue
        log.write(chunk)
        if stop_autoboot:
            tail = tail + chunk
            if countdown in tail:
                port.write(b" ")
                stop_autoboot = False
                print("\nSent one space to stop autoboot.", flush=True)
            tail = tail[-len(countdown) :]
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    # With sudo managing the foreground terminal, Ctrl-C may reach only
    # tcpdump. It flushes its output and exits successfully in that case.
    if capture.returncode:
        raise RuntimeError(f"tcpdump exited with status {capture.returncode}")


def record(number: str, stop_autoboot: bool, preflight: bool = False) -> None:
    if os.getuid() == 0:
        raise ValueError("run as your regular user")
    bus, dev, tty = identify(number)
    print(f"{number} on bus {bus} device {dev}, console {tty}", flush=True)
    if not Path(f"/dev/usbmon{bus}").exists():
        raise ValueError(f"need /dev/usbmon{bus} (sudo modprobe usbmon)")
    if not os.access(tty, os.R_OK | os.W_OK):
        raise ValueError(f"need read and write access to {tty}")
    if subprocess.run(["fuser", tty]).returncode != 1:
        raise ValueError(f"check for another user of {tty}")
    dest = private_directory()
    print(dest, flush=True)
    (dest / "board.txt").write_text(f"{number} {bus} {dev} {tty}\n")
    stats = dest / "tcpdump.log"
    # usbmon's device number is byte 11. Keep every endpoint, including setup.
    cmd = ["sudo", "-n", "tcpdump", "-i", f"usbmon{bus}", "-s", "0", "-w", "-", f"link[11] = {dev}"]
    with (
        (dest / "usb.pcap").open("xb") as pcap,
        stats.open("xb") as err,
        (dest / "console.log").open("xb", buffering=0) as log,
    ):
        capture = subprocess.Popen(cmd, stdout=pcap, stderr=err, env=dict(os.environ, LC_ALL="C"))
        try:
            for _ in range(100):
                if capture.poll() is not None:
                    raise RuntimeError("tcpdump failed to start")
                if b"listening on" in stats.read_bytes():
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError("tcpdump did not report ready")
            if identify(number) != (bus, dev, tty):
                raise RuntimeError("USB address changed")
            with serial.Serial(tty, 115200, timeout=0.2, exclusive=True) as port:
                print("Ready. Ctrl-C to finish recording.", flush=True)
                console(port, log, capture, stop_autoboot)
        except KeyboardInterrupt:
            pass
        finally:
            if capture.poll() is None:
                capture.send_signal(signal.SIGINT)
            capture.wait(timeout=10)
            print(stats.read_text(), end="")
    check_capture(dest, preflight)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("serial", nargs="?", help="USB serial number")
    mode.add_argument(
        "--check", type=Path, metavar="DIRECTORY", help="check an existing recording offline"
    )
    options = parser.add_mutually_exclusive_group()
    options.add_argument(
        "--stop-autoboot", action="store_true", help="send one space on the first U-Boot countdown"
    )
    options.add_argument(
        "--preflight",
        action="store_true",
        help="check console USB traffic without requiring JTAG activity",
    )
    args = parser.parse_args()
    try:
        if args.check:
            check_capture(args.check, args.preflight)
        else:
            record(args.serial, args.stop_autoboot, args.preflight)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
