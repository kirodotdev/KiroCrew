"""``POST /api/agent-ask/watch``: one long-poll over many parked agent asks.

A shared MCP backend parks every ``ask_question`` call (and every browser card
wait) on one step pool. Polling each card with its own ``ASK_WAIT_SLICE_SECS``
request makes the gap between two polls of one card grow with the number parked:
8 pool threads, 5 s a slice, so 1000 parked cards are polled once every 625 s.
That gap is how long a person's answer waits, and past ``_AGENT_ASK_STALE_SECS``
the card of a call that is still alive is withdrawn.

This route answers for a whole list in one request: it marks each card polled,
waits up to one slice for any of them to end, and says which ended and which it
does not know. It returns no answer text: the caller then reads each ended card
on its own ``/wait`` route, so who may read an outcome is decided there, as
before. Each entry carries its own caller's signed session token and is checked
against the card's owner, the same check ``/wait`` makes on its headers; an
entry that fails it reads ``missing``, as a card of another session does there.

The backend waits for this answer for as long as it lives, so a request cut while it
waits is a backend that ended (gatewayd was killed, say). Its calls have failed with it,
and an answer to their cards would reach nobody while the page says it was sent. Those
cards end after :data:`_CUT_GRACE_SECS`, not at the 120 s a silent caller has. A backend
that ended between two requests leaves none to be cut: its cards end once nothing has
polled them for :data:`_LEFT_SECS`, and for one more grace after that.
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.interaction_coordinator import QuestionCoordinator, _monotonic
from kiro_crew.sel import sel
from kiro_crew.session_token_sig import verify_session_token
from kiro_crew.validation import ASK_WAIT_SLICE_SECS

#: Most cards one request may name; the backend splits a longer list.
WATCH_MAX_ASKS = 4096
#: How often a waiting request looks whether the backend that sent it is still there.
_LOOK_SECS = 0.5
#: How long after its request was cut a card stays open for its call to poll it itself:
#: a backend that lives does that once a slice (``mcp_ask_watch.WATCH_OFF_SECS``).
_CUT_GRACE_SECS = ASK_WAIT_SLICE_SECS + 1.0
#: How long a card this module saw polled goes unpolled before its call is taken for gone.
#: A live backend polls each card every 6 to 10 s with the most parked.
_LEFT_SECS = 24.0


def _attested(entries: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """``(ask_id, session key)`` for every entry whose token verifies to its key.
    Blocking: reads the token files, so it runs off the event loop."""
    attested: list[tuple[str, str]] = []
    for entry in entries:
        ask_id, key, token = entry.get("ask_id"), entry.get("session_key"), entry.get("token")
        if not (isinstance(ask_id, str) and isinstance(key, str) and isinstance(token, str)):
            continue
        if ask_id and key and verify_session_token(token) == key:
            attested.append((ask_id, key))
    return attested


def _owned(state: Any, entries: list[dict[str, Any]], attested: list[tuple[str, str]]):
    """``(owned ask ids, missing ask ids)``: owned when the attested caller holds it."""
    named = [e["ask_id"] for e in entries if isinstance(e.get("ask_id"), str) and e["ask_id"]]
    owned = [
        ask_id
        for ask_id, key in attested
        if (ask := state._agent_asks.get(ask_id)) is not None and ask["session_key"] == key
    ]
    kept = set(owned)
    return owned, [a for a in named if a not in kept]


def _mark_polled(state: Any, ask_ids: list[str]) -> list[str]:
    """Stamp each card polled (it has a live caller) and return the ended ones."""
    now = _monotonic()
    ended: list[str] = []
    for ask_id in ask_ids:
        ask = state._agent_asks.get(ask_id)
        if ask is None:
            continue
        ask["last_poll"] = now
        if not ask["future"].done() and now >= ask["deadline"]:
            QuestionCoordinator.resolve(state, ask_id, None, reason="expired")
        if ask["future"].done():
            ended.append(ask_id)
        elif "left_watch" not in ask:
            ask["left_watch"] = asyncio.create_task(_end_when_left(state, ask_id))
    return ended


async def _end_when_left(state: Any, ask_id: str) -> None:
    """End the card, as a stale one, once nothing has polled it for :data:`_LEFT_SECS`.

    It is then given :data:`_CUT_GRACE_SECS` more: after the computer slept, or this loop
    was held up, a live call polls again within that time."""
    while (ask := state._agent_asks.get(ask_id)) is not None and not ask["future"].done():
        left = ask["last_poll"] + _LEFT_SECS - _monotonic()
        if left > 0:
            await asyncio.sleep(left)
        else:
            await _end_unpolled(state, [ask_id])


async def _any_ends(request: web.Request, futures: list[asyncio.Future[Any]]) -> bool:
    """Wait one slice for one of *futures* to end; False once *request*'s sender is gone."""
    loop = asyncio.get_running_loop()
    until = loop.time() + ASK_WAIT_SLICE_SECS
    while (left := until - loop.time()) > 0:
        # A card that reaches its deadline meanwhile is ended by its own watcher.
        done, _ = await asyncio.wait(
            futures, timeout=min(left, _LOOK_SECS), return_when=asyncio.FIRST_COMPLETED
        )
        if done:
            break
        transport = request.transport
        if transport is None or transport.is_closing():
            return False
    return True


async def _end_unpolled(state: Any, ask_ids: list[str]) -> None:
    """End those of *ask_ids* no call polls within :data:`_CUT_GRACE_SECS`, as a stale card."""
    polled = {a: ask["last_poll"] for a in ask_ids if (ask := state._agent_asks.get(a))}
    await asyncio.sleep(_CUT_GRACE_SECS)
    for ask_id, at in polled.items():
        ask = state._agent_asks.get(ask_id)
        if ask is not None and ask["last_poll"] == at:
            QuestionCoordinator.resolve(state, ask_id, None, reason="expired")


async def api_agent_ask_watch(request: web.Request) -> web.Response:
    """POST /api/agent-ask/watch -- ``{asks: [{ask_id, session_key, token}]}``.

    Responds ``{ready: [...], missing: [...]}`` within one slice: ``ready`` ended
    (answered, dismissed, expired or withdrawn), ``missing`` is gone or not the
    named caller's. Every other card named is still pending and now counts as
    polled.
    """
    if request.get("internal_auth") is not True:
        return web.json_response(
            {"error": "internal callers only", "code": "internal_callers_only"}, status=403
        )
    try:
        body = await request.json()
    except (UnicodeDecodeError, ValueError):
        body = None
    entries = body.get("asks") if isinstance(body, dict) else None
    if not isinstance(entries, list) or len(entries) > WATCH_MAX_ASKS:
        return web.json_response(
            {
                "error": f"asks must be a list of at most {WATCH_MAX_ASKS}",
                "code": "invalid_ask_list",
            },
            status=400,
        )
    state = request.app["state"]
    entries = [e for e in entries if isinstance(e, dict)]
    attested = await asyncio.to_thread(_attested, entries)
    owned, missing = _owned(state, entries, attested)
    denied = sorted({a for a in missing if a in state._agent_asks})
    if denied:
        # As /wait audits a card named by another session: one row per request.
        sel().log_api_access(
            caller="internal",
            operation="agent_ask_watch",
            outcome="denied",
            source="agent_ask",
            resources="/api/agent-ask",
            error=f"{len(denied)} card(s) not the named caller's",
        )
    ready = _mark_polled(state, owned)
    waiting = [a for a in owned if a not in ready]
    if waiting and not ready:
        # Shields only for a wait, each cancelled however the wait ends (a request
        # cancelled included): a live shield keeps a callback on its card's future.
        futures = [asyncio.shield(state._agent_asks[a]["future"]) for a in waiting]
        try:
            answerable = await _any_ends(request, futures)
        finally:
            for future in futures:
                future.cancel()  # the shield only: the card's own future lives on
        if answerable:
            ready = _mark_polled(state, owned)
        else:
            await _end_unpolled(state, waiting)
    gone = [a for a in owned if a not in state._agent_asks]
    return web.json_response({"ready": ready, "missing": missing + gone})


async def api_agent_ask_wait(request: web.Request) -> web.Response:
    """POST /api/agent-ask/{ask_id}/wait, with ``{"peek": true}`` read (fabric on only).

    A caller told by the watch that its card ended reads it with a peek. The caller's own
    card, still open, answers ``pending`` at once; every other request, a peek of an ended
    card included, is main's ``/wait``, which answers those without waiting.
    """
    from kiro_crew.dashboard.handlers import ask_question

    try:
        body = await request.json() if getattr(request, "can_read_body", False) else None
    except (UnicodeDecodeError, ValueError):
        body = None
    if isinstance(body, dict) and body.get("peek") is True:
        state = request.app["state"]
        ask_id = request.match_info["ask_id"]
        ask = state._agent_asks.get(ask_id)
        if ask is not None and ask["session_key"] == await ask_question._attested_session(request):
            if ask_id in state._agent_asks and not _mark_polled(state, [ask_id]):
                return web.json_response({"status": "pending"})
    return await ask_question.api_agent_ask_wait(request)
