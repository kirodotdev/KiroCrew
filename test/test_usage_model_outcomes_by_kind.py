"""``kirocrew usage models --by-kind`` on made-up rows and a frozen clock."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta

import pytest

import kiro_crew.cli_commands_usage as cli_usage_mod
import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.dashboard.handlers.usage_series as series_mod
from kiro_crew import cli_commands, cli_parser_gateway, usage_model_outcomes
from kiro_crew.testing.clock import ManualClock

FROZEN_LOCAL = datetime(2026, 11, 14, 12, 0)


def _row(model: str, slot: str, minute: int, **fields) -> dict:
    row = {
        "_type": "tokens",
        "ts": (FROZEN_LOCAL - timedelta(minutes=minute)).astimezone().isoformat(),
        "slot": slot,
        "provider": "acp",
        "model": model,
        "surface": "subagent",
        "stop_reason": "end_turn",
        "credits": 1.0,
    }
    row.update(fields)
    return row


#: A kind of each shape the view meets: listed kinds, a value off the list, no key, and a
#: conversation (``subagent:a5``) continued under a second kind.
ROWS = [
    _row("model-a", "subagent:a1", 60, task_kind="research", credits=2.0),
    _row("model-a", "subagent:a2", 59, task_kind="research", credits=1.0),
    _row("model-a", "subagent:a3", 58, task_kind="coding", credits=0.5),
    _row("model-a", "subagent:a4", 57, task_kind="Coding!", credits=0.25),
    _row("model-a", "subagent:a5", 30, task_kind="coding", stop_reason="refusal", credits=0.5),
    _row("model-a", "subagent:a5", 10, task_kind="review", credits=0.25),
    _row("model-a", "subagent:a6", 9, credits=0.25),
    _row("model-b", "subagent:b1", 50, task_kind="writing", credits=1.0),
    # Not a sub-agent turn: never counted.
    _row("model-a", "chat-1-1700000000", 5, surface="dashboard", task_kind="coding", credits=9.0),
]


def _cells(rows: list[dict]) -> list[tuple]:
    return [
        (r["model"], r["task_kind"], r["runs"], r["clean"], r["error"], r["credits"]) for r in rows
    ]


def test_the_fold_gives_one_row_per_model_and_kind_with_the_blank_kind_last():
    rows = usage_model_outcomes.model_outcomes(ROWS, by_kind=True)

    assert _cells(rows) == [
        ("model-a", "coding", 2, 1, 1, 1.0),
        ("model-a", "research", 2, 2, 0, 3.0),
        ("model-a", "review", 1, 1, 0, 0.25),
        ("model-a", "", 2, 2, 0, 0.5),
        ("model-b", "writing", 1, 1, 0, 1.0),
    ]


def test_a_conversation_continued_under_another_kind_is_one_run_per_kind():
    by_kind = usage_model_outcomes.model_outcomes(ROWS, by_kind=True)
    by_model = {r["model"]: r for r in usage_model_outcomes.model_outcomes(ROWS)}

    assert by_model["model-a"]["runs"] == 6
    assert sum(r["runs"] for r in by_kind if r["model"] == "model-a") == 7
    assert round(sum(r["credits"] for r in by_kind if r["model"] == "model-a"), 6) == 4.75
    assert by_model["model-a"]["credits"] == 4.75


def test_the_two_splits_combine_with_a_column_each():
    rows = [
        _row("model-a", "subagent:c1", 5, task_kind="coding", reasoning_effort="high"),
        _row("model-a", "subagent:c2", 4, task_kind="coding", reasoning_effort="low"),
    ]
    out = usage_model_outcomes.model_outcomes(rows, by_effort=True, by_kind=True)

    assert [(r["effort"], r["task_kind"], r["runs"]) for r in out] == [
        ("high", "coding", 1),
        ("low", "coding", 1),
    ]


def test_both_splits_name_themselves_in_the_title_and_each_adds_a_column(home, capsys):
    both = _run(capsys, "--days", "3", "models", "--by-effort", "--by-kind").splitlines()

    assert both[0].startswith("Sub-agent runs by model, effort and kind ")
    assert both[1].split()[:3] == ["Model", "Effort", "Kind"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    clock = ManualClock(start=FROZEN_LOCAL.timestamp())
    clock.install(monkeypatch, usage_mod, time=False, datetime=True)
    clock.install(monkeypatch, series_mod, time=True, datetime=True)
    clock.install(monkeypatch, cli_usage_mod, time=False, datetime=True)
    monkeypatch.setattr(series_mod, "_SCAN_CACHE", None)
    monkeypatch.setattr(series_mod, "_SCAN_CACHE_KEY", None)
    monkeypatch.setattr(series_mod, "_SCAN_CACHE_TS", 0.0)
    shard_dir = tmp_path / "home" / "usage" / "tokens"
    shard_dir.mkdir(parents=True)
    (shard_dir / f"{FROZEN_LOCAL.date().isoformat()}.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in ROWS), encoding="utf-8", newline="\n"
    )
    return shard_dir


def _run(capsys, *argv: str) -> str:
    """The text the view prints; a parser that refuses the arguments prints nothing."""
    root = argparse.ArgumentParser(prog="kirocrew")
    cli_parser_gateway.register_usage_parser(root.add_subparsers(dest="command"))
    try:
        cli_commands._usage_report(root.parse_args(["usage", *argv]))
    except SystemExit:
        pass
    return capsys.readouterr().out


def test_the_view_prints_the_kind_table_and_the_same_rows_as_json(home, capsys):
    assert _run(capsys, "--days", "3", "models", "--by-kind") == (
        "Sub-agent runs by model and kind 2026-11-12 .. 2026-11-14 (3 days)\n"
        "Model    Kind            Runs  Clean  Partial  Error  Credits  Per clean  Median\n"
        "model-a  coding             2      1        0      1     1.00       1.00       -\n"
        "model-a  research           2      2        0      0     3.00       1.50       -\n"
        "model-a  review             1      1        0      0     0.25       0.25       -\n"
        "model-a  (unattributed)     2      2        0      0     0.50       0.25       -\n"
        "model-b  writing            1      1        0      0     1.00       1.00       -\n"
    )
    out = json.loads(_run(capsys, "--days", "1", "models", "--by-kind", "--json"))
    assert [r["task_kind"] for r in out["rows"]] == ["coding", "research", "review", "", "writing"]


def test_control_without_the_flag_no_row_carries_a_kind(home, capsys):
    assert all("task_kind" not in r for r in usage_model_outcomes.model_outcomes(ROWS))
    out = json.loads(_run(capsys, "--days", "1", "models", "--json"))
    assert all("task_kind" not in row for row in out["rows"])
    assert "Kind" not in _run(capsys, "--days", "3", "models")
