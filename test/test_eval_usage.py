"""``kirocrew eval --usage``: the real command against a scripted provider, on frozen clocks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew import cli_commands as cc
from kiro_crew import cli_commands_eval, cli_parser_admin
from kiro_crew.acp.types import AcpEvent, TurnUsage
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.eval import runner as eval_runner
from kiro_crew.eval.runner import ScenarioResult, SessionResult, TurnResult
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK

_TURN = TurnUsage(1000, 200, 4, 30, 0.25, 0.5)  # in, out, cache write and read, usd, credits
_STEM = "eval_20231114_221320"  # the name the frozen clock gives the run's two files
#: What a run of one passing one-turn scenario saves without the option; the file indents it by 2.
_MAIN_JSON = (
    '{"timestamp": "20231114_221320", "scenarios": [{"name": "alpha", "passed": true,'
    ' "assertions": "1/1", "sessions": 1, "elapsed_secs": 0.0, "dimensions": []}],'
    ' "dimensions": {}, "overall_passed": 1, "overall_total": 1}'
)


class _Scripted:
    """Every turn answers *reply* (the next of a list) and declares *usage*, *cut* short or not."""

    cwd = ""

    def __init__(self, reply: Any, usage: TurnUsage | None, model: str, cut: bool = False) -> None:
        self._reply, self._usage, self.served_model, self._cut = reply, usage, model, cut

    async def start(self) -> None:
        pass

    shutdown = start

    async def stream(self, message: str, **_kwargs: Any):
        reply = self._reply if isinstance(self._reply, str) else self._reply.pop(0)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=reply)
        if self._usage is not None:  # None: the stream ends with no completion event
            yield AcpEvent(kind=EVENT_COMPLETE, usage=self._usage, synthetic_completion=self._cut)


@pytest.fixture
def backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manual_clock: Any):
    """Run in ``tmp_path`` on frozen clocks; yield what the scripted backend declares."""
    monkeypatch.chdir(tmp_path)
    manual_clock.install(monkeypatch, eval_runner)
    manual_clock.install(monkeypatch, cli_commands_eval, time=False, datetime=True)
    declared: dict[str, Any] = {"reply": "ok", "usage": _TURN, "model": "model-a"}

    def factory(session_key: str, **_kwargs: Any) -> _Scripted:
        return _Scripted(**declared)

    with (
        patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()),
        patch("kiro_crew.cli_commands.build_provider_factory", return_value=factory),
    ):
        yield declared


def _parse(argv: list[str]) -> argparse.Namespace:
    root = argparse.ArgumentParser(prog="kirocrew")
    sub = root.add_subparsers(dest="command")
    cli_parser_admin.register_eval_parser(sub, argparse.ArgumentParser(add_help=False))
    return root.parse_args(["eval", *argv])


def _scenarios(tmp_path: Path, **turns: int) -> list[str]:
    """Write one scenario per name with that many turns; the arguments that run them."""
    folder = tmp_path / "evals"
    folder.mkdir()
    turn = {"user": "say ok", "assertions": [{"type": "contains", "value": "ok"}]}
    for name, count in turns.items():
        doc = {"name": name, "sessions": [{"name": f"{name}-only", "turns": [turn] * count}]}
        (folder / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")
    return ["--dir", str(folder)]


def _saved(suffix: str) -> str:
    """The text of the report (``.md``) or of the summary (``.json``) the run saved."""
    return (Path.cwd() / "eval_results" / f"{_STEM}{suffix}").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_usage_is_reported_per_scenario_and_in_total(tmp_path, backend, capsys):
    await cc._run_eval(_parse([*_scenarios(tmp_path, alpha=2, beta=1), "--usage"]))
    saved = json.loads(_saved(".json"))
    rows = [row["usage"] for row in saved["scenarios"]] + [saved["usage"]]
    counts = [(r["input_tokens"], r["output_tokens"], r["credits"]) for r in rows]
    assert counts == [(2000, 400, 1.0), (1000, 200, 0.5), (3000, 600, 1.5)]
    assert (saved["cost_per_pass"], saved["cost_unit"]) == (0.75, "credits")
    assert saved["served_models"] == rows[0]["served_models"] == ["model-a"]
    printed = capsys.readouterr().out
    rest = "not reported | 0.0 | 0.0 | 0.0 |"
    section = (
        "\n\n## Usage\n\n| Scenario | Turns reported | Input | Output | Cache read | Cache write "
        "| Credits | Cost (USD) | Model calls | Turn secs | p50 | p95 |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|---|\n"
        f"| alpha | 2/2 | 2000 | 400 | 60 | 8 | 1.0 | 0.5 | {rest}\n"
        f"| beta | 1/1 | 1000 | 200 | 30 | 4 | 0.5 | 0.25 | {rest}\n"
        f"| **Total** | 3/3 | 3000 | 600 | 90 | 12 | 1.5 | 0.75 | {rest}\n\n"
        "Cost per passed run: 0.75 credits (1.5 credits / 2 passed)\nServed models: model-a\n"
    )
    assert section in printed and section in _saved(".md") and "lower bound" not in printed


@pytest.mark.asyncio
async def test_a_run_of_cut_turns_counts_their_spend_and_has_no_cost_per_pass(tmp_path, backend):
    backend.update(cut=True)
    args = _parse([*_scenarios(tmp_path, alpha=2), "--usage"])
    with pytest.raises(SystemExit):
        await cc._run_eval(args)
    saved = json.loads(_saved(".json"))
    assert (saved["cost_per_pass"], saved["cost_unit"]) == (None, "credits")
    assert "run: no run passed (1.0 credits spent)\nServed models: model-a\n" in _saved(".md")


@pytest.mark.asyncio
@pytest.mark.parametrize("usage", [TurnUsage(), None], ids=["no counts", "no completion event"])
async def test_a_turn_that_reports_nothing_reads_not_reported_never_zero(tmp_path, backend, usage):
    backend.update(usage=usage, model=" Auto ")
    await cc._run_eval(_parse([*_scenarios(tmp_path, alpha=1), "--usage"]))
    saved = json.loads(_saved(".json"))
    row = saved["scenarios"][0]["usage"]
    assert (row["turns"], row["turns_reported"]) == (1, 0)
    assert [row[k] for k in ("input_tokens", "credits", "cost_usd", "model_calls")] == [None] * 4
    assert (saved["cost_per_pass"], saved["cost_unit"], saved["served_models"]) == (None, None, [])
    report = _saved(".md")
    assert "| alpha | 0/1 |" + " not reported |" * 7 + " 0.0 | 0.0 | 0.0 |" in report
    assert "Cost per passed run: not reported" in report and "Served models: not reported" in report


@pytest.mark.asyncio
async def test_repeat_spends_every_run_and_divides_by_the_passed(tmp_path, backend, monkeypatch):
    monkeypatch.setattr("kiro_crew.cli_chat_result.engine_served_model", lambda _provider: "b")
    replies = "ok ok wrong wrong ok wrong ok wrong".split()  # alpha passes three rounds, beta one
    backend.update(reply=replies, usage=TurnUsage(credits=0.5000001))
    args = _parse([*_scenarios(tmp_path, alpha=1, beta=1), "--usage", "--repeat", "4"])
    with pytest.raises(SystemExit):
        await cc._run_eval(args)
    saved = json.loads(_saved(".json"))
    assert [(s["runs_passed"], s["usage"]["turns"]) for s in saved["scenarios"]] == [(3, 4), (1, 4)]
    assert [saved[k] for k in ("passed_runs", "cost_total", "cost_per_pass")] == [4, 4.000001, 1.0]
    assert (saved["usage"]["turns"], saved["served_models"]) == (8, ["b"])  # the engine's own model


@pytest.mark.asyncio
async def test_a_turn_that_errors_is_timed_too(tmp_path, backend, manual_clock, capsys):
    def dies(*_args: Any, **_kwargs: Any) -> None:
        manual_clock.advance(7)
        raise RuntimeError("the provider went away")

    with patch.object(_Scripted, "stream", dies), pytest.raises(SystemExit):
        await cc._run_eval(_parse([*_scenarios(tmp_path, alpha=1), "--usage"]))
    cells = " | 0/1 |" + " not reported |" * 7 + " 7.0 | 7.0 | 7.0 |\n"
    tail = "\nCost per passed run: not reported\nServed models: model-a\n"
    assert "| alpha" + cells + "| **Total**" + cells + tail in capsys.readouterr().out


@pytest.mark.asyncio
async def test_without_the_option_a_run_reports_and_saves_no_usage(tmp_path, backend, capsys):
    args = _parse(_scenarios(tmp_path, alpha=1))
    vars(args).pop("usage", None)  # a caller's own namespace, built without the option
    await cc._run_eval(args)
    assert _saved(".json") == json.dumps(json.loads(_MAIN_JSON), indent=2) + "\n"
    assert "## Usage" not in _saved(".md") + capsys.readouterr().out


def test_the_option_is_off_by_default_and_the_task_suite_refuses_it_by_name():
    assert _parse([]).usage is False
    refusal = cc._eval_run_flag_refusal(_parse(["run", "--suite", "tasks", "--usage"]))
    assert refusal == "kirocrew eval run does not take --usage"


def test_a_row_adds_what_was_reported_and_times_every_turn(monkeypatch):
    from kiro_crew.eval.usage import fold, format_usage, run_usage

    unbilled, cache_only = TurnUsage(num_turns=2, unbilled_answers=1), TurnUsage(0, 0, 7, 5)
    turns = [
        TurnResult("q", "a", elapsed_secs=1.26, usage=TurnUsage(cost_usd=0.100001, num_turns=1)),
        TurnResult("q", "a", usage=TurnUsage(cost_usd=0.2000004), served_model="m2"),
        TurnResult("q", "a", elapsed_secs=10.0, usage=cache_only, served_model="m1"),
        TurnResult("q", "a", elapsed_secs=3.0, usage=unbilled),  # nothing it reports is billed
    ]
    row = fold(turns)
    assert (row["turns"], row["turns_reported"], row["unbilled_answers"]) == (4, 3, 1)
    assert (row["cost_usd"], row["model_calls"]) == (0.300001, 3)
    assert (row["credits"], row["cache_read_tokens"], row["cache_creation_tokens"]) == (None, 5, 7)
    assert (row["turn_secs"], row["turn_secs_p50"], row["turn_secs_p95"]) == (14.3, 3.0, 10.0)
    assert [fold([])[k] for k in ("turn_secs_p50", "turn_secs_p95")] == [None, None]  # no turns
    served = [TurnResult("q", "a", served_model=model) for model in "gfedcba"]
    assert fold(served)["served_models"] == [*"abcdefg"]  # sorted, in whatever order a set comes
    sessions = [SessionResult("one", turns[:1]), SessionResult("two", turns[1:])]
    passing = ScenarioResult(name="a|b\r\n\tc|d", sessions=sessions)
    found = run_usage([passing])
    assert [found[k] for k in ("cost_per_pass", "cost_unit", "passed_runs")] == [0.300001, "usd", 1]
    assert passing.summary()["usage"] == found["usage"]
    report = format_usage([passing], found)
    assert "\n| a\\|b c\\|d | 3/4 | 0 | 0 | 5 | 7 | not reported | 0.300001 | 3 | 14.3 |" in report
    assert "| 3 | 14.3 | 3.0 | 10.0 |\n\nCost per passed run: 0.300001 usd (" in report
    assert report.endswith(": m1, m2\nToken counts are a lower bound: 1 answer(s) gave no counts\n")
    monkeypatch.setattr("kiro_crew.eval.usage.usage_has_billing", lambda used: used is cache_only)
    assert fold(turns)["turns_reported"] == 1  # the product's predicate decides, whatever it reads
    tiny = [SessionResult("only", [TurnResult("q", "a", usage=TurnUsage(credits=4e-7))])]
    twice = ScenarioResult("tiny", sessions=tiny, runs=2, runs_passed=2)  # both runs passed
    assert run_usage([twice])["cost_per_pass"] == 2e-7  # too small for six places: kept whole
