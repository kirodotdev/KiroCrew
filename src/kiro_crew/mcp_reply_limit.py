"""How long one tool answer may be for the engine that asked, and the last step to fit it.

``build_tool_response`` cuts every answer at ``MAX_RESPONSE_LEN`` characters. KAS stops
far below that: it gives its model a tool result only while the text is under 30,000
UTF-16 units. From there on it saves the text to a file and passes on the first and last
500. So a long chat read reaches the model as its first and last lines, and each look at
the rest costs another call.

The KAS harness puts :data:`REPLY_LIMIT_ENV` on Kiro Crew's own servers. A server that
runs for one session reads it from its environment. A shared one gets it with each call:
the session's stub writes it into the call's ``_meta`` (:func:`with_reply_limit`). With
neither, the engine takes what the transport takes, and nothing here changes an answer.

A tool that pages asks :func:`reply_limit` or :func:`page_limit`, so its page fits and
its own cursor names the rest. Every other answer goes through :func:`fit_answer`, the
dispatcher's last step, which keeps both ends and saves the whole text where the chat's
file tools can read it.
"""

from __future__ import annotations

import logging
import os
import secrets
import time
from typing import TYPE_CHECKING, Any

from kiro_crew.validation_parts.input_bounds import MAX_RESPONSE_LEN

if TYPE_CHECKING:
    from kiro_crew.mcp_caller import CallerContext

logger = logging.getLogger(__name__)

#: The longest tool answer KAS passes on whole, in UTF-16 units: from 30,000 on it shows
#: the model 1,000.
KAS_ANSWER_LIMIT = 29_999
REPLY_LIMIT_ENV = "KIROCREW_TOOL_REPLY_LIMIT"
#: The ``params._meta`` key a stub writes the limit under. A size, never an identity.
REPLY_LIMIT_META_KEY = "kirocrew.reply-limit"
#: Below this no answer is worth its note; a smaller or unreadable value is no limit.
_LEAST = 2_000
#: What :func:`fit_answer` keeps of the end, where an answer says how to go on.
_TAIL = 1_500
_UNSAVED_MARK = "\n…[response truncated]\n"
_SWEEP_EVERY_SECS = 3600.0
_swept_at: float | None = None


def limit_in(value: Any) -> int:
    """*value* as a limit, or ``MAX_RESPONSE_LEN`` when it names none."""
    try:
        limit = int(value)
    except (TypeError, ValueError, OverflowError):
        return MAX_RESPONSE_LEN
    return limit if _LEAST <= limit < MAX_RESPONSE_LEN else MAX_RESPONSE_LEN


def limit_for(caller: "CallerContext | None") -> int:
    """The limit of *caller*'s engine: the call's own, else this process's."""
    if caller is not None and caller.reply_limit:
        return limit_in(caller.reply_limit)
    return limit_in(os.environ.get(REPLY_LIMIT_ENV))


def reply_limit() -> int:
    """The most characters the answer of the tool call in flight may have."""
    from kiro_crew.mcp_caller import current_caller

    return limit_for(current_caller())


def page_limit() -> int:
    """What a page that must be trimmed is cut down to, short of :func:`reply_limit`."""
    return trimmed(reply_limit())


def trimmed(limit: int) -> int:
    """The size of a trimmed page for an engine with *limit*: room is left for a wrapper."""
    return min(MAX_RESPONSE_LEN - 10_000, limit - 999)


def limited() -> bool:
    """Whether the engine of the tool call in flight takes less than the transport."""
    return reply_limit() < MAX_RESPONSE_LEN


def length(text: str) -> int:
    """How long the engine of the call in flight counts *text*, once sanitized.

    One that names a limit counts UTF-16 units. The transport counts characters.
    """
    return _units(text) if limited() else len(text)


def with_reply_limit(msg: dict[str, Any], limit: str) -> "dict[str, Any] | None":
    """The ``tools/call`` *msg* with *limit* in its ``_meta``, or ``None`` for another frame."""
    params = msg.get("params")
    if msg.get("method") != "tools/call" or not isinstance(params, dict):
        return None
    meta = params.get("_meta")
    meta = {**(meta if isinstance(meta, dict) else {}), REPLY_LIMIT_META_KEY: limit}
    return {**msg, "params": {**params, "_meta": meta}}


def fit_answer(text: str, limit: int, server_name: str) -> str:
    """*text* as an engine with *limit* passes it on whole.

    An answer that fits, or that asks nothing below the transport's own cut, is returned
    as it is. A longer one is saved and shortened as the gateway shortens a tool server's
    (``mcp_gateway.spill``), with its end kept too. One that cannot or may not be saved is
    cut only at the transport's length: the engine then does what it does with any long result.
    """
    from kiro_crew.validation_parts.text_sanitizer import sanitize_string
    from kiro_crew.validation_parts.wire_envelopes import TextWithImage

    if limit >= MAX_RESPONSE_LEN or len(text) * 6 <= limit:
        return text
    sent = sanitize_string(text)
    if _units(sent) <= limit:
        return text
    from kiro_crew.mcp_gateway import spill
    from kiro_crew.mcp_gateway.pool import _resolve_spill_threshold

    try:
        if _resolve_spill_threshold() == 0:
            raise OSError("the operator keeps no answer in a file")
        _sweep_when_due()
        path, size = spill.save_text(sent, server_name, secrets.token_hex(8))
    except Exception as exc:  # noqa: BLE001 - an answer that is not saved goes out as it is
        logger.debug("%s: a long answer was not saved (%s)", server_name, exc)
        if len(sent) <= MAX_RESPONSE_LEN:
            return text
        # The transport's own cut takes the end, and with it how to go on.
        room = MAX_RESPONSE_LEN - _TAIL - len(_UNSAVED_MARK)
        fitted = sent[:room] + _UNSAVED_MARK + sent[-_TAIL:]
    else:
        room = max(0, limit - _units(spill._marker(path, size)) - 2)
        tail = min(_TAIL, room // 2)
        fitted = spill.shortened(sent, path, size, room - tail, tail=tail, encoding="utf-16-le")
    return TextWithImage(fitted, text.image) if isinstance(text, TextWithImage) else fitted


def _sweep_when_due() -> None:
    """Drop old saved answers, at most hourly: a server with no gateway daemon has no other."""
    global _swept_at
    now = time.monotonic()
    if _swept_at is None or now - _swept_at >= _SWEEP_EVERY_SECS:
        from kiro_crew.mcp_gateway.spill import cleanup_old_spill_files

        _swept_at = now
        cleanup_old_spill_files()


def _units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2
