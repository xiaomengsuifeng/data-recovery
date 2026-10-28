"""Read-only FAT12/FAT16 BPB and allocation interpretation.

Microsoft FAT Specification, sections 3 and 4: the cluster count selects the
FAT width; FAT12 entries share bytes and the root directory precedes the heap.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .common import RecoveryError
from .control import checkpoint

MAX_BITMAP_BYTES = 8191  # ceil(65524 / 8), the largest FAT16 data-cluster count
MAX_READ_BYTES = 256 * 1024
READ_BLOCK = 64 * 1024


@dataclass(frozen=True)
class LegacyFat:
    filesystem: str
    origin: int
    sector_size: int
    sectors: int
    fat: int
    fat_sectors: int
    fat_count: int
    heap: int
    cluster_size: int
    cluster_count: int
    root_entries: int
    root_sectors: int

    @property
    def start(self):
        return self.origin + self.heap * self.sector_size


def legacy_fat_boot(boot: bytes, origin: int = 0) -> LegacyFat:
    """Validate a BPB without trusting its optional filesystem display label."""
    if (type(origin) is not int or origin < 0 or len(boot) < 512
            or boot[510:512] != b"\x55\xaa"
            or not (boot[0] == 0xe9 or (boot[0] == 0xeb and boot[2] == 0x90))):
        raise RecoveryError("Invalid FAT12/FAT16 boot sector.")
    u16 = lambda at: int.from_bytes(boot[at:at + 2], "little")
    sector, per_cluster = u16(11), boot[13]
    fat, fat_count, root_entries = u16(14), boot[16], u16(17)
    small, large = u16(19), int.from_bytes(boot[32:36], "little")
    fat_sectors = u16(22)
    if (sector not in (512, 1024, 2048, 4096)
            or per_cluster not in (1, 2, 4, 8, 16, 32, 64, 128)
            or not fat or fat_count not in (1, 2) or not fat_sectors
            or not root_entries or root_entries * 32 % sector
            or (small and large) or not (small or large)
            or boot[21] not in (0xf0, 0xf8, 0xf9, 0xfa, 0xfb, 0xfc, 0xfd, 0xfe, 0xff)):
        raise RecoveryError("Invalid or unsupported FAT12/FAT16 BPB.")
    sectors = small or large
    root_sectors = root_entries * 32 // sector
    heap = fat + fat_count * fat_sectors + root_sectors
    count = (sectors - heap) // per_cluster
    if not 1 <= count < 65525:
        raise RecoveryError("Invalid FAT12/FAT16 data-cluster count.")
    bits = 12 if count < 4085 else 16
    if fat_sectors * sector < ((count + 2) * bits + 7) // 8:
        raise RecoveryError("FAT12/FAT16 table cannot address the cluster heap.")
    return LegacyFat("fat" + str(bits), origin, sector, sectors, fat, fat_sectors,
                     fat_count, heap, sector * per_cluster, count, root_entries, root_sectors)


def legacy_fat_geometry(image: Path, offset: int, sector_size: int, *, length=None) -> LegacyFat:
    if (type(offset) is not int or offset < 0 or type(sector_size) is not int
            or sector_size not in (512, 1024, 2048, 4096)):
        raise RecoveryError("Invalid filesystem geometry.")
    origin = offset * sector_size
    checkpoint()
    with image.open("rb", buffering=0) as stream:
        stream.seek(origin)
        boot = stream.read(sector_size)
    if len(boot) != sector_size:
        raise RecoveryError("Truncated FAT12/FAT16 boot sector.")
    volume = legacy_fat_boot(boot, origin)
    if volume.sector_size != sector_size:
        raise RecoveryError("Filesystem sector size differs from --sector-size.")
    if length is None:
        length = image.stat().st_size
    if type(length) is not int or length <= 0 or origin + volume.sectors * sector_size > length:
        raise RecoveryError("FAT12/FAT16 volume extends outside the source.")
    return volume


def legacy_fat_bitmap(image: Path, volume: LegacyFat) -> bytes:
    """Union all FAT copies; even reserved, bad and invalid nonzero values reserve a cluster.

    Entries 0/1 and the fixed root area are not data clusters. Only bytes needed
    for the data-cluster entries are read, not arbitrary BPB-declared FAT slack.
    """
    checkpoint()
    if (volume.filesystem not in ("fat12", "fat16") or volume.fat_count not in (1, 2)
            or not 1 <= volume.cluster_count < (4085 if volume.filesystem == "fat12" else 65525)):
        raise RecoveryError("Invalid FAT12/FAT16 allocation geometry.")
    bits = 12 if volume.filesystem == "fat12" else 16
    required = (volume.cluster_count + 7) // 8
    table_bytes = ((volume.cluster_count + 2) * bits + 7) // 8
    if required > MAX_BITMAP_BYTES or table_bytes * volume.fat_count > MAX_READ_BYTES:
        raise RecoveryError("FAT12/FAT16 allocation metadata exceeds the read budget; scan incomplete.")
    if table_bytes > volume.fat_sectors * volume.sector_size:
        raise RecoveryError("Truncated FAT12/FAT16 allocation geometry.")
    result = bytearray(required)
    with image.open("rb", buffering=0) as stream:
        for table in range(volume.fat_count):
            stream.seek(volume.origin + (volume.fat + table * volume.fat_sectors) * volume.sector_size)
            data = bytearray()
            while len(data) < table_bytes:
                checkpoint()
                size = min(READ_BLOCK, table_bytes - len(data))
                block = stream.read(size)
                if len(block) != size:
                    raise RecoveryError("Truncated FAT12/FAT16 allocation metadata; scan incomplete.")
                data.extend(block)
            for cluster in range(2, volume.cluster_count + 2):
                if cluster % 512 == 0:
                    checkpoint()
                at = cluster * bits // 8
                value = data[at] | data[at + 1] << 8
                if bits == 12:
                    value = value >> 4 if cluster & 1 else value & 0xfff
                if value:
                    index = cluster - 2
                    result[index // 8] |= 1 << (index % 8)
    if volume.cluster_count % 8:
        result[-1] |= (255 << (volume.cluster_count % 8)) & 255
    checkpoint()
    return bytes(result)
