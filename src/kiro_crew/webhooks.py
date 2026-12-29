"""Inbound-webhook support: token store, run history ring, context freshness.

Three concerns live here, all of them shared between the ``POST
/api/hooks/agent`` execution path and the dashboard's ``/api/webhooks``
management endpoints:

* :class:`WebhookTokenStore` — multiple named bearer tokens persisted as
  sha256 hashes only. The raw secret is returned exactly once, by
  :meth:`WebhookTokenStore.create`, and is unrecoverable afterwards.
* :func:`verify_signature` / :func:`sign_payload` — HMAC-SHA256 request
  signing over ``f"{timestamp}.{raw_body}"``, with a ±:data:`SIGNATURE_WINDOW_SECONDS`
  replay window and a bounded seen-signature set.
* :class:`WebhookRunStore` — a bounded ring of the last
  :data:`MAX_RUNS` webhook runs (including rejections and auth failures)
  so the UI can show real history instead of guessing.
* :func:`context_freshness` / :func:`resolve_context` — the single
  implementation of the three-horizon context decay. The dashboard badge
  and the actual injection both call it, so the badge can never claim
  "fresh" for context the agent would not receive.

Both stores use the same on-disk discipline as ``register_hook``:
read-modify-write under an advisory ``flock`` on a sidecar ``.lock`` file,
then an atomic ``os.replace`` of a 0600 temp file.

SECRET AT REST — ``webhook_tokens.json`` is not hash-only. Bearer tokens
are still stored as sha256 digests and cannot be recovered from the file, but
each entry's ``signing_secret`` is a LIVE secret held in plaintext: an HMAC is
symmetric, so the verifier has to be able to recompute it. That is an accepted
tradeoff of offering request signing at all, not an oversight. Consequences:
the file stays mode 0600, ``public_entries()`` strips ``signing_secret`` exactly
as it strips ``token_hash``, and anything that serialises a stored entry onto a
response must go through ``public_entries()`` or strip the key itself.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.config.loader import config_dir
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.user_json import loads_user_json
from kiro_crew.validation import sanitize_string
from kiro_crew.webhook_sources import SOURCE_AGENT, source_refusal

logger = logging.getLogger(__name__)

# ── Token model ──

TOKEN_PREFIX = "kc_whk_"
TOKEN_ENTROPY_CHARS = 32
#: Tokens that run a one-shot agent session (``POST /api/hooks/agent``).
MAX_TOKENS = 20
#: Tokens bound to one chat, Bot or new session (``POST /api/hooks/send``), counted
#: apart: an agent opens one per long job, which must not use up the first kind.
MAX_CONNECTIONS = 100
LABEL_MAX_LEN = 64

#: The longest a rotated token's old value may keep working beside the new one.
ROTATE_OVERLAP_MAX_SECONDS = 3600

#: Stored as the agent of a token with a target, never served. A build from before targets
#: reads no target, and a token with no agent there may start any agent; no agent can have
#: this name, so that build refuses the token.
CONNECTION_AGENT = "connection:target"

LEGACY_TOKEN_ID = "legacy"
LEGACY_TOKEN_LABEL = "Legacy token (config)"

TOKENS_FILENAME = "tokens.json"
# The credential store lives in its OWN directory, not beside the other crew
# files, because the sensitive-path gate classifies whole directories and the
# store's temp files have to be covered as well as the store itself.
#
# Gating only the final filename was not enough: ``write_json_atomic`` publishes
# through ``mkstemp`` + ``os.replace``, so a same-UID agent with file-write tools
# could write its own bearer hash into the not-yet-renamed ``*.tmp`` inode (the
# 0600 mode does not stop the same user) and the rename would then publish it as
# the live store — minting a credential for ``/api/hooks/agent``, which is on the
# dashboard-auth bypass list. Naming the DIRECTORY in the gate covers the store,
# its lock file and every temp file in one rule, which is the same treatment the
# other trust roots (``profiles``, ``run``) already get.
#
# Deliberately NOT migrated from the pre-move location: adopting a file from an
# ungated path would re-open exactly the vector this closes (an agent could plant
# a chosen hash there and have the gateway promote it). The surface is new in this
# change, so there is no released data to carry over; anyone who ran it from the
# branch regenerates their credentials.
SECRETS_DIRNAME = "webhooks"
RUNS_FILENAME = "webhook_runs.json"

# ── Request signing (HMAC-SHA256) ──
#
# The bearer token proves WHO is calling; the signature proves the body arrived
# unmodified and is not a replay. They are independent gates and both are
# enforced when a token has ``require_signature``.

SIGNING_SECRET_PREFIX = "kc_whs_"
#: ``secrets.token_urlsafe(32)`` is exactly this many url-safe chars.
SIGNING_SECRET_ENTROPY_CHARS = 43

TIMESTAMP_HEADER = "X-KiroCrew-Timestamp"
SIGNATURE_HEADER = "X-KiroCrew-Signature"
SIGNATURE_SCHEME = "sha256="

#: Accepted clock skew either side of ``now`` for the signed timestamp.
SIGNATURE_WINDOW_SECONDS = 300
#: Cap on the DIGITS accepted in the timestamp header. Python ints are arbitrary
#: precision, so without this a 309-digit value parses and then raises
#: OverflowError when compared against a float ``now`` — a 500 on an otherwise
#: authenticated request. A unix second needs 10 digits.
TIMESTAMP_MAX_DIGITS = 20
#: Cap on the replay seen-set. Entries also age out after the window, so this
#: only binds under a flood of distinct valid signatures.
SIGNATURE_SEEN_MAX = 4096

# One distinct error string per failure cause: the caller has to be able to tell
# "you forgot the headers" from "your clock is off" from "your body was
# rewritten by a proxy" without server log access.
SIG_ERR_MISSING = "signature required"
SIG_ERR_TIMESTAMP = "invalid signature timestamp"
SIG_ERR_WINDOW = "signature timestamp outside window"
SIG_ERR_MALFORMED = "malformed signature header"
SIG_ERR_MISMATCH = "signature mismatch"
SIG_ERR_REPLAY = "signature already used"
SIG_ERR_NO_SECRET = "signing secret unavailable"
#: The seen-set is full of signatures that are all still inside their window, so
#: replay protection cannot be guaranteed for one more. Distinct from REPLAY:
#: this call was not a replay, it was refused to avoid forgetting one.
SIG_ERR_REPLAY_CAPACITY = "replay protection saturated, retry shortly"

# ── Run history ──

MAX_RUNS = 50

OUTCOME_COMPLETED = "completed"
OUTCOME_TIMEOUT = "timeout"
OUTCOME_ERROR = "error"
OUTCOME_REJECTED_CAPACITY = "rejected_capacity"
OUTCOME_UNAUTHORIZED = "unauthorized"
OUTCOME_DISABLED = "disabled"
#: The turn finished, but without an MCP server the agent spec declares (it
#: failed, waits for authorization, or never reported). The detail names it.
OUTCOME_DEGRADED = "degraded"
#: A message reached the chat or Bot its token is bound to: it started a turn or waits
#: behind the running one. How that turn ends is in the chat, not here.
OUTCOME_DELIVERED = "delivered"
#: The place a token is bound to could not take the message. The detail says why.
OUTCOME_UNDELIVERED = "undelivered"

VALID_OUTCOMES = frozenset(
    {
        OUTCOME_DELIVERED,
        OUTCOME_UNDELIVERED,
        OUTCOME_COMPLETED,
        OUTCOME_DEGRADED,
        OUTCOME_TIMEOUT,
        OUTCOME_ERROR,
        OUTCOME_REJECTED_CAPACITY,
        OUTCOME_UNAUTHORIZED,
        OUTCOME_DISABLED,
    }
)

#: How an accepted turn ended: what a caller reads back by session key. The
#: other outcomes answer the request itself, which the caller already got.
TURN_OUTCOMES = frozenset({OUTCOME_COMPLETED, OUTCOME_DEGRADED, OUTCOME_TIMEOUT, OUTCOME_ERROR})

# ── Request counter outcomes ──
#
# ``kirocrew.webhook.requests`` counts every inbound request the endpoint
# DECIDES, which is a wider population than the runs the ring above stores. The
# endpoint turns several requests away before any run exists to record: the
# kill-switch read cannot touch the store when the store is what is unreadable,
# and the per-source auth throttle exists precisely to stop doing work -- a disk
# write per rejected request is the opposite of what a flood needs.
#
# Those refusals need their own members, because folding them into a recorded
# outcome is what makes the series lie in the case it is for: a rotated token
# produces a few ``unauthorized`` runs, the throttle then trips, and with no
# member of its own every later request is invisible -- the ``unauthorized`` rate
# falls to zero while the integration is still broken, which an alert reads as
# recovered.

#: An inbound request refused by the per-source auth-failure throttle, or a
#: connection's message over its send budget. Its own
#: member rather than ``unauthorized``: the caller never presented a credential
#: this build judged, so counting it as an auth failure would double-count the
#: flood that tripped the throttle.
METRIC_OUTCOME_THROTTLED = "throttled"

#: An inbound request the endpoint could not decide because a store it must read
#: is unreadable, or a destination could not be verified. Operator-fixable state,
#: not a caller error, which is why it is not folded into the body members.
METRIC_OUTCOME_UNAVAILABLE = "unavailable"

#: An inbound request refused on its own content -- too large, unreadable,
#: unparseable, or a field of the wrong type. One member for the whole class: the
#: individual response codes are a client contract and already distinguish them,
#: while a series per field would grow with every new field.
METRIC_OUTCOME_REJECTED_BODY = "rejected_body"

#: Refusal members, none of which is a recorded run. Disjoint from
#: :data:`VALID_OUTCOMES` by construction, pinned by a test: a member that was
#: both would make one request countable twice.
METRIC_REFUSAL_OUTCOMES = frozenset(
    {
        METRIC_OUTCOME_THROTTLED,
        METRIC_OUTCOME_UNAVAILABLE,
        METRIC_OUTCOME_REJECTED_BODY,
    }
)

#: The remainder member. Reached when a value this build does not recognise is
#: handed to :func:`metric_outcome`, which keeps the series key bounded instead
#: of minting one per unknown string.
METRIC_OUTCOME_OTHER = "other"

#: Every value ``outcome`` can carry on ``kirocrew.webhook.requests``: the
#: recorded-run outcomes, the refusal outcomes, and the remainder. A test pins the
#: union and the refusal half; the recorded-run half is ``VALID_OUTCOMES``, and no test
#: checks it against the metrics doc.
METRIC_OUTCOMES = frozenset(VALID_OUTCOMES | METRIC_REFUSAL_OUTCOMES | {METRIC_OUTCOME_OTHER})


#: The recorded-run outcomes in which the agent ran: these count ``webhook`` in
#: ``kirocrew.feature.used``.
FEATURE_DAY_OUTCOMES = frozenset(
    {OUTCOME_COMPLETED, OUTCOME_DEGRADED, OUTCOME_TIMEOUT, OUTCOME_ERROR, OUTCOME_DELIVERED}
)


def metric_outcome(outcome: object) -> str:
    """Fold *outcome* onto :data:`METRIC_OUTCOMES`; never raises.

    An attribute value must come from a closed enum, so anything this build does
    not recognise -- including a non-string -- becomes
    :data:`METRIC_OUTCOME_OTHER` rather than minting a series of its own.
    """
    if isinstance(outcome, str) and outcome in METRIC_OUTCOMES:
        return outcome
    return METRIC_OUTCOME_OTHER


def count_request(outcome: str) -> None:
    """Add 1 to ``kirocrew.webhook.requests`` for *outcome*; never raises.

    THE one emitter for that series, shared by :meth:`WebhookRunStore.record`
    and by the endpoint's pre-record refusals, so the two halves of the
    population cannot drift apart in how they label or sanitise an outcome.

    An in-memory add behind the ``telemetry.enabled`` consent gate: no disk
    write, no network call and no log line, which is what makes it safe on a
    refusal path whose whole purpose is to stop doing work. A run that reached
    the agent (:data:`FEATURE_DAY_OUTCOMES`) also counts ``webhook`` in
    ``kirocrew.feature.used``, at most one queued write a day; a refusal never does.
    """
    from kiro_crew.metrics.events import WEBHOOK_REQUESTS, emit_counter

    label = metric_outcome(outcome)
    emit_counter(WEBHOOK_REQUESTS, {"outcome": label})
    if label in FEATURE_DAY_OUTCOMES:
        from kiro_crew.feature_days import record_feature

        record_feature("webhook")


# ── Context registrations (hooks.json) ──

#: The file ``register_hook`` writes a webhook's callback context into. Shared
#: with ``ScriptHookStore``, which keeps its own script hooks under a ``hooks``
#: key whose value is a LIST -- which is why every reader here has to confirm the
#: SHAPE of a value rather than trusting the file to hold only registrations.
CONTEXT_REGISTRATIONS_FILENAME = "hooks.json"


def context_registrations_path() -> Path:
    """Where :data:`CONTEXT_REGISTRATIONS_FILENAME` lives in the live data home.

    ``data_home`` rather than ``config_dir``: this is asked on request handlers
    and on the metrics reader thread, and ``config_dir`` additionally ``mkdir``s
    the home and refreshes the recovery breadcrumb on every call.
    """
    from kiro_crew.config.paths import data_home

    return data_home() / CONTEXT_REGISTRATIONS_FILENAME


def is_context_registration(value: object) -> bool:
    """True when a ``hooks.json`` value is a webhook context registration.

    THE single owner of that test. An id-addressed delete has to confirm the
    shape it is removing or ``DELETE /api/webhooks/contexts/hooks`` would drop
    every script hook the user has; the registered-hook count published as
    ``kirocrew.inventory.webhooks.registered`` has to agree with what the
    dashboard lists, or the gauge reports a number no surface can confirm.
    """
    return isinstance(value, dict) and ("context_summary" in value or "summary" in value)


def registered_context_count(path: Path | None = None) -> tuple[int, bool]:
    """``(count, loadable)`` for the webhook context registrations at *path*.

    The pair, rather than a bare count, for the reason ``cron`` draws the same
    distinction: an ABSENT file is a genuine 0 (a fresh install has registered
    no hooks), while a file that is present and does not parse is a FAULT whose
    count is unknown -- and a reader that reported 0 for both would publish a
    number that is a lie on exactly the install worth looking at.

    Never raises: an unreadable file is ``(0, False)``, and says nothing. The
    metrics probe calls this once per export interval and reports a fault once
    itself; :func:`_read_json` warns on every failed read, which would log the
    same corrupt file every interval.
    """
    target = path if path is not None else context_registrations_path()
    try:
        raw = loads_user_json(read_bytes_with_retry(target).decode("utf-8"))
    except FileNotFoundError:
        return 0, True
    except (ValueError, OSError):
        return 0, False
    if not isinstance(raw, dict):
        # A top-level non-object is not a registration map. It parses, so it is
        # not a fault -- ``ScriptHookStore`` is the other writer of this file --
        # and it holds no registrations.
        return 0, True
    return sum(1 for value in raw.values() if is_context_registration(value)), True


# ── Context freshness ──

FRESHNESS_FRESH = "fresh"
FRESHNESS_STALE = "stale"
FRESHNESS_EXPIRED = "expired"

#: Horizon 1 upper bound — context newer than this is injected verbatim.
FRESH_MAX_SECONDS = 3600.0
#: Horizon 2 upper bound — context newer than this is injected with a banner.
STALE_MAX_SECONDS = 24 * 3600.0

#: Transport cap for ``context_summary`` on the read endpoint.
CONTEXT_SUMMARY_TRANSPORT_MAX = 2000


class WebhookError(Exception):
    """Raised for caller-fixable webhook store errors (cap reached, bad label)."""


class WebhookStoreUnreadable(WebhookError):
    """Raised when a store file exists but cannot be read or parsed.

    A subclass of :class:`WebhookError` so the dashboard handlers' existing
    error mapping reports it rather than surfacing an unhandled 500.
    """


class WebhookTokenExpired(WebhookError):
    """Raised for a change that would bring a token past its end back into use."""

    def __init__(self) -> None:
        super().__init__("this connection has expired: remove it and make a new one")


# ── Shared on-disk primitives ──


@contextmanager
def locked(path: Path) -> Iterator[None]:
    """Hold an exclusive advisory lock for read-modify-write on *path*.

    Public because ``hooks.json`` (owned by the ``register_hook`` MCP tool)
    is mutated from the dashboard handlers too and must use the same lock
    discipline.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.parent / (path.name + ".lock")
    # Open non-truncating; see ``platform_compat.open_lock_file`` for why ``"w"``
    # loses the lock on Windows. Parent mkdir stays (the helper does
    # not create parent dirs).
    with platform_compat.open_lock_file(lock_path) as lock_fd:
        with platform_compat.flock_exclusive(lock_fd):
            yield


def write_json_atomic(path: Path, payload: Any) -> None:
    """Write *payload* as JSON to *path* atomically, owner-only.

    Call inside :func:`locked` so concurrent writers cannot lose updates.

    ``restrict_to_owner=True`` is the load-bearing argument here and is NOT a
    synonym for ``mode=0o600``: this store holds signing secrets, and on
    Windows a bare 0600 is a no-op, so the helper applies the owner-only DACL
    to the temp file BEFORE ANY PAYLOAD BYTE IS WRITTEN. Locking down after
    the write would leave a window where the secrets sit in a file carrying only
    the parent directory's inherited ACL. That ordering is
    :func:`atomic_write`'s documented contract rather than hand-rolled here,
    which also brings the Windows ``os.replace`` sharing-violation retry.

    Content is ``bytes`` rather than ``str`` on purpose: ``indent=2`` embeds
    newlines, and text mode would translate them to CRLF on Windows.
    """
    atomic_write(
        path,
        json.dumps(payload, indent=2).encode("utf-8"),
        fsync=True,
        restrict_to_owner=True,
    )


def _read_json(path: Path, default: Any) -> Any:
    """Read JSON from *path*; return *default* only when the file is absent.

    A file that exists but cannot be read or parsed is NOT treated as empty.
    Returning the default there meant the next write serialised that default
    over the top: a single corrupt byte, a truncated tail, or a transient EACCES
    silently destroyed every issued token, its signing secret, and the run
    history — and, because the kill switch shares the token file, silently
    re-enabled webhooks. Failing closed keeps the bytes on disk for an operator
    to inspect or restore, at the cost of erroring the surface until they do.
    """
    try:
        return loads_user_json(read_bytes_with_retry(path).decode("utf-8"))
    except FileNotFoundError:
        return default
    except (ValueError, OSError) as exc:
        logger.warning("webhook store unreadable (%s): %s", path, exc)
        raise WebhookStoreUnreadable(
            f"webhook store at {path.name} is unreadable; " "refusing to overwrite it"
        ) from exc


def sanitize_label(label: str) -> str:
    """Normalize a user-supplied token label; raise on empty/oversize."""
    cleaned = sanitize_string(str(label or "")).strip()
    if not cleaned:
        raise WebhookError("label is required")
    if len(cleaned) > LABEL_MAX_LEN:
        raise WebhookError(f"label exceeds {LABEL_MAX_LEN} chars")
    return cleaned


def _masked(text: str) -> str:
    """*text* with any credential, or link that carries one out, masked."""
    return redact_credentials(redact_exfiltration_urls(str(text or ""))[0])[0]


def hash_token(raw: str) -> str:
    """Return the sha256 hex digest persisted for *raw*."""
    return hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()


def _mint_secrets(require_signature: bool) -> tuple[str, str]:
    """A new bearer token and, when asked for, its signing secret (else ``""``)."""
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)[:TOKEN_ENTROPY_CHARS]
    if not require_signature:
        return raw, ""
    signing = SIGNING_SECRET_PREFIX + secrets.token_urlsafe(32)[:SIGNING_SECRET_ENTROPY_CHARS]
    return raw, signing


# ── Token store ──


def token_rows(raw: Any, name: str) -> list[dict[str, Any]]:
    """The token rows of a decoded token store, or refuse if the shape is not the
    one we wrote (:meth:`WebhookTokenStore._load` explains why refusing matters).

    *raw* is what :func:`_read_json` returned for the file named *name*. Public so
    a read-only view (``automations_inventory``) validates a store exactly as
    intake does, from its own single read.
    """
    if isinstance(raw, dict) and "tokens" not in raw:
        # No store yet, or a store that only carries the kill switch. Absent
        # is not malformed: there is nothing to lose by treating it as empty.
        return []
    entries = raw.get("tokens") if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        raise WebhookStoreUnreadable(
            f"webhook store at {name} holds a "
            f"{type(entries).__name__} where a list of tokens belongs; "
            "refusing to overwrite it"
        )
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("token_hash"):
            raise WebhookStoreUnreadable(
                f"webhook store at {name} holds a token row "
                "without a usable hash; refusing to overwrite it"
            )
    return list(entries)


def stored_switch(raw: Any) -> bool:
    """The kill switch a decoded token store holds; on when the key is absent.

    The stored value only: :meth:`WebhookTokenStore.is_switch_on` also applies
    the ``webhooks`` governance scope.
    """
    if not isinstance(raw, dict):
        return True
    return raw.get("enabled", True) is not False


def _stamp_or_none(value: Any) -> float | None:
    """A stored timestamp as a float, or None for an absent or malformed one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def next_cut(previous: Any) -> float:
    """A new ``cut_at``: now, or just after *previous* when the clock stepped back.

    A cut is told from the one before by its value alone, so no two may be the same.
    """
    return max(time.time(), (_stamp_or_none(previous) or 0.0) + 0.001)


def cut_mark(switched_off_at: Any, cut_at: Any) -> str:
    """The cuts of the switch and of one connection as one text.

    What was let in under another mark was let in before a cut. Compared for equality
    only: which of two times is later says nothing once a clock has stepped back.
    """
    return f"{_stamp_or_none(switched_off_at) or 0.0}/{_stamp_or_none(cut_at) or 0.0}"


def webhook_target(entry: dict[str, Any]) -> dict[str, str] | None:
    """The one place a stored token delivers to, or None for a token bound to none."""
    raw = entry.get("target")
    if not isinstance(raw, dict):
        return None
    return {key: str(raw.get(key) or "") for key in ("kind", "id", "label")}


def token_expired(entry: dict[str, Any], now: float) -> bool:
    """Whether a token made for a limited time has passed it.

    A present expiry this build cannot read counts as passed: the token was made
    to end, so it is never read as one that does not.
    """
    if entry.get("expires_at") is None:
        return False
    expires_at = _stamp_or_none(entry["expires_at"])
    return expires_at is None or now >= expires_at


def _previous_is_live(entry: dict[str, Any], now: float) -> bool:
    """Whether the value a rotation replaced still authenticates beside the new one."""
    until = _stamp_or_none(entry.get("previous_until"))
    return bool(entry.get("previous_hash")) and until is not None and now < until


def signing_secrets(entry: dict[str, Any], now: float | None = None) -> list[str]:
    """The secrets a request for *entry* may be signed with, the current one first."""
    secrets_ = [str(entry.get("signing_secret") or "")]
    if _previous_is_live(entry, time.time() if now is None else now):
        secrets_.append(str(entry.get("previous_signing_secret") or ""))
    return [value for value in secrets_ if value]


class WebhookTokenStore:
    """Multi-token store for inbound webhook bearer tokens (hashes only)."""

    def __init__(self, base_dir: Path | str | None = None) -> None:
        self._base = Path(base_dir) if base_dir is not None else config_dir()

    @property
    def path(self) -> Path:
        return self._base / SECRETS_DIRNAME / TOKENS_FILENAME

    # -- reads --

    def _load(self) -> list[dict[str, Any]]:
        """Stored token entries, or refuse if the shape is not the one we wrote.

        ``_read_json`` already fails closed on bytes it cannot parse. This is the
        same hazard one level up: JSON that parses fine but whose container is
        not a list, or whose rows are not credential rows, must not be filtered
        away silently — every caller that mutates the store (``mint``,
        ``revoke``, ``stamp_used``) writes the loaded list straight back, so the
        filtered-out rows would be deleted on the next write. That destroys issued
        credentials and their signing secrets, and because the kill switch lives
        in this same file it could also drop the disabled state. Refusing keeps
        the bytes on disk for an operator to inspect, at the cost of erroring the
        surface until they do.
        """
        return token_rows(_read_json(self.path, {}), self.path.name)

    def list_entries(self) -> list[dict[str, Any]]:
        """All stored entries, oldest first. Includes ``token_hash``."""
        return self._load()

    # -- kill switch --
    #
    # Separate from "are there any tokens": revoking every token is destructive
    # and not reversible, so an operator needs a way to shut the endpoint off
    # (incident response, a leaked token, a noisy integration) while keeping the
    # tokens and their history intact. Defaults to ON when the key is absent so
    # upgrading an install that already had ``hooks.webhook_token`` configured
    # does not silently break it — the endpoint is still closed unless a token
    # exists, so default-on does not widen the surface on a fresh install.

    def is_switch_on(self) -> bool:
        # The ``webhooks`` governance scope outranks the stored switch: a source the
        # policy refuses reads as off (in an LTS build, every source until a
        # policy names it -- RFC LTS edition, Red "Webhooks by source").
        if source_refusal(SOURCE_AGENT):
            return False
        return stored_switch(_read_json(self.path, {}))

    def set_switch(self, enabled: bool) -> bool:
        """Persist the kill switch. Returns the switch as it now reads.

        That is the stored value, except it reads as off while the ``webhooks``
        governance scope refuses :data:`SOURCE_AGENT`.
        """
        with locked(self.path):
            raw = _read_json(self.path, {})
            if isinstance(raw, dict):
                data: dict[str, Any] = raw
            elif isinstance(raw, list):
                # A bare list IS a valid store: ``_load`` reads the top-level
                # list as the token rows. Coercing it to ``{}`` here would write
                # back an empty token list and destroy every credential and
                # signing secret on disk — the exact loss WebhookStoreUnreadable
                # exists to prevent. Lift it into its canonical shape instead.
                data = {"tokens": raw}
            else:
                data = {}
            data["enabled"] = bool(enabled)
            if not enabled:
                data["cut_at"] = next_cut(data.get("cut_at"))
            data.setdefault("tokens", [])
            write_json_atomic(self.path, data)
        return bool(enabled) and not source_refusal(SOURCE_AGENT)

    def switched_off_at(self) -> float:
        """When the switch was last turned off; 0 when it never was."""
        raw = _read_json(self.path, {})
        return _stamp_or_none(raw.get("cut_at")) or 0.0 if isinstance(raw, dict) else 0.0

    def cut_marks(self) -> tuple[float, dict[str, float]]:
        """When the switch was last turned off, and each token cut off, by its id."""
        cuts = {str(e.get("id")): _stamp_or_none(e.get("cut_at")) or 0.0 for e in self._load()}
        return self.switched_off_at(), cuts

    @staticmethod
    def _public_entry(entry: dict[str, Any], *, legacy: bool = False) -> dict[str, Any]:
        """Build the explicit, secret-free source shape used by every response."""
        return {
            "id": entry.get("id", ""),
            "label": entry.get("label", ""),
            "display_prefix": entry.get("display_prefix", ""),
            "last4": entry.get("last4", ""),
            "created_at": float(entry.get("created_at") or 0.0),
            "last_used_at": entry.get("last_used_at"),
            "legacy": legacy,
            "require_signature": bool(entry.get("require_signature")),
            # Rows minted before source routing remain readable and preserve
            # their legacy caller-selected routing behavior.
            "agent": "" if webhook_target(entry) else str(entry.get("agent") or ""),
            "enabled": entry.get("enabled", True) is not False,
            # Set only on a token bound to one place (``webhook_connections``).
            "target": webhook_target(entry),
            "instruction": str(entry.get("instruction") or ""),
            "created_by": str(entry.get("created_by") or ""),
            "expires_at": _stamp_or_none(entry.get("expires_at")),
            "rotated_at": _stamp_or_none(entry.get("rotated_at")),
            "previous_until": (
                _stamp_or_none(entry.get("previous_until"))
                if _previous_is_live(entry, time.time())
                else None
            ),
        }

    def public_entries(self, legacy_token: str = "") -> list[dict[str, Any]]:
        """Entries safe to hand a dashboard client (no hash, no raw secret).

        A non-empty *legacy_token* is surfaced as a synthetic ``legacy``
        entry so setups still using ``hooks.webhook_token`` are visible.

        This is an allow-list, not a deny-list: the dict is rebuilt field by
        field, so ``token_hash`` and ``signing_secret`` cannot leak onto the
        read endpoint by someone later adding a field to the stored shape.
        """
        out: list[dict[str, Any]] = []
        if legacy_token:
            # Only the last 4 chars are surfaced: unlike minted tokens the
            # legacy value has no fixed public prefix, so echoing its head
            # would leak secret material to the dashboard.
            out.append(
                self._public_entry(
                    {
                        "id": LEGACY_TOKEN_ID,
                        "label": LEGACY_TOKEN_LABEL,
                        "display_prefix": "hooks.webhook_token",
                        "last4": legacy_token[-4:],
                        "created_at": 0.0,
                        "last_used_at": None,
                        # The config scalar has no signing secret to verify
                        # against, so it remains bearer-only on upgrade.
                        "require_signature": False,
                        "agent": "",
                        "enabled": True,
                    },
                    legacy=True,
                )
            )
        out.extend(self._public_entry(entry) for entry in self._load())
        return out

    def entry_for(self, token_id: str) -> dict[str, Any] | None:
        """Return the RAW stored entry for *token_id*, including its secret.

        Verifier-only accessor — the result carries ``signing_secret`` and
        ``token_hash``. Never hand it to a response; use
        :meth:`public_entries` for anything client-facing.
        """
        if not token_id:
            return None
        for entry in self._load():
            if str(entry.get("id", "")) == token_id:
                return entry
        return None

    def count(self) -> int:
        return len(self._load())

    # -- writes --

    def _write_tokens(self, entries: list[dict[str, Any]]) -> None:
        """Persist *entries* while preserving every other top-level key.

        The store file also carries the ``enabled`` kill switch, so writing
        ``{"tokens": [...]}`` wholesale would silently flip webhooks back on the
        next time a token was minted, revoked, or stamped. Callers must already
        hold the file lock.
        """
        raw = _read_json(self.path, {})
        data: dict[str, Any] = (
            {k: v for k, v in raw.items() if k != "tokens"} if isinstance(raw, dict) else {}
        )
        data["tokens"] = entries
        write_json_atomic(self.path, data)

    def create(
        self,
        label: str,
        require_signature: bool = True,
        agent: str = "",
        *,
        target: dict[str, str] | None = None,
        instruction: str = "",
        created_by: str = "",
        expires_at: float | None = None,
        max_for_creator: int | None = None,
    ) -> tuple[str, str, dict[str, Any]]:
        """Mint a token. Returns ``(raw_secret, signing_secret, public_entry)``.

        The raw bearer secret is never persisted and cannot be recovered later.
        The signing secret IS persisted (an HMAC verifier needs it) but is
        returned here so the create response can reveal it once; every read path
        strips it. ``signing_secret`` is ``""`` when *require_signature* is
        false — a caller that cannot compute an HMAC gets a bearer-only token.

        *target* binds the token to one place, and is stored as given: the caller
        has checked it (``webhook_connections.parse_target``). *max_for_creator*
        caps the live tokens *created_by* may hold. The words of an agent or an app
        (*created_by*) are kept with any credential in them masked: Settings and the
        Crew API show them.
        """
        if created_by:
            label, instruction = _masked(label), _masked(instruction)
        clean_label = sanitize_label(label)
        if not isinstance(agent, str):
            raise WebhookError("agent must be a string")
        clean_agent = agent.strip()
        raw, signing_secret = _mint_secrets(require_signature)
        now = time.time()
        entry = {
            "id": "wht_" + secrets.token_hex(3),
            "label": clean_label,
            "token_hash": hash_token(raw),
            "display_prefix": raw[: len(TOKEN_PREFIX) + 4],
            "last4": raw[-4:],
            "created_at": now,
            "last_used_at": None,
            "require_signature": bool(require_signature),
            "signing_secret": signing_secret,
            "agent": clean_agent,
            "enabled": True,
        }
        if target is not None:
            entry["target"] = dict(target)
            entry["agent"] = CONNECTION_AGENT
        if instruction:
            entry["instruction"] = instruction
        if created_by:
            entry["created_by"] = created_by
        if expires_at is not None:
            entry["expires_at"] = float(expires_at)
        path = self.path
        with locked(path):
            entries = [e for e in self._load() if not token_expired(e, now)]
            bound = target is not None
            limit = MAX_CONNECTIONS if bound else MAX_TOKENS
            if sum((webhook_target(e) is not None) == bound for e in entries) >= limit:
                raise WebhookError(f"token limit reached ({limit})")
            if max_for_creator is not None and created_by:
                if sum(e.get("created_by") == created_by for e in entries) >= max_for_creator:
                    raise WebhookError(f"token limit reached ({max_for_creator})")
            existing_ids = {e.get("id") for e in entries}
            while entry["id"] in existing_ids:
                entry["id"] = "wht_" + secrets.token_hex(3)
            entries.append(entry)
            self._write_tokens(entries)
        public = self._public_entry(entry)
        return raw, signing_secret, public

    def update(
        self,
        token_id: str,
        *,
        agent: str | None = None,
        enabled: bool | None = None,
        label: str | None = None,
        instruction: str | None = None,
    ) -> dict[str, Any] | None:
        """Update operator-owned source fields and return its public shape.

        Credentials and signing policy are intentionally absent: a new secret comes
        only from :meth:`rotate`, which reveals it once. Turning an expired token on
        raises :class:`WebhookTokenExpired`. A token with a target takes no *agent*: the
        reserved name it holds is what makes a version without targets refuse it.
        """
        if agent is not None and not isinstance(agent, str):
            raise WebhookError("agent must be a string")
        if enabled is not None and not isinstance(enabled, bool):
            raise WebhookError("enabled must be a boolean")
        clean_label = sanitize_label(label) if label is not None else None
        clean_agent = agent.strip() if agent is not None else None

        path = self.path
        updated: dict[str, Any] | None = None
        with locked(path):
            entries = self._load()
            for entry in entries:
                if entry.get("id") != token_id:
                    continue
                if enabled and token_expired(entry, time.time()):
                    raise WebhookTokenExpired
                if clean_agent is not None and webhook_target(entry):
                    raise WebhookError("a token with a target has no agent to change")
                if clean_label is not None:
                    entry["label"] = clean_label
                if clean_agent is not None:
                    entry["agent"] = clean_agent
                if enabled is not None:
                    entry["enabled"] = enabled
                if enabled is False:
                    entry["cut_at"] = next_cut(entry.get("cut_at"))
                if instruction is not None:
                    entry["instruction"] = instruction
                updated = entry
                break
            if updated is None:
                return None
            self._write_tokens(entries)
        return self._public_entry(updated)

    def rotate(
        self, token_id: str, *, overlap_seconds: float = 0
    ) -> tuple[str, str, dict[str, Any]] | None:
        """Replace *token_id*'s secrets. ``(raw, signing_secret, public)``, None when unknown.

        The id, label, place and history stay. The old values stop at once, or keep
        working for *overlap_seconds* so a caller can be moved over without a gap. A
        second rotation ends the first one's overlap: only one old value ever lives.
        An expired token raises :class:`WebhookTokenExpired`: a new secret would not
        make it work.
        """
        overlap = min(max(0.0, float(overlap_seconds)), float(ROTATE_OVERLAP_MAX_SECONDS))
        path = self.path
        with locked(path):
            entries = self._load()
            now = time.time()
            entry = next((e for e in entries if e.get("id") == token_id), None)
            if entry is None:
                return None
            if token_expired(entry, now):
                raise WebhookTokenExpired
            raw, signing_secret = _mint_secrets(bool(entry.get("require_signature")))
            for key in ("previous_hash", "previous_signing_secret", "previous_until"):
                entry.pop(key, None)
            if overlap:
                entry["previous_hash"] = entry["token_hash"]
                entry["previous_signing_secret"] = entry.get("signing_secret") or ""
                entry["previous_until"] = now + overlap
            entry["token_hash"] = hash_token(raw)
            entry["signing_secret"] = signing_secret
            entry["display_prefix"] = raw[: len(TOKEN_PREFIX) + 4]
            entry["last4"] = raw[-4:]
            entry["rotated_at"] = now
            if not overlap:
                # What was admitted before this must not run (``dashboard.webhook_queue``).
                entry["cut_at"] = next_cut(entry.get("cut_at"))
            self._write_tokens(entries)
        return raw, signing_secret, self._public_entry(entry)

    def delete(self, token_id: str) -> bool:
        """Remove the entry with *token_id*. False when unknown."""
        path = self.path
        with locked(path):
            entries = self._load()
            kept = [e for e in entries if e.get("id") != token_id]
            if len(kept) == len(entries):
                return False
            self._write_tokens(kept)
        return True

    def delete_by_creator(self, created_by: str) -> int:
        """Remove every entry *created_by* made; how many. ``""`` names no creator."""
        if not created_by or all(e.get("created_by") != created_by for e in self._load()):
            return 0  # nothing to write, so a store that does not exist is not created
        with locked(self.path):
            entries = self._load()
            kept = [e for e in entries if e.get("created_by") != created_by]
            if len(kept) != len(entries):
                self._write_tokens(kept)
        return len(entries) - len(kept)

    def stamp_used(self, token_id: str, when: float | None = None) -> None:
        """Record that *token_id* just authenticated a request."""
        path = self.path
        with locked(path):
            entries = self._load()
            touched = False
            for entry in entries:
                if entry.get("id") == token_id:
                    entry["last_used_at"] = when if when is not None else time.time()
                    touched = True
            if touched:
                self._write_tokens(entries)

    # -- verification --

    def verify(
        self,
        candidate: str,
        legacy_token: str = "",
        *,
        stamp_used: bool = True,
    ) -> str | None:
        """Return the id of the token matching *candidate*, else ``None``.

        Stored tokens are compared by sha256 digest with
        :func:`hmac.compare_digest`; the legacy config scalar is compared
        against the raw value it was configured with. A stored match normally
        stamps ``last_used_at`` before returning. Authentication flows that
        have a second factor (the webhook HMAC) pass ``stamp_used=False`` and
        stamp explicitly only after every factor has succeeded.
        """
        if not candidate:
            return None
        digest = hash_token(candidate).encode("ascii")
        now = time.time()
        for entry in self._load():
            if token_expired(entry, now):
                continue
            stored = [entry.get("token_hash", "")]
            if _previous_is_live(entry, now):
                stored.append(entry["previous_hash"])
            if any(
                hmac.compare_digest(str(value).encode("utf-8", "surrogatepass"), digest)
                for value in stored
            ):
                token_id = str(entry.get("id", ""))
                if stamp_used:
                    try:
                        self.stamp_used(token_id)
                    except OSError:
                        logger.warning("webhook token last_used_at stamp failed", exc_info=True)
                return token_id
        if legacy_token and hmac.compare_digest(
            candidate.encode("utf-8", "surrogatepass"),
            legacy_token.encode("utf-8", "surrogatepass"),
        ):
            return LEGACY_TOKEN_ID
        return None


# ── Request signing / verification ──
#
# Signed string is exactly ``f"{timestamp}.{raw_body}"`` over the bytes as
# received. Re-serialising a parsed body can never reproduce the caller's bytes
# (key order, separators, unicode escaping all differ), so the handler must read
# the raw body first and parse from it.
#
# The seen-signature set is deliberately in-memory and per-process: it closes
# the replay hole inside the ±window for the process that accepted the request,
# which is where a captured-request replay lands. Persisting it would put a disk
# write on every accepted call for no additional guarantee — the timestamp
# window is what bounds replay in absolute terms.

# signature hex -> time first accepted
_seen_signatures: dict[str, float] = {}
# Verification runs in asyncio.to_thread workers (the endpoint must not block the
# loop), so the eviction / membership-test / insertion below is a check-then-act
# across several threads. Without one lock over all three, two identical signed
# requests in flight at the same moment can both pass the membership test before
# either inserts, and both would start an agent turn — which is exactly the
# replay the set exists to prevent.
_seen_signatures_lock = threading.Lock()


def _expected_digest(secret: str, timestamp: str, body: bytes) -> str:
    """Hex HMAC-SHA256 of ``f"{timestamp}."`` + *body*, keyed with *secret*."""
    signed = timestamp.encode("utf-8") + b"." + body
    return hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()


def sign_payload(secret: str, timestamp: int | str, body: bytes) -> str:
    """Return the ``sha256=<hex>`` header value for *body* at *timestamp*.

    Used by the dashboard's own test-request probe and by callers writing
    integration code against this contract.
    """
    return SIGNATURE_SCHEME + _expected_digest(secret, str(timestamp), body)


def _remember_signature(signature: str, sent_at: float, now: float) -> bool | None:
    """Record *signature* as accepted.

    ``True`` recorded, ``False`` already seen (a replay), ``None`` the set is
    saturated with still-valid entries so nothing can be recorded safely.

    Entries are keyed on the SIGNED timestamp, not on when they were inserted,
    because that is what the window check compares against. ``verify_signature``
    accepts while ``abs(now - sent_at) <= SIGNATURE_WINDOW_SECONDS``, and the
    window is symmetric, so a future-dated timestamp stays acceptable for up to
    twice the window in wall-clock terms. Evicting on insertion age dropped such
    an entry while its own timestamp was still valid, which re-admitted the exact
    replay this set exists to refuse.
    """
    with _seen_signatures_lock:
        for key, stamped_at in list(_seen_signatures.items()):
            if now - stamped_at > SIGNATURE_WINDOW_SECONDS:
                _seen_signatures.pop(key, None)
        if signature in _seen_signatures:
            return False
        if len(_seen_signatures) >= SIGNATURE_SEEN_MAX:
            # Every entry is still inside its window, so there is nothing safe to
            # drop: evicting the oldest would forget a signature that the window
            # check still accepts, and the captured request behind it would be
            # admitted a second time. Refuse instead — replay protection is the
            # guarantee, and shedding load is the lesser failure. Reaching this
            # needs SIGNATURE_SEEN_MAX distinct signed calls inside one window.
            return None
        _seen_signatures[signature] = sent_at
        return True


def verify_signature(
    *,
    secret: str,
    timestamp: str | None,
    signature: str | None,
    body: bytes,
    now: float | None = None,
) -> str | None:
    """Verify an inbound request signature. ``None`` means accepted.

    Any other return value is one of the ``SIG_ERR_*`` strings naming the
    specific cause, suitable for both the 401 response body and the recorded
    run detail. Checks run in the documented order — headers present, timestamp
    parses and is inside the window, digest matches, signature not replayed —
    so the caller is told the first thing that is actually wrong.

    A signature is only added to the replay set once it has passed every other
    check, so a bad-digest flood cannot evict live entries.
    """
    stamp = time.time() if now is None else now
    if not secret:
        return SIG_ERR_NO_SECRET
    if not timestamp or not signature:
        return SIG_ERR_MISSING
    # The digest is recomputed over the timestamp EXACTLY as sent (modulo
    # surrounding whitespace), not over a re-rendered int, so a caller whose
    # integer rendering differs from Python's still verifies.
    sent_raw = str(timestamp).strip()
    # Bound the digit count BEFORE parsing. Python ints are arbitrary precision,
    # so a 309-digit timestamp parses happily and then raises OverflowError ("int
    # too large to convert to float") on the comparison against `stamp`, turning
    # an authenticated caller's bad header into a 500. A unix second needs 10
    # digits; the cap leaves generous room for a sign and far-future values while
    # keeping the value inside float range.
    if len(sent_raw.lstrip("+-")) > TIMESTAMP_MAX_DIGITS:
        return SIG_ERR_TIMESTAMP
    try:
        sent_at = int(sent_raw)
    except (TypeError, ValueError):
        return SIG_ERR_TIMESTAMP
    if abs(stamp - sent_at) > SIGNATURE_WINDOW_SECONDS:
        return SIG_ERR_WINDOW
    candidate = str(signature).strip()
    if not candidate.startswith(SIGNATURE_SCHEME):
        return SIG_ERR_MALFORMED
    provided = _replay_key(candidate)
    if not provided or any(c not in "0123456789abcdef" for c in provided):
        return SIG_ERR_MALFORMED
    expected = _expected_digest(secret, sent_raw, body)
    if not hmac.compare_digest(provided, expected):
        return SIG_ERR_MISMATCH
    remembered = _remember_signature(provided, float(sent_at), stamp)
    if remembered is None:
        return SIG_ERR_REPLAY_CAPACITY
    if not remembered:
        return SIG_ERR_REPLAY
    return None


def _replay_key(signature: str) -> str:
    """The replay-set key of a ``sha256=<hex>`` signature header: its lower-case hex."""
    return signature.strip()[len(SIGNATURE_SCHEME) :].lower()


def forget_signature(signature: str) -> None:
    """Drop *signature* (the header value) from the replay set.

    Only for a call whose own :func:`verify_signature` just accepted, and so
    recorded, that signature, and which the caller then refused before it started
    anything (a busy session key, no free capacity). Its sender's unchanged retry
    is then a first delivery rather than a replay. A call that started a run never
    forgets, so a replay of it is still refused.
    """
    if not signature:
        return
    with _seen_signatures_lock:
        _seen_signatures.pop(_replay_key(signature), None)


def _reset_signature_replay() -> None:
    """Test hook — the seen-signature set is process-global module state."""
    _seen_signatures.clear()


# ── Run history ring ──


class WebhookRunStore:
    """Bounded ring of the last :data:`MAX_RUNS` inbound-webhook runs."""

    def __init__(self, base_dir: Path | str | None = None) -> None:
        self._base = Path(base_dir) if base_dir is not None else config_dir()

    @property
    def path(self) -> Path:
        return self._base / RUNS_FILENAME

    def _load(self) -> list[dict[str, Any]]:
        """Rows as stored, filtered only for structural validity.

        Deliberately does NOT drop unknown outcomes. ``record`` rewrites whatever
        this returns, so filtering here made a write delete rows it merely failed
        to recognise — a row written by a build with more outcomes than this one
        (a downgrade, or a rolling deploy) was destroyed by the next recorded run.
        The client-facing filter belongs on the read that feeds the client, which
        is :meth:`list_runs`.
        """
        raw = _read_json(self.path, {})
        runs = raw.get("runs") if isinstance(raw, dict) else raw
        if not isinstance(runs, list):
            return []
        return [r for r in runs if isinstance(r, dict)]

    def list_runs(self) -> list[dict[str, Any]]:
        """Recorded runs, newest first, excluding outcomes this build cannot render.

        The dashboard indexes its label/badge table by outcome, so an unknown
        value arrives as a missing entry and takes the whole page down with its
        error boundary. Skipping the row costs one line of history; letting it
        through costs the page. This is a display filter only — the row stays on
        disk, and ``record`` preserves it.
        """
        return [r for r in self._load() if r.get("outcome") in VALID_OUTCOMES]

    def latest_turn(self, session_key: str, token_id: str) -> dict[str, Any] | None:
        """The newest finished turn *token_id* started under *session_key*, or ``None``.

        Another source's run answers ``None`` exactly as an unknown key does, so a
        token cannot learn whether some other caller used that key.
        """
        for run in self.list_runs():
            if (
                run.get("outcome") in TURN_OUTCOMES
                and run.get("session_key") == session_key
                and run.get("token_id") == token_id
            ):
                return run
        return None

    def record(
        self,
        *,
        outcome: str,
        hook_id: str | None = None,
        session_key: str | None = None,
        name: str = "",
        started_at: float | None = None,
        duration_ms: int = 0,
        result_chars: int = 0,
        token_id: str | None = None,
        delivered: bool = False,
        detail: str = "",
        missing_servers: tuple[str, ...] = (),
        counted: bool = False,
    ) -> dict[str, Any]:
        """Append a run record, evicting the oldest beyond :data:`MAX_RUNS`.

        *counted* says the caller already counted this request, under a refusal member
        finer than *outcome*, so the row adds nothing to the series.
        """
        if outcome not in VALID_OUTCOMES:
            raise WebhookError(f"unknown outcome: {outcome}")
        record = {
            "id": "run_" + secrets.token_hex(6),
            "hook_id": hook_id,
            "session_key": session_key,
            "name": name,
            "outcome": outcome,
            "started_at": float(started_at if started_at is not None else time.time()),
            "duration_ms": int(duration_ms),
            "result_chars": int(result_chars),
            "token_id": token_id,
            "delivered": bool(delivered),
            "detail": detail,
            "missing_servers": list(missing_servers),
        }
        path = self.path
        try:
            with locked(path):
                runs = self._load()
                runs.insert(0, record)
                write_json_atomic(path, {"runs": runs[:MAX_RUNS]})
        except (OSError, WebhookStoreUnreadable):
            # History is diagnostics — never fail a webhook run over it. That
            # covers an unreadable history file as well as a failed write: the
            # read now refuses rather than reporting an empty store, and letting
            # that refusal escape would turn rejection responses into 500s and
            # drop completed turn output on the delivery path. The file is left
            # untouched either way, which is the point of the refusal.
            logger.warning("webhook run history write failed", exc_info=True)
        # One call to this method is one recorded run, so counting here cannot
        # double-count a run that is also delivered or also retried. It is NOT
        # the whole population of the series: the endpoint turns some requests
        # away before a run exists, and those call :func:`count_request`
        # directly with a refusal member.
        #
        # Outside the try, and deliberately not conditional on the write landing:
        # the series counts the DECISION, not the history row, and the decision
        # was made whether or not the ring could persist it.
        if not counted:
            count_request(outcome)
        return record


# ── Accessors (constructed per call so tests can repoint config_dir) ──


def token_store() -> WebhookTokenStore:
    return WebhookTokenStore()


def run_store() -> WebhookRunStore:
    return WebhookRunStore()


# ── Failed-auth throttle ──
#
# ``/api/hooks/agent`` is reachable by external callers (it sits on the
# token_auth bypass list because it authenticates itself), so an unauthenticated
# attempt costs an attacker nothing. A valid token authorizes a real agent turn
# with full tool access, so repeated failures from one source are slowed down
# rather than answered at line rate.
#
# Deliberately in-memory and per-process: this is an abuse damper, not a
# security boundary — the boundary is the 190-bit token compared with
# hmac.compare_digest. Persisting it would add a disk write to every rejected
# request, which is the opposite of what a flood needs.
_AUTH_FAIL_LIMIT = 10  # failures per source within the window
_AUTH_FAIL_WINDOW = 60.0  # seconds
_AUTH_FAIL_BLOCK = 300.0  # how long a tripped source stays blocked
_AUTH_FAIL_MAX_SOURCES = 1024  # bound the dict so a spoofed-IP flood cannot grow it

# source -> (failure count, window start, blocked-until)
_auth_failures: dict[str, tuple[int, float, float]] = {}


def auth_throttle_blocked(source: str, now: float | None = None) -> bool:
    """True when *source* has failed auth too often and is still in its block."""
    now = time.time() if now is None else now
    entry = _auth_failures.get(source)
    if not entry:
        return False
    _count, _started, blocked_until = entry
    return blocked_until > now


def record_auth_failure(source: str, now: float | None = None) -> bool:
    """Record one failed auth for *source*; return True if it is now blocked."""
    now = time.time() if now is None else now
    if len(_auth_failures) >= _AUTH_FAIL_MAX_SOURCES:
        # Drop entries whose window and block have both lapsed. If everything is
        # live, drop the oldest window so the dict stays bounded either way.
        stale = [
            k
            for k, (_c, started, blocked) in _auth_failures.items()
            if blocked <= now and started + _AUTH_FAIL_WINDOW <= now
        ]
        for k in stale:
            _auth_failures.pop(k, None)
        if len(_auth_failures) >= _AUTH_FAIL_MAX_SOURCES:
            oldest = min(_auth_failures, key=lambda k: _auth_failures[k][1])
            _auth_failures.pop(oldest, None)

    count, started, blocked_until = _auth_failures.get(source, (0, now, 0.0))
    if now - started > _AUTH_FAIL_WINDOW:
        count, started = 0, now  # window rolled over
    count += 1
    if count >= _AUTH_FAIL_LIMIT:
        blocked_until = now + _AUTH_FAIL_BLOCK
        count, started = 0, now
    _auth_failures[source] = (count, started, blocked_until)
    return blocked_until > now


def record_auth_success(source: str) -> None:
    """Clear a source's failure state after a valid token authenticates."""
    _auth_failures.pop(source, None)


def _reset_auth_throttle() -> None:
    """Test hook — the throttle is process-global module state."""
    _auth_failures.clear()


# ── Context freshness (single source of truth) ──


def context_freshness(registered_at: float | None, now: float | None = None) -> str:
    """Classify a registered context's age into a freshness tier.

    ``fresh`` (<= 1h) is injected verbatim, ``stale`` (<= 24h) is injected
    with a staleness banner, ``expired`` (> 24h, or unknown age) is
    dropped entirely. Callers must not re-derive these thresholds — the
    UI badge and the injection path share this function so they cannot
    disagree.
    """
    if not registered_at:
        return FRESHNESS_EXPIRED
    age = (now if now is not None else time.time()) - float(registered_at)
    if age < 0:
        age = 0.0  # clock skew / future stamp — treat as brand new
    if age > STALE_MAX_SECONDS:
        return FRESHNESS_EXPIRED
    if age > FRESH_MAX_SECONDS:
        return FRESHNESS_STALE
    return FRESHNESS_FRESH


def resolve_context(entry: Any, now: float | None = None) -> tuple[str, str]:
    """Return ``(freshness, injectable_text)`` for a ``hooks.json`` entry.

    *entry* is the raw JSON value; anything that is not a dict with a
    non-empty summary resolves to ``(expired, "")``. The returned text is
    exactly what the agent receives, banner included.
    """
    if not isinstance(entry, dict):
        return FRESHNESS_EXPIRED, ""
    ctx = entry.get("context_summary", "") or entry.get("summary", "")
    if not isinstance(ctx, str) or not ctx:
        return FRESHNESS_EXPIRED, ""
    try:
        registered = float(entry.get("registered_at", 0) or 0)
    except (TypeError, ValueError):
        return FRESHNESS_EXPIRED, ""
    freshness = context_freshness(registered, now)
    if freshness == FRESHNESS_EXPIRED:
        return freshness, ""
    if freshness == FRESHNESS_STALE:
        age_hours = ((now if now is not None else time.time()) - registered) / 3600
        return freshness, f"[Context from {age_hours:.0f}h ago — may be outdated]\n{ctx}"
    return freshness, ctx
