"""``kirocrew usage models --by-tier`` on made-up rows and a frozen clock."""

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


#: A tier of each shape the view meets: the three tiers, a value that is not one, no key, and
#: a conversation (``subagent:a5``) whose first run was routed and whose continuation was not.
ROWS = [
    _row("model-a", "subagent:a4", 61, routed_tier="complex", credits=3.0),
    _row("model-a", "subagent:a1", 60, routed_tier="simple", credits=0.5),
    _row("model-a", "subagent:a2", 59, routed_tier="simple", stop_reason="refusal", credits=0.25),
    _row("model-a", "subagent:a3", 58, routed_tier="medium", credits=1.0),
    _row("model-a", "subagent:a5", 30, routed_tier="simple", credits=0.75),
    _row("model-a", "subagent:a5", 10, credits=0.25),
    _row("model-a", "subagent:a6", 9, routed_tier="HARD", credits=0.25),
    _row("model-b", "subagent:b1", 50, routed_tier="simple", credits=0.5),
    # Not a sub-agent turn: never counted.
    _row("model-a", "chat-1-1700000000", 5, surface="dashboard", routed_tier="simple", credits=9.0),
]


def _cells(rows: list[dict]) -> list[tuple]:
    return [
        (r["model"], r["routed_tier"], r["runs"], r["clean"], r["error"], r["credits"])
        for r in rows
    ]


def test_the_fold_gives_one_row_per_model_and_tier_easiest_first_and_blank_last():
    rows = usage_model_outcomes.model_outcomes(ROWS, by_tier=True)

    assert _cells(rows) == [
        ("model-a", "simple", 3, 2, 1, 1.5),
        ("model-a", "medium", 1, 1, 0, 1.0),
        ("model-a", "complex", 1, 1, 0, 3.0),
        ("model-a", "", 2, 2, 0, 0.5),
        ("model-b", "simple", 1, 1, 0, 0.5),
    ]
    assert rows[0]["credits_per_clean"] == 0.75


def test_a_conversation_whose_continuation_was_not_routed_is_one_run_per_tier():
    by_tier = usage_model_outcomes.model_outcomes(ROWS, by_tier=True)
    by_model = {r["model"]: r for r in usage_model_outcomes.model_outcomes(ROWS)}

    assert by_model["model-a"]["runs"] == 6
    assert sum(r["runs"] for r in by_tier if r["model"] == "model-a") == 7
    assert round(sum(r["credits"] for r in by_tier if r["model"] == "model-a"), 6) == 6.0
    assert by_model["model-a"]["credits"] == 6.0


def test_the_tier_split_combines_with_the_kind_split():
    rows = [
        _row("model-a", "subagent:c1", 5, task_kind="coding", routed_tier="simple"),
        _row("model-a", "subagent:c2", 4, task_kind="coding", routed_tier="complex"),
        _row("model-a", "subagent:c3", 3, task_kind="review", routed_tier="simple"),
    ]
    out = usage_model_outcomes.model_outcomes(rows, by_kind=True, by_tier=True)

    assert [(r["task_kind"], r["routed_tier"], r["runs"]) for r in out] == [
        ("coding", "simple", 1),
        ("coding", "complex", 1),
        ("review", "simple", 1),
    ]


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


def test_the_view_prints_the_tier_table_and_the_same_rows_as_json(home, capsys):
    assert _run(capsys, "--days", "3", "models", "--by-tier") == (
        "Sub-agent runs by model and tier 2026-11-12 .. 2026-11-14 (3 days)\n"
        "Model    Tier            Runs  Clean  Partial  Error  Limit  Credits  Per clean  Median\n"
        "model-a  simple             3      2        0      1      0     1.50       0.75       -\n"
        "model-a  medium             1      1        0      0      0     1.00       1.00       -\n"
        "model-a  complex            1      1        0      0      0     3.00       3.00       -\n"
        "model-a  (unattributed)     2      2        0      0      0     0.50       0.25       -\n"
        "model-b  simple             1      1        0      0      0     0.50       0.50       -\n"
    )
    out = json.loads(_run(capsys, "--days", "1", "models", "--by-tier", "--json"))
    assert [r["routed_tier"] for r in out["rows"]] == ["simple", "medium", "complex", "", "simple"]


def test_all_three_splits_name_themselves_and_each_adds_a_column(home, capsys):
    lines = _run(
        capsys, "--days", "3", "models", "--by-effort", "--by-kind", "--by-tier"
    ).splitlines()

    assert lines[0].startswith("Sub-agent runs by model, effort, kind and tier ")
    assert lines[1].split()[:4] == ["Model", "Effort", "Kind", "Tier"]


def test_control_without_the_flag_no_row_carries_a_tier(home, capsys):
    assert all("routed_tier" not in r for r in usage_model_outcomes.model_outcomes(ROWS))
    out = json.loads(_run(capsys, "--days", "1", "models", "--json"))
    assert all("routed_tier" not in row for row in out["rows"])
    assert "Tier" not in _run(capsys, "--days", "3", "models")
