"""FAT32 format boundaries, partition offsets and metadata trust rules."""
from pathlib import Path
import struct
import tempfile
import unittest
import zlib

from recovery_core.common import RecoveryError
from recovery_core.filesystems import boot_format, fat32_geometry, identify
from recovery_core.partitions import inspect_image
from recovery_core.service import _validate_candidates, validate_geometry
from recovery_core.tsk import parse_body


def boot(*, sector=512, per_cluster=1, clusters=65525, copies=2):
    data = bytearray(512)
    data[:11] = b"\xeb\x58\x90MSWIN4.1"
    fat_sectors = ((clusters + 2) * 4 + sector - 1) // sector
    struct.pack_into("<H", data, 11, sector)
    data[13] = per_cluster
    struct.pack_into("<H", data, 14, 32)
    data[16], data[21] = copies, 0xf8
    struct.pack_into("<I", data, 32, 32 + copies * fat_sectors + clusters * per_cluster)
    struct.pack_into("<I", data, 36, fat_sectors)
    struct.pack_into("<I", data, 44, 2)
    struct.pack_into("<HH", data, 48, 1, 6)
    data[82:90] = b"FAT32   "
    data[510:512] = b"\x55\xaa"
    return data


def record(name="/中文长文件名.txt", inode="24", size=29, mode="r/rrwxrwxrwx", suffix=" (deleted)"):
    return f"0|{name}{suffix}|{inode}|{mode}|0|0|{size}|1|2|0|4\n"


class Fat32GeometryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.image = self.root / "fat32.img"

    def tearDown(self):
        self.temp.cleanup()

    def image_with_boot(self, data, *, offset=0, tail=0):
        sector = int.from_bytes(data[11:13], "little")
        sectors = int.from_bytes(data[32:36], "little")
        with self.image.open("wb") as stream:
            stream.truncate((offset + sectors) * sector + tail)
            stream.seek(offset * sector)
            stream.write(data)
        return self.image

    def test_type_comes_from_bpb_not_display_label_or_oem(self):
        data = boot()
        data[3:11], data[82:90] = b"CUSTOM  ", b"NOTFAT32"
        self.assertEqual(boot_format(data), ("fat32", 512))
        with self.assertRaises(RecoveryError):
            boot_format(boot(clusters=65524))

    def test_sector_and_cluster_size_boundaries(self):
        for sector in (512, 1024, 2048, 4096):
            for per_cluster in (1, 32768 // sector, 128):
                with self.subTest(sector=sector, per_cluster=per_cluster):
                    self.assertEqual(boot_format(boot(sector=sector, per_cluster=per_cluster)), ("fat32", sector))
        for sector, per_cluster in ((256, 1), (8192, 1), (512, 0), (512, 3), (512, 255), (4096, 129)):
            with self.subTest(sector=sector, per_cluster=per_cluster), self.assertRaises(RecoveryError):
                boot_format(boot(sector=sector, per_cluster=per_cluster))

    def test_malformed_bpb_rejected(self):
        for position, replacement in ((0, b"\x00"), (2, b"\x00"), (14, b"\0\0"),
                (16, b"\0"), (16, b"\x03"), (17, b"\x01\0"), (19, b"\x01\0"),
                (21, b"\x01"), (22, b"\x01\0"), (32, b"\0" * 4), (36, b"\0" * 4),
                (42, b"\x01\0"), (44, b"\x01\0\0\0"), (44, b"\xff" * 4),
                (40, b"\x10\0"), (48, b"\x20\0"), (50, b"\x20\0"), (510, b"\0\0")):
            data = boot()
            data[position:position + len(replacement)] = replacement
            with self.subTest(position=position, replacement=replacement), self.assertRaises(RecoveryError):
                boot_format(data)
        with self.assertRaises(RecoveryError):
            boot_format(boot()[:511])

    def test_fat_capacity_and_data_cluster_boundaries(self):
        data = boot()
        fat_sectors = int.from_bytes(data[36:40], "little")
        struct.pack_into("<I", data, 36, fat_sectors - 1)
        with self.assertRaises(RecoveryError):
            boot_format(data)
        with self.assertRaises(RecoveryError):
            boot_format(boot(clusters=0x0fffffef))
        self.assertEqual(boot_format(boot(clusters=0x0fffffee)), ("fat32", 512))

    def test_active_fat_index_and_optional_boot_fields(self):
        for copies in (1, 2):
            for flags in (0, 0x0f, *(0x80 | index for index in range(copies))):
                data = boot(copies=copies)
                struct.pack_into("<H", data, 40, flags)
                struct.pack_into("<HH", data, 48, 0xffff, 0)
                self.assertEqual(boot_format(data), ("fat32", 512))
        for copies, flags in ((1, 0x81), (2, 0x82), (2, 0x8f)):
            data = boot(copies=copies)
            struct.pack_into("<H", data, 40, flags)
            with self.subTest(copies=copies, flags=flags), self.assertRaisesRegex(RecoveryError, "活动 FAT"):
                boot_format(data)

    def test_geometry_offset_source_bounds_and_sector_mismatch(self):
        data = boot()
        self.image_with_boot(data, offset=128)
        volume = fat32_geometry(self.image, 128, 512)
        self.assertEqual(volume.origin, 128 * 512)
        self.assertEqual(volume.start, (128 + volume.heap) * 512)
        self.assertEqual((volume.cluster_count, volume.root, volume.cluster_size), (65525, 2, 512))
        validate_geometry(self.image, 128, 512)
        for length in (self.image.stat().st_size - 1, 0, True):
            with self.subTest(length=length), self.assertRaises(RecoveryError):
                fat32_geometry(self.image, 128, 512, length=length)
        for offset, sector in ((-1, 512), (True, 512), (128, 4096), (128, 123)):
            with self.subTest(offset=offset, sector=sector), self.assertRaises(RecoveryError):
                identify(self.image, offset, sector)

    def test_raw_and_4k_volume_detection(self):
        for sector in (512, 4096):
            self.image_with_boot(boot(sector=sector))
            item, = inspect_image(self.image)
            self.assertEqual((item["filesystem"], item["sector_size"], item["offset"]), ("fat32", sector, 0))
            self.assertEqual(item["size"], self.image.stat().st_size)

    def test_gpt_partition_and_container_bounds(self):
        data, first = boot(), 40
        count = int.from_bytes(data[32:36], "little")
        self.image_with_boot(data, offset=first)
        array = bytearray(128)
        array[:16] = b"a" * 16
        struct.pack_into("<QQ", array, 32, first, first + count - 1)
        header = bytearray(512)
        header[:8] = b"EFI PART"
        struct.pack_into("<I", header, 12, 92)
        struct.pack_into("<QIII", header, 72, 2, 1, 128, zlib.crc32(array))
        struct.pack_into("<I", header, 16, zlib.crc32(header[:92]))
        mbr = bytearray(512)
        mbr[450], mbr[510:512] = 0xee, b"\x55\xaa"
        struct.pack_into("<II", mbr, 454, 1, first + count - 1)
        with self.image.open("r+b") as stream:
            stream.write(mbr + header + array)
        item, = inspect_image(self.image)
        self.assertEqual((item["filesystem"], item["offset"]), ("fat32", first))
        # Valid GPT CRCs must not hide a volume larger than its container entry.
        struct.pack_into("<Q", array, 40, first + count - 2)
        struct.pack_into("<I", header, 88, zlib.crc32(array))
        struct.pack_into("<I", header, 16, 0)
        struct.pack_into("<I", header, 16, zlib.crc32(header[:92]))
        with self.image.open("r+b") as stream:
            stream.seek(512)
            stream.write(header + array)
        with self.assertRaises(RecoveryError):
            inspect_image(self.image)

    def test_extended_logical_partition(self):
        data, first = boot(), 128
        count = int.from_bytes(data[32:36], "little")
        self.image_with_boot(data, offset=first)
        mbr = bytearray(512)
        mbr[450], mbr[510:512] = 0x0f, b"\x55\xaa"
        struct.pack_into("<II", mbr, 454, 64, count + 64)
        ebr = bytearray(512)
        ebr[450], ebr[510:512] = 0x0c, b"\x55\xaa"
        struct.pack_into("<II", ebr, 454, 64, count)
        with self.image.open("r+b") as stream:
            stream.write(mbr)
            stream.seek(64 * 512)
            stream.write(ebr)
        item, = inspect_image(self.image)
        self.assertEqual((item["filesystem"], item["offset"]), ("fat32", first))


class Fat32MetadataTests(unittest.TestCase):
    def test_long_name_is_retained_with_unverified_evidence(self):
        items, warnings = parse_body(record(), "fat32")
        item, = items
        self.assertEqual(item["original_path"], "/中文长文件名.txt")
        self.assertEqual(item["recovery_method"], "fat32_metadata")
        self.assertEqual(item["path_evidence"], "fat32_directory_entry_unverified")
        self.assertEqual(warnings, [])
        self.assertEqual(len(item["warnings"]), 2)

    def test_incomplete_short_or_parent_name_is_never_claimed_original(self):
        for name in ("/_HORT.TXT", "/_OLDER/file.txt", "\\_OLDER\\file.txt"):
            with self.subTest(name=name):
                items, _ = parse_body(record(name=name), "fat32")
                self.assertIsNone(items[0]["original_path"])
                self.assertEqual(items[0]["observed_path"], name)
                self.assertEqual(items[0]["path_evidence"], "fat32_name_incomplete")

    def test_reallocated_active_directory_stream_and_non_numeric_records_excluded(self):
        for kwargs in ({"suffix": " (deleted-realloc)"}, {"suffix": ""},
                {"mode": "d/drwxrwxrwx"}, {"inode": "24-128-1"}, {"inode": "--help"},
                {"name": "/a.txt:stream"}, {"name": "/a\x01.txt"}):
            with self.subTest(kwargs=kwargs):
                items, warnings = parse_body(record(**kwargs), "fat32")
                self.assertEqual(items, [])
                self.assertTrue(warnings)

    def test_size_limits_and_session_descriptors(self):
        for size in (0, 0xffffffff):
            items, _ = parse_body(record(size=size), "fat32")
            items[0]["id"] = "a" * 24
            _validate_candidates(items)
        with self.assertRaises(RecoveryError):
            parse_body(record(size=0x100000000), "fat32")
        for change in ({"size": 0x100000000}, {"size": True}, {"inode": "1-128-1"},
                {"inode": "1" * 21}, {"carving": {}}, {"ntfs_log": {}}):
            items, _ = parse_body(record(), "fat32")
            items[0].update(id="a" * 24, **change)
            with self.subTest(change=change), self.assertRaises(RecoveryError):
                _validate_candidates(items)

    def test_existing_ntfs_and_exfat_identifier_rules_unchanged(self):
        self.assertEqual(parse_body(record(), "ntfs")[0], [])
        self.assertEqual(parse_body(record(inode="24-128-1"), "exfat")[0], [])
        self.assertEqual(parse_body(record(inode="24-128-1"), "ntfs")[0][0]["path_evidence"], "filesystem_entry")
        with self.assertRaises(RecoveryError):
            parse_body(record(), "fat64")
