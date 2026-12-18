"""The limit stops ``kirocrew usage models --by-tier`` counts, on made-up rows and a frozen clock.

A limit stop is a run whose newest row stopped at ``max_tokens`` or ``max_turn_requests``: the
model ran out of output room or of requests in one turn. It is one of the row's errors, and the
only kind of error that says the tier was set too low.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta

import pytest

import kiro_crew.cli_commands_usage as cli_usage_mod
import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.dashboard.handlers.usage_series as series_mod
from kiro_crew import cli_commands, cli_parser_gateway, usage_model_outcomes
from kiro_crew.dashboard.chat_turn.decisions_hooks import _JEV_ROUTE_CAPABILITY_STOPS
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


#: Every ending a tier row meets: clean, each limit stop, three errors that are not limit
#: stops, a cancel, and a conversation whose earlier prompt hit a limit and whose newest ended.
ROWS = [
    _row("model-a", "subagent:s1", 60, routed_tier="simple"),
    _row("model-a", "subagent:s2", 59, routed_tier="simple", stop_reason="max_tokens"),
    _row("model-a", "subagent:s3", 58, routed_tier="simple", stop_reason="max_turn_requests"),
    _row("model-a", "subagent:s4", 57, routed_tier="simple", stop_reason="refusal"),
    _row("model-a", "subagent:s5", 56, routed_tier="simple", stop_reason="error: transport"),
    _row("model-a", "subagent:s6", 55, routed_tier="simple", stop_reason="length"),
    _row("model-a", "subagent:s7", 54, routed_tier="simple", stop_reason="cancelled"),
    _row("model-a", "subagent:s8", 53, routed_tier="simple", stop_reason="max_tokens"),
    _row("model-a", "subagent:s8", 52, routed_tier="simple"),
    _row("model-a", "subagent:c1", 40, routed_tier="complex", stop_reason="max_tokens"),
    _row("model-a", "subagent:u1", 30, stop_reason="max_turn_requests"),
    _row("model-b", "subagent:b1", 20, routed_tier="simple"),
]


def _by_tier(rows: list[dict]) -> dict[tuple[str, str], dict]:
    out = usage_model_outcomes.model_outcomes(rows, by_tier=True)
    return {(r["model"], r["routed_tier"]): r for r in out}


def test_a_tier_row_counts_its_runs_that_ended_at_a_limit():
    cells = _by_tier(ROWS)
    simple = cells["model-a", "simple"]
    assert (simple["runs"], simple["clean"], simple["partial"], simple["error"]) == (8, 2, 1, 5)
    assert simple["limit_stops"] == 2
    assert cells["model-a", "complex"]["limit_stops"] == 1
    assert cells["model-a", ""]["limit_stops"] == 1
    assert cells["model-b", "simple"]["limit_stops"] == 0


def test_a_limit_stop_is_one_of_the_rows_errors():
    for row in _by_tier(ROWS).values():
        assert row["limit_stops"] <= row["error"]


def test_the_runs_newest_row_decides_whether_it_ended_at_a_limit():
    ended_after = [
        _row("model-a", "subagent:x", 20, routed_tier="simple", stop_reason="max_tokens"),
        _row("model-a", "subagent:x", 10, routed_tier="simple"),
    ]
    stopped_last = [
        _row("model-a", "subagent:x", 20, routed_tier="simple"),
        _row("model-a", "subagent:x", 10, routed_tier="simple", stop_reason="max_tokens"),
    ]
    assert _by_tier(ended_after)["model-a", "simple"]["limit_stops"] == 0
    stopped = _by_tier(stopped_last)["model-a", "simple"]
    assert (stopped["limit_stops"], stopped["error"], stopped["clean"]) == (1, 1, 0)
    # The same two rows in the other order of arrival read the same.
    assert _by_tier(stopped_last[::-1])["model-a", "simple"]["limit_stops"] == 1


@pytest.mark.parametrize("reason", [None, 7, ["max_tokens"], "", "MAX_TOKENS", " max_tokens"])
def test_a_reason_that_is_not_a_limit_stop_is_not_counted(reason):
    rows = [_row("model-a", "subagent:x", 5, routed_tier="simple", stop_reason=reason)]
    assert _by_tier(rows)["model-a", "simple"]["limit_stops"] == 0


def test_a_run_cut_at_its_own_turn_limit_is_partial_and_not_a_limit_stop():
    """Kiro Crew cancels the prompt it stops at a run's turn limit: its row reads ``cancelled``."""
    rows = [_row("model-a", "subagent:x", 5, routed_tier="simple", stop_reason="cancelled")]
    row = _by_tier(rows)["model-a", "simple"]
    assert (row["partial"], row["error"], row["limit_stops"]) == (1, 0, 0)


def test_the_view_counts_the_endings_escalation_reads():
    assert usage_model_outcomes._LIMIT_STOPS == _JEV_ROUTE_CAPABILITY_STOPS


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


def test_the_tier_table_has_a_limit_column_after_error(home, capsys):
    assert _run(capsys, "--days", "3", "models", "--by-tier") == (
        "Sub-agent runs by model and tier 2026-11-12 .. 2026-11-14 (3 days)\n"
        "Model    Tier            Runs  Clean  Partial  Error  Limit  Credits  Per clean  Median\n"
        "model-a  simple             8      2        1      5      2     9.00       4.50       -\n"
        "model-a  complex            1      0        0      1      1     1.00          -       -\n"
        "model-a  (unattributed)     1      0        0      1      1     1.00          -       -\n"
        "model-b  simple             1      1        0      0      0     1.00       1.00       -\n"
    )


def test_the_json_rows_carry_limit_stops_with_the_tier_split(home, capsys):
    out = json.loads(_run(capsys, "--days", "1", "models", "--by-tier", "--json"))
    assert [(r["routed_tier"], r["limit_stops"]) for r in out["rows"]] == [
        ("simple", 2),
        ("complex", 1),
        ("", 1),
        ("simple", 0),
    ]
    keys = list(out["rows"][0])
    assert keys.index("limit_stops") == keys.index("error") + 1


def test_the_other_splits_keep_the_column_when_tier_is_among_them(home, capsys):
    header = _run(capsys, "--days", "3", "models", "--by-kind", "--by-tier").splitlines()[1]
    assert header.split() == [
        "Model",
        "Kind",
        "Tier",
        "Runs",
        "Clean",
        "Partial",
        "Error",
        "Limit",
        "Credits",
        "Per",
        "clean",
        "Median",
    ]


@pytest.mark.parametrize(
    "flags", [(), ("--by-effort",), ("--by-kind",), ("--by-effort", "--by-kind")]
)
def test_control_without_the_tier_split_nothing_names_a_limit(home, capsys, flags):
    assert "Limit" not in _run(capsys, "--days", "3", "models", *flags)
    out = json.loads(_run(capsys, "--days", "1", "models", *flags, "--json"))
    assert out["rows"] and all("limit_stops" not in row for row in out["rows"])


def test_control_the_fold_without_the_tier_split_carries_no_limit_stops():
    for kwargs in ({}, {"by_effort": True}, {"by_kind": True}):
        rows = usage_model_outcomes.model_outcomes(ROWS, **kwargs)
        assert rows and all("limit_stops" not in row for row in rows)
