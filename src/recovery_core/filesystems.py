"""Read-only NTFS/exFAT/FAT32 identification and allocation metadata.

exFAT layout follows Microsoft's exFAT File System Specification, sections
3, 4 and 7.1. No source handle in this module has write access.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import struct

from .common import RecoveryError
from .control import checkpoint

MAX_FAT32_BITMAP_BYTES = 64 * 1024 * 1024
MAX_FAT32_READ_BYTES = MAX_FAT32_BITMAP_BYTES * 8 * 4 * 2
FAT32_READ_BLOCK = 64 * 1024


def boot_format(boot: bytes) -> tuple[str, int]:
    if len(boot) < 512 or boot[510:512] != b"\x55\xaa":
        raise RecoveryError("无效的 NTFS / exFAT / FAT32 文件系统引导扇区。")
    if boot[3:11] == b"NTFS    ":
        kind, sector = "ntfs", int.from_bytes(boot[11:13], "little")
    elif boot[3:11] == b"EXFAT   " and 9 <= boot[108] <= 12:
        kind, sector = "exfat", 1 << boot[108]
    else:
        # The FAT type is determined from the BPB and data-cluster count,
        # never from the optional 'FAT32   ' display label or OEM name.
        volume = _fat32_boot(boot)
        kind, sector = "fat32", volume.sector_size
    if sector not in (512, 1024, 2048, 4096):
        raise RecoveryError("不支持此文件系统的扇区尺寸。")
    return kind, sector


def identify(image: Path, offset: int, sector_size: int) -> str:
    if type(offset) is not int or offset < 0 or type(sector_size) is not int or sector_size not in (512, 1024, 2048, 4096):
        raise RecoveryError("Invalid filesystem geometry.")
    with image.open("rb", buffering=0) as stream:
        stream.seek(offset * sector_size)
        kind, actual_sector = boot_format(stream.read(sector_size))
    if actual_sector != sector_size:
        raise RecoveryError("Filesystem sector size differs from --sector-size.")
    return kind


@dataclass(frozen=True)
class Fat32:
    origin: int
    sector_size: int
    sectors: int
    fat: int
    fat_sectors: int
    fat_count: int
    heap: int
    cluster_size: int
    cluster_count: int
    root: int
    mirrored: bool = True

    @property
    def start(self):
        return self.origin + self.heap * self.sector_size


def _fat32_boot(boot: bytes, origin: int = 0) -> Fat32:
    """Check the FAT32 BPB before allowing the engine to interpret records."""
    if (len(boot) < 512 or boot[510:512] != b"\x55\xaa"
            or not (boot[0] == 0xe9 or (boot[0] == 0xeb and boot[2] == 0x90))):
        raise RecoveryError("未识别到 NTFS / exFAT / FAT32 引导信息；其他文件系统或损坏引导不受支持。")
    u16 = lambda at: int.from_bytes(boot[at:at + 2], "little")
    u32 = lambda at: int.from_bytes(boot[at:at + 4], "little")
    sector, per_cluster = u16(11), boot[13]
    fat, fat_count, fat_sectors, sectors = u16(14), boot[16], u32(36), u32(32)
    if (sector not in (512, 1024, 2048, 4096)
            or per_cluster not in (1, 2, 4, 8, 16, 32, 64, 128)
            or sector * per_cluster > 32768 or not fat or fat_count not in (1, 2)
            or u16(17) or u16(19) or u16(22) or not fat_sectors or u16(42)
            or boot[21] not in (0xf0, 0xf8, 0xf9, 0xfa, 0xfb, 0xfc, 0xfd, 0xfe, 0xff)):
        raise RecoveryError("Invalid or unsupported FAT32 BPB; FAT12/FAT16 are not supported.")
    heap = fat + fat_count * fat_sectors
    count = (sectors - heap) // per_cluster
    root, flags = u32(44), u16(40)
    if (not 65525 <= count <= 0x0fffffee or not 2 <= root < count + 2
            or fat_sectors * sector < (count + 2) * 4
            or flags & ~0x008f
            or any(value not in (0, 0xffff) and value >= fat for value in (u16(48), u16(50)))):
        raise RecoveryError("Invalid or unsupported FAT32 layout or data-cluster count.")
    # TSK 4.15 reads firstfatsect, without applying BPB_ExtFlags' active index.
    # Never silently recover through an inactive copy of the allocation table.
    if flags & 0x80 and flags & 0x0f:
        raise RecoveryError("FAT32 使用非首张活动 FAT；当前恢复引擎不支持此布局。")
    return Fat32(origin, sector, sectors, fat, fat_sectors, fat_count, heap,
                 sector * per_cluster, count, root, not bool(flags & 0x80))


def fat32_geometry(image: Path, offset: int, sector_size: int, *, length: int | None = None) -> Fat32:
    if identify(image, offset, sector_size) != "fat32":
        raise RecoveryError("A FAT32 volume is required.")
    origin = offset * sector_size
    with image.open("rb", buffering=0) as stream:
        stream.seek(origin)
        volume = _fat32_boot(stream.read(sector_size), origin)
    if length is None:
        length = image.stat().st_size
    if type(length) is not int or length <= 0 or origin + volume.sectors * sector_size > length:
        raise RecoveryError("FAT32 volume extends outside the source.")
    return volume


def fat32_bitmap(image: Path, volume: Fat32) -> bytes:
    """Map data clusters 2..N+1 to low-bit-first allocation bits.

    Any nonzero low 28 bits reserve the cluster, including bad/reserved/invalid
    chain values. Mirrored tables are unioned conservatively for recovery; this
    is our safety policy, not a requirement of the FAT specification. The only
    supported non-mirrored layout uses FAT0, as checked by fat32_geometry.
    """
    checkpoint()
    required = (volume.cluster_count + 7) // 8
    copies = volume.fat_count if volume.mirrored else 1
    if required > MAX_FAT32_BITMAP_BYTES:
        raise RecoveryError("FAT32 allocation bitmap exceeds the 64 MiB scanning limit.")
    remaining = volume.cluster_count * 4 * copies
    if remaining > MAX_FAT32_READ_BYTES:
        raise RecoveryError("FAT32 allocation metadata exceeds the read budget; scan incomplete.")
    result = bytearray(required)
    with image.open("rb", buffering=0) as stream:
        for table in range(copies):
            # Reserved FAT entries 0 and 1 do not describe data clusters.
            stream.seek(volume.origin + (volume.fat + table * volume.fat_sectors) * volume.sector_size + 8)
            for first in range(0, volume.cluster_count, FAT32_READ_BLOCK // 4):
                checkpoint()
                size = min(FAT32_READ_BLOCK, (volume.cluster_count - first) * 4)
                if size > remaining:
                    raise RecoveryError("FAT32 allocation metadata exceeds the read budget; scan incomplete.")
                remaining -= size
                data = stream.read(size)
                if len(data) != size:
                    raise RecoveryError("Truncated FAT32 allocation metadata; scan incomplete.")
                for index, (value,) in enumerate(struct.iter_unpack("<I", data), first):
                    if value & 0x0fffffff:
                        result[index // 8] |= 1 << (index % 8)
    # The BPB identifies this directory even when its FAT entry was cleared.
    root = volume.root - 2
    result[root // 8] |= 1 << (root % 8)
    if volume.cluster_count % 8:
        result[-1] |= (255 << (volume.cluster_count % 8)) & 255
    checkpoint()
    return bytes(result)


@dataclass(frozen=True)
class Exfat:
    origin: int
    sector_size: int
    sectors: int
    fat: int
    fat_sectors: int
    heap: int
    cluster_size: int
    cluster_count: int
    root: int

    @property
    def start(self):
        return self.origin + self.heap * self.sector_size

    def cluster_offset(self, cluster: int):
        if not 2 <= cluster < self.cluster_count + 2:
            raise RecoveryError("exFAT cluster is outside the cluster heap.")
        return self.start + (cluster - 2) * self.cluster_size


def exfat_geometry(image: Path, offset: int, sector_size: int, *, length: int | None = None) -> Exfat:
    if identify(image, offset, sector_size) != "exfat":
        raise RecoveryError("An exFAT volume is required.")
    origin = offset * sector_size
    with image.open("rb", buffering=0) as stream:
        stream.seek(origin)
        data = stream.read(12 * sector_size)
    if len(data) != 12 * sector_size:
        raise RecoveryError("Truncated exFAT boot region.")
    boot = data[:512]
    checksum = 0
    for index, value in enumerate(data[:11 * sector_size]):
        if index not in (106, 107, 112):
            checksum = (((checksum >> 1) | ((checksum & 1) << 31)) + value) & 0xffffffff
    if data[11 * sector_size:] != checksum.to_bytes(4, "little") * (sector_size // 4):
        raise RecoveryError("exFAT boot checksum failed; automatic layout guessing is disabled.")
    u32 = lambda at: int.from_bytes(boot[at:at + 4], "little")
    sectors = int.from_bytes(boot[72:80], "little")
    fat, fat_length, heap, count, root = (u32(at) for at in (80, 84, 88, 92, 96))
    if boot[110] != 1 or boot[106] & 1:
        raise RecoveryError("Transactional TexFAT volumes are not supported; use standard exFAT.")
    if (boot[:3] != b"\xeb\x76\x90" or any(boot[11:64]) or boot[104:106] != b"\x00\x01"
            or boot[109] > 25 - boot[108] or fat < 24 or not fat_length
            or heap < fat + fat_length or not 0 < count <= 0xfffffff5
            or not 2 <= root < count + 2 or fat_length * sector_size < (count + 2) * 4
            or heap + (count << boot[109]) > sectors):
        raise RecoveryError("Invalid or unsupported exFAT boot geometry.")
    if length is None:
        length = image.stat().st_size
    if origin + sectors * sector_size > length:
        raise RecoveryError("exFAT volume extends outside the source.")
    return Exfat(origin, sector_size, sectors, fat, fat_length, heap,
                 sector_size << boot[109], count, root)


def exfat_bitmap(image: Path, volume: Exfat) -> bytes:
    required = (volume.cluster_count + 7) // 8
    maximum = 64 * 1024 * 1024
    if required > maximum:
        raise RecoveryError("exFAT allocation bitmap exceeds the 64 MiB scanning limit.")
    with image.open("rb") as stream:
        def read(at, size):
            checkpoint()
            stream.seek(at)
            data = stream.read(size)
            if len(data) != size:
                raise RecoveryError("Truncated exFAT allocation metadata.")
            return data

        def chain(first, byte_limit):
            seen = set()
            current = first
            while current != 0xffffffff:
                if current in seen or len(seen) * volume.cluster_size >= byte_limit:
                    raise RecoveryError("exFAT metadata chain loops or exceeds the read limit.")
                seen.add(current)
                position = volume.cluster_offset(current)
                yield read(position, volume.cluster_size)
                current = int.from_bytes(read(volume.origin + volume.fat * volume.sector_size + current * 4, 4), "little")

        entries = []
        for block in chain(volume.root, maximum):
            stop = False
            for index in range(0, len(block), 32):
                entry = block[index:index + 32]
                if entry[0] == 0:
                    stop = True
                    break
                if entry[0] == 0x81:
                    entries.append(entry)
            if stop:
                break
        if len(entries) != 1 or entries[0][1] & 1:
            raise RecoveryError("exFAT must have one unambiguous active allocation bitmap.")
        entry = entries[0]
        first = int.from_bytes(entry[20:24], "little")
        size = int.from_bytes(entry[24:32], "little")
        if size != required:
            raise RecoveryError("Unexpected exFAT allocation bitmap length.")
        result = bytearray()
        for block in chain(first, ((required + volume.cluster_size - 1) // volume.cluster_size) * volume.cluster_size):
            result.extend(block[:required - len(result)])
            if len(result) == required:
                break
        if len(result) != required:
            raise RecoveryError("Incomplete exFAT allocation bitmap chain.")
        return bytes(result)
