"""The gateway legs of the desktop agent's session tools, and the panel's open answer.

Three MCP-only machine routes (``_STRICT_INTERNAL_API_PATHS``), one per tool of
``mcp_tools.catalog.desktop_sessions``, bound through ``mcp_routes._deferred``:

* ``GET /api/desktop-agent-sessions/overview``: the owner's sessions, counted;
* ``GET /api/desktop-agent-sessions/find?q=``: the five that best fit the words;
* ``POST /api/desktop-agent-sessions/open`` ``{"target"}``: show a session or a place.

Each answers only a desktop agent chat: the internal authority, a session key the
transport attests, and that key a desktop agent chat's own
(``desktop_agent_sessions.desktop_chat_of``). Any other caller gets 403
``not_desktop_agent``; off macOS, 404; a desktop chat that runs as a crew member, 403
``member_scope_denied``; while the Ask Kiro Crew feature preview is off, 409
``desktop_agent_off``. A session a Slack shared user drives never gets here
(``dashboard/shared_turn.py`` refuses the whole prefix). A read that cannot be made whole answers 503
``roster_unavailable``, never a partial list.

The reads answer the model only: the agent says what they found in its usual reply,
and the panel shows nothing new. An open pushes a ``desktop_agent_open`` frame to the
host owner's sockets; the panel, and no other page, asks the app to show the target
(the same in-process path the companion's "Open session" takes) and posts the outcome
to ``POST /api/computer-use/desktop-agent/opened``, an owner route behind the desktop
agent's own gate. The open answers when that outcome arrives, or after
:data:`OPEN_ANSWER_TIMEOUT_S` without one. While the person holds the run (paused,
stopped, or ended) an open answers 409 ``run_held``, on the check the ``computer_*``
verbs use; the two reads still answer. Nothing here sends to a session, changes a
setting or asks for approval.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import replace
from functools import partial
from typing import Any, Callable, Final, NamedTuple

from aiohttp import web

from kiro_crew.dashboard.desktop_agent_sessions import (
    DASHBOARD_PREFIX,
    LOCATION_PREFIX,
    SESSION_CLOSED,
    STILL_OPENING,
    Entry,
    OpenTarget,
    Roster,
    RosterUnavailable,
    desktop_chat_of,
    open_target,
    overview,
    overview_rows,
    read_roster,
    still_listed,
    still_roster,
    with_summaries,
)
from kiro_crew.dashboard.handlers._shared import (
    private_owner_surface_refusal,
    read_bounded_json,
)
from kiro_crew.dashboard.handlers.computer_use_desktop_agent import (
    ERR_OFF,
    _gate,
    _preview_admits,
    desktop_agent_for,
)
from kiro_crew.mcp_tools.catalog.desktop_sessions import (
    QUERY_MAX_CHARS,
    QUERY_MIN_CHARS,
    TARGET_MAX_CHARS,
)
from kiro_crew.member_memory_auth import session_key_is_attested
from kiro_crew.validation import sanitize_string

logger = logging.getLogger(__name__)

ROUTE_PREFIX: Final = "/api/desktop-agent-sessions"
OVERVIEW_PATH: Final = f"{ROUTE_PREFIX}/overview"
FIND_PATH: Final = f"{ROUTE_PREFIX}/find"
OPEN_PATH: Final = f"{ROUTE_PREFIX}/open"
OPENED_PATH: Final = "/api/computer-use/desktop-agent/opened"
OP_OVERVIEW: Final = "desktop_agent.sessions_overview"
OP_FIND: Final = "desktop_agent.sessions_find"
OP_OPEN: Final = "desktop_agent.open_in_app"
OP_OPENED: Final = "desktop_agent.opened"

OPEN_EVENT: Final = "desktop_agent_open"
#: How long an open waits for the panel to say the app showed the target.
OPEN_ANSWER_TIMEOUT_S: Final = 5.0
#: How long the app may still raise the window: less, so the answer of an open that did is
#: back before the wait ends, and none happens after it.
OPEN_SHOW_WITHIN_S: Final = 4.0
#: The open body is ``{"target": str}``; the answer body ``{"id": str, "opened": bool}``.
MAX_BODY_BYTES: Final = 4 * 1024
_OPEN_ID_MAX_CHARS: Final = 64


class _Open(NamedTuple):
    """An open that waits on the panel's answer."""

    answer: "asyncio.Future[bool]"
    caller: str
    run: int
    entry: "Entry | None"


#: The opens waiting on the panel's answer, by id. Event loop only.
_pending: dict[str, _Open] = {}  # process-cache-ok: an open removes its own


def _refuse(code: str, status: int, message: str = "") -> web.Response:
    return web.json_response({"error": message or code, "code": code}, status=status)


def _audit(
    caller: str, operation: str, outcome: str, error: str = "", *, resources: str = ROUTE_PREFIX
) -> None:
    try:
        import kiro_crew.dashboard.handlers as _pkg

        _pkg.sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome=outcome,
            source="mcp",
            resources=resources,
            error=error,
        )
    except Exception:
        logger.debug("SEL audit for %s failed", operation, exc_info=True)


async def _desktop_caller(
    request: web.Request, operation: str, *, resources: str = ROUTE_PREFIX
) -> tuple[Any, web.Response | None]:
    """The calling desktop agent chat, or the refusal, audited under *resources*."""
    session_key = request.headers.get("X-Session-Key", "").strip()
    attested = (
        request.get("internal_auth") is True
        and bool(session_key)
        # Attestation reads key files, so it runs off the event loop.
        and await asyncio.to_thread(session_key_is_attested, request, session_key)
    )
    if not attested:
        _audit(
            session_key or "unknown", operation, "denied", "session_unattested", resources=resources
        )
        return None, _refuse("session_unattested", 403, "caller session is not attested")
    slot = desktop_chat_of(request.app["state"], session_key)
    if slot is None:
        _audit(session_key, operation, "denied", "not_desktop_agent", resources=resources)
        return None, _refuse(
            "not_desktop_agent", 403, "these tools answer the desktop agent's own chat only"
        )
    agent = desktop_agent_for(request.app)
    if agent is None or not agent.is_macos():
        return None, _refuse("not_found", 404)
    if not await _preview_admits():
        _audit(session_key, operation, "denied", "feature preview off", resources=resources)
        return None, _refuse(ERR_OFF, 409, "the person has turned Ask Kiro Crew off")
    # The owner's session list is an owner surface: a desktop chat that runs as a crew
    # member is refused, as ``GET /api/sessions`` refuses that member's tools.
    member = await private_owner_surface_refusal(request, operation)
    if member is not None:
        return None, member
    return slot, None


async def _roster(request: web.Request) -> tuple[Roster, web.Response | None]:
    try:
        return await read_roster(request.app["state"]), None
    except RosterUnavailable as exc:
        return Roster([]), _refuse("roster_unavailable", 503, str(exc))


async def _push(state: Any, event: str, data: dict[str, Any]) -> int:
    """Send *event* to the host owner's sockets; the count reached. Never raises."""
    deliver = getattr(state, "deliver_ws_host_owners", None)
    if deliver is None:
        return 0
    try:
        return int(await deliver(event, data))
    except Exception:
        logger.debug("desktop agent %s frame failed", event, exc_info=True)
        return 0


async def api_desktop_agent_sessions_overview(request: web.Request) -> web.Response:
    """GET .../overview?room=: ``{"ok", "say", "counts", "sessions", "more"}``, in at most
    *room* characters when the tool names what its engine takes."""
    from kiro_crew.dashboard import desktop_agent_sessions_find as finder

    _slot, refused = await _desktop_caller(request, OP_OVERVIEW)
    if refused is not None:
        return refused
    roster, failed = await _roster(request)
    if failed is not None:
        return failed
    # Only the rows it names need a summary, each a file read.
    named = {e.slot: e for e in overview_rows(roster.entries)}
    read = await with_summaries(request.app["state"], list(named.values()), finder.CONTENT_WAIT_S)
    named.update({e.slot: e for e in read})
    # A row past them is named only when one of them left meanwhile: its summary is unread.
    entries = [named.get(e.slot) or replace(e, summary_unread=True) for e in roster.entries]
    try:
        whole = await still_roster(request.app["state"], entries)
        # Only what both reads hold is reported, so it is as partial as either.
        whole = replace(
            whole,
            opening=whole.opening or roster.opening,
            unreadable=max(whole.unreadable, roster.unreadable),
        )
    except RosterUnavailable as exc:
        return _refuse("roster_unavailable", 503, str(exc))
    room = request.query.get("room", "")
    return web.json_response(
        {"ok": True, **overview(whole, int(room) if room.isdecimal() else None)}
    )


async def api_desktop_agent_sessions_find(request: web.Request) -> web.Response:
    """GET .../find?q=: ``{"ok", "say", "matches", "more", "hint"}``."""
    from kiro_crew.dashboard import desktop_agent_sessions_find as finder

    _slot, refused = await _desktop_caller(request, OP_FIND)
    if refused is not None:
        return refused
    query = sanitize_string(request.query.get("q", "")).strip()
    if not QUERY_MIN_CHARS <= len(query) <= QUERY_MAX_CHARS:
        return _refuse(
            "invalid_query",
            400,
            f"the query must be {QUERY_MIN_CHARS} to {QUERY_MAX_CHARS} characters",
        )
    roster, failed = await _roster(request)
    if failed is not None:
        return failed
    state = request.app["state"]
    # One limit for both reads: the tool waits 30 s for the answer.
    loop = asyncio.get_running_loop()
    end = loop.time() + finder.CONTENT_WAIT_S
    entries = await with_summaries(state, roster.entries, finder.CONTENT_WAIT_S)
    log = getattr(state, "conversation_log", None)
    still = partial(still_roster, state)
    try:
        payload = await finder.find(
            log,
            entries,
            query,
            within=end - loop.time(),
            still=still,
            unreadable=roster.unreadable,
        )
    except RosterUnavailable as exc:
        return _refuse("roster_unavailable", 503, str(exc))
    if roster.opening:
        payload["say"] += f" {STILL_OPENING}"
    return web.json_response({"ok": True, **payload})


async def api_desktop_agent_open_in_app(request: web.Request) -> web.Response:
    """POST .../open ``{"target"}``: ``{"ok", "title"}`` once the window came forward and was
    asked to show it."""
    from kiro_crew.computer_use.desktop_agent import open_refusal, run_generation

    # Before the first wait, so a run resumed while this one reads is not taken for its own.
    run = run_generation()
    slot, refused = await _desktop_caller(request, OP_OPEN)
    if refused is not None:
        return refused
    caller = str(getattr(slot, "key", "") or "")
    body, error = await read_bounded_json(request, max_bytes=MAX_BODY_BYTES)
    if error is not None:
        return error
    assert body is not None  # read_bounded_json answers an error for anything else
    raw = body.get("target")
    if not isinstance(raw, str) or not raw.strip() or len(raw) > TARGET_MAX_CHARS:
        return _refuse("invalid_target", 400, "name the target of a session or a location:<id>")
    entries: list[Entry] = []
    if not raw.strip().startswith(LOCATION_PREFIX):  # a place is named without the list
        roster, failed = await _roster(request)
        if failed is not None:
            return failed
        entries = roster.entries
    target = await open_target(raw, entries)
    if not isinstance(target, OpenTarget):
        _audit(caller, OP_OPEN, "denied", "unknown_target")
        return _refuse("unknown_target", 404, target)
    # After the roster is read; what lands later is judged again when the shell asks
    # (may_still_open).
    held = await asyncio.to_thread(open_refusal, f"{DASHBOARD_PREFIX}{caller}", run)
    if held is not None:
        _audit(caller, OP_OPEN, "denied", "run_held")
        return _refuse("run_held", 409, held)
    try:
        shows = await _may_show(request.app["state"], target.entry)
    except RosterUnavailable as exc:
        return _refuse("roster_unavailable", 503, str(exc))
    if not shows:
        _audit(caller, OP_OPEN, "denied", "unknown_target")
        return _refuse("unknown_target", 404, SESSION_CLOSED)
    opened = await _open_on_panel(request, target, caller, run)
    if opened is None:
        _audit(caller, OP_OPEN, "error", "panel_unanswered")
        return _refuse("panel_unanswered", 504, "the desktop agent panel did not answer")
    if not opened:
        _audit(caller, OP_OPEN, "error", "not_opened")
        return _refuse("not_opened", 409, "the app could not show it")
    _audit(caller, OP_OPEN, "allowed")
    return web.json_response({"ok": True, "title": target.title})


async def _may_show(state: Any, entry: Entry | None) -> bool:
    """Whether *entry* may be opened now; a place always may. Raises
    :class:`RosterUnavailable` when the list cannot be read."""
    return entry is None or bool(await still_listed(state, [entry]))


async def may_still_open(state: Any, open_id: str) -> bool:
    """Whether the open *open_id* may show now, which the shell asks when its turn comes in
    the panel's queue: the feature preview is still on, its *run* is still the one going, and
    its session still the same one and listed. An open nothing waits on may not."""
    from kiro_crew.computer_use.desktop_agent import open_refusal

    waiting = _pending.get(open_id)
    if waiting is None:
        return False
    try:
        if not await _may_show(state, waiting.entry):
            return False
    except RosterUnavailable:
        return False
    # The run and the preview last, so a pause or a switch that lands while the roster is
    # read still holds the window.
    key = f"{DASHBOARD_PREFIX}{waiting.caller}"
    held = await asyncio.to_thread(open_refusal, key, waiting.run)
    return held is None and open_id in _pending and await _preview_admits()


async def _open_on_panel(
    request: web.Request, target: OpenTarget, caller: str, run: int
) -> bool | None:
    """Ask the panel to show *target*, for *caller*'s *run* (:func:`may_still_open`): its answer,
    ``False`` with no panel to ask, or ``None`` when no answer came, which leaves open
    whether the window moved."""
    return await _ask_panel(
        request.app["state"],
        {"route": target.route},
        lambda answer: _Open(answer, caller, run, target.entry),
    )


async def panel_takes_run(state: Any) -> bool:
    """Whether the desktop agent's panel is there and the app took its report that a run
    starts, so that the run has its Stop on screen."""
    asked = await _ask_panel(state, {"run": True}, lambda answer: _Open(answer, "", 0, None))
    return asked is True


async def _ask_panel(
    state: Any, what: dict[str, Any], waits: Callable[["asyncio.Future[bool]"], "_Open"]
) -> bool | None:
    """Put *what* to the panel: its answer, ``False`` with no panel to ask, or ``None``."""
    open_id = secrets.token_urlsafe(16)
    answer: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    _pending[open_id] = waits(answer)
    # One limit from the push on: a tab that is slow to take the frame holds up neither the
    # panel's answer nor the end of the wait.
    loop = asyncio.get_running_loop()
    end = loop.time() + OPEN_ANSWER_TIMEOUT_S
    delivery = asyncio.ensure_future(
        _push(
            state,
            OPEN_EVENT,
            {
                "id": open_id,
                **what,
                "expires_at": int((time.time() + OPEN_SHOW_WITHIN_S) * 1000),
            },
        )
    )
    either: set[asyncio.Future[Any]] = {delivery, answer}
    try:
        await asyncio.wait(
            either, timeout=OPEN_ANSWER_TIMEOUT_S, return_when=asyncio.FIRST_COMPLETED
        )
        if not answer.done() and delivery.done():
            if not delivery.result():
                return False
            await asyncio.wait({answer}, timeout=max(0.0, end - loop.time()))
        return answer.result() if answer.done() else None
    finally:
        delivery.cancel()
        if answer.done() and not answer.cancelled():
            answer.exception()  # read, so an answer that came as this ended is not reported
        _pending.pop(open_id, None)


async def api_desktop_agent_opened(request: web.Request) -> web.Response:
    """POST /api/computer-use/desktop-agent/opened ``{"id", "opened"}``: the panel's answer."""
    agent, refused = await _gate(request, OP_OPENED)
    if refused is not None or agent is None:
        return refused if refused is not None else _refuse("not_found", 404)
    body, error = await read_bounded_json(request, max_bytes=MAX_BODY_BYTES)
    if error is not None:
        return error
    assert body is not None  # read_bounded_json answers an error for anything else
    open_id, opened = body.get("id"), body.get("opened")
    if not isinstance(open_id, str) or not 0 < len(open_id) <= _OPEN_ID_MAX_CHARS:
        return _refuse("invalid_id", 400)
    if not isinstance(opened, bool):
        return _refuse("invalid_opened", 400)
    waiting = _pending.get(open_id)
    if waiting is None or waiting.answer.done():
        return _refuse("unknown_open", 404)
    waiting.answer.set_result(opened)
    return web.json_response({"ok": True})


__all__ = [
    "FIND_PATH",
    "OPENED_PATH",
    "OPEN_EVENT",
    "OPEN_PATH",
    "OVERVIEW_PATH",
    "ROUTE_PREFIX",
    "api_desktop_agent_open_in_app",
    "api_desktop_agent_opened",
    "api_desktop_agent_sessions_find",
    "api_desktop_agent_sessions_overview",
    "may_still_open",
]
