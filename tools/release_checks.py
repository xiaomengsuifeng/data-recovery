"""Fixed, synthetic-only release checks and independently checked evidence."""
from pathlib import Path
import json


def release_steps(package, output, root):
    python = [str(package / 'runtime/python.exe'), '-B']
    validation = package / 'validation'
    backend = ['--tsk-bin', str(package / 'vendor/tsk/bin'), '--installed-runtime']
    rows = [('fat-extensions', python + [str(validation / 'run_fat_extensions_acceptance.py'),
             '--output', str(output / 'fat-extensions')] + backend,
             output / 'fat-extensions/summary.json', 'extensions', {})]
    for name, offset, sector_size, active_fat in (('fat32-raw', 0, 512, None), ('fat32-mbr', 128, 512, None),
                                                 ('fat32-4096-active', 128, 4096, 1)):
        options = ['--offset', str(offset), '--sector-size', str(sector_size)]
        if active_fat is not None:
            options += ['--active-fat', str(active_fat)]
        expected = dict(offset=offset, sector_size=sector_size, active_fat=active_fat,
                        partition_style='MBR' if offset else 'raw')
        rows.append((name, python + [str(validation / 'run_fat32_carving_acceptance.py'),
                    '--output', str(output / name)] + backend + options,
                    output / name / 'fat32-carving-acceptance.json', 'carving', expected))
    rows.append(('desktop-soak', python + [str(root / 'tools/run_desktop_soak.py'),
                 '--package', str(package), '--output', str(output / 'desktop-soak.json'),
                 '--count', '100000', '--cycles', '100', '--warmup', '3'],
                 output / 'desktop-soak.json', 'soak', dict(count=100000, requested_cycles=100, warmup=3)))
    for scale in ('1', '1.25', '1.5', '2'):
        name = 'file-details-' + scale
        rows.append((name, python + [str(root / 'tools/run_file_details_acceptance.py'),
                    '--package', str(package), '--output', str(output / name), '--scale', scale],
                    output / name / 'acceptance.json', 'details', dict(scale=float(scale))))
    return rows


def validate_evidence(path, kind, package, *, expected):
    """Exit code alone cannot certify a stage or an incomplete/borrowed report."""
    data = json.loads(path.read_text(encoding='utf-8'))
    def require(condition, message):
        if not condition:
            raise ValueError(f'{kind}: {message}')
    require(isinstance(data, dict), 'Invalid report')
    fields = {'extensions': set(), 'carving': {'offset', 'sector_size', 'active_fat', 'partition_style'},
              'soak': {'count', 'requested_cycles', 'warmup'}, 'details': {'scale'}}
    require(kind in fields, 'Unknown release check')
    require(isinstance(expected, dict) and set(expected) == fields[kind], 'Missing expected scenario')
    for key, value in expected.items():
        same_type = type(data.get(key)) is type(value)
        if key == 'scale':
            same_type = type(data.get(key)) in (int, float) and type(value) in (int, float)
        require(key in data and same_type and data[key] == value, 'Report differs from requested ' + key)
    if kind == 'extensions':
        require(data.get('passed') is True, 'Recovery stage failed')
        rows = data.get('legacy', [])
        expected_cases = {(f'fat{bits}', sector, offset) for bits in (12, 16)
                          for sector, offset in ((512, 0), (512, 128), (1024, 128), (2048, 0), (4096, 128))}
        require(len(rows) == 10 and {(r['filesystem'], r['sector_size'], r['offset']) for r in rows} == expected_cases,
                'Legacy FAT matrix incomplete')
        backup = data.get('fat32_backup_png', {})
        for row in [*rows, backup]:
            require(row.get('passed') is True and row.get('source_sha256_before')
                    and row.get('source_sha256_before') == row.get('source_sha256_after'), 'Source changed or case failed')
        require(backup.get('reconstructed_png_exact') is True, 'Reconstructed PNG mismatch')
        require(data.get('source_hashes_before') and data.get('source_hashes_before') == data.get('source_hashes_after'),
                'Source code changed')
    elif kind == 'carving':
        require(data.get('status') == 'passed' and data.get('exact_content_matches') == 4, 'Content match failed')
        require(all(data.get(key) is True for key in ('negative_controls_excluded', 'source_unchanged',
                'originals_unchanged', 'source_code_unchanged', 'native_desktop_tested', 'worker_stopped')),
                'Recovery invariants or native desktop failed')
    elif kind in ('soak', 'details'):
        require(data.get('status') == 'passed' and data.get('qt_platform') == 'windows', 'Native Qt check failed')
        require(data.get('package') == str(package) and Path(data['executable']).resolve() == package / 'runtime/python.exe',
                'Wrong package runtime')
        require(data.get('inputs_unchanged') is True and data.get('module_paths'), 'Missing immutable/runtime evidence')
        if kind == 'soak':
            require(data.get('count') == 100000 and data.get('requested_cycles') == 100
                    and len(data.get('cycles', [])) == 100, 'Soak workload incomplete')
            require(data.get('resource_gate', {}).get('status') == 'passed'
                    and data.get('cleanup', {}).get('window_deleted') is True
                    and data.get('cleanup', {}).get('live_workers') == 0, 'Resource or cleanup gate failed')
        else:
            require(data.get('copy_exact') is True and data.get('scroll_reached_end') is True
                    and data.get('keyboard_close') is True, 'Details interaction incomplete')
            require(data.get('actual_dpr') == data.get('scale') and data.get('scale') in (1, 1.25, 1.5, 2),
                    'Unexpected scale')
    if kind in ('extensions', 'carving'):
        runtime = data.get('runtime_after', {})
        # These package-contained validators check every imported module themselves.
        require(Path(runtime.get('executable', '')).resolve() == package / 'runtime/python.exe', 'Wrong recovery runtime')
    return data
