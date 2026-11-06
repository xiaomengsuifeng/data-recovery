"""Bound ZIP metadata before ZipFile allocates its complete directory."""
import io
import struct
import unittest
from unittest.mock import patch
import zipfile

from recovery_core import preview
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope


def document(count=1, *, comment=b'', zip64=False, force_local_zip64=False):
    output = io.BytesIO()
    with patch.object(zipfile, 'ZIP_FILECOUNT_LIMIT', 0 if zip64 else zipfile.ZIP_FILECOUNT_LIMIT):
        with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_STORED) as archive:
            archive.comment = comment
            if count:
                with archive.open('word/document.xml', 'w', force_zip64=force_local_zip64) as target:
                    target.write(b'<p>readable text</p>')
            for i in range(1, count):
                archive.writestr(f'ignored/{i}.txt', b'')
    return output.getvalue()


class PreviewZipBudgetTests(unittest.TestCase):
    def test_entry_budget_is_enforced_before_zipfile_construction(self):
        for zip64 in (False, True):
            payload = document(4097, zip64=zip64)
            with self.subTest(zip64=zip64), patch.object(zipfile, 'ZipFile') as opened, \
                    self.assertRaisesRegex(RecoveryError, '4096|4,096'):
                preview.describe(payload, 'large.docx')
            opened.assert_not_called()

    def test_exact_entry_budget_and_supported_zip_variants_still_preview(self):
        self.assertEqual(preview.describe(document(4096), 'limit.docx')['text'], 'readable text')
        for zip64 in (False, True):
            for comment in (b'', b'archive comment'):
                for prefix in (b'', b'prefix outside the zip'):
                    for tail in (b'', b'trailing data'):
                        data = prefix + document(3, comment=comment, zip64=zip64) + tail
                        with self.subTest(zip64=zip64, comment=comment, prefix=prefix, tail=tail):
                            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                                self.assertEqual(archive.read('word/document.xml'), b'<p>readable text</p>')
                            self.assertEqual(preview.describe(data, 'test.docx')['text'], 'readable text')
        self.assertEqual(preview.describe(document(force_local_zip64=True), 'test.docx')['text'], 'readable text')

    def test_forged_small_end_count_cannot_bypass_real_entry_budget(self):
        for claimed in (0, 1, 4096):
            payload = bytearray(document(4097))
            struct.pack_into('<HH', payload, len(payload) - 22 + 8, claimed, claimed)
            with self.subTest(claimed=claimed), patch.object(zipfile, 'ZipFile') as opened, \
                    self.assertRaises(RecoveryError):
                preview.describe(bytes(payload), 'large.docx')
            opened.assert_not_called()

    def test_zip64_end_count_cannot_bypass_actual_entry_budget(self):
        payload = bytearray(document(4097, zip64=True))
        struct.pack_into('<QQ', payload, len(payload) - 98 + 24, 1, 1)
        with patch.object(zipfile, 'ZipFile') as opened, self.assertRaises(RecoveryError):
            preview.describe(bytes(payload), 'large.docx')
        opened.assert_not_called()

    def test_cancel_during_preflight_never_constructs_zip_infos(self):
        control = TaskControl()
        sliced = []
        class ObservedBytes(bytes):
            def __getitem__(self, key):
                result = super().__getitem__(key)
                if result == b'PK\x01\x02':
                    sliced.append(key.start)
                    control.cancelled.set()
                return result
        payload = ObservedBytes(document(3))
        with task_scope(control), patch.object(zipfile, 'ZipFile') as opened, \
                self.assertRaises(OperationCancelled):
            preview.describe(payload, 'test.docx')
        self.assertEqual(len(sliced), 1)
        opened.assert_not_called()

    def test_malformed_directory_returns_existing_readable_failure(self):
        good = document(2)
        central = good.index(b'PK\x01\x02')
        malformed = [b'', b'PK\x05\x06', good[:-10]]
        bad_size = bytearray(good)
        struct.pack_into('<I', bad_size, len(good) - 22 + 12, len(good) + 1)
        malformed.append(bytes(bad_size))
        bad_header = bytearray(good)
        bad_header[central] ^= 1
        malformed.append(bytes(bad_header))
        bad_length = bytearray(good)
        struct.pack_into('<HHH', bad_length, central + 28, 65535, 65535, 65535)
        malformed.append(bytes(bad_length))
        malformed.append(document(0))
        for data in malformed:
            with self.subTest(length=len(data), prefix=data[:4]):
                result = preview.describe(data, 'bad.docx')
                self.assertIn('未能解析', result['text'])
                self.assertTrue(result['note'])

    def test_crc_and_xml_failures_are_not_hidden_by_preflight(self):
        payload = bytearray(document())
        payload[payload.index(b'readable')] ^= 1
        self.assertIn('未能解析', preview.describe(bytes(payload), 'bad.docx')['text'])


if __name__ == '__main__':
    unittest.main()
