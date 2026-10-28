"""Routing and fail-closed checks; real native recovery has a separate gate."""
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fat32_fixture import create_fixture
from recovery_core.common import RecoveryError
from recovery_core.tsk import FAT32_CAPABILITY, Tsk


class Fat32EngineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        extension = '.exe' if os.name == 'nt' else ''
        for name in ('fls', 'icat', 'fat32-scan'):
            (self.root / (name + extension)).touch()

    def construct(self, response):
        def run(command, output, **kwargs):
            if command[-1] == '--capabilities':
                if isinstance(response, BaseException):
                    raise response
                output.write(response)
            else:
                output.write(b'The Sleuth Kit ver 4.15.0\n')
        with patch('recovery_core.tsk.run_bounded', side_effect=run):
            return Tsk(self.root)

    def test_capability_is_part_of_session_backend_identity(self):
        enhanced = self.construct((FAT32_CAPABILITY + '\n').encode())
        self.assertEqual(enhanced.versions['fat32-recovery'], FAT32_CAPABILITY)
        legacy = self.construct(RecoveryError('TSK exited with 2: Expected image, positive sector size, and nonnegative sector offset.'))
        self.assertNotIn('fat32-recovery', legacy.versions)
        self.assertNotEqual(legacy.versions, enhanced.versions)

    def test_unknown_capability_and_process_failures_are_not_legacy_support(self):
        for response in (b'', b'fat32-recovery-v99', b'The Sleuth Kit ver 4.15.0',
                         RecoveryError('TSK timed out'), RecoveryError('Invalid binary')):
            with self.subTest(response=response), self.assertRaises(RecoveryError):
                self.construct(response)

    def test_active_second_requires_capability_even_when_listing_helper_exists(self):
        create_fixture(self.root / 'active', active_fat=1)
        image = self.root / 'active/fat32.img'
        backend = self.construct((FAT32_CAPABILITY + '\n').encode())
        backend.validate_source(image, 0, 512)
        del backend.versions['fat32-recovery']
        with self.assertRaisesRegex(RecoveryError, '新版 FAT32'):
            backend.validate_source(image, 0, 512)
        with patch('recovery_core.tsk.run_bounded') as run, self.assertRaises(RecoveryError):
            backend.extract(image, 0, 512, '21', io.BytesIO(), 900)
        run.assert_not_called()

    def test_large_cluster_requires_enhanced_engine_without_stat_on_device(self):
        create_fixture(self.root / 'large')
        image = self.root / 'large/fat32.img'
        with image.open('r+b') as stream:
            stream.seek(13)
            stream.write(bytes([128]))
            stream.seek(32)
            stream.write((1072 + 65536 * 128).to_bytes(4, 'little'))
        backend = self.construct((FAT32_CAPABILITY + '\n').encode())
        # Boot-only preflight; service separately validates the complete image length.
        with patch.object(Path, 'stat', side_effect=AssertionError('device stat')):
            backend.validate_source(image, 0, 512)
        del backend.versions['fat32-recovery']
        with self.assertRaisesRegex(RecoveryError, '大簇'):
            backend.validate_source(image, 0, 512)

    def test_enhanced_extract_routes_to_native_and_preserves_output_budget(self):
        create_fixture(self.root / 'source', offset=128)
        image = self.root / 'source/fat32.img'
        backend = self.construct((FAT32_CAPABILITY + '\n').encode())
        output = io.BytesIO()
        with patch('recovery_core.tsk.run_bounded') as run:
            backend.extract(image, 128, 512, '21', output, 900)
        run.assert_called_once_with([backend.executables['fat32-scan'], '--extract', str(image),
                                     '512', '128', '21'], output, limit=900, timeout=120)

    def test_native_failure_is_not_retried_with_legacy_guessing(self):
        create_fixture(self.root / 'source')
        backend = self.construct((FAT32_CAPABILITY + '\n').encode())
        with patch('recovery_core.tsk.run_bounded', side_effect=RecoveryError('FAT chain conflict')) as run:
            with self.assertRaisesRegex(RecoveryError, 'chain conflict'):
                backend.extract(self.root / 'source/fat32.img', 0, 512, '21', io.BytesIO(), 900)
        self.assertEqual(run.call_count, 1)

    def test_legacy_standard_layout_keeps_icat_and_invalid_record_is_refused(self):
        create_fixture(self.root / 'source')
        image = self.root / 'source/fat32.img'
        backend = self.construct(RecoveryError('TSK exited with 2: Expected image, positive sector size, and nonnegative sector offset.'))
        output = io.BytesIO()
        with patch('recovery_core.tsk.run_bounded') as run:
            backend.extract(image, 0, 512, '21', output, 900)
        self.assertEqual(run.call_args.args[0][-3:], ['-r', str(image), '21'])
        for record in ('', '-1', '2-128-1', '3\n4'):
            with self.subTest(record=record), patch('recovery_core.tsk.run_bounded') as run:
                with self.assertRaises(RecoveryError):
                    backend.extract(image, 0, 512, record, output, 900)
                run.assert_not_called()
