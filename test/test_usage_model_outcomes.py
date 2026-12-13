"""``kirocrew usage models`` on made-up rows and a frozen clock, fold and CLI view."""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import kiro_crew.cli_commands_usage as cli_usage_mod
import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.dashboard.handlers.usage_series as series_mod
from kiro_crew import cli_commands, cli_parser_gateway
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

FROZEN_LOCAL = datetime(2026, 11, 14, 12, 0)
VIEW_MODULE = "kiro_crew.usage_model_outcomes"


def _outcomes(rows: list[dict]) -> list[dict]:
    assert importlib.util.find_spec(VIEW_MODULE) is not None, f"{VIEW_MODULE} is absent"
    return importlib.import_module(VIEW_MODULE).model_outcomes(rows)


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


#: model-b listed first and the blank model in between: the result sorts them.
ROWS = [
    _row("model-b", "subagent:b1", 50, "refusal", credits=0.5, duration_ms=0),
    _row("model-b", "subagent:b2", 49, None, credits=1.5, duration_ms=2000),
    _row("model-b", "subagent:b3", 48, "", credits=1.0),
    _row("", "subagent:u1", 47, "max_tokens"),
    _row("model-a", "subagent:a1", 40, "end_turn", credits=1.0, duration_ms=4000),
    # One run continued after a stall: its newest row (by ts, not by file order) ends it.
    _row("model-a", "subagent:a2", 10, "end_turn", credits=0.25, duration_ms=2000),
    _row("model-a", "subagent:a2", 30, "error: tool stall", credits=0.5, duration_ms=1000),
    _row("model-a", "subagent:a3", 20, "cancelled", credits=0.25, duration_ms=6000),
    # Not a sub-agent turn: never counted.
    _row("model-a", "chat-1-1700000000", 5, "end_turn", credits=9.0, surface="dashboard"),
]

_FIELDS = ("model", "runs", "clean", "partial", "error", "credits", "credits_per_clean")
EXPECTED = [
    dict(zip(_FIELDS, values), median_duration_ms=median)
    for *values, median in (
        ("model-a", 3, 2, 1, 0, 2.0, 1.0, 4000.0),
        ("model-b", 3, 0, 0, 1, 3.0, None, 2000.0),
        ("", 1, 0, 0, 1, 0.0, None, None),
    )
]


def test_runs_fold_per_model_with_their_endings_credits_and_median_time():
    assert _outcomes(ROWS) == EXPECTED


def test_an_empty_window_and_a_window_with_no_subagent_row_give_no_row():
    assert _outcomes([]) == []
    assert _outcomes([ROWS[-1]]) == []


def test_a_row_with_no_slot_is_a_run_of_its_own():
    rows = [_row("model-a", "", 2, "end_turn", credits=1.0), _row("model-a", "", 1, "timeout")]

    (only,) = _outcomes(rows)

    assert [only[k] for k in ("runs", "clean", "error", "credits_per_clean")] == [2, 1, 1, 1.0]


def test_a_dollar_billed_model_prints_no_credit_figure():
    (only,) = _outcomes([_row("model-c", "subagent:c1", 1, "end_turn", cost=0.5)])
    assert [only[k] for k in ("clean", "credits", "credits_per_clean")] == [1, None, None]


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
        "".join(json.dumps(r) + "\n" for r in ROWS) + "not json\n", encoding="utf-8"
    )
    return shard_dir


def _run(capsys, *argv: str) -> str:
    root = argparse.ArgumentParser(prog="kirocrew")
    cli_parser_gateway.register_usage_parser(root.add_subparsers(dest="command"))
    cli_commands._usage_report(root.parse_args(["usage", *argv]))
    return capsys.readouterr().out


def test_the_models_view_prints_the_table(home, capsys):
    assert _run(capsys, "--days", "3", "models") == (
        "Sub-agent runs by model 2026-11-12 .. 2026-11-14 (3 days)\n"
        "Model           Runs  Clean  Partial  Error  Credits  Per clean  Median\n"
        "model-a            3      2        1      0     2.00       1.00    4.0s\n"
        "model-b            3      0        0      1     3.00          -    2.0s\n"
        "(unattributed)     1      0        0      1     0.00          -       -\n"
    )


def test_the_models_view_prints_the_same_rows_as_json(home, capsys):
    out = json.loads(_run(capsys, "--days", "1", "models", "--json"))

    assert out == {"from": "2026-11-14", "to": "2026-11-14", "days": 1, "rows": EXPECTED}


def test_the_view_takes_no_second_window(home, capsys):
    with pytest.raises(SystemExit) as stop:
        _run(capsys, "--since", "2026-11-01", "models", "--days", "1")
    assert stop.value.code == 2


def test_the_models_view_says_so_when_the_window_holds_no_run(home, capsys):
    (home / f"{FROZEN_LOCAL.date().isoformat()}.jsonl").write_text("", encoding="utf-8")

    assert _run(capsys, "--days", "1", "models") == (
        "Sub-agent runs by model 2026-11-14 .. 2026-11-14 (1 day)\n"
        "No sub-agent runs recorded in this window.\n"
    )


def test_the_spend_report_is_unchanged_beside_the_view(home, capsys):
    """The day table and ``--by model`` read every row, the dashboard turn included."""
    assert _run(capsys, "--days", "1") == (
        "Usage 2026-11-14 .. 2026-11-14 (1 day, by day)\n"
        "Day         Credits  Turns\n"
        "2026-11-14    14.00      9\n"
        "TOTAL         14.00      9\n"
    )
    by_model = json.loads(_run(capsys, "--days", "1", "--by", "model", "--json"))
    assert {row["key"]: row["credits"] for row in by_model["rows"]} == {
        "model-a": 11.0,
        "model-b": 3.0,
        series_mod.UNATTRIBUTED_KEY: 0.0,
    }


def test_loading_the_cli_commands_facade_does_not_load_the_view_module(tmp_path):
    """A fresh interpreter: the warm test process may hold the module already."""
    probe = "import sys, kiro_crew.cli_commands; " f"print({VIEW_MODULE!r} in sys.modules)"
    # The child imports the tree under test, not an installed copy.
    src = str(Path(cli_commands.__file__).resolve().parents[1])
    res = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": src},
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "False"
