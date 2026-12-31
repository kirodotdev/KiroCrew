"""The ``!`` text commands and their registered slash forms that reply on their own:
``!link``, ``!unlink``, ``!compact`` and ``!status``, the step that applies
``!temporary`` / ``!incognito`` (``_apply_privacy_mode``), the reply sink a text command
answers through, and the single-reply command router both surfaces share.

Each command's dispatch stays in ``handle_message``, which owns the resume-binding
refusal and the mid-turn ladder; ``!stop``'s handler (``_handle_stop``) and the
soft-threshold notice (``_maybe_notice``) stay in ``transport_dispatch.py``, where the
stop guard and the context-reinjection guard read them. ``_handle_compact``'s direct send
redacts on its own: ``security_posture`` registers this module as the "Discord direct
send" sink.

Each function here whose first parameter is ``self`` is a ``DiscordDispatcher``
method: the class binds it by name, so it reads and writes the dispatcher's own
state on the instance, and a patch of the method on the class or on an instance
reaches every caller.

Instance fields read (a call on one included): ``_session_resume``, ``approval_mode``,
``client``, ``sessions``.

Instance fields assigned, or whose mapping is changed: none.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from kiro_crew.discord.commands import parse_command, parse_mid_turn_override
from kiro_crew.discord.session_resume import ResumeReleaseError
from kiro_crew.messaging import privacy_mode
from kiro_crew.messaging.commands import (
    COMPACT_ACCOUNT_CHANGED_TEXT,
    compact_unsupported_backend,
    compact_unsupported_reply,
    keeps_session_on_unhelpful_compaction,
    start_compaction,
)
from kiro_crew.messaging.link import rebind_conversation_location, release_conversation_location
from kiro_crew.safety_override import describe_grant_lifetime, safety_override
from kiro_crew.session_map import ConversationOwnershipConflict
from kiro_crew.stats import Stats

if TYPE_CHECKING:
    from kiro_crew.discord.transport_dispatch import DiscordDispatcher, ReplyFn

#: The dispatcher's one logger, named for the facade module operators filter on.
logger = logging.getLogger("kiro_crew.discord.transport_dispatch")


#: Commands whose whole effect is one reply, so the text and slash surfaces can
#: share a handler and differ only in where that reply goes. Session-scoped
#: commands are deliberately absent: they need the resume-binding refusal and the
#: mid-turn ladder that ``handle_message`` owns.
_REPLY_COMMANDS = frozenset({"status"})

_RELEASE_FAILURE = (
    "⚠️ Couldn't save the session release, so the command was NOT completed. "
    "Fix the gateway's storage problem, then retry."
)


async def _handle_link(
    self: DiscordDispatcher,
    user_id: str,
    channel_id: str,
    thread_id: str,
    resumed_key: str | None,
    *,
    reply: "ReplyFn | None" = None,
) -> None:
    """Re-enable mirroring of this conversation's dashboard tab back here.

    The rebind sequence, its batching, its claim-first ordering and its reply
    live in the shared
    :func:`~kiro_crew.messaging.link.rebind_conversation_location`; this
    supplies Discord's spelling of "this conversation" plus the two refusals
    only a resume-capable channel can hit.
    """
    say = reply or self._channel_reply(channel_id)
    # Refuse while a resumed session owns this conversation: linking would
    # rebind the same location and silently strand the resumed session. The
    # owner comes from the turn's routing decision, not a fresh resolve — a
    # second resolve is a second answer, and the gap between them is where a
    # concurrent rebind slips through.
    if resumed_key is not None:
        await say("⚠️ A resumed session is active here. Send `!unlink` first.")
        return
    # Off the loop: the batched whole-map write skips its rename retry on the
    # loop, so a short Windows file hold would lose the change on disk.
    try:
        linked = await asyncio.to_thread(
            rebind_conversation_location,
            self.sessions,
            key=self._session_key(user_id, thread_id),
            location=self._origin_mirror_link(channel_id),
            unlink_command="`!unlink`",
        )
    except ConversationOwnershipConflict:
        # Reachable past the resumed-session check above because that check
        # fails CLOSED on duplicate inbound bindings: with two of them at this
        # conversation `resumed_session` denies routing and returns None,
        # while the claim is still refused. Same instruction either way, and
        # reporting it beats surfacing a traceback as a generic command
        # failure.
        logger.info("discord link refused: conversation already held")
        await say("⚠️ Another session is already linked here. Send `!unlink` first.")
        return
    await say(linked)


async def _handle_unlink(
    self: DiscordDispatcher,
    user_id: str,
    channel_id: str,
    thread_id: str = "",
    *,
    reply: "ReplyFn | None" = None,
) -> None:
    say = reply or self._channel_reply(channel_id)
    # A resumed session takes precedence: it is what the user is actually
    # talking to, so releasing it is the only way back to their own
    # conversation from Discord.
    try:
        left_resumed = await self._session_resume.leave_resumed_session(channel_id)
    except ResumeReleaseError:
        await say(_RELEASE_FAILURE)
        return
    if left_resumed is not None:
        await say("✅ Left the resumed session. Back to your Discord conversation.")
        return
    key = self._session_key(user_id, thread_id)
    # Persist the refusal BEFORE releasing: mirroring is re-asserted on every
    # inbound turn, so a release alone would be undone by the user's next
    # message. Batched with the release so the pair is one whole-map write,
    # off the loop as for /link: on the loop that write skips its rename retry.
    location = self._origin_mirror_link(channel_id)

    def _unbind() -> tuple[str, list[str]]:
        with self.sessions.batched_save():
            self.sessions.set_mirror_opt_out(key, True)
            return release_conversation_location(
                self.sessions,
                key=key,
                location=location,
                channel="discord",
            )

    released, swept = await asyncio.to_thread(_unbind)
    if swept:
        # A swept binding can belong to a dashboard slot whose link chip is
        # projected at push time — nudge the dashboard like every other
        # binding mutation does.
        self._session_resume._push_slots()
    await say(released)


#: The two privacy modifiers ``parse_command`` names, spelled as ``privacy_mode``'s modes.
_PRIVACY_COMMANDS = frozenset((privacy_mode.MODE_TEMPORARY, privacy_mode.MODE_INCOGNITO))


def is_privacy_message(text: str) -> bool:
    """Whether *text* leads with ``!temporary`` / ``!incognito``, bare or after ``!queue`` / ``!steer``."""
    mode, rest = parse_mid_turn_override(text)
    while mode is not None:  # `!queue !queue !incognito x` too
        mode, rest = parse_mid_turn_override(rest)
    return parse_command(rest) in _PRIVACY_COMMANDS


#: ``!queue`` / ``!steer`` in front of a modifier: the message would be queued or
#: steered as plain words with no mode on, so it is refused instead.
_PRIVACY_PREFIXED_REFUSAL = (
    "🔒 `!temporary` and `!incognito` can't follow `!queue` or `!steer`. Your message "
    "was NOT processed. Send `!temporary <msg>` or `!incognito <msg>` on its own."
)

#: Refused like Telegram's: a resumed dashboard session carries its own memory
#: mode on its slot, and marking only this channel's tracker would announce a
#: privacy the slot does not keep.
_PRIVACY_RESUMED_REFUSAL = (
    "🔒 Privacy mode can't be changed while a dashboard session is resumed here. "
    "Your message was NOT processed. Send `!unlink` or `!new` first."
)

#: A reply is running on the conversation: the modifier would land between that
#: turn's writes, so it is refused whole rather than half-applied.
_PRIVACY_BUSY_REFUSAL = (
    "🔒 A reply is still running, so this conversation was NOT made {mode} and your "
    "message was NOT processed. Send it again once the reply finishes."
)


async def _apply_privacy_mode(
    self: DiscordDispatcher, mode: str, session_key: str, user_id: str, say: "ReplyFn"
) -> bool | None:
    """Put *session_key* into *mode* through the shared ``privacy_mode``.

    Returns whether the user was told the mode is on (``False``: it already was,
    and ``apply_mode`` said nothing), or ``None`` when it was refused: the user has
    then been told the message was NOT processed (by ``apply_mode``, which also
    audits it, or by :func:`_recorded_mode_refusal`), and the caller must run nothing.
    """
    refusal = await self._recorded_mode_refusal(mode, session_key)
    if refusal is not None:
        await say(refusal)
        return None
    notified: list[str] = []

    async def _notify(note: str) -> None:
        notified.append(note)
        await say(note)

    try:
        applied = await privacy_mode.apply_mode(
            mode,
            session_key,
            source="discord",
            caller=user_id,
            sessions=self.sessions,
            notify=_notify,
        )
    except privacy_mode.PrivacyModeRefused:
        return None
    # A joined reservation announces through ``notify`` and still answers False.
    return applied or bool(notified)


#: A conversation whose execution record (written when it ran in its dashboard tab)
#: the mode would tighten: session allocation reads the mode off that record and
#: refuses any provider started, or starting, under the old one.
_PRIVACY_RECORDED_SESSION_REFUSAL = (
    "🔒 This conversation also ran in its dashboard tab, so it can't be made private "
    "here. Your message was NOT processed. Send `!new`, then the modifier."
)


async def _recorded_mode_refusal(
    self: DiscordDispatcher, mode: str, session_key: str
) -> str | None:
    """The refusal for applying *mode* to a conversation with a looser execution record.

    Session allocation reads the memory mode off the record, which the transcript
    stamp tightens, and refuses a provider holding another mode: one already open,
    or one whose cold start read the record before the stamp. So the modifier is
    refused BEFORE anything is stamped, whatever is live or starting, and nothing is
    torn down. A Discord-only conversation has no record, and one already at least
    as strict has nothing to tighten, so both take the mode.
    """
    from kiro_crew.execution_context import read_session_execution

    try:
        execution = await asyncio.to_thread(read_session_execution, session_key)
    except Exception:
        # Unreadable: allocation answers it with its own named refusal.
        logger.debug("discord: execution record unreadable for %s", session_key, exc_info=True)
        return None
    if execution is None or execution.with_mode(mode).memory_mode == execution.memory_mode:
        return None
    return _PRIVACY_RECORDED_SESSION_REFUSAL


async def _handle_compact(
    self: DiscordDispatcher,
    user_id: str,
    channel_id: str,
    thread_id: str,
    resumed_key: str | None,
    *,
    reply: "ReplyFn | None" = None,
) -> None:
    """In-place ACP ``/compact`` on the conversation's session."""
    assert self.client is not None
    say = reply or self._channel_reply(channel_id)
    session_key = resumed_key or self._session_key(user_id, thread_id)
    if not await self.sessions.try_acquire(session_key):
        if self.sessions.is_retiring(session_key):
            await say(COMPACT_ACCOUNT_CHANGED_TEXT)
        elif self.sessions.has_session(session_key):
            await say("⏳ Still working on your last message — try `!compact` once it finishes.")
        else:
            await say("No active session to compact.")
        return
    try:
        provider = self.sessions.get_provider(session_key)
        if provider is None:
            await say("No active session to compact.")
            return

        # Capability gate (mirroring the dashboard's gate): a
        # backend that cannot serve a manual /compact treats the prompt as
        # ordinary text and never answers, so dispatching would strand the
        # 120s wait below. Informational, never an error.
        unsupported = compact_unsupported_backend(provider)
        if unsupported:
            await say(compact_unsupported_reply(unsupported))
            return

        status_id = await say("🔄 Compacting context…")
        result_text: str | None = None

        def _safe(text: str) -> str:
            """Redact backend-echoed, LLM-influenced compaction text before
            it reaches the external Discord surface: normal turns get this
            via the shared TurnDriver, but this path sends directly."""
            from kiro_crew.security import redact

            cleaned = redact(text or "")
            return cleaned

        try:

            # Compaction runs over the prompt transport:
            # provider.compact() drives /compact via session/prompt (the
            # commands/execute path does NOT run compaction — it returns
            # with no status). Bound compact()'s prompt
            # turn here, then let wait_for_compaction() own its OWN deadline
            # for a status emitted async after end_turn — it must NOT be
            # nested inside another timeout, or the graceful "timed out"
            # branch is unreachable and a slow-but-healthy session gets
            # destroyed by the outer TimeoutError.
            await start_compaction(provider)
            cr = await provider.wait_for_compaction(
                timeout=self.sessions.compact_wait_budget_secs()
            )
            if cr["type"] == "completed":
                # ``summary`` is model-facing compacted context, not a
                # user-facing receipt. Never publish its orchestration text.
                result_text = "✅ Context compacted."
            elif cr["type"] == "failed":
                err = _safe(cr.get("summary", ""))
                result_text = f"❌ Compaction failed: {err}" if err else "❌ Compaction failed."
            else:
                result_text = "⚠️ Compaction timed out."
        except Exception:
            logger.warning("Discord !compact failed for %s", session_key, exc_info=True)
            result_text = "❌ Compaction failed unexpectedly."
            # Drop the wedged native conversation, NOT the session's channel
            # identity: the map entry carries the mirror binding, so a full
            # ``destroy`` would silently unlink a mirrored conversation.
            # Housekeeping never unlinks (see ``SessionMap.prune`` and
            # ``SessionManager._recycle_held``).
            # Not on a backend that keeps its session: ``start_compaction`` ended
            # the turn, so nothing is wedged and the conversation stays.
            if not keeps_session_on_unhelpful_compaction(provider):
                try:
                    await self.sessions.discard_conversation(session_key)
                except Exception:
                    logger.debug(
                        "Discord: discard after compact failure failed",
                        exc_info=True,
                    )

        final = result_text or "✅ Context compacted."
        # The status line is only a placeholder: when it cannot be edited (deleted
        # during the wait, or the edit failed) the result goes out as a new message.
        # A private status line is not a channel message, so a private reply always
        # answers with a second private message instead.
        if reply is not None or not (
            status_id and await self.client.edit_message(channel_id, status_id, final)
        ):
            await say(final)
    finally:
        self.sessions.release(session_key)


# Each handler takes a ``reply`` sink instead of a channel id, because the
# same body serves two delivery shapes: a ``!`` text command answers with a
# normal channel message, while a registered slash command answers through its
# own interaction, privately. Sharing the body is the point: a second copy per
# surface is how the two drift, and the slash form is the one an operator will
# actually discover.
async def _handle_status(
    self: DiscordDispatcher, reply: "ReplyFn", scope_id: str | None = None
) -> None:
    """Report runtime stats, from the same source Slack's ``/kirocrew status`` uses.

    ``Stats()`` is the process-wide counter set, so the two channels cannot
    report different numbers for the same gateway. The auto-approve line is
    appended because it is the one piece of runtime state that changes what a
    tool call will DO, and a user deciding whether to send a request needs it.

    READ-ONLY, and the only mention of the grant this channel makes: Discord
    can report auto-approve but cannot take, renew, or drop it. Granting is
    the operator's, from the dashboard or the machine running the gateway.

    Nothing here names a path, a token, or a config value: a slash command is
    invocable from an allow-listed guild thread that every member can read.
    """
    so = safety_override()
    yolo = f"ON ({describe_grant_lifetime()})" if so.is_active() else "OFF"
    await reply(
        f"📊 {Stats().summary()}\n"
        f"agent `{self._resolve_agent(scope_id)}` · approval `{self.approval_mode}` · "
        f"YOLO {yolo}"
    )


def _channel_reply(self: DiscordDispatcher, channel_id: str) -> "ReplyFn":
    """A reply sink that posts a normal channel message."""

    async def _send(text: str, *, components: list[dict] | None = None) -> str | None:
        assert self.client is not None
        return await self.client.send_message(channel_id, text, components=components)

    return _send


async def _run_reply_command(
    self: DiscordDispatcher,
    cmd: str,
    reply: "ReplyFn",
    *,
    user_id: str,
    thread_id: str,
    text: str,
) -> None:
    """Dispatch one single-reply command through the given sink.

    The two surfaces share this so a command cannot exist on one and not the
    other: the text path and the slash path differ only in the sink they bind.
    """
    if cmd == "status":
        await self._handle_status(reply, self._scope_id(user_id, thread_id))
