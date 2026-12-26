import unittest
from unittest.mock import Mock, patch

from test_scan import REPLY, SINGLE

import de25_jtag as j

TOKEN = 0x695418DA
WORDS = [0x6000, 0, 0x1A0300, 0xC0000089, 3, 0, 15]
RAW = [0x18001, 1, 0x680C01, 0x300000225, 13, 1, 63]


def response(scans):
    # 14-bit IR capture followed by six returned MPSSE bytes per DR scan.
    return b"\x01\x20\x00" + b"".join(
        (x & 0xFFFFFFFF).to_bytes(4, "little") + bytes([(x >> 32) << 2, 0]) for x in scans
    )


class StatusTests(unittest.TestCase):
    @patch("os.urandom", return_value=TOKEN.to_bytes(4, "little"))
    def test_live_patterns(self, rng):
        for cmd1, cmd2, empty in [
            ([0, 0, 0, 2, 0], [0, 0, 1, 0], 43),
            ([0, 0, 1, 0, 0], [0, 0, 0, 0], 0),
        ]:
            cable = Mock()
            cable.read.side_effect = [
                b"\xfa\xaa",
                REPLY,
                response([0x3C0004001, 0x36B8B758F] + [0x680C00] * 30),
                response(cmd1),
                response([0x3C0004001, 0x1A550636B] + [0] * 126),
                response(cmd2),
                response([0] * empty + RAW + [0x680C00] * (121 - empty)),
            ]
            self.assertEqual(j.status(cable), WORDS)
            cable.write.assert_called_with(b"\x80\x6a\x9b")

    def test_wrong_echo_stops_before_config_status(self):
        cable = Mock()
        cable.read.side_effect = [b"\xfa\xaa", REPLY]
        with (
            patch("os.urandom", return_value=bytes(4)),
            patch.object(
                j, "exchange", side_effect=[[0] * 32, [0] * 5, [0x3C0004001, 7]]
            ) as exchange,
        ):
            with self.assertRaisesRegex(ValueError, "echo mismatch"):
                j.status(cable)
            self.assertEqual(exchange.call_count, 3)

    def test_timeout(self):
        with patch.object(j, "exchange", return_value=[0x680C00] * 128) as exchange:
            with self.assertRaisesRegex(TimeoutError, "512 polls"):
                j.query(Mock(), [0x200000004])
            self.assertEqual(exchange.call_count, 5)

    def test_single_device_refused(self):
        cable = Mock()
        cable.read.side_effect = [b"\xfa\xaa", SINGLE]
        with self.assertRaisesRegex(ValueError, "ARM"):
            j.status(cable)
        self.assertEqual(cable.write.call_count, 4)


if __name__ == "__main__":
    unittest.main()
