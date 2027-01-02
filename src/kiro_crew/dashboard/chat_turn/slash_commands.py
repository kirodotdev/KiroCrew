"""The dashboard's local slash commands and the turn's slash gate (``_turn_slash_gate``, which
answers a local slash command before a session is claimed): /workflow, /agent and /goal, the
backend a slash command would run on, the refusal of a slash command the dashboard does not
offer, the answer to a slash command no channel can take, and the answer to a /compact the
session did not compact for (``_turn_compact_command``), with the mark a /compact carries while
it runs (``_begin_compact_command``) and the wait a Stop press gives it
(``compact_command_stop_wait``)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_KAS,
    ACP_BACKENDS_ADVERTISED_PROMPT_COMMANDS,
    advertises_prompt,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.agent_sdk.provider_identity import is_claude_code
from kiro_crew.agent_sdk.tool_gate import label_for
from kiro_crew.agent_switch_command import agent_switch_target, switch_announcement
from kiro_crew.autonudge import FINISHED_LOOP_REASONS, reason_in
from kiro_crew.autonudge_authz import normalize_banner
from kiro_crew.dashboard.chat_utils import (
    _KIRO_ONLY_BLOCKED_SLASH_COMMANDS,
    _SYNTHETIC_RECOVERY_MSGS,
    _append_compaction_notice,
    is_harness_slash_command,
    parse_workflow_command,
)
from kiro_crew.dashboard.kas_local_commands import (
    KAS_KIRO_CLI_ONLY_COMMANDS,
    answer_kas_inspect_command,
)
from kiro_crew.dashboard.kas_local_commands import answers_locally as kas_answers_locally
from kiro_crew.dashboard.mcp_typed_command import answer_typed_mcp, typed_mcp_origin
from kiro_crew.dashboard.session_directive_apply import _reset_conversation
from kiro_crew.dashboard.state import (
    HOOK_CONTINUATION_RECOVERY_PREFIX,
    MONITOR_WAKE_PREFIX,
    REFUSAL_RECOVERY_PREFIX,
    SUBAGENT_SYNTHESIS_PREFIX,
)
from kiro_crew.dashboard.turn_dispatch import release_turn_limit
from kiro_crew.messaging.commands import compact_unsupported_backend, compact_unsupported_reply
from kiro_crew.monitoring.models import MAX_NUDGE_MESSAGE_CHARS
from kiro_crew.prompt_segments import SOURCE_USER, SegmentedPrompt
from kiro_crew.quick_prompts import user_quick_prompt
from kiro_crew.security import redact
from kiro_crew.shell_parse_hint import ShellParseHint
from kiro_crew.slack.code_channels.surface import display_text
from kiro_crew.workflows.library import command_ref

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        _BLOCKED_SLASH_COMMANDS,
        ACP_BACKEND_KIRO,
        ACP_BACKEND_PROMPT_HANDLER_COMMANDS,
        ACP_BACKENDS_COMPACT,
        ACP_BACKENDS_LOCAL_CLEAR,
        ACP_BACKENDS_LOCAL_HARNESS_COMMANDS,
        MAX_PROMPT_BYTES,
        STOP_REASON_CANCELLED,
        STOP_REASON_END_TURN,
        DashboardState,
        KiroCrewConfig,
        RepeatLoopTracker,
        _ChatSlot,
        _list_aim_prompts,
        _run_chat,
        capabilities_of,
        data_home,
        effective_session_key,
        get_instance,
        logger,
        sel,
        select_provider_backend,
        subagents_attached_async,
    )
    from kiro_crew.dashboard.chat_turn.eager_spawn import schedule_eager_spawn
    from kiro_crew.dashboard.chat_turn.prompt_assembly import _expand_prompt_mention_off_loop
    from kiro_crew.dashboard.chat_turn.queue_cycle import _send_chat_done
    from kiro_crew.dashboard.chat_turn.recipient import _deliver_linked_slack_message
    from kiro_crew.dashboard.chat_turn.recovery import (
        _COMPACT_FAIL_REASON_MAX_CHARS,
        COMPACT_FRESH_SESSION_NOTICE,
        COMPACT_REPLAY_PENDING_NOTICE,
    )
    from kiro_crew.dashboard.chat_turn.segment_flush import (
        _append_command_reply,
        _cleared_segment_text,
    )
    from kiro_crew.dashboard.chat_turn.session_reset import (
        _a_completion_is_queued,
        _consume_pending_reset,
    )
    from kiro_crew.dashboard.chat_turn.turn_admission import (
        _channels_judging_turn,
        _refuse_channel_turn,
        _source_channel_mismatch,
    )
    from kiro_crew.dashboard.chat_turn.turn_context import _restore_skills_context_after_compaction
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn, _Flow
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import _drop_wire_tail
    from kiro_crew.dashboard.chat_turn.turn_stats import _context_usage_payload


async def _slash_command_backend(state: DashboardState, session_key: str) -> str:
    """The backend a slash command on *session_key* would reach.

    A positively live provider answers for itself (peeked, never created);
    otherwise the factory's member-aware selection does, so a dead row cannot
    answer for its successor.
    """
    provider = state.sessions.get_provider(session_key)
    if provider is not None and await state.sessions.is_provider_alive(session_key) is True:
        return capabilities_of(provider).backend
    from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable, crewmate_backend_pin
    from kiro_crew.members import session_backend_pick

    # The load reads and validates config.json: off the loop, for the turn's
    # gate and for the routes that ask the same question.
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    agent_cfg = cfg.agent
    pick = session_backend_pick(session_key)
    try:
        backend = select_provider_backend(
            session_key,
            getattr(agent_cfg, "member_acp_backend", ""),
            getattr(agent_cfg, "acp_backend", ""),
            backend_override=pick,
            crew_backend=crewmate_backend_pin(cfg, session_key) if pick is None else None,
            required_pick=None,
        )
    except CrewmateHarnessUnavailable:
        # Only a pre-check: the turn goes on to the session start, which refuses
        # the unstartable pin inside the turn's error handling, with its reason.
        return ACP_BACKEND_KIRO
    return backend if isinstance(backend, str) else ACP_BACKEND_KIRO


async def _manual_compact_unsupported_backend(
    state: DashboardState, session_key: str
) -> str | None:
    """Backend id when a manual ``/compact`` on *session_key* is refused, else ``None``.

    One decision with two readers: the turn's gate, which answers the command,
    and the context popover, which leaves its Compact control out. Every input
    is read here, so the two cannot differ. The live session's provider is
    authoritative when one exists (peeked, never created); otherwise the
    factory's member-aware backend selection answers, so a dead row cannot
    answer for its successor.
    """
    live_provider = state.sessions.get_provider(session_key)
    live_provider_alive = (
        await state.sessions.is_provider_alive(session_key) if live_provider is not None else None
    )
    if live_provider is not None and live_provider_alive is True:
        # The same predicate every channel's /compact gate asks.
        return compact_unsupported_backend(live_provider)
    from kiro_crew.config import load_memo

    # Off the loop: a cold memo reads and validates config.json.
    provider_kind = await asyncio.to_thread(
        load_memo.memoized, "agent.provider", KiroCrewConfig.load, lambda cfg: cfg.agent.provider
    )
    if is_claude_code(provider_kind):
        # Claude Code compacts natively in-prompt (cc_managed).
        return None
    # A dead registry row is not the harness dispatch would reach: get_or_create
    # evicts it and starts on the backend a slash command resolves. Kiro, that
    # lookup's answer for a start it cannot resolve, takes ``/compact``.
    backend = await _slash_command_backend(state, session_key)
    if backend not in ACP_BACKENDS_COMPACT:
        return backend
    return None


#: How :func:`_harness_forward` forwards a word: by a command rule, or because the live
#: session advertised it as a prompt (``ACP_BACKENDS_ADVERTISED_PROMPT_COMMANDS``).
FORWARD_COMMAND = "command"
FORWARD_ADVERTISED_PROMPT = "advertised_prompt"


async def _forwards_harness_command(
    state: DashboardState,
    session_key: str,
    first_word: str,
    *,
    cc_provider: bool,
    message: str = "",
) -> bool:
    """Whether *first_word* reaches the harness on *session_key* as a command.

    :func:`_harness_forward` with every rule on, as the app-grant send refusal reads it.
    """
    return bool(
        await _harness_forward(
            state, session_key, first_word, cc_provider=cc_provider, message=message
        )
    )


async def _harness_forward(
    state: DashboardState,
    session_key: str,
    first_word: str,
    *,
    cc_provider: bool,
    message: str = "",
    advertised_prompts: bool = True,
) -> str:
    """How *first_word* reaches the harness on *session_key* as a command, or ``""``.

    :func:`is_harness_slash_command`, with its harness-owned rule granted by the
    backend the command would reach (``runs_own_slash_commands``) as well as by the
    dormant ``claude_code`` label. Only a word that rule alone would forward pays for
    the backend lookup; a kiro-cli command name or plain text never does. A word
    naming the user's own quick prompt is a macro, like ``/plain``, so it is kept
    for ``build_message`` to expand rather than forwarded. On a backend in
    ``ACP_BACKENDS_ADVERTISED_PROMPT_COMMANDS``, with *advertised_prompts* on,
    *message* (the whole message) is forwarded when it is only the name of a prompt
    the live session advertised (:func:`_is_advertised_prompt`).
    """
    if is_harness_slash_command(first_word, cc_provider=False):
        return FORWARD_COMMAND
    if not is_harness_slash_command(first_word, cc_provider=True):
        return ""
    kind = FORWARD_COMMAND
    if not cc_provider:
        backend = await _slash_command_backend(state, session_key)
        if not capabilities_for(backend).runs_own_slash_commands:
            if not (
                advertised_prompts
                and backend in ACP_BACKENDS_ADVERTISED_PROMPT_COMMANDS
                and await _is_advertised_prompt(state, session_key, first_word, message)
            ):
                return ""
            kind = FORWARD_ADVERTISED_PROMPT
    return kind if await asyncio.to_thread(user_quick_prompt, first_word) is None else ""


async def _is_advertised_prompt(
    state: DashboardState, session_key: str, first_word: str, message: str
) -> bool:
    """Whether *message* is only ``/<name>`` of a prompt the live session advertised.

    Only a row kept as a ``prompt`` (``client_transport.bounded_commands``, which keeps
    no prompt a skill, steering file or agent also lists under its name) counts: a
    skill, steering or custom-agent row is never forwarded, nor is text after the
    name. A kiro-cli-only command stays the dashboard's; a word in ``_SLASH_COMMANDS``
    never reaches this. shortcut: the gate reads the list the session had read by now;
    on the shared runtime a list KAS sends between turns is read by the next turn's
    pre-turn drain, after this gate, so a prompt it newly lists runs from the turn after
    that. Capture at the runtime's reader if that delay matters.
    """
    if message.strip() != first_word or first_word.lower() in KAS_KIRO_CLI_ONLY_COMMANDS:
        return False
    provider = state.sessions.get_provider(session_key)
    if provider is None or await state.sessions.is_provider_alive(session_key) is not True:
        return False
    return advertises_prompt(provider.advertised_commands(), first_word[1:])


#: The line a cleared chat shows above its empty conversation.
CONVERSATION_CLEARED = (
    "Conversation cleared. Earlier messages stay visible, but the agent no longer remembers them."
)


async def clear_conversation(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    *,
    own_turn: bool = True,
    on_respawn_ended: Callable[[Exception | None], None] | None = None,
) -> bool:
    """Drop *slot*'s conversation and its plan now, and start the next engine early.

    False when the session refuses it (busy, sub-agents attached): the discard then stays
    queued for a later turn boundary, and a caller that answers "kept" takes it back.
    *own_turn* is False for a caller outside the chat's turns: a turn that runs then
    refuses the clear, one whose engine is still starting included.
    *on_respawn_ended* is ``schedule_eager_spawn``'s ``on_ended``.
    """
    await _reset_conversation(slot, session_key, {})
    torn_down = await _consume_pending_reset(state, slot, allow_discard=True, own_turn=own_turn)
    # The consumer's True also covers a queued project reset; only a spent
    # discard flag means THIS conversation was dropped.
    cleared = torn_down and not slot._pending_discard_conversation_key
    if torn_down:
        schedule_eager_spawn(state, slot, on_ended=on_respawn_ended)
    # The plan goes with the conversation, as on kiro's native /clear: a kept pill
    # would be rebuilt into the fresh one at its cold start.
    if cleared and slot.set_todo(None):
        state.broadcast_ws("todo_update", {"slot": slot.key, "todo": None})
    return cleared


async def _answer_slash_without_channel(
    state: DashboardState, slot: _ChatSlot, session_key: str, command: str, message: str = ""
) -> str:
    """Answer a harness command the backend cannot run, on a KAS session.

    The KAS spelling of :func:`_answer_slash_for_harness`, kept for the callers that
    answer only ``/clear`` or are KAS by construction.
    """
    return await _answer_slash_for_harness(
        state, slot, session_key, command, ACP_BACKEND_KAS, message
    )


async def _answer_slash_for_harness(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    command: str,
    backend: str,
    message: str = "",
) -> str:
    """Answer a harness command the backend cannot run, as a local command.

    ``/clear`` queues the discard ``reset_conversation`` queues and applies it
    through the same consumer, so the next turn starts with no memory of this
    conversation. The transcript stays, as it does for that tool. A session that
    refuses the discard (busy, sub-agents attached) keeps it queued for a later
    turn boundary. Any other command gets a notice naming *backend*'s harness as a
    person reads it.

    On KAS, ``/agent``, ``/code``, ``/context``, ``/help``, ``/hooks``, ``/knowledge``,
    ``/mcp``, ``/model``, ``/tools`` and ``/usage`` are answered by
    ``kas_local_commands`` (from the dashboard's own state, or KAS's own verb for
    ``/code``, ``/knowledge`` and ``/context add|remove|clear``); *message* is the
    whole command line, for their arguments and for those ``answers_locally``
    leaves to the notice.
    Another harness gets the notice for them.

    Returns the outcome it records: ``discarded``, ``queued``, ``shown``,
    ``switched``, ``error``, ``no_session`` or ``unsupported_backend``.
    """
    if backend == ACP_BACKEND_KAS and kas_answers_locally(message or command):
        text, outcome = await answer_kas_inspect_command(
            state, slot, session_key, message or command
        )
    elif command.lower() == "/clear":
        cleared = await clear_conversation(state, slot, session_key)
        outcome = "discarded" if cleared else "queued"
        if cleared:
            text = CONVERSATION_CLEARED
        else:
            discard_key = slot._pending_discard_conversation_key
            if (
                discard_key is not None
                and _a_completion_is_queued(slot)
                and not await subagents_attached_async(state, slot, discard_key, "clear_drop_plan")
            ):
                # Waiting only on a queued completion, which runs in the old conversation
                # with its plan: the plan goes where the discard lands.
                slot._pending_discard_drops_plan = True
            text = (
                "Clear queued. The agent is busy right now, so your next reply "
                "may still remember this conversation."
            )
    else:
        outcome = "unsupported_backend"
        harness = "KAS" if backend == ACP_BACKEND_KAS else label_for(backend)
        text = f"Warning: `{command}` doesn't work with {harness}. It was not sent to the agent."
    sel().log_tool_invocation(
        session_key=session_key,
        agent=slot.agent or "kirocrew",
        source="dashboard",
        tool_name=command,
        tool_kind="slash_command",
        outcome=outcome,
        metadata={"slot": slot.key},
    )
    _append_command_reply(slot, text)
    state.push_slots_update()
    return outcome


async def _handle_workflow_command(
    state: "DashboardState", slot: "_ChatSlot", message: str, session_key: str
) -> None:
    """List saved workflows or run one exactly from ``/workflow``."""
    parsed = parse_workflow_command(message)
    if parsed is None:
        return
    workflow_ref, input_text = parsed
    workflow_service = getattr(state, "workflow_service", None)
    outcome = "ok"
    if workflow_service is None:
        text = "Saved workflows are not available in this runtime."
        outcome = "unavailable"
    elif not workflow_ref:
        # A workflow neither of whose refs reaches it has no command that
        # runs it, so this list leaves it out; the library in Customize >
        # Workflows still shows it.
        definitions = [
            definition
            for definition in await asyncio.to_thread(workflow_service.list_definitions)
            if command_ref(definition)
        ]
        if not definitions:
            text = "No saved workflows yet. Create one under Customize > Workflows."
            outcome = "empty"
        else:
            lines = ["**Saved workflows** — run one with `/workflow <name> [input]`\n"]
            for definition in definitions:
                description = definition.get("description") or ""
                suffix = f" — {description}" if description else ""
                lines.append(
                    f"- `/workflow {command_ref(definition)}` "
                    f"(revision {definition.get('revision')}){suffix}"
                )
            text = "\n".join(lines)
    else:
        started = await workflow_service.start_definition(
            workflow_ref,
            input_text=input_text,
            author=session_key,
            session_key=session_key,
        )
        if "run_id" not in started:
            text = str(started.get("error") or "Could not start the saved workflow.")
            outcome = "error"
        else:
            # When the slug does not reach this workflow (a removed workflow
            # holds it, or another one answers to it first), only the ref typed
            # (its id) starts it; naming the slug would offer another command.
            shadowed = started.get("shadowed_refs") or []
            shown = workflow_ref if started.get("slug") in shadowed else started.get("slug")
            text = (
                f"Started `/workflow {shown or workflow_ref}` as "
                f"`{started.get('run_id')}` from revision {started.get('revision')}. "
                "Its result will appear here when it finishes."
            )
    _append_command_reply(slot, text)
    sel().log_tool_invocation(
        session_key=session_key,
        agent=slot.agent or "kirocrew",
        source="dashboard",
        tool_name="/workflow",
        tool_kind="slash_command",
        outcome=outcome,
        metadata={"slot": slot.key, "workflow": workflow_ref},
    )
    state.push_slots_update()


async def _handle_agent_command(
    state: "DashboardState", slot: "_ChatSlot", agent: str, session_key: str
) -> None:
    """Handle ``/agent <name>`` through the same transaction as the agent picker.

    Runs inside the slot's own turn, before it acquires a session, so the
    switch is told it is that turn (``own_turn``) rather than refusing on the
    slot's own ``running`` flag. ``template`` because kiro-cli's ``/agent``
    names agent specs, and a stated kind refuses a name nothing answers rather
    than committing it with the default agent answering the next turn. The
    caller is never treated as the owner: the text can come from any allowed
    channel user.
    """
    # Call-time import: chat_handlers imports this module.
    from kiro_crew.dashboard.chat_handlers import (
        SlotAgentSwitchCaller,
        agent_switch_outcome,
        switch_slot_agent,
    )

    resp = await switch_slot_agent(
        state, slot, slot.key, agent, "template", SlotAgentSwitchCaller.for_turn(slot)
    )
    ok, body = agent_switch_outcome(resp)
    if ok:
        text = switch_announcement(str(body.get("agent") or agent), str(body.get("warning") or ""))
    else:
        reason = str(body.get("error") or "the switch was refused")
        text = f"Warning: Could not switch to agent `{agent}`: {reason}"
    _append_command_reply(slot, text)
    sel().log_tool_invocation(
        session_key=session_key,
        agent=slot.agent or "kirocrew",
        source="dashboard",
        tool_name="/agent",
        tool_kind="slash_command",
        outcome="ok" if ok else "error",
        metadata={"slot": slot.key, "agent": agent, "status": resp.status},
    )
    if ok:
        state.broadcast_ws("slot_agent_switch", {"slot": slot.key, "agent": str(slot.agent)})
    state.push_slots_update()
    if getattr(slot, "_turn_channel_origin", False) is True:
        # The turn ends before the reply mirror, so the Slack thread the command was
        # typed in is told directly, as for ``/mcp``. A paused link stays silent.
        # The line repeats what was typed, and the thread has other readers than the
        # owner: it is masked as a channel post, also with the owner's redaction off.
        await _deliver_linked_slack_message(
            state, slot, getattr(state, "sessions", None), session_key, display_text(text)
        )


async def _handle_goal_command(state: "DashboardState", slot: "_ChatSlot", message: str) -> None:
    """Handle the ``/goal`` slash command (v0 self-verdict loop).

    Extracted from ``_run_chat`` so it is unit-testable in isolation. Pure glue
    over the async ``AutoNudgeService`` (``add`` / ``get_by_slot`` / ``remove``);
    no autonudge-internals change. Subcommands: ``status`` (default/empty),
    ``clear``, else arm with an optional ``--max N`` budget (default 50, clamped
    1..50).
    """
    _goal_svc = get_instance()
    _parts = message.split(None, 1)
    _rest = _parts[1].strip() if len(_parts) > 1 else ""
    _outcome, _error = "ok", ""
    if _goal_svc is None:
        body = (
            "Goal loops are unavailable (AutoNudge is disabled). "
            "Set `KIROCREW_AUTONUDGE=1` and restart the gateway."
        )
    elif _rest in ("", "status"):
        _loop = _goal_svc.get_by_slot(slot.key)
        if _loop is not None and getattr(_loop, "active", True):
            _cap = _loop.max_cycles or "∞"
            body = f"Active goal (budget {_cap} turns). " "Use `/goal clear` to stop it."
        elif _loop is not None:
            # The slot holds a record the service KEPT after it stopped -- a goal
            # its stop file finished, a paused one, a bound reached -- which is
            # not an active goal and must not read as one. The reason is the
            # service's own code; ``/goal clear`` removes the record either way.
            _why = getattr(_loop, "stopped_reason", "") or "stopped"
            _ended = "finished" if reason_in(_why, FINISHED_LOOP_REASONS) else "stopped"
            body = (
                f"Goal {_ended} ({_why}); it is not running. "
                "Use `/goal clear` to clear it, or `/goal <objective>` to set a new one."
            )
        else:
            body = (
                "No active goal. Set one with `/goal <objective>` "
                "(optionally `/goal --max N <objective>`)."
            )
    elif _rest == "clear":
        _loop = _goal_svc.get_by_slot(slot.key)
        if _loop is not None:
            await _goal_svc.remove(_loop.id, stop_reason="goal_cleared")
            body = "Goal cleared."
        else:
            body = "No active goal to clear."
    else:
        _max_cycles = 50
        _objective = _rest
        _m = re.match(r"--max\s+(\d+)\s+(.*)", _rest, re.DOTALL)
        if _m:
            _max_cycles = max(1, min(50, int(_m.group(1))))
            _objective = _m.group(2).strip()
        elif _rest.startswith("--max"):
            _objective = ""
        _slug = re.sub(r"[^A-Za-z0-9._-]", "_", slot.key)
        _sentinel = str(data_home() / "goal-stop" / f"{_slug}.stop")
        _nudge = (
            f"Goal: {_objective}\n"
            "Each idle cycle, in order: "
            f'(1) if the file {_sentinel} exists -> autonudge_stop(reason="sentinel") and stop; '
            "(2) if the goal is fully met by concrete evidence (a passing test, a built file, "
            'command output — not a guess) -> autonudge_stop(reason="goal met"), post a one-line '
            "summary citing the evidence, and stop; "
            "(3) else do ONE atomic step (<=5 tool calls) and make the deliverable durable "
            "(write the file / run the check) before claiming progress.\n"
            "Guardrails: never git push; never read credential files. Hard blocker -> state it once and "
            f'autonudge_stop(reason="blocked"). Budget {_max_cycles} cycles (service stops at '
            "the cap). One short progress line per cycle."
        )
        if not _objective:
            body = "Usage: `/goal <objective>` or `/goal --max N <objective>`."
        elif (_over := len(_nudge) - MAX_NUDGE_MESSAGE_CHARS) > 0:
            # Measured as built, since the loop stores and sends the instructions too.
            _outcome = "denied"
            _error = f"message too long (max {MAX_NUDGE_MESSAGE_CHARS} chars)"
            body = f"Goal not set: {_error}. Characters to cut from the goal: {_over}."
        else:
            Path(_sentinel).unlink(missing_ok=True)
            await _goal_svc.add(
                slot.key,
                message=_nudge,
                idle_secs=15,
                max_cycles=_max_cycles,
                stop_sentinel_path=_sentinel,
                # The objective is the reader-facing row; the full instruction
                # above is served by GET /api/autonudge. Routed through the
                # authorizer's ``normalize_banner`` so this producer gets the
                # SAME redaction + cap policy as the REST/MCP paths. ``truncate``
                # (not a pre-slice) because the objective is arbitrarily long:
                # the FULL text is redacted first and only then cut to the cap,
                # so a credential straddling the cap boundary is masked whole
                # rather than sliced into a raw prefix.
                banner=normalize_banner(_objective, absent_ok=True, truncate=True)[0],
                admission_check=lambda: state.get_slot(slot.key) is slot,
            )
            body = (
                f"⊙ Goal set ({_max_cycles}-turn budget): {_objective}\n\n"
                "I'll work toward it across turns and stop when it's met "
                "(verified by evidence) — or run `/goal clear` to stop."
            )
    sel().log_tool_invocation(
        session_key=slot.key,
        agent=slot.agent or "kirocrew",
        source="dashboard",
        tool_name="/goal",
        tool_kind="slash_command",
        outcome=_outcome,
        error=_error,
        metadata={"slot": slot.key},
    )
    _append_command_reply(slot, body)
    state.push_slots_update()
    if _outcome == "denied" and slot._turn_channel_origin is True:
        # The turn ends before the reply mirror, so the thread the goal was typed
        # in is told directly: its sender does not see the dashboard's row. A paused
        # link stays silent, as for every answer: a person chose "Replies paused" in
        # the dashboard, whose row still shows this one, and a refusal must not undo it.
        await _deliver_linked_slack_message(
            state, slot, getattr(state, "sessions", None), effective_session_key(slot), body
        )


def _refuse_blocked_slash(turn) -> None:
    first_word = turn.first_word
    slot = turn.slot
    state = turn.state
    sel().log_tool_invocation(
        session_key="",
        agent=slot.agent or "kirocrew",
        source="dashboard",
        tool_name=first_word,
        tool_kind="slash_command",
        outcome="blocked",
        metadata={"slot": slot.key},
    )
    # Recorded like every command answer: a Regenerate of this command
    # replaces its previous reply with this row (``regenerate_swap``).
    _append_command_reply(slot, f"Warning: `{first_word}` is not available in the dashboard.")
    state.push_slots_update()


async def _turn_slash_gate(turn: _ChatTurn) -> _Flow | None:
    """Answer the local slash commands before a session is claimed."""
    _commands_off = turn._commands_off
    _directive_channel_origin = turn._directive_channel_origin
    _directive_self_wake = turn._directive_self_wake
    _directive_user_origin = turn._directive_user_origin
    _prompt_depth = turn._prompt_depth
    _responsive_human = turn._responsive_human
    _responsive_protected = turn._responsive_protected
    _synthetic_payload = turn._synthetic_payload
    _turn_actor = turn._turn_actor
    message = turn.message
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    turn_exit = turn.turn_exit
    # A Slack channel's words run only on that channel's agent, and a local
    # command acts before admission judges the turn: judge it here first.
    # `/agent <the channel's agent>` stays reachable, the switch onto it.
    if not _commands_off and message.lstrip().startswith("/"):
        _source_channels = _channels_judging_turn(turn, slot)
        if _source_channels:
            _required = await _source_channel_mismatch(_source_channels, slot, session_key)
            if _required is not None and (
                _required == "<unknown>" or agent_switch_target(message.strip()) != _required
            ):
                _refuse_channel_turn(slot, "chat_runner.slash_gate")
                return _Flow.END
    # Same call, same result, again and again: told once per call (repeat_loop).
    _repeat_loop = RepeatLoopTracker()
    turn._repeat_loop = _repeat_loop
    # A shell command KAS could not parse: how to rewrite it, told once (shell_parse_hint).
    turn._shell_parse_hint = ShellParseHint()
    # Whether this turn already said "will compact after this turn" (once per turn).
    _compact_after_turn_noticed = False
    turn._compact_after_turn_noticed = _compact_after_turn_noticed
    # Whether the current denied batch's cascade already steered its one
    # cause-specific notice. One notice covers the whole cascaded remainder, so
    # this stops the second and later members from repeating it; re-armed each
    # time ``slot._batch_rejected`` is set, so a second batch denied later in
    # the same turn gets its own notice.
    turn._batch_cascade_steered = False
    # Track how deep an unbroken hook-continuation run is, so the Stop hook can
    # see it: each consecutive hook continuation is one deeper; any other turn
    # (a real user message, a refusal recovery) breaks the run and resets it.
    # Gate on synthetic provenance, not the marker text alone: a real dequeued
    # continuation carries _synthetic_payload, but a user who types the marker
    # verbatim is ordinary speech and must not inflate the depth a gate hook
    # sees (would let a spoofed message drive the hook's self-limit).
    # The runner's own continuation (no reply, a compaction, a leaked budget line)
    # is the rest of the turn it continues, not a turn between two others: resetting
    # either count below, it would let a hook or a refusing handle run past its cap.
    _continues_a_turn = _synthetic_payload and message in _SYNTHETIC_RECOVERY_MSGS
    if _synthetic_payload and message.startswith(HOOK_CONTINUATION_RECOVERY_PREFIX):
        slot._hook_continuation_depth += 1
    elif not _continues_a_turn:
        slot._hook_continuation_depth = 0
    # The same run count for refusal recoveries, on the same provenance gate: it
    # bounds the recoveries owed for the transport's own refusals
    # (``_fold_host_refusals``). A hook continuation keeps it: that turn resets
    # the hook depth above, so if it reset this one too, a hook that blocks and a
    # handle that refuses on every turn would take turns resetting each other's
    # count and neither cap would hold. Every other turn resets it, the gateway's
    # own too (a heartbeat, a workflow follow-up, a sub-agent synthesis), so on a
    # slot no person types in the cap still counts recoveries in a row and not
    # over the slot's whole life.
    if _synthetic_payload and message.startswith(REFUSAL_RECOVERY_PREFIX):
        slot._refusal_recovery_depth += 1
    elif not _continues_a_turn and not (
        _synthetic_payload and message.startswith(HOOK_CONTINUATION_RECOVERY_PREFIX)
    ):
        slot._refusal_recovery_depth = 0
    # Runner-authored continuations are orchestration, not user input, and the
    # post-fan-out synthesis prompt is one too: never mirror either to linked
    # surfaces (Slack/Telegram) as if the user typed it — only the assistant reply
    # is delivered. A recovery that replays the user's own message is NOT covered,
    # because that text is the user's; the queue entry distinguishes the two so a
    # user who types a marker verbatim still counts as ordinary user speech.
    _is_synthetic = _synthetic_payload or message.startswith(SUBAGENT_SYNTHESIS_PREFIX)
    turn._is_synthetic = _is_synthetic

    # ── Slash commands: detect early, before session acquisition ──
    # Every command branch keys on ``first_word``: _run_chat's harness forward
    # (``is_slash``), the blocked set and the local commands below (/goal, /workflow,
    # /prompts, /compact). With commands off the word is not read at all, so a
    # hand-off entry reaches the model as the text it is, whatever it opens with.
    first_word = message.split()[0] if message.strip() and not _commands_off else ""
    turn.first_word = first_word
    from kiro_crew.config import load_memo

    _is_cc_provider = is_claude_code(
        load_memo.memoized("agent.provider", KiroCrewConfig.load, lambda cfg: cfg.agent.provider)
    )
    # Named rather than inlined so the quick-prompt exception is one testable rule
    # instead of a condition only reachable by driving the whole of _run_chat: a macro
    # must NOT be forwarded to the harness as a command.
    # An app's turn never takes the advertised-prompt forward: its send was judged by
    # the app-grant refusal when it arrived, maybe before the session advertised the
    # prompt, so the words stay text, as they were then. Nor does a turn restored from
    # disk, whose entry names no actor (``sanitize_restored_queue``).
    _forward = await _harness_forward(
        state,
        session_key,
        first_word,
        cc_provider=_is_cc_provider,
        message=message,
        advertised_prompts=turn._turn_actor != "app" and not turn._turn_provenance_restored,
    )
    is_slash = bool(_forward)
    turn.is_slash = is_slash
    # Linked surfaces still hear a command only the backend's own rule forwards
    # (``runs_own_slash_commands``: Claude Code's ``/review``, a skill): it answers
    # like a prompt. A kiro-cli command name, or a word the ``claude_code`` label
    # forwards, keeps its echo and reply off the linked Slack thread and channels.
    _slash_withholds_mirror = is_harness_slash_command(first_word, cc_provider=_is_cc_provider)
    turn._slash_withholds_mirror = _slash_withholds_mirror
    _this_turn_is_clear = is_slash and first_word.lower() == "/clear"
    turn._this_turn_is_clear = _this_turn_is_clear

    # Commands that are impossible on every harness stay a true pre-dispatch
    # gate: refusing them creates and consumes no session. The harness-specific
    # subtraction is decided only after get_or_create in _turn_admit returns the exact
    # provider that would execute it. A registry peek is not authoritative:
    # get_or_create probes liveness and can evict a dead row, then build the
    # opposite harness from the current factory defaults.
    if first_word in (_BLOCKED_SLASH_COMMANDS - _KIRO_ONLY_BLOCKED_SLASH_COMMANDS):
        _refuse_blocked_slash(turn)
        return _Flow.END

    # ── /mcp add|remove the person typed: an mcp.server card on every harness ──
    # Only the person's own words: a wake, a synthetic prompt or an app's message
    # keeps the existing path. A channel turn gets the MCP Servers page reply.
    _typed_mcp = (
        typed_mcp_origin(turn, message, synthetic=bool(_is_synthetic))
        if first_word == "/mcp"
        else None
    )
    if _typed_mcp is not None:
        turn_exit.local_command = first_word

        async def _reply_to_thread(text: str) -> None:
            # The turn ends here, before the reply mirror, so the linked Slack
            # thread is told directly, as the other early-ending notices are.
            # shortcut: other linked channels see only the dashboard row; route
            # them through the fenced cross-surface leg if one is ever needed.
            await _deliver_linked_slack_message(
                state, slot, getattr(state, "sessions", None), session_key, text
            )

        await answer_typed_mcp(
            state,
            slot,
            session_key,
            message,
            channel=_typed_mcp == "channel",
            reply_with=_append_command_reply,
            reply_to_channel=_reply_to_thread,
        )
        return _Flow.END

    # ── /goal: arm / clear a goal-driven self-verdict loop (v0) ──
    # v0 rides AutoNudgeService unchanged: the nudge instructs the agent to
    # self-check its Definition of Done each cycle and call autonudge_stop when
    # met.
    if first_word == "/goal":
        turn_exit.local_command = first_word
        await _handle_goal_command(state, slot, message)
        return _Flow.END

    if first_word == "/workflow":
        turn_exit.local_command = first_word
        await _handle_workflow_command(state, slot, message, session_key)
        return _Flow.END

    # ── /agent <name>: Crew's own agent switch, never kiro-cli's ──
    # Every surface that reaches a slot through this runner (the split pane,
    # a Slack thread linked to a dashboard chat) gets the switch the agent
    # picker makes. The main composer already sends it there before the
    # message is ever posted.
    _agent_target = agent_switch_target(message) if first_word == "/agent" else None
    if _agent_target is not None:
        turn_exit.local_command = first_word
        await _handle_agent_command(state, slot, _agent_target, session_key)
        return _Flow.END

    # ── /prompts: handle locally instead of forwarding to kiro-cli ──
    if first_word == "/prompts":
        turn_exit.local_command = first_word

        args = message.split(None, 2)  # /prompts [get] [name]
        sub = args[1] if len(args) > 1 else ""

        if sub == "get" and len(args) > 2:
            # /prompts get <name> — invoke the prompt in this chat
            name = args[2]
            # Off the loop for the same reason as the @mention path in _turn_admit.
            expanded, status = await _expand_prompt_mention_off_loop(f"@{name}", state, slot)
            if status == "ok":
                sel().log_tool_invocation(
                    session_key="",
                    agent=slot.agent or "kirocrew",
                    source="dashboard",
                    tool_name="prompt_expansion",
                    tool_kind="prompt",
                    outcome="ok",
                    metadata={"mention": f"@{name}", "slot": slot.key, "via": "/prompts get"},
                )
                # Re-enter _run_chat with the expanded message (depth=1, no further
                # expansion). The actor travels with it: the nested turn has the same
                # author as the one that carried the mention, and the resolver's
                # fallback is ``user``, so dropping it here would record a person
                # who never typed anything.
                # The nested call is a whole turn with its own exit guard, so the
                # tail is its to run, however it ends, and so is the turn's time limit.
                turn_exit.handed_off = True
                release_turn_limit(turn_exit.runner)
                # The caller's trace id (tracing/inbound.py) goes to the nested turn,
                # the one that produces the reply.
                from kiro_crew.tracing import inbound as trace_inbound

                trace_inbound.hand_back(turn._recovery_turn_id)
                await _run_chat(
                    state,
                    slot,
                    expanded,
                    _prompt_depth=1,
                    _responsive_human=_responsive_human,
                    _responsive_protected=_responsive_protected,
                    _directive_user_origin=_directive_user_origin,
                    _directive_self_wake=_directive_self_wake,
                    _directive_channel_origin=_directive_channel_origin,
                    _directive_source_channels=getattr(turn, "_directive_source_channels", ()),
                    _card_origin=turn._card_origin,
                    # Whose turn it is, for its cards and their late answers
                    # (``approval_opener``): the nested turn is the same request.
                    _directive_owner_origin=turn._directive_owner_origin,
                    _directive_teammate_origin=turn._directive_teammate_origin,
                    _live_sender_key=turn._vouched_sender,
                    _outside_text=turn._outside_text,
                    _listed_sender=turn._listed_sender,
                    _outside_sender=turn._outside_sender,
                    _turn_provenance_restored=turn._turn_provenance_restored,
                    _approval_opener=turn._approval_opener,
                    _mirror_reply_only=turn._mirror_reply_only,
                    _prompt_on_channel=turn._prompt_on_channel,
                    _slack_voice=turn._slack_voice,
                    _turn_actor=_turn_actor,
                    _sound_automation=turn._sound_automation,
                    _current_message=turn._current_replay_message,
                    _message_is_typed=turn._message_is_typed,
                    _queued_entries=turn._queued_entries,
                    _capped_request=getattr(turn, "_runs_request", False),
                    # A package's prompt body is context; the words
                    # typed after the name stay the person's.
                    _typed_beside_mention=(
                        "".join(text for source, text in expanded.segments if source == SOURCE_USER)
                        if isinstance(expanded, SegmentedPrompt)
                        else None
                    ),
                )
            elif status == "blocked":
                sel().log_tool_invocation(
                    session_key="",
                    agent=slot.agent or "kirocrew",
                    source="dashboard",
                    tool_name="prompt_expansion",
                    tool_kind="prompt",
                    outcome="blocked",
                    metadata={"mention": f"@{name}", "slot": slot.key, "via": "/prompts get"},
                )
                _append_command_reply(slot, f"Prompt `{name}` blocked — sensitive path.")
                state.push_slots_update()
            elif status == "too_large":
                sel().log_tool_invocation(
                    session_key="",
                    agent=slot.agent or "kirocrew",
                    source="dashboard",
                    tool_name="prompt_expansion",
                    tool_kind="prompt",
                    outcome="too_large",
                    metadata={"mention": f"@{name}", "slot": slot.key, "via": "/prompts get"},
                )
                _append_command_reply(
                    slot,
                    f"Warning: Prompt `{name}` exceeds size limit ({MAX_PROMPT_BYTES // 1000}KB).",
                )
                state.push_slots_update()
            elif status == "wrong_encoding":
                # Its refusal, naming the file's encoding, came back as the chip.
                sel().log_tool_invocation(
                    session_key="",
                    agent=slot.agent or "kirocrew",
                    source="dashboard",
                    tool_name="prompt_expansion",
                    tool_kind="prompt",
                    outcome="wrong_encoding",
                    metadata={"mention": f"@{name}", "slot": slot.key, "via": "/prompts get"},
                )
            else:
                sel().log_tool_invocation(
                    session_key="",
                    agent=slot.agent or "kirocrew",
                    source="dashboard",
                    tool_name="prompt_expansion",
                    tool_kind="prompt",
                    outcome="not_found",
                    metadata={"mention": f"@{name}", "slot": slot.key, "via": "/prompts get"},
                )
                _append_command_reply(slot, f"Error: Prompt `{name}` not found.")
                state.push_slots_update()
            return _Flow.END

        # /prompts or /prompts list — show available prompts
        try:
            # _list_aim_prompts walks the (possibly large or edition-supplied)
            # prompt_source_roots() with rglob + file reads; keep it off the
            # event loop so a slow/network-backed root can't stall the gateway.
            # Pass THIS slot's project so its local prompts are listed per-slot
            # (fail-closed to global-only when the slot has no project).
            project_dir = Path(slot.project) if slot.project else None
            prompts = await asyncio.to_thread(_list_aim_prompts, project_dir)
        except Exception:
            prompts = []
        if not prompts:
            where = "`~/.kiro/prompts/`"
            if project_dir is not None:
                where += ", or in this project's `.kiro/prompts/`"
            _append_command_reply(slot, f"No prompts found. Create prompts in {where}.")
            sel().log_tool_invocation(
                session_key="",
                agent=slot.agent or "kirocrew",
                source="dashboard",
                tool_name="prompt_list",
                tool_kind="prompt",
                outcome="empty",
                metadata={"count": 0, "slot": slot.key, "via": "/prompts"},
            )
            state.push_slots_update()
            return _Flow.END
        lines = ["**Available Prompts** — type `@name` to invoke\n"]
        by_source: dict[str, list] = {}
        for p in prompts:
            (by_source.setdefault(p["source"], [])).append(p)
        for src, items in sorted(by_source.items()):
            label = "User Prompts" if src in ("aim", "package") else f"User Prompts ({src})"
            turn.label = label
            lines.append(f"\n**{label}:**")
            for p in items:
                desc = f" — {p['description']}" if p["description"] else ""
                lines.append(f"- `@{p['fullName']}`{desc}")
        text = "\n".join(lines)
        _append_command_reply(slot, text)
        sel().log_tool_invocation(
            session_key="",
            agent=slot.agent or "kirocrew",
            source="dashboard",
            tool_name="prompt_list",
            tool_kind="prompt",
            outcome="ok",
            metadata={"count": len(prompts), "slot": slot.key, "via": "/prompts"},
        )
        state.push_slots_update()
        return _Flow.END

    # Refuse local-only commands before a claim can spawn or wait on a provider.
    # A positively live row answers for itself; otherwise use allocation's
    # member-aware successor selection. Acquisition still confirms support,
    # because the provider can be replaced between this probe and the claim.
    if first_word in _KIRO_ONLY_BLOCKED_SLASH_COMMANDS:
        _todos_backend = await _slash_command_backend(state, session_key)
        if not capabilities_for(_todos_backend).supports_native_todos:
            _refuse_blocked_slash(turn)
            return _Flow.END

    # ── Manual /compact capability gate ──
    # KAS never answers the /compact prompt with a compaction status (its
    # summarization_* frames fire only for KAS-initiated auto-summarization),
    # so dispatching the command would strand the deferred
    # wait_for_compaction() for the full COMPACT_WAIT_TIMEOUT_SECS. KAS manages
    # compaction itself — the same relationship the cc_managed decline encodes
    # for Claude-Code sessions — so answer informationally, as a LOCAL command.
    #
    # Placed HERE, ahead of _turn_admit's OPTIONS-expiry boundary and before any
    # session is acquired, so a refused /compact behaves as if the turn never
    # started: no pending Slack OPTIONS control is struck through, no session is
    # created, and no one-shot first-turn state (history replay, resume sid,
    # session-map binding, compaction override) can be consumed or destroyed.
    # The live session's provider is authoritative when one exists (peeked,
    # never created); otherwise use the factory's member-aware backend
    # selection, so a dead row cannot answer for its successor.
    if first_word == "/compact":
        _compact_unsupported = await _manual_compact_unsupported_backend(state, session_key)
        # The isinstance guard means only a positively named unsupported
        # backend id is refused — a mocked provider's truthy attribute never
        # reads as one.
        if isinstance(_compact_unsupported, str) and _compact_unsupported:
            sel().log_tool_invocation(
                session_key=session_key,
                agent=slot.agent or "kirocrew",
                source="dashboard",
                tool_name=first_word,
                tool_kind="slash_command",
                outcome="auto_managed_backend",
                metadata={"backend": _compact_unsupported, "slot": slot.key},
            )
            # The shared three-arm reply, not a sentence of this surface's own.
            # The harness self-manages for only one backend outside
            # ``ACP_BACKENDS_COMPACT``, and this is the dashboard, where a wrong
            # claim is most visible. The markdown register matches what that
            # helper emits.
            _append_command_reply(slot, compact_unsupported_reply(_compact_unsupported))
            state.push_slots_update()
            return _Flow.END

    # ── Harness commands on KAS, which has no command channel ──
    # (``ACP_BACKENDS_LOCAL_HARNESS_COMMANDS``; GET /api/slash-commands reads the
    # same set to leave these commands out of the / menu.)
    # The session handle runs a command natively only on kiro-cli; KAS gets it
    # as session/prompt text, and KAS has no built-in /clear there, so the
    # model reads "/clear" as a request and the conversation stays. KAS also
    # refuses _kiro.dev/commands/execute itself, so that verb is no way out.
    # Answer here instead, before any session work: /clear takes the same discard
    # reset_conversation queues, /agent, /context, /help, /hooks, /mcp, /model, /tools
    # and /usage are read from the dashboard's own state, /context add|remove|clear,
    # /code and /knowledge go to KAS's own verbs (kas_local_commands), and every
    # other command gets a notice rather than
    # reaching the model. /compact passes through: on KAS the session handle
    # sends it as the engine's own compaction verb, not as prompt text. A /todos
    # that got past its own gate is on a harness that runs it natively.
    # The other harnesses in ACP_BACKENDS_LOCAL_CLEAR have no /clear of their own
    # either, or (claude) run one Crew cannot observe, so /clear alone is answered
    # here for them too. A harness with a row in ACP_BACKEND_PROMPT_HANDLER_COMMANDS
    # (codex, opencode, mimocode, pi, deepseek, goose, copilot, antigravity) keeps
    # the prompt path only for the commands in its row; its other commands get the
    # notice, as on KAS.
    # A kiro-cli command that is not a Crew harness command (/knowledge, /effort,
    # /plan, /rewind) is answered here on KAS alone; anywhere else it stays text.
    # The user's own quick prompt of that name is a macro and keeps the text path.
    _kas_only_word = (
        not is_slash
        and first_word.lower() in KAS_KIRO_CLI_ONLY_COMMANDS
        and await asyncio.to_thread(user_quick_prompt, first_word) is None
    )
    # A word forwarded because the live session advertised it as a prompt is the
    # harness's to run, so it gets no answer here.
    if (
        (is_slash or _kas_only_word)
        and not _is_cc_provider
        and first_word != "/compact"
        and first_word not in _KIRO_ONLY_BLOCKED_SLASH_COMMANDS
        and _forward != FORWARD_ADVERTISED_PROMPT
    ):
        _command_backend = await _slash_command_backend(state, session_key)
        _runs_from_prompt = ACP_BACKEND_PROMPT_HANDLER_COMMANDS.get(_command_backend)
        if (
            _command_backend == ACP_BACKEND_KAS
            if _kas_only_word
            else (
                _command_backend in ACP_BACKENDS_LOCAL_HARNESS_COMMANDS
                or (_runs_from_prompt is not None and first_word not in _runs_from_prompt)
            )
        ) or (_this_turn_is_clear and _command_backend in ACP_BACKENDS_LOCAL_CLEAR):
            turn_exit.local_command = first_word
            await _answer_slash_for_harness(
                state, slot, session_key, first_word, _command_backend, message
            )
            return _Flow.END

    _is_monitor_wake = message.startswith(MONITOR_WAKE_PREFIX)
    turn._is_monitor_wake = _is_monitor_wake
    _acquired = False
    turn._acquired = _acquired
    # Whether this turn holds the session-switch lock (see the acquire in _turn_admit);
    # read by _turn_record_outcome (chat_turn/queue_cycle.py), from _run_chat's finally, so
    # an exit between acquire and release never leaks it.
    turn._dispatch_lock_held = False
    _mirror_stream_ts: str = ""
    turn._mirror_stream_ts = _mirror_stream_ts
    turn._mirror_stream_messages_noted = None
    turn._mirror_stream_started_at = 0.0
    turn._mirror_stream_lock = asyncio.Lock()
    turn._mirror_stream_renewal = None
    # The task stream opens lazily on the first mirrored tool call; one attempt
    # per turn, so a stream Slack refuses is not re-requested on every tool.
    turn._mirror_stream_tried = False
    # ts of the mirror's "Thinking…" placeholder; "" once it has been deleted.
    turn._mirror_thinking_ts = ""
    # Whether this turn posted its prompt echo; a recovery requeue reads it.
    turn._mirror_echo_posted = False
    # Whether the owner was told Slack did not reconnect (``slack_reply_client``).
    turn._mirror_owner_told = False
    _mirror_chan: str | None = ""
    turn._mirror_chan = _mirror_chan
    _mirror_active_task = ""
    turn._mirror_active_task = _mirror_active_task
    _mirror_active_task_title = ""
    turn._mirror_active_task_title = _mirror_active_task_title
    turn._mirror_refinable_call = None
    _mirror_thread: str | None = ""
    turn._mirror_thread = _mirror_thread
    # Where mirrored posts go: `_mirror_thread`, or None (top-level) for a Slack
    # code channel's own session. `_mirror_thread` keeps its ownership meaning.
    _mirror_post_ts: str | None = ""
    turn._mirror_post_ts = _mirror_post_ts
    # Filled at dispatch (``recipient.app_link_verdicts``); until then no thread is cleared.
    turn._slack_link_verdicts = {}
    turn._code_channel_turn = False
    _mirror_task_counter = 0
    turn._mirror_task_counter = _mirror_task_counter
    _memory_preparation_admitted = False
    turn._memory_preparation_admitted = _memory_preparation_admitted
    # Zero until _turn_admit writes the marker, so a cancellation that lands during
    # startup admission has nothing to clear.
    _local_turn_marker_generation = 0
    turn._local_turn_marker_generation = _local_turn_marker_generation
    # Bound before _run_chat's main try because cancellation may land while this turn
    # waits for shared memory preparation, before any provider is allocated.
    client: Any = None
    turn.client = client
    # The pre-acquisition gate accepted this command. Keep its deferred OPTIONS
    # drain owned by _turn_release_session (chat_turn/session_reset.py), from _run_chat's
    # finally, until acquisition either refuses or drains it.
    _deferred_options_expiry = (
        _prompt_depth == 0 and first_word in _KIRO_ONLY_BLOCKED_SLASH_COMMANDS
    )
    turn._deferred_options_expiry = _deferred_options_expiry
    return None


def _compact_empty_session_notice(turn: _ChatTurn) -> str:
    """The notice for a /compact whose session holds no conversation yet, else ``""``.

    kiro-cli ends such a turn with "Conversation too short to compact." and sends
    no compaction status, so awaiting one would hold the chat for the whole
    compaction timeout. Two cases. A slash command never delivers a pending
    replay, so the lease is still armed and the provider session is empty. And a
    FRESH provider session (a brand-new chat) that no ordinary prompt has reached
    yet: the first-turn history debt is armed at admission and only a kept
    non-slash turn settles it, so the native session holds nothing.
    """
    if turn._replay_pending:
        return COMPACT_REPLAY_PENDING_NOTICE
    if (
        not capabilities_of(turn.client).compacts_inline
        and turn.state.sessions.first_turn_history_owed_pending(turn.session_key) is True
    ):
        return COMPACT_FRESH_SESSION_NOTICE
    return ""


def _begin_compact_command(turn: _ChatTurn) -> None:
    """Mark the /compact this turn sends as the compaction it is, before it is sent.

    The turn runs the compaction, not a prompt, so a steer has nothing to join
    and waits in the queue (``steer_into_running_turn``), and the chat shows the
    compacting state rather than "Thinking…" from the start: on a backend that
    reports the compaction only when it ends, nothing else says so. A session
    with nothing to compact answers at once, so it gets no frame.
    """
    turn.slot._compact_command_turn = True
    if not _compact_empty_session_notice(turn):
        turn.state.broadcast_ws(
            "chat_message", {"slot": turn.slot.key, "role": "compacting", "content": ""}
        )


def compact_command_stop_wait(state: Any, slot: Any, *, pressed: bool) -> dict[str, Any]:
    """The ``stop_turn`` keywords for a Stop on *slot*'s turn (soft-stop.md, "The budget").

    On KAS, a typed /compact acknowledges a cancel only when its summary call
    returns, which can outlast the soft-stop budget, and the hard reset at the end
    of that budget restarts the session. The Stop button's press (*pressed*) waits
    for the ack up to the session's compaction wait budget instead; its second
    press still kills. Any other turn or caller keeps the soft-stop budget.
    """
    if pressed and getattr(slot, "_compact_command_turn", False) is True:
        return {"ack_budget": state.sessions.compact_wait_budget_secs()}
    return {}


async def _turn_compact_command(turn: _ChatTurn) -> None:
    """Answer a /compact the session did not compact for."""
    client = turn.client
    first_word = turn.first_word
    saw_compaction = turn.saw_compaction
    slot = turn.slot
    state = turn.state
    # /compact acknowledged but compaction deferred — send a lightweight
    # follow-up that triggers the actual compaction so the user doesn't have to.
    logger.debug("Compaction check: first_word=%r saw_compaction=%s", first_word, saw_compaction)
    if first_word == "/compact" and not saw_compaction:
        # Clear streamed "Compacting conversation..." text from kiro-cli.
        # claude-agent-acp streams its own "Compacting..." notice, which the
        # ACP layer recognises and reports as a status event WITHOUT deleting
        # the chunk (`parse_claude_compaction_notice`) — so on that backend
        # the notice is cleared by this same purge rather than by suppression
        # upstream.
        slot.purge_chunks()
        _drop_wire_tail(turn)
        # Imported here: this function runs on chat_runner's globals.
        from kiro_crew.dashboard import crew_api_chat_stream as _live_stream

        _live_stream.drop(state, slot.key)
        turn.assistant_text = _cleared_segment_text(slot)
        turn._produced_visible_output = True
        await _send_chat_done(state, slot, continuing=True, ends_turn=False)

        # claude-agent-acp performs /compact synchronously inside session/prompt;
        # there is no out-of-band _kiro.dev/compaction/status notification, so
        # EVENT_COMPLETE is the done signal. Skip the kiro-only async wait.
        #
        # This arm is now a FALLBACK, not the normal path: the ACP layer
        # translates the adapter's own "Compacting..." / "Compacting
        # completed." notices into EVENT_COMPACTION_STATUS, so a manual
        # /compact on this backend normally leaves `saw_compaction` True and
        # never reaches here. It still earns its place — if the adapter
        # reworks those literals the translation stops matching, and this
        # keeps `/compact` acknowledged instead of silent.
        #
        # Note: the success message is hardcoded so no redaction pass is
        # needed today. If claude-agent-acp ever returns a compaction
        # summary (e.g. via EVENT_COMPLETE payload growing a `summary`
        # field), pipe it through redact_credentials + redact_exfiltration_urls
        # before interpolation — matching the kiro-cli path below.
        #
        # Gated on `SessionCapabilities.compacts_inline` -- does this backend
        # finish the compaction inside the prompt turn? -- rather than on which
        # harness it is. The two arms are not interchangeable: acknowledging a
        # backend that reports asynchronously loses the notice, and awaiting one
        # that already finished strands the waiter for its whole timeout.
        empty_notice = _compact_empty_session_notice(turn)
        if empty_notice:
            # Answer now. Nothing was compacted, so skills context, the replay
            # lease and the first-turn history debt stay for the next prompt.
            _append_compaction_notice(state, slot, empty_notice)
        elif capabilities_of(client).compacts_inline:
            # The turn's own end boundary is the whole evidence an inline harness
            # gives, so the test is the one ``AcpClient.turn_finished_cleanly``
            # makes: the harness itself must report ``end_turn``. A /compact that
            # was cancelled, refused, cut at a limit, reported no reason, or ended
            # on a synthesized completion compacted nothing. A cancelled turn
            # already has its Stop card.
            if turn._stop_reason == STOP_REASON_END_TURN and not turn._terminal_synthetic:
                _restore_skills_context_after_compaction(turn)
                msg = "Conversation compacted."
                _append_compaction_notice(state, slot, msg)
                state.broadcast_context_usage(slot.key, _context_usage_payload(slot.key, client))
            elif turn._stop_reason != STOP_REASON_CANCELLED:
                _append_compaction_notice(state, slot, "Error: Compaction failed.")
        else:
            # Tell frontend to show compacting state and disable input
            logger.info("Deferred compaction: waiting for compaction result")
            state.broadcast_ws(
                "chat_message",
                {"slot": slot.key, "role": "compacting", "content": ""},
            )
            # kiro-cli fires compaction asynchronously after EVENT_COMPLETE —
            # just wait for the result without sending another prompt.
            compaction_result = await client.wait_for_compaction(
                timeout=state.sessions.compact_wait_budget_secs()
            )
            logger.info("Deferred compaction result: %s", compaction_result)
            if compaction_result["type"] == "completed":
                _restore_skills_context_after_compaction(turn)
                summary = redact(compaction_result.get("summary", ""))
                msg = f"Conversation compacted: {summary}" if summary else "Conversation compacted."
            elif compaction_result["type"] == "failed":
                # The provider ships the reason on `failed` too, and every
                # other surface already tells the user what it was — Slack,
                # Telegram, Discord, and this dashboard's own AUTO-compact
                # notice (see chat_utils._append_compaction_notice). Dropping
                # it here left the one path a user takes deliberately as the
                # only one that says nothing, so a `/compact` that fails
                # because the conversation is too large is indistinguishable
                # from one that failed because the backend was unreachable —
                # and the user's next move differs in those two cases.
                #
                # Redacted with the same pair as the completed branch above:
                # the text is backend-echoed, so it is not trusted to be
                # free of credentials or exfiltration URLs even though the
                # provider already redacts once at its own boundary.
                error = redact(compaction_result.get("summary", ""))
                error = error.strip()
                if len(error) > _COMPACT_FAIL_REASON_MAX_CHARS:
                    # A notice is a one-line receipt, not a log: a provider
                    # that echoes a wall of text (a stack trace, a dumped
                    # payload) would otherwise push the whole transcript out
                    # of the reader's view.
                    error = error[:_COMPACT_FAIL_REASON_MAX_CHARS].rstrip() + "…"
                msg = f"Error: Compaction failed: {error}" if error else "Error: Compaction failed."
            else:
                msg = "Warning: Compaction timed out."
            _append_compaction_notice(state, slot, msg)
            # Update the context meter from the provider's post-compaction
            # state. On success the provider has dropped its stale counts by
            # the time the completed status arrives (reset_after_compaction),
            # and wait_for_compaction grace-drains for kiro's fresh
            # post-compaction metadata (~1s after the status), which
            # re-derives REAL numbers against the kept served window.
            # _context_usage_payload ships those accurate counts when the
            # metadata has landed, and otherwise a `reset` frame (used == 0)
            # carrying whatever pct the provider currently reports, so the
            # frontend drops its stale counts and the meter self-corrects on
            # the next turn. On failure/timeout `used` is unchanged and still
            # valid, so the same call re-sends the real counts as-is.
            state.broadcast_context_usage(slot.key, _context_usage_payload(slot.key, client))
