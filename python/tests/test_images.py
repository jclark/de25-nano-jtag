"""Known input/output pairs, independent of the native image converter."""

import struct
import tempfile
import unittest
from pathlib import Path

from sim.native import Model, run

SLOT = 512 * 1024
FLASH = 16 * 1024 * 1024
REVERSE = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))


def section(tag, fill):
    data = bytearray([fill] * 4096)
    struct.pack_into("<I4xI4s", data, 1024 if tag == b"CMF" else 0, 0x97566593, len(data), tag)
    return bytes(data)


CMF = section(b"CMF", 1)
IO = section(b"IO", 2)
HPS = section(b"HPS", 3)
CORE = section(b"CORE", 4)
FULL = CMF + IO + HPS + CORE
PHASE_ONE = CMF + section(b"HPIO", 5) + HPS


def flash(rbf):
    return CMF.ljust(SLOT, b"\xff") * 4 + rbf[len(CMF) :]


def jic(rbf, device=b"A5EB013BB23BCS\0"):
    payload = struct.pack("<HIIH", 0, 0, FLASH * 8, 1)
    payload += flash(rbf).ljust(FLASH, b"\xff").translate(REVERSE)
    fields = [
        (1, b"Quartus\0"),
        (2, device),
        (3, b"Untitled\0"),
        (27, b"MT25QU128\0"),
        (28, payload),
        (30, bytes(8)),
        (26, bytes(41)),
        (8, bytes(2)),
    ]
    return struct.pack("<4sII", b"JIC", 0, len(fields)) + b"".join(
        struct.pack("<HI", tag, len(value)) + value for tag, value in fields
    )


class ImageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "no-extension"
        self.out = Path(folder.name) / "result.rbf"

    def test_pipe_and_all_formats(self):
        for image, order in ((FULL, "FPGA-first"), (PHASE_ONE, "HPS-first")):
            raw = flash(image)
            for fmt, data in [
                ("RBF", image),
                ("raw flash/RPD", raw),
                ("bit-reversed RPD", raw.translate(REVERSE)),
                ("raw flash/RPD", raw.ljust(FLASH, b"\xff")),
                ("JIC", jic(image)),
            ]:
                with self.subTest(order=order, fmt=fmt, size=len(data)):
                    model = Model(image)
                    result = run(model, "boot", "--mhz", 15, "-", input_data=data)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f"{fmt}, {order}, {len(image)} JTAG bytes", result.stdout)
                    self.assertTrue(model.closed)
                    self.assertEqual(model.cable.chip.offset, len(image))

    def test_offline_commands(self):
        for label in (b"A5EB013BB23B\0", b"A5EA013BB23B\0"):
            self.path.write_bytes(jic(FULL, label))
            model = Model()
            result = run(model, "inspect", self.path)
            self.assertIn("JIC, FPGA-first", result.stdout)
            result = run(model, "extract", self.path, self.out)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.out.read_bytes(), FULL)
            result = run(model, "extract", "-", self.out, input_data=PHASE_ONE)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.out.read_bytes(), FULL)
            self.assertFalse(model.opened)
            self.out.unlink()

    def rejected(self, data):
        model = Model()
        result = run(model, "boot", "-", input_data=data)
        self.assertEqual(result.returncode, 1, result)
        self.assertFalse(model.opened)
        self.assertTrue(result.stderr)

    def test_invalid_layouts(self):
        raw = flash(FULL)
        for bad in (
            b"",
            b"SOF\0",
            b"\x1f\x8b",
            b"\xfd7zXZ\0",
            CMF + IO + CORE,
            CMF + IO + HPS,
            FULL[:-1],
            FULL + b"\xff",
            PHASE_ONE + CORE,
            raw + b"\xff",
            raw.ljust(FLASH, b"\xff")[:-1] + b"X",
            raw[:SLOT] + b"X" + raw[SLOT + 1 :],
            raw[:4096] + b"X" + raw[4097:],
        ):
            self.rejected(bad)

    def test_invalid_jic(self):
        data = jic(FULL)
        for bad in (
            b"JIC\0",
            data[:40],
            data[:-1],
            data + b"x",
            data.replace(b"A5EB013BB23BCS", b"Z5EB013BB23BCS", 1),
            data.replace(b"MT25QU128", b"MT25QU999", 1),
            data.replace(
                struct.pack("<HIIH", 0, 0, FLASH * 8, 1),
                struct.pack("<HIIH", 0, 1, FLASH * 8, 1),
                1,
            ),
            data[:14] + b"\xff" * 4 + data[18:],
            data[:-8] + b"\x02\0" + data[-6:],
        ):
            self.rejected(bad)

    def test_fpga_first_waits_for_init_done(self):
        for mode in ("dual", "single", "static"):
            model = Model(FULL, mode)
            chip = model.cable.chip
            reply = chip.response
            statuses = []

            def delayed(words, statuses=statuses, chip=chip, reply=reply):
                if len(words) == 7:
                    statuses.append(chip.offset)
                    if len(statuses) == 1:
                        words[1], words[4] = 0x10000000, 1
                reply(words)

            chip.response = delayed
            result = run(model, "boot", "-", input_data=FULL)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(statuses, [len(FULL)] * 2)

    def test_only_fpga_first_repeats_status(self):
        for image, queries in [(PHASE_ONE, 1), (FULL, 2)]:
            log = []
            model = Model(image, "init-wait", lambda *a, log=log: log.append(a), status_gap=130)
            result = run(model, "boot", "-", input_data=image)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(model.cable.chip.status_queries, queries)
            self.assertEqual(log.count(("command", "00000005")), 1)
            self.assertEqual(sum(row[2] for row in log if row[0] == "program"), len(image))

    def test_fpga_first_rejects_error_before_init_done(self):
        model = Model(FULL)
        chip = model.cable.chip
        reply = chip.response

        def error(words):
            if len(words) == 7:
                words[4] = 9
            reply(words)

        chip.response = error
        result = run(model, "boot", "--mhz", 15, "-", input_data=FULL)
        self.assertEqual(result.returncode, 1)
        self.assertIn("failed CONFIG_STATUS", result.stderr)
        self.assertEqual(model.writes[-2:], [bytes.fromhex("861d00"), bytes.fromhex("806a9b")])
