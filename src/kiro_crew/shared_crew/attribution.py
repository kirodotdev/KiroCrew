"""Session creator and message author stamping.

A slot carries its :class:`SessionAttribution` on the attribute
:data:`SLOT_ATTRIBUTION_ATTR`. Three states:

* attribute absent or ``None``: a slot this process created and nobody has
  stamped yet;
* ``LEGACY_MISSING``: a slot read back from a metadata line with no
  ``attribution`` key. It stays legacy forever: it is never written back and no
  later stamp replaces it, so a legacy session never gains a fabricated
  creator;
* ``RECORDED`` or ``UNATTRIBUTED``: stamped once, written to the metadata line by
  ``metadata_codec``'s ``attribution`` row, and never replaced
  (:func:`~kiro_crew.shared_crew.contracts.keep_creator`).

The metadata line is read back verbatim on every restore, and every other save
writer carries the key unchanged because no writer lists it as owned.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from collections.abc import Mapping
from typing import Any

from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.history_schema import is_retracted_steer_row
from kiro_crew.shared_crew.codec import SCHEMA_VERSION
from kiro_crew.shared_crew.contracts import (
    MESSAGE_AUTHOR_META_KEY,
    ActorContext,
    AttributionAvailability,
    Principal,
    PrincipalKind,
    Provenance,
    SessionAttribution,
    Transport,
    keep_creator,
    principal_or_unknown,
)
from kiro_crew.shared_crew.trigger import SessionTrigger, trigger_of

logger = logging.getLogger(__name__)

SLOT_ATTRIBUTION_ATTR = "_attribution"

#: The slot attribute holding the attribution THIS gateway process stamped, from the
#: request's server-derived actor. Memory only: nothing on disk feeds it and it is
#: never persisted, so an agent that edits its session's metadata line (it can)
#: cannot change it. A slot whose attribution was restored from disk has none until
#: its recorded creator acts on it again (:func:`restamp_live_creator`).
SLOT_LIVE_STAMP_ATTR = "_live_attribution"


def slot_attribution(slot: Any) -> SessionAttribution | None:
    """The slot's attribution, or ``None`` when it was never stamped or read."""
    value = getattr(slot, SLOT_ATTRIBUTION_ATTR, None)
    return value if isinstance(value, SessionAttribution) else None


def _set(slot: Any, value: SessionAttribution) -> bool:
    try:
        setattr(slot, SLOT_ATTRIBUTION_ATTR, value)
    except AttributeError:
        # A slot class that does not declare the attribute cannot hold a
        # creator; the session then persists with no attribution and reads back
        # as legacy, which loses a label and grants nothing.
        logger.debug("slot %r cannot hold attribution", getattr(slot, "key", "?"))
        return False
    return True


def attribution_for(actor: ActorContext, *, now: float | None = None) -> SessionAttribution:
    """The attribution a session created by *actor* records."""
    principal = actor.principal
    availability = (
        AttributionAvailability.UNATTRIBUTED
        if principal.is_unknown
        else AttributionAvailability.RECORDED
    )
    return SessionAttribution(
        creator=principal,
        availability=availability,
        created_at=time.time() if now is None else now,
    )


def stamp_creator(
    slot: Any, actor: ActorContext, *, now: float | None = None
) -> SessionAttribution:
    """Record *actor* as the slot's creator unless the slot already has one.

    Returns the attribution the slot holds afterwards. A legacy slot keeps its
    legacy value and a stamped slot keeps its first creator.
    """
    existing = slot_attribution(slot)
    kept = keep_creator(existing, attribution_for(actor, now=now))
    if kept is not existing:
        # The live stamp is the runtime fabric's (chat runtime sharing reads it).
        if _set(slot, kept) and runtime_fabric_on():
            try:
                setattr(slot, SLOT_LIVE_STAMP_ATTR, kept)
            except AttributeError:  # a slot shape without the attribute keeps no live stamp
                logger.debug("slot %r keeps no live stamp", getattr(slot, "key", "?"))
    return kept


def stamp_creator_if_fresh(
    slot: Any, actor: ActorContext, *, prior_user_turns: int, now: float | None = None
) -> SessionAttribution | None:
    """Stamp the creator on the first accepted message of a never-stamped slot.

    For a slot created by a path that does not stamp at creation. The sender of
    the first user message is who started the conversation; a slot that
    already holds user turns was started by someone this process did not see,
    so it is left unstamped and reads back as legacy.
    """
    existing = slot_attribution(slot)
    if existing is not None:
        return existing
    if prior_user_turns > 0:
        return None
    return stamp_creator(slot, actor, now=now)


def inherit_live_creator(slot: Any, parent: Any) -> SessionAttribution | None:
    """Stamp on *slot* the creator THIS process stamped on *parent*, the session that made it.

    For a session an agent creates from its own session (a conductor's worker): it is
    the same person's work, so it shares that person's process. Read from the parent's
    live stamp (:func:`live_slot_creator`), never from a record on disk, so a parent
    the gateway has not seen its person act on passes on nobody. ``None`` when the
    parent has no live creator; the slot then stays unstamped. With the runtime
    fabric off, nothing: main keeps no live stamp.
    """
    if not runtime_fabric_on():
        return None
    creator = live_slot_creator(parent) if parent is not None else Principal.unknown()
    if creator.is_unknown:
        return None
    actor = ActorContext(principal=creator, request_id="", transport=Transport.INTERNAL)
    return stamp_creator(slot, actor)


def restamp_live_creator(slot: Any, actor: ActorContext) -> bool:
    """Give a restored slot its live stamp back when *actor* is its recorded creator.

    A slot read back from disk (after an idle close or a gateway restart) has no
    live stamp, so it shares with nobody. When a request the gateway itself
    authenticated comes from one known person whose id is the recorded creator's
    id, this process has now seen that person act on the slot, so the recorded
    attribution becomes the live stamp again. Any other actor (Unknown, a system
    component, another person) leaves the slot as it is. The record alone grants
    nothing: an agent that edits it can only name the person who must then send.
    Returns whether the slot holds a live stamp afterwards; with the runtime fabric
    off, False at once (main keeps no live stamp).
    """
    if not runtime_fabric_on():
        return False
    existing = slot_attribution(slot)
    if existing is None or existing.availability is not AttributionAvailability.RECORDED:
        return False
    if getattr(slot, SLOT_LIVE_STAMP_ATTR, None) is existing:
        return True
    actor_id = individual_principal_id(actor.principal)
    if not actor_id or individual_principal_id(existing.creator) != actor_id:
        return False
    try:
        setattr(slot, SLOT_LIVE_STAMP_ATTR, existing)
    except AttributeError:  # a slot shape without the attribute keeps no live stamp
        return False
    return True


def restore_from_metadata(slot: Any, meta: Mapping[str, Any]) -> SessionAttribution:
    """Read the stored attribution onto a slot hydrated from *meta*."""
    value = SessionAttribution.from_metadata(meta)
    _set(slot, value)
    return value


def metadata_value(slot: Any) -> dict[str, Any] | None:
    """The ``attribution`` value a save writes, or ``None`` to write nothing.

    A legacy slot writes nothing, so the line keeps its absence and no marker
    is invented for it.
    """
    value = slot_attribution(slot)
    if value is None or value.availability is AttributionAvailability.LEGACY_MISSING:
        return None
    return value.to_dict()


def public_attribution(
    value: SessionAttribution,
    trigger: SessionTrigger | None = None,
    *,
    owner_fallback: bool = True,
) -> dict[str, Any]:
    """The browser-facing attribution: the creator without issuer or subject.

    ``trigger`` is present only for a session a schedule, a webhook or the Crew
    started (:mod:`kiro_crew.shared_crew.trigger`); such a session names its
    trigger and never a person.

    A legacy session (no stored attribution) was made before sharing existed,
    so by construction by the owner: its public creator is the owner's
    principal, labelled with this machine's name, and ``availability`` stays
    ``legacy_missing``. This is display only. Storage is never rewritten and a
    legacy session never gains a stored creator. A legacy session that names a
    trigger keeps the trigger and no person.

    ``owner_fallback=False`` keeps a legacy value Unattributed: a live slot
    nobody stamped yet, and a session a messaging channel started, are not
    known to be the owner's (:func:`_owner_fallback_for_slot`,
    :func:`_owner_fallback_for_meta`).
    """
    creator = value.creator
    if (
        owner_fallback
        and value.availability is AttributionAvailability.LEGACY_MISSING
        and trigger is None
    ):
        from kiro_crew.shared_crew.owner import owner_principal

        creator = owner_principal()
    body: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "availability": value.availability.value,
        "creator": creator.to_public_dict(),
        "created_at": value.created_at,
    }
    if trigger is not None and not is_person(value.creator):
        body["trigger"] = trigger.to_public_dict()
    return body


def _is_channel_key(key: object) -> bool:
    """Whether *key* has any recognized channel-session shape.

    Accepts live ``<namespace>:...`` keys, persisted ``<namespace>_...`` stems,
    and pre-migration bare Slack ``<seconds>.<fraction>`` stems.
    """
    from kiro_crew.messaging.link import is_channel_session_key, is_legacy_slack_key

    return isinstance(key, str) and (is_channel_session_key(key) or is_legacy_slack_key(key))


def _owner_fallback_for_slot(slot: Any, value: SessionAttribution | None) -> bool:
    """Whether a legacy slot reads as the owner's.

    Only a slot whose attribution was read back from a metadata line written
    before attribution existed. Not a live slot nobody stamped (``value`` is
    ``None``), and not a channel-origin slot: the ``channel_origin`` flag, a
    channel session key, or a ``linked_session_key`` that is one (a cron or
    workflow binding is not a channel).
    """
    if value is None:
        return False
    return not (
        getattr(slot, "channel_origin", False) is True
        or _is_channel_key(getattr(slot, "key", ""))
        or _is_channel_key(getattr(slot, "linked_session_key", ""))
    )


def _owner_fallback_for_meta(meta: Mapping[str, Any] | None, key: str) -> bool:
    """Whether a persisted legacy session reads as the owner's.

    Not when its key is a channel session key, nor when its metadata records
    channel provenance (``channel_origin``, or a ``linked_session_key`` that is
    a channel session key).
    """
    if _is_channel_key(key):
        return False
    if isinstance(meta, Mapping):
        return not (
            meta.get("channel_origin") is True or _is_channel_key(meta.get("linked_session_key"))
        )
    return True


def public_attribution_of_slot(slot: Any) -> dict[str, Any]:
    value = slot_attribution(slot)
    trigger = trigger_of(
        key=str(getattr(slot, "key", "") or ""),
        created_by=str(getattr(slot, "_created_by", "") or ""),
        origin=str(getattr(slot, "_origin", "") or ""),
    )
    return public_attribution(
        value if value is not None else SessionAttribution.legacy(),
        trigger,
        owner_fallback=_owner_fallback_for_slot(slot, value),
    )


def public_attribution_from_meta(
    meta: Mapping[str, Any] | None, *, key: str = ""
) -> dict[str, Any]:
    """The public attribution of a persisted session's metadata line (and its *key*)."""
    fallback = _owner_fallback_for_meta(meta, key)
    if not isinstance(meta, Mapping):
        return public_attribution(
            SessionAttribution.legacy(), trigger_of(key=key), owner_fallback=fallback
        )
    created_by = meta.get("created_by")
    trigger = trigger_of(key=key, created_by=created_by if isinstance(created_by, str) else "")
    return public_attribution(
        SessionAttribution.from_metadata(meta), trigger, owner_fallback=fallback
    )


def trigger_of_public(raw: object) -> Mapping[str, Any] | None:
    """The ``trigger`` a public attribution value carries, or ``None``."""
    if not isinstance(raw, Mapping):
        return None
    trigger = raw.get("trigger")
    return trigger if isinstance(trigger, Mapping) else None


def creator_of_public(raw: object) -> Principal:
    """The creator principal named by a public attribution value."""
    if not isinstance(raw, Mapping):
        return Principal.unknown()
    return principal_or_unknown(raw.get("creator"))


def author_stamp(principal: Principal) -> dict[str, Any]:
    """The value stored under ``meta[MESSAGE_AUTHOR_META_KEY]`` for *principal*.

    The public shape plus ``provider``: a message row reaches every
    collaborator's browser, so it carries the id, label and provider only (no
    issuer or subject). ``provider`` lets the edit rule tell a relay teammate's
    row from the owner's with the preview off (``edit_rule``); a row stamped
    before it has none and never reads as a relay teammate's.
    """
    return {**principal.to_public_dict(), "provider": principal.provider}


def author_meta(actor: ActorContext) -> dict[str, Any]:
    """The author stamp (:func:`author_stamp`) of *actor*'s principal."""
    return author_stamp(actor.principal)


def stamp_message_author(meta: dict[str, Any], actor: ActorContext) -> dict[str, Any]:
    """Set the author on a message ``meta`` dict the server is about to accept.

    Overwrites any value already present: a client never names the author, so
    a client-supplied ``author`` in the incoming meta is discarded here.
    """
    meta[MESSAGE_AUTHOR_META_KEY] = author_meta(actor)
    return meta


def message_author(meta: Mapping[str, Any] | None) -> Principal:
    """The author of a stored message; a message written before authors is Unknown."""
    if not isinstance(meta, Mapping):
        return Principal.unknown()
    return principal_or_unknown(meta.get(MESSAGE_AUTHOR_META_KEY))


#: The authorized request whose handler is running in this task: ``(task, author)``.
_REQUEST_AUTHOR: contextvars.ContextVar[tuple[object, dict[str, Any]] | None] = (
    contextvars.ContextVar("shared_crew_request_author", default=None)
)


def bind_request_author(actor: ActorContext) -> None:
    """Record *actor* as the author of user rows its request's handler appends.

    Called by ``identity.publish_actor`` in the request's own task. Bound to
    that task, so a turn or drain the handler starts (a task that copies this
    context) never inherits it: those rows carry their own server-stamped author.
    """
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    if task is not None:
        _REQUEST_AUTHOR.set((task, author_meta(actor)))


def with_request_author(meta: dict[str, Any] | None) -> dict[str, Any] | None:
    """*meta* with the running request's author when it names none.

    A row that already carries an author keeps it. Outside an authorized
    request's own task this returns *meta* unchanged.
    """
    if isinstance(meta, dict) and MESSAGE_AUTHOR_META_KEY in meta:
        return meta
    bound = _REQUEST_AUTHOR.get()
    if bound is None:
        return meta
    try:
        current = asyncio.current_task()
    except RuntimeError:
        current = None
    if current is None or current is not bound[0]:
        return meta
    out = dict(meta or {})
    out[MESSAGE_AUTHOR_META_KEY] = dict(bound[1])
    return out


def stamp_principal_author(meta: dict[str, Any], principal: Principal) -> dict[str, Any]:
    """Set *principal* as the author of a row no request carries (channels, automation).

    A channel sender has no Shared Crew principal and is stamped Unknown; Crew
    automation is stamped with its bounded system principal. Never a client claim.
    """
    meta[MESSAGE_AUTHOR_META_KEY] = author_stamp(principal)
    return meta


def is_person(principal: Principal) -> bool:
    return principal.kind is PrincipalKind.HUMAN


#: How a principal must have been established to stand for ONE known person: the
#: local operator, a tailnet login, an SSM invite, a person the Kiro relay named.
#: Any other provenance (``internal``, an app token, a record that kept none) is not
#: proof of one person, so it is not on this list.
_INDIVIDUAL_PROVENANCE = frozenset(
    {
        Provenance.LOCAL_OPERATOR,
        Provenance.TAILSCALE_SERVE,
        Provenance.TAILSCALE_DIRECT,
        Provenance.TAILSCALE_LISTENER,
        Provenance.SSM_INVITE,
        Provenance.KIRO_RELAY,
    }
)


def individual_principal_id(principal: object) -> str:
    """*principal*'s id when it is one known person, else ``""``.

    THE judgement of whose agent process a session may share (chat runtime sharing,
    ``acp.chat_runtime_sharing.share_principal_of``): a person (``HUMAN``) the server
    established by a provenance on :data:`_INDIVIDUAL_PROVENANCE`. Everything else
    answers ``""`` and so shares with nobody: Unknown, a system component (one id
    for every caller of an app token or of the internal secret), automation, a
    tagged tailnet machine, a record that kept no provenance. A positive list, so a
    new kind or provenance shares nothing until it is added here.
    """
    if not isinstance(principal, Principal) or principal.kind is not PrincipalKind.HUMAN:
        return ""
    return principal.id if principal.provenance in _INDIVIDUAL_PROVENANCE else ""


def live_slot_creator(slot: Any) -> Principal:
    """The creator THIS gateway process stamped on *slot*, or Unknown.

    For a decision an agent must not steer (whose agent process a chat shares):
    only a stamp made here from a request's server-derived actor
    (:data:`SLOT_LIVE_STAMP_ATTR`), and only while the slot still holds that very
    attribution. A creator restored from the session's metadata line is not
    read: that line is agent-editable, so a restored or replaced attribution
    answers Unknown, which shares with nobody, until :func:`restamp_live_creator`
    sees the recorded person make an authenticated request on the slot.
    """
    stamped = getattr(slot, SLOT_LIVE_STAMP_ATTR, None)
    if not isinstance(stamped, SessionAttribution) or slot_attribution(slot) is not stamped:
        return Principal.unknown()
    return stamped.creator


_SENDER_LABEL_MAX = 64


def _label(text: str) -> str:
    """*text* as one plain line that cannot close the ``[from: ...]`` frame."""
    kept = "".join(c if c.isprintable() else " " for c in text if c not in "[]()")
    return " ".join(kept.split())[:_SENDER_LABEL_MAX]


def person_label(principal: Principal) -> str:
    """*principal*'s one-line label: the display name, else the login; ``""`` for a non-person."""
    if not is_person(principal):
        return ""
    return _label(principal.display.name) or _label(principal.display.login)


def _writers(slot: Any, owners: frozenset[str]) -> set[str]:
    """Who wrote the session's user rows: ``"owner"`` for the owner, else a person's id.

    A steer the person took back is no row they wrote.
    """
    return {
        "owner" if p.id in owners else p.id
        for m in getattr(slot, "messages", None) or ()
        if isinstance(m, Mapping)
        and m.get("role") == "user"
        and not is_retracted_steer_row(m)
        and is_person(p := message_author(m.get("meta")))
    }


def others_wrote(slot: Any, *, owner_id: str = "") -> bool:
    """Whether a person other than the owner wrote in this session.

    Read off the authors stamped on its stored rows, so it holds after a
    restart and whatever the Crew's sharing mode reads now.
    """
    from kiro_crew.shared_crew.owner import owner_principal_ids

    return bool(_writers(slot, owner_principal_ids(owner_id)) - {"owner"})


def sender_line(slot: Any, row: Any, *, owner_id: str = "", shared: bool = False) -> str:
    """The line put before a user row's text in the agent's prompt, or ``""``.

    Present when the row's server-stamped author is a person other than this
    machine's owner, when more than one person has written in the session, or,
    for the owner, when *shared* says others can write in this Crew
    (``memory_changes.crew_is_shared``), so the agent knows who sent each
    message and an unnamed one never passes for the owner's. Only the prompt
    carries it; the stored row keeps the text as typed. A look-alike tag in that
    text is neutralized where the prompt is built (``markers.neutralize_sender_tag``).
    """
    if not isinstance(row, Mapping) or row.get("role") != "user":
        return ""
    author = message_author(row.get("meta"))
    if not is_person(author):
        return ""
    from kiro_crew.shared_crew.owner import owner_principal_ids

    owners = owner_principal_ids(owner_id)
    people = _writers(slot, owners)
    if author.id in owners:
        if len(people) <= 1 and not shared:
            return ""
        import kiro_crew.shared_crew.access_set as access_set

        name, login = "owner", _label(access_set.owner_login())
    else:
        login = _label(author.display.login)
        name = person_label(author) or "unknown"
    shown = f"{name} ({login})" if login and login != name else name
    return f"[from: {shown}]\n"
