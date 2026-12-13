<#
.SYNOPSIS
  BYO Windows 预构建启动工具包验收（无需 Python，不修改 Crew）。
.DESCRIPTION
  以只读检查验证随包 EXE、构建清单、两个 CLI 命令；可选检查已安装的
  启动配置与命令入口。不会访问桌面；只在 KiroBYO 自有目录内写入匿名化 JSON 结果。
  不调用真实 Provider、不读取密钥/Session/RSI、不声明宿主 ACP 已验证。
#>
[CmdletBinding()]
param(
  [string]$PackageDir='',
  [switch]$RequireNoPython,
  [switch]$CheckInstalled
)
$ErrorActionPreference='Stop'
if (-not $env:LOCALAPPDATA) { throw '缺少 LOCALAPPDATA；拒绝在未知位置写入验收记录。' }
if (-not $PackageDir) { $PackageDir=$PSScriptRoot }
$PackageDir=[IO.Path]::GetFullPath($PackageDir)
$root=Join-Path $env:LOCALAPPDATA 'KiroBYO'
if (Test-Path -LiteralPath $root -PathType Container) {
  $info=Get-Item -LiteralPath $root -Force
  if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'BYO 数据根目录是链接，拒绝写入验收报告。' }
}
$checks=[ordered]@{
  windows=$false; no_python_path=$null; has_manifest=$false; manifest_schema=$false
  exe_sha256=$false; version=$false; acp_help=$false
  installed_config=$null; launcher_menu=$null
  host_acp_session='not_verified'; gui_rc1='not_verified'
}
$failure=''
function Assert-Ordinary([string]$Path,[int64]$MaxBytes) {
  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "缺少文件：$([IO.Path]::GetFileName($Path))" }
  $info=Get-Item -LiteralPath $Path -Force
  if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or $info.Length -gt $MaxBytes) {
    throw "文件异常（链接或过大）：$([IO.Path]::GetFileName($Path))"
  }
}
try {
  $checks.windows=([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT)
  if (-not $checks.windows) { throw '必须在真实 Windows 上运行；本工具不接受 Linux 代验。' }
  if ($RequireNoPython) {
    $commands=@('python.exe','python3.exe','py.exe','pip.exe','pyinstaller.exe')
    $found=@($commands | Where-Object { Get-Command $_ -ErrorAction SilentlyContinue })
    $checks.no_python_path=($found.Count -eq 0)
    if (-not $checks.no_python_path) { throw 'PATH 中发现 Python/构建工具；不能作为无 Python 机器验收证据。' }
  }
  $exe=Join-Path $PackageDir 'kiro-byo-acp.exe'
  $manifest=Join-Path $PackageDir 'BYO-ACP-BUILD.json'
  Assert-Ordinary $exe 1073741824
  Assert-Ordinary $manifest 16384
  $checks.has_manifest=$true
  $meta=Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
  $expected=@('build_source','file','official_signed','schema_version','sha256','version')
  $fields=@($meta.PSObject.Properties.Name | Sort-Object)
  if (@(Compare-Object $fields $expected).Count -ne 0 -or $meta.schema_version -ne 1 -or
      $meta.file -cne 'kiro-byo-acp.exe' -or $meta.version -cne '0.5.5' -or
      $meta.official_signed -ne $false -or $meta.build_source -cne 'Build-Windows-ACP-Exe.ps1' -or
      [string]$meta.sha256 -cnotmatch '^[a-f0-9]{64}$') {
    throw '构建清单不符合 BYO 0.5.5 契约；不可运行未知 EXE。'
  }
  $checks.manifest_schema=$true
  $actual=(Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($actual -cne [string]$meta.sha256) { throw 'EXE SHA256 与随包清单不一致。' }
  $checks.exe_sha256=$true
  $ver=@(& $exe --version 2>&1) -join ' '
  if ($LASTEXITCODE -ne 0 -or $ver -notmatch '0\.5\.5') { throw 'EXE --version 失败或不是 0.5.5。' }
  $checks.version=$true
  & $exe acp --help | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'EXE acp --help 失败。' }
  $checks.acp_help=$true
  if ($CheckInstalled) {
    $config=Join-Path $root 'native-launch.json'
    Assert-Ordinary $config 8192
    $cfg=Get-Content -LiteralPath $config -Raw -Encoding UTF8 | ConvertFrom-Json
    $cfgFields=@($cfg.PSObject.Properties.Name | Sort-Object)
    $wanted=@('agent_for_doctor','byo_acp_exe','byo_home','crew_exe','real_kiro_cli_exe','schema_version')
    if (@(Compare-Object $cfgFields $wanted).Count -ne 0 -or $cfg.schema_version -ne 1) {
      throw '安装配置格式不符合契约。'
    }
    $checks.installed_config=$true
    $switch=Join-Path (Join-Path $root 'launcher') 'Switch-KiroCrew-Engine.cmd'
    Assert-Ordinary $switch 1048576
    $menu=[IO.File]::ReadAllText($switch)
    if ($menu -notmatch 'Switch-KiroCrew-Engine\.ps1' -or
        $menu -notmatch '-Target %TARGET%' -or
        $menu -notmatch '(?i)choice /C 120') {
      throw '安装后的无图标切换入口不符合契约。'
    }
    $checks.launcher_menu=$true
  }
} catch { $failure=$_.Exception.Message }
# Write no paths, credentials, account identifiers, model IDs, sessions or raw CLI output.
$result=[ordered]@{
  schema_version=1
  kind='byo_055_windows_package_preflight'
  outcome=$(if ($failure) {'FAIL'} else {'PASS'})
  checks=$checks
  failure_code=$(if (-not $failure) {'NONE'} elseif ($failure -match 'Python') {'PYTHON_PRESENT'}
    elseif ($failure -match 'SHA256|清单') {'INTEGRITY_OR_MANIFEST'}
    elseif ($failure -match 'EXE|acp --help|--version') {'EXE_SMOKE'}
    elseif ($failure -match '切换入口|安装配置') {'INSTALL_STATE'} else {'PREFLIGHT'})
  real_crew_gui_accepted=$false
  note='PASS 仅表示 EXE 与可选安装状态的本机检查通过，不证明 KiroCrew RC1 ACP/Bot/Stop/权限已通过。'
}
$reportDir=Join-Path $root 'verification'
if (-not (Test-Path -LiteralPath $reportDir)) { [void](New-Item -ItemType Directory -Path $reportDir -Force) }
$info=Get-Item -LiteralPath $reportDir -Force
if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw '验收报告目录为链接，拒绝写入。' }
$reportName='A-preflight-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') + '-' + [guid]::NewGuid().ToString('N') + '.json'
$destination=Join-Path $reportDir $reportName
$encoder=New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText($destination,($result | ConvertTo-Json -Depth 8),$encoder)
Write-Host "Windows 启动工具预检结果：$($result.outcome)。报告：$destination"
if ($failure) { Write-Error "验收失败：$failure"; exit 1 }
Write-Host '预检通过；Windows KiroCrew RC1 真正会话 E2E 仍需另行验收。'
