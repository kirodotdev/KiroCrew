"""The one rule that says a cron job's recent runs repeat.

The script job offer and the cron-cost-optimize skill read run history through the
same rule: the core folds the runs (``repeat_runs``), the skill's standalone scan
script applies the verdict half itself. These tests pin what the rule answers for
each nearby input, and that the scan answers the same.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import bot_pause
from kiro_crew.cron_service.repeat_runs import (
    MIN_RUNS,
    NOOP_SHARE,
    PAUSED_SKIP,
    RUN_WINDOW,
    fold_runs,
    repeated_runs,
)
from kiro_crew.mcp_cron_list_render import _JSON_HISTORY_LIMIT

_SCAN = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "cron-cost-optimize"
    / "scripts"
    / "cron_cost_scan.py"
)


def _scan() -> Any:
    """The skill's scan script, imported by path as ``test_cron_cost_scan`` imports it."""
    loaded = sys.modules.get("cron_cost_scan")
    if loaded is not None:
        return loaded
    spec = importlib.util.spec_from_file_location("cron_cost_scan", _SCAN)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _ok(*summaries: str) -> list[dict[str, str]]:
    return [{"status": "success", "summary": s} for s in summaries]


def _failed(count: int) -> list[dict[str, str]]:
    return [{"status": "failure", "summary": "", "error": "boom"} for _ in range(count)]


#: History rows -> the runs that repeated (0: the runs do not repeat).
CASES: dict[str, tuple[list[dict[str, str]], int]] = {
    "the same answer, only the time differs": (
        _ok(*[f"No new mail at 09:{minute:02d}." for minute in range(5)]),
        5,
    ),
    "the same answer, only case and spaces differ": (
        _ok("No new mail.", "  no new  mail. ", "NO NEW MAIL.", "No new mail.\n", "No  new mail."),
        5,
    ),
    "fewer runs than the floor": (_ok(*["No new mail."] * (MIN_RUNS - 1)), 0),
    "different answers": (
        _ok("3 PRs open", "1 PR merged", "CI red on #12", "review asked", "rebased #9"),
        0,
    ),
    "most runs found nothing to do": (
        _ok(*(["Nothing new."] * 8 + ["Found 2 invoices", "Found 1 invoice"])),
        8,
    ),
    "too few runs found nothing to do": (
        _ok(*(["Nothing new."] * 7 + ["Found 2 invoices", "Found 1 invoice", "Paid"])),
        0,
    ),
    "positive counts ending in zero are real work": (
        _ok(
            *[
                f"Processed 10 new messages in {box}."
                for box in ("inbox", "archive", "support", "sales", "alerts")
            ]
        ),
        0,
    ),
    "failed runs are left out": (_ok(*["No new mail."] * 5) + _failed(3), 5),
    "every run failed": (_failed(8), 0),
    "blank summaries are not evidence of the same answer": (_ok(*[""] * 5), 0),
    "quiet runs that ended on nothing_to_do": (
        _ok(*["_Completed with no reply text -- 1 tool call ran._"] * 6),
        6,
    ),
}


@pytest.mark.parametrize(("rows", "repeated"), list(CASES.values()), ids=list(CASES))
def test_the_rule_names_the_runs_that_repeated(rows: list[dict[str, str]], repeated: int) -> None:
    assert repeated_runs(fold_runs(rows)) == repeated


@pytest.mark.parametrize("status", ["held", "skipped", "stopped"])
def test_a_run_that_did_no_work_counts_nowhere_and_cannot_make_runs_repeat(status: str) -> None:
    # A held run waits for the usage limit; a skipped or stopped one did no work.
    ran = _ok(*["No new mail."] * (MIN_RUNS - 1))
    idle = [{"status": status, "summary": "No new mail."} for _ in range(3)]
    fold = fold_runs(ran + idle)
    assert fold == fold_runs(ran)
    assert (fold["runs"], fold["failures"]) == (MIN_RUNS - 1, 0)
    assert repeated_runs(fold) == 0


@pytest.mark.parametrize("status", ["success", "skipped"])
def test_a_paused_bot_skip_counts_nowhere_and_cannot_make_runs_repeat(status: str) -> None:
    skipped = [{"status": status, "summary": PAUSED_SKIP} for _ in range(MIN_RUNS)]
    one_real_run = _ok("Found one message.")
    fold = fold_runs(skipped + one_real_run)
    assert fold == fold_runs(one_real_run)
    assert repeated_runs(fold) == 0

    real_runs_below_floor = _ok(*["No new mail."] * (MIN_RUNS - 1))
    fold = fold_runs(skipped + real_runs_below_floor)
    assert fold == fold_runs(real_runs_below_floor)
    assert repeated_runs(fold) == 0


def test_bot_pause_reexports_the_shared_paused_skip_result() -> None:
    assert bot_pause.PAUSED_SKIP is PAUSED_SKIP


@pytest.mark.parametrize("rows", [rows for rows, _ in CASES.values()], ids=list(CASES))
def test_the_skill_scan_reads_the_same_verdict(rows: list[dict[str, str]]) -> None:
    scan = _scan()
    fold = fold_runs(rows)
    idle = scan.Evidence.from_payload(fold).says_idle(scan.DEFAULT_MIN_RUNS)
    assert idle is bool(repeated_runs(fold))


def test_the_offer_and_the_skill_share_one_window_and_one_floor() -> None:
    scan = _scan()
    assert (scan.DEFAULT_MIN_RUNS, scan.NOOP_THRESHOLD) == (MIN_RUNS, NOOP_SHARE)
    assert _JSON_HISTORY_LIMIT == RUN_WINDOW == 40
