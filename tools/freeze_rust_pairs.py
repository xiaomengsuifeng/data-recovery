"""Seal local exFAT trial inputs and rules before creating any holdout images."""
from __future__ import annotations

import argparse
from pathlib import Path
import platform
import shutil
import time

from rust_baseline import ROOT, check, check_package, digest, load, save
from run_rust_pairs import ARMS, SERIES_ARMS, PREVIOUS_SHA, TIMEOUT
import rust_fragment_fixtures


def sources():
    files = [ROOT / f for f in ("rust/Cargo.toml", "rust/Cargo.lock", "LICENSE")]
    for ext in ("*.rs", "*.toml", "*.sql"):
        files.extend((ROOT / "rust/crates").rglob(ext))
    files.extend(Path(__file__).with_name(f) for f in (
        "run_rust_pairs.py", "rust_legacy_pair.py", "rust_fragment_fixtures.py",
        "score_rust_pairs.py", "rust_fat_fixtures.py", "rust_baseline.py", "freeze_rust_pairs.py",
        "audit_rust_pairs.py", "rust_fragment_series.py", "check_rust_photo_scale.py",
        "check_rust_fragment_scale.py", "check_rust_fragment_cuts.py", "check_rust_fragment_paths.py",
        "check_rust_fragment_pressure.py"))
    return {f.relative_to(ROOT).as_posix(): digest(f) for f in sorted(files)}


def freeze(root, encoder):
    check(not (root / "hold").exists() and not (root / "freeze.json").exists(), "new trial required")
    engine = digest(root / "windows-x64/recovery.exe")
    content = digest(root / "windows-x64/r7_search.exe")
    series = bool(load(root / "dev/inventory.json").get("started_ns"))
    if series:
        import rust_fragment_series as fixtures
    else:
        fixtures = rust_fragment_fixtures
    controls = {}
    for split in ("dev", "tune"):
        inv = root / split / "inventory.json"
        manifest = load(inv)
        run = root / f"{split}-final/config.json"
        results = root / f"{split}-results/scores.json"
        check(load(run)["engine"] == engine and load(run)["content_helper"] == content
              and load(run)["inventory"] == digest(inv)
              and manifest["generator"] == digest(Path(fixtures.__file__))
              and manifest["seed"] == fixtures.SEED
              and manifest["split"] == split and manifest["encoders"]["encoder"] == digest(encoder)
              and load(results)["scorer"] == digest(Path(__file__).with_name("score_rust_pairs.py"))
              and load(results)["configs"]["combined"] == digest(run), split)
        controls[split] = dict(manifest=digest(inv), config=digest(run), results=digest(results))
        if series:
            ref = root / "dev-reference/config.json" if split == "dev" else run
            configs = load(results)["configs"]
            check(load(ref)["previous"] == PREVIOUS_SHA and load(ref)["inventory"] == digest(inv)
                  and load(ref.parent / "finished.json")["config"] == digest(ref)
                  and all(configs[arm] == digest(ref if arm in ("legacy", "previous") else run)
                          for arm in SERIES_ARMS), "comparison arms")
            controls[split]["reference"] = digest(ref)
    lab = root / "lab"
    lab.mkdir()
    shutil.copyfile(encoder, lab / "r10_jpeg.exe")
    check(digest(lab / "r10_jpeg.exe") == digest(encoder), "encoder copy")
    record = dict(engine=engine, desktop=digest(root / "windows-x64/shihui.exe"), content_helper=content,
                  legacy=check_package(), encoder=digest(encoder), controls=controls, sources=sources(),
                  seed=fixtures.SEED, sessions={k: list(v) for k, v in fixtures.SPLITS.items()},
                  layouts=fixtures.SCENARIOS, generator=Path(fixtures.__file__).name,
                  arms=SERIES_ARMS if series else ARMS, timeout_s=TIMEOUT, workers=8 if series else 1,
                  cache="uncontrolled, arm order rotated",
                  os=platform.platform(), cpu=platform.processor(), python=platform.python_version(),
                  local_tools={n: bool(shutil.which(n)) for n in ("photorec_win", "photorec", "winfr", "recuva")},
                  jpeg=dict(base_heads=8, base_tails=128, max_size=8 << 20, radius=4 << 20,
                            extra_heads=32, extra_pairs=128, extra_validation_per_header=64 << 20,
                            shared_read_budget="max(16 MiB, 2 * partition bytes)"),
                  primary="missing: unique exported_unverified target, size, SHA-256 and byte equality",
                  acceptance="positive paired gain, no losses, no additional false complete claims",
                  uncertainty="resample 30 sessions, 10000 replicates, seed 729513",
                  outside_scope="third-party and device superiority, wall-clock speedups")
    if series:
        record["previous"] = PREVIOUS_SHA
        from check_rust_fragment_scale import CASES
        record["diagnostics"] = dict(large=f"{len(CASES)} independent originals, legacy/previous/combined",
                                     pressure="64 MiB free heap, four large JPEGs, mixed residue, both Rust versions",
                                     sweep="2 new originals, each internal cluster boundary, both orders, combined")
        record["jpeg"].pop("extra_heads")
        record["jpeg"].update(max_extents=4, middle_candidates="length-indexed, total layouts capped at 128", trim_clusters=4,
                              retry="only after no valid layout, first scan known, no long APP, at most 512 KiB",
                              checks="charge entropy screening, then decoder high water; validate crossed EXIF, XMP and ICC",
                              reverse="near edge within radius", read_cache_bytes=32 << 20,
                              claims="resolve unique disjoint groups twice",
                              heads="edge, failure MCU +/- 1 cluster, suffix length, allocation end",
                              exhaustive="at most 64 head clusters and at most 512 KiB",
                              validation="baseline or progressive entropy, reject competing payloads")
    record["frozen_ns"] = time.time_ns()
    save(root / "freeze.json", record)
    print(digest(root / "freeze.json"))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("--encoder", type=Path, required=True)
    args = p.parse_args()
    freeze(args.root.resolve(), args.encoder.resolve(strict=True))
