"""Token model + encrypted vault store with the External > Builder > Social priority.

KAS credentials live in a DEDICATED :class:`~kiro_crew.secrets.SecretVault`
instance rooted at ``<data_home>/kas`` (store: ``kas/.vault/secrets.enc``,
AES-256-GCM per entry). This is deliberately NOT the user-facing secrets vault
(``config_dir()``): login credentials are auto-refreshed session state managed by
the login/logout UI, not user-provided integration secrets — a separate store
path and key keeps them out of the ``/api/secrets`` panel and keeps the delete
semantics distinct (logout vs disconnect-integration).

Defense in depth: the whole ``kas`` directory is a keystone leaf in
``security._CREW_SECRET_LEAVES`` (the agent can neither read nor write it), and
the vault adds encryption at rest on top — a ciphertext-only leak (backup, sync,
accidental read) discloses nothing without ``kas/.vault/.vault_key``. Atomic
writes, cross-process locking, owner-only modes and Windows ACLs are the vault's
concern, not reimplemented here.
"""

from __future__ import annotations

import enum
import hashlib
import json
import logging
import os
import secrets
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidTag

from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.platform_compat import (
    acquire_lock,
    is_link_or_junction,
    make_owner_only_dir,
    release_lock,
)
from kiro_crew.secrets import SecretVault
from kiro_crew.sqlite_quarantine import reserve_quarantine_name

logger = logging.getLogger(__name__)

# KAS enters its refresh buffer at now + this margin; a delivered token must beat it.
REFRESH_MARGIN_SECS = 180

# Identity kinds, in the order KAS/kiro-cli resolve them when several are stored.
# External IdP wins, then Builder ID, then social (auth/mod.rs UnifiedBearerResolver).
_PRIORITY = ("external_idp", "builder_id", "identity_center", "social")
#: The identity kinds the store accepts, for callers that validate a caller-supplied
#: kind before handing it to the store (the same tuple, public name).
KNOWN_IDENTITIES: tuple[str, ...] = _PRIORITY

#: Refresh refusals this process saw: (vault dir, slot) -> digest of the refused
#: refresh token. Kept apart from the marker file so a write that fails still
#: leaves the refusal visible here (:meth:`TokenStore.refused_in_process`).
_REFUSED_IN_PROCESS: dict[tuple[str, str], str] = {}
_REFUSED_LOCK = threading.Lock()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class SocialProvider(enum.Enum):
    """Social login provider, spelled as the Kiro auth service expects on the wire."""

    GOOGLE = "Google"
    GITHUB = "Github"


@dataclass
class KasToken:
    """A resolved Kiro credential, in the shape the KAS contract consumes.

    ``provider`` is the governance classification KAS keys off — one of
    ``BuilderId`` / ``Google`` / ``Github`` / ``Enterprise`` / ``ExternalIdp`` /
    ``Internal``. ``profile_arn`` is mandatory for enterprise/IdC identities and feeds
    the ``X-Kiro-Profile-Arn`` header. Builder ID stores none (it has no profile to
    look up); the engine is given a fixed one, :func:`kiro_crew.auth.provider.kas_profile_arn`.
    """

    access_token: str
    expires_at: datetime  # timezone-aware UTC
    provider: str
    identity: str  # one of _PRIORITY — which store entry this came from
    refresh_token: str | None = None
    profile_arn: str | None = None
    region: str | None = None
    auth_method: str | None = None  # e.g. 'external_idp'; drives KAS TokenType header
    # IdC refresh needs the dynamically-registered client credentials.
    client_id: str | None = None
    client_secret: str | None = None
    client_secret_expires_at: int | None = None  # RegisterClient's, epoch seconds
    token_endpoint: str | None = None  # external_idp refresh
    # External IdP only: the granted scope and the audience its refresh grant repeats
    # (an IdP may narrow a refresh that omits them).
    scopes: str | None = None
    audience: str | None = None
    extra: dict = field(default_factory=dict)

    def is_expired(self, *, margin_secs: int = REFRESH_MARGIN_SECS) -> bool:
        """True when the token is at or inside KAS's refresh buffer."""
        now = datetime.now(timezone.utc)
        return (now.timestamp() + margin_secs) >= self.expires_at.timestamp()

    def is_usable(self) -> bool:
        """Can this stored identity still produce an access token without a sign-in?

        Either the access token is outside the engine's refresh margin, or a
        refresh token is present to renew it -- and, for an SSO-OIDC slot, the
        client registration that refresh needs has not lapsed: SSO-OIDC refuses a
        refresh past ``client_secret_expires_at`` with a bare ``invalid_client``,
        so such a slot cannot renew (kiro-cli drops the registration and treats the
        login as gone, ``auth/builder_id.rs``). The ONE predicate the spawn-time
        owner decision (:mod:`kiro_crew.auth.bridge`), ``kirocrew doctor`` and the
        dashboard's sign-in card all read, so they cannot disagree about whether a
        stored entry is live. What it cannot know without a network call is
        whether the issuer still accepts the refresh token; that verdict is
        recorded separately (:meth:`TokenStore.refresh_rejected`).
        """
        if not self.is_expired():
            return True
        return bool(self.refresh_token) and not self.registration_lapsed()

    def registration_lapsed(self) -> bool:
        """True when the client registration this token refreshes with is past its expiry.

        Only an SSO-OIDC sign-in (``builder_id`` / ``identity_center``) records one
        (``client_secret_expires_at``); an entry that recorded none never lapses.
        """
        lapse = self.client_secret_expires_at
        return isinstance(lapse, int) and lapse <= datetime.now(timezone.utc).timestamp()

    def refresh_blocker(self) -> str:
        """Why a refresh of THIS token cannot even be ATTEMPTED, or "" when it can.

        Every check here is local: it asks whether the token carries the inputs its own
        identity kind needs, never whether the issuer would accept them. A reason string
        rather than a bool so the code that REFUSES a token and the code that tries to
        refresh one report the same cause in the same words, which is the point of the
        predicate living here instead of being spelled out at each site.

        This is deliberately NOT folded into :meth:`is_usable`. That predicate answers a
        looser question -- could this entry serve, possibly after a refresh -- and its
        answer is read by the spawn-time owner decision, ``kirocrew doctor`` and the
        dashboard's sign-in card, which this change has no mandate to alter.
        """
        if not self.refresh_token:
            return f"no refresh token for identity {self.identity}"
        if self.identity in ("builder_id", "identity_center"):
            if not (self.client_id and self.client_secret):
                return "SSO-OIDC refresh needs stored client credentials"
            return ""
        if self.identity == "external_idp":
            if not self.token_endpoint:
                return "external IdP refresh needs a token endpoint"
            return ""
        if self.identity == "social":
            return ""
        return f"unknown identity for refresh: {self.identity}"

    def is_storable(self) -> bool:
        """Will the vault KEEP this token, as opposed to accepting the write and
        dropping it on the next read?

        A social or identity-center token needs a ``profile_arn``: KAS rejects one
        without it, so :meth:`TokenStore.load` treats such an entry as absent. That
        makes ``save`` succeeding a weaker fact than it looks -- the write lands and the
        entry then reads back as nothing.

        Exposed rather than left inline in ``load`` because a caller that is about to
        OVERWRITE a slot has to know the answer BEFORE it writes: discovering it
        afterwards means a live credential in that slot is already gone. One predicate
        with two readers, so the writer's idea of acceptable cannot drift from the
        reader's.

        Distinct from :meth:`is_usable`, which asks whether a token can still produce an
        access token. A token can be perfectly live and still not storable, which is
        exactly the case this exists for.
        """
        if self.identity in ("social", "identity_center"):
            return bool(self.profile_arn)
        return True

    def to_json(self) -> str:
        d = asdict(self)
        d["expires_at"] = self.expires_at.astimezone(timezone.utc).isoformat()
        return json.dumps(d)

    @classmethod
    def from_json(cls, raw: str) -> KasToken:
        d = json.loads(raw)
        d["expires_at"] = _parse_dt(d["expires_at"])
        # Drop unknown keys defensively so a forward-compatible entry still loads.
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


def _parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _keep_aside(path: Path) -> Path:
    """Rename ``path`` to a reserved ``<name>.corrupt-<UTC time>`` beside it."""
    target = reserve_quarantine_name(path)
    try:
        replace_with_retry(path, target)
    except OSError:
        target.unlink(missing_ok=True)
        raise
    return target


class TokenStoreError(Exception):
    """The vault store could not be read or written (distinct from a bad identity).

    Callers branch on this: an unknown identity kind raises ``ValueError`` (a 400
    at the API layer), while a storage failure raises ``TokenStoreError`` (a coded
    500) — without this split a corrupt vault envelope's ``ValueError`` would be
    misreported as an invalid-identity client error.
    """


class TokenStore:
    """Per-identity KAS tokens in a dedicated encrypted vault under ``<data_home>/kas``.

    Thin adapter over :class:`SecretVault`: identity kind -> vault entry name,
    ``KasToken.to_json()`` as the entry value. All storage hardening (atomic
    replace, cross-process flock, 0600/ACL, encryption, tamper detection via
    per-entry AAD) is the vault's.
    """

    def __init__(self, data_home: str | os.PathLike[str]) -> None:
        self._kas_dir = Path(data_home) / "kas"
        self._vault = SecretVault(self._kas_dir)

    def _assert_unlinked(self) -> None:
        """Refuse to operate through a linked ``kas`` or ``kas/.vault`` directory.

        The agent is denied writes INSIDE ``kas`` (keystone leaf), but before the
        directory first exists a link could be planted AT ``kas`` (or ``.vault``)
        pointing somewhere agent-readable — the vault would then write its key
        file and ciphertext through the link, making the bearer tokens
        decryptable. A cheap lstat at every entry point closes that.
        """
        for p in (self._kas_dir, self._kas_dir / ".vault"):
            if is_link_or_junction(p):
                raise TokenStoreError(f"refusing linked token-store directory: {p}")

    @staticmethod
    def _entry(identity: str) -> str:
        if identity not in _PRIORITY:
            raise ValueError(f"unknown identity kind: {identity!r}")
        return identity

    def lock_path(self, identity: str) -> Path:
        """Path to the per-identity refresh lock file (owner-only ``kas`` dir).

        The refresh single-flight flock is a coordination primitive, not a
        secret, so it stays a plain co-located file rather than a vault entry.
        """
        self._entry(identity)
        self._assert_unlinked()
        make_owner_only_dir(self._kas_dir)
        return self._kas_dir / f"refresh-{identity}.lock"

    def signout_lock_path(self) -> Path:
        """Path to the store-wide sign-out lock (owner-only ``kas`` dir).

        One lock for the whole store, taken OUTSIDE any identity's refresh lock:
        a sign-out holds it across every slot's delete and the generation bump,
        and a login holds it across its generation compare and its save, so the
        two cannot interleave between the compare and the write. Order is always
        sign-out lock, then an identity's refresh lock, never the reverse.
        """
        self._assert_unlinked()
        make_owner_only_dir(self._kas_dir)
        return self._kas_dir / "signout.lock"

    def with_signout_lock(self, action: Callable[[], None], *, shared: bool = False) -> None:
        """Run ``action`` while holding the store-wide sign-out lock.

        Same flock discipline as :meth:`_with_refresh_lock`; lock failures are
        ``TokenStoreError``. ``action`` may take identity refresh locks inside
        (``save`` and ``delete`` do), never the other way round.

        *shared* is for a reader: readers hold the lock together and a writer (a
        sign-in or sign-out, which hold it exclusively) excludes them all, so a read
        still never pairs one sign-in's token with another's marker. Every chat
        start reads the identity once, and taken exclusively for that read the lock
        queued a burst of starts behind each other's vault reads. On Windows the
        lock is exclusive either way.
        """
        try:
            from kiro_crew.platform_compat import open_create_or_existing

            fd = open_create_or_existing(str(self.signout_lock_path()), os.O_RDWR, 0o600)
        except OSError as err:
            raise TokenStoreError("could not take the sign-out lock") from err
        try:
            try:
                acquire_lock(fd, exclusive=not shared)
            except OSError as err:
                raise TokenStoreError("could not take the sign-out lock") from err
            try:
                action()
            finally:
                release_lock(fd)
        finally:
            os.close(fd)

    def _with_refresh_lock(self, identity: str, action: Callable[[], None]) -> None:
        """Run ``action`` while holding the identity's refresh lock (:meth:`lock_path`).

        The same flock :func:`kiro_crew.auth.refresh.ensure_fresh` holds across its
        HTTP round-trip and ``save``, so a vault WRITE from anywhere else -- a sign-in
        landing a new account in the slot, a sign-out deleting it -- is ordered
        against an in-flight refresh instead of interleaving with it. Blocks until a
        peer's refresh releases (POSIX flock; a bounded poll on Windows that raises
        rather than proceeding unserialized); lock failures are ``TokenStoreError``.
        """
        try:
            from kiro_crew.platform_compat import open_create_or_existing

            fd = open_create_or_existing(str(self.lock_path(identity)), os.O_RDWR, 0o600)
        except OSError as err:
            raise TokenStoreError(f"could not take the refresh lock for {identity}") from err
        try:
            try:
                acquire_lock(fd, exclusive=True)
            except OSError as err:
                raise TokenStoreError(f"could not take the refresh lock for {identity}") from err
            try:
                action()
            finally:
                release_lock(fd)
        finally:
            os.close(fd)

    def save(self, token: KasToken, *, hold_refresh_lock: bool = True) -> None:
        """Write ``token`` for its identity into the vault (encrypted at rest).

        Raises ``ValueError`` for an unknown identity kind and ``TokenStoreError``
        when the vault itself cannot be written.

        Runs under the identity's refresh lock by default, so a sign-in that lands a
        NEW account in a slot cannot be overwritten by a refresh of the OLD one that
        was already in flight: the refresher's ``save`` and this one are ordered, and
        whichever lands second is the state the vault keeps -- a sign-in landing after
        the refresh wins; one landing before it makes the refresher's in-lock re-read
        see the new token and skip its stale write. ``hold_refresh_lock=False`` is
        for the ONE caller that already holds the lock (the refresher itself); taking
        it again on a second descriptor would self-deadlock.
        """
        name = self._entry(token.identity)
        self._assert_unlinked()

        def _write() -> None:
            try:
                try:
                    self._vault.set_sync(name, token.to_json())
                except ValueError:
                    # A store no key can open refuses every write, so a sign-in
                    # could never replace it. Move it aside and write a new vault.
                    if not self._set_aside_unopenable_vault():
                        raise
                    self._vault.set_sync(name, token.to_json())
            except (OSError, ValueError, TypeError, AttributeError) as err:
                raise TokenStoreError(f"could not persist KAS token {token.identity}") from err
            # A credential that just landed supersedes any refusal recorded
            # against the one it replaces: a sign-in (or a refresh that
            # succeeded after all) must clear the "sign-in expired" verdict the
            # dashboard shows, or the card would keep saying so about a live
            # account. Cleared inside the same lock as the write, so a peer
            # cannot observe the new token beside the old verdict.
            self._clear_refresh_rejected_unlocked(token.identity)

        if hold_refresh_lock:
            self._with_refresh_lock(token.identity, _write)
        else:
            _write()
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the identity slug only, never the token value
        logger.debug("saved KAS token for identity=%s", token.identity)

    def set_profile_arn(self, identity: str, profile_arn: str) -> bool:
        """Change the profile ARN of *identity*'s stored token; False when none is stored.

        The token is read and written under the identity's refresh lock, so what is
        kept is whatever a refresh last wrote: a caller holding an older copy cannot
        put a renewed access or refresh token back. Raises like :meth:`save`.
        """
        changed = False

        def _swap() -> None:
            nonlocal changed
            current = self.load(identity)
            if current is None:
                return
            # The credentials are unchanged, so keep any refresh-rejected marker.
            try:
                self._vault.set_sync(identity, replace(current, profile_arn=profile_arn).to_json())
            except (OSError, ValueError, TypeError, AttributeError) as err:
                raise TokenStoreError(f"could not persist KAS token {identity}") from err
            changed = True

        self._with_refresh_lock(identity, _swap)
        return changed

    def _set_aside_unopenable_vault(self) -> bool:
        """Rename a vault that can never be opened again; True when one was moved.

        Unopenable means ``secrets.enc`` exists and its key file is missing or is not
        a 32-byte key, or the store is not a vault envelope. The vault refuses to mint
        a key over an existing store, so without this every later sign-in fails to
        save. The files are renamed to ``<name>.corrupt-<UTC time>`` beside the
        vault, never deleted, so a restored key can still open the old one. A key file
        that exists but cannot be read (a lock, a privacy prompt) is NOT lost: the
        files stay where they are and the save reports the failure.
        """
        vault = self._vault
        store_path, key_path = vault._store_path, vault._key_path
        with vault.hold_cross_process_lock():
            try:
                os.stat(store_path)
            except FileNotFoundError:
                return False
            try:
                key_size: int | None = os.stat(key_path).st_size
            except FileNotFoundError:
                key_size = None
            if key_size is None:
                reason = "key missing"
            elif key_size != 32:
                reason = "key has the wrong length"
            else:
                try:
                    vault._load_entries()
                except ValueError:
                    reason = "store is not a vault"
                else:
                    return False
            # A key of the wrong length opens nothing, so it moves with its store.
            # The key moves FIRST: if the store's rename then fails, the next
            # sign-in finds a store with no key and recovers; the other order
            # would leave a bad key with no store, which no later save replaces.
            moves = [store_path] if key_size in (None, 32) else [key_path, store_path]
            kept = [_keep_aside(path) for path in moves]
        logger.warning(
            "KAS sign-in vault could not be opened (%s); kept it as %s and started a new one",
            reason,
            ", ".join(p.name for p in kept),
        )
        return True

    def load(self, identity: str) -> KasToken | None:
        name = self._entry(identity)
        self._assert_unlinked()
        try:
            secret = self._vault.get(name)
        except (
            OSError,
            ValueError,
            KeyError,
            UnicodeError,
            TypeError,
            AttributeError,
            InvalidTag,
        ) as err:
            # Unreadable store, malformed envelope (including valid JSON that is
            # not an object — .get on a list/str raises AttributeError/TypeError),
            # or a tampered/undecryptable entry: treat as absent rather than
            # crashing status with a 500. InvalidTag also covers a ciphertext
            # transplanted between entries (AAD mismatch).
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs identity + error class, never the token value
            logger.warning("failed to read KAS token %s: %s", identity, err)
            return None
        if secret is None:
            return None
        try:
            token = KasToken.from_json(secret.reveal())
        except (ValueError, KeyError, TypeError) as err:
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the identity + parse error, never the token value
            logger.warning("corrupt KAS token entry %s: %s", identity, err)
            return None
        # A social/IdC token without a profile ARN is invalid (KAS rejects it); drop it.
        # The rule lives on the token (:meth:`KasToken.is_storable`) so a writer about to
        # overwrite a slot can consult it BEFORE writing, rather than learning here that
        # the entry it just replaced a live credential with reads back as nothing.
        if not token.is_storable():
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the identity slug only, never the token value
            logger.debug("token %s has no profile ARN, treating as invalid", identity)
            return None
        return token

    def delete(self, identity: str) -> None:
        """Delete one identity's stored token. Propagates failures.

        A logout that could not actually remove the credential must NOT report
        success — the caller (the logout handler) turns a raised ``TokenStoreError``
        into a coded error, rather than a false HTTP 200 while the bearer token
        still sits in the store. ``ValueError`` still means a bad identity kind.

        The delete runs under the identity's refresh lock (:meth:`lock_path`, the
        same flock :func:`kiro_crew.auth.refresh.ensure_fresh` holds across its
        HTTP round-trip and ``save``). Unserialized, a refresh that began before
        the logout could persist a renewed token AFTER the delete and the logout
        would report success while a live credential sat in the vault. Ordered
        either way the outcome is right: refresh-then-delete leaves nothing, and
        delete-then-refresh makes the refresher's in-lock re-read find nothing and
        stop (it never re-persists the token it was handed).
        """
        name = self._entry(identity)
        self._assert_unlinked()

        def _remove() -> None:
            try:
                self._vault.delete_sync(name)
            except (OSError, ValueError, TypeError, AttributeError) as err:
                raise TokenStoreError(f"could not delete KAS token {identity}: {err}") from err
            # Nothing stored means nothing to have been refused; a stale marker
            # would otherwise resurface against the NEXT sign-in into this slot
            # before its own first refresh.
            self._clear_refresh_rejected_unlocked(identity)

        self._with_refresh_lock(identity, _remove)

    def delete_if(self, identity: str, should_delete: Callable[[KasToken], bool]) -> bool:
        """Delete *identity*'s token only when *should_delete* says so, judged and done
        under the identity's refresh lock.

        A refresh in another process holds that lock across its renew and ``save``,
        so the token judged here is the one deleted: a renewal cannot land between
        the check and the delete. Returns whether a token was deleted. Exceptions
        from *should_delete* propagate and nothing is deleted.
        """
        name = self._entry(identity)
        self._assert_unlinked()
        deleted = False

        def _check_and_remove() -> None:
            nonlocal deleted
            held = self.load(identity)
            if held is None:
                # ``load`` also answers None for an entry it could not read; one the
                # vault still lists is reported, not passed over as empty.
                try:
                    listed = name in self._vault.list_names()
                except Exception as err:  # noqa: BLE001 - unknown, so not "empty"
                    raise TokenStoreError(f"could not read KAS token {identity}") from err
                if listed:
                    raise TokenStoreError(f"could not read KAS token {identity}")
                return
            if not should_delete(held):
                return
            try:
                self._vault.delete_sync(name)
            except (OSError, ValueError, TypeError, AttributeError) as err:
                raise TokenStoreError(f"could not delete KAS token {identity}: {err}") from err
            self._clear_refresh_rejected_unlocked(identity)
            deleted = True

        self._with_refresh_lock(identity, _check_and_remove)
        return deleted

    # ---- refresh-rejected marker ---------------------------------------------
    #
    # Whether the issuer still honours a stored refresh token cannot be read off
    # the token; it is learned the first time a refresh is attempted and refused.
    # That verdict is recorded here as a plain, token-free sidecar file next to
    # the vault -- a timestamp, never a value -- so the dashboard can say
    # "sign-in expired, sign in again" instead of showing a live-looking account
    # whose every callback fails. It is a REPORT, not a decision: the spawn-time
    # owner choice does not read it (a lapsed Crew identity is surfaced to the
    # user, never silently handed back to kiro-cli's login), and any new
    # credential landing in the slot clears it.

    def _refresh_rejected_path(self, identity: str) -> Path:
        self._entry(identity)
        return self._kas_dir / f"refresh-rejected-{identity}"

    def _clear_refresh_rejected_unlocked(self, identity: str) -> None:
        try:
            self._refresh_rejected_path(identity).unlink(missing_ok=True)
        except OSError:
            # The credential write/delete itself succeeded; a marker that could
            # not be removed is a stale diagnostic, not a failed operation.
            logger.debug("could not clear refresh-rejected marker for %s", identity, exc_info=True)

    def clear_refresh_rejected(self, identity: str) -> None:
        """Remove this identity's refusal marker, if any. Called by the refresher
        from inside the identity's refresh lock when the issuer answered without
        naming a refusal. Never raises."""
        try:
            self._clear_refresh_rejected_unlocked(identity)
        except ValueError:
            logger.debug("no refresh-rejected marker kind for %s", identity, exc_info=True)

    def mark_refresh_rejected(self, identity: str, refresh_token: str | None = None) -> None:
        """Record that the issuer refused this identity's refresh token.

        Called by the refresher from inside the identity's refresh lock, so it needs
        no lock of its own. Given *refresh_token* (the refused one), the refusal is
        also kept in this process's memory BEFORE the marker is written, so a check
        in this process (:meth:`refused_in_process`) still sees it when the write
        fails (a full disk). The marker file is best-effort: one that cannot be
        written costs other processes the refusal's wording, not the refusal itself,
        which the caller still raises. Never raises.
        """
        if refresh_token:
            with _REFUSED_LOCK:
                _REFUSED_IN_PROCESS[(str(self._kas_dir), identity)] = _digest(refresh_token)
        try:
            path = self._refresh_rejected_path(identity)  # ValueError for an unknown kind
            self._assert_unlinked()
            make_owner_only_dir(self._kas_dir)
            path.write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")
        except (OSError, TokenStoreError, ValueError):
            logger.debug("could not record refresh-rejected marker for %s", identity, exc_info=True)

    def refused_in_process(self, token: KasToken) -> bool:
        """Did THIS process see the issuer refuse *token*'s refresh token?

        Keyed on a digest of the refused refresh token, so a new sign-in in the
        slot (another refresh token, saved by any process) is never read as refused.
        """
        if not token.refresh_token:
            return False
        with _REFUSED_LOCK:
            refused = _REFUSED_IN_PROCESS.get((str(self._kas_dir), token.identity))
        return refused is not None and secrets.compare_digest(refused, _digest(token.refresh_token))

    def refresh_rejected_strict(self, identity: str) -> datetime | None:
        """Like :meth:`refresh_rejected`, but a marker it cannot read RAISES.

        For a fail-closed reader (the LTS gate): only a marker that is not
        there is "not refused". A marker that exists but cannot be parsed still
        records a refusal, so it answers now.
        """
        try:
            raw = self._refresh_rejected_path(identity).read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        try:
            return _parse_dt(raw)
        except ValueError:
            return datetime.now(timezone.utc)

    def refresh_rejected(self, identity: str) -> datetime | None:
        """When the issuer last refused this identity's refresh token, or ``None``.

        ``None`` also for an unreadable or malformed marker: the marker is a hint
        for the dashboard, and a hint that cannot be read is simply absent.
        """
        try:
            raw = self._refresh_rejected_path(identity).read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            return None
        try:
            return _parse_dt(raw)
        except ValueError:
            return None

    # ── sign-out generation: one marker every process that empties the vault bumps ──

    def _signout_generation_path(self) -> Path:
        return self._kas_dir / "signed-out"

    def signout_generation(self) -> str:
        """An opaque value that changes on every sign-out, ``""`` before the first.

        A login reads it when it begins and again, under :meth:`with_signout_lock`,
        right before it persists its credential
        (:meth:`KasLoginService._persist_and_finish`); a different value means a
        sign-out landed in between -- from ANY process on this host, the gateway's
        own sign-out or a ``kirocrew kas logout`` in a shell -- and the credential
        must not be written into the vault that sign-out just emptied. The gateway's
        in-memory epoch covers only its own pending logins; this is the same guard
        across processes. An unreadable marker reads as ``""``, so a login that began
        before the marker existed still refuses once one is written.
        """
        try:
            return self._signout_generation_path().read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            return ""

    def bump_signout_generation(self) -> None:
        """Record a sign-out so a login begun before it refuses to persist.

        Called by every sign-out path after the slots are deleted, inside
        :meth:`with_signout_lock`. NOT best-effort, unlike the refresh-rejected
        marker: the marker IS the fence that keeps a login pending in another
        process from re-filling the vault this sign-out emptied, so a marker that
        cannot be written raises ``TokenStoreError`` and the sign-out reports
        failure -- the slots are already gone, but "signed out" must not be
        published while a pending approval can still undo it. A fresh random
        value rather than a counter, so two processes bumping at once cannot land
        on one value a pending login already read.
        """
        try:
            self._assert_unlinked()
            make_owner_only_dir(self._kas_dir)
            self._signout_generation_path().write_text(secrets.token_hex(16), encoding="utf-8")
        except OSError as err:
            raise TokenStoreError("could not record the sign-out generation") from err

    # ── sign-in generation: one marker every completed sign-in bumps ──

    def _signin_generation_path(self) -> Path:
        return self._kas_dir / "signed-in"

    def signin_generation(self) -> str:
        """An opaque value that changes on every completed sign-in, ``""`` before the first.

        Folded into the vault's identity fingerprint
        (:func:`kiro_crew.auth.bridge.vault_identity_claims`). Two accounts of the
        same kind can come back with the same ``profileArn``, so none of the
        fingerprinted claims tells them apart; this marker does, because every
        sign-in writes a new value and a token refresh writes none. A company
        sign-in waiting for a profile pick reads it at approval too, and its pick
        saves only while it is unchanged (``KasLoginService._save_token``). An
        unreadable marker reads as ``""``.
        """
        try:
            return self._signin_generation_path().read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            return ""

    def bump_signin_generation(self) -> None:
        """Record a completed sign-in, so the fingerprint reads it as an account change.

        Called by the login service right before it saves the new credential,
        inside :meth:`with_signout_lock`. A same-account re-sign-in bumps it too:
        the model catalog then goes cold and the session sweep retires once,
        which is the safe answer when the server cannot say which account it is.
        A fresh random value rather than a counter, like
        :meth:`bump_signout_generation`. NOT best-effort: raises
        ``TokenStoreError`` when the marker cannot be written, and the login then
        fails before the credential is saved, because a saved sign-in the
        fingerprint cannot see would keep serving the previous account's state.
        """
        try:
            self._assert_unlinked()
            make_owner_only_dir(self._kas_dir)
            self._signin_generation_path().write_text(secrets.token_hex(16), encoding="utf-8")
        except OSError as err:
            raise TokenStoreError("could not record the sign-in generation") from err

    def resolve(self) -> KasToken | None:
        """Return the highest-priority stored token (External > Builder > Social).

        Does NOT refresh — callers that need a live token refresh the result
        themselves. Returns None when nothing is stored.
        """
        for identity in _PRIORITY:
            token = self.load(identity)
            if token is not None:
                return token
        return None

    def holds_no_identity(self) -> bool:
        """Whether the vault was read and stores no identity entry at all.

        :meth:`resolve` reports a vault it cannot read or decrypt as empty, so status
        never fails on one. This reads only the entry map and RAISES when that cannot be
        read (an unreadable or corrupt ``secrets.enc``, a linked directory), so True means
        nothing is stored. An entry that would not decrypt or parse still counts as stored.
        Only a missing ``secrets.enc`` is an empty vault.
        """
        self._assert_unlinked()
        try:
            # The vault's own attribute, not the filename spelled out again here, so
            # a rename inside SecretVault can never point this at a missing file
            # (renaming the attribute fails closed: the caller treats a raise as no
            # proof). Read rather than exposed, since the secrets package is a
            # sensitive path this check does not need to change.
            os.stat(self._vault._store_path)
        except FileNotFoundError:
            return True
        stored = set(self._vault.list_names())
        return not any(identity in stored for identity in _PRIORITY)

    def write_stamp(self) -> str:
        """An opaque value that changes whenever the vault file is rewritten.

        One ``stat`` of ``secrets.enc``; nothing is read or decrypted, so it is
        cheap enough to call on every dashboard poll. Every write is an atomic
        replace, so a sign-in, a refresh that persisted a token, and a sign-out
        each yield a new inode and a new value. ``"absent"`` when the file does
        not exist; ``""`` when it could not be examined (unknown, and stable, so
        a caller comparing two unknowns sees no change rather than churning).
        """
        try:
            self._assert_unlinked()
            st = os.stat(self._vault._store_path)
        except FileNotFoundError:
            return "absent"
        except (OSError, TokenStoreError):
            return ""
        return f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"
