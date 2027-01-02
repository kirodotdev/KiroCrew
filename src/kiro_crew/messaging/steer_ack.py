"""The agent's inline steer acknowledgement, for the readers of a reply.

Where a frame starts and ends is decided in :mod:`kiro_crew.terminal_safe`, a leaf, so
that the credential pass reads a text past the same frames without importing this
package. Every other Python reader takes it from here: the channel stream filter and
whole-text strip in ``messaging.driver``, the Discord and Telegram renderers, and the
sidebar preview. The dashboard's own parser,
``website/src/app-sdk/protocol/steering.ts``, applies the same rule.
"""

from __future__ import annotations

from kiro_crew.constants import OPTIONS_RE_LINE
from kiro_crew.terminal_safe import (
    STEER_MARKER_RE,
    STEER_PREFIX,
    STEER_PREFIX_RE,
    balanced_close,
    find_steering_acks,
    open_steering_ack,
    strip_steering_acks,
)

__all__ = [
    "STEER_MARKER_RE",
    "STEER_PREFIX",
    "balanced_close",
    "close_open_ack",
    "find_steering_acks",
    "strip_steering_acks",
]


def close_open_ack(text: str, *, choices_out: bool = False) -> str:
    """*text* with each frame a later ``]`` could still change closed, its words left out.

    Those are the one a stopped turn left open and one whose brackets do not balance.
    For a text that goes on after the event the frame was stopped at. ``choices_out``
    is for a reader that takes the frames out after the choices: the ``[OPTIONS: ...]``
    lines go first, as in the chat, so a ``]`` of theirs closes no frame, and what the
    chat keeps as text because a frame follows it on its line still has one after it.
    """
    if STEER_PREFIX_RE.search(text) is None:
        return text
    if choices_out:
        text = OPTIONS_RE_LINE.sub("", text)
    settled = set(find_steering_acks(text, unbalanced=False))
    cuts = [(ack.start, ack.end) for ack in find_steering_acks(text) if ack not in settled]
    if (cut := open_steering_ack(text)) is not None:
        cuts.append(cut)
    out: list[str] = []
    pos = 0
    for start, end in cuts:
        out += [text[pos:start], f"{STEER_PREFIX} steer-0]"]
        pos = end
    return "".join([*out, text[pos:]]) if out else text
