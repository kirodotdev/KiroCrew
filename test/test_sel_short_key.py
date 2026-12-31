"""A trust-root key too short to sign with: no traceback, and the recorded events stay readable.

``sel()`` returns a stand-in that signs nothing with the weak key, drops a non-critical
write with one plain warning, still refuses a critical one, and reads the live log so
``kirocrew security events`` can list what was already recorded.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
from unittest.mock import MagicMock

import pytest
from cli_commands_coverage_helpers import _ns

from kiro_crew import cli_commands as cc
from kiro_crew import security_posture as posture
from kiro_crew import sel as sel_mod
from kiro_crew.dashboard.handlers import core
from kiro_crew.dashboard.handlers.core import api_security_posture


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


def _event() -> sel_mod.SecurityEvent:
    return sel_mod.SecurityEvent("e1", "2026-05-13T00:00:00Z", "api_access", "a", "b", "c", "d")


def _fail_appends(mp, log, error) -> None:
    mp.setattr(log, "_append_lines_locked", MagicMock(side_effect=error))


async def _posture_problems() -> dict[str, str]:
    """The controls ``GET /api/security/posture`` sends a ``recording_problem`` for."""
    resp = await api_security_posture(MagicMock())
    controls = json.loads(resp.body)["controls"]
    return {c["key"]: c["recording_problem"] for c in controls if "recording_problem" in c}


@pytest.mark.asyncio
async def test_the_posture_route_sends_the_repair_line_as_the_audit_rows_state(short_trust_root):
    problems = await _posture_problems()

    assert list(problems) == ["audit_surfaces"]
    assert problems["audit_surfaces"].startswith("The security log signing key")
    assert "Restore it from backup, or remove it" in problems["audit_surfaces"]


@pytest.mark.asyncio
async def test_a_key_repaired_mid_request_never_leaves_a_repair_line_without_the_state(
    short_trust_root, monkeypatch
):
    async def build_then_repair():
        snapshot = posture.build_posture_snapshot()
        (short_trust_root / "trust" / "sel_hmac.key").unlink()
        return snapshot

    monkeypatch.setattr(core, "build_posture_snapshot_async", build_then_repair)

    assert list(await _posture_problems()) == ["audit_surfaces"]


@pytest.mark.asyncio
async def test_a_log_whose_state_cannot_be_read_leaves_the_posture_answer_up(monkeypatch):
    broken = MagicMock(side_effect=RuntimeError("boom"))
    monkeypatch.setattr(core, "_sel", broken)
    monkeypatch.setattr(sel_mod, "sel", broken)

    controls = json.loads((await api_security_posture(MagicMock())).body)["controls"]

    assert [c["key"] for c in controls if c["unavailable"]] == ["audit_surfaces"]
    assert not any("recording_problem" in c for c in controls)


@pytest.mark.asyncio
async def test_the_posture_route_reports_a_log_that_cannot_open(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("sel-unopenable")
    (home / "trust").write_text("not a directory")
    _isolate(home, monkeypatch)

    problems = await _posture_problems()

    assert list(problems) == ["audit_surfaces"]
    assert problems["audit_surfaces"].startswith("The security log cannot be opened (")


@pytest.mark.asyncio
async def test_the_posture_route_reports_lost_writes_until_a_batch_lands(
    tmp_path_factory, monkeypatch
):
    _isolate(tmp_path_factory.mktemp("sel-lost-writes"), monkeypatch)
    log = sel_mod.sel()
    batch = [_event()]

    with monkeypatch.context() as mp:
        _fail_appends(mp, log, OSError(errno.EROFS, "read-only"))
        log._flush_with_retry(batch)
    problems = await _posture_problems()

    assert list(problems) == ["audit_surfaces"]
    assert f"could not be written to the security log {log._path}" in problems["audit_surfaces"]

    log._flush_with_retry(batch)
    assert log.dropped_events == 1
    assert await _posture_problems() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("critical", [False, True], ids=["fallback_lands", "critical_lands"])
@pytest.mark.parametrize("lost_in", ["on_loop_drop", "off_loop_write", "writer_loop"])
async def test_the_posture_route_reports_events_lost_outside_the_writers_retry(
    lost_in, critical, tmp_path_factory, monkeypatch
):
    _isolate(tmp_path_factory.mktemp("sel-lost-early"), monkeypatch)
    log = sel_mod.sel()
    monkeypatch.setattr(log, "_ensure_writer", MagicMock(side_effect=RuntimeError("no thread")))

    with monkeypatch.context() as mp:
        if lost_in == "on_loop_drop":
            log.log(_event())
        elif lost_in == "off_loop_write":
            _fail_appends(mp, log, OSError(errno.ENOSPC, "full"))
            await asyncio.to_thread(log.log, _event())
        else:
            _fail_appends(mp, log, ValueError("cannot serialize"))
            log._queue.put(_event())
            log._queue.put(None)
            log._writer_loop()

    assert list(await _posture_problems()) == ["audit_surfaces"]

    await asyncio.to_thread(log.log, _event(), critical=critical)
    assert await _posture_problems() == {}


@pytest.mark.asyncio
async def test_the_posture_route_sends_no_problem_while_the_log_records(
    tmp_path_factory, monkeypatch
):
    _isolate(tmp_path_factory.mktemp("sel-healthy-posture"), monkeypatch)

    assert await _posture_problems() == {}
