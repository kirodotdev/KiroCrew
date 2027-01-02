"""Shared engines holding a sign-in Kiro refused take no new chat (runtime fabric).

A KAS engine keeps the token it was served until that token expires. When Kiro refuses
the token early and Crew renews it (:mod:`kiro_crew.acp.kas_refused_sign_in`), the refused
turn runs once more on another engine, and only an engine that asks for its token after
the renewal has the new one. A shared engine started before it would take the chat back
and be refused again.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def close_to_new_chats(runtime: object, served: str | None) -> int:
    """Close *runtime*, and each engine served the same token, to new chats; how many closed.

    *served* is the digest of the refused token, None when the engine recorded none. Each
    live chat keeps its engine until its own turn is refused, and the last one to leave
    ends it. Never raises: the turn's retry still runs when this fails.
    """
    from kiro_crew import runtime_ownership

    def holds_it(other: object) -> bool:
        if other is runtime:
            return True
        return served is not None and getattr(other, "_kas_served_token_digest", None) == served

    try:
        closed = runtime_ownership.table().close_runtimes_to_joins(holds_it)
    except Exception:  # noqa: BLE001 - the retry must still run
        logger.warning("Could not close the engines on a refused sign-in", exc_info=True)
        return 0
    if closed:
        logger.warning(
            "Kiro refused a sign-in Crew has renewed: closed %d engine(s) holding it to new chats",
            closed,
        )
    return closed
