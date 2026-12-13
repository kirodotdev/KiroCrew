<#
.SYNOPSIS
  Opt-in Windows zero-host-edit launcher setup; path-only metadata.
.DESCRIPTION
  Creates %LOCALAPPDATA%\KiroBYO\native-launch.json, containing only explicit
  absolute EXE paths. Does not install into KiroCrew, modify the registry,
  change global environment variables, write credentials or spawn a daemon.
  Use -BuildExe with the full source archive and a standalone Python+PyInstaller
  to build the candidate; this does not guarantee RC1 Windows GUI trust.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory=$true)][string]$KiroCrewExe,
  [string]$ByoAcpExe = '',
  [Parameter(Mandatory=$true)][string]$RealKiroCliExe,
  [Parameter(Mandatory=$true)][string]$ByoHome,
  [string]$Agent = 'kirocrew',
  [switch]$BuildExe,
  [switch]$Replace
)
$ErrorActionPreference='Stop'
if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required for per-user launch config' }
if ($Agent -notmatch '^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$') { throw 'Agent must be a plain identifier' }
if ($BuildExe) {
  if ($ByoAcpExe) { throw 'Specify either -BuildExe OR -ByoAcpExe, not both' }
  # Advanced, opt-in build uses the current BYO-owned output path (not retired windows-dist).
  & (Join-Path $PSScriptRoot 'Build-Windows-ACP-Exe.ps1')
  if (-not $?) { throw '高级用户 Windows ACP 构建失败。' }
  $ByoAcpExe = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'KiroBYO\bin\kiro-byo-acp.exe'))
}
function Require-Exe([string]$Label, [string]$Value) {
  if (-not $Value -or -not [IO.Path]::IsPathRooted($Value)) { throw "$Label must be an absolute .exe path" }
  $full = [IO.Path]::GetFullPath($Value)
  if (-not $full.EndsWith('.exe', [StringComparison]::OrdinalIgnoreCase) -or
      -not (Test-Path -LiteralPath $full -PathType Leaf)) { throw "$Label is not an existing .exe file: $full" }
  $info = Get-Item -LiteralPath $full -Force
  if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
    throw "$Label cannot be a symbolic link/reparse point: $full"
  }
  return $full
}
$crew = Require-Exe 'KiroCrewExe' $KiroCrewExe
$byo = Require-Exe 'ByoAcpExe' $ByoAcpExe
$real = Require-Exe 'RealKiroCliExe' $RealKiroCliExe
if ([string]::Equals($byo, $real, [StringComparison]::OrdinalIgnoreCase)) {
  throw 'RealKiroCliExe must be the genuine Kiro CLI, not the BYO executable'
}
if ([string]::Equals($crew, $byo, [StringComparison]::OrdinalIgnoreCase)) {
  throw 'KiroCrewExe and ByoAcpExe cannot be the same executable'
}
if (-not [IO.Path]::IsPathRooted($ByoHome) -or -not (Test-Path -LiteralPath $ByoHome -PathType Container)) {
  throw 'ByoHome must be an existing absolute directory; never point at Crew installation files'
}
$ByoHome = [IO.Path]::GetFullPath($ByoHome)
# Check the actual adapter executable, rather than accepting the file extension.
& $byo --version
if ($LASTEXITCODE -ne 0) { throw 'BYO --version check failed' }
& $byo acp --help | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'BYO acp --help check failed' }
# The CLI checks are honest delegated probes. Never create a synthetic whoami.
& $real whoami
if ($LASTEXITCODE -ne 0) { throw 'Original Kiro CLI whoami failed; sign in via the official CLI first' }
$agentPath = Join-Path (Join-Path $HOME '.kiro\agents') ($Agent + '.json')
if (-not (Test-Path -LiteralPath $agentPath -PathType Leaf)) { throw "Saved Agent not found: $agentPath" }
& $real agent validate --path $agentPath
if ($LASTEXITCODE -ne 0) { throw "Official Agent validation failed: $Agent" }
# Validate the BYO projection and provider catalogue as well, BEFORE writing
# launcher configuration. The official CLI passing validation does not imply
# BYO supports every optional saved-Agent governance rule.
$priorKiroBin = [Environment]::GetEnvironmentVariable('KIROCREW_KIRO_BIN', 'Process')
$priorReal = [Environment]::GetEnvironmentVariable('KIRO_BYO_REAL_KIRO_CLI', 'Process')
$priorHome = [Environment]::GetEnvironmentVariable('KIRO_BYO_HOME', 'Process')
try {
  $env:KIROCREW_KIRO_BIN = $byo
  $env:KIRO_BYO_REAL_KIRO_CLI = $real
  $env:KIRO_BYO_HOME = $ByoHome
  & $byo doctor --agent $Agent --json
  if ($LASTEXITCODE -ne 0) { throw 'BYO doctor refused saved Agent/provider/engine setup. Review the checks above; no launcher config was changed.' }
} finally {
  if ($null -eq $priorKiroBin) { Remove-Item Env:KIROCREW_KIRO_BIN -ErrorAction SilentlyContinue }
  else { $env:KIROCREW_KIRO_BIN = $priorKiroBin }
  if ($null -eq $priorReal) { Remove-Item Env:KIRO_BYO_REAL_KIRO_CLI -ErrorAction SilentlyContinue }
  else { $env:KIRO_BYO_REAL_KIRO_CLI = $priorReal }
  if ($null -eq $priorHome) { Remove-Item Env:KIRO_BYO_HOME -ErrorAction SilentlyContinue }
  else { $env:KIRO_BYO_HOME = $priorHome }
}
$dir = Join-Path $env:LOCALAPPDATA 'KiroBYO'
$config = Join-Path $dir 'native-launch.json'
$sidecar = Join-Path $dir 'native-cli.json'
# Never silently replace an existing conflicting preflight pointer. Removing it
# must be an explicit, separate step; it is the user's previously chosen CLI.
if (Test-Path -LiteralPath $sidecar -PathType Leaf) {
  $sideInfo = Get-Item -LiteralPath $sidecar -Force
  if (($sideInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "Refusing linked native CLI pointer: $sidecar" }
  $old = Get-Content -LiteralPath $sidecar -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($old.PSObject.Properties.Count -ne 1 -or -not [string]::Equals([string]$old.native_cli, $real, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Existing native CLI pointer differs or is malformed: $sidecar; use Remove-NativeCLI-Bridge.ps1 explicitly"
  }
}
$payload = [ordered]@{ schema_version=1; crew_exe=$crew; byo_acp_exe=$byo; real_kiro_cli_exe=$real; byo_home=$ByoHome; agent_for_doctor=$Agent }
$json = $payload | ConvertTo-Json -Compress
[void](New-Item -ItemType Directory -Path $dir -Force)
if (Test-Path -LiteralPath $config) {
  $oldInfo = Get-Item -LiteralPath $config -Force
  if (($oldInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "Refusing linked config: $config" }
  $current = Get-Content -LiteralPath $config -Raw -Encoding UTF8
  if ($current.Trim() -eq $json.Trim()) {
    Write-Host "Native launcher is already configured: $config"
    return
  }
  if (-not $Replace) { throw "Different native launcher config already exists: $config (use -Replace after review)" }
  $backup = Join-Path $dir ('native-launch.backup.' + [guid]::NewGuid().ToString('N') + '.json')
  Copy-Item -LiteralPath $config -Destination $backup -ErrorAction Stop
  Write-Host "Previous path-only configuration backed up: $backup"
}
$temp = Join-Path $dir ([IO.Path]::GetRandomFileName())
try {
  $json | Set-Content -LiteralPath $temp -Encoding UTF8
  # Same-volume atomic rename for new installs and File.Replace on updates.
  # The previously verified config stays intact if the replacement fails.
  if (Test-Path -LiteralPath $config) {
    [IO.File]::Replace($temp, $config, $null)
  } else {
    Move-Item -LiteralPath $temp -Destination $config -ErrorAction Stop
  }
} finally { if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force } }
Write-Host "Zero-host-edit launcher configured: $config"
Write-Host "BYO model/provider state: $ByoHome (not copied/modified)"
Write-Host 'Double-click tools\Start-KiroCrew-BYO.cmd after exiting every KiroCrew process.'
Write-Host 'Configuration contains executable paths only. Windows GUI/Bot/approval remain unverified.'
