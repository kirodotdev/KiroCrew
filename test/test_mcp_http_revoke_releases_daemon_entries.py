"""A session's ``http_revoke`` releases what it left in gatewayd's per-session tables.

With the runtime fabric on, the daemon's token bindings, agent bindings and session
folders drop past their bound only an entry whose runtime is gone (``live_bound``).
A shared KAS engine outlives every session it serves, so without a release at the
session's end each ended session kept its three entries until that engine exited,
up to the 65,536 ceiling. The end of a session reaches gatewayd as its stub token's
``http_revoke`` (``http_front.apply_revoke``), which now drops the token's bindings
and, unless another binding or a live grant still names its session key, the
session's folder.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import folder_scope
from kiro_crew.mcp_gateway import http_front as hf
from kiro_crew.mcp_gateway.daemon import identity

#: The shared engine every session below runs on: this process, alive for the test.
ENGINE = os.getpid()
START = platform_compat.get_process_start_id(ENGINE)


def _clear() -> None:
    identity._TOKEN_BINDINGS.clear()
    identity._AGENT_BINDINGS.clear()
    folder_scope.forget_session_folders()
    hf._REVOKED_STUBS.clear()
    hf._GRANTS.clear()


@pytest.fixture(autouse=True)
def _tables(_floor_monkeypatch: pytest.MonkeyPatch, runtime_fabric_on: None):
    # A grant needs a listening front and a Register frame; neither is under test.
    _floor_monkeypatch.setitem(hf._STATE, "port", 1)
    _floor_monkeypatch.setattr(hf, "_register_for", lambda name, argv, pid, tok: {"server": name})
    _clear()
    yield
    _clear()


def _token(n: int) -> str:
    return f"stub-{n:04d}-" + "t" * 32


def _claim(token: str, key: str, folder: Path) -> None:
    """What a session's ``claim`` and ``agent-binding`` frames write in gatewayd."""
    caller = CallerContext(session_key=key, session_type="dashboard", from_gateway=True)
    identity._bind_token(token, caller, ENGINE, START)
    identity._bind_agents(token, frozenset({"probe"}), ENGINE, START)
    folder_scope.record_session_folder(key, str(folder), pid=ENGINE, pid_start_id=START)


def _grant(token: str, key: str, folder: Path) -> str:
    frame: dict[str, Any] = {
        "token": secrets.token_hex(32),
        "pid": ENGINE,
        "pid_start_id": START,
        "caller": {"session_key": key},
        "servers": {"kirocrew-core": []},
        "stub_session_token": token,
        "work_dir": str(folder),
    }
    assert hf.apply_grant(frame, ENGINE, ENGINE)["type"] == "http-granted"
    return hf.token_digest(frame["token"])


def _revoke(token: str) -> None:
    answer = hf.apply_revoke({"stub_session_token": token}, ENGINE, ENGINE)
    assert answer == {"type": "http-revoked"}


def _left() -> dict[str, int]:
    from kiro_crew.mcp_gateway import folder_scope_fabric

    return {
        "token bindings": len(identity._TOKEN_BINDINGS),
        "agent bindings": len(identity._AGENT_BINDINGS),
        "folders": len(folder_scope._FOLDERS),
        "folder runtimes": len(folder_scope_fabric._RUNTIMES),
    }


def test_a_revoke_releases_the_sessions_token_binding_agent_binding_and_folder(tmp_path: Path):
    tokens = [_token(n) for n in range(20)]
    for n, token in enumerate(tokens):
        _claim(token, f"dashboard:worker-{n}", tmp_path)
        _grant(token, f"dashboard:worker-{n}", tmp_path)
    assert _left() == dict.fromkeys(_left(), 20)
    for token in tokens:
        _revoke(token)
    assert _left() == dict.fromkeys(_left(), 0)
    assert hf._GRANTS == {}
    # The late-grant fence stays: each revoked token is still refused a grant.
    assert list(hf._REVOKED_STUBS) == tokens


def test_past_the_bound_every_ended_session_on_a_live_engine_is_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The bound only drops a gone runtime's entry; the revoke is what frees an ended one."""
    monkeypatch.setattr(identity, "_MAX_TOKEN_BINDINGS", 8)
    monkeypatch.setattr(folder_scope, "_MAX_SESSIONS", 8)
    for n in range(40):
        _claim(_token(n), f"dashboard:worker-{n}", tmp_path)
        _revoke(_token(n))
    assert _left() == dict.fromkeys(_left(), 0)


def test_one_sessions_revoke_leaves_every_other_session(tmp_path: Path):
    for n in range(5):
        _claim(_token(n), f"dashboard:worker-{n}", tmp_path / f"w{n}")
    _revoke(_token(2))
    kept = [_token(n) for n in (0, 1, 3, 4)]
    assert list(identity._TOKEN_BINDINGS) == kept
    assert list(identity._AGENT_BINDINGS) == kept
    assert list(folder_scope._FOLDERS) == [f"dashboard:worker-{n}" for n in (0, 1, 3, 4)]
    assert folder_scope.session_folder("dashboard:worker-3") == str(tmp_path / "w3")


def test_a_late_revoke_keeps_the_folder_a_newer_life_of_the_key_recorded(tmp_path: Path):
    """A resumed session claims under its new token before the old life's revoke lands."""
    _claim(_token(1), "dashboard:chat", tmp_path)
    _claim(_token(2), "dashboard:chat", tmp_path)
    _revoke(_token(1))
    assert list(identity._TOKEN_BINDINGS) == [_token(2)]
    assert list(identity._AGENT_BINDINGS) == [_token(2)]
    assert folder_scope.session_folder("dashboard:chat") == str(tmp_path)
    _revoke(_token(2))
    assert folder_scope.session_folder("dashboard:chat") == ""
    assert _left() == dict.fromkeys(_left(), 0)


def test_a_live_grant_of_the_key_keeps_its_folder(tmp_path: Path):
    """Another live session of the same key holds only a grant: its folder stays."""
    _claim(_token(1), "dashboard:chat", tmp_path)
    _grant(_token(2), "dashboard:chat", tmp_path)
    _revoke(_token(1))
    assert identity._TOKEN_BINDINGS == {}
    assert folder_scope.session_folder("dashboard:chat") == str(tmp_path)
    _revoke(_token(2))
    assert folder_scope.session_folder("dashboard:chat") == ""


def test_a_claim_that_lands_after_its_revoke_is_not_kept(tmp_path: Path):
    """A start cancelled while its claim was in flight: the claim lost the race."""
    _claim(_token(0), "dashboard:keep", tmp_path)
    _revoke(_token(1))
    _claim(_token(1), "dashboard:late", tmp_path)
    assert list(identity._TOKEN_BINDINGS) == [_token(0)]
    assert list(identity._AGENT_BINDINGS) == [_token(0)]


def test_a_revoke_of_an_unknown_token_changes_nothing(tmp_path: Path):
    _claim(_token(1), "dashboard:a", tmp_path)
    _grant(_token(1), "dashboard:a", tmp_path)
    _revoke(_token(9))
    assert list(identity._TOKEN_BINDINGS) == [_token(1)]
    assert list(identity._AGENT_BINDINGS) == [_token(1)]
    assert folder_scope.session_folder("dashboard:a") == str(tmp_path)
    assert len(hf._GRANTS) == 1


def test_a_revoke_from_another_peer_releases_nothing(tmp_path: Path):
    _claim(_token(1), "dashboard:a", tmp_path)
    answer = hf.apply_revoke({"stub_session_token": _token(1)}, ENGINE + 1, ENGINE)
    assert answer == {"type": "http-refused", "reason": "not the owner"}
    assert _left() == dict.fromkeys(_left(), 1)


def test_with_the_fabric_off_a_claim_is_bound_as_on_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Off, no revoke is served, and a claim's binding keeps main's oldest-first bound."""
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    monkeypatch.setattr(identity, "_MAX_TOKEN_BINDINGS", 2)
    hf._REVOKED_STUBS[_token(3)] = None
    for n in range(4):
        caller = CallerContext(session_key=f"dashboard:w{n}", from_gateway=True)
        identity._bind_token(_token(n), caller, ENGINE, START)
    assert list(identity._TOKEN_BINDINGS) == [_token(2), _token(3)]
