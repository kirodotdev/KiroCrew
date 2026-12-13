<#
.SYNOPSIS
  Windows-only, zero-credential ACP JSONL smoke test for a standalone BYO EXE.
.DESCRIPTION
  Uses a temporary user profile, synthetic provider catalogue and restricted
  throwaway Agent. Exercises initialize, invalid cross-Agent modeId, session/new,
  session/list and session/close. NEVER sends session/prompt, invokes a model,
  launches tools/MCP or changes real KiroCrew/BYO user data.
  This proves ONLY the Windows EXE protocol child, not Crew GUI or approvals.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory=$true)][string]$ByoAcpExe,
  [ValidateRange(1000,30000)][int]$TimeoutMs=10000
)
$ErrorActionPreference = 'Stop'
if (-not [IO.Path]::IsPathRooted($ByoAcpExe) -or
    -not (Test-Path -LiteralPath $ByoAcpExe -PathType Leaf) -or
    -not $ByoAcpExe.EndsWith('.exe',[StringComparison]::OrdinalIgnoreCase)) {
  throw 'ByoAcpExe must be an existing absolute Windows .exe path'
}
if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required for BYO-owned smoke files' }
$testRoot = Join-Path (Join-Path $env:LOCALAPPDATA 'KiroBYO\build-smoke') ('kiro-byo-acp-smoke-' + [guid]::NewGuid().ToString('N'))
$agentName='byo-rc1-protocol-smoke'
$proc=$null
$started=$false
$encoder = New-Object System.Text.UTF8Encoding($false)
function Save-TestJson([string]$Path, [object]$Object) {
  $serialized = ConvertTo-Json -InputObject $Object -Depth 20 -Compress
  [IO.File]::WriteAllText($Path, $serialized, $encoder)
}
function Call-Acp([int]$RequestId, [string]$Method, [object]$Params) {
  $request = @{jsonrpc='2.0';id=$RequestId;method=$Method;params=$Params}
  $json = ConvertTo-Json -InputObject $request -Depth 20 -Compress
  $proc.StandardInput.WriteLine($json)
  $proc.StandardInput.Flush()
  for ($attempt=0; $attempt -lt 64; $attempt++) {
    $readTask=$proc.StandardOutput.ReadLineAsync()
    if (-not $readTask.Wait($TimeoutMs)) { throw "ACP $Method timed out" }
    $line = $readTask.Result
    if ($null -eq $line) { throw "ACP child closed stdout during $Method" }
    if ($line.Length -gt 1048576) { throw 'ACP frame exceeds 1 MiB' }
    try { $reply = ConvertFrom-Json -InputObject $line }
    catch { throw 'ACP stdout contained invalid JSONL' }
    if ($reply.jsonrpc -ne '2.0') { throw 'ACP response lacks JSON-RPC 2.0' }
    if ($reply.PSObject.Properties['method']) {
      if ($reply.PSObject.Properties['id']) { throw 'Unexpected agent-to-client request during control-only smoke test' }
      continue
    }
    if ($reply.id -eq $RequestId) { return $reply }
    throw "Unexpected ACP response id during $Method"
  }
  throw "Too many ACP notifications during $Method"
}
try {
  $profileDir = Join-Path $testRoot 'profile'
  $byoHome = Join-Path $testRoot 'byo-home'
  $agentDir = Join-Path $profileDir '.kiro\agents'
  $configDir = Join-Path $byoHome 'config'
  foreach ($dir in @($agentDir, $configDir)) {
    [void](New-Item -ItemType Directory -Path $dir -Force)
  }
  Save-TestJson (Join-Path $agentDir ($agentName+'.json')) @{
    name=$agentName;prompt='Synthetic local-only test Agent';tools=@('read');
    excludedTools=@('shell');allowedTools=@()
  }
  Save-TestJson (Join-Path $configDir 'providers.json') @{
    credential_schema_version=1
    mode=@{id='tiga';type='multi'}
    providers=@(@{id='smoke';name='Offline smoke model';type='openai-compatible';
      base_url='https://selftest.invalid/v1';models=@(@{id='offline';name='Offline'})})
  }
  $start = New-Object System.Diagnostics.ProcessStartInfo
  $start.FileName=[IO.Path]::GetFullPath($ByoAcpExe)
  $start.Arguments="acp --agent $agentName"
  $start.WorkingDirectory=$testRoot
  $start.UseShellExecute=$false
  $start.CreateNoWindow=$true
  $start.RedirectStandardInput=$true
  $start.RedirectStandardOutput=$true
  $start.StandardOutputEncoding=$encoder
  # Give ACP an entirely synthetic identity and catalog; no real user keys.
  $start.EnvironmentVariables['USERPROFILE']=$profileDir
  $start.EnvironmentVariables['HOME']=$profileDir
  $start.EnvironmentVariables['KIRO_BYO_HOME']=$byoHome
  $start.EnvironmentVariables['LOCALAPPDATA']=(Join-Path $testRoot 'local')
  $proc=New-Object System.Diagnostics.Process
  $proc.StartInfo=$start
  if (-not $proc.Start()) { throw 'Could not start BYO ACP EXE' }
  $started=$true
  $hello=Call-Acp 1 'initialize' @{protocolVersion=1;clientCapabilities=@{};
    clientInfo=@{name='windows-protocol-smoke';version='0.1'}}
  if ($hello.error -or $hello.result.protocolVersion -ne 1) { throw 'ACP initialize failed/version mismatch' }
  $denied=Call-Acp 2 'session/new' @{cwd=$testRoot;mcpServers=@();
    _meta=@{kiro=@{modeId='different-agent'}}}
  if (-not $denied.error -or $denied.error.code -ne -32602) {
    throw 'Foreign Agent modeId was NOT rejected'
  }
  $session=Call-Acp 3 'session/new' @{cwd=$testRoot;mcpServers=@()}
  if ($session.error -or -not $session.result.sessionId) { throw 'ACP session/new failed' }
  $list=Call-Acp 4 'session/list' @{}
  if ($list.error -or $null -eq $list.result.sessions) { throw 'ACP session/list failed' }
  $close=Call-Acp 5 'session/close' @{sessionId=[string]$session.result.sessionId}
  if ($close.error) { throw 'ACP session/close failed' }
  Write-Host 'PASS: standalone Windows ACP JSONL initialize, foreign Agent refusal, new/list/close.'
  Write-Host 'No network/model calls, saved credentials, real sessions, host edits or background services.'
  Write-Host 'KiroCrew RC1 GUI, Bot spawning, tool approvals and Windows trust remain NOT VERIFIED.'
} finally {
  if ($null -ne $proc) {
    try {
      if ($started -and -not $proc.HasExited) {
        $proc.Kill()
        [void]$proc.WaitForExit(3000)
      }
    } finally { $proc.Dispose() }
  }
  if (Test-Path -LiteralPath $testRoot) {
    Remove-Item -LiteralPath $testRoot -Recurse -Force
  }
}
