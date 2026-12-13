"""RC3: a confirmed ACP session must not disappear if the marker file fails."""
import json

from kiro_byo import host_acp_evidence as evidence
from kiro_byo.host import integration_manager as integration
from kiro_byo import process_role


def _setup(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    data = home / 'data'
    data.mkdir(parents=True)
    runtime = tmp_path / 'site-packages' / 'kiro_byo'
    runtime.mkdir(parents=True)
    build = 'build-for-test'
    (runtime / '_bootstrap_state.json').write_text(json.dumps({
        'kiro_byo_home': str(home), 'kiro_byo_build': build,
    }))
    (data / 'integration.json').write_text(json.dumps({
        'kiro_byo_home': str(home), 'kiro_byo_build': build,
        'installed_by_pid': 19,
    }))
    activation = {'evidence_kind': 'host_adapter_invoked',
                  'kiro_byo_build': build, 'gateway_instance': 'c' * 32,
                  'pid': 300}
    (data / 'activation.json').write_text(json.dumps(activation))
    monkeypatch.setattr(evidence, '__file__', str(runtime / 'host_acp_evidence.py'))
    monkeypatch.setattr(process_role, 'is_crew_gateway_process', lambda: True)
    monkeypatch.setattr(evidence.os, 'getpid', lambda: 300)
    evidence._HOST_ACCEPTED_IN_PROCESS.clear()
    return home, data, build, activation


def test_host_acceptance_survives_disk_write_failure(tmp_path, monkeypatch):
    home, data, build, activation = _setup(tmp_path, monkeypatch)
    def fail_write(*args, **kwargs):
        raise PermissionError('Windows blocked temp marker')
    monkeypatch.setattr(evidence.tempfile, 'mkstemp', fail_write)
    assert not evidence.record_host_session_acceptance()  # disk persistence failed
    assert not (data / 'acp_host_acceptance.json').exists()
    assert integration._host_acp_observed(home, build, activation, 19,
                                          in_gateway=True, current_pid=300)
    assert not integration._host_acp_observed(home, build, activation, 19,
                                              in_gateway=True, current_pid=301)
    assert not integration._host_acp_observed(home, 'other-build', activation, 19,
                                              in_gateway=True, current_pid=300)
    changed = dict(activation, gateway_instance='d' * 32)
    assert not integration._host_acp_observed(home, build, changed, 19,
                                              in_gateway=True, current_pid=300)


def test_no_false_proof_without_actual_host_ack(tmp_path, monkeypatch):
    home, data, build, activation = _setup(tmp_path, monkeypatch)
    assert not integration._host_acp_observed(home, build, activation, 19,
                                              in_gateway=True, current_pid=300)
    assert integration._host_acp_diagnostic(home, build, activation, 19) == 'no_host_confirmation'
    # Restart creates a fresh activation and must not reuse a former proof.
    assert evidence.record_host_session_acceptance()
    assert integration._host_acp_diagnostic(home, build, activation, 19) == 'confirmed'
    activation['gateway_instance'] = 'd' * 32
    assert integration._host_acp_diagnostic(home, build, activation, 19) == 'marker_mismatch'
    evidence._HOST_ACCEPTED_IN_PROCESS.clear()
