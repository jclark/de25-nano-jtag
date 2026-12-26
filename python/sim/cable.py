"""In-memory MPSSE cable. Never opens a USB device or socket."""

from .peer import Chip


class SimCable:
    def __init__(self, image, mode="dual", trace=None, **options):
        self.chip = Chip(image, mode, trace, **options)
        self.pending = bytearray()

    def control(self, request: int, value: int) -> None:
        pass

    def read(self, count: int) -> bytes:
        if len(self.pending) != count:
            raise ValueError(f"expected {count} bytes, simulated {len(self.pending)}")
        data = bytes(self.pending)
        self.pending.clear()
        return data

    def write(self, data: bytes) -> None:
        i = 0
        clock = self.chip.clock
        while i < len(data):
            op = data[i]
            i += 1
            if op in (0x84, 0x85, 0x87, 0x97, 0x8A, 0x8D):
                continue
            if op in (0x80, 0x86):
                i += 2
            elif op == 0xAA:
                self.pending.extend(b"\xfa\xaa")
            elif op in (0x19, 0x39):
                count = int.from_bytes(data[i : i + 2], "little") + 1
                i += 2
                if (
                    op == 0x19
                    and self.chip.state == "shiftDR"
                    and self.chip.ir == 2
                    and self.chip.count % 8 == 0
                ):
                    # Bulk, write-only shifts. Validate framing at Update-DR.
                    self.chip.raw.extend(data[i : i + count])
                    self.chip.count += count * 8
                else:
                    for value in data[i : i + count]:
                        reply = sum(clock(0, value >> k & 1) << k for k in range(8))
                        if op == 0x39:
                            self.pending.append(reply)
                i += count
            elif op in (0x1B, 0x3B, 0x4B, 0x6B):
                count, value = data[i] + 1, data[i + 1]
                i += 2
                reply = 0
                for k in range(count):
                    bit = value >> k & 1
                    pins = (bit, value >> 7) if op & 0x40 else (0, bit)
                    reply |= clock(*pins) << k
                if op & 0x20:
                    self.pending.append(reply << (8 - count))
            else:
                raise ValueError(f"unsupported MPSSE byte {op:#x}")
        if i != len(data):
            raise ValueError("short MPSSE command")
