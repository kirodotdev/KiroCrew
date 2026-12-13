"""Source-level acceptance coverage for A; never mistake for Windows E2E."""
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
TOOLS=ROOT/'tools'

def script(name):
    return (TOOLS/name).read_text(encoding='utf-8-sig')

def test_build_uses_current_local_appdata_output_for_advanced_build():
    s=script('Configure-KiroCrew-BYO-Native.ps1')
    assert "Join-Path $env:LOCALAPPDATA 'KiroBYO\\bin\\kiro-byo-acp.exe'" in s
    assert "windows-dist\\kiro-byo-acp.exe" not in s

def test_setup_has_no_desktop_icon_dependency_and_preserves_switching():
    s=script('Setup-KiroBYO.ps1')
    assert 'DesktopDirectory' not in s
    assert 'WScript.Shell' not in s
    assert 'Make-LauncherShortcut' not in s
    assert 'Switch-KiroCrew-Engine.cmd' in s
    assert "'Configure-KiroCrew-BYO-Native.ps1'" in s
    assert "安装预检未通过，启动配置未完成" in s
    menu=script('Switch-KiroCrew-Engine.cmd')
    assert 'choice /C 120' in menu
    assert '-Target %TARGET%' in menu
    assert 'official' in menu and 'byo' in menu


def test_uninstaller_cleans_only_byo_owned_scripts_without_touching_desktop():
    s=script('Uninstall-KiroBYO.ps1')
    assert 'DesktopDirectory' not in s
    assert 'Remove-OwnedShortcut' not in s
    assert 'WScript.Shell' not in s
    assert "'Switch-KiroCrew-Engine.cmd'" in s
    assert 'Remove-BYO-Native-Setup.ps1' in s

def test_windows_prepbuild_e2e_check_is_not_fake_windows_evidence():
    s=script('Test-KiroBYO-Windows-Package.ps1')
    for token in ('RequireNoPython','CheckInstalled', 'official_signed', 'Get-FileHash',
                  'acp --help', 'launcher_menu', 'native-launch.json',
                  'real_crew_gui_accepted=$false', 'host_acp_session=\'not_verified\''):
        assert token in s
    assert 'A-preflight-' in s  # append new reports; do not overwrite old evidence
    assert 'DesktopDirectory' not in s
    assert 'providers.json' not in s and 'rsi_ledger' not in s
    build=script('Build-KiroBYO-Windows-Launcher-Package.ps1')
    assert "'Switch-KiroCrew-Engine.cmd'" in build
    assert "'Test-KiroBYO-Windows-Package.ps1'" in build
    assert "& (Join-Path $stage 'Test-KiroBYO-Windows-Package.ps1') -PackageDir $stage" in build

def test_b_trim_is_still_blocked():
    for name in ('install_crew.py','src/kiro_byo/host/integration_manager.py',
                 'src/kiro_byo/host/integration_recovery.py','backend/_runtime_dependencies.py'):
        assert (ROOT/name).exists()
