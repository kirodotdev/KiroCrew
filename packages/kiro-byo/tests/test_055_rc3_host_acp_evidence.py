"""RC3 legacy-Python ACP evidence: fail closed and never grant Bot capabilities."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
from tests._ui_sources import read_all_ui
import threading

from kiro_byo import host_acp_evidence as evidence
from kiro_byo.host import integration_manager as integration
from kiro_byo.acp import acp_server


def _installed_fixture(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    data = home / "data"
    data.mkdir(parents=True)
    runtime = tmp_path / "site-packages" / "kiro_byo"
    runtime.mkdir(parents=True)
    build = "test-build"
    (runtime / "_bootstrap_state.json").write_text(json.dumps({
        "kiro_byo_home": str(home), "kiro_byo_build": build,
    }), encoding="utf-8")
    (data / "integration.json").write_text(json.dumps({
        "kiro_byo_home": str(home), "kiro_byo_build": build,
        "installed_by_pid": 19,
    }), encoding="utf-8")
    (data / "activation.json").write_text(json.dumps({
        "evidence_kind": "host_adapter_invoked",
        "pid": 300, "kiro_byo_build": build,
        "gateway_instance": "1" * 32,
    }), encoding="utf-8")
    monkeypatch.setattr(evidence, "__file__", str(runtime / "host_acp_evidence.py"))
    monkeypatch.setenv("KIRO_BYO_HOME", str(home))
    monkeypatch.setattr(evidence.os, "getppid", lambda: 300)
    return home, data, build


def test_record_requires_matching_host_parent_and_no_sensitive_fields(tmp_path, monkeypatch):
    home, data, build = _installed_fixture(tmp_path, monkeypatch)
    assert evidence.record_session_response()
    record = json.loads((data / "acp_session_evidence.json").read_text(encoding="utf-8"))
    assert record["evidence_kind"] == evidence.EVIDENCE_KIND
    assert record["gateway_pid"] == 300
    assert record["kiro_byo_build"] == build
    assert not any(x in record for x in ("sessionId", "prompt", "api_key", "tools", "permissions"))
    activation = json.loads((data / "activation.json").read_text())
    assert evidence.evidence_for_current_gateway(record, activation, build, gateway_pid=300,
                                                 installed_by_pid=19)
    assert not evidence.evidence_for_current_gateway(record, activation, build, gateway_pid=301,
                                                     installed_by_pid=19)
    assert not evidence.evidence_for_current_gateway(record, activation, "older-build",
                                                     gateway_pid=300, installed_by_pid=19)
    assert integration._child_acp_observed(home, build, activation, 19, in_gateway=True, current_pid=300)
    assert not integration._child_acp_observed(home, build, activation, 19, in_gateway=False, current_pid=300)


def test_mismatched_or_missing_parent_or_symlink_refuses(tmp_path, monkeypatch):
    home, data, _ = _installed_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(evidence.os, "getppid", lambda: 301)
    assert not evidence.record_session_response()
    assert not (data / "acp_session_evidence.json").exists()
    monkeypatch.setattr(evidence.os, "getppid", lambda: 300)
    monkeypatch.delenv("KIRO_BYO_HOME")
    assert not evidence.record_session_response()
    monkeypatch.setenv("KIRO_BYO_HOME", str(home))
    target = tmp_path / "foreign.json"
    target.write_text("untouched", encoding="utf-8")
    (data / "acp_session_evidence.json").symlink_to(target)
    assert not evidence.record_session_response()
    assert target.read_text(encoding="utf-8") == "untouched"


def test_stale_and_invalid_evidence_is_not_current(tmp_path, monkeypatch):
    _, data, build = _installed_fixture(tmp_path, monkeypatch)
    assert evidence.record_session_response()
    record = json.loads((data / "acp_session_evidence.json").read_text())
    activation = json.loads((data / "activation.json").read_text())
    record["recorded_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    assert not evidence.evidence_for_current_gateway(record, activation, build,
                                                     gateway_pid=300, installed_by_pid=19)
    record["recorded_at"] = "bad-date"
    assert not evidence.evidence_for_current_gateway(record, activation, build,
                                                     gateway_pid=300, installed_by_pid=19)


def test_initialize_only_records_no_session_success(monkeypatch):
    invoked = []
    stub = object.__new__(acp_server.AcpServer)
    stub._initialize_responded = threading.Event()
    stub.result = lambda request_id, result: invoked.append((request_id, result))
    monkeypatch.setattr(acp_server, "record_session_response", lambda: invoked.append("recorded"))
    acp_server.AcpServer._handle_initialize_request(stub, 8, {})
    assert stub._initialize_responded.is_set()
    assert len(invoked) == 1 and invoked[0][0] == 8
    # A successful initialize alone is not a full ACP session handshake.
    assert "recorded" not in invoked


def test_legacy_spawn_has_no_exe_requirement_and_member_gate_has_active_mode_check():
    root=Path(__file__).resolve().parents[1]
    adapter=(root/'integration/kiro_crew/current/overlay/src/kiro_crew/acp/harness/kiro_byo.py').read_text()
    patch=(root/'src/kiro_byo/host/crew_current_patch.py').read_text()
    assert 'argv = [crew_python, "-I", "-u", "-m", "kiro_byo", "acp"]' in adapter
    assert '"kiro-byo-acp.exe"' not in adapter
    assert "'backends_members.py': ('ACP_BACKENDS_MEMBER_CAPABILITIES','ACP_BACKENDS_MEMBER_DISPATCH','ACP_BACKENDS_MEMBER_PANEL','ACP_BACKENDS_MATE_WORKER_KIT')" in patch
    assert 'per_session_state = True' in adapter and 'def after_session_start(' in adapter


def test_ui_and_languages_report_observation_without_fake_bot_success():
    root=Path(__file__).resolve().parents[1]
    ui=read_all_ui()
    assert 'i.acp_child_response_observed?' in ui
    assert "i.native_registration?.bot_worker_source?.gates?.ACP_BACKENDS_MEMBER_CAPABILITIES!=='declared'" in ui
    for lang in ('zh-CN','zh-TW','en','ja','ko'):
        data=json.loads((root/'src/kiro_byo/locales'/f'{lang}.json').read_text(encoding='utf-8'))
        assert data['integration.legacy_child_acp_observed']
        assert data['integration.legacy_bot_saved_spec_blocked']
