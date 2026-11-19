"""The whole-message quote a send carries (``meta.quote``), bounded for its queue entry and row.

Every delivery path reads it through :func:`quote_meta`; ``chat_delivery`` keeps
these names on its own import path for its callers.
"""

from __future__ import annotations

import logging

from kiro_crew.dashboard.chat_utils import _redact_meta

logger = logging.getLogger(__name__)

# The whole-message quote a send may carry (``meta.quote``, minted by the
# dashboard's ``chat-core/composer/messageQuote.ts``): the quoted text is capped
# client-side at 1500 chars plus an ellipsis, so anything past this bound is not
# a quote the client produced. The other fields are short identifiers / a
# display name.
QUOTE_META_KEY = "quote"
QUOTE_TEXT_MAX_LEN = 2048
QUOTE_FIELD_MAX_LEN = 256
QUOTE_ROLES = frozenset({"user", "assistant"})


def quote_meta(user_meta: dict | None, *, user_origin: bool = True) -> dict[str, dict[str, str]]:
    """The whole-message quote of a send's ``meta``, bounded, or ``{}``.

    Same retention discipline as :func:`attachment_meta`: a record the
    dashboard's card could not draw (wrong role, missing or non-string text, a
    field over its bound) is dropped WHOLE rather than trimmed -- a trimmed quote
    is a different quote, and the text beside it still carries the blockquote,
    so nothing is lost by refusing the card. The text and the display name are
    user-supplied; ``user_origin`` decides whether the record is redacted here
    (see the tail of this function).
    """
    if not isinstance(user_meta, dict):
        return {}
    raw = user_meta.get(QUOTE_META_KEY)
    if not isinstance(raw, dict):
        return {}
    role = raw.get("role")
    text = raw.get("text")
    # Type-gated before the set lookup: an unhashable role (a list, a dict)
    # off the request body must refuse the record, not raise out of the send.
    if not isinstance(role, str) or role not in QUOTE_ROLES:
        return {}
    if not isinstance(text, str) or not text.strip():
        return {}
    if len(text) > QUOTE_TEXT_MAX_LEN:
        logger.warning(
            "quote meta refused: %d-char text over the %d-char bound", len(text), QUOTE_TEXT_MAX_LEN
        )
        return {}
    out: dict[str, str] = {"role": role, "text": text}
    for key in ("ts", "mid", "author"):
        value = raw.get(key)
        if not isinstance(value, str) or not value:
            continue
        if len(value) > QUOTE_FIELD_MAX_LEN:
            logger.warning(
                "quote meta refused: %r over the %d-char bound", key, QUOTE_FIELD_MAX_LEN
            )
            return {}
        out[key] = value
    # The session's own human's record is stored as given: the same text already
    # opens the row's ``content`` as the ``>`` block they sent, and their row
    # keeps its content as typed (``queued_text_for_display``). The card is drawn
    # only where ``content`` starts with the block this record serializes to, so
    # a record redacted on its own would never match -- card AND raw block, and
    # the first queue edit would drop the record. Any other sender (an app's
    # token, a peer) gets the display redaction its text gets, here, once, so
    # every frame and row the record rides carries the redacted form.
    if user_origin:
        return {QUOTE_META_KEY: out}
    redacted = _redact_meta({QUOTE_META_KEY: out})
    return {QUOTE_META_KEY: redacted[QUOTE_META_KEY]}
