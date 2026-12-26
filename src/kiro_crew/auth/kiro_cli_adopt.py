"""Copy kiro-cli's Kiro sign-in into Kiro Crew's own sign-in, by itself, once per install.

Kiro Crew runs only its own KAS engine (see its record in ``docs/decisions/``), so
a user who only ever signed in to kiro-cli must sign in to Kiro Crew once. That
sign-in needs a browser that can open the sign-in page, which a phone's managed
browser may refuse. So when a gateway starts on an install whose Kiro Crew vault
has never held a sign-in, :func:`copy_at_start` copies the AWS sign-in kiro-cli
keeps on this computer (a company sign-in through IAM Identity Center, or an AWS
Builder ID) into Kiro Crew's vault, and Kiro Crew renews it on its own from then
on, as after ``kirocrew kas login``. The owner is told once, in a banner they
close (:func:`copied_notice`). The design is ``rfc-use-the-kiro-cli-sign-in-once.md``
in ``docs/request-for-change/``.

What it reads, from kiro-cli's own store (``identity_stores.selected_store``):

* the token row ``<prefix>:odic:token`` (access token, its expiry, refresh token,
  region, start URL, OAuth flow),
* the client registration row ``<prefix>:odic:device-registration`` (client id and
  secret, the secret's expiry, region, OAuth flow, scopes), the pair an SSO-OIDC
  refresh needs,
* the ``api.codewhisperer.profile`` state row, for a company sign-in's profile ARN.

``<prefix>`` is ``kirocli`` (kiro-cli) or ``codewhisperer`` (Amazon Q CLI), the
same pair :data:`kiro_crew.identity_stores.AUTH_TOKEN_KEYS` names. A social or
external-IdP sign-in in kiro-cli is not copied: those rows are not read.

The rules:

* Gateway start only, never from a request. An upgrade is a restart.
* Once per install: only while ``kas/.vault/secrets.enc`` has never existed and
  neither generation marker (``signed-in``, ``signed-out``) has been written. A
  sign-out leaves the file, so a vault that ever held a sign-in, on any release,
  is never filled again; a start that copies nothing uses nothing up.
* The default data home only: a test gateway, a worktree preview or a pod (a
  non-default ``KIROCREW_HOME``) never takes the owner's account.
* Only where a new chat would fail for lack of it: KAS is the main harness, its
  next spawn takes the bundle route with no usable sign-in and no
  ``KIRO_API_KEY`` signs in (``agent_sdk.kas_bundle.chat_needs_sign_in``).
* Read only. kiro-cli's store is opened read-only without following a link at its
  name (``kiro_prerequisite._open_identity_db_readonly``) and is
  never changed.
* Audited. Every read is an audit-only SEL read event (:data:`READ_ID`, registered
  in ``hooks._AUDIT_ONLY_READ_IDS``); a read whose ``success``
  event cannot be recorded is dropped.
* No value leaves. Nothing here logs, raises or returns a token, a secret, a
  client id or a profile ARN; the banner names only a company sign-in's host.
* Never a portal an edition manages (``endpoints.edition_manages``, asked with
  the canonical start URL every sign-in stores), nor any company portal while
  the edition's answer is unknown, nor anything on an edition profile whose
  context is not installed: a sign-in there is the edition's own, with its
  pinned profile, so the owner signs in as usual.
* Never a relocated kiro-cli store (``kas_bundle.kiro_cli_identity_store_is_relocated``):
  the fixed path may hold a leftover of another account.
* No network. The copied token is saved as read; a refresh happens on first use.

Off in an LTS build (the LTS decision record: an LTS build never asks for kiro-cli), and
on a host whose engine does not take the vault: KAS machine mode, a workload
identity, a pod that borrows its host's sign-in.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from kiro_crew.auth.login.endpoints import (
    AWS_REGION_RE,
    BUILDER_ID_START_URL,
    OIDC_SCOPES,
    OIDC_SCOPES_EXTRA_KEY,
    edition_manages,
)
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.auth.whoami import START_URL_EXTRA_KEY

logger = logging.getLogger(__name__)

#: The SEL read id every read of kiro-cli's store by this module is audited under.
READ_ID = "kiro_cli_adopt.kiro_cli_store"

#: The key prefixes kiro-cli (``kirocli``) and Amazon Q CLI (``codewhisperer``) use.
KEY_PREFIXES: tuple[str, ...] = ("kirocli", "codewhisperer")

#: A blob longer than this is not one kiro-cli wrote.
MAX_BLOB_CHARS = 64 * 1024

#: Answers of :func:`copy_at_start`.
COPIED = "copied"
#: The vault has held a sign-in before, or a generation marker exists.
USED = "used"
#: This start may not copy: not the default home, no edition context, a host
#: whose engine does not take the vault, or no chat needs a sign-in.
SKIPPED = "skipped"
#: kiro-cli keeps no sign-in Kiro Crew can renew.
NOTHING = "nothing"
STORE_FAILED = "token_store_failed"

#: The longest company sign-in host the banner names (a DNS name's limit).
MAX_HOST_CHARS = 253

#: In ``<data_home>/kas/``, created with ``O_EXCL`` by a real copy only, under the
#: sign-out lock: the banner's label and the sign-in generation the copy wrote.
COPIED_MARKER = "kiro-cli-sign-in-copied"
#: In the same directory, created when the owner closes the banner.
COPIED_CLOSED_MARKER = "kiro-cli-sign-in-copied-closed"
#: A copied marker longer than this is not one :func:`copy_at_start` wrote.
MAX_MARKER_BYTES = 1024


def _flow(value: object) -> str:
    """An OAuth flow label compared without case or separators: kiro-cli writes
    ``device_code``, ``DeviceCode`` and ``Pkce`` for the same flows."""
    return str(value or "").replace("_", "").replace("-", "").lower()


def _text(blob: dict[str, Any], key: str) -> str:
    value = blob.get(key)
    return value if isinstance(value, str) else ""


def _blob(con: Any, key: str) -> Optional[dict[str, Any]]:
    row = con.execute("SELECT value FROM auth_kv WHERE key=?", (key,)).fetchone()
    if not row or not isinstance(row[0], str) or len(row[0]) > MAX_BLOB_CHARS:
        return None
    data = json.loads(row[0])
    return data if isinstance(data, dict) else None


def _profile_arn(con: Any) -> str:
    from kiro_crew.lts_sign_in import kiro_cli_profile_arn

    tables = {row[0] for row in con.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    return kiro_cli_profile_arn(con, tables)


def _epoch(raw: object) -> Optional[int]:
    """A registration's ``client_secret_expires_at`` (RFC 3339 or epoch seconds) as epoch seconds."""
    from kiro_crew import identity_stores

    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return int(raw)
    parsed = identity_stores.parse_token_expiry(raw) if isinstance(raw, str) and raw else None
    return int(parsed.timestamp()) if parsed is not None else None


def _token_from(con: Any, prefix: str, now: datetime) -> Optional[KasToken]:
    """The sign-in under *prefix* as a vault entry, or ``None`` when it cannot renew."""
    from kiro_crew import identity_stores

    token = _blob(con, f"{prefix}:odic:token")
    registration = _blob(con, f"{prefix}:odic:device-registration")
    if token is None or registration is None:
        return None
    access = _text(token, "access_token") or _text(token, "accessToken")
    refresh = _text(token, "refresh_token") or _text(token, "refreshToken")
    client_id = _text(registration, "client_id")
    client_secret = _text(registration, "client_secret")
    region = _text(token, "region") or _text(registration, "region")
    start_url = _canonical_start_url(_text(token, "start_url"))
    expires_at = identity_stores.parse_token_expiry(
        token.get("expires_at") or token.get("expiresAt") or ""
    )
    if not (access and refresh and client_id and client_secret and region and start_url):
        return None
    # The region becomes the refresh host's name (``endpoints.oidc_url``).
    if not AWS_REGION_RE.fullmatch(region):
        return None
    if expires_at is None:
        return None
    if _text(registration, "region") and _text(registration, "region") != region:
        return None
    # kiro-cli refreshes only with a registration of the token's own flow.
    if _flow(registration.get("oauth_flow")) != _flow(token.get("oauth_flow")):
        return None
    secret_expires = _epoch(registration.get("client_secret_expires_at"))
    if secret_expires is not None and secret_expires <= now.timestamp():
        return None
    builder_id = start_url == BUILDER_ID_START_URL
    # A managed portal, or one the edition could not answer for, is never copied.
    if not builder_id and edition_manages(start_url) is not False:
        return None
    profile_arn = "" if builder_id else _profile_arn(con)
    if not builder_id and not profile_arn:
        return None
    scopes = registration.get("scopes")
    extra: dict[str, Any] = {START_URL_EXTRA_KEY: start_url}
    if (
        isinstance(scopes, list)
        and scopes
        and all(isinstance(s, str) for s in scopes)
        and tuple(scopes) != OIDC_SCOPES
    ):
        extra[OIDC_SCOPES_EXTRA_KEY] = list(scopes)
    return KasToken(
        access_token=access,
        expires_at=expires_at,
        provider="BuilderId" if builder_id else "Enterprise",
        identity="builder_id" if builder_id else "identity_center",
        refresh_token=refresh,
        profile_arn=profile_arn or None,
        region=region,
        client_id=client_id,
        client_secret=client_secret,
        client_secret_expires_at=secret_expires,
        extra=extra,
    )


def _canonical_start_url(raw: str) -> str:
    """*raw* in the form a sign-in stores and editions key by, or ``""`` when it is not one."""
    from kiro_crew.auth.service import InvalidStartUrlError
    from kiro_crew.auth.service import _canonical_start_url as canonical

    try:
        return canonical(raw)
    except InvalidStartUrlError:
        return ""


def _store_path() -> Path:
    """kiro-cli's store, chosen as the LTS sign-in reader chooses it (an unreachable anchor raises)."""
    from kiro_crew.lts_sign_in import _kiro_cli_store

    return _kiro_cli_store()


def read_kiro_cli_sign_in() -> Optional[KasToken]:
    """kiro-cli's renewable AWS sign-in as a vault entry, or ``None``. Never raises.

    Only the row kiro-cli signs in with counts (``selected_kiro_cli_entry``, the
    LTS reader's choice). ``None`` when kiro-cli stores none, when that row is a
    social or External IdP sign-in, when it cannot renew (no refresh token, no
    client registration of its flow, a lapsed client secret, a company sign-in with
    no profile), and when the store cannot be read or the read cannot be audited.
    Blocking file IO.
    """
    from kiro_crew import hooks
    from kiro_crew.agent_sdk.kas_bundle import kiro_cli_identity_store_is_relocated
    from kiro_crew.kiro_prerequisite import _open_identity_db_readonly
    from kiro_crew.lts_sign_in import _kiro_cli_rows, selected_kiro_cli_entry

    try:
        # A relocated kiro-cli keeps its live sign-in elsewhere; one left at the
        # fixed path may be another account's, and the redirect is never followed.
        if kiro_cli_identity_store_is_relocated():
            return None
        path = _store_path()
        os.lstat(path)
    except OSError:
        return None
    except Exception:  # noqa: BLE001 - an unlocatable store offers nothing
        return None
    con = _open_identity_db_readonly(path)
    if con is None:
        hooks.emit_internal_read_audit(READ_ID, "unreadable")
        return None
    now = datetime.now(timezone.utc)
    try:
        with contextlib.closing(con):
            # One read transaction: the token, the registration and the profile
            # come from the same state of the store, never across an account switch.
            con.execute("BEGIN")
            found = None
            entries = _kiro_cli_rows(con)
            # Only the account kiro-cli signs in with is copied: when that is a
            # kind Crew cannot renew, an older sign-in beside it is never taken.
            chosen = selected_kiro_cli_entry(entries, now).key if entries else ""
            prefix = chosen.split(":", 1)[0]
            if prefix in KEY_PREFIXES and chosen == f"{prefix}:odic:token":
                found = _token_from(con, prefix, now)
    except Exception as exc:  # noqa: BLE001 - a damaged store offers nothing
        logger.debug("kiro-cli's sign-in could not be read (%s)", type(exc).__name__)
        hooks.emit_internal_read_audit(READ_ID, "unreadable")
        return None
    if found is None:
        hooks.emit_internal_read_audit(READ_ID, "no_token")
        return None
    if not hooks.emit_internal_read_audit(READ_ID, "success"):
        return None
    return found


def _host_takes_the_vault() -> bool:
    """Whether a KAS spawn on this host signs in from Kiro Crew's vault."""
    from kiro_crew import edition, pod_host_sign_in, workload_identity
    from kiro_crew.agent_sdk.kas_machine import configured_machine_auth

    if edition.is_lts():
        return False
    if workload_identity.active() or pod_host_sign_in.active():
        return False
    return configured_machine_auth() is None


def _edition_context_ready() -> bool:
    """Whether the edition's answers can be trusted here: standalone, or its context installed.

    ``current_context`` raises on an edition profile whose context is not
    installed, where every portal would read as unmanaged.
    """
    from kiro_crew.platform.context import current_context

    try:
        current_context()
    except Exception:  # noqa: BLE001 - no context answers nothing
        return False
    return True


def _this_start_may_copy() -> bool:
    """Every condition of this start that is not about the vault. Blocking."""
    from kiro_crew.agent_sdk.kas_bundle import chat_needs_sign_in
    from kiro_crew.beacon import is_default_home

    return (
        is_default_home()
        and _edition_context_ready()
        and _host_takes_the_vault()
        and chat_needs_sign_in()
    )


def _never_signed_in(store: TokenStore) -> bool:
    """Whether this vault has never held a sign-in. Raises when that cannot be read."""
    return (
        store.never_written()
        and store.signin_generation() == ""
        and store.signout_generation() == ""
    )


def _label(token: KasToken) -> str:
    """What the banner names for *token*: a company sign-in's host, ``""`` for a Builder ID."""
    if token.identity == "builder_id":
        return ""
    start_url = str(token.extra.get(START_URL_EXTRA_KEY) or "")
    return (urlsplit(start_url).hostname or start_url)[:MAX_HOST_CHARS]


def _write_copied_marker(store: TokenStore, token: KasToken) -> None:
    """Record the copy for the banner. Never raises: a missing banner loses no sign-in."""
    from kiro_crew.platform_compat import is_link_or_junction

    body = json.dumps({"label": _label(token), "generation": store.signin_generation()})
    try:
        directory = store.kas_dir()
        if is_link_or_junction(directory):
            return
        fd = os.open(directory / COPIED_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except (OSError, ValueError):
        logger.warning("could not record the kiro-cli sign-in copy for its notice", exc_info=True)
        return
    try:
        os.write(fd, body.encode("utf-8"))
    except OSError:
        logger.warning("could not record the kiro-cli sign-in copy for its notice", exc_info=True)
    finally:
        os.close(fd)


def copy_at_start(store: TokenStore) -> str:
    """Copy kiro-cli's sign-in into a vault that never held one. Blocking; never raises.

    Run once per gateway start, off the event loop. Answers :data:`COPIED`,
    :data:`USED`, :data:`SKIPPED`, :data:`NOTHING` or :data:`STORE_FAILED`. The
    vault checks run again under the sign-out lock, which every sign-in save and
    sign-out holds, so a sign-in or sign-out that lands meanwhile, from any
    process, is never overwritten or undone. Shortcut: a ``kirocrew kas login``
    whose approval lands in the same seconds keeps both accounts, and the
    store's ranking picks one; the RFC records it.
    """
    try:
        if not _never_signed_in(store):
            return USED
        if not _this_start_may_copy():
            return SKIPPED
    except Exception:  # noqa: BLE001 - an unknown answer copies nothing
        return SKIPPED
    token = read_kiro_cli_sign_in()
    if token is None:
        return NOTHING
    answer = [COPIED]

    def _save_if_never_signed_in() -> None:
        if not _never_signed_in(store):
            answer[0] = USED
            return
        # As every sign-in does (``KasLoginService._save_token``): the marker moves
        # first, so the account fingerprint reads the copy as a new sign-in.
        store.bump_signin_generation()
        store.save(token)
        _write_copied_marker(store, token)

    try:
        store.with_signout_lock(_save_if_never_signed_in)
    except Exception as exc:  # noqa: BLE001 - TokenStoreError or worse; never a value in a log
        logger.warning("could not save the kiro-cli sign-in copy (%s)", type(exc).__name__)
        return STORE_FAILED
    if answer[0] == COPIED:
        logger.info("copied kiro-cli's %s sign-in into Kiro Crew's vault", token.identity)
    return answer[0]


def copy_at_gateway_start() -> str:
    """:func:`copy_at_start` on the gateway's own vault. Blocking; never raises."""
    from kiro_crew.auth.bridge import default_token_store

    try:
        store = default_token_store()
    except Exception:  # noqa: BLE001 - a vault that cannot open copies nothing
        return STORE_FAILED
    return copy_at_start(store)


def copied_notice(store: TokenStore) -> Optional[str]:
    """The banner's label while it shows, else ``None``. Blocking; never raises.

    It shows after a real copy until the owner closes it, and only while the
    vault still holds that very sign-in: another sign-in moves the sign-in
    generation the copy recorded, and a sign-out writes the sign-out generation,
    which is empty at every copy. The label is a company sign-in's host,
    or ``""`` for an AWS Builder ID.
    """
    from kiro_crew.platform_compat import is_link_or_junction

    try:
        directory = store.kas_dir()
        if is_link_or_junction(directory) or os.path.lexists(directory / COPIED_CLOSED_MARKER):
            return None
        path = directory / COPIED_MARKER
        if is_link_or_junction(path) or os.lstat(path).st_size > MAX_MARKER_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        label, generation = data.get("label"), data.get("generation")
        if not isinstance(label, str) or not isinstance(generation, str) or not generation:
            return None
        # A sign-out after the copy leaves the sign-in generation as it was.
        if generation != store.signin_generation() or store.signout_generation():
            return None
        return label[:MAX_HOST_CHARS]
    except (OSError, ValueError):
        return None


def close_copied_notice(store: TokenStore) -> bool:
    """Record that the owner closed the banner. True once closed. Blocking; never raises."""
    from kiro_crew.platform_compat import is_link_or_junction, make_owner_only_dir

    try:
        directory = store.kas_dir()
        if is_link_or_junction(directory):
            return False
        make_owner_only_dir(directory)
        fd = os.open(directory / COPIED_CLOSED_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return True
    except (OSError, ValueError):
        logger.warning("could not record the kiro-cli sign-in notice as closed", exc_info=True)
        return False
    os.close(fd)
    return True
