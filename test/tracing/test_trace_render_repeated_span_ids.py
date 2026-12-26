"""``kirocrew trace show``: a span id written twice is one span in the waterfall."""

from __future__ import annotations

import json
from pathlib import Path

from kiro_crew.tracing import render

TRACE = "c" * 32


def _record(name: str, span_id: int, parent: int | None, start: int, end: int) -> dict:
    def stamp(second: int) -> str:
        return f"2026-11-14T22:00:{second:02d}.000000Z"

    return {
        "name": name,
        "context": {"trace_id": f"0x{TRACE}", "span_id": f"0x{span_id:016x}", "trace_state": "[]"},
        "parent_id": None if parent is None else f"0x{parent:016x}",
        "start_time": stamp(start),
        "end_time": stamp(end),
        "status": {"status_code": "UNSET"},
        "attributes": {"kirocrew.turn_id": "turn-cccc"},
    }


def _write(directory: Path, name: str, rows: list[dict]) -> None:
    text = "\n".join(json.dumps(row) for row in rows) + "\n"
    (directory / name).write_text(text, encoding="utf-8")


def _shown(directory: Path) -> list[str]:
    spans = render.read_spans(directory)
    chosen, _others = render.pick_trace(spans, TRACE)
    return render.render(chosen)


def test_an_anchor_written_twice_shows_its_children_once(tmp_path: Path) -> None:
    # A resumed run derives the same anchor id again and writes it to a later shard.
    _write(
        tmp_path,
        "spans-2026-11-14-100.jsonl",
        [_record("run anchor", 1, None, 0, 0), _record("child", 2, 1, 0, 3)],
    )
    _write(tmp_path, "spans-2026-11-14-200.jsonl", [_record("run anchor", 1, None, 5, 5)])

    rows = _shown(tmp_path)

    assert rows[0].split()[2:4] == ["2", "spans"], rows[0]
    assert [row.split()[0] for row in rows[1:]] == ["run", "child"]


def test_the_copy_that_started_first_stands_for_the_span(tmp_path: Path) -> None:
    _write(tmp_path, "spans-2026-11-14-100.jsonl", [_record("late copy", 1, None, 8, 9)])
    _write(tmp_path, "spans-2026-11-14-200.jsonl", [_record("early copy", 1, None, 2, 4)])

    rows = _shown(tmp_path)

    assert any("early copy" in row for row in rows)
    assert not any("late copy" in row for row in rows)


def test_a_trace_without_repeated_ids_is_unchanged(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "spans-2026-11-14-100.jsonl",
        [_record("root", 1, None, 0, 4), _record("left", 2, 1, 0, 2), _record("right", 3, 1, 2, 4)],
    )

    rows = _shown(tmp_path)

    assert rows[0].split()[2:4] == ["3", "spans"]
    assert [row.split()[0] for row in rows[1:]] == ["root", "left", "right"]
