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

Only the button that names those kinds gives that yes (:func:`note_session_yes`), pressed
by someone who may give a standing answer there (:func:`owners_press`). Every other yes to
such a card covers the one call: a plain approve from a surface that shows no scope, a
saved Always allow, a Trust press, an app's or a relayed pane's.

The kinds live on the slot (``_ChatSlot._session_approvals``), in memory only: they
end with the slot or a gateway restart, and never touch a settings file. A planned
restart alone carries them to the next process, in a signed record
(``kept_session_yeses``). A sub-agent reads the chat its spawn tree started from.
"""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from kiro_crew.late_approvals import answered_by_mode_note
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


#: The waiting cards, by the future their answer settles, whose yes is for the session.
_SESSION_YES: weakref.WeakSet[Any] = weakref.WeakSet()


def note_session_yes(future: Any) -> None:
    """Record, right before *future* takes a yes, that the yes is for the session."""
    if future is not None:
        _SESSION_YES.add(future)


def is_session_yes(future: Any) -> bool:
    """Whether the yes *future* took is for the session (:func:`note_session_yes`)."""
    return future in _SESSION_YES


#: The futures whose "rejected" stands for a yes that could not be carried out.
_FAILED_YES: weakref.WeakSet[Any] = weakref.WeakSet()


def note_failed_yes(future: Any) -> None:
    """Record, right before *future* takes a "rejected", that the person said yes."""
    if future is not None and not future.done():
        _FAILED_YES.add(future)


def is_failed_yes(future: Any) -> bool:
    """Whether the no *future* took is the host's (:func:`note_failed_yes`)."""
    return future in _FAILED_YES


def pass_session_yes(state: Any, approval_id: str, future: Any) -> None:
    """Hand the session yes *future* took, if it did, to the approver that waits on the
    coordinator's request *approval_id* and is told only yes or no
    (:func:`take_session_yes`)."""
    if is_session_yes(future):
        state.__dict__.setdefault("_session_yes", set()).add(approval_id)


def take_session_yes(state: Any, approval_id: str) -> bool:
    """Whether the coordinator's request *approval_id* took a session yes; asked once."""
    waiting = state.__dict__.get("_session_yes") if state is not None else None
    if not waiting or approval_id not in waiting:
        return False
    waiting.discard(approval_id)
    return True


def owners_press(request: Any, *, teammates: bool = False) -> bool:
    """Whether *request* is the machine owner's press on their own dashboard, which may give
    a standing answer: not an app's, an internal caller's or a relayed pane's, which
    decides one call.

    *teammates* counts a Shared Crew teammate's too, who answers a session's card as the
    owner does (``is_owner_dashboard_request``). A sub-agent's deny-rule override is the
    owner's alone.
    """
    # circular import: both reach the approval handlers, which import this.
    from kiro_crew.dashboard.handlers import source_providers
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    if relayed_by_pane(request) or request.get("internal_auth") is True:
        return False
    if teammates:
        return source_providers.is_owner_dashboard_request(request)
    return source_providers.is_host_owner_dashboard_request(request)


def says_session(request: Any, body: Any) -> bool:
    """Whether *request*, with JSON *body*, answers a card for the session: it says so
    (``scope``), and it is a press that may (:func:`owners_press`)."""
    said = isinstance(body, Mapping) and body.get("scope") == "session"
    return said and owners_press(request, teammates=True)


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


@dataclass(eq=False)
class _Waiting:
    """A card that waits in *slot*'s chat for a yes to *kinds*; *settle* answers it, and
    *note* tells its waiter that the yes was to another card."""

    slot: Any
    kinds: frozenset[str]
    settle: Callable[[], Any]
    note: Callable[[], None]


_WAITING: list[_Waiting] = []  # process-cache-ok: each entry leaves with its own wait


def _settle(card: _Waiting) -> None:
    from kiro_crew.dashboard.answering_mode import chat_trusts  # circular import

    # The chat's Trust ended while the card waited: a kept yes counts for nothing there.
    if card in _WAITING and chat_trusts(card.slot, granted=True):
        card.note()
        card.settle()


@contextmanager
def answered_with(slot: Any, kinds: Iterable[str], settle: Callable[[], Any]) -> Iterator[None]:
    """Within it, a yes on another card that leaves every one of *kinds* allowed in *slot*'s
    session answers this card too, by *settle*: parallel sub-agents ask the same question
    at once. Never a card that names no kind."""
    card = _Waiting(slot, frozenset(kinds), settle, answered_by_mode_note())
    _WAITING.append(card)
    if card.kinds and card.kinds <= kinds_of(slot):
        # That yes landed while this card was being drawn. Once its wait has begun.
        asyncio.get_running_loop().call_soon(_settle, card)
    try:
        yield
    finally:
        _WAITING.remove(card)


def remember(slot: Any, kinds: Iterable[str]) -> None:
    """Allow *kinds* for the rest of *slot*'s session, and answer the cards waiting in it
    for nothing else (:func:`answered_with`)."""
    slot._session_approvals = {*kinds_of(slot), *(kind for kind in kinds if kind)}
    allowed = kinds_of(slot)
    for card in list(_WAITING):
        if card.slot is slot and card.kinds and card.kinds <= allowed:
            _settle(card)
