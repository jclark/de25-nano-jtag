"""Exercise the native driver against the model via two anonymous pipes."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

from .cable import SimCable


class Model:
    def __init__(self, image=b'', mode='dual', trace=None):
        self.cable = SimCable(image, mode, trace)
        self.writes = []
        self.controls = []
        self.opened = self.closed = False
        self.packet_size = 510
        self.status_only = False

    def write(self, data):
        self.writes.append(data)
        self.cable.write(data)

    def packet(self):
        if self.status_only:
            self.status_only = False
            return b'\x32\x60'
        pending = self.cable.pending
        if not pending:
            raise ValueError('read with no simulated reply')
        data = pending[:self.packet_size]
        del pending[:self.packet_size]
        return b'\x32\x60' + data


def run(model, *args, token=None, fault=None):
    binary = os.environ.get('DE25_OFFLINE', 'build/offline')
    env = os.environ.copy()
    if fault:
        env['DE25_WRITE_FAULT'] = fault
    if token is not None:
        env['DE25_REPLAY_SYNC'] = hex(token)
    # Production CLI rejects --offline. Only the test binary accepts the fd.
    r, w = os.pipe()
    cmd = [binary, '--offline', str(w), *map(str, args)]
    with os.fdopen(r, 'rb') as requests, os.fdopen(w, 'wb') as writer:
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, pass_fds=(w,), env=env) as child:
            writer.close()
            try:
                for line in requests:
                    op, *fields = line.split()
                    if op == b'open':
                        model.opened = True
                    elif op == b'control':
                        model.controls.append(tuple(map(int, fields)))
                    elif op == b'partial':
                        model.partial = (len(model.writes), len(model.controls))
                    elif op == b'write':
                        model.write(requests.read(int(fields[0])))
                    elif op == b'read':
                        packet = model.packet()
                        child.stdin.write(len(packet).to_bytes(2, 'little') + packet)
                        child.stdin.flush()
                    elif op == b'close':
                        model.closed = True
                    else:
                        raise ValueError(line)
                out, err = child.communicate(timeout=5)
            except BaseException:
                child.kill()
                child.communicate()
                raise
    return subprocess.CompletedProcess(cmd, child.returncode, out.decode(), err.decode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('scan', 'status', 'boot'))
    parser.add_argument('image', type=Path, nargs='?')
    parser.add_argument('--mhz', type=int, choices=(1, 15), default=1)
    parser.add_argument('--mode', default='dual',
                        choices=('dual', 'single', 'static', 'short', 'once', 'busy', 'error'))
    args = parser.parse_intermixed_args()
    if (args.command == 'boot') != bool(args.image):
        parser.error('only boot takes an image')
    image = args.image.read_bytes() if args.image else b''
    model = Model(image, args.mode)
    extra = ['--mhz', args.mhz, args.image] if args.image else []
    result = run(model, args.command, *extra)
    print(result.stdout, end='')
    print(result.stderr, end='', file=sys.stderr)
    if result.returncode:
        return result.returncode
    if not model.closed or model.cable.pending or model.cable.chip.offset != len(image):
        sys.exit('incomplete simulation')
    print(f'Simulation complete. Model accepted {len(image)} image bytes.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
