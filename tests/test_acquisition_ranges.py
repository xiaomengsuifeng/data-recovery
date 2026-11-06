"""Bounded acquisition maps must not count every healthy read as fragmentation."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from recovery_core import acquisition
from recovery_core.common import RecoveryError, read_json
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.journal import atomic_json


class AcquisitionRangeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'source.img'
        self.output = self.root / 'acquired'
        self.data = bytes(range(256)) * 20 + b'partial'
        self.source.write_bytes(self.data)
        self.calls = []

    def reader(self, path, at, amount, timeout):
        self.calls.append((at, amount))
        return self.data[at:at + amount]

    def assert_completed(self, report):
        self.assertEqual(report['status'], 'completed', report.get('error'))
        self.assertEqual(report['good_bytes'], len(self.data))
        self.assertEqual((report['bad_bytes'], report['pending_bytes']), (0, 0))
        self.assertEqual(report['image_sha256'], hashlib.sha256(self.data).hexdigest())
        self.assertEqual((self.output / 'image.img').read_bytes(), self.data)
        self.assertEqual(self.source.read_bytes(), self.data)
        self.assertEqual(read_json(self.output / 'acquisition.json'), report)
        for item in report['ranges']:
            self.assertEqual(item['sha256'], hashlib.sha256(
                self.data[item['offset']:item['offset'] + item['size']]).hexdigest())

    def legacy_checkpoint(self, *, good_blocks=6, block_bytes=512):
        def cancel(*args):
            raise OperationCancelled()
        state = acquisition.acquire(self.source, self.output, block_bytes=block_bytes, reader=cancel)
        end = good_blocks * block_bytes
        with (self.output / 'image.img').open('r+b') as image:
            image.write(self.data[:end])
        state['ranges'] = [dict(offset=at, size=block_bytes, status='good',
                                sha256=hashlib.sha256(self.data[at:at + block_bytes]).hexdigest())
                           for at in range(0, end, block_bytes)]
        state['ranges'].append(dict(offset=end, size=len(self.data) - end, status='pending',
                                    block_bytes=block_bytes, attempts=0))
        atomic_json(self.output / 'acquisition.json', state)
        return state

    def test_healthy_reads_exceed_old_limit_without_growing_the_map(self):
        with patch.object(acquisition, 'MAX_RANGES', 3):
            report = acquisition.acquire(self.source, self.output, block_bytes=512, reader=self.reader)
        self.assert_completed(report)
        self.assertEqual(len(self.calls), 11)
        self.assertEqual(len(report['ranges']), 1)
        self.assertEqual(report['acquisition_version'], 1)

    def test_cancelled_healthy_prefix_resumes_at_same_small_budget(self):
        def cancel(path, at, amount, timeout):
            if at >= 1536:
                raise OperationCancelled()
            return self.reader(path, at, amount, timeout)
        with patch.object(acquisition, 'MAX_RANGES', 3):
            report = acquisition.acquire(self.source, self.output, block_bytes=512, reader=cancel)
            self.assertEqual(report['status'], 'cancelled')
            self.assertEqual(report['good_bytes'], 1536)
            self.assertEqual(report['ranges'][0]['sha256'], hashlib.sha256(self.data[:1536]).hexdigest())
            self.calls.clear()
            report = acquisition.resume_acquisition(self.output, reader=self.reader)
        self.assert_completed(report)
        self.assertEqual(self.calls[0][0], 1536)
        self.assertEqual(len(report['ranges']), 1)

    def test_legacy_full_map_continues_without_raising_the_budget(self):
        old = self.legacy_checkpoint()
        with patch.object(acquisition, 'MAX_RANGES', 7):
            report = acquisition.resume_acquisition(self.output, reader=self.reader)
        self.assert_completed(report)
        self.assertEqual(self.calls[0][0], 3072)
        self.assertEqual(report['ranges'][:5], old['ranges'][:5])
        self.assertEqual(len(report['ranges']), 6)
        self.assertEqual(report['ranges'][-1]['offset'], 2560)

    def test_tampering_in_legacy_seed_range_is_rejected_before_read_or_publication(self):
        self.legacy_checkpoint()
        progress = self.output / 'acquisition.json'
        before = progress.read_bytes()
        with (self.output / 'image.img').open('r+b') as image:
            image.seek(2560)
            image.write(b'changed')
        with self.assertRaisesRegex(RecoveryError, '校验失败'):
            acquisition.resume_acquisition(self.output, reader=self.reader)
        self.assertEqual(self.calls, [])
        self.assertEqual(progress.read_bytes(), before)

    def test_mixed_bad_region_preserves_read_order_and_separate_hashes_then_retries(self):
        def damaged(path, at, amount, timeout):
            self.calls.append((at, amount))
            if at < 1536 and at + amount > 1024:
                raise acquisition.ReadFailure('bad sector')
            return self.data[at:at + amount]
        with patch.object(acquisition, 'MAX_RANGES', 8):
            report = acquisition.acquire(self.source, self.output, block_bytes=1024, retries=0, reader=damaged)
            self.assertEqual(report['status'], 'completed_with_errors')
            self.assertEqual(report['bad_bytes'], 512)
            self.assertEqual((self.output / 'image.img').read_bytes(),
                             self.data[:1024] + bytes(512) + self.data[1536:])
            self.assertLess(self.calls.index((2048, 1024)), self.calls.index((1024, 512)))
            for item in report['ranges']:
                if item['status'] == 'good':
                    self.assertEqual(item['sha256'], hashlib.sha256(
                        self.data[item['offset']:item['offset'] + item['size']]).hexdigest())
            self.calls.clear()
            report = acquisition.resume_acquisition(self.output, reader=self.reader)
        self.assert_completed(report)
        self.assertEqual(self.calls, [(1024, 512)])

    def test_exact_budget_allows_final_bad_range_without_an_extra_record(self):
        self.data = self.data[:1028]
        self.source.write_bytes(self.data)
        def damaged(*args):
            raise acquisition.ReadFailure('unreadable')
        with patch.object(acquisition, 'MAX_RANGES', 3):
            report = acquisition.acquire(self.source, self.output, block_bytes=512, retries=0, reader=damaged)
        self.assertEqual(report['status'], 'completed_with_errors')
        self.assertEqual(report['bad_bytes'], len(self.data))
        self.assertEqual(len(report['ranges']), 3)

    def test_real_fragmentation_limit_preserves_checkpoint_and_pending_output(self):
        def cancel(*args):
            raise OperationCancelled()
        acquisition.acquire(self.source, self.output, block_bytes=512, retries=0, reader=cancel)
        image = self.output / 'image.img'
        image.write_bytes(b'x' * len(self.data))
        def damaged(*args):
            raise acquisition.ReadFailure('unreadable')
        with patch.object(acquisition, 'MAX_RANGES', 2):
            report = acquisition.resume_acquisition(self.output, reader=damaged)
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(len(report['ranges']), 2)
        self.assertEqual(report['bad_bytes'], 512)
        self.assertEqual(image.read_bytes(), bytes(512) + b'x' * (len(self.data) - 512))
        self.assertEqual(read_json(self.output / 'acquisition.json'), report)
        self.assert_completed(acquisition.resume_acquisition(self.output, reader=self.reader))

    def test_partial_next_write_cancellation_does_not_extend_the_safe_hash(self):
        control = TaskControl()
        real_open = Path.open
        class InterruptedWriter:
            def __init__(self, stream): self.stream = stream
            def __enter__(self): return self
            def __exit__(self, *args): self.stream.close()
            def __getattr__(self, name): return getattr(self.stream, name)
            def write(self, data):
                if self.stream.tell() >= 512:
                    written = self.stream.write(data[:8])
                    control.cancelled.set()
                    return written
                return self.stream.write(data)
        def opened(path, mode='r', *args, **kwargs):
            stream = real_open(path, mode, *args, **kwargs)
            return InterruptedWriter(stream) if path.name == 'image.img' and mode == 'r+b' else stream
        with patch.object(Path, 'open', opened), task_scope(control):
            report = acquisition.acquire(self.source, self.output, block_bytes=512, reader=self.reader)
        self.assertEqual(report['status'], 'cancelled')
        self.assertEqual(report['good_bytes'], 512)
        self.assertEqual(report['ranges'][0]['sha256'], hashlib.sha256(self.data[:512]).hexdigest())
        self.calls.clear()
        self.assert_completed(acquisition.resume_acquisition(self.output, reader=self.reader))
        self.assertEqual(self.calls[0][0], 512)

    def test_fsync_failure_does_not_extend_the_previous_good_range(self):
        real_open, real_fsync = Path.open, acquisition.os.fsync
        destination = []
        syncs = []
        def opened(path, mode='r', *args, **kwargs):
            stream = real_open(path, mode, *args, **kwargs)
            if path.name == 'image.img' and mode == 'r+b':
                destination.append(stream)
            return stream
        def sync(fd):
            if destination and not destination[-1].closed and fd == destination[-1].fileno():
                syncs.append(fd)
                if len(syncs) == 2:
                    raise OSError('destination sync failed')
            return real_fsync(fd)
        with patch.object(Path, 'open', opened), patch.object(acquisition.os, 'fsync', side_effect=sync):
            report = acquisition.acquire(self.source, self.output, block_bytes=512, reader=self.reader)
        self.assertEqual(report['status'], 'failed')
        self.assertIn('destination sync failed', report['error'])
        self.assertEqual(report['good_bytes'], 512)
        self.assertEqual(report['ranges'][0]['sha256'], hashlib.sha256(self.data[:512]).hexdigest())
        self.calls.clear()
        self.assert_completed(acquisition.resume_acquisition(self.output, reader=self.reader))
        self.assertEqual(self.calls[0][0], 512)

    def test_resume_seeds_first_highest_priority_range_not_earlier_pending(self):
        state = self.legacy_checkpoint(good_blocks=1, block_bytes=1024)
        def good(at, size):
            return dict(offset=at, size=size, status='good',
                        sha256=hashlib.sha256(self.data[at:at + size]).hexdigest())
        state['ranges'] = [good(0, 512),
                           dict(offset=512, size=512, status='pending', block_bytes=512, attempts=0),
                           good(1024, 512),
                           dict(offset=1536, size=len(self.data) - 1536, status='pending',
                                block_bytes=1024, attempts=0)]
        with (self.output / 'image.img').open('r+b') as image:
            image.seek(1024)
            image.write(self.data[1024:1536])
        atomic_json(self.output / 'acquisition.json', state)
        with patch.object(acquisition, 'MAX_RANGES', 4):
            report = acquisition.resume_acquisition(self.output, reader=self.reader)
        self.assert_completed(report)
        self.assertEqual(self.calls[0], (1536, 1024))
        self.assertEqual(self.calls[-1], (512, 512))
        self.assertEqual([(r['offset'], r['size']) for r in report['ranges']],
                         [(0, 512), (512, 512), (1024, len(self.data) - 1024)])

    def test_later_tampered_good_range_cannot_be_bypassed_by_an_earlier_valid_seed(self):
        state = self.legacy_checkpoint()
        state['ranges'][2] = dict(offset=1024, size=512, status='pending', block_bytes=512, attempts=0)
        atomic_json(self.output / 'acquisition.json', state)
        before = (self.output / 'acquisition.json').read_bytes()
        with (self.output / 'image.img').open('r+b') as image:
            image.seek(2560)
            image.write(b'tampered later good range')
        with self.assertRaisesRegex(RecoveryError, '校验失败'):
            acquisition.resume_acquisition(self.output, reader=self.reader)
        self.assertEqual(self.calls, [])
        self.assertEqual((self.output / 'acquisition.json').read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
