"""``kirocrew memory shown``: counts the stored lessons that recorded prompts carried.

A store is written through ``write_lesson``; receipt shards hold one JSON line per turn.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType

import pytest

from kiro_crew import cli_commands_memory as cm
from kiro_crew.cli_parser_agent import register_memory_parser
from kiro_crew.lesson_validation import LESSON_APPLIES_ON_TOPIC
from kiro_crew.memory_stores import owned_store_path
from kiro_crew.vector_memory import VectorMemoryStore, _lesson_key

DAY = "2026-11-01"
RULES = {
    "taught": ("keep the nightly export in plain csv", "answer the weekly digest on fridays"),
    "inferred": ("label every staging bucket with its owner", "prefer short branch names"),
    "finding": ("the parser test needs a wider bound", "the sandbox image lacks tzdata"),
}


def _module() -> ModuleType:
    assert importlib.util.find_spec("kiro_crew.memory_lesson_exposure") is not None
    return importlib.import_module("kiro_crew.memory_lesson_exposure")


def _write_store(path: Path) -> dict[str, list[str]]:
    """Two lessons per group in a real store; the keys of each group."""
    path.parent.mkdir(parents=True, exist_ok=True)
    store = VectorMemoryStore(db_path=path, embedding_dim=4)
    store.init()
    try:
        for group, rules in RULES.items():
            for rule in rules:
                source = "consolidation" if group == "inferred" else "user_explicit"
                applies = LESSON_APPLIES_ON_TOPIC if group == "finding" else None
                assert store.write_lesson(rule, "knowledge", source=source, applies=applies)
        assert store.write_lesson("retire the old pager rota", "knowledge")
        store.delete_semantic(_lesson_key("retire the old pager rota"), "user_explicit")
    finally:
        store.close()
    return {group: [_lesson_key(r) for r in rules] for group, rules in RULES.items()}


def _ts(hour: int, minute: int = 0) -> str:
    return f"{DAY}T{hour:02}:{minute:02}:00.000Z"


def _line(at: str, store: str | None = "default", **blocks: object) -> dict:
    return {"ts": at, "memory_store": store, **blocks}


def _shard(
    home: Path, lines: list[object], raw: tuple[str, ...] = (), sub: str = "receipts"
) -> None:
    folder = home / sub
    folder.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(line) + "\n" for line in lines) + "".join(r + "\n" for r in raw)
    (folder / f"{DAY}.jsonl").write_text(text, encoding="utf-8", newline="\n")


def _report(tmp_path: Path, since: datetime | None = None, store: str = "default") -> dict:
    return _module().build_report(
        store=store, receipt_dir=tmp_path / "receipts", db_path=tmp_path / "m.db", since=since
    )


def _rows(report: dict) -> dict[str, dict]:
    return {row["key"]: row for row in report["lessons"]}


def test_totals_per_group_and_each_lessons_count(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    taught, inferred, finding = keys["taught"], keys["inferred"], keys["finding"]
    lines = [
        _line(_ts(10, 30), lessons=[taught[0]]),
        _line(_ts(8), lessons=[taught[0], inferred[0]], findings=[finding[0]]),
        _line(_ts(9), lessons=[taught[0]], turn_lessons=[finding[0]]),
    ]
    _shard(tmp_path, lines)

    report = _report(tmp_path)
    assert report["receipts"] == 3
    one_of_two = {"stored": 2, "shown": 1, "retaught": 0}
    assert report["totals"] == {"taught": one_of_two, "inferred": one_of_two, "finding": one_of_two}
    rows = _rows(report)
    assert (rows[taught[0]]["shown"], rows[taught[0]]["last_shown"]) == (3, f"{DAY}T10:30:00+00:00")
    assert rows[finding[0]]["shown"] == 2
    assert (rows[inferred[1]]["shown"], rows[inferred[1]]["last_shown"]) == (0, None)
    assert [rows[k]["group"] for k in (taught[1], inferred[1], finding[1])] == list(RULES)


def test_lines_that_do_not_count_are_skipped(tmp_path: Path) -> None:
    key = _write_store(tmp_path / "m.db")["taught"][0]
    lines: list[object] = [
        _line(_ts(8), store="other", lessons=[key]),
        _line(_ts(8, 1), store="", lessons=[key]),
        _line(_ts(8, 2), lessons=[]),
        _line(_ts(8, 3), lessons=7, findings="lesson.abc"),
        _line(_ts(8, 4), phase="recall", recall={"ids": [key], "lessons": 1}),
        _line("not a time", lessons=[key]),
        ["a", "list"],
    ]
    _shard(tmp_path, lines, raw=("{not json", ""))

    report = _report(tmp_path)
    assert report["receipts"] == 1, "only the empty-store line counts, as the default store"
    assert _rows(report)[key]["shown"] == 1
    assert _report(tmp_path, store="other")["receipts"] == 1


def test_a_line_before_since_is_not_counted(tmp_path: Path) -> None:
    key = _write_store(tmp_path / "m.db")["taught"][0]
    _shard(tmp_path, [_line(_ts(8), lessons=[key]), _line(_ts(18), lessons=[key])])

    report = _report(tmp_path, since=datetime(2026, 11, 1, 12, tzinfo=timezone.utc))
    assert (report["receipts"], _rows(report)[key]["shown"]) == (1, 1)
    assert report["first_receipt"] == f"{DAY}T18:00:00+00:00"


def test_no_receipts_folder_and_no_store_file(tmp_path: Path) -> None:
    report = _report(tmp_path)
    text = _module().render_text(report)
    assert (report["receipts"], report["lessons"]) == (0, [])
    assert not (tmp_path / "m.db").exists(), "a read never creates the store file"
    assert len(text) == 1 and "nothing to count" in text[0]


def test_render_lists_taught_first_and_stops_at_limit(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    _shard(tmp_path, [_line(_ts(8), lessons=[keys["taught"][0]])])

    text = _module().render_text(_report(tmp_path), limit=3)
    listed = [line for line in text if line.startswith("  lesson.")]
    assert [line.split()[1] for line in listed] == ["taught", "inferred", "inferred"]
    assert keys["taught"][0] not in "\n".join(listed)
    assert "In no recorded prompt, 3 of 5:" in text
    assert text[-1].startswith("Prompt receipts cover dashboard turns only")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    register_memory_parser(parser.add_subparsers(dest="command"))
    return parser


def _parse(*argv: str) -> argparse.Namespace:
    try:
        return _parser().parse_args(["memory", "shown", *argv])
    except SystemExit:
        pytest.fail("the parser does not accept `memory shown`")


def test_cli_prints_the_report_for_the_default_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    args = _parse("--json", "--limit", "5")
    path = owned_store_path("default")
    assert path is not None
    keys = _write_store(path)
    line = _line(_ts(8), lessons=[keys["taught"][0], keys["inferred"][0]])
    _shard(tmp_path, [line], sub="usage/injections")

    cm._memory_cmd(args)
    data = json.loads(capsys.readouterr().out)
    assert (data["store"], data["receipts"]) == ("default", 1)
    assert data["totals"]["taught"] == {"stored": 2, "shown": 1, "retaught": 0}
    assert data["totals"]["inferred"] == {"stored": 2, "shown": 1, "retaught": 0}
    assert data["totals"]["finding"] == {"stored": 2, "shown": 0, "retaught": 0}

    cm._memory_cmd(_parse("--limit", "1"))
    assert "In no recorded prompt, 1 of 4:" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        _parser().parse_args(["memory", "shown", "--limit", "0"])
