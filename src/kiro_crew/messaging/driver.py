"""Layer 2 -- the channel-neutral ``TurnDriver``.

The ``TurnDriver`` consumes a provider's event stream (``AcpEvent``s) and
emits abstract :class:`OutputEvent`s to a per-transport :class:`Renderer`.
It owns the channel-neutral turn concerns -- credential/exfiltration
redaction and the tool-approval decision -- so every channel inherits them
once.

This module stays dependency-neutral: it imports only the ``acp.types``
event constants (a stdlib-only leaf), the ``security`` redactors (also a
leaf), and ``messaging.directive_tracker`` (the ``session_directive`` codec's
per-turn consumer). It
does NOT import ``kiro_crew.slack`` or ``kiro_crew.dashboard``.

This driver is the channel-neutral core shared by every transport;
Slack-specific rendering lives in the Slack ``Renderer``
(``kiro_crew.slack.renderer``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import AsyncIterable, AsyncIterator, Sequence
from dataclasses import replace
from typing import Any, Awaitable, Callable

from kiro_crew import name_grant, redaction_seams
from kiro_crew.acp.types import (
    EVENT_AGENT_SWITCHED,
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_PERMISSION_REQUEST,
    EVENT_STEER_CONSUMED,
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    EVENT_TOOL_RESULT,
    STOP_CLASS_CANCELLED,
    STOP_CLASS_SUCCEEDED,
    STOP_REASON_CANCELLED,
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_MAX_TURN_REQUESTS,
    STOP_REASON_REFUSAL,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TOOL_STALL,
    TERMINAL_TOOL_STATUSES,
    classify_stop_reason,
)
from kiro_crew.channel_spec_hooks import spec_agent
from kiro_crew.constants import (
    _STEERING_TAIL_PREFIX_RE,
    DENY_CAUSE_APPROVAL_TIMEOUT,
    DENY_CAUSE_APPROVAL_UNDELIVERABLE,
    DENY_CAUSE_POLICY,
    DENY_CAUSE_SURFACE_POLICY,
    STEER_NOTICE_BOUND_SECS,
)
from kiro_crew.deny_notice import (
    DENY_CAUSE_BOT_WAKE_NO_ASKER,
    decider_reject_kwargs,
    host_reject_kwargs,
    steer_refusal_notice,
    told_cause,
)
from kiro_crew.executors import run_in_tool_gate_pool
from kiro_crew.hooks import approver_present
from kiro_crew.late_approvals import ApprovalDeferred
from kiro_crew.messaging import late_cards, session_trust
from kiro_crew.messaging.alternation_echo import could_be_echo, drop_echo, echo_prefix_len, is_echo
from kiro_crew.messaging.compaction_notice import (
    _CompactionNoticeFilter,
    is_internal_compaction_notice,
)
from kiro_crew.messaging.directive_tracker import DirectiveTracker
from kiro_crew.messaging.driver_quoted_markers import QuotedDirectiveFilter
from kiro_crew.messaging.empty_turn_copy import (
    EMPTY_TURN_NOTICE,
    EMPTY_TURN_NOTICE_AFTER_WORK,
    EMPTY_TURN_NOTICE_ERROR,
    EMPTY_TURN_NOTICE_ERROR_AFTER_WORK,
    EMPTY_TURN_NOTICE_REFUSAL,
    EMPTY_TURN_NOTICE_UNCLOSED,
    EMPTY_TURN_NOTICE_UNCLOSED_AFTER_WORK,
    GATEWAY_EXIT_TURN_NOTICE,
    STEP_LIMIT_TURN_NOTICE,
    UNFINISHED_TURN_NOTICE,
)
from kiro_crew.messaging.link import CHANNEL_SESSION_NAMESPACES, channel_namespace_of
from kiro_crew.messaging.person_holds import held_for_person, mode_approves
from kiro_crew.messaging.renderer import (
    COMPACTION,
    DONE,
    REFUSAL_HOP,
    REFUSAL_KEPT,
    STEER_CONSUMED,
    TEXT_CHUNK,
    THINKING,
    TOOL_CALL,
    TOOL_RESULT,
    TOOL_TITLE,
    OutputEvent,
    Renderer,
)
from kiro_crew.messaging.script_hooks import ScriptHookTurn, with_hook_context
from kiro_crew.messaging.steer_ack import STEER_MARKER_RE as _STEER_MARKER_RE
from kiro_crew.messaging.steer_ack import STEER_PREFIX as _STEER_PREFIX
from kiro_crew.messaging.steer_ack import balanced_close, strip_steering_acks
from kiro_crew.messaging.switch_notice import SwitchNotice
from kiro_crew.messaging.tool_hooks import ChannelTurnHooks
from kiro_crew.monitoring.completion import (
    MonitorCompletionHook,
    disposition_for_stop_reason,
    is_monitor_completion_evidence,
)
from kiro_crew.permission_floor import OUTCOME_REJECTED_TRANSPORT_FLOOR
from kiro_crew.prompt_segments import text_only_except
from kiro_crew.security import StreamRedactor, redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel
from kiro_crew.tool_call_title import derive_tool_call_title
from kiro_crew.tool_gate_busy import TOOL_GATE_BUSY_REASON
from kiro_crew.tool_grant_launch_audit import follow_agent_switch
from kiro_crew.tracing import steps as trace_steps
from kiro_crew.tracing import surfaces as trace_surfaces

logger = logging.getLogger(__name__)

# Approval modes (mirrors slack/handler APPROVAL_* + the dashboard ladder).
APPROVAL_AUTO = "auto"
APPROVAL_TRUST = "trust"
APPROVAL_TRUST_READS = "trust-reads"
APPROVAL_INTERACTIVE = "interactive"

#: A decision callback: given a permission-request event, return True to
#: approve. Used for the interactive ladder (each channel supplies its own,
#: e.g. by awaiting a button click). Returns None/False => deny.
#:
#: A decider MAY also carry ``last_deny_cause``: set on every call, ``""`` for a
#: human's own answer (or no answer worth explaining) and a ``DENY_CAUSE_*``
#: name from ``kiro_crew.constants`` when the denial was the host's doing:
#: :data:`DENY_CAUSE_APPROVAL_TIMEOUT`, recorded by every shipped decider when
#: its prompt expires unanswered, or :data:`DENY_CAUSE_APPROVAL_UNDELIVERABLE`,
#: recorded when the prompt never reached the channel (text-reply, Discord,
#: Telegram and Teams deciders). After a denial the driver steers the cause into
#: the running turn BEFORE it rejects, each with its own reason, so the model is
#: not left with kiro-cli's generic "User denied tool execution" for a call
#: nobody answered. A plain callable without the attribute is a denial with no
#: cause. One offering ``take_person_reason`` hands over a reason typed with a Deny.
ApprovalDecider = Callable[[Any], Awaitable[bool]]

#: Strong references to the teardown-time orphan rejects scheduled by
#: :meth:`TurnDriver._steer_deny_cause`: asyncio holds tasks weakly, and these
#: are created exactly while the turn is unwinding.
_orphan_rejects: "set[asyncio.Task[Any]]" = set()

#: A synchronous predicate: given the PERMISSION EVENT, return True to
#: auto-approve that tool regardless of the interactive ladder. The caller
#: injects this (keeping the driver channel-neutral) to preserve hook-driven
#: auto-approval such as ``auto_approve_subagent_spawn`` for the ``spawn_run``
#: tool. It receives the whole event — never just the title — because the
#: title is model-authored and a security predicate must key on canonical
#: identity (``event.tool_name`` / ``event.is_shell``).
AutoApprovePredicate = Callable[[Any], bool]

#: A session-directive consumer: ``(kind, args) -> awaitable``. The driver
#: invokes it when a genuine directive-tool result (see ``session_directive``)
#: carries a decoded marker; the caller injects a consumer bound to ITS OWN
#: session key (keeping the driver channel-neutral), typically
#: ``messaging.dispatch.build_directive_consumer``. The awaited value is the
#: structured terminal-turn signal: ``True`` when the applied directive is the
#: turn's intended terminal output (``DirectiveOutcome.ends_turn``), so the
#: empty-turn verdict is owed no notice. Any other value (``None`` from an
#: older consumer) means the turn is judged as usual.
DirectiveConsumer = Callable[[str, dict[str, Any]], Awaitable[Any]]


def directive_event_observer(tracker: DirectiveTracker) -> Callable[[Any], Awaitable[None]]:
    """An ``on_event`` observer that feeds *tracker* the raw events it reads.

    For a caller that streams with ``stream_and_collect`` rather than this
    driver, so its turn applies session directives through the same tracker.
    """

    async def _observe(event: Any) -> None:
        kind = getattr(event, "kind", "")
        if kind == EVENT_TOOL_CALL:
            tracker.record_tool_call(event)
        elif kind == EVENT_TOOL_CALL_UPDATE:
            tracker.record_tool_call_update(event)
        elif kind == EVENT_SUBAGENT_ACTIVITY:
            tracker.on_subagent_activity(event)
        elif kind == EVENT_TOOL_RESULT:
            await tracker.on_tool_result(event)

    return _observe


# ── Empty-turn verdict ─────────────────────────────────────────────────────
#
# A turn can close with no assistant text at all: the backend answers the
# prompt with a bare terminal (a reasoning-only generation, a model that
# returned an empty completion), runs a tool and stops without a closing
# reply, or ends on an ``error:``-family terminal the ACP layer synthesised.
# ``run()`` then returns ``""`` exactly as it does for a cancelled turn, and
# a renderer that keys only on "is the body empty" cannot tell a reply that
# was never produced from a turn that carried its text in an earlier segment.
# So the driver, which sees the whole stream, states the verdict ONCE and both
# consumers read it: the renderer receives it on the ``DONE`` event
# (``OutputEvent.notice``) and posts it in place of its bare placeholder, and
# the dispatcher reads ``TurnDriver.empty_turn_notice`` to persist the
# same sentence as a ``notice`` row. The two cannot disagree because neither
# derives its own.
#
# The sentences live in :mod:`kiro_crew.messaging.empty_turn_copy`, shared with
# the dashboard runner (``chat_runner``), so a user who sees a channel thread
# mirrored into the dashboard reads one story. Each sentence tells the user
# what to DO, and the remedy is split by whether the turn did work first: a
# turn whose tool already ran is never told to resend, because a resend runs
# the side effect twice. The ``error:`` label interpolated into the error
# sentences comes from :data:`_ERROR_STOP_LABELS` -- fixed copy for a closed
# protocol value, never the wire string, which a backend authors and which
# would otherwise reach the channel and the transcript unredacted.
_ERROR_STOP_PREFIX = "error:"
#: The stop reasons of a turn the backend never finished, which end with
#: ``UNFINISHED_TURN_NOTICE``: the session handle's own turn ceiling
#: (``"timeout"``) or a stale turn its probe confirmed wedged. Kept here, beside
#: this module's other ACP stop reasons, so ``empty_turn_copy`` imports no ACP
#: name: it is loaded while ``kiro_crew.acp.client`` initialises.
UNFINISHED_STOP_REASONS = frozenset({"timeout", STOP_REASON_STALE_RECOVER})
#: The ``error:``-family terminals the ACP layer itself synthesises, each with
#: the words the notice uses for it. Any other ``error:`` reason -- the family
#: is open on the wire -- takes the generic label, so no backend prose is ever
#: interpolated into user-facing copy.
_ERROR_STOP_LABELS: dict[str, str] = {
    STOP_REASON_TOOL_STALL: "tool stall",
    STOP_REASON_COMPACTION_FAILED: "compaction failed",
}
_ERROR_STOP_GENERIC_LABEL = "backend error"

#: What the tool gate answers for a call no ``mc-toolgate`` worker ran inside the
#: queue bound (``executors.run_in_tool_gate_pool``). Refused like a deny.
_GATE_UNJUDGED = "unjudged"


def _gate_unjudged(waited: float) -> str:
    return _GATE_UNJUDGED


def _is_fault_terminal(stop_reason: str) -> bool:
    """A terminal the user must hear about even after a quiet directive: the
    refusal, and the ``error:`` family the ACP layer synthesises. A clean
    ``end_turn`` (or an absent reason) is not one."""
    return stop_reason == STOP_REASON_REFUSAL or stop_reason.startswith(_ERROR_STOP_PREFIX)


def _is_error_terminal(stop_reason: str) -> bool:
    """The ``error:`` family the ACP layer synthesises, bar a failed compaction.

    A failed compaction is left out because the ACP compaction-status path has
    already told the user, so a second notice would repeat it.
    """
    return stop_reason.startswith(_ERROR_STOP_PREFIX) and stop_reason != (
        STOP_REASON_COMPACTION_FAILED
    )


def empty_turn_notice(
    accumulated: str,
    *,
    completed: bool,
    stop_reason: str,
    productive: bool,
) -> str:
    """The sentence a turn that produced no assistant text owes the user, or ``""``.

    ``""`` means the turn is NOT an empty reply: it produced text (a whitespace-
    only accumulation counts as none -- the steer-boundary separator is a
    ``"\\n"``), or the user cancelled it, in which case the cancel is the answer
    and a notice would contradict it. Every other textless close gets one, chosen
    by the terminal's class: refusal, the ``error:`` family (named through
    :data:`_ERROR_STOP_LABELS`, generic for a value the map does not know), a
    stream that never closed, and the plain end-of-turn.

    *productive* -- the turn ran a tool or reasoned before it ended -- selects
    the remedy on EVERY branch but the refusal: work whose side effects already
    landed must never be answered with "send your message again", because the
    resend runs it twice (``STOP_REASON_TOOL_STALL`` in particular is
    synthesised only after a tool ran). A productive turn is told to continue
    from where it stopped; a turn that did nothing keeps the resend wording.
    """
    if accumulated.strip():
        return ""
    if not completed:
        return EMPTY_TURN_NOTICE_UNCLOSED_AFTER_WORK if productive else EMPTY_TURN_NOTICE_UNCLOSED
    reason = stop_reason or ""
    if classify_stop_reason(reason).name == STOP_CLASS_CANCELLED:
        return ""
    if reason == STOP_REASON_REFUSAL:
        return EMPTY_TURN_NOTICE_REFUSAL
    if reason.startswith(_ERROR_STOP_PREFIX):
        template = EMPTY_TURN_NOTICE_ERROR_AFTER_WORK if productive else EMPTY_TURN_NOTICE_ERROR
        return template.format(reason=_ERROR_STOP_LABELS.get(reason, _ERROR_STOP_GENERIC_LABEL))
    return EMPTY_TURN_NOTICE_AFTER_WORK if productive else EMPTY_TURN_NOTICE


# kiro-cli embeds the ``[STEERING steer-<id>: …]`` frame (``messaging.steer_ack``)
# in ordinary agent_message_chunk text when it folds a mid-turn steer. It is
# transport metadata, not assistant speech.
_MAX_STEER_MARKER_CHARS = 16_384
#: Prefix closure of the same grammar :data:`_STEER_MARKER_RE` completes, reused
#: from ``constants`` rather than respelled: it answers "could this unterminated
#: tail still become a marker?", which is the question the drain below has to ask
#: before it holds text back. Sourcing the pattern from the one place the grammar
#: is written keeps the two probes from drifting apart -- a divergence
#: ``TestTheTwoSpellingsOfTheGrammarAgree`` pins.
#:
#: Recompiled with ``IGNORECASE`` because THIS module's recognizer carries it:
#: ``constants``' copy is case-sensitive on purpose (it probes the exact
#: sentinels a detach walk locates), but here a tail judged prose is EMITTED, so
#: a probe stricter than the recognizer beside it would leak the very frames
#: ``[steering steer-4a2f: ...]`` is accepted as.
_STEER_TAIL_PREFIX_RE = re.compile(_STEERING_TAIL_PREFIX_RE.pattern, re.IGNORECASE | re.DOTALL)


class _SteeringMarkerFilter:
    """Remove streamed ``[STEERING steer-…]`` frames without chunk leaks.

    The parser holds a possible marker prefix until it can classify the complete
    frame, so a UUID or summary split across provider chunks is never emitted.
    Complete markers become structured ``STEER_CONSUMED`` output events at the
    exact text boundary; everything else is returned byte-for-byte.
    """

    __slots__ = ("_buffer", "_dropping_oversized")

    def __init__(self) -> None:
        self._buffer = ""
        self._dropping_oversized = False

    def feed(self, chunk: str) -> list[tuple[str, str]]:
        if self._dropping_oversized:
            close = chunk.find("]")
            if close < 0:
                return []
            self._dropping_oversized = False
            chunk = chunk[close + 1 :]
            frames: list[tuple[str, str]] = [("steer", "")]
        else:
            frames = []
        self._buffer += chunk
        frames.extend(self._drain(final=False))
        return frames

    def flush(self) -> list[tuple[str, str]]:
        if self._dropping_oversized:
            self._dropping_oversized = False
            self._buffer = ""
            return []
        return self._drain(final=True)

    def finish(self) -> str:
        """What the held text says once nothing follows it, read as a finished text is."""
        held = "" if self._dropping_oversized else self._buffer
        self._buffer, self._dropping_oversized = "", False
        return strip_steering_acks(held)

    def _drain(self, *, final: bool) -> list[tuple[str, str]]:
        frames: list[tuple[str, str]] = []
        while self._buffer:
            start = self._buffer.find("[")
            if start < 0:
                hold = 0 if final else self._partial_prefix_len(self._buffer)
                emit = self._buffer if hold == 0 else self._buffer[:-hold]
                if emit:
                    frames.append(("text", emit))
                self._buffer = "" if hold == 0 else self._buffer[-hold:]
                break
            if start > 0:
                frames.append(("text", self._buffer[:start]))
                self._buffer = self._buffer[start:]
                continue

            upper = self._buffer.upper()
            prefix = _STEER_PREFIX.upper()
            if len(self._buffer) < len(_STEER_PREFIX) and prefix.startswith(upper):
                if final:
                    self._buffer = ""
                break
            if not upper.startswith(prefix):
                frames.append(("text", self._buffer[0]))
                self._buffer = self._buffer[1:]
                continue

            close = self._buffer.find("]")
            if close < 0:
                if _STEER_TAIL_PREFIX_RE.match(self._buffer) is None:
                    # Starting with the sentinel is not the same as being a
                    # marker. This tail cannot become one however the stream
                    # continues -- the grammar has already diverged -- so it is
                    # prose, and holding it back would end in deleting it at
                    # flush. Handed on the same way a CLOSED frame that fails
                    # `_STEER_MARKER_RE` already is, which is why "[STEERING
                    # nonsense] tail" survives today and "[STEERING nonsense"
                    # did not: the only difference between them was a "]" the
                    # writer happened to type later.
                    frames.append(("text", self._buffer[0]))
                    self._buffer = self._buffer[1:]
                    continue
                if len(self._buffer) > _MAX_STEER_MARKER_CHARS:
                    self._buffer = ""
                    self._dropping_oversized = True
                    break
                # Still a viable prefix: hold it. At `final` it is a marker the
                # stream was cut in the middle of, and that is dropped rather
                # than emitted -- leaking half a control frame to a channel is
                # the failure this class exists to prevent.
                if final:
                    self._buffer = ""
                break

            balanced = balanced_close(self._buffer, 0)
            if balanced >= 0:
                close = balanced
            elif (
                not final
                and len(self._buffer) <= _MAX_STEER_MARKER_CHARS
                and _STEER_TAIL_PREFIX_RE.match(self._buffer) is not None
            ):
                # The first "]" can close a link inside the summary while the
                # frame's own "]" is still to come. Hold, as for an unclosed
                # frame. A frame that never balances ends at that first "]" at
                # flush or past the bound, as strip_steering_markers ends it.
                break

            candidate = self._buffer[: close + 1]
            match = _STEER_MARKER_RE.match(candidate)
            if match is None:
                frames.append(("text", self._buffer[0]))
                self._buffer = self._buffer[1:]
                continue
            frames.append(("steer", (match.group(1) or "").strip()))
            self._buffer = self._buffer[close + 1 :]
        return frames

    @staticmethod
    def _partial_prefix_len(text: str) -> int:
        prefix = _STEER_PREFIX.upper()
        upper = text.upper()
        for size in range(min(len(text), len(prefix) - 1), 0, -1):
            if prefix.startswith(upper[-size:]):
                return size
        return 0


async def drop_steering_acks(
    events: AsyncIterable[Any], parser: _SteeringMarkerFilter | None = None
) -> AsyncIterator[Any]:
    """Yield one prompt's *events* without the ``[STEERING steer-…]`` frames in its text.

    For a turn loop that collects or shows the stream's text itself. Text that
    could still be a frame waits for the text that settles it, or for an event that
    ``ends_text``. Every other event passes as it arrives. A loop that keeps the
    text of a cancelled turn passes its own *parser* and asks it to ``finish``.
    """
    from kiro_crew.agent_sdk.drivers.acp_vocab import ends_text

    parser = parser or _SteeringMarkerFilter()
    last: Any = None
    failure: Exception | None = None
    try:
        async for event in events:
            text, reply = "", False
            if ends_text(event):
                text = parser.finish()
            elif reply := event.kind == EVENT_TEXT_CHUNK:
                last = event
                text = "".join(said for kind, said in parser.feed(event.text) if kind == "text")
            if text:
                yield replace(last, text=text)
            if not reply:
                yield event
    except Exception as exc:
        failure = exc  # the held text arrived before the turn failed
    if text := parser.finish():
        yield replace(last, text=text)
    if failure is not None:
        raise failure


def strip_steering_markers(text: str) -> str:
    """Remove every ``[STEERING steer-…]`` frame from a finished text.

    Unlike the stream filter, the text is whole: a ``[STEER…`` tail with no
    ``steer-`` is the answer's own text and stays. One with it is a frame the
    turn was stopped in, and goes to the end of its line.
    """
    return strip_steering_acks(text)


def sanitize_channel_replay_text(text: str) -> str:
    """Strip reserved channel protocol from one already-buffered message.

    Direct transcript replays bypass :class:`TurnDriver`, so they use this
    helper to apply the same fail-closed steering and compaction boundary.
    """
    if is_internal_compaction_notice(text):
        return ""
    parser = _SteeringMarkerFilter()
    frames = parser.feed(text)
    frames.extend(parser.flush())
    return "".join(payload for kind, payload in frames if kind == "text")


def _redact(text: str | None) -> str:
    """Scrub exfiltration URLs + credentials from text (deterministic)."""
    out, _ = redact_exfiltration_urls(text or "")
    out, _ = redact_credentials(out)
    return out


def _card_title(event: Any, kind: str, tool_name: str, mcp_server: str) -> tuple[str, str]:
    """A tool event's card title, and the whole command behind a raw-fallback one.

    The identity is passed in because a ``tool_call_update`` does not repeat the
    identity of the call it refines.
    """
    derived = derive_tool_call_title(
        title=event.title or "",
        kind=kind,
        raw_input=getattr(event, "tool_input", "") or "",
        is_shell=bool(getattr(event, "is_shell", False)),
        tool_name=tool_name,
        mcp_server=mcp_server,
    )
    raw = "" if derived.derived or not derived.title else _redact(derived.raw_title)
    return _redact(derived.title or event.title), raw


class TurnDriver:
    """Channel-neutral turn loop: provider events -> abstract output events.

    Parameters
    ----------
    provider:
        An ``LLMProvider`` whose ``stream(message)`` async-yields ``AcpEvent``s
        and which exposes ``approve_tool``/``reject_tool``.
    renderer:
        The per-transport :class:`Renderer` that maps output events to a
        native surface.
    approval_mode:
        One of ``auto`` / ``trust`` / ``trust-reads`` / ``interactive``.
        ``auto``/``trust`` auto-approve; ``interactive`` defers to *decider*.
    decider:
        Optional async callback for the interactive ladder. When omitted,
        interactive mode is deny-by-default.
    auto_approve_tool:
        Optional sync predicate ``(permission_event) -> bool``. When it
        returns True for a permission request, the tool is auto-approved
        immediately (no buttons, no decider wait), mirroring native
        ``handle_message``'s ``auto_approve_subagent_spawn`` hook for
        ``spawn_run``. It receives the EVENT so the check can use canonical,
        non-model-authored identity (``tool_name``/``is_shell``) rather than
        the forgeable title. Injected by the caller so the driver stays
        channel-neutral.
    deny_all_tools:
        Reject EVERY permission request, before any auto-approve path. For a turn
        driven by a sender the channel does not trust as its operator: the
        approval ladder alone cannot express this, because the PreToolUse hook's
        ``auto_approve`` verdict and the Trust/YOLO predicates both approve ahead
        of it. Defaults False, so every existing caller is unchanged.
    staged_paths:
        The paths the channel's own ingest saved for this message. On a ``deny_all_tools``
        turn the sender's words reach the provider as text only, except a line that is one
        of them (``prompt_segments.text_only_except``); any other turn does not read it.
    auto_approve_session:
        Optional zero-arg predicate ``() -> bool``. When it returns True, every
        permission request in this turn is auto-approved immediately (no
        buttons, no wait). Injected by the caller to honor per-session Trust /
        global YOLO without the driver depending on any channel module.
    nobody_to_ask:
        Optional sync predicate ``(permission_event) -> bool``: True for a call no person's
        message asked for (a background job's end turn read by this one). What no rung
        above the ladder approved is then denied with no prompt (``late_cards.answer``).
    auto_approve_sender:
        Optional sync predicate ``(permission_event) -> bool``, asked after
        ``auto_approve_session``. For a grant that covers the turn sender's own
        calls only: it receives the EVENT so the caller can refuse a helper
        agent's call, which arrives on the same stream.
    owners_turn:
        False when the sender is not the channel's owner: no mode then confirms an AWS
        account and role on this turn (``person_holds.left_to_person``).
    directive_consumer:
        Optional async callback ``(kind, args) -> None``. When set, the driver
        decodes session-directive markers from genuine directive-tool results
        (``EVENT_TOOL_RESULT``) and invokes the callback with the validated
        payload, so a stateless session-bound tool (``monitor_start`` /
        ``autonudge_stop`` / ...) takes effect on standalone channel
        transports. Injected by the caller with its own session key bound, so
        the driver stays channel-neutral. When omitted, directive markers are
        ignored exactly as before.
    closing_gate:
        Optional synchronous gate invoked immediately before the provider stream
        starts. Callers use it to reject a lease that shutdown cannot
        drain, and may also reject a structured monitor whose conversation
        generation changed. It must not await: the gate, monitor acceptance, and
        the stream's synchronous turn registration are one event-loop span.
    prompt_gate:
        Optional synchronous gate handed to ``provider.stream`` as its
        ``prompt_gate`` keyword: the provider calls it after its own pre-prompt
        awaits (a pending MCP change, the prompt build, the wait for the stdin
        write lock), under that lock right before the prompt is written, so
        whatever it raises ends the turn with nothing sent. Not passed when
        ``None``, so a provider without the keyword is called as before.
    event_tap:
        Optional synchronous observer handed every provider event, after a
        timed-out call's continuation has its opening alternation placeholder
        dropped (``drop_echo``) and before the driver acts on it. For a second
        surface that shows the turn as it runs (the dashboard tab of a channel
        conversation) and needs fields an ``OutputEvent`` does not carry -- a
        tool call's arguments and identity, a tool's result. It only observes:
        its return value is ignored, and an exception it raises is logged and
        swallowed, so a broken observer can never change or end the turn.
    hook_agent:
        The agent the channel resolved for this turn, whose spec's own ``hooks``
        Crew fires on a backend whose harness never receives them
        (:mod:`kiro_crew.messaging.tool_hooks`). The agent the provider's session
        was started with wins when it names one, a Crew Bot's name read as its
        template (``channel_spec_hooks.spec_agent``); a KAS batch's recorded
        agent wins over both.
    is_new_session:
        This attempt opened a new session, so ``AgentSpawn`` hooks fire.
    """

    def __init__(
        self,
        provider: Any,
        renderer: Renderer,
        *,
        approval_mode: str = APPROVAL_INTERACTIVE,
        decider: ApprovalDecider | None = None,
        auto_approve_tool: AutoApprovePredicate | None = None,
        auto_approve_session: Callable[[], bool] | None = None,
        auto_approve_sender: AutoApprovePredicate | None = None,
        nobody_to_ask: AutoApprovePredicate | None = None,
        owners_turn: bool = True,
        deny_all_tools: bool = False,
        staged_paths: Sequence[str] = (),
        tool_gate: Callable[[Any], str] | None = None,
        directive_consumer: DirectiveConsumer | None = None,
        audit_session_key: str = "",
        audit_agent: str = "kirocrew",
        closing_gate: Callable[[], None] | None = None,
        prompt_gate: Callable[[], None] | None = None,
        monitor_completion: MonitorCompletionHook | None = None,
        undelivered_watch_key: str = "",
        event_tap: Callable[[Any], None] | None = None,
        script_hooks: ScriptHookTurn | None = None,
        hook_agent: str = "",
        is_new_session: bool = False,
        soft_confirm_yolo: Callable[[], bool] | None = None,
        stopped: Callable[[], bool] | None = None,
        turn_awaited: Callable[[], bool] | None = None,
        gateway_exiting: Callable[[], bool] | None = None,
    ) -> None:
        self.provider = provider
        # A surface a person drives passes its own YOLO check: a cloud command
        # that cannot be undone then waits for its decider unless that YOLO is on
        # (``security.soft_confirm``). None (a background wake) runs it as before
        # and audits it.
        self.soft_confirm_yolo = soft_confirm_yolo
        # The turn the Hooks page's hooks that cannot refuse a call, and the user's
        # standalone hook files on those events, run for
        # (:mod:`kiro_crew.messaging.script_hooks`). None runs none of those; the
        # PreToolUse gate and the spec's own hooks still run, on a turn that admits
        # tools.
        self.script_hooks = script_hooks
        self.hook_agent = hook_agent
        self.is_new_session = is_new_session
        self.renderer = renderer
        # The session key the caller authenticated for this turn, used ONLY to say
        # whose worker-tool call the harness failed to deliver
        # (:class:`kiro_crew.undelivered_call_watch.UndeliveredCallWatch`), so a
        # dispatched worker resumed on a channel is still heard when its report
        # never arrives. Empty watches nothing.
        self.undelivered_watch_key = undelivered_watch_key
        self.approval_mode = approval_mode
        self.decider = decider
        self.auto_approve_tool = auto_approve_tool
        self.auto_approve_session = auto_approve_session
        self.auto_approve_sender = auto_approve_sender
        self.nobody_to_ask = nobody_to_ask
        self.owners_turn = owners_turn
        self.deny_all_tools = deny_all_tools
        self.staged_paths = tuple(staged_paths) if deny_all_tools else None  # None: all is read
        # Audit identity ONLY — injected by the caller (which owns the session
        # key and agent name) so the driver's security-decision audit rows are
        # attributable without the driver importing any channel module. Never
        # used for routing or authorization.
        self.audit_session_key = audit_session_key
        self.audit_agent = audit_agent
        # PreToolUse security gate: given a permission-request event, returns
        # "deny" (hard-block, un-overridable), "auto_approve" (hook approves,
        # e.g. reads), or "" (passthrough to the approval ladder). Injected by
        # the caller so the driver stays channel-neutral — it carries the
        # sensitive-path keystone + governance ceiling + deny-list that native
        # handle_message enforces via hooks.on_tool_call. Runs BEFORE the
        # auto/trust/YOLO ladder so a DENY can never be overridden.
        self.tool_gate = tool_gate
        # Session-directive consumer (see the class docstring). Applied on
        # EVENT_TOOL_RESULT for a tool call whose trusted ``_meta.kiro``
        # identity was recorded at EVENT_TOOL_CALL — the forgery gate.
        self.directive_consumer = directive_consumer
        self.monitor_completion = monitor_completion
        self.event_tap = event_tap
        # Terminal stop reason of the last run() — read by the dispatcher's
        # post-turn bookkeeping (e.g. COMPACTION_FAILED -> session reset).
        self.last_stop_reason: str = ""
        # Whether run() saw an EVENT_COMPLETE or settled a pre-stream user cancel.
        # ``last_stop_reason`` is "" both before any completion and for a completion
        # that carries no reason, and the two mean opposite things to the post-compaction
        # re-injection bookkeeping (no completion: the prompt never landed; an
        # empty reason: a normal end of turn), so the presence is kept apart.
        self.completion_observed: bool = False
        self.unfinished_turn: bool = False
        # The empty-turn verdict of the last run() (see :func:`empty_turn_notice`):
        # the sentence the dispatcher persists as a ``notice`` row when the turn
        # closed with no assistant text, ``""`` when it produced text or the
        # user cancelled. The same sentence rides the DONE event to the renderer,
        # so the bubble and the transcript can never tell two stories.
        self.empty_turn_notice: str = ""
        # Whether a TERMINAL directive applied this turn (the consumer answered
        # ``True``): a quiet end the model asked for is not an empty reply, so
        # :func:`empty_turn_notice` is not consulted. Reset per run().
        self.terminal_directive_applied: bool = False
        # The channel-safe assistant text run() has accumulated SO FAR -- the
        # same value run() returns once the stream ends, kept current at every
        # growth site so it survives an exception. A dispatcher whose run() raised
        # reads it to record the reply the renderer was already handed (and the
        # user already saw), instead of filing the turn as if it produced nothing.
        self.partial_text: str = ""
        # Whether the backend reported a ``completed`` compaction during the last
        # run(). A backend that compacts its own window drops the session-start
        # context, so the dispatcher's settle arms the one-shot re-injection flag
        # from this. Set the moment the status arrives, so it survives an
        # exception the way ``partial_text`` does.
        self.compaction_completed: bool = False
        # Synchronous pre-registration shutdown gate, supplied by the dispatcher
        # as a zero-arg closure over its SessionManager and session key. It lives
        # HERE rather than at each call site because the only placement that is
        # actually atomic is the one immediately before the provider stream opens,
        # and `run()` owns that line. Raising from it aborts the turn before any
        # prompt is registered. A driver built without one keeps the old ungated
        # behaviour, so a stand-in predating the parameter still works.
        self.closing_gate, self.prompt_gate = closing_gate, prompt_gate
        self.stopped = stopped  # a user Stop since the claim, read by ``retry_refused_model``
        self.gateway_exiting = gateway_exiting  # a cancel then is the exit's, not a person's
        # Whether something waits for this turn to end; None: it waits each card out.
        self.turn_awaited, self.cards = turn_awaited, late_cards.of_turn(None)

    async def run(self, message: str) -> str:
        """Drive one turn; return the accumulated channel-safe assistant text."""
        with (
            trace_surfaces.root(trace_surfaces.TRIGGER_CHANNEL, channel=self._trace_channel()),
            redaction_seams.output_seam(redaction_seams.CHANNELS),
        ):
            self.cards = late_cards.of_turn(self)
            try:
                return await self._drive(message)
            finally:
                if self.cards is not None:
                    self.cards.close()

    def _soft_confirm_asks(self) -> bool:
        """Whether a cloud command that cannot be undone waits for this turn's person."""
        if self.decider is None or self.soft_confirm_yolo is None:
            return False
        return not self.soft_confirm_yolo()

    def _trace_channel(self) -> str:
        """The channel this turn's message arrived on, from a closed vocabulary.

        The renderer's transport first: a reply in a dashboard-linked thread runs
        under the dashboard session's key, which names no channel.
        """
        transport = str(getattr(self.renderer, "channel_type", "") or "")
        if transport in CHANNEL_SESSION_NAMESPACES:
            return transport
        return channel_namespace_of(self.audit_session_key)

    async def _drive(self, message: str) -> str:
        # Bound here, not at module scope: ``kiro_crew.acp`` imports this package
        # while it initialises (``acp.prompt_blocks`` reads ``messaging.raster``).
        from kiro_crew.agent_sdk.capabilities import capabilities_of
        from kiro_crew.agent_sdk.drivers.acp_vocab import continue_timed_out_calls
        from kiro_crew.llm_helpers import retry_refused_model

        accumulated = ""
        self.empty_turn_notice = ""
        # Set when the terminal is one of UNFINISHED_STOP_REASONS; the dispatcher
        # reads it to book the turn a failure and reset the session.
        self.unfinished_turn = False
        self.terminal_directive_applied = False
        self.partial_text = ""
        self.compaction_completed = False
        # Whether this turn did work a reply could be missing FROM: a tool call
        # or a reasoning chunk. Decides between the two end-of-turn notices; a
        # replayed message would re-run what these already did.
        productive = False
        # True while every text chunk this turn was an adapter control notice
        # (claude's "Compacting..."). The filters and the redactor below may
        # hold text across chunks, so a released chunk is a notice only while
        # nothing else was fed.
        notices_only = True
        # Protocol framing runs BEFORE credential redaction. A steering marker
        # may split at any byte boundary; parsing it first ensures neither its
        # UUID nor its internal summary is ever committed to a renderer. The
        # security redactor then keeps its existing rolling credential boundary.
        compaction_filter = _CompactionNoticeFilter()
        quoted_marker_filter = QuotedDirectiveFilter()
        steering_filter = _SteeringMarkerFilter()
        stream_redactor = StreamRedactor(_redact)
        switched = SwitchNotice()
        # Last character fed to the redactor this turn, and whether a tool call
        # ran since. Text either side of a tool call is one run to every
        # renderer that joins its chunks -- Slack lays a message's markdown
        # appends end to end with the task card in the plan -- so "around that
        # time." + tool + "No logs" read "time.No logs", and a fence opened right
        # after a file edit landed on the end of the prose line. The first text
        # after the call opens with a paragraph break when neither side already
        # has whitespace there: the native Slack path's ``tool_gap`` rule, which
        # leaves a sentence the model continues with " and ..." alone.
        # ``fed_raw`` and ``released`` are everything fed to the redactor and
        # everything it returned this turn, before any break; while no
        # redaction has changed a byte, the second is a prefix of the first and
        # the rest is what it holds. ``break_after`` is that held text at the
        # join, and the break goes into the output right after it.
        fed_raw = ""
        released = ""
        tool_gap = False
        break_after: str | None = None
        # The run the redactor held when the first tool call after some text
        # came: the END of that text, which comes out only with the first text
        # after the call. ``release`` splits it off so a renderer can put it
        # back before the call (``OutputEvent.continues_segment``). ``None``
        # when nothing is pending.
        segment_tail: str | None = None
        # The part of ``segment_tail`` already released while the rest is held.
        tail_released = ""
        # How much raw text had been fed when ``segment_tail`` was taken: a
        # second call before any MORE text keeps the run the first one saw.
        tail_fed_at = 0
        # ``RefusalHopText``'s state on ``accumulated``: where the text since the last call starts.
        refused_start = 0
        refusal_kept = ""
        pending_steer_events = 0
        unmatched_marker_events = 0
        # The last compaction status this turn was ``started``, and its notice
        # went out: the end that follows it is the same compaction.
        compaction_started = False
        # Monotonic start of this turn, compared with the provider's stamp of
        # its last steer write (``last_steer_monotonic``, 0.0 when the provider
        # has none) to tell whether a steer entered THIS turn.
        turn_started = time.monotonic()
        # A steer entered this turn: a consumption echo (typed event or inline
        # marker) was seen, or the provider stamped a steer write after the
        # turn began (codex echoes consumption only at the terminal, so the
        # stamp is the only early evidence there). Any text after that may be
        # the model's answer to the person who steered — including text after
        # a quiet end the model reached once it had read the steer — so the
        # post-terminal text drop below is off for the rest of the turn: a
        # stray bubble is recoverable, a dropped answer is not. The driver's
        # own deny notices are steers too and lift it the same way; it cannot
        # tell them apart on the wire, and an unattributable steer is treated
        # as a person's.
        steered_this_turn = False
        # Model text seen AFTER a terminal directive applied: a turn-end
        # contract violation. Counted and dropped — never rendered, never
        # accumulated — then reported once at turn end. Counts only, by
        # contract: no text in the log line.
        text_after_terminal = 0
        # The turn's first text, held while it could still be the backend's
        # alternation placeholder (``alternation_echo``): the model repeats it at
        # the start of a turn after one that ended on a tool result. It is
        # dropped when it is that text and released when it stops matching.
        echo_held = ""
        # The turn's session-directive bookkeeping (forgery gate, sub-agent
        # isolation, single-consume). Only built when a directive consumer is
        # injected, so a consumer-less turn does no extra work.
        directives = (
            DirectiveTracker(self.directive_consumer)
            if self.directive_consumer is not None
            else None
        )
        # A worker-tool call the harness never delivered, judged per turn.
        undelivered_watch = None
        if self.undelivered_watch_key:
            from kiro_crew.undelivered_call_watch import UndeliveredCallWatch

            undelivered_watch = UndeliveredCallWatch(self.undelivered_watch_key, self.provider)
        # Purpose text from each tool_call, keyed by its tool_call_id, so a
        # permission request can be paired with the purpose of the tool IT asks
        # about. A permission payload may carry the title but no purpose, and the
        # two events are not necessarily adjacent, so a renderer remembering "the
        # last purpose" can pair one tool's name with another's purpose. Turn-local
        # and bounded by the turn's tool-call count.
        tool_purposes: dict[str, str] = {}
        # Each call's card title and the identity it was derived with, keyed by
        # its tool_call_id, on a backend that sends a call's real title in a
        # later ``tool_call_update`` (claude names a call "Read" or "Terminal"
        # before its input has streamed). Turn-local, like ``tool_purposes``.
        refines_titles = capabilities_of(self.provider).refines_tool_call_titles
        card_titles: dict[str, tuple[str, str, str, str]] = {}

        def place_tool_break(safe: str) -> str:
            """Put the pending tool-call break into redacted output.

            The break is never fed to the redactor: a newline between the two
            halves of a key split by the call would end the credential run, so
            each half would pass the scan alone and the renderer would show both.
            The redactor sees the raw text joined, and the break goes into what
            it emits, at the end of the raw text it was holding at the call. It
            waits while the redactor emits nothing. When the first output does
            not start with that text verbatim, a redaction reached across the
            join (or the redactor released only part of it) and the break is
            dropped: an inserted break never splits what was scanned as one.
            """
            nonlocal break_after, released
            released += safe
            if break_after is None or not safe:
                return safe
            at = len(break_after)
            if safe.startswith(break_after):
                safe = safe[:at] + "\n\n" + safe[at:]
            break_after = None
            return safe

        async def emit_text(text: str, *, joined: bool = False) -> None:
            nonlocal accumulated, fed_raw, tool_gap, break_after
            if not joined and not notices_only:
                text = switched.join(text)
            if not text:
                return
            if tool_gap:
                tool_gap = False
                tail = fed_raw[-1:]
                if (
                    tail
                    and not tail.isspace()
                    and not text[0].isspace()
                    and fed_raw.startswith(released)
                ):
                    # A turn whose output an earlier redaction already changed
                    # gives no held text to anchor on, so it gets no break.
                    break_after = fed_raw[len(released) :]
            fed_raw += text
            safe = place_tool_break(stream_redactor.feed(text))
            await release(safe)

        async def flush_redactor() -> None:
            await release(place_tool_break(stream_redactor.flush()), final=True)

        async def release(safe: str, *, final: bool = False) -> None:
            """Hand redacted output to the renderer, ending the pre-call text first.

            While ``segment_tail`` is pending, the first output opens with the
            run the redactor held when the tool call came. That run is the end
            of the text BEFORE the call, so it goes out on its own as a
            ``continues_segment`` chunk and the rest follows as ordinary text.
            Joined, the two chunks are exactly the output, so a renderer that
            lays text end to end sees no change. When the output does not open
            with the run verbatim (a redaction reached across the join), the
            continuation is empty and everything goes to the text after the
            call. A release that is only a prefix of the run is kept back until
            the rest comes, so the run is handed over whole. ``final`` closes a
            pending tail even when nothing is left.
            """
            nonlocal accumulated, segment_tail, tail_released, refused_start, refusal_kept
            if refusal_kept and safe.strip():
                refusal_kept = ""  # a model answered after the hop
            if segment_tail is not None and (safe or final):
                if safe.startswith(segment_tail):
                    cut = len(segment_tail)
                elif segment_tail.startswith(safe) and not final:
                    # Only part of the run came out: it is still the earlier
                    # text's, and so is what stays held. Wait for the rest; the
                    # rescue's view of the turn still includes what came out.
                    tail_released += safe
                    segment_tail = segment_tail[len(safe) :]
                    self.partial_text = accumulated + tail_released
                    return
                else:
                    cut = 0
                head = tail_released + safe[:cut]
                safe = safe[cut:]
                segment_tail, tail_released = None, ""
                accumulated += head
                refused_start = len(accumulated)
                self.partial_text = accumulated
                await self.renderer.dispatch(
                    OutputEvent(
                        kind=TEXT_CHUNK,
                        text=head,
                        continues_segment=True,
                        control_notice=notices_only,
                    )
                )
            if safe:
                accumulated += safe
                self.partial_text = accumulated
                await self.renderer.dispatch(
                    OutputEvent(kind=TEXT_CHUNK, text=safe, control_notice=notices_only)
                )

        async def settle_echo_hold() -> None:
            """End the placeholder hold: drop the whole placeholder, emit anything else.

            Called where the held segment ends: a tool call, a steer boundary,
            the turn's end.
            """
            nonlocal echo_held
            held, echo_held = echo_held, ""
            if not is_echo(held):
                # A placeholder and the start of another that never ended: the
                # start is the text.
                cut = echo_prefix_len(held)
                await emit_text(held[cut:].lstrip() if cut else held)
            await emit_text(switched.release(), joined=True)

        def steer_entered_turn() -> bool:
            try:
                stamp = float(getattr(self.provider, "last_steer_monotonic", 0.0) or 0.0)
            except (TypeError, ValueError):
                return False
            return stamp > turn_started

        async def end_pre_steer_text() -> None:
            """End the text before a steer boundary, ahead of its STEER_CONSUMED.

            Flushing an unterminated credential tail directly would emit its
            pre-steer half; join-based renderers could then concatenate the
            post-steer half back into the full secret. Feeding and emitting a
            newline first terminates that run (and keeps a separator where an
            inline marker was removed), while the explicit flush keeps every
            pre-steer byte ahead of the structured renderer boundary. With no
            text yet there is nothing to end, and the turn's first text keeps
            its placeholder hold.
            """
            await settle_echo_hold()
            if fed_raw:
                await emit_text("\n")
                await flush_redactor()

        async def drain_filters() -> None:
            """Release what the compaction, quoted-marker and steering filters hold, in order."""
            pending = quoted_marker_filter.feed(compaction_filter.flush())
            pending += quoted_marker_filter.flush()
            if pending:
                await dispatch_frames(steering_filter.feed(pending))
            await dispatch_frames(steering_filter.flush())

        async def take_back_refused() -> None:
            """Cut the refused text since the last tool call, here and on the renderer.

            What the filters and the redactor hold is released first, ended as at a
            steer boundary, so none of the run comes out later in front of the answer.
            """
            nonlocal accumulated, refusal_kept
            await drain_filters()
            await settle_echo_hold()
            if stream_redactor.held or segment_tail is not None:
                await emit_text("\n")
                await flush_redactor()
            run = accumulated[refused_start:]
            if not run.strip():
                return
            # Its leading whitespace (the tool-call break) stays.
            cut = refused_start + len(run) - len(run.lstrip())
            refused = accumulated[cut:]
            refusal_kept = refused
            switched.taken_back(refused)
            accumulated = accumulated[:cut]
            self.partial_text = accumulated
            await self.renderer.dispatch(OutputEvent(kind=REFUSAL_HOP, text=refused))

        async def dispatch_frames(frames: list[tuple[str, str]]) -> None:
            nonlocal pending_steer_events, unmatched_marker_events
            nonlocal steered_this_turn, text_after_terminal, echo_held
            for frame_kind, payload in frames:
                if frame_kind == "text":
                    if self.terminal_directive_applied and not steered_this_turn:
                        if steer_entered_turn():
                            steered_this_turn = True
                        else:
                            # The turn already ended on an applied terminal
                            # directive (the consumer's structured answer,
                            # never the prose): the quiet end is the reply, so
                            # text after it is a contract violation and not an
                            # answer — today the model echoing the backend's
                            # request-side alternation filler after a
                            # tool-result tail. Counted, never rendered.
                            text_after_terminal += 1
                            continue
                    if not fed_raw:
                        held = echo_held + payload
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
                        payload = held[cut:].lstrip() if cut else held
                        if cut and payload and could_be_echo(payload):
                            # The placeholder, then the start of another one: held
                            # until it ends or stops matching.
                            echo_held = held
                            continue
                        echo_held = ""
                    await emit_text(payload)
                    continue
                # An inline steer marker is a consumption echo: a steer is in
                # this turn, so the text that follows it is kept.
                steered_this_turn = True
                await end_pre_steer_text()
                if pending_steer_events:
                    # The typed event came first and already sent the boundary.
                    pending_steer_events -= 1
                    continue
                unmatched_marker_events += 1
                await self.renderer.dispatch(
                    OutputEvent(kind=STEER_CONSUMED, text=_redact(payload))
                )

        await self.renderer.on_turn_start()
        # Before the monitor claim check, which must reach the stream with no
        # await between them. So the hook means "a message arrived": a wake the
        # check refuses, or a turn the closing gate refuses, has still fired it.
        hooks = await ChannelTurnHooks.prepare(
            self.provider,
            await spec_agent(self.provider, self.hook_agent),
            self.script_hooks or ScriptHookTurn(self.audit_session_key, message, store_hooks=False),
            admits_tools=not self.deny_all_tools,
        )
        if self.is_new_session:
            await self._notice_held_settings(hooks.spec.lost)
        message = await with_hook_context(
            message, await hooks.prompt_context(is_new=self.is_new_session)
        )
        if self.monitor_completion is not None:
            if not await self.monitor_completion.authorize():
                return accumulated
        # The closing gate remains yield-free with stream registration. Monitor
        # acceptance below is synchronous, so it cannot reopen that race.
        if (cancelled := getattr(self.script_hooks, "cancelled", None)) is not None and cancelled():
            # A Stop during the hook has no provider turn to cancel yet. Settle
            # it like a user-cancelled terminal, without registering a prompt.
            self.last_stop_reason = STOP_REASON_CANCELLED
            self.completion_observed = True
            await self.renderer.dispatch(OutputEvent(kind=DONE, stop_reason=STOP_REASON_CANCELLED))
            return accumulated
        if self.closing_gate is not None:
            self.closing_gate()
        if self.monitor_completion is not None:
            self.monitor_completion.mark_accepted()
        gated = {} if self.prompt_gate is None else {"prompt_gate": self.prompt_gate}
        # ``drop_echo`` drops a continuation's opening placeholder; the first prompt's is held in
        # ``dispatch_frames``, after ``text_after_terminal`` counts text past a terminal directive.
        opened = 0

        def open_prompt(prompt: str) -> Any:
            nonlocal opened
            opened += 1
            stream = self.provider.stream(text_only_except(prompt, self.staged_paths), **gated)
            return stream if opened == 1 else drop_echo(stream)

        async for event in retry_refused_model(
            lambda prompt: continue_timed_out_calls(open_prompt, prompt, late=self.cards),
            self.provider,
            message,
            session_key=self.audit_session_key,
            switched=switched,
            stopped=self.stopped,
            gate=getattr(self.closing_gate, "again", self.closing_gate),
        ):
            if self.event_tap is not None:
                try:
                    self.event_tap(event)
                except Exception:
                    logger.debug("driver: event tap failed; the turn goes on", exc_info=True)
            kind = event.kind
            if kind == EVENT_TEXT_CHUNK:
                # Compared against True: an event type without the flag, or a
                # stand-in that auto-creates it, is the model's text.
                if event.text and getattr(event, "control_notice", False) is not True:
                    notices_only = False
                filtered = quoted_marker_filter.feed(compaction_filter.feed(event.text or ""))
                if filtered:
                    await dispatch_frames(steering_filter.feed(filtered))
            elif kind == EVENT_THINKING_CHUNK:
                productive = True
                await self.renderer.dispatch(OutputEvent(kind=THINKING, text=_redact(event.text)))
            elif kind == EVENT_STEER_CONSUMED:
                steered_this_turn = True
                # kiro-cli emits both a typed lifecycle event and an inline
                # marker, in either order; KAS sends the typed event where the
                # steer enters the turn and the model's marker (if any) only
                # after the text that answers it. Whichever comes first sends
                # the one structured boundary, there, so renderers can mark
                # where the new message landed and never get two rotations.
                if unmatched_marker_events:
                    unmatched_marker_events -= 1
                else:
                    pending_steer_events += 1
                    # The steer ends the line the quoted-marker filter holds, as
                    # a tool call does, so that text stays ahead of the boundary.
                    held_line = quoted_marker_filter.flush()
                    if held_line:
                        await dispatch_frames(steering_filter.feed(held_line))
                    await end_pre_steer_text()
                    await self.renderer.dispatch(OutputEvent(kind=STEER_CONSUMED))
            elif kind == EVENT_TOOL_CALL:
                productive = True
                if undelivered_watch is not None:
                    undelivered_watch.on_call(event)
                # Native handle_message treats every EVENT_TOOL_CALL uniformly
                # (complete previous task + start new), regardless of tool_final;
                # emit a single tool_call event so the renderer matches it.
                _purpose = _redact(getattr(event, "tool_purpose", ""))
                if event.tool_call_id and _purpose:
                    tool_purposes[str(event.tool_call_id)] = _purpose
                # The channel's task label is the same argument-derived title
                # the dashboard row shows (tool_call_title mirrors
                # website/src/utils/toolCallTitle.ts): `List files in src`
                # rather than the literal command, `Session send: <target>`
                # rather than `@server/tool`. When nothing better can be said
                # it is the raw command cut to ~80 chars; the approval prompt
                # below still carries the verbatim ``tool_input``.
                #
                # Derived from ``tool_input`` ONLY — the transport-redacted
                # string — never from ``raw_tool_params``: the derivation cuts
                # and whitespace-collapses argument text, and a credential cut
                # that way escapes the redactors that run on the finished
                # title, so unredacted input would leak key-body bytes into a
                # persisted channel status.
                _tool_kind = getattr(event, "tool_kind", "") or ""
                _tool_name = getattr(event, "tool_name", "") or ""
                _mcp_server = getattr(event, "mcp_server_name", "") or ""
                _title, _raw_title = _card_title(event, _tool_kind, _tool_name, _mcp_server)
                # The call ends the line the quoted-marker filter holds, so that
                # text stays ahead of the card like the rest of the text before it.
                held_line = quoted_marker_filter.flush()
                if held_line:
                    await dispatch_frames(steering_filter.feed(held_line))
                await settle_echo_hold()
                tool_gap = True
                if segment_tail is not None and len(fed_raw) != tail_fed_at:
                    # Text came since the pending run without ending it (it
                    # joined the run, so nothing was released). The run cannot
                    # be told apart from that text now, so the earlier call's
                    # text ends as it stands and what is held now is this
                    # call's.
                    await release("", final=True)
                if segment_tail is None and stream_redactor.held:
                    segment_tail = stream_redactor.held
                    tail_fed_at = len(fed_raw)
                if segment_tail is None:
                    refused_start = len(accumulated)
                if refines_titles and event.tool_call_id:
                    card_titles[str(event.tool_call_id)] = (
                        _title,
                        _tool_kind,
                        _tool_name,
                        _mcp_server,
                    )
                await self.renderer.dispatch(
                    OutputEvent(
                        kind=TOOL_CALL,
                        tool_call_id=event.tool_call_id,
                        title=_title,
                        # Programmatic identity travels beside the display title
                        # so a renderer's behaviour rules (Slack's `wait` stream
                        # rollover) key on the tool, not on derived copy.
                        tool_name=_tool_name,
                        tool_kind=getattr(event, "tool_kind", ""),
                        tool_purpose=_purpose,
                        text_held=segment_tail is not None,
                        # The whole command behind a raw-fallback title, which
                        # the title cuts to a line; a renderer that rewrites
                        # the label for its audience starts from all of it.
                        raw_title=_raw_title,
                    )
                )
                # Forgery gate: the directive-tool name is recorded ONLY from
                # the trusted ``_meta.kiro`` identity (``DirectiveTracker``).
                if directives is not None:
                    directives.record_tool_call(event)
                await hooks.on_tool_call(event)
            elif kind == EVENT_TOOL_CALL_UPDATE:
                if directives is not None:
                    directives.record_tool_call_update(event)
                # The call's real title, for the card its tool_call opened: the
                # same derivation as that call's, from the update's redacted
                # ``tool_input`` (never ``raw_tool_params``), with the call's
                # identity and, when the update names none, its kind. Only on a
                # backend whose capabilities say its updates refine titles:
                # kiro-cli's closing update names a failed call with the bare
                # tool name, which would replace a better title.
                card = card_titles.get(str(event.tool_call_id or ""))
                if card is not None:
                    shown, call_kind, tool_name, mcp_server = card
                    _kind = getattr(event, "tool_kind", "") or call_kind
                    _title, _raw_title = _card_title(event, _kind, tool_name, mcp_server)
                    if _title and _title != shown:
                        card_titles[str(event.tool_call_id)] = (_title, *card[1:])
                        await self.renderer.dispatch(
                            OutputEvent(
                                kind=TOOL_TITLE,
                                tool_call_id=event.tool_call_id,
                                title=_title,
                                raw_title=_raw_title,
                            )
                        )
            elif kind == EVENT_SUBAGENT_ACTIVITY:
                # Native sub-agent lifecycle marker. Its only role in this
                # driver is the isolation gate: remember which tool_call_ids
                # belong to a child session so their directives are refused.
                if directives is not None:
                    directives.on_subagent_activity(event)
                # A native sub-agent's finished call: its PostToolUse, as for the turn's own.
                await hooks.on_child_result(event)
            elif kind == EVENT_TOOL_RESULT:
                if undelivered_watch is not None:
                    await undelivered_watch.on_result(event)
                # Session directive: a stateless session-bound tool returns a
                # marker instead of resolving its own session identity; the
                # caller-injected consumer applies it against the caller's own
                # session. Gated on the identity recorded at the call — a
                # forged marker under any other tool resolves no entry and is
                # ignored. Without a consumer this event stays inert,
                # preserving the pre-consumer behavior exactly.
                if directives is not None:
                    await directives.on_tool_result(event)
                    if directives.terminal_applied:
                        self.terminal_directive_applied = True
                # Forward a TERMINAL outcome to the renderer so a per-call card
                # is finalized honestly ("failed" / "cancelled" / "refused"
                # instead of the blanket "complete" the next tool_call/on_done
                # would otherwise stamp). Non-terminal updates (a streaming
                # rawOutput chunk, ``status="in_progress"``) are skipped: only a
                # status in ``TERMINAL_TOOL_STATUSES`` is an outcome. A renderer
                # that does not override ``on_tool_result`` ignores it, so this
                # is additive to every channel.
                _tool_status = getattr(event, "tool_status", "") or ""
                if event.tool_call_id and _tool_status in TERMINAL_TOOL_STATUSES:
                    await self.renderer.dispatch(
                        OutputEvent(
                            kind=TOOL_RESULT,
                            tool_call_id=event.tool_call_id,
                            tool_status=_tool_status,
                        )
                    )
                await hooks.on_tool_result(event)
            elif kind == EVENT_AGENT_SWITCHED:
                self._end_sender_grants("agent_switched")  # sender grants named the old agent
                follow_agent_switch(self.tool_gate, self.provider, event)
            elif kind == EVENT_PERMISSION_REQUEST:
                # Untrusted sender: no tool runs, full stop. This precedes even
                # the PreToolUse gate's auto_approve branch and the
                # trust/YOLO predicates, all of which approve and `continue`, so
                # setting the approval mode to `interactive` without a decider is
                # NOT sufficient on its own: the hook layer can still say
                # auto_approve, and a session carrying Trust still short-circuits.
                # A channel that admits senders other than its operator needs one
                # switch that means "deny every tool", and this is it.
                if self.deny_all_tools:
                    # Audit FIRST, then steer, then reject: the steer and the
                    # reject both await the ACP pipe, and a backend that stops
                    # reading stdin cancels this coroutine at the turn deadline
                    # -- an SEL row sequenced after them never runs.
                    sel().log_api_access(
                        caller="turn_driver",
                        operation="tool_permission",
                        outcome="denied",
                        source="messaging",
                        resources=(
                            f"request_id={event.request_id} "
                            f"mode={self.approval_mode} reason=untrusted_sender"
                        ),
                    )
                    # The SURFACE refuses every tool for this sender; nothing
                    # about the call was judged, so no remediation is offered.
                    _why = (
                        "this channel denies every tool call for a sender other "
                        "than its operator; no tool runs on this turn"
                    )
                    reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_SURFACE_POLICY)
                    await self._steer_host_deny(
                        event,
                        _why,
                        cause=DENY_CAUSE_SURFACE_POLICY,
                        audited=True,
                        reason_sent=bool(reject_kwargs),
                    )
                    await self.provider.reject_tool(event.request_id, **reject_kwargs)
                    continue
                # PreToolUse security gate — sensitive-path keystone +
                # governance ceiling + deny-list. Runs FIRST, before the
                # auto/trust/YOLO ladder, so a hard DENY can never be
                # overridden by auto-approve, per-session Trust, or YOLO
                # (mirrors native handle_message's hooks.on_tool_call gate).
                _gate = ""
                if self.tool_gate is not None:
                    # Off the loop: the gate is ``hooks.on_tool_call``, whose path
                    # tier waits on the resolver child (see
                    # ``executors.run_in_tool_gate_pool``), on the dedicated
                    # ``mc-toolgate`` pool. Same verdict, and the gate's
                    # ``last_deny_reason`` is read only after it returns. A call
                    # no gate worker ran answers ``_GATE_UNJUDGED``: refused.
                    _asks = self.approval_mode == APPROVAL_INTERACTIVE and self.decider is not None
                    with approver_present(_asks):  # only the buttons below can answer
                        _gate = await run_in_tool_gate_pool(
                            self.tool_gate, event, on_queue_timeout=_gate_unjudged
                        )
                    if _gate in ("deny", _GATE_UNJUDGED):
                        _audit_reason = (
                            "reason=gate_unjudged"
                            if _gate == _GATE_UNJUDGED
                            else "reason=hook_deny"
                        )
                        # The gate rule that refused, as the other surfaces'
                        # rows record it (``build_tool_gate``'s ``last_deny_rule``).
                        _rule = getattr(self.tool_gate, "last_deny_rule", "")
                        if _gate == "deny" and _rule:
                            _audit_reason += f" rule_id={_rule}"
                        sel().log_api_access(
                            caller="turn_driver",
                            operation="tool_permission",
                            outcome="denied",
                            source="messaging",
                            resources=(
                                f"request_id={event.request_id} "
                                f"mode={self.approval_mode} {_audit_reason}"
                            ),
                        )
                        # The gate judged the call itself: a policy verdict.
                        # A gate built by ``dispatch.build_tool_gate`` leaves
                        # the hook's reason on itself (``last_deny_reason``); a
                        # plain callable has none, and the notice then names
                        # the gate rather than inventing a rule.
                        if _gate == _GATE_UNJUDGED:
                            _deny_reason = TOOL_GATE_BUSY_REASON
                        else:
                            _deny_reason = (
                                getattr(self.tool_gate, "last_deny_reason", "")
                                or "blocked by the PreToolUse security gate"
                            )
                        reject_kwargs = host_reject_kwargs(event, _deny_reason)
                        await self._steer_host_deny(
                            event,
                            _deny_reason,
                            cause=DENY_CAUSE_POLICY,
                            audited=True,
                            reason_sent=bool(reject_kwargs),
                        )
                        await self.provider.reject_tool(event.request_id, **reject_kwargs)
                        continue
                # PreToolUse script hooks: the Hooks page's on every backend, with
                # the agent spec's own where Crew runs them
                # (:mod:`kiro_crew.messaging.tool_hooks`). After the gate's deny
                # and before every approval, so a deny hook outranks the gate's
                # auto-approve, the spawn hook, Trust and YOLO alike.
                _hook_refusal = await hooks.pre_tool_refusal(event)
                if _hook_refusal is not None:
                    sel().log_api_access(
                        caller="turn_driver",
                        operation="tool_permission",
                        outcome="denied",
                        source="messaging",
                        resources=(
                            f"request_id={event.request_id} "
                            f"mode={self.approval_mode} reason=pre_tool_hook"
                        ),
                    )
                    reject_kwargs = host_reject_kwargs(event, _hook_refusal)
                    await self._steer_host_deny(
                        event,
                        _hook_refusal,
                        cause=DENY_CAUSE_POLICY,
                        audited=True,
                        reason_sent=bool(reject_kwargs),
                    )
                    await self.provider.reject_tool(event.request_id, **reject_kwargs)
                    continue
                from kiro_crew.messaging.person_holds import auto_reason, holds_on

                # A held Bot limit (``mate_held_rules``), or a call no rule may approve
                # (``person_ask``): a person or a mode answers it (``person_holds``);
                # with neither ``_approve`` refuses it.
                _held = await holds_on(self, event)
                if not self._soft_confirm_asks():
                    from kiro_crew.security import soft_confirm

                    await soft_confirm.audit_unattended(
                        event,
                        session_key=self.audit_session_key,
                        agent=self.audit_agent,
                        surface="channel",
                    )
                if _gate == "auto_approve" and not _held:
                    # The gate's hook granted this by NAME (the
                    # `auto_approve_tools` globs, or the read-only
                    # allowlist). Honour it only while each program name in
                    # the command still resolves to the program it appears
                    # to name; a shadowed, agent-tree or unidentified
                    # resolution DOWNGRADES to the ladder below (spawn
                    # hook, session trust, interactive buttons,
                    # deny-by-default), never a hard block. The check is
                    # awaited HERE, at the one honour point shared by every
                    # channel's gate, because each channel's `_tool_gate`
                    # is synchronous and loop-bound and must not do the
                    # check's filesystem work.
                    _ng_refusal = await name_grant.refusal_for_event(event)
                    if _ng_refusal is None:
                        late_cards.note_approved(self, event)
                        approval_sent = await self.provider.approve_tool(event.request_id)
                        sel().log_api_access(
                            caller="turn_driver",
                            operation="tool_permission",
                            outcome=(
                                "auto_approved"
                                if approval_sent is not False
                                else OUTCOME_REJECTED_TRANSPORT_FLOOR
                            ),
                            source="messaging",
                            resources=(
                                f"request_id={event.request_id} "
                                f"mode={self.approval_mode} reason=hook"
                            ),
                        )
                        continue
                    # Once per session for a platform-scope refusal; the
                    # audit row below is still written for every call.
                    if name_grant.should_log_decline(self.audit_session_key, _ng_refusal):
                        logger.warning(
                            "declining a hook auto-approve: %s; the request "
                            "falls through to the channel's normal approval "
                            "ladder",
                            _ng_refusal.log_text,
                        )
                    # The decline row uses the shared cross-surface writer
                    # (log_tool_invocation) rather than this ladder's
                    # log_api_access rows, so every surface's decline has
                    # ONE shape and the disclosure rule (constant log_text
                    # + code, redacted title, never the detail) lives in
                    # one place.
                    name_grant.log_decline(
                        # Empty source: SEL infers the real transport
                        # (discord/telegram/...) from the session key's
                        # namespace prefix. The driver is channel-neutral,
                        # so naming a surface here would misattribute all
                        # four transports to one made-up value.
                        source="",
                        # The caller-injected audit identity: the driver
                        # itself is channel-neutral, but the one security
                        # decision it makes must be attributable to a
                        # session and agent.
                        session_key=self.audit_session_key,
                        agent=self.audit_agent,
                        event=event,
                        refusal=_ng_refusal,
                        tier="hook_auto_approve",
                        metadata={"mode": self.approval_mode},
                        sel_factory=sel,
                    )
                # Early auto-approve paths take precedence over the interactive
                # ladder, mirroring native handle_message: approve immediately,
                # no buttons, no decider wait.
                #  - hook: auto_approve_subagent_spawn -> spawn_run
                #  - per-session Trust / global YOLO (injected predicate)
                _auto_reason = auto_reason(self, event, _held)
                if _auto_reason:
                    late_cards.note_approved(self, event)
                    approval_sent = await self.provider.approve_tool(event.request_id)
                    sel().log_api_access(
                        caller="turn_driver",
                        operation="tool_permission",
                        outcome=(
                            "auto_approved"
                            if approval_sent is not False
                            else OUTCOME_REJECTED_TRANSPORT_FLOOR
                        ),
                        source="messaging",
                        resources=(
                            f"request_id={event.request_id} "
                            f"mode={self.approval_mode} reason={_auto_reason}"
                        ),
                    )
                    continue
                # The call_id's own purpose: the prompt names what it asks about.
                _purpose = tool_purposes.get(str(getattr(event, "tool_call_id", "") or ""), "")
                try:
                    answer = await late_cards.answer(self, event, held=_held, purpose=_purpose)
                except ApprovalDeferred:
                    await late_cards.decline_for_now(self, event)
                    continue
                if answer:
                    late_cards.note_approved(self, event)
                    approval_sent = await self.provider.approve_tool(event.request_id)
                    permission_outcome = (
                        ("auto_approved" if answer.mode else "approved")
                        if approval_sent is not False
                        else OUTCOME_REJECTED_TRANSPORT_FLOOR
                    )
                else:
                    permission_outcome = "denied"
                    # Steer FIRST, reject SECOND: while the permission request
                    # is unanswered the turn is provably in flight, so a
                    # host-caused denial (an expired prompt) can be explained
                    # to the model in-band instead of arriving as "User denied".
                    reject_kwargs = await self._steer_deny_cause(event, answer.cause)
                    await self.provider.reject_tool(event.request_id, **reject_kwargs)
                sel().log_api_access(
                    caller="turn_driver",
                    operation="tool_permission",
                    outcome=permission_outcome,
                    source="messaging",
                    resources=f"request_id={event.request_id} mode={self.approval_mode}"
                    + (f" reason={answer.mode}" if answer.mode else ""),
                )
            elif kind == EVENT_MODEL_FALLBACK:
                notice = event.model_fallback
                if notice is not None and not notice.promoted and notice.cause == "refused":
                    await take_back_refused()
            elif kind == EVENT_COMPACTION_STATUS:
                # Before the dispatch, so a renderer that raises cannot lose it.
                if event.text == "completed":
                    self.compaction_completed = True
                # One COMPACTION per compaction: a backend reports a start and
                # then its end, and Telegram and Discord post a notice for each
                # COMPACTION. An end with no start before it keeps its notice.
                same_compaction = compaction_started and event.text in ("completed", "failed")
                compaction_started = event.text == "started"
                if not same_compaction:
                    await self.renderer.dispatch(
                        OutputEvent(kind=COMPACTION, context_usage_pct=event.context_usage_pct)
                    )
            elif kind == EVENT_COMPLETE:
                # Exposed for the dispatcher's post-turn bookkeeping: a
                # COMPACTION_FAILED terminal is synthetic (the backend never
                # sent end_turn) and needs a session reset the driver cannot
                # perform itself (it holds no session key).
                self.last_stop_reason = event.stop_reason or ""
                self.completion_observed = True
                self.completion_usage = getattr(event, "usage", None)
                if self.monitor_completion is not None and is_monitor_completion_evidence(
                    event.stop_reason,
                    synthetic=event.synthetic_completion,
                ):
                    try:
                        await self.monitor_completion.complete(
                            disposition_for_stop_reason(event.stop_reason),
                            event.usage,
                        )
                    except Exception:
                        logger.warning(
                            "monitor turn completion callback failed",
                            exc_info=True,
                        )
                await drain_filters()
                await settle_echo_hold()
                await flush_redactor()
                if refusal_kept and event.stop_reason == STOP_REASON_REFUSAL:
                    # Nothing answered the hop: the refused text is the reply.
                    accumulated += refusal_kept
                    self.partial_text = accumulated
                    await self.renderer.dispatch(OutputEvent(kind=REFUSAL_KEPT, text=refusal_kept))
                    refusal_kept = ""
                # After the flushes: ``accumulated`` is final only now, and the
                # verdict must read the same text the renderer was handed. A
                # turn that ended on a terminal directive AND closed cleanly
                # owes no verdict: the quiet end IS the reply. A refusal or an
                # ``error:``-family terminal after the directive is a fault the
                # user still has to hear about, so those keep their notice.
                self.empty_turn_notice = (
                    ""
                    if self.terminal_directive_applied
                    and not _is_fault_terminal(event.stop_reason or "")
                    else empty_turn_notice(
                        accumulated,
                        completed=True,
                        stop_reason=event.stop_reason or "",
                        productive=productive,
                    )
                )
                if (event.stop_reason or "") in UNFINISHED_STOP_REASONS:
                    # A turn the backend never finished: whatever streamed is a
                    # partial answer, not the reply. The notice goes out as the
                    # turn's last text, so every renderer shows it after the
                    # partial text (or alone) the same way, and the textless
                    # verdict above is not owed on top of it.
                    self.unfinished_turn = True
                    self.empty_turn_notice = ""
                    separator = "\n\n" if accumulated.strip() else ""
                    await self.renderer.dispatch(
                        OutputEvent(kind=TEXT_CHUNK, text=separator + UNFINISHED_TURN_NOTICE)
                    )
                elif (event.stop_reason or "") == STOP_REASON_MAX_TURN_REQUESTS:
                    # The backend cut the turn at its request cap: the same
                    # shape as above, with the continue remedy, since the
                    # session is fine and the steps before the cap ran. The
                    # sentence is part of the returned text too, so the
                    # transcript records it and an undelivered one is judged.
                    self.empty_turn_notice = ""
                    separator = "\n\n" if accumulated.strip() else ""
                    await self.renderer.dispatch(
                        OutputEvent(kind=TEXT_CHUNK, text=separator + STEP_LIMIT_TURN_NOTICE)
                    )
                    accumulated += separator + STEP_LIMIT_TURN_NOTICE
                elif (
                    event.stop_reason == STOP_REASON_CANCELLED
                    and self.gateway_exiting is not None
                    and self.gateway_exiting()
                    and not (self.stopped is not None and self.stopped())
                ):
                    # Same shape as the cap: no person stopped it, so the reader is told.
                    separator = "\n\n" if accumulated.strip() else ""
                    await self.renderer.dispatch(
                        OutputEvent(kind=TEXT_CHUNK, text=separator + GATEWAY_EXIT_TURN_NOTICE)
                    )
                    accumulated += separator + GATEWAY_EXIT_TURN_NOTICE
                elif _is_error_terminal(event.stop_reason or "") and accumulated.strip():
                    # An ``error:`` terminal after text: what streamed is the start
                    # of an answer the turn never finished, and the textless verdict
                    # above is owed only when nothing streamed. It is the textless
                    # verdict of a turn that did work, so it never says resend.
                    # The renderer may word it for its users; the returned text
                    # keeps the driver's sentence, as the textless verdict does.
                    self.empty_turn_notice = ""
                    notice = empty_turn_notice(
                        "", completed=True, stop_reason=event.stop_reason or "", productive=True
                    )
                    await self.renderer.dispatch(
                        OutputEvent(
                            kind=TEXT_CHUNK, text="\n\n" + self.renderer.localize_notice(notice)
                        )
                    )
                    accumulated += "\n\n" + notice
                await self.renderer.dispatch(
                    OutputEvent(
                        kind=DONE, stop_reason=event.stop_reason, notice=self.empty_turn_notice
                    )
                )
        if text_after_terminal:
            # Turn-end contract: a terminal directive is the LAST thing in its
            # turn. Text after it is the model's violation, not the driver's —
            # the turn still ends quietly. Reported once; counts only.
            logger.warning(
                "Turn-end contract violation on a channel turn: %d text frame(s) "
                "after the terminal directive applied.",
                text_after_terminal,
            )
        if not self.completion_observed:
            # The stream ended without a terminal. The text is not final yet: the
            # compaction, quoted-marker and steering filters and the stream
            # redactor each hold back a tail (the redactor withholds a whole
            # trailing letter run, so a last chunk of "Done" is still in its
            # buffer), and only the terminal branch above flushed them. Flush them
            # in the same order here, or the verdict below reads a buffer and tells
            # the user the turn ended without a reply while the reply sits unflushed --
            # and the dispatcher, which reads ``accumulated`` for the transcript,
            # files the same wrong story. No DONE is dispatched: the dispatcher's
            # ``finally`` (or its own synthetic DONE) closes the renderer; the
            # verdict is still owed to the transcript.
            await drain_filters()
            await settle_echo_hold()
            await flush_redactor()
            self.empty_turn_notice = empty_turn_notice(
                accumulated, completed=False, stop_reason="", productive=productive
            )
        elif classify_stop_reason(self.last_stop_reason).name == STOP_CLASS_SUCCEEDED:
            # Only a reply the backend finished: not one the user stopped, one
            # it abandoned, or one that ended on a refusal or an error.
            await hooks.stop(accumulated)
        return accumulated

    async def _notice_held_settings(self, lost: tuple[str, ...]) -> None:
        """Show, once per new session, the folders whose Claude settings this run holds.

        Shown in the thread only, never in the reply the turn returns.
        """
        from kiro_crew.agent_sdk.claude_project_settings_gate import (
            held_settings_notice,
            split_held_settings,
        )

        held, _rest = split_held_settings(list(lost))
        if held:
            notice = _redact(held_settings_notice(held))
            await self.renderer.dispatch(OutputEvent(kind=TEXT_CHUNK, text=f"{notice}\n\n"))

    def _end_sender_grants(self, reason: str) -> None:
        """Drop the grants senders made for their own turns on this session, audited."""
        _lost = session_trust.trusted_senders(self.audit_session_key)
        if session_trust.drop_trusted_senders(self.audit_session_key):
            sel().log_api_access(
                caller="turn_driver",
                operation="sender_trust",
                outcome="allowed",
                source="messaging",
                resources=(
                    f"session={self.audit_session_key} senders={','.join(_lost)} "
                    f"mode=normal reason={reason}"
                ),
            )

    async def _steer_deny_cause(self, event: Any, cause: str) -> dict[str, str]:
        """Explain a host-caused denial to the model before the reject goes out.

        *cause* is the decider's ``last_deny_cause`` (see :data:`ApprovalDecider`).
        Steers :data:`DENY_CAUSE_APPROVAL_TIMEOUT` (prompt expired),
        :data:`DENY_CAUSE_APPROVAL_UNDELIVERABLE` (prompt not delivered) and
        :data:`DENY_CAUSE_BOT_WAKE_NO_ASKER` (``nobody_to_ask``): a
        human's Deny is a real decision the generic tool result already describes
        correctly, and deny-by-default with no decider is a configuration the
        model cannot act on. Best-effort and bounded through
        :func:`kiro_crew.deny_notice.steer_refusal_notice`; a failure there
        never blocks the reject that follows.

        Returns the ``reject_tool`` keyword arguments for that reject, only on a
        request that takes a reason: Crew's own for a host cause, else the one a
        person typed with their Deny (:func:`~kiro_crew.deny_notice.decider_reject_kwargs`).

        Cancellation mid-steer (turn teardown) must still answer the wire: a
        stranded ``session/request_permission`` blocks the subprocess forever and
        wedges every later turn behind it. The reject is scheduled as a strongly
        referenced task and awaited through ``asyncio.shield`` so it is stepped
        while this coroutine unwinds; the denial is then audited exactly as the
        normal path audits it (the re-raise skips the caller's audit row, and a
        rejection that reached the wire but not the SEL trail is a gap in a
        security control), and the cancellation re-raises.
        """
        reason = {
            DENY_CAUSE_APPROVAL_TIMEOUT: (
                "the tool-approval prompt went unanswered until its window closed"
            ),
            DENY_CAUSE_APPROVAL_UNDELIVERABLE: (
                "the tool-approval prompt could not be delivered to the channel"
            ),
            DENY_CAUSE_BOT_WAKE_NO_ASKER: "no message started this turn (a background job did)",
        }.get(cause)
        if reason is None:
            return decider_reject_kwargs(event, self.decider)
        reject_kwargs = host_reject_kwargs(event, reason, cause=cause)
        await self._steer_host_deny(
            event,
            reason,
            cause=cause,
            # The caller audits this outcome after the wire is answered; a
            # cancellation here would skip that row, so the orphan reject
            # writes it.
            audited=False,
            reason_sent=bool(reject_kwargs),
        )
        return reject_kwargs

    async def _steer_host_deny(
        self, event: Any, reason: str, *, cause: str, audited: bool, reason_sent: bool = False
    ) -> None:
        """Tell the model, in-band, that the HOST denied this call -- not the person.

        The one steer spelling for every host deny in this driver, awaited
        immediately BEFORE the site's ``reject_tool``: the deny-every-tool
        switch for an untrusted sender (``DENY_CAUSE_SURFACE_POLICY``), the
        PreToolUse gate's deny (``DENY_CAUSE_POLICY``) and the expired approval
        prompt (``DENY_CAUSE_APPROVAL_TIMEOUT``, via :meth:`_steer_deny_cause`).
        *cause* is REQUIRED because the wrong noun sends the model the wrong way.
        A human's Deny through the decider must NOT reach this: there kiro-cli's
        wording is the truth. ``test_messaging_deny_notice`` walks the file to
        keep both halves honest.

        *reason* may echo agent-authored text (a hook's reason quotes the
        matched path), so it is redacted here; the shared helper redacts the
        title. Best-effort and bounded (:func:`kiro_crew.deny_notice.steer_refusal_notice`):
        a failure there never blocks the reject that follows.

        Cancellation mid-steer (turn teardown) must still answer the wire: a
        stranded ``session/request_permission`` blocks the subprocess forever and
        wedges every later turn behind it. The reject is scheduled as a strongly
        referenced task and awaited through ``asyncio.shield`` so it is stepped
        while this coroutine unwinds, and the cancellation re-raises. *audited*
        is REQUIRED and says whether the caller wrote the decision's SEL row
        BEFORE this await (the deny-all and gate sites do) or writes it after
        the wire (the decider path, whose caller audits both outcomes once the
        request is answered). Only in the second case does the orphan reject
        audit the denial itself -- the re-raise skips that caller's row, and a
        rejection that reached the wire but not the SEL trail is a gap in a
        security control. In the first case it must not: the ledger is
        append-only, and a decision already on it would gain a second row
        nothing reconciles. *reason_sent* is True when the caller's reject carries
        :func:`~kiro_crew.deny_notice.host_reject_kwargs`'s reason.
        """
        cause = told_cause(reason, cause)  # the redactor below drops a HostSaid's
        try:
            await steer_refusal_notice(
                self.provider,
                str(getattr(event, "title", "") or ""),
                _redact(reason),
                cause=cause,
                bound_secs=STEER_NOTICE_BOUND_SECS,
                reason_sent=reason_sent,
            )
        except asyncio.CancelledError:
            sent = host_reject_kwargs(event, reason, cause=cause) if reason_sent else {}
            reject = asyncio.ensure_future(self.provider.reject_tool(event.request_id, **sent))
            _orphan_rejects.add(reject)
            reject.add_done_callback(_orphan_rejects.discard)
            rejected = False
            with contextlib.suppress(BaseException):
                await asyncio.shield(reject)
                rejected = True
            if rejected and not audited:
                with contextlib.suppress(Exception):
                    sel().log_api_access(
                        caller="turn_driver",
                        operation="tool_permission",
                        outcome="denied",
                        source="messaging",
                        resources=(
                            f"request_id={event.request_id} mode={self.approval_mode} "
                            f"reason={cause}_cancelled_mid_steer"
                        ),
                    )
            raise
        except Exception:
            logger.debug("host-deny steer notice failed; rejecting anyway", exc_info=True)

    async def _approve(
        self,
        event: Any,
        *,
        asked: trace_steps.Asked | None = None,
        held: list[str] | None = None,
    ) -> bool:
        """Apply the approval ladder to a permission-request event.

        *asked* is when the prompt became answerable, for its trace span's wait.
        *held* names why only a person may approve the call (``person_holds``).
        """
        from kiro_crew.approval_mode_policy import session_mode_permitted

        if held_for_person(self, held):
            if self.decider is None:
                return False
        elif self.approval_mode == APPROVAL_AUTO:
            return mode_approves(self, event)
        # A session mode the ``permission_mode`` policy denies falls through to the
        # interactive ladder below rather than auto-approving.
        elif self.approval_mode == APPROVAL_TRUST and session_mode_permitted("trust"):
            return mode_approves(self, event)
        elif self.approval_mode == APPROVAL_TRUST_READS and session_mode_permitted("trust_reads"):
            return bool(getattr(event, "tool_kind", "") == "read")
        # interactive: deny-by-default unless a decider approves.
        if self.decider is not None:
            from kiro_crew import mate_held_rules

            # The one wait a person can answer here: its span (tracing/steps.py).
            approval = trace_steps.approval_opened(
                str(event.request_id) if getattr(event, "request_id", None) is not None else "",
                tool_call_id=str(getattr(event, "tool_call_id", "") or ""),
                since=asked,
            )
            approved = False
            answered = False
            try:
                # Marked held, so a decider that would answer on its own (YOLO, an
                # ``auto_approve_sources`` entry, slot trust) asks a person instead.
                marker = mate_held_rules.held_call(held) if held else contextlib.nullcontext()
                with marker:
                    approved = bool(await self.decider(event))
                answered = True
            finally:
                # A cancel or a raise out of the wait is no one's answer: the host's.
                trace_steps.approval_closed(
                    approval,
                    approved=approved,
                    by=trace_steps.decided_by(
                        host=not answered, cause=getattr(self.decider, "last_deny_cause", "")
                    ),
                )
            return approved
        return False
