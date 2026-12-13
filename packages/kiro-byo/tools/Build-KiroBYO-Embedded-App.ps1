# Build-machine ONLY. Produces a Windows KiroCrew App ZIP containing the real
# Windows ACP executable. Never run on the ordinary user's machine.
# Do not write the KiroCrew install tree or real BYO account/session data.
[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
  throw '必须在真实 Windows 构建机运行；Linux/交叉构建不能假冒 Windows EXE。'
}
if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA 不可用。' }
$root=[IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'KiroBYO'))
if (Test-Path -LiteralPath $root) {
  $i=Get-Item -LiteralPath $root -Force
  if (($i.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'BYO 目标目录是重解析链接。' }
}
$source=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$build=Join-Path $root ('embedded-app-build-'+[guid]::NewGuid().ToString('N'))
$core=Join-Path $build 'Core'
$exeOut=Join-Path $build 'bin'
$dist=Join-Path $build 'dist'
$finalDir=Join-Path $root 'dist'
[void](New-Item -ItemType Directory -Path $build -Force)
try {
  if (-not (Get-Command py.exe -ErrorAction SilentlyContinue)) { throw 'Windows 构建机需要 Python 3，普通使用者不需要。' }
  # Source is copied; final release builder filters mutable config/data/tests.
  Copy-Item -LiteralPath $source -Destination $core -Recurse -Force
  [void](New-Item -ItemType Directory -Path $exeOut -Force)
  & (Join-Path $source 'tools\Build-Windows-ACP-Exe.ps1') -OutputDir $exeOut
  if (-not $?) { throw 'Windows ACP EXE 构建失败，停止打包。' }
  $exe=Join-Path $exeOut 'kiro-byo-acp.exe'
  if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw '未生成 kiro-byo-acp.exe。' }
  $version=@(& $exe --version 2>&1) -join ' '
  if ($LASTEXITCODE -ne 0 -or $version -notmatch '0\.5\.5') { throw 'EXE --version 验证失败。' }
  & $exe acp --help | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'EXE acp --help 验证失败。' }
  $native=Join-Path $core 'native'
  if (Test-Path -LiteralPath $native) { throw '源码带有 native 预构建目录，拒绝混入旧 EXE。' }
  [void](New-Item -ItemType Directory -Path $native -Force)
  Copy-Item -LiteralPath $exe -Destination (Join-Path $native 'kiro-byo-acp.exe')
  $sha=(Get-FileHash -LiteralPath (Join-Path $native 'kiro-byo-acp.exe') -Algorithm SHA256).Hash.ToLowerInvariant()
  $meta=[ordered]@{schema_version=1;file='kiro-byo-acp.exe';version='0.5.5';sha256=$sha;
                   build_source='Build-Windows-ACP-Exe.ps1';official_signed=$false}
  $meta | ConvertTo-Json -Compress | Set-Content -LiteralPath (Join-Path $native 'BYO-ACP-BUILD.json') -Encoding UTF8
  & py -3 (Join-Path $core 'scripts\build_release.py') --output-dir $dist
  if ($LASTEXITCODE -ne 0) { throw 'App ZIP 构建失败。' }
  $app=Join-Path $dist 'Kiro_BYO_0.5.5-release.zip'
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  $archive=[IO.Compression.ZipFile]::OpenRead($app)
  try {
    $names=@($archive.Entries | ForEach-Object { $_.FullName })
    foreach ($path in @('Kiro BYO/native/kiro-byo-acp.exe','Kiro BYO/native/BYO-ACP-BUILD.json')) {
      if (-not ($names -ccontains $path)) { throw "Windows App ZIP 缺少运行组件：$path" }
    }
  } finally { $archive.Dispose() }
  [void](New-Item -ItemType Directory -Path $finalDir -Force)
  $out=Join-Path $finalDir 'BYO_Core_Windows_candidate.zip'
  if (Test-Path -LiteralPath $out) { throw "已有候选包，拒绝覆盖：$out" }
  Copy-Item -LiteralPath $app -Destination $out
  Write-Host "已生成 Windows App 候选：$out"
  Write-Host "随包 EXE SHA256：$sha"
  Write-Host '官方签名：无。RC1 宿主自动重启、实际 ACP 会话、无 Python 安装仍未获验证。'
} finally {
  if (Test-Path -LiteralPath $build) { Remove-Item -LiteralPath $build -Recurse -Force }
}
