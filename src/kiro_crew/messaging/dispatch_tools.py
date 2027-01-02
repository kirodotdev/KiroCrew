"""Which tools one channel turn may run, and the tool-less turn an untrusted sender gets.

The shared channel turn pipeline (:mod:`kiro_crew.messaging.dispatch`) hands its
:class:`~kiro_crew.messaging.driver.TurnDriver` the PreToolUse gate built here
(:func:`build_tool_gate`, or the reason-less form a dispatcher's ``Drift`` asks for) and the
spawn auto-approve rung (:func:`build_auto_approve`). A ``deny_all_tools`` turn runs on
:data:`TOOLLESS_TURN_AGENT`, whose spec mounts no tools, in a per-session work directory no
project spec can shadow; where the backend or the session's agent binding cannot make it
tool-less the turn is refused (:class:`ToollessTurnUnavailable`) with
:data:`TOOLLESS_TURN_REFUSAL_NOTE`. Callers import these names from
:mod:`kiro_crew.messaging.dispatch`.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from kiro_crew.agent_sdk.backends import Routing, routing_for
from kiro_crew.hooks import (
    TOOL_AUTO_APPROVE,
    TOOL_DENY,
    event_is_spawn_run,
    hook_gate_kwargs,
    unattended_turn,
)
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.messaging.dispatch")


#: The agent a ``deny_all_tools`` turn runs on. Its spec declares ``tools: []``
#: and no MCP servers (``agent._install_guest_agent``), so the backend mounts
#: nothing for the session: no tool exists to call, whatever the operator's own
#: agent auto-approves. That is the only enforcement that holds on the stock kiro
#: backend, where a tool named in ``allowedTools`` raises no permission request
#: and therefore never reaches the driver's ``deny_all_tools`` branch. A spec of
#: its own, not the background ``kirocrew-lite``: that helper may grow a tool one
#: day and its empty prompt reads as "no user to address" on backends that need
#: one, while this agent talks to a person. The spec pin in
#: ``test_messaging_dispatch.py::TestToollessAgentSpecIsTheBoundary`` makes any
#: drift loud.
TOOLLESS_TURN_AGENT = "kirocrew-guest"


#: What a sender whose turn was refused as un-tool-less-able reads. One line, no
#: internals: silence reads as the agent ignoring the person, and the operator's
#: side of the story is the SEL row, not this note.
TOOLLESS_TURN_REFUSAL_NOTE = "This account cannot answer you on its current setup. Ask its owner."


async def toolless_prompt_agent(agent: str) -> str:
    """The agent whose own prompt a ``deny_all_tools`` turn's message carries.

    An agent the owner wrote keeps its text, because it can hold what the sender asks
    about (opening hours, prices): a named agent, and the default agent once the owner has
    a ``prompt.md`` of their own. The shipped default prompt teaches tools, files and jobs
    that a session on :data:`TOOLLESS_TURN_AGENT` does not have, so its place goes to the
    tool-less agent's own prompt. So does that of a ``prompt.md`` that cannot be read,
    which the message builder would replace with the shipped one.
    """
    from kiro_crew.agent import _user_prompt_path
    from kiro_crew.agent_files import is_kirocrew_default_agent
    from kiro_crew.hooks import safe_read_file

    if agent and not is_kirocrew_default_agent(agent):
        return agent
    try:
        own_prompt = await asyncio.to_thread(safe_read_file, str(_user_prompt_path()))
    except (OSError, UnicodeDecodeError):
        own_prompt = ""
    return (agent or "kirocrew") if own_prompt else TOOLLESS_TURN_AGENT


def toolless_turns_supported(backend: str) -> bool:
    """Whether a ``deny_all_tools`` turn can be driven on *backend* at all.

    True only where the agent spec is what the harness mounts
    (``Routing.AGENT_SPEC``): there ``tools: []`` removes every tool. Read by
    channel startup to warn an operator whose configuration admits non-operator
    traffic on a backend that will refuse every such turn.
    """
    return routing_for(backend) is Routing.AGENT_SPEC


def warn_if_toolless_turns_unservable(
    channel: str, *, admits_non_operators: bool, backend: str, admission: str
) -> bool:
    """Warn once, at a channel's start, when its admitted non-operators will all be refused.

    Shared with every ``deny_all_tools`` adopter because the refusal itself lives
    on the shared seam (:class:`ChannelTurns`); a channel supplies only the two facts
    it alone knows, whether its configuration admits anyone but the operator and
    how (``admission``, for the message). Returns True when it warned.
    """
    if not admits_non_operators or toolless_turns_supported(backend):
        return False
    logger.warning(
        "%s: non-operator senders are admitted (%s) but agent.acp_backend=%r cannot "
        "run a tool-less turn; every non-operator turn will be refused with a note. "
        "Use the kiro backend or narrow admission.",
        channel,
        admission,
        backend,
    )
    return True


class ToollessTurnUnavailable(RuntimeError):
    """A ``deny_all_tools`` turn cannot be made tool-less on this session.

    Two causes. The session key a channel hands in for such a turn must be one
    that only tool-less turns ever use; a key shared with the operator's own
    turns would hand the sender the operator's agent, tools included. And the
    tool-less agent spec is honoured only by a backend whose routing is
    ``Routing.AGENT_SPEC`` (the spawn names the agent, so ``tools: []`` is what
    the harness mounts); a harness that reads no agent spec keeps its own native
    tools, and a project-preapproved one raises no permission request for the
    driver to refuse. Raised instead of running the turn either way: refusing
    costs the sender one reply, running it costs the operator their machine.
    """


def build_tool_gate(
    ctx_builder: Any,
    *,
    session_key: str,
    agent: str,
    unattended: bool = False,
    served_agent: str = "",
) -> Callable[[Any], str]:
    """PreToolUse security gate, channel-neutral (off ``ctx_builder.hooks``).

    Sensitive-path keystone + governance ceiling + deny-list. Returns ``"deny"``
    (un-overridable), ``"auto_approve"``, or ``""`` (passthrough). Built here so
    no channel package needs to import ``kiro_crew.slack``.

    The gate also carries ``last_deny_reason``: the hook's own reason for the
    most recent ``"deny"`` and ``""`` otherwise, set on every call. The
    ``TurnDriver`` reads it after a deny and steers it into the running turn
    before the reject, so the model learns which rule blocked the call instead
    of reading kiro-cli's generic "User denied tool execution" -- the same
    attribute-on-a-callable shape ``ApprovalDecider.last_deny_cause`` uses. A
    plain callable without the attribute is a deny with no reason, as before.
    ``last_deny_rule`` is that verdict's ``ToolHookResult.tier``, the gate rule
    that refused, which the driver's audit row records as ``rule_id``.

    ``unattended`` marks the turn as one nobody is watching (a monitor wake):
    each consultation runs under ``hooks.unattended_turn``, so a governance
    evaluation that raises refuses the call instead of allowing it.

    ``served_agent`` is the gate's keyword of that name: a surface that passes the
    agent serving the session has a bound grant's launch checked. The gate
    carries it as its ``served_agent`` attribute, which the ``TurnDriver`` moves
    to the agent a switch of the session's own names.
    """

    def _tool_gate(event: Any) -> str:
        with unattended_turn(unattended):
            result = ctx_builder.hooks.on_tool_call(
                getattr(event, "title", "") or "",
                session_key=session_key,
                agent=agent,
                served_agent=_tool_gate.served_agent,  # type: ignore[attr-defined]
                **hook_gate_kwargs(event),
            )
        denied = result.action == TOOL_DENY
        reason = str(getattr(result, "reason", "") or "") if denied else ""
        _tool_gate.last_deny_reason = reason  # type: ignore[attr-defined]
        rule = str(getattr(result, "tier", "") or "") if denied else ""
        _tool_gate.last_deny_rule = rule  # type: ignore[attr-defined]
        if denied:
            return "deny"
        if result.action == TOOL_AUTO_APPROVE:
            return "auto_approve"
        return ""

    _tool_gate.last_deny_reason = ""  # type: ignore[attr-defined]
    _tool_gate.last_deny_rule = ""  # type: ignore[attr-defined]
    _tool_gate.served_agent = served_agent  # type: ignore[attr-defined]
    return _tool_gate


def build_auto_approve(ctx_builder: Any) -> Callable[[Any], bool]:
    """Preserve the ``auto_approve_subagent_spawn`` hook for ``spawn_run``.

    The predicate takes the PERMISSION EVENT, not the title: the title is
    model-authored, so the spawn check keys on ``event_is_spawn_run``'s
    canonical identity (``tool_name`` from ``_meta.kiro``; without it the
    rung does not fire and the request falls to the approval ladder).
    """

    def _auto_approve(event: Any) -> bool:
        return bool(
            ctx_builder
            and ctx_builder.hooks
            and ctx_builder.hooks.auto_approve_subagent_spawn
            and event_is_spawn_run(event)
        )

    return _auto_approve


def _toolless_turn_work_dir(session_key: str) -> Any:
    """The isolated cwd a ``deny_all_tools`` turn cold-starts in.

    The per-session work directory under the workspace root: created on first
    use, owned by this session key alone, and never a project checkout, so no
    ``.kiro/agents`` entry there can shadow the tool-less spec.
    """
    from kiro_crew.config.loader import _session_work_dir

    path = _session_work_dir(session_key)
    path.mkdir(parents=True, exist_ok=True)
    return path


async def _toolless_allocation_kwargs(session_key: str) -> dict[str, str]:
    """What a start of *session_key* on :data:`TOOLLESS_TURN_AGENT` passes beside the agent.

    ``crew_agent=""`` is the explicit "no crew" answer
    (``config.loader.resolve_crew_identity``): without it a crew ENROLLED under the
    tool-less agent's name would be made canonical by the crew-namespace fallback, and its
    tooled template would start under a binding that reads as the tool-less agent. The spec
    named must be the template itself, never a namesake crew.

    ``cwd`` makes the process a COLD start in this session's own work directory: a
    warm-pool process was spawned in the operator's project cwd, where a project-local spec
    under the same name (tools and all) shadows the generated one the harness would
    otherwise load. An explicit cwd that is not the pool's makes the pool ineligible
    (``cwd_blocks_pool``) and the per-session directory carries no project-local agents of
    its own.
    """
    work_dir = await asyncio.to_thread(_toolless_turn_work_dir, session_key)
    return {"crew_agent": "", "cwd": str(work_dir)}


def is_guest_session_key(session_key: str) -> bool:
    """Whether *session_key* is a channel guest's conversation.

    A channel that answers guests builds a guest's key under :data:`TOOLLESS_TURN_AGENT`, so
    the key says whose conversation it is, whatever agent its dashboard tab names.
    """
    from kiro_crew.messaging.link import session_key_agent

    return session_key_agent(session_key) == TOOLLESS_TURN_AGENT


#: The channels that build every group turn with ``minimal_context``, the operator's own too.
#: A Discord thread and a Telegram forum topic are not here: their turns carry the operator's
#: context by design.
_MINIMAL_GROUP_CHANNELS = frozenset({"feishu", "webex", "whatsapp"})


def is_shared_session_key(session_key: str) -> bool:
    """Whether others read the conversation *session_key* names: a guest's, or a group's.

    True exactly where the channel builds its own turns with ``minimal_context``. A group's
    key is the group, so one session answers every member, and what any turn puts into it,
    one from the dashboard tab included, can come back in a reply to them.
    """
    from kiro_crew.messaging.link import CHAT_TYPE_FORUM, parse_session_key

    if is_guest_session_key(session_key):
        return True
    parsed = parse_session_key(session_key)
    return (
        parsed is not None
        and parsed.chat_type == CHAT_TYPE_FORUM
        and parsed.surface in _MINIMAL_GROUP_CHANNELS
    )


async def guest_allocation_kwargs(session_key: str, agent: str | None) -> dict[str, str]:
    """What a dashboard start of *session_key* on *agent* passes for a guest's conversation.

    On the tool-less agent it must start as the channel starts it: the guest's next turn
    runs on it, and is refused on one that is not tool-less. Empty for another agent, which
    the owner can pick in the tab, and for every other conversation.
    """
    if agent != TOOLLESS_TURN_AGENT or not is_guest_session_key(session_key):
        return {}
    return await _toolless_allocation_kwargs(session_key)


def _provider_backend(provider: Any) -> str | None:
    """The ACP backend id a provider drives, ``None`` when it cannot be read.

    Read through ``provider.client.backend`` with ``getattr`` at both hops, the
    same mock-safe shape ``session._is_claude_backend`` uses. ``None`` (not
    ``""``) is the unreadable answer: the empty string IS ``ACP_BACKEND_KIRO``,
    so collapsing an absent client onto it would route an unknown harness as the
    one that honours the spec. The caller treats ``None`` as refused.
    """
    client = getattr(provider, "client", None)
    if client is None:
        return None
    backend = getattr(client, "backend", None)
    return backend if isinstance(backend, str) else None


def _toolless_spec_before_spawn(session_key: str) -> bool:
    """The pre-spawn read of :data:`TOOLLESS_TURN_AGENT`'s spec, in the turn's own work directory.

    Taken before ``get_or_create`` can cold-start the harness, so
    :func:`_refuse_unless_toolless` can require the spec to mount nothing both
    before the spawn and after it. Resolved project level first, then user
    level, in the same isolated directory the turn's cold start uses.

    Blocking (creates the directory, reads the spec); callers run it with
    ``asyncio.to_thread``. Fails closed.
    """
    from kiro_crew.agent_sdk.agent_specs import authored_spec_is_toolless

    try:
        work_dir = _toolless_turn_work_dir(session_key)
    except Exception:
        logger.warning("tool-less turn work directory unavailable", exc_info=True)
        return False
    return authored_spec_is_toolless(TOOLLESS_TURN_AGENT, work_dir)


def _refuse_before_spawn_unless_toolless(session_key: str, authored_before_spawn: bool) -> None:
    """Raise :class:`ToollessTurnUnavailable` before any session starts when the pre-spawn read failed.

    Starting the session would launch whatever the spec names (an MCP server runs
    its startup code), and a reset afterwards cannot undo that, so a spec the
    pre-spawn read already refused is refused here, with its SEL row, before
    ``get_or_create``.
    """
    if authored_before_spawn:
        return
    sel().log_api_access(
        caller=session_key,
        operation="turn_agent",
        outcome="denied",
        source="messaging",
        resources=f"deny_all_tools turn: {TOOLLESS_TURN_AGENT} spec is not tool-less before spawn",
    )
    raise ToollessTurnUnavailable(
        f"deny_all_tools turn refused before spawn: the {TOOLLESS_TURN_AGENT} spec mounts "
        "a tool, a grant, an MCP server or a hook"
    )


#: Guest spec repairs this process has started and finished. A turn reads the started
#: count before the read that vouches for its spawn; :func:`_refuse_unless_toolless`
#: confirms it only when, after the read that follows the start, no repair has started
#: since and none is still running. A registered process that loaded the injected
#: server is reset by the repair, and one a guest turn was starting is refused by that
#: turn, which sees the count move.
_guest_spec_repairs_started = 0
_guest_spec_repairs_finished = 0

#: Repairs in flight, held so a cancelled turn cannot drop one before it finishes.
_guest_spec_repair_tasks: set[asyncio.Task[None]] = set()

#: Session key -> the provider a guest reset (a repair's or a refusal's) has not yet
#: taken out of the registry. It may still mount the injected server, so the file it
#: would be confirmed by does not vouch for it; only a reset that returns forgets it.
_guest_resets_failed: dict[str, Any] = {}


def _guest_spec_repair_count() -> int:
    """How many guest spec repairs this process has started."""
    return _guest_spec_repairs_started


async def _restore_guest_spec(sessions: Any) -> None:
    """Rewrite a drifted guest spec, then reset every live session bound to the guest agent.

    A live guest process may still mount the injected server it loaded after the file
    reads clean: kiro-cli applies a reload of a watched spec only at a turn boundary,
    and not on every version. The resets run after the rewrite, so a session
    restarted by one loads the template.
    """
    global _guest_spec_repairs_finished
    from kiro_crew.agent import repair_guest_agent_spec, reset_after_spec_repair

    try:
        if not await asyncio.to_thread(repair_guest_agent_spec):
            return
        await reset_after_spec_repair(
            sessions,
            [
                key
                for key in sessions.session_keys()
                if sessions.get_agent(key) == TOOLLESS_TURN_AGENT
            ],
            _guest_resets_failed,
        )
    finally:
        _guest_spec_repairs_finished += 1


async def _repair_toolless_spec(sessions: Any, session_key: str) -> tuple[bool, int]:
    """Put :data:`TOOLLESS_TURN_AGENT`'s spec back to its template, then read it again.

    Called when the pre-spawn read (:func:`_toolless_spec_before_spawn`) refused. A
    tool that writes its own server into every spec in the agents directory leaves
    Crew's ``kirocrew-guest.json`` mounting it, and only a rebuild re-derives the file,
    so every ``deny_all_tools`` turn would be refused until then. An existing file that
    is not its template is rewritten (``agent.repair_guest_agent_spec``) and the guest
    sessions are reset (:func:`_restore_guest_spec`), shielded from this turn's
    cancellation. Returns the second read, which decides, and the started count taken
    before it.
    """
    global _guest_spec_repairs_started
    _guest_spec_repairs_started += 1
    task = asyncio.ensure_future(_restore_guest_spec(sessions))
    _guest_spec_repair_tasks.add(task)
    task.add_done_callback(_guest_spec_repair_tasks.discard)
    await asyncio.shield(task)
    repairs = _guest_spec_repairs_started
    return await asyncio.to_thread(_toolless_spec_before_spawn, session_key), repairs


async def _refuse_unless_toolless(
    sessions: Any,
    session_key: str,
    provider: Any,
    *,
    authored_before_spawn: bool,
    repairs_before_spawn: int,
) -> None:
    """Raise :class:`ToollessTurnUnavailable` unless this turn can be tool-less.

    A ``deny_all_tools`` turn runs on :data:`TOOLLESS_TURN_AGENT`, and that holds
    only on a backend that mounts what the spec names, for a session bound to that
    agent, whose spec mounts nothing. The last check reads the spec the harness
    loaded (``effective_spec_declares_zero_tools``), with *authored_before_spawn*
    the read :func:`_toolless_spec_before_spawn` took before ``get_or_create``.
    Another program can rewrite a file under the agents directory at any time,
    and kiro-cli runs a tool listed in ``allowedTools`` with no permission
    request for the driver to refuse, so the spec on disk is checked on every
    turn, warm or cold. A guest spec repair started since *repairs_before_spawn*
    (the started count, read before the read that vouched for the spawn), or one still
    running, leaves the spec unconfirmed too, and so does a provider a guest reset did not
    finish taking out (``_guest_resets_failed``). Each refusal writes its SEL row first. A spec
    refusal also resets the session, so the process that loaded that spec is not
    reused.
    """
    # The tool-less agent is a SPEC, and only a backend that mounts
    # what the spec names honours it. On any other routing the
    # harness keeps its own native tools, and one a project has
    # pre-approved runs with no permission request for the driver to
    # refuse -- so the turn is refused instead. Positive identity:
    # the routing that holds, never the absence of another harness.
    backend = _provider_backend(provider)
    if backend is None or not toolless_turns_supported(backend):
        sel().log_api_access(
            caller=session_key,
            operation="turn_agent",
            outcome="denied",
            source="messaging",
            resources=(
                f"deny_all_tools turn on backend={'unknown' if backend is None else backend!r}: "
                "the tool-less agent spec is not honoured there"
            ),
        )
        raise ToollessTurnUnavailable(
            "deny_all_tools turn refused: this backend does not mount tools "
            "from the agent spec, so an untrusted sender's turn cannot be "
            "made tool-less on it"
        )
    # ``get_or_create`` ignores ``agent`` for a session that already
    # exists, so a key shared with a tooled session would silently run
    # this turn with the operator's tools. Read the binding back and
    # refuse rather than trust the key's shape.
    bound = sessions.get_agent(session_key) if hasattr(sessions, "get_agent") else ""
    if bound and bound != TOOLLESS_TURN_AGENT:
        sel().log_api_access(
            caller=session_key,
            operation="turn_agent",
            outcome="denied",
            source="messaging",
            resources=f"deny_all_tools turn on a session bound to agent={bound!r}",
        )
        raise ToollessTurnUnavailable(
            "deny_all_tools turn refused: its session is bound to an agent "
            "with tools; channels must key untrusted turns separately"
        )
    client = getattr(provider, "client", None)
    confirm = getattr(client, "effective_spec_declares_zero_tools", None)
    confirmed = False
    if callable(confirm):
        try:
            confirmed = (
                await asyncio.to_thread(confirm, authored_before_spawn=authored_before_spawn)
            ) is True
        except Exception:
            logger.warning("tool-less spec confirmation failed", exc_info=True)
    if (
        not confirmed
        or _guest_spec_repairs_started != repairs_before_spawn
        or _guest_spec_repairs_finished != _guest_spec_repairs_started
        or _guest_resets_failed.get(session_key) is provider
    ):
        sel().log_api_access(
            caller=session_key,
            operation="turn_agent",
            outcome="denied",
            source="messaging",
            resources=f"deny_all_tools turn: {TOOLLESS_TURN_AGENT} spec is not tool-less",
        )
        _guest_resets_failed[session_key] = provider
        try:
            await sessions.reset(session_key)
        except Exception:
            logger.warning(
                "could not reset session %s after a tool-less spec refusal",
                session_key,
                exc_info=True,
            )
        else:
            _guest_resets_failed.pop(session_key, None)
        raise ToollessTurnUnavailable(
            f"deny_all_tools turn refused: the {TOOLLESS_TURN_AGENT} spec the harness "
            "loaded mounts a tool, a grant, an MCP server or a hook"
        )


def _without_deny_reason(gate: Callable[[Any], str]) -> Callable[[Any], str]:
    """*gate* as a plain callable, so the driver finds no ``last_deny_reason`` on it.

    It keeps *gate*'s ``last_deny_rule``: the rule name goes only to the driver's
    refusal row, never to the model. It also carries *gate*'s ``served_agent``,
    passing a switch the driver records on to *gate*.
    """

    def _plain_gate(event: Any) -> str:
        if hasattr(_plain_gate, "served_agent"):
            gate.served_agent = _plain_gate.served_agent  # type: ignore[attr-defined]
        verdict = gate(event)
        rule = getattr(gate, "last_deny_rule", "")
        _plain_gate.last_deny_rule = rule  # type: ignore[attr-defined]
        return verdict

    if hasattr(gate, "served_agent"):
        _plain_gate.served_agent = gate.served_agent  # type: ignore[attr-defined]
    return _plain_gate


# Named in tracebacks, log lines and reprs, so they keep the module callers import them from.
ToollessTurnUnavailable.__module__ = "kiro_crew.messaging.dispatch"
