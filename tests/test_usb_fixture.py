"""USB fixture evidence and isolated guards; never query or access a device."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib

from tools import usb_fixture


def office_original(kind):
    """Independent tiny OPC packages, without importing the recovery parser."""
    if kind == "docx":
        part, root, namespace = "word/document.xml", "document", "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    else:
        part, root, namespace = "xl/workbook.xml", "workbook", "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                         f'<Override PartName="/{part}" ContentType="{mime}"/></Types>')
        archive.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                         f'Target="{part}"/></Relationships>')
        archive.writestr(part, f'<{root} xmlns="{namespace}"/>')
    return data.getvalue()


class UsbFixtureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_manifest_matches_every_independent_original(self):
        output = self.root / "originals"
        manifest = usb_fixture.prepare(output)
        self.assertEqual(manifest, json.loads((output / "reference.manifest.json").read_text(encoding="utf-8")))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(len(manifest["files"]), 8)
        paths = set()
        for record in manifest["files"]:
            name = record["original_path"]
            self.assertTrue(name.startswith("/Samples/"))
            self.assertNotIn("..", Path(name).parts)
            self.assertNotIn(name, paths)
            paths.add(name)
            payload = (output / name.lstrip("/")).read_bytes()
            self.assertEqual(record["size"], len(payload))
            self.assertEqual(record["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual((output / "Samples/empty.txt").read_bytes(), b"")
        self.assertEqual((output / "Samples/random-512KiB.bin").stat().st_size, 512 * 1024)
        self.assertIn("USB 删除恢复验收", (output / "Samples/中文说明.txt").read_text(encoding="utf-8"))
        self.assertEqual(len(list((output / "Samples/deleted-folder").iterdir())), 2)
        self.assertGreater((output / "Samples/长文本.txt").stat().st_size, 4096)

    def test_png_framing_crc_and_pixels_are_independently_valid(self):
        seed = bytes(range(64))
        image = usb_fixture.png(seed)
        self.assertEqual(image[:8], b"\x89PNG\r\n\x1a\n")
        at, chunks = 8, []
        while at < len(image):
            size, = struct.unpack_from(">I", image, at)
            kind, payload = image[at + 4:at + 8], image[at + 8:at + 8 + size]
            crc, = struct.unpack_from(">I", image, at + 8 + size)
            self.assertEqual(crc, zlib.crc32(kind + payload))
            chunks.append((kind, payload))
            at += 12 + size
        self.assertEqual(at, len(image))
        self.assertEqual([kind for kind, _ in chunks], [b"IHDR", b"IDAT", b"IEND"])
        self.assertEqual(struct.unpack(">IIBBBBB", chunks[0][1]), (64, 48, 8, 2, 0, 0, 0))
        pixels = zlib.decompress(chunks[1][1])
        self.assertEqual(len(pixels), 48 * (1 + 64 * 3))
        self.assertTrue(all(pixels[row * 193] == 0 for row in range(48)))

    def test_fat32_profile_keeps_short_name_unknown_and_hashes_large_independent_original(self):
        from tools.usb_recovery_validation import verify_originals
        output = self.root / 'fat32-originals'
        manifest = usb_fixture.prepare(output, fat32=True)
        self.assertEqual(manifest['fixture_profile'], 'fat32-deletion-v1')
        self.assertEqual(len(manifest['files']), 10)
        records = {item['original_path']: item for item in manifest['files']}
        self.assertEqual(records['/Samples/SHORT.TXT']['path_expectation'], 'unknown_short_initial')
        self.assertEqual(sum(item['path_expectation'] == 'unknown_short_initial' for item in records.values()), 1)
        self.assertEqual(records['/Samples/empty-file.txt']['size'], 0)
        self.assertIn('/Samples/photo-image.png', records)
        self.assertIn('/Samples/deleted-folder/inside-file.txt', records)
        self.assertEqual(len(list((output / 'Samples/deleted-folder').iterdir())), 2)
        large = records['/Samples/large-independent-64MiB.bin']
        self.assertEqual(large['size'], 64 * 1024 * 1024)
        plan = {'filesystem': 'FAT32', 'target_count': len(records), 'originals_directory': str(output),
                'reference_manifest': str(output / 'reference.manifest.json')}
        self.assertEqual(verify_originals(plan)['originals'], manifest['files'])
        with (output / 'Samples/large-independent-64MiB.bin').open('r+b') as stream:
            stream.seek(large['size'] - 1)
            old = stream.read(1)
            stream.seek(-1, 1)
            stream.write(bytes([old[0] ^ 255]))
        from recovery_core.common import RecoveryError
        with self.assertRaisesRegex(RecoveryError, 'differs'):
            verify_originals(plan)

    def test_fat32_profile_flag_rejects_non_booleans_without_creating_output(self):
        for index, value in enumerate((None, 0, 1, 'true')):
            output = self.root / str(index)
            with self.subTest(value=value), self.assertRaises(ValueError):
                usb_fixture.prepare(output, fat32=value)
            self.assertFalse(output.exists())

    def test_separate_runs_have_independent_random_content(self):
        first = usb_fixture.prepare(self.root / "first")
        second = usb_fixture.prepare(self.root / "second")
        before = {r["original_path"]: r["sha256"] for r in first["files"]}
        after = {r["original_path"]: r["sha256"] for r in second["files"]}
        self.assertEqual(before.keys(), after.keys())
        for name in before:
            with self.subTest(name=name):
                if name.endswith("/empty.txt"):
                    self.assertEqual(before[name], after[name])
                else:
                    self.assertNotEqual(before[name], after[name])

    def test_existing_output_and_missing_parent_are_rejected_without_overwrite(self):
        existing = self.root / "previous"
        existing.mkdir()
        marker = existing / "evidence.txt"
        marker.write_bytes(b"prior evidence")
        for path in (existing, marker, self.root / "missing" / "originals"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                usb_fixture.prepare(path)
        self.assertEqual(marker.read_bytes(), b"prior evidence")
        self.assertEqual(list(existing.iterdir()), [marker])
        self.assertFalse((self.root / "missing").exists())

    def test_office_originals_are_copied_exactly_and_not_modified(self):
        docx, xlsx = self.root / "source.docx", self.root / "source.xlsx"
        expected = {"docx": office_original("docx"), "xlsx": office_original("xlsx")}
        docx.write_bytes(expected["docx"])
        xlsx.write_bytes(expected["xlsx"])
        output = self.root / "originals"
        manifest = usb_fixture.prepare(output, docx=docx, xlsx=xlsx)
        self.assertEqual(len(manifest["files"]), 10)
        for kind, original in (("docx", docx), ("xlsx", xlsx)):
            self.assertEqual(original.read_bytes(), expected[kind])
            name = "/Samples/Office/独立文档." + kind
            record, = [r for r in manifest["files"] if r["original_path"] == name]
            self.assertEqual((output / name.lstrip("/")).read_bytes(), expected[kind])
            self.assertEqual(record["sha256"], hashlib.sha256(expected[kind]).hexdigest())

    def test_invalid_office_paths_and_sizes_leave_no_output(self):
        empty = self.root / "empty.docx"
        empty.write_bytes(b"")
        oversized = self.root / "oversized.docx"
        with oversized.open("wb") as stream:
            stream.truncate(64 * 1024 * 1024 + 1)
        for number, original in enumerate((self.root / "missing.docx", self.root, empty, oversized)):
            for kind in ("docx", "xlsx"):
                output = self.root / f"invalid-{number}-{kind}"
                with self.subTest(kind=kind, original=original), self.assertRaises(ValueError):
                    usb_fixture.prepare(output, **{kind: original})
                self.assertFalse(output.exists())

    def test_invalid_office_content_and_wrong_types_leave_no_output(self):
        for kind in ("docx", "xlsx"):
            wrong = "xlsx" if kind == "docx" else "docx"
            for number, data in enumerate((b"not an Office package", office_original(kind)[:-12], office_original(wrong))):
                original = self.root / f"invalid-{kind}-{number}"
                original.write_bytes(data)
                output = self.root / f"output-{kind}-{number}"
                with self.subTest(kind=kind, case=number), self.assertRaises(ValueError):
                    usb_fixture.prepare(output, **{kind: original})
                self.assertFalse(output.exists())
                self.assertEqual(original.read_bytes(), data)

    def test_office_symlink_is_rejected_without_reading_target(self):
        original = self.root / "source.docx"
        original.write_bytes(office_original("docx"))
        output = self.root / "originals"
        with patch.object(Path, "is_symlink", return_value=True), patch.object(Path, "read_bytes") as read, self.assertRaises(ValueError):
            usb_fixture.prepare(output, docx=original)
        read.assert_not_called()
        self.assertFalse(output.exists())


@unittest.skipUnless(os.name == "nt", "PowerShell AST guard execution")
class UsbPowerShellGuardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.script = Path(__file__).resolve().parents[1] / "tools/windows/Invoke-UsbRecoveryValidation.ps1"

    def run_guard(self, names, body):
        quote = lambda value: "'" + str(value).replace("'", "''") + "'"
        program = r"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile(SOURCE, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'USB script contains parse errors.' }
# Only selected functions are loaded. Never execute the script entry point.
foreach ($name in @(NAMES)) {
    $definitions = @($ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name}, $true))
    if ($definitions.Count -ne 1) { throw 'Expected one matching function.' }
    . ([ScriptBlock]::Create($definitions[0].Extent.Text))
}
# All device cmdlets fail closed unless a test explicitly supplies a mock.
function Get-Disk { throw 'Unexpected device discovery.' }
function Get-Partition { throw 'Unexpected partition discovery.' }
function Get-Volume { throw 'Unexpected volume discovery.' }
function Format-Volume { throw 'Device formatting is forbidden in tests.' }
function Write-VolumeCache { throw 'Device writes are forbidden in tests.' }
$testRoot = ROOT
BODY
""".replace("SOURCE", quote(self.script)).replace("NAMES", ",".join(map(quote, names))).replace("ROOT", quote(self.root)).replace("BODY", body)
        executable = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        encoded = base64.b64encode(program.encode("utf-16le")).decode("ascii")
        result = subprocess.run([str(executable), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                capture_output=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        return json.loads(result.stdout.decode("utf-8-sig"))

    def test_target_rejects_wrong_disk_partition_and_formatted_identity(self):
        result = self.run_guard(["Assert-UsbTarget"], r"""
$usbExpectedNumber=72; $SerialNumber='test-serial'; $UniqueId='test-id'; $FriendlyName='test-usb'
$DiskBytes=67108864; $PartitionOffset=1048576; $PartitionBytes=65011712; $DriveLetter='Z'
$FileSystem='NTFS'; $usbLabel='USB_test'; $usbRoot=$testRoot+'\'; $usbMarker='.owned'; $usbFixtureId='fixture-id'
function Reset-Mocks {
    $script:disk = [pscustomobject]@{Number=72; IsBoot=$false; IsSystem=$false; IsOffline=$false; IsReadOnly=$false;
        BusType='USB'; SerialNumber='test-serial'; UniqueId='test-id'; FriendlyName='test-usb'; Size=67108864; LogicalSectorSize=512}
    $script:part = [pscustomobject]@{DiskNumber=72; PartitionNumber=1; DriveLetter='Z'; Offset=1048576; Size=65011712; IsBoot=$false; IsSystem=$false}
    $script:parts=@($script:part)
    $script:via=@([pscustomobject]@{DiskNumber=72; PartitionNumber=1; DriveLetter='Z'; Offset=1048576; Size=65011712})
    $script:volume=[pscustomobject]@{FileSystem='NTFS'; FileSystemLabel='USB_test'; UniqueId='volume-id'}
}
function Get-Disk { param($Number) if ($Number -ne 72) { throw 'Wrong query.' }; $script:disk }
function Get-Partition { param($DiskNumber,$DriveLetter) if ($PSBoundParameters.ContainsKey('DriveLetter')) { $script:via } else { $script:parts } }
function Get-Volume { param([Parameter(ValueFromPipeline)]$InputObject) process { $script:volume } }
Reset-Mocks
$accepted=(Assert-UsbTarget -Formatted).UniqueId -eq 'volume-id'
$rejections=@()
foreach ($case in @('serial','id','name','size','sector','bus','boot','system','offline','readonly','partition-count','letter-disk','letter','offset','partition-size','partition-boot','partition-system','filesystem','label')) {
    Reset-Mocks
    switch ($case) {
        'serial' { $script:disk.SerialNumber='other' }
        'id' { $script:disk.UniqueId='other' }
        'name' { $script:disk.FriendlyName='other' }
        'size' { $script:disk.Size++ }
        'sector' { $script:disk.LogicalSectorSize=4096 }
        'bus' { $script:disk.BusType='NVMe' }
        'boot' { $script:disk.IsBoot=$true }
        'system' { $script:disk.IsSystem=$true }
        'offline' { $script:disk.IsOffline=$true }
        'readonly' { $script:disk.IsReadOnly=$true }
        'partition-count' { $script:parts=@($script:part,$script:part) }
        'letter-disk' { $script:via[0].DiskNumber=73 }
        'letter' { $script:part.DriveLetter='Y' }
        'offset' { $script:part.Offset++ }
        'partition-size' { $script:part.Size++ }
        'partition-boot' { $script:part.IsBoot=$true }
        'partition-system' { $script:part.IsSystem=$true }
        'filesystem' { $script:volume.FileSystem='exFAT' }
        'label' { $script:volume.FileSystemLabel='other' }
    }
    try { $null=Assert-UsbTarget -Formatted; $rejections+=$false } catch { $rejections+=$true }
}
Reset-Mocks
$markerRejected=$false
try { $null=Assert-UsbTarget -Formatted -Marker } catch { $markerRejected=$true }
[IO.File]::WriteAllText((Join-Path $testRoot $usbMarker),$usbFixtureId)
$markerAccepted=(Assert-UsbTarget -Formatted -Marker).UniqueId -eq 'volume-id'
[IO.File]::WriteAllText((Join-Path $testRoot $usbMarker),'different fixture')
$changedMarkerRejected=$false
try { $null=Assert-UsbTarget -Formatted -Marker } catch { $changedMarkerRejected=$true }
@{accepted=$accepted; rejected=$rejections; marker_rejected=$markerRejected; marker_accepted=$markerAccepted; changed_marker_rejected=$changedMarkerRejected} | ConvertTo-Json
""")
        self.assertTrue(result["accepted"])
        self.assertEqual(result["rejected"], [True] * 19)
        self.assertTrue(result["marker_rejected"])
        self.assertTrue(result["marker_accepted"])
        self.assertTrue(result["changed_marker_rejected"])

    def test_fat32_format_arguments_require_volume_guid_and_exact_safe_flags(self):
        result = self.run_guard(['Get-Fat32FormatArguments'], r"""
$usbLabel='USB01234567'
$DriveLetter='E'
$guid='\\?\Volume{12345678-1234-1234-1234-123456789abc}\'
$arguments=@(Get-Fat32FormatArguments ([pscustomobject]@{UniqueId=$guid;DriveLetter='E'}))
$rejected=@()
foreach ($bad in @('E:','\\.\E:','\\.\PhysicalDrive7',($guid+' /P:1'),'')) {
    try { $null=Get-Fat32FormatArguments ([pscustomobject]@{UniqueId=$bad}); $rejected+=$false } catch { $rejected+=$true }
}
$usbLabel='USB /P:1'
$labelRejected=$false
try { $null=Get-Fat32FormatArguments ([pscustomobject]@{UniqueId=$guid}) } catch { $labelRejected=$true }
$usbLabel='USB01234567'
$letterRejected=@()
foreach ($bad in @('C','D','F','E:','E /P:1','')) {
    try { $null=Get-Fat32FormatArguments ([pscustomobject]@{UniqueId=$guid;DriveLetter=$bad}); $letterRejected+=$false } catch { $letterRejected+=$true }
}
$DriveLetter='C'
try { $null=Get-Fat32FormatArguments ([pscustomobject]@{UniqueId=$guid;DriveLetter='C'}); $letterRejected+=$false } catch { $letterRejected+=$true }
@{arguments=$arguments; rejected=$rejected; label_rejected=$labelRejected; letter_rejected=$letterRejected} | ConvertTo-Json
""")
        self.assertEqual(result['arguments'], ['E:', '/FS:FAT32', '/Q', '/A:32K', '/V:USB01234567', '/Y'])
        self.assertEqual(result['rejected'], [True] * 5)
        self.assertTrue(result['label_rejected'])
        self.assertEqual(result['letter_rejected'], [True] * 7)

    def test_host_path_requires_distinct_unambiguous_disk(self):
        result = self.run_guard(["Assert-HostPath"], r"""
$usbExpectedNumber=72
$script:rows=@([pscustomobject]@{DiskNumber=73})
function Get-Partition { param($DriveLetter) $script:rows }
$accepted=(Assert-HostPath $testRoot -Directory) -eq $testRoot
$file=Join-Path $testRoot 'host-original.txt'
[IO.File]::WriteAllText($file,'independent original')
$fileAccepted=(Assert-HostPath $file) -eq $file
$rejected=@()
foreach ($case in @('same','missing','ambiguous')) {
    $script:rows=switch ($case) {
        'same' { @([pscustomobject]@{DiskNumber=72}) }
        'missing' { @() }
        'ambiguous' { @([pscustomobject]@{DiskNumber=73},[pscustomobject]@{DiskNumber=74}) }
    }
    try { $null=Assert-HostPath $testRoot -Directory; $rejected+=$false } catch { $rejected+=$true }
}
$script:rows=@([pscustomobject]@{DiskNumber=73})
function Get-Item { param($LiteralPath,[switch]$Force) [pscustomobject]@{PSIsContainer=$true; Attributes=[IO.FileAttributes]::ReparsePoint} }
$reparseRejected=$false
try { $null=Assert-HostPath $testRoot -Directory } catch { $reparseRejected=$_.Exception.Message -like '*Reparse points*' }
@{accepted=$accepted; file_accepted=$fileAccepted; rejected=$rejected; reparse_rejected=$reparseRejected} | ConvertTo-Json
""")
        self.assertTrue(result["accepted"])
        self.assertTrue(result["file_accepted"])
        self.assertEqual(result["rejected"], [True] * 3)
        self.assertTrue(result["reparse_rejected"])

    def test_sample_path_rejects_escape_and_reparse_points(self):
        result = self.run_guard(["Get-SamplePath"], r"""
$usbRoot=$testRoot+'\'
$sample=Join-Path $testRoot 'Samples\deleted-folder'
$null=[IO.Directory]::CreateDirectory($sample)
$accepted=(Get-SamplePath '/Samples/deleted-folder/a.txt') -eq (Join-Path $sample 'a.txt')
$rejected=@()
foreach ($path in @('/Outside/a.txt','/Samples/../a.txt','/Samples/./a.txt','/Samples/a\b.txt','/Samples/a:b.txt','/Samples/../../escape.txt')) {
    try { $null=Get-SamplePath $path; $rejected+=$false } catch { $rejected+=$true }
}
# Emulate an existing reparse ancestor; no junction or device is created.
function Test-Path { param($LiteralPath) $true }
function Get-Item { param($LiteralPath,[switch]$Force) [pscustomobject]@{Attributes=[IO.FileAttributes]::ReparsePoint} }
$reparseRejected=$false
try { $null=Get-SamplePath '/Samples/deleted-folder/a.txt' } catch { $reparseRejected=$_.Exception.Message -like '*reparse point*' }
@{accepted=$accepted; rejected=$rejected; reparse_rejected=$reparseRejected} | ConvertTo-Json
""")
        self.assertTrue(result["accepted"])
        self.assertEqual(result["rejected"], [True] * 6)
        self.assertTrue(result["reparse_rejected"])

    def test_format_help_is_locale_independent_and_query_failure_stops(self):
        result = self.run_guard([], r"""
$blocks=@($ast.FindAll({param($n)
    $n -is [Management.Automation.Language.IfStatementAst] -and
    $n.Extent.Text.StartsWith("if (`$FileSystem -eq 'FAT32')") -and
    $n.Extent.Text.Contains("'format-help.log'")
},$true))
if ($blocks.Count -ne 1) { throw 'Expected one read-only format-help block.' }
$FileSystem='FAT32'
$usbRun=$testRoot
$usbUtf8=New-Object Text.UTF8Encoding($false)
function Join-Path {
    param($Path,$ChildPath)
    if ($ChildPath -eq 'System32\format.com') { return 'Test-FormatHelp' }
    return [IO.Path]::Combine($Path,$ChildPath)
}
function Test-Path { param($LiteralPath,$PathType) return $LiteralPath -eq 'Test-FormatHelp' }
function Test-FormatHelp {
    param($Flag)
    if ($Flag -ne '/?') { throw 'Only help queries are allowed.' }
    $global:LASTEXITCODE=$global:helpCode
    return $global:helpText
}
$accepted=@()
foreach ($text in @('/Y No prompt',('/'+[char]0x662f+' localized no-prompt help'))) {
    $global:helpText=$text
    $global:helpCode=0
    . ([ScriptBlock]::Create($blocks[0].Extent.Text))
    $accepted+=([IO.File]::ReadAllText([IO.Path]::Combine($usbRun,'format-help.log')) -match [regex]::Escape($text))
}
$global:helpCode=1
$rejected=$false
try { . ([ScriptBlock]::Create($blocks[0].Extent.Text)) } catch { $rejected=$_.Exception.Message -like '*Could not query*' }
@{accepted=$accepted; query_failure_rejected=$rejected} | ConvertTo-Json
""")
        self.assertEqual(result["accepted"], [True, True])
        self.assertTrue(result["query_failure_rejected"])

    def test_preflight_and_admin_gates_precede_mutation_and_format_uses_checked_volume(self):
        result = self.run_guard([], r"""
$commands=@($ast.FindAll({param($n) $n -is [Management.Automation.Language.CommandAst]},$true))
$format=@($commands | Where-Object { $_.GetCommandName() -eq 'Format-Volume' })
$deletes=@($commands | Where-Object { $_.GetCommandName() -eq 'Remove-Item' })
$text=$ast.Extent.Text
$preflight=$text.IndexOf('if (-not $FormatAndTest)')
$admin=$text.IndexOf('$principal.IsInRole')
$firstWrite=$text.IndexOf('$null = New-Item')
$labelAssignments=@($ast.FindAll({param($n)
    $n -is [Management.Automation.Language.AssignmentStatementAst] -and
    $n.Left -is [Management.Automation.Language.VariableExpressionAst] -and
    $n.Left.VariablePath.UserPath -eq 'usbLabel'
},$true))
if ($labelAssignments.Count -ne 1) { throw 'Expected one USB label assignment.' }
$usbFixtureId='0123456789abcdef0123456789abcdef'
. ([ScriptBlock]::Create($labelAssignments[0].Extent.Text))
@{format_count=$format.Count; format_text=$format[0].Parent.Extent.Text;
    delete_count=$deletes.Count; delete_text=$deletes[0].Extent.Text;
    label=$usbLabel; fixture_id=$usbFixtureId;
    ordered=($preflight -gt 0 -and $admin -gt $preflight -and $firstWrite -gt $admin);
    format_guard=($text.IndexOf('$targetVolume = Assert-UsbTarget') -lt $format[0].Extent.StartOffset)} | ConvertTo-Json
""")
        self.assertEqual(result["format_count"], 1)
        self.assertIn("$targetVolume | Format-Volume", result["format_text"])
        self.assertEqual(result["delete_count"], 1)
        self.assertIn("-LiteralPath $deletedDirectory -Recurse", result["delete_text"])
        self.assertEqual(len(result["label"]), 11)
        self.assertRegex(result["label"], r"^USB[0-9a-f]{8}$")
        self.assertEqual(result["label"], "USB01234567")
        self.assertEqual(result["fixture_id"], "0123456789abcdef0123456789abcdef")
        self.assertTrue(result["ordered"])
        self.assertTrue(result["format_guard"])


if __name__ == "__main__":
    unittest.main()
