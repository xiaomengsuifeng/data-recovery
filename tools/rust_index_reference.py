"""Independent offline D3/P6 oracle. Builds no session, opens no database."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

from rust_baseline import save

SEED = 20261216
COUNTS = (100_000, 1_000_000)
PREFIX = "中文"
SUBSTRING = "sumé"


def candidate(index):
    mixed = (1_664_525 * index + 1_013_904_223 + SEED) & 0xffff_ffff
    names = ["中文", "文書", "Книга", "résumé", "Report", "문서"]
    name = f"{names[mixed % 6]}-{mixed % 5000:04d}.txt"
    folder = ("目录" * 60 if index % 103 == 0 else f"group-{index % 89:02d}")
    path = None if index % 37 == 0 else f"/{folder}/{name}"
    return path, mixed % 8192


def normalized(path):
    return path.rsplit("/", 1)[-1].lower() if path else ""


def ordering(count, mode):
    # This reference intentionally uses an in-memory Python sort. It runs
    # outside the measured Rust index and has no access to its output.
    def key(i):
        path, size = candidate(i)
        return size if mode == "size_desc" else normalized(path)

    indices = range(count)
    if mode in ("prefix", "substring"):
        def matches(i):
            name = key(i)
            return name.startswith(PREFIX) if mode == "prefix" else SUBSTRING in name
        indices = filter(matches, indices)
    return sorted(indices, key=lambda i: (key(i), i), reverse=mode == "size_desc")


def summarize(count):
    stream = hashlib.sha256()
    missing = long_paths = 0
    for i in range(count):
        path, size = candidate(i)
        stream.update(f"{i:064x}|{size}|{path or ''}\n".encode())
        missing += path is None
        long_paths += path is not None and len(path) >= 120
    result = dict(count=count, unknown=missing, long_paths=long_paths, input_sha256=stream.hexdigest())
    for mode in ("name", "size_desc", "prefix", "substring"):
        ordered = ordering(count, mode)
        digest = hashlib.sha256()
        for i in ordered:
            digest.update(f"{i:064x}\n".encode())
        result[mode] = dict(rows=len(ordered), ordered_ids_sha256=digest.hexdigest())
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = {"seed": SEED, "scope": "offline_reference_only", "sets": [summarize(n) for n in COUNTS]}
    save(args.output, data)
    print([row["input_sha256"] for row in data["sets"]])


if __name__ == "__main__":
    main()
