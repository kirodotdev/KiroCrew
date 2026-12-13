"""Do not confuse Gateway restart, host adapter invocation and ACP success."""
from __future__ import annotations

import json
import os
from pathlib import Path
from tests._ui_sources import read_all_ui

from kiro_byo import bootstrap_patch
from kiro_byo.host import integration_manager as im
from kiro_byo.diagnostics.overview_state import build_overview_snapshot

ROOT = Path(__file__).resolve().parents[1]


def _fixture(tmp_path: Path, monkeypatch):
    home = tmp_path / 'home'
    data = home / 'data'
    data.mkdir(parents=True)
    runtime = tmp_path / 'site' / 'kiro_byo'
    runtime.mkdir(parents=True)
    build = 'a1b2c3'
    (runtime / '_bootstrap_state.json').write_text(json.dumps({
        'kiro_byo_build': build, 'kiro_byo_home': str(home),
    }), encoding='utf-8')
    (data / 'integration.json').write_text(json.dumps({
        'kiro_byo_build': build, 'kiro_byo_home': str(home),
        'installed_by_pid': os.getpid() - 1,
    }), encoding='utf-8')
    monkeypatch.setattr(bootstrap_patch, '__file__', str(runtime / 'bootstrap_patch.py'))
    monkeypatch.setattr(bootstrap_patch, 'is_crew_gateway_process', lambda: True)
    return home, data, build


def test_host_invocation_record_is_bounded_and_not_acp_proof(tmp_path, monkeypatch):
    home, data, build = _fixture(tmp_path, monkeypatch)
    assert bootstrap_patch._record_activation() is True
    activation = json.loads((data / 'activation.json').read_text(encoding='utf-8'))
    assert activation['evidence_kind'] == 'host_adapter_invoked'
    assert activation['pid'] == os.getpid()
    assert im._activation_is_live(activation, os.getpid() - 1, build,
                                  in_gateway=True, current_pid=os.getpid())
    assert not im._activation_is_live(activation, os.getpid() - 1, 'different',
                                      in_gateway=True, current_pid=os.getpid())
    assert not im._activation_is_live(activation, os.getpid() - 1, build,
                                      in_gateway=False, current_pid=os.getpid())
    # In the app shell this is never promoted to verified ACP session.
    assert 'host_acp_verified' not in activation


def test_non_gateway_or_installing_process_cannot_publish(tmp_path, monkeypatch):
    _, data, _ = _fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(bootstrap_patch, 'is_crew_gateway_process', lambda: False)
    assert not bootstrap_patch._record_activation()
    assert not (data / 'activation.json').exists()
    monkeypatch.setattr(bootstrap_patch, 'is_crew_gateway_process', lambda: True)
    installed = json.loads((data / 'integration.json').read_text())
    installed['installed_by_pid'] = os.getpid()
    (data / 'integration.json').write_text(json.dumps(installed))
    assert not bootstrap_patch._record_activation()
    assert not (data / 'activation.json').exists()


def test_symlink_marker_is_not_overwritten(tmp_path, monkeypatch):
    _, data, _ = _fixture(tmp_path, monkeypatch)
    foreign = tmp_path / 'foreign'
    foreign.write_text('safe', encoding='utf-8')
    (data / 'activation.json').symlink_to(foreign)
    assert bootstrap_patch._record_activation() is False
    assert foreign.read_text(encoding='utf-8') == 'safe'


def test_legacy_marker_without_evidence_kind_does_not_prove_activation():
    assert not im._activation_is_live({'pid': 42, 'kiro_byo_build': 'b'}, 30, 'b',
                                      in_gateway=True, current_pid=42)


def test_restart_observed_without_adapter_invocation_is_not_restart_pending():
    assert im._restart_evidence(100, current_pid=100, in_gateway=True) == (True, False)
    assert im._restart_evidence(100, current_pid=101, in_gateway=True) == (False, True)
    assert im._restart_evidence(100, current_pid=101, in_gateway=False) == (False, False)


def _overview(*, providers=None, **values):
    integ = {'supported': True, 'installed': True, 'active': False,
             'restart_required': False, 'host_acp_verified': False}
    integ.update(values)
    return build_overview_snapshot(version='0.5.5', app_home='temporary',
                                   credential_backend='secure', providers=providers or [],
                                   runtime_capabilities={}, native_tools=[],
                                   integration=integ, diagnostics={})


def test_restart_not_inferred_from_missing_adapter_proof():
    assert _overview()['health']['state'] == 'integration_unverified'
    assert _overview(restart_required=True)['health']['state'] == 'restart_pending'
    # Host readiness does not require a live ACP acceptance, but provider setup
    # remains a genuine prerequisite for model use.
    assert _overview(active=True, adapter_invoked=True)['health']['state'] == 'needs_provider'
    assert _overview(restart_observed=True)['health']['state'] == 'needs_provider'
    assert _overview(restart_observed=True, providers=[{'models':['mimo-v2.6-flash']}])['health']['state'] == 'ready'
    assert _overview(active=True, adapter_invoked=True,
                     providers=[{'models':['mimo-v2.6-flash']}])['health']['state'] == 'ready'


def test_host_adapter_reference_resolves_to_a_real_shipped_module():
    harness=(ROOT/'integration/kiro_crew/current/overlay/src/kiro_crew/acp/harness/kiro_byo.py').read_text()
    assert 'from kiro_byo.bootstrap_patch import _record_activation' in harness
    assert (ROOT/'src/kiro_byo/bootstrap_patch.py').is_file()
    # No global Python startup hooks are installed.
    assert 'import kiro_byo.bootstrap_patch\\n' not in harness


def test_five_locales_have_post_restart_evidence_states():
    keys = ('integration.legacy_verification_pending', 'integration.legacy_install_first',
            'integration.legacy_proof_boundary', 'integration.legacy_adapter_invoked')
    for code in ('zh-CN','zh-TW','en','ja','ko'):
        data=json.loads((ROOT/'src/kiro_byo/locales'/f'{code}.json').read_text(encoding='utf-8'))
        assert all(data.get(k) for k in (*keys, 'integration.legacy_ready'))


def test_overview_does_not_confuse_source_integration_with_native_exe():
    ui=read_all_ui()
    assert "const hostInstalled=hostIntegrationMode&&!!integ.installed" in ui
    assert "const hostInstallComplete=hostInstalled&&integ.supported!==false&&!integ.repairable" in ui
    assert "const hostReady=hostInstallComplete&&!integ.restart_required" in ui
    assert "hostInstalled?(hostReady?tr('ui.df74584c3c8b')" in ui
    assert "i.installed?(i.host_acp_verified?tr('integration.legacy_host_acp_scope'):tr('integration.legacy_selector_guide')):tr('integration.legacy_install_first')" in ui
    assert "hostOperational?tr('integration.legacy_ready')" in ui
    assert "i.installed?(i.restart_required?tr('integration.legacy_restart'):tr('integration.legacy_verification_pending'))" in ui


def test_existing_install_with_stale_runtime_has_update_not_only_uninstall():
    ui=read_all_ui()
    assert "const hostUpdateNeeded=!!i.has_recorded_state&&(!i.installed||i.runtime_current===false||!!i.repairable)" in ui
    assert "i.has_recorded_state?tr('integration.legacy_update'):tr('integration.legacy_install')" in ui


def test_host_health_is_independent_of_acp_acceptance_and_keeps_diagnostic():
    providers = [{'models': ['mimo-v2.6-flash', 'mimo-v2.5-tts']}]
    ready = _overview(providers=providers, restart_observed=True,
                      host_acp_verified=False, host_acp_diagnostic='no_host_confirmation')
    assert ready['health'] == {'state': 'ready', 'label': '运行正常', 'tone': 'success'}
    assert ready['integration']['host_runtime_ready'] is True
    assert ready['integration']['host_acp_verified'] is False
    assert ready['integration']['host_acp_diagnostic'] == 'no_host_confirmation'
    assert all(alert['tone'] != 'warning' for alert in ready['alerts'])
    # A disk-only install, a pending restart, or a broken patch must never be
    # turned green by a previous success count or a stale acceptance file.
    pending = _overview(providers=providers)
    assert pending['health']['state'] == 'integration_unverified'
    assert not pending['integration']['host_runtime_ready']
    restarting = _overview(providers=providers, restart_observed=True,
                           restart_required=True)
    assert restarting['health']['state'] == 'restart_pending'
    damaged = _overview(providers=providers, active=True, repairable=True)
    assert damaged['health']['state'] == 'repairable'
    uninstalled = _overview(providers=providers, installed=False, active=True)
    assert uninstalled['health']['state'] == 'needs_integration'
