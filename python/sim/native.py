"""Exercise the native driver against the model via two anonymous pipes."""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .cable import SimCable
from .peer import MODES

ROOT = Path(__file__).resolve().parents[2]


class Model:
    def __init__(self, image=b"", mode="dual", trace=None, **options):
        self.cable = SimCable(image, mode, trace, **options)
        self.writes: list[bytes] = []
        self.partial: tuple[int, int] | None = None
        self.controls: list[tuple[int, ...]] = []
        self.opened = self.closed = False
        self.packet_size = 510
        self.status_only = False

    def write(self, data):
        self.writes.append(data)
        self.cable.write(data)

    def packet(self):
        if self.status_only:
            self.status_only = False
            return b"\x32\x60"
        pending = self.cable.pending
        if not pending:
            raise ValueError("read with no simulated reply")
        data = pending[: self.packet_size]
        del pending[: self.packet_size]
        return b"\x32\x60" + data


def run(model, *args, token=None, fault=None, input_data=None):
    binary = os.environ.get("DE25_OFFLINE", str(ROOT / "build/offline"))
    env = os.environ.copy()
    if fault:
        env["DE25_USB_FAULT"] = fault
    if token is not None:
        env["DE25_REPLAY_SYNC"] = hex(token)
    # Keep both USB directions independent of the CLI's image input.
    # The production CLI rejects --offline before opening USB.
    r, w = os.pipe()
    rx, tx = os.pipe()
    cmd = [binary, "--offline", str(w), str(rx), *map(str, args)]
    with (
        os.fdopen(r, "rb") as requests,
        os.fdopen(w, "wb") as writer,
        os.fdopen(rx, "rb") as reader,
        os.fdopen(tx, "wb") as replies,
        subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=(w, rx),
            env=env,
        ) as child,
    ):
        writer.close()
        reader.close()
        try:
            assert child.stdin is not None
            with child.stdin:
                if input_data is not None:
                    child.stdin.write(input_data)
            for line in requests:
                op, *fields = line.split()
                if op == b"open":
                    model.opened = True
                elif op == b"control":
                    model.controls.append(tuple(map(int, fields)))
                elif op == b"partial":
                    model.partial = (len(model.writes), len(model.controls))
                elif op == b"write":
                    model.write(requests.read(int(fields[0])))
                elif op == b"read":
                    packet = model.packet()
                    replies.write(len(packet).to_bytes(2, "little") + packet)
                    replies.flush()
                elif op == b"close":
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
    parser.add_argument("command", choices=("scan", "status", "boot"))
    parser.add_argument("image", type=Path, nargs="?")
    parser.add_argument("--mhz", type=int, choices=(1, 15))
    parser.add_argument("--mode", default="dual", choices=MODES)
    parser.add_argument("--pair-ack", action="store_true", help="return raw 3 for the initial pair")
    parser.add_argument(
        "--request-poll", type=int, default=1, help="command 5 reply poll (1-based)"
    )
    parser.add_argument(
        "--status-gap", type=int, default=0, help="empty polls before status word 4"
    )
    args = parser.parse_intermixed_args()
    if args.request_poll < 1 or args.status_gap < 0:
        parser.error("invalid simulator poll count")
    if (args.command == "boot") != bool(args.image):
        parser.error("only boot takes an image")
    data = None
    image = b""
    if args.image:
        if str(args.image) == "-":
            data = sys.stdin.buffer.read(16 * 1024 * 1024 + 4097)
        # The simulated chip compares the payload against the compact RBF.
        # Fixture tests also check conversion against independent known bytes.
        work = ROOT / "work"
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as folder:
            rbf = Path(folder) / "expected.rbf"
            result = run(Model(), "extract", args.image, rbf, input_data=data)
            if result.returncode:
                sys.exit(result.stderr.strip())
            image = rbf.read_bytes()
    model = Model(
        image,
        args.mode,
        pair_ack=args.pair_ack,
        request_poll=args.request_poll,
        status_gap=args.status_gap,
    )
    extra = []
    if args.image:
        if args.mhz is not None:
            extra.extend(["--mhz", args.mhz])
        extra.append(args.image)
    result = run(model, args.command, *extra, input_data=data)
    print(result.stdout, end="")
    print(result.stderr, end="", file=sys.stderr)
    if result.returncode:
        return result.returncode
    if not model.closed or model.cable.pending or model.cable.chip.offset != len(image):
        sys.exit("incomplete simulation")
    print(f"Simulation complete. Model accepted {len(image)} image bytes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
