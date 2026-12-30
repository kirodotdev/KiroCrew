"""The bounded meta a send may carry: its attachment lists, its quote, its knowledge mark.

Moved out of :mod:`kiro_crew.dashboard.chat_delivery`, which re-exports every name
here so its callers keep their import path. One normalizer per field, applied at
every retention site, so no two stores can disagree about what was admitted.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.dashboard.chat_utils import _redact_meta
from kiro_crew.dashboard.slot_queue_repository import ATTACHMENT_META_KEYS

logger = logging.getLogger(__name__)

# Upper bounds on a send's attachment lists (``meta.files`` / ``meta.dirs``) as
# RETAINED by ``attachment_meta``. Every retention site stores the normalized
# result -- the queue entry, the pending-steer map, the persisted row meta, and
# the ``steer_push`` / ``queue_pop`` frames -- after paths pass through
# ``_redact_meta``. Redaction can rewrite credential content, but it does not
# limit input size. The gateway caps request bodies at 60 MiB, still far above
# the roughly 1 MiB per list these bounds admit, so these per-field bounds at
# the one normalizer remain the only size check before every retained copy. One
# named constant per bound, applied in the one normalizer every site calls, so
# no two stores can disagree about what was admitted. Generous against the
# composer (20 files per upload batch; a path is a filesystem path, PATH_MAX
# 4096 on Linux) so a legitimate send never trips them.
ATTACHMENT_LIST_MAX_ITEMS = 256
ATTACHMENT_PATH_MAX_LEN = 4096

# The whole-message quote a send may carry (``meta.quote``, minted by the
# dashboard's ``chat-core/composer/messageQuote.ts``): the quoted text is capped
# client-side at 1500 chars plus an ellipsis, so anything past this bound is not
# a quote the client produced. The other fields are short identifiers / a
# display name.
QUOTE_META_KEY = "quote"
QUOTE_TEXT_MAX_LEN = 2048
QUOTE_FIELD_MAX_LEN = 256
QUOTE_ROLES = frozenset({"user", "assistant"})

# Bounds on a knowledge envelope mark (``knowledge_meta``): no envelope is longer
# than the gateway's 60 MiB request body, and the base36 djb2 hash is 7 characters.
KNOWLEDGE_ENVELOPE_META_KEY = "knowledgeEnvelope"
KNOWLEDGE_ENVELOPE_MAX_LEN = 60 * 1024 * 1024
KNOWLEDGE_HASH_MAX_LEN = 16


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


def knowledge_meta(meta: object) -> dict[str, dict[str, Any]]:
    """``{"knowledgeEnvelope": {"len": ..., "hash": ...}}`` for the queue card, or ``{}``.

    Read off a send's ``meta.knowledge.envelope``, or a queue entry's own key.
    Only the mark, never the knowledge text: the card needs nothing else to find
    the envelope at the head of the entry's text, and the client checks the mark
    against that text, so a mark that does not match the edited text hides nothing.
    """
    if not isinstance(meta, dict):
        return {}
    mark = meta.get(KNOWLEDGE_ENVELOPE_META_KEY)
    if mark is None and isinstance(meta.get("knowledge"), dict):
        mark = meta["knowledge"].get("envelope")
    if not isinstance(mark, dict):
        return {}
    length, digest = mark.get("len"), mark.get("hash")
    if type(length) is not int or not 0 < length <= KNOWLEDGE_ENVELOPE_MAX_LEN:
        return {}
    if not isinstance(digest, str) or not 0 < len(digest) <= KNOWLEDGE_HASH_MAX_LEN:
        return {}
    return {KNOWLEDGE_ENVELOPE_META_KEY: {"len": length, "hash": digest}}


def attachment_meta(user_meta: dict | None) -> dict[str, list[str]]:
    """The attachment lists of a send's ``meta``, reduced to lists of strings.

    Anything that is not a non-empty list of non-empty strings is dropped
    rather than carried: these lists are indexed by marker number on the
    render side, so a malformed entry would shift every later marker onto the
    wrong path. An empty result means "carry nothing", keeping the entry meta
    in its prior shape for a send without attachments. An entry that does
    carry them drains alone (``chat_utils.carries_attachments``), so the row
    the drain writes has exactly one text for the lists to index.

    The paths pass through ``_redact_meta``, the same redaction every persisted
    row meta gets: a path is user-supplied text and can embed a credential
    just as a message can, and this list reaches every client of the slot
    (queue entry, drained row, ``queue_pop`` frame) -- the same places the
    message text reaches only after ``redact_credentials``.

    Bounded here, at the point of retention: a list over
    ``ATTACHMENT_LIST_MAX_ITEMS`` entries, or one carrying a path over
    ``ATTACHMENT_PATH_MAX_LEN`` chars, is refused WHOLE rather than sliced. A
    list cut at N leaves the markers past N resolving through the renderer's
    whitespace-bounded fallback (a spaced path truncated at its first space),
    and a path cut in place is a different path -- so the refusal takes the
    same shape a malformed list already gets, and says so once in the log.
    """
    out: dict[str, list[str]] = {}
    if not isinstance(user_meta, dict):
        return out
    for key in ATTACHMENT_META_KEYS:
        raw = user_meta.get(key)
        if not isinstance(raw, list) or not raw:
            continue
        if not all(isinstance(p, str) and p for p in raw):
            continue
        if len(raw) > ATTACHMENT_LIST_MAX_ITEMS:
            logger.warning(
                "attachment meta %r refused: %d entries over the %d-entry bound",
                key,
                len(raw),
                ATTACHMENT_LIST_MAX_ITEMS,
            )
            continue
        longest = max(len(p) for p in raw)
        if longest > ATTACHMENT_PATH_MAX_LEN:
            logger.warning(
                "attachment meta %r refused: a %d-char path over the %d-char bound",
                key,
                longest,
                ATTACHMENT_PATH_MAX_LEN,
            )
            continue
        out[key] = list(raw)
    if not out:
        return out
    redacted = _redact_meta(out)
    return {k: v for k, v in redacted.items() if isinstance(v, list)}
