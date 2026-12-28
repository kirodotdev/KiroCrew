"""``kirocrew memory shown``: counts the stored lessons a ``learn_add`` outcome line names."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from kiro_crew import cli_commands_memory as cm
from kiro_crew import injection_receipts as ir
from kiro_crew import memory_lesson_exposure as mle
from kiro_crew.cli_parser_agent import register_memory_parser
from kiro_crew.lesson_validation import LESSON_APPLIES_ON_TOPIC
from kiro_crew.memory_stores import owned_store_path
from kiro_crew.vector_memory import VectorMemoryStore, _lesson_key

DAY = "2026-11-01"
RULES = {
    "taught": ("keep the nightly export in plain csv", "answer the weekly digest on fridays"),
    "inferred": ("label every staging bucket", "prefer short branch names"),
    "finding": ("the parser test needs a wider bound", "the sandbox image lacks tzdata"),
}


def _write_store(path: Path) -> dict[str, list[str]]:
    path.parent.mkdir(parents=True, exist_ok=True)
    store = VectorMemoryStore(db_path=path, embedding_dim=4)
    store.init()
    try:
        for group, rules in RULES.items():
            for rule in rules:
                source = "consolidation" if group == "inferred" else "user_explicit"
                applies = LESSON_APPLIES_ON_TOPIC if group == "finding" else None
                assert store.write_lesson(rule, "knowledge", source=source, applies=applies)
    finally:
        store.close()
    return {group: [_lesson_key(r) for r in rules] for group, rules in RULES.items()}


def _at(hour: int) -> datetime:
    return datetime(2026, 11, 1, hour, tzinfo=timezone.utc)


def _again(hour: int, ids: list, store: str = "default", kind: str = ir.LEARN_ADD) -> dict:
    line = ir.build_outcome_line(kind, session_key="s1", store=store, ids=ids, now=_at(hour))
    assert line is not None
    return line


def _prompt(hour: int, keys: list[str]) -> dict:
    return {"ts": _at(hour).isoformat(), "memory_store": "default", "lessons": keys}


def _shard(home: Path, lines: list[dict], sub: str = "receipts") -> None:
    folder = home / sub
    folder.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(line) + "\n" for line in lines)
    (folder / f"{DAY}.jsonl").write_text(text, encoding="utf-8", newline="\n")


def _report(tmp_path: Path, since: datetime | None = None) -> dict:
    return mle.build_report(
        store="default", receipt_dir=tmp_path / "receipts", db_path=tmp_path / "m.db", since=since
    )


def _rows(report: dict) -> dict[str, dict]:
    return {row["key"]: row for row in report["lessons"]}


def test_each_lesson_counts_the_lines_that_name_it(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    one, two, other = keys["taught"][0], keys["taught"][1], keys["finding"][0]
    _shard(tmp_path, [_again(11, [one]), _again(9, [one, two]), _again(10, [other])])

    report = _report(tmp_path)
    rows = _rows(report)
    assert [rows[k].get("retaught") for k in (one, two, other)] == [2, 1, 1]
    assert rows[one].get("last_retaught") == f"{DAY}T11:00:00+00:00"
    assert rows[two].get("last_retaught") == f"{DAY}T09:00:00+00:00"
    assert rows[keys["inferred"][0]].get("last_retaught") is None
    assert [report["totals"][g].get("retaught") for g in RULES] == [2, 0, 1]


def test_lines_that_do_not_count_are_skipped(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    wrong_store, recall, early, mixed = (keys["taught"][0], keys["taught"][1], *keys["inferred"])
    lines = [
        _again(13, [wrong_store], store="other"),
        _again(13, [recall], kind=ir.RECALL),
        {"ts": _at(13).isoformat(), "learn_add": {"ids": "x"}},
        {"ts": _at(13).isoformat(), "learn_add": "x"},
        _again(8, [early]),
        _again(14, [mixed, "lesson.gone"]),
    ]
    lines[-1]["learn_add"]["ids"].insert(0, ["not text"])
    _shard(tmp_path, lines)

    rows = _rows(_report(tmp_path, since=_at(12)))
    assert [rows[k].get("retaught") for k in (wrong_store, recall, early, mixed)] == [0, 0, 0, 1]
    assert "lesson.gone" not in rows


def test_render_shows_the_column_and_the_list(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    one, two = keys["taught"]
    _shard(tmp_path, [_prompt(8, [one]), _again(9, [two]), _again(10, [one, two])])

    text = mle.render_text(_report(tmp_path))
    assert text[1].split()[-1] == "again"
    assert text[2].split()[-1] == "2"
    start = text.index("Taught again, 2 of 2:")
    assert [line.split()[0] for line in text[start + 1 : start + 3]] == [two, one]
    assert text[start + 1].split()[2] == "2x"
    assert "'again' counts the stored lessons" in text[-1]
    assert "'Nx' the recorded matches for each" in text[-1]
    assert "not an exact count" in text[-1]

    limited = mle.render_text(_report(tmp_path), limit=1)
    start = limited.index("Taught again, 1 of 2:")
    assert limited[start + 1].split()[0] == two
    assert limited[start + 2] == limited[-1]


def test_control_without_a_re_teach_line_prints_no_list(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    _shard(tmp_path, [_prompt(8, [keys["taught"][0]]), _prompt(9, [keys["taught"][0]])])

    text = mle.render_text(_report(tmp_path))
    assert not [line for line in text if line.startswith("Taught again")]
    assert _rows(_report(tmp_path))[keys["taught"][0]]["shown"] == 2


def test_re_teach_lines_open_the_window_and_print_without_a_prompt_line(tmp_path: Path) -> None:
    one = _write_store(tmp_path / "m.db")["taught"][0]
    _shard(tmp_path, [_again(7, [one]), _prompt(9, [one]), _again(6, [one], kind=ir.RECALL)])
    report = _report(tmp_path)
    assert (report["receipts"], report["first_receipt"]) == (1, f"{DAY}T07:00:00+00:00")

    _shard(tmp_path, [_again(9, [one]), _again(7, ["lesson.gone"])])
    report = _report(tmp_path)
    assert (report["receipts"], report["first_receipt"]) == (0, f"{DAY}T07:00:00+00:00")
    text = mle.render_text(report)
    assert text[0].endswith(f"since {DAY}: 0 receipt line(s).")
    assert text[text.index("Taught again, 1 of 1:") + 1].split()[0] == one

    _shard(tmp_path, [_again(7, ["lesson.gone"])])
    assert len(mle.render_text(_report(tmp_path))) == 1  # no stored lesson is named


def test_cli_json_carries_the_re_teach_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    parser = argparse.ArgumentParser()
    register_memory_parser(parser.add_subparsers(dest="command"))
    path = owned_store_path("default")
    assert path is not None
    key = _write_store(path)["taught"][0]
    _shard(tmp_path, [_again(8, [key])], sub="usage/injections")

    cm._memory_cmd(parser.parse_args(["memory", "shown", "--json"]))
    data = json.loads(capsys.readouterr().out)
    assert data["totals"]["taught"].get("retaught") == 1
    assert _rows(data)[key].get("retaught") == 1
