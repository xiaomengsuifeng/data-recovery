"""Accept FAT32 metadata recovery against independent synthetic disk images.

No physical source or administrator access is used. This creates only a NEW
output directory. The fixture builds standard BPB/FAT/LFN bytes independently;
the recovery engine receives only image paths, never originals or expectations.
Run with the actual bundled TSK binary directory. Portable unit tests use no TSK.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
if "--installed-runtime" in sys.argv:
    # The embedded runtime supplies its own src path. Only the independent
    # fixture beside this script needs an explicit import path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
else:
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(ROOT / "tests"))

import fat32_fixture
import recovery_core
from fat32_fixture import create_fixture
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.partitions import inspect_image
from recovery_core.preview import preview
from recovery_core.service import scan, resume_scan, recover
from recovery_core.tsk import FAT32_CAPABILITY, Tsk, _output_encoding
from recovery_core.verification import verify


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def validate_installed_runtime(executable, modules, tsk_bin):
    require(Path(executable).resolve().parent == ROOT / "runtime",
            "Installed acceptance requires this package's Python runtime")
    require(tsk_bin.resolve() == ROOT / "vendor/tsk/bin",
            "Installed acceptance requires this package's TSK directory")
    for name in ("fls.exe", "icat.exe"):
        require((tsk_bin / name).resolve() == ROOT / "vendor/tsk/bin" / name,
                "Installed TSK executable escaped its package: " + name)
    roots = {"recovery_core": ROOT / "src/recovery_core",
             "recovery_desktop": ROOT / "src/recovery_desktop",
             "PySide6": ROOT / "runtime/Lib/site-packages/PySide6",
             "shiboken6": ROOT / "runtime/Lib/site-packages/shiboken6"}
    for name, path in modules.items():
        path = Path(path).resolve()
        root = roots.get(name.split(".")[0])
        if root is not None:
            valid = path.is_relative_to(root)
        else:
            valid = (name in ("fat32_fixture", "run_fat32_acceptance", "run_fat32_desktop_acceptance")
                     and path == ROOT / "validation" / (name + ".py"))
        require(valid, "Installed-runtime import escaped its packaged module directory: " + name)


def embedded_qt_evidence(modules, container):
    """Bind PySide6's virtual support modules to ZIP bytes in its bundled DLL."""
    if not modules:
        return {}
    container = Path(container).resolve()
    require(container == ROOT / "runtime/Lib/site-packages/shiboken6/shiboken6.abi3.dll",
            "Embedded Qt container escaped the package runtime")
    bootstrap = sys.modules.get("signature_bootstrap")
    chunks = getattr(bootstrap, "zipstring_sequence", None)
    importer = getattr(bootstrap, "EmbeddableZipImporter", None)
    require(isinstance(chunks, list) and chunks and all(isinstance(chunk, str) for chunk in chunks)
            and isinstance(importer, type), "Embedded Qt bootstrap is missing or invalid")
    dll_bytes = container.read_bytes()
    require(all(chunk.encode("ascii") in dll_bytes for chunk in chunks),
            "Embedded Qt ZIP chunks are absent from the packaged DLL")
    # Qt's C-generated base64 literal contains line breaks. Only whitespace is
    # removed; unexpected encoded characters still fail strict decoding.
    encoded = "".join("".join(chunks).split())
    archive_bytes = base64.b64decode(encoded, validate=True)
    result = {}
    for name, module in modules.items():
        member = module.__file__
        loader = getattr(module, "__loader__", None)
        require(isinstance(loader, importer), "Unexpected embedded Qt module loader: " + name)
        archive = getattr(loader, "zfile", None)
        require(archive is not None and hasattr(archive.fp, "getvalue")
                and archive.fp.getvalue() == archive_bytes,
                "Embedded Qt loader bytes differ from the packaged DLL: " + name)
        require(name.split(".")[0] in ("PySide6", "shiboken6")
                and isinstance(member, str) and member.startswith("shibokensupport/")
                and "\\" not in member and ".." not in PurePosixPath(member).parts
                and member in archive.namelist(), "Unexpected embedded Qt member: " + name)
        spec = getattr(module, "__spec__", None)
        require(spec is not None and spec.origin is None, "Unexpected embedded Qt module origin: " + name)
        result[name] = {"member": member, "loader": type(loader).__module__ + "." + type(loader).__name__,
                        "sha256": hashlib.sha256(archive.read(member)).hexdigest(),
                        "container": str(container), "container_sha256": hashlib.sha256(dll_bytes).hexdigest(),
                        "archive_sha256": hashlib.sha256(archive_bytes).hexdigest(), "source_verified": True}
    return result


def runtime_evidence(installed, tsk_bin, *, desktop_script=None):
    modules, virtual = {}, {}
    for name, module in tuple(sys.modules.items()):
        prefix = name.split(".")[0]
        path = getattr(module, "__file__", None)
        if prefix not in ("recovery_core", "recovery_desktop", "PySide6", "shiboken6") or not path:
            continue
        if prefix in ("PySide6", "shiboken6") and not Path(path).is_absolute():
            virtual[name] = module
        else:
            modules[name] = str(Path(path).resolve())
    modules.update(fat32_fixture=str(Path(fat32_fixture.__file__).resolve()),
                   run_fat32_acceptance=str(Path(__file__).resolve()))
    if desktop_script is not None:
        modules["run_fat32_desktop_acceptance"] = str(Path(desktop_script).resolve())
    if installed:
        validate_installed_runtime(sys.executable, modules, tsk_bin)
        embedded = embedded_qt_evidence(virtual, ROOT / "runtime/Lib/site-packages/shiboken6/shiboken6.abi3.dll")
    else:
        # A source run can use another platform's Qt build. Preserve virtual
        # member names without pretending they are files in the current folder.
        embedded = {name: {"member": module.__file__, "source_verified": False}
                    for name, module in virtual.items()}
    return dict(executable=str(Path(sys.executable).resolve()), installed_runtime=installed,
                modules=modules, embedded_qt_modules=embedded, tsk_bin=str(tsk_bin.resolve()))


def sources(*, desktop_script=None):
    # Hash the actual imported source and original generator, never repository
    # lookalikes when this tool is running from a portable package.
    paths = list(Path(recovery_core.__file__).resolve().parent.glob("*.py"))
    paths += [Path(__file__).resolve(), Path(fat32_fixture.__file__).resolve()]
    if desktop_script is not None:
        paths += list(Path(sys.modules["recovery_desktop"].__file__).resolve().parent.glob("*.py"))
        paths.append(Path(desktop_script).resolve())
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted(paths)}


def native_listing(backend, image, offset, directory, *, active_fat=None):
    command = backend.command("fls", image, offset, 512) + ["-r", "-d", "-m", "/", str(image)]
    started = time.perf_counter()
    result = subprocess.run(command, capture_output=True, timeout=backend.timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    (directory / "native-fls.stdout.bin").write_bytes(result.stdout)
    (directory / "native-fls.stderr.bin").write_bytes(result.stderr)
    text = result.stdout.decode(_output_encoding(), errors="strict")
    (directory / "native-fls.txt").write_text(text, encoding="utf-8")
    # Upstream fls is retained as a diagnostic, not as evidence that our helper
    # selects an active FAT or recovers a retained chain correctly. In particular
    # its older FAT implementation may reject or misread the active-second case.
    exit_success_required = active_fat in (None, 0)
    record = dict(command=command, returncode=result.returncode,
                  role="upstream_diagnostic", validates_enhanced_recovery=False,
                  active_fat=active_fat, exit_success_required=exit_success_required,
                  elapsed_seconds=time.perf_counter() - started,
                  stdout_sha256=hashlib.sha256(result.stdout).hexdigest(),
                  stderr=result.stderr.decode(_output_encoding(), errors="replace"))
    save(directory / "native-fls.json", record)
    if exit_success_required:
        require(result.returncode == 0, "Native TSK rejected independently generated FAT32 fixture")
    return record


def check_case(directory, backend, *, offset=0, active_fat=None, resume=False):
    directory.mkdir()
    create_fixture(directory / "fixture", offset=offset, active_fat=active_fat)
    image = directory / "fixture" / "fat32.img"
    before = digest(image)
    started = time.perf_counter()
    partitions = inspect_image(image)
    require(len(partitions) == 1 and partitions[0]["filesystem"] == "fat32"
            and partitions[0]["offset"] == offset, "FAT32 partition discovery differs")
    listing = native_listing(backend, image, offset, directory, active_fat=active_fat)
    session = directory / "scan"
    report = scan(image, session, backend=backend, offset=offset)
    require(report["filesystem"] == "fat32", "Wrong filesystem in session")
    traversal = report.get("metadata_traversal", {})
    require(traversal.get("complete") is True and traversal.get("directories_failed") == 0
            and traversal.get("directories_pending") == 0 and not traversal.get("budget_reached"),
            "Metadata traversal was incomplete")
    previews = [dict(observed_path=c["observed_path"], **preview(session, c["id"], backend))
                for c in report["candidates"]]
    save(directory / "previews.json", previews)
    exported = directory / "export"
    recovery = recover(session, exported, backend=backend)
    require(recovery["status"] == "completed", "Recovery operation did not complete")
    require(recovery["exported_unverified_count"] == 8 and recovery["partial_count"] == 0,
            "Expected eight complete exports that remain independently unverified")

    resumed = None
    if resume:
        control = TaskControl()
        control.progress = lambda event: control.cancelled.set() if event["phase"] == "directories" else None
        paused = directory / "resumable"
        try:
            with task_scope(control):
                scan(image, paused, backend=backend, offset=offset)
        except OperationCancelled:
            pass
        else:
            raise AssertionError("Directory-stage cancellation was not observed")
        require(not (paused / "session.json").exists(), "Cancelled scan published a final session")
        resumed = resume_scan(paused, backend=backend)
        require(resumed["candidates"] == report["candidates"], "Resumed candidates differ from complete scan")
        require(resumed["metadata_traversal"]["complete"], "Resume left metadata incomplete")
        require(resume_scan(paused, backend=backend) == resumed, "Completed resume is not idempotent")

    # All discovery, preview, extraction, and resume finish before accessing truth.
    manifest_path = directory / "fixture" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    candidates = {c["observed_path"]: c for c in report["candidates"]}
    results = {r["observed_path"]: r for r in recovery["results"]}
    require(len(candidates) == len(report["candidates"]), "Duplicate candidate observed paths")
    checks, targets = [], []
    for target in manifest["files"]:
        original = directory / "fixture" / "originals" / target["relative_path"]
        require(original.stat().st_size == target["size"] and digest(original) == target["sha256"],
                "Independent original differs from its fixture manifest")
        path = target["original_path"]
        observed = path.replace("/SHORT.TXT", "/_HORT.TXT")
        if target["expectation"] == "excluded":
            require(path not in candidates, "Allocated active file was returned as deleted")
            checks.append(dict(original_path=path, expectation="excluded", passed=True))
            continue
        targets.append({k: target[k] for k in ("original_path", "size", "sha256")})
        require(observed in candidates and observed in results, f"Missing deleted target: {path}")
        candidate, result = candidates[observed], results[observed]
        require(candidate["recovery_method"] == "fat32_metadata", "Wrong recovery method")
        actual = exported / result["saved_path"]
        matches = actual.stat().st_size == target["size"] and digest(actual) == target["sha256"]
        expected = target["expectation"]
        require(matches == (expected == "match"), f"Content expectation failed: {path}")
        require(result["status"] == "exported_unverified", "Export claims independently verified content")
        if path.endswith("/retained-chain.txt"):
            require(matches and result["actual_size"] == 900,
                    "Retained-chain recovery did not preserve the complete 900-byte original")
        if path.endswith("/SHORT.TXT"):
            require(candidate["original_path"] is None
                    and candidate["path_evidence"] == "fat32_name_incomplete",
                    "Deleted 8.3 first letter was falsely claimed known")
        else:
            require(candidate["original_path"] == path, "LFN or deleted-directory path changed")
        if path.endswith("中文长文件名-验证.txt"):
            shown = next(p for p in previews if p["observed_path"] == observed)
            require("独立 FAT32 中文原件" in shown["text"], "Chinese text preview failed")
        checks.append(dict(original_path=path, observed_path=observed, expectation=expected,
                           expected_size=target["size"], actual_size=result["actual_size"],
                           content_match=matches, status=result["status"], sha256=digest(actual), passed=True))
    require(len(candidates) == len(targets), "Unexpected deleted candidates were produced")
    require(len(candidates) == 8
            and sum(c.get("content_match", False) for c in checks) == 6
            and sum(t["expectation"] == "not_match" for t in manifest["files"]) == 2,
            "Expected eight candidates with six exact matches and two negative controls")
    save(directory / "verification-manifest.json", {"schema_version": 1, "files": targets})
    verification = verify(exported, directory / "verification-manifest.json")
    save(directory / "verification.json", verification)
    after = digest(image)
    require(before == after, "Recovery modified the source image")
    summary = dict(passed=True, image=str(image), offset=offset, size=image.stat().st_size,
                   source_sha256_before=before, source_sha256_after=after, manifest_sha256=digest(manifest_path),
                   active_fat=active_fat, candidate_count=len(candidates), checks=checks,
                   positive_targets=sum(t["expectation"] == "match" for t in manifest["files"]),
                   positive_content_matches=sum(c.get("content_match", False) for c in checks),
                   negative_controls=sum(t["expectation"] == "not_match" for t in manifest["files"]),
                   exported_unverified_count=recovery["exported_unverified_count"],
                   partial_count=recovery["partial_count"],
                   metadata_traversal=traversal, warnings=report["warnings"],
                   resume_checked=resumed is not None, native_listing=listing,
                   elapsed_seconds=time.perf_counter() - started)
    save(directory / "summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="NEW evidence directory; parent must exist")
    parser.add_argument("--tsk-bin", type=Path, required=True, help="Existing native fls/icat directory")
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--installed-runtime", action="store_true",
                        help="Require Python, recovery modules, fixture and TSK from this portable package")
    args = parser.parse_args()
    if not 1 <= args.timeout <= 600:
        parser.error("--timeout must be in 1..600 seconds")
    runtime = runtime_evidence(args.installed_runtime, args.tsk_bin)
    output = args.output.resolve()
    output.mkdir()
    summary = dict(passed=False, command=sys.argv, python=sys.version, source_hashes_before=sources(), cases=[],
                   runtime=runtime,
                   scope="Synthetic FAT32 metadata only; no physical-media or OS-deletion acceptance",
                   limitations=["Cleared fragmented or reused data do not match originals",
                                "Deleted 8.3 first character is unknown",
                                "Exports remain unverified until compared with independent originals"])
    try:
        backend = Tsk(args.tsk_bin.resolve(strict=True), timeout=args.timeout)
        summary["backend"] = dict(versions=backend.versions, executables=backend.executables,
                                  sha256={name: digest(path) for name, path in backend.executables.items()})
        require(backend.versions.get("fat32-recovery") == FAT32_CAPABILITY,
                "FAT32 acceptance requires helper capability " + FAT32_CAPABILITY)
        for name, options in (("mirrored", {"resume": True}), ("mbr-offset", {"offset": 128}),
                              ("active-first", {"active_fat": 0}), ("active-second", {"active_fat": 1})):
            summary["cases"].append(check_case(output / name, backend, **options))
        summary["runtime_after"] = runtime_evidence(args.installed_runtime, args.tsk_bin)
        summary["source_hashes_after"] = sources()
        require(summary["source_hashes_before"] == summary["source_hashes_after"], "Source changed during acceptance")
        summary["passed"] = True
    except BaseException as exc:
        summary["error"] = {"type": type(exc).__name__, "message": str(exc), "traceback": traceback.format_exc()}
    finally:
        save(output / "acceptance.json", summary)
    print(json.dumps(dict(passed=summary["passed"], result=str(output / "acceptance.json")), ensure_ascii=False))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
