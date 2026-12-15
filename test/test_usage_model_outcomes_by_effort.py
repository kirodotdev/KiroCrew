"""``kirocrew usage models --by-effort`` on made-up rows and a frozen clock."""

from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timedelta

import pytest

import kiro_crew.cli_commands_usage as cli_usage_mod
import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.dashboard.handlers.usage_series as series_mod
from kiro_crew import cli_commands, cli_parser_gateway, usage_model_outcomes
from kiro_crew.testing.clock import ManualClock

FROZEN_LOCAL = datetime(2026, 11, 14, 12, 0)


def _row(model: str, slot: str, minute: int, stop: str | None, **fields) -> dict:
    row = {
        "_type": "tokens",
        "ts": (FROZEN_LOCAL - timedelta(minutes=minute)).astimezone().isoformat(),
        "slot": slot,
        "provider": "acp",
        "model": model,
        "surface": "subagent",
        "credits": 0.0,
    }
    if stop is not None:
        row["stop_reason"] = stop
    row.update(fields)
    return row


#: Every effort shape the view meets: levels, a value without a level's shape, no key at all,
#: a conversation (``subagent:a7``) continued at a second effort, and a blank model.
ROWS = [
    _row(
        "model-a",
        "subagent:a1",
        60,
        "end_turn",
        credits=2.0,
        duration_ms=4000,
        **{"reasoning_effort": "high"},
    ),
    _row(
        "model-a",
        "subagent:a2",
        59,
        "end_turn",
        credits=1.0,
        duration_ms=2000,
        **{"reasoning_effort": "high"},
    ),
    _row(
        "model-a",
        "subagent:a3",
        58,
        "end_turn",
        credits=0.5,
        duration_ms=6000,
        **{"reasoning_effort": "medium"},
    ),
    _row(
        "model-a",
        "subagent:a4",
        57,
        "cancelled",
        credits=0.25,
        duration_ms=1000,
        **{"reasoning_effort": "medium"},
    ),
    _row("model-a", "subagent:a5", 56, "refusal", credits=0.25, **{"reasoning_effort": "medium"}),
    _row("model-a", "subagent:a6", 55, "end_turn", credits=0.25, duration_ms=500),
    _row(
        "model-a",
        "subagent:a7",
        30,
        "error: tool stall",
        credits=0.5,
        duration_ms=1000,
        **{"reasoning_effort": "medium"},
    ),
    _row(
        "model-a",
        "subagent:a7",
        10,
        "end_turn",
        credits=0.25,
        duration_ms=3000,
        **{"reasoning_effort": "high"},
    ),
    _row(
        "model-b",
        "subagent:b1",
        50,
        "end_turn",
        credits=1.0,
        duration_ms=2000,
        **{"reasoning_effort": "low"},
    ),
    _row(
        "model-b",
        "subagent:b2",
        49,
        "refusal",
        credits=0.5,
        duration_ms=0,
        **{"reasoning_effort": "HIGH!! "},
    ),
    _row("model-b", "subagent:b3", 48, "end_turn", credits=0.5, duration_ms=4000),
    _row("", "subagent:u1", 47, "max_tokens", **{"reasoning_effort": "low"}),
    _row("", "subagent:u2", 46, None),
    # Not a sub-agent turn: never counted.
    _row("model-a", "chat-1-1700000000", 5, "end_turn", credits=9.0, surface="dashboard"),
]

_FIELDS = ("model", "effort", "runs", "clean", "partial", "error", "credits", "credits_per_clean")
EXPECTED = [
    dict(zip(_FIELDS, values), median_duration_ms=median)
    for *values, median in (
        ("model-a", "high", 3, 3, 0, 0, 3.25, 1.083333, 3000.0),
        ("model-a", "medium", 4, 1, 2, 1, 1.5, 1.5, 1000.0),
        ("model-a", "", 1, 1, 0, 0, 0.25, 0.25, 500.0),
        ("model-b", "low", 1, 1, 0, 0, 1.0, 1.0, 2000.0),
        ("model-b", "", 2, 1, 0, 1, 1.0, 1.0, 4000.0),
        ("", "low", 1, 0, 0, 1, 0.0, None, None),
        ("", "", 1, 0, 0, 0, 0.0, None, None),
    )
]


def _by_effort(rows: list[dict]) -> list[dict]:
    """The fold with ``by_effort``; a build without the keyword gives no rows."""
    try:
        return usage_model_outcomes.model_outcomes(rows, by_effort=True)
    except TypeError:
        return []


def test_the_fold_gives_one_row_per_model_and_effort():
    assert _by_effort(ROWS) == EXPECTED


def test_a_blank_effort_sorts_last_in_its_model_and_a_blank_model_last_overall():
    rows = _by_effort(ROWS)

    assert [(r["model"], r["effort"]) for r in rows] == [
        ("model-a", "high"),
        ("model-a", "medium"),
        ("model-a", ""),
        ("model-b", "low"),
        ("model-b", ""),
        ("", "low"),
        ("", ""),
    ]
    # Named efforts sort by name, whatever order their rows arrive in.
    late_high = [
        _row("model-a", "subagent:z1", 2, "end_turn", reasoning_effort="medium"),
        _row("model-a", "subagent:z2", 1, "end_turn", reasoning_effort="high"),
    ]
    assert [r["effort"] for r in _by_effort(late_high)] == ["high", "medium"]
    odd = [_row("model-b", "subagent:b2", 1, "end_turn", credits=1.0, reasoning_effort="HIGH!! ")]
    assert _by_effort(odd) == [
        {
            "model": "model-b",
            "effort": "",
            "runs": 1,
            "clean": 1,
            "partial": 0,
            "error": 0,
            "credits": 1.0,
            "credits_per_clean": 1.0,
            "median_duration_ms": None,
        }
    ]


def test_a_conversation_continued_at_another_effort_is_one_run_per_effort():
    by_effort = _by_effort(ROWS)
    by_model = {r["model"]: r for r in usage_model_outcomes.model_outcomes(ROWS)}

    assert by_model["model-a"]["runs"] == 7
    assert sum(r["runs"] for r in by_effort if r["model"] == "model-a") == 8
    assert {r["model"] for r in by_effort} == set(by_model) != set()
    for model, row in by_model.items():
        credits = math.fsum(r["credits"] or 0.0 for r in by_effort if r["model"] == model)
        assert round(credits, 6) == (row["credits"] or 0.0)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A throwaway data home whose shard for the frozen day holds *ROWS*."""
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


def test_the_view_prints_the_effort_table_and_the_same_rows_as_json(home, capsys):
    assert _run(capsys, "--days", "3", "models", "--by-effort") == (
        "Sub-agent runs by model and effort 2026-11-12 .. 2026-11-14 (3 days)\n"
        "Model           Effort          Runs  Clean  Partial  Error  Credits  Per clean  Median\n"
        "model-a         high               3      3        0      0     3.25       1.08    3.0s\n"
        "model-a         medium             4      1        2      1     1.50       1.50    1.0s\n"
        "model-a         (unattributed)     1      1        0      0     0.25       0.25    0.5s\n"
        "model-b         low                1      1        0      0     1.00       1.00    2.0s\n"
        "model-b         (unattributed)     2      1        0      1     1.00       1.00    4.0s\n"
        "(unattributed)  low                1      0        0      1     0.00          -       -\n"
        "(unattributed)  (unattributed)     1      0        0      0     0.00          -       -\n"
    )
    out = json.loads(_run(capsys, "--days", "1", "models", "--by-effort", "--json"))
    assert out == {"from": "2026-11-14", "to": "2026-11-14", "days": 1, "rows": EXPECTED}
    flipped = json.loads(_run(capsys, "--days", "1", "models", "--json", "--by-effort"))
    assert flipped == out


def test_the_effort_view_says_so_when_the_window_holds_no_run(home, capsys):
    (home / f"{FROZEN_LOCAL.date().isoformat()}.jsonl").write_text("", encoding="utf-8")

    assert _run(capsys, "--days", "1", "models", "--by-effort") == (
        "Sub-agent runs by model and effort 2026-11-14 .. 2026-11-14 (1 day)\n"
        "No sub-agent runs recorded in this window.\n"
    )


def test_control_without_the_flag_no_row_carries_an_effort():
    rows = usage_model_outcomes.model_outcomes(ROWS)

    assert [r["model"] for r in rows] == ["model-a", "model-b", ""]
    assert all("effort" not in r for r in rows)
    assert [r["runs"] for r in rows] == [7, 3, 2]


def test_control_without_the_flag_the_table_and_json_have_no_effort(home, capsys):
    assert _run(capsys, "--days", "3", "models") == (
        "Sub-agent runs by model 2026-11-12 .. 2026-11-14 (3 days)\n"
        "Model           Runs  Clean  Partial  Error  Credits  Per clean  Median\n"
        "model-a            7      5        1      1     5.00       1.00    3.0s\n"
        "model-b            3      2        0      1     2.00       1.00    3.0s\n"
        "(unattributed)     2      0        0      1     0.00          -       -\n"
    )
    out = json.loads(_run(capsys, "--days", "1", "models", "--json"))
    assert all("effort" not in row for row in out["rows"])
