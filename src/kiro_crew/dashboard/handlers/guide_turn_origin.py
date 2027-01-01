"""Whether the running turn carries a person's request for a change card.

rfc-agent-self-change, "Who may ask, and who presses": a card is raised from a turn a
person sent, and from the turn that continues their card. When a person presses a card,
the gateway starts a turn in the chat that asked (``card_continuation``) so the agent
reads the outcome and, if the work needs it, raises the next card. That turn is the
gateway's, not the person's (``_turn_user_sent`` is False, so it gets no person-only
grant), but it carries the request the person made: its row names the cards it
continues (``CARD_IDS_META_KEY``), and the gateway recorded, on each card, whether the
turn that raised it carried a person's request (``raised_on_person_turn``), and on a
restart card, whether each chat's ask that joined it did (``PERSON_ASKS_KEY``).

A Bot's own thread hears its card's answer as its ``[User action]`` turn
(``mate_user_actions.note_card``), a hidden turn with no row. The cards that turn
answers are queued with its line (:func:`queue_answered_card`) and tied, when the turn
starts, to that one turn's task (:func:`note_card_answer_turn`), so sessions,
conductors and Bots read the same provenance: any other turn of the thread, a later
one included, names no card.

Only the operations that raise a card (:data:`CARD_RAISING_OPERATIONS`) read this; every
other operation only a person's turn may run still refuses in a continuation. Every
missing, foreign or unreadable piece reads as no request (fail closed).
"""

from __future__ import annotations

from typing import Any, Final

#: Request mark ``guide._resolve_agent_caller`` sets to whether the turn carries a
#: person's request (sent by them, or continuing their card), read where it checked
#: the turn. The card the route raises records it (``raised_on_person_turn``).
REQ_PERSON_REQUEST: Final = "guide_person_request"

#: The admission operations that put a change card in front of the person.
CARD_RAISING_OPERATIONS: Final = frozenset(
    {"cards.propose", "cards.request_server", "cards.request_hook", "member.propose_self"}
)


def _continuation_inject_kinds() -> frozenset[str]:
    """The ``injectKind`` of each gateway turn that continues a person's card."""
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        CARD_RESULT_KIND,
        GATEWAY_PROMPT_INJECT_KINDS,
    )

    return frozenset({GATEWAY_PROMPT_INJECT_KINDS[CARD_RESULT_KIND]})


def _turn_meta(slot: Any) -> dict[str, Any]:
    """The meta of the row that opened *slot*'s running turn, or ``{}``."""
    row = getattr(slot, "_turn_row", None)
    meta = row.get("meta") if isinstance(row, dict) else None
    return meta if isinstance(meta, dict) else {}


#: State attribute: the cards each Bot thread's queued ``[User action]`` lines answer.
_ANSWERED_CARDS: Final = "_mate_answered_cards"

#: State attribute: each Bot thread's card-answer turn, ``{slot_key: (task, card_ids)}``.
_ANSWER_TURNS: Final = "_mate_card_answer_turns"


def _state_dict(state: Any, attr: str) -> dict[str, Any]:
    held = getattr(state, attr, None)
    if not isinstance(held, dict):
        held = {}
        setattr(state, attr, held)
    return held


def queue_answered_card(state: Any, slot_key: str, card_id: Any) -> None:
    """Note that *slot_key*'s queued ``[User action]`` lines answer card *card_id*."""
    if isinstance(card_id, str) and card_id:
        ids = _state_dict(state, _ANSWERED_CARDS).setdefault(slot_key, [])
        if card_id not in ids:
            ids.append(card_id)


def take_answered_cards(state: Any, slot_key: str) -> list[str]:
    """The cards *slot_key*'s ``[User action]`` turn now being started answers."""
    return list(_state_dict(state, _ANSWERED_CARDS).pop(slot_key, None) or [])


def note_card_answer_turn(state: Any, slot: Any, card_ids: list[str]) -> None:
    """Tie *card_ids* to the turn just started in *slot* (``slot.task``), and only it."""
    turns = _state_dict(state, _ANSWER_TURNS)
    task = getattr(slot, "task", None)
    if card_ids and task is not None:
        turns[slot.key] = (task, list(card_ids))
    else:
        turns.pop(slot.key, None)


def _answered_ids(state: Any, slot: Any) -> list[str]:
    """The cards *slot*'s running turn answers when it is its card-answer turn."""
    turns = getattr(state, _ANSWER_TURNS, None)
    if not isinstance(turns, dict):
        return []
    held = turns.get(slot.key)
    if not (isinstance(held, tuple) and len(held) == 2):
        return []
    task = getattr(slot, "task", None)
    if task is None or held[0] is not task:
        turns.pop(slot.key, None)  # a later turn: that one answered no card
        return []
    return [i for i in held[1] if isinstance(i, str)]


def note_other_voice(slot: Any) -> None:
    """Text that is not the person's entered *slot*'s running turn: a peer chat's, a
    loop's, a job's, an app's. From here on the turn continues no card, whichever kind
    of continuation it is. ``chat_delivery.steer_into_running_turn``, which every steer
    passes with its origin known, is the one caller; held on the turn, so it ends with
    it."""
    turn = getattr(slot, "_running_turn", None)
    if turn is not None:
        turn._other_voice_steered = True


def _continued_ids(slot: Any, state: Any = None) -> list[str]:
    """The cards *slot*'s running turn continues: ``[]`` unless it is the gateway's
    continuation (its row's ``injectKind``) or, with *state*, a Bot thread's card-answer
    turn, and no other voice was steered into it."""
    from kiro_crew.dashboard.chat_utils_injected_rows import card_ids_of

    if any(
        getattr(slot, mark, False) is True
        for mark in ("_turn_foreign_steered", "_turn_channel_narrowed", "_turn_channel_origin")
    ) or (getattr(getattr(slot, "_running_turn", None), "_other_voice_steered", False) is True):
        return []
    meta = _turn_meta(slot)
    if meta.get("injectKind") in _continuation_inject_kinds():
        return card_ids_of(meta)
    return _answered_ids(state, slot) if state is not None else []


def _names_a_persons_card(store: Any, slot_key: str, ids: list[str]) -> bool:
    """Whether one of *ids* was raised in *slot_key*, or for a restart card joined from
    it, on a turn that carried a person's request."""
    from kiro_crew.change_card_restart import asked_on_persons_turn
    from kiro_crew.dashboard.change_cards import CardError

    for card_id in ids:
        try:
            rec = store.get(card_id)
        except CardError:
            continue
        if asked_on_persons_turn(rec, slot_key):
            return True
    return False


def continues_a_persons_request(store: Any, slot: Any) -> bool:
    """Whether *slot*'s running turn continues a card a person's request raised in it.

    Synchronous over the loaded *store*.
    """
    return _names_a_persons_card(store, slot.key, _continued_ids(slot))


async def turn_carries_a_persons_request(state: Any, slot: Any) -> bool:
    """Whether *slot*'s running turn is the person's own, or continues their card.

    The turn is read before the store loads, so a turn that starts meanwhile is not
    the one judged.
    """
    if getattr(slot, "_turn_user_sent", False) is True:
        return True
    ids = _continued_ids(slot, state)
    if not ids:
        return False  # no card to read, so no store to load
    slot_key = slot.key
    from kiro_crew.dashboard.change_cards import card_store_for

    store = card_store_for(state)
    await store.warm()
    return _names_a_persons_card(store, slot_key, ids)
