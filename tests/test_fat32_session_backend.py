"""Exercise the persistent FAT32 backend using independent body records only."""
import copy
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.tsk import Tsk
from recovery_core.tsk_session import Fat32Session, SessionFailure


def file_record(name, inode, *, size=1):
    return f'0|{name} (deleted)|{inode}|r/rrwxrwxrwx|0|0|{size}|1|2|3|4\n'


def directory_record(name, inode):
    return f'0|{name} (deleted)|{inode}|d/drwxrwxrwx|0|0|4096|1|2|3|4\n'


class FakeSession:
    def __init__(self, responses):
        self.responses = responses
        self.requests = []
        self.entered = self.exited = 0
        self.exit_error = None

    def __enter__(self):
        self.entered += 1
        return self

    def __exit__(self, kind, error, traceback):
        self.exited += 1
        self.exit_error = error

    def listing(self, request, *, limit, timeout):
        self.requests.append((request, limit, timeout))
        result = self.responses[request]
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            result = result()
        return (result.encode('utf-8'), b'', 0) if isinstance(result, str) else result


class Fat32SessionTraversalTests(unittest.TestCase):
    def backend(self, *, helper=True):
        backend = Tsk.__new__(Tsk)
        backend.executables = {'fls': 'test-fls', 'icat': 'test-icat'}
        if helper:
            backend.executables['fat32-scan'] = 'test-fat32-scan'
        backend.timeout = 3
        backend.exfat_directory_only = False
        return backend

    def scan(self, session, *, backend=None, snapshots=None, saved=None):
        backend = self.backend() if backend is None else backend

        def save(value, *, min_interval):
            self.assertEqual(min_interval, 1)
            if snapshots is not None:
                snapshots.append(copy.deepcopy(value))

        with patch('recovery_core.tsk.identify', return_value='fat32'), \
                patch('recovery_core.tsk.fat32_boot_geometry', return_value=SimpleNamespace(active_fat=0, cluster_size=512, boot_sector=0)), \
                patch('recovery_core.tsk._output_encoding', return_value='utf-8'), \
                patch('recovery_core.tsk.partial', return_value=copy.deepcopy(saved)), \
                patch('recovery_core.tsk.save_partial', new=save), \
                patch('recovery_core.tsk.run_bounded', side_effect=AssertionError('CLI fallback used')), \
                patch('recovery_core.tsk.Fat32Session', return_value=session) as constructor:
            rows, warnings = backend.scan(Path('fixture.img'), 3, 512)
        constructor.assert_called_once_with(['test-fat32-scan', 'fixture.img', '512', '3'])
        self.assertEqual((session.entered, session.exited), (1, 1))
        self.assertIsNone(backend._fat32_session)
        return rows, warnings, backend.traversal_summary

    def test_one_session_traverses_over_2000_directories_and_finds_last_child(self):
        count = 2001
        responses = {b'ROOT\t/\n': ''.join(directory_record(f'/deleted-{i}', i) for i in range(10, 10 + count))}
        responses.update({f'DIR\t{i}\t/deleted-{i}/\n'.encode(): '' for i in range(10, 10 + count)})
        responses[f'DIR\t{count + 9}\t/deleted-{count + 9}/\n'.encode()] = file_record('/last/中文.txt', 9000)
        session = FakeSession(responses)
        rows, warnings, summary = self.scan(session)
        self.assertEqual([row['original_path'] for row in rows], ['/last/中文.txt'])
        self.assertEqual(warnings, [])
        self.assertEqual(len(session.requests), count + 1)
        self.assertEqual(session.requests[0], (b'ROOT\t/\n', 64 * 1024 * 1024, 3))
        self.assertTrue(all(limit == 32 * 1024 * 1024 and timeout == 3 for _, limit, timeout in session.requests[1:]))
        self.assertEqual(summary['directories_discovered'], count)
        self.assertEqual(summary['directories_visited'], count)
        self.assertEqual(summary['directories_failed'], 0)
        self.assertTrue(summary['complete'])

    def test_unicode_prefix_uses_utf8_request_and_keeps_independent_names(self):
        request = 'DIR\t10\t/中文目录/\n'.encode('utf-8')
        session = FakeSession({b'ROOT\t/\n': directory_record('/中文目录', 10),
                               request: file_record('/中文目录/独立名称.txt', 20, size=0)})
        rows, warnings, summary = self.scan(session)
        self.assertEqual(session.requests[1][0], request)
        self.assertEqual([(row['original_path'], row['size']) for row in rows], [('/中文目录/独立名称.txt', 0)])
        self.assertEqual(warnings, [])
        self.assertTrue(summary['complete'])

    def test_directory_errors_mark_failed_but_visit_remaining_directories(self):
        failures = (RecoveryError('injected directory failure'), (b'', b'diagnostic', 0),
                    (b'', b' \n', 0), (b'', b'', 7), (b'\xff', b'', 0), 'malformed body')
        for failure in failures:
            with self.subTest(failure=failure):
                session = FakeSession({b'ROOT\t/\n': directory_record('/bad', 10) + directory_record('/good', 11),
                                       b'DIR\t10\t/bad/\n': failure,
                                       b'DIR\t11\t/good/\n': file_record('/good/file.txt', 20)})
                rows, warnings, summary = self.scan(session)
                self.assertEqual([row['original_path'] for row in rows], ['/good/file.txt'])
                self.assertEqual(len(session.requests), 3)
                self.assertEqual(len(warnings), 1)
                self.assertIn('Deleted directory 10 could not be fully traversed:', warnings[0])
                self.assertEqual((summary['directories_visited'], summary['directories_failed'], summary['directories_pending']),
                                 (2, 1, 0))
                self.assertFalse(summary['complete'])

    def test_root_errors_terminate_and_close_session_without_completion(self):
        for failure in ((b'', b' \n', 0), (b'', b'', 1), (b'\xff', b'', 0), SessionFailure('lost session')):
            with self.subTest(failure=failure):
                session, backend, snapshots = FakeSession({b'ROOT\t/\n': failure}), self.backend(), []
                with self.assertRaises(RecoveryError):
                    self.scan(session, backend=backend, snapshots=snapshots)
                self.assertEqual((session.entered, session.exited), (1, 1))
                self.assertIsNone(backend._fat32_session)
                self.assertIsNone(backend.traversal_summary)
                self.assertEqual(snapshots, [])

    def test_session_failure_preserves_unvisited_tail_and_is_not_an_ordinary_directory_error(self):
        session = FakeSession({b'ROOT\t/\n': directory_record('/first', 10) + directory_record('/second', 11),
                               b'DIR\t10\t/first/\n': SessionFailure('protocol failed'),
                               b'DIR\t11\t/second/\n': file_record('/second/file.txt', 20)})
        backend, snapshots = self.backend(), []
        with self.assertRaisesRegex(SessionFailure, 'protocol failed'):
            self.scan(session, backend=backend, snapshots=snapshots)
        self.assertEqual([request for request, _, _ in session.requests], [b'ROOT\t/\n', b'DIR\t10\t/first/\n'])
        self.assertEqual(snapshots[-1]['queue'], [['10', '/first'], ['11', '/second']])
        self.assertEqual(snapshots[-1]['visited'], [])
        self.assertEqual(snapshots[-1]['failed'], 0)
        self.assertIsNone(backend.traversal_summary)
        self.assertIsNone(backend._fat32_session)
        self.assertIsInstance(session.exit_error, SessionFailure)

    def test_sticky_source_failure_preserves_queue_and_can_resume_with_fresh_session(self):
        for prefix, code in ((b'', 1), (b'x' * 9000, 1), (b'', 0)):
            with self.subTest(diagnostic_prefix=len(prefix), code=code):
                diagnostic = prefix + b'FAT32 source read failed during directory listing.\n'
                session = FakeSession({b'ROOT\t/\n': directory_record('/first', 10) + directory_record('/second', 11),
                                       b'DIR\t10\t/first/\n': (b'', diagnostic, code)})
                backend, snapshots = self.backend(), []
                with self.assertRaisesRegex(SessionFailure, 'source read failed'):
                    self.scan(session, backend=backend, snapshots=snapshots)
                self.assertEqual([request for request, _, _ in session.requests],
                                 [b'ROOT\t/\n', b'DIR\t10\t/first/\n'])
                self.assertEqual(snapshots[-1]['queue'], [['10', '/first'], ['11', '/second']])
                self.assertEqual(snapshots[-1]['visited'], [])
                self.assertEqual(snapshots[-1]['failed'], 0)
                self.assertIsNone(backend.traversal_summary)
                self.assertIsNone(backend._fat32_session)
                self.assertIsInstance(session.exit_error, SessionFailure)
                fresh = FakeSession({b'DIR\t10\t/first/\n': file_record('/first/a.txt', 20),
                                     b'DIR\t11\t/second/\n': file_record('/second/b.txt', 21)})
                rows, warnings, summary = self.scan(fresh, saved=snapshots[-1])
                self.assertEqual([row['original_path'] for row in rows], ['/first/a.txt', '/second/b.txt'])
                self.assertEqual(warnings, [])
                self.assertTrue(summary['complete'])
                self.assertEqual(len(fresh.requests), 2)

    def test_real_pipe_sticky_frame_aborts_backend_and_reaps_process(self):
        root = directory_record('/first', 10) + directory_record('/second', 11)
        program = """
import sys
for index, request in enumerate(sys.stdin.buffer):
    if index == 0:
        sys.stdout.buffer.write(sys.argv[1].encode('ascii') + b'\\0' + b'0\\n')
        sys.stdout.buffer.flush()
        sys.stderr.buffer.write(b'\\0END\\n')
    else:
        sys.stdout.buffer.write(b'\\0' + b'1\\n')
        sys.stdout.buffer.flush()
        sys.stderr.buffer.write(b'FAT32 source read failed during directory listing.\\n\\0END\\n')
    sys.stderr.buffer.flush()
"""
        session = Fat32Session([sys.executable, '-u', '-B', '-c', program, root])
        backend, snapshots = self.backend(), []
        with patch('recovery_core.tsk.identify', return_value='fat32'), \
                patch('recovery_core.tsk.fat32_boot_geometry', return_value=SimpleNamespace(active_fat=0, cluster_size=512, boot_sector=0)), \
                patch('recovery_core.tsk._output_encoding', return_value='utf-8'), \
                patch('recovery_core.tsk.partial', return_value=None), \
                patch('recovery_core.tsk.save_partial', side_effect=lambda value, **kwargs: snapshots.append(copy.deepcopy(value))), \
                patch('recovery_core.tsk.Fat32Session', return_value=session), \
                patch.object(session, 'listing', wraps=session.listing) as listing:
            with self.assertRaisesRegex(SessionFailure, 'source read failed'):
                backend.scan(Path('fixture.img'), 0, 512)
        self.assertEqual([call.args[0] for call in listing.call_args_list],
                         [b'ROOT\t/\n', b'DIR\t10\t/first/\n'])
        self.assertEqual(snapshots[-1]['queue'], [['10', '/first'], ['11', '/second']])
        self.assertEqual(snapshots[-1]['visited'], [])
        self.assertEqual(snapshots[-1]['failed'], 0)
        self.assertIsNone(backend._fat32_session)
        self.assertIsNone(backend.traversal_summary)
        self.assertIsNotNone(session.process.poll())
        self.assertTrue(all(getattr(session.process, name).closed for name in ('stdin', 'stdout', 'stderr')))

    def test_directory_budget_preserves_pending_tail_and_closes_one_session(self):
        session = FakeSession({b'ROOT\t/\n': directory_record('/first', 10),
                               b'DIR\t10\t/first/\n': directory_record('/first/second', 11)})
        snapshots = []
        with patch('recovery_core.tsk.METADATA_DIRECTORY_LIMIT', 1):
            _, warnings, summary = self.scan(session, snapshots=snapshots)
        self.assertTrue(any('budget' in warning for warning in warnings))
        self.assertEqual((summary['directories_discovered'], summary['directories_visited'], summary['directories_pending']),
                         (1, 0, 1))
        self.assertTrue(summary['budget_reached'])
        self.assertFalse(summary['complete'])
        self.assertEqual(snapshots[-1]['queue'], [['10', '/first']])

    def test_cancellation_before_root_and_during_child_closes_and_clears_session(self):
        for phase in ('before', 'root', 'child'):
            with self.subTest(phase=phase):
                control, backend, snapshots = TaskControl(), self.backend(), []
                responses = {b'ROOT\t/\n': directory_record('/child', 10),
                             b'DIR\t10\t/child/\n': OperationCancelled()}
                if phase == 'before':
                    control.cancelled.set()
                elif phase == 'root':
                    def cancel():
                        control.cancelled.set()
                        return directory_record('/child', 10)
                    responses[b'ROOT\t/\n'] = cancel
                session = FakeSession(responses)
                with task_scope(control), self.assertRaises(OperationCancelled):
                    self.scan(session, backend=backend, snapshots=snapshots)
                self.assertEqual(len(session.requests), {'before': 0, 'root': 1, 'child': 2}[phase])
                self.assertEqual((session.entered, session.exited), (1, 1))
                self.assertIsNone(backend._fat32_session)
                self.assertIsNone(backend.traversal_summary)
                if phase == 'child':
                    self.assertEqual(snapshots[-1]['visited'], [])
                    self.assertEqual(snapshots[-1]['queue'], [['10', '/child']])
                    self.assertEqual(snapshots[-1]['failed'], 0)
                else:
                    self.assertEqual(snapshots, [])

    def test_resumed_queue_uses_new_session_without_repeating_root(self):
        saved = {'candidates': [], 'warnings': [], 'visited': ['10'], 'queue': [['11', '/tail']],
                 'failed': 0, 'budget_reached': False, 'root_listing_completed': True}
        session = FakeSession({b'DIR\t11\t/tail/\n': file_record('/tail/file.txt', 20)})
        rows, warnings, summary = self.scan(session, saved=saved)
        self.assertEqual([row['original_path'] for row in rows], ['/tail/file.txt'])
        self.assertEqual(warnings, [])
        self.assertEqual(len(session.requests), 1)
        self.assertEqual(summary['directories_visited'], 2)
        self.assertTrue(summary['complete'])

    def test_fallback_and_other_filesystems_use_original_cli_without_session(self):
        for filesystem, helper in (('fat32', False), ('ntfs', True), ('exfat', True)):
            with self.subTest(filesystem=filesystem, helper=helper):
                backend, calls = self.backend(helper=helper), []

                def output(command, stream, *, limit, timeout):
                    calls.append(command)
                    self.assertEqual(limit, 64 * 1024 * 1024)
                    self.assertEqual(timeout, 3)

                with patch('recovery_core.tsk.identify', return_value=filesystem), \
                        patch('recovery_core.tsk.fat32_boot_geometry', return_value=SimpleNamespace(active_fat=0, cluster_size=512, boot_sector=0)), \
                        patch('recovery_core.tsk.run_bounded', side_effect=output), \
                        patch('recovery_core.tsk.partial', return_value=None), \
                        patch('recovery_core.tsk.save_partial'), \
                        patch('recovery_core.tsk.Fat32Session', side_effect=AssertionError('unexpected session')):
                    rows, warnings = backend.scan(Path('fixture.img'), 3, 512)
                self.assertEqual((rows, warnings), ([], []))
                self.assertEqual(calls, [['test-fls', '-i', 'raw', '-f', filesystem, '-b', '512', '-o', '3',
                                         '-r', '-d', '-m', '/', 'fixture.img']])
                self.assertTrue(backend.traversal_summary['complete'])

    def test_invalid_inode_prefix_and_unsupported_request_never_reach_session(self):
        backend = self.backend()
        backend._fat32_session = Mock()
        for inode in ('', '-1', '1-144-0', '10\tROOT', '10\n'):
            with self.subTest(inode=inode), self.assertRaises(RecoveryError):
                backend._listing(Path('fixture.img'), 3, 512, inode=inode, prefix='/valid/', single_directory=True)
        for prefix in ('relative/', '/unterminated', '/a/../', '/./', '/a:b/', '/a\\b/', '/a\tb/', '/a\nb/'):
            with self.subTest(prefix=prefix), self.assertRaises(RecoveryError):
                backend._listing(Path('fixture.img'), 3, 512, inode='10', prefix=prefix, single_directory=True)
        for kwargs in ({}, {'inode': '10'}, {'single_directory': True}, {'directories': None, 'prefix': '/other/'}):
            with self.subTest(kwargs=kwargs), self.assertRaises(RecoveryError):
                backend._listing(Path('fixture.img'), 3, 512, **kwargs)
        backend._fat32_session.listing.assert_not_called()

    def test_request_encoding_is_strict_and_output_encoding_never_replaces_invalid_names(self):
        backend = self.backend()
        backend._fat32_session = Mock()
        with self.assertRaises(UnicodeEncodeError):
            backend._listing(Path('fixture.img'), 3, 512, inode='10', prefix='/bad\ud800/', single_directory=True)
        backend._fat32_session.listing.assert_not_called()
        backend._fat32_session.listing.return_value = (b'\xff', b'', 0)
        with patch('recovery_core.tsk._output_encoding', return_value='utf-8'), \
                self.assertRaisesRegex(RecoveryError, 'not valid utf-8'):
            backend._listing(Path('fixture.img'), 3, 512, directories=None)


class Fat32SessionVersionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.extension = '.exe' if os.name == 'nt' else ''
        for name in ('fls', 'icat'):
            (self.root / (name + self.extension)).touch()

    def construct(self, versions, calls):
        def output(command, stream, *, limit, timeout):
            calls.append(command)
            self.assertEqual((limit, timeout), (4096, 10))
            if command[-1] == '--capabilities':
                raise RecoveryError('TSK exited with 2: Expected image, positive sector size, and nonnegative sector offset.')
            stream.write(versions[Path(command[0]).stem])
        with patch('recovery_core.tsk.run_bounded', side_effect=output), \
                patch('recovery_core.tsk._output_encoding', return_value='utf-8'):
            return Tsk(self.root)

    def test_optional_helper_is_discovered_next_to_fls_and_version_checked(self):
        versions = {'fls': b'The Sleuth Kit ver 4.14.0\n', 'icat': b'The Sleuth Kit ver 4.14.0\n',
                    'fat32-scan': b'The Sleuth Kit ver 4.14.0\n'}
        calls = []
        backend = self.construct(versions, calls)
        self.assertNotIn('fat32-scan', backend.executables)
        self.assertEqual([command[-1] for command in calls], ['-V', '-V'])
        helper = self.root / ('fat32-scan' + self.extension)
        helper.touch()
        calls.clear()
        backend = self.construct(versions, calls)
        self.assertEqual(backend.executables['fat32-scan'], str(helper))
        self.assertEqual(backend.versions['fat32-scan'], backend.versions['fls'])
        self.assertEqual(calls[-2:], [[str(helper), '--version'], [str(helper), '--capabilities']])
        self.assertEqual(len(calls), 4)

    def test_helper_version_mismatch_is_rejected_before_any_scan(self):
        (self.root / ('fat32-scan' + self.extension)).touch()
        versions = {'fls': b'same release', 'icat': b'same release', 'fat32-scan': b'other release'}
        calls = []
        with self.assertRaisesRegex(RecoveryError, 'FAT32 helper and TSK versions differ'):
            self.construct(versions, calls)
        self.assertEqual(len(calls), 3)

    def test_core_version_mismatch_does_not_query_helper(self):
        (self.root / ('fat32-scan' + self.extension)).touch()
        calls = []
        with self.assertRaisesRegex(RecoveryError, 'fls and icat versions differ'):
            self.construct({'fls': b'one', 'icat': b'two'}, calls)
        self.assertEqual(len(calls), 2)


if __name__ == '__main__':
    unittest.main()
