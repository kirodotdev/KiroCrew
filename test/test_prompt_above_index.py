"""The prompt above a page is found through the row index, and is the one a scan finds.

A scan of the rows above a page decodes them all. The index says where each stride of rows
begins, so the lines that can be a prompt are found by their bytes and only those are
decoded, and what a stride holds is known the next time.
"""

from __future__ import annotations

import json
import os
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from transcript_ops_helpers import KEY, Chat, Reads, look_as_on_windows, walk

from kiro_crew import history_indexed_file, history_page_index, history_projection
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.constants import SUBAGENT_COMPLETION_PREFIX
from kiro_crew.dashboard import prompt_above
from kiro_crew.history import ConversationLog
from kiro_crew.history_indexed_file import FileMoved, IndexedFile, Line

_COMPLETION = f"{SUBAGENT_COMPLETION_PREFIX}\nAgent `abc123` (kirocrew) completed\n\nok"

_LINES: list[bytes] = [
    b'{"role": "user", "content": "a typed prompt"}\n',
    json.dumps({"role": "user", "content": "内存 😀"}).encode() + b"\n",
    json.dumps({"role": "user", "content": "内存 😀"}, ensure_ascii=False).encode() + b"\n",
    b'{"role": "user", "content": "a steer", "meta": {"steerState": "accepted"}}\n',
    b'{ "content" : "spaced" , "role" : "user" }\n',
    b'{"role": "user", "content": "timed", "ts": "2026-10-01T00:00:00"}\n',
    b'{"role": "\\u0075ser", "content": "escaped"}\n',
    b'{"role": "us\\u0065r", "content": "escaped"}\n',
    b'{"role": "user", "content": "typed", "meta": {"kas_marker": true, "human": true}}\n',
    # These name the role and are no prompts.
    b'{"role": "user", "content": "", "meta": {"steerState": "retracted"}}\n',
    json.dumps({"role": "user", "content": _COMPLETION}).encode() + b"\n",
    b'{"role": "tool", "content": "x", "meta": {"args": {"user": "user"}}}\n',
    b'{"role": "assistant", "content": "she said \\"user\\" \\u001b[0m \\u0070"}\n',
    b'{"role": "tool", "content": "x", "ts": "2026-10-01T00:00:00"}\n',
    b'{"role": "user", "content": "", "ts": "2026", "meta": {"steerState": "retracted"}}\n',
    b'{"role": ["user"], "content": "no such role"}\n',
    b'{"role": "user", "content": "a workflow marker", "meta": {"kas_marker": true}}\n',
]


def _line(rng: random.Random) -> bytes:
    if rng.random() < 0.25:
        return rng.choice(_LINES)
    return json.dumps({"role": "assistant", "content": "s" * rng.randint(1, 90)}).encode() + b"\n"


def _scan(rows: list[dict], before: int, budget: int) -> prompt_above.Found | None:
    for i in range(before - 1, max(0, before - budget) - 1, -1):
        if prompt_above.is_prompt_row(rows[i]):
            return i, rows[i]
    return None


def _small_strides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history_projection, "_TRANSCRIPT_PAGE_INDEX_STRIDE", 2)
    monkeypatch.setattr(history_projection, "_TRANSCRIPT_PAGE_INDEX_MAX_CHECKPOINTS", 8)


def test_the_lines_below_hold_prompts_and_their_likes() -> None:
    prompts = [prompt_above.is_prompt_row(json.loads(line)) for line in _LINES]
    assert prompts == [True] * 9 + [False] * 8


@pytest.mark.parametrize("seed", range(13))
def test_it_is_the_prompt_a_scan_finds_after_any_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    if seed >= 10:
        look_as_on_windows(monkeypatch)
    _small_strides(monkeypatch)
    monkeypatch.setattr(history_page_index, "PERSIST_BYTES", 1_500 if seed % 2 else 10**9)
    rng = random.Random(seed)
    chat = Chat(tmp_path, rng, monkeypatch, line=_line)
    for step in range(90):
        operation = rng.choice(chat.operations())
        operation()
        rows, _places = walk(chat.path)
        for _ in range(3):
            before = rng.randint(0, len(rows))
            budget = rng.choice([0, 1, 2, 5, 11, 10_000])
            log = chat.log
            found = prompt_above.scan_durable(log, KEY, before, budget=budget)
            where = (seed, step, operation.__name__, before, budget)
            assert found == _scan(rows, before, budget), where
            paged = prompt_above.newest_durable_prompt_before(log, KEY, before, budget=budget)
            assert found == paged, where


def test_a_prompt_on_the_first_line_is_found_after_each_write_of_that_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat of an old release has no metadata line, so what a memory pass notes goes into row 0."""
    _small_strides(monkeypatch)
    log = ConversationLog(base_dir=tmp_path)
    lines = [b'{"role": "user", "content": "the prompt"}\n']
    lines += [b'{"role": "assistant", "content": "s"}\n'] * 9
    log._path(KEY).write_bytes(b"".join(lines))
    log._invalidate_cache(KEY)
    notes: list[Callable[[], None]] = [
        lambda: log.advance_consolidation_sub_offset(KEY, 0, 3, 0),
        lambda: log.mark_consolidated(KEY, 2),
    ]
    for note in notes:
        before = log._path(KEY).read_bytes()
        note()
        assert log._path(KEY).read_bytes() != before
        found = _ask(log, before=10)
        assert found is not None and (found[0], found[1]["content"]) == (0, "the prompt")


@pytest.mark.parametrize("seed", range(4))
def test_a_chat_of_several_files_is_searched_across_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    _small_strides(monkeypatch)
    rng = random.Random(seed)
    log = ConversationLog(base_dir=tmp_path)
    counts = [rng.randint(0, 40), 0, rng.randint(1, 9), rng.randint(0, 3)]
    keys = [f"dashboard:chat-{i}" for i in range(len(counts))]
    for i, (key, count) in enumerate(zip(keys, counts)):
        head = {"_type": "metadata", "created_at": f"2026-10-0{i + 1}T00:00:00", "tab_id": "one"}
        lines = [json.dumps(head).encode() + b"\n"] + [_line(rng) for _ in range(count)]
        log._path(key).write_bytes(b"".join(lines))
        log._invalidate_cache(key)
    log.invalidate_tab_id_cache()
    rows = log.read_messages_chained(keys[2])
    assert len(rows) == sum(counts)

    for before in range(len(rows) + 1):
        for budget in (1, 4, 10_000):
            found = prompt_above.scan_durable(log, keys[2], before, budget=budget)
            assert found == _scan(rows, before, budget), (before, budget)


# -- what it costs ---------------------------------------------------------------------

ROWS = 2_800
STRIDE = 4
PROMPT = 1_203


@pytest.fixture(params=["here", "windows"])
def long_chat(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> ConversationLog:
    """A chat with 700 saved positions and one prompt, far above its end. Its file shows its
    times as it does here, and as it does on Windows."""
    if request.param == "windows":
        look_as_on_windows(monkeypatch)
    monkeypatch.setattr(history_projection, "_TRANSCRIPT_PAGE_INDEX_STRIDE", STRIDE)
    log = ConversationLog(base_dir=tmp_path)
    lines = [json.dumps({"_type": "metadata", "created_at": "2026-10-01T00:00:00+00:00"})]
    for i in range(ROWS):
        role = "user" if i == PROMPT else "tool"
        lines.append(json.dumps({"role": role, "content": f"row {i} {'x' * 400}"}))
    log._path(KEY).write_bytes(("\n".join(lines) + "\n").encode())
    log._invalidate_cache(KEY)
    assert log.read_messages_chained_page(KEY, limit=1).total == ROWS
    return log


class _Decoded:
    """Counts the rows a log decodes."""

    def __init__(self, log: ConversationLog, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rows = 0
        reads = log._read_projection
        real = reads._message_record

        def counted(raw: bytes) -> dict | None:
            self.rows += 1
            return real(raw)

        monkeypatch.setattr(reads, "_message_record", counted)


def _ask(log: ConversationLog, before: int = ROWS - 101) -> prompt_above.Found | None:
    return prompt_above.scan_durable(log, KEY, before, budget=10_000)


def test_only_the_prompt_is_decoded_and_the_way_to_it_is_read_once(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    decoded = _Decoded(long_chat, monkeypatch)

    first = _ask(long_chat)
    assert first is not None and first[0] == PROMPT
    # Once to see that it is a prompt. No other row names the role.
    assert decoded.rows == 1

    searched = _searched(monkeypatch)
    with Reads().counted(monkeypatch) as reads:
        for before in (ROWS - 101, ROWS - 102, ROWS - 300, PROMPT + 1):
            assert _ask(long_chat, before) == first
    assert searched == []
    assert decoded.rows == 1 + 4
    assert reads.calls < 4 * 6, reads.names
    assert reads.bytes < 4 * 20_000  # of a file of 1,2 MB


def test_a_whole_row_of_another_role_is_not_decoded_for_the_words_in_it(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tool call can hold the word in its arguments. Its line says its role first."""
    path = long_chat._path(KEY)
    head, *rows = path.read_bytes().splitlines(keepends=True)
    call = {"role": "tool", "content": "x", "ts": "2026-10-01T00:00:00", "meta": {"user": "user"}}
    for row in range(ROWS - 150, ROWS - 110):
        rows[row] = json.dumps(call).encode() + (b"\r\n" if row % 2 else b"\n")
    path.write_bytes(head + b"".join(rows))
    long_chat.read_messages_chained_page(KEY, limit=1)

    decoded = _Decoded(long_chat, monkeypatch)
    found = _ask(long_chat)
    assert found is not None and found[0] == PROMPT
    assert decoded.rows == 1


def _searched(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The strides whose lines are looked through from here on."""
    strides: list[int] = []
    real = IndexedFile.lines

    def lines(file: IndexedFile, stride: int, wanted: Callable[[bytes], bool]) -> list[Line]:
        strides.append(stride)
        return real(file, stride, wanted)

    monkeypatch.setattr(IndexedFile, "lines", lines)
    return strides


_OWN_WRITES: dict[str, Callable[[ConversationLog], Any]] = {
    "appends": lambda log: [log.append(KEY, "assistant", f"new {i}") for i in range(3)],
    "a first line": lambda log: log.update_metadata(KEY, {"title": "another title"}),
    "both": lambda log: (log.mark_consolidated(KEY, 7), log.append(KEY, "assistant", "new")),
}


@pytest.mark.parametrize("name", list(_OWN_WRITES))
def test_a_write_of_this_process_forgets_nothing(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    first = _ask(long_chat)
    _OWN_WRITES[name](long_chat)
    long_chat.read_messages_chained_page(KEY, limit=100)  # the page is read before the prompt
    decoded = _Decoded(long_chat, monkeypatch)

    searched = _searched(monkeypatch)
    with Reads().counted(monkeypatch) as reads:
        assert _ask(long_chat) == first

    assert searched == []
    assert decoded.rows == 1
    assert reads.calls < 6, reads.names
    assert reads.bytes < 20_000


def test_a_write_of_another_program_forgets_it_all(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even one that keeps the size, the time and every byte the index checks."""
    assert _ask(long_chat) is not None
    path = long_chat._path(KEY)
    before = path.stat()
    data = path.read_bytes()
    prompt = b'{"role": "user", "content": "row %d ' % PROMPT
    assert data.count(prompt) == 1
    other = path.with_name("other.tmp")
    other.write_bytes(data.replace(prompt, prompt.replace(b'"user"', b'"tool"')))
    replace_with_retry(other, path)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size

    assert _ask(long_chat) is None

    with open(path, "ab") as handle:
        handle.write(_LINES[0])
    found = _ask(long_chat, before=ROWS + 1)
    assert found == (ROWS, json.loads(_LINES[0]))


# -- a file that changes under the read ------------------------------------------------


def _paged(log: ConversationLog, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The ends of the pages the scan page by page reads from here on."""
    ends: list[int] = []
    real = log.read_messages_chained_page

    def counted(key: str, *, limit: int, before: int | None = None, **more: Any) -> Any:
        ends.append(before or 0)
        return real(key, limit=limit, before=before, **more)

    monkeypatch.setattr(log, "read_messages_chained_page", counted)
    return ends


def _when_first_decoded(
    log: ConversationLog, monkeypatch: pytest.MonkeyPatch, change: Callable[[], Any]
) -> None:
    reads = log._read_projection
    real = reads._message_record
    waiting = [change]

    def decoding(raw: bytes) -> dict | None:
        if waiting:
            waiting.pop()()
        return real(raw)

    monkeypatch.setattr(reads, "_message_record", decoding)


def test_a_file_another_program_writes_meanwhile_is_scanned_page_by_page(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = long_chat._path(KEY)
    pages = _paged(long_chat, monkeypatch)

    def rewritten() -> None:
        head, *rows = path.read_bytes().splitlines(keepends=True)
        rows[PROMPT + 5] = _LINES[1]
        path.write_bytes(head + b"".join(rows))
        os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))

    _when_first_decoded(long_chat, monkeypatch, rewritten)
    assert _ask(long_chat) == (PROMPT + 5, json.loads(_LINES[1]))
    assert pages


def test_a_place_behind_the_last_row_is_left_to_the_scan(
    long_chat: ConversationLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file that lost rows since the page was read answers as it always has."""
    pages = _paged(long_chat, monkeypatch)
    _ask(long_chat, before=ROWS + 7)
    assert pages[0] == ROWS + 7


# -- the open file ---------------------------------------------------------------------


def test_a_file_that_is_not_the_one_of_the_index_is_refused(long_chat: ConversationLog) -> None:
    index = long_chat._read_projection._row_index(KEY)
    with open(long_chat._path(KEY), "ab") as handle:
        handle.write(_LINES[0])
    with pytest.raises(FileMoved), history_indexed_file.opened(long_chat, KEY, index):
        raise AssertionError("not reached")
    with (
        pytest.raises(FileMoved),
        history_indexed_file.opened(long_chat, KEY, index._replace(stamp=None)),
    ):
        raise AssertionError("not reached")
