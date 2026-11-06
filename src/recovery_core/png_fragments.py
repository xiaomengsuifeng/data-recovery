"""Bounded two-extent PNG search; CRC validity is not original-file evidence."""
from __future__ import annotations

import struct
import zlib

from .common import RecoveryError
from .control import checkpoint

MAX_BYTES = 8 * 1024 * 1024
HEAD_CLUSTERS = 8
TAIL_CLUSTERS = 128
RADIUS = 4 * 1024 * 1024


class ExtentReader:
    """Seekable logical read view. It never opens a writable source handle."""
    def __init__(self, stream, extents):
        self.stream, self.extents, self.position = stream, extents, 0
        self.size = sum(amount for _, amount in extents)

    def seek(self, offset):
        if not 0 <= offset <= self.size:
            raise RecoveryError("PNG logical seek leaves its extents.")
        self.position = offset

    def read(self, size):
        remaining = min(size, self.size - self.position)
        parts, base = [], 0
        for at, amount in self.extents:
            if remaining and base <= self.position < base + amount:
                checkpoint()
                relative = self.position - base
                count = min(remaining, amount - relative)
                self.stream.seek(at + relative)
                data = self.stream.read(count)
                if len(data) != count:
                    raise RecoveryError("Source image became unreadable during PNG fragment reading.")
                parts.append(data)
                self.position += count
                remaining -= count
            base += amount
        return b"".join(parts)


def reconstruct(stream, start, run_end, volume, bitmap, budget):
    from .carving import free_runs_in_range, inspect_png, InvalidPng, SIGNATURE
    # Require the entire IHDR to survive in the first extent. This avoids
    # searching tails for arbitrary false signatures or reconstructing headers.
    if run_end - start < 33:
        return None, False, False
    if budget[0] < 33:
        raise RecoveryError("PNG signature validation byte budget exceeded; scan incomplete.")
    budget[0] -= 33
    stream.seek(start)
    header = stream.read(33)
    if len(header) != 33:
        raise RecoveryError("Source image became unreadable during PNG reconstruction.")
    if (header[:8] != SIGNATURE or header[8:16] != b"\0\0\0\rIHDR"
            or zlib.crc32(header[12:29]) != struct.unpack(">I", header[29:33])[0]):
        return None, False, False
    first = volume.start + ((start - volume.start) // volume.cluster_size + 1) * volume.cluster_size
    last = min(run_end, start + MAX_BYTES - 1)
    cuts = [cut for cut in range(first, min(last, first + (HEAD_CLUSTERS - 1) * volume.cluster_size) + 1,
                                 volume.cluster_size) if cut - start >= 33]
    if not cuts:
        return None, False, False
    limited = last >= first + HEAD_CLUSTERS * volume.cluster_size
    left, right = start - RADIUS, start + RADIUS
    # Preserve the warning for ANY excluded free space, including distant runs
    # with no tail candidates. Query small windows so a large volume does not
    # require copying its entire prefix/suffix bitmap just to find one run.
    step = 32768 * volume.cluster_size
    for lower, upper in ((volume.start, left), (right, volume.end)):
        if limited:
            break
        for begin in range(lower, upper, step):
            if next(free_runs_in_range(bitmap, volume, begin, min(begin + step, upper)), None) is not None:
                limited = True
                break
    locations = []
    # Restrict tail starts to the radius, but retain enough of a crossing run
    # for the full bounded payload. Clipping at right would lose valid tails.
    for a, b in free_runs_in_range(bitmap, volume, left, right + MAX_BYTES):
        checkpoint()
        lower = max(a, left)
        lower = volume.start + max(0, (lower - volume.start + volume.cluster_size - 1)
                                   // volume.cluster_size) * volume.cluster_size
        for tail in range(lower, min(b, right), volume.cluster_size):
            if start <= tail < first:
                continue
            locations.append((tail, b))
    locations.sort(key=lambda pair: (abs(pair[0] - start), pair[0]))
    limited |= len(locations) > TAIL_CLUSTERS
    matches = {}
    for tail, end in locations[:TAIL_CLUSTERS]:
        for cut in cuts:
            checkpoint()
            if start <= tail <= cut:  # overlap or an unchanged contiguous view
                continue
            amount = min(end - tail, MAX_BYTES - (cut - start))
            if tail < start:
                amount = min(amount, start - tail)
            if amount <= 0:
                continue
            view = ExtentReader(stream, [[start, cut - start], [tail, amount]])
            try:
                info = inspect_png(view, 0, view.size, budget=budget)
            except InvalidPng:
                continue
            if info["size"] <= cut - start:
                continue
            extents = [[start, cut - start], [tail, info["size"] - (cut - start)]]
            matches.setdefault(info["sha256"], (info, extents))
            if len(matches) > 1:
                return None, True, limited
    return next(iter(matches.values())) if matches else None, False, limited


def validate_extents(info, size):
    spans = info.get("extents")
    if (info.get("reconstructed") is not True or type(size) is not int or size > MAX_BYTES
            or not isinstance(spans, list) or len(spans) != 2):
        raise RecoveryError("Invalid reconstructed PNG descriptor.")
    for span in spans:
        if (not isinstance(span, list) or len(span) != 2
                or any(type(value) is not int for value in span)
                or not 0 <= span[0] < 1 << 63 or not 0 < span[1] <= MAX_BYTES
                or span[0] + span[1] >= 1 << 63):
            raise RecoveryError("Invalid PNG extent.")
    ordered = sorted(spans)
    if (spans[0][0] != info["image_offset"] or sum(amount for _, amount in spans) != size
            or ordered[0][0] + ordered[0][1] > ordered[1][0]
            or spans[0][0] + spans[0][1] == spans[1][0] or spans[0][1] < 33):
        raise RecoveryError("Invalid or overlapping PNG extents.")
    return spans
