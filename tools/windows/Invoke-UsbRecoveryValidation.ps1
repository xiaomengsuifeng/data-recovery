#Requires -Version 5.1
<#
.SYNOPSIS
Validate direct deletion recovery on an explicitly authorized, disposable USB volume.
.DESCRIPTION
Default mode is read-only preflight. -FormatAndTest permanently erases the selected
partition, writes generated samples, deletes only those samples, and runs recovery.
The disk and existing single partition must match every supplied identity field.
No repartitioning, disk repair, TRIM setting changes, or other disks are allowed.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidateRange(0,1024)][int]$DiskNumber,
    [Parameter(Mandatory=$true)][string]$SerialNumber,
    [Parameter(Mandatory=$true)][string]$UniqueId,
    [Parameter(Mandatory=$true)][string]$FriendlyName,
    [Parameter(Mandatory=$true)][long]$DiskBytes,
    [Parameter(Mandatory=$true)][long]$PartitionOffset,
    [Parameter(Mandatory=$true)][long]$PartitionBytes,
    [Parameter(Mandatory=$true)][ValidatePattern('^[D-Z]$')][string]$DriveLetter,
    [Parameter(Mandatory=$true)][ValidateSet('NTFS','exFAT','FAT32')][string]$FileSystem,
    [Parameter(Mandatory=$true)][string]$OutputParent,
    [Parameter(Mandatory=$true)][string]$Python,
    [Parameter(Mandatory=$true)][string]$TskBin,
    [string]$DocxOriginal,
    [string]$XlsxOriginal,
    [switch]$FormatAndTest
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$usbUtf8 = New-Object Text.UTF8Encoding($false)
$usbRoot = $DriveLetter + ':\'
$usbRun = $null
$usbFixtureId = [Guid]::NewGuid().ToString('N')
$usbMarker = '.recovery-usb-' + $usbFixtureId
# exFAT volume labels permit at most 11 UTF-16 code units.
$usbLabel = 'USB' + $usbFixtureId.Substring(0,8)
$usbExpectedNumber = $DiskNumber

function Assert-HostPath([string]$Path, [switch]$Directory) {
    $resolved = (Resolve-Path -LiteralPath $Path).ProviderPath
    if ($resolved -notmatch '^[A-Za-z]:\\' -or $resolved -match '["\r\n]') { throw 'Host paths must be local, with no quotes or newlines.' }
    $item = Get-Item -LiteralPath $resolved -Force
    if ($Directory -and -not $item.PSIsContainer) { throw 'Expected a host directory.' }
    $node = $item
    while ($null -ne $node) {
        if ($node.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Reparse points are not allowed in host paths.' }
        $node = if ($node -is [IO.DirectoryInfo]) { $node.Parent } else { $node.Directory }
    }
    $hostParts = @(Get-Partition -DriveLetter $resolved.Substring(0,1))
    if ($hostParts.Count -ne 1 -or $hostParts[0].DiskNumber -eq $usbExpectedNumber) { throw 'Tools, originals and output must be on a different physical disk.' }
    return $resolved
}

function Assert-UsbTarget([switch]$Formatted, [switch]$Marker) {
    $disk = Get-Disk -Number $usbExpectedNumber
    if ($disk.IsBoot -or $disk.IsSystem -or $disk.IsOffline -or $disk.IsReadOnly -or
        [string]$disk.BusType -ne 'USB' -or [string]$disk.SerialNumber -ne $SerialNumber -or
        [string]$disk.UniqueId -ne $UniqueId -or [string]$disk.FriendlyName -ne $FriendlyName -or
        [long]$disk.Size -ne $DiskBytes -or [int]$disk.LogicalSectorSize -ne 512) {
        throw 'USB disk identity or state does not match the authorized disposable device.'
    }
    $parts = @(Get-Partition -DiskNumber $usbExpectedNumber)
    $viaLetter = @(Get-Partition -DriveLetter $DriveLetter)
    if ($parts.Count -ne 1 -or $viaLetter.Count -ne 1 -or $viaLetter[0].DiskNumber -ne $usbExpectedNumber -or
        $parts[0].DriveLetter -ne $DriveLetter -or [long]$parts[0].Offset -ne $PartitionOffset -or
        [long]$parts[0].Size -ne $PartitionBytes -or $parts[0].IsBoot -or $parts[0].IsSystem) {
        throw 'USB partition mapping differs from the explicitly authorized existing partition.'
    }
    $volume = $parts[0] | Get-Volume
    if ($Formatted -and ($volume.FileSystem -ne $FileSystem -or $volume.FileSystemLabel -ne $usbLabel)) { throw 'Formatted USB identity differs.' }
    if ($Marker) {
        $markerPath = Join-Path $usbRoot $usbMarker
        if (-not [IO.File]::Exists($markerPath) -or [IO.File]::ReadAllText($markerPath) -ne $usbFixtureId) { throw 'USB ownership marker differs.' }
    }
    return $volume
}

function Save-UsbJson([string]$Name, $Value) {
    [IO.File]::WriteAllText((Join-Path $usbRun $Name), ($Value | ConvertTo-Json -Depth 16), $usbUtf8)
}

function Get-Fat32FormatArguments($Volume) {
    $volumeGuid = [string]$Volume.UniqueId
    if ($volumeGuid -notmatch '^\\\\\?\\Volume\{[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\}\\$') {
        throw 'FAT32 format requires the checked volume GUID.'
    }
    if ($usbLabel -notmatch '^USB[0-9a-f]{8}$') { throw 'Invalid FAT32 fixture label.' }
    if ($DriveLetter -notmatch '^[D-Z]$' -or [string]$Volume.DriveLetter -ne $DriveLetter) {
        throw 'FAT32 format drive letter differs from the checked volume.'
    }
    # format.com on some Windows builds rejects a volume GUID argument.
    # Use its documented drive syntax, with the GUID and entire disk/partition
    # mapping checked again immediately before launching the command.
    return @(($DriveLetter + ':'), '/FS:FAT32', '/Q', '/A:32K', ('/V:' + $usbLabel), '/Y')
}

function Invoke-UsbPython([string]$Name, [string[]]$Arguments) {
    $previous = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $Python @Arguments 2>&1 | ForEach-Object { $_.ToString() } | Out-File -LiteralPath (Join-Path $usbRun ($Name + '.log')) -Encoding UTF8
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $previous }
    if ($code -ne 0) { throw "Python step $Name failed with exit $code; see its log." }
}

function Get-SamplePath([string]$Relative) {
    if (-not $Relative.StartsWith('/Samples/') -or $Relative.Contains('\') -or $Relative.Contains(':') -or
        @($Relative.Split('/') | Where-Object { $_ -eq '..' -or $_ -eq '.' }).Count) { throw 'Invalid generated sample path.' }
    $full = [IO.Path]::GetFullPath((Join-Path $usbRoot $Relative.TrimStart('/').Replace('/', '\')))
    if (-not $full.StartsWith((Join-Path $usbRoot 'Samples\'), [StringComparison]::OrdinalIgnoreCase)) { throw 'Sample escaped the authorized USB directory.' }
    $node = Split-Path -Parent $full
    while ($node -and $node.Length -ge $usbRoot.Length) {
        if (Test-Path -LiteralPath $node) {
            if ((Get-Item -LiteralPath $node -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Sample path contains a reparse point.' }
        }
        if ($node.TrimEnd('\') -eq $usbRoot.TrimEnd('\')) { break }
        $node = Split-Path -Parent $node
    }
    if (Test-Path -LiteralPath $full) {
        if ((Get-Item -LiteralPath $full -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Sample is a reparse point.' }
    }
    return $full
}

function Other-DiskLayout {
    $disks = @(Get-Disk | Where-Object Number -ne $usbExpectedNumber | Sort-Object Number | Select-Object Number,UniqueId,Size,PartitionStyle,IsBoot,IsSystem)
    $parts = @(Get-Partition | Where-Object DiskNumber -ne $usbExpectedNumber | Sort-Object DiskNumber,PartitionNumber | Select-Object DiskNumber,PartitionNumber,Offset,Size,DriveLetter)
    return (@{disks=$disks; partitions=$parts} | ConvertTo-Json -Depth 6 -Compress)
}

$null = Assert-UsbTarget
$OutputParent = Assert-HostPath $OutputParent -Directory
$Python = Assert-HostPath $Python
$TskBin = Assert-HostPath $TskBin -Directory
$usbRepo = Assert-HostPath (Join-Path $PSScriptRoot '..\..') -Directory
$usbGenerator = Assert-HostPath (Join-Path $usbRepo 'tools\usb_fixture.py')
$usbHelper = Assert-HostPath (Join-Path $usbRepo 'tools\usb_recovery_validation.py')
if ($DocxOriginal) { $DocxOriginal = Assert-HostPath $DocxOriginal }
if ($XlsxOriginal) { $XlsxOriginal = Assert-HostPath $XlsxOriginal }
if ($FileSystem -eq 'FAT32' -and (-not $DocxOriginal -or -not $XlsxOriginal)) {
    throw 'FAT32 acceptance requires independent DOCX and XLSX originals.'
}
$preflight = [ordered]@{disk_number=$usbExpectedNumber; serial_number=$SerialNumber; unique_id=$UniqueId; friendly_name=$FriendlyName;
    disk_bytes=$DiskBytes; partition_offset=$PartitionOffset; partition_bytes=$PartitionBytes; mount=$usbRoot; requested_filesystem=$FileSystem}
if (-not $FormatAndTest) { $preflight | ConvertTo-Json -Depth 4; exit 0 }
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw '-FormatAndTest requires administrator authorization.' }
foreach ($command in @('Format-Volume','Write-VolumeCache')) { $null = Get-Command $command -ErrorAction Stop }
$usbRun = Join-Path $OutputParent ('usb-' + $FileSystem.ToLowerInvariant() + '-' + $usbFixtureId)
$null = New-Item -ItemType Directory -Path $usbRun
$otherBefore = Other-DiskLayout
$workflow = [ordered]@{schema_version=1; status='failed'; scope='physical_usb_direct_deletion'; filesystem=$FileSystem;
    target=$preflight; format_started=$false; format_completed=$false; samples_deleted=$false; exit_code=1; material=(Join-Path $usbRun 'material')}
Save-UsbJson 'preflight.json' $preflight
try {
    Invoke-UsbPython 'doctor' @('-B','-m','recovery_core','doctor','--tsk-bin',$TskBin)
    Invoke-UsbPython 'qt-import' @('-B','-c','from PySide6.QtWidgets import QApplication')
    $originals = Join-Path $usbRun 'originals'
    $generateArgs = @('-X','utf8','-B',$usbGenerator,'--output',$originals)
    if ($DocxOriginal) { $generateArgs += @('--docx',$DocxOriginal) }
    if ($XlsxOriginal) { $generateArgs += @('--xlsx',$XlsxOriginal) }
    if ($FileSystem -eq 'FAT32') { $generateArgs += '--fat32' }
    Invoke-UsbPython 'generate' $generateArgs
    $reference = Join-Path $originals 'reference.manifest.json'
    $manifest = Get-Content -LiteralPath $reference -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.schema_version -ne 1 -or @($manifest.files).Count -lt 8) { throw 'Original manifest invalid.' }
    foreach ($entry in $manifest.files) { $null = Get-SamplePath $entry.original_path }
    $sampleBytes = ($manifest.files | Measure-Object -Property size -Sum).Sum
    if ($sampleBytes + 32MB -gt $PartitionBytes) { throw 'The existing partition cannot hold the independent fixture and its safety margin.' }
    if ($FileSystem -eq 'FAT32') {
        $usbFormat = Join-Path $env:SystemRoot 'System32\format.com'
        if (-not (Test-Path -LiteralPath $usbFormat -PathType Leaf)) { throw 'Windows format.com is unavailable.' }
        $formatHelp = & $usbFormat /? 2>&1 | Out-String
        $formatHelpCode = $LASTEXITCODE
        # Localized Windows help translates switch names (for example /Y).
        # Keep diagnostics, but let the actual command parser accept or reject
        # the fixed arguments; a nonzero formatting exit always stops the run.
        [IO.File]::WriteAllText((Join-Path $usbRun 'format-help.log'), $formatHelp, $usbUtf8)
        if ($formatHelpCode -ne 0) { throw 'Could not query the Windows format command.' }
    }
    $targetVolume = Assert-UsbTarget
    $workflow.format_started = $true
    Save-UsbJson 'workflow.json' $workflow
    if ($FileSystem -eq 'FAT32') {
        $formatArgs = Get-Fat32FormatArguments $targetVolume
        $formatGuid = [string]$targetVolume.UniqueId
        $targetVolume = Assert-UsbTarget
        if ([string]$targetVolume.UniqueId -ne $formatGuid -or
            [string]$targetVolume.DriveLetter -ne $DriveLetter) { throw 'FAT32 volume mapping changed before formatting.' }
        $previous = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            & $usbFormat @formatArgs 2>&1 | ForEach-Object { $_.ToString() } | Out-File -LiteralPath (Join-Path $usbRun 'format.log') -Encoding UTF8
            $formatCode = $LASTEXITCODE
        } finally { $ErrorActionPreference = $previous }
        $workflow.format_exit_code = $formatCode
        Save-UsbJson 'workflow.json' $workflow
        if ($formatCode -ne 0) { throw "FAT32 format failed with exit $formatCode; see format.log. No retry or partition changes were made." }
    } else {
        $null = $targetVolume | Format-Volume -FileSystem $FileSystem -NewFileSystemLabel $usbLabel -Force -Confirm:$false
    }
    $workflow.format_completed = $true
    Save-UsbJson 'workflow.json' $workflow
    $null = Assert-UsbTarget -Formatted
    [IO.File]::WriteAllText((Join-Path $usbRoot $usbMarker), $usbFixtureId, $usbUtf8)
    foreach ($entry in $manifest.files) {
        $null = Assert-UsbTarget -Formatted -Marker
        $dest = Get-SamplePath $entry.original_path
        $source = Join-Path $originals $entry.original_path.TrimStart('/').Replace('/', '\')
        if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash.ToLowerInvariant() -ne $entry.sha256) { throw 'Independent original changed.' }
        $null = [IO.Directory]::CreateDirectory((Split-Path -Parent $dest))
        [IO.File]::Copy($source, $dest, $false)
        $stream = [IO.File]::Open($dest, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::Read)
        try { $stream.Flush($true) } finally { $stream.Dispose() }
        if ((Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash.ToLowerInvariant() -ne $entry.sha256) { throw 'Written sample differs from its original.' }
    }
    $flushVolume = Assert-UsbTarget -Formatted -Marker
    $flushVolume | Write-VolumeCache
    $deletedDirectory = Get-SamplePath '/Samples/deleted-folder'
    foreach ($entry in $manifest.files) {
        if ($entry.original_path.StartsWith('/Samples/deleted-folder/')) { continue }
        $null = Assert-UsbTarget -Formatted -Marker
        $dest = Get-SamplePath $entry.original_path
        [IO.File]::Delete($dest)
    }
    $null = Assert-UsbTarget -Formatted -Marker
    $deletedDirectory = Get-SamplePath '/Samples/deleted-folder'
    $expectedFolder = [IO.Path]::GetFullPath((Join-Path $usbRoot 'Samples\deleted-folder'))
    if ([IO.Path]::GetFullPath($deletedDirectory) -ne $expectedFolder) { throw 'Unexpected recursive delete target.' }
    $children = @(Get-ChildItem -LiteralPath $deletedDirectory -Recurse -Force)
    if (@($children | Where-Object { $_.PSIsContainer -or $_.Attributes -band [IO.FileAttributes]::ReparsePoint }).Count -or $children.Count -ne 2) { throw 'Unexpected content in owned deleted-folder.' }
    $expectedChildren = @($manifest.files | Where-Object { $_.original_path.StartsWith('/Samples/deleted-folder/') } | ForEach-Object { Get-SamplePath $_.original_path })
    if (@($children | Where-Object { $_.FullName -notin $expectedChildren }).Count) { throw 'Unowned file in deleted-folder.' }
    Remove-Item -LiteralPath $deletedDirectory -Recurse -Force
    $flushVolume = Assert-UsbTarget -Formatted -Marker
    $flushVolume | Write-VolumeCache
    foreach ($entry in $manifest.files) { if (Test-Path -LiteralPath (Get-SamplePath $entry.original_path)) { throw 'Sample deletion was not completed.' } }
    $workflow.samples_deleted = $true
    $volume = Assert-UsbTarget -Formatted -Marker
    $sourceIdentity = @{kind='windows_volume'; mount=$usbRoot; path=('\\.\' + $DriveLetter + ':'); guid=[string]$volume.UniqueId;
        size=$PartitionBytes; disk_numbers=@($usbExpectedNumber); disk_ids=@($UniqueId); sector_size=512; system=$false; label=[string]$volume.FileSystemLabel; filesystem=$FileSystem}
    $plan = @{schema_version=1; kind='physical_usb_fixture'; fixture_id=$usbFixtureId; filesystem=$FileSystem; source=$sourceIdentity;
        marker=$usbMarker; reference_manifest=$reference; originals_directory=$originals; target_count=@($manifest.files).Count;
        disk_guard=@{number=$usbExpectedNumber; friendly_name=$FriendlyName; serial_number=$SerialNumber; unique_id=$UniqueId; size=$DiskBytes; sector_size=512; bus_type='USB'}}
    Save-UsbJson 'plan.json' $plan
    Save-UsbJson 'workflow.json' $workflow
    $env:QT_QPA_PLATFORM = 'windows'
    Invoke-UsbPython 'acceptance' @('-X','utf8','-B',$usbHelper,'--plan',(Join-Path $usbRun 'plan.json'),'--output',$workflow.material,'--tsk-bin',$TskBin)
    $null = Assert-UsbTarget -Formatted -Marker
    $workflow.status = 'passed'
    $workflow.exit_code = 0
} catch {
    $workflow.error = $_.Exception.Message
} finally {
    try {
        $workflow.other_disk_layouts_unchanged = (Other-DiskLayout) -eq $otherBefore
        if (-not $workflow.other_disk_layouts_unchanged) { $workflow.status='failed'; $workflow.exit_code=1 }
    } catch { $workflow.layout_check_error=$_.Exception.Message; $workflow.status='failed'; $workflow.exit_code=1 }
    Save-UsbJson 'workflow.json' $workflow
}
Write-Output ($workflow | ConvertTo-Json -Depth 8)
exit $workflow.exit_code
