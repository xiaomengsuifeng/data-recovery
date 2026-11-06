"""Directory traversal with real durable journals and synthetic TSK listings."""
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from recovery_core import journal, tsk
from recovery_core.common import read_json, RecoveryError
from recovery_core.control import OperationCancelled
from recovery_core.tsk_session import SessionFailure
from test_metadata_traversal import directory, entry


class MetadataJournalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'scan-progress.json'
        self.state = {'schema_version': 1, 'stages': {'previous': {'result': ['preserved']}}}
        self.backend = tsk.Tsk.__new__(tsk.Tsk)
        self.now = 10.0
        self.calls = []

    def scan(self, listings, *, state=None, filesystem='exfat'):
        def listing(image, offset, sector_size, **kwargs):
            inode = kwargs.get('inode')
            self.calls.append(inode)
            value = listings[inode]
            if isinstance(value, BaseException):
                raise value
            return value() if callable(value) else value

        with patch.object(tsk, 'identify', return_value=filesystem), \
                patch.object(self.backend, '_listing', side_effect=listing), \
                patch.object(journal, 'monotonic', side_effect=lambda: self.now):
            return journal.run_stage(self.state if state is None else state, 'metadata', self.path,
                                     lambda: self.backend._scan(Path('fixture.img'), 3, 512))

    def saved(self):
        return read_json(self.path)['stages']['metadata']['partial']

    def test_empty_root_and_completed_directories_publish_only_first_and_final(self):
        for filesystem in ('ntfs', 'exfat', 'fat32', 'fat12', 'fat16'):
            for count in (0, 1, 25):
                with self.subTest(filesystem=filesystem, count=count):
                    listings = {None: ''.join(directory(f'/dir-{i}', i + 10) for i in range(count))}
                    listings.update({str(i + 10): '' for i in range(count)})
                    state = copy.deepcopy(self.state)
                    with patch.object(journal, 'atomic_json', wraps=journal.atomic_json) as writes:
                        self.assertEqual(self.scan(listings, state=state, filesystem=filesystem), ([], []))
                    self.assertEqual(writes.call_count, 2)
                    self.assertEqual(read_json(self.path), {'schema_version': 1, 'stages': {
                        'previous': {'result': ['preserved']}, 'metadata': {'result': [[], []]}}})
                    self.assertTrue(self.backend.traversal_summary['complete'])
                    self.assertEqual(self.scan({}, state=state), ([], []))

    def test_interval_boundary_publishes_last_completed_directory(self):
        def child(inode, now, persisted):
            def result():
                self.assertEqual(self.saved()['visited'], persisted)
                self.now = now
                return entry(f'/dir-{inode}/child.txt', int(inode) + 100)
            return result

        with patch.object(journal, 'atomic_json', wraps=journal.atomic_json) as writes:
            rows, notices = self.scan({None: ''.join(directory(f'/dir-{i}', i) for i in (10, 11, 12)),
                                      '10': child('10', 10.999, []),
                                      '11': child('11', 11.0, []),
                                      '12': child('12', 11.5, ['10', '11'])})
        self.assertEqual(writes.call_count, 3)
        self.assertEqual((len(rows), notices), (3, []))

    def test_cancel_or_session_failure_flushes_safe_snapshot_and_resumes_current_directory(self):
        for failure in (OperationCancelled(), SessionFailure('source disappeared')):
            with self.subTest(failure=type(failure).__name__):
                self.state = {'schema_version': 1, 'stages': {}}
                self.calls.clear()
                root = directory('/first', 10) + directory('/second', 11)
                listings = {None: root, '10': entry('/first/safe.txt', 100), '11': failure}
                with patch.object(journal, 'atomic_json', wraps=journal.atomic_json) as writes, \
                        self.assertRaises(type(failure)) as raised:
                    self.scan(listings)
                self.assertIs(raised.exception, failure)
                self.assertEqual(writes.call_count, 2)
                safe = self.saved()
                self.assertEqual(safe['visited'], ['10'])
                self.assertEqual(safe['queue'], [['11', '/second']])
                self.assertEqual(len(safe['candidates']), 1)
                resumed = read_json(self.path)
                self.calls.clear()
                rows, warnings = self.scan({'11': entry('/second/final.txt', 101)}, state=resumed)
                self.assertEqual(self.calls, ['11'])
                self.assertEqual([row['original_path'] for row in rows], ['/first/safe.txt', '/second/final.txt'])
                self.assertEqual(warnings, [])
                self.assertTrue(self.backend.traversal_summary['complete'])

    def test_cancel_during_record_parsing_does_not_publish_partial_directory(self):
        records = self.backend._metadata_records
        def interrupted(text, filesystem):
            for value in records(text, filesystem):
                yield value
                if 'unsafe.txt' in text:
                    raise OperationCancelled()

        with patch.object(self.backend, '_metadata_records', side_effect=interrupted), \
                patch.object(journal, 'atomic_json', wraps=journal.atomic_json) as writes, \
                self.assertRaises(OperationCancelled):
            self.scan({None: directory('/first', 10) + directory('/second', 11),
                       '10': entry('/first/safe.txt', 100), '11': entry('/second/unsafe.txt', 101)})
        self.assertEqual(writes.call_count, 2)
        self.assertEqual([row['original_path'] for row in self.saved()['candidates']], ['/first/safe.txt'])
        self.assertEqual(self.saved()['queue'], [['11', '/second']])
        self.assertEqual(self.saved()['visited'], ['10'])

    def test_failed_directory_warning_is_kept_when_later_directory_cancels(self):
        with self.assertRaises(OperationCancelled):
            self.scan({None: directory('/first', 10) + directory('/second', 11),
                       '10': RecoveryError('damaged directory'), '11': OperationCancelled()})
        safe = self.saved()
        self.assertEqual(safe['failed'], 1)
        self.assertEqual(safe['visited'], ['10'])
        self.assertIn('damaged directory', safe['warnings'][0])
        self.scan({'11': ''}, state=read_json(self.path))
        self.assertFalse(self.backend.traversal_summary['complete'])
        self.assertEqual(self.backend.traversal_summary['directories_failed'], 1)

    def test_budget_stop_and_final_cancellation_flush_incomplete_state(self):
        def cancel_final(phase, completed=0, total=0, message=''):
            if message == '目录遍历存在未完成范围':
                raise OperationCancelled()

        with patch.object(tsk, 'METADATA_CANDIDATE_LIMIT', 1), \
                patch.object(tsk, 'progress', side_effect=cancel_final), \
                patch.object(journal, 'atomic_json', wraps=journal.atomic_json) as writes, \
                self.assertRaises(OperationCancelled):
            self.scan({None: directory('/first', 10),
                       '10': entry('/first/one.txt', 100) + entry('/first/two.txt', 101)})
        self.assertEqual(writes.call_count, 2)
        saved = self.saved()
        self.assertTrue(saved['budget_reached'])
        self.assertEqual(saved['visited'], [])
        self.assertEqual(saved['queue'], [['10', '/first']])
        self.scan({}, state=read_json(self.path))
        self.assertFalse(self.backend.traversal_summary['complete'])

    def test_failed_cancellation_flush_leaves_previous_durable_checkpoint(self):
        publish = journal.atomic_json
        failure = OSError('disk full')
        def write(path, value):
            if writes.call_count > 1:
                raise failure
            publish(path, value)

        with patch.object(journal, 'atomic_json', side_effect=write) as writes, \
                self.assertRaises(OSError) as raised:
            self.scan({None: directory('/first', 10) + directory('/second', 11),
                       '10': entry('/first/safe.txt', 100), '11': OperationCancelled()})
        self.assertIs(raised.exception, failure)
        self.assertIsInstance(failure.__context__, OperationCancelled)
        self.assertEqual(writes.call_count, 2)
        self.assertEqual(self.saved()['visited'], [])
        self.assertEqual(self.saved()['queue'], [['10', '/first'], ['11', '/second']])
        self.assertEqual(list(self.path.parent.glob('.progress-*.tmp')), [])


if __name__ == '__main__':
    unittest.main()
