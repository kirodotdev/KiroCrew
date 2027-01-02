"""``decision_card.requested`` and ``decision_card.resolved`` on the owner's instance stream.

``decision_cards.publish`` tells the dashboard of every change of the open cards; after it,
:func:`changed` compares the open cards with the ones this stream's readers were last told of
(``DecisionCardStore.told``) and queues a line for each difference:

* a card that is open now, and was not, or is another open of the same card, is
  ``requested``. One whose answer was refused comes back this way;
* one that left the open cards is ``resolved``, with ``state``: ``answered`` (a declined one
  too), ``expired`` or ``withdrawn``.

Only the machine owner's stream holds them, and both carry ids and a state word, never a text.
They wait on the chain the chat list's lines wait on, at most ``QUEUE_MAX`` at once; past that
the readers are told ``410 resync_required`` and list the cards again.

What was told starts as the open cards the store read from its file, so a card that leaves
right after a restart is told too. A draft in that file opens with the restart and is told as
``requested`` by the startup step (``decision_cards.settle_sending``). A change the shutdown
step left untold keeps the stream's open marker (:func:`unfinished`).
"""

from __future__ import annotations

import logging
import weakref
from typing import Any, Final

logger = logging.getLogger(__name__)

ANSWERED: Final = "answered"
EXPIRED: Final = "expired"
WITHDRAWN: Final = "withdrawn"

_LINES: weakref.WeakKeyDictionary[Any, Any] = weakref.WeakKeyDictionary()


def _lines(state: Any) -> Any:
    from kiro_crew.dashboard.crew_api_chat_list_events import Lines
    from kiro_crew.dashboard.crew_api_question_index import _mark_lost

    return _LINES.setdefault(state, Lines("decision card event", _mark_lost))


def _open_now(store: Any) -> dict[str, tuple[str, str]]:
    return {
        rec["card_id"]: (str(rec.get("open_id") or ""), str(rec.get("session_key") or ""))
        for rec in store.open_records()
    }


def _ended(store: Any, card_id: str) -> str:
    """Why *card_id* is not open any more."""
    if card_id in store.answered or store.is_sending(card_id):
        return ANSWERED
    return EXPIRED if card_id in store.expired or store.ran_out(card_id) else WITHDRAWN


def changed(state: Any, store: Any) -> None:
    """Queue a line for each card that opened or left since the last call. On the loop;
    never raises: a card never fails for its event."""
    from kiro_crew.dashboard import crew_api_chat_list_events as list_events
    from kiro_crew.dashboard.crew_api_event_records import (
        DECISION_CARD_REQUESTED,
        DECISION_CARD_RESOLVED,
    )

    try:
        if state not in list_events._SERVED:
            return
        now, told = _open_now(store), store.told
        lines: list[tuple[str, str, dict[str, Any]]] = []
        for card_id, (open_id, key) in told.items():
            if card_id not in now:
                data = {"card_id": card_id, "open_id": open_id, "state": _ended(store, card_id)}
                lines.append((DECISION_CARD_RESOLVED, key, data))
        for card_id, (open_id, key) in now.items():
            if card_id not in told or told[card_id][0] != open_id:
                data = {"card_id": card_id, "open_id": open_id}
                lines.append((DECISION_CARD_REQUESTED, key, data))
        store.told = now
        store.answered.clear()
        store.expired.clear()
        if lines:
            _lines(state).put(state, lambda: _write(lines))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Crew API decision card events not queued: %s", type(exc).__name__)


def _write(lines: list[tuple[str, str, dict[str, Any]]]) -> None:
    """Write *lines*, each ``(type, history key, data)``, with one sync. Blocks."""
    from kiro_crew.dashboard import crew_api_chat_list_events as list_events
    from kiro_crew.dashboard import crew_api_instance_events as instance_events
    from kiro_crew.dashboard.crew_api_chat_rows import chat_id, id_key
    from kiro_crew.dashboard.token_secret import _get_secret

    secret = id_key(_get_secret())
    keys = (instance_events.OWNER_STREAM,)
    instance_events.gateway_instance_log().prepare_if_open(keys)
    list_events._write_all(
        [(kind, {"chat": chat_id(secret, key), **data}) for kind, key, data in lines], keys
    )


def unfinished(state: Any) -> bool:
    """Whether the shutdown step stopped the writes before a reader was told of a change."""
    store = getattr(state, "__dict__", {}).get("_decision_card_store")
    return store is not None and store.told != _open_now(store)


__all__ = ["changed", "unfinished"]
