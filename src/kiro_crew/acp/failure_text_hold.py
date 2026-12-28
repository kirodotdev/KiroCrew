"""A provider failure the harness sends as reply text just before the turn's error.

claude-agent-acp (``ACP_BACKENDS_FAILURE_TEXT_BEFORE_ERROR``) forwards Claude
Code's synthetic API-error assistant message to a client without JetBrains AIR's
``sessionFailure`` capability as an ordinary ``agent_message_chunk``: one chunk,
under a messageId of its own. Two milliseconds later it fails the prompt with a
JSON-RPC error. Shown as it arrives, that text is an English "reply" above the
error card, and for an expired Bedrock token the error itself is a bare
``-32000 Authentication required`` (0.117.1: ``-32603`` with ``errorKind:
authentication_failed``) that the formatter reads as a sign-out of Claude Code,
which is the wrong remedy.

:func:`hold_failure_text` wraps a member's prompt events
(``AcpClient.stream_events``). It holds the first text chunk of each new message
until the next event of the turn, which releases it unchanged: a real reply's
first chunk is late by one frame. When a credential error ends the turn right
after a held chunk (the error is tagged ``sign_in_needed`` or
``credential_reload`` by ``_raise_acp_error``), the chunk is not delivered: its
text goes on the error as ``harness_failure_text`` (redacted, bounded), where
the dashboard shows it as the detail of a localized card. A ``sign_in_needed``
error's message is replaced by :data:`CREDENTIALS_REFUSED_TEXT` with that text,
because the provider, not Claude Code's own sign-in, refused the credentials.

Claude Code's own sign-in prompt ("Not logged in · Please run /login") is left
as it was: there the formatter's sign-in wording is the remedy. Any other error,
and a turn that ends without one, delivers the held chunk before it.

:func:`hold_read_receipts` keeps such a text from marking a steer read. It serves the
shared session (``session_handle_turn``) too, which delivers the text as a reply.

The Google Antigravity CLI (``ACP_BACKENDS_FAILURE_TEXT_AS_REPLY``) sends a failed
model call as one ``agent_message_chunk`` whose text starts
``⚠ agent executor error:`` and then answers the prompt ``end_turn`` with no
JSON-RPC error (``test/fixtures/acp_frames/antigravity-cli/``).
:func:`raise_executor_error` wraps its prompt events: a top-level chunk carrying
that marker is held, with the rest of its message, until the next event. Followed
directly by the completion, which is the shape of every failed turn captured, the
held text becomes an :class:`AcpError` (redacted, bounded) in place of the
completion. Any other event first releases it as reply text.
"""

from __future__ import annotations

import re
from contextlib import aclosing
from typing import TYPE_CHECKING, AsyncGenerator, NoReturn

from kiro_crew.acp import workflow_steer
from kiro_crew.acp._dispatch import parse_claude_compaction_notice, redact_text
from kiro_crew.acp.steering_wire import claude_steer_runs
from kiro_crew.acp.structured_error_data import CREDENTIALS_REFUSED_TEXT
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_STEER_CONSUMED,
    EVENT_SUBAGENT_LIST,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL_FACTS,
    AcpEvent,
)

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.session_handle import AcpSessionHandle

#: Claude Code's sign-in prompt; claude-agent-acp's ``isLoginRequiredText`` reads the same.
_LOGIN_PROMPT = re.compile(r"\brun /login\b", re.IGNORECASE)

#: The longest failure text kept on the error.
FAILURE_TEXT_MAX = 2000


def _opens_message(event: AcpEvent, last_id: str) -> bool:
    """Whether *event* is the first top-level reply chunk of a message."""
    return (
        event.kind == EVENT_TEXT_CHUNK
        and not event.sub_session_id
        and not event.control_notice
        and bool(event.message_id)
        and event.message_id != last_id
    )


def _ends_on_credential_failure(exc: AcpError, text: str) -> bool:
    """Whether *exc*, right after a held chunk of *text*, is that text's credential failure."""
    return (exc.sign_in_needed or exc.credential_reload) and not _LOGIN_PROMPT.search(text)


def carry_failure_text(exc: AcpError, text: str) -> None:
    """Put *text*, the reply the harness sent before *exc*, on *exc*."""
    detail = redact_text(text.strip())[:FAILURE_TEXT_MAX]
    exc.harness_failure_text = detail
    if exc.sign_in_needed:
        exc.args = (CREDENTIALS_REFUSED_TEXT.format(detail=detail),)


async def hold_failure_text(
    events: AsyncGenerator[AcpEvent, None],
) -> AsyncGenerator[AcpEvent, None]:
    """*events*, with a credential failure's text moved off the reply onto its error.

    A receipt that comes a second time (:func:`hold_read_receipts`) only releases the held
    chunk: its steer's prompt was answered, so that chunk was a reply. It is always the
    last receipt sent, because no later steer is reported before that answer.
    """
    held: AcpEvent | None = None
    last_receipt: AcpEvent | None = None
    last_id = ""
    async with aclosing(events) as inner:
        try:
            async for event in inner:
                if event.kind == EVENT_TOOL_CALL_FACTS:
                    yield event
                    continue
                if held is not None:
                    released, held = held, None
                    yield released
                if event.kind == EVENT_STEER_CONSUMED:
                    if event is last_receipt:
                        continue
                    last_receipt = event
                if _opens_message(event, last_id):
                    last_id = event.message_id
                    held = event
                    continue
                yield event
        except AcpError as exc:
            if held is not None and _ends_on_credential_failure(exc, held.text):
                carry_failure_text(exc, held.text)
                raise
            if held is not None:
                released, held = held, None
                yield released
            raise
    if held is not None:
        yield held


def _says_nothing_of_the_reply(event: AcpEvent) -> bool:
    """Whether *event* is another session's, a child's, a notice or a tool call's own
    fields, which can come
    between a failed request's text and its error."""
    return (
        event.runtime_global
        or bool(event.sub_session_id)
        or event.harness_notice is not None
        or event.kind in (EVENT_SUBAGENT_LIST, EVENT_TOOL_CALL_FACTS)
    )


#: The events only Claude itself, or its turn's end, sends. A tool call, its updates and
#: an approval can be a sub-agent's or a Workflow agent's, with nothing that says so.
_CLAUDES_OWN = frozenset(
    {EVENT_COMPLETE, EVENT_STEER_CONSUMED, EVENT_TEXT_CHUNK, EVENT_THINKING_CHUNK}
)


def _is_claudes_own(event: AcpEvent) -> bool:
    """Whether *event* is one only Claude or its turn's end sends. The adapter's own
    compaction notice comes as text too, with nothing but its words to tell it by."""
    return event.kind in _CLAUDES_OWN and not (
        event.kind == EVENT_TEXT_CHUNK and parse_claude_compaction_notice(event.text) is not None
    )


async def hold_read_receipts(
    events: AsyncGenerator[AcpEvent, None], reader: AcpClient | AcpSessionHandle
) -> AsyncGenerator[AcpEvent, None]:
    """*events* of *reader*'s turn, with no steer reported read on the text of a failed
    model request.

    A read receipt whose proof is a text chunk carries that chunk's ``message_id``
    (``ClaudeSteerRuns.proof_text_id``). It is held with the chunk until Claude's next
    output or the turn's end, which releases both in order: the text was a reply. When the
    turn fails right behind them instead, whatever the error, the chunk was that error's
    text, or nothing shows it was not: the receipt is dropped, so the caller queues the
    steer, and the chunk goes on without it.

    A steer sent as a prompt of its own has an answer of its own, which can come before the
    turn's end: a receipt ``ClaudeSteerRuns.judge`` judged goes out or is dropped by that
    answer. When the turn goes on, the receipt comes again at that answer, which releases
    what is held here. One that was read is passed on that second time too, for
    :func:`hold_failure_text` to do the same.

    A dropped receipt's steer counts as a waiting message (``workflow_steer.note_unrun``),
    and so does one still held when the reader is cancelled or closed.

    Claude's output is an event :func:`_is_claudes_own` names, or a tool call
    ``ClaudeSteerRuns`` counts as Claude's own. Any other event lets the text out and
    leaves the receipt held.
    """
    runs = claude_steer_runs(reader)
    held: list[AcpEvent] = []
    text_out = False
    seen = 0
    async with aclosing(events) as inner:
        try:
            async for event in inner:
                receipt = event.kind == EVENT_STEER_CONSUMED and bool(event.message_id)
                read = runs.verdict(event) if receipt else None
                if read is not None:
                    while held:
                        earlier = held.pop(0)
                        if runs.verdict(earlier) is False:
                            workflow_steer.note_unrun(reader)
                        else:
                            yield earlier
                    text_out = False
                    if read:
                        yield event
                    continue
                if held and _says_nothing_of_the_reply(event):
                    yield event
                    continue
                if held and not _is_claudes_own(event) and runs.own_output == seen:
                    for earlier in held:
                        if earlier.kind != EVENT_STEER_CONSUMED:
                            yield earlier
                            text_out = True
                    held = [e for e in held if e.kind == EVENT_STEER_CONSUMED]
                    yield event
                    continue
                if held and (
                    event.message_id == held[0].message_id
                    if receipt
                    else event.kind == EVENT_TEXT_CHUNK
                    and held[-1].kind == EVENT_STEER_CONSUMED
                    and not text_out
                ):
                    held.append(event)
                    continue
                while held:
                    yield held.pop(0)
                text_out = False
                if receipt:
                    held.append(event)
                    seen = runs.own_output
                    continue
                yield event
        except Exception:
            while held:
                earlier = held.pop(0)
                if earlier.kind != EVENT_STEER_CONSUMED or runs.verdict(earlier):
                    yield earlier
                else:
                    workflow_steer.note_unrun(reader)
            raise
        else:
            while held:
                yield held.pop(0)
        finally:
            # Left only when the reader was cancelled or closed: the caller queues the steer.
            if any(earlier.kind == EVENT_STEER_CONSUMED for earlier in held):
                workflow_steer.note_unrun(reader)


#: The prefix the Antigravity CLI's executor puts on a failure it reports as text.
EXECUTOR_ERROR_MARKER = "\u26a0 agent executor error:"


def _is_top_level_text(event: AcpEvent) -> bool:
    return event.kind == EVENT_TEXT_CHUNK and not event.sub_session_id and not event.control_notice


async def raise_executor_error(
    events: AsyncGenerator[AcpEvent, None],
) -> AsyncGenerator[AcpEvent, None]:
    """*events*, with an executor failure reported as text turned into an error."""
    held: list[AcpEvent] = []
    held_chars = 0
    async with aclosing(events) as inner:
        async for event in inner:
            if _is_top_level_text(event):
                if held and event.message_id == held[0].message_id:
                    held.append(event)
                    held_chars += len(event.text)
                    if held_chars > FAILURE_TEXT_MAX:
                        # The CLI's failure is one short chunk; a message this long
                        # is a reply, released now so nothing more of it is held.
                        for released in held:
                            yield released
                        held, held_chars = [], 0
                    continue
                if not held and event.text.lstrip().startswith(EXECUTOR_ERROR_MARKER):
                    held.append(event)
                    held_chars = len(event.text)
                    continue
            if held and event.kind != EVENT_COMPLETE:
                # The CLI's failure is its message and then the completion (every
                # failed turn captured); anything else in between makes it a reply,
                # released before that event so the turn keeps its order.
                for released in held:
                    yield released
                held, held_chars = [], 0
            if held and event.kind == EVENT_COMPLETE:
                # Raised in place of the completion: a consumer that stops reading
                # at the completion never resumes this generator past it. Not told
                # apart by token counts: the prompt result covers the whole turn, so
                # an earlier step's counts would pass a later failure off as a reply.
                # shortcut: a reply that is only text opening with the marker reads
                # as a failure (its text is on the error); upgrade when the CLI marks
                # the failure on the wire.
                _raise_executor_error(held)
            yield event
    if held:
        _raise_executor_error(held)


def _raise_executor_error(held: list[AcpEvent]) -> NoReturn:
    """Raise the executor failure *held* carries, redacted and bounded."""
    detail = redact_text("".join(event.text for event in held).strip())[:FAILURE_TEXT_MAX]
    raise AcpError(
        f"The Google Antigravity CLI could not complete this turn: {detail}",
        transient=False,
        user_worded=True,
    )
