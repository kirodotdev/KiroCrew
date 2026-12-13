<#
.SYNOPSIS
  在真实 Windows 构建机生成内含 kiro-byo-acp.exe 的普通用户启动工具 ZIP。
.DESCRIPTION
  本脚本属于构建侧，不在普通用户机器执行。需要 Windows Python 3 + PyInstaller。
  先调用 Build-Windows-ACP-Exe.ps1，再检查 --version / acp --help / ACP smoke，
  为 EXE 生成 SHA256 清单，最终生成不含源码、密钥和用户数据的 ZIP。
  构建目录及输出目录全部位于 %LOCALAPPDATA%\KiroBYO 下。
#>
[CmdletBinding()]
param([string]$OutputDir = '')
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSEdition -eq 'Core' -and -not $IsWindows) {
  # On Windows PowerShell 5.1, $IsWindows is unavailable; don't depend on it.
  throw '必须在 Windows 构建机运行，不能跨平台伪造 Windows EXE。'
}
if (-not $env:LOCALAPPDATA) { throw '缺少 LOCALAPPDATA，拒绝在未知目录生成安装包。' }
$root=[IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'KiroBYO'))
if (-not $OutputDir) { $OutputDir=Join-Path $root 'dist' }
$targetDir=[IO.Path]::GetFullPath($OutputDir)
if (-not $targetDir.StartsWith($root + [IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) {
  throw '输出必须位于 LOCALAPPDATA\KiroBYO，拒绝写入 KiroCrew 或其他目录。'
}
$buildDir=Join-Path $root ('launcher-package-' + [guid]::NewGuid().ToString('N'))
$stage=Join-Path $buildDir 'stage'
$exeOut=Join-Path $buildDir 'bin'
$scriptNames=@(
  'Setup-KiroBYO.cmd','Setup-KiroBYO.ps1','Switch-KiroCrew-Engine.ps1','Switch-KiroCrew-Engine.cmd',
  'Uninstall-KiroBYO.cmd','Uninstall-KiroBYO.ps1','Native-Launcher-Common.ps1',
  'Start-KiroCrew-BYO.ps1','Start-KiroCrew-BYO.cmd','Start-KiroCrew-Official.ps1',
  'Launch-KiroCrew-With-BYO.ps1','Configure-KiroCrew-BYO-Native.ps1',
  'Remove-BYO-Native-Setup.ps1','Test-KiroBYO-Windows-Package.ps1'
)
[void](New-Item -ItemType Directory -Path $stage -Force)
[void](New-Item -ItemType Directory -Path $exeOut -Force)
try {
  Write-Host '开始在 Windows 构建机生成过滤后的 BYO ACP 独立 EXE。'
  & (Join-Path $PSScriptRoot 'Build-Windows-ACP-Exe.ps1') -OutputDir $exeOut
  if (-not $?) { throw 'Windows ACP 构建或协议烟雾测试未通过。' }
  $exe=Join-Path $exeOut 'kiro-byo-acp.exe'
  if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw 'Windows 构建脚本未输出 EXE。' }
  $version=@(& $exe --version 2>&1) -join ' '
  if ($LASTEXITCODE -ne 0 -or $version -notmatch '0\.5\.5') { throw 'Windows EXE --version 检查不通过。' }
  & $exe acp --help | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'Windows EXE acp --help 检查不通过。' }
  Copy-Item -LiteralPath $exe -Destination (Join-Path $stage 'kiro-byo-acp.exe')
  foreach ($name in $scriptNames) {
    $path=Join-Path $PSScriptRoot $name
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "缺少启动脚本 $name" }
    Copy-Item -LiteralPath $path -Destination (Join-Path $stage $name)
  }
  $doc=Join-Path $PSScriptRoot '..\docs\INSTALLATION.md'
  if (-not (Test-Path -LiteralPath $doc -PathType Leaf)) { throw '缺少中文用户说明。' }
  Copy-Item -LiteralPath $doc -Destination (Join-Path $stage '使用说明.md')
  $hash=(Get-FileHash -LiteralPath (Join-Path $stage 'kiro-byo-acp.exe') -Algorithm SHA256).Hash.ToLowerInvariant()
  $meta=[ordered]@{
    schema_version=1
    file='kiro-byo-acp.exe'
    version='0.5.5'
    sha256=$hash
    build_source='Build-Windows-ACP-Exe.ps1'
    official_signed=$false
  }
  $meta | ConvertTo-Json -Compress | Set-Content -LiteralPath (Join-Path $stage 'BYO-ACP-BUILD.json') -Encoding UTF8
  # The same PowerShell 5.1-only preflight runs on builder and no-Python target.
  & (Join-Path $stage 'Test-KiroBYO-Windows-Package.ps1') -PackageDir $stage
  if (-not $?) { throw '阶段目录的 EXE/清单/CLI 自测不通过，拒绝打包。' }
  # Archive contains only the known executable/scripts + the locally generated evidence manifest.
  $names=@(Get-ChildItem -LiteralPath $stage -File | ForEach-Object { $_.Name })
  $expected=@($scriptNames + @('kiro-byo-acp.exe','使用说明.md','BYO-ACP-BUILD.json'))
  if (@(Compare-Object ($names | Sort-Object) ($expected | Sort-Object)).Count -ne 0) {
    throw '构建目录包含未知或缺失文件；拒绝打包。'
  }
  [void](New-Item -ItemType Directory -Path $targetDir -Force)
  $destination=Join-Path $targetDir 'BYO_Windows_启动工具.zip'
  if (Test-Path -LiteralPath $destination) {
    throw "目标 ZIP 已存在，不自动覆盖历史交付：$destination"
  }
  Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $destination -CompressionLevel Optimal
  # Explicitly validate the output through .NET ZipFile rather than trusting success output.
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  $archive=[IO.Compression.ZipFile]::OpenRead($destination)
  try {
    $got=@($archive.Entries | Where-Object { $_.Name } | ForEach-Object { $_.FullName })
    if (@(Compare-Object ($got | Sort-Object) ($expected | Sort-Object)).Count -ne 0) {
      throw '生成 ZIP 的文件列表与预期不符。'
    }
  } finally { $archive.Dispose() }
  Write-Host "Windows 预构建候选包：$destination"
  Write-Host "kiro-byo-acp.exe SHA256: $hash"
  Write-Host '此 EXE 未获官方代码签名或 KiroCrew RC1 GUI 信任认证；需要在无 Python 的 Windows 机器实测。'
} finally {
  if (Test-Path -LiteralPath $buildDir) { Remove-Item -LiteralPath $buildDir -Recurse -Force }
}
