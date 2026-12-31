"""What a Discord turn leaves in the dashboard: the live window rows and the transcript
(``_record_turn``, ``_persist_turn``), and whether a session may leave either
(``_session_restricted``) or ship local files (``_uploads_restricted``).

A turn the owner's own typed message opened (``discord.change_card_turns``) can raise a
change card, so its message is written when the turn is ADMITTED, not when it ends: the
card then lands below the message that asked for it. :class:`Question` holds that one
message for one ``handle_message`` call. The shared pipeline runs ``_admit_question``
inside its pre-stream gate (``Asker.admitted``): after the turn ceiling let the turn
through, after the stopped turn was restored and the prompt built from the transcript,
before the prompt is registered. A turn refused or abandoned before that point writes
nothing early. The write itself runs as a task off the gate, which must not await; a
card waits for it (``change_card_turns.question_written``). Its row id comes from the
Discord message id (:func:`_question_mid`), and every write of it is ``append_if_absent``
under that id, so the end-of-turn record, a replay of the same message after a restart
and a write that failed half way all leave one row. Every other turn writes both rows
when it ends, as before.

``_record_turn`` and ``_session_restricted`` are the ``record`` and ``restricted`` adapters
``DiscordDispatcher._channel_turns`` hands the shared turn pipeline, and
``_uploads_restricted`` is the upload ceiling ``handle_message``'s renderer reads. The
``surface`` adapter (``_surface_own_session``) stays in the class body: its own
``self.dashboard_state = ...`` is the only declaration of that attribute the type checker
sees. The dashboard imports stay inside the functions, because the dashboard imports the
channel transports on its boot path.

Each function here whose first parameter is ``self`` is a ``DiscordDispatcher``
method: the class binds it by name, so it reads and writes the dispatcher's own
state on the instance, and a patch of the method on the class or on an instance
reaches every caller.

Instance fields read (a call on one included): ``_session_resume``, ``conv_log``.

Instance fields assigned, or whose mapping is changed: none.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kiro_crew.history import _redact_at_write_boundary, mint_row_mid
from kiro_crew.messaging import privacy_mode
from kiro_crew.messaging.dispatch import TurnRecord
from kiro_crew.messaging.upload_gate import (
    session_blocks_reads,
    session_is_restricted,
    uploads_restricted,
)
from kiro_crew.security import redact, redact_local_paths

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from kiro_crew.discord.transport_dispatch import DiscordDispatcher

logger = logging.getLogger("kiro_crew.discord.transport_dispatch")

#: The admitted turns' writes still running. The event loop holds a task only weakly,
#: and a turn that ends before its record (a replay dropped after a Stop) holds none.
_WRITES: set[asyncio.Task[tuple[str, str] | None]] = set()


@dataclass
class Question:
    """The message one owner's turn writes when it is admitted; one per ``handle_message``.

    *images* is the list the turn's attachment fetch fills, read when the row is
    written. *prompt* is set by the turn's ``prepare`` hook. *write* is the task that
    writes the row, started at admission; it answers ``(mid, row text)``, or ``None``
    when nothing was written.
    """

    dispatcher: DiscordDispatcher
    session_key: str
    mid: str
    agent: str | None
    images: Sequence[str]
    prompt: str = ""
    write: asyncio.Task[tuple[str, str] | None] | None = None


def _question_mid(session_key: str, message_id: str) -> str:
    """The row id of Discord message *message_id* in *session_key*'s transcript.

    The same message gets the same id every time it is handled (a replay after a
    restart included), in the shape ``mint_row_mid`` gives; a turn with no Discord
    message behind it gets a fresh one.
    """
    if not message_id:
        return mint_row_mid()
    digest = hashlib.sha256(f"discord\0{session_key}\0{message_id}".encode("utf-8"))
    return f"m-{digest.hexdigest()[:16]}"


async def _kept_text(
    dispatcher: DiscordDispatcher, key: str, user_text: str, images: Sequence[str]
) -> str:
    """*user_text* naming the session's own copy of each picture, redacted for the row."""
    if images and dispatcher.conv_log is not None:
        try:
            user_text = await asyncio.to_thread(
                dispatcher.conv_log.store_ingested_images, key, user_text, images
            )
        except Exception:
            logger.warning("discord: keeping pictures failed session=%s", key, exc_info=True)
    return await asyncio.to_thread(_redact_at_write_boundary, "user", user_text)


def _question(
    dispatcher: DiscordDispatcher,
    session_key: str,
    msg: object,
    agent: str | None,
    images: Sequence[str],
) -> Question:
    """The :class:`Question` of inbound *msg*, for its turn on *session_key*."""
    message_id = str(getattr(msg, "message_id", "") or "")
    return Question(dispatcher, session_key, _question_mid(session_key, message_id), agent, images)


def _admission(question: Question | None) -> Callable[[], None] | None:
    """The ``Asker.admitted`` hook that writes *question*; ``None`` without one."""
    if question is None:
        return None
    return functools.partial(_admit_question, question)


def _admit_question(question: Question) -> None:
    """``Asker.admitted``: the turn was accepted, so start writing its message. Never raises.

    Runs inside the pipeline's pre-stream gate, which must not await, so the write is a
    task. A prompt sent again for the same turn finds it started and starts nothing.
    """
    if question.write is not None or not question.prompt:
        return
    try:
        from kiro_crew.discord import change_card_turns

        write = asyncio.get_running_loop().create_task(_write_question(question))
        question.write = write
        _WRITES.add(write)
        write.add_done_callback(_WRITES.discard)
        change_card_turns.note_question(question.session_key, write)
    except Exception:
        logger.warning(
            "discord: could not start writing the message session=%s",
            question.session_key,
            exc_info=True,
        )


async def _write_question(question: Question) -> tuple[str, str] | None:
    """Write the admitted turn's message, then pull it into an open tab. Never raises.

    Returns ``(mid, row text)``, or ``None`` when nothing was written: a restricted
    session, no transcript, or a write that failed, which the end-of-turn record then
    makes under the same id.
    """
    dispatcher, key = question.dispatcher, question.session_key
    try:
        if await dispatcher._session_restricted(key):
            return None
        safe_text = await _kept_text(dispatcher, key, question.prompt, question.images)
        written = await asyncio.to_thread(
            _persist_question, dispatcher, key, safe_text, question.agent, question.mid
        )
    except Exception:
        logger.warning("discord: writing the message failed session=%s", key, exc_info=True)
        return None
    if not written:
        return None
    from kiro_crew.dashboard.channel_slots import refresh_linked_channel_slot

    try:
        # One conversation's tab, not a pass over every channel session.
        await refresh_linked_channel_slot(
            getattr(dispatcher._session_resume, "dashboard_state", None), key
        )
    except Exception:
        logger.debug("discord: dashboard refresh failed session=%s", key, exc_info=True)
    return question.mid, safe_text


def _persist_question(
    dispatcher: DiscordDispatcher, key: str, user_text: str, agent: str | None, mid: str
) -> bool:
    """Append the question under *mid* unless it is there; whether the transcript has it."""
    if dispatcher.conv_log is None or privacy_mode.is_restricted(key):
        return False
    dispatcher.conv_log.append_if_absent(key, "user", user_text, agent=agent, mid=mid)
    return True


async def _question_written(question: Question | None) -> tuple[str, str] | None:
    """What the admitted turn's write answered, once it is done; ``None`` without one."""
    write = question.write if question is not None else None
    if write is None:
        return None
    # ``wait`` raises only for the caller's own cancellation, never the write's.
    await asyncio.wait({write})
    return None if write.cancelled() else write.result()


async def _record_turn(
    self: DiscordDispatcher,
    record: TurnRecord,
    images: Sequence[str] = (),
    question: Question | None = None,
) -> None:
    """Write one exchange to the live dashboard window and the transcript.

    The pipeline's ``record`` adapter: it decides WHEN this runs, and this
    decides WHAT it writes. A resumed ``dashboard:`` key carries the dashboard
    slot's privacy mode, not a Discord-local one, so a restricted session
    writes nothing at all -- decided on the loop before either writer, because
    ``project_channel_turn_live`` marks the slot dirty and a later slot flush
    would otherwise persist the restricted rows.

    The reply as the transcript will carry it is decided ONCE for both writers:
    whitespace alone (the steer-boundary separator) is no reply, and the live
    projection and the durable write must agree on that or a phantom assistant
    row lands in one and not the other. The live window goes FIRST, so the
    dashboard's own save serializes the turn in chronological position instead
    of appending it to the foreign tail.

    The turn's OUTCOME row follows the user's row when it produced no assistant
    text: the driver's empty-turn verdict on a completed turn -- recorded the way
    the dashboard runner records its own empty-turn card, so the transcript never
    ends on a question the model silently declined to answer -- or, for a turn
    that raised, the error it died with, after the partial reply the user
    already saw. That error takes the same redaction and cap as the member-memory
    refusal and the dashboard runner's own terminal-error row's role and class.

    *images* are the pictures the turn downloaded for the message. Each is copied
    into the session's attachments store before either writer, so the row names
    the copy instead of the temp file the turn deletes; the live window needs the
    same text, because it rewrites its rows on disk on every save. A store that
    fails leaves the row as it came in.

    *question* is this call's :class:`Question`, for a turn that writes its message
    when it is admitted. The user's row then goes under the question's id with
    ``append_if_absent``: a no-op when the admitted write landed, the row itself
    when the turn ended before admission or that write failed.
    """
    written = await _question_written(question)
    if await self._session_restricted(record.session_key):
        return
    # Circular import: the dashboard package imports the channel transports on
    # its boot path, so this edge only exists at call time.
    from kiro_crew.dashboard.channel_slots import (
        project_channel_row_live,
        project_channel_turn_live,
    )

    key = record.session_key
    reply = record.reply_text if record.reply_text.strip() else ""
    dashboard_state = getattr(self._session_resume, "dashboard_state", None)
    if written is not None:
        safe_text = written[1]
    else:
        safe_text = await _kept_text(self, key, record.user_text, images)
    # Both copies need the SAME body, both halves; own hop.
    safe_reply = await asyncio.to_thread(_redact_at_write_boundary, "assistant", reply)
    mirror_mids = project_channel_turn_live(
        dashboard_state, key, safe_text, safe_reply, broadcast_user=True
    )
    projected = mirror_mids is not None
    if question is not None and mirror_mids is None:
        # No live window: the question's own id, so the row is written at most once.
        mirror_mids = (question.mid, mint_row_mid())
    extra_row: tuple[str, str, str, str | None] | None = None
    if record.kind == "failed":
        exc = record.error
        failure = "❌ " + (redact_local_paths(redact(str(exc) or exc.__class__.__name__))[0][:1000])
        error_mid = (
            project_channel_row_live(dashboard_state, key, "error", failure, "msg msg-err")
            if projected
            else None
        )
        extra_row = ("error", failure, "msg msg-err", error_mid)
    elif record.notice:
        notice_mid = (
            project_channel_row_live(dashboard_state, key, "notice", record.notice, "msg msg-info")
            if projected
            else None
        )
        extra_row = ("notice", record.notice, "msg msg-info", notice_mid)
    await asyncio.to_thread(
        self._persist_turn,
        key,
        safe_text,
        safe_reply,
        record.is_new,
        agent=record.agent,
        mirror_mids=mirror_mids,
        extra_row=extra_row,
    )


async def _session_restricted(self: DiscordDispatcher, session_key: str) -> bool:
    """True when this resumed session must leave no durable transcript.

    Discord can carry a ``dashboard:`` key, whose restriction lives on the
    dashboard slot rather than in a channel-local tracker. The shared
    predicate is also the upload ceiling's answer, so a conversation cannot
    refuse the file and then persist the text.

    With the tab closed, history restricts on an incognito/temporary marker and
    on an unreadable mode whose transcript EXISTS (an ambiguous stem, or a
    header no normal session wrote) — that is where an incognito session hides.
    ``unknown_denies`` is deliberately false here (and true for uploads) only
    so a truly ABSENT record still records: nothing on disk claims that session
    is restricted, and denying there would stop recording every conversation
    whose transcript is not yet written. A legacy header missing the field
    reads ``persistent``, so it never reaches the unknown case.

    The persisted probe is injected to keep ``messaging`` from importing
    ``dashboard``. This import stays local because dashboard boot imports the
    channel transports.
    """
    from kiro_crew.dashboard.handlers._shared import _probe_persisted_session

    return await session_is_restricted(
        getattr(self._session_resume, "dashboard_state", None),
        session_key,
        persisted_probe=_probe_persisted_session,
        unknown_denies=False,
    )


async def _blocks_memory_reads(self: DiscordDispatcher, session_key: str) -> bool:
    """True when this session's prompt must take NO memory or lessons.

    The read half of :meth:`_session_restricted` and the pipeline's
    ``blocks_reads`` adapter: only ``temporary`` (``!temporary``, or a resumed
    temporary dashboard session) blocks reads, while ``incognito`` still reads.
    Same shared predicate Telegram asks
    (:func:`kiro_crew.messaging.upload_gate.session_blocks_reads`); the probe is
    injected and imported here for the reason given on :meth:`_session_restricted`.
    """
    from kiro_crew.dashboard.handlers._shared import _probe_persisted_session

    return await session_blocks_reads(
        getattr(self._session_resume, "dashboard_state", None),
        session_key,
        persisted_probe=_probe_persisted_session,
    )


async def _uploads_restricted(self: DiscordDispatcher, session_key: str) -> bool:
    """True when this session must not ship local file bytes to Discord.

    The ladder and its fail-closed reasoning live in
    :func:`kiro_crew.messaging.upload_gate.uploads_restricted`, shared with the
    Telegram dispatcher; this supplies Discord's dashboard state and audit label.
    An approved guild thread is readable by every member who can view it, which
    is why the restricted ceiling matters at least as much here as elsewhere.

    The persisted-transcript probe is passed IN because ``messaging`` may not
    import ``dashboard``; this package may, so the import lives here. Kept
    function-local for the same reason it always was: the dashboard gateway
    imports the channel transports, so a module-level import would cycle.
    """
    from kiro_crew.dashboard.handlers._shared import _probe_persisted_session

    return await uploads_restricted(
        getattr(self._session_resume, "dashboard_state", None),
        session_key,
        channel_type="discord",
        persisted_probe=_probe_persisted_session,
    )


def _persist_turn(
    self: DiscordDispatcher,
    session_key: str,
    user_text: str,
    reply_text: str,
    is_new: bool,
    agent: str | None = None,
    mirror_mids: tuple[str, str] | None = None,
    extra_row: tuple[str, str, str, str | None] | None = None,
) -> None:
    """Record the turn to conversation_log (dashboard visibility + restart).

    *mirror_mids* are the ids of this turn's rows when another writer may already
    hold them, or ``None`` when nothing does. That is what
    ``project_channel_turn_live`` returned (the ids the live dashboard window
    minted), or, for a turn that wrote its message when it was admitted
    (``Question``), that row's id and a fresh one for the reply. The presence of
    the tuple IS the flag, so there is no second parameter that could disagree.

    With such ids the disk write must be idempotent: a live slot's own save
    re-serializes its window, and the admitted write may have landed already, so a
    plain append would persist the same message twice. The write goes under the
    SAME ids the other writer used -- the dual-writer shape ``cron_inject`` uses --
    because ``append_if_absent`` skips only a body-equal row carrying the same mid.
    A fresh id there would never match the other copy and the turn would land on
    disk twice.

    With ``None`` nothing has the row yet, so it is a plain append under a newly
    minted id.

    *extra_row* is the turn's OUTCOME row when it produced no assistant text:
    ``(role, text, cls, mid)`` -- the driver's empty-turn ``notice`` on a
    completed turn, or the ``error`` a raised turn died with -- written after
    the user's row so the transcript never ends on an unanswered message. Its
    ``mid`` is the id ``project_channel_row_live`` minted for the live window
    (the same idempotency rule as *mirror_mids*), or ``None`` for a plain
    append.

    *reply_text* arrives already normalized by the caller (whitespace alone
    is ``""``), and is tested for truth here exactly as
    ``project_channel_turn_live`` tests it, so the live window and the disk
    can never disagree about whether an assistant row exists.

    A ``!temporary`` / ``!incognito`` conversation writes nothing here either:
    ``_record_turn`` already asked the dashboard-aware ``_session_restricted``
    (which restores the durable mode first), and this sync check is the second
    gate, as on Telegram's ``_persist_turn``, so no new caller can skip it.
    """
    if self.conv_log is None or privacy_mode.is_restricted(session_key):
        return
    if mirror_mids is not None:
        user_mid, assistant_mid = mirror_mids
        self.conv_log.append_if_absent(session_key, "user", user_text, agent=agent, mid=user_mid)
        if reply_text:
            self.conv_log.append_if_absent(
                session_key, "assistant", reply_text, agent=agent, mid=assistant_mid
            )
    else:
        self.conv_log.append(session_key, "user", user_text, agent=agent, mid=mint_row_mid())
        if reply_text:
            self.conv_log.append(
                session_key, "assistant", reply_text, agent=agent, mid=mint_row_mid()
            )
    if extra_row is not None:
        role, row_text, cls, mid = extra_row
        if mid:
            self.conv_log.append_if_absent(
                session_key, role, row_text, agent=agent, cls=cls, mid=mid
            )
        else:
            self.conv_log.append(
                session_key, role, row_text, agent=agent, cls=cls, mid=mint_row_mid()
            )
    if is_new:
        title = (user_text or "").strip().replace("\n", " ")[:40] or "Discord"
        self.conv_log.set_title(session_key, title)
