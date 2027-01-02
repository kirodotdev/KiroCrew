"""``eval --baseline FILE --paired`` on the rows a run saves, through the real parser and ``_run_eval``."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import cli_commands as cc
from kiro_crew import cli_parser_admin
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.eval.runner import ScenarioResult, SessionResult, TurnResult, merge_repeats

_FAILED = [SessionResult("only", [TurnResult("ask", "answer", error="cut")])]
_LACKS = "lacks usable runs and runs_passed for a scenario both runs scored (--repeat 2 or more writes them)"
_UNEVEN = "{} of the {} scenarios scored in both runs have a different number of runs on each side ({}: {} in the baseline, {} in this run); a pair needs the same --repeat"
_HELP = "--paired With --baseline, also print a paired comparison of the two runs' pass rates (mean difference, interval, sign test and a verdict); both runs need the same --repeat, 2 or more"


@pytest.fixture
def paired():
    return importlib.import_module("kiro_crew.eval.paired")


def _rounds(passed, runs=5, start=0):
    """*runs* rounds; scenario ``s<start + i>`` passes the first ``passed[i]`` of them."""
    names = [f"s{i}" for i in range(start, start + len(passed))]
    done = [[[] if k < int(n) else _FAILED for n in passed] for k in range(runs)]
    return [[ScenarioResult(n, sessions=s) for n, s in zip(names, row)] for row in done]


def _rows(passed, runs=5, start=0):
    """The scenario rows the command saves for those rounds: folded when there are several."""
    rounds = _rounds(passed, runs, start)
    return [result.summary() for result in (merge_repeats(rounds) if runs > 1 else rounds[0])]


def _save(passed, runs=5):
    Path("main.json").write_text(json.dumps({"scenarios": _rows(passed, runs)}), encoding="utf-8")


def _section(pairs, unpaired, figures):
    """The section as printed; *figures* is ``mean low high p verdict`` (``-`` for no p)."""
    mean, low, high, p, verdict = figures.split()
    sign = "no pair differs" if p == "-" else f"sign test {p}"
    return (
        f"Paired comparison (this run minus the baseline): {pairs} scenarios scored in both runs, {unpaired} in only one (left out)\n"
        f"  mean pass-rate difference {mean} (bootstrap interval {low} to {high}), {sign}: {verdict}"
    )


def _parse(*argv):
    root = argparse.ArgumentParser(prog="kirocrew")
    sub = root.add_subparsers(dest="command")
    cli_parser_admin.register_eval_parser(sub, argparse.ArgumentParser(add_help=False))
    return root.parse_args(["eval", *argv])


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """``run(rounds, *argv)``: the real ``_run_eval``, one round a repeat; (code, stdout, stderr)."""
    monkeypatch.chdir(tmp_path)

    def go(rounds, *argv):
        args = _parse("--repeat", str(len(rounds)), *argv)
        if "--paired" not in argv:
            vars(args).pop("paired", None)
        code = 0
        with (
            patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()),
            patch("kiro_crew.cli_commands.build_provider_factory", return_value=MagicMock()),
            patch("kiro_crew.cli_commands.EvalRunner", autospec=True) as runner,
        ):
            runner.return_value.run_scenarios.side_effect = rounds
            try:
                asyncio.run(cc._run_eval(args))
            except SystemExit as stopped:
                code = stopped.code
        return code, *capsys.readouterr()

    return go


@pytest.mark.parametrize(
    ("runs", "was", "now", "figures"),
    [
        (5, "0" * 9 + "5", "5" * 10, "+0.90 0.70 1.00 p=0.0039 improved"),
        (9, "9577865689857859", "0241422411320031", "-0.57 -0.70 -0.44 p=3.1e-05 regressed"),
        (5, "3" * 10, "3" * 10, "+0.00 0.00 0.00 - inconclusive"),
        (5, "0" * 5 + "5", "5" * 6, "+0.83 0.50 1.00 p=0.062 inconclusive"),
        (5, "3" * 8 + "2", "4" * 8 + "0", "+0.13 0.00 0.20 p=0.039 inconclusive"),
        (10, [1] * 30 + [0] * 10, [0] * 30 + [10] * 10, "+0.17 0.04 0.31 p=0.0022 inconclusive"),
        (8, "0600000000", "2014343434", "+0.28 0.04 0.45 p=0.021 improved"),
        (2, "0" * 6, "2" * 6, "+1.00 1.00 1.00 p=0.031 improved"),
        (5, "2" * 200, "3" * 8 + "2" * 192, "+0.01 0.00 0.01 p=0.0078 improved"),
        (5, "0" * 42 + "3" * 25, "4" * 42 + "2" * 25, "+0.43 0.31 0.55 p=0.05 improved"),
    ],
)
def test_the_section_gives_the_difference_interval_p_and_verdict(paired, runs, was, now, figures):
    renamed = paired.compare(_rows(was[::-1], runs), _rows(now[::-1], runs))
    was, now = _rows(was, runs), _rows(now, runs)
    found, back = paired.compare(was, now), paired.compare(now, was)
    assert paired.section(found) == _section(len(now), 0, figures)
    assert paired.compare(was, now) == paired.compare(was[::-1], now[::-1]) == found == renamed
    assert back[2:6] == (-found.mean, -found.high, -found.low, found.p)
    assert {found.verdict, back.verdict} in ({"inconclusive"}, {"improved", "regressed"})


def test_only_scenarios_both_runs_scored_are_paired(paired):
    was, now = _rows("0" * 9), _rows("5" * 9, start=1)
    was[8]["not_evaluated"] = was[7]["not_evaluated"] = now[6]["not_evaluated"] = True
    found = paired.compare([*was, 7, {"name": ["s1"], "passed": True}, {"passed": True}], now)
    assert paired.section(found) == _section(6, 3, "+1.00 1.00 1.00 p=0.031 improved")


def test_too_few_common_scenarios_stop_the_pairing_before_their_runs_are_read(paired):
    few = "it needs 6 scenarios scored in both runs and found "
    assert paired.compare(_rows("0" * 5, runs=1), _rows("5" * 5)) == few + "5"
    assert paired.compare(_rows("0" * 6), _rows("5" * 6, start=6)) == few + "0"
    assert paired.compare([], []) == few + "0"
    assert paired.compare(_rows("0" * 6, 1), _rows("5" * 6, 1)) == f"the baseline {_LACKS}"


def test_a_name_one_run_scored_twice_is_not_paired_and_names_the_side(paired):
    was, now = _rows("0" * 7), _rows("5" * 7)
    twice = "scored one scenario name more than once"
    assert paired.compare([*was, was[0]], now) == f"the baseline {twice}"
    assert paired.compare(was, [now[0], *now]) == f"this run {twice}"


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize(
    "bad", [(), (1, 1), (0, 0), ("5", 5), (5.0, 5.0), (5,), (5, None), (2, True), (5, 6), (5, -1)]
)
def test_a_row_without_usable_runs_stops_the_pairing_and_names_its_side(paired, bad, side):
    sides = [_rows("0" * 6), _rows("5" * 6)]
    row = sides[side][3]
    del row["runs"], row["runs_passed"]
    row.update(zip(("runs", "runs_passed"), bad))
    assert paired.compare(*sides) == f"{('the baseline', 'this run')[side]} {_LACKS}"


def test_a_pair_needs_the_same_runs_on_both_sides(paired):
    was, now = _rows("0" * 6, 2), _rows("5" * 6)
    assert paired.compare(was, now[::-1]) == _UNEVEN.format(6, 6, "s0", 2, 5)
    was = _rows("0" * 6)
    now[3], now[5] = _rows("5", 2, start=3)[0], _rows("5", 3, start=5)[0]
    was[3]["name"] = now[3]["name"] = "s3\nPaired: improved"
    assert paired.compare(was, now) == _UNEVEN.format(2, 6, "s3\\x0aPaired: improved", 5, 2)
    was[3]["runs"] = 1
    assert paired.compare(was, now) == f"the baseline {_LACKS}"


def test_the_reused_helpers_decide(paired, monkeypatch):
    was, now = _rows("0" * 9 + "5"), _rows("5" * 10)
    exact = paired.Paired(10, 0, 0.9, 0.7, 1.0, 0.00390625, "improved")
    assert paired.compare(was, now) == exact
    monkeypatch.setattr(paired, "bootstrap_ci", lambda values: (1e-9, sum(values)))
    monkeypatch.setattr(paired, "sign_test", lambda a, b: 0.05 if a[0] > b[0] else 0.0)
    found = paired.compare(was, now)
    assert (found.low, found.high, found.p, found.verdict) == (1e-9, 9.0, 0.05, "inconclusive")
    monkeypatch.setattr(paired, "scenario_score", lambda row: None if row["name"] == "s0" else 1.0)
    assert paired.compare(was, now).pairs == 9
    monkeypatch.setattr(paired, "MIN_REPS", 6)
    assert paired.compare(was, now) == f"the baseline {_LACKS}".replace("2 or", "6 or")


@pytest.mark.parametrize(
    ("now", "code", "figures"),
    [
        ("5" * 10, 0, "+0.90 0.70 1.00 p=0.0039 improved"),
        ("5" * 9 + "0", 1, "+0.80 0.40 1.00 p=0.021 improved"),
    ],
)
def test_paired_adds_its_section_last_and_changes_nothing_else(run, now, code, figures):
    _save("0" * 9 + "5")
    plain = run(_rounds(now), "--baseline", "main.json", "--junit", "plain.xml")
    both = run(_rounds(now), "--baseline", "main.json", "--junit", "both.xml", "--paired")
    stamp = re.compile(r"eval_[0-9_]+")
    printed = stamp.sub("", plain[1]) + _section(10, 0, figures) + "\n"
    assert (both[0], stamp.sub("", both[1]), both[2]) == (code, printed, "")
    assert (plain[0], plain[2]) == (code, "")
    saved = [json.loads(p.read_text(encoding="utf-8")) for p in Path("eval_results").glob("*.json")]
    assert len(saved) == 2 and saved[0] | {"timestamp": ""} == saved[1] | {"timestamp": ""}
    xml = [Path(f"{name}.xml").read_text(encoding="utf-8") for name in ("both", "plain")]
    assert xml[0] == xml[1]


@pytest.mark.parametrize(
    ("saved", "runs", "why"),
    [
        (None, 5, "it needs --baseline."),
        (("0" * 5, 5), 5, "it needs 6 scenarios scored in both runs and found 5."),
        (("0" * 6, 1), 5, f"the baseline {_LACKS}."),
        (("0" * 6, 5), 1, f"this run {_LACKS}."),
        (("0" * 6, 5), 2, _UNEVEN.format(6, 6, "s0", 5, 2) + "."),
        (("", 5), 5, ""),
        ("{", 5, ""),
        ("no file", 5, ""),
    ],
)
def test_a_run_that_cannot_be_paired_gets_one_warning_and_no_section(run, saved, runs, why):
    if isinstance(saved, tuple):
        _save(*saved)
    elif saved == "{":
        Path("main.json").write_text(saved, encoding="utf-8")
    argv = ["--paired"] + (["--baseline", "main.json"] if saved else [])
    code, out, err = run(_rounds("5" * 6, runs), *argv)
    assert (code, err.count("\n")) == (0, 1) and "Paired" not in out
    assert err == f"Warning: --paired ignored: {why}\n" if why else "--paired" not in err


def test_the_parser_takes_the_option_and_eval_run_refuses_it(capsys):
    assert _parse("--paired").paired is True and _parse().paired is False
    refusal = cc._eval_run_flag_refusal(_parse("run", "--paired"))
    assert refusal == "kirocrew eval run does not take --paired"
    with pytest.raises(SystemExit):
        _parse("--help")
    assert _HELP in " ".join(capsys.readouterr().out.split())


def test_without_the_option_the_command_prints_what_it_did(run):
    _save("0" * 9 + "5")
    code, out, err = run(_rounds("5" * 9 + "0"), "--baseline", "main.json")
    assert (code, err) == (1, "") and out.endswith("s9: 1.00 -> 0.00 (allowed drop 0.00)\n")
    code, out, err = run(_rounds("5" * 10))
    assert (code, err) == (0, "") and out.endswith(".json\n")
