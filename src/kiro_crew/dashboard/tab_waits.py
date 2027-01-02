"""Which request waits for the chats the startup restore still brings back, and how long.

After a restart the gateway answers before every saved chat has its slot. A request waits
only for the chats it needs, and gets its answer before its caller gives up:

======================================== ============================================
Request                                  Wait
======================================== ============================================
a chat in the path                       that chat: 15 s to read, 8 s to change
a chat in ``?slot=`` of a read           the same, for the owner's dashboard. Anybody else:
                                         once the handler knows it, as below. None for a
                                         read that has an answer without the chat
                                         (:data:`ANSWERED_WITHOUT_THE_CHAT`)
a chat in the query, the body, or behind the same, once the handler knows it
a Bot's name                             (:func:`hold_for_chat`)
one that acts on every chat              every chat, 8 s (:data:`EVERY_CHAT_ROUTES`,
                                         :data:`EVERY_CHAT_FAMILIES`)
``GET /api/chat/slots``                  every chat: an agent 8 s, anybody else as long as
                                         the restore takes. None for a person's
                                         ``?partial=1``: our page keeps the rows it has
the notification inbox                   none, but with ``?whole=1``, which another Crew's
                                         bell asks for, every chat: 8 s
the Crew API's chat list                 every chat, 8 s, then ``503`` with
                                         ``Retry-After`` (:func:`crew_api_hold`)
a chat's id on the Crew API              none for a chat that is back, else the same
                                         (:func:`crew_api_find`)
======================================== ============================================

A wait that runs out is ``409 session_loading`` with ``Retry-After``: nothing was done, and the
caller asks again. It is never the 404 that makes a page drop the chat or an agent call it
closed. **While the restore runs only an agent gets it for the session list.** Programs that
people have installed read that list, to them ``/api/ready`` means that it is whole, and they
cannot learn a new code or tell a short list from a whole one. They wait for the whole one,
under their own time limit (the published Python client: 30 s, four times). The changes
and messages for one chat wait in one line, and are refused together; a Stop drops the
messages in it (:func:`owed_tabs.wait_in_line`), and those are ``409 stopped_before_start``,
which nobody asks again.

**An app** waits only for a chat whose own metadata line names it as the owner. For every
other name its request goes on at once to the checkpoint's uniform 404, so neither the
answer nor its speed tells somebody else's chat from no chat.

**A Bot's own tools**, which may file and tag only the chats the Bot made, wait for every
chat whatever name they give (:func:`hold_for_chat`), for the same reason.

**An agent's** tools give up on a read after 10 s, so nothing here holds an agent longer
than :data:`owed_tabs.CHANGE_WAIT_SECONDS`.

:func:`hold_routed` runs in ``slot_ownership.slot_ownership_middleware``, inner to token auth.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Iterable, Iterator
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from aiohttp import web

from kiro_crew.dashboard import owed_tabs
from kiro_crew.dashboard.token_auth_callers import MEMBER_CHAT_PRINCIPAL_KEY
from kiro_crew.dashboard.transcript_owner import app_owns_transcript_meta

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

_Found = TypeVar("_Found")

_LIST_ROUTE = "/api/chat/slots"
#: One chat, as a page opens it.
_CHAT_ROUTE = "/api/chat/slots/{slot}"

#: What a request does to the one chat it names, for the line it waits in.
Act = Literal["read", "change", "message", "stop"]
#: The per-slot routes that start a turn, as a message does.
_TURN_STARTERS = frozenset({"continue", "edit-resend", "regenerate", "rewind"})

#: The routes that change, count or judge every chat they find.
EVERY_CHAT_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/chat/slots/model"),
        ("POST", "/api/chat/slots/cleanup"),
        ("GET", "/api/chat/slots/follow-default"),
        ("POST", "/api/chat/slots/follow-default"),
        # Files the folder's chats elsewhere.
        ("DELETE", "/api/chat/folders/{id}"),
        # Deleting a Bot closes the chats that run as it.
        ("DELETE", "/api/agents/{name}"),
        ("DELETE", "/api/agents/b64/{name_b64}"),
        ("DELETE", "/v1/crew/owner/bots/{slug}"),
        # "Delete all" leaves every open chat's transcript alone, and says how many go.
        ("DELETE", "/api/sessions"),
        ("GET", "/api/sessions/clearable/count"),
        # The crew panel: a conductor's workers are chats of their own.
        ("GET", "/api/chat/slots/{slot}/crew-workers"),
        ("GET", "/api/chat/slots/{slot}/crew-timeline"),
        ("POST", "/api/chat/slots/{slot}/crew-workers/{worker}/steer"),
        ("POST", "/api/chat/slots/{slot}/crew-workers/{worker}/approve"),
        ("GET", "/api/chat/slots/{slot}/crew-workers/{worker}/recap"),
        ("GET", "/api/chat/slots/{slot}/crew-workers/search"),
        ("POST", "/api/chat/slots/{slot}/crew-workers/pause"),
        ("POST", "/api/chat/slots/{slot}/crew-workers/resume"),
    }
)

#: Route families whose every member looks other chats up: an agent's session control, the
#: work ledger and its board, the session reads across crews, and the desktop agent's look at
#: the person's sessions.
EVERY_CHAT_FAMILIES = (
    "/api/desktop-agent-sessions/",
    "/api/session-control/",
    "/api/work-ledger",
    "/api/crew-board",
    "/api/crew-sessions/",
)

#: Reads that name a chat in ``?slot=`` and have an answer when it has no slot, so none of
#: them is refused for a chat that is not back. The slash menu and an ``@kb`` search wait for
#: it themselves, then give the base menu and what every chat may read. The others look the
#: name up in what was recorded about it, or in its live session.
ANSWERED_WITHOUT_THE_CHAT: frozenset[str] = frozenset(
    {
        "/api/slash-commands",
        "/api/knowledge/search-for-context",
        "/api/effort-levels",
        "/api/mcp/active",
        "/api/guide/pending",
        "/api/cards/pending",
        "/api/usage/turns",
        "/api/telemetry/context-trace",
        "/api/telemetry/prompt-as-sent",
    }
)

#: What a client is told to wait before it asks again.
ASK_AGAIN = {"Retry-After": "5"}
#: On a change that waits for its chat: when it came in (``late_press.arrive``).
WAITS_SINCE_KEY = "tab_waits.waits_since"

#: How long the one read that says whose chat an app names may take.
_OWNER_READ_SECONDS = 2.0


def session_loading() -> web.Response:
    """The answer for a saved chat the startup restore did not bring back in time.

    Nothing was done, and the chat is there: the caller asks again.
    """
    return web.json_response(
        {"error": "Session is still loading", "code": "session_loading"},
        status=409,
        headers=ASK_AGAIN,
    )


def stopped_before_start() -> web.Response:
    """The answer for a message whose chat was stopped while it waited for the restore.

    Nothing was done, as for :func:`session_loading`, but the caller does not ask again.
    """
    return web.json_response(
        {"error": str(owed_tabs.StoppedBeforeStart()), "code": "stopped_before_start"}, status=409
    )


def sessions_loading() -> web.Response:
    """The same answer for a request that needs every chat. An agent reads this text."""
    return web.json_response(
        {
            "error": "Sessions are still loading. Try again in a few seconds.",
            "code": "session_loading",
        },
        status=409,
        headers=ASK_AGAIN,
    )


def loading_answer(request: web.Request) -> web.Response:
    """What *request* is told when its handler met ``owed_tabs.ChatStillLoading``."""
    from kiro_crew.dashboard.crew_api_errors import is_crew_api_path

    return _crew_api_loading(request) if is_crew_api_path(request.path) else session_loading()


def _crew_api_loading(request: web.Request) -> web.Response:
    from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for

    return contract_error(
        503,
        "instance_unavailable",
        "The sessions are still loading.",
        request_id_for(request),
        headers=ASK_AGAIN,
    )


def _line_names_app(log: Any, key: str, app: str) -> bool:
    """Whether the saved chat *key* records *app* as its owner. BLOCKING."""
    from kiro_crew.dashboard.chat_utils import _history_key_for

    try:
        meta, readable = log.get_metadata_status(_history_key_for(key))
    except (OSError, ValueError):
        return False
    return readable and app_owns_transcript_meta(meta, app)


async def wait_for_chat(
    state: DashboardState, key: str, timeout: float, *, app: str = "", act: Act = "read"
) -> owed_tabs.Outcome:
    """:func:`owed_tabs.wait_for_tab` for a request made by *app*, ``""`` for anybody else.

    For an app whose chat this is not, ``absent`` at once: the caller then answers as it
    does for a name that never existed. Whatever is not a read waits in the chat's line
    (:func:`owed_tabs.wait_in_line`), and a stop first drops the messages in it.
    """
    if app and key not in getattr(state, "_slots", ()):
        log = getattr(state, "conversation_log", None)
        if not log or not owed_tabs.may_come_back(state, key):
            return owed_tabs.ABSENT
        try:
            own = await asyncio.wait_for(
                asyncio.to_thread(_line_names_app, log, key, app), _OWNER_READ_SECONDS
            )
        except asyncio.TimeoutError:
            own = False
        if not own:
            return owed_tabs.ABSENT
    if act == "read":
        return await owed_tabs.wait_for_tab(state, key, timeout)
    if act == "stop":
        owed_tabs.stop(state, key)
    return await owed_tabs.wait_in_line(state, key, timeout, message=act == "message")


async def until_free(state: DashboardState, key: str, *, app: str = "") -> None:
    """:func:`owed_tabs.until_not_owed` for a request made by *app* about to build chat *key*.

    Waits as a change does. Once the restore has ended nobody else builds the chat, so one it
    could not read is the caller's to try.
    """
    outcome = await wait_for_chat(state, key, owed_tabs.CHANGE_WAIT_SECONDS, app=app)
    if outcome == owed_tabs.LOADING and not owed_tabs.over(state):
        raise owed_tabs.ChatStillLoading()


def _is_agent(request: web.Request) -> bool:
    """Whether the internal secret, not a person or an app, admitted *request*."""
    return "app" not in request or request.get("internal_auth") is True


def _reads(request: web.Request) -> bool:
    return request.method in ("GET", "HEAD")


async def hold_for_chat(
    request: web.Request, *keys: str, act: Act | None = None
) -> web.Response | None:
    """Hold *request* until the chats *keys* are back; the refusal to send when one is not in
    time. They share one wait.

    For a handler that learns the chat's name itself. Call it after the handler's own
    checks on the caller and before its first look at the slot. *act* is told apart by the
    request's method when it is not given.

    A Bot's tool waits as long for a name that exists as for one that does not: until every
    chat is back. Its handler then answers alike for a missing chat and one it may not touch.
    """
    state = request.app.get("state")
    named = [key for key in keys if key]
    if state is None or not named:
        return None
    missing = [key for key in named if owed_tabs.may_come_back(state, key)]
    if not missing and owed_tabs.over(state):
        return None
    if request.get(MEMBER_CHAT_PRINCIPAL_KEY):
        return await hold_for_every_chat(state)
    does: Act = act or ("read" if _reads(request) else "change")
    if missing and does != "read":
        # Imported here: the first page of a start is answered by reads, without this module.
        from kiro_crew.dashboard import late_press

        request[WAITS_SINCE_KEY] = late_press.arrive()
    patient = does == "read" and not _is_agent(request)
    loop = asyncio.get_running_loop()
    until = loop.time() + (
        owed_tabs.OPEN_WAIT_SECONDS if patient else owed_tabs.CHANGE_WAIT_SECONDS
    )
    for key in missing:
        left = max(0.0, until - loop.time())
        outcome = await wait_for_chat(state, key, left, app=request.get("app", "") or "", act=does)
        if outcome == owed_tabs.LOADING:
            return session_loading()
        if outcome == owed_tabs.STOPPED:
            return stopped_before_start()
    return None


def bot_thread(slug: str, name: str) -> str:
    """The thread of the Bot *slug*, or of the one called *name*; ``""`` for none. BLOCKING."""
    from kiro_crew import members

    try:
        binding = members.read_dm_binding(slug or members.member_slug(name))
    except members.MemberSlugError:
        return ""
    return str(binding.get("slot_key") or "") if binding else ""


async def hold_for_bot(
    request: web.Request, slug: str = "", *, name: str = ""
) -> web.Response | None:
    """:func:`hold_for_chat` for a Bot's thread. Reads nothing once every chat is back."""
    state = request.app.get("state")
    if state is None or (owed_tabs.over(state) and not owed_tabs.any_unread(state)):
        return None
    return await hold_for_chat(request, await asyncio.to_thread(bot_thread, slug, name))


async def hold_for_every_chat(
    state: DashboardState, *, however_long: bool = False
) -> web.Response | None:
    """Hold a request that acts on every chat; the refusal when some are still missing.

    *however_long* it takes, only a restore that stopped or failed refuses it."""
    limit = None if however_long else owed_tabs.CHANGE_WAIT_SECONDS
    return None if await owed_tabs.wait_for_all(state, limit) else sessions_loading()


async def hold_for_chats(state: DashboardState, keys: Iterable[str]) -> web.Response | None:
    """Hold a request that acts on the chats *keys*; the refusal when one is still missing.

    Once the restore has ended a chat it could not read holds nobody: the others go on.
    """
    if owed_tabs.over(state):
        return None
    wait = owed_tabs.CHANGE_WAIT_SECONDS
    outcomes = await asyncio.gather(*(owed_tabs.wait_for_tab(state, key, wait) for key in keys))
    return sessions_loading() if owed_tabs.LOADING in outcomes else None


async def crew_api_hold(request: web.Request) -> web.Response | None:
    """:func:`hold_for_every_chat` for a Crew API route, in that API's own error shape."""
    state = request.app.get("state")
    if state is None or await owed_tabs.wait_for_all(state, owed_tabs.CHANGE_WAIT_SECONDS):
        return None
    return _crew_api_loading(request)


async def crew_api_find(
    request: web.Request, find: Callable[[], Awaitable[_Found | None]]
) -> tuple[_Found | None, web.Response | None]:
    """What *find* finds for a Crew API route that names one chat, or the refusal to send.

    An id does not say which saved chat it is, so one that no open chat has waits for all of
    them. A chat that is open, a new one that was just made included, waits for none.
    """
    found = await find()
    state = request.app.get("state")
    if found is not None or state is None or owed_tabs.over(state):
        return found, None
    if (loading := await crew_api_hold(request)) is not None:
        return None, loading
    return await find(), None


def _asks_for_the_list(request: web.Request, canonical: str) -> bool:
    return _reads(request) and canonical == _LIST_ROUTE


def _needs_every_chat(request: web.Request, canonical: str) -> bool:
    if _asks_for_the_list(request, canonical):
        # Without the parameter nothing in a short answer tells a reader that it is short.
        short = request.query.get("partial") == "1"
        return not short or _is_agent(request) or bool(request.get("app", ""))
    method = "GET" if request.method == "HEAD" else request.method
    return (method, canonical) in EVERY_CHAT_ROUTES or canonical.startswith(EVERY_CHAT_FAMILIES)


@contextlib.contextmanager
def shown(request: web.Request, canonical: str) -> Iterator[None]:
    """*request* is served inside this block. A person's page that opens a chat meanwhile is
    named to the restore, which lets its answer out before it goes on
    (:func:`screen_restore.answers_are_out`)."""
    state = request.app.get("state")
    opens = request.method == "GET" and canonical == _CHAT_ROUTE
    if state is None or not opens or _is_agent(request) or owed_tabs.over(state):
        yield
        return
    from kiro_crew.dashboard import screen_restore

    with screen_restore.reading(state, request.match_info.get("slot", "")):
        yield


async def hold_routed(
    request: web.Request, canonical: str, slot_param: str | None
) -> web.Response | None:
    """Hold *request* for the chats its route says it needs; ``None`` to go on.

    *canonical* is the route's template and *slot_param* the match-info key that names the
    chat in a per-slot route.
    """
    state = request.app.get("state")
    if state is None:
        return None
    # An app that names a chat is judged on that chat alone (:func:`wait_for_chat`).
    app_names_a_chat = slot_param is not None and bool(request.get("app", ""))
    if not app_names_a_chat and _needs_every_chat(request, canonical):
        patient = _asks_for_the_list(request, canonical) and not _is_agent(request)
        refused = await hold_for_every_chat(state, however_long=patient)
        if refused is not None:
            return refused
    if slot_param is None:
        if canonical in ANSWERED_WITHOUT_THE_CHAT:
            return None
        return await _hold_for_queried_chat(request)
    # What the route does to the chat: "" for the chat itself, "stop", "side/open".
    asked = "".join(canonical.split("/", 5)[5:])
    act: Act | None = None
    if not _reads(request):
        act = "stop" if asked == "stop" else "message" if asked in _TURN_STARTERS else "change"
    return await hold_for_chat(request, request.match_info.get(slot_param, ""), act=act)


async def _hold_for_queried_chat(request: web.Request) -> web.Response | None:
    """:func:`hold_for_chat` for a read whose ``?slot=`` names a chat, made by the owner's
    dashboard.

    The checkpoint admits nobody on such a route, and this runs before the handler's own
    check on the caller: anybody else waits only where the handler asks for it.
    """
    # A socket opened for a chat says itself that the chat is not there yet.
    if not _reads(request) or "Upgrade" in request.headers:
        return None
    name = request.query.get("slot", "").strip()
    if not name or not owed_tabs.may_come_back(request.app["state"], name):
        return None
    # circular import: the handlers package reaches back into slot_ownership
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

    return await hold_for_chat(request, name) if is_owner_dashboard_request(request) else None
