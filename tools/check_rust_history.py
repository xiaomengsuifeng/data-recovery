"""R10 cross-version file checks. Use the actual old package and new standalone CLI."""
from __future__ import annotations

import argparse
from pathlib import Path
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from run_rust_pairs import invoke
from rust_baseline import ART, GROUPS, JPEG, ROOT, check, check_package, digest, inputs, load, save, snapshot


def cases():
    for kind, (image, manifest) in inputs().items():
        yield kind, image, manifest, digest(image), "jpeg" if kind == "jpeg" else "directory"
    for n, (historical, expected) in enumerate(GROUPS.items()):
        facts = ART / historical / "validated-inputs.json"
        check(digest(facts) == expected, facts)
        group = load(facts)
        parts = Path(group["root"]).parts
        folder = ROOT.joinpath(*parts[parts.index("artifacts"):]).resolve(strict=True)
        check(folder.is_relative_to(ART) and folder.name.endswith(group["fixture_id"]), folder)
        for s in group["stages"]:
            check(s["sector_size"] == 512 and s["offset_sectors"] == 128, s)
            yield (f'n{n}-{s["stage"]}', folder / s["image"], folder / s["manifest"], s["sha256"], "ntfs-log")


def check_case(exe, out, case):
    name, image, manifest, sha, mode = case
    data = {}
    for arm in ("legacy", "combined"):
        root = out / name / arm
        invoke(exe, image, root, arm, sha, 128, mode)
        report = root / "export/recovery.json"
        rows = load(report)["results"] if report.is_file() else []
        data[arm] = {}
        for r in rows:
            if not r.get("saved_path"):
                check(r["status"] in ("failed", "skipped"), r)
                continue
            path = (report.parent / r["saved_path"]).resolve(strict=True)
            check(path.is_relative_to(report.parent) and path.stat().st_size == r["actual_size"]
                  and digest(path) == r["sha256"], path)
            if r["status"] == "exported_unverified":
                data[arm].setdefault(r["sha256"], []).append((path, r["original_path"]))
    rows = []
    targets = load(manifest)["files"]
    check(len({f["sha256"] for f in targets}) == len(targets), "duplicate oracle")
    counts = Counter(targets=len(targets))
    for item in targets:
        h = item["sha256"]
        rel = item.get("relative_path", "Independent/original.jpg")
        original = JPEG / "original.jpg" if mode == "jpeg" else manifest.parent / "originals" / rel
        check(digest(original) == h and original.stat().st_size == item["size"], rel)
        matches, paths = [], []
        for arm, outputs in data.items():
            candidates = outputs.get(h, [])
            if candidates:
                check(all(p.read_bytes() == original.read_bytes() for p, _ in candidates), rel)
                matches.append(arm)
                counts[arm] += 1
                if any(label == "/" + rel for _, label in candidates):
                    paths.append(arm)
                    counts[arm + "_paths"] += 1
        counts["lost"] += matches == ["legacy"]
        counts["added"] += matches == ["combined"]
        counts["lost_paths"] += paths == ["legacy"]
        rows.append(dict(target=rel, sha256=h, size=item["size"], exact=matches, correct_path=paths))
    save(out / name / "targets.json", dict(source=sha, manifest=digest(manifest), targets=rows, counts=counts))
    return name, counts


def main(exe, out):
    out.mkdir(parents=True)
    save(out / "config.json", dict(legacy=check_package(), engine=digest(exe), inputs=snapshot(inputs())))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = dict(pool.map(lambda case: check_case(exe, out, case), cases()))
    total = Counter()
    for name, values in results.items():
        if name.startswith("n") and name != "ntfs":
            total.update(values)
    check(len(results) == 21 and total["targets"] == 272, "missing histories")
    save(out / "history.json", dict(cases=results, ntfs_stages=total))
    print("NTFS stages", total)
    for k in inputs():
        print(k, results[k])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--engine", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    main(a.engine.resolve(strict=True), a.output.resolve())
