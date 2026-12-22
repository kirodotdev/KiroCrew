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

from kiro_crew.security import deny_scope

#: The approval card's field saying one yes covers its kind for the session. Its value
#: names the kind (``aws ec2``), or is ``"1"`` when it has no short name.
CARD_META_KEY = "session_allow"
#: The same on a deny-rule override card: it offers the session answer alone.
SESSION_ONLY_META_KEY = "deny_override_session_only"
#: The override card's field saying a yes covers this one call only, in every mode.
ONCE_ONLY_META_KEY = "deny_override_once_only"


def deny_kind(key: str) -> str:
    """The kind a yes to the deny rule *key* covers, or ``""`` for a rule held for a person.

    A rule the organisation's policy holds at the YOLO stop
    (``deny_scope.policy_min_stop``) is a kind of its own, so a yes to another rule of
    its family never answers its card.
    """
    from kiro_crew.dashboard.deny_override import deny_key_family
    from kiro_crew.security.denied_rules import _rule_id_for_pattern

    if not key or deny_scope.held_for_a_person(key):
        return ""
    rule_id = _rule_id_for_pattern(key) or key
    family = deny_key_family(key)
    if not family or deny_scope.policy_min_stop(rule_id) == deny_scope.STOP_YOLO:
        return f"deny-rule:{rule_id}"
    return f"deny:{family}"


def cloud_kind(service: str) -> str:
    """The kind a yes to a dangerous command of the cloud *service* (``aws ec2``) covers."""
    return f"cloud:{service}"


def limit_kind(limit: str) -> str:
    """The kind a yes to a call under the held Bot *limit* covers."""
    return f"limit:{limit}"


def kinds_of(slot: Any) -> frozenset[str]:
    """Every kind a person said yes to in *slot*'s session."""
    kinds = getattr(slot, "_session_approvals", None)
    return frozenset(kinds) if isinstance(kinds, (set, frozenset)) else frozenset()


def cloud_services(slot: Any) -> frozenset[str]:
    """The cloud services whose dangerous commands *slot*'s session allows."""
    return frozenset(k.partition(":")[2] for k in kinds_of(slot) if k.startswith("cloud:"))


def covers(slot: Any, kind: str) -> bool:
    """Whether *slot*'s session already allows *kind*; never the empty kind."""
    return bool(kind) and kind in kinds_of(slot)


def remember(slot: Any, kinds: Iterable[str]) -> None:
    """Allow *kinds* for the rest of *slot*'s session."""
    slot._session_approvals = {*kinds_of(slot), *(kind for kind in kinds if kind)}
