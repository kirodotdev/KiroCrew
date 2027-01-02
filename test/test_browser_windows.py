"""Chat windows: each chat browses in a window of its own, many chats at once.

Pinned here, without a browser: every chat window has its own daemon owner and
helper worker (``HarnessSupervisor.call(owner=)``), and calls of two windows run at
the same time while one window's calls stay one at a time; a new tab is opened by
the relay in the window's context, never by the daemon; the window cap waits and
then answers ``browser_busy`` with what frees a slot; a closed or idle window frees
everything it held; a parent chat lists its sub-agents' tabs but cannot drive them.
"""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness import supervisor, windows
from kiro_crew.browser_harness.supervisor import BrowserRestarted, HarnessSupervisor
from kiro_crew.dashboard.handlers import browser_live, browser_ops, browser_windows
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _fresh() -> Any:
    hub_mod.reset_live_hub()
    windows._reset_for_tests()
    yield
    hub_mod.reset_live_hub()
    windows._reset_for_tests()


# ── owners ──


async def test_each_chat_window_has_its_own_owner_that_names_no_chat() -> None:
    a, b = windows.owner_for("dashboard_chat-a"), windows.owner_for("cron_job-1")
    assert a != b and a.startswith(windows.OWNER_PREFIX) and b.startswith(windows.OWNER_PREFIX)
    assert "chat" not in a and "cron" not in b
    assert windows.owner_for("dashboard_chat-a") == a
    assert windows.owner_for("") == ""


async def test_the_window_settings_are_held_to_their_range() -> None:
    from kiro_crew.config.sections_browser import BrowserWindowsConfig

    assert BrowserWindowsConfig.from_raw(None) == BrowserWindowsConfig(12, None)
    assert BrowserWindowsConfig.from_raw({"max_open": 0, "idle_minutes": 99999}) == (
        BrowserWindowsConfig(1, 24 * 60)
    )
    assert BrowserWindowsConfig.from_raw({"max_open": "x", "idle_minutes": True}) == (
        BrowserWindowsConfig(12, None)
    )
    # An owner's own time counts as it did; 0 is no time.
    assert BrowserWindowsConfig.from_raw({"idle_minutes": 15}).idle_minutes == 15
    assert BrowserWindowsConfig.from_raw({"idle_minutes": 0}).idle_minutes is None


# ── per-owner workers in the supervisor ──


class _Proc:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.stdin: Any = None


def _supervisor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Any, dict[str, Any]]:
    sup = HarnessSupervisor(tmp_path)
    relay = SimpleNamespace(url="http://127.0.0.1:1/s", closed=False)
    handle = supervisor.HarnessHandle(
        choice=SimpleNamespace(kind="kiro_chromium"),  # type: ignore[arg-type]
        relay=relay,  # type: ignore[arg-type]
        daemon=None,
        worker=None,
        browser=None,
    )
    sup._handle = handle
    seen: dict[str, Any] = {"started": [], "stopped": [], "parked": {}, "gate": asyncio.Event()}

    async def _ensure() -> Any:
        return handle

    async def _start_worker(_handle: Any, owner: str = "") -> Any:
        proc = _Proc()
        proc.owner = owner  # type: ignore[attr-defined]
        seen["started"].append(owner)
        return proc

    async def _request(proc: Any, body: dict[str, Any], _timeout: float) -> dict[str, Any]:
        owner = proc.owner
        if owner in seen["parked"]:
            seen["parked"][owner].set()
            await await_until(seen["gate"], what="release the parked worker")
        return {"id": body["id"], "ok": True, "result": owner}

    async def _stop(proc: Any) -> None:
        if proc is not None:
            seen["stopped"].append(proc.owner)
            proc.returncode = 0

    async def _allowed(*_a: Any, **_k: Any) -> bool:
        return False

    sup.ensure = _ensure  # type: ignore[method-assign]
    sup._start_worker = _start_worker  # type: ignore[method-assign]
    monkeypatch.setattr(supervisor, "_worker_request", _request)
    monkeypatch.setattr(supervisor, "_stop_process", _stop)
    monkeypatch.setattr(supervisor.browse_governance, "browse_denied_async", _allowed)
    return sup, seen


async def test_two_windows_run_their_helpers_at_once_on_their_own_workers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sup, seen = _supervisor(monkeypatch, tmp_path)
    seen["parked"]["kc-a"] = asyncio.Event()
    first = asyncio.ensure_future(sup.call("page_info", owner="kc-a"))
    await await_until(seen["parked"]["kc-a"], what="window A's helper parks")
    # Window B's helper runs to the end while A's is still in its worker.
    assert await sup.owner_call("kc-b")("page_info") == "kc-b"
    assert not first.done()
    seen["gate"].set()
    assert await first == "kc-a"
    assert seen["started"] == ["kc-a", "kc-b"]
    assert set(sup._handle.workers) == {"kc-a", "kc-b"} and sup._handle.worker is None


async def test_one_window_runs_its_helpers_one_at_a_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sup, seen = _supervisor(monkeypatch, tmp_path)
    seen["parked"]["kc-a"] = asyncio.Event()
    first = asyncio.ensure_future(sup.call("page_info", owner="kc-a"))
    await await_until(seen["parked"]["kc-a"], what="the first helper parks")
    del seen["parked"]["kc-a"]
    second = asyncio.ensure_future(sup.call("page_info", owner="kc-a"))
    await until_parked(sup._owner_locks["kc-a"], describe=lambda: "the second waits its turn")
    seen["gate"].set()
    assert await asyncio.gather(first, second) == ["kc-a", "kc-a"]
    assert seen["started"] == ["kc-a"], "one worker per window"
    # Its calls done, the window's lock is gone, closed or not (a window dropped after
    # a browser restart is never released, and keeps no lock either).
    assert sup._owner_locks == {}


async def test_a_closed_window_s_worker_is_stopped_and_a_restart_stops_them_all(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sup, seen = _supervisor(monkeypatch, tmp_path)
    await sup.call("page_info", owner="kc-a")
    await sup.call("page_info", owner="kc-b")
    await sup.release_owner("kc-a")
    assert seen["stopped"] == ["kc-a"] and set(sup._handle.workers) == {"kc-b"}
    assert "kc-a" not in sup._owner_locks
    await sup.release_owner("kc-never")  # nothing to stop
    assert seen["stopped"] == ["kc-a"]


async def test_a_window_s_worker_is_started_as_that_window_s_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sup = HarnessSupervisor(tmp_path)
    spawned: list[dict[str, str]] = []

    async def _spawn(_argv: Any, *, env: dict[str, str], pipes: bool) -> Any:
        spawned.append(env)
        raise RuntimeError("stop here")

    monkeypatch.setattr(
        supervisor.install,
        "install_state",
        lambda _home: SimpleNamespace(python=Path("/venv/bin/python")),
    )
    monkeypatch.setattr(sup, "_daemon_env", lambda: {"BH_OWNER": "kirocrew"})
    monkeypatch.setattr(sup, "_spawn_venv_python", _spawn)
    handle = SimpleNamespace(relay=SimpleNamespace(url="http://127.0.0.1:1/s"))
    for owner in ("kc-a", ""):
        with pytest.raises(RuntimeError):
            await sup._start_worker(handle, owner)  # type: ignore[arg-type]
    assert [e["BH_OWNER"] for e in spawned] == ["kc-a", "kirocrew"]


# ── the window call ──


async def _open_gate() -> None:
    """The caller's ceiling, allowing: ``caller_checked_call`` passes the real one."""


class _Relay:
    def __init__(self) -> None:
        self.opened: list[str] = []
        self.tags: list[str] = []
        self.closed = False
        self.bare_contexts: dict[str, str] = {}

    def session_context(self, key: str) -> str:
        return ""

    async def open_agent_tab(self, context: str = "", tag: str = "", on_open: Any = None) -> str:
        self.opened.append(context)
        self.tags.append(tag)
        target = f"T{len(self.opened)}"
        if on_open is not None:
            on_open(target)
        return target

    def agent_targets(self) -> list[str]:
        return [f"T{n}" for n in range(1, len(self.opened) + 1)]


class _Sup:
    def __init__(self) -> None:
        self.relay = _Relay()
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, helper: str, **kwargs: Any) -> Any:
        self.calls.append(("", helper, kwargs))
        return None

    def owner_call(self, owner: str) -> Any:
        async def call(helper: str, **kwargs: Any) -> Any:
            self.calls.append((owner, helper, kwargs))
            return None

        return call


async def test_a_window_s_new_tab_opens_through_the_relay_in_its_context_and_window() -> None:
    sup = _Sup()
    hub = hub_mod.get_live_hub()
    hub.bind_context("chat-a", "CTX-a", sup.relay)
    call = browser_windows.window_call(sup, "chat-a", hub, gate=_open_gate)
    assert await call("new_tab", url="https://example.com/") == "T1"
    owner = windows.owner_for("chat-a")
    assert sup.relay.opened == ["CTX-a"]
    assert sup.calls == [
        (owner, "switch_tab", {"target": "T1", "activate": False, "relay": sup.relay}),
        (owner, "goto", {"url": "https://example.com/", "relay": sup.relay}),
    ]
    # No helper of the window ever reaches the gateway's own worker.
    assert all(o == owner for o, _h, _k in sup.calls)


async def test_a_new_tab_whose_load_fails_is_still_the_chats_to_close() -> None:
    class _SlowLoad(_Sup):
        def owner_call(self, owner: str) -> Any:
            async def call(helper: str, **kwargs: Any) -> Any:
                if helper == "goto":
                    raise TimeoutError("the page did not answer")
                return None

            return call

    sup = _SlowLoad()
    hub = hub_mod.get_live_hub()
    call = browser_windows.window_call(sup, "chat-a", hub, gate=_open_gate)
    with pytest.raises(TimeoutError):
        await call("new_tab", url="https://slow.example/")
    # The tab is opened before its load: the chat owns it, so its window close closes it.
    assert sup.relay.opened == [""] and "T1" in hub.targets_of("chat-a")


async def test_a_new_tab_cancelled_while_the_relay_adopts_it_is_still_the_chats() -> None:
    adopting = asyncio.Event()

    class _SlowAdopt(_Relay):
        async def open_agent_tab(
            self, context: str = "", tag: str = "", on_open: Any = None
        ) -> str:
            if on_open is not None:
                on_open("T-slow")
            adopting.set()
            await asyncio.Event().wait()  # the adoption never finishes
            return "T-slow"

    sup = _Sup()
    sup.relay = _SlowAdopt()
    hub = hub_mod.get_live_hub()
    call = browser_windows.window_call(sup, "chat-a", hub, gate=_open_gate)
    opening = asyncio.ensure_future(call("new_tab", url="https://example.com/"))
    await await_until(adopting, what="the relay adopting the tab")
    opening.cancel()
    with pytest.raises(asyncio.CancelledError):
        await opening
    assert "T-slow" in hub.targets_of("chat-a")


async def test_a_tab_named_after_its_chats_window_closed_is_not_claimed() -> None:
    hub = hub_mod.get_live_hub()
    hub.bind_target("chat-a", "T0")
    claim = hub.tab_claimer("chat-a")  # an open begins
    hub.window_closing("chat-a")  # the chat's window closes before the browser names it
    assert claim("T-late") is False and "T-late" not in hub.targets_of("chat-a")
    forgotten = hub.tab_claimer("chat-b")
    hub.forget("chat-b")  # the chat ended
    assert forgotten("T-late") is False and hub.get("chat-b") is None
    live = hub.tab_claimer("chat-c")
    assert live("T-ok") is True and "T-ok" in hub.targets_of("chat-c")


async def test_a_chat_whose_window_closed_idle_opens_its_next_tab() -> None:
    hub = hub_mod.get_live_hub()
    hub.bind_target("chat-a", "T0")
    hub.window_closing("chat-a")  # the idle close: the session stays, its window goes
    claim = hub.tab_claimer("chat-a")  # the chat's next op opens a new window
    assert claim("T1") is True and "T1" in hub.targets_of("chat-a")


async def test_a_new_tab_after_a_browser_restart_is_refused_before_it_opens() -> None:
    sup = _Sup()
    hub = hub_mod.get_live_hub()
    hub.bind_context("chat-a", "CTX-a", _Relay())  # bound on the browser before the restart
    call = browser_windows.window_call(sup, "chat-a", hub, gate=_open_gate)
    with pytest.raises(BrowserRestarted):
        await call("new_tab", url="about:blank")
    assert sup.relay.opened == [] and sup.calls == []


async def test_a_new_tab_keeps_the_pin_of_the_browser_its_gate_judged() -> None:
    sup = _Sup()
    call = browser_windows.window_call(sup, "chat-a", hub_mod.get_live_hub(), tag="dashboard:x")
    # The gate judged this browser's mapped names: every helper of the open carries it.
    assert await call("new_tab", url="https://example.com/", relay=sup.relay) == "T1"
    assert [k.get("relay") for _o, _h, k in sup.calls] == [sup.relay, sup.relay]
    # The gate judged a browser that has since restarted: nothing opens on the new one.
    stale = browser_windows.window_call(sup, "chat-b", hub_mod.get_live_hub())
    with pytest.raises(BrowserRestarted):
        await stale("new_tab", url="https://example.com/", relay=_Relay())
    assert sup.relay.opened == [""]


async def test_the_relay_refuses_a_tab_the_daemon_would_open_for_a_fresh_window() -> None:
    # Covered on the wire in test_browser_harness_relay; here, the bind's answer to it:
    # a fresh window has no current tab, so the chat opens its own rather than fail.
    class _Fresh(_Sup):
        def owner_call(self, owner: str) -> Any:
            async def call(helper: str, **kwargs: Any) -> Any:
                self.calls.append((owner, helper, kwargs))
                if helper == "current_tab":
                    raise browser_ops.HelperError("Target.createTarget: refused")
                return None

            return call

    sup = _Fresh()
    hub = hub_mod.get_live_hub()
    assert await browser_ops._bind_target(hub, "chat-a", sup) == "T1"
    assert hub.target_of("chat-a") == "T1" and sup.relay.opened == [""]


# ── the cap ──


async def test_past_the_cap_an_op_waits_for_a_window_to_close_then_is_admitted() -> None:
    relay = _Relay()
    loop = asyncio.get_running_loop()
    far = loop.time() + 60
    assert await windows.admit("a", relay, far, 2) is None
    assert await windows.admit("b", relay, far, 2) is None
    third = asyncio.ensure_future(windows.admit("c", relay, far, 2))
    await async_wait_until(lambda: bool(windows._WAITERS), describe=lambda: "the third waits")
    assert not third.done()
    windows.closed("a")
    assert await await_until(third, what="the third is admitted") is None
    assert windows.open_keys(relay) == ["b", "c"]
    # A window already open is admitted at once, cap or not.
    assert await windows.admit("b", relay, loop.time(), 2) is None


def _with_a_tab(key: str, relay: _Relay, tab: int = 1) -> None:
    """A window with no tab left is one the person closed: its place is free."""
    relay.opened += [""] * (tab - len(relay.opened))
    hub_mod.get_live_hub().bind_target(key, f"T{tab}")


async def test_past_the_deadline_the_cap_answers_browser_busy_with_what_frees_a_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Sup()
    monkeypatch.setattr(windows, "limits", lambda: (1, 900.0))
    assert await browser_windows.enter("a", sup) is None
    _with_a_tab("a", sup.relay)
    browser_windows.leave("a")
    monkeypatch.setattr(browser_windows, "LOCK_WAIT_S", 0.01)  # flake-ok: the slot is never freed
    busy = await browser_windows.enter("b", sup)
    assert busy == {
        "ok": False,
        "code": "browser_busy",
        "error": windows.full_text(1, short=False, on_screen=True),
    }
    assert "browser.windows.max_open" in busy["error"]
    # A refused op has no ``leave``, so it left no idle timeout behind.
    assert "b" not in browser_windows._IDLE_S


async def test_a_window_of_a_browser_that_went_away_no_longer_counts() -> None:
    old, new = _Relay(), _Relay()
    loop = asyncio.get_running_loop()
    assert await windows.admit("a", old, loop.time() + 60, 1) is None
    assert await windows.admit("b", new, loop.time(), 1) is None
    assert windows.open_keys(new) == ["b"]


async def test_a_waiter_from_before_a_restart_keeps_the_new_browsers_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Sup()
    old, new = sup.relay, _Relay()
    monkeypatch.setattr(windows, "limits", lambda: (1, 900.0))
    assert await browser_windows.enter("a", sup) is None
    _with_a_tab("a", old)
    browser_windows.leave("a", old)
    # B waits for A's slot on the old browser.
    monkeypatch.setattr(browser_windows, "LOCK_WAIT_S", 0.3)  # flake-ok: B is refused, never freed
    waiter = asyncio.ensure_future(browser_windows.enter("b", sup))
    await until_parked_on_waiters()
    # The browser restarts; C enters on the new one, which frees A's stale slot.
    sup.relay = new
    assert await windows.admit("c", new, asyncio.get_running_loop().time(), 1) is None
    _with_a_tab("c", new, 2)
    # B judges against the new browser: C's window stays, and B stays out.
    busy = await await_until(waiter, what="B's refused admit")
    assert busy is not None and busy["code"] == "browser_busy"
    assert windows.open_keys(new) == ["c"]


async def test_a_cancel_while_waiting_to_be_admitted_again_lets_the_lock_go(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Sup()
    monkeypatch.setattr(windows, "limits", lambda: (1, 900.0))
    assert await browser_windows.enter("a", sup) is None  # A's first op holds the lock
    lock = windows.window_lock("a")
    second = asyncio.ensure_future(browser_windows.enter("a", sup))
    await until_parked(lock)  # A's second op waits for that lock
    # A's window goes away meanwhile, and B takes the only slot.
    windows.closed("a")
    assert await windows.admit("b", sup.relay, asyncio.get_running_loop().time(), 1) is None
    _with_a_tab("b", sup.relay)
    lock.release()
    await until_parked_on_waiters()  # the second op holds the lock, waiting for a slot
    assert lock.locked()
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    assert not windows.window_lock("a").locked()


async def until_parked_on_waiters() -> None:
    """Until an admit waits for a slot (it parks on a future in ``windows._WAITERS``)."""
    await async_wait_until(lambda: bool(windows._WAITERS), describe=lambda: "no waiter")


async def test_a_window_admitted_before_the_browser_was_up_is_kept_on_it() -> None:
    relay = _Relay()
    loop = asyncio.get_running_loop()
    assert await windows.admit("early", None, loop.time(), 2) is None
    # Its op started the browser: the window is recorded there, so it counts.
    windows.touch("early", relay)
    assert await windows.admit("b", relay, loop.time(), 2) is None
    assert windows.open_keys(relay) == ["early", "b"]
    # One the op never touched is recorded on the browser the next admit sees.
    windows._reset_for_tests()
    assert await windows.admit("early", None, loop.time(), 2) is None
    assert await windows.admit("b", relay, loop.time(), 2) is None
    assert windows.open_keys(relay) == ["early", "b"]


async def test_two_windows_admitted_before_the_browser_was_up_both_count() -> None:
    relay = _Relay()
    loop = asyncio.get_running_loop()
    # Two chats start before the browser is up: neither drops the other.
    assert await windows.admit("a", None, loop.time(), 2) is None
    assert await windows.admit("b", None, loop.time(), 2) is None
    assert await windows.admit("c", None, loop.time(), 2) == 2
    windows.touch("a", relay)
    windows.touch("b", relay)
    assert windows.open_keys(relay) == ["a", "b"]


async def test_an_op_whose_window_closed_while_it_waited_is_admitted_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Sup()
    monkeypatch.setattr(windows, "limits", lambda: (2, 900.0))
    assert await browser_windows.enter("a", sup) is None
    second = asyncio.ensure_future(browser_windows.enter("a", sup))
    await until_parked(windows.window_lock("a"))
    windows.closed("a")  # a close took the window while the second op waited
    browser_windows.leave("a", sup.relay)
    assert await await_until(second, what="the second op") is None
    assert windows.is_open("a", sup.relay)
    browser_windows.leave("a", sup.relay)


def _run_state(running: dict[str, str]) -> Any:
    """Sub-agent runs in flight: run id -> the conversation it runs on ('' for its own)."""
    infos = [SimpleNamespace(id=i, conversation_key=c, done=False) for i, c in running.items()]
    return SimpleNamespace(subagents=SimpleNamespace(running=infos))


def test_the_run_double_has_the_managers_shape() -> None:
    from kiro_crew.subagent_parts.manager import SubagentManager

    # The manager's ``running`` is a list-valued property, as ``_run_state`` builds it.
    assert isinstance(inspect.getattr_static(SubagentManager, "running"), property)
    assert callable(getattr(SubagentManager, "get", None))


async def test_an_ended_sub_agent_or_cron_run_frees_its_window_at_the_next_admit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shut: list[str] = []

    async def _close(key: str, *, unless_in_control: bool = False) -> bool:
        shut.append(key)
        windows.closed(key)
        return True

    monkeypatch.setattr(browser_windows, "close_window", _close)
    monkeypatch.setattr(windows, "limits", lambda: (10, 900.0))
    key = browser_ops.live_session_key
    running_cron = frozenset({key("cron:job-live")})
    monkeypatch.setattr(browser_windows, "_running_cron_keys", lambda: running_cron)
    sup = _Sup()
    loop = asyncio.get_running_loop()
    kept = [
        key("subagent:s-live"),
        key("subagent:s-old"),  # a continuation in flight runs on the run it continues
        key("cron:job-live"),
        key("cron:job-live:run-7"),  # a cron run on a session of its own
        key("cron:job-live:helper"),  # an agent-sequence step
        key("cron:" + "x" * 300),  # shortened by the fold: never matched, left to idle
    ]
    ended = [key("subagent:s-done"), key("subagent:s-gone"), key("cron:job-done")]
    for k in kept + ended:
        assert await windows.admit(k, sup.relay, loop.time(), 10) is None
    state = _run_state({"s-live": "", "s-cont": "subagent:s-old"})
    # A person's chat is admitted at once: the ended runs' slots are free.
    assert await browser_windows.enter("chat-a", sup, state) is None
    browser_windows.leave("chat-a", sup.relay)
    assert sorted(shut) == sorted(ended)
    assert windows.open_keys(sup.relay) == [*kept, "chat-a"]


async def test_an_ended_runs_window_that_fails_to_close_does_not_fail_another_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _close(key: str, *, unless_in_control: bool = False) -> bool:
        windows.closed(key)  # the slot is freed whatever fails, as close_window does
        raise TimeoutError("Target.closeTarget did not answer")

    monkeypatch.setattr(browser_windows, "close_window", _close)
    monkeypatch.setattr(windows, "limits", lambda: (4, 900.0))
    sup = _Sup()
    ended = browser_ops.live_session_key("subagent:s-done")
    assert await windows.admit(ended, sup.relay, asyncio.get_running_loop().time(), 4) is None
    # Another chat's op still runs, and the ended run's slot is free.
    assert await browser_windows.enter("chat-a", sup, _run_state({})) is None
    browser_windows.leave("chat-a", sup.relay)
    assert windows.open_keys(sup.relay) == ["chat-a"]


async def test_no_run_window_is_reaped_when_the_runs_cannot_be_read() -> None:
    sup = _Sup()
    loop = asyncio.get_running_loop()
    k = browser_ops.live_session_key("subagent:s-any")
    assert await windows.admit(k, sup.relay, loop.time(), 4) is None
    assert await browser_windows.reap_ended(None, sup.relay) == []
    assert windows.is_open(k, sup.relay)


async def test_a_run_window_in_use_is_not_reaped() -> None:
    sup = _Sup()
    loop = asyncio.get_running_loop()
    k = browser_ops.live_session_key("subagent:s-gone")
    assert await windows.admit(k, sup.relay, loop.time(), 4) is None
    lock = windows.window_lock(k)
    await lock.acquire()
    try:
        assert await browser_windows.reap_ended(_run_state({}), sup.relay) == []
    finally:
        lock.release()
    assert windows.is_open(k, sup.relay)


@pytest.mark.parametrize("how", ["an op holds it now", "its run started", "it ran an op"])
async def test_a_run_window_that_comes_back_into_use_while_the_reaper_waits_is_kept(
    monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    key = browser_ops.live_session_key
    first, second = key("cron:job-a"), key("cron:job-b")
    reached, go = asyncio.Event(), asyncio.Event()
    shut: list[str] = []

    async def _close(k: str, *, unless_in_control: bool = False) -> bool:
        if k == first:
            reached.set()
            await go.wait()  # bounded by the test: go is set below
        shut.append(k)
        windows.closed(k)
        return True

    running: set[str] = set()
    monkeypatch.setattr(browser_windows, "close_window", _close)
    monkeypatch.setattr(browser_windows, "_running_cron_keys", lambda: frozenset(running))
    # One clock reading for the whole test, as on Windows, where reads a few
    # milliseconds apart are equal: only the op count can show the op ran. Only the
    # module's own binding is swapped, so the event loop's clock keeps running.
    monkeypatch.setattr(windows, "time", SimpleNamespace(monotonic=lambda: 100.0))
    sup = _Sup()
    loop = asyncio.get_running_loop()
    for k in (first, second):
        assert await windows.admit(k, sup.relay, loop.time(), 4) is None
    reap = asyncio.create_task(browser_windows.reap_ended(_run_state({}), sup.relay))
    await await_until(reached, what="the first ended window closing")
    # The next run of the second job comes back while the reaper closes the first.
    lock = windows.window_lock(second)
    await lock.acquire()
    if how == "its run started":
        running.add(second)
    elif how == "it ran an op":
        windows.touch(second, sup.relay)
    if how != "an op holds it now":
        lock.release()  # the lock is free again: only the under-lock check keeps it
    go.set()
    # The reaper never waits on the run's op: it ends while that op still runs.
    assert await await_until(reap, what="the reaper ends") == [first]
    if how == "an op holds it now":
        assert windows.busy(second)
        lock.release()
    assert shut == [first] and windows.is_open(second, sup.relay)


# ── closing ──


async def test_a_closed_window_frees_its_tabs_context_worker_and_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay = MagicMock()
    closed: list[Any] = []

    async def _close(targets: Any = None) -> None:
        closed.append(set(targets))

    async def _dispose(key: str) -> None:
        closed.append(("dispose", key))

    relay.close_agent_targets = _close
    relay.dispose_session_context = _dispose
    relay.agent_targets.return_value = ["T1"]
    relay.opener_of.return_value = ""
    released: list[str] = []

    async def _release(owner: str) -> None:
        released.append(owner)

    monkeypatch.setattr(browser_live, "_current_relay", lambda: relay)
    monkeypatch.setattr(
        browser_windows, "running_supervisor", lambda: SimpleNamespace(release_owner=_release)
    )
    hub = hub_mod.get_live_hub()
    hub.bind_target("chat-a", "T1")
    assert await windows.admit("chat-a", relay, asyncio.get_running_loop().time(), 4) is None
    await browser_windows.close_window("chat-a")
    assert closed == [{"T1"}, ("dispose", "chat-a")]
    assert released == [windows.owner_for("chat-a")]
    assert windows.open_keys(relay) == []


def _closing_relay(monkeypatch: pytest.MonkeyPatch, gate: asyncio.Event) -> MagicMock:
    """A relay whose tab close waits on *gate*, so a test can act mid-close."""
    relay = MagicMock()
    started = asyncio.Event()

    async def _close(targets: Any = None) -> None:
        started.set()
        await await_until(gate, what="the test opening the gate")

    async def _dispose(_key: str) -> None:
        return None

    relay.close_agent_targets = _close
    relay.dispose_session_context = _dispose
    relay.agent_targets.return_value = ["T1"]
    relay.opener_of.return_value = ""
    relay.closed = False
    relay.started = started
    monkeypatch.setattr(browser_live, "_current_relay", lambda: relay)
    monkeypatch.setattr(browser_windows, "running_supervisor", lambda: None)
    return relay


async def test_a_window_whose_tabs_fail_to_close_still_stops_its_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay = MagicMock()
    relay.closed = False

    async def _close(targets: Any = None) -> None:
        raise TimeoutError("Target.closeTarget did not answer")

    async def _dispose(_key: str) -> None:
        return None

    relay.close_agent_targets = _close
    relay.dispose_session_context = _dispose
    relay.agent_targets.return_value = ["T1"]
    relay.opener_of.return_value = ""
    released: list[str] = []

    async def _release(owner: str) -> None:
        released.append(owner)

    monkeypatch.setattr(browser_live, "_current_relay", lambda: relay)
    monkeypatch.setattr(
        browser_windows, "running_supervisor", lambda: SimpleNamespace(release_owner=_release)
    )
    hub_mod.get_live_hub().bind_target("chat-a", "T1")
    assert await windows.admit("chat-a", relay, asyncio.get_running_loop().time(), 4) is None
    with pytest.raises(TimeoutError):
        await browser_windows.close_window("chat-a")
    assert released == [windows.owner_for("chat-a")]
    assert windows.open_keys(relay) == []


async def test_a_claim_that_lands_while_its_window_closes_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = asyncio.Event()
    relay = _closing_relay(monkeypatch, gate)
    hub = hub_mod.get_live_hub()
    hub.bind_target("chat-a", "T1")
    assert await windows.admit("chat-a", relay, asyncio.get_running_loop().time(), 4) is None
    close = asyncio.create_task(browser_windows.close_window("chat-a"))
    await await_until(relay.started, what="the tab close")
    claim = asyncio.create_task(hub.claim("chat-a"))
    await until_parked(hub.op_fence("chat-a"))
    gate.set()
    assert await await_until(close, what="the window close") is True
    with pytest.raises(LookupError, match="turn_over"):
        await await_until(claim, what="the refused claim")
    assert not hub.in_control("chat-a")
    # The next op binds a tab again: a person can take that one.
    hub.bind_target("chat-a", "T2")
    assert await hub.claim("chat-a") is True


async def test_a_window_close_keeps_the_chats_run_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = asyncio.Event()
    gate.set()
    relay = _closing_relay(monkeypatch, gate)
    hub = hub_mod.get_live_hub()
    hub.bind_target("chat-a", "T1")
    run = hub.get("chat-a").run
    assert await windows.admit("chat-a", relay, asyncio.get_running_loop().time(), 4) is None
    # An idle or ended-run close: only the chat's end starts its budget again.
    assert await browser_windows.close_window("chat-a") is True
    assert hub.get("chat-a").run is run


async def test_an_idle_close_waits_for_a_quick_ask_still_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shut: list[str] = []

    async def _close(key: str, *, unless_in_control: bool = False) -> bool:
        shut.append(key)
        windows.closed(key)
        return True

    monkeypatch.setattr(browser_windows, "close_window", _close)
    monkeypatch.setattr(windows, "limits", lambda: (4, 0.001))
    relay = _Relay()
    hub = hub_mod.get_live_hub()
    hub.bind_target("asking", "T1")
    assert await windows.admit("asking", relay, asyncio.get_running_loop().time(), 4) is None
    hub.get("asking").ask = SimpleNamespace(outcome="")
    await browser_windows._close_idle("asking")
    assert shut == [] and windows.is_open("asking", relay)
    hub.get("asking").ask = SimpleNamespace(outcome="answered")
    await browser_windows._close_idle("asking")
    assert shut == ["asking"]


async def test_an_idle_close_keeps_a_window_the_person_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = asyncio.Event()
    gate.set()
    relay = _closing_relay(monkeypatch, gate)
    hub = hub_mod.get_live_hub()
    hub.bind_target("chat-a", "T1")
    assert await windows.admit("chat-a", relay, asyncio.get_running_loop().time(), 4) is None
    assert await hub.claim("chat-a") is True
    assert await browser_windows.close_window("chat-a", unless_in_control=True) is False
    assert windows.is_open("chat-a", relay) and not relay.started.is_set()


async def test_an_idle_window_closes_and_one_in_use_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shut: list[str] = []

    async def _close(key: str, *, unless_in_control: bool = False) -> bool:
        shut.append(key)
        windows.closed(key)
        return True

    monkeypatch.setattr(browser_windows, "close_window", _close)
    monkeypatch.setattr(windows, "limits", lambda: (4, 0.001))
    relay = _Relay()
    loop = asyncio.get_running_loop()
    for key in ("idle", "busy"):
        assert await windows.admit(key, relay, loop.time(), 4) is None
    lock = windows.window_lock("busy")
    await lock.acquire()  # an op of this window is running
    try:
        await browser_windows._close_idle("busy")
        assert shut == [] and windows.is_open("busy", relay)
    finally:
        lock.release()
    await browser_windows._close_idle("idle")
    assert shut == ["idle"] and not windows.is_open("idle", relay)


async def test_an_idle_close_keeps_a_window_while_any_of_its_tabs_plays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shut: list[str] = []

    async def _close(key: str, *, unless_in_control: bool = False) -> bool:
        shut.append(key)
        windows.closed(key)
        return True

    playing = {"T-video"}

    class _PlayRelay(_Relay):
        def agent_targets(self) -> list[str]:
            return ["T-video", "T-page"]

        async def media_playing(self, target: str) -> bool:
            return target in playing

    relay = _PlayRelay()
    monkeypatch.setattr(browser_windows, "close_window", _close)
    monkeypatch.setattr(browser_live, "_current_relay", lambda: relay)
    monkeypatch.setattr(windows, "limits", lambda: (4, 0.001))
    hub = hub_mod.get_live_hub()
    hub.bind_target("chat-a", "T-video")
    hub.bind_target("chat-a", "T-page")  # the chat moved on; the video plays behind
    assert await windows.admit("chat-a", relay, asyncio.get_running_loop().time(), 4) is None
    await browser_windows._close_idle("chat-a")
    assert shut == [] and windows.is_open("chat-a", relay)
    playing.clear()
    await browser_windows._close_idle("chat-a")
    assert shut == ["chat-a"]


async def test_media_holds_a_window_for_a_bounded_number_of_idle_periods(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shut: list[str] = []

    async def _close(key: str, *, unless_in_control: bool = False) -> bool:
        shut.append(key)
        windows.closed(key)
        return True

    class _LoopRelay(_Relay):
        def agent_targets(self) -> list[str]:
            return ["T-loop"]

        async def media_playing(self, target: str) -> bool:
            return True  # a clip that loops with nobody there

    relay = _LoopRelay()
    monkeypatch.setattr(browser_windows, "close_window", _close)
    monkeypatch.setattr(browser_live, "_current_relay", lambda: relay)
    monkeypatch.setattr(windows, "limits", lambda: (4, 0.001))
    hub_mod.get_live_hub().bind_target("chat-a", "T-loop")
    assert await windows.admit("chat-a", relay, asyncio.get_running_loop().time(), 4) is None
    for _ in range(browser_windows.MEDIA_HOLD_MAX):
        await browser_windows._close_idle("chat-a")
    assert shut == []
    await browser_windows._close_idle("chat-a")
    assert shut == ["chat-a"]


async def test_the_media_holds_of_a_closed_window_go_with_it() -> None:
    relay = _Relay()
    loop = asyncio.get_running_loop()
    assert await windows.admit("chat-a", relay, loop.time(), 4) is None
    windows.count_media_hold("chat-a")
    assert windows.media_holds("chat-a") == 1
    windows.closed("chat-a")
    assert await windows.admit("chat-a", relay, loop.time(), 4) is None
    assert windows.media_holds("chat-a") == 0


async def test_a_thousand_closed_windows_leave_no_lock_behind() -> None:
    relay = _Relay()
    loop = asyncio.get_running_loop()
    for n in range(1000):
        k = f"cron-run-{n}"
        assert await windows.admit(k, relay, loop.time(), 4) is None
        async with windows.window_lock(k):
            windows.closed(k)  # every production close runs under the window lock
    assert windows._OPEN == {} and windows._LOCKS == {}
    # Asking whether a key is busy makes no lock either.
    assert not windows.busy("never-used") and windows._LOCKS == {}


async def test_an_op_queued_on_a_window_shares_its_lock_until_the_last_one_lets_go() -> None:
    lock = windows.window_lock("a")
    await lock.acquire()
    queued = asyncio.create_task(windows.window_lock("a").acquire())
    await until_parked(lock, describe=lambda: "the second op waits for the window")
    lock.release()
    # The queued op still counts, so an op arriving now waits on the same lock.
    assert windows.window_lock("a") is lock
    await queued
    assert windows.busy("a")
    lock.release()
    assert "a" not in windows._LOCKS


async def test_the_idle_timer_fires_the_close(monkeypatch: pytest.MonkeyPatch) -> None:
    fired = asyncio.Event()

    async def _on_idle(key: str) -> None:
        assert key == "a"
        fired.set()

    relay = _Relay()
    assert await windows.admit("a", relay, asyncio.get_running_loop().time(), 4) is None
    windows.arm_idle("a", 0.0, _on_idle)
    await await_until(fired, what="the idle close")


# ── what a chat sees ──


async def test_a_parent_lists_its_sub_agents_tabs_and_cannot_drive_them() -> None:
    hub = hub_mod.get_live_hub()
    child_key = browser_ops.live_session_key("subagent:s1")
    hub.bind_target("chat-a", "T-own")
    hub.bind_target(child_key, "T-child")
    hub.bind_target("other", "T-other")
    relay = MagicMock()
    relay.agent_targets.return_value = ["T-own", "T-child", "T-other"]

    async def _send(method: str, _params: Any) -> Any:
        assert method == "Target.getTargets"
        return {
            "targetInfos": [
                {"targetId": t, "url": f"https://{t}.example/", "title": t}
                for t in ("T-own", "T-child", "T-other")
            ]
        }

    relay.send = _send
    state = SimpleNamespace(
        subagents=SimpleNamespace(
            running_agents_for=lambda key: [{"id": "s1"}] if key == "dashboard:chat-a" else []
        )
    )
    listed = await browser_windows.reporting_tabs(state, hub, "dashboard:chat-a", relay)
    assert listed == [
        {
            "target_id": "T-child",
            "url": "https://T-child.example/",
            "title": "T-child",
            "from": "subagent:s1",
        }
    ]
    # Another chat, a cron job say, sees no one's tabs but its own.
    assert await browser_windows.reporting_tabs(state, hub, "cron:job-1", relay) == []
    # A continuation browses on the conversation it continues, not its own run id.
    continued = SimpleNamespace(
        subagents=SimpleNamespace(
            running_agents_for=lambda key: [{"id": "s2"}] if key == "dashboard:chat-a" else [],
            get=lambda run_id: SimpleNamespace(conversation_key="subagent:s1"),
        )
    )
    listed = await browser_windows.reporting_tabs(continued, hub, "dashboard:chat-a", relay)
    assert [(t["target_id"], t["from"]) for t in listed] == [("T-child", "subagent:s2")]

    async def _helper(name: str, **_kw: Any) -> Any:
        if name == "list_tabs":
            return [{"targetId": "T-own", "url": "https://own.example/", "title": "own"}]
        if name == "current_tab":
            return {"targetId": "T-own", "url": "https://own.example/", "title": "own"}
        raise AssertionError(f"{name} must not run")

    ctx = harness_ops.OpContext(
        helper=_helper,
        agent_targets=lambda: ["T-own"],
        reporting_tabs=lambda: browser_windows.reporting_tabs(
            state, hub, "dashboard:chat-a", relay
        ),
    )
    answer = await harness_ops.run_op("tabs", {"action": "list"}, ctx)
    assert [t["target_id"] for t in answer["tabs"]] == ["T-own"]
    assert [t["target_id"] for t in answer["reporting"]] == ["T-child"]
    for action in ("switch", "close"):
        refused = await harness_ops.run_op("tabs", {"action": action, "target_id": "T-child"}, ctx)
        assert refused["code"] == "not_agent_tab"
