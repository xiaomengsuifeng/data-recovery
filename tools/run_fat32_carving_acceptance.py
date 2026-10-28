"""Accept four-format FAT32 content carving on a NEW synthetic image.

Creates ordinary files only; never accepts a device or an existing source image.
Uses real TSK for metadata, then PNG/JPEG/DOCX/XLSX deep scanning, cancellation,
resume, preview, export and independent SHA verification. Native Windows Qt is
the default; --no-desktop explicitly records that the GUI was not tested.
Use --installed-runtime with the portable package's Python to verify its code,
Qt and TSK origins; this never falls back to repository application modules.
These are synthetic free-cluster bytes, not evidence of real media deletion.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
# The shared provenance gate configures source-mode imports; embedded Python
# already supplies the package's src path and only needs adjacent fixtures.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_fat32_acceptance import runtime_evidence as metadata_runtime_evidence
import fat32_carving_fixture
import recovery_core
import recovery_desktop


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def save(path, value):
    with Path(path).open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def runtime_evidence(installed, tsk_bin):
    evidence = metadata_runtime_evidence(installed, tsk_bin)
    extra = {'fat32_carving_fixture': str(Path(fat32_carving_fixture.__file__).resolve()),
             'run_fat32_carving_acceptance': str(Path(__file__).resolve())}
    if installed:
        # Also bind the shared checker to this package, rather than accepting
        # a checker which validates paths against another package's own ROOT.
        for name, path in {**extra, 'run_fat32_acceptance': evidence['modules']['run_fat32_acceptance']}.items():
            require(Path(path) == ROOT / 'validation' / (name + '.py'),
                    'Installed-runtime import escaped its packaged module directory: ' + name)
    evidence['modules'].update(extra)
    return evidence


def source_hashes():
    paths = list(Path(recovery_core.__file__).resolve().parent.glob('*.py'))
    paths += list(Path(recovery_desktop.__file__).resolve().parent.glob('*.py'))
    paths += [Path(__file__).resolve(), Path(fat32_carving_fixture.__file__).resolve(),
              Path(sys.modules['run_fat32_acceptance'].__file__).resolve(),
              Path(sys.modules['fat32_fixture'].__file__).resolve()]
    return {path.relative_to(ROOT).as_posix(): digest(path) for path in sorted(paths)}


def check_report(report, manifest):
    require(report['filesystem'] == 'fat32' and report['status'] == 'scanned', 'FAT32 scan did not complete')
    expected = {entry['format']: entry for entry in manifest['files']}
    rows = report['candidates']
    require(len(rows) == 4 and {item['carving']['format'] for item in rows} == set(expected),
            'Expected exactly one PNG, JPEG, DOCX and XLSX candidate')
    positives = {entry['format']: entry for entry in manifest['placements'] if entry['expected'] == 'match'}
    for item in rows:
        kind = item['carving']['format']
        expected_evidence = 'content_signature_only' if kind in ('docx', 'xlsx') else 'content_only'
        expected_method = 'office_carving' if kind in ('docx', 'xlsx') else kind + '_carving'
        require(item['original_path'] is None and item['inode'] is None
                and item['path_evidence'] == expected_evidence and item['recovery_method'] == expected_method,
                'Carving invented original naming evidence or used a different recovery method')
        require((item['carving']['sha256'], item['size'], item['carving']['image_offset']) ==
                (expected[kind]['sha256'], expected[kind]['size'], positives[kind]['image_offset']),
                'Recovered range/content differs from the independent positive: ' + kind)
    for key in ('carving', 'jpeg', 'office'):
        require(report[key]['scope'] == 'fat32_unallocated_clusters', 'Incorrect carving scope: ' + key)
    require(report['jpeg']['reconstructed_count'] == 0, 'Contiguous fixture unexpectedly used JPEG reconstruction')
    return {item['carving']['format']: item for item in rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New local evidence directory')
    parser.add_argument('--tsk-bin', type=Path, required=True, help='Real TSK binary directory')
    parser.add_argument('--offset', type=int, default=0, help='0 for raw; nonzero for synthetic MBR (0..2048)')
    parser.add_argument('--sector-size', type=int, choices=(512, 4096), default=512)
    parser.add_argument('--active-fat', type=int, choices=(0, 1), default=None,
                        help='Use a selected active FAT with a deliberately conflicting inactive copy')
    parser.add_argument('--no-desktop', action='store_true', help='Core-only evidence; does not claim native UI validation')
    parser.add_argument('--installed-runtime', action='store_true',
                        help='Require Python, Qt, application, fixtures and TSK from this portable package')
    args = parser.parse_args()
    if not args.no_desktop and os.name != 'nt':
        parser.error('Native acceptance requires Windows; use --no-desktop for explicit core-only validation')
    if not 0 <= args.offset <= 2048:
        parser.error('--offset must be between 0 and 2048')
    output = args.output.absolute()
    if str(output).startswith(('\\\\', '//')):
        parser.error('Only ordinary local output directories are allowed')
    runtime = runtime_evidence(args.installed_runtime, args.tsk_bin)
    source_before = source_hashes()
    output.mkdir()
    os.environ['QT_QPA_PLATFORM'] = 'windows' if not args.no_desktop else 'offscreen'
    from fat32_carving_fixture import create_fixture
    from recovery_core.common import read_json
    from recovery_core.control import OperationCancelled, TaskControl, task_scope
    from recovery_core.partitions import inspect_image
    from recovery_core.preview import preview
    from recovery_core.service import scan, resume_scan, recover
    from recovery_core.tsk import Tsk
    from recovery_core.verification import verify

    record = dict(schema_version=1, status='failed', scope='fat32_unallocated_clusters',
                  physical_media_tested=False, operating_system_deletion_tested=False,
                  native_desktop_tested=False, jpeg_fragment_reconstruction_tested=False,
                  partition_style='MBR' if args.offset else 'raw', offset=args.offset, sector_size=args.sector_size,
                  executable=sys.executable, core_module=recovery_core.__file__,
                  fixture_module=fat32_carving_fixture.__file__, source_files_before=source_before,
                  runtime=runtime,
                  screenshots=[], limitations=['Synthetic independent bytes, not actual operating-system deletion',
                  'Only four contiguous formats; no proof of lost original names, overwritten bytes or arbitrary fragments'])
    started = time.monotonic()
    app = window = image = None
    before = None
    originals = {}
    try:
        fixture_dir = output / 'fixture'
        manifest = create_fixture(fixture_dir, offset=args.offset, sector_size=args.sector_size,
                                  active_fat=args.active_fat)
        record['active_fat'] = args.active_fat
        image = fixture_dir / manifest['image']
        before = digest(image)
        originals = {item['relative_path']: digest(fixture_dir / 'originals' / item['relative_path'])
                     for item in manifest['files']}
        record.update(source_image=str(image), source_sha256_before=before,
                      original_hashes=originals, negative_controls=12, manifest=str(fixture_dir / 'manifest.json'))
        partitions = inspect_image(image)
        require([(item['offset'], item['sector_size'], item['filesystem']) for item in partitions] ==
                [(args.offset, args.sector_size, 'fat32')], 'Partition discovery differs from independent geometry')
        record['partitions'] = partitions
        backend = Tsk(args.tsk_bin.resolve())
        record['backend'] = backend.versions
        record['engine_sha256'] = {name: digest(path) for name, path in backend.executables.items()}
        baseline = scan(image, output / 'metadata-only', backend=backend, offset=args.offset,
                        sector_size=args.sector_size)
        require(baseline['candidates'] == [], 'Directory-free fixture produced metadata candidates')
        require(baseline['warnings'] == [], 'Directory-free metadata scan reported warnings')
        record['metadata_candidate_count'] = 0
        control, blocks = TaskControl(), []

        def cancel(event):
            if event['phase'] == 'office' and event['total'] > 0:
                blocks.append(event['completed'])
                if len(blocks) == 2:
                    control.cancelled.set()

        control.progress = cancel
        session = output / 'cancel-resume'
        try:
            with task_scope(control):
                scan(image, session, backend=backend, offset=args.offset, sector_size=args.sector_size,
                     deep_png=True, deep_jpeg=True, deep_office=True)
        except OperationCancelled:
            pass
        else:
            raise AssertionError('Requested cancellation did not occur')
        paused = read_json(session / 'scan-progress.json')
        require(paused['status'] == 'paused', 'Cancelled scan did not retain a paused checkpoint')
        require(all('result' in paused['stages'][stage] for stage in ('metadata', 'png', 'jpeg')),
                'Cancelled scan lost a completed earlier stage')
        require('partial' in paused['stages']['office'], 'Office block cursor was not durable')
        record['paused_office_cursor'] = paused['stages']['office']['partial']['cursor']
        with patch.object(backend, 'scan', side_effect=AssertionError('Completed metadata was scanned again')):
            resumed = resume_scan(session, backend=backend)
        matches = check_report(resumed, manifest)
        record.update(scan_cancel_resume=True, completed_metadata_reused=True, resumed_session=str(session),
                      resumed_summaries={key: resumed[key] for key in ('carving', 'jpeg', 'office')})

        if args.no_desktop:
            for kind, item in matches.items():
                shown = preview(session, item['id'], backend)
                original = next(entry for entry in manifest['files'] if entry['format'] == kind)
                require(original['text_sample'] in shown['text'] if original['text_sample'] else
                        hashlib.sha256(shown['data']).hexdigest() == original['sha256'], 'Core preview mismatch: ' + kind)
            recovered = output / 'recovered'
            recover(session, recovered, backend=backend)
            require(read_json(session / 'session.json') == resumed, 'Saved session changed')
            record['session_reopened'] = False
        else:
            from PySide6.QtWidgets import QApplication
            from recovery_desktop.app import RecoveryWindow, STYLE
            app = QApplication([])
            app.setStyle('Fusion')
            app.setStyleSheet(STYLE)
            require(app.platformName() == 'windows', 'Native Qt Windows platform was not used')
            record['qt_platform'] = app.platformName()
            window = RecoveryWindow(args.tsk_bin.resolve())
            errors = []
            window.show_error = errors.append
            window.workspace.setText(str(output))
            window.show()

            def wait():
                deadline = time.monotonic() + 600
                while window.worker is not None:
                    app.processEvents()
                    time.sleep(.01)
                    require(time.monotonic() < deadline, 'Native FAT32 content worker timed out')
                app.processEvents()
                require(not errors, '; '.join(errors))

            def screenshot(name):
                require(window.grab().save(str(output / name)), 'Native screenshot failed')
                record['screenshots'].append(name)

            window.load_image(image)
            wait()
            selected = window.partition.currentData()
            require((selected['filesystem'], selected['offset'], selected['sector_size']) ==
                    ('fat32', args.offset, args.sector_size), 'Desktop selected another partition')
            for option in (window.deep_png, window.deep_jpeg, window.deep_office):
                require(option.isEnabled(), 'FAT32 image content option is disabled')
                option.setChecked(True)
            window.reassemble_jpeg.setChecked(False)
            require(not window.deep_log.isEnabled() and not window.deep_log.isChecked(), 'NTFS log option available on FAT32')
            screenshot('01-image-options.png')
            window.scan_button.click()
            wait()
            matches = check_report(window.report, manifest)
            session = window.session
            record.update(desktop_session=str(session), native_scan_reexecuted=True)
            record['previews'] = []

            def preview_candidate(kind, item):
                window.search.setText(item['observed_path'])
                app.processEvents()
                require(window.proxy.rowCount() == 1, 'Native candidate filter is not unique')
                window.table.setCurrentIndex(window.proxy.index(0, 1))
                window.preview_button.click()
                wait()
                original = next(entry for entry in manifest['files'] if entry['format'] == kind)
                if kind in ('png', 'jpeg'):
                    require(not window.preview_image.pixmap().isNull() and window.preview_image.isVisible(),
                            'Native image preview failed: ' + kind)
                else:
                    require(original['text_sample'] in window.preview_text.toPlainText(), 'Native Office text mismatch: ' + kind)
                require('原名' in window.preview_note.text() and '未知' in window.preview_note.text(),
                        'Content preview omitted unknown original naming')

            for kind, item in matches.items():
                preview_candidate(kind, item)
                screenshot('02-' + kind + '-preview.png')
                record['previews'].append(kind)
            window.search.clear()
            app.processEvents()
            window.select_visible()
            require(len(window.model.checked) == 4, 'Native select-all did not select four candidates')
            with patch('recovery_desktop.app.QFileDialog.getExistingDirectory', return_value=str(output)):
                window.recover_button.click()
            wait()
            recovered = window.last_output
            require(recovered is not None, 'Native export did not create a recovery report')
            screenshot('03-exported.png')
            with patch('recovery_desktop.app.QFileDialog.getOpenFileName',
                       return_value=(str(session / 'session.json'), '扫描记录 (session.json)')):
                window.open_session()
            wait()
            reopened = check_report(window.report, manifest)
            require(window.session == session and reopened == matches, 'Native reopened session differs')
            preview_candidate('docx', reopened['docx'])
            screenshot('04-reopened.png')
            record.update(native_desktop_tested=True, session_reopened=True)
        # Expectations are supplied only to this independent post-export gate.
        recovery = read_json(recovered / 'recovery.json')
        require(recovery['status'] == 'completed' and recovery['source_verification'] == 'unchanged',
                'Image export did not preserve a completed/unchanged report')
        require(len(recovery['results']) == 4 and all(row['status'] == 'exported_unverified' for row in recovery['results']),
                'Content export must remain unverified until independent comparison')
        verification = verify(recovered, fixture_dir / 'manifest.json')
        save(output / 'verification.json', verification)
        require((verification['total_targets'], verification['exact_content_matches'], verification['correct_paths'],
                 verification['correct_filenames'], verification['correct_directories']) == (4, 4, 0, 0, 0),
                'Independent content/unknown-name verification failed')
        record.update(status='passed', exact_content_matches=4, correct_paths=0, recovered=str(recovered),
                      candidates=list(matches.values()), negative_controls_excluded=True)
    except BaseException as error:
        record.update(status='failed', error=str(error), error_type=type(error).__name__)
        (output / 'failure.log').write_text(traceback.format_exc(), encoding='utf-8')
    finally:
        if window is not None:
            if window.worker is not None:
                window.cancel_task()
                deadline = time.monotonic() + 35
                while window.worker is not None and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(.01)
            record['worker_stopped'] = window.worker is None
            if not record['worker_stopped']:
                record.update(status='failed', cleanup_error='Native worker did not stop')
            window.close()
            app.processEvents()
        if image is not None and before is not None:
            record['source_sha256_after'] = digest(image)
            record['source_unchanged'] = record['source_sha256_after'] == before
            record['originals_unchanged'] = all(digest(image.parent / 'originals' / name) == value
                                               for name, value in originals.items())
            if not record['source_unchanged'] or not record['originals_unchanged']:
                record.update(status='failed', invariant_error='Source image or independent original changed')
        record['source_code_unchanged'] = False
        try:
            record['runtime_after'] = runtime_evidence(args.installed_runtime, args.tsk_bin)
            record['source_files_after'] = source_hashes()
            record['source_code_unchanged'] = record['source_files_after'] == source_before
        except (AssertionError, OSError, ValueError) as error:
            record.update(status='failed', runtime_error=str(error))
        if not record['source_code_unchanged']:
            record.update(status='failed', invariant_error='Source code changed during acceptance')
        record['modules'] = record.get('runtime_after', runtime)['modules']
        record['elapsed_seconds'] = round(time.monotonic() - started, 3)
        save(output / 'fat32-carving-acceptance.json', record)
    print(json.dumps({key: record.get(key) for key in ('status', 'error', 'elapsed_seconds', 'exact_content_matches',
                                                     'correct_paths', 'native_desktop_tested')}, ensure_ascii=False))
    return 0 if record['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
