"""The idle stop of the agent's browser (``dashboard/handlers/browser_idle_fabric.py``).

The supervisor, the relay, the window registry and the live hub are the real ones; the
browser's processes are stand-ins. Every use is timed by the test's one clock, and a test
looks at the browser itself, except the ones about the watch.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from aiohttp import web
from local_asyncio_helpers import asyncio_with_sleep
from test_browser_harness_relay import FakeBrowser, browser, relay  # noqa: F401
from test_browser_harness_supervisor_cov import _handle, _Proc, stopped  # noqa: F401

from kiro_crew.browser_harness import chromium, live_hub, supervisor, windows
from kiro_crew.browser_harness.relay import CdpRelay
from kiro_crew.browser_harness.retiring_lock import lock_for
from kiro_crew.browser_harness.supervisor import HarnessHandle, HarnessSupervisor
from kiro_crew.config.paths import data_home
from kiro_crew.dashboard import server
from kiro_crew.dashboard.handlers import (
    browser_harness_status,
    browser_idle_fabric,
    browser_windows,
)
from kiro_crew.dashboard.handlers.browser_ops import live_session_key
from kiro_crew.testing.wait import async_wait_until, await_until, finished, until_parked

CHAT = "dashboard_chat-1"


class _Clock:
    """The one clock of the idle stop and the live hub; only a test moves it."""

    def __init__(self) -> None:
        self.now = 50_000.0

    def monotonic(self) -> float:
        return self.now


class _Gateway:
    """A supervisor whose browser the test starts, and the looks of its watch."""

    def __init__(self, home: Path, clock: _Clock) -> None:
        self.clock = clock
        self.sup = HarnessSupervisor(home, config_reader=lambda: {})
        self.runs: list[Any] = []
        self.state = SimpleNamespace(subagents=SimpleNamespace(running=self.runs))
        self.in_use_at = 0.0
        self.sup._ipc_shutdown = AsyncMock()  # type: ignore[method-assign]

    def start_browser(
        self, own: CdpRelay | None = None, *, headless: bool = True, kind: str = "kiro_chromium"
    ) -> HarnessHandle:
        """A browser with no page in it, as the start of the gateway leaves it."""
        own = own if own is not None else CdpRelay()
        own.headless = headless
        procs = {"worker": _Proc(), "daemon": _Proc(), "browser": _Proc()}
        handle = _handle(relay=own, kind=kind, **procs)
        handle.started_at = self.clock.now
        self.sup._handle = handle
        self.sup._set(supervisor.CONNECTED, "")
        return handle

    async def open_window(self, key: str, tab: str) -> None:
        """*key*'s window with *tab* in it, as an op that ended leaves it."""
        own = self.sup.relay
        assert own is not None
        assert await windows.admit(key, own, asyncio.get_running_loop().time(), 12) is None
        live_hub.get_live_hub().bind_target(key, tab)
        own._agent_targets.append(tab)

    async def look(self) -> None:
        self.in_use_at = await browser_idle_fabric.look(self.state, self.sup, self.in_use_at)

    async def up_after(self, minutes: float) -> bool:
        """Whether the browser is still there after a look *minutes* later."""
        self.clock.now += minutes * 60
        await finished(self.look(), "a look at the browser")
        return self.sup._handle is not None


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(browser_idle_fabric, "time", clock)
    monkeypatch.setattr(live_hub, "_HUB", live_hub.LiveHub(clock=clock.monotonic))
    monkeypatch.setattr(browser_windows, "_running_cron_keys", frozenset)
    return clock


@pytest.fixture
def gateway(tmp_path: Path, clock: _Clock, stopped: list[Any]) -> _Gateway:  # noqa: F811
    return _Gateway(tmp_path, clock)


def _children(handle: HarnessHandle) -> list[Any]:
    return [handle.worker, handle.daemon, handle.browser]


# ── the thirty minutes ──


@pytest.mark.asyncio
async def test_a_browser_nobody_uses_is_stopped_after_thirty_minutes(
    gateway: _Gateway, stopped: list[Any]  # noqa: F811
) -> None:
    handle = gateway.start_browser()
    assert await gateway.up_after(29)
    assert stopped == []
    assert not await gateway.up_after(1)
    assert stopped == _children(handle) and handle.relay.closed
    assert (gateway.sup._connection, gateway.sup._detail) == (supervisor.DISCONNECTED, "")


@pytest.mark.asyncio
async def test_a_helper_call_starts_the_thirty_minutes_again(gateway: _Gateway) -> None:
    handle = gateway.start_browser()
    gateway.clock.now += 20 * 60
    handle.last_ok_at = gateway.clock.now
    assert await gateway.up_after(29)
    assert not await gateway.up_after(1)


_End = Callable[[], None]


async def _a_call_on_the_gateways_worker(gateway: _Gateway, own: CdpRelay) -> _End:
    await gateway.sup._call_lock.acquire()
    return gateway.sup._call_lock.release


async def _a_call_on_a_chats_worker(gateway: _Gateway, own: CdpRelay) -> _End:
    lock = lock_for(gateway.sup._owner_locks, windows.owner_for(CHAT))
    await lock.acquire()
    return lock.release


async def _an_op_in_its_window(gateway: _Gateway, own: CdpRelay) -> _End:
    lock = windows.window_lock(CHAT)
    await lock.acquire()
    return lock.release


async def _a_tab_on_its_way(gateway: _Gateway, own: CdpRelay) -> _End:
    own._contexts_opening = 1
    return lambda: setattr(own, "_contexts_opening", 0)


async def _a_page_of_a_chat(gateway: _Gateway, own: CdpRelay) -> _End:
    await gateway.open_window(CHAT, "T1")
    return lambda: own.forget_target("T1")


async def _the_own_context_of_a_chat(gateway: _Gateway, own: CdpRelay) -> _End:
    own._session_contexts[CHAT] = "C1"
    return own._session_contexts.clear


@pytest.mark.parametrize(
    "use",
    [
        _a_call_on_the_gateways_worker,
        _a_call_on_a_chats_worker,
        _an_op_in_its_window,
        _a_tab_on_its_way,
        _a_page_of_a_chat,
        _the_own_context_of_a_chat,
    ],
)
@pytest.mark.asyncio
async def test_a_use_holds_it_and_its_end_starts_the_thirty_minutes(
    gateway: _Gateway, use: Callable[[_Gateway, CdpRelay], Any]
) -> None:
    """The clock starts at the use's end, not at the last call: a person can sign in on a page
    long after the agent's last call, and Chromium writes it to disk up to 30 seconds later."""
    handle = gateway.start_browser()
    end = await use(gateway, handle.relay)
    assert await gateway.up_after(31)
    assert await gateway.up_after(600)
    end()
    assert await gateway.up_after(29)
    assert not await gateway.up_after(1)


@pytest.mark.asyncio
async def test_a_page_that_opens_while_a_look_reads_the_runs_holds_it(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    handle = gateway.start_browser()

    def _read() -> frozenset[str]:
        handle.relay._agent_targets.append("T1")
        return frozenset()

    monkeypatch.setattr(browser_windows, "_running_cron_keys", _read)
    assert await gateway.up_after(31)


@pytest.mark.asyncio
async def test_a_browser_that_went_away_leaves_no_page_to_hold_what_is_left_of_it(
    gateway: _Gateway, stopped: list[Any]  # noqa: F811
) -> None:
    handle = gateway.start_browser()
    await gateway.open_window(CHAT, "T1")
    handle.relay._closed = True
    assert not await gateway.up_after(31)
    assert stopped == _children(handle)


# ── runs, and a person at one's page ──


@pytest.mark.parametrize("window", ["a_page", "a_page_and_its_popup", "a_page_in_its_own_context"])
@pytest.mark.parametrize("session", ["subagent:run-1", "cron:job-1"])
@pytest.mark.asyncio
async def test_the_window_of_a_run_holds_it_only_while_the_run_goes_on(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch, session: str, window: str
) -> None:
    key = live_session_key(session)
    own = gateway.start_browser().relay
    await gateway.open_window(key, "T1")
    if window == "a_page_and_its_popup":
        own._agent_targets.append("T2")
        own._openers["T2"] = "T1"
    elif window == "a_page_in_its_own_context":
        own._session_contexts[key] = "C1"
    gateway.runs.append(SimpleNamespace(id="run-1", conversation_key=""))
    monkeypatch.setattr(browser_windows, "_running_cron_keys", lambda: frozenset({key}))
    assert await gateway.up_after(31)
    assert await gateway.up_after(600)

    gateway.runs.clear()
    monkeypatch.setattr(browser_windows, "_running_cron_keys", frozenset)
    assert await gateway.up_after(29)
    assert not await gateway.up_after(1)


@pytest.mark.asyncio
async def test_the_page_of_an_ended_run_is_closed_two_minutes_before_the_stop(
    gateway: _Gateway, relay: CdpRelay  # noqa: F811
) -> None:
    """A page can renew a sign-in until it closes, and a stop keeps only what is on disk, where
    Chromium writes it up to 30 seconds later."""
    gateway.start_browser(relay)
    await gateway.open_window(live_session_key("subagent:run-1"), "T1")
    assert await gateway.up_after(27) and relay.agent_targets() == ["T1"]
    assert await gateway.up_after(1) and relay.agent_targets() == []
    assert await gateway.up_after(1)
    assert not await gateway.up_after(1)


@pytest.mark.asyncio
async def test_a_page_that_does_not_close_does_not_keep_the_browser(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = gateway.start_browser().relay
    await gateway.open_window(live_session_key("subagent:run-1"), "T1")
    monkeypatch.setattr(own, "close_agent_targets", AsyncMock(side_effect=asyncio.TimeoutError))
    with pytest.raises(asyncio.TimeoutError):
        await gateway.up_after(29)
    assert not await gateway.up_after(1)


@pytest.mark.parametrize("how", ["watches", "took_over"])
@pytest.mark.asyncio
async def test_a_person_at_the_page_of_an_ended_run_holds_it(gateway: _Gateway, how: str) -> None:
    key = live_session_key("subagent:run-1")
    gateway.start_browser()
    await gateway.open_window(key, "T1")
    hub = live_hub.get_live_hub()
    if how == "watches":
        await hub.set_visible(key, True, "browser-tab")
    else:
        assert await hub.claim(key)
    assert await gateway.up_after(31)
    assert await gateway.up_after(60)

    if how == "watches":
        await hub.set_visible(key, False, "browser-tab")
    else:
        await hub.release(key)
    assert await gateway.up_after(29)
    assert not await gateway.up_after(1)


@pytest.mark.asyncio
async def test_a_view_with_no_sign_of_a_person_for_two_hours_holds_it_no_longer(
    gateway: _Gateway,
) -> None:
    key = live_session_key("subagent:run-1")
    gateway.start_browser()
    await gateway.open_window(key, "T1")
    await live_hub.get_live_hub().set_visible(key, True, "a-tab-that-went-to-sleep")
    assert await gateway.up_after(119)
    assert await gateway.up_after(29)
    assert not await gateway.up_after(1)


# ── browsers that are not ours to stop ──


@pytest.mark.parametrize("kind", ["user_chrome", "kiro_chromium"])
@pytest.mark.asyncio
async def test_a_browser_with_a_window_on_a_screen_is_left_alone(
    gateway: _Gateway, stopped: list[Any], kind: str  # noqa: F811
) -> None:
    gateway.start_browser(headless=False, kind=kind)
    assert await gateway.up_after(31)
    assert await gateway.up_after(24 * 60)
    assert stopped == []


@pytest.mark.parametrize("gone", ["before_the_look", "while_it_reads_the_runs"])
@pytest.mark.asyncio
async def test_with_no_browser_of_its_own_a_look_ends_no_daemon_that_answers(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    """A teardown with no browser to stop ends whichever daemon answers on the socket."""
    stray = AsyncMock()
    gateway.sup._shutdown_stray_daemon = stray  # type: ignore[method-assign]
    if gone == "while_it_reads_the_runs":
        gateway.start_browser()

    def _read() -> frozenset[str]:
        assert gateway.sup._handle is not None, "a look with no browser read the disk"
        gateway.sup._handle = None
        return frozenset()

    monkeypatch.setattr(browser_windows, "_running_cron_keys", _read)
    assert not await gateway.up_after(600)
    stray.assert_not_called()


# ── downloads ──


def _names_itself(fake: FakeBrowser) -> None:
    """Have the fake browser name its own target, as Chromium does."""
    answer = fake._reply

    def _reply(msg: dict[str, Any]) -> dict[str, Any]:
        reply = answer(msg)
        if msg["method"] == "Target.getTargetInfo":
            reply["result"] = {"targetInfo": {"targetId": "the-browser"}}
        return reply

    fake._reply = _reply  # type: ignore[method-assign]


async def _open_tab(own: CdpRelay) -> str:
    """Open a tab the way the ``browser`` tool does."""
    sup = SimpleNamespace(relay=own, call=AsyncMock())
    return await browser_windows.window_call(sup, CHAT)("new_tab")


@pytest.mark.asyncio
async def test_a_download_holds_it_for_thirty_minutes_after_its_last_word(
    gateway: _Gateway, browser: FakeBrowser, relay: CdpRelay, runtime_fabric_on  # noqa: F811
) -> None:
    _names_itself(browser)
    gateway.start_browser(relay)
    relay.forget_target(await _open_tab(relay))  # its tab closed, the download goes on
    (asked,) = [m for m in browser.seen if m["method"] == "Browser.setDownloadBehavior"]
    for word in ("Browser.downloadWillBegin", "Browser.downloadProgress"):
        gateway.clock.now += 20 * 60
        await browser.emit({"method": word, "params": {}, "sessionId": asked["sessionId"]})
        heard = browser_idle_fabric._DOWNLOADS
        await async_wait_until(lambda: heard[relay] == gateway.clock.now)
    assert await gateway.up_after(29)
    assert not await gateway.up_after(1)


@pytest.mark.asyncio
async def test_the_browser_is_asked_for_its_downloads_once_and_before_its_first_tab(
    browser: FakeBrowser, relay: CdpRelay, runtime_fabric_on  # noqa: F811
) -> None:
    _names_itself(browser)
    relay.headless = True
    await _open_tab(relay)
    await _open_tab(relay)
    asked = [m for m in browser.seen if m["method"] == "Browser.setDownloadBehavior"]
    assert [m["params"] for m in asked] == [{"behavior": "default", "eventsEnabled": True}]
    assert browser.target_of[asked[0]["sessionId"]] == "the-browser"
    methods = [m["method"] for m in browser.seen]
    assert methods.index("Browser.setDownloadBehavior") < methods.index("Target.createTarget")


@pytest.mark.asyncio
async def test_a_browser_that_cannot_tell_of_downloads_stays_and_is_asked_at_its_next_tab(
    gateway: _Gateway, browser: FakeBrowser, relay: CdpRelay, runtime_fabric_on  # noqa: F811
) -> None:
    gateway.start_browser(relay)
    relay.forget_target(await _open_tab(relay))
    assert await gateway.up_after(600)

    _names_itself(browser)
    relay.forget_target(await _open_tab(relay))
    assert await gateway.up_after(29)
    assert not await gateway.up_after(1)


@pytest.mark.parametrize(
    "step", ["Target.getTargetInfo", "Target.attachToTarget", "Browser.setDownloadBehavior"]
)
@pytest.mark.asyncio
async def test_a_tab_cancelled_while_the_browser_is_asked_does_not_hold_it(
    gateway: _Gateway,
    browser: FakeBrowser,  # noqa: F811
    relay: CdpRelay,  # noqa: F811
    runtime_fabric_on,
    step: str,
) -> None:
    _names_itself(browser)
    gateway.start_browser(relay)
    answer = browser._reply

    def _reply(msg: dict[str, Any]) -> dict[str, Any]:
        if msg["method"] == step:
            opening.cancel()
        return answer(msg)

    browser._reply = _reply  # type: ignore[method-assign]
    opening = asyncio.ensure_future(_open_tab(relay))
    with pytest.raises(asyncio.CancelledError):
        await await_until(opening, what="the tab")
    assert await gateway.up_after(29)
    assert not await gateway.up_after(1)


@pytest.mark.asyncio
async def test_the_persons_own_browser_is_not_asked_for_its_downloads(
    browser: FakeBrowser, relay: CdpRelay, runtime_fabric_on  # noqa: F811
) -> None:
    _names_itself(browser)
    assert await _open_tab(relay)
    assert not [m for m in browser.seen if m["method"].startswith("Browser.")]


@pytest.mark.asyncio
async def test_with_the_switch_off_a_tab_opens_as_main_opens_it(
    browser: FakeBrowser, relay: CdpRelay, runtime_fabric_off  # noqa: F811
) -> None:
    relay.headless = True
    before = len(browser.seen)
    assert await _open_tab(relay)
    assert browser.seen[before]["method"] == "Target.createTarget"


# ── the headless shell ──


@pytest.mark.parametrize("a_page_was_opened", [False, True])
@pytest.mark.parametrize("build", [chromium.BUILD_FULL, chromium.BUILD_HEADLESS_SHELL])
@pytest.mark.asyncio
async def test_the_headless_shell_stays_once_a_page_was_opened_in_it(
    gateway: _Gateway,
    browser: FakeBrowser,  # noqa: F811
    relay: CdpRelay,  # noqa: F811
    runtime_fabric_on,
    build: str,
    a_page_was_opened: bool,
) -> None:
    """It never writes a session-only cookie to disk, so its stop would sign the person out."""
    _names_itself(browser)
    handle = gateway.start_browser(relay)
    program = chromium.executable_path(gateway.sup.home, "linux64", build=build)
    handle.choice = dataclasses.replace(handle.choice, executable=program)
    if a_page_was_opened:
        relay.forget_target(await _open_tab(relay))
    stays = a_page_was_opened and build == chromium.BUILD_HEADLESS_SHELL
    assert await gateway.up_after(600) == stays
    relay._closed = True  # it died, and a sign-in only it held with it
    assert not await gateway.up_after(31)


# ── a stop that hangs, a use during the stop ──


class _Daemon:
    """The daemon's shutdown request, which does not end before the test says so."""

    def __init__(self, sup: HarnessSupervisor) -> None:
        self.asked = asyncio.Event()
        self.answers = asyncio.Event()
        self.times = 0
        sup._ipc_shutdown = self.shut_down  # type: ignore[method-assign]

    async def shut_down(self) -> None:
        self.times += 1
        self.asked.set()
        await self.answers.wait()


def _loop_clock_ahead(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The seconds the running loop's clock, which times its limits, is ahead of real time."""
    loop, ahead = asyncio.get_running_loop(), [0.0]
    real_time = loop.time
    monkeypatch.setattr(loop, "time", lambda: real_time() + ahead[0])
    return ahead


@pytest.mark.asyncio
async def test_a_stop_that_hangs_is_cut_and_the_next_look_finishes_it(
    gateway: _Gateway, stopped: list[Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    handle = gateway.start_browser()
    daemon, ahead = _Daemon(gateway.sup), _loop_clock_ahead(monkeypatch)
    gateway.clock.now += 30 * 60
    looking = asyncio.ensure_future(gateway.look())
    await await_until(daemon.asked, what="the stop")
    ahead[0] += browser_idle_fabric.PRE_EXEC_STOP_TIMEOUT_SECS
    with pytest.raises(asyncio.TimeoutError):
        await await_until(looking, what="the cut")
    assert not gateway.sup._ensure_lock.locked(), "a use would wait for the stop that hangs"
    assert gateway.sup._connection == supervisor.DISCONNECTED and stopped == []

    daemon.answers.set()
    assert not await gateway.up_after(1)
    assert stopped == _children(handle) and gateway.sup._cut_handle is None
    await gateway.up_after(1)
    assert daemon.times == 2, "a look sent a shutdown with nothing left to stop"


@pytest.mark.parametrize("hangs", [False, True])
@pytest.mark.asyncio
async def test_a_call_that_comes_during_the_stop_runs_in_a_fresh_browser(
    gateway: _Gateway,
    stopped: list[Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    hangs: bool,
) -> None:
    old = gateway.start_browser()
    daemon, ahead = _Daemon(gateway.sup), _loop_clock_ahead(monkeypatch)
    at_start: list[list[Any]] = []

    async def _start() -> HarnessHandle:
        at_start.append(list(stopped))
        return gateway.start_browser()

    async def _answer(worker: Any, request: dict[str, Any], timeout: float) -> dict[str, Any]:
        return {"ok": True, "result": [worker]}

    monkeypatch.setattr(gateway.sup, "_start", _start)
    monkeypatch.setattr(supervisor, "_worker_request", _answer)
    gateway.clock.now += 30 * 60
    looking = asyncio.ensure_future(gateway.look())
    await await_until(daemon.asked, what="the stop")
    calling = asyncio.ensure_future(gateway.sup.call("list_tabs"))
    await until_parked(gateway.sup._ensure_lock)
    assert at_start == []
    if hangs:
        daemon.asked.clear()
        ahead[0] += browser_idle_fabric.PRE_EXEC_STOP_TIMEOUT_SECS
        await await_until(daemon.asked, what="the call finishing the stop")
    daemon.answers.set()

    answer = await await_until(calling, what="the call")
    (cut,) = await await_until(asyncio.gather(looking, return_exceptions=True), what="the look")
    assert isinstance(cut, asyncio.TimeoutError) == hangs
    fresh = gateway.sup._handle
    assert fresh is not None and fresh is not old and answer == [fresh.worker]
    assert at_start == [_children(old)], "the fresh browser started beside the old one"
    assert gateway.sup._connection == supervisor.CONNECTED
    assert await gateway.up_after(29), "the old browser's thirty minutes ended the fresh one"


# ── the watch ──


class _Running:
    """A started app with the real browser lifecycle, and the supervisor of its home."""

    def __init__(self, runner: web.AppRunner, gateway: _Gateway, waits: set[float]) -> None:
        self.runner = runner
        self.gateway = gateway
        self.waits = waits  # the lengths the watch slept between its looks

    def watches(self) -> list[asyncio.Task[Any]]:
        return [t for t in asyncio.all_tasks() if t.get_name() == "browser-idle-stop"]


@pytest_asyncio.fixture
async def running(
    clock: _Clock, stopped: list[Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> AsyncIterator[Callable[[], Any]]:
    """Start the gateway's browser lifecycle; its startup reclaim is over when this returns.

    The watch sleeps one turn of the loop each time, whatever length it asks for."""
    started: list[_Running] = []
    waits: set[float] = set()

    async def _one_turn(seconds: float) -> None:
        waits.add(seconds)
        await asyncio.sleep(0)

    async def _start() -> _Running:
        gateway = _Gateway(data_home(), clock)
        sups = {gateway.sup.home: gateway.sup}
        monkeypatch.setattr(supervisor, "_SUPERVISORS", sups)
        monkeypatch.setattr(browser_idle_fabric, "asyncio", asyncio_with_sleep(_one_turn))
        monkeypatch.setattr(gateway.sup, "_shutdown_stray_daemon", AsyncMock())
        monkeypatch.setattr(
            browser_harness_status, "auto_setup_browser_harness", AsyncMock(return_value="ready")
        )
        monkeypatch.setattr(server.handlers, "stop_browser_harness_install", AsyncMock())
        state = gateway.state
        state._background_tasks = set()
        app = web.Application()
        app["state"] = state
        server._register_browser_harness_lifecycle(app, state)  # type: ignore[arg-type]
        runner = web.AppRunner(app)
        await runner.setup()
        started.append(_Running(runner, gateway, waits))
        await await_until(asyncio.gather(*state._background_tasks), what="the startup reclaim")
        return started[0]

    yield _start
    for one in started:
        one.gateway.sup._ipc_shutdown = AsyncMock()  # one that hangs belongs to the test alone
        await finished(one.runner.cleanup(), "the end of the gateway")


@pytest.mark.asyncio
async def test_the_watch_stops_its_own_gateways_browser_and_no_other_homes(
    running: Callable[[], Any], clock: _Clock, tmp_path: Path, runtime_fabric_on
) -> None:
    app = await running()
    here = app.gateway
    other = _Gateway(tmp_path / "other-home", clock)
    supervisor._SUPERVISORS[other.sup.home] = other.sup
    here.start_browser()
    theirs = other.start_browser()
    clock.now += 30 * 60
    await async_wait_until(lambda: here.sup._handle is None)
    assert other.sup._handle is theirs and not theirs.relay.closed
    assert app.waits == {60}, "the watch looks once a minute"


@pytest.mark.asyncio
async def test_the_watch_counts_from_the_last_look_that_found_it_in_use(
    running: Callable[[], Any], clock: _Clock, monkeypatch: pytest.MonkeyPatch, runtime_fabric_on
) -> None:
    here = (await running()).gateway
    handle = here.start_browser()
    await here.open_window(CHAT, "T1")
    looks: list[int] = []

    def _read() -> frozenset[str]:
        looks.append(1)
        return frozenset()

    async def _a_whole_look() -> None:
        seen = len(looks)
        await async_wait_until(lambda: len(looks) >= seen + 2 or here.sup._handle is None)

    monkeypatch.setattr(browser_windows, "_running_cron_keys", _read)
    clock.now += 31 * 60
    await _a_whole_look()
    handle.relay.forget_target("T1")
    await _a_whole_look()
    assert here.sup._handle is handle
    clock.now += 30 * 60
    await async_wait_until(lambda: here.sup._handle is None)


@pytest.mark.asyncio
async def test_a_look_that_fails_does_not_end_the_watch(
    running: Callable[[], Any], clock: _Clock, monkeypatch: pytest.MonkeyPatch, runtime_fabric_on
) -> None:
    here = (await running()).gateway
    here.start_browser()
    failures: list[int] = []

    def _fails_once() -> frozenset[str]:
        if not failures:
            failures.append(1)
            raise OSError("the markers cannot be read")
        return frozenset()

    monkeypatch.setattr(browser_windows, "_running_cron_keys", _fails_once)
    clock.now += 30 * 60
    await async_wait_until(lambda: here.sup._handle is None)
    assert failures


@pytest.mark.asyncio
async def test_the_end_of_the_gateway_ends_the_watch_and_finishes_its_stop(
    running: Callable[[], Any],
    clock: _Clock,
    stopped: list[Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    runtime_fabric_on,
) -> None:
    here = await running()
    (watch,) = here.watches()
    over: list[bool] = []
    first_hook = AsyncMock(side_effect=lambda _state: over.append(watch.done()))
    monkeypatch.setattr(server.handlers, "stop_browser_harness_install", first_hook)
    handle = here.gateway.start_browser()
    daemon = _Daemon(here.gateway.sup)
    clock.now += 30 * 60
    await await_until(daemon.asked, what="the watch's stop")
    daemon.asked.clear()
    ending = asyncio.ensure_future(here.runner.cleanup())
    await await_until(daemon.asked, what="the gateway's own stop")
    assert over == [True], "the watch still ran beside the gateway's own stop"
    daemon.answers.set()
    await await_until(ending, what="the end of the gateway")
    assert stopped == _children(handle) and here.gateway.sup._cut_handle is None


@pytest.mark.asyncio
async def test_with_the_switch_off_no_watch_runs(
    running: Callable[[], Any], runtime_fabric_off
) -> None:
    here = await running()
    assert here.watches() == [] and not here.runner.app.cleanup_ctx
