"""Find in chat in a new process uses the search cache an earlier one left on disk.

It is used only after a check against the whole transcript (``ChatSearchCache.vouched``,
``chat_search_cache.Span``), so it answers exactly what a scan of the chat answers, and
what the process remembers of that check is digests, never the chat's text.
"""

from __future__ import annotations

import json
import os
import random
import sqlite3
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import chat_search_cache as csc
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.dashboard import chat_history_cached as chc
from kiro_crew.dashboard import chat_history_search as shs
from kiro_crew.dashboard.archived_prefix import CorpusPages
from kiro_crew.dashboard.handlers.sessions import message_query
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

needs_fts5 = pytest.mark.skipif(not fts5_available(), reason="SQLite has no FTS5")

KEY = "dashboard:chat-1"
FIND = f"/api/chat/slots/{KEY}/history/search"
WORDS = ["plum", "quince", "内存", "泄漏", "内存泄漏", "修复", "Straße", "#4411"]


@pytest.fixture
def log(tmp_path, monkeypatch):
    monkeypatch.setattr(shs, "slot_history_key", lambda slot: slot.key)
    return ConversationLog(base_dir=tmp_path)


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


def _app(log) -> web.Application:
    slot = SimpleNamespace(key=KEY, _app="", linked_session_key=KEY, workspace=None)
    slot.is_restricted = False
    app = web.Application()
    app["state"] = SimpleNamespace(conversation_log=log, _slots={KEY: slot}, _chat_pins=[])
    app.router.add_get("/api/chat/slots/{slot}/history/search", shs.api_chat_slot_history_search)
    return app


async def _get(client, route: str, **params) -> dict:
    resp = await client.get(route, params=params)
    assert resp.status == 200
    return await resp.json()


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
    # Later turns go on from the digests this process made; they must not hide the edit.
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
    monkeypatch.setattr(csc, "_SPAN_BLOCK_BYTES", 4096)
    for _ in range(60):
        log.append(KEY, "user", "plum " * 2000)
    _plums(log, csc.VERIFY_ROWS)
    _update(log)
    size = log._path(KEY).stat().st_size
    hashed = [0]
    real = csc._digest

    def spy(data):
        hashed[0] += len(data)
        return real(data)

    monkeypatch.setattr(csc, "_digest", spy)
    log.append(KEY, "assistant", "a pear")
    assert _count(log, "pear") == 1
    after_turn, hashed[0] = hashed[0], 0
    _update(_new_process(log))

    assert after_turn < size // 20
    assert hashed[0] > size // 2


@needs_fts5
def test_the_check_keeps_digests_in_memory_and_no_text(log):
    _plums(log, csc.VERIFY_ROWS * 2)
    _update(log)
    _update(_new_process(log))
    [held] = csc.store_for(log._dir)._hashed.values()

    def leaves(value):
        if isinstance(value, (list, tuple)):
            return [leaf for part in value for leaf in leaves(part)]
        return [value]

    [span] = held.spans
    assert span.length > 0 and span.blocks
    assert held.archives == [{}]
    for leaf in leaves(held.spans):
        # A number, or 16 bytes of digest in hex. A hash object would hold its last input.
        assert isinstance(leaf, int) or (len(leaf) == 32 and int(leaf, 16) >= 0), leaf
    assert "plum" not in repr(held)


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


def _archived(log, monkeypatch):
    """A chat whose first rows are in an archive, and the segment that holds row 1."""
    with monkeypatch.context() as patch:
        patch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
        patch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
        _plums(log, 20)
    # Enough live rows that the archived ones are older than the rows checked one by one.
    _plums(log, csc.VERIFY_ROWS + 5)
    segments = (log._dir / "archive").glob("*.jsonl")
    [segment] = [p for p in segments if '"plum note 1"' in p.read_text(encoding="utf-8")]
    return segment


def _put_back(segment, *, in_place: bool) -> None:
    """Other text of the same length at *segment*, with its old modification time."""
    was = segment.stat()
    text = segment.read_text(encoding="utf-8").replace('"plum note 1"', '"pear note 1"')
    target = segment if in_place else segment.with_suffix(".tmp")
    target.write_text(text, encoding="utf-8")
    os.utime(target, ns=(was.st_atime_ns, was.st_mtime_ns))
    if not in_place:
        replace_with_retry(target, segment)
    now = segment.stat()
    assert (now.st_size, now.st_mtime_ns) == (was.st_size, was.st_mtime_ns)


def _count_archived(log, q: str) -> int:
    store = csc.store_for(log._dir)
    snap = store.update(CorpusPages(log), KEY, chc.cache_entry)
    kw = {"kind": "", "since": None, "until": None, "before": None, "limit": 30}
    return chc.search_cached(store, snap, query=message_query(q), **kw)["counts"][""]


@needs_fts5
@pytest.mark.parametrize("in_place", [True, False])
def test_an_archive_put_back_with_its_size_and_time_while_no_process_ran_is_found(
    log, monkeypatch, in_place
):
    segment = _archived(log, monkeypatch)
    assert _count_archived(log, "pear") == 0
    _put_back(segment, in_place=in_place)

    assert _count_archived(_new_process(log), "pear") == 1


@needs_fts5
def test_an_archive_put_back_with_its_size_and_time_is_found_by_the_next_update(log, monkeypatch):
    segment = _archived(log, monkeypatch)
    assert _count_archived(log, "pear") == 0
    _put_back(segment, in_place=False)
    log.append(KEY, "assistant", "a quince")

    # The parsed archive rows this process keeps must not answer for the new segment.
    assert _count_archived(log, "pear") == 1
    assert _count_archived(_new_process(log), "pear") == 1


@needs_fts5
def test_an_archive_copied_elsewhere_keeps_the_cache(log, monkeypatch):
    segment = _archived(log, monkeypatch)
    total = _count_archived(log, "plum")
    away = segment.with_suffix(".tmp")
    away.write_bytes(segment.read_bytes())
    replace_with_retry(away, segment)
    log = _new_process(log)
    store = csc.store_for(log._dir)
    seen = []
    real = store._verify
    monkeypatch.setattr(store, "_verify", lambda *args: seen.append(1) or real(*args))

    assert _count_archived(log, "plum") == total
    assert seen == [1], "verified, not built again"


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


def _rebuilds(log, monkeypatch) -> list[int]:
    """One entry for each time the cache is built from nothing."""
    store, seen = csc.store_for(log._dir), []
    real = store._append

    def appended(key, gen, gens, state, *args):
        if state.total == 0:
            seen.append(1)
        return real(key, gen, gens, state, *args)

    monkeypatch.setattr(store, "_append", appended)
    return seen


def _regenerate(log) -> None:
    """The newest reply gives way to another one, as a rewrite of the file."""
    lines = _lines(log, KEY)
    head = json.loads(lines[0])
    head["rotation_generation"] = int(head.get("rotation_generation") or 0) + 1
    lines[0] = json.dumps(head)
    lines[-1] = json.dumps({"role": "assistant", "content": "a cherry"})
    _write(log, KEY, lines)


@needs_fts5
@pytest.mark.parametrize("restart", [False, True])
def test_a_regenerated_reply_does_not_build_the_cache_again(log, monkeypatch, restart):
    _plums(log, csc.VERIFY_ROWS * 2)
    log.append(KEY, "assistant", "a pear")
    _update(log)
    _regenerate(log)
    if restart:
        log = _new_process(log)
    rebuilds = _rebuilds(log, monkeypatch)

    assert (_count(log, "cherry"), _count(log, "pear")) == (1, 0)
    assert _count(log, "plum") == csc.VERIFY_ROWS * 2
    assert not rebuilds


@needs_fts5
def test_an_old_row_edited_before_a_regenerate_is_found(log):
    _plums(log, csc.VERIFY_ROWS * 2)
    _update(log)
    lines = _lines(log, KEY)
    lines[40] = lines[40].replace("plum", "pear")
    _write(log, KEY, lines)
    _regenerate(log)

    assert _count(log, "pear") == 1
    assert _count(_new_process(log), "pear") == 1


@needs_fts5
@pytest.mark.parametrize("deep", ["[" * 50_000, '{"a":' * 10_000], ids=["list", "object"])
def test_a_first_line_nested_too_deep_does_not_fail_the_search(log, monkeypatch, deep):
    segment = _archived(log, monkeypatch)
    segment.write_text(deep + "\n", encoding="utf-8")
    assert len(csc._segment_digest(segment)) == 32
    with open(segment, "rb") as handle:
        assert csc._rows_start(handle) == 0


@needs_fts5
def test_a_rotation_does_not_build_the_cache_again_in_this_process(log, monkeypatch):
    from kiro_crew import history

    _plums(log, csc.VERIFY_ROWS * 2)
    assert _count_archived(log, "plum") == csc.VERIFY_ROWS * 2
    rebuilds = _rebuilds(log, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(history, "_SESSION_MAX_BYTES", 400)
        patch.setattr(history, "_SESSION_KEEP_LINES", 20)
        log.append(KEY, "assistant", "a quince")
    assert log.rotation_generation(KEY) == 1

    assert _count_archived(log, "plum") == csc.VERIFY_ROWS * 2
    assert _count_archived(log, "quince") == 1
    assert not rebuilds
    # The digests taken after the rotation answer for the next process.
    log = _new_process(log)
    rebuilds = _rebuilds(log, monkeypatch)
    assert _count_archived(log, "quince") == 1
    assert not rebuilds


@needs_fts5
def test_a_chat_that_cannot_be_hashed_is_not_built_again_every_turn(log, monkeypatch):
    _plums(log, csc.VERIFY_ROWS + 5)
    monkeypatch.setattr(csc, "_rows_start", lambda handle: None)
    _update(log)
    rebuilds = _rebuilds(log, monkeypatch)
    log.append(KEY, "assistant", "a quince")

    assert _count(log, "quince") == 1
    assert not rebuilds
    assert not csc.store_for(_new_process(log)._dir).vouched(KEY)


@needs_fts5
def test_a_first_line_that_is_a_message_is_checked_too(log):
    first, later = "dashboard:chat-1-100", "dashboard:chat-2-200"
    _plums(log, 3, first, tab_id="tabchain0001")
    _plums(log, csc.VERIFY_ROWS + 10, later, tab_id="tabchain0001")
    rows = _lines(log, first)[1:]
    path = log._path(first)
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    was, _ = csc.read_span(path, 0, (), None, own=False, last=False)
    path.write_text("\n".join(rows).replace("plum", "pear", 1) + "\n", encoding="utf-8")

    assert csc.read_span(path, 0, (), was, own=False, last=False)[1] is False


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
