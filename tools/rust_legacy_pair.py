"""Executed by the frozen 0.3.0rc2 interpreter. No oracle paths or hashes."""
import json
from pathlib import Path
import sys

from recovery_core import service
from recovery_core.tsk import Tsk


def main():
    package = Path(sys.executable).resolve().parents[1]
    if Path(service.__file__).resolve() != package / "src/recovery_core/service.py":
        raise RuntimeError("unexpected package import")
    image, out, offset, mode = sys.argv[1:]
    out = Path(out)
    backend = Tsk(package / "vendor/tsk/bin", timeout=120)
    jpeg = mode == "jpeg"
    report = service.scan(Path(image), out / "scan", backend=backend, offset=int(offset),
                          deep_log=mode == "ntfs-log", deep_png=mode == "ntfs-log",
                          deep_jpeg=jpeg, reassemble_jpeg=jpeg)
    if report["status"] != "scanned":
        raise RuntimeError(report["status"])
    if report["candidates"]:
        service.recover(out / "scan", out / "export", backend=backend, candidate_ids=None)
    print(json.dumps(dict(count=len(report["candidates"]), backend=backend.versions)))


if __name__ == "__main__":
    main()
