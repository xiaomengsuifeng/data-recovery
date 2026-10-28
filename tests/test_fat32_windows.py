"""Synthetic FAT32 volume integration; no Windows device is queried or read."""
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from recovery_core import windows
from recovery_core.common import RecoveryError


def volume():
    return dict(mount='Z:\\', label='FAT32 样本', filesystem='FAT32', guid='synthetic-volume',
                size=64 * 1024 * 1024, disk_numbers=[72], disk_ids=['synthetic-disk'],
                sector_size=512, system=False)


class Fat32WindowsTests(unittest.TestCase):
    def test_discovery_and_identity_include_fat32_without_device_queries(self):
        row = volume()
        with patch.object(windows, 'os', SimpleNamespace(name='nt')), \
                patch.object(windows, '_query_storage', return_value=[row]) as query:
            self.assertEqual(windows.list_volumes(), [row])
            identity = windows.volume_identity('z:')
        self.assertEqual(identity, dict(row, kind='windows_volume', path='\\\\.\\Z:'))
        self.assertEqual(query.call_count, 2)
        self.assertIn("@('NTFS', 'exFAT', 'FAT32', 'FAT', 'FAT12', 'FAT16')", query.call_args.args[0])

    def test_fat32_boot_uses_partition_size_as_geometry_bound(self):
        identity = dict(volume(), path='\\\\.\\Z:')
        boot = bytes(4096)
        with patch.object(windows, 'os', SimpleNamespace(name='nt')), \
                patch('builtins.open', return_value=io.BytesIO(boot)) as opened, \
                patch.object(windows, 'boot_format', return_value=('fat32', 512)), \
                patch.object(windows, 'fat32_geometry') as geometry, \
                patch.object(windows, 'exfat_geometry') as exfat:
            self.assertEqual(windows.read_volume_boot(identity), boot)
        opened.assert_called_once_with(identity['path'], 'rb', buffering=0)
        geometry.assert_called_once_with(Path(identity['path']), 0, 512, length=identity['size'])
        exfat.assert_not_called()

    def test_fat32_geometry_failure_does_not_publish_a_boot_sector(self):
        identity = dict(volume(), path='\\\\.\\Z:')
        error = RecoveryError('FAT32 geometry exceeds source boundary')
        with patch.object(windows, 'os', SimpleNamespace(name='nt')), \
                patch('builtins.open', return_value=io.BytesIO(bytes(4096))), \
                patch.object(windows, 'boot_format', return_value=('fat32', 512)), \
                patch.object(windows, 'fat32_geometry', side_effect=error), \
                self.assertRaises(RecoveryError) as caught:
            windows.read_volume_boot(identity)
        self.assertIs(caught.exception, error)

    def test_destination_guard_queries_all_filesystems_and_rejects_same_disk(self):
        destination = Mock()
        destination.absolute.return_value = destination
        destination.exists.return_value = True
        destination.resolve.return_value = SimpleNamespace(drive='D:')
        source = dict(volume(), kind='windows_volume')
        # ReFS is not a recovery source, but must still participate in placement checks.
        target = dict(volume(), mount='D:\\', filesystem='ReFS', disk_numbers=[73])
        with patch.object(windows, '_query_volumes', return_value=[target]) as query:
            windows.ensure_other_disk(source, destination)
        script = query.call_args.args[0]
        self.assertIn('Where-Object { $_.DriveLetter }', script)
        self.assertNotIn('FileSystem -in', script)
        for rows in ([dict(target, disk_numbers=[72])], [], [target, target]):
            with self.subTest(rows=rows), patch.object(windows, '_query_volumes', return_value=rows), \
                    self.assertRaises(RecoveryError):
                windows.ensure_other_disk(source, destination)


if __name__ == '__main__':
    unittest.main()
