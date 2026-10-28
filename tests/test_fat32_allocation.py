"""FAT32 content-scan allocation boundaries on independent synthetic bytes."""
from dataclasses import replace
import hashlib
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch

from fat32_fixture import create_fixture
from test_fat32_core import boot
from recovery_core import filesystems
from recovery_core.carving import Geometry, _unallocated, allocation_bitmap, free_runs, geometry
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.filesystems import fat32_bitmap, fat32_geometry


class ReadProbe:
    def __init__(self, stream, reads, after_read=None):
        self.stream, self.reads, self.after_read = stream, reads, after_read

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stream.close()

    def seek(self, position):
        return self.stream.seek(position)

    def read(self, size):
        self.reads.append((self.stream.tell(), size))
        data = self.stream.read(size)
        if self.after_read:
            self.after_read()
        return data


class Fat32AllocationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        create_fixture(self.root / "fixture")
        self.image = self.root / "fixture" / "fat32.img"
        self.volume = fat32_geometry(self.image, 0, 512)

    def set_entries(self, entries, *, tables=(0, 1), image=None, volume=None):
        image, volume = image or self.image, volume or self.volume
        with image.open("r+b") as stream:
            for table in tables:
                start = volume.origin + (volume.fat + table * volume.fat_sectors) * volume.sector_size
                for cluster, value in entries.items():
                    stream.seek(start + cluster * 4)
                    stream.write(struct.pack("<I", value))

    @staticmethod
    def allocated(bitmap, cluster):
        index = cluster - 2
        return bool(bitmap[index // 8] & (1 << (index % 8)))

    def change_flags(self, flags):
        with self.image.open("r+b") as stream:
            stream.seek(40)
            stream.write(struct.pack("<H", flags))
        return fat32_geometry(self.image, 0, 512)

    def test_low_28_bits_all_nonzero_values_and_root_are_reserved(self):
        values = (0, 0xf0000000, 1, 2, 0x0ffffff0, 0x0ffffff7, 0xffffffff, 65538)
        self.set_entries({2: 0, **dict(enumerate(values, 80))})
        bitmap = fat32_bitmap(self.image, self.volume)
        self.assertEqual(len(bitmap), 8192)
        for cluster, expected in enumerate((False, False, True, True, True, True, True, True), 80):
            self.assertEqual(self.allocated(bitmap, cluster), expected, cluster)
        self.assertTrue(self.allocated(bitmap, 2), "The BPB root is protected even with a cleared FAT entry")
        # FAT 0/1 are reserved entries, not bits 0/1 in the resulting bitmap.
        self.assertFalse(self.allocated(bitmap, 4))
        self.assertTrue(self.allocated(bitmap, 3))
        self.assertTrue(self.allocated(bitmap, 5))

    def test_mirrored_copies_are_unioned_even_if_low_active_index_is_set(self):
        self.set_entries({120: 0, 121: 0x0fffffff, 122: 0}, tables=(0,))
        self.set_entries({120: 0x0ffffff7, 121: 0, 122: 0xf0000000}, tables=(1,))
        for flags in (0, 1):
            volume = self.change_flags(flags)
            self.assertTrue(volume.mirrored)
            bitmap = fat32_bitmap(self.image, volume)
            self.assertTrue(self.allocated(bitmap, 120))
            self.assertTrue(self.allocated(bitmap, 121))
            self.assertFalse(self.allocated(bitmap, 122))

    def test_nonmirrored_selected_fat_ignores_inactive_copy(self):
        self.set_entries({120: 0, 121: 0x0fffffff}, tables=(0,))
        self.set_entries({120: 0x0fffffff, 121: 0}, tables=(1,))
        for active in (0, 1):
            with self.subTest(active=active):
                volume = self.change_flags(0x80 | active)
                self.assertFalse(volume.mirrored)
                self.assertEqual(volume.active_fat, active)
                bitmap = fat32_bitmap(self.image, volume)
                self.assertEqual(self.allocated(bitmap, 120), active == 1)
                self.assertEqual(self.allocated(bitmap, 121), active == 0)

    def test_root_cluster_comes_from_bpb_not_a_fixed_first_cluster(self):
        with self.image.open("r+b") as stream:
            stream.seek(44)
            stream.write(struct.pack("<I", 100))
        self.set_entries({2: 0, 100: 0})
        volume = fat32_geometry(self.image, 0, 512)
        bitmap = fat32_bitmap(self.image, volume)
        self.assertFalse(self.allocated(bitmap, 2))
        self.assertTrue(self.allocated(bitmap, 100))

    def test_sector_offset_partial_tail_and_last_cluster_boundaries(self):
        for sector in (512, 4096):
            for copies in (1, 2):
                with self.subTest(sector=sector, copies=copies):
                    data, offset, count = boot(sector=sector, per_cluster=2, copies=copies), 7, 65525
                    sectors = struct.unpack_from("<I", data, 32)[0] + 1
                    struct.pack_into("<I", data, 32, sectors)
                    image = self.root / f"offset-{sector}-{copies}.img"
                    with image.open("xb") as stream:
                        # One incomplete trailing cluster, then bytes outside the volume.
                        stream.truncate((offset + sectors) * sector + 37)
                        stream.seek(offset * sector)
                        stream.write(data)
                    volume = fat32_geometry(image, offset, sector)
                    expected = Geometry((offset + 32 + copies * volume.fat_sectors) * sector,
                                        2 * sector, count)
                    self.assertEqual(geometry(image, offset, sector), expected)
                    backend = Mock()
                    bitmap = allocation_bitmap(image, offset, sector, expected, backend)
                    backend.extract_bitmap.assert_not_called()
                    self.assertEqual(bitmap[-1], 0xe0, "Nonexistent padding clusters stay reserved")
                    self.assertEqual(list(free_runs(bitmap, expected)), [(expected.start + 2 * sector, expected.end)])
                    self.assertEqual(expected.end, (offset + sectors - 1) * sector)
                    self.assertFalse(_unallocated(bitmap, expected, expected.end, expected.end + 1))
                    self.set_entries({count + 1: 0x0fffffff}, tables=tuple(range(copies)), image=image, volume=volume)
                    bitmap = fat32_bitmap(image, volume)
                    self.assertTrue(self.allocated(bitmap, count + 1))
                    self.assertEqual(list(free_runs(bitmap, expected))[-1][1], expected.end - 2 * sector)

    def test_reads_are_bounded_cover_only_valid_entries_and_preserve_image(self):
        with self.image.open("rb") as stream:
            before = hashlib.file_digest(stream, "sha256").hexdigest()
        reads, streams = [], []
        original_open = Path.open

        def observe(path, mode="r", *args, **kwargs):
            self.assertEqual(mode, "rb")
            self.assertEqual(kwargs.get("buffering"), 0)
            stream = original_open(path, mode, *args, **kwargs)
            streams.append(stream)
            return ReadProbe(stream, reads)

        with patch.object(Path, "open", new=observe):
            fat32_bitmap(self.image, self.volume)
        self.assertTrue(all(stream.closed for stream in streams))
        self.assertEqual(sum(size for _, size in reads), 2 * self.volume.cluster_count * 4)
        self.assertLessEqual(max(size for _, size in reads), 64 * 1024)
        for table in (0, 1):
            first = (self.volume.fat + table * self.volume.fat_sectors) * 512 + 8
            table_reads = [(at, size) for at, size in reads if first <= at < first + self.volume.cluster_count * 4]
            self.assertEqual(table_reads[0][0], first)
            self.assertEqual(table_reads[-1][0] + table_reads[-1][1], first + self.volume.cluster_count * 4)
        with self.image.open("rb") as stream:
            self.assertEqual(hashlib.file_digest(stream, "sha256").hexdigest(), before)

    def test_truncated_first_or_second_fat_fails_instead_of_marking_free(self):
        for table in (1, 0):
            with self.subTest(table=table):
                last = (self.volume.fat + table * self.volume.fat_sectors) * 512 + (self.volume.cluster_count + 2) * 4
                with self.image.open("r+b") as stream:
                    stream.truncate(last - 1)
                with self.assertRaisesRegex(RecoveryError, "Truncated FAT32"):
                    fat32_bitmap(self.image, self.volume)

    def test_geometry_mismatch_or_truncated_data_region_never_requests_backend_bitmap(self):
        volume = geometry(self.image, 0, 512)
        backend = Mock()
        for wrong in (replace(volume, start=volume.start - 512), replace(volume, cluster_size=1024),
                      replace(volume, cluster_count=volume.cluster_count + 1)):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(RecoveryError, "geometry changed"):
                allocation_bitmap(self.image, 0, 512, wrong, backend)
        with self.image.open("r+b") as stream:
            stream.truncate(self.image.stat().st_size - 1)
        with self.assertRaisesRegex(RecoveryError, "outside"):
            allocation_bitmap(self.image, 0, 512, volume, backend)
        backend.extract_bitmap.assert_not_called()

    def test_bitmap_and_read_budgets_fail_before_open_or_allocation(self):
        too_large = replace(self.volume, cluster_count=64 * 1024 * 1024 * 8 + 1)
        with patch.object(Path, "open") as opened, self.assertRaisesRegex(RecoveryError, "64 MiB"):
            fat32_bitmap(self.image, too_large)
        opened.assert_not_called()
        required_read = self.volume.cluster_count * 4 * 2
        with patch.object(filesystems, "MAX_FAT32_READ_BYTES", required_read - 1), \
                patch.object(Path, "open") as opened, self.assertRaisesRegex(RecoveryError, "budget"):
            fat32_bitmap(self.image, self.volume)
        opened.assert_not_called()
        with patch.object(filesystems, "MAX_FAT32_BITMAP_BYTES", 8192), \
                patch.object(filesystems, "MAX_FAT32_READ_BYTES", required_read):
            self.assertEqual(len(fat32_bitmap(self.image, self.volume)), 8192)
        volume = self.change_flags(0x80)
        with patch.object(filesystems, "MAX_FAT32_READ_BYTES", required_read // 2):
            self.assertEqual(len(fat32_bitmap(self.image, volume)), 8192)

    def test_cancellation_before_read_and_between_blocks_closes_source(self):
        control = TaskControl()
        control.cancelled.set()
        with task_scope(control), patch.object(Path, "open") as opened, self.assertRaises(OperationCancelled):
            fat32_bitmap(self.image, self.volume)
        opened.assert_not_called()
        control.cancelled.clear()
        reads, streams = [], []
        original_open = Path.open

        def cancel_after_read(path, mode="r", *args, **kwargs):
            stream = original_open(path, mode, *args, **kwargs)
            streams.append(stream)
            return ReadProbe(stream, reads, control.cancelled.set)

        with task_scope(control), patch.object(Path, "open", new=cancel_after_read), self.assertRaises(OperationCancelled):
            fat32_bitmap(self.image, self.volume)
        self.assertEqual(len(reads), 1)
        self.assertTrue(all(stream.closed for stream in streams))
        control.cancelled.clear()
        with task_scope(control):
            self.assertEqual(len(fat32_bitmap(self.image, self.volume)), 8192)

    def test_large_cluster_claim_requires_corresponding_data_region(self):
        self.change_flags(0x81)
        self.assertEqual(geometry(self.image, 0, 512).cluster_size, 512)
        with self.image.open("r+b") as stream:
            stream.seek(13)
            stream.write(bytes([128]))
        # The invalid primary now has a valid original backup. Its geometry,
        # not the damaged large-cluster claim, must govern reads.
        self.assertEqual(geometry(self.image, 0, 512).cluster_size, 512)
        with self.image.open("r+b") as stream:
            stream.seek(6 * 512 + 13)
            stream.write(bytes([128]))
        with self.assertRaises(RecoveryError):
            geometry(self.image, 0, 512)


if __name__ == "__main__":
    unittest.main()
