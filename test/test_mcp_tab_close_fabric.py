"""A chat that left a shared browser takes the tabs it opened with it, and nothing else.

Nobody asks for that close, so it leaves a tab open whenever it is not certainly the
chat's: in a browser the server did not start or that has a window, in the default
context, and one nobody saw the chat open.

The browser here answers the tabs tool as playwright-mcp does: one list of tabs, each of
a named context labelled with it, and a listing of a browser with no tab opens one in the
default context first.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from mcp_gateway_backend_coverage_helpers import _frames, _line
from mcp_gatewayd_coverage_helpers import (
    _clean_gateway_globals,
    _drain_task,
    _fake_backend,
    _pool_key,
)
from test_mcp_folder_scope import (
    PW_TABS,
    _caller,
    _fresh_folders,
    _shared_crew_off,
    _two_chats,
)

from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.mcp_gateway import backend_caller_scope as caller_scope
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import tab_tenancy, tab_tenancy_fabric
from kiro_crew.mcp_gateway.pool import BackendPool
from kiro_crew.testing.wait import async_wait_until

__all__ = ["_clean_gateway_globals", "_fresh_folders", "_shared_crew_off"]

A, B = "dashboard:chat-a", "dashboard:chat-b"
B_TAB = tab_tenancy.context_name(B)
LAUNCH = ["npx", "-y", "@playwright/mcp@latest", "--headless"]
_TOOLS = [PW_TABS, {"name": "browser_close"}, {"name": "browser_navigate"}]


class _Browser:
    """Answers each frame *backend* writes; ``tabs`` is each open tab's context, in order."""

    def __init__(self, backend: Any) -> None:
        self.backend = backend
        self.tabs: list[str] = []
        self.current = 0
        self.listed = 0
        #: Per action: what happens in the browser right after its next answer is written.
        self.after: dict[str, Any] = {}
        self._seen = 0

    def person_opens(self, *contexts: str) -> None:
        """Tabs nobody here asked for: a person's, or a popup of a page in that context."""
        self.tabs += contexts

    def goes(self, gone: int) -> None:
        """Tab *gone* closes: the one after it takes its place, as the current one too."""
        del self.tabs[gone]
        if gone < self.current or self.current == len(self.tabs):
            self.current = max(self.current - 1, 0)

    def _listing(self) -> str:
        return "\n".join(
            f"- {i}: {'(current) ' if i == self.current else ''}[t](http://x)"
            + (f" [isolatedContext: {ctx}]" if ctx else "")
            for i, ctx in enumerate(self.tabs)
        )

    async def answer(self) -> None:
        frames = _frames(self.backend)
        new, self._seen = frames[self._seen :], len(frames)
        for frame in new:
            if frame.get("method") != "tools/call":
                continue
            assert frame["params"]["name"] != "browser_close"  # it ends the browser for all
            args = frame["params"].get("arguments") or {}
            action = args.get("action") if frame["params"]["name"] == "browser_tabs" else None
            if action == "new":
                self.tabs.append(args.get("isolatedContext", ""))
                self.current = len(self.tabs) - 1
            elif action == "close":
                gone = args.get("index", self.current)
                if gone >= len(self.tabs):
                    said = {"content": [{"type": "text", "text": f"Tab {gone} not found"}]}
                    said["isError"] = True  # type: ignore[assignment]
                    await self.backend._route_backend_line(
                        _line({"id": frame["id"], "result": said})
                    )
                    continue
                self.goes(gone)
            elif action == "select":
                self.current = args["index"]
            elif action == "list":
                self.listed += 1
                if not self.tabs:
                    self.tabs, self.current = [""], 0
            shown = self._listing() if action else "ok"
            if action == "new" and "url" in args:  # with a page, playwright-mcp lists them twice
                shown = f"### Result\n{shown}\n### Open tabs\n{shown}"
            if (then := self.after.pop(action or "", None)) is not None:
                then()
            text = {"content": [{"type": "text", "text": shown}]}
            await self.backend._route_backend_line(_line({"id": frame["id"], "result": text}))

    async def until(self, done: Any) -> None:
        """Answer the gateway's calls as they come, until *done*."""

        def unread() -> bool:
            return len(_frames(self.backend)) > self._seen

        while not done():
            await async_wait_until(lambda: done() or unread(), describe=lambda: f"tabs={self.tabs}")
            await self.answer()


@pytest.fixture
def leave_at_once(monkeypatch):
    monkeypatch.setattr(tab_tenancy_fabric, "CLOSE_AFTER_SECS", 0)


async def _calls(
    backend: Any,
    browser: _Browser,
    stub: str,
    chat: str,
    tool: str = "browser_navigate",
    **args: Any,
) -> None:
    """One call of *chat*'s, answered."""
    frame = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
    frame["params"] = {"name": tool, "arguments": args or {"url": "http://x"}}
    await backend.forward_from_stub(stub, frame, caller=_caller(chat))
    gate = caller_scope.state(backend).call_gate
    await browser.until(lambda: gate.in_flight is None)


async def _started(tmp_path: Path, launch: list[str], *env: str) -> tuple[Any, _Browser]:
    """A browser server started as *launch*, with two chats attached that called nothing."""
    backend, *_ = await _two_chats(tmp_path, _TOOLS)
    if caller_scope.runtime_fabric_on():
        tab_tenancy_fabric.note_launch(backend, launch, env)
    return backend, _Browser(backend)


async def _browsing(tmp_path: Path, launch: list[str] = LAUNCH, *env: str) -> tuple[Any, _Browser]:
    """Chats A and B on one browser, each with a page open."""
    backend, browser = await _started(tmp_path, launch, *env)
    for stub, chat in (("stub-a", A), ("stub-b", B)):
        await _calls(backend, browser, stub, chat)
    assert browser.tabs == ["", B_TAB]
    return backend, browser


def _timers(backend: Any) -> dict[str, Any]:
    return tab_tenancy_fabric._closing(backend).timers


async def _leaves(backend: Any, browser: _Browser, stub: str) -> None:
    """*stub* detaches, and the close its chat is owed, if any, is over."""
    await backend.detach_stub(stub)
    gate = caller_scope.state(backend).call_gate
    # The close is due at once (``leave_at_once``): it is asked for on the next loop pass.
    await browser.until(lambda: not _timers(backend) and gate.in_flight is None)
    assert not [p for p in backend._pending_requests.values() if p.method == "tools/call"]


@pytest.mark.asyncio
@pytest.mark.parametrize("own_new", [None, {}, {"url": "http://y"}])
async def test_rf_row_59_a_chat_that_left_closes_the_tabs_it_opened(
    tmp_path, monkeypatch, leave_at_once, own_new
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    if own_new is not None:
        await _calls(backend, browser, "stub-b", B, "browser_tabs", action="new", **own_new)
        assert browser.tabs == ["", B_TAB, B_TAB]
    await _leaves(backend, browser, "stub-b")
    assert browser.tabs == [""]


@pytest.mark.asyncio
async def test_rf_row_59_a_chat_whose_first_call_opens_its_tab_closes_it(
    tmp_path, monkeypatch, leave_at_once
):
    """``browser_tabs`` ``new`` goes on as sent: the gateway makes no tab before it."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _started(tmp_path, LAUNCH)
    await _calls(backend, browser, "stub-a", A)
    await _calls(backend, browser, "stub-b", B, "browser_tabs", action="new")
    assert browser.tabs == ["", B_TAB]
    await _leaves(backend, browser, "stub-b")
    assert browser.tabs == [""]


@pytest.mark.asyncio
async def test_rf_row_59_the_default_context_is_never_closed(tmp_path, monkeypatch, leave_at_once):
    """What was open before the first chat, that chat's own tab, and what came later all stay."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _started(tmp_path, LAUNCH)
    browser.person_opens("", "", "")
    await _calls(backend, browser, "stub-a", A)
    await _calls(backend, browser, "stub-a", A, "browser_tabs", action="new")
    await _leaves(backend, browser, "stub-a")
    assert browser.tabs == [""] * 4
    browser.person_opens("", "")
    await _calls(backend, browser, "stub-b", B)
    await _leaves(backend, browser, "stub-b")
    assert browser.tabs == [""] * 6


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "launch, env",
    [
        ([*LAUNCH, "--cdp-endpoint", "http://127.0.0.1:9222"], ()),
        ([*LAUNCH, "--cdp-endpoint=http://127.0.0.1:9222"], ()),
        ([*LAUNCH, "--extension"], ()),
        ([*LAUNCH, "--endpoint", "mine"], ()),
        ([*LAUNCH, "--config", "pw.json"], ()),
        (LAUNCH, ("PLAYWRIGHT_MCP_CDP_ENDPOINT",)),
        (LAUNCH, ("playwright_mcp_extension",)),
        (LAUNCH, ("PLAYWRIGHT_MCP_CONFIG",)),
        (LAUNCH, ("PWDEBUG",)),
        (LAUNCH, ("npm_config_pwdebug",)),
        (LAUNCH, ("SELENIUM_REMOTE_URL",)),
        (LAUNCH[:-1], ()),
        (["bash", "-c", " ".join(LAUNCH)], ()),
    ],
    ids=str,
)
async def test_rf_row_59_a_browser_that_may_hold_a_persons_tabs_keeps_all(
    tmp_path, monkeypatch, leave_at_once, launch, env
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path, launch, *env)
    listed = browser.listed
    for stub in ("stub-b", "stub-a"):
        await _leaves(backend, browser, stub)
    assert browser.tabs == ["", B_TAB] and browser.listed == listed


def _popup(browser: _Browser) -> None:
    browser.person_opens(B_TAB)


def _swap(browser: _Browser) -> None:
    """The chat's page crashed; the browser puts a blank tab last in its place."""
    del browser.tabs[1]
    browser.person_opens(B_TAB)


def _closes_itself(browser: _Browser) -> None:
    browser.tabs.pop()


@pytest.mark.asyncio
@pytest.mark.parametrize("unseen", [[_popup], [_popup, _swap], [_closes_itself]])
async def test_rf_row_59_a_chat_with_a_tab_nobody_saw_come_or_go_keeps_all(
    tmp_path, monkeypatch, leave_at_once, unseen
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    await _calls(backend, browser, "stub-b", B, "browser_tabs", action="new")
    for change in unseen:
        change(browser)
        browser.current = 1
        await _calls(backend, browser, "stub-b", B)
    # Seen once is enough: what it opens later cannot be told from the rest either.
    await _calls(backend, browser, "stub-b", B, "browser_tabs", action="new")
    had = list(browser.tabs)
    await _leaves(backend, browser, "stub-b")
    assert browser.tabs == had


@pytest.mark.asyncio
async def test_rf_row_59_a_tab_that_came_after_the_last_call_keeps_all(
    tmp_path, monkeypatch, leave_at_once
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    _popup(browser)
    await _leaves(backend, browser, "stub-b")
    assert browser.tabs == ["", B_TAB, B_TAB]


@pytest.mark.asyncio
@pytest.mark.parametrize("close", [{"index": 0}, {}])
async def test_rf_row_59_a_tab_the_chat_closed_is_not_counted(
    tmp_path, monkeypatch, leave_at_once, close
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    await _calls(backend, browser, "stub-b", B, "browser_tabs", action="new")
    await _calls(backend, browser, "stub-b", B, "browser_tabs", action="close", **close)
    assert browser.tabs == ["", B_TAB]
    await _leaves(backend, browser, "stub-b")
    assert browser.tabs == [""]


@pytest.mark.asyncio
async def test_rf_row_59_another_chats_tab_that_goes_meanwhile_shifts_no_close(
    tmp_path, monkeypatch, leave_at_once
):
    """A's page goes between the listing and the check: B's place is then C's."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    await _calls(backend, browser, "stub-c", "dashboard:chat-c")
    c_tab = tab_tenancy.context_name("dashboard:chat-c")
    assert browser.tabs == ["", B_TAB, c_tab]
    browser.after["list"] = lambda: browser.goes(0)
    await _leaves(backend, browser, "stub-b")
    assert browser.tabs == [B_TAB, c_tab]


@pytest.mark.asyncio
@pytest.mark.parametrize("behind", [False, True], ids=["last", "before-another-chats"])
@pytest.mark.parametrize("goes", [[1], [0]], ids=["its-own-page", "an-earlier-page"])
async def test_rf_row_59_a_page_that_goes_right_before_the_close_costs_no_other_chat_its_tab(
    tmp_path, monkeypatch, leave_at_once, behind, goes
):
    """The page closes itself after the check: its number then names the next chat's tab."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    if behind:
        await _calls(backend, browser, "stub-c", "dashboard:chat-c")
    left = [ctx for i, ctx in enumerate(browser.tabs) if i not in goes]
    browser.after["select"] = lambda: [browser.goes(i) for i in goes]
    await _leaves(backend, browser, "stub-b")
    assert browser.tabs == left


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["leaves", "browser_close", "browser_tabs"])
async def test_rf_row_59_a_tab_before_another_chats_closes_once_that_one_is_gone(
    tmp_path, monkeypatch, leave_at_once, how
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    c = ("stub-c", "dashboard:chat-c")
    await _calls(backend, browser, *c)
    had = list(browser.tabs)
    await _leaves(backend, browser, "stub-b")
    assert browser.tabs == had
    if how == "leaves":
        await _leaves(backend, browser, "stub-c")
    else:
        args = {"action": "close"} if how == "browser_tabs" else {"x": 1}
        await _calls(backend, browser, *c, how, **args)
    await browser.until(lambda: B_TAB not in browser.tabs)
    assert browser.tabs == [""]


@pytest.mark.asyncio
@pytest.mark.parametrize("last", ["c", "b"])
async def test_rf_row_59_the_close_leaves_every_other_chat_on_its_tab(
    tmp_path, monkeypatch, leave_at_once, last
):
    """The browser goes to the closed tab's neighbour, here C's second tab; C was on its first."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _started(tmp_path, LAUNCH)
    c = ("stub-c", "dashboard:chat-c")
    await _calls(backend, browser, "stub-a", A)
    await _calls(backend, browser, *c)
    await _calls(backend, browser, *c, "browser_tabs", action="new")
    await _calls(backend, browser, *c, "browser_tabs", action="select", index=0)
    await _calls(backend, browser, "stub-b", B)
    if last == "c":
        await _calls(backend, browser, *c)
    await _leaves(backend, browser, "stub-b")
    assert len(browser.tabs) == 3 and B_TAB not in browser.tabs
    await _calls(backend, browser, *c)
    assert browser.current == 1


@pytest.mark.asyncio
async def test_rf_row_59_a_crashed_tab_of_another_chat_stops_no_close(
    tmp_path, monkeypatch, leave_at_once
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _started(tmp_path, LAUNCH)
    c = ("stub-c", "dashboard:chat-c")
    await _calls(backend, browser, "stub-a", A)
    await _calls(backend, browser, *c)
    await _calls(backend, browser, *c, "browser_tabs", action="new")
    await _calls(backend, browser, "stub-b", B)
    caller_scope.state(backend).tab_active[tab_tenancy.context_name(c[1])] = 0
    real, failed = caller_scope._internal_call, []

    async def crashes(self: Any, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        index = arguments.get("index")
        if arguments["action"] == "select" and browser.tabs[index] != B_TAB:
            failed.append(index)
            raise RuntimeError("Target crashed")
        return await real(self, tool, arguments)

    monkeypatch.setattr(caller_scope, "_internal_call", crashes)
    await _leaves(backend, browser, "stub-b")
    assert failed and B_TAB not in browser.tabs


@pytest.mark.asyncio
@pytest.mark.parametrize("back_at", ["queued", "select"])
async def test_rf_row_59_a_chat_back_before_its_close_runs_keeps_its_page(
    tmp_path, monkeypatch, leave_at_once, back_at
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    await backend.attach_stub("stub-b2")

    def back() -> None:
        caller_scope.state(backend).stub_sessions["stub-b2"] = B

    gate = caller_scope.state(backend).call_gate
    if back_at == "select":
        browser.after["select"] = back
        await _leaves(backend, browser, "stub-b")
    else:  # A's call holds the gate while the close waits behind it
        frame = {"jsonrpc": "2.0", "id": 9, "method": "tools/call"}
        frame["params"] = {"name": "browser_navigate", "arguments": {"url": "http://x"}}
        await backend.forward_from_stub("stub-a", frame, caller=_caller(A))
        await backend.detach_stub("stub-b")
        await async_wait_until(lambda: not _timers(backend), describe=lambda: "timer")
        back()
        await browser.until(lambda: gate.in_flight is None)
    assert browser.tabs == ["", B_TAB]
    assert B not in tab_tenancy_fabric._closing(backend).untold


@pytest.mark.asyncio
@pytest.mark.parametrize("off_at", ["armed", "queued"])
async def test_rf_row_59_tab_calls_switched_off_never_send_the_browsers_own_close(
    tmp_path, monkeypatch, leave_at_once, off_at
):
    """``browser_close`` as sent ends the browser of every chat (``_Browser.answer`` checks)."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    frame = {"jsonrpc": "2.0", "id": 9, "method": "tools/call"}
    frame["params"] = {"name": "browser_navigate", "arguments": {"url": "http://x"}}
    await backend.forward_from_stub("stub-a", frame, caller=_caller(A))
    await backend.detach_stub("stub-b")
    if off_at == "armed":
        caller_scope.set_tab_tenancy(False)
    await async_wait_until(lambda: not _timers(backend), describe=lambda: "timer")
    caller_scope.set_tab_tenancy(False)
    gate = caller_scope.state(backend).call_gate
    await browser.until(lambda: gate.in_flight is None)
    assert browser.tabs == ["", B_TAB]


@pytest.mark.asyncio
@pytest.mark.parametrize("secret", [set(), {"PLAYWRIGHT_MCP_CDP_ENDPOINT"}])
async def test_rf_row_59_a_spawn_notes_whose_browser_it_is(monkeypatch, secret):
    """Read with the names of its secrets, whose values are gone from the env by then."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    key = _pool_key(server="browser")
    backend = _fake_backend(key)
    monkeypatch.setattr(gw, "spawn_backend", AsyncMock(return_value=backend))
    monkeypatch.setattr(gw, "_declared_env_to_forward", lambda _k: {})
    monkeypatch.setattr(
        gw,
        "resolve_secret_uris",
        lambda env, _home: ({**env, **{name: "x" for name in secret}}, set(secret)),
    )
    pool = BackendPool(max_backends=2)
    await gw._acquire_backend(pool, key, lambda _k: (LAUNCH[0], LAUNCH[1:], {"A": "1"}, "/tmp"))
    assert tab_tenancy_fabric._closing(backend).own_browser is not bool(secret)
    await _drain_task(backend._stdout_task)
    await pool.shutdown_all()


@pytest.mark.parametrize(
    "argv, own",
    [
        (["npx", "@playwright/mcp", "--headless"], True),
        (["/usr/bin/node", "/x/node_modules/@playwright/mcp/cli.js", "--headless"], True),
        (["C:\\n\\npx.CMD", "--yes", "@playwright/mcp@0.0.88", "--isolated", "--headless"], True),
        (["playwright-mcp", "--browser=chrome", "--headless", "--no-sandbox"], True),
        (["playwright-mcp", "--executable-path", "/c", "--headless"], True),
        (["playwright-mcp", "--executable-path", "--headless"], False),
        (["playwright-mcp", "--headless", "--user-data-dir"], False),
        (["playwright-mcp", "--headless=false"], False),
        (["playwright-mcp", "--headless", "--bind"], False),
        (["playwright-mcp", "--headless", "--an-option-of-a-later-version"], False),
        (["npx", "@playwright/mcp-other", "--headless"], False),
        (["npx", "-p", "x", "@playwright/mcp", "--headless"], False),
        (["npx"], False),
        (["node", "server.js", "--headless"], False),
        (["node"], False),
        ([], False),
    ],
    ids=str,
)
def test_rf_row_59_only_a_launch_read_in_full_owns_its_browser(argv, own):
    assert (
        tab_tenancy_fabric.starts_its_own_browser(argv, ["PATH", "PWD", "PLAYWRIGHT_BROWSERS_PATH"])
        is own
    )


@pytest.mark.asyncio
async def test_rf_row_59_a_chat_back_after_its_tabs_closed_is_told_once(
    tmp_path, monkeypatch, leave_at_once
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    await _leaves(backend, browser, "stub-b")
    assert browser.tabs == [""]
    inbox = await backend.attach_stub("stub-b2")
    told = []
    for _ in range(2):
        await _calls(backend, browser, "stub-b2", B)
        while not inbox.empty():
            told.append(tab_tenancy_fabric.CLOSED_NOTE in str(inbox.get_nowait()))
    assert told == [True, False]


@pytest.mark.asyncio
async def test_rf_row_59_a_chat_that_comes_back_keeps_its_page(tmp_path, monkeypatch):
    """Its connection ends and another of the same chat attaches, as at a config change."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    due: list[Any] = []
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(
        tab_tenancy_fabric.asyncio,
        "get_running_loop",
        lambda: type("L", (), {"call_later": lambda _s, _d, *a: due.append(a) or _Handle()})(),
    )
    await backend.detach_stub("stub-b")
    monkeypatch.setattr(tab_tenancy_fabric.asyncio, "get_running_loop", lambda: loop)
    await backend.attach_stub("stub-b2")
    await caller_scope.note_caller(backend, "stub-b2", _caller(B))
    listed = browser.listed
    for close, *args in due:
        close(*args)
    await browser.answer()
    assert len(browser.tabs) == 2 and browser.listed == listed and len(due) == 1


class _Handle:
    def cancel(self) -> None:
        return None


@pytest.mark.asyncio
async def test_rf_row_59_a_chat_leaving_a_browser_nobody_used_starts_none(
    tmp_path, monkeypatch, leave_at_once
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _started(tmp_path, LAUNCH)
    await backend.detach_stub("stub-a")
    assert not _timers(backend)
    # Nor does one that called nothing here while another chat browses.
    await _calls(backend, browser, "stub-b", B)
    await caller_scope.note_caller(backend, "stub-c", _caller("dashboard:chat-c"))
    await caller_scope.forget_stub(backend, "stub-c")
    assert not _timers(backend)


@pytest.mark.asyncio
async def test_rf_row_59_off_keeps_a_departed_chats_tabs_as_main(
    tmp_path, monkeypatch, leave_at_once
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    backend, browser = await _browsing(tmp_path)
    await backend.detach_stub("stub-b")
    assert tab_tenancy_fabric._STATE_ATTR not in backend.__dict__
    await browser.answer()
    assert len(browser.tabs) == 2


@pytest.mark.asyncio
async def test_rf_row_59_chats_that_never_come_back_leave_a_bounded_trace(
    tmp_path, monkeypatch, leave_at_once
):
    """A chat that closed its own last tab leaves nothing; the notes owed are capped."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    monkeypatch.setattr(tab_tenancy_fabric, "_UNTOLD_KEPT", 0)
    backend, browser = await _browsing(tmp_path)
    held = tab_tenancy_fabric._closing(backend)
    assert held.opened.get(B) == 1
    await backend.detach_stub("stub-b")
    await browser.until(lambda: B_TAB not in browser.tabs)
    await browser.until(lambda: B not in held.opened)
    assert not held.untold
    held.opened[A] = 1
    pending: Any = type("P", (), {"session_key": A, "tool_name": "browser_tabs"})()
    pending.tool_arguments = {"action": "close"}
    monkeypatch.setattr(caller_scope, "_tab_context", lambda *_a: "ctx")
    tab_tenancy_fabric.called(backend, pending, {"result": {}})
    assert A not in held.opened
