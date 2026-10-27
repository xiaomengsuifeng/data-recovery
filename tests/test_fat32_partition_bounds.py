"""Manual FAT32 offsets must respect an image's declared partition container."""
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from recovery_core import carving
from recovery_core.common import RecoveryError, check_identity, image_identity
from recovery_core.preview import preview
from recovery_core.service import extract_candidate, recover, scan, validate_geometry
from test_carving import BitmapBackend, png
from test_fat32_core import boot


class Fat32PartitionBoundsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.image = self.root / "source.img"
        self.backend = BitmapBackend()
        self.payload = png()
        self.output_index = 0

    def make_volume(self, *, offset=128, sector=512, extra_sectors=0):
        data = boot(sector=sector)
        count = struct.unpack_from("<I", data, 32)[0]
        fat_sectors = struct.unpack_from("<I", data, 36)[0]
        self.offset, self.sector, self.count = offset, sector, count
        self.start = (offset + 32 + 2 * fat_sectors + 18) * sector
        with self.image.open("wb") as stream:
            stream.truncate((offset + count + extra_sectors) * sector)
            stream.seek(offset * sector)
            stream.write(data)
            stream.seek(self.start)
            stream.write(self.payload)
        self.candidate = dict(inode=None, kind="file", size=len(self.payload), original_path=None,
            observed_path=carving.observed_path(self.start), path_evidence="content_only",
            recovery_method="png_carving", warnings=[],
            carving=dict(format="png", image_offset=self.start, sha256=hashlib.sha256(self.payload).hexdigest(),
                         allocation="unallocated_clusters", validation="chunk_structure_and_crc"))
        return data

    def write_at(self, position, data):
        with self.image.open("r+b") as stream:
            stream.seek(position)
            stream.write(data)

    @staticmethod
    def mbr(kind, first, count):
        data = bytearray(512)
        data[450] = kind
        struct.pack_into("<II", data, 454, first, count)
        data[510:512] = b"\x55\xaa"
        return data

    def gpt(self, *, partition_count=None, corrupt_header=False, corrupt_array=False):
        count = self.count if partition_count is None else partition_count
        array = bytearray(128)
        array[:16] = b"a" * 16
        struct.pack_into("<QQ", array, 32, self.offset, self.offset + count - 1)
        header = bytearray(self.sector)
        header[:8] = b"EFI PART"
        struct.pack_into("<I", header, 12, 92)
        struct.pack_into("<QIII", header, 72, 2, 1, 128, zlib.crc32(array))
        struct.pack_into("<I", header, 16, zlib.crc32(header[:92]))
        if corrupt_header:
            header[24] ^= 1
        if corrupt_array:
            array[16] ^= 1
        self.write_at(0, self.mbr(0xee, 1, self.offset + self.count - 1))
        self.write_at(self.sector, header)
        self.write_at(2 * self.sector, array)

    def assert_supported(self, *, scan_service=False):
        validate_geometry(self.image, self.offset, self.sector)
        candidates, _ = carving.scan_png(self.image, self.offset, self.sector,
                                         backend=self.backend, max_candidates=10)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["carving"]["image_offset"], self.start)
        output = io.BytesIO()
        carving.extract_png(self.image, self.offset, self.sector, self.candidate, output, backend=self.backend)
        self.assertEqual(output.getvalue(), self.payload)
        if scan_service:
            self.output_index += 1
            report = scan(self.image, self.root / f"accepted-{self.output_index}", backend=self.backend,
                          offset=self.offset, sector_size=self.sector, deep_png=True)
            self.assertEqual(report["candidate_count"], 1)
        self.assertEqual(self.backend.bitmap_reads, 0)

    def assert_rejected_before_scan_or_extract(self):
        with self.assertRaises(RecoveryError):
            validate_geometry(self.image, self.offset, self.sector)
        for deep in (False, True):
            self.output_index += 1
            target = self.root / f"rejected-{self.output_index}"
            self.assertFalse(target.exists())
            with patch.object(self.backend, "scan", wraps=self.backend.scan) as metadata:
                with self.assertRaises(RecoveryError):
                    scan(self.image, target, backend=self.backend, offset=self.offset,
                         sector_size=self.sector, deep_png=deep)
                metadata.assert_not_called()
            self.assertFalse(target.exists(), "Invalid containers must not create a session/output directory")
        with self.assertRaises(RecoveryError):
            carving.scan_png(self.image, self.offset, self.sector, backend=self.backend, max_candidates=10)
        output = io.BytesIO()
        with self.assertRaises(RecoveryError):
            carving.extract_png(self.image, self.offset, self.sector, self.candidate, output, backend=self.backend)
        self.assertEqual(output.getvalue(), b"")
        self.assertEqual(self.backend.bitmap_reads, 0)

    def test_raw_and_padding_without_a_partition_table_remain_supported(self):
        for offset, empty_signature in ((0, False), (128, False), (128, True)):
            with self.subTest(offset=offset, empty_signature=empty_signature):
                self.make_volume(offset=offset)
                if empty_signature:
                    self.write_at(510, b"\x55\xaa")
                self.assert_supported(scan_service=True)

    def test_mbr_512_and_4096_sector_partitions_accept_exact_bounds(self):
        for sector in (512, 4096):
            with self.subTest(sector=sector):
                self.make_volume(sector=sector, extra_sectors=4)
                self.write_at(0, self.mbr(0x0c, self.offset, self.count))
                self.assert_supported(scan_service=True)
                # Physical trailing bytes cannot compensate for a short MBR entry.
                self.write_at(0, self.mbr(0x0c, self.offset, self.count - 1))
                self.assert_rejected_before_scan_or_extract()

    def test_gpt_exact_bounds_and_short_entry_with_valid_crcs(self):
        for sector in (512, 4096):
            with self.subTest(sector=sector):
                self.make_volume(sector=sector, extra_sectors=4)
                self.gpt()
                self.assert_supported()
                self.gpt(partition_count=self.count - 1)
                self.assert_rejected_before_scan_or_extract()

    def test_damaged_gpt_or_unresolved_protective_mbr_cannot_fall_back_to_raw(self):
        self.make_volume()
        for corruption in ("header", "array", "missing"):
            with self.subTest(corruption=corruption):
                self.gpt(corrupt_header=corruption == "header", corrupt_array=corruption == "array")
                if corruption == "missing":
                    self.write_at(self.sector, bytes(self.sector))
                self.assert_rejected_before_scan_or_extract()

    def test_extended_logical_partition_respects_both_container_lengths(self):
        self.make_volume()
        extended, relative = 64, 64
        self.write_at(0, self.mbr(0x0f, extended, relative + self.count))
        self.write_at(extended * 512, self.mbr(0x0c, relative, self.count))
        self.assert_supported()
        for corruption in ("outer-short", "logical-short", "logical-zero", "ebr-signature"):
            with self.subTest(corruption=corruption):
                self.write_at(0, self.mbr(0x0f, extended,
                                        relative + self.count - (corruption == "outer-short")))
                logical_size = 0 if corruption == "logical-zero" else self.count - (corruption == "logical-short")
                ebr = self.mbr(0x0c, relative, logical_size)
                if corruption == "ebr-signature":
                    ebr[510:512] = b"\0\0"
                self.write_at(extended * 512, ebr)
                self.assert_rejected_before_scan_or_extract()

    def test_embedded_boot_not_at_a_listed_partition_start_is_rejected(self):
        data = self.make_volume(extra_sectors=16)
        self.write_at(0, self.mbr(0x0c, self.offset, self.count))
        # A valid BPB inside the real partition's reserved region fits the whole
        # image but is not the start of any declared partition.
        self.offset += 16
        self.write_at(self.offset * self.sector, data)
        self.assert_rejected_before_scan_or_extract()

    def test_nonempty_invalid_mbr_entry_is_not_treated_as_padding(self):
        self.make_volume()
        for first, count in ((self.offset + 1, self.count - 1), (self.offset, 0)):
            with self.subTest(first=first, count=count):
                self.write_at(0, self.mbr(0x0c, first, count))
                self.assert_rejected_before_scan_or_extract()

    def test_legacy_session_with_matching_bad_source_identity_cannot_preview_or_export(self):
        self.make_volume()
        self.write_at(0, self.mbr(0x0c, self.offset, self.count))
        session = self.root / "legacy-session"
        report = scan(self.image, session, backend=self.backend, offset=self.offset, deep_png=True)
        candidate, = report["candidates"]
        self.write_at(0, self.mbr(0x0c, self.offset, self.count - 1))
        # Model a session saved by the former code, which accepted the bad MBR.
        # The complete source hash is deliberately correct: this must fail on
        # partition bounds, not be accidentally protected by an identity error.
        report["source"] = image_identity(self.image)
        (session / "session.json").write_text(json.dumps(report), encoding="utf-8")
        self.assertEqual(check_identity(report["source"]), report["source"])
        with patch("recovery_core.carving.allocation_bitmap") as bitmap, \
                patch("recovery_core.carving.inspect_png") as inspect:
            with self.assertRaises(RecoveryError):
                preview(session, candidate["id"], self.backend)
            destination = self.root / "rejected-export"
            with self.assertRaises(RecoveryError):
                recover(session, destination, backend=self.backend)
            self.assertFalse(destination.exists())
            output = io.BytesIO()
            with self.assertRaises(RecoveryError):
                extract_candidate(self.image, self.offset, self.sector, candidate, output, backend=self.backend)
            self.assertEqual(output.getvalue(), b"")
            bitmap.assert_not_called()
            inspect.assert_not_called()

    def metadata_session(self, name, source, *, offset):
        session = self.root / name
        session.mkdir()
        payload = b"FAT32 metadata preview"
        candidate = dict(id="b" * 24, inode="24", kind="file", size=len(payload),
                         observed_path="/message.txt", original_path="/message.txt",
                         path_evidence="fat32_directory_entry_unverified",
                         recovery_method="fat32_metadata", warnings=[])
        report = dict(schema_version=1, status="scanned", source=source,
                      offset=offset, sector_size=512, filesystem="fat32",
                      backend=dict(versions=self.backend.versions), candidates=[candidate])
        (session / "session.json").write_text(json.dumps(report), encoding="utf-8")
        return session, candidate, payload

    def test_metadata_preview_accepts_valid_container_but_rejects_matching_bad_identity(self):
        self.make_volume()
        self.write_at(0, self.mbr(0x0c, self.offset, self.count))
        source = image_identity(self.image)
        session, candidate, payload = self.metadata_session("valid-metadata", source, offset=self.offset)

        def extract(image, offset, sector, inode, output, limit):
            output.write(payload)

        with patch.object(self.backend, "extract", side_effect=extract) as extraction:
            result = preview(session, candidate["id"], self.backend)
            self.assertEqual(result["text"], payload.decode())
            self.assertEqual(result["size"], len(payload))
            extraction.assert_called_once()
            self.assertEqual(extraction.call_args.args[:4], (self.image, self.offset, 512, "24"))
        self.write_at(0, self.mbr(0x0c, self.offset, self.count - 1))
        source = image_identity(self.image)
        self.assertEqual(check_identity(source), source)
        session, candidate, payload = self.metadata_session("legacy-metadata", source, offset=self.offset)
        with patch.object(self.backend, "extract", side_effect=extract) as extraction:
            with self.assertRaises(RecoveryError):
                preview(session, candidate["id"], self.backend)
            extraction.assert_not_called()

    def test_live_metadata_preview_keeps_device_validation_and_skips_image_geometry(self):
        source = dict(kind="windows_volume", path="\\\\.\\Z:", mount="Z:\\", filesystem="FAT32")
        session, candidate, payload = self.metadata_session("live-metadata", source, offset=0)

        def extract(image, offset, sector, inode, output, limit):
            self.assertEqual((image, offset, sector, inode), (Path(source["path"]), 0, 512, "24"))
            output.write(payload)

        with patch("recovery_core.preview.check_identity", return_value=source) as identity, \
                patch("recovery_core.preview.ensure_safe_locations") as safe_locations, \
                patch("recovery_core.preview.validate_geometry", create=True) as image_geometry, \
                patch("recovery_core.service.regular_file") as regular_file, \
                patch.object(self.backend, "extract", side_effect=extract) as extraction:
            result = preview(session, candidate["id"], self.backend)
            self.assertEqual(result["text"], payload.decode())
            self.assertEqual(identity.call_count, 2)
            safe_locations.assert_called_once_with(source, session)
            image_geometry.assert_not_called()
            regular_file.assert_not_called()
            extraction.assert_called_once()


if __name__ == "__main__":
    unittest.main()
