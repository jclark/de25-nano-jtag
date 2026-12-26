import unittest
from unittest.mock import Mock

import de25_jtag as j

# Channel A data after the FTDI status header, from the Quartus scan.
REPLY = bytes.fromhex("fc ff dd c0 62 43 77 64 a0 4b ff c0 ec 0f ff ff ff ff")
SINGLE = bytes.fromhex("fc ff dd c0 62 43 ff c0 ec 0f ff ff ff ff ff ff ff ff")


class ScanTests(unittest.TestCase):
    def test_wire(self):
        cable = Mock()
        cable.read.side_effect = [b"\xfa\xaa", REPLY]
        self.assertEqual(j.scan(cable), [0x4BA06477, 0x4362C0DD])
        writes = [args[0] for args, _ in cable.write.call_args_list]
        self.assertEqual(writes[0], b"\x84\xaa")
        self.assertEqual(
            writes[2],
            bytes.fromhex(
                "6b 05 bf 6b 05 8b 39 0f 00 ff c0 ec 0f ff ff ff ff ff ff ff ff ff ff ff ff "
                "4b 05 bf 4b 00 00 87"
            ),
        )
        self.assertEqual(writes[-1], b"\x80\x6a\x9b")

    def test_single(self):
        self.assertEqual(j.decode_ids(SINGLE), [j.FPGA])

    def test_bad_chain(self):
        for reply in [
            REPLY[:-1],
            bytes(18),
            b"\xff" * 18,
            REPLY[:-1] + b"\x00",
            REPLY[:6] + b"\0" * 4 + REPLY[10:],
        ]:
            with self.assertRaises(ValueError):
                j.decode_ids(reply)

    def test_sync_failure(self):
        cable = Mock()
        cable.read.return_value = b"\0\0"
        with self.assertRaises(ValueError):
            j.scan(cable)
        cable.write.assert_called_once_with(b"\x84\xaa")

    def test_timeout_disables_mux(self):
        cable = Mock()
        cable.read.side_effect = [b"\xfa\xaa", TimeoutError()]
        with self.assertRaises(TimeoutError):
            j.scan(cable)
        cable.write.assert_called_with(b"\x80\x6a\x9b")

    def test_status(self):
        self.assertEqual(j.packet_data(b"\x32\x00"), b"")
        self.assertEqual(
            j.packet_data(b"\x32\x60" + b"X" * 510 + b"\x32\x60" + REPLY), b"X" * 510 + REPLY
        )
        with self.assertRaises(ValueError):
            j.packet_data(b"\x32")

    def test_split_read(self):
        cable = j.Cable()
        packets = iter([b"\x32\x00", b"\x32\x60" + REPLY[:2], b"\x32\x60" + REPLY[2:]])

        def feed(endpoint, buf, timeout=1000):
            self.assertEqual(endpoint, 0x81)
            self.assertGreater(timeout, 0)
            part = next(packets)
            buf[: len(part)] = part
            return len(part)

        cable.transfer = feed
        self.assertEqual(cable.read(18), REPLY)


if __name__ == "__main__":
    unittest.main()
