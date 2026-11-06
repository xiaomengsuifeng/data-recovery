"""Document excerpts keep their exact prefix without assembling unused text."""
import io
import random
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
import zipfile

from recovery_core import preview
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope


def document(entries):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_STORED) as archive:
        for name, raw in entries:
            archive.writestr(name, raw)
    return output.getvalue()


def xml_text(values):
    root = ET.Element('document')
    for value in values:
        ET.SubElement(root, 'text').text = value
    return ET.tostring(root, encoding='utf-8')


def full_excerpt(raw):
    return ' '.join(text for text in ET.fromstring(raw).itertext() if text.strip())[:preview.MAX_TEXT]


class DocumentPreviewTests(unittest.TestCase):
    def test_empty_whitespace_unicode_and_separator_boundaries_match_full_join(self):
        limit = preview.MAX_TEXT
        values = [[], ['', ' \t\n'], [' a ', '', '\t', '中文😀', '尾部'],
                  ['a' * limit, 'hidden'], ['a' * (limit - 1), 'b'],
                  ['a' * (limit - 2), '😀x'], ['字' * (limit + 1)],
                  ['\u2003', 'a\u2003b', '\u00a0', '<&>']]
        for texts in values:
            raw = xml_text(texts)
            for suffix, name in [('docx', 'word/document.xml'), ('xlsx', 'xl/sharedStrings.xml'),
                                 ('pptx', 'ppt/slides/slide1.xml'), ('odt', 'content.xml')]:
                with self.subTest(text_lengths=list(map(len, texts)), suffix=suffix):
                    result = preview.describe(document([(name, raw)]), 'test.' + suffix)
                    self.assertEqual(result['kind'], 'text')
                    self.assertEqual(result['text'], full_excerpt(raw))

    def test_random_nested_text_and_tails_match_full_join(self):
        rng = random.Random(20261106)
        for case in range(120):
            root = ET.Element('root')
            values = ['', ' \t', '中文', '😀', '<&>', ' text ', '\u2003', 'x' * 701]
            for _ in range(rng.randrange(10, 180)):
                child = ET.SubElement(root, 'node')
                child.text = rng.choice(values)
                ET.SubElement(child, 'inner').text = rng.choice(values)
                child.tail = rng.choice(values)
            raw = ET.tostring(root, encoding='utf-8')
            with self.subTest(case=case):
                result = preview.describe(document([('word/document.xml', raw)]), 'test.docx')
                self.assertEqual(result['text'], full_excerpt(raw))

    def test_multipart_blank_parts_and_limit_crossings_preserve_delimiters(self):
        for length in (0, preview.MAX_TEXT - 2, preview.MAX_TEXT - 1,
                       preview.MAX_TEXT, preview.MAX_TEXT + 1):
            parts = [xml_text(['x' * length]), xml_text([]), xml_text(['中文😀', 'end'])]
            for suffix, names in [('xlsx', ['xl/sharedStrings.xml', 'xl/worksheets/sheet1.xml',
                                            'xl/worksheets/sheet2.xml']),
                                  ('pptx', ['ppt/slides/slide1.xml', 'ppt/slides/slide2.xml',
                                            'ppt/slides/slide3.xml'])]:
                with self.subTest(length=length, suffix=suffix):
                    result = preview.describe(document(zip(names, parts)), 'test.' + suffix)
                    expected = '\n\n'.join(full_excerpt(raw) for raw in parts)[:preview.MAX_TEXT]
                    self.assertEqual(result['text'], expected)

    def test_text_iteration_stops_when_prefix_is_full(self):
        def texts():
            yield 'x' * preview.MAX_TEXT
            raise AssertionError('Traversed XML text outside the visible prefix')

        root = SimpleNamespace(itertext=texts)
        payload = document([('word/document.xml', b'<root/>')])
        with patch.object(preview.ElementTree, 'fromstring', return_value=root):
            self.assertEqual(preview.describe(payload, 'test.docx')['text'], 'x' * preview.MAX_TEXT)

    def test_later_parts_are_still_read_and_validated_after_prefix_is_full(self):
        first = ('xl/sharedStrings.xml', xml_text(['x' * preview.MAX_TEXT]))
        invalid = [b'<root>', b'<root>\0</root>', b'<!DOCTYPE root><root/>',
                   b'<root>' + b'x' * (2 * 1024 * 1024) + b'</root>']
        for raw in invalid:
            with self.subTest(prefix=raw[:20], size=len(raw)):
                payload = document([first, ('xl/worksheets/sheet1.xml', raw)])
                if raw == invalid[0]:
                    result = preview.describe(payload, 'test.xlsx')
                    self.assertIn('文档结构未能解析', result['text'])
                else:
                    with self.assertRaises(RecoveryError):
                        preview.describe(payload, 'test.xlsx')
        raw = b'<root>corruption</root>'
        payload = bytearray(document([first, ('xl/worksheets/sheet1.xml', raw)]))
        payload[payload.index(raw) + len(b'<root>')] ^= 1
        self.assertIn('文档结构未能解析', preview.describe(bytes(payload), 'test.xlsx')['text'])

    def test_member_selection_order_and_twelve_part_limit_are_unchanged(self):
        entries = [(f'ppt/slides/slide{index}.xml', xml_text([str(index)])) for index in range(14, 0, -1)]
        entries.append(('ppt/slides/slide99.xml', b'invalid ignored member'))
        expected = '\n\n'.join(full_excerpt(raw) for _, raw in sorted(entries)[:12])
        self.assertEqual(preview.describe(document(entries), 'test.pptx')['text'], expected)
        entries = [(f'xl/worksheets/sheet{index}.xml', xml_text([str(index)])) for index in range(14, 0, -1)]
        expected = '\n\n'.join(full_excerpt(raw) for _, raw in entries[:12])
        self.assertEqual(preview.describe(document(entries), 'test.xlsx')['text'], expected)

    def test_precancelled_preview_does_not_open_document(self):
        payload = document([('word/document.xml', b'<root>content</root>')])
        control = TaskControl()
        control.cancelled.set()
        with patch.object(zipfile, 'ZipFile', wraps=zipfile.ZipFile) as opened, \
                task_scope(control), self.assertRaises(OperationCancelled):
            preview.describe(payload, 'test.docx')
        opened.assert_not_called()

    def test_cancel_after_member_read_closes_archive_before_xml_parse(self):
        payload = document([('word/document.xml', b'<root>content</root>')])
        control, archives = TaskControl(), []
        original = zipfile.ZipFile.read

        def read(archive, *args, **kwargs):
            result = original(archive, *args, **kwargs)
            archives.append(archive)
            control.cancelled.set()
            return result

        with patch.object(zipfile.ZipFile, 'read', new=read), \
                patch.object(preview.ElementTree, 'fromstring', wraps=ET.fromstring) as parse, \
                task_scope(control), self.assertRaises(OperationCancelled):
            preview.describe(payload, 'test.docx')
        parse.assert_not_called()
        self.assertEqual(len(archives), 1)
        self.assertIsNone(archives[0].fp)

    def test_cancel_after_first_xml_parse_stops_before_next_member(self):
        payload = document([('xl/sharedStrings.xml', b'<root>content</root>'),
                            ('xl/worksheets/sheet1.xml', b'<root>later</root>')])
        control, parsed = TaskControl(), []
        original = ET.fromstring

        def parse(raw):
            result = original(raw)
            parsed.append(raw)
            control.cancelled.set()
            return result

        with patch.object(preview.ElementTree, 'fromstring', side_effect=parse), \
                task_scope(control), self.assertRaises(OperationCancelled):
            preview.describe(payload, 'test.xlsx')
        self.assertEqual(len(parsed), 1)


if __name__ == '__main__':
    unittest.main()
