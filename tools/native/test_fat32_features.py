"""Explicit real-helper acceptance; SHIHUI_FAT32_HELPER must name the binary.

Run from the repository or packaged validation directory, independently from
the Python unit suite. Fixtures are newly created files, never physical media.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
if (ROOT / "tests/fat32_fixture.py").is_file():
    sys.path.insert(0, str(ROOT / "tests"))
from fat32_fixture import (  # noqa: E402
    CLUSTER_COUNT, EOC, FAT_SECTORS, RESERVED_SECTORS,
    create_fixture, directory_entry,
)


def sparse_extend(stream, length):
    """Require sparse storage before extending Windows files to 32 GiB."""
    if os.name == "nt":
        import msvcrt
        returned = ctypes.c_ulong()
        api = ctypes.WinDLL("kernel32", use_last_error=True).DeviceIoControl
        api.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
                        ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                        ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p]
        api.restype = ctypes.c_int
        if not api(msvcrt.get_osfhandle(stream.fileno()), 0x900C4, None, 0,
                   None, 0, ctypes.byref(returned), None):
            raise ctypes.WinError(ctypes.get_last_error())
        # Python's Windows truncate uses _chsize_s, which writes zeroes across
        # extensions even after SET_SPARSE. Set the EOF directly instead.
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.SetFilePointerEx.argtypes = [ctypes.c_void_p, ctypes.c_longlong,
                                           ctypes.c_void_p, ctypes.c_ulong]
        kernel.SetFilePointerEx.restype = ctypes.c_int
        kernel.SetEndOfFile.argtypes = [ctypes.c_void_p]
        kernel.SetEndOfFile.restype = ctypes.c_int
        handle = msvcrt.get_osfhandle(stream.fileno())
        if not kernel.SetFilePointerEx(handle, length, None, 0) or not kernel.SetEndOfFile(handle):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        stream.truncate(length)


def large_fixture(path: Path, sector: int, per_cluster: int, offset: int):
    """Independent minimal FAT32 with a deleted, fragmented retained chain."""
    cluster_bytes = sector * per_cluster
    fat_sectors = ((CLUSTER_COUNT + 2) * 4 + sector - 1) // sector
    data_sector = RESERVED_SECTORS + 2 * fat_sectors
    total = data_sector + CLUSTER_COUNT * per_cluster
    boot = bytearray(sector)
    boot[:11] = b"\xeb\x58\x90MSWIN4.1"
    struct.pack_into("<HBHBHHBHHHII", boot, 11, sector, per_cluster,
                     RESERVED_SECTORS, 2, 0, 0, 0xF8, 0, 63, 255, offset, total)
    struct.pack_into("<IHHIHH", boot, 36, fat_sectors, 0x81, 0, 2, 1, 6)
    boot[64], boot[66] = 0x80, 0x29
    struct.pack_into("<I", boot, 67, 0xFAC32027)
    boot[71:90] = b"SYNTHETIC  FAT32   "
    boot[510:512] = b"\x55\xaa"
    info = bytearray(sector)
    struct.pack_into("<I", info, 0, 0x41615252)
    struct.pack_into("<III", info, 484, 0x61417272, 0xFFFFFFFF, 0xFFFFFFFF)
    struct.pack_into("<I", info, 508, 0xAA550000)
    payload = bytes(range(256)) * (cluster_bytes // 256) + b"retained-tail\r\n\x00" * 9
    entry = directory_entry(b"LARGE   BIN", 10, len(payload), deleted=True)
    with path.open("xb") as stream:
        sparse_extend(stream, (offset + total) * sector)
        for location, value in ((0, boot), (6, boot), (1, info), (7, info)):
            stream.seek((offset + location) * sector)
            stream.write(value)
        for table in range(2):
            fat = bytearray(fat_sectors * sector)
            for cluster, following in {0: 0x0FFFFFF8, 1: EOC, 2: EOC,
                                       10: 14 if table else 11, 14: EOC}.items():
                struct.pack_into("<I", fat, cluster * 4, following)
            stream.seek((offset + RESERVED_SECTORS + table * fat_sectors) * sector)
            stream.write(fat)
        for cluster, data in ((2, entry), (10, payload[:cluster_bytes]),
                              (14, payload[cluster_bytes:])):
            stream.seek((offset + data_sector + (cluster - 2) * per_cluster) * sector)
            stream.write(data)
    return payload


class NativeFeatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        configured = os.environ.get("SHIHUI_FAT32_HELPER", "")
        if not configured:
            raise RuntimeError("Set SHIHUI_FAT32_HELPER to the real fat32-scan.exe; no test is skipped")
        cls.helper = Path(configured).resolve(strict=True)
        cls.evidence = []

    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory(prefix="shihui-native-fat32-")
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)

    def invoke(self, *args, request=None):
        result = subprocess.run([str(self.helper), *map(str, args)], input=request,
                                capture_output=True, timeout=60)
        self.evidence.append({"test": self.id(), "arguments": list(map(str, args)),
                              "returncode": result.returncode,
                              "stdout_size": len(result.stdout),
                              "stdout_sha256": hashlib.sha256(result.stdout).hexdigest(),
                              "stderr": result.stderr.decode("utf-8", errors="replace")})
        return result

    def fixture(self, name="fixture", **kwargs):
        directory = self.root / name
        manifest = create_fixture(directory, **kwargs)
        return directory / "fat32.img", manifest

    def extract(self, image, inode, sector=512, offset=0):
        return self.invoke("--extract", image, sector, offset, inode)

    def set_fat(self, image, cluster, value, *, table=None, offset=0):
        with image.open("r+b") as stream:
            for copy in range(2) if table is None else (table,):
                stream.seek((offset + RESERVED_SECTORS + copy * FAT_SECTORS) * 512 + cluster * 4)
                stream.write(struct.pack("<I", value))

    def assert_failed_empty(self, result):
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr)

    def test_identity(self):
        for flag, expected in (("--version", b"The Sleuth Kit ver 4.15.0"),
                               ("--capabilities", b"fat32-recovery-v3")):
            result = self.invoke(flag)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout.strip(), expected)

    def test_active_fats_listing_extraction_and_read_only(self):
        for active in (None, 0, 1):
            for offset in (0, 128):
                with self.subTest(active=active, offset=offset):
                    image, _ = self.fixture(f"a{active}-o{offset}", active_fat=active, offset=offset)
                    before = hashlib.sha256(image.read_bytes()).hexdigest()
                    result = self.invoke(image, 512, offset,
                                         request=b"ROOT\t/\nDIR\t4\t/Samples/\nDIR\t33\t/Samples/deleted-folder/\n")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.count(b"\x000\n"), 3)
                    self.assertEqual(result.stderr, b"\x00END\n" * 3)
                    for name in (b"retained-chain.txt", b"fragmented-cleared.bin", b"active.txt", b"report.txt"):
                        self.assertIn(name, result.stdout)
                    for inode, name in ((21, "retained-chain.txt"), (24, "cleared-contiguous.txt"),
                                        (27, "中文长文件名-验证.txt"), (28, "SHORT.TXT"), (30, "empty.txt"),
                                        (38, "deleted-folder/report.txt")):
                        content = self.extract(image, inode, offset=offset)
                        self.assertEqual(content.returncode, 0, content.stderr)
                        self.assertEqual(content.stdout, (image.parent / "originals/Samples" / name).read_bytes())
                    # These cases must remain unverified at the caller. Structural
                    # validity/size cannot prove original content survived.
                    for inode, name in ((52, "fragmented-cleared.bin"), (55, "reused-data.bin")):
                        content = self.extract(image, inode, offset=offset)
                        self.assertNotEqual(content.stdout, (image.parent / "originals/Samples" / name).read_bytes())
                    self.assertEqual(hashlib.sha256(image.read_bytes()).hexdigest(), before)

    def test_corrupt_retained_chains_fail_before_output(self):
        cases = {"self_loop": [(10, 10)], "loop": [(14, 10)], "early_end": [(10, EOC)],
                 "clear_tail": [(14, 0)], "bad": [(10, 0x0FFFFFF7)],
                 "reserved": [(10, 0x0FFFFFF0)], "cluster_one": [(10, 1)],
                 "outside": [(10, CLUSTER_COUNT + 2)],
                 "too_long": [(14, 15), (15, EOC)]}
        for name, entries in cases.items():
            with self.subTest(case=name):
                image, _ = self.fixture(name)
                for cluster, value in entries:
                    self.set_fat(image, cluster, value)
                self.assert_failed_empty(self.extract(image, 21))

    def test_mirrored_conflicts_fail_and_reserved_high_bits_are_ignored(self):
        for cluster in (10, 14):
            with self.subTest(cluster=cluster):
                image, _ = self.fixture(f"conflict-{cluster}")
                self.set_fat(image, cluster, 0, table=1)
                self.assert_failed_empty(self.extract(image, 21))
        image, _ = self.fixture("reserved-bits")
        self.set_fat(image, 10, 0xF000000E, table=1)
        result = self.extract(image, 21)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, (image.parent / "originals/Samples/retained-chain.txt").read_bytes())

    def test_invalid_records_and_arguments(self):
        image, _ = self.fixture()
        for inode in (0, 1, 2, 4, 19, 57, 1048578, 2**64 - 1, "-1", "21x"):
            with self.subTest(inode=inode):
                self.assert_failed_empty(self.extract(image, inode))
        for args in ((image, 0, 0), (image, 511, 0), (image, 512, -1),
                     (image, 512, 2**64), ("--extract", image, 512, 0), ()):
            with self.subTest(arguments=args):
                self.assert_failed_empty(self.invoke(*args))

    def test_invalid_geometry_and_truncated_image(self):
        for name, at, replacement in (("active-index", 40, struct.pack("<H", 0x82)),
                                       ("illegal-cluster", 13, b"\x03"),
                                       ("reserved-flags", 40, struct.pack("<H", 0x100))):
            with self.subTest(case=name):
                image, _ = self.fixture(name)
                with image.open("r+b") as stream:
                    for boot_sector in (0, 6):
                        stream.seek(boot_sector * 512 + at)
                        stream.write(replacement)
                self.assert_failed_empty(self.extract(image, 21))
        image, _ = self.fixture("truncated")
        with image.open("r+b") as stream:
            stream.truncate(image.stat().st_size - 1)
        self.assert_failed_empty(self.extract(image, 21))

    def test_large_legal_clusters_and_active_fat(self):
        for sector, per_cluster, offset in ((512, 128, 0), (4096, 16, 128), (4096, 128, 0)):
            with self.subTest(sector=sector, per_cluster=per_cluster, offset=offset):
                image = self.root / f"large-{sector}-{per_cluster}-{offset}.img"
                expected = large_fixture(image, sector, per_cluster, offset)
                result = self.invoke(image, sector, offset, request=b"DIR\t2\t/\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(result.stdout.endswith(b"\x000\n"))
                self.assertIn(b"/_ARGE.BIN (deleted)|3|", result.stdout)
                result = self.extract(image, 3, sector, offset)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)

    def test_backup_boot_read_only_recovery(self):
        for sector, offset, backup in ((512, 0, 6), (512, 128, 9),
                                       (4096, 0, 9), (4096, 128, 6)):
            with self.subTest(sector=sector, offset=offset, backup=backup):
                image = self.root / f"backup-{sector}-{offset}-{backup}.img"
                expected = large_fixture(image, sector, 1, offset)
                with image.open("r+b") as stream:
                    stream.seek(offset * sector)
                    boot = bytearray(stream.read(sector))
                    struct.pack_into("<H", boot, 50, backup)
                    stream.seek((offset + 6) * sector)
                    stream.write(bytes(sector))
                    stream.seek((offset + backup) * sector)
                    stream.write(boot)
                    boot[510:512] = b"\x00\x00"
                    stream.seek(offset * sector)
                    stream.write(boot)
                with image.open("rb") as stream:
                    before = hashlib.file_digest(stream, "sha256").hexdigest()
                result = self.invoke(image, sector, offset, request=b"DIR\t2\t/\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(b"/_ARGE.BIN (deleted)|3|", result.stdout)
                result = self.extract(image, 3, sector, offset)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)
                with image.open("rb") as stream:
                    self.assertEqual(hashlib.file_digest(stream, "sha256").hexdigest(), before)

    def test_backup_ambiguity_and_invalid_backup_fail_closed(self):
        for invalid in ("ambiguous", "self-location", "signature", "truncated"):
            with self.subTest(invalid=invalid):
                image = self.root / f"backup-{invalid}.img"
                large_fixture(image, 512, 1, 0)
                with image.open("r+b") as stream:
                    boot = bytearray(stream.read(512))
                    if invalid == "ambiguous":
                        struct.pack_into("<H", boot, 50, 9)
                        stream.seek(9 * 512)
                        stream.write(boot)
                    elif invalid in ("self-location", "signature"):
                        if invalid == "self-location":
                            struct.pack_into("<H", boot, 50, 9)
                        else:
                            boot[510:512] = b"\x00\x00"
                        stream.seek(6 * 512)
                        stream.write(boot)
                    boot[510:512] = b"\x00\x00"
                    stream.seek(0)
                    stream.write(boot)
                    if invalid == "truncated":
                        stream.truncate(image.stat().st_size - 1)
                self.assert_failed_empty(self.extract(image, 3))

    def test_valid_primary_does_not_switch_to_backup(self):
        image = self.root / "primary-wins.img"
        expected = large_fixture(image, 512, 1, 0)
        with image.open("r+b") as stream:
            stream.seek(6 * 512 + 510)
            stream.write(b"\x00\x00")
        result = self.extract(image, 3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, expected)
        with image.open("r+b") as stream:
            boot = bytearray(stream.read(512))
            stream.seek(6 * 512)
            stream.write(boot)
            struct.pack_into("<I", boot, 32, struct.unpack_from("<I", boot, 32)[0] + 1)
            stream.seek(0)
            stream.write(boot)
        self.assert_failed_empty(self.extract(image, 3))


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(NativeFeatures)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    destination = os.environ.get("SHIHUI_FAT32_NATIVE_RESULT")
    if destination:
        report = {"schema_version": 1, "passed": result.wasSuccessful(),
                  "tests_run": result.testsRun, "failures": len(result.failures),
                  "errors": len(result.errors),
                  "helper": str(getattr(NativeFeatures, "helper", "")),
                  "helper_sha256": hashlib.sha256(NativeFeatures.helper.read_bytes()).hexdigest()
                  if hasattr(NativeFeatures, "helper") else None,
                  "cases": getattr(NativeFeatures, "evidence", [])}
        with Path(destination).open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
    raise SystemExit(0 if result.wasSuccessful() else 1)
