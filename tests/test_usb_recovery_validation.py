import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from recovery_core.common import RecoveryError, read_json, write_json
from tools import usb_recovery_validation as usb


def fixture_plan():
    return {
        'schema_version': 1, 'kind': 'physical_usb_fixture', 'fixture_id': 'a' * 32,
        'filesystem': 'NTFS', 'marker': '.recovery-usb-' + 'a' * 32,
        'reference_manifest': 'D:/evidence/reference.json', 'originals_directory': 'D:/evidence/originals',
        'target_count': 2,
        'source': {'kind': 'windows_volume', 'mount': 'E:\\', 'path': '\\\\.\\E:',
                   'guid': '\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\',
                   'size': 20 * 1024 * 1024, 'disk_numbers': [7], 'disk_ids': ['TEST-USB-ID'],
                   'sector_size': 512, 'system': False, 'filesystem': 'NTFS', 'label': 'USB_TEST'},
        'disk_guard': {'number': 7, 'friendly_name': 'Independent test USB', 'serial_number': 'TEST-SERIAL',
                       'unique_id': 'TEST-USB-ID', 'size': 32 * 1024 * 1024, 'sector_size': 512,
                       'bus_type': 'USB'}}


class UsbPlanTests(unittest.TestCase):
    def test_accepts_supported_filesystems_without_device_queries(self):
        for filesystem in ('NTFS', 'exFAT', 'FAT32'):
            plan = fixture_plan()
            plan['filesystem'] = plan['source']['filesystem'] = filesystem
            with patch.object(usb.windows, '_query_storage') as query:
                self.assertIs(usb.validate_plan(plan), plan)
            query.assert_not_called()

    def test_rejects_malformed_untrusted_plan_fields(self):
        changes = [
            ('schema_version', True), ('kind', 'image_fixture'), ('fixture_id', '../' + 'a' * 29),
            ('marker', '.recovery-usb-other'), ('filesystem', 'FAT16'), ('target_count', True),
            ('target_count', 0), ('target_count', 100001), ('source', None), ('disk_guard', []),
            ('reference_manifest', 'E:/reference.json'), ('originals_directory', 'E:/originals')]
        for key, value in changes:
            with self.subTest(key=key, value=value):
                plan = fixture_plan()
                plan[key] = value
                with self.assertRaises(RecoveryError):
                    usb.validate_plan(plan)

    def test_rejects_system_mixed_or_ambiguous_volume_identity(self):
        changes = [('kind', 'windows_disk'), ('system', True), ('system', 0), ('mount', 'E:'),
                   ('mount', 'e:\\'), ('path', '\\\\.\\PhysicalDrive7'), ('guid', ''),
                   ('disk_numbers', [7, 8]), ('disk_numbers', [True]), ('disk_ids', ['OTHER']),
                   ('disk_ids', ['TEST-USB-ID', 'OTHER']), ('size', True), ('size', 0),
                   ('size', 1 << 63), ('sector_size', True), ('sector_size', 4096), ('filesystem', 'exFAT')]
        for key, value in changes:
            with self.subTest(key=key, value=value):
                plan = fixture_plan()
                plan['source'][key] = value
                with self.assertRaises(RecoveryError):
                    usb.validate_plan(plan)

    def test_rejects_invalid_physical_guard(self):
        changes = [('number', True), ('number', -1), ('bus_type', 'NVMe'), ('bus_type', 'usb'),
                   ('friendly_name', ''), ('serial_number', ' '), ('serial_number', 'abc\n'),
                   ('unique_id', ''), ('size', True), ('size', 1), ('sector_size', True), ('sector_size', 123)]
        for key, value in changes:
            with self.subTest(key=key, value=value):
                plan = fixture_plan()
                plan['disk_guard'][key] = value
                with self.assertRaises(RecoveryError):
                    usb.validate_plan(plan)

    def test_rejects_device_unc_traversal_and_alternate_stream_paths(self):
        for value in ('', None, 'reference.json', 'D:reference.json', '/reference.json',
                      '\\\\server\\share\\reference.json', '\\\\?\\D:\\reference.json',
                      'D:/a/../reference.json', 'D:/a/./reference.json', 'D:/a./reference.json',
                      'D:/a /reference.json', 'D:/reference.json:other', 'D:/bad\n.json'):
            with self.subTest(value=value), self.assertRaises(RecoveryError):
                usb.local_absolute(value)
        self.assertEqual(usb.local_absolute('D:/evidence/reference.json'), Path('D:/evidence/reference.json'))

    def test_guard_comparison_rejects_swapped_serial_unique_id_bus_and_system(self):
        expected = fixture_plan()['disk_guard']
        actual = dict(expected, is_boot=False, is_system=False, offline=False)
        self.assertEqual(usb.compare_disk_guard(expected, [actual]), actual)
        for key, value in [('number', 8), ('number', True), ('serial_number', 'SWAPPED'),
                           ('unique_id', 'SWAPPED'), ('friendly_name', 'OTHER'), ('bus_type', 'NVMe'),
                           ('size', expected['size'] - 1), ('sector_size', 4096),
                           ('is_boot', True), ('is_system', True), ('offline', True), ('is_system', 0)]:
            with self.subTest(key=key), self.assertRaises(RecoveryError):
                usb.compare_disk_guard(expected, [dict(actual, **{key: value})])
        for rows in (None, actual, [], [actual, actual], [None]):
            with self.subTest(rows=rows), self.assertRaises(RecoveryError):
                usb.compare_disk_guard(expected, rows)

    def test_storage_query_is_read_only_and_validates_its_result(self):
        expected = fixture_plan()['disk_guard']
        actual = dict(expected, is_boot=False, is_system=False, offline=False)
        with patch.object(usb.windows, '_query_storage', return_value=[actual]) as query:
            self.assertEqual(usb.query_disk_guard(expected), actual)
        script = query.call_args.args[0]
        self.assertIn('Get-Disk -Number 7', script)
        self.assertNotIn('Format-', script)
        self.assertNotIn('Set-', script)
        with patch.object(usb.windows, '_query_storage', return_value=[dict(actual, serial_number='wrong')]):
            with self.assertRaises(RecoveryError):
                usb.query_disk_guard(expected)

    def test_live_volume_requires_current_system_filesystem_and_marker_checks(self):
        plan = fixture_plan()
        with patch.object(usb.windows, 'check_volume', return_value=copy.deepcopy(plan['source'])), \
                patch.object(usb, 'query_disk_guard', return_value=plan['disk_guard']) as disk, \
                patch.object(usb, 'check_marker') as marker:
            result = usb.check_live_source(plan)
        self.assertTrue(result['marker_verified'])
        disk.assert_called_once_with(plan['disk_guard'])
        marker.assert_called_once_with(Path(plan['source']['mount']) / plan['marker'], plan['fixture_id'])
        for field, value in [('system', True), ('filesystem', 'exFAT'), ('label', 'another fixture')]:
            with patch.object(usb.windows, 'check_volume', return_value=dict(plan['source'], **{field: value})), \
                    patch.object(usb, 'query_disk_guard') as disk, self.assertRaises(RecoveryError):
                usb.check_live_source(plan)
            disk.assert_not_called()


class UsbFixtureSelectionTests(unittest.TestCase):
    @staticmethod
    def candidate(identifier, path, size=1, **fields):
        return dict(kind='file', id=identifier, original_path=path,
                    observed_path='/observed/' + identifier, size=size, **fields)

    def model(self, candidates):
        model = Mock()
        model.items = candidates
        model.checked = set()
        model.clear_checked.side_effect = model.checked.clear
        model.set_checked_rows.side_effect = lambda rows: model.checked.update(
            model.items[row]['id'] for row in rows)
        return model

    def test_only_original_fixture_paths_are_eligible_including_empty_samples(self):
        candidates = [self.candidate('other', '/Other/document.txt'),
                      self.candidate('text', '/Samples/中文.txt'),
                      self.candidate('orphan', None, size=0),
                      dict(kind='directory', id='directory', original_path='/Samples/nested'),
                      self.candidate('empty', '/Samples/nested/empty.bin', size=0)]
        candidates[2]['observed_path'] = '/Samples/orphan.txt'
        self.assertEqual(usb.fixture_candidate_rows(candidates), [1, 4])

    def test_fat32_observed_short_name_is_selected_without_inventing_original_path(self):
        short = self.candidate('short', None, recovery_method='fat32_metadata', path_evidence='fat32_name_incomplete')
        short['observed_path'] = '/Samples/_HORT.TXT'
        candidates = [self.candidate('long', '/Samples/完整名称.txt'), short]
        original = copy.deepcopy(candidates)
        self.assertEqual(usb.fixture_candidate_rows(candidates), [0])
        self.assertEqual(usb.fixture_candidate_rows(candidates, filesystem='FAT32'), [0, 1])
        with patch.object(usb, 'verify_originals', side_effect=AssertionError('originals read early')):
            self.assertEqual(usb.select_fixture_candidates(self.model(candidates), 2, {}, filesystem='FAT32'),
                             {'long', 'short'})
        self.assertEqual(candidates, original)
        for field, value in [('recovery_method', 'exfat_metadata'), ('path_evidence', 'filesystem_entry'),
                             ('observed_path', '/Other/_HORT.TXT')]:
            self.assertEqual(usb.fixture_candidate_rows([dict(short, **{field: value})], filesystem='FAT32'), [])
        with self.assertRaisesRegex(RecoveryError, 'ambiguous'):
            usb.fixture_candidate_rows([dict(short, observed_path='/Samples/../_HORT.TXT')], filesystem='FAT32')

    def test_similar_prefixes_and_observed_paths_cannot_impersonate_fixture_directory(self):
        paths = ('/Samples-other/file.txt', '/Samples2/file.txt', '/Other/Samples/file.txt',
                 '/samples/file.txt', 'Samples/file.txt', '\\Samples\\file.txt', '/Samples', None)
        candidates = [self.candidate(str(i), path) for i, path in enumerate(paths)]
        for candidate in candidates:
            candidate['observed_path'] = '/Samples/forged.txt'
        self.assertEqual(usb.fixture_candidate_rows(candidates), [])

    def test_ambiguous_or_escaping_fixture_paths_fail_without_normalization(self):
        for path in ('/Samples/../outside.txt', '/Samples/nested/../../outside.txt', '/Samples/./a.txt',
                     '/Samples//a.txt', '/Samples/', '/Samples/a. /b.txt', '/Samples/a.txt:stream',
                     '/Samples/..\\outside.txt', '/Samples/a\n.txt'):
            with self.subTest(path=path), self.assertRaisesRegex(RecoveryError, 'ambiguous'):
                usb.fixture_candidate_rows([self.candidate('sample', path)])

    def test_empty_or_excess_candidates_fail_without_silent_truncation(self):
        for candidates, expected_count in (([self.candidate('other', '/Other/a.txt')], 0),
                                           ([self.candidate(str(i), '/Samples/' + str(i)) for i in range(3)], 3)):
            with self.subTest(eligible_count=expected_count):
                model, record = self.model(candidates), {}
                with self.assertRaisesRegex(RecoveryError, 'No discovered|exceed'):
                    usb.select_fixture_candidates(model, 2, record)
                self.assertEqual(record, {'candidate_count': len(candidates), 'selection_scope': 'fixture_directory',
                                          'eligible_count': expected_count, 'selected_count': 0})
                model.set_checked_rows.assert_not_called()

    def test_fewer_discovered_targets_remain_selected_without_reading_independent_data(self):
        model = self.model([self.candidate('only', '/Samples/only.txt', size=0)])
        record = {}
        with patch.object(usb, 'verify_originals', side_effect=AssertionError('originals read early')), \
                patch.object(usb, 'read_json', side_effect=AssertionError('manifest read early')), \
                patch.object(usb, 'sha256_file', side_effect=AssertionError('independent content read early')), \
                patch('builtins.open', side_effect=AssertionError('file opened during selection')):
            selected = usb.select_fixture_candidates(model, 10, record)
        self.assertEqual(selected, {'only'})
        self.assertEqual((record['eligible_count'], record['selected_count']), (1, 1))
        self.assertNotIn('status', record)

    def test_real_candidate_model_replaces_prior_selection_with_exact_fixture_ids(self):
        try:
            from recovery_desktop.model import CandidateModel
        except ImportError:
            self.skipTest('Install desktop dependencies for model selection')
        model = CandidateModel()
        model.reset([self.candidate('orphan', None, size=0),
                     self.candidate('text', '/Samples/中文.txt', size=4),
                     self.candidate('empty', '/Samples/nested/empty.txt', size=0),
                     self.candidate('other', '/Other/document.txt', size=20)])
        model.set_checked_rows([0, 3])
        record = {}
        self.assertEqual(usb.select_fixture_candidates(model, 2, record), {'text', 'empty'})
        self.assertEqual(model.checked, {'text', 'empty'})
        self.assertEqual(model.checked_size, 4)
        self.assertEqual(record, {'candidate_count': 4, 'selection_scope': 'fixture_directory',
                                  'eligible_count': 2, 'selected_count': 2})

    def test_duplicate_ids_and_wrong_actual_gui_selection_are_rejected(self):
        model = self.model([self.candidate('same', '/Samples/a.txt'), self.candidate('same', '/Samples/b.txt')])
        with self.assertRaisesRegex(RecoveryError, 'duplicate IDs'):
            usb.select_fixture_candidates(model, 2, {})
        model.set_checked_rows.assert_not_called()
        model = self.model([self.candidate('sample', '/Samples/a.txt'), self.candidate('outside', '/Other/a.txt')])
        model.set_checked_rows.side_effect = lambda rows: model.checked.add('outside')
        record = {}
        with self.assertRaisesRegex(RecoveryError, 'selection differs'):
            usb.select_fixture_candidates(model, 2, record)
        self.assertEqual(record['selected_count'], 1)


class UsbScanScopeTests(unittest.TestCase):
    @staticmethod
    def traversal(**changes):
        result = {'strategy': 'full_metadata', 'root_listing_completed': True,
                  'directories_discovered': 3, 'directories_visited': 3,
                  'directories_failed': 0, 'directories_pending': 0,
                  'budget_reached': False, 'complete': True}
        result.update(changes)
        return result

    def test_full_scope_requires_exhausted_statistics_and_records_them(self):
        for scope in ('full_metadata', 'ntfs_metadata', 'fat32_metadata'):
            for directories in (0, 3):
                with self.subTest(scope=scope, directories=directories):
                    statistics = self.traversal(directories_discovered=directories, directories_visited=directories)
                    record = {'scan_scope': scope}
                    usb.record_scan_warnings(record, [], statistics)
                    self.assertEqual(record['metadata_traversal'], statistics)
                    self.assertEqual(record['scan_warnings'], [])
                    self.assertTrue(record['scan_scope_complete'])
                    self.assertNotIn('status', record)

    def test_missing_or_invalid_statistics_fail_even_with_exact_sample_matches(self):
        invalid = [None, [], {}, self.traversal(strategy='reachable_directories')]
        for field in ('root_listing_completed', 'budget_reached', 'complete'):
            for value in (None, 0, 1, 'true'):
                invalid.append(self.traversal(**{field: value}))
        for field in ('directories_discovered', 'directories_visited', 'directories_failed', 'directories_pending'):
            for value in (None, True, False, -1, 0.0, '0'):
                invalid.append(self.traversal(**{field: value}))
        for field in self.traversal():
            statistics = self.traversal()
            del statistics[field]
            invalid.append(statistics)
        for statistics in invalid:
            with self.subTest(statistics=statistics):
                record = {'scan_scope': 'full_metadata', 'target_count': 10,
                          'exact_content_matches': 10, 'scan_scope_complete': True}
                with self.assertRaisesRegex(RecoveryError, 'missing or invalid|strategy is invalid'):
                    usb.record_scan_warnings(record, [], statistics)
                self.assertEqual(record['metadata_traversal'], statistics)
                self.assertFalse(record['scan_scope_complete'])
                self.assertNotIn('status', record)

    def test_incomplete_inconsistent_failed_or_budget_limited_traversal_fails(self):
        for changes in ({'root_listing_completed': False}, {'complete': False}, {'budget_reached': True},
                        {'directories_failed': 1}, {'directories_pending': 1},
                        {'directories_discovered': 4}, {'directories_visited': 4}):
            with self.subTest(changes=changes):
                statistics = self.traversal(**changes)
                record = {'scan_scope': 'full_metadata'}
                with self.assertRaisesRegex(RecoveryError, 'did not exhaust'):
                    usb.record_scan_warnings(record, [], statistics)
                self.assertEqual(record['metadata_traversal'], statistics)
                self.assertFalse(record['scan_scope_complete'])

    def test_full_scope_warnings_fail_even_when_statistics_claim_completion(self):
        for scope in ('full_metadata', 'ntfs_metadata', 'fat32_metadata'):
            for warning in ('已删除目录遍历达到 2000 上限', '目录遍历失败', 'Other unclassified diagnostic'):
                with self.subTest(scope=scope, warning=warning):
                    record = {'scan_scope': scope}
                    with self.assertRaisesRegex(RecoveryError, 'scan warnings'):
                        usb.record_scan_warnings(record, [warning], self.traversal())
                    self.assertEqual(record['scan_warnings'], [warning])
                    self.assertFalse(record['scan_scope_complete'])

    def test_quick_scope_does_not_require_or_claim_full_traversal(self):
        for statistics in (None, {}, self.traversal()):
            with self.subTest(statistics=statistics):
                record = {'scan_scope': 'reachable_directories', 'scan_scope_complete': True}
                warnings = ['快速范围不包含孤立记录']
                usb.record_scan_warnings(record, warnings, statistics)
                self.assertEqual(record['metadata_traversal'], statistics)
                self.assertEqual(record['scan_warnings'], warnings)
                self.assertFalse(record['scan_scope_complete'])
                self.assertNotIn('status', record)

    def test_quick_scope_must_still_disclose_its_orphan_limit(self):
        record = {'scan_scope': 'reachable_directories'}
        with self.assertRaisesRegex(RecoveryError, 'scope limit'):
            usb.record_scan_warnings(record, [])
        self.assertFalse(record['scan_scope_complete'])


class UsbEvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.plan = fixture_plan()
        self.originals = self.root / 'originals'
        (self.originals / 'Samples' / 'nested').mkdir(parents=True)
        self.reference = self.root / 'reference.json'
        self.plan.update(originals_directory=str(self.originals), reference_manifest=str(self.reference))
        self.files = []
        for name, data in [('中文.txt', '独立原件\n'.encode()), ('nested/image.png', b'independent png bytes')]:
            (self.originals / 'Samples' / name).write_bytes(data)
            self.files.append({'original_path': '/Samples/' + name, 'size': len(data),
                               'sha256': hashlib.sha256(data).hexdigest()})
        self.save_manifest()

    def save_manifest(self):
        self.reference.write_text(json.dumps({'schema_version': 1, 'files': self.files}), encoding='utf-8')

    def test_packaged_modules_allow_src_sibling_to_runtime_and_bundled_qt(self):
        package = self.root / 'portable-package'
        executable = package / 'runtime/python.exe'
        modules = {'recovery_core': package / 'src/recovery_core/__init__.py',
                   'recovery_core.service': package / 'src/recovery_core/service.py',
                   'recovery_desktop.app': package / 'src/recovery_desktop/app.py',
                   'PySide6.QtWidgets': package / 'runtime/Lib/site-packages/PySide6/QtWidgets.pyd'}
        usb.validate_installed_modules(executable, modules)
        for name, path in [
                ('recovery_core', self.root / 'development/src/recovery_core/__init__.py'),
                ('recovery_desktop.app', package / 'runtime/Lib/site-packages/recovery_desktop/app.py'),
                ('PySide6.QtWidgets', self.root / 'other-package/runtime/Lib/site-packages/PySide6/QtWidgets.pyd'),
                ('PySide6.QtWidgets', package / 'src/PySide6/QtWidgets.pyd'),
                ('unexpected.module', package / 'src/unexpected/module.py')]:
            with self.subTest(name=name, path=path), self.assertRaises(RecoveryError):
                usb.validate_installed_modules(executable, dict(modules, **{name: path}))
        with self.assertRaises(RecoveryError):
            usb.validate_installed_modules(self.root / '.venv/Scripts/python.exe', modules)

    def test_marker_requires_exact_bytes_regular_file_and_matching_fixture(self):
        marker = self.root / '.marker'
        marker.write_bytes(b'a' * 32)
        usb.check_marker(marker, 'a' * 32)
        for data in (b'', b'b' * 32, b'a' * 32 + b'\n', b'\xef\xbb\xbf' + b'a' * 32):
            marker.write_bytes(data)
            with self.subTest(data=data), self.assertRaises(RecoveryError):
                usb.check_marker(marker, 'a' * 32)
        with self.assertRaises(RecoveryError):
            usb.check_marker(self.root, 'a' * 32)
        with self.assertRaises(FileNotFoundError):
            usb.check_marker(self.root / 'missing', 'a' * 32)

    def test_independent_originals_are_rehashed_and_target_count_checked(self):
        result = usb.verify_originals(self.plan)
        self.assertEqual(result['originals'], self.files)
        self.assertEqual(result['manifest_sha256'], hashlib.sha256(self.reference.read_bytes()).hexdigest())
        with self.assertRaisesRegex(RecoveryError, 'count'):
            usb.verify_originals(dict(self.plan, target_count=3))
        (self.originals / 'Samples' / '中文.txt').write_bytes(b'changed')
        with self.assertRaisesRegex(RecoveryError, 'differs'):
            usb.verify_originals(self.plan)

    def test_original_manifest_cannot_escape_duplicate_or_invent_digest(self):
        original = copy.deepcopy(self.files)
        for field, value in [('original_path', '/Samples/../outside.txt'),
                             ('original_path', '/Samples/a.txt:stream'), ('original_path', '/Other/a.txt'),
                             ('original_path', '/Samples//a.txt'), ('original_path', '/Samples/a. /b.txt'),
                             ('original_path', '/Samples/中文.txt'), ('size', True), ('sha256', 'z' * 64)]:
            self.files = copy.deepcopy(original)
            self.files[1][field] = value
            self.save_manifest()
            with self.subTest(field=field, value=value), self.assertRaises(RecoveryError):
                usb.verify_originals(self.plan)

    def test_reparse_attributes_are_rejected_without_following_target(self):
        info = self.reference.stat()
        class Reparse:
            st_mode = info.st_mode
            st_file_attributes = 0x400
        with patch.object(Path, 'lstat', return_value=Reparse()), self.assertRaisesRegex(RecoveryError, 'Reparse'):
            usb.regular_without_links(self.reference)

    def test_original_mutation_during_hash_is_rejected(self):
        real_hash = usb.sha256_file
        def mutate(path):
            digest = real_hash(path)
            path.write_bytes(path.read_bytes() + b'changed')
            return digest
        with patch.object(usb, 'sha256_file', side_effect=mutate), self.assertRaisesRegex(RecoveryError, 'changed'):
            usb.verify_originals(self.plan)

    def test_same_disk_check_rejects_wrong_errors_and_any_created_output(self):
        forbidden = self.root / 'forbidden'
        def denied():
            raise RecoveryError('与源文件位于同一块物理磁盘')
        self.assertIn('同一块', usb.expect_rejected(denied, forbidden))
        self.assertFalse(forbidden.exists())
        with self.assertRaises(RecoveryError):
            usb.expect_rejected(lambda: None, forbidden)
        def unrelated():
            raise RecoveryError('unrelated failure')
        with self.assertRaises(RecoveryError):
            usb.expect_rejected(unrelated, forbidden)
        def creates_then_rejects():
            forbidden.mkdir()
            denied()
        with self.assertRaises(RecoveryError):
            usb.expect_rejected(creates_then_rejects, forbidden)
        with self.assertRaisesRegex(RecoveryError, 'already exists'):
            usb.expect_rejected(denied, forbidden)

    @unittest.skipUnless(os.name == 'nt', 'Windows-only acceptance entry point')
    def test_unsafe_destination_never_creates_output_or_launches_ui(self):
        plan_file, output = self.root / 'plan.json', self.root / 'acceptance'
        write_json(plan_file, self.plan)
        with patch.object(usb.windows, 'is_admin', return_value=True), \
                patch.object(usb, 'check_live_source', return_value={'guard': 'verified'}), \
                patch.object(usb.windows, 'ensure_safe_locations', side_effect=RecoveryError('same disk')), \
                patch.object(usb, 'run_desktop') as desktop, self.assertRaises(RecoveryError):
            usb.run(plan_file, output, self.root)
        desktop.assert_not_called()
        self.assertFalse(output.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows-only acceptance entry point')
    def test_ui_failure_preserves_json_log_and_partial_measurements(self):
        plan_file, output = self.root / 'plan.json', self.root / 'acceptance'
        write_json(plan_file, self.plan)
        def failed(plan, directory, tsk, record, installed, exfat_scan_scope):
            self.assertEqual(exfat_scan_scope, 'full')
            record.update(candidate_count=3, exact_content_matches=1)
            raise RecoveryError('controlled export failure')
        with patch.object(usb.windows, 'is_admin', return_value=True), \
                patch.object(usb, 'check_live_source', return_value={'guard': 'verified'}), \
                patch.object(usb.windows, 'ensure_safe_locations'), \
                patch.object(usb, 'run_desktop', side_effect=failed), self.assertRaises(RecoveryError):
            usb.run(plan_file, output, self.root)
        report = read_json(output / 'usb-acceptance.json')
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(report['candidate_count'], 3)
        self.assertEqual(report['exact_content_matches'], 1)
        self.assertEqual(report['source_verification'], 'live_volume_identity_only')
        self.assertFalse(report['source_byte_immutability_claimed'])
        self.assertIn('controlled export failure', (output / 'usb-acceptance.log').read_text(encoding='utf-8'))

    def test_invalid_scan_scope_is_rejected_before_reading_plan_or_device(self):
        with patch.object(usb, 'regular_without_links') as read_plan, \
                patch.object(usb, 'check_live_source') as device, self.assertRaisesRegex(RecoveryError, 'scope'):
            usb.run(self.root / 'missing.json', self.root / 'output', self.root, exfat_scan_scope='unknown')
        read_plan.assert_not_called()
        device.assert_not_called()


if __name__ == '__main__':
    unittest.main()
