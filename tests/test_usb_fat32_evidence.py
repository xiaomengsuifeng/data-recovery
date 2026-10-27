"""Independent host-file verification of FAT32 acceptance; no device access."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from recovery_core.common import RecoveryError, write_json
from recovery_core.verification import verify
from tools import usb_recovery_validation as usb


class Fat32NameEvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / 'recovered'
        self.output.mkdir()
        self.reference = self.root / 'manifest.json'
        self.plan = {'filesystem': 'FAT32', 'target_count': 2}
        self.originals, results = [], []
        for index, (name, data) in enumerate((('/Samples/中文长名称.txt', b'long original'),
                                              ('/Samples/SHORT.TXT', b'short original'))):
            (self.output / str(index)).write_bytes(data)
            self.originals.append({'original_path': name, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                                   'path_expectation': 'unknown_short_initial' if index else 'original_path'})
            results.append({'candidate_id': str(index), 'original_path': None if index else name,
                            'observed_path': '/Samples/_HORT.TXT' if index else name,
                            'status': 'exported_unverified', 'saved_path': str(index),
                            'recovery_method': 'fat32_metadata',
                            'path_evidence': 'fat32_name_incomplete' if index else 'fat32_directory_entry_unverified'})
        self.saved = {'schema_version': 1, 'status': 'completed', 'results': results}
        write_json(self.reference, {'schema_version': 1, 'files': self.originals})

    def verification(self):
        (self.output / 'recovery.json').write_text(json.dumps(self.saved), encoding='utf-8')
        return verify(self.output, self.reference)

    def record(self):
        return {'independent_originals': {'originals': copy.deepcopy(self.originals)}}

    def test_content_pass_preserves_unknown_original_name_and_full_path_failure(self):
        verification, record = self.verification(), self.record()
        before = copy.deepcopy(verification)
        usb.record_verification(record, self.plan, verification, self.saved)
        self.assertEqual(verification, before)
        self.assertTrue(record['all_content_verified'])
        self.assertFalse(record['all_original_paths_verified'])
        self.assertTrue(record['all_expected_name_evidence_verified'])
        self.assertEqual(record['independently_verified_long_paths'], 1)
        self.assertEqual(record['correct_paths'], 1)
        self.assertEqual(record['unknown_short_names'], [{
            'independent_original_path': '/Samples/SHORT.TXT', 'candidate_id': '1',
            'observed_path': '/Samples/_HORT.TXT', 'reported_original_path': None, 'content_matches': True}])
        self.assertIsNone(self.saved['results'][1]['original_path'])
        self.assertFalse(verification['all_targets_verified'])

    def test_missing_corrupt_or_cancelled_exports_cannot_pass_known_name_exception(self):
        for case in ('missing', 'corrupt', 'cancelled'):
            with self.subTest(case=case):
                if case == 'missing':
                    (self.output / '1').unlink()
                elif case == 'corrupt':
                    (self.output / '1').write_bytes(b'corrupted data')
                else:
                    (self.output / '1').write_bytes(b'short original')
                    self.saved['status'] = 'cancelled'
                record = self.record()
                with self.assertRaisesRegex(RecoveryError, 'exact bytes'):
                    usb.record_verification(record, self.plan, self.verification(), self.saved)
                self.assertNotIn('all_expected_name_evidence_verified', record)

    def test_short_name_must_be_unknown_with_exact_observed_directory_and_method(self):
        original = copy.deepcopy(self.saved)
        for field, value in (('original_path', '/Samples/SHORT.TXT'), ('observed_path', '/Other/_HORT.TXT'),
                             ('observed_path', '/Samples/SHORT.TXT'), ('observed_path', '/Samples/_HORT2.TXT'),
                             ('path_evidence', 'filesystem_entry'), ('recovery_method', 'exfat_metadata')):
            with self.subTest(field=field, value=value):
                self.saved = copy.deepcopy(original)
                self.saved['results'][1][field] = value
                with self.assertRaises(RecoveryError):
                    usb.record_verification(self.record(), self.plan, self.verification(), self.saved)

    def test_lfn_wrong_or_unknown_original_path_is_not_treated_as_expected_short_name_loss(self):
        for value in (None, '/Samples/wrong-long-name.txt', '/Other/中文长名称.txt'):
            with self.subTest(value=value):
                self.saved['results'][0]['original_path'] = value
                with self.assertRaisesRegex(RecoveryError, 'long-name target'):
                    usb.record_verification(self.record(), self.plan, self.verification(), self.saved)

    def test_ntfs_and_exfat_still_require_every_original_path(self):
        for filesystem in ('NTFS', 'exFAT'):
            with self.subTest(filesystem=filesystem), self.assertRaisesRegex(RecoveryError, 'original paths'):
                usb.record_verification(self.record(), dict(self.plan, filesystem=filesystem), self.verification(), self.saved)


if __name__ == '__main__':
    unittest.main()
