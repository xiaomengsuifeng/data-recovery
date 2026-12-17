"""Windows R10 regressions. Use only fresh synthetic images and new session directories."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time
from threading import Timer

from rust_baseline import ROOT, check, digest, save

if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))
from fat32_fixture import DATA_SECTOR, create_fixture, directory_entry
from rust_fat_fixtures import entry, exfat

BOUNDARY = 16 << 20


def frame(request_id, op, **args):
    data = json.dumps(dict(id=request_id, action=dict(op=op, **args))).encode()
    return struct.pack("<I", len(data)) + data


class Worker:
    def __init__(self, exe):
        self.proc = subprocess.Popen([exe, "--desktop-worker"], stdin=-1, stdout=-1,
                                     creationflags=subprocess.CREATE_NO_WINDOW)
        self.seq = -1
        self.call("hello", version=2)

    def call(self, op, error=None, **args):
        self.seq += 1
        self.proc.stdin.write(frame(self.seq, op, **args))
        self.proc.stdin.flush()
        while True:
            reply = self.receive()
            check(reply["id"] == self.seq, "unexpected request ID")
            if reply["done"]:
                check(reply["error"] == error, (op, error, str(reply)[:240]))
                return reply["data"]

    def receive(self):
        size, = struct.unpack("<I", self.proc.stdout.read(4))
        check(size <= 1 << 20, "unexpected frame size")
        return json.loads(self.proc.stdout.read(size))

    def reads(self):
        counters = (ctypes.c_ulonglong * 6)()
        handle = ctypes.c_void_p(int(self.proc._handle))
        check(ctypes.windll.kernel32.GetProcessIoCounters(handle, ctypes.byref(counters)), "I/O counters")
        return counters[3]

    def close(self):
        self.proc.stdin.close()
        check(self.proc.wait(timeout=10) == 0, "worker exit")


def fixture(directory, fs):
    disk = directory / (fs + ".img")
    if fs == "fat32":
        create_fixture(directory)
        heap = DATA_SECTOR
        record = directory_entry(b"ORPHAN~1TXT", 120, 4, long_name="123456789012345678901234567890.txt",
                                 deleted=True)
    else:
        directory.mkdir()
        heap = exfat(disk, 3, min_clusters=65536)["heap"]
        record = entry("cross.txt", 120, 4)
    with disk.open("r+b") as f:
        f.seek(BOUNDARY - 32)
        f.write(record)
        f.seek((heap + 118) * 512)
        f.write(b"lost")
    return disk


def run(exe, folder, fs, current):
    disk = fixture(folder, fs)
    original = digest(disk)
    w = Worker(exe)
    try:
        quick = w.call("scan", image=str(disk), sector=512, offset=0, output=str(folder / "quick"),
                       limit=5000, png=False, jpeg=False, office=False, log=False, assemble=False)
        page = w.call("expand", output=str(folder / "full"))
        check(len(page["rows"]) > len(quick["rows"]), "no orphan recovered")
        check("123456789012345678901234567890.txt" in str(page) if fs == "fat32"
              else "cross.txt" in str(page), "cross-block entry missing")
        row = page["rows"][0]["row"]
        first = w.call("preview", row=row)
        check(first["extra_full_hashes"] == 0, "ordinary preview")
        verified = first["verified_block_bytes"]
        check(w.call("select", mode={"toggle": row}, start=0)["selected"] == 1, "selection")
        stat = disk.stat()
        time.sleep(0.02)
        os.utime(disk, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        check(disk.stat().st_mtime_ns == stat.st_mtime_ns and digest(disk) == original, "metadata only")
        for _ in range(2):
            again = w.call("preview", row=row)
            check(again["sha256"] == first["sha256"] and again["extra_full_hashes"] == 0, "preview")
        start = w.reads()
        w.call("export", output=str(folder / "rejected"), max_file_bytes=1 << 28, error="source_changed")
        rejected = w.reads() - start
        check(not (folder / "rejected" / "recovery.json").exists(), "unexpected export")
        if current:
            check(verified <= 16 << 20 and verified < stat.st_size // 2, ("preview reads", verified))
            check(rejected < 1 << 20, ("export reads", rejected))
        for at in (BOUNDARY - 32, BOUNDARY + 2):
            # Mutate just one side of the entry at a time. Restore only this test copy.
            for _ in range(2):
                with disk.open("r+b") as f:
                    f.seek(at)
                    value = f.read(1)[0]
                    f.seek(at)
                    f.write(bytes([value ^ 1]))
                os.utime(disk, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                if _ == 0:
                    w.call("preview", row=row, error="source_changed")
            check(w.call("preview", row=row)["sha256"] == first["sha256"], "restored preview")
        check(digest(disk) == original, "restored test image")
        return dict(source_bytes=stat.st_size, preview_bytes=verified, rejected_export_bytes=rejected,
                    sha256=first["sha256"], image=original, checked_entry_blocks=2)
    finally:
        w.close()


def cancel_burst(exe, scratch):
    scratch.mkdir()
    disk = scratch / "slow.img"
    exfat(disk, 3, min_clusters=65536)
    with disk.open("ab") as f:
        f.truncate(512 << 20)
    packet = b"".join(frame(i, "preview", row=1) for i in range(2, 12)) + frame(1, "cancel")
    expected = {1: "cancelled", 10: "busy", 11: "busy"}
    expected.update({i: "invalid_session" for i in range(2, 10)})
    trials = []
    for run_id in range(5):
        w = Worker(exe)
        deadline = Timer(15, w.proc.kill)
        deadline.start()
        try:
            start_reads = w.reads()
            w.proc.stdin.write(frame(1, "scan", image=str(disk), sector=512, offset=0,
                                     output=str(scratch / str(run_id)), limit=5000, png=False,
                                     jpeg=False, office=False, log=False, assemble=False))
            w.proc.stdin.flush()
            limit = time.monotonic() + 8
            while w.reads() - start_reads < 4 << 20:
                check(time.monotonic() < limit, "scan did not start")
                time.sleep(0.001)
            before = time.perf_counter()
            w.proc.stdin.write(packet)
            w.proc.stdin.flush()
            results = {}
            while len(results) < 11:
                event = w.receive()
                if event["done"]:
                    i = event["id"]
                    check(i not in results and i in expected, i)
                    results[i] = event["error"]
                    if i == 1:
                        elapsed = (time.perf_counter() - before) * 1000
            check(results == expected, results)
            check(elapsed <= 100, ("cancel latency in ms", elapsed))
            w.seq = 11
            w.call("preview", row=1, error="invalid_session")
            trials.append(dict(cancel_ms=elapsed, responses=results))
        finally:
            try:
                w.close()
            finally:
                deadline.cancel()
    return trials


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("previous", type=Path)
    p.add_argument("current", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    dest = args.output.resolve()
    dest.mkdir()
    report = {}
    for fs in ("fat32", "exfat"):
        results = {}
        for tag, exe in (("previous", args.previous), ("current", args.current)):
            result = run(exe.resolve(strict=True), dest / (fs + "-" + tag), fs, tag == "current")
            results[tag] = result
            print(fs, tag, result, flush=True)
        for key in ("image", "sha256"):
            check(results["previous"][key] == results["current"][key], key)
        report[fs] = results
    save(dest / "results.json", report)
    save(dest / "cancel.json", cancel_burst(args.current.resolve(strict=True), dest / "cancel"))


if __name__ == "__main__":
    main()
