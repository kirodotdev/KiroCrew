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
from kiro_crew.dashboard.session_control_parts.target_authorization import (
    owner_dm_refusal,
)
from kiro_crew.messaging.link import CHAT_TYPE_DIRECT, ChannelLink, parse_session_key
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
    "This Conductor chat was started by a schedule or workflow, so it was not "
    "linked to Slack. Start a new dashboard Conductor chat and choose "
    "Slack \u00b7 Direct Message there."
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


def canonical_channel_link(
    state: DashboardState, session_key: str, candidate: ChannelLink
) -> ChannelLink:
    """Give a Webex direct-room candidate its conversation's room id.

    Webex resolves a ``user:<email>`` target to the email because its send path
    opens the 1:1 space by ``toPersonEmail``. The session's origin link records
    that same conversation by its opaque room id, so an email-shaped candidate
    never compares equal to it. A Webex direct session key already carries the
    person's email (``webex:<agent>:direct:<email>``), which is the transport's
    own identity record; when that email is the candidate's, the origin link
    supplies the room id. Any other email stays as-is and is refused by the
    caller's origin comparison. No parallel identity store is introduced.
    """
    if not isinstance(candidate, ChannelLink) or candidate.channel_type != "webex":
        return candidate
    email = str(candidate.channel_id or "").lower()
    if "@" not in email:
        return candidate
    parsed = parse_session_key(session_key)
    if (
        parsed is None
        or parsed.surface != "webex"
        or parsed.chat_type != CHAT_TYPE_DIRECT
        or len(parsed.scope) != 1
        or parsed.scope[0].lower() != email
    ):
        return candidate
    sessions = getattr(state, "sessions", None)
    origin = sessions.get_origin_link(session_key) if sessions is not None else None
    if (
        not isinstance(origin, ChannelLink)
        or origin.channel_type != "webex"
        or not origin.channel_id
    ):
        return candidate
    return ChannelLink(
        "webex",
        channel_id=origin.channel_id,
        thread_id=candidate.thread_id,
        principal=candidate.principal,
        admission=candidate.admission,
    )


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
        if candidate is not None:
            candidate = canonical_channel_link(state, session_key, candidate)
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
        else "a Conductor chat already linked to the owner's Slack DM asked for another destination"
        if code == "conductor_already_on_owner_dm"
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


def _conductor_link_refusal(
    state: DashboardState,
    slot: Any,
    requested: tuple[bool, str, str],
) -> str:
    fresh_owner_dm_anchor, requested_channel, requested_thread = requested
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
        if owner_dm_refusal(state, slot):
            return "conductor_already_mirrored"
        same_thread = bool(requested_thread) and str(requested_thread) == str(existing_ts)
        same_channel = requested_channel in ("", "dm") or str(requested_channel) == str(
            existing_chan
        )
        if (requested_thread and same_thread and same_channel) or (
            not requested_thread and requested_channel in ("", "dm")
        ):
            return ""
        # The existing link is the verified owner DM and another destination
        # was asked for. Its own code: the client cannot tell this link from a
        # legacy one by its label, and "unlink first" would cut worker control.
        return "conductor_already_on_owner_dm"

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
        # on another surface. The dashboard maps this code to its own localized
        # text; the message here is for API callers.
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
    if code == "conductor_already_on_owner_dm":
        return SlackLinkError(
            409,
            code,
            "This Conductor chat is already connected to your Slack DM, and that "
            "connection stays. The other Slack destination was not linked.",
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
            "\U0001f50c _Not linked: this Conductor chat was started by a "
            "schedule or workflow. Start a new dashboard Conductor chat and "
            "choose Slack \u00b7 Direct Message there._"
        )
    if code == "conductor_already_mirrored":
        return (
            "\U0001f50c _Not linked: this Conductor chat already lives on another "
            "surface. Unlink it there or start a new dashboard Conductor chat._"
        )
    if code == "conductor_already_on_owner_dm":
        return (
            "\U0001f50c _Not linked: this Conductor chat is already connected to "
            "your Slack DM._"
        )
    return "\U0001f50c _Not linked: a Conductor chat links to Slack only in your Slack DM._"
