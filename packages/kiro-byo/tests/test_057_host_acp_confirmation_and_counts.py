"""RC3 host-attested ACP state and complete model-count contract."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_byo import host_acp_evidence as evidence
from kiro_byo.host import integration_manager as integration
from kiro_byo.models import provider_admin


def _fixture(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    data = home / 'data'
    data.mkdir(parents=True)
    runtime = tmp_path / 'site-packages' / 'kiro_byo'
    runtime.mkdir(parents=True)
    build = 'current-rc3-build'
    (runtime / '_bootstrap_state.json').write_text(json.dumps({
        'kiro_byo_home': str(home), 'kiro_byo_build': build,
    }), encoding='utf-8')
    (data / 'integration.json').write_text(json.dumps({
        'kiro_byo_home': str(home), 'kiro_byo_build': build, 'installed_by_pid': 19,
    }), encoding='utf-8')
    activation = {
        'evidence_kind': 'host_adapter_invoked', 'kiro_byo_build': build,
        'pid': 300, 'gateway_instance': 'a' * 32,
    }
    (data / 'activation.json').write_text(json.dumps(activation), encoding='utf-8')
    monkeypatch.setattr(evidence, '__file__', str(runtime / 'host_acp_evidence.py'))
    return home, data, build, activation


def test_host_confirmed_session_is_not_inferred_from_child_only(tmp_path, monkeypatch):
    home, data, build, activation = _fixture(tmp_path, monkeypatch)
    assert not integration._host_acp_observed(home, build, activation, 19,
                                              in_gateway=True, current_pid=300)
    # Calling child recorder cannot satisfy the host proof. The parent pid
    # check is separate from host confirmation.
    monkeypatch.setenv('KIRO_BYO_HOME', str(home))
    monkeypatch.setattr(evidence.os, 'getppid', lambda: 300)
    assert evidence.record_session_response()
    assert not integration._host_acp_observed(home, build, activation, 19,
                                              in_gateway=True, current_pid=300)


def test_host_acceptance_records_only_gateway_bound_non_sensitive_proof(tmp_path, monkeypatch):
    home, data, build, activation = _fixture(tmp_path, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(evidence.os, 'getpid', lambda: 300)
        assert evidence.record_host_session_acceptance()
    record = json.loads((data / 'acp_host_acceptance.json').read_text())
    assert record['evidence_kind'] == evidence.HOST_ACCEPTANCE_KIND
    assert not any(key in record for key in ('sessionId', 'prompt', 'api_key', 'tools', 'agent', 'model'))
    assert evidence.host_acceptance_for_current_gateway(record, activation, build,
                                                       gateway_pid=300, installed_by_pid=19)
    assert integration._host_acp_observed(home, build, activation, 19,
                                          in_gateway=True, current_pid=300)
    assert not integration._host_acp_observed(home, build, activation, 19,
                                              in_gateway=False, current_pid=300)
    assert not integration._host_acp_observed(home, build, activation, 19,
                                              in_gateway=True, current_pid=301)
    assert not integration._host_acp_observed(home, 'stale-build', activation, 19,
                                              in_gateway=True, current_pid=300)
    record['recorded_at'] = (datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
    # Same Gateway evidence remains valid while idle; restart changes instance.
    assert evidence.host_acceptance_for_current_gateway(record, activation, build,
                                                        gateway_pid=300, installed_by_pid=19)
    record['recorded_at'] = 'garbage'
    assert not evidence.host_acceptance_for_current_gateway(record, activation, build,
                                                            gateway_pid=300, installed_by_pid=19)
    activation['gateway_instance'] = 'b' * 32
    assert not evidence.host_acceptance_for_current_gateway(record, activation, build,
                                                            gateway_pid=300, installed_by_pid=19)


def test_host_proof_refuses_child_pid_and_symlink(tmp_path, monkeypatch):
    home, data, build, activation = _fixture(tmp_path, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(evidence.os, 'getpid', lambda: 301)
        assert not evidence.record_host_session_acceptance()
    assert not (data / 'acp_host_acceptance.json').exists()
    dest = tmp_path / 'keep.json'
    dest.write_text('untouched')
    (data / 'acp_host_acceptance.json').symlink_to(dest)
    with monkeypatch.context() as patch:
        patch.setattr(evidence.os, 'getpid', lambda: 300)
        assert not evidence.record_host_session_acceptance()
    assert dest.read_text() == 'untouched'
    assert not integration._host_acp_observed(home, build, activation, 19,
                                              in_gateway=True, current_pid=300)


def test_harness_only_records_after_validated_mode_and_bound_handle():
    root = Path(__file__).resolve().parents[1]
    source = (root / 'integration/kiro_crew/current/overlay/src/kiro_crew/acp/harness/kiro_byo.py').read_text()
    assert 'state["mode_validated"] = True' in source
    assert 'if state.get("mode_validated"):' in source
    assert 'record_host_session_acceptance()' in source
    assert 'def bind_session_handle' in source
    assert 'await close_session()' in source


def test_connection_probe_reports_full_catalog_and_chat_subset(monkeypatch):
    called = []
    from kiro_byo.models.discovery import DiscoveredModel
    models = [DiscoveredModel(str(i), str(i), agent_candidate=kind)
              for i, kind in enumerate((True, True, False, False, False, None))]
    def discover(*args, **kwargs):
        called.append(kwargs)
        return 'https://provider.test/v1', 'custom', 'Provider', models
    monkeypatch.setattr(provider_admin, '_discover_with_root_fallback', discover)
    result = provider_admin.probe_provider_connection(
        base_url='https://provider.test/v1', api_key='test-key'
    )
    assert called == [{'include_non_agent': True}]
    assert result['connection_evidence'] == 'catalogue-response'
    assert result['model_count'] == 6
    assert result['agent_model_count'] == 2
    assert result['specialist_model_count'] == 3
    assert result['unknown_model_count'] == 1
