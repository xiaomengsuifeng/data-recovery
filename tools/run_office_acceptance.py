"""Exercise contiguous DOCX/XLSX carving using externally generated originals.

This is a synthetic free-space injection experiment, not a real deletion test.
Only a NEW copy of a supplied synthetic raw image is modified. The current
allocation bitmap selects a zero-filled free range. Original files and hashes
are used for independent validation only, never passed to the recovery engine.
Requires existing project dependencies; original generation tools are external.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import sys
import time
from xml.etree import ElementTree
import zipfile

if "--installed-runtime" not in sys.argv:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def original_text_samples(path: Path, kind: str) -> list[str]:
    """Read a few independent text references with only standard ZIP/XML APIs."""
    with zipfile.ZipFile(path) as archive:
        if kind == "docx":
            names = ["word/document.xml"]
        else:
            names = (["xl/sharedStrings.xml"] if "xl/sharedStrings.xml" in archive.namelist() else [])
            names += sorted(name for name in archive.namelist()
                            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"))[:1]
        samples = []
        for name in names:
            info = archive.getinfo(name)
            if info.file_size > 2 * 1024 * 1024:
                raise ValueError("Independent original XML exceeds the preview acceptance limit")
            raw = archive.read(name)
            if b"\0" in raw or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
                raise ValueError("Independent original has unsupported XML declarations")
            root = ElementTree.fromstring(raw)
            for element in root.iter():
                if element.tag.rsplit("}", 1)[-1] == "t" and element.text and element.text.strip():
                    samples.append(element.text.strip())
        return samples[:4]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docx", type=Path, required=True, help="Independent DOCX original")
    parser.add_argument("--xlsx", type=Path, required=True, help="Independent XLSX original")
    parser.add_argument("--image", type=Path, required=True, help="Frozen synthetic raw image; opened read-only")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    parser.add_argument("--tsk-bin", type=Path, required=True)
    parser.add_argument("--installed-runtime", action="store_true")
    args = parser.parse_args()
    os.environ["QT_QPA_PLATFORM"] = "windows"

    from PySide6.QtWidgets import QApplication
    import recovery_core
    import recovery_core.office
    import recovery_core.ooxml
    import recovery_desktop
    from recovery_core.carving import allocation_bitmap, free_runs, geometry
    from recovery_core.common import RecoveryError, new_directory, read_json, regular_file, sha256_file, write_json
    from recovery_core.control import OperationCancelled, TaskControl, task_scope
    from recovery_core.service import resume_scan, scan
    from recovery_core.tsk import Tsk
    from recovery_core.verification import verify
    from recovery_desktop.app import RecoveryWindow, STYLE

    def require(condition: bool, message: str) -> None:
        if not condition:
            raise RecoveryError(message)

    source = regular_file(args.image)
    require(source.suffix.lower() in (".img", ".raw", ".dd"), "Only synthetic raw image files are accepted")
    originals = []
    for kind, supplied in (("docx", args.docx), ("xlsx", args.xlsx)):
        path = regular_file(supplied)
        require(path.suffix.lower() == "." + kind, f"Expected a {kind.upper()} original")
        require(0 < path.stat().st_size <= 32 * 1024 * 1024, "Original must fit the 32 MiB preview limit")
        data = path.read_bytes()
        samples = original_text_samples(path, kind)
        require(bool(samples), "Original must contain nonempty text to validate passive previews")
        originals.append(dict(format=kind, path=path, data=data, size=len(data),
                              sha256=hashlib.sha256(data).hexdigest(), text_samples=samples))
    directory = new_directory(args.output)
    source_digest = sha256_file(source)
    result = dict(schema_version=1, status="running", scope="synthetic_contiguous_ooxml_on_real_filesystem",
                  real_deletion_test=False, physical_media_tested=False,
                  core_module=recovery_core.__file__, desktop_module=recovery_desktop.__file__,
                  office_module=recovery_core.office.__file__, ooxml_module=recovery_core.ooxml.__file__,
                  python_executable=sys.executable,
                  version=recovery_core.__version__, source_image=str(source), source_sha256_before=source_digest,
                  originals=[{key: str(value) if isinstance(value, Path) else value
                              for key, value in original.items() if key != "data"} for original in originals])
    app = None
    window = None
    errors = []

    def wait() -> None:
        deadline = time.monotonic() + 180
        while window.worker is not None:
            app.processEvents()
            time.sleep(.01)
            require(time.monotonic() <= deadline, "Office desktop acceptance timed out")
        app.processEvents()
        require(not errors, "; ".join(errors))

    try:
        backend = Tsk(args.tsk_bin)
        result["backend"] = backend.versions
        volume = geometry(source, args.offset, 512)
        bitmap = allocation_bitmap(source, args.offset, 512, volume, backend)
        spacing = volume.cluster_size
        needed = sum(((original["size"] + 31 + spacing - 1) // spacing + 1) * spacing for original in originals)
        start = None
        with source.open("rb") as stream:
            for first, end in free_runs(bitmap, volume):
                position = first + 256 * spacing
                if position + needed <= end:
                    stream.seek(position)
                    if stream.read(needed) == bytes(needed):
                        start = position
                        break
        require(start is not None, "No sufficiently large zero-filled free range in the supplied fixture")
        image = directory / "office-injected.img"
        with source.open("rb") as stream, image.open("xb") as output:
            shutil.copyfileobj(stream, output)
        placements = []
        with image.open("r+b") as output:
            position = start
            for original in originals:
                # Non-cluster-aligned starts exercise byte-level signature search.
                address = position + 17
                output.seek(address)
                output.write(original["data"])
                placements.append(dict(format=original["format"], start=address, size=original["size"],
                                       sha256=original["sha256"]))
                position += ((original["size"] + 31 + spacing - 1) // spacing + 1) * spacing
        injected_digest = sha256_file(image)
        result.update(injected_image=str(image), injected_sha256_before=injected_digest, placements=placements,
                      current_allocation_bitmap_used=True, placement_bytes_previously_zero=True)

        original_metadata = scan(source, directory / "source-metadata", backend=backend, offset=args.offset)
        baseline = scan(image, directory / "office-disabled", backend=backend, offset=args.offset, deep_office=False)
        require(baseline["candidates"] == original_metadata["candidates"],
                "Injected free-space bytes unexpectedly changed metadata candidates")
        require(not any(candidate.get("recovery_method") == "office_carving" for candidate in baseline["candidates"]),
                "Office candidates appeared while deep Office scanning was disabled")
        result.update(disabled_office_candidate_count=0, metadata_candidates_unchanged=True,
                      baseline_candidate_count=len(baseline["candidates"]))

        control = TaskControl()
        office_blocks_started = 0

        def cancel_after_first_block(event):
            nonlocal office_blocks_started
            if event["phase"] == "office" and event["total"] > 0:
                office_blocks_started += 1
                if office_blocks_started == 2:
                    control.cancelled.set()

        # Free space may begin well beyond 1 MiB (as on the NTFS fixture).
        # Pause at the second block event so the first partial is durable.
        control.progress = cancel_after_first_block
        session = directory / "office-scan"
        try:
            with task_scope(control):
                scan(image, session, backend=backend, offset=args.offset, deep_office=True)
        except OperationCancelled:
            pass
        else:
            raise RecoveryError("Office scan did not interrupt at the requested block boundary")
        saved = read_json(session / "scan-progress.json")
        require(saved["status"] == "paused" and "result" in saved["stages"]["metadata"],
                "Office scan did not preserve a durable completed metadata stage")
        require("partial" in saved["stages"].get("office", {}),
                "Office scan did not preserve its block checkpoint")
        result["paused_office_cursor"] = saved["stages"]["office"]["partial"]["cursor"]

        def repeated_metadata(*_args):
            raise RecoveryError("Office resume unexpectedly rescanned completed metadata")

        backend.scan = repeated_metadata
        report = resume_scan(session, backend=backend)
        matches = [candidate for candidate in report["candidates"] if candidate.get("recovery_method") == "office_carving"]
        require(len(matches) == 2, "Expected exactly two independently injected Office candidates")
        require({candidate["carving"]["format"] for candidate in matches} == {"docx", "xlsx"},
                "Office candidate formats did not match DOCX and XLSX")
        for candidate in matches:
            original = next(original for original in originals if original["format"] == candidate["carving"]["format"])
            require(candidate["carving"]["sha256"] == original["sha256"] and candidate["size"] == original["size"],
                    "Office carving differs from the external independent original")
            require(candidate["original_path"] is None, "Content carving must not invent an original name or directory")
        result.update(office_candidate_count=len(matches), scan_cancel_resume=True, completed_metadata_reused=True,
                      candidates=[{key: candidate[key] for key in ("id", "observed_path", "original_path", "recovery_method", "carving")}
                                  for candidate in matches])

        app = QApplication([])
        app.setStyle("Fusion")
        app.setStyleSheet(STYLE)
        require(app.platformName() == "windows", "Office acceptance did not use the native Windows Qt platform")
        result["qt_platform"] = app.platformName()
        window = RecoveryWindow(args.tsk_bin)
        window.show_error = errors.append
        window.workspace.setText(str(directory))
        window.show()
        window.resume_progress(session / "scan-progress.json")
        wait()
        previews = []
        for candidate in matches:
            kind = candidate["carving"]["format"]
            original = next(original for original in originals if original["format"] == kind)
            window.search.setText(candidate["observed_path"])
            app.processEvents()
            require(window.proxy.rowCount() == 1, "Office preview search did not select exactly one candidate")
            window.table.setCurrentIndex(window.proxy.index(0, 1))
            window.request_preview()
            wait()
            content = window.preview_text.toPlainText()
            require(all(sample in content for sample in original["text_samples"]),
                    f"{kind.upper()} native preview did not contain independent original text")
            require("原名" in window.preview_note.text() and "未知" in window.preview_note.text(),
                    "Office preview did not disclose unknown original naming")
            window.grab().save(str(directory / f"01-{kind}-preview.png"))
            previews.append(dict(format=kind, independent_text_verified=True, note=window.preview_note.text()))
        window.export_to(directory, [candidate["id"] for candidate in matches])
        wait()
        reference = directory / "reference.manifest.json"
        write_json(reference, {"schema_version": 1, "files": [dict(original_path="Z:\\Independent\\" + original["path"].name,
                    size=original["size"], sha256=original["sha256"]) for original in originals]})
        verification = verify(window.last_output, reference)
        write_json(directory / "verification.json", verification)
        require(verification["exact_content_matches"] == 2 and verification["correct_paths"] == 0,
                "Office content or unknown-path accounting is incorrect")
        window.grab().save(str(directory / "02-office-export.png"))
        result.update(status="passed", exact_content_matches=2, correct_paths=0,
                      desktop_preview_export=True, previews=previews, recovered=str(window.last_output))
    except BaseException as exc:
        result.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        if window is not None:
            if window.worker is not None:
                window.cancel_task()
                deadline = time.monotonic() + 35
                while window.worker is not None and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(.01)
                if window.worker is not None:
                    result.update(status="failed", error="Office desktop worker did not finish cancellation")
            window.close()
            app.processEvents()
        result["source_sha256_after"] = sha256_file(source)
        result["source_unchanged"] = result["source_sha256_after"] == source_digest
        result["originals_unchanged"] = all(sha256_file(original["path"]) == original["sha256"] for original in originals)
        if "injected_sha256_before" in result:
            result["injected_sha256_after"] = sha256_file(Path(result["injected_image"]))
            result["injected_image_unchanged_during_scan"] = result["injected_sha256_after"] == result["injected_sha256_before"]
        for key in ("source_unchanged", "originals_unchanged", "injected_image_unchanged_during_scan"):
            if result.get(key) is False:
                result.update(status="failed", error=f"Acceptance source invariant failed: {key}")
        write_json(directory / "office-acceptance.json", result)
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
