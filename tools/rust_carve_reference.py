"""Run one P4 search using the verified release's Python and the release modules."""
import json
from pathlib import Path
import sys
import time


def main():
    from recovery_core import carving, jpeg, office
    from recovery_core.tsk import Tsk
    root = Path(sys.executable).resolve().parents[1]
    for module in (carving, jpeg, office):
        if Path(module.__file__).resolve().parent != root/"src/recovery_core":
            raise RuntimeError("unexpected engine")
    image = Path(sys.argv[1])
    offset = int(sys.argv[2])
    backend = Tsk(root/"vendor/tsk/bin", timeout=300)
    results = {}
    cpu = time.process_time()
    start = time.perf_counter()
    for name, scan in [("png", carving.scan_png), ("jpeg", jpeg.scan_jpeg), ("office", office.scan_office)]:
        at = time.perf_counter()
        rows, report = scan(image, offset, 512, backend=backend, max_candidates=10000)
        results[name] = dict(seconds=time.perf_counter()-at, report=report, candidates=[
            [r["carving"]["image_offset"], r["size"], r["carving"]["sha256"]] for r in rows])
    print(json.dumps(dict(seconds=time.perf_counter()-start, cpu=time.process_time()-cpu, formats=results)))


if __name__ == "__main__":
    main()
