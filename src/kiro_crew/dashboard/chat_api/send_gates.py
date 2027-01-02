"""The gates a ``POST /api/chat`` send passes: whether the wait it answers is still open
(``_wait_over_refusal``, ``steered_answer``, ``retire_answered_card``), and Shared Crew's typing lease (``_composer_locked_answer``),
send race (``_settle_send_race``) and commit of a claim the send won
(``_committed_if_accepted``), and the harness slash command a send opens with
(``_send_harness_command``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    import time

    from kiro_crew.dashboard.chat_handlers import (
        DashboardState,
        KiroCrewConfig,
        _ChatSlot,
        _forwards_harness_command,
        effective_session_key,
        is_claude_code,
        normalize_send_id,
    )


def _send_id_of(user_meta: dict | None) -> str:
    return (normalize_send_id(user_meta.get("sendId")) or "") if user_meta else ""


def _wait_over_refusal(slot: Any, answers: object) -> web.Response | None:
    """409 ``wait_over`` for an answer to a wait *slot* is not in, else ``None``.

    An answer given on a card outside the chat (the bell) names the wait that card shows
    in *answers*: the ``options_ts`` of the reply that offers the
    choice, or a question card's ``card_id``. Answered in another window first, it would
    otherwise reach whatever the chat asks next. A choice is open while the slot list offers
    it: not in a chat with a queued message, which may be the answer, nor in one with a turn
    running, such as the regeneration of the very reply that offers it, nor in one whose
    last turn was interrupted, such as by that regeneration failing, nor once the reply
    is too old to count as waiting. A question card is
    open until it is retired (:func:`retire_answered_card`), and not while another answer to
    it is being steered (:func:`steered_answer`). A send that names no wait is not compared.
    A chat that is not open (*slot* is ``None``, or closing) waits for nothing.
    """
    if answers is None:
        return None
    from kiro_crew.dashboard.slot_projection import options_ending_is_stale, summary_rows
    from kiro_crew.dashboard.state import is_turn_interrupted, live_choice

    is_open = slot is not None and getattr(slot, "is_closing", False) is not True
    named = answers if isinstance(answers, str) and is_open else ""
    if named and named not in getattr(slot, "_native_steer_in_flight", ()):
        card = (getattr(slot, "_question_pending", None) or {}).get(named)
        if isinstance(card, dict) and not card.get("blocking"):
            return None
        if (
            not slot.queue_depth
            and not (slot.turn_running or slot.linked_turn_running)
            and named == live_choice(slot)
            and not is_turn_interrupted(summary_rows(slot))
            and not options_ending_is_stale(named, time.time())
        ):
            return None
    return web.json_response(
        {"error": "This question is no longer waiting for an answer.", "code": "wait_over"},
        status=409,
    )


async def late_wait_over_refusal(
    slot: Any, answers: str | None, admission: Any
) -> web.Response | None:
    """:func:`_wait_over_refusal` asked again once *admission* was waited for: the wait may
    have ended meanwhile, and its parked work is then cancelled."""
    refusal = _wait_over_refusal(slot, answers)
    if refusal is not None:
        from kiro_crew.shared_crew.admission_entry import cancel_parked

        await cancel_parked(admission)
    return refusal


async def steered_answer(slot: Any, answers: str | None, steering: Awaitable[str]) -> str:
    """The outcome of *steering*, with the question card *answers* names held for it.

    The card is retired only once the steer landed, so without the hold an answer given in
    an embedded chat (``/question/steer``, which takes the same claim) would reach the turn
    as well. The caller asks :func:`_wait_over_refusal` with no await in between.
    """
    from kiro_crew.dashboard.handlers.slot_question import (
        _release_native_steer,
        _reserve_native_steer,
    )

    held = bool(answers) and _reserve_native_steer(slot, str(answers))
    try:
        return await steering
    finally:
        if held:
            _release_native_steer(slot, str(answers))


def retire_answered_card(state: Any, slot: Any, answers: str | None) -> None:
    """Retire the question card *answers* names, its answer now steered or queued.

    Neither is a row yet, and it is a row of the person's that ends the wait otherwise. The
    window that answered dismisses the card too, but it may be gone by then; taking a queued
    answer back hands its text to the composer, and the card stays retired either way.
    """
    if answers:
        state.clear_question_pending(slot.key, blocking=False, card_id=answers)


def _committed_if_accepted(
    request: web.Request,
    resp: Any,
    user_meta: dict | None,
    *,
    answered: tuple[Any, Any, str | None],
) -> Any:
    """Record the claimed send when *resp* accepted it; a refusal gives the claim back.
    *answered*: the arguments of :func:`retire_answered_card`, for a send it accepted."""
    from kiro_crew.shared_crew import send_race

    if getattr(resp, "status", 500) < 400:
        retire_answered_card(*answered)
        send_race.commit_request(request, message_id=_send_id_of(user_meta))
    return resp


def _composer_locked_answer(
    request: web.Request, state: Any, slot: Any, steer: object
) -> web.StreamResponse | None:
    """409 ``composer_locked`` when someone else holds the session's typing lease.

    Only a dashboard user's send is held: an app or automation send has no
    composer and no lease. A steer into a running turn passes, so a locked
    collaborator can still steer or stop the turn that is running.
    """
    if not request.get("is_dashboard_user", False):
        return None
    if steer and getattr(slot, "turn_running", False):
        return None
    from kiro_crew.shared_crew import typing_lease
    from kiro_crew.shared_crew.identity import actor_of

    body = typing_lease.refuse_if_locked(state, slot.key, actor_of(request).principal)
    if body is None:
        return None
    return web.json_response(
        {
            "error": body["error"],
            "code": body["code"],
            "session_key": body["session_key"],
            "holder": body["holder"],
            "lease": body["lease"],
        },
        status=409,
    )


async def _settle_send_race(
    request: web.Request, state: Any, slot: Any, body: dict, message: str
) -> web.StreamResponse | None:
    """Claim the session's next send revision for this send, or answer it.

    None means the claim is granted and stored on the request: the branch that
    records the send commits it, and the claim is given back when the request's
    handler task ends without recording it (``send_race.Claim.owner``). A
    lost race answers 409 ``send_race`` naming the winner (``send_pending`` with
    no winner past the settle wait); a retry of a send this principal already
    won with answers that send and accepts nothing.
    """
    from kiro_crew.shared_crew import admission_entry, send_race
    from kiro_crew.shared_crew.identity import actor_of

    try:
        base = send_race.base_revision_of(body.get("base_revision"))
    except send_race.BaseRevisionError as exc:
        return web.json_response({"error": str(exc), "code": "invalid_base_revision"}, status=400)
    registry = send_race.send_race_for(state)
    result = await registry.claim(
        slot.key,
        principal=actor_of(request).principal,
        base_revision=base,
        idempotency_key=admission_entry.explicit_idempotency_key(request),
    )
    if isinstance(result, send_race.Conflict):
        lost = send_race.conflict_body(result, session_key=slot.key)
        return web.json_response(
            {
                "error": lost["error"],
                "code": lost["code"],
                "session_key": lost["session_key"],
                "current_revision": lost["current_revision"],
                "winner": lost["winner"],
            },
            status=409,
        )
    if isinstance(result, send_race.Replay):
        recorded = await admission_entry.chat_replay(
            request, session_key=effective_session_key(slot), slot_key=slot.key, message=message
        )
        if recorded is not None:
            return admission_entry.chat_replay_response(recorded, slot_key=slot.key)
        return web.json_response(send_race.replay_body(result, slot_key=slot.key))
    request[send_race.CLAIM_REQUEST_KEY] = result.claim
    return None


async def _send_harness_command(message: str, state: DashboardState, slot: _ChatSlot) -> str:
    """The harness slash command *message* opens with, or ``""`` for plain text.

    The same predicate the runner forwards on (``_forwards_harness_command``), so
    what this refuses is exactly what would reach the harness as a command. The
    config is read only for a first word that starts with ``/``.
    """
    first_word = message.split()[0] if message.strip() else ""
    if not first_word.startswith("/"):
        return ""
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    cc_provider = is_claude_code(cfg.agent.provider)
    forwarded = await _forwards_harness_command(
        state, effective_session_key(slot), first_word, cc_provider=cc_provider, message=message
    )
    return first_word if forwarded else ""
