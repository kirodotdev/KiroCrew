"""``kirocrew trace list``: one row per trace in the local span files, newest first."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from kiro_crew import cli_parser_agent
from kiro_crew.tracing import render

TRACE_A = "a" * 32
TRACE_B = "b" * 32
TRACE_C = "c" * 32
HEADER = f"{'start':<23} {'duration':>8} {'spans':>5}  {'trace id':<32}  name"


@pytest.fixture(autouse=True)
def _traces_dir(tmp_path: Path, _floor_monkeypatch):
    """Point both commands at a throwaway traces directory."""
    directory = tmp_path / "traces"
    directory.mkdir()
    _floor_monkeypatch.setattr("kiro_crew.tracing.provider.traces_dir", lambda: directory)
    return directory


def _span(name, span_id, parent, start, end, *, trace=TRACE_A, error=None, hour=22):
    """One ``ReadableSpan.to_json`` record; times are seconds past *hour*:00:00 UTC."""

    def stamp(seconds):
        whole, frac = divmod(round(seconds * 1_000_000), 1_000_000)
        return f"2026-11-14T{hour:02d}:{whole // 60:02d}:{whole % 60:02d}.{frac:06d}Z"

    return {
        "name": name,
        "context": {"trace_id": f"0x{trace}", "span_id": f"0x{span_id:016x}", "trace_state": "[]"},
        "parent_id": None if parent is None else f"0x{parent:016x}",
        "start_time": stamp(start),
        "end_time": stamp(end),
        "status": {"status_code": "ERROR" if error else "UNSET"},
        "attributes": {"error.type": error} if error else {},
    }


def _write(directory: Path, rows, name="spans-2026-11-14-100.jsonl"):
    lines = [json.dumps(r) for r in rows]
    (directory / name).write_text("\n".join(lines) + "\n", encoding="utf-8")


def _two_traces():
    """A: a finished turn at 22:00 with a failed tool call. B: at 23:00, its root not written."""
    return [
        _span("invoke_agent kirocrew", 1, None, 0, 10),
        _span("kirocrew.step", 2, 1, 0.5, 2.5),
        _span("execute_tool read", 3, 1, 3.0, 4.0, error="Timeout"),
        _span("kirocrew.step", 11, 10, 5, 6, trace=TRACE_B, hour=23),
        _span("execute_tool shell", 12, 10, 1, 2.5, trace=TRACE_B, hour=23),
        _span("chat", 13, 12, 1.5, 2, trace=TRACE_B, hour=23),
    ]


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kirocrew")
    cli_parser_agent.register_trace_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(["trace", *argv])


def _list(capsys, *argv: str) -> tuple[list[str], str]:
    assert hasattr(render, "trace_list"), "kirocrew trace list is not implemented"
    render.trace_list(_parse("list", *argv))
    captured = capsys.readouterr()
    return captured.out.splitlines(), captured.err


def test_each_trace_is_one_row_newest_first_with_its_error_mark(_traces_dir, capsys):
    _write(_traces_dir, _two_traces())
    rows, err = _list(capsys)
    assert err == ""
    assert rows == [
        HEADER,
        # No span of B lacks a parent: it takes the earliest span whose parent is absent.
        f"2026-11-14 23:00:01 UTC    5.00s     3  {TRACE_B}  execute_tool shell",
        f"2026-11-14 22:00:00 UTC   10.00s     3  {TRACE_A}  invoke_agent kirocrew  !",
    ]


def test_the_root_wins_over_an_earlier_orphan_and_ties_sort_by_trace_id(_traces_dir, capsys):
    _write(
        _traces_dir,
        [
            _span("orphan", 5, 99, 0, 1, trace=TRACE_C),
            _span("root", 6, None, 0.5, 2, trace=TRACE_C),
            _span("loop-a", 7, 8, 0, 1, trace=TRACE_A),
            _span("loop-b", 8, 7, 0, 1, trace=TRACE_A),
        ],
    )
    rows, _ = _list(capsys)
    assert [row.split()[-1] for row in rows[1:]] == ["-", "root"]
    assert [row.split()[5] for row in rows[1:]] == [TRACE_A, TRACE_C]


def test_the_limit_cuts_the_oldest_and_says_how_many_it_left_out(_traces_dir, capsys):
    _write(
        _traces_dir,
        [_span(f"turn {h}", h, None, 0, 1, trace=f"{h:032x}", hour=h) for h in range(10, 13)],
    )
    rows, _ = _list(capsys, "--limit", "2")
    assert [row.split()[-1] for row in rows[1:3]] == ["12", "11"]
    assert rows[3:] == ["... 1 more traces not shown (--limit)"]
    assert _parse("list").limit == 20
    with pytest.raises(SystemExit):
        _parse("list", "--limit", "0")


def test_json_prints_the_same_rows_as_the_table(_traces_dir, capsys):
    _write(_traces_dir, _two_traces())
    table, _ = _list(capsys)
    rows, _ = _list(capsys, "--json")
    data = json.loads("\n".join(rows))
    assert [
        f"{r['start']:<23} {r['duration']:>8} {r['spans']:>5}  {r['trace_id']:<32}  "
        f"{r['name']}{'  !' if r['error'] else ''}"
        for r in data
    ] == table[1:]
    assert [r["error"] for r in data] == [False, True]


def test_a_name_gets_the_waterfall_treatment(_traces_dir, capsys):
    name = "hostile \x1b]0;pwn\x07 \nforged " + "x" * 80
    _write(_traces_dir, [_span(name, 1, None, 0, 1)])
    rows, _ = _list(capsys)
    text = "\n".join(rows)
    assert "\x1b" not in text and "\x07" not in text and len(rows) == 2
    assert "\\x0a" in rows[1] and not rows[1].endswith("x" * 80)
    assert rows[1].endswith(f"{TRACE_A}  " + render.safe_terminal_line(name)[: render._NAME_WIDTH])


def test_a_span_written_twice_counts_once_as_trace_show_counts_it(_traces_dir, capsys):
    spans = _two_traces()[:3]
    upper = _span("kirocrew.step", 4, 1, 9, 9.5, trace=TRACE_A.upper())
    _write(_traces_dir, spans + [spans[1], upper])
    rows, _ = _list(capsys)
    # An upper-case spelling of the trace id is the same trace.
    assert len(rows) == 2 and rows[1].split()[4:6] == ["4", TRACE_A]


def test_no_span_file_or_no_traces_folder_prints_one_line(tmp_path, _floor_monkeypatch, capsys):
    rows, err = _list(capsys)
    assert rows == ["No traces."] and err == ""
    assert _list(capsys, "--json")[0] == ["[]"]
    _floor_monkeypatch.setattr("kiro_crew.tracing.provider.traces_dir", lambda: tmp_path / "none")
    assert _list(capsys)[0] == ["No traces."]


def test_trace_help_lists_the_list_action(capsys):
    with pytest.raises(SystemExit) as exited:
        _parse("--help")
    assert exited.value.code == 0
    out = capsys.readouterr().out
    assert "list" in out.split("{", 1)[1].split("}", 1)[0]
    assert "List recent traces, newest first" in out


def test_trace_show_prints_the_same_waterfall_for_these_files(_traces_dir, capsys):
    """A control: ``trace show`` is untouched by the listing."""
    _write(_traces_dir, _two_traces())
    render.trace_show(argparse.Namespace(key=TRACE_A))
    rows = capsys.readouterr().out.splitlines()
    assert rows[0] == f"trace {TRACE_A}  3 spans  10.00s  2026-11-14 22:00:00 UTC"
    assert [row[: render._NAME_WIDTH].strip() for row in rows[1:]] == [
        "invoke_agent kirocrew",
        "· gap 500ms",
        "kirocrew.step",
        "· gap 500ms",
        "execute_tool read",
        "· gap 6.00s",
    ]
    assert rows[5].endswith("! Timeout")
