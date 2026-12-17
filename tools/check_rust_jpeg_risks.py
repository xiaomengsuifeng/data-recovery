"""Replay the R10 one-byte losses and the independently frozen cross-file join.

Provide a fresh scratch directory, the original overwrite image (round 8,
session 1525), and the two unpacked engines. The reference is measured, never
used as an oracle. A nonempty --seed generates another progressive cohort.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import subprocess

from run_rust_pairs import TIMEOUT, invoke
from rust_baseline import check, digest, load, save
from rust_fat_fixtures import entry, exfat

HISTORICAL = "r10-native-stage9-unique-1217-9a6cade3"
PAIR_DIGEST = "591d4725d43747e36788f83c669938b52574be0f1d01d7c5a691c295cba387c2"
# Even with explicit consent, no additional damaged image in this cohort may pass.
KNOWN_UNANCHORED = {0, 2, 9, 14, 18}
OVERWRITE = "7ac23adaadd733356bf41b3b763d2932be42b9b9998ea48107ceb5e0101974d5"


def recover_with_consent(program, target):
    dest = target / "consented"
    argv = [str(program), "recover", str(target / "scan"), "--destination", str(dest),
            "--allow-unverified-progressive"]
    try:
        subprocess.run(argv, check=True, capture_output=True, timeout=TIMEOUT)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        stdout = getattr(exc, "stdout", None) or b""
        stderr = getattr(exc, "stderr", None) or b""
        save(target / "failed.json", [dict(
            argv=argv, code=getattr(exc, "returncode", None), error=str(exc),
            stdout=stdout.decode("utf-8", "replace"), stderr=stderr.decode("utf-8", "replace"),
        )])
        raise
    return dest


def compare(engine, reference, overwritten, scratch, seed):
    from PIL import Image, ImageFile

    check(digest(overwritten) == OVERWRITE, "wrong cross-file fixture")
    # Progressive encoding with restart markers needs a buffer for a full scan.
    ImageFile.MAXBLOCK = max(ImageFile.MAXBLOCK, 2 << 20)
    scratch.mkdir(parents=True)
    info = exfat(scratch / "seed.img", 16)
    template = bytearray((scratch / "seed.img").read_bytes())
    start = (info["heap"] - 2) * 512
    slot = start + info["root"] * 512 + 64
    first = start + info["first"] * 512
    template[slot:] = bytes(len(template) - slot)
    arms = {"previous": reference, "combined": engine}

    def run(folder, image, expected=None, anchored=False):
        result = {"image": digest(image)}
        risky = expected is not None and not anchored
        for arm, program in arms.items():
            target = folder / arm
            invoke(program, image, target, arm, result["image"])
            dest = target / "export"
            report = load(dest / "recovery.json")
            rows = report["results"]
            if arm == "combined":
                skipped = len(rows) if risky else 0
                check(report["progressive_skipped_count"] == report["skipped_count"] == skipped, dest)
                check(report["progressive_length_unknown_count"] == 0, dest)
                check(report["exported_unverified_count"] == len(rows) - skipped, dest)
                if risky:
                    check(not any(p.is_file() for p in (dest / "files").rglob("*")), dest)
                    for row in rows:
                        check(row["status"] == "skipped" and row["saved_path"] is None
                              and row["actual_size"] == 0 and row["sha256"] is None
                              and row["skip_reason"] == "progressive_length_unknown"
                              and "progressive_length_unknown" in row["warnings"], row)
                    result["skipped"] = [r["candidate_id"] for r in rows]
                    result[arm] = []
                    # Exercise the same scan without weakening any of the decoder checks.
                    dest = recover_with_consent(program, target)
                    report = load(dest / "recovery.json")
                    rows = report["results"]
                    check(report["status"] == "completed" and report["source_verification"] == "unchanged"
                          and report["progressive_skipped_count"] == report["skipped_count"] == 0
                          and report["progressive_length_unknown_count"] == len(rows)
                          and [r["candidate_id"] for r in rows] == result["skipped"], dest)
            for row in rows:
                check(row["status"] == "exported_unverified" and row["saved_path"], row)
                path = (dest / row["saved_path"]).resolve(strict=True)
                check(path.is_relative_to(dest) and digest(path) == row["sha256"], path)
                if expected is not None:
                    check(path.read_bytes() == expected, path)
                    if arm == "combined":
                        check(("progressive_length_unknown" in row["warnings"]) != anchored, row)
                        check(("deleted_length_hint" in row["warnings"]) == anchored, row)
            result["consented" if arm == "combined" and risky else arm] = [r["sha256"] for r in rows]
        check(digest(image) == result["image"], "source changed after re-export")
        return result

    cross = run(scratch / "cross", overwritten)
    check(not cross["combined"], "borrowed bytes from an overwritten JPEG")

    def probe(i):
        folder = scratch / str(i)
        folder.mkdir()
        shape = (195 + 2*i, 165 + 3*i)
        interval = (3, 7, 17, 31)[i % 4]
        pixels = hashlib.shake_256(f"{seed}/{i}".encode()).digest(3*shape[0]*shape[1])
        photo = folder / "source.jpg"
        Image.frombytes("RGB", shape, pixels).save(
            photo, quality=83, progressive=True, subsampling=i % 3, restart_marker_blocks=interval)
        data = photo.read_bytes()
        rst = data.index(b"\xff\xd0")
        last = data.rindex(b"\xff\xda")
        cut = next(q for q in range(len(data)-4, last+12, -1) if 255 not in data[q-1:q+2])
        bad = data[:cut] + data[cut+1:]
        record = dict(id=i, sha256=digest(photo), removed_at=cut,
                      missing=hashlib.sha256(bad).hexdigest(), cases={})
        for name, length, raw in (
            ("clean", True, data), ("clean_unanchored", False, data),
            ("anchored", True, bad), ("unanchored", False, bad),
            ("wrong_restart", False, data[:rst+1] + b"\xd5" + data[rst+2:]),
            ("extra_entropy", False, data[:-2] + b"\x35" + data[-2:]),
        ):
            disk = bytearray(template)
            if length:
                b = entry(f"J{i:02d}.jpg", info["first"], len(data), flags=1)
                disk[slot:slot+len(b)] = b
            disk[first:first+len(raw)] = raw
            path = folder / (name + ".img")
            path.write_bytes(disk)
            result = run(folder / name, path, raw, length)
            record["cases"][name] = result
            if name == "clean":
                check(result["combined"] == [record["sha256"]], path)
            elif name == "clean_unanchored":
                check(not result["combined"] and result["consented"] == [record["sha256"]], path)
            elif name == "unanchored":
                check(not result["combined"] and len(result["consented"]) <= 1, path)
            else:
                check(not result["combined"] and not result.get("consented"), path)
        return record

    with ThreadPoolExecutor(3) as pool:
        rows = list(pool.map(probe, range(20)))
    if seed == HISTORICAL:
        key = "".join(t["sha256"] + t["missing"] for t in rows)
        check(hashlib.sha256(key.encode()).hexdigest() == PAIR_DIGEST, "different JPEG encoding")
    totals = {k: {a: [r["id"] for r in rows if r["cases"][k][a]]
                  for a in (*arms, "consented") if a in case}
              for k, case in rows[0]["cases"].items()}
    save(scratch / "results.json", dict(seed=seed, engine=digest(engine), previous=digest(reference),
                                       cross=cross, totals=totals, rows=rows))
    if seed == HISTORICAL:
        new_losses = set(totals["unanchored"]["consented"]) - KNOWN_UNANCHORED
        check(not new_losses, f"new one-byte losses exported: {sorted(new_losses)}")
    print({k: [len(x) for x in v.values()] for k, v in totals.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("engine", "reference", "overwritten", "scratch"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--seed", default=HISTORICAL)
    args = parser.parse_args()
    compare(args.engine.resolve(), args.reference.resolve(), args.overwritten.resolve(),
            args.scratch.resolve(), args.seed)
