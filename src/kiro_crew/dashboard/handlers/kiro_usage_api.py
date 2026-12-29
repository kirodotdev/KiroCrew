"""Direct ``GetUsageLimits`` client for real Kiro credit usage.

Background — why this module exists
-----------------------------------
kiro-cli's ``/usage`` stdout stopped emitting the overage/total for org-managed
KIRO POWER accounts (it now caps at ``10000 of 10000 covered in plan``). The
dashboard credit pill scraped that text, so it froze at the plan limit even
when the account was well into overage. The real numbers still exist — the Kiro
IDE credit meter reads them from the ``GetUsageLimits`` API. This module calls
that same API on the Kiro control plane (``management.<region>.kiro.dev``), the
host kiro-cli itself uses for it, so Kiro Crew surfaces the true
used/limit/overage regardless of how kiro-cli reshuffles its stdout.

Whose credits are these?
------------------------
Several credentials can be readable at once (an IDE cache, a kiro-cli store, a
leftover file from a profile the user has since signed out of), and "unexpired"
does not mean "the one kiro-cli is actually using": a token for a signed-out
profile stays valid at the API until it expires on its own. Picking by fixed path
order therefore reports that profile's credits after a profile switch, and a
gateway restart does not help because the order is the same on boot.

So the caller passes ``expected_arn`` — the profile ARN ``kiro-cli whoami``
reports for itself — and a candidate is only used when its own
ListAvailableProfiles ARN equals it. Credentials for any other account are
skipped without being spent on a GetUsageLimits call. When every candidate is
rejected the function fails closed (``None``) and the caller degrades to
scraping kiro-cli's own ``/usage`` output, which describes the right account by
construction. Showing a different account's number is the failure being
prevented; showing no number for one refresh is not.

There are TWO proofs of ownership, never an unverified path. When whoami reports a
profile ARN, a candidate qualifies by matching it. When it reports none — a Builder
ID account, or an older kiro-cli that prints no ``Profile:`` block, or a whoami that
failed outright — a candidate qualifies only by PROVENANCE: it must come from
kiro-cli's own auth store, where a token is the signed-in account's credential by
construction. That is the same trust argument that makes scraping kiro-cli's own
``/usage`` output safe, so it costs nothing to rely on here.

What is refused in the no-ARN case is a credential from the JSON SSO caches or
another product's store. Those may well be the same account, but nothing proves it,
and treating them as interchangeable is what served one Builder ID account's
leftover token as a different Builder ID account's balance.

Provenance-anchoring is what keeps the API path available to every account class.
Requiring an ARN instead would push all profile-less accounts onto the text scrape —
a kiro-cli subprocess on every refresh, slower and lossier (recent kiro-cli prints
no overage line) than the direct call this module makes.

It is a read-only client: it reads the live bearer token that kiro-cli already
maintains and makes one authenticated call. The JSON SSO cache files live under
``~/.aws`` (a sensitive path), so they are read via
``hooks.safe_read_file_internal`` (which enforces ``is_sensitive_path`` and
emits a fail-closed SEL audit), not directly. On Linux, where those files are
not refreshed, the live token is read from the kiro-cli/amazon-q SQLite auth
store (``~/.local/share`` — not a sensitive path, so it cannot route through
``safe_read_file_internal``, but the credential read is still SEL-audited via
``hooks.emit_internal_read_audit`` and fails closed if the audit cannot be
recorded — opened read-only). It does NOT self-refresh the token via SSO-OIDC
(kiro-cli keeps the SQLite token fresh during normal use) — on 401/403 (or the
control plane's 400 ``AccessDeniedException`` for a dead token) it fails
closed and the caller falls back to the legacy text scrape.

That freshness dependency is an OPERATIONAL requirement, not just an
implementation note. The store this module reads is refreshed as a side effect of
kiro-cli being driven, so on an install where the sign-in is owned elsewhere and
kiro-cli is never invoked directly, the stored token passes its expiry with
nothing to renew it. ``_unexpired`` then drops it, no credential is left to try,
and this module fails closed forever. Not refreshing here stays deliberate -- a
refresh belongs to whoever owns the sign-in -- but the caller must be able to
tell that state apart from "this account has no credit plan", because the two
have different remedies and only one of them is free. That is what the
``auth_state`` of :func:`fetch_usage_limits` reports, and it is why
:data:`AUTH_NO_CREDENTIAL` exists.

The HTTP call uses the Python standard library (``urllib``) rather than a
third-party client, so this module adds no new dependency to the public repo.

Security controls (fixed as acceptance criteria):
  1. Endpoint is a hardcoded AWS prod host from a region table keyed by the
     whoami profile ARN — never config-derived.
  2. TLS verification is always on (default ``ssl`` context: cert chain +
     hostname).
  3. Redirects are disabled (see ``_NoRedirect``) so the token can never be
     replayed to a redirected host.
  4. The bearer token is never logged (only HTTP status codes are).
  5. Any failure returns ``None`` (fail-closed) so the caller degrades to the
     text scrape rather than showing a fabricated number.
  6. The caller runs the returned dict through ``_redact_strings`` before it is
     cached and served.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from kiro_crew import hooks, kiro_cps_hosts
from kiro_crew import usage_limit_contract as contract

# The kiro-cli store is also read in this process through the shim; one SQLite
# library keeps the other readers' locks when this connection closes.
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.dashboard.handlers.kiro_usage_fields import plan_fields, user_id_field, with_windows
from kiro_crew.identity_stores import (
    AUTH_EXTERNAL_IDP_TOKEN_KEY,
    AUTH_PROFILE_STATE_KEY,
    AUTH_TOKEN_KEYS,
    Trust,
    parse_token_expiry,
    sqlite_dbs,
)
from kiro_crew.sqlite_uri import read_only_uri

logger = logging.getLogger(__name__)

# Kiro control-plane hosts (control 1): source literals, never config-derived.
# The hosts kiro-cli sends GetUsageLimits and ListAvailableProfiles to: sign-in's
# own table, read from ``kiro_cps_hosts``, which imports nothing, so this module
# still loads without ``kiro_crew.auth`` and aiohttp at dashboard boot. A missing
# ARN falls back to us-east-1; a region outside this table falls back to its own
# partition's default, never to another partition's host.
_USAGE_ENDPOINTS = kiro_cps_hosts.CPS_ENDPOINTS
_DEFAULT_USAGE_REGION = "us-east-1"
_USAGE_ENDPOINT = _USAGE_ENDPOINTS[_DEFAULT_USAGE_REGION]
_SVC = "com.amazon.aws.codewhisperer.runtime.AmazonCodeWhispererService"
_TARGET_GET_USAGE = f"{_SVC}.GetUsageLimits"
_TARGET_LIST_PROFILES = f"{_SVC}.ListAvailableProfiles"
#: Pages one profile lookup may read, the same bound as the sign-in listing's.
_LIST_PROFILES_MAX_PAGES = 20
# The control plane refuses a GetUsageLimits that names no profile
# (400 ValidationException "Invalid profileArn."). An account with no listed
# profile is a Builder ID one, and kiro-cli sends this fixed profile for it. The
# same value as ``kiro_crew.auth.provider.BUILDER_ID_PROFILE_ARN`` (a test holds
# them equal), copied for the boot-import reason given above.
_BUILDER_ID_PROFILE_ARN = "arn:aws:codewhisperer:us-east-1:638616132270:profile/AAAACCCCXXXX"
# ``__type`` names (the part after ``#``) of a 400 that refuses the bearer
# itself. The control plane answers a dead token with
# ``400 AccessDeniedException "Invalid token"`` (namespaced ``__type``)
# where the CodeWhisperer runtime host answers 401, so such a 400 counts as a
# 401 here.
_AUTH_REFUSAL_400_TYPES = frozenset({"AccessDeniedException", "UnauthorizedException"})
_CONTENT_TYPE = "application/x-amz-json-1.0"
# A Kiro/Q user-agent is required for the IDE-origin code path; without it the
# API rejects the request.
_USER_AGENT = "AmazonQ-For-CLI/1.24.0 ua/2.0 os/linux lang/rust KiroCrew"
# The ``TokenType`` header value for an External IdP token. The control plane
# picks its authenticator from it and refuses such a token without it, as
# ``auth/login/control_plane.cps_headers`` and kiro-cli both send it.
TOKEN_TYPE_EXTERNAL_IDP = "EXTERNAL_IDP"
#: The ``TokenType`` for a ``KIRO_API_KEY`` (``kiro_usage_api_key``), as kiro-cli sends it.
TOKEN_TYPE_API_KEY = "API_KEY"
_TIMEOUT_SECS = 15
# Aggregate wall-clock budget across ALL candidate tokens. Each token can cost
# several 15s requests (paged ListAvailableProfiles + GetUsageLimits), so without
# this the pill could spin for minutes before falling back to the text scrape.
# Once exceeded we stop listing pages and trying tokens and let the caller
# degrade to the scrape.
_TOTAL_DEADLINE_SECS = 30

# ``auth_state`` values reported by :func:`fetch_usage_limits`, so the
# caller can tell an AUTH-CLASS failure (one a fresh sign-in fixes) from every
# other reason the usage read came back empty.
#
# The distinction is not cosmetic. The ``/usage`` text scrape that follows a failed
# read is a kiro-cli slash command over this same API, so it needs the same sign-in
# and fails the same way when the stored credential has expired. Reporting that as
# "the account has no credit plan" names a cause that did not happen; the one remedy
# is a fresh sign-in, and the pill can only say so when the failure is known to be
# auth-class. Only these two states may be reported as "sign in again"; everything
# else stays deliberately unclassified.

#: A candidate credential was accepted and usage was returned.
AUTH_OK = "ok"
#: No unexpired credential was readable at all, so no request was even attempted.
#: This is the expired-store state: ``_unexpired`` drops a lapsed token, leaving
#: nothing to try. It also covers "never signed in" and "the credential could not
#: be read", which are deliberately NOT split out -- the remedy is the same for
#: all three, and none of them can be told apart without claiming more than is
#: known.
AUTH_NO_CREDENTIAL = "no_credential"
#: A credential was tried against GetUsageLimits and was refused as a credential
#: (:func:`_is_auth_refusal`: a 401, or a 400 whose ``__type`` is
#: ``AccessDeniedException`` / ``UnauthorizedException``), i.e. the service does
#: not honour it (revoked or rotated out from under us).
#:
#: Those ONLY. A 403 is authenticated-but-not-permitted -- an entitlement problem,
#: where "sign in again" would be wrong advice -- so it stays :data:`AUTH_OTHER`,
#: as does any other 400 (a ``ValidationException`` is a malformed request, not a
#: dead sign-in) and a refusal that ListAvailableProfiles absorbs
#: (``_list_profile_arn`` reports any non-200 as None, so that case presents as an
#: unproven candidate and is not observable here). Narrow on purpose: telling a
#: user with a working sign-in to re-authenticate is its own defect.
AUTH_REJECTED = "rejected"
#: Not an auth problem, or not provably one: no CREDIT breakdown for the account,
#: an unproven candidate, a transport error, a 403, an unparseable body.
AUTH_OTHER = "other"

# Live bearer token sources kiro-cli / the Kiro IDE maintain.
#
# The JSON SSO cache files live under ``~/.aws`` (a sensitive credential path),
# so they are NOT read directly here — they are read via
# ``hooks.safe_read_file_internal(read_id)``, which enforces ``is_sensitive_path``
# and emits a fail-closed SEL audit. The read-ids below are registered in
# ``kiro_crew.hooks._INTERNAL_READ_ALLOWLIST``.
_JSON_TOKEN_READ_IDS = (
    "kiro_usage_api.sso_token_cli",
    "kiro_usage_api.sso_token_ide",
)

# kiro-cli's OWN SQLite auth store — the store kiro-cli itself authenticates
# from, and the authoritative live-token source (it refreshes this during normal
# use; the JSON files above are not rewritten on refresh). Being kiro-cli's own
# store is what makes a token here provably the SIGNED-IN account's credential,
# which is the basis of the source-anchored path in ``fetch_usage_limits`` — the
# same trust argument as scraping kiro-cli's own ``/usage`` output. On this host
# the running ``kiro-cli acp`` processes were observed holding descriptors on
# exactly this path.
# ``~/.local/share`` is not a sensitive credential path, so this read is a direct
# read-only sqlite open. auth_kv holds a JSON blob per key.
#
# The entries are deliberately UNGUARDED by ``sys.platform``: every candidate is
# existence-checked before it is opened, so a path that cannot exist on the
# running OS is inert, and a platform-independent module constant is what lets
# tests patch the tuple without becoming host-dependent.
#
# The Windows entries are the fixed default locations, NOT resolved from
# ``%LOCALAPPDATA%`` / ``%APPDATA%``. Membership here is a trust claim
# (``from_cli_store=True``) that rests on agent file tools being unable to
# write the store, and that fence (``_SENSITIVE_HOME_DIRS``) is home-anchored
# at exactly these paths -- so an env-resolved location either equals an entry
# or falls outside the fence and must not be trusted. A redirected profile
# therefore keeps the text-scrape fallback rather than gaining a forgeable
# trusted path; the same posture as the Linux entry, which does not follow
# ``XDG_DATA_HOME`` redirection either.
#
# ``AppData/Local`` is where current kiro-cli actually writes on Windows (its
# data dir resolves to the local, non-roaming app-data directory -- the same
# resolver family that yields ``~/.local/share`` on Linux and
# ``~/Library/Application Support`` on macOS, both matching the entries
# above). ``AppData/Roaming`` is retained for layouts that used the roaming
# location; a path that does not exist on the running host is inert.
_CLI_SQLITE_DBS = sqlite_dbs(Trust.TRUSTED)

# Auth stores belonging to OTHER products (amazon-q). Readable, and often the same
# account, but NOT kiro-cli's own credential — so a token from here can only be
# used when a matching profile ARN proves the account independently. It can never
# satisfy the source-anchored path.
#
# The Windows entries mirror the kiro-cli tuple above rather than stopping at the
# POSIX layouts: the fence (``_SENSITIVE_HOME_DIRS``) and sign-in staging both
# already name ``AppData/{Local,Roaming}/amazon-q``, so omitting them here made
# an amazon-q token unreadable for usage on exactly the platform where it is
# fenced -- a store every writer treats as a secret and this reader treats as
# absent. Untrusted either way (``from_cli_store=False``), so this widens what
# can be READ for credit reporting, never what is believed.
_OTHER_SQLITE_DBS = sqlite_dbs(Trust.OTHER)
_SQLITE_TOKEN_KEYS = AUTH_TOKEN_KEYS

# SEL audit label for the SQLite live-token read. Not an allowlist entry (that
# gate is for sensitive-path reads via safe_read_file_internal); this is only
# the audit event's tool_name so the credential access is traceable.
_SQLITE_AUDIT_READ_ID = "kiro_usage_api.sqlite_token"

# Range guard: reject absurd numbers so a corrupt/hostile response can't render
# as a wild figure. An individual plan is in the thousands, but a shared credit
# pool (500 credits per seat a month) can give one user a limit, or a month's
# use, past a million. A billion credits is far above any one account, keeps
# every figure it accepts below 2**53 (so a whole figure stays exact in the
# browser), and still rejects an int32-max "unlimited" placeholder
# (2,147,483,647). The overage rate, overage charges and bonus grants share it.
_MAX_CREDITS = 1_000_000_000.0
_NO_LIMIT_PLACEHOLDER = 999_999.0  #: The service's "no personal limit" stand-in; matched exactly.
_MAX_BONUS_GRANTS = 32
_MAX_BONUS_NAME_CHARS = 100
#: Longest ``days_left`` a nested grant reports, matching the text parser's bound.
_MAX_BONUS_DAYS_LEFT = 3_650

# Cap the usage response body so an oversized or indefinitely-streamed response
# cannot exhaust memory or tie up a shared subprocess worker. The usage JSON is
# a few KB; 1 MB is comfortably above any real response.
_MAX_RESP_BYTES = 1_000_000

# Memoized account profile ARN (stable per account). Keyed by
# (token digest, expected-ARN digest) -- see _profile_cache_key -- so two probes
# with the same token but different expected ARNs never serve each other's
# answer. Populated only from a definitive ListAvailableProfiles 200 that
# yielded an ARN; transient failures, empty lists, and anchored misses are
# never cached. See _list_profile_arn.
_PROFILE_ARN_CACHE: dict[str, str | None] = {}

# Size cap for the two profile caches below. They are keyed by token digest and
# never expire, so a long-lived gateway that sees many profile switches / token
# refreshes would otherwise accumulate one entry each. See _remember_profile.
_PROFILE_CACHE_MAX = 32

# Human profile/display name for the signed-in account, captured as a side
# effect of the same ListAvailableProfiles probe that yields the ARN and keyed
# by the same token digest. Surfaced as the usage dict's ``account`` field so
# the dashboard can show WHO the plan belongs to. Populated only alongside a
# found ARN (control-flow-coupled to _PROFILE_ARN_CACHE); may be None when the
# profile carries no name.
_PROFILE_NAME_CACHE: dict[str, str | None] = {}

# One WARN per api->text degradation transition (reset on the next success) so
# a persistently-failing API path is diagnosable at the default log level
# without spamming, and the legitimate no-token case stays at DEBUG.
_API_DEGRADED_WARNED = False


class _RequestError(Exception):
    """Transport-level failure (DNS, connect, TLS, timeout) from :func:`_post`.

    This is the analog of ``requests.exceptions.RequestException``. A non-2xx
    HTTP *response* is NOT a ``_RequestError``: it is returned as a ``_Resp`` so
    the caller can branch on ``status_code`` (mirroring requests, which does not
    raise on 4xx/5xx)."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Disable HTTP redirects (security control 3).

    Returning ``None`` makes urllib raise the 3xx as an ``HTTPError`` rather
    than following it, so the bearer token is never replayed to a redirected
    host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


class _Resp:
    """Minimal response view exposing only what the call sites use
    (``status_code`` and ``json()``), so the urllib transport is a drop-in for
    the previous requests-based one and the call sites stay unchanged."""

    __slots__ = ("status_code", "_text")

    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self._text = text

    def json(self) -> dict:
        return json.loads(self._text) if self._text else {}


def _build_opener() -> urllib.request.OpenerDirector:
    """Build an opener with TLS verification ON (control 2) and redirects
    DISABLED (control 3).

    A fresh default SSL context verifies the certificate chain and hostname;
    ``_NoRedirect`` turns any 3xx into an error instead of replaying the bearer
    token to a redirected host."""
    ctx = ssl.create_default_context()  # verify_mode=CERT_REQUIRED, check_hostname=True
    return urllib.request.build_opener(
        _NoRedirect(),
        urllib.request.HTTPSHandler(context=ctx),
    )


def _note_api_outcome(ok: bool, reason: str = "") -> None:
    """Track API-path health: WARN once (with the terminal reason) when tokens
    existed but every candidate failed, reset on the next success."""
    global _API_DEGRADED_WARNED
    if ok:
        _API_DEGRADED_WARNED = False
        return
    if not _API_DEGRADED_WARNED:
        _API_DEGRADED_WARNED = True
        logger.warning(
            "Kiro usage API returned no reading (%s); "
            "overage will not be visible until the API path recovers",
            reason,
        )


#: The shared token-expiry parser (``identity_stores.parse_token_expiry``): the sign-in
#: resolver reads the same rows, so the two readers cannot parse an expiry differently.
_parse_iso = parse_token_expiry


def _expiry_if_unexpired(exp: object, now: datetime) -> datetime | None:
    """Return the parsed expiry only when it is present, parseable, and future.

    Deny-by-default, same contract as :func:`_unexpired` (which delegates here):
    a missing or unparseable expiry rejects the credential rather than treating
    it as non-expiring. The parsed value is returned rather than a bool so
    :func:`_candidate_tokens` can order candidates by it without re-parsing.
    """
    if not exp:
        return None
    parsed = _parse_iso(exp)
    if parsed is None or parsed <= now:
        return None
    return parsed


def _unexpired(exp: object, now: datetime) -> bool:
    """True only when the expiry is present, parseable, and in the future.

    Deny-by-default: a missing or unparseable expiry rejects the token rather
    than treating it as non-expiring. Both real stores always carry an expiry
    field, and the multi-candidate loop + text-scrape fallback absorb a false
    rejection gracefully — failing closed here costs nothing.
    """
    return _expiry_if_unexpired(exp, now) is not None


def _token_from_json(read_id: str, now: datetime) -> _StoreToken | None:
    """Return the live token from a sanctioned JSON SSO cache read.

    The bytes are read via ``hooks.safe_read_file_internal`` (not a direct
    ``~/.aws`` read) so the sensitive-path deny rule + SEL audit apply. The
    expiry is returned alongside the token so candidates can be ordered by
    freshness; ``None`` means no usable unexpired credential here.
    """
    raw = hooks.safe_read_file_internal(read_id)
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    tok = data.get("accessToken") or data.get("access_token")
    exp = data.get("expiresAt") or data.get("expires_at")
    if not isinstance(tok, str) or not tok:
        return None
    expiry = _expiry_if_unexpired(exp, now)
    if expiry is None:
        return None
    # IdC userId when the cache file carries it. Bounded; not a secret, not logged.
    uid_raw = data.get("userId") or data.get("user_id")
    user_id = uid_raw[:128] if isinstance(uid_raw, str) and uid_raw else None
    token_type = TOKEN_TYPE_EXTERNAL_IDP if data.get("authMethod") == "external_idp" else ""
    return _StoreToken(tok, expiry, user_id, token_type, _json_region(data))


class _StoreToken(NamedTuple):
    """One live token read from a store, with the ``TokenType`` its key implies."""

    token: str
    expiry: datetime
    user_id: str | None
    token_type: str = ""
    region: str = ""


def _region_of(blob: dict) -> str:
    """The sign-in Region a stored token names, or ``""``."""
    region = blob.get("region")
    return region if isinstance(region, str) else ""


def _arn_region(arn: object) -> str:
    """The Region a profile ARN names, or ``""`` when *arn* is not one."""
    parts = arn.split(":") if isinstance(arn, str) else []
    return parts[3] if len(parts) >= 6 and parts[2] == "codewhisperer" else ""


def _json_region(blob: dict) -> str:
    """The Region an SSO cache file ties its token to, or ``""`` when nothing does.

    Its own field, else its profile's. A Google or GitHub sign-in is commercial: that
    service has no GovCloud side.
    """
    region = _region_of(blob) or _arn_region(blob.get("profileArn"))
    if not region and blob.get("authMethod") == "social":
        region = _DEFAULT_USAGE_REGION
    return region


def _state_value(con: sqlite3.Connection, key: str) -> str | None:
    """One text value of kiro-cli's ``state`` table: ``""`` for no row, None when unreadable."""
    try:
        row = con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return ""
    return row[0] if isinstance(row[0], str) else None


def _sqlite_region(con: sqlite3.Connection, key: str, blob: dict) -> str:
    """The Region kiro-cli ties the token under *key* to, or ``""`` when nothing does.

    An organization (External IdP) token names no Region. kiro-cli keeps the profile
    selected for that sign-in beside it and picks its own hosts from that ARN, so the
    ARN's Region is the token's. An SSO-OIDC token without a Region has it in
    ``auth.idc.region``, and with neither it is a Builder ID one, which kiro-cli renews
    in us-east-1. A Google or GitHub sign-in is commercial. No kind reads another
    kind's row.
    """
    region = _region_of(blob)
    if region:
        return region
    if key == AUTH_EXTERNAL_IDP_TOKEN_KEY:
        try:
            profile = json.loads(_state_value(con, AUTH_PROFILE_STATE_KEY) or "")
        except ValueError:
            return ""
        return _arn_region(profile.get("arn")) if isinstance(profile, dict) else ""
    if ":odic:" in key:
        idc_region = _state_value(con, "auth.idc.region")
        return "" if idc_region is None else idc_region or _DEFAULT_USAGE_REGION
    return _DEFAULT_USAGE_REGION


def _token_from_sqlite(db: Path, now: datetime) -> _StoreToken | None:
    """Return the live token from a kiro-cli/amazon-q SQLite store.

    ``token_type`` is :data:`TOKEN_TYPE_EXTERNAL_IDP` when the token was read under
    kiro-cli's External IdP key, else empty.

    Opened read-only; the token value is never logged. This is the live token
    source on Linux, where the JSON cache file is not refreshed. The store is
    now classified sensitive (``is_sensitive_path``), so agent file tools cannot
    read it; this audited helper is the sole sanctioned reader. It cannot route
    through the byte-oriented ``hooks.safe_read_file_internal`` (sqlite needs to
    open the DB file), so the credential access is audited via
    ``hooks.emit_internal_read_audit`` (same SEL event + fail-closed carve-out
    as the JSON path): a successful read whose audit cannot be recorded is
    denied (returns None) rather than handing back an unaudited credential. A
    symlinked DB path is refused so the read cannot be redirected to another file.
    """
    try:
        if db.is_symlink() or not db.exists():
            return None
        con = sqlite3.connect(read_only_uri(db), uri=True)
    except (sqlite3.Error, OSError):
        # OSError covers db.exists() on a permission-denied path — the
        # fail-closed contract must hold for it too.
        hooks.emit_internal_read_audit(_SQLITE_AUDIT_READ_ID, "unreadable")
        return None
    try:
        con.execute("BEGIN")
        audited = False
        for key in _SQLITE_TOKEN_KEYS:
            try:
                row = con.execute(
                    "SELECT value FROM auth_kv WHERE key=?", (key,)
                ).fetchone()
            except sqlite3.Error:
                continue
            if not row:
                continue
            try:
                blob = json.loads(row[0])
            except (ValueError, TypeError):
                continue
            if not isinstance(blob, dict):
                continue
            tok = blob.get("access_token") or blob.get("accessToken")
            exp = blob.get("expires_at") or blob.get("expiresAt")
            if isinstance(tok, str) and tok:
                expiry = _expiry_if_unexpired(exp, now)
                if expiry is None:
                    # The credential blob WAS read even though it is expired —
                    # record that access so the audit trail covers every read
                    # of the store, not only reads that yield a usable token.
                    hooks.emit_internal_read_audit(_SQLITE_AUDIT_READ_ID, "expired")
                    audited = True
                    continue
                # Audit the live-token read; fail closed if it can't be recorded
                # (a logger line is not an SEL audit) so an unaudited credential
                # is never returned — the caller degrades to the text scrape.
                if not hooks.emit_internal_read_audit(_SQLITE_AUDIT_READ_ID, "success"):
                    return None
                # IdC userId when the blob carries it. Bounded; not a secret.
                uid_raw = blob.get("userId") or blob.get("user_id")
                user_id = uid_raw[:128] if isinstance(uid_raw, str) and uid_raw else None
                token_type = (
                    TOKEN_TYPE_EXTERNAL_IDP if key == AUTH_EXTERNAL_IDP_TOKEN_KEY else ""
                )
                region = _sqlite_region(con, key, blob)
                return _StoreToken(tok, expiry, user_id, token_type, region)
        # Audit-on-every-outcome: the DB was opened, so record the access even
        # when it yielded no usable token (missing rows / malformed blob / query
        # failure) — otherwise an opened credential store would leave no trail.
        if not audited:
            hooks.emit_internal_read_audit(_SQLITE_AUDIT_READ_ID, "no_token")
        return None
    finally:
        con.close()


class _Candidate(NamedTuple):
    """A usable bearer token plus the provenance needed to trust it.

    ``from_cli_store`` is True only for a token read from kiro-cli's OWN auth
    store (:data:`_CLI_SQLITE_DBS`). That flag is a trust claim, not a label: it
    is what lets :func:`fetch_usage_limits` accept a credential for an account
    with no profile ARN, because a token in kiro-cli's own store is the
    signed-in account's credential by construction. Tokens from the JSON SSO
    caches and from other products' stores carry False — they may well be the
    same account, but nothing here proves it, so they are usable only when a
    matching ARN proves it independently.

    ``user_id`` carries the IdC userId read from the token blob when the store
    includes it (``userId`` / ``user_id`` key). It is an opaque identifier, not
    a secret: bounded, never logged, used only to compare ownership against the
    signed-in session's userId. ``None`` means the blob carried no userId — the
    candidate is kept but ranked below one whose userId is proven to match.
    """

    token: str
    expiry: datetime
    from_cli_store: bool
    user_id: str | None = None
    # ``TokenType`` header for both control-plane calls made with this token.
    token_type: str = ""
    # The sign-in Region the store names; decides the partition the token stays in.
    region: str = ""


def _candidate_tokens() -> list[_Candidate]:
    """Return all unexpired candidates to try, kiro-cli's own store first, then
    freshest expiry (deduped).

    Path order is deliberately NOT the ranking. Every enumerated source can hold
    a valid credential at the same time, so ordering by path meant a leftover
    token from a profile the user has since signed out of was tried first and,
    being genuinely valid, was accepted — the "wrong profile" readout. Ordering
    by expiry descending puts the most recently issued credential first, because
    a token refreshed later carries a later expiry.

    This is a heuristic, not proof: sources can issue different lifetimes, so a
    long-lived stale token could still outrank a short-lived fresh one. Ordering
    only decides which proven candidate is tried first —
    ``fetch_usage_limits`` establishes ownership itself, by matching ARN or by
    provenance. Ties keep the original path precedence (``sorted`` is stable).

    Provenance ranks above expiry. Two accounts entitled to one shared IdC
    profile report the same ARN, so the ARN proof cannot tell them apart and
    the first candidate to clear it wins. A token in kiro-cli's own store is
    the signed-in account's credential by construction, so it goes first; a
    fresher leftover in an SSO cache must not outrank it. Expiry breaks ties
    within each provenance class.

    Multiple candidates are returned (not just the first) because "unexpired" is
    not the same as "accepted": an unexpired-but-rejected token must not shadow a
    working one. Expired tokens are skipped and token values are never logged.
    v1 does not refresh — kiro-cli keeps its own store fresh during normal use.
    """
    now = datetime.now(timezone.utc)
    # Deduped by token value, keeping the latest expiry seen for it and ORing the
    # provenance: the same token can appear in more than one store, and if any of
    # them is kiro-cli's own store then it is kiro-cli's credential.
    freshest: dict[str, tuple[datetime, bool, str | None, str, str]] = {}

    def _add(
        found: tuple[str, datetime, str | None] | _StoreToken | None, *, from_cli_store: bool
    ) -> None:
        if not found:
            return
        tok, exp, uid, tt, region = _StoreToken(*found)
        current = freshest.get(tok)
        if current is None:
            freshest[tok] = (exp, from_cli_store, uid, tt, region)
        else:
            cur_exp, cur_cli, cur_uid, cur_tt, cur_region = current
            # OR provenance; prefer first non-None userId and the first non-empty
            # token type (same token = same user and sign-in).
            freshest[tok] = (max(exp, cur_exp), cur_cli or from_cli_store,
                             cur_uid if cur_uid is not None else uid, cur_tt or tt,
                             cur_region or region)

    for read_id in _JSON_TOKEN_READ_IDS:
        _add(_token_from_json(read_id, now), from_cli_store=False)
    for db in _CLI_SQLITE_DBS:
        _add(_token_from_sqlite(db, now), from_cli_store=True)
    for db in _OTHER_SQLITE_DBS:
        _add(_token_from_sqlite(db, now), from_cli_store=False)
    # (from_cli_store, expiry) descending: own-store tokens first, freshest first.
    ranked = sorted(freshest.items(), key=lambda kv: (kv[1][1], kv[1][0]), reverse=True)
    return [_Candidate(tok, exp, own, uid, tt, region)
            for tok, (exp, own, uid, tt, region) in ranked]


def _anchor_user_id(candidates: list[_Candidate]) -> str | None:
    """The userId of the first kiro-cli store candidate, or ``None``.

    The one selection :func:`fetch_usage_limits` filters candidates by and
    :func:`signed_in_user_id` re-reads, so the two cannot disagree on stores
    that did not change.
    """
    for candidate in candidates:
        if candidate.from_cli_store:
            return candidate.user_id
    return None


def _load_bearer_token() -> str | None:
    """Return the first-ranked available bearer token, or None.

    Thin convenience wrapper over :func:`_candidate_tokens` (first candidate:
    kiro-cli's own store first, then freshest expiry). It discards provenance and applies NO
    ownership proof, so it must not be used to choose the credential a request is
    made with — ``fetch_usage_limits`` uses :func:`_candidate_tokens` directly so
    it can check each candidate's account (by ARN or by provenance) and fall
    through to the next source on a rejected-but-unexpired token.
    """
    candidates = _candidate_tokens()
    return candidates[0].token if candidates else None


def _region_from_arn(arn: str | None) -> str:
    """Return the CodeWhisperer region in ``arn``, or the commercial default.

    Profile ARNs are ``arn:<partition>:codewhisperer:<region>:<account>:profile/<name>``.
    A missing or malformed ARN falls back to us-east-1, and a region not in
    :data:`_USAGE_ENDPOINTS` to its partition's default (us-gov-west-1 for a
    GovCloud one), so the request still goes to a known prod host of its partition.
    """
    if not isinstance(arn, str) or not arn:
        return _DEFAULT_USAGE_REGION
    parts = arn.split(":")
    if len(parts) < 6 or parts[2] != "codewhisperer":
        return _DEFAULT_USAGE_REGION
    return kiro_cps_hosts.cps_region(parts[3])


def _usage_endpoint(arn: str | None = None) -> str:
    """Hardcoded control-plane host for ``arn``'s region (control 1)."""
    return _USAGE_ENDPOINTS[_region_from_arn(arn)]


def _post(
    token: str,
    target: str,
    payload: dict,
    *,
    endpoint: str | None = None,
    token_type: str = "",
) -> _Resp:
    """POST an AWS-JSON request to the hardcoded control-plane endpoint over urllib.

    TLS verification (control 2) and no-redirect (control 3) come from
    :func:`_build_opener`. A non-2xx HTTP *response* is returned as a ``_Resp``
    (requests parity — the caller branches on ``status_code``); only a
    transport-level failure raises :class:`_RequestError`. ``endpoint`` selects
    the regional host; omitted, it is the us-east-1 default. ``token_type`` is
    :data:`TOKEN_TYPE_EXTERNAL_IDP` for an External IdP token and goes out as the
    ``TokenType`` header; empty sends none.
    """
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": _CONTENT_TYPE,
        "X-Amz-Target": target,
        "User-Agent": _USER_AGENT,
    }
    if token_type:
        headers["TokenType"] = token_type
    req = urllib.request.Request(
        endpoint or _USAGE_ENDPOINT,
        data=body,
        method="POST",
        headers=headers,
    )
    opener = _build_opener()
    try:
        with opener.open(req, timeout=_TIMEOUT_SECS) as resp:
            text = _read_capped(resp)
            return _Resp(getattr(resp, "status", 200) or 200, text)
    except urllib.error.HTTPError as e:
        # A non-2xx HTTP response (e.g. 403 FEATURE_NOT_SUPPORTED), or a 3xx that
        # _NoRedirect refused to follow, is a response — not a transport error.
        try:
            text = _read_capped(e)
        except Exception:  # noqa: BLE001 - body is best-effort only
            text = ""
        return _Resp(e.code, text)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise _RequestError(str(e)) from e


def _read_capped(fp: object) -> str:
    """Read at most ``_MAX_RESP_BYTES`` from a response body.

    A bounded read so an oversized or indefinitely-streamed response cannot
    exhaust memory or tie up a shared subprocess worker. Returns ``""`` when the
    body exceeds the cap — which parses to an empty dict and fails closed to the
    text scrape.
    """
    data = fp.read(_MAX_RESP_BYTES + 1)  # type: ignore[attr-defined]
    if len(data) > _MAX_RESP_BYTES:
        logger.debug("Kiro usage API: response body exceeded %d bytes; discarded", _MAX_RESP_BYTES)
        return ""
    return data.decode("utf-8", "replace")


def _profile_cache_key(token: str, expected_arn: str | None) -> str:
    """Cache key for the profile caches: token digest + expected-ARN digest.

    Keyed by BOTH so two probes with the same token but different expected
    ARNs can never serve each other's answer — one memoized ARN per token
    digest is what made a wrong first selection sticky for the process
    lifetime. Never the raw token (control 5); the ARN is digested too so the
    key shape stays uniform. A falsy anchor ("" or None) means "no question
    asked" and maps to one shared key.
    """
    tok = hashlib.sha256(token.encode()).hexdigest()[:16]
    anchor = hashlib.sha256((expected_arn or "").encode()).hexdigest()[:16]
    return f"{tok}:{anchor}"


def _list_profile_arn(
    token: str,
    *,
    expected_arn: str | None = None,
    endpoint: str | None = None,
    deadline: float | None = None,
    token_type: str = "",
) -> str | None:
    """Return the profile ARN this token should use, or None.

    Enterprise/IdC accounts (KIRO POWER etc.) must pass ``profileArn`` to
    GetUsageLimits or it returns 403 FEATURE_NOT_SUPPORTED.

    ``expected_arn`` is the question being asked: when supplied, the answer
    is that ARN if it is present in THIS token's own ListAvailableProfiles
    list, else None. Presence in the token's own list is what proves the
    credential belongs to the signed-in account — position proves nothing,
    because a token entitled to several profiles returns them in an order the
    caller does not control. When no anchor is supplied (source-anchored
    mode) the first entry carrying an ARN is the answer.

    The answer is account-stable per (token, question), so a found ARN is
    memoized in ``_PROFILE_ARN_CACHE`` keyed by :func:`_profile_cache_key`
    (never the token itself) to save one control-plane round-trip per refresh. Three
    things are deliberately NOT cached: transient failures (network error,
    non-200), a 200 with no profiles, and an anchored miss (expected ARN
    absent from the list) — an empty or incomplete list can be post-login
    propagation lag on an enterprise account, so pinning the miss would
    strand that account on the text fallback until restart. All are re-probed
    on the next refresh, and each candidate token is probed for its own
    account (no cross-token reuse).
    """
    key = _profile_cache_key(token, expected_arn)
    if key in _PROFILE_ARN_CACHE:
        return _PROFILE_ARN_CACHE[key]
    # The listing is paged: follow ``nextToken`` like the sign-in listing in
    # ``auth/login/control_plane.py`` does, under the same page cap and the
    # caller's monotonic deadline, and stop on a repeated token. A failed or
    # malformed page, a loop, the cap or an expired deadline is a miss,
    # re-probed on the next refresh like any other transient failure.
    seen_tokens: set[str] = set()
    request: dict[str, object] = {}
    for _page in range(_LIST_PROFILES_MAX_PAGES):
        if deadline is not None and time.monotonic() > deadline:
            return None
        try:
            r = _post(
                token,
                _TARGET_LIST_PROFILES,
                request,
                endpoint=endpoint,
                token_type=token_type,
            )
        except _RequestError:
            return None
        if r.status_code != 200:
            return None
        try:
            body = r.json()
        except ValueError:
            return None
        if not isinstance(body, dict):
            return None
        profiles = body.get("profiles")
        if not isinstance(profiles, list):
            return None
        for p in profiles:
            if not isinstance(p, dict):
                continue
            candidate = p.get("arn") or p.get("profileArn")
            if not candidate:
                continue
            if expected_arn and candidate != expected_arn:
                # Anchored mode: only the asked-about profile is an answer.
                continue
            # Human label for the signed-in account. Bounded like the plan name
            # so a hostile/oversized value can't reach the cache/UI unbounded;
            # only a non-empty string qualifies.
            name: str | None = None
            pname = p.get("profileName") or p.get("profileDisplayName")
            if isinstance(pname, str) and pname:
                name = pname[:100]
            _remember_profile(key, candidate, name)
            return candidate
        next_token = body.get("nextToken")
        if not isinstance(next_token, str) or not next_token or next_token in seen_tokens:
            return None
        seen_tokens.add(next_token)
        request = {"nextToken": next_token}
    return None


def _remember_profile(key: str, arn: str, name: str | None) -> None:
    """Memoize a found ARN (and its co-cached display name) under a size cap.

    Entries are keyed by token digest and never expire, so each profile switch
    or token refresh adds one. The cap bounds that growth over a long-lived
    gateway; eviction is insertion-order (dicts preserve it), and both caches are
    evicted together so a name can never outlive the ARN it belongs to and be
    attributed to a different account.
    """
    if key not in _PROFILE_ARN_CACHE and len(_PROFILE_ARN_CACHE) >= _PROFILE_CACHE_MAX:
        oldest = next(iter(_PROFILE_ARN_CACHE), None)
        if oldest is not None:
            _PROFILE_ARN_CACHE.pop(oldest, None)
            _PROFILE_NAME_CACHE.pop(oldest, None)
    _PROFILE_ARN_CACHE[key] = arn
    _PROFILE_NAME_CACHE[key] = name


def _account_name(token: str, expected_arn: str | None = None) -> str | None:
    """Return the cached profile display name for ``token``, or None.

    Populated as a side effect of :func:`_list_profile_arn`; this getter never
    issues a request itself, so the ARN probe must have run first (it always
    does in ``fetch_usage_limits``), and ``expected_arn`` must be the same
    anchor that probe was asked about. Keyed by :func:`_profile_cache_key`
    (never the token itself)."""
    return _PROFILE_NAME_CACHE.get(_profile_cache_key(token, expected_arn))


def _bounded(value: object) -> float | None:
    """Coerce to a finite float within the safe range, else None."""
    try:
        f = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f < 0 or f > _MAX_CREDITS:
        return None
    return f


def _nested_bonuses(credit: dict) -> list[dict[str, object]]:
    """The active bonus grants GetUsageLimits nests under the CREDIT entry (``bonuses``).

    Each grant names itself in ``displayName``; ``bonusCode`` is a redemption code
    and is never shown. A grant whose ``status`` is present and not ``ACTIVE`` is
    over. ``days_left`` is the whole days until ``expiresAt`` (epoch seconds), as
    kiro-cli's ``/usage`` shows it, and is omitted when the time is missing or out
    of range.
    """
    grants = credit.get("bonuses")
    if not isinstance(grants, list):
        return []
    out: list[dict[str, object]] = []
    for g in grants:
        if len(out) >= _MAX_BONUS_GRANTS:
            break
        if not isinstance(g, dict):
            continue
        status = g.get("status")
        if status is not None and str(status).upper() != "ACTIVE":
            continue
        used = _bounded(g.get("currentUsageWithPrecision"))
        if used is None:
            used = _bounded(g.get("currentUsage"))
        limit = _bounded(g.get("usageLimitWithPrecision"))
        if limit is None:
            limit = _bounded(g.get("usageLimit"))
        name = g.get("displayName")
        if used is None or limit is None or limit <= 0:
            continue
        if not isinstance(name, str) or not name or not name.isprintable():
            continue
        entry: dict[str, object] = {
            "name": name[:_MAX_BONUS_NAME_CHARS],
            "used": used,
            "total": limit,
        }
        try:
            seconds_left = float(g.get("expiresAt")) - time.time()  # type: ignore[arg-type]
            days: int | None = math.floor(seconds_left / 86400)
        except (TypeError, ValueError, OverflowError):
            days = None
        if days is not None and 0 <= days <= _MAX_BONUS_DAYS_LEFT:
            entry["days_left"] = days
        entry.update(_amounts(g, contract.USED_AMOUNT_KEY, contract.LIMIT_AMOUNT_KEY))
        out.append(entry)
    return out


def _add_on_totals(b: dict) -> dict[str, float] | None:
    """An entry's ``addOnMetadata`` totals as ``{"left", "total"}``, plus money amounts when sent.

    The pack bar always reads the totals: ``addOns[]`` lists at most five packs.
    """
    meta = b.get(contract.ADD_ON_METADATA_KEY)
    if not isinstance(meta, dict):
        return None
    used = _bounded(meta.get(contract.ADD_ON_TOTAL_USED_KEY))
    total = _bounded(meta.get(contract.ADD_ON_TOTAL_LIMIT_KEY))
    if used is None or total is None or total <= 0:
        return None
    out = {"left": max(total - min(used, total), 0.0), "total": total}
    out.update(
        _amounts(
            meta, contract.ADD_ON_TOTAL_USED_AMOUNT_KEY, contract.ADD_ON_TOTAL_LIMIT_AMOUNT_KEY
        )
    )
    return out


def _add_on_credits(breakdowns: list[dict]) -> dict[str, float] | None:
    """The add-on credit packs of an answer, as one bar.

    The plan pool's own ``addOnMetadata`` totals win (:func:`_add_on_totals`); another
    entry's, the organization's pool included, are never the user's. Otherwise the packs listed under ``overageCredits`` are summed: a credit-pool
    admin's "Buy more credits" shows there, beside a seat plan's own overage packs.
    The result is ``{"left", "total"}`` over every pack with a readable used amount
    and a total above zero (the Kiro CLI drops the rest); ``None`` when there is none.

    The packs of the first entry that lists any are summed, so a pool's entry and
    the user's share listing the same packs never count them twice; the caller
    puts the plan pool first.
    """
    totals = _add_on_totals(breakdowns[0]) if breakdowns else None
    if totals is not None:
        return totals
    left = whole = 0.0
    for b in breakdowns:
        packs = b.get("overageCredits")
        if not isinstance(packs, list):
            continue
        for p in packs:
            if not isinstance(p, dict):
                continue
            used = _bounded(p.get("currentUsage"))
            total = _bounded(p.get("usageLimit"))
            if used is None or total is None or total <= 0:
                continue
            left += max(total - min(used, total), 0.0)
            whole += total
        if whole > 0:
            return {"left": left, "total": whole}
    return None


def _dimension(entry: dict) -> str:
    """An entry's ``dimensionType``: ``POOLED`` (a credit pool's own entry), ``NON_POOLED`` or ``""``."""
    return str(entry.get("dimensionType") or "").upper()


def _pooled_without_limit(pool: dict) -> bool:
    """True when ``pool`` is a shared credit pool's user with no personal limit.

    The service marks that user's own share with the no-limit placeholder as the
    limit, and Kiro's own docs name the placeholder this way; a share tagged
    ``NON_POOLED`` with no limit at all says the same. The Kiro CLI shows such a
    user's used amount with no bar. Any other limit-less answer keeps
    :func:`_plan_without_limit`'s strict reading.
    """
    limits = [_no_limit_value(pool.get(key)) for key in ("usageLimitWithPrecision", "usageLimit")]
    if None in limits:
        # A value present but unreadable (``"-1"``, ``"abc"``) is a limit this
        # module cannot rule out, so it is never read as "no personal limit".
        return False
    if _NO_LIMIT_PLACEHOLDER in limits:
        return True
    return _dimension(pool) == "NON_POOLED"


def _no_limit_value(raw: object) -> float | None:
    """``0.0`` for a missing, null or zero limit, the placeholder for the placeholder, else ``None``."""
    if raw is None:
        return 0.0
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return None
    if value == 0:
        return 0.0
    if value == _NO_LIMIT_PLACEHOLDER:
        return _NO_LIMIT_PLACEHOLDER
    return None


def _plan_pool(breakdowns: list[dict]) -> dict | None:
    """The breakdown entry read as the plan: the user's own ``CREDIT`` entry.

    An answer for a shared credit pool's user can list the pool's own entry
    (``dimensionType: POOLED``) beside the user's share (``NON_POOLED``), in any
    order. The share is the plan, and the pool's entry is never read as the
    user's. Otherwise the first ``CREDIT``-typed entry is.

    Legacy/untyped responses omit resourceType, so with no ``CREDIT`` entry the
    first untyped one is accepted, but never a typed non-CREDIT entry (e.g. a
    TOKEN quota), which would display an unrelated number as the credit total.
    """
    credit = [b for b in breakdowns if b.get("resourceType") == "CREDIT" and _dimension(b) != "POOLED"]
    for b in credit:
        if _dimension(b) == "NON_POOLED":
            return b
    if credit:
        return credit[0]
    for b in breakdowns:
        if not b.get("resourceType") and _dimension(b) != "POOLED":
            return b
    return None


def _pool_used(pool: dict) -> float | None:
    """A pool's used amount: the precision field when it is a valid number, else the legacy one."""
    used = _bounded(pool.get("currentUsageWithPrecision"))
    return used if used is not None else _bounded(pool.get("currentUsage"))


def _pool_limit(pool: dict) -> float | None:
    """A pool's limit: the precision field when it is a real limit, else the legacy one.

    A precision value that is missing, unreadable, zero or below, or the no-limit
    placeholder falls back to ``usageLimit``, so a zero precision field never hides
    a legacy limit the service still sends.
    """
    limit = _bounded(pool.get("usageLimitWithPrecision"))
    if limit is None or limit <= 0 or limit == _NO_LIMIT_PLACEHOLDER:
        legacy = _bounded(pool.get("usageLimit"))
        if legacy is not None:
            return legacy
    return limit


def _limit_absent(node: object, depth: int = 0) -> bool:
    """True when no ``usageLimit*`` value inside ``node`` is a limit.

    Every such key down to a bounded depth (a pool, a grant nested in it, a trial
    block) must be null, exactly zero or the no-limit placeholder. Strict on purpose: any
    other value, readable or not, is a limit this module cannot rule out, as is a deeper shape.
    """
    if depth > 6:
        return False
    if isinstance(node, list):
        return all(_limit_absent(item, depth + 1) for item in node)
    if not isinstance(node, dict):
        return True
    for key, value in node.items():
        if key.startswith("usageLimit") and value is not None:
            try:
                if float(value) not in (0, _NO_LIMIT_PLACEHOLDER):
                    return False
            except (TypeError, ValueError, OverflowError):
                return False
        if not _limit_absent(value, depth + 1):
            return False
    return True


def _breakdowns_of(data: object) -> list[dict]:
    """An answer's ``usageBreakdownList`` entries that are objects, ``[]`` for none."""
    rows = data.get("usageBreakdownList") if isinstance(data, dict) else None
    return [b for b in rows if isinstance(b, dict)] if isinstance(rows, list) else []


def _plan_pool_of(data: object) -> dict | None:
    """The plan pool :func:`_map_response` picks from an answer, ``None`` when there is none."""
    return _plan_pool(_breakdowns_of(data))


def _amounts(item: dict, used_key: str, limit_key: str) -> dict[str, float]:
    """``used_amount`` and ``limit_amount``, money in the pool's currency, when *item* has both.

    The service owns the credit-to-money rate, so an amount is never computed here:
    an item without both fields stays in credits.
    """
    used, limit = _bounded(item.get(used_key)), _bounded(item.get(limit_key))
    if used is None or limit is None or limit <= 0:
        return {}
    return {"used_amount": used, "limit_amount": limit}


def _used_plan_pool(data: object) -> dict | None:
    """The plan pool :func:`_map_response` picks, when it carries a used amount."""
    rows = data.get("usageBreakdownList") if isinstance(data, dict) else None
    pool = _plan_pool([b for b in rows if isinstance(b, dict)]) if isinstance(rows, list) else None
    return pool if pool and _pool_used(pool) is not None else None


def _plan_without_limit(data: object) -> bool:
    """True when the service reports a used amount and no credit limit at all.

    The plan pool is the one :func:`_map_response` picks and must carry a used
    amount, and the whole answer must be :func:`_limit_absent`: a limit anywhere in
    it (a second pool, a bonus or trial grant, expired or not, another quota) keeps
    the generic no-reading message rather than claim there is none.
    """
    return _used_plan_pool(data) is not None and _limit_absent(data)


def _plan_is_placeholder(data: object) -> bool:
    """True when the used plan pool's limit fields hold the placeholder, beside nothing or zero."""
    pool = _used_plan_pool(data) or {}
    limits = {_bounded(pool.get("usageLimitWithPrecision")), _bounded(pool.get("usageLimit"))}
    return _NO_LIMIT_PLACEHOLDER in limits and limits <= {None, 0.0, _NO_LIMIT_PLACEHOLDER}


def _map_response(data: dict) -> dict | None:
    """Translate a GetUsageLimits response into KiroCrew's canonical usage dict.

    Canonical shape (shared with the text-scrape fallback so consumers never
    branch on source):
      credits_used     total consumed this cycle (currentUsage)
      credits_plan     plan limit (usageLimit)
      credits_overage  overage above plan (currentOverages, else max(0, used-plan))
      credits_covered  in-plan portion = min(used, plan)
      percentage       used / plan * 100 (source-authoritative; may exceed 100)
      cost_usd         overage charges
      overage_rate     per-credit overage rate
      plan, resets     display strings
      source           "api"
      add_on_credits   purchased packs summed (:func:`_add_on_credits`), when there are any

    A shared credit pool's user with no personal limit (:func:`_pooled_without_limit`)
    gets ``credits_used`` and ``credits_no_limit: True`` instead of the plan fields.

    Returns None when no usable CREDIT breakdown with a finite used+limit exists.
    """
    if not isinstance(data, dict):
        return None
    breakdowns = data.get("usageBreakdownList")
    if not isinstance(breakdowns, list):
        breakdowns = []
    # Drop any non-dict entries so a malformed shape (e.g. [null]) can't raise
    # AttributeError and strand the caller on {"available": False} instead of
    # the text fallback.
    breakdowns = [b for b in breakdowns if isinstance(b, dict)]
    credit = _plan_pool(breakdowns)
    if not credit:
        return None

    # Ambiguity probe (observation only — selection above is unchanged). The
    # plan-pool picker takes the FIRST entry that is exactly resourceType
    # "CREDIT", so a second CREDIT-typed pool (e.g. a promotional/welcome grant
    # typed literally "CREDIT" rather than a bonus marker) can win the plan slot
    # by list order and displace the real plan pool — a latent, unobserved case
    # with no captured payload. When more than one entry satisfies the plan-pool
    # test we record the SHAPE so a maintainer can choose a remedy (fail-closed
    # vs deterministic pick) against real evidence. Log resource types, counts
    # and per-pool booleans only, never balances or identifiers
    # (billing-adjacent). Additive: nothing about which pool wins changes.
    # Only rows that could have won the pick compete: a pool's own POOLED entry
    # never can, and a NON_POOLED share outranks every untagged row.
    _credit_typed = [b for b in breakdowns if b.get("resourceType") == "CREDIT" and _dimension(b) != "POOLED"]
    if _dimension(credit) == "NON_POOLED":
        _credit_typed = [b for b in _credit_typed if _dimension(b) == "NON_POOLED"]
    if len(_credit_typed) > 1:
        logger.warning(
            "Kiro usage API: %d CREDIT-typed pools in usageBreakdownList "
            "(resource types %s); plan pool selected by list order at index %d "
            "— a second CREDIT-typed pool may be displacing the real plan pool "
            "(per CREDIT pool: no limit %s, used amount %s)",
            len(_credit_typed),
            [str(b.get("resourceType")) for b in breakdowns],
            breakdowns.index(credit),
            [_limit_absent(b) for b in _credit_typed],
            [_pool_used(b) is not None for b in _credit_typed],
        )

    # Prefer the *-WithPrecision fields only when they are valid numbers; a
    # present-but-null/malformed precision value must fall back to the legacy
    # currentUsage/usageLimit rather than reject an otherwise-valid response.
    used = _pool_used(credit)
    plan = _pool_limit(credit)
    result: dict[str, object]
    if used is None or plan is None or plan <= 0 or plan == _NO_LIMIT_PLACEHOLDER:
        # A shared credit pool's user with no personal limit: the used amount is
        # the reading, with no plan, balance or share (``credits_no_limit``).
        if used is None or not _pooled_without_limit(credit):
            return None
        result = {"credits_used": used, "credits_no_limit": True, "source": "api"}
    else:
        overage = _bounded(credit.get("currentOverages"))
        if overage is None:
            overage = max(0.0, used - plan)

        result = {
            "credits_used": used,
            "credits_plan": plan,
            "credits_overage": overage,
            "credits_covered": min(used, plan),
            "percentage": round(used / plan * 100, 1),
            "source": "api",
        }

        rate = _bounded(credit.get("overageRate"))
        if rate is not None:
            result["overage_rate"] = rate
        cost = _bounded(credit.get("overageCharges"))
        if cost is not None:
            result["cost_usd"] = cost

    result.update(plan_fields(data))
    result.update(_balance_fields(breakdowns, credit))
    return result


def _balance_fields(breakdowns: list[dict], credit: dict) -> dict[str, object]:
    """The balances beside the plan pool's monthly numbers, read the same with or without them.

    Bonus grants, the add-on packs, the organization's shared pool and the currency
    of any money amount. A reading of usage windows carries these too
    (``kiro_usage_fields.with_windows``), so a plan with no usable monthly limit
    still shows its balances. *credit* is the plan pool :func:`_plan_pool` picked.
    """
    result: dict[str, object] = {}
    # Best-effort bonus / free-trial pools. GetUsageLimits can carry additional
    # breakdown entries (promotional / welcome or free-trial pools) that are spent
    # BEFORE the plan; kiro-cli's text output shows the same thing as a "Bonus
    # Credits" section. The exact resourceType label is not documented, so match
    # conservatively on known bonus-like markers and never treat the primary
    # CREDIT entry or an unrelated quota (e.g. TOKEN) as bonus. Emitted only when
    # a finite used+limit pair exists, mirroring the text-scrape fields so the
    # dashboard never branches on source. Retain every bounded grant; the legacy
    # scalar fields mirror the first one for older clients.
    _bonus_markers = ("FREE_TRIAL", "FREETRIAL", "TRIAL", "BONUS", "PROMO", "GIFT", "WELCOME")
    bonus_credits: list[dict[str, object]] = _nested_bonuses(credit)
    for b in breakdowns:
        if len(bonus_credits) >= _MAX_BONUS_GRANTS:
            break
        if b is credit:
            continue
        rtype = str(b.get("resourceType") or "").upper()
        if not any(mk in rtype for mk in _bonus_markers):
            continue
        b_used = _bounded(b.get("currentUsageWithPrecision"))
        if b_used is None:
            b_used = _bounded(b.get("currentUsage"))
        b_limit = _bounded(b.get("usageLimitWithPrecision"))
        if b_limit is None:
            b_limit = _bounded(b.get("usageLimit"))
        if b_used is None or b_limit is None or b_limit <= 0:
            continue
        label = b.get("title") or b.get("displayName") or rtype.replace("_", " ").title()
        if not isinstance(label, str) or not label or not label.isprintable():
            continue
        bonus_credits.append(
            {
                "name": label[:_MAX_BONUS_NAME_CHARS],
                "used": b_used,
                "total": b_limit,
            }
        )
        if len(bonus_credits) >= _MAX_BONUS_GRANTS:
            break
    if bonus_credits:
        result["bonus_credits"] = bonus_credits
        first = bonus_credits[0]
        result["bonus_used"] = first["used"]
        result["bonus_limit"] = first["total"]
        result["bonus_label"] = first["name"]

    # A typed non-CREDIT quota (e.g. TOKEN) never lends its packs to the credit reading.
    others = (b for b in breakdowns if b is not credit and b.get("resourceType") in (None, "", "CREDIT"))
    packs = _add_on_credits([credit, *others])
    if packs:
        result["add_on_credits"] = packs

    pool = _organization_pool(breakdowns, credit)
    if pool:
        result["credit_pool"] = pool

    currency = credit.get(contract.CURRENCY_KEY)
    amounts: list[dict[str, Any]] = [*bonus_credits, packs or {}]
    if (
        isinstance(currency, str)
        and len(currency) == 3
        and currency.isascii()
        and currency.isalpha()
    ):
        if any("used_amount" in item for item in amounts):
            result["currency"] = currency.upper()
    else:
        # No currency to show money in: the amounts stay credits only.
        for item in amounts:
            item.pop("used_amount", None)
            item.pop("limit_amount", None)

    return result


def _organization_pool(breakdowns: list[dict], credit: dict) -> dict[str, float] | None:
    """The shared credit pool's own entry (``dimensionType: POOLED``) beside the user's reading.

    It is shown as the organization's pool, never as the user's: ``used`` is the
    whole pool's use this cycle and ``total`` its limit, when the service sends a
    real one. The first ``POOLED`` CREDIT (or untyped) entry with a readable used amount wins.
    """
    for b in breakdowns:
        if b is credit or b.get("resourceType") not in (None, "", "CREDIT") or _dimension(b) != "POOLED":
            continue
        used = _pool_used(b)
        if used is None:
            continue
        out: dict[str, float] = {"used": used}
        total = _pool_limit(b)
        if total is not None and 0 < total != _NO_LIMIT_PLACEHOLDER:
            out["total"] = total
        return out
    return None


#: Longest e-mail published, matching ``parse_whoami_output``'s bound.
_MAX_EMAIL_CHARS = 254

#: The ``_Attempt.reason`` of a request the service refused as malformed. A read
#: that asked for the e-mail retries once without ``isEmailRequired`` on exactly
#: this answer, unless the 400 refused the credential (see
#: :func:`_email_flag_refused`).
_EMAIL_REJECTED_REASON = "HTTP 400"


def _is_auth_refusal(r: _Resp) -> bool:
    """True when a non-200 answer refuses the bearer token itself.

    A 401, or a 400 whose ``__type`` (bare, or after its ``#`` namespace) is in
    :data:`_AUTH_REFUSAL_400_TYPES`. A 403, any other 400 and an unreadable
    body are not: see :data:`AUTH_REJECTED`.
    """
    if r.status_code == 401:
        return True
    if r.status_code != 400:
        return False
    try:
        body = r.json()
    except ValueError:
        return False
    kind = body.get("__type") if isinstance(body, dict) else None
    return isinstance(kind, str) and kind.rsplit("#", 1)[-1] in _AUTH_REFUSAL_400_TYPES


def _user_email(data: object) -> str:
    """``userInfo.email`` from a GetUsageLimits body asked with ``isEmailRequired``.

    The body is untrusted: only a printable string with an ``@`` and within
    :data:`_MAX_EMAIL_CHARS` is accepted, else ``""`` (the modal then shows the
    profile name, as before).
    """
    info = data.get("userInfo") if isinstance(data, dict) else None
    email = info.get("email") if isinstance(info, dict) else None
    if (
        isinstance(email, str)
        and "@" in email
        and len(email) <= _MAX_EMAIL_CHARS
        and email.isprintable()
        and not any(ch.isspace() for ch in email)
    ):
        return email
    return ""


class UsageResult(NamedTuple):
    """A usage read plus WHY it came back empty, when it did.

    ``usage`` keeps the historical meaning exactly: the canonical usage dict on
    success, ``None`` on any failure. ``auth_state`` is the added signal, and it
    carries no credential material -- it is one of the four ``AUTH_*`` constants
    and nothing else, so a token value can never ride out of this module on it
    (control 4).

    The two travel together in ONE return value rather than the module offering a
    second dict-only entry point, because a second entry point nothing calls is
    dead API, and every test patches this function by name: widening the return
    type makes a stale patch fail loudly, where a second name beside it lets such a
    patch keep intercepting a function the caller does not call and pass vacuously
    while the real credential stores are read.

    ``user_id`` is the IdC userId of the token in kiro-cli's own store that this
    read anchored on (see :func:`fetch_usage_limits`), whether or not the read
    succeeded; ``None`` when no such token was found or its blob carried none.
    It names the signed-in user, not a credential, and lets the dashboard tell
    two users of one Identity Center org apart when email and portal URL match.
    """

    usage: dict | None
    auth_state: str
    user_id: str | None = None
    #: The service answered with a used amount and no credit limit anywhere
    #: (:func:`_plan_without_limit`), so there is no balance to read.
    plan_without_limit: bool = False
    no_limit_placeholder: bool = False  #: The plan's limit is the no-limit placeholder.


class _Attempt(NamedTuple):
    """One GetUsageLimits call with one credential.

    ``result`` is set when the call is final for every credential: a mapped
    reading, or a 200 whose body has no usable CREDIT breakdown (another token
    would get the same body). Otherwise it is ``None`` and ``reason`` /
    ``unauthorized`` say why this credential failed, so a caller holding more
    candidates moves on.
    """

    result: UsageResult | None
    reason: str = ""
    unauthorized: bool = False


def _email_flag_refused(attempt: _Attempt) -> bool:
    """True when a failed read may be the service refusing ``isEmailRequired``.

    A plain 400, never one that refused the credential: asking again without the
    flag would only send the same dead token a second time.
    """
    return (
        attempt.result is None
        and attempt.reason == _EMAIL_REJECTED_REASON
        and not attempt.unauthorized
    )


def _get_usage(
    token: str,
    arn: str | None,
    *,
    name_anchor: str | None,
    endpoint: str,
    want_email: bool = False,
    token_type: str = "",
) -> _Attempt:
    """THE GetUsageLimits request and response mapping, for one credential.

    Shared by :func:`fetch_usage_limits` (each discovered candidate) and
    :func:`fetch_usage_limits_with_credential` (Crew's vault token), so the
    payload, the ``AUTH_REJECTED`` rule and the CREDIT mapping have one
    copy. ``arn`` goes in the payload, or :data:`_BUILDER_ID_PROFILE_ARN` when
    it is None; ``name_anchor`` is the anchor the
    ListAvailableProfiles probe was asked about, which keys the display-name
    cache. ``want_email`` asks the API for the account's e-mail
    (``isEmailRequired``, as kiro-cli does) and maps ``userInfo.email`` onto
    ``email``; only the vault path sets it, because there the credential is the
    signed-in account's by construction and nothing else can name its address.
    ``token_type`` is passed to :func:`_post` as the credential's ``TokenType``.
    Raises nothing it does not raise today: callers wrap it.
    """
    # The fixed Builder ID profile goes in the request only. ``_profile_arn``
    # below stays ``arn``, so an account with no profile is still reported as
    # having none.
    payload: dict[str, object] = {
        "origin": "AI_EDITOR",
        "profileArn": arn or _BUILDER_ID_PROFILE_ARN,
    }
    if token_type == TOKEN_TYPE_API_KEY:
        # The service finds a key's own profile: kiro-cli names none, under its own origin.
        payload = {"origin": "KIRO_CLI"}
    if want_email:
        payload["isEmailRequired"] = True
    try:
        r = _post(token, _TARGET_GET_USAGE, payload, endpoint=endpoint, token_type=token_type)
    except _RequestError as e:
        reason = f"request failed: {type(e).__name__}"
        logger.debug("Kiro usage API %s", reason)
        return _Attempt(None, reason)
    if r.status_code != 200:
        # Do not log the token, only the status. See AUTH_REJECTED for why a
        # 403 or a ValidationException 400 must not be read as an auth refusal.
        reason = f"HTTP {r.status_code}"
        logger.debug("Kiro usage API returned %s", reason)
        return _Attempt(None, reason, unauthorized=_is_auth_refusal(r))
    try:
        body = r.json()
    except ValueError:
        logger.debug("Kiro usage API returned a non-JSON body")
        return _Attempt(None, "non-JSON body")
    pool = _plan_pool_of(body)
    balances = _balance_fields(_breakdowns_of(body), pool) if pool is not None else {}
    mapped = with_windows(_map_response(body), body, pool, balances)
    if mapped is None:
        # A shape problem, not an auth one: another token would return the same
        # body, so the caller stops here.
        without_limit, placeholder = _plan_without_limit(body), _plan_is_placeholder(body)
        _note_api_outcome(
            False,
            "no usable CREDIT breakdown in response"
            + ("; credits used and no credit limit" if without_limit else ""),
        )
        return _Attempt(UsageResult(None, AUTH_OTHER, None, without_limit, placeholder))
    # WHO the plan belongs to: the profile display name the ARN probe cached.
    # Absent for individual Builder ID accounts, which have no profile, and for
    # a key, which is never probed (so no digest of it is made for the lookup).
    account = None if token_type == TOKEN_TYPE_API_KEY else _account_name(token, name_anchor)
    if account:
        mapped["account"] = account
    if want_email:
        email = _user_email(body)
        if email:
            mapped["email"] = email
    if token_type != TOKEN_TYPE_API_KEY:
        # The id the account panel offers to copy. A key has no signed-in user.
        mapped.update(user_id_field(body))
    # Coupling metadata for the caller's identity check (private -- stripped
    # before the payload is cached or served). None for individual accounts.
    mapped["_profile_arn"] = arn
    _note_api_outcome(True)
    return _Attempt(UsageResult(mapped, AUTH_OK))


def fetch_usage_limits(expected_arn: str | None) -> UsageResult:
    """Fetch real credit usage via the direct control-plane API. Synchronous (uses urllib).

    A candidate credential is used only when its ownership by the signed-in
    account is PROVEN. There are two proofs, and ``expected_arn`` selects which:

    * **ARN-anchored** (``expected_arn`` is a non-empty ARN — the one
      ``kiro-cli whoami`` reports for itself): a candidate qualifies when its own
      ListAvailableProfiles ARN is present and equal. This admits a credential
      from any readable source, including an IDE cache, because the ARN match is
      the proof.
    * **Source-anchored** (``expected_arn`` is ``None`` — the account has no
      profile ARN, or whoami could not be resolved): a candidate qualifies only if
      it came from kiro-cli's OWN auth store (``from_cli_store``). A token there is
      the signed-in account's credential by construction — the identical trust
      argument that makes scraping kiro-cli's own ``/usage`` output safe. Whatever
      ARN that credential reports is then used for the request payload, so an
      enterprise account on a kiro-cli that prints no ``Profile:`` block still gets
      its real overage figure instead of the lossier scrape.

    ``None`` is therefore NOT an unverified mode: it swaps ARN proof for
    provenance proof. What it will never do is accept a credential from the JSON
    SSO caches or another product's store, which is what let one Builder ID
    account's leftover token be served as a different Builder ID account's balance.

    Returns the canonical usage dict on success, or None on ANY failure (no
    token, no candidate proven, unparseable body, no CREDIT breakdown). The caller
    treats None as "fall back to the text scrape". This function never raises and
    never logs the token (controls 4 & 5).

    The ``auth_state`` alongside it says whether that None was AUTH-CLASS -- see
    :data:`AUTH_NO_CREDENTIAL` and :data:`AUTH_REJECTED` -- so the caller can tell
    the user to sign in again instead of reporting the account has no credit plan.
    It is classified from the
    enumeration this function already performs: no store is read a second time,
    no new credential source is consulted, and nothing about who may read or
    refresh a token changes.

    Call from async code via ``asyncio.get_running_loop().run_in_executor(...)``
    so the blocking HTTP call does not stall the event loop.
    """
    try:
        candidates = _candidate_tokens()
    except Exception:
        # Token acquisition must fail closed to the text scrape, never raise —
        # an escaping error would make the caller cache {"available": False}
        # and skip the fallback entirely.
        #
        # NOT auth-class: the enumeration did not finish, so "there is no live
        # credential" was never established and must not be claimed.
        logger.debug("Kiro usage API: token acquisition failed", exc_info=True)
        return UsageResult(None, AUTH_OTHER)
    if not candidates:
        # Nothing unexpired to try. Routed through _note_api_outcome so the
        # once-per-process WARN covers this branch: a debug line alone leaves an
        # install stuck on this state with no log an operator would ever see.
        _note_api_outcome(False, "no live bearer token available")
        logger.debug("Kiro usage API: no live bearer token available")
        return UsageResult(None, AUTH_NO_CREDENTIAL)
    # Apply IdC userId ownership filter when the signed-in user's userId is
    # available from kiro-cli's own store. This is the third proof of ownership,
    # beyond ARN-anchored and source-anchored: two accounts on the same IdC org
    # can share a profile ARN, so the ARN proof cannot tell them apart. Comparing
    # userId is the discriminating step.
    #
    # active_user_id comes from kiro-cli's own store token — it is the signed-in
    # account's credential by construction, so its userId is the reference. When
    # the blob carries no userId, active_user_id is None and no filtering is
    # applied (today's behaviour is preserved rather than failing open).
    # Anchor userId on the FIRST kiro-cli store candidate — never skip one
    # whose blob carried no userId. The first from_cli_store token is the
    # signed-in account's credential by construction (provenance + expiry
    # ordering in _candidate_tokens). Skipping it to find a later store entry
    # with a userId would anchor on the wrong identity.
    active_user_id = _anchor_user_id(candidates)  # None means blob had no userId
    if active_user_id is not None:
        # Drop candidates whose userId is known and differs from the signed-in user.
        candidates = [c for c in candidates
                      if c.user_id is None or c.user_id == active_user_id]
    reason = "unknown"
    # Set when GetUsageLimits itself refuses some candidate's credential
    # (``_is_auth_refusal``). Tracked
    # separately from ``reason`` (which is prose for the log) because it is the
    # one non-empty outcome that licenses a "sign in again" message.
    saw_unauthorized = False
    deadline = time.monotonic() + _TOTAL_DEADLINE_SECS
    for candidate in candidates:
        token = candidate.token
        token_type = candidate.token_type
        if time.monotonic() > deadline:
            # Bound total time so a host with several stale tokens can't stall
            # the pill for minutes; degrade to the text scrape instead.
            reason = f"aggregate deadline {_TOTAL_DEADLINE_SECS}s exceeded"
            logger.debug("Kiro usage API: %s; falling back to text scrape", reason)
            break
        # A token never leaves its partition, so one that nothing ties to a Region
        # is not sent at all.
        # Resolved once per token from the whoami ARN so ListAvailableProfiles and
        # GetUsageLimits hit the same regional host (control 1: still a file literal).
        if not candidate.region:
            reason = "a credential names no AWS partition"
            logger.debug("Kiro usage API: skipping one: %s", reason)
            continue
        endpoint = _usage_endpoint(expected_arn)
        govcloud = kiro_cps_hosts.is_govcloud(candidate.region)
        # With no whoami ARN, an organization token's Region is its own profile's, so
        # it names the host. An Identity Center Region need not be the profile's.
        if not expected_arn and (govcloud or token_type == TOKEN_TYPE_EXTERNAL_IDP):
            endpoint = _USAGE_ENDPOINTS[kiro_cps_hosts.cps_region(candidate.region)]
        elif govcloud != kiro_cps_hosts.is_govcloud(_region_from_arn(expected_arn)):
            reason = "a credential belongs to another AWS partition"
            logger.debug("Kiro usage API: skipping one: %s", reason)
            continue
        try:
            if not expected_arn and not candidate.from_cli_store:
                # Source-anchored mode with nothing to prove this credential's
                # account. Skip WITHOUT probing or spending it: this is the exact
                # candidate class that produced the wrong-account readout.
                reason = "no credential from kiro-cli's own store"
                logger.debug(
                    "Kiro usage API: skipping a credential that is not from "
                    "kiro-cli's own auth store"
                )
                continue
            arn = _list_profile_arn(
                token,
                expected_arn=expected_arn,
                endpoint=endpoint,
                deadline=deadline,
                token_type=token_type,
            )
            if expected_arn and (not arn or arn != expected_arn):
                # ARN-anchored mode: the expected profile is genuinely absent
                # from this token's own profile list (or the probe failed), so
                # nothing proves the credential belongs to the signed-in
                # account. Skip WITHOUT calling GetUsageLimits. The probe was
                # asked about ``expected_arn`` and answers with that ARN or
                # None; a null answer is rejected rather than compared, because
                # None carries no identity — it is what a transient profile
                # lookup returns AND what every profile-less account returns,
                # so comparing it would match one account's leftover credential
                # against a different one.
                #
                # ARNs are not secret, but they identify an account, so only the
                # outcome is logged.
                reason = "no candidate credential proved it belongs to the signed-in profile"
                logger.debug(
                    "Kiro usage API: skipping a credential whose profile is absent or "
                    "does not match the signed-in account"
                )
                continue
            # These numbers provably belong to the account kiro-cli is signed in
            # as: no candidate with a different ARN could have reached this
            # point. The ARN still rides back (see _get_usage) because matching
            # on ``None`` -- two Builder ID accounts both present none -- is
            # consistent but not proof; ``_identity_matches_account`` decides
            # whether an email may sit next to an overage figure, and on the
            # ARN-less path the billed e-mail below is what proves it.
            #
            # Ask for the billed account's e-mail ONLY on the ARN-less path
            # (``expected_arn is None``). That is the account whose credential
            # just answered GetUsageLimits -- the billing account itself -- so
            # ``_fetch_usage_bg`` can attach a whoami e-mail only when it equals
            # this one, tying the displayed identity to the credential that
            # supplied the numbers rather than to a whoami that merely stayed
            # unchanged. The ARN path is unchanged: its ARN match is already the
            # proof, so it does not ask and this is byte-for-byte as before.
            want_email = expected_arn is None
            attempt = _get_usage(
                token,
                arn,
                name_anchor=expected_arn,
                endpoint=endpoint,
                want_email=want_email,
                token_type=token_type,
            )
            if want_email and _email_flag_refused(attempt):
                # The e-mail is an extra, never a condition of the reading: a 400
                # may be the service refusing ``isEmailRequired`` for this kind
                # of sign-in, so ask once more without it before giving up -- the
                # same fallback the vault path takes. A reading with no billed
                # e-mail then simply attaches no whoami e-mail downstream.
                attempt = _get_usage(
                    token, arn, name_anchor=expected_arn, endpoint=endpoint, token_type=token_type
                )
            if attempt.result is not None:
                return attempt.result._replace(user_id=active_user_id)
            reason = attempt.reason
            saw_unauthorized = saw_unauthorized or attempt.unauthorized
            continue  # try the next candidate token
        except Exception:  # noqa: BLE001 — never let an unexpected shape escape
            # Any unforeseen parsing/attribute error for one token must not
            # propagate: it would make _fetch_usage_bg cache {"available": False}
            # and skip the text-scrape fallback. Move on to the next candidate.
            reason = "unexpected error"
            logger.debug("Kiro usage API: unexpected error for a token candidate", exc_info=True)
            continue
    _note_api_outcome(False, f"all {len(candidates)} candidate credential(s) failed; last: {reason}")
    return UsageResult(None, AUTH_REJECTED if saw_unauthorized else AUTH_OTHER, active_user_id)


def signed_in_user_id() -> str | None:
    """The IdC userId :func:`fetch_usage_limits` would anchor on now. Synchronous; never raises.

    The same selection as :attr:`UsageResult.user_id`: the first candidate from
    kiro-cli's own store in :func:`_candidate_tokens`, with the userId that
    function merges onto it. Read again so a caller can tell whether the
    signed-in user changed since the usage read; with the stores unchanged the
    two always agree. Only the userId leaves this function; ``None`` when there
    is no such candidate or it carries no userId.
    """
    try:
        candidates = _candidate_tokens()
    except Exception:  # noqa: BLE001 - an unreadable store is an unknown user, not a crash
        logger.debug("Kiro usage API: signed-in userId read failed", exc_info=True)
        return None
    return _anchor_user_id(candidates)


def fetch_usage_limits_with_credential(
    token: str, profile_arn: str | None, *, token_type: str = ""
) -> UsageResult:
    """Fetch credit usage with ONE caller-supplied credential. Synchronous (urllib).

    The path for Kiro Crew's own sign-in vault, which needs no kiro-cli: the
    caller resolves (and refreshes) the vault's access token and hands it here
    with the profile ARN stored beside it. No credential store is enumerated, so
    the ownership proofs :func:`fetch_usage_limits` applies to DISCOVERED
    candidates do not arise -- a vault token is the signed-in Crew account's
    credential by construction, the same provenance argument that admits a token
    from kiro-cli's own store.

    The stored ARN is used as-is. Without one (Builder ID, social) the
    ListAvailableProfiles probe's first ARN is used when the token lists any,
    which an enterprise identity stored without its ARN needs to avoid a 403;
    a token that lists none reads with the fixed Builder ID profile.

    ``token_type`` is :data:`TOKEN_TYPE_EXTERNAL_IDP` for an External IdP
    sign-in and rides both control-plane calls; empty for every other sign-in.

    Same contract as :func:`fetch_usage_limits`: never raises, never logs the
    token, and the request/mapping is the one :func:`_get_usage` body.
    """
    if not token:
        return UsageResult(None, AUTH_NO_CREDENTIAL)
    endpoint = _usage_endpoint(profile_arn)
    deadline = time.monotonic() + _TOTAL_DEADLINE_SECS
    try:
        arn = profile_arn or _list_profile_arn(
            token, endpoint=endpoint, deadline=deadline, token_type=token_type
        )
        if profile_arn:
            # Fills the display-name cache only; the stored ARN is the answer.
            _list_profile_arn(
                token,
                expected_arn=profile_arn,
                endpoint=endpoint,
                deadline=deadline,
                token_type=token_type,
            )
        elif arn:
            # A discovered ARN names its own region; send the read there.
            endpoint = _usage_endpoint(arn)
        attempt = _get_usage(
            token,
            arn,
            name_anchor=profile_arn,
            endpoint=endpoint,
            want_email=True,
            token_type=token_type,
        )
        if _email_flag_refused(attempt):
            # The e-mail is an extra, never a condition of the reading: a 400
            # may be the service refusing ``isEmailRequired`` for this kind of
            # sign-in, so ask once more without it before giving up.
            attempt = _get_usage(
                token, arn, name_anchor=profile_arn, endpoint=endpoint, token_type=token_type
            )
    except Exception:  # noqa: BLE001 - never let an unexpected shape escape
        logger.debug("Kiro usage API: unexpected error for the vault credential", exc_info=True)
        return UsageResult(None, AUTH_OTHER)
    if attempt.result is not None:
        return attempt.result
    _note_api_outcome(False, f"vault credential failed: {attempt.reason}")
    return UsageResult(None, AUTH_REJECTED if attempt.unauthorized else AUTH_OTHER)
