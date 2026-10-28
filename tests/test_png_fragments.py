import copy
import hashlib
import io
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch
import zlib

from recovery_core import carving, png_fragments
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.preview import preview
from recovery_core.service import scan, recover, resume_scan
from test_carving import BitmapBackend, make_image, png, chunk


def original(seed=1):
    rng = random.Random(seed)
    pixels = b''.join(b'\0' + rng.randbytes(16 * 3) for _ in range(16))
    return png(width=16, height=16, payload=zlib.compress(pixels))


class PngFragmentsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = original()
        self.image = self.root / 'source.img'
        self.start, self.tail = 10 * 512, 20 * 512
        self.backend = BitmapBackend(b'\x01' + bytes(127))
        self.create()

    def create(self, *, tail=None, data=None):
        tail = self.tail if tail is None else tail
        data = self.data if data is None else data
        make_image(self.image, [(self.start, data[:512]), (self.start + 512, b'X' * 512),
                               (tail, data[512:])], offset=0, sectors=1024)

    def scan(self, reassemble=True):
        return carving.scan_png(self.image, 0, 512, backend=self.backend, max_candidates=100,
                                reassemble=reassemble)

    def test_forward_and_backward_fragments_exactly_match(self):
        for tail in (self.tail, 2 * 512):
            with self.subTest(tail=tail):
                self.create(tail=tail)
                before = hashlib.sha256(self.image.read_bytes()).hexdigest()
                items, summary = self.scan()
                self.assertEqual(len(items), 1)
                self.assertEqual(summary['reconstructed_count'], 1)
                self.assertTrue(summary['limited_searches'])
                self.assertEqual(items[0]['carving']['sha256'], hashlib.sha256(self.data).hexdigest())
                output = io.BytesIO()
                carving.extract_png(self.image, 0, 512, items[0], output, backend=self.backend)
                self.assertEqual(output.getvalue(), self.data)
                self.assertEqual(hashlib.sha256(self.image.read_bytes()).hexdigest(), before)

    def test_disabled_option_preserves_contiguous_only_behavior(self):
        self.assertFalse(self.scan(False)[0])
        self.create(data=self.data[:512] + self.data[512:], tail=self.start + 512)
        # create() deliberately writes unrelated middle bytes before its tail.
        self.assertEqual(self.scan(False)[0][0]['size'], len(self.data))

    def test_bad_crc_and_allocated_tail_are_excluded(self):
        damaged = bytearray(self.data)
        damaged[-15] ^= 1
        self.create(data=damaged)
        self.assertFalse(self.scan()[0])
        self.create()
        bitmap = bytearray(self.backend.bitmap)
        bitmap[20 // 8] |= 1 << (20 % 8)
        self.backend.bitmap = bytes(bitmap)
        self.assertFalse(self.scan()[0])

    def test_ambiguous_content_is_rejected_identical_content_deduplicates(self):
        # An ancillary chunk ends exactly at a cluster boundary; two distinct
        # subsequent IDAT chunks both pass CRC, so provenance is ambiguous.
        header = self.data[:33] + chunk(b'tEXt', b'key\0' + b'a' * (512 - 33 - 12 - 4))
        first, second = header + original(1)[33:], header + original(2)[33:]
        self.create(data=first)
        with self.image.open('r+b') as stream:
            stream.seek(30 * 512)
            stream.write(second[512:])
        items, summary = self.scan()
        self.assertFalse(items)
        self.assertEqual(summary['ambiguous_headers'], 1)
        with self.image.open('r+b') as stream:
            stream.seek(30 * 512)
            stream.write(first[512:])
        self.assertEqual(len(self.scan()[0]), 1)

    def test_tampered_descriptor_and_changed_source_refused(self):
        item = self.scan()[0][0]
        for spans in ([[[self.start, 512], [self.start + 1, len(self.data) - 512]]],
                      [[[self.start, 512], [self.tail, 0]]],
                      [[[True, 512], [self.tail, len(self.data) - 512]]]):
            bad = copy.deepcopy(item)
            bad['carving']['extents'] = spans[0]
            with self.subTest(spans=spans), self.assertRaises(RecoveryError):
                carving.validate_candidate(bad)
        bad = copy.deepcopy(item)
        bad['carving']['extents'][1][0] += 1
        with self.assertRaises(RecoveryError):
            carving.extract_png(self.image, 0, 512, bad, io.BytesIO(), backend=self.backend)
        with self.image.open('r+b') as stream:
            stream.seek(self.tail + 10)
            stream.write(b'changed')
        with self.assertRaises(RecoveryError):
            carving.extract_png(self.image, 0, 512, item, io.BytesIO(), backend=self.backend)

    def test_budget_short_read_and_cancel_fail_closed(self):
        volume = carving.geometry(self.image, 0, 512)
        with self.image.open('rb') as stream, self.assertRaises(RecoveryError):
            png_fragments.reconstruct(stream, self.start, volume.end, volume, self.backend.bitmap, [0])
        with self.assertRaises(RecoveryError):
            png_fragments.ExtentReader(io.BytesIO(b'x'), [[0, 2]]).read(2)
        control = TaskControl()
        control.cancelled.set()
        with task_scope(control), self.assertRaises(OperationCancelled):
            self.scan()

    def test_scan_resume_preview_and_export(self):
        session = self.root / 'session'
        control = TaskControl()
        def update(event):
            if event['phase'] == 'carving' and event['completed'] > 32768:
                control.cancelled.set()
        control.progress = update
        with patch.object(carving, 'SCAN_BLOCK', 4096), task_scope(control), self.assertRaises(OperationCancelled):
            scan(self.image, session, backend=self.backend, deep_png=True, reassemble_png=True)
        report = resume_scan(session, backend=self.backend)
        item = report['candidates'][0]
        shown = preview(session, item['id'], backend=self.backend)
        self.assertEqual(shown['data'], self.data)
        self.assertIn('PNG 碎片', shown['note'])
        self.assertNotIn('JPEG', shown['note'])
        result = recover(session, self.root / 'recovered', backend=self.backend)
        saved = result['results'][0]
        self.assertEqual(saved['status'], 'exported_unverified')
        self.assertEqual((self.root / 'recovered' / saved['saved_path']).read_bytes(), self.data)

    def test_checkpoint_reconstruction_mode_cannot_change(self):
        with patch.object(carving, 'partial', return_value={'reassemble': True}), self.assertRaises(RecoveryError):
            self.scan(False)
