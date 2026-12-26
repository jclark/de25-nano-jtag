"""Compare native output with the standalone captures in EVIDENCE.md."""

import argparse
import struct
from collections import deque
from pathlib import Path

from decode import clocks, streams

from .native import run


def packets(path):
    """Preserve the original 512-byte reads and FTDI status-only packets."""
    with path.open("rb") as f:
        header = {189: 48, 220: 64}[struct.unpack_from("=I", f.read(24), 20)[0]]
        while record := f.read(16):
            block = f.read(struct.unpack_from("=I", record, 8)[0])
            if block[8:11] == b"C\x03\x81":
                yield block[header:]


class Replay:
    def __init__(self, path):
        self.opened = self.closed = False
        self.controls = []
        self.sent = bytearray()
        self.packets = deque(packets(path))

    def write(self, data):
        self.sent.extend(data)

    def packet(self):
        return self.packets.popleft()


def verify(path, token, args):
    tx, rx = streams(path)
    model = Replay(path)
    result = run(model, *args, token=token)
    if result.returncode:
        raise ValueError(result.stderr)
    if not model.closed or model.packets:
        raise ValueError("incomplete USB session")
    if tx == model.sent:
        detail = f"{len(tx):,} identical outgoing MPSSE bytes"
    elif args[0] == "status":
        # Python status uses a bit command for the first 8 IR bits. The C
        # encoder uses a byte command for every whole byte, as Python boot does.
        expected = list(clocks(tx, rx))
        if expected != list(clocks(model.sent, rx)):
            raise ValueError("status clocks differ")
        detail = f"{len(expected):,} identical TMS/TDI/TDO cycles"
    else:
        pos = next(
            (i for i, (a, b) in enumerate(zip(tx, model.sent, strict=False)) if a != b),
            min(len(tx), len(model.sent)),
        )
        raise ValueError(
            f"MPSSE mismatch at {pos}: expected {tx[pos : pos + 16].hex()}, "
            f"got {model.sent[pos : pos + 16].hex()}"
        )
    print(f"{' '.join(map(str, args))}: {detail}, {len(rx):,} reply bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    for name, token, command in [
        ("20261225-190126-9gxbnlo1", None, ["scan"]),
        ("20261225-190702-xijkv96f", 0x695418DA, ["status"]),
        ("20261225-192610-m_w2u4ic", 0x24BAD8CC, ["boot", args.image]),
        ("20261225-194023-rt58uuw_", 0x8904EAA2, ["boot", "--mhz", 15, args.image]),
        ("20261226-041018-_d3oa30q", 0x9F79EF12, ["boot", "--mhz", 15, args.image]),
    ]:
        verify(args.directory / name / "usb.pcap", token, command)


if __name__ == "__main__":
    main()
