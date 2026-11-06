import hashlib
import io
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import Mock, patch
import zlib

from recovery_core import carving, jpeg, service
from recovery_core.common import RecoveryError, read_json, write_json
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from test_carving import BitmapBackend, make_image, png
from test_jpeg import minimal_jpeg, segment


class CarvingOutputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        rng = random.Random(691)
        pixels = b''.join(b'\0' + rng.randbytes(256 * 3) for _ in range(192))
        base_jpeg = minimal_jpeg()
        payloads = {
            'png': png(width=256, height=192, payload=zlib.compress(pixels)),
            'jpeg': base_jpeg[:2] + segment(0xe1, b'padding' * 8000) * 3 + base_jpeg[2:],
        }
        self.samples = []
        self.backend = BitmapBackend(b'\x01' + bytes(127))
        start, cut, tail = 2048, 65536, 131072
        for kind, payload in payloads.items():
            for fragmented in (False, True):
                image = self.root / f'{kind}-{fragmented}.img'
                extents = [[start, cut], [tail, len(payload) - cut]] if fragmented else [[start, len(payload)]]
                placements = [(start, payload[:cut]), (tail, payload[cut:])] if fragmented else [(start, payload)]
                make_image(image, placements, offset=0, sectors=1024)
                if kind == 'png':
                    item = dict(inode=None, kind='file', size=len(payload), original_path=None,
                                observed_path=carving.observed_path(start), path_evidence='content_only',
                                recovery_method='png_carving', carving=dict(format='png', image_offset=start,
                                    sha256=hashlib.sha256(payload).hexdigest(), allocation='unallocated_clusters',
                                    validation='chunk_structure_and_crc'))
                    if fragmented:
                        item['carving'].update(extents=extents, reconstructed=True)
                else:
                    item = jpeg._candidate(start, jpeg.inspect_jpeg(payload), extents)
                self.samples.append((image, payload, item))

    def extract(self, image, item, output):
        service.extract_candidate(image, 0, 512, item, output, backend=self.backend)

    def test_contiguous_and_fragmented_exports_match_original_bytes(self):
        for image, payload, item in self.samples:
            with self.subTest(image=image.name):
                before = hashlib.sha256(image.read_bytes()).digest()
                output = io.BytesIO()
                self.extract(image, item, output)
                self.assertEqual(output.getvalue(), payload)
                self.assertEqual(hashlib.sha256(image.read_bytes()).digest(), before)

    def test_short_write_stops_before_later_blocks(self):
        class ShortWriter(io.BytesIO):
            calls = 0

            def write(self, value):
                self.calls += 1
                return super().write(value[:17] if self.calls == 2 else value)

        for image, payload, item in self.samples:
            with self.subTest(image=image.name):
                output = ShortWriter()
                with self.assertRaisesRegex(RecoveryError, 'Short write'):
                    self.extract(image, item, output)
                self.assertEqual(output.calls, 2)
                self.assertEqual(output.getvalue(), payload[:65536 + 17])

    def test_no_progress_and_invalid_write_counts_fail_immediately(self):
        for image, _, item in self.samples:
            for count in (None, 0, -1, 65537):
                with self.subTest(image=image.name, count=count):
                    output = Mock()
                    output.write.return_value = count
                    with self.assertRaisesRegex(RecoveryError, 'Short write'):
                        self.extract(image, item, output)
                    self.assertEqual(output.write.call_count, 1)

    def test_output_error_is_not_hidden(self):
        for image, _, item in self.samples:
            with self.subTest(image=image.name):
                output = Mock()
                output.write.side_effect = [65536, OSError('disk full')]
                with self.assertRaisesRegex(OSError, 'disk full'):
                    self.extract(image, item, output)
                self.assertEqual(output.write.call_count, 2)

    def test_cancellation_stops_between_output_blocks(self):
        for image, payload, item in self.samples:
            with self.subTest(image=image.name):
                control = TaskControl()

                class CancellingWriter(io.BytesIO):
                    def write(self, value):
                        written = super().write(value)
                        control.cancelled.set()
                        return written

                output = CancellingWriter()
                with task_scope(control), self.assertRaises(OperationCancelled):
                    self.extract(image, item, output)
                self.assertEqual(output.getvalue(), payload[:65536])

    def test_recovery_report_preserves_partial_output_and_write_error(self):
        original_extract = service.extract_candidate

        def short_extract(image, offset, sector, candidate, output, *, backend):
            class ShortWriter:
                def write(self, value):
                    return output.write(value[:17])

            return original_extract(image, offset, sector, candidate, ShortWriter(), backend=backend)

        for image, payload, item in self.samples:
            with self.subTest(image=image.name):
                session = self.root / (image.stem + '-session')
                report = service.scan(image, session, backend=self.backend)
                item = dict(item, id='a' * 24)
                report['candidates'] = [item]
                # Replace only this test-created empty session report.
                (session / 'session.json').unlink()
                write_json(session / 'session.json', report)
                destination = self.root / (image.stem + '-export')
                with patch.object(service, 'extract_candidate', side_effect=short_extract):
                    recovered = service.recover(session, destination, backend=self.backend)
                saved, = recovered['results']
                self.assertEqual(recovered['exported_unverified_count'], 0)
                self.assertEqual(recovered['partial_count'], 1)
                self.assertTrue(any('Short write' in warning for warning in saved['warnings']))
                self.assertEqual((destination / saved['saved_path']).read_bytes(), payload[:17])
                self.assertEqual(saved['sha256'], hashlib.sha256(payload[:17]).hexdigest())
                self.assertEqual(read_json(destination / 'recovery.json'), recovered)


if __name__ == '__main__':
    unittest.main()
