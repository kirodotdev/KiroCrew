"""How a Kiro Workflows step reads its parent chat's approval mode, agent and app."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from kiro_crew.dashboard.chat_turn.tool_approval import (
        _auto_approve_reason,
        _slot_is_trusted,
    )


def _kas_step_mode_reader(state: Any, slot: Any) -> Callable[[], tuple[str, str]]:
    """How a KAS workflow step reads its parent chat's approval mode, when it asks.

    The same flags this chat's own tool calls consult, in the same precedence
    (:func:`_auto_approve_reason`), with the same channel scoping of the CLI
    launch grant (``yolo_reaches``): the process-wide override where it reaches
    this chat, or this chat's trust (session or scoped), is ``trust``;
    ``_trust_reads`` alone is ``trust_reads``; anything else is ``normal``. Read
    at request time, not captured, so the picker's change reaches the next step.
    """

    def read() -> tuple[str, str]:
        yolo = bool(state.is_yolo_active() and state.yolo_reaches(slot))
        if yolo or _slot_is_trusted(slot):
            return "trust", _auto_approve_reason(slot, yolo)
        if getattr(slot, "_trust_reads", False):
            return "trust_reads", "trust_reads"
        return "normal", ""

    return read


def _kas_step_identity_reader(slot: Any) -> Callable[[], tuple[str, str]]:
    """How a KAS workflow step reads its parent chat's ``(agent, app)``, when it asks.

    The pair this chat's own tool calls hand the tool gate (``tool_approval``'s
    ``on_tool_call``): ``slot.agent`` and ``slot._app``, each ``""`` when unset.
    Read at request time, not captured, so a chat moved to another agent or app
    after its turn has its next step judged where it is then.
    """

    def read() -> tuple[str, str]:
        return slot.agent or "", slot._app or ""

    return read
