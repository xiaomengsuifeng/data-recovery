"""Release gates reject superficially successful but incomplete evidence."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from tools.release_checks import release_steps, validate_evidence


class ReleaseChecksTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.package = self.root / 'package'
        self.report = self.root / 'report.json'

    def data(self, kind):
        runtime = dict(executable=str(self.package / 'runtime/python.exe'))
        if kind == 'carving':
            return dict(status='passed', exact_content_matches=4, negative_controls_excluded=True,
                        source_unchanged=True, originals_unchanged=True, source_code_unchanged=True,
                        native_desktop_tested=True, worker_stopped=True, runtime_after=runtime)
        if kind == 'extensions':
            common = dict(passed=True, source_sha256_before='digest', source_sha256_after='digest')
            return dict(passed=True, legacy=[dict(common, filesystem=f'fat{bits}', sector_size=sector, offset=offset)
                         for bits in (12, 16) for sector, offset in ((512, 0), (512, 128), (1024, 128), (2048, 0), (4096, 128))],
                        fat32_backup_png=dict(common, reconstructed_png_exact=True), runtime_after=runtime,
                        source_hashes_before={'source': 'digest'}, source_hashes_after={'source': 'digest'})
        data = dict(status='passed', qt_platform='windows', package=str(self.package), **runtime,
                    inputs_unchanged=True, module_paths={'example': 'path'})
        if kind == 'soak':
            data.update(count=100000, requested_cycles=100, cycles=[{}] * 100,
                        resource_gate={'status': 'passed'}, cleanup=dict(window_deleted=True, live_workers=0))
        else:
            data.update(copy_exact=True, scroll_reached_end=True, keyboard_close=True, actual_dpr=1.25, scale=1.25)
        return data

    def validate(self, data, kind):
        self.report.write_text(json.dumps(data), encoding='utf-8')
        return validate_evidence(self.report, kind, self.package)

    def test_complete_reports_pass(self):
        for kind in ('carving', 'extensions', 'soak', 'details'):
            with self.subTest(kind=kind):
                data = self.data(kind)
                self.assertEqual(self.validate(data, kind), data)

    def test_report_must_exist_and_parse(self):
        with self.assertRaises(FileNotFoundError):
            validate_evidence(self.report, 'soak', self.package)
        self.report.write_text('{truncated', encoding='utf-8')
        with self.assertRaises(json.JSONDecodeError):
            validate_evidence(self.report, 'soak', self.package)
        with self.assertRaisesRegex(ValueError, 'Invalid report'):
            self.validate([], 'soak')
        with self.assertRaisesRegex(ValueError, 'Unknown release check'):
            self.validate({}, 'unknown')

    def test_recovery_cannot_hide_missing_content_or_changed_inputs(self):
        original = self.data('carving')
        for key in ('status', 'exact_content_matches', 'negative_controls_excluded', 'source_unchanged',
                    'originals_unchanged', 'source_code_unchanged', 'native_desktop_tested', 'worker_stopped'):
            with self.subTest(key=key):
                data = dict(original)
                data.pop(key)
                with self.assertRaises(ValueError):
                    self.validate(data, 'carving')

    def test_legacy_matrix_rejects_missing_duplicate_and_altered_cases(self):
        for mutation in ('missing', 'duplicate', 'changed', 'png', 'code'):
            with self.subTest(mutation=mutation):
                data = self.data('extensions')
                if mutation == 'missing':
                    data['legacy'].pop()
                elif mutation == 'duplicate':
                    data['legacy'][-1] = copy.deepcopy(data['legacy'][0])
                elif mutation == 'changed':
                    data['legacy'][0]['source_sha256_after'] = 'different'
                elif mutation == 'png':
                    data['fat32_backup_png']['reconstructed_png_exact'] = False
                else:
                    data['source_hashes_after'] = {}
                with self.assertRaises(ValueError):
                    self.validate(data, 'extensions')

    def test_borrowed_runtime_is_rejected_for_every_stage(self):
        for kind in ('carving', 'extensions', 'soak', 'details'):
            with self.subTest(kind=kind):
                data = self.data(kind)
                target = data.get('runtime_after', data)
                target['executable'] = str(self.root / 'other/python.exe')
                with self.assertRaisesRegex(ValueError, 'runtime'):
                    self.validate(data, kind)

    def test_soak_rejects_short_runs_resource_failures_and_unreleased_workers(self):
        for changes in (dict(count=1000), dict(requested_cycles=20), dict(cycles=[{}] * 99),
                        dict(resource_gate={'status': 'failed'}), dict(inputs_unchanged=False),
                        dict(cleanup=dict(window_deleted=True, live_workers=1)), dict(qt_platform='offscreen')):
            with self.subTest(changes=str(changes)[:70]), self.assertRaises(ValueError):
                self.validate(dict(self.data('soak'), **changes), 'soak')

    def test_details_require_real_dpi_copy_scroll_and_keyboard(self):
        for key, value in (('actual_dpr', 1.5), ('copy_exact', False), ('scroll_reached_end', False),
                           ('keyboard_close', False), ('module_paths', {}), ('package', 'other')):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.validate(dict(self.data('details'), **{key: value}), 'details')

    def test_release_plan_runs_recovery_in_package_and_keeps_outputs_outside(self):
        rows = release_steps(self.package, self.root / 'output', self.root / 'checkout')
        self.assertEqual(len(rows), 9)
        self.assertEqual(len({row[0] for row in rows}), 9)
        self.assertEqual(sum(row[3] == 'carving' for row in rows), 3)
        self.assertEqual(sum(row[3] == 'details' for row in rows), 4)
        for _, command, evidence, kind in rows:
            self.assertEqual(command[0], str(self.package / 'runtime/python.exe'))
            self.assertTrue(evidence.is_relative_to(self.root / 'output'))
            if kind in ('carving', 'extensions'):
                self.assertTrue(Path(command[2]).is_relative_to(self.package / 'validation'))
                self.assertIn('--installed-runtime', command)
