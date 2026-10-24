import hashlib
import io
import struct
import unittest
from unittest.mock import patch
import zipfile
import zlib

from recovery_core import ooxml
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope


TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"


def parts(kind="docx", *, main=None, strict=False):
    main = main or ("word/document.xml" if kind == "docx" else "xl/workbook.xml")
    mime = DOCX if kind == "docx" else XLSX
    vocabulary = "wordprocessingml" if kind == "docx" else "spreadsheetml"
    root = "document" if kind == "docx" else "workbook"
    ns = (f"http://purl.oclc.org/ooxml/{vocabulary}/main" if strict
          else f"http://schemas.openxmlformats.org/{vocabulary}/2006/main")
    relationship = "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument" if strict else OFFICE
    return [
        ("[Content_Types].xml", (f'<Types xmlns="{TYPES}"><Default Extension="rels" '
         f'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
         f'<Default Extension="xml" ContentType="application/xml"/>'
         f'<Default Extension="bin" ContentType="application/octet-stream"/>'
         f'<Override PartName="/{main}" ContentType="{mime}"/></Types>').encode()),
        ("_rels/.rels", (f'<Relationships xmlns="{RELS}"><Relationship Id="rId1" '
         f'Type="{relationship}" Target="{main}"/></Relationships>').encode()),
        (main, f'<m:{root} xmlns:m="{ns}"><m:body>independent test</m:body></m:{root}>'.encode()),
    ]


def archive(items=None, *, kind="docx", method=0, descriptor=None, comment=b"", extra=b"",
            central_order=None, payload_transform=None):
    """Independent ZIP writer: also permits deliberately invalid layouts."""
    local, central = bytearray(), []
    for name, body in items if items is not None else parts(kind):
        raw = name.encode("utf-8")
        flags = 0x800 | (8 if descriptor is not None else 0)
        crc = zlib.crc32(body)
        if method == 8:
            compressor = zlib.compressobj(wbits=-15)
            payload = compressor.compress(body) + compressor.flush()
        else:
            payload = body
        if payload_transform is not None:
            payload = payload_transform(payload)
        sizes = (crc, len(payload), len(body))
        offset = len(local)
        local.extend(struct.pack("<4s5H3I2H", b"PK\x03\x04", 20, flags, method, 0, 0,
                                 *(sizes if descriptor is None else (0, 0, 0)), len(raw), len(extra)))
        local.extend(raw + extra + payload)
        if descriptor is not None:
            local.extend((b"PK\x07\x08" if descriptor else b"") + struct.pack("<III", *sizes))
        central.append(struct.pack("<4s6H3I5H2I", b"PK\x01\x02", 20, 20, flags, method, 0, 0,
                                   *sizes, len(raw), len(extra), 0, 0, 0, 0, offset) + raw + extra)
    if central_order is not None:
        central = [central[index] for index in central_order]
    directory = b"".join(central)
    end = struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, len(central), len(central),
                      len(directory), len(local), len(comment))
    return bytes(local) + directory + end + comment


def changed(data, offset, value, fmt="<I"):
    data = bytearray(data)
    struct.pack_into(fmt, data, offset, value)
    return bytes(data)


class OfficeValidationTests(unittest.TestCase):
    def inspect(self, data, **kwargs):
        return ooxml.inspect_office(io.BytesIO(data), 0, len(data), **kwargs)

    def invalid(self, data):
        with self.assertRaises(ooxml.InvalidOffice):
            self.inspect(data)

    def test_both_formats_stored_deflate_strict_and_exact_end(self):
        for kind in ("docx", "xlsx"):
            for method in (0, 8):
                for strict in (False, True):
                    with self.subTest(kind=kind, method=method, strict=strict):
                        data = archive(parts(kind, strict=strict), method=method, comment=b"legal end comment PK\x05\x06")
                        result = ooxml.inspect_office(io.BytesIO(b"prefix" + data + b"following free bytes"), 6,
                                                     6 + len(data) + len(b"following free bytes"))
                        self.assertEqual(result, {"size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                                                  "format": kind, "entry_count": 3})

    def test_independent_stdlib_archive_with_binary_and_directory(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as output:
            for name, body in parts("xlsx"):
                output.writestr(name, body)
            output.writestr("xl/image.bin", bytes(range(256)) * 400)
            output.writestr(zipfile.ZipInfo("empty/"), b"")
            output.comment = b"retained comment"
        self.assertEqual(self.inspect(stream.getvalue())["format"], "xlsx")

    def test_signed_and_unsigned_data_descriptors_for_both_methods(self):
        for kind in ("docx", "xlsx"):
            for method in (0, 8):
                for descriptor in (False, True):
                    with self.subTest(kind=kind, method=method, descriptor=descriptor):
                        self.assertEqual(self.inspect(archive(kind=kind, method=method, descriptor=descriptor))["format"], kind)

    def test_main_part_comes_from_relationship_not_conventional_filename(self):
        data = archive(parts(main="alternate/body.xml"), central_order=[2, 0, 1])
        self.assertEqual(self.inspect(data)["format"], "docx")
        contents = parts(main="alternate/body.xml")
        contents[1] = (contents[1][0], contents[1][1].replace(b'Target="alternate/body.xml"', b'Target="/alternate/body.xml"'))
        self.assertEqual(self.inspect(archive(contents))["format"], "docx")

    def test_empty_signature_truncated_and_invalid_source_ranges(self):
        good = archive()
        for data in (b"", b"PK", b"other", good[:-1], good[:100], good[:good.index(b"PK\x01\x02")]):
            with self.subTest(size=len(data)):
                self.invalid(data)
        for start, end in ((-1, 10), (1, 1), (True, 100), (0, -1)):
            with self.subTest(start=start, end=end), self.assertRaises(ooxml.InvalidOffice):
                ooxml.inspect_office(io.BytesIO(good), start, end)

    def test_content_crc_and_local_central_mismatch(self):
        good = archive()
        cd = good.index(b"PK\x01\x02")
        for bad in (changed(good, 14, 1), changed(good, cd + 16, 1), changed(good, cd + 20, 1),
                    changed(good, cd + 24, 1), changed(good, cd + 42, 1),
                    changed(good, 6, 0, "<H"), changed(good, 30, ord("x"), "<B")):
            self.invalid(bad)
        data_start = 30 + len("[Content_Types].xml")
        self.invalid(good[:data_start] + b"!" + good[data_start + 1:])

    def test_bad_descriptors_and_compressed_streams(self):
        for method in (0, 8):
            good = archive(method=method, descriptor=True)
            descriptor = good.index(b"PK\x07\x08")
            self.invalid(changed(good, descriptor + 4, 123))
            self.invalid(changed(good, descriptor + 8, 123))
        good = archive(method=8)
        data_start = 30 + len("[Content_Types].xml")
        self.invalid(good[:data_start] + b"\xff" * 5 + good[data_start + 5:])

    def test_fake_crc_both_headers_still_requires_actual_crc(self):
        good = archive()
        cd = good.index(b"PK\x01\x02")
        self.invalid(changed(changed(good, 14, 7), cd + 16, 7))

    def test_fake_expanded_sizes_and_deflate_trailing_bytes_fail(self):
        for method in (0, 8):
            good = archive(method=method)
            cd = good.index(b"PK\x01\x02")
            for delta in (-1, 1):
                claimed = len(parts()[0][1]) + delta
                self.invalid(changed(changed(good, 22, claimed), cd + 24, claimed))
        self.invalid(archive(method=8, payload_transform=lambda payload: payload + b"trailing"))
        self.invalid(archive(method=8, payload_transform=lambda payload: payload[:-1]))

    def test_false_eocd_in_streaming_member_is_not_an_archive_end(self):
        fake_end = struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, 3, 3, 138, 0, 0)
        contents = parts() + [("embedded.bin", fake_end + bytes(100))]
        data = archive(contents, descriptor=True)
        self.assertEqual(self.inspect(data)["size"], len(data))

    def test_eocd_counts_disks_offsets_lengths_and_comment(self):
        good = archive()
        end = good.index(b"PK\x05\x06")
        for offset, value, fmt in ((4, 1, "<H"), (6, 1, "<H"), (8, 2, "<H"),
                                   (10, 0xffff, "<H"), (12, 1, "<I"), (16, 1, "<I"), (20, 4, "<H")):
            with self.subTest(offset=offset):
                self.invalid(changed(good, end + offset, value, fmt))

    def test_encryption_unsupported_flags_methods_zip64_and_extras(self):
        good = archive()
        cd = good.index(b"PK\x01\x02")
        for local_offset, central_offset, value in ((6, 8, 1), (6, 8, 0x40), (6, 8, 0x2000),
                                                    (8, 10, 9), (4, 6, 45)):
            with self.subTest(value=value):
                bad = changed(changed(good, local_offset, value, "<H"), cd + central_offset, value, "<H")
                self.invalid(bad)
        self.invalid(archive(extra=struct.pack("<HHQ", 1, 8, 100)))
        self.invalid(archive(extra=struct.pack("<HH", 0x7075, 0)))
        self.invalid(archive(extra=b"\xff"))
        self.invalid(archive(extra=struct.pack("<HH", 0x1234, 8)))
        self.assertEqual(self.inspect(archive(extra=struct.pack("<HH", 0x1234, 0)))["format"], "docx")

    def test_overlapping_padded_and_duplicate_local_records(self):
        good = archive()
        first_cd = good.index(b"PK\x01\x02")
        next_cd = good.index(b"PK\x01\x02", first_cd + 4)
        self.invalid(changed(good, next_cd + 42, 0))
        # Inserting one byte and adjusting the central offset cannot legitimize a gap.
        end = good.index(b"PK\x05\x06")
        bad = good[:first_cd] + b"X" + good[first_cd:]
        self.invalid(changed(bad, end + 1 + 16, first_cd + 1))
        self.invalid(archive(parts() + [("extra.xml", b"<extra/>")] + [("extra.xml", b"<other/>")]))

    def test_paths_aliases_symlinks_and_macro_parts_fail(self):
        for name in ("../evil.bin", "/evil.bin", "a//b.bin", "a/./b.bin", "a/../b.bin", "a\\b.bin",
                     "a:%20.bin", "a%2fb.bin", "a\x00.bin", "a./b.bin", "word/vbaProject.bin"):
            with self.subTest(name=name):
                self.invalid(archive(parts() + [(name, b"x")]))
        self.invalid(archive(parts() + [("WORD/DOCUMENT.XML", b"<other/>")]))
        good = archive()
        cd = good.index(b"PK\x01\x02")
        bad = changed(changed(good, cd + 4, 0x314, "<H"), cd + 38, 0o120777 << 16)
        self.invalid(bad)

    def test_missing_generic_zip_spoofed_roots_and_main_mime(self):
        for removed in range(3):
            contents = parts()
            contents.pop(removed)
            self.invalid(archive(contents))
        self.invalid(archive([("word/document.xml", b"<document/>")]))
        for old, new in ((DOCX.encode(), b"application/xml"), (DOCX.encode(), b"application/vnd.ms-word.document.macroEnabled.main+xml"),
                         (TYPES.encode(), b"urn:fake")):
            contents = parts()
            contents[0] = (contents[0][0], contents[0][1].replace(old, new))
            self.invalid(archive(contents))
        contents = parts()
        contents[2] = (contents[2][0], b'<document xmlns="urn:fake"/>')
        self.invalid(archive(contents))

    def test_relationship_external_ambiguous_missing_or_traversal(self):
        original = parts()
        body = original[1][1]
        variants = [body.replace(b'Target="', b'TargetMode="External" Target="'),
                    body.replace(b"word/document.xml", b"../word/document.xml"),
                    body.replace(b"word/document.xml", b"missing.xml"),
                    body.replace(OFFICE.encode(), b"urn:other"),
                    body.replace(b"</Relationships>", body[body.index(b"<Relationship Id="):body.index(b"</Relationships>")] + b"</Relationships>"),
                    body.replace(b"</Relationships>", body[body.index(b"<Relationship Id="):body.index(b"</Relationships>")].replace(b"rId1", b"rId2") + b"</Relationships>")]
        for body in variants:
            contents = original.copy()
            contents[1] = ("_rels/.rels", body)
            self.invalid(archive(contents))

    def test_macro_relationship_cannot_hide_behind_ordinary_main_content_type(self):
        macro = (f'<Relationships xmlns="{RELS}"><Relationship Id="macro" '
                 'Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" '
                 'Target="innocent.bin"/></Relationships>').encode()
        self.invalid(archive(parts() + [("word/_rels/document.xml.rels", macro),
                                       ("word/innocent.bin", b"macro data")]))

    def test_dtd_entities_malformed_xml_and_utf16_are_handled(self):
        for encoding in ("utf-8", "utf-16"):
            contents = parts()
            contents[2] = (contents[2][0], contents[2][1].decode().encode(encoding))
            self.assertEqual(self.inspect(archive(contents))["format"], "docx")
            for prefix in ('<!DOCTYPE document [<!ENTITY attack "expanded">]>',
                           '<!DOCTYPE document SYSTEM "file:///must-not-read">'):
                contents[2] = (contents[2][0], (prefix + parts()[2][1].decode()).encode(encoding))
                self.invalid(archive(contents))
        contents = parts() + [("other.xml", b'<a>&unknown;</a>')]
        self.invalid(archive(contents))
        contents[-1] = ("other.xml", b'<a>')
        self.invalid(archive(contents))

    def test_hard_size_count_xml_structure_and_expansion_limits(self):
        good = archive()
        with patch.object(ooxml, "MAX_OFFICE_BYTES", len(good)):
            self.assertEqual(self.inspect(good)["size"], len(good))
        with patch.object(ooxml, "MAX_OFFICE_BYTES", len(good) - 1):
            self.invalid(good)
        with patch.object(ooxml, "MAX_ENTRIES", 2):
            self.invalid(good)
        with patch.object(ooxml, "MAX_EXPANDED_BYTES", sum(len(body) for _, body in parts()) - 1):
            self.invalid(good)
        with patch.object(ooxml, "MAX_XML_BYTES", 20):
            self.invalid(good)
        for constant, limit, body in (("MAX_XML_NODES", 10, b"<a>" + b"<b/>" * 11 + b"</a>"),
                                      ("MAX_XML_DEPTH", 4, b"<a><b><c><d><e/></d></c></b></a>")):
            with patch.object(ooxml, constant, limit):
                self.assertEqual(self.inspect(good)["format"], "docx")
                self.invalid(archive(parts() + [("other.xml", body)]))
        self.invalid(archive(parts() + [("bomb.bin", bytes(2 * 1024 * 1024))], method=8))

    def test_budget_accounts_for_source_and_actual_expansion(self):
        for method in (0, 8):
            good = archive(method=method)
            work = len(good) + sum(len(body) for _, body in parts())
            budget = [work]
            self.assertEqual(self.inspect(good, budget=budget)["format"], "docx")
            self.assertEqual(budget, [0])
            for amount in (0, 3, len(good) - 1, len(good), work - 1):
                with self.subTest(method=method, amount=amount), self.assertRaisesRegex(RecoveryError, "budget"):
                    self.inspect(good, budget=[amount])

    def test_cancellation_before_read_and_during_expansion_propagates(self):
        control = TaskControl()
        control.cancelled.set()
        with task_scope(control), self.assertRaises(OperationCancelled):
            self.inspect(archive())
        control = TaskControl()
        stored = archive(parts() + [("payload.bin", bytes(range(256)) * 512)])

        class CancellingStream(io.BytesIO):
            def read(self, count):
                data = super().read(count)
                if count == ooxml.READ_BLOCK:
                    control.cancelled.set()
                return data

        with task_scope(control), self.assertRaises(OperationCancelled):
            ooxml.inspect_office(CancellingStream(stored), 0, len(stored))
        control = TaskControl()
        good = archive(parts() + [("payload.bin", bytes(range(256)) * 512)], method=8)
        original = ooxml._charge
        charged = 0

        def cancel_after_read(budget, amount):
            nonlocal charged
            original(budget, amount)
            charged += amount
            if charged > len(good) + 1000:
                control.cancelled.set()

        with task_scope(control), patch.object(ooxml, "_charge", side_effect=cancel_after_read), self.assertRaises(OperationCancelled):
            self.inspect(good)
        self.assertLess(charged, len(good) + 128 * 1024)

    def test_short_source_read_is_operational_failure(self):
        good = archive(descriptor=True)
        with self.assertRaisesRegex(RecoveryError, "unreadable"):
            ooxml.inspect_office(io.BytesIO(good), 0, len(good) + 1)

    def test_generic_zip_invalid_headers_and_internal_entries_reject_without_large_reads(self):
        generic = archive([("readme.xml", b"<readme/>")])
        office = archive()

        class CountingStream(io.BytesIO):
            consumed = 0

            def read(self, count):
                data = super().read(count)
                self.consumed += len(data)
                return data

        for candidate in (generic, office[office.index(b"PK\x03\x04", 4):], b"PK\x03\x04" + bytes(100)):
            source = CountingStream(candidate + bytes(1024 * 1024))
            with self.subTest(prefix=candidate[:30]), self.assertRaises(ooxml.InvalidOffice):
                ooxml.inspect_office(source, 0, len(source.getbuffer()))
            self.assertLessEqual(source.consumed, len(candidate))
        # Generic streaming ZIPs also stop at their complete, non-Office EOCD.
        candidate = archive([("readme.xml", b"<readme/>")], descriptor=True)
        source = CountingStream(candidate + bytes(1024 * 1024))
        with self.assertRaises(ooxml.InvalidOffice):
            ooxml.inspect_office(source, 0, len(source.getbuffer()))
        self.assertLess(source.consumed, len(candidate) + ooxml.READ_BLOCK)


if __name__ == "__main__":
    unittest.main()
