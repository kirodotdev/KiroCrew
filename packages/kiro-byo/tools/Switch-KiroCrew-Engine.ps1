<#
.SYNOPSIS
  安全切换 KiroCrew 启动引擎。只使用进程级 KIROCREW_KIRO_BIN。
.DESCRIPTION
  正常请求关闭 Crew 窗口，等待其子进程退出；未退出则拒绝切换。
  绝不强杀 Gateway/Worker，也不修改 Crew 的配置或源码。
  已启动会话不能热迁移。仅当本地启动回执能确认旧引擎时才尝试失败回滚。
#>
[CmdletBinding()]
param([Parameter(Mandatory=$true)][ValidateSet('byo','official')][string]$Target)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Native-Launcher-Common.ps1')
$cfg=Get-BYONativeConfig -OfficialOnly:($Target -eq 'official')
$previous=Get-BYOLaunchReceipt
$tree=Get-CrewProcessTree ([string]$cfg.crew_exe)
$wasRunning=$tree.roots.Count -gt 0
if ($wasRunning) {
  if (-not (Confirm-BYOSwitch $(if ($Target -eq 'byo') { 'BYO' } else { '官方' }))) {
    Write-Host '用户取消，本次没有关闭或启动任何进程。'
    return
  }
}
# Verify new BYO configuration *before* closing the existing Crew instance.
if ($Target -eq 'byo') { Test-BYODoctor $cfg }
$oldMode=$null
if ($wasRunning -and $null -ne $previous) {
  foreach ($r in $tree.roots) {
    if ([int]$r.ProcessId -ne [int]$previous.pid) { continue }
    try {
      $recorded=[DateTime]::Parse([string]$previous.created_utc).ToUniversalTime()
      $created=([DateTime]$r.CreationDate).ToUniversalTime()
      # PID reuse is possible: match creation time as well as PID.
      if ([Math]::Abs(($recorded-$created).TotalSeconds) -lt 60) { $oldMode=[string]$previous.mode }
    } catch { $oldMode=$null }
  }
}
if ($wasRunning) { Stop-CrewGracefully $tree }
try {
  if ($Target -eq 'byo') {
    # Existing launcher repeats doctor and establishes the BYO-owned real CLI pointer.
    $pidLaunched = & (Join-Path $PSScriptRoot 'Launch-KiroCrew-With-BYO.ps1') `
      -KiroCrewExe ([string]$cfg.crew_exe) -ByoAcpExe ([string]$cfg.byo_acp_exe) `
      -RealKiroCliExe ([string]$cfg.real_kiro_cli_exe) -ByoHome ([string]$cfg.byo_home) -PassThru
    if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw 'BYO 启动器返回错误。' }
    $newPid=[int](@($pidLaunched)[-1])
  } else {
    $newPid=Start-OfficialCrew $cfg
  }
  if ($newPid -le 0) { throw '启动器未返回有效进程 PID。' }
  Save-BYOLaunchReceipt $Target $newPid
  Write-Host "已请求启动 $Target（PID=$newPid）。注意：进程启动不等于已通过 KiroCrew ACP 会话实证。"
} catch {
  $reason=$_.Exception.Message
  Write-Warning "目标引擎未启动：$reason"
  $canRestore=$false
  try { $canRestore = (Get-CrewProcessTree ([string]$cfg.crew_exe)).roots.Count -eq 0 }
  catch { Write-Warning "无法安全确认目标进程已退出：$($_.Exception.Message)" }
  if ($canRestore -and $wasRunning -and $oldMode -and $oldMode -ne $Target) {
    Write-Warning '尝试恢复上一次由本启动器明确记录的引擎（只能恢复进程，不能恢复进行中的任务）。'
    try {
      if ($oldMode -eq 'byo') {
        $restored=& (Join-Path $PSScriptRoot 'Launch-KiroCrew-With-BYO.ps1') `
          -KiroCrewExe ([string]$cfg.crew_exe) -ByoAcpExe ([string]$cfg.byo_acp_exe) `
          -RealKiroCliExe ([string]$cfg.real_kiro_cli_exe) -ByoHome ([string]$cfg.byo_home) -PassThru
        $restorePid=[int](@($restored)[-1])
      } else { $restorePid=Start-OfficialCrew $cfg }
      Save-BYOLaunchReceipt $oldMode $restorePid
      Write-Warning "已请求恢复旧引擎（PID=$restorePid），但旧会话状态仍需用户核实。"
    } catch { Write-Warning "自动恢复失败：$($_.Exception.Message)。请运行 Switch-KiroCrew-Engine.cmd 手动启动原引擎。" }
  } else { Write-Warning '无法安全恢复或无法核实原引擎身份，未猜测或自动重启。请手动核对运行状态。' }
  throw "切换失败：$reason"
}
