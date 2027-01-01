"""An installed App's grant: the Crew API credential the gateway gives an App the owner turned on.

The grant is a record in the one record local authorization keeps
(:mod:`kiro_crew.dashboard.local_authorization`), with ``kind`` ``installed`` and the
App's name as ``app`` and ``client_id``. This module is the only writer of that kind,
and nothing a request carries reaches it: its callers are the App lifecycle
(:mod:`kiro_crew.apps.crew_api_grant`) and the App's token exchange. Every other rule
is local authorization's: :meth:`LocalAuthorization.verify` judges the token, the
Owner grant routes list, pause and revoke the grant, and a session the token starts
belongs to the grant (``crew_api_app_turn``).

* :func:`turn_on` runs when the owner turns the App on. It makes the grant, or resumes
  one paused because the App was off, and sets its scopes and Bots to what the owner
  approved. A grant paused by the owner stays paused. An App whose owner approved no
  scope but a tool for its own Bots' work gets a grant with no scopes: its token opens
  no route a scope guards, and the grant carries the owner's pause and revoke.
* :func:`turn_off` pauses it with ``pause.by`` ``app_off``; only :func:`turn_on`
  resumes such a pause. :meth:`LocalAuthorization.verify` also reads the owner-enable
  marker on every request, so an App that is off is refused when this write failed.
* :func:`narrow` only takes scopes away; it is what an App record write that is not an
  enable may do.
* :func:`remove` revokes every grant of the App, for its uninstall.
* :func:`access_token` signs a 5-minute access token for the App's grant. No refresh
  token is ever issued: the App asks again with its own secret.

One App has at most one live grant: :func:`turn_on` revokes any other first.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from kiro_crew.apps.crew_api_grant import (
    INSTALLED_ONLY_SCOPES,
    INSTALLED_SCOPES,
    UNATTENDED_ENTITLEMENT,
    installed_scopes,
    own_bot_tools,
    same_install_digest,
    unattended_entries,
    unattended_tools,
)
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_damaged as damaged
from kiro_crew.dashboard.local_authorization_audit import Change, write_audited
from kiro_crew.sel import sel

#: What an installed App's grant records as its end. Every reader of the record
#: compares ``expires_at``, so the grant gets one far away: it lasts while the App is
#: installed and ends only by a revoke.
INSTALLED_HORIZON_SECS: Final = 100 * 365 * 24 * 3600

#: Why :func:`access_token` gives no token.
NO_GRANT: Final = "no_grant"
PAUSED: Final = "paused"


class NoInstalledGrant(Exception):
    """No token for the App: it has no live grant (:data:`NO_GRANT`) or it is paused
    (:data:`PAUSED`)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class InstalledTerms:
    """What the owner approved for an App: its name as shown, its Crew API scopes, and
    which install of the App they approved (``crew_api_grant.install_of``). The grant's
    Bots are not here: they are read from the App's page on every request
    (``crew_api_grant.ticked_bot_names``)."""

    display_name: str
    scopes: list[str]
    install: str = ""
    #: The Bot memory the owner chose (``bot_grant_store``); ``None`` keeps the grant's.
    memory: str | None = None


def _live_of(state: Mapping[str, Any], app: str) -> list[tuple[str, dict[str, Any]]]:
    return [
        (grant_id, grant)
        for grant_id, grant in state["grants"].items()
        if la._live(grant) and grant.get("kind") == la.KIND_INSTALLED and grant.get("app") == app
    ]


def _damaged_of(
    state: Mapping[str, Any], app: str, install: str | None = None
) -> list[tuple[str, dict[str, Any]]]:
    """*app*'s damaged grants, for a caller that revokes them; not one of *install*."""
    ids = [
        gid
        for gid, row in damaged.apps(state).items()
        if row["app"] == app and not same_install_digest(row.get("install"), install)
    ]
    return [(gid, g) for gid in ids if (g := damaged.to_revoke(state, gid)) is not None]


def _change(operation: str, grant_id: str, app: str, done: str) -> Change:
    return Change(f"local_auth.installed.{operation}", done, f"grant={grant_id} app={app}")


def _write(
    store: la.LocalAuthorization, serialized: str, changes: Iterable[Change], caller: str
) -> None:
    write_audited(store, serialized, changes, caller=caller, log=sel().log_api_access)


#: Every entitlement only an installed App's grant holds, in the order a grant lists them.
_INSTALLED_ONLY_ENTITLEMENTS: Final = (*INSTALLED_ONLY_SCOPES.values(), UNATTENDED_ENTITLEMENT)


def _entitled_by(entitlement: object, approved: Iterable[str]) -> bool:
    """Whether the *approved* ``permissions.crewApi`` entries give *entitlement*: the
    installed-only scope it goes with, or for ``turns.unattended`` at least one tool."""
    approved = list(approved)
    if entitlement == UNATTENDED_ENTITLEMENT:
        return bool(unattended_tools(approved))
    return any(INSTALLED_ONLY_SCOPES.get(s) == entitlement for s in approved)


def earns_grant(approved: Iterable[str]) -> bool:
    """Whether the *approved* ``permissions.crewApi`` entries need a grant: a scope, or a
    tool the App's turns on its own Bots run unasked, which are judged by the grant."""
    approved = list(approved)
    return bool(installed_scopes(approved) or own_bot_tools(approved))


#: The Bot memory an owner may give an installed App's ``bots:chat`` grant: ``read``,
#: the default, or ``read_write``, given only when the owner picks it.
BOT_MEMORY_CHOICES: Final = ("read", "read_write")


def _apply(grant: dict[str, Any], terms: InstalledTerms) -> None:
    """Set *grant*'s scopes, name and Bots to *terms*, with the meanings the install showed."""
    scopes = installed_scopes(terms.scopes)
    grant["client_name"] = terms.display_name[: la.CLIENT_NAME_MAX]
    grant["scopes"] = scopes
    # An installed-only scope's entitlement is held exactly while the scope is, and
    # ``turns.unattended`` while the owner approved a tool for it.
    approved = scopes + unattended_entries(terms.scopes)
    grant["entitlements"] = [e for e in _INSTALLED_ONLY_ENTITLEMENTS if _entitled_by(e, approved)]
    grant["install"] = terms.install
    # The install showed what bots:chat means; the memory default is local
    # authorization's own. The grant takes the Bot memory the owner chose (*terms*), or
    # keeps its own; a grant that newly holds bots:chat with no choice starts at read.
    grant["bots_chat_terms"] = la.BOTS_CHAT_TERMS if la.BOTS_CHAT in scopes else None
    chosen = terms.memory if terms.memory is not None else grant.get("memory")
    grant["memory"] = (
        (chosen if chosen in BOT_MEMORY_CHOICES else la.MEMORY_DEFAULT)
        if la.BOTS_CHAT in scopes
        else None
    )


def turn_on(
    store: la.LocalAuthorization,
    app: str,
    terms: InstalledTerms,
    *,
    caller: str,
    create: bool = True,
) -> str | None:
    """Give *app* its grant now that the owner turned it on; its id, or ``None`` when
    the owner approved nothing that needs one (then any grant it had is revoked), or
    when it has none and *create* is false."""
    la._require_subject(caller)
    with store._revocations() as revoked, la._LOCK:
        now = store._clock()
        state = store._load()
        live = _live_of(state, app)
        earned = earns_grant(terms.scopes)
        # A grant of an earlier install of this name is never this install's: a
        # reinstall gets a new grant, whatever an uninstall could not revoke. Nor is one
        # the owner asked to revoke kept: this write revokes it.
        same = [
            (gid, g)
            for gid, g in live
            if same_install_digest(g.get("install"), terms.install) and not store.revoke_asked(gid)
        ]
        keep = same[-1] if same and earned else None
        # Decided under the lock that also revokes, so a revoke cannot slip between.
        make = earned and create
        ended = [(gid, g) for gid, g in live if keep is None or gid != keep[0]]
        ended += _damaged_of(state, app)
        for _gid, old in ended:
            la._revoke(old, now)
        if keep is None and not make:
            if not ended:
                return None
            serialized = store._encode(state, now)
            changes = [_change("revoke", gid, app, "revoked") for gid, _grant in ended]
            _write(store, serialized, changes, caller)
            revoked.extend(gid for gid, _grant in ended)
            return None
        if keep is None:
            grant_id = "grt_" + secrets.token_urlsafe(12)
            grant: dict[str, Any] = {
                "namespace": la.NAMESPACE,
                "kind": la.KIND_INSTALLED,
                "app": app,
                "client_id": app,
                "entitlements": [],
                "status": la.ACTIVE,
                "created_at": now,
                "expires_at": now + INSTALLED_HORIZON_SECS,
                "refresh_expires_at": now + INSTALLED_HORIZON_SECS,
                "refresh_n": 0,
            }
            state["grants"][grant_id] = grant
            operation = "create"
        else:
            grant_id, grant = keep
            operation = "update"
            if damaged.shown_pause(grant).get("by") == la.PAUSED_BY_APP_OFF:
                grant["status"] = la.ACTIVE
                grant.pop("pause", None)
                operation = "resume"
        _apply(grant, terms)
        serialized = store._encode(state, now)
        changes = [_change("revoke", gid, app, "revoked") for gid, _grant in ended]
        changes.append(_change(operation, grant_id, app, "updated"))
        _write(store, serialized, changes, caller)
        revoked.extend(gid for gid, _grant in ended)
        return grant_id


def turn_off(store: la.LocalAuthorization, app: str, *, caller: str) -> str | None:
    """Pause *app*'s grant because the App is off; its id, or ``None`` when it has none.

    A grant the owner paused keeps that pause and its time. Nothing is written for a
    grant already paused, and then no lock of the record is taken."""
    la._require_subject(caller)
    live = _live_of(store._read(), app)
    if not live or live[-1][1]["status"] == la.PAUSED:
        return live[-1][0] if live else None
    # On the event loop it waits for no lock.
    with store._revocations(announce=False), la._unwaited_on_loop(la._LOCK):
        now = store._clock()
        state = store._load()
        live = _live_of(state, app)
        if not live:
            return None
        grant_id, grant = live[-1]
        if grant["status"] == la.PAUSED:
            return grant_id
        grant["status"] = la.PAUSED
        grant["pause"] = {"by": la.PAUSED_BY_APP_OFF, "at": int(now)}
        serialized = store._encode(state, now)
        _write(store, serialized, [_change("pause", grant_id, app, "updated")], caller)
        return grant_id


def narrow(store: la.LocalAuthorization, app: str, scopes: Iterable[str], *, caller: str) -> None:
    """Keep only *scopes* on *app*'s grant: never adds one, never resumes it. A grant
    left with nothing that needs one (:func:`earns_grant`) is revoked; one left with no
    unattended tool loses ``turns.unattended``."""
    la._require_subject(caller)
    allowed = set(scopes)
    tools = unattended_entries(sorted(allowed))
    own_bots = bool(own_bot_tools(allowed))

    def narrower(grant: Mapping[str, Any]) -> bool:
        held = set(grant.get("scopes", ()))
        return (
            not held <= allowed
            or not (held or own_bots)
            or (UNATTENDED_ENTITLEMENT in grant.get("entitlements", ()) and not tools)
        )

    # A change that drops nothing takes no lock of the record, so it waits for none.
    if not any(narrower(g) for _gid, g in _live_of(store._read(), app)):
        return
    # On the event loop a lock held elsewhere refuses the change (``la.RecordBusy``).
    with store._revocations() as revoked, la._unwaited_on_loop(la._LOCK):
        now = store._clock()
        state = store._load()
        live = _live_of(state, app)
        changed = [(gid, g) for gid, g in live if narrower(g)]
        if not changed:
            return
        for grant_id, grant in changed:
            kept = [s for s in grant["scopes"] if s in allowed]
            if kept or own_bots:
                grant["scopes"] = kept
                grant["entitlements"] = [
                    e for e in grant.get("entitlements", ()) if _entitled_by(e, kept + tools)
                ]
            else:
                la._revoke(grant, now)
        serialized = store._encode(state, now)
        changes = [
            _change("revoke" if g["status"] == "revoked" else "narrow", gid, app, "updated")
            for gid, g in changed
        ]
        _write(store, serialized, changes, caller)
        revoked.extend(gid for gid, g in changed if g["status"] == "revoked")


def apps_with_grant(store: la.LocalAuthorization) -> list[str]:
    """The Apps that have a live grant, active or paused, or a damaged one."""
    state = store._read()
    names = {
        str(g.get("app", ""))
        for g in state["grants"].values()
        if la._live(g) and g.get("kind") == la.KIND_INSTALLED
    }
    return sorted(names | {str(row["app"]) for row in damaged.apps(state).values()})


def remove(
    store: la.LocalAuthorization, app: str, *, caller: str, install: str | None = None
) -> list[str]:
    """Revoke every grant of *app*, for its uninstall; the ids revoked. With *install* the
    grant of that install (``crew_api_grant.install_of``) is kept. A change that ends
    nothing takes no lock of the record."""
    la._require_subject(caller)

    def ended(state: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        live = _live_of(state, app)
        gone = [(gid, g) for gid, g in live if not same_install_digest(g.get("install"), install)]
        return gone + _damaged_of(state, app, install)

    if not ended(store._read()):
        return []
    with store._revocations() as revoked, la._LOCK:
        now = store._clock()
        state = store._load()
        live = ended(state)
        if not live:
            return []
        for _gid, grant in live:
            la._revoke(grant, now)
        serialized = store._encode(state, now)
        changes = [_change("revoke", gid, app, "revoked") for gid, _grant in live]
        _write(store, serialized, changes, caller)
        ids = [gid for gid, _grant in live]
        revoked.extend(ids)
        return ids


def memory_of(store: la.LocalAuthorization, app: str) -> str | None:
    """The Bot memory of *app*'s live grant, or ``None`` when it has none that holds
    ``bots:chat``. Waits for no lock."""
    live = _live_of(store._read(), app)
    if not live or la.BOTS_CHAT not in live[-1][1].get("scopes", ()):
        return None
    memory = live[-1][1].get("memory")
    return memory if memory in BOT_MEMORY_CHOICES else la.MEMORY_DEFAULT


def set_memory(store: la.LocalAuthorization, app: str, memory: str, *, caller: str) -> str | None:
    """Set the Bot memory of *app*'s live grant to the owner's choice; its id, or
    ``None`` when it has no grant that holds ``bots:chat``. Raises ``ValueError`` for a
    choice not in :data:`BOT_MEMORY_CHOICES`. Never changes a scope or the grant's state."""
    la._require_subject(caller)
    if memory not in BOT_MEMORY_CHOICES:
        raise ValueError("memory must be read or read_write")
    with store._revocations(announce=False), la._LOCK:
        now = store._clock()
        state = store._load()
        live = _live_of(state, app)
        if not live or la.BOTS_CHAT not in live[-1][1].get("scopes", ()):
            return None
        grant_id, grant = live[-1]
        if grant.get("memory") == memory:
            return grant_id
        grant["memory"] = memory
        serialized = store._encode(state, now)
        _write(store, serialized, [_change("memory", grant_id, app, "updated")], caller)
        return grant_id


def grant_id_of(store: la.LocalAuthorization, app: str) -> str | None:
    """The id of *app*'s live grant, active or paused, or ``None``. Waits for no lock."""
    live = _live_of(store._read(), app)
    return live[-1][0] if live else None


def made_bots_of(store: la.LocalAuthorization, app: str) -> list[str]:
    """The Bots *app*'s grant reaches now because the App made them, ticked or not. None
    unless the grant passes the check its token passes (``active_now``). Raises on the
    damaged roster a request is refused for."""
    from kiro_crew.config.loader import KiroCrewConfig  # noqa: PLC0415
    from kiro_crew.dashboard.crew_api_bots import _bot_identities  # noqa: PLC0415

    with la._LOCK:
        live = _live_of(store._load(), app)
    if not live or not store.active_now(live[-1][0]):
        return []
    return la._installed_bots(live[-1][1], _bot_identities(KiroCrewConfig.load()))[1]


def access_token(
    store: la.LocalAuthorization,
    app: str,
    issuer: str,
    *,
    presented_install: str | None = None,
) -> dict[str, Any]:
    """A 5-minute access token for *app*'s grant, in the token response's shape without
    a refresh token. Raises :class:`NoInstalledGrant` when it has no live grant, or its
    grant is paused, the App is off, or the grant was made for an earlier install of the
    App's name. An exchange must also match *presented_install*, the identity of the
    secret it already validated; in-process callers present no secret. Writes nothing."""
    # Deferred: the apps lifecycle imports this module.
    from kiro_crew.apps.crew_api_grant import same_install

    now = store._clock()
    with la._LOCK:
        live = _live_of(store._load(), app)
    if not live or store.revoke_asked(live[-1][0]):
        raise NoInstalledGrant(NO_GRANT)
    grant_id, grant = live[-1]
    if presented_install is not None and not same_install_digest(
        grant.get("install"), presented_install
    ):
        raise NoInstalledGrant(NO_GRANT)
    if not same_install(grant.get("install"), app):
        raise NoInstalledGrant(NO_GRANT)
    if grant["status"] != la.ACTIVE or la._app_off(grant):
        raise NoInstalledGrant(PAUSED)
    return store._access_token(grant_id, grant, la._effective_scopes(grant), issuer, now)


__all__ = [
    "BOT_MEMORY_CHOICES",
    "INSTALLED_SCOPES",
    "InstalledTerms",
    "NoInstalledGrant",
    "access_token",
    "apps_with_grant",
    "earns_grant",
    "grant_id_of",
    "installed_scopes",
    "memory_of",
    "narrow",
    "remove",
    "set_memory",
    "turn_off",
    "turn_on",
]
