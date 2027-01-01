"""A local grant's ``POST /v1/responses`` turn whose caller still waits on its answer.

The turn's request was judged when it arrived. The owner can take the grant, a scope,
the Bot or the turn's work folder away while the turn runs, so what the caller is sent
after that is judged again first (:class:`TurnHold`): each write of a stream, and the
one answer of a JSON request (:func:`judged`). What was sent already stays sent. A retry
that is answered a kept turn has no turn of its own: it is judged by :func:`turn_refusal`
as it leaves (``crew_api_idempotency``, ``crew_api_response_reads.replay_turn``).

* A stream ends on an ``error`` event with the refusal the caller's next request gets,
  and the turn is stopped by the stop of a turn's lease
  (``crew_api_response_background.stop_unverified``). That names this one turn, so no
  turn of the owner or of another grant is touched, and the record keeps what a turn
  the lease stops keeps.
* A JSON answer keeps its id and says the turn ran, without the turn's output
  (``crew_api_response_background.withheld``): a refusal would read as a turn that never
  started, and the app would send it again.

The access token's own expiry takes nothing away: a turn may outlive the token that
started it, and its caller has no other way to be told the turn's id.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_auth, crew_api_grant_turn
from kiro_crew.dashboard import crew_api_response_background as backgrounds
from kiro_crew.dashboard.crew_api_grant_turn import GrantTurn, TurnRefused
from kiro_crew.dashboard.crew_api_response_answer import CallerGone, Refusal
from kiro_crew.dashboard.crew_api_scopes import LAST_CHECK_KEY
from kiro_crew.dashboard.local_authorization import BOTS_CHAT, LocalCredential

logger = logging.getLogger(__name__)

#: The scopes ``POST /v1/responses`` asks an app credential for.
STARTS_A_TURN: Final = frozenset({crew_api_grant_turn.RESPONSES_WRITE, BOTS_CHAT})
#: The request key of its turn's :class:`TurnHold`.
_HOLD_KEY: Final = "crew_api_turn_hold"


async def turn_refusal(request: web.Request, turn: GrantTurn) -> web.Response | None:
    """The answer *request*, an app's for *turn*, would get now, or ``None`` while it may
    be given the turn: by its scopes, the turn's Bot and the turn's work folder."""

    def told() -> bool | None:
        # ``None`` while it cannot be told (``crew_api_response_background._may_continue``).
        def holds() -> bool:
            return crew_api_auth.credential_holds(
                request, STARTS_A_TURN
            ) and crew_api_grant_turn.may_continue(turn)

        try:
            if (told := backgrounds.told_once_settled(holds, turn.grant_id)) is not False:
                return told
            # Ticked Bots that cannot be read do not say that the owner unticked this one.
            unread = crew_api_auth.credential_holds(
                request, STARTS_A_TURN
            ) and crew_api_grant_turn.ticks_unread(turn)
            return None if unread else False
        except Exception as exc:  # noqa: BLE001 - unverified is a refusal, not a crash
            logger.warning("Crew API turn not judged again: %s", type(exc).__name__)
            return False

    if await backgrounds.holds_once_settled(told):
        return None
    denied = await crew_api_auth.app_credential_refusal_for(request, STARTS_A_TURN, expired_ok=True)
    if denied is not None:
        return denied
    try:
        await asyncio.to_thread(crew_api_grant_turn.judge_again, turn)
    except TurnRefused as refused:
        return await crew_api_auth.refused_again(
            request, refused.status, refused.code, refused.message
        )
    # Given back between the two reads.
    return None


async def admitted(request: web.Request, credential: LocalCredential, model: str) -> GrantTurn:
    """The turn *credential* may start with *model*, or :class:`TurnRefused`. A later
    refusal of *request*, one that ran no turn, is judged by the turn's Bot again before it
    leaves (:data:`crew_api_scopes.LAST_CHECK_KEY`)."""
    try:
        # Off the loop: it reads the Bot roster and the grant record.
        turn = await asyncio.to_thread(crew_api_grant_turn.admit_response, credential, model)
    except TurnRefused as refused:
        if refused.status >= 500:
            # A change's 5xx is not judged as it leaves: its ``denied`` row is written here.
            await crew_api_auth.refused_again(
                request, refused.status, refused.code, refused.message
            )
        # The Bot may have gone while the body arrived: that answer gets its ``denied`` row.
        request[LAST_CHECK_KEY] = functools.partial(
            crew_api_auth.refused_again, request, refused.status, refused.code, refused.message
        )
        raise
    return judged_as(request, turn)


def judged_as(request: web.Request, turn: GrantTurn) -> GrantTurn:
    """*turn*, by which a later refusal of *request* is judged before it leaves."""
    request[LAST_CHECK_KEY] = functools.partial(turn_refusal, request, turn)
    return turn


class TurnHold:
    """What the caller of one running grant turn is judged by before each send."""

    def __init__(
        self, request: web.Request, state: Any, store: Any, turn: GrantTurn, entry: dict[str, Any]
    ) -> None:
        self._request, self._state, self._store = request, state, store
        self._turn, self._entry = turn, entry
        request[_HOLD_KEY] = self

    async def refusal(self) -> web.Response | None:
        """:func:`turn_refusal` of the running turn."""
        return await turn_refusal(self._request, self._turn)

    async def error_now(self) -> dict[str, str] | None:
        """:meth:`refusal` as the ``code`` and ``message`` of a stream's ``error`` event."""
        denied = await self.refusal()
        if denied is None:
            return None
        error = json.loads(denied.text or "")["error"]
        return {"code": error["code"], "message": error["message"]}

    def stop(self, running: bool) -> None:
        """Stop the turn, not awaited: the stop waits for the turn to be kept, which its
        own request does. One between two attempts (not *running*) starts no other."""
        if not self._entry.get(backgrounds.STOP_ASKED):
            self._entry[backgrounds.LEASE_LOST] = self._entry[backgrounds.STOP_ASKED] = True
        if not running:
            return
        backgrounds._hold(
            asyncio.ensure_future(
                backgrounds.stop_unverified(
                    self._state, self._store, self._turn.grant_id, [self._entry], self._request
                )
            )
        )

    def raised(self, refusal: Refusal, failed: dict[str, Any]) -> bool:
        """Whether the turn, which *refusal* ended, was stopped as unverified: *failed*, its
        ``Response``, then gets that end. Not for a caller that left, who is told nothing."""
        return not isinstance(refusal, CallerGone) and backgrounds.raised_unverified(
            self._entry, failed
        )

    def mark(self, *kept: dict[str, Any]) -> None:
        """Give each ``Response`` of a turn stopped as unverified that end."""
        if self._entry.get(backgrounds.LEASE_LOST):
            for response in kept:
                backgrounds.ended_unverified(response)


def hold_turn(
    request: web.Request, state: Any, store: Any, turn: GrantTurn | None, response_id: str
) -> "tuple[TurnHold | None, asyncio.Task[None] | None]":
    """The hold and the running lease of a grant's turn whose live record is in *store*;
    neither for the owner's turn, or for one too large to keep, which has no record."""
    entry = store.live.get(response_id)
    if turn is None or entry is None:
        return None, None
    hold = TurnHold(request, state, store, turn, entry)
    return hold, backgrounds.hold_lease(state, store, turn, entry)


async def judged(request: web.Request, answer: web.StreamResponse) -> web.StreamResponse:
    """*answer*, a finished ``POST /v1/responses``, without the turn's output when the
    owner took away what the turn needs. A stream judged its own writes, and a replay or a
    refusal has no turn of this request behind it. Not for a background turn, whose
    ``queued`` answer holds nothing of it."""
    hold = request.get(_HOLD_KEY)
    if (
        not isinstance(hold, TurnHold)
        or answer.prepared
        or answer.status >= 400
        or not isinstance(answer, web.Response)
        or await hold.refusal() is None
    ):
        return answer
    return web.json_response(backgrounds.withheld(json.loads(answer.text or "")))
