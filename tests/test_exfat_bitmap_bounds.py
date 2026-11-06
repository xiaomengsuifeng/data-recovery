"""Allocation bitmap directory bounds using read-only synthetic metadata."""
from pathlib import Path
import struct
import unittest
from unittest.mock import patch

from recovery_core import filesystems
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope


def bitmap_entry(first=4, size=3, flags=0):
    entry = bytearray(32)
    entry[:2] = bytes((0x81, flags))
    struct.pack_into('<IQ', entry, 20, first, size)
    return bytes(entry)


class MetadataInput:
    def __init__(self, blocks):
        self.blocks = blocks
        self.reads = []
        self.at = 0
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def seek(self, at):
        self.at = at

    def read(self, size):
        self.reads.append((self.at, size))
        result = self.blocks[(self.at, size)]
        return result() if callable(result) else result


class ExfatBitmapBoundsTests(unittest.TestCase):
    def setUp(self):
        self.volume = filesystems.Exfat(0, 512, 56, 24, 1, 32, 512, 24, 2)
        self.bitmap = b'\x03\x10\x80'

    def read(self, roots, *, tails=None, volume=None):
        volume = volume or self.volume
        blocks = {(volume.cluster_offset(cluster), volume.cluster_size): block
                  for cluster, block in roots.items()}
        blocks[(volume.cluster_offset(4), volume.cluster_size)] = self.bitmap + bytes(volume.cluster_size - 3)
        blocks.update({(volume.fat * volume.sector_size + cluster * 4, 4): struct.pack('<I', following)
                       for cluster, following in (tails or {}).items()})
        stream = MetadataInput(blocks)
        return stream, patch.object(Path, 'open', return_value=stream)

    def test_single_bitmap_and_ignored_entries_preserve_exact_bitmap(self):
        for prefix in (b'', b'\x85' + bytes(31), b'\x01' + bytes(31)):
            with self.subTest(prefix=prefix):
                block = (prefix + bitmap_entry()).ljust(512, b'\0')
                stream, opened = self.read({2: block})
                with opened:
                    self.assertEqual(filesystems.exfat_bitmap(Path('synthetic.img'), self.volume), self.bitmap)
                self.assertTrue(stream.closed)
                self.assertEqual(stream.reads, [(self.volume.cluster_offset(2), 512),
                                                (self.volume.cluster_offset(4), 512)])

    def test_duplicate_in_same_cluster_stops_at_second_record(self):
        sliced = []
        class ObservedBlock(bytes):
            def __getitem__(self, key):
                if isinstance(key, slice):
                    sliced.append(key.start)
                return super().__getitem__(key)
        block = ObservedBlock(bitmap_entry() * 16)
        stream, opened = self.read({2: block}, tails={2: 0xffffffff})
        with opened, self.assertRaisesRegex(RecoveryError, 'one unambiguous'):
            filesystems.exfat_bitmap(Path('synthetic.img'), self.volume)
        self.assertEqual(sliced, [0, 32])
        self.assertEqual(stream.reads, [(self.volume.cluster_offset(2), 512)])
        self.assertTrue(stream.closed)

    def test_duplicate_in_next_cluster_stops_without_next_fat_read(self):
        filler = b'\x85' + bytes(31)
        first = bitmap_entry() + filler * 15
        second = (bitmap_entry() + filler * 15)
        stream, opened = self.read({2: first, 3: second}, tails={2: 3, 3: 0xffffffff})
        with opened, self.assertRaisesRegex(RecoveryError, 'one unambiguous'):
            filesystems.exfat_bitmap(Path('synthetic.img'), self.volume)
        self.assertEqual(stream.reads, [(self.volume.cluster_offset(2), 512),
                                       (self.volume.fat * 512 + 8, 4),
                                       (self.volume.cluster_offset(3), 512)])
        self.assertTrue(stream.closed)

    def test_zero_items_inactive_bitmap_and_wrong_size_are_rejected(self):
        for item, message in ((b'', 'one unambiguous'), (bitmap_entry(flags=1), 'one unambiguous'),
                              (bitmap_entry(size=4), 'bitmap length')):
            with self.subTest(item=item):
                stream, opened = self.read({2: item.ljust(512, b'\0')})
                with opened, self.assertRaisesRegex(RecoveryError, message):
                    filesystems.exfat_bitmap(Path('synthetic.img'), self.volume)
                self.assertEqual(len(stream.reads), 1)
                self.assertTrue(stream.closed)

    def test_terminator_ignores_later_duplicate_and_next_cluster(self):
        root = (bitmap_entry() + bytes(32) + bitmap_entry()).ljust(512, b'\0')
        stream, opened = self.read({2: root}, tails={2: 3})
        with opened:
            self.assertEqual(filesystems.exfat_bitmap(Path('synthetic.img'), self.volume), self.bitmap)
        self.assertEqual(stream.reads, [(self.volume.cluster_offset(2), 512),
                                       (self.volume.cluster_offset(4), 512)])

    def test_single_bitmap_in_second_directory_cluster_is_valid(self):
        filler = (b'\x85' + bytes(31)) * 16
        stream, opened = self.read({2: filler, 3: bitmap_entry().ljust(512, b'\0')}, tails={2: 3})
        with opened:
            self.assertEqual(filesystems.exfat_bitmap(Path('synthetic.img'), self.volume), self.bitmap)
        self.assertEqual(len(stream.reads), 4)
        self.assertTrue(stream.closed)

    def test_pre_cancelled_does_not_open_metadata(self):
        control = TaskControl()
        control.cancelled.set()
        with task_scope(control), patch.object(Path, 'open') as opened, self.assertRaises(OperationCancelled):
            filesystems.exfat_bitmap(Path('synthetic.img'), self.volume)
        opened.assert_not_called()

    def test_large_directory_checks_cancel_before_processing_whole_cluster(self):
        control = TaskControl()
        sliced = []
        class ObservedBlock(bytes):
            def __getitem__(self, key):
                if isinstance(key, slice):
                    sliced.append(key.start)
                    control.cancelled.set()
                return super().__getitem__(key)
        size = 128 * 1024
        volume = filesystems.Exfat(0, 512, 32 + size * 24 // 512, 24, 1, 32, size, 24, 2)
        block = ObservedBlock((b'\x85' + bytes(31)) * (size // 32))
        stream, opened = self.read({2: block}, tails={2: 0xffffffff}, volume=volume)
        with opened, task_scope(control), self.assertRaises(OperationCancelled):
            filesystems.exfat_bitmap(Path('synthetic.img'), volume)
        self.assertLess(sliced[-1], 65536)
        self.assertEqual(stream.reads, [(volume.cluster_offset(2), size)])
        self.assertTrue(stream.closed)

    def test_cancel_during_bitmap_read_does_not_return_completed_bitmap(self):
        control = TaskControl()
        stream, opened = self.read({2: bitmap_entry().ljust(512, b'\0')})
        def cancel_read():
            control.cancelled.set()
            return self.bitmap + bytes(509)
        stream.blocks[(self.volume.cluster_offset(4), 512)] = cancel_read
        with opened, task_scope(control), self.assertRaises(OperationCancelled):
            filesystems.exfat_bitmap(Path('synthetic.img'), self.volume)
        self.assertEqual(len(stream.reads), 2)
        self.assertTrue(stream.closed)


if __name__ == '__main__':
    unittest.main()
