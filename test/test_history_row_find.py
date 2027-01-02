"""A chat's row is found by its id or its time: in the live files, then in the archive.

The files are searched for the string and only a line that has it is decoded. The row found is
compared with the one that a walk over all decoded rows finds.
"""

from __future__ import annotations

import json
import os
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from transcript_ops_helpers import KEY, Reads

from kiro_crew import history_archive_rows, history_projection, history_row_find
from kiro_crew.history import ConversationLog
from kiro_crew.history_row_find import FileMoved, Wanted

#: The first ones are easy. The others are escaped in JSON, have two spellings, are also a word
#: that every row has, or are long.
IDS = [
    "row-1",
    "row-11",
    'she said "x"',
    "back\\slash",
    "a line\nand a\ttab",
    "内存 😀",
    "é",
    "\ud83d",
    "/a/path/",
    "user",
    "mid",
    "i" * 200,
]
TIMES = [f"2026-10-01T00:00:0{i}+00:00" for i in range(5)]


def _by_id(mid: str, *, newest: bool = True) -> Wanted:
    def is_it(row: dict) -> bool:
        meta = row.get("meta")
        return isinstance(meta, dict) and meta.get("mid") == mid

    return Wanted(mid, is_it, newest)


def _by_time(ts: str, *, newest: bool = False) -> Wanted:
    return Wanted(ts, lambda row: row.get("ts") == ts, newest)


def _all_wanted() -> list[Wanted]:
    return [
        *(_by_id(mid, newest=newest) for mid in [*IDS, "nowhere"] for newest in (True, False)),
        *(_by_time(ts, newest=newest) for ts in TIMES for newest in (True, False)),
    ]


def _walk(rows: list[dict], wanted: Wanted) -> int | None:
    places = [i for i, row in enumerate(rows) if wanted.is_it(row)]
    return places[-1 if wanted.newest else 0] if places else None


def _dumped(row: dict, rng: random.Random) -> bytes:
    if rng.random() < 0.5:
        try:
            return json.dumps(row, ensure_ascii=False).encode() + b"\n"
        except UnicodeEncodeError:
            pass  # half a surrogate pair has only its escaped spelling
    return json.dumps(row).encode() + b"\n"


def _row_line(rng: random.Random) -> bytes:
    """A row with an id, a time, both or none, and now and then the id of another one."""
    other = rng.choice(IDS)
    row: dict[str, Any] = {
        "role": rng.choice(["user", "assistant", "tool"]),
        "content": rng.choice([other, f'see "{other}" there', "s" * rng.randint(1, 90)]),
    }
    if rng.random() < 0.8:
        row["ts"] = rng.choice(TIMES)
    kind = rng.random()
    if kind < 0.6:
        row["meta"] = {"parentMid": rng.choice(IDS), "mid": rng.choice(IDS)}
    elif kind < 0.8:
        row["meta"] = rng.choice([{"parentMid": other}, {"mid": [other]}, {"mid": {"mid": other}}])
    return _dumped(row, rng)


#: What another program can leave in a transcript: rows with an odd ``meta``, and lines that are
#: no rows, all with an id in them where they can have one.
_ODD_LINES = [
    b'{"role": "user", "content": "x", "meta": "row-1"}\n',
    b'{"role": "user", "content": "x", "meta": ["mid", "row-1"]}\n',
    b'{"role": "user", "content": "x", "mid": "row-1"}\n',
    b"\n",
    b"[1, 2]\n",
    b"not JSON\n",
    b'{"role": "user", "meta": {"mid": "row-1"}, "con\n',
    b'{"_type": "metadata", "after": "row-1"}\n',
]


def _file(rng: random.Random, head: dict | None) -> bytes:
    lines = [json.dumps(head).encode() + b"\n"] if head else [_row_line(rng)]
    for _ in range(rng.choice([0, 1, 5, 40])):
        lines.append(rng.choice(_ODD_LINES) if rng.random() < 0.1 else _row_line(rng))
    return b"".join(lines)


def _small_strides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history_projection, "_TRANSCRIPT_PAGE_INDEX_STRIDE", 2)
    monkeypatch.setattr(history_projection, "_TRANSCRIPT_PAGE_INDEX_MAX_CHECKPOINTS", 8)


def _small_chunks(monkeypatch: pytest.MonkeyPatch, rng: random.Random) -> None:
    """Chunks that the strings cross, or that hold many rows."""
    monkeypatch.setattr(history_row_find, "_CHUNK", rng.choice([5, 31, 300, 4 << 20]))


# -- the live files --------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(16))
def test_it_is_the_row_that_a_walk_finds_in_a_chat_of_several_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    _small_strides(monkeypatch)
    rng = random.Random(seed)
    _small_chunks(monkeypatch, rng)
    log = ConversationLog(base_dir=tmp_path)
    keys = [f"dashboard:chat-{i}" for i in range(rng.randint(1, 4))]
    for i, key in enumerate(keys):
        head = {
            "_type": "metadata",
            "created_at": f"2026-10-0{i + 1}T00:00:00",
            "tab_id": "one",
            "title": rng.choice(IDS),
        }
        # A file of an old release can begin with a row. Nothing says then what it belongs to.
        log._path(key).write_bytes(_file(rng, head if len(keys) > 1 or seed % 2 else None))
        log._invalidate_cache(key)
    log.invalidate_tab_id_cache()
    rows = log.read_messages_chained(keys[-1])

    found = {
        wanted: history_row_find.in_live_files(log, keys[-1], wanted) for wanted in _all_wanted()
    }

    assert found == {wanted: _walk(rows, wanted) for wanted in found}


# -- what it costs ---------------------------------------------------------------------

ROWS = 2_000
STRIDE = 4


@pytest.fixture
def long_chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ConversationLog:
    """A chat of 2,000 rows with an id each, that say the id of the row before them."""
    monkeypatch.setattr(history_projection, "_TRANSCRIPT_PAGE_INDEX_STRIDE", STRIDE)
    log = ConversationLog(base_dir=tmp_path)
    lines = [json.dumps({"_type": "metadata", "created_at": "2026-10-01T00:00:00+00:00"})]
    for i in range(ROWS):
        row = {"role": "tool", "content": f"after row-{i - 1} " + "x" * 400, "ts": f"t-{i // 10}"}
        lines.append(json.dumps({**row, "meta": {"mid": f"row-{i}"}}))
    log._path(KEY).write_bytes(("\n".join(lines) + "\n").encode())
    log._invalidate_cache(KEY)
    assert log.read_messages_chained_page(KEY, limit=1).total == ROWS
    return log


def _decoded(log: ConversationLog, monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """The lines that *log* decodes from here on."""
    lines: list[bytes] = []
    reads = log._read_projection
    real = reads._message_record

    def counted(raw: bytes) -> dict | None:
        lines.append(raw)
        return real(raw)

    monkeypatch.setattr(reads, "_message_record", counted)
    return lines


def test_only_the_row_itself_is_decoded(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    decoded = _decoded(long_chat, monkeypatch)
    size = long_chat._path(KEY).stat().st_size
    for row in (0, 3, 1_234, ROWS - 1):
        decoded.clear()
        with Reads().counted(monkeypatch) as reads:
            assert history_row_find.in_live_files(long_chat, KEY, _by_id(f"row-{row}")) == row
        assert len(decoded) == 1
        # The file once, and the stride of the row once more.
        assert reads.bytes < size + 100_000
        assert reads.calls < 10, reads.names

    decoded.clear()
    assert history_row_find.in_live_files(long_chat, KEY, _by_id("row-2000")) is None
    assert decoded == []


def test_the_search_ends_at_the_row(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link names a recent row more often than an old one: an id is searched newest first."""
    monkeypatch.setattr(history_row_find, "_CHUNK", 64 * 1024)
    for wanted, row in [(_by_id(f"row-{ROWS - 9}"), ROWS - 9), (_by_time("t-3"), 30)]:
        with Reads().counted(monkeypatch) as reads:
            assert history_row_find.in_live_files(long_chat, KEY, wanted) == row
        assert reads.bytes < 200_000, reads.names  # of a file of 900 KB


# -- a file that changes under the search ----------------------------------------------


def _when_searched(monkeypatch: pytest.MonkeyPatch, change: Callable[[], Any]) -> None:
    """Have *change* happen once, when a file is open and its first bytes are about to be read."""
    real = history_row_find._places
    waiting = [change]

    def places(*args: Any) -> Any:
        if waiting:
            waiting.pop()()
        return real(*args)

    monkeypatch.setattr(history_row_find, "_places", places)


def test_rows_that_this_process_appends_meanwhile_move_nothing(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    _when_searched(
        monkeypatch, lambda: long_chat.append(KEY, "user", "a newer row", mid="row-1234")
    )
    assert history_row_find.in_live_files(long_chat, KEY, _by_id("row-1234")) == 1_234
    assert history_row_find.in_live_files(long_chat, KEY, _by_id("row-1234")) == ROWS


def _rewrite(path: Path, data: bytes) -> None:
    path.write_bytes(data)
    os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))


@pytest.mark.parametrize("change", ["a row before it is gone", "most of the file is gone"])
def test_a_file_that_another_program_writes_meanwhile_answers_nothing(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    path = long_chat._path(KEY)
    head, *rows = path.read_bytes().splitlines(keepends=True)
    left = rows[1:] if change == "a row before it is gone" else rows[:100]
    _when_searched(monkeypatch, lambda: _rewrite(path, head + b"".join(left)))
    with pytest.raises(FileMoved):
        history_row_find.in_live_files(long_chat, KEY, _by_id("row-50"))

    found = history_row_find.in_live_files(long_chat, KEY, _by_id("row-50"))
    assert found == (49 if change == "a row before it is gone" else 50)


# -- the archive -----------------------------------------------------------------------


@pytest.fixture
def rotated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ConversationLog:
    """A chat that rotated several times, its ids and times from the short lists above.

    The rows around each cut have an id of their own: an archived row with the id of a row that
    stays may be a copy of it, and then the archive is read in full.
    """
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 3_000)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 9)
    rng = random.Random(5)
    log = ConversationLog(base_dir=tmp_path)
    for part in range(5):
        log.append(KEY, "user", "a row after which the file is too long", mid=f"first-{part}")
        own = [{"role": "user", "content": "x", "meta": {"mid": f"{part}-{i}"}} for i in range(12)]
        with open(log._path(KEY), "ab") as handle:
            handle.write(b"".join(_row_line(rng) for _ in range(30)))
            handle.write(b"".join(_dumped(row, rng) for row in own))
    log.append(KEY, "user", "the last one")
    assert len(_segments(log)) == 5
    return log


def _segments(log: ConversationLog) -> list[history_archive_rows.Segment]:
    return history_archive_rows.recorded_segments(log._dir, log._path(KEY)) or []


@pytest.mark.parametrize("seed", range(4))
def test_an_archived_row_is_the_one_that_a_walk_finds(
    rotated: ConversationLog, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    _small_chunks(monkeypatch, random.Random(seed))
    rows = rotated.read_rotated_messages(KEY)
    assert len(rows) > 100

    found = {
        wanted: history_row_find.in_archive(rotated._dir, rotated._path(KEY), wanted)
        for wanted in _all_wanted()
    }

    assert found == {wanted: _walk(rows, wanted) for wanted in found}
    assert sum(at is not None for at in found.values()) > 20


def test_an_archive_that_is_not_as_recorded_answers_nothing(rotated: ConversationLog) -> None:
    wanted = _by_id("row-1")
    segments = _segments(rotated)
    lines = segments[1].path.read_bytes().splitlines(keepends=True)
    segments[1].path.write_bytes(b"".join(lines[:-1]))
    with pytest.raises(OSError, match="other rows"):  # it was as recorded a moment ago
        history_archive_rows.row_at(segments[1], 0)
    with pytest.raises((FileMoved, OSError)):
        history_row_find.in_archive(
            rotated._dir, rotated._path(KEY), wanted._replace(is_it=lambda _row: False)
        )
