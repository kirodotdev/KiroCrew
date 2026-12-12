"""The Shared Crew gates a ``POST /api/chat`` send passes: the typing lease
(``_composer_locked_answer``), the send race (``_settle_send_race``) and the commit of
a claim the send won (``_committed_if_accepted``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import effective_session_key, normalize_send_id


def _send_id_of(user_meta: dict | None) -> str:
    return (normalize_send_id(user_meta.get("sendId")) or "") if user_meta else ""


def _committed_if_accepted(request: web.Request, resp: Any, user_meta: dict | None) -> Any:
    """Record the claimed send when *resp* accepted it; a refusal gives the claim back."""
    from kiro_crew.shared_crew import send_race

    if getattr(resp, "status", 500) < 400:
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
