import io
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from legacy_fat_fixture import create_fixture, set_entry
from recovery_core import carving
from recovery_core.common import RecoveryError
from recovery_core.control import TaskControl, OperationCancelled, task_scope
from recovery_core.filesystems import boot_format, identify
from recovery_core.legacy_fat import legacy_fat_boot, legacy_fat_geometry, legacy_fat_bitmap
from recovery_core.partitions import inspect_image
from recovery_core.service import _validate_candidates, validate_geometry
from recovery_core.tsk import parse_body
from test_fat32_core import record


class LegacyFatTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def fixture(self, bits=12, **kwargs):
        folder = self.root / str(len(list(self.root.iterdir())))
        manifest = create_fixture(folder, bits=bits, **kwargs)
        image = folder / manifest["image"]
        return image, manifest, legacy_fat_geometry(image, manifest["offset"], manifest["sector_size"])

    def test_formats_partition_offsets_and_sector_sizes(self):
        for bits in (12, 16):
            for offset in (0, 128):
                for sector in (512, 1024, 2048, 4096):
                    with self.subTest(bits=bits, offset=offset, sector=sector):
                        image, data, volume = self.fixture(bits, offset=offset, sector=sector)
                        self.assertEqual(identify(image, offset, sector), f"fat{bits}")
                        validate_geometry(image, offset, sector)
                        choices = inspect_image(image)
                        self.assertEqual(len(choices), 1)
                        self.assertEqual((choices[0]["offset"], choices[0]["sector_size"], choices[0]["filesystem"]),
                                         (offset, sector, f"fat{bits}"))
                        self.assertEqual(volume.start, (offset + data["heap"]) * sector)

    def test_label_is_not_type_evidence(self):
        image, _, volume = self.fixture()
        with image.open("r+b") as f:
            f.seek(54)
            f.write(b"FAT32   ")
        self.assertEqual(identify(image, 0, 512), "fat12")
        self.assertEqual(legacy_fat_geometry(image, 0, 512), volume)

    def test_packed_entries_across_sector_boundaries_and_copy_conflicts(self):
        for bits in (12, 16):
            image, _, volume = self.fixture(bits)
            table = bytearray(volume.fat_sectors * 512)
            clusters = (2, 3, 340, 341, 342, 511, 512, volume.cluster_count + 1)
            for cluster in clusters:
                set_entry(table, cluster, (1 << bits) - 9, bits)
            with image.open("r+b") as f:
                for number in range(2):
                    f.seek((1 + number * volume.fat_sectors) * 512)
                    f.write(table if number else bytes(len(table)))
            bitmap = legacy_fat_bitmap(image, volume)
            for cluster in range(2, volume.cluster_count + 2):
                actual = bool(bitmap[(cluster - 2) // 8] & (1 << ((cluster - 2) % 8)))
                self.assertEqual(actual, cluster in clusters)

    def test_cluster_count_selects_width(self):
        image, _, _ = self.fixture(16)
        data = bytearray(image.read_bytes()[:512])
        for clusters, kind in ((1, 'fat12'), (4084, 'fat12'), (4085, 'fat16'), (65524, 'fat16')):
            with self.subTest(clusters=clusters):
                struct.pack_into('<H', data, 22, 256)
                heap = 1 + 512 + 8
                struct.pack_into('<H', data, 19, 0)
                struct.pack_into('<I', data, 32, heap + clusters)
                self.assertEqual(boot_format(data)[0], kind)

    def test_invalid_bpb_and_source_bounds_rejected(self):
        image, _, volume = self.fixture(16)
        boot = image.read_bytes()[:512]
        for at, value in ((0, b'\x00'), (11, b'\x00\x00'), (13, b'\x03'), (14, b'\x00\x00'),
                          (16, b'\x03'), (17, b'\x01\x00'), (21, b'\x01'), (22, b'\x01\x00'),
                          (32, b'\x01\x00\x00\x00'), (510, b'\x00\x00')):
            data = bytearray(boot)
            data[at:at + len(value)] = value
            with self.subTest(at=at), self.assertRaises(RecoveryError):
                legacy_fat_boot(data)
        for length in (0, True, image.stat().st_size - 1):
            with self.subTest(length=length), self.assertRaises(RecoveryError):
                legacy_fat_geometry(image, 0, 512, length=length)
        with self.assertRaises(RecoveryError):
            legacy_fat_geometry(image, 0, 4096)
        with image.open('r+b') as f:
            f.truncate(512 + 4)
        with self.assertRaises(RecoveryError):
            legacy_fat_bitmap(image, volume)

    def test_cancel_and_budget_are_not_completed(self):
        image, _, volume = self.fixture()
        control = TaskControl()
        control.cancelled.set()
        with task_scope(control), self.assertRaises(OperationCancelled):
            legacy_fat_bitmap(image, volume)
        with patch('recovery_core.legacy_fat.MAX_READ_BYTES', 1), self.assertRaises(RecoveryError):
            legacy_fat_bitmap(image, volume)

    def test_metadata_names_and_sizes_keep_uncertainty(self):
        for filesystem in ('fat12', 'fat16'):
            for name in ('/中文长文件名.txt', '/_HORT.TXT', '/_OLDER/name.txt'):
                with self.subTest(filesystem=filesystem, name=name):
                    items, _ = parse_body(record(name=name), filesystem)
                    self.assertEqual(items[0]['recovery_method'], filesystem + '_metadata')
                    self.assertEqual(items[0]['original_path'], None if '/_' in name else name)
                    items[0]['id'] = 'a' * 24
                    _validate_candidates(items)
            with self.assertRaises(RecoveryError):
                parse_body(record(size=0x100000000), filesystem)
            self.assertFalse(parse_body(record(inode='24-128-1'), filesystem)[0])

    def test_content_bitmap_and_geometry_agree(self):
        for bits in (12, 16):
            image, _, volume = self.fixture(bits)
            value = carving.geometry(image, 0, 512)
            self.assertEqual(carving.allocation_bitmap(image, 0, 512, value, None), legacy_fat_bitmap(image, volume))
            with self.assertRaises(RecoveryError):
                carving.allocation_bitmap(image, 0, 512, carving.Geometry(value.start + 512, 512, value.cluster_count), None)
