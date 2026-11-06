import random
import unittest
from unittest.mock import patch

from recovery_core.carving import Geometry, free_runs, free_runs_in_range
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, checkpoint, task_scope


def reference_runs(bitmap, volume):
    """Small per-cluster oracle independent of production block/byte paths."""
    spans, start = [], None
    for cluster in range(volume.cluster_count):
        if bitmap[cluster // 8] & (1 << (cluster % 8)):
            if start is not None:
                spans.append((volume.start + start * volume.cluster_size,
                              volume.start + cluster * volume.cluster_size))
                start = None
        elif start is None:
            start = cluster
    if start is not None:
        spans.append((volume.start + start * volume.cluster_size, volume.end))
    return spans


class FreeRunsTests(unittest.TestCase):
    def assert_matches(self, bitmap, volume):
        expected = reference_runs(bitmap, volume)
        actual = list(free_runs(bitmap, volume))
        self.assertEqual(actual, expected,
                         f"bitmap={bitmap[:16].hex()}, bytes={len(bitmap)}, geometry={volume}")

    def test_every_two_byte_combination(self):
        # Exhaust byte joins without creating 65,536 verbose subtest records.
        volume = Geometry(19, 512, 16)
        for value in range(65536):
            self.assert_matches(value.to_bytes(2, "little"), volume)

    def test_partial_final_byte_ignores_unused_bits(self):
        for value in range(256):
            for valid_bits in range(1, 9):
                self.assert_matches(bytes([value]), Geometry(7, 4096, valid_bits))
                for prefix in (0, 255):
                    self.assert_matches(bytes([prefix, value]), Geometry(7, 4096, 8 + valid_bits))

    def test_free_ranges_join_across_block_boundaries_only_when_adjacent(self):
        cases = (bytes(1025), b"\xff" * 1025,
                 bytes(512) + b"\xff" + bytes(512),
                 b"\xff" * 511 + b"\x7f\xfe" + b"\xff" * 511,
                 b"\x55" * 513, b"\xaa" * 1025,
                 bytes(511) + b"\x80\x01" + bytes(511))
        for bitmap in cases:
            for unused_bits in (0, 1, 3, 7):
                self.assert_matches(bitmap, Geometry(2048, 65536, len(bitmap) * 8 - unused_bits))

    def test_random_mixed_layouts_match_per_cluster_oracle(self):
        random_source = random.Random(20261028)
        for _ in range(200):
            count = random_source.randrange(1, 9000)
            bitmap = random_source.randbytes((count + 7) // 8)
            volume = Geometry(random_source.randrange(8192), random_source.choice((512, 4096, 65536)), count)
            self.assert_matches(bitmap, volume)

    def test_zero_clusters_and_extra_bytes_are_ignored(self):
        for bitmap in (b"", b"\0", b"\xff", bytes(1024)):
            self.assertEqual(list(free_runs(bitmap, Geometry(13, 512, 0))), [])
        for extra in (b"\0", b"\xff", b"\x55" * 512):
            self.assertEqual(list(free_runs(b"\xf8" + extra, Geometry(13, 512, 3))),
                             [(13, 13 + 3 * 512)])
            self.assertEqual(list(free_runs(b"\x07" + extra, Geometry(13, 512, 3))), [])

    def test_truncated_bitmap_is_rejected_before_yielding(self):
        for bitmap, count in ((b"", 1), (b"\0", 9), (bytes(512), 4097)):
            with self.assertRaisesRegex(RecoveryError, "Truncated allocation bitmap"):
                next(free_runs(bitmap, Geometry(0, 512, count)))

    def test_cancel_before_enumeration(self):
        control = TaskControl()
        control.cancelled.set()
        for value in (0, 255, 85):
            with task_scope(control), self.assertRaises(OperationCancelled):
                next(free_runs(bytes([value]) * 1024, Geometry(17, 4096, 8192)))

    def test_cancel_during_all_fast_and_mixed_paths(self):
        for value in (0, 255, 85):
            control = TaskControl()
            calls = 0

            def cancel_second_block():
                nonlocal calls
                calls += 1
                if calls == 2:
                    control.cancelled.set()
                checkpoint()

            observed = []
            volume = Geometry(17, 512, 8192)
            with patch("recovery_core.carving.checkpoint", side_effect=cancel_second_block), task_scope(control):
                with self.assertRaises(OperationCancelled):
                    for span in free_runs(bytes([value]) * 1024, volume):
                        observed.append(span)
            self.assertEqual(calls, 2)
            # The final free bit is still pending when the next block cancels.
            self.assertEqual(len(observed), 2047 if value == 85 else 0)
            self.assertTrue(all(end <= volume.start + 4096 * volume.cluster_size for _, end in observed))


class FreeRunWindowTests(unittest.TestCase):
    def assert_window(self, bitmap, volume, start, end):
        expected = [(max(a, start), min(b, end)) for a, b in reference_runs(bitmap, volume)
                    if max(a, start) < min(b, end)]
        self.assertEqual(list(free_runs_in_range(bitmap, volume, start, end)), expected)

    def test_all_byte_values_and_partial_cluster_windows(self):
        for value in range(256):
            for count in (1, 5, 8, 9, 15, 16):
                volume = Geometry(19, 512, count)
                bitmap = bytes((value, value ^ 255))
                for start, end in ((0, volume.end + 100), (20, 530), (518, 2067),
                                   (volume.end - 1, volume.end), (19, 19)):
                    self.assert_window(bitmap, volume, start, end)

    def test_random_windows_match_independent_per_cluster_oracle(self):
        rng = random.Random(20261106)
        for _ in range(300):
            count = rng.randrange(1, 9000)
            bitmap = rng.randbytes((count + 7) // 8)
            volume = Geometry(rng.randrange(8192), rng.choice((512, 4096, 65536)), count)
            start, end = sorted(rng.randrange(-512, volume.end + 1024) for _ in range(2))
            self.assert_window(bitmap, volume, start, end)

    def test_block_boundaries_and_empty_outside_windows(self):
        for bitmap in (bytes(1025), b'\xff' * 1025, b'\x55' * 1025,
                       bytes(511) + b'\x80\x01' + bytes(512)):
            volume = Geometry(37, 512, len(bitmap) * 8 - 3)
            for start, end in ((-100, 0), (volume.end, volume.end + 100),
                               (37 + 4095 * 512 + 1, 37 + 4100 * 512 - 1),
                               (37, volume.end)):
                self.assert_window(bitmap, volume, start, end)
        self.assertEqual(list(free_runs_in_range(b'', Geometry(37, 512, 0), 0, 100)), [])

    def test_truncated_bitmap_is_rejected_even_for_an_early_window(self):
        with self.assertRaisesRegex(RecoveryError, 'Truncated allocation bitmap'):
            list(free_runs_in_range(b'\0', Geometry(0, 512, 9), 0, 1))

    def test_invalid_range_is_rejected(self):
        for start, end in ((2, 1), (False, 1), (0, True), (0.0, 1), (0, None)):
            with self.subTest(start=start, end=end), self.assertRaises(RecoveryError):
                list(free_runs_in_range(b'\0', Geometry(0, 512, 8), start, end))

    def test_cancellation_before_and_during_window_scan(self):
        control = TaskControl()
        control.cancelled.set()
        with task_scope(control), self.assertRaises(OperationCancelled):
            list(free_runs_in_range(b'\0', Geometry(0, 512, 8), 0, 1))
        calls = 0

        def cancel_later():
            nonlocal calls
            calls += 1
            if calls == 3:
                raise OperationCancelled()

        with patch('recovery_core.carving.checkpoint', side_effect=cancel_later), \
                self.assertRaises(OperationCancelled):
            list(free_runs_in_range(bytes(2048), Geometry(0, 512, 16384), 512, 512 * 16384))


if __name__ == "__main__":
    unittest.main()
