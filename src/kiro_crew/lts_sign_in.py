"""The LTS build's one sign-in: who is signed in, for every LTS check.

Design: ``docs/request-for-change/rfc-crew-lts-edition.md``, D4. The login check
at start (:func:`kiro_crew.lts_boot.require_kiro_login`), the gate
(:class:`SignInLoginSource`), the rules fetch
(:mod:`kiro_crew.platform.enterprise_policy_fetch`) and the account lock (its profile
pin) all read :func:`select`, so they can never name different accounts.

Two sources, picked by presence and never mixed:

1. Crew's own vault (``kirocrew kas login``, the dashboard's Sign in). When the vault
   holds an entry, it is the sign-in and the only one. A lapsed entry (one that can no
   longer produce a token) or an unreadable vault is "not signed in", never a reason
   to read kiro-cli; the message says how to sign in again, and (``oss`` only) that
   removing Crew's sign-in hands over to kiro-cli's. A lapsed entry still names its account, so the
   account lock never reads it as a change of account.
2. kiro-cli's own sign-in (``kiro-cli login``), only when the vault holds no entry: the
   token row and the ``api.codewhisperer.profile`` row in kiro-cli's own store. Crew
   never renews kiro-cli's token, so an expired one is "not signed in". A store that
   exists but cannot be read or queried is "unusable" (fail closed), never "no
   sign-in": only a store with no token row is absent.

Both stored for different accounts is decided by the caller's :class:`Policy`: the
LTS build refuses, naming both (D4); the ``oss`` build uses the vault and logs
one warning naming both.

Every refusal is a :class:`SignInError` carrying one of the ``CAUSE_*`` values, so the
boot error picks its fix from the real cause.

This module does not read the edition. Its callers decide which :class:`Policy`
applies: the LTS wiring (``lts_boot``, the LTS gate, the
enterprise policy fetch and doctor's sign-in row) uses :data:`LTS`, the
default; the ``oss`` spawn owner (:func:`kiro_crew.auth.bridge.vault_holds_identity`)
uses :data:`OSS`.
"""

from __future__ import annotations

import asyncio
import enum
import json
import logging
import os
import re
import shlex
import sys
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

from kiro_crew.kiro_cli_bundle import powershell_single_quoted

logger = logging.getLogger(__name__)


class Source(str, enum.Enum):
    """Where a sign-in came from."""

    VAULT = "vault"
    KIRO_CLI = "kiro_cli"


#: What to call each source in front of a person.
SOURCE_LABELS = {
    Source.VAULT: "Kiro Crew's own sign-in",
    Source.KIRO_CLI: "kiro-cli's own sign-in",
}

#: kiro-cli's sign-in command, as a person types it.
KIRO_CLI_SIGN_IN_COMMAND = "kiro-cli login"


@dataclass(frozen=True)
class Policy:
    """What one edition requires of the selection. The only edition-shaped input.

    ``refuse_mismatch``: a kiro-cli sign-in stored beside the vault's for another
    account is refused (lts, D4), instead of the vault being used with one
    warning (oss). ``require_profile``: a sign-in with no profile ARN is refused as
    not an organisation account (lts); oss accepts a Builder ID sign-in. A kiro-cli
    sign-in with no profile under it is refused as "no sign-in", so the start offers
    Kiro Crew's own. ``name_kiro_cli``: a refusal may name kiro-cli's sign-in as a way
    to sign in (oss). An LTS refusal names only Kiro Crew's own sign-in (RFC D4);
    kiro-cli's sign-in is still accepted, it is just never suggested.
    """

    refuse_mismatch: bool
    require_profile: bool
    name_kiro_cli: bool


LTS = Policy(refuse_mismatch=True, require_profile=True, name_kiro_cli=False)
OSS = Policy(refuse_mismatch=False, require_profile=False, name_kiro_cli=True)

#: The sign-in verb, with no start URL. ``kas login --provider idc`` refuses to run
#: without one, so a screen that shows it must say where the start URL comes from.
_SIGN_IN_ARGV = ("kas", "login", "--provider", "idc", "--start-url")
#: The command with the bare launcher name. Only for a reader that must not learn a
#: host path (a non-owner's status); everything that prints a command to run uses
#: :func:`vault_sign_in_command`.
BARE_SIGN_IN_COMMAND = "kirocrew " + " ".join(_SIGN_IN_ARGV)
#: A PowerShell argument that needs no quotes.
_PS_BARE_RE = re.compile(r"^[A-Za-z0-9_\-./:=@]+$")


def _ps_quote(arg: str) -> str:
    """One PowerShell argument: bare when plain, else :func:`powershell_single_quoted`."""
    if arg and _PS_BARE_RE.fullmatch(arg):
        return arg
    return powershell_single_quoted(arg)


def render_command(argv: "list[str] | tuple[str, ...]", *, platform: str | None = None) -> str:
    """*argv* as one line a person pastes into this platform's shell. The one renderer.

    POSIX shells get :func:`shlex.join`. Windows gets the PowerShell form: the call
    operator ``&`` so a quoted launcher path runs, then each argument single-quoted
    when it needs it, with every single-quote character doubled.
    """
    if (platform or sys.platform) == "win32":
        return "& " + " ".join(_ps_quote(arg) for arg in argv)
    return shlex.join(argv)


def _launcher() -> str:
    """This install's own ``kirocrew``, or the bare name when none resolves.

    Not a bare ``kirocrew`` when a path is known: the desktop AppImage puts no
    ``kirocrew`` on PATH, so the bare name fails there with "command not found".
    """
    try:
        from kiro_crew.agent import _resolve_kirocrew_bin

        return _resolve_kirocrew_bin() or "kirocrew"
    except Exception:  # noqa: BLE001 - a remedy string never raises
        logger.debug("LTS sign-in command: launcher not resolved", exc_info=True)
        return "kirocrew"


def sign_in_argv(start_url: str = "", region: str = "") -> list[str]:
    """The sign-in command for THIS install as an argv list. The one builder."""
    argv = [_launcher(), *_SIGN_IN_ARGV]
    if start_url:
        argv.append(start_url)
        if region:
            argv += ["--region", region]
    return argv


def vault_sign_in_command() -> str:
    """The sign-in command for THIS install, with no start URL, ready to paste."""
    return render_command(sign_in_argv())


def sign_in_hint() -> str:
    """How to sign in, for a message that has found no usable sign-in."""
    return f"`{vault_sign_in_command()}` followed by your organisation's start URL"


_START_URL_RE = re.compile(r"^https://[^\s\"'`$\\<>|;&()]+\Z")
#: The region grammar ``auth.service.begin_device`` accepts (its ``_REGION_RE``).
_REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d{1,2}$")

# The real cause of a refused LTS start. Read by lts_boot to pick the fix.
CAUSE_NO_SIGN_IN = "no_sign_in"
CAUSE_SIGN_IN_UNUSABLE = "sign_in_unusable"
CAUSE_UNREACHABLE = "unreachable"
CAUSE_REFUSED = "refused"
CAUSE_NOT_ELIGIBLE = "not_eligible"
CAUSE_ACCOUNT_CHANGED = "account_changed"
CAUSE_BAD_RULES = "bad_rules"
CAUSE_SIGN_INS_DISAGREE = "sign_ins_disagree"

TOKEN_TYPE_EXTERNAL_IDP = "EXTERNAL_IDP"

#: SEL audit label for the read of kiro-cli's own store.
KIRO_CLI_STORE_READ_ID = "lts_sign_in.kiro_cli_store"
#: A kiro-cli token this close to expiry counts as expired.
_EXPIRY_MARGIN_SECS = 60.0
_MAX_ARN_CHARS = 200

#: Seconds to wait for the vault read and token refresh.
_CREDENTIAL_TIMEOUT_SECS = 30.0
#: The oldest a gate check may be before the next one re-reads the store.
_MAX_CHECK_AGE_SECS = 60.0


class SignInError(RuntimeError):
    """No usable sign-in. ``str()`` is safe to print; ``cause`` is a ``CAUSE_*`` value."""

    def __init__(
        self, message: str, cause: str, source: Optional[Source] = None, *, detail: str = ""
    ) -> None:
        super().__init__(message)
        self.cause = cause
        #: The source the refusal is about, when it is about one stored sign-in.
        self.source = source
        #: What was wrong with that stored sign-in, for a store read that raised before
        #: the caller's :class:`Policy` was known (:func:`_read_for`).
        self.detail = detail


@dataclass(frozen=True)
class Selection:
    """The one answer every check reads: which source, which account, and its token.

    ``source`` and ``profile_arn`` come from what is STORED (presence, never
    liveness). ``problem`` is set when the stored sign-in is lapsed (it cannot produce
    a token): the account is still known, but nothing may use it. ``token`` is empty
    unless the caller asked for one; it is never printed.
    """

    source: Source
    profile_arn: str
    problem: Optional[SignInError] = None
    token: str = ""
    token_type: str = ""

    def __repr__(self) -> str:
        return (
            f"Selection(source={self.source.value!r}, profile_arn={self.profile_arn!r}, "
            f"problem={self.problem!r}, token=<redacted>)"
        )

    @property
    def label(self) -> str:
        return SOURCE_LABELS[self.source]


def run_coroutine(coro: Any, *, timeout: float = _CREDENTIAL_TIMEOUT_SECS) -> Any:
    """Run *coro* to completion on its own loop in a worker thread.

    Callers are synchronous code that may itself be running on an event loop thread
    (boot) or on the policy refresher's thread, so running a loop here directly could
    find one already running.
    """
    box: Dict[str, Any] = {}

    def work() -> None:
        loop = asyncio.new_event_loop()
        try:
            box["value"] = loop.run_until_complete(coro)
        except BaseException as exc:  # noqa: BLE001 - handed back to the caller
            box["error"] = exc
        finally:
            loop.close()

    worker = threading.Thread(target=work, name="lts-sign-in-credential", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise TimeoutError("the Kiro sign-in did not answer in time")
    if "error" in box:
        raise box["error"]
    return box["value"]


# ── messages ────────────────────────────────────────────────────────────────


def _no_sign_in_message(policy: Policy) -> str:
    if not policy.name_kiro_cli:
        return f"no Kiro sign-in was found; sign in with {sign_in_hint()}"
    return (
        f"no Kiro sign-in was found; sign in with `{KIRO_CLI_SIGN_IN_COMMAND}`, "
        f"or with {sign_in_hint()}"
    )


def _no_profile_message() -> str:
    return (
        f"{SOURCE_LABELS[Source.VAULT]} has no profile, so it is not an organisation "
        f"account; sign in with an organisation account: {sign_in_hint()}"
    )


def _kiro_cli_no_profile_message() -> str:
    return (
        f"no Kiro sign-in this build can use was found: {SOURCE_LABELS[Source.KIRO_CLI]} "
        f"has no profile, so it is not an organisation account; sign in to Kiro Crew "
        f"with {sign_in_hint()}"
    )


def _vault_logout_command() -> str:
    return render_command([_launcher(), "kas", "logout"])


def _unusable(detail: str, policy: "Policy | None" = None) -> SignInError:
    """The vault's sign-in cannot be used. With no *policy* (a store read that does not
    know it), the ``oss`` text; :func:`_read_for` rewrites it for the caller's policy."""
    policy = policy or OSS
    message = f"{SOURCE_LABELS[Source.VAULT]} {detail}; sign in again with {sign_in_hint()}"
    if policy.name_kiro_cli:
        message += (
            f". Removing it (`{_vault_logout_command()}`) makes Kiro Crew use kiro-cli's "
            "sign-in instead"
        )
    return SignInError(message, CAUSE_SIGN_IN_UNUSABLE, Source.VAULT, detail=detail)


def _kiro_cli_unusable(detail: str, policy: "Policy | None" = None) -> SignInError:
    """kiro-cli's sign-in cannot be used; *policy* as for :func:`_unusable`."""
    policy = policy or OSS
    remedy = (
        f"sign in again with `{KIRO_CLI_SIGN_IN_COMMAND}`"
        if policy.name_kiro_cli
        else f"sign in to Kiro Crew with {sign_in_hint()}"
    )
    return SignInError(
        f"{SOURCE_LABELS[Source.KIRO_CLI]} {detail}; {remedy}",
        CAUSE_SIGN_IN_UNUSABLE,
        Source.KIRO_CLI,
        detail=detail,
    )


def _read_for(policy: Policy, read: Callable[[], Any]) -> Any:
    """*read*'s answer, with an "unusable" refusal worded for *policy*.

    The store readers are shared with callers that hold no policy, so they word a
    refusal the ``oss`` way; an LTS caller gets the same cause with only Kiro Crew's
    own sign-in named (D4).
    """
    try:
        return read()
    except SignInError as exc:
        if policy.name_kiro_cli or not exc.detail:
            raise
        if exc.source is Source.VAULT:
            raise _unusable(exc.detail, policy) from None
        if exc.source is Source.KIRO_CLI:
            raise _kiro_cli_unusable(exc.detail, policy) from None
        raise


def _disagree_message(vault_arn: str, cli_arn: str) -> str:
    return (
        f"{SOURCE_LABELS[Source.VAULT]} ({vault_arn}) and "
        f"{SOURCE_LABELS[Source.KIRO_CLI]} ({cli_arn}) are different accounts"
    )


# ── Crew's vault ────────────────────────────────────────────────────────────


def _vault_entry() -> Any:
    """The vault's stored identity, ``None`` when it holds none, or raise.

    Presence, not liveness: a lapsed entry is still returned. A vault that cannot be
    read, or holds an entry that will not decrypt, raises (fail closed), so it is never
    read as "no sign-in".
    """
    try:
        from kiro_crew.auth.bridge import default_token_store

        store = default_token_store()
        if store.holds_no_identity():
            return None
        token = store.resolve()
    except Exception:
        logger.debug("Kiro Crew sign-in vault could not be read", exc_info=True)
        raise _unusable("could not be read") from None
    if token is None:
        raise _unusable("could not be read")
    return token


def _vault_rejected(token: Any) -> bool:
    """Is *token* expired with a refresh token the issuer has already refused?

    ``is_usable`` cannot know that without a network call; the refresher records the
    refusal (``TokenStore.refresh_rejected``), and saving a new sign-in clears it.
    """
    if not token.is_expired():
        return False
    try:
        from kiro_crew.auth.bridge import default_token_store

        store = default_token_store()
        # This process's memory first: it holds a refusal whose marker write failed.
        if store.refused_in_process(token):
            return True
        # Strict read: a marker that exists but cannot be read raises, and fails closed.
        return store.refresh_rejected_strict(token.identity) is not None
    except Exception:
        logger.debug("Kiro Crew sign-in refusal marker could not be read", exc_info=True)
        return True


def _vault_token(expected_arn: str, policy: Policy) -> Selection:
    """The vault's sign-in with a live access token, refreshed if due, or raise."""
    from kiro_crew.auth.bridge import default_token_store
    from kiro_crew.auth.provider import KasAuthProvider, NotAuthenticated

    provider = KasAuthProvider(default_token_store(), allow_env_api_key=False)
    try:
        token = run_coroutine(provider.current())
    except NotAuthenticated:
        raise SignInError(_no_sign_in_message(policy), CAUSE_NO_SIGN_IN) from None
    except Exception as exc:
        raise _unusable(f"could not be read or refreshed ({type(exc).__name__})", policy) from None
    if not token.profile_arn:
        raise SignInError(_no_profile_message(), CAUSE_NOT_ELIGIBLE, Source.VAULT)
    if token.profile_arn != expected_arn:
        # The vault was rewritten between the selection and the refresh.
        raise _unusable("changed while it was being read", policy)
    token_type = TOKEN_TYPE_EXTERNAL_IDP if token.auth_method == "external_idp" else ""
    return Selection(Source.VAULT, token.profile_arn, None, token.access_token, token_type)


# ── kiro-cli's own sign-in ──────────────────────────────────────────────────


@dataclass(frozen=True)
class _CliEntry:
    """One token row of kiro-cli's store. The token is never printed."""

    profile_arn: str
    token: str = field(repr=False)
    token_type: str
    expires_at: Optional[datetime]
    #: Which kind of sign-in the row's key holds (a ``KIND_*`` value).
    kind: str = ""
    #: The ``auth_kv`` key the row was read from.
    key: str = ""

    def live(self, now: datetime) -> bool:
        if not self.token or self.expires_at is None:
            return False
        return (self.expires_at - now).total_seconds() > _EXPIRY_MARGIN_SECS


def _kiro_cli_store() -> Path:
    """kiro-cli's own store path (fixed, fenced anchors; no environment variable).

    Every anchor is checked first and any error but "not there" raises: the selector's
    ``exists()`` reads an anchor it cannot reach as missing, and choosing another,
    absent anchor would then read as "no sign-in".
    """
    from kiro_crew import identity_stores

    home = Path.home()
    for candidate in identity_stores.kiro_cli_store_candidates(sys.platform, home):
        try:
            os.lstat(candidate)
        except FileNotFoundError:
            continue
    return identity_stores.selected_store(sys.platform, home)


def _expiry(raw: object) -> Optional[datetime]:
    """A token row's expiry, through the one shared parser; a missing one is ``None``."""
    from kiro_crew import identity_stores

    if not isinstance(raw, str) or not raw:
        return None
    return identity_stores.parse_token_expiry(raw.strip())


def kiro_cli_profile_arn(con: Any, tables: set[str]) -> str:
    """The profile ARN kiro-cli's open store records, or ``""``. Raises on a row that cannot be decoded."""
    from kiro_crew import identity_stores

    if "state" not in tables:
        return ""
    row = con.execute(
        "SELECT value FROM state WHERE key=?", (identity_stores.AUTH_PROFILE_STATE_KEY,)
    ).fetchone()
    if not row:
        return ""
    data = json.loads(row[0])
    found = data.get("arn") if isinstance(data, dict) else None
    if isinstance(found, str) and found.startswith("arn:aws:codewhisperer:"):
        return found[:_MAX_ARN_CHARS]
    return ""


def _kiro_cli_rows(con: Any) -> list[_CliEntry]:
    """Every token row in the open store. Raises on any query or decoding failure.

    A token row that is not there is "nothing stored". A store without its
    ``auth_kv`` table, or anything that is there and cannot be read, raises, so the
    caller reports the store unusable, never absent.
    """
    from kiro_crew import identity_stores

    tables = {row[0] for row in con.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    arn = kiro_cli_profile_arn(con, tables)
    entries: list[_CliEntry] = []
    if "auth_kv" not in tables:
        # kiro-cli's store always carries this table; a file without it (an empty
        # or truncated file reads as a database with no tables) is damaged.
        raise ValueError("kiro-cli's store has no auth_kv table")
    for key in identity_stores.AUTH_TOKEN_KEYS:
        row = con.execute("SELECT value FROM auth_kv WHERE key=?", (key,)).fetchone()
        if not row:
            continue
        blob = json.loads(row[0])
        if not isinstance(blob, dict):
            raise ValueError("a token row is not an object")
        token = blob.get("access_token") or blob.get("accessToken") or ""
        entries.append(
            _CliEntry(
                profile_arn=arn,
                token=token if isinstance(token, str) else "",
                token_type=(
                    TOKEN_TYPE_EXTERNAL_IDP
                    if key == identity_stores.AUTH_EXTERNAL_IDP_TOKEN_KEY
                    else ""
                ),
                expires_at=_expiry(blob.get("expires_at") or blob.get("expiresAt")),
                kind=_CLI_KIND_BY_KEY_SUFFIX.get(key.rsplit(":", 2)[-2], KIND_AWS),
                key=key,
            )
        )
    return entries


def selected_kiro_cli_entry(entries: list[_CliEntry], now: datetime) -> _CliEntry:
    """The row kiro-cli signs in with: the first live one, else the first stored."""
    return next((entry for entry in entries if entry.live(now)), entries[0])


#: Inside :func:`one_kiro_cli_store_read`: the answer of the first read of kiro-cli's
#: store that returned, once there is one. ``None`` outside every such block.
_STORE_READ: ContextVar[Optional[list[Optional[_CliEntry]]]] = ContextVar(
    "kiro_cli_store_read", default=None
)


#: Inside :func:`one_kiro_cli_store_read`: the relay check's definitive reads of
#: kiro-cli's identity store (:func:`kiro_cli_identity_read`), by path. ``None``
#: outside every such block.
_IDENTITY_READ: ContextVar[Optional[Dict[str, Tuple[str, bool]]]] = ContextVar(
    "kiro_cli_identity_read", default=None
)


@contextmanager
def one_kiro_cli_store_read() -> Iterator[None]:
    """Read kiro-cli's store at most once inside the block, for one answer built from it.

    A reply that asks several sign-in questions (``GET /api/kas-bundle``, which the
    dashboard polls) would otherwise read the store, and write its SEL audit row,
    once per question. Inside the block the first read that returns is the answer for
    every later one: that read is audited as every read is, and a later question reads
    nothing. A read that raises is not kept, so the next question reads and audits
    again. The relay check's identity read (:func:`kiro_cli_identity_read`) is shared
    the same way. Nothing outlives the block. Only for one short answer: a sign-in that
    changes inside the block is not seen.
    """
    token = _STORE_READ.set([])
    identity_token = _IDENTITY_READ.set({})
    try:
        yield
    finally:
        _IDENTITY_READ.reset(identity_token)
        _STORE_READ.reset(token)


def kiro_cli_identity_read(path: Path, read: Callable[[], Tuple[str, bool]]) -> Tuple[str, bool]:
    """*read*'s ``(fingerprint, definitive)`` for the store at *path*, once per block.

    For ``acp.kas_route.kiro_cli_signed_out``, whose identity read
    (``identity_fingerprint``) writes its own SEL audit rows and runs once per route
    question. Inside :func:`one_kiro_cli_store_read` the first definitive answer for
    *path* answers every later question, and a later question reads nothing. An
    answer that is not definitive is not kept, so the next question reads and audits
    again. Outside a block every call reads.
    """
    kept = _IDENTITY_READ.get()
    key = str(path)
    if kept is not None and key in kept:
        return kept[key]
    answer = read()
    if kept is not None and answer[1]:
        kept[key] = answer
    return answer


def _kiro_cli_entry() -> Optional[_CliEntry]:
    """kiro-cli's stored sign-in (:func:`_read_kiro_cli_entry`), read once per
    :func:`one_kiro_cli_store_read` block."""
    kept = _STORE_READ.get()
    if kept:
        return kept[0]
    entry = _read_kiro_cli_entry()
    if kept is not None:
        kept.append(entry)
    return entry


def _read_kiro_cli_entry() -> Optional[_CliEntry]:
    """kiro-cli's stored sign-in, ``None`` when it stores none, or raise (fail closed).

    ``None`` only for a store that is not there or holds no token row. A store that
    exists but cannot be opened, queried or decoded raises ``sign_in_unusable`` --
    never ``no_sign_in``, which the account lock reads as a sign-out. Audited on every
    outcome; an entry is returned only once its ``success`` audit is recorded.
    """
    from kiro_crew import hooks
    from kiro_crew.kiro_prerequisite import _open_identity_db_readonly

    try:
        path = _kiro_cli_store()
        # Not ``os.path.lexists``: it answers False for a permission error too, and
        # only a store that is truly not there may read as "no sign-in".
        os.lstat(path)
    except FileNotFoundError:
        return None
    except Exception:
        logger.debug("kiro-cli's sign-in store could not be located", exc_info=True)
        raise _kiro_cli_unusable("could not be read") from None
    con = _open_identity_db_readonly(path)
    if con is None:
        hooks.emit_internal_read_audit(KIRO_CLI_STORE_READ_ID, "unreadable")
        raise _kiro_cli_unusable("could not be read")
    try:
        entries = _kiro_cli_rows(con)
    except Exception as exc:
        # SQLite opens a damaged file read-only without complaint; the damage shows
        # at the first query, which is why the queries are where this fails closed.
        logger.debug("kiro-cli's sign-in store could not be read (%s)", type(exc).__name__)
        hooks.emit_internal_read_audit(KIRO_CLI_STORE_READ_ID, "unreadable")
        raise _kiro_cli_unusable("could not be read") from None
    finally:
        con.close()
    if not entries:
        hooks.emit_internal_read_audit(KIRO_CLI_STORE_READ_ID, "no_token")
        return None
    now = datetime.now(timezone.utc)
    chosen = selected_kiro_cli_entry(entries, now)
    if not hooks.emit_internal_read_audit(KIRO_CLI_STORE_READ_ID, "success"):
        logger.debug("kiro-cli sign-in read denied: audit unavailable")
        raise _kiro_cli_unusable("could not be read")
    return chosen


#: The kinds of stored sign-in. The first four are the vault's slot names
#: (``kiro_crew.auth.store.KNOWN_IDENTITIES``); kiro-cli keeps a Builder ID and an
#: Identity Center sign-in under one key, so its row for either reads as ``KIND_AWS``.
KIND_SOCIAL = "social"
KIND_BUILDER_ID = "builder_id"
KIND_IDENTITY_CENTER = "identity_center"
KIND_EXTERNAL_IDP = "external_idp"
KIND_AWS = "aws"

#: The middle part of a kiro-cli token key -> the kind it holds; any other is ``KIND_AWS``.
_CLI_KIND_BY_KEY_SUFFIX = {"social": KIND_SOCIAL, "external-idp": KIND_EXTERNAL_IDP}


def _kinds_can_match(vault_kind: str, cli_kind: str) -> bool:
    """Could a vault sign-in of *vault_kind* and a kiro-cli one of *cli_kind* be one account?"""
    if cli_kind == KIND_AWS:
        return vault_kind in (KIND_BUILDER_ID, KIND_IDENTITY_CENTER)
    return vault_kind == cli_kind


def _named_kind(account_type: str) -> str:
    """An ``accountType`` (``kiro-cli whoami``'s spelling) reduced to what two spellings
    of one kind share."""
    if account_type.startswith("Social"):
        return "social:" + account_type[len("Social") :].lower()
    return re.sub(r"[^a-z0-9]", "", account_type.lower())


def same_account(
    vault_kind: str,
    vault_arn: str,
    cli_kind: str,
    cli_arn: str,
    *,
    vault_type: str = "",
    cli_type: str = "",
    vault_portal: str = "",
    cli_portal: str = "",
) -> Optional[bool]:
    """Are the vault's sign-in and kiro-cli's one account? ``None`` when it cannot be told.

    Different sign-in kinds, named account types or portal hosts mean different
    accounts, even with equal ARNs. The types use ``whoami``'s spelling; a social
    type with no provider named decides nothing. Otherwise two profile ARNs decide,
    except that equal social ARNs are unknown: different people can share one.
    Equal Identity Center or External IdP ARNs count as one account even though one
    organization can share that ARN; the cost is a missing two-accounts notice, never
    a wrong one.
    Without both ARNs, a Builder ID in the vault beside a kiro-cli sign-in naming
    its own profile is a different account (Builder ID has no profile; the engine
    gets a fixed one). Everything else is unknown: two Builder IDs carry nothing
    that tells one person from another.
    """
    if not _kinds_can_match(vault_kind, cli_kind):
        return False
    vault_named, cli_named = _named_kind(vault_type), _named_kind(cli_type)
    if vault_named and cli_named and "social:" not in (vault_named, cli_named):
        if vault_named != cli_named:
            return False
    if vault_portal and cli_portal and vault_portal.lower() != cli_portal.lower():
        return False
    if vault_arn and cli_arn:
        if (
            vault_arn == cli_arn
            and (vault_kind == KIND_SOCIAL or vault_named.startswith("social:"))
            and (cli_kind == KIND_SOCIAL or cli_named.startswith("social:"))
        ):
            return None
        return vault_arn == cli_arn
    if vault_kind == KIND_BUILDER_ID and cli_arn:
        from kiro_crew.auth.provider import BUILDER_ID_PROFILE_ARN

        if cli_arn != BUILDER_ID_PROFILE_ARN:
            return False
    return None


#: Account pairs already warned about in this process (oss mismatch: one warning).
_warned_mismatches: set = set()


def _mismatch(vault: Any, policy: Policy) -> None:
    """Refuse or warn when kiro-cli stores another account beside the vault's.

    The LTS refusal needs two profile ARNs that differ. The oss warning also
    covers a sign-in of a different kind (:func:`same_account`), which carries no
    ARN to compare. kiro-cli is not the sign-in here, so its store failing to read
    is logged and decides nothing.
    """
    vault_arn = vault.profile_arn or ""
    if not vault_arn and policy.refuse_mismatch:
        return
    try:
        cli = _kiro_cli_entry()
    except SignInError:
        logger.debug("kiro-cli store unreadable beside the vault sign-in", exc_info=True)
        return
    if cli is None:
        return
    if policy.refuse_mismatch:
        if not cli.profile_arn or cli.profile_arn == vault_arn:
            return
        raise SignInError(
            f"{_disagree_message(vault_arn, cli.profile_arn)}; sign in to one account, "
            f"or remove one of them (`{_vault_logout_command()}`)",
            CAUSE_SIGN_INS_DISAGREE,
        )
    vault_kind = str(getattr(vault, "identity", "") or "")
    if same_account(vault_kind, vault_arn, cli.kind, cli.profile_arn) is not False:
        return
    pair = (vault_kind, vault_arn, cli.kind, cli.profile_arn)
    if pair not in _warned_mismatches:
        _warned_mismatches.add(pair)
        message = (
            _disagree_message(vault_arn, cli.profile_arn)
            if vault_arn and cli.profile_arn
            else (
                f"{SOURCE_LABELS[Source.VAULT]} and {SOURCE_LABELS[Source.KIRO_CLI]} "
                "are different accounts"
            )
        )
        logger.warning("%s; Kiro Crew uses its own sign-in", message)


@dataclass(frozen=True)
class StoredSignIn:
    """One stored sign-in without its token: its kind, and whether it still works."""

    kind: str
    live: bool
    #: Compared, never shown: a surface names an account by its kind, not by this.
    profile_arn: str = field(default="", repr=False)
    #: Changes when the stored entry does, so a reader can cache what it learned about it.
    stamp: str = field(default="", repr=False)


@dataclass(frozen=True)
class StoredSignIns:
    """Both stored sign-ins, for a surface that says which one sessions run as.

    ``None`` with ``*_readable`` true means none is stored; with it false the store
    could not be read, which is unknown and never "signed out".
    """

    vault: Optional[StoredSignIn]
    vault_readable: bool
    kiro_cli: Optional[StoredSignIn]
    kiro_cli_readable: bool


def stored_sign_ins() -> StoredSignIns:
    """What the vault and kiro-cli each store, read by presence. Never raises.

    The same two reads :func:`select` makes, kept apart instead of picked between,
    with no token in the answer. Blocking file IO -- call off the loop.
    """
    import hashlib

    vault: Optional[StoredSignIn] = None
    vault_readable = True
    try:
        token = _vault_entry()
        if token is not None:
            vault = StoredSignIn(
                kind=str(getattr(token, "identity", "") or ""),
                live=bool(token.is_usable()) and not _vault_rejected(token),
                profile_arn=token.profile_arn or "",
            )
    except Exception:  # noqa: BLE001 - an unreadable vault is unknown, never empty
        vault_readable = False
    kiro_cli: Optional[StoredSignIn] = None
    kiro_cli_readable = True
    try:
        entry = _kiro_cli_entry()
        if entry is not None:
            stamp = f"{entry.kind}|{entry.profile_arn}|{entry.expires_at}"
            kiro_cli = StoredSignIn(
                kind=entry.kind,
                live=entry.live(datetime.now(timezone.utc)),
                profile_arn=entry.profile_arn,
                stamp=hashlib.sha256(stamp.encode()).hexdigest()[:16],
            )
    except Exception:  # noqa: BLE001 - an unreadable store is unknown, never empty
        kiro_cli_readable = False
    return StoredSignIns(vault, vault_readable, kiro_cli, kiro_cli_readable)


# ── the resolver ────────────────────────────────────────────────────────────


def profile_eligible(profile_arn: str, policy: Policy = LTS) -> bool:
    """Does a sign-in with *profile_arn* pass *policy*'s profile rule?

    The one rule :func:`select` refuses a sign-in by as ``not_eligible``, for a
    surface that must not offer a sign-in the resolver would then refuse.
    """
    return bool(profile_arn) or not policy.require_profile


#: The one sign-in that yields an organisation profile the rules fetch accepts:
#: company SSO (IAM Identity Center).
ORGANISATION_PROVIDER = "idc"


def provider_eligible(provider: str, policy: Policy = LTS) -> bool:
    """May a sign-in with *provider* start under *policy*?

    Under a policy that requires a profile, only :data:`ORGANISATION_PROVIDER`. A
    Builder ID sign-in stores no profile, so once it is the vault's sign-in
    :func:`select` refuses it as ``not_eligible`` and the LTS gate closes; a social
    one is a personal account. For the surfaces that start a sign-in, so none
    starts one the LTS checks would then refuse.
    """
    return provider == ORGANISATION_PROVIDER or not policy.require_profile


def _vault_selection(vault: Any, policy: Policy) -> Selection:
    """The vault's stored entry *vault* as the selection, with ``problem`` set when it lapsed."""
    problem = None
    if not vault.is_usable() or _vault_rejected(vault):
        problem = _unusable("has expired and cannot be renewed", policy)
    return Selection(Source.VAULT, vault.profile_arn or "", problem)


def _select(policy: Policy) -> Tuple[Selection, Optional[_CliEntry]]:
    vault = _read_for(policy, _vault_entry)
    if vault is not None:
        vault_arn = vault.profile_arn or ""
        if not profile_eligible(vault_arn, policy):
            raise SignInError(_no_profile_message(), CAUSE_NOT_ELIGIBLE, Source.VAULT)
        _mismatch(vault, policy)
        return _vault_selection(vault, policy), None
    cli = _read_for(policy, _kiro_cli_entry)
    if cli is None:
        raise SignInError(_no_sign_in_message(policy), CAUSE_NO_SIGN_IN)
    if not profile_eligible(cli.profile_arn, policy):
        # kiro-cli's sign-in is only a fallback for an empty vault. One that cannot
        # serve this policy leaves nobody signed in, so the start offers Kiro Crew's
        # own sign-in instead of exiting with a fix only kiro-cli could apply.
        raise SignInError(_kiro_cli_no_profile_message(), CAUSE_NO_SIGN_IN, Source.KIRO_CLI)
    problem = None
    if not cli.live(datetime.now(timezone.utc)):
        problem = _kiro_cli_unusable("has expired", policy)
    return Selection(Source.KIRO_CLI, cli.profile_arn, problem), cli


def select(*, policy: Policy = LTS) -> Selection:
    """The one sign-in, by presence, or raise :class:`SignInError`.

    A vault entry is the sign-in; with none, kiro-cli's. Raises for no sign-in, a store
    that cannot be read, a sign-in with no profile (when *policy* requires one; for
    kiro-cli's, as no sign-in), and two accounts (when *policy* refuses that). A
    lapsed sign-in is returned with ``problem`` set. A plain store read: no refresh,
    no network, no spawn.
    """
    return _select(policy)[0]


def vault_selection(*, warn: bool) -> Optional[Selection]:
    """Kiro Crew's own sign-in as :func:`select` picks it under :data:`OSS`, or ``None``
    when the vault stores none.

    For the ``oss`` spawn owner (:func:`kiro_crew.auth.bridge.vault_holds_identity`),
    which asks only whether the vault is the sign-in. kiro-cli's store cannot change
    that answer, and each read of it writes an SEL row, so it is read only for the
    two-accounts warning, with *warn* and a vault entry. Raises as :func:`select`
    does for the vault.
    """
    vault = _read_for(OSS, _vault_entry)
    if vault is None:
        return None
    if warn:
        _mismatch(vault, OSS)
    return _vault_selection(vault, OSS)


def resolve(*, with_token: bool = False, policy: Policy = LTS) -> Selection:
    """The selected sign-in (:func:`select`) when it is usable, or raise.

    *with_token* also returns a live access token, for the rules fetch: the vault's
    refreshed if due, or kiro-cli's as stored (Crew never renews it), from the same
    entry the selection named.
    """
    chosen, cli = _select(policy)
    if chosen.problem is not None:
        raise chosen.problem
    if not with_token:
        return chosen
    if chosen.source is Source.VAULT:
        return _vault_token(chosen.profile_arn, policy)
    if cli is None:  # a kiro-cli selection always carries its entry
        raise _kiro_cli_unusable("could not be read", policy)
    return replace(chosen, token=cli.token, token_type=cli.token_type)


def describe() -> str:
    """One line for ``kirocrew doctor``: which sign-in an LTS build uses."""
    try:
        sign_in = resolve()
    except SignInError as exc:
        return f"❌ {exc}"
    except Exception as exc:  # doctor must not crash on a broken store
        return f"⚠  could not check ({type(exc).__name__})"
    return f"✅ {sign_in.label} ({sign_in.profile_arn})"


def sign_in_command() -> tuple[str, bool]:
    """The command that signs the vault in again, and whether it is complete.

    A lapsed vault entry still records the start URL it was signed in with, so the
    command names it and runs as copied. With no recorded URL the command ends at
    ``--start-url`` and the second value is False: the caller says where to find it.
    Never raises; a store that cannot be read gives the bare command.
    """
    try:
        from kiro_crew.auth.bridge import default_token_store
        from kiro_crew.auth.whoami import recorded_start_url

        token = default_token_store().resolve()
        start_url = recorded_start_url(token) if token is not None else ""
        region = (token.region or "") if token is not None else ""
    except Exception:  # noqa: BLE001 - a status read never raises
        logger.debug("LTS sign-in command: vault unreadable", exc_info=True)
        start_url = region = ""
    if not (start_url and _START_URL_RE.fullmatch(start_url)):
        return vault_sign_in_command(), False
    # Without the stored region, `kas login` starts the sign-in in the Builder ID
    # region, the wrong one for an Identity Center outside us-east-1.
    if not (isinstance(region, str) and _REGION_RE.fullmatch(region)):
        region = ""
    return render_command(sign_in_argv(start_url, region)), True


def account_lock_allows(profile_arn: str) -> bool:
    """Is *profile_arn* the account the LTS account lock pinned, or has it pinned none?

    The one comparison the gate (:class:`SignInLoginSource`) closes by as
    ``ACCOUNT_CHANGED``, for a surface that must not offer a sign-in the gate would
    then refuse. LTS only: the first call pins the account signed in then
    (:func:`kiro_crew.platform.enterprise_policy_fetch.pinned_scope`). A store read.
    """
    from kiro_crew.platform import enterprise_policy_fetch as epf

    pin = epf.pinned_scope()
    return not pin or epf.profile_scope(profile_arn) == pin


class SignInLoginSource:
    """The LTS gate's login source (``lts_gate.LoginSource``), from :func:`resolve`.

    ``authenticated`` is the latched verdict of the last check. ``login_verified``
    re-checks on every call while signed out, and otherwise when the last check is
    older than *max_age_secs* (at most a minute). Each check is a plain
    store read, run off the event loop.
    """

    def __init__(self) -> None:
        self._ok = self._check()
        self._at = time.monotonic()

    @staticmethod
    def _check() -> bool:
        """Signed in, and (once the account lock has pinned) as the pinned account."""
        try:
            found = resolve()
            if not account_lock_allows(found.profile_arn):
                from kiro_crew.platform import enterprise_policy_fetch as epf

                logger.warning("LTS sign-in check: %s", epf.ACCOUNT_CHANGED)
                return False
        except SignInError as exc:
            logger.warning("LTS sign-in check: %s", exc)
            return False
        except Exception:
            logger.warning("LTS sign-in check raised", exc_info=True)
            return False
        return True

    @property
    def authenticated(self) -> bool:
        return self._ok

    async def login_verified(self, *, max_age_secs: float) -> bool:
        # A plain store read is cheap. While signed out every check reads again, so
        # a fresh sign-in reopens the gate on the watch's next check. While signed
        # in a sign-out is seen within a minute even when the watch's budget is longer.
        if not self._ok or time.monotonic() - self._at >= min(max_age_secs, _MAX_CHECK_AGE_SECS):
            self._ok = await asyncio.to_thread(self._check)
            self._at = time.monotonic()
        return self._ok
