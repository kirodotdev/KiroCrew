"""A trust-root key too short to sign with: no traceback, and the recorded events stay readable.

``sel()`` returns a stand-in that signs nothing with the weak key, drops a non-critical
write with one plain warning, still refuses a critical one, and reads the live log so
``kirocrew security events`` can list what was already recorded.
"""

from __future__ import annotations

import json
import logging

import pytest
from cli_commands_coverage_helpers import _ns

from kiro_crew import cli_commands as cc
from kiro_crew import security_posture as posture
from kiro_crew import sel as sel_mod


def _isolate(home, monkeypatch):
    monkeypatch.setattr(sel_mod, "_default_dir", lambda: home)
    monkeypatch.setattr(sel_mod, "_unavailable_warned", False, raising=False)
    monkeypatch.setattr(sel_mod, "_unavailable_dropped", 0, raising=False)
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_instance", None)


@pytest.fixture
def short_trust_root(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("sel-short-key")
    (home / "trust").mkdir()
    (home / "trust" / "sel_hmac.key").write_bytes(b"abcd")
    rows = [
        {"timestamp": "2026-11-30T10:00:00+00:00", "event_type": "api_access", "operation": op}
        for op in ("yolo_on", "yolo_off")
    ]
    (home / "security_events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    _isolate(home, monkeypatch)
    return home


def test_a_short_key_drops_writes_with_one_plain_warning(short_trust_root, caplog):
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sel"):
        sel_mod.sel().log_api_access(caller="cli", operation="gateway_restart", outcome="ok")
        sel_mod.sel().log_api_access(caller="cli", operation="gateway_restart", outcome="ok")

    warnings = [r for r in caplog.records if "security event log is unavailable" in r.getMessage()]
    assert len(warnings) == 1
    assert "signing key" in warnings[0].getMessage()
    assert "Restore it from backup, or remove it" in warnings[0].getMessage()
    assert warnings[0].exc_info is None
    assert (short_trust_root / "trust" / "sel_hmac.key").read_bytes() == b"abcd"


def test_a_short_key_still_refuses_a_critical_audit(short_trust_root):
    with pytest.raises(sel_mod.SelHmacKeyTooShort, match="too short") as raised:
        sel_mod.sel().log_api_access(caller="cli", operation="x", outcome="ok", critical=True)

    assert isinstance(raised.value, RuntimeError)
    assert raised.value.key_path == short_trust_root / "trust" / "sel_hmac.key"


def test_a_short_key_still_lists_the_recorded_events(short_trust_root):
    log = sel_mod.sel()

    assert [r["operation"] for r in log.recent(limit=10)] == ["yolo_off", "yolo_on"]
    assert "too short" in sel_mod.sel_key_problem(log)


def test_a_healthy_log_reports_no_key_problem(tmp_path_factory, monkeypatch):
    _isolate(tmp_path_factory.mktemp("sel-healthy-key"), monkeypatch)

    assert sel_mod.sel_key_problem(sel_mod.sel()) == ""


def test_security_events_warns_and_lists_with_a_short_key(short_trust_root, capsys):
    cc._security(_ns(sec_action="events", limit=5))

    captured = capsys.readouterr()
    assert "yolo_on" in captured.out and "yolo_off" in captured.out
    assert "warning: The security log signing key" in captured.err
    assert "Traceback" not in captured.err


def test_security_events_by_type_warns_and_counts_the_live_log(short_trust_root, capsys):
    cc._security(_ns(sec_action="events", by_type=True))

    captured = capsys.readouterr()
    assert "  api_access  2 event(s)" in captured.out
    assert captured.err.startswith("warning: The security log signing key")
    assert "Traceback" not in captured.err


def test_security_verify_says_the_key_is_too_short_in_one_line(short_trust_root, capsys):
    with pytest.raises(SystemExit) as exc:
        cc._security(_ns(sec_action="verify"))

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert "too short" in err and "remove it to start a new chain" in err


def test_the_security_posture_audit_row_shows_the_repair_line(short_trust_root):
    controls = posture.build_posture_snapshot()["controls"]

    summary = next(c for c in controls if c["key"] == "audit_surfaces")["summary"]

    assert "The security log signing key" in summary
    assert "Restore it from backup, or remove it" in summary
    assert "the chain is verifiable" not in summary
