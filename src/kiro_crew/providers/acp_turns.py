"""Run an ``AcpProvider`` session's turns on its inner client.

Prompt and slash-command turns and their event translation, a turn the agent started
on its own (``watch_agent_turns``, ``stream_unsolicited``), manual compaction and the
wait for its result, cancel and steer.

Each function here whose first parameter is ``self`` is an ``AcpProvider`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_compact_result``, ``_sign_in_ask``.

Instance fields read: ``_client``, ``essential_delivery``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing
from typing import TYPE_CHECKING, Any, cast

from kiro_crew.acp import relaunch_reload, request_limit_gate, stale_compaction
from kiro_crew.acp.client import AcpClient, AcpError
from kiro_crew.acp.launch_tuning import switch_barrier
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    ACP_BACKENDS_KIRO_SLASH_COMMANDS,
    EVENT_COMPACTION_STATUS,
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
)
from kiro_crew.agent_sdk.backends import (
    ACP_BACKENDS_AGENT_STARTED_TURNS,
    ACP_BACKENDS_REQUEST_STARTED_TURNS,
)
from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_USER
from kiro_crew.constants import COMPACT_WAIT_TIMEOUT_SECS
from kiro_crew.process_identity import record_live_children_after_turn
from kiro_crew.providers.base import CancelOutcome, LLMEvent

if TYPE_CHECKING:
    from kiro_crew.providers.acp import AcpProvider

#: The provider's own logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.providers.acp")

_COMPACT_PROMPT_CONTEXT_MAX_CHARS = 4000


def _to_llm_event(e: Any) -> LLMEvent:
    return LLMEvent(
        kind=e.kind,
        text=e.text,
        tool_call_id=e.tool_call_id,
        title=e.title,
        wire_title=e.wire_title,
        # A native KAS child's finished call: the string its PostToolUse hooks match.
        hook_subject=e.hook_subject,
        tool_kind=e.tool_kind,
        tool_purpose=e.tool_purpose,
        context_usage_pct=e.context_usage_pct,
        stop_reason=e.stop_reason,
        # What the engine itself said and offered, for the owner's Crew API.
        engine_stop_reason=e.engine_stop_reason,
        engine_cancelled=e.engine_cancelled,
        engine_options=e.engine_options,
        tool_facts=e.tool_facts,
        refusal=e.refusal,
        synthetic_completion=e.synthetic_completion,
        tool_interrupted=getattr(e, "tool_interrupted", False),
        # Set only by the stale-turn watchdog. Dropping it here hides the stalled-turn
        # warning from every consumer that reads the stream through the provider.
        stale_idle_secs=e.stale_idle_secs,
        request_id=e.request_id,
        options=e.options,
        tool_input=e.tool_input,
        tool_input_redacted=e.tool_input_redacted,
        tool_output=e.tool_output,
        tool_output_digest=e.tool_output_digest,
        tool_output_bytes=e.tool_output_bytes,
        hook_tool_output=e.hook_tool_output,
        hook_tool_output_cut=e.hook_tool_output_cut,
        tool_output_dropped=e.tool_output_dropped,
        # The fingerprints the credential card traces a source by. Dropping
        # them leaves every credential in the reply with no source.
        tool_output_credentials=e.tool_output_credentials,
        tool_final=e.tool_final,
        # Dropping this clears the task panel and records an empty plan/updated.
        todo=e.todo,
        # Forwarded beside `tool_final` because it is NOT derivable from it:
        # `tool_final` is true only for a completed call, so a consumer that
        # needs to know a tool FAILED has this field or nothing. Dropping it
        # here would leave every non-dashboard consumer of the provider
        # interface unable to tell a failure from a call still in progress.
        tool_status=e.tool_status,
        # The MCP App a KAS tool call names. Dropping it leaves an app from a
        # server the engine connects with no render.
        mcp_app=e.mcp_app,
        mcp_app_input=e.mcp_app_input,
        usage=e.usage,
        raw_tool_params=e.raw_tool_params,
        # PROVENANCE flags for the child-fidelity gate. Dropping these
        # zeroes them to their False defaults, which flips
        # child_low_fidelity to True for EVERY child permission event that
        # crosses this provider — the full-fidelity half of the feature
        # (mode-parity auto-approval, unannotated card) would be inert on
        # the primary interactive surface. Same trap for
        # mcp_identity_trusted: dropping it revokes the verified-identity
        # half (child_mcp_identity_trusted) for every crossing event.
        raw_params_trusted=e.raw_params_trusted,
        # The transports refuse such a request before it is yielded; kept so a
        # consumer never reads a contradicted call as an ordinary one.
        tool_call_id_reused=e.tool_call_id_reused,
        shell_classified=e.shell_classified,
        # Dropping this refuses a codex read that breaks an owner's rule with no card.
        stated_commands=e.stated_commands,
        stated_input=e.stated_input,
        judged_as=e.judged_as,
        # Dropping this would let a KAS spawn reach the prompt unvetted
        # against the spawn policy on this surface.
        spawn_target=e.spawn_target,
        tool_identity_trusted=e.tool_identity_trusted,
        mcp_identity_trusted=e.mcp_identity_trusted,
        mcp_identity_unreadable=e.mcp_identity_unreadable,
        # The check that set the flag above; dropping it leaves a flagged event
        # with no reason.
        mcp_identity_unreadable_reason=e.mcp_identity_unreadable_reason,
        kas_builtin_ids=e.kas_builtin_ids,
        # Dropping this would let trust answer KAS's ask on an organisation's web
        # rule when the policy record is missing (``web_ask_rule``).
        kas_managed_ask=e.kas_managed_ask,
        # Dropping this would let the folder's path replace the command a call's
        # PostToolUse hooks are shown (``AcpEvent.folder_round``).
        folder_round=e.folder_round,
        # Dropping it hides the reason box on a KAS card, and the reason with it.
        takes_rejection_reason=e.takes_rejection_reason,
        # Dropping this would leave every spec-granted KAS built-in prompting on
        # this surface: the gate's spec-builtin-grant row reads it.
        spec_granted_builtins=e.spec_granted_builtins,
        # Same row: dropping this would leave every hook-held MCP grant prompting.
        spec_hook_held=e.spec_hook_held,
        # Same row: dropping this would leave every allowedCommands match prompting.
        spec_granted_commands=e.spec_granted_commands,
        # Dropping this would let a `denyByDefault` spec's unlisted command run on
        # this surface: the gate's spec-shell-allowlist row reads it.
        spec_shell_allowlist=e.spec_shell_allowlist,
        # Same for a `fallbackAction: "deny"` spec's unlisted write: the gate's
        # spec-write-allowlist row reads this.
        spec_write_allowlist=e.spec_write_allowlist,
        spec_write_cwd=e.spec_write_cwd,
        session_cwd=e.session_cwd,
        asking_session=e.asking_session,
        # The self-kill floor's real ``$KIROCREW_SCRATCH``; dropping it only refuses.
        scratch_binding=e.scratch_binding,
        # Same row as spec_granted_builtins, with the denies it is checked against.
        spec_denied_grant=e.spec_denied_grant,
        # Dropping this would let a Bot worker run a command its spec's unjudged
        # denies hold: the gate's spec-unjudged-denies row reads it.
        spec_unjudged_denies=e.spec_unjudged_denies,
        # Dropping this would refuse a read-only command an `autoAllowReadonly`
        # spec runs under `denyByDefault`: the spec-shell-allowlist row reads it.
        spec_shell_readonly=e.spec_shell_readonly,
        # Dropping this would leave every allowedPaths write prompting: the
        # gate's spec-builtin-grant row reads it.
        spec_granted_paths=e.spec_granted_paths,
        spec_granted_read_paths=e.spec_granted_read_paths,
        # Dropping this would let a sub-agent run what the agent that started it
        # may not: the gate's spec-parent-limits row reads it.
        spec_parent_limits=e.spec_parent_limits,
        # Dropping this would let a native KAS sub-agent's call inherit the
        # parent's in-session deny overrides on this surface.
        native_child_call=e.native_child_call,
        # Display only: dropping this would leave an engine sub-agent's call card
        # without the name of the sub-agent that asked.
        requesting_subagent=e.requesting_subagent,
        # Dropping this would offer no deny override on this surface (fail closed).
        child_calls_marked=e.child_calls_marked,
        # Dropping this would put every approve-for-me verdict on a card (fail closed).
        kas_auto_approval=e.kas_auto_approval,
        # Dropping this would let a rule approve a call the engine found unsafe.
        kas_flagged=e.kas_flagged,
        # Dropping this would refuse every name grant behind a profile (fail closed).
        shell_loads_no_profile=e.shell_loads_no_profile,
        # Dropping this would refuse every deepseek read on a side turn.
        deepseek_tool_name=e.deepseek_tool_name,
        # Dropping this would cost a claude worker's Crew wait its trusted identity,
        # so the stall monitor could read a long wait as stuck.
        claude_mcp_tool_name=e.claude_mcp_tool_name,
        # Dropping this would let a READ_ONLY turn on an unproved dsh
        # composition reach the gate's other read-only proofs.
        deepseek_read_only_issue=e.deepseek_read_only_issue,
        # Dropping this would let a Strands side turn's read-only shell command
        # reach the gate's shell classifier and run.
        side_read_only_refusal=e.side_read_only_refusal,
        server_name=e.server_name,
        oauth_url=e.oauth_url,
        subagents=e.subagents,
        # Compaction provenance. Dropping either one zeroes it to False and
        # silently disarms a consumer guard on the PRIMARY interactive
        # surface: without ``synthesized`` the dashboard treats the terminal
        # manufactured at turn end as a mid-turn segment boundary and clears
        # the answer a backend produced after compacting, and without
        # ``control_notice`` it counts the adapter's "Compacting..." notice
        # as the turn's reply, which shadows the post-compaction
        # continuation and leaves the request unanswered. Without
        # ``notice_proven`` the notice text shows beside the compaction card.
        synthesized=e.synthesized,
        control_notice=e.control_notice,
        notice_proven=e.notice_proven,
        job_notice=e.job_notice,
        # Dropping this would fold the answer such a notice follows (``TurnBlock``).
        side_notice=e.side_notice,
        # The fork point a later rewind cuts the native conversation at.
        message_id=e.message_id,
        runtime_global=e.runtime_global,
        sub_session_id=e.sub_session_id,
        # Dropping this leaves the dashboard's auto-rejected notice in English.
        auto_reject_reason=e.auto_reject_reason,
        is_shell=e.is_shell,
        # The harness's own tool id for a permission request. Dropping it
        # leaves every KAS call unnamed, so no tool-scoped spec hook fires.
        harness_tool_id=e.harness_tool_id,
        # Dropping it leaves a claude read tool unprovable under READ_ONLY,
        # so every Side Chat lookup on claude is refused.
        harness_builtin_tool=e.harness_builtin_tool,
        # Canonical, non-model-authored tool identity (_meta.kiro). The
        # session-directive forgery gate in chat_runner keys on THESE, so
        # dropping them here silently discards every session-bound tool's
        # effect (the gate sees an empty server name and never records).
        tool_name=e.tool_name,
        mcp_server_name=e.mcp_server_name,
        diff_old_text=e.diff_old_text,
        diff_path=e.diff_path,
        # Dropping it leaves a claude Read of an image with no thumbnail on its row.
        read_path_arg=e.read_path_arg,
        # Typed execution-layer status (``kirocrew/status`` / the watchdog's
        # ``waiting_input`` classification). The consumers read it here:
        # chat_runner's tool-stall continuation takes ``wait_reason`` from
        # it before the evidence text, and the sub-agent run loop yields
        # its lane slot (``waiting_input`` WaitRecord) on it.
        status=e.status,
        # The MCP server's ask itself (mode, message, fields or URL). Dropping
        # it hands the dashboard runner an EVENT_ELICITATION_REQUEST with
        # nothing to render: an empty card the person cannot answer, while
        # the engine holds the tool call open for the whole window.
        elicitation=e.elicitation,
        # The engine's fallback decision on EVENT_MODEL_FALLBACK. Dropping it
        # zeroes the payload to None, so the dashboard enters its branch with
        # nothing to record: no notice line and no promotion of the slot to
        # the model the engine moved to (acp/engine_fallback.py).
        model_fallback=e.model_fallback,
        # A notice the harness reported. Dropping it zeroes it to None, so the
        # dashboard reads an adapter notice as reply text and never sees a mode change.
        harness_notice=e.harness_notice,
    )


async def _ready_confirmed_session(self: AcpProvider) -> None:
    """Make the direct client's session ready, and confirm a member's spec, before a send.

    The one gate every path that sends a prompt goes through: :func:`stream`,
    :func:`stream_command` and :func:`compact`. ``ensure_ready`` can respawn the
    child and so create a NEW session on this adapter-only arm, and that session
    must be confirmed before anything is prompted into it. A spec that cannot be
    confirmed raises out of ``confirm_member_projection``, so nothing is sent.
    A no-op for every session that projects nothing, and for one already
    confirmed. The readiness steps run on this arm only: the Kiro and KAS runtimes
    are not an ``AcpClient``, so their paths gain no call or await (harness-parity
    H13).
    """
    if isinstance(self._client, AcpClient):
        # A model or effort switch on a launch-time harness holds this lock across
        # its relaunch (``acp.launch_tuning``): a send waits for it to land rather
        # than starting a second process inside it, and a switch waits for this start.
        async with switch_barrier(self._client):
            await self._client.ensure_ready()
            # A pending MCP change on a relaunch-reload harness is applied here,
            # before the prompt and before the confirmation, so the relaunched
            # session is the one confirmed and prompted. A no-op with no mark set.
            await relaunch_reload.apply_pending_mcp_relaunch(self._client)
        await self._client.confirm_member_projection()


async def stream(
    self: AcpProvider,
    message: str,
    timeout: float | None = None,
    *,
    allow_image: bool = True,
    prompt_gate: Callable[[], None] | None = None,
) -> AsyncIterator[LLMEvent]:
    """Send *message*; ``prompt_gate`` is called under the write lock, right
    before the prompt is written."""
    ask, self._sign_in_ask = getattr(self, "_sign_in_ask", ""), ""
    # The direct client can respawn in ensure_ready; resolve that BEFORE
    # comparing receipts so a recycled conversation receives the full text.
    await self._ready_confirmed_session()
    stale_compaction.sync_provider_compaction_delivery(self, self.essential_delivery)
    send = self._client.stream_events
    if ask or prompt_gate is not None:
        from kiro_crew.acp.session_provider import AcpSessionProvider

        if isinstance(self._client, AcpSessionProvider):
            send = functools.partial(self._client.stream, sign_in_ask=ask, prompt_gate=prompt_gate)
        elif prompt_gate is not None:
            send = functools.partial(send, prompt_gate=prompt_gate)
    if not allow_image:
        send = functools.partial(send, allow_image=False)
    if timeout is not None:
        send = functools.partial(send, timeout=timeout)
    try:
        async with aclosing(
            self.essential_delivery.stream(
                message,
                send,
                lambda: self.context_incarnation,
                cancel_keeps_history=lambda: self.capabilities.keeps_history_on_cancel,
                unanswered_failure_keeps_history=lambda: (
                    self.capabilities.keeps_history_on_unanswered_failure
                ),
            )
        ) as events:
            async for e in events:
                yield self._to_llm_event(e)
    finally:
        # Record any child this turn forked while the leader is still alive,
        # so a leader that exits before teardown does not leave them
        # unrecorded and their group reported "kill failed".
        await record_live_children_after_turn(self._client)


async def stream_command(self: AcpProvider, command: str) -> AsyncIterator[LLMEvent]:
    _, self._sign_in_ask = getattr(self, "_sign_in_ask", ""), ""
    if stale_compaction.is_compact_command(
        command
    ) and stale_compaction.provider_refuses_compaction(self):
        raise AcpError(stale_compaction.UNRESOLVED_COMPACTION_ERROR)
    # _kiro.dev/commands/execute is a kiro extension, so only
    # ACP_BACKENDS_KIRO_SLASH_COMMANDS members can be sent it. Everyone else
    # routes through session/prompt, which an adapter interprets natively for
    # the commands its SDK supports (/compact, /help, /model, /context, …).
    # Commands it doesn't recognise (kiro-only ones like /agent, /experiment,
    # /hooks) flow through as conversational prompt text — a softer failure
    # mode than a -32601 "Method not found" on the whole call.
    #
    # Membership rather than "not claude": the RPC is the narrow capability
    # here, so a harness added later must opt in to it, not inherit it and
    # hard-error on every slash command a user types. KAS is the case in point:
    # kiro-family, yet it answers the RPC with -32603.
    #
    # /compact and /clear discard native history; invalidate before dispatch
    # so the next warm turn resends the complete snapshot even when the
    # status receipt is missing or arrives late.
    await self._ready_confirmed_session()
    stale_compaction.sync_provider_compaction_delivery(self, self.essential_delivery)
    self.essential_delivery.prepare_command(command)
    native = self._client.backend in ACP_BACKENDS_KIRO_SLASH_COMMANDS
    send = self._client.stream_command if native else self._client.stream_events
    # Whether THIS command makes a model request is the transport's per-command
    # answer: a session handle keeps /compact and /help on session/prompt even
    # on kiro, and only a real commands/execute call leaves the floor alone.
    per_command = getattr(self._client, "command_is_native", None)
    makes_no_request = per_command(command) if native and callable(per_command) else native
    try:
        async with aclosing(
            # Native commands/execute makes no model request, so it never moves
            # the idle-compaction request floor.
            self.essential_delivery.stream(
                command, send, lambda: self.context_incarnation, requests_model=not makes_no_request
            )
        ) as events:
            async for e in events:
                yield self._to_llm_event(e)
    finally:
        await record_live_children_after_turn(self._client)


def watch_agent_turns(self: AcpProvider, callback: Callable[[], None] | None) -> bool:
    """Call *callback* when the agent starts a turn on its own; ``None`` stops it.

    A backend in ``ACP_BACKENDS_AGENT_STARTED_TURNS`` sees such a turn on a direct
    ``AcpClient`` (its idle reader) and on a chat of the shared runtime (its
    session handle's queue); any other session registers nothing and returns
    False. The callback runs synchronously on the event loop, and the turn is
    read with :func:`stream_unsolicited`.
    """
    client = self._client
    backend = getattr(client, "backend", None)
    if backend in ACP_BACKENDS_REQUEST_STARTED_TURNS:
        # Only on the shared runtime, where the session's queue sees the request.
        from kiro_crew.acp.session_provider import AcpSessionProvider

        return isinstance(client, AcpSessionProvider) and client.watch_agent_turns(callback)
    if backend not in ACP_BACKENDS_AGENT_STARTED_TURNS:
        return False
    if not isinstance(client, AcpClient):
        # A chat on the shared runtime: its session handle sees such a turn in
        # its queue (``session_handle_agent_turns``).
        from kiro_crew.acp.session_provider import AcpSessionProvider

        return isinstance(client, AcpSessionProvider) and client.watch_agent_turns(callback)
    if callback is None:
        client.on_agent_turn = None
    else:
        client.on_agent_turn = lambda _client: callback()
    return True


def agent_turn_pending(self: AcpProvider) -> bool:
    """Whether a turn the agent started is waiting to be read by :func:`stream_unsolicited`."""
    client = self._client
    if isinstance(client, AcpClient):
        return client.has_pending_agent_turn()
    from kiro_crew.acp.session_provider import AcpSessionProvider

    return isinstance(client, AcpSessionProvider) and client.agent_turn_pending()


async def stream_unsolicited(
    self: AcpProvider, timeout: float | None = None
) -> AsyncIterator[LLMEvent]:
    """Yield the events of the turn the agent started on its own, sending nothing.

    Yields nothing when no such turn is pending or a prompt took its frames. No
    prompt is sent, so no essential-context receipt is earned; a compaction in the
    turn voids them all, on each layer that keeps its own.
    """
    client = self._client
    if not isinstance(client, AcpClient):
        from kiro_crew.acp.session_provider import AcpSessionProvider

        if isinstance(client, AcpSessionProvider):
            async with aclosing(client.stream_unsolicited(timeout)) as shared_events:
                async for e in shared_events:
                    self.essential_delivery.note_event(e)
                    yield self._to_llm_event(e)
        return
    try:
        # The client's method is an async generator typed as its iterator.
        unsolicited = cast("AsyncGenerator[Any, None]", client.stream_unsolicited(timeout))
        async with aclosing(unsolicited) as events:
            async for e in events:
                self.essential_delivery.note_event(e)
                yield self._to_llm_event(e)
    finally:
        await record_live_children_after_turn(client)


async def stream_observe(self: AcpProvider) -> AsyncIterator[LLMEvent]:
    """Yield a turn the engine started on this session itself (KAS's wake).

    Sends nothing (:meth:`AcpSessionProvider.stream_observe`). Only a session
    on a shared runtime can be observed, which is the only kind a KAS
    workflow run is parented by; any other client is refused.
    """
    if not isinstance(self._client, AcpSessionProvider):
        raise AcpError("This session cannot observe an engine-started turn.")
    async with aclosing(self._client.stream_observe()) as events:
        async for e in events:
            self.essential_delivery.note_event(e)
            yield self._to_llm_event(e)


async def compact(self: AcpProvider, context: str = "") -> None:
    """Trigger native /compact with optional context-preserving prompt.

    While an earlier compaction status is unresolved, this sends nothing and
    the next :func:`wait_for_compaction` returns one ``failed`` result.
    """
    if stale_compaction.refuse_provider_compaction(self):
        self._compact_result = None
        return
    await self._ready_confirmed_session()
    self.essential_delivery.invalidate()
    if context:
        prompt = context[:_COMPACT_PROMPT_CONTEXT_MAX_CHARS]
        message = f"/compact Preserve this session context in the summary:\n{prompt}"
    else:
        message = "/compact"
    # BOTH backends send /compact through session/prompt.
    # - claude-agent-acp does not implement _kiro.dev/commands/execute;
    #   the claude backend handles the slash command natively in-prompt.
    # - kiro-cli DOES advertise commands/execute, but its STRING form
    #   (`"command": "/compact"`) makes kiro-cli 2.14.0 exit rc=0 without
    #   a response — live-probe confirmed for /compact AND /help, while
    #   the object form (`{"command": "help", "args": {}}`, used by
    #   /effort) works. The prompt transport is the path the dashboard's
    #   manual /compact and Slack's !compact have always used: kiro ACKs
    #   the prompt (end_turn) and then emits _kiro.dev/compaction/status
    #   started/completed, which wait_for_compaction() picks up.
    #
    # Capture a terminal status emitted MID-TURN (before end_turn) while
    # draining — otherwise it would be consumed and lost, stranding a
    # subsequent wait_for_compaction() (task_executor, wecom, cli_chat)
    # until timeout even though the compact succeeded.
    self._compact_result = None
    async for event in self._client.stream_events(message):
        if event.kind == EVENT_COMPACTION_STATUS and event.text in (
            "completed",
            "failed",
        ):
            self._compact_result = {
                "type": event.text,
                "summary": event.title or "",
            }


async def cancel(
    self: AcpProvider, *, wait_ack_timeout: float = 0.0, recovery: bool = False
) -> CancelOutcome:
    """Cancel in-flight operation via ACP session/cancel.

    A prompt still waiting at the request limit gate is ended there, with nothing
    sent; the stream then ends on a cancelled completion, which is the ack.
    """
    from kiro_crew.acp.session_provider import AcpSessionProvider

    # The prompt's owner at the gate: the shared handle, or this direct client.
    client: Any = self._client
    owner = client._handle if isinstance(client, AcpSessionProvider) else client
    if request_limit_gate.abort_waiting(owner):
        return "acked"
    if not self._client.has_active_turn():
        from kiro_crew.acp.session_provider import AcpSessionProvider

        if isinstance(self._client, AcpSessionProvider):
            # The session can still owe a prompt an answer its handle stopped
            # tracking; the session provider cancels and waits for that one.
            return await self._client.cancel_untracked_turn(
                wait_ack_timeout=wait_ack_timeout, recovery=recovery
            )
        logger.debug("provider.cancel: no active turn, skip")
        return "no_turn"
    if not self.capabilities.keeps_history_on_cancel:
        self.essential_delivery.invalidate()
    try:
        # Pass the ack budget so the client's read-grace window matches how
        # long we will actually wait below — otherwise a budget above the
        # 10s floor is silently capped and the turn is torn down early.
        if recovery:
            await self._client.cancel_session(grace_secs=wait_ack_timeout, recovery=True)
        else:
            await self._client.cancel_session(grace_secs=wait_ack_timeout)
    except AcpError:
        logger.debug("provider.cancel: cancel_session raised AcpError", exc_info=True)
        return "error"
    if wait_ack_timeout <= 0:
        # Fire-and-forget: cancel notification sent, caller does not
        # wait for the agent's ack. Return "acked" optimistically so
        # callers that don't care about confirmation stay happy. Any
        # caller that needs a real ack MUST pass a positive timeout.
        logger.debug("provider.cancel: wait_ack_timeout=0, returning acked")
        return "acked"
    try:
        reason = await self._client.wait_turn_done(timeout=wait_ack_timeout)
        logger.debug("provider.cancel: wait_turn_done returned reason=%r", reason)
        if reason in (STOP_REASON_CANCELLED, STOP_REASON_END_TURN):
            return "acked"
        logger.debug("Unexpected stop reason after cancel: %r", reason)
        return "timeout"
    except asyncio.TimeoutError:
        logger.debug("provider.cancel: wait_turn_done timed out after %.1fs", wait_ack_timeout)
        return "timeout"


async def steer(self: AcpProvider, message: str, *, origin: str = STEER_ORIGIN_USER) -> bool:
    """Delegate a mid-turn steer to the inner client (kiro-cli
    ``_session/steer``). Fire-and-forget; returns False if not steerable.

    Refused (False, so the caller queues) when the inner session can lose a
    delivered steer to a later denied approval: this wrapper is what the
    messaging channels, Side Chat and ``spawn_steer`` steer, and only the
    dashboard composer steers such a session. See
    :attr:`steer_needs_loss_recovery`."""
    if self.steer_needs_loss_recovery:
        return False
    return await self._client.steer(message, origin=origin)


def _inline_turn_finished_cleanly(self: AcpProvider) -> bool:
    """Whether the last turn reached its own end boundary uncancelled.

    A cancelled turn is NOT a completed compaction, and this is the arm where
    getting that wrong is most expensive: a false ``completed`` resets the
    context meter and arms the compaction cooldown, so the session stays full
    AND stops retrying. The turn reaching its own end boundary is the whole
    evidence an inline harness offers, so the absence of that boundary has to
    withhold the answer.

    The test is POSITIVE -- the stop reason must BE ``end_turn`` -- rather than
    "not cancelled". Excluding cancels alone accepts every other way a turn can
    fail to finish: a refusal, a token limit, a stop reason this build does not
    recognise, or a turn that never reported one at all. Each of those means the
    compaction did not run, and each would otherwise be reported as a success.

    The turn state itself belongs to the client, which is where the question is
    answered (``AcpClient.turn_finished_cleanly``) -- reading its private
    ``_cancelled`` / ``_last_stop_reason`` from out here would decide a
    compaction's fate from a shape this class does not own. Probed rather than
    called outright, and fails CLOSED when the probe is absent: a placeholder or
    double that cannot answer does not get the shortcut.
    """
    probe = getattr(self._client, "turn_finished_cleanly", None)
    return bool(probe()) if callable(probe) else False


def take_compaction_verdict(self: AcpProvider) -> dict | None:
    """The result :func:`compact` left, consumed once, without waiting.

    A refused :func:`compact`'s ``failed`` first, then the terminal status it
    captured mid-turn; ``None`` when it left neither.
    """
    refusal = stale_compaction.take_provider_compaction_refusal(self)
    if refusal is not None:
        return refusal
    cached = getattr(self, "_compact_result", None)
    self._compact_result = None
    return cached


async def wait_for_compaction(
    self: AcpProvider, timeout: float = COMPACT_WAIT_TIMEOUT_SECS
) -> dict:
    """Wait for compaction completed/failed after stream ends.

    Consumes the result compact() captured mid-turn if there is one
    (kiro-cli may emit the terminal status before end_turn), otherwise
    delegates to the client's queue wait (async-after-end_turn case).
    On a cached ``completed``, still grace-drains the inner client for
    kiro's post-compaction metadata so the mid-turn path reports real
    numbers too — mirrors ``AcpSessionHandle.wait_for_compaction`` — except
    on a ``compacts_inline`` backend, which sends no such metadata.
    A refused :func:`compact` is answered first, with its ``failed`` result.
    """
    cached = take_compaction_verdict(self)
    if cached is not None:
        # An inline harness's compaction ended inside the turn that reported it,
        # and that turn already carried the post-compaction reading; it sends no
        # kiro-cli metadata after it, so a drain would only spend its whole grace.
        if cached.get("type") == "completed" and not self.capabilities.compacts_inline:
            drain = getattr(self._client, "_drain_post_compaction_metadata", None)
            if drain is not None:
                await drain()
        return cached
    if self.capabilities.compacts_inline and self._inline_turn_finished_cleanly():
        # A member of ``ACP_BACKENDS_INLINE_COMPACTION`` finished its
        # compaction inside the ``session/prompt`` turn, and that turn is
        # over by the time anyone reaches this method. claude-agent-acp
        # compacts natively in-prompt; opencode serves ``/compact`` out of
        # its prompt handler
        # (``test/fixtures/acp_frames/opencode/compact-live.jsonl``), and goose
        # does the same (``test/fixtures/acp_frames/goose/compact-live.jsonl``).
        # None of them emits a compaction status, so the queue wait below has
        # nothing to receive and would spend the whole
        # ``COMPACT_WAIT_TIMEOUT_SECS`` proving it. pi looks the same in its own
        # source and is absent for want of a driven capture, which is recorded
        # on ``ACP_BACKENDS_COMPACT``.
        #
        # HERE rather than in ``compact()``, because BOTH compaction routes
        # reach this method: the session layer's autocompact drives the
        # harness through ``stream_command("/compact")`` and never calls
        # ``compact()``, so a check there would leave autocompact waiting out
        # the timeout.
        #
        # No ``summary``: an inline harness reports no summary text, and an
        # invented one would be echoed to the user as the backend's own.
        return {"type": "completed", "summary": ""}
    return await self._client.wait_for_compaction(timeout)
