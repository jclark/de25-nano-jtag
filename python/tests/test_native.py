"""Run the C CLI with the pipe transport. No USB device or saved image needed."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_boot import IMAGE

from hps_boot import boot
from sim.native import Model, run

DISABLE = bytes.fromhex("80 6a 9b")
SLOW = bytes.fromhex("86 1d 00")
FAST = bytes.fromhex("86 01 00")
STATUS = "CONFIG_STATUS 00006000 00000000 001A0300 C0000089 00000003 00000000 0000000F"


class NativeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.file = Path(self.folder.name) / "layout.hps.rbf"
        self.file.write_bytes(IMAGE)

    def invoke(self, model, *args, error=None):
        result = run(model, *args)
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(model.cable.pending)
            self.assertFalse(result.stderr)
        self.assertTrue(model.opened and model.closed)
        self.assertEqual(
            model.controls, [(0, 0, 1), (0, 2, 1), (0, 1, 1), (9, 2, 1), (11, 0, 1), (11, 512, 1)]
        )
        self.assertEqual(model.writes[-1], DISABLE)
        return result.stdout

    def test_usb_selection(self):
        for fault, reason in [
            ("none", "no matching"),
            ("multiple", "multiple"),
            ("slow", "high-speed"),
            ("denied", "access"),
            ("busy-cable", "claiming"),
        ]:
            model = Model()
            result = run(model, "scan", fault=fault)
            self.assertEqual(result.returncode, 1)
            self.assertIn(reason, result.stderr)
            self.assertFalse(model.opened or result.stdout)
        for fault in ("multiple", "denied"):
            model = Model()
            result = run(model, "scan", "--serial", "second", fault=fault)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("DE25-Nano second", result.stdout)
            self.assertTrue(model.closed)
        model = Model()
        result = run(model, "scan", fault="timeout")
        self.assertIn("USB read", result.stderr)
        self.assertTrue(model.closed)

    def test_scan(self):
        for mode in ["single", "dual"]:
            model = Model(mode=mode)
            out = self.invoke(model, "scan")
            self.assertIn("4362C0DD", out)
            self.assertEqual("4BA06477" in out, mode == "dual")
            self.assertEqual(
                model.writes[2],
                bytes.fromhex(
                    "6b05bf 6b058b 390f00 ffc0ec0f ffffffff ffffffff ffffffff 4b05bf 4b0000 87"
                ),
            )

    def test_bad_marker_and_short_packet(self):
        for short in [True, False]:

            class Broken(Model):
                def packet(self, short=short):
                    p = super().packet()
                    if len(p) == 20:
                        return b"X" if short else p[:-1] + b"X"
                    return p

            self.invoke(Broken(), "scan", error="invalid FTDI" if short else "marker")

    def test_split_packets_and_pending_sync(self):
        model = Model()
        model.packet_size = 13
        model.status_only = True
        model.cable.chip.response([0xF0001000, 0xABCDEF01])
        self.assertIn(STATUS, self.invoke(model, "status"))
        # Discovery, 32 drain scans, two commands and two batches of polls.
        self.assertEqual(len(model.writes), 9)

    def test_unexpected_pending_data(self):
        model = Model()
        model.cable.chip.response([123])
        self.invoke(model, "status", error="unexpected pending")
        self.invoke(Model(mode="single"), "status", error="ARM + FPGA")

    def test_sync_and_poll_limit(self):
        for error in ("echo mismatch", "timeout"):
            model = Model()
            chip = model.cable.chip
            reply = chip.response
            if error == "timeout":
                chip.response = lambda words: None
            else:
                chip.response = lambda words, reply=reply: reply([words[0], words[1] ^ 1])
            self.invoke(model, "status", error=error)
            self.assertFalse(chip.requested)

    def test_image_and_cli_errors_before_usb(self):
        for bad in (
            b"",
            bytes(len(IMAGE)),
            IMAGE[:-1],
            IMAGE + b"X",
            IMAGE[:4096] + IMAGE[8192:],
            IMAGE[:1024] + b"X" + IMAGE[1025:],
        ):
            self.file.write_bytes(bad)
            model = Model()
            self.assertEqual(run(model, "boot", self.file).returncode, 1)
            self.assertFalse(model.opened)
        for args in [
            ("status", "--mhz", 15),
            ("boot", "--mhz", 2, self.file),
            ("boot", "--simulate", self.file),
            ("boot",),
            ("unknown",),
        ]:
            model = Model()
            self.assertEqual(run(model, *args).returncode, 2)
            self.assertFalse(model.opened)

    def test_compare_boot_with_python(self):
        for mode in ("single", "static", "dual", "short", "busy", "once", "error", "high"):
            with self.subTest(mode=mode):
                token = 0xBADCAFE1
                reference = Model(IMAGE, mode)
                cable = reference.cable
                with (
                    patch("hps_boot.os.urandom", return_value=token.to_bytes(4, "little")),
                    patch("hps_boot.time.sleep"),
                    patch.object(cable, "write", wraps=cable.write) as write,
                ):
                    if mode == "error":
                        with self.assertRaisesRegex(ValueError, "configuration error"):
                            boot(cable, IMAGE, mhz=15)
                    else:
                        boot(cable, IMAGE, mhz=15)
                native = Model(IMAGE, mode)
                result = run(native, "boot", "--mhz", 15, self.file, token=token)
                self.assertEqual(result.returncode, int(mode == "error"), result.stderr)
                # Python separates ARM's extra bit into its own USB write.
                # Compare the MPSSE byte stream independently of USB boundaries.
                expected = b"".join(call.args[0] for call in write.call_args_list)
                self.assertEqual(b"".join(native.writes), expected)

    def test_phase_one_completion(self):
        # First native load reached SPL with CONFIG still set and INIT_DONE clear.
        native = Model(IMAGE, "phase1", status_gap=130)
        out = self.invoke(native, "boot", self.file)
        self.assertIn("00006000 10000000 001A0300 C0000089 00000001 00000000 0000000F", out)
        self.assertEqual(native.cable.chip.status_queries, 1)
        reference = Model(IMAGE, "phase1", status_gap=130)
        self.assertEqual(
            boot(reference.cable, IMAGE), [0x6000, 0x10000000, 0x1A0300, 0xC0000089, 1, 0, 15]
        )
        self.assertEqual(reference.cable.chip.status_queries, 1)

    def test_phase_one_flags(self):
        def responding_model(state, pins, flags):
            model = Model(IMAGE)
            reply = model.cable.chip.response

            def respond(words):
                if len(words) == 7:
                    words[1], words[3], words[4] = state, pins, flags
                reply(words)

            model.cable.chip.response = respond
            return model

        for state, pins, flags, ok in [
            (0, 0xC0000089, 0x11, True),
            (0x10000000, 0xC0000089, 0, False),
            (0, 0x40000089, 1, False),
            (0, 0xC0000089, 9, False),
            (0xF0000005, 0xC0000089, 1, False),
        ]:
            with self.subTest(state=state, pins=pins, flags=flags):
                native = responding_model(state, pins, flags)
                self.invoke(native, "boot", self.file, error=None if ok else "CONFIG_STATUS")
                reference = responding_model(state, pins, flags)
                with patch("hps_boot.time.sleep"):
                    if ok:
                        self.assertEqual(boot(reference.cable, IMAGE)[1], state)
                    else:
                        with self.assertRaisesRegex(ValueError, "CONFIG_STATUS"):
                            boot(reference.cable, IMAGE)

    def test_boot_diagnostics(self):
        model = Model(IMAGE)
        chip = model.cable.chip
        reply = chip.response

        def failed_status(words):
            if len(words) == 7:
                words[1], words[5], words[6] = 3, 0x1234, 0xC0DE
            reply(words)

        chip.response = failed_status
        self.invoke(model, "boot", self.file, error="00001234 0000c0de")

    def test_nonregular_and_oversized_images(self):
        fifo = self.file.with_suffix(".fifo")
        os.mkfifo(fifo)
        with self.file.open("wb") as file:
            file.truncate(16 * 1024 * 1024 + 1)
        for path in (fifo, self.file):
            model = Model()
            result = run(model, "boot", path)
            self.assertIn("regular image", result.stderr)
            self.assertFalse(model.opened)

    def test_rescan_retry(self):
        class Unstable(Model):
            attempts = 0

            def packet(self):
                p = super().packet()
                if len(p) == 20 and self.cable.chip.requested:
                    self.attempts += 1
                    if self.attempts < 3:
                        return p[:-1] + b"X"
                return p

        model = Unstable(IMAGE)
        self.invoke(model, "boot", self.file)
        self.assertEqual(model.attempts, 3)

    def test_non_page_aligned_resume(self):
        for native in (True, False):
            with self.subTest(native=native):
                log = []
                model = Model(IMAGE, "high", lambda *a, log=log: log.append(a))
                if native:
                    self.invoke(model, "boot", self.file)
                else:
                    boot(model.cable, IMAGE)
                blocks = [row[1:3] for row in log if row[0] == "program"]
                self.assertEqual(blocks[:2], [(0, 4096), (0x840, 4096)])
                self.assertEqual(model.cable.chip.offset, len(IMAGE))
                # Two busy replies (high field 31 then 0) before each ready.
                requests = [row[1] for row in log if row[0] == "flow request"]
                self.assertEqual(requests, [7, 7, 7, 0, 0, 1] + [0] * (len(blocks) - 1))

    def test_invalid_rbf_fields(self):
        for pos, value in [
            (0x408, 0),
            (0x408, 4097),
            (0x408, 0xFFFFF000),
            (0x40C, 0),
            (4096 + 12, 0),
            (8192 + 12, 0),
        ]:
            data = bytearray(IMAGE)
            data[pos : pos + 4] = value.to_bytes(4, "little")
            self.file.write_bytes(data)
            model = Model()
            result = run(model, "boot", self.file)
            self.assertIn("section", result.stderr)
            self.assertFalse(model.opened)

    def test_programming(self):
        for mode in ["single", "static", "dual", "short", "busy", "once"]:
            with self.subTest(mode=mode):
                log = []
                model = Model(IMAGE, mode, lambda *a, log=log: log.append(a))
                out = self.invoke(model, "boot", "--mhz", 15, self.file)
                self.assertIn(STATUS, out)
                self.assertEqual(model.cable.chip.offset, len(IMAGE))
                self.assertEqual(model.cable.chip.arm, mode == "static")
                self.assertEqual(model.writes[-2], SLOW)
                fast = model.writes.index(FAST)
                self.assertEqual(model.writes[fast - 1], model.writes[2])
                blocks = [entry[1:3] for entry in log if entry[0] == "program"]
                if mode == "short":
                    self.assertEqual(blocks[2], (8192, 16384))
                if mode == "busy":
                    self.assertTrue(all(n == 4096 for _, n in blocks))
                self.assertLessEqual(max(map(len, model.writes)), 32768 + 6)

    def test_late_configuration_reply(self):
        log = []
        model = Model(IMAGE, trace=lambda *a, log=log: log.append(a))
        chip = model.cable.chip
        reply = chip.response

        def delay(words):
            if chip.requested and words == [0]:
                chip.queue.extend([0] * 2108 + [2])
            reply(words)

        chip.response = delay
        self.invoke(model, "boot", self.file)
        self.assertNotIn(FAST, model.writes)
        # Drain, SYNC, command 5 and final status each select RESPONSE once.
        self.assertEqual(sum(row[0].startswith("IR ") and " 202 " in row[0] for row in log), 4)

    def test_arm_removed_during_polling(self):
        for native in (True, False):
            with self.subTest(native=native):
                log = []
                model = Model(
                    IMAGE,
                    "drop",
                    lambda *a, log=log: log.append(a),
                    pair_ack=True,
                    request_poll=2232,
                    status_gap=130,
                )
                if native:
                    self.invoke(model, "boot", self.file)
                else:
                    boot(model.cable, IMAGE)
                chip = model.cable.chip
                self.assertIn(("Arm removed", 0x202, 1), log)
                self.assertEqual(chip.request_polls, 2232)
                self.assertEqual(chip.status_queries, 1)
                self.assertEqual(chip.offset, len(IMAGE))
                # One RESPONSE selection per command, even across batch boundaries.
                self.assertEqual(
                    [
                        row[0].split()[1]
                        for row in log
                        if row[0].startswith("IR ") and " 202 " in row[0]
                    ],
                    ["14", "14", "14", "10"],
                )

    def test_rejected_request(self):
        model = Model(IMAGE, "rejected")
        chip = model.cable.chip
        self.invoke(model, "boot", "--mhz", 15, self.file, error="rejected")
        self.assertNotIn(FAST, model.writes)
        self.assertEqual(chip.offset, 0)

    def test_flow_error_restores_clock(self):
        model = Model(IMAGE, "error")
        self.invoke(model, "boot", "--mhz", 15, self.file, error="0x1002")
        self.assertEqual(model.writes[-2], SLOW)
        self.assertEqual(model.cable.chip.offset, 4096)

    def test_interrupted_batch(self):
        model = Model(IMAGE)
        result = run(model, "boot", "--mhz", 15, self.file, fault="interrupt")
        self.assertEqual(result.returncode, 130)
        self.assertEqual(model.writes[-2:], [SLOW, DISABLE])
        self.assertTrue(model.closed)

    def test_partial_output_resyncs_before_cleanup(self):
        model = Model(IMAGE)
        result = run(model, "boot", "--mhz", 15, self.file, fault="short")
        self.assertIn("short USB write", result.stderr)
        self.assertEqual(result.returncode, 1)
        assert model.partial is not None
        writes, controls = model.partial
        self.assertEqual(model.controls[controls:], model.controls[:controls])
        self.assertEqual(
            model.writes[writes:],
            [bytes.fromhex("84 aa"), bytes.fromhex("8a 86 1d 00 85 80 6a 9b")],
        )
        self.assertTrue(model.closed)

    def test_packet_failure_restores_clock(self):
        class ShortRead(Model):
            def packet(self):
                packet = super().packet()
                return packet[:1] if FAST in self.writes else packet

        model = ShortRead(IMAGE)
        self.invoke(model, "boot", "--mhz", 15, self.file, error="invalid FTDI")
        self.assertEqual(model.writes[-2], SLOW)
        self.assertEqual(model.cable.chip.offset, 0)

    def test_wrong_offset_and_stalls(self):
        for mode, error, blocks in [
            ("stall", "stalled", 8),
            ("ahead", "outside", 1),
            ("backward", "outside", 2),
        ]:
            with self.subTest(mode=mode):
                log = []
                model = Model(IMAGE, mode, lambda *a, log=log: log.append(a))
                self.invoke(model, "boot", self.file, error=error)
                self.assertEqual(sum(row[0] == "program" for row in log), blocks)
                self.assertEqual(model.cable.chip.status_queries, 0)


if __name__ == "__main__":
    unittest.main()
