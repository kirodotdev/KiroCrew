<#
.SYNOPSIS
  Explicit, process-local KIROCREW_KIRO_BIN override (no registry or Crew edits).
.DESCRIPTION
  Requires an independently installed Windows Python console launcher
  kiro-byo-acp.exe, the original Kiro CLI for honest readiness probes,
  and a known KiroCrew desktop executable path.
  Fully EXIT every existing Crew instance before invoking: a single-instance
  desktop app may send activation to an old process instead of inheriting env.
  This does NOT certify the RC1 executable trust policy or agent activation.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory=$true)][string]$KiroCrewExe,
  [Parameter(Mandatory=$true)][string]$ByoAcpExe,
  [Parameter(Mandatory=$true)][string]$RealKiroCliExe,
  [string]$ByoHome = '',
  [switch]$PassThru
)
$ErrorActionPreference = 'Stop'
foreach ($item in @(@('KiroCrewExe',$KiroCrewExe),@('ByoAcpExe',$ByoAcpExe),@('RealKiroCliExe',$RealKiroCliExe))) {
  if (-not [IO.Path]::IsPathRooted($item[1]) -or -not (Test-Path -LiteralPath $item[1] -PathType Leaf)) {
    throw "$($item[0]) must be an existing absolute executable path; got: $($item[1])"
  }
  if (-not $item[1].EndsWith('.exe',[StringComparison]::OrdinalIgnoreCase)) {
    throw "$($item[0]) must point to a .exe on Windows"
  }
}
$byoCanonical = [IO.Path]::GetFullPath($ByoAcpExe)
$realCanonical = [IO.Path]::GetFullPath($RealKiroCliExe)
if ([string]::Equals($byoCanonical, $realCanonical, [StringComparison]::OrdinalIgnoreCase)) {
  throw 'RealKiroCliExe must be the ORIGINAL Kiro CLI, never the BYO adapter'
}
# Electron desktop packages may rename the image while retaining single-instance
# forwarding. Checking only "KiroCrew" can accidentally launch into an old
# process that never inherited KIROCREW_KIRO_BIN.
$crewProcessName = [IO.Path]::GetFileNameWithoutExtension([IO.Path]::GetFullPath($KiroCrewExe))
$runningNames = @('KiroCrew', $crewProcessName) | Select-Object -Unique
if (Get-Process -Name $runningNames -ErrorAction SilentlyContinue) {
  throw "A Crew desktop process ($($runningNames -join ', ')) is already running; fully exit it first or the process-local override may be ignored"
}
# The official RC1 prerequisite probes use a sanitized environment and strip
# KIRO_BYO_REAL_KIRO_CLI. Store a path-only pointer under BYO ownership, not
# under KiroCrew, the registry, or any provider's credential directory.
if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required for the RC1 prerequisite bridge' }
$byoBridgeDir = Join-Path $env:LOCALAPPDATA 'KiroBYO'
$bridgeFile = Join-Path $byoBridgeDir 'native-cli.json'
if (Test-Path -LiteralPath $bridgeFile -PathType Leaf) {
  $pointerInfo = Get-Item -LiteralPath $bridgeFile -Force
  if (($pointerInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or $pointerInfo.Length -gt 4096) {
    throw 'Existing BYO native-cli.json is linked/oversized; refusing override'
  }
  $existing = Get-Content -LiteralPath $bridgeFile -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($existing.PSObject.Properties.Count -ne 1 -or -not $existing.native_cli) {
    throw 'Existing BYO native-cli.json is malformed; refusing overwrite'
  }
  if (-not [string]::Equals([string]$existing.native_cli, $realCanonical, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Existing BYO native CLI pointer differs; inspect $bridgeFile before changing it"
  }
} else {
  [void](New-Item -ItemType Directory -Path $byoBridgeDir -Force)
  $tempFile = Join-Path $byoBridgeDir ([IO.Path]::GetRandomFileName())
  try {
    # PowerShell 5.1 emits UTF8 with BOM, which the adapter handles.
    @{native_cli=$realCanonical} | ConvertTo-Json -Compress | Set-Content -LiteralPath $tempFile -Encoding UTF8
    Move-Item -LiteralPath $tempFile -Destination $bridgeFile -ErrorAction Stop
  } finally {
    if (Test-Path -LiteralPath $tempFile) { Remove-Item -LiteralPath $tempFile -Force }
  }
}
Write-Host "BYO native CLI path-only pointer: $bridgeFile (no credentials)"
$start = [Diagnostics.ProcessStartInfo]::new()
$start.FileName = [IO.Path]::GetFullPath($KiroCrewExe)
$start.WorkingDirectory = [IO.Path]::GetDirectoryName($start.FileName)
$start.UseShellExecute = $false
$start.EnvironmentVariables['KIROCREW_KIRO_BIN'] = $byoCanonical
$start.EnvironmentVariables['KIRO_BYO_REAL_KIRO_CLI'] = $realCanonical
if ($ByoHome) {
  if (-not [IO.Path]::IsPathRooted($ByoHome)) { throw 'ByoHome must be absolute' }
  # A separate durable data dir; never put BYO state in the Crew install tree.
  $start.EnvironmentVariables['KIRO_BYO_HOME'] = [IO.Path]::GetFullPath($ByoHome)
}
# Repeat the read-only BYO readiness check at EVERY launch: a provider or
# saved Agent may have changed since initial configuration. This shell env is
# process-scoped and is restored before starting the GUI.
$doctorAgent = 'kirocrew'
$launchCfg = Join-Path $byoBridgeDir 'native-launch.json'
if (Test-Path -LiteralPath $launchCfg -PathType Leaf) {
  $launchInfo = Get-Item -LiteralPath $launchCfg -Force
  if (($launchInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or $launchInfo.Length -gt 8192) {
    throw 'Invalid BYO launch config (linked/oversized)'
  }
  $launchData = Get-Content -LiteralPath $launchCfg -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($launchData.agent_for_doctor -match '^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$') {
    $doctorAgent = [string]$launchData.agent_for_doctor
  } else { throw 'Configured BYO doctor agent is not valid' }
}
$oldKiroBin = [Environment]::GetEnvironmentVariable('KIROCREW_KIRO_BIN','Process')
$oldRealCli = [Environment]::GetEnvironmentVariable('KIRO_BYO_REAL_KIRO_CLI','Process')
$oldByoHome = [Environment]::GetEnvironmentVariable('KIRO_BYO_HOME','Process')
try {
  $env:KIROCREW_KIRO_BIN = $byoCanonical
  $env:KIRO_BYO_REAL_KIRO_CLI = $realCanonical
  if ($ByoHome) { $env:KIRO_BYO_HOME = $ByoHome }
  & $byoCanonical doctor --agent $doctorAgent --json
  if ($LASTEXITCODE -ne 0) { throw 'BYO doctor refused launch; no KiroCrew process was started' }
} finally {
  if ($null -eq $oldKiroBin) { Remove-Item Env:KIROCREW_KIRO_BIN -ErrorAction SilentlyContinue } else { $env:KIROCREW_KIRO_BIN = $oldKiroBin }
  if ($null -eq $oldRealCli) { Remove-Item Env:KIRO_BYO_REAL_KIRO_CLI -ErrorAction SilentlyContinue } else { $env:KIRO_BYO_REAL_KIRO_CLI = $oldRealCli }
  if ($null -eq $oldByoHome) { Remove-Item Env:KIRO_BYO_HOME -ErrorAction SilentlyContinue } else { $env:KIRO_BYO_HOME = $oldByoHome }
}
Write-Host 'KiroCrew start with explicit ACP override (NOT a new selectable backend).'
Write-Host 'Official Kiro CLI retains real whoami/agent-validate checks; BYO never forges authentication.'
Write-Host 'You must exit all running KiroCrew instances before running this launcher.'
$proc = [Diagnostics.Process]::Start($start)
if ($null -eq $proc) { throw 'KiroCrew process could not be started' }
Write-Host "Started KiroCrew PID=$($proc.Id); host source files not touched."
if ($PassThru) { Write-Output ([int]$proc.Id) }
