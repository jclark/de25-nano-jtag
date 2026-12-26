"""Local Quartus Simulator peer for offline Agilex 5 boot experiments."""

import socket
import sys
from collections import deque
from pathlib import Path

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


MODES = (
    "single",
    "dual",
    "static",
    "drop",
    "rejected",
    "phase1",
    "init-wait",
    "short",
    "once",
    "busy",
    "error",
    "high",
    "stall",
    "backward",
    "ahead",
)


class Chip:
    def __init__(
        self,
        image,
        mode="single",
        trace=None,
        dump=False,
        *,
        pair_ack=False,
        request_poll=1,
        status_gap=0,
        trailing="lookahead",
    ):
        if mode not in MODES or trailing not in ("lookahead", "zero", "retained"):
            raise ValueError("unknown simulator mode or trailing bit policy")
        if request_poll < 1 or status_gap < 0:
            raise ValueError("invalid simulator poll count")
        self.image = image
        self.trace = trace
        self.dump = dump
        self.offset = 0
        self.mode = mode
        self.arm = self.mode in ("dual", "static", "drop")
        self.pair_ack = pair_ack
        self.request_poll = request_poll
        self.request_polls = 0
        self.status_gap = status_gap
        self.status_queries = 0
        self.trailing = trailing
        self.buffer = bytearray()
        self.requested = False
        self.busy = 2 if mode == "high" else 0
        self.short = False
        self.queue = deque()
        self.command = []
        self.reset()

    def log(self, *args):
        if self.trace:
            self.trace(*args)

    def reset(self):
        self.ir = 6
        self.state = "reset"
        self.count = self.idles = 0

    def response(self, words):
        self.log("reply", *(f"{v:08x}" for v in words))
        for i, word in enumerate(words):
            if len(words) == 7 and i == 4:
                self.queue.extend([0] * self.status_gap)
            self.queue.append((word << 2) | (3 if i == len(words) - 1 else 1))

    def mailbox(self, word):
        if not word >> 32:
            return
        self.command.append(word & 0xFFFFFFFF)
        if word >> 32 == 2:
            hdr, *args = self.command
            self.command.clear()
            self.log("command", *(f"{v:08x}" for v in [hdr] + args))
            if hdr == 0 and args == [0]:
                if self.pair_ack:
                    self.response([0])
                return
            if hdr == 0xF0001001:
                self.response([0xF0001000, args[0]])
            elif hdr == 5:
                self.requested = True
                self.request_polls = 0
                self.response([1 if self.mode == "rejected" else 0])
            elif hdr == 4:
                self.status_queries += 1
                if self.mode == "phase1" or (self.mode == "init-wait" and self.status_queries == 1):
                    # First status from the successful C boot, 26 December.
                    self.response([0x6000, 0x10000000, 0x1A0300, 0xC0000089, 1, 0, 15])
                else:
                    self.response([0x6000, 0, 0x1A0300, 0xC0000089, 3, 0, 15])
            else:
                raise ValueError(f"unmodelled mailbox command {hdr:#x}")

    def poll(self):
        if self.requested and self.request_polls < self.request_poll:
            self.request_polls += 1
            if self.mode == "drop" and self.arm:
                self.arm = False
                self.log("Arm removed", self.ir, self.request_polls)
            if self.request_polls < self.request_poll:
                return 0
        return self.queue.popleft() if self.queue else 0

    def flow(self):
        value = self.offset
        # Exercise both high fields on successive busy replies and a
        # nonzero field on ready, including the initial offset of zero.
        if self.mode == "high" and self.busy != 1:
            value |= 0x1F << 32
        if self.busy:
            value |= 1
            self.busy -= 1
        if self.mode == "error" and self.offset:
            value |= 2
        self.log(f"flow {value:#x}")
        return value

    def program(self):
        data = self.raw[8:-1]
        self.log("program", self.offset, len(data), self.raw[:16].hex(), self.raw[-4:].hex())
        if self.dump:
            Path(f"prog-{self.offset}.bin").write_bytes(self.raw)
        end = self.offset + len(data)
        extra = 0
        if self.trailing == "lookahead" and end < len(self.image):
            extra = self.image[end] & 1
        elif self.trailing == "retained" and len(data) < len(self.buffer):
            # JAM overwrites only the selected bytes of a reusable buffer.
            extra = self.buffer[len(data)] & 1
        if (
            self.count != 65 + 8 * len(data) + self.arm
            or self.raw[:8] != bytes.fromhex("ff ff ff ff 00 2a 7e a1")
            or self.raw[-1] != extra
        ):
            raise ValueError("incorrect block framing")
        if not data or self.image[self.offset : end] != data:
            raise ValueError("RBF mismatch")
        if self.trailing == "retained":
            self.buffer[: len(data)] = data

        if self.mode == "stall":
            return
        if self.mode == "backward" and self.offset:
            self.offset -= 4
        elif self.mode == "ahead":
            self.offset = end + 4
        elif self.mode == "high" and not self.offset:
            self.offset = min(0x840, end)
            self.busy = 2
        elif self.mode == "short" and self.offset == 4096 and not self.short:
            self.offset += 4096
            self.short = True
        else:
            self.offset = end
        if self.mode == "busy" or (self.mode == "once" and self.offset == 4096):
            self.busy = 2

    def clock(self, tms, tdi):
        state = self.state
        tdo = 1
        if state == "reset":
            if self.requested and self.mode == "dual" and not self.queue:
                self.arm = False
            self.ir = 6
        elif state == "idle" and not tms:
            self.idles += 1
        elif state in ("captureIR", "captureDR"):
            self.count = 0
            self.raw = bytearray()
            if state == "captureIR":
                self.width, self.shift = 10, 1
            elif self.ir == 6:
                self.width, self.shift = 32, 0x4362C0DD
            elif self.ir == 0x208:
                self.width, self.shift = 37, self.flow()
            elif self.ir == 0x17:
                self.width, self.shift = 32, 0
            elif self.ir in (0x201, 0x202):
                self.width, self.shift = 34, self.poll() if self.ir == 0x202 else 0
            else:
                self.width, self.shift = 1, 0
            if self.arm:
                if state == "captureIR":
                    self.width, self.shift = 14, 0x401
                elif self.ir == 6:
                    self.width = 64
                    self.shift |= 0x4BA06477 << 32
                else:
                    self.width += 1
        elif state in ("shiftIR", "shiftDR"):
            if self.count % 8 == 0:
                self.raw.append(0)
            self.raw[-1] |= tdi << (self.count % 8)
            tdo = self.shift & 1
            self.shift = (self.shift >> 1) | (tdi << (self.width - 1))
            self.count += 1
        elif state == "updateIR":
            self.ir = self.shift & 0x3FF
            self.log(f"IR {self.count} {self.ir:03x} idle={self.idles}")
            self.idles = 0
        elif state == "updateDR":
            if self.ir != 0x202:
                self.log(
                    f"DR {self.count} {int.from_bytes(self.raw[:8], 'little'):09x} idle={self.idles}"
                )
            if self.ir == 2:
                self.program()
            elif self.ir == 0x208:
                self.log("flow request", self.shift & ((1 << 37) - 1))
            elif self.ir == 0x201:
                self.mailbox(self.shift & 0x3FFFFFFFF)
            self.idles = 0
        self.state = NEXT[state][tms]
        return tdo


def serve(chip, conn):
    with conn.makefile("rb") as stream:
        hello = stream.read(3)
        if hello != b"RQ3":
            raise ValueError(hello)
        chip.reset()
        conn.sendall(b"3")
        while data := stream.read1(8192):
            reply = bytearray()
            for code in data:
                if 48 <= code <= 51:
                    reply.append(48 + chip.clock((code - 48) >> 1, code & 1))
                elif code in (35, 42):  # return TDO to TDI, exit on *
                    reply.append(48 + chip.clock(code == 42, chip.shift & 1))
                elif code == 32:
                    continue
                elif code == 82:
                    chip.reset()
                else:
                    raise ValueError((code, data[:64]))
            conn.sendall(reply)


if __name__ == "__main__":
    chip = Chip(Path("/image.hps.rbf").read_bytes(), sys.argv[1], print, dump=True)
    with socket.create_server(("127.0.0.1", 5010)) as server:
        while True:
            conn, addr = server.accept()
            print("connected")
            with conn:
                try:
                    serve(chip, conn)
                except ConnectionError:
                    print("connection closed")
