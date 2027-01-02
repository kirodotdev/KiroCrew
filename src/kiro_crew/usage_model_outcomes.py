"""What each model delivered per credit on sub-agent runs: ``kirocrew usage models``.

:func:`model_outcomes` is pure: it folds per-turn usage rows (the dicts of
``<data home>/usage/tokens/YYYY-MM-DD.jsonl``) whose ``surface`` is ``subagent``, the
row ``subagent_manager.usage_row.persist_usage_row`` writes for each prompt a
sub-agent's child answers, into one row per model. :func:`read_rows` reads a window's
rows for it, and :func:`print_view` prints the result. Nothing here writes.

A **run** is one sub-agent conversation on one model: its rows grouped by ``slot``
(``subagent:<id>``, or the key a continuation shares) and canonical model id; a row
with no slot is a run of its own. The run ends as its newest row's ``stop_reason``
says, through ``classify_stop_reason``: **clean** is class
``succeeded`` (``end_turn``); **partial** is ``stalled``, ``recovering`` or
``cancelled`` (cut before it finished); **error** is ``failed`` (a refusal, a limit
stop, an ``error:`` reason, an unknown reason). A newest row whose ``stop_reason`` is
missing, blank or not a string counts in ``runs`` only.

``credits`` sums the runs' credits, ``None`` when it is zero beside a positive cost
(dollar billing reports no credits); ``credits_per_clean`` is that sum divided by the
clean runs (``None`` with no clean run or no credits figure). ``median_duration_ms`` is the median of the
runs' summed ``duration_ms`` over the runs that report one (``None`` with none).
Rows come sorted by model id, the blank model (no model attributed) last.

With ``by_effort`` (``kirocrew usage models --by-effort``) a run is also one reasoning
effort: the row's ``reasoning_effort`` as ``kirocrew usage --by effort`` reads it
(``usage_rows._effort_of``; blank when the caller asked for none), so a conversation
continued at another effort counts once per effort: a model's runs by effort can add up to
more than its runs by model, while its credits add up to the same figure. Each result row
then carries ``effort``, and rows sort by model, then by effort with the blank one last.

With ``by_kind`` (``kirocrew usage models --by-kind``) a run is also one kind of work: the
``task_kind`` the spawn named (``research``, ``coding``, ``writing`` or ``review``), blank
when it named none or the row predates the stamp. The two splits combine, and each adds its
own column. A conversation continued under another kind counts once per kind, as for effort.

With ``by_tier`` (``kirocrew usage models --by-tier``) a run is also one difficulty tier: the
``routed_tier`` ``model.route`` put the sub-agent's start in, blank when the start was not
routed or the row predates the stamp. Tiers sort easiest first, the blank one last, and the
split combines with the other two. Each row then also carries ``limit_stops``: how many of
its error runs ended at a limit stop (``max_tokens`` or ``max_turn_requests``), where the
model ran out of output room or of requests in one turn. Those are the two endings
``model.route`` reads as a tier set too low; a refusal, a provider error and an unknown
reason are errors that say nothing about the tier. Both are stops the backend reports. A
run Kiro Crew ends at its own turn limit is not one: its cancelled prompt leaves a row
only when its terminal reports billing, and the run ends as its newest stored row says
(partial for a ``cancelled`` row) or, with no stored row, is not in the result.
"""

from __future__ import annotations

import json
import math
import statistics
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from typing import Any

from kiro_crew import model_registry
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    LIMIT_STOP_REASONS,
    STOP_CLASS_CANCELLED,
    STOP_CLASS_RECOVERING,
    STOP_CLASS_STALLED,
    STOP_CLASS_SUCCEEDED,
    classify_stop_reason,
)
from kiro_crew.cli_commands_usage import _MONEY_DECIMALS, _UNATTRIBUTED_LABEL, _figure
from kiro_crew.config.sections import TASK_KINDS
from kiro_crew.jsonl_util import bounded_records
from kiro_crew.terminal_safe import safe_terminal_line
from kiro_crew.usage_rows import (
    _effort_of,
    _parse_row_day,
    _parse_row_ts,
    _usage_number,
    first_shard_day,
    shards_in_window,
    usage_zone,
)

#: The ``surface`` a sub-agent's usage row carries.
SUBAGENT_SURFACE = "subagent"
#: Stop classes of a run cut before it finished.
_PARTIAL_CLASSES = frozenset({STOP_CLASS_STALLED, STOP_CLASS_RECOVERING, STOP_CLASS_CANCELLED})
#: Decimals a credits figure keeps in the result.
_CREDIT_DECIMALS = 6


def _text(row: Mapping[str, Any], key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) else ""


def _amount(row: Mapping[str, Any], key: str) -> float:
    """The row's numeric *key* when it is a positive usable number, else 0."""
    value = _usage_number(row.get(key))
    return float(value) if value is not None and value > 0 else 0.0


def _kind_of(row: Mapping[str, Any]) -> str:
    """The row's ``task_kind`` when it is on the closed list of kinds, else ``""``."""
    kind = _text(row, "task_kind")
    return kind if kind in TASK_KINDS else ""


def _route_tiers() -> tuple[str, ...]:
    """``model.route``'s tiers, easiest first. Imported on use: only ``--by-tier`` reads them."""
    from kiro_crew.decisions.points.model_route import TIERS

    return TIERS


def _ending(row: Mapping[str, Any]) -> str | None:
    """``clean``, ``partial`` or ``error`` from the row's stop reason; ``None`` with none."""
    reason = row.get("stop_reason")
    if not isinstance(reason, str) or not reason:
        return None
    name = classify_stop_reason(reason).name
    if name == STOP_CLASS_SUCCEEDED:
        return "clean"
    return "partial" if name in _PARTIAL_CLASSES else "error"


def model_outcomes(
    rows: Iterable[Mapping[str, Any]],
    *,
    by_effort: bool = False,
    by_kind: bool = False,
    by_tier: bool = False,
) -> list[dict[str, Any]]:
    """One row per model of the sub-agent runs in *rows* (see the module doc).

    With *by_effort*, one row per model and reasoning effort, each carrying ``effort``.
    With *by_kind*, one row per model and kind of work, each carrying ``task_kind``.
    With *by_tier*, one row per model and routed tier, each carrying ``routed_tier``.
    """
    tiers = _route_tiers() if by_tier else ()
    runs: dict[tuple[str, str, str, str, str | int], dict[str, Any]] = {}
    for index, row in enumerate(rows):
        if row.get("surface") != SUBAGENT_SURFACE:
            continue
        model = model_registry.canonicalize_for_provider(
            _text(row, "model"), _text(row, "provider")
        )
        effort = _effort_of(dict(row)) if by_effort else ""
        kind = _kind_of(row) if by_kind else ""
        tier = routed if (routed := _text(row, "routed_tier")) in tiers else ""
        run = runs.setdefault(
            (model, effort, kind, tier, _text(row, "slot") or index),
            {"credits": [], "cost": 0.0, "duration": 0.0, "order": None, "ending": None},
        )
        run["credits"].append(_amount(row, "credits"))
        run["cost"] += _amount(row, "cost")
        run["duration"] += _amount(row, "duration_ms")
        ts = _parse_row_ts(_text(row, "ts"))
        order = (-math.inf if ts is None else ts, index)
        if run["order"] is None or order > run["order"]:
            run["order"], run["ending"] = order, _ending(row)
            # A limit stop classes as ``failed``, so it is also one of the row's errors.
            run["limit"] = _text(row, "stop_reason") in LIMIT_STOP_REASONS
    cells: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for (model, effort, kind, tier, _key), run in runs.items():
        cell = cells.setdefault(
            (model, effort, kind, tier),
            {"runs": 0, "clean": 0, "partial": 0, "error": 0, "limit": 0, "credits": [], "ms": []},
        )
        cell["runs"] += 1
        if run["ending"] is not None:
            cell[run["ending"]] += 1
        if run["limit"]:
            cell["limit"] += 1
        cell["credits"].append(math.fsum(run["credits"]))
        cell["cost"] = cell.get("cost", 0.0) + run["cost"]
        if run["duration"] > 0:
            cell["ms"].append(run["duration"])
    result = []

    def _order(key: tuple[str, str, str, str]) -> tuple[Any, ...]:
        model, effort, kind, tier = key
        rank = tiers.index(tier) if tier else len(tiers)
        return (model == "", model, effort == "", effort, kind == "", kind, rank)

    for model, effort, kind, tier in sorted(cells, key=_order):
        cell = cells[model, effort, kind, tier]
        credits = math.fsum(cell["credits"])
        shown = round(credits, _CREDIT_DECIMALS) if credits or not cell["cost"] else None
        per_clean = round(credits / cell["clean"], _CREDIT_DECIMALS) if cell["clean"] else None
        result.append(
            {"model": model}
            | ({"effort": effort} if by_effort else {})
            | ({"task_kind": kind} if by_kind else {})
            | ({"routed_tier": tier} if by_tier else {})
            | {k: cell[k] for k in ("runs", "clean", "partial", "error")}
            | ({"limit_stops": cell["limit"]} if by_tier else {})
            | {"credits": shown, "credits_per_clean": None if shown is None else per_clean}
            | {"median_duration_ms": statistics.median(cell["ms"]) if cell["ms"] else None}
        )
    return result


def first_day(days: int, today: date) -> str:
    """The oldest local day of a window of *days* days that ends *today*."""
    return (today - timedelta(days=days - 1)).isoformat()


def read_rows(days: int, today: date) -> list[dict[str, Any]]:
    """The sub-agent ``tokens`` rows of the last *days* local days, *today* included.

    FILE I/O. An unreadable shard, a line that is not a JSON object and a row whose
    ``ts`` names no local day are skipped, as the usage series reader skips them.
    """
    oldest, last_day = first_day(days, today), today.isoformat()
    zone = usage_zone()
    shards_from = first_shard_day(oldest)
    rows: list[dict[str, Any]] = []
    for path in sorted(p for p in shards_in_window(days) if p.stem >= shards_from):
        try:
            with path.open("rb") as fh:
                for line in bounded_records(fh, path, label="usage"):
                    try:
                        obj = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if (
                        isinstance(obj, dict)
                        and obj.get("_type") == "tokens"
                        and obj.get("surface") == SUBAGENT_SURFACE
                        and oldest <= (_parse_row_day(obj.get("ts"), zone) or "") <= last_day
                    ):
                        rows.append(obj)
        except (OSError, UnicodeDecodeError):
            continue
    return rows


def print_view(
    days: int,
    today: date,
    *,
    as_json: bool,
    by_effort: bool = False,
    by_kind: bool = False,
    by_tier: bool = False,
) -> None:
    """``kirocrew usage models``: the window's rows as a table, or one JSON document.

    *by_effort* (``--by-effort``) splits each model's row by reasoning effort, *by_kind*
    (``--by-kind``) by the kind of work the spawn named and *by_tier* (``--by-tier``) by the
    tier ``model.route`` put the start in, with a ``Limit`` column for the row's limit stops.
    """
    rows = model_outcomes(
        read_rows(days, today), by_effort=by_effort, by_kind=by_kind, by_tier=by_tier
    )
    oldest, last_day = first_day(days, today), today.isoformat()
    if as_json:
        print(json.dumps({"from": oldest, "to": last_day, "days": days, "rows": rows}))
        return
    chosen = (("effort", by_effort), ("kind", by_kind), ("tier", by_tier))
    split = ["model", *(name for name, on in chosen if on)]
    what = ", ".join(split[:-1]) + " and " + split[-1] if len(split) > 1 else split[0]
    print(f"Sub-agent runs by {what} {oldest} .. {last_day} ({days} day{'s' if days != 1 else ''})")
    if not rows:
        print("No sub-agent runs recorded in this window.")
        return
    names = [name.capitalize() for name in split]
    header = (
        names
        + ["Runs", "Clean", "Partial", "Error"]
        + (["Limit"] if by_tier else [])
        + ["Credits", "Per clean", "Median"]
    )
    # A stored model name can carry terminal control codes: it prints on one line with none of
    # them live, and a tab in it shows as \x09, so the columns after it stay in place. An effort
    # has the shape of a level, and a kind and a tier are on closed lists.
    table = [header] + [
        [safe_terminal_line(row["model"] or _UNATTRIBUTED_LABEL).replace("\t", "\\x09")]
        + ([row["effort"] or _UNATTRIBUTED_LABEL] if by_effort else [])
        + ([row["task_kind"] or _UNATTRIBUTED_LABEL] if by_kind else [])
        + ([row["routed_tier"] or _UNATTRIBUTED_LABEL] if by_tier else [])
        + [str(row[f]) for f in ("runs", "clean", "partial", "error")]
        + ([str(row["limit_stops"])] if by_tier else [])
        + [_figure(row[f], _MONEY_DECIMALS) for f in ("credits", "credits_per_clean")]
        + ["-" if (ms := row["median_duration_ms"]) is None else f"{ms / 1000:.1f}s"]
        for row in rows
    ]
    # The layout ``cli_commands_usage._print_table`` prints: names left, figures right.
    widths = [max(len(line[i]) for line in table) for i in range(len(header))]
    left = len(names)
    for line in table:
        print(
            "  ".join(
                [v.ljust(w) for v, w in zip(line[:left], widths[:left])]
                + [v.rjust(w) for v, w in zip(line[left:], widths[left:])]
            )
        )
