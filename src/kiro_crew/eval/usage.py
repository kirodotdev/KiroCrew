"""What a scenario run used, for ``kirocrew eval --usage``: tokens, credits and seconds.

A turn's result keeps what its completion event said the turn used and the model its
session said served it (``runner.TurnResult``). ``fold`` adds turns up into one row,
``run_usage`` gives every scenario its row and works out the cost of one passed run,
and ``format_usage`` prints them.

A backend fills the counts it bills and leaves the others at zero, so a zero is a
measurement only beside a non-zero count of its own kind. A kind no turn reported is
``None`` in a row and ``not reported`` in the report: an unmetered turn is not a free one.
"""

from __future__ import annotations

import functools
import math
from typing import TYPE_CHECKING, Any

from kiro_crew.eval.bench.stats import percentiles
from kiro_crew.llm_helpers import TurnUsage, _sum_usage, usage_has_billing

if TYPE_CHECKING:
    from kiro_crew.eval.runner import ScenarioResult, TurnResult

#: What the report prints for a count the backend did not report.
NOT_REPORTED = "not reported"
#: The counts a row shows, as a turn's usage names them: one tuple per kind reported together.
_KINDS = (
    ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens"),
    ("credits",),
    ("cost_usd",),
    ("num_turns",),
)
#: The row key of the count whose own name would read as the scenario's turns.
_ROW_KEY = {"num_turns": "model_calls"}
#: The spend counts and the unit each gives a cost per pass; the first reported is used.
_UNITS = {"credits": "credits", "cost_usd": "usd"}
#: Decimal places a spend keeps.
_DECIMALS = 6
#: The report's columns after the scenario and its reported turns, and their row keys.
_HEADINGS = "Input|Output|Cache read|Cache write|Credits|Cost (USD)|Model calls|Turn secs|p50|p95"
_KEYS = [_ROW_KEY.get(name, name) for kind in _KINDS for name in kind]
_KEYS += ["turn_secs", "turn_secs_p50", "turn_secs_p95"]


def _spend(amount: float) -> float:
    """*amount* to ``_DECIMALS`` places, or whole when that would show a spend as none."""
    return round(amount, _DECIMALS) or amount


def fold(turns: list[TurnResult]) -> dict[str, Any]:
    """One row for *turns*: their usage, added as a turn's attempts are (``_sum_usage``) with
    ``None`` for a kind no turn reported, the seconds they took and the models that served."""
    used: list[Any] = [t.usage for t in turns if t.usage is not None]
    total = functools.reduce(_sum_usage, used, TurnUsage())
    row: dict[str, Any] = {"turns": len(turns), "turns_reported": sum(map(usage_has_billing, used))}
    for kind in _KINDS:
        counts = {name: getattr(total, name) for name in kind}
        for name, count in counts.items():
            value = _spend(count) if name in _UNITS else count
            row[_ROW_KEY.get(name, name)] = value if any(counts.values()) else None
    row["unbilled_answers"] = total.unbilled_answers
    secs = [t.elapsed_secs for t in turns]
    spread = percentiles(secs) or {}
    row["turn_secs"] = round(math.fsum(secs), 1)
    row["turn_secs_p50"], row["turn_secs_p95"] = spread.get("p50"), spread.get("p95")
    row["served_models"] = sorted({t.served_model for t in turns if t.served_model})
    return row


def run_usage(results: list[ScenarioResult]) -> dict[str, Any]:
    """Give each of *results* its row (``ScenarioResult.usage``) and return what the run's
    JSON summary gains: ``usage`` (the row of every turn), ``passed_runs`` (each repeat of
    a scenario is a run), ``cost_unit`` (``credits`` or ``usd``, the first the backend
    reported), ``cost_total`` (what every run spent in it, passed or not), ``cost_per_pass``
    (that over the passed runs) and ``served_models``. A cost nothing reported is
    ``None``, and so is the cost per pass of a run in which nothing passed."""
    turns = [[t for s in r.sessions for t in s.turns] for r in results]
    for result, scenario in zip(results, turns):
        result.usage = fold(scenario)
    total = fold([t for scenario in turns for t in scenario])
    passed = sum(r.runs_passed if r.runs > 1 else int(r.passed) for r in results)
    key = next((k for k in _UNITS if total[k] is not None), None)
    spent = total[key] if key else None
    per_pass = _spend(spent / passed) if spent is not None and passed else None
    return {
        "usage": total,
        "passed_runs": passed,
        "cost_unit": _UNITS[key] if key else None,
        "cost_total": spent,
        "cost_per_pass": per_pass,
        "served_models": total["served_models"],
    }


def format_usage(results: list[ScenarioResult], found: dict[str, Any]) -> str:
    """The report's usage section for *results* and their ``run_usage``: a table line per
    scenario and one for the run, the cost of one passed run, the models that served."""
    lines = ["## Usage", "", f"| Scenario | Turns reported | {_HEADINGS.replace('|', ' | ')} |"]
    lines.append("|" + "---|" * (len(_KEYS) + 2))
    named = [(" ".join(str(r.name).split()).replace("|", "\\|"), r.usage) for r in results]
    for name, row in [*named, ("**Total**", found["usage"])]:
        cells = [NOT_REPORTED if row[key] is None else str(row[key]) for key in _KEYS]
        reported = f"{row['turns_reported']}/{row['turns']}"
        lines.append("| " + " | ".join([name, reported, *cells]) + " |")
    unit, spent = found["cost_unit"], f"{found['cost_total']} {found['cost_unit']}"
    if unit is None:
        cost = NOT_REPORTED
    elif found["cost_per_pass"] is None:
        cost = f"no run passed ({spent} spent)"
    else:
        cost = f"{found['cost_per_pass']} {unit} ({spent} / {found['passed_runs']} passed)"
    models = ", ".join(found["served_models"]) or NOT_REPORTED
    lines += ["", f"Cost per passed run: {cost}", f"Served models: {models}"]
    if unbilled := found["usage"]["unbilled_answers"]:
        lines.append(f"Token counts are a lower bound: {unbilled} answer(s) gave no counts")
    return "\n".join(lines) + "\n"
