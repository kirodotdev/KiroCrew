"""An entry grant: the Crew API credential the owner gives an app on another machine.

The app reaches this gateway through the entry port (``dashboard.entry_port``) and a
proxy in front of it. The grant is a record in the one record local authorization keeps
(:mod:`kiro_crew.dashboard.local_authorization`), with ``kind`` ``entry``, or
``owner_remote`` for a program of the owner's own (``crew_api_owner_remote``). This module
is its only writer, and only the owner makes one: :func:`create` runs for
``POST /v1/crew/owner/grants``. Every other rule is local authorization's:
:meth:`LocalAuthorization.verify` judges the token, the Owner grant routes list, pause,
resume and revoke the grant, and a session the token starts belongs to the grant.

* :func:`create` makes the grant with the owner's scopes, Bots and expiry, and returns
  its ``client_id`` and secret. The secret is shown once: the record keeps only its
  SHA-256 digest. A secret is 32 random bytes, so a fast hash is sound: nobody can try
  enough secrets for its speed to matter.
* :func:`renew` gives an ``owner_remote`` grant a new secret and a new expiry under the
  same id, and ends the old secret and its tokens. No token ends an ``owner_remote``
  grant at ``/oauth/revoke``: only the owner's revoke route does.
* :func:`access_token` trades the client id and secret for a 5-minute access token. It
  raises :class:`Refused` for every failure, with the reason for the audit row only;
  the caller answers each one the same.

An entry grant's token is honoured only on a request that arrived on the entry port
(``crew_api_auth``), and no refresh token is ever issued: the app asks again with its
secret.
"""

from __future__ import annotations

import hmac
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final

from kiro_crew.dashboard import crew_api_owner_remote as owner_remote
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_damaged as damaged
from kiro_crew.dashboard import local_authorization_streams as streams
from kiro_crew.dashboard.local_authorization_audit import Change, write_audited
from kiro_crew.sel import sel

#: How long a grant lasts when the owner does not say, and the longest it may last.
#: Proposals, not measured: a forgotten credential ends by itself.
DEFAULT_DAYS: Final = 90
MAX_DAYS: Final = 365
#: The same two for an ``owner_remote`` grant, which can answer the owner's approvals.
REMOTE_DEFAULT_DAYS: Final = 30
REMOTE_MAX_DAYS: Final = 90
REMOTE_TAKES_NONE: Final = "an owner_remote grant takes no bots and no chat_titles"
#: The kinds this module writes and trades a secret for.
KINDS: Final = (la.KIND_ENTRY, la.KIND_OWNER_REMOTE)
_DAY_SECS: Final = 24 * 3600

CLIENT_ID_PREFIX: Final = "ent_"
SECRET_PREFIX: Final = "ecs_"
CLIENT_ID_RE: Final = re.compile(r"ent_[A-Za-z0-9_-]{16}\Z")
SECRET_RE: Final = re.compile(r"ecs_[A-Za-z0-9_-]{43}\Z")
#: Scopes that need no entitlement but that an entry grant may not hold yet, each with
#: the reason the owner is told when a body asks for it.
#: shortcut: each is refused until the route that serves it serves an entry grant.
NOT_OFFERED: Final[Mapping[str, str]] = MappingProxyType(
    {
        # An entry grant can be handed to another company's app, and a credential issued to
        # a third party's product may hold a Bot only while every tool that Bot runs without
        # asking is read-only, a rule that is not built (rfc-crew-api.md, the bots:chat row).
        la.BOTS_CHAT: (
            "an app on another machine may be a third party's product, and the rule that keeps"
            " such a grant to Bots whose unasked tools are read-only is not built"
        ),
        # POST /v1/crew/bots/{bot_id}/wake wakes Bots only for a local grant
        # (crew_api_bot_wake.bots_a_wake_may_run).
        "bots:wake": "a wake is served only for an app on this machine",
    }
)
#: Scopes an entry grant may hold.
SCOPES: Final = tuple(s for s in la.SCOPES if s not in NOT_OFFERED)

#: The digest an unknown client id is compared with, so every failure does the same work.
_NO_DIGEST: Final = la._digest(SECRET_PREFIX + "0" * 43)

#: :class:`Refused` reasons, written to the audit row only.
UNKNOWN: Final = "unknown_or_revoked"
BAD_SECRET: Final = "bad_secret"
PAUSED: Final = "paused"
EXPIRED: Final = "expired"
MALFORMED: Final = "malformed"


class Refused(Exception):
    """No token: the client id or secret is wrong, or the grant is paused, revoked or
    expired. :attr:`reason` is for the audit row; nobody is told which."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class TermsRefused(ValueError):
    """The owner asked for a grant this gateway cannot make; the message says why."""


@dataclass(frozen=True)
class EntryTerms:
    """What the owner gives the app. *identities* says which Bot each name is now
    (:func:`local_authorization.bot_identities`), from the read that checked *bots*."""

    client_name: str
    scopes: list[str]
    bots: list[str]
    identities: Mapping[str, str | None]
    chat_titles: bool | None = None
    days: int = DEFAULT_DAYS
    kind: str = la.KIND_ENTRY


def _checked(terms: EntryTerms) -> None:
    if not (0 < len(terms.client_name) <= la.CLIENT_NAME_MAX) or not la._PRINTABLE_RE.match(
        terms.client_name
    ):
        raise TermsRefused(f"client_name must be 1 to {la.CLIENT_NAME_MAX} printable characters")
    scopes = terms.scopes
    if terms.kind == la.KIND_OWNER_REMOTE:
        _checked_remote(terms)
        return
    if refused := next((s for s in scopes if s in NOT_OFFERED), None):
        raise TermsRefused(f"an entry grant cannot hold {refused} yet: {NOT_OFFERED[refused]}")
    if not scopes or len(set(scopes)) != len(scopes) or not set(scopes) <= set(SCOPES):
        raise TermsRefused(
            "scopes must be a non-empty list of scopes, each once: " + " ".join(SCOPES)
        )
    if not set(terms.bots) <= set(terms.identities):
        raise TermsRefused("bots names a Bot this Kiro Crew does not have")
    if not (1 <= terms.days <= MAX_DAYS):
        raise TermsRefused(f"expires_in_days must be 1 to {MAX_DAYS}")


def _checked_remote(terms: EntryTerms) -> None:
    """The terms of the owner's own remote credential, past its name."""
    if not terms.client_name.strip():
        # The terminal renewal asks for this name back; a blank one could never be typed.
        raise TermsRefused("client_name must hold a character that is not a space")
    if (
        not terms.scopes
        or len(set(terms.scopes)) != len(terms.scopes)
        or not set(terms.scopes) <= set(owner_remote.SCOPES)
    ):
        raise TermsRefused(
            "scopes must be a non-empty list of scopes, each once: " + " ".join(owner_remote.SCOPES)
        )
    if "bots:manage" not in terms.scopes and owner_remote.NEEDS_MANAGE & set(terms.scopes):
        needing = " and ".join(sorted(owner_remote.NEEDS_MANAGE & set(terms.scopes)))
        raise TermsRefused(f"{needing} can be given only together with bots:manage")
    if terms.bots or terms.chat_titles is not None:
        raise TermsRefused(REMOTE_TAKES_NONE)
    if not (1 <= terms.days <= REMOTE_MAX_DAYS):
        raise TermsRefused(f"expires_in_days must be 1 to {REMOTE_MAX_DAYS}")


def create(
    store: la.LocalAuthorization, terms: EntryTerms, *, caller: str
) -> tuple[dict[str, Any], str, str]:
    """Make an entry grant on *terms*: ``(grant view, client_id, secret)``.

    Raises :class:`TermsRefused` for terms this gateway cannot give. The secret is in
    this answer alone; the record keeps its digest."""
    la._require_subject(caller)
    la.validate_bots(terms.bots)
    _checked(terms)
    grant_id = "grt_" + secrets.token_urlsafe(12)
    client_id = CLIENT_ID_PREFIX + secrets.token_urlsafe(12)
    secret = SECRET_PREFIX + secrets.token_urlsafe(32)
    listing = la.CHATS_LIST in terms.scopes
    grant: dict[str, Any] = {
        "namespace": la.NAMESPACE,
        "kind": terms.kind,
        "client_id": client_id,
        "client_name": terms.client_name,
        "scopes": list(terms.scopes),
        "entitlements": [],
        # No list of Bots bounds the owner's own: its scopes alone do.
        "bots": (
            {"mode": "all"} if terms.kind == la.KIND_OWNER_REMOTE else la._grant_bots(terms.bots)
        ),
        "bot_member_ids": {name: terms.identities.get(name) for name in terms.bots},
        "bots_chat_terms": None,
        "memory": None,
        "chat_titles": (
            (la.CHAT_TITLES_DEFAULT if terms.chat_titles is None else terms.chat_titles)
            if listing
            else None
        ),
        "chats_list_terms": la.CHATS_LIST_TERMS if listing else None,
        "status": la.ACTIVE,
        "refresh_n": 0,
        "secret_sha256": la._digest(secret),
    }
    with store._revocations(announce=False), la._LOCK:
        now = store._clock()
        expires_at = now + terms.days * _DAY_SECS
        # No refresh token is ever issued; the grant works until its own expiry.
        grant.update(created_at=now, expires_at=expires_at, refresh_expires_at=expires_at)
        state = store._load()
        state["grants"][grant_id] = grant
        resources = f"grant={grant_id} client_id={client_id} kind={terms.kind}"
        write_audited(
            store,
            store._encode(state, now),
            [Change("local_auth.entry.create", "created", resources)],
            caller=caller,
            log=sel().log_api_access,
        )
    events = store._instance_events
    if events is not None and la._lists_chats(grant):
        # As for a code exchange: the grant's chat stream is open from now on.
        streams.later(events, lambda: events.prepare_if_open((grant_id,)))
    return la._grant_view(grant_id, grant), client_id, secret


def renew(
    store: la.LocalAuthorization,
    grant_id: str,
    days: int,
    *,
    caller: str,
    keep_end: Callable[[str, dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], str, str] | None:
    """Give an ``owner_remote`` grant a new secret and *days* more from now:
    ``(grant view, client_id, secret)``, or ``None`` when it is unknown or revoked.

    The old secret and every token made with it end here. The id, name, scopes and a
    pause stay, so what the grant made stays its own. An expired grant can be renewed.
    *keep_end* gets the old record under the record's lock, which it may not take, and raises
    when the grant cannot be renewed yet (``remote_woken.keep_end``)."""
    la._require_subject(caller)
    if not (1 <= days <= REMOTE_MAX_DAYS):
        raise TermsRefused(f"expires_in_days must be 1 to {REMOTE_MAX_DAYS}")
    secret = SECRET_PREFIX + secrets.token_urlsafe(32)
    with store._revocations(announce=False), la._LOCK:
        now = store._clock()
        state = store._load()
        grant = damaged.to_change(state, grant_id)
        if not la._live(grant):
            return None
        if grant.get("kind") != la.KIND_OWNER_REMOTE:
            raise TermsRefused("only an owner_remote grant can be renewed")
        if store.revoke_asked(grant_id):  # the new secret would be refused
            raise la.RevokeNotStored(grant_id)
        if keep_end is not None:
            keep_end(grant_id, grant)
        grant["secret_sha256"] = la._digest(secret)
        grant["expires_at"] = grant["refresh_expires_at"] = now + days * _DAY_SECS
        grant[la.RENEWALS] = grant.get(la.RENEWALS, 0) + 1
        resources = f"grant={grant_id} client_id={grant['client_id']} days={days}"
        write_audited(
            store,
            store._encode(state, now),
            [Change("local_auth.entry.renew", "renewed", resources)],
            caller=caller,
            log=sel().log_api_access,
        )
    return la._grant_view(grant_id, grant), str(grant["client_id"]), secret


def holds_owner_remote_record(store: la.LocalAuthorization) -> bool:
    """Whether the record holds an ``owner_remote`` grant in any status, one that has
    ended included. Raises when that cannot be told: the record, or the kind of a grant in
    it, cannot be read."""
    with la._LOCK:
        state = store._load()
    kinds: set[str | None] = {la._kind(grant) for grant in state["grants"].values()}
    kinds |= {damaged.kind_of(row) for row in damaged.set_apart_in(state, "grants").values()}
    if la.KIND_OWNER_REMOTE not in kinds and None in kinds:
        raise ValueError("local authorization record is malformed")
    return la.KIND_OWNER_REMOTE in kinds


def signed_for_remote_owner(store: la.LocalAuthorization, access_token: str) -> bool:
    """Whether this gateway signed *access_token* for an ``owner_remote`` grant. It
    admits nobody: the token may be expired or its grant revoked."""
    claims = store._claims(access_token)
    return claims is not None and claims.get("kind") == la.KIND_OWNER_REMOTE


def access_token(
    store: la.LocalAuthorization, client_id: str, secret: str, issuer: str
) -> tuple[str, dict[str, Any], str]:
    """``(grant id, token response, grant name)`` for the client id and secret of a grant made
    here. The name is for the audit row and is not part of the response.

    Raises :class:`Refused` when the pair names no live, active grant of :data:`KINDS`. The secret
    is compared in constant time, and an unknown client id costs the same comparison.
    Writes nothing."""
    presented = la._digest(secret if SECRET_RE.match(secret) else "")
    now = store._clock()
    found: tuple[str, dict[str, Any]] | None = None
    if CLIENT_ID_RE.match(client_id):
        with la._LOCK:
            grants = store._load()["grants"]
        found = next(
            (
                (gid, g)
                for gid, g in grants.items()
                if la._live(g)
                and g.get("kind") in KINDS
                and g.get("client_id") == client_id
                and not store.revoke_asked(gid)
            ),
            None,
        )
    stored = found[1].get("secret_sha256") if found is not None else None
    matches = hmac.compare_digest(presented, stored if isinstance(stored, str) else _NO_DIGEST)
    if not SECRET_RE.match(secret) or not CLIENT_ID_RE.match(client_id):
        raise Refused(MALFORMED)
    if found is None:
        raise Refused(UNKNOWN)
    if not matches:
        raise Refused(BAD_SECRET)
    grant_id, grant = found
    if grant["expires_at"] <= now:
        raise Refused(EXPIRED)
    if grant["status"] != la.ACTIVE:
        raise Refused(PAUSED)
    token = store._access_token(grant_id, grant, list(grant["scopes"]), issuer, now)
    # The issuer is the entry port's loopback origin, which the app on another machine
    # cannot reach; it knows the entry's address already.
    token.pop("crew_endpoint", None)
    return grant_id, token, damaged.shown_name(grant)


__all__ = [
    "DEFAULT_DAYS",
    "EntryTerms",
    "MAX_DAYS",
    "Refused",
    "TermsRefused",
    "access_token",
    "create",
]
