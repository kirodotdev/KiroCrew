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
  approved. A grant paused by the owner stays paused.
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
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from kiro_crew.apps.crew_api_grant import (
    INSTALLED_ONLY_SCOPES,
    INSTALLED_SCOPES,
    UNATTENDED_ENTITLEMENT,
    installed_scopes,
    same_install_digest,
    unattended_entries,
    unattended_tools,
)
from kiro_crew.dashboard import local_authorization as la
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


def _live_of(state: Mapping[str, Any], app: str) -> list[tuple[str, dict[str, Any]]]:
    return [
        (grant_id, grant)
        for grant_id, grant in state["grants"].items()
        if la._live(grant) and grant.get("kind") == la.KIND_INSTALLED and grant.get("app") == app
    ]


def _audit(operation: str, caller: str, grant_id: str, app: str, outcome: str) -> None:
    sel().log_api_access(
        caller=caller,
        operation=f"local_auth.installed.{operation}",
        outcome=outcome,
        source="local-authorization",
        resources=f"grant={grant_id} app={app}",
        critical=True,
    )


#: Every entitlement only an installed App's grant holds, in the order a grant lists them.
_INSTALLED_ONLY_ENTITLEMENTS: Final = (*INSTALLED_ONLY_SCOPES.values(), UNATTENDED_ENTITLEMENT)


def _entitled_by(entitlement: object, approved: Iterable[str]) -> bool:
    """Whether the *approved* ``permissions.crewApi`` entries give *entitlement*: the
    installed-only scope it goes with, or for ``turns.unattended`` at least one tool."""
    approved = list(approved)
    if entitlement == UNATTENDED_ENTITLEMENT:
        return bool(unattended_tools(approved))
    return any(INSTALLED_ONLY_SCOPES.get(s) == entitlement for s in approved)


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
    # authorization's own.
    grant["bots_chat_terms"] = la.BOTS_CHAT_TERMS if la.BOTS_CHAT in scopes else None
    grant["memory"] = la.MEMORY_DEFAULT if la.BOTS_CHAT in scopes else None


def turn_on(
    store: la.LocalAuthorization, app: str, terms: InstalledTerms, *, caller: str
) -> str | None:
    """Give *app* its grant now that the owner turned it on; its id, or ``None`` when
    the owner approved no scope it may hold (then any grant it had is revoked)."""
    la._require_subject(caller)
    now = store._clock()
    with store._revocations() as revoked, la._LOCK:
        state = store._load()
        live = _live_of(state, app)
        scopes = installed_scopes(terms.scopes)
        # A grant of an earlier install of this name is never this install's: a
        # reinstall gets a new grant, whatever an uninstall could not revoke.
        same = [(gid, g) for gid, g in live if same_install_digest(g.get("install"), terms.install)]
        keep = same[-1] if same and scopes else None
        ended = [(gid, g) for gid, g in live if keep is None or gid != keep[0]]
        for _gid, old in ended:
            la._revoke(old, now)
        if keep is None and not scopes:
            if not ended:
                return None
            serialized = store._encode(state, now)
            for gid, _grant in ended:
                _audit("revoke", caller, gid, app, "revoked")
            store._write(serialized)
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
            if (grant.get("pause") or {}).get("by") == la.PAUSED_BY_APP_OFF:
                grant["status"] = la.ACTIVE
                grant.pop("pause", None)
                operation = "resume"
        _apply(grant, terms)
        serialized = store._encode(state, now)
        for gid, _grant in ended:
            _audit("revoke", caller, gid, app, "revoked")
        _audit(operation, caller, grant_id, app, "updated")
        store._write(serialized)
        revoked.extend(gid for gid, _grant in ended)
        return grant_id


def turn_off(store: la.LocalAuthorization, app: str, *, caller: str) -> str | None:
    """Pause *app*'s grant because the App is off; its id, or ``None`` when it has none.

    A grant the owner paused keeps that pause and its time. Nothing is written for a
    grant already paused."""
    la._require_subject(caller)
    now = store._clock()
    # A pause revokes nothing, but its write may drop an expired grant whose stream goes.
    with store._revocations(announce=False), la._LOCK:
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
        _audit("pause", caller, grant_id, app, "updated")
        store._write(serialized)
        return grant_id


def narrow(store: la.LocalAuthorization, app: str, scopes: Iterable[str], *, caller: str) -> None:
    """Keep only *scopes* on *app*'s grant: never adds one, never resumes it. A grant
    left with no scope is revoked; one left with no unattended tool loses
    ``turns.unattended``."""
    la._require_subject(caller)
    allowed = set(scopes)
    tools = unattended_entries(sorted(allowed))
    now = store._clock()

    def narrower(grant: Mapping[str, Any]) -> bool:
        return not set(grant.get("scopes", ())) <= allowed or (
            UNATTENDED_ENTITLEMENT in grant.get("entitlements", ()) and not tools
        )

    with store._revocations() as revoked, la._LOCK:
        state = store._load()
        live = _live_of(state, app)
        changed = [(gid, g) for gid, g in live if narrower(g)]
        if not changed:
            return
        for grant_id, grant in changed:
            kept = [s for s in grant["scopes"] if s in allowed]
            if kept:
                grant["scopes"] = kept
                grant["entitlements"] = [
                    e for e in grant.get("entitlements", ()) if _entitled_by(e, kept + tools)
                ]
            else:
                la._revoke(grant, now)
        serialized = store._encode(state, now)
        for grant_id, grant in changed:
            ended = grant["status"] == "revoked"
            _audit("revoke" if ended else "narrow", caller, grant_id, app, "updated")
        store._write(serialized)
        revoked.extend(gid for gid, g in changed if g["status"] == "revoked")


def _reconcile_step(
    grant: Mapping[str, Any],
    installs: Mapping[str, str],
    on: set[str],
    unread: frozenset[str] = frozenset(),
) -> str | None:
    """What :func:`reconcile` does to *grant*: ``"revoke"``, ``"pause"`` or ``None``.

    An App in *unread* is still on disk but its install could not be read: its grant is
    left as it is (its token is refused meanwhile, because ``verify`` reads the install
    too), so a record that reads again keeps the grant and its conversations."""
    if not la._live(grant) or grant.get("kind") != la.KIND_INSTALLED:
        return None
    app = str(grant.get("app", ""))
    if app not in installs and app in unread:
        return None
    if not same_install_digest(grant.get("install"), installs.get(app)):
        return "revoke"
    if app not in on and grant["status"] == la.ACTIVE:
        return "pause"
    return None


def reconcile(
    store: la.LocalAuthorization,
    installs: Mapping[str, str],
    enabled: Iterable[str],
    *,
    caller: str,
    still_there: Callable[[str], bool] | None = None,
) -> list[str]:
    """Revoke every installed grant whose App is gone or was reinstalled, and
    pause one whose App is off; the ids revoked. Never makes or resumes a grant.

    *installs* maps each installed App to ``crew_api_grant.install_of``; *enabled* names
    the Apps the owner has enabled now. *still_there* says whether an App missing from
    *installs* may still be on disk; such an App's grant is kept, not revoked. For a
    gateway start, where an uninstall whose revoke failed is finished."""
    la._require_subject(caller)
    on = set(enabled)
    with la._LOCK:
        read = {
            gid: g
            for gid, g in store._load()["grants"].items()
            if la._live(g) and g.get("kind") == la.KIND_INSTALLED
        }
    # Only the grants read here are judged: one an enable makes after this read is for
    # an App *installs* never listed, and is that enable's to keep.
    missing = {str(g.get("app", "")) for g in read.values() if g.get("app") not in installs}
    # Read with the record lock let go: it looks at the App's files.
    unread = frozenset(a for a in missing if still_there is not None and still_there(a))
    # A start with nothing to change writes nothing, not even the event stream.
    with la._LOCK:
        grants = store._load()["grants"]
        if not any(_reconcile_step(grants[g], installs, on, unread) for g in read if g in grants):
            return []
    now = store._clock()
    with store._revocations() as revoked, la._LOCK:
        state = store._load()
        ended: list[tuple[str, str]] = []
        paused: list[tuple[str, str]] = []
        for grant_id, grant in state["grants"].items():
            if grant_id not in read:
                continue
            step = _reconcile_step(grant, installs, on, unread)
            app = str(grant.get("app", ""))
            if step == "revoke":
                la._revoke(grant, now)
                ended.append((grant_id, app))
            elif step == "pause":
                grant["status"] = la.PAUSED
                grant["pause"] = {"by": la.PAUSED_BY_APP_OFF, "at": int(now)}
                paused.append((grant_id, app))
        if not ended and not paused:
            return []
        serialized = store._encode(state, now)
        for grant_id, app in ended:
            _audit("revoke", caller, grant_id, app, "revoked")
        for grant_id, app in paused:
            _audit("pause", caller, grant_id, app, "updated")
        store._write(serialized)
        revoked.extend(gid for gid, _app in ended)
        return [gid for gid, _app in ended]


def remove(store: la.LocalAuthorization, app: str, *, caller: str) -> list[str]:
    """Revoke every grant of *app*, for its uninstall; the ids revoked."""
    la._require_subject(caller)
    now = store._clock()
    with store._revocations() as revoked, la._LOCK:
        state = store._load()
        live = _live_of(state, app)
        if not live:
            return []
        for _gid, grant in live:
            la._revoke(grant, now)
        serialized = store._encode(state, now)
        for gid, _grant in live:
            _audit("revoke", caller, gid, app, "revoked")
        store._write(serialized)
        ids = [gid for gid, _grant in live]
        revoked.extend(ids)
        return ids


def grant_id_of(store: la.LocalAuthorization, app: str) -> str | None:
    """The id of *app*'s live grant, active or paused, or ``None``."""
    with la._LOCK:
        live = _live_of(store._load(), app)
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
    if not live:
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
    "INSTALLED_SCOPES",
    "InstalledTerms",
    "NoInstalledGrant",
    "access_token",
    "grant_id_of",
    "installed_scopes",
    "narrow",
    "reconcile",
    "remove",
    "turn_off",
    "turn_on",
]
