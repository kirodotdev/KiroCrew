"""A projection re-sent inside a person's turn loads with that turn's priority.

A person's turn whose MCP set changed re-sends the session's projection first: an
evict and a ``session/load``. That load mints the session's new grant, and the grant
is marked a person's only when the load's stubs carry the person's start priority
(``http_session._waited_on_by_a_person``). Marked, it is re-granted first after a
gatewayd restart; unmarked, it waits behind every other session (row "add under a
fleet, N=300": 281st of 282). A conductor's own turn, which its budget claim raises to
the person's lane, re-sends as a person's too, the mark its cold start already mints;
a worker's or a cron's turn keeps BACKGROUND.
"""

from __future__ import annotations

import os
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import cpu_lane
from kiro_crew.acp import session_provider_mcp_reinject as reinject
from kiro_crew.acp.client import AcpError
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.call_origin import stamp_session_origin
from kiro_crew.mcp_caller import ORIGIN_PERSON
from kiro_crew.mcp_gateway import http_listener, http_session
from kiro_crew.start_priority import StartPriority

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

SOCK = "/sock-reinject"
OLD_DAEMON, NEW_DAEMON, PORT = 41, 42, 4242
KEY = "dashboard:chat-person"


def _stub(name: str) -> dict[str, Any]:
    args = ["-s", "-P", "-m", http_session.STUB_MODULE, "--server", name, "--agent", "kirocrew"]
    return {"name": name, "command": "python3", "args": args, "env": []}


@pytest.fixture
def gateway(monkeypatch):
    """The gateway's grant table, a held listener and a daemon that grants everything."""
    sent: list[str] = []

    async def grant(socket_path: str, frame: dict[str, Any]) -> tuple:
        sent.append(frame["caller"]["session_key"])
        daemon = NEW_DAEMON if frame.get("regrant") else OLD_DAEMON
        return PORT, daemon, sorted(frame["servers"]), []

    async def ask(socket_path: str, frame: dict[str, Any]) -> Any:
        return {"type": "http-regrant-done"}

    serving = {"pid": OLD_DAEMON}
    monkeypatch.setattr(http_session, "_GRANTED", {})
    monkeypatch.setattr(http_session, "_PASS_TOLD", {})
    monkeypatch.setattr(http_session, "_grant", grant)
    monkeypatch.setattr(http_session, "_ask", ask)
    monkeypatch.setattr(
        http_session,
        "build_claim_frame",
        # The pid the real frame carries: a re-grant drops a record whose pid is gone,
        # and pid 0 exists only on POSIX (the signal goes to the process group).
        lambda pid, key, ch, tok, work_dir="": {"pid": pid, "caller": {"session_key": key}},
    )
    monkeypatch.setattr(http_listener, "held_port", lambda path: PORT)
    monkeypatch.setattr(http_listener, "serving_daemon", lambda path: serving["pid"])
    return SimpleNamespace(sent=sent, serving=serving)


async def _mint(key: str, start_priority: StartPriority) -> None:
    """What a session start does for its grant: stamp its stubs, then serve them over HTTP."""
    entries = await stamp_session_origin([_stub("kirocrew-core")], "kirocrew", start_priority, key)
    await http_session.serve_over_http(SOCK, os.getpid(), key, f"stub-{key}", entries)


def _provider() -> SimpleNamespace:
    async def load_session(*args: Any, start_priority=StartPriority.BACKGROUND, **kwargs: Any):
        # ``runtime_session_load``: the default is BACKGROUND, and the load's grant is minted
        # from its stubs as the real setup mints it. Stopped after, before the handle swap.
        await _mint(kwargs["session_key"], start_priority)
        raise RuntimeError("stop after the load's grant")

    runtime = MagicMock()
    runtime.acp_backend = ACP_BACKEND_KAS
    runtime.is_alive.return_value = True
    runtime.evict_session = AsyncMock()
    runtime.load_session = AsyncMock(side_effect=load_session)
    runtime.keep_record_on_teardown = lambda sid: nullcontext()
    old = MagicMock(session_id="sid-p", active_agent="kirocrew", _bound_cwd="/w")
    old._crew_agent = None
    old.kas_folder_hooks_projected = True
    old.member_dispatch_mounted = False
    return SimpleNamespace(
        _mcp_reinject_pending=True,
        _handle=old,
        _runtime=runtime,
        _session_key=KEY,
        _channel_id="",
        kas_memory_mode=None,
        _harness_options={},
    )


async def _reinject_in_a_turn(monkeypatch, priority: StartPriority) -> None:
    previous = cpu_lane.PRIORITY.get()
    cpu_lane.PRIORITY.set(priority)  # what turn_admission does for the turn
    try:
        with pytest.raises(AcpError):
            await reinject.apply_pending_mcp_reinjection(_provider())
    finally:
        cpu_lane.PRIORITY.set(previous)


@pytest.mark.asyncio
async def test_a_persons_reinject_mints_a_person_grant_re_granted_first(gateway, monkeypatch):
    for n in range(3):  # other sessions granted before the person's re-send
        await _mint(f"dashboard:worker-{n}", StartPriority.BACKGROUND)
    await _reinject_in_a_turn(monkeypatch, StartPriority.FOREGROUND)
    record = http_session._GRANTED[f"stub-{KEY}"]
    assert record.frame["caller"].get("origin") == ORIGIN_PERSON
    # gatewayd restarts: the pass grants the person's session first.
    gateway.sent.clear()
    gateway.serving["pid"] = NEW_DAEMON
    assert await http_session.regrant_after_restart(SOCK, NEW_DAEMON) == 4
    assert gateway.sent[0] == KEY


@pytest.mark.asyncio
async def test_a_workers_turn_reinject_mints_no_person_mark(gateway, monkeypatch):
    # A worker's or a cron's turn: its claim leaves the lane BACKGROUND.
    await _mint("dashboard:worker-0", StartPriority.BACKGROUND)
    await _reinject_in_a_turn(monkeypatch, StartPriority.BACKGROUND)
    record = http_session._GRANTED[f"stub-{KEY}"]
    assert record.frame["caller"].get("origin") != ORIGIN_PERSON
    gateway.sent.clear()
    gateway.serving["pid"] = NEW_DAEMON
    await http_session.regrant_after_restart(SOCK, NEW_DAEMON)
    assert gateway.sent == ["dashboard:worker-0", KEY]


def test_the_grant_line_names_the_session_its_origin_and_a_re_grant(monkeypatch, caplog):
    import logging

    from kiro_crew.mcp_gateway import http_front

    monkeypatch.setattr(http_front, "http_port", lambda: PORT)
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(http_front, "_backend_up", lambda register: True)
    frame = {
        "type": "http_grant",
        "token": "f" * 64,
        "pid": os.getpid(),
        "pid_start_id": None,
        "stub_session_token": "stub-log",
        "caller": {"session_key": "dashboard:chat\nforged", "origin": ORIGIN_PERSON},
        "servers": {"kirocrew-core": []},
        "regrant": True,
    }
    try:
        with caplog.at_level(logging.INFO, logger=http_front.logger.name):
            http_front.apply_grant(frame, os.getpid(), os.getpid())
    finally:
        for digest in list(http_front._GRANTS):
            http_front._drop(digest)
    [line] = [r.getMessage() for r in caplog.records if "grant recorded" in r.getMessage()]
    assert "session='dashboard:chat\\nforged' origin='person' regrant=True" in line


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_a_conductors_own_turn_reinjects_as_its_cold_start_does(gateway, monkeypatch):
    import asyncio

    from kiro_crew import turn_class
    from kiro_crew.agent_budget import AGENT_BUDGET, PRIORITY_CONDUCTOR
    from kiro_crew.session_parts import claims_fabric

    async def acquire(key: str, **kw: Any) -> None:
        return None

    async def classify_claim(key: str, backend_override: Any = None) -> tuple:
        return PRIORITY_CONDUCTOR, None, False  # the key owns a work ledger

    async def classify(key: str) -> tuple:
        return PRIORITY_CONDUCTOR, None

    monkeypatch.setattr(AGENT_BUDGET, "acquire", acquire)
    monkeypatch.setattr(AGENT_BUDGET, "release", lambda key: None)
    monkeypatch.setattr(turn_class, "classify_claim", classify_claim)
    monkeypatch.setattr(turn_class, "classify", classify)

    async def conductors_turn() -> StartPriority:
        # The turn's own claim, as turn_admission takes it for a resident session.
        async with claims_fabric._budget_claim(KEY, StartPriority.BACKGROUND, "kas") as lane:
            with pytest.raises(AcpError):
                await reinject.apply_pending_mcp_reinjection(_provider())
            return lane

    lane = await asyncio.ensure_future(conductors_turn())  # its own context: no leak
    re_sent = http_session._GRANTED[f"stub-{KEY}"].frame["caller"].get("origin")
    # The conductor's cold start under the same claim stamps with the priority it yields.
    await _mint("dashboard:cold-conductor", lane)
    cold = http_session._GRANTED["stub-dashboard:cold-conductor"].frame["caller"].get("origin")
    assert re_sent == cold == ORIGIN_PERSON
