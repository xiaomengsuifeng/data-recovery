"""Text sampling must not confuse an incomplete sample with invalid encoding."""
import unittest

from recovery_core.preview import describe, MAX_TEXT


class PreviewTextBoundaryTests(unittest.TestCase):
    def test_original_utf8_and_utf16_regressions(self):
        for value, encoding in [('你' * 50000, 'utf-8'),
                                ('a' * 127999 + '你', 'utf-8'),
                                ('a' * 63998 + '😀', 'utf-16')]:
            with self.subTest(encoding=encoding, size=len(value)):
                result = describe(value.encode(encoding), 'sample.txt')
                self.assertNotEqual(result.get('format'), 'hex')
                self.assertEqual(result['text'], value[:MAX_TEXT])

    def test_sampling_edges_preserve_all_supported_multibyte_characters(self):
        # Exercise both the historical edge and the BOM-aware sampling edge.
        for edge in (MAX_TEXT * 4, MAX_TEXT * 4 + 4):
            for encoding, text in [('utf-8', '你'), ('utf-8', '😀'), ('utf-8-sig', '😀'),
                                   ('gb18030', '你'), ('gb18030', '😀'), ('utf-16', '😀')]:
                bom = len(''.encode(encoding))
                ascii_size = len('a'.encode(encoding)) - bom
                width = len(text.encode(encoding)) - bom
                for split in range(1, width):
                    prefix = 'a' * ((edge - bom - split) // ascii_size)
                    value = prefix + text + 'tail'
                    with self.subTest(edge=edge, encoding=encoding, character=text, split=split):
                        result = describe(value.encode(encoding), 'sample.TXT')
                        self.assertNotEqual(result.get('format'), 'hex')
                        self.assertEqual(result['text'], value[:MAX_TEXT])

    def test_bom_does_not_reduce_full_character_preview(self):
        value = '😀' * (MAX_TEXT + 2)
        for encoding in ('utf-8-sig', 'utf-16'):
            with self.subTest(encoding=encoding):
                self.assertEqual(describe(value.encode(encoding), 'sample.txt')['text'], value[:MAX_TEXT])
        for value in ('😀' * (MAX_TEXT + 2), 'a' * 63999 + '😀tail'):
            with self.subTest(encoding='utf-16-be', length=len(value)):
                self.assertEqual(describe(b'\xfe\xff' + value.encode('utf-16-be'), 'sample.txt')['text'],
                                 value[:MAX_TEXT])

    def test_real_invalid_bytes_and_incomplete_eof_remain_rejected(self):
        for data in (b'abc\xff', b'abc\x81', b'abc\xe4', b'\xff\xfea', b'\xfe\xff\xd8\0',
                     b'\xff\xfea\0\0\xd8', b'a\0b', b'\xff' + b'a' * (MAX_TEXT * 4 + 20)):
            with self.subTest(data=data[:12], size=len(data)):
                self.assertEqual(describe(data, 'invalid.txt').get('format'), 'hex')

    def test_empty_short_text_and_ascii_limits(self):
        for value in ('', 'plain text', '中文😀', 'a' * (MAX_TEXT - 1), 'a' * MAX_TEXT,
                      'a' * (MAX_TEXT + 1)):
            for encoding in ('utf-8-sig', 'utf-16', 'gb18030'):
                with self.subTest(length=len(value), encoding=encoding):
                    self.assertEqual(describe(value.encode(encoding), 'sample.txt')['text'], value[:MAX_TEXT])


if __name__ == '__main__':
    unittest.main()
