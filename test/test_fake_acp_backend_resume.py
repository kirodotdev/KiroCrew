"""The fake ACP backend's opt-in session resume (``KIROCREW_FAKE_ACP_RESUME``).

In-process tests pin the frames and the files; one test replaces the real
process between turns, which is what a gateway restart does to the backend.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import platform_compat, session_map
from kiro_crew.testing import fake_acp_backend as fake
from kiro_crew.testing.harness import fake_acp_backend_launcher


@pytest.fixture
def kiro_home(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "kiro"
    monkeypatch.setenv("KIRO_HOME", str(home))
    # The suite pins the sessions dir; point the host's reader at the backend's.
    monkeypatch.setattr(session_map, "_KIRO_SESSIONS_DIR", home / "sessions" / "cli")
    monkeypatch.setattr(fake, "_SESSIONS", {})
    monkeypatch.setattr(fake, "_SESSION_AGENTS", {})
    monkeypatch.setattr(fake, "_TURN", None)
    monkeypatch.delenv(fake.RESUME_ENV, raising=False)
    monkeypatch.delenv(fake.NATIVE_STORE_ENV, raising=False)
    return home


def _call(monkeypatch, msg_id: int, method: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    buf = io.StringIO()
    monkeypatch.setattr(fake.sys, "stdout", buf)
    fake._handle({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params})
    return [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]


def _prompt(monkeypatch, sid: str, text: str) -> list[dict[str, Any]]:
    return _call(
        monkeypatch,
        5,
        "session/prompt",
        {"sessionId": sid, "prompt": [{"type": "text", "text": text}]},
    )


def _new(monkeypatch) -> str:
    (msg,) = _call(monkeypatch, 2, "session/new", {"cwd": "/work"})
    return msg["result"]["sessionId"]


def test_default_mode_keeps_load_session_false_and_writes_nothing(kiro_home, monkeypatch):
    (init,) = _call(monkeypatch, 1, "initialize", {})
    assert init["result"]["agentCapabilities"]["loadSession"] is False
    sid = _new(monkeypatch)
    _prompt(monkeypatch, sid, "hello")
    assert sid.startswith("fake-")
    assert not kiro_home.exists()
    (loaded,) = _call(monkeypatch, 3, "session/load", {"sessionId": sid})
    assert loaded["result"] == {}


def test_resume_mode_advertises_load_session(kiro_home, monkeypatch):
    monkeypatch.setenv(fake.RESUME_ENV, "1")
    (init,) = _call(monkeypatch, 1, "initialize", {})
    assert init["result"]["agentCapabilities"]["loadSession"] is True


def test_resume_mode_leaves_the_files_the_host_checks(kiro_home, monkeypatch):
    monkeypatch.setenv(fake.RESUME_ENV, "1")
    sid = _new(monkeypatch)
    assert not session_map.session_files_resumable(sid)  # no turn yet
    _prompt(monkeypatch, sid, "first question")
    assert (kiro_home / "sessions" / "cli" / f"{sid}.json").exists()
    assert session_map.session_files_resumable(sid)


def test_load_after_the_process_was_replaced_replays_earlier_turns(kiro_home, monkeypatch):
    monkeypatch.setenv(fake.RESUME_ENV, "1")
    sid = _new(monkeypatch)
    _prompt(monkeypatch, sid, "first question")
    monkeypatch.setattr(fake, "_SESSIONS", {})  # a new process knows no session
    frames = _call(monkeypatch, 6, "session/load", {"sessionId": sid, "cwd": "/work"})
    *updates, response = frames
    assert response["result"] == {"modes": {}}
    assert [u["params"]["update"]["sessionUpdate"] for u in updates] == [
        "user_message_chunk",
        "agent_message_chunk",
    ]
    assert all(u["params"]["update"]["_meta"] == {"kiro": {"replay": True}} for u in updates)
    assert updates[0]["params"]["update"]["content"]["text"] == "first question"
    assert updates[1]["params"]["update"]["content"]["text"] == fake.REPLY_TEXT
    # The loaded session answers a follow-up and keeps both turns.
    assert _prompt(monkeypatch, sid, "follow-up")[-1]["result"]["stopReason"] == "end_turn"
    jsonl = kiro_home / "sessions" / "cli" / f"{sid}.jsonl"
    assert len(jsonl.read_text().splitlines()) == 2


def test_load_of_an_unknown_session_is_an_error(kiro_home, monkeypatch):
    monkeypatch.setenv(fake.RESUME_ENV, "1")
    (msg,) = _call(
        monkeypatch, 7, "session/load", {"sessionId": "sess_" + "0" * 8 + "-" + "0" * 27}
    )
    assert "error" in msg
    (msg,) = _call(monkeypatch, 8, "session/load", {"sessionId": "../escape"})
    assert "error" in msg


def test_a_failed_or_naming_turn_is_not_kept(kiro_home, monkeypatch):
    monkeypatch.setenv(fake.RESUME_ENV, "1")
    sid = _new(monkeypatch)
    _prompt(monkeypatch, sid, f"{fake.NAMING_PROMPT_OPENING} a title")
    _prompt(monkeypatch, sid, fake.ERROR_TRIGGER)
    assert not session_map.session_files_resumable(sid)


# A Windows child needs SYSTEMROOT to start at all.
_WINDOWS_ENV = {k: os.environ[k] for k in ("SYSTEMROOT",) if k in os.environ}
_BACKEND = Path(fake.__file__)
_RESUME_BACKEND = _BACKEND.with_name("fake_acp_backend_resume.py")


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="Windows hands out a .cmd shim")
def test_launcher_names_the_resume_module_only_when_asked(tmp_path):
    assert fake_acp_backend_launcher(tmp_path, resume=True) == _RESUME_BACKEND
    assert fake_acp_backend_launcher(tmp_path) == _BACKEND


def _req(msg_id: int, method: str, params: dict[str, Any]) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}) + "\n"


def _spawn(script: Path, home: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, str(script), "acp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={"KIRO_HOME": str(home), "PATH": "", **_WINDOWS_ENV},
    )


def _finish(proc: subprocess.Popen[str]) -> list[dict[str, Any]]:
    """Close stdin (the backend exits on EOF) and return every frame left."""
    out = proc.stdout.read()
    proc.wait(timeout=60)
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def test_resume_launcher_carries_a_session_across_two_processes(tmp_path):
    launcher = _RESUME_BACKEND
    home = tmp_path / "kiro"

    one = _spawn(launcher, home)
    one.stdin.write(_req(1, "initialize", {}) + _req(2, "session/new", {"cwd": "/w"}))
    one.stdin.flush()
    assert json.loads(one.stdout.readline())["result"]["agentCapabilities"]["loadSession"] is True
    sid = json.loads(one.stdout.readline())["result"]["sessionId"]
    one.stdin.write(
        _req(
            3,
            "session/prompt",
            {"sessionId": sid, "prompt": [{"type": "text", "text": "remember me"}]},
        )
    )
    one.stdin.close()
    assert _finish(one)[-1]["result"]["stopReason"] == "end_turn"

    two = _spawn(launcher, home)  # the replaced process: it never saw `sid`
    two.stdin.write(_req(1, "session/load", {"sessionId": sid, "cwd": "/w"}))
    two.stdin.close()
    frames = _finish(two)
    assert frames[-1]["result"] == {"modes": {}}
    assert [f["params"]["update"]["content"]["text"] for f in frames[:-1]] == [
        "remember me",
        fake.REPLY_TEXT,
    ]

    three = _spawn(_BACKEND, home)  # the default backend
    three.stdin.write(_req(1, "initialize", {}))
    three.stdin.close()
    assert _finish(three)[0]["result"]["agentCapabilities"]["loadSession"] is False
