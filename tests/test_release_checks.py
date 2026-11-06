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
                        native_desktop_tested=True, worker_stopped=True, runtime_after=runtime,
                        **self.expected(kind))
        if kind == 'extensions':
            common = dict(passed=True, source_sha256_before='digest', source_sha256_after='digest')
            return dict(passed=True, legacy=[dict(common, filesystem=f'fat{bits}', sector_size=sector, offset=offset)
                         for bits in (12, 16) for sector, offset in ((512, 0), (512, 128), (1024, 128), (2048, 0), (4096, 128))],
                        fat32_backup_png=dict(common, reconstructed_png_exact=True), runtime_after=runtime,
                        source_hashes_before={'source': 'digest'}, source_hashes_after={'source': 'digest'})
        data = dict(status='passed', qt_platform='windows', package=str(self.package), **runtime,
                    inputs_unchanged=True, module_paths={'example': 'path'})
        if kind == 'soak':
            data.update(count=100000, requested_cycles=100, warmup=3, cycles=[{}] * 100,
                        resource_gate={'status': 'passed'}, cleanup=dict(window_deleted=True, live_workers=0))
        else:
            data.update(copy_exact=True, scroll_reached_end=True, keyboard_close=True, actual_dpr=1.25, scale=1.25)
        return data

    def expected(self, kind):
        return {'carving': dict(offset=0, sector_size=512, active_fat=None, partition_style='raw'),
                'soak': dict(count=100000, requested_cycles=100, warmup=3),
                'details': dict(scale=1.25)}.get(kind, {})

    def validate(self, data, kind, expected=None):
        self.report.write_text(json.dumps(data), encoding='utf-8')
        return validate_evidence(self.report, kind, self.package,
                                 expected=self.expected(kind) if expected is None else expected)

    def test_complete_reports_pass(self):
        for kind in ('carving', 'extensions', 'soak', 'details'):
            with self.subTest(kind=kind):
                data = self.data(kind)
                self.assertEqual(self.validate(data, kind), data)

    def test_report_must_exist_and_parse(self):
        with self.assertRaises(FileNotFoundError):
            validate_evidence(self.report, 'soak', self.package, expected=self.expected('soak'))
        self.report.write_text('{truncated', encoding='utf-8')
        with self.assertRaises(json.JSONDecodeError):
            validate_evidence(self.report, 'soak', self.package, expected=self.expected('soak'))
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

    def test_details_report_must_match_each_requested_scale(self):
        rows = release_steps(self.package, self.root / 'output', self.root / 'checkout')
        for name, _, _, kind, expected in rows:
            if kind != 'details':
                continue
            for reported_scale in (1, 1.25, 1.5, 2):
                with self.subTest(step=name, reported_scale=reported_scale):
                    data = dict(self.data(kind), scale=reported_scale, actual_dpr=reported_scale)
                    if reported_scale == expected['scale']:
                        self.assertEqual(self.validate(data, kind, expected), data)
                    else:
                        with self.assertRaisesRegex(ValueError, 'requested scale'):
                            self.validate(data, kind, expected)

    def test_recovery_report_must_match_each_requested_layout(self):
        rows = [row for row in release_steps(self.package, self.root / 'output', self.root / 'checkout')
                if row[3] == 'carving']
        for name, _, _, kind, expected in rows:
            for reported_name, _, _, _, reported in rows:
                with self.subTest(requested=name, reported=reported_name):
                    data = dict(self.data(kind), **reported)
                    if reported == expected:
                        self.assertEqual(self.validate(data, kind, expected), data)
                    else:
                        with self.assertRaisesRegex(ValueError, 'requested'):
                            self.validate(data, kind, expected)

    def test_missing_or_changed_requested_fields_are_rejected(self):
        for kind in ('carving', 'soak', 'details'):
            for key in self.expected(kind):
                for changed in ('missing', False, True, 'wrong', 999):
                    with self.subTest(kind=kind, key=key, value=changed):
                        data = self.data(kind)
                        if changed == 'missing':
                            data.pop(key)
                        else:
                            data[key] = changed
                        with self.assertRaisesRegex(ValueError, 'requested ' + key):
                            self.validate(data, kind)

    def test_incomplete_scenario_expectations_are_rejected(self):
        for kind in ('carving', 'soak', 'details'):
            for expected in ({}, {'unknown': 1}):
                with self.subTest(kind=kind, expected=expected), \
                        self.assertRaisesRegex(ValueError, 'Missing expected scenario'):
                    self.validate(self.data(kind), kind, expected)

    def test_release_plan_runs_recovery_in_package_and_keeps_outputs_outside(self):
        rows = release_steps(self.package, self.root / 'output', self.root / 'checkout')
        self.assertEqual(len(rows), 9)
        self.assertEqual(len({row[0] for row in rows}), 9)
        self.assertEqual(sum(row[3] == 'carving' for row in rows), 3)
        self.assertEqual(sum(row[3] == 'details' for row in rows), 4)
        for _, command, evidence, kind, expected in rows:
            self.assertEqual(command[0], str(self.package / 'runtime/python.exe'))
            self.assertTrue(evidence.is_relative_to(self.root / 'output'))
            if kind in ('carving', 'extensions'):
                self.assertTrue(Path(command[2]).is_relative_to(self.package / 'validation'))
                self.assertIn('--installed-runtime', command)
            if kind == 'carving':
                self.assertEqual(int(command[command.index('--offset') + 1]), expected['offset'])
                self.assertEqual(int(command[command.index('--sector-size') + 1]), expected['sector_size'])
                if expected['active_fat'] is None:
                    self.assertNotIn('--active-fat', command)
                else:
                    self.assertEqual(int(command[command.index('--active-fat') + 1]), expected['active_fat'])
                self.assertEqual(expected['partition_style'], 'MBR' if expected['offset'] else 'raw')
            elif kind == 'details':
                self.assertEqual(float(command[command.index('--scale') + 1]), expected['scale'])
            elif kind == 'soak':
                for option, field in (('--count', 'count'), ('--cycles', 'requested_cycles'), ('--warmup', 'warmup')):
                    self.assertEqual(int(command[command.index(option) + 1]), expected[field])
