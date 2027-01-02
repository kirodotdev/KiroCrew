"""The page slot detail makes from what it keeps of a transcript is the page the file gives.

``slot_kept_rows`` keeps what a page took from a chat's file and uses it again while the file
stays as it was. The first test drives generated chats through everything that changes a file
or a window, and compares each page with the one an empty store gives, which is read from the
file. The others pin when rows are kept, how many, and that a kept row is masked for the
person who asks.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import os
import random
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from teammate_caller import enable_teammates, publish_teammate

from kiro_crew import history_line_writes, history_settled, redaction_seams
from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard import prompt_above, read_facts, redaction_audience, slot_kept_rows
from kiro_crew.dashboard.chat_persistence_parts import slot_builders
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.history_cache import _LRUCache, retained_bytes
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import github_classic

NAME = "chat-1-kept"
LIMIT = 7
PLAIN = f"limit={LIMIT}"
OPENED = f"limit={LIMIT}&cursor=1&page_bytes=1&prompt_above=1"
#: What a window of a restored chat holds here, so a page can reach past it.
WINDOW = 12
#: A read at this time (the year 2096) finds every file written long ago.
LONG_AFTER = 4 * 10**18

_CREDENTIAL = github_classic(seed=81)
_TEXTS = (
    "plain",
    "",
    "Grüße aus Köln, 你好世界, \U0001f600 and \u2028 a line separator",
    'quotes " and \\ backslashes \\n and a tab\t',
    f"the token is {_CREDENTIAL}, keep it",
)


@pytest.fixture(autouse=True)
def _homes(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    _floor_monkeypatch.setattr(history_settled, "now_ns", lambda: LONG_AFTER)


class _Chat:
    """One chat, and the seeded steps that change its window or its file."""

    def __init__(self, folder: Path, seed: int) -> None:
        self.folder = folder
        self.rng = random.Random(seed)
        #: A chat whose rows have no ids is merged by their text, so only some seeds get one.
        self.id_less = seed % 3 == 0
        self.key = _history_key_for(NAME)
        self.made = 0
        #: How many rows the last page said the chat has.
        self.total = 0
        #: The ids of the rows that the pages had.
        self.ids: list[str] = []
        #: Pages served around a row.
        self.around = 0
        self.client: TestClient | None = None
        self._start()
        self.slot.append("user", "the first question")

    def _start(self) -> None:
        self.state = _make_state(self.folder / "sessions")
        self.state.push_slots_update = lambda *_a, **_k: None
        self.log = self.state.conversation_log
        self.path = self.log._path(self.key)

    @property
    def slot(self) -> Any:
        return self.state.get_or_create_slot(NAME)

    async def page(self, query: str) -> dict[str, Any]:
        """The chat's page as the dashboard gets it."""
        if self.client is None:
            self.client = TestClient(TestServer(_make_app(self.state)))
            await self.client.start_server()
        resp = await self.client.get(f"/api/chat/slots/{NAME}?{query}")
        page = await resp.json()
        if "around=" in query and resp.status == 404:
            return page  # a step since took the row away
        assert resp.status == 200, page
        self.total = page["total"]
        self.around += "around_index" in page
        ids = [mid for row in page["messages"] if (mid := (row.get("meta") or {}).get("mid"))]
        self.ids.extend(mid for mid in ids if mid not in self.ids)
        return page

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close()
            self.client = None

    def _text(self) -> str:
        self.made += 1
        return f"{self.rng.choice(_TEXTS)} {self.made}"

    def _row_with_id(self) -> dict[str, Any] | None:
        rows = [m for m in self.slot.messages if (m.get("meta") or {}).get("mid")]
        return self.rng.choice(rows[-10:]) if rows else None

    async def say(self) -> None:
        for _ in range(self.rng.randint(1, 4)):
            role = self.rng.choice(["user", "assistant", "assistant", "tool", "system"])
            mint = not (self.id_less and self.rng.random() < 0.2)
            self.slot.append(role, self._text(), mint_mid=mint)

    async def card(self) -> None:
        answered = self.rng.random() < 0.5
        self.slot.append("permission", "allow?", '{"resolved": "allow"}' if answered else "msg")

    async def end_turn(self) -> None:
        self.slot.append("done", "")
        self.slot.drain()

    async def save(self) -> None:
        await asyncio.to_thread(cp._save_slot_to_history, self.state, self.slot, force=True)
        self.slot._dirty = False

    async def edit(self) -> None:
        if (row := self._row_with_id()) is not None:
            self.slot.update_message(row["ts"], content=self._text(), mid=row["meta"]["mid"])

    async def late_result(self) -> None:
        self.slot.append("tool", "Running: make", meta={"tool_call_id": f"call-{self.made}"})
        row = self.slot.messages[-1]
        await self.save()
        self.slot.append("assistant", self._text())
        meta = {**row["meta"], "done": True, "title": self._text()}
        self.slot.update_message(row["ts"], mid=row["meta"]["mid"], meta=meta)

    async def repeat_an_id(self) -> None:
        if (row := self._row_with_id()) is not None:
            self.slot.append("assistant", self._text(), meta={"mid": row["meta"]["mid"]})

    async def another_writer(self) -> None:
        self.log.append(self.key, "assistant", self._text())

    async def another_process(self) -> None:
        """Appends, edits or replaces a row, and no generation of this process moves."""
        if not self.path.exists():
            return
        lines = self.path.read_text(encoding="utf-8").splitlines(keepends=True)
        at = self.rng.randrange(len(lines))
        row = json.loads(lines[at])
        change = self.rng.choice(["append", "edit", "replace"])
        new = {"role": "assistant", "content": self._text(), "meta": {"mid": f"x{self.made}"}}
        if change == "append" or not isinstance(row.get("content"), str):
            lines.append(json.dumps(new) + "\n")
        elif change == "edit":
            lines[at] = json.dumps({**row, "content": row["content"] + " edited"}) + "\n"
        else:
            lines[at] = json.dumps({**new, "ts": row.get("ts", "")}) + "\n"
        self.path.write_text("".join(lines), encoding="utf-8")

    async def rewind(self) -> None:
        """Takes rows back. The file holds them until the next save."""
        rows = self.slot.messages
        if len(rows) > 3:
            self.slot.messages = rows[: -self.rng.randint(1, 3)]
            self.slot._pending_rewrite = True
            self.slot._dirty = True

    async def fold(self) -> None:
        await self.save()
        self.slot.release_saved_head(self.rng.randint(3, WINDOW))

    async def rotate(self) -> None:
        """A save that moves the rows before the window to the archive."""
        await self.fold()
        rows = len(self.log.read_messages(self.key))
        await asyncio.to_thread(self.log.update_metadata, self.key, {"last_consolidated": rows})
        self.slot.append("assistant", self._text())
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
            patch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
            await self.save()

    async def restart(self) -> None:
        """The chat is a sidebar row whose window has not loaded."""
        await self.save()
        await self.close()
        self._start()
        (self.folder / "open_slots.json").write_text(
            json.dumps({"keys": [NAME], "ts": 0.0}), encoding="utf-8"
        )
        await cp.restore_open_slots_async(self.state)

    async def step(self) -> str:
        steps: list[tuple[int, Callable[[], Awaitable[None]]]] = [
            (8, self.say),
            (6, self.save),
            (2, self.card),
            (2, self.end_turn),
            (3, self.edit),
            (2, self.late_result),
            (1, self.repeat_an_id),
            (1, self.another_writer),
            (2, self.another_process),
            (1, self.rewind),
            (2, self.fold),
            (1, self.rotate),
            (4, self.restart),
        ]
        chosen = self.rng.choices([run for _w, run in steps], [weight for weight, _r in steps])[0]
        await chosen()
        return chosen.__name__

    def query(self) -> str:
        if self.rng.random() < 0.6:
            return self.rng.choice([PLAIN, OPENED, OPENED])
        page = f"limit={self.rng.choice([2, LIMIT])}&prompt_above=1"
        if self.ids and self.rng.random() < 0.3:
            return f"{page}&around={self.rng.choice(self.ids)}"
        # An older page: among the rows kept of the newest one, or anywhere before them.
        before = max(1, self.total - self.rng.randint(0, LIMIT))
        if self.rng.random() < 0.5:
            before = self.rng.randint(1, 30)
        return f"{page}&before={before}"


@contextlib.asynccontextmanager
async def _chat(folder: Path, seed: int = 1) -> AsyncIterator[_Chat]:
    chat = _Chat(folder, seed)
    try:
        yield chat
    finally:
        await chat.close()


@contextlib.contextmanager
def _empty_store() -> Iterator[None]:
    """A page asked for in here is read from the file. What was kept stays as it was."""
    with pytest.MonkeyPatch.context() as patch:
        for name in ("_rows", "_prompts"):
            patch.setattr(slot_kept_rows, name, _LRUCache(maxsize=0))
        yield


def _differences(page: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    names = sorted(page.keys() | other.keys())
    return {n: (page.get(n), other.get(n)) for n in names if page.get(n) != other.get(n)}


def _answers(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> list[Any]:
    """What each call of *owner*'s function *name* answers from here on."""
    answers: list[Any] = []
    real = getattr(owner, name)

    def call(*args: Any, **kwargs: Any) -> Any:
        answers.append(real(*args, **kwargs))
        return answers[-1]

    monkeypatch.setattr(owner, name, call)
    return answers


@pytest.mark.asyncio
@pytest.mark.parametrize("off", [True, False], ids=["redaction-off", "redaction-on"])
@pytest.mark.parametrize("seed", range(6))
async def test_every_page_is_the_one_the_file_gives(tmp_path, monkeypatch, seed, off):
    monkeypatch.setattr(redaction_seams, "_redaction_off", off)
    monkeypatch.setattr(cp, "EAGER_WINDOW_RESTORES", 0)
    monkeypatch.setattr(cp, "_WINDOW_ROWS", WINDOW)
    monkeypatch.setattr(slot_builders, "_WINDOW_ROWS", WINDOW)
    from_store = _answers(monkeypatch, slot_kept_rows, "_as_served")
    from_store_unloaded = _answers(monkeypatch, slot_kept_rows, "display_rows")
    as_kept: list[tuple[Any, Any]] = []
    keep = slot_kept_rows._keep
    scan = prompt_above.finish_scan

    def keeping(name: str, kept: Any) -> None:
        as_kept.append((kept.rows, copy.deepcopy(kept.rows)))
        keep(name, kept)

    def scanning(*args: Any) -> Any:
        found = scan(*args)
        as_kept.append((found, copy.deepcopy(found)))
        return found

    monkeypatch.setattr(slot_kept_rows, "_keep", keeping)
    monkeypatch.setattr(prompt_above, "finish_scan", scanning)
    done: list[str] = []
    async with _chat(tmp_path, seed) as chat:
        for _ in range(25):
            for _ in range(chat.rng.randint(1, 3)):
                done.append(await chat.step())
                if done[-1] == "restart":
                    break  # the next step would load the window
            queries = [chat.query(), chat.query()]
            kept = [await chat.page(query) for query in queries * 2]
            read = []
            for query in queries:
                with _empty_store():
                    read.append(await chat.page(query))

            at = (done[-6:], queries)
            assert [_differences(*pair) for pair in zip(kept, read * 2)] == [{}] * 4, at
        assert chat.around, "no page around a row was served"

    assert len([rows for rows in from_store if rows is not None]) > 5, "the store was hardly used"
    assert any(rows is not None for rows in from_store_unloaded), "no page before its window"
    assert all(rows == before for rows, before in as_kept), "a reader changed a kept row"


def _row_reads(chat: _Chat, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The row limit of every read that takes a row from the transcript, from here on."""
    limits: list[int] = []
    real = chat.log.read_messages_chained_page

    def reading(key: str, *, limit: int, **kwargs: Any) -> Any:
        if limit:
            limits.append(limit)
        return real(key, limit=limit, **kwargs)

    monkeypatch.setattr(chat.log, "read_messages_chained_page", reading)
    return limits


def _reads_begin(chat: _Chat, monkeypatch: pytest.MonkeyPatch, *, after_ns: int) -> None:
    """Each read begins *after_ns* after the last write of the chat's file."""

    def now_ns() -> int:
        stat = chat.path.stat()
        return max(stat.st_mtime_ns, stat.st_ctime_ns) + after_ns

    monkeypatch.setattr(history_settled, "now_ns", now_ns)


@pytest.mark.asyncio
@pytest.mark.parametrize("window", ["loaded", "pending"])
@pytest.mark.parametrize(
    ("after_ns", "reads"),
    [(history_settled.SETTLED_NS, 3), (history_settled.SETTLED_NS + 1, 1)],
    ids=["young-file", "settled-file"],
)
async def test_a_file_written_a_moment_ago_is_read_each_time(
    tmp_path, monkeypatch, window, after_ns, reads
):
    """A second write in the same tick of the file system's clock could leave the same stamp."""
    monkeypatch.setattr(cp, "EAGER_WINDOW_RESTORES", 0)
    async with _chat(tmp_path) as chat:
        for _ in range(4):
            await chat.say()
        await (chat.restart() if window == "pending" else chat.save())
        _reads_begin(chat, monkeypatch, after_ns=after_ns)
        limits = _row_reads(chat, monkeypatch)
        pages = [await chat.page(PLAIN) for _ in range(3)]

    assert len(limits) == reads
    assert pages[1:] == pages[:1] * 2


@pytest.mark.asyncio
async def test_an_id_changed_in_the_tick_of_a_save_is_the_one_the_file_has(tmp_path):
    """Another program's write in that tick leaves the file's size and time as the save left them."""
    async with _chat(tmp_path) as chat:
        await chat.save()
        await chat.page(PLAIN)
        chat.slot.append("assistant", "an answer")
        await chat.save()
        stat = chat.path.stat()
        mid = chat.slot.messages[-1]["meta"]["mid"]
        text = chat.path.read_text(encoding="utf-8")
        chat.path.write_text(text.replace(mid, mid[::-1]), encoding="utf-8")
        os.utime(chat.path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        pages = [await chat.page(PLAIN) for _ in range(2)]

    ids = [[row["meta"]["mid"] for row in page["messages"]][1:] for page in pages]
    assert ids == [[mid[::-1], mid]] * 2, "the file's row, and the window's, which no file has"


def test_a_chat_larger_than_its_share_is_not_kept(monkeypatch):
    kept = slot_kept_rows._Kept(0, ("a row's id",) * 50, ())
    for share, left in ((kept.weight - 1, None), (kept.weight, kept)):
        monkeypatch.setattr(slot_kept_rows, "_ENTRY_MAX_BYTES", share)
        slot_kept_rows._keep("chat", kept)
        assert slot_kept_rows._rows.get("chat") is left


def test_an_entry_weighs_all_it_holds():
    """Also the stamp of each file, for a chat that went on through many."""
    files = tuple((f"file {n}", (n,) * 5, n) for n in range(300, 1_300))
    row = {"role": "user", "content": "a question", "meta": {"mid": "m-1"}}
    for kept in (
        slot_kept_rows._Kept(0, ("m-1", row), revision=files),
        slot_kept_rows._Prompt(files, (0, row)),
    ):
        assert kept.weight >= retained_bytes(*(getattr(kept, name) for name in kept.__slots__))


def test_all_chats_together_stay_under_the_bound():
    rng = random.Random(5)
    names = [f"chat {n}" for n in range(60)]
    for _ in range(600):
        rows = tuple(f"m-{rng.random()}" for _ in range(rng.randint(0, 6_000)))
        slot_kept_rows._keep(rng.choice(names), slot_kept_rows._Kept(0, rows, ()))
        held = [kept for name in names if (kept := slot_kept_rows._rows.get(name)) is not None]
        assert sum(kept.weight for kept in held) <= slot_kept_rows._ROWS_MAX_BYTES
    assert 1 < len(held) < len(names), "the bound was never reached"


@pytest.mark.asyncio
async def test_a_kept_prompt_is_found_again_only_after_a_write(tmp_path, monkeypatch):
    """The chat has as many rows as before, so the prompt is at the same place above its page."""
    monkeypatch.setattr(cp, "EAGER_WINDOW_RESTORES", 0)
    async with _chat(tmp_path) as chat:
        for n in range(LIMIT):
            chat.slot.append("assistant", f"row {n}")
        await chat.restart()
        scans = _answers(monkeypatch, prompt_above, "finish_scan")
        pages = [await chat.page(OPENED) for _ in range(3)]
        assert len(scans) == 1
        text = chat.path.read_text(encoding="utf-8")
        chat.path.write_text(text.replace("the first", "another"), encoding="utf-8")
        pages.append(await chat.page(OPENED))

    prompts = [page["prompt_above"]["message"]["content"] for page in pages]
    assert prompts == ["the first question"] * 3 + ["another question"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("old", "new"),
    [("row 3", "row x"), ("the first question", "another question !")],
    ids=["row", "prompt-above"],
)
async def test_what_was_kept_is_read_again_where_a_rewrite_can_hide(
    tmp_path, monkeypatch, old, new
):
    """Windows: a program can write in place and put the old time back, and no stamp moves."""
    clock = ManualClock()
    for module in (read_facts, slot_kept_rows):
        clock.install(monkeypatch, module)
    monkeypatch.setattr(read_facts, "UNSEEN_REWRITE_AGE_S", 60)  # flake-ok: age on a ManualClock
    monkeypatch.setattr(history_line_writes, "change_ns", lambda _stat: 0)
    monkeypatch.setattr(cp, "EAGER_WINDOW_RESTORES", 0)

    async def texts(chat: _Chat) -> list[str]:
        page = await chat.page(OPENED)
        return [row["content"] for row in (page["prompt_above"]["message"], *page["messages"])]

    async with _chat(tmp_path) as chat:
        for n in range(LIMIT):
            chat.slot.append("assistant", f"row {n}")
        await chat.restart()
        shown = [await texts(chat)]
        stat = chat.path.stat()
        chat.path.write_bytes(chat.path.read_bytes().replace(old.encode(), new.encode()))
        os.utime(chat.path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        for seconds in (60, 1):
            clock.advance(seconds)
            shown.append(await texts(chat))

    before = ["the first question", *(f"row {n}" for n in range(LIMIT))]
    assert shown == [before, before, [new if text == old else text for text in before]]


@pytest.mark.asyncio
async def test_an_older_page_leaves_what_was_kept_of_the_newest(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "EAGER_WINDOW_RESTORES", 0)
    async with _chat(tmp_path) as chat:
        for n in range(3 * LIMIT):
            chat.slot.append("assistant", f"row {n}")
        await chat.restart()
        newest = await chat.page(PLAIN)
        limits = _row_reads(chat, monkeypatch)
        await chat.page(f"{PLAIN}&before={LIMIT}")
        assert await chat.page(PLAIN) == newest

    assert limits == [LIMIT]


@pytest.mark.asyncio
@pytest.mark.parametrize("rotated", [False, True])
async def test_a_rotated_chats_window_is_placed_by_the_files_text(tmp_path, rotated):
    """A rotation moves rows out of the file, and the window's oldest row must still be its first.

    When that row has no id, its text is compared with the file's first row
    (``archived_prefix.window_starts_on_disk``), so the window's edited copy of it will not do.
    """
    async with _chat(tmp_path) as chat:
        await chat.save()
        await chat.page(PLAIN)
        (first,) = chat.slot.messages
        chat.slot.update_message(first["ts"], content="edited", mid=first["meta"]["mid"])
        window = [{"role": "user", "content": "a row without an id"}, *chat.slot.messages]
        probe = chat.log.read_messages_chained_page(chat.key, limit=0)
        rows = slot_kept_rows.suffix_rows(chat.log, chat.key, probe, 0, window, rotated=rotated)

    assert [row["content"] for row in rows] == ["the first question" if rotated else "edited"]


@pytest.mark.asyncio
@pytest.mark.parametrize("window", ["loaded", "pending"])
async def test_a_teammate_gets_rows_the_owners_page_kept_masked(
    tmp_path, monkeypatch, _floor_monkeypatch, window
):
    """The store holds the file's own text, whoever asked first. Masking comes after it."""
    enable_teammates(_floor_monkeypatch)
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    monkeypatch.setattr(cp, "EAGER_WINDOW_RESTORES", 0)

    async with _chat(tmp_path) as chat:
        for n in range(LIMIT):
            chat.slot.append("assistant", f"the token is {_CREDENTIAL}, keep it {n}")
        await (chat.restart() if window == "pending" else chat.save())

        async def read_as(teammate: bool) -> str:
            @web.middleware
            async def caller(request: web.Request, handler: Any) -> web.StreamResponse:
                if teammate:
                    publish_teammate(request)
                else:
                    request["user"], request["app"] = "local-app", ""
                return await handler(request)

            app = _make_app(chat.state)
            app.middlewares.insert(0, caller)
            # Where the server chains it: right after the layer that authenticates.
            app.middlewares.insert(2, redaction_audience.redaction_audience_middleware)
            async with TestClient(TestServer(app)) as client:
                resp = await client.get(f"/api/chat/slots/{NAME}?{OPENED}")
                assert resp.status == 200
                return await resp.text()

        assert _CREDENTIAL in await read_as(teammate=False)
        limits = _row_reads(chat, monkeypatch)
        shown = await read_as(teammate=True)
        assert _CREDENTIAL not in shown
        assert shown.count("the token is ") == LIMIT
        assert "the first question" in shown, "the prompt above the page is gone"
        assert _CREDENTIAL in await read_as(teammate=False)
        assert limits == [], "a reader was not answered from the store"
