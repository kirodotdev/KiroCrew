"""Settle a pending MCP elicitation with a person's answer: one check, two callers.

The dashboard's card (``handlers/chat_elicitation.py``) and the host owner's Crew API
route (``crew_api_questions.py``) both answer through :func:`settle_elicitation`, so
the first valid answer wins whichever of them carries it and a value the form refuses
is refused by both.
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew.agent_sdk.elicitation import (
    ELICITATION_ACCEPT,
    ELICITATION_MODE_URL,
    PROPERTIES_MAX,
    STRING_VALUE_MAX_CHARS,
    ElicitationRequest,
    validate_form_content,
)
from kiro_crew.dashboard.crew_api_question_index import elicitation_ended
from kiro_crew.dashboard.state import row_mid

#: The row role the chat runner appends for an elicitation card.
ELICITATION_ROW_ROLE = "elicitation"

#: The answer body's ceiling, sized from what the parser admits rather than the
#: shared 64 KiB default: every field a form may carry, each at the longest
#: string the schema allows, in four-byte UTF-8, plus JSON quoting, the field
#: names and the two ids. A form the card drew must be answerable; a body past
#: this is not an answer to any form this client renders.
ELICITATION_BODY_MAX_BYTES = PROPERTIES_MAX * STRING_VALUE_MAX_CHARS * 4 + 64 * 1024


class ElicitationNotPending(Exception):
    """The elicitation named is not waiting: it was answered, ended or replaced."""


def _elicitation_row(
    slot: Any, request_id: str, request_mid: str
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The slot's elicitation row carrying *request_id* AND stamped *request_mid*,
    with its parsed meta: the row the card that posted was drawn from."""
    for message in reversed(slot.messages):
        if message.get("role") != ELICITATION_ROW_ROLE or row_mid(message) != request_mid:
            continue
        try:
            meta = json.loads(message.get("cls") or "")
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(meta, dict) and meta.get("request_id") == request_id:
            return message, meta
    return None


def settle_elicitation(
    state: Any, slot: Any, request_id: str, request_mid: str, action: str, content: Any
) -> None:
    """Resolve the elicitation *request_id* of *slot* with *action*, one of
    ``ELICITATION_ACTIONS``.

    Runs on the event loop with no await, so the request checked is the request
    answered. Raises :class:`ElicitationNotPending` when it does not wait, and
    ``ElicitationContentError`` when *content* does not fit the form, which leaves
    it waiting for a corrected answer.
    """
    # The answer binds to the row the person READ, not to whichever request
    # now holds the id: an ACP request id is connection-scoped and a backend
    # may reuse one after the earlier ask expired, so a delayed POST from the
    # old card must not accept the new question. ``approval_instance`` is the
    # same instance check the permission card's native approve runs.
    fut = slot._approval_futures.get(request_id)
    found = _elicitation_row(slot, request_id, request_mid)
    if (
        fut is None
        or fut.done()
        or found is None
        or slot.approval_instance(request_id, found[0]) != request_mid
    ):
        raise ElicitationNotPending(request_id)
    row, meta = found
    if action == ELICITATION_ACCEPT and meta.get("mode") != ELICITATION_MODE_URL:
        # The runner reads the validated answer back off the row once the
        # future resolves; the row is the one place both sides can see.
        meta["answer"] = validate_form_content(ElicitationRequest.from_dict(meta), content)
        row["cls"] = json.dumps(meta)
    fut.set_result(action)
    elicitation_ended(state, fut)


__all__ = [
    "ELICITATION_BODY_MAX_BYTES",
    "ELICITATION_ROW_ROLE",
    "ElicitationNotPending",
    "settle_elicitation",
]
