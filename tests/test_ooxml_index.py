import hashlib
import io
import itertools
import random
import struct
import tracemalloc
import unittest
from unittest.mock import patch
import zlib

from recovery_core import ooxml
from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from test_ooxml import archive, changed, parts


class CountingStream(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.consumed = 0
        self.reads = 0
        self.short_at = None
        self.cancel_on_read = None

    def read(self, size=-1):
        if self.tell() == self.short_at:
            size = max(0, size - 1)
        result = super().read(size)
        self.consumed += len(result)
        self.reads += 1
        if self.cancel_on_read:
            self.cancel_on_read.cancelled.set()
        return result


def overlapping_archives():
    """Two valid interpretations can share an unknown-length stored header."""
    prefix = archive([('prefix.txt', b'prefix')])
    cd = prefix.index(b'PK\x01\x02')
    eocd = prefix.index(b'PK\x05\x06')
    prefix_local, prefix_central = prefix[:cd], prefix[cd:eocd]
    start = len(prefix_local)
    name = b'payload.bin'
    header_size = 30 + len(name)

    def central(payload):
        crc, size = zlib.crc32(payload), len(payload)
        return struct.pack('<4s6H3I5H2I', b'PK\x01\x02', 20, 20, 0x808,
                           0, 0, 0, crc, size, size, len(name), 0, 0, 0, 0, 0, start) + name

    def descriptor(payload):
        return b'PK\x07\x08' + struct.pack('<III', zlib.crc32(payload), len(payload), len(payload))

    def end(directory, offset):
        return struct.pack('<4s4H2IH', b'PK\x05\x06', 0, 0, 2, 2, len(directory), offset, 0)

    short = b'A'
    directory = prefix_central + central(short)
    cd_start = start + header_size + len(short) + len(descriptor(short))
    body = short + descriptor(short) + directory + end(directory, cd_start) + b'Z'
    inner = archive([('payload.bin', body)] + parts(), descriptor=True)
    yield 'inner extends beyond outer', prefix_local + inner, start, inner, cd_start + len(directory)

    inner = archive([('payload.bin', short)] + parts(), descriptor=True)
    outer_body = inner[header_size:]
    directory = prefix_central + central(outer_body)
    locals_ = prefix_local + inner + descriptor(outer_body)
    outer = locals_ + directory + end(directory, len(locals_))
    yield 'inner contained in outer', outer, start, inner, len(locals_) + len(directory)


class OfficeEndIndexTests(unittest.TestCase):
    def test_boundaries_forward_backward_and_shorter_queries_match_raw_search(self):
        raw = bytearray(2 * ooxml.READ_BLOCK + 100)
        for offset in (17, 65533, 65560, 131071):
            raw[offset:offset + 22] = b'PK\x05\x06' + bytes(range(18))
        stream = CountingStream(raw)
        budget = [110 * len(raw)]
        initial = budget[0]
        index = ooxml.EndRecordIndex(stream, len(raw), budget)
        queries = [(0, 65535), (0, len(raw)), (65534, len(raw)), (0, 65536), (0, len(raw))]
        rng = random.Random(19027)
        queries += [(rng.randrange(len(raw)), rng.randrange(len(raw) + 1)) for _ in range(100)]
        for start, end in queries:
            with self.subTest(start=start, end=end):
                expected = []
                search = start
                while (position := raw.find(b'PK\x05\x06', search, end)) != -1:
                    expected.append(position)
                    search = position + 4
                self.assertEqual(list(index.offsets(start, end)), expected)
                for position in expected:
                    footer = index.footer(position, end)
                    self.assertEqual(footer, bytes(raw[position:position + 22]) if position + 22 <= end else None)
                    before = budget[0]
                    self.assertEqual(index.footer(position, end), footer)
                    self.assertEqual(budget[0], before)
        self.assertEqual(initial - budget[0], stream.consumed)

    def test_all_three_signature_splits_and_footer_split(self):
        for trailing in (1, 2, 3, 10, 21):
            with self.subTest(trailing=trailing):
                position = ooxml.READ_BLOCK - trailing
                raw = bytes(position) + b'PK\x05\x06' + bytes(range(18)) + bytes(32)
                stream = CountingStream(raw)
                index = ooxml.EndRecordIndex(stream, len(raw), [2 * len(raw)])
                self.assertEqual(list(index.offsets(0, len(raw))), [position])
                self.assertEqual(index.footer(position, len(raw)), raw[position:position + 22])

    def test_dense_signatures_have_bounded_positions_and_memory(self):
        raw = b'PK\x05\x06' * (2 * ooxml.READ_BLOCK // 4)
        stream = CountingStream(raw)
        index = ooxml.EndRecordIndex(stream, len(raw), [len(raw)])
        tracemalloc.start()
        try:
            positions = index.offsets(0, len(raw))
            self.assertEqual(len(list(itertools.islice(positions, ooxml.MAX_END_RECORDS + 1))), 129)
            with self.assertRaisesRegex(ooxml.InvalidOffice, 'Too many'):
                next(positions)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLessEqual(index.peak_records, ooxml.MAX_END_RECORDS + ooxml.READ_BLOCK // 4)
        self.assertLess(peak, 4 * 1024**2)
        self.assertEqual(stream.consumed, ooxml.READ_BLOCK)

    def test_budget_not_reset_by_cache_or_backward_rebuild(self):
        raw = bytes(50) + b'PK\x05\x06' + bytes(18)
        stream = CountingStream(raw)
        budget = [len(raw) + 22]
        index = ooxml.EndRecordIndex(stream, len(raw), budget)
        self.assertEqual(list(index.offsets(0, len(raw))), [50])
        index.footer(50, len(raw))
        self.assertEqual(budget, [0])
        self.assertEqual(list(index.offsets(1, len(raw))), [50])
        index.footer(50, len(raw))
        with self.assertRaisesRegex(RecoveryError, 'budget'):
            list(index.offsets(0, len(raw)))
        self.assertEqual(budget, [0])

    def test_short_scan_and_footer_reads_propagate(self):
        for phase in ('scan', 'footer'):
            with self.subTest(phase=phase):
                raw = bytes(10) + b'PK\x05\x06' + bytes(18)
                stream = CountingStream(raw)
                index = ooxml.EndRecordIndex(stream, len(raw), [1000])
                if phase == 'scan':
                    stream.short_at = 0
                    action = lambda: list(index.offsets(0, len(raw)))
                else:
                    list(index.offsets(0, len(raw)))
                    stream.short_at = 10
                    action = lambda: index.footer(10, len(raw))
                with self.assertRaisesRegex(RecoveryError, 'unreadable'):
                    action()

    def test_cancellation_before_reads_during_reads_and_cached_footer(self):
        for phase in ('before', 'read', 'cached'):
            with self.subTest(phase=phase):
                raw = b'PK\x05\x06' + bytes(30)
                stream = CountingStream(raw)
                budget = [1000]
                index = ooxml.EndRecordIndex(stream, len(raw), budget)
                control = TaskControl()
                if phase == 'cached':
                    list(index.offsets(0, len(raw)))
                    index.footer(0, len(raw))
                    control.cancelled.set()
                    action = lambda: index.footer(0, len(raw))
                else:
                    if phase == 'before':
                        control.cancelled.set()
                    else:
                        stream.cancel_on_read = control
                    action = lambda: list(index.offsets(0, len(raw)))
                with task_scope(control), self.assertRaises(OperationCancelled):
                    action()

    def test_end_record_limit_counts_invalid_footers_per_candidate(self):
        footer = struct.pack('<4s4H2IH', b'PK\x05\x06', 0, 0, 3, 3, 138, 0, 0)
        for count in (127, 128):
            raw = archive([('payload.bin', footer * count)] + parts(), descriptor=True)
            for indexed in (False, True):
                with self.subTest(count=count, indexed=indexed):
                    stream = io.BytesIO(raw)
                    kwargs = {'end_records': ooxml.EndRecordIndex(stream, len(raw), None)} if indexed else {}
                    if count == 127:
                        self.assertEqual(ooxml.inspect_office(stream, 0, len(raw), **kwargs)['size'], len(raw))
                    else:
                        with self.assertRaisesRegex(ooxml.InvalidOffice, 'Too many'):
                            ooxml.inspect_office(stream, 0, len(raw), **kwargs)

    def test_descriptor_dense_generic_does_not_exhaust_original_budget(self):
        for method in (0, 8):
            for descriptor in (False, True):
                with self.subTest(method=method, descriptor=descriptor):
                    generic = archive([(f'entry-{i}.txt', b'generic bytes') for i in range(128)],
                                      method=method, descriptor=descriptor)
                    raw = generic + bytes(4 * 1024**2)
                    stream = CountingStream(raw)
                    budget = [4 * len(raw) + ooxml.MAX_EXPANDED_BYTES]
                    initial = budget[0]
                    index = ooxml.EndRecordIndex(stream, len(raw), budget)
                    search = attempts = 0
                    while (position := generic.find(b'PK\x03\x04', search)) != -1:
                        search = position + 4
                        attempts += 1
                        with self.assertRaises(ooxml.InvalidOffice):
                            ooxml.inspect_office(stream, position, len(raw), budget=budget, end_records=index)
                    self.assertEqual(attempts, 128)
                    self.assertLess(initial - budget[0], len(raw) + 3 * len(generic))
                    self.assertEqual(initial - budget[0], stream.consumed)

    def test_overlapping_archives_keep_both_valid_descriptor_interpretations(self):
        for name, raw, start, inner, eocd in overlapping_archives():
            with self.subTest(name=name):
                entries = ooxml._entries(raw, eocd)
                self.assertEqual([entry.offset for entry in entries], [0, start])
                for entry in entries:
                    ooxml._expanded(raw, entry, None)
                stream = io.BytesIO(raw)
                index = ooxml.EndRecordIndex(stream, len(raw), None)
                with self.assertRaises(ooxml.InvalidOffice):
                    ooxml.inspect_office(stream, 0, len(raw), end_records=index)
                result = ooxml.inspect_office(stream, start, len(raw), end_records=index)
                self.assertEqual(result['format'], 'docx')
                self.assertEqual(result['size'], len(inner))
                self.assertEqual(result['sha256'], hashlib.sha256(inner).hexdigest())

    def test_footer_prefilter_keeps_original_validation_decisions(self):
        good = archive(descriptor=True, comment=b'comment')
        eocd = good.rfind(b'PK\x05\x06')
        inputs = [good, good[:-1]]
        inputs += [changed(good, eocd + offset, value, fmt) for offset, value, fmt in (
            (4, 1, '<H'), (6, 1, '<H'), (8, 2, '<H'), (10, 0xffff, '<H'),
            (12, 1, '<I'), (16, 1, '<I'), (20, 100, '<H'))]
        for number, raw in enumerate(inputs):
            results = []
            for indexed in (False, True):
                stream = io.BytesIO(raw)
                kwargs = {'end_records': ooxml.EndRecordIndex(stream, len(raw), None)} if indexed else {}
                try:
                    results.append(ooxml.inspect_office(stream, 0, len(raw), **kwargs))
                except ooxml.InvalidOffice as exc:
                    results.append(type(exc))
            with self.subTest(number=number):
                self.assertEqual(*results)

    def test_known_sizes_do_not_repeat_compressed_payload_reads(self):
        generic = archive([(f'entry-{i:04}.bin', bytes([65 + i % 26]) * 4096) for i in range(512)])
        raw = generic + bytes(4 * 1024**2)
        stream = CountingStream(raw)
        budget = [4 * len(raw) + ooxml.MAX_EXPANDED_BYTES]
        initial = budget[0]
        index = ooxml.EndRecordIndex(stream, len(raw), budget)
        search = count = 0
        while (position := generic.find(b'PK\x03\x04', search)) != -1:
            search = position + 4
            count += 1
            with self.assertRaises(ooxml.InvalidOffice):
                ooxml.inspect_office(stream, position, len(raw), budget=budget, end_records=index)
        self.assertEqual(count, 512)
        self.assertLess(initial - budget[0], initial // 10)
        self.assertEqual(initial - budget[0], stream.consumed)

    def test_known_payload_false_ends_do_not_consume_descriptor_end_limit(self):
        raw = archive(parts() + [('payload.bin', b'PK\x05\x06' * 129)])
        for indexed in (False, True):
            with self.subTest(indexed=indexed):
                stream = io.BytesIO(raw)
                kwargs = {'end_records': ooxml.EndRecordIndex(stream, len(raw), None)} if indexed else {}
                result = ooxml.inspect_office(stream, 0, len(raw), **kwargs)
                self.assertEqual(result['sha256'], hashlib.sha256(raw).hexdigest())

    def test_invalid_framing_counts_reject_before_reading_another_header(self):
        raw = archive([('first.txt', b'first'), ('second.txt', b'second')])
        second_local = raw.index(b'PK\x03\x04', 4)
        second_central = raw.index(b'PK\x01\x02', raw.index(b'PK\x01\x02') + 4)
        for phase, start, forbidden, size in (('local', 0, second_local, 30),
                                               ('central', second_local, second_central, 46)):
            with self.subTest(phase=phase):
                class FaultStream(io.BytesIO):
                    def read(self, count=-1):
                        if self.tell() == forbidden and count == size:
                            raise RecoveryError('Unnecessary read reached a damaged header')
                        return super().read(count)

                stream = FaultStream(raw)
                index = ooxml.EndRecordIndex(stream, len(raw), None)
                with patch.object(ooxml, 'MAX_ENTRIES', 1), self.assertRaises(ooxml.InvalidOffice):
                    ooxml.inspect_office(stream, start, len(raw), end_records=index)

    def test_maximum_entry_archive_reuses_actual_framing_reads(self):
        generic = archive([(f'entry-{i:04}.bin', b'x') for i in range(ooxml.MAX_ENTRIES)])
        raw = generic + bytes(4096)
        stream = CountingStream(raw)
        budget = [4 * len(raw) + ooxml.MAX_EXPANDED_BYTES]
        index = ooxml.EndRecordIndex(stream, len(raw), budget)
        with self.assertRaises(ooxml.InvalidOffice):
            ooxml.inspect_office(stream, 0, len(raw), budget=budget, end_records=index)
        positions = []
        search = 0
        while (position := generic.find(b'PK\x03\x04', search)) != -1:
            search = position + 4
            positions.append(position)
        self.assertEqual(len(positions), ooxml.MAX_ENTRIES)
        for start in (positions[1], positions[100], positions[2048], positions[-1]):
            with self.subTest(start=start):
                before = stream.consumed
                with self.assertRaises(ooxml.InvalidOffice):
                    ooxml.inspect_office(stream, start, len(raw), budget=budget, end_records=index)
                self.assertEqual(stream.consumed - before, 4)
        self.assertLessEqual(len(index.framing_cache), ooxml.MAX_FRAMING_CACHE_ENTRIES)
        self.assertLessEqual(index.framing_cache_bytes, ooxml.MAX_FRAMING_CACHE_BYTES)

    def test_framing_cache_bounds_eviction_and_source_isolation(self):
        raw = bytes(range(256)) * (2 * 1024**2 // 256)
        stream = CountingStream(raw)
        budget = [10 * len(raw)]
        initial = budget[0]
        index = ooxml.EndRecordIndex(stream, len(raw), budget)
        for offset in range(ooxml.MAX_FRAMING_CACHE_ENTRIES + 1):
            self.assertEqual(index.framing(offset, 1, len(raw)), raw[offset:offset + 1])
        self.assertEqual(len(index.framing_cache), ooxml.MAX_FRAMING_CACHE_ENTRIES)
        self.assertNotIn((0, 1), index.framing_cache)
        for offset in range(0, len(raw), ooxml.READ_BLOCK):
            index.framing(offset, ooxml.READ_BLOCK, len(raw))
        self.assertLessEqual(index.framing_cache_bytes, ooxml.MAX_FRAMING_CACHE_BYTES)
        self.assertLessEqual(len(index.framing_cache), ooxml.MAX_FRAMING_CACHE_ENTRIES)
        self.assertEqual(initial - budget[0], stream.consumed)
        last = len(raw) - ooxml.READ_BLOCK
        self.assertIsNone(index.framing(last, ooxml.READ_BLOCK, len(raw) - 1))
        other = ooxml.EndRecordIndex(io.BytesIO(b'other'), 5, [5])
        self.assertEqual(other.framing(0, 5, 5), b'other')

    def test_failed_framing_read_is_not_cached_and_cached_hit_can_cancel(self):
        raw = bytes(range(100))
        stream = CountingStream(raw)
        budget = [1000]
        index = ooxml.EndRecordIndex(stream, len(raw), budget)
        stream.short_at = 10
        with self.assertRaisesRegex(RecoveryError, 'unreadable'):
            index.framing(10, 30, len(raw))
        self.assertNotIn((10, 30), index.framing_cache)
        stream.short_at = None
        self.assertEqual(index.framing(10, 30, len(raw)), raw[10:40])
        consumed, remaining = stream.consumed, budget[0]
        stream.seek(90)
        self.assertEqual(index.framing(10, 30, len(raw)), raw[10:40])
        self.assertEqual((stream.consumed, budget[0]), (consumed, remaining))
        control = TaskControl()
        control.cancelled.set()
        with task_scope(control), self.assertRaises(OperationCancelled):
            index.framing(10, 30, len(raw))


if __name__ == '__main__':
    unittest.main()
