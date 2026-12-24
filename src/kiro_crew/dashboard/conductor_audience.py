"""The one-audience rule for a Crew Mode (Conductor) chat.

A Conductor dispatches to its workers through session control. Once its chat is
mirrored to a channel, a thread, or another surface, those gates refuse it as a
mirrored caller unless the link is the gateway's own owner-DM anchor. Both the
Slack link path (``chat_slack``) and the non-Slack mirror path (``chat_mirror``)
ask this module before they create a DM, post an anchor, or write a binding, so
the two cannot disagree about which audience a Conductor may have.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from kiro_crew import crew_mode
from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key
from kiro_crew.dashboard.session_control_parts.caller_access import (
    UNATTENDED_SLOT_PREFIXES,
)
from kiro_crew.messaging.link import SLACK_NAMESPACE, ChannelLink
from kiro_crew.owner_dm_mark import verify_owner_dm_mark
from kiro_crew.sel import sel

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.chat_slack import SlackLinkError
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)


CONDUCTOR_ALREADY_MIRRORED_MESSAGE = (
    "This Conductor chat already lives on another surface. Unlink it there or "
    "start a new dashboard Conductor chat before linking another surface."
)

# Unattended tabs have no owner-DM exception to use, so the other-surface
# wording would send the reader looking for a link that does not exist.
CONDUCTOR_UNATTENDED_MESSAGE = (
    "This Conductor runs in a scheduled or automated tab, not your own dashboard "
    "tab. It cannot use the owner-DM Slack exception, so linking it would stop it "
    "managing workers. Run the Conductor in your own dashboard tab to link Slack."
)


class _ConductorAudienceRefused(Exception):
    """The link would give a Conductor a second audience."""


def conductor_mode_active(slot: Any) -> bool:
    """Whether *slot* runs Crew Mode (including a custom conductor stamp)."""
    return crew_mode.runs_crew_mode(
        getattr(slot, "agent", ""),
        getattr(slot, "agent_kind", ""),
        getattr(slot, "mode", ""),
        getattr(slot, crew_mode.STAMP_FIELD, ""),
    )


def conductor_has_slack_audience(state: DashboardState, slot: Any, session_key: str) -> bool:
    """Whether a Crew Mode slot already has a Slack thread bound.

    The mirror path uses this before target resolution, which can create a
    Discord DM: a Conductor that already lives on Slack must be refused before
    that side effect. A channel-born slot has no Slack thread to check.
    """
    if not conductor_mode_active(slot):
        return False
    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return True
    try:
        return bool(sessions.get_slack_link(session_key)[0])
    except Exception:
        logger.debug("mirror-link: could not read the Slack binding", exc_info=True)
        return True


def conductor_second_audience(
    state: DashboardState,
    slot: Any,
    session_key: str,
    *,
    adding_slack: bool,
    candidate: ChannelLink | None = None,
) -> bool:
    """Whether this binding would give a Crew Mode slot a second audience.

    One Conductor gets exactly one audience: its origin, its outbound mirror, or
    its Slack owner-DM thread. The caller holds the session map's ``batched_save``
    critical section across this check AND its write, so the other commit path
    cannot land in between. *adding_slack* selects the Slack commit; otherwise
    *candidate* is the non-Slack mirror being claimed. An existing mirror is
    replaced by a mirror, so only a Slack thread makes that a second audience.
    """
    if not conductor_mode_active(slot):
        return False
    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return True
    try:
        if sessions.get_slack_link(session_key)[0]:
            return True
        if adding_slack:
            if getattr(slot, "channel_origin", False):
                return True
            return sessions.get_mirror_link(session_key) is not None
        if not getattr(slot, "channel_origin", False):
            return False
        origin = sessions.get_origin_link(session_key)
        return not (isinstance(origin, ChannelLink) and candidate == origin)
    except Exception:
        logger.debug("conductor audience: could not read the slot's bindings", exc_info=True)
        return True


def _audit_conductor_link_denial(
    session_key: str,
    operation: str,
    code: str = "conductor_needs_owner_dm",
    *,
    sel_fn: Any = None,
) -> None:
    """SEL record for a link refused because it would cut a Conductor off its workers.

    *sel_fn* is the audit sink the caller's module owns, so a test patching the
    original ``chat_slack.sel`` seam still observes the record.
    """
    error = (
        "a Conductor chat already lives on another surface"
        if code == "conductor_already_mirrored"
        else (
            "an unattended Conductor tab cannot use the owner-DM Slack exception"
            if code == "conductor_unattended"
            else "a Conductor chat links to Slack only in the owner's Slack DM"
        )
    )
    (sel_fn or sel)().log_api_access(
        caller=f"session={session_key}",
        operation=operation,
        outcome="denied",
        source=code,
        resources=f"session={session_key}",
        error=error,
    )


def _existing_owner_dm_link(state: DashboardState, slot: Any, session_key: str) -> bool:
    """Whether the slot's CURRENT Slack binding is the gateway's owner-DM anchor.

    A timestamp is not enough: a Conductor linked to a named channel before the
    owner-DM mark existed, or one carrying an explicit non-Slack mirror beside
    its Slack row, is still refused by session control. The mark is verified
    against the configured owner and the row's exact coordinates, and the row
    must be the only audience, exactly as ``judge_owner_dm`` reads it.
    """
    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return False
    try:
        thread, channel = sessions.get_slack_link(session_key)
        if not thread or not channel:
            return False
        # The owner-DM clause admits only a dashboard-born shape whose session
        # and transcript keys agree; anything else is another audience.
        if getattr(slot, "channel_origin", False):
            return False
        if session_key != slot_history_key(slot):
            return False
        mirror = sessions.get_mirror_link(slot_history_key(slot))
        if not (
            isinstance(mirror, ChannelLink)
            and mirror.channel_type == SLACK_NAMESPACE
            and str(mirror.thread_id or "") == str(thread)
            and str(mirror.channel_id or "") == str(channel)
        ):
            return False
        reader = getattr(sessions, "slack_owner_dm_mark", None)
        if not callable(reader):
            return False
        mark = reader(session_key)
        owner = getattr(state, "owner_id", None)
        if not isinstance(owner, str) or not owner:
            return False
        return verify_owner_dm_mark(session_key, str(channel), str(thread), owner, mark)
    except Exception:
        logger.debug("slack link: could not verify the owner-DM binding", exc_info=True)
        return False


def _conductor_link_refusal(state: DashboardState, slot: Any, fresh_owner_dm_anchor: bool) -> str:
    """The refusal code for linking *slot* here, or ``""`` when it is safe.

    Only a new anchor in the owner's own DM carries the owner-DM mark, the one
    Slack link the session-control gates admit for a mirrored caller. An
    existing binding is safe only when it is still that exact marked anchor;
    a legacy channel link is not made safe by a request for Direct Message.
    A conflicting audience is named before the destination is judged, so a
    Conductor already on another surface is not told to choose a DM it cannot
    use either. Unattended tabs are excluded first: their owner-DM exception
    does not exist, so opening a DM for one would only create the outage.
    """
    if not conductor_mode_active(slot):
        return ""
    session_key = effective_session_key(slot)

    # Session control refuses a cron/workflow tab as an unattended caller before
    # it reads the owner-DM mark (``_owner_dm_clauses``). The mark therefore
    # cannot restore dispatch for this tab; do not open a DM or save a link.
    if str(getattr(slot, "key", "")).startswith(UNATTENDED_SLOT_PREFIXES):
        return "conductor_unattended"

    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return "conductor_already_mirrored"

    # A request for a NEW link to a slot that already has one must not report
    # success in the old place. Only a verified owner-DM anchor may take the
    # idempotent already-linked path; every other existing binding is the
    # audience conflict, whatever destination was requested.
    try:
        existing_ts, existing_chan = sessions.get_slack_link(session_key)
    except Exception:
        logger.debug("slack link: could not read the slot's Slack binding", exc_info=True)
        return "conductor_already_mirrored"
    if existing_ts and existing_chan:
        return (
            ""
            if _existing_owner_dm_link(state, slot, session_key)
            else "conductor_already_mirrored"
        )

    # F3: a named channel or existing thread is not the only problem. Check
    # the origin and outbound mirror first so the first refusal is the real
    # one, not advice to pick a Direct Message that will also be refused.
    if getattr(slot, "channel_origin", False):
        return "conductor_already_mirrored"
    try:
        mirror_for = getattr(sessions, "get_mirror_link", None)
        if mirror_for is None:
            return "conductor_already_mirrored"
        if mirror_for(slot_history_key(slot)) is not None:
            return "conductor_already_mirrored"
    except Exception:
        logger.debug("slack link: could not read the slot's mirror", exc_info=True)
        return "conductor_already_mirrored"

    if not fresh_owner_dm_anchor:
        return "conductor_needs_owner_dm"
    return ""


def _conductor_link_error(code: str = "conductor_needs_owner_dm") -> SlackLinkError:
    """The HTTP refusal for :func:`_conductor_link_refusal`."""
    # Local import: chat_slack owns SlackLinkError and imports this module, so a
    # module-level import would be circular.
    from kiro_crew.dashboard.chat_slack import SlackLinkError

    if code == "conductor_unattended":
        # A distinct wire code: the caller must not be told that the tab lives
        # on another surface. The Connect row renders this server reason; the
        # signed-link path holds the prompt and shows the same explanation.
        return SlackLinkError(
            409,
            "conductor_unattended",
            CONDUCTOR_UNATTENDED_MESSAGE,
        )
    if code == "conductor_already_mirrored":
        return SlackLinkError(
            409,
            code,
            CONDUCTOR_ALREADY_MIRRORED_MESSAGE,
        )
    return SlackLinkError(
        409,
        "conductor_needs_owner_dm",
        "A Conductor chat can link to Slack only as a new thread in your Slack DM. "
        "Linked to a channel or an existing thread, it could not start or manage "
        "its workers. Choose Direct Message instead.",
    )


def _conductor_unlinked_note(code: str) -> str:
    """The courtesy note for a refused new anchor, matching the refusal."""
    if code == "conductor_unattended":
        return (
            "\U0001f50c _Not linked: this Conductor runs in a scheduled or "
            "automated tab, so it cannot use the owner-DM Slack exception. Run "
            "the Conductor in your own dashboard tab to link Slack._"
        )
    if code == "conductor_already_mirrored":
        return (
            "\U0001f50c _Not linked: this Conductor chat already lives on another "
            "surface. Unlink it there or start a new dashboard Conductor chat._"
        )
    return "\U0001f50c _Not linked: a Conductor chat links to Slack only in your Slack DM._"
