"""Offline tests. Exercise the generated FTDI bytes without opening libusb."""
import struct
import unittest
from unittest.mock import Mock, patch

from hps_boot import Loader, boot, check_image, FPGA
from sim.cable import SimCable
from decode import scans, verify_transfer


def fixture():
    # Layout-only test image, deliberately unrelated to a loadable bitstream.
    data = bytearray(bytes(range(256)) * 256)
    for pos, length, name in [(1024, 4096, b'CMF\0'), (4096, 4096, b'HPIO'),
                              (8192, 57344, b'HPS\0')]:
        struct.pack_into('<I4xI4s', data, pos, 0x97566593, length, name)
    data[12288] = 1  # exercise the extra TDI bit
    return bytes(data)


IMAGE = fixture()


@patch('hps_boot.time.sleep')
class BootTests(unittest.TestCase):
    def test_decode_generated_mpsse(self, sleep):
        tx, rx = bytearray(), bytearray()

        class Recorder(SimCable):
            def write(self, data):
                tx.extend(data)
                super().write(data)

            def read(self, n):
                data = super().read(n)
                rx.extend(data)
                return data

        boot(Recorder(IMAGE, 'short'), IMAGE)
        rows = list(scans(tx, rx))
        self.assertEqual(verify_transfer(rows, IMAGE), 5)
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            verify_transfer(rows, b'X' + IMAGE[1:])

    def test_layout(self, sleep):
        check_image(IMAGE)
        for image in (b'', IMAGE[:-1], IMAGE+b'\xff', bytes(len(IMAGE)),
                      IMAGE[:4096]+IMAGE[8192:], b'JIC\0'+bytes(6000)):
            with self.assertRaises(ValueError):
                boot(None, image)

    def test_chain_and_flow(self, sleep):
        for mode in ('single', 'static', 'dual', 'once', 'busy', 'short'):
            with self.subTest(mode=mode):
                log = []
                cable = SimCable(IMAGE, mode, lambda *a: log.append(a))
                result = boot(cable, IMAGE)
                self.assertEqual(result, [0x6000, 0, 0x1a0300, 0xc0000089, 3, 0, 15])
                self.assertEqual(cable.chip.offset, len(IMAGE))
                self.assertEqual(cable.chip.arm, mode == 'static')
                self.assertFalse(cable.pending)
                blocks = [v[1:3] for v in log if v[0] == 'program']
                if mode == 'short':
                    self.assertEqual(blocks[2], (8192, 16384))
                elif mode == 'busy':
                    self.assertTrue(all(n == 4096 for _, n in blocks))
                elif mode != 'once':
                    self.assertEqual(blocks[:3], [(0, 4096), (4096, 8192), (12288, 16384)])

    def test_flow_error(self, sleep):
        cable = SimCable(IMAGE, 'error')
        with self.assertRaisesRegex(ValueError, '0x1002'):
            boot(cable, IMAGE)
        self.assertEqual(cable.chip.offset, 4096)

    def test_command_5_delayed_response(self, sleep):
        loader = Loader(Mock(), [FPGA])
        loader.scans = Mock(side_effect=[[]] + [[0]*128]*6 + [[2, 3]+[62]*126])
        self.assertEqual(loader.command([0x200000005]), [0])
        self.assertEqual([c.kwargs['select'] for c in loader.scans.call_args_list[1:]],
                         [True] + [False]*6)

    def test_timeouts(self, sleep):
        loader = Loader(Mock(), [FPGA])
        loader.scans = Mock(return_value=[0x1001])
        with self.assertRaisesRegex(TimeoutError, '0x1001'):
            loader.flow(0)
        self.assertEqual(loader.scans.call_count, 512)
        loader.scans = Mock(return_value=[0])
        with self.assertRaisesRegex(TimeoutError, 'last reply'):
            loader.command([0x200000004])

    def test_invalid_offsets(self, sleep):
        for sequence in ([4], [0, 4100], [0, 4096, 0], [0]*9):
            with self.subTest(sequence=sequence):
                loader = Loader(Mock(), [FPGA])
                loader.block = Mock()
                loader.flow = Mock(side_effect=[(n, False) for n in sequence])
                with self.assertRaises((TimeoutError, ValueError)):
                    loader.transfer(IMAGE)

    def test_rejected_request(self, sleep):
        loader = Loader(Mock(), [FPGA])
        loader.scans = Mock()
        loader.command = Mock(side_effect=[None, [0xf0001000, 0], [1]])
        with patch('hps_boot.os.urandom', return_value=bytes(4)):
            with self.assertRaisesRegex(ValueError, 'rejected'):
                loader.request()
        loader.cable.write.assert_not_called()


if __name__ == '__main__':
    unittest.main()
