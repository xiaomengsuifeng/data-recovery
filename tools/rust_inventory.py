"""Freeze local image inventory and all historical/current unittest identities."""
from __future__ import annotations

import argparse
from collections import Counter
import os
from pathlib import Path
import subprocess
import sys
import unittest

from rust_baseline import HISTORY, ROOT, check, digest, inputs, load, save, snapshot

# Explicit ownership by suite. Unclassified suites must be reviewed.
GROUPS = {
    ("R1", "image-boundaries"): "fat32_partition_bounds partition_cancellation input_boundaries",
    ("R2", "sessions"): "cancellation core journal_snapshots journal_throttling metadata_journal "
                        "scan_locking scan_publication scan_resume tsk_bounds tsk_encoding tsk_session",
    ("R3", "jpeg"): "jpeg jpeg_boundaries jpeg_cancellation jpeg_memory jpeg_scan_index "
                    "jpeg_search_window jpeg_tail_capacity",
    ("R4", "acquisition"): "acquisition acquisition_boundaries acquisition_ranges live_volume_validation "
                           "volume_reformat windows_contract windows_failures windows_validation",
    ("R5", "fat"): "exfat exfat_bitmap_bounds exfat_directory_scan exfat_warning_budget fat32_allocation "
                   "fat32_bitmap_blocks fat32_boot_backup fat32_core fat32_engine fat32_extended_geometry "
                   "fat32_integration fat32_session_backend fat32_windows legacy_fat metadata_traversal",
    ("R6", "ntfs"): "ntfs_log ntfs_log_batch ntfs_log_io ntfs_log_paths ntfs_log_ranges recycle_bin",
    ("R7", "content"): "bitmap carving carving_output fat32_carving fat32_carving_evidence free_runs "
                       "office office_index ooxml ooxml_index png_fragments png_search_window",
    ("R8", "compatibility"): "cli_boundaries document_preview extended_cli fixture_validation preview_image "
                              "preview_text_boundaries preview_zip_budget recovery_failures recovery_paths "
                              "resume_boundaries verification verification_cancellation windows_output "
                              "windows_reserved_names",
    ("R9", "desktop"): "candidate_model candidate_preparation desktop_cache_release desktop_core "
                       "desktop_preview_worker desktop_responsiveness desktop_responsiveness_benchmark "
                       "desktop_result_updates desktop_scan_scope desktop_soak desktop_ui fat32_desktop "
                       "file_details image_preview_layout incremental_filter initial_filters office_ui result_proxy",
    ("R10", "device-validation"): "fat32_usb_evidence usb_fat32_evidence usb_fixture usb_recovery_validation "
                                  "windows_fixture",
    ("R11", "distribution"): "fat32_carving_packaging fat32_packaging package_acceptance release_checks "
                             "runtime_boundaries runtime_cache runtime_downloads",
}


def cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from cases(test)
        else:
            yield test


def migration():
    sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    loader = unittest.TestLoader()
    found = list(cases(loader.discover(str(ROOT / "tests"))))
    check(not loader.errors, loader.errors)
    current = {test.id(): test for test in found}
    check(len(current) == len(found), "duplicate discovered id")
    old = load(HISTORY / "source-tests/tests.json")
    packaged = load(HISTORY / "package-gate/package-tests/tests.json")
    history = {row["id"]: row for row in old["cases"]}
    check(len(history) == old["tests_run"] == 1141 and
          history.keys() == {row["id"] for row in packaged["cases"]}, "unexpected history")
    groups = {key: group for group, names in GROUPS.items() for key in names.split()}
    rows = []
    for ident in sorted(current.keys() | history.keys()):
        module, _, method = ident.split(".", 2)
        test = current.get(ident)
        stage, owner = groups[module.removeprefix("test_")]
        # These mixed suites span more than one replacement boundary.
        if module in ("test_fat32_partition_bounds", "test_input_boundaries") and "preview" in method:
            stage, owner = "R8", "compatibility"
        elif ".PassivePreviewBoundaryTests." in ident:
            stage, owner = "R8", "compatibility"
        elif module == "test_input_boundaries" and "exfat" in method:
            stage, owner = "R5", "fat"
        elif "recycle" in method:
            stage, owner = "R6", "ntfs"
        elif module == "test_core" and any(w in method for w in ("destination", "geometry", "escape")):
            stage, owner = "R1", "image-boundaries"
        target = "desktop" if owner == "desktop" else "windows" if (
            "windows" in module or owner in ("device-validation", "distribution", "acquisition")) else "portable"
        skipped = test and (getattr(test, "__unittest_skip__", False) or
                            getattr(getattr(test, method), "__unittest_skip__", False))
        rows.append({"id": ident, "behavior": method.removeprefix("test_").replace("_", " "),
                     "reference": history.get(ident, {}).get("status", "new_in_worktree"),
                     "historical_subcases": len(history.get(ident, {}).get("subtests", [])),
                     "current": "absent" if not test else "declared_skip" if skipped else "discovered",
                     "suite_scope": target, "stage": stage, "owner": owner,
                     "scenario": f"{stage}/{owner}/{ident}",
                     "basis": "preserve original assertions and parameter cases in equivalent black-box replay",
                     "status": "pending equivalence; discovery only, R0 runs separate image cases"})
    return {"discovered": len(found), "historical": len(history),
            "historical_subcases": sum(r["historical_subcases"] for r in rows),
            "stages": dict(Counter(r["stage"] for r in rows)), "cases": rows}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, encoding="utf-8").strip()


def oracles():
    """Verifier-only originals and historical fragments, never passed to inspect."""
    samples = inputs()
    reference = {}
    for kind in ("ntfs", "exfat"):
        image, manifest = samples[kind]
        folder = image.parent / "originals"
        files = {}
        for row in load(manifest)["files"]:
            name = row["relative_path"]
            p = (folder / name).resolve(strict=True)
            check(p.is_relative_to(folder) and name not in files and row["synthetic"] is True, name)
            check(p.stat().st_size == row["size"] and digest(p) == row["sha256"], name)
            files[name] = {"source": p.relative_to(ROOT).as_posix(), "bytes": row["size"],
                           "sha256": row["sha256"], "original_path": row["original_path"]}
        check(len(files) == (4 if kind == "ntfs" else 26), "missing original")
        reference[kind] = files

    folder = HISTORY / "scan-paths/ntfs-log"
    report, = folder.glob("recovered-*/recovery.json")
    data = load(report)
    path = samples["ntfs"][0].with_name("after-empty-recycle-bin.img")
    check(digest(path) == data["source"]["sha256"] and path.stat().st_size == data["source"]["size"],
          "NTFS log source changed")
    targets = []
    for r in data["results"]:
        name = r["original_path"].lstrip("/")
        original = reference["ntfs"][name]
        offset, size = r["file_offset"], r["actual_size"]
        saved = (report.parent / r["saved_path"]).resolve(strict=True)
        check(saved.is_relative_to(report.parent) and 0 <= offset < offset + size <= original["bytes"]
              and original["bytes"] == r["original_size"], name)
        content = (ROOT / original["source"]).read_bytes()
        check(digest(saved) == r["sha256"] and saved.read_bytes() == content[offset:offset+size], name)
        targets.append({"relative_path": name, "offset": offset, "bytes": size,
                        "status": r["status"], "sha256": r["sha256"]})
    check(sorted((r["offset"], r["bytes"], r["status"]) for r in targets) == [
        (0, 16800, "exported_unverified"), (0, 52673, "exported_unverified"), (4096, 11704, "partial")],
        "historical NTFS log targets changed")
    reference["ntfs_log"] = {"image": path.relative_to(ROOT).as_posix(), "sha256": data["source"]["sha256"],
                             "report": report.relative_to(ROOT).as_posix(), "targets": targets}
    return reference


def inventory():
    frozen = snapshot(inputs())
    records = []
    for path in sorted((HISTORY / "package-gate").glob("*/**/fixture/manifest.json")):
        m = load(path)
        image = (path.parent / m["image"]).resolve(strict=True)
        check(image.parent == path.parent and image.suffix == ".img", "unexpected image path")
        records.append({"id": path.parent.parent.name, "image": image.relative_to(ROOT).as_posix(),
                        "sector": m["sector_size"], "offset": m["offset"], "size": image.stat().st_size,
                        "image_sha256": digest(image), "manifest_sha256": digest(path)})
    check(len(records) == 14, "expected ten legacy and four FAT32 images")
    evidence = {}
    for pattern in ("usb-full-traversal-20261025/native-full-r2/scan-*/session.json",
                    "fat32-usb-acceptance-20261026/native-full-r6/scan-*/session.json",
                    "comprehensive-closeout-20261106-r2/scan-paths/ntfs-log/desktop-ntfs-log.json",
                    "comprehensive-closeout-20261106-r2/package-gate/desktop-soak.json",
                    "comprehensive-closeout-20261106-r2/source-tests/tests.json",
                    "comprehensive-closeout-20261106-r2/package-gate/package-tests/tests.json"):
        p, = (ROOT / "artifacts").glob(pattern)
        evidence[p.relative_to(ROOT).as_posix()] = digest(p)
    paths = git("ls-files", "-co", "--exclude-standard", "--", "src", "tests", "pyproject.toml").splitlines()
    return {"head": git("rev-parse", "HEAD"), "diff": git("diff", "--stat", "HEAD", "--", "src", "tests"),
            "untracked": git("ls-files", "-o", "--exclude-standard", "--", "src", "tests").splitlines(),
            "worktree": {p: digest(ROOT / p) for p in paths}, "fixtures": frozen, "layouts": records,
            "reports_or_replay_only": evidence}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    out = parser.parse_args().output
    out.mkdir()
    data = inventory()
    mapping = migration()
    save(out / "inventory.json", data)
    save(out / "migration.json", mapping)
    save(out / "oracles.json", oracles())
    print(len(data["layouts"]), "layouts", {k: v for k, v in mapping.items() if k != "cases"})
