"""Local Quartus Simulator peer for offline Agilex 5 boot experiments."""
import socket
from pathlib import Path
import sys
from collections import deque

NEXT = {'reset': ('idle', 'reset'), 'idle': ('idle', 'selectDR')}
for reg in ('DR', 'IR'):
    NEXT.update({
        'select'+reg: ('capture'+reg, 'selectIR' if reg == 'DR' else 'reset'),
        'capture'+reg: ('shift'+reg, 'exit1'+reg),
        'shift'+reg: ('shift'+reg, 'exit1'+reg),
        'exit1'+reg: ('pause'+reg, 'update'+reg),
        'pause'+reg: ('pause'+reg, 'exit2'+reg),
        'exit2'+reg: ('shift'+reg, 'update'+reg),
        'update'+reg: ('idle', 'selectDR'),
    })


class Chip:
    def __init__(self, image, mode='single', trace=None, dump=False):
        self.image = image
        self.trace = trace
        self.dump = dump
        self.offset = 0
        self.mode = mode
        self.arm = self.mode in ('dual', 'static')
        self.requested = False
        self.busy = 0
        self.short = False
        self.queue = deque()
        self.command = []
        self.reset()

    def log(self, *args):
        if self.trace:
            self.trace(*args)

    def reset(self):
        self.ir = 6
        self.state = 'reset'
        self.count = self.idles = 0

    def response(self, words):
        self.log('reply', *(f'{v:08x}' for v in words))
        for i, word in enumerate(words):
            self.queue.append((word << 2) | (3 if i == len(words)-1 else 1))

    def mailbox(self, word):
        if not word >> 32:
            return
        self.command.append(word & 0xffffffff)
        if word >> 32 == 2:
            hdr, *args = self.command
            self.command.clear()
            self.log('command', *(f'{v:08x}' for v in [hdr]+args))
            if hdr == 0 and args == [0]:
                return
            if hdr == 0xf0001001:
                self.response([0xf0001000, args[0]])
            elif hdr == 5:
                self.requested = True
                self.response([0])
            elif hdr == 4:
                self.response([0x6000, 0, 0x1a0300, 0xc0000089, 3, 0, 15])
            else:
                raise ValueError(f'unmodelled mailbox command {hdr:#x}')

    def clock(self, tms, tdi):
        state = self.state
        tdo = 1
        if state == 'reset':
            if self.requested and self.mode == 'dual' and not self.queue:
                self.arm = False
            self.ir = 6
        elif state == 'idle' and not tms:
            self.idles += 1
        elif state in ('captureIR', 'captureDR'):
            self.count = 0
            self.raw = bytearray()
            if state == 'captureIR':
                self.width, self.shift = 10, 1
            elif self.ir == 6:
                self.width, self.shift = 32, 0x4362c0dd
            elif self.ir == 0x208:
                self.width, self.shift = 37, self.offset
                if self.busy:
                    self.shift |= 1
                    self.busy -= 1
                if self.mode == 'error' and self.offset:
                    self.shift |= 2
                self.log(f'flow {self.shift:#x}')
            elif self.ir == 0x17:
                self.width, self.shift = 32, 0
            elif self.ir in (0x201, 0x202):
                self.width = 34
                self.shift = self.queue.popleft() if self.ir == 0x202 and self.queue else 0
            else:
                self.width, self.shift = 1, 0
            if self.arm:
                if state == 'captureIR':
                    self.width, self.shift = 14, 0x401
                elif self.ir == 6:
                    self.width = 64
                    self.shift |= 0x4ba06477 << 32
                else:
                    self.width += 1
        elif state in ('shiftIR', 'shiftDR'):
            if self.count % 8 == 0:
                self.raw.append(0)
            self.raw[-1] |= tdi << (self.count % 8)
            tdo = self.shift & 1
            self.shift = (self.shift >> 1) | (tdi << (self.width-1))
            self.count += 1
        elif state == 'updateIR':
            self.ir = self.shift & 0x3ff
            self.log(f'IR {self.count} {self.ir:03x} idle={self.idles}')
            self.idles = 0
        elif state == 'updateDR':
            if self.ir != 0x202:
                self.log(f'DR {self.count} {int.from_bytes(self.raw[:8], "little"):09x} idle={self.idles}')
            if self.ir == 2:
                data = self.raw[8:-1]
                self.log('program', self.offset, len(data), self.raw[:16].hex(), self.raw[-4:].hex())
                if self.dump:
                    Path(f'prog-{self.offset}.bin').write_bytes(self.raw)
                end = self.offset + len(data)
                extra = self.image[end] & 1 if end < len(self.image) else 0
                if (self.count != 65 + 8*len(data) + self.arm
                        or self.raw[:8] != bytes.fromhex('ff ff ff ff 00 2a 7e a1')
                        or self.raw[-1] != extra):
                    raise ValueError('incorrect block framing')
                if not data or self.image[self.offset:self.offset+len(data)] != data:
                    raise ValueError('RBF mismatch')
                if self.mode == 'short' and self.offset == 4096 and not self.short:
                    self.offset += 4096
                    self.short = True
                else:
                    self.offset += len(data)
                if self.mode == 'busy' or (self.mode == 'once' and self.offset == 4096):
                    self.busy = 2
            if self.ir == 0x201:
                self.mailbox(self.shift & 0x3ffffffff)
            self.idles = 0
        self.state = NEXT[state][tms]
        return tdo


def serve(chip, conn):
    with conn.makefile('rb') as stream:
        hello = stream.read(3)
        if hello != b'RQ3':
            raise ValueError(hello)
        chip.reset()
        conn.sendall(b'3')
        while data := stream.read1(8192):
            reply = bytearray()
            for code in data:
                if 48 <= code <= 51:
                    reply.append(48 + chip.clock((code-48) >> 1, code & 1))
                elif code in (35, 42):  # return TDO to TDI, exit on *
                    reply.append(48 + chip.clock(code == 42, chip.shift & 1))
                elif code == 32:
                    continue
                elif code == 82:
                    chip.reset()
                else:
                    raise ValueError((code, data[:64]))
            conn.sendall(reply)


if __name__ == '__main__':
    chip = Chip(Path('/image.hps.rbf').read_bytes(), sys.argv[1], print, dump=True)
    with socket.create_server(('127.0.0.1', 5010)) as server:
        while True:
            conn, addr = server.accept()
            print('connected')
            with conn:
                try:
                    serve(chip, conn)
                except ConnectionError:
                    print('connection closed')
