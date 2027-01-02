"""How a read looks for tool results saved on later rows: in small steps, and once.

The search runs beside the chats of a gateway, so one step may not cover a whole file, a
second page may not search the same bytes again, and a read of the whole file may not hold
all the results.
"""

from __future__ import annotations

import json
import os
import random
from pathlib import Path

import pytest

from kiro_crew import history_late_results as late
from kiro_crew.atomic_write import replace_with_retry


def _row(mid: str, content: str = "x", role: str = "user", **results: str) -> dict:
    row = {"role": role, "content": content, "meta": {"mid": mid}}
    carried = {key: {"done": True, "output": text} for key, text in results.items()}
    return late.carrying(row, carried) if carried else row


def _write(path: Path, rows: list[dict], end: str = "\n") -> list[int]:
    """Write *rows* and give the byte each begins at."""
    lines = [json.dumps(row).encode() + b"\n" for row in rows]
    path.write_bytes(b"".join(lines)[: None if end else -1])
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    return starts[:-1]


def _reads(monkeypatch) -> list[tuple[int, int]]:
    """The byte ranges searched for results from now on."""
    seen: list[tuple[int, int]] = []
    search = late._marked

    def noted(handle, start, stop, *mark):
        if not mark:
            seen.append((start, stop))
        return search(handle, start, stop, *mark)

    monkeypatch.setattr(late, "_marked", noted)
    return seen


@pytest.mark.parametrize("seed", range(6))
def test_every_start_and_step_finds_the_same_rows(tmp_path, monkeypatch, seed) -> None:
    rng = random.Random(seed)
    path = tmp_path / "a.jsonl"
    rows = [
        _row(f"m-{i}", "é" * rng.randrange(60), **({f"t{i}": "out"} if rng.random() < 0.4 else {}))
        for i in range(40)
    ]
    starts = _write(path, rows, end=rng.choice(["\n", ""]))
    want = [(at, row) for at, row in zip(starts, rows) if late.carried(row)]
    for step in (1 << 20, 97, 31):
        monkeypatch.setattr(late, "_CHUNK", step)
        late._scanned.clear()
        for at in rng.sample(starts, len(starts)):
            for start in (at, max(0, at - 1)):  # where a line begins, or the one before ends
                got = late.carriers(path, start)
                if rng.random() < 0.3:  # a reader that has what it wants stops
                    assert next(got, None) == next((w for w in want if w[0] >= at), None)
                    got.close()
                else:
                    assert list(got) == [w for w in want if w[0] >= at]


def test_no_step_searches_more_than_a_megabyte(tmp_path, monkeypatch) -> None:
    path = tmp_path / "a.jsonl"
    _write(
        path, [_row("m-1", "x" * (3 << 20)), _row("m-2", t1="out"), _row("m-3", "y" * (2 << 20))]
    )
    sizes: list[int] = []

    class _Handle:
        def __init__(self, real) -> None:
            self.real = real

        def __getattr__(self, name):
            return getattr(self.real, name)

        def read(self, size):
            sizes.append(size)
            return self.real.read(size)

    with open(path, "rb") as real:
        assert len(list(late._places(_Handle(real), path, 0))) == 1
    assert len(sizes) >= 6 and max(sizes) <= 1 << 20


def test_pages_of_one_file_search_each_byte_once(tmp_path, monkeypatch) -> None:
    path = tmp_path / "a.jsonl"
    rows = [_row(f"m-{i}", **({"t1": "out"} if i == 70 else {})) for i in range(100)]
    starts, size = _write(path, rows), path.stat().st_size
    waiting = [_row("t0", "Tool: a", role="tool")]  # its result never came
    searched = _reads(monkeypatch)

    for first in (80, 50, 20, 80, 50, 20):
        assert late.completed(waiting, path, starts[first]) == waiting

    assert [r for r in searched if r[0] < r[1]] == [
        (starts[80], size),
        (starts[50], starts[80]),
        (starts[20], starts[50]),
    ]

    with open(path, "ab") as handle:  # the chat goes on: only what is new is searched
        handle.write(json.dumps(_row("m-100", t0="now")).encode() + b"\n")
    del searched[:]
    [row] = late.completed(waiting, path, starts[20])
    assert row["meta"]["output"] == "now"
    assert searched == [(size, path.stat().st_size)]


def test_a_page_parses_no_row_that_carries_nothing_for_it(tmp_path, monkeypatch) -> None:
    path = tmp_path / "a.jsonl"
    rows = [_row(f"m-{i}", **{f"t{i}": "out"}) for i in range(50)]
    starts = _write(path, rows)
    refused = [_row("t99", "Tool: a", role="tool")]  # it never gets a result
    late.completed(refused, path, 0)
    parsed: list[bytes] = []
    parse = late.parsed
    monkeypatch.setattr(late, "parsed", lambda raw: parsed.append(raw) or parse(raw))
    for start in (0, *starts):
        assert late.completed(refused, path, start) == refused
    assert not parsed
    [row] = late.completed([_row("t30", "Tool: a", role="tool")], path, 0)
    assert row["meta"]["output"] == "out" and len(parsed) == 1


@pytest.mark.parametrize("how", ["replaced", "shorter", "longer in place"])
def test_another_file_at_the_path_is_searched_anew(tmp_path, how) -> None:
    path = tmp_path / "a.jsonl"
    _write(path, [_row("m-1"), _row("m-2", t1="old"), _row("m-3")])
    assert [row["meta"]["mid"] for _at, row in late.carriers(path)] == ["m-2"]
    rows = [_row("m-1", t2="new"), _row("m-2"), _row("m-3", "z" * 300)]
    if how == "shorter":
        rows = rows[:1]
    if how == "replaced":
        _write(tmp_path / "b", rows)
        replace_with_retry(tmp_path / "b", path)
    else:
        _write(path, rows)
    assert [row["meta"]["mid"] for _at, row in late.carriers(path)] == ["m-1"]


def test_a_line_still_being_written_is_searched_again(tmp_path) -> None:
    path = tmp_path / "a.jsonl"
    line = json.dumps(_row("m-2", t1="out")).encode() + b"\n"
    _write(path, [_row("m-1")])
    whole = path.read_bytes()
    for cut in (len(line) - 5, 20):
        path.write_bytes(whole + line[:cut])
        assert not list(late.carriers(path))
        with open(path, "ab") as handle:
            handle.write(line[cut:])
        assert [at for at, _row_ in late.carriers(path)] == [len(whole)]


def test_the_whole_file_read_holds_one_carrying_row_at_a_time(tmp_path, monkeypatch) -> None:
    path = tmp_path / "a.jsonl"
    tools = [_row(f"t{i}", "Tool: a", role="tool") for i in range(4)]
    rows = [
        *tools[:2],
        _row("m-1", t0="a", t1="b"),
        *tools[2:],
        _row("m-2", t2="c"),
        _row("m-3", t3="d", t2="e"),
    ]
    _write(path, rows)
    parsed: list[int] = []
    row_at = late._row_at
    monkeypatch.setattr(late, "_row_at", lambda h, at, cap: parsed.append(at) or row_at(h, at, cap))

    with open(path, "rb") as handle:
        reader = late.oldest_first(iter(rows), handle, path)
        first = next(reader)
        assert first["meta"]["output"] == "a"
        assert len(parsed) == 2  # the row itself, and the one it needs
        assert [first, *reader] == late.merged(rows)


def test_a_carrying_row_over_the_record_limit_is_not_loaded(tmp_path, monkeypatch) -> None:
    path = tmp_path / "a.jsonl"
    tool = _row("t0", "Tool: a", role="tool")
    rows = [tool, _row("m-1", t0="x" * 5000), _row("m-2", t0="small")]
    starts = _write(path, rows)
    monkeypatch.setattr(late, "RECORD_CAP", 1000)
    with open(path, "rb") as handle:
        assert next(late.oldest_first(iter(rows), handle, path))["meta"]["output"] == "small"
    assert late.completed([tool], path, starts[1])[0]["meta"]["output"] == "small"
    # A save has to keep every result, so it leaves none out.
    assert len(list(late.carriers(path))) == 2


@pytest.mark.parametrize("separators", [(",", ":"), (", ", ": "), (" , ", " : ")])
def test_a_line_that_another_program_wrote_is_found(tmp_path, separators) -> None:
    path = tmp_path / "a.jsonl"
    late_list = [{"meta": {"done": True, "output": "out"}, "mid": "t0"}]
    row = {"role": "user", "content": "x", "meta": {"crew_tool": {"late": late_list}}}
    path.write_text(json.dumps(row, separators=separators) + "\n")
    tool = _row("t0", "Tool: a", role="tool")
    assert late.completed([tool], path, 0)[0]["meta"]["output"] == "out"


def test_a_read_from_the_end_lets_a_result_go_with_its_row() -> None:
    rows = []
    for i in range(50):
        rows += [_row(f"t{i}", "Tool: a", role="tool"), _row(f"m-{i}", **{f"t{i}": "out"})]
    reader = late.newest_first(reversed(rows))
    held = [len(reader.gi_frame.f_locals["results"]) for _one in reader]
    assert max(held) == 1 and held[-1] == 0


@pytest.mark.parametrize("seed", range(40))
def test_every_read_gives_a_result_to_the_nearest_row_before_it(
    tmp_path, monkeypatch, seed
) -> None:
    """Rows of a file that was brought in can have one id. No read may choose another copy."""
    rng = random.Random(seed)
    rows: list[dict] = []
    for i in range(30):
        tool = rng.random() < 0.5
        row = _row(rng.choice("abc") if tool else f"m-{i}", f"{i}", "tool" if tool else "user")
        gave = [mid for mid in "abc" if rng.random() < 0.3]
        rows.append(late.carrying(row, {mid: {f"from {i}": mid} for mid in gave}))
    path = tmp_path / "a.jsonl"
    starts = _write(path, rows)
    want = list(late.newest_first(reversed(rows)))[::-1]
    assert late.merged(rows) == want
    monkeypatch.setattr(late, "_CHUNK", rng.choice((31, 1 << 20)))
    with open(path, "rb") as handle:
        assert list(late.oldest_first(iter(rows), handle, path)) == want
    for first, last in ((0, 5), (3, 9), (10, 11), (20, 29)):
        assert late.completed(rows[first:last], path, starts[last]) == want[first:last]
    settled = [json.loads(line) for line in late.settled([json.dumps(row) for row in rows])]
    plain = [late.without_carried(row["meta"]) for row in settled]
    assert plain == [late.without_carried(row["meta"]) for row in want]
    lines = [json.dumps(row) for row in settled]
    assert late.settled(lines) is lines


@pytest.mark.parametrize("ended", [True, False])
def test_a_call_can_carry_the_result_of_the_call_before_it_with_the_same_id(
    tmp_path, ended
) -> None:
    rows = [_row("a", "Tool: a", role="tool"), _row("a", "Tool: b", role="tool", a="one")]
    if ended:
        rows[1]["meta"].update(done=True, output="two")
    path = tmp_path / "a.jsonl"
    starts = _write(path, rows)
    want = late.merged(rows)
    assert [row["meta"].get("output") for row in want] == ["one", "two" if ended else None]
    with open(path, "rb") as handle:
        assert list(late.saved_rows(handle, path, label="test")) == want
    assert late.completed(rows[:1], path, starts[1]) == want[:1]
    settled = [json.loads(line) for line in late.settled([json.dumps(row) for row in rows])]
    assert [row["meta"].get("output") for row in settled] == ["one", "two" if ended else None]
    assert not any(map(late.carried, settled))


def test_a_file_put_back_with_the_same_length_is_searched_anew(tmp_path) -> None:
    path = tmp_path / "a.jsonl"
    end = [_row(f"m-{i}", "z" * 500) for i in range(20)]
    _write(path, [_row("m-1", t1="out"), _row("m-2"), *end])
    size = path.stat().st_size
    assert [row["meta"]["mid"] for _at, row in late.carriers(path)] == ["m-1"]
    _write(path, [_row("m-1"), _row("m-2", t1="out"), *end])
    os.utime(path, ns=(1, 1))
    assert path.stat().st_size == size
    assert [row["meta"]["mid"] for _at, row in late.carriers(path)] == ["m-2"]


def test_a_line_found_again_after_a_read_border_counts_once(tmp_path, monkeypatch) -> None:
    mid = "m" * 32
    lines = [f'{{"mid":"{mid}","n":{n}}}\n'.encode() for n in range(3)] + [b"w" * 600 + b"\n"]
    path = tmp_path / "a.jsonl"
    path.write_bytes(b"".join(lines))
    want = [sum(map(len, lines[:n])) for n in range(3)]
    for chunk in range(40, 400):
        monkeypatch.setattr(late, "_CHUNK", chunk)
        with open(path, "rb") as handle:
            found = late._marked(handle, 0, path.stat().st_size, mid)
            assert [at for at, _end in found if at is not None] == want, chunk


def test_a_result_put_on_its_row_comes_after_what_is_carried_for_it() -> None:
    rows = [
        _row("a", "Tool: a", role="tool"),
        _row("b", "Tool: b", role="tool"),
        {"role": "user", "content": "x", "meta": {"mid": "c"}},
    ]
    rows[2]["meta"]["crew_tool"] = {
        "late": [
            {"mid": "a", "meta": {"input": "real"}},
            {"mid": "b", "meta": {"input": "other"}},
        ]
    }
    text = "".join(json.dumps(row) + "\n" for row in rows)
    got = late.put_in_text(text, {"a": {"done": True, "output": "out"}})
    first, second, carrier = map(json.loads, got.splitlines())
    assert (first["meta"]["input"], first["meta"]["output"]) == ("real", "out")
    assert second == rows[1] and list(late.carried(carrier)) == ["b"]
