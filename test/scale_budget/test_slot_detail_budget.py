"""Budgets for one read of a chat's newest page (``GET /api/chat/slots/{slot}``).

What a request costs on a loaded gateway is its thread hops and its file calls: each of
them gives the interpreter lock away and waits to get it back. So these tests count hops
(``run_in_executor``, which ``asyncio.to_thread`` calls), files opened below the sessions
folder, and stats there. They never look at a clock.

The chat holds more rows than one restored window. Its window is in one of four states:
``pending`` (a sidebar row nobody has read yet), ``loaded`` (the newest rows, a turn saved
since), ``grown`` (every row, as in a chat that has run all day) and ``folded`` (a grown one
that stood idle and let go of its older rows).
"""

from __future__ import annotations

import asyncio
import builtins
import io
import json
import os
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import history_settled
from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard import slot_kept_rows
from kiro_crew.dashboard.chat_persistence_parts import slot_builders
from kiro_crew.dashboard.chat_utils import _history_key_for

from .conftest import harness_fail

pytestmark = pytest.mark.scale_budget

KEY = "chat-1-budget"
#: More than one restored window (500 rows).
ROWS = 620
#: A person's message stands at each of these steps, so a page of 50 rows has one above it
#: that the window holds, and a pending row's page has one that it does not.
PROMPT_EVERY = 120

PLAIN = "limit=50"
#: What the dashboard asks for when a chat opens.
OPENED = "limit=50&cursor=1&page_bytes=1&prompt_above=1"

WINDOWS = ("pending", "loaded", "grown", "folded")

#: One hop reads the page, one renders it and packs the answer.
HOPS = 2
#: Two looks at the archive, before and after the read, and one read of no rows that says
#: which version of the file the page is from. Each look names the chat's files first (one
#: stat of the file), and asks about the folder; the read does that twice, with a stat.
STATS = 8


class Work:
    """Hops, opens and stats made while a request is served."""

    def __init__(self, folder: Path) -> None:
        self._folder = os.fspath(folder)
        self.counting = False
        self.hops: list[str] = []
        self.opened: list[str] = []
        self.stats: list[str] = []
        self.listed: list[str] = []

    def reset(self) -> None:
        self.hops, self.opened, self.stats, self.listed = [], [], [], []

    def _note(self, seen: list[str], path: object) -> None:
        if not self.counting or not isinstance(path, (str, bytes, os.PathLike)):
            return
        text = os.fsdecode(path)
        if text.startswith(self._folder):
            seen.append(text[len(self._folder) :])

    def install(self, monkeypatch: pytest.MonkeyPatch) -> Work:
        def counted(target: Any, name: str, seen: Callable[[], list[str]]) -> None:
            real = getattr(target, name)

            def call(*args: Any, **kwargs: Any) -> Any:
                if args:
                    self._note(seen(), args[0])
                return real(*args, **kwargs)

            monkeypatch.setattr(target, name, call)

        for target in (builtins, io, os):
            counted(target, "open", lambda: self.opened)
        for name in ("stat", "lstat"):
            counted(os, name, lambda: self.stats)
        for name in ("listdir", "scandir"):
            counted(os, name, lambda: self.listed)

        hop = asyncio.BaseEventLoop.run_in_executor

        def run_in_executor(loop: Any, executor: Any, func: Any, *args: Any) -> Any:
            if self.counting:
                # ``asyncio.to_thread`` passes a partial over the copied context.
                called = getattr(func, "args", ()) or (func,)
                self.hops.append(getattr(called[0], "__qualname__", repr(called[0])))
            return hop(loop, executor, func, *args)

        monkeypatch.setattr(asyncio.BaseEventLoop, "run_in_executor", run_in_executor)
        return self

    @web.middleware
    async def middleware(self, request: web.Request, handler: Any) -> web.StreamResponse:
        self.reset()
        self.counting = True
        try:
            return await handler(request)
        finally:
            self.counting = False


def _write_chat(path: Path, rows: int) -> None:
    lines = [json.dumps({"_type": "metadata", "created_at": "2026-01-01T00:00:00+00:00"})]
    for i in range(rows):
        typed = i % PROMPT_EVERY == 0
        row = {
            "role": "user" if typed else "assistant",
            "content": f"{'question' if typed else 'answer'} {i} " + "text " * 40,
            "cls": "msg msg-user" if typed else "msg msg-assistant",
            "ts": f"2026-01-01T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}+00:00",
            "meta": {"mid": f"{i:032x}"},
        }
        lines.append(json.dumps(row))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def _save(state: Any, slot: Any) -> None:
    await asyncio.to_thread(cp._save_slot_to_history, state, slot, force=True)
    slot._dirty = False


async def _restored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, window: str) -> Any:
    """A state whose one chat was restored at start, its window in the state *window*."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(cp, "EAGER_WINDOW_RESTORES", 0)
    # Read long after the last write, in 2096, so what is read may be kept.
    monkeypatch.setattr(history_settled, "now_ns", lambda: 4 * 10**18)
    if window in ("grown", "folded"):
        monkeypatch.setattr(cp, "_WINDOW_ROWS", 10_000)
        monkeypatch.setattr(slot_builders, "_WINDOW_ROWS", 10_000)
    state = _make_state(tmp_path / "sessions")
    monkeypatch.setattr(state, "push_slots_update", lambda *_a, **_k: None)
    _write_chat(state.conversation_log._path(_history_key_for(KEY)), ROWS)
    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": [KEY], "ts": 0.0}), encoding="utf-8"
    )
    await cp.restore_open_slots_async(state)
    slot = state._slots.get(KEY)
    if slot is None or not slot.window_pending:
        harness_fail("the chat was not restored as a row whose window has not loaded")
    if window != "pending":
        slot.load_window()
        slot.append("user", "one more question")
        slot.append("assistant", "one more answer")
        await _save(state, slot)
        slot.append("done", "")
        slot.drain()
    if window == "folded":
        await _save(state, slot)
        if not slot.release_saved_head(500):
            harness_fail("the window did not let go of its older rows")
    return state


@asynccontextmanager
async def _served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, window: str) -> Any:
    """``(state, work, get)``: *get* reads the chat with a query and returns the answer."""
    state = await _restored(tmp_path, monkeypatch, window)
    work = Work(tmp_path / "sessions").install(monkeypatch)
    app = _make_app(state)
    app.middlewares.append(work.middleware)
    async with TestClient(TestServer(app)) as client:

        async def get(query: str, *, status: int = 200) -> dict[str, Any]:
            url = f"/api/chat/slots/{KEY}?{query}"
            resp = await client.get(url, headers={"Accept-Encoding": "gzip"})
            assert resp.status == status
            return await resp.json()

        await _first_read(work, get)
        yield state, work, get


async def _first_read(work: Work, get: Callable[[str], Awaitable[dict[str, Any]]]) -> None:
    """The read that fills what later ones use. It proves the counters reach the code."""
    page = await get(OPENED)
    if len(page["messages"]) != 50 or page["prompt_above"] is None:
        harness_fail("the page is not the chat's newest 50 rows with a prompt above them")
    if not work.hops or not (work.opened or work.stats):
        harness_fail("the counters saw no work at all")


def _echo(cursor: dict[str, Any]) -> str:
    return (
        f"limit=50&page_bytes=1&prompt_above=1"
        f"&from={cursor['from']}&since={cursor['since']}&digest={cursor['digest']}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("window", WINDOWS)
@pytest.mark.parametrize("query", [PLAIN, OPENED], ids=["plain", "opened"])
async def test_an_unchanged_page_opens_no_file(tmp_path, monkeypatch, window, query):
    async with _served(tmp_path, monkeypatch, window) as (_state, work, get):
        before = await get(query)
        again = await get(query)

        assert again == before
        assert work.opened == []
        assert work.listed == []
        assert len(work.hops) <= HOPS, work.hops
        assert len(work.stats) <= STATS, work.stats

        # The same page read from the file takes no more hops.
        slot_kept_rows.clear()
        assert await get(query) == before
        assert work.opened != []
        assert len(work.hops) <= HOPS, work.hops


@pytest.mark.asyncio
@pytest.mark.parametrize("window", WINDOWS)
async def test_a_poll_with_a_cursor_opens_no_file(tmp_path, monkeypatch, window):
    async with _served(tmp_path, monkeypatch, window) as (_state, work, get):
        cursor = (await get(OPENED))["cursor"]
        if window == "pending":
            # It reaches further back than the page before it, and no window holds those rows.
            await get(_echo(cursor))
        delta = await get(_echo(cursor))

        assert delta["delta"] == {"from": cursor["from"], "since": cursor["since"]}
        assert work.opened == []
        assert work.listed == []
        assert len(work.hops) <= HOPS, work.hops
        assert len(work.stats) <= STATS, work.stats


@pytest.mark.asyncio
@pytest.mark.parametrize("window", ["loaded", "grown", "folded"])
async def test_a_row_not_saved_yet_does_not_send_the_read_to_the_file(
    tmp_path, monkeypatch, window
):
    """Every row of a running turn is such a row, and a save comes only every few seconds."""
    async with _served(tmp_path, monkeypatch, window) as (state, work, get):
        cursor = (await get(OPENED))["cursor"]
        state._slots[KEY].append("assistant", "not on disk yet")
        delta = await get(_echo(cursor))

        assert [m["content"] for m in delta["messages"]][-1] == "not on disk yet"
        assert work.opened == []
        assert len(work.hops) <= HOPS, work.hops
        assert len(work.stats) <= STATS, work.stats


def _around(row: int) -> str:
    return f"limit=50&page_bytes=1&prompt_above=1&around={row:032x}"


@pytest.mark.asyncio
@pytest.mark.parametrize("window", WINDOWS)
async def test_the_row_a_page_is_asked_around_is_found_in_the_pages_own_hop(
    tmp_path, monkeypatch, window
):
    """A row of the window, a row from before it, and one that the chat does not have."""
    async with _served(tmp_path, monkeypatch, window) as (_state, work, get):
        for row in (ROWS - 100, 10):
            page = await get(_around(row))
            found = page["messages"][page["around_index"] - page["next_before"]]

            assert found["meta"]["mid"] == f"{row:032x}"
            assert len(work.hops) <= HOPS, work.hops
            assert work.opened == [] or window == "pending" or row == 10
        await get(_around(ROWS), status=404)

        assert len(work.hops) == 1, work.hops


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="a folder's mtime is trusted on posix only")
async def test_other_chats_archives_are_not_listed_again(tmp_path, monkeypatch):
    """A folder of segments is listed once for each time it changes, not once per page."""
    async with _served(tmp_path, monkeypatch, "loaded") as (state, work, get):
        archive = tmp_path / "sessions" / "archive"
        archive.mkdir()
        for i in range(3):
            name = f"dashboard_chat-9-other__2026010{i + 1}T000000.jsonl"
            (archive / name).write_text(
                '{"_type": "archive", "reason": "rotate"}\n', encoding="utf-8"
            )
        os.utime(archive, ns=(10**18, 10**18))
        before = await get(OPENED)
        assert work.listed, "the folder was never looked at"
        again = await get(OPENED)

        assert again == before
        assert work.listed == []
        assert len(work.stats) <= STATS, work.stats
