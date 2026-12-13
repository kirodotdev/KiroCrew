"""Linux-runnable structural contracts for the Windows-only zero-host-patch UX.

Not a substitute for invoking PowerShell, Electron desktop, ACP, or RC1 on Windows.
"""
from pathlib import Path
from tests._ui_sources import read_all_ui
import json

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'tools'
LOCALES = ROOT / 'src/kiro_byo/locales'


def ps(name: str) -> str:
    return (TOOLS / name).read_text(encoding='utf-8-sig')


def test_setup_detects_crewx_cli_acp_and_builds_if_missing():
    s = ps('Setup-KiroBYO.ps1')
    for item in ('KiroCrew.exe', 'kiro-cli.exe', 'kiro-byo-acp.exe',
                 'Build-Windows-ACP-Exe.ps1', 'Configure-KiroCrew-BYO-Native.ps1',
                 'Doctor', 'Switch-KiroCrew-Engine.cmd'):
        if item == 'Doctor':
            assert 'Configure-KiroCrew-BYO-Native.ps1' in s
        else:
            assert item in s
    assert 'native-launch.json' in s
    assert 'DesktopDirectory' not in s
    assert 'WScript.Shell' not in s
    assert 'Make-LauncherShortcut' not in s
    assert 'native-cli' not in s  # delegated to existing native launch setup


def test_launcher_is_per_process_only_and_never_forces_crew_shutdown():
    code = '\n'.join(ps(x) for x in (
        'Native-Launcher-Common.ps1', 'Switch-KiroCrew-Engine.ps1',
        'Start-KiroCrew-BYO.ps1', 'Start-KiroCrew-Official.ps1'))
    assert 'CloseMainWindow()' in code
    assert 'Get-CimInstance Win32_Process' in code
    assert 'Confirm-BYOSwitch' in code
    assert 'Test-BYODoctor' in code
    assert "'KIROCREW_KIRO_BIN'" in code
    assert 'EnvironmentVariables.Remove($key)' in code
    assert 'native-last-launch.json' in code
    active = '\n'.join(line for line in code.splitlines()
                       if not line.lstrip().startswith('#'))
    assert not any(token in active for token in (
        'Stop-Process ', 'taskkill.exe ', '/F ', 'Set-ItemProperty -Path HK'))


def test_uninstaller_preserves_sensitive_data():
    s=ps('Uninstall-KiroBYO.ps1')
    assert 'Remove-BYO-Native-Setup.ps1' in s
    assert 'Remove-OwnedShortcut' not in s
    assert 'DesktopDirectory' not in s
    assert 'WScript.Shell' not in s
    assert "'Switch-KiroCrew-Engine.cmd'" in s
    for danger in ('providers.json','sessions','rsi_ledger','AppData\\KiroCrew','Remove-Item -Recurse'):
        assert danger not in s


def test_build_is_local_byo_staged_and_not_crew_or_source_mutation():
    s=ps('Build-Windows-ACP-Exe.ps1')
    assert "Join-Path $env:LOCALAPPDATA 'KiroBYO'" in s
    assert "Join-Path $work 'core-source'" in s
    assert "Push-Location $isolated" in s
    assert '--collect-data kiro_byo' in s
    smoke=ps('Smoke-ACP-Protocol-Windows.ps1')
    assert "Join-Path $env:LOCALAPPDATA 'KiroBYO\\build-smoke'" in smoke


def test_engine_proof_never_claims_doctor_only_as_host_validation():
    source = (ROOT/'backend/routes.py').read_text()
    assert '"verified_by_session": False' in source
    assert '"doctor_verified": False' in source
    assert '"actual_engine": "unverified"' in source
    assert 'host-correlated ACP initialize/session/new' in source


def test_five_languages_have_truthful_native_engine_keys():
    for name in ('zh-CN', 'zh-TW', 'en', 'ja', 'ko'):
        data=json.loads((LOCALES/(name+'.json')).read_text())
        assert data['harness.actual_engine']
        assert data['harness.actual_engine_unverified']
    ui=read_all_ui()
    for key in ('integration.legacy_bot_saved_spec_blocked', 'integration.legacy_bot_unverified'):
        assert f"tr('{key}')" in ui or key in ui
    assert "api('/engine-panel/install'" not in ui


def test_core_has_opt_in_source_guard_but_no_private_plugin_policy():
    assert not (ROOT/'src/kiro_byo/policy_packs/tiga.json').exists()
    assert not (ROOT/'src/kiro_byo/policy_packs/dyna.json').exists()
    assert not (ROOT/'src/kiro_byo/gaia_private').exists()
    assert 'confirm_host_modification=True' in (ROOT/'install_crew.py').read_text()
    assert 'source_contract' in (ROOT/'install_crew.py').read_text()
