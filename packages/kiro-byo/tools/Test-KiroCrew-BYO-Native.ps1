<#
.SYNOPSIS
  RC1/BYO zero-host-edit diagnostic: no host edits, no credentials captured.
.DESCRIPTION
  Run after the explicit Launch-KiroCrew-With-BYO.ps1 has created the
  path-only native CLI pointer. Exit codes are meaningful; no fake sign-in.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory=$true)][string]$ByoAcpExe,
  [string]$Agent = 'kirocrew',
  [string[]]$AdditionalAgents = @()
)
$ErrorActionPreference = 'Stop'
if (-not [IO.Path]::IsPathRooted($ByoAcpExe) -or -not (Test-Path -LiteralPath $ByoAcpExe -PathType Leaf)) {
  throw 'ByoAcpExe must point to the installed Windows kiro-byo-acp.exe'
}
$names = @($Agent) + @($AdditionalAgents)
foreach ($name in $names) {
  if ($name -notmatch '^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$') { throw 'Every Agent must be a plain identifier' }
}
$names = @($names | Select-Object -Unique)
Write-Host 'RC1 BYO readiness smoke check (no KiroCrew source edits).'
& $ByoAcpExe --version
if ($LASTEXITCODE -ne 0) { throw 'ACP adapter --version failed' }
& $ByoAcpExe acp --help | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'ACP adapter acp --help failed' }
Write-Host 'Real Kiro CLI sign-in (forwarding actual whoami; no identity simulation):'
& $ByoAcpExe whoami
if ($LASTEXITCODE -ne 0) {
  throw 'Real Kiro CLI whoami failed. Ensure the ORIGINAL CLI is installed and signed in.'
}
# doctor requires KIROCREW_KIRO_BIN in this current shell. It is normally
# set only in the launched Crew child. Restore the shell without lasting edits.
$old = [Environment]::GetEnvironmentVariable('KIROCREW_KIRO_BIN', 'Process')
try {
  $env:KIROCREW_KIRO_BIN = [IO.Path]::GetFullPath($ByoAcpExe)
  foreach ($name in $names) {
    $agentPath = Join-Path (Join-Path $HOME '.kiro\agents') ($name + '.json')
    if (-not (Test-Path -LiteralPath $agentPath -PathType Leaf)) {
      throw "Saved Agent not found: $agentPath"
    }
    & $ByoAcpExe agent validate --path $agentPath
    if ($LASTEXITCODE -ne 0) { throw "Real Kiro CLI Agent validation failed: $name" }
    & $ByoAcpExe doctor --agent $name --json
    if ($LASTEXITCODE -ne 0) { throw "BYO doctor refused Agent $name: review saved Agent/provider checks above" }
  }
} finally {
  if ($null -eq $old) { Remove-Item Env:KIROCREW_KIRO_BIN -ErrorAction SilentlyContinue }
  else { $env:KIROCREW_KIRO_BIN = $old }
}
Write-Host "CLI-level checks passed for $($names.Count) pinned Agent(s); Windows KiroCrew GUI/Bot approval remains UNVERIFIED."
