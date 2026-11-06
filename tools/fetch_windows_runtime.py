#!/usr/bin/env python3
"""Download locked upstream runtime/source archives for the offline builder."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import errno
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def _open_cached_archive(path):
    for attempt in range(5):
        try:
            return path.open("rb")
        except PermissionError as error:
            # A competing Windows rename can expose the destination before its
            # DELETE handle closes. CRT open reports that sharing conflict as
            # EACCES without winerror. Persistent denial still fails unchanged.
            if (os.name != "nt" or error.errno != errno.EACCES
                    or getattr(error, "winerror", None) not in (None, 32, 33) or attempt == 4):
                raise
            time.sleep(.01 * 2 ** attempt)


def fetch(item, cache):
    destination = cache / item["filename"]
    expected = item["sha256"]
    def verified_existing():
        with _open_cached_archive(destination) as existing:
            actual = hashlib.file_digest(existing, "sha256").hexdigest()
        if destination.stat().st_size == item["size"] and actual == expected:
            return destination.name + " already verified"
        raise ValueError("Existing archive does not match lock: " + destination.name)
    if destination.exists():
        return verified_existing()
    digest, length = hashlib.sha256(), 0
    request = urllib.request.Request(item["url"], headers={"User-Agent": "ShiHui-build/0.2.0"})
    fd, name = tempfile.mkstemp(prefix=destination.name + ".", suffix=".incomplete", dir=cache)
    part = Path(name)
    try:
        with os.fdopen(fd, "wb") as target, urllib.request.urlopen(request, timeout=60) as source:
            while block := source.read(1024 * 1024):
                length += len(block)
                if length > item["size"]:
                    raise ValueError("Archive exceeded expected length")
                digest.update(block)
                target.write(block)
        if length != item["size"] or digest.hexdigest() != expected:
            raise ValueError("Downloaded archive does not match lock: " + destination.name)
        try:
            # Publish without replacing a concurrent download or other file.
            # Windows rename is exclusive; POSIX rename would overwrite it.
            if os.name == "nt":
                os.rename(part, destination)
            else:
                os.link(part, destination)
        except FileExistsError:
            return verified_existing()
        return destination.name + " verified"
    finally:
        # Only this attempt owns this name. Preserve legacy/other partials.
        part.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / "artifacts/downloads")
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    lock = json.loads((ROOT / "tools/runtime-lock.json").read_text())
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fetch, item, args.cache) for item in lock["archives"]]
        for future in as_completed(futures):
            print(future.result(), flush=True)
