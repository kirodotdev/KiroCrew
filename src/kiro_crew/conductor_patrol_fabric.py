"""The default patrol's runtime-fabric part, loaded only with the switch on.

:mod:`kiro_crew.conductor_patrol` keeps main's texts and main's fire-time set; its two
seams (``_shipped_patrol_messages`` and ``fire_text``) import this module only with
``edition_locks.runtime_fabric_on()`` true.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import conductor_patrol, fabric_texts

#: The texts earlier on runs armed a default patrol with, before today's on text.
_EARLIER_ON_RUN_MESSAGES: frozenset[str] = frozenset(
    {
        # what an on run armed before the check-item rule
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, or with summary=true "
        "past about 30 items or once a compact read comes back truncated, unless "
        "this wake names an item whose status is done. For done items call the "
        "accept_eval tool with no arguments: it reads each done item's bar from your "
        "ledger and returns the worker's report beside each verdict. Settle a pass "
        "with one write, work_ledger_record action=close state=accepted "
        "verdict=pass; record any other answer with work_ledger_record "
        "action=verdict. With more than a few done items, call accept_eval with "
        "settle=true instead, but not for a done that finished a step while its own "
        "acceptance is a later step: settle records that as a fail, so check it with "
        "item_id. A done whose report says it finished a step and whose own "
        "acceptance is a later step is not a failed attempt: do not count it in "
        "fails or reject it; send it the next step with session_send with steer: "
        "true. When you close an item, check that the plan still holds, read the "
        "whole board with work_ledger_read, and open the plan's next independent "
        "line in this turn; when the board shows the plan is wrong, rewrite the plan "
        "first. Answer question and blocked items with session_send with steer: "
        "true. An item whose reason is approval waits on a person, and so does one "
        "whose reason is needs_human unless your own rules let you decide it. Do not "
        "answer such an item yourself: load and call work_ask_record for it, then "
        "put the question to the user in your reply, not with ask_question, which "
        "would block this turn. Ignore progress. This loop has no cycle cap; its one "
        "bound is the runaway backstop: 7 days with no ledger activity. When you "
        "close the last item, send the user one final report (what landed, what is "
        "left, links) in that turn: once every item is closed and your turn is over, "
        "the gateway ends this loop, so open the next item in that same turn to keep "
        "it. If the user says stop while items are open, send that report, then, in "
        "a later step, call autonudge_stop.",
        # what an on run armed before the item-close plan check
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, or with summary=true past "
        "about 30 items or once a compact read comes back truncated, unless this wake "
        "names an item whose status is done. For done items call the accept_eval tool "
        "with no arguments: it reads each done item's bar from your ledger and returns "
        "the worker's report beside each verdict. Settle a pass with one write, "
        "work_ledger_record action=close state=accepted verdict=pass; record any other "
        "answer with work_ledger_record action=verdict. With more than a few done items, "
        "call accept_eval with settle=true instead, but not for a done that finished a "
        "step while its own acceptance is a later step: settle records that as a fail, so"
        " check it with item_id. A done whose report says it finished a step and whose "
        "own acceptance is a later step is not a failed attempt: do not count it in fails"
        " or reject it; send it the next step with session_send with steer: true. Answer "
        "question and blocked items with session_send with steer: true. An item whose "
        "reason is approval waits on a person, and so does one whose reason is "
        "needs_human unless your own rules let you decide it. Do not answer such an item "
        "yourself: load and call work_ask_record for it, then put the question to the "
        "user in your reply, not with ask_question, which would block this turn. Ignore "
        "progress. This loop has no cycle cap; its one bound is the runaway backstop: 7 "
        "days with no ledger activity. When you close the last item, send the user one "
        "final report (what landed, what is left, links) in that turn: once every item is"
        " closed and your turn is over, the gateway ends this loop, so open the next item"
        " in that same turn to keep it. If the user says stop while items are open, send "
        "that report, then, in a later step, call autonudge_stop.",
        # what an on run armed with the 7-day backstop wording
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, or with summary=true "
        "past about 30 items or once a compact read comes back truncated, unless this "
        "wake names an item whose status is done. For done items call the accept_eval "
        "tool with no arguments: it reads each done item's bar from your ledger and "
        "returns the worker's report beside each verdict. Settle a pass with one write, "
        "work_ledger_record action=close state=accepted verdict=pass; record any other "
        "answer with work_ledger_record action=verdict. With more than a few done "
        "items, call accept_eval with settle=true instead, but not for a done that "
        "finished a step while its own acceptance is a later step: settle records that "
        "as a fail, so check it with item_id. A done whose report says it finished a "
        "step and whose own acceptance is a later step is not a failed attempt: do not "
        "count it in fails or reject it; send it the next step with session_send with "
        "steer: true. Answer question and blocked items with session_send with steer: "
        "true. An item whose reason is approval waits on a person, and so does one "
        "whose reason is needs_human unless your own rules let you decide it. Do not "
        "answer such an item yourself: load and call work_ask_record for it, then put "
        "the question to the user in your reply, not with ask_question, which would "
        "block this turn. Ignore progress. This loop has no cycle cap; its one bound is "
        "the 7-day runaway backstop. When you close the last item, send the user one "
        "final report (what landed, what is left, links) in that turn: once every item "
        "is closed and your turn is over, the gateway ends this loop, so open the next "
        "item in that same turn to keep it. If the user says stop while items are open, "
        "send that report, then, in a later step, call autonudge_stop.",
    }
)


def on_text() -> str:
    """The text an on run arms a default patrol with now, read at call time."""
    return fabric_texts.text("patrol_message", conductor_patrol.PATROL_MESSAGE)


def on_run_messages() -> frozenset[str]:
    """Every text an on run has armed a default patrol with, today's included."""
    return _EARLIER_ON_RUN_MESSAGES | {on_text()}


def fire_text_on(loop: Any) -> str:
    """A loop that is still the fixed default patrol fires today's on text, whichever
    run armed it; any other message is the conductor's own and is sent as written.
    The stored row is never rewritten."""
    if conductor_patrol.is_fixed_patrol_payload(loop):
        return on_text()
    return loop.message
