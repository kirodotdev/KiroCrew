"""Teams' half of session resume: an Adaptive Card picker over the shared core.

Every decision — which sessions are offerable, the picker nonce/TTL/owner scoping, the
binding-conflict rules, and the inbound routing + settlement state machine — lives in
:mod:`kiro_crew.messaging.session_resume`, shared with Discord. This module is only what
is Teams-shaped:

* the picker is an Adaptive Card whose ``Action.Submit`` returns as an ordinary
  ``message`` activity (the same mechanism tool approval and ``[OPTIONS:]`` chips use,
  so it needs no ``invoke`` handler the fast-ack ingress has no room for);
* Teams' own display redaction, and its ``/sessions`` / ``/unlink`` spellings;
* the conversation address, bound at construction so no id type reaches the core.

**Owner-only.** Teams' allow-list routinely holds several people, and a dashboard
session is the OPERATOR's whole working transcript — so only the channel owner lists
and attaches: ``teams.owner_id`` when it is set, else the single allow-listed identity,
the same owner approvals use. With several and none named, listing is refused rather
than letting any allow-listed member enumerate and attach to the operator's chats.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Callable

from kiro_crew.messaging.driver import sanitize_channel_replay_text
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.messaging.renderer import _default_redactor
from kiro_crew.messaging.session_resume import ResumeReleaseError  # noqa: F401  (re-export)
from kiro_crew.messaging.session_resume import (
    PICKER_LIMIT,
    InboundResolution,
    ResumeCopy,
    RoutingDecision,
    SessionChoice,
    SessionResumeController,
    decision_says_anything,
    same_bucket_origin_keys,
    session_title_of,
)
from kiro_crew.messaging.split import (
    repaired_for_delivery,
    split_markdown_safe,
)
from kiro_crew.sel import sel
from kiro_crew.teams.cards import resolved_card, session_picker_card
from kiro_crew.teams.client import TEAMS_MAX_TEXT, TeamsSendError
from kiro_crew.teams.renderer import _display_safe
from kiro_crew.teams.transport import TeamsTransport

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.history import ConversationLog
    from kiro_crew.session import SessionManager
    from kiro_crew.teams.client import TeamsClient

logger = logging.getLogger(__name__)

#: How Teams spells the commands the shared refusals point at. "conversation" (not
#: "channel") because a Teams personal chat is not a channel.
_TEAMS_COPY = ResumeCopy(
    sessions_command=TeamsTransport.sessions_command, unlink_command="/unlink"
)

#: Transcript entries replayed after a resume, so the user sees where they left off.
_REPLAY_MESSAGES = 5
_ROUTE_OWNER_REFUSAL = (
    "🔒 This conversation is tied to the owner's dashboard session, and only the "
    "owner's messages run there. Your message was NOT processed."
)
#: Per-entry budget. Well under the Teams text cap so the icon line and the truncation
#: marker still fit, and small enough that five entries do not bury the picker.
_REPLAY_TEXT_LIMIT = 1800
_REPLAY_TRUNCATED = "\n… (truncated)"


def _safe_teams_text(text: str, max_chars: int) -> str:
    """Redact for Teams' rendering, then budget. Redaction FIRST, always.

    Truncating first can split a credential into a form the scanner does not match,
    which is the one ordering that turns a display-safety helper into a leak.
    """
    return _display_safe(text)[:max_chars]


class _TeamsResumeSurface:
    owner_refusal = (
        "🔒 `/sessions` is owner-only: `teams.owner_id`, or the only "
        "`teams.allowed_emails` entry when that setting is empty — a dashboard "
        "session is the operator's own transcript, so it is not listable on a "
        "shared allow-list."
    )
    choice_owner_refusal = "session resume is owner-only"
    choice_expired = "this list expired — run `/sessions` again"
    choice_missing = "that session is no longer available"
    choice_expectation_failed = (
        "couldn't save which session this conversation is linked to, so it "
        "was NOT resumed — run `/sessions` to try again"
    )
    choice_claim_lost = (
        "another session just connected here — run `/unlink`, then "
        "`/sessions` to resume this one"
    )
    choice_binding_failed = "couldn't resume that session — run `/sessions` to try again"

    def __init__(
        self,
        client: "TeamsClient",
        conversation_id: str,
        service_url: str,
    ) -> None:
        self.client = client
        self.conversation_id = conversation_id
        self.expectation_id = conversation_id
        self.service_url = service_url

    def display_safe(self, text: str, max_chars: int) -> str:
        return _safe_teams_text(text, max_chars)

    def no_choices(self, query: str) -> str:
        normalized = " ".join(query.casefold().split())
        if normalized:
            label = _safe_teams_text(" ".join(query.split()), 100)
            return (
                f"No sessions matched “{label}”. Try fewer words, or run "
                f"`/sessions` to see up to {PICKER_LIMIT} recent sessions."
            )
        return "No recent sessions."

    def picker_heading(self, query: str, total: int) -> str:
        return _picker_heading(query, total, " ".join(query.casefold().split()))

    def choice_success(self, choice: SessionChoice) -> str:
        return f"resumed “{choice.title}” — `/unlink` to come back"

    async def post_picker(
        self,
        heading: str,
        nonce: str,
        choices: tuple[SessionChoice, ...],
    ) -> str:
        try:
            message_id = await self.client.send_card(
                self.conversation_id,
                session_picker_card(prompt=heading, choices=choices, nonce=nonce),
                self.service_url,
            )
            return message_id or ""
        except TeamsSendError:
            logger.warning("Teams resume: picker card delivery failed", exc_info=True)
            await self.say("⚠️ Couldn't show the session list. Try `/sessions` again.")
            return ""

    async def settle_picker(self, message_id: str, text: str) -> bool:
        try:
            return bool(
                await self.client.update_card(
                    self.conversation_id,
                    message_id,
                    resolved_card(title="Sessions", outcome=text),
                    self.service_url,
                )
            )
        except TeamsSendError:
            logger.debug("Teams resume: picker settle failed", exc_info=True)
            return False

    async def say(self, text: str) -> None:
        try:
            await self.client.send_message(self.conversation_id, text, self.service_url)
        except TeamsSendError:
            logger.warning("Teams resume: notice delivery failed", exc_info=True)


class TeamsSessionResume:
    """Lists dashboard + same-chat native sessions and binds one to Teams."""

    def __init__(
        self,
        sessions: "SessionManager",
        conv_log: "ConversationLog | None",
        allowed_emails: set[str],
        owner_id: object = "",
    ) -> None:
        self.sessions = sessions
        self.conv_log = conv_log
        # Owner-only, for the reason in the module docstring.
        self._allowed: frozenset[str] = frozenset()
        self._owner_setting: object = ""
        self.reconfigure(allowed_emails, owner_id)
        self._controller = SessionResumeController(
            sessions,
            conv_log,
            channel_type="teams",
            copy=_TEAMS_COPY,
            title_display=_safe_teams_text,
        )
        self.pickers = self._controller.pickers
        self._binder = self._controller.binder
        self._expectations = self._binder.expectations

    @property
    def dashboard_state(self) -> object | None:
        return self._controller.dashboard_state

    # ── live config ───────────────────────────────────────────────────────
    @dashboard_state.setter
    def dashboard_state(self, state: object | None) -> None:
        self._controller.dashboard_state = state

    def reconfigure(self, allowed_emails: set[str], owner_id: object = "") -> None:
        """Take a reloaded ``teams.owner_id`` and allow-list.

        The third copy of the allow-list (transport, dispatcher, here) and the
        one that decides who may list dashboard sessions, so it has to move with
        the other two: an operator who adds a second identity without naming an
        owner must lose ``/sessions`` immediately, not at the next restart.
        """
        self._allowed = frozenset(allowed_emails)
        self._owner_setting = owner_id

    @property
    def owner_id(self) -> str:
        """The allow-listed identity that is the owner, or ``""`` for nobody."""
        # Imported here: ``messaging.commands`` reaches the cron and taskrunner stack.
        from kiro_crew.messaging.commands import channel_owner

        return channel_owner(self._allowed, owner=self._owner_setting) or ""

    # ── identity + addressing ─────────────────────────────────────────────
    def is_owner(self, *identities: str) -> bool:
        """Whether the sender is allow-listed and is the owner approvals use.

        One of *identities* must be on the live allow-list (the owner setting admits
        nobody) and one must match ``teams.owner_id``, else the only allow-listed
        identity (:func:`~kiro_crew.messaging.commands.is_channel_owner`). The caller
        passes every form Teams attests, so an owner named by UPN still matches a
        sender admitted on the AAD object id.
        """
        # Imported here: ``messaging.commands`` reaches the cron and taskrunner stack.
        from kiro_crew.messaging.commands import is_channel_owner

        return any(i.strip().lower() in self._allowed for i in identities) and is_channel_owner(
            identities, owner=self._owner_setting, allowed=self._allowed
        )

    @staticmethod
    def link_for(conversation_id: str) -> ChannelLink:
        return ChannelLink(channel_type="teams", channel_id=conversation_id)

    # ── shared-core delegation ────────────────────────────────────────────
    def resolve_inbound(self, conversation_id: str) -> InboundResolution:
        return self._binder.resolve_inbound(self.link_for(conversation_id))

    def resumed_session(self, conversation_id: str) -> str | None:
        return self._binder.resumed_session(self.link_for(conversation_id))

    async def route(self, conversation_id: str, identities: tuple[str, ...]) -> RoutingDecision:
        """Where one inbound message runs, or the refusal that stops it running.

        A bound conversation runs only the owner's messages (*identities* are every
        form Teams attests for the sender): a binding made while someone else was
        the owner stops at the next message once ``teams.owner_id`` or the roster
        moves. A non-owner gets one generic refusal for any decision that says
        something, so it names no session title, and a refusal the binder owes
        stays owed for the owner.
        """
        link = self.link_for(conversation_id)
        resolution = self._binder.resolve_inbound(link)
        owner = self.is_owner(*identities)
        if (resolution.key is not None or resolution.ambiguous) and not owner:
            sel().log_api_access(
                caller=next((identity for identity in identities if identity), "unknown"),
                operation="teams.session_resume_route",
                outcome="denied",
                source="teams",
            )
            return RoutingDecision(refusal=_ROUTE_OWNER_REFUSAL, observed=resolution)
        decision = await self._binder.route(conversation_id, link, self._title_of)
        if not owner and decision_says_anything(decision):
            sel().log_api_access(
                caller=next((identity for identity in identities if identity), "unknown"),
                operation="teams.session_resume_route",
                outcome="denied",
                source="teams",
            )
            return RoutingDecision(refusal=_ROUTE_OWNER_REFUSAL, observed=resolution)
        return decision

    async def settle(self, conversation_id: str, decision: RoutingDecision) -> None:
        await self._binder.settle(conversation_id, self.link_for(conversation_id), decision)

    async def leave_resumed_session(self, conversation_id: str) -> str | None:
        """Drop this conversation's resumed binding, or raise ResumeReleaseError."""
        released = await self._binder.release(
            conversation_id, self.link_for(conversation_id), self._title_of
        )
        if released is not None:
            self._controller.push_slots()
        return released

    async def _title_of(self, session_key: str) -> str:
        """The stored title for *session_key*, read off-loop, with a stable fallback."""
        return await asyncio.to_thread(session_title_of, self.conv_log, session_key, "teams")

    # ── the picker ────────────────────────────────────────────────────────
    async def show_picker(
        self,
        client: "TeamsClient",
        identity: str,
        conversation_id: str,
        service_url: str,
        query: str = "",
        native_key: str = "",
        identities: tuple[str, ...] = (),
    ) -> None:
        """Post the session picker, or say why there is nothing to post.

        *identities* are every form Teams attests for the sender, for the owner
        check; empty checks *identity* alone.
        """
        await self._controller.show_picker(
            _TeamsResumeSurface(client, conversation_id, service_url),
            caller=identity or "unknown",
            picker_owner=identity,
            is_owner=self.is_owner(*(identities or (identity,))),
            still_owner=lambda: self.is_owner(*(identities or (identity,))),
            query=query,
            native_key=native_key,
        )

    async def choose(
        self,
        client: "TeamsClient",
        identity: str,
        conversation_id: str,
        service_url: str,
        activity_id: str,
        nonce: str,
        index: int,
        native_key: str = "",
        identities: tuple[str, ...] = (),
    ) -> None:
        """Resolve a picker press: bind the chosen session, or say why not.

        *identities* are as for :meth:`show_picker`.
        """
        link = self.link_for(conversation_id)
        choice = await self._controller.choose(
            _TeamsResumeSurface(client, conversation_id, service_url),
            caller=identity or "unknown",
            picker_owner=identity,
            is_owner=self.is_owner(*(identities or (identity,))),
            still_owner=lambda: self.is_owner(*(identities or (identity,))),
            message_id=activity_id,
            nonce=nonce,
            index=index,
            link=link,
            replace_outbound_keys=same_bucket_origin_keys(self.sessions, link, native_key),
        )
        if choice is not None:
            await self._replay(
                client,
                conversation_id,
                service_url,
                choice.key,
                still_owner=lambda: self.is_owner(*(identities or (identity,))),
            )

    async def _replay(
        self,
        client: "TeamsClient",
        conversation_id: str,
        service_url: str,
        session_key: str,
        *,
        still_owner: Callable[[], bool],
    ) -> None:
        """Replay the last messages, stopping once *still_owner* says no."""
        if self.conv_log is None:
            return
        try:
            messages = await asyncio.to_thread(
                self.conv_log.recent, session_key, _REPLAY_MESSAGES, {"user", "assistant"}
            )
        except Exception:
            logger.exception("Teams resume: failed to read transcript context")
            return
        for message in messages:
            role = message.get("role", "")
            if role not in {"user", "assistant"}:
                continue
            raw = str(message.get("content") or "")
            if role == "assistant":
                # Strip the protocol framing a stored assistant turn can carry, so a
                # steering marker is never replayed as if the assistant had said it.
                raw = sanitize_channel_replay_text(raw)
            content = await asyncio.to_thread(_replay_preview, raw)
            if not content:
                continue
            if not still_owner():
                return
            icon = "🧑" if role == "user" else "🤖"
            try:
                # The icon gets its OWN line: on the body's first line it would sit in
                # front of a fence opener, which must start the line, so a replayed code
                # block would render as literal backticks however carefully it was split.
                await client.send_message(conversation_id, f"{icon}\n{content}", service_url)
            except TeamsSendError:
                logger.debug("Teams resume: context replay failed", exc_info=True)


def _replay_preview(raw: str) -> str:
    """One transcript entry, display-safe and budgeted at a fence boundary.

    Split with the shared fence-safe splitter rather than sliced, so a preview cannot
    end inside a code fence and leave the rest of the message rendering as code.

    No redactor here, deliberately: only ``chunks[0]`` is kept and truncated, so no
    key can straddle two delivered messages -- there is no seam to grade. And a
    credential-aware cut may DECLINE to cut, answering with the whole body as one
    chunk, which would blow the preview's own budget once ``chunks[0]`` is kept.
    ``safe`` is already display-redacted by ``_display_safe`` (a
    ``redact_for_display`` wrapper), but ``redact_for_display`` does not collapse
    whitespace, so ``AKIA\\nIOSFODNN7EXAMPLE`` survives it and a cut at that newline
    would leave the prefix in the kept ``chunks[0]``. Route the body through
    ``repaired_for_delivery`` first (it never declines, unlike a credential-aware
    cut): it returns a collapse fixed point safe to cut at any budget when a cut
    would rejoin a key, and ``None`` when the body is already safe -- so the kept
    prefix carries no completable credential tail. The measurement split threads
    the redactor so the universal gate sees it guarded; delivery is the final
    no-redactor slice of the graded body.
    """
    safe = _display_safe(raw).strip()
    if not safe:
        return ""
    budget = min(_REPLAY_TEXT_LIMIT, TEAMS_MAX_TEXT) - len(_REPLAY_TRUNCATED)
    graded = repaired_for_delivery(
        safe,
        split_markdown_safe(safe, budget),
        _default_redactor,
        lambda r: split_markdown_safe(r, budget, redactor=_default_redactor),
    )
    chunks = (
        split_markdown_safe(graded, budget)
        if graded is not None
        else split_markdown_safe(safe, budget)
    )
    if not chunks:
        return ""
    return chunks[0] + (_REPLAY_TRUNCATED if len(chunks) > 1 else "")


def _picker_heading(query: str, total: int, normalized: str) -> str:
    """The line above the choices, saying what was searched and how much was cut."""
    shown = min(total, PICKER_LIMIT)
    if normalized:
        label = _safe_teams_text(" ".join(query.split()), 100)
        if total > PICKER_LIMIT:
            summary = f"Showing {PICKER_LIMIT} of {total} matching sessions"
        else:
            summary = f"Showing {shown} matching session{'s' if shown != 1 else ''}"
        return (
            f"🔎 **Session search**\n{summary} for “{label}”, ranked over "
            "titles and message content.\nChoose one to continue here; `/unlink` comes back."
        )
    if total > PICKER_LIMIT:
        summary = f"Showing {PICKER_LIMIT} of {total} most recent sessions."
    else:
        summary = f"Showing {shown} most recent session{'s' if shown != 1 else ''}."
    return (
        f"🧵 **Recent sessions**\n{summary}\nChoose one to continue here; " "`/unlink` comes back."
    )


__all__ = ["ResumeReleaseError", "RoutingDecision", "SessionChoice", "TeamsSessionResume"]
