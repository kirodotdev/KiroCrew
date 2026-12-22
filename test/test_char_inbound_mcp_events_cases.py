"""Characterization: the auto MCP-events shim cases the case matrix found unpinned.

Event-routing plan, Phase 0, matrix ``inbound.md`` section ME. Each test pins what
``main`` does today for one row (its id opens the docstring), so the Phase 2a
adapter can be held to the same answers. No ports, no real server process: the
server is a stand-in client, and every wait is on a signal.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row

from kiro_crew.channel_host import auto_boot, auto_detect, shim
from kiro_crew.channel_host.mcp_http import ChannelServerError
from kiro_crew.testing.wait import async_wait_until, await_until

_STDIO = {"command": "/usr/bin/srv", "args": ["-x"], "env": {"A": "1"}}


@pytest.fixture(autouse=True)
def _fresh_cache() -> Any:
    auto_detect.reset_cache()
    yield
    auto_detect.reset_cache()


def _event(n: int) -> dict[str, Any]:
    return {"eventId": f"e{n}", "name": "github.changed", "data": {"text": f"#{n}"}}


def _open_bot() -> dict[str, Any]:
    return {"bot": SimpleNamespace(key="bot", agent="", agent_kind="", project="")}


def _supervisor(monkeypatch: Any, tmp_path: Path) -> Any:
    """A supervisor whose one Bot session ``dashboard:bot`` wants one shim on ``gh``."""

    class _Shim:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def run(self) -> None:
            await asyncio.Event().wait()

    monkeypatch.setattr(shim, "SpecEventsShim", _Shim)
    monkeypatch.setattr(
        auto_detect,
        "session_harness_events",
        lambda state, key: auto_detect.HarnessEvents(False, ""),
    )
    monkeypatch.setattr(
        auto_boot, "kit_servers", lambda key, agent, kind, wd=None, project="": {"gh": dict(_STDIO)}
    )
    monkeypatch.setattr(auto_boot, "_work_dir", lambda key, project="": str(tmp_path))
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)

    async def probe(name: str, e: dict[str, Any], **kw: Any) -> auto_detect.ServerEvents:
        return auto_detect.ServerEvents(True, ("github.changed",), "")

    monkeypatch.setattr(auto_detect, "probe_server_events", probe)
    orch = SimpleNamespace(dashboard_state=SimpleNamespace(_slots=_open_bot()))
    subs = {"gh": [{"name": "github.changed", "arguments": {}}]}
    return auto_boot.AutoEvents(orch, subs, ["dashboard:bot"], tmp_path)


async def _drop(sup: Any) -> None:
    for task in sup.tasks.values():
        task.cancel()
    await asyncio.gather(*sup.tasks.values(), return_exceptions=True)


@pytest.mark.asyncio
async def test_a_failed_pass_is_logged_and_the_loop_runs_on(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """ME-04: a reconcile pass that raises does not stop the loop; the cadence is 30 s."""
    assert auto_boot.RECONCILE_SECS == 30.0
    monkeypatch.setattr(auto_boot, "RECONCILE_SECS", 0.0)
    passes: list[int] = []

    async def reconcile() -> None:
        passes.append(len(passes))
        if len(passes) == 1:
            raise RuntimeError("one bad pass")

    sup = auto_boot.AutoEvents(SimpleNamespace(dashboard_state=None), {}, [], tmp_path)
    monkeypatch.setattr(sup, "reconcile", reconcile)
    task = asyncio.create_task(sup.run())
    try:
        await async_wait_until(lambda: len(passes) >= 2, describe=lambda: f"passes={passes}")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()


class _Conn:
    """One server connection: serves its pages, then parks until cancelled."""

    def __init__(self, pages: list[dict[str, Any]], asked: list[Any]) -> None:
        self.pages, self.asked = pages, asked

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        self.asked.append(params)
        if self.pages:
            return self.pages.pop(0)
        await await_until(asyncio.Event(), what="a poll that never answers")
        raise AssertionError("unreachable")


@pytest.mark.asyncio
async def test_a_held_page_survives_a_dropped_connection(monkeypatch: Any, tmp_path: Path) -> None:
    """ME-23: a connection that fails while a page is held reconnects with back-off,
    and the new connection resumes the held page from memory without polling it again."""
    monkeypatch.setattr(shim, "RETRY_FIRST_SECS", 0.0)
    monkeypatch.setattr(shim, "SPEC_POLL_MIN_SECS", 0.0)
    store = shim.CursorStore(tmp_path / "c.json", pattern=shim.SPEC_CURSOR, default="")
    asked: list[Any] = []
    connects: list[int] = []
    pages = [{"events": [_event(1), _event(2)], "cursor": "c-2"}]

    @asynccontextmanager
    async def connect() -> Any:
        connects.append(len(connects))
        yield _Conn(pages, asked)

    took: list[str] = []
    tries = {"e2": 0}

    async def take(event: dict[str, Any]) -> bool:
        if event["eventId"] == "e2":
            tries["e2"] += 1
            if tries["e2"] == 1:
                return False  # held
            if tries["e2"] == 2:
                raise ChannelServerError("server exited")
        took.append(event["eventId"])
        return True

    s = shim.SpecEventsShim("gh", "sub", connect, "github.changed", {}, store, take)
    task = asyncio.create_task(s.run())
    try:
        await async_wait_until(
            lambda: took == ["e1", "e2"] and s.cursor == "c-2",
            describe=lambda: f"took={took} cursor={s.cursor!r} connects={connects}",
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert len(connects) >= 2
    # One poll for the page; the held rest was never asked for again.
    assert asked[0]["cursor"] is None and asked.count(asked[0]) == 1
    assert store.load("sub") == "c-2"


@pytest.mark.asyncio
async def test_a_restart_mid_page_delivers_the_taken_events_again(tmp_path: Path) -> None:
    """ME-24: after a restart the held page comes again from the saved cursor and an
    event already taken from it is delivered once more.

    Finding: plan section 3.4 says "event delivered once after restart"; the auto
    shim keeps ``SpecPage`` (the held rest and the taken ``eventId``s) in memory only
    and saves the cursor per page, so a restart replays the taken event (``shim.py``
    SpecEventsShim docstring says so).
    """
    store = shim.CursorStore(tmp_path / "c.json", pattern=shim.SPEC_CURSOR, default="")
    took: list[str] = []
    hold = {"e2"}

    async def take(event: dict[str, Any]) -> bool:
        if event["eventId"] in hold:
            return False
        took.append(event["eventId"])
        return True

    page = {"events": [_event(1), _event(2)], "cursor": "c-2"}
    before = shim.SpecEventsShim(
        "gh", "sub", lambda: None, "github.changed", {}, store, take, shim.SpecPage()
    )
    assert await before._take(dict(page)) is False
    assert store.load("sub") == ""
    hold.clear()
    # The restarted process: same checkpoint file, a fresh page memory.
    after = shim.SpecEventsShim(
        "gh", "sub", lambda: None, "github.changed", {}, store, take, shim.SpecPage()
    )
    assert after._held is None
    assert await after._take(dict(page)) is True
    assert took == ["e1", "e1", "e2"]
    assert store.load("sub") == "c-2"


@pytest.mark.asyncio
async def test_a_closed_bot_thread_loses_its_shim_on_the_next_pass(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """ME-39: once the Bot's chat is closed, the next pass stops and cancels its shim."""
    sup = _supervisor(monkeypatch, tmp_path)
    await sup.reconcile()
    assert len(sup.tasks) == 1
    running = next(iter(sup.tasks.values()))
    sup.orch.dashboard_state._slots = {}
    await sup.reconcile()
    try:
        assert sup.tasks == {}
        assert running.cancelled()
    finally:
        await _drop(sup)


@pytest.mark.asyncio
async def test_a_subscription_removed_from_config_keeps_its_shim(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """ME-43: subscriptions are read once, when the supervisor starts.

    Finding: the ``auto_boot`` module docstring says a shim whose subscription was
    removed "is stopped on the next pass"; the supervisor parses
    ``auto_event_subscriptions`` in ``AutoEvents.__init__`` only, so a config edit
    reaches it after a gateway restart, not on the next pass.
    """
    sup = _supervisor(monkeypatch, tmp_path)
    await sup.reconcile()
    assert len(sup.tasks) == 1
    sup.orch._cfg = SimpleNamespace(
        channel_servers=SimpleNamespace(auto_event_subscriptions={}, auto_event_sessions=[])
    )
    await sup.reconcile()
    try:
        assert len(sup.tasks) == 1
        assert set(sup.subscriptions) == {"gh"}
    finally:
        await _drop(sup)
