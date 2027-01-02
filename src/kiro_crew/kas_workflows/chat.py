"""KAS's own workflow surface in dashboard chats (``agent.kas_workflows``).

KAS offers a session its model-facing workflow surface -- ``run_workflow``,
``inspect_workflow``, ``update_workflow``, the ``/workflow-*`` commands, the
``wf-*`` step agents and its orchestrator steering -- only when that session is
started with ``_meta.kiro.settings.workflows.enabled: true`` on ``session/new``
or ``session/load``. Nothing process-wide turns it on.

Kiro Crew turns it on for one kind of session only: a DASHBOARD chat, and only
while the operator has opted in. Every other tenant of a KAS process (a
sub-agent, a cron turn, a task-runner step) keeps the surface off, because KAS's
steering tells the model to hand substantive work to workflows, and a headless
worker that did so would start runs nobody is watching.

A run such a chat's model starts is parented by the chat's own session, so it
belongs to that chat (:meth:`KasWorkflowRouter.slot_of`, through the session the
chat's turn named, :meth:`KasWorkflowRouter.note_chat_session`) and it joins the
same run list, approvals and reconnect path as a run the dashboard launched.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from typing import Any, NamedTuple

from kiro_crew import platform_compat
from kiro_crew.agent_sdk.tool_search import _kas_pattern_matches

logger = logging.getLogger(__name__)

#: The one gateway setting that opts dashboard chats in (``agent.kas_workflows``),
#: read through the shared :func:`kiro_crew.kas_workflows.engine.kas_workflows_enabled`
#: gate so the backend-is-Kiro-Agent half is applied too.
CONFIG_PATH = "agent.kas_workflows"


def chat_workflows_enabled() -> bool:
    """Whether a dashboard chat starts with KAS's workflow surface on. Off on any doubt.

    The single gate: the backend is Kiro Agent, ``agent.kas_workflows`` is on, AND
    the dashboard has installed the router's turn starter, the wiring that answers
    a run's steps and observes its end (:func:`dashboard_wired`). Without that
    wiring a run could only be refused step by step, so the switch changes nothing.
    """
    try:
        from kiro_crew.config import live
        from kiro_crew.kas_workflows.engine import kas_workflows_enabled

        cfg = live.snapshot()
        if cfg is None:
            from kiro_crew.config import KiroCrewConfig

            cfg = KiroCrewConfig.load()
        return kas_workflows_enabled(cfg) and dashboard_wired()
    except Exception:  # noqa: BLE001 -- an unreadable config leaves the surface off
        logger.debug("kas_workflows unreadable; treating it as off", exc_info=True)
        return False


def dashboard_wired() -> bool:
    """Whether the dashboard installed the router's turn starter, read on every call."""
    from kiro_crew.kas_workflows import router as router_mod

    return router_mod.turn_starter_installed()


#: The gateway start's task that installs the router's turn starter, while it may
#: still run (:func:`note_dashboard_wiring`); None in a process that has none.
_DASHBOARD_WIRING: asyncio.Future[Any] | None = None


def note_dashboard_wiring(install: asyncio.Future[Any] | None) -> None:
    """Record *install*, the gateway start's task that installs the router's turn starter.

    :func:`wants_workflows` waits for it, so a chat whose session starts while the
    task runs reads :func:`dashboard_wired` after the install, as one that starts
    later does.
    """
    global _DASHBOARD_WIRING
    _DASHBOARD_WIRING = install


def is_plan_handoff(harness_tool_id: str) -> bool:
    """Whether a chat permission request is KAS's workflow plan handoff.

    The chat's model can hand a run the definition it saved
    (``update_workflow`` with a ``workflowRef``); KAS then asks the chat to
    approve the plan, stamping the request ``_meta.kiro.toolId:
    "update_workflow"`` (read into ``AcpEvent.harness_tool_id``). Approving a
    plan is the person deciding what the run does next, so an interactive or
    read-only approval mode asks them. Under YOLO, ``auto`` or Trust the plan goes
    ahead like any other request (:func:`kiro_crew.person_ask.held_past_trust`).
    """
    from kiro_crew.kas_workflows import wire

    return harness_tool_id == wire.TOOL_UPDATE_WORKFLOW


def needs_a_person(event: Any) -> bool:
    """Whether this chat permission request is a Kiro Agent plan approval.

    :func:`is_plan_handoff` decides.

    The chat path asks it like any other request, and a live YOLO or Trust all
    tools answers it. The chat model's own questions arrive as ``_kiro/userInput``
    and are answered by the elicitation path (``acp.elicitation``), not here.
    """
    return is_plan_handoff(str(getattr(event, "harness_tool_id", "") or ""))


def is_chat_session_key(session_key: str) -> bool:
    """Whether *session_key* names a dashboard chat (not a worker or a channel)."""
    from kiro_crew.validation import infer_use_case

    return bool(session_key) and infer_use_case(session_key) == "dashboard"


def _chat_id(session_key: str) -> str:
    """One spelling per chat: callers carry both ``chat-…`` and ``dashboard:chat-…``."""
    return session_key.removeprefix("dashboard:")


async def wants_workflows(session_key: str) -> bool:
    """Whether a KAS session owned by *session_key* asks to start with workflows on.

    Asking changes no record: the session start decides whether its agent allows the
    tools and its runtime can route the runs, and changes the record only once KAS
    accepted the session (:func:`note_workflow_chat`, :func:`forget_workflow_chat`),
    so a re-inject that keeps the running session keeps what that session has.
    Async because the config fallback reads disk: the caller is on the event loop,
    inside a session start. A session that starts while the gateway installs the
    router's turn starter waits for that install first (:func:`note_dashboard_wiring`).
    """
    if not is_chat_session_key(session_key):
        return False
    wiring = _DASHBOARD_WIRING
    if wiring is not None and not wiring.done():
        await asyncio.wait({wiring})
    return await asyncio.to_thread(chat_workflows_enabled)


def forget_workflow_chat(session_key: str, session_id: str) -> None:
    """Forget that *session_key*'s KAS session *session_id* has workflows on, or can be switched.

    Called by a session load KAS accepted with them off and no workflow tool names,
    so :func:`has_kas_workflows` and :func:`takes_workflow_switch` answer no for it.
    """
    digest = _session_key_of(session_id)
    for record in (_ENABLED_CHATS, _SWITCHABLE_CHATS, _UNSETTLED_CHATS):
        if record.get(digest) == _chat_id(session_key):
            del record[digest]


def note_workflow_chat(session_key: str, session_id: str) -> None:
    """Record that *session_key*'s chat now runs on KAS session *session_id*, with workflows on.

    Called by a session start or load once KAS accepted a frame that turned them on,
    and by the switch once KAS accepted ``workflows: "on"`` for that session.
    """
    _keep(_ENABLED_CHATS, session_key, session_id)
    _keep(_SWITCHABLE_CHATS, session_key, session_id)
    _UNSETTLED_CHATS.pop(_session_key_of(session_id), None)


def note_switchable_chat(session_key: str, session_id: str) -> None:
    """Record that *session_key*'s chat runs on KAS session *session_id* with workflows off.

    The session's agent list names the workflow tools, so ``set_config_option``
    with ``workflows`` can turn them on from its next turn. Called by a session
    start or load KAS accepted with the names and workflows off, and by the switch
    once KAS accepted ``workflows: "off"`` for that session.
    """
    _ENABLED_CHATS.pop(_session_key_of(session_id), None)
    _keep(_SWITCHABLE_CHATS, session_key, session_id)
    _UNSETTLED_CHATS.pop(_session_key_of(session_id), None)


def note_unsettled_switch(session_key: str, session_id: str) -> None:
    """Record that a ``workflows`` set on *session_key*'s KAS session *session_id* failed.

    KAS may have applied a set whose answer never came, so the record cannot say
    what the session has: :func:`switch_unsettled` answers yes for that session, and
    the switch is sent to it again even where the record agrees, until a start, a
    load or a set KAS answered records the session anew.
    """
    _keep(_UNSETTLED_CHATS, session_key, session_id)


def switch_unsettled(session_key: str, provider: Any) -> bool:
    """Whether *provider*, *session_key*'s live session, had a ``workflows`` set fail.

    True for the very KAS session :func:`note_unsettled_switch` named, until a start,
    a load or an answered set records it again.
    """
    from kiro_crew.kas_workflows.router_base import session_binding

    binding = session_binding(provider)
    if binding is None or not session_key:
        return False
    return _UNSETTLED_CHATS.get(_session_key_of(binding[1])) == _chat_id(session_key)


def _keep(record: dict[str, str], session_key: str, session_id: str) -> None:
    """Put *session_id* last in *record* with its chat, dropping the oldest past the bound."""
    digest = _session_key_of(session_id)
    record.pop(digest, None)
    record[digest] = _chat_id(session_key)
    while len(record) > _MAX_ENABLED_CHATS:
        record.pop(next(iter(record)))


def takes_workflow_switch(session_key: str, provider: Any) -> bool:
    """Whether *provider*, *session_key*'s live session, can be switched with ``workflows``.

    True only for the very KAS session whose agent list was sent the workflow tool
    names (:func:`note_workflow_chat`, :func:`note_switchable_chat`): KAS places no
    tool a custom agent's list does not name, so a set on any other session changes
    nothing the model sees.
    """
    from kiro_crew.kas_workflows.router_base import session_binding

    binding = session_binding(provider)
    if binding is None or not session_key:
        return False
    return _SWITCHABLE_CHATS.get(_session_key_of(binding[1])) == _chat_id(session_key)


def has_kas_workflows(session_key: str, provider: Any) -> bool:
    """Whether *provider*, *session_key*'s live session, has KAS's workflow tools.

    True only while it runs on a harness that brings the engine (``session_binding``)
    as the very session KAS last accepted workflows on for, at a start, a load or a
    switch (:func:`note_workflow_chat`), so it has the tools from its next turn on. A
    chat moved to another harness or onto another session answers no. In memory, by
    design: a gateway restart starts every chat's session again, and that start
    records the answer anew.
    """
    from kiro_crew.kas_workflows.router_base import session_binding

    binding = session_binding(provider)
    return binding is not None and started_with_workflows(session_key, binding[1])


def started_with_workflows(session_key: str, session_id: str) -> bool:
    """Whether KAS session *session_id* of *session_key*'s chat was last started, loaded or
    switched with workflows on (:func:`note_workflow_chat`)."""
    if not session_key or not session_id:
        return False
    return _ENABLED_CHATS.get(_session_key_of(session_id)) == _chat_id(session_key)


#: The KAS sessions that have the surface for their next turn, by the digest of the
#: session's id, each with its chat (insertion-ordered, bounded). By session, not by
#: chat: a chat whose project or agent is picked right after it opens can have two
#: starts under way, and the one it does not keep may be accepted last.
_ENABLED_CHATS: dict[str, str] = {}
#: The sessions whose agent list was sent the workflow tool names, so the switch can
#: reach them (keyed and bounded the same way).
_SWITCHABLE_CHATS: dict[str, str] = {}
#: The sessions that had a ``workflows`` set fail, so what they have is not known
#: (keyed and bounded the same way).
_UNSETTLED_CHATS: dict[str, str] = {}
_MAX_ENABLED_CHATS = 1024


def _session_key_of(session_id: str) -> str:
    """A fixed-size key for *session_id*: the engine's id is kept by its digest, never whole."""
    import hashlib

    return hashlib.sha256(session_id.encode("utf-8", "replace")).hexdigest()


#: KAS's chat-pool workflow tools. A custom agent's ``tools`` allowlist filters
#: KAS's native tools too, so an agent that spells its list out (Crew's do) must
#: name these or the setting turns the surface on with nothing in it.
#: ``send_message`` is KAS's own tool, with which the chat reaches a session of
#: its own run, such as a step waiting on its question. Crew's own
#: ``@kirocrew-core/send_message`` notifies the person. The model tells them
#: apart by name: KAS names an MCP tool ``mcp_<server>_<tool>`` (lowercased,
#: dashes as underscores), so it sees Crew's as ``mcp_kirocrew_core_send_message``
#: and KAS's as ``send_message``. ``validate_workflow`` stays for KAS builds that
#: still ship it (newer ones removed it); a listed name KAS lacks enables nothing.
WORKFLOW_CHAT_TOOLS = (
    "run_workflow",
    "inspect_workflow",
    "update_workflow",
    "save_workflow_definition",
    "validate_workflow",
    "send_message",
)


class _StepTool(NamedTuple):
    """One of Kiro Agent's tools, as its matcher sees it: an id and tags."""

    id: str
    #: Its tags in Kiro Agent (``tools/tool-tags.ts``), which an entry also matches.
    tags: tuple[str, ...]


#: The file writers a run's steps use whatever the chat agent's list says: Kiro
#: Agent's step agents carry the shell (:func:`_step_shell`) and file writes. A
#: chat agent whose list grants neither cannot start work it could not do itself.
#: The ids and tags are Kiro Agent's: the file writers tagged ``write``
#: (``fs_write``, ``str_replace``, ``fs_append``, the ones its
#: ``workflow/agent-write-access.ts`` ``FILE_WRITER_PROBE_TOOLS`` counts, plus
#: ``delete_file``). ``code`` is tagged ``write`` too but is not counted: Kiro
#: Agent mounts it only with code intelligence on, so an agent whose only write
#: tool is ``code`` gets no workflows.
_STEP_WRITES = tuple(
    _StepTool(i, ("write", "@builtin"))
    for i in ("fs_write", "str_replace", "fs_append", "delete_file")
)
#: The tool that starts a run (``tools/run-workflow.ts``); a list naming it asks for runs.
_RUN_TOOL = (_StepTool("run_workflow", ("@builtin",)),)
#: The shell's two ids, which Kiro Agent's matcher pairs for an exact entry
#: (``tools/tool-filter.ts`` ``PLATFORM_TOOL_ALIASES``).
_PLATFORM_ALIASES = {"execute_bash": "execute_pwsh", "execute_pwsh": "execute_bash"}


def _step_shell() -> tuple[_StepTool, ...]:
    """The shell Kiro Agent mounts on this platform (``tools/default/execute-bash.ts``).

    ``execute_pwsh`` on Windows, ``execute_bash`` elsewhere, read on every call as
    ``acp.kas_agents`` reads it for a job's shell. A pattern meets only this id and
    its tags; an exact entry of the other id still meets it (:data:`_PLATFORM_ALIASES`).
    """
    shell = "execute_pwsh" if platform_compat.IS_WINDOWS else "execute_bash"
    return (_StepTool(shell, ("shell", "@builtin")),)


def _matches(tool: _StepTool, pattern: str) -> bool:
    """Kiro Agent's ``matchesPattern`` (``tools/tool-filter.ts``): *pattern* against *tool*.

    Tool search's reading of an entry (:func:`_kas_pattern_matches`: a ``*`` or
    ``?`` glob against the id or a tag whole, else the id or a tag exactly), plus
    the shell's id pair for an exact entry. Nothing else: the list read is the
    projected one Kiro Agent filters its tools with.
    """
    return (
        _kas_pattern_matches(pattern, tool.id, tool.tags)
        or _PLATFORM_ALIASES.get(pattern) == tool.id
    )


def agent_allows_workflows(agents: list[dict[str, Any]] | None, active_agent: str) -> bool:
    """Whether *active_agent*'s projected definition in *agents* allows what a run's steps do.

    True for a ``"*"`` list, a list matching ``run_workflow``, or one matching both
    the shell Kiro Agent mounts on this platform (:func:`_step_shell`) and a write
    tool, when no ``excludedTools`` entry matches that shell or
    ``run_workflow`` and at least one write tool is left after them (Kiro Agent's
    filter removes only the tools an exclusion matches); each entry read as Kiro
    Agent's matcher reads it (:func:`_matches`). False for any other list, for a
    definition with no list, and when *agents* holds no definition of
    *active_agent*: such a chat starts with workflows off.
    """
    for definition in agents or ():
        if not isinstance(definition, dict) or definition.get("id") != active_agent:
            continue
        excluded = _entries(definition.get("excludedTools"))
        shell = _step_shell()

        def dropped(tool: _StepTool) -> bool:
            return any(_matches(tool, e) for e in excluded)

        writes = tuple(t for t in _STEP_WRITES if not dropped(t))
        if not writes or any(dropped(t) for t in (*shell, *_RUN_TOOL)):
            return False
        tools = definition.get("tools")
        if tools == "*":
            return True
        entries = _entries(tools)

        def granted(group: tuple[_StepTool, ...]) -> bool:
            return any(_matches(t, e) for e in entries for t in group)

        return granted(_RUN_TOOL) or (granted(shell) and granted(writes))
    return False


def _entries(value: Any) -> list[str]:
    """The string entries of a ``tools`` or ``excludedTools`` *value*; none for a non-list."""
    if not isinstance(value, list):
        return []
    return [e for e in value if isinstance(e, str)]


def with_workflow_tools(
    agents: list[dict[str, Any]] | None, active_agent: str
) -> list[dict[str, Any]] | None:
    """*agents* with KAS's workflow tools added to *active_agent*'s allowlist.

    Copies rather than mutates: the batch is also the record of what the session
    was sent, and other readers hold it. An ``"*"`` allowlist already admits
    them and is left as it is; every other agent in the batch is untouched.
    """
    if not agents:
        return agents
    out: list[dict[str, Any]] = []
    for definition in agents:
        tools = definition.get("tools") if isinstance(definition, dict) else None
        if definition.get("id") == active_agent and isinstance(tools, list):
            missing = [t for t in WORKFLOW_CHAT_TOOLS if t not in tools]
            definition = {**definition, "tools": [*tools, *missing]}
        out.append(definition)
    return out


class WorkflowStart(NamedTuple):
    """What a Kiro Agent session start or load sends for workflows (:func:`workflow_start`)."""

    #: The active agent's list is sent the workflow tool names (:func:`with_workflow_tools`).
    names: bool
    #: The start states workflows on (:func:`workflow_settings`).
    on: bool


#: The runtimes whose engine was found older than the workflows minimum, each named
#: in one warning line.
_FLOOR_WARNED: weakref.WeakSet[Any] = weakref.WeakSet()


async def workflow_start(
    runtime: Any, session_key: str, agents: list[dict[str, Any]] | None, active_agent: str
) -> WorkflowStart:
    """What *runtime*'s start or load of *session_key*'s session sends for workflows.

    A dashboard chat whose agent allows what a run's steps do
    (:func:`agent_allows_workflows`), on an engine at Kiro Crew's minimum
    (``kas_engine_features.engine_switches_workflows``), is sent the workflow tool
    names whatever the switch, so the switch can turn them on later from its next
    turn (``kas_workflows.chat_switch``). It starts with workflows on only while it
    wants them (:func:`wants_workflows`) and the runtime's sink routes runs
    (``workflow_sink.routes_runs``, asked only then, since it may build the router).
    Below the minimum it gets neither, and a chat that wants them is named in one
    warning line per process.
    """
    from kiro_crew.agent_sdk.kas_workflows_driver import engine_switches_workflows, routes_runs

    wants = await wants_workflows(session_key)
    if not is_chat_session_key(session_key) or not agent_allows_workflows(agents, active_agent):
        return WorkflowStart(names=False, on=False)
    harness = getattr(runtime, "_harness", None)
    if not engine_switches_workflows(harness):
        if wants:
            _warn_below_floor(runtime, harness)
        return WorkflowStart(names=False, on=False)
    on = wants and routes_runs(getattr(runtime, "_workflow_sink", None))
    return WorkflowStart(names=True, on=on)


def _warn_below_floor(runtime: Any, harness: Any) -> None:
    """Say once for *runtime*'s process that its engine is too old for workflows."""
    from kiro_crew.agent_sdk.kas_workflows_driver import (
        KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION,
        engine_version_text,
    )

    if runtime in _FLOOR_WARNED:
        return
    _FLOOR_WARNED.add(runtime)
    logger.warning(
        "Kiro Workflows needs Kiro Agent %s or later, and this engine is %s: "
        "its chats start with workflows off",
        ".".join(str(part) for part in KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION),
        engine_version_text(harness),
    )


def note_accepted_start(session_key: str, session_id: str, start: WorkflowStart) -> None:
    """Record what KAS accepted for *session_key*'s session *session_id* (:func:`workflow_start`).

    On: the session has the tools (:func:`note_workflow_chat`). Off with the names:
    the switch can reach it (:func:`note_switchable_chat`). Neither: its record goes
    (:func:`forget_workflow_chat`).
    """
    if start.on:
        note_workflow_chat(session_key, session_id)
    elif start.names:
        note_switchable_chat(session_key, session_id)
    else:
        forget_workflow_chat(session_key, session_id)


def workflow_settings(enabled: bool) -> dict[str, Any]:
    """The ``_meta.kiro.settings`` entry for ``with_client_meta_settings`` (agent_sdk/tool_search).

    Every ``session/new`` and ``session/load`` of a dashboard chat on Kiro Agent
    carries it, ``True`` or ``False``: KAS resolves
    ``workflows?.enabled ?? persisted ?? false``, so a load that stated nothing
    would keep a value saved while the switch was on.
    """
    return {"workflows": {"enabled": enabled}}


async def start_setting(
    runtime: Any, session_key: str, agents: list[dict[str, Any]] | None, active_agent: str
) -> tuple[WorkflowStart, list[dict[str, Any]] | None, dict[str, Any] | None]:
    """What *runtime*'s ``session/new`` for *session_key* sends: ``(start, agents, setting)``.

    *start* is :func:`workflow_start`'s. The agent's allowlist filters KAS's native tools
    too, so *agents* names the workflow tools for *active_agent* whenever the switch could
    turn them on (:func:`with_workflow_tools`). A dashboard chat's start states the
    setting, on or off: KAS saves it on the session record and keeps it on any later load
    that states none. Any other session states nothing (``None``).
    """
    start = await workflow_start(runtime, session_key, agents, active_agent)
    if start.names:
        agents = with_workflow_tools(agents, active_agent)
    setting = workflow_settings(start.on) if is_chat_session_key(session_key) else None
    return start, agents, setting


# ── Editing an earlier message while a run is live (gap 3) ──
#
# A rewind (``dashboard/chat_rewind.py``) discards the chat's provider
# conversation, and that conversation can be the parent session of a workflow
# run the chat launched -- the process driving it. Like the Kiro IDE's
# checkpoint guard, an edit is refused while a run launched at or after the
# edited message is still live (a paused run counts), and allowed with a note
# once every such run has ended: the edit does not undo what the run did.

#: The 409 ``code`` a refused rewind answers with.
REWIND_REFUSED_CODE = "rewind_workflow_running"
REWIND_REFUSED_MESSAGE = (
    "A workflow started from this message or after it is still running. "
    "Stop the workflow before editing this message."
)
REWIND_UNREADABLE_MESSAGE = (
    "Kiro Crew could not check this chat's workflow runs, so the edit was not made. "
    "Try again in a moment."
)


class RunsUnreadable(Exception):
    """The router exists but its rows could not be read: no run can be ruled out."""


def _epoch(value: Any) -> float | None:
    """*value* (ISO-8601 text or epoch seconds) as epoch seconds; None when unreadable."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value:
        return None
    from datetime import datetime, timezone

    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            return float(value)
        except ValueError:
            return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def runs_since(slot_key: str, message_ts: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(live, ended)``: *slot_key*'s runs launched at or after *message_ts*.

    Read from the gateway's router only if it already exists (a gateway that
    never touched Kiro Workflows has none and holds no run). A run whose start
    time or the message's cannot be read counts as launched after it, so an
    unknown is never a reason to let the edit through. Each entry is
    ``{"workflowId", "name"}``, the name redacted and capped here: the router's
    rows are not redacted, and every door answers these entries to the browser.
    Raises :class:`RunsUnreadable` when the router exists but its rows cannot be
    read.
    """
    from kiro_crew.kas_workflows import router as router_mod
    from kiro_crew.kas_workflows import wire
    from kiro_crew.kas_workflows.router_base import _MAX_DISPLAY_CHARS
    from kiro_crew.platform import redact_via_context

    router = getattr(router_mod, "_ROUTER", None)
    if router is None or not slot_key:
        return [], []
    since = _epoch(message_ts)
    live: list[dict[str, Any]] = []
    ended: list[dict[str, Any]] = []
    try:
        rows = router.rows()
    except Exception:  # noqa: BLE001 -- unreadable: the caller must not let the edit through
        logger.warning("KAS run rows unreadable for the rewind guard", exc_info=True)
        raise RunsUnreadable from None
    for row in rows:
        if row.get("slotKey") != _chat_id(slot_key) and row.get("slotKey") != slot_key:
            continue
        created = _epoch(row.get("createdAt"))
        if since is not None and created is not None and created < since:
            continue
        name = redact_via_context(str(row.get("name") or ""))[:_MAX_DISPLAY_CHARS]
        entry = {"workflowId": row.get("workflowId"), "name": name}
        if row.get("status") in wire.TERMINAL_RUN_STATUSES:
            ended.append(entry)
        else:
            live.append(entry)
    return live, ended


def has_unsettled_launch(slot_key: str) -> bool:
    """Whether a launch from *slot_key* may have left a run that :func:`runs_since` cannot name."""
    from kiro_crew.kas_workflows import router as router_mod

    router = getattr(router_mod, "_ROUTER", None)
    return router is not None and router.has_unsettled_launch(_chat_id(slot_key))


def rewind_refusal(slot_key: str, message_ts: Any) -> dict[str, Any] | None:
    """The 409 body refusing a history rewind from *message_ts*, or None to allow it.

    One answer for every route that discards *slot_key*'s conversation from a
    user message on (rewind, edit-resend, regenerate), so no door skips the
    guard. A router whose rows cannot be read refuses too: it cannot say no run
    is live, and the edit is the irreversible half.
    """
    try:
        live, _ended = runs_since(slot_key, message_ts)
    except RunsUnreadable:
        return {
            "error": REWIND_UNREADABLE_MESSAGE,
            "code": REWIND_REFUSED_CODE,
            "runs": [],
        }
    if not live:
        return None
    return {"error": REWIND_REFUSED_MESSAGE, "code": REWIND_REFUSED_CODE, "runs": live}


#: What Crew's ``workflow_run`` answers in a chat whose model has KAS's own tool.
AUTHOR_REDIRECT = (
    "This chat runs on Kiro Agent with its own workflow engine turned on, so new "
    "workflows run there: call run_workflow (Kiro Agent's workflow tool) instead. "
    "Saved Crew workflows still run here with workflow_run(workflow=...)."
)


__all__ = [
    "AUTHOR_REDIRECT",
    "CONFIG_PATH",
    "REWIND_REFUSED_CODE",
    "REWIND_REFUSED_MESSAGE",
    "REWIND_UNREADABLE_MESSAGE",
    "RunsUnreadable",
    "WORKFLOW_CHAT_TOOLS",
    "WorkflowStart",
    "agent_allows_workflows",
    "note_accepted_start",
    "workflow_settings",
    "workflow_start",
    "chat_workflows_enabled",
    "dashboard_wired",
    "forget_workflow_chat",
    "has_kas_workflows",
    "has_unsettled_launch",
    "note_dashboard_wiring",
    "note_switchable_chat",
    "note_unsettled_switch",
    "note_workflow_chat",
    "is_chat_session_key",
    "runs_since",
    "started_with_workflows",
    "switch_unsettled",
    "takes_workflow_switch",
    "wants_workflows",
    "with_workflow_tools",
]
