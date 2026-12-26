"""The picture a decision card draws from checked facts: ``chart`` in an open request.

A Bot sends facts (names, states, numbers, times) and the dashboard draws them
(``website/src/decisionCards/CardChart.tsx``): rows of checks, values on a scale
against a limit, or a timeline. The Bot never sends a colour or a position. Each check
says its own ``state``; what is over a limit or clashes in time is worked out from the
numbers, never told.

A chart that breaks a rule refuses the whole open with the field, what is wrong with it
and what to send instead: a card is never opened without the picture its Bot asked for.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

TYPES = ("checks", "scale", "timeline")
#: ``ok`` draws a green tick, ``bad`` a red warning sign.
STATES = ("ok", "bad")
#: Drawn width (``decision_cards.display_width``) of a row's name and note, and of a unit.
#: Proposals: a name keeps one line beside its note on a phone; a note wraps to two.
NAME_MAX = 24
NOTE_MAX = 60
UNIT_MAX = 8
#: Proposals. The card shows about six checks before it folds the rest.
MAX_CHECKS = 12
MAX_VALUES = 12
MAX_TIMELINE_ROWS = 4
#: Larger numbers do not fit under the scale; the Bot picks a larger unit.
NUMBER_MAX = 999_999

_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")

#: ``clean(value, field, limit, required)``: a trimmed, redacted string within *limit*.
Clean = Callable[[Any, str, int, bool], str]


class ChartError(ValueError):
    """What is wrong with a chart: the field, the fault and what to send instead."""


def _keys(
    raw: dict[str, Any], field: str, required: tuple[str, ...], optional: tuple[str, ...]
) -> None:
    known = required + optional
    for key in raw:
        if key not in known:
            raise ChartError(f"{field}.{key} is not a field; use only {', '.join(known)}")
    for key in required:
        if raw.get(key) is None:
            raise ChartError(f"{field}.{key} is missing; add it")


def _rows(raw: dict[str, Any], most: int) -> list[Any]:
    rows = raw["rows"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= most:
        raise ChartError(f"chart.rows must be a list of 1 to {most} objects")
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ChartError(f"chart.rows[{i}] must be an object")
    return rows


def _number(value: Any, field: str, *, above_zero: bool) -> int | float:
    low = "above 0" if above_zero else "0 or more"
    says = f"{field} must be a number {low} and at most {NUMBER_MAX}, without its unit"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ChartError(f'{says} (10, not "10 MB")')
    # Bounds first: ``isfinite`` cannot take an int too large for a float.
    if value > NUMBER_MAX or value < 0 or (above_zero and value == 0) or math.isnan(value):
        raise ChartError(f"{says}; use a larger or smaller unit if it does not fit")
    return value


def _clock(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _CLOCK.fullmatch(value):
        raise ChartError(f'{field} must be a 24-hour time written HH:MM, such as "09:30"')
    return value


def _checks(raw: dict[str, Any], clean: Clean) -> dict[str, Any]:
    _keys(raw, "chart", ("type", "rows"), ())
    rows = []
    for i, row in enumerate(_rows(raw, MAX_CHECKS)):
        at = f"chart.rows[{i}]"
        _keys(row, at, ("name", "state"), ("note",))
        if row["state"] not in STATES:
            raise ChartError(f'{at}.state must be "ok" (passed) or "bad" (failed)')
        rows.append(
            {
                "name": clean(row["name"], f"{at}.name", NAME_MAX, True),
                "state": row["state"],
                "note": clean(row.get("note"), f"{at}.note", NOTE_MAX, False),
            }
        )
    return {"type": "checks", "rows": rows}


def _scale(raw: dict[str, Any], clean: Clean) -> dict[str, Any]:
    _keys(raw, "chart", ("type", "limit", "values"), ("to", "unit"))
    values = raw["values"]
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_VALUES:
        raise ChartError(f"chart.values must be a list of 1 to {MAX_VALUES} numbers")
    out: dict[str, Any] = {
        "type": "scale",
        "unit": clean(raw.get("unit"), "chart.unit", UNIT_MAX, False),
        "limit": _number(raw["limit"], "chart.limit", above_zero=True),
        "values": [
            _number(v, f"chart.values[{i}]", above_zero=False) for i, v in enumerate(values)
        ],
    }
    if raw.get("to") is not None:
        out["to"] = _number(raw["to"], "chart.to", above_zero=True)
        if out["to"] == out["limit"]:
            raise ChartError("chart.to equals chart.limit; send the new limit, or leave to out")
    return out


def _timeline(raw: dict[str, Any], clean: Clean) -> dict[str, Any]:
    _keys(raw, "chart", ("type", "rows"), ())
    rows = []
    for i, row in enumerate(_rows(raw, MAX_TIMELINE_ROWS)):
        at = f"chart.rows[{i}]"
        _keys(row, at, ("name", "from", "to"), ("move_to",))
        out = {
            "name": clean(row["name"], f"{at}.name", NAME_MAX, True),
            "from": _clock(row["from"], f"{at}.from"),
            # Earlier than ``from``: the next day.
            "to": _clock(row["to"], f"{at}.to"),
        }
        if out["to"] == out["from"]:
            raise ChartError(
                f"{at}.to equals {at}.from; send when it ends "
                "(a time earlier than from is the next day)"
            )
        if row.get("move_to") is not None:
            out["move_to"] = _clock(row["move_to"], f"{at}.move_to")
            if out["move_to"] == out["from"]:
                raise ChartError(
                    f"{at}.move_to equals {at}.from; send the new start, or leave it out"
                )
        rows.append(out)
    return {"type": "timeline", "rows": rows}


_BY_TYPE = {"checks": _checks, "scale": _scale, "timeline": _timeline}


def validate_chart(raw: Any, clean: Clean) -> dict[str, Any]:
    """*raw* checked and normalized. Raises :class:`ChartError`, or what *clean* raises."""
    if not isinstance(raw, dict):
        raise ChartError("chart must be an object with a type")
    kind = raw.get("type")
    if not isinstance(kind, str) or kind not in _BY_TYPE:
        raise ChartError(f"chart.type must be one of {', '.join(TYPES)}")
    return _BY_TYPE[kind](raw, clean)
