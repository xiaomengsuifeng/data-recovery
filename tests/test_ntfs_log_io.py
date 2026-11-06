import hashlib
import io
import unittest
from unittest.mock import patch

from recovery_core import ntfs_log
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope


class HistoricalCopyTests(unittest.TestCase):
    def test_multiple_extents_and_hash_only_match_exact_bytes(self):
        data = b'head-0123456789-tail'
        extents = [{'image_offset': 5, 'length': 10}, {'image_offset': 0, 'length': 4}]
        expected = b'0123456789head'
        for output in (None, io.BytesIO()):
            with patch.object(ntfs_log, 'READ_BLOCK', 3):
                digest = ntfs_log.copy_ranges(io.BytesIO(data), extents, output)
            self.assertEqual(digest, hashlib.sha256(expected).hexdigest())
            if output is not None:
                self.assertEqual(output.getvalue(), expected)

    def test_short_write_is_rejected_before_the_next_extent(self):
        class ShortWriter(io.BytesIO):
            def write(self, value):
                return super().write(value[:1])

        output = ShortWriter()
        with self.assertRaisesRegex(RecoveryError, 'Short write'):
            ntfs_log.copy_ranges(io.BytesIO(b'abcdef'),
                                 [{'image_offset': 0, 'length': 3}, {'image_offset': 3, 'length': 3}], output)
        self.assertEqual(output.getvalue(), b'a')

    def test_no_progress_and_invalid_write_counts_fail(self):
        for count in (None, 0, -1, 10):
            output = unittest.mock.Mock()
            output.write.return_value = count
            with self.subTest(count=count), self.assertRaisesRegex(RecoveryError, 'Short write'):
                ntfs_log.copy_ranges(io.BytesIO(b'abc'), [{'image_offset': 0, 'length': 3}], output)
            output.write.assert_called_once_with(b'abc')

    def test_output_error_propagates(self):
        output = unittest.mock.Mock()
        output.write.side_effect = OSError('disk full')
        with self.assertRaisesRegex(OSError, 'disk full'):
            ntfs_log.copy_ranges(io.BytesIO(b'abc'), [{'image_offset': 0, 'length': 3}], output)

    def test_source_truncation_and_cancellation_do_not_report_a_hash(self):
        with self.assertRaises(RecoveryError):
            ntfs_log.copy_ranges(io.BytesIO(b'a'), [{'image_offset': 0, 'length': 2}])
        control = TaskControl()
        control.cancelled.set()
        output = io.BytesIO()
        with task_scope(control), self.assertRaises(OperationCancelled):
            ntfs_log.copy_ranges(io.BytesIO(b'a'), [{'image_offset': 0, 'length': 1}], output)
        self.assertEqual(output.getvalue(), b'')

    def test_empty_extent_list_hashes_empty_bytes(self):
        self.assertEqual(ntfs_log.copy_ranges(io.BytesIO(b'ignored'), []), hashlib.sha256(b'').hexdigest())
