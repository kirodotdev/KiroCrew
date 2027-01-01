"""The checks a goal or milestones card repeats under the goal writer's lock.

A card's first check (:func:`handlers.change_cards._run_card_step`) runs before the
step is saved and announced, so an owner edit can land after it. The route's own
``expected`` compares the scrubbed text a page shows, and passes an edit of only a
hidden part. :func:`check` compares the raw record, right before the write:

* an Apply writes only over what the card's preview read;
* an Undo writes only over what the card left (either is refused as the route's own
  compare refuses, ``changed_meanwhile``);
* the Undo of a goal the card added deletes that goal, which would take it off every
  milestone linked to it since. The card has no record of those links, so the Undo is
  refused while there is one (:data:`GOAL_HAS_MILESTONES`); the Goals tab removes the
  goal and keeps the links for its own Undo.

What an Undo compares with is read right after the card's own write, under the same
lock (:func:`left_state`), so an owner edit saved since is never taken for the card's.

The functions here that read the goal record read files: call them off the event loop.
"""

from __future__ import annotations

import logging
from typing import Any

from aiohttp import web

from kiro_crew import change_card_catalog as catalog
from kiro_crew import member_goals

logger = logging.getLogger(__name__)

#: Request attribute an admitted goal or milestones card step sets: ``(op, card)``.
#: Set ONLY on the owner-authed card step; a Goals-page edit never carries it.
REQ_CARD_GOAL_GUARD = "card_goal_guard"
#: Request attribute a goal route sets to :func:`left_state` after an armed Apply's
#: write. It is raw: kept in the card's private ``after``, never in a response.
REQ_CARD_LEFT = "card_goal_left"
#: The refusal of an added goal's Undo while a milestone serves the goal.
GOAL_HAS_MILESTONES = "goal_has_milestones"
GOAL_HAS_MILESTONES_MESSAGE = (
    "Undo was refused because a milestone is linked to this goal. "
    "To remove the goal, open this Bot's profile and use its Goals tab."
)
_GOAL_KINDS = frozenset({catalog.KIND_CREWMATE_GOAL, catalog.KIND_CREWMATE_KEY_RESULTS})


def arm(request: web.Request, rec: dict[str, Any], op: str) -> None:
    """Have the goal route this step runs :func:`check` card *rec* under its lock."""
    if rec["kind"] in _GOAL_KINDS:
        request[REQ_CARD_GOAL_GUARD] = (op, rec)


def check(request: web.Request, slug: str, member: str) -> None:
    """Raise :class:`member_goals.GoalError` when the armed card's step must not write.

    Run under the goal writer's lock, right before the write. A write no card armed
    passes.
    """
    armed = request.get(REQ_CARD_GOAL_GUARD)
    if armed is None:
        return
    op, card = armed
    if op == catalog.OP_APPLY:
        refuse_changed_since_preview(card, member)
        return
    _refuse_changed_since_apply(card, member)
    refused = undo_refusal(card, slug, member)
    if refused is not None:
        raise refused


def keep_left(request: web.Request, member: str) -> None:
    """Keep what the armed card's Apply just left on *request* (:data:`REQ_CARD_LEFT`).

    Run under the goal writer's lock, right after the write. Unreadable then, nothing is
    kept: the read after the card's last step gives the owner their Undo.
    """
    armed = request.get(REQ_CARD_GOAL_GUARD)
    if armed is not None and armed[0] == catalog.OP_APPLY:
        left = left_state(armed[1], member)
        if left:
            request[REQ_CARD_LEFT] = left


def left_state(card: dict[str, Any], member: str) -> dict[str, Any]:
    """What card *card*'s write left; ``{}`` when unreadable.

    Run under the goal writer's lock, right after the write. The card's Undo compares
    against it, so it is the record this write made, never a later owner edit
    (``handlers.change_cards.read_after`` reads the same state).
    """
    from kiro_crew.dashboard import change_cards as cards

    try:
        return cards._goal_state(member, card["kind"])
    except Exception:
        logger.debug("post-apply read failed for card %s", card["id"], exc_info=True)
        return {}


def undo_baseline(card: dict[str, Any], now: Any) -> Any:
    """What the Undo of *card* compares with, *now* being the state after its last step.

    The goal write's own :func:`left_state`, kept in the card's ``after`` since that step.
    A goal card has a step after it and restores only its goal's text, so only that text
    is taken from there. *now* for another kind, or a card stored without one.
    """
    left = card.get("after")
    if card["kind"] not in _GOAL_KINDS or not isinstance(left, dict):
        return now
    if card["kind"] == catalog.KIND_CREWMATE_KEY_RESULTS:
        return left
    gid = card["params"].get("goal_id") or card["evidence"][0].get("goal_id")
    text = _goal_text(left, gid)
    if text is None:
        return {}
    goals = [{**g, "text": text} if g["id"] == gid else g for g in now.get("goals") or []]
    return {**now, "goals": goals}


def _state_now(card: dict[str, Any], member: str) -> dict[str, Any]:
    from kiro_crew.dashboard import change_cards as cards

    try:
        return cards._goal_state(member, card["kind"])
    except catalog.CardCatalogError as exc:
        # Unreadable now: nothing is written.
        raise member_goals.GoalError(exc.code, "the goals cannot be read now") from None


def refuse_changed_since_preview(
    card: dict[str, Any], member: str, *, code: str = "changed_meanwhile"
) -> None:
    """Refuse the write when the goal record reads other than the card's preview."""
    from kiro_crew.dashboard.handlers import change_cards as card_routes

    if not card_routes.unchanged_since_preview(card, _state_now(card, member)):
        raise member_goals.GoalError(code, "the goals were changed since this was shown")


def _refuse_changed_since_apply(card: dict[str, Any], member: str) -> None:
    """Refuse the Undo when what the card wrote was edited since, a hidden part included."""
    from kiro_crew.dashboard import change_cards as cards

    now, after = _state_now(card, member), card.get("after") or {}
    if card["kind"] == catalog.KIND_CREWMATE_GOAL:
        # Only the goal this Undo writes: a card that also turned the Heartbeat on undoes
        # in two steps, and another goal changed between them is no conflict.
        gid = undone_goal_id(card)
        same = gid is not None and _goal_text(now, gid) == _goal_text(after, gid) is not None
    else:
        same = not cards.undo_snapshot_changed(card["kind"], now, after)
    if not same:
        raise member_goals.GoalError(
            "changed_meanwhile", "the goals were changed after the card was applied"
        )


def linked_goal(card: dict[str, Any]) -> member_goals.GoalError | None:
    """:func:`undo_refusal` before the Undo's first step; an unreadable record is left
    to the goal route, which refuses it."""
    slug = (card.get("before") or {}).get("slug")
    if card["kind"] != catalog.KIND_CREWMATE_GOAL or not slug:
        return None
    try:
        return undo_refusal(card, slug, card["params"]["member"])
    except member_goals.GoalsUnreadable:
        return None


def undone_goal_id(card: dict[str, Any]) -> str | None:
    """The goal a goal card's Undo writes: the one step of its plan with a goal names it."""
    for undo_step in (card.get("plan") or {}).get("undo") or []:
        body = undo_step.get("body")
        gid = body.get("goal_id") if isinstance(body, dict) else None
        if isinstance(gid, str):
            return gid
    return None


def undo_is_over(card: dict[str, Any], op: str, answer: Any) -> bool:
    """Whether the Undo step of goal card *card* answered *answer* left nothing to undo.

    Removing the last goal turned the Heartbeat off with it. A Heartbeat on after that is
    one the owner turned on since, so the Undo's own Heartbeat step must not run.
    """
    return (
        op == catalog.OP_UNDO
        and card["kind"] == catalog.KIND_CREWMATE_GOAL
        and isinstance(answer, dict)
        and answer.get("goals") == []
    )


def _goal_text(state: dict[str, Any], gid: str) -> str | None:
    for goal in state.get("goals") or []:
        if goal.get("id") == gid:
            return goal.get("text")
    return None


def undo_refusal(card: dict[str, Any], slug: str, member: str) -> member_goals.GoalError | None:
    """Why the Undo of a goal card *card* may not delete the goal it added, or ``None``.

    The milestone held for its own Undo counts: it would come back without the goal.
    """
    if card["kind"] != catalog.KIND_CREWMATE_GOAL or card["params"].get("goal_id"):
        return None
    gid = undone_goal_id(card)
    rec = member_goals.read_goals(slug, member)
    if any(gid in kr.get("goal_ids", []) for kr in member_goals._key_results_with_held(rec)):
        return member_goals.GoalError(GOAL_HAS_MILESTONES, GOAL_HAS_MILESTONES_MESSAGE)
    return None
