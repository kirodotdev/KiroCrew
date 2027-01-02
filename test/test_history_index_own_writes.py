"""The row index of a transcript goes on over what this process itself wrote.

The index of a long chat is checked against the file with one read for every saved
position. An append of this process, or a first line it wrote, explains all that changed in
the file, so the next page reads the new bytes and nothing else. After anything that
happened to the file, by whomever, the index says what a walk over the whole file says.

It also knows how far the file was searched for rows that no page shows
(``slot_window_tail``), so an open searches what came since.
"""

from __future__ import annotations

import io
import json
import os
import random
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from transcript_ops_helpers import KEY, Chat, Reads, look_as_on_windows, walk

from kiro_crew import atomic_write, history_line_writes, history_page_index, history_projection
from kiro_crew.dashboard import slot_kept_rows, slot_window_tail
from kiro_crew.dashboard.slot_persistence.transcript_merge import append_tail
from kiro_crew.dashboard.state import _TRANSIENT_ROLES
from kiro_crew.history import ConversationLog


@pytest.mark.parametrize("seed", range(16))
def test_the_index_equals_a_walk_over_the_file_after_any_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    if seed >= 12:
        look_as_on_windows(monkeypatch)
    # Few rows are many positions. A few rows are worth another check of the file and an
    # index on disk, or none of the files ever grows that much.
    monkeypatch.setattr(history_projection, "_TRANSCRIPT_PAGE_INDEX_STRIDE", 2)
    monkeypatch.setattr(history_projection, "_TRANSCRIPT_PAGE_INDEX_MAX_CHECKPOINTS", 8)
    monkeypatch.setattr(history_page_index, "PERSIST_BYTES", 1_500 if seed % 2 else 10**9)
    rng = random.Random(seed)
    chat = Chat(tmp_path, rng, monkeypatch)
    for step in range(100):
        operation = rng.choice(chat.operations())
        operation()
        if rng.random() < 0.8:
            try:
                chat.check()
            except AssertionError as exc:
                raise AssertionError((seed, step, operation.__name__)) from exc


# -- what a page reads ---------------------------------------------------------------

ROWS = 2_800
STRIDE = 4


def _opened_chat(base: Path, monkeypatch: pytest.MonkeyPatch, row_bytes: int) -> ConversationLog:
    """A chat with 700 saved positions of which this process has shown a page."""
    monkeypatch.setattr(history_projection, "_TRANSCRIPT_PAGE_INDEX_STRIDE", STRIDE)
    log = ConversationLog(base_dir=base)
    path = log._path(KEY)
    text = "x" * row_bytes
    lines = [json.dumps({"_type": "metadata", "created_at": "2026-10-01T00:00:00+00:00"})]
    lines += [json.dumps({"role": "tool", "content": f"row {i} {text}"}) for i in range(ROWS)]
    path.write_bytes(("\n".join(lines) + "\n").encode())
    log._invalidate_cache(KEY)
    assert log.read_messages_chained_page(KEY, limit=1).total == ROWS
    index = log._read_projection._row_index(KEY)
    assert len(index.checkpoints) == ROWS // STRIDE == 700
    return log


@pytest.fixture(params=["here", "windows"])
def looks(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Which of its times a file shows, to a look at its path and to one at an open handle."""
    if request.param == "windows":
        look_as_on_windows(monkeypatch)


@pytest.fixture
def long_chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, looks: None) -> ConversationLog:
    return _opened_chat(tmp_path, monkeypatch, row_bytes=400)


def _foreign_append(log: ConversationLog) -> None:
    with open(log._path(KEY), "ab") as handle:
        handle.write(json.dumps({"role": "user", "content": "of another process"}).encode() + b"\n")


_OWN_WRITES: dict[str, Callable[[ConversationLog], Any]] = {
    "an append": lambda log: log.append(KEY, "user", "new"),
    "a marker": lambda log: log.mark_consolidated(KEY, 7),
    "a lease": lambda log: log.update_metadata_if(KEY, {"agent": "an agent"}, lambda _m: True),
}


@pytest.mark.parametrize("before", [None, 1_000])
@pytest.mark.parametrize("name", list(_OWN_WRITES))
def test_a_page_after_a_write_of_this_process_reads_the_page(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch, name: str, before: int | None
) -> None:
    _OWN_WRITES[name](long_chat)

    with Reads().counted(monkeypatch) as reads:
        page = long_chat.read_messages_chained_page(KEY, limit=200, before=before)

    rows, _places = walk(long_chat._path(KEY))
    end = len(rows) if before is None else before
    assert (page.total, page.messages) == (len(rows), rows[end - 200 : end])
    assert reads.calls < 10, reads.names
    assert reads.bytes < 300_000


def test_a_page_reads_the_page_while_an_append_is_under_way(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader takes no lock, so it can meet half of the new row, and the whole of it before
    the writer says what it was."""
    reads = Reads()
    seen: list[int] = []
    real = atomic_write._write_all

    def written(fd: int, data: bytes, path: Path) -> None:
        half = len(data) // 2
        for part in (data[:half], data[half:]):
            real(fd, part, path)
            with reads.counted(monkeypatch):
                seen.append(long_chat._read_projection._row_index(KEY).row_count)

    with monkeypatch.context() as patch:
        patch.setattr(atomic_write, "_write_all", written)
        with long_chat._locked(KEY):
            append_tail(long_chat._path(KEY), ['{"role": "user", "content": "new"}\n'])
            long_chat._invalidate_cache(KEY)
    with reads.counted(monkeypatch):
        seen.append(long_chat._read_projection._row_index(KEY).row_count)

    assert seen == [ROWS, ROWS + 1, ROWS + 1]
    assert reads.calls < 10, reads.names


def test_another_process_costs_one_read_for_each_position(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No two positions in one buffer of the file.
    log = _opened_chat(tmp_path, monkeypatch, row_bytes=2_500)
    for _ in range(2):  # the second finds the index as the first left it
        _foreign_append(log)
        with Reads().counted(monkeypatch) as reads:
            log._read_projection._row_index(KEY)
        assert 700 < reads.calls < 730  # it was checked, and every position once


def test_the_file_is_checked_again_once_it_has_grown(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What this process appends is not taken for granted for ever, and a new process finds an
    index on disk that ends near the end of the file."""
    checks: list[int] = []
    real = history_page_index.relocate

    def relocate(handle: Any, base: Any) -> Any:
        checks.append(log._path(KEY).stat().st_size)
        return real(handle, base)

    log = long_chat
    path = log._path(KEY)
    monkeypatch.setattr(history_page_index, "relocate", relocate)
    monkeypatch.setattr(history_page_index, "PERSIST_BYTES", 20_000)
    start = json.loads(history_page_index.sidecar_path(path).read_text())["end"]
    assert start == path.stat().st_size

    for _ in range(45):
        log.append(KEY, "user", "z" * 900)
        log._read_projection._row_index(KEY)

    grown = [size - start for size in checks]
    assert len(grown) == 2
    assert 20_000 <= grown[0] < 21_100
    assert 20_000 <= grown[1] - grown[0] < 21_100
    saved = json.loads(history_page_index.sidecar_path(path).read_text())
    assert path.stat().st_size - saved["end"] < 20_000


def test_a_write_that_no_stamp_shows_is_found_at_the_next_check(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another program writes in place, keeps the size and puts the time back. On Windows the
    file then looks as before, so what it holds has to tell."""
    path = long_chat._path(KEY)
    before = path.stat()
    head, *lines = path.read_bytes().splitlines(keepends=True)
    lines[1_000] = lines[1_000].replace(b"x" * 9, b"x", 1)
    lines[1_100] = lines[1_100].replace(b"x", b"x" * 9, 1)
    path.write_bytes(head + b"".join(lines))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size

    def places(log: ConversationLog) -> tuple[tuple[int, int], ...]:
        return log._read_projection._row_index(KEY).checkpoints

    def expected() -> tuple[tuple[int, int], ...]:
        return tuple(enumerate(walk(path)[1]))[::STRIDE]

    # A log that comes new to the file checks what was saved of it.
    assert places(ConversationLog(base_dir=path.parent)) == expected()
    monkeypatch.setattr(history_page_index, "PERSIST_BYTES", 20_000)
    for _ in range(25):
        long_chat.append(KEY, "user", "z" * 900)
    assert places(long_chat) == expected()


# -- rows that no page shows ---------------------------------------------------------


class _Search:
    """The pattern an open searches for, and how many bytes each call was given."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, before: Callable[[], Any] = lambda: None
    ) -> None:
        self._pattern = slot_window_tail._TRANSIENT_ROLE
        self._before = before
        self.sizes: list[int] = []
        monkeypatch.setattr(slot_window_tail, "_TRANSIENT_ROLE", self)

    def search(self, text: bytes) -> Any:
        self._before()
        self.sizes.append(len(text))
        return self._pattern.search(text)


def _open(log: ConversationLog) -> slot_window_tail.RowPage | None:
    return slot_window_tail.read_row_page(log, KEY, limit=5, before=None)


def _bytes_of_rows(log: ConversationLog) -> int:
    return len(log._path(KEY).read_bytes().partition(b"\n")[2])


def _restarted(log: ConversationLog, monkeypatch: pytest.MonkeyPatch) -> ConversationLog:
    """A log of a process that starts now: it knows what is on disk."""
    monkeypatch.setattr(history_line_writes, "_chains", {})
    monkeypatch.setattr(history_line_writes, "_writes", {})
    monkeypatch.setattr(history_page_index, "_persisted", {})
    slot_kept_rows.clear()
    return ConversationLog(base_dir=log._dir)


def _work(log: ConversationLog) -> None:
    """More than the index on disk may lag behind, and what a memory pass writes."""
    for _ in range(40):
        log.append(KEY, "assistant", "y" * 300)
    log.mark_consolidated(KEY, 200)
    log.append(KEY, "assistant", "one more")


def _first_line_of_another_log(log: ConversationLog) -> None:
    """The next open learns of it, and what it leaves on disk is good after a restart."""
    ConversationLog(base_dir=log._dir).update_metadata(KEY, {"title": "another title"})
    _open(log)


_WRITES = {
    "nothing": lambda log: None,
    **_OWN_WRITES,
    "two first lines": lambda log: [log.update_metadata(KEY, {"title": t}) for t in ("x" * 9, "")],
    "work": _work,
    "a first line of another log": _first_line_of_another_log,
}


@pytest.mark.parametrize("restarted", [False, True], ids=["same-process", "restarted"])
@pytest.mark.parametrize("name", list(_WRITES))
def test_an_open_searches_only_the_rows_that_came_since(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch, name: str, restarted: bool
) -> None:
    monkeypatch.setattr(history_page_index, "PERSIST_BYTES", 8_000)
    search = _Search(monkeypatch)
    assert _open(long_chat) is not None
    assert sum(search.sizes) >= long_chat._path(KEY).stat().st_size, "nothing was searched"
    search.sizes.clear()
    rows = _bytes_of_rows(long_chat)

    _WRITES[name](long_chat)
    page = _open(_restarted(long_chat, monkeypatch) if restarted else long_chat)

    assert page is not None
    assert page.rows == walk(long_chat._path(KEY))[0][-5:]
    assert sum(search.sizes) == _bytes_of_rows(long_chat) - rows


def test_opens_of_a_growing_chat_search_a_bounded_tail(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history_page_index, "PERSIST_BYTES", 8_000)
    _open(long_chat)
    search = _Search(monkeypatch)
    for _ in range(60):
        search.sizes.clear()
        long_chat.append(KEY, "assistant", "y" * 300)
        assert _open(long_chat) is not None
        assert 300 < sum(search.sizes) < 8_500


@pytest.mark.parametrize("restarted", [False, True], ids=["same-process", "restarted"])
def test_behind_a_first_line_of_another_process_every_row_is_searched(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch, restarted: bool
) -> None:
    """It may have changed a row that no check of the index reads, and here it did."""
    assert _open(long_chat) is not None
    path = long_chat._path(KEY)
    lines = path.read_bytes().splitlines(keepends=True)
    lines[0] = b'{"_type": "metadata"}\n'
    lines[1_003] = lines[1_003].replace(b'"role": "tool"', b'"role": "done"')
    other = path.with_name("other")
    other.write_bytes(b"".join(lines))
    os.replace(other, path)  # rename-ok: the test swap

    assert _open(_restarted(long_chat, monkeypatch) if restarted else long_chat) is None


def test_no_read_and_no_search_takes_more_than_a_piece(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every other thread waits for the interpreter while a search runs."""
    reads: list[int] = []

    class _File(io.FileIO):
        def read(self, size: int | None = -1) -> bytes:
            data = super().read(size)
            reads.append(len(data))
            return data

    opened = lambda path, *_args, **_kwargs: _File(path)  # noqa: E731
    monkeypatch.setattr(slot_window_tail, "open", opened, raising=False)
    search = _Search(monkeypatch)
    assert _open(long_chat) is not None

    assert sum(reads) == long_chat._path(KEY).stat().st_size > 1_000_000
    assert max(reads) <= 256 * 1024
    assert len(search.sizes) == len(reads)
    assert max(search.sizes) <= 256 * 1024 + 40


def _may_hold(path: Path, data: bytes, start: int = 0) -> bool:
    path.write_bytes(data)
    return slot_window_tail._transient_free_size(path, start) is None


def test_a_role_that_two_pieces_share_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    longest = max(_TRANSIENT_ROLES, key=len).encode()
    line = b'{"ts": 1, "role"%s:%s"%s", "content": "x"}\n' % (b" " * 7, b" " * 7, longest)
    # A match has a longest length only because more blanks, which no writer leaves, are one.
    more = [line.replace(b'" ', b'"  '), line.replace(b' "' + longest, b'  "user')]
    for piece in range(1, len(line) + 1):
        monkeypatch.setattr(slot_window_tail, "_SEARCH_BYTES", piece)
        for found in (line, *more):
            assert _may_hold(tmp_path / "chat.jsonl", found), (piece, found)
        assert not _may_hold(tmp_path / "chat.jsonl", line.replace(longest, b"user"))


@pytest.mark.parametrize("seed", range(4))
def test_pieces_find_what_one_search_of_the_file_finds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    transient = re.compile(rf'"role"\s*:\s*"(?:{"|".join(_TRANSIENT_ROLES)})"'.encode())
    rng = random.Random(seed)
    found = []
    for _ in range(80):
        monkeypatch.setattr(slot_window_tail, "_SEARCH_BYTES", rng.choice([1, 9, 40, 333, 5_000]))
        lines = []
        for _ in range(rng.randint(1, 12)):
            role = rng.choices(["user", "assistant", "queued", "chunk"], [8, 8, 1, 1])[0]
            text = rng.choice(["", "role", '"role": "done"', "内存 😀"]) + "x" * rng.randint(0, 90)
            separators = rng.choice([(", ", ": "), (",", ":"), (" , ", " :   ")])
            row = {"role": role, "content": text}
            lines.append(json.dumps(row, separators=separators, ensure_ascii=rng.random() < 0.5))
        data = "\n".join(lines).encode()
        start = rng.randrange(len(data))
        found.append(transient.search(data, start) is not None)
        assert _may_hold(tmp_path / "chat.jsonl", data, start) is found[-1]
    assert any(found) and not all(found)


def test_a_file_that_got_shorter_meanwhile_proves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(slot_window_tail, "_SEARCH_BYTES", 2_000)
    path = tmp_path / "chat.jsonl"
    data = b'{"role": "user"}\n' * 500
    assert not _may_hold(path, data)
    _Search(monkeypatch, before=lambda: os.truncate(path, 4_000))
    assert _may_hold(path, data)


# -- the chain of writes -------------------------------------------------------------


def _stamp(path: Path) -> tuple[int, int, int, int, int]:
    return history_line_writes.file_stamp(os.stat(path))


def _append(path: Path, data: bytes, *, says: int | None = None) -> None:
    with history_line_writes.appending(path) as append:
        with open(path, "ab") as handle:
            handle.write(data)
        append.wrote = len(data) if says is None else says


@pytest.fixture
def file(tmp_path: Path, looks: None) -> Path:
    path = tmp_path / "chat.jsonl"
    path.write_bytes(b"first line\nrow\n")
    return path


def _written_by_nobody(file: Path) -> None:
    with open(file, "ab") as handle:
        handle.write(b"row\n")


_ENDS: dict[str, Callable[[Path], None]] = {
    "another writer": _written_by_nobody,
    "another writer before ours": lambda f: (_written_by_nobody(f), _append(f, b"row\n"))[1],
    "a size that does not add up": lambda f: _append(f, b"row\n", says=3),
    "a writer that reports nothing": lambda f: history_line_writes.invalidated([f]),
    "a second invalidation": lambda f: (
        _append(f, b"row\n"),
        history_line_writes.invalidated([f]),
        history_line_writes.invalidated([f]),
    )[2],
    "a deleted file": history_line_writes.forget,
}


@pytest.mark.parametrize("name", list(_ENDS))
def test_a_chain_ends(file: Path, name: str) -> None:
    mark = history_line_writes.begin(file, _stamp(file))
    _ENDS[name](file)
    assert history_line_writes.follow(file, _stamp(file), mark) is None
    # A later write of ours does not bring it back.
    _append(file, b"row\n")
    assert history_line_writes.follow(file, _stamp(file), mark) is None


def test_a_failed_append_ends_the_chain(file: Path) -> None:
    mark = history_line_writes.begin(file, _stamp(file))
    with pytest.raises(OSError, match="full"), history_line_writes.appending(file):
        raise OSError("full")
    assert history_line_writes.follow(file, _stamp(file), mark) is None


def test_a_reader_that_begins_between_a_write_and_its_report_keeps_its_mark(file: Path) -> None:
    with history_line_writes.appending(file) as append:
        with open(file, "ab") as handle:
            handle.write(b"row\n")
        append.wrote = 4
        mark = history_line_writes.begin(file, _stamp(file))
    history_line_writes.invalidated([file])
    assert history_line_writes.follow(file, _stamp(file), mark) == mark
    assert history_line_writes.begin(file, _stamp(file)) == mark  # the next reader shares it


def test_few_chains_are_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history_line_writes, "_MAX_FILES", 2)
    files = [tmp_path / name for name in "abc"]
    for path in files:
        path.write_bytes(b"row\n")
    marks = [history_line_writes.begin(path, _stamp(path)) for path in files[:2]]
    assert history_line_writes.follow(files[0], _stamp(files[0]), marks[0]) == marks[0]
    history_line_writes.begin(files[2], _stamp(files[2]))
    # The one that was asked for last stays, the other makes room.
    assert history_line_writes.follow(files[0], _stamp(files[0]), marks[0]) == marks[0]
    assert history_line_writes.follow(files[1], _stamp(files[1]), marks[1]) is None
