"""A provider failure the harness sends as reply text just before the turn's error.

claude-agent-acp (``ACP_BACKENDS_FAILURE_TEXT_BEFORE_ERROR``) forwards Claude
Code's synthetic API-error assistant message to a client without JetBrains AIR's
``sessionFailure`` capability as an ordinary ``agent_message_chunk``: one chunk,
under a messageId of its own. Two milliseconds later it fails the prompt with a
JSON-RPC error. Shown as it arrives, that text is an English "reply" above the
error card, and for an expired Bedrock token the error itself is a bare
``-32000 Authentication required`` that the formatter reads as a sign-out of
Claude Code, which is the wrong remedy.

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

The Google Antigravity CLI (``ACP_BACKENDS_FAILURE_TEXT_AS_REPLY``) sends a failed
model call as one ``agent_message_chunk`` whose text starts
``⚠ agent executor error:`` and then answers the prompt ``end_turn`` with no
JSON-RPC error (``test/fixtures/acp_frames/antigravity-cli/``).
:func:`raise_executor_error` wraps its prompt events: a top-level chunk carrying
that marker is held, with the rest of its message, until the turn completes. The
text alone cannot tell the CLI's failure from a reply that quotes it, so the
completion decides: a failed model call reports no token counts on its prompt
result (every failed turn captured, against every successful one), and then the
held text becomes an :class:`AcpError` (redacted, bounded) in place of the
completion. A completion that counted tokens releases the held text as the reply.
"""

from __future__ import annotations

import re
from contextlib import aclosing
from typing import AsyncGenerator, NoReturn

from kiro_crew.acp._dispatch import redact_text
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent

#: Claude Code's sign-in prompt; claude-agent-acp's ``isLoginRequiredText`` reads the same.
_LOGIN_PROMPT = re.compile(r"\brun /login\b", re.IGNORECASE)

#: The longest failure text kept on the error.
FAILURE_TEXT_MAX = 2000

#: The message of a ``sign_in_needed`` error whose turn sent the provider's text first.
CREDENTIALS_REFUSED_TEXT = (
    "The model provider refused the agent's credentials. Refresh them, then send "
    "your message again. Details: {detail}"
)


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
    """*events*, with a credential failure's text moved off the reply onto its error."""
    held: AcpEvent | None = None
    last_id = ""
    async with aclosing(events) as inner:
        try:
            async for event in inner:
                if held is not None:
                    released, held = held, None
                    yield released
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


#: The prefix the Antigravity CLI's executor puts on a failure it reports as text.
EXECUTOR_ERROR_MARKER = "\u26a0 agent executor error:"


def _is_top_level_text(event: AcpEvent) -> bool:
    return event.kind == EVENT_TEXT_CHUNK and not event.sub_session_id and not event.control_notice


async def raise_executor_error(
    events: AsyncGenerator[AcpEvent, None],
) -> AsyncGenerator[AcpEvent, None]:
    """*events*, with an executor failure reported as text turned into an error."""
    held: list[AcpEvent] = []
    async with aclosing(events) as inner:
        async for event in inner:
            if _is_top_level_text(event):
                if held and event.message_id == held[0].message_id:
                    held.append(event)
                    continue
                if not held and event.text.lstrip().startswith(EXECUTOR_ERROR_MARKER):
                    held.append(event)
                    continue
            if held and event.kind == EVENT_COMPLETE:
                # Raised in place of the completion: a consumer that stops reading
                # at the completion never resumes this generator past it.
                # shortcut: a call that fails after earlier calls in the same turn
                # counted tokens shows its failure text as the reply; upgrade when
                # the CLI marks the failure on the wire.
                if not _counted_tokens(event):
                    _raise_executor_error(held)
                for released in held:
                    yield released
                held = []
            yield event
    if held:
        _raise_executor_error(held)


def _counted_tokens(event: AcpEvent) -> bool:
    usage = event.usage
    return bool(usage.input_tokens or usage.output_tokens)


def _raise_executor_error(held: list[AcpEvent]) -> NoReturn:
    """Raise the executor failure *held* carries, redacted and bounded."""
    detail = redact_text("".join(event.text for event in held).strip())[:FAILURE_TEXT_MAX]
    raise AcpError(
        f"The Google Antigravity CLI could not complete this turn: {detail}",
        transient=False,
        user_worded=True,
    )
