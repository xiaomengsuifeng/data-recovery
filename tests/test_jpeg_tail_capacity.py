"""Independent JPEG samples at the two-fragment reconstruction byte boundary."""
import copy
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from recovery_core import jpeg
from recovery_core.carving import Geometry
from recovery_core.common import RecoveryError, read_json, sha256_file
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.journal import run_stage
from test_jpeg import minimal_jpeg, segment


def jpeg_with_size(size):
    original = minimal_jpeg()
    remaining = size - len(original)
    parts = []
    while remaining:
        # Short, differently sized initial segments make incorrect cluster cuts
        # fail marker validation instead of replacing opaque APP payload bytes.
        amount = min(remaining, 257 + len(parts) if len(parts) < 32 else 65537)
        if 0 < remaining - amount < 4:
            amount -= 4 - (remaining - amount)
        if amount < 4:
            raise ValueError('Sample needs room for a complete application segment')
        parts.append(segment(0xe1, bytes(amount - 4)))
        remaining -= amount
    return original[:2] + b''.join(parts) + original[2:]


class JpegTailCapacityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.image = self.root / 'source.img'
        self.tail = 8192

    def prepare(self, original, split):
        # Extra free head clusters contain unrelated zero bytes. Physical-order
        # concatenation is invalid; only the actual two-fragment cut can match.
        size = max(1024 * 1024, 8 * len(original))
        size = (size + 511) // 512 * 512
        self.volume = Geometry(0, 512, size // 512)
        self.bitmap = bytearray(b'\xff' * ((self.volume.cluster_count + 7) // 8))
        self.last_cluster = (self.tail + len(original) - split - 1) // 512
        for cluster in [*range(10), *range(self.tail // 512, self.last_cluster + 1)]:
            self.bitmap[cluster // 8] &= ~(1 << (cluster % 8))
        with self.image.open('wb') as stream:
            stream.truncate(size)
            stream.write(original[:split])
            stream.seek(self.tail)
            stream.write(original[split:])

    def source(self):
        return patch.multiple(jpeg, geometry=lambda *args: self.volume,
                              allocation_bitmap=lambda *args: bytes(self.bitmap),
                              identify=lambda *args: 'ntfs')

    def scan(self):
        return jpeg.scan_jpeg(self.image, 0, 512, backend=None,
                              max_candidates=5, reassemble=True)

    def assert_candidate(self, rows, original, split):
        self.assertEqual(len(rows), 1)
        candidate = rows[0]
        self.assertEqual(candidate['size'], len(original))
        self.assertEqual(candidate['carving']['sha256'], hashlib.sha256(original).hexdigest())
        self.assertEqual(candidate['carving']['extents'], [[0, split], [self.tail, len(original) - split]])
        self.assertTrue(candidate['carving']['reconstructed'])
        jpeg.validate_candidate(candidate)
        return candidate

    def test_default_near_eight_mib_limit_scans_and_extracts_exact_original(self):
        original = jpeg_with_size(jpeg.REASSEMBLY_BYTES - 1)
        self.assertEqual(jpeg.inspect_jpeg(original)['size'], len(original))
        self.prepare(original, 512)
        before = sha256_file(self.image)
        with self.source():
            rows, _ = self.scan()
            candidate = self.assert_candidate(rows, original, 512)
            output = io.BytesIO()
            jpeg.extract_jpeg(self.image, 0, 512, candidate, output, backend=None)
        self.assertEqual(output.getvalue(), original)
        self.assertEqual(sha256_file(self.image), before)

    def test_multiple_head_boundaries_preserve_exact_total_size_limit(self):
        # Smaller budgets exercise each boundary cheaply; the previous test
        # independently exercises the production 8 MiB value.
        limit = 64 * 1024
        inspect = jpeg.inspect_jpeg
        def bounded(data, **kwargs):
            if kwargs.get('baseline_only'):
                self.assertLessEqual(len(data), limit)
            return inspect(data, **kwargs)
        with patch.object(jpeg, 'REASSEMBLY_BYTES', limit), patch.object(jpeg, 'inspect_jpeg', side_effect=bounded):
            for split in (512, 1024, 4096):
                for size in (limit - 1, limit, limit + 1):
                    with self.subTest(split=split, size=size):
                        original = jpeg_with_size(size)
                        self.prepare(original, split)
                        with self.source():
                            rows, _ = self.scan()
                        if size <= limit:
                            self.assert_candidate(rows, original, split)
                        else:
                            self.assertEqual(rows, [])

    def test_missing_free_tail_bytes_are_not_reconstructed(self):
        with patch.object(jpeg, 'REASSEMBLY_BYTES', 64 * 1024):
            original = jpeg_with_size(jpeg.REASSEMBLY_BYTES)
            self.prepare(original, 512)
            self.bitmap[self.last_cluster // 8] |= 1 << (self.last_cluster % 8)
            with self.source():
                rows, _ = self.scan()
            self.assertEqual(rows, [])

    def test_reconstructed_candidate_survives_durable_cancel_and_resume(self):
        with patch.object(jpeg, 'REASSEMBLY_BYTES', 64 * 1024), patch.object(jpeg, 'BLOCK', 512):
            original = jpeg_with_size(jpeg.REASSEMBLY_BYTES)
            self.prepare(original, 512)
            with self.source():
                expected = self.scan()
                self.assert_candidate(expected[0], original, 512)
                control = TaskControl()
                def cancel(event):
                    if event['phase'] == 'jpeg' and event['completed'] >= self.tail:
                        control.cancelled.set()
                control.progress = cancel
                path = self.root / 'progress.json'
                state = dict(schema_version=1, stages={})
                with task_scope(control), self.assertRaises(OperationCancelled):
                    run_stage(state, 'jpeg', path, self.scan)
                saved = read_json(path)
                self.assert_candidate(saved['stages']['jpeg']['partial']['candidates'], original, 512)
                self.assertEqual(run_stage(saved, 'jpeg', path, self.scan), expected)

    def test_cancel_during_extended_tail_read_stops_before_further_reads(self):
        limit = 64 * 1024
        self.prepare(jpeg_with_size(limit), 512)
        control = TaskControl()
        reads = []
        opened = Path.open
        image, tail = self.image, self.tail
        class Input:
            def __init__(self, stream):
                self.stream = stream
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.stream.close()
            def seek(self, at):
                return self.stream.seek(at)
            def read(self, size):
                at = self.stream.tell()
                reads.append((at, size))
                data = self.stream.read(size)
                if at == tail and size > limit - 4096:
                    control.cancelled.set()
                return data
        def open_input(path, *args, **kwargs):
            stream = opened(path, *args, **kwargs)
            return Input(stream) if path == image else stream
        with self.source(), patch.object(jpeg, 'REASSEMBLY_BYTES', limit), \
                patch.object(Path, 'open', open_input), task_scope(control), \
                self.assertRaises(OperationCancelled):
            self.scan()
        self.assertEqual(reads[-1], (self.tail, limit - 512))

    def test_insufficient_validation_budget_retains_no_invented_candidate(self):
        limit = 64 * 1024
        self.prepare(jpeg_with_size(limit), 512)
        saved = dict(candidates=[], cursor=0, checks=0, ambiguous=0, limited=0, budget=limit)
        snapshots = []
        with self.source(), patch.object(jpeg, 'REASSEMBLY_BYTES', limit), \
                patch.object(jpeg, 'partial', return_value=saved), \
                patch.object(jpeg, 'save_partial', side_effect=lambda state, **kw: snapshots.append(copy.deepcopy(state))):
            rows, report = self.scan()
        self.assertEqual(rows, [])
        self.assertGreater(report['limited_searches'], 0)
        self.assertTrue(snapshots)
        self.assertTrue(all(0 <= item['budget'] <= limit for item in snapshots))

    def test_newly_found_candidate_still_rejects_allocation_and_content_changes(self):
        limit = 64 * 1024
        original = jpeg_with_size(limit)
        self.prepare(original, 512)
        with self.source(), patch.object(jpeg, 'REASSEMBLY_BYTES', limit):
            rows, _ = self.scan()
            candidate = self.assert_candidate(rows, original, 512)
            mask = 1 << (self.last_cluster % 8)
            self.bitmap[self.last_cluster // 8] |= mask
            output = io.BytesIO()
            with self.assertRaisesRegex(RecoveryError, 'unallocated'):
                jpeg.extract_jpeg(self.image, 0, 512, candidate, output, backend=None)
            self.assertEqual(output.getvalue(), b'')
            self.bitmap[self.last_cluster // 8] &= ~mask
            with self.image.open('r+b') as stream:
                stream.seek(self.tail + len(original) - 512 - 1)
                stream.write(b'\0')
            with self.assertRaises(RecoveryError):
                jpeg.extract_jpeg(self.image, 0, 512, candidate, output, backend=None)
            self.assertEqual(output.getvalue(), b'')


if __name__ == '__main__':
    unittest.main()
