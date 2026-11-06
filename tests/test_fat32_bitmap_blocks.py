"""Compare block-wise FAT32 allocation with independent per-cluster values."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import random
import struct
import unittest
from unittest.mock import patch

from recovery_core import filesystems
from test_fat32_allocation import ReadProbe


class Fat32BitmapBlockTests(unittest.TestCase):
    @staticmethod
    def image_bytes(volume, tables):
        end = volume.origin + (volume.fat + volume.fat_count * volume.fat_sectors) * volume.sector_size
        data = bytearray(b'\xff' * end)
        for table, entries in enumerate(tables):
            start = volume.origin + (volume.fat + table * volume.fat_sectors) * volume.sector_size + 8
            for index, value in enumerate(entries):
                struct.pack_into('<I', data, start + 4 * index, value)
        return bytes(data)

    @staticmethod
    def expected(volume, tables):
        selected = tables if volume.mirrored else (tables[volume.active_fat],)
        reserved = [any(table[index] & 0x0fffffff for table in selected)
                    for index in range(volume.cluster_count)]
        reserved[volume.root - 2] = True
        reserved.extend([True] * (-len(reserved) % 8))
        return bytes(sum(reserved[start + bit] << bit for bit in range(8))
                     for start in range(0, len(reserved), 8))

    def test_zero_dense_sparse_and_mixed_blocks_match_cluster_oracle(self):
        rng = random.Random(20261106)
        for count in (65533, 65536, 65539):
            for sector in (512, 4096):
                fat_sectors = ((count + 2) * 4 + sector - 1) // sector
                heap = 32 + 2 * fat_sectors
                volume = filesystems.Fat32(7 * sector, sector, heap + count, 32, fat_sectors,
                                          2, heap, sector, count, count // 2 + 2)
                zeros = [0] * count
                sparse = zeros.copy()
                for index in (0, 1, 16383, 16384, 32767, 32768, count - 2, count - 1):
                    sparse[index] = rng.choice((1, 2, 0x0ffffff7, 0xffffffff))
                mixed = [rng.getrandbits(32) if index // 16384 % 2 else 0 for index in range(count)]
                patterns = {'zero': (zeros, zeros), 'dense_then_zero': ([0xffffffff] * count, zeros),
                            'high_bits_only': ([0xf0000000] * count, zeros),
                            'sparse': (sparse, list(reversed(sparse))),
                            'mixed_blocks': (mixed, list(reversed(mixed)))}
                for name, tables in patterns.items():
                    source = self.image_bytes(volume, tables)
                    for mirrored, active in ((True, 1), (False, 0), (False, 1)):
                        selected = replace(volume, mirrored=mirrored, active_fat=active)
                        stream, reads = BytesIO(source), []
                        with self.subTest(count=count, sector=sector, pattern=name,
                                          mirrored=mirrored, active=active), \
                                patch.object(Path, 'open', return_value=ReadProbe(stream, reads)) as opened:
                            actual = filesystems.fat32_bitmap(Path('synthetic-fat.img'), selected)
                            self.assertEqual(actual, self.expected(selected, tables))
                            opened.assert_called_once_with('rb', buffering=0)
                            self.assertTrue(stream.closed)
                            wanted = []
                            for table in (range(2) if mirrored else (active,)):
                                start = selected.origin + (selected.fat + table * fat_sectors) * sector + 8
                                wanted.extend((start + offset, min(65536, count * 4 - offset))
                                              for offset in range(0, count * 4, 65536))
                            self.assertEqual(reads, wanted)


if __name__ == '__main__':
    unittest.main()
