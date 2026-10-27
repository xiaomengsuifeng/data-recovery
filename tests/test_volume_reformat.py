"""Synthetic volume identities only; never queries or opens a Windows device."""
from __future__ import annotations

import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from recovery_core.acquisition import acquire, resume_acquisition
from recovery_core.common import RecoveryError, read_json, write_json
from recovery_core.control import OperationCancelled
from recovery_core.journal import atomic_json, exclusive_job
from recovery_core.preview import preview
from recovery_core.service import recover
from recovery_core.windows import check_volume


def volume(filesystem="NTFS"):
    return dict(kind="windows_volume", mount="Z:\\", path="\\\\.\\Z:",
                guid="synthetic-volume", size=8192, disk_numbers=[72],
                disk_ids=["synthetic-disk"], sector_size=512, filesystem=filesystem)


class VolumeFilesystemTests(unittest.TestCase):
    def test_supported_filesystems_match_without_case_sensitivity(self):
        for saved, current in (("NTFS", "ntfs"), ("ntfs", "NtFs"),
                               ("exFAT", "EXFAT"), ("EXFAT", "exfat"), ("FAT32", "fat32"), ("fat32", "Fat32")):
            expected, actual = volume(saved), volume(current)
            snapshots = copy.deepcopy((expected, actual))
            with self.subTest(saved=saved, current=current), \
                    patch("recovery_core.windows.volume_identity", return_value=actual) as query:
                self.assertIs(check_volume(expected), actual)
            query.assert_called_once_with(expected["mount"])
            self.assertEqual((expected, actual), snapshots)

    def test_changed_filesystem_is_rejected_even_with_identical_volume_identity(self):
        for saved, current in (("NTFS", "exFAT"), ("exFAT", "NTFS"),
                               ("FAT32", "NTFS"), ("NTFS", "FAT32"),
                               ("FAT32", "exFAT"), ("exFAT", "FAT32")):
            with self.subTest(saved=saved, current=current), \
                    patch("recovery_core.windows.volume_identity", return_value=volume(current)), \
                    self.assertRaisesRegex(RecoveryError, "文件系统"):
                check_volume(volume(saved))

    def test_missing_empty_invalid_or_unsupported_filesystem_is_rejected(self):
        for side in ("saved", "current"):
            for value in (None, "", " ", "FAT16", 1, True, [], {}):
                expected, actual = volume(), volume()
                (expected if side == "saved" else actual)["filesystem"] = value
                with self.subTest(side=side, value=value), \
                        patch("recovery_core.windows.volume_identity", return_value=actual), \
                        self.assertRaisesRegex(RecoveryError, "文件系统"):
                    check_volume(expected)
            expected, actual = volume(), volume()
            del (expected if side == "saved" else actual)["filesystem"]
            with self.subTest(side=side, missing=True), \
                    patch("recovery_core.windows.volume_identity", return_value=actual), \
                    self.assertRaisesRegex(RecoveryError, "文件系统"):
                check_volume(expected)


class VolumeReformatEntryPointTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.backend = SimpleNamespace(versions={"fixture": "1"},
                                       extract=Mock(side_effect=AssertionError("source extraction")))

    def session(self, name, source):
        filesystem = source.get("filesystem", "NTFS").lower()
        candidate = dict(id="a" * 24, kind="file", size=5,
                         observed_path="/sample.txt", original_path="/sample.txt", warnings=[],
                         inode="65-128-1" if filesystem == "ntfs" else "65",
                         recovery_method=f"{filesystem}_metadata")
        directory = self.root / name
        directory.mkdir()
        write_json(directory / "session.json", dict(
            schema_version=1, status="scanned", source=source,
            filesystem=filesystem, offset=0, sector_size=512,
            backend=dict(versions=self.backend.versions), candidates=[candidate]))
        return directory, candidate["id"]

    def cases(self):
        yield "ntfs_to_exfat", volume("NTFS"), volume("exFAT")
        yield "exfat_to_ntfs", volume("exFAT"), volume("NTFS")
        yield "fat32_to_ntfs", volume("FAT32"), volume("NTFS")
        yield "ntfs_to_fat32", volume("NTFS"), volume("FAT32")
        yield "fat32_to_exfat", volume("FAT32"), volume("exFAT")
        yield "exfat_to_fat32", volume("exFAT"), volume("FAT32")
        missing = volume()
        del missing["filesystem"]
        yield "missing_saved_filesystem", missing, volume()
        yield "missing_current_filesystem", volume(), missing

    def test_recover_rejects_before_boot_read_or_output_creation(self):
        for name, expected, actual in self.cases():
            session, _ = self.session(name, expected)
            original = (session / "session.json").read_bytes()
            destination = self.root / f"{name}-recovered"
            with self.subTest(case=name), \
                    patch("recovery_core.windows.volume_identity", return_value=actual), \
                    patch("recovery_core.service.ensure_safe_locations",
                          side_effect=AssertionError("location query")) as locations, \
                    patch("recovery_core.service.read_volume_boot",
                          side_effect=AssertionError("boot read")) as boot, \
                    patch("recovery_core.service.new_directory",
                          side_effect=AssertionError("output creation")) as output:
                with self.assertRaisesRegex(RecoveryError, "文件系统"):
                    recover(session, destination, backend=self.backend)
            locations.assert_not_called()
            boot.assert_not_called()
            output.assert_not_called()
            self.backend.extract.assert_not_called()
            self.assertFalse(destination.exists())
            self.assertEqual((session / "session.json").read_bytes(), original)

    def test_preview_rejects_before_extracting_any_source_content(self):
        for name, expected, actual in self.cases():
            session, candidate_id = self.session(name, expected)
            original = (session / "session.json").read_bytes()
            with self.subTest(case=name), \
                    patch("recovery_core.windows.volume_identity", return_value=actual), \
                    patch("recovery_core.preview.ensure_safe_locations",
                          side_effect=AssertionError("location query")) as locations, \
                    patch("recovery_core.preview.extract_candidate",
                          side_effect=AssertionError("source extraction")) as extraction:
                with self.assertRaisesRegex(RecoveryError, "文件系统"):
                    preview(session, candidate_id, self.backend)
            locations.assert_not_called()
            extraction.assert_not_called()
            self.backend.extract.assert_not_called()
            self.assertEqual((session / "session.json").read_bytes(), original)

    def test_acquisition_resume_rejects_before_source_read_or_target_change(self):
        data = bytes(range(256)) * 32
        source = self.root / "original.img"
        source.write_bytes(data)
        directory = self.root / "acquisition"

        def interrupted(path, offset, size, timeout):
            self.assertEqual(Path(path), source)
            if offset >= 4096:
                raise OperationCancelled()
            return data[offset:offset + size]

        result = acquire(source, directory, block_bytes=4096, reader=interrupted)
        self.assertEqual((result["status"], result["good_bytes"], result["pending_bytes"]),
                         ("cancelled", 4096, 4096))
        checkpoint_path = directory / "acquisition.json"
        state = read_json(checkpoint_path)
        image = directory / "image.img"
        original_image = image.read_bytes()
        original_image_stat = image.stat()
        for name, expected, actual in self.cases():
            state["source"] = expected
            atomic_json(checkpoint_path, state)
            original_checkpoint = checkpoint_path.read_bytes()
            original_checkpoint_stat = checkpoint_path.stat()
            reader = Mock(side_effect=AssertionError("source read"))
            with self.subTest(case=name), \
                    patch("recovery_core.windows.volume_identity", return_value=actual), \
                    patch("recovery_core.acquisition.ensure_safe_locations",
                          side_effect=AssertionError("location query")) as locations:
                with self.assertRaisesRegex(RecoveryError, "文件系统"):
                    resume_acquisition(directory, reader=reader)
            reader.assert_not_called()
            locations.assert_not_called()
            self.assertEqual(image.read_bytes(), original_image)
            self.assertEqual(checkpoint_path.read_bytes(), original_checkpoint)
            self.assertEqual(image.stat().st_mtime_ns, original_image_stat.st_mtime_ns)
            self.assertEqual(checkpoint_path.stat().st_mtime_ns, original_checkpoint_stat.st_mtime_ns)
            with exclusive_job(directory):
                pass  # Failed source validation must also release the job lock.
        self.assertEqual(source.read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
