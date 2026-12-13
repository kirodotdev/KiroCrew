"""App-owned engine UX contract. Host GUI/E2E is never faked by these tests."""
from pathlib import Path
from tests._ui_sources import read_all_ui
import hashlib
import json
import os
from types import SimpleNamespace
import pytest
from backend.engine_panel import (
    EnginePanelError, verify_bundle, panel_snapshot, install_component, VERSION,
)


def build_bundle(tmp_path):
    app = tmp_path / 'app'
    native = app / 'native'
    native.mkdir(parents=True)
    content = b'MZ' + b'BYO Windows fixture only' * 10
    (native / 'kiro-byo-acp.exe').write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    (native / 'BYO-ACP-BUILD.json').write_text(json.dumps({
        'schema_version': 1, 'file': 'kiro-byo-acp.exe', 'version': VERSION,
        'sha256': digest, 'build_source': 'Build-Windows-ACP-Exe.ps1',
        'official_signed': False,
    }))
    return app, digest


def env_tree(tmp_path):
    local = tmp_path / 'Local'
    profile = tmp_path / 'User'
    crew = local / 'Programs' / 'KiroCrew' / 'KiroCrew.exe'
    cli = local / 'Programs' / 'Kiro' / 'bin' / 'kiro-cli.exe'
    agent = profile / '.kiro' / 'agents' / 'kirocrew.json'
    for file in (crew, cli, agent):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b'MZ' + b'fixture')
    home = tmp_path / 'ByoHome'
    home.mkdir()
    return {'LOCALAPPDATA': str(local), 'USERPROFILE': str(profile),
            'PATH': ''}, home, crew, cli


def fake_runner(argv, *, env, stdout, stderr, timeout, check, **kwargs):
    return SimpleNamespace(returncode=0, stdout='kiro-byo-acp ' + VERSION)


def test_missing_bundle_is_not_fabricated(tmp_path):
    snap = panel_snapshot(tmp_path, platform='win32', environ={'LOCALAPPDATA': str(tmp_path)})
    assert snap['bundle_verified'] is False
    assert snap['actual_engine'] == 'unverified'
    assert 'restart_supported' not in snap
    with pytest.raises(EnginePanelError) as err:
        verify_bundle(tmp_path)
    assert err.value.code == 'ENGINE_EXE_MISSING'


def test_bundle_integrity_and_manifest_are_strict(tmp_path):
    app, digest = build_bundle(tmp_path)
    assert verify_bundle(app)['sha256'] == digest
    (app/'native'/'kiro-byo-acp.exe').write_bytes(b'MZtampered')
    with pytest.raises(EnginePanelError) as err:
        verify_bundle(app)
    assert err.value.code == 'ENGINE_HASH_MISMATCH'
    _, _ = build_bundle(tmp_path/'another')


def test_app_panel_setup_writes_only_byo_owned_paths(tmp_path):
    app, digest = build_bundle(tmp_path)
    env, home, crew, cli = env_tree(tmp_path)
    calls = []
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return fake_runner(argv, **kwargs)
    result = install_component(app, home, environ=env, platform='win32', runner=run)
    assert result['doctor_checked_once'] is True
    assert result['host_acp_verified'] is False
    assert result['actual_engine'] == 'unverified'
    cfg = json.loads((Path(env['LOCALAPPDATA'])/'KiroBYO'/'native-launch.json').read_text())
    assert cfg['byo_home'] == str(home)
    assert cfg['crew_exe'] == str(crew)
    assert cfg['real_kiro_cli_exe'] == str(cli)
    assert hashlib.sha256((Path(cfg['byo_acp_exe'])).read_bytes()).hexdigest() == digest
    assert len(calls) == 5
    assert calls[-1][0][-4:] == ['doctor','--agent','kirocrew','--json']
    assert calls[-1][1]['env']['KIROCREW_KIRO_BIN'].endswith('.exe')
    assert cfg['byo_acp_exe'] != calls[-1][1]['env']['KIROCREW_KIRO_BIN']
    assert panel_snapshot(app, environ=env, platform='win32')['component_installed'] is True


def test_doctor_failure_leaves_config_unwritten(tmp_path):
    app, _ = build_bundle(tmp_path)
    env, home, _, _ = env_tree(tmp_path)
    def failing(argv, **kwargs):
        return SimpleNamespace(returncode=1,stdout='') if 'doctor' in argv else SimpleNamespace(returncode=0,stdout='kiro-byo-acp ' + VERSION)
    with pytest.raises(EnginePanelError) as err:
        install_component(app, home, environ=env, platform='win32', runner=failing)
    assert err.value.code == 'ENGINE_PROBE_FAILED'
    root = Path(env['LOCALAPPDATA'])/'KiroBYO'
    assert not (root/'native-launch.json').exists()
    assert not (root/'bin'/'kiro-byo-acp.exe').exists()
    assert list((root/'bin').glob('*.exe')) == []


def test_existing_executable_cannot_be_overwritten(tmp_path):
    app, _ = build_bundle(tmp_path)
    env, home, _, _ = env_tree(tmp_path)
    target = Path(env['LOCALAPPDATA'])/'KiroBYO'/'bin'/'kiro-byo-acp.exe'
    target.parent.mkdir(parents=True)
    target.write_bytes(b'existing engine')
    with pytest.raises(EnginePanelError) as err:
        install_component(app, home, environ=env, platform='win32', runner=fake_runner)
    assert err.value.code == 'ENGINE_EXISTING_EXE_CONFLICT'
    assert target.read_bytes() == b'existing engine'


def test_symlink_destination_fails_closed(tmp_path):
    app, _ = build_bundle(tmp_path)
    env, home, _, _ = env_tree(tmp_path)
    root = Path(env['LOCALAPPDATA'])/'KiroBYO'
    root.mkdir()
    (root/'bin').symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(EnginePanelError) as err:
        install_component(app, home, environ=env, platform='win32', runner=fake_runner)
    assert err.value.code == 'ENGINE_PATH_UNSAFE'


def test_app_has_no_private_engine_switch():
    root=Path(__file__).resolve().parents[1]
    ui=read_all_ui()
    backend=(root/'backend/routes.py').read_text()
    from backend import engine_panel
    assert "api('/engine-panel/switch'" not in ui
    assert '/engine-panel/switch' not in backend
    assert not hasattr(engine_panel, 'guarded_switch_request')
    assert 'confirmEngineSwitch' not in ui and 'engineChoice' not in ui
    assert 'integration.legacy_selector_guide' in ui


def test_five_locales_and_app_routes_present():
    root=Path(__file__).resolve().parents[1]
    ui=read_all_ui()
    backend=(root/'backend/routes.py').read_text()
    assert "api('/engine-panel/install'" not in ui
    assert "api('/engine-panel/switch'" not in ui
    assert "'/harness/select'" not in ui
    for route in ('/engine-panel', '/engine-panel/install'):
        assert route in backend
    for language in ('zh-CN','zh-TW','en','ja','ko'):
        data=json.loads((root/'src/kiro_byo/locales'/f'{language}.json').read_text())
        for key in ('harness.panel.title','harness.panel.install','harness.panel.restart_blocked',
                    'harness.panel.host_selector_guide'):
            assert data[key]


def test_wrong_version_fails_before_config(tmp_path):
    app, _ = build_bundle(tmp_path)
    env, home, _, _ = env_tree(tmp_path)
    def wrong_version(argv, **kwargs):
        return SimpleNamespace(returncode=0,stdout='kiro-byo-acp 0.5.4')
    with pytest.raises(EnginePanelError) as err:
        install_component(app, home, environ=env, platform='win32', runner=wrong_version)
    assert err.value.code == 'ENGINE_VERSION_MISMATCH'
    assert not (Path(env['LOCALAPPDATA'])/'KiroBYO'/'native-launch.json').exists()
