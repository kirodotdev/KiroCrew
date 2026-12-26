"""The owner's Computer Use live stream routes: the panel watches, and it painted a frame.

Both routes are the machine owner's alone, and each checks in this order (the
live-stream RFC, "Transport, auth and audience", with the fields checked before the
settings):

1. ``request["internal_auth"]`` (the verified ``X-Internal-Secret``) gets 403
   ``internal_secret_required``: the agent's tools reach the gateway with that secret,
   and an agent must not be able to claim it watches.
2. :func:`require_owner_dashboard_request` refuses an app token, an anonymous caller
   and any session that is not an owner with 403 ``owner_only``.
3. A Shared Crew teammate passes that gate elsewhere, but these paths are the
   ``desktop.watch`` row of ``teammate_rules.OWNER_RULES``, so the same gate refuses
   them ``owner_only`` too.
4. The body is capped at 4 KiB before it is parsed.
5. ``session_key`` must name a slot this dashboard owns, else 404 ``unknown_session``.
6. A malformed field gets 400 (``invalid_visible``, ``invalid_client``,
   ``invalid_run``, ``invalid_seq`` or ``invalid_stream``).
7. ``run``, when the card is a sub-agent's, must be a run whose activity that slot
   draws, and one that still runs when the card starts to watch, else 404
   ``unknown_run`` (``computer_use_live_runs.live_session``); asked again once step 8
   has read the settings, as the run may end meanwhile.
8. Computer Use off gets 403 ``computer_use_disabled``, or ``computer_use_not_allowed``
   when a policy or this edition keeps it off whatever its switch says, and ``computer_use.live``
   off gets 403 ``live_off``. A panel that leaves (``visible: false``) skips this
   step: it only drops that tab's watch, which starts nothing, and a watch kept
   because the view was off would let turning it on again inside
   ``LIVE_WATCH_TIMEOUT_SECS`` start a capture for a panel that is gone.

Then one hub call (``dashboard/computer_use_live_hub.py``). Routes (``POST``, JSON,
registered in ``routes/system.py``):

* ``/api/computer-use/live/visibility`` ``{"session_key", "visible", "client", "run"}``:
  the panel is open and visible, or it closed or was hidden. A visible post is also the
  heartbeat, due every ``heartbeat_s`` seconds, which the answer carries. ``client`` is
  the card's own id (its tab's id and a number of its own), so one card or tab closing
  leaves another watching. ``run`` is the id of the sub-agent whose window the card shows,
  and absent for the chat's own. The answer's ``session_key`` is the key the frames and
  states of that window carry.
* ``/api/computer-use/live/ack`` ``{"session_key", "stream", "seq", "run"}``: the panel
  painted frame ``seq`` of ``stream``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from aiohttp import web

from kiro_crew.computer_use.live_source import LIVE_HEARTBEAT_SECS
from kiro_crew.dashboard.computer_use_live_hub import (
    ComputerUseLiveHub,
    get_computer_use_live_hub,
)
from kiro_crew.dashboard.computer_use_live_runs import live_key, live_session
from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.dashboard.handlers.browser_live import (
    _error,
    _owned_session_key,
    _owner_gate,
)

#: Largest body either route reads; a real one is under 120 bytes.
_MAX_BODY_BYTES = 4 * 1024

#: A stream id is the hub's own short token; bounded so it cannot carry free text.
_MAX_STREAM_CHARS = 16

#: A tab's client id, bounded as the browser card's is.
_MAX_CLIENT_CHARS = 64

#: A sub-agent run's id: the manager's own hex digest, bounded.
_MAX_RUN_CHARS = 64


@dataclass(frozen=True)
class _Call:
    """A request whose fields passed: the one hub call it makes."""

    run: Callable[[ComputerUseLiveHub, str, str], dict[str, Any]]
    #: Whether Computer Use and the live view must be on. False only for a panel that
    #: leaves, so its watch is dropped whatever either setting says.
    needs_view: bool = True
    #: Whether the call starts a watch, which only a run that still runs may have.
    starts: bool = False


Parse = Callable[[dict[str, Any]], "_Call | web.Response"]


async def _run(request: web.Request, operation: str, parse: Parse) -> web.Response:
    """The shared order: secret, owner, teammate, body, session, fields, run, enable, one call.

    The enable step is skipped for a call that does not need the view (a panel that
    leaves).
    """
    refusal = await _owner_gate(request, operation)
    if refusal is not None:
        return refusal
    body, err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if err is not None or body is None:
        return err if err is not None else _error("invalid_json", "invalid JSON", 400)
    key = _owned_session_key(request, body)
    if key is None:
        return _error("unknown_session", "session_key does not name an open session", 404)
    call = parse(body)
    if isinstance(call, web.Response):
        return call
    run = body.get("run", "")
    if not isinstance(run, str) or len(run) > _MAX_RUN_CHARS:
        return _error("invalid_run", "run must be a short string", 400)
    watched = live_session(request.app["state"], key, run, starts=call.starts)
    if not watched:
        return _error("unknown_run", "run does not name a sub-agent of this session", 404)
    hub = get_computer_use_live_hub()
    if call.needs_view:
        # Read off the loop only when due: an ack comes once per painted frame.
        facts = hub.cached_facts()
        if facts is None:
            facts = await asyncio.to_thread(hub.current_facts)
        if facts.computer_use_locked:
            return _error("computer_use_not_allowed", "Computer Use is not allowed here", 403)
        if not facts.computer_use_enabled:
            return _error("computer_use_disabled", "Computer Use is turned off", 403)
        if not facts.live_enabled:
            return _error("live_off", "the live view is turned off", 403)
        # The run may have ended while the settings were read: it is not watched then.
        if live_session(request.app["state"], key, run, starts=call.starts) != watched:
            return _error("unknown_run", "run does not name a sub-agent of this session", 404)
    return web.json_response({"ok": True, "session_key": watched, **call.run(hub, watched, run)})


async def api_computer_use_live_visibility(request: web.Request) -> web.Response:
    """POST /api/computer-use/live/visibility: the panel is on or off screen."""

    def parse(body: dict[str, Any]) -> "_Call | web.Response":
        visible = body.get("visible")
        if not isinstance(visible, bool):
            return _error("invalid_visible", "visible must be a boolean", 400)
        client = body.get("client", "")
        if not isinstance(client, str) or len(client) > _MAX_CLIENT_CHARS:
            return _error("invalid_client", "client must be a short string", 400)

        def run(hub: ComputerUseLiveHub, key: str, of: str) -> dict[str, Any]:
            hub.set_visible(key, visible, client, of)
            return {"visible": visible, "heartbeat_s": LIVE_HEARTBEAT_SECS}

        return _Call(run, needs_view=visible, starts=visible)

    return await _run(request, "computer_use_live_visibility", parse)


async def api_computer_use_live_ack(request: web.Request) -> web.Response:
    """POST /api/computer-use/live/ack: the panel painted frame ``seq`` of ``stream``."""

    def parse(body: dict[str, Any]) -> "_Call | web.Response":
        seq = body.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
            return _error("invalid_seq", "seq must be a non-negative integer", 400)
        stream = body.get("stream")
        if not isinstance(stream, str) or not 0 < len(stream) <= _MAX_STREAM_CHARS:
            return _error("invalid_stream", "stream must be a short string", 400)
        return _Call(lambda hub, key, _run: {"acked": hub.ack(key, stream, seq)})

    return await _run(request, "computer_use_live_ack", parse)


def bind_computer_use_live_hub(app: web.Application) -> None:
    """Wire the hub to *app*'s host-owner senders and slot keys; stop it on cleanup.

    The dispatch path names a session as the agent's shim resolved it
    (``dashboard:<slot>`` or the bare slot) and the panel names it by its slot, so the
    shared driving registry folds every key as the routes do (``live_key``).
    """
    from kiro_crew.computer_use.live_source import driving

    state = app.get("state")
    if state is None:
        return
    hub = get_computer_use_live_hub()
    hub.bind(
        getattr(state, "deliver_ws_host_owners", None),
        getattr(state, "deliver_ws_host_owners_bytes", None),
    )
    driving().set_key_fold(live_key)
    app.on_cleanup.append(_close_hub)


async def _close_hub(_app: web.Application) -> None:
    get_computer_use_live_hub().close()


__all__ = [
    "api_computer_use_live_ack",
    "api_computer_use_live_visibility",
    "bind_computer_use_live_hub",
]
