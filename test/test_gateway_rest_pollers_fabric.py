"""The developer-mode watch and the terminal titles run only while there is something to watch.

Each poller runs as its own task with its pause between two looks passed at once, so a look
is counted, never waited for; that it stands still is read off the event it is parked on.
"""

from __future__ import annotations

import asyncio
import os
import sys
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_app_dev_mode as apps
from terminal_handler_helpers import (  # noqa: F401
    _clear_enabled_cache,
    _make_request,
    _make_session,
)

from kiro_crew import gateway_rest_fabric as rest
from kiro_crew import platform_compat
from kiro_crew.apps import dev_mode
from kiro_crew.apps.manager import install_app, uninstall_app
from kiro_crew.dashboard.handlers import terminal
from kiro_crew.testing.wait import async_wait_until, default_timeout, until_parked

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A started gateway's state with no page, no client and no terminal."""
    monkeypatch.setattr(rest, "_gateway", None)
    state = types.SimpleNamespace(_ws_clients=[], _sse_queues=[], _terminal_sessions={})
    rest.watch(state)  # type: ignore[arg-type]
    return state


def _connect_page(state: Any) -> None:
    state._ws_clients.append(object())
    rest.client_arrived()


def _still() -> Any:
    """Return once the one poller of the test is parked."""
    assert rest._gateway is not None
    return until_parked(rest._gateway.arrival)


class _Running:
    """A poller's task for one ``with`` block."""

    def __init__(self, poller: Any) -> None:
        self._poller = poller

    async def __aenter__(self) -> asyncio.Task[None]:
        self._task = asyncio.ensure_future(self._poller)
        return self._task

    async def __aexit__(self, *_exc: object) -> None:
        self._task.cancel()
        await asyncio.wait({self._task}, timeout=default_timeout())
        assert self._task.done()


# ── waiting for what is wanted ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_wait_ends_with_what_it_is_for_and_with_nothing_else(state) -> None:
    async with _Running(rest.until(lambda seen: seen._terminal_sessions)) as waiting:
        await _still()
        _connect_page(state)  # an arrival, and not the one that is waited for
        await _still()
        assert not waiting.done()
        state._terminal_sessions["t1"] = object()
        rest.client_arrived()
        await async_wait_until(waiting.done)


@pytest.mark.asyncio
async def test_one_arrival_ends_every_wait_it_answers(state) -> None:
    page = _Running(rest.until(lambda seen: seen._ws_clients))
    client = _Running(rest.until(lambda seen: seen._ws_clients))
    async with page as first, client as second:
        assert rest._gateway is not None
        await until_parked(rest._gateway.arrival, count=2)
        _connect_page(state)
        await async_wait_until(lambda: first.done() and second.done())


@pytest.mark.asyncio
async def test_what_is_there_already_is_not_waited_for(state) -> None:
    state._terminal_sessions["t1"] = object()
    async with _Running(rest.until(lambda seen: seen._terminal_sessions)) as waiting:
        await async_wait_until(waiting.done)


# ── developer mode ───────────────────────────────────────────────────────────


@pytest.fixture
def watched(tmp_path, monkeypatch: pytest.MonkeyPatch, _cleared_dev_cache) -> Any:
    """One installed app, and the watcher's looks counted with what they read."""
    apps._setup_env(tmp_path, monkeypatch)
    install_app(str(apps._make_app_source(tmp_path)))
    monkeypatch.setattr(dev_mode, "POLL_INTERVAL_SECS", 0.0)
    counted = types.SimpleNamespace(looks=0, asked=0, scans=0, sent=[])

    def count(name: str, field: str) -> None:
        real = getattr(dev_mode, name)

        def counting(*args: Any, **named: Any) -> Any:
            answer = real(*args, **named)
            setattr(counted, field, getattr(counted, field) + 1)
            return answer

        monkeypatch.setattr(dev_mode, name, counting)

    count("_stat_sentinel", "looks")
    count("_scan_ui_mtimes", "scans")
    count("developer_mode_permitted", "asked")
    count("_read_dev_sentinel", "asked")
    counted.watcher = lambda: _Running(
        dev_mode._watch_loop(lambda event, payload: counted.sent.append((event, payload["app"])))
    )
    return counted


@pytest.fixture
def _cleared_dev_cache():
    dev_mode._set_dev_cache(set())
    yield
    dev_mode._set_dev_cache(set())


async def _more(counted: Any, field: str, times: int = 2) -> None:
    """Return after *times* more of *field*: the first may have begun before this call."""
    seen = getattr(counted, field)
    await async_wait_until(lambda: getattr(counted, field) >= seen + times)


async def _each_look_is_one_stat(counted: Any) -> None:
    """Assert it of the looks that follow the first one to see what was done before this call."""
    await _more(counted, "looks", 3)  # the third begins when the second has read what it wants
    asked = counted.asked
    await _more(counted, "looks")
    assert counted.asked == asked


@pytest.mark.asyncio
async def test_no_app_is_watched_while_no_page_is_connected(state, watched) -> None:
    dev_mode.set_dev_mode("dev-mode-app", True)
    async with watched.watcher():
        await _still()
        assert watched.looks == 0
        _connect_page(state)
        await _more(watched, "scans")
        state._ws_clients.clear()
        await _still()
        seen = watched.looks
        rest.client_arrived()  # a terminal, say: still no page
        await _still()
        assert watched.looks == seen


@pytest.mark.asyncio
async def test_an_edit_made_while_nobody_looked_reloads_the_first_page(state, watched) -> None:
    dev_mode.set_dev_mode("dev-mode-app", True)
    _connect_page(state)
    async with watched.watcher():
        await _more(watched, "scans")
        state._ws_clients.clear()
        await _still()
        page = dev_mode.app_dir("dev-mode-app") / "ui" / "index.mjs"
        later = page.stat().st_mtime + 5
        page.write_text("export default () => 'edited'\n", encoding="utf-8")
        os.utime(page, (later, later))
        assert watched.sent == []
        _connect_page(state)
        await async_wait_until(lambda: bool(watched.sent))
        await _more(watched, "scans")
    assert watched.sent == [("app_reload", "dev-mode-app")]


LEAVING = {
    "switched off": lambda: dev_mode.set_dev_mode("dev-mode-app", False),
    "uninstalled": lambda: uninstall_app("dev-mode-app"),
    "the list deleted": lambda: dev_mode._sentinel_path().unlink(),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("leave", LEAVING.values(), ids=LEAVING)
async def test_with_no_app_in_developer_mode_a_look_is_one_stat(state, watched, leave) -> None:
    """Who permits developer mode is asked only while an app is in it, or has just left it."""
    _connect_page(state)
    async with watched.watcher():
        await _more(watched, "looks")
        assert watched.asked == 0
        dev_mode.set_dev_mode("dev-mode-app", True)
        await _more(watched, "scans")
        assert watched.asked > 0 and dev_mode.is_dev_mode_cached("dev-mode-app")
        leave()
        await _each_look_is_one_stat(watched)
        assert not dev_mode.is_dev_mode_cached("dev-mode-app")
    async with watched.watcher():  # the next gateway finds the list as the last app left it
        await _each_look_is_one_stat(watched)


@pytest.mark.asyncio
async def test_an_app_that_policy_holds_back_is_watched_from_the_permit_on(
    state, watched, monkeypatch: pytest.MonkeyPatch
) -> None:
    dev_mode.set_dev_mode("dev-mode-app", True)
    policy = types.SimpleNamespace(permits=False)
    monkeypatch.setattr(dev_mode, "developer_mode_permitted", lambda: policy.permits)
    _connect_page(state)
    async with watched.watcher():
        await _more(watched, "looks", 3)
        assert watched.scans == 0
        policy.permits = True
        await _more(watched, "scans")
        assert dev_mode.is_dev_mode_cached("dev-mode-app")


# ── terminal titles ──────────────────────────────────────────────────────────


@pytest.fixture
def titles(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The title poll with its one-second pause passed at once and counted."""
    counted = types.SimpleNamespace(pauses=0)
    yield_once = asyncio.sleep

    async def pause(_secs: float) -> None:
        counted.pauses += 1
        await yield_once(0)

    quick = types.SimpleNamespace(**{**vars(asyncio), "sleep": pause})
    monkeypatch.setattr(terminal, "asyncio", quick)
    monkeypatch.setattr(terminal, "_session_title", lambda _sess: "vim")
    monkeypatch.setattr(terminal, "_session_cwd", lambda _sess: None)
    return counted


@pytest.mark.asyncio
async def test_the_title_poll_stands_still_until_a_terminal_opens(state, titles) -> None:
    socket = MagicMock(closed=False)
    socket.send_str = AsyncMock()
    async with _Running(terminal.poll_terminal_titles({"state": state})):  # type: ignore[arg-type]
        await _still()
        _connect_page(state)
        await _still()
        assert titles.pauses == 1  # the one before it stood still
        state._terminal_sessions["s1"] = _make_session(ws=socket)
        rest.client_arrived()
        await async_wait_until(lambda: socket.send_str.await_count == 1)
        state._terminal_sessions.clear()
        await _still()
        assert titles.pauses > 1


@pytest.mark.asyncio
async def test_opening_a_terminal_is_an_arrival(state, monkeypatch, tmp_path) -> None:
    """From the moment its place is taken, before its shell starts, on either platform."""
    socket = MagicMock(closed=False)
    socket.prepare, socket.send_str, socket.close = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(
        terminal.ws_heartbeat, "LagTolerantWebSocketResponse", MagicMock(return_value=socket)
    )
    monkeypatch.setattr(terminal, "_get_config", lambda _request: {"cwd": str(tmp_path)})
    shell = ("/bin/sh", None, {})
    monkeypatch.setattr(terminal, "_resolve_shell_with_fence_shells", lambda _cfg: shell)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    seen: list[tuple[list[str], bool]] = []

    def no_terminal_here() -> None:
        assert rest._gateway is not None
        seen.append((list(state._terminal_sessions), rest._gateway.arrival.is_set()))
        raise OSError("no terminal on this host")

    monkeypatch.setattr(terminal, "_pty", types.SimpleNamespace(openpty=no_terminal_here))
    request = _make_request(registry=state._terminal_sessions)
    with pytest.raises(OSError, match="no terminal"):
        await terminal.api_terminal_ws(request)
    assert seen == [(["abc123"], True)]
    assert state._terminal_sessions == {}


# ── off, as main ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_off_both_pollers_run_with_nobody_there_and_load_none_of_this(
    state, watched, titles, runtime_fabric_off, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    monkeypatch.setitem(sys.modules, rest.__name__, None)  # an import of it would raise
    poll = terminal.poll_terminal_titles({"state": state})  # type: ignore[arg-type]
    async with watched.watcher(), _Running(poll) as polling:
        await _more(watched, "looks")
        await _more(watched, "asked")
        await async_wait_until(lambda: titles.pauses > 3)
        assert not polling.done()
    assert "watcher error" not in caplog.text
