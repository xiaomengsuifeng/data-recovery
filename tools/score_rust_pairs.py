"""Score a closed R10 run by reading the independent originals and exported bytes."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path
import random
import statistics

from rust_baseline import check, digest, load, save
from run_rust_pairs import ARMS, SERIES_ARMS
from rust_fragment_fixtures import SCENARIOS, SPLITS


def samples(dataset, results, splits=SPLITS, scenarios=SCENARIOS):
    inv = dataset / "inventory.json"
    record = load(inv)
    check(not record["smoke"], "pilot fixtures are not eligible")
    truth = dataset / "oracle/truth.json"
    check(digest(truth) == record["answer_hash"], "changed answer key")
    for root in set(results.values()):
        config = root / "config.json"
        check(digest(config) == load(root / "finished.json")["config"]
              and digest(inv) == load(config)["inventory"], "incomplete or mismatched run")
    answers = load(truth)
    cases = {(a["session"], a["scenario"]) for a in answers.values()}
    check(cases == {(i, s) for i in splits[record["split"]] for s in scenarios}
          and len(cases) == len(answers) == len(record["images"]), "coverage")
    hashes = set()
    for image in record["images"]:
        k = image["key"]
        answer = answers[k]
        check(digest(dataset / "media" / (k + ".img")) == image["sha256"], "changed image")
        targets = answer["targets"]
        check(len(targets) == 2 and targets[0]["sha256"] != targets[1]["sha256"], k)
        originals = {}
        for a in targets:
            path = dataset / "oracle/originals" / a["name"][1:]
            check(digest(path) == a["sha256"] and path.stat().st_size == a["size"], path)
            originals[a["sha256"]] = path.read_bytes()
            hashes.add(a["sha256"])
        yield k, image, answer, originals
    check(len(hashes) == len(cases)*2//len(scenarios), "cross-session duplicates")


def evaluate(folder, image, targets, originals):
    run = load(folder / "run.json")
    check(run["input_sha256"] == image["sha256"], folder)
    report = folder / "export/recovery.json"
    rows = []
    if run["report_sha256"]:
        check(digest(report) == run["report_sha256"], report)
        rows = load(report)["results"]
    check(len(rows) == run["count"], folder)
    goal = {t["sha256"]: t for t in targets}
    matches, paths, details = set(), set(), []
    stats = Counter(outputs=len(rows))
    session = folder / "scan/session.json"
    if session.exists():
        scan = load(session)
        stats["incomplete_scans"] += scan.get("status") in ("incomplete", "partial")
        for warning in scan.get("warnings", []):
            if isinstance(warning, str) and warning in ("jpeg_fragment_budget", "validation_budget",
                                                      "signature_limit", "candidate_limit"):
                stats[warning] += 1
    for r in rows:
        status = r["status"]
        check(status in ("exported_unverified", "partial", "failed", "skipped"), status)
        if not r.get("saved_path"):
            check(status in ("failed", "skipped"), status)
            stats[status] += 1
            continue
        path = (report.parent / r["saved_path"]).resolve(strict=True)
        h = digest(path)
        check(path.is_relative_to(report.parent) and h == r["sha256"]
              and path.stat().st_size == r["actual_size"], path)
        data = path.read_bytes()
        evidence = r.get("carving") or {}
        if not r.get("original_path"):
            stats["unknown_paths"] += 1
        if status != "exported_unverified":
            outcome = status
        elif h in goal and data == originals[h]:
            a = goal[h]
            outcome = "duplicate" if h in matches else "exact"
            matches.add(h)
            if r.get("original_path") == a["original_path"]:
                paths.add(h)
            elif r.get("original_path"):
                stats["wrong_path"] += 1
        elif any(t["damage"] and data == t["damaged_bytes"] for t in targets):
            outcome = "overwritten_bytes"
        else:
            outcome = "wrong_join" if "carving" in r["recovery_method"] else "wrong_metadata"
        stats[outcome] += 1
        details.append(dict(saved_path=r["saved_path"], method=r["recovery_method"], size=len(data),
                            sha256=h, outcome=outcome, validation=evidence.get("validation"),
                            extents=evidence.get("extents"), original_path=r.get("original_path")))
    stats.update(targets=len(targets), correct_paths=len(paths))
    return matches, paths, stats, details, run["seconds"]


def paired(values):
    # Resample whole generation sessions with replacement, preserving pairs.
    rng = random.Random(729513)
    deltas = [sum(row)/len(row) for row in values.values()]
    n = len(deltas)
    check(n >= 30 and all(len(row) == 2 for row in values.values()), "session grouping")
    sims = sorted(100*sum(rng.choices(deltas, k=n))/n for _ in range(10000))
    return dict(sessions=n, mean_pp=round(100*statistics.mean(deltas), 3),
                bootstrap_95_pp=[round(sims[249], 3), round(sims[9749], 3)])


def score(dataset, results, output, splits=SPLITS, scenarios=SCENARIOS):
    output.mkdir(parents=True)
    totals = {s: {a: Counter() for a in results} for s in scenarios}
    times = {s: defaultdict(list) for s in scenarios}
    deltas = {s: defaultdict(list) for s in scenarios}
    previous = {s: defaultdict(list) for s in scenarios}
    changes = {s: defaultdict(list) for s in scenarios}
    groups = defaultdict(Counter)
    matrix, audit = [], {}
    for key, image, answer, originals in samples(dataset, results, splits, scenarios):
        s = answer["scenario"]
        targets = answer["targets"]
        with (dataset / "media" / (key + ".img")).open("rb") as disk:
            for a in targets:
                on_disk = bytearray()
                for offset, length in a["extents"]:
                    disk.seek(offset)
                    on_disk.extend(disk.read(length))
                raw = originals[a["sha256"]]
                check((on_disk == raw) == (s != "overwrite"), "incorrect physical target")
                if s == "overwrite":
                    gap, length = a["damage"]
                    at = a["extents"][0][1] + gap - a["extents"][1][0]
                    check(on_disk[:at] == raw[:at] and on_disk[at+length:] == raw[at+length:], key)
                    a["damaged_bytes"] = bytes(on_disk)
        exact, paths, audit[key] = {}, {}, {}
        for arm, root in results.items():
            match, names, stats, details, seconds = evaluate(root / key / arm, image, targets, originals)
            totals[s][arm].update(stats)
            times[s][arm].append(seconds)
            exact[arm], paths[arm], audit[key][arm] = match, names, details
        for a in targets:
            h = a["sha256"]
            hits = [arm for arm in results if h in exact[arm]]
            correct = [arm for arm in results if h in paths[arm]]
            before, after = "legacy" in hits, "combined" in hits
            delta = int(after) - int(before)
            deltas[s][answer["session"]].append(delta)
            if delta:
                changes[s]["added" if delta > 0 else "lost"].append(a["id"])
            if "legacy" in correct and "combined" not in correct:
                changes[s]["lost_paths"].append(a["id"])
            if "previous" in results:
                diff = int(after) - int("previous" in hits)
                previous[s][answer["session"]].append(diff)
                if diff:
                    changes[s]["added_vs_previous" if diff > 0 else "lost_vs_previous"].append(a["id"])
                if "previous" in correct and "combined" not in correct:
                    changes[s]["lost_paths_vs_previous"].append(a["id"])
            if before and not after:
                print("REGRESSION", s, a["id"])
            if s == "missing":
                for label in (a["encoder"], a["filler"], "reverse" if a["reverse"] else "forward",
                              "progressive" if a["progressive"] else "baseline",
                              "long_head" if a["extents"][0][1] > 4096 else "short_head",
                              "far" if a["gap_clusters"] > 128 else "near"):
                    groups[label].update(targets=1, legacy=int(before), combined=int(after))
            matrix.append(dict(key=key, session=answer["session"], scenario=s, id=a["id"], sha256=h,
                               size=a["size"], expected_path=a["original_path"], extents=a["extents"],
                               progressive=a["progressive"], encoder=a["encoder"], filler=a["filler"],
                               exact=hits, correct_path=correct, delta=delta))
    summary = {}
    for scenario, arms in totals.items():
        for arm, counts in arms.items():
            counts["median_wall_s"] = round(statistics.median(times[scenario][arm]), 6)
        summary[scenario] = dict(arms=arms, paired=paired(deltas[scenario]), changes=changes[scenario])
        if previous[scenario]:
            summary[scenario]["paired_vs_previous"] = paired(previous[scenario])
        print(scenario, {a: v["exact"] for a, v in arms.items()}, summary[scenario]["paired"])
    save(output / "targets.json", matrix)
    save(output / "exports.json", audit)
    save(output / "scores.json", dict(sets=summary, missing_groups=groups, scorer=digest(Path(__file__)),
         inputs=digest(dataset / "inventory.json"), configs={arm: digest(root / "config.json")
         for arm, root in results.items()}, complete_claims=0, false_complete_rate=None))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("dataset", type=Path)
    p.add_argument("run", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--combined", type=Path, help="development only, alternate Rust combined run")
    args = p.parse_args()
    scenarios, splits, arms = SCENARIOS, SPLITS, ARMS
    if load(args.dataset / "inventory.json").get("started_ns"):
        from rust_fragment_series import SCENARIOS as scenarios, SPLITS as splits
        arms = SERIES_ARMS
    results = {arm: args.run.resolve() for arm in arms}
    if args.combined:
        check(load(args.dataset / "inventory.json")["split"] == "dev", "cannot replace held-out results")
        for arm in load(args.combined / "config.json")["arms"]:
            check(arm in ("metadata", "content", "combined"), arm)
            results[arm] = args.combined.resolve()
    score(args.dataset.resolve(), results, args.output.resolve(), splits, scenarios)
