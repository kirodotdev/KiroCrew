"""A read of a chat's newest rows is as full after a size rotation as before it.

A rotation leaves only the newest rows in the live file. In a tool-heavy chat few of
those are messages, so a reader that asked for the newest N messages came back short,
without a word, while the rest sat in the archive.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dynamic_dashboard_cards_helpers import (  # noqa: F401 -- fixtures register by import
    _seeded_session_tree,
    lifecycle_fixture,
)

from kiro_crew import mcp_core
from kiro_crew.context import build_session_replay
from kiro_crew.history import ConversationLog, TranscriptWithheld
from kiro_crew.history_archive_text import rotated_segment_paths
from kiro_crew.history_files import ARCHIVE_SEGMENT_DELIMITER

_KEY = "dashboard:chat-1"
_ROLES = frozenset({"user", "assistant"})
_TURNS = 60
#: Messages left in the live file, behind a run of tool rows.
_LIVE = 4


def _row(i: int, role: str, content: str) -> dict:
    ts = f"2026-12-20T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}+00:00"
    return {"role": role, "content": content, "ts": ts, "meta": {"mid": f"m{i}"}}


def _write(log: ConversationLog, *, drops: tuple[int, ...], memory_mode: str = "") -> list[str]:
    """A saved chat whose size rotations each dropped *drops* rows; its messages, oldest first."""
    rows: list[dict] = []
    for turn in range(_TURNS):
        rows.append(_row(len(rows), "user", f"question {turn}"))
        rows.append(_row(len(rows), "assistant", f"answer {turn}"))
        if turn == _TURNS - _LIVE // 2 - 1:
            rows += [_row(len(rows) + n, "tool", f"step {n}") for n in range(30)]
    # A save rotates only rows the memory consolidation has read.
    head = {"_type": "metadata", "created_at": rows[0]["ts"], "last_consolidated": len(rows)}
    if memory_mode:
        head["memory_mode"] = memory_mode
    path = log._path(_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in [head, *rows]), encoding="utf-8")
    for drop in drops:
        assert log._maybe_rotate(path, _KEY, drop_at_most=drop) == drop
    return [r["content"] for r in rows if r["role"] in _ROLES]


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 1000)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 1)


@pytest.fixture
def log(tmp_path, small) -> ConversationLog:
    return ConversationLog(base_dir=tmp_path / "sessions")


#: Two rotations that leave the last two turns and the tool rows live.
_DROPS = (70, 2 * _TURNS - _LIVE - 70)


def _contents(rows: list[dict]) -> list[str]:
    return [r["content"] for r in rows]


# -- the four callers ---------------------------------------------------------


def test_the_session_history_tool_returns_as_many_messages_as_asked(tmp_path, monkeypatch, log):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")
    said = _write(log, drops=_DROPS)

    out = mcp_core._call_tool_inner("get_chat_session", {"session_key": _KEY})

    assert [s for s in said[-50:] if f" {s}\n" in out + "\n"] == said[-50:]
    assert "could not be read" not in out


@pytest.mark.parametrize("damaged", [False, True])
def test_a_history_search_shows_the_text_it_matched_in_an_archived_row(
    tmp_path, monkeypatch, log, damaged
):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")
    rows = [_row(0, "user", "plan the zebra launch"), _row(1, "assistant", "a launch plan")]
    _write_rows(log, rows + [_row(n, "user", f"launch {n}") for n in range(2, 60)], drop=40)

    def unreadable(*_args):
        raise OSError("the archive")

    if damaged:
        monkeypatch.setattr(ConversationLog, "derive_messages_full", unreadable)
    out = mcp_core._call_tool_inner("search_chat_history", {"query": "zebra launch"})

    assert _KEY.replace(":", "_") in out
    assert ("<<<zebra launch>>>" in out) is not damaged


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["archived", "damaged", "clear"])
async def test_consolidation_checks_the_whole_session_before_it_starts(
    tmp_path, monkeypatch, log, case
):
    """The rows a rotation archived count too, and so does an archive nobody can read."""
    from kiro_crew.history import HistoryConsolidator
    from kiro_crew.memory import MemoryStore

    tool = "read ~/.aws/credentials" if case == "archived" else "ls"
    rows = [_row(0, "tool", tool)]
    rows += [_row(n, "user", f"message {n}") for n in range(1, 60)]
    _write_rows(log, rows, drop=40)
    await asyncio.to_thread(log.append, _KEY, "user", "a new message")
    if case == "damaged":
        _damage(log, 0)
    memory = MemoryStore(workspace=tmp_path / "memory")
    memory.init()
    consolidator = HistoryConsolidator(log=log, memory=memory)
    passes = []

    async def one_pass(key, **_kwargs):
        passes.append(key)

    monkeypatch.setattr(consolidator, "_consolidate", one_pass)

    _total, left, sensitive = await asyncio.to_thread(consolidator._session_end_eligibility, _KEY)
    assert left and sensitive is (case != "clear")
    await consolidator.consolidate_now(_KEY)
    assert passes == ([_KEY] if case == "clear" else [])


@pytest.mark.asyncio
async def test_the_counted_remote_read_returns_as_many_messages_as_asked(log):
    from kiro_crew.dashboard.handlers import api_session_detail

    said = await asyncio.to_thread(_write, log, drops=_DROPS)
    app = web.Application()
    app["state"] = SimpleNamespace(conversation_log=log, _slots={})
    app.router.add_get("/api/sessions/{key}", api_session_detail)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/api/sessions/{_KEY}?exclude_incognito=1&max_messages=50")
        body = await resp.json()

    assert _contents(body) == said[-50:]


@pytest.mark.asyncio
@pytest.mark.parametrize("damaged", [False, True])
async def test_a_session_summary_reads_its_full_window(log, monkeypatch, damaged):
    from kiro_crew.dashboard.handlers.sessions_parts import summaries

    said = await asyncio.to_thread(_write, log, drops=_DROPS)
    if damaged:
        await asyncio.to_thread(_damage, log, -1)
    prompts: list[str] = []

    async def model(_sessions, prompt, **_kw):
        prompts.append(prompt)
        return "A chat about questions"

    monkeypatch.setattr(summaries, "run_bg_oneliner", model)
    await summaries._summarize_one(SimpleNamespace(conversation_log=log, sessions=None), _KEY)

    want = said[-_LIVE:] if damaged else said[-summaries._SUMMARIZE_MSG_LIMIT :]
    assert [s for s in said if f": {s}\n" in prompts[0] + "\n"] == want


@pytest.mark.asyncio
@pytest.mark.parametrize("damaged", [False, True])
async def test_card_evidence_reads_its_full_window(log, lifecycle, monkeypatch, damaged):
    from kiro_crew.dashboard import card_lifecycle

    service, slot, state = lifecycle
    said = await asyncio.to_thread(_write, log, drops=_DROPS)
    if damaged:
        await asyncio.to_thread(_damage, log, -1)
    state.conversation_log = log
    seen: list[list[dict]] = []

    def evidence(messages):
        seen.append(messages)
        return []

    monkeypatch.setattr(card_lifecycle, "_evidence_rows", evidence)
    monkeypatch.setattr(service, "_valid", lambda entry: True)
    entry = SimpleNamespace(key=slot.key, binding=_KEY, published_source=None)
    await service._generate(entry)

    want = said[-_LIVE:] if damaged else said[-card_lifecycle._EVIDENCE_ROWS :]
    assert [m["content"] for m in seen[0] if m["role"] in _ROLES] == want


# -- the other readers of the newest rows -------------------------------------


@pytest.mark.parametrize("live", [None, [{"role": "user", "content": "new", "ts": "2026-12-21"}]])
def test_a_session_replay_carries_the_archived_turns(log, live):
    said = _write(log, drops=_DROPS)

    text = build_session_replay(log, _KEY, pending_messages=live)

    lines = text.split("\n\n")
    want = said + ([] if live is None else ["new"])
    assert [line.split(": ", 1)[1] for line in lines] == want


def test_a_session_replay_stops_at_an_archived_clear(log):
    said = _write(log, drops=())
    path = log._path(_KEY)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    lines.insert(81, json.dumps(_row(80, "user", "/clear")) + "\n")
    path.write_text("".join(lines), encoding="utf-8")
    assert log._maybe_rotate(path, _KEY, drop_at_most=2 * _TURNS - _LIVE) > 80

    text = build_session_replay(log, _KEY)

    assert [line.split(": ", 1)[1] for line in text.split("\n\n")] == said[80:]


def _write_rows(log: ConversationLog, rows: list[dict], *, drop: int = 0, **head) -> None:
    """*rows* saved as the chat *key* of a tab, *drop* of them then moved to its archive."""
    key = head.pop("key", _KEY)
    head = {"_type": "metadata", "created_at": rows[0]["ts"], **head}
    path = log._path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    head["last_consolidated"] = len(rows)
    path.write_text("".join(json.dumps(r) + "\n" for r in [head, *rows]), encoding="utf-8")
    if drop:
        assert log._maybe_rotate(path, key, drop_at_most=drop) == drop


def _long_chat() -> list[dict]:
    """A note, then more messages than a replay carries, each behind a tool row."""
    rows = [_row(0, "user", "first"), _row(1, "inject", "a note")]
    for n in range(600):
        rows += [_row(len(rows), "tool", f"step {n}")]
        rows += [_row(len(rows), "assistant" if n % 2 else "user", f"message {n}")]
    return rows


@pytest.mark.parametrize("site", ["replay", "live window", "recall"])
def test_an_archived_note_keeps_its_own_quota(log, monkeypatch, site):
    from kiro_crew import history_archive_tail
    from kiro_crew.context import _recall_rows, _replay_rows

    def read() -> list[dict]:
        if site == "recall":
            return _recall_rows(log, _KEY, conv_max=20)
        live = [_row(5000, "user", "new")] if site == "live window" else None
        return _replay_rows(log, _KEY, pending_messages=live)

    rows = _long_chat()
    _write_rows(log, rows)
    whole = read()
    assert [r["content"] for r in whole if r["role"] == "inject"] == ["a note"]
    _write_rows(log, rows, drop=len(rows) - 100)
    real, roles = history_archive_tail.segment_rows_newest_first, set()

    def spy(*args, **options):
        for row in real(*args, **options):
            roles.add(row["role"])
            yield row

    monkeypatch.setattr(history_archive_tail, "segment_rows_newest_first", spy)

    assert read() == whole
    # The archive's tool rows are passed over, neither parsed nor held.
    assert "inject" in roles and "tool" not in roles


@pytest.mark.parametrize("site", ["replay", "live window", "recall"])
def test_archived_rotation_notices_change_no_read(log, site):
    from kiro_crew.context import _recall_rows, _replay_rows
    from kiro_crew.session_compaction_methods import ROTATION_NOTICE_META_KEY

    def read() -> list[dict]:
        if site == "recall":
            return _recall_rows(log, _KEY, conv_max=200)
        live = [_row(5000, "user", "new")] if site == "live window" else None
        return _replay_rows(log, _KEY, pending_messages=live)

    rows = []
    for n in range(600):
        rows.append(_row(len(rows), "assistant" if n % 2 else "user", f"message {n}"))
        rows.append(_row(len(rows), "assistant", "rotated"))
        rows[-1]["meta"].update({"kind": "compaction", ROTATION_NOTICE_META_KEY: "soft"})
    _write_rows(log, rows)
    whole = read()
    # A replay leaves the notices out; the recall window gives each one a slot.
    assert ("rotated" in _contents(whole)) == (site == "recall")

    _write_rows(log, rows, drop=len(rows) - 100)

    assert read() == whole


@pytest.mark.parametrize("site", ["replay", "live window", "recall"])
@pytest.mark.parametrize("older", ["nothing", "steer", "inject", "notice"])
def test_what_lies_behind_a_full_conversation_quota(log, site, older):
    from kiro_crew.context import _recall_rows, _replay_rows
    from kiro_crew.session_compaction_methods import ROTATION_NOTICE_META_KEY

    behind = [_row(n, *what) for n, what in enumerate([("user", "too old"), ("assistant", older)])]
    if older == "nothing":
        behind = []  # the quota fills on the oldest row
    elif older == "steer":
        behind[1]["role"] = "user"
        behind[1]["meta"].update({"steer": True, "steerState": "retracted"})
    elif older == "inject":
        behind[1]["role"] = "inject"
    else:
        behind[1]["meta"].update({"kind": "compaction", ROTATION_NOTICE_META_KEY: "soft"})
    count = 499 if site == "live window" else 500
    rows = behind + [_row(10 + n, "user", f"message {n}") for n in range(count)]
    want = [older] * (older == "inject") + [f"message {n}" for n in range(count)]
    live = [_row(5000, "user", "new")] if site == "live window" else None
    if live:
        want.append("new")
    for drop in (0, len(rows) - 100, len(rows) - 1):
        _write_rows(log, rows, drop=drop)
        if site == "recall":
            read = _recall_rows(log, _KEY, conv_max=count)
        else:
            read = _replay_rows(log, _KEY, pending_messages=live)
        assert _contents(read) == want, drop
        for path in rotated_segment_paths(log._dir, log._path(_KEY).stem):
            path.unlink()


@pytest.mark.parametrize(
    ("site", "live_read"),
    [
        ("replay", "read_newest_first"),
        ("live window", "read_oldest_first"),
        ("recall", "read_newest_first"),
        ("lane", "read_messages_chained_tail"),
    ],
)
def test_a_first_rotation_that_lands_before_the_live_read_loses_no_row(
    log, monkeypatch, site, live_read
):
    """The chat had no archive when the reader looked, and has one once it has read."""
    from kiro_crew.context import _recall_rows, _replay_rows
    from kiro_crew.dashboard.handlers.crew_workers import _closed_rows

    def read() -> list[dict]:
        if site == "lane":
            return _closed_rows(SimpleNamespace(conversation_log=log), "chat-1")
        if site == "recall":
            return _recall_rows(log, _KEY, conv_max=20)
        live = [_row(5000, "user", "new")] if site == "live window" else None
        return _replay_rows(log, _KEY, pending_messages=live)

    rows = _long_chat()
    _write_rows(log, rows)
    whole = read()
    assert "a note" in _contents(whole)
    real, rotated = getattr(log, live_read), []

    def rotates_first(*args, **kwargs):
        if not rotated:
            drop = len(rows) - 100
            rotated.append(log._maybe_rotate(log._path(_KEY), _KEY, drop_at_most=drop))
        return real(*args, **kwargs)

    monkeypatch.setattr(log, live_read, rotates_first)

    assert _contents(read()) == _contents(whole)
    assert rotated == [len(rows) - 100]


def test_an_archive_with_no_record_is_not_kept_in_memory(log):
    from kiro_crew.context import _replay_rows
    from kiro_crew.history_archive_text import _record_file

    said = _write(log, drops=_DROPS)
    record = _record_file(log._dir, log._path(_KEY).stem)
    record.unlink()

    rows = _replay_rows(log, _KEY, pending_messages=[_row(5000, "user", "new")])

    assert _contents(rows) == [*said, "new"]
    assert record.exists()
    assert _KEY not in log._read_projection._rotated_cache


def test_only_a_whole_row_of_another_role_is_passed_over_unparsed():
    from kiro_crew.history_archive_tail import other_role

    def line(**row) -> bytes:
        return json.dumps(row).encode()

    tool = line(role="tool", content="x", ts="2026-12-20T00:00:00+00:00")
    assert other_role(tool, _ROLES)
    assert not other_role(line(role="user", content="x", ts="2026-12-20T00:00:00"), _ROLES)
    assert not other_role(line(role="tool", content="x"), _ROLES)
    assert not other_role(line(content="x", role="tool", ts="2026-12-20T00:00:00"), _ROLES)
    assert not other_role(tool[:-5], _ROLES)


def test_a_closed_workers_lane_shows_its_archived_rows(log):
    from kiro_crew.dashboard.handlers.crew_workers import _closed_rows

    _write(log, drops=_DROPS)

    rows = _closed_rows(SimpleNamespace(conversation_log=log), "chat-1")

    assert rows == log.read_messages_chained_full(_KEY)


@pytest.mark.parametrize("found", ["by the index", "partway"])
def test_a_live_record_the_pages_cannot_frame_leaves_the_lane_whole(log, monkeypatch, found):
    """The full reader takes the file from its newest row: none missing, none twice."""
    from kiro_crew.dashboard.handlers import crew_workers
    from kiro_crew.jsonl_util import UnreadableRecord

    _write(log, drops=_DROPS)
    path = log._path(_KEY)
    if found == "by the index":
        last = {**_row(5000, "user", "a\u2028b"), "meta": {"mid": "last"}}
        with open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(last, ensure_ascii=False) + "\n")
    whole = log.read_messages_chained_full(_KEY)
    monkeypatch.setattr("kiro_crew.history_cache._TRANSCRIPT_CACHE_MAX_BYTES", 10)
    reads = log._read_projection
    if found == "partway":
        pages = reads._pages_newest_first

        def breaks(indexed):
            rows = pages(indexed)
            yield next(rows)
            yield next(rows)
            raise UnreadableRecord("a record")

        monkeypatch.setattr(reads, "_pages_newest_first", breaks)

    rows = crew_workers._closed_rows(SimpleNamespace(conversation_log=log), "chat-1")

    assert _contents(rows) == _contents(whole)


def test_a_segment_with_windows_line_ends_passes_its_tool_rows_over(tmp_path):
    from kiro_crew.history_archive_tail import other_role, segment_rows_newest_first

    rows = [_row(0, "user", "one"), _row(1, "tool", "step"), _row(2, "assistant", "two")]
    lines = [json.dumps(r) for r in [{"_type": "archive", "reason": "rotate"}, *rows]]
    path = tmp_path / "segment.jsonl"
    path.write_bytes("".join(line + "\r\n" for line in lines).encode())
    passed = []

    def skip(raw: bytes) -> bool:
        passed.append(other_role(raw, _ROLES))
        return passed[-1]

    assert _contents(list(segment_rows_newest_first(path, skip))) == ["two", "one"]
    assert passed == [False, True, False]


def test_a_closed_workers_lane_puts_its_newest_files_archive_before_an_older_file(log, monkeypatch):
    from kiro_crew.dashboard.handlers import crew_workers

    monkeypatch.setattr(crew_workers, "CLOSED_LANE_ROWS", 60)
    older = [_row(n, "user", f"older {n}") for n in range(80)]
    newer = [_row(100 + n, "user", f"newer {n}") for n in range(50)]
    _write_rows(log, older, key="dashboard:chat-0", tab_id="t")
    _write_rows(log, newer, tab_id="t", drop=40)
    assert log.chained_keys(_KEY) == ["dashboard:chat-0", _KEY]

    rows = crew_workers._closed_rows(SimpleNamespace(conversation_log=log), "chat-1")

    assert _contents(rows) == _contents([*older[-10:], *newer])


def test_a_closed_workers_lane_that_never_rotated_is_read_once(log, monkeypatch):
    from kiro_crew import history_archive_tail
    from kiro_crew.dashboard.handlers.crew_workers import _closed_rows

    _write(log, drops=())
    monkeypatch.setattr(history_archive_tail, "read_newest_first", None)

    rows = _closed_rows(SimpleNamespace(conversation_log=log), "chat-1")

    assert rows == log.read_messages_chained_full(_KEY)


def test_a_loop_finds_its_subject_in_an_archived_row(tmp_path, monkeypatch, log):
    from kiro_crew.autonudge_service import subject

    said = _write(log, drops=_DROPS)
    monkeypatch.setattr("kiro_crew.history.ConversationLog", lambda: log)

    assert [t for t in subject._session_texts("chat-1") if t in said] == said


# -- how the archive is read --------------------------------------------------


def _damage(log: ConversationLog, segment: int) -> None:
    """Break the last row of an archive segment."""
    path = rotated_segment_paths(log._dir, log._path(_KEY).stem)[segment]
    path.write_text(path.read_text(encoding="utf-8")[:-10] + "\n", encoding="utf-8")


def test_the_tail_alone_answers_when_it_is_full(log, monkeypatch):
    from kiro_crew import history_archive_tail

    said = _write(log, drops=_DROPS)

    def refuse(*_a, **_k):
        raise AssertionError("the archive was read")

    monkeypatch.setattr(history_archive_tail, "has_archive", refuse)
    assert _contents(log.derive_recent(_KEY, _LIVE, _ROLES)) == said[-_LIVE:]


def test_a_short_tail_reads_no_older_segment_than_it_needs(log):
    from kiro_crew.history_archive_tail import ArchivedRowsUnreadable

    said = _write(log, drops=_DROPS)
    # The oldest segment is broken, but the newest one completes this read.
    oldest = rotated_segment_paths(log._dir, log._path(_KEY).stem)[0]
    size = oldest.stat()
    text = oldest.read_text(encoding="utf-8")
    oldest.write_text(text[:-10] + "x" * 9 + "\n", encoding="utf-8")
    import os

    os.utime(oldest, ns=(size.st_atime_ns, size.st_mtime_ns))

    assert _contents(log.derive_recent(_KEY, 20, _ROLES)) == said[-20:]
    with pytest.raises(ArchivedRowsUnreadable) as short:
        log.derive_recent(_KEY, 100, _ROLES)
    # Everything newer than the broken row, and nothing across it.
    assert _contents(short.value.rows) == said[70:]


@pytest.mark.parametrize("how", ["listing", "damaged", "cut", "gone", "all gone"])
def test_an_unreadable_archive_is_logged_and_told_to_the_caller(
    tmp_path, monkeypatch, log, caplog, how
):
    from kiro_crew import history_archive_tail
    from kiro_crew.history_archive_tail import ArchivedRowsUnreadable

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")
    said = _write(log, drops=_DROPS)
    segments = rotated_segment_paths(log._dir, log._path(_KEY).stem)
    if how == "listing":
        fail = mock.MagicMock(side_effect=OSError("no listing"))
        monkeypatch.setattr(history_archive_tail, "rotated_segment_paths", fail)
    elif how == "damaged":
        _damage(log, -1)
    elif how == "cut":  # at the end of a row: every line left reads
        segments[-1].write_text("".join(segments[-1].read_text().splitlines(True)[:-1]))
    else:
        for path in segments if how == "all gone" else segments[-1:]:
            path.unlink()

    with caplog.at_level("WARNING", logger="kiro_crew.history"):
        with pytest.raises(ArchivedRowsUnreadable) as short:
            log.derive_recent(_KEY, 50, _ROLES)
    assert _contents(short.value.rows) == said[-_LIVE:]
    assert "could not be read" in caplog.text
    out = mcp_core._call_tool_inner("get_chat_session", {"session_key": _KEY})
    assert "Older messages of this conversation could not be read" in out
    assert f" {said[-1]}" in out


def test_rows_left_in_both_files_are_returned_once(log):
    said = _write(log, drops=_DROPS)
    # A rotation that stopped after the archive was written: its last rows are still live.
    path = log._path(_KEY)
    newest = rotated_segment_paths(log._dir, path.stem)[-1]
    head, *live = path.read_text(encoding="utf-8").splitlines(keepends=True)
    archived = newest.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join([head, *archived[-6:], *live]), encoding="utf-8")

    assert _contents(log.derive_recent(_KEY, 50, _ROLES)) == said[-50:]


def test_a_rotation_during_an_unlocked_read_repeats_no_row(log, monkeypatch):
    from kiro_crew import history_archive_tail

    said = _write(log, drops=_DROPS[:1])
    path = log._path(_KEY)
    real, moves = history_archive_tail.rotated_row_count, []

    def rotate_first(*args):
        if not moves:
            moves.append(log._maybe_rotate(path, _KEY, drop_at_most=_DROPS[1]))
        return real(*args)

    monkeypatch.setattr(history_archive_tail, "rotated_row_count", rotate_first)
    rows = log.recent(_KEY, 100, _ROLES)

    assert moves == [_DROPS[1]]
    assert _contents(rows) == said[-100:]


def test_a_live_file_that_keeps_changing_repeats_no_row(log, monkeypatch):
    from kiro_crew import history_archive_tail

    said = _write(log, drops=_DROPS)
    monkeypatch.setattr(history_archive_tail, "_ATTEMPTS", 0)

    assert _contents(log.recent(_KEY, 50, _ROLES)) == said[-50:]


@pytest.mark.parametrize("mode", ["incognito", "temporary"])
def test_a_restricted_chat_yields_no_archived_row(log, mode):
    _write(log, drops=_DROPS, memory_mode=mode)

    with pytest.raises(TranscriptWithheld):
        log.derive_recent(_KEY, 50, _ROLES)


def test_an_archive_with_no_live_file_yields_nothing(log):
    _write(log, drops=_DROPS)
    log._path(_KEY).unlink()

    assert log.derive_recent(_KEY, 50, _ROLES) == []


def test_a_live_file_past_the_cache_is_read_in_pages(log, monkeypatch):
    said = _write(log, drops=_DROPS)
    monkeypatch.setattr("kiro_crew.history_cache._TRANSCRIPT_CACHE_MAX_BYTES", 10)

    assert _contents(log.recent(_KEY, 50, _ROLES)) == said[-50:]


def test_a_skipped_newest_row_is_skipped_once(log):
    said = _write(log, drops=_DROPS)

    assert _contents(log.recent(_KEY, 50, _ROLES, exclude_last_n=1)) == said[-51:-1]


def test_a_discarded_segment_is_not_read(log):
    said = _write(log, drops=_DROPS)
    stem = log._path(_KEY).stem
    newest = rotated_segment_paths(log._dir, stem)[-1]
    dropped = newest.with_name(f"{stem}{ARCHIVE_SEGMENT_DELIMITER}29990101-000000.jsonl")
    assert not dropped.exists()
    dropped.write_text(
        json.dumps({"_type": "archive", "reason": "compact"})
        + "\n"
        + json.dumps(_row(1, "user", "taken back"))
        + "\n",
        encoding="utf-8",
    )
    assert dropped in rotated_segment_paths(log._dir, stem)

    assert _contents(log.derive_recent(_KEY, 50, _ROLES)) == said[-50:]


def test_an_unchanged_archive_folder_is_listed_once(log, monkeypatch):
    from kiro_crew import history_archive_tail
    from kiro_crew.history_archive_tail import has_archive

    listed = []
    real = os.listdir
    monkeypatch.setattr(os, "listdir", lambda d: listed.append(d) or real(d))
    _write(log, drops=())
    folder = log._path(_KEY).parent / "archive"
    folder.mkdir()
    old = time.time_ns() - 10 * history_archive_tail._SETTLED_NS
    os.utime(folder, ns=(old, old))

    assert [has_archive(log, _KEY) for _ in range(3)] == [False] * 3
    assert listed.count(folder) == (1 if os.name == "posix" else 3)

    # The first rotation is seen by the next read, and a fresh change is not remembered.
    said = _write(log, drops=_DROPS)
    assert _contents(log.recent(_KEY, 50, roles=_ROLES)) == said[-50:]
    assert not has_archive(log, "dashboard:chat-2")
    assert has_archive(log, _KEY)


def _cited(i: int, role: str, content: str) -> dict:
    return {**_row(i, role, content), "source_thread": "dashboard"}


def _asked_then_worked(turns: int, steps: int = 30) -> list[dict]:
    """*turns* questions and answers a session may cite, then *steps* tool rows."""
    rows: list[dict] = []
    for turn in range(turns):
        rows.append(_cited(len(rows), "user", f"question {turn}"))
        rows.append(_cited(len(rows), "assistant", f"answer {turn}"))
    return rows + [_cited(len(rows) + n, "tool", f"step {n}") for n in range(steps)]


@pytest.mark.parametrize("exclude", [0, 7, 45, 200])
@pytest.mark.parametrize("live", [10, 31])
def test_a_session_cites_its_archived_messages(log, live, exclude):
    """Only tool rows left live, or the newest answer too; *exclude* may pass the live rows."""
    rows = _asked_then_worked(20)
    _write_rows(log, rows)
    whole = log.recent_with_provenance(_KEY, max_messages=3, exclude_last_n=exclude)
    assert len(whole) == (0 if exclude == 200 else 3)

    _write_rows(log, rows, drop=len(rows) - live)

    assert log.recent_with_provenance(_KEY, max_messages=3, exclude_last_n=exclude) == whole


def test_messages_that_fill_the_citation_open_no_archive(log, monkeypatch):
    from kiro_crew import history_archive_tail

    rows = _asked_then_worked(20, steps=2)
    _write_rows(log, rows, drop=len(rows) - 8)

    def refuse(*_a, **_k):
        raise AssertionError("the archive was read")

    monkeypatch.setattr(history_archive_tail, "_archived_newest_first", refuse)
    cited = log.recent_with_provenance(_KEY, max_messages=3, exclude_last_n=2)
    assert [c["snippet"] for c in cited] == ["answer 18", "question 19", "answer 19"]


@pytest.mark.parametrize("site", ["cited", "recent"])
def test_rows_past_the_excluded_ones_are_passed_over_unparsed(log, monkeypatch, site):
    """No message to find: the archive is still not parsed whole."""
    from kiro_crew import history_archive_tail

    rows = [_cited(n, "tool", f"step {n}") for n in range(300)]
    if site == "cited":
        rows[:100] = [_row(n, "assistant", f"no source {n}") for n in range(100)]
    _write_rows(log, rows, drop=280)
    real, parsed = history_archive_tail.segment_rows_newest_first, []

    def spy(*args, **options):
        for row in real(*args, **options):
            parsed.append(row["content"])
            yield row

    monkeypatch.setattr(history_archive_tail, "segment_rows_newest_first", spy)

    if site == "cited":
        assert log.recent_with_provenance(_KEY, exclude_last_n=25) == []
    else:
        assert history_archive_tail.recent(log, _KEY, 5, _ROLES, 25)[0] == []
    # The 20 live rows count toward the 25, then 5 archived ones.
    assert parsed == [f"step {n}" for n in range(279, 274, -1)]


def test_an_unreadable_archive_cites_what_was_found(log, caplog):
    rows = _asked_then_worked(20, steps=2)
    _write_rows(log, rows, drop=len(rows) - 3)
    _damage(log, -1)

    with caplog.at_level("WARNING", logger="kiro_crew.history"):
        cited = log.recent_with_provenance(_KEY)

    assert [c["snippet"] for c in cited] == ["answer 19"]
    assert "could not be read" in caplog.text


@pytest.mark.parametrize("rotated", [False, True, "and gone"])
def test_a_chat_whose_speech_is_archived_is_not_said_to_have_none(log, rotated):
    rows = _asked_then_worked(1)
    _write_rows(log, rows if rotated else rows[2:], drop=2 if rotated else 0)
    if rotated == "and gone":
        for path in rotated_segment_paths(log._dir, log._path(_KEY).stem):
            path.unlink()
        assert log.last_speech_row_ts(_KEY) == rows[-1]["ts"]
        return

    preview, _, _, whole = log.last_speech_info(_KEY)

    assert (preview, whole) == ("", not rotated)
    # A buttons check takes a chat whose newest speech it cannot see as moved on.
    assert log.last_speech_row_ts(_KEY) == (rows[-1]["ts"] if rotated else None)


_REQUEST = "audit every page"


def _request(i: int, sender: str) -> dict:
    """A prompt from the chat's owner, from another person or from a Dashboard card."""
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
    from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY

    marks = {"another person": OUTSIDE_TEXT_META_KEY, "card": CARD_ORIGIN_META_KEY}
    row = _row(i, "user", _REQUEST)
    if sender in marks:
        row["meta"][marks[sender]] = True
    return row


def _two_files(log: ConversationLog, older: list[dict], newer: list[dict], *, drop=(0, 0)) -> None:
    """The tab ``chat-1`` of two files, *drop* rows of each moved to its archive."""
    _write_rows(log, older, key="dashboard:chat-0", drop=drop[0], tab_id="tab", closed=True)
    _write_rows(log, newer, drop=drop[1], tab_id="tab")
    assert log.chained_keys(_KEY) == ["dashboard:chat-0", _KEY]


def _tools(start: int, count: int) -> list[dict]:
    return [_row(start + n, "tool", f"read page {n}") for n in range(count)]


def _segments_a_second_apart(monkeypatch) -> None:
    """A segment's name is its second, and one that is gone frees it for the next."""
    from datetime import datetime, timedelta

    seconds = iter(range(100))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 1) + timedelta(seconds=next(seconds))

    monkeypatch.setattr("kiro_crew.history.datetime", Clock)


def _steered(row: dict) -> bool:
    return bool(row["meta"].get("steer"))


async def _continue(
    state,
    monkeypatch,
    window: list[bool] | None = [],  # noqa: B006
    meanwhile: Callable[[], object] | None = None,
) -> dict:
    """The queue entry a Continue of the reopened tab ``chat-1`` makes.

    *window* says of each user row its window holds whether it is a steer. *meanwhile*
    runs once the tab is open, before the Continue.
    """
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history

    monkeypatch.setattr(chat_handlers, "sel", MagicMock())
    monkeypatch.setattr(chat_handlers, "_start_next_queued_turn", AsyncMock(return_value=True))
    slot = await asyncio.to_thread(_rehydrate_slot_from_history, state, "chat-1")
    if window is not None:
        assert [_steered(m) for m in slot.messages if m["role"] == "user"] == window
    if meanwhile is not None:
        await asyncio.to_thread(meanwhile)
    await chat_handlers.continue_slot_turn(
        state, slot, directive_user_origin=True, directive_owner_origin=True
    )
    (entry,) = list(slot._queue)
    return entry


def _limits(entry: dict) -> tuple[bool, bool, bool]:
    """Whether *entry* runs as a card's, as another person's, and as the owner's."""
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
    from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY

    meta = entry["meta"]
    return (
        bool(meta.get(CARD_ORIGIN_META_KEY)),
        bool(meta[OUTSIDE_TEXT_META_KEY]),
        bool(entry.get("_directive_owner_origin")),
    )


_LIMITS = {
    "owner": (False, False, True),
    "another person": (False, True, False),
    "card": (True, False, False),
}
_STRICT = (True, True, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("files", [1, 2])
@pytest.mark.parametrize("steps", [600, 100])
@pytest.mark.parametrize("sender", list(_LIMITS))
async def test_a_continue_keeps_the_limits_of_its_archived_request(
    tmp_path, monkeypatch, small, sender, steps, files
):
    """More live rows than the window holds, or all of them in it. The older file of a
    tab of two holds a live prompt of another kind, which is not the request."""
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    other = _request(0, "card" if sender == "owner" else "owner")
    rows = [_row(2, "assistant", "before"), _request(3, sender), *_tools(4, steps)]
    rows.append(_row(4 + steps, "assistant", "so far"))
    if files == 1:
        _write_rows(state.conversation_log, rows, drop=2)
    else:
        _two_files(state.conversation_log, [other, _row(1, "assistant", "ok")], rows, drop=(0, 2))

    assert _limits(await _continue(state, monkeypatch)) == _LIMITS[sender]


@pytest.mark.asyncio
@pytest.mark.parametrize("files", [1, 2])
async def test_a_continue_whose_archived_request_cannot_be_read_takes_every_limit(
    tmp_path, monkeypatch, small, files
):
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    log = state.conversation_log
    rows = [_row(2, "assistant", "before"), _request(3, "owner"), *_tools(4, 100)]
    rows.append(_row(104, "assistant", "so far"))
    if files == 1:
        _write_rows(log, rows, drop=2)
    else:
        _two_files(log, [_request(0, "owner"), _row(1, "assistant", "ok")], rows, drop=(0, 2))
    _damage(log, -1)

    assert _limits(await _continue(state, monkeypatch)) == _STRICT


def _marks(log: ConversationLog, before: int) -> tuple[bool, bool]:
    from kiro_crew.dashboard.archived_prefix import older_request_marks

    marks = older_request_marks(log, _KEY, before, "", SimpleNamespace(key="s"), {})
    return marks.is_card(), marks.is_outside()


def test_an_archived_request_between_the_windows_own_rows_is_not_passed_over(log):
    """The window reaches into the older file; the newer file's archive lies inside it."""
    older = [_request(0, "owner"), *_tools(1, 5)]
    _two_files(log, older, [_request(6, "card"), *_tools(7, 10)], drop=(0, 1))

    assert _marks(log, 3) == (True, False)


def _rotate(log: ConversationLog, drop: int) -> None:
    assert log._maybe_rotate(log._path(_KEY), _KEY, drop_at_most=drop) == drop


def test_a_rotation_during_the_request_lookup_starts_it_again(log, monkeypatch):
    """The rows to pass were counted before it; passed after it, they reach the request."""
    older = [_request(0, "owner"), _request(1, "card"), *_tools(2, 15)]
    _two_files(log, older, _tools(17, 60), drop=(1, 0))
    real, rotated = ConversationLog.read_messages_chained_page, []

    def page(self, *args, **kwargs):
        found = real(self, *args, **kwargs)
        if not rotated:
            rotated.append(True)
            _rotate(log, 50)
        return found

    monkeypatch.setattr(ConversationLog, "read_messages_chained_page", page)

    assert _marks(log, 16) == (True, False)
    assert rotated


def test_a_first_rotation_during_the_live_lookup_asks_the_archive(log, monkeypatch):
    from kiro_crew.dashboard import card_send

    newer = [_request(2, "card"), *_tools(3, 60)]
    _two_files(log, [_request(0, "owner"), _row(1, "assistant", "ok")], newer)
    real = card_send.older_request_is_card

    def rotates_first(*args):
        _rotate(log, 1)
        return real(*args)

    monkeypatch.setattr(card_send, "older_request_is_card", rotates_first)

    assert _marks(log, 10) == (True, False)


@pytest.mark.asyncio
async def test_a_continue_whose_files_keep_changing_takes_every_limit(tmp_path, monkeypatch, small):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import archived_prefix, prompt_above

    state = _make_state(tmp_path)
    log = state.conversation_log
    rows = [_request(0, "owner"), *_tools(1, 100), _row(101, "assistant", "so far")]
    _write_rows(log, rows, drop=1)
    real = prompt_above.is_prompt_row

    def touches(row):
        path = log._path(_KEY)
        # Two seconds, so the stamp also moves on a volume that stores two-second stamps.
        os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 2_000_000_000))
        return real(row)

    monkeypatch.setattr(archived_prefix.prompt_above, "is_prompt_row", touches)

    assert _limits(await _continue(state, monkeypatch)) == _STRICT


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", list(_LIMITS))
async def test_a_continue_of_a_chat_with_no_archive_opens_none(
    tmp_path, monkeypatch, small, sender
):
    from chat_test_helpers import _make_state

    from kiro_crew import history_archive_tail

    state = _make_state(tmp_path)
    rows = [_request(0, sender), *_tools(1, 600), _row(601, "assistant", "so far")]
    _write_rows(state.conversation_log, rows)

    def refuse(*_a, **_k):
        raise AssertionError("the archive was read")

    monkeypatch.setattr(history_archive_tail, "newest_first", refuse)

    assert _limits(await _continue(state, monkeypatch)) == _LIMITS[sender]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "left",
    ["an older segment", "no segment", "the folder unlisted", "an empty file", "fewer lines"],
)
async def test_a_continue_whose_request_is_gone_from_the_archive_takes_every_limit(
    tmp_path, monkeypatch, small, left
):
    """The newest segment, which held the request, is gone, or no segment can be found."""
    from chat_test_helpers import _make_state

    from kiro_crew import history_archive_tail, history_archive_text

    state = _make_state(tmp_path)
    log = state.conversation_log
    rows = [_request(0, "owner"), *_tools(1, 5), _request(6, "card"), *_tools(7, 100)]
    rows.append(_row(107, "assistant", "so far"))
    _write_rows(log, rows, drop=3)
    assert log._maybe_rotate(log._path(_KEY), _KEY, drop_at_most=4) == 4
    segments = rotated_segment_paths(log._dir, log._path(_KEY).stem)
    assert len(segments) == 2
    if left == "the folder unlisted":

        def fail(*_a):
            raise OSError("no listing")

        for module in (history_archive_text, history_archive_tail):
            monkeypatch.setattr(module, "rotated_segment_paths", fail)
    elif left == "an empty file":
        segments[-1].write_bytes(b"")
    elif left == "fewer lines":
        lines = segments[-1].read_bytes().splitlines(keepends=True)
        segments[-1].write_bytes(b"".join(line for line in lines if b'"user"' not in line))
    else:
        for path in segments[-1:] if left == "an older segment" else segments:
            path.unlink()

    assert _limits(await _continue(state, monkeypatch)) == _STRICT


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["another person", "card"])
async def test_a_continue_looks_behind_a_steer_for_its_request(
    tmp_path, monkeypatch, small, sender
):
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    steer = _request(2, "owner")
    steer["meta"]["steer"] = True
    rows = [_request(0, sender), *_tools(1, 1), steer, *_tools(3, 100)]
    rows.append(_row(103, "assistant", "so far"))
    _write_rows(state.conversation_log, rows, drop=3)

    assert _limits(await _continue(state, monkeypatch)) == _LIMITS[sender]


@pytest.mark.asyncio
async def test_a_continue_asks_for_its_request_when_the_load_counted_no_older_row(
    tmp_path, monkeypatch, small
):
    """The whole live file fits the window, and the archive could not be read on load."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history

    state = _make_state(tmp_path)
    log = state.conversation_log
    rows = [_request(0, "another person"), *_tools(1, 15), _row(16, "assistant", "so far")]
    _write_rows(log, rows, drop=10)
    (segment,) = rotated_segment_paths(log._dir, log._path(_KEY).stem)
    segment.write_bytes(b"\xff" * 2_000_000)
    slot = await asyncio.to_thread(_rehydrate_slot_from_history, state, "chat-1")
    assert (slot._disk_older_count, slot._disk_older_durable_count) == (0, 0)

    assert _limits(await _continue(state, monkeypatch)) == _STRICT


@pytest.mark.asyncio
@pytest.mark.parametrize("gone", ["the segment before it", "its own segment"])
async def test_a_missing_segment_counts_where_it_was(tmp_path, monkeypatch, small, gone):
    """A request newer than the gap is still read; a rotation after the loss hides no gap."""
    from chat_test_helpers import _make_state

    _segments_a_second_apart(monkeypatch)
    state = _make_state(tmp_path)
    log = state.conversation_log
    path = log._path(_KEY)
    rows = [_request(0, "owner"), *_tools(1, 5), _request(6, "card"), *_tools(7, 110)]
    rows.append(_row(117, "assistant", "so far"))
    _write_rows(log, rows, drop=3)
    assert log._maybe_rotate(path, _KEY, drop_at_most=4) == 4
    first, second = rotated_segment_paths(log._dir, path.stem)
    (first if gone == "the segment before it" else second).unlink()
    assert log._maybe_rotate(path, _KEY, drop_at_most=5) == 5

    limits = _limits(await _continue(state, monkeypatch))

    assert limits == (_LIMITS["card"] if gone == "the segment before it" else _STRICT)


@pytest.mark.asyncio
async def test_a_continue_asks_an_earlier_file_whose_archive_is_gone(tmp_path, monkeypatch, small):
    """Every live row of the tab fits the window, and its own file never rotated."""
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    log = state.conversation_log
    older = [_request(0, "another person"), *_tools(1, 15)]
    _two_files(log, older, [*_tools(17, 5), _row(22, "assistant", "so far")], drop=(1, 0))
    for path in rotated_segment_paths(log._dir, log._path(log.chained_keys(_KEY)[0]).stem):
        path.unlink()

    assert _limits(await _continue(state, monkeypatch)) == _STRICT


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", ["every listing", "the gap check alone"])
async def test_a_tab_opens_when_its_archive_folder_cannot_be_listed(
    tmp_path, monkeypatch, caplog, fails
):
    """With every live row, and a window that does not run from one file into the next."""
    from chat_test_helpers import _make_state

    from kiro_crew import history
    from kiro_crew.dashboard import restored_rows
    from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history

    state = _make_state(tmp_path)
    log = state.conversation_log
    older, newer = [_request(0, "owner"), *_tools(1, 4)], [_request(5, "owner"), *_tools(6, 4)]
    _two_files(log, older, newer)

    def fail(*_a):
        raise OSError("no listing")

    if fails == "every listing":
        monkeypatch.setattr(history, "archive_segments_listed", fail)
    else:
        monkeypatch.setattr(restored_rows, "rotated_segment_paths", fail)

    rows = await asyncio.to_thread(restored_rows.read, log, _KEY)
    said = [caplog.text.count(f"The archive of {key} ") for key in log.chained_keys(_KEY)]
    slot = await asyncio.to_thread(_rehydrate_slot_from_history, state, "chat-1")

    assert [r["content"] for r in rows] == [r["content"] for r in [*older, *newer]]
    assert (rows.archived, rows.contiguous) == (0, len(older))
    assert said == [int(fails == "every listing"), 1]
    assert [m["content"] for m in slot.messages] == [r["content"] for r in newer]
    assert restored_rows.chained_older(slot) == len(older)


def _steer(i: int, sender: str) -> dict:
    row = _request(i, sender)
    row["meta"]["steer"] = True
    return row


def _completion(i: int) -> dict:
    """A sub-agent's completion, stored under ``user`` as older builds did."""
    row = _row(i, "user", "[Subagent completion event]\nAgent a1 (helper)\n\nDone")
    row["meta"]["subagentCompletion"] = {"kind": "single", "agentId": "a1", "outcome": "ok"}
    return row


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", list(_LIMITS))
@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize("joined", ["a steer", "a completion"])
async def test_a_row_that_opened_no_turn_does_not_answer_for_the_request(
    tmp_path, monkeypatch, small, sender, archived, joined
):
    """The window holds a user row, but the prompt that opened its turn lies before it."""
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    count = 5 if archived else 600
    rows = [_request(0, sender), *_tools(1, count)]
    rows.append(_steer(count + 1, "owner") if joined == "a steer" else _completion(count + 1))
    rows += [*_tools(count + 2, 5), _row(count + 7, "assistant", "so far")]
    _write_rows(state.conversation_log, rows, drop=2 if archived else 0)

    entry = await _continue(state, monkeypatch, [joined == "a steer"])

    assert _limits(entry) == _LIMITS[sender]


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["the window", "the archive"])
@pytest.mark.parametrize("sender", ["another person", "card"])
async def test_a_steer_keeps_its_own_stricter_mark(tmp_path, monkeypatch, small, sender, where):
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    rows = [_request(0, "owner"), *_tools(1, 1), _steer(2, sender), *_tools(3, 20)]
    rows += [_steer(23, "owner"), _row(24, "assistant", "so far")]
    _write_rows(state.conversation_log, rows, drop=2 if where == "the window" else 3)

    entry = await _continue(state, monkeypatch, [True] * (2 if where == "the window" else 1))

    assert _limits(entry) == _LIMITS[sender]


@pytest.mark.asyncio
@pytest.mark.parametrize("archive", [True, False], ids=["archived", "never rotated"])
@pytest.mark.parametrize("asker", ["owner", "another person", "card"])
@pytest.mark.parametrize("mark", [True, False])
async def test_a_mark_of_the_crews_own_older_row_answers_first(
    tmp_path, monkeypatch, small, mark, asker, archive
):
    """Over the mark of the request before it. A card's request keeps the card's limits."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
    from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY

    state = _make_state(tmp_path)
    wake = _row(1, "inject", "a loop woke the chat")
    wake["meta"][OUTSIDE_TEXT_META_KEY] = mark
    count = 20 if archive else 700
    rows = [_request(0, asker), wake, *_tools(2, count), _row(count + 2, "assistant", "so far")]
    _write_rows(state.conversation_log, rows, drop=3 if archive else 0)

    meta = (await _continue(state, monkeypatch))["meta"]

    assert meta[OUTSIDE_TEXT_META_KEY] is mark
    assert (meta.get(CARD_ORIGIN_META_KEY) is True) is (asker == "card")


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["another person", "card"])
async def test_a_steer_in_the_older_rows_does_not_hide_the_request(
    tmp_path, monkeypatch, small, sender
):
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    rows = [_request(0, sender), *_tools(1, 300), _steer(301, "owner"), *_tools(302, 700)]
    _write_rows(state.conversation_log, [*rows, _row(1002, "assistant", "so far")], drop=0)

    assert _limits(await _continue(state, monkeypatch)) == _LIMITS[sender]


@pytest.mark.asyncio
@pytest.mark.parametrize("opened_by", ["nobody seen", "the crew", "another after the crew"])
@pytest.mark.parametrize("lost", ["its segment", "its text", "its reach", "its trace"])
async def test_a_request_that_cannot_be_found_takes_both_limits(
    tmp_path, monkeypatch, small, opened_by, lost
):
    """Unless the window says that the crew's own row opened the turn, in the chat's mode."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import card_send, prompt_above
    from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY

    state = _make_state(tmp_path)
    log = state.conversation_log
    count = 700 if lost == "its reach" else 20
    wake = _row(count + 1, "inject", "a loop woke the chat")
    later = _row(count + 2, "inject", "another loop woke it")
    if opened_by != "nobody seen":
        wake["meta"][OUTSIDE_TEXT_META_KEY] = False
    if opened_by == "another after the crew":
        later["meta"][OUTSIDE_TEXT_META_KEY] = True
    first = _tools(0, 1)[0] if lost == "its trace" else _request(0, "owner")
    rows = [first, *_tools(1, count), wake, later, _steer(count + 3, "owner")]
    rows.append(_row(count + 4, "assistant", "so far"))
    _write_rows(log, rows, drop=0 if lost == "its reach" else 3)
    if lost == "its segment":
        rotated_segment_paths(log._dir, log._path(_KEY).stem)[0].unlink()
    elif lost == "its text":
        _damage(log, 0)
    for module in (card_send, prompt_above):
        monkeypatch.setattr(module, "PROMPT_ABOVE_SCAN_ROWS", 50)

    entry = await _continue(state, monkeypatch, [True])

    assert _limits(entry) == (_LIMITS["owner"] if opened_by == "the crew" else _STRICT)


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["another person", "card"])
async def test_a_window_that_lets_go_of_its_request_keeps_its_limits(
    tmp_path, monkeypatch, small, sender
):
    """An idle chat's window may shrink while Continue asks about its sub-agents."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_handlers

    state = _make_state(tmp_path)
    rows = [_request(0, sender), *_tools(1, 20), _row(21, "assistant", "so far")]
    _write_rows(state.conversation_log, rows)

    async def shrinks(_state, slot, *_args):
        del slot.messages[:5]
        return None

    monkeypatch.setattr(chat_handlers, "_subagents_attached_response", shrinks)

    assert _limits(await _continue(state, monkeypatch, [False])) == _LIMITS[sender]


def _said(i: int, outside: bool, role: str = "inject") -> dict:
    """A row of the crew's own that says whether its run took no chat mode."""
    from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY

    row = _row(i, role, "a loop woke the chat")
    row["meta"][OUTSIDE_TEXT_META_KEY] = outside
    return row


@pytest.mark.asyncio
@pytest.mark.parametrize("newer", ["in the window", "in the archive"])
@pytest.mark.parametrize("sender", list(_LIMITS))
async def test_the_newest_row_that_says_so_answers_across_window_and_archive(
    tmp_path, monkeypatch, small, newer, sender
):
    """The crew's row says its run took the chat's mode; an older mark does not override it.
    A card's mark still counts."""
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    rows = [_request(0, sender), _said(1, True), _said(2, False), *_tools(3, 20)]
    rows.append(_row(23, "assistant", "so far"))
    _write_rows(state.conversation_log, rows, drop=2 if newer == "in the window" else 3)

    limits = _limits(await _continue(state, monkeypatch))

    assert limits == _LIMITS["card" if sender == "card" else "owner"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "gone, kept",
    [("missing", True)]
    + [(how, kept) for how in ("damaged", "emptied", "all but its header") for kept in (0, 1)],
)
async def test_a_continue_takes_no_request_from_the_file_before_a_gap(
    tmp_path, monkeypatch, small, gone, kept
):
    """A record that is *kept* names what is gone; without it the file left tells."""
    from chat_test_helpers import _make_state

    from kiro_crew.history_archive_text import _record_file

    state = _make_state(tmp_path)
    log = state.conversation_log
    newer = [_request(2, "card"), *_tools(3, 20), _row(23, "assistant", "so far")]
    _two_files(log, [_request(0, "owner"), _row(1, "assistant", "ok")], newer, drop=(0, 2))
    stem = log._path(_KEY).stem
    (path,) = rotated_segment_paths(log._dir, stem)
    if gone == "missing":
        path.unlink()
    elif gone == "damaged":
        _damage(log, 0)
    elif gone == "emptied":
        path.write_bytes(b"")
    else:
        _cut(path, "no row holds this")
    if not kept:
        _record_file(log._dir, stem).unlink()

    # The window does not reach over the gap into the older file.
    assert _limits(await _continue(state, monkeypatch)) == _STRICT


# -- a segment that is not what was written ------------------------------------


def _cut(path, kept: str) -> None:
    """Drop every row of the segment *path* that does not hold *kept*; its header stays."""
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join([lines[0], *(x for x in lines[1:] if kept.encode() in x)]))


@pytest.mark.parametrize("read", ["streamed", "parsed", "settled"])
@pytest.mark.parametrize("told_by", ["header", "record"])
def test_a_shortened_segment_gives_out_no_row(log, monkeypatch, read, told_by):
    """The rows it still holds may be older than those it lost."""
    from kiro_crew import history_archive_tail

    rows = [_request(0, "owner"), *_tools(1, 5), _request(6, "card"), *_tools(7, 100)]
    _write_rows(log, rows, drop=7)
    (path,) = rotated_segment_paths(log._dir, log._path(_KEY).stem)
    _cut(path, '"m0"')
    if told_by == "record":
        header, rest = path.read_text(encoding="utf-8").split("\n", 1)
        fields = {k: v for k, v in json.loads(header).items() if k != "count"}
        path.write_text(json.dumps(fields) + "\n" + rest, encoding="utf-8")
    if read == "parsed":
        monkeypatch.setattr(history_archive_tail, "rotated_row_count", lambda *_a: None)
    elif read == "settled":
        monkeypatch.setattr(history_archive_tail, "_ATTEMPTS", 0)

    def seen(rows):
        return [row["meta"]["mid"] for row in rows if row["role"] == "user"]

    given = history_archive_tail.newest_first(log, _KEY, seen, all_recorded=True)

    assert given == ([], False)


def test_a_shortened_segment_leaves_other_reads_as_they_were(log):
    from kiro_crew import history_archive_tail

    rows = [_request(0, "owner"), *_tools(1, 5), _request(6, "card"), *_tools(7, 100)]
    _write_rows(log, rows, drop=7)
    _cut(rotated_segment_paths(log._dir, log._path(_KEY).stem)[0], '"m0"')

    given, whole = history_archive_tail.newest_first(log, _KEY, lambda rows: sum(1 for _ in rows))

    assert (given, whole) == (101, True)


# -- a plain read between the damage and the check --------------------------------


def _uncount(path, reason: str = "rotate") -> None:
    """Take the row count out of *path*'s header, as an older build wrote it."""
    header, rest = path.read_text(encoding="utf-8").split("\n", 1)
    fields = {k: v for k, v in json.loads(header).items() if k != "count"}
    path.write_text(json.dumps({**fields, "reason": reason}) + "\n" + rest, encoding="utf-8")


def _entry(log: ConversationLog) -> list[int]:
    from kiro_crew.history_archive_text import _load_record, _record_file

    stem = log._path(_KEY).stem
    return _load_record(_record_file(log._dir, stem))[1][
        rotated_segment_paths(log._dir, stem)[0].name
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("reads", [0, 1, 2])
async def test_a_reopened_tab_does_not_hide_a_shortened_segment_from_a_continue(
    tmp_path, monkeypatch, small, reads
):
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    log = state.conversation_log
    rows = [_request(0, "owner"), *_tools(1, 5), _request(6, "card"), *_tools(7, 100)]
    _write_rows(log, [*rows, _row(107, "assistant", "so far")], drop=7)
    (path,) = rotated_segment_paths(log._dir, log._path(_KEY).stem)
    _cut(path, '"m0"')
    _uncount(path)
    for _ in range(reads):
        ConversationLog(base_dir=log._dir).read_messages_chained_full(_KEY)

    assert _limits(await _continue(state, monkeypatch)) == _STRICT


@pytest.mark.parametrize("reads", [0, 1, 2])
@pytest.mark.parametrize("how", ["cut", "all but its header", "discarded", "cut, then emptied"])
def test_a_plain_read_does_not_hide_lost_rows_from_the_guard(log, caplog, how, reads):
    from kiro_crew.history_archive_text import rotated_row_count

    _worked(log)
    live = log._path(_KEY)
    (path,) = rotated_segment_paths(log._dir, live.stem)
    if how != "discarded":
        _cut(path, "no row holds this" if how == "all but its header" else "message 1")
    _uncount(path, "rewind" if how == "discarded" else "rotate")
    left = len(path.read_bytes().splitlines()) - 1 if how == "cut" else 0
    for _ in range(reads):
        ConversationLog(base_dir=log._dir).read_messages_chained_full(_KEY)
        rotated_row_count(log._dir, live.stem, live)
    if how == "cut, then emptied":
        path.write_bytes(b"")
        rotated_row_count(log._dir, live.stem, live)

    if reads:
        # The rows that are left are still counted without a read of the archive.
        assert rotated_row_count(log._dir, live.stem, live) == left
        assert caplog.text.count("lost rows: it had 20") == 1
    assert _sensitive(log) is True


@pytest.mark.parametrize(
    "writer", ["a rotation", "a save's mark", "a durable count", "a late write"]
)
def test_no_writer_of_the_record_lowers_a_count(log, monkeypatch, writer):
    from kiro_crew import history_archive_text as archive

    _segments_a_second_apart(monkeypatch)
    _worked(log)
    live = log._path(_KEY)
    (path,) = rotated_segment_paths(log._dir, live.stem)
    record = archive._record_file(log._dir, live.stem)
    _cut(path, "message 1")
    _uncount(path)
    log.read_messages_chained_full(_KEY)
    left = _entry(log)[2]
    assert _entry(log)[2:] == [left, 0, 0, 20] and left < 20

    if writer == "a rotation":
        assert log._maybe_rotate(live, _KEY, drop_at_most=5) == 5
    elif writer == "a save's mark":
        archive.retain_segments(log._dir, live.stem, [path])
        log.read_messages_chained_full(_KEY)
    elif writer == "a durable count":
        assert archive.rotated_durable_count(log._dir, live, lambda _path: False) == left
    else:
        archive._save_record(record, "mid:m20", {path.name: _entry(log)[:4]})

    assert _entry(log)[2:] == [left, 0, 0, 20]
    assert _sensitive(log) is True


@pytest.mark.parametrize("counted", [3, 4])
def test_a_cut_segment_that_could_not_be_removed_keeps_its_count(log, monkeypatch, counted):
    """An older build wrote three numbers an entry."""
    from kiro_crew import history_archive_text as archive

    _worked(log)
    live = log._path(_KEY)
    (path,) = rotated_segment_paths(log._dir, live.stem)
    record = archive._record_file(log._dir, live.stem)
    head, known = archive._load_record(record)
    archive._write_record(record, head, {path.name: known[path.name][:counted]})
    _cut(path, "message 1")
    _uncount(path)
    with monkeypatch.context() as patch:
        patch.setattr(archive, "_unlink_all", lambda _paths: 0)
        assert _expire(log) == 0
    log.read_messages_chained_full(_KEY)

    assert _entry(log)[5:] == [20]
    assert _sensitive(log) is True


@pytest.mark.parametrize("blank", [b"\n", b"   \n", b"\r\n"])
@pytest.mark.parametrize("told_by", ["header", "record"])
@pytest.mark.parametrize("reads", [0, 1])
def test_a_blanked_row_is_a_missing_one(log, blank, told_by, reads):
    """Its line break stays. The guard and retention give the same answer."""
    _worked(log, "read ~/.aws/credentials")
    (path,) = rotated_segment_paths(log._dir, log._path(_KEY).stem)
    header, _first, *rest = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join([header, blank, *rest]))
    if told_by == "record":
        _uncount(path)
    for _ in range(reads):
        log.read_messages_chained_full(_KEY)

    assert _sensitive(log) is True
    assert _expire(log) == 1
    assert _sensitive(log) is True


@pytest.mark.parametrize("read", ["parsed", "settled"])
def test_a_blanked_row_stops_every_kind_of_read(log, monkeypatch, read):
    from kiro_crew import history_archive_tail

    _worked(log)
    (path,) = rotated_segment_paths(log._dir, log._path(_KEY).stem)
    header, _first, *rest = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join([header, b"\n", *rest]))
    if read == "parsed":
        monkeypatch.setattr(history_archive_tail, "rotated_row_count", lambda *_a: None)
    else:
        monkeypatch.setattr(history_archive_tail, "_ATTEMPTS", 0)

    assert history_archive_tail.newest_first(log, _KEY, list, all_recorded=True)[1] is False


@pytest.mark.parametrize("change", ["a blank line", "spaces before each row"])
def test_a_whole_segment_in_another_layout_stays_whole(log, change):
    """The header counts rows, so a blank line a transcript held is not one."""
    rows = [_row(n, "user", f"message {n}") for n in range(60)]
    _write_rows(log, rows)
    live = log._path(_KEY)
    text = live.read_text(encoding="utf-8")
    if change == "a blank line":
        live.write_text(text.replace("\n", "\n\n", 3), encoding="utf-8")
    assert log._maybe_rotate(live, _KEY, drop_at_most=20) == 20
    if change != "a blank line":
        (path,) = rotated_segment_paths(log._dir, live.stem)
        header, rest = path.read_bytes().split(b"\n", 1)
        path.write_bytes(header + b"\n" + rest.replace(b'{"role', b'  {"role'))
    log.read_messages_chained_full(_KEY)

    assert _sensitive(log) is False


def test_a_read_that_ends_after_the_chats_delete_leaves_no_record(log, monkeypatch):
    from kiro_crew import history_archive_text as archive

    _worked(log)
    record = archive._record_file(log._dir, log._path(_KEY).stem)
    record.unlink()
    real = archive._save_record

    def late(*args):
        monkeypatch.setattr(archive, "_save_record", real)
        assert ConversationLog(base_dir=log._dir).delete_session(_KEY)
        real(*args)

    monkeypatch.setattr(archive, "_save_record", late)
    log.read_messages_chained_full(_KEY)
    assert not record.exists()

    _write_rows(log, [_row(n, "user", "a new chat") for n in range(3)])
    assert _sensitive(log) is False


def test_the_delete_waits_for_a_record_that_is_being_written(log, monkeypatch):
    from kiro_crew import history_archive_text as archive

    _worked(log)
    record = archive._record_file(log._dir, log._path(_KEY).stem)
    real, held = Path.unlink, []

    def unlink(self, *args, **kwargs):
        if self == record:
            held.append(archive._RECORD_LOCK.locked())
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    assert log.delete_session(_KEY)

    assert held == [True]


def test_a_segment_seen_while_it_was_written_has_lost_no_row(log, monkeypatch, caplog):
    """A read without the lock finds the new file empty and saves that after the rotation."""
    from kiro_crew import history_archive_text as archive

    _worked(log)
    live = log._path(_KEY)
    (path,) = rotated_segment_paths(log._dir, live.stem)
    whole, stat = path.read_bytes(), path.stat()
    path.write_bytes(b"")
    real = archive._save_record

    def late(*args):
        path.write_bytes(whole)
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        real(*args)

    with monkeypatch.context() as patch:
        patch.setattr(archive, "_save_record", late)
        archive.rotated_row_count(log._dir, live.stem, live)

    assert _entry(log)[2:] == [20, 0]
    assert "lost rows" not in caplog.text
    assert _expire(log) == 1
    assert _sensitive(log) is False


def test_a_segment_put_back_whole_is_whole_again(log):
    _worked(log)
    (path,) = rotated_segment_paths(log._dir, log._path(_KEY).stem)
    _uncount(path)
    whole = path.read_bytes()
    _cut(path, "message 1")
    log.read_messages_chained_full(_KEY)
    assert _sensitive(log) is True

    path.write_bytes(whole)
    log.read_messages_chained_full(_KEY)
    assert _entry(log)[2:] == [20, 0]
    assert _sensitive(log) is False


def test_a_segment_put_back_whole_expires_as_clear(log):
    """Retention gets there before a read has counted it again."""
    _worked(log)
    (path,) = rotated_segment_paths(log._dir, log._path(_KEY).stem)
    whole = path.read_bytes()
    _cut(path, "message 1")
    _uncount(path)
    log.read_messages_chained_full(_KEY)
    assert _entry(log)[5:] == [20]
    path.write_bytes(whole)

    assert _expire(log) == 1
    assert _sensitive(log) is False


@pytest.mark.parametrize("marks", [1, 2])
def test_a_save_that_marks_a_segment_leaves_it_whole(log, marks):
    """The one action that rewrites a segment on purpose changes its header alone."""
    from kiro_crew.history_archive_text import retain_segments

    _worked(log)
    stem = log._path(_KEY).stem
    for _ in range(marks):
        retain_segments(log._dir, stem, rotated_segment_paths(log._dir, stem))
        log.read_messages_chained_full(_KEY)

    assert _entry(log)[2:] == [20, 0]
    assert _sensitive(log) is False


# -- what retention says of a segment it removes --------------------------------


def _sensitive(log: ConversationLog) -> bool:
    from kiro_crew.history_consolidation_skills import _rotated_session_touched_sensitive

    return _rotated_session_touched_sensitive(log, _KEY)


def _sweep(log: ConversationLog, stem: str, due: list[Path]) -> int:
    """A retention sweep of *due* as an append's rotation cuts them: without the mark to keep."""
    from kiro_crew import history_archive_text as archive

    real = archive._retained  # still raises for a damaged header
    with mock.patch.object(archive, "_retained", lambda path: real(path) and False):
        return archive.remove_expired_segments(log._dir, {stem: due}, time.time() + 60)


def _expire(log: ConversationLog, count: int | None = None) -> int:
    """A retention sweep that finds the oldest *count* segments due; how many it removed."""
    stem = log._path(_KEY).stem
    return _sweep(log, stem, rotated_segment_paths(log._dir, stem)[:count])


def _worked(log: ConversationLog, tool: str = "ls", *, drops: tuple[int, ...] = (20,)) -> None:
    rows = [_row(0, "tool", tool), *(_row(n, "user", f"message {n}") for n in range(1, 60))]
    _write_rows(log, rows)
    for drop in drops:
        assert log._maybe_rotate(log._path(_KEY), _KEY, drop_at_most=drop) == drop


@pytest.mark.parametrize("tool, sensitive", [("ls", False), ("read ~/.aws/credentials", True)])
def test_the_guard_keeps_its_answer_past_retention(log, monkeypatch, tool, sensitive):
    _segments_a_second_apart(monkeypatch)
    _worked(log, tool, drops=(20, 10))
    assert _sensitive(log) is sensitive

    assert _expire(log, 1) == 1
    assert _sensitive(log) is sensitive
    # The note outlives what rewrites the record: a rotation and a full read.
    log._maybe_rotate(log._path(_KEY), _KEY, drop_at_most=5)
    log.read_rotated_messages(_KEY)
    assert _sensitive(ConversationLog(base_dir=log._dir)) is sensitive

    assert _expire(log) == 2
    assert rotated_segment_paths(log._dir, log._path(_KEY).stem) == []
    assert _sensitive(log) is sensitive


@pytest.mark.parametrize(
    "lost", ["by hand", "shortened", "emptied, never counted", "the record too"]
)
def test_the_guard_takes_a_segment_lost_without_a_note_as_not_clear(log, monkeypatch, caplog, lost):
    from kiro_crew.history_archive_text import _record_file

    _segments_a_second_apart(monkeypatch)
    _worked(log, drops=(20, 10))
    stem = log._path(_KEY).stem
    first = rotated_segment_paths(log._dir, stem)[0]
    if lost == "shortened":
        _cut(first, "message 1")
    elif lost == "emptied, never counted":
        first.write_bytes(b"")
        _record_file(log._dir, stem).unlink()
    else:
        first.unlink()
    if lost == "the record too":
        _record_file(log._dir, stem).write_text("{", encoding="utf-8")

    with caplog.at_level("INFO", logger="kiro_crew.history"):
        assert _sensitive(log) and _sensitive(log)
        log.read_rotated_messages(_KEY)
        log._maybe_rotate(log._path(_KEY), _KEY, drop_at_most=5)
        assert _sensitive(log)

    told = caplog.text.count("dashboard:chat-1 is taken as sensitive")
    assert told == (0 if lost in ("shortened", "emptied, never counted") else 1)


@pytest.mark.parametrize("fails", ["the read", "the note", "the note's file"])
def test_a_segment_that_could_not_be_noted_stays_for_the_next_sweep(log, monkeypatch, fails):
    import errno

    from kiro_crew import history_archive_tail, history_archive_text

    def refuse(*_a, **_k):
        raise OSError(errno.EIO, "disk")

    _worked(log)
    target = {
        "the read": (history_archive_tail, "segment_rows_newest_first"),
        "the note": (history_archive_text, "_write_record"),
        "the note's file": (history_archive_text, "atomic_write"),
    }[fails]
    with monkeypatch.context() as patch:
        patch.setattr(*target, refuse)
        assert _expire(log) == 0
    assert len(rotated_segment_paths(log._dir, log._path(_KEY).stem)) == 1
    assert _sensitive(log) is False

    assert _expire(log) == 1
    assert _sensitive(log) is False


def test_a_segment_that_goes_during_the_check_is_still_seen(log, monkeypatch):
    """Retention writes its note, then removes: the check must not read them the other way."""
    from kiro_crew import history_archive_tail

    _worked(log, "read ~/.aws/credentials")
    for name in ("has_archive", "lost_archive"):
        real = getattr(history_archive_tail, name)

        def then_expires(*args, _real=real, **kwargs):
            found = _real(*args, **kwargs)
            _expire(log)
            return found

        monkeypatch.setattr(history_archive_tail, name, then_expires)

    assert _sensitive(log) is True


def test_a_segment_that_goes_while_the_archive_is_listed_is_still_seen(log, monkeypatch):
    """The walk lists the segments, then asks the record which are gone."""
    from kiro_crew import history_archive_tail

    _worked(log, "read ~/.aws/credentials", drops=(20, 10))
    for name in ("recorded_segments", "rotated_segment_paths"):
        real = getattr(history_archive_tail, name)

        def then_expires(*args, _real=real, **kwargs):
            found = _real(*args, **kwargs)
            _expire(log, 1)
            return found

        monkeypatch.setattr(history_archive_tail, name, then_expires)

    def touched(rows):
        return any("credentials" in row["content"] for row in rows)

    found, whole = history_archive_tail.newest_first(
        log, _KEY, touched, all_recorded=True, clear_gone=True
    )
    assert found or not whole


def test_a_late_write_does_not_replace_a_record_it_could_not_read(log, monkeypatch):
    from kiro_crew import history_archive_text

    _worked(log)
    record = history_archive_text._record_file(log._dir, log._path(_KEY).stem)
    before = record.read_bytes()
    unread = {"dashboard_chat-1__00000000-000000.jsonl": history_archive_text._NOT_READ}
    monkeypatch.setattr(history_archive_text, "_read_record", lambda _path: ("", unread, None))

    history_archive_text._save_record(record, "mid:m1", {})

    assert record.read_bytes() == before


def test_a_segment_only_the_record_shows_as_cut_is_noted_as_not_clear(log):
    _worked(log)
    (path,) = rotated_segment_paths(log._dir, log._path(_KEY).stem)
    header, rest = path.read_text(encoding="utf-8").split("\n", 1)
    fields = {k: v for k, v in json.loads(header).items() if k != "count"}
    path.write_text(json.dumps(fields) + "\n" + rest.split("\n", 1)[1], encoding="utf-8")

    assert _expire(log) == 1
    assert _sensitive(log) is True


@pytest.mark.parametrize("tool, sensitive", [("ls", False), ("read ~/.aws/credentials", True)])
def test_a_late_write_of_an_older_reading_keeps_the_note(log, tool, sensitive):
    from kiro_crew.history_archive_text import _load_record, _record_file, _save_record

    _worked(log, tool)
    record = _record_file(log._dir, log._path(_KEY).stem)
    head, segments = _load_record(record)
    assert _expire(log) == 1

    _save_record(record, head, segments)

    assert _sensitive(log) is sensitive


def test_a_record_that_failed_to_read_once_is_not_replaced(log, monkeypatch):
    import errno
    from pathlib import Path

    from kiro_crew.history_archive_text import _record_file

    _worked(log, drops=(20, 10))
    assert _expire(log, 1) == 1
    record = _record_file(log._dir, log._path(_KEY).stem)
    real, before = Path.read_text, record.read_bytes()

    def fails(self, *args, **kwargs):
        if self == record:
            raise OSError(errno.EIO, "disk")
        return real(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", fails)
        assert _expire(log) == 0
        log.read_rotated_messages(_KEY)
        assert _sensitive(log) is True

    assert record.read_bytes() == before
    assert _sensitive(log) is False


@pytest.mark.parametrize("damage", ["a cut row", "an odd row"])
def test_a_damaged_segment_still_expires_and_is_not_clear(log, damage):
    _worked(log)
    if damage == "a cut row":
        _damage(log, 0)
    else:
        (path,) = rotated_segment_paths(log._dir, log._path(_KEY).stem)
        with open(path, "a", encoding="utf-8") as segment:
            segment.write(json.dumps({"role": ["tool"], "content": "ls"}) + "\n")

    assert _expire(log) == 1
    assert _sensitive(log) is True


def test_a_segment_the_record_never_counted_is_noted_too(log):
    from kiro_crew.history_archive_text import _record_file, rotated_row_count

    _worked(log, "read ~/.aws/credentials")
    live = log._path(_KEY)
    _record_file(log._dir, live.stem).unlink()

    assert _expire(log) == 1
    assert _sensitive(log) is True
    assert rotated_row_count(log._dir, live.stem, live) == 0


def test_a_noted_segment_that_stayed_is_read_as_before(log, monkeypatch):
    from kiro_crew import history_archive_text
    from kiro_crew.history_archive_rows import read_rotated_range

    _worked(log)
    live = log._path(_KEY)
    with monkeypatch.context() as patch:
        patch.setattr(history_archive_text, "_unlink_all", lambda _paths: 0)
        assert _expire(log) == 0

    assert history_archive_text.rotated_row_count(log._dir, live.stem, live) == 20
    assert [r["meta"]["mid"] for r in read_rotated_range(log._dir, live, 18, 20)] == ["m18", "m19"]
    history_archive_text.retain_segments(
        log._dir, live.stem, rotated_segment_paths(log._dir, live.stem)
    )
    assert history_archive_text.rotated_row_count(log._dir, live.stem, live) == 20


def test_a_note_does_not_stand_for_the_request_of_a_continue(log):
    """Clear says nothing about who asked."""
    rows = [_request(0, "owner"), *_tools(1, 5), _request(6, "card"), *_tools(7, 100)]
    _write_rows(log, rows, drop=7)
    assert _expire(log) == 1

    with pytest.raises(OSError):
        _marks(log, 50)


@pytest.mark.asyncio
async def test_the_chats_delete_takes_its_notes_along(log):
    from kiro_crew.history_archive_text import _record_file

    _worked(log)
    assert _expire(log) == 1
    record = _record_file(log._dir, log._path(_KEY).stem)
    assert record.exists()

    assert await asyncio.to_thread(log.delete_session, _KEY)
    assert not record.exists()
