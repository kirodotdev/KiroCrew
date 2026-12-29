"""A gateway started outside the desktop login (the Linux service) finds the desktop."""

from __future__ import annotations

import asyncio
import math
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import platform_compat, platform_compat_trust
from kiro_crew.browser_harness import desktop_session, discover, install, supervisor, windows
from kiro_crew.browser_harness.relay import CdpRelay, RelayClosed
from kiro_crew.browser_harness.supervisor import HarnessSupervisor
from kiro_crew.dashboard.handlers import browser_harness_status as routes
from kiro_crew.testing.wait import await_until


@pytest.fixture(autouse=True)
def _display_sockets_exist(_floor_monkeypatch) -> None:
    """The fake display names here stand for live displays; their sockets are tested apart."""
    for name in ("_x11_display_is_live", "_wayland_display_is_live"):
        _floor_monkeypatch.setattr(platform_compat, name, lambda *_: True)


_SESSION = {"DISPLAY": ":0", "XAUTHORITY": "/run/user/1000/xauth"}
_CHROME = Path("/apps/chrome")
_HEADLESS = discover.BrowserChoice("kiro_chromium", None, True, None)
_USER_CHROME = discover.BrowserChoice("user_chrome", _CHROME, False, None)


def _log_in(monkeypatch: pytest.MonkeyPatch, session: dict[str, str] | None = None) -> None:
    named = _SESSION if session is None else session
    monkeypatch.setattr(platform_compat, "_user_manager_desktop_session", lambda **_kw: dict(named))


def _idle_relay(**over: Any) -> Any:
    """A connected relay no chat has a tab or context on."""
    idle: dict[str, Any] = {
        "closed": False,
        "client_count": 1,
        "agent_targets": list,
        "session_context_ids": list,
        "opening": lambda: False,
    }
    return SimpleNamespace(**{**idle, **over})


@pytest.mark.parametrize(
    ("choice", "kind", "headless"),
    [
        ("auto", "user_chrome", False),
        ("user_chrome", "user_chrome", False),
        ("kiro_chromium", "kiro_chromium", False),
        ("headless", "kiro_chromium", True),
    ],
)
def test_a_service_on_a_desktop_picks_as_the_desktop_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, choice: str, kind: str, headless: bool
) -> None:
    _log_in(monkeypatch)
    monkeypatch.setattr(discover, "_SYSTEM_ROOT", tmp_path)
    monkeypatch.setattr(discover, "_find_chrome", lambda *_a: _CHROME)
    facts = discover.probe_host("linux", home=tmp_path, env={"USER": "alice", "DISPLAY": ""})
    picked = discover.choose_browser({"choice": choice}, "linux", facts=facts)
    assert (picked.kind, picked.headless) == (kind, headless)


@pytest.mark.parametrize(("env", "wanted"), [({}, ("chromium",)), ({"DISPLAY": ":0"}, ())])
def test_a_service_on_a_desktop_still_installs_the_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str], wanted: tuple[str, ...]
) -> None:
    _log_in(monkeypatch)
    monkeypatch.setattr(install, "harness_current", lambda _home: True)

    def probe(*_a: Any) -> discover.HostFacts:
        return discover.HostFacts(chrome=_CHROME, has_display=discover._has_display("linux", env))

    monkeypatch.setattr(discover, "probe_host", probe)
    sup = HarnessSupervisor(tmp_path, config_reader=lambda: {})
    assert sup.status()["browser"]["kind"] == "user_chrome"
    assert routes._auto_components(sup) == wanted


def test_no_live_session_is_still_a_host_with_no_display(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _log_in(monkeypatch, {})
    assert discover.probe_host("linux", home=tmp_path, env={}).has_display is False


def test_a_display_in_the_environment_never_asks_the_manager(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(**_kw: bool) -> dict[str, str]:
        raise AssertionError("the environment already names a display")

    monkeypatch.setattr(platform_compat, "_user_manager_desktop_session", never)
    env = {"WAYLAND_DISPLAY": "wayland-0"}
    assert discover.probe_host("linux", home=tmp_path, env=env).has_display is True


@pytest.mark.skipif(sys.platform == "win32", reason="the pipe launcher is POSIX-only")
@pytest.mark.parametrize("headless", [False, True])
@pytest.mark.asyncio
async def test_a_windowed_chromium_is_started_with_the_sessions_display(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, headless: bool
) -> None:
    _log_in(monkeypatch)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    sup = HarnessSupervisor(tmp_path, base_env={"PATH": "/usr/bin", "XAUTHORITY": "/own"})
    envs: list[dict[str, str]] = []

    async def spawn(_argv: list[str], **kw: Any) -> Any:
        envs.append(kw["env"])
        raise OSError("stop at the spawn")

    monkeypatch.setattr(sup, "_spawn", spawn)
    argv = ["chrome", *([supervisor._HEADLESS_ARG] if headless else [])]
    with pytest.raises(OSError, match="stop at the spawn"):
        await sup._launch_chromium_pipe(argv)
    (env,) = envs
    if headless:
        assert env == {"PATH": "/usr/bin", "XAUTHORITY": "/own"}
    else:
        assert env["DISPLAY"] == ":0" and env["XDG_RUNTIME_DIR"] == "/run/user/1000"
        assert env["XAUTHORITY"] == "/own", "a variable the gateway has is kept"


@pytest.mark.parametrize(
    ("logged_in", "used_by", "now", "replaced"),
    [
        (True, "", _USER_CHROME, True),
        (False, "", _USER_CHROME, False),
        (True, "worker", _USER_CHROME, False),
        (True, "tab", _USER_CHROME, False),
        (True, "context", _USER_CHROME, False),
        (True, "one being made", _USER_CHROME, False),
        (True, "", _HEADLESS, False),
        (True, "", None, False),
    ],
)
@pytest.mark.asyncio
async def test_a_browser_warmed_before_the_login_gives_way_until_a_chat_uses_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    logged_in: bool,
    used_by: str,
    now: discover.BrowserChoice | None,
    replaced: bool,
) -> None:
    _log_in(monkeypatch, None if logged_in else {})
    relay: Any = _idle_relay(
        agent_targets=lambda: ["t"] if used_by == "tab" else [],
        session_context_ids=lambda: ["c"] if used_by == "context" else [],
        opening=lambda: used_by == "one being made",
    )
    child: Any = SimpleNamespace(returncode=None)
    warmed = supervisor.HarnessHandle(_HEADLESS, relay, child, None, None)
    if used_by == "worker":
        warmed.workers["kc-chat"] = child
    fresh = supervisor.HarnessHandle(_USER_CHROME, relay, child, None, None)
    sup = HarnessSupervisor(tmp_path, base_env={}, config_reader=lambda: {})
    sup._handle = warmed
    monkeypatch.setattr(sup, "_choose", lambda _state: now)
    torn_down: list[Any] = []

    async def teardown() -> None:
        torn_down.append(sup._handle)

    async def start() -> supervisor.HarnessHandle:
        return fresh

    monkeypatch.setattr(sup, "_teardown", teardown)
    monkeypatch.setattr(sup, "_start", start)
    assert await sup.ensure() is (fresh if replaced else warmed)
    assert torn_down == ([warmed] if replaced else [])


@pytest.mark.parametrize("login", ["before the calls", "as chat A's worker starts"])
@pytest.mark.asyncio
async def test_only_a_chat_already_handed_the_browser_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, login: str
) -> None:
    """Two chats' first calls, each inside its own window lock as every op runs."""
    before = login == "before the calls"
    _log_in(monkeypatch, None if before else {})
    relay: Any = _idle_relay()
    child: Any = SimpleNamespace(returncode=None)
    warmed = supervisor.HarnessHandle(_HEADLESS, relay, child, None, None)
    sup = HarnessSupervisor(tmp_path, base_env={}, config_reader=lambda: {})
    sup._handle = warmed
    monkeypatch.setattr(sup, "_choose", lambda _state: _USER_CHROME)
    starting, go = asyncio.Event(), asyncio.Event()
    used: list[tuple[str, discover.BrowserChoice]] = []

    async def start_worker(handle: Any, owner: str = "") -> Any:
        used.append((owner, handle.choice))
        if owner == "kc-a":
            starting.set()
            await await_until(go, what="chat B's call ends")
        return child

    async def request(_worker: Any, body: dict[str, Any], _timeout: float) -> dict[str, Any]:
        return {"id": body["id"], "ok": True, "result": "page"}

    async def allowed(*_a: Any, **_kw: Any) -> bool:
        return False

    async def teardown() -> None:
        sup._handle = None

    async def start() -> supervisor.HarnessHandle:
        sup._handle = supervisor.HarnessHandle(_USER_CHROME, relay, child, None, None)
        return sup._handle

    monkeypatch.setattr(sup, "_start_worker", start_worker)
    monkeypatch.setattr(sup, "_teardown", teardown)
    monkeypatch.setattr(sup, "_start", start)
    monkeypatch.setattr(supervisor, "_worker_request", request)
    monkeypatch.setattr(supervisor.browse_governance, "browse_denied_async", allowed)

    async def op(chat: str) -> Any:
        async with windows.window_lock(chat):
            return await sup.call("page_info", owner=f"kc-{chat}")

    first = asyncio.create_task(op("a"))
    second = asyncio.create_task(op("b")) if before else None
    try:
        await await_until(starting, what="chat A's worker starts")
        assert not warmed.workers
        _log_in(monkeypatch)
        assert await (second or op("b")) == "page"
    finally:
        go.set()
        outcome = (await asyncio.gather(first, return_exceptions=True))[0]
    assert outcome == "page", "chat A's call keeps the browser it was handed"
    picked = _USER_CHROME if before else _HEADLESS
    assert used == [("kc-a", picked), ("kc-b", picked)]


@pytest.mark.asyncio
async def test_a_context_or_tab_being_made_counts_as_opening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay = CdpRelay()
    asked: list[tuple[str, bool]] = []

    async def send(method: str, _params: dict[str, Any], **_kw: Any) -> Any:
        asked.append((method, relay.opening()))
        raise RelayClosed("no browser here")

    monkeypatch.setattr(relay, "send", send)
    for make in (lambda: relay.ensure_session_context("chat-a"), relay.open_agent_tab):
        with pytest.raises(RelayClosed):
            await make()
        assert not relay.opening()
    assert asked == [("Target.createBrowserContext", True), ("Target.createTarget", True)]


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux has a user manager to ask")
@pytest.mark.parametrize("warmed", [True, False])
@pytest.mark.asyncio
async def test_a_chat_right_after_the_login_is_not_answered_from_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warmed: bool
) -> None:
    lines: list[str] = []
    monkeypatch.setattr(platform_compat_trust, "_user_manager_environment", lambda: list(lines))
    monkeypatch.setattr(platform_compat_trust, "_desktop_session_cache", (math.inf, {}))
    monkeypatch.setattr(platform_compat_trust, "_x11_display_is_live", lambda _number: True)
    relay: Any = _idle_relay()
    child: Any = SimpleNamespace(returncode=None)
    sup = HarnessSupervisor(tmp_path, base_env={}, config_reader=lambda: {})
    if warmed:
        sup._handle = supervisor.HarnessHandle(_HEADLESS, relay, child, None, None)

    def choose(_state: Any) -> discover.BrowserChoice:
        found = desktop_session.names_display(desktop_session.with_session({}))
        return _USER_CHROME if found else _HEADLESS

    async def start() -> supervisor.HarnessHandle:
        return supervisor.HarnessHandle(choose(None), relay, child, None, None)

    async def teardown() -> None:
        sup._handle = None

    monkeypatch.setattr(sup, "_choose", choose)
    monkeypatch.setattr(sup, "_start", start)
    monkeypatch.setattr(sup, "_teardown", teardown)
    lines.append("DISPLAY=:0")
    assert choose(None) == _HEADLESS, "a status read keeps the answer from before the login"
    assert (await sup.ensure()).choice == _USER_CHROME


@pytest.mark.parametrize("login", ["before the start", "before the tab count"])
@pytest.mark.asyncio
async def test_a_login_during_the_startup_warm_opens_nothing_until_a_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, login: str
) -> None:
    _log_in(monkeypatch, {})
    monkeypatch.setattr(install, "harness_current", lambda _home: True)
    sup = HarnessSupervisor(tmp_path, base_env={}, config_reader=lambda: {})
    status = {
        "installed": True,
        "browser": {"kind": "kiro_chromium", "headless": True},
        "chromium": {"present": True},
    }
    monkeypatch.setattr(sup, "status", lambda: dict(status))
    relay: Any = _idle_relay()
    child: Any = SimpleNamespace(returncode=None)
    started: list[discover.BrowserChoice] = []
    counted: list[supervisor.HarnessHandle] = []

    def choose(_state: Any) -> discover.BrowserChoice:
        found = desktop_session.names_display(desktop_session.with_session({}))
        return _USER_CHROME if found else _HEADLESS

    async def start() -> supervisor.HarnessHandle:
        if login == "before the start":
            _log_in(monkeypatch)
        started.append(await asyncio.to_thread(choose, None))
        _log_in(monkeypatch)
        sup._handle = supervisor.HarnessHandle(started[-1], relay, child, None, None)
        return sup._handle

    async def teardown() -> None:
        sup._handle = None

    async def start_worker(handle: supervisor.HarnessHandle) -> Any:
        counted.append(handle)
        raise supervisor.HelperError("no worker here")

    monkeypatch.setattr(sup, "_choose", choose)
    monkeypatch.setattr(sup, "_start", start)
    monkeypatch.setattr(sup, "_teardown", teardown)
    monkeypatch.setattr(sup, "_start_worker", start_worker)
    outcome = await routes.auto_setup_browser_harness(SimpleNamespace(), supervisor=sup, environ={})
    assert outcome == routes.AUTO_WARMED
    assert [handle.choice for handle in counted] == [_HEADLESS], "the tab count ran"
    assert started == [_HEADLESS]
    assert (await sup.ensure()).choice == _USER_CHROME
