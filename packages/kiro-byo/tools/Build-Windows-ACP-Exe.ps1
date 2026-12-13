<#
.SYNOPSIS
  Optional Windows-native onefile kiro-byo-acp.exe build, no Crew Python needed.
.DESCRIPTION
  Requires a standalone Python environment with project dependencies and
  PyInstaller installed; never writes into KiroCrew or user BYO data.
  The generated EXE must undergo the actual RC1 GUI/Bot/approval smoke checks.
#>
[CmdletBinding()]
param([string]$OutputDir = '')
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$entry = Join-Path $PSScriptRoot 'kiro_byo_acp_entry.py'
if (-not (Test-Path -LiteralPath (Join-Path $root 'pyproject.toml') -PathType Leaf)) {
  throw 'Run from an extracted full source package with pyproject.toml present'
}
if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required for isolated Windows build' }
$byoRoot = Join-Path $env:LOCALAPPDATA 'KiroBYO'
if (-not $OutputDir) { $OutputDir = Join-Path $byoRoot 'bin' }
$OutputDir = [IO.Path]::GetFullPath($OutputDir)
if (-not $OutputDir.StartsWith([IO.Path]::GetFullPath($byoRoot) + [IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) {
  throw 'OutputDir must remain inside LOCALAPPDATA\KiroBYO; refuse writing outside BYO ownership'
}
$work = Join-Path $byoRoot ('build-work\kiro-byo-pyinstaller-' + [guid]::NewGuid().ToString('N'))
if ($work.StartsWith($root + [IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) {
  throw 'Source root cannot contain the BYO build-work directory (would recurse).'
}
foreach ($candidate in @($byoRoot, (Split-Path -Parent $OutputDir))) {
  if (Test-Path -LiteralPath $candidate) {
    $info=Get-Item -LiteralPath $candidate -Force
    if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
      throw "Refusing linked BYO build/output folder: $candidate"
    }
  }
}
[void](New-Item -ItemType Directory -Path $work -Force)
try {
  # Build from an isolated COPY inside BYO ownership. build_release.py mutates
  # BUILD_INFO in its own root; never mutate the extracted user source checkout.
  $isolated = Join-Path $work 'core-source'
  [void](New-Item -ItemType Directory -Path $isolated -Force)
  foreach ($item in @(Get-ChildItem -LiteralPath $root -Force | Where-Object { $_.Name -notin @('.git','dist','windows-dist','__pycache__','.pytest_cache') })) {
    Copy-Item -LiteralPath $item.FullName -Destination $isolated -Recurse -Force
  }
  $entry = Join-Path $isolated 'tools\kiro_byo_acp_entry.py'
  Push-Location $isolated
  $oldPythonPath = [Environment]::GetEnvironmentVariable('PYTHONPATH', 'Process')
  $oldPyInstallerConfig = [Environment]::GetEnvironmentVariable('PYINSTALLER_CONFIG_DIR','Process')
  $env:PYINSTALLER_CONFIG_DIR = Join-Path $work 'pyinstaller-cache'
  try {
    # Build from the *public App* runtime, not the development Source tree.
    # Otherwise --collect-data/submodules silently embeds retired Crew patch
    # helpers and historical Tiga/Dyna policy JSONs in the Windows EXE.
    $releaseStage = Join-Path $work 'public-release'
    & py -3 (Join-Path $isolated 'scripts/build_release.py') --skip-wheel --output-dir $releaseStage
    if ($LASTEXITCODE -ne 0) { throw 'Public runtime staging failed; refuse unfiltered EXE' }
    $releaseArchives = @(Get-ChildItem -LiteralPath $releaseStage -Filter '*-release.zip' -File)
    if ($releaseArchives.Count -ne 1) { throw 'Expected exactly one verified public App ZIP' }
    $stageExtract = Join-Path $work 'extracted-runtime'
    Expand-Archive -LiteralPath $releaseArchives[0].FullName -DestinationPath $stageExtract -Force
    $publicSource = Join-Path (Join-Path $stageExtract 'Kiro BYO') 'src'
    $publicPackage = Join-Path $publicSource 'kiro_byo'
    if (-not (Test-Path -LiteralPath (Join-Path $publicPackage '__init__.py') -PathType Leaf)) {
      throw 'Public Python package was not staged'
    }
    foreach ($forbidden in @('policy_packs/tiga.json', 'policy_packs/dyna.json', 'gaia_rsi.py', 'rsi_views.py', 'crew_current_patch.py')) {
      if (Test-Path -LiteralPath (Join-Path $publicPackage $forbidden.Replace('/', [IO.Path]::DirectorySeparatorChar))) {
        throw "Unfiltered runtime file in Windows bundle staging: $forbidden"
      }
    }
    $env:PYTHONPATH = if ($oldPythonPath) {
      $publicSource + [IO.Path]::PathSeparator + $oldPythonPath
    } else { $publicSource }
    # Confirm the build interpreter actually imports the filtered package,
    # not a stale installed wheel carrying archived strategy resources.
    $resolvedModule = & py -3 -c 'import pathlib,kiro_byo;print(pathlib.Path(kiro_byo.__file__).resolve())'
    $expectedModule = [IO.Path]::GetFullPath((Join-Path $publicPackage '__init__.py'))
    if ($LASTEXITCODE -ne 0 -or -not $resolvedModule -or
        [IO.Path]::GetFullPath(([string]$resolvedModule).Trim()) -ine $expectedModule) {
      throw 'Python interpreter did not import the filtered public Kiro BYO package'
    }
    & py -3 -m PyInstaller --noconfirm --clean --onefile --console `
      --name 'kiro-byo-acp' --paths $publicSource `
      --collect-data kiro_byo --collect-submodules kiro_byo `
      --workpath (Join-Path $work 'build') --specpath $work `
      --distpath $OutputDir $entry
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed; check Python, aiohttp, and PyInstaller prerequisites' }
  } finally {
    [Environment]::SetEnvironmentVariable('PYTHONPATH', $oldPythonPath, 'Process')
    [Environment]::SetEnvironmentVariable('PYINSTALLER_CONFIG_DIR', $oldPyInstallerConfig, 'Process')
    Pop-Location
  }
} finally {
  if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
}
$exe = Join-Path $OutputDir 'kiro-byo-acp.exe'
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw 'Expected Windows EXE was not emitted' }
& $exe --version
if ($LASTEXITCODE -ne 0) { throw 'Built EXE --version smoke failed' }
& $exe acp --help | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Built EXE acp --help smoke failed' }
# The onefile binary must speak ACP, not merely print --help. The smoke
# harness creates a synthetic profile and never accesses real user data.
& (Join-Path $PSScriptRoot 'Smoke-ACP-Protocol-Windows.ps1') -ByoAcpExe $exe
if (-not $?) { throw 'Standalone ACP protocol smoke failed' }
Write-Host "Windows ACP candidate: $exe"
Write-Host 'NOT release approved: run RC1 prerequisite, Agent, MCP and host permission E2E tests.'
