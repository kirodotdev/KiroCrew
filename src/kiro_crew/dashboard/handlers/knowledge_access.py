"""The helpers the Knowledge Library routes share: the SEL audit, and the app's store,
pipeline and task registry.

Every knowledge route, read or write, calls ``require_owner_for_dashboard_caller`` first:
the library is the owner's, and a disclosed document cannot be taken back. That check
gates dashboard-user requests (``app == ""``) only. An app token (the Notes app declares
``/api/knowledge``) stays confined to its manifest's declared paths by
``_enforce_app_scope``, and an ``X-Internal-Secret`` loopback caller is admitted on the
secret itself.

Served through :mod:`kiro_crew.dashboard.handlers.knowledge`, which callers and tests import
and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import (  # noqa: F401 -- the knowledge facade serves both
    require_owner_dashboard_request,
    require_owner_for_dashboard_caller,
)
from kiro_crew.knowledge import audience
from kiro_crew.knowledge.audience import KnowledgeReader
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.dashboard.handlers.knowledge")


def _sel_log(tool: str, **kwargs: object) -> None:
    """Emit SEL audit event for knowledge API mutations."""
    sel().log_tool_invocation(
        session_key="dashboard",
        agent="knowledge-api",
        tool_name=f"knowledge.{tool}",
        outcome=str(kwargs.pop("outcome", "completed")),
        resources=str(kwargs) if kwargs else "",
    )


def refusal(tool: str, code: str, error: str, status: int = 403, **fields: object) -> web.Response:
    """The refusal a knowledge route returns, after one ``denied`` SEL event.

    The event names the operation, the fixed *code* and *fields* (ids only), so the
    operator can tell a policy refusal from a failure. It never carries the message.
    A log that cannot be written does not turn the refusal into an error.
    """
    try:
        _sel_log(tool, outcome="denied", code=code, **fields)
    except Exception:
        logger.warning("knowledge: could not audit the %s refusal of %s", code, tool)
    return web.json_response({"error": error, "code": code}, status=status)


async def _audited_write(fn, *, event: str, fields=None):
    """Run a store write and its audit line in ONE worker take.

    A client disconnect cancels the handler at its ``await``, so an audit line
    written after the worker returned is dropped for a mutation that already
    committed. Emitting it inside the worker closes that window: the thread runs
    to completion regardless of the coroutine's fate, and SEL writes are
    lock-guarded, so writing from a worker is safe. ``delete_item`` and
    ``import_bundle`` use the same shape inline.

    *fn* is the whole call (bind arguments with ``functools.partial``) and
    *fields* is the audit payload. A record naming something the write produced,
    such as a new source id, does not fit that shape: those callers audit from
    their own sync helper instead (``_create_source_audited``). Returns whatever
    *fn* returned.
    """

    def _write_and_audit():
        result = fn()
        _sel_log(event, **(fields or {}))
        return result

    return await asyncio.to_thread(_write_and_audit)


async def knowledge_reader(request: web.Request) -> KnowledgeReader:
    """Who is reading the library, from the caller's own identity.

    An ``X-Internal-Secret`` caller (an agent's MCP tool) is read from the
    session its signed record proves: a bot's session reads Global plus that
    bot's own, any other session reads Global. A session the gateway cannot
    vouch for, or no session at all, reads Global too. An app token reads Global.
    Only the owner's dashboard reads every source. Nothing the agent passes
    takes part.
    """
    from kiro_crew.dashboard.handlers._shared import member_request_scope

    if request.get("internal_auth") is True:
        scope = await member_request_scope(request)
        execution = scope.execution if scope.verified else None
        member = execution.member_id if execution is not None else None
        if member and await _grant_withholds_memory(_grant_of(request.get("app"))):
            member = None
        return audience.for_member(member)
    if request.get("app") != "":
        return audience.GLOBAL_ONLY
    return audience.OWNER


def _grant_of(app: object) -> str:
    """The app grant id a session's ``app`` names, or ``""``."""
    from kiro_crew.dashboard.crew_api_app_turn import grant_of_request

    return grant_of_request({"app": app})


async def _grant_withholds_memory(grant_id: str) -> bool:
    """Whether app grant *grant_id*'s session may not read the Bot's memory.

    A grant whose memory setting is ``none`` runs its session without the Bot's
    memory, so it reads Global documents only, not the Bot's own. ``read`` and
    ``read_write`` read them. A grant that cannot be read withholds them; no
    grant (``""``) withholds nothing.
    """
    if not grant_id:
        return False
    from kiro_crew.dashboard import local_authorization as la

    try:
        setting = await asyncio.to_thread(
            lambda: la.gateway_local_authorization().memory_setting(grant_id)
        )
    except Exception:
        return True
    return setting not in ("read", "read_write")


async def destination_reader(request: web.Request, slot: str | None) -> KnowledgeReader:
    """The reader a chat's own agent is, for a search whose result goes into that chat.

    The owner's ``@kb`` picker puts a document into one chat's next turn, so it
    searches what that chat's agent may read: Global plus the chat's bot's own,
    or Global only for a chat that is no bot's, whose grant withholds the bot's
    memory, that is not open (a new chat before its first send), or whose
    record cannot be read. ``slot`` is None only for a search that goes into
    no chat (the palette), which reads as the caller. Another caller keeps its
    own reader: a slot never widens what it reads.
    """
    reader = await knowledge_reader(request)
    if not reader.owner or slot is None:
        return reader
    if not slot:
        return audience.GLOBAL_ONLY
    from kiro_crew.dashboard import tab_waits
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.state import _normalize_slot_key
    from kiro_crew.execution_context import ExecutionContext, read_session_execution

    # Right after a restart the chat may still be on its way back.
    await tab_waits.hold_for_chat(request, _normalize_slot_key(slot))
    state = request.app.get("state")
    live = state.get_slot(_normalize_slot_key(slot)) if state is not None else None
    if live is None:
        return audience.GLOBAL_ONLY

    def _execution() -> ExecutionContext | None:
        try:
            return read_session_execution(slot_history_key(live))
        except (OSError, ValueError):
            return None

    execution = await asyncio.to_thread(_execution)
    member = execution.member_id if execution is not None else None
    grant = _grant_of(execution.app) if execution is not None else ""
    if member and await _grant_withholds_memory(grant):
        member = None
    return audience.for_member(member)


async def knowledge_writer(request: web.Request) -> tuple[str | None, web.Response | None]:
    """The bot an agent's document is for, or a refusal when the session is unproven.

    Reads fail closed to Global; a write must not. A tool call that names a
    session the gateway cannot vouch for is refused, so a bot's document never
    lands in the Global row because its identity could not be read. A local
    grant's session is checked for ``read_write`` here, where the audience is
    decided, and refused without it: a grant lost since the route's first check
    refuses the write instead of making the reader Global.
    """
    from kiro_crew.dashboard.crew_api_app_turn import knowledge_document_refusal
    from kiro_crew.dashboard.handlers._shared import member_request_scope

    if request.get("internal_auth") is not True:
        reader = await knowledge_reader(request)
        return reader.member_id, None
    scope = await member_request_scope(request)
    if scope.session and not scope.verified:
        return None, refusal(
            "agent_document.add",
            "member_identity_unavailable",
            "This chat's identity could not be read; nothing was added.",
            status=409,
        )
    if (grant_denied := await knowledge_document_refusal(request)) is not None:
        return None, grant_denied
    # The grant allows memory, so the member is the session's own, read once.
    execution = scope.execution if scope.verified else None
    member = execution.member_id if execution is not None else None
    if member is None and _grant_of(request.get("app")):
        # A grant's session runs for one Bot: without it the document is refused, not Global.
        return None, refusal(
            "agent_document.add",
            "member_identity_unavailable",
            "This chat's identity could not be read; nothing was added.",
            status=409,
        )
    return member, None


def audience_bot_names() -> dict[str, str]:
    """Each bot's member id and the name the page shows for it.

    Blocking (it reads the config), so callers run it off the loop. A bot with
    no member id is left out: its sessions read Global only, so no source can
    be for it alone.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    names: dict[str, str] = {}
    for name, agent in KiroCrewConfig.load().agents.items():
        member_id = audience.bot_member_id(getattr(agent, "member_id", None))
        if member_id:
            names[member_id] = name
    return names


def audience_bot_choices() -> list[dict[str, str]]:
    """The bots a source can be for, as the page's picker lists them: name and label."""
    from kiro_crew.config.loader import KiroCrewConfig

    choices = []
    for name, agent in KiroCrewConfig.load().agents.items():
        if audience.bot_member_id(getattr(agent, "member_id", None)):
            label = (getattr(agent, "display_name", "") or "").strip() or name
            choices.append({"name": name, "label": label})
    return sorted(choices, key=lambda c: c["label"].casefold())


async def requested_audience(
    request: web.Request, body: dict
) -> tuple[str | None, web.Response | None]:
    """The member id a page request's ``audience_bot`` names, or None for Global.

    The page names a bot by the name it shows; the row stores the bot's member
    id, which a rename does not change. A name that is not a bot with an id is
    refused, so a source can never be for a bot that is not there. Only the
    owner's dashboard names an audience: an app or an agent's tool that could
    would put a document in front of one bot that no other bot sees.
    """
    wanted = body.get("audience_bot")
    if wanted is None or wanted == "":
        return None, None
    if request.get("internal_auth") is True or request.get("app"):
        return None, refusal(
            "audience.select", "audience_owner_only", "Only the owner picks whom a source is for."
        )
    if not isinstance(wanted, str):
        return None, web.json_response(
            {"error": "audience_bot must be a bot name", "code": "invalid_audience"}, status=400
        )
    names = await asyncio.to_thread(audience_bot_names)
    for member_id, name in names.items():
        if name == wanted:
            return member_id, None
    return None, web.json_response(
        {
            "error": f"{wanted} cannot have its own documents. Pick another bot, or Global.",
            "code": "invalid_audience",
        },
        status=400,
    )


#: The ``audience`` query value of the page's Global view. A bot name is letters,
#: digits, ``-``, ``_`` and ``.`` and starts with a letter or digit
#: (``validation_parts.input_bounds``), so no bot can be named this.
GLOBAL_VIEW = ":global"


async def page_view_member(
    request: web.Request,
) -> tuple[tuple[bool, str | None] | None, web.Response | None]:
    """The page's audience picker: None for every source, else ``(True, member_id)``.

    ``?audience=`` absent shows every source; ``global`` the Global ones
    (member id None); a bot's name only that bot's own.
    """
    wanted = request.query.get("audience", "")
    if not wanted:
        return None, None
    member_id = None
    if wanted != GLOBAL_VIEW:
        member_id, refusal = await requested_audience(request, {"audience_bot": wanted})
        if refusal is not None:
            return None, refusal
    return (True, member_id), None


async def caller_scope(request: web.Request) -> audience.Scope:
    """What a page route leaves out for this caller, whatever it asks.

    Leaves nothing out for the owner's dashboard. An app token reads Global
    only; an agent's tool reads Global plus its own bot's (``knowledge_reader``).
    No source id is read here: each statement reads the hidden sources itself
    (``knowledge/audience.py``).
    """
    if request.get("internal_auth") is not True and not request.get("app"):
        return audience.EVERYTHING
    return audience.scope_for(await knowledge_reader(request))


async def page_scope(request: web.Request) -> tuple[audience.Scope, web.Response | None]:
    """``caller_scope`` narrowed by the page's audience picker."""
    scope = await caller_scope(request)
    view, refusal = await page_view_member(request)
    if refusal is not None:
        return scope, refusal
    return (scope if view is None else scope.with_view(view[1])), None


async def caller_hides_source(request: web.Request, source_id: str | None) -> bool:
    """Whether *source_id* is a source this caller may not read."""
    scope = await caller_scope(request)
    if not scope or not source_id:
        return False
    store = _store(request)
    # ``store.db`` is per thread, so it is read inside the worker.
    return await asyncio.to_thread(lambda: scope.hides_source(store.db, source_id))


def _not_found() -> web.Response:
    return web.json_response({"error": "not found", "code": "not_found"}, status=404)


async def hidden_item_refusal(
    request: web.Request, item_id: str, absent=_not_found
) -> web.Response | None:
    """The route's own reply for an absent item, for an item the caller may not read.

    *absent* builds that reply, so a hidden id cannot be told from a missing one.
    """
    scope = await caller_scope(request)
    if not scope:
        return None
    store = _store(request)
    if await asyncio.to_thread(lambda: audience.item_is_hidden(store.db, item_id, scope)):
        return absent()
    return None


async def hidden_source_refusal(
    request: web.Request, source_id: str, absent=_not_found
) -> web.Response | None:
    """The route's own reply for an absent source, for a source the caller may not read."""
    if await caller_hides_source(request, source_id):
        return absent()
    return None


def _store(request: web.Request):
    return request.app["state"].knowledge_store


def _pipeline(request: web.Request):
    return request.app.get("knowledge_pipeline")


def _task_registry(app: web.Application, key: str) -> set:  # type: ignore[type-arg]
    """The strong-reference set that keeps detached tasks alive under *key*.

    ``setup_knowledge_routes`` seeds both registries while the app is still
    mutable, so on a running server this is a plain read. The create branch
    exists for an ``Application`` that skipped registration (a handler driven
    directly, before any runner froze it); on a frozen app it would be the
    deprecated post-start write, which is exactly what seeding at registration
    avoids.
    """
    tasks = app.get(key)
    if tasks is None:
        tasks = set()
        app[key] = tasks
    return tasks


def _track_scan_task(app: web.Application, task: asyncio.Task) -> None:  # type: ignore[type-arg]
    """Keep strong reference to scan task and log exceptions."""
    tasks = _task_registry(app, "_scan_tasks")
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    task.add_done_callback(
        lambda t: (
            logger.exception("scan_source failed", exc_info=t.exception())
            if not t.cancelled() and t.exception()
            else None
        )
    )
