"""Copy kiro-cli's Kiro sign-in into Kiro Crew's own sign-in, once, on the owner's press.

Kiro Crew runs only its own KAS engine (see its record in ``docs/decisions/``), so
a user who only ever signed in to kiro-cli must sign in to Kiro Crew once. That
sign-in needs a browser that can open the sign-in page, which a phone's managed
browser may refuse. This module lets the machine owner press one button instead: the AWS sign-in kiro-cli keeps on this computer (a company
sign-in through IAM Identity Center, or an AWS Builder ID) is copied into Kiro
Crew's vault, and Kiro Crew renews it on its own from then on, as after
``kirocrew kas login``. The design is ``rfc-use-the-kiro-cli-sign-in-once.md`` in
``docs/request-for-change/``.

What it reads, from kiro-cli's own store (``identity_stores.selected_store``):

* the token row ``<prefix>:odic:token`` (access token, its expiry, refresh token,
  region, start URL, OAuth flow),
* the client registration row ``<prefix>:odic:device-registration`` (client id and
  secret, the secret's expiry, region, OAuth flow, scopes), the pair an SSO-OIDC
  refresh needs,
* the ``api.codewhisperer.profile`` state row, for a company sign-in's profile ARN.

``<prefix>`` is ``kirocli`` (kiro-cli) or ``codewhisperer`` (Amazon Q CLI), the
same pair :data:`kiro_crew.identity_stores.AUTH_TOKEN_KEYS` names. A social or
external-IdP sign-in in kiro-cli is not offered: those rows are not read.

The rules:

* Never automatic. Only :func:`adopt`, called by the owner's dashboard request,
  writes, and only while Kiro Crew's vault holds no sign-in at all, a lapsed one
  included, so a stored Kiro Crew sign-in is never replaced or quietly swapped for
  another account.
* Read only. kiro-cli's store is opened read-only without following a link at its
  name (``kiro_prerequisite_identity_store._open_identity_db_readonly``) and is
  never changed.
* Audited. Every read is an audit-only SEL read event (:data:`READ_ID`, registered
  in ``hooks._AUDIT_ONLY_READ_IDS``); a read whose ``success``
  event cannot be recorded is dropped.
* No value leaves. Nothing here logs, raises or returns a token, a secret, a
  client id or a profile ARN. :func:`offer` answers what the strip names and an
  opaque key, and :func:`adopt` a code.
* Never a portal an edition manages (``endpoints.edition_manages``, asked with
  the canonical start URL every sign-in stores), nor any company portal while
  the edition's answer is unknown: a sign-in there is the edition's own, with
  its pinned profile, so the owner signs in as usual.
* Never a relocated kiro-cli store (``kas_bundle.kiro_cli_identity_store_is_relocated``):
  the fixed path may hold a leftover of another account.
* No network. The copied token is saved as read; a refresh happens on first use.

Off in an LTS build (the LTS decision record: an LTS build never asks for kiro-cli), and
on a host whose engine does not take the vault: KAS machine mode, a workload
identity, a pod that borrows its host's sign-in.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple, Optional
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

#: Answers of :func:`adopt`.
ADOPTED = "adopted"
NOT_OFFERED = "not_offered"
ALREADY_SIGNED_IN = "already_signed_in"
STORE_FAILED = "token_store_failed"
#: The longest company sign-in host the strip names (a DNS name's limit).
MAX_HOST_CHARS = 253
SIGNED_OUT = "signed_out"
OFFER_CHANGED = "offer_changed"

#: Keys :func:`offer_key` in this process only, so a key names nothing outside it.
_OFFER_KEY_SECRET = os.urandom(32)
#: The shape of an :func:`offer_key`; anything else is no offer.
_OFFER_KEY_RE = re.compile(r"[0-9a-f]{32}")


class Offer(NamedTuple):
    """What the strip offers: ``label`` to show, ``key`` to send back on the press."""

    label: str
    key: str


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

    ``None`` when kiro-cli stores none, when it cannot renew (no refresh token, no
    client registration of its flow, a lapsed client secret, a company sign-in with
    no profile), and when the store cannot be read or the read cannot be audited.
    Blocking file IO.
    """
    from kiro_crew import hooks
    from kiro_crew.agent_sdk.kas_bundle import kiro_cli_identity_store_is_relocated
    from kiro_crew.kiro_prerequisite_identity_store import _open_identity_db_readonly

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
            for prefix in KEY_PREFIXES:
                found = _token_from(con, prefix, now)
                if found is not None:
                    break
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


def _api_key_signs_in() -> bool:
    """Whether a new chat's engine signs in with the API key (``engine_sign_in``)."""
    from kiro_crew.agent_sdk.engine_sign_in import API_KEY, engine_sign_in

    return engine_sign_in(warn=False).kind == API_KEY


def _vault_is_empty(store: TokenStore) -> bool:
    """True only when the vault was read and holds no identity entry, even one that will not decrypt.

    :meth:`TokenStore.holds_no_identity`, not ``load``, which answers ``None`` for
    an entry it cannot read. Raises when the vault cannot be read.
    """
    return store.holds_no_identity()


def offer(store: TokenStore) -> Optional[Offer]:
    """Which sign-in the owner may be offered now. Blocking; never raises.

    ``None`` when nothing is offered. Otherwise the :class:`Offer`: its label is
    what the strip names, the host of a company sign-in's start URL
    (``company.awsapps.com``) or ``""`` for an AWS Builder ID, and its key is
    :func:`offer_key`. Never a token, an email or a profile ARN.
    """
    try:
        if not _host_takes_the_vault() or _api_key_signs_in() or not _vault_is_empty(store):
            return None
    except Exception:  # noqa: BLE001 - unknown answers no offer
        return None
    token = read_kiro_cli_sign_in()
    return None if token is None else Offer(_label(token), offer_key(token))


def offer_key(token: KasToken) -> str:
    """An opaque key for exactly this sign-in: its account, profile and refresh token.

    Keyed with a secret this process draws at import, so it reveals nothing and
    matches nothing in another process. Another account, profile or sign-in on
    the same portal gets another key.
    """
    parts = [token.identity, str(token.extra.get(START_URL_EXTRA_KEY) or "")]
    parts += [token.profile_arn or "", token.region or "", token.refresh_token or ""]
    digest = hmac.new(_OFFER_KEY_SECRET, "\0".join(parts).encode(), hashlib.sha256)
    return digest.hexdigest()[:32]


def _label(token: KasToken) -> str:
    """What the strip names for *token*: a company sign-in's host, ``""`` for a Builder ID."""
    if token.identity == "builder_id":
        return ""
    start_url = str(token.extra.get(START_URL_EXTRA_KEY) or "")
    return (urlsplit(start_url).hostname or start_url)[:MAX_HOST_CHARS]


def adopt(store: TokenStore, offered: Optional[str]) -> str:
    """Copy kiro-cli's sign-in into the empty vault. Blocking; never raises.

    Answers :data:`ADOPTED`, :data:`NOT_OFFERED` (nothing to copy, or a host whose
    engine does not take the vault), :data:`ALREADY_SIGNED_IN` (the vault holds a
    sign-in, lapsed or not, or one landed while this ran, or new chats now sign
    in with the API key), :data:`SIGNED_OUT` (a sign-out landed while this ran),
    :data:`OFFER_CHANGED` (kiro-cli now keeps another sign-in than *offered*, the
    :attr:`Offer.key` the strip showed) or
    :data:`STORE_FAILED`.
    The emptiness check and the save run under the vault's sign-out lock, the lock
    every sign-in save and sign-out holds, so a sign-in that lands at the same time
    is never overwritten.
    """
    from kiro_crew.auth.store import TokenStoreError

    try:
        if not _host_takes_the_vault():
            return NOT_OFFERED
    except Exception:  # noqa: BLE001
        return NOT_OFFERED
    # Read before kiro-cli's store, compared under the lock: a sign-out that lands
    # in between (any process, ``kirocrew kas logout`` included) is never undone,
    # as for every login (``TokenStore.signout_generation``).
    began = store.signout_generation()
    token = read_kiro_cli_sign_in()
    if token is None:
        return NOT_OFFERED
    if offered is None or not _OFFER_KEY_RE.fullmatch(offered):
        return OFFER_CHANGED
    if not hmac.compare_digest(offer_key(token), offered):
        return OFFER_CHANGED
    try:
        if _api_key_signs_in():
            return ALREADY_SIGNED_IN
    except Exception:  # noqa: BLE001 - unknown copies nothing
        return NOT_OFFERED
    answer = [ADOPTED]

    def _save_if_empty() -> None:
        if store.signout_generation() != began:
            answer[0] = SIGNED_OUT
            return
        if not _vault_is_empty(store):
            answer[0] = ALREADY_SIGNED_IN
            return
        # As every sign-in does (``KasLoginService._save_token``): the marker moves
        # first, so the account fingerprint reads the copy as a new sign-in.
        store.bump_signin_generation()
        store.save(token)

    try:
        store.with_signout_lock(_save_if_empty)
    except TokenStoreError as exc:
        logger.warning("could not save the kiro-cli sign-in copy (%s)", type(exc).__name__)
        return STORE_FAILED
    except Exception as exc:  # noqa: BLE001 - never a 500 with a value in it
        logger.warning("could not save the kiro-cli sign-in copy (%s)", type(exc).__name__)
        return STORE_FAILED
    if answer[0] == ADOPTED:
        logger.info("copied kiro-cli's %s sign-in into Kiro Crew's vault", token.identity)
    return answer[0]
