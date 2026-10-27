"""FAT32 USB acceptance evidence gates; only temporary host files are used."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from recovery_core.common import RecoveryError, sha256_file
from recovery_core.verification import verify
from tools import usb_recovery_validation as usb


SHORT = '/Samples/SHORT.TXT'
LARGE = '/Samples/large-independent-64MiB.bin'


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


class Fat32UsbVerificationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.export = self.root / 'export'
        self.export.mkdir()
        self.reference = self.root / 'reference.json'
        self.plan = {'filesystem': 'FAT32', 'target_count': 12}
        self.originals, self.results, self.payloads = [], [], []
        names = [f'/Samples/独立长文件名-{index}.txt' for index in range(10)] + [LARGE, SHORT]
        for index, name in enumerate(names):
            # Small distinct bytes exercise the actual verifier; the separate
            # original-profile tests enforce the real 64 MiB prerequisite.
            data = f'independent content {index}\n'.encode()
            saved_path = f'export-{index}.bin'
            (self.export / saved_path).write_bytes(data)
            unknown = name == SHORT
            self.payloads.append(data)
            self.originals.append({'original_path': name, 'size': len(data),
                                   'sha256': hashlib.sha256(data).hexdigest(),
                                   'path_expectation': 'unknown_short_initial' if unknown else 'original_path'})
            self.results.append({'candidate_id': str(index), 'status': 'exported_unverified',
                                 'saved_path': saved_path, 'original_path': None if unknown else name,
                                 'observed_path': '/Samples/_HORT.TXT' if unknown else name,
                                 'recovery_method': 'fat32_metadata',
                                 'path_evidence': 'fat32_name_incomplete' if unknown else 'fat32_directory_entry_unverified'})
        write_json(self.reference, {'schema_version': 1, 'files': self.originals})

    def evidence(self, results=None, *, status='completed'):
        saved = {'schema_version': 1, 'status': status,
                 'results': copy.deepcopy(self.results if results is None else results)}
        write_json(self.export / 'recovery.json', saved)
        verification = verify(self.export, self.reference)
        record = {'independent_originals': {'originals': copy.deepcopy(self.originals)}}
        return record, verification, saved

    def test_twelve_exact_contents_keep_eleven_paths_and_one_unknown_short_name(self):
        record, verification, saved = self.evidence()
        before = copy.deepcopy((verification, saved))
        usb.record_verification(record, self.plan, verification, saved)
        self.assertEqual((record['exact_content_matches'], record['correct_paths']), (12, 11))
        self.assertEqual(record['independently_verified_long_paths'], 11)
        self.assertTrue(record['all_content_verified'])
        self.assertTrue(record['all_expected_name_evidence_verified'])
        self.assertFalse(record['all_original_paths_verified'])
        self.assertEqual(record['unknown_short_names'], [{
            'independent_original_path': SHORT, 'candidate_id': '11',
            'observed_path': '/Samples/_HORT.TXT', 'reported_original_path': None,
            'content_matches': True}])
        self.assertEqual((verification, saved), before)

    def test_any_missing_or_wrong_content_fails_even_with_other_targets_matching(self):
        for index, result in enumerate(self.results):
            for missing in (False, True):
                path = self.export / result['saved_path']
                if missing:
                    path.unlink()
                else:
                    path.write_bytes(b'wrong independent bytes')
                record, verification, saved = self.evidence()
                with self.subTest(index=index, missing=missing), self.assertRaisesRegex(RecoveryError, 'lack exact bytes'):
                    usb.record_verification(record, self.plan, verification, saved)
                self.assertEqual(record['exact_content_matches'], 11)
                self.assertFalse(record['all_content_verified'])
                self.assertNotIn('all_expected_name_evidence_verified', record)
                path.write_bytes(self.payloads[index])

    def test_matching_bytes_do_not_override_incomplete_recovery_or_wrong_target_count(self):
        for status in ('cancelled', 'source_changed'):
            record, verification, saved = self.evidence(status=status)
            with self.subTest(status=status), self.assertRaisesRegex(RecoveryError, 'lack exact bytes'):
                usb.record_verification(record, self.plan, verification, saved)
            self.assertNotIn('all_expected_name_evidence_verified', record)
        record, verification, saved = self.evidence()
        with self.assertRaisesRegex(RecoveryError, 'lack exact bytes'):
            usb.record_verification(record, dict(self.plan, target_count=13), verification, saved)
        self.assertFalse(record['all_content_verified'])

    def test_lost_or_wrong_long_path_fails_despite_matching_content(self):
        for original in (None, '/Samples/incorrect-long-name.txt'):
            results = copy.deepcopy(self.results)
            results[0]['original_path'] = original
            record, verification, saved = self.evidence(results)
            self.assertEqual(verification['exact_content_matches'], 12)
            with self.subTest(original=original), self.assertRaisesRegex(RecoveryError, 'long-name target'):
                usb.record_verification(record, self.plan, verification, saved)

    def test_guessed_short_original_is_rejected_even_when_all_paths_match(self):
        results = copy.deepcopy(self.results)
        results[-1]['original_path'] = SHORT
        record, verification, saved = self.evidence(results)
        self.assertTrue(verification['all_targets_verified'])
        with self.assertRaisesRegex(RecoveryError, 'short-name evidence'):
            usb.record_verification(record, self.plan, verification, saved)
        self.assertNotIn('all_expected_name_evidence_verified', record)

    def test_wrong_metadata_or_name_evidence_cannot_pass_on_content_alone(self):
        for index, field, value, message in (
                (0, 'recovery_method', 'exfat_metadata', 'metadata candidate'),
                (-1, 'recovery_method', 'ntfs_metadata', 'metadata candidate'),
                (0, 'path_evidence', 'filesystem_entry', 'long-name target'),
                (-1, 'path_evidence', 'filesystem_entry', 'short-name evidence'),
                (-1, 'observed_path', SHORT, 'short-name evidence'),
                (-1, 'observed_path', '/Other/_HORT.TXT', 'short-name evidence'),
                (-1, 'observed_path', None, 'short-name evidence')):
            results = copy.deepcopy(self.results)
            results[index][field] = value
            record, verification, saved = self.evidence(results)
            with self.subTest(index=index, field=field, value=value), self.assertRaisesRegex(RecoveryError, message):
                usb.record_verification(record, self.plan, verification, saved)
            self.assertNotIn('all_expected_name_evidence_verified', record)

    def test_fat32_full_scope_rejects_failed_pending_or_budget_stops_after_exact_matches(self):
        complete = {'strategy': 'full_metadata', 'root_listing_completed': True,
                    'directories_discovered': 3, 'directories_visited': 3,
                    'directories_failed': 0, 'directories_pending': 0,
                    'budget_reached': False, 'complete': True}
        for changes, warnings in (({}, []), ({'directories_failed': 1}, []),
                ({'directories_pending': 1}, []), ({'directories_visited': 2}, []),
                ({'budget_reached': True}, []), ({'root_listing_completed': False}, []),
                ({'complete': False}, []), ({}, ['Incomplete directory search'])):
            record, verification, saved = self.evidence()
            usb.record_verification(record, self.plan, verification, saved)
            record['scan_scope'] = 'fat32_metadata'
            statistics = dict(complete, **changes)
            with self.subTest(changes=changes, warnings=warnings):
                if changes or warnings:
                    with self.assertRaises(RecoveryError):
                        usb.record_scan_warnings(record, warnings, statistics)
                    self.assertFalse(record['scan_scope_complete'])
                else:
                    usb.record_scan_warnings(record, warnings, statistics)
                    self.assertTrue(record['scan_scope_complete'])
                self.assertEqual(record['metadata_traversal'], statistics)


class Fat32UsbOriginalProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)
        cls.originals = cls.root / 'originals'
        (cls.originals / 'Samples').mkdir(parents=True)
        (cls.originals / SHORT.lstrip('/')).write_bytes(b'independent short-name original\n')
        # One sparse host file is shared unchanged across tests; no USB is used.
        with (cls.originals / LARGE.lstrip('/')).open('wb') as stream:
            stream.truncate(64 * 1024 * 1024)
        cls.files = []
        for name in (SHORT, LARGE):
            path = cls.originals / name.lstrip('/')
            cls.files.append({'original_path': name, 'size': path.stat().st_size,
                              'sha256': sha256_file(path),
                              'path_expectation': 'unknown_short_initial' if name == SHORT else 'original_path'})

    def plan(self, files=None, *, profile='fat32-deletion-v1', root=None):
        files = copy.deepcopy(self.files if files is None else files)
        reference = self.root / 'reference.json'
        write_json(reference, {'schema_version': 1, 'fixture_profile': profile, 'files': files})
        return {'filesystem': 'FAT32', 'target_count': len(files),
                'originals_directory': str(self.originals if root is None else root),
                'reference_manifest': str(reference)}

    def test_exact_independent_profile_is_rehashed_and_keeps_name_expectations(self):
        result = usb.verify_originals(self.plan())
        self.assertEqual(result['originals'], self.files)
        self.assertEqual(result['manifest_sha256'], sha256_file(self.root / 'reference.json'))

    def test_missing_short_or_large_target_fails_even_when_remaining_count_agrees(self):
        for missing, message in ((SHORT, 'short-name target is missing'), (LARGE, '64 MiB target is missing')):
            files = [item for item in self.files if item['original_path'] != missing]
            with self.subTest(missing=missing), self.assertRaisesRegex(RecoveryError, message):
                usb.verify_originals(self.plan(files))

    def test_matching_small_file_cannot_impersonate_required_large_target(self):
        small_root = self.root / 'small-originals'
        (small_root / 'Samples').mkdir(parents=True)
        files = copy.deepcopy(self.files)
        for item in files:
            data = b'valid but too small'
            (small_root / item['original_path'].lstrip('/')).write_bytes(data)
            item.update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
        with self.assertRaisesRegex(RecoveryError, '64 MiB target is missing or has the wrong size'):
            usb.verify_originals(self.plan(files, root=small_root))

    def test_missing_profile_and_wrong_path_expectations_are_rejected(self):
        for profile in (None, 'standard', 'fat32-deletion-v2'):
            with self.subTest(profile=profile), self.assertRaisesRegex(RecoveryError, 'fixture profile'):
                usb.verify_originals(self.plan(profile=profile))
        for index in range(2):
            files = copy.deepcopy(self.files)
            files[index]['path_expectation'] = ('original_path' if index == 0 else 'unknown_short_initial')
            with self.subTest(index=index), self.assertRaisesRegex(RecoveryError, 'path expectation'):
                usb.verify_originals(self.plan(files))


if __name__ == '__main__':
    unittest.main()
