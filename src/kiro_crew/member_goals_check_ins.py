"""The check-ins a crewmate's last goal removal turns off, kept for its Undo.

A crewmate with no goal has nothing to be reminded of, so when its last goal
goes every check-in switch goes off. :mod:`kiro_crew.member_goals` keeps the
ones that were on in ``removed_goal["check_ins"]``, and the Undo of that
removal turns exactly those back on.
"""

from __future__ import annotations

from typing import Any


def no_goals_left(rec: dict[str, Any], cadences: tuple[str, ...]) -> list[str]:
    """Turn every check-in off when *rec* has no goal; return the ones that were on."""
    on = [c for c in cadences if not rec["goals"] and rec["schedules"][c]]
    rec["schedules"].update(dict.fromkeys(on, False))
    return on


def kept_check_ins(raw: Any, cadences: tuple[str, ...]) -> list[str]:
    """The check-ins a stored removal kept, in *cadences* order; none for any other shape."""
    return [c for c in cadences if isinstance(raw, list) and c in raw]


def restore_check_ins(rec: dict[str, Any], check_ins: list[str]) -> list[str]:
    """Turn *check_ins* back on when *rec* has no goal, as the removal left it; return them.

    No switch can be turned on while no goal is left (``no_goal``), so they are
    still off. Once a goal was added since, the switches are the person's and
    stay as they are, and none is returned.
    """
    on = [] if rec["goals"] else list(check_ins)
    rec["schedules"].update(dict.fromkeys(on, True))
    return on
