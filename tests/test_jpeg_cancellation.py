"""Cancel long marker scans at deterministic byte positions, without timers."""
import hashlib
import unittest

from recovery_core import jpeg
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from test_jpeg import minimal_jpeg


BUDGET = 64 * 1024


class CancellingBytes(bytes):
    def __new__(cls, data, control, trigger):
        value = super().__new__(cls, data)
        value.control = control
        value.trigger = trigger
        value.farthest = 0
        return value

    def __getitem__(self, key):
        if isinstance(key, int):
            self.farthest = max(self.farthest, key)
            if key >= self.trigger:
                self.control.cancelled.set()
        elif key.start is not None:
            self.farthest = max(self.farthest, key.start)
            if key.start >= self.trigger:
                self.control.cancelled.set()
        return super().__getitem__(key)


class JpegCancellationTests(unittest.TestCase):
    def assert_bounded_cancel(self, data, trigger, operation=jpeg.inspect_jpeg):
        control = TaskControl()
        watched = CancellingBytes(data, control, trigger)
        with task_scope(control), self.assertRaises(OperationCancelled):
            operation(watched)
        self.assertTrue(control.cancelled.is_set())
        self.assertLessEqual(watched.farthest, trigger + BUDGET + 2)

    def test_header_fill_and_truncated_fill_cancel_within_byte_budget(self):
        original = minimal_jpeg()
        for tail in (original[2:], b''):
            for trigger in (2, BUDGET + 3):
                with self.subTest(tail=bool(tail), trigger=trigger):
                    self.assert_bounded_cancel(original[:2] + b'\xff' * (4 * BUDGET) + tail, trigger)

    def test_entropy_fill_and_truncated_fill_cancel_within_byte_budget(self):
        prefix = minimal_jpeg()[:-2]
        for tail in (b'\xd9', b''):
            for offset in (0, BUDGET + 1):
                with self.subTest(tail=bool(tail), offset=offset):
                    self.assert_bounded_cancel(prefix + b'\xff' * (4 * BUDGET) + tail,
                                               len(prefix) + offset)

    def test_stuffed_bytes_and_restart_markers_cancel_within_byte_budget(self):
        prefix = minimal_jpeg()[:-3]
        for code in (0, 0xd0, 0xd7):
            for offset in (1, BUDGET + 3):
                with self.subTest(code=code, offset=offset):
                    self.assert_bounded_cancel(prefix + bytes((255, code)) * (2 * BUDGET) + b'\xff\xd9',
                                               len(prefix) + offset)

    def test_baseline_entropy_restart_fill_has_its_own_cancel_budget(self):
        tables = {(0, 0): {(1, 0): 0}, (1, 0): {(1, 0): 0}}
        def entropy(data):
            jpeg._entropy(data, {1: (1, 1, 0)}, [(1, 0, 0)], tables, 16, 8, 1)
        self.assert_bounded_cancel(b'\x3f' + b'\xff' * (4 * BUDGET) + b'\xd0\x3f', 1, entropy)

    def test_valid_marker_and_restart_padding_boundaries_preserve_results(self):
        for length in (0, 1, BUDGET - 1, BUDGET, BUDGET + 1, BUDGET * 2):
            ordinary = minimal_jpeg()
            restart = minimal_jpeg(restart=True)
            examples = (ordinary[:2] + b'\xff' * length + ordinary[2:],
                        restart.replace(b'\xff\xd0', b'\xff' * length + b'\xff\xd0'))
            for index, data in enumerate(examples):
                with self.subTest(length=length, case=index):
                    self.assertEqual(jpeg.inspect_jpeg(data), {
                        'size': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                        'width': 16, 'height': 8, 'validation': 'baseline_entropy'})

    def test_uncancelled_long_invalid_marker_paths_keep_error_classification(self):
        original = minimal_jpeg()
        for data, error in (
                (original[:2] + b'\xff' * (BUDGET + 1), jpeg.IncompleteJpeg),
                (original[:-3] + b'\xff' * (BUDGET + 1), jpeg.IncompleteJpeg),
                (original[:-3] + b'\xff\0' * BUDGET + b'\xff\xd9', jpeg.InvalidJpeg),
                (original[:-3] + b'\xff\xd0' * BUDGET + b'\xff\xd9', jpeg.InvalidJpeg)):
            with self.subTest(error=error.__name__, ending=data[-2:]), self.assertRaises(error):
                jpeg.inspect_jpeg(data)


if __name__ == '__main__':
    unittest.main()
