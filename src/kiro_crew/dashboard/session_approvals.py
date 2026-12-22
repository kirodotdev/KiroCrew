"""What a person's yes under Trust is remembered for, until the chat ends.

Trust shows a card for three things only: a denied command, a dangerous cloud
command, and a held Bot limit. One yes covers the KIND the card names for the rest
of that session, so the same question is not asked twice. The kinds are wide on
purpose (the owner's ruling, ``docs/decisions/``, "what Trust and YOLO answer"):

* a denied command: every rule of the refused rule's family (``cloud``,
  ``permissions``, ...; ``deny_override.deny_key_family``), or the one rule when no
  family covers it or the organisation's policy holds that rule at the YOLO stop;
* a dangerous cloud command: every one of that CLI and service (``aws ec2``);
* a held Bot limit: that limit.

A rule held for a person (``deny_scope.held_for_a_person``: a disk or home wipe, a
protected push, a reverse shell) has no kind here, so its card shows on every call.

The kinds live on the slot (``_ChatSlot._session_approvals``), in memory only: they
end with the slot or a gateway restart, and never touch a settings file. A sub-agent
reads the chat its spawn tree started from.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from kiro_crew.security import deny_scope, redact_credentials, redact_exfiltration_urls

#: The approval card's field saying one yes covers its kinds for the session, each named
#: in the value (:func:`card_value`).
CARD_META_KEY = "session_allow"
#: The same on a deny-rule override card: it offers the session answer alone.
SESSION_ONLY_META_KEY = "deny_override_session_only"
#: The override card's field saying a yes covers this one call only, in every mode.
ONCE_ONLY_META_KEY = "deny_override_once_only"
#: What a card's session field opens with when a yes covers the one deny rule the card
#: names, not that rule's family (:func:`deny_kind`).
RULE_ALONE = "rule"
#: What a Bot limit's line in that field opens with.
LIMIT_MARK = "limit:"
#: How much of a held Bot limit's text a button names.
_LIMIT_TEXT_CAP = 80


def deny_kind(key: str) -> str:
    """The kind a yes to the deny rule *key* covers, or ``""`` for a rule held for a person.

    A rule the organisation's policy holds at the YOLO stop
    (``deny_scope.policy_min_stop``) is a kind of its own, so a yes to another rule of
    its family never answers its card.
    """
    from kiro_crew.dashboard.deny_override import deny_key_family
    from kiro_crew.security.denied_rules import _RULES_BY_ID, _rule_id_for_pattern

    if not key or deny_scope.held_for_a_person(key):
        return ""
    rule_id = _rule_id_for_pattern(key) or key
    # An owner's own pattern has no family, whatever it is spelled like.
    family = deny_key_family(rule_id) if rule_id in _RULES_BY_ID else ""
    if not family or deny_scope.policy_min_stop(rule_id) == deny_scope.STOP_YOLO:
        return f"deny-rule:{rule_id}"
    return f"deny:{family}"


def cloud_kind(service: str) -> str:
    """The kind a yes to a dangerous command of the cloud *service* (``aws ec2``) covers."""
    return f"cloud:{service}"


def limit_kind(limit: str) -> str:
    """The kind a yes to a call under the held Bot *limit* covers."""
    return f"limit:{limit}"


def held_kinds(services: Iterable[str], limits: Iterable[str] = ()) -> tuple[str, ...]:
    """The kinds a yes to one held call covers: each cloud service, then each Bot limit."""
    return (*map(cloud_kind, services), *map(limit_kind, limits))


def card_value(kinds: Iterable[str]) -> str:
    """The card field's value for a yes that covers *kinds*: every scope, one a line, so a
    button names what is remembered, no more and no less.

    Each cloud service (``aws ec2``), then each Bot limit after :data:`LIMIT_MARK`. A
    deny rule's card names the rule or its family itself: its value opens with
    :data:`RULE_ALONE` for a yes to that one rule, else ``"1"``, as does one with no
    cloud service.
    """
    kinds = tuple(kinds)
    services = _named(kinds, "cloud")
    lines = [*services, *(LIMIT_MARK + limit_text(limit) for limit in _named(kinds, "limit"))]
    if _named(kinds, "deny-rule"):
        lines.insert(0, RULE_ALONE)
    elif not services or _named(kinds, "deny"):
        lines.insert(0, "1")
    return "\n".join(lines)


def _named(kinds: Iterable[str], sort: str) -> list[str]:
    return [name for kind in kinds for s, _, name in [kind.partition(":")] if s == sort]


def scope_line(value: str) -> str:
    """What a copy of a card on another surface says when a yes there covers *value*
    (:func:`card_value`) for the session, else ``""``."""
    lines = (line for line in value.split("\n") if line not in ("1", RULE_ALONE))
    scopes = ", ".join(line.removeprefix(LIMIT_MARK) for line in lines) or "this kind of call"
    return f"Approving covers {scopes} for this session" if value else ""


def limit_text(limit: str) -> str:
    """How a card names the held Bot limit *limit*: redacted, on one line, cut short."""
    text, _ = redact_exfiltration_urls(limit)
    text, _ = redact_credentials(text)
    text = " ".join(text.split())
    return text if len(text) <= _LIMIT_TEXT_CAP else text[: _LIMIT_TEXT_CAP - 1] + "…"


def kinds_of(slot: Any) -> frozenset[str]:
    """Every kind a person said yes to in *slot*'s session."""
    kinds = getattr(slot, "_session_approvals", None)
    return frozenset(kinds) if isinstance(kinds, (set, frozenset)) else frozenset()


def cloud_services(slot: Any) -> frozenset[str]:
    """The cloud services whose dangerous commands *slot*'s session allows."""
    return frozenset(_named(kinds_of(slot), "cloud"))


def covers(slot: Any, kind: str) -> bool:
    """Whether *slot*'s session already allows *kind*; never the empty kind."""
    return bool(kind) and kind in kinds_of(slot)


def remember(slot: Any, kinds: Iterable[str]) -> None:
    """Allow *kinds* for the rest of *slot*'s session."""
    slot._session_approvals = {*kinds_of(slot), *(kind for kind in kinds if kind)}
