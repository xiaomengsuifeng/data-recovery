from pathlib import Path
import hashlib
import struct
import tempfile
import unittest
from unittest.mock import patch

from fat32_fixture import create_fixture
from recovery_core.common import RecoveryError
from recovery_core.filesystems import fat32_geometry, identify, read_boot_sector
from recovery_core.partitions import inspect_image
from recovery_core.service import validate_geometry
from recovery_core.tsk import Tsk
from test_fat32_core import boot


class Fat32BackupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def fixture(self, *, sector=512, offset=0, backup=6):
        image = self.root / str(len(list(self.root.iterdir())))
        image = image.with_suffix('.img')
        data = boot(sector=sector)
        struct.pack_into('<H', data, 50, backup)
        sectors = int.from_bytes(data[32:36], 'little')
        with image.open('xb') as stream:
            stream.truncate((offset + sectors) * sector)
            if offset:
                mbr = bytearray(512)
                struct.pack_into('<B3sB3sII', mbr, 446, 0, bytes(3), 0x0c, bytes(3), offset, sectors)
                mbr[510:512] = b'\x55\xaa'
                stream.write(mbr)
            for at in (0, backup):
                stream.seek((offset + at) * sector)
                stream.write(data)
        return image

    def damage(self, image, *, sector=512, offset=0):
        with image.open('r+b') as stream:
            stream.seek(offset * sector + 510)
            stream.write(b'\0\0')

    def test_backup_selection_and_partition_detection(self):
        for sector in (512, 1024, 2048, 4096):
            for offset in (0, 128):
                for backup in (6, 9):
                    with self.subTest(sector=sector, offset=offset, backup=backup):
                        image = self.fixture(sector=sector, offset=offset, backup=backup)
                        self.damage(image, sector=sector, offset=offset)
                        before = hashlib.sha256(image.read_bytes()).hexdigest()
                        self.assertEqual(identify(image, offset, sector), 'fat32')
                        self.assertEqual(fat32_geometry(image, offset, sector).boot_sector, backup)
                        validate_geometry(image, offset, sector)
                        selected, = inspect_image(image)
                        self.assertEqual((selected['offset'], selected['sector_size']), (offset, sector))
                        self.assertEqual(hashlib.sha256(image.read_bytes()).hexdigest(), before)

    def test_valid_primary_always_wins_and_invalid_length_does_not_fallback(self):
        image = self.fixture()
        self.assertEqual(fat32_geometry(image, 0, 512).boot_sector, 0)
        with image.open('r+b') as stream:
            stream.seek(32)
            stream.write(struct.pack('<I', image.stat().st_size // 512 + 1))
        with self.assertRaises(RecoveryError):
            fat32_geometry(image, 0, 512)

    def test_two_self_consistent_backups_are_ambiguous(self):
        image = self.fixture(backup=9)
        with image.open('r+b') as stream:
            stream.seek(6 * 512)
            stream.write(boot())
        self.damage(image)
        with self.assertRaisesRegex(RecoveryError, 'ambiguous'):
            fat32_geometry(image, 0, 512)

    def test_backup_own_location_signature_and_container_are_validated(self):
        for change in ('pointer', 'signature', 'short', 'reserved'):
            image = self.fixture()
            self.damage(image)
            with image.open('r+b') as stream:
                at, value = {'pointer': (50, b'\x09\0'), 'signature': (510, b'\0\0'),
                             'reserved': (14, b'\x06\0'), 'short': (510, b'\0\0')}[change]
                stream.seek(6 * 512 + at)
                stream.write(value)
                if change == 'short':
                    stream.truncate(6 * 512 + 300)
            with self.subTest(change=change), self.assertRaises(RecoveryError):
                fat32_geometry(image, 0, 512)

    def test_other_filesystems_and_io_errors_are_not_reinterpreted(self):
        for signature in (b'NTFS    ', b'EXFAT   '):
            image = self.fixture()
            self.damage(image)
            with image.open('r+b') as stream:
                stream.seek(3)
                stream.write(signature)
            with self.assertRaises(RecoveryError):
                fat32_geometry(image, 0, 512)
        image = self.fixture()
        with patch.object(Path, 'open', side_effect=OSError('unreadable')), self.assertRaises(OSError):
            read_boot_sector(image, 0, 512)

    def test_old_engine_refuses_backup_before_output(self):
        image = self.fixture()
        self.damage(image)
        engine = object.__new__(Tsk)
        engine.versions, engine.executables = {}, {}
        with self.assertRaisesRegex(RecoveryError, '新版'):
            engine.validate_source(image, 0, 512)
