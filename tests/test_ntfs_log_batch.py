"""A task-local log index preserves independently derived byte evidence."""
import copy
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from recovery_core import ntfs_log, service
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.preview import preview
from test_core import FakeBackend
from test_ntfs_log import LogWriter, MetadataBackend, file_record, filename, nonresident, resident, sample


def batch_sample(root, count=12):
    """Serialize independent historical generations and distinct surviving data."""
    image, single, original, _ = sample(root)
    raw, mft = bytearray(image.read_bytes()), bytearray(single.metadata[0])
    writer, originals = LogWriter(), {}
    for index in range(count):
        number, cluster = 29 + index, 80 + index * 2
        name = f'batch-{index:02d}.txt'
        payload = f'{index:04d} '.encode() + original[5:]
        originals['/' + name] = payload
        current = file_record(number, 5, [filename('reused.bin'), resident(0x80, b'other')])
        mft[number * 1024:(number + 1) * 1024] = current
        historical = file_record(number, 4, [filename(name), nonresident(((cluster, 2),), len(payload))],
                                 used_only=True)
        writer.append(2, historical, number=number)
        writer.append(27, undo=1)
        start = 3 * 512 + cluster * 4096
        raw[start:start + len(payload)] = payload
    raw[3 * 512 + 4 * 4096:3 * 512 + 20 * 4096] = mft
    image.write_bytes(raw)
    return image, MetadataBackend(bytes(mft), writer.finish(), single.bitmap), originals


class NtfsLogBatchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.image, self.backend, self.originals = batch_sample(self.root)
        self.session = self.root / 'scan'
        self.candidates = service.scan(self.image, self.session, backend=self.backend,
                                       offset=3, deep_log=True)['candidates']
        self.assertEqual(len(self.candidates), 12)
        self.backend.calls.clear()

    def batch(self):
        return ntfs_log.ExtractionBatch(self.image, 3, 512, backend=self.backend)

    def test_recover_scans_metadata_once_and_preserves_all_output_bytes(self):
        output = self.root / 'out'
        result = service.recover(self.session, output, backend=self.backend)
        self.assertEqual(result['exported_unverified_count'], 12)
        self.assertEqual(result['source_verification'], 'unchanged')
        for row in result['results']:
            expected = self.originals[row['original_path']]
            self.assertEqual((output / row['saved_path']).read_bytes(), expected)
            self.assertEqual(row['sha256'], hashlib.sha256(expected).hexdigest())
        self.assertEqual(self.backend.calls, [0, 2])

    def test_independent_extract_and_preview_still_revalidate_each_time(self):
        for candidate in self.candidates[:2]:
            output = io.BytesIO()
            ntfs_log.extract_log(self.image, 3, 512, candidate, output, backend=self.backend)
            self.assertEqual(output.getvalue(), self.originals[candidate['original_path']])
        self.assertEqual(self.backend.calls, [0, 2] * 2)
        self.backend.calls.clear()
        for candidate in self.candidates[:2]:
            self.assertEqual(preview(self.session, candidate['id'], self.backend)['text'],
                             self.originals[candidate['original_path']].decode())
        self.assertEqual(self.backend.calls, [0, 2] * 2)

    def test_batches_are_lazy_and_isolated_between_recovery_tasks(self):
        first, second = self.batch(), self.batch()
        self.assertEqual(self.backend.calls, [])
        for batch in (first, second):
            for candidate in self.candidates[:2]:
                batch.extract(candidate, io.BytesIO())
        self.assertEqual(self.backend.calls, [0, 2] * 2)
        self.backend.calls.clear()
        for index in range(2):
            service.recover(self.session, self.root / f'out{index}', backend=self.backend,
                            candidate_ids=[self.candidates[0]['id']])
        self.assertEqual(self.backend.calls, [0, 2] * 2)

    def test_forged_complete_descriptor_is_rejected_without_using_its_ranges(self):
        batch = self.batch()
        candidate = self.candidates[0]
        batch.extract(candidate, io.BytesIO())
        for field in ('path', 'hash', 'extent', 'evidence', 'name', 'reference', 'extra'):
            forged = copy.deepcopy(candidate)
            if field == 'path':
                forged['original_path'] = '/forged.txt'
            elif field == 'hash':
                forged['ntfs_log']['sha256'] = '0' * 64
            elif field == 'extent':
                forged['ntfs_log']['extents'][0]['image_offset'] += 1
            elif field == 'evidence':
                forged['ntfs_log']['evidence_lsns'][-1] += 1
            elif field == 'name':
                forged['observed_path'] += '.forged'
            elif field == 'reference':
                forged['ntfs_log']['record'] += 1
            else:
                forged['unchecked_extra'] = True
            output = io.BytesIO()
            with self.subTest(field=field), self.assertRaises(RecoveryError):
                batch.extract(forged, output)
            self.assertEqual(output.getvalue(), b'')
        self.assertEqual(self.backend.calls, [0, 2])

    def test_source_change_invalidates_batch_even_if_content_is_restored(self):
        batch = self.batch()
        batch.extract(self.candidates[0], io.BytesIO())
        before = self.image.read_bytes()
        with self.image.open('r+b') as source:
            source.seek(-1, 2)
            source.write(b'x')
        for restore in (False, True):
            if restore:
                self.image.write_bytes(before)
            output = io.BytesIO()
            with self.subTest(restored=restore), self.assertRaisesRegex(RecoveryError, '变化'):
                batch.extract(self.candidates[1], output)
            self.assertEqual(output.getvalue(), b'')
        self.assertEqual(self.backend.calls, [0, 2])

    def test_same_bytes_replacement_is_detected_by_file_identity(self):
        batch = self.batch()
        batch.extract(self.candidates[0], io.BytesIO())
        prior = self.image.stat()
        replacement = self.root / 'replacement.img'
        replacement.write_bytes(self.image.read_bytes())
        os.utime(replacement, ns=(prior.st_atime_ns, prior.st_mtime_ns))
        replacement.replace(self.image)
        with self.assertRaisesRegex(RecoveryError, '变化'):
            batch.extract(self.candidates[1], io.BytesIO())

    def test_unreadable_source_permanently_invalidates_prior_evidence(self):
        batch = self.batch()
        batch.extract(self.candidates[0], io.BytesIO())
        detached = self.root / 'detached.img'
        self.image.rename(detached)
        with self.assertRaises(OSError):
            batch.extract(self.candidates[1], io.BytesIO())
        detached.rename(self.image)
        with self.assertRaisesRegex(RecoveryError, '变化'):
            batch.extract(self.candidates[1], io.BytesIO())
        self.assertEqual(self.backend.calls, [0, 2])

    def test_change_during_initial_scan_does_not_publish_an_index(self):
        batch = self.batch()
        scan_log = ntfs_log.scan_log
        def changing(*args, **kwargs):
            result = scan_log(*args, **kwargs)
            with self.image.open('ab') as source:
                source.write(b'x')
            return result
        output = io.BytesIO()
        with patch.object(ntfs_log, 'scan_log', side_effect=changing), self.assertRaisesRegex(RecoveryError, '变化'):
            batch.extract(self.candidates[0], output)
        self.assertEqual(output.getvalue(), b'')
        with patch.object(ntfs_log, 'scan_log') as scan, self.assertRaises(RecoveryError):
            batch.extract(self.candidates[0], io.BytesIO())
        scan.assert_not_called()

    def test_change_during_copy_is_detected_even_when_copied_bytes_match(self):
        batch = self.batch()
        batch.extract(self.candidates[0], io.BytesIO())
        image = self.image
        class MutatingWriter(io.BytesIO):
            def write(self, value):
                with image.open('r+b') as source:
                    source.seek(-1, 2)
                    source.write(b'x')
                return super().write(value)
        with self.assertRaisesRegex(RecoveryError, '变化'):
            batch.extract(self.candidates[1], MutatingWriter())

    def test_copy_digest_is_still_checked_after_descriptor_match(self):
        batch = self.batch()
        batch.extract(self.candidates[0], io.BytesIO())
        with patch.object(ntfs_log, 'copy_ranges', return_value='0' * 64), \
                self.assertRaisesRegex(RecoveryError, '字节'):
            batch.extract(self.candidates[1], io.BytesIO())

    def test_read_and_write_failures_never_return_success(self):
        batch = self.batch()
        batch.extract(self.candidates[0], io.BytesIO())
        with patch.object(Path, 'open', side_effect=OSError('source read failed')), \
                self.assertRaisesRegex(OSError, 'source read failed'):
            batch.extract(self.candidates[1], io.BytesIO())
        class ShortWriter(io.BytesIO):
            def write(self, value):
                return super().write(value[:1])
        with self.assertRaisesRegex(RecoveryError, 'Short write'):
            batch.extract(self.candidates[1], ShortWriter())
        class FailingWriter(io.BytesIO):
            def write(self, value):
                raise OSError('disk full')
        with self.assertRaisesRegex(OSError, 'disk full'):
            batch.extract(self.candidates[1], FailingWriter())
        output = io.BytesIO()
        batch.extract(self.candidates[1], output)
        self.assertEqual(output.getvalue(), self.originals[self.candidates[1]['original_path']])

    def test_recover_preserves_partial_file_and_continues_after_output_error(self):
        original_copy = ntfs_log.copy_ranges
        failed = False
        def copying(source, extents, output=None):
            nonlocal failed
            if output is not None and not failed:
                failed = True
                output.write(b'partial')
                raise OSError('injected disk full')
            return original_copy(source, extents, output)
        destination = self.root / 'partial'
        with patch.object(ntfs_log, 'copy_ranges', side_effect=copying):
            result = service.recover(self.session, destination, backend=self.backend)
        self.assertEqual((result['partial_count'], result['exported_unverified_count']), (1, 11))
        first = result['results'][0]
        self.assertEqual((destination / first['saved_path']).read_bytes(), b'partial')
        self.assertEqual(first['sha256'], hashlib.sha256(b'partial').hexdigest())
        self.assertTrue(any('disk full' in text for text in first['warnings']))
        self.assertEqual(self.backend.calls, [0, 2])

    def test_recover_cancellation_preserves_partial_file_and_stops_batch(self):
        original_copy = ntfs_log.copy_ranges
        def copying(source, extents, output=None):
            if output is not None:
                output.write(b'partial')
                raise OperationCancelled()
            return original_copy(source, extents, output)
        destination = self.root / 'cancelled'
        with patch.object(ntfs_log, 'copy_ranges', side_effect=copying):
            result = service.recover(self.session, destination, backend=self.backend)
        self.assertEqual((result['status'], result['processed_count'], result['partial_count']), ('cancelled', 1, 1))
        self.assertEqual(result['source_verification'], 'not_completed_due_to_cancellation')
        self.assertEqual((destination / result['results'][0]['saved_path']).read_bytes(), b'partial')
        self.assertEqual(self.backend.calls, [0, 2])

    def test_recover_retains_whole_source_check_after_batch_copy(self):
        def progress(event):
            if event['phase'] == 'export' and event['completed'] == 1:
                with self.image.open('r+b') as source:
                    source.seek(-1, 2)
                    source.write(b'x')
        with task_scope(TaskControl(progress=progress)):
            result = service.recover(self.session, self.root / 'changed', backend=self.backend)
        self.assertEqual(result['status'], 'source_changed')
        self.assertEqual(result['source_verification'], 'changed_or_unreadable')
        self.assertEqual(result['exported_unverified_count'], 1)
        self.assertEqual(self.backend.calls, [0, 2])

    def test_cancelled_scan_is_not_cached_and_cancelled_copy_stops(self):
        batch = self.batch()
        with patch.object(ntfs_log, 'scan_log', side_effect=OperationCancelled), self.assertRaises(OperationCancelled):
            batch.extract(self.candidates[0], io.BytesIO())
        batch.extract(self.candidates[0], io.BytesIO())
        control = TaskControl()
        control.cancelled.set()
        output = io.BytesIO()
        with task_scope(control), self.assertRaises(OperationCancelled):
            batch.extract(self.candidates[1], output)
        self.assertEqual(output.getvalue(), b'')
        self.assertEqual(self.backend.calls, [0, 2])

    def test_skipped_candidates_do_not_create_or_scan_a_batch(self):
        with patch.object(ntfs_log, 'ExtractionBatch') as batch:
            result = service.recover(self.session, self.root / 'skipped', backend=self.backend, max_file_bytes=1)
        self.assertEqual(result['skipped_count'], 12)
        batch.assert_not_called()
        self.assertEqual(self.backend.calls, [])

    def test_non_log_exports_do_not_create_a_batch(self):
        backend = FakeBackend()
        session = self.root / 'ordinary-scan'
        destination = self.root / 'ordinary-export'
        service.scan(self.image, session, backend=backend, offset=3)
        with patch.object(ntfs_log, 'ExtractionBatch') as batch:
            result = service.recover(session, destination, backend=backend)
        batch.assert_not_called()
        self.assertEqual(result['exported_unverified_count'], 1)
        self.assertEqual((destination / result['results'][0]['saved_path']).read_bytes(), b'hello')

    def test_fragment_remains_partial_with_exact_surviving_bytes(self):
        image, backend, original, _ = sample(self.root, allocated=(80,))
        session = self.root / 'fragment-scan'
        service.scan(image, session, backend=backend, offset=3, deep_log=True)
        backend.calls.clear()
        output = self.root / 'fragments'
        result = service.recover(session, output, backend=backend)
        row, = result['results']
        self.assertEqual(row['status'], 'partial')
        self.assertEqual(row['file_offset'], 4096)
        self.assertEqual((output / row['saved_path']).read_bytes(), original[4096:])
        self.assertEqual(backend.calls, [0, 2])


if __name__ == '__main__':
    unittest.main()
