"""RC2 compatibility UI regression: no fake EXE requirement on host-source path."""
from __future__ import annotations
import json
from pathlib import Path
from tests._ui_sources import read_all_ui

from backend.engine_panel import panel_snapshot, project_host_and_native_status

ROOT = Path(__file__).resolve().parents[1]


def test_real_app_prefers_existing_source_guarded_adapter_over_absent_exe(tmp_path):
    snap = panel_snapshot(ROOT, environ={'LOCALAPPDATA': str(tmp_path)}, platform='win32')
    assert snap['host_integration_available'] is True
    assert snap['recommended_install_path'] == 'host_source_preflight'
    assert snap['bundle_verified'] is False  # absence of exe is fine for this path
    assert snap['actual_engine'] == 'unverified'
    assert snap['host_acp_verified'] is False


def test_native_only_app_still_requires_an_actual_verified_exe(tmp_path):
    snap = panel_snapshot(tmp_path, environ={'LOCALAPPDATA': str(tmp_path)}, platform='win32')
    assert snap['host_integration_available'] is False
    assert snap['recommended_install_path'] == 'native_exe'
    assert snap['bundle_verified'] is False
    assert snap['setup_action'] == 'blocked'


def test_quick_integration_preserves_host_installed_and_active_fields(tmp_path):
    app = tmp_path / 'app'
    (app/'integration/kiro_crew/current/overlay').mkdir(parents=True)
    native={'active_candidate':False, 'override_executable_exists':False}
    observed={'installed':True,'active':True,'has_recorded_state':True,'supported':True}
    projected = project_host_and_native_status(observed, native, app)
    assert projected['deployment_mode']=='source-guarded-acp-gateway'
    assert projected['installed'] is True and projected['active'] is True
    assert projected['legacy_patches_present'] is True
    assert projected['native_engine'] is native
    assert 'deployment_mode' not in observed  # no mutation of observed evidence


def test_no_fake_installed_claim_when_only_native_candidate_exists(tmp_path):
    native={'active_candidate':True,'override_executable_exists':True}
    observed={'installed':False,'active':False,'has_recorded_state':False}
    projected = project_host_and_native_status(observed, native, tmp_path)
    assert projected['deployment_mode']=='native-executable-override'
    assert not projected['installed'] and not projected['active']


def test_app_installer_exposes_guarded_preflight_not_exe_block():
    ui=read_all_ui()
    routes=(ROOT/'backend/routes.py').read_text(encoding='utf-8')
    assert "const crew=h('div',{className:'ka-col'},hostIntegrationPanel)" in ui
    assert "i.source_contract_status==='passed'&&i.supported===true" in ui
    assert 'onClick:()=>onAuditReload?.()' in ui
    assert 'disabled:busy||!hostPreflightPassed' in ui
    assert "api('/integration/install'" in ui
    assert 'confirm_host_modification=True' in routes
    assert 'owner_gate(request, "host_integration_install")' in routes
    assert "integ[\"installed\"] = bool(native" not in routes
    assert "api('/engine-panel/install'" not in ui  # retired in RC3 patch-only mode
    assert 'ENGINE_SOURCE_PATCH_REQUIRED' in routes
    assert "const crew=h('div',{className:'ka-col'},hostIntegrationPanel)" in ui


def test_new_host_preflight_strings_exist_in_all_five_languages():
    keys=('integration.legacy_check','integration.legacy_check_help',
          'integration.legacy_preflight_pending')
    for lang in ('zh-CN','zh-TW','en','ja','ko'):
        file=ROOT/'src/kiro_byo/locales'/f'{lang}.json'
        data=json.loads(file.read_text(encoding='utf-8'))
        assert all(isinstance(data.get(k),str) and data[k] for k in keys)
    assert '不需要 Windows EXE' in json.loads((ROOT/'src/kiro_byo/locales/zh-CN.json').read_text())['integration.legacy_preflight_pending']


def test_bot_member_permissions_are_not_edited_by_this_fix():
    patch=(ROOT/'src/kiro_byo/host/crew_current_patch.py').read_text()
    assert 'ACP_BACKENDS_MATE_WORKER_KIT' in patch
    assert 'ACP_BACKENDS_MEMBER_DISPATCH' in patch
    assert (ROOT/'src/kiro_byo/acp/acp_adapter.py').is_file()
