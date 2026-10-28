"""Active-table and large-cluster allocation checks on independent FAT bytes."""
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from test_fat32_allocation import ReadProbe
from test_fat32_core import boot
from recovery_core.carving import Geometry, _unallocated, free_runs
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.filesystems import _fat32_boot, fat32_bitmap, fat32_boot_geometry, fat32_geometry


class Fat32ExtendedGeometryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def metadata_image(self, sector, per_cluster, *, active=1, offset=128, copies=2):
        # Store just the independent BPB and FAT bytes. Declared device length
        # is supplied explicitly to geometry checks; no huge disk image or
        # physical device is created by these metadata-only unit tests.
        data = boot(sector=sector, per_cluster=per_cluster, copies=copies)
        struct.pack_into('<H', data, 40, 0x80 | active)
        logical_size = (offset + struct.unpack_from('<I', data, 32)[0]) * sector
        image = self.root / f'{sector}-{per_cluster}-{active}-{copies}.img'
        volume = _fat32_boot(data, offset * sector)
        with image.open('xb') as stream:
            stream.truncate(volume.start)
            stream.seek(offset * sector)
            stream.write(data)
            for table in range(copies):
                start = volume.origin + (volume.fat + table * volume.fat_sectors) * sector
                for cluster, value in ((2, 0), (9, 0x0fffffff if table == active else 0),
                                       (10, 0 if table == active else 0x0fffffff)):
                    stream.seek(start + cluster * 4)
                    stream.write(struct.pack('<I', value))
        return image, volume, logical_size

    def test_large_clusters_cover_every_legal_bpb_combination_above_32_kib(self):
        for sector in (512, 1024, 2048, 4096):
            for per_cluster in (16, 32, 64, 128):
                if sector * per_cluster <= 32768:
                    continue
                with self.subTest(sector=sector, per_cluster=per_cluster):
                    image, expected, length = self.metadata_image(sector, per_cluster)
                    actual = fat32_geometry(image, 128, sector, length=length)
                    self.assertEqual(actual, expected)
                    self.assertEqual(actual.cluster_size, sector * per_cluster)
                    self.assertEqual(actual.cluster_count, 65525)
                    self.assertEqual(actual.active_fat, 1)
                    self.assertEqual(actual.start + actual.cluster_size * actual.cluster_count, length)
                    self.assertEqual(actual.sectors * sector + actual.origin, length)

    def test_boot_only_precheck_never_stats_source_and_does_not_replace_length_check(self):
        image, expected, _ = self.metadata_image(4096, 128)
        with patch.object(Path, 'stat', side_effect=AssertionError('Device stat must not be queried')):
            self.assertEqual(fat32_boot_geometry(image, 128, 4096), expected)
        with self.assertRaisesRegex(RecoveryError, 'outside the source'):
            fat32_geometry(image, 128, 4096)
        for offset, sector in ((-1, 4096), (True, 4096), (128, True), (128, 123), (1024, 512)):
            with self.subTest(offset=offset, sector=sector), self.assertRaises(RecoveryError):
                fat32_boot_geometry(image, offset, sector)

    def test_boot_only_precheck_rejects_other_recognized_filesystems(self):
        image = self.root / 'other-filesystem.img'
        for label in (b'NTFS    ', b'EXFAT   '):
            data = boot()
            data[3:11], data[108] = label, 9
            image.write_bytes(data)
            with self.subTest(label=label), self.assertRaisesRegex(RecoveryError, 'FAT32 volume is required'):
                fat32_boot_geometry(image, 0, 512)

    def test_512_kib_clusters_keep_active_allocation_and_free_run_boundaries(self):
        image, volume, _ = self.metadata_image(4096, 128)
        bitmap = fat32_bitmap(image, volume)
        shape = Geometry(volume.start, volume.cluster_size, volume.cluster_count)
        # Root cluster 2 is reserved independently of its cleared entry. The
        # active FAT reserves 9 but leaves 10 free, opposite the inactive FAT.
        self.assertFalse(_unallocated(bitmap, shape, shape.start, shape.start + 1))
        cluster9 = shape.start + 7 * 524288
        cluster10 = cluster9 + 524288
        self.assertFalse(_unallocated(bitmap, shape, cluster9, cluster10))
        self.assertTrue(_unallocated(bitmap, shape, cluster10, cluster10 + 524288))
        self.assertEqual(list(free_runs(bitmap, shape)),
                         [(shape.start + 524288, cluster9), (cluster10, shape.end)])
        self.assertFalse(_unallocated(bitmap, shape, shape.end - 1, shape.end + 1))

    def test_active_table_read_budget_and_offsets_do_not_scale_with_cluster_bytes(self):
        image, volume, _ = self.metadata_image(4096, 128)
        original_open, reads = Path.open, []

        def observe(path, mode='r', *args, **kwargs):
            self.assertEqual(mode, 'rb')
            return ReadProbe(original_open(path, mode, *args, **kwargs), reads)

        with patch.object(Path, 'open', new=observe):
            fat32_bitmap(image, volume)
        first = volume.origin + (volume.fat + volume.fat_sectors) * 4096 + 8
        self.assertEqual(reads[0][0], first)
        self.assertEqual(reads[-1][0] + reads[-1][1], first + 65525 * 4)
        self.assertEqual(sum(size for _, size in reads), 65525 * 4)
        self.assertLessEqual(max(size for _, size in reads), 65536)

    def test_large_declared_volume_cannot_pass_with_short_source_or_length(self):
        image, _, length = self.metadata_image(512, 128, offset=7)
        for supplied_length in (None, length - 1, 0, True):
            with self.subTest(length=supplied_length), self.assertRaises(RecoveryError):
                fat32_geometry(image, 7, 512, length=supplied_length)
        self.assertEqual(fat32_geometry(image, 7, 512, length=length).cluster_size, 65536)

    def test_truncated_selected_fat_is_not_replaced_by_complete_inactive_copy(self):
        image, volume, _ = self.metadata_image(1024, 64)
        end = volume.origin + (volume.fat + volume.fat_sectors) * 1024 + (65525 + 2) * 4
        with image.open('r+b') as stream:
            stream.truncate(end - 1)
        with self.assertRaisesRegex(RecoveryError, 'Truncated FAT32'):
            fat32_bitmap(image, volume)

    def test_cancellation_in_nonfirst_table_closes_read_handle(self):
        image, volume, _ = self.metadata_image(2048, 128)
        original_open, reads, streams = Path.open, [], []
        control = TaskControl()

        def observe(path, mode='r', *args, **kwargs):
            stream = original_open(path, mode, *args, **kwargs)
            streams.append(stream)
            return ReadProbe(stream, reads, control.cancelled.set)

        with task_scope(control), patch.object(Path, 'open', new=observe), self.assertRaises(OperationCancelled):
            fat32_bitmap(image, volume)
        self.assertEqual(len(reads), 1)
        self.assertTrue(all(stream.closed for stream in streams))

    def test_single_table_layout_selects_zero_and_mirroring_ignores_low_index(self):
        image, volume, length = self.metadata_image(512, 128, active=0, copies=1)
        self.assertEqual(fat32_geometry(image, 128, 512, length=length).active_fat, 0)
        self.assertEqual(len(fat32_bitmap(image, volume)), 8191)
        data = boot(sector=4096, per_cluster=128, copies=1)
        struct.pack_into('<H', data, 40, 0x0f)
        self.assertEqual(_fat32_boot(data).active_fat, 0)
        self.assertTrue(_fat32_boot(data).mirrored)
        for flags in (0x81, 0x82, 0x8f):
            struct.pack_into('<H', data, 40, flags)
            with self.subTest(flags=flags), self.assertRaisesRegex(RecoveryError, '活动 FAT'):
                _fat32_boot(data)


if __name__ == '__main__':
    unittest.main()
