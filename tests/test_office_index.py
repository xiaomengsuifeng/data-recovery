import copy
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

from recovery_core import office
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.journal import run_stage
from fat32_fixture import create_fixture, DATA_SECTOR, RESERVED_SECTORS, FAT_SECTORS, EOC
from test_ooxml import archive
from test_ooxml_index import overlapping_archives


class OfficeIndexScanTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        create_fixture(self.root / 'fixture')
        self.image = self.root / 'fixture' / 'fat32.img'
        self.heap = DATA_SECTOR * 512

    def write(self, relative, payload):
        with self.image.open('r+b') as stream:
            stream.seek(self.heap + relative)
            stream.write(payload)
        return self.heap + relative

    def scan(self):
        return office.scan_office(self.image, 0, 512, backend=None, max_candidates=20)

    def digest(self):
        with self.image.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()

    def assert_payloads(self, candidates, originals):
        self.assertEqual({item['carving']['image_offset'] for item in candidates}, set(originals))
        for item in candidates:
            original = originals[item['carving']['image_offset']]
            self.assertEqual(item['carving']['sha256'], hashlib.sha256(original).hexdigest())
            output = io.BytesIO()
            office.extract_office(self.image, 0, 512, item, output, backend=None)
            self.assertEqual(output.getvalue(), original)

    def test_cross_block_nested_document_cancel_and_old_checkpoint_resume(self):
        first = archive(method=8)
        inner = archive(method=8, descriptor=True)
        last = archive(kind='xlsx', method=8, descriptor=False)
        outer = archive([('prefix.txt', b'prefix'),
                         ('nested.bin', b'A' * (office.SCAN_BLOCK + 200) + inner + b'B' * 200),
                         ('last.txt', b'last')], descriptor=True)
        first_start = self.write(80 * 512 + 17, first)
        outer_start = self.write(128 * 512 + 19, outer)
        last_start = self.write(128 * 512 + 19 + len(outer) + 1024, last)
        originals = {first_start: first, outer_start + outer.index(inner): inner, last_start: last}
        before = self.digest()
        expected, expected_report = self.scan()
        self.assert_payloads(expected, originals)

        state = {'stages': {}}
        path = self.root / 'progress.json'
        control = TaskControl()

        def cancel_at_next_block(event):
            if event['phase'] == 'office' and event['completed'] >= office.SCAN_BLOCK:
                control.cancelled.set()

        control.progress = cancel_at_next_block
        with task_scope(control), self.assertRaises(OperationCancelled):
            run_stage(state, 'office', path, self.scan)
        # Inspect only after cancellation; no live Windows checkpoint reader.
        saved = json.loads(path.read_text(encoding='utf-8'))
        partial = saved['stages']['office']['partial']
        self.assertEqual(set(partial), {'candidates', 'cursor', 'accepted_end',
                                        'scanned_bytes', 'attempts', 'budget'})
        self.assertEqual(len(partial['candidates']), 1)
        self.assertGreater(partial['cursor'], self.heap + office.SCAN_BLOCK)
        self.assertLess(partial['cursor'], outer_start + outer.index(inner))
        self.assertGreater(partial['attempts'], 1)
        initial_budget = 4 * (self.image.stat().st_size - self.heap) + office.MAX_EXPANDED_BYTES
        self.assertLess(partial['budget'], initial_budget)

        # Legacy six-field state rebuilds transient caches without restoring
        # the initial budget. An exhausted saved budget must still fail.
        exhausted = copy.deepcopy(saved)
        exhausted['stages']['office']['partial']['budget'] = 0
        with self.assertRaisesRegex(RecoveryError, 'budget exceeded'):
            run_stage(exhausted, 'office', self.root / 'exhausted.json', self.scan)
        self.assertNotIn('result', exhausted['stages']['office'])
        self.assertEqual(exhausted['stages']['office']['partial']['cursor'], partial['cursor'])
        resumed, report = run_stage(saved, 'office', path, self.scan)
        self.assertEqual(resumed, expected)
        self.assertEqual(report, expected_report)
        self.assert_payloads(resumed, originals)
        self.assertEqual(self.digest(), before)

    def test_overlapping_and_damaged_outer_archives_preserve_embedded_documents(self):
        originals = {}
        position = 128 * 512
        for _, data, start, inner, _ in overlapping_archives():
            absolute = self.write(position, data)
            originals[absolute + start] = inner
            position += len(data) + 1024
        inner = archive(method=8)
        outer = bytearray(archive([('nested.bin', b'prefix' + inner + b'suffix')], descriptor=True))
        # Break only the outer central CRC; the complete inner document remains.
        central = struct.unpack_from('<I', outer, len(outer) - 6)[0]
        outer[central + 16] ^= 1
        absolute = self.write(position, outer)
        originals[absolute + outer.index(inner)] = inner
        before = self.digest()
        candidates, report = self.scan()
        self.assertEqual(report['status'], 'completed')
        self.assert_payloads(candidates, originals)
        self.assertEqual(self.digest(), before)

    def test_allocated_cluster_splits_index_scope_and_does_not_join_document(self):
        broken = archive(descriptor=True)
        complete = archive(kind='xlsx', method=8, descriptor=True)
        self.write(128 * 512 + 17, broken)
        # The first document crosses cluster 131, allocated in both FAT copies.
        cluster = 131
        with self.image.open('r+b') as stream:
            for table in range(2):
                stream.seek((RESERVED_SECTORS + table * FAT_SECTORS) * 512 + cluster * 4)
                stream.write(struct.pack('<I', EOC))
        absolute = self.write(160 * 512 + 7, complete)
        before = self.digest()
        candidates, report = self.scan()
        self.assertEqual(report['status'], 'completed')
        self.assert_payloads(candidates, {absolute: complete})
        self.assertEqual(self.digest(), before)


if __name__ == '__main__':
    unittest.main()
