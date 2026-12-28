"""Owner-only Discord session picker and persisted resume binding."""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, cast

from kiro_crew.discord.transport import DiscordTransport, resolve_owner_id
from kiro_crew.messaging.driver import sanitize_channel_replay_text
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.messaging.renderer import _default_redactor
from kiro_crew.messaging.session_resume import ResumeReleaseError  # noqa: F401  (re-export)
from kiro_crew.messaging.session_resume import (
    PICKER_LIMIT,
    TITLE_LIMIT,
    InboundResolution,
    ResumeCopy,
    RoutingDecision,
    SessionChoice,
    SessionResumeController,
    decision_says_anything,
    resolve_session_choices,
    same_bucket_origin_keys,
    session_title_of,
)
from kiro_crew.messaging.split import split_markdown_safe
from kiro_crew.search_fold import fold_text
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.discord.client import DiscordClient, DiscordInteraction
    from kiro_crew.history import ConversationLog
    from kiro_crew.session import SessionManager

logger = logging.getLogger(__name__)

_REPLAY_MESSAGES = 5
_ROUTE_OWNER_REFUSAL = (
    "🔒 This Discord conversation is tied to the owner's session, and only the "
    "owner's messages run there. Your message was NOT processed."
)
_REPLAY_TEXT_LIMIT = 1900
#: Appended when a replayed message carried more than the preview shows, so the
#: user can tell a shortened transcript entry from a complete one.
_REPLAY_TRUNCATED = "\n… (truncated)"
#: Budget held back per replayed message for the two-character role-icon prefix
#: and the marker above, so a preview plus its scaffolding still fits the limit.
_REPLAY_RESERVE = len(_REPLAY_TRUNCATED) + 2
#: How Discord spells the two commands the shared refusals point at, and the noun for
#: the place the user is in. The ONLY per-channel words in those messages.
_DISCORD_COPY = ResumeCopy(
    sessions_command=DiscordTransport.sessions_command,
    unlink_command="!unlink",
    conversation_noun="Discord conversation",
)


#: Prefix of the option value a ``/sessions`` or ``/bot`` suggestion sends. The
#: value is the session's KEY, not its title: a title is shortened and redacted
#: for display, and the shortened text does not match the search it came from.
SUGGESTION_KEY_PREFIX = "session-key:"


def suggested_key(query: str) -> str | None:
    """The session key a picked suggestion's value names, or None for free text."""
    stripped = query.strip()
    if not stripped.startswith(SUGGESTION_KEY_PREFIX):
        return None
    return stripped[len(SUGGESTION_KEY_PREFIX) :] or None


def _picker_owner(user_id: str, channel_id: str) -> str:
    """The identity a Discord picker is scoped to.

    One registry serves the whole gateway, so the channel has to be part of it: without
    that, a press in one channel could resolve a list posted in another.
    """
    return f"{user_id}:{channel_id}"


def _redact_discord_text(text: str) -> str:
    """Redact credentials and exfiltration URLs, then defuse Discord mentions.

    Mention defusing lengthens the text, so it runs before any budgeting: a
    caller measuring the pre-defused string would under-count the payload.
    """
    clean, _ = redact_exfiltration_urls(text or "")
    clean, _ = redact_credentials(clean)
    return clean.replace("@", "@\u200b")


def _safe_discord_text(text: str, max_chars: int) -> str:
    """Redact full text, suppress Discord mentions, then truncate.

    For a short label (a session title, an error string). A Markdown BODY goes
    through :func:`_replay_preview` instead, which shortens without cutting a
    fenced code block in half.
    """
    clean = _redact_discord_text(text)
    if len(clean) <= max_chars:
        return clean
    return clean[: max_chars - 1] + "…"


async def _replay_preview(text: str, limit: int, *, reserve: int) -> str:
    """A fence-safe preview of *text*, marked when it left content behind.

    The replay is a bounded context preview, so a long transcript message is
    still shortened — but a blind character slice can land inside a fenced code
    block, and Discord then renders everything after it as literal backticks
    instead of code. Taking the shared splitter's FIRST chunk shortens at a
    boundary the fence grammar accepts: every chunk but the last is sealed, so
    that chunk closes any block the cut opened and stands on its own.

    The splitter is prefix-stable, so only a bounded prefix is needed to derive
    its first sealed chunk. The bounded split still runs off the asyncio thread:
    pathological delimiter input is finite but CPU-intensive, and transcript
    replay must not pause unrelated Discord traffic while deriving a preview.

    ``reserve`` is the caller's own scaffolding — the role icon, and the marker
    below — held out of the splitter's budget so the assembled message still fits
    ``limit``. A pathological opener can need more fence scaffolding than that
    budget can hold. In that case the marker is safer than a blind API truncation
    that would expose an unterminated fence.
    """
    redacted = _redact_discord_text(text)
    probe = redacted[: max(1, limit) * 2]
    probe_left_content = len(probe) < len(redacted)
    chunks = await asyncio.to_thread(
        split_markdown_safe, probe, limit, reserve=reserve, redactor=_default_redactor
    )
    if not chunks:
        return ""

    first = chunks[0]
    prefix_reserve = max(0, reserve - len(_REPLAY_TRUNCATED))
    if len(chunks) == 1 and not probe_left_content:
        return first if len(first) <= limit - prefix_reserve else _REPLAY_TRUNCATED
    if len(first) > limit - reserve:
        return _REPLAY_TRUNCATED
    return first + _REPLAY_TRUNCATED


def _picker_components(nonce: str, choices: tuple[SessionChoice, ...]) -> list[dict]:
    rows: list[dict] = []
    buttons: list[dict] = []
    for index, choice in enumerate(choices):
        buttons.append(
            {
                "type": 2,
                "style": 2,
                "label": f"{index + 1}. {choice.label}"[:80],
                "custom_id": f"s:{nonce}:{index}",
            }
        )
        if len(buttons) == 5:
            rows.append({"type": 1, "components": buttons})
            buttons = []
    if buttons:
        rows.append({"type": 1, "components": buttons})
    return rows


class _DiscordResumeSurface:
    owner_refusal = (
        "🔒 `!sessions` is owner-only. The owner is `discord.owner_id`, or the only "
        "`discord.allowed_user_ids` entry when that setting is empty."
    )
    choice_owner_refusal = "🔒 Session resume is owner-only."
    choice_expired = "⌛ This session picker expired. Run `!sessions` again."
    choice_missing = "That session is no longer available. Run `!sessions` again."
    choice_expectation_failed = (
        "⚠️ Couldn't save which conversation this channel is linked to, "
        "so the session was NOT resumed. Run `!sessions` to try again."
    )
    choice_claim_lost = (
        "🧵 Another session just connected here. "
        "Run `!unlink`, then `!sessions` to resume this one."
    )
    choice_binding_failed = "⚠️ Couldn't resume that session. Run `!sessions` to try again."

    def __init__(self, client: "DiscordClient", channel_id: str) -> None:
        self.client = client
        self.channel_id = channel_id
        self.expectation_id = channel_id

    def display_safe(self, text: str, max_chars: int) -> str:
        return _safe_discord_text(text, max_chars)

    def no_choices(self, query: str) -> str:
        normalized = " ".join(query.casefold().split())
        if normalized:
            label = _safe_discord_text(" ".join(query.split()), 100).replace("`", "ˋ")
            return (
                f"No sessions matched `{label}`. Try fewer words, "
                f"or run `!sessions` to see up to {PICKER_LIMIT} recent sessions."
            )
        return "No recent sessions."

    def picker_heading(self, query: str, total: int) -> str:
        normalized = " ".join(query.casefold().split())
        if normalized:
            label = _safe_discord_text(" ".join(query.split()), 100).replace("`", "ˋ")
            if total > PICKER_LIMIT:
                summary = f"Showing {PICKER_LIMIT} of {total} matching sessions"
            else:
                summary = (
                    f"Showing {total} matching session"
                    f"{'s' if total != 1 else ''} (maximum {PICKER_LIMIT})"
                )
            return (
                "🔎 **Session search**\n"
                f"{summary} for `{label}`, ranked over titles and message content."
            )
        if total > PICKER_LIMIT:
            summary = f"Showing {PICKER_LIMIT} of {total} most recent sessions."
        else:
            summary = (
                f"Showing {total} most recent session"
                f"{'s' if total != 1 else ''} (maximum {PICKER_LIMIT})."
            )
        return f"🧵 **Recent sessions**\n{summary}"

    def choice_success(self, choice: SessionChoice) -> str:
        return (
            f"🔄 Resumed: {choice.title}\n"
            "Continue here. Send `!unlink` to return to your Discord conversation."
        )

    async def post_picker(
        self,
        heading: str,
        nonce: str,
        choices: tuple[SessionChoice, ...],
    ) -> str:
        message_id = await self.client.send_message(
            self.channel_id,
            f"{heading}\n"
            "Choose one to continue here. Use `!unlink` to return to your "
            "Discord conversation.",
            components=_picker_components(nonce, choices),
        )
        return message_id or ""

    async def settle_picker(self, message_id: str, text: str) -> bool:
        return await self.client.edit_message(
            self.channel_id,
            message_id,
            text,
            components=[],
        )

    async def say(self, text: str) -> None:
        await self.client.send_message(self.channel_id, text)


class _DiscordBotSurface(_DiscordResumeSurface):
    """The ``!bot`` listing: the same picker and bind, worded for Bots."""

    owner_refusal = (
        "🔒 `!bot` is owner-only. The owner is `discord.owner_id`, or the only "
        "`discord.allowed_user_ids` entry when that setting is empty."
    )

    def no_choices(self, query: str) -> str:
        normalized = " ".join(query.split())
        if normalized:
            label = _safe_discord_text(normalized, 100).replace("`", "ˋ")
            return (
                f"No Bot named `{label}` has an open thread with a message in it. "
                "Run `!bot` to see your Bots."
            )
        return (
            "No Bot has its thread open with a message in it. Open the Bot from the "
            "dashboard's Bots page and send it a message, then run `!bot` again."
        )

    def picker_heading(self, query: str, total: int) -> str:
        # Only a Bot whose thread is open with a message in it is offered (see
        # ``show_bot_picker``), so the heading says how the others get here:
        # without it a Bot never opened is missing from the list with no word.
        return (
            f"🤖 **Your Bots** ({total})\nReplies from its own thread come back here.\n"
            "Bot not listed? Open it once on the dashboard's Bots page and send it "
            "a message, then run `!bot` again."
        )


class DiscordSessionResume:
    """Lists dashboard + same-DM native sessions and binds one to Discord."""

    def __init__(
        self,
        sessions: "SessionManager",
        conv_log: "ConversationLog | None",
        allowed_user_ids: set[str],
        owner_id: object = "",
    ) -> None:
        self.sessions = sessions
        self.conv_log = conv_log
        self.owner_id = ""
        self.reconfigure(allowed_user_ids, owner_id)
        self._controller = SessionResumeController(
            sessions,
            conv_log,
            channel_type="discord",
            copy=_DISCORD_COPY,
            title_display=_safe_discord_text,
        )
        self.pickers = self._controller.pickers
        self._binder = self._controller.binder
        self._expectations = self._binder.expectations
        self._bind_lock = self._binder.lock

    @property
    def dashboard_state(self) -> object | None:
        return self._controller.dashboard_state

    @dashboard_state.setter
    def dashboard_state(self, state: object | None) -> None:
        self._controller.dashboard_state = state

    def _push_slots(self) -> None:
        self._controller.push_slots()

    def reconfigure(self, allowed_user_ids: set[str], owner_id: object = "") -> None:
        """Re-derive ``owner_id`` from a reloaded ``discord.owner_id`` and allow-list.

        The copy of the allow-list that decides who may list dashboard sessions,
        so it moves with the dispatcher's roster on the same reload: an operator
        who adds a second identity without naming an owner, or who removes the
        named owner from the allow-list, loses ``!sessions`` immediately, not at
        the next restart. See :func:`~kiro_crew.discord.transport.resolve_owner_id`;
        with no owner, ``is_owner`` refuses everyone.
        """
        configured = owner_id if isinstance(owner_id, str) else ""
        self.owner_id = resolve_owner_id(configured, allowed_user_ids)
        if configured and not self.owner_id:
            logger.warning(
                "discord: owner_id is not in allowed_user_ids, so nobody is the owner "
                "and owner-only commands are refused"
            )

    def is_owner(self, user_id: str) -> bool:
        return bool(self.owner_id) and user_id == self.owner_id

    @staticmethod
    def link_for(channel_id: str) -> ChannelLink:
        return ChannelLink(channel_type="discord", channel_id=channel_id)

    def resolve_inbound(self, channel_id: str) -> InboundResolution:
        """Resolve this channel's inbound owner, keeping "none" and "many" apart."""
        return self._binder.resolve_inbound(self.link_for(channel_id))

    def resumed_session(self, channel_id: str) -> str | None:
        """Exactly one inbound-enabled binding, failing closed on duplicates."""
        return self._binder.resumed_session(self.link_for(channel_id))

    async def leave_resumed_session(self, channel_id: str) -> str | None:
        """Drop this channel's resumed binding; raise ResumeReleaseError if not durable."""
        released = await self._binder.release(channel_id, self.link_for(channel_id), self._title_of)
        if released is not None:
            self._push_slots()
        return released

    async def route(self, channel_id: str, user_id: str) -> RoutingDecision:
        """Decide where one inbound message runs, or why it does not run at all.

        A tied conversation runs only the owner's messages: in a shared thread, or
        under a link made before ties became owner-only, anyone else would run
        turns in the owner's session. A non-owner gets one generic refusal for
        any decision that says something, so it names no session title, and a
        refusal the binder owes stays owed for the owner.
        """
        link = self.link_for(channel_id)
        resolution = self._binder.resolve_inbound(link)
        owner = self.is_owner(user_id)
        if (resolution.key is not None or resolution.ambiguous) and not owner:
            sel().log_api_access(
                caller=user_id,
                operation="discord.session_resume_route",
                outcome="denied",
                source="discord",
            )
            return RoutingDecision(refusal=_ROUTE_OWNER_REFUSAL, observed=resolution)
        decision = await self._binder.route(channel_id, link, self._title_of)
        if not owner and decision_says_anything(decision):
            sel().log_api_access(
                caller=user_id,
                operation="discord.session_resume_route",
                outcome="denied",
                source="discord",
            )
            return RoutingDecision(refusal=_ROUTE_OWNER_REFUSAL, observed=resolution)
        return decision

    async def settle(self, channel_id: str, decision: RoutingDecision) -> None:
        """Apply a delivered refusal, with version and live-owner guards."""
        await self._binder.settle(channel_id, self.link_for(channel_id), decision)

    async def _title_of(self, session_key: str) -> str:
        """The stored title for *session_key*, read off-loop, with a stable fallback."""
        return await asyncio.to_thread(session_title_of, self.conv_log, session_key, "discord")

    async def show_picker(
        self,
        client: "DiscordClient",
        user_id: str,
        channel_id: str,
        query: str = "",
        native_key: str = "",
    ) -> None:
        is_owner = self.is_owner(user_id)
        surface = _DiscordResumeSurface(client, channel_id)
        key = suggested_key(query)
        choices: tuple[SessionChoice, ...] | None = None
        if key is not None:
            # A picked suggestion names its session by key: offer that session
            # alone, and only if it is still one the picker would list. The key
            # is internal, so the picker's copy is written as for no query.
            query, choices = "", ()
            if is_owner and self.conv_log is not None:
                try:
                    listed, _total, _note = await resolve_session_choices(
                        self.conv_log,
                        "",
                        _safe_discord_text,
                        limit=sys.maxsize,
                        sessions=self.sessions,
                        native_key=native_key,
                    )
                except Exception:
                    logger.exception("discord sessions: history listing failed")
                    await surface.say("⚠ Recent sessions are unavailable.")
                    return
                choices = tuple(c for c in listed if c.key == key)
        await self._controller.show_picker(
            surface,
            caller=user_id,
            picker_owner=_picker_owner(user_id, channel_id),
            is_owner=is_owner,
            query=query,
            native_key=native_key,
            choices=choices,
            still_owner=lambda: self.is_owner(user_id),
        )

    async def show_bot_picker(
        self,
        client: "DiscordClient",
        user_id: str,
        channel_id: str,
        query: str = "",
        native_key: str = "",
    ) -> None:
        """``!bot``: offer the Bots' own threads, or connect the one *query* names.

        A pick binds exactly as a ``!sessions`` pick does (same owner gate, same
        signed mirror row, same replay). A query naming one Bot binds it at once.
        """
        is_owner = self.is_owner(user_id)
        key = suggested_key(query)
        choices = (
            await self._offerable_bot_choices("" if key is not None else query) if is_owner else ()
        )
        if key is not None:
            # A picked suggestion names its Bot thread by key, so it binds that
            # one thread even when its title was shortened for display.
            choices = tuple(c for c in choices if c.key == key)
        posted = await self._controller.show_picker(
            _DiscordBotSurface(client, channel_id),
            caller=user_id,
            picker_owner=_picker_owner(user_id, channel_id),
            is_owner=is_owner,
            # The key is internal, so the picker's copy is written as for no query.
            query="" if key is not None else query,
            choices=choices,
            still_owner=lambda: self.is_owner(user_id),
        )
        if posted is None or not query.strip() or len(choices) != 1:
            return
        nonce, message_id = posted
        await self._commit(
            client,
            user_id=user_id,
            channel_id=channel_id,
            message_id=message_id,
            nonce=nonce,
            index=0,
            native_key=native_key,
        )

    async def suggestions(
        self, command: str, user_id: str, query: str, *, native_key: str, limit: int
    ) -> tuple[SessionChoice, ...]:
        """Type-ahead matches for ``/sessions`` or ``/bot``: the owner's alone.

        The same lists the two pickers offer, so a suggestion is never a session
        the picker would refuse to show. Empty for anyone but the owner. WHERE the
        titles may be shown (a DM only) is the caller's check.
        """
        if not self.is_owner(user_id) or self.conv_log is None:
            return ()
        if command == "bot":
            found = (await self._offerable_bot_choices(query))[:limit]
        else:
            listed, _total, _note = await resolve_session_choices(
                self.conv_log,
                query,
                _safe_discord_text,
                limit=limit,
                sessions=self.sessions,
                native_key=native_key,
            )
            found = tuple(listed)
        if not self.is_owner(user_id):
            # Asked again after the reads: a reload may have named another owner.
            return ()
        sel().log_api_access(
            caller=user_id,
            operation="discord.sessions_data_access",
            outcome="allowed",
            source="discord",
            resources=f"{len(found)} {command} suggestions read",
        )
        return found

    async def _offerable_bot_choices(self, query: str) -> tuple[SessionChoice, ...]:
        """:meth:`_bot_choices`, keeping only threads that have a transcript.

        A thread opened but never written to has no transcript, and the commit
        refuses a pick with none, so it is not offered either.
        """
        choices = self._bot_choices(query)
        if not choices or self.conv_log is None:
            return choices
        has_log = self.conv_log.has_log
        return tuple([c for c in choices if await asyncio.to_thread(has_log, c.key)])

    def _bot_choices(self, query: str) -> tuple[SessionChoice, ...]:
        """Each Bot's own thread open on the dashboard, filtered by *query*.

        Only a LIVE thread is offered. The Bots page is the one route that mints
        or reopens a Bot's thread, re-checking its binding as it does, and a Bot's
        session-control and ledger calls resolve through that live slot, so a
        dormant thread is left for that page to open rather than revived here.
        """
        from kiro_crew.dashboard.chat_utils import slot_history_key
        from kiro_crew.dashboard.slot_ownership import is_member_thread

        state = self.dashboard_state
        if state is None:
            return ()
        wanted = " ".join(fold_text(query).split())
        found: list[SessionChoice] = []
        for slot in list(cast("DashboardState", state)._slots.values()):
            if not is_member_thread(slot):
                continue
            label = " ".join(str(slot.display_title or slot.agent or "").split())
            if wanted and wanted not in fold_text(f"{label} {slot.agent}"):
                continue
            found.append(
                SessionChoice(slot_history_key(slot), _safe_discord_text(label, TITLE_LIMIT))
            )
        return tuple(sorted(found, key=lambda choice: choice.title.casefold()))

    async def choose(
        self,
        client: "DiscordClient",
        interaction: "DiscordInteraction",
        custom_id: str,
        native_key: str = "",
    ) -> None:
        nonce, index = self._parse_choice(custom_id)
        await self._commit(
            client,
            user_id=interaction.user_id,
            channel_id=interaction.channel_id,
            message_id=interaction.message_id,
            nonce=nonce,
            index=index,
            native_key=native_key,
        )

    async def _commit(
        self,
        client: "DiscordClient",
        *,
        user_id: str,
        channel_id: str,
        message_id: str,
        nonce: str,
        index: int,
        native_key: str,
    ) -> None:
        """Bind the choice *index* of picker *nonce* posted as *message_id*, and replay."""
        # The binding this press creates records the presser as the peer the DM
        # was admitted for. A picker press is only honoured in a DM, and the
        # controller refuses everyone but the single configured owner before it
        # writes, so the peer recorded is the owner whose own DM this is. The
        # dashboard session being resumed has a ``chat-*`` key that names no
        # principal, and a Discord DM channel id cannot be tested against the user
        # roster, so the per-send recipient check reads this record -- signed for
        # the chosen session by the controller's pick commit, under a MAC only the
        # gateway can mint, and checked against the pairing the dispatcher stored
        # from this very press on its authorized interaction path -- to admit the
        # dashboard's later replies into this DM. Equality ignores it, so the
        # occupancy and rollback comparisons the controller makes are unchanged.
        link = ChannelLink(
            channel_type="discord",
            channel_id=channel_id,
            principal=user_id or None,
        )
        choice = await self._controller.choose(
            _DiscordResumeSurface(client, channel_id),
            caller=user_id,
            picker_owner=_picker_owner(user_id, channel_id),
            is_owner=self.is_owner(user_id),
            message_id=message_id,
            nonce=nonce,
            index=index,
            link=link,
            replace_outbound_keys=same_bucket_origin_keys(self.sessions, link, native_key),
            still_owner=lambda: self.is_owner(user_id),
        )
        if choice is not None:
            await self._replay(
                client, channel_id, choice.key, still_owner=lambda: self.is_owner(user_id)
            )

    @staticmethod
    def _parse_choice(custom_id: str) -> tuple[str, int]:
        """Parse ``s:<nonce>:<index>`` without resolving the shared picker.

        ASCII digits only: ``"²".isdigit()`` is True while ``int("²")`` raises.
        """
        parts = custom_id.split(":")
        if len(parts) != 3 or parts[0] != "s" or not (parts[2].isascii() and parts[2].isdigit()):
            return "", -1
        return parts[1], int(parts[2])

    async def _replay(
        self,
        client: "DiscordClient",
        channel_id: str,
        session_key: str,
        *,
        still_owner: Callable[[], bool],
    ) -> None:
        """Replay the last messages of *session_key*, stopping once *still_owner* says no."""
        if self.conv_log is None:
            return
        try:
            messages = await asyncio.to_thread(
                self.conv_log.recent,
                session_key,
                _REPLAY_MESSAGES,
                {"user", "assistant"},
            )
        except Exception:
            logger.exception("discord resume: failed to read transcript context")
            return

        for message in messages:
            role = message.get("role", "")
            raw_content = str(message.get("content") or "")
            if role == "assistant":
                raw_content = sanitize_channel_replay_text(raw_content)
            content = await _replay_preview(
                raw_content, _REPLAY_TEXT_LIMIT, reserve=_REPLAY_RESERVE
            )
            if role not in {"user", "assistant"} or not content:
                continue
            if not still_owner():
                # A reload named another owner since the pick: replay no more.
                return
            icon = "🧑" if role == "user" else "🤖"
            try:
                # The icon gets its OWN line: on the body's first line it would
                # sit in front of a fence opener, which must start the line, so a
                # replayed code block would render as literal backticks however
                # carefully the body was split.
                await client.send_message(channel_id, f"{icon}\n{content}")
            except Exception:
                logger.debug("discord resume: context replay failed", exc_info=True)
