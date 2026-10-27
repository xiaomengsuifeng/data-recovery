import codecs
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from recovery_core.common import RecoveryError
from recovery_core.tsk import Tsk, _decode_output, parse_body, run_bounded
from test_core import body


class TskEncodingTests(unittest.TestCase):
    def listing(self, raw, encoding):
        backend = Tsk.__new__(Tsk)
        backend.executables = {"fls": "unused-fls"}
        backend.timeout = 1

        def output_bytes(command, output, **kwargs):
            output.write(raw)

        with patch("recovery_core.tsk.run_bounded", side_effect=output_bytes), \
                patch("recovery_core.tsk.identify", return_value="ntfs"), \
                patch("recovery_core.tsk._output_encoding", return_value=encoding):
            return backend._listing(Path("fixture.img"), 0, 512)

    def test_windows_code_page_preserves_chinese_even_when_bytes_are_valid_utf8(self):
        for name in ("/中文.txt", "/漏.txt"):
            with self.subTest(name=name):
                text = self.listing(body(name).encode("cp936"), "cp936")
                candidates, _ = parse_body(text)
                self.assertEqual(candidates[0]["original_path"], name)

    def test_utf8_output_preserves_multilingual_names(self):
        name = "/中文-é-🚀.txt"
        text = self.listing(body(name).encode("utf-8"), "utf-8")
        self.assertEqual(parse_body(text)[0][0]["original_path"], name)

    def test_invalid_bytes_are_rejected_without_replacement_names(self):
        for encoding, raw in (("cp936", b"\x81"), ("utf-8", b"\xff")):
            with self.subTest(encoding=encoding), self.assertRaises(RecoveryError):
                self.listing(raw, encoding)

    @unittest.skipUnless(os.name == "nt", "Windows native code page mappings")
    def test_windows_native_maps_euro_and_user_defined_characters(self):
        for raw, name in ((b"", ""), (b"\x80", "€"), (b"\xaa\xa1", "\ue000"),
                          (b"\xa1\x40", "\ue4c6"), (b"\xff", "\uf8f5"),
                          ("中文".encode("cp936"), "中文")):
            with self.subTest(raw=raw):
                self.assertEqual(_decode_output(raw, "cp936"), name)
                self.assertEqual(codecs.code_page_encode(936, name, "strict")[0], raw)
                record = body("/MARKER.txt").encode("ascii").replace(b"MARKER", raw)
                candidates, _ = parse_body(self.listing(record, "cp936"))
                self.assertEqual(candidates[0]["original_path"], "/" + name + ".txt")

    @unittest.skipUnless(os.name == "nt", "Windows native code page mappings")
    def test_windows_native_decoder_rejects_lossy_and_truncated_sequences(self):
        for raw in (b"\x81", b"\x81\x30", b"\x81\x00", b"\xff\x81", b"\xff\x81\x30"):
            with self.subTest(raw=raw):
                with self.assertRaises(UnicodeDecodeError):
                    _decode_output(raw, "cp936")
                with self.assertRaisesRegex(RecoveryError, "refusing ambiguous names"):
                    self.listing(raw, "cp936")

    @unittest.skipUnless(os.name == "nt", "Windows native diagnostics")
    def test_windows_diagnostics_remain_failure_with_invalid_bytes(self):
        for exit_code in (0, 1):
            program = f"import sys; sys.stderr.buffer.write(b'\\x80\\x81'); sys.exit({exit_code})"
            with self.subTest(exit_code=exit_code), patch("recovery_core.tsk._output_encoding", return_value="cp936"):
                with self.assertRaises(RecoveryError) as caught:
                    run_bounded([sys.executable, "-B", "-c", program], io.BytesIO(), limit=0, timeout=10)
                self.assertIn("€\ufffd", str(caught.exception))
                self.assertIn("exited with 1" if exit_code else "reported a diagnostic", str(caught.exception))

    def test_non_windows_utf8_does_not_use_native_code_page_decoder(self):
        with patch("recovery_core.tsk.os.name", "posix"), \
                patch("recovery_core.tsk.codecs.code_page_decode", create=True,
                      side_effect=AssertionError("Native decoder used outside Windows")):
            name = "/中文-€-🚀.txt"
            self.assertEqual(_decode_output(name.encode("utf-8")), name)
            with self.assertRaises(UnicodeDecodeError):
                _decode_output(b"\xff")


if __name__ == "__main__":
    unittest.main()
