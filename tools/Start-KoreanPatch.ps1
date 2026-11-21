param([string]$GameDirectory, [switch]$Restore, [switch]$AfterElevation)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$exitCode = 1

try {
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        if ($AfterElevation) { throw '관리자 권한을 확인할 수 없습니다.' }

        $start = [Diagnostics.ProcessStartInfo]::new()
        $start.FileName = Join-Path $PSHOME 'powershell.exe'
        $start.UseShellExecute = $true
        $start.Verb = 'runas'
        $start.WorkingDirectory = $PSScriptRoot
        $start.Arguments = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -AfterElevation' -f $PSCommandPath
        if ($Restore) { $start.Arguments += ' -Restore' }
        if ($GameDirectory) {
            $path = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($GameDirectory)
            if ($path.Contains('"')) { throw '게임 폴더 경로에 큰따옴표를 사용할 수 없습니다.' }
            if ($path.EndsWith('\')) { $path += '.' }
            $start.Arguments += ' -GameDirectory "{0}"' -f $path
        }

        $child = [Diagnostics.Process]::Start($start)
        try {
            $child.WaitForExit()
            exit $child.ExitCode
        } finally {
            $child.Dispose()
        }
    }

    $LASTEXITCODE = 0
    & (Join-Path $PSScriptRoot 'KoreanPatch.ps1') -GameDirectory $GameDirectory -Restore:$Restore
    $exitCode = $LASTEXITCODE
} catch {
    $cause = $_.Exception.GetBaseException()
    if ($cause -is [ComponentModel.Win32Exception] -and $cause.NativeErrorCode -eq 1223) {
        Write-Output '관리자 권한 요청을 취소했습니다.'
        $exitCode = 1223
    } else {
        [Console]::Error.WriteLine('작업을 완료하지 못했습니다. ' + $cause.Message)
    }
}

[void](Read-Host '창을 닫으려면 Enter를 누르세요')
exit $exitCode
