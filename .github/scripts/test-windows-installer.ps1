param(
  [switch]$SkipGatewayValidation,
  # Floor for the precompiled startup modules the installed payload must carry.
  # 1000 describes the FULL release bundle (core + voice extras). A caller that
  # bundles a narrower payload passes its own measured floor rather than having
  # this assertion silently weakened for everyone: the defect it catches is
  # bytecode filtered out of the artifact, or the launcher redirecting imports
  # into an empty user cache, and both land near zero.
  [int]$MinStartupPycs = 1000
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
# A performance ceiling, deliberately tighter than the 300 s release smoke in
# scripts/smoke-windows-install.ps1. 45 green main runs (2026-10-03..04) installed
# in 39-98 s, median 60 s; 200 s is about twice the slowest, so a slow hosted
# runner alone does not fail it while a real installer slowdown still does.
$MaxInstallSeconds = 200
# Healthy boot on the runner is ~12-24 s (observed 2026-09-29). /api/ready does not await
# the Kiro CLI probe, but a tolerated probe timeout (_PROBE_TIMEOUT_SECS = 10 s in
# src/kiro_crew/kiro_prerequisite.py) still slowed one boot from 12.8 s to 30.1 s on the
# same sha (issue #11810). 24 s plus that ~17 s is ~41 s, rounded up to 50.
$MaxGatewayReadySeconds = 50

# `Stop-GatewayTree`, shared with `scripts/smoke-windows-install.ps1`. Both boot a
# gateway out of an installed tree and then uninstall it, so the teardown that makes
# the tree deletable must be ONE definition -- a second copy is how the two scripts
# came to disagree about whether ending the parent was enough.
. (Join-Path $PSScriptRoot ".." ".." "scripts" "windows-process-tree.ps1")

Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

public static class KiroInstallerCapture {
  [StructLayout(LayoutKind.Sequential)]
  public struct Rect {
    public int Left;
    public int Top;
    public int Right;
    public int Bottom;
  }

  [DllImport("user32.dll", SetLastError = true)]
  public static extern bool GetWindowRect(IntPtr handle, out Rect rect);

  [DllImport("user32.dll")]
  public static extern bool IsWindow(IntPtr handle);

  [DllImport("user32.dll")]
  public static extern bool IsWindowVisible(IntPtr handle);

  [DllImport("user32.dll")]
  public static extern IntPtr GetDlgItem(IntPtr dialog, int id);

  [DllImport("user32.dll")]
  public static extern bool PostMessage(IntPtr handle, uint message, IntPtr wParam, IntPtr lParam);

  // The temp directory exactly as the Win32 call returns it. NSIS sets TEMP
  // from this call, so it is the base of the uninstaller's move root. .NET's
  // Path.GetTempPath can expand an 8.3 user folder (RUNNER~1) to its long name,
  // which makes the same directory several characters longer.
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
  public static extern uint GetTempPathW(uint length, System.Text.StringBuilder buffer);
}
"@

# The NSIS wizard's Cancel button (IDCANCEL), a direct child of the wizard
# window; installer.nsh reaches the same control as `GetDlgItem $HWNDPARENT 2`.
$NsisWizardCancelId = 2

# Whether a handle is the NSIS wizard rather than the short-lived window NSIS
# shows before it. When the CRC pass over the exe takes longer than a second,
# NSIS shows an unowned "Verifying installer: N%" dialog (IDD_VERIFY, a single
# static text control) and destroys it once the pass ends. Process.MainWindowHandle
# reports that dialog as the main window while it exists, so a capture that takes
# the first non-zero handle can be handed a window that is already gone.
function Test-InstallerWizardWindow {
  param([IntPtr]$Handle)

  if ($Handle -eq [IntPtr]::Zero) {
    return $false
  }
  if (-not [KiroInstallerCapture]::IsWindowVisible($Handle)) {
    return $false
  }
  return [KiroInstallerCapture]::GetDlgItem($Handle, $NsisWizardCancelId) -ne [IntPtr]::Zero
}

function Save-InstallerWindow {
  param([IntPtr]$Handle, [string]$Path)

  $rect = New-Object KiroInstallerCapture+Rect
  if (-not [KiroInstallerCapture]::GetWindowRect($Handle, [ref]$rect)) {
    $win32Error = [System.Runtime.InteropServices.Marshal]::GetLastWin32Error()
    throw "Could not read the native installer bounds (Win32 error $win32Error)."
  }
  $width = $rect.Right - $rect.Left
  $height = $rect.Bottom - $rect.Top
  if ($width -le 0 -or $height -le 0) {
    throw "The native installer reported invalid bounds: ${width}x${height}."
  }

  $bitmap = New-Object System.Drawing.Bitmap $width, $height
  $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
  try {
    $graphics.CopyFromScreen($rect.Left, $rect.Top, 0, 0, $bitmap.Size)
    $bitmap.Save($Path)
  } finally {
    $graphics.Dispose()
    $bitmap.Dispose()
  }
}

function Find-InstallerRegistrations {
  param([string]$ExpectedDisplayName)

  $registrations = @()
  foreach ($location in @(
    @{
      Uninstall = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*"
      Install = "HKCU:\Software"
    },
    @{
      Uninstall = "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*"
      Install = "HKLM:\Software"
    },
    @{
      Uninstall = "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
      Install = "HKLM:\Software\WOW6432Node"
    }
  )) {
    foreach ($entry in Get-ItemProperty -Path $location.Uninstall -ErrorAction SilentlyContinue) {
      $displayName = $entry.PSObject.Properties["DisplayName"]
      if ($displayName -and $displayName.Value -eq $ExpectedDisplayName) {
        $registrations += [pscustomobject]@{
          Entry = $entry
          InstallRoot = $location.Install
        }
      }
    }
  }
  return @($registrations)
}

$dist = Join-Path (Get-Location) "dist"
$evidence = Join-Path (Get-Location) "runtime-evidence"
New-Item -ItemType Directory -Path $evidence -Force | Out-Null

$installers = @(
  Get-ChildItem -Path $dist -File -Filter "*.exe" |
    Where-Object { $_.Name -match "Setup" }
)
if ($installers.Count -ne 1) {
  throw "Expected exactly one Windows setup executable in $dist; found $($installers.Count)."
}

$installer = $installers[0]
$package = Get-Content (Join-Path (Get-Location) "package.json") -Raw | ConvertFrom-Json
$productName = $package.build.productName
$productFilenameProperty = $package.build.PSObject.Properties["productFilename"]
$productFilename = if ($productFilenameProperty -and $productFilenameProperty.Value) {
  $productFilenameProperty.Value
} else {
  $productName
}
if (-not $productName -or -not $productFilename) {
  throw "package.json must define an installer product name."
}
$expectedDisplayName = "$productName $($package.version)"

# Exercise the install-root ownership boundary with an existing directory. Keep
# the install on the local profile volume, not a synced workspace: OneDrive on a
# developer machine can recreate or hold files while NSIS removes them, which
# tests the sync client rather than the installer. Evidence still lives under
# the workspace for artifact upload. The /D argument must remain last for NSIS.
#
# The root is no deeper than the per-user default (`%LOCALAPPDATA%\Programs\
# <product>`), because the uninstaller is bound by MAX_PATH: NSIS deletes with
# plain Win32 calls, which refuse a path of 260 characters or more, and the
# bundle's deepest bytecode files sit ~190 characters below the install root,
# which on the runner's default root is a few characters under that limit. A
# deeper root leaves them behind on a limit the product does not promise to
# beat. `k-<pid>` matches the 8 characters of `Programs` up to a six-digit PID;
# the guard turns a longer one into a named failure.
$localAppData = [IO.Path]::GetFullPath($env:LOCALAPPDATA)
$requestedInstallRoot = Join-Path $localAppData "k-$PID"
$testInstallRoot = Join-Path $requestedInstallRoot $productFilename
$defaultInstallRoot = Join-Path $localAppData "Programs\$productFilename"
if ($testInstallRoot.Length -gt $defaultInstallRoot.Length) {
  throw "Installer test path is deeper than the per-user default: $testInstallRoot"
}
# A TREE, not one file. The boundary being tested is "the uninstaller removes the
# subdirectory it created and nothing else in the parent", and a single witness
# cannot distinguish that from a recursive delete that happens to spare one name.
# Two files at different depths plus the directory holding them can: a recursive
# sweep takes the nested one, and content is compared rather than mere existence
# so a file recreated empty is not mistaken for a survivor.
$sentinel = Join-Path $requestedInstallRoot "pre-existing-user-file.txt"
$sentinelBody = "must survive uninstall"
$sentinelDir = Join-Path $requestedInstallRoot "pre-existing-subdir"
$sentinelNested = Join-Path $sentinelDir "nested-user-file.txt"
$sentinelNestedBody = "must survive uninstall at depth"
New-Item -ItemType Directory -Path $requestedInstallRoot -Force | Out-Null
New-Item -ItemType Directory -Path $sentinelDir -Force | Out-Null
Set-Content -LiteralPath $sentinel -Value $sentinelBody -Encoding utf8NoBOM
Set-Content -LiteralPath $sentinelNested -Value $sentinelNestedBody -Encoding utf8NoBOM

function Assert-PreExistingTreeIntact {
  param([string]$Stage)

  if (-not (Test-Path -LiteralPath $sentinel -PathType Leaf)) {
    throw "$Stage removed a file that existed before setup started: $sentinel"
  }
  if ((Get-Content -LiteralPath $sentinel -Raw).Trim() -ne $sentinelBody) {
    throw "$Stage rewrote a pre-existing file instead of leaving it alone: $sentinel"
  }
  if (-not (Test-Path -LiteralPath $sentinelDir -PathType Container)) {
    throw "$Stage removed a directory that existed before setup started: $sentinelDir"
  }
  if (-not (Test-Path -LiteralPath $sentinelNested -PathType Leaf)) {
    throw "$Stage recursed into the parent and removed nested content: $sentinelNested"
  }
  if ((Get-Content -LiteralPath $sentinelNested -Raw).Trim() -ne $sentinelNestedBody) {
    throw "$Stage rewrote nested pre-existing content: $sentinelNested"
  }
}

# Capture the reverted native install-mode page as review evidence. This preview
# is closed before installation and is outside the performance measurement.
$preview = Start-Process -FilePath $installer.FullName -PassThru
$previewDeadline = [DateTime]::UtcNow.AddSeconds(30)
$wizardHandle = [IntPtr]::Zero
do {
  Start-Sleep -Milliseconds 250
  $preview.Refresh()
  if (-not $preview.HasExited -and (Test-InstallerWizardWindow $preview.MainWindowHandle)) {
    $wizardHandle = $preview.MainWindowHandle
  }
} while (-not $preview.HasExited -and $wizardHandle -eq [IntPtr]::Zero -and [DateTime]::UtcNow -lt $previewDeadline)
if ($preview.HasExited -or $wizardHandle -eq [IntPtr]::Zero) {
  throw "The native installer did not show its install-mode page."
}
# Let the page's fade-in finish, then confirm the wizard is still the window
# being captured: it is created once and lives until the installer exits, so a
# handle that no longer names a window here is a real failure, not a race.
Start-Sleep -Milliseconds 750
if (-not [KiroInstallerCapture]::IsWindow($wizardHandle)) {
  throw "The native installer closed its install-mode page before it could be captured."
}
Save-InstallerWindow $wizardHandle (Join-Path $evidence "native-install-mode.png")
Stop-Process -Id $preview.Id -Force
$preview.WaitForExit()

# A file can never be an install root. Exercise the failure path before the
# valid install creates a registration (registered updates intentionally retain
# their existing root).
$invalidInstallTarget = Join-Path $evidence "existing-install-file"
Set-Content -LiteralPath $invalidInstallTarget -Value "not a directory" -Encoding utf8NoBOM
$invalidProcess = Start-Process -FilePath $installer.FullName -ArgumentList @(
  "/S",
  "/currentuser",
  "/D=$invalidInstallTarget"
) -PassThru
if (-not $invalidProcess.WaitForExit(30000)) {
  Stop-Process -Id $invalidProcess.Id -Force -ErrorAction SilentlyContinue
  throw "Invalid file destination did not fail within 30 seconds."
}
$invalidProcess.Refresh()
if ($invalidProcess.ExitCode -ne 2) {
  throw "Invalid file destination exited with code $($invalidProcess.ExitCode); expected 2."
}
if (-not (Test-Path -LiteralPath $invalidInstallTarget -PathType Leaf)) {
  throw "Invalid destination handling removed the pre-existing file."
}

$timer = [System.Diagnostics.Stopwatch]::StartNew()
$process = Start-Process -FilePath $installer.FullName -ArgumentList @(
  "/S",
  "/currentuser",
  "/D=$requestedInstallRoot"
) -PassThru
if (-not $process.WaitForExit($MaxInstallSeconds * 1000)) {
  Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
  throw "Windows installation exceeded the $MaxInstallSeconds-second ceiling."
}
$timer.Stop()
$process.Refresh()
if ($process.ExitCode -ne 0) {
  throw "Windows installation exited with code $($process.ExitCode)."
}

$elapsed = [Math]::Round($timer.Elapsed.TotalSeconds, 2)
$timingFile = Join-Path $evidence "install-timing.txt"
Set-Content -Path $timingFile -Value "silent-install-seconds=$elapsed" -Encoding utf8NoBOM
Write-Host "Native silent install completed in $elapsed seconds."
if ($env:GITHUB_STEP_SUMMARY) {
  Add-Content -Path $env:GITHUB_STEP_SUMMARY -Value "Windows silent install: **$elapsed seconds** (ceiling: $MaxInstallSeconds seconds)."
}

$deadline = [DateTime]::UtcNow.AddSeconds(10)
$registrations = @()
do {
  $registrations = @(Find-InstallerRegistrations $expectedDisplayName)
  if ($registrations.Count -eq 0) {
    Start-Sleep -Milliseconds 250
  }
} while ($registrations.Count -eq 0 -and [DateTime]::UtcNow -lt $deadline)

if ($registrations.Count -ne 1) {
  throw "Expected one $productName registration after install; found $($registrations.Count)."
}
$registration = $registrations[0]
$installKey = Join-Path $registration.InstallRoot $registration.Entry.PSChildName
$installEntry = Get-ItemProperty -LiteralPath $installKey -ErrorAction Stop
$installLocationProperty = $installEntry.PSObject.Properties["InstallLocation"]
$installLocation = if ($installLocationProperty) { $installLocationProperty.Value } else { $null }
if (-not $installLocation -or -not (Test-Path -LiteralPath $installLocation -PathType Container)) {
  throw "The registered install location is missing."
}
$requestedInstallRootFull = [IO.Path]::GetFullPath($requestedInstallRoot).TrimEnd("\")
$installLocationFull = [IO.Path]::GetFullPath($installLocation).TrimEnd("\")
if ($installLocationFull -eq $requestedInstallRootFull) {
  throw "The installer claimed an existing directory instead of creating an owned product subdirectory."
}
Assert-PreExistingTreeIntact "The install"

$installedExecutable = Join-Path $installLocation "$productFilename.exe"
if (-not (Test-Path -LiteralPath $installedExecutable -PathType Leaf)) {
  throw "The installed application executable is missing: $installedExecutable"
}

if ($SkipGatewayValidation) {
  Write-Host "Skipping bundled gateway validation for the synthetic CI backend payload."
} else {
# Exercise the same bundled interpreter Electron launches, immediately after
# installation while Defender's post-install scanning is still active. The
# Windows package ships hash-based (unchecked) bytecode for the measured gateway
# import closure; this catches either those files being filtered out of the
# artifact or the launcher accidentally redirecting imports into an empty user
# cache again.
$backendRoot = Join-Path $installLocation "resources\backend-dist\kirocrew-backend"
$bundledPython = Join-Path $backendRoot "python.exe"
if (-not (Test-Path -LiteralPath $bundledPython -PathType Leaf)) {
  throw "The installed bundled Python is missing: $bundledPython"
}
$startupPycCount = @(
  Get-ChildItem -LiteralPath $backendRoot -Recurse -File -Filter "*.pyc"
).Count
if ($startupPycCount -lt $MinStartupPycs) {
  throw "Expected at least $MinStartupPycs precompiled startup modules; found $startupPycCount."
}

$portProbe = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
$portProbe.Start()
$gatewayPort = ([Net.IPEndPoint]$portProbe.LocalEndpoint).Port
$portProbe.Stop()
$gatewayHome = Join-Path $evidence "gateway-home-$PID"
$gatewayStdout = Join-Path $evidence "gateway-stdout.log"
$gatewayStderr = Join-Path $evidence "gateway-stderr.log"
New-Item -ItemType Directory -Path $gatewayHome -Force | Out-Null

# Point the ACP backend at the fake one that ships INSIDE the payload under test,
# so readiness needs no real model, no network and no sign-in. It must be a .cmd:
# KIROCREW_KIRO_BIN names something CreateProcess can run, and a .py would rely
# on a shebang, which Windows has no equivalent for. The shim runs the INSTALLED
# interpreter, so nothing outside the artifact is involved.
$fakeBackend = Join-Path $evidence "kiro-backend.cmd"
Set-Content -Encoding ascii -LiteralPath $fakeBackend -Value @(
  '@echo off',
  "`"$bundledPython`" -s -m kiro_crew.testing.fake_acp_backend %*"
)

$savedGatewayEnv = @{
  KIROCREW_HOME = $env:KIROCREW_HOME
  KIROCREW_PROJECT_DIR = $env:KIROCREW_PROJECT_DIR
  KIRO_HOME = $env:KIRO_HOME
  KIROCREW_KIRO_BIN = $env:KIROCREW_KIRO_BIN
  KIROCREW_FAKE_ACP_TEST_MODE = $env:KIROCREW_FAKE_ACP_TEST_MODE
  KIROCREW_SKIP_MODEL_DOWNLOAD = $env:KIROCREW_SKIP_MODEL_DOWNLOAD
  PYTHONPYCACHEPREFIX = $env:PYTHONPYCACHEPREFIX
  PYTHONPATH = $env:PYTHONPATH
  PYTHONNOUSERSITE = $env:PYTHONNOUSERSITE
  PYTHONUTF8 = $env:PYTHONUTF8
  PYTHONIOENCODING = $env:PYTHONIOENCODING
}
$gatewayProcess = $null
$gatewayReady = $false
$gatewayExitedEarly = $false
$gatewayExitCode = $null
$gatewayTimer = [System.Diagnostics.Stopwatch]::StartNew()
try {
  $env:KIROCREW_HOME = $gatewayHome
  $env:KIROCREW_PROJECT_DIR = $installLocation
  $env:KIRO_HOME = Join-Path $gatewayHome "kiro"
  $env:KIROCREW_KIRO_BIN = $fakeBackend
  # Marks this as a test rig. It grants no launch privilege: the shim above is
  # exec'd by the ordinary in-place path like any other runnable file.
  $env:KIROCREW_FAKE_ACP_TEST_MODE = "1"
  # Embeddings are default-on; a ~610MB download inside a 50-second readiness
  # ceiling would fail the gate for a reason unrelated to the artifact.
  $env:KIROCREW_SKIP_MODEL_DOWNLOAD = "1"
  # Boot the way the packaged Windows app does: no cache prefix, so CPython reads
  # the `__pycache__` files shipped beside the bundled sources
  # (`website/electron/gateway-env.js`, `gatewayBytecodeEnvironment`, which sets
  # it empty; PowerShell cannot hold an empty variable, so it is removed). A set
  # prefix makes CPython ignore those caches and compile every module from
  # source, which measured 1.8x to 2.8x slower against the readiness ceiling.
  # Writes stay allowed, as in the app: modules outside the precompiled closure
  # write their `__pycache__` beside the bundled sources, and the uninstaller
  # removes the install directory recursively (`RMDir /r $INSTDIR` in
  # electron-builder's uninstaller.nsh; installer.nsh defines no
  # customRemoveFiles), so those files do not outlive the silent uninstall below.
  Remove-Item -Path Env:PYTHONPYCACHEPREFIX -ErrorAction SilentlyContinue
  $env:PYTHONPATH = $null
  $env:PYTHONNOUSERSITE = "1"
  $env:PYTHONUTF8 = "1"
  $env:PYTHONIOENCODING = "utf-8:backslashreplace"
  $gatewayProcess = Start-Process -FilePath $bundledPython -ArgumentList @(
    "-s", "-P", "-m", "kiro_crew", "gateway", "--no-open", "--port", "$gatewayPort"
  ) -WorkingDirectory $installLocation -RedirectStandardOutput $gatewayStdout `
    -RedirectStandardError $gatewayStderr -WindowStyle Hidden -PassThru

  do {
    try {
      $readyResponse = Invoke-WebRequest -UseBasicParsing `
        -Uri "http://127.0.0.1:$gatewayPort/api/ready" -TimeoutSec 1
      $gatewayReady = $readyResponse.StatusCode -eq 200
    } catch {
      $gatewayReady = $false
    }
    if (-not $gatewayReady) {
      Start-Sleep -Milliseconds 100
      $gatewayProcess.Refresh()
    }
  } while (
    -not $gatewayReady -and
    -not $gatewayProcess.HasExited -and
    $gatewayTimer.Elapsed.TotalSeconds -lt $MaxGatewayReadySeconds
  )
  # Read before the finally block ends the tree, so a failure can say whether the
  # gateway died or was still starting when the ceiling ran out.
  if (-not $gatewayReady -and $gatewayProcess.HasExited) {
    $gatewayExitedEarly = $true
    $gatewayExitCode = $gatewayProcess.ExitCode
  }
} finally {
  $gatewayTimer.Stop()
  # The gateway's CHILDREN are what block the uninstall, so end the TREE and then
  # wait for the install directory to be released -- not just for the parent to go.
  # A gateway spawns the ACP backend and the managed MCP servers, and every one of
  # them runs the BUNDLED interpreter out of $installLocation. Windows will not
  # delete a running executable's image, so a single surviving child makes the
  # silent uninstall leave the whole directory behind. `Stop-Process` alone ends
  # only the process named -- orphaning that tree -- which is why this failed on
  # roughly every other run with "Silent uninstall left the install directory
  # behind" while the parent had exited perfectly cleanly.
  Stop-GatewayTree $gatewayProcess $installLocation
  foreach ($name in $savedGatewayEnv.Keys) {
    if ($null -eq $savedGatewayEnv[$name]) {
      Remove-Item -Path "Env:$name" -ErrorAction SilentlyContinue
    } else {
      Set-Item -Path "Env:$name" -Value $savedGatewayEnv[$name]
    }
  }
}

$gatewayElapsed = [Math]::Round($gatewayTimer.Elapsed.TotalSeconds, 2)
Set-Content -Path (Join-Path $evidence "gateway-startup-timing.txt") `
  -Value "gateway-ready-seconds=$gatewayElapsed" -Encoding utf8NoBOM
if (-not $gatewayReady) {
  Write-Host "Gateway stdout tail:"
  Get-Content -LiteralPath $gatewayStdout -Tail 30 -ErrorAction SilentlyContinue
  Write-Host "Gateway stderr tail:"
  Get-Content -LiteralPath $gatewayStderr -Tail 30 -ErrorAction SilentlyContinue
  $probeTimedOut = [bool](Select-String -LiteralPath $gatewayStderr -Pattern 'probe timed out' `
    -SimpleMatch -Quiet -ErrorAction SilentlyContinue)
  throw "Installed gateway was not ready within $MaxGatewayReadySeconds seconds (Kiro CLI probe timed out: $probeTimedOut; exited before ready: $gatewayExitedEarly; exit code: $gatewayExitCode)."
}
Write-Host "Installed gateway became ready in $gatewayElapsed seconds ($startupPycCount pycs)."
if ($env:GITHUB_STEP_SUMMARY) {
  Add-Content -Path $env:GITHUB_STEP_SUMMARY `
    -Value "Windows installed gateway ready: **$gatewayElapsed seconds** (ceiling: $MaxGatewayReadySeconds seconds)."
}

# The commands Settings shows for a file-only setting must run AS PASTED in each shell
# a Windows user has, against the INSTALLED launcher. Three things are proved here, none
# of them by a unit test: the gateway's own resolver names the bundle's `.cmd` shim, the
# production formatter turns that launcher into prefixes with the right quoting, and
# Windows PowerShell 5.1, PowerShell 7 and cmd.exe each deliver a padded Unicode token to
# the CLI as ONE argument (5.1 drops a separate empty argument before a `.cmd` shim, which
# is why the value rides attached as `--value-base64=<token>`).
$expectedLauncher = Join-Path $installLocation "resources\backend-dist\kirocrew-backend\bin\kirocrew.cmd"
if (-not (Test-Path -LiteralPath $expectedLauncher -PathType Leaf)) {
  throw "The installed kirocrew launcher is missing: $expectedLauncher"
}
foreach ($shellName in @("powershell.exe", "pwsh.exe")) {
  if (-not (Get-Command $shellName -CommandType Application -ErrorAction SilentlyContinue)) {
    throw "$shellName is not available; the config-set proof needs Windows PowerShell 5.1 and PowerShell 7."
  }
}
$windowsPowerShellMajor = (& powershell.exe -NoProfile -Command '$PSVersionTable.PSVersion.Major' | Select-Object -Last 1).Trim()
if ($windowsPowerShellMajor -ne "5") {
  throw "powershell.exe reported major version $windowsPowerShellMajor; the proof needs Windows PowerShell 5.1."
}

$savedConfigProofEnv = @{
  KIROCREW_HOME = $env:KIROCREW_HOME
  PYTHONNOUSERSITE = $env:PYTHONNOUSERSITE
  PYTHONUTF8 = $env:PYTHONUTF8
  PYTHONPYCACHEPREFIX = $env:PYTHONPYCACHEPREFIX
}
$cmdDriver = Join-Path $gatewayHome "config-set-proof.cmd"
try {
  $env:KIROCREW_HOME = $gatewayHome
  $env:PYTHONNOUSERSITE = "1"
  $env:PYTHONUTF8 = "1"
  $env:PYTHONPYCACHEPREFIX = Join-Path $gatewayHome "pycache"

  # Ask the gateway's resolver, from the bundled interpreter, which launcher it hands out.
  $resolverCode = "from kiro_crew.agent import _resolve_kirocrew_bin; print(_resolve_kirocrew_bin())"
  $resolvedLauncher = (& $bundledPython -s -P -c $resolverCode | Select-Object -Last 1).Trim()
  if ($LASTEXITCODE -ne 0) {
    throw "The bundled launcher resolver exited with code $LASTEXITCODE."
  }
  if ($resolvedLauncher -ine $expectedLauncher) {
    throw "The gateway resolves the launcher '$resolvedLauncher'; expected the bundled shim '$expectedLauncher'."
  }

  # Feed that same resolved value to the production formatter.
  $helperCode = "import json, sys; from kiro_crew.kiro_prerequisite_status import config_set_hints_for_launcher as hints; print(json.dumps(hints(sys.argv[1], sys.argv[2])))"
  $hintJson = (& $bundledPython -s -P -c $helperCode $resolvedLauncher win32 | Select-Object -Last 1)
  if ($LASTEXITCODE -ne 0) {
    throw "The config-set hint formatter exited with code $LASTEXITCODE."
  }
  $hints = $hintJson | ConvertFrom-Json
  if ($hints.version -ne 1 -or $hints.encoding -ne "utf-8-base64") {
    throw "Unexpected config-set hint envelope: $hintJson"
  }
  $shellRows = @($hints.shells)
  if ($shellRows.Count -ne 2 -or $shellRows[0].id -ne "powershell" -or $shellRows[1].id -ne "cmd") {
    throw "Expected the powershell and cmd rows in order; got: $hintJson"
  }
  $powershellPrefix = $shellRows[0].prefix
  $cmdPrefix = $shellRows[1].prefix
  $expectedPowershellPrefix = "& '" + $expectedLauncher.Replace("'", "''") + "'"
  $expectedCmdPrefix = '"' + $expectedLauncher + '"'
  if ($powershellPrefix -cne $expectedPowershellPrefix) {
    throw "PowerShell prefix was '$powershellPrefix'; expected '$expectedPowershellPrefix'."
  }
  if ($cmdPrefix -cne $expectedCmdPrefix) {
    throw "cmd prefix was '$cmdPrefix'; expected '$expectedCmdPrefix'."
  }

  # `["C:/my skills/a&b's/é"]`: a space, an ampersand, an apostrophe and a non-ASCII letter,
  # padded with `==`. The accent is built from its code point so this file's encoding
  # cannot change what is being proved.
  $token = "WyJDOi9teSBza2lsbHMvYSZiJ3Mvw6kiXQ=="
  $expectedPath = "C:/my skills/a&b's/" + [char]0x00E9
  $configFile = Join-Path $gatewayHome "config.json"

  function Reset-ExtraPaths {
    # Directly through the bundled CLI, before EACH shell: a value left by an earlier
    # shell must not let a later, broken shell look green.
    & $bundledPython -s -P -m kiro_crew config set skills.extra_paths --value-base64=W10= | Out-Null
    if ($LASTEXITCODE -ne 0) {
      throw "Resetting skills.extra_paths exited with code $LASTEXITCODE."
    }
    $afterReset = @((Get-Content -LiteralPath $configFile -Raw -Encoding utf8 | ConvertFrom-Json).skills.extra_paths)
    if ($afterReset.Count -ne 0) {
      throw "skills.extra_paths was not empty after the reset: $($afterReset -join ', ')"
    }
  }

  function Assert-ExtraPathsPersisted {
    param([string]$Shell, [int]$ExitCode)

    if ($ExitCode -ne 0) {
      throw "The $Shell command exited with code $ExitCode."
    }
    $stored = @((Get-Content -LiteralPath $configFile -Raw -Encoding utf8 | ConvertFrom-Json).skills.extra_paths)
    if ($stored.Count -ne 1 -or $stored[0] -cne $expectedPath) {
      throw "$Shell persisted skills.extra_paths = [$($stored -join ' | ')]; expected exactly [$expectedPath]."
    }
  }

  $setCommand = "config set skills.extra_paths --value-base64=$token"

  Reset-ExtraPaths
  & powershell.exe -NoProfile -Command "$powershellPrefix $setCommand" | Out-Null
  Assert-ExtraPathsPersisted "Windows PowerShell 5.1" $LASTEXITCODE

  Reset-ExtraPaths
  & pwsh.exe -NoProfile -Command "$powershellPrefix $setCommand" | Out-Null
  Assert-ExtraPathsPersisted "PowerShell 7" $LASTEXITCODE

  Reset-ExtraPaths
  # `call`: a batch file that runs another one without it never comes back.
  Set-Content -Encoding ascii -LiteralPath $cmdDriver -Value @(
    "@echo off",
    "call $cmdPrefix $setCommand",
    "exit /b %ERRORLEVEL%"
  )
  $cmdRun = Start-Process -FilePath "cmd.exe" -ArgumentList "/s /c `"`"$cmdDriver`"`"" `
    -Wait -PassThru -NoNewWindow
  Assert-ExtraPathsPersisted "cmd.exe" $cmdRun.ExitCode
  Write-Host "Config-set commands persisted the padded Unicode list from Windows PowerShell 5.1, PowerShell 7 and cmd.exe."
} finally {
  Remove-Item -LiteralPath $cmdDriver -Force -ErrorAction SilentlyContinue
  foreach ($name in $savedConfigProofEnv.Keys) {
    if ($null -eq $savedConfigProofEnv[$name]) {
      Remove-Item -Path "Env:$name" -ErrorAction SilentlyContinue
    } else {
      Set-Item -Path "Env:$name" -Value $savedConfigProofEnv[$name]
    }
  }
}
}

# Every installed file must be one the next update can move out of the way:
# the update runs this version's uninstaller, which renames each file into
# %TEMP%, and a rename past MAX_PATH abandons the update.
# packaging/check_windows_path_budget.py states the budget's arithmetic; it is
# run with the bundled interpreter, -B so measuring writes nothing into the tree.
$pathBudgetPython = Join-Path $installLocation "resources\backend-dist\kirocrew-backend\python.exe"
if (Test-Path -LiteralPath $pathBudgetPython -PathType Leaf) {
  & $pathBudgetPython -B -I (Join-Path $PSScriptRoot "..\..\packaging\check_windows_path_budget.py") --root $installLocationFull
  if ($LASTEXITCODE -ne 0) {
    throw "The installed tree has a path over the Windows update budget."
  }
} else {
  Write-Host "No bundled interpreter in this payload; its path budget is not measured."
}

# Silent re-install over the existing install. electron-updater applies an
# update by re-running the installer over the install, and a re-run first runs
# the previous version's uninstaller with `--updated`, which moves every
# installed file into its own temp directory before the new payload is
# published. Three cases, as an update meets them:
#
#   1. nothing of the install running;
#   2. the installed app running, held as two processes the way the real app
#      runs (window, renderer, helpers), which the installer must close;
#   3. a copy running from the sibling "<install dir> Nightly" directory.
#
# Each must finish with exit code 0 inside the ceiling, keep the registration
# on this install root, leave the executable in place and leave the user's
# pre-existing files alone. Case 3 also asserts that every process of the
# sibling is still running afterwards: the installer must leave a running
# "KiroCrew Nightly" alone. (The image-name tasklist/taskkill arm would end it,
# which is what an installer that wrongly judges PowerShell unavailable does.)
#
# The held process is the installed KiroCrew.exe itself, run with
# ELECTRON_RUN_AS_NODE=1 and a timer as its whole program. Its image path is the
# real executable's, which is all the running-app check reads, while it opens no
# window, boots no gateway and writes nothing into the install tree or a data
# home. The timer ends it after ten minutes even if every cleanup step here were
# skipped.
#
# A re-run with the per-user registration in place reuses the registered root
# whatever /D says (customInit), so it lands over $installLocation; /D is still
# passed so that, were that ever not so, a stray install stays under the temp
# root this script removes.
#
# Ceiling: a re-run is the previous version's uninstall plus a full install,
# and the uninstall renames the same files the install wrote, so it is bounded
# by about the same work again. Twice the slowest measured fresh install (98 s,
# see $MaxInstallSeconds) is 196 s, rounded up to 240 s. When it is exceeded
# the failure names every live descendant of the installer, every process
# still running from the install tree, and when the held process exited.
$MaxReinstallSeconds = 240
$heldProgram = "setTimeout(function(){},600000)"
$windowsPowerShell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"

function Start-HeldAppProcess {
  param([string]$Executable)

  $savedRunAsNode = $env:ELECTRON_RUN_AS_NODE
  try {
    $env:ELECTRON_RUN_AS_NODE = "1"
    $held = Start-Process -FilePath $Executable -ArgumentList @("-e", $heldProgram) `
      -WorkingDirectory (Split-Path -Parent $Executable) -WindowStyle Hidden -PassThru
  } finally {
    if ($null -eq $savedRunAsNode) {
      Remove-Item -Path "Env:ELECTRON_RUN_AS_NODE" -ErrorAction SilentlyContinue
    } else {
      $env:ELECTRON_RUN_AS_NODE = $savedRunAsNode
    }
  }
  # Hold the handle now: a process object that first asks for its exit code
  # after the process is gone can report none.
  $null = $held.Handle

  # Prove the precondition rather than assume it: the process is alive and the
  # OS reports the very image path the running-app check matches on. A process
  # that is gone, or that re-launched itself elsewhere, would make every check
  # vacuous.
  $observedPath = $null
  $heldDeadline = [DateTime]::UtcNow.AddSeconds(15)
  do {
    Start-Sleep -Milliseconds 250
    $held.Refresh()
    $instance = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $($held.Id)" -ErrorAction SilentlyContinue
    if ($instance) {
      $observedPath = $instance.ExecutablePath
    }
  } while (-not $held.HasExited -and -not $observedPath -and [DateTime]::UtcNow -lt $heldDeadline)
  if ($held.HasExited) {
    throw "The held process from $Executable exited with code $($held.ExitCode) before the re-install started."
  }
  if (-not $observedPath -or $observedPath -ine $Executable) {
    Stop-Process -Id $held.Id -Force -ErrorAction SilentlyContinue
    throw "The held process reports image path '$observedPath'; expected '$Executable'."
  }
  return $held
}

# Still alive a moment after launch: the held program is a timer, so an early
# exit is a launch failure, not the installer's doing. Only the running-app
# detection check calls this; the re-install cases need no settle delay.
function Assert-HeldAppStillAlive {
  param([object]$Held, [string]$Executable)

  if ($Held.WaitForExit(2000)) {
    throw "The held process from $Executable exited with code $($Held.ExitCode) before the check started."
  }
}

# End the held processes and anything else running that same image, so neither
# the sibling copy's removal nor the final uninstall is blocked by a file in use.
function Stop-HeldAppProcess {
  param([object[]]$Held, [string]$Executable)

  foreach ($leftover in @(
    Get-CimInstance -ClassName Win32_Process -ErrorAction SilentlyContinue |
      Where-Object { $_.ExecutablePath -and $_.ExecutablePath -ieq $Executable }
  )) {
    Stop-Process -Id $leftover.ProcessId -Force -ErrorAction SilentlyContinue
  }
  foreach ($process in @($Held | Where-Object { $null -ne $_ })) {
    $process.WaitForExit(10000) | Out-Null
  }
}

# The PowerShell program an NSIS macro passes to nsExec, as the installer would
# run it for $installLocationFull. Read from the macro's own source line so the
# check exercises the shipped text rather than a copy of it: the install-dir
# token is substituted (apostrophes doubled, as KiroPsSingleQuote does), the app
# executable define is expanded, and NSIS's `$$` escape becomes `$`.
function Get-RunningAppPredicate {
  param([string]$SourcePath, [string]$MacroName, [string]$InstallDirToken)

  $source = Get-Content -LiteralPath $SourcePath -Raw
  $macro = [regex]::Match($source, "(?ms)^!macro $MacroName\b.*?^!macroend")
  if (-not $macro.Success) {
    throw "No !macro $MacroName in $SourcePath."
  }
  $line = [regex]::Match($macro.Value, '"\$PowerShellPath" -C "(?<program>[^\r\n]*)"`')
  if (-not $line.Success) {
    throw "!macro $MacroName in $SourcePath has no PowerShell probe line."
  }
  $program = $line.Groups["program"].Value
  $program = $program.Replace($InstallDirToken, $installLocationFull.Replace("'", "''"))
  $program = $program.Replace('${APP_EXECUTABLE_FILENAME}', "$productFilename.exe")
  return $program.Replace('$$', '$')
}

# Exit code of a predicate program under Windows PowerShell 5.1: 0 = "a matching
# process is running", 1 = "none is". Passed encoded so no quoting layer between
# here and the interpreter can alter the program text.
function Invoke-RunningAppPredicate {
  param([string]$Program)

  $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($Program))
  & $windowsPowerShell -NoProfile -NonInteractive -EncodedCommand $encoded | Out-Null
  $verdict = $LASTEXITCODE
  # A "not running" verdict is exit 1 by design. Clear it so it is not taken for
  # this script's own exit code, which the runner reads from $LASTEXITCODE when
  # the script ends.
  $global:LASTEXITCODE = 0
  return $verdict
}

# What a predicate saw, for a verdict that came out wrong: the programs as run,
# and the held process as Windows PowerShell 5.1 reports it, including whether
# its `Path` property (the one both predicates read) is populated.
function Write-PredicateDiagnostics {
  param($Held, [string[]]$Programs)

  foreach ($program in $Programs) {
    Write-Host "  predicate program: $program"
  }
  $probe = "Get-CimInstance -ClassName Win32_Process -Filter 'ProcessId = $($Held.Id)' | " +
    "ForEach-Object { 'Path=[' + `$_.Path + '] ExecutablePath=[' + `$_.ExecutablePath + ']' }; " +
    "'PSVersion=' + `$PSVersionTable.PSVersion; 'ExecutionPolicy=' + (Get-ExecutionPolicy -Scope Process)"
  $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($probe))
  foreach ($line in @(& $windowsPowerShell -NoProfile -NonInteractive -EncodedCommand $encoded 2>&1)) {
    Write-Host "  as PowerShell 5.1 sees pid $($Held.Id): $line"
  }
}

function Get-InstallTreeProcesses {
  @(
    Get-CimInstance -ClassName Win32_Process -ErrorAction SilentlyContinue |
      Where-Object {
        $_.ExecutablePath -and
        $_.ExecutablePath.StartsWith("$installLocationFull\", [StringComparison]::OrdinalIgnoreCase)
      }
  )
}

function Invoke-SilentReinstall {
  param([string]$Stage, [object[]]$Watched)

  $reinstallTimer = [System.Diagnostics.Stopwatch]::StartNew()
  $reinstall = Start-Process -FilePath $installer.FullName -ArgumentList @(
    "/S",
    "/currentuser",
    "/D=$requestedInstallRoot"
  ) -PassThru
  $null = $reinstall.Handle
  $watchedExitSeconds = @{}
  while (-not $reinstall.HasExited -and $reinstallTimer.Elapsed.TotalSeconds -lt $MaxReinstallSeconds) {
    foreach ($process in @($Watched | Where-Object { $null -ne $_ })) {
      if (-not $watchedExitSeconds.ContainsKey($process.Id) -and $process.HasExited) {
        $watchedExitSeconds[$process.Id] = [Math]::Round($reinstallTimer.Elapsed.TotalSeconds, 2)
      }
    }
    Start-Sleep -Milliseconds 250
    $reinstall.Refresh()
  }
  if (-not $reinstall.HasExited) {
    Write-Host "$Stage was still running after $MaxReinstallSeconds seconds."
    foreach ($process in @($Watched | Where-Object { $null -ne $_ })) {
      if ($watchedExitSeconds.ContainsKey($process.Id)) {
        Write-Host "  held process pid $($process.Id) exited $($watchedExitSeconds[$process.Id]) seconds into the re-run."
      } elseif ($process.HasExited) {
        Write-Host "  held process pid $($process.Id) exited only at the ceiling."
      } else {
        Write-Host "  held process pid $($process.Id) is STILL RUNNING."
      }
    }
    foreach ($inTree in Get-InstallTreeProcesses) {
      Write-Host "  still running from the install tree: pid $($inTree.ProcessId) $($inTree.ExecutablePath)"
    }
    # What the installer is waiting on: every live descendant, with its command
    # line (an nsExec probe, the previous version's uninstaller, ...).
    $allProcesses = @(Get-CimInstance -ClassName Win32_Process -ErrorAction SilentlyContinue)
    $treeIds = @($reinstall.Id)
    $frontier = @($reinstall.Id)
    while ($frontier.Count -gt 0) {
      $next = @()
      foreach ($parentId in $frontier) {
        foreach ($child in @($allProcesses | Where-Object { $_.ParentProcessId -eq $parentId })) {
          $commandLine = "$($child.CommandLine)"
          if ($commandLine.Length -gt 400) {
            $commandLine = $commandLine.Substring(0, 400) + "..."
          }
          Write-Host "  installer descendant: pid $($child.ProcessId) (parent $parentId) $($child.Name): $commandLine"
          $treeIds += $child.ProcessId
          $next += $child.ProcessId
        }
      }
      $frontier = $next
    }
    foreach ($id in ($treeIds | Sort-Object -Descending)) {
      Stop-Process -Id $id -Force -ErrorAction SilentlyContinue
    }
    throw "$Stage did not finish within the $MaxReinstallSeconds-second ceiling."
  }
  $reinstall.WaitForExit()
  $reinstallTimer.Stop()
  if ($reinstall.ExitCode -ne 0) {
    throw "$Stage exited with code $($reinstall.ExitCode)."
  }
  $after = @(Find-InstallerRegistrations $expectedDisplayName)
  if ($after.Count -ne 1) {
    throw "Expected one $productName registration after $Stage; found $($after.Count)."
  }
  $afterKey = Join-Path $after[0].InstallRoot $after[0].Entry.PSChildName
  $afterLocation = (Get-ItemProperty -LiteralPath $afterKey -ErrorAction Stop).PSObject.Properties["InstallLocation"]
  if (-not $afterLocation -or [IO.Path]::GetFullPath($afterLocation.Value).TrimEnd("\") -ne $installLocationFull) {
    throw "$Stage moved the registered install root away from $installLocationFull."
  }
  if (-not (Test-Path -LiteralPath $installedExecutable -PathType Leaf)) {
    throw "$Stage left no application executable at $installedExecutable."
  }
  Assert-PreExistingTreeIntact $Stage
  $seconds = [Math]::Round($reinstallTimer.Elapsed.TotalSeconds, 2)
  Write-Host "$Stage completed in $seconds seconds."
  if ($env:GITHUB_STEP_SUMMARY) {
    Add-Content -Path $env:GITHUB_STEP_SUMMARY -Value "Windows silent ${Stage}: **$seconds seconds** (ceiling: $MaxReinstallSeconds seconds)."
  }
}

# 1. Nothing running.
Invoke-SilentReinstall "Re-install with nothing running" @()

# An update that stopped after the previous version's uninstaller removed the
# registration leaves the app's executable without the bundled Python and
# nothing registered. Running the installer again must repair that root in
# place, not install a second copy one folder below it.
foreach ($registration in @(Find-InstallerRegistrations $expectedDisplayName)) {
  $appKey = Join-Path $registration.InstallRoot $registration.Entry.PSChildName
  Remove-Item -LiteralPath $appKey -Recurse -Force
  Remove-Item -LiteralPath $registration.Entry.PSPath -Recurse -Force
}
$hadBundledPython = Test-Path -LiteralPath $pathBudgetPython -PathType Leaf
if ($hadBundledPython) {
  Remove-Item -LiteralPath $pathBudgetPython -Force
}
Invoke-SilentReinstall "Re-install over an install with no registration left" @()
if ($hadBundledPython -and -not (Test-Path -LiteralPath $pathBudgetPython -PathType Leaf)) {
  throw "Re-install over an install with no registration left did not restore $pathBudgetPython."
}

# An installed file too deep for the previous version's uninstaller to move. It
# moves each file to $PLUGINSDIR\old-install\<path below the install root>,
# $PLUGINSDIR being $TEMP\nsXXXX.tmp, and a move target past 259 characters
# fails. Each probe's target is 262 characters while its installed path stays
# short enough to create. The installer deletes an over-limit bytecode cache
# before that uninstaller runs (customInit, KiroClearUnmovableFiles), so the
# first re-install below must finish like any other; for any other over-limit
# file it must stop with exit code 2 before moving anything.
#
# The move root is measured from the Win32 temp path, which is what NSIS's $TEMP
# is: .NET's Path.GetTempPath can return a longer form of the same directory,
# and a probe sized from it is not over the limit the installer measures.
$win32TempBuffer = New-Object System.Text.StringBuilder 1024
if ([KiroInstallerCapture]::GetTempPathW(1024, $win32TempBuffer) -eq 0) {
  throw "GetTempPathW failed; the move probes cannot be sized."
}
$win32Temp = $win32TempBuffer.ToString().TrimEnd("\")
Write-Host "Move root base: Win32 temp '$win32Temp' ($($win32Temp.Length) characters); .NET temp '$([IO.Path]::GetTempPath().TrimEnd("\"))'."
$moveRootLength = $win32Temp.Length + "\nsa0000.tmp\old-install".Length
$probeRoot = Join-Path $installLocationFull "resources\kc-move-probe"

function New-UnmovableProbe {
  param([string]$Leaf, [string]$FileName)

  $template = "resources\kc-move-probe\{0}\$Leaf\$FileName"
  $fillerLength = 262 - $moveRootLength - 1 - ($template.Length - 3)
  if ($fillerLength -lt 1 -or $fillerLength -gt 255) {
    throw "Cannot size a move probe: filler length $fillerLength (move root $moveRootLength characters)."
  }
  $relative = $template -f ("d" * $fillerLength)
  $installed = Join-Path $installLocationFull $relative
  if ($installed.Length -gt 259 -or (Split-Path -Parent $installed).Length -gt 247) {
    throw "The move probe's installed path is $($installed.Length) characters; this runner cannot create it."
  }
  New-Item -ItemType Directory -Force -Path (Split-Path -Parent $installed) | Out-Null
  Set-Content -LiteralPath $installed -Value "probe" -Encoding ascii
  Write-Host "Move probe: $($moveRootLength + 1 + $relative.Length)-character move target for $relative"
  return $installed
}

$cacheProbe = New-UnmovableProbe "__pycache__" "deep.cpython-312.pyc"
Invoke-SilentReinstall "Re-install over a bytecode cache too deep to move" @()
if (Test-Path -LiteralPath $cacheProbe) {
  throw "Re-install over a bytecode cache too deep to move left that cache in place."
}
if (Test-Path -LiteralPath $probeRoot) {
  Remove-Item -LiteralPath $probeRoot -Recurse -Force
}

# A bytecode cache whose installed path itself passes 259 characters while its
# move target does not, as in an install folder nested a few levels deep: the
# uninstaller moves a file by its installed path, so only measuring that path
# finds it, and only the extended-length form deletes it. A short TEMP for this
# one re-install keeps the move target under the limit. Its directory stays
# short enough to list by a plain path, as the uninstaller lists it.
$shortTemp = "C:\kc-tmp"
$deepTemplate = "resources\kc-move-probe\{0}\__pycache__\deep.cpython-312.pyc"
$deepFiller = 262 - $installLocationFull.Length - 1 - ($deepTemplate.Length - 3)
$deepCacheProbe = Join-Path $installLocationFull ($deepTemplate -f ("d" * [Math]::Max($deepFiller, 1)))
$deepMoveTarget = $shortTemp.Length + "\nsa0000.tmp\old-install".Length + $deepCacheProbe.Length - $installLocationFull.Length
if ($deepCacheProbe.Length -ne 262 -or $deepMoveTarget -gt 259 -or (Split-Path -Parent $deepCacheProbe).Length -gt 255) {
  throw "Cannot size the installed-path probe under '$installLocationFull'."
}
[void][IO.Directory]::CreateDirectory("\\?\$(Split-Path -Parent $deepCacheProbe)")
[IO.File]::WriteAllText("\\?\$deepCacheProbe", "probe")
if (-not [IO.File]::Exists("\\?\$deepCacheProbe")) {
  throw "The installed-path probe was not written: $deepCacheProbe"
}
Write-Host "Move probe: $($deepCacheProbe.Length)-character installed path, $deepMoveTarget-character move target, for a bytecode cache"
New-Item -ItemType Directory -Force -Path $shortTemp | Out-Null
$savedTemp = $env:TEMP
$savedTmp = $env:TMP
try {
  $env:TEMP = $shortTemp
  $env:TMP = $shortTemp
  Invoke-SilentReinstall "Re-install over a bytecode cache installed past MAX_PATH" @()
} finally {
  $env:TEMP = $savedTemp
  $env:TMP = $savedTmp
}
if ([IO.File]::Exists("\\?\$deepCacheProbe")) {
  throw "Re-install over a bytecode cache installed past MAX_PATH left that cache in place."
}
if (Test-Path -LiteralPath $probeRoot) {
  Remove-Item -LiteralPath $probeRoot -Recurse -Force
}
Remove-Item -LiteralPath $shortTemp -Recurse -Force -ErrorAction SilentlyContinue

$sourceProbe = New-UnmovableProbe "pkg" "deep_module.py"
$filesBefore = @(Get-ChildItem -LiteralPath $installLocationFull -Recurse -File -Force).Count
# Run visibly, so the refusal dialog can be captured as review evidence, then
# close it the way OK does. A silent run answers the same dialog by itself.
$refused = Start-Process -FilePath $installer.FullName -ArgumentList @(
  "/currentuser",
  "/D=$requestedInstallRoot"
) -PassThru
$null = $refused.Handle
# A message box carries its text in a static control with ID 0xFFFF; the
# "Verifying installer" window and the wizard do not.
$refusalHandle = [IntPtr]::Zero
$refusalDeadline = [DateTime]::UtcNow.AddSeconds(90)
do {
  Start-Sleep -Milliseconds 250
  $refused.Refresh()
  $candidate = $refused.MainWindowHandle
  if ($candidate -ne [IntPtr]::Zero -and
      [KiroInstallerCapture]::IsWindowVisible($candidate) -and
      [KiroInstallerCapture]::GetDlgItem($candidate, 0xFFFF) -ne [IntPtr]::Zero) {
    $refusalHandle = $candidate
  }
} while (-not $refused.HasExited -and $refusalHandle -eq [IntPtr]::Zero -and [DateTime]::UtcNow -lt $refusalDeadline)
if ($refusalHandle -eq [IntPtr]::Zero) {
  Stop-Process -Id $refused.Id -Force -ErrorAction SilentlyContinue
  throw "Re-install over a file too deep to move showed no refusal dialog (exited: $($refused.HasExited))."
}
Start-Sleep -Milliseconds 500
Save-InstallerWindow $refusalHandle (Join-Path $evidence "update-refused-path-too-long.png")
$WM_CLOSE = 0x0010
[void][KiroInstallerCapture]::PostMessage($refusalHandle, $WM_CLOSE, [IntPtr]::Zero, [IntPtr]::Zero)
if (-not $refused.WaitForExit(120000)) {
  Stop-Process -Id $refused.Id -Force -ErrorAction SilentlyContinue
  throw "Re-install over a file too deep to move did not stop within 120 seconds."
}
if ($refused.ExitCode -ne 2) {
  throw "Re-install over a file too deep to move exited with code $($refused.ExitCode); expected 2."
}
if (-not (Test-Path -LiteralPath $sourceProbe -PathType Leaf)) {
  throw "Re-install over a file too deep to move removed that file."
}
if (-not (Test-Path -LiteralPath $installedExecutable -PathType Leaf)) {
  throw "Re-install over a file too deep to move left no application executable."
}
$filesAfter = @(Get-ChildItem -LiteralPath $installLocationFull -Recurse -File -Force).Count
if ($filesAfter -ne $filesBefore) {
  throw "Re-install over a file too deep to move changed the install: $filesBefore files before, $filesAfter after."
}
Write-Host "Re-install over a file too deep to move stopped with exit code 2 and left the install unchanged."
Remove-Item -LiteralPath $probeRoot -Recurse -Force

# 2. The installed app running: the re-run must close both processes.
$heldOwn = @()
try {
  $heldOwn = @((Start-HeldAppProcess $installedExecutable), (Start-HeldAppProcess $installedExecutable))
  Invoke-SilentReinstall "Re-install over the running app" $heldOwn
  # The installer proceeds only once its check reads "not running", so the held
  # processes must already be gone; a short wait absorbs process-table lag.
  # Nothing else in this script ends them, so their exit is the installer's doing.
  foreach ($process in $heldOwn) {
    if (-not $process.WaitForExit(10000)) {
      throw "Re-install over the running app finished but left the app running (pid $($process.Id))."
    }
  }
  Write-Host "Re-install over the running app closed both of its processes."
} finally {
  Stop-HeldAppProcess $heldOwn $installedExecutable
}

# 3. A sibling copy running. Only the top-level runtime files are copied: the
# held program needs the Electron runtime beside the executable, not the app's
# resources or the uninstaller.
$siblingDir = "$installLocationFull Nightly"
$siblingExecutable = Join-Path $siblingDir "$productFilename.exe"
$heldSibling = @()
try {
  New-Item -ItemType Directory -Path $siblingDir -Force | Out-Null
  Get-ChildItem -LiteralPath $installLocation -File |
    Where-Object { $_.Name -notlike "Uninstall*" } |
    Copy-Item -Destination $siblingDir
  $heldSibling = @((Start-HeldAppProcess $siblingExecutable), (Start-HeldAppProcess $siblingExecutable))
  Invoke-SilentReinstall "Re-install beside a running sibling" $heldSibling
  $survivors = @($heldSibling | Where-Object { -not $_.HasExited })
  Write-Host "Re-install beside a running sibling left $($survivors.Count) of its $($heldSibling.Count) processes running."
  if ($survivors.Count -ne $heldSibling.Count) {
    throw "Re-install beside a running sibling ended $($heldSibling.Count - $survivors.Count) of the $($heldSibling.Count) processes running from $siblingExecutable."
  }
} finally {
  Stop-HeldAppProcess $heldSibling $siblingExecutable
  $siblingDeadline = [DateTime]::UtcNow.AddSeconds(15)
  while ((Test-Path -LiteralPath $siblingDir) -and [DateTime]::UtcNow -lt $siblingDeadline) {
    Remove-Item -LiteralPath $siblingDir -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $siblingDir) {
      Start-Sleep -Milliseconds 500
    }
  }
}
if (Test-Path -LiteralPath $siblingDir) {
  throw "Could not remove the sibling copy at $siblingDir."
}

# Running-app detection, proved on the real artifact. The re-install cases above
# show an update finishes; this section proves the running-app check itself: the
# PowerShell program build/installer.nsh's KiroFindAppProcess hands nsExec is
# read out of the shipped source and run under Windows PowerShell 5.1 (the
# interpreter the installer uses) against live processes. It must report this
# install's executable running as a single process, and must NOT report copies
# running from the sibling "<install dir> Nightly" directory. electron-builder's
# own FIND_PROCESS program, read the same way from the pinned template, must
# report those sibling copies -- the false match this installer replaces -- so
# the check is shown to discriminate on this runner. No installer runs in this
# section. The held processes are the same timer-only KiroCrew.exe runs as the
# re-install cases use ($heldProgram).
$ownPredicate = Get-RunningAppPredicate (Join-Path (Get-Location) "build\installer.nsh") "KiroFindAppProcess" '$0'
$upstreamPredicate = Get-RunningAppPredicate (
  Join-Path (Get-Location) "node_modules\app-builder-lib\templates\nsis\include\allowOnlyOneInstallerInstance.nsh"
) "FIND_PROCESS" '$INSTDIR'

# This install's app running: the installer's check must see it.
$detectOwn = $null
try {
  $detectOwn = Start-HeldAppProcess $installedExecutable
  Assert-HeldAppStillAlive $detectOwn $installedExecutable
  $ownVerdict = Invoke-RunningAppPredicate $ownPredicate
  $upstreamOwnVerdict = Invoke-RunningAppPredicate $upstreamPredicate
  if ($ownVerdict -ne 0) {
    Write-PredicateDiagnostics $detectOwn @($ownPredicate, $upstreamPredicate)
    throw ("With $installedExecutable running as one process, the installer's running-app check exited " +
      "$ownVerdict; it must see it (exit 0).")
  }
  # Reported, not asserted: electron-builder's own check reads `.Count` off a
  # bare single match, which Windows PowerShell 5.1 does not populate, so it
  # misses an app running as exactly one process.
  Write-Host ("With this install's app running as one process, the installer's running-app check exited " +
    "$ownVerdict and electron-builder's exited $upstreamOwnVerdict (0 = sees it).")
} finally {
  Stop-HeldAppProcess @($detectOwn) $installedExecutable
}

# The sibling running. Only the top-level runtime files are copied: the held
# program needs the Electron runtime beside the executable, not the app's
# resources or the uninstaller.
$detectSibling = $null
try {
  New-Item -ItemType Directory -Path $siblingDir -Force | Out-Null
  Get-ChildItem -LiteralPath $installLocation -File |
    Where-Object { $_.Name -notlike "Uninstall*" } |
    Copy-Item -Destination $siblingDir
  # Two processes, as a real running app has (window, renderer, helpers): a
  # single match is the case electron-builder's check misses (see above), so
  # one held sibling would not reproduce the false match it raises in the field.
  $detectSibling = Start-HeldAppProcess $siblingExecutable
  Assert-HeldAppStillAlive $detectSibling $siblingExecutable
  $null = Start-HeldAppProcess $siblingExecutable

  # Nothing runs from the install tree now, so a match by either check can only
  # be the sibling.
  $inTree = @(Get-InstallTreeProcesses)
  if ($inTree.Count -ne 0) {
    throw "Expected nothing running from $installLocationFull; found pid(s) $(($inTree | ForEach-Object { $_.ProcessId }) -join ', ')."
  }
  $upstreamVerdict = Invoke-RunningAppPredicate $upstreamPredicate
  if ($upstreamVerdict -ne 0) {
    Write-PredicateDiagnostics $detectSibling @($upstreamPredicate)
    throw ("electron-builder's own running-app check (exit $upstreamVerdict) did not match the sibling " +
      "$siblingExecutable, so this runner does not reproduce the false match the installer's check replaces.")
  }
  $ownVerdict = Invoke-RunningAppPredicate $ownPredicate
  if ($ownVerdict -ne 1) {
    Write-PredicateDiagnostics $detectSibling @($ownPredicate)
    throw "The installer's running-app check (exit $ownVerdict) matched the sibling $siblingExecutable."
  }
  Write-Host "electron-builder's own check matches the running sibling; the installer's check does not."
} finally {
  # Ends both sibling processes: it stops everything running that image.
  Stop-HeldAppProcess @($detectSibling) $siblingExecutable
  # The held process is gone, but Windows can release its image a beat later.
  $siblingDeadline = [DateTime]::UtcNow.AddSeconds(15)
  while ((Test-Path -LiteralPath $siblingDir) -and [DateTime]::UtcNow -lt $siblingDeadline) {
    Remove-Item -LiteralPath $siblingDir -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $siblingDir) {
      Start-Sleep -Milliseconds 500
    }
  }
}
if (Test-Path -LiteralPath $siblingDir) {
  throw "Could not remove the sibling copy at $siblingDir."
}
if ($env:GITHUB_STEP_SUMMARY) {
  Add-Content -Path $env:GITHUB_STEP_SUMMARY `
    -Value "Windows running-app check: sees this install's running app, ignores a running sibling install."
}

$uninstaller = Get-ChildItem -LiteralPath $installLocation -File -Filter "Uninstall*.exe" |
  Select-Object -First 1
if (-not $uninstaller) {
  throw "The installed application does not contain an uninstaller."
}

$runningAtUninstall = @(Get-InstallTreeProcesses)
$uninstallProcess = Start-Process -FilePath $uninstaller.FullName -ArgumentList @("/S", "/currentuser") -PassThru
if (-not $uninstallProcess.WaitForExit(60000)) {
  Stop-Process -Id $uninstallProcess.Id -Force -ErrorAction SilentlyContinue
  throw "Silent uninstall exceeded 60 seconds."
}
$uninstallProcess.Refresh()
if ($uninstallProcess.ExitCode -ne 0) {
  throw "Silent uninstall exited with code $($uninstallProcess.ExitCode)."
}

# An NSIS uninstaller started without `_?=` copies itself to %TEMP% (Au_.exe /
# Un_A.exe) and relaunches, so the process waited on above can exit while the
# real uninstall is still running. Wait for that relaunched copy too (bounded at
# 120 s), so the 30 s registration poll starts when the uninstall is done. A copy
# that never exits still ends in the named failure below.
$relaunchDeadline = [DateTime]::UtcNow.AddSeconds(120)
while ([DateTime]::UtcNow -lt $relaunchDeadline -and @(Get-Process -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -match '^(Au_|Un_A)$' }).Count -ne 0) {
  Start-Sleep -Milliseconds 250
}
$uninstallDeadline = [DateTime]::UtcNow.AddSeconds(30)
do {
  $remainingRegistrations = @(Find-InstallerRegistrations $expectedDisplayName)
  if ($remainingRegistrations.Count -ne 0 -or (Test-Path -LiteralPath $installLocation)) {
    Start-Sleep -Milliseconds 250
  }
} while (
  ($remainingRegistrations.Count -ne 0 -or (Test-Path -LiteralPath $installLocation)) -and
  [DateTime]::UtcNow -lt $uninstallDeadline
)
if ($remainingRegistrations.Count -ne 0) {
  # NAME each surviving registration, the way the residue branch below names
  # its files. Find-InstallerRegistrations returns { Entry, InstallRoot }
  # wrappers, so the key path lives on .Entry (the wrapper has no PSPath of its
  # own). The hive, DisplayName, InstallLocation and UninstallString tell a slow
  # uninstaller apart from a registration another step left in the other hive.
  foreach ($remaining in $remainingRegistrations) {
    $entry = $remaining.Entry
    $fields = foreach ($name in @("DisplayName", "InstallLocation", "UninstallString")) {
      $property = $entry.PSObject.Properties[$name]
      "${name}=$(if ($property) { $property.Value } else { '<unset>' })"
    }
    Write-Host "  left registration: $($entry.PSPath) [$($fields -join '; ')]"
  }
  $keys = ($remainingRegistrations | ForEach-Object { $_.Entry.PSPath }) -join '; '
  throw ("Silent uninstall left $($remainingRegistrations.Count) $productName " +
    "registration(s) behind: $keys")
}
if (Test-Path -LiteralPath $installLocation) {
  # NAME the residue. "The directory is still there" is not actionable: the
  # uninstaller removes the whole directory (`RMDir /r $INSTDIR`), so a survivor
  # is a file it could not delete -- one still held by a process running from
  # the tree, or one whose path NSIS's Win32 calls refuse -- and the
  # `__pycache__` trees the measured gateway boot writes beside the bundled
  # sources are the first place to look for the latter. Which it is decides
  # whether the fix belongs in the uninstaller, in this script's teardown, or in
  # what the gateway writes into its own install tree, and the answer is one
  # listing away. What ran from the tree when the uninstall started, and whether
  # each file can be deleted now, tell a live holder from a file held for a moment.
  $residue = @(
    Get-ChildItem -LiteralPath $installLocation -Recurse -Force -ErrorAction SilentlyContinue
  )
  $files = @($residue | Where-Object { -not $_.PSIsContainer })
  $summary = ($files | Group-Object {
    if ($_.FullName -match '__pycache__') { '__pycache__' } else { 'other' }
  } | ForEach-Object { "$($_.Name)=$($_.Count)" }) -join ' '
  Write-Host "Residue under ${installLocation}: $($files.Count) file(s) [$summary]"
  $files |
    Where-Object { $_.FullName -notmatch '__pycache__' } |
    Select-Object -First 40 -ExpandProperty FullName |
    ForEach-Object { Write-Host "  left: $_" }
  # The bytecode residue too, by module: which interpreter wrote it is what the
  # names tell (a `kiro_crew\testing` pyc is the fake backend shim's).
  $files |
    Where-Object { $_.FullName -match '__pycache__' } |
    Select-Object -First 20 -ExpandProperty FullName |
    ForEach-Object { Write-Host "  left (bytecode): $_" }
  if ($runningAtUninstall.Count -eq 0) {
    Write-Host "  nothing ran from the install tree when the uninstall started"
  }
  foreach ($running in $runningAtUninstall) {
    Write-Host "  running from the install tree when the uninstall started: pid $($running.ProcessId) $($running.ExecutablePath)"
  }
  $files |
    Where-Object { $_.FullName -notmatch '__pycache__' } |
    Select-Object -First 40 -ExpandProperty FullName |
    ForEach-Object {
      $leftFile = $_
      try {
        Remove-Item -LiteralPath $leftFile -Force -ErrorAction Stop
        Write-Host "  deletable now: $leftFile"
      } catch {
        Write-Host "  still held: $leftFile ($($_.Exception.Message))"
      }
    }
  throw ("Silent uninstall left the install directory behind: $installLocation " +
    "($($files.Count) file(s): $summary)")
}
Assert-PreExistingTreeIntact "Silent uninstall"

# The tree has proved ownership boundaries; leave only reusable evidence,
# not a temp directory on local developer runs. Recursive because the witness is
# a tree now -- a non-recursive remove would fail on the surviving subdirectory
# and turn a PASSING run into a red one.
Remove-Item -LiteralPath $requestedInstallRoot -Recurse -Force

if ($elapsed -gt $MaxInstallSeconds) {
  throw "Windows installation took $elapsed seconds, above the $MaxInstallSeconds-second ceiling."
}
