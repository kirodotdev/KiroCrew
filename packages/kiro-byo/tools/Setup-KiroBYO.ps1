<#
.SYNOPSIS
  BYO 0.5.5 Windows 零补丁一键设置向导（简体中文）。
.DESCRIPTION
  自动寻找桌面 Crew、官方 kiro-cli、BYO ACP EXE，并运行现有 Configure 脚本。
  启动配置/脚本只写入 %LOCALAPPDATA%\KiroBYO；不创建桌面图标或快捷方式。
  随安装工具提供的已校验 Windows ACP EXE 优先使用；不要求普通用户安装 Python。
  从源码构建仅供明确指定 -BuildFromSource 的高级用户使用。
  本向导不修改 Crew 配置、源码、注册表或全局环境变量。
#>
[CmdletBinding()]
param(
  [string]$KiroCrewExe='', [string]$RealKiroCliExe='', [string]$ByoAcpExe='',
  [string]$ByoHome='', [string]$SourceCoreDir='', [string]$Agent='kirocrew',
  [switch]$Replace, [switch]$BuildFromSource
)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Native-Launcher-Common.ps1')
function Find-Executable([string]$Label,[string[]]$Candidates,[string[]]$Commands) {
  foreach ($raw in $Candidates) {
    if (-not $raw -or -not [IO.Path]::IsPathRooted($raw)) { continue }
    if (Test-Path -LiteralPath $raw -PathType Leaf) {
      Assert-BYOOrdinaryFile $raw 1073741824
      Write-Host "找到 $Label : $raw"
      return [IO.Path]::GetFullPath($raw)
    }
  }
  foreach ($name in $Commands) {
    $result = Get-Command $name -ErrorAction SilentlyContinue | Where-Object { $_.CommandType -eq 'Application' } | Select-Object -First 1
    if ($null -ne $result -and $result.Source -and (Test-Path -LiteralPath $result.Source -PathType Leaf)) {
      $candidate = [IO.Path]::GetFullPath([string]$result.Source)
      Assert-BYOOrdinaryFile $candidate 1073741824
      Write-Host "找到 $Label : $candidate"
      return $candidate
    }
  }
  return ''
}
function Assert-BYOBundledManifest([string]$Exe,[string]$Manifest) {
  Assert-BYOOrdinaryFile $Exe 1073741824
  Assert-BYOOrdinaryFile $Manifest 16384
  $meta=Get-Content -LiteralPath $Manifest -Raw -Encoding UTF8 | ConvertFrom-Json
  $fields=@($meta.PSObject.Properties.Name | Sort-Object)
  $expected=@('build_source','file','official_signed','schema_version','sha256','version')
  if (@(Compare-Object $fields $expected).Count -ne 0 -or
      $meta.schema_version -ne 1 -or $meta.file -cne 'kiro-byo-acp.exe' -or
      $meta.version -cne '0.5.5' -or $meta.official_signed -ne $false -or
      [string]$meta.sha256 -cnotmatch '^[a-f0-9]{64}$' -or
      $meta.build_source -cne 'Build-Windows-ACP-Exe.ps1') {
    throw '随包 BYO EXE 的构建清单无效；拒绝导入未知可执行文件。'
  }
  $digest=(Get-FileHash -LiteralPath $Exe -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($digest -cne [string]$meta.sha256) { throw '随包 BYO EXE 的 SHA256 与清单不符；拒绝继续。' }
}
function Test-BYOAcpExecutable([string]$Exe) {
  Assert-BYOOrdinaryFile $Exe 1073741824
  try {
    $version = & $Exe --version 2>&1
    if ($LASTEXITCODE -ne 0 -or -not ((@($version) -join ' ') -match '0\.5\.5')) {
      throw '--version 未正常返回 BYO 0.5.5。'
    }
    & $Exe acp --help | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'acp --help 返回失败。' }
  } catch {
    throw "BYO ACP EXE 运行检测失败（--version / acp --help）：$($_.Exception.Message)。请重新获取已校验的 Windows 安装工具。"
  }
  Write-Host "BYO ACP EXE 预检通过：$Exe（不代表宿主 ACP 会话已生效）"
}
function Install-BYOBundledAcp([string]$BundleExe,[string]$BridgeRoot,[switch]$AllowReplace) {
  # Keep the executable under BYO ownership. The user may delete the unpacked ZIP later.
  $bin=Join-Path $BridgeRoot 'bin'
  Assert-LocalNoLink $bin
  [void](New-Item -ItemType Directory -Path $bin -Force)
  $target=Join-Path $bin 'kiro-byo-acp.exe'
  $wanted=(Get-FileHash -LiteralPath $BundleExe -Algorithm SHA256).Hash
  if (Test-Path -LiteralPath $target -PathType Leaf) {
    Assert-BYOOrdinaryFile $target 1073741824
    $existing=(Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
    if ($existing -eq $wanted) { Test-BYOAcpExecutable $target; return $target }
    if (-not $AllowReplace) {
      throw '本机已有不同的 BYO ACP EXE。为了避免覆盖运行中的引擎，需先退出 KiroCrew 并使用 -Replace 明确确认更新。'
    }
    if (Get-Process -Name 'KiroCrew' -ErrorAction SilentlyContinue) {
      throw '检测到 KiroCrew 正在运行；拒绝覆盖正在使用的 BYO ACP EXE。请先正常退出。'
    }
  }
  $tmp=Join-Path $bin ([IO.Path]::GetRandomFileName())
  try {
    Copy-Item -LiteralPath $BundleExe -Destination $tmp -ErrorAction Stop
    if ((Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash -ne $wanted) {
      throw 'BYO ACP EXE 写入 BYO 数据目录后校验失败。'
    }
    if (Test-Path -LiteralPath $target -PathType Leaf) {
      # Atomic same-volume replacement; preserves old EXE if the operation fails.
      [IO.File]::Replace($tmp,$target,$null)
    } else { Move-Item -LiteralPath $tmp -Destination $target -ErrorAction Stop }
  } finally { if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force } }
  Test-BYOAcpExecutable $target
  return $target
}
function Assert-LocalNoLink([string]$Dir) {
  $parent=Split-Path -Parent $Dir
  if (Test-Path -LiteralPath $parent -PathType Container) {
    $info=Get-Item -LiteralPath $parent -Force
    if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "父目录是链接，拒绝写入：$parent" }
  }
  if (Test-Path -LiteralPath $Dir) {
    $info=Get-Item -LiteralPath $Dir -Force
    if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "拒绝写入链接目录：$Dir" }
  }
}
try {
  if ($Agent -notmatch '^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$') { throw 'Agent 名称非法。' }
  $root=Get-BYOBridgeDir
  $toolsDir=Join-Path $root 'launcher'
  Assert-LocalNoLink $toolsDir
  Write-Host '=== Kiro BYO 一键设置（零 KiroCrew 源码补丁） ==='
  $crewCandidates=@($KiroCrewExe)
  if ($env:LOCALAPPDATA) { $crewCandidates+=Join-Path $env:LOCALAPPDATA 'Programs\KiroCrew\KiroCrew.exe' }
  if ($env:ProgramFiles) { $crewCandidates+=Join-Path $env:ProgramFiles 'KiroCrew\KiroCrew.exe' }
  if (${env:ProgramFiles(x86)}) { $crewCandidates+=Join-Path ${env:ProgramFiles(x86)} 'KiroCrew\KiroCrew.exe' }
  $crew=Find-Executable 'KiroCrew 桌面程序' $crewCandidates @('KiroCrew.exe')
  if (-not $crew) { throw '未找到 KiroCrew.exe。请使用 -KiroCrewExe 指定安装位置，不会修改宿主。' }
  $officialCandidates=@($RealKiroCliExe)
  if ($env:LOCALAPPDATA) {
    $officialCandidates+=Join-Path $env:LOCALAPPDATA 'Programs\Kiro\bin\kiro-cli.exe'
    $officialCandidates+=Join-Path $env:LOCALAPPDATA 'kiro-cli\bin\kiro-cli.exe'
  }
  if ($env:USERPROFILE) { $officialCandidates+=Join-Path $env:USERPROFILE '.kiro\bin\kiro-cli.exe' }
  $official=Find-Executable '官方 Kiro CLI' $officialCandidates @('kiro-cli.exe')
  if (-not $official) { throw '未找到官方 kiro-cli.exe。请先安装并登录官方 CLI，或用 -RealKiroCliExe 指定绝对路径。' }
  # 1) Bundled EXE (top-level in the portable ZIP) always takes priority.
  $bundleExe=Join-Path $PSScriptRoot 'kiro-byo-acp.exe'
  $bundleManifest=Join-Path $PSScriptRoot 'BYO-ACP-BUILD.json'
  if ((Test-Path -LiteralPath $bundleExe) -or (Test-Path -LiteralPath $bundleManifest)) {
    if (-not (Test-Path -LiteralPath $bundleExe -PathType Leaf) -or
        -not (Test-Path -LiteralPath $bundleManifest -PathType Leaf)) {
      throw '随包 EXE 或 SHA256 构建清单缺失，压缩包不完整。请重新获取安装工具。'
    }
    Assert-BYOBundledManifest $bundleExe $bundleManifest
    Test-BYOAcpExecutable $bundleExe
    $byo=Install-BYOBundledAcp $bundleExe $root -AllowReplace:$Replace
  } else {
    # 2) Explicit/system EXE only if this is not a bundled portable distribution.
    $byoCandidates=@($ByoAcpExe,(Join-Path $root 'bin\kiro-byo-acp.exe'),
      (Join-Path $PSScriptRoot '..\windows-dist\kiro-byo-acp.exe'))
    $byo=Find-Executable 'BYO ACP 程序' $byoCandidates @('kiro-byo-acp.exe')
  }
  if (-not $byo) {
    if (-not $BuildFromSource) {
      throw '没有找到 BYO ACP EXE。普通用户请使用内含 kiro-byo-acp.exe 的完整 Windows 启动工具包；源码构建仅供高级用户显式加 -BuildFromSource 使用。'
    }
    Write-Host '已启用高级选项 -BuildFromSource；准备在此 Windows 机器上构建 ACP EXE。'
    $source=$SourceCoreDir
    if (-not $source) { $source=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')) }
    if (-not (Test-Path -LiteralPath (Join-Path $source 'pyproject.toml') -PathType Leaf)) {
      throw '当前是精简 App 包，不包含构建用 pyproject.toml。请解压 BYO_Source.zip，然后以 -SourceCoreDir 指向其中的 Core 文件夹。'
    }
    $builder=Join-Path $source 'tools\Build-Windows-ACP-Exe.ps1'
    if (-not (Test-Path -LiteralPath $builder -PathType Leaf)) { throw '完整 Core 源码缺少构建脚本。' }
    if (-not (Get-Command py.exe -ErrorAction SilentlyContinue)) { throw '构建 EXE 需要 Windows Python 3 及 PyInstaller；未找到 py.exe。' }
    [void](New-Item -ItemType Directory -Path (Join-Path $root 'bin') -Force)
    & $builder -OutputDir (Join-Path $root 'bin')
    if (-not $?) { throw 'BYO ACP EXE 构建失败，尚未安装。请检查 Python 依赖及错误输出。' }
    $byo=Find-Executable '新构建的 BYO ACP' @((Join-Path $root 'bin\kiro-byo-acp.exe')) @()
    if (-not $byo) { throw '构建脚本未输出预期的 kiro-byo-acp.exe。' }
  }
  # Never infer a working ACP engine from an unchecked system executable.
  Test-BYOAcpExecutable $byo
  $home=$ByoHome
  if (-not $home -and $env:KIRO_BYO_HOME) { $home=$env:KIRO_BYO_HOME }
  $cfgFile=Join-Path $root 'native-launch.json'
  if (-not $home -and (Test-Path -LiteralPath $cfgFile -PathType Leaf)) {
    Assert-BYOOrdinaryFile $cfgFile
    $previous=Get-Content -LiteralPath $cfgFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($previous.schema_version -eq 1 -and $previous.byo_home) { $home=[string]$previous.byo_home }
  }
  if (-not $home) { $home=$root }
  if (-not [IO.Path]::IsPathRooted($home) -or -not (Test-Path -LiteralPath $home -PathType Container)) {
    throw "BYO 数据目录不存在：$home。请先从现有安装中选择真实 BYO_HOME，不能用空目录假冒现有 Provider 数据。"
  }
  Write-Host "BYO 数据目录（只引用，不迁移）：$home"
  # Configure performs strict checks and doctor BEFORE committing launch config.
  & (Join-Path $PSScriptRoot 'Configure-KiroCrew-BYO-Native.ps1') `
    -KiroCrewExe $crew -ByoAcpExe $byo -RealKiroCliExe $official `
    -ByoHome $home -Agent $Agent -Replace:$Replace
  if (-not $?) { throw '安装预检未通过，启动配置未完成。' }
  $nameList=@('Native-Launcher-Common.ps1','Switch-KiroCrew-Engine.ps1',
    'Start-KiroCrew-BYO.ps1','Start-KiroCrew-Official.ps1','Launch-KiroCrew-With-BYO.ps1',
    'Configure-KiroCrew-BYO-Native.ps1', 'Remove-BYO-Native-Setup.ps1',
    'Uninstall-KiroBYO.ps1', 'Uninstall-KiroBYO.cmd', 'Setup-KiroBYO.ps1', 'Setup-KiroBYO.cmd',
    'Switch-KiroCrew-Engine.cmd')
  [void](New-Item -ItemType Directory -Path $toolsDir -Force)
  foreach ($name in $nameList) {
    $from=Join-Path $PSScriptRoot $name
    $to=Join-Path $toolsDir $name
    Assert-BYOOrdinaryFile $from 1048576
    if (Test-Path -LiteralPath $to) { Assert-BYOOrdinaryFile $to 1048576 }
    Copy-Item -LiteralPath $from -Destination $to -Force
  }
  Write-Host '设置完成：未创建任何桌面图标或快捷方式。'
  Write-Host ("需要切换引擎时，双击：" + (Join-Path $toolsDir 'Switch-KiroCrew-Engine.cmd'))
  Write-Host '切换会先确认、请求正常退出旧 Crew、再启动目标；不会强杀。'
  Write-Host '注意：doctor 通过只能证明本机前置检查；实际 ACP 连接、Bot/Stop 和权限仍须 Windows RC1 会话验收。'
} catch {
  $detail=$_.Exception.Message
  $hint='请检查三处程序路径、Agent 和 BYO 数据目录。'
  if ($detail -match '(?i)whoami|login|sign in') { $hint='官方 Kiro CLI 登录状态未通过，请先在官方 CLI 完成登录。' }
  elseif ($detail -match '(?i)agent validate|saved agent') { $hint='保存的 Agent 未找到或验证失败，请先在官方 Kiro 环境完成 Agent 设置。' }
  elseif ($detail -match '(?i)doctor|provider|projection') { $hint='BYO doctor/Provider 预检未通过，旧配置没有被确认生效。' }
  elseif ($detail -match '(?i)pyinstaller|python|py.exe|pyproject') { $hint='普通用户无需 Python；请下载附带 EXE 的完整安装工具包。源码构建仅供高级用户。' }
  elseif ($detail -match '(?i)sha256|随包|0.5.5|--version|acp --help') { $hint='随包的 Windows EXE 不完整或无法运行；请核对 SHA256 并重新获取安装工具包。' }
  Write-Error "BYO 设置中止：$hint 具体原因：$detail"
  exit 1
}
