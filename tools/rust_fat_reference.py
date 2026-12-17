"""P3 reference process. Run only inside the pinned R0 package interpreter."""
from pathlib import Path
import json
import sys
import time


def main():
    from recovery_core import service
    from recovery_core.tsk import Tsk
    image, out = map(Path, sys.argv[1:])
    package = Path(sys.executable).resolve().parents[1]
    if Path(service.__file__).resolve() != package / "src/recovery_core/service.py":
        raise RuntimeError("incorrect reference")
    launches = 0

    def count(event, args):
        nonlocal launches
        if event == "subprocess.Popen":
            launches += 1

    sys.addaudithook(count)
    start = time.perf_counter()
    engine = Tsk(package / "vendor/tsk/bin", timeout=300)
    listing = engine._listing
    timings = []

    def measured(*args, **kwargs):
        at = time.perf_counter()
        try:
            return listing(*args, **kwargs)
        finally:
            timings.append(time.perf_counter()-at)

    engine._listing = measured
    report = service.scan(image, out/"scan", backend=engine)
    scanned = time.perf_counter()
    result = service.recover(out/"scan", out/"export", backend=engine)
    end = time.perf_counter()
    print(json.dumps(dict(scan_s=scanned-start, batch_s=end-scanned, total_s=end-start,
                          launches=launches, initial_s=timings[0], additional_s=sum(timings[1:]),
                          directories=len(timings)-1, traversal=report["metadata_traversal"],
                          candidates=len(report["candidates"]), status=result["status"])))


if __name__ == "__main__":
    main()
