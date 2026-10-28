"""FAT32 content pipeline boundaries, independent of directory recovery."""
import copy
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from recovery_core.common import RecoveryError, read_json
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.filesystems import fat32_geometry
from recovery_core.preview import preview
from recovery_core.service import extract_candidate, recover, resume_scan, scan
from recovery_core.windows import VolumeSource
from test_carving import BitmapBackend, png
from test_fat32_core import boot
from test_jpeg import minimal_jpeg, segment
from test_office import document


class Fat32CarvingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.image = self.root / "source.img"
        self.offset = 128
        data = boot()
        total = int.from_bytes(data[32:36], "little")
        with self.image.open("wb") as stream:
            stream.truncate((self.offset + total) * 512)
            stream.seek(self.offset * 512)
            stream.write(data)
        self.volume = fat32_geometry(self.image, self.offset, 512)
        self.payloads = {"png": png(), "jpeg": minimal_jpeg(),
                         "docx": document(), "xlsx": document("xlsx")}
        with self.image.open("r+b") as stream:
            for index in range(self.volume.fat_count):
                stream.seek(self.fat_position(0, index))
                stream.write(struct.pack("<III", 0x0ffffff8, 0x0fffffff, 0x0fffffff))
            for relative, payload in zip((4093, 8191, 16381, 24575), self.payloads.values()):
                stream.seek(self.volume.start + relative)
                stream.write(payload)
        self.backend = BitmapBackend()

    def fat_position(self, cluster, copy_index):
        return (self.volume.origin + (self.volume.fat + copy_index * self.volume.fat_sectors) * 512
                + cluster * 4)

    def start(self, name="scan", **kwargs):
        options = dict(deep_png=True, deep_jpeg=True, deep_office=True)
        options.update(kwargs)
        return scan(self.image, self.root / name, backend=self.backend,
                    offset=self.offset, **options)

    def test_four_formats_preview_export_and_unchanged_source(self):
        with self.image.open("rb") as stream:
            before = hashlib.file_digest(stream, "sha256").hexdigest()
        report = self.start(reassemble_jpeg=True)
        self.assertEqual(report["candidate_count"], 4)
        self.assertEqual(self.backend.bitmap_reads, 0)
        for key in ("carving", "jpeg", "office"):
            self.assertEqual(report[key]["scope"], "fat32_unallocated_clusters")
        expected = {hashlib.sha256(data).hexdigest() for data in self.payloads.values()}
        for candidate in report["candidates"]:
            self.assertIsNone(candidate["original_path"])
            self.assertIsNone(candidate["inode"])
            displayed = preview(self.root / "scan", candidate["id"], self.backend)
            self.assertEqual(displayed["size"], candidate["size"])
            self.assertIn("原名", displayed["note"])
        exported = recover(self.root / "scan", self.root / "export", backend=self.backend)
        self.assertEqual(exported["source_verification"], "unchanged")
        actual = set()
        for entry in exported["results"]:
            self.assertEqual(entry["status"], "exported_unverified")
            data = (self.root / "export" / entry["saved_path"]).read_bytes()
            actual.add(hashlib.sha256(data).hexdigest())
        self.assertEqual(actual, expected)
        self.assertEqual(resume_scan(self.root / "scan", backend=self.backend), report)
        with self.image.open("rb") as stream:
            self.assertEqual(hashlib.file_digest(stream, "sha256").hexdigest(), before)

    def test_options_default_off_and_individual_format_selection(self):
        report = scan(self.image, self.root / "metadata", backend=self.backend, offset=self.offset)
        self.assertEqual(report["candidate_count"], 0)
        for index, option in enumerate(("deep_png", "deep_jpeg", "deep_office")):
            with self.subTest(option=option):
                options = dict(deep_png=False, deep_jpeg=False, deep_office=False)
                options[option] = True
                result = self.start(f"single-{index}", **options)
                self.assertEqual(result["candidate_count"], 2 if option == "deep_office" else 1)

    def test_content_uses_selected_active_table_despite_inactive_conflicts(self):
        from fat32_carving_fixture import create_fixture
        for active in (0, 1):
            with self.subTest(active=active):
                fixture = self.root / f"active-{active}"
                manifest = create_fixture(fixture, active_fat=active)
                report = scan(fixture / manifest['image'], self.root / f"scan-{active}",
                              backend=self.backend, deep_png=True, deep_jpeg=True, deep_office=True)
                actual = {(item['carving']['format'], item['carving']['sha256'], item['size'])
                          for item in report['candidates']}
                expected = {(item['format'], item['sha256'], item['size']) for item in manifest['files']}
                self.assertEqual(len(report['candidates']), 4)
                self.assertEqual(actual, expected)

    def test_existing_bounded_jpeg_reassembly_uses_fat32_cluster_boundaries(self):
        original = minimal_jpeg()
        prefix = original[:-3]
        prefix = prefix[:2] + segment(0xe1, bytes(512 - len(prefix) - 4)) + prefix[2:]
        expected = prefix + original[-3:]
        first = 130
        with self.image.open("r+b") as stream:
            stream.seek(self.volume.start + (first - 2) * 512)
            stream.write(prefix + b"occupied".ljust(512, b"x") + original[-3:])
            for index in range(self.volume.fat_count):
                stream.seek(self.fat_position(first + 1, index))
                stream.write(struct.pack("<I", 0x0fffffff))
        contiguous = self.start("contiguous")
        self.assertEqual(contiguous["jpeg"]["candidate_count"], 1)
        result = self.start("reassembled", reassemble_jpeg=True)
        self.assertEqual(result["jpeg"]["candidate_count"], 2)
        self.assertEqual(result["jpeg"]["reconstructed_count"], 1)
        candidate, = [c for c in result["candidates"] if c.get("carving", {}).get("reconstructed")]
        self.assertEqual(candidate["carving"]["sha256"], hashlib.sha256(expected).hexdigest())
        output = io.BytesIO()
        extract_candidate(self.image, self.offset, 512, candidate, output, backend=self.backend)
        self.assertEqual(output.getvalue(), expected)

    def test_cancel_resume_each_content_stage_retains_results_and_metadata(self):
        for index, (phase, stage) in enumerate((("carving", "png"), ("jpeg", "jpeg"), ("office", "office"))):
            with self.subTest(stage=stage):
                control = TaskControl()
                def changed(event):
                    if event["phase"] == phase and event["completed"] >= 32768:
                        control.cancelled.set()
                control.progress = changed
                directory = self.root / f"cancel-{index}"
                with task_scope(control), self.assertRaises(OperationCancelled):
                    self.start(directory.name)
                state = read_json(directory / "scan-progress.json")
                self.assertEqual(state["status"], "paused")
                self.assertIn("partial", state["stages"][stage])
                self.assertFalse((directory / "session.json").exists())
                with patch.object(self.backend, "scan", side_effect=AssertionError("metadata repeated")):
                    resumed = resume_scan(directory, backend=self.backend)
                self.assertEqual(resumed["candidate_count"], 4)
                self.assertEqual(len({c["id"] for c in resumed["candidates"]}), 4)
                self.assertEqual({c["carving"]["sha256"] for c in resumed["candidates"]},
                                 {hashlib.sha256(data).hexdigest() for data in self.payloads.values()})

    def test_changed_fat_copy_blocks_direct_extraction_of_each_format(self):
        report = self.start()
        for candidate in report["candidates"]:
            with self.subTest(format=candidate["carving"]["format"]):
                cluster = (candidate["carving"]["image_offset"] - self.volume.start) // 512 + 2
                at = self.fat_position(cluster, 1)
                with self.image.open("r+b") as stream:
                    stream.seek(at)
                    stream.write(struct.pack("<I", 0x0ffffff7))
                output = io.BytesIO()
                with self.assertRaisesRegex(RecoveryError, "unallocated"):
                    extract_candidate(self.image, self.offset, 512, candidate, output, backend=self.backend)
                self.assertEqual(output.getvalue(), b"")
                with self.image.open("r+b") as stream:
                    stream.seek(at)
                    stream.write(bytes(4))

    def test_changed_source_blocks_public_preview_export_and_resume(self):
        report = self.start()
        with self.image.open("r+b") as stream:
            stream.seek(-1, 2)
            stream.write(b"x")
        with self.assertRaises(RecoveryError):
            preview(self.root / "scan", report["candidates"][0]["id"], self.backend)
        with self.assertRaises(RecoveryError):
            recover(self.root / "scan", self.root / "changed-export", backend=self.backend)
        with self.assertRaises(RecoveryError):
            resume_scan(self.root / "scan", backend=self.backend)
        self.assertFalse((self.root / "changed-export").exists())

    def test_candidate_budget_failure_is_explicit_and_not_a_completed_session(self):
        with self.assertRaisesRegex(RecoveryError, "max-candidates"):
            self.start(max_candidates=3)
        self.assertFalse((self.root / "scan" / "session.json").exists())
        state = read_json(self.root / "scan" / "scan-progress.json")
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["options"]["max_candidates"], 3)
        with self.assertRaisesRegex(RecoveryError, "max-candidates"):
            resume_scan(self.root / "scan", backend=self.backend)

    def test_no_free_content_produces_completed_empty_summaries(self):
        with self.image.open("r+b") as stream:
            for index in range(self.volume.fat_count):
                stream.seek(self.fat_position(2, index))
                stream.write(struct.pack("<I", 0x0fffffff) * self.volume.cluster_count)
        result = self.start()
        self.assertEqual(result["candidate_count"], 0)
        for key in ("carving", "jpeg", "office"):
            self.assertEqual(result[key]["status"], "completed")
            self.assertEqual(result[key]["candidate_count"], 0)

    def test_forged_content_path_rejected_when_reopening(self):
        report = self.start()
        for candidate in report["candidates"]:
            with self.subTest(format=candidate["carving"]["format"]):
                invalid = copy.deepcopy(report)
                next(c for c in invalid["candidates"] if c["id"] == candidate["id"])["original_path"] = "/forged/name"
                path = self.root / "scan" / "session.json"
                path.write_text(json.dumps(invalid), encoding="utf-8")
                with self.assertRaises(RecoveryError):
                    preview(path.parent, candidate["id"], self.backend)

    def test_live_volume_is_rejected_before_device_lookup_for_all_content_options(self):
        for index, options in enumerate((dict(deep_png=True), dict(deep_jpeg=True),
                                        dict(deep_office=True), dict(deep_jpeg=True, reassemble_jpeg=True))):
            output = self.root / f"live-{index}"
            with self.subTest(options=options), patch("recovery_core.service.volume_identity", side_effect=AssertionError("device lookup")):
                with self.assertRaisesRegex(RecoveryError, "仅支持镜像"):
                    scan(VolumeSource("E:"), output, backend=self.backend, **options)
                self.assertFalse(output.exists())
