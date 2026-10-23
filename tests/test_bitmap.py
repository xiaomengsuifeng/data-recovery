import random
import unittest
from unittest.mock import patch

from recovery_core.carving import Geometry, _unallocated, free_runs
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope


def reference_runs(bitmap, volume):
    runs, start = [], None
    for cluster in range(volume.cluster_count):
        allocated = bitmap[cluster // 8] & (1 << (cluster % 8))
        if allocated and start is not None:
            runs.append((volume.start + start * volume.cluster_size,
                         volume.start + cluster * volume.cluster_size))
            start = None
        elif not allocated and start is None:
            start = cluster
    if start is not None:
        runs.append((volume.start + start * volume.cluster_size, volume.end))
    return runs


class AllocationBitmapTests(unittest.TestCase):
    def test_all_single_byte_patterns_and_partial_tail_clusters(self):
        for count in range(1, 9):
            volume = Geometry(1536, 512, count)
            for value in range(256):
                with self.subTest(count=count, value=value):
                    bitmap = bytes([value])
                    self.assertEqual(list(free_runs(bitmap, volume)), reference_runs(bitmap, volume))
                    for first in range(count):
                        for last in range(first, count):
                            expected = all(not value & (1 << n) for n in range(first, last + 1))
                            self.assertEqual(_unallocated(bitmap, volume,
                                volume.start + first * 512 + 1, volume.start + last * 512 + 511), expected)

    def test_uniform_mixed_sparse_and_chunk_boundary_runs_match_reference(self):
        rng = random.Random(401)
        for count in (0, 1, 4095, 4096, 4097, 8191, 8192, 8193):
            required = (count + 7) // 8
            patterns = [bytes(required), b"\xff" * required, rng.randbytes(required),
                        (bytes(511) + b"\x80" + b"\x01" + bytes(511))[:required]]
            for index, bitmap in enumerate(patterns):
                bitmap = bitmap.ljust(required, b"\0")
                volume = Geometry(4096, 4096, count)
                with self.subTest(count=count, pattern=index):
                    self.assertEqual(list(free_runs(bitmap, volume)), reference_runs(bitmap, volume))

    def test_range_checks_across_bytes_and_blocks_match_independent_bits(self):
        rng = random.Random(402)
        volume = Geometry(512, 512, 9003)
        for _ in range(300):
            bitmap = bytearray((volume.cluster_count + 7) // 8)
            for _ in range(12):
                cluster = rng.randrange(volume.cluster_count)
                bitmap[cluster // 8] |= 1 << (cluster % 8)
            first = rng.randrange(volume.cluster_count)
            last = rng.randrange(first, volume.cluster_count)
            expected = all(not bitmap[n // 8] & (1 << (n % 8)) for n in range(first, last + 1))
            self.assertEqual(_unallocated(bytes(bitmap), volume,
                volume.start + first * 512, volume.start + (last + 1) * 512), expected)

    def test_allocation_just_outside_interval_is_ignored(self):
        volume = Geometry(2048, 512, 9000)
        for first, last in ((1, 6), (7, 8), (9, 8192), (4095, 4097)):
            bitmap = bytearray((volume.cluster_count + 7) // 8)
            for n in (first - 1, last + 1):
                bitmap[n // 8] |= 1 << (n % 8)
            begin, end = volume.start + first * 512, volume.start + (last + 1) * 512
            self.assertTrue(_unallocated(bitmap, volume, begin, end))
            for n in (first, (first + last) // 2, last):
                changed = bytearray(bitmap)
                changed[n // 8] |= 1 << (n % 8)
                self.assertFalse(_unallocated(changed, volume, begin, end))

    def test_padding_never_produces_ranges_outside_volume(self):
        volume = Geometry(1024, 512, 9)
        for bitmap in (b"\0\0\xff", b"\0\xfe\0", b"\0\0\0"):
            self.assertEqual(list(free_runs(bitmap, volume)), [(volume.start, volume.end)])
            self.assertTrue(_unallocated(bitmap, volume, volume.start, volume.end))

    def test_truncated_bitmap_cannot_claim_unallocated_space(self):
        volume = Geometry(0, 512, 9)
        with self.assertRaisesRegex(RecoveryError, "bitmap"):
            list(free_runs(b"\0", volume))
        self.assertFalse(_unallocated(b"\0", volume, volume.start, volume.end))

    def test_empty_reversed_and_outside_ranges_are_rejected(self):
        volume = Geometry(512, 512, 16)
        for begin, end in ((512, 512), (1024, 512), (0, 513), (512, volume.end + 1)):
            self.assertFalse(_unallocated(bytes(2), volume, begin, end))
        self.assertEqual(list(free_runs(b"", Geometry(512, 512, 0))), [])

    def test_cancellation_before_and_during_fast_paths(self):
        volume = Geometry(0, 512, 16384)
        for bitmap in (bytes(2048), b"\xff" * 2048):
            control = TaskControl()
            control.cancelled.set()
            with task_scope(control), self.assertRaises(OperationCancelled):
                list(free_runs(bitmap, volume))
        with task_scope(control), self.assertRaises(OperationCancelled):
            _unallocated(bytes(2048), volume, volume.start, volume.end)
        for operation in (lambda: list(free_runs(bytes(2048), volume)),
                          lambda: _unallocated(bytes(2048), volume, volume.start, volume.end)):
            with patch("recovery_core.carving.checkpoint", side_effect=[None, OperationCancelled()]):
                with self.assertRaises(OperationCancelled):
                    operation()
