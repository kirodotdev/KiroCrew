"""``POST /v1/crew/chats/{chat_id}/continue``: continue one of the user's dashboard chats.

The machine owner only and exactly the listed chats, with the checks of the chat's message
route (``crew_api_chat_send``).

It is the dashboard's own Continue (``chat_api.continue_turn.api_chat_slot_continue``),
called in this process on a clone of the request: a turn that was cut off is picked up, and
a chat whose last turn ended goes on, under the approval rules Continue has there. What that
path refuses is refused here with its status and code. What differs:

* The body is empty or ``{}``: no field changes how the turn runs.
* A chat Pause all holds is ``409 crew_paused``. The dashboard's Continue hands such a
  worker back; here the owner does that in the dashboard. It is asked before the call and
  again in the step that queues the turn (:func:`last_check`), since a pause can land while
  the call waits for the chat's lock.
* A turn that runs, waits or is being stopped is ``409 chat_busy`` with ``Retry-After``,
  and a chat that only shows a finished record is ``409 chat_read_only``.

The answer is ``202`` with ``accepted`` and no ``response_id``: the turn can still fail to
open. The chat's stream names it.

With an ``Idempotency-Key`` the key is on disk before the chat is continued
(``crew_api_idempotency.keep_first``), so one key continues it at most once in the 24 hours
a key is kept. A retry whose first answer was not kept is ``404 idempotency_result_gone``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_idempotency
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_chat_names import CONTINUE_PATH
from kiro_crew.dashboard.crew_api_chat_queue import _for_the_dashboard
from kiro_crew.dashboard.crew_api_chat_queue import _target as _listed_chat
from kiro_crew.dashboard.crew_api_chat_send import (
    _bad,
    _busy,
    _not_found,
    _receipt,
    _refused,
    _Target,
    _unavailable,
)
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route

logger = logging.getLogger(__name__)

#: The audit operation, from the map the app-scope refusal reads.
OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[CONTINUE_PATH]
#: Where the request keeps the chat it continues (:class:`_Target`).
_CHAT_KEY: Final = "kirocrew.crew_api_chat_continue"
#: The dashboard's codes for a turn that runs, waits or is being stopped.
_BUSY_CODES: Final = frozenset({"slot_running", "slot_stopping", "still_stopping"})
_PAUSED: Final = "Pause all holds this chat; continue it in the dashboard"
#: The dashboard's own words name its Resume button and a command of the gateway's computer.
_START_REPEAT: Final = "the chat's session failed to start twice in a row; send a new message"


def _paused(slot: Any) -> bool:
    """Whether Pause all holds *slot*. A record left for a chat that is not the root of a
    crew holds nothing."""
    from kiro_crew import crew_pause

    return crew_pause.holds_turn(slot.key, lambda: crew_pause.slot_is_pause_root(slot))


def last_check(request: web.Request) -> Callable[[], None] | None:
    """What the dashboard's Continue asks right before it queues the turn of *request*, with
    no wait between: that the chat is still the listed one and that Pause all does not hold
    it. ``None`` for every request but this route's own, so Continue there is unchanged."""
    target = request.get(_CHAT_KEY)
    if not isinstance(target, _Target):
        return None

    def _check() -> None:
        from kiro_crew.dashboard.chat_handlers import SlotContinueRefusal

        if target.gone():
            raise SlotContinueRefusal("not found", "slot_not_found", status=404)
        if _paused(target.slot):
            raise SlotContinueRefusal(_PAUSED, "crew_paused")

    return _check


async def _continued(request: web.Request, template: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.chat_handlers import api_chat_slot_continue

    target = await _listed_chat(request, OPERATION)
    if isinstance(target, web.Response):
        return target
    try:
        await crew_api_idempotency.keep_first(request)
    except Exception as exc:
        logger.warning("Crew API chat not continued: %s", type(exc).__name__)
        return _unavailable(request)
    if target.gone():
        return _not_found(request)
    if _paused(target.slot):
        return contract_error(409, "crew_paused", _PAUSED, request_id_for(request))
    sub = _for_the_dashboard(
        template, "POST", "/api/chat/slots/continue", {"slot": target.key}, body={}
    )
    sub[_CHAT_KEY] = target
    response = await api_chat_slot_continue(sub)
    if response.status >= 300:
        code = _receipt(response).get("code")
        if code in _BUSY_CODES:
            return _busy(request, "a turn of the chat runs, waits or is being stopped")
        if code == "session_start_repeat":
            return contract_error(409, code, _START_REPEAT, request_id_for(request))
        return _refused(request, response)
    return web.json_response(
        {
            "object": "chat.continue",
            "chat": request.match_info["chat_id"],
            "status": "accepted",
        },
        status=202,
    )


async def _continue(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
    from kiro_crew.dashboard.handlers._shared import read_bounded_json

    if (denied := await _host_owner_refusal(request, OPERATION)) is not None:
        return denied
    # Made before the body is read: aiohttp clones only a request whose body is unread.
    template = request.clone(remote=request.remote or "")
    template._match_info = request.match_info  # noqa: SLF001 - no public setter
    body, error = await read_bounded_json(request, allow_absent=True)
    if body is None and error is not None and error.status != 400:
        return error  # 413 or 415, with its code
    if body != {}:
        return _bad(request, "the body must be empty or {}")
    return await crew_api_idempotency.run_once(
        request, dict(request.match_info), lambda: _continued(request, template)
    )


#: The machine owner only: no app credential reaches it.
api_chat_continue = owner_route(_continue, OPERATION, app_route=("POST", CONTINUE_PATH))
