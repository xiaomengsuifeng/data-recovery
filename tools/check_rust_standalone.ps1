# R8 file-only retest. Requires 64-bit Windows PowerShell 5.1 or PowerShell 7.
# Run from the extracted directory. Output must be a NEW sibling directory.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$Output,[switch]$LocalIsolation)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$exe = Join-Path $root 'recovery.exe'
$utf8 = [Text.UTF8Encoding]::new($false)
function Assert-R8Result($Ok,[string]$Message) {
    if (!$Ok) { throw $Message }
}
function Read-R8Json([string]$File) {
    [IO.File]::ReadAllText($File,$utf8) | ConvertFrom-Json
}
function Get-R8Digest([string]$File) {
    (Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash.ToLowerInvariant()
}
function Assert-R8Inputs {
    $items = Read-R8Json "$root\sha256.json"
    $actual = @(Get-ChildItem -LiteralPath $root -Recurse -File -Force)
    Assert-R8Result ($actual.Count -eq ($items.Count+1)) 'Unexpected files in the test kit'
    foreach ($item in $items) {
        $path = [IO.Path]::GetFullPath("$root\$($item.name)")
        Assert-R8Result ($path.StartsWith("$root\",[StringComparison]::OrdinalIgnoreCase) -and
            (Get-R8Digest $path) -eq $item.sha256) "Input hash mismatch $($item.name)"
    }
}
function New-R8Process([string[]]$Arguments) {
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $exe
    $info.WorkingDirectory = $work
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.RedirectStandardInput = $true
    $info.StandardOutputEncoding = $utf8
    $info.StandardErrorEncoding = $utf8
    $info.Arguments = ($Arguments | ForEach-Object {
        Assert-R8Result ($_ -notmatch '["\r\n]') 'Malformed argument'
        '"' + $_ + '"'
    }) -join ' '
    $info.EnvironmentVariables.Clear()
    foreach ($name in 'SYSTEMROOT','WINDIR','SYSTEMDRIVE','COMSPEC','NUMBER_OF_PROCESSORS','PROCESSOR_ARCHITECTURE') {
        $info.EnvironmentVariables[$name] = [Environment]::GetEnvironmentVariable($name)
    }
    $info.EnvironmentVariables['PATH'] = "$env:SystemRoot\System32;$env:SystemRoot"
    foreach ($name in 'TMP','TEMP','USERPROFILE','APPDATA','LOCALAPPDATA') {
        $info.EnvironmentVariables[$name] = $work
    }
    [Diagnostics.Process]::Start($info)
}
function Invoke-R8Command([string[]]$Arguments,[int]$Expected=0) {
    $p = New-R8Process $Arguments
    try {
        $text = $p.StandardOutput.ReadToEndAsync()
        $err = $p.StandardError.ReadToEndAsync()
        $p.StandardInput.Close()
        Assert-R8Result ($p.WaitForExit(300000)) "Timeout $Arguments"
        $log = [ordered]@{arguments=$Arguments;exit=$p.ExitCode;stderr=$err.Result;stdout=$text.Result}
        [IO.File]::AppendAllText("$work\commands.jsonl",($log | ConvertTo-Json -Compress) + [Environment]::NewLine,$utf8)
        Assert-R8Result ($p.ExitCode -eq $Expected) "Unexpected exit $($p.ExitCode) for $Arguments $($err.Result)"
        $text.Result | ConvertFrom-Json
    } finally {
        if (!$p.HasExited) { $p.Kill() }
        $p.Dispose()
    }
}
function Read-R8Reply($Process) {
    $next = $Process.StandardOutput.ReadLineAsync()
    Assert-R8Result ($next.Wait(30000) -and $next.Result) 'Preview timeout or unexpected exit'
    $next.Result | ConvertFrom-Json
}
function Test-R8Session([string]$Session) {
    $q = Invoke-R8Command @('query',$Session)
    $row = @($q.report.rows | Where-Object { $_.size -eq 79 })[0]
    Assert-R8Result ($null -ne $row) 'Missing 79-byte file'
    $proc = New-R8Process @('preview-session',$Session)
    try {
        $err = $proc.StandardError.ReadToEndAsync()
        Assert-R8Result ((Read-R8Reply $proc).status -eq 'ready') 'Preview worker unavailable'
        $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($proc.Id)")
        $consoles = @($children | Where-Object { $_.ExecutablePath -eq "$env:SystemRoot\System32\conhost.exe" })
        Assert-R8Result ($children.Count -eq $consoles.Count) 'Unexpected preview subprocess'
        $modules = @((Get-Process -Id $proc.Id).Modules | ForEach-Object { $_.ModuleName })
        Assert-R8Result ($modules.Count -gt 0 -and !($modules -match '^(python|pyside|qt[0-9]|(lib)?tsk|sleuthkit)')) 'Legacy module'
        $proc.StandardInput.WriteLine(('{"id":"' + $row.id + '"}'))
        $proc.StandardInput.Flush()
        $r = (Read-R8Reply $proc).report
        Assert-R8Result ($r.extra_full_hashes -eq 0 -and $r.source_verification -eq 'related_ranges_verified' -and
            $r.view.kind -eq 'text' -and $r.size -eq 79) 'Preview mismatch'
        $proc.StandardInput.Close()
        Assert-R8Result ((Read-R8Reply $proc).status -eq 'completed' -and $proc.WaitForExit(10000) -and
            $proc.ExitCode -eq 0) 'Preview shutdown'
        [ordered]@{modules=$modules;children=$children.Name;preview=$r;stderr=$err.Result}
    } finally {
        if (!$proc.HasExited) { $proc.Kill() }
        $proc.Dispose()
    }
}

Assert-R8Result ([Environment]::Is64BitProcess) 'Use 64-bit PowerShell'
$work = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
Assert-R8Result (!(Test-Path -LiteralPath $work) -and !($work.StartsWith("$root\",[StringComparison]::OrdinalIgnoreCase))) 'Output must be new and outside kit'
$found = @(Get-Command -Name python.exe,python3.exe,py.exe,fls.exe,icat.exe,tsk_recover.exe,qmake.exe,qtpaths.exe -CommandType Application -ErrorAction SilentlyContinue |
    Where-Object { $_.Source -notmatch '\\Microsoft\\WindowsApps\\' } | ForEach-Object { $_.Name })
if (!$LocalIsolation) { Assert-R8Result (!$found.Count) "Runtime already present $found" }
Assert-R8Inputs
[void](New-Item -ItemType Directory -Path $work)
$tests = Read-R8Json "$root\tests.json"
$report = [ordered]@{
    os=[Environment]::OSVersion.VersionString; powershell=$PSVersionTable.PSVersion.ToString()
    mode=$(if ($LocalIsolation) { 'local_isolation' } else { 'independent_host' })
    host_tools=$found; clean_machine_confirmed=$false; exe=(Get-R8Digest $exe)
    started=[DateTime]::UtcNow.ToString('o'); status='failed'
}
try {
    $doctor = Invoke-R8Command @('doctor')
    Assert-R8Result ($doctor.versions.native -and !$doctor.live_acquisition -and
        @($doctor.executables.PSObject.Properties).Count -eq 0) 'Wrong runtime'
    $report.doctor = $doctor
    $d1 = @()
    foreach ($g in $tests.groups) {
        $path = "$work\$($g.name)"
        $r = Invoke-R8Command @('validate-fixture',"$root\$($g.name)",'--output',$path,'--deep-log','--deep-png') 1
        Assert-R8Result ($r.stages.Count -eq $g.expected.Count) 'Stage count'
        for ($i=0; $i -lt $g.expected.Count; $i++) {
            $s = $r.stages[$i]
            $counts = @($s.total_targets,$s.exact_content_matches,$s.correct_paths)
            Assert-R8Result (($counts -join ',') -eq ($g.expected[$i] -join ',')) "$path $($s.stage) $counts"
            $d1 += ,$counts
        }
    }
    $report.d1 = $d1
    $direct = "$work\ntfs0\after-direct-delete"
    $report.runtime = Test-R8Session "$direct\session"
    $v = Invoke-R8Command @('verify',"$direct\recovered",'--manifest',"$root\ntfs0\after-direct-delete.manifest.json")
    Assert-R8Result ($v.correct_paths -eq 4 -and $v.exact_content_matches -eq 4) 'Direct delete'
    $log = Read-R8Json "$work\ntfs0\after-empty-recycle-bin\recovered\recovery.json"
    $history = @($log.results | Where-Object { $_.recovery_method -eq 'ntfs_log' })
    $partial = @($history | Where-Object { $_.status -eq 'partial' })
    Assert-R8Result ($history.Count -eq 3 -and $partial.Count -eq 1 -and $partial[0].actual_size -eq 11704) 'Log fragments'
    Write-Output 'D1 fixture checks passed'
    $fat = Invoke-R8Command @('validate-fixture',"$root\exfat",'--output',"$work\exfat")
    Assert-R8Result ($fat.exact_content_observations -eq 26 -and $fat.correct_path_observations -eq 26) 'exFAT'
    $report.exfat = $fat.exact_content_observations
    $layouts = @()
    foreach ($f in $tests.layouts) {
        $name = $f.name
        $scan = Invoke-R8Command @('scan',"$root\$name.img",'--offset',$f.offset,'--sector-size',$f.sector,
            '--output',"$work\$name",'--full')
        $session = Read-R8Json "$work\$name\session.json"
        Assert-R8Result ($scan.candidate_count -eq $f.count -and $session.checkpoint.complete -and
            $session.options.full -and !$session.warnings.Count) $name
        $null = Invoke-R8Command @('recover',"$work\$name",'--destination',"$work\$name-out")
        $expectedExit = [int]($f.expected -lt $f.count)
        $v = Invoke-R8Command @('verify',"$work\$name-out",'--manifest',"$root\$name.json") $expectedExit
        Assert-R8Result ($v.exact_content_matches -eq $f.expected -and $v.verified_output_files -eq $f.count) $name
        $layouts += $name
    }
    $report.d2 = $layouts
    Write-Output 'D2 fixture checks passed'
    $loads = @()
    foreach ($n in 2001,35001) {
        $scan = Invoke-R8Command @('scan',"$root\load$n.img",'--full','--output',"$work\load$n")
        $session = Read-R8Json "$work\load$n\session.json"
        # Metadata-only FAT scans count one record per directory and per candidate.
        $directories = $session.checkpoint.records - $session.candidate_count
        Assert-R8Result ($directories -ge ($n+1) -and $scan.candidate_count -eq 2 -and
            $session.checkpoint.complete -and $session.options.full -and !$session.warnings.Count) "Directory count $n"
        $null = Invoke-R8Command @('recover',"$work\load$n",'--destination',"$work\out$n")
        $rows = (Read-R8Json "$work\out$n\recovery.json").results
        Assert-R8Result ($rows.Count -eq 2) "Outputs $n"
        foreach ($row in $rows) {
            $index = 2
            if ($row.original_path) {
                Assert-R8Result ($row.original_path -eq ('/D{0:D5}/deep/last.txt' -f ($n-1))) 'Deleted directory path'
                $index = 1
            }
            Assert-R8Result ((Get-R8Digest "$work\out$n\$($row.saved_path)") -eq $tests.files[$index]) 'Directory payload'
        }
        $loads += $directories
    }
    $scan = Invoke-R8Command @('scan',"$root\load1000.img",'--output',"$work\batch")
    Assert-R8Result ($scan.candidate_count -eq 1000) 'Batch size'
    $r = Invoke-R8Command @('recover',"$work\batch",'--destination',"$work\all")
    Assert-R8Result ($r.full_hashes -eq 2 -and $r.exported_unverified_count -eq 1000) 'Batch hash passes'
    for ($i=0; $i -lt 1000; $i++) {
        $file = 'item{0:D4}.bin' -f $i
        Assert-R8Result ((Get-R8Digest "$work\all\files\$file") -eq $tests.files[$i]) $file
    }
    $report.d3 = $loads
    Write-Output 'D3 directory and batch checks passed'
    $jpeg = Invoke-R8Command @('scan',"$root\fragmented.img",'--offset','128','--reassemble-jpeg','--output',"$work\jpeg")
    $null = Invoke-R8Command @('recover',"$work\jpeg",'--destination',"$work\picture")
    $v = Invoke-R8Command @('verify',"$work\picture",'--manifest',"$root\jpeg.json")
    Assert-R8Result ($v.exact_content_matches -eq 1 -and $v.correct_paths -eq 0) 'JPEG'
    $cases = @()
    foreach ($test in $tests.formats) {
        $i = $cases.Count
        $opts = @('scan',"$root\mixed\$($test.image)",'--output',"$work\formats$i",'--offset',$test.offset,
            '--sector-size',$test.sector,'--deep-png','--deep-jpeg','--deep-office')
        if ($test.reassemble) { $opts += @('--reassemble-png','--reassemble-jpeg') }
        $scan = Invoke-R8Command $opts
        $null = Invoke-R8Command @('recover',"$work\formats$i",'--destination',"$work\mixed$i")
        $r = Read-R8Json "$work\mixed$i\recovery.json"
        $carved = @($r.results | Where-Object { $_.recovery_method -eq 'content_carving' })
        $hashes = @($carved | ForEach-Object { Get-R8Digest "$work\mixed$i\$($_.saved_path)" })
        $expected = @($test.targets | ForEach-Object { $_.sha256 })
        Assert-R8Result ((($hashes | Sort-Object) -join ',') -eq (($expected | Sort-Object) -join ',')) "Carving $($test.image)"
        $cases += $hashes.Count
    }
    $report.d4 = $cases
    Write-Output 'D4 carving checks passed'
    $sentinel = "$work\all\sentinel"
    [IO.File]::WriteAllText($sentinel,'protect')
    $old = Get-R8Digest $sentinel
    $null = Invoke-R8Command @('recover',"$work\batch",'--destination',"$work\all") 2
    $null = Invoke-R8Command @('verify',"$work\picture",'--manifest',"$root\jpeg.json",'--output',$sentinel) 2
    Assert-R8Result ((Get-R8Digest $sentinel) -eq $old) 'Overwritten sentinel'
    $null = Invoke-R8Command @('doctor','--tsk-bin',$work) 2
    $probe = "$work\mutable.img"
    Copy-Item -LiteralPath "$root\load1000.img" -Destination $probe
    $capture = Invoke-R8Command @('acquire','--file',$probe,'--output',"$work\capture")
    Assert-R8Result ((Get-R8Digest $capture.image) -eq (Get-R8Digest $probe)) 'Acquisition'
    $null = Invoke-R8Command @('scan',$probe,'--output',"$work\source")
    $stamp = [IO.File]::GetLastWriteTimeUtc($probe)
    $file = [IO.File]::Open($probe,'Open','ReadWrite','None')
    try {
        $file.Position = $file.Length - 1
        $b = $file.ReadByte()
        $file.Position = $file.Length - 1
        $file.WriteByte($b -bxor 1)
    } finally { $file.Dispose() }
    [IO.File]::SetLastWriteTimeUtc($probe,$stamp)
    $rejected = Invoke-R8Command @('recover',"$work\source",'--destination',"$work\stale") 2
    Assert-R8Result ($rejected.error -eq 'source_changed' -and !(Test-Path -LiteralPath "$work\stale")) 'Stale source'
    $report.d5 = 'sentinel, conflict, disabled backend, acquisition, same-size same-mtime mutation'
    Assert-R8Inputs
    $report.status = 'passed'
    Write-Output 'D5 file checks and kit hashes passed'
} finally {
    $report.finished = [DateTime]::UtcNow.ToString('o')
    [IO.File]::WriteAllText("$work\result.json",($report | ConvertTo-Json -Depth 12),$utf8)
}
