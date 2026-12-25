"""The runtime fabric's chat-list places (:mod:`kiro_crew.dashboard.crew_api_chats`),
loaded only with the switch on.

Main keeps where the list last served each chat for ``PLACES_MAX`` chats, twice main's
live-chat cap, so a closed chat's place outlives a whole list of newer chats. With the
switch on the live-chat cap is lifted and one list can hold more chats than that, so
:func:`remember` keeps twice the list just served instead, and never fewer than main.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.dashboard import crew_api_chat_rows
from kiro_crew.dashboard.crew_api_chats import PLACES_MAX


def remember(places: dict[str, tuple[int, str]], page: list[dict[str, Any]], listed: int) -> None:
    """Record where each row of *page* was served in *places* (main's ``_remember``),
    dropping the least recently served past twice *listed*, the length of the list the
    page came from, or past ``PLACES_MAX`` when that is more. A shorter list never shrinks
    the map: a page of the longer one may still be asked for.

    An empty page records nothing and drops nothing: a caller whose rows are not
    allowed is served an empty list, and its length must not trim the places the
    other callers' pages hold."""
    if not page:
        return
    held = len(places)
    for row in page:
        places.pop(row["id"], None)
        places[row["id"]] = crew_api_chat_rows.sort_key(row)
    bound = max(PLACES_MAX, 2 * listed, held)
    while len(places) > bound:
        del places[next(iter(places))]
