"""Offline tests. Exercise the generated FTDI bytes without opening libusb."""

import random
import struct
import unittest
from unittest.mock import Mock, patch

from decode import scans, verify_transfer
from hps_boot import ARM, FPGA, Loader, boot, check_image
from sim.cable import SimCable


def fixture():
    # Layout-only test image, deliberately unrelated to a loadable bitstream.
    data = bytearray(bytes(range(256)) * 256)
    for pos, length, name in [
        (1024, 4096, b"CMF\0"),
        (4096, 4096, b"HPIO"),
        (8192, 57344, b"HPS\0"),
    ]:
        struct.pack_into("<I4xI4s", data, pos, 0x97566593, length, name)
    data[12288] = 1  # exercise the extra TDI bit
    return bytes(data)


IMAGE = fixture()


@patch("hps_boot.time.sleep")
class BootTests(unittest.TestCase):
    def test_transfer_clock(self, sleep):
        with self.assertRaisesRegex(ValueError, "clock"):
            boot(Mock(), IMAGE, mhz=2)
        for mode in ("dual", "error"):
            with self.subTest(mode=mode):
                cable = SimCable(IMAGE, mode)
                with patch.object(cable, "write", wraps=cable.write) as write:
                    if mode == "error":
                        with self.assertRaisesRegex(ValueError, "configuration error"):
                            boot(cable, IMAGE, mhz=15)
                    else:
                        boot(cable, IMAGE)
                from de25_jtag import FINISH, QUERY

                writes = [call.args[0] for call in write.call_args_list]
                fast = writes.index(b"\x86\x01\x00")
                self.assertEqual(writes[:fast].count(QUERY + FINISH), 2)
                self.assertEqual(writes[fast - 1], QUERY + FINISH)
                self.assertEqual(writes[-2:], [b"\x86\x1d\x00", b"\x80\x6a\x9b"])

    def test_slow_transfer_clock(self, sleep):
        cable = SimCable(IMAGE)
        with patch.object(cable, "write", wraps=cable.write) as write:
            boot(cable, IMAGE, mhz=1)
        self.assertNotIn(b"\x86\x01\x00", [call.args[0] for call in write.call_args_list])

    def test_transfer_deadline(self, sleep):
        large = bytearray(16 * 1024 * 1024)
        large[: len(IMAGE)] = IMAGE
        struct.pack_into("<I", large, 8192 + 8, len(large) - 8192)

        # Advance the clock during the last block only, before its flow query.
        block = Loader.block

        def timed_block(loader, payload, extra):
            block(loader, payload, extra)
            if loader.cable.chip.offset == len(image):
                clock.return_value = elapsed

        for image, mhz, limit in [(IMAGE, 1, 120), (large, 15, 120), (large, 1, 402.654)]:
            for elapsed in (limit - 0.001, limit):
                with (
                    self.subTest(size=len(image), mhz=mhz, elapsed=elapsed),
                    patch("hps_boot.time.monotonic", return_value=0) as clock,
                    patch.object(Loader, "block", timed_block),
                ):
                    cable = SimCable(image)
                    if elapsed < limit:
                        boot(cable, image, mhz=mhz)
                    else:
                        with self.assertRaisesRegex(TimeoutError, "transfer stalled"):
                            boot(cable, image, mhz=mhz)

    def test_decode_generated_mpsse(self, sleep):
        tx, rx = bytearray(), bytearray()

        class Recorder(SimCable):
            def write(self, data):
                tx.extend(data)
                super().write(data)

            def read(self, count):
                data = super().read(count)
                rx.extend(data)
                return data

        for mode, blocks in [("short", 5), ("high", 6)]:
            with self.subTest(mode=mode):
                tx.clear()
                rx.clear()
                boot(Recorder(IMAGE, mode), IMAGE)
                rows = list(scans(tx, rx))
                self.assertEqual(verify_transfer(rows, IMAGE), blocks)
                with self.assertRaisesRegex(ValueError, "mismatch"):
                    verify_transfer(rows, b"X" + IMAGE[1:])

    def test_layout(self, sleep):
        check_image(IMAGE)
        for image in (
            b"",
            IMAGE[:-1],
            IMAGE + b"\xff",
            bytes(len(IMAGE)),
            IMAGE[:4096] + IMAGE[8192:],
            b"JIC\0" + bytes(6000),
        ):
            with self.assertRaises(ValueError):
                boot(Mock(), image)

    def test_chain_and_flow(self, sleep):
        for mode in ("single", "static", "dual", "once", "busy", "short"):
            with self.subTest(mode=mode):
                log = []
                cable = SimCable(IMAGE, mode, lambda *a, log=log: log.append(a))
                result = boot(cable, IMAGE)
                self.assertEqual(result, [0x6000, 0, 0x1A0300, 0xC0000089, 3, 0, 15])
                self.assertEqual(cable.chip.offset, len(IMAGE))
                self.assertEqual(cable.chip.arm, mode == "static")
                self.assertFalse(cable.pending)
                blocks = [v[1:3] for v in log if v[0] == "program"]
                if mode == "short":
                    self.assertEqual(blocks[2], (8192, 16384))
                elif mode == "busy":
                    self.assertTrue(all(n == 4096 for _, n in blocks))
                elif mode != "once":
                    self.assertEqual(blocks[:3], [(0, 4096), (4096, 8192), (12288, 16384)])

    def test_flow_error(self, sleep):
        cable = SimCable(IMAGE, "error")
        with self.assertRaisesRegex(ValueError, "0x1002"):
            boot(cable, IMAGE)
        self.assertEqual(cable.chip.offset, 4096)

    def test_program_framing(self, sleep):
        # Shrink from 8 to 4 bytes. The old byte at index 4 is odd,
        # the next image byte after the short block is even.
        image = bytes.fromhex("00 01 02 03 05 06 07 08 09 0a 0b 0c 0e 0f 10 11")
        for policy, bits in [
            ("lookahead", (1, 0, 0)),
            ("zero", (0, 0, 0)),
            ("retained", (0, 1, 1)),
        ]:
            for mode, ids in [("single", [FPGA]), ("static", [ARM, FPGA])]:
                with self.subTest(policy=policy, mode=mode):

                    def start(mode=mode, policy=policy, ids=ids, bits=bits):
                        cable = SimCable(image, mode, trailing=policy)
                        cable.chip.clock(0, 0)  # Reset to Idle
                        loader = Loader(cable, ids)
                        loader.block(image[:8], bits[0])
                        return loader

                    loader = start()
                    loader.block(image[8:12], bits[1])
                    loader.block(image[12:], bits[2])
                    self.assertEqual(loader.cable.chip.offset, len(image))
                    with self.assertRaisesRegex(ValueError, "framing"):
                        start().block(image[8:12], bits[1] ^ 1)
                    with self.assertRaisesRegex(ValueError, "RBF mismatch"):
                        start().block(image[8:11] + b"X", bits[1])
                    with self.assertRaisesRegex(ValueError, "framing"):
                        loader = start()
                        loader.cable.chip.count -= 1
                        loader.cable.chip.program()

    def test_initial_pair(self, sleep):
        for ack in (False, True):
            chip = SimCable(IMAGE, pair_ack=ack).chip
            chip.mailbox(0x300000000)
            chip.mailbox(0x200000000)
            self.assertEqual(list(chip.queue), [3] if ack else [])

    def test_command_5_delayed_response(self, sleep):
        for poll, previous in ((770, 2), (2110, 0)):  # Quartus and standalone
            with self.subTest(poll=poll):
                loader = Loader(Mock(), [FPGA])
                replies = [0] * (poll - 2) + [previous, 3] + [62] * (-poll % 128)
                batches = [replies[i : i + 128] for i in range(0, len(replies), 128)]
                loader.scans = Mock(side_effect=[[], *batches])
                self.assertEqual(loader.command([0x200000005]), [0])
                self.assertEqual(
                    [c.kwargs["select"] for c in loader.scans.call_args_list[1:]],
                    [True] + [False] * (len(batches) - 1),
                )

    def test_live_flow(self, sleep):
        # Replay the standalone flow replies without storing a firmware image.
        image = random.Random(25).randbytes(0xD4000)
        offsets = [
            0,
            0x1000,
            0x3000,
            0x7000,
            0xF000,
            0x1F000,
            0x3F000,
            0x69040,
            0x6A040,
            0x6C040,
            0x74040,
            0x84040,
            0xA4040,
            0xAE040,
            0xB0040,
            0xC0040,
            0xD4000,
        ]
        sizes = [
            4096,
            8192,
            16384,
            32768,
            65536,
            131072,
            262144,
            131072,
            65536,
            32768,
            65536,
            131072,
            196544,
            131072,
            65536,
            81856,
        ]
        busy = {0x69040, 0x6A040, 0x6C040, 0xAE040, 0xB0040}
        replies = []
        for pos in offsets:
            if pos in busy:
                replies.extend([[pos | 1], [pos | 1]])
            replies.append([pos])
        loader = Loader(Mock(), [FPGA])
        loader.scans = Mock(side_effect=replies)
        loader.block = Mock()
        loader.command = Mock(return_value=[0x6000, 0, 0x1A0300, 0xC0000089, 1, 0, 15])
        self.assertEqual(loader.transfer(image)[4], 1)
        self.assertEqual(loader.block.call_count, len(sizes))
        for call, start, size in zip(loader.block.call_args_list, offsets[:-1], sizes, strict=True):
            self.assertEqual(call.args[0], image[start : start + size])

    def test_timeouts(self, sleep):
        loader = Loader(Mock(), [FPGA])
        loader.scans = Mock(return_value=[0x1001])
        with self.assertRaisesRegex(TimeoutError, "0x1001"):
            loader.flow(0)
        self.assertEqual(loader.scans.call_count, 512)
        loader.scans = Mock(return_value=[0])
        with self.assertRaisesRegex(TimeoutError, "last reply"):
            loader.command([0x200000004])

    def test_invalid_offsets(self, sleep):
        loader = Loader(Mock(), [FPGA])
        loader.scans = Mock(return_value=[(1 << 32) | 4])
        with self.assertRaisesRegex(ValueError, "initial offset 0x4"):
            loader.transfer(IMAGE)
        for mode, error in [
            ("stall", TimeoutError),
            ("ahead", ValueError),
            ("backward", ValueError),
        ]:
            with self.subTest(mode=mode), self.assertRaisesRegex(error, "stalled|outside"):
                boot(SimCable(IMAGE, mode), IMAGE)

    def test_rejected_request(self, sleep):
        loader = Loader(Mock(), [FPGA])
        loader.scans = Mock()
        loader.command = Mock(side_effect=[None, [0xF0001000, 0], [1]])
        with (
            patch("hps_boot.os.urandom", return_value=bytes(4)),
            self.assertRaisesRegex(ValueError, "rejected"),
        ):
            loader.request()
        loader.cable.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
