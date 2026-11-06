"""Locked runtime downloads retry safely without touching unrelated cache files."""
from concurrent.futures import ThreadPoolExecutor
import errno
import hashlib
import io
import os
from pathlib import Path
import tempfile
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import fetch_windows_runtime as downloader


class RuntimeDownloadTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.cache = Path(temporary.name)
        self.data = b'locked runtime archive\0' * 5
        self.item = dict(filename='runtime.zip', url='https://example.invalid/runtime.zip',
                         size=len(self.data), sha256=hashlib.sha256(self.data).hexdigest())
        self.destination = self.cache / self.item['filename']

    def fetch(self, data=None):
        source = io.BytesIO(self.data if data is None else data)
        with patch.object(downloader.urllib.request, 'urlopen', return_value=source):
            result = downloader.fetch(self.item, self.cache)
        self.assertTrue(source.closed)
        return result

    def test_success_and_verified_cache_do_not_redownload(self):
        self.assertEqual(self.fetch(), 'runtime.zip verified')
        self.assertEqual(self.destination.read_bytes(), self.data)
        with patch.object(downloader.urllib.request, 'urlopen') as opened:
            self.assertEqual(downloader.fetch(self.item, self.cache), 'runtime.zip already verified')
        opened.assert_not_called()
        self.assertEqual(list(self.cache.iterdir()), [self.destination])

    def test_existing_invalid_archive_is_never_replaced(self):
        for data in (b'bad', b'x' * len(self.data)):
            with self.subTest(length=len(data)):
                self.destination.write_bytes(data)
                with patch.object(downloader.urllib.request, 'urlopen') as opened, \
                        self.assertRaisesRegex(ValueError, 'Existing archive'):
                    downloader.fetch(self.item, self.cache)
                opened.assert_not_called()
                self.assertEqual(self.destination.read_bytes(), data)

    def test_read_timeout_cleans_own_partial_and_allows_retry(self):
        unrelated = self.cache / 'runtime.zip.incomplete'
        unrelated.write_bytes(b'preserve another attempt')
        class Interrupted(io.BytesIO):
            def read(self, size=-1):
                if self.tell():
                    raise TimeoutError('injected timeout')
                return super().read(7)
        source = Interrupted(self.data)
        with patch.object(downloader.urllib.request, 'urlopen', return_value=source), \
                self.assertRaisesRegex(TimeoutError, 'injected'):
            downloader.fetch(self.item, self.cache)
        self.assertTrue(source.closed)
        self.assertEqual(list(self.cache.iterdir()), [unrelated])
        self.assertEqual(unrelated.read_bytes(), b'preserve another attempt')
        self.assertEqual(self.fetch(), 'runtime.zip verified')
        self.assertEqual(unrelated.read_bytes(), b'preserve another attempt')

    def test_open_failure_leaves_no_attempt_file(self):
        with patch.object(downloader.urllib.request, 'urlopen', side_effect=TimeoutError('connect')), \
                self.assertRaises(TimeoutError):
            downloader.fetch(self.item, self.cache)
        self.assertEqual(list(self.cache.iterdir()), [])
        self.assertEqual(self.fetch(), 'runtime.zip verified')

    def test_length_and_digest_errors_clean_up_then_retry(self):
        for data in (b'', self.data[:-1], self.data + b'x', b'x' * len(self.data)):
            with self.subTest(length=len(data)):
                with self.assertRaises(ValueError):
                    self.fetch(data)
                self.assertEqual(list(self.cache.iterdir()), [])
                self.assertEqual(self.fetch(), 'runtime.zip verified')
                self.destination.unlink()

    def test_unrelated_and_legacy_incomplete_files_are_preserved(self):
        unrelated = {self.cache / 'runtime.zip.incomplete': b'old incomplete',
                     self.cache / 'runtime.zip.other.incomplete': b'other attempt'}
        for path, data in unrelated.items():
            path.write_bytes(data)
        self.assertEqual(self.fetch(), 'runtime.zip verified')
        for path, data in unrelated.items():
            self.assertEqual(path.read_bytes(), data)
        self.assertEqual(set(self.cache.iterdir()), {*unrelated, self.destination})

    def test_concurrent_valid_downloads_publish_one_verified_archive(self):
        rendezvous = Barrier(2)
        class Concurrent(io.BytesIO):
            def read(self, size=-1):
                if self.tell() == 0:
                    rendezvous.wait(timeout=5)
                return super().read(size)
        with patch.object(downloader.urllib.request, 'urlopen', side_effect=lambda *a, **k: Concurrent(self.data)), \
                ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(downloader.fetch, self.item, self.cache) for _ in range(2)]
            results = [f.result(timeout=10) for f in futures]
        self.assertCountEqual(results, ['runtime.zip verified', 'runtime.zip already verified'])
        self.assertEqual(self.destination.read_bytes(), self.data)
        self.assertEqual(list(self.cache.iterdir()), [self.destination])

    def test_file_published_by_another_writer_is_not_overwritten(self):
        for other in (b'unexpected data', self.data):
            with self.subTest(valid=other == self.data):
                destination = self.destination
                class Competing(io.BytesIO):
                    def read(self, size=-1):
                        data = super().read(size)
                        if not data:
                            destination.write_bytes(other)
                        return data
                with patch.object(downloader.urllib.request, 'urlopen', return_value=Competing(self.data)):
                    if other == self.data:
                        self.assertEqual(downloader.fetch(self.item, self.cache), 'runtime.zip already verified')
                    else:
                        with self.assertRaisesRegex(ValueError, 'Existing archive'):
                            downloader.fetch(self.item, self.cache)
                self.assertEqual(destination.read_bytes(), other)
                self.assertEqual(list(self.cache.iterdir()), [destination])
                destination.unlink()

    def test_transient_windows_shared_cache_open_is_retried(self):
        self.destination.write_bytes(self.data)
        for winerror in (None, 32, 33):
            error = PermissionError(errno.EACCES, 'sharing conflict')
            if winerror is not None:
                error.winerror = winerror
            original = Path.open
            attempts = []
            def opened(path, *args, **kwargs):
                if path == self.destination:
                    attempts.append(path)
                    if len(attempts) == 1:
                        raise error
                return original(path, *args, **kwargs)
            with self.subTest(winerror=winerror), patch.object(Path, 'open', opened), \
                    patch.object(downloader, 'os', SimpleNamespace(name='nt')), \
                    patch('time.sleep') as sleep, patch.object(downloader.urllib.request, 'urlopen') as network:
                self.assertEqual(downloader.fetch(self.item, self.cache), 'runtime.zip already verified')
            self.assertEqual(len(attempts), 2)
            sleep.assert_called_once_with(.01)
            network.assert_not_called()
        self.assertEqual(self.destination.read_bytes(), self.data)

    def test_persistent_windows_cache_open_error_is_bounded_and_preserves_cache(self):
        self.destination.write_bytes(self.data)
        error = PermissionError(errno.EACCES, 'persistent denial')
        with patch.object(Path, 'open', side_effect=error) as opened, \
                patch.object(downloader, 'os', SimpleNamespace(name='nt')), patch('time.sleep') as sleep, \
                patch.object(downloader.urllib.request, 'urlopen') as network, \
                self.assertRaises(PermissionError) as failure:
            downloader.fetch(self.item, self.cache)
        self.assertIs(failure.exception, error)
        self.assertEqual(opened.call_count, 5)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [.01, .02, .04, .08])
        network.assert_not_called()
        self.assertEqual(self.destination.read_bytes(), self.data)
        self.assertEqual(list(self.cache.iterdir()), [self.destination])

    def test_explicit_access_denial_other_io_and_posix_permission_fail_immediately(self):
        self.destination.write_bytes(self.data)
        access = PermissionError(errno.EACCES, 'access denied')
        access.winerror = 5
        for platform, error in (('nt', access), ('nt', OSError(errno.EIO, 'disk error')),
                                ('posix', PermissionError(errno.EACCES, 'permission denied'))):
            with self.subTest(platform=platform, error=error), \
                    patch.object(Path, 'open', side_effect=error) as opened, \
                    patch.object(downloader, 'os', SimpleNamespace(name=platform)), patch('time.sleep') as sleep, \
                    self.assertRaises(OSError) as failure:
                downloader.fetch(self.item, self.cache)
            self.assertIs(failure.exception, error)
            opened.assert_called_once()
            sleep.assert_not_called()
        self.assertEqual(self.destination.read_bytes(), self.data)

    def test_publish_collision_retries_open_without_skipping_hash_or_cleanup(self):
        for contents in (self.data, b'x' * len(self.data)):
            destination = self.destination
            class Competing(io.BytesIO):
                def read(self, size=-1):
                    result = super().read(size)
                    if not result:
                        destination.write_bytes(contents)
                    return result
            original = Path.open
            attempts = []
            def opened(path, mode='r', *args, **kwargs):
                if path == destination and mode == 'rb':
                    attempts.append(path)
                    if len(attempts) == 1:
                        raise PermissionError(errno.EACCES, 'sharing conflict')
                return original(path, mode, *args, **kwargs)
            def collision(*args):
                raise FileExistsError(errno.EEXIST, 'already published')
            windows = SimpleNamespace(name='nt', fdopen=os.fdopen, rename=collision)
            with self.subTest(valid=contents == self.data), patch.object(Path, 'open', opened), \
                    patch.object(downloader, 'os', windows), patch('time.sleep') as sleep, \
                    patch.object(downloader.urllib.request, 'urlopen', return_value=Competing(self.data)):
                if contents == self.data:
                    self.assertEqual(downloader.fetch(self.item, self.cache), 'runtime.zip already verified')
                else:
                    with self.assertRaisesRegex(ValueError, 'Existing archive'):
                        downloader.fetch(self.item, self.cache)
            self.assertEqual(len(attempts), 2)
            sleep.assert_called_once_with(.01)
            self.assertEqual(destination.read_bytes(), contents)
            self.assertEqual(list(self.cache.iterdir()), [destination])
            destination.unlink()


if __name__ == '__main__':
    unittest.main()
