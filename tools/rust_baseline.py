"""Replay the frozen, local R0 images. Never accepts a volume or device."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "artifacts"
GROUPS = {
    "ntfs-log-acceptance/fixture": "75331c8d58e3420e619b254b6bf57926b4d0ffbb84b2297f8f6768efe2b0daed",
    "ntfs-log-acceptance/independent-fixture": "8d70853dc6996c959b542117bdab370030ea1a5834e09d2dede1523e01ca02e6",
    "resident-recovery-acceptance/package-expanded-4": "5430a40b7d9f9fa12b143b7a532b2232265ec9b2c69e33ceb6dc1744a36a4dd7",
    "resident-recovery-acceptance/package-expanded-32": "ca284e9f2eba05028f8c7145df5b70379a71d54ebb977b9519f20647c95f63e7",
}
HISTORY = ART / "comprehensive-closeout-20261106-r2"
PACKAGE = ROOT / "dist/ShiHui-0.3.0rc2-comprehensive-r2-20261106-windows-x64"
ZIP_SHA = "a427d7c39f25ffda8a3ddca50b4a31461182fa256a34904ba2b4eaa22dbce627"
JPEG = HISTORY / "scan-paths/jpeg"
REFERENCE = {
    "ntfs": ("8b03908b2190a705a7c2b92e9bbc0396eb844e8da7c5c30be1b5e5295cef2b16",
             "a16d9cca4013f67641e9c7f4e3d1ca11af5018b2626847a50afa8ccf2aa59ac0"),
    "exfat": ("2c608e3cc016b3659ffa2795d871bb759fe7b5f4f4a77924eb8f1b15116507ad",
              "a53eed473379f6f67212a598ba3b210b2b7f4e6e077b1ea111b548f68b1a4f05"),
    "jpeg": ("f088b528e6ed81b9ca246ac1f92532209c466786f44393ab66d018835386dd53",
             "466c7c95a63987491d81789eba32481419cb82e49c2f1917fe81ad3dc5664e95"),
}


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def check_package():
    archive = PACKAGE.parent / (PACKAGE.name + ".zip")
    report = load(archive.with_suffix(".validation.json"))
    check(digest(archive) == report["archive_sha256"] == ZIP_SHA, "unexpected ZIP")
    check(archive.stat().st_size == report["archive_bytes"] == 119971555, "ZIP length")
    actual = {p.relative_to(PACKAGE.parent).as_posix(): p for p in PACKAGE.rglob("*") if p.is_file()}
    with zipfile.ZipFile(archive) as bundle:
        check(len(actual) == len(bundle.namelist()) and set(actual) == set(bundle.namelist()), "package inventory")
        for name, path in actual.items():
            with bundle.open(name) as src:
                check(digest(path) == hashlib.file_digest(src, "sha256").hexdigest(), name)
    return {"archive": archive.name, "sha256": ZIP_SHA, "files_checked": len(actual),
            "bytes": archive.stat().st_size, "reported_git_head": report["git_head"]}


def inputs():
    result = {}
    for step in load(HISTORY / "ntfs-exfat/acceptance.json")["steps"]:
        # Older reports include the absolute path of the original checkout.
        for name in step["inputs"]:
            p = Path(name)
            if p.suffix == ".img":
                local = ROOT.joinpath(*p.parts[p.parts.index("artifacts"):]).resolve(strict=True)
                check(local.is_relative_to(ROOT / "artifacts"), "image outside fixtures")
                result[step["name"]] = (local, local.with_suffix(".manifest.json"))
    result["jpeg"] = (JPEG / "fragmented.img", JPEG / "reference.manifest.json")
    check(result.keys() == REFERENCE.keys(), "missing frozen samples")
    return result


def snapshot(fixtures):
    data = {}
    for kind, (image, manifest) in fixtures.items():
        expected = REFERENCE[kind]
        check(digest(image) == expected[0], kind + " source changed")
        if kind == "jpeg":
            check(digest(JPEG / "original.jpg") == expected[1] and
                  load(manifest)["files"][0]["sha256"] == expected[1], "JPEG oracle changed")
        else:
            check(digest(manifest) == expected[1], kind + " manifest changed")
        for p in (image, manifest):
            data[p.relative_to(ROOT).as_posix()] = {"bytes": p.stat().st_size, "sha256": digest(p)}
    return data


def run_package_case(kind, image, folder):
    """Executed under the verified package interpreter, without the answer file."""
    from recovery_core import service, jpeg
    from recovery_core.common import RecoveryError
    from recovery_core.preview import preview
    from recovery_core.tsk import Tsk
    sys.path.append(str(ROOT / "tools"))
    from run_desktop_soak import process_resources

    check(Path(service.__file__).resolve() == PACKAGE / "src/recovery_core/service.py", "wrong engine")
    backend = Tsk(PACKAGE / "vendor/tsk/bin", timeout=120)
    times = {}
    starts = 0

    def count_processes(event, args):
        nonlocal starts
        if event == "subprocess.Popen":
            starts += 1

    sys.addaudithook(count_processes)

    def timed(name, fn):
        def run(*args, **kwargs):
            start = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                times[name] = time.perf_counter() - start
        return run

    backend.scan = timed("directory", backend.scan)
    jpeg.scan_jpeg = timed("jpeg", jpeg.scan_jpeg)
    session = folder / "scan"
    fragmented = kind == "jpeg"
    try:
        report = timed("scan", service.scan)(image, session, backend=backend, offset=128,
                                              deep_jpeg=fragmented, reassemble_jpeg=fragmented)
    except RecoveryError as exc:
        check(kind == "short" and "outside the image" in str(exc) and not session.exists(), str(exc))
        return {"outcome": "boot_out_of_bounds", "seconds": times, "processes": starts}
    check(kind != "short" and report["status"] == "scanned", "unexpected scan outcome")
    candidates = report["candidates"]
    ids = None
    if fragmented:
        ids = [c["id"] for c in candidates if c.get("carving", {}).get("reconstructed")]
        check(len(ids) == 1, "expected a single reconstructed JPEG")
    if kind == "ntfs":
        text, = [c for c in candidates if c["observed_path"].endswith("/中文.txt")]
        view = timed("preview", preview)(session, text["id"], backend)
        check(view["kind"] == "text" and view["size"] == text["size"] and view["text"], "preview")
    result = timed("recover", service.recover)(session, folder / "export", backend=backend, candidate_ids=ids)
    check(result["status"] == "completed", "incomplete export")
    return {"outcome": "completed", "seconds": times, "processes": starts, "engine": backend.versions,
            "traversal": report.get("metadata_traversal"), "resources": process_resources(),
            "candidates": sorted(c["id"] for c in candidates)}


def replay(folder, kind, image, manifest):
    folder.mkdir()
    python = str(PACKAGE / "runtime/python.exe")
    command = [python, "-B", "-X", "utf8", str(Path(__file__).resolve()), "--package-case",
               kind, str(image), str(folder)]
    start = time.perf_counter()
    subprocess.run(command, cwd=PACKAGE, check=True, timeout=300)
    row = load(folder / "case.json")
    row.update(command=command, elapsed_before_verification=time.perf_counter() - start)
    if kind == "short":
        check(row["outcome"] == "boot_out_of_bounds", "negative case failed")
        return row
    verify = [python, "-B", "-X", "utf8", "-m", "recovery_core.cli", "verify", str(folder / "export"),
              "--manifest", str(manifest), "--output", str(folder / "verified.json")]
    subprocess.run(verify, cwd=PACKAGE, stdout=subprocess.DEVNULL, check=True, timeout=120)
    v = load(folder / "verified.json")
    count = {"ntfs": 4, "exfat": 26, "jpeg": 1}[kind]
    historic = JPEG if kind == "jpeg" else HISTORY / "ntfs-exfat" / kind
    frozen = load(historic / "verification.json")
    check(v["total_targets"] == v["exact_content_matches"] == count
          and v["correct_paths"] == (0 if kind == "jpeg" else count), "target regression")
    # exFAT has two additional rename records. Compare all 28 outputs separately
    # from the 26 independent targets so extra copies cannot earn credit.
    check(v["verified_output_files"] == frozen["verified_output_files"]
          and v["outputs"] == frozen["outputs"], "unexpected output or byte difference")
    targets = []
    for target in v["targets"]:
        saved = (folder / "export" / target["matched_saved_path"]).resolve(strict=True)
        check(saved.is_relative_to(folder / "export") and saved.stat().st_size == target["expected_size"]
              and digest(saved) == target["expected_sha256"], "independent readback")
        if kind == "jpeg":
            check(saved.read_bytes() == (JPEG / "original.jpg").read_bytes(), "wrong JPEG bytes")
        targets.append([target[k] for k in ("original_path", "expected_sha256", "reported_original_path", "status")])
    row.update(verify=verify, targets=sorted(targets))
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    out = args.output.absolute()
    out.mkdir()
    package = check_package()
    fixtures = inputs()
    frozen = snapshot(fixtures)
    bad = out / "short.img"
    with bad.open("xb") as stream:
        stream.write(bytes(511))
    bad_hash = digest(bad)
    save(out / "initial.json", {"started": datetime.now(timezone.utc).isoformat(), "package": package,
         "inputs": frozen, "short": bad_hash, "platform": platform.platform(), "cpu": platform.processor(),
         "runner": digest(Path(__file__)), "argv": sys.argv, "cache": "uncontrolled", "warmups": 1,
         "measured_rounds": 7, "task": "offset 128 sectors of 512 bytes, default limits, JPEG reassembly"})
    rows = {k: [] for k in (*fixtures, "short")}
    for n in range(8):
        for kind in (list(rows) if n % 2 == 0 else reversed(rows)):
            paths = fixtures.get(kind, (bad, None))
            row = replay(out / f"{n}-{kind}", kind, *paths)
            key = ("outcome", "targets", "candidates", "traversal")
            check(all(row.get(k) == prev.get(k) for prev in rows[kind] for k in key), "unstable " + kind)
            rows[kind].append(row)
            print(n, kind, row["outcome"], row["seconds"], flush=True)
        check(digest(bad) == bad_hash and snapshot(fixtures) == frozen, "fixture changed")
    check(package == check_package(), "package changed")
    medians = {kind: {stage: statistics.median(r["seconds"][stage] for r in results[1:])
                      for stage in results[0]["seconds"]} for kind, results in rows.items()}
    save(out / "baseline.json", {"status": "passed", "median_seconds": medians, "runs": rows,
         "finished": datetime.now(timezone.utc).isoformat(), "unchanged": True})
    print(medians)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--package-case"]:
        _, _, case, source, target = sys.argv
        check(Path(sys.executable).resolve() == PACKAGE / "runtime/python.exe", "wrong interpreter")
        check((case == "short" and Path(source) == Path(target).parent / "short.img") or
              (case in REFERENCE and inputs()[case][0] == Path(source)), "unknown fixture")
        save(Path(target) / "case.json", run_package_case(case, Path(source), Path(target)))
    else:
        main()
