"""The Register frame gatewayd builds for a session it serves over HTTP.

A stub builds its Register in its own process, from its own argv and env. The front
builds the same frame inside gatewayd (``http_front._register_for``), where the env
is gatewayd's: anything the stub would read from its env about the SESSION comes
from the grant instead.
"""

from __future__ import annotations

import os
import secrets
import threading
from typing import Any

import pytest

from kiro_crew.mcp_caller import ORIGIN_CONDUCTOR, ORIGIN_PERSON
from kiro_crew.mcp_gateway import http_front as hf
from kiro_crew.start_priority import StartPriority

ME = os.getpid()


@pytest.fixture(autouse=True)
def _front(_floor_monkeypatch):
    _floor_monkeypatch.setitem(hf._STATE, "port", 1)
    _floor_monkeypatch.setattr(
        hf,
        "_register_for",
        # What build_register_payload reads from gatewayd's own env: whatever is there.
        lambda name, argv, pid, tok: {"type": "register", "server_name": name, "origin": "x"},
    )
    hf._GRANTS.clear()
    yield
    hf._GRANTS.clear()


def _grant(origin: str) -> dict[str, Any]:
    token = secrets.token_hex(32)
    frame: dict[str, Any] = {
        "token": token,
        "pid": ME,
        "caller": {"session_key": "dashboard:chat-a", "origin": origin},
        "servers": {"kirocrew-core": []},
        "stub_session_token": "stub-a",
    }
    assert hf.apply_grant(frame, ME, ME)["type"] == "http-granted"
    return hf._GRANTS[hf.token_digest(token)].registers["kirocrew-core"]


def test_a_persons_grant_registers_with_the_foreground_start_priority():
    register = _grant(ORIGIN_PERSON)
    assert register.get("start_priority") == StartPriority.FOREGROUND.value
    assert "origin" not in register


@pytest.mark.asyncio
async def test_the_daemon_builds_a_grant_s_registers_off_its_loop(monkeypatch):
    """The build reads sidecars and hashes binaries; on the loop it stalls every call."""
    threads: list[int] = []

    def build(name: str, argv: list[str], pid: int, tok: str) -> dict[str, Any]:
        threads.append(threading.get_ident())
        return {"type": "register", "server_name": name}

    monkeypatch.setattr(hf, "_register_for", build)
    token = secrets.token_hex(32)
    frame: dict[str, Any] = {
        "type": "http_grant",
        "token": token,
        "pid": ME,
        "caller": {"session_key": "dashboard:chat-a", "origin": ORIGIN_PERSON},
        "servers": {"kirocrew-core": []},
        "stub_session_token": "stub-a",
    }
    # What the daemon's control handler does with the frame (``daemon/control.py``).
    prepared = await hf.prepare_per_chat(frame, ME, ME)
    assert hf.apply_grant(frame, ME, ME, prepared)["type"] == "http-granted"
    assert len(threads) == 1 and threads[0] != threading.get_ident()
    register = hf._GRANTS[hf.token_digest(token)].registers["kirocrew-core"]
    assert register["start_priority"] == StartPriority.FOREGROUND.value


def test_an_unusable_launch_is_refused_as_before(monkeypatch):
    def build(name: str, argv: list[str], pid: int, tok: str) -> dict[str, Any]:
        raise ValueError("the stub argv names another server")

    monkeypatch.setattr(hf, "_register_for", build)
    frame = {
        "token": secrets.token_hex(32),
        "pid": ME,
        "caller": {"session_key": "dashboard:chat-a"},
        "servers": {"kirocrew-core": []},
    }
    answer = hf.apply_grant(frame, ME, ME, {"registers": hf._build_registers(frame)})
    assert answer == {"type": "http-refused", "reason": "unusable launch: kirocrew-core"}


@pytest.mark.parametrize("origin", [ORIGIN_CONDUCTOR, ""])
def test_any_other_grant_registers_as_background(origin):
    register = _grant(origin)
    assert "start_priority" not in register
    assert "origin" not in register
