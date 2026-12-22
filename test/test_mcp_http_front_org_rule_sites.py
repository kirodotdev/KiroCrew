"""Each call site of the HTTP front's organization rule, through its real caller.

``test_mcp_http_front_org_rule.py`` pins the verdict and the gate by calling
``http_rule`` itself. These go through the code that calls it, so a call site that is
dropped goes red here: the reader loop keeps a session's rule frames
(``runtime_reader_loop``), a start's bind sends gatewayd the verdict
(``http_session.note_http_session``), the turn boundary hands a session back
(``apply_pending_mcp_reinjection``), a session's end drops its frames
(``http_session.revoke_http_session``), and a re-grant to the daemon that holds the
grant updates its verdict (``http_front.apply_grant``). With the switch off none of
them keeps or sends anything, as on main.
"""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp_http_front_helpers import release, start_front

from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_provider_mcp_reinject import apply_pending_mcp_reinjection
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.mcp_gateway import http_front, http_rule, http_session
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until

GOV = http_rule.GOVERNANCE
SBX = http_rule.SANDBOX
STUB = "stub-token-sites"
THIRD = "github"


@pytest.fixture(autouse=True)
def _clean():
    yield
    release()
    http_session._GRANTED.clear()
    http_front._GRANTS.clear()
    http_rule._HANDED_BACK.clear()


@pytest.fixture
def switch(monkeypatch: pytest.MonkeyPatch):
    """Set the switch: ``switch(True)`` on, ``switch(False)`` off (under any run)."""

    def _set(on: bool) -> None:
        if on:
            monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
        else:
            monkeypatch.delenv(RUNTIME_FABRIC_ENV, raising=False)

    return _set


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    monkeypatch.setattr(http_rule, "_send", lambda path, stub, rule: out.append((path, stub, rule)))
    return out


def _record(stub: str, servers: dict[str, list[str]]) -> http_session._Granted:
    frame = {
        "type": "http_grant",
        "token": stub * 2,
        "stub_session_token": stub,
        "caller": {"session_key": "dashboard:chat-a"},
        "servers": servers,
    }
    record = http_session._Granted("/sock", frame, 4242, 77)
    http_session._GRANTED[stub] = record
    return record


def _ruled(runtime: Any, sid: str, status: str) -> None:
    http_rule.note_frame(runtime, GOV, {"sessionId": sid, "policyState": "in-force"})
    http_rule.note_frame(runtime, SBX, {"sessionId": sid, "status": status})


# ── the reader loop ──


def _reader_runtime() -> tuple[AcpRuntime, asyncio.StreamReader]:
    rt = AcpRuntime(work_dir="/tmp")
    reader = asyncio.StreamReader()
    proc = MagicMock()
    proc.stdout = reader
    proc.stdin = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    rt._process = proc
    rt._pid = UNALLOCATABLE_PID
    rt._initialized = True
    return rt, reader


def _feed(reader: asyncio.StreamReader, obj: dict[str, Any]) -> None:
    reader.feed_data((json.dumps(obj) + "\n").encode())


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
async def test_the_reader_loop_keeps_a_sessions_rule_frames_with_the_switch_on(
    switch: Any, on: bool
) -> None:
    switch(on)
    rt, reader = _reader_runtime()
    queue: asyncio.Queue = asyncio.Queue()
    rt._session_queues["chat"] = queue
    reader._loop = asyncio.get_running_loop()  # type: ignore[attr-defined]
    task = asyncio.ensure_future(rt._reader_loop())
    try:
        # Both frames name a session that is not registered yet, as before the
        # session/new answer; a frame of a registered session follows, so once it
        # arrives the reader has handled the two.
        for method, params in (
            (GOV, {"sessionId": "s1", "isEnterprise": True, "policyState": "in-force"}),
            (SBX, {"sessionId": "s1", "status": "unavailable"}),
            ("session/update", {"sessionId": "chat"}),
        ):
            _feed(reader, {"jsonrpc": "2.0", "method": method, "params": params})
        await async_wait_until(lambda: not queue.empty() or task.done())
        assert not task.done()
        frames = rt.__dict__.get("_http_rule_frames", {})
        if not on:
            assert frames == {}
            return
        kept = frames["s1"]
        assert http_rule.verdict(kept.get(GOV), kept.get(SBX)) == http_rule.HAND_BACK
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


# ── the bind at a start, and the session's end ──


def test_a_noted_start_sends_gatewayd_its_verdict(switch: Any, sent: list) -> None:
    switch(True)
    runtime = SimpleNamespace()
    record = _record(STUB, {THIRD: []})
    _ruled(runtime, "s1", "unavailable")
    http_session.note_http_session(runtime, "s1", STUB)
    assert sent == [("/sock", STUB, http_rule.HAND_BACK)]
    assert record.frame["rule"] == http_rule.HAND_BACK


def test_off_a_noted_start_binds_and_sends_nothing(switch: Any, sent: list) -> None:
    switch(False)
    runtime = SimpleNamespace()
    _record(STUB, {THIRD: []})
    http_session.note_http_session(runtime, "s1", STUB)
    assert sent == [] and runtime.__dict__ == {}


def test_a_revoked_session_drops_its_rule_frames(
    switch: Any, sent: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(True)
    monkeypatch.setattr(http_session, "_send_revoke", lambda runtime, stub: None)
    runtime = SimpleNamespace()
    _record(STUB, {THIRD: []})
    _ruled(runtime, "s1", "unavailable")
    http_session.note_http_session(runtime, "s1", STUB)
    http_session.revoke_http_session(runtime, "s1")
    assert "s1" not in runtime._http_rule_frames
    assert "s1" not in runtime._http_rule_bound


# ── the turn boundary ──


class _Provider:
    def __init__(self, runtime: Any, session_id: str) -> None:
        self._runtime = runtime
        self._handle = SimpleNamespace(session_id=session_id)
        self.marked = 0

    def mark_mcp_config_changed(self) -> None:
        self.marked += 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "marked"), [("active", 1), ("unavailable", 1), ("disabled", 0)])
async def test_the_turn_boundary_hands_back_a_session_the_rule_sends_to_the_engine(
    switch: Any, sent: list, status: str, marked: int
) -> None:
    switch(True)
    runtime = SimpleNamespace()
    _record(STUB, {THIRD: []})
    _ruled(runtime, "s1", status)
    http_session.note_http_session(runtime, "s1", STUB)
    provider = _Provider(runtime, "s1")
    await apply_pending_mcp_reinjection(provider)  # type: ignore[arg-type]
    assert provider.marked == marked
    want = http_rule.HAND_BACK if marked else http_rule.PENDING
    assert http_rule.start_rule("dashboard:chat-a") == want


@pytest.mark.asyncio
async def test_off_the_turn_boundary_reads_no_rule(switch: Any, sent: list) -> None:
    switch(False)
    runtime = SimpleNamespace(_http_rule_bound={"s1": STUB})
    _record(STUB, {THIRD: []})
    provider = _Provider(runtime, "s1")
    await apply_pending_mcp_reinjection(provider)  # type: ignore[arg-type]
    assert provider.marked == 0 and sent == []


# ── a re-grant to the daemon that holds the grant ──


async def _daemon(reader, writer, identity) -> None:
    json.loads(await reader.readline())
    writer.write(b'{"type":"registered"}\n')
    await reader.readline()
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while await reader.readline():
        pass


@pytest.mark.asyncio
async def test_a_regrant_the_daemon_already_holds_takes_the_verdict_it_carries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    await start_front(_daemon, backend_up=lambda register: True)
    try:
        frame = {
            "type": "http_grant",
            "token": "d" * 64,
            "pid": os.getpid(),
            "pid_start_id": None,
            "stub_session_token": STUB,
            "caller": {"session_key": "dashboard:chat-a", "session_type": "dashboard"},
            "servers": {"kirocrew-core": [], THIRD: []},
        }
        http_front.apply_grant(frame, os.getpid(), os.getpid())
        grant = http_front._GRANTS[http_front.token_digest(frame["token"])]
        assert grant.rule == http_rule.PENDING
        answer = http_front.apply_grant(
            dict(frame, rule=http_rule.HAND_BACK, regrant=True), os.getpid(), os.getpid()
        )
        assert answer["type"] == "http-granted"
        assert http_front._GRANTS[http_front.token_digest(frame["token"])] is grant
        assert grant.rule == http_rule.HAND_BACK and grant.rule_known.is_set()
    finally:
        await http_front.stop()
