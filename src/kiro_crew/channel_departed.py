"""The seats a Channels room has dismissed, kept so the room can still name them.

``Channel.remove_agent`` drops a dismissed seat from ``members``, which stops every
route to it. Messages addressed to that seat stay in the transcript, and the dashboard
lists the seat as done, so the room keeps a record of each departed seat: its id, role
and agent name, nothing that routes or runs. The record is persisted with the room, so
a page reload or a gateway restart still names the seat.
"""

from __future__ import annotations

from collections.abc import Container
from typing import Any

MAX_DEPARTED_SEATS = 50


def record_departure(
    departed: dict[str, dict[str, str]], seat_id: str, role: str, agent_name: str
) -> None:
    """Add a dismissed seat to ``departed`` as its newest entry."""
    departed.pop(seat_id, None)
    departed[seat_id] = {"id": seat_id, "role": role, "agent_name": agent_name}
    # shortcut: keeps only the newest MAX_DEPARTED_SEATS, so a message to an older one
    # shows its raw id again; prune by retained-message references if rooms churn seats.
    while len(departed) > MAX_DEPARTED_SEATS:
        departed.pop(next(iter(departed)))


def restore_departed(saved: Any, live_seat_ids: Container[str]) -> dict[str, dict[str, str]]:
    """Rebuild the departed-seat record from a saved room, skipping malformed entries.

    A seat id the room still lists as a member is skipped, so one id is never both.
    """
    departed: dict[str, dict[str, str]] = {}
    if not isinstance(saved, list):
        return departed
    for entry in saved:
        if not isinstance(entry, dict):
            continue
        seat_id, role = entry.get("id"), entry.get("role")
        if (
            isinstance(seat_id, str)
            and seat_id
            and isinstance(role, str)
            and seat_id not in live_seat_ids
        ):
            record_departure(departed, seat_id, role, str(entry.get("agent_name") or ""))
    return departed
