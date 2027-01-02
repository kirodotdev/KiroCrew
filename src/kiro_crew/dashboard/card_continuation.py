"""After a person answers a change card, the chat that asked for it goes on by itself.

``learn-cron-dashboard.md``, "A card's outcome continues the asking chat". A card
press starts no turn, so the agent that asked heard the outcome only with the
person's next message (``[CHANGE CARD RESULTS]``). Now the outcome starts one turn
in that chat (:data:`PROMPT`) once it is idle, and the block reaches the model there.

* **A Bot's own thread** keeps its ``[User action]`` note
  (:func:`mate_user_actions.note_card`), exactly as before.
* **A Decline starts nothing**: the person is there, and it reaches their next turn.
* **An applied restart card starts nothing here**: the gateway restarts, and the
  asking chats and Bot threads go on after it, or once its restart refused
  (``pending_restart``), each with one turn: a refusal met while the press saved the card
  is settled once, and the press queues no ``[User action]`` turn of its own. Any other
  outcome of it continues each chat that asked, each with what it has not heard.
* **One turn for what is unheard.** The wait is ``gateway_wake``'s: never into a
  running turn, once for every card answered meanwhile, and nothing when a turn
  started first and took the results. An Undo that failed, or an Apply that failed as
  it did before, leaves the block nothing new, so it starts nothing either.
* **Not after a Stop.** A Stop in the chat or its linked channel after the outcome,
  a spent usage limit, a closed chat and a stopping gateway start nothing; the
  result waits for the next turn.
* **The gateway's turn**: an ``inject`` row (``injectKind: card_result``), no
  person's authority, and the chat's own Trust or YOLO, like every turn the gateway
  starts.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from kiro_crew.change_card_restart import KIND_RESTART_GATEWAY, shown_in
from kiro_crew.dashboard import gateway_wake, mate_user_actions, pending_restart

logger = logging.getLogger(__name__)

#: The turn's words: the outcome itself is in the turn's ``[CHANGE CARD RESULTS]`` block.
PROMPT = (
    "[Change card result] A change card in this chat was answered. Its outcome is in "
    "[CHANGE CARD RESULTS]. If it applied, use or check what changed and finish the "
    "request. If it failed, undo or fix what you started and tell the user why in one "
    "sentence."
)

#: Outcomes the person's answer settles that start the chat's turn.
_CONTINUING = mate_user_actions.CARD_OUTCOMES - {mate_user_actions.CARD_DECLINED}


def after_outcome(
    state: Any, card: Mapping[str, Any], outcome: str | None, *, own_wake: bool = False
) -> None:
    """Continue the chat that raised *card* now that *outcome* settled it. Never raises.

    A restart card is each asking chat's too (``shown_in``): every one of them goes on.
    *own_wake* is set when the step's route already woke that chat (a goal, page offer
    or capabilities apply), so its apply adds no second turn.
    """
    if card.get("kind") == KIND_RESTART_GATEWAY and outcome == mate_user_actions.CARD_APPLIED:
        # The restart's own result goes on in every asking chat and Bot thread, after it
        # or once it refused (``pending_restart``): a turn of this press's own would be a
        # second turn for one press, or one the restart cuts.
        pending_restart.after_press(state, card)
        return
    owner = card.get("slot_key")
    for slot_key in sorted(shown_in(card)):
        _after_outcome_in(
            state, card if slot_key == owner else {**card, "slot_key": slot_key}, outcome, own_wake
        )


def after_leaving(state: Any, card: Mapping[str, Any], slot_key: str) -> None:
    """Continue *slot_key*, whose Decline took its own lines off the joined restart
    *card*: its agent hears that Decline, as on any card. Never raises."""
    _after_outcome_in(state, {**card, "slot_key": slot_key}, mate_user_actions.CARD_DECLINED, False)


def _after_outcome_in(
    state: Any, card: Mapping[str, Any], outcome: str | None, own_wake: bool
) -> None:
    try:
        from kiro_crew.dashboard.mate_thread_wakes import is_crewmate_thread

        slot = state.get_slot(card.get("slot_key"))
        if slot is None:
            return
        if is_crewmate_thread(slot):
            mate_user_actions.note_card(state, card, outcome, own_wake=own_wake)
            return
        if outcome not in _CONTINUING:
            return
        if own_wake and outcome in (mate_user_actions.CARD_APPLIED, mate_user_actions.CARD_PARTIAL):
            return
        _schedule(state, slot)
    except Exception:
        logger.debug("card %s outcome continued nothing", card.get("id"), exc_info=True)


def _schedule(state: Any, slot: Any) -> None:
    from kiro_crew.dashboard.change_cards import card_store_for
    from kiro_crew.dashboard.chat_utils_injected_rows import CARD_RESULT_KIND

    gateway_wake.turn_when_idle(
        state,
        slot,
        kind=CARD_RESULT_KIND,
        still_needed=lambda: bool(card_store_for(state).unheard_ids(slot.key)),
        start=lambda: _start(state, slot),
    )


def _start(state: Any, slot: Any) -> None:
    from kiro_crew.dashboard.change_cards import card_store_for
    from kiro_crew.dashboard.chat_utils_injected_rows import CARD_IDS_META_KEY, CARD_RESULT_KIND

    # The turn's row names the cards it continues, so admission can tell whether a
    # person asked for them and let the turn raise the next card (``guide_turn_origin``).
    ids = card_store_for(state).unheard_ids(slot.key)
    gateway_wake.start_turn(
        state, slot, PROMPT, CARD_RESULT_KIND, extra_meta={CARD_IDS_META_KEY: ids}
    )
    logger.info("change card answered: turn started on %s", slot.key)
