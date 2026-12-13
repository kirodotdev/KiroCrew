<#
.SYNOPSIS
  Remove ONLY opt-in launcher configuration, never user BYO data or Crew files.
.DESCRIPTION
  The real CLI path pointer is removed on explicit opt-in along with the
  double-click launcher config. Supports -WhatIf/-Confirm. Does not delete
  BYO provider credentials, session history, Agents, EXEs or installed apps.
#>
[CmdletBinding(SupportsShouldProcess=$true, ConfirmImpact='Medium')]
param()
$ErrorActionPreference='Stop'
if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
$dir = Join-Path $env:LOCALAPPDATA 'KiroBYO'
# Removing the CLI pointer while a BYO-bound Crew is still running would break
# later host readiness checks. -WhatIf remains read-only even during a session.
if (-not $WhatIfPreference) {
  $names = @('KiroCrew')
  $launchConfig = Join-Path $dir 'native-launch.json'
  if (Test-Path -LiteralPath $launchConfig -PathType Leaf) {
    $launchInfo = Get-Item -LiteralPath $launchConfig -Force
    if (($launchInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or $launchInfo.Length -gt 8192) {
      throw 'Launcher config is linked/oversized; refusing removal until manually reviewed'
    }
    $launchObj = Get-Content -LiteralPath $launchConfig -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($launchObj.crew_exe -is [string] -and [IO.Path]::IsPathRooted($launchObj.crew_exe)) {
      $names += [IO.Path]::GetFileNameWithoutExtension($launchObj.crew_exe)
    }
  }
  if (Get-Process -Name @($names | Select-Object -Unique) -ErrorAction SilentlyContinue) {
    throw 'Close every KiroCrew desktop process before removing the BYO launch bridge'
  }
}
foreach ($name in @('native-launch.json','native-cli.json')) {
  $file = Join-Path $dir $name
  if (Test-Path -LiteralPath $file -PathType Leaf) {
    $info = Get-Item -LiteralPath $file -Force
    if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
      throw "Refusing to remove a linked file: $file"
    }
    if ($PSCmdlet.ShouldProcess($file, 'Remove BYO-owned launcher path configuration only')) {
      Remove-Item -LiteralPath $file -Force
      Write-Host "Removed path-only launcher file: $file"
    }
  }
}
Write-Host 'KiroCrew installation, agents, BYO providers, credentials and session data were not changed.'
