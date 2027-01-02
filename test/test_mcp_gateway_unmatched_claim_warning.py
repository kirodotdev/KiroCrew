"""gatewayd names, once, a session claim whose stubs never registered.

A session's claim reaches gatewayd before its stubs, so ``claim-noop`` is the
normal first answer and its INFO line is written on every healthy start too. The
heartbeat sweep is what follows it up: past the session start budget, a claim
still matched by no stub of its session, for a session the gateway built stub
entries for (its ``agent-binding`` names an agent), is logged once at WARNING with the session key
and pid, never the token, and counted. A stub that registers under the claimed
runtime clears it; another session's stub there does not. A session built no
such stub stays quiet, and so do a confined session (every stub but the control
plane's runs its server per chat and never registers), one whose runtime has
exited, and one a stub under that runtime already answers as.

The bound is patched to 0 on the facade, so one sweep after the claim reaches it.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, cast

import pytest

from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.xdist_group("mcp_gateway")

# A live runtime: the sweep drops the claim of one that has exited.
_PID = os.getpid()
_KEY = "dashboard:unmatched-claim-chat"
_PARENT = "dashboard:unmatched-claim-parent"
_UNMATCHED = "kirocrew.mcp_gateway.claims.unmatched"


class _TickPool:
    """An empty pool that counts the heartbeat sweeps that reached their end."""

    def __init__(self) -> None:
        self.sweeps = 0

    async def snapshot(self) -> list[Any]:
        return []

    async def reap_draining(self) -> list[Any]:
        self.sweeps += 1
        return []


class _CountingRecorder:
    def __init__(self) -> None:
        self.names: list[str] = []

    def counter(self, name: str, value: int = 1, *, attrs: Any = None, **_kw: Any) -> None:
        self.names.append(name)


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _CountingRecorder:
    rec = _CountingRecorder()
    monkeypatch.setattr("kiro_crew.metrics.provider.get_recorder", lambda: rec)
    # raising=False: the bound is read by name from the facade, and a tree without
    # it must still run these tests to their assertions.
    monkeypatch.setattr(gw, "_UNMATCHED_CLAIM_WARN_SECS", 0.0, raising=False)
    # The runtime is this process: no connection another test left under it.
    monkeypatch.delitem(gw._CONN_INDEX, _PID, raising=False)
    return rec


def _claim(token: str) -> dict[str, Any]:
    return {
        "type": "claim",
        "pid": _PID,
        "caller": {"session_key": _KEY},
        "stub_session_token": token,
    }


async def _sweep(pool: _TickPool) -> None:
    """Run the heartbeat until one whole sweep has finished after this call."""
    stop = asyncio.Event()
    target = pool.sweeps + 2
    task = asyncio.create_task(gw._heartbeat_sweeper(cast(Any, pool), 0.01, stop))
    try:
        await async_wait_until(lambda: pool.sweeps >= target)
    finally:
        stop.set()
        await await_until(task, what="the heartbeat sweeper")


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and "matched no stub connection" in r.getMessage()
    ]


@pytest.mark.asyncio
async def test_a_claim_whose_stubs_never_register_is_named_once(
    recorder: _CountingRecorder, caplog: pytest.LogCaptureFixture
) -> None:
    token = "tok-unmatched-never-came"
    gw._bind_agents(token, frozenset({"crew-agent"}), _PID)
    pool = _TickPool()
    with caplog.at_level(logging.INFO):
        assert (await gw._apply_claim(_claim(token)))["type"] == "claim-noop"
        await _sweep(pool)
        # The session's next turn claims again; it is not named a second time.
        assert (await gw._apply_claim(_claim(token)))["type"] == "claim-noop"
        await _sweep(pool)

    warned = _warnings(caplog)
    assert len(warned) == 1, warned
    assert f"pid={_PID}" in warned[0] and f"session_key={_KEY}" in warned[0]
    assert token not in caplog.text
    assert recorder.names.count(_UNMATCHED) == 1


@pytest.mark.asyncio
async def test_a_stub_that_registers_under_the_claimed_runtime_clears_it(
    recorder: _CountingRecorder, caplog: pytest.LogCaptureFixture
) -> None:
    token = "tok-unmatched-stub-came"
    gw._bind_agents(token, frozenset({"crew-agent"}), _PID)
    conn = gw._StubConn("stub-came", [_PID + 1, _PID], "srv", None, {}, "nonce", token)
    with caplog.at_level(logging.INFO):
        assert (await gw._apply_claim(_claim(token)))["type"] == "claim-noop"
        gw._conn_index_add(conn)
        try:
            await _sweep(_TickPool())
        finally:
            gw._conn_index_discard(conn)

    assert _warnings(caplog) == []
    assert _UNMATCHED not in recorder.names


@pytest.mark.asyncio
@pytest.mark.parametrize("session", ["no-binding", "confined", "runtime-exited"])
async def test_a_session_owed_no_registering_stub_is_never_named(
    session: str,
    recorder: _CountingRecorder,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No agent binding (the gateway started it with no stub that reaches
    gatewayd), a confined runtime (every stub but the control plane's runs per
    chat), or a runtime gone."""
    token = f"tok-unmatched-{session}"
    if session != "no-binding":
        gw._bind_agents(token, frozenset({"crew-agent"}), _PID)
    if session == "confined":
        gw._confine(token, _PID, None)
    if session == "runtime-exited":
        monkeypatch.setattr("kiro_crew.platform_compat.pid_exists", lambda pid: pid != _PID)
    with caplog.at_level(logging.INFO):
        assert (await gw._apply_claim(_claim(token)))["type"] == "claim-noop"
        await _sweep(_TickPool())

    assert _warnings(caplog) == []
    assert _UNMATCHED not in recorder.names


@pytest.mark.asyncio
async def test_another_sessions_stub_under_the_runtime_does_not_hide_it(
    recorder: _CountingRecorder, caplog: pytest.LogCaptureFixture
) -> None:
    """A ``spawn_run`` child shares its parent's runtime: the parent's stub is
    indexed under the pid, so the child's claim is not a ``claim-noop``, but no
    stub of the child's session is there."""
    token = "tok-unmatched-child"
    gw._bind_agents(token, frozenset({"crew-agent"}), _PID)
    parent = gw._StubConn(
        "stub-parent",
        [_PID + 1, _PID],
        "srv",
        CallerContext(session_key=_PARENT),
        {},
        "n",
        "tok-parent",
    )
    gw._conn_index_add(parent)
    try:
        with caplog.at_level(logging.INFO):
            assert (await gw._apply_claim(_claim(token)))["type"] != "claim-noop"
            await _sweep(_TickPool())
    finally:
        gw._conn_index_discard(parent)

    warned = _warnings(caplog)
    assert len(warned) == 1, warned
    assert recorder.names.count(_UNMATCHED) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [False, True], ids=["own-runtime", "shared-runtime"])
async def test_a_tokenless_stub_clears_it_only_on_a_runtime_no_other_session_holds(
    shared: bool, recorder: _CountingRecorder, caplog: pytest.LogCaptureFixture
) -> None:
    token = f"tok-unmatched-tokenless-{shared}"
    gw._bind_agents(token, frozenset({"crew-agent"}), _PID)
    conns = []
    if shared:
        conns.append(
            gw._StubConn(
                "stub-co",
                [_PID + 1, _PID],
                "srv",
                CallerContext(session_key=_PARENT),
                {},
                "n",
                "tok-co",
            )
        )
        gw._conn_index_add(conns[0])
    try:
        with caplog.at_level(logging.INFO):
            await gw._apply_claim(_claim(token))
            tokenless = gw._StubConn("stub-tokenless", [_PID + 2, _PID], "srv", None, {}, "n", "")
            conns.append(tokenless)
            gw._conn_index_add(tokenless)
            await _sweep(_TickPool())
    finally:
        for conn in conns:
            gw._conn_index_discard(conn)

    assert len(_warnings(caplog)) == (1 if shared else 0)


@pytest.mark.asyncio
async def test_a_session_its_older_token_stub_still_answers_as_is_not_named(
    recorder: _CountingRecorder, caplog: pytest.LogCaptureFixture
) -> None:
    """A live MCP re-inject whose server set did not change claims with a new
    token and sends no request: the session keeps its older-token stubs."""
    token = "tok-unmatched-reinjected"
    gw._bind_agents(token, frozenset({"crew-agent"}), _PID)
    old = gw._StubConn(
        "stub-old-token",
        [_PID + 1, _PID],
        "srv",
        CallerContext(session_key=_KEY),
        {},
        "n",
        "tok-older",
    )
    gw._conn_index_add(old)
    try:
        with caplog.at_level(logging.INFO):
            await gw._apply_claim(_claim(token))
            await _sweep(_TickPool())
    finally:
        gw._conn_index_discard(old)

    assert _warnings(caplog) == []
    assert _UNMATCHED not in recorder.names


def test_the_table_keeps_bounded_fields_and_reports_its_evictions(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from kiro_crew.mcp_gateway.daemon import identity

    gw._note_unmatched_claim("tok-long-key", "k" * 2000, _PID)
    gw._note_unmatched_claim("t" * 1000, _KEY, _PID)
    assert dict(gw._UNMATCHED_CLAIMS) == {}

    monkeypatch.setattr(identity, "_MAX_TOKEN_BINDINGS", 1)
    with caplog.at_level(logging.WARNING):
        gw._note_unmatched_claim("tok-evict-0", _KEY, _PID)
        # Already named: dropping it loses nothing, so it is not counted.
        gw._UNMATCHED_CLAIMS["tok-evict-0"] = (_KEY, _PID, None)
        gw._note_unmatched_claim("tok-evict-1", _KEY, _PID)
        assert gw._UNMATCHED_CLAIMS_EVICTED[0] == 0
        gw._note_unmatched_claim("tok-evict-2", _KEY, _PID)
    assert list(gw._UNMATCHED_CLAIMS) == ["tok-evict-2"]
    assert gw._UNMATCHED_CLAIMS_EVICTED[0] == 1
    assert caplog.text.count("the oldest is forgotten") == 1
