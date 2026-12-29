"""Local authorization: scoped, revocable Crew API tokens for an app on this machine.

OAuth 2.1 authorization code with PKCE (S256, public clients), served by this gateway
(the Crew API RFC, "Local authorization"). This module is the state and the rules; the
four routes are in :mod:`kiro_crew.dashboard.routes.local_authorization`.

* An app records a grant request. Nothing here lets the app answer it: only
  :meth:`LocalAuthorization.decide`, which only the owner's side calls, approves or denies.
* After the owner approves, the app gets a one-time code on its loopback redirect
  address and exchanges it, with the PKCE verifier, for a 5-minute access token and a
  rotating refresh token. A code or refresh token that shows up twice revokes the grant.
  The refresh token names its grant and its place in the rotation under a MAC, so the
  grant keeps one counter however often it rotates.
* :meth:`LocalAuthorization.verify` is the one check a route needs: it answers who the
  app is and what it may do, or ``None``. It reads the grant on every call, so a revoked
  grant is refused on the next request.
* A grant that becomes revoked, by the owner, by the app or because a code or refresh
  token came back, is announced as ``grant.revoked`` on the instance stream
  (``crew_api_instance_events``) once the record that revokes it is written, and after
  :data:`_LOCK` is let go: the stream's lock and this one are never held together. The
  revoke is in effect before that, also while a write to a stream hangs
  (:mod:`kiro_crew.dashboard.local_authorization_streams`). A grant that expires is not
  announced.
* A revoke the owner asked for that could not be stored keeps the grant refused in this
  process until the owner asks again and it is
  (:mod:`kiro_crew.dashboard.local_authorization_revoke_asked`).
* A grant's own instance stream goes with the grant: once a write of the record that
  revokes a grant, or drops one past its expiry, has succeeded, the grant's stream
  file and markers are removed, after :data:`_LOCK` is let go
  (:meth:`LocalAuthorization._revocations`).
* An app asks for entitlements (the Crew API RFC, "Scopes and entitlements") in the
  ``entitlements`` parameter, and gets only those the owner gives in the decision: none
  when the owner names none. The access token carries them as ``ent``, and
  :meth:`LocalAuthorization.verify` keeps only those the grant's record still holds, so
  one the owner takes back (:meth:`LocalAuthorization.update`) is gone on the next request.
* The owner can pause a grant and resume it (:meth:`LocalAuthorization.update`,
  :meth:`LocalAuthorization.resume`). A paused grant keeps its tokens: they refresh and
  can be revoked, and ``crew_api_auth`` refuses them with ``grant_paused``. A revoke
  ends a paused grant as it ends an active one, ``grant.revoked`` included, and a
  pause stops no clock. A pause or a resume is announced on no stream.
* The owner can set the requests a minute a grant may make (:data:`RATE_LIMIT`, through
  :meth:`LocalAuthorization.update`). :meth:`LocalAuthorization.verify` reads it with the
  grant, so ``crew_api_auth`` counts against it from the next request.

Requests and grants are one JSON record under ``member-records/local-grants/``, which no
sandbox can read or write. Codes are stored as SHA-256 digests only, and no refresh token
is stored at all.
The access token is a JWT signed with a key derived from the gateway's own signing key.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, TypeGuard
from urllib.parse import urlencode, urlsplit

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, fsync_dir, on_event_loop, read_bytes_with_retry
from kiro_crew.dashboard import (
    crew_api_chat_names,
    crew_api_knowledge_terms,
    crew_api_memory_terms,
)
from kiro_crew.dashboard import local_authorization_damaged as damaged
from kiro_crew.dashboard import local_authorization_revoke_asked as revoke_asked
from kiro_crew.dashboard import local_authorization_roots as roots_terms
from kiro_crew.dashboard import local_authorization_streams as streams
from kiro_crew.dashboard import (
    remote_credential_stops,
)
from kiro_crew.dashboard.crew_api_instance_events import (
    InstanceLog,
    gateway_instance_log,
)
from kiro_crew.dashboard.local_authorization_audit import Change, write_audited

# The refusals are part of this module's surface: callers name them ``la.<Name>``.
from kiro_crew.dashboard.local_authorization_bots import (  # noqa: F401 -- re-exported
    MAX_REQUESTED_BOTS,
    bot_identities,
    validate_bots,
)
from kiro_crew.dashboard.local_authorization_errors import AuthError as AuthError
from kiro_crew.dashboard.local_authorization_errors import BotsNotHeld as BotsNotHeld
from kiro_crew.dashboard.local_authorization_errors import BotsNotRequested as BotsNotRequested
from kiro_crew.dashboard.local_authorization_errors import (
    EntitlementsNotHeld as EntitlementsNotHeld,
)
from kiro_crew.dashboard.local_authorization_errors import (
    EntitlementsNotRequested as EntitlementsNotRequested,
)
from kiro_crew.dashboard.local_authorization_errors import (
    InstalledGrantField as InstalledGrantField,
)
from kiro_crew.dashboard.local_authorization_errors import (
    MemoryGlobalNotGiven as MemoryGlobalNotGiven,
)
from kiro_crew.dashboard.local_authorization_errors import (
    MemorySettingUnknown as MemorySettingUnknown,
)
from kiro_crew.dashboard.local_authorization_errors import PausedByAppOff as PausedByAppOff
from kiro_crew.dashboard.local_authorization_errors import RemoteGrantField as RemoteGrantField
from kiro_crew.dashboard.local_authorization_errors import (
    RequestAlreadyAnswered as RequestAlreadyAnswered,
)
from kiro_crew.dashboard.local_authorization_errors import RootsNotHeld as RootsNotHeld
from kiro_crew.dashboard.local_authorization_errors import RootsNotRequested as RootsNotRequested
from kiro_crew.dashboard.local_authorization_errors import (
    ScopeNeedsEntitlement as ScopeNeedsEntitlement,
)
from kiro_crew.dashboard.local_authorization_errors import ScopesNotRequested as ScopesNotRequested
from kiro_crew.dashboard.local_authorization_errors import UnknownRequest as UnknownRequest
from kiro_crew.dashboard.local_authorization_given import GIVEN, Given, given_by
from kiro_crew.dashboard.local_authorization_revoke_asked import Attempt
from kiro_crew.dashboard.token_auth_tokens import _b64url_decode, _b64url_encode, _ct_eq
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: The record kind under ``member-records/``; one of ``member_records.RECORD_KINDS``.
LOCAL_GRANTS_KIND = "local-grants"
#: Stored on every request and grant. One fixed value today.
NAMESPACE = "default"
TOKEN_TYP = "kiro-crew-local+jwt"
#: The two reasons ``LocalAuthorization.refused_as`` gives for a token this gateway signed.
EXPIRED = "expired"
REVOKED = "revoked"
#: The statuses a grant's record holds. ``paused`` keeps the grant and its tokens, and
#: refuses its app on every route but its own grant's (``crew_api_auth``). A build
#: that knows only ``active`` reads a paused grant as unusable, so it refuses it.
ACTIVE = "active"
PAUSED = "paused"
#: Who paused a grant, kept as ``pause.by``. Only the owner pauses a local grant.
PAUSED_BY_USER = "user"
#: The ``pause.by`` of an installed App's grant while the App is turned off. Only
#: turning the App on again resumes it (:mod:`local_authorization_installed`).
PAUSED_BY_APP_OFF = "app_off"
#: :meth:`LocalAuthorization.in_memory_stop`: a stop only the record replacing the file holds.
STOP_PENDING = "pending"
#: :meth:`LocalAuthorization.in_memory_stop`: a stop the record this process wrote or read holds.
STOP_WRITTEN = "written"
#: A grant's ``kind`` (:func:`_kind`); the installed and entry modules write the last three.
KIND_LOCAL = "local"
KIND_INSTALLED = "installed"
KIND_ENTRY = "entry"
#: The owner's own credential for a program on another machine (``crew_api_owner_remote``).
KIND_OWNER_REMOTE = "owner_remote"
#: The record key, and the contract field, of the requests a minute the owner lowered a
#: grant to; a grant recorded without it was never lowered.
RATE_LIMIT = "rate_limit_per_minute"
#: The record key, and the token claim, of how often the owner renewed a grant
#: (``local_authorization_entry.renew``). A token made before a renewal is refused.
RENEWALS = "renewals"
#: The scopes that need no entitlement. Local authorization gives these and, only with
#: their entitlement, those in :data:`ENTITLED_SCOPES`.
SCOPES: tuple[str, ...] = (
    "responses:write",
    "conversations:read",
    "instance:read",
    "bots:chat",
    "bots:read",
    "bots:wake",
    "artifacts:read",
    "artifacts:write",
    crew_api_chat_names.SCOPE,
)
#: The scopes that need an entitlement, each with the one it needs (the Crew API RFC,
#: "Scopes and entitlements"). An app may ask for such a scope only together with its
#: entitlement, and the owner gives the scope only together with it.
ENTITLED_SCOPES: Mapping[str, str] = MappingProxyType(
    {
        "notifications:send": "notifications.send",
        "schedules:manage": "schedules.manage",
        "workflows:run": "workflows.run",
        "memory:read": "memory.read",
        "knowledge:read": "knowledge.read",
    }
)
#: The entitlement that lets the owner turn on a grant's Global memory switch
#: (``memory_global``), which ``memory:read`` needs before recall answers. It unlocks no
#: scope by itself.
MEMORY_GLOBAL = crew_api_memory_terms.ENTITLEMENT
#: The entitlements an app may ask for here and the owner may give. ``quota.elevated``
#: is not among them: the quota it unlocks is not built, so local authorization gives
#: it to no app yet.
ENTITLEMENTS: tuple[str, ...] = (*ENTITLED_SCOPES.values(), MEMORY_GLOBAL)
BOTS_CHAT = "bots:chat"
#: Only an installed App's grant holds it (``apps.crew_api_grant.INSTALLED_ONLY_SCOPES``).
BOTS_CREATE = "bots:create"
CHATS_LIST = crew_api_chat_names.SCOPE
#: Which meaning of ``bots:chat`` the owner gave it under: 2 is the meaning the Crew
#: API RFC's ``bots:chat`` amendment gives it (the Bot uses its own tools and reads its memory as the
#: grant's memory setting says). Kept on the request and on its grant; a grant whose
#: record lacks it runs no Bot until the owner agrees again.
BOTS_CHAT_TERMS = 2
#: A ``bots:chat`` grant's memory setting (the RFC, "Scopes"). ``read`` is the default
#: for a grant issued on the user's own machine, which every local grant is.
MEMORY_SETTINGS: tuple[str, ...] = ("read", "read_write", "none")
MEMORY_DEFAULT = "read"
#: What the owner is told ``bots:chat`` means before they give it, sent with a grant
#: request that asks for it. The meaning :data:`BOTS_CHAT_TERMS` numbers.
BOTS_CHAT_NOTICE = (
    "With bots:chat this app can give work to the Bots you select and read their answers. "
    "The conversation is the app's own, never the Bot's private chat. "
    "The Bot uses its own tools, and every tool call waits for your answer: nothing runs "
    "because it was approved before. When nobody answers, the Bot replies and does not act. "
    "The memory setting says what the Bot does with its own memory: read (it reads its memory "
    "and the conversation changes none of it), read_write (the conversation can also become "
    "part of its memory) or none (it neither reads nor writes it). Left out, it is read."
)

#: Which meaning of the chat list scope the owner gave it under: 1 covers every kind of
#: fact a chat row carries (its title, which agent or Bot runs it, its times, who wrote
#: last, whether it runs or waits, and which chat opened it). A field of one of those
#: kinds needs no new consent; a new kind raises this number. Kept on the request and on
#: its grant; a grant whose record lacks it lists no chat until the owner agrees again.
CHATS_LIST_TERMS = 1
#: What the owner is told the chat list scope means before they give it, sent with a
#: grant request that asks for it. The meaning :data:`CHATS_LIST_TERMS` numbers.
CHATS_LIST_NOTICE = (
    f"With {CHATS_LIST} this app can see the list of your chats on this Kiro Crew: each "
    "chat's title, which agent or Bot runs it, which chat opened it, when it started and "
    "last changed, who wrote last, and whether it is running or waiting for you. A title is "
    "written from a chat's first messages and can repeat a path, a name or an identifier "
    "from them; you can hide titles. The app never sees anything else written in a chat, "
    "and it cannot open, change or stop one. Incognito and temporary chats are never "
    "listed. You can pause the app or revoke it at any time."
)
#: Whether a chat list grant's rows carry titles when the owner does not say.
CHAT_TITLES_DEFAULT = True


def _scope_notices(scopes: Any) -> dict[str, str]:
    """What each requested scope the owner must be told about means."""
    notices = {BOTS_CHAT: BOTS_CHAT_NOTICE, CHATS_LIST: CHATS_LIST_NOTICE}
    notices[crew_api_knowledge_terms.SCOPE] = crew_api_knowledge_terms.NOTICE
    notices[crew_api_memory_terms.SCOPE] = crew_api_memory_terms.NOTICE
    return {scope: text for scope, text in notices.items() if scope in scopes}


# Lifetimes and pending-request limits. All but the 5-minute access token are proposals to be confirmed
# (the Crew API RFC, "Local authorization").
REQUEST_TTL_SECS = 600
CODE_TTL_SECS = 60
ACCESS_TTL_SECS = 300
REFRESH_IDLE_SECS = 24 * 3600
REFRESH_MAX_SECS = 7 * 24 * 3600
POLL_INTERVAL_SECS = 2
MAX_PENDING_PER_CLIENT = 5
MAX_PENDING = 20
# The longest value of each field an app sends that is stored, echoed or audited.
CLIENT_ID_MAX = 128
CLIENT_NAME_MAX = 80
REDIRECT_URI_MAX = 512
STATE_PARAM_MAX = 512
#: The longest code, verifier, token or scope string the token and revoke routes hash,
#: compare or parse. An access token this gateway signs stays well under it.
PRESENTED_MAX = 4096

_STATE_MAX_BYTES = 4 * 1024 * 1024
_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}\Z")
_PRINTABLE_RE = re.compile(r"^[\x20-\x7e]+\Z")
# ``lr_<grant id>.<rotation>.<MAC>``; ASCII digits only, and no leading zero, so each
# (grant, rotation) has exactly one spelling.
_REFRESH_RE = re.compile(r"lr_(grt_[A-Za-z0-9_-]{16})\.(0|[1-9][0-9]{0,15})\.([A-Za-z0-9_-]{43})")
_USER_CODE_ALPHABET = "BCDFGHJKLMNPQRSTVWXZ23456789"
#: Held around each read and write of the record in this process. A change also holds
#: :func:`_one_writer`, taken first: another process may be changing the record too.
_LOCK = threading.Lock()
#: One changing thread of this process at a time waits for the record's lock file.
_WRITER = threading.Lock()
#: How long a change waits for each of the two, :data:`_WRITER` and the lock file, before it
#: fails: twice this in all. A change reads and writes one small file and an audit row, so a
#: longer hold is a stuck holder.
RECORD_LOCK_SECS = 10.0
#: Per record path, a pair, set in one assignment: the grants that work in the last record
#: this process read or wrote (the CLI writes it too), and those that only the record now
#: replacing the file stops. No entry before the first. A grant that is not in the first is
#: stopped: paused, revoked, run out or in the record no more. A new stop moves from the
#: first to the second right before the file is replaced, under :data:`_LOCK`
#: (:meth:`LocalAuthorization._write`), so a check that must not read the file
#: (``crew_api_unattended``, under a transport's write lock) sees it at once; a write that
#: fails puts it back. The second is emptied before the write returns, so before a route
#: stops the grant's turns. A grant that works again comes in only once the record is written.
_WORKING: dict[str, tuple[frozenset[str], frozenset[str]]] = {}
#: Per record path, how often each renewed grant was renewed (:data:`RENEWALS`). Set only
#: from the record: a renewal that failed leaves the old tokens working.
_RENEWED: dict[str, dict[str, int]] = {}


class RecordNotLocked(ValueError):
    """The record's lock could not be taken, so nothing was changed: its lock file cannot be
    used, or (:class:`RecordBusy`) somebody else holds it. A ``ValueError``:
    ``InstanceLog.change`` marks its stream lost on an ``OSError``, which may follow a
    write, and this never does."""


class RecordBusy(RecordNotLocked):
    """The record's lock was not free in time, so trying again later can work."""


class RecordNotSynced(OSError):
    """The record holds the change, and syncing it to disk failed."""


class RevokeNotStored(ValueError):
    """The owner's revoke of the grant is not stored yet, so it is refused whatever its record
    says: it cannot be resumed or renewed. Nothing was changed."""


@contextmanager
def _one_writer(path: Path) -> Iterator[None]:
    """Around a whole change of the record at *path*, its read included: one at a time, in
    any thread or process. Raises :class:`RecordBusy` when either lock is not free within
    :data:`RECORD_LOCK_SECS`; on the event loop, where neither is waited for, at once.
    A lock file that cannot be used raises :class:`RecordNotLocked` from its cause. The lock
    file stays: removing it would let two in. A change that issues a token reads its clock
    inside: the wait can be longer than what it times."""
    if not _WRITER.acquire(timeout=0 if on_event_loop() else RECORD_LOCK_SECS):
        raise RecordBusy("the grant record is being changed")
    try:
        with ExitStack() as held:
            lock_file = f"{path}.lock"
            try:
                mkdirs_owner_only(path.parent)
                fd = held.enter_context(platform_compat.open_lock_file(lock_file))
                held.enter_context(platform_compat.file_lock(fd, timeout=RECORD_LOCK_SECS))
            except OSError as exc:
                if exc.errno is None:  # file_lock's own refusal: the lock is still held
                    raise RecordBusy("the grant record's lock could not be taken") from exc
                raise RecordNotLocked(
                    f"the lock file {lock_file} cannot be used ({type(exc).__name__})"
                ) from exc
            yield
    finally:
        _WRITER.release()


@contextmanager
def _unwaited_on_loop(lock: Any) -> Iterator[None]:
    """Hold *lock*. On the event loop it is not waited for: held elsewhere, it raises
    :class:`RecordBusy`."""
    if not on_event_loop():
        with lock:
            yield
        return
    if not lock.acquire(blocking=False):
        raise RecordBusy("the grant record is in use")
    try:
        yield
    finally:
        lock.release()


@dataclass(frozen=True)
class LocalCredential:
    """What a verified access token says about its caller.

    *paused* is true while the owner has paused its grant: the token is still the
    app's, and token auth refuses it with ``grant_paused`` on every route but the
    app's own grant.
    """

    client_id: str
    grant_id: str
    scopes: frozenset[str]
    namespace: str
    paused: bool = False
    #: The entitlements both the token's ``ent`` and the grant's record hold now.
    entitlements: frozenset[str] = frozenset()
    #: The grant record's kind and, for :data:`KIND_INSTALLED`, its App: never a claim.
    kind: str = KIND_LOCAL
    app: str = ""
    #: The requests a minute the owner lowered the grant to; ``None`` when not lowered.
    rate_limit_per_minute: int | None = None
    #: The name the owner reads the grant by, and when the grant itself ends.
    client_name: str = ""
    expires_at: float = 0
    #: How often the owner had renewed the grant when the token was made.
    renewals: int = 0

    def allows(self, scope: str) -> bool:
        return scope in self.scopes


def _entitlements(value: Any) -> list[str]:
    """A stored or signed entitlement list, read so that anything else is none: a value
    that is not a list of strings, a record written without the key included."""
    if not isinstance(value, list) or not all(isinstance(e, str) for e in value):
        return []
    return list(value)


def _scope_without_entitlement(scopes: Any, entitlements: Any) -> str:
    """The first of *scopes* whose entitlement is not in *entitlements*, else ``""``."""
    held = set(entitlements)
    return next((s for s in scopes if s in ENTITLED_SCOPES and ENTITLED_SCOPES[s] not in held), "")


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8", "surrogatepass")).hexdigest()


def _revoke(grant: dict[str, Any], now: float | None = None) -> None:
    """Keep a refusal until expiry; given *now*, a non-local grant's ends with its last token.
    An ``owner_remote`` one keeps its kind, for
    ``local_authorization_entry.holds_owner_remote_record``."""
    expires_at = grant.get("expires_at")
    if not damaged.readable_time(expires_at):
        expires_at = (time.time() if now is None else now) + ACCESS_TTL_SECS
    kind = _kind(grant)
    if kind != KIND_LOCAL and now is not None:
        expires_at = min(expires_at, now + ACCESS_TTL_SECS)
    grant.clear()
    grant.update(status="revoked", expires_at=expires_at)
    if kind == KIND_OWNER_REMOTE:
        grant["kind"] = kind


def _app_off(grant: Mapping[str, Any]) -> bool:
    """Whether *grant* is an installed App's that may not be used now: the owner has not
    enabled its App, the ``installed_app_crew_api`` feature preview is off, the grant
    was made for an earlier install of the App's name, or the App's folder is gone.

    Read on every request, beside the record: an App turned off is refused even when
    the pause its disable writes did not land, and an App whose folder is gone is refused
    before the start's reconcile revokes its grant (the enable marker and the secret are
    kept outside the folder, so neither says the App is gone).
    """
    if grant.get("kind") != KIND_INSTALLED:
        return False
    # Deferred: the apps package imports dashboard modules.
    from kiro_crew import edition_locks
    from kiro_crew.apps.crew_api_grant import PREVIEW_NAME, _tree_may_exist, same_install
    from kiro_crew.apps.host_exec_grants import host_exec_granted

    app = str(grant.get("app", ""))
    return (
        not edition_locks.preview_on(PREVIEW_NAME)
        or not host_exec_granted(app)
        # A grant made for an earlier install of this name.
        or not same_install(grant.get("install"), app)
        or not _tree_may_exist(app)
    )


def _effective_scopes(grant: Mapping[str, Any]) -> list[str]:
    """Stored scopes, bounded for an installed grant by the owner's live approval.

    A failed lifecycle write must not preserve withdrawn authority. An unreadable
    manifest or approval gives no scopes, and so does a grant made for an earlier
    install of the App's name: the App's live state is the replacement install's, so
    neither its approval nor the Bots ticked for it reach the old grant. Local grants
    keep their stored scopes without reading App state.
    """
    stored = list(grant.get("scopes", ()))
    if grant.get("kind") != KIND_INSTALLED:
        return stored
    # Deferred: the apps package imports dashboard modules.
    from kiro_crew.apps.crew_api_grant import _approved_now, same_install

    app = str(grant.get("app", ""))
    try:
        if not same_install(grant.get("install"), app):
            return []
        found = _approved_now(app)
        approved = set(found[0]) if found is not None else set()
    except Exception:  # noqa: BLE001 - unreadable live approval grants nothing
        return []
    return [scope for scope in stored if scope in approved]


def may_run_bots(grant: Mapping[str, Any]) -> bool:
    """Whether *grant* is active, its App on, and its ``bots:chat`` given under our terms."""
    return (
        grant.get("status") == ACTIVE
        and not _app_off(grant)
        and BOTS_CHAT in _effective_scopes(grant)
        and grant.get("bots_chat_terms") == BOTS_CHAT_TERMS
    )


def _kind(grant: Mapping[str, Any]) -> str:
    # Only the gateway writes the other kinds; any other record is local's.
    kind = grant.get("kind")
    return kind if kind in (KIND_INSTALLED, KIND_ENTRY, KIND_OWNER_REMOTE) else KIND_LOCAL


def _live(grant: Any) -> TypeGuard[dict[str, Any]]:
    """Whether *grant*'s status is one a grant keeps working under: active or paused.

    A paused grant still has its tokens, refreshes and can be revoked; what it may not
    do is decided by :data:`LocalCredential.paused`. Any other status, one a later
    build may write included, is not live, so it is refused.
    """
    return isinstance(grant, dict) and grant.get("status") in (ACTIVE, PAUSED)


def _kept_apart() -> tuple[str, str]:
    """The folders no local grant's work folder may be, hold or sit in: the Kiro Crew
    data home, and the folder of the installed Apps' own work folders under the
    workspace root the gateway works in now (its fallback included). Blocking."""
    from kiro_crew.config.loader_locations import workspace_root
    from kiro_crew.config.paths import config_dir

    return str(config_dir()), os.path.join(str(workspace_root()), "apps")


def _in_force(
    grants: dict[str, Any], now: float
) -> tuple[frozenset[str], dict[str, int], dict[str, Given]]:
    """What the first of :data:`_WORKING`, :data:`_RENEWED` and :data:`GIVEN` hold for *grants*.
    A damaged grant counts as stopped, and the others are read all the same."""
    working: set[str] = set()
    renewed: dict[str, int] = {}
    given: dict[str, Given] = {}
    for grant_id, grant in grants.items():
        try:
            if _works_now(grant, now) and grant["status"] == ACTIVE:
                working.add(grant_id)
                given[grant_id] = given_by(grant)
            if grant.get(RENEWALS):
                renewed[grant_id] = grant[RENEWALS]
        except (AttributeError, KeyError, TypeError):
            working.discard(grant_id)
    return frozenset(working), renewed, given


def _works_now(grant: Any, now: float) -> TypeGuard[dict[str, Any]]:
    """Whether *grant* is live (:func:`_live`) and neither it nor its refresh has run out."""
    return _live(grant) and min(grant["refresh_expires_at"], grant["expires_at"]) > now


def _renewable(grant: Any) -> TypeGuard[dict[str, Any]]:
    """Whether the owner may renew *grant*: their own remote credential, not revoked. Its
    record is kept past its expiry, until they revoke it."""
    return _live(grant) and grant.get("kind") == KIND_OWNER_REMOTE


def _installed_bots(
    grant: Mapping[str, Any], now_is: Mapping[str, str | None] | None
) -> tuple[list[str], list[str]]:
    """An installed App's Bots, for a grant that holds a Bot scope: ``(ticked, made)``.

    *ticked* are the ones ticked on its page now. *made* are the ones the App made
    itself, ticked or not (:func:`kiro_crew.apps.crew_api_grant.own_bot_names`), for a grant that also
    holds ``bots:create``. The grant may use both. *now_is* is :func:`bot_identities` of
    the config read now, ``None`` to read it here. Anything that cannot be read gives
    none."""
    scopes = set(_effective_scopes(grant))
    if not {BOTS_CHAT, "bots:read"} & scopes:
        return [], []
    # Deferred: the apps package imports dashboard modules.
    from kiro_crew.apps.crew_api_grant import own_bot_names, ticked_bot_names

    app = str(grant.get("app", ""))
    creates = BOTS_CREATE in scopes
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        config = KiroCrewConfig.load() if now_is is None or creates else None
        if now_is is None:
            now_is = bot_identities(config)
        ticked = ticked_bot_names(app, now_is)
        if config is None or not creates:
            return ticked, []
        # The Bots this App made from its own templates join its range (the Crew API
        # RFC, "Bot range", ``app_created``), after the ticked ones.
        return ticked, own_bot_names(app, config, now_is)
    except Exception:  # noqa: BLE001 - an unreadable page or roster gives no Bot
        return [], []


def _pause_view(grant: Mapping[str, Any]) -> dict[str, Any] | None:
    """A paused grant's ``pause`` as the contract shows it, ``None`` for any other."""
    pause = grant.get("pause")
    if grant.get("status") != PAUSED or not isinstance(pause, dict):
        return None
    return {"by": pause.get("by"), "at": pause.get("at")}


def _rate_limit(grant: Mapping[str, Any]) -> int | None:
    """The requests a minute the owner lowered *grant* to (:meth:`LocalAuthorization.update`),
    ``None`` for a grant never lowered, which ``crew_api_auth`` gives its own number."""
    value = grant.get(RATE_LIMIT)
    # Only the validated PATCH writes it; a record holding anything else reads as never lowered.
    usable = isinstance(value, int) and not isinstance(value, bool) and value >= 1
    return value if usable else None


def _require_subject(caller: str) -> None:
    """An owner action is audited under who took it, so there is no default subject."""
    if not (isinstance(caller, str) and caller):
        raise ValueError("an owner action needs the subject of the request that made it")


def _loopback_redirect(uri: str) -> bool:
    """``http://127.0.0.1:<port>/...`` or ``http://[::1]:<port>/...``, nothing else."""
    try:
        parts = urlsplit(uri)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "http"
        and parts.hostname in ("127.0.0.1", "::1")
        and port is not None
        and "@" not in parts.netloc
        and "#" not in uri
    )


def _with_query(uri: str, params: dict[str, str]) -> str:
    parts = urlsplit(uri)
    query = "&".join(part for part in (parts.query, urlencode(params)) if part)
    return parts._replace(query=query).geturl()


def _request_view(request_id: str, rec: Mapping[str, Any]) -> dict[str, Any]:
    """A grant request without its secrets, as the app and the owner see it."""
    return {
        "request_id": request_id,
        "status": rec["status"],
        "user_code": rec["user_code"],
        "client_id": rec["client_id"],
        "client_name": damaged.shown_name(rec),
        "redirect_uri": rec["redirect_uri"],
        "requested_scopes": list(rec["scopes"]),
        # A request recorded without the key asked for no Bot.
        "requested_bots": list(rec.get("bots", ())),
        # A request recorded without the key asked for no entitlement.
        "requested_entitlements": _entitlements(rec.get("entitlements")),
        # A request recorded without the key asked for no work folder.
        "requested_workspace_roots": list(rec.get("workspace_roots", ())),
        "namespace": rec["namespace"],
        "created_at": int(damaged.started(rec)),
        "expires_at": damaged.record_int(rec["expires_at"]),
    }


def _kept(rec: Mapping[str, Any], grants: Mapping[str, Any], now: float) -> bool:
    """Whether the record still holds *rec*: until it and its code expire, or while
    the grant it led to has not expired."""
    led_to = rec.get("grant_id", "")
    return max(rec["expires_at"], rec.get("code_expires_at", 0)) > now or (
        led_to in grants and damaged.outlasts(grants[led_to], now)
    )


#: What the owner is shown for each status the record keeps. A request whose code
#: was sent or redeemed is still an approved one to the owner.
_OWNER_STATUS = {"code_issued": "approved", "exchanged": "approved"}


def _request_for_owner(request_id: str, rec: Mapping[str, Any]) -> dict[str, Any]:
    """A grant request as the owner sees it: the app's view and how it was answered."""
    status = _OWNER_STATUS.get(rec["status"], rec["status"])
    view = _request_view(request_id, rec)
    view.update(
        status=status,
        decided_at=rec.get("decided_at"),
        decided_by=rec.get("decided_by"),
        grant_id=rec.get("grant_id"),
        # What a scope means, for each scope asked for that the owner must be told about.
        scope_notices=_scope_notices(rec["scopes"]),
    )
    if status == "approved":
        view["granted_scopes"] = list(rec["granted_scopes"])
        view["granted_bots"] = list(rec.get("granted_bots", ()))
        view["granted_entitlements"] = _entitlements(rec.get("granted_entitlements"))
        # Only with ``bots:chat``: the memory setting the owner gave it with.
        view["granted_memory"] = rec.get("granted_memory")
        # Only with the chat list scope: whether its rows carry titles.
        view["granted_chat_titles"] = rec.get("granted_chat_titles")
        # Whether the owner turned on the Global memory switch; never on by default.
        view["granted_memory_global"] = rec.get("granted_memory_global") is True
        # The work folders the owner gave; never one by default.
        view["granted_workspace_roots"] = roots_terms.paths(rec.get("granted_workspace_roots"))
    return view


def _grant_bots(ids: Any, made: Any = ()) -> dict[str, Any]:
    """The Bots a grant may use, in the contract's ``GrantBots`` shape. *ids* are the
    ones the owner picked, a local grant's only kind; *made* the ones an installed App
    made itself, shown as picked only when the owner picked them too."""
    made = [name for name in made if name not in ids]
    if not made:
        return {"mode": "selected", "ids": list(ids)}
    if not ids:
        return {"mode": "app_created", "ids": list(made)}
    return {"mode": "selected", "ids": list(ids), "app_created_ids": list(made)}


def _grant_view(grant_id: str, grant: Mapping[str, Any]) -> dict[str, Any]:
    """A grant's record as the owner and its app see it, without a secret."""
    memory = grant.get("memory")
    installed = grant.get("kind") == KIND_INSTALLED
    return {
        "grant_id": grant_id,
        "kind": _kind(grant),
        "namespace": grant["namespace"],
        "client_id": grant["client_id"],
        "client_name": damaged.shown_name(grant),
        # An installed App's: what it may use now, bounded by the live approval.
        "scopes": _effective_scopes(grant) if installed else list(grant["scopes"]),
        # A grant recorded without the key may use no Bot. An installed App's are the
        # ones ticked on its page now and the ones it made.
        # An ``owner_remote`` grant keeps no list: its record says every Bot.
        "bots": (
            {"mode": "all"}
            if grant.get("kind") == KIND_OWNER_REMOTE
            else _grant_bots(
                *(_installed_bots(grant, None) if installed else (damaged.bot_ids(grant),))
            )
        ),
        # What the owner gave; a grant recorded without the key holds none.
        "entitlements": _entitlements(grant.get("entitlements")),
        # ``None`` for a grant without ``bots:chat``, which has no such setting.
        "memory": memory if memory in MEMORY_SETTINGS else None,
        # ``None`` for a grant without the chat list scope, which has no such setting.
        "chat_titles": _chat_titles(grant),
        # The Global memory switch; a grant recorded without the key has it off.
        "memory_global": grant.get("memory_global") is True,
        # The work folders the owner gave a local grant, as given; an installed App's
        # work folder is its own (``crew_api_conversations.workspace_roots``).
        "workspace_roots": [] if installed else roots_terms.paths(grant.get("workspace_roots")),
        "status": grant["status"],
        "pause": _pause_view(grant),
        # ``None`` until the owner lowers it.
        RATE_LIMIT: _rate_limit(grant),
        "created_at": int(damaged.started(grant)),
        # An installed App's grant lasts while the App is installed.
        "expires_at": None if installed else damaged.record_int(grant["expires_at"]),
    }


def _chat_titles(grant: Mapping[str, Any]) -> bool | None:
    """Whether a chat list grant's rows carry titles; ``None`` without that scope. A
    grant holding the scope whose record has no boolean carries none."""
    if CHATS_LIST not in grant.get("scopes", ()):
        return None
    return grant.get("chat_titles") is True


def _lists_chats(grant: Mapping[str, Any]) -> bool:
    """Whether *grant* holds the chat list scope on the terms this build numbers."""
    return CHATS_LIST in grant.get("scopes", ()) and (
        grant.get("chats_list_terms") == CHATS_LIST_TERMS
    )


def _pending_request(
    requests: Mapping[str, dict[str, Any]], request_id: str, now: float
) -> dict[str, Any]:
    """The decision's request-first check, shared by preflight and the locked write."""
    rec = requests.get(request_id)
    if rec is None or rec["expires_at"] <= now:
        raise UnknownRequest(request_id)
    if rec["status"] != "pending":
        raise RequestAlreadyAnswered(rec["status"])
    return rec


class LocalAuthorization:
    """Grant requests, grants and tokens, kept in one record at *path*."""

    def __init__(
        self,
        path: Path,
        signing_key: bytes,
        clock: Callable[[], float] = time.time,
        instance_events: InstanceLog | None = None,
    ):
        self._path = path
        self._key = hmac.new(signing_key, TOKEN_TYP.encode(), hashlib.sha256).digest()
        # Its own key, so a refresh MAC can never be read as an access token signature.
        self._refresh_key = hmac.new(self._key, b"refresh-token", hashlib.sha256).digest()
        self._clock = clock
        #: Where a revoked grant is announced; ``None`` announces nothing.
        self._instance_events = instance_events
        #: The grants the last :meth:`_encode` dropped as expired. :data:`_LOCK`.
        self._pruned: list[str] = []
        #: What :data:`_WORKING`, :data:`_RENEWED` and :data:`GIVEN` hold once the last
        #: :meth:`_encode` is written. :data:`_LOCK`.
        self._working: frozenset[str] = frozenset()
        self._renewed: dict[str, int] = {}
        self._given: dict[str, Given] = {}
        #: The grants a successful write dropped, whose streams are still to be
        #: removed (:meth:`_revocations`). :data:`_LOCK`.
        self._gone: list[str] = []

    @contextmanager
    def _revocations(self, announce: bool = True) -> Iterator[list[str]]:
        """Around every write of the record. Collect the grants a change revokes, and
        announce each once the change is over. Enter it before :data:`_LOCK` (``with
        self._revocations() as revoked, _LOCK:``), so the streams are told after it is let
        go. Add a grant's id only after the record that revokes it was written: a change
        whose write fails announces nothing. *announce* is false for a change that revokes
        nothing. The body holds :func:`_one_writer`, let go before the announcement too.

        Then the instance stream of each grant the change revoked or its write dropped as
        expired is removed. None of it waits for a stream write that hangs
        (``local_authorization_streams.around_change``)."""
        events = self._instance_events
        if events is None:
            with _one_writer(self._path):
                yield []
            return
        with streams.around_change(self, events, announce) as revoked, _one_writer(self._path):
            yield revoked

    def has_gone(self) -> bool:
        """Whether a write dropped a grant whose stream is still to be removed. No lock."""
        return bool(self._gone)

    def take_gone(self) -> list[str]:
        """The grants successful writes dropped, each given once. Waits for :data:`_LOCK`."""
        with _LOCK:
            gone, self._gone = self._gone, []
        return gone

    # ── the record ────────────────────────────────────────────────────

    def _read(self) -> dict[str, dict[str, dict[str, Any]]]:
        """The record. A missing file is empty; an unreadable one raises, so nothing is granted.
        Its damaged rows are set apart, so no reader takes one for a grant or a request.

        Needs no lock: a write replaces the whole file, so this is the record before or
        after it. For a first look; what decides a change is read by :meth:`_load`."""
        try:
            raw = read_bytes_with_retry(self._path, max_bytes=_STATE_MAX_BYTES)
        except FileNotFoundError:
            return {"requests": {}, "grants": {}}
        data = json.loads(raw.decode("utf-8"))
        if not (
            isinstance(data, dict)
            and isinstance(data.get("requests"), dict)
            and isinstance(data.get("grants"), dict)
        ):
            raise ValueError("local authorization record is malformed")
        damaged.set_apart(data)
        return data

    def _load(self) -> dict[str, dict[str, dict[str, Any]]]:
        """:meth:`_read`, and keep which of its grants work in :data:`_WORKING`: another
        process may have changed them. Call it under :data:`_LOCK`."""
        data, path = self._read(), str(self._path)
        working, _RENEWED[path], GIVEN[path] = _in_force(data["grants"], self._clock())
        _WORKING[path] = (working, frozenset())
        return data

    def _encode(self, state: dict[str, dict[str, dict[str, Any]]], now: float) -> str:
        """The record to write, without what has expired. Raises when it would not fit.

        Which grants work in it is only kept here; :meth:`_write` publishes it, so an
        audit row that fails in between stops nothing."""
        held = damaged.rows(state, "grants")
        kept = {gid: g for gid, g in held.items() if damaged.outlasts(g, now) or _renewable(g)}
        self._pruned = [gid for gid in held if gid not in kept]
        whole = {gid: g for gid, g in state["grants"].items() if gid in kept}
        self._working, self._renewed, self._given = _in_force(whole, now)
        requests = {rid: rec for rid, rec in state["requests"].items() if _kept(rec, kept, now)}
        # A damaged request goes, unless its code used again still has a grant to revoke.
        requests.update(damaged.led_to(state, kept))
        state = {k: v for k, v in state.items() if k != damaged.APART}
        state.update(requests=requests, grants=kept)
        # Refuse growth rather than write a record the bounded reader cannot open. A
        # revocation only shrinks a grant, so it is never the write that is refused.
        serialized = json.dumps(state) + "\n"
        if len(serialized.encode("utf-8")) > _STATE_MAX_BYTES:
            raise ValueError("local authorization record is full")
        return serialized

    def _write(self, serialized: str, written: Callable[[], None] | None = None) -> None:
        """Replace the record. *written* is called once it is replaced, also when the
        directory sync after that fails and raises."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Defence in depth only: the sandbox mask is the fence.
            platform_compat.restrict_dir_to_owner(self._path.parent)
        except OSError:
            pass
        path = str(self._path)
        before = _WORKING.get(path)
        # A new stop is seen from here on; what this write starts again, only after it.
        was = self._working if before is None else before[0]
        _WORKING[path] = (was & self._working, was - self._working)
        try:
            atomic_write(self._path, serialized, fsync=True)
        except BaseException:
            if before is None:
                del _WORKING[path]
            else:
                _WORKING[path] = before
            raise
        # The file is replaced: its stops are written, before a directory sync can fail.
        _WORKING[path] = (self._working, frozenset())
        _RENEWED[path], GIVEN[path] = self._renewed, self._given
        # Persist the replacement and the record directory's own entry before acknowledging.
        try:
            self._sync()
        finally:
            if written is not None:
                written()
        # Written: the grants it dropped have their streams removed (:meth:`_revocations`).
        if self._instance_events is not None:
            self._gone.extend(self._pruned)
        self._pruned = []

    def _sync(self) -> None:
        try:
            fsync_dir(self._path.parent)
            fsync_dir(self._path.parent.parent)
        except OSError as exc:
            raise RecordNotSynced(*exc.args) from exc

    def _write_audited(self, serialized: str, change: Change, caller: str) -> None:
        write_audited(self, serialized, [change], caller=caller, log=sel().log_api_access)

    def _save(self, state: dict[str, dict[str, dict[str, Any]]], now: float) -> None:
        self._write(self._encode(state, now))

    # ── the app: ask ──────────────────────────────────────────────────

    def authorize(
        self,
        query: Mapping[str, str],
        bots: list[str] | None = None,
        workspace_roots: list[str] | None = None,
    ) -> tuple[str, Any]:
        """Record a request or ask again about one.

        Returns ``("created", view)`` when this call recorded a new request,
        ``("pending", view)`` when an existing one still waits for the owner, else
        ``("redirect", location)``. Raises :class:`AuthError` when no redirect is safe.
        """
        client_id = query.get("client_id", "")
        sent_name = query.get("client_name", "")
        redirect_uri = query.get("redirect_uri", "")
        state_param = query.get("state", "")
        challenge = query.get("code_challenge", "")
        if not (0 < len(client_id) <= CLIENT_ID_MAX and _PRINTABLE_RE.fullmatch(client_id)):
            raise AuthError("invalid_request", "client_id is missing or malformed")
        if sent_name and not (
            len(sent_name) <= CLIENT_NAME_MAX and _PRINTABLE_RE.fullmatch(sent_name)
        ):
            raise AuthError("invalid_request", "client_name is malformed")
        # The owner's view shows the full client_id next to this name.
        client_name = sent_name or client_id[:CLIENT_NAME_MAX]
        if len(redirect_uri) > REDIRECT_URI_MAX or not _loopback_redirect(redirect_uri):
            raise AuthError("invalid_request", "redirect_uri must be a short loopback address")
        if query.get("response_type") != "code":
            raise AuthError("invalid_request", "response_type must be code")
        if query.get("code_challenge_method") != "S256" or not _CHALLENGE_RE.fullmatch(challenge):
            raise AuthError("invalid_request", "a PKCE S256 code_challenge is required")
        if not (0 < len(state_param) <= STATE_PARAM_MAX):
            raise AuthError("invalid_request", "state is missing or too long")
        bots = list(bots or ())
        validate_bots(bots)
        scopes = query.get("scope", "").split()
        # Space separated, as ``scope`` is. A scope that needs an entitlement may be
        # asked only together with it; an entitlement this store gives no app is refused.
        entitlements = query.get("entitlements", "").split()
        roots = roots_terms.requested(list(workspace_roots or ()))
        if roots is None:
            return "redirect", _with_query(
                redirect_uri, {"error": "invalid_request", "state": state_param}
            )
        if (
            not scopes
            or len(set(scopes)) != len(scopes)
            or not set(scopes) <= set(SCOPES) | set(ENTITLED_SCOPES)
            or len(set(entitlements)) != len(entitlements)
            or not set(entitlements) <= set(ENTITLEMENTS)
            or _scope_without_entitlement(scopes, entitlements)
        ):
            return "redirect", _with_query(
                redirect_uri, {"error": "invalid_scope", "state": state_param}
            )
        asked = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scopes": scopes,
            "bots": bots,
            "entitlements": entitlements,
            "workspace_roots": roots,
            "state": state_param,
            "code_challenge": challenge,
        }
        with self._revocations(announce=False), _LOCK:
            now = self._clock()
            state = self._load()
            request_id = query.get("request_id", "")
            if request_id:
                return self._ask_again(state, request_id, asked, now)
            waiting = [
                r
                for r in state["requests"].values()
                if r["status"] == "pending" and r["expires_at"] > now
            ]
            mine = sum(1 for r in waiting if r["client_id"] == client_id)
            if len(waiting) >= MAX_PENDING or mine >= MAX_PENDING_PER_CLIENT:
                raise AuthError("slow_down", "too many requests are waiting", 429, 60)
            request_id = "greq_" + secrets.token_urlsafe(12)
            code = "".join(secrets.choice(_USER_CODE_ALPHABET) for _ in range(8))
            rec = {
                **asked,
                "client_name": client_name,
                "namespace": NAMESPACE,
                "user_code": f"{code[:4]}-{code[4:]}",
                "status": "pending",
                "created_at": now,
                "expires_at": now + REQUEST_TTL_SECS,
                "asked_at": now,
            }
            state["requests"][request_id] = rec
            self._save(state, now)
            return "created", _request_view(request_id, rec)

    def _ask_again(
        self, state: dict[str, Any], request_id: str, asked: dict[str, Any], now: float
    ) -> tuple[str, Any]:
        rec = state["requests"].get(request_id)
        if rec is None or rec["expires_at"] <= now:
            raise AuthError("invalid_request", "the request is unknown or has expired")
        # A request recorded without ``bots`` or ``entitlements`` asked for none.
        same = all(
            rec.get(k, []) == v if k in ("bots", "entitlements", "workspace_roots") else rec[k] == v
            for k, v in asked.items()
            if k != "code_challenge"
        )
        if not (same and _ct_eq(rec["code_challenge"], asked["code_challenge"])):
            raise AuthError("invalid_request", "the parameters differ from the first request")
        if now - rec["asked_at"] < POLL_INTERVAL_SECS:
            raise AuthError(
                "slow_down",
                f"wait {POLL_INTERVAL_SECS} seconds between requests",
                429,
                POLL_INTERVAL_SECS,
            )
        rec["asked_at"] = now
        redirect_uri, state_param = rec["redirect_uri"], rec["state"]
        if rec["status"] == "pending":
            self._save(state, now)
            return "pending", _request_view(request_id, rec)
        if rec["status"] == "approved":
            code = "lc_" + secrets.token_urlsafe(32)
            rec.update(status="code_issued", code_hash=_digest(code))
            rec["code_expires_at"] = now + CODE_TTL_SECS
            self._save(state, now)
            return "redirect", _with_query(redirect_uri, {"code": code, "state": state_param})
        if rec["status"] == "denied":
            return "redirect", _with_query(
                redirect_uri, {"error": "access_denied", "state": state_param}
            )
        raise AuthError("invalid_request", "the authorization code was already sent")

    # ── the owner: answer, list, revoke ───────────────────────────────

    def pending(self) -> list[dict[str, Any]]:
        now = self._clock()
        with _LOCK:
            requests = self._load()["requests"]
        return [
            _request_for_owner(rid, rec)
            for rid, rec in requests.items()
            if rec["status"] == "pending" and rec["expires_at"] > now
        ]

    def request(self, request_id: str) -> dict[str, Any]:
        """One request as the owner sees it, answered or not, for as long as the record
        keeps it. Raises :class:`UnknownRequest` otherwise."""
        now = self._clock()
        with _LOCK:
            state = self._load()
        rec = state["requests"].get(request_id)
        if rec is None or not _kept(rec, damaged.rows(state, "grants"), now):
            raise UnknownRequest(request_id)
        return _request_for_owner(request_id, rec)

    def request_for_decision(self, request_id: str) -> dict[str, Any]:
        """A live pending request; expiry takes precedence over an existing answer."""
        now = self._clock()
        with _LOCK:
            rec = _pending_request(self._load()["requests"], request_id, now)
        return _request_for_owner(request_id, rec)

    def grants(self, *, renewable: bool = False) -> list[dict[str, Any]]:
        """The grants that work now, active or paused, oldest first, without a secret.
        A revoked grant keeps nothing to show, so it and an expired one are left out. So
        is one whose refresh has run out: it can mint no token again (the test
        ``refresh`` applies). *renewable* adds the expired ones the owner may renew. A
        damaged one is listed, named so, until the owner revokes it or it expires."""
        now = self._clock()
        with _LOCK:
            state = self._load()
        live = [
            (damaged.started(grant), grant_id, _grant_view(grant_id, grant))
            for grant_id, grant in state["grants"].items()
            if _works_now(grant, now) or (renewable and _renewable(grant))
        ]
        live += [
            (damaged.started(row), grant_id, damaged.view(grant_id, row, NAMESPACE))
            for grant_id, row in damaged.set_apart_in(state, "grants").items()
            if damaged.outlasts(row, now) or (renewable and _renewable(row))
        ]
        return [view for _began, _id, view in sorted(live, key=lambda row: row[:2])]

    def grant(self, grant_id: str) -> dict[str, Any] | None:
        """The grant *grant_id* as :meth:`grants` lists it, or ``None`` when it does
        not work now. No other grant's row is built, so a malformed one refuses nothing.
        Raises :class:`damaged.GrantDamaged` for a damaged one: it has not ended, so a
        caller that removes what an ended grant leaves must not take it for one."""
        grant = self._working_grant(grant_id)
        if grant is not None:
            return _grant_view(grant_id, grant)
        with _LOCK:
            apart = damaged.set_apart_in(self._load(), "grants")
        if grant_id in apart and damaged.outlasts(apart[grant_id], self._clock()):
            if not self.revoke_asked(grant_id):
                raise damaged.GrantDamaged
        return None

    def bots_in_range(self, grant_id: str, now_is: Mapping[str, str | None]) -> list[str]:
        """The Bots grant *grant_id* may use now, in the grant's order.

        The one place that decides it, for every route that hands a grant its Bots.
        *now_is* is :func:`bot_identities` of the config read now. A name the owner
        gave is in range only when the Bot had a member id when the owner gave it and
        a Bot of that name holds the same member id now. A Bot made later under the
        same name holds another, so it is not in range, unless it was made from
        the memory store the deleted Bot left behind, which gives it that Bot's
        member id (``member_memory_adopt``).

        So a Bot with no member id is never in range, the default agent of an
        ordinary install included, and a grant recorded without member ids has no
        Bot. A grant that does not work now has none.
        """
        grant = self._working_grant(grant_id)
        if grant is None:
            return []
        if grant.get("kind") == KIND_INSTALLED:
            ticked, made = _installed_bots(grant, now_is)
            return ticked + [name for name in made if name not in ticked]
        given = grant.get("bot_member_ids")
        if not isinstance(given, dict):
            return []

        def same_bot(name: str) -> bool:
            then = given.get(name)
            return isinstance(then, str) and bool(then) and now_is.get(name) == then

        return [name for name in damaged.bot_ids(grant) if same_bot(name)]

    def bots_a_turn_may_run(self, grant_id: str, now_is: Mapping[str, str | None]) -> list[str]:
        """The Bots grant *grant_id* may run a turn with now: :meth:`bots_in_range`,
        for a grant that holds ``bots:chat`` and that the owner gave under
        :data:`BOTS_CHAT_TERMS`. Any other grant runs none, one that lists Bots for
        ``bots:read`` included, and so does a paused one.

        A pause or revoke stops the turns already registered as running, after the
        record is written. A route that starts a turn for a grant reads this again
        once its turn is registered, and runs nothing when it is empty: a turn
        registered after that stop then never runs."""
        return self.bots_unless_paused(grant_id, now_is) or []

    def bots_unless_paused(
        self, grant_id: str, now_is: Mapping[str, str | None]
    ) -> list[str] | None:
        """:meth:`bots_a_turn_may_run`, or ``None`` when its first read of the grant record
        finds it paused: a caller tells a pause from a lost Bot by that read."""
        with _LOCK:
            grant = self._load()["grants"].get(grant_id)
        if grant is not None and grant.get("status") == PAUSED:
            return None
        if grant is None or not may_run_bots(grant):
            return []
        return self.bots_in_range(grant_id, now_is)

    def _working_grant(self, grant_id: str) -> dict[str, Any] | None:
        """Grant *grant_id*'s record when it works now (:func:`_works_now`), else ``None``."""
        now = self._clock()
        grant = self._unless_revoke_asked(grant_id)
        return grant if _works_now(grant, now) else None

    def _unless_revoke_asked(self, grant_id: str) -> dict[str, Any] | None:
        """Grant *grant_id*'s record, or ``None`` when the owner asked to revoke it. Asked
        before the lock, which the write of that revoke can hold while it hangs, and again
        after it, because the owner can ask while this waits for another change's write."""
        if self.revoke_asked(grant_id):
            return None
        with _LOCK:
            grant = self._load()["grants"].get(grant_id)
        return None if self.revoke_asked(grant_id) else grant

    def revoke_asked(self, grant_id: str) -> bool:
        """Whether the owner asked to revoke grant *grant_id* and no write has stored it yet
        (``local_authorization_revoke_asked``). No file and no lock."""
        return revoke_asked.asked(grant_id)

    def in_memory_stop(self, grant_id: str) -> str:
        """:data:`STOP_WRITTEN` when grant *grant_id* does not work in the last record this
        process read or wrote, :data:`STOP_PENDING` when only the record now replacing the
        file or the owner's unstored revoke stops it, else ``""``. No file."""
        # Asked first: a revoke stored between the two reads is then in the second one.
        asked = self.revoke_asked(grant_id)
        # One read: a write that fails may take the entry away meanwhile.
        known = _WORKING.get(str(self._path))
        if known is None or grant_id in known[0]:
            return STOP_PENDING if asked else ""
        return STOP_PENDING if grant_id in known[1] else STOP_WRITTEN

    def stopped_in_memory(self, grant_id: str, renewals: int | None = None) -> bool:
        """Whether grant *grant_id* is stopped (:meth:`in_memory_stop`), or, given a token's
        *renewals*, was renewed since that token. No file."""
        return bool(self.in_memory_stop(grant_id)) or (
            renewals is not None and _RENEWED.get(str(self._path), {}).get(grant_id, 0) > renewals
        )

    def given_in_memory(self, grant_id: str) -> Given | None:
        """Grant *grant_id*'s entry in :data:`GIVEN`. No file."""
        return GIVEN.get(str(self._path), {}).get(grant_id)

    def ends_at(self, grant_id: str) -> float:
        """When grant *grant_id* runs out, as the record says now; ``0`` when it is paused or
        does not work now. Raises what reading the record raises."""
        grant = self._working_grant(grant_id)
        return 0 if grant is None or grant["status"] != ACTIVE else float(grant["expires_at"])

    def works_now(self, grant_id: str) -> bool:
        """Whether grant *grant_id* is active and has not run out (:func:`_works_now`)."""
        return self._working_grant(grant_id) is not None

    def active_now(self, grant_id: str) -> bool:
        """Whether grant *grant_id* works now (:meth:`works_now`) and may be used: not
        paused, and not an installed App's that is turned off (:func:`_app_off`). The
        same test app token auth makes before it lets a grant's token act."""
        grant = self._working_grant(grant_id)
        return grant is not None and grant.get("status") == ACTIVE and not _app_off(grant)

    def holds_scope(self, grant_id: str, scope: str) -> bool:
        """Whether grant *grant_id* works now and its scopes in effect hold *scope*."""
        grant = self._working_grant(grant_id)
        return grant is not None and scope in _effective_scopes(grant)

    def memory_global(self, grant_id: str) -> bool:
        """Whether grant *grant_id*'s Global memory switch is on now. ``False`` for a
        grant this store does not hold, one recorded without the switch, and one that does
        not work now (:func:`_works_now`)."""
        grant = self._working_grant(grant_id)
        return grant is not None and grant.get("memory_global") is True

    def memory_setting(self, grant_id: str) -> str:
        """The memory setting of grant *grant_id*'s conversations with a Bot. ``none``
        for a grant that is unknown, revoked or expired, or whose record names no
        setting this build knows: the Bot then neither reads nor writes its memory."""
        grant = self._working_grant(grant_id)
        setting = grant.get("memory") if grant is not None else None
        return setting if setting in MEMORY_SETTINGS else "none"

    def chat_list_access(self, grant_id: str) -> tuple[bool, bool]:
        """Whether grant *grant_id* may list chats, and whether its rows carry titles.

        ``(False, False)`` for a grant that is unknown, revoked or expired, that lacks
        the scope, or whose record does not hold :data:`CHATS_LIST_TERMS`."""
        grant = self._working_grant(grant_id)
        if grant is None or not _lists_chats(grant):
            return False, False
        return True, _chat_titles(grant) is True

    def chat_list_grants(self) -> list[str]:
        """Every grant that works now, active or paused, and may list chats, by id,
        sorted: the instance streams a chat's turn event can reach in this process.
        Raises what reading the record raises."""
        now = self._clock()
        with _LOCK:
            grants = self._load()["grants"]
        return sorted(
            grant_id
            for grant_id, grant in grants.items()
            if _works_now(grant, now) and _lists_chats(grant)
        )

    def live_grants(self) -> frozenset[str]:
        """Every grant the record holds as live (:func:`_live`) and before its expiry,
        by id: the grants whose instance stream is kept. A damaged one's is kept too until
        it is revoked. Raises what reading the record raises."""
        now = self._clock()
        with _LOCK:
            state = self._load()
        broken = damaged.set_apart_in(state, "grants")
        return frozenset(
            grant_id
            for grant_id, grant in damaged.rows(state, "grants").items()
            if (grant_id in broken or _live(grant)) and damaged.outlasts(grant, now)
        )

    def chat_list_readers(self) -> list[str]:
        """The grants a chat's ``chat.turn.completed`` goes to now, by id, sorted: each
        that works now, is active (a paused grant's chat list is ``403 grant_paused``,
        so it lists no chat) and may list chats (:meth:`chat_list_access`). Raises
        what reading the record raises."""
        now = self._clock()
        with _LOCK:
            grants = self._load()["grants"]
        return sorted(
            grant_id
            for grant_id, grant in grants.items()
            if _works_now(grant, now) and grant.get("status") == ACTIVE and _lists_chats(grant)
        )

    def decide(
        self,
        request_id: str,
        approve: bool,
        scopes: list[str] | None = None,
        *,
        bots: list[str] | None = None,
        identities: Mapping[str, str | None] | None = None,
        memory: str | None = None,
        chat_titles: bool | None = None,
        entitlements: list[str] | None = None,
        memory_global: bool = False,
        workspace_roots: list[str] | None = None,
        caller: str,
    ) -> dict[str, Any]:
        """The owner's answer, audited under *caller*, the subject token auth gave whoever
        answered. *scopes* left out gives every scope asked for except ``bots:chat``,
        which the owner gives only by naming it. *bots* left out gives no Bot: a Bot is
        never given by default. *identities* says which Bot each given name is now; that
        is kept with the grant, and :meth:`bots_in_range` gives a name only to that same
        Bot. *memory* is the memory setting of a grant that holds ``bots:chat``, ``read``
        when left out; a grant without that scope keeps none. *chat_titles* says whether a
        grant that holds the chat list scope lists titles, yes when left out.
        *entitlements* left out gives none: an entitlement is never given by default. A
        scope that needs one is given only with it, so *scopes* left out also leaves out
        each such scope whose entitlement is not given. *memory_global* turns on the
        grant's Global memory switch; it is off when left out, and on only together with
        the entitlement :data:`MEMORY_GLOBAL` and the scope ``memory:read``. Raises
        :class:`UnknownRequest`, :class:`RequestAlreadyAnswered`,
        :class:`ScopesNotRequested`, :class:`EntitlementsNotRequested`,
        :class:`ScopeNeedsEntitlement`, :class:`MemoryGlobalNotGiven`,
        :class:`BotsNotRequested` or :class:`MemorySettingUnknown`. *workspace_roots* left
        out gives no work folder; each given one must have been asked for
        (:class:`RootsNotRequested`) and be a real directory outside the data home now
        (:class:`local_authorization_roots.RootRefused`), and is kept with its identity.
        Anything else means the record could not be used."""
        _require_subject(caller)
        if memory is not None and memory not in MEMORY_SETTINGS:
            raise MemorySettingUnknown("memory must be read, read_write or none")
        with self._revocations(announce=False), _LOCK:
            now = self._clock()
            state = self._load()
            rec = _pending_request(state["requests"], request_id, now)
            given_ent = list(entitlements or ())
            if approve and (
                len(set(given_ent)) != len(given_ent)
                or not set(given_ent) <= set(_entitlements(rec.get("entitlements")))
            ):
                raise EntitlementsNotRequested("entitlements must be a subset of those requested")
            granted = (
                [
                    scope
                    for scope in rec["scopes"]
                    if scope != BOTS_CHAT and not _scope_without_entitlement([scope], given_ent)
                ]
                if scopes is None
                else list(scopes)
            )
            if approve and (
                not granted
                or len(set(granted)) != len(granted)
                or not set(granted) <= set(rec["scopes"])
            ):
                raise ScopesNotRequested("scopes must be a non-empty subset of those requested")
            if approve and (missing := _scope_without_entitlement(granted, given_ent)):
                raise ScopeNeedsEntitlement(
                    f"{missing} is given only with the entitlement {ENTITLED_SCOPES[missing]}"
                )
            if (
                approve
                and memory_global
                and (MEMORY_GLOBAL not in given_ent or crew_api_memory_terms.SCOPE not in granted)
            ):
                raise MemoryGlobalNotGiven(
                    f"{crew_api_memory_terms.SWITCH} is turned on only with the entitlement "
                    f"{MEMORY_GLOBAL} and the scope {crew_api_memory_terms.SCOPE}"
                )
            given = list(bots or ())
            if approve and (
                len(set(given)) != len(given) or not set(given) <= set(rec.get("bots", ()))
            ):
                raise BotsNotRequested("bots must be a subset of those requested")
            given_roots = list(workspace_roots or ()) if approve else []
            if len(set(given_roots)) != len(given_roots) or not set(given_roots) <= set(
                rec.get("workspace_roots", ())
            ):
                raise RootsNotRequested("workspace_roots must be a subset of those requested")
            pinned_roots = roots_terms.pin(given_roots, _kept_apart()) if given_roots else []
            rec["status"] = "approved" if approve else "denied"
            rec["granted_workspace_roots"] = pinned_roots
            rec["granted_scopes"] = granted if approve else []
            rec["granted_bots"] = given if approve else []
            rec["granted_entitlements"] = given_ent if approve else []
            rec["granted_memory_global"] = bool(approve and memory_global)
            # Which Bot each name was when the owner gave it: its member id. Never in an
            # answer. One whose member id is unknown is kept as ``None``, which is never
            # in range.
            known = identities if approve and identities is not None else {}
            rec["granted_bot_member_ids"] = {name: known.get(name) for name in given if approve}
            # What the owner was told ``bots:chat`` means when they gave it, and the
            # memory setting they gave it with. A grant whose record lacks the first
            # runs no Bot (:meth:`bots_a_turn_may_run`).
            if approve and BOTS_CHAT in granted:
                rec["bots_chat_terms"] = BOTS_CHAT_TERMS
                rec["granted_memory"] = memory or MEMORY_DEFAULT
            if approve and CHATS_LIST in granted:
                rec["chats_list_terms"] = CHATS_LIST_TERMS
                rec["granted_chat_titles"] = (
                    CHAT_TITLES_DEFAULT if chat_titles is None else chat_titles
                )
            rec["decided_at"] = int(now)
            # The kind of caller, never a token. Only the Owner API answers today.
            rec["decided_by"] = {"kind": "owner", "via": "api"}
            # Encoded first: a record too full to take the answer fails before the audit.
            serialized = self._encode(state, now)
            done = "approved" if approve else "denied"
            change = Change("local_auth.decide", done, f"request={request_id}")
            self._write_audited(serialized, change, caller)
            return _request_for_owner(request_id, rec)

    def revoke_grant(self, grant_id: str, *, caller: str, attempt: Attempt | None = None) -> bool:
        """Revoke one grant and every token under it, audited under *caller*. ``False``
        when there is none. A grant already revoked stays so: nothing is written or audited.

        The grant is refused from this call on, before anything is waited for, and stays so
        when this raises (:mod:`kiro_crew.dashboard.local_authorization_revoke_asked`).
        *attempt* is the ``ask`` of a caller that asked before it had a thread for this."""
        _require_subject(caller)
        asking = revoke_asked.until_stored(grant_id, self._instance_events, attempt)
        with asking, self._revocations() as revoked, _LOCK:
            now = self._clock()
            state = self._load()
            grant = damaged.to_revoke(state, grant_id)
            if grant is None or not (damaged.outlasts(grant, now) or _renewable(grant)):
                return False
            if grant["status"] == "revoked":
                self._sync()  # the write that revoked it may have failed to
                if self._instance_events is not None:
                    self._gone.append(grant_id)  # and then its stream was not removed
                return True
            if _kind(grant) == KIND_OWNER_REMOTE:
                remote_credential_stops.note()
            _revoke(grant, now)
            serialized = self._encode(state, now)
            change = Change("local_auth.revoke", "revoked", f"grant={grant_id}")
            self._write_audited(serialized, change, caller)
            revoked.append(grant_id)
            return True

    def update(
        self,
        grant_id: str,
        *,
        pause: bool,
        bots: list[str] | None,
        caller: str,
        entitlements: list[str] | None = None,
        rate_limit: int | None = None,
        workspace_roots: list[str] | None = None,
    ) -> tuple[dict[str, Any], bool] | None:
        """The owner tightens one grant, audited under *caller*: *pause* pauses it,
        *bots*, when given, is its new Bot list, which may only drop Bots, and
        *entitlements*, when given, is its new entitlement list, which may only drop
        entitlements. Dropping one keeps the scope it unlocks: a call that needs it is
        refused ``entitlement_required`` from the next request. *rate_limit*, when given,
        is the grant's requests a minute from the next request; the caller keeps it
        within ``crew_api_auth.REQUESTS_PER_MINUTE``.

        Returns the grant as :meth:`grants` lists it, and whether this call is the one
        that paused it; ``None`` when no grant works now under that id (revoked,
        expired, refresh run out, unknown). Raises :class:`BotsNotHeld` when *bots*
        names a Bot the grant does not hold, and :class:`EntitlementsNotHeld` when
        *entitlements* names one it does not hold. A call that changes nothing writes and
        audits nothing; pausing a paused grant keeps its first ``pause.at``. The record
        is written and synced before this returns, and nothing else is done under the
        lock: the caller stops the grant's turns after it."""
        changed = self._update_record(
            grant_id,
            pause=pause,
            bots=bots,
            caller=caller,
            entitlements=entitlements,
            rate_limit=rate_limit,
            workspace_roots=workspace_roots,
        )
        if changed is None:
            return None
        # The view reads the App's live approval, so it is built with the lock let go.
        grant, newly_paused = changed
        return _grant_view(grant_id, grant), newly_paused

    def _update_record(
        self,
        grant_id: str,
        *,
        pause: bool,
        bots: list[str] | None,
        caller: str,
        entitlements: list[str] | None,
        rate_limit: int | None,
        workspace_roots: list[str] | None = None,
    ) -> tuple[dict[str, Any], bool] | None:
        """:meth:`update`'s write under the lock: the grant's record and whether this call paused it."""
        _require_subject(caller)
        with self._revocations(announce=False), _LOCK:
            now = self._clock()
            state = self._load()
            grant = damaged.to_change(state, grant_id)
            if not _works_now(grant, now):
                return None
            if bots is not None or entitlements is not None or workspace_roots is not None:
                if grant.get("kind") == KIND_INSTALLED:
                    raise InstalledGrantField("an installed App's Bots follow the App's own page")
                if grant.get("kind") == KIND_OWNER_REMOTE:
                    raise RemoteGrantField("an owner_remote grant holds no such list")
            held = damaged.bot_ids(grant)
            if bots is not None and not set(bots) <= set(held):
                raise BotsNotHeld("bots may only drop Bots the grant holds")
            kept = held if bots is None else [name for name in held if name in set(bots)]
            ent_held = _entitlements(grant.get("entitlements"))
            if entitlements is not None and not set(entitlements) <= set(ent_held):
                raise EntitlementsNotHeld("entitlements may only drop ones the grant holds")
            ent_kept = (
                ent_held if entitlements is None else [e for e in ent_held if e in entitlements]
            )
            rate_held = _rate_limit(grant)
            rate_kept = rate_held if rate_limit is None else rate_limit
            roots_held = roots_terms.paths(grant.get("workspace_roots"))
            roots_kept = roots_held
            if workspace_roots is not None:
                narrowed = roots_terms.kept(grant.get("workspace_roots") or [], workspace_roots)
                if narrowed is None:
                    raise RootsNotHeld("workspace_roots may only drop folders the grant holds")
                roots_kept = roots_terms.paths(narrowed)
            newly_paused = pause and grant["status"] == ACTIVE
            if not newly_paused and (kept, ent_kept, rate_kept, roots_kept) == (
                held,
                ent_held,
                rate_held,
                roots_held,
            ):
                return grant, False
            if newly_paused:
                if _kind(grant) == KIND_OWNER_REMOTE:
                    remote_credential_stops.note()
                grant["status"] = PAUSED
                grant["pause"] = {"by": PAUSED_BY_USER, "at": int(now)}
            if kept != held:
                grant["bots"] = _grant_bots(kept)
                members = grant.get("bot_member_ids")
                if isinstance(members, dict):
                    grant["bot_member_ids"] = {n: m for n, m in members.items() if n in kept}
            if ent_kept != ent_held:
                grant["entitlements"] = ent_kept
            if rate_kept != rate_held:
                grant[RATE_LIMIT] = rate_kept
            if roots_kept != roots_held:
                grant["workspace_roots"] = narrowed
            if newly_paused:
                operation = "local_auth.pause"
            elif kept != held:
                operation = "local_auth.update_bots"
            elif ent_kept != ent_held:
                operation = "local_auth.update_entitlements"
            elif roots_kept != roots_held:
                operation = "local_auth.update_workspace_roots"
            else:
                operation = "local_auth.update_rate_limit"
            serialized = self._encode(state, now)
            change = Change(operation, "updated", f"grant={grant_id}")
            self._write_audited(serialized, change, caller)
            return grant, newly_paused

    def workspace_roots(self, grant_id: str) -> tuple[str, ...]:
        """The work folders a local grant that works now gives, each still the real
        directory the owner gave; ``()`` for any other grant. Blocking."""
        grant = self._working_grant(grant_id)
        if grant is None or grant.get("kind") == KIND_INSTALLED:
            return ()
        entries = [dict(e) for e in grant.get("workspace_roots") or () if isinstance(e, dict)]
        return roots_terms.live(entries, _kept_apart())

    def resume(self, grant_id: str, *, caller: str) -> dict[str, Any] | None:
        """The owner resumes one paused grant, audited under *caller*.

        Returns the grant as :meth:`grants` lists it, or ``None`` when no grant works
        now under that id. An active grant is answered as it is, with nothing written
        or audited. A revoked or expired grant is never made active again. A resumed
        grant that lists chats has its instance stream marked lost, so its next read is
        ``410 resync_required``: the chat events of the pause were not written to it."""
        _require_subject(caller)
        resumed = False
        with self._revocations(announce=False), _LOCK:
            now = self._clock()
            state = self._load()
            grant = damaged.to_change(state, grant_id)
            if not _works_now(grant, now):
                return None
            if self.revoke_asked(grant_id):
                raise RevokeNotStored(grant_id)
            if (
                grant["status"] == PAUSED
                and damaged.shown_pause(grant).get("by") == PAUSED_BY_APP_OFF
            ):
                raise PausedByAppOff("turn the App on to resume its grant")
            if grant["status"] == PAUSED:
                grant["status"] = ACTIVE
                grant.pop("pause", None)
                serialized = self._encode(state, now)
                change = Change("local_auth.resume", "resumed", f"grant={grant_id}")
                self._write_audited(serialized, change, caller)
                resumed = True
        events = self._instance_events
        if resumed and events is not None and _lists_chats(grant):
            # Without _LOCK, as every stream write here is.
            streams.later(events, lambda: events.lost(grant_id))
        # The view reads the App's live approval, so it is built with the lock let go.
        return _grant_view(grant_id, grant)

    # ── the app: tokens ───────────────────────────────────────────────

    def exchange_code(
        self, client_id: str, code: str, redirect_uri: str, verifier: str, issuer: str
    ) -> dict[str, Any]:
        if max(map(len, (client_id, code, redirect_uri, verifier))) > PRESENTED_MAX:
            raise AuthError("invalid_request", "a field is too long")
        presented = _digest(code)
        with self._revocations() as revoked, _LOCK:
            now = self._clock()
            state = self._load()
            rec = next(
                (
                    r
                    for r in damaged.rows(state, "requests").values()
                    if isinstance(r, dict) and _ct_eq(str(r.get("code_hash", "")), presented)
                ),
                None,
            )
            if rec is None:
                raise AuthError("invalid_grant", "the authorization code is wrong or expired")
            if rec.get("status") != "code_issued" or not damaged.whole_request(rec):
                # A code used twice: whoever holds the tokens it gave may not be the app.
                grant = damaged.to_revoke(state, rec.get("grant_id", ""))
                if grant is not None:
                    # Active or paused: a revoke ends either, and is announced.
                    newly = _live(grant)
                    _revoke(grant)
                    self._save(state, now)
                    # A grant past its expiry is dropped from the record, not revoked.
                    if newly and grant["expires_at"] > now:
                        revoked.append(rec["grant_id"])
                raise AuthError("invalid_grant", "the authorization code was already used")
            if rec["code_expires_at"] <= now:
                raise AuthError("invalid_grant", "the authorization code is wrong or expired")
            challenge = _b64url_encode(hashlib.sha256(verifier.encode("utf-8")).digest())
            if not (
                rec["client_id"] == client_id
                and rec["redirect_uri"] == redirect_uri
                and _CHALLENGE_RE.fullmatch(verifier)
                and _ct_eq(rec["code_challenge"], challenge)
            ):
                raise AuthError(
                    "invalid_grant", "client_id, redirect_uri or code_verifier is wrong"
                )
            grant_id = "grt_" + secrets.token_urlsafe(12)
            grant = {
                "namespace": rec["namespace"],
                "client_id": client_id,
                "client_name": damaged.shown_name(rec),
                "scopes": list(rec["granted_scopes"]),
                "entitlements": _entitlements(rec.get("granted_entitlements")),
                "bots": _grant_bots(rec.get("granted_bots", ())),
                "bot_member_ids": dict(rec.get("granted_bot_member_ids", {})),
                "bots_chat_terms": rec.get("bots_chat_terms"),
                "memory": rec.get("granted_memory"),
                "chat_titles": rec.get("granted_chat_titles"),
                "chats_list_terms": rec.get("chats_list_terms"),
                # Off unless the owner turned it on in the decision.
                "memory_global": rec.get("granted_memory_global") is True,
                "workspace_roots": [dict(r) for r in rec.get("granted_workspace_roots", ())],
                "status": ACTIVE,
                "created_at": now,
                "expires_at": now + REFRESH_MAX_SECS,
                "refresh_n": 0,
            }
            state["grants"][grant_id] = grant
            rec.update(status="exchanged", grant_id=grant_id)
            issued = self._issue(state, grant_id, grant, grant["scopes"], issuer, now)
        events = self._instance_events
        if events is not None and _lists_chats(grant):
            # Its instance stream is open from now on: a gateway that stops without its
            # shutdown step leaves it broken, so a turn end it never wrote is a resync.
            streams.later(events, lambda: events.prepare_if_open((grant_id,)))
        return issued

    def refresh(
        self, client_id: str, refresh_token: str, scope: str, issuer: str
    ) -> dict[str, Any]:
        if max(map(len, (client_id, refresh_token, scope))) > PRESENTED_MAX:
            raise AuthError("invalid_request", "a field is too long")
        parts = self._refresh_parts(refresh_token)
        with self._revocations() as revoked, _LOCK:
            now = self._clock()
            state = self._load()
            grant = state["grants"].get(parts[0]) if parts else None
            # A paused grant refreshes too: refusing would make the app drop its token,
            # and a resume would then find an app with none. Its new access token is
            # refused on every route but its own grant's while the pause lasts.
            if (
                parts is not None
                and grant is not None
                and _live(grant)
                and _kind(grant) == KIND_LOCAL
            ):
                grant_id, rotation = parts
                if rotation < grant["refresh_n"]:
                    # A rotated-out token came back: treat the grant as stolen.
                    _revoke(grant)
                    self._save(state, now)
                    if grant["expires_at"] > now:
                        revoked.append(grant_id)
                elif self.revoke_asked(grant_id):
                    # After the replay above, which ends the grant in its record too.
                    raise AuthError("invalid_grant", "the refresh token is revoked")
                elif (
                    rotation == grant["refresh_n"]
                    and grant["client_id"] == client_id
                    and min(grant["refresh_expires_at"], grant["expires_at"]) > now
                ):
                    scopes = scope.split() if scope else list(grant["scopes"])
                    if (
                        not scopes
                        or len(set(scopes)) != len(scopes)
                        or not set(scopes) <= set(grant["scopes"])
                    ):
                        raise AuthError("invalid_scope", "scope can only narrow the grant")
                    grant["refresh_n"] = rotation + 1
                    return self._issue(state, grant_id, grant, scopes, issuer, now)
        raise AuthError("invalid_grant", "the refresh token is wrong, used, expired or revoked")

    def _issue(
        self,
        state: dict[str, Any],
        grant_id: str,
        grant: dict[str, Any],
        scopes: list[str],
        issuer: str,
        now: float,
    ) -> dict[str, Any]:
        refresh_token = self._refresh_token(grant_id, grant["refresh_n"])
        grant["refresh_expires_at"] = now + REFRESH_IDLE_SECS
        self._save(state, now)
        return {
            **self._access_token(grant_id, grant, scopes, issuer, now),
            "refresh_token": refresh_token,
        }

    def _access_token(
        self, grant_id: str, grant: Mapping[str, Any], scopes: list[str], issuer: str, now: float
    ) -> dict[str, Any]:
        """A signed 5-minute access token for *grant*, in the token response's shape."""
        claims = {
            "iss": issuer,
            "client_id": grant["client_id"],
            "grant_id": grant_id,
            "scope": " ".join(scopes),
            # What the grant holds now. Never trusted alone: :meth:`verify` keeps only
            # what the grant's record still holds on each request.
            "ent": _entitlements(grant.get("entitlements")),
            "iat": int(now),
            "exp": int(now) + ACCESS_TTL_SECS,
            "jti": secrets.token_urlsafe(8),
            RENEWALS: grant.get(RENEWALS, 0),
            # For ``local_authorization_entry.signed_for_remote_owner``; the record admits.
            "kind": _kind(grant),
        }
        head = _b64url_encode(json.dumps({"alg": "HS256", "typ": TOKEN_TYP}).encode())
        body = _b64url_encode(json.dumps(claims, separators=(",", ":")).encode())
        return {
            "access_token": f"{head}.{body}.{self._sign(f'{head}.{body}')}",
            "token_type": "Bearer",
            "expires_in": ACCESS_TTL_SECS,
            "scope": claims["scope"],
            "crew_endpoint": issuer,
            "grant_id": grant_id,
        }

    def revoke_token(self, token: str) -> bool:
        """The app gives up its grant (RFC 7009). True when a grant was ended.

        An unknown token changes nothing, and neither does any token of an
        ``owner_remote`` grant: only the owner's revoke route ends one.
        """
        if len(token) > PRESENTED_MAX:
            return False
        parts = self._refresh_parts(token)
        claims = None if parts else self._claims(token)
        grant_id = parts[0] if parts else str(claims.get("grant_id")) if claims else ""
        with self._revocations() as revoked, _LOCK:
            now = self._clock()
            state = self._load()
            grant = damaged.to_revoke(state, grant_id)
            # A paused grant can be given up as well: that only takes power away.
            if not _live(grant) or _kind(grant) == KIND_OWNER_REMOTE:
                return False
            if parts is None or parts[1] <= grant.get("refresh_n", 0):
                _revoke(grant, now)
                self._save(state, now)
                # A grant past its expiry is dropped from the record, not revoked.
                if grant["expires_at"] > now:
                    revoked.append(grant_id)
                return True
            return False

    # ── the check a route runs ────────────────────────────────────────

    def _refresh_token(self, grant_id: str, rotation: int) -> str:
        body = f"{grant_id}.{rotation}"
        mac = hmac.new(self._refresh_key, body.encode(), hashlib.sha256).digest()
        return f"lr_{body}.{_b64url_encode(mac)}"

    def _refresh_parts(self, token: str) -> tuple[str, int] | None:
        """``(grant id, rotation)`` of a refresh token this gateway made, else ``None``."""
        match = _REFRESH_RE.fullmatch(token) if isinstance(token, str) else None
        if match is None:
            return None
        grant_id, rotation = match.group(1), int(match.group(2))
        if not _ct_eq(token, self._refresh_token(grant_id, rotation)):
            return None
        return grant_id, rotation

    def _sign(self, signing_input: str) -> str:
        return _b64url_encode(hmac.new(self._key, signing_input.encode(), hashlib.sha256).digest())

    def _claims(self, token: str) -> dict[str, Any] | None:
        """The claims of a token this gateway signed, whatever its expiry; else ``None``."""
        try:
            head, body, signature = token.split(".")
            if not _ct_eq(signature, self._sign(f"{head}.{body}")):
                return None
            header = json.loads(_b64url_decode(head))
            claims = json.loads(_b64url_decode(body))
        except (ValueError, TypeError):
            return None
        if header != {"alg": "HS256", "typ": TOKEN_TYP} or not isinstance(claims, dict):
            return None
        return claims

    def verify(self, access_token: str, *, expired_ok: bool = False) -> LocalCredential | None:
        """Who an access token speaks for, or ``None``: forged, expired, or its grant is
        revoked, expired or missing. Any failure to read the record refuses. A paused
        grant's token verifies with :attr:`LocalCredential.paused` set; ``crew_api_auth``
        refuses it on every route but one. *expired_ok* is for a request let in while the
        token was in date: its expiry alone then refuses nothing."""
        claims = self._claims(access_token)
        now = self._clock()
        if claims is None or not isinstance(claims.get("exp"), int):
            return None
        if claims["exp"] <= now and not expired_ok:
            return None
        try:
            grant = self._unless_revoke_asked(str(claims.get("grant_id")))
            if (
                not _live(grant)
                or grant["expires_at"] <= now
                or grant["client_id"] != claims.get("client_id")
                # A renewal ends every token made before it.
                or grant.get(RENEWALS, 0) != claims.get(RENEWALS, 0)
            ):
                return None
            # An installed App turned off, with the feature preview off, or reinstalled is
            # refused as paused even when no pause was written.
            paused = grant["status"] == PAUSED or _app_off(grant)
            installed = grant.get("kind") == KIND_INSTALLED
            # A paused credential may do nothing, so its scopes only name what it was
            # given; they never read the App's live state, which may be another install's.
            usable = grant["scopes"] if paused else _effective_scopes(grant)
            return LocalCredential(
                client_id=str(grant["client_id"]),
                grant_id=str(claims["grant_id"]),
                scopes=frozenset(str(claims.get("scope", "")).split()) & frozenset(usable),
                namespace=str(grant["namespace"]),
                paused=paused,
                # Both must hold it: an owner who took one back refuses the next request.
                entitlements=frozenset(_entitlements(claims.get("ent")))
                & frozenset(_entitlements(grant.get("entitlements"))),
                kind=_kind(grant),
                app=str(grant.get("app", "")) if installed else "",
                # Read with the grant on every request, so a lowered limit holds from the next.
                rate_limit_per_minute=_rate_limit(grant),
                client_name=damaged.shown_name(grant),
                expires_at=float(grant["expires_at"]),
                renewals=grant.get(RENEWALS, 0),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def refused_as(self, access_token: str) -> tuple[str, str]:
        """Why :meth:`verify` refused a token this gateway signed: ``(reason, grant id)``.

        The reason is :data:`EXPIRED` or :data:`REVOKED`, and ``("", "")`` for every
        other token. It never admits anyone: a caller that gets a reason still refuses.

        The order is :meth:`verify`'s. The signature is checked first, so a token
        this gateway did not sign gets no reason and the record is not read for it.
        The expiry is next, so a token past it is ``EXPIRED`` whatever became of its
        grant. Only then is the grant read, and ``REVOKED`` needs a record that is
        still kept and says so. A grant with no record, or a record that cannot be
        read, gets no reason.
        """
        claims = self._claims(access_token)
        if claims is None or not isinstance(claims.get("exp"), int):
            return "", ""
        grant_id = str(claims.get("grant_id"))
        now = self._clock()
        if claims["exp"] <= now:
            return EXPIRED, grant_id
        if self.revoke_asked(grant_id):  # no record says so yet
            return "", ""
        try:
            with _LOCK:
                grant = self._load()["grants"].get(grant_id)
            if grant is not None and grant["status"] == "revoked" and grant["expires_at"] > now:
                return REVOKED, grant_id
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return "", ""


def gateway_local_authorization() -> LocalAuthorization:
    """The gateway's own instance: the protected record and the gateway's signing key."""
    from kiro_crew import member_records
    from kiro_crew.dashboard.token_secret import _get_secret

    path = member_records.records_dir(LOCAL_GRANTS_KIND) / "state.json"
    return LocalAuthorization(path, _get_secret(), instance_events=gateway_instance_log())


__all__ = [
    "LOCAL_GRANTS_KIND",
    "NAMESPACE",
    "SCOPES",
    "AuthError",
    "BotsNotHeld",
    "BotsNotRequested",
    "ENTITLED_SCOPES",
    "ENTITLEMENTS",
    "EntitlementsNotHeld",
    "EntitlementsNotRequested",
    "InstalledGrantField",
    "RemoteGrantField",
    "KIND_ENTRY",
    "KIND_INSTALLED",
    "KIND_LOCAL",
    "KIND_OWNER_REMOTE",
    "LocalAuthorization",
    "PAUSED_BY_APP_OFF",
    "PausedByAppOff",
    "LocalCredential",
    "RequestAlreadyAnswered",
    "ScopeNeedsEntitlement",
    "ScopesNotRequested",
    "UnknownRequest",
    "gateway_local_authorization",
]
