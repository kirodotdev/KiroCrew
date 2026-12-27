"""Searching a large chat again without reading its transcript again.

Message search keeps the searched rows of a large chat in memory
(``message_search_rows.py``); find-in-chat uses the cache an earlier
process left on disk after checking it (``ChatSearchCache.vouched``). Both must
answer exactly what a read of the whole transcript answers.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sqlite3
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import chat_search_cache as csc
from kiro_crew import message_search_rows as msr
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.dashboard import chat_history_cached as chc
from kiro_crew.dashboard import chat_history_search as shs
from kiro_crew.dashboard.handlers import api_sessions_search_messages
from kiro_crew.dashboard.handlers.sessions import message_query
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

needs_fts5 = pytest.mark.skipif(not fts5_available(), reason="SQLite has no FTS5")

KEY = "dashboard:chat-1"
MESSAGES = "/api/sessions/search/messages"
FIND = f"/api/chat/slots/{KEY}/history/search"
WORDS = [
    "plum",
    "quince",
    "retry budget",
    "内存",
    "泄漏",
    "内存泄漏",
    "修复",
    "Straße",
    "#4411",
    "--force",
]
BIG = "tool output " * 40


@pytest.fixture
def log(tmp_path, monkeypatch):
    monkeypatch.setattr(shs, "slot_history_key", lambda slot: slot.key)
    return ConversationLog(base_dir=tmp_path)


@pytest.fixture
def large(monkeypatch):
    """Every chat is past the message cache's budget, as a 50 MB one is."""
    from kiro_crew.history_projection_reads import TranscriptReadProjection

    monkeypatch.setattr(
        TranscriptReadProjection, "_too_big_to_cache", lambda self, key, *, chained: True
    )


def _full_reads(log, monkeypatch) -> list[str]:
    """The keys whose whole corpus was read, one entry a read."""
    seen: list[str] = []
    real = log.read_messages_chained_full

    def spy(key):
        seen.append(key)
        return real(key)

    monkeypatch.setattr(log, "read_messages_chained_full", spy)
    return seen


def _lines(log, key: str) -> list[str]:
    return log._path(key).read_text(encoding="utf-8").splitlines()


def _write(log, key: str, lines: list[str], *, end: str = "\n") -> None:
    """Replace *key*'s transcript the way a save does."""
    path = log._path(key)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + end, encoding="utf-8")
    replace_with_retry(tmp, path)
    log._invalidate_cache(key)


def _say(rng: random.Random) -> str:
    return " ".join(rng.choice([*WORDS, "alpha", "beta", "另外还有"]) for _ in range(6))


def _app(log, request_app: str = "") -> web.Application:
    @web.middleware
    async def caller(request, handler):
        if request_app:
            request["app"] = request_app
        return await handler(request)

    slot = SimpleNamespace(key=KEY, _app="", linked_session_key=KEY, workspace=None)
    slot.is_restricted = False
    slot._history_key = KEY
    app = web.Application(middlewares=[caller])
    app["state"] = SimpleNamespace(conversation_log=log, _slots={KEY: slot}, _chat_pins=[])
    app.router.add_get(MESSAGES, api_sessions_search_messages)
    app.router.add_get("/api/chat/slots/{slot}/history/search", shs.api_chat_slot_history_search)
    return app


async def _get(client, route: str, **params) -> dict:
    resp = await client.get(route, params=params)
    assert resp.status == 200
    return await resp.json()


def _whole(self, key, chain):
    """The whole corpus, read for this search alone."""
    rows = self._log.read_messages_chained_full(key)
    return msr.IndexedRows(list(range(len(rows))), rows)


def _change(log, rng: random.Random, keys: list[str]) -> str:
    """One random change to one chat, of every kind a transcript goes through."""
    key = rng.choice(keys)
    lines = _lines(log, key)
    kind = rng.choice(["append", "edit", "delete", "torn", "trash", "none"])
    row = rng.randrange(1, len(lines))
    if kind == "append":
        log.append(key, rng.choice(["user", "assistant"]), _say(rng))
    elif kind == "edit":
        lines[row] = json.dumps({**json.loads(lines[row]), "content": _say(rng)})
        _write(log, key, lines)
    elif kind == "delete" and len(lines) > 20:
        del lines[row]
        _write(log, key, lines)
    elif kind == "torn":
        torn = json.dumps({"role": "user", "content": _say(rng)})[:-9]
        _write(log, key, [*lines, torn], end="")
        return f"torn {key}"
    elif kind == "trash":
        path = log._path(key)
        away = path.with_suffix(".away")
        replace_with_retry(path, away)
        log._invalidate_cache(key)
        log.search_sessions("plum", 10)
        replace_with_retry(away, path)
        log._invalidate_cache(key)
    return f"{kind} {key}"


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["", "notes"])
async def test_random_searches_answer_what_a_whole_read_answers(log, large, monkeypatch, caller):
    rng = random.Random(4043)
    keys = ["alpha", "beta", "hidden", "theirs", KEY]
    for key in keys:
        for i in range(30):
            role = rng.choice(["user", "assistant", "tool"])
            log.append(key, role, BIG if role == "tool" else _say(rng))
    await asyncio.to_thread(log.update_metadata, "hidden", {"memory_mode": "incognito"})
    # Small enough that an edit lands before the lines read again as well as in them.
    monkeypatch.setattr(csc, "VERIFY_ROWS", 8)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.sessions._app_owns_transcript",
        lambda _log, app, key: key != "theirs",
    )
    kept_read = msr.SearchedRows.read
    found = 0
    async with TestClient(TestServer(_app(log, caller))) as client:
        for step in range(60):
            did = _change(log, rng, keys)
            q = rng.choice(WORDS)
            if rng.random() < 0.3:
                q += " " + rng.choice(WORDS)
            if rng.random() < 0.3:
                q += " -" + rng.choice(["plum", "内存", "alpha"])
            params = {"q": q, "role": rng.choice(["", "user", "assistant"])}
            if not params["role"]:
                del params["role"]
            new = await _get(client, MESSAGES, **params)
            again = await _get(client, MESSAGES, **params)
            with monkeypatch.context() as patch:
                patch.setattr(msr.SearchedRows, "read", _whole)
                old = await _get(client, MESSAGES, **params)
            assert msr.SearchedRows.read is kept_read
            assert new == again == old, (step, did, params)
            found += sum(row["hit_count"] for row in old["results"])
            if did.startswith("torn"):
                key = did.split(" ", 1)[1]
                _write(log, key, _lines(log, key)[:-1])
    assert found > 500


@pytest.mark.asyncio
async def test_a_search_reads_only_the_chat_that_changed(log, large, monkeypatch):
    for key in ("alpha", "beta"):
        log.append(key, "user", "plum one")
    reads = _full_reads(log, monkeypatch)
    async with TestClient(TestServer(_app(log))) as client:
        await _get(client, MESSAGES, q="plum")
        assert sorted(reads) == ["alpha", "beta"]
        await _get(client, MESSAGES, q="plum one")
        assert sorted(reads) == ["alpha", "beta"]
        log.append("beta", "user", "plum two")
        body = await _get(client, MESSAGES, q="plum two")
    assert reads[2:] == ["beta"]
    assert [r["key"] for r in body["results"]] == ["beta"]


def test_an_old_row_edited_outside_this_process_is_read_again(log, large):
    for _ in range(40):
        log.append("alpha", "user", "plum here")
    msr.SearchedRows(log).read("alpha", ["alpha"])
    path = log._path("alpha")
    before = path.stat()
    raw = path.read_bytes().replace(b"plum here", b"pear here", 1)
    path.write_bytes(raw)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))

    assert msr.SearchedRows(log).read("alpha", ["alpha"]).rows[0]["content"] == "pear here"


def test_a_chat_being_written_is_read_whole_once_then_only_its_new_lines(log, large, monkeypatch):
    monkeypatch.setattr(csc, "VERIFY_ROWS", 4)
    for i in range(20):
        log.append("alpha", "user", f"plum {i}")
    reads = _full_reads(log, monkeypatch)
    parsed: list[int] = []
    real = msr._parsed

    def spy(raw):
        rows = real(raw)
        parsed.append(len(rows))
        return rows

    monkeypatch.setattr(msr, "_parsed", spy)

    def found() -> list[tuple[int, str]]:
        got = msr.SearchedRows(log).read("alpha", ["alpha"])
        return [(i, row["content"]) for i, row in zip(got.indexes, got.rows)]

    found()
    log.append("alpha", "user", "pear 20")
    found()
    assert reads == ["alpha", "alpha"]
    parsed.clear()
    for i in range(21, 30):
        log.append("alpha", "assistant", f"pear {i}")
        assert found()[-1] == (i, f"pear {i}")
    assert reads == ["alpha", "alpha"]
    assert sum(parsed) == 9 * 5
    assert [i for i, _ in found()] == list(range(30))

    # The newest line replaced, as a reply being streamed is.
    lines = _lines(log, "alpha")
    lines[-1] = json.dumps({**json.loads(lines[-1]), "content": "quince"})
    _write(log, "alpha", lines)
    assert found()[-1] == (29, "quince")
    assert reads == ["alpha", "alpha"]

    lines[3] = json.dumps({**json.loads(lines[3]), "content": "cherry"})
    _write(log, "alpha", lines)
    assert found()[2] == (2, "cherry")
    assert reads == ["alpha"] * 3


def _keep(log, key: str) -> None:
    log.append(key, "user", "plum one")
    msr.SearchedRows(log).read(key, [key])


def test_a_deleted_chat_leaves_no_text_in_memory(log, large):
    _keep(log, "alpha")
    _keep(log, "beta")
    assert log.delete_session("alpha")
    assert [kept.files[0][0] for _, kept in msr._kept.items()] == ["beta"]


def test_a_chat_moving_to_the_trash_leaves_no_text_in_memory(log, large):
    _keep(log, "alpha")
    csc.drop(log._dir, ["alpha"], trashed=True)
    assert len(msr._kept) == 0
    # A search between that and the move keeps nothing either.
    msr.SearchedRows(log).read("alpha", ["alpha"])
    assert len(msr._kept) == 0
    csc.untrash(log._dir, ["alpha"])
    msr.SearchedRows(log).read("alpha", ["alpha"])
    assert len(msr._kept) == 1


@pytest.mark.parametrize("mode", ["incognito", "temporary"])
def test_a_private_chat_is_never_kept(log, large, mode):
    log.append("alpha", "user", "plum one")
    log.update_metadata("alpha", {"memory_mode": mode})
    assert len(msr.SearchedRows(log).read("alpha", ["alpha"]).rows) == 1
    assert len(msr._kept) == 0


def test_rows_of_a_tab_are_forgotten_with_any_of_its_files(log, large, tmp_path):
    first, later = "dashboard:chat-1-100", "dashboard:chat-2-200"
    log.append(first, "user", "plum one", tab_id="tabchain0001")
    log.append(later, "user", "plum two", tab_id="tabchain0001")
    msr.SearchedRows(log).read(later, log.chained_keys(later))
    msr.forget(tmp_path / "elsewhere", [first])
    assert len(msr._kept) == 1
    msr.forget(log._dir, [first])
    assert len(msr._kept) == 0


def test_a_search_after_the_rows_were_pushed_out_reads_the_file(log, large, monkeypatch):
    _keep(log, "alpha")
    monkeypatch.setattr(msr._kept, "_max_weight", msr._kept.total_weight())
    _keep(log, "beta")
    assert len(msr._kept) == 1
    reads = _full_reads(log, monkeypatch)
    assert msr.SearchedRows(log).read("alpha", ["alpha"]).rows[0]["content"] == "plum one"
    assert reads == ["alpha"]


def test_a_chat_deleted_right_after_its_rows_were_kept_leaves_no_text(log, large, monkeypatch):
    log.append("alpha", "user", "plum one")
    real = msr._leaving

    def deleted_first(leaving_log, *args):
        # The end of a delete that forgot the rows before they were stored.
        log._path("alpha").unlink()
        return real(leaving_log, *args)

    monkeypatch.setattr(msr, "_leaving", deleted_first)
    msr.SearchedRows(log).read("alpha", ["alpha"])
    assert len(msr._kept) == 0


def test_a_file_that_goes_while_it_is_looked_at_leaves_the_full_read(log, large, monkeypatch):
    log.append("alpha", "user", "plum one")

    def gone(*_args):
        raise FileNotFoundError("segment")

    monkeypatch.setattr(msr, "_files", gone)
    assert len(msr.SearchedRows(log).read("alpha", ["alpha"]).rows) == 1
    assert len(msr._kept) == 0


def test_an_archive_segment_that_changed_is_read_again(log, large):
    log.append("alpha", "user", "plum here")
    first = msr._files(log, ["alpha"])
    archive = log._dir / "archive"
    archive.mkdir(exist_ok=True)
    (archive / "alpha__20260101-000000.jsonl").write_text("{}\n", encoding="utf-8")
    assert msr._files(log, ["alpha"]) != first


def test_a_segment_replaced_with_the_same_name_size_and_time_is_read_again(log, large):
    log.append("alpha", "user", "plum here")
    archive = log._dir / "archive"
    archive.mkdir(exist_ok=True)
    segment = archive / "alpha__20260101-000000.jsonl"
    segment.write_text("{}\n", encoding="utf-8")
    was = segment.stat()
    first = msr._files(log, ["alpha"]), csc._archive_digest(log._path("alpha"))
    tmp = archive / "replacement.tmp"
    tmp.write_text("[]\n", encoding="utf-8")
    os.utime(tmp, ns=(was.st_atime_ns, was.st_mtime_ns))
    replace_with_retry(tmp, segment)

    assert msr._files(log, ["alpha"]) != first[0]
    assert csc._archive_digest(log._path("alpha")) != first[1]


def test_the_weight_counts_the_kept_strings_and_the_file_signatures(log, large):
    rows = msr._searched([{"role": "user", "content": "plum", "ts": 5}])
    assert rows.rows == [{"role": "user", "content": "plum"}]
    log.append("alpha", "user", "plum here")
    files = msr._files(log, ["alpha"])
    found = msr._searched(log.read_messages_chained_full("alpha"))
    bare = msr.IndexedRows(found.indexes, [{"role": "user", "content": "plum here"}])
    assert msr._weight(found, files) > msr._weight(bare, files)
    (log._dir / "archive").mkdir(exist_ok=True)
    (log._dir / "archive" / "alpha__20260101-000000.jsonl").write_text("{}\n", encoding="utf-8")
    assert msr._weight(found, msr._files(log, ["alpha"])) > msr._weight(found, files)


def test_a_chat_that_is_not_kept_costs_the_request_nothing(log, large):
    log.append("alpha", "user", "plum one")
    csc.drop(log._dir, ["alpha"], trashed=True)
    request = msr.SearchedRows(log)
    request.read("alpha", ["alpha"])
    assert len(msr._kept) == 0
    assert request._used == 0


def test_a_chat_whose_metadata_cannot_be_read_is_not_kept(log, large, monkeypatch):
    _keep(log, "alpha")
    assert len(msr._kept) == 1
    monkeypatch.setattr(log._read_projection, "_read_metadata_status", lambda key: ({}, False))
    assert len(msr.SearchedRows(log).read("alpha", ["alpha"]).rows) == 1
    assert len(msr._kept) == 0


def test_a_chat_made_private_while_it_is_read_is_not_kept(log, large, monkeypatch):
    log.append("alpha", "user", "plum one")
    private = [False]
    real_status = log._read_projection._read_metadata_status
    real_read = log.read_messages_chained_full

    def status(key):
        metadata, readable = real_status(key)
        return ({**metadata, "memory_mode": "incognito"} if private[0] else metadata), readable

    def racing(key):
        rows = real_read(key)
        private[0] = True
        return rows

    monkeypatch.setattr(log._read_projection, "_read_metadata_status", status)
    monkeypatch.setattr(log, "read_messages_chained_full", racing)
    msr.SearchedRows(log).read("alpha", ["alpha"])
    assert len(msr._kept) == 0


def test_a_kept_chat_that_shrank_below_the_limit_leaves_no_text(log, large, monkeypatch):
    _keep(log, "alpha")
    monkeypatch.setattr(log._read_projection, "_too_big_to_cache", lambda key, *, chained: False)
    assert len(msr.SearchedRows(log).read("alpha", ["alpha"]).rows) == 1
    assert len(msr._kept) == 0


#: What must take a chat's old text out of memory, by the place that writes the file.
#: The first group ends in ``ConversationLog._invalidate_cache`` (``msr.written``); each
#: of the last four calls ``msr.forget`` where it is done.
EVENTS = [
    "channel_incognito",
    "channel_temporary",
    "merged_incognito",
    "merged_temporary",
    "rewritten_line_incognito",
    "saved_incognito",
    "saved_temporary",
    "saved_closed",
    "merged_closed",
    "damaged",
    "deleted",
    "trashed",
    "compacted",
    "rewound",
]
OLD, NEW = "old plum", "new pear"


class _Chat:
    """An open chat with a transcript, and the events that end its old text."""

    def __init__(self, tmp_path):
        from chat_test_helpers import _make_state

        from kiro_crew.dashboard.chat_utils import slot_history_key

        self.state = _make_state(tmp_path)
        self.log = self.state.conversation_log = ConversationLog()
        self.slot = self.state.get_or_create_slot("chat-a")
        self.key = slot_history_key(self.slot)
        self.slot.append("user", OLD)
        self.save()

    def save(self, *args, **kwargs) -> None:
        from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

        assert _save_slot_to_history(self.state, self.slot, *args, **kwargs)

    def search(self) -> None:
        from kiro_crew.dashboard.handlers.sessions_parts.message_search import _private_chats

        msr.SearchedRows(self.log, lambda: _private_chats(self.state)).read(
            self.key, self.log.chained_keys(self.key) or [self.key]
        )

    def do(self, event: str) -> None:
        from kiro_crew.dashboard import chat_utils
        from kiro_crew.messaging import privacy_mode
        from kiro_crew.session_storage_parts.trash_reclaim import _crew_sessions_dir

        how, _, what = event.rpartition("_")
        fields = {"closed": True} if what == "closed" else {"memory_mode": what}
        if how == "channel":
            asyncio.run(privacy_mode._persist_transcript_mode(self.key, what))
        elif how == "merged":
            assert self.log.update_metadata_if(self.key, fields, lambda meta: True)
        elif how == "rewritten_line":
            self.log.update_metadata(self.key, fields)
        elif event == "saved_closed":
            self.save(closed=True)
        elif how == "saved":
            assert chat_utils.tighten_live_slot_memory_mode(self.state, "chat-a", what)
            self.slot.append("user", "more")
            self.save()
        elif event == "damaged":
            _write(self.log, self.key, ["{", *_lines(self.log, self.key)[1:]])
        elif event == "deleted":
            assert self.log.delete_session(self.key)
        elif event == "trashed":
            assert _crew_sessions_dir() == self.log._dir
            csc.drop(_crew_sessions_dir(), [self.log._path(self.key).stem], trashed=True)
            self.log._path(self.key).unlink()
        elif event == "compacted":
            self.log.rewrite_session(self.key, [{"role": "user", "content": NEW}])
        else:
            assert event == "rewound"
            self.save([{"role": "user", "content": NEW, "ts": "2026-01-01"}])

    def old_text(self) -> bool:
        return any(
            OLD in row["content"] for _, kept in msr._kept.items() for row in kept.found.rows
        )


@pytest.mark.parametrize("moment", ["kept", "read_under_way", "read_after_the_drop"])
@pytest.mark.parametrize("event", EVENTS)
def test_no_old_text_stays_in_memory(event, moment, large, tmp_path, monkeypatch):
    chat = _Chat(tmp_path)
    chat.search()
    assert chat.old_text(), "the chat is one that a search keeps"
    if moment == "kept":
        chat.do(event)
    elif moment == "read_under_way":
        # The event runs whole after the search read the file and before it stores.
        msr.clear()
        real, real_keepable = chat.log.read_messages_chained_full, msr._keepable
        looks: list[bool] = []

        def read(key):
            rows = real(key)
            monkeypatch.setattr(chat.log, "read_messages_chained_full", real)
            chat.do(event)
            return rows

        def keepable(*args):
            looks.append(chat.old_text())
            return real_keepable(*args)

        monkeypatch.setattr(chat.log, "read_messages_chained_full", read)
        monkeypatch.setattr(msr, "_keepable", keepable)
        chat.search()
        assert looks == [False, True], "the old rows were stored after the event"
    else:
        # A whole search fits between the drop and the event's last step.
        real_forget = msr.forget
        held: list[bool] = []

        def forget(*args):
            held.append(chat.old_text())
            real_forget(*args)
            assert not chat.old_text()
            if not event.endswith("closed"):  # A search after a close may keep the chat again.
                chat.search()

        monkeypatch.setattr(msr, "forget", forget)
        chat.do(event)
        assert held[0], "the old rows were in memory when the drop came"
    assert not chat.old_text()


@pytest.mark.parametrize("event", ["saved_incognito", "saved_closed", "rewound"])
def test_a_save_that_fails_after_its_write_leaves_no_old_text(event, large, tmp_path):
    chat = _Chat(tmp_path)
    chat.search()
    assert chat.old_text()

    def fails():
        raise RuntimeError("after the write")

    real_save = chat.save

    def save(*args, **kwargs):
        with pytest.raises(RuntimeError, match="after the write"):
            real_save(*args, after_commit_under_lock=fails, **kwargs)

    chat.save = save
    chat.do(event)
    assert not chat.old_text()


def test_a_write_that_leaves_the_chat_open_keeps_its_rows(large, tmp_path):
    chat = _Chat(tmp_path)
    chat.search()
    chat.log.update_metadata(chat.key, {"title": "Plums"})
    chat.log.append(chat.key, "user", "more")
    chat.slot.append("user", "and more")
    chat.save()
    assert chat.old_text()


def test_an_open_tab_that_turned_private_is_not_kept_before_its_file_says_so(large, tmp_path):
    from kiro_crew.dashboard import chat_utils

    chat = _Chat(tmp_path)
    chat.search()
    assert chat.old_text()
    assert chat_utils.tighten_live_slot_memory_mode(chat.state, "chat-a", "incognito")
    chat.search()
    assert not chat.old_text()
    chat.search()
    assert not chat.old_text()


@pytest.mark.asyncio
async def test_a_write_on_the_event_loop_drops_the_rows_without_a_read(log, large, monkeypatch):
    _keep(log, "alpha")
    assert len(msr._kept) == 1
    monkeypatch.setattr(msr, "_open_and_shared", lambda path: pytest.fail("read on the loop"))
    msr.written(log, "alpha")
    assert len(msr._kept) == 0


@pytest.mark.parametrize("first", [None, "", "[]", '{"role": "user"}', "long"])
def test_a_first_line_that_does_not_say_open_drops_the_rows(log, large, first):
    _keep(log, "alpha")
    assert len(msr._kept) == 1
    path = log._path("alpha")
    if first is None:
        path.unlink()
    else:
        if first == "long":
            first = json.dumps({"_type": "metadata", "title": "x" * 70_000})
        path.write_text(first + "\n", encoding="utf-8")
    msr.written(log, "alpha")
    assert len(msr._kept) == 0


def test_a_slack_chat_going_to_the_trash_by_its_bare_file_is_not_kept(log, large):
    bare = "1699999999.000100"
    log.append(bare, "user", "plum one")
    csc.drop(log._dir, [bare], trashed=True)
    msr.SearchedRows(log).read(f"slack:{bare}", [f"slack:{bare}"])
    assert len(msr._kept) == 0


def test_a_slack_chat_in_its_bare_timestamp_file_is_forgotten(log, large):
    bare = "1699999999.000100"
    log.append(bare, "user", "plum one")
    msr.SearchedRows(log).read(f"slack:{bare}", [f"slack:{bare}"])
    assert len(msr._kept) == 1
    msr.forget(log._dir, [f"slack:{bare}"])
    assert len(msr._kept) == 0


def test_a_last_file_with_an_archive_and_only_new_lines_is_read_whole(log, large, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
        patch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
        _plums(log, 20, "alpha")
    assert msr._files(log, ["alpha"])[-1][1], "archive segments"
    reads = _full_reads(log, monkeypatch)
    for word in ("pear", "quince"):
        msr.SearchedRows(log).read("alpha", ["alpha"])
        log.append("alpha", "user", word)
    found = msr.SearchedRows(log).read("alpha", ["alpha"])

    # Each read after a write is a full one: the hash holds none of the file's lines.
    assert reads == ["alpha"] * 3
    assert found.rows[-1]["content"] == "quince"


def test_chats_past_the_budget_do_not_push_out_the_ones_kept(log, large, monkeypatch):
    keys = ["a", "b", "c"]
    for key in keys:
        log.append(key, "user", "plum " * 100)
    one = msr._weight(msr._searched(log.read_messages_chained_full("a")), msr._files(log, ["a"]))
    monkeypatch.setattr(msr, "_TRANSCRIPT_CACHE_MAX_BYTES", one * 5 // 2)
    reads = _full_reads(log, monkeypatch)
    for _ in range(3):
        request = msr.SearchedRows(log)
        for key in keys:
            assert len(request.read(key, [key]).rows) == 1
    # Two fit and stay; only the third is read by every search.
    assert reads == ["a", "b", "c", "c", "c"]


def test_a_chat_written_while_it_is_read_is_not_kept(log, large, monkeypatch):
    log.append("alpha", "user", "plum one")
    real = log.read_messages_chained_full

    def racing(key):
        rows = real(key)
        log.append(key, "user", "plum two")
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(log, "read_messages_chained_full", racing)
        msr.SearchedRows(log).read("alpha", ["alpha"])

    assert len(msr.SearchedRows(log).read("alpha", ["alpha"]).rows) == 2


# -- find in chat, in a new process --------------------------------------------


def _plums(log, n: int, key: str = KEY, **kw) -> None:
    for i in range(n):
        log.append(key, "user", f"plum note {i}", **kw)


def _update(log, key: str = KEY) -> csc.Snapshot:
    return csc.store_for(log._dir).update(log, key, chc.cache_entry)


def _count(log, q: str, key: str = KEY) -> int:
    kw = {"kind": "", "since": None, "until": None, "before": None, "limit": 30}
    store = csc.store_for(log._dir)
    return chc.search_cached(store, _update(log, key), query=message_query(q), **kw)["counts"][""]


def _new_process(log) -> ConversationLog:
    """Forget what this process knows of the cache; the file stays."""
    csc.reset_stores()
    return ConversationLog(base_dir=log._dir)


def _decoded(log, monkeypatch) -> list[int]:
    seen = [0]
    real = log.read_messages_chained_page

    def counted(*args, **kwargs):
        page = real(*args, **kwargs)
        seen[0] += len(page.messages)
        return page

    monkeypatch.setattr(log, "read_messages_chained_page", counted)
    return seen


@needs_fts5
@pytest.mark.asyncio
async def test_a_new_process_answers_from_the_cache_on_disk(log, monkeypatch):
    monkeypatch.setattr(chc, "BUILD_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    _plums(log, csc.VERIFY_ROWS * 2)
    _update(log)
    log = _new_process(log)
    decoded = _decoded(log, monkeypatch)

    def no_scan(*args, **kwargs):
        raise AssertionError("the cache must answer")

    monkeypatch.setattr(shs, "search_history", no_scan)
    async with TestClient(TestServer(_app(log))) as client:
        body = await _get(client, FIND, q="plum")

    assert body["counts"][""] == csc.VERIFY_ROWS * 2
    assert decoded[0] <= csc.VERIFY_ROWS + 1


@needs_fts5
def test_an_old_row_edited_while_no_process_ran_is_found(log):
    _plums(log, csc.VERIFY_ROWS * 2)
    _update(log)
    lines = _lines(log, KEY)
    row = json.loads(lines[40])
    lines[40] = json.dumps({**row, "content": row["content"].replace("plum", "pear")})
    _write(log, KEY, lines)
    log = _new_process(log)

    assert csc.store_for(log._dir).vouched(KEY)
    assert _count(log, "pear") == 1
    assert _count(log, "plum") == csc.VERIFY_ROWS * 2 - 1


@needs_fts5
def test_an_old_row_edited_between_turns_is_found_by_the_next_process(log):
    _plums(log, csc.VERIFY_ROWS * 2)
    _update(log)
    lines = _lines(log, KEY)
    lines[40] = json.dumps({**json.loads(lines[40]), "content": "a cherry instead"})
    _write(log, KEY, lines)
    # Later turns hash on from the bytes this process read; they must not hide the edit.
    for i in range(3):
        log.append(KEY, "assistant", f"quince {i}")
        _update(log)

    assert _count(_new_process(log), "cherry") == 1


@needs_fts5
def test_a_row_edited_after_later_turns_moved_it_out_of_the_window_is_found(log):
    _plums(log, csc.VERIFY_ROWS)
    _update(log)
    _plums(log, csc.VERIFY_ROWS)
    _update(log)
    lines = _lines(log, KEY)
    lines[csc.VERIFY_ROWS - 5] = json.dumps({"role": "user", "content": "a cherry instead"})
    _write(log, KEY, lines)

    assert _count(_new_process(log), "cherry") == 1


@needs_fts5
def test_a_turn_costs_the_bytes_it_added_and_a_new_process_the_whole_file(log, monkeypatch):
    for _ in range(60):
        log.append(KEY, "user", "plum " * 2000)
    _plums(log, csc.VERIFY_ROWS)
    _update(log)
    size = log._path(KEY).stat().st_size
    hashed = [0]
    real = csc.read_span

    def spy(path, generation, old, held=None, **kw):
        out = real(path, generation, old, held, **kw)
        hashed[0] += out[0].span.length - (old.length if held is not None else 0)
        return out

    monkeypatch.setattr(csc, "read_span", spy)
    log.append(KEY, "assistant", "a pear")
    assert _count(log, "pear") == 1
    after_turn, hashed[0] = hashed[0], 0
    _update(_new_process(log))

    assert after_turn < size // 20
    assert hashed[0] > size // 2


@needs_fts5
def test_an_edit_near_the_end_of_an_earlier_file_of_the_tab_is_found(log):
    first, later = "dashboard:chat-1-100", "dashboard:chat-2-200"
    _plums(log, 10, first, tab_id="tabchain0001")
    _plums(log, csc.VERIFY_ROWS + 10, later, tab_id="tabchain0001")
    _update(log, later)
    lines = _lines(log, first)
    lines[-1] = json.dumps({**json.loads(lines[-1]), "content": "a cherry instead"})
    _write(log, first, lines)

    assert _count(_new_process(log), "cherry", later) == 1


@needs_fts5
def test_an_archived_row_edited_while_no_process_ran_is_found(log, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
        patch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
        _plums(log, 20)
    # Enough live rows that the archived ones are older than the rows checked one by one.
    _plums(log, csc.VERIFY_ROWS + 5)
    segments = (log._dir / "archive").glob("*.jsonl")
    [segment] = [p for p in segments if '"plum note 1"' in p.read_text(encoding="utf-8")]
    from kiro_crew.dashboard.archived_prefix import CorpusPages

    csc.store_for(log._dir).update(CorpusPages(log), KEY, chc.cache_entry)
    segment.write_text(
        segment.read_text(encoding="utf-8").replace('"plum note 1"', '"cherry note 1"'),
        encoding="utf-8",
    )
    pages = CorpusPages(_new_process(log))
    snap = csc.store_for(log._dir).update(pages, KEY, chc.cache_entry)
    kw = {"kind": "", "since": None, "until": None, "before": None, "limit": 30}
    body = chc.search_cached(csc.store_for(log._dir), snap, query=message_query("cherry"), **kw)

    assert body["counts"][""] == 1


@needs_fts5
def test_a_search_does_not_wait_for_a_cache_being_built(log):
    _plums(log, 5)
    store = csc.store_for(log._dir)
    seen = []
    real = store._append

    def appended(*args):
        out = real(*args)
        seen.append(store.vouched(KEY))
        return out

    store._append = appended
    _update(log)
    assert seen == [False]
    assert store.vouched(KEY)


@needs_fts5
def test_a_chat_that_was_rotated_is_checked_again_from_then_on(log):
    _plums(log, 5)
    _update(log)
    log.update_metadata(KEY, {"rotation_generation": 1})
    _update(log)

    assert csc.store_for(_new_process(log)._dir).vouched(KEY)


@needs_fts5
def test_a_first_line_that_is_a_message_is_checked_too(log):
    first, later = "dashboard:chat-1-100", "dashboard:chat-2-200"
    _plums(log, 3, first, tab_id="tabchain0001")
    _plums(log, csc.VERIFY_ROWS + 10, later, tab_id="tabchain0001")
    rows = _lines(log, first)[1:]
    path = log._path(first)
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    was, _ = csc.read_span(path, 0, None, last=False)
    path.write_text("\n".join(rows).replace("plum", "pear", 1) + "\n", encoding="utf-8")

    assert csc.read_span(path, 0, was.span, last=False)[1] is False


@needs_fts5
def test_a_cache_that_cannot_be_checked_is_not_used_by_a_new_process(log):
    _plums(log, 5)
    store = csc.store_for(log._dir)
    assert not store.vouched(KEY), "no file"
    _update(log)
    path = store.path(KEY)
    log = _new_process(log)
    assert csc.store_for(log._dir).vouched(KEY)

    csc.reset_stores()
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE meta SET value='null' WHERE name='spans'")
    conn.close()
    assert not csc.store_for(log._dir).vouched(KEY)

    csc.reset_stores()
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version=7")
    conn.close()
    assert not csc.store_for(log._dir).vouched(KEY)


@needs_fts5
def test_rows_that_could_not_be_checked_against_the_files_are_built_again(log):
    _plums(log, 5)
    _update(log)
    store = csc.store_for(log._dir)

    def unchecked(*args):
        raise AssertionError("rows that were not checked must not be verified and kept")

    store._read_spans = lambda *args: (None, False)
    store._verify = unchecked
    log.append(KEY, "assistant", "a pear")

    assert _count(log, "plum") == 5


@needs_fts5
def test_random_edits_never_leave_the_find_cache_behind(log):
    rng = random.Random(4043)
    _plums(log, csc.VERIFY_ROWS + 60)
    for step in range(25):
        did = _change(log, rng, [KEY])
        # An edit no list names (``editable``) is found by the next process.
        if did.split()[0] in ("edit", "delete") or rng.random() < 0.5:
            log = _new_process(log)
        q = rng.choice(["plum", "quince", "内存", "修复"])
        needle = q.casefold()
        want = sum(needle in str(m.get("content", "")).casefold() for m in log.read_messages(KEY))
        assert _count(log, q) == want, (step, did, q)
        if did.startswith("torn"):
            _write(log, KEY, _lines(log, KEY)[:-1])


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["tab_close", "idle_cleanup", "replaced_during_cleanup"])
async def test_a_closed_chat_leaves_no_text_in_memory(path, large, tmp_path, monkeypatch):
    from chat_test_helpers import _make_state
    from slot_close_recreation_race_helpers import _Req

    from kiro_crew.dashboard.chat_handlers import api_chat_slots_cleanup, close_slot
    from kiro_crew.dashboard.chat_utils import slot_history_key

    state = _make_state(tmp_path)
    log = state.conversation_log = ConversationLog()
    slot, other = (state.get_or_create_slot(name) for name in ("chat-a", "chat-b"))
    for key in map(slot_history_key, (slot, other)):
        _keep(log, key)
    assert len(msr._kept) == 2
    if path == "tab_close":
        await close_slot(state, slot, slot.key)
    else:
        if path == "replaced_during_cleanup":
            # A new tab took the name while the old one was saved.
            monkeypatch.setitem(
                api_chat_slots_cleanup.__globals__, "_slot_still_ours", lambda *args: False
            )
        slot.created_at = "2020-01-01T00:00:00+00:00"
        assert (await api_chat_slots_cleanup(_Req(state, slot.key))).status == 200

    assert state.get_slot("chat-a") is None
    [kept] = [kept for _, kept in msr._kept.items()]
    assert kept.files[0][0] == csc._safe_key(slot_history_key(other))
