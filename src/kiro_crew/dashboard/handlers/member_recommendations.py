"""HTTP routes for a Bot's recommendations (:mod:`kiro_crew.member_recommendations`).

Two halves, split the way :mod:`handlers.member_goals` is, and both answer 404
``recommendations_preview_off`` while the ``bot_recommendations`` Feature Preview
is off:

* The **owner half** is the Recommendations tab of the Bot's profile, under the
  goals routes' own gate (:func:`handlers.member_goals._owner_member`): the owner
  and, on a Shared Crew, an admitted teammate read and answer (a teammate has the
  owner's rights, and this is neither a security setting nor destructive), and an
  App credential is refused. Each answer records who pressed it.

  - ``GET /api/members/{slug}/recommendations?member=`` -- the list, newest
    first, with whether the Bot's Heartbeat is on.
  - ``POST /api/members/{slug}/recommendations/{rec_id}`` -- ``{member, action,
    reason?, note?, session?}``: Accept, Later, Dismiss (with a reason), Helped,
    Did not help, or Reopen (the Accept's message could not be sent). Accept
    only records the answer: the tab then sends the prompt through the Bot's
    chat's ordinary send path, as the owner's own message, so the work runs
    under the chat's existing approval settings.

* The **agent half** is MCP-only under the strict ``/api/member/self`` prefix,
  behind ``recommendation_propose`` on ``kirocrew-mate``. The Bot acted on is the
  one whose pinned thread the verified caller's slot is. It is admitted only
  while that Bot's Heartbeat is on and one of its wakes has an open ask
  (:func:`kiro_crew.member_recommendations.open_ask`), so recommendations have
  no trigger of their own.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew import member_goals
from kiro_crew import member_recommendations as store
from kiro_crew.config.loader import KiroCrewConfig

logger = logging.getLogger(__name__)

#: Agent-half operation name, as audited. Not in ``guide._USER_TURN_OPERATIONS``:
#: the Heartbeat's wake is not a turn the user sent.
OP_PROPOSE = "member.recommendation_propose"
OP_READ = "members.recommendations.read"
OP_WRITE = "members.recommendations.write"

CODE_PREVIEW_OFF = "recommendations_preview_off"

_ERROR_STATUS = {
    "not_found": 404,
    "changed_meanwhile": 409,
    "no_ask": 409,
    "ask_already_used": 409,
    "heartbeat_off": 409,
}


def _deny(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _refusal(exc: store.RecommendationError) -> web.Response:
    return _deny(_ERROR_STATUS.get(exc.code, 400), exc.code, str(exc))


def _preview_on(cfg: Any = None) -> bool:
    from kiro_crew.edition_locks import preview_on

    return preview_on(store.PREVIEW, cfg)


def _preview_off() -> web.Response:
    return _deny(404, CODE_PREVIEW_OFF, "Bot recommendations are off (Feature Preview)")


def _heartbeat_on(rec: dict[str, Any]) -> bool:
    return bool((rec.get("schedules") or {}).get(member_goals.CADENCE_HEARTBEAT))


async def _heartbeat_running(request: web.Request, slug: str, rec: dict[str, Any]) -> bool:
    """The switch AND its schedule live, as the Goals view reads it: a Heartbeat job
    paused or removed outside the tab reads as off."""
    from kiro_crew.dashboard.handlers.member_goals import _scheduled_cadences

    if not _heartbeat_on(rec):
        return False
    return member_goals.CADENCE_HEARTBEAT in await _scheduled_cadences(request, slug)


def _read_goals(slug: str, member: str) -> dict[str, Any]:
    """The goal record; ``GoalsUnreadable`` propagates, so an unreadable record is a
    read failure, never a Heartbeat that reads off."""
    return member_goals.read_goals(slug, member)


def _unreadable() -> web.Response:
    return _deny(500, "recommendations_unreadable", "the recommendations cannot be read")


# ── owner half ──


async def api_member_recommendations_get(request: web.Request) -> web.Response:
    """GET /api/members/{slug}/recommendations?member= — the Bot's list."""
    from kiro_crew.dashboard.handlers.member_goals import _owner_member

    if not await asyncio.to_thread(_preview_on):
        return _preview_off()
    who = await _owner_member(request, OP_READ, request.query.get("member", ""), write=False)
    if isinstance(who, web.Response):
        return who
    slug, member, _cfg = who

    try:
        view = await asyncio.to_thread(store.read, slug, member)
    except OSError:
        logger.warning("recommendations of %r could not be read", slug, exc_info=True)
        return _unreadable()
    try:
        goals = await asyncio.to_thread(_read_goals, slug, member)
    except member_goals.GoalsUnreadable:
        return _deny(500, "goals_unreadable", "this Bot's goal record cannot be read")
    heartbeat = await _heartbeat_running(request, slug, goals)
    return web.json_response(
        {"ok": True, "slug": slug, "member": member, "heartbeat": heartbeat, **view}
    )


async def api_member_recommendation_act(request: web.Request) -> web.Response:
    """POST /api/members/{slug}/recommendations/{rec_id} — the owner answers one."""
    from kiro_crew.dashboard.handlers.member_goals import _body, _owner_member
    from kiro_crew.shared_crew.teammate_access import is_shared_crew_teammate

    if not await asyncio.to_thread(_preview_on):
        return _preview_off()
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    who = await _owner_member(request, OP_WRITE, body.get("member"), write=False)
    if isinstance(who, web.Response):
        return who
    slug, member, _cfg = who
    teammate = is_shared_crew_teammate(request)
    try:
        saved = await asyncio.to_thread(
            lambda: store.act(
                slug,
                member,
                request.match_info["rec_id"],
                body.get("action"),
                by="teammate" if teammate else "owner",
                reason=body.get("reason"),
                note=body.get("note"),
                linked_session=body.get("session"),
            )
        )
    except store.RecommendationError as exc:
        return _refusal(exc)
    except store.RecommendationsUnreadable:
        return _unreadable()
    except OSError:
        logger.warning("recommendation answer of %r could not be saved", slug, exc_info=True)
        return _deny(500, "recommendation_save_failed", "the answer could not be saved")
    return web.json_response({"ok": True, "record": saved})


# ── agent half ──


async def _notify_kept(
    request: web.Request, sk: str, slug: str, member: str, label: str, kept: list
) -> None:
    """One bell per ask that kept at least one, grouped per Bot. Best effort."""
    from urllib.parse import quote

    from kiro_crew.notifications.bus import NotificationPayload

    bus = getattr(request.app.get("state"), "notification_bus", None)
    if bus is None or not kept:
        return
    count = len(kept)
    try:
        bus.push(
            NotificationPayload(
                source="system",
                channel="system.agent",
                kind="agent",
                title=(f"{label}: {count} new recommendation" + ("" if count == 1 else "s"))[:200],
                i18n={"id": "bot_recommendations", "params": {"name": label, "count": count}},
                body=store.kept_summary(kept),
                url=f"/members?member={quote(member, safe='')}",
                group_key=f"recommendations:{member}"[:200],
                # The Bot and its verified session, so its chat's mute and its
                # notification rule apply.
                member={"slug": slug, "name": member},
                publisher_session=sk,
            )
        )
    except Exception:
        logger.warning("recommendation notification failed for %r", member, exc_info=True)


async def api_member_self_recommendation_propose(request: web.Request) -> web.Response:
    """POST /api/member/self/recommendations/propose — ``{candidates}`` from one wake."""
    from kiro_crew import recommendation_evidence
    from kiro_crew.dashboard.handlers.guide import _audit
    from kiro_crew.dashboard.handlers.member_goals import _agent_body, _agent_member, _label

    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    if not _preview_on(cfg):
        return _preview_off()
    who = await _agent_member(request, OP_PROPOSE)
    if isinstance(who, web.Response):
        return who
    sk, slug, member = who
    body = await _agent_body(request)
    binding_slot = await asyncio.to_thread(_thread_slot, slug)
    try:
        goals = await asyncio.to_thread(_read_goals, slug, member)
    except member_goals.GoalsUnreadable:
        return _deny(500, "goals_unreadable", "this Bot's goal record cannot be read")
    if not await _heartbeat_running(request, slug, goals):
        _audit(sk, OP_PROPOSE, "denied", "heartbeat_off")
        return _deny(409, "heartbeat_off", "only a Bot whose Heartbeat is on makes recommendations")

    def _propose() -> dict[str, Any]:
        resolve = recommendation_evidence.for_bot(slug, member, binding_slot)
        return store.propose(slug, member, body.get("candidates"), resolve)

    try:
        result = await asyncio.to_thread(_propose)
    except store.RecommendationError as exc:
        _audit(sk, OP_PROPOSE, "denied", exc.code)
        return _refusal(exc)
    except store.RecommendationsUnreadable:
        return _unreadable()
    except OSError:
        logger.warning("recommendations of %r could not be saved", slug, exc_info=True)
        return _deny(500, "recommendation_save_failed", "the recommendations could not be saved")
    await _notify_kept(request, sk, slug, member, _label(cfg, member), result["kept"])
    _audit(sk, OP_PROPOSE, "ok", f"kept:{len(result['kept'])}")
    return web.json_response(
        {
            "ok": True,
            "kept": [{"id": r["id"], "title": r["title"]} for r in result["kept"]],
            "merged": result["merged"],
            "dropped": result["dropped"],
            "results": result["results"],
        }
    )


def _thread_slot(slug: str) -> str:
    from kiro_crew import members as members_mod

    binding = members_mod.read_dm_binding(slug) or {}
    slot = binding.get("slot_key")
    return slot if isinstance(slot, str) else ""
