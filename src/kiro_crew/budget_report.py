"""The words for the agent budget's one central report (``AgentBudget.report``).

The gateway reads memory once, in the agent budget, and every reader takes that one
reading with its age: the ``[RESOURCES]`` line on a context build, the
``resource_status`` tool from its ``/api/spawn/adaptive`` fetch, and a start tool's
one forecast line per wave (``AgentBudget.forecast``, returned by ``POST /api/spawn``
and ``POST /api/work-ledger/dispatch`` only to a request that sends ``forecast_n``).
This module only
words a report already built; it reads nothing, so a context build on any thread and a
tool server with no budget of its own can both call it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, TypeGuard

from kiro_crew.limits_off import UNLIMITED


def answered(report: object) -> TypeGuard[Mapping[str, Any]]:
    """Whether *report* is an enabled budget's report that holds a reading."""
    return (
        isinstance(report, Mapping)
        and report.get("enabled") is True
        and isinstance(report.get("read_age_s"), (int, float))
        and not isinstance(report.get("read_age_s"), bool)
    )


def _count(value: object) -> int:
    """A count from the report, rounded up (lean slots weigh a fraction), 0 if absent."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0
    return max(0, math.ceil(value))


def _in_use(report: Mapping[str, Any]) -> str:
    """``"812 of 1,409 slots in use"``, or no ``of`` part where the width has no limit."""
    in_use = f"{_count(report.get('in_use')):,}"
    limit = report.get("limit")
    if isinstance(limit, (int, float)) and not isinstance(limit, bool) and limit < UNLIMITED:
        return f"{in_use} of {_count(limit):,} slots in use"
    return f"{in_use} slots in use (no width limit)"


def _age(report: Mapping[str, Any]) -> str:
    """The reading's age in whole seconds: ``"12"``."""
    return str(round(float(report["read_age_s"])))


#: What a waiting start is told: no cause, since more than one hold can be holding it. A
#: sub-agent's wait for memory has a bound (``agent.subagent_queue_max_wait_secs``), and
#: one that passes it reports that to its parent.
NOT_AGAIN = "do not start them again (one that cannot start reports it)"
IN_TURN = f"run in turn; {NOT_AGAIN}"


def queued_line(report: object) -> str:
    """The ``[RESOURCES]`` line while starts wait in the budget, or ``""``.

    Shown on every context build, minimal ones too, while ``waiting > 0``; nothing
    (no tokens) otherwise.
    """
    if not answered(report):
        return ""
    assert isinstance(report, Mapping)
    waiting = _count(report.get("waiting"))
    if not waiting:
        return ""
    return (
        f"[RESOURCES] Agent starts waiting: {waiting:,}; {_in_use(report)} "
        f"(reading {_age(report)} s old). Waiting starts {IN_TURN}. "
        "Do not add a wave now; nothing else is asked of your own work."
    )


def posture_clause(report: object) -> str:
    """`` Agent budget: 812 of 1,409 in use, 0 waiting.`` for a tight or critical line."""
    if not answered(report):
        return ""
    assert isinstance(report, Mapping)
    used = _in_use(report).replace(" slots in use", " in use")
    return f" Agent budget: {used}, {_count(report.get('waiting')):,} waiting."


#: What is said instead of a number while a learned cap is on (``AgentBudget._fit_now``).
UNFORESEEN = "a learned rate limit for the account is on, so how many start at once is not foreseen"
#: The forecast line speaks for the agent budget only; these two gates are not in it.
SEPARATE = "the sub-agent count limit and start pacing are separate and may queue some starts"


def _unit(figures: Mapping[str, Any]) -> str:
    """What the room counts: lean starts, or whole-slot starts where a lean one weighs a slot."""
    return "lean starts" if figures.get("lean_priced") is True else "starts"


def summary_lines(report: Mapping[str, Any]) -> list[str]:
    """The ``resource_status`` lines for an :func:`answered` report."""
    free = report.get("free_mb")
    parts = [f"{_in_use(report)}, {_count(report.get('waiting')):,} starts waiting"]
    if isinstance(free, (int, float)) and not isinstance(free, bool):
        parts.append(f"{_count(free):,} MB left for agent starts above the reserve")
    room = report.get("lean_room")
    if isinstance(room, int) and not isinstance(room, bool):
        parts.append(f"room for about {room:,} more {_unit(report)} now")
    elif report.get("held_by") == "learned_cap":
        parts.append(f"{UNFORESEEN}; those that wait {IN_TURN}")
    return [f"Agent budget (the gateway's one reading, {_age(report)} s old): " + "; ".join(parts)]


#: The largest wave a start route forecasts; a larger ``forecast_n`` asks for nothing.
FORECAST_MAX = 100_000


def asked_size(body: object) -> int | None:
    """The wave size a start request asks a forecast for (``forecast_n``), or ``None``.

    A tool sends it on a wave's first request only, so a route that answers only when
    it is present keeps no state between requests.
    """
    value = body.get("forecast_n") if isinstance(body, Mapping) else None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= FORECAST_MAX:
        return None
    return value


def forecast_reply(body: object, size: int | None = None) -> dict[str, Any]:
    """``{"forecast": ...}`` for a start request that asked for one, else ``{}``.

    *size* is the wave the route forecasts when it knows it better than the request
    (a batch dispatch: the items it created); otherwise the asked size. Gateway only:
    it reads the process's own budget, which reads nothing to answer.
    """
    asked = asked_size(body)
    if asked is None:
        return {}
    from kiro_crew.agent_budget import AGENT_BUDGET

    forecast = AGENT_BUDGET.forecast(asked if size is None else size)
    return {"forecast": forecast} if forecast is not None else {}


def forecast_line(forecast: object) -> str:
    """The one line a start tool prints for a wave's forecast, or ``""``."""
    if not isinstance(forecast, Mapping):
        return ""
    counts = [forecast.get(k) for k in ("asked", "room", "wait")]
    age = forecast.get("read_age_s")
    if forecast.get("held_by") == "learned_cap" and answered(dict(forecast, enabled=True)):
        return (
            f"Forecast, not a grant (reading {_age(forecast)} s old): {UNFORESEEN}; "
            f"those that wait {IN_TURN}; "
            f"{SEPARATE}."
        )
    if any(isinstance(c, bool) or not isinstance(c, int) or c < 0 for c in counts) or (
        isinstance(age, bool) or not isinstance(age, (int, float))
    ):
        return ""
    _asked, room, wait = counts
    head = (
        f"Forecast, not a grant (reading {round(float(age))} s old): "
        f"the agent budget has room for about {room:,} "
    )
    waits = f"; about {wait:,} will wait and {IN_TURN}" if wait else ""
    return f"{head}more {_unit(forecast)} now{waits}; heavier starts fit fewer; {SEPARATE}."


def guidance(report: Mapping[str, Any]) -> str:
    """The ``resource_status`` line for an :func:`answered` report while starts wait, else ``""``."""
    waiting = _count(report.get("waiting"))
    if waiting:
        return (
            f"Guidance: {waiting:,} agent starts wait and {IN_TURN}. "
            "Do not add a wave now; the memory guidance below still applies."
        )
    return ""
