"""What a card held for a person carries, and what the person's yes is remembered for.

The deny-rule override card's fields and waivers, and, under Trust, the kinds one yes
covers for the rest of the session (``kiro_crew.dashboard.session_approvals``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.deny_override import (
    DENY_OVERRIDE_META_KEY,
    DenyOverrideOffer,
    deny_key_family,
    deny_key_note_label,
    deny_override_key_fields,
)
from kiro_crew.security.deny_scope import held_for_a_person

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import redact_credentials, redact_exfiltration_urls
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import _redact_display_text
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn

#: Card fields that offer a standing grant (``is_read_only`` the Trust reads row). An
#: override card never carries one, nor does a card whose yes covers the session.
_STANDING_GRANT_FIELDS = (
    "trust_grantable",
    "trust_command_grantable",
    "trust_command_key",
    "trust_base_grantable",
    "base_command",
    "is_read_only",
    "always_allow_tool_grantable",
    "always_allow_tool_ref",
)


def _deny_override_card_meta(
    perm_meta: dict[str, str], offer: DenyOverrideOffer, soft_mark: dict[str, str]
) -> None:
    """Turn *perm_meta* into an override card's: the rule named, no grant offered.

    *soft_mark* is the soft-confirm row the command also meets (``person_ask
    .soft_card_mark``), whose reason the card shows: the command cannot be undone.
    """
    for field in _STANDING_GRANT_FIELDS:
        perm_meta.pop(field, None)
    shown, _ = redact_exfiltration_urls(offer.key)
    shown, _ = redact_credentials(shown)
    # Non-empty on every card (the approve route's marker); a changed key is marked.
    perm_meta.update(deny_override_key_fields(offer.key, shown))
    perm_meta["deny_override_reason"] = offer.reason
    # The family slug picks the card's one translated line on what the rule
    # protects; the expert text below sits behind the card's "Details".
    family = deny_key_family(offer.key)
    if family:
        perm_meta["deny_override_family"] = family
    if why := soft_mark.get("soft_confirm_why"):
        perm_meta["deny_override_irreversible"] = why
    if offer.detail:
        detail, _ = redact_exfiltration_urls(offer.detail)
        detail, _ = redact_credentials(detail)
        perm_meta["deny_override_detail"] = detail


def _flagged_card_meta(perm_meta: dict[str, str]) -> None:
    """Take every grant but Trust for the chat off a card whose call Kiro Agent flagged.

    None of them answers the next flagged call, so an offer would only widen what runs
    unflagged: an override of a deny rule counts for this one call. The command still
    shows, in the field that offers nothing.
    """
    from kiro_crew.dashboard import always_allow_tool, session_approvals

    if DENY_OVERRIDE_META_KEY in perm_meta:
        perm_meta.pop(session_approvals.SESSION_ONLY_META_KEY, None)
        perm_meta[session_approvals.ONCE_ONLY_META_KEY] = "1"

    if command := perm_meta.pop("full_command", ""):
        perm_meta["shown_command"] = command
    for field in (
        *_STANDING_GRANT_FIELDS[1:],
        "browser_trust_class",
        always_allow_tool.FIELD_LAUNCHES,
        always_allow_tool.FIELD_REFUSAL,
    ):
        perm_meta.pop(field, None)


def _override_waivers(turn: Any, offer: DenyOverrideOffer) -> frozenset[str]:
    """The keys an allowed override call is judged with: the card's, plus the
    session overrides that apply to this request (``turn._session_deny_waivers``,
    already filtered by ``slot_deny_waivers``), never the slot's raw set."""
    return frozenset(getattr(turn, "_session_deny_waivers", None) or ()) | {offer.key}


def _note_override_used(slot: Any, offer: DenyOverrideOffer) -> None:
    """Show in the transcript that a person let a security rule step aside.

    The rule is named through :func:`deny_key_note_label`: a built-in by its id,
    an operator rule by its trimmed pattern inside a code span, so the regex the
    notice quotes survives the transcript's markdown pass unaltered.
    """
    shown = deny_key_note_label(_redact_display_text(offer.key))
    if offer.scope == "session":
        text = f"Warning: Security rule {shown} overridden for the rest of this session."
    else:
        text = f"Warning: Security rule {shown} overridden for this one call."
    slot.append("system", text, "msg msg-info")


async def _note_held_kinds(turn: _ChatTurn, event: Any, held: list[str], term: str) -> None:
    """Set the kinds a person's yes to *event* covers for the session (``turn._session_kinds``).

    Only under Trust, for the held Bot limits *held* and, when *term* is the soft-confirm
    term, each cloud service the command runs a dangerous operation of. None for a call an
    organisation's web ``ask`` holds, on a turn that does not follow the chat's mode, or on
    one a shared Slack user opened, whose own yes answers one call.
    """
    # Imported here, as below: this body runs on the chat runner module's globals.
    from kiro_crew.dashboard import session_approvals
    from kiro_crew.security import soft_confirm

    turn._session_kinds = ()
    from kiro_crew.dashboard.grant_answers import takes_answers

    if turn._grant != "trust" or not takes_answers(turn.slot, turn):
        return
    if term not in ("", soft_confirm.TERM):
        return
    from kiro_crew.slack.turn_requester import turn_requester

    if turn_requester(turn.slot):
        return
    services = await soft_confirm.held_services(event, turn._session_allowed) if term else ()
    turn._session_kinds = session_approvals.held_kinds(services, held)


def _note_deny_kind(turn: _ChatTurn, key: str) -> None:
    """Add the deny rule *key*'s kind to what a yes under Trust covers: none for a rule
    held for a person."""
    from kiro_crew.dashboard.session_approvals import deny_kind

    kind = deny_kind(key) if turn._grant == "trust" else ""
    turn._session_kinds = (*turn._session_kinds, kind) if kind else ()


def _note_session_scope(
    turn: _ChatTurn, perm_meta: dict[str, str], offer: DenyOverrideOffer | None
) -> None:
    """Say on the card *perm_meta* how long a yes lasts, where the mode in force decides it:
    the session, or this one call for a rule held for a person.

    A card whose yes covers the session offers no other standing grant: no mode or
    pattern answers what made it ask, and that grant's yes would be kept as this one.
    """
    from kiro_crew.dashboard import session_approvals

    if offer is not None and turn._grant and held_for_a_person(offer.key):
        perm_meta[session_approvals.ONCE_ONLY_META_KEY] = "1"
    elif turn._session_kinds:
        only = offer is not None
        field = session_approvals.SESSION_ONLY_META_KEY if only else session_approvals.CARD_META_KEY
        perm_meta[field] = session_approvals.card_value(turn._session_kinds)
        for grant in _STANDING_GRANT_FIELDS:
            perm_meta.pop(grant, None)


def _session_card_lead(turn: _ChatTurn) -> str:
    """What a copy of the card on another surface says before the title when a yes covers
    more than this call, else ``""``."""
    from kiro_crew.dashboard import session_approvals

    if not turn._session_kinds:
        return ""
    return f"{session_approvals.scope_line(session_approvals.card_value(turn._session_kinds))}: "


def _keep_session_answer(
    turn: _ChatTurn, offer: DenyOverrideOffer | None, session_yes: bool
) -> None:
    """Remember a person's yes for the kinds the card said it covers.

    Only the session's own yes: *session_yes* (``session_approvals.note_session_yes``), or
    an override card's session answer, whose Allow once is kept as the one call it said. A
    rule held for a person is never kept while a mode is on.
    """
    from kiro_crew.dashboard import session_approvals

    slot = turn.slot
    if offer is None:
        if session_yes:
            session_approvals.remember(slot, turn._session_kinds)
        return
    if offer.scope != "session":
        return
    if turn._grant and held_for_a_person(offer.key):
        offer.scope = "once"
        return
    slot._deny_waivers.add(offer.key)
    session_approvals.remember(slot, turn._session_kinds)
