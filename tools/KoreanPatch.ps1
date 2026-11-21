param([string]$GameDirectory, [switch]$Restore)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
trap {
    [Console]::Error.WriteLine("작업을 완료하지 못했습니다. " + $_.Exception.Message)
    exit 1
}

function Find-Game {
    $steamRoots = @(
        [Microsoft.Win32.Registry]::GetValue('HKEY_CURRENT_USER\Software\Valve\Steam', 'SteamPath', $null)
        [Microsoft.Win32.Registry]::GetValue('HKEY_LOCAL_MACHINE\SOFTWARE\WOW6432Node\Valve\Steam', 'InstallPath', $null)
        [Microsoft.Win32.Registry]::GetValue('HKEY_LOCAL_MACHINE\SOFTWARE\Valve\Steam', 'InstallPath', $null)
    )
    $programFiles = [Environment]::GetFolderPath('ProgramFilesX86')
    if ($programFiles) { $steamRoots += Join-Path $programFiles 'Steam' }
    $libraries = @()
    foreach ($root in ($steamRoots | Where-Object { $_ } | Select-Object -Unique)) {
        $libraries += $root
        $vdf = Join-Path $root 'steamapps\libraryfolders.vdf'
        if (-not [IO.File]::Exists($vdf)) { continue }
        $entries = [regex]::Matches([IO.File]::ReadAllText($vdf), '(?im)^\s*"(?:path|\d+)"\s+"([^"]+)"')
        foreach ($entry in $entries) {
            $libraries += $entry.Groups[1].Value.Replace('\\', '\')
        }
    }
    $fallback = $null
    foreach ($library in ($libraries | Select-Object -Unique)) {
        $apps = Join-Path $library 'steamapps'
        $common = Join-Path $apps 'common'
        $manifest = Join-Path $apps 'appmanifest_355800.acf'
        if ([IO.File]::Exists($manifest)) {
            $match = [regex]::Match([IO.File]::ReadAllText($manifest), '(?im)^\s*"installdir"\s+"([^"\\/]+)"')
            if ($match.Success) {
                $game = Join-Path $common $match.Groups[1].Value
                if ([IO.File]::Exists((Join-Path $game 'oSRGalaxyGame.exe'))) { return $game }
            }
        }
        $game = Join-Path $common 'Space Run Galaxy'
        if (-not $fallback -and [IO.File]::Exists((Join-Path $game 'oSRGalaxyGame.exe'))) { $fallback = $game }
    }
    return $fallback
}

function File-Hash([string]$Path) {
    if (-not [IO.File]::Exists($Path)) { return '' }
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $stream = [IO.File]::OpenRead($Path)
        try { return [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '') }
        finally { $stream.Dispose() }
    } finally {
        $sha.Dispose()
    }
}

function Install-File([string]$Source, [string]$Destination, [string]$Hash) {
    $dir = [IO.Path]::GetDirectoryName($Destination)
    [IO.Directory]::CreateDirectory($dir) | Out-Null
    $temp = Join-Path $dir ([guid]::NewGuid().ToString() + '.tmp')
    try {
        [IO.File]::Copy($Source, $temp)
        if ((File-Hash $temp) -ne $Hash) { throw "복사한 파일을 확인할 수 없습니다. $Destination" }
        if ([IO.File]::Exists($Destination)) {
            [IO.File]::Replace($temp, $Destination, [NullString]::Value)
        } else {
            [IO.File]::Move($temp, $Destination)
        }
    } finally {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
    }
}

function Write-UiResource([string]$Original, [string]$Destination, $Edits) {
    $bytes = [IO.File]::ReadAllBytes($Original)
    $stream = [IO.MemoryStream]::new()
    try {
        $cursor = 0
        foreach ($edit in $Edits) {
            $offset = [int]$edit.offset
            $remove = [int]$edit.remove
            if ($offset -lt $cursor -or $remove -lt 0 -or $offset -gt $bytes.Length - $remove) { throw '화면 구성 파일의 패치 범위가 올바르지 않습니다.' }
            $stream.Write($bytes, $cursor, $offset - $cursor)
            $insert = [Convert]::FromBase64String($edit.data)
            $stream.Write($insert, 0, $insert.Length)
            $cursor = $offset + $remove
        }
        $stream.Write($bytes, $cursor, $bytes.Length - $cursor)
        [IO.File]::WriteAllBytes($Destination, $stream.ToArray())
    } finally {
        $stream.Dispose()
    }
}

if (-not $GameDirectory) {
    $GameDirectory = Find-Game
    if (-not $GameDirectory) {
        Write-Host 'Steam에서 Space Run Galaxy 설치 폴더를 찾지 못했습니다.'
        $GameDirectory = (Read-Host '설치 폴더 경로를 입력하세요 (취소하려면 Enter)').Trim().Trim('"')
        if (-not $GameDirectory) { Write-Output '작업을 취소했습니다.'; exit 1 }
    }
}
if (-not [IO.File]::Exists((Join-Path $GameDirectory 'oSRGalaxyGame.exe'))) { throw '지정한 폴더에서 Space Run Galaxy를 찾지 못했습니다.' }
$GameDirectory = (Resolve-Path -LiteralPath $GameDirectory).ProviderPath
Write-Output "게임 설치 폴더: $GameDirectory"
if (Get-Process -Name 'oSRGalaxyGame' -ErrorAction SilentlyContinue) { throw 'Space Run Galaxy를 종료한 뒤 다시 실행해 주세요.' }
$cooking = Join-Path $GameDirectory 'SRGalaxyResources\_Cooking'
$backup = Join-Path $GameDirectory 'SpaceRunGalaxy-KO-backup'
$manifest = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'manifest.json')) | ConvertFrom-Json
$payload = Join-Path $PSScriptRoot 'Resources'

if ($manifest.PSObject.Properties['deltaHashes']) {
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

public static class SpaceRunGalaxyDelta {
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("msdelta.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    public static extern bool ApplyDeltaW(long flags, string source, string delta, string target);
}
"@
}

$mutex = [Threading.Mutex]::new($false, 'Local\SpaceRunGalaxyKoreanPatch')
$rollbackDir = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$generatedFiles = [Collections.Generic.List[string]]::new()
$owned = $false
try {
    try { $owned = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { throw '다른 설치 또는 복원 작업이 진행 중입니다.' }
    foreach ($entry in $manifest.keys.PSObject.Properties) {
        if ($entry.Name -cnotmatch '^Text/[A-Za-z0-9_]+~GAM\.xls\.LocalText\.gen$') { throw '번역 목록의 파일 경로가 올바르지 않습니다.' }
        if ((File-Hash (Join-Path $cooking $entry.Name)) -ne $entry.Value) { throw "지원하는 게임 파일 버전(1.0.5)과 다릅니다. $($entry.Name)" }
    }
    $pending = @()
    foreach ($record in $manifest.files) {
        if ($record.path -cnotmatch '^(Text/[A-Za-z0-9_]+~GAM\.xls\.LocalText\.gen\.EN|Font/SpaceRun_(Glow_30|Rough_40|Shadowed_30)(\.fnt\.Font\.gen|_0\.png\.Texture\.dxt)|Ot/UiDesc/(CoreGameplay!RunBossMessage|MetaGame!(CharacterDetailsUiDesc|CommunicationElementUiDesc|CommunicationGenericUiDesc|TipGenericUiDesc))\.level\.ot\.GameStream\.gen)$') { throw '패치 대상 파일 경로가 올바르지 않습니다.' }
        $live = Join-Path $cooking $record.path
        $saved = Join-Path $backup $record.path
        $new = Join-Path $payload $record.path
        $current = File-Hash $live
        if (-not $current -or ($current -notin @($record.original, $record.patched) -and $current -notin @($record.previous))) { throw "설치된 파일이 지원하는 버전과 다릅니다. $live" }
        $savedHash = File-Hash $saved
        if ($savedHash -and $savedHash -ne $record.original) { throw "백업 파일이 원본과 일치하지 않습니다. $saved" }
        if ($current -ne $record.original -and -not $savedHash) { throw "복원에 필요한 원본 백업 파일을 찾지 못했습니다. $saved" }
        if ($manifest.PSObject.Properties['deltaHashes'] -or $record.path.StartsWith('Ot/UiDesc/')) {
            if ($savedHash) { $base = $saved } else { $base = $live }
            [IO.Directory]::CreateDirectory($rollbackDir) | Out-Null
            $new = Join-Path $rollbackDir ([IO.Path]::GetFileName($record.path))
            $generatedFiles.Add($new)
            if ($manifest.PSObject.Properties['deltaHashes']) {
                $delta = Join-Path $PSScriptRoot ('Deltas/' + $record.path + '.delta')
                $hash = $manifest.deltaHashes.PSObject.Properties[$record.path].Value
                if (-not $hash -or (File-Hash $delta) -ne $hash) { throw "차분 파일이 없거나 손상되었습니다. ZIP을 다시 풀어 주세요. $delta" }
                if (-not [SpaceRunGalaxyDelta]::ApplyDeltaW(0, $base, $delta, $new)) {
                    throw "변경분을 적용하지 못했습니다. $($record.path) (Windows 오류 $([Runtime.InteropServices.Marshal]::GetLastWin32Error()))"
                }
            } else {
                $edits = $manifest.uiEdits.PSObject.Properties[$record.path].Value
                Write-UiResource $base $new $edits
            }
        }
        if ((File-Hash $new) -ne $record.patched) { throw "패치 파일이 손상되었습니다. ZIP을 다시 풀어 주세요. $new" }
        if ($Restore) {
            $source = $saved
            $targetHash = $record.original
            $undo = $new
        } else {
            $source = $new
            $targetHash = $record.patched
            $undo = $saved
        }
        if ($current -eq $targetHash) { continue }
        if ($current -eq $record.original -and -not $savedHash) { Install-File $live $saved $current }
        if ($current -in @($record.previous)) {
            $undo = Join-Path $rollbackDir $record.path
            Install-File $live $undo $current
        }
        $pending += [pscustomobject]@{ Live=$live; Source=$source; Target=$targetHash; Undo=$undo; Before=$current }
    }
    $done = [Collections.Generic.List[object]]::new()
    try {
        foreach ($item in $pending) {
            if ((File-Hash $item.Live) -ne $item.Before) { throw "작업 중 게임 파일이 바뀌었습니다. $($item.Live)" }
            Install-File $item.Source $item.Live $item.Target
            $done.Add($item)
        }
        foreach ($item in $done) {
            if ((File-Hash $item.Live) -ne $item.Target) { throw "적용한 파일이 패치와 일치하지 않습니다. $($item.Live)" }
        }
    } catch {
        $reason = $_
        foreach ($item in $done) {
            if ((File-Hash $item.Live) -eq $item.Target) { Install-File $item.Undo $item.Live $item.Before }
        }
        throw $reason
    }
    if ($Restore) {
        if ($done.Count) { Write-Output "게임 원본을 복원했습니다. (변경한 파일 $($done.Count)개)" }
        else { Write-Output '이미 게임 원본 상태입니다.' }
    } else {
        if ($done.Count) { Write-Output "한글 패치 설치를 완료했습니다. (변경한 파일 $($done.Count)개)" }
        else { Write-Output '이미 한글 패치가 설치되어 있습니다.' }
    }
    if ([IO.Directory]::Exists($backup)) { Write-Output "원본 백업 폴더: $backup" }
} finally {
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
    $undoFontDir = Join-Path $rollbackDir 'Font'
    if ([IO.Directory]::Exists($undoFontDir)) {
        foreach ($record in $manifest.files) {
            if ($record.path -cmatch '^Font/SpaceRun_(Glow_30|Rough_40|Shadowed_30)(\.fnt\.Font\.gen|_0\.png\.Texture\.dxt)$') {
                [IO.File]::Delete((Join-Path $rollbackDir $record.path))
            }
        }
        [IO.Directory]::Delete($undoFontDir)
    }
    foreach ($generated in $generatedFiles) { [IO.File]::Delete($generated) }
    if ([IO.Directory]::Exists($rollbackDir)) { [IO.Directory]::Delete($rollbackDir) }
}
