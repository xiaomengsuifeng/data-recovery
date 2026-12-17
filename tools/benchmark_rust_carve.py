"""R7 P4. Compare content search only on the fully written, pinned R0 D3 images."""
import argparse
from pathlib import Path
import statistics
import subprocess
import time

from rust_baseline import ROOT, PACKAGE, check_package, check, load, save, digest

HASHES = {8: "5e74086bc8ed740ec334ef0227a810c3794b8d3351ae5963516eadd76334d97e",
          128: "3263b21514f1809d2c033efd33db2e8692785c0b94c506c55856c1c82e1bdaf4"}


def reference(image, offset):
    start = time.perf_counter()
    p = subprocess.run([PACKAGE/"runtime/python.exe", "-B", "-X", "utf8", ROOT/"tools/rust_carve_reference.py",
                        image, str(offset)], cwd=PACKAGE, capture_output=True, timeout=1800)
    wall = time.perf_counter()-start
    check(p.returncode == 0, (p.stdout[:400], p.stderr[-1200:]))
    import json
    row = json.loads(p.stdout)
    check(all(item["report"]["status"] == "completed" for item in row["formats"].values()), row)
    return dict(row, wall=wall)


def baseline(folder, output, size):
    image = folder/f"d3-{size}"/"pressure.img"
    item = load(image.with_suffix(".json"))
    check(image.stat().st_size == size << 30 and item["sha256"] == HASHES[size] and item["readback"], item)
    identity = check_package()
    save(output/f"reference-{size}.json", dict(input=item, reference=identity, cache="unknown",
          script=digest(ROOT/"tools/rust_carve_reference.py"), timestamp=time.time()))
    for i in range(3):
        data = reference(image, 0)
        check(all(not v["candidates"] and not v["report"]["signature_checks"]
                  for v in data["formats"].values()), data)
        save(output/f"old-{size}-{i}.json", data)
        print(size, i, data["seconds"], flush=True)
    check(identity == check_package() and digest(image) == HASHES[size], "baseline source changed")
    save(output/f"old-{size}-verified.json", dict(source=HASHES[size], reference=identity))


def native(binary, image, offset, fragments=False, threads=3):
    import ctypes
    from ctypes import wintypes
    import json
    start = time.perf_counter()
    with subprocess.Popen([binary, image, str(offset), str(int(fragments)), str(threads)], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        stdout, stderr = proc.communicate(timeout=1800)
        wall = time.perf_counter()-start
        check(proc.returncode == 0, (proc.returncode, stderr[-1200:]))
        ticks = [ctypes.c_uint64() for _ in range(4)]
        check(ctypes.windll.kernel32.GetProcessTimes(wintypes.HANDLE(int(proc._handle)),
              *(ctypes.byref(x) for x in ticks)), "GetProcessTimes")
    row = json.loads(stdout)
    r = row["report"]
    total = r["searchable_bytes"]
    check(total == row["basic_bytes"] == r["signature_bytes"], row)
    check(row["progress"][-1][0] == total and all(a[0] <= b[0] and a[1] <= b[1]
          for a, b in zip(row["progress"], row["progress"][1:])), "nonmonotone")
    check(len(r["lanes"]) == 3 and all(l["incomplete"] is None and
          l["budget"]-l["remaining"] == l["validation_bytes"]+l["reconstruction_bytes"]+l["expanded_bytes"]
          for l in r["lanes"]), r["lanes"])
    return dict(row, wall=wall, cpu=(ticks[2].value+ticks[3].value)/1e7,
                amplification=row["basic_bytes"]/total if total else None)


def stats(rows):
    values = [r["seconds"] for r in rows]
    return dict(rounds=values, median=statistics.median(values), slowest=max(values), fastest=min(values),
                range=max(values)-min(values), cpu=[r["cpu"] for r in rows], wall=[r["wall"] for r in rows])


def measure(folder, output, size, binary):
    image = folder/f"d3-{size}"/"pressure.img"
    ref = load(output/f"reference-{size}.json")
    item = ref["input"]
    check(ref["script"] == digest(ROOT/"tools/rust_carve_reference.py") and
          ref["reference"] == check_package() == load(output/f"old-{size}-verified.json")["reference"],
          "reference changed")
    check(item["sha256"] == HASHES[size] == digest(image) ==
          load(output/f"old-{size}-verified.json")["source"], "input digest")
    expected = (item["clusters"]-1)*32768
    old = [load(output/f"old-{size}-{i}.json") for i in range(3)]
    for row in old:
        for fmt, value in row["formats"].items():
            check(not value["candidates"] and value["report"]["status"] == "completed" and
                  value["report"]["signature_checks"] == 0 and
                  (fmt == "jpeg" or value["report"]["scanned_bytes"] == expected), value)
    new = []
    exe = digest(binary)
    for i in range(3):
        row = native(binary, image, 0)
        save(output/f"rust-{size}-{i}.json", row)
        check(not row["report"]["candidates"] and row["basic_bytes"] == expected and
              all(not l["signatures"] and not l["checked"] for l in row["report"]["lanes"]), row["report"])
        new.append(row)
        print("rust", size, i, row["seconds"], flush=True)
    check(exe == digest(binary) and digest(image) == HASHES[size], "Rust source or build changed")
    old, fresh = stats(old), stats(new)
    ratio = fresh["median"]/old["median"]
    result = dict(old=old, rust=fresh, ratio=ratio, speedup=1/ratio, digest=exe, source=HASHES[size],
                  unique=expected, amplification=[r["amplification"] for r in new], cache="unknown")
    save(output/f"p4-{size}.json", result)
    check(ratio <= .60 and max(result["amplification"]) <= 1.05, result)
    print(result, flush=True)


def stress(binary, output):
    import tempfile
    from rust_carve_fixtures import pressure
    exe = digest(binary)
    payload = {}
    with tempfile.TemporaryDirectory(dir=ROOT/".tmp", prefix="r7-p4-") as tmp:
        for name, image, fragments, count in pressure(Path(tmp)):
            before = digest(image)
            warm = native(binary, image, 0, fragments)
            targets = warm["report"]["candidates"]
            check(len(targets) == count, (name, targets))
            trials = {1:[], 3:[]}
            for i in range(7):
                for threads in ((1,3) if i%2 == 0 else (3,1)):
                    row = native(binary, image, 0, fragments, threads)
                    check(row["report"]["candidates"] == targets and
                          row["total_requested"] == warm["total_requested"], name)
                    trials[threads].append(row)
            check(before == digest(image) and exe == digest(binary), name)
            payload[name] = dict(image=before, build=exe, first=warm, trials=trials,
                                 stats={k:stats(v) for k, v in trials.items()})
            print(name, count, payload[name]["stats"][3]["median"], flush=True)
    save(output/"stress.json", payload)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["baseline", "measure", "stress"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--binary", type=Path)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True)
    if args.stage == "stress":
        check(args.binary is not None, "--binary required")
        return stress(args.binary, args.output)
    for size in HASHES:
        if args.stage == "baseline":
            baseline(args.folder, args.output, size)
        else:
            check(args.binary is not None, "--binary required")
            measure(args.folder, args.output, size, args.binary)


if __name__ == "__main__":
    main()
