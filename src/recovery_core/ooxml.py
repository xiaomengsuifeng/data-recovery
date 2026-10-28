"""Bounded validation of contiguous, ordinary DOCX/XLSX packages.

ZIP framing follows PKWARE APPNOTE 6.3.10; package identification follows
ECMA-376 OPC relationships and content types. Nothing is extracted to disk.
This checks package integrity and the main XML root, not the full Office schema
or the authenticity of recovered content. ZIP64, encryption, macros, split ZIP,
padding between records, alternate Unicode-path extras, URI-escaped part names and special filesystem entries
are deliberately unsupported. XML parts are limited to 8 MiB, 100,000 nodes
and depth 128; entries above 1 MiB cannot expand more than 200-fold.
"""
from __future__ import annotations

import hashlib
import stat
import struct
import xml.etree.ElementTree as ET
import zlib
from collections import OrderedDict
from dataclasses import dataclass

from .common import RecoveryError
from .control import checkpoint

MAX_OFFICE_BYTES = 64 * 1024 * 1024
MAX_EXPANDED_BYTES = 256 * 1024 * 1024
MAX_ENTRIES = 4096
MAX_XML_BYTES = 8 * 1024 * 1024
MAX_XML_NODES = 100000
MAX_XML_DEPTH = 128
MAX_EXPANSION_RATIO = 200
READ_BLOCK = 64 * 1024
MAX_END_RECORDS = 128
MAX_FRAMING_CACHE_BYTES = 1024 * 1024
MAX_FRAMING_CACHE_ENTRIES = 32768
_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_REL_TYPE = "application/vnd.openxmlformats-package.relationships+xml"
_OFFICE_RELS = {
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument",
}
_MAIN = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml":
        ("docx", {"{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document",
                  "{http://purl.oclc.org/ooxml/wordprocessingml/main}document"}),
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml":
        ("xlsx", {"{http://schemas.openxmlformats.org/spreadsheetml/2006/main}workbook",
                  "{http://purl.oclc.org/ooxml/spreadsheetml/main}workbook"}),
}


class InvalidOffice(ValueError):
    pass


def _charge(budget, amount):
    checkpoint()
    if budget is not None:
        if budget[0] < amount:
            raise RecoveryError("Office validation byte budget exceeded; scan incomplete.")
        budget[0] -= amount


def _part_name(name, *, absolute=False, directory=False):
    if absolute:
        if not name.startswith("/"):
            raise InvalidOffice("An OPC part name must be absolute.")
        name = name[1:]
    if directory and name.endswith("/"):
        name = name[:-1]
    if (not name or any(c in name for c in "\\:%?#")
            or any(ord(c) < 32 or ord(c) == 127 for c in name)
            or any(not p or p in (".", "..") or p.endswith((".", " ")) for p in name.split("/"))):
        raise InvalidOffice("Unsafe or unsupported OPC part name.")
    return name


def _extra(data):
    position = 0
    seen = set()
    while position < len(data):
        if position + 4 > len(data):
            raise InvalidOffice("Truncated ZIP extra field.")
        kind, length = struct.unpack_from("<HH", data, position)
        position += 4
        if position + length > len(data) or kind in seen or kind in (1, 0x17, 0x7075, 0x9901):
            raise InvalidOffice("Unsupported or malformed ZIP extra field.")
        seen.add(kind)
        position += length


@dataclass(frozen=True)
class _Entry:
    name: str
    method: int
    crc: int
    compressed: int
    expanded: int
    offset: int
    data_start: int
    end: int


def _entries(data, eocd):
    _, disk, cd_disk, disk_count, count, cd_size, cd_start, comment = struct.unpack_from("<4s4H2IH", data, eocd)
    if (disk or cd_disk or disk_count != count or not 0 < count <= MAX_ENTRIES
            or cd_start + cd_size != eocd or cd_start < 30 or cd_size < count * 46):
        raise InvalidOffice("Invalid, split or ZIP64 central directory.")
    position = cd_start
    entries = []
    names = set()
    total = 0
    for _ in range(count):
        checkpoint()
        if position + 46 > eocd or data[position:position + 4] != b"PK\x01\x02":
            raise InvalidOffice("Truncated ZIP central directory.")
        (_, made, needed, flags, method, time, date, crc, compressed, expanded,
         name_len, extra_len, comment_len, entry_disk, internal, external, local) = struct.unpack_from("<4s6H3I5H2I", data, position)
        stop = position + 46 + name_len + extra_len + comment_len
        if (stop > eocd or not name_len or needed > 20 or needed < 10
                or method not in (0, 8) or flags & ~0x080e or (method == 0 and flags & 6)
                or entry_disk or max(compressed, expanded, local) == 0xffffffff
                or local + 30 > cd_start):
            raise InvalidOffice("Unsupported ZIP entry metadata.")
        raw_name = bytes(data[position + 46:position + 46 + name_len])
        try:
            name = raw_name.decode("utf-8" if flags & 0x800 else "cp437")
        except UnicodeError as exc:
            raise InvalidOffice("Invalid ZIP entry name encoding.") from exc
        _part_name(name, directory=True)
        folded = name.rstrip("/").casefold()
        if folded in names or name.rsplit("/", 1)[-1].casefold() == "vbaproject.bin":
            raise InvalidOffice("Duplicate, ambiguous or macro ZIP entry.")
        names.add(folded)
        mode = external >> 16
        if made >> 8 == 3 and stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise InvalidOffice("Special filesystem entries are unsupported.")
        if (bool(external & 0x10) or stat.S_ISDIR(mode)) and not name.endswith("/"):
            raise InvalidOffice("ZIP directory metadata disagrees with its name.")
        if name.endswith("/") and (expanded or compressed or crc):
            raise InvalidOffice("ZIP directory contains data.")
        total += expanded
        if (total > MAX_EXPANDED_BYTES or (expanded > 1024 * 1024
                and expanded > compressed * MAX_EXPANSION_RATIO)):
            raise InvalidOffice("ZIP expanded size or compression ratio exceeds the limit.")
        _extra(data[position + 46 + name_len:position + 46 + name_len + extra_len])
        if data[local:local + 4] != b"PK\x03\x04":
            raise InvalidOffice("Missing ZIP local header.")
        (_, lneeded, lflags, lmethod, ltime, ldate, lcrc, lcompressed, lexpanded,
         lname, lextra) = struct.unpack_from("<4s5H3I2H", data, local)
        data_start = local + 30 + lname + lextra
        data_end = data_start + compressed
        if (data_end > cd_start or (lneeded, lflags, lmethod, ltime, ldate) != (needed, flags, method, time, date)
                or data[local + 30:local + 30 + lname] != raw_name):
            raise InvalidOffice("ZIP local and central metadata disagree.")
        _extra(data[local + 30 + lname:data_start])
        if flags & 8:
            if (lcrc, lcompressed, lexpanded) not in ((0, 0, 0), (crc, compressed, expanded)):
                raise InvalidOffice("Invalid local data-descriptor fields.")
            descriptor = struct.pack("<III", crc, compressed, expanded)
            if data[data_end:data_end + 16] == b"PK\x07\x08" + descriptor:
                entry_end = data_end + 16
            elif data[data_end:data_end + 12] == descriptor:
                entry_end = data_end + 12
            else:
                raise InvalidOffice("ZIP data descriptor disagrees with its central record.")
        else:
            if (lcrc, lcompressed, lexpanded) != (crc, compressed, expanded):
                raise InvalidOffice("ZIP sizes or CRC disagree between headers.")
            entry_end = data_end
        entries.append(_Entry(name, method, crc, compressed, expanded, local, data_start, entry_end))
        position = stop
    if position != eocd:
        raise InvalidOffice("Extra or missing ZIP central records.")
    expected = 0
    for entry in sorted(entries, key=lambda value: value.offset):
        if entry.offset != expected:
            raise InvalidOffice("Overlapping, missing or padded ZIP local records.")
        expected = entry.end
    if expected != cd_start:
        raise InvalidOffice("ZIP local records do not end at the central directory.")
    return entries


def _expanded(data, entry, budget, *, xml=False):
    if xml and entry.expanded > MAX_XML_BYTES:
        raise InvalidOffice("Office XML exceeds its byte limit.")
    output = bytearray() if xml else None
    crc = size = 0
    decoder = zlib.decompressobj(-15) if entry.method == 8 else None

    def accept(block):
        nonlocal crc, size
        _charge(budget, len(block))
        size += len(block)
        if size > entry.expanded:
            raise InvalidOffice("ZIP expands beyond its declared size.")
        crc = zlib.crc32(block, crc)
        if output is not None:
            output.extend(block)

    for position in range(entry.data_start, entry.data_start + entry.compressed, READ_BLOCK):
        checkpoint()
        block = memoryview(data)[position:min(position + READ_BLOCK, entry.data_start + entry.compressed)]
        if decoder is None:
            accept(block)
            continue
        pending = block
        while pending:
            checkpoint()
            limit = min(READ_BLOCK, entry.expanded - size + 1)
            if budget is not None:
                if budget[0] <= 0:
                    _charge(budget, 1)
                limit = min(limit, budget[0] + 1)
            try:
                expanded = decoder.decompress(pending, limit)
            except zlib.error as exc:
                raise InvalidOffice("Invalid ZIP deflate stream.") from exc
            accept(expanded)
            if decoder.unused_data:
                raise InvalidOffice("ZIP compressed data continues past deflate EOF.")
            pending = decoder.unconsumed_tail
    if (decoder is not None and not decoder.eof) or size != entry.expanded or crc != entry.crc:
        raise InvalidOffice("ZIP data is truncated or its CRC/expanded size is incorrect.")
    return output


class _XmlTree(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.nodes = self.depth = 0

    def start(self, tag, attrs):
        self.nodes += 1
        self.depth += 1
        if self.nodes > MAX_XML_NODES or self.depth > MAX_XML_DEPTH:
            raise InvalidOffice("Office XML exceeds its structure limits.")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)

    def doctype(self, name, pubid, system):
        raise InvalidOffice("DTD and entity declarations are unsupported.")


def _xml(data):
    parser = ET.XMLParser(target=_XmlTree())
    try:
        for position in range(0, len(data), READ_BLOCK):
            checkpoint()
            parser.feed(data[position:position + READ_BLOCK])
        return parser.close()
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise InvalidOffice("Invalid or unsupported Office XML.") from exc


def _reject_macro_relationships(root):
    if root.tag == f"{{{_RELS}}}Relationships":
        for child in root:
            checkpoint()
            kind = child.get("Type", "").casefold()
            if any(marker in kind for marker in ("vbaproject", "vbadata", "macrosheet")):
                raise InvalidOffice("Macro relationships are unsupported.")


def _package(data, entries, budget):
    files = {entry.name: entry for entry in entries if not entry.name.endswith("/")}
    if "[Content_Types].xml" not in files or "_rels/.rels" not in files:
        raise InvalidOffice("Missing OPC content types or package relationships.")
    types = _xml(_expanded(data, files["[Content_Types].xml"], budget, xml=True))
    if types.tag != f"{{{_TYPES}}}Types":
        raise InvalidOffice("Invalid OPC content-types root.")
    defaults, overrides = {}, {}
    for child in types:
        checkpoint()
        content = child.get("ContentType", "")
        if not content or any(c.isspace() for c in content) or any(
                marker in content.casefold() for marker in ("macroenabled", "vbaproject", "vbadata", "macrosheet")):
            raise InvalidOffice("Invalid or macro content type.")
        if child.tag == f"{{{_TYPES}}}Default":
            extension = child.get("Extension", "").casefold()
            if not extension or any(c in extension for c in ".:/\\%?#") or extension in defaults:
                raise InvalidOffice("Invalid or duplicate default content type.")
            defaults[extension] = content
        elif child.tag == f"{{{_TYPES}}}Override":
            name = _part_name(child.get("PartName", ""), absolute=True)
            if name not in files or name.casefold() in overrides:
                raise InvalidOffice("Invalid or duplicate content-type override.")
            overrides[name.casefold()] = content
        else:
            raise InvalidOffice("Unexpected OPC content-type element.")

    def content_type(name):
        return overrides.get(name.casefold(), defaults.get(name.rsplit(".", 1)[-1].casefold(), ""))

    rels = _xml(_expanded(data, files["_rels/.rels"], budget, xml=True))
    if rels.tag != f"{{{_RELS}}}Relationships" or content_type("_rels/.rels") != _REL_TYPE:
        raise InvalidOffice("Invalid OPC package relationships.")
    _reject_macro_relationships(rels)
    main = None
    ids = set()
    for child in rels:
        checkpoint()
        rid, kind, target = child.get("Id"), child.get("Type"), child.get("Target", "")
        mode = child.get("TargetMode", "Internal")
        if (child.tag != f"{{{_RELS}}}Relationship" or not rid or rid in ids or not kind or not target
                or mode not in ("Internal", "External")):
            raise InvalidOffice("Invalid or duplicate OPC relationship.")
        ids.add(rid)
        if mode == "Internal":
            target = _part_name(target, absolute=target.startswith("/"))
            if target not in files:
                raise InvalidOffice("OPC relationship targets a missing part.")
        if kind in _OFFICE_RELS:
            if mode != "Internal" or main is not None:
                raise InvalidOffice("Missing or ambiguous internal main-document relationship.")
            main = target
    if main is None or content_type(main) not in _MAIN:
        raise InvalidOffice("Package is not an ordinary DOCX or XLSX document.")
    format_name, root_names = _MAIN[content_type(main)]
    for name, entry in files.items():
        checkpoint()
        if name in ("[Content_Types].xml", "_rels/.rels"):
            continue
        content = content_type(name)
        if not content:
            raise InvalidOffice("An OPC part lacks a content type.")
        is_xml = name.casefold().endswith((".xml", ".rels")) or content.endswith("+xml") or content in ("application/xml", "text/xml")
        expanded = _expanded(data, entry, budget, xml=is_xml or name == main)
        if is_xml or name == main:
            root = _xml(expanded)
            _reject_macro_relationships(root)
            if name == main and root.tag not in root_names:
                raise InvalidOffice("Main document XML root disagrees with its content type.")
    return format_name


class EndRecordIndex:
    """Transient, bounded raw EOCD index; never excludes a local-header start.

    Only newly read source bytes consume the shared budget. Records are kept
    until the next monotonically advancing query. A backwards query rebuilds
    the index; resume likewise rebuilds it without changing checkpoint schema.
    Retained positions are bounded by MAX_END_RECORDS plus one READ_BLOCK of
    signatures. Exact framing bytes use a separate LRU capped at 1 MiB and
    32,768 entries; no candidate rejection is cached. Both caches are scoped
    to one source stream and free run, and are rebuilt after resume.
    """
    def __init__(self, stream, end, budget):
        self.stream, self.end, self.budget = stream, end, budget
        self.floor = self.cursor = None
        self.tail = b""
        self.records = []
        self.headers = {}
        self.peak_records = 0
        self.framing_cache = OrderedDict()
        self.framing_cache_bytes = 0

    def _read(self, offset, length):
        checkpoint()
        _charge(self.budget, length)
        self.stream.seek(offset)
        data = self.stream.read(length)
        if len(data) != length:
            raise RecoveryError("Source image became unreadable during Office validation.")
        return data

    def offsets(self, start, end):
        end = min(end, self.end)
        if self.floor is None or start < self.floor:
            self.records, self.headers = [], {}
            self.cursor, self.tail = start, b""
        else:
            self.records = [p for p in self.records if p >= start]
            self.headers = {p: h for p, h in self.headers.items() if p >= start}
            if self.cursor < start:
                self.cursor, self.tail = start, b""
        self.floor = start
        consumed = 0
        while True:
            checkpoint()
            while consumed < len(self.records):
                checkpoint()
                position = self.records[consumed]
                consumed += 1
                if position + 4 > end:
                    return
                yield position
                if consumed > MAX_END_RECORDS:
                    raise InvalidOffice("Too many possible ZIP end records.")
            if self.cursor >= end:
                return
            block = self._read(self.cursor, min(READ_BLOCK, end - self.cursor))
            data = self.tail + block
            base = self.cursor - len(self.tail)
            search = 0
            while (found := data.find(b"PK\x05\x06", search)) != -1:
                checkpoint()
                search = found + 4
                if base + found >= start:
                    self.records.append(base + found)
            self.cursor += len(block)
            self.tail = data[-3:]
            self.peak_records = max(self.peak_records, len(self.records))

    def footer(self, position, end):
        checkpoint()
        if position + 22 > min(end, self.end):
            return None
        if position not in self.headers:
            self.headers[position] = self._read(position, 22)
        return self.headers[position]

    def framing(self, position, length, end):
        """Reuse exact source bytes, never a conclusion about a candidate."""
        checkpoint()
        if position + length > min(end, self.end):
            return None
        key = (position, length)
        cached = self.framing_cache.get(key)
        if cached is not None:
            self.framing_cache.move_to_end(key)
            return cached
        data = self._read(position, length)
        if 0 < length <= READ_BLOCK:
            self.framing_cache[key] = data
            self.framing_cache_bytes += length
            while (self.framing_cache_bytes > MAX_FRAMING_CACHE_BYTES
                   or len(self.framing_cache) > MAX_FRAMING_CACHE_ENTRIES):
                _, removed = self.framing_cache.popitem(last=False)
                self.framing_cache_bytes -= len(removed)
        return data


def inspect_office(stream, start: int, end: int, *, budget: list[int] | None = None, end_records=None) -> dict:
    """Return the exact archive range and SHA-256 after ZIP/OPC validation.

    ``end`` is the exclusive end of the available contiguous source range.
    Read-ahead (at most one 64 KiB block) and actual expanded bytes consume the
    shared budget. Exhaustion raises RecoveryError, never InvalidOffice; source
    read failures and cancellation likewise propagate to the scanning caller.
    """
    checkpoint()
    if type(start) is not int or type(end) is not int or not 0 <= start < end:
        raise InvalidOffice("Invalid Office source range.")
    maximum = min(end - start, MAX_OFFICE_BYTES)
    data = bytearray()
    position = attempts = 0
    stream.seek(start)

    def extend(length):
        if length > maximum:
            return False
        while len(data) < length:
            amount = min(READ_BLOCK, length - len(data))
            _charge(budget, amount)
            stream.seek(start + len(data))
            block = stream.read(amount)
            if len(block) != amount:
                raise RecoveryError("Source image became unreadable during Office validation.")
            data.extend(block)
        return True

    if not extend(min(4, maximum)) or data != b"PK\x03\x04":
        raise InvalidOffice("Missing Office ZIP local header.")

    def framing(position, length):
        if position + length > maximum:
            return None
        if end_records is None:
            if not extend(position + length):
                return None
            return data[position:position + length]
        if position + length <= len(data):
            return data[position:position + length]
        # Known local sizes permit seeking across compressed payload. Keep
        # framing validation without repeatedly reading every suffix's data.
        return end_records.framing(start + position, length, start + maximum)

    # Ordinary seekable ZIP writers provide local sizes. Walking their records
    # rejects internal ZIP signatures and generic ZIPs without searching the
    # rest of a large free run. Unknown-length descriptors need the bounded
    # central-directory search below instead.
    cursor = local_count = central_count = 0
    known_end = None
    while True:
        checkpoint()
        signature = framing(cursor, 4)
        if signature is None:
            raise InvalidOffice("Truncated ZIP record.")
        if signature == b"PK\x03\x04" and not central_count:
            local_count += 1
            if local_count > MAX_ENTRIES:
                raise InvalidOffice("Invalid ZIP local record count or size.")
            header = framing(cursor, 30)
            if header is None:
                raise InvalidOffice("Invalid ZIP local record count or size.")
            (_, needed, flags, method, _, _, crc, compressed, expanded, name_len,
             extra_len) = struct.unpack("<4s5H3I2H", header)
            if (not 10 <= needed <= 20 or method not in (0, 8) or flags & ~0x080e
                    or (method == 0 and flags & 6) or not name_len
                    or compressed > MAX_OFFICE_BYTES or expanded > MAX_EXPANDED_BYTES):
                raise InvalidOffice("Unsupported ZIP local header.")
            header_end = cursor + 30 + name_len + extra_len
            name_extra = framing(cursor + 30, name_len + extra_len)
            if name_extra is None:
                raise InvalidOffice("Truncated ZIP local name or extra field.")
            try:
                name = bytes(name_extra[:name_len]).decode("utf-8" if flags & 0x800 else "cp437")
            except UnicodeError as exc:
                raise InvalidOffice("Invalid ZIP local name.") from exc
            _part_name(name, directory=True)
            _extra(name_extra[name_len:])
            if flags & 8 and (crc, compressed, expanded) == (0, 0, 0):
                position = header_end
                break
            cursor = header_end + compressed
            if flags & 8:
                short_descriptor = framing(cursor, 12)
                if short_descriptor is None:
                    raise InvalidOffice("Truncated ZIP data descriptor.")
                descriptor = struct.pack("<III", crc, compressed, expanded)
                if short_descriptor == descriptor:
                    cursor += 12
                elif framing(cursor, 16) == b"PK\x07\x08" + descriptor:
                    cursor += 16
                else:
                    raise InvalidOffice("Invalid ZIP data descriptor.")
        elif signature == b"PK\x01\x02":
            central_count += 1
            if central_count > local_count:
                raise InvalidOffice("Invalid ZIP central record count or size.")
            header = framing(cursor, 46)
            if header is None:
                raise InvalidOffice("Invalid ZIP central record count or size.")
            name_len, extra_len, comment_len = struct.unpack_from("<3H", header, 28)
            cursor += 46 + name_len + extra_len + comment_len
        elif signature == b"PK\x05\x06" and central_count:
            if central_count != local_count:
                raise InvalidOffice("ZIP local and central record counts disagree.")
            known_end = cursor
            position = cursor
            break
        else:
            raise InvalidOffice("Missing or unsupported ZIP record framing.")

    indexed = known_end is None and end_records is not None

    def possible_ends():
        if indexed:
            for absolute in end_records.offsets(start + position, start + maximum):
                yield absolute - start
            return
        if known_end is not None and end_records is not None:
            yield known_end
            return
        search_position = position
        while len(data) <= maximum:
            checkpoint()
            found = data.find(b"PK\x05\x06", search_position)
            if found < 0:
                if len(data) == maximum:
                    return
                search_position = max(0, len(data) - 3)
                extend(min(maximum, len(data) + READ_BLOCK))
                continue
            search_position = found + 4
            yield found

    for found in possible_ends():
        attempts += 1
        if attempts > MAX_END_RECORDS:
            raise InvalidOffice("Too many possible ZIP end records.")
        if end_records is not None:
            footer = (end_records.footer(start + found, start + maximum) if indexed
                      else framing(found, 22))
            if footer is None:
                break
            _, disk, cd_disk, disk_count, count, cd_size, cd_start, comment = struct.unpack("<4s4H2IH", footer)
            # The identical necessary conditions are checked by _entries. A
            # rejected footer still counts towards MAX_END_RECORDS, but cannot
            # justify reading a large candidate body merely to reject it again.
            if (disk or cd_disk or disk_count != count or not 0 < count <= MAX_ENTRIES
                    or cd_start + cd_size != found or cd_start < 30 or cd_size < count * 46):
                continue
        else:
            if not extend(found + 22):
                break
            comment = struct.unpack_from("<H", data, found + 20)[0]
        archive_end = found + 22 + comment
        if not extend(archive_end):
            continue
        try:
            entries = _entries(data, found)
        except InvalidOffice:
            if known_end is not None:
                raise
            continue
        # A fully framed generic ZIP cannot become an Office archive by adding
        # unrelated bytes after its end record. Do not scan the rest of the run.
        format_name = _package(data, entries, budget)
        digest = hashlib.sha256()
        for offset in range(0, archive_end, READ_BLOCK):
            checkpoint()
            digest.update(memoryview(data)[offset:min(offset + READ_BLOCK, archive_end)])
        return {"size": archive_end, "sha256": digest.hexdigest(), "format": format_name,
                "entry_count": len(entries)}
    raise InvalidOffice("No complete supported DOCX/XLSX package in the bounded source range.")
