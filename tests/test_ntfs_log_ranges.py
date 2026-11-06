import copy
import random
import unittest
from unittest.mock import patch

from recovery_core import carving, ntfs_log
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope


def reference_ranges(mapping, size, initialized, volume, bitmap):
    """Independent per-cluster oracle in logical file order."""
    groups, group = [], []
    for vcn, lcn, count in mapping:
        for index in range(count):
            logical = (vcn + index) * volume.cluster_size
            length = min(volume.cluster_size, size - logical, initialized - logical)
            if length <= 0:
                break
            if bitmap[(lcn + index) // 8] & (1 << ((lcn + index) % 8)):
                if group:
                    groups.append(group)
                    group = []
            else:
                physical = volume.start + (lcn + index) * volume.cluster_size
                if group and group[-1]['image_offset'] + group[-1]['length'] == physical:
                    group[-1]['length'] += length
                else:
                    group.append(dict(file_offset=logical, image_offset=physical, length=length))
    if group:
        groups.append(group)
    return groups


class HistoricalRangeTests(unittest.TestCase):
    def test_random_mappings_match_per_cluster_oracle(self):
        rng = random.Random(84621)
        for case in range(300):
            count = rng.randrange(2, 4098)
            volume = carving.Geometry(rng.choice((0, 1536, 1048576)), rng.choice((512, 4096, 65536)), count)
            bitmap = rng.randbytes((count + 7) // 8)
            boundaries = sorted({1, count, *(rng.randrange(1, count) for _ in range(8))})
            spans = list(zip(boundaries, boundaries[1:]))
            rng.shuffle(spans)
            mapping, vcn = [], 0
            for first, end in spans:
                mapping.append((vcn, first, end - first))
                vcn += end - first
            size = rng.randrange(vcn * volume.cluster_size + 1)
            initialized = rng.randrange(size + 1)
            before = copy.deepcopy(mapping)
            with self.subTest(case=case):
                self.assertEqual(ntfs_log.available_ranges(mapping, size, initialized, volume, bitmap),
                                 reference_ranges(mapping, size, initialized, volume, bitmap))
                self.assertEqual(mapping, before)

    def test_byte_block_and_partial_cluster_boundaries(self):
        for count in (7, 8, 9, 4095, 4096, 4097):
            volume = carving.Geometry(1536, 4096, count + 1)
            mapping = [(0, 1, count)]
            for pattern in (0, 255, 85, 128):
                bitmap = bytes([pattern]) * ((volume.cluster_count + 7) // 8)
                for length in (0, 1, 4095, 4096, 4097, count * 4096 - 1, count * 4096):
                    for initialized in (length, length // 2):
                        with self.subTest(count=count, pattern=pattern, length=length, initialized=initialized):
                            self.assertEqual(ntfs_log.available_ranges(mapping, length, initialized, volume, bitmap),
                                             reference_ranges(mapping, length, initialized, volume, bitmap))

    def test_physical_adjacency_merges_but_allocated_logical_gaps_split(self):
        volume = carving.Geometry(1536, 4096, 16)
        mapping = [(0, 6, 2), (2, 8, 2), (4, 2, 3), (7, 12, 1)]
        for allocated in ((), (7,), (8,), (9, 2), (3,), (12,)):
            bitmap = bytearray(2)
            for cluster in allocated:
                bitmap[cluster // 8] |= 1 << (cluster % 8)
            with self.subTest(allocated=allocated):
                groups = ntfs_log.available_ranges(mapping, 8 * 4096, 8 * 4096 - 29, volume, bitmap)
                self.assertEqual(groups, reference_ranges(mapping, 8 * 4096, 8 * 4096 - 29, volume, bitmap))
                self.assertEqual(sum(item['length'] for group in groups for item in group),
                                 8 * 4096 - 29 - sum(4096 if cluster != 12 else 4096 - 29 for cluster in allocated))

    def test_empty_mapping_and_uninitialized_file_have_no_extents(self):
        volume = carving.Geometry(0, 4096, 16)
        self.assertEqual(ntfs_log.available_ranges([], 4096, 4096, volume, bytes(2)), [])
        self.assertEqual(ntfs_log.available_ranges([(0, 1, 4)], 16384, 0, volume, bytes(2)), [])

    def test_truncated_bitmap_fails_closed(self):
        volume = carving.Geometry(0, 4096, 16)
        with self.assertRaises(RecoveryError):
            ntfs_log.available_ranges([(0, 1, 1)], 4096, 4096, volume, b'\0')

    def test_cancellation_interrupts_long_homogeneous_and_mixed_maps(self):
        volume = carving.Geometry(0, 4096, 65536)
        for pattern in (0, 255, 85):
            control = TaskControl()
            calls = 0

            def cancel_later():
                nonlocal calls
                calls += 1
                if calls == 3:
                    control.cancelled.set()
                from recovery_core.control import checkpoint
                checkpoint()

            with self.subTest(pattern=pattern), task_scope(control):
                with patch.object(carving, 'checkpoint', side_effect=cancel_later), self.assertRaises(OperationCancelled):
                    ntfs_log.available_ranges([(0, 1, 65535)], 65535 * 4096, 65535 * 4096,
                                              volume, bytes([pattern]) * 8192)


if __name__ == '__main__':
    unittest.main()
