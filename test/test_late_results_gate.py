"""Only an ordinary result goes on a later row, and every read refuses what a save would.

Ordinary: the row's id is short and plain, as the gateway makes them, and the row with its
result is a line that can be read again. All else is written whole, as it was before.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_late_results_random_saves import WINDOW
from test_late_results_readers import KEY, OUT, WORD, _big_chat, _lines, _rotate, _row
from test_late_results_saves import _carriers, _end, _output_of, chat  # noqa: F401 -- a fixture

from kiro_crew import history_archive_text
from kiro_crew import history_late_results as late
from kiro_crew.dashboard import chat_persistence, late_results
from kiro_crew.dashboard.slot_persistence import transcript_merge
from kiro_crew.dashboard.slot_persistence.transcript_merge import _diff_dropped_message_lines
from kiro_crew.history_schema import mint_row_mid


def _every_read(path: Path, rows: list[dict]) -> list[list[dict]]:
    """*rows* as each way to read a chat gives them, without what they carry."""
    path.write_text("".join(_lines(rows)))
    with open(path, "rb") as handle:
        streamed = list(late.saved_rows(handle, path, label="test"))
    first = len(_lines(rows)[0])
    reads = [
        late.merged(rows),
        list(late.newest_first(reversed(rows)))[::-1],
        streamed,
        [*late.completed(rows[:1], path, first), *late.merged(rows)[1:]],
        [json.loads(line) for line in late.settled(_lines(rows))],
    ]
    return [[{**r, "meta": late.without_carried(r["meta"])} for r in read] for read in reads]


def test_the_ids_the_gateway_makes_are_ordinary() -> None:
    row = _row("tool", "Tool: a", mint_row_mid())
    assert late.fitted(row, OUT)["meta"]["output"] == "outneedle"


@pytest.mark.parametrize("mid", ["m" * 65, "\u00e9", 'm"1', "m/1", "m\n", "\ud800"])
def test_no_read_gives_a_result_to_a_row_with_another_kind_of_id(tmp_path, mid) -> None:
    rows = [_row("tool", "Tool: a", mid), _row("user", "x", "m-2", **{mid: {**OUT, **WORD}})]
    for read in _every_read(tmp_path / "k.jsonl", rows):
        assert read == [rows[0], _row("user", "x", "m-2")]
    assert b"complete" not in late.file_copy("".join(_lines(rows)).encode())


def test_a_result_that_moves_leaves_one_that_no_read_gives_where_it_is() -> None:
    odd = {"\u00e9": {"done": True, "output": "other"}}
    rows = [_row("tool", "Tool: a", "m-1"), _row("user", "x", "m-2", **{"m-1": OUT}, **odd)]
    first, second = map(json.loads, late.settled(_lines(rows)))
    assert first["meta"]["output"] == "outneedle"
    assert second == _row("user", "x", "m-2", **odd)


def test_a_whole_write_works_with_any_id_in_a_list(chat) -> None:  # noqa: F811
    head, *lines = chat.path.read_text().splitlines(keepends=True)
    last = late.carrying(json.loads(lines[-1]), {"\ud800": OUT})
    chat.path.write_text("".join([head, *lines[:-1], json.dumps(last) + "\n"]))
    row = _end(chat)
    chat.slot._turn_admission_reserved = False
    chat.state._flush_dirty_slots()
    assert not chat.slot._dirty and _output_of(chat, row) == ["outneedle"]


@pytest.mark.parametrize("letter", ["b", "\u00e9"])
def test_no_read_gives_a_row_more_than_a_line_may_hold(tmp_path, monkeypatch, letter) -> None:
    """The limit is for bytes in the file, where one letter can take six."""
    big = {"done": True, "output": letter * (1_500 if letter == "b" else 250)}
    rows = [_row("tool", "Tool: " + "a" * 1_500, "m-1"), _row("user", "x", "m-2", **{"m-1": big})]
    monkeypatch.setattr(late, "RECORD_CAP", 2_500)
    for read in _every_read(tmp_path / "k.jsonl", rows):
        assert read == [rows[0], _row("user", "x", "m-2")]
    assert late.settled(_lines(rows)) == _lines(rows)


def test_an_apps_copy_has_no_piece_of_a_reply_that_no_read_joins(monkeypatch) -> None:
    piece = {"row_text": {**WORD["row_text"], "at": 801}}
    saved = [_row("assistant", "a" * 800 + " ", "m-1"), _row("user", "x", "m-2", **{"m-1": piece})]
    monkeypatch.setattr(late, "RECORD_CAP", len(json.dumps(saved[0])) + 5)
    copy = late.file_copy("".join(_lines(saved)).encode())
    assert b"complete" not in copy
    assert json.loads(copy.splitlines()[0]) == saved[0]


def test_an_apps_copy_makes_no_line_longer(monkeypatch) -> None:
    """The carrier's text is not escaped in the file that was brought in."""
    saved = [_row("user", "\u2028" + "\u00e9" * 250, "m-3", **{"m-1": {**OUT, **WORD}})]
    raw = (json.dumps(saved[0], ensure_ascii=False) + "\n").encode()
    monkeypatch.setattr(late, "RECORD_CAP", 1_000)
    copy = late.file_copy(raw)
    assert b"complete" not in copy and b"outneedle" in copy and len(copy) < len(raw)


def test_a_carrier_that_would_get_too_long_keeps_its_line(monkeypatch) -> None:
    """Its text is not escaped in the file that was brought in. Written again it would be."""
    saved = [_row("tool", "Tool: a", "m-1"), _row("user", "\u00e9" * 250, "m-3", **{"m-1": OUT})]
    lines = [json.dumps(row, ensure_ascii=False) + "\n" for row in saved]
    monkeypatch.setattr(late, "RECORD_CAP", 1_000)
    settled = late.settled(lines)
    text = late.put_in_text("".join(lines), {"m-1": {"input": "more"}})
    for got in (settled, text.splitlines(keepends=True)):
        assert json.loads(got[0])["meta"]["output"] == "outneedle" and got[1] == lines[1]


def test_a_rotation_archives_a_row_too_long_with_its_result_as_it_is(tmp_path, monkeypatch) -> None:
    big = {"done": True, "output": "b" * 1_500}
    saved = [
        _row("tool", "Tool: " + "a" * 1_500, "m-1"),
        _row("user", "y", "m-2", **{"m-1": big}),
        *(_row("user", "w" * 900, f"m-{n}") for n in (5, 6, 7)),
    ]
    log, path = _big_chat(tmp_path, monkeypatch, *saved)
    monkeypatch.setattr(late, "RECORD_CAP", 2_500)
    assert _rotate(log, path, monkeypatch, 2) == 3
    [segment] = history_archive_text.rotated_segment_paths(tmp_path, KEY)
    assert segment.read_text().splitlines(keepends=True)[1:] == _lines(saved[:3])


#: a and b are replies with one id, each without its last word; c and d each carry a word.
@pytest.mark.parametrize(
    ("order", "want"),
    [
        ("abc", ["first ", "other one"]),
        ("acb", ["first one", "other "]),
        ("acbd", ["first one", "other two"]),
        ("abcd", ["first ", "other two"]),
    ],
)
def test_chat_search_export_archive_and_rewind_give_a_word_to_the_same_row(
    tmp_path, monkeypatch, order, want
) -> None:
    """Of two rows with one id, the nearest one before the row that carries it."""

    def word(text: str) -> dict:
        return {"m-1": {"row_text": {"role": "assistant", "at": 6, "text": text}}}

    made = {
        "a": _row("assistant", "first ", "m-1"),
        "b": _row("assistant", "other ", "m-1"),
        "c": _row("user", "x", "m-2", **word("one")),
        "d": _row("user", "y", "m-3", **word("two")),
    }
    rest = [_row("user", "w" * 900, f"m-{n}") for n in (5, 6, 7, 8)]
    log, path = _big_chat(tmp_path, monkeypatch, *(made[kind] for kind in order), *rest)
    raw = path.read_bytes()
    lines = raw.decode().splitlines(keepends=True)

    def said(saved: list[str]) -> list[str]:
        rows = [json.loads(line) for line in saved]
        return [row["content"] for row in rows if row.get("role") == "assistant"]

    shown = [row["content"] for row in log.read_messages_chained_full(KEY)]
    assert [text for text in shown if text[:6] in ("first ", "other ")] == want
    found = [text for text in log._iter_message_texts(KEY) if text[:5] in ("first", "other")]
    assert [text.strip() for text in found] == [text.strip() for text in want]
    assert said(late.file_copy(raw).decode().splitlines()) == want
    assert said(_diff_dropped_message_lines(lines, lines[:1])) == want
    assert _rotate(log, path, monkeypatch, 2)
    [segment] = history_archive_text.rotated_segment_paths(tmp_path, KEY)
    assert said(segment.read_text().splitlines()) == want


def test_a_rewind_archives_a_result_on_one_of_two_rows_with_one_id() -> None:
    """Two rows of a file that was brought in can have one id."""
    first, second = _row("tool", "Tool: a", "m-1"), _row("tool", "Tool: b", "m-1")
    head = json.dumps({"_type": "metadata"}) + "\n"
    old = [head, *_lines([first, late.carrying(second, {"m-1": OUT})])]
    dropped = [json.loads(line) for line in _diff_dropped_message_lines(old, [head])]
    assert [row["meta"].get("output") for row in dropped] == ["outneedle", None]


def test_a_whole_write_gives_no_second_row_of_an_id_the_result(chat) -> None:  # noqa: F811
    row = _end(chat, "one")
    chat.slot.append("user", "words", "")
    chat.state._flush_dirty_slots()
    assert _carriers(chat)
    older = {"role": "tool", "content": "Tool: b", "meta": {"mid": row["meta"]["mid"]}}
    chat.slot.messages.insert(0, older)
    chat.slot._disk_window_len += 1
    chat.slot._pending_rewrite = chat.slot._dirty = True
    chat.slot._turn_admission_reserved = False
    chat.state._flush_dirty_slots()
    assert _output_of(chat, row) == [None, "one"]


@pytest.mark.parametrize("rewrite", [False, True])
@pytest.mark.parametrize("carrier", ["m-2", "m-1", None])
@pytest.mark.parametrize("carrier_first", [False, True])
@pytest.mark.parametrize("ended", [False, True])
def test_a_whole_write_leaves_the_result_with_the_open_row_before_its_carrier(
    chat, ended, carrier_first, carrier, rewrite  # noqa: F811
) -> None:
    """A row before the window and one in it have one id, as a file brought in can."""
    first, second = _row("tool", "Tool: a", "m-1"), _row("tool", "Tool: b", "m-1")
    if ended:
        second["meta"].update(done=True, output="two")
    words = [_row("user", "words", f"m-a{n}") for n in range(WINDOW)]
    last = _row("user", "x", carrier or "", **{"m-1": {**OUT, "output": "one"}})
    if carrier is None:
        del last["meta"]["mid"]
    pair = [last, second] if carrier_first else [second, last]
    head = chat.path.read_text().splitlines(keepends=True)[0]
    chat.path.write_text("".join([head, *_lines([first, *words, *pair])]))
    chat.reopen()
    assert 0 < chat.slot._disk_older_count < len(words)
    want = ["one", "two" if ended else None] if carrier_first or ended else [None, "one"]
    for again in (False, True):
        tools = [row["meta"].get("output") for row in chat.read() if row["role"] == "tool"]
        assert tools == want
        if not again:
            chat.slot._pending_rewrite, chat.slot._dirty = rewrite, True
            chat.state._flush_dirty_slots()
            assert not chat.slot._dirty


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r"])
def test_the_rows_after_the_first_ones_are_found_by_their_number(tmp_path, end) -> None:
    path = tmp_path / "k.jsonl"
    assert late.end_of("", path) == 0
    lines = ["{}", "a\u2028\u00e9", "bbb", "cc"]
    path.write_bytes(end.join([*lines, ""]).encode())
    for kept in range(1, 4):
        prefix = "".join(f"{line}\n" for line in lines[1 : kept + 1])
        want = len(end.join([*lines[: kept + 1], ""]).encode())
        assert late.end_of(prefix, path) == want
        assert late.end_of(prefix.replace("bbb", "b"), path) == want
    path.write_bytes(end.join(lines).encode())
    assert late.end_of("a\nbbb\ncc", path) == path.stat().st_size


@pytest.mark.parametrize("torn", [1, 2, 3])
@pytest.mark.parametrize("stream", [True, False])
def test_a_whole_write_keeps_the_result_of_a_row_it_takes_for_another_writers(
    chat, monkeypatch, stream, torn  # noqa: F811
) -> None:
    """A line that a crash cut short counts as a row, so the last rows before the window are
    not in the prefix. They are written as if another writer had added them."""
    if not stream:
        monkeypatch.setattr(transcript_merge, "_streamed_prefix_source", lambda *_args: None)
    write = chat_persistence.atomic_write
    words = [_row("user", f"words {n}", f"m-a{n}") for n in range(WINDOW)]
    head = chat.path.read_text().splitlines(keepends=True)[0]
    for at in range(1, WINDOW - 2):
        row = _row("tool", "Tool: a", "m-1")
        so_far = _row("tool", "Tool: b", "m-2", **{"m-1": {"input": "ls", "output": "out"}})
        rows = [*words[:at], row, so_far, _row("user", "x", "m-3", **{"m-1": OUT}), *words[at:]]
        first, *rest = _lines(rows)
        cut = ['{"role": "user", "content": "torn\n'] * torn
        chat.path.write_text("".join([head, first, *cut, *rest]))
        chat.reopen()
        for fails in (True, False, False):
            broken = Mock(side_effect=OSError("disk full"))
            monkeypatch.setattr(chat_persistence, "atomic_write", broken if fails else write)
            chat.slot._dirty = True
            chat.state._flush_dirty_slots()
            assert chat.slot._dirty is fails and _output_of(chat, row) == ["outneedle"], at
            assert [r["meta"].get("input") for r in chat.read() if r["role"] == "tool"][0] == "ls"
            assert fails or chat.path.read_text().count("outneedle") == 1, at


#: Of a file: w is a full window of words, t an open tool row, c what carries a result for it.
#: All the tool rows have one id. The number of rows a rewind takes off the end.
@pytest.mark.parametrize(
    ("rows", "gone"),
    [("wct", 0), ("twtc", 2), ("wttc", 2), ("wttc", 1), ("wtct", 1), ("twc", 1), ("wtctc", 2)],
)
def test_a_rewrite_leaves_each_row_kept_with_what_it_had(chat, rows, gone) -> None:  # noqa: F811
    made = {
        "w": [_row("user", "words", f"m-a{n}") for n in range(WINDOW)],
        "t": [_row("tool", "Tool: a", "m-1")],
        "c": [_row("user", "x", "m-2", **{"m-1": OUT})],
    }
    head = chat.path.read_text().splitlines(keepends=True)[0]
    chat.path.write_text("".join([head, *_lines([row for kind in rows for row in made[kind]])]))
    chat.reopen()
    before = [row["meta"].get("output") for row in chat.read() if row["role"] == "tool"]
    if gone:
        del chat.slot.messages[-gone:]
    chat.slot._pending_rewrite = chat.slot._dirty = True
    chat.state._flush_dirty_slots()
    after = [row["meta"].get("output") for row in chat.read() if row["role"] == "tool"]
    assert not chat.slot._dirty and after == before[: rows[: len(rows) - gone].count("t")]


def test_a_copy_takes_an_edit_for_one_of_two_rows_with_one_id(chat) -> None:  # noqa: F811
    row = _end(chat)
    row["meta"]["file_changes"] = [{"path": "a"}]  # a card belongs on its own row
    older = {"role": "tool", "content": "Tool: older", "meta": {"mid": row["meta"]["mid"]}}
    got = late_results.with_unsaved(chat.slot, [older, *chat.read()])
    said = [r for r in got if (r.get("meta") or {}).get("mid") == row["meta"]["mid"]]
    assert said[0] == older and said[1]["meta"]["output"] == "outneedle"


def test_a_save_writes_too_long_a_pair_whole(chat, monkeypatch) -> None:  # noqa: F811
    row = _end(chat, "b" * 1_500)
    for module in (late_results, late):
        monkeypatch.setattr(module, "RECORD_CAP", 1_500)
    chat.slot.append("user", "words", "")
    chat.slot._turn_admission_reserved = False
    chat.state._flush_dirty_slots()
    assert chat.whole == 1 and not _carriers(chat)
    assert _output_of(chat, row) == ["b" * 1_500]


def test_a_save_writes_a_row_with_another_kind_of_id_whole(chat) -> None:  # noqa: F811
    chat.slot.append("tool", "Tool: b", "", meta={"mid": "\u00e9" * 9})
    chat.state._flush_dirty_slots()
    row = _end(chat)
    chat.whole = 0
    chat.slot.append("user", "words", "")
    chat.slot._turn_admission_reserved = False
    chat.state._flush_dirty_slots()
    assert chat.whole == 1 and not _carriers(chat)
    assert _output_of(chat, row) == ["outneedle"]
