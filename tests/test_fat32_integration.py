"""Portable FAT32 service regression; the real TSK gate is a separate tool.

The mocked body and inode-to-data mapping below were independently observed
with TSK 4.15.0 on fat32_fixture. Tests never require a downloaded binary.
"""
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from fat32_fixture import create_fixture, DATA_SECTOR, FAT_SECTORS, RESERVED_SECTORS, TOTAL_SECTORS
from recovery_core.common import RecoveryError
from recovery_core.control import checkpoint, OperationCancelled, TaskControl, task_scope
from recovery_core.filesystems import fat32_geometry, identify
from recovery_core.partitions import inspect_image
from recovery_core.preview import preview
from recovery_core.service import recover, resume_scan, scan
from recovery_core.tsk import Tsk


def body(name, inode, size, mode="r/rrwxrwxrwx", deleted=True):
    return f"0|/Samples/{name}{' (deleted)' if deleted else ''}|{inode}|{mode}|0|0|{size}|1|2|0|4\n"


ROOT_BODY = (body("retained-chain.txt", 21, 900) + body("cleared-contiguous.txt", 24, 900)
             + body("中文长文件名-验证.txt", 27, 29) + body("_HORT.TXT", 28, 43)
             + body("empty.txt", 30, 0) + body("deleted-folder", 33, 512, "d/drwxrwxrwx")
             + body("deleted-folder/report.txt", 38, 29)
             + body("fragmented-cleared.bin", 52, 900) + body("reused-data.bin", 55, 230))


class Fat32IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        create_fixture(self.root / "fixture")
        self.image = self.root / "fixture" / "fat32.img"
        self.backend = Tsk.__new__(Tsk)
        self.backend.versions = {"fls": "synthetic-4.15", "icat": "synthetic-4.15"}
        self.backend.executables = {"fls": "mock-fls", "icat": "mock-icat"}
        self.backend.exfat_directory_only = False
        self.backend.timeout = 3
        self.calls = []
        self.mock = patch("recovery_core.tsk.run_bounded", side_effect=self.run_bounded)
        self.mock.start()
        self.encoding = patch("recovery_core.tsk._output_encoding", return_value="utf-8")
        self.encoding.start()

    def tearDown(self):
        self.encoding.stop()
        self.mock.stop()
        self.tmp.cleanup()

    def run_bounded(self, command, stream, *, limit, timeout):
        checkpoint()
        self.calls.append(command)
        self.assertEqual(command[command.index("-f") + 1], "fat32")
        self.assertEqual(timeout, 3)
        if command[0] == "mock-fls":
            text = ROOT_BODY if "-r" in command else body("deleted-folder/report.txt", 38, 29)
            stream.write(text.encode("utf-8"))
        else:
            self.assertIn("-r", command)
            cluster, amount = {"21": (10, 512), "24": (20, 900), "27": (30, 29),
                               "28": (31, 43), "30": (0, 0), "38": (40, 29),
                               "52": (50, 900), "55": (60, 230)}[command[-1]]
            self.assertLessEqual(amount, limit)
            offset = int(command[command.index("-o") + 1])
            with Path(command[-2]).open("rb") as source:
                source.seek((offset + DATA_SECTOR + max(0, cluster - 2)) * 512)
                stream.write(source.read(amount))

    def test_fixture_geometry_mirror_fat_and_independent_original_bytes(self):
        with self.image.open("rb") as source:
            boot = source.read(512)
            source.seek(6 * 512)
            self.assertEqual(source.read(512), boot)
            self.assertEqual(struct.unpack_from("<H", boot, 11)[0], 512)
            self.assertEqual(struct.unpack_from("<I", boot, 32)[0], TOTAL_SECTORS)
            source.seek(RESERVED_SECTORS * 512)
            fat = source.read(FAT_SECTORS * 512)
            self.assertEqual(source.read(FAT_SECTORS * 512), fat)
            self.assertEqual(struct.unpack_from("<I", fat, 10 * 4)[0], 14)
            self.assertEqual(struct.unpack_from("<I", fat, 20 * 4)[0], 0)
            source.seek((DATA_SECTOR + 8) * 512)
            head = source.read(512)
            source.seek((DATA_SECTOR + 12) * 512)
            tail = source.read(388)
        original = self.root / "fixture" / "originals" / "Samples" / "retained-chain.txt"
        self.assertEqual(head + tail, original.read_bytes())
        self.assertEqual(identify(self.image, 0, 512), "fat32")
        self.assertEqual(fat32_geometry(self.image, 0, 512).cluster_count, 65536)

    def test_fixture_refuses_existing_output_and_invalid_parameters(self):
        marker = self.root / "fixture" / "keep.txt"
        marker.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            create_fixture(self.root / "fixture")
        self.assertEqual(marker.read_bytes(), b"keep")
        for kwargs in ({"offset": -1}, {"offset": True}, {"active_fat": True}, {"active_fat": 2}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                create_fixture(self.root / "invalid", **kwargs)
        self.assertFalse((self.root / "invalid").exists())

    def test_scan_preview_export_preserve_partial_and_unverified_results(self):
        with self.image.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        session = self.root / "scan"
        report = scan(self.image, session, backend=self.backend)
        self.assertEqual(report["filesystem"], "fat32")
        self.assertEqual(report["candidate_count"], 8)
        self.assertTrue(report["metadata_traversal"]["complete"])
        self.assertTrue(all(c["recovery_method"] == "fat32_metadata" for c in report["candidates"]))
        by_name = {c["observed_path"]: c for c in report["candidates"]}
        self.assertNotIn("/Samples/active.txt", by_name)
        short = by_name["/Samples/_HORT.TXT"]
        self.assertIsNone(short["original_path"])
        self.assertEqual(short["path_evidence"], "fat32_name_incomplete")
        chinese = by_name["/Samples/中文长文件名-验证.txt"]
        displayed = preview(session, chinese["id"], self.backend)
        self.assertIn("独立 FAT32 中文原件", displayed["text"])
        self.assertEqual(preview(session, by_name["/Samples/empty.txt"]["id"], self.backend)["size"], 0)
        output = self.root / "export"
        recovered = recover(session, output, backend=self.backend)
        results = {r["observed_path"]: r for r in recovered["results"]}
        partial = results["/Samples/retained-chain.txt"]
        self.assertEqual((partial["status"], partial["actual_size"]), ("partial", 512))
        # Truth is consulted only after the engine has scanned/exported all candidates.
        manifest = json.loads((self.root / "fixture" / "manifest.json").read_text(encoding="utf-8"))
        for target in manifest["files"]:
            if not target["deleted"]:
                continue
            name = target["original_path"].replace("SHORT.TXT", "_HORT.TXT")
            result = results[name]
            actual = (output / result["saved_path"]).read_bytes()
            matches = hashlib.sha256(actual).hexdigest() == target["sha256"]
            # This mock intentionally models the old icat-only extraction path.
            retained = name.endswith("/retained-chain.txt")
            self.assertEqual(matches, target["expectation"] == "match" and not retained, name)
            if not retained:
                self.assertEqual(result["status"], "exported_unverified")
        with self.image.open("rb") as source:
            self.assertEqual(hashlib.file_digest(source, "sha256").hexdigest(), digest)

    def test_cancelled_directory_stage_resumes_without_repeating_root(self):
        control = TaskControl()
        control.progress = lambda event: control.cancelled.set() if event["phase"] == "directories" else None
        session = self.root / "resume"
        with task_scope(control), self.assertRaises(OperationCancelled):
            scan(self.image, session, backend=self.backend)
        self.assertFalse((session / "session.json").exists())
        result = resume_scan(session, backend=self.backend)
        self.assertEqual(result["candidate_count"], 8)
        self.assertTrue(result["metadata_traversal"]["complete"])
        self.assertEqual(sum(c[0] == "mock-fls" and "-r" in c for c in self.calls), 1)
        count = len(self.calls)
        self.assertEqual(resume_scan(session, backend=self.backend), result)
        self.assertEqual(len(self.calls), count)

    def test_mbr_offset_and_active_first_fat_use_same_candidates(self):
        create_fixture(self.root / "offset", offset=128, active_fat=0)
        image = self.root / "offset" / "fat32.img"
        partitions = inspect_image(image)
        self.assertEqual((partitions[0]["filesystem"], partitions[0]["offset"]), ("fat32", 128))
        report = scan(image, self.root / "offset-scan", backend=self.backend, offset=128)
        self.assertEqual(report["candidate_count"], 8)
        self.assertEqual(fat32_geometry(image, 128, 512).origin, 128 * 512)

    def test_nonfirst_active_fat_requires_enhanced_helper_before_output(self):
        create_fixture(self.root / "active-one", active_fat=1)
        with self.assertRaisesRegex(RecoveryError, "活动 FAT"):
            scan(self.root / "active-one" / "fat32.img", self.root / "rejected", backend=self.backend)
        self.assertFalse((self.root / "rejected").exists())
        self.assertFalse(self.calls)

    def test_fat32_log_option_rejected_before_backend_and_output(self):
        with self.assertRaisesRegex(RecoveryError, "仅支持 NTFS"):
            scan(self.image, self.root / "unsupported", backend=self.backend, deep_log=True)
        self.assertFalse((self.root / "unsupported").exists())
        self.assertFalse(self.calls)

    def test_content_scans_preserve_metadata_without_false_positive_candidates(self):
        report = scan(self.image, self.root / "deep", backend=self.backend,
                      deep_png=True, deep_jpeg=True, reassemble_jpeg=True, deep_office=True)
        self.assertEqual(report["candidate_count"], 8)
        for key in ("carving", "jpeg", "office"):
            self.assertEqual(report[key]["candidate_count"], 0)
            self.assertEqual(report[key]["scope"], "fat32_unallocated_clusters")

    def test_resume_rejects_fat32_log_option_without_changing_checkpoint(self):
        control = TaskControl()
        control.progress = lambda event: control.cancelled.set() if event["phase"] == "directories" else None
        session = self.root / "bad-resume"
        with task_scope(control), self.assertRaises(OperationCancelled):
            scan(self.image, session, backend=self.backend)
        path = session / "scan-progress.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        calls = len(self.calls)
        state["options"]["deep_log"] = True
        saved = json.dumps(state, ensure_ascii=False).encode("utf-8")
        path.write_bytes(saved)
        with self.assertRaisesRegex(RecoveryError, "仅支持 NTFS"):
            resume_scan(session, backend=self.backend)
        self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(len(self.calls), calls)
        self.assertFalse((session / "session.json").exists())
