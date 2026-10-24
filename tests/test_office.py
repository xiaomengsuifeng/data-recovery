import copy
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from recovery_core import office
from recovery_core.common import RecoveryError, read_json, write_json
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.journal import atomic_json
from recovery_core.preview import preview
from recovery_core.service import scan, resume_scan, recover, _validate_candidates
from recovery_core.verification import verify
from recovery_core.windows import VolumeSource
from test_carving import BitmapBackend, make_image
from test_exfat import make_exfat


def document(kind="docx", text="独立文档内容", *, compression=zipfile.ZIP_DEFLATED):
    content_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
    relationship_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    office_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
    if kind == "docx":
        main = "word/document.xml"
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
        body = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f'<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
    else:
        main = "xl/workbook.xml"
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
        body = ('<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                f'xmlns:r="{office_rel[:-1]}"><sheets><sheet name="内容" sheetId="1" r:id="r1"/></sheets></workbook>')
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=compression) as archive:
        archive.writestr("[Content_Types].xml", f'<Types xmlns="{content_ns}">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                         '<Default Extension="xml" ContentType="application/xml"/>'
                         f'<Override PartName="/{main}" ContentType="{mime}"/>'
                         + ('<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' if kind == "xlsx" else '')
                         + '</Types>')
        archive.writestr("_rels/.rels", f'<Relationships xmlns="{relationship_ns}">'
                         f'<Relationship Id="r1" Type="{office_rel}officeDocument" Target="{main}"/></Relationships>')
        archive.writestr(main, body)
        if kind == "xlsx":
            archive.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{relationship_ns}">'
                             f'<Relationship Id="r1" Type="{office_rel}worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            archive.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                             f'<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>{text}</t></is></c></row></sheetData></worksheet>')
    return stream.getvalue()


class OfficePipelineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.payloads = [document(), document("xlsx")]
        self.image = make_image(self.root / "source.img", [(1023, self.payloads[0]), (8191, self.payloads[1])])
        self.backend = BitmapBackend()
        self.session = self.root / "scan"

    def start(self, **kwargs):
        return scan(self.image, self.session, backend=self.backend, offset=3, deep_office=True, **kwargs)

    def test_two_formats_scan_preview_export_and_independent_digest_verification(self):
        before = self.image.read_bytes()
        with patch.object(office, "SCAN_BLOCK", 512):
            report = self.start()
        self.assertEqual(report["office"]["candidate_count"], 2)
        self.assertEqual(report["office"]["signature_checks"], 2)
        self.assertEqual(report["office"]["scanned_bytes"], 63 * 512)
        for item in report["candidates"]:
            self.assertIsNone(item["original_path"])
            self.assertEqual(item["recovery_method"], "office_carving")
            displayed = preview(self.session, item["id"], self.backend)
            self.assertIn("独立文档内容", displayed["text"])
            self.assertIn("原名与目录未知", displayed["note"])
            self.assertIn("CRC", displayed["note"])
        _validate_candidates(read_json(self.session / "session.json")["candidates"])
        out = self.root / "export"
        result = recover(self.session, out, backend=self.backend)
        self.assertEqual(result["source_verification"], "unchanged")
        for entry, original in zip(result["results"], self.payloads):
            self.assertEqual(entry["status"], "exported_unverified")
            self.assertEqual((out / entry["saved_path"]).read_bytes(), original)
        reference = self.root / "reference.json"
        write_json(reference, {"schema_version": 1, "files": [
            {"original_path": "/lost/name." + kind, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for kind, data in zip(("docx", "xlsx"), self.payloads)]})
        verification = verify(out, reference)
        self.assertEqual(verification["exact_content_matches"], 2)
        self.assertEqual(verification["correct_paths"], 0)
        self.assertEqual(verification["correct_filenames"], 0)
        self.assertEqual(self.image.read_bytes(), before)

    def test_opt_in_only_and_live_volume_refused_before_any_device_access(self):
        result = scan(self.image, self.session, backend=self.backend, offset=3)
        self.assertEqual(result["candidates"], [])
        self.assertIsNone(result["office"])
        self.assertEqual(self.backend.bitmap_reads, 0)
        with patch("recovery_core.service.volume_identity") as identity, self.assertRaises(RecoveryError):
            scan(VolumeSource("Z:"), self.root / "live", backend=self.backend, deep_office=True)
        identity.assert_not_called()
        self.assertFalse((self.root / "live").exists())

    def test_exfat_heap_origin_and_partition_offset(self):
        make_exfat(self.image, offset=5)
        with self.image.open("r+b") as stream:
            stream.seek((5 + 36) * 512 + 7)
            stream.write(self.payloads[0])
        result = scan(self.image, self.session, backend=self.backend, offset=5, deep_office=True)
        item, = result["candidates"]
        self.assertEqual(item["carving"]["image_offset"], (5 + 36) * 512 + 7)
        self.assertEqual(result["office"]["scope"], "exfat_unallocated_clusters")

    def test_empty_allocated_and_fragmented_ranges_do_not_yield_documents(self):
        for case in ("empty", "allocated", "fragmented"):
            with self.subTest(case=case):
                make_image(self.image, [] if case == "empty" else [(2 * 512, self.payloads[0])])
                self.backend.bitmap = b"\xff" * 8 if case == "allocated" else b"\x09" + bytes(7)
                candidates, _ = office.scan_office(self.image, 3, 512, backend=self.backend, max_candidates=10)
                self.assertEqual(candidates, [])

    def test_false_signature_does_not_hide_later_document(self):
        make_image(self.image, [(512, b"PK\x03\x04" + bytes(90)), (2048, self.payloads[0])])
        item, = self.start()["candidates"]
        self.assertEqual(item["carving"]["image_offset"], 3 * 512 + 2048)

    def test_partition_boundary_cannot_complete_a_truncated_document(self):
        make_image(self.image, [(64 * 512 - 100, self.payloads[0])])
        self.assertEqual(self.start()["candidates"], [])

    def test_candidate_signature_and_parser_budgets_fail_without_final_session(self):
        for case in ("candidate", "signature", "budget"):
            self.session = self.root / case
            context = patch.object(office, "MAX_SIGNATURE_CHECKS", 1) if case == "signature" else \
                patch.object(office, "inspect_office", side_effect=RecoveryError("validation budget exhausted")) if case == "budget" else \
                patch.object(office, "SCAN_BLOCK", 512)
            with context, self.subTest(case=case), self.assertRaises(RecoveryError):
                self.start(max_candidates=1 if case == "candidate" else 10)
            self.assertFalse((self.session / "session.json").exists())
            self.assertEqual(read_json(self.session / "scan-progress.json")["status"], "failed")

    def test_invalid_flag_type_fails_before_output_creation(self):
        for value in (1, None, "yes", []):
            with self.subTest(value=value), self.assertRaises(RecoveryError):
                scan(self.image, self.session, backend=self.backend, offset=3, deep_office=value)
            self.assertFalse(self.session.exists())

    def interrupt(self):
        control = TaskControl()
        control.progress = lambda event: control.cancelled.set() if event["phase"] == "office" and event["completed"] >= 4096 else None
        with task_scope(control), patch.object(office, "SCAN_BLOCK", 512), self.assertRaises(OperationCancelled):
            self.start()

    def test_cancel_resume_preserves_candidates_budget_and_completed_metadata(self):
        self.interrupt()
        state = read_json(self.session / "scan-progress.json")
        self.assertEqual(state["status"], "paused")
        self.assertEqual(len(state["stages"]["office"]["partial"]["candidates"]), 1)
        with patch.object(self.backend, "scan", side_effect=AssertionError("metadata repeated")):
            result = resume_scan(self.session, backend=self.backend)
            self.assertEqual(result["candidate_count"], 2)
            self.assertEqual(result["office"]["signature_checks"], 2)
            self.assertEqual(resume_scan(self.session, backend=self.backend), result)

    def test_legacy_checkpoint_without_office_option_remains_resumable(self):
        from recovery_core import carving
        with patch.object(carving, "scan_png", side_effect=OperationCancelled()), self.assertRaises(OperationCancelled):
            scan(self.image, self.session, backend=self.backend, offset=3, deep_png=True)
        state = read_json(self.session / "scan-progress.json")
        state["options"].pop("deep_office")
        atomic_json(self.session / "scan-progress.json", state)
        with patch.object(office, "scan_office", side_effect=AssertionError("new option must default off")):
            self.assertEqual(resume_scan(self.session, backend=self.backend)["candidates"], [])

    def test_office_stage_cannot_be_resumed_when_option_was_disabled(self):
        self.interrupt()
        state = read_json(self.session / "scan-progress.json")
        state["options"]["deep_office"] = False
        atomic_json(self.session / "scan-progress.json", state)
        with self.assertRaises(RecoveryError):
            resume_scan(self.session, backend=self.backend)

    def test_corrupted_partial_checkpoint_is_rejected(self):
        self.interrupt()
        state = read_json(self.session / "scan-progress.json")
        saved = state["stages"]["office"]["partial"]
        changes = [("cursor", True), ("cursor", -1), ("accepted_end", 1 << 40), ("attempts", -1),
                   ("budget", -1), ("budget", 1 << 63), ("scanned_bytes", -1), ("candidates", None),
                   ("candidates", [saved["candidates"][0]] * 2)]
        for field, value in changes:
            broken = copy.deepcopy(saved)
            broken[field] = value
            with self.subTest(field=field, value=value), patch.object(office, "partial", return_value=broken), self.assertRaises(RecoveryError):
                office.scan_office(self.image, 3, 512, backend=self.backend, max_candidates=10)
        for value in ([], {}, {"unexpected": 1}):
            with patch.object(office, "partial", return_value=value), self.assertRaises(RecoveryError):
                office.scan_office(self.image, 3, 512, backend=self.backend, max_candidates=10)

    def test_source_change_blocks_resume(self):
        self.interrupt()
        with self.image.open("r+b") as stream:
            stream.seek(-1, 2)
            stream.write(b"x")
        with self.assertRaises(RecoveryError):
            resume_scan(self.session, backend=self.backend)
        self.assertFalse((self.session / "session.json").exists())

    def test_source_change_blocks_export_before_creating_destination(self):
        self.start()
        with self.image.open("r+b") as stream:
            stream.seek(-1, 2)
            stream.write(b"x")
        destination = self.root / "export"
        with self.assertRaises(RecoveryError):
            recover(self.session, destination, backend=self.backend)
        self.assertFalse(destination.exists())

    def test_candidate_forgery_cannot_claim_original_path_or_change_format(self):
        item = self.start()["candidates"][0]
        for field, value in (("original_path", "/fake.docx"), ("inode", "3-128-1"), ("size", True),
                             ("observed_path", "/fake.docx"), ("path_evidence", "metadata")):
            forged = copy.deepcopy(item)
            forged[field] = value
            with self.subTest(field=field), self.assertRaises(RecoveryError):
                _validate_candidates([forged])
        for field, value in (("format", "zip"), ("image_offset", -1), ("sha256", "0"),
                             ("allocation", "allocated"), ("validation", "signature_only")):
            forged = copy.deepcopy(item)
            forged["carving"][field] = value
            with self.subTest(field=field), self.assertRaises(RecoveryError):
                office.validate_candidate(forged)

    def test_export_rechecks_allocation_and_document_digest_before_writing(self):
        item = self.start()["candidates"][0]
        for case in ("allocated", "digest", "format", "invalid"):
            with self.subTest(case=case):
                candidate = copy.deepcopy(item)
                self.backend.bitmap = b"\xff" * 8 if case == "allocated" else b"\x01" + bytes(7)
                if case == "digest":
                    candidate["carving"]["sha256"] = "0" * 64
                elif case == "format":
                    candidate["carving"]["format"] = "xlsx"
                    candidate["observed_path"] = office.observed_path(candidate["carving"]["image_offset"], "xlsx")
                elif case == "invalid":
                    with self.image.open("r+b") as stream:
                        stream.seek(candidate["carving"]["image_offset"])
                        stream.write(b"BROKEN")
                output = io.BytesIO()
                with self.assertRaises(RecoveryError):
                    office.extract_office(self.image, 3, 512, candidate, output, backend=self.backend)
                self.assertEqual(output.getvalue(), b"")

    def test_short_output_write_does_not_claim_success(self):
        candidate = self.start()["candidates"][0]
        class ShortOutput:
            def write(self, data):
                return len(data) - 1
        with self.assertRaisesRegex(RecoveryError, "Short write"):
            office.extract_office(self.image, 3, 512, candidate, ShortOutput(), backend=self.backend)

    def test_changed_bytes_between_validation_and_copy_are_detected(self):
        candidate = self.start()["candidates"][0]
        inspect = office.inspect_office
        def change_after_validation(*args, **kwargs):
            result = inspect(*args, **kwargs)
            with self.image.open("r+b") as writer:
                writer.seek(candidate["carving"]["image_offset"] + 100)
                writer.write(b"changed")
            # Discard read-ahead: this fault must alter the bytes actually
            # copied, rather than letting the reader return its valid cache.
            args[0].seek(0, 2)
            return result
        with patch.object(office, "inspect_office", side_effect=change_after_validation), \
                self.assertRaisesRegex(RecoveryError, "changed during extraction"):
            office.extract_office(self.image, 3, 512, candidate, io.BytesIO(), backend=self.backend)

    def test_cancelled_export_records_partial_not_verified_content(self):
        report = self.start()
        control = TaskControl()
        writes = 0
        from recovery_core import service
        extract = service.extract_candidate
        def cancellable_extract(image, offset, sector, candidate, output, **kwargs):
            class Output:
                def write(self, data):
                    nonlocal writes
                    count = output.write(data)
                    writes += 1
                    control.cancelled.set()
                    return count
            return extract(image, offset, sector, candidate, Output(), **kwargs)
        with task_scope(control), patch.object(office, "READ_BLOCK", 64), \
                patch.object(service, "extract_candidate", side_effect=cancellable_extract):
            result = recover(self.session, self.root / "cancelled", backend=self.backend,
                             candidate_ids=[report["candidates"][0]["id"]])
        self.assertEqual(writes, 1)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["partial_count"], 1)
        self.assertEqual(result["exported_unverified_count"], 0)
