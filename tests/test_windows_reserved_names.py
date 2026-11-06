import hashlib
import unittest

import test_core
from recovery_core.common import read_json
from recovery_core.service import recover, safe_relative_path, scan
from test_core import FakeBackend, body


class WindowsReservedNameTests(unittest.TestCase):
    def test_device_names_with_case_extensions_spaces_and_superscript_digits(self):
        devices = ("CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                   *(f"{port}{digit}" for port in ("COM", "LPT") for digit in "123456789¹²³"))
        for device in devices:
            for name in (device, device.lower(), device.title(), device + ".txt",
                         device + ".one.two", device + " .txt", device + "  .txt",
                         device + " ", device + ".", device + " . "):
                with self.subTest(name=name):
                    expected = name.rstrip(". ") + "_" if name.endswith((".", " ")) else name
                    self.assertEqual(safe_relative_path(name).as_posix(), "_" + expected)

    def test_every_path_component_is_protected(self):
        expected = "_CONIN$/_COM¹ .log/_Lpt³/_NUL.txt"
        for name in ("/CONIN$/COM¹ .log/Lpt³/NUL.txt",
                     "C:\\CONIN$\\COM¹ .log\\Lpt³\\NUL.txt"):
            with self.subTest(name=name):
                self.assertEqual(safe_relative_path(name).as_posix(), expected)

    def test_similar_ordinary_names_remain_unchanged(self):
        for name in ("CONIN", "CONOUT", "CONIN$x", "_CONOUT$", "CONsole.txt",
                     "COM0", "COM10", "COM⁴", "COM1x", "LPT0", "LPT10", "LPT⁴",
                     "report.CONOUT$", "some COM1.txt", "文档/普通文件.txt", "a/b.txt"):
            with self.subTest(name=name):
                self.assertEqual(safe_relative_path(name).as_posix(), name)

    def test_existing_traversal_and_character_encoding_stays_intact(self):
        for name, expected in (("", "unnamed"), ("/", "unnamed"),
                               ("../CONOUT$/a?.txt", "%2E%2E/_CONOUT$/a%3F.txt"),
                               ("./COM¹.txt", "%2E/_COM¹.txt"),
                               ("NUL:.txt", "NUL%3A.txt"),
                               ("NUL\t.txt", "NUL%09.txt")):
            with self.subTest(name=name):
                self.assertEqual(safe_relative_path(name).as_posix(), expected)

    def test_recovery_exports_safe_files_and_handles_escaped_name_collisions(self):
        names = ("/CONOUT$", "/CONIN$/note.txt", "/COM¹.txt", "/LPT² .log",
                 "/NUL .txt", "/_CONOUT$", "/conout$", "/CONIN$/NUL.txt")
        expected = ("_CONOUT$", "_CONIN$/note.txt", "_COM¹.txt", "_LPT² .log",
                    "_NUL .txt", "_CONOUT$", "_conout$", "_CONIN$/_NUL.txt")
        # Keep the regression safe even before the fix: never pass an actual
        # device name to filesystem I/O if the path encoding is still broken.
        for name, encoded in zip(names, expected):
            self.assertEqual(safe_relative_path(name).as_posix(), encoded)
        fixture = test_core.ServiceTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        payloads = {f"{65 + i}-128-1": f"{i:05d}".encode() for i in range(len(names))}
        backend = FakeBackend("".join(body(name, inode) for name, inode in zip(names, payloads)), payloads)
        before = fixture.image.read_bytes()
        scan(fixture.image, fixture.session, backend=backend)
        result = recover(fixture.session, fixture.destination, backend=backend)
        self.assertEqual(result["exported_unverified_count"], len(names), result["results"])
        self.assertEqual(result["failed_count"], 0)
        self.assertEqual(result["partial_count"], 0)
        paths = [row["saved_path"] for row in result["results"]]
        self.assertEqual(len({path.casefold() for path in paths}), len(names))
        for row, data in zip(result["results"], payloads.values()):
            target = fixture.destination / row["saved_path"]
            self.assertTrue(target.resolve().is_relative_to(fixture.destination.resolve()))
            self.assertEqual(target.read_bytes(), data)
            self.assertEqual(row["sha256"], hashlib.sha256(data).hexdigest())
        self.assertTrue(paths[5].startswith("files/_CONOUT$__"))
        self.assertTrue(paths[6].startswith("files/_conout$__"))
        self.assertEqual(read_json(fixture.destination / "recovery.json"), result)
        self.assertEqual(fixture.image.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
