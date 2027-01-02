"""Whose a saved chat is, by its own metadata line.

A leaf: the ownership checkpoint (``slot_ownership``) and the waits in front of it
(``tab_waits``) ask the same question.
"""

from __future__ import annotations

from typing import Any


def app_owns_transcript_meta(meta: Any, request_app: str) -> bool:
    """Whether the transcript metadata line *meta* records *request_app* as its owner app.

    Positive identity: a line with no recorded app is the person's, never an
    app's. Distinct from ``token_auth.app_owns_transcript``, which asks whether a
    LIVE slot of the app writes that transcript; this reads the persisted record,
    for a session that has no live slot.
    """
    return (
        bool(request_app) and isinstance(meta, dict) and str(meta.get("app") or "") == request_app
    )
