"""A dashboard turn's view of a fallback the ENGINE made (``acp/engine_fallback.py``).

The engine's fallback answers the refused turn only. The handle names the model
the engine runs while the turn lasts, and the provider puts the session back on
its own model once the prompt ends (``llm_helpers.restore_engine_promotion``), so
nothing here writes the slot: ``slot.model``, the pick generation, the pick epoch
and Crew's own fallback records keep what they held before the move, and the turn
ends with one notice saying the fallback answered for this turn.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.agent_sdk.drivers.acp_vocab import (
    EngineFallbackWalk,
    engine_served_model,
    tracker_of,
    walk_outcome,
)

logger = logging.getLogger(__name__)


def finish_engine_fallback(
    slot: Any, walk: EngineFallbackWalk, *, stop_reason: str, cancelled: bool
) -> None:
    """Append the walk's line to the transcript, once, when the turn ends.

    A persisted notice card, like the other model notices, so the account of
    which model answered survives a reload. Never raises: it runs in the turn's
    teardown, where an exception would mask the one that ended the turn.
    """
    try:
        outcome = walk_outcome(stop_reason, cancelled=cancelled)
        line = walk.line(outcome)
        walk.hops.clear()
        walk.promoted_to = None
        if line:
            slot.append("notice", line, "msg msg-info")
    except Exception:  # noqa: BLE001 - teardown must not raise
        logger.warning("engine fallback notice failed", exc_info=True)


def hook_session_model(client: Any, *, in_prompt: bool) -> str | None:
    """The model a hook fired now sees as ``KIROCREW_SESSION_MODEL``, or ``None``.

    Inside a prompt the engine may have hopped to another model while a pinned
    ``served_model`` still names the pin, so the engine's reading wins. Before
    a prompt, a turn-scoped hop still standing is undone when the prompt
    starts, so the model it moved off is the one named. Auto is no model.
    """
    served = getattr(client, "served_model", "")
    model = served if isinstance(served, str) else ""
    if in_prompt:
        model = engine_served_model(client) or model
    else:
        tracker = tracker_of(client)
        if tracker is not None:
            model = tracker.next_prompt_model(model)
    return model if model and model.strip().lower() != "auto" else None
