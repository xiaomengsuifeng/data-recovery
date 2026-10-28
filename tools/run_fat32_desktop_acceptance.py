"""Exercise native Windows Qt FAT32 workflows on a new synthetic image only.

File-dialog returns select paths in the new evidence directory. The actual
window signals, worker threads, TSK, preview, export and session loading run
unchanged. No physical device or installed package is modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import traceback
from unittest.mock import patch

# This sibling also configures the fixture path for embedded Python, whose
# isolated ._pth does not automatically include the validation directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_fat32_acceptance import FAT32_CAPABILITY, runtime_evidence, sources


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New evidence directory")
    parser.add_argument("--tsk-bin", type=Path, required=True)
    parser.add_argument("--installed-runtime", action="store_true",
                        help="Require Python, Qt, recovery modules, fixture and TSK from this portable package")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("This acceptance requires native Windows Qt")
    os.environ["QT_QPA_PLATFORM"] = "windows"

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from fat32_fixture import create_fixture
    from recovery_desktop.app import RecoveryWindow, STYLE

    runtime = runtime_evidence(args.installed_runtime, args.tsk_bin, desktop_script=__file__)
    directory = args.output.resolve()
    directory.mkdir()
    fixture = create_fixture(directory / "fixture")
    image = directory / "fixture" / "fat32.img"
    original_hashes = {str(p.relative_to(directory)): digest(p)
                       for p in (directory / "fixture" / "originals").rglob("*") if p.is_file()}
    result = dict(status="running", scope="native_windows_qt_on_synthetic_fat32",
                  physical_media_tested=False, operating_system_deletion_tested=False,
                  runtime=runtime,
                  python_executable=sys.executable, source_image=str(image),
                  source_sha256_before=digest(image),
                  source_files=sources(desktop_script=__file__),
                  original_hashes=original_hashes, screenshots=[])
    app, window = None, None
    errors = []

    def wait():
        deadline = time.monotonic() + 180
        while window.worker is not None:
            app.processEvents()
            time.sleep(.01)
            require(time.monotonic() < deadline, "Native FAT32 worker timed out")
        app.processEvents()
        require(not errors, "; ".join(errors))

    def screenshot(name):
        app.processEvents()
        require(window.grab().save(str(directory / name)), "Could not save native window screenshot")
        result["screenshots"].append(name)

    try:
        app = QApplication([])
        app.setStyle("Fusion")
        app.setStyleSheet(STYLE)
        require(app.platformName() == "windows", "Native Windows Qt platform was not selected")
        result["qt_platform"] = app.platformName()
        window = RecoveryWindow(args.tsk_bin.resolve())
        window.show_error = errors.append
        window.workspace.setText(str(directory))
        window.show()
        # Content options now apply to FAT32 images; NTFS logs never do.
        for option in (window.deep_png, window.deep_jpeg, window.deep_office, window.deep_log,
                       window.reassemble_jpeg):
            option.setChecked(True)
        window.load_image(image)
        wait()
        require(window.partition.currentData()["filesystem"] == "fat32", "FAT32 was not selected")
        options = (window.deep_png, window.deep_jpeg, window.deep_office, window.deep_log,
                   window.reassemble_jpeg)
        require(all(option.isEnabled() for option in
                    (window.deep_png, window.deep_jpeg, window.deep_office, window.reassemble_jpeg)),
                "FAT32 image content options are disabled")
        require(not window.deep_log.isChecked() and not window.deep_log.isEnabled(),
                "FAT32 left the NTFS log option selected or enabled")
        # This runner retains the metadata-only gate; content has a separate fixture.
        for option in options:
            option.setChecked(False)
        require(window.fat32_scope_note.isVisible(), "FAT32 capability note is hidden")
        result["scan_options"] = [{"text": w.text(), "checked": w.isChecked(), "enabled": w.isEnabled()}
                                  for w in options]
        result["scope_note"] = window.fat32_scope_note.text()
        screenshot("01-fat32-home.png")

        window.scan_button.click()
        wait()
        require(window.report["filesystem"] == "fat32", "Desktop session reports the wrong filesystem")
        require(window.model.rowCount() == 8, "Expected eight deleted FAT32 candidates")
        require(window.report["metadata_traversal"]["complete"], "Metadata traversal did not complete")
        result["backend"] = window.report["backend"]
        require(result["backend"]["versions"].get("fat32-recovery") == FAT32_CAPABILITY,
                "FAT32 desktop acceptance requires helper capability " + FAT32_CAPABILITY)
        result["candidate_count"] = window.model.rowCount()
        session = window.session
        result["session"] = str(session)
        evidence_labels = []
        for row, candidate in enumerate(window.model.items):
            index = window.model.index(row, 5)
            label = window.model.data(index, Qt.ItemDataRole.DisplayRole)
            expected = "名称待核对" if candidate["original_path"] else "原名待确认"
            require(label == expected, "FAT32 naming uncertainty is absent from the candidate table")
            tooltip = window.model.data(index, Qt.ItemDataRole.ToolTipRole)
            require(all(warning in tooltip for warning in candidate["warnings"]), "FAT32 table omits candidate warnings")
            require(window.model.data(index, Qt.ItemDataRole.ForegroundRole).name() == "#9b681a",
                    "FAT32 naming evidence is not displayed as unverified")
            evidence_labels.append(dict(observed_path=candidate["observed_path"], label=label, tooltip=tooltip))
        result["candidate_evidence"] = evidence_labels
        screenshot("02-fat32-candidates.png")

        window.search.setText("中文长文件名-验证.txt")
        app.processEvents()
        require(window.proxy.rowCount() == 1, "Unicode search did not select exactly one result")
        window.table.setCurrentIndex(window.proxy.index(0, 1))
        window.preview_button.click()
        wait()
        require("独立 FAT32 中文原件。" in window.preview_text.toPlainText(), "Unicode native preview differs")
        require("FAT32" in window.preview_note.text() and "不代表" in window.preview_note.text(),
                "FAT32 preview omits the content-verification limitation")
        result["unicode_preview"] = dict(text=window.preview_text.toPlainText(), note=window.preview_note.text())
        screenshot("03-fat32-chinese-preview.png")
        short = next(c for c in window.report["candidates"] if c["observed_path"].endswith("/_HORT.TXT"))
        require(short["original_path"] is None and short["path_evidence"] == "fat32_name_incomplete",
                "Erased short-name first character was claimed as an original name")
        result["short_name_unknown"] = True

        window.search.clear()
        app.processEvents()
        window.select_visible()
        require(len(window.model.checked) == 8 and window.recover_button.isEnabled(), "Could not select all results")
        with patch("recovery_desktop.app.QFileDialog.getExistingDirectory", return_value=str(directory)):
            window.recover_button.click()
        wait()
        output = window.last_output
        recovery = json.loads((output / "recovery.json").read_text(encoding="utf-8"))
        require(recovery["status"] == "completed", "Desktop export did not complete")
        require(recovery["exported_unverified_count"] == 8 and recovery["partial_count"] == 0,
                "Expected eight complete desktop exports that remain independently unverified")
        exported = {r["observed_path"]: r for r in recovery["results"]}
        checks = []
        for target in fixture["files"]:
            if not target["deleted"]:
                require(target["original_path"] not in exported, "A live allocated file became a deleted result")
                continue
            name = target["original_path"].replace("SHORT.TXT", "_HORT.TXT")
            item = exported[name]
            actual = output / item["saved_path"]
            matches = actual.stat().st_size == target["size"] and digest(actual) == target["sha256"]
            require(matches == (target["expectation"] == "match"), "Independent content expectation differs: " + name)
            require(item["status"] == "exported_unverified", "Export was incorrectly treated as verified")
            if name.endswith("/retained-chain.txt"):
                require(matches and actual.stat().st_size == 900,
                        "Retained-chain recovery did not preserve the complete 900-byte original")
            checks.append(dict(observed_path=name, status=item["status"], actual_size=actual.stat().st_size,
                               expected_size=target["size"], expectation=target["expectation"],
                               exact_content_match=matches))
        require(len(checks) == 8 and sum(c["exact_content_match"] for c in checks) == 6
                and sum(c["expectation"] == "not_match" for c in checks) == 2,
                "Expected eight desktop candidates with six exact matches and two negative controls")
        result["export"] = dict(directory=str(output), checks=checks,
                                positive_matches=sum(c["exact_content_match"] for c in checks),
                                negative_controls=sum(c["expectation"] == "not_match" for c in checks),
                                exported_unverified_count=recovery["exported_unverified_count"],
                                partial_count=recovery["partial_count"])
        screenshot("04-fat32-export.png")

        with patch("recovery_desktop.app.QFileDialog.getOpenFileName",
                   return_value=(str(session / "session.json"), "扫描记录 (session.json)")):
            window.open_session()
        wait()
        require(window.session == session and window.model.rowCount() == 8, "Saved FAT32 session did not reopen")
        require(window.report["filesystem"] == "fat32", "Reopened session lost its filesystem")
        require(not window.model.checked, "Reopening retained stale export selections")
        result["reopened_session"] = True
        screenshot("05-fat32-reopened.png")
        result["status"] = "passed"
    except BaseException as exc:
        result.update(status="failed", error=f"{type(exc).__name__}: {exc}", traceback=traceback.format_exc())
    finally:
        if window is not None:
            if window.worker is not None:
                window.cancel_task()
                deadline = time.monotonic() + 35
                while window.worker is not None and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(.01)
                if window.worker is not None:
                    result.update(status="failed", error="Desktop worker did not finish cancellation")
            if window.worker is None:
                window.close()
                app.processEvents()
        result["source_sha256_after"] = digest(image)
        result["source_unchanged"] = result["source_sha256_before"] == result["source_sha256_after"]
        result["originals_unchanged"] = all(digest(directory / p) == expected for p, expected in original_hashes.items())
        result["source_files_unchanged"] = False
        try:
            result["runtime_after"] = runtime_evidence(args.installed_runtime, args.tsk_bin,
                                                        desktop_script=__file__)
            result["source_files_after"] = sources(desktop_script=__file__)
            result["source_files_unchanged"] = result["source_files_after"] == result["source_files"]
        except (AssertionError, OSError, ValueError) as exc:
            result.update(status="failed", runtime_error=str(exc))
        if not result["source_unchanged"] or not result["originals_unchanged"]:
            result.update(status="failed", error="Source or independent originals changed during acceptance")
        if not result["source_files_unchanged"]:
            result.update(status="failed", error="Application or acceptance source changed during acceptance")
        with (directory / "validation.json").open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps({key: result[key] for key in ("status", "source_unchanged", "originals_unchanged")}, ensure_ascii=False))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
