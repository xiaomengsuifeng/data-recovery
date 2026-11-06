import hashlib
import io
from pathlib import Path
import random
import struct
import tempfile
import unittest
from unittest.mock import patch

from recovery_core import carving, png_fragments
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from test_carving import BitmapBackend, chunk, make_image, png
from test_free_runs import reference_runs
from test_png_fragments import original


def expected_trials(bitmap, volume, start, run_end, radius):
    """Independent per-cluster oracle for the established two-extent search."""
    first = volume.start + ((start - volume.start) // volume.cluster_size + 1) * volume.cluster_size
    cuts = range(first, min(run_end, start + png_fragments.MAX_BYTES - 1) + 1, volume.cluster_size)
    chosen_cuts = [cut for cut in cuts[:8] if cut - start >= 33]
    if not chosen_cuts:
        return [], False
    runs = reference_runs(bitmap, volume)
    tails = [(at, end) for begin, end in runs for at in range(begin, end, volume.cluster_size)
             if start - radius <= at < start + radius and not start <= at < first]
    limited = (len(cuts) > 8 or len(tails) > 128
               or any(begin < start - radius or end > start + radius for begin, end in runs))
    tails.sort(key=lambda pair: (abs(pair[0] - start), pair[0]))
    trials = []
    for tail, end in tails[:128]:
        for cut in chosen_cuts:
            if start <= tail <= cut:
                continue
            amount = min(end - tail, png_fragments.MAX_BYTES - (cut - start))
            if tail < start:
                amount = min(amount, start - tail)
            if amount > 0:
                trials.append([[start, cut - start], [tail, amount]])
    return trials, limited


class PngSearchWindowTests(unittest.TestCase):
    def assert_search(self, bitmap, volume, start, run_end, radius):
        expected, limited = expected_trials(bitmap, volume, start, run_end, radius)
        trials = []

        def reject(view, *args, **kwargs):
            trials.append(view.extents)
            raise carving.InvalidPng('Test each attempted view without source payload I/O.')

        # Header validation reads from the physical stream; attempted views are
        # checked separately against an oracle that never calls free_runs.
        stream = io.BytesIO(png()[:33])
        stream.seek = lambda offset: None
        budget = [1024]
        with patch.object(carving, 'inspect_png', side_effect=reject), \
                patch.object(png_fragments, 'RADIUS', radius):
            actual = png_fragments.reconstruct(stream, start, run_end, volume, bitmap, budget)
        self.assertEqual(actual, (None, False, limited))
        self.assertEqual(trials, expected)
        self.assertEqual(budget, [1024 - 33])

    def test_random_geometry_and_allocation_match_per_cluster_oracle(self):
        rng = random.Random(20261107)
        for case in range(200):
            count = rng.choice((8, 9, 127, 1025, 4097))
            cluster_size = rng.choice((512, 4096, 65536))
            volume = carving.Geometry(rng.randrange(8192), cluster_size, count)
            bitmap = bytearray(rng.randbytes((count + 7) // 8))
            head = rng.randrange(count - 1)
            bitmap[head // 8] &= ~(1 << (head % 8))
            start = volume.start + head * cluster_size + rng.randrange(cluster_size - 33)
            run_end = next(end for begin, end in reference_runs(bitmap, volume) if begin <= start < end)
            with self.subTest(case=case, clusters=count, cluster_size=cluster_size):
                self.assert_search(bytes(bitmap), volume, start, run_end, rng.choice((4, 256)) * cluster_size)

    def test_uniform_maps_edges_padding_and_tail_limit(self):
        for pattern in (b'\0', b'\xff', b'\x55'):
            for count in (7, 8, 9, 255, 256, 257, 4097):
                volume = carving.Geometry(1536, 512, count)
                for head in (0, count // 2, count - 2):
                    bitmap = bytearray(pattern * ((count + 7) // 8))
                    bitmap[head // 8] &= ~(1 << (head % 8))
                    start = volume.start + head * 512
                    run_end = next(end for begin, end in reference_runs(bitmap, volume) if begin <= start < end)
                    with self.subTest(pattern=pattern.hex(), count=count, head=head):
                        self.assert_search(bytes(bitmap), volume, start, run_end, 256 * 512)

    def test_distant_free_space_still_marks_search_limited(self):
        volume = carving.Geometry(17, 512, 200)
        start = volume.start + 100 * 512
        for distant in (None, 0, 199):
            bitmap = bytearray(b'\xff' * 25)
            for cluster in (100, 102) if distant is None else (100, 102, distant):
                bitmap[cluster // 8] &= ~(1 << (cluster % 8))
            with self.subTest(distant=distant):
                self.assert_search(bytes(bitmap), volume, start, start + 512, 4 * 512)

    def test_warning_search_crosses_windows_without_using_padding_bits(self):
        volume = carving.Geometry(19, 512, 200003)
        head = 70000
        start = volume.start + head * 512 + 17
        for distant in (None, 0, volume.cluster_count - 1):
            bitmap = bytearray(b'\xff' * ((volume.cluster_count + 7) // 8))
            bitmap[-1] &= 7  # The five unused final bits must not imply free space.
            for cluster in (head,) if distant is None else (head, distant):
                bitmap[cluster // 8] &= ~(1 << (cluster % 8))
            with self.subTest(distant=distant):
                self.assert_search(bytes(bitmap), volume, start, start - 17 + 512, 4 * 512 + 19)

    def test_cancel_during_distant_space_check(self):
        volume = carving.Geometry(19, 512, 200003)
        start = volume.start + 70000 * 512
        bitmap = bytearray(b'\xff' * ((volume.cluster_count + 7) // 8))
        bitmap[70000 // 8] &= ~(1 << (70000 % 8))
        calls = []
        control = TaskControl()
        original_query = carving.free_runs_in_range

        def query(bitmap, volume, lower, upper):
            calls.append((lower, upper))
            if len(calls) == 2:
                control.cancelled.set()
            return original_query(bitmap, volume, lower, upper)

        stream = io.BytesIO(png()[:33])
        stream.seek = lambda offset: None
        with patch.object(carving, 'free_runs_in_range', side_effect=query), \
                task_scope(control), self.assertRaises(OperationCancelled):
            png_fragments.reconstruct(stream, start, start + 512, volume, bytes(bitmap), [1024])
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(upper <= start - png_fragments.RADIUS for lower, upper in calls))

    def test_real_candidates_at_radius_edges_and_tail_continuation(self):
        data = original()
        prefix = data[:33] + chunk(b'tEXt', b'k\0' + b'x' * (512 - 33 - 12 - 2))
        data = prefix + data[33:]
        radius = png_fragments.RADIUS
        for distance, found in ((-radius - 512, False), (-radius, True), (-1024, True),
                                (radius - 512, True), (radius, False), (radius + 512, False)):
            with self.subTest(distance=distance), tempfile.TemporaryDirectory() as temporary:
                image = make_image(Path(temporary) / 'image.img', sectors=1)
                sectors = 24 * 1024 * 1024 // 512
                head = 8 * 1024 * 1024
                tail = head + distance
                with image.open('r+b') as stream:
                    stream.seek(3 * 512 + 40)
                    stream.write(struct.pack('<Q', sectors))
                    stream.truncate((3 + sectors) * 512)
                    for at, payload in ((head, prefix), (tail, data[512:])):
                        stream.seek(3 * 512 + at)
                        stream.write(payload)
                bitmap = bytearray(b'\xff' * (sectors // 8))
                for cluster in (head // 512, tail // 512, tail // 512 + 1):
                    bitmap[cluster // 8] &= ~(1 << (cluster % 8))
                backend = BitmapBackend(bytes(bitmap))
                before = hashlib.sha256(image.read_bytes()).hexdigest()
                items, summary = carving.scan_png(image, 3, 512, backend=backend,
                                                  max_candidates=2, reassemble=True)
                self.assertEqual(len(items), int(found))
                if found:
                    self.assertEqual(items[0]['carving']['sha256'], hashlib.sha256(data).hexdigest())
                    self.assertEqual(items[0]['carving']['extents'],
                                     [[3 * 512 + head, 512], [3 * 512 + tail, len(data) - 512]])
                    output = io.BytesIO()
                    carving.extract_png(image, 3, 512, items[0], output, backend=backend)
                    self.assertEqual(output.getvalue(), data)
                self.assertEqual(summary['limited_searches'], int(distance < -radius or distance + 1024 > radius))
                self.assertEqual(hashlib.sha256(image.read_bytes()).hexdigest(), before)

    def test_truncated_bitmap_and_cancel_propagate(self):
        volume = carving.Geometry(0, 512, 8193)
        for bitmap, error in ((b'\0', RecoveryError), (bytes(1025), OperationCancelled)):
            control = TaskControl()
            if error is OperationCancelled:
                control.cancelled.set()
            with self.subTest(error=error.__name__), task_scope(control), self.assertRaises(error):
                png_fragments.reconstruct(io.BytesIO(png()[:33]), 0, 512, volume, bitmap, [1024])


if __name__ == '__main__':
    unittest.main()
