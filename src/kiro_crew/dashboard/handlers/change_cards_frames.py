"""The ``card_update`` frame: one change card's public record, sent to owner tabs only.

:func:`kiro_crew.dashboard.handlers.change_cards._broadcast` sends it after it records
a public change in the card's conversation row and the slot list. A step's start (a
write's or the launch check's), a step withdrawn because it raised and a read step whose
result could not be saved send it alone, because the row and the slot list are folded
only from a step's result, while every open view of the card must learn whether a step
runs, so none offers a press over it or keeps showing it running.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

WS_CARD_UPDATE = "card_update"


async def send_card_update(state: Any, card: dict[str, Any]) -> int:
    """Send *card* to every owner tab and return how many took it; never raises."""
    deliver = getattr(state, "deliver_ws_owners", None)
    if deliver is None:
        return 0
    try:
        return int(await deliver(WS_CARD_UPDATE, {"card": card}))
    except Exception:
        logger.debug("card_update delivery failed", exc_info=True)
        return 0
