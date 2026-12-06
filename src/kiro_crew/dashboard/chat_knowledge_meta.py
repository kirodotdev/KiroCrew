"""The knowledge envelope mark a send carries, kept for a queued send's card.

The dashboard records the injected knowledge envelope's length and hash on
``meta.knowledge.envelope`` at send time. A queue entry keeps only that mark,
under its own key, so the queue card can find the envelope at the head of the
entry's text without the knowledge text itself.
"""

from __future__ import annotations

from typing import Any

# Bounds on a knowledge envelope mark (``knowledge_meta``): no envelope is longer
# than the gateway's 60 MiB request body, and the base36 djb2 hash is 7 characters.
KNOWLEDGE_ENVELOPE_META_KEY = "knowledgeEnvelope"
KNOWLEDGE_ENVELOPE_MAX_LEN = 60 * 1024 * 1024
KNOWLEDGE_HASH_MAX_LEN = 16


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
