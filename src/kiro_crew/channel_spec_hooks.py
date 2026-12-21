"""An agent-channel member's gate on its agent spec's own PreToolUse hooks.

On a backend whose harness never receives the spec's ``hooks`` (KAS, goose,
opencode, strands), Crew fires them itself, and the projection sends every call a
``preToolUse`` hook covers to Crew as a permission request so the hook can refuse
it first. :func:`kiro_crew.channel._stream_task` answers a member's permission
requests, so it reads the spec once per turn (:func:`turn_spec`) and asks
:func:`pre_tool_refusal` before any approval tier. ``kirocrew chat`` asks it on
each permission request too, before its y/n prompt (``cli_chat._spec_hook_refusal``),
and so do a native Slack turn and the turns :class:`SessionSpecGate` serves.

Only the spec's hooks gate here, through an empty store, so the Hooks page's hooks
stay out of an agent channel and the CLI. A spec hook blocks on exit 2 or a policy refusal to
run it, as on kiro-cli, and a spec that could not be read refuses every request.

The spec's other four events (``agentSpawn``, ``userPromptSubmit``, ``postToolUse``,
``stop``) fire on an agent-channel member's turn and a native Slack turn through
:func:`observer_hooks`, the channel seam a channel bot's turn fires them through.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from kiro_crew.hooks import ScriptHookStore, permission_pre_tool_block

if TYPE_CHECKING:
    from collections.abc import Callable

    from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
    from kiro_crew.messaging.script_hooks import ScriptHookTurn
    from kiro_crew.messaging.tool_hooks import ChannelTurnHooks


async def turn_spec(client: Any, agent_name: str) -> TurnSpecHooks:
    """The spec hooks a member's turn on *client* gates on.

    The agent the live session runs wins over *agent_name*: the one its session was
    started with, else *agent_name*, and a KAS mode switch over both
    (:func:`kiro_crew.agent_sdk.spec_hooks.running_agent`). A Crew Bot member's
    session runs its template, and a Slack thread's keeps its agent after a default
    switch, so the name a turn resolves can be another agent's. When a turn names
    an agent, a session started under a Crew Bot's own name reads the Bot's
    template, unless the turn's spec read finds a spec of that name.
    """
    # Deferred, as in messaging.tool_hooks: the agent_sdk package reaches acp.client.
    from kiro_crew.agent_sdk import spec_hooks
    from kiro_crew.dashboard.handlers.usage import read_effective_agent

    if agent_name:
        named = await spec_agent(client, agent_name)
    else:
        named = read_effective_agent(client)
    return await spec_hooks.turn_spec_hooks(client, spec_hooks.running_agent(client, named))


async def spec_agent(client: Any, agent_name: str) -> str:
    """The agent whose spec hooks a turn on *client* reads, before a KAS mode switch.

    The agent the live session was started with, else *agent_name*. A session
    started under a Crew Bot's own name reads the Bot's template, unless the turn's
    spec read finds a spec of that name. The caller applies
    :func:`kiro_crew.agent_sdk.spec_hooks.running_agent` after it.
    """
    # Deferred: the agent_sdk package reaches acp.client, and the Slack module would
    # join every importer's graph, the messaging package's included.
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.dashboard.handlers.usage import read_effective_agent
    from kiro_crew.slack.channel_crew import context_template

    started: str | None = read_effective_agent(client)
    if started:
        template = await asyncio.to_thread(context_template, started)
        if template != started and not await asyncio.to_thread(
            agent_specs.turn_spec_declared, client, started
        ):
            started = template
    return started or agent_name


async def pre_tool_refusal(
    spec: TurnSpecHooks,
    client: Any,
    event: Any,
    session_key: str,
    *,
    on_policy_refused: Callable[[], None] | None = None,
) -> str | None:
    """Why *spec*'s PreToolUse hooks refuse *event*'s permission request, or ``None``.

    *on_policy_refused* is passed to :func:`permission_pre_tool_block`.
    """
    if not spec.gated:
        return None
    if spec.unreadable:
        # Deferred, as in messaging.tool_hooks: tool_permission imports llm_helpers.
        from kiro_crew.tool_permission import SPEC_HOOKS_UNREADABLE

        return spec.unreadable_reason or SPEC_HOOKS_UNREADABLE
    if not spec.hooks:
        return None
    sid = getattr(client, "session_id", "")
    return await permission_pre_tool_block(
        ScriptHookStore(load=False),
        spec.hooks,
        spec.cwd,
        str(getattr(event, "title", "") or ""),
        getattr(event, "tool_input", None),
        tool_identity=str(getattr(event, "tool_name", "") or ""),
        mcp_server=str(getattr(event, "mcp_server_name", "") or ""),
        harness_tool_id=str(getattr(event, "harness_tool_id", "") or ""),
        session_key=session_key,
        acp_session_id=sid if isinstance(sid, str) and sid else None,
        raw_tool_params=getattr(event, "raw_tool_params", None),
        on_policy_refused=on_policy_refused,
    )


def observer_hooks(
    client: Any,
    spec: TurnSpecHooks,
    session_key: str,
    prompt: str,
    *,
    turn: ScriptHookTurn | None = None,
) -> ChannelTurnHooks:
    """*spec*'s hooks on the events that cannot refuse a call, for a turn that gates its own requests.

    *spec* is the one the turn's PreToolUse gate reads (:func:`turn_spec`). Neither the
    Hooks page's hooks nor the user's standalone hook files run here
    (``store_hooks=False``), as on ``kirocrew chat``. *turn* is an earlier attempt's at
    the same message, so a replay does not fire ``userPromptSubmit`` again.
    """
    # Deferred, as in turn_spec: messaging.tool_hooks reaches the agent_sdk package.
    from kiro_crew.messaging.script_hooks import ScriptHookTurn
    from kiro_crew.messaging.tool_hooks import ChannelTurnHooks

    if turn is None:
        turn = ScriptHookTurn(session_key, prompt, store_hooks=False)
    return ChannelTurnHooks(client, turn, spec)


async def open_prompt(
    hooks: ChannelTurnHooks,
    message: str,
    *,
    is_new: bool,
    saved: ScriptHookTurn | None = None,
) -> str:
    """Fire ``agentSpawn`` (on a new session) and ``userPromptSubmit``: *message* behind their output.

    *saved* is the Hooks page's turn on the same message, when its hooks run too:
    one ``userPromptSubmit`` fire runs both sets, so a script that is a saved hook and
    a spec hook puts its output in once, as ``docs/decisions`` records.
    """
    from kiro_crew.messaging.script_hooks import with_hook_context
    from kiro_crew.prompt_segments import SOURCE_USER, PromptSegment, SegmentedPrompt

    injected = await hooks.prompt_context(is_new=is_new, prompt_turn=saved)
    if injected and not isinstance(message, SegmentedPrompt):
        # The typed text stays the user's own, so a path the hook printed is read as
        # injected text, never as an image the user attached.
        message = SegmentedPrompt([PromptSegment(SOURCE_USER, message)])
    return await with_hook_context(message, injected)


async def open_member_turn(
    client: Any, spec: TurnSpecHooks, agent: Any, message: str, *, replay: bool = False
) -> tuple[ChannelTurnHooks, str]:
    """An agent-channel member's spec hooks for one turn, and the prompt to send.

    ``agentSpawn`` fires on the first turn of each session the member runs
    (``agent._spawned_session`` names the one that fired it), and ``userPromptSubmit``
    once per message: a *replay* of the member's message on a replaced session reuses
    that message's turn (``agent._spec_hook_turn``), with the context it added.
    """
    earlier = getattr(agent, "_spec_hook_turn", None) if replay else None
    hooks = observer_hooks(client, spec, agent.session_key, message, turn=earlier)
    agent._spec_hook_turn = hooks.turn
    is_new = getattr(agent, "_spawned_session", None) is not client
    agent._spawned_session = client
    return hooks, await open_prompt(hooks, message, is_new=is_new)


async def observe(hooks: ChannelTurnHooks, event: Any) -> None:
    """Hand a streamed *event* to *hooks*: a call's names, and ``postToolUse`` once it finished.

    A mid-turn agent switch (a KAS mode switch) moves the rest of the turn to the new
    agent's hooks, as on ``kirocrew chat`` (``cli_chat_spec_hooks.switched``).
    """
    from kiro_crew.agent_sdk.drivers.acp_vocab import (
        EVENT_AGENT_SWITCHED,
        EVENT_PERMISSION_REQUEST,
        EVENT_SUBAGENT_ACTIVITY,
        EVENT_TOOL_CALL,
        EVENT_TOOL_RESULT,
    )

    kind = getattr(event, "kind", None)
    if kind == EVENT_TOOL_CALL:
        await hooks.on_tool_call(event)
    elif kind == EVENT_PERMISSION_REQUEST:
        # The id the request names the tool by is what its postToolUse matches on.
        hooks.note_permission_request(event)
    elif kind == EVENT_TOOL_RESULT:
        await hooks.on_tool_result(event)
    elif kind == EVENT_SUBAGENT_ACTIVITY:
        await hooks.on_child_result(event)
    elif kind == EVENT_AGENT_SWITCHED:
        await hooks.switched(str(getattr(event, "text", "") or ""))


async def fire_stop(hooks: ChannelTurnHooks, stop_reason: str | None, reply: str) -> None:
    """Fire ``stop`` with *reply*, redacted as the dashboard's Stop hook gets it, for a turn that landed.

    *stop_reason* is ``None`` when no completion was observed, which never fires; a
    completion fires only in the ``succeeded`` class, as the channel driver judges it.
    """
    from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_CLASS_SUCCEEDED, classify_stop_reason
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    if stop_reason is not None and classify_stop_reason(stop_reason).name == STOP_CLASS_SUCCEEDED:
        await hooks.stop(redact_credentials(redact_exfiltration_urls(reply)[0])[0])


class SessionSpecGate:
    """:func:`pre_tool_refusal` for a ``stream_and_collect`` turn on a live session.

    The ``spec_hooks`` a ``stream_and_collect`` turn asks on each permission request,
    such as a sub-agent report in its parent's session or a plain Slack auto-nudge. Read on each
    request for the agent the session runs, so a mid-turn switch is followed. Only the PreToolUse gate; no other spec event fires.
    """

    def __init__(self, client: Any, session_key: str) -> None:
        # Deferred, as in turn_spec: the agent_sdk package reaches acp.client.
        from kiro_crew.agent_sdk.capabilities import capabilities_of

        self._client = client
        self._session_key = session_key
        self.gated = capabilities_of(client).crew_fires_spec_hooks

    async def observe(self, event: Any) -> None:
        """Nothing to re-read: each request reads the spec the session runs then."""

    async def refusal(self, event: Any) -> tuple[str, bool] | None:
        """``(reason, policy_refused)``, the ``spec_floor`` shape ``_resolve_permission`` reads."""
        spec = await turn_spec(self._client, "")
        refused: list[bool] = []
        reason = await pre_tool_refusal(
            spec,
            self._client,
            event,
            self._session_key,
            on_policy_refused=lambda: refused.append(True),
        )
        return None if reason is None else (reason, bool(refused))
