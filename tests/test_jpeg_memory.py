import copy
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from recovery_core import jpeg
from recovery_core.common import RecoveryError
from test_carving import BitmapBackend, make_image
from test_jpeg import minimal_jpeg, segment


class JpegMemoryTests(unittest.TestCase):
    def test_bytes_and_bytearray_digest_stops_at_eoi(self):
        original = minimal_jpeg(restart=True)
        expected = hashlib.sha256(original).hexdigest()
        for container in (bytes, bytearray):
            for trailing in (b"", b"unrelated\xff\xd8\xff\xd9" * 512):
                with self.subTest(container=container.__name__, tail=len(trailing)):
                    source = container(original + trailing)
                    result = jpeg.inspect_jpeg(source)
                    self.assertEqual(result["size"], len(original))
                    self.assertEqual(result["sha256"], expected)
                    self.assertEqual(result["validation"], "baseline_entropy")
                    self.assertEqual(source, original + trailing)
                    if isinstance(source, bytearray):
                        source.extend(b"next scan buffer block")

    def test_hashing_receives_bounded_original_buffer_without_a_full_copy(self):
        original = minimal_jpeg()
        source = bytearray(original + b"unrelated tail")
        real_sha256 = hashlib.sha256
        observed = []

        def inspect_buffer(content):
            self.assertIsInstance(content, memoryview)
            self.assertIs(content.obj, source)
            self.assertEqual(content.nbytes, len(original))
            observed.append(content)
            return real_sha256(content)

        with patch.object(jpeg.hashlib, "sha256", side_effect=inspect_buffer):
            result = jpeg.inspect_jpeg(source)
        self.assertEqual(result["sha256"], real_sha256(original).hexdigest())
        self.assertEqual(len(observed), 1)
        with self.assertRaises(ValueError):
            observed[0].tobytes()
        source.extend(b"resizable after successful hashing")

    def test_hash_failures_release_views_even_with_retained_traceback(self):
        for fail_in_digest in (False, True):
            with self.subTest(fail_in_digest=fail_in_digest):
                source = bytearray(minimal_jpeg())
                observed = []

                class BrokenDigest:
                    def hexdigest(self):
                        raise RuntimeError("synthetic digest failure")

                def broken_hash(content):
                    observed.append(content)
                    if fail_in_digest:
                        return BrokenDigest()
                    raise RuntimeError("synthetic digest failure")

                saved_error = None
                with patch.object(jpeg.hashlib, "sha256", side_effect=broken_hash):
                    try:
                        jpeg.inspect_jpeg(source)
                    except RuntimeError as error:
                        saved_error = error
                self.assertIsNotNone(saved_error)
                self.assertIsNotNone(saved_error.__traceback__)
                self.assertEqual(len(observed), 1)
                source.extend(b"resizable while traceback still exists")
                with self.assertRaises(ValueError):
                    observed[0].tobytes()

    def test_invalid_inputs_remain_rejected_and_mutable(self):
        original = minimal_jpeg(restart=True)
        for bad in (b"", original[:-1], original.replace(b"\xff\xd0", b"\xff\xd2"),
                    original[:-2] + b"extra\xff\xd9",
                    original.replace(b"\x3f\xff\xd0", b"\x00\xff\xd0")):
            for container in (bytes, bytearray):
                with self.subTest(container=container.__name__, last=bad[-12:]):
                    source = container(bad)
                    with self.assertRaises(jpeg.InvalidJpeg):
                        jpeg.inspect_jpeg(source)
                    if isinstance(source, bytearray):
                        source.extend(b"resizable after rejection")

    def test_real_extraction_preserves_bytes_and_rechecks_allocation_and_digest(self):
        original = minimal_jpeg()
        original = original[:2] + segment(0xe1, b"padding" * 8000) * 3 + original[2:]
        source_digest = hashlib.sha256(original).hexdigest()
        start = 4 * 512
        info = jpeg.inspect_jpeg(original)
        candidate = jpeg._candidate(start, info, [[start, len(original)]])
        sectors = (len(original) + 511) // 512 + 4
        bitmap = b"\x01" + bytes((sectors + 7) // 8 - 1)
        backend = BitmapBackend(bitmap)
        with tempfile.TemporaryDirectory() as temporary:
            image = make_image(Path(temporary) / "image.img", [(512, original)], sectors=sectors)
            image_digest = hashlib.sha256(image.read_bytes()).hexdigest()
            output = io.BytesIO()
            jpeg.extract_jpeg(image, 3, 512, candidate, output, backend=backend)
            self.assertEqual(output.getvalue(), original)
            self.assertEqual(hashlib.sha256(output.getvalue()).hexdigest(), source_digest)
            self.assertEqual(hashlib.sha256(image.read_bytes()).hexdigest(), image_digest)
            self.assertEqual(backend.bitmap_reads, 1)

            backend.bitmap = b"\x03" + bitmap[1:]
            with self.assertRaisesRegex(RecoveryError, "unallocated"):
                jpeg.extract_jpeg(image, 3, 512, candidate, io.BytesIO(), backend=backend)
            self.assertEqual(backend.bitmap_reads, 2)
            backend.bitmap = bitmap

            changed_candidate = copy.deepcopy(candidate)
            changed_candidate["carving"]["sha256"] = "0" * 64
            output = io.BytesIO()
            with self.assertRaisesRegex(RecoveryError, "changed since the scan"):
                jpeg.extract_jpeg(image, 3, 512, changed_candidate, output, backend=backend)
            self.assertEqual(output.getvalue(), b"")

            # Alter only an APP payload byte: framing remains valid, SHA must reject it.
            with image.open("r+b") as stream:
                stream.seek(start + 8)
                stream.write(b"X")
            with self.assertRaisesRegex(RecoveryError, "changed since the scan"):
                jpeg.extract_jpeg(image, 3, 512, candidate, io.BytesIO(), backend=backend)

    def test_real_fragment_extraction_remains_entropy_checked(self):
        original = minimal_jpeg(restart=True)
        first, second, cut = 4 * 512, 8 * 512, 64
        extents = [[first, cut], [second, len(original) - cut]]
        candidate = jpeg._candidate(first, jpeg.inspect_jpeg(original), extents)
        with tempfile.TemporaryDirectory() as temporary:
            image = make_image(Path(temporary) / "image.img",
                               [(first - 3 * 512, original[:cut]),
                                (second - 3 * 512, original[cut:])])
            output = io.BytesIO()
            jpeg.extract_jpeg(image, 3, 512, candidate, output, backend=BitmapBackend())
            self.assertEqual(output.getvalue(), original)


if __name__ == "__main__":
    unittest.main()
