"""A chat that left a shared browser takes its own tabs with it, and no other chat's.

The browser here answers the tabs tool as playwright-mcp does: one list of tabs, each of
a named context labelled with it, and a listing of a browser with no tab opens one in the
default context first.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from mcp_gateway_backend_coverage_helpers import _frames, _line
from test_mcp_folder_scope import (
    PW_TABS,
    _caller,
    _fresh_folders,
    _shared_crew_off,
    _two_chats,
)

from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.mcp_gateway import backend_caller_scope as caller_scope
from kiro_crew.mcp_gateway import tab_tenancy, tab_tenancy_fabric
from kiro_crew.testing.wait import async_wait_until

__all__ = ["_fresh_folders", "_shared_crew_off"]

A, B = "dashboard:chat-a", "dashboard:chat-b"
_TOOLS = [PW_TABS, {"name": "browser_close"}, {"name": "browser_navigate"}]


class _Browser:
    """Answers each frame *backend* writes; ``tabs`` is each open tab's context, in order."""

    def __init__(self, backend: Any) -> None:
        self.backend = backend
        self.tabs: list[str] = []
        self.current = 0
        self.listed = 0
        self._seen = 0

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
            args = frame["params"].get("arguments") or {}
            action = args.get("action") if frame["params"]["name"] == "browser_tabs" else None
            if action == "new":
                self.tabs.append(args.get("isolatedContext", ""))
                self.current = len(self.tabs) - 1
            elif action == "close":
                del self.tabs[args["index"]]
                self.current = 0
            elif action == "select":
                self.current = args["index"]
            elif action == "list":
                self.listed += 1
                if not self.tabs:
                    self.tabs, self.current = [""], 0
            text = {"content": [{"type": "text", "text": self._listing() if action else "ok"}]}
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


async def _browsing(tmp_path: Path) -> tuple[Any, _Browser]:
    """Chats A and B on one browser, each with a page open."""
    backend, *_ = await _two_chats(tmp_path, _TOOLS)
    browser = _Browser(backend)
    gate = caller_scope.state(backend).call_gate
    for n, (stub, chat) in enumerate((("stub-a", A), ("stub-b", B)), 1):
        await _calls(backend, browser, stub, chat)
        await browser.until(lambda n=n: len(browser.tabs) == n and gate.in_flight is None)
    assert browser.tabs == ["", tab_tenancy.context_name(B)]
    return backend, browser


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stub, left", [("stub-a", [tab_tenancy.context_name(B)]), ("stub-b", [""])]
)
async def test_rf_row_59_a_chat_that_left_closes_its_own_tabs(
    tmp_path, monkeypatch, leave_at_once, stub, left
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    await backend.detach_stub(stub)
    gate = caller_scope.state(backend).call_gate
    await browser.until(lambda: browser.tabs == left and gate.in_flight is None)
    assert not [p for p in backend._pending_requests.values() if p.method == "tools/call"]


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [{}, {"tool": "browser_tabs", "action": "new"}])
async def test_rf_row_59_the_only_chat_of_a_browser_closes_its_page(
    tmp_path, monkeypatch, leave_at_once, call
):
    """The browser itself opened its tab, at the gateway's listing: no tab was made for it."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, *_ = await _two_chats(tmp_path, _TOOLS)
    browser = _Browser(backend)
    await _calls(backend, browser, "stub-a", A, **call)
    assert browser.tabs and caller_scope.state(backend).tab_active == {}
    await backend.detach_stub("stub-a")
    gate = caller_scope.state(backend).call_gate
    await browser.until(lambda: not browser.tabs and gate.in_flight is None)


@pytest.mark.asyncio
async def test_rf_row_59_a_browser_every_chat_left_has_no_tab(tmp_path, monkeypatch, leave_at_once):
    """B's listing opens a tab in the default context again after A, whose it was, had left."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, *_ = await _two_chats(tmp_path, _TOOLS)
    browser = _Browser(backend)
    gate = caller_scope.state(backend).call_gate
    await _calls(backend, browser, "stub-a", A)
    await backend.detach_stub("stub-a")
    await browser.until(lambda: not browser.tabs and gate.in_flight is None)
    await _calls(backend, browser, "stub-b", B)
    assert browser.tabs == ["", tab_tenancy.context_name(B)]
    await backend.detach_stub("stub-b")
    await browser.until(lambda: not browser.tabs and gate.in_flight is None)


@pytest.mark.asyncio
async def test_rf_row_59_a_chat_back_after_its_tabs_closed_is_told_once(
    tmp_path, monkeypatch, leave_at_once
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    backend, browser = await _browsing(tmp_path)
    await backend.detach_stub("stub-b")
    gate = caller_scope.state(backend).call_gate
    await browser.until(lambda: browser.tabs == [""] and gate.in_flight is None)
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
    backend, *_ = await _two_chats(tmp_path, _TOOLS)
    browser = _Browser(backend)
    await backend.detach_stub("stub-a")
    assert not tab_tenancy_fabric._closing(backend).timers
    # Nor does one that called nothing here while another chat browses.
    await _calls(backend, browser, "stub-b", B)
    await caller_scope.note_caller(backend, "stub-c", _caller("dashboard:chat-c"))
    await caller_scope.forget_stub(backend, "stub-c")
    assert not tab_tenancy_fabric._closing(backend).timers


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
