"""Screen a workflow step's tool call against the operator's command deny rules.

A KAS workflow step runs in a session KAS opened itself, and KAS runs none of
Crew's hooks there, so the deny rules a chat turn enforces never see its
commands. Before a step's permission request reaches a person, its
command is run through the same three gates the cron ``command`` field uses
(``mcp_cron``): the effective deny set (Settings > Security opt-outs honoured,
governance pins re-added), the sensitive-path check and the exfiltration audit.
A match is answered with a reject and never shown as an approvable card: an
operator's deny rule is not a question for whoever is watching the run.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Mapping

from kiro_crew.constants import DENY_CAUSE_SURFACE_POLICY
from kiro_crew.deny_notice import DENY_CAUSE_CHECK_FAILED, HostSaid, told_cause

if TYPE_CHECKING:
    from kiro_crew.dashboard.answering_mode import Answer

#: Longest command text screened. A longer one is refused unscreened: a deny
#: regex can only vouch for text it actually read.
MAX_SCREENED_COMMAND_CHARS = 64 * 1024

#: ``rawInput`` keys a shell-shaped tool names its command under.
_COMMAND_KEYS = ("command", "cmd", "script")


@dataclass(frozen=True)
class StepCommand:
    """The command a step's permission request asks to run, as every reader sees it.

    ``text`` is the command to screen, show and grant on, or None when the call
    names none. ``unreadable`` is True when a command is named in a shape this
    resolver cannot read (not a non-empty string or list of strings, or two places
    naming different commands): such a call is never screened clean, never matched
    by a grant and never answered by an approval mode, so a person is asked.
    """

    text: str | None
    unreadable: bool = False


_NONE = StepCommand(None)
_UNREADABLE = StepCommand(None, unreadable=True)


def _command_text(value: Any) -> str | None:
    """*value* as command text, or None when it is not a readable command."""
    if isinstance(value, str):
        return value if value.strip() else None
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        joined = " ".join(value)
        return joined if joined.strip() else None
    return None


def resolve_step_command(params: Mapping[str, Any]) -> StepCommand:
    """The command a step's permission request asks to run, from every place KAS names it.

    KAS's own ``_meta.kiro.command`` (set only for a shell call) and the call's
    ``toolCall.rawInput`` (``command`` / ``cmd`` / ``script``) are both read. Any
    of them present but unreadable, or two of them disagreeing, is
    :data:`StepCommand.unreadable`.
    """
    found: list[Any] = []
    meta = params.get("_meta")
    if meta is not None:
        if not isinstance(meta, Mapping):
            return _UNREADABLE
        kiro = meta.get("kiro")
        if kiro is not None and not isinstance(kiro, Mapping):
            return _UNREADABLE
        if isinstance(kiro, Mapping) and "command" in kiro:
            found.append(kiro.get("command"))
    tool_call = params.get("toolCall")
    if tool_call is not None and not isinstance(tool_call, Mapping):
        return _UNREADABLE
    raw = tool_call.get("rawInput") if isinstance(tool_call, Mapping) else None
    if raw is not None:
        if not isinstance(raw, Mapping):
            return _UNREADABLE
        found.extend(raw.get(key) for key in _COMMAND_KEYS if key in raw)
    if not found:
        return _NONE
    texts = [_command_text(value) for value in found]
    if any(text is None for text in texts) or len(set(texts)) != 1:
        return _UNREADABLE
    return StepCommand(texts[0])


#: The consent capabilities whose ``resource`` is a file or folder.
_PATH_CAPABILITIES = ("fs_read", "fs_write")


def request_path(params: Mapping[str, Any]) -> str | None:
    """The file or folder a step's permission request asks to read or write, or None.

    KAS names it in ``_meta.kiro.consent.resource`` under an ``fs_*`` capability; the
    request's title says only what the tool is ("Read File"), and it carries no
    ``rawInput``.
    """
    meta = params.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, Mapping) else None
    consent = kiro.get("consent") if isinstance(kiro, Mapping) else None
    if not isinstance(consent, Mapping) or consent.get("capability") not in _PATH_CAPABILITIES:
        return None
    resource = consent.get("resource")
    return resource if isinstance(resource, str) and resource.strip() else None


#: Largest screening snapshot a held step keeps (:func:`screen_snapshot`). A
#: larger request keeps none, and the sweep and a person's answer then judge the
#: identity event alone.
MAX_SNAPSHOT_CHARS = 64 * 1024


def screen_snapshot(params: Mapping[str, Any]) -> dict[str, Any] | None:
    """The bounded part of a step's request every re-check reads, or None.

    Only what the screens read: ``toolCall`` title, ``rawInput`` and
    ``locations``, and ``_meta.kiro`` ``toolId`` / ``command`` / ``consent``. None
    when it does not fit :data:`MAX_SNAPSHOT_CHARS` or cannot be rendered.
    """
    import json

    tool_call = params.get("toolCall")
    tool_call = tool_call if isinstance(tool_call, Mapping) else {}
    meta = params.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, Mapping) else None
    kiro = kiro if isinstance(kiro, Mapping) else {}
    snap = {
        "sessionId": params.get("sessionId"),
        "toolCall": {k: tool_call.get(k) for k in ("toolCallId", "title", "rawInput", "locations")},
        "_meta": {"kiro": {k: kiro.get(k) for k in ("toolId", "command", "consent")}},
    }
    try:
        if len(json.dumps(snap)) > MAX_SNAPSHOT_CHARS:
            return None
    except (TypeError, ValueError):
        return None
    return snap


def _screen_event(event: Any, params: Mapping[str, Any] | None) -> Any | None:
    """A copy of *event* whose ``tool_input`` also carries the request's own inputs.

    The chat path's screen reads ``event.tool_input`` (the call's arguments, from
    the ``tool_call`` frame). A step's request may name more -- ``toolCall.rawInput``,
    every ``toolCall.locations[].path``, KAS's ``_meta.kiro.consent.resource`` --
    and each is screened too, which can only refuse more. None when they cannot
    be rendered.
    """
    import copy
    import json

    params = params or {}
    tool_call = params.get("toolCall")
    tool_call = tool_call if isinstance(tool_call, Mapping) else {}
    meta = params.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, Mapping) else None
    consent = kiro.get("consent") if isinstance(kiro, Mapping) else None
    locations = tool_call.get("locations")
    inputs = {
        "input": event.tool_input or "",
        "rawInput": tool_call.get("rawInput"),
        "locations": [
            loc.get("path")
            for loc in (locations if isinstance(locations, list) else [])
            if isinstance(loc, Mapping)
        ],
        "resource": consent.get("resource") if isinstance(consent, Mapping) else None,
    }
    try:
        rendered = json.dumps(inputs)
    except (TypeError, ValueError):
        return None
    screened = copy.copy(event)
    screened.tool_input = rendered
    return screened


def step_input_denial(
    event: Any,
    params: Mapping[str, Any] | None = None,
    *,
    waived: frozenset[str] = frozenset(),
) -> str | None:
    """Why a step's tool call is refused on its inputs, or None when nothing refuses it.

    The chat turn's tool-name check (``dashboard.chat_utils._validate_tool_name``),
    then its own screen (:func:`~kiro_crew.llm_helpers_parts.tool_approval.
    tool_input_screen`: the title tier, then the tool-input tier with its path,
    shell and deny-rule checks and its size ceiling) over *event*, the step's
    identity event (:mod:`kiro_crew.kas_workflows.step_identity`), with the
    request's own inputs added (:func:`_screen_event`). The router runs it at
    admission and again before the mode sweep's or a person's allow. *waived* are the
    deny rules the chat's mode passes (``answering_mode.Answer.waivers``).

    Fails closed: inputs that cannot be rendered, or a screen that raises, refuse.
    Blocking: call it off the loop.
    """
    from kiro_crew.dashboard.chat_utils import _validate_tool_name
    from kiro_crew.hooks import effective_denied_regexes_from_config
    from kiro_crew.llm_helpers_parts.tool_approval import tool_input_screen

    regexes = effective_denied_regexes_from_config()
    title = event.title if isinstance(event.title, str) else ""
    if not title:
        return "the tool call carried no title"  # as the chat turn refuses it
    try:
        # The chat turn's tool-name check, which its gate runs before a person is
        # asked and every approving rung runs again: a title that cleans to nothing,
        # or an unnamed non-shell call's title over the cap, is refused.
        _validate_tool_name(
            title,
            is_shell=bool(getattr(event, "is_shell", False)),
            canonical_name=str(
                getattr(event, "tool_name", "") or getattr(event, "harness_tool_id", "") or ""
            ),
        )
    except ValueError as e:
        return str(e)
    # The event as the chat turn screens it, then the request's own inputs too.
    hit = tool_input_screen(event, None, title, title, regexes, waived)
    if hit is not None:
        return hit[1]
    screened = _screen_event(event, params)
    if screened is None:
        return HostSaid("the step's tool inputs could not be read", DENY_CAUSE_CHECK_FAILED)
    hit = tool_input_screen(screened, None, title, title, regexes, waived)
    return hit[1] if hit is not None else None


@dataclass(frozen=True)
class StepGate:
    """The chat turn's tool gate on a step's request: refuse it, hold it, or neither."""

    #: Why the request is refused (a gate deny or a PreToolUse block), or None.
    refusal: str | None = None
    #: A moved Bot's held rule covers the call: only a person may allow it.
    held: bool = False
    #: The held Bot limits among what holds it: under Trust one yes covers each for the
    #: chat's session (``dashboard.session_approvals``).
    limits: tuple[str, ...] = ()
    #: The cloud services (``aws ec2``) whose command that cannot be undone holds it
    #: (``security.soft_confirm``), each covered the same way.
    services: tuple[str, ...] = ()
    #: The call runs such a command that no yes covers yet, whether or not it holds the
    #: call: a card that asks about it says so.
    irreversible: bool = False


#: Why a step whose chat's ``(agent, app)`` cannot be read is refused: the
#: governance profile bound to either cannot be found, and the step is unattended.
REASON_NO_CHAT_IDENTITY = HostSaid(
    "Blocked by governance policy: it could not be evaluated without the chat's agent and app",
    DENY_CAUSE_CHECK_FAILED,
)


def _has_own_profile(agent: str) -> bool:
    """Whether a governance profile is bound to *agent* itself (its ``task`` bind).

    Only then is a step judged a second time as its own agent. Without a bind of
    its own that judgement would resolve to the session's surface profile, which
    the chat's judgement already read or outranked with the chat's app or agent
    bind, so a chat whose app profile is looser than its surface's would see its
    step refused where its own call is allowed. Reads that one bind, as
    ``mcp_gateway.app_call`` narrows a first resolution by a second agent's own
    profile; an unloaded store answers yes, and the judgement then refuses.
    """
    from kiro_crew.platform.governance_profiles import resolve_task_bound_profile

    return resolve_task_bound_profile(agent) is not None


def _gate_refusal(
    event: Any,
    session_key: str,
    chat: tuple[str, str],
    step_agent: str,
    waived: frozenset[str] = frozenset(),
) -> str | None:
    """The gate's refusal of *event* under the chat's ``(agent, app)``, then *step_agent*'s,
    with the deny rules *waived* stepped aside.

    The second, with no app, runs only when the first allows and *step_agent* is
    another agent than the chat's with a profile of its own
    (:func:`_has_own_profile`). Both are counted consultations, so a deny writes its
    ``governance_decision`` row under the agent it judged.
    """
    from kiro_crew.hooks import unattended_turn
    from kiro_crew.permission_floor import refusal_for

    agent, app = chat
    waivers: dict[str, Any] = {"deny_waivers": waived} if waived else {}
    # A step under Trust runs with nobody watching: a governance check that
    # cannot be evaluated refuses, as on a monitor wake.
    with unattended_turn(True):
        reason = refusal_for(
            event, session_key=session_key, agent=agent, app=app, security_only=False, **waivers
        )
        if reason or step_agent == agent or not _has_own_profile(step_agent):
            return reason
        return refusal_for(
            event,
            session_key=session_key,
            agent=step_agent,
            app="",
            security_only=False,
            **waivers,
        )


def _chat_hooks_agent(provider: Any, chat_agent: str) -> str:
    """The agent whose spec hooks the chat's own turn fires: the one its Kiro Agent
    session runs (``kas_projected_agent``, the agent's own id, never the id it was
    registered under), else the chat's *chat_agent*."""
    from kiro_crew.agent_sdk.spec_hooks import session_agent

    return session_agent(provider, "") or chat_agent


def _held(event: Any, session_key: str, chat_agent: str, step_agent: str) -> list[str]:
    """The held rules of a moved Bot that cover *event* under the chat's agent, and under
    *step_agent* when a profile is bound to it (:func:`_has_own_profile`)."""
    from kiro_crew import mate_held_rules

    agents = [chat_agent]
    if step_agent != chat_agent and _has_own_profile(step_agent):
        agents.append(step_agent)
    return [
        limit
        for agent in agents
        for limit in mate_held_rules.held_for(event, session_key=session_key, agent=agent)
    ]


async def step_gate(
    event: Any,
    session_key: str,
    *,
    provider: Any,
    agent: str,
    chat: tuple[str, str] | None,
    step_session: str,
    fire_hooks: bool = True,
    answer: Answer | None = None,
    waived: frozenset[str] = frozenset(),
    cloud_allowed: Callable[[], frozenset[str]] | None = None,
) -> StepGate:
    """The tool gate a chat turn runs before any approval path, over a step's event.

    The same checks, in the chat turn's order, on the identity event under the
    owning chat's *session_key*, the key its turns run on (``dashboard:<slot>``, or
    a linked channel's own key): ``HookManager.on_tool_call`` (governance ceiling,
    the operator's ``auto_deny_tools`` and deny rules, every deny tier) through
    :func:`kiro_crew.permission_floor.refusal_for`, any ``TOOL_DENY`` refusing;
    then, with *fire_hooks*, the PreToolUse hooks a Kiro Agent turn of the step's
    *agent* in its ACP session *step_session* fires on the chat's session
    *provider* (:func:`kiro_crew.agent_sdk.turn_pre_tool_block.turn_pre_tool_block`),
    with the chat agent's own spec hooks in the same fire when the step runs
    another agent (:func:`_chat_hooks_agent`), a block refusing; then a moved Bot's
    held rules (``mate_held_rules.held_for``)
    and the calls no rule may approve (``person_ask``), which hold the call
    for a person. *answer* is what answers for the chat now
    (``dashboard.answering_mode``): of those, what it answers on the chat's turn; *waived*
    are the deny rules it passes. The gate and the held rules judge the call as the
    chat's turn would, with *chat*, the chat's ``(agent, app)``, and again
    as the step's *agent* with no app when it is another agent with a profile bound
    to it: either refusal refuses, either hold holds.
    A *chat* of None (no reader, or one that raised) refuses. A re-judgement
    passes ``fire_hooks=False``: the hooks fired once for the request, as the chat
    path fires them once and re-judges an overridden call on the gate alone, and
    the unattended audit row was written once with them. With *cloud_allowed* (the
    chat is on Trust, ``router_gate._asks_cloud``) a cloud command that cannot be undone
    holds the call for a person too, except one of a service it answers: those the owner
    allowed in the chat's session.
    Fails closed: a gate that cannot be built and a hook fire that raises both
    refuse.
    """
    import asyncio

    from kiro_crew.agent_sdk.turn_pre_tool_block import turn_pre_tool_block

    if chat is None:
        return StepGate(refusal=REASON_NO_CHAT_IDENTITY)
    reason = await asyncio.to_thread(_gate_refusal, event, session_key, chat, agent, waived)
    if reason:
        return StepGate(refusal=reason)
    if fire_hooks:
        blocked = await turn_pre_tool_block(
            provider,
            agent,
            event,
            session_key=session_key,
            acp_session_id=step_session,
            also_agent_id=_chat_hooks_agent(provider, chat[0]),
        )
        if blocked:
            cause = told_cause(blocked)
            return StepGate(refusal=HostSaid(f"PreToolUse hook: {blocked}", cause))
    limits = await asyncio.to_thread(_held, event, session_key, chat[0], agent)
    if answer is not None and answer.mode:
        limits = answer.limits_left(limits)
    # A call no rule may approve (an organization's ``ask`` on a KAS web
    # call, a first use of the AWS access tool), as on a chat turn
    # (``person_ask.needs_person``). Asked on a copy: the AWS source rewrites the
    # event's input into the text its own approval shows, and a held step's
    # re-checks judge the call's input.
    import copy

    from kiro_crew import person_ask
    from kiro_crew.security import soft_confirm

    # A cloud command that cannot be undone leaves an audit row
    # (``security.soft_confirm``), whether or not it then asks the person.
    # Written at admission only: a re-judgement gets a fresh copy of the event, so
    # the row's own once-per-call mark would not stop a second row.
    if fire_hooks:
        await soft_confirm.audit_unattended(
            event, session_key=session_key, agent=agent, surface="workflow"
        )
    allowed = cloud_allowed() if cloud_allowed is not None else frozenset()
    found = await soft_confirm.held_services(event, allowed)
    services = found if cloud_allowed is not None else ()
    phrases = await person_ask.held_phrases(copy.copy(event))
    if answer is not None and answer.mode:
        kept = {*person_ask.held_past_trust(phrases), person_ask.PLAN_HELD_PHRASE}
        phrases = [phrase for phrase in phrases if phrase in kept]
        person_ask.answered_by_mode(event, answer.mode)
    return StepGate(
        held=bool(limits or services or phrases),
        limits=tuple(limits),
        services=services,
        irreversible=bool(found),
    )


def deny_reason(command: str, *, waived: frozenset[str] = frozenset()) -> str | None:
    """Why *command* is refused by the operator's rules, or None when it is not.

    *waived* are the deny rules the chat's YOLO passes.
    """
    if len(command) > MAX_SCREENED_COMMAND_CHARS:
        # A limit on what may be asked, not a rule's verdict on the command.
        return HostSaid("command is too long to screen", DENY_CAUSE_SURFACE_POLICY)
    from kiro_crew.hooks import effective_denied_regexes_from_config
    from kiro_crew.platform import current_context
    from kiro_crew.security import (
        audit_bash_exfiltration,
        enabled_rule_ids,
        is_sensitive_bash_command,
    )

    effective = effective_denied_regexes_from_config()
    enabled_ids = enabled_rule_ids(effective)
    return (
        current_context().security.is_denied(command, denied_regexes=effective, waived=waived)
        or is_sensitive_bash_command(command, enabled_ids=enabled_ids)
        or audit_bash_exfiltration(command, enabled_ids=enabled_ids)
        or None
    )
