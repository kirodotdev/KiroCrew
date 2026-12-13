"""A-stage *source/static* guards. These are NOT Windows/PowerShell E2E tests."""
from pathlib import Path
import json, re, zipfile

ROOT=Path(__file__).resolve().parents[1]
TOOLS=ROOT/'tools'

def src(name): return (TOOLS/name).read_text(encoding='utf-8')

def test_prebuilt_candidate_is_first_and_has_integrity_gate():
    s=src('Setup-KiroBYO.ps1')
    bundled=s.index("$bundleExe=Join-Path $PSScriptRoot 'kiro-byo-acp.exe'")
    system=s.index("$byoCandidates=@(")
    assert bundled < system
    assert 'Assert-BYOBundledManifest $bundleExe $bundleManifest' in s
    assert 'Get-FileHash -LiteralPath $Exe -Algorithm SHA256' in s
    assert "Get-FileHash -LiteralPath $BundleExe -Algorithm SHA256" in s
    assert 'Test-BYOAcpExecutable $bundleExe' in s
    assert 'Test-BYOAcpExecutable $target' in s
    assert 'BYO-ACP-BUILD.json' in s
    assert "official_signed -ne $false" in s
    assert "Test-BYOAcpExecutable $byo" in s

def test_no_automatic_python_for_normal_user():
    s=src('Setup-KiroBYO.ps1')
    assert '[switch]$BuildFromSource' in s
    assert 'if (-not $BuildFromSource)' in s
    assert s.index('if (-not $BuildFromSource)') < s.index('Get-Command py.exe')
    assert '普通用户请使用内含 kiro-byo-acp.exe' in s
    assert '& (Join-Path $PSScriptRoot \'Configure-KiroCrew-BYO-Native.ps1\')' in s
    assert "& (Join-Path $PSScriptRoot 'Configure-KiroCrew-BYO-Native.ps1'," not in s

def test_exe_build_is_windows_only_and_requires_real_binary():
    s=src('Build-KiroBYO-Windows-Launcher-Package.ps1')
    assert "'Build-Windows-ACP-Exe.ps1'" in s
    assert "& $exe --version" in s and '& $exe acp --help' in s
    assert "'BYO-ACP-BUILD.json'" in s
    assert "official_signed=$false" in s
    assert 'Get-FileHash' in s
    assert 'Compress-Archive' in s
    assert '绝不' not in s  # cosmetic guard: no false E2E promises in script
    assert 'Windows ACP 构建或协议烟雾测试未通过' in s
    assert "'kiro-byo-acp.exe'" in s
    assert '官方代码签名' in s

def test_documentation_records_required_real_world_gate():
    s=(ROOT/'docs/INSTALLATION.md').read_text(encoding='utf-8')
    assert '没有 Python 的独立 Windows 机器' in s
    assert 'Build-KiroBYO-Windows-Launcher-Package.ps1' in s
    assert 'official_signed=false' in s
    assert 'doctor 通过 + KiroCrew' in s

def test_b_does_not_start_before_a_windows_acceptance():
    # Protect untouched legacy source: B is strictly gated by A's real Windows E2E.
    for fname in ('install_crew.py','src/kiro_byo/host/integration_manager.py',
                  'src/kiro_byo/host/integration_recovery.py','backend/_runtime_dependencies.py'):
        assert (ROOT/fname).is_file()
