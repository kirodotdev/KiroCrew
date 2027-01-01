"""Which assistant rows the chat page draws as nothing.

The backend twin of ``isHiddenReplyAt`` and ``turnHadPolicyBlock`` in
``website/src/app-sdk/turnPolicyBlock.ts``, and of ``replyTurnStats`` in
``website/src/pages/chat/replyFooter.ts``. Regenerate's target scan
(``chat_regenerate``) asks it so the server regenerates the reply the dashboard
put the Regenerate button on, not a hidden row after it, and keeps that reply with
the turn stats the dashboard showed under it.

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

from kiro_crew.history_schema import is_retracted_steer_row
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

    The walk steps past a steer the person took back before the turn read it
    (:func:`~kiro_crew.history_schema.is_retracted_steer_row`): the turn never read
    it, so there is no steer of theirs to acknowledge. Any other ``user`` row ends
    the walk, a steer the model read included. The walk ends only at a ``user``
    row, so it passes turn-opening inject rows, a quirk of the twin kept on purpose.
    """
    from kiro_crew.dashboard.chat_utils import HOST_DECLINE_CAUSE_META_KEY
    from kiro_crew.dashboard.state import REFUSAL_INBAND_RECOVERY_PREFIX

    blocked = False
    for i in range(min(index, len(messages) - 1), -1, -1):
        row = messages[i]
        if not isinstance(row, Mapping) or is_retracted_steer_row(row):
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
    row = messages[index]
    if not hidden_invisible_assistant_row(row, steer_chip=False):
        return False
    return hidden_invisible_assistant_row(row, steer_chip=True) or turn_had_policy_block(
        messages, index
    )


def _opens_turn(row: Mapping[str, object]) -> bool:
    """``opensTurn`` (``RecoveryCard.tsx``) for a row that is not ``user``: an opener
    role (``TURN_OPENER_ROLES``: a monitor or AutoNudge wake, a drained sub-agent
    result), or an inject whose stamped kind dispatched a turn of its own. An opener
    role opens a turn whether or not it carries ``meta.steer``, unlike Regenerate's
    own refusal (``chat_regenerate._opens_wake_turn``)."""
    from kiro_crew.dashboard.chat_handlers import _TURN_OPENER_ROLES
    from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS

    role = row.get("role")
    if role in _TURN_OPENER_ROLES:
        return True
    meta = row.get("meta")
    kind = meta.get("injectKind") if isinstance(meta, Mapping) else None
    return role == "inject" and isinstance(kind, str) and kind in TURN_OPENING_INJECT_KINDS


def reply_turn_stats(messages: Sequence[Mapping[str, object]], index: int) -> object:
    """``replyTurnStats`` (``website/src/pages/chat/replyFooter.ts``): the turn stats
    the dashboard draws under row *index*, read off :func:`turn_stats_row`."""
    carrier = turn_stats_row(messages, index)
    if carrier is None:
        return None
    meta = messages[carrier].get("meta")
    return meta.get("turn_stats") if isinstance(meta, Mapping) else None


def turn_stats_row(messages: Sequence[Mapping[str, object]], index: int) -> int | None:
    """The index of the row whose turn stats the dashboard draws under row *index*.

    The row's own when it carries them. Otherwise those of a steering-note-only reply
    hidden right after it in the same turn: the runner stamps a turn's last reply, and
    when that row draws nothing its stats show under the reply above it. An
    invisible-only row keeps its stats to itself and ends the walk. ``None`` when
    neither holds. The walk steps past a steer taken back before the turn read it,
    as the policy walk does, and stops at any other ``user`` row (a steer the model
    read too), a row that opens a turn, or a reply the dashboard draws; it passes
    system notices and every other row.
    """
    from kiro_crew.dashboard.system_notices import is_system_notice

    row = messages[index]
    meta = row.get("meta")
    own = meta.get("turn_stats") if isinstance(meta, Mapping) else None
    if _js_truthy(own) or row.get("role") == "streaming":
        return index
    for j in range(index + 1, len(messages)):
        later = messages[j]
        if is_retracted_steer_row(later):
            continue
        role = later.get("role")
        if role == "user" or _opens_turn(later):
            return None
        later_meta = later.get("meta")
        if is_system_notice(role, dict(later_meta) if isinstance(later_meta, Mapping) else None):
            continue
        if role == "assistant" and is_hidden_reply_at(messages, j):
            stats = later_meta.get("turn_stats") if isinstance(later_meta, Mapping) else None
            if _js_truthy(stats):
                # A stamp ends the attempt that wrote it: stats further on are another run's.
                return None if hidden_invisible_assistant_row(later) else j
            continue
        if role in ("assistant", "streaming"):
            return None
    return None
