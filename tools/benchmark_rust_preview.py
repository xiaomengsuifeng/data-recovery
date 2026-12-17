"""R8 P5. Fill a real FAT32 file, then time the public worker through stdout."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import struct
import subprocess
import time

from make_rust_pressure import generate, GIB
from rust_baseline import check, digest, save


def make(path, gib):
    base = generate(path, gib)
    files = []
    with path.open("r+b") as stream:
        stream.seek(36)
        heap = (32 + 2 * struct.unpack("<I", stream.read(4))[0]) * 512
        for n in range(100):
            cluster = 2 + (n + 1) * ((gib * GIB - heap) // 32768 // 101)
            size = 79 if not n else n * 1048576 // 99
            line = f"Preview {n:03d} verified from disk.\r\n".encode()
            data = (line * (1 + size // len(line)))[:size]
            entry = bytearray(32)
            entry[:12] = b"\xe5" + f"ILE{n:04d}TXT".encode() + b"\x20"
            struct.pack_into("<H", entry, 20, cluster >> 16)
            struct.pack_into("<HI", entry, 26, cluster & 65535, size)
            stream.seek(heap + n * 32)
            check(stream.write(entry) == 32, "directory")
            offset = heap + (cluster - 2) * 32768
            stream.seek(offset)
            check(stream.write(data) == size, "content")
            files.append(dict(offset=offset, size=size, sha256=hashlib.sha256(data).hexdigest(),
                              prefix=line.decode()))
        stream.flush()
        os.fsync(stream.fileno())
    return dict(base=base, sha256=digest(path), targets=files, heap=heap)


def measure(image, exe, evidence):
    truth = json.loads(evidence.read_text(encoding="utf-8"))
    session = image.with_name("p5-scan")
    check(json.loads((session / "session.json").read_bytes())["source"]["sha256"] == truth["sha256"], "digest")
    query = subprocess.check_output([exe, "query", session, "--sort", "size"], timeout=10)
    rows = json.loads(query)["report"]["rows"]
    check(len(rows) == len({r["id"] for r in rows}) == 100, "not 100 distinct files")
    results = []
    for round_no in range(3):
        start = time.perf_counter()
        proc = subprocess.Popen([exe, "preview-session", session], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            check(json.loads(proc.stdout.readline())["status"] == "ready", "opening")
            opened = time.perf_counter() - start
            rounds = []
            for turn in range(8):
                timings, checked = [], []
                order = list(zip(rows, truth["targets"], strict=True))
                if turn % 2 == 0:
                    order.reverse()
                for row, target in order:
                    start = time.perf_counter_ns()
                    proc.stdin.write(json.dumps({"id": row["id"]}).encode() + b"\n")
                    proc.stdin.flush()
                    value = json.loads(proc.stdout.readline())
                    result = value.get("report", {})
                    check(result.get("view", {}).get("text", "").startswith(target["prefix"]), str(value)[:400])
                    timings.append((time.perf_counter_ns() - start) / 1e6)
                    check(result["sha256"] == target["sha256"] and result["size"] == target["size"]
                          and result["source_verification"] == "related_ranges_verified"
                          and result["extra_full_hashes"] == 0 and result["index_build_hashes"] == 1,
                          f"verification: {row}")
                    checked.append(result["verified_block_bytes"])
                p95 = sorted(timings)[94]
                rounds.append(dict(warmup=turn == 0, ms=timings, checked=checked, additional_full_hashes=0,
                                   median=statistics.median(timings), p95=p95, maximum=max(timings)))
                print(round_no, turn, opened, p95, flush=True)
            proc.stdin.close()
            check(json.loads(proc.stdout.readline())["status"] == "completed" and proc.wait(10) == 0, "close")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        results.append(dict(open_s=opened, rounds=rounds))
        save(evidence.with_name(f"p5-run-{round_no}.json"), dict(image=truth["sha256"], exe=digest(exe), **results[-1]))
    check(max(t["p95"] for run in results for t in run["rounds"]) <= 500, "P5 latency")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--create", type=int, choices=(8, 128))
    parser.add_argument("--exe", type=Path)
    args = parser.parse_args()
    if args.create:
        save(args.evidence, make(args.image, args.create))
    else:
        measure(args.image, args.exe, args.evidence)
