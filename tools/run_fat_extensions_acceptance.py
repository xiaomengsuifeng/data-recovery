"""Real-engine acceptance of FAT12/16, FAT32 backup BPBs and two-fragment PNG.

Creates new synthetic images and independent originals, never physical media.
The engine only receives images; expected bytes are compared after recovery.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import random
import struct
import sys
import traceback
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_fat32_acceptance import digest, require, runtime_evidence, save, sources
import legacy_fat_fixture
import fat32_carving_fixture
from fat32_fixture import create_fixture as fat32_fixture, FAT_SECTORS, RESERVED_SECTORS
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.partitions import inspect_image
from recovery_core.preview import preview
from recovery_core.service import scan, resume_scan, recover
from recovery_core.tsk import FAT32_CAPABILITY, Tsk

ROOT = Path(__file__).resolve().parents[1]


def legacy_content(image, layout):
    payloads = {'png': fat32_carving_fixture.png_bytes(), 'jpeg': fat32_carving_fixture.jpeg_bytes(),
                'docx': fat32_carving_fixture.office_bytes('docx'),
                'xlsx': fat32_carving_fixture.office_bytes('xlsx')}
    originals = image.parent / 'content-originals'
    originals.mkdir()
    start = (layout['offset'] + layout['heap']) * layout['sector_size']
    expected = []
    with image.open('r+b') as stream:
        for index, (kind, data) in enumerate(payloads.items()):
            (originals / ('sample.' + kind)).write_bytes(data)
            for allocated in (False, True):
                cluster = (600 if allocated else 300) + index * 20
                at = start + (cluster - 2) * layout['cluster_size']
                stream.seek(at)
                stream.write(data)
                if allocated:
                    for table in range(2):
                        table_at = (layout['offset'] + 1 + table * layout['fat_sectors']) * layout['sector_size']
                        stream.seek(table_at)
                        fat = bytearray(stream.read(layout['fat_sectors'] * layout['sector_size']))
                        count = (len(data) + layout['cluster_size'] - 1) // layout['cluster_size']
                        for number in range(cluster, cluster + count):
                            legacy_fat_fixture.set_entry(fat, number, (1 << layout['bits']) - 1, layout['bits'])
                        stream.seek(table_at)
                        stream.write(fat)
                else:
                    expected.append(dict(format=kind, image_offset=at, original=str(originals / ('sample.' + kind))))
    return expected


def check_metadata(directory, report, recovery, manifest, *, filesystem, matches):
    candidates = {c['observed_path']: c for c in report['candidates'] if c['recovery_method'].endswith('_metadata')}
    results = {r['candidate_id']: r for r in recovery['results']}
    checks = []
    for target in manifest['files']:
        observed = target['original_path'].replace('/SHORT.TXT', '/_HORT.TXT')
        if target['expectation'] == 'excluded':
            require(observed not in candidates, 'Live file was returned as deleted')
            continue
        candidate = candidates[observed]
        result = results[candidate['id']]
        original = directory / 'fixture/originals' / target['relative_path']
        actual = directory / 'export' / result['saved_path']
        exact = actual.stat().st_size == original.stat().st_size and digest(actual) == digest(original)
        require(digest(original) == target['sha256'], 'Independent original changed')
        require(exact == (target['expectation'] == 'match'), 'Incorrect content expectation: ' + observed)
        require(result['status'] == 'exported_unverified', 'Export falsely claims original verification')
        require(candidate['recovery_method'] == filesystem + '_metadata', 'Wrong metadata method')
        if observed.endswith('/_HORT.TXT'):
            require(candidate['original_path'] is None, 'Deleted first short-name letter was invented')
        checks.append(dict(observed_path=observed, exact_content=exact, status=result['status']))
    require(len(checks) == len(candidates) == matches + 2, 'Unexpected metadata candidate count')
    require(sum(row['exact_content'] for row in checks) == matches, 'Missing exact metadata matches')
    require(report['metadata_traversal']['complete'], 'Metadata traversal incomplete')
    return checks


def legacy_case(directory, backend, bits, sector, offset):
    directory.mkdir()
    layout = legacy_fat_fixture.create_fixture(directory / 'fixture', bits=bits, sector=sector, offset=offset)
    image = directory / 'fixture' / layout['image']
    content = legacy_content(image, layout)
    before = digest(image)
    partitions = inspect_image(image)
    require(len(partitions) == 1 and partitions[0]['filesystem'] == f'fat{bits}'
            and partitions[0]['offset'] == offset and partitions[0]['sector_size'] == sector,
            'Legacy FAT partition discovery differs')
    session = directory / 'session'
    options = dict(backend=backend, offset=offset, sector_size=sector,
                   deep_png=True, deep_jpeg=True, deep_office=True)
    # Exercise persisted metadata progress and the later content stages together.
    control = TaskControl()
    control.progress = lambda event: control.cancelled.set() if event['phase'] == 'directories' else None
    try:
        with task_scope(control):
            scan(image, session, **options)
    except OperationCancelled:
        pass
    else:
        raise AssertionError('Directory-stage cancellation was not observed')
    report = resume_scan(session, backend=backend)
    require(resume_scan(session, backend=backend) == report, 'Completed resume is not idempotent')
    content_candidates = [c for c in report['candidates'] if c['recovery_method'].endswith('_carving')]
    require(len(content_candidates) == 4, 'Allocated content was returned or free content lost')
    for candidate in report['candidates']:
        shown = preview(session, candidate['id'], backend)
        require(shown['kind'] in ('image', 'text') and shown['size'] == candidate['size'],
                'Candidate preview failed: ' + candidate['observed_path'])
    recovery = recover(session, directory / 'export', backend=backend)
    require(recovery['status'] == 'completed' and recovery['exported_unverified_count'] == 11,
            'Legacy FAT export incomplete')
    manifest = json.loads((directory / 'fixture/manifest.json').read_text(encoding='utf-8'))
    metadata = check_metadata(directory, report, recovery, manifest, filesystem=f'fat{bits}', matches=5)
    results = {r['candidate_id']: r for r in recovery['results']}
    checks = []
    for target in content:
        found = [c for c in content_candidates if c['carving']['image_offset'] == target['image_offset']]
        require(len(found) == 1, 'Missing or duplicate content candidate')
        candidate = found[0]
        actual = directory / 'export' / results[candidate['id']]['saved_path']
        require(digest(actual) == digest(Path(target['original'])), 'Content bytes differ from independent original')
        require(candidate['original_path'] is None, 'Content-only candidate claims an original path')
        checks.append(dict(format=target['format'], sha256=digest(actual), exact_content=True))
    after = digest(image)
    require(before == after, 'Legacy FAT source changed')
    result = dict(passed=True, filesystem=f'fat{bits}', sector_size=sector, offset=offset,
                  source_sha256_before=before, source_sha256_after=after,
                  candidate_count=len(report['candidates']), metadata=metadata, content=checks,
                  allocated_content_excluded=4, active_metadata_excluded=1, cancel_resume=True)
    save(directory / 'summary.json', result)
    return result


def fragmented_png():
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    random_bytes = random.Random(20261028).randbytes(16 * 16 * 3)
    rows = b''.join(b'\0' + random_bytes[row * 48:(row + 1) * 48] for row in range(16))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 16, 16, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def backup_png_case(directory, backend):
    directory.mkdir()
    fat32_fixture(directory / 'fixture', offset=128)
    image = directory / 'fixture/fat32.img'
    payload = fragmented_png()
    (directory / 'independent.png').write_bytes(payload)
    start = (128 + RESERVED_SECTORS + 2 * FAT_SECTORS + 998) * 512
    tail = start + 20 * 512
    with image.open('r+b') as stream:
        stream.seek(128 * 512 + 510)
        stream.write(b'\0\0')
        stream.seek(start)
        stream.write(payload[:512])
        stream.write(b'Unrelated cluster bytes' * 20)
        stream.seek(tail)
        stream.write(payload[512:])
    before = digest(image)
    partitions = inspect_image(image)
    require(len(partitions) == 1 and partitions[0]['offset'] == 128, 'Backup BPB partition discovery failed')
    session = directory / 'session'
    report = scan(image, session, backend=backend, offset=128, deep_png=True, reassemble_png=True)
    require(report['fat32_boot_sector'] == 6, 'Session did not disclose use of backup BPB')
    reconstructed = [c for c in report['candidates'] if c.get('carving', {}).get('reconstructed')]
    require(len(reconstructed) == 1, 'Missing or extra reconstructed PNG')
    candidate = reconstructed[0]
    shown = preview(session, candidate['id'], backend)
    require(shown['data'] == (directory / 'independent.png').read_bytes(), 'PNG preview differs from original')
    recovery = recover(session, directory / 'export', backend=backend)
    require(recovery['status'] == 'completed' and recovery['exported_unverified_count'] == 9, 'Backup BPB export incomplete')
    manifest = json.loads((directory / 'fixture/manifest.json').read_text(encoding='utf-8'))
    metadata = check_metadata(directory, report, recovery, manifest, filesystem='fat32', matches=6)
    result = next(r for r in recovery['results'] if r['candidate_id'] == candidate['id'])
    actual = directory / 'export' / result['saved_path']
    require(digest(actual) == digest(directory / 'independent.png'), 'Reconstructed PNG differs from original')
    require(result['status'] == 'exported_unverified', 'PNG export claims original verification')
    after = digest(image)
    require(before == after, 'FAT32 source changed')
    result = dict(passed=True, boot_sector=6, offset=128, metadata=metadata,
                  source_sha256_before=before, source_sha256_after=after,
                  reconstructed_png_exact=True, extents=candidate['carving']['extents'],
                  reconstructed_sha256=digest(actual), status='exported_unverified')
    save(directory / 'summary.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--tsk-bin', type=Path, required=True)
    parser.add_argument('--installed-runtime', action='store_true')
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir()
    result = dict(passed=False, physical_media_tested=False, operating_system_deletion_tested=False)
    try:
        result['runtime'] = runtime_evidence(args.installed_runtime, args.tsk_bin)
        extra = [Path(__file__).resolve(), Path(legacy_fat_fixture.__file__).resolve(),
                 Path(fat32_carving_fixture.__file__).resolve()]
        if args.installed_runtime:
            require(all(path.parent == ROOT / 'validation' for path in extra), 'Fixture escaped package')
        result['extra_sources'] = {str(p): digest(p) for p in extra}
        result['source_hashes_before'] = sources()
        backend = Tsk(args.tsk_bin.resolve())
        require(backend.versions.get('fat32-recovery') == FAT32_CAPABILITY, 'Wrong FAT32 helper capability')
        result['backend'] = dict(versions=backend.versions,
                                 hashes={name: digest(path) for name, path in backend.executables.items()})
        result['legacy'] = []
        for bits in (12, 16):
            for sector, offset in ((512, 0), (512, 128), (1024, 128), (2048, 0), (4096, 128)):
                result['legacy'].append(legacy_case(output / f'fat{bits}-{sector}-{offset}', backend, bits, sector, offset))
        result['fat32_backup_png'] = backup_png_case(output / 'fat32-backup-png', backend)
        result['runtime_after'] = runtime_evidence(args.installed_runtime, args.tsk_bin)
        result['source_hashes_after'] = sources()
        require(result['source_hashes_before'] == result['source_hashes_after'], 'Sources changed during acceptance')
        require(result['extra_sources'] == {str(p): digest(p) for p in extra}, 'Acceptance tools changed during execution')
        result['passed'] = True
    except Exception:
        result['error'] = traceback.format_exc()
    save(output / 'summary.json', result)
    print(json.dumps(dict(passed=result['passed'], output=str(output), error=result.get('error')), ensure_ascii=False))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
