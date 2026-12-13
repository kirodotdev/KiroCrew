"""Which assistant rows the chat page draws as nothing.

The backend twin of ``isHiddenReplyAt`` and ``turnHadPolicyBlock`` in
``website/src/app-sdk/turnPolicyBlock.ts``. Regenerate's target scan
(``chat_regenerate``) asks it so the server regenerates the reply the dashboard
put the Regenerate button on, not a hidden row after it.

The two sides judge the same rows: the dashboard judges the rows
``_prepare_messages`` sends, and the handler hands this module the same
projection (``wire_rows.WireRows``). The hidden-row and steering text rules live
in :mod:`kiro_crew.preview_text` and :mod:`kiro_crew.messaging.steer_ack`, which
the dashboard's gateway-text helpers mirror; this module keeps the turn's
policy-block walk and the hidden/steer-only decision. JavaScript truthiness is
kept for the metadata flags, and
``test/fixtures/hidden_reply_rows.json`` holds both sides to one verdict per row;
a change to either side's rule needs a row there.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

from kiro_crew.preview_text import hidden_invisible_assistant_row


def _js_truthy(value: object) -> bool:
    """JavaScript's truthiness: only ``undefined``/``null``, ``false``, ``0``,
    ``NaN`` and ``""`` are false; an empty array or object is true."""
    if value is None or value is False or value == "":
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return value != 0 and not (isinstance(value, float) and math.isnan(value))
    return True


def turn_had_policy_block(messages: Sequence[Mapping[str, object]], index: int) -> bool:
    """``turnHadPolicyBlock``: a tool-blocked inject, or a row carrying a host
    approval decline's cause, sits between row *index* (itself included) and the
    nearest ``user`` row, and that row is not a steer.

    The walk ends only at a ``user`` row, so it passes turn-opening inject rows,
    and a taken-back steer still counts as a steer (it keeps ``meta.steer``).
    Both quirks are the twin's, kept on purpose.
    """
    from kiro_crew.dashboard.chat_utils import HOST_DECLINE_CAUSE_META_KEY
    from kiro_crew.dashboard.state import REFUSAL_INBAND_RECOVERY_PREFIX

    blocked = False
    for i in range(min(index, len(messages) - 1), -1, -1):
        row = messages[i]
        if not isinstance(row, Mapping):
            continue
        role = row.get("role")
        if role == "user":
            meta = row.get("meta")
            if isinstance(meta, Mapping) and _js_truthy(meta.get("steer")):
                return False
            break
        if role == "inject":
            content = row.get("content")
            if isinstance(content, str) and content.startswith(REFUSAL_INBAND_RECOVERY_PREFIX):
                blocked = True
        meta = row.get("meta")
        if isinstance(meta, Mapping) and _js_truthy(meta.get(HOST_DECLINE_CAUSE_META_KEY)):
            blocked = True
    return blocked


def is_hidden_reply_at(messages: Sequence[Mapping[str, object]], index: int) -> bool:
    """``isHiddenReplyAt``: assistant row *index* draws nothing on the chat page.

    Either its text is invisible-only, or it is only a ``[STEERING …]`` note in a
    turn whose Steered chip ``turn_had_policy_block`` drops. The shared
    :func:`hidden_invisible_assistant_row` answers both text forms, with
    ``steer_chip=False`` for a surface that drops the chip.
    """
    row = dict(messages[index])
    if not hidden_invisible_assistant_row(row, steer_chip=False):
        return False
    return hidden_invisible_assistant_row(row, steer_chip=True) or turn_had_policy_block(
        messages, index
    )
