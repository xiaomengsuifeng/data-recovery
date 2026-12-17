"""Failure evidence for the optional second JPEG export in the Rust risk check."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from check_rust_jpeg_risks import recover_with_consent


class ConsentDiagnostics(unittest.TestCase):
    def test_success_only_passes_consent_to_this_export(self):
        with tempfile.TemporaryDirectory() as folder, patch("subprocess.run") as run:
            target = Path(folder)
            dest = recover_with_consent("recovery", target)
            self.assertEqual(dest, target / "consented")
            self.assertEqual(run.call_args.args[0], [
                "recovery", "recover", str(target / "scan"), "--destination", str(dest),
                "--allow-unverified-progressive",
            ])
            self.assertTrue(run.call_args.kwargs["check"])
            self.assertFalse((target / "failed.json").exists())

    def test_failures_preserve_output_and_propagate(self):
        for error, code, out, err in [
            (subprocess.CalledProcessError(2, "recover", b"out", b"bad\xff"), 2, "out", "bad\ufffd"),
            (subprocess.TimeoutExpired("recover", 1, stderr=b"partial"), None, "", "partial"),
            (FileNotFoundError("no engine"), None, "", ""),
        ]:
            with self.subTest(error=error), tempfile.TemporaryDirectory() as folder:
                target = Path(folder)
                with patch("subprocess.run", side_effect=error), self.assertRaises(type(error)):
                    recover_with_consent("recovery", target)
                row, = json.loads((target / "failed.json").read_text(encoding="utf-8"))
                self.assertEqual(row["argv"][-1], "--allow-unverified-progressive")
                self.assertEqual(row["error"], str(error))
                self.assertEqual((row["code"], row["stdout"], row["stderr"]), (code, out, err))
