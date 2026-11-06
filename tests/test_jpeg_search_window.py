import hashlib
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from recovery_core import jpeg
from recovery_core.carving import free_runs
from test_carving import BitmapBackend, make_image
from test_jpeg import minimal_jpeg, segment


def full_volume_reference(bitmap, volume, start, end):
    """Old reconstruction scope: skip earlier runs but retain their real ends."""
    for lower, upper in free_runs(bitmap, volume):
        if upper > start:
            yield max(lower, start), upper


class JpegSearchWindowTests(unittest.TestCase):
    def test_window_preserves_candidates_budgets_and_radius_boundaries(self):
        source = minimal_jpeg()
        prefix = source[:-3]
        prefix = prefix[:2] + segment(0xe1, bytes(512 - len(prefix) - 4)) + prefix[2:]
        original = prefix + source[-3:]
        expected_hash = hashlib.sha256(original).hexdigest()
        sectors = 64 * 1024 * 1024 // 512
        head = 16 * 1024 * 1024
        # Backward tails, both 4 MiB radius edges, and the ordered-run 32 MiB edge.
        for distance, recovered in ((-4 * 1024 * 1024 - 512, False),
                                    (-4 * 1024 * 1024, True), (-1024, True),
                                    (4 * 1024 * 1024 - 512, True),
                                    (4 * 1024 * 1024, True),
                                    (32 * 1024 * 1024, True),
                                    (32 * 1024 * 1024 + 512, False)):
            with self.subTest(distance=distance), tempfile.TemporaryDirectory() as temporary:
                image = make_image(Path(temporary) / 'source.img', sectors=1)
                tail = head + distance
                with image.open('r+b') as stream:
                    stream.seek(3 * 512 + 40)
                    stream.write(struct.pack('<Q', sectors))
                    stream.truncate((3 + sectors) * 512)
                    for at, data in ((head, prefix), (tail, source[-3:])):
                        stream.seek(3 * 512 + at)
                        stream.write(data)
                bitmap = bytearray(b'\xff' * (sectors // 8))
                for at in (head, tail):
                    cluster = at // 512
                    bitmap[cluster // 8] &= ~(1 << (cluster % 8))
                results = []
                for enumerator in (full_volume_reference, jpeg.free_runs_in_range):
                    checkpoints = []
                    with patch.object(jpeg, 'free_runs_in_range', enumerator), \
                            patch.object(jpeg, 'save_partial', side_effect=lambda value, **kw: checkpoints.append(value)):
                        result = jpeg.scan_jpeg(image, 3, 512, backend=BitmapBackend(bytes(bitmap)),
                                                max_candidates=2, reassemble=True)
                    results.append((result, checkpoints))
                self.assertEqual(results[0], results[1])
                rows = results[1][0][0]
                self.assertEqual(len(rows), int(recovered))
                if recovered:
                    self.assertEqual(rows[0]['carving']['sha256'], expected_hash)

    def test_free_tail_can_continue_beyond_the_start_search_radius(self):
        # One free run crosses both window edges. Clipping the starts must not
        # clip a chosen tail's readable suffix to the 4 MiB start radius.
        from recovery_core.carving import Geometry, free_runs_in_range
        mib = 1024 * 1024
        volume = Geometry(1536, 512, 80 * mib // 512)
        start = volume.start + 32 * mib
        bitmap = bytes((volume.cluster_count + 7) // 8)
        ranges = list(free_runs_in_range(bitmap, volume, start - 4 * mib,
                                         start + 4 * mib + jpeg.REASSEMBLY_BYTES))
        tail = start + 4 * mib - 512
        end = ranges[0][1]
        self.assertEqual(min(end - tail, jpeg.REASSEMBLY_BYTES - 512), jpeg.REASSEMBLY_BYTES - 512)
