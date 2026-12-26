#!/usr/bin/env python3
"""Extract a temporary DE25-Nano HPS boot image from a release JIC or hps.rpd.

Offline experiment for this project's HPS-first images. Use a trusted input.
Checks the layout only. Does not verify signatures or checksums, access USB,
or write flash. Run with python3 hps-rbf.py INPUT OUTPUT.hps.rbf.
"""

import argparse
import struct
from pathlib import Path

SLOT = 512 * 1024
FLASH = 16 * 1024 * 1024


def flash_data(data: bytes) -> bytes:
    if not data.startswith(b"JIC\0"):
        return data
    if len(data) < 12 or struct.unpack_from("<II", data, 4) != (0, 8):
        raise ValueError("unexpected JIC header")
    fields = {}
    pos = 12
    for _ in range(8):
        if pos + 6 > len(data):
            raise ValueError("truncated JIC header")
        tag, size = struct.unpack_from("<HI", data, pos)
        pos += 6
        if pos + size > len(data) or tag in fields:
            raise ValueError("invalid JIC field")
        fields[tag] = data[pos : pos + size]
        pos += size
    if pos != len(data) or fields.get(2) != b"A5EB013BB23BCS\0" or fields.get(27) != b"MT25QU128\0":
        raise ValueError("expected a DE25-Nano release JIC")
    payload = fields.get(28, b"")
    if len(payload) != FLASH + 12 or payload[:12] != struct.pack("<HIIH", 0, 0, FLASH * 8, 1):
        raise ValueError("unexpected JIC data header")
    reverse = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))
    return payload[12:].translate(reverse)


def extract(data: bytes) -> bytes:
    raw = flash_data(data)
    if not 4 * SLOT < len(raw) <= FLASH:
        raise ValueError("wrong flash image length")

    def length(offset: int, name: bytes) -> int:
        if offset + 16 > len(raw):
            raise ValueError("missing section header")
        magic, size, kind = struct.unpack_from("<I4xI4s", raw, offset)
        if magic != 0x97566593 or kind != name or not size or size % 4096:
            raise ValueError(f"unexpected section at {offset:#x}")
        return size

    firmware = length(0x400, b"CMF\0")
    if firmware > SLOT or raw[: 4 * SLOT] != (raw[:firmware] + b"\xff" * (SLOT - firmware)) * 4:
        raise ValueError("expected four identical padded firmware copies")
    hpio = 4 * SLOT
    hps = hpio + length(hpio, b"HPIO")
    end = hps + length(hps, b"HPS\0")
    if end > len(raw) or raw[end:].strip(b"\xff"):
        raise ValueError("truncated image or extra data after HPS")
    return raw[:firmware] + raw[hpio:end]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        if not args.source.is_file() or args.source.stat().st_size > FLASH + 4096:
            raise ValueError("expected an HPS image file")
        image = extract(args.source.read_bytes())
        with args.destination.open("xb") as out:
            out.write(image)
        print(f"{len(image)} bytes written to {args.destination}")
    except (OSError, ValueError) as error:
        parser.error(str(error))
