"""What a chat's client says about the prompt it runs, read for a steer.

A steer joins a running turn only while the engine still runs a prompt. These two probes
ask the client and answer False whenever it cannot say:
:func:`_engine_has_no_prompt` is True only when the client says no prompt is in flight,
and :func:`_native_turn_running` is True only when it says the engine still owes its
prompt an answer. ``chat_delivery.steer_into_running_turn`` is their caller.
"""

from __future__ import annotations

import logging
from typing import Any

#: The delivery module's logger: a failed probe is part of that steer's story.
logger = logging.getLogger("kiro_crew.dashboard.chat_delivery")


def _engine_has_no_prompt(client: Any) -> bool:
    """True only when *client* says plainly that no prompt is in flight.

    Reads ``has_active_turn()``, which every ACP client and session provider
    implements. A client that cannot answer keeps the steer path it had.
    """
    probe = getattr(client, "has_active_turn", None)
    if not callable(probe):
        return False
    try:
        return probe() is False
    except Exception:  # noqa: BLE001 - an unreadable probe keeps the prior behavior
        logger.debug("has_active_turn probe failed", exc_info=True)
        return False


def _native_turn_running(client: Any) -> bool:
    """True only when *client* says the engine still owes its prompt an answer.

    The signal a Stop's cancel reads (``AcpSessionProvider.native_turn_running``),
    so steer and Stop agree on whether a turn runs. A client that cannot answer
    reads False.
    """
    probe = getattr(client, "native_turn_running", None)
    if not callable(probe):
        return False
    try:
        return probe() is True
    except Exception:  # noqa: BLE001 - an unreadable probe reads as not running
        logger.debug("native_turn_running probe failed", exc_info=True)
        return False
