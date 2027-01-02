"""``GET /api/chat/slots/{slot}?around=<id>``: the page with one row in its middle.

What a row's place is, and what its page must hold, comes from the same route without
``around``: the reader of the whole chat numbers the rows, and ``before`` gives the page that
ends at a place.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import history_row_find
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.desktop_agent_sessions import slot_identity
from kiro_crew.dashboard.display_floor import DISPLAY_FLOOR_KEY
from kiro_crew.dashboard.slot_detail_around import MAX_CHARS, Around
from kiro_crew.history_row_find import FileMoved

NAME = "chat-2-200"
KEY = f"dashboard:{NAME}"
#: The file of the same tab before a restart.
OLDER_KEY = "dashboard:chat-1-100"
TAB = "tabchain0001"


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    # A transcript that is written row by row rotates at about 35 rows and keeps 20.
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 6_000)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 20)
    return _make_state(tmp_path)


# -- chats ------------------------------------------------------------------------------


def _ts(i: int) -> str:
    return f"2026-10-01T00:{i // 60:02d}:{i % 60:02d}.000000+00:00"


def _rows(rng: random.Random, count: int, first: int = 0) -> list[dict]:
    """Rows of which most have an id, and some say the id of another one."""
    rows = []
    for i in range(first, first + count):
        other = f"id-{rng.randrange(first, first + count)}"
        text = rng.choice([other, f'see "{other}" there', f"row {i} " + "x" * rng.randint(1, 90)])
        row: dict[str, Any] = {
            "role": rng.choice(["user", "assistant", "assistant"]),
            "content": text,
            "ts": _ts(i),
        }
        meta = {"parentMid": other} if rng.random() < 0.3 else {}
        if rng.random() < 0.85:
            # A caller can post one id twice, and an id need not be ASCII.
            meta["mid"] = f"id-{i}" if i % 11 else rng.choice([other, f"id-内存-{i}"])
        rows.append({**row, "meta": meta} if meta else row)
    return rows


def _write(state: Any, key: str, rows: list[dict], **head: Any) -> None:
    lines = [{"_type": "metadata", "created_at": "2026-10-01T00:00:00+00:00", **head}, *rows]
    log = state.conversation_log
    text = "".join(json.dumps(line) + "\n" for line in lines)
    log._path(key).write_text(text, encoding="utf-8", newline="")
    log._invalidate_cache(key)
    log.invalidate_tab_id_cache()


def _append(state: Any, key: str, rows: list[dict]) -> None:
    """*rows* written one by one, so the file rotates."""
    for row in rows:
        mid = row.get("meta", {}).get("mid")
        state.conversation_log.append(
            key, row["role"], row["content"], mid=mid, entry=row, tab_id=TAB
        )


def _archives(state: Any) -> int:
    """How many parts of a transcript are in the archive."""
    return len(list((state.conversation_log._dir / "archive").glob("*.jsonl")))


def _add(slot: Any, rows: list[dict]) -> None:
    for row in rows:
        slot.append(
            row["role"],
            row["content"],
            row.get("cls", ""),
            ts=row["ts"],
            broadcast=False,
            meta=row.get("meta"),
            mint_mid=False,
        )
    slot.drain()


def _open(state: Any, rows: list[dict], *, older: int = 0) -> Any:
    """A slot with *rows* in its window, after *older* rows that are on disk alone."""
    slot = state.get_or_create_slot(NAME)
    _add(slot, rows)
    slot._disk_older_count = slot._disk_older_durable_count = older
    slot._resumed_count = slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    return slot


def _card(i: int, **answer: str) -> dict:
    cls = json.dumps({"options": ["allow"], **answer})
    return {
        "role": "permission",
        "content": "may I?",
        "ts": _ts(i),
        "cls": cls,
        "meta": {"mid": f"card-{i}"},
    }


def _wire(role: str, text: str, i: int) -> dict:
    return {"role": role, "content": text, "ts": _ts(i)}


def _in_the_window(state: Any, rng: random.Random) -> None:
    rows = _rows(rng, 40)
    _write(state, KEY, rows)
    _open(state, rows)


def _older_rows_on_disk(state: Any, rng: random.Random) -> None:
    rows = _rows(rng, 60)
    _write(state, KEY, rows)
    _open(state, rows[35:], older=35)


def _several_files(state: Any, rng: random.Random) -> None:
    older, rows = _rows(rng, 30), _rows(rng, 25, first=30)
    _write(state, OLDER_KEY, older, tab_id=TAB)
    _write(state, KEY, rows, tab_id=TAB, created_at="2026-10-02T00:00:00+00:00")
    assert state.conversation_log.chained_keys(KEY) == [OLDER_KEY, KEY]
    _open(state, rows, older=30)


def _rotated(state: Any, rng: random.Random) -> None:
    _append(state, KEY, _rows(rng, 150))
    assert _archives(state) > 1
    _open(state, state.conversation_log.read_messages_chained(KEY))


def _older_file_rotated(state: Any, rng: random.Random) -> None:
    _append(state, OLDER_KEY, _rows(rng, 90))
    _append(state, KEY, _rows(rng, 15, first=90))
    assert _archives(state)
    rows = state.conversation_log.read_messages_chained(KEY)
    _open(state, rows[-15:], older=len(rows) - 15)


def _newer_file_rotated(state: Any, rng: random.Random) -> None:
    """Archived rows between live ones: only the reader of the whole chat can number them."""
    _append(state, OLDER_KEY, _rows(rng, 10))
    _append(state, KEY, _rows(rng, 90, first=10))
    assert _archives(state)
    _open(state, state.conversation_log.read_messages_chained(KEY))


def _with_rows_that_no_page_shows(state: Any, rng: random.Random) -> None:
    """Answered cards and turn ends are in the window alone, and count for no place."""
    rows = _rows(rng, 30)
    _write(state, KEY, rows)
    window = [*rows[:10], _card(10, resolved="allow"), _wire("done", "", 10), *rows[10:20]]
    _open(state, [*window, _wire("done", "", 20), *rows[20:], _card(31)])


def _while_a_turn_runs(state: Any, rng: random.Random) -> None:
    """Many streamed parts are one row, and one without text shows nothing."""
    rows = _rows(rng, 30)
    _write(state, KEY, rows)
    parts = [_wire("chunk", text, 22) for text in ("one ", "two ", "three")]
    window = [*rows[:20], *parts, *rows[20:25], _wire("chunk", "", 25), *rows[25:]]
    _open(state, [*window, *parts])


def _with_rows_not_saved_yet(state: Any, rng: random.Random) -> None:
    rows = _rows(rng, 40)
    _write(state, KEY, [row for i, row in enumerate(rows) if i % 7 and i < 33])
    _open(state, rows)


def _with_rows_of_another_writer(state: Any, rng: random.Random) -> None:
    rows = _rows(rng, 40)
    _write(state, KEY, rows)
    _open(state, [row for i, row in enumerate(rows) if i % 7 and i < 33])


def _rewound(state: Any, rng: random.Random) -> None:
    """The window is cut and goes on with another row. The file is not written yet."""
    rows = _rows(rng, 40)
    _write(state, KEY, rows)
    slot = _open(state, rows)
    slot.messages = list(slot.messages)[:20]
    _add(slot, _rows(rng, 3, first=50))
    slot._pending_rewrite = slot._dirty = True


def _rewound_and_saved(state: Any, rng: random.Random) -> None:
    _rewound(state, rng)
    slot = state._slots[NAME]
    _save_slot_to_history(state, slot, force=True)
    slot._dirty = False


#: A test makes them on a worker thread. Some save or rotate a file, which puts another one in
#: its place, and on the event loop that gets one try when Windows refuses it for a moment.
CHATS = [
    _in_the_window,
    _older_rows_on_disk,
    _several_files,
    _rotated,
    _older_file_rotated,
    _newer_file_rotated,
    _with_rows_that_no_page_shows,
    _while_a_turn_runs,
    _with_rows_not_saved_yet,
    _with_rows_of_another_writer,
    _rewound,
    _rewound_and_saved,
]


# -- requests -----------------------------------------------------------------------------


Ask = Callable[..., Any]


@contextlib.asynccontextmanager
async def _asking(state: Any, app_name: str = "") -> AsyncIterator[Ask]:
    """``await ask(around=..., limit=...)`` gives the JSON of the answer, which has *status*."""

    @web.middleware
    async def as_caller(request: web.Request, handler: Any) -> web.StreamResponse:
        request["app"] = app_name
        return await handler(request)

    app = _make_app(state)
    app.middlewares.insert(0, as_caller)
    async with TestClient(TestServer(app)) as client:

        async def ask(status: int = 200, **query: Any) -> dict:
            async with client.get(f"/api/chat/slots/{NAME}", params=query) as resp:
                assert resp.status == status, (query, await resp.text())
                return await resp.json()

        yield ask


async def _all_rows(ask: Ask, monkeypatch: pytest.MonkeyPatch) -> list[dict | None]:
    """The chat's rows as the reader of the whole chat has them, None for one that shows nothing."""
    with monkeypatch.context() as whole:
        whole.setattr("kiro_crew.dashboard.archived_prefix.count", lambda *_args: None)
        page = await ask(limit=500)
        rows: list[dict | None] = page["messages"]
        assert page["next_before"] == 0
        if len(rows) < page["total"]:
            pages = [await ask(limit=1, before=i + 1) for i in range(page["total"])]
            rows = [one["messages"][0] if one["messages"] else None for one in pages]
    return rows


def _named(rows: list[dict | None]) -> Iterator[tuple[int, str, str]]:
    """Where each row with an id is, its id and its time."""
    for i, row in enumerate(rows):
        meta = row.get("meta") if row else None
        if row and isinstance(meta, dict) and meta.get("mid"):
            yield i, meta["mid"], row["ts"]


def _places(rows: list[dict | None]) -> dict[str, int]:
    """Where the newest row with each id is."""
    return {mid: i for i, mid, _ts in _named(rows)}


def _around(i: int, limit: int, total: int) -> dict[str, int]:
    """The query for the page with row *i* in its middle, without ``around``."""
    return {"limit": limit, "before": min(total, i + (limit + 1) // 2)}


async def _assert_has(ask: Ask, rows: list[dict | None], i: int, limit: int, **names: str) -> None:
    """The page around the row that *names* say is the page around row *i* of *rows*."""
    where = (i, limit, names)
    page = await ask(**names, limit=limit)
    assert page.pop("around_index") == i, where
    shown = page["messages"]
    assert shown[i - page["next_before"]] == rows[i], where
    plain = await ask(**_around(i, limit, len(rows)))
    if None not in rows[plain["next_before"] : i]:
        assert page == plain, where
    else:
        # The reader counts from the first row it has, so none before the row shows nothing.
        assert page["next_before"] > plain["next_before"], where
        assert shown == plain["messages"][-len(shown) :], where


# -- where a row is -----------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(2))
@pytest.mark.parametrize("chat", CHATS)
async def test_a_row_is_in_the_middle_of_its_page_by_its_id_else_by_its_time(
    state: Any, monkeypatch: pytest.MonkeyPatch, chat: Callable[..., None], seed: int
) -> None:
    rng = random.Random(seed)
    await asyncio.to_thread(chat, state, rng)
    async with _asking(state) as ask:
        rows = await _all_rows(ask, monkeypatch)
        places = _places(rows)
        assert len(places) > 15
        with_time = {(mid, ts): i for i, mid, ts in _named(rows)}
        for (mid, ts), i in with_time.items():
            if places[mid] == i:
                # The id goes before the time of a row that does not have it.
                ts = rng.choice([ts, _ts(0), ""])
                i = with_time.get((mid, ts), i)
            limit = rng.choice([1, 2, 5, 8, 500])
            await _assert_has(ask, rows, i, limit, around=mid, around_ts=ts)
        first: dict[str, int] = {}
        for i, row in enumerate(rows):
            if row and row.get("ts"):
                first.setdefault(row["ts"], i)
        for ts, i in rng.sample(sorted(first.items()), 15):
            names = rng.choice([{}, {"around": ""}, {"around": "nowhere"}])
            await _assert_has(ask, rows, i, rng.choice([1, 5, 8]), **names, around_ts=ts)


def _plain_rows(count: int, size: int = 20) -> list[dict]:
    return [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"row {i} " + "x" * size,
            "ts": _ts(i),
            "meta": {"mid": f"id-{i}"},
        }
        for i in range(count)
    ]


class _NotLoaded:
    """The window of a chat that nobody opened since the start of the gateway."""

    def read(self, _slot: Any) -> Any:
        raise AssertionError("the window was loaded")

    __call__ = read


@pytest.mark.asyncio
@pytest.mark.parametrize("chat", [_in_the_window, _several_files, _rotated])
async def test_a_chat_that_nobody_opened_stays_unloaded(
    state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chat: Callable[..., None]
) -> None:
    rng = random.Random(3)
    await asyncio.to_thread(chat, state, rng)
    async with _asking(state) as ask:
        rows = await _all_rows(ask, monkeypatch)
    later = _make_state(tmp_path)
    later.get_or_create_slot(NAME)._lazy_window = _NotLoaded()
    async with _asking(later) as ask:
        for mid, i in _places(rows).items():
            await _assert_has(ask, rows, i, rng.choice([1, 4]), around=mid)


@pytest.mark.asyncio
async def test_a_gateway_that_keeps_no_history_looks_in_the_window(state: Any) -> None:
    state.conversation_log = None
    _open(state, _plain_rows(9))
    async with _asking(state) as ask:
        page = await ask(around="id-4", limit=3)
        assert (page["around_index"], page["next_before"], len(page["messages"])) == (4, 3, 3)
        assert (await ask(404, around="id-9"))["code"] == "message_not_found"


# -- a row that is not there -----------------------------------------------------------------


NOT_FOUND = {"error": "message not found", "code": "message_not_found"}


@pytest.mark.asyncio
async def test_what_the_chat_does_not_show_is_not_found(state: Any) -> None:
    """Nor is a text that names it, a row of another chat, or a name that is a pattern or a path."""
    rows = _plain_rows(20)
    rows[3]["content"] = "gone-1"
    rows[4]["meta"]["parentMid"] = "gone-1"
    rows[5]["content"] = 'it said "mid": "gone-1"'
    _write(state, KEY, rows, title="gone-1")
    _write(state, "dashboard:other", [{**rows[0], "meta": {"mid": "gone-1"}}])
    _open(state, [*rows, _card(10, resolved="allow"), _wire("chunk", "half a reply", 20)])
    async with _asking(state) as ask:
        for name in ("gone-1", "card-10", "id-", "id-.*", "%", "../" + KEY, KEY, "mid", "user"):
            assert await ask(404, around=name) == NOT_FOUND, name
        for ts in (_ts(3)[:-1], _ts(20)):
            assert await ask(404, around_ts=ts) == NOT_FOUND
        assert await ask(404, around="gone-1", around_ts="x") == NOT_FOUND


@pytest.mark.asyncio
async def test_a_row_that_a_rewind_took_is_not_found(state: Any) -> None:
    rng = random.Random(1)
    await asyncio.to_thread(_rewound_and_saved, state, rng)
    shown = {row["content"] for row in state._slots[NAME].messages}
    async with _asking(state) as ask:
        gone = [row for row in _rows(random.Random(1), 40)[20:] if row["content"] not in shown]
        for row in gone:
            assert await ask(404, around_ts=row["ts"]) == NOT_FOUND
    assert len(gone) > 10


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 4, 50])
async def test_a_row_behind_the_display_floor_answers_like_one_that_is_not_there(
    state: Any, limit: int
) -> None:
    rows = _plain_rows(12)
    _write(state, "cron:report", rows, **{DISPLAY_FLOOR_KEY: _ts(5)})
    _open(state, rows).linked_session_key = "cron:report"
    async with _asking(state) as ask:
        for i in range(6):
            assert await ask(404, around=f"id-{i}", limit=limit) == NOT_FOUND
            assert await ask(404, around_ts=_ts(i), limit=limit) == NOT_FOUND
        for i in range(6, 12):
            page = await ask(around=f"id-{i}", limit=limit)
            plain = await ask(**_around(i, limit, 12))
            assert page.pop("around_index") == i
            assert page == plain
            assert page["messages"][i - page["next_before"]]["content"] == rows[i]["content"]


@pytest.mark.asyncio
async def test_a_link_to_another_conversation_of_the_slot_finds_no_slot(state: Any) -> None:
    rows = _plain_rows(9)
    _write(state, KEY, rows)
    slot = _open(state, rows)
    async with _asking(state) as ask:
        answers = [
            await ask(404, around=mid, identity="0" * 32) for mid in ("id-4", "id-9", "nowhere")
        ]
        assert [one.get("code") for one in answers] == ["slot_not_found"] * 3
        assert await ask(404, around="id-9", identity=slot_identity(slot)) == NOT_FOUND
        assert (await ask(around="id-4", identity=slot_identity(slot)))["around_index"] == 4


# -- who may ask, and what ------------------------------------------------------------------


def _searches(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The thread of every search for a row from here on."""
    threads: list[int] = []
    real = Around.place

    def place(self: Around, *args: Any) -> Any:
        threads.append(threading.get_ident())
        return real(self, *args)

    monkeypatch.setattr(Around, "place", place)
    return threads


@pytest.mark.asyncio
async def test_an_app_learns_nothing_of_a_chat_that_is_not_its_own(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _plain_rows(9)
    _write(state, KEY, rows)
    slot = _open(state, rows)
    searches = _searches(monkeypatch)
    async with _asking(state, "other-app") as ask:
        slot._app = "its-app"
        answers = [await ask(404, **query) for query in ({"around": "id-4"}, {"around": "nowhere"})]
        answers.append(await ask(404, around="x" * 999))
        assert [one.get("code") for one in answers] == ["slot_not_found"] * 3
        assert searches == []
        slot._app = "other-app"
        assert (await ask(around="id-4"))["around_index"] == 4
    assert len(searches) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        {"around": "", "around_ts": ""},
        {"around": "i" * (MAX_CHARS + 1)},
        {"around": "id-1", "around_ts": "t" * (MAX_CHARS + 1)},
        {"around": "id-1", "before": "3"},
        {"around": "id-1", "cursor": "1"},
        {"around": "id-1", "from": "0"},
        {"around": "id-1", "since": "3"},
        {"around": "id-1", "limit": "many"},
    ],
    ids=lambda query: "&".join(f"{name}={value[:9]}" for name, value in query.items()),
)
async def test_a_query_that_names_no_row_is_refused(
    state: Any, monkeypatch: pytest.MonkeyPatch, query: dict[str, str]
) -> None:
    _in_the_window(state, random.Random(0))
    searches = _searches(monkeypatch)
    async with _asking(state) as ask:
        assert (await ask(400, **query))["code"] == "invalid_query_params"
    assert searches == []


@pytest.mark.asyncio
async def test_the_longest_names_and_the_row_limits_hold(state: Any) -> None:
    rows = _plain_rows(600, size=1)
    rows[300]["meta"]["mid"] = "内" * MAX_CHARS
    _write(state, KEY, rows)
    _open(state, rows[500:], older=500)
    async with _asking(state) as ask:
        for limit, sent in [({}, 200), ({"limit": 999}, 500), ({"limit": 7}, 7)]:
            page = await ask(around="内" * MAX_CHARS, **limit)
            assert (page["around_index"], len(page["messages"])) == (300, sent)
            assert page["next_before"] == 300 + (sent + 1) // 2 - sent
        assert (await ask(400, around="id-1", limit=0))["code"] == "limit_out_of_range"


# -- bytes ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_page_past_its_bytes_keeps_the_row_and_those_near_it(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _plain_rows(40, size=1_000)
    _write(state, KEY, rows)
    _open(state, rows)
    async with _asking(state) as ask:
        monkeypatch.setattr(chat_handlers, "SLOT_DETAIL_PAGE_BYTE_BUDGET", 7_000)
        for i in (1, 20, 39):
            page = await ask(around=f"id-{i}", limit=30)
            shown, first = page["messages"], page["next_before"]
            assert page["around_index"] == i
            assert [row["content"] for row in shown] == [
                row["content"] for row in rows[first : first + len(shown)]
            ]
            assert first <= i < first + len(shown)
            assert 5 <= len(shown) and len(json.dumps(shown)) <= 7_000
            assert page["has_more"] is (first > 0)


@pytest.mark.parametrize("seed", range(20))
def test_what_fits_is_the_rows_nearest_to_the_row(seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(50):
        sizes = [rng.choice([None, 1, 10, 60, 400]) for _ in range(rng.randint(1, 12))]
        at = rng.randrange(len(sizes))
        sizes[at] = sizes[at] or 5
        fragments = [None if size is None else "x" * size for size in sizes]
        first, budget = rng.randint(0, 9), rng.choice([0, 50, 300, 2_000])
        around = Around("id", "", 20)
        around.index = first + at

        kept, left_out = around.fit(fragments, first, budget)

        assert kept == fragments[left_out : left_out + len(kept)]
        assert None not in kept[: at - left_out + 1]
        end = left_out + len(kept)
        assert left_out <= at < end

        def size(start: int, stop: int) -> int:
            return sum(len(text) + 2 for text in fragments[start:stop] if text is not None)

        assert size(left_out, end) <= budget or len(kept) == 1
        # Nothing was given up that would still fit, on the side that is not further away.
        if left_out and None not in fragments[left_out - 1 : at] and at - left_out < end - 1 - at:
            assert size(left_out - 1, end) > budget
        if end < len(fragments) and end - 1 - at < at - left_out:
            assert size(left_out, end + 1) > budget


# -- a chat that changes meanwhile ----------------------------------------------------------------


def _full_reads(state: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    real = state.conversation_log.read_messages_chained_full

    def recording(key: str) -> list[dict]:
        calls.append(key)
        return real(key)

    monkeypatch.setattr(state.conversation_log, "read_messages_chained_full", recording)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("gone", [1, 12], ids=["near", "far"])
async def test_a_row_that_moved_since_it_was_found_is_found_again(
    state: Any, monkeypatch: pytest.MonkeyPatch, gone: int
) -> None:
    """Another program takes rows out before it. Its page has it all the same."""
    rows = _plain_rows(60)
    _write(state, KEY, rows)
    _open(state, rows[40:], older=40)
    full_reads = _full_reads(state, monkeypatch)
    real = Around.place

    def place(self: Around, *args: Any) -> Any:
        found = real(self, *args)
        _write(state, KEY, rows[gone:])
        state._slots[NAME]._disk_older_count = 40 - gone
        state._slots[NAME]._disk_older_durable_count = 40 - gone
        return found

    with monkeypatch.context() as moving:
        moving.setattr(Around, "place", place)
        async with _asking(state) as ask:
            page = await ask(around="id-30", limit=4)
    assert page["around_index"] == 30 - gone
    assert page["messages"][30 - gone - page["next_before"]]["content"] == rows[30]["content"]
    assert full_reads == ([KEY] if gone > 2 else [])


@pytest.mark.asyncio
async def test_a_row_in_the_window_is_placed_by_the_rows_of_the_page(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows of another writer come between the window's, where the search does not see them."""
    rows = _plain_rows(60)
    _write(state, KEY, rows)
    _open(state, [row for i, row in enumerate(rows) if i < 20 or i >= 40])
    full_reads = _full_reads(state, monkeypatch)
    async with _asking(state) as ask:
        page = await ask(around="id-50", limit=4)
        assert full_reads == []
        assert page["around_index"] == 50
        assert [row["content"] for row in page["messages"]] == [
            row["content"] for row in rows[48:52]
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [FileMoved("moved"), OSError("gone"), RecursionError()])
async def test_files_that_cannot_be_searched_are_read_as_a_whole(
    state: Any, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    rows = _plain_rows(60)
    _write(state, KEY, rows)
    _open(state, rows[40:], older=40)
    full_reads = _full_reads(state, monkeypatch)
    searched: list[str] = []

    def failing(_log: Any, key: str, _wanted: Any) -> int:
        searched.append(key)
        raise failure

    monkeypatch.setattr(history_row_find, "in_live_files", failing)
    async with _asking(state) as ask:
        page = await ask(around="id-30", limit=4)
        assert page["around_index"] == 30
        assert page["messages"][30 - page["next_before"]]["content"] == rows[30]["content"]
        assert (await ask(around_ts=_ts(31), limit=4))["around_index"] == 31
        assert full_reads == [KEY] * 2
        assert len(searched) == (6 if isinstance(failure, FileMoved) else 2)
        assert await ask(404, around="nowhere") == NOT_FOUND
        # A row in the window needs no file.
        assert (await ask(around="id-50", limit=4))["around_index"] == 50
    assert full_reads == [KEY] * 3


@pytest.mark.asyncio
async def test_a_rotation_between_the_search_and_the_page_loses_no_row(
    state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _plain_rows(70)
    await asyncio.to_thread(_append, state, KEY, rows[:25])
    _open(state, rows[:25])
    real = Around.place

    def place(self: Around, *args: Any) -> Any:
        found = real(self, *args)
        _append(state, KEY, rows[25:])
        return found

    assert not _archives(state)
    async with _asking(state) as ask:
        with monkeypatch.context() as moving:
            moving.setattr(Around, "place", place)
            page = await ask(around="id-12", limit=4)
        assert _archives(state)
        assert page["messages"][12 - page["next_before"]]["content"] == rows[12]["content"]
        assert page["around_index"] == 12
