"""The optional live-directory scan bounds diagnostics as well as candidates."""
import unittest
from unittest.mock import patch

import test_exfat_directory_scan as fixture
from test_exfat_directory_scan import directory, entry


class ExfatWarningBudgetTests(unittest.TestCase):
    backend = fixture.ExfatDirectoryScanTests.backend
    scan = fixture.ExfatDirectoryScanTests.scan

    def test_reallocated_records_stop_with_explicit_incomplete_warning(self):
        rows = ''.join(entry('/old', i, suffix=' (deleted-realloc)') for i in range(20))
        with patch('recovery_core.tsk.METADATA_WARNING_LIMIT', 4):
            candidates, warnings, calls = self.scan({'2': rows + entry('/unprocessed', 40)})
        self.assertEqual(candidates, [])
        self.assertEqual(len(warnings), 4)
        self.assertIn('诊断', warnings[-1])
        self.assertIn('尚未处理', warnings[-1])
        self.assertEqual(len(calls), 1)

    def test_warning_budget_spans_directories_and_keeps_earlier_candidates(self):
        listings = {'2': directory('/first', 3) + directory('/second', 4),
                    '3': entry('/first/kept', 10) + entry('/first/old', 11, suffix=' (deleted-realloc)'),
                    '4': entry('/second/old', 12, suffix=' (deleted-realloc)') + entry('/second/skipped', 13)}
        with patch('recovery_core.tsk.METADATA_WARNING_LIMIT', 3):
            candidates, warnings, calls = self.scan(listings)
        self.assertEqual([c['inode'] for c in candidates], ['10'])
        self.assertEqual(len(warnings), 3)
        self.assertIn('诊断', warnings[-1])
        self.assertEqual(len(calls), 3)

    def test_directory_errors_share_budget_and_stop_remaining_queue(self):
        listings = {'2': ''.join(directory(f'/dir{i}', i) for i in range(3, 7)),
                    **{str(i): OSError('unreadable directory') for i in range(3, 7)}}
        with patch('recovery_core.tsk.METADATA_WARNING_LIMIT', 3):
            candidates, warnings, calls = self.scan(listings)
        self.assertEqual(candidates, [])
        self.assertEqual(len(warnings), 3)
        self.assertIn('诊断', warnings[-1])
        self.assertEqual([c[-1] for c in calls], ['2', '3', '4'])
