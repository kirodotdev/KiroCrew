# Shared functions for Windows zero-patch, per-user BYO launcher UX.
# This file defines functions only. No host edits, global environment or daemon.
Set-StrictMode -Version Latest
function Get-BYOBridgeDir {
  if (-not $env:LOCALAPPDATA) { throw '缺少 LOCALAPPDATA，无法安全定位 BYO 启动配置。' }
  $dir = Join-Path $env:LOCALAPPDATA 'KiroBYO'
  if (Test-Path -LiteralPath $dir) {
    $info = Get-Item -LiteralPath $dir -Force
    if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'BYO 数据根目录是重解析链接，拒绝继续。' }
  }
  return $dir
}
function Assert-BYOOrdinaryFile([string]$Path,[int64]$MaximumBytes=8192) {
  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "缺少文件：$Path" }
  $info = Get-Item -LiteralPath $Path -Force
  if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or $info.Length -gt $MaximumBytes) {
    throw "文件是链接或过大，拒绝读取：$Path"
  }
}
function Get-BYONativeConfig([switch]$OfficialOnly) {
  $path = Join-Path (Get-BYOBridgeDir) 'native-launch.json'
  Assert-BYOOrdinaryFile $path
  $cfg = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
  $fields = @($cfg.PSObject.Properties.Name | Sort-Object)
  $expected = @('agent_for_doctor','byo_acp_exe','byo_home','crew_exe','real_kiro_cli_exe','schema_version')
  if ($cfg.schema_version -ne 1 -or @(Compare-Object $fields $expected).Count -ne 0) { throw 'BYO 启动配置字段不符合当前安全契约。' }
  $checkFields = if ($OfficialOnly) { @('crew_exe') } else { @('crew_exe','byo_acp_exe','real_kiro_cli_exe') }
  foreach ($field in $checkFields) {
    $value = [string]$cfg.$field
    if (-not [IO.Path]::IsPathRooted($value) -or -not $value.EndsWith('.exe',[StringComparison]::OrdinalIgnoreCase)) {
      throw "无效的绝对可执行文件路径：$field"
    }
    Assert-BYOOrdinaryFile $value 1073741824
  }
  if (-not $OfficialOnly -and $cfg.agent_for_doctor -notmatch '^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$') { throw 'BYO 检查 Agent 名称非法。' }
  if (-not $OfficialOnly -and $cfg.byo_home -and (-not [IO.Path]::IsPathRooted([string]$cfg.byo_home) -or
      -not (Test-Path -LiteralPath ([string]$cfg.byo_home) -PathType Container))) {
    throw 'BYO_HOME 不存在或不是绝对目录。'
  }
  if (-not $OfficialOnly -and [string]::Equals([string]$cfg.byo_acp_exe,[string]$cfg.real_kiro_cli_exe,[StringComparison]::OrdinalIgnoreCase)) {
    throw 'BYO ACP 与官方 kiro-cli 不能是同一可执行文件。'
  }
  return $cfg
}
function Get-CrewProcessTree([string]$CrewExe) {
  # Treat any uncertain process identity as a blocker; do not target unrelated apps.
  $target = [IO.Path]::GetFullPath($CrewExe)
  $image = [IO.Path]::GetFileName($target)
  $rows = @(Get-CimInstance Win32_Process -ErrorAction Stop)
  $roots = @($rows | Where-Object {
    [string]::Equals([string]$_.Name,$image,[StringComparison]::OrdinalIgnoreCase)
  })
  foreach ($p in $roots) {
    if (-not $p.ExecutablePath -or -not [string]::Equals([IO.Path]::GetFullPath([string]$p.ExecutablePath),$target,[StringComparison]::OrdinalIgnoreCase)) {
      throw "存在同名但无法核验路径的 Crew 进程，拒绝干预 PID=$($p.ProcessId)。"
    }
  }
  $seen = @{}
  foreach ($r in $roots) { $seen[[int]$r.ProcessId] = $true }
  # Snapshot descendants before closing. No attempt to terminate descendants.
  $changed = $true
  while ($changed) {
    $changed = $false
    foreach ($p in $rows) {
      if (-not $seen.ContainsKey([int]$p.ProcessId) -and $seen.ContainsKey([int]$p.ParentProcessId)) {
        $seen[[int]$p.ProcessId] = $true
        $changed = $true
      }
    }
  }
  # An independently started CLI Gateway cannot be controlled safely through
  # desktop CloseMainWindow. Fail closed instead of claiming a complete restart.
  foreach ($p in $rows) {
    $cmd=[string]$p.CommandLine
    if (-not $seen.ContainsKey([int]$p.ProcessId) -and
        $cmd -match '(?i)(?:kirocrew|kiro_crew)(?:\.exe)?\s+gateway(?:\s|$)') {
      throw "检测到独立 Gateway 进程 PID=$($p.ProcessId)。请在官方界面正常停止 Gateway；不允许自动强杀。"
    }
  }
  return @{ roots=$roots; descendant_ids=@($seen.Keys); snapshot=$rows }
}
function Confirm-BYOSwitch([string]$Target) {
  $message = "KiroCrew 正在运行。切换到【$Target】需要先正常关闭当前 Crew/Gateway。未保存的会话可能中断，不能自动恢复进行中的任务。是否继续？"
  try {
    Add-Type -AssemblyName System.Windows.Forms -ErrorAction Stop
    $answer = [System.Windows.Forms.MessageBox]::Show($message,'KiroCrew 引擎切换',
      [System.Windows.Forms.MessageBoxButtons]::YesNo,[System.Windows.Forms.MessageBoxIcon]::Warning)
    return ($answer -eq [System.Windows.Forms.DialogResult]::Yes)
  } catch {
    $answer = Read-Host "$message [输入 YES 继续，其他取消]"
    return ($answer -ceq 'YES')
  }
}
function Stop-CrewGracefully([object]$Tree,[int]$TimeoutSeconds=30) {
  # Win32 GUI close only. Never Stop-Process / taskkill / Kill or service control.
  # Electron renderer/utility subprocesses often share KiroCrew.exe but have
  # no top-level window. Only request close on actual GUI owners; await the
  # entire captured process tree afterwards. Preflight before sending any close.
  $closable=@()
  foreach ($r in $Tree.roots) {
    $p=Get-Process -Id ([int]$r.ProcessId) -ErrorAction SilentlyContinue
    if ($null -ne $p -and -not $p.HasExited -and $p.MainWindowHandle -ne [IntPtr]::Zero) { $closable+= $p }
  }
  if ($closable.Count -eq 0) { throw '没有可以正常关闭的 Crew 主窗口；请在官方菜单手动退出。' }
  foreach ($p in $closable) {
    if (-not $p.CloseMainWindow()) { throw "PID=$($p.Id) 拒绝正常关闭请求。请在 Crew 内自行退出；不会强制结束。" }
  }
  $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
  do {
    $remaining = @($Tree.descendant_ids | Where-Object { $null -ne (Get-Process -Id $_ -ErrorAction SilentlyContinue) })
    if ($remaining.Count -eq 0) { return }
    Start-Sleep -Milliseconds 400
  } while ([DateTime]::UtcNow -lt $deadline)
  throw "Crew/Gateway/Worker 未在 $TimeoutSeconds 秒内正常退出（仍在运行：$($remaining -join ', ')）。已取消切换，不会强杀。"
}
function Test-BYODoctor([object]$Cfg) {
  # Existing doctor runs inside a child process with process-only credentials pointers.
  $priorBin = [Environment]::GetEnvironmentVariable('KIROCREW_KIRO_BIN','Process')
  $priorReal = [Environment]::GetEnvironmentVariable('KIRO_BYO_REAL_KIRO_CLI','Process')
  $priorHome = [Environment]::GetEnvironmentVariable('KIRO_BYO_HOME','Process')
  try {
    $env:KIROCREW_KIRO_BIN = [string]$Cfg.byo_acp_exe
    $env:KIRO_BYO_REAL_KIRO_CLI = [string]$Cfg.real_kiro_cli_exe
    $env:KIRO_BYO_HOME = [string]$Cfg.byo_home
    & ([string]$Cfg.byo_acp_exe) doctor --agent ([string]$Cfg.agent_for_doctor) --json
    if ($LASTEXITCODE -ne 0) { throw 'BYO doctor 检查失败：请检查 Agent、Provider、官方 Kiro CLI 登录和启动配置。' }
  } finally {
    foreach ($item in @(@('KIROCREW_KIRO_BIN',$priorBin),@('KIRO_BYO_REAL_KIRO_CLI',$priorReal),@('KIRO_BYO_HOME',$priorHome))) {
      [Environment]::SetEnvironmentVariable([string]$item[0],$item[1],'Process')
    }
  }
}
function Start-OfficialCrew([object]$Cfg) {
  $start = [Diagnostics.ProcessStartInfo]::new()
  $start.FileName = [IO.Path]::GetFullPath([string]$Cfg.crew_exe)
  $start.WorkingDirectory = [IO.Path]::GetDirectoryName($start.FileName)
  $start.UseShellExecute = $false
  foreach ($key in @('KIROCREW_KIRO_BIN','KIRO_BYO_REAL_KIRO_CLI','KIRO_BYO_HOME')) {
    [void]$start.EnvironmentVariables.Remove($key)
  }
  $proc=[Diagnostics.Process]::Start($start)
  if ($null -eq $proc) { throw '官方 KiroCrew 进程启动失败。' }
  return [int]$proc.Id
}
function Save-BYOLaunchReceipt([string]$Mode,[int]$Pid) {
  $dir = Get-BYOBridgeDir
  $dest = Join-Path $dir 'native-last-launch.json'
  if (Test-Path -LiteralPath $dest) { Assert-BYOOrdinaryFile $dest }
  $obj = @{schema_version=1;mode=$Mode;pid=$Pid;created_utc=[DateTime]::UtcNow.ToString('o')}
  $temp = Join-Path $dir ([IO.Path]::GetRandomFileName())
  try {
    $obj | ConvertTo-Json -Compress | Set-Content -LiteralPath $temp -Encoding UTF8
    if (Test-Path -LiteralPath $dest) { [IO.File]::Replace($temp,$dest,$null) }
    else { Move-Item -LiteralPath $temp -Destination $dest -ErrorAction Stop }
  } finally { if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force } }
}
function Get-BYOLaunchReceipt {
  $dest = Join-Path (Get-BYOBridgeDir) 'native-last-launch.json'
  if (-not (Test-Path -LiteralPath $dest)) { return $null }
  Assert-BYOOrdinaryFile $dest
  $r = Get-Content -LiteralPath $dest -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($r.schema_version -ne 1 -or $r.mode -notin @('byo','official') -or
      [string]$r.pid -notmatch '^[0-9]{1,10}$') { return $null }
  if ([long]$r.pid -le 0 -or [long]$r.pid -gt [int]::MaxValue) { return $null }
  return $r
}
