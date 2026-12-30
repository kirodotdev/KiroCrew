"""An archive an earlier release wrote: its rows were cut without their results put on them.

The result is then on a later row, of the same archive file, of a later one, or of the live
file. Each reader of archived rows gives a row its result wherever that is.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_late_results_readers import KEY, OUT, WORD, _chat, _lines, _row

from kiro_crew import history_archive_tail
from kiro_crew import history_late_results as late
from kiro_crew import history_rewrite
from kiro_crew.history import ConversationLog
from kiro_crew.history_archive_rows import read_rotated_range

TITLE = {"row_text": {"role": "tool", "at": 0, "text": "Tool: named", "was": "Tool: a"}, **OUT}


def _parts() -> tuple[list[dict], list[dict], list[dict]]:
    first = [
        _row("tool", "Tool: a", "t-same"),
        _row("tool", "Tool: b", "t-next"),
        _row("tool", "Tool: c", "t-live"),
        _row("tool", "Tool: d", "t-never"),
        _row("user", "one", "u-1", **{"t-same": TITLE}),
    ]
    second = [
        _row("user", "two", "u-2", **{"t-next": OUT}),
        _row("assistant", "I am ", "a-1"),
        _row("tool", "Tool: e", "t-last"),
    ]
    live = [_row("user", "three", "u-3", **{"t-live": OUT, "a-1": WORD, "t-last": OUT})]
    return first, second, live


def _shown(rows: list[dict]) -> list[tuple[str, str | None]]:
    return [(r["content"], (r.get("meta") or {}).get("output")) for r in rows]


WANT = [
    ("Tool: named", "outneedle"),
    ("Tool: b", "outneedle"),
    ("Tool: c", "outneedle"),
    ("Tool: d", None),
    ("one", None),
    ("two", None),
    ("I am complete", None),
    ("Tool: e", "outneedle"),
]


@pytest.fixture
def chat(tmp_path: Path) -> ConversationLog:
    first, second, live = _parts()
    return _chat(tmp_path, first, second, live=live)[0]


def test_the_full_read_puts_every_result_back(chat) -> None:
    for _again in range(2):  # the second one is from the cache
        assert _shown(chat.read_rotated_messages(KEY)) == WANT
    whole = chat._read_projection.read_messages_chained_full(KEY)
    assert _shown(whole) == [*WANT, ("hello", None), ("three", None)]


def test_a_page_puts_every_result_back_wherever_it_is_cut(chat) -> None:
    chat._read_projection.live_and_rotated(KEY)  # records the rows of each archive file
    live = chat._path(KEY)
    for start in range(len(WANT)):
        for end in range(start + 1, len(WANT) + 1):
            rows = read_rotated_range(chat._dir, live, start, end)
            assert rows is not None and _shown(rows) == WANT[start:end], (start, end)


@pytest.mark.parametrize("paged", [False, True])
@pytest.mark.parametrize("skips", [False, True])
def test_the_read_from_the_end_puts_every_result_back(chat, monkeypatch, paged, skips) -> None:
    """*skips*: a reader of tools only, whose results are on rows of another role."""
    monkeypatch.setattr(type(chat._read_projection), "_too_big_to_cache", lambda *_a, **_k: paged)
    skip = (lambda raw: history_archive_tail.other_role(raw, {"tool"})) if skips else None
    rows, whole = history_archive_tail.newest_first(chat, KEY, list, skip=skip)
    got = _shown(rows)[::-1]
    assert whole
    tools = [row for row in WANT if row[0].startswith("Tool")]
    assert [row for row in got if row[0].startswith("Tool")] == tools
    if not skips:
        assert got == [*WANT, ("hello", None), ("three", None)]


def test_live_rows_that_are_passed_still_give_their_results(chat) -> None:
    rows, _whole = history_archive_tail.newest_first(chat, KEY, list, pass_live=2)
    assert _shown(rows)[::-1] == WANT


def test_a_result_saved_after_the_first_read_is_shown(tmp_path) -> None:
    first, second, live = _parts()
    chat, _ = _chat(tmp_path, first, second, live=[])
    assert dict(_shown(chat.read_rotated_messages(KEY)))["Tool: c"] is None
    with chat._path(KEY).open("a") as saved:
        saved.writelines(_lines(live))
    assert _shown(chat.read_rotated_messages(KEY)) == WANT


def test_the_live_file_is_not_searched_when_no_archived_row_waits(tmp_path, monkeypatch) -> None:
    done = _row("tool", "Tool: a", "m-1")
    done["meta"].update(OUT)
    chat, _ = _chat(tmp_path, [done], live=[_row("user", "x", "m-2")])
    monkeypatch.setattr(late, "_opened", lambda path: pytest.fail(f"read {path}"))
    assert _shown(chat.read_rotated_messages(KEY)) == [("Tool: a", "outneedle")]


def test_a_chat_archived_by_an_earlier_release_and_opened_again(tmp_path, monkeypatch) -> None:
    """The round trip: saved here, archived there, read here."""
    first, second, live = _parts()
    chat, _ = _chat(tmp_path, live=[*first, *second, *live])
    before = _shown(chat.read_messages(KEY))
    path = chat._path(KEY)
    with monkeypatch.context() as earlier:
        earlier.setattr(history_rewrite, "settled", lambda lines: lines)
        earlier.setattr("kiro_crew.history._SESSION_MAX_BYTES", 1)
        earlier.setattr("kiro_crew.history._SESSION_KEEP_LINES", 2)
        assert chat._maybe_rotate(path, KEY)
    again = ConversationLog(tmp_path)
    assert any("late" in json.dumps(r) for r in again.read_rotated_messages(KEY))
    assert _shown(again._read_projection.read_messages_chained_full(KEY)) == before
