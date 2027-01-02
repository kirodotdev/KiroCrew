"""Running one prompt to its answer: ``stream_and_collect`` and its JSON variant.

Streaming a turn and collecting its text, answering its permission requests, retrying a
busy or transient backend, walking the fallback chain, summing the turn's billing, and
failing a turn the backend never finished.

Served through :mod:`kiro_crew.llm_helpers`, which callers and tests import and
patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk import CONTEXT_EVENT_COMPACTION
from kiro_crew.agent_sdk.drivers.acp_turn_vocab import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    AcpError,
    LLMEvent,
    LLMProvider,
    TurnUsage,
)
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    EVENT_ELICITATION_REQUEST,
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_THINKING_CHUNK,
    EVENT_TODO_UPDATE,
    EVENT_TOOL_CALL_FACTS,
    EVENT_TOOL_CALL_UPDATE,
    PROMPT_ANSWER_EVENTS,
    STOP_REASON_CANCELLED,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TIMEOUT,
    STOP_RECOVERY_MAX_RETRIES,
    AcpTimeoutError,
    RefusalHopText,
    ends_text,
    timed_out_continuation,
)
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.hooks import fire_tool_hooks, get_global_hook_store, unattended_turn
from kiro_crew.llm_helpers_parts.backend_errors import (
    _PROMPT_BUSY_DELAY,
    _PROMPT_BUSY_RETRIES,
    _TRANSIENT_RETRIES,
    TOOL_ACTIVITY_ATTR,
    PromptBusyExhaustedError,
    acp_error_is_throttle,
    acp_error_is_transient,
    is_context_overflow_error,
    is_prompt_busy,
    throttle_retry_delay,
    transient_retry_delay,
)
from kiro_crew.llm_helpers_parts.model_fallback import (
    FALLBACK_CANDIDATE_ATTEMPTS,
    FALLBACK_STORY_ATTR,
    TURN_FALLBACK_ATTR,
    ActiveModelLine,
    FallbackState,
    advance_fallback_candidate,
    probe_fallback_restore,
    reactive_model_candidate,
    refused_model_notice,
    swap_refused_model,
)
from kiro_crew.llm_helpers_parts.tool_approval import (
    WAITING_FOR_APPROVAL,
    ToolApprovalPolicy,
    _resolve_permission,
)
from kiro_crew.llm_helpers_parts.turn_results import parse_llm_json
from kiro_crew.llm_helpers_parts.turn_usage import (
    _TURN_BILLED_ATTR,
    _TURN_BILLED_SO_FAR_ATTR,
    _attempt_usage,
    _billing_stats,
    _sum_usage,
)
from kiro_crew.messaging.alternation_echo import could_be_echo, echo_prefix_len, is_echo
from kiro_crew.messaging.steer_ack import close_open_ack
from kiro_crew.sel import sel as _sel

if TYPE_CHECKING:
    from kiro_crew.hooks import HookManager
    from kiro_crew.late_approvals import LateApprovals
    from kiro_crew.messaging.switch_notice import SwitchNotice

logger = logging.getLogger("kiro_crew.llm_helpers")


#: Terminal stop reasons that mean the backend never finished the turn: the
#: session handle ends a turn its backend did not answer within the turn ceiling
#: as ``STOP_REASON_TIMEOUT``, and an unrecovered stale turn as
#: ``STOP_REASON_STALE_RECOVER``. A user-requested stop (``"cancelled"``) is not
#: one: its partial text is what the caller asked to keep.
_UNFINISHED_TURN_STOP_REASONS = frozenset({STOP_REASON_TIMEOUT, STOP_REASON_STALE_RECOVER})


def unfinished_turn_error(
    event: LLMEvent, partial_output: str, *, limits_fail: bool = False
) -> AcpTimeoutError | None:
    """The prompt-timeout error for a turn the backend never finished, else ``None``.

    With *limits_fail*, a turn cut at its token or request cap
    (``LIMIT_STOP_REASONS``) is unfinished too: for a caller that needs the whole
    reply (JSON, a spec). Without it such a turn's text is returned as it is.

    Raised, not returned as an answer, so the caller's failure path runs: the text
    collected so far is not a result. It is the same error the per-process
    client raises when a prompt times out, carrying the partial text, and it is
    never transient: a retry would re-send the prompt to a backend that stopped
    answering and wait out the ceiling again. A collector that ends a turn on
    ``EVENT_COMPLETE`` asks this function rather than listing the unfinished
    stop reasons itself.
    """
    # Function-local: a module-level name here would join the facade's served surface.
    from kiro_crew.agent_sdk.drivers.acp_vocab import LIMIT_STOP_REASONS

    stop_reason = str(getattr(event, "stop_reason", "") or "")
    if stop_reason in _UNFINISHED_TURN_STOP_REASONS:
        message = f"ACP prompt timed out: the backend did not finish the turn ({stop_reason})"
    elif limits_fail and stop_reason in LIMIT_STOP_REASONS:
        message = f"The turn was cut at a limit before it finished ({stop_reason})"
    else:
        return None
    error = AcpTimeoutError(partial_output, message=message)
    error.transient = False
    return error


def _ended_well(event: LLMEvent) -> bool:
    # Function-local for the same reason as in unfinished_turn_error.
    from kiro_crew.agent_sdk.drivers.acp_vocab import classify_stop_reason

    return classify_stop_reason(str(getattr(event, "stop_reason", "") or "")).is_success


_UNFINGERPRINTED = itertools.count()


def _call_fingerprint(event: LLMEvent) -> str:
    """A digest of what a permission request asks to do, so a retry of the very
    same call can be told from another call that shares its title."""
    import hashlib

    raw = getattr(event, "raw_tool_params", None)
    try:
        subject = repr(
            (
                event.title or "",
                event.tool_kind or "",
                event.tool_input or "",
                getattr(event, "diff_path", "") or "",
                repr(raw) if raw is not None else "",
            )
        )
    except Exception:
        # No fingerprint means no retry can match, so a stall stays reported.
        return f"unfingerprinted:{next(_UNFINGERPRINTED)}"
    return hashlib.sha256(subject.encode("utf-8", "surrogatepass")).hexdigest()


def _without_retried_stalls(
    decisions: list[tuple[str, bool, bool, str, bool, tuple[str, str], bool]],
) -> list[tuple[tuple[str, bool, bool, str, bool], bool]]:
    """The attempt's gate decisions minus each resolver stall a later identical
    call retried and got approved.

    A stall is the path gate refusing WITHOUT judging the path, and its refusal
    tells the model to retry the same call. When that retry is approved the work
    happened, so reporting the stall would count a call the turn did not lose.
    One approval retires one stall. A stall with no approved identical call after
    it is reported as before. A call whose card was left open is no loss either once the
    same call is approved, however often it was asked for meanwhile and whatever the agent
    then said it is for: *same* is what its card's yes was for, the second of the entry's
    marks (``deferred_approvals.agents_call_key``), as :func:`_call_fingerprint` is the
    first. Each kept decision comes paired with its last
    field, whether the batch guard deferred it.
    """
    from kiro_crew.security import is_unverifiable_path_refusal

    stalls: set[int] = set()
    retries: set[int] = set()
    for i, (_title, approved, blocked, reason, _hook, marks, _) in enumerate(decisions):
        if not approved and reason == WAITING_FOR_APPROVAL:
            if any(later[1] and later[5][1] == marks[1] for later in decisions[i + 1 :]):
                stalls.add(i)
            continue
        if approved or not blocked or not is_unverifiable_path_refusal(reason.lstrip()):
            continue
        for j in range(i + 1, len(decisions)):
            if j not in retries and decisions[j][1] and decisions[j][5][0] == marks[0]:
                stalls.add(i)
                retries.add(j)
                break
    return [(entry[:5], entry[6]) for k, entry in enumerate(decisions) if k not in stalls]


def _join_continued(before: str, after: str, heading: str | None = "") -> str:
    """A prompt's text and its continuation's, as one reply; *heading* opens the second.

    ``None`` puts nothing between them: the second goes on exactly where the first was cut.
    """
    if heading is None:
        return before + after
    between = f"\n\n{heading}\n\n" if heading else _paragraph_break(before, after)
    return f"{before}{between}{after}" if before and after else before + after


def _paragraph_break(before: str, after: str) -> str:
    """What goes between two messages of one reply: nothing where a line already ends."""
    return "" if before.endswith("\n") or after.startswith("\n") else "\n\n"


async def _discard_failed_prompt(provider: LLMProvider, who: str = "stream_and_collect") -> bool:
    """Drop a prompt that failed before any output from the backend's history before
    it is re-sent, as the dashboard's retry does, so the model does not read every
    attempt as another request. Never raises; False when the backend still holds the
    prompt. *who* names the retrying turn in the log line.
    """
    try:
        discarded = await provider.discard_unanswered_prompt() is True
    except Exception:
        logger.info("%s: could not drop the failed prompt", who, exc_info=True)
        return False
    if discarded:
        logger.info("%s: dropped the failed prompt before re-sending it", who)
    return True


#: Events after which a turn is never sent again: the ones that answer its prompt, which is
#: also when the session forgets the row a rewind needs, and the ones that showed the chat
#: something, asked it something or came from a tool.
_TURN_ACTED_KINDS = PROMPT_ANSWER_EVENTS | {
    EVENT_ELICITATION_REQUEST,
    EVENT_PERMISSION_REQUEST,
    EVENT_STEER_CONSUMED,
    EVENT_THINKING_CHUNK,
    EVENT_TODO_UPDATE,
    EVENT_TOOL_CALL_FACTS,
    EVENT_TOOL_CALL_UPDATE,
    EVENT_TOOL_RESULT,
}


async def retry_refused_model(
    open_turn: Callable[[str], AsyncIterator[Any]],
    provider: Any,
    message: str,
    *,
    session_key: str,
    switched: SwitchNotice,
    stopped: Callable[[], bool] | None = None,
    gate: Callable[[], None] | None = None,
) -> AsyncIterator[Any]:
    """Yield a channel turn's events, sending *message* once more when its model is refused.

    The channels' counterpart of the dashboard's ``_on_acp_model_access``: the session
    moves to another model and *open_turn* runs again, once, and only before the turn
    showed or did anything. Otherwise the refusal raises as before. A replacement refused
    too raises the first refusal, which names the model the person set; once it did
    something, its own error stands.

    Nothing is posted here. *switched* gets the line that names both models, and the caller
    puts it in front of its first answer text that shows. A Stop (*stopped*) ends the turn
    as cancelled. *gate*, the caller's pre-stream gate, is asked again right before the
    second prompt, with no await in between.
    """
    acted = False
    candidate = rejected = ""
    refusal: AcpError | None = None
    line = ActiveModelLine(message, provider)
    steer_stamp = getattr(provider, "last_steer_monotonic", None)

    def was_stopped() -> bool:
        return stopped is not None and stopped()

    def steered() -> bool:
        # A steer is not in *message*, so a second send would answer without it.
        return getattr(provider, "last_steer_monotonic", None) != steer_stamp

    try:
        async for event in open_turn(message):
            acted = acted or event.kind in _TURN_ACTED_KINDS
            yield event
        return
    except AcpError as exc:
        refusal, rejected = exc, exc.rejected_model or ""
        if acted or not rejected or steered():
            raise
        if not was_stopped():
            candidate = await swap_refused_model(provider, exc, session_key) or ""
            if not candidate or steered():
                raise
    if candidate and not was_stopped():
        if gate is not None:
            gate()
        # A message taken out of the backend's history is sent again, whatever was steered
        # meanwhile. Only a Stop, or the gate refusing (shutdown, a sender without
        # access), still ends the turn after this. One the backend holds is not sent
        # twice: the first refusal stands.
        removed = await _discard_failed_prompt(provider, "model access retry")
        if not removed and refusal is not None and not was_stopped():
            raise refusal
    if not candidate or was_stopped():
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)
        return
    if gate is not None:
        gate()
    switched.arm(refused_model_notice(rejected, candidate))
    try:
        async for event in open_turn(line.current()):
            acted = acted or event.kind in _TURN_ACTED_KINDS
            yield event
    except AcpError as exc:
        if acted or not exc.rejected_model or refusal is None:
            raise
        raise refusal from exc


async def _close_stream(events: Any) -> None:
    """Close the turn's event stream on this task. Never raises ``Exception``."""
    aclose = getattr(events, "aclose", None)
    if aclose is not None:
        try:
            await aclose()
        except Exception:  # noqa: BLE001 - a close never replaces the outcome
            logger.debug("stream_and_collect: closing the stream failed", exc_info=True)


async def stream_and_collect(
    provider: LLMProvider,
    message: str,
    *,
    approval_policy: ToolApprovalPolicy = ToolApprovalPolicy.AUTO_APPROVE,
    hooks: HookManager | None = None,
    on_chunk: Callable[[str], None] | None = None,
    on_tool_approval: Callable[[LLMEvent], Awaitable[bool]] | None = None,
    on_steer_consumed: Callable[[str], None] | None = None,
    on_complete: Callable[[LLMEvent], None] | None = None,
    on_compaction: Callable[[LLMEvent], None] | None = None,
    on_tool_gate: Callable[..., None] | None = None,
    retry_transient: bool = True,
    transient_retries: int = _TRANSIENT_RETRIES,
    prompt_gate: Callable[[], None] | None = None,
    max_turns: int | None = None,
    session_key: str = "",
    budget_key: str = "",
    agent: str = "",
    app: str = "",
    app_run: tuple[str, str] = ("", ""),
    unattended: bool = False,
    model_fallback: bool = False,
    fallback_models: Sequence[str] = (),
    probe_restore: bool = True,
    allow_image: bool = True,
    undelivered_watch_key: str = "",
    on_event: Callable[[LLMEvent], Awaitable[None]] | None = None,
    spec_hooks: Any = None,
    also_agent: str = "",
    turn_floor: Callable[[LLMEvent], Awaitable[tuple[str, str] | None]] | None = None,
    turn_withdrawal: Callable[[], tuple[str, str] | None] | None = None,
    turn_approval_answered: Callable[[bool], bool] | None = None,
    refused_text: str = "",
    deny_waivers: frozenset[str] = frozenset(),
    trust_reads: Callable[[], bool] | None = None,
    on_deny_hit: Callable[[str, str, bool], None] | None = None,
    agent_started: bool = False,
    late: LateApprovals | None = None,
    restart_reply: Callable[[LLMEvent], bool] | None = None,
    request_limit_continue: str = "",
    on_request_limit_continue: Callable[[str], None] | None = None,
    auto_holds: Callable[[], bool] | None = None,
) -> str:
    """Stream a message through an LLM provider and collect the full response.

    This is the core pattern used by cron, heartbeat, subagent, consolidator,
    taskrunner, and title generation.

    A prompt that ends because a call's own silence timer ran out is not the turn's
    end: the model has not heard that the call timed out. The same session is sent
    the timed-out continuation (``acp.timed_out_continuation``), at most
    ``STOP_RECOVERY_MAX_RETRIES`` times, and the turn goes on. Its text follows the
    stalled prompt's, its billing is summed with it, and ``on_complete`` sees only
    the completion the turn ends on.

    A prompt's first text is held while it could still be the backend's alternation
    placeholder, "(No assistant response was recorded ...)", and dropped when it is,
    so neither the returned text nor ``on_chunk`` carries it. Words after it, and
    text that only opens like it, are kept.

    Args:
        provider: The LLM provider to stream through.
        message: The prompt to send.
        approval_policy: How to handle tool permission requests.
        hooks: HookManager for the HOOK_BASED and READ_ONLY approval policies.
            AUTO_APPROVE consults the shared identity-aware permission floor
            directly.
        on_chunk: Optional callback invoked with each text chunk (for progress).
        on_tool_approval: Optional async callback for interactive approval.
        on_steer_consumed: Optional callback invoked with the backend's
            ``steering_consumed`` echo text. A mid-turn steer is a
            fire-and-forget write, so this echo is the ONLY authoritative signal
            that the backend injected it; a caller that steers must observe this
            to know which of its steers to requeue when the turn ends.
        on_complete: Optional callback invoked with the provider's raw
            ``EVENT_COMPLETE``. It is not invoked when the stream exhausts or
            the caller cancels before that event. Raising from the callback is
            swallowed so observation cannot fail the completed turn.
        on_compaction: Optional callback invoked with each
            ``CONTEXT_EVENT_COMPACTION`` the backend reports during the turn; its
            ``text`` is the status (``started``, ``completed``, ``failed``). A
            backend that compacts the session on its own drops context earlier
            prompts carried, and this is how a caller learns of it. Raising from
            the callback is swallowed.
        on_tool_gate: Optional callback invoked once per tool permission
            decision with ``(tool_title, approved, security_blocked, reason,
            hook_refused)``. Lets a
            caller tell "the model did work" apart from "every tool the model
            attempted was blocked" — a distinction the returned text cannot
            carry, because a model whose tools were all refused still returns
            plausible prose. ``security_blocked`` is True only for the
            unconditional deny checks (sensitive path, sensitive bash, a deny
            pattern); a governance ``TOOL_DENY`` and an unattended-approval
            timeout are refusals that say nothing about the job, so they arrive
            with ``approved=False`` and ``security_blocked=False``. ``reason`` is
            the refusal text the audit row recorded (for a deny pattern it names
            the rule that matched), empty for an approval: without it an
            unattended caller can only say that a call was refused, not why.
            ``hook_refused`` is True only for a call *spec_hooks* blocked
            because a policy refused to run the hook (mechanism
            ``spec_hook_refused``): the hook never gave a verdict, so the call
            is lost on every run until the policy names the hook.
            Delivered when the attempt settles, not mid-stream, and decisions
            from an abandoned retry attempt are discarded: they describe work
            the final turn never did. A resolver-stall refusal whose identical
            call is approved later in the attempt is discarded too, since that
            work did happen. A batch-guard deferral also gets ``deferred=True``:
            the guard asks for that call again, and a caller cannot tell its
            resend from the request. ``tool_title`` and ``reason`` can echo
            LLM-authored text: redact them before display or persistence. Raising
            from the callback is swallowed; observing a gate decision must never
            fail the turn.
        retry_transient: When True (default), transient backend errors are
            retried in-place with bounded backoff. Set False from callers that
            already own an outer transient-retry loop, so the inner arm doesn't
            compound their attempts (retry-layer amplification).
        transient_retries: How many in-place transient retries a prompt gets
            (``_TRANSIENT_RETRIES`` by default). A step of a wide fan-out passes
            ``WIDE_FANOUT_TRANSIENT_RETRIES``: hundreds of steps throttle at once.
        prompt_gate: Optional synchronous check passed to ``provider.stream``.
            The provider calls it under its write lock immediately before the
            prompt frame is written. Whatever it raises propagates unchanged.
        max_turns: Optional cap on tool-call iterations per prompt. When reached,
            the event loop breaks and returns whatever text has been collected.
            None (default) means no limit. A prompt sent for *request_limit_continue*
            counts on from the one it continues.
        budget_key: The key the turn holds its agent-budget slot under, when it is
            not *session_key* (a workflow step): a throttled attempt teaches the
            learned throttle cap under it, and its retry sleep stops counting
            against that cap.
        session_key: Calling surface's session key, forwarded to the PreToolUse
            gate. Empty (default) preserves every existing caller's behavior.
        agent: Calling agent name, forwarded to the gate alongside *session_key*.
        app: Owning app name, forwarded to the gate so the app's governance
            PROFILE is resolved — not just the enterprise ceiling.
        app_run: ``(app, agent)`` of an unattended run with no slot: the app the
            gateway stamped on it and the agent that ran it, read by the gate's
            ``app-own-tools`` grant alone (``ToolCall.app_run``). Never a
            governance input.

            All three matter for ``AUTO_APPROVE``, ``HOOK_BASED``, and
            ``READ_ONLY`` callers. The gate resolves ``ceiling ∩ profile``, and
            it can only look up a profile it has been told the name of; with all
            three empty it applies the ceiling alone. ``REJECT_ALL`` runs no
            tools. Every other policy consults the gate before an approval.
        unattended: The turn runs with nobody watching (cron, heartbeat, a
            monitor wake). Each gate consultation runs under
            ``hooks.unattended_turn``, so a governance evaluation that raises
            refuses the call instead of allowing it. ``False`` (default) keeps
            the attended behavior.
        fallback_models: Ordered chain of model ids tried when the same-model
            transient budget exhausts on a throttle/capacity error (Case 2.75).
            Empty (the default) disables the chain — behavior is byte-for-byte
            today's fail-loudly. Requires ``retry_transient=True`` (a caller
            that owns the outer transient loop also owns any fallback policy).
            Every swap is logged at warning and published on the provider via
            :data:`TURN_FALLBACK_ATTR`; the swap is sticky for the session and
            a later call on the same provider probes one primary restore.
        probe_restore: ``False`` skips that start-of-call restore probe. For a
            call that continues the SAME turn on a session the caller has just
            moved off a throttled primary (cron's post-token continue): probing
            the primary there would send the continuation straight back to the
            model that failed moments ago. ``True`` (the default) keeps the
            probe for every call that starts a turn.
        allow_image: ``False`` sends every attempt text-only (see
            ``LLMProvider.stream``), for a prompt that is text ABOUT a session.
        undelivered_watch_key: The session key the caller authenticated for this
            turn, used only to record a dispatched worker's work-tool call the
            harness never delivered
            (:class:`kiro_crew.undelivered_call_watch.UndeliveredCallWatch`).
            Empty watches nothing.
        on_event: Optional async observer awaited with every raw provider
            event, in stream order, before this helper acts on it. A caller
            that must apply session directives from the turn hands it
            ``messaging.directive_tracker.DirectiveTracker.observe``. Raising
            from it is logged and swallowed, so observation cannot fail the
            turn.
        restart_reply: Asked with every event before *on_event*. True drops the text
            collected so far, so the reply is only what follows the event.
        spec_hooks: The turn's agent spec hooks on a backend that never runs
            them (KAS; ``cron_service.turn_hooks.CronTurnHooks``). Every event
            is shown to it first. On a gated turn its PreToolUse hooks are asked
            first on each permission request and refuse it on a block. When it
            says ``fires_pre_tool_at_gate``, the Hooks page's informational
            tool-call fire is skipped, since its gate runs those hooks. The caller
            fires the prompt and Stop events itself.
        also_agent: A second name the hook gate judges each call under, beside
            *agent*, the stricter verdict holding (``_resolve_permission``). Empty
            (default) judges under *agent* alone.
        turn_floor: The turn's own refusals, asked of every permission request
            before any other check (``_resolve_permission``): a ``(reason,
            mechanism)`` refuses the call. ``None`` (default) asks nothing.
        turn_withdrawal: The turn's own authorization ending before an approval
            without a person is sent (``_resolve_permission``): a ``(reason,
            mechanism)`` refuses the call. ``None`` (default) withdraws nothing.
        turn_approval_answered: Called with whether such an approval was sent, once
            the transport answered it; True when the turn audited it already
            (``_resolve_permission``).
        refused_text: What a refusal hop cut, with nothing answered after it, in an
            earlier prompt of the same turn that this call continues (cron's post-token
            resume). Put back when this prompt ends ``refusal`` with no text, as one
            prompt would. Empty (default) carries nothing.
        deny_waivers: Deny-rule keys the turn's owner allowed, handed to each
            permission request (``_resolve_permission``). Empty (default) waives none.
        auto_holds: Whether an ``AUTO_APPROVE`` turn's grant still holds, asked on
            each permission request; False judges that call as ``HOOK_BASED``.
        trust_reads: Whether the turn's Reads approval mode holds, asked on each
            permission request and handed to the hook gate as ``trust_reads`` (a
            scheduled job's Reads). None (default) is Reads off.
        on_deny_hit: Called with ``(what, reason, waivable)`` for each refused
            permission request, where *what* is the shell command it would run
            (``soft_confirm.event_command``), or its title for any other call, and
            *waivable* says a waiver could reach that
            request at all: the agent's own call, on a provider that carries
            waivers to its floor. ``None`` (default) calls nothing.
        agent_started: Read the turn the provider's agent started on its own
            (``stream_unsolicited``, a KAS background job's wake) instead of sending
            *message*; its tool gate, approvals and callbacks are the same. Such a
            turn cannot be sent again, so no transient retry or fallback replays it;
            a timed-out continuation is still sent as a prompt. ``False`` (default)
            sends *message*.
        late: The open approval cards of the caller's run. The turn then goes on while a
            card is open, waits for the open ones at its end, and is told each answer as
            a further prompt of the same turn. The caller closes it. ``None`` (default)
            waits each card out where it is asked.
        request_limit_continue: The prompt that continues the turn in the same session
            when Kiro's per-user limit refuses it after text, a tool call or a native
            sub-agent's dispatch, while the request limit gate paces that limit
            (``agent_sdk.request_limit.paces``). Each refusal after new output continues
            it again; more than ``TRANSIENT_RETRIES`` in a row with none ends it, as any
            other error of the continue does. A timed-out continuation that was refused
            unanswered is sent again as it was. The text, billing and gate decisions of
            the refused prompt are kept, as a timed-out one's are. Empty (default) raises
            such a refusal.
        on_request_limit_continue: Called with the turn's text so far, as it would be
            returned, before each such continue, so a caller can tell a continue that
            added no text.

    Returns:
        The complete response text.
    """
    if agent_started:
        # Nothing to send again: a retry would read no turn and replay nothing.
        retry_transient = False
    # Tool calls a native sub-agent made this turn (read with *deny_waivers* or
    # *on_deny_hit*, so a child's refusal is never offered as the agent's own).
    _child_calls: set[str] = set()
    _undelivered_watch = None
    if undelivered_watch_key:
        from kiro_crew.undelivered_call_watch import UndeliveredCallWatch

        _undelivered_watch = UndeliveredCallWatch(undelivered_watch_key, provider)
    transient_attempts = 0
    _model_fallback_attempted = False
    attempt = 0
    _fb_chain = tuple(
        m.strip() for m in (fallback_models or ()) if isinstance(m, str) and m.strip()
    )
    _fb_state = FallbackState(_fb_chain) if _fb_chain else None
    # Cross-attempt tool activity for every retry that replays the ORIGINAL
    # prompt. A tool can complete an external mutation before any text streams,
    # so both the same-model retry (Case 2) and fallback chain (Case 2.75) stop
    # once any attempt fires a tool call. Prompt-busy keeps its separate retry
    # contract, but activity from that attempt remains sticky for a later
    # transient error.
    _turn_tool_activity = False
    # Read the served model before the restore probe below can move it: the caller
    # built *message* on the model serving now, and every attempt re-sends it through
    # this, so a restore, a fallback swap or a rejected-model retry is stated in the
    # prompt's [ACTIVE MODEL] line instead of the model that served at build time.
    _active_line = ActiveModelLine(message, provider)
    # Sticky-restore probe (§restore policy): if an earlier turn on this
    # provider fell back, try ONCE to move back to the primary before this
    # turn streams. Quiet on success (log only); a still-throttled primary
    # keeps the fallback for this turn.
    if probe_restore and getattr(provider, TURN_FALLBACK_ATTR, None) is not None:
        await probe_fallback_restore(provider, surface="stream_and_collect")
    # Accumulates across attempts, so it lives OUTSIDE the retry loop: a turn that
    # was billed and then retried must report the sum, not the last attempt.
    turn_billed = TurnUsage()
    # The timed-out continuations this turn has sent, the text of the prompts they
    # followed, and the continuation the next pass sends instead of the message.
    timed_out_sent = 0
    continued_text = ""
    # What opens the text of the prompt that runs now, after the earlier ones' (``late``);
    # None when it goes on from text a refusal cut (*request_limit_continue*).
    heading: str | None = ""
    continuation = ""
    # Whether any prompt of the turn was answered, the refusals in a row that brought no
    # answer, and the tool calls of the prompts the one that runs now continues
    # (*request_limit_continue*).
    turn_answered = False
    limit_refusals = 0
    calls_before = 0
    # The gate decisions of the prompts an open card's answer continued: reported with
    # the turn's last ones, as a call made again after its yes was not lost.
    decided_before: list[tuple[str, bool, bool, str, bool, tuple[str, str], bool]] = []
    # What a refusal hop in an earlier prompt of this turn (a timed-out one, or the one
    # *refused_text* comes from) cut with no answer after it yet: the continuation is
    # the same turn, so a reply that then ends ``refusal`` with no text keeps the
    # provider's words, as one prompt would.
    refused_kept = refused_text
    # One prompt's text and its held opening: reset at the top of each pass below,
    # bound here so ``settle_echo_hold`` can rebind them.
    result_text = ""
    echo_held = ""

    def settle_echo_hold() -> None:
        """End the placeholder hold where its text ends: a tool call, the prompt's
        end. The whole placeholder is dropped; anything else is collected."""
        nonlocal result_text, echo_held
        held, echo_held = echo_held, ""
        if held and not is_echo(held):
            # A placeholder and the start of another that never ended: the start
            # is the text.
            cut = echo_prefix_len(held)
            held = held[cut:].lstrip() if cut else held
            result_text += held
            if on_chunk:
                on_chunk(held)

    while True:
        result_text = ""
        # Whether the engine answered this prompt: text, a tool call, or a native
        # sub-agent's dispatch, which starts work without either.
        answered_prompt = False
        # A refusal hop's cut in this prompt's text. What it cut still streamed, so
        # a guard below that replays only an attempt with no text counts it.
        refusal = RefusalHopText(kept=refused_kept)
        # The prompt's first text, held while it could still be the backend's
        # alternation placeholder (``messaging.alternation_echo``): the model
        # repeats it at the start of a turn after one that ended on a tool result.
        echo_held = ""
        # Set when this prompt ended on a call's silence timer and the turn goes
        # on with the continuation: unlike a retry, what it did stands.
        continuing = False
        # This prompt's completion, when the turn waits for its open cards after it.
        waits_after: LLMEvent | None = None
        tool_call_count = calls_before
        # Consumption is committed on every exit EXCEPT a retry. A retry re-sends the
        # original message without the steer, so committing there would mark a steer
        # delivered that the model never saw. Every other exit — success or failure — is
        # terminal for this steer: the backend already consumed it, and `consumed` is what
        # suppresses the requeue, so dropping the acknowledgement makes the cleanup hand an
        # already-answered question back and ask it twice. Re-initialised per attempt.
        consumed_this_attempt: list[str] = []
        # Same per-attempt discipline as the steer acknowledgements above, and for the
        # same reason: a retry re-sends the original message, so decisions from an
        # abandoned attempt describe work the final turn never did. Committing them
        # would let a refusal from a discarded attempt outvote a clean retry and fail
        # a healthy job.
        # Each entry also carries the request's fingerprint, read only to drop a
        # resolver stall its identical retry got through (``_without_retried_stalls``),
        # and whether the batch guard deferred it.
        gate_this_attempt: list[tuple[str, bool, bool, str, bool, tuple[str, str], bool]] = []
        # Tool calls that reached the gate, and tool calls that actually ran.
        # A tool auto-approved upstream never raises a permission request, so it
        # executes without a gate decision: correlating the two by
        # ``tool_call_id`` is what lets a caller see that work happened.
        gate_decided_ids: set[str] = set()
        executed_calls: list[tuple[str, str]] = []
        retrying = False
        # Billing accrued on THIS attempt is measured against the stats object as
        # it stands now: a retry installs a fresh one, so without a per-attempt
        # baseline an attempt that was billed and then failed is invisible.
        attempt_stats_before = _billing_stats(provider)
        events: Any = None
        try:
            message = continuation or _active_line.current()
            gated: dict[str, Any] = {} if prompt_gate is None else {"prompt_gate": prompt_gate}
            if agent_started and not continuation:
                # The turn the engine started on its own: read, nothing sent.
                started: Any = provider
                events = started.stream_unsolicited()
            elif allow_image:
                events = provider.stream(message, **gated)
            else:
                events = provider.stream(message, allow_image=False, **gated)
            async for event in events:
                if continuing:
                    # Past a completion the continuation follows: the rest of
                    # this prompt's stream is read to its end, never acted on.
                    continue
                if event.kind in PROMPT_ANSWER_EVENTS:
                    answered_prompt = turn_answered = True
                if late is not None:
                    late.prompt_runs = event.kind != EVENT_COMPLETE
                    if event.kind == EVENT_TOOL_RESULT:
                        late.finished(event.tool_call_id or "")
                if _undelivered_watch is not None:
                    # A dispatched worker's report the harness never delivered.
                    if event.kind == EVENT_TOOL_CALL:
                        _undelivered_watch.on_call(event)
                    elif event.kind == EVENT_TOOL_RESULT:
                        await _undelivered_watch.on_result(event)
                if (
                    (deny_waivers or on_deny_hit is not None)
                    and event.kind == EVENT_SUBAGENT_ACTIVITY
                    and event.sub_session_id
                    and event.tool_call_id
                ):
                    # A native sub-agent's call, named before its permission
                    # request: that request gets none of the turn's waivers.
                    _child_calls.add(event.tool_call_id)
                if restart_reply is not None and restart_reply(event):
                    result_text = echo_held = continued_text = refused_kept = ""
                    refusal = RefusalHopText()
                if on_event is not None:
                    try:
                        await on_event(event)
                    except Exception:
                        logger.warning(
                            "stream_and_collect: on_event observer failed", exc_info=True
                        )
                if spec_hooks is not None:
                    await spec_hooks.observe(event)
                if ends_text(event):
                    # A steering note left open here takes in nothing that follows.
                    result_text = close_open_ack(result_text)
                result_text = refusal.fold(event, result_text)
                if event.kind == EVENT_TEXT_CHUNK:
                    text = event.text
                    if not result_text:
                        held = echo_held + text
                        # Whole placeholders before the last one are done with: the
                        # hold stays at the size of one, however many it opens with.
                        start, cut = 0, echo_prefix_len(held)
                        while cut and (more := echo_prefix_len(held, start + cut)):
                            start, cut = start + cut, more
                        held = held[start:]
                        if could_be_echo(held):
                            echo_held = held
                            continue
                        # The placeholder, then the model's own words after it.
                        text = held[cut:].lstrip() if cut else held
                        if cut and text and could_be_echo(text):
                            # The placeholder, then the start of another one: held
                            # until it ends or stops matching.
                            echo_held = held
                            continue
                        echo_held = ""
                    elif text and refusal.opens_after_call(result_text):
                        # What was said before the tool call and what is said after
                        # it are two messages of the reply.
                        text = _paragraph_break(result_text, text) + text
                    result_text += text
                    if on_chunk:
                        on_chunk(text)
                elif event.kind == EVENT_PERMISSION_REQUEST:
                    if event.tool_call_id and event.tool_call_id in _child_calls:
                        event.native_child_call = True
                    # Captures this decision's outcome and mechanism, so a hard
                    # security block is distinguishable from a governance denial
                    # or an unattended-approval timeout. Only the former says
                    # anything about the job itself.
                    _decision: list[tuple[str, str, str]] = []

                    def _note_decision(
                        outcome: str, mech: str, why: str, tier: str = "", _event: Any = event
                    ) -> None:
                        _decision.append((outcome, mech, why))
                        # Told here, before the refusal goes on the wire: a deadline
                        # that cancels the reject must not lose it. Only a refusal
                        # carries a reason, and the callee keeps deny-rule ones.
                        if why and on_deny_hit is not None:
                            from kiro_crew.dashboard.deny_override import (
                                DENY_OVERRIDE_TIER,
                                request_takes_waivers,
                            )
                            from kiro_crew.security.soft_confirm import event_command

                            try:
                                # The command itself, so the owner sees what an allow
                                # lets through; a title only for a call with none.
                                on_deny_hit(
                                    event_command(_event) or _event.title or "",
                                    why,
                                    request_takes_waivers(provider, _event)
                                    # A hook-gate refusal is waivable only from the
                                    # deny-rules tier; another tier (an MCP auto-deny,
                                    # say) never reads the waivers.
                                    and (
                                        mech not in ("always_deny_hook", "policy_deny")
                                        or tier == DENY_OVERRIDE_TIER
                                    ),
                                )
                            except Exception:
                                logger.debug("on_deny_hit callback failed", exc_info=True)

                    with unattended_turn(unattended):
                        approved = await _resolve_permission(
                            provider,
                            event,
                            approval_policy,
                            hooks,
                            on_tool_approval,
                            session_key=session_key,
                            agent=agent,
                            app=app,
                            app_run=app_run,
                            also_agent=also_agent,
                            turn_floor=turn_floor,
                            turn_withdrawal=turn_withdrawal,
                            turn_approval_answered=turn_approval_answered,
                            deny_waivers=deny_waivers,
                            trust_reads=trust_reads,
                            auto_holds=auto_holds,
                            late=late,
                            on_decision=_note_decision,
                            **(
                                {"spec_floor": spec_hooks.refusal}
                                if spec_hooks is not None and spec_hooks.gated
                                else {}
                            ),
                        )
                    if on_tool_gate:
                        _mech, _why = _decision[-1][1:] if _decision else ("", "")
                        _same = ""
                        if late is not None:
                            from kiro_crew.dashboard.deferred_approvals import agents_call_key

                            _same = agents_call_key(event, provider)
                        gate_this_attempt.append(
                            (
                                event.title or "",
                                approved,
                                _mech.startswith("always_deny"),
                                _why,
                                _mech == "spec_hook_refused",
                                (_call_fingerprint(event), _same),
                                _mech == "batch_write_guard",
                            )
                        )
                        if event.tool_call_id:
                            gate_decided_ids.add(event.tool_call_id)
                    if not approved:
                        continue
                elif event.kind == EVENT_TOOL_CALL:
                    settle_echo_hold()
                    tool_call_count += 1
                    # Sticky across attempts (never reset in the retry loop):
                    # once ANY attempt fired a tool, a transient path must not
                    # replay the original prompt — see _turn_tool_activity.
                    _turn_tool_activity = True
                    if on_tool_gate:
                        executed_calls.append((event.tool_call_id or "", event.title or ""))
                    if max_turns is not None and tool_call_count > max_turns:
                        logger.warning(
                            "max_turns=%d exceeded (%d tool calls), breaking",
                            max_turns,
                            tool_call_count,
                        )
                        _sel().log_tool_invocation(
                            session_key="",
                            source="llm_helpers",
                            tool_name=event.title or "",
                            tool_kind=event.tool_kind,
                            outcome="denied_max_turns",
                            metadata={"max_turns": max_turns, "count": tool_call_count},
                        )
                        break
                    # The call as issued, not a verdict: this frame comes before
                    # the call's permission request, whose decision row
                    # _resolve_permission writes.
                    _sel().log_tool_invocation(
                        session_key="",
                        source="llm_helpers",
                        tool_name=event.title,
                        tool_kind=event.tool_kind,
                        outcome="invoked",
                    )
                    # The turn's own session names the caller, so a bot- or
                    # folder-scoped hook is judged for this turn. Skipped where
                    # *spec_hooks* runs them at the permission request this frame
                    # comes before (a cron turn on KAS), so each runs once.
                    if not getattr(spec_hooks, "fires_pre_tool_at_gate", False):
                        await fire_tool_hooks(
                            get_global_hook_store(),
                            event.title,
                            event.tool_input,
                            session_key=session_key or None,
                            raw_tool_params=getattr(event, "raw_tool_params", None),
                        )
                elif event.kind == EVENT_STEER_CONSUMED:
                    consumed_this_attempt.append(event.text or "")
                elif event.kind == CONTEXT_EVENT_COMPACTION:
                    if on_compaction:
                        try:
                            on_compaction(event)
                        except Exception:
                            logger.debug("on_compaction callback failed", exc_info=True)
                elif event.kind == EVENT_COMPLETE:
                    settle_echo_hold()
                    follow_up = (
                        timed_out_continuation(event)
                        if timed_out_sent < STOP_RECOVERY_MAX_RETRIES
                        else ""
                    )
                    if follow_up:
                        # A call's own silence timer ended this prompt: its
                        # completion is not the turn's. Once the stream has run
                        # out, the same session is told the call timed out.
                        timed_out_sent += 1
                        continuation = follow_up
                        continuing = True
                        continue
                    if late is not None and _ended_well(event) and late.waits():
                        waits_after = event
                        continuing = True
                        continue
                    if on_complete:
                        try:
                            on_complete(event)
                        except Exception:
                            logger.debug("on_complete callback failed", exc_info=True)
                    unfinished = unfinished_turn_error(
                        event, _join_continued(continued_text, result_text, heading)
                    )
                    if unfinished is not None:
                        raise unfinished
                    break
            # Closed on this task at each way out of the loop, so its own ``aclosing``
            # blocks unwind here. Left to the collector, the finalizer closes it from
            # wherever the collection happened. Off, main leaves it to the finalizer.
            if runtime_fabric_on():
                await _close_stream(events)
            settle_echo_hold()
            if waits_after is not None and late is not None:
                # Off during the wait: a turn a deadline ends there ends as any other.
                continuing = False
                continuation = await late.next_prompt() or ""
                continuing = bool(continuation)
                if not continuing and on_complete:
                    try:
                        on_complete(waits_after)
                    except Exception:
                        logger.debug("on_complete callback failed", exc_info=True)
            if continuing:
                continued_text = _join_continued(continued_text, result_text, heading)
                heading = late.heading if late is not None and waits_after is not None else ""
                refused_kept = refusal.kept
                calls_before = 0
                continue
            # kiro-cli's [STEERING steer-…] ack is protocol, not the answer.
            from kiro_crew.messaging.driver import strip_steering_markers

            return strip_steering_markers(_join_continued(continued_text, result_text, heading))
        except AcpError as exc:
            if runtime_fabric_on():
                await _close_stream(events)
            msg = str(exc)
            if acp_error_is_transient(exc) and runtime_fabric_on():
                # A throttled attempt teaches the agent budget's learned cap; the
                # step keeps its place while it sleeps before the retry below.
                from kiro_crew.learned_throttle_cap import account_of, teach_from_throttle

                teach_from_throttle(
                    exc, key=budget_key or session_key, account=account_of(provider)
                )
            if is_context_overflow_error(exc):
                # Left on the provider for ``recycle_background``: a caller that
                # swallows this error (history consolidation does) still has its
                # shared ``_bg`` conversation replaced rather than kept at a size
                # every later turn is refused on.
                from kiro_crew.session_background import mark_context_overflowed

                mark_context_overflowed(provider)
            # See is_prompt_busy for why this is structural rather than a
            # substring test. Both arms below (cancel+retry and
            # PromptBusyExhaustedError) hang off it, and the unattended callers
            # (workflows/agent_pool, handlers/side, the subagent-completion
            # injector) depend on them to reset a wedged parent session, so a
            # missed wedge surfaces a generic failure and leaves the session
            # stuck.
            busy = is_prompt_busy(exc)

            # ── Case 1: prompt-busy (provider mid-turn) — cancel + retry. ──
            if busy:
                if attempt >= _PROMPT_BUSY_RETRIES:
                    # Provider is permanently stuck — kill it so the next
                    # get_or_create cold-starts a fresh process.
                    logger.warning(
                        "Prompt busy after %d retries, shutting down provider", _PROMPT_BUSY_RETRIES
                    )
                    try:
                        await provider.shutdown()
                    except Exception:
                        logger.debug("Provider shutdown after busy retries failed", exc_info=True)
                    raise PromptBusyExhaustedError(msg) from exc
                logger.warning(
                    "Prompt busy (attempt %d/%d), cancelling and retrying: %s",
                    attempt + 1,
                    _PROMPT_BUSY_RETRIES,
                    exc,
                )
                try:
                    await provider.cancel()
                except Exception:
                    logger.debug("Cancel before retry failed", exc_info=True)
                await asyncio.sleep(_PROMPT_BUSY_DELAY * (2**attempt))
                attempt += 1
                retrying = True
                continue

            # ── Case 1.5: Kiro's per-user limit refused the turn after output. ──
            # The output came from model calls Kiro accepted, so the session goes on from
            # there and the original prompt is never sent again. The gate holds the send.
            if request_limit_continue and turn_answered:
                from kiro_crew.agent_sdk.request_limit import paces

                paced = paces(exc)
                limit_refusals = limit_refusals + 1 if paced and not answered_prompt else 0
                if paced and limit_refusals <= _TRANSIENT_RETRIES:
                    settle_echo_hold()
                    delay = transient_retry_delay(1)
                    logger.warning(
                        "Kiro's per-user limit refused the turn after output, "
                        "continuing it in %.1fs: %s",
                        delay,
                        exc,
                    )
                    await asyncio.sleep(delay)
                    if not answered_prompt:
                        # The refused continue. One the backend still holds is only read
                        # twice: it asks for nothing new.
                        await _discard_failed_prompt(provider)
                    if answered_prompt or not continuation:
                        # A continuation nothing answered is sent again as it was: a
                        # timed-out call's says which call, and to check what it did.
                        continuation = request_limit_continue
                    continued_text = _join_continued(continued_text, result_text, heading)
                    if on_request_limit_continue:
                        from kiro_crew.messaging.driver import strip_steering_markers

                        # Filtered as the returned text is, so the two compare equal.
                        on_request_limit_continue(strip_steering_markers(continued_text))
                    if result_text:
                        # A tool call ended what was said: what follows is a new message.
                        heading = "" if refusal.opens_after_call(result_text) else None
                    refused_kept = refusal.kept
                    calls_before = tool_call_count
                    continuing = True
                    continue
                if paced or continuation == request_limit_continue:
                    # The refusals in a row are spent, or another error ended the continue:
                    # it raises as after any output, with no retry below.
                    setattr(exc, TOOL_ACTIVITY_ATTR, _turn_tool_activity)
                    raise

            # ── Case 2: transient backend (Bedrock 5xx / throttle / stream) ──
            # Credential is valid; the server hiccupped. Retry with exponential
            # backoff + jitter. Distinct budget from prompt-busy.
            #
            # Guards:
            #   - retry_transient: callers that own an outer transient loop pass
            #     False so the inner arm doesn't compound their attempts.
            #   - `not (result_text or refusal.kept)`: only retry if NO tokens
            #     have streamed yet. A partial response must not be retried — the
            #     re-run would duplicate the already-emitted output.
            #   - `not _turn_tool_activity`: only retry if no attempt fired a
            #     tool call. A textless tool can already have mutated state.
            if (
                retry_transient
                and not (result_text or refusal.kept)
                and not _turn_tool_activity
                and acp_error_is_transient(exc)
                and transient_attempts < transient_retries
            ):
                transient_attempts += 1
                # Exponential backoff with per-process jitter (see _JITTER_RNG):
                # deterministic within a process for tests, uniform across the
                # fleet so co-located peers don't retry in lockstep. A throttle
                # waits on the throttle curve, as the interactive ladder does.
                if acp_error_is_throttle(exc):
                    delay = throttle_retry_delay(transient_attempts)
                else:
                    delay = transient_retry_delay(transient_attempts)
                logger.warning(
                    "Transient backend error (attempt %d/%d), retrying in %.1fs: %s",
                    transient_attempts,
                    transient_retries,
                    delay,
                    exc,
                )
                if runtime_fabric_on():
                    # Asleep before its retry, the turn has no model call in flight.
                    # Imported here: an MCP server imports this module before it lists.
                    from kiro_crew.agent_budget import AGENT_BUDGET  # noqa: PLC0415

                    async with AGENT_BUDGET.off_cap(budget_key or session_key):
                        await asyncio.sleep(delay)
                else:
                    await asyncio.sleep(delay)
                await _discard_failed_prompt(provider)
                retrying = True
                continue

            # ── Case 2.75: throttle-exhaustion fallback chain ──
            # The same-model budget (Case 2) is spent and the error is still
            # transient (throttle/capacity — a throttle carries no rejection
            # metadata, so Case 2.5 can never fire for it). Walk the configured
            # chain: substitute set_model, then re-prompt. Two attempts per
            # candidate (initial + one ~2s retry — see FALLBACK_CANDIDATE_
            # ATTEMPTS), advance on transient failure, propagate non-transient
            # immediately (the classifier gate above already ensures that).
            # Empty chain ⇒ this block is inert and Case 3 surfaces the error
            # directly.
            #
            # ``not _turn_tool_activity`` is load-bearing over and above
            # the no-text guard: a tool call can complete an EXTERNAL
            # MUTATION before any text streams. Any fired tool across ANY
            # attempt disables every original-prompt replay for this call.
            #
            # Kiro's per-user rate limit is shared by every model: a swap cannot
            # clear it, so it surfaces as its own error instead.
            if (
                retry_transient
                and not (result_text or refusal.kept)
                and not _turn_tool_activity
                and _fb_state is not None
                and acp_error_is_transient(exc)
                and transient_attempts >= transient_retries
                and getattr(exc, "user_rate_limit", False) is not True
                # Nor does a swap end another program's hold on the session.
                and not (runtime_fabric_on() and getattr(exc, "held_elsewhere", False) is True)
            ):
                if _fb_state.should_retry_active():
                    # Final attempt on the current candidate — the shared
                    # budget body already recorded it.
                    delay = transient_retry_delay(1)
                    logger.warning(
                        "model fallback: candidate %s still failing (attempt %d/%d), "
                        "retrying in %.1fs: %s",
                        _fb_state.active,
                        _fb_state.attempts,
                        FALLBACK_CANDIDATE_ATTEMPTS,
                        delay,
                        exc,
                    )
                    await asyncio.sleep(delay)
                    await _discard_failed_prompt(provider)
                    retrying = True
                    continue
                # Advance to the next usable candidate via the shared walk
                # step (marker-seeded primary, skip-active, substitute
                # set_model, sticky-marker publish, greppable warning).
                _cand = await advance_fallback_candidate(
                    provider, _fb_state, surface="stream_and_collect"
                )
                if _cand is not None:
                    await asyncio.sleep(transient_retry_delay(1))
                    await _discard_failed_prompt(provider)
                    retrying = True
                    continue
                _story = _fb_state.exhaustion_story()
                if _story:
                    # Chain exhausted: surface the ORIGINAL error class with the
                    # chain's story attached for the delivering surface, and
                    # keep the incident greppable.
                    logger.warning(
                        "model fallback: chain exhausted (%s); surfacing original error: %s",
                        _story,
                        exc,
                    )
                    try:
                        setattr(exc, FALLBACK_STORY_ATTR, _story)
                    except Exception:
                        pass
                # Fall through to Case 2.5 / Case 3.

            # ── Case 2.5: model rejected (e.g. "auto" on GovCloud) — retry once
            # with the first advertised model. ──
            # Same reactive fallback as run_bg_oneliner: some partitions do not
            # serve the "auto" sentinel, and the advertised list cannot gate it
            # statically. When the backend rejects a model AND names available
            # alternatives, retry ONCE with the first usable advertised model.
            # Only fires when no tokens have streamed (safe to replay) and the
            # error carries rejection metadata.
            #
            # OPT-IN (model_fallback=True): a silent model swap is only correct
            # for a caller that did NOT choose the model — a background/system
            # turn on the governed "auto" (history consolidation). An interactive
            # turn where the user picked a model must surface the rejection, not
            # swap underneath them (AGENTS.md), so the default is off.
            rejected = getattr(exc, "rejected_model", None)
            if (
                model_fallback
                and not (result_text or refusal.kept)
                and rejected
                and not _model_fallback_attempted
            ):
                fallback = reactive_model_candidate(exc, rejected)
                if fallback:
                    _model_fallback_attempted = True
                    set_model_fn = getattr(provider, "set_model", None)
                    if set_model_fn:
                        try:
                            await set_model_fn(fallback)
                        except Exception:
                            logger.debug(
                                "set_model(%r) failed during model fallback",
                                fallback,
                                exc_info=True,
                            )
                    logger.warning(
                        "stream_and_collect: model %r rejected; " "retrying once with %r",
                        rejected,
                        fallback,
                    )
                    retrying = True
                    continue

            # ── Case 3: fatal (auth, validation, exhausted retries) — propagate. ──
            # Say whether a tool fired this turn, so a caller that re-runs the
            # prompt on a fresh session can refuse to repeat a side effect.
            setattr(exc, TOOL_ACTIVITY_ATTR, _turn_tool_activity)
            raise
        finally:
            if runtime_fabric_on():
                await _close_stream(events)
            # Runs before the value reaches the caller on success, and before the exception
            # propagates on failure, so the acknowledgement always precedes the cleanup that
            # would otherwise requeue the question.
            #
            # Billing is folded in on EVERY attempt, including the ones abandoned by a
            # retry: an attempt whose metering frame landed before the error was billed,
            # and the retry replaces the stats object that carried it. The sum so far is
            # published as every attempt ends, for a reader during the turn
            # (`turn_usage_so_far`). The total is published on the attempt that is
            # terminal -- the same `not retrying` condition the callbacks below use -- so
            # one logical turn publishes it once, whether it returns or raises.
            turn_billed = _sum_usage(
                turn_billed, _attempt_usage(provider, since=attempt_stats_before)
            )
            try:
                setattr(provider, _TURN_BILLED_SO_FAR_ATTR, (_billing_stats(provider), turn_billed))
            except Exception:
                logger.debug("publishing the turn's usage so far failed", exc_info=True)
            if not retrying and not continuing:
                try:
                    setattr(
                        provider,
                        _TURN_BILLED_ATTR,
                        (_billing_stats(provider), turn_billed),
                    )
                except Exception:
                    # A provider that refuses the attribute (slots, frozen doubles)
                    # simply leaves the caller on the live-stats fallback.
                    logger.debug("publishing accumulated turn usage failed", exc_info=True)
            if not retrying and on_steer_consumed:
                for consumed_text in consumed_this_attempt:
                    on_steer_consumed(consumed_text)
            if late is not None and continuing:
                decided_before += gate_this_attempt
                gate_this_attempt = []
            if not retrying and on_tool_gate:
                decided = gate_this_attempt if continuing else decided_before + gate_this_attempt
                answered = late is not None and not late.waits()
                for gate_decision, deferred in _without_retried_stalls(decided):
                    if answered and gate_decision[3] == WAITING_FOR_APPROVAL:
                        # Its card is closed: refused as by any no or expiry, with no reason.
                        gate_decision = (*gate_decision[:3], "", gate_decision[4])
                    try:
                        if deferred:
                            on_tool_gate(*gate_decision, deferred=True)
                        else:
                            on_tool_gate(*gate_decision)
                    except Exception:
                        # A caller's bookkeeping must never abort the turn.
                        logger.debug("on_tool_gate callback failed", exc_info=True)
                # A tool that executed without a matching gate decision was
                # permitted upstream, so it counts as an approval: work happened.
                # An id-less execution cannot be correlated, so it counts too —
                # over-reporting work risks a missed detection, under-reporting
                # it fails a job that did something.
                for _exec_id, _exec_title in executed_calls:
                    if _exec_id and _exec_id in gate_decided_ids:
                        continue
                    try:
                        on_tool_gate(_exec_title, True, False, "", False)
                    except Exception:
                        logger.debug("on_tool_gate callback failed", exc_info=True)


async def stream_and_collect_json(
    provider: LLMProvider,
    message: str,
    *,
    approval_policy: ToolApprovalPolicy = ToolApprovalPolicy.AUTO_APPROVE,
    hooks: HookManager | None = None,
    on_chunk: Callable[[str], None] | None = None,
    model_fallback: bool = False,
    allow_image: bool = True,
    on_event: Callable[[LLMEvent], Awaitable[None]] | None = None,
    spec_hooks: Any = None,
    parse: Callable[[str], dict | None] | None = None,
    retry_transient: bool = True,
) -> dict | None:
    """Stream a message and parse the response as JSON.

    Combines ``stream_and_collect`` with ``parse_llm_json``, or with *parse*
    when the caller reads the reply itself.
    Returns parsed dict or None on failure. *on_event*, *spec_hooks* and
    *retry_transient* are handed to ``stream_and_collect`` unchanged. A turn cut at its token or request
    cap raises ``unfinished_turn_error``: a complete record nested in the cut
    object would otherwise parse as the answer.
    """
    ended: list[LLMEvent] = []
    text = await stream_and_collect(
        provider,
        message,
        approval_policy=approval_policy,
        hooks=hooks,
        on_chunk=on_chunk,
        model_fallback=model_fallback,
        allow_image=allow_image,
        on_event=on_event,
        spec_hooks=spec_hooks,
        on_complete=ended.append,
        retry_transient=retry_transient,
    )
    cut = unfinished_turn_error(ended[-1], text, limits_fail=True) if ended else None
    if cut is not None:
        raise cut
    return (parse or parse_llm_json)(text)
