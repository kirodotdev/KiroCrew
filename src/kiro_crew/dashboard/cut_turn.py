"""The turn a crash cut, put back into the prompt that goes on with it.

The harness stores a prompt only once its turn is under way, so a turn cut by the
process dying can be missing from the conversation ``session/load`` restores, and a
natively resumed session gets no Kiro Crew replay. The prompt of a Resume then carries
that turn, or the model answers the message before it.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def cut_turn_preamble(
    slot_key: str, rows: list[dict[str, Any]], *, resume_row: dict[str, Any] | None
) -> str:
    """The ``[INTERRUPTED TURN]`` block of the turn above *resume_row* in *rows*, or ``""``.

    The caller puts it in front of the finished prompt, after the egress scrub, which
    would otherwise neutralize the block's own (registered) frame.
    """
    # circular import: the dashboard state and the context builder import the turn code.
    from kiro_crew.context import build_interrupted_turn_preamble
    from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS

    preamble = build_interrupted_turn_preamble(
        rows,
        current=resume_row,
        opener_inject_kinds=TURN_OPENING_INJECT_KINDS,
    )
    if preamble:
        logger.info("Restoring the interrupted turn of slot %s", slot_key)
    return preamble
