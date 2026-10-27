"""Independent FAT32 carving evidence; portable service tests use no TSK binary."""
import hashlib
import io
from pathlib import Path
import struct
import tempfile
import unittest
from xml.etree import ElementTree
import zipfile

from fat32_carving_fixture import (CLUSTER_COUNT, RESERVED_SECTORS, SCAN_BOUNDARY,
                                   create_fixture, jpeg_bytes, office_bytes, png_bytes)
from recovery_core.common import read_json
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.partitions import inspect_image
from recovery_core.preview import preview
from recovery_core.service import recover, resume_scan, scan
from recovery_core.verification import verify


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class EmptyMetadataBackend:
    """Only the empty directory listing is stubbed; actual FAT/data bytes are read."""
    versions = {'fls': 'empty-directory-fixture', 'icat': 'unused-for-content'}

    def __init__(self):
        self.calls = 0

    def scan(self, *args):
        self.calls += 1
        return [], []

    def extract_bitmap(self, *args):
        raise AssertionError('FAT32 must read its own FAT, not an NTFS bitmap')

    def extract(self, *args):
        raise AssertionError('Content-only recovery must not use directory-record extraction')


class Fat32CarvingEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_invalid_geometry_and_existing_output_are_rejected_before_overwrite(self):
        destination = self.root / 'fixture'
        for options in ({'offset': -1}, {'offset': True}, {'offset': 2049},
                        {'sector_size': True}, {'sector_size': 1024}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                create_fixture(destination, **options)
            self.assertFalse(destination.exists())
        destination.mkdir()
        retained = destination / 'owned.txt'
        retained.write_text('retain me', encoding='utf-8')
        with self.assertRaises(FileExistsError):
            create_fixture(destination)
        self.assertEqual(retained.read_text(encoding='utf-8'), 'retain me')

    def test_independent_payloads_decode_and_have_valid_zip_xml(self):
        from PySide6.QtGui import QImage
        self.assertEqual((QImage.fromData(png_bytes()).width(), QImage.fromData(png_bytes()).height()), (16, 12))
        self.assertEqual((QImage.fromData(jpeg_bytes()).width(), QImage.fromData(jpeg_bytes()).height()), (16, 8))
        for kind in ('docx', 'xlsx'):
            with zipfile.ZipFile(io.BytesIO(office_bytes(kind))) as archive:
                self.assertIsNone(archive.testzip())
                for name in archive.namelist():
                    ElementTree.fromstring(archive.read(name))

    def test_empty_directory_fat_controls_and_boundary_placements(self):
        for offset, sector in ((0, 512), (128, 4096)):
            with self.subTest(offset=offset, sector=sector):
                folder = self.root / str(sector)
                manifest = create_fixture(folder, offset=offset, sector_size=sector)
                image = folder / manifest['image']
                self.assertEqual(image.stat().st_size, (offset + manifest['total_sectors']) * sector)
                with image.open('rb') as source:
                    source.seek(manifest['data_start'])
                    self.assertEqual(source.read(sector), bytes(sector))
                    source.seek((offset + RESERVED_SECTORS) * sector)
                    fat = source.read(manifest['fat_sectors'] * sector)
                    self.assertEqual(source.read(len(fat)), fat)
                    for entry in manifest['placements']:
                        source.seek(entry['image_offset'])
                        self.assertEqual(hashlib.sha256(source.read(entry['size'])).hexdigest(), entry['sha256'])
                        values = [struct.unpack_from('<I', fat, cluster * 4)[0] for cluster in entry['clusters']]
                        self.assertTrue(all(value != 0 for value in values) if entry['allocated']
                                        else all(value == 0 for value in values))
                        if entry['expected'] == 'match':
                            relative = entry['image_offset'] - manifest['data_start'] - sector
                            self.assertGreater(relative % SCAN_BOUNDARY + min(entry['size'], 8), SCAN_BOUNDARY)
                            self.assertGreater(entry['image_offset'] % sector + entry['size'], sector)
                found = inspect_image(image)
                self.assertEqual([(item['offset'], item['sector_size'], item['filesystem']) for item in found],
                                 [(offset, sector, 'fat32')])
                self.assertEqual(manifest['cluster_count'], CLUSTER_COUNT)
                for entry in manifest['files']:
                    self.assertEqual(digest(folder / 'originals' / entry['relative_path']), entry['sha256'])

    def test_four_formats_export_exact_bytes_without_original_paths(self):
        for offset, sector in ((0, 512), (128, 4096)):
            with self.subTest(offset=offset, sector=sector):
                folder = self.root / str(sector)
                manifest = create_fixture(folder, offset=offset, sector_size=sector)
                image = folder / manifest['image']
                before = digest(image)
                backend = EmptyMetadataBackend()
                self.assertEqual(scan(image, folder / 'baseline', backend=backend, offset=offset,
                                      sector_size=sector)['candidates'], [])
                session = folder / 'scan'
                report = scan(image, session, backend=backend, offset=offset, sector_size=sector,
                              deep_png=True, deep_jpeg=True, deep_office=True)
                expected = {entry['format']: entry for entry in manifest['files']}
                self.assertEqual(len(report['candidates']), 4)
                self.assertEqual({entry['carving']['format'] for entry in report['candidates']}, set(expected))
                positions = {entry['image_offset'] for entry in manifest['placements'] if entry['expected'] == 'match'}
                self.assertEqual({entry['carving']['image_offset'] for entry in report['candidates']}, positions)
                for key in ('carving', 'jpeg', 'office'):
                    self.assertEqual(report[key]['scope'], 'fat32_unallocated_clusters')
                for entry in report['candidates']:
                    original = expected[entry['carving']['format']]
                    self.assertEqual((entry['carving']['sha256'], entry['size']), (original['sha256'], original['size']))
                    self.assertIsNone(entry['original_path'])
                    self.assertIsNone(entry['inode'])
                    shown = preview(session, entry['id'], backend)
                    if original['text_sample']:
                        self.assertIn(original['text_sample'], shown['text'])
                    else:
                        self.assertEqual(hashlib.sha256(shown['data']).hexdigest(), original['sha256'])
                recovered = recover(session, folder / 'recovered', backend=backend)
                self.assertEqual(recovered['source_verification'], 'unchanged')
                actual = {digest(folder / 'recovered' / row['saved_path']) for row in recovered['results']}
                self.assertEqual(actual, {entry['sha256'] for entry in manifest['files']})
                verified = verify(folder / 'recovered', folder / 'manifest.json')
                self.assertEqual((verified['exact_content_matches'], verified['correct_paths'],
                                  verified['correct_filenames'], verified['correct_directories']), (4, 0, 0, 0))
                self.assertEqual(read_json(session / 'session.json'), report)
                self.assertEqual(digest(image), before)

    def test_office_cancel_resume_reuses_completed_stages_and_preserves_image(self):
        folder = self.root / 'fixture'
        manifest = create_fixture(folder, offset=128)
        image, backend = folder / manifest['image'], EmptyMetadataBackend()
        before = digest(image)
        control, blocks = TaskControl(), []

        def cancel(event):
            if event['phase'] == 'office' and event['total'] > 0:
                blocks.append(event['completed'])
                if len(blocks) == 2:
                    control.cancelled.set()

        control.progress = cancel
        session = folder / 'scan'
        with task_scope(control), self.assertRaises(OperationCancelled):
            scan(image, session, backend=backend, offset=128, deep_png=True, deep_jpeg=True, deep_office=True)
        paused = read_json(session / 'scan-progress.json')
        self.assertEqual(paused['status'], 'paused')
        for stage in ('metadata', 'png', 'jpeg'):
            self.assertIn('result', paused['stages'][stage])
        self.assertIn('partial', paused['stages']['office'])
        report = resume_scan(session, backend=backend)
        self.assertEqual(backend.calls, 1)
        self.assertEqual(len(report['candidates']), 4)
        self.assertEqual(digest(image), before)


if __name__ == '__main__':
    unittest.main()
