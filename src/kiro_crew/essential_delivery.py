"""Conversation-local receipts for complete, validated private context.

Building a prompt never commits a receipt. Only its successful, non-empty raw
terminal can do that; the transport retains the full candidate for retries.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TypeVar

from kiro_crew.agent_sdk import (
    CONTEXT_EVENT_AGENT_CHANGED,
    CONTEXT_EVENT_CLEAR,
    CONTEXT_EVENT_COMPACTION,
    ContextStreamEvent,
)
from kiro_crew.agent_sdk.context import CONTEXT_EVENT_TOOL_RESULT, CONTEXT_TOOL_OPEN_STATUSES
from kiro_crew.prompt_segments import replace_in_injected
from kiro_crew.session_head import note_replayed

EventT = TypeVar("EventT", bound=ContextStreamEvent)

# Stream observations that invalidate the acknowledged snapshot: compaction
# rewrites native history, a clear empties it, and an agent switch replaces the
# identity that read it.
RECEIPT_INVALIDATING_EVENTS = frozenset(
    {CONTEXT_EVENT_COMPACTION, CONTEXT_EVENT_CLEAR, CONTEXT_EVENT_AGENT_CHANGED}
)

# Slash commands whose successful execution discards native history. Their
# status notification may arrive alongside or after the command's own stream,
# so a provider invalidates before dispatch instead of waiting for the receipt.
# Other slash commands (/help, /model, /context, …) keep prior evidence.
RECEIPT_RESETTING_COMMANDS = frozenset({"/compact", "/clear"})

#: The slot a bind takes when it names none: a member's essential context.
ESSENTIALS_SLOT = "essentials"
#: The slot of the reply-format rules block, which any interactive turn carries.
RULES_SLOT = "reply-format-rules"
#: The slot of the rules' ``suggest_followup`` paragraph, which only a turn a person
#: sent carries: apart from :data:`RULES_SLOT`, so a turn that leaves it out does
#: not change the rules block's digest.
FOLLOWUP_SLOT = "followup-guidance"
#: The slot of a follow-up's ``[RUNTIME]`` line, which names the turn's surface (with
#: the diff rule a channel's line brings), and of a start's ``[RUNTIME]`` header, bound
#: as the line it stands for.
RUNTIME_SLOT = "runtime"
#: The slot of the ``[PROJECT]`` line, which names the turn's project.
PROJECT_SLOT = "project"
#: The slot of a caller's standing guidance at the head of its request prefix
#: (a Bot conversation's reply-first paragraph).
PREFIX_GUIDANCE_SLOT = "prefix-guidance"
#: The slot of the ``[SLACK THREAD CONTEXT]`` block that only names the thread.
THREAD_SLOT = "slack-thread-ids"
#: Every send-once slot ``build_message`` binds beside a member's essentials.
SEND_ONCE_SLOTS = frozenset(
    {
        RULES_SLOT,
        FOLLOWUP_SLOT,
        RUNTIME_SLOT,
        PROJECT_SLOT,
        PREFIX_GUIDANCE_SLOT,
        THREAD_SLOT,
    }
)

#: Kept beside the receipts, never acknowledged: the files the conversation's last full
#: send left out because the harness loads them itself (:meth:`EssentialDelivery.note_left_out`).
LEFT_OUT_SLOT = "left-out-files"

#: What each native conversation has acknowledged, by (session key, native session
#: id): per slot, the digest, the volatile digest and the native digest. Written as a receipt commits
#: and dropped when one is voided, so a provider that resumes the same native
#: session after the one that earned them ended (an idle expiry, then
#: ``session/load``) can adopt them (:meth:`EssentialDelivery.adopt_retained`)
#: instead of re-sending what the restored history holds. Digests, and the paths
#: under :data:`LEFT_OUT_SLOT`.
#: shortcut: in-process only, so the first resume after a gateway restart sends
#: the blocks once more; keep them in the session map if that resume matters.
_RETAINED: OrderedDict[tuple[str, str], dict[str, tuple[str, str, str]]] = OrderedDict()
_RETAINED_LOCK = threading.Lock()
#: Conversations kept; the oldest goes first, and its next resume sends in full.
_RETAINED_MAX = 512
#: Bytes of file names kept for one conversation or live session. It guards the gateway's
#: memory: :data:`_RETAINED` outlives the sessions, and a name can be long.
LEFT_OUT_MAX_BYTES = 32_768


def reset_retained_for_tests() -> None:
    """Forget every retained conversation (the per-test floor's reset)."""
    with _RETAINED_LOCK:
        _RETAINED.clear()


@asynccontextmanager
async def _closing_events(
    events: AsyncIterator[EventT],
) -> AsyncIterator[AsyncIterator[EventT]]:
    try:
        yield events
    finally:
        if isinstance(events, AsyncGenerator):
            await events.aclose()


@dataclass(frozen=True)
class EssentialReceipt:
    envelope: str
    digest: str
    native_envelope: str
    incarnation: object
    epoch: int
    #: The one span of *envelope* that may change on its own, and its digest;
    #: ``digest`` then covers the rest of the envelope only.
    volatile: str = ""
    volatile_digest: str = ""
    #: The digest of *native_envelope* when it differs from *envelope*, else ``""``.
    #: Kept apart from ``digest`` so a bind with no native form (a held resume)
    #: still matches a receipt a bind with one earned.
    native_digest: str = ""


def _digest(scope: tuple[object, ...], text: str) -> str:
    return hashlib.sha256(
        json.dumps([scope, text], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _tool_call_ended(event: object) -> bool:
    """Whether *event* is the update that ends a tool call, in any outcome."""
    if getattr(event, "kind", None) != CONTEXT_EVENT_TOOL_RESULT:
        return False
    if getattr(event, "tool_final", False) is True:
        return True
    status = getattr(event, "tool_status", "")
    return isinstance(status, str) and bool(status) and status not in CONTEXT_TOOL_OPEN_STATUSES


class EssentialDelivery:
    """One provider's current candidates and last acknowledged conversation state.

    Each candidate sits in its own slot (:data:`ESSENTIALS_SLOT`,
    :data:`RULES_SLOT`, :data:`FOLLOWUP_SLOT`, :data:`RUNTIME_SLOT`,
    :data:`PROJECT_SLOT`, :data:`PREFIX_GUIDANCE_SLOT`, :data:`THREAD_SLOT`), with its own
    acknowledgment, so a member turn can carry its essentials, the reply-format rules and
    the context lines and the conversation is sent each once. A forced bind drops only
    its own slot's acknowledgment, and :meth:`forget` only the slots it names; anything
    that can drop what the conversation holds drops every slot's.

    A bind may name one *volatile* span of its envelope (a member's briefing).
    While the rest is acknowledged, a send that changed only that span carries
    the span alone, so a briefing edit does not re-send the whole snapshot.

    It also records :attr:`request_floor`, the latest monotonic moment of the
    last stream that made a model request, known to be no later than the start of
    that stream's last request. The stream's own start sets it once the stream
    yields model output (text or a tool call); a stream with none, such as a
    ``/context`` command, leaves the previous value, and so does a stream whose
    caller says its transport makes no model request (``requests_model=False``). A tool call that ends moves it
    forward only once model output follows the end, because only that output
    shows a request started after the tool finished; a tool that ends a
    cancelled turn leaves it where it was.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, EssentialReceipt] = {}
        self._acknowledged: dict[str, tuple[object, str, int, str, str]] = {}
        self._epoch = 0
        self._clock = clock
        #: ``None`` until the first stream starts.
        self.request_floor: float | None = None
        self._report: tuple[str, Callable[[str], None]] | None = None
        #: Per scope part: the value bind scopes name, and the last known reading.
        self._settled: dict[str, tuple[object, object]] = {}
        #: The ``_RETAINED`` key of the native conversation this delivery serves.
        self._conversation: tuple[str, str] | None = None
        #: The next send's :meth:`note_left_out`, until its stream starts.
        self._left_out: tuple[frozenset[str], str] | None = None
        #: A resumed conversation may lack steering that no message since has landed with.
        self.steering_owed = False
        #: What the messages that landed here show of the agent prompt, in the record keys
        #: a replayed history uses (:func:`kiro_crew.session_head.note_replayed`).
        self.shown: dict[str, str] = {}

    def note_left_out(self, files: frozenset[str], context: str) -> None:
        """Say which *files* the message that carries *context* counts on the harness to load.

        Kept for the conversation once the next stream lands, if it sent that message. A
        stream that does not land, or that a compaction interrupts, keeps nothing.
        """
        with self._lock:
            self._left_out = (files, context)

    def kept_left_out(self) -> frozenset[str] | None:
        """The files this conversation's history went without, ``None`` when not known."""
        with self._lock, _RETAINED_LOCK:
            kept = _RETAINED.get(self._conversation) if self._conversation else None
            if kept is None or LEFT_OUT_SLOT not in kept:
                return None
            return frozenset(name for name in kept[LEFT_OUT_SLOT][0].split("\0") if name)

    def resume_loading(self, files: frozenset[str]) -> None:
        """Settle what a resume whose new process loads *files* owes this conversation.

        A file its history went without, and that is not in *files*, is in neither place, so
        the steering is owed. Otherwise *files* are kept as the ones the history went without:
        no message carried one that was linked after the last send, so a later resume that
        does not load it owes it too.
        """
        kept = self.kept_left_out()
        self.steering_owed = kept is None or not kept <= files
        if not self.steering_owed:
            self._keep_left_out(files, self._epoch)

    def _keep_left_out(self, files: frozenset[str], epoch: int) -> None:
        with self._lock:
            if self._epoch == epoch:
                names = "\0".join(sorted(files))
                if len(names.encode("utf-8", "surrogatepass")) > LEFT_OUT_MAX_BYTES:
                    # Not known, never a part of it: the next resume sends the steering again.
                    self._drop_retained(LEFT_OUT_SLOT)
                else:
                    self._retain(LEFT_OUT_SLOT, names, "")
                self.steering_owed = False

    def name_conversation(self, session_key: str | None, native_session_id: object) -> None:
        """Name the native conversation whose receipts this delivery keeps in ``_RETAINED``.

        Nothing is kept while either part is empty, so an unnamed conversation is
        never adopted by another.
        """
        sid = native_session_id if isinstance(native_session_id, str) else ""
        with self._lock:
            self._conversation = (session_key, sid) if session_key and sid else None

    def adopt_retained(self, incarnation: object) -> bool:
        """Take the receipts this named conversation kept when its last provider ended.

        For a resume of the same native session whose restored history nothing
        compacted since those receipts were earned: each slot this delivery has not
        acknowledged itself takes the kept digest for *incarnation*, so a send whose
        content is unchanged carries none of it, and a changed one goes out as a
        warm turn's would. The ``[RUNTIME]`` line's receipt is not taken (below):
        the resume's own header stands for it instead (``build_message`` binds it
        with *stands_for*). Returns whether anything was adopted.
        """
        with self._lock:
            if self._conversation is None:
                return False
            with _RETAINED_LOCK:
                kept = dict(_RETAINED.get(self._conversation) or {})
            adopted = False
            for slot, (digest, volatile_digest, native_digest) in kept.items():
                # A resume builds no [RUNTIME] follow-up line, while its session
                # header names the resume's own surface: an adopted digest from the
                # earlier provider would strip the next turn's line when that turn
                # is back on the earlier surface.
                if slot in (RUNTIME_SLOT, LEFT_OUT_SLOT):
                    continue
                if slot not in self._acknowledged:
                    self._acknowledged[slot] = (
                        incarnation,
                        digest,
                        self._epoch,
                        volatile_digest,
                        native_digest,
                    )
                    adopted = True
            return adopted

    def _retain(
        self, slot: str, digest: str, volatile_digest: str, native_digest: str = ""
    ) -> None:
        """Keep *slot*'s new receipt for the next provider of this conversation."""
        if self._conversation is None:
            return
        with _RETAINED_LOCK:
            kept = _RETAINED.pop(self._conversation, None) or {}
            kept[slot] = (digest, volatile_digest, native_digest)
            _RETAINED[self._conversation] = kept
            while len(_RETAINED) > _RETAINED_MAX:
                _RETAINED.popitem(last=False)

    def _drop_retained(self, slot: str) -> None:
        """Drop *slot*'s kept receipt alone."""
        if self._conversation is None:
            return
        with _RETAINED_LOCK:
            _RETAINED.get(self._conversation, {}).pop(slot, None)

    def _forget_retained(self) -> None:
        """Drop this conversation's kept receipts, once its history may lack what they name."""
        if self._conversation is None:
            return
        with _RETAINED_LOCK:
            _RETAINED.pop(self._conversation, None)

    def settled(self, part: str, value: object) -> object:
        """The value a bind scope names for *part*, a reading that is unknown (falsy) at first.

        The served model and the model's context window are not known before the
        backend has answered a turn, so on ``auto`` they become known on the
        second turn of the same conversation. Only a change from one known value
        to another changes what this returns; the first known value, and an
        unknown reading later, keep the value the scope already named.
        """
        with self._lock:
            scoped, known = self._settled.get(part, (None, None))
            if value and value != known:
                if known:
                    scoped = value
                self._settled[part] = (scoped, value)
            return scoped

    def report_next_send(self, prompt: str, report: Callable[[str], None]) -> None:
        """Call *report* with the text the next :meth:`stream` of *prompt* hands its send.

        Only the next stream, and only for that very object: any other stream (a slash
        command, or one after a prompt that failed before it got here) drops it.
        """
        with self._lock:
            self._report = (prompt, report)

    def bind(
        self,
        envelope: str,
        *,
        scope: tuple[object, ...],
        incarnation: object,
        force: bool = False,
        native_envelope: str | None = None,
        slot: str = ESSENTIALS_SLOT,
        volatile: str = "",
        stands_for: str | None = None,
    ) -> None:
        """Stage trusted builder output in *slot*; retain complete text until wire dispatch.

        *force* drops *slot*'s acknowledgment, so the next send carries it.
        *volatile* names a span of *envelope* acknowledged on its own; it is
        ignored unless it occurs in *envelope*, and in *native_envelope*, once.
        *stands_for* is the text whose digest this receipt records, when the
        message states the same fact in another wording (a session start's
        ``[RUNTIME]`` header for the follow-up line): a later bind of that text in
        this slot then finds it acknowledged. It is not combined with *volatile*.
        Callers must serialize builds/sends with their existing session lease.
        Previews omit the delivery object and cannot change live receipts.
        """
        native = native_envelope or envelope
        if stands_for is not None:
            volatile = ""
        if not volatile or envelope.count(volatile) != 1 or native.count(volatile) != 1:
            volatile = ""
        stable = envelope.replace(volatile, "\0", 1) if volatile else envelope
        # The native form can carry text the complete form left out, so an edit
        # to it alone must still go out; its digest is kept apart (see
        # ``native_digest``).
        native_digest = ""
        if native != envelope and stands_for is None:
            native_digest = _digest(
                scope, native.replace(volatile, "\0", 1) if volatile else native
            )
        receipt = EssentialReceipt(
            envelope,
            _digest(scope, stands_for if stands_for is not None else stable),
            native,
            incarnation,
            self._epoch,
            volatile,
            _digest(scope, volatile) if volatile else "",
            native_digest,
        )
        with self._lock:
            if force:
                self._acknowledged.pop(slot, None)
                if self._conversation is not None:
                    with _RETAINED_LOCK:
                        (_RETAINED.get(self._conversation) or {}).pop(slot, None)
            self._pending[slot] = receipt

    def withdraw(self, *slots: str) -> None:
        """Take back *slots*' candidates, so a message built without binding them goes out whole.

        Their acknowledgments stay: they describe the conversation, not the build.
        """
        with self._lock:
            for slot in slots:
                self._pending.pop(slot, None)

    def forget(self, *slots: str) -> None:
        """Drop *slots*' acknowledgments, here and in ``_RETAINED``.

        For a build that consumed a compaction mark without binding these slots:
        the compaction it reports may have taken them, so the next send that
        carries one sends it in full. Pending candidates stay (:meth:`withdraw`
        takes those).
        """
        with self._lock:
            for slot in slots:
                self._acknowledged.pop(slot, None)
            if self._conversation is not None:
                with _RETAINED_LOCK:
                    kept = _RETAINED.get(self._conversation)
                    if kept:
                        for slot in slots:
                            kept.pop(slot, None)

    def invalidate(self) -> None:
        """Compaction, clear or replacement makes prior delivery evidence unusable."""
        with self._lock:
            self._epoch += 1
            self._acknowledged.clear()
            self._settled.clear()
            self._forget_retained()

    def note_event(self, event: ContextStreamEvent) -> None:
        """Invalidate when *event* shows that the conversation lost or rewrote its history.

        :meth:`stream` asks this of each event of a prompt's turn. A turn no prompt
        opened (the agent or its engine started it) passes no :meth:`stream`, so its
        reader asks for each event itself.
        """
        if event.kind in RECEIPT_INVALIDATING_EVENTS:
            self.invalidate()

    def prepare_command(self, command: str) -> bool:
        """Invalidate before a history-discarding slash command reaches the wire.

        Returns whether the command resets native history. Unrelated slash
        commands leave the receipt untouched.
        """
        head = command.split(maxsplit=1)[:1]
        resets = bool(head) and head[0] in RECEIPT_RESETTING_COMMANDS
        if resets:
            self.invalidate()
        return resets

    def _invalidate_attempt(self, attempt: list[tuple[str, EssentialReceipt]], epoch: int) -> None:
        with self._lock:
            if self._epoch == epoch and any(self._pending.get(s) is c for s, c in attempt):
                self._epoch += 1
                self._acknowledged.clear()
                self._forget_retained()

    async def stream(
        self,
        message: str,
        send: Callable[[str], AsyncIterator[EventT]],
        incarnation: Callable[[], object],
        *,
        requests_model: bool = True,
        cancel_keeps_history: Callable[[], bool] | None = None,
        unanswered_failure_keeps_history: Callable[[], bool] | None = None,
    ) -> AsyncGenerator[EventT, None]:
        """Deduplicate only trusted, byte-matched builder content on the wire.

        *requests_model* is False when the transport makes no model request at
        all, as kiro's native ``_kiro.dev/commands/execute`` does: its output is
        the command's own result, so it never moves :attr:`request_floor`.

        *cancel_keeps_history* answers whether the harness keeps the
        conversation it already holds across a cancelled turn
        (``SessionCapabilities.keeps_history_on_cancel``); it is asked only
        once the engine has ended the turn ``cancelled``, and a True answer
        leaves the earlier acknowledgments standing.
        What the cancelled message carried itself is still not acknowledged.

        *unanswered_failure_keeps_history* answers the same for a turn that failed
        before any model output, by an error stop or an exception
        (``SessionCapabilities.keeps_history_on_unanswered_failure``); it is asked
        only for a message that carried a bound block and ended or raised with no
        text and no tool call, and not for a cancel or a completed turn. Without a True answer such a failure voids
        every receipt, as any failed turn does. What the failed message carried is
        not acknowledged either way.
        """
        from kiro_crew.agent_sdk import CONTEXT_EVENT_COMPLETED as EVENT_COMPLETE
        from kiro_crew.agent_sdk import CONTEXT_EVENT_TEXT as EVENT_TEXT_CHUNK
        from kiro_crew.agent_sdk import CONTEXT_EVENT_TOOL as EVENT_TOOL_CALL
        from kiro_crew.agent_sdk import TURN_STOP_REASON_CANCELLED as STOP_REASON_CANCELLED
        from kiro_crew.agent_sdk import TURN_STOP_REASON_END_TURN as STOP_REASON_END_TURN

        identity = incarnation()
        with self._lock:
            pending = list(self._pending.items())
            epoch = self._epoch
            acknowledged = dict(self._acknowledged)
            report, self._report = self._report, None
            left_out, self._left_out = self._left_out, None
        if left_out is not None and left_out[1] not in message:
            left_out = None
        if report is not None and report[0] is not message:
            report = None
        # The candidates this message carries; only these are acknowledged or voided.
        attempt: list[tuple[str, EssentialReceipt]] = []
        for slot, candidate in pending:
            if candidate.envelope not in message:
                continue
            ack = acknowledged.get(slot)
            if (
                ack is not None
                and ack[:3] == (identity, candidate.digest, epoch)
                # A bind with no native form matches on the complete form alone.
                and candidate.native_digest in ("", ack[4])
            ):
                # The rest is held; only a changed volatile span goes out.
                replacement = "" if ack[3] == candidate.volatile_digest else candidate.volatile
            elif candidate.incarnation == identity and candidate.epoch == epoch:
                replacement = candidate.native_envelope
            else:
                replacement = candidate.envelope
            # Provenance survives the rewrite: the envelope is injected context.
            message = replace_in_injected(message, candidate.envelope, replacement)
            attempt.append((slot, candidate))
        if report is not None:
            report[1](message)
        productive = False
        completed = False
        cancelled = False
        # Before the send, so the stream's first request starts no earlier. Held
        # until model output arrives: a slash command such as ``/context`` makes
        # no model request, and must not move the floor past the last one that did.
        # A transport that makes no model request never holds one.
        pending_floor: float | None = self._clock() if requests_model else None
        tool_ended_at: float | None = None
        try:
            async with _closing_events(send(message)) as events:
                async for event in events:
                    self.note_event(event)
                    if event.kind == EVENT_TOOL_CALL or (
                        event.kind == EVENT_TEXT_CHUNK and event.text and not event.control_notice
                    ):
                        productive = True
                        if tool_ended_at is not None:
                            # Model output after a tool ended: a request
                            # started after that end.
                            pending_floor = tool_ended_at
                            tool_ended_at = None
                        if pending_floor is not None:
                            self.request_floor = pending_floor
                            pending_floor = None
                    elif requests_model and _tool_call_ended(event):
                        tool_ended_at = self._clock()
                    if event.kind == EVENT_COMPLETE:
                        completed = (
                            event.stop_reason == STOP_REASON_END_TURN
                            and not event.synthetic_completion
                            and not event.refusal
                        )
                        cancelled = (
                            event.stop_reason == STOP_REASON_CANCELLED
                            and not event.synthetic_completion
                        )
                        # A cancel the harness keeps leaves an answered prompt in
                        # the conversation: what it carried is held like a
                        # completed turn's.
                        landed = completed or (
                            cancelled
                            and cancel_keeps_history is not None
                            and cancel_keeps_history()
                        )
                        if attempt and landed and productive and incarnation() == identity:
                            self._acknowledge(attempt, identity, epoch)
                        if left_out is not None and landed and productive:
                            self._keep_left_out(left_out[0], epoch)
                        if landed and productive:
                            note_replayed(self.shown, message)
                    yield event
        except GeneratorExit:
            # Collectors may close immediately after consuming a raw terminal.
            raise
        except BaseException as exc:
            # An exception before any model output is judged in ``finally``, with
            # the error stops.
            if productive or not isinstance(exc, Exception):
                self._invalidate_attempt(attempt, epoch)
            raise
        finally:
            kept = cancelled and cancel_keeps_history is not None and cancel_keeps_history()
            # A failure before any model output, on a harness that keeps the
            # conversation across it (*unanswered_failure_keeps_history*), leaves
            # the conversation the earlier receipts describe: the model never
            # answered, and the harness holds or drops only this prompt. A replaced
            # process has another incarnation, which voids them anyway. A cancel is
            # judged by ``kept`` alone.
            # Asked only when this message carried a bound block: with none there is
            # nothing to void, and a provider is not read for a turn that needs no
            # answer.
            unanswered = (
                bool(attempt)
                and not productive
                and not cancelled
                and not completed
                and unanswered_failure_keeps_history is not None
                and unanswered_failure_keeps_history()
            )
            if not (completed and productive) and not kept and not unanswered:
                self._invalidate_attempt(attempt, epoch)

    def _acknowledge(
        self, attempt: list[tuple[str, EssentialReceipt]], identity: object, epoch: int
    ) -> None:
        """Acknowledge the candidates *attempt* carried, in the conversation *identity* names."""
        with self._lock:
            if self._epoch != epoch:
                return
            for slot, candidate in attempt:
                if candidate.incarnation == identity and self._pending.get(slot) is candidate:
                    self._acknowledged[slot] = (
                        identity,
                        candidate.digest,
                        epoch,
                        candidate.volatile_digest,
                        candidate.native_digest,
                    )
                    self._retain(
                        slot, candidate.digest, candidate.volatile_digest, candidate.native_digest
                    )
