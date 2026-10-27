"""Read-only native acceptance of a USB fixture prepared by the Windows wrapper.

This helper never formats, deletes, locks, repairs, or writes the source volume.
The wrapper supplies the authorized device identity and retains its ownership
marker. Independent originals are read only after the desktop has exported the
discovered fixture-directory candidates. A live volume can establish identity
continuity, not byte immutability.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
if '--installed-runtime' not in sys.argv:
    sys.path.insert(0, str(ROOT / 'src'))

from recovery_core.common import RecoveryError, new_directory, read_json, sha256_file, write_json
from recovery_core import windows


def require(condition, message):
    if not condition:
        raise RecoveryError(message)


def local_absolute(value):
    """Reject device, UNC, alternate-stream and ambiguous Windows paths."""
    require(isinstance(value, str) and bool(value), 'A local absolute path is required.')
    path = PureWindowsPath(value)
    require(bool(re.fullmatch(r'[A-Za-z]:', path.drive)) and path.is_absolute()
            and ':' not in value[2:] and not any(ord(c) < 32 for c in value),
            'Only absolute local drive paths are allowed.')
    raw_parts = value[3:].replace('\\', '/').split('/')
    require(all(p not in ('.', '..') and not p.endswith((' ', '.')) for p in raw_parts),
            'Ambiguous or escaping path components are forbidden.')
    return Path(value)


def validate_plan(plan):
    """Validate the wrapper contract without querying or opening any device."""
    require(isinstance(plan, dict) and type(plan.get('schema_version')) is int
            and plan['schema_version'] == 1 and plan.get('kind') == 'physical_usb_fixture',
            'Unsupported physical USB fixture plan.')
    fixture = plan.get('fixture_id')
    require(isinstance(fixture, str) and bool(re.fullmatch('[0-9a-f]{32}', fixture)),
            'Invalid fixture ID.')
    require(plan.get('marker') == '.recovery-usb-' + fixture, 'Invalid ownership marker name.')
    require(plan.get('filesystem') in ('NTFS', 'exFAT', 'FAT32'), 'Unsupported fixture filesystem.')
    require(type(plan.get('target_count')) is int and 2 <= plan['target_count'] <= 100000,
            'Invalid independent target count.')
    source, guard = plan.get('source'), plan.get('disk_guard')
    require(isinstance(source, dict) and isinstance(guard, dict), 'Missing USB device identity.')
    require(source.get('kind') == 'windows_volume' and source.get('system') is False,
            'Only non-system Windows volumes are allowed.')
    mount = source.get('mount')
    require(isinstance(mount, str) and bool(re.fullmatch(r'[A-Z]:\\', mount)), 'Invalid volume mount.')
    require(source.get('path') == '\\\\.\\' + mount[:2], 'Device path does not match the mount.')
    require(isinstance(source.get('guid'), str) and bool(re.fullmatch(
        r'\\\\\?\\Volume\{[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\}\\',
        source['guid'])), 'Invalid volume GUID.')
    require(type(guard.get('number')) is int and guard['number'] >= 0,
            'Invalid physical disk number.')
    require(guard.get('bus_type') == 'USB', 'Only a USB physical disk is allowed.')
    for name in ('friendly_name', 'serial_number', 'unique_id'):
        require(isinstance(guard.get(name), str) and bool(guard[name].strip())
                and not any(ord(c) < 32 for c in guard[name]), 'Incomplete physical disk identity: ' + name)
    require(source.get('disk_numbers') == [guard['number']]
            and all(type(n) is int for n in source['disk_numbers'])
            and source.get('disk_ids') == [guard['unique_id']], 'Mixed or mismatched physical disks.')
    require(type(guard.get('size')) is int and 0 < guard['size'] < 1 << 63
            and type(source.get('size')) is int and 0 < source['size'] <= guard['size'],
            'Invalid disk or volume size.')
    require(type(guard.get('sector_size')) is int and guard['sector_size'] in (512, 1024, 2048, 4096)
            and type(source.get('sector_size')) is int and source['sector_size'] == guard['sector_size'],
            'Invalid or mismatched sector size.')
    require(source.get('filesystem', plan['filesystem']) == plan['filesystem'], 'Mismatched filesystem.')
    for field in ('reference_manifest', 'originals_directory'):
        path = local_absolute(plan.get(field))
        require(PureWindowsPath(str(path)).drive.upper() != mount[:2],
                'Independent originals must not be on the source volume.')
    return plan


def compare_disk_guard(expected, rows):
    require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict),
            'Cannot uniquely identify the physical USB disk.')
    actual = rows[0]
    for key in ('number', 'friendly_name', 'serial_number', 'unique_id', 'size', 'sector_size', 'bus_type'):
        require(type(actual.get(key)) is type(expected[key]) and actual[key] == expected[key],
                'Physical USB identity changed: ' + key)
    require(actual.get('is_boot') is False and actual.get('is_system') is False
            and actual.get('offline') is False, 'The USB source is system, boot, offline or unconfirmed.')
    return actual


def query_disk_guard(guard):
    # Only a validated integer is interpolated; the query contains no mutation.
    script = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$rows = @(Get-Disk -Number DISK_NUMBER | ForEach-Object {
  [pscustomobject]@{number=[int]$_.Number; friendly_name=[string]$_.FriendlyName
    serial_number=[string]$_.SerialNumber; unique_id=[string]$_.UniqueId
    size=[long]$_.Size; sector_size=[int]$_.LogicalSectorSize; bus_type=[string]$_.BusType
    is_boot=[bool]$_.IsBoot; is_system=[bool]$_.IsSystem; offline=[bool]$_.IsOffline}
})
ConvertTo-Json -InputObject $rows -Depth 4 -Compress
""".replace('DISK_NUMBER', str(guard['number']))
    return compare_disk_guard(guard, windows._query_storage(script))


def regular_without_links(path, *, directory=False):
    """Reject reparse points on the complete existing path, including parents."""
    for node in (path, *path.parents):
        info = node.lstat()
        require(not stat.S_ISLNK(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400,
                'Reparse points are forbidden in acceptance inputs: ' + str(node))
    info = path.stat()
    require(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode),
            'Acceptance input has the wrong file type: ' + str(path))
    return info


def check_marker(path, fixture):
    info = regular_without_links(path)
    require(info.st_size == 32 and path.read_bytes() == fixture.encode('ascii'),
            'USB ownership marker does not match this fixture.')


def check_live_source(plan):
    actual = windows.check_volume(plan['source'])
    require(actual.get('system') is False and actual.get('kind') == 'windows_volume'
            and actual.get('filesystem') == plan['filesystem'], 'Live volume type or system state changed.')
    if 'label' in plan['source']:
        require(actual.get('label') == plan['source']['label'], 'Live volume label changed.')
    disk = query_disk_guard(plan['disk_guard'])
    check_marker(Path(actual['mount']) / plan['marker'], plan['fixture_id'])
    return {'volume': actual, 'disk': disk, 'marker_verified': True}


def fixture_candidate_rows(candidates, *, filesystem=None):
    """Use discovered directory evidence without consulting independent data.

    FAT32's explicitly incomplete names remain unknown. Their observed paths
    establish fixture membership only, never original names or successful
    recovery. Every selected file is verified independently after export.
    """
    rows = []
    for row, item in enumerate(candidates):
        name = item.get('original_path')
        if (filesystem == 'FAT32' and name is None
                and item.get('recovery_method') == 'fat32_metadata'
                and item.get('path_evidence') == 'fat32_name_incomplete'):
            name = item.get('observed_path')
        if item.get('kind') != 'file' or not isinstance(name, str) or not name.startswith('/Samples/'):
            continue
        parts = name[1:].split('/')
        require('\\' not in name and ':' not in name and not any(ord(c) < 32 for c in name)
                and all(part and part not in ('.', '..') and not part.endswith((' ', '.')) for part in parts),
                'Discovered fixture path escapes or is ambiguous: ' + repr(name))
        rows.append(row)
    return rows


def select_fixture_candidates(model, target_count, record, *, filesystem=None):
    """Select every discovered /Samples/ file, including empty files, or fail."""
    record.update(candidate_count=len(model.items), selection_scope='fixture_directory',
                  eligible_count=0, selected_count=0)
    model.clear_checked()
    rows = fixture_candidate_rows(model.items, filesystem=filesystem)
    record['eligible_count'] = len(rows)
    require(rows, 'No discovered file candidates have eligible directory evidence under /Samples/.')
    require(len(rows) <= target_count,
            f'Discovered fixture candidates ({len(rows)}) exceed the planned target count ({target_count}); '
            'refusing to discard candidates or choose by independent content.')
    identifiers = {model.items[row]['id'] for row in rows}
    require(len(identifiers) == len(rows), 'Discovered fixture candidates have duplicate IDs.')
    model.set_checked_rows(rows)
    record['selected_count'] = len(model.checked)
    require(model.checked == identifiers, 'Desktop selection differs from the discovered fixture candidate IDs.')
    return identifiers


def record_scan_warnings(record, warnings, metadata_traversal=None):
    record['scan_warnings'] = list(warnings)
    record['metadata_traversal'] = metadata_traversal
    record['scan_scope_complete'] = False
    if record['scan_scope'] == 'reachable_directories':
        require(any('孤立' in warning for warning in record['scan_warnings']),
                'Fast exFAT scan did not disclose its orphan-record scope limit.')
        return
    require(isinstance(metadata_traversal, dict), 'Full metadata traversal statistics are missing or invalid.')
    require(metadata_traversal.get('strategy') == 'full_metadata',
            'Full metadata traversal strategy is invalid.')
    for field in ('root_listing_completed', 'budget_reached', 'complete'):
        require(type(metadata_traversal.get(field)) is bool,
                'Full metadata traversal boolean is missing or invalid: ' + field)
    for field in ('directories_discovered', 'directories_visited', 'directories_failed', 'directories_pending'):
        require(type(metadata_traversal.get(field)) is int and metadata_traversal[field] >= 0,
                'Full metadata traversal count is missing or invalid: ' + field)
    require(metadata_traversal['root_listing_completed'] and metadata_traversal['complete']
            and not metadata_traversal['budget_reached']
            and metadata_traversal['directories_failed'] == 0
            and metadata_traversal['directories_pending'] == 0
            and metadata_traversal['directories_discovered'] == metadata_traversal['directories_visited'],
            'Full metadata traversal did not exhaust all discovered directories successfully.')
    require(not record['scan_warnings'], 'Full metadata traversal reported scan warnings.')
    record['scan_scope_complete'] = True


def verify_originals(plan):
    """Post-export cross-check of manifest claims against independent originals."""
    root, reference = Path(plan['originals_directory']), Path(plan['reference_manifest'])
    regular_without_links(root, directory=True)
    regular_without_links(reference)
    manifest = read_json(reference)
    files = manifest.get('files')
    require(isinstance(files, list) and len(files) == plan['target_count'],
            'Independent manifest count differs from the plan.')
    fat32 = plan['filesystem'] == 'FAT32'
    if fat32:
        require(manifest.get('fixture_profile') == 'fat32-deletion-v1',
                'FAT32 acceptance requires the independent FAT32 fixture profile.')
    seen, originals = set(), []
    for item in files:
        require(isinstance(item, dict), 'Invalid independent original record.')
        name = item.get('original_path')
        require(isinstance(name, str) and name.startswith('/Samples/') and '\\' not in name
                and ':' not in name and not any(ord(c) < 32 for c in name), 'Invalid original sample path.')
        parts = name[1:].split('/')
        require(all(p and p not in ('.', '..') and not p.endswith((' ', '.')) for p in parts),
                'Original sample path escapes or is ambiguous.')
        key = name.casefold()
        require(key not in seen, 'Duplicate original sample path.')
        seen.add(key)
        require(type(item.get('size')) is int and item['size'] >= 0
                and isinstance(item.get('sha256'), str)
                and bool(re.fullmatch('[0-9a-f]{64}', item['sha256'])), 'Invalid original size or SHA-256.')
        original = root.joinpath(*parts)
        before = regular_without_links(original)
        digest = sha256_file(original)
        after = original.stat()
        require((before.st_size, before.st_mtime_ns, before.st_ino) ==
                (after.st_size, after.st_mtime_ns, after.st_ino), 'Original changed during verification.')
        require(after.st_size == item['size'] and digest == item['sha256'],
                'Independent original differs from its manifest: ' + name)
        original_record = {'original_path': name, 'size': after.st_size, 'sha256': digest}
        if fat32:
            expectation = 'unknown_short_initial' if name == '/Samples/SHORT.TXT' else 'original_path'
            require(item.get('path_expectation') == expectation, 'Invalid independent FAT32 path expectation.')
            original_record['path_expectation'] = expectation
        originals.append(original_record)
    if fat32:
        require('/samples/short.txt' in seen, 'The FAT32 short-name target is missing.')
        large = next((item for item in originals if item['original_path'] == '/Samples/large-independent-64MiB.bin'), None)
        require(large is not None and large['size'] == 64 * 1024 * 1024,
                'The independent FAT32 64 MiB target is missing or has the wrong size.')
    return {'manifest_sha256': sha256_file(reference), 'originals': originals}


def record_verification(record, plan, verification, saved):
    """Keep exact-byte and exact-name rates, including the known FAT32 loss."""
    for key in ('total_targets', 'exact_content_matches', 'correct_paths', 'correct_filenames', 'correct_directories'):
        record[key] = verification[key]
    record['all_original_paths_verified'] = verification['all_targets_verified']
    record['all_content_verified'] = (verification['total_targets'] == plan['target_count']
                                      and verification['exact_content_matches'] == plan['target_count'])
    require(verification['total_targets'] == plan['target_count']
            and record['all_content_verified'] and verification['recovery_completed'],
            'Some independent USB targets lack exact bytes; see verification.json.')
    if plan['filesystem'] != 'FAT32':
        require(verification['all_targets_verified'],
                'Some independent USB targets lack original paths; see verification.json.')
        return
    originals = {item['original_path']: item for item in record['independent_originals']['originals']}
    results = {item['candidate_id']: item for item in saved['results']}
    record['unknown_short_names'] = []
    known_names = 0
    for target in verification['targets']:
        original = originals.get(target['original_path'])
        require(original is not None, 'FAT32 verification target is not an independent original.')
        result = results.get(target['matched_candidate_id'])
        require(result is not None and result.get('recovery_method') == 'fat32_metadata',
                'FAT32 content was not exported from its metadata candidate.')
        if original['path_expectation'] == 'original_path':
            require(target['path_matches'] and result.get('path_evidence') == 'fat32_directory_entry_unverified',
                    'FAT32 long-name target lacks its independently verified original path: ' + target['original_path'])
            known_names += 1
        else:
            observed = result.get('observed_path')
            require(result.get('original_path') is None and target['reported_original_path'] is None
                    and result.get('path_evidence') == 'fat32_name_incomplete'
                    and isinstance(observed, str) and observed.casefold() == '/samples/_hort.txt',
                    'FAT32 short-name evidence was guessed, lost, or inconsistent.')
            record['unknown_short_names'].append({
                'independent_original_path': original['original_path'], 'candidate_id': result['candidate_id'],
                'observed_path': observed, 'reported_original_path': None, 'content_matches': target['content_matches']})
    require(len(record['unknown_short_names']) == 1 and known_names + 1 == plan['target_count']
            and verification['correct_paths'] == known_names,
            'FAT32 name-evidence coverage differs from its independent fixture profile.')
    record['independently_verified_long_paths'] = known_names
    record['all_expected_name_evidence_verified'] = True


def expect_rejected(operation, forbidden):
    require(not forbidden.exists(), 'Negative-check output already exists.')
    try:
        operation()
    except RecoveryError as error:
        require('同一块' in str(error) and not forbidden.exists(),
                'Same-disk protection failed or created source output.')
        return str(error)
    raise RecoveryError('Same-disk operation was unexpectedly allowed.')


def validate_installed_modules(executable, modules):
    runtime = Path(executable).resolve().parent
    require(runtime.name.lower() == 'runtime', 'Installed acceptance requires the packaged runtime.')
    roots = {'recovery_core': runtime.parent / 'src/recovery_core',
             'recovery_desktop': runtime.parent / 'src/recovery_desktop',
             'PySide6': runtime / 'Lib/site-packages/PySide6'}
    for name, path in modules.items():
        root = roots.get(name.split('.')[0])
        require(root is not None and Path(path).resolve().is_relative_to(root.resolve()),
                'Installed-runtime import escaped its packaged module directory: ' + name)


def runtime_evidence(installed):
    import PySide6.QtCore
    import PySide6.QtGui
    import PySide6.QtWidgets
    import recovery_core.service
    import recovery_core.preview
    import recovery_core.verification
    import recovery_desktop.app
    names = ('recovery_core', 'recovery_core.service', 'recovery_core.preview', 'recovery_core.windows',
             'recovery_core.verification', 'recovery_desktop', 'recovery_desktop.app',
             'PySide6.QtCore', 'PySide6.QtGui', 'PySide6.QtWidgets')
    modules = {name: str(Path(sys.modules[name].__file__).resolve()) for name in names}
    if installed:
        validate_installed_modules(sys.executable, modules)
    return {'executable': sys.executable, 'modules': modules, 'installed_runtime': installed}


def run_desktop(plan, output, tsk_bin, record, installed=False, exfat_scan_scope='full'):
    from PySide6.QtWidgets import QApplication, QScrollArea
    from recovery_core.service import recover, scan
    from recovery_core.tsk import Tsk
    from recovery_core.verification import verify
    from recovery_desktop.app import RecoveryWindow, STYLE

    record.update(runtime_evidence(installed))
    backend = Tsk(tsk_bin)
    app = QApplication([])
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    record['qt_platform'] = app.platformName()
    require(app.platformName() == 'windows', 'Native Windows Qt is required.')
    window = RecoveryWindow(tsk_bin)
    errors = []
    window.show_error = errors.append
    window.workspace.setText(str(output))
    window.show()

    def wait(timeout=600):
        deadline = time.monotonic() + timeout
        while window.worker is not None:
            app.processEvents()
            time.sleep(.01)
            require(time.monotonic() < deadline, 'USB desktop worker timed out.')
        app.processEvents()
        require(not errors, '; '.join(errors))

    def screenshot(name, control=None):
        if control is not None:
            parent = control.parentWidget()
            while parent:
                if isinstance(parent, QScrollArea):
                    parent.ensureWidgetVisible(control, 4, 4)
                    app.processEvents()
                parent = parent.parentWidget()
        path = output / name
        require(window.grab().save(str(path)), 'Could not save native screenshot.')
        record.setdefault('screenshots', []).append(str(path))

    def preview_type(suffix):
        # Restrict preview to the same discovered fixture set used for export.
        index = next((i for i, item in enumerate(window.model.items)
                      if item['id'] in eligible_ids and item['size'] > 0
                      and Path(item['original_path'] or item.get('observed_path') or '').suffix.lower() == suffix), None)
        require(index is not None, 'No discovered ' + suffix + ' candidate available for preview.')
        window.search.clear()
        window.kind.setCurrentIndex(0)
        app.processEvents()
        window.table.setCurrentIndex(window.proxy.mapFromSource(window.model.index(index, 1)))
        window.request_preview()
        wait()
        require(not window.preview_image.pixmap().isNull() and window.preview_image.isVisible()
                if suffix == '.png' else bool(window.preview_text.toPlainText()), 'Native preview failed.')
        return window.model.items[index]['id']

    try:
        options = (window.deep_png, window.deep_log, window.deep_jpeg,
                   window.reassemble_jpeg, window.deep_office)
        for option in options:
            option.setChecked(True)
        window.mode.setCurrentIndex(1)
        wait()
        identity = plan['source']
        choices = [i for i in range(window.partition.count())
                   if (row := window.partition.itemData(i)) and all(row.get(key) == identity[key]
                       for key in ('mount', 'guid', 'disk_numbers', 'disk_ids', 'size', 'sector_size'))]
        require(len(choices) == 1, 'Cannot uniquely select the authorized USB volume in the native list.')
        window.partition.setCurrentIndex(choices[0])
        require(all(not option.isEnabled() and not option.isChecked() for option in options),
                'Image-only options remained enabled for a live volume.')
        record['image_only_options_disabled'] = [
            'deep_png', 'deep_log', 'deep_jpeg', 'reassemble_jpeg', 'deep_office']
        if plan['filesystem'] == 'FAT32':
            require(not window.exfat_full_scan.isEnabled(), 'exFAT-only scope remained enabled for FAT32.')
            record['scan_scope'] = 'fat32_metadata'
        else:
            require(window.exfat_full_scan.isEnabled(), 'Live-volume scan scope is unavailable.')
            window.exfat_full_scan.setChecked(exfat_scan_scope == 'full')
            record['scan_scope'] = (('full_metadata' if exfat_scan_scope == 'full' else 'reachable_directories')
                                    if plan['filesystem'] == 'exFAT' else 'ntfs_metadata')
        record['scan_wait_budget_seconds'] = 7320 if record['scan_scope'] in ('full_metadata', 'fat32_metadata') else 600
        screenshot('01-volume-source.png', window.scan_button)
        record['source_before_scan'] = check_live_source(plan)
        forbidden = Path(identity['mount']) / ('recovery-rejected-' + plan['fixture_id'])
        record['same_disk_scan_rejected'] = expect_rejected(
            lambda: scan(windows.VolumeSource(identity['mount']), forbidden, backend=backend), forbidden)
        scan_started = time.monotonic()
        window.start_scan()
        require(not window.exfat_full_scan.isEnabled(), 'Scan scope remained editable while scanning.')
        try:
            wait(record['scan_wait_budget_seconds'])
        finally:
            record['scan_elapsed_seconds'] = round(time.monotonic() - scan_started, 3)
        require(window.report and window.report['status'] == 'scanned', 'Live scan did not complete.')
        record['session'] = str(window.session)
        record['candidate_count'] = len(window.model.items)
        record_scan_warnings(record, window.report.get('warnings', []), window.report.get('metadata_traversal'))
        require(all(window.report['source'].get(k) == identity[k] for k in
                    ('kind', 'path', 'guid', 'disk_numbers', 'disk_ids', 'size', 'sector_size')),
                'Desktop scan source differs from the guarded volume.')
        eligible_ids = select_fixture_candidates(window.model, plan['target_count'], record, filesystem=plan['filesystem'])
        previews = {}
        for suffix, kind in (('.txt', 'text'), ('.png', 'image')):
            previews[kind] = preview_type(suffix)
            screenshot('02-preview-' + kind + '.png',
                       window.preview_image if kind == 'image' else window.preview_text)
        record['previews'] = previews
        record['same_disk_export_rejected'] = expect_rejected(
            lambda: recover(window.session, forbidden, backend=backend), forbidden)
        record['same_disk_output_created'] = forbidden.exists()
        record['source_before_export'] = check_live_source(plan)
        window.search.clear()
        window.kind.setCurrentIndex(0)
        app.processEvents()
        require(select_fixture_candidates(window.model, plan['target_count'], record, filesystem=plan['filesystem']) == eligible_ids,
                'Discovered fixture candidates changed before export.')
        window.export_to(output, sorted(window.model.checked))
        wait()
        record['recovered'] = str(window.last_output)
        saved = read_json(window.last_output / 'recovery.json')
        record['source_verification'] = saved.get('source_verification')
        require(saved.get('status') == 'completed'
                and saved.get('source_verification') == 'live_volume_identity_only',
                'Live export did not complete with explicit identity-only verification.')
        # Independent data first enters the validation path after export ends.
        record['independent_originals'] = verify_originals(plan)
        verification = verify(window.last_output, Path(plan['reference_manifest']))
        write_json(output / 'verification.json', verification)
        record_verification(record, plan, verification, saved)
        screenshot('03-exported.png', window.back_results)
        session = window.session
        window.go_home()
        window.load_report(session, read_json(session / 'session.json'))
        app.processEvents()
        require(select_fixture_candidates(window.model, plan['target_count'], record, filesystem=plan['filesystem']) == eligible_ids,
                'Discovered fixture candidates changed when the session was reopened.')
        preview_type('.txt')
        screenshot('04-reopened.png', window.preview_text)
        record['session_reopened'] = True
        record['source_after'] = check_live_source(plan)
        require(verify_originals(plan) == record['independent_originals'],
                'Independent originals changed during post-export verification.')
        record['status'] = 'passed'
    finally:
        if window.worker is not None:
            window.cancel_task()
            deadline = time.monotonic() + 35
            while window.worker is not None and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.01)
        record['worker_stopped'] = window.worker is None
        window.close()
        app.processEvents()
        require(record['worker_stopped'], 'USB desktop worker did not stop during cleanup.')


def run(plan_path, output, tsk_bin, installed=False, exfat_scan_scope='full'):
    require(exfat_scan_scope in ('full', 'quick'), 'Unsupported exFAT scan scope.')
    regular_without_links(plan_path)
    plan = validate_plan(read_json(plan_path))
    require(os.name == 'nt' and windows.is_admin(), 'USB acceptance requires Windows administrator access.')
    # No output is created until its different physical disk has been confirmed.
    live = check_live_source(plan)
    windows.ensure_safe_locations(plan['source'], plan_path, output, tsk_bin,
                                  Path(plan['reference_manifest']), Path(plan['originals_directory']))
    if installed:
        require(tsk_bin.resolve() == Path(sys.executable).resolve().parent.parent / 'vendor/tsk/bin',
                'Installed-runtime acceptance requires the packaged TSK directory.')
    directory = new_directory(output)
    record = {'schema_version': 1, 'status': 'failed', 'scope': 'physical_usb_direct_deletion',
              'fixture_id': plan['fixture_id'], 'filesystem': plan['filesystem'],
              'source_verification': 'live_volume_identity_only', 'source_before': live,
              'physical_media_tested': True, 'target_count': plan['target_count'],
              'image_scan_resume_tested': False, 'source_byte_immutability_claimed': False}
    started = time.monotonic()
    try:
        run_desktop(plan, directory, tsk_bin, record, installed, exfat_scan_scope)
    except Exception as error:
        record.update(status='failed', error=str(error), error_type=type(error).__name__)
        with (directory / 'usb-acceptance.log').open('x', encoding='utf-8') as log:
            traceback.print_exc(file=log)
        raise
    finally:
        record['elapsed_seconds'] = round(time.monotonic() - started, 3)
        write_json(directory / 'usb-acceptance.json', record)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--tsk-bin', type=Path, required=True)
    parser.add_argument('--installed-runtime', action='store_true')
    parser.add_argument('--exfat-scan-scope', choices=('full', 'quick'), default='full',
                        help='Full metadata search by default; quick excludes whole-volume orphan records.')
    args = parser.parse_args()
    os.environ['QT_QPA_PLATFORM'] = 'windows'
    try:
        return run(args.plan.absolute(), args.output.absolute(), args.tsk_bin.absolute(),
                   args.installed_runtime, args.exfat_scan_scope)
    except (RecoveryError, OSError, ValueError) as error:
        print('USB acceptance failed: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
