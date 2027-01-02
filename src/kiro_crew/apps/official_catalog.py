"""Fetch the official app catalog and annotate registry rows with it.

WHAT THIS IS. The catalog at ``apps.crew.kiro.dev`` is the list Kiro Crew
publishes, delivered as a document rather than baked into the wheel. The bundled
``app-registry.json`` answers the same question offline -- it is the seed -- so
both carry ``provenance: "official"``; see ``_apply_trust_fields``.

WHAT THIS IS NOT, YET. Three deliberate omissions, each a fail-closed gate here
rather than an ignored field, so the first time one matters it surfaces loudly
instead of degrading silently:

- **No signature verification.** The catalog is KMS-signed and a ``.sig`` sidecar
  is published beside it, but nothing here checks it. Trust is therefore TLS to
  our own domain -- the same basis on which the installer already fetches the
  CLI wheel, not a new low, but strictly less than the signature would give. The
  consequence is enforced below: a curated author does NOT mint the verified
  mark while this is true.
- **No tombstone resolution.** ``removed`` / ``reinstated`` carry withdrawal
  history with date precedence and a fail-closed tie rule. Implementing half of
  that would be worse than not implementing it, so a document carrying either
  list non-empty is REFUSED outright and the client falls back to the seed. A
  withdrawn app must never be rendered because we skipped the mechanism that
  withdraws it.
- **Storefront-only inventory.** ``list_catalog_rows`` maps the published list's
  display fields and the explicit session approval disclosure into storefront
  rows. It emits no clone coordinates and no ``origin``, because
  the catalog is trusted only as far as TLS, and a non-builtin row never mints
  the verified badge. Install coordinates come from ``inventory``, materialised
  ONLY from a fresh fetch (``fetch_inventory_entries``) and never from the cache,
  so ``list_catalog_apps`` keeps a ``git`` row that either the seed, an external
  registry, or the catalog's own pins can install.
"""

from __future__ import annotations

import contextlib
import contextvars
import http.client
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from kiro_crew.apps.browser_sdk import GRANT_FAMILY as BROWSER_KEY
from kiro_crew.apps.browser_sdk import declared_verbs as declared_browser_verbs
from kiro_crew.apps.builtin_adoption_pins import AdoptionPin, adoption_pin
from kiro_crew.apps.chat_launch import MANIFEST_KEY as CHAT_LAUNCH_KEY
from kiro_crew.apps.chat_launch import parse_chat_launch
from kiro_crew.apps.desktop_capabilities import GRANT_FAMILY as DESKTOP_CAPABILITIES_KEY
from kiro_crew.apps.desktop_capabilities import declared_capabilities
from kiro_crew.apps.manifest import KEBAB_RE, app_name_error
from kiro_crew.apps.store_links import sanitize_links
from kiro_crew.apps.user_session_reach import GRANT_FAMILY as USER_SESSION_REACH_KEY
from kiro_crew.apps.user_session_reach import declared_verbs
from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.config.loader import config_dir

logger = logging.getLogger(__name__)

#: Documented in the KiroCrewApps repo's docs/distribution.md and printed by
#: its publish workflow. Trailing slash matters: refs are resolved against it.
OFFICIAL_CATALOG_BASE = "https://apps.crew.kiro.dev/"
OFFICIAL_CATALOG_URL = f"{OFFICIAL_CATALOG_BASE}official-registry.json"

#: The only schemaVersion this code understands. An unknown major is refused
#: rather than best-guessed: the document's meaning is what changed, and a
#: client that keeps reading the fields it recognises is a client that acts on a
#: contract it does not know.
SUPPORTED_SCHEMA_VERSION = 1

CACHE_TTL = 60 * 60
#: How long a FAILED fetch is remembered. Without this, an outage at
#: ``apps.crew.kiro.dev`` costs every ``GET /api/apps/registry`` a fresh attempt
#: and up to ``FETCH_TIMEOUT`` seconds of wall clock, for as long as the outage
#: lasts -- so the store's own page load inherits the CDN's downtime, which is
#: not the "degrade to the seed" this module promises. Much shorter than the
#: success TTL on purpose: the cost of forgetting too early is one retry, and the
#: cost of remembering too long is a store that stays stale after the CDN is back.
FAILURE_TTL = 60
FETCH_TIMEOUT = 10
#: How many times one logical fetch may touch the wire. A single truncated or
#: reset response is a TRANSIENT fault -- a relay that drops the tail of the
#: stream as the server closes the connection does it to a sizeable fraction of
#: fetches -- so it is worth another cheap attempt before the failure is
#: remembered for ``FAILURE_TTL`` and every reader inherits it.
FETCH_ATTEMPTS = 3
#: Seconds to wait before attempt *n* is ``FETCH_RETRY_PAUSE * (n - 1)``: short,
#: growing, and never a substitute for the caller-side FAILURE_TTL back-off.
FETCH_RETRY_PAUSE = 0.25
#: Escape hatch for tests and CI, mirroring ``KIROCREW_SKIP_MODEL_DOWNLOAD``: a
#: test rig's store must never reach the published documents' origin. Set to
#: ``"1"`` it makes every document read as unreachable, so the store degrades to
#: the bundled seed exactly as it does offline, and the seed listing's per-row
#: manifest clone is skipped as well (``registry_pipeline.manifests``). It is a
#: gate on the fetch, never a redirect: nothing here lets the origin be replaced,
#: which is the change that would turn a URL into a file read or a spoofed
#: catalog. The E2E harness gateway sets it because ``GET /api/apps/registry``
#: otherwise pays an uncached HTTPS round trip per listing
#: (``fetch_inventory_entries`` is deliberately uncached) bounded only by
#: ``FETCH_TIMEOUT``, which is also the browser specs' ready budget.
SKIP_FETCH_ENV = "KIROCREW_SKIP_APP_STORE_FETCH"
#: A catalog of a few dozen apps is tens of kilobytes. The cap is not about disk
#: but about not reading an unbounded body into memory from a host we do not
#: control at parse time.
MAX_BYTES = 4 * 1024 * 1024


def store_fetch_skipped() -> bool:
    """Whether :data:`SKIP_FETCH_ENV` holds the store off the network."""
    return os.environ.get(SKIP_FETCH_ENV) == "1"


def _cache_path() -> Path:
    return config_dir() / "cache" / "official-catalog.json"


def _failure_path() -> Path:
    """The failure memory, BESIDE the document so a failed fetch never replaces it."""
    return _cache_path().with_suffix(".failed.json")


#: The failure memory's content. No catalog document carries this key, so a
#: document file holding it reads as no document.
_FAILED_KEY = "_fetchFailedAt"


def _read_cache() -> dict[str, Any] | None:
    """Return the cached document, or None when there is no fresh one.

    The failure memory is a separate question (:func:`_failed_recently`): a
    fetch that failed a moment ago must not hide a document that is still fresh.
    """
    path = _cache_path()
    try:
        if not path.is_file():
            return None
        age = time.time() - path.stat().st_mtime
        data = json.loads(read_bytes_with_retry(path).decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or _FAILED_KEY in data:
        return None
    return data if age <= CACHE_TTL else None


def _failed_recently() -> bool:
    """Whether a fetch failed within ``FAILURE_TTL``, read from the memory's mtime."""
    try:
        return time.time() - _failure_path().stat().st_mtime <= FAILURE_TTL
    except OSError:
        return False


def _write_cache(doc: dict[str, Any]) -> None:
    path = _cache_path()
    try:
        atomic_write(path, json.dumps(doc))
    except OSError:
        logger.debug("could not cache the official catalog", exc_info=True)


def _write_failure() -> None:
    """Remember that the fetch just failed, so the next caller does not wait again."""
    try:
        atomic_write(_failure_path(), json.dumps({_FAILED_KEY: time.time()}))
    except OSError:
        logger.debug("could not record the official catalog fetch failure", exc_info=True)


def forget_cache() -> None:
    """Drop the cached document AND any failure memory, so the next read re-fetches.

    The server half of the store's manual refresh: deleting both files clears a
    stale document (``CACHE_TTL`` not yet expired) and the ``_fetchFailedAt``
    memory (``FAILURE_TTL`` back-off). It never fetches anything itself -- the
    caller's next read pays the fetch, so a refresh that cannot reach the CDN
    degrades exactly like a cold start rather than inventing a third failure mode.
    """
    for path in (_cache_path(), _failure_path()):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.debug("could not drop the official catalog cache", exc_info=True)


def cached_entries(*, checked: bool = False) -> tuple[list[dict[str, Any]], float | None]:
    """The cached document's entries and when that cache was written, no fetch.

    ``([], None)`` when there is no usable cache, so a caller reads a cold start
    as "the catalog has not been consulted" rather than "the shelf is empty".
    The timestamp is the cache file's mtime, which is what lets a caller publish
    how old its answer is instead of implying it is current.

    ``CACHE_TTL`` is deliberately not applied. A caller that cannot fetch has a
    stale answer or no answer, and the mtime returned beside the entries is what
    makes the staleness visible rather than silent -- whereas dropping the
    entries past an hour would leave a surface with nothing to show and no way
    to say why. Readers that must not act on a stale shelf use ``_read_cache``,
    which does enforce it.

    Deliberately does NOT go through ``_envelope_error``: a refused envelope
    (unknown schema, a non-empty tombstone list) must not yield entries, and the
    two readers that materialise rows already enforce that. This reader is for
    annotating a row that exists ANYWAY -- the ``apps`` list is filtered to
    well-formed, named entries and nothing more.

    **Never a source of install coordinates.** The cache lives under the data
    home and is agent-writable, so a planted entry here could carry any field it
    likes. That is the reason this module materialises install coordinates only
    from a fresh fetch (``fetch_inventory_entries``), and this function does not
    widen that: use it for display facts about an app the caller already knows
    is installed, where a planted value costs a wrong label and no more.

    *checked* applies the store's own envelope rules (:func:`_envelope_error`) first: a
    document the store refused (an unknown schema, a tombstone list) is no usable cache.
    Its one caller, the app-event gate (``store_origin._event_store_listing``), lets a
    listing here (or its silence, under a stamp newer than the install) decide whether
    an app's events count under its public name or are deleted as private. A planted
    entry there costs more than a label: that gate resists an app's sandbox, not the
    agent (its ``shortcut:``), and must not be read as wider than that.
    """
    path = _cache_path()
    try:
        if not path.is_file():
            return [], None
        mtime = path.stat().st_mtime
        data = json.loads(read_bytes_with_retry(path).decode("utf-8"))
    except (OSError, ValueError):
        return [], None
    if not isinstance(data, dict) or _FAILED_KEY in data:
        return [], None
    if checked and _envelope_error(data) is not None:
        return [], None  # a document the store refused says nothing, listed or not
    apps = data.get("apps")
    if not isinstance(apps, list):
        return [], mtime
    return [a for a in apps if isinstance(a, dict) and isinstance(a.get("name"), str)], mtime


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Refuse to follow a redirect instead of quietly changing origin.

    `urlopen` follows 3xx automatically, and `HTTPRedirectHandler` permits
    `http` as a target — so a `302` to `http://127.0.0.1/...` is followed, and
    the gateway makes an unauthenticated request to a service on the user's own
    machine on behalf of a remote document. The scheme guard in
    `_https_request` cannot see that: it validates the URL we ASK for, not the
    one we end up at.

    This module's entire trust basis is "TLS to our own domain". A redirect off
    that domain contradicts the premise whether it is hostile or a CDN
    misconfiguration, so a 3xx is a fetch failure and the caller renders the
    seed.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        raise urllib.error.HTTPError(
            req.full_url, code, f"refusing to follow a redirect to {newurl!r}", headers, fp
        )


def _open_catalog(req: urllib.request.Request) -> Any:
    """Open *req* with redirects refused. THE seam the fetch goes through.

    A named function rather than an inline `urlopen`, because tests must be able
    to intercept the network at a place that cannot drift: patching
    `urllib.request.urlopen` does not survive this module switching to an opener:
    such tests silently stop intercepting anything and make real requests to the
    live CDN. A seam that belongs to this module cannot be bypassed by changing
    how this module calls out.

    The opener is built per call: an opener is mutable shared state, and one
    built at import time is something any other import can reach in and
    reconfigure.
    """
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
    return urllib.request.build_opener(_NoRedirects).open(req, timeout=FETCH_TIMEOUT)


def _https_request(url: str) -> urllib.request.Request:
    """Build the catalog GET, refusing any scheme but https.

    ``urllib`` honours ``file://``, so the scheme is asserted at the one place a
    URL turns into a fetch rather than trusted from whoever supplied it. Today
    the only caller passes a module constant; the guard is here so that stays
    true if a future caller passes something configurable, which is exactly the
    change that would otherwise turn this into a file read.
    """
    scheme = urllib.parse.urlsplit(url).scheme
    if scheme != "https":
        raise ValueError(f"the catalog URL must be https, not {scheme!r}")
    return urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})


def _is_transient(exc: BaseException) -> bool:
    """True for the faults a second attempt can cure: the connection was cut.

    Only a reset/disconnect (``RemoteDisconnected`` is a ``ConnectionResetError``)
    or a chunked body that ended mid-chunk (``IncompleteRead``) qualifies. A
    timeout or a refused connection is what a DEAD origin looks like, and
    retrying it would multiply the wait every store load pays during an outage.
    ``urlopen`` wraps socket errors in ``URLError``, so its ``reason`` is what is
    classified.
    """
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        return isinstance(reason, ConnectionResetError)
    return isinstance(exc, (ConnectionResetError, http.client.IncompleteRead))


def _declared_length(declared: object) -> int | None:
    """The ``Content-Length`` the origin declared, or None when it gives none usable.

    The header is whatever the origin sends, so a bad value is "no declared
    length" -- like a missing header -- never an exception that escapes
    :func:`fetch_document`'s contract. ``str.isdecimal`` not ``str.isdigit``:
    ``'²'.isdigit()`` is True while ``int('²')`` raises. ``int`` can still raise
    on an isdecimal string past CPython's integer-string digit limit (4300
    digits), so the conversion is guarded too.
    """
    if not isinstance(declared, str) or not declared.isdecimal():
        return None
    try:
        return int(declared)
    except ValueError:
        return None


def fetch_document(url: str) -> dict[str, Any] | None:
    """GET one JSON document from the catalog origin. Returns None on any failure.

    Takes the URL because a second document (``editorial.json``) is served from
    the same origin under the same trust basis, and the guards below -- https
    only, redirects refused, a byte cap before decode, and the exception family
    that a narrower tuple lets escape -- are security behaviour that must not
    drift into a second copy. The scheme guard is what keeps this general form
    from becoming a file read if a caller ever passes something configurable.

    Every failure is a degradation rather than an error: each caller has a
    working answer without the document.

    A transient fault -- a reset connection, or a body shorter than its declared
    ``Content-Length`` -- is retried (:data:`FETCH_ATTEMPTS`) with a short
    back-off before the failure is reported. Everything else is not retried: a
    timeout or refused connection (a dead origin must not cost several
    timeouts), an HTTP error status, an oversized document, or a complete body
    that is not JSON.

    Checked BEFORE the seam, not inside it: ``_open_catalog`` is what tests
    intercept, and a skip that reached it would be indistinguishable from a
    fetch that did.
    """
    if store_fetch_skipped():
        logger.info("%s=1 — not fetching %s", SKIP_FETCH_ENV, url)
        return None
    raw: bytes | None = None
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        if attempt > 1:
            time.sleep(FETCH_RETRY_PAUSE * (attempt - 1))
        try:
            req = _https_request(url)
            with _open_catalog(req) as resp:
                if resp.status != 200:
                    logger.info("%s returned HTTP %s", url, resp.status)
                    return None
                body = resp.read(MAX_BYTES + 1)
                headers = getattr(resp, "headers", None)
                declared = headers.get("Content-Length") if headers is not None else None
        # `build_opener` raises `HTTPError` for every 4xx/5xx and for a refused
        # redirect, so this -- not the status check above -- is where a server
        # that ANSWERED lands. It is a `URLError` subclass, so it must be caught
        # first: a second request would get the same answer.
        except urllib.error.HTTPError as exc:
            logger.info("%s returned HTTP %s", url, exc.code)
            return None
        # `HTTPException` is the family, not a courtesy addition to the tuple. It is
        # NOT an OSError subclass, so `IncompleteRead` (a truncated chunked body),
        # `BadStatusLine`, `LineTooLong`, `InvalidURL`, `UnknownProtocol` and the
        # `ImproperConnectionState` pair all escape a tuple that lists only
        # URLError/OSError. `RemoteDisconnected` is the misleading one: it happens to
        # be caught because it also inherits `ConnectionResetError`, which is what
        # makes the gap look narrower than it is.
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            OSError,
            ValueError,
        ) as exc:
            logger.info("could not fetch %s (attempt %d/%d): %s", url, attempt, FETCH_ATTEMPTS, exc)
            if _is_transient(exc):
                continue
            return None
        # Oversized first: a document over the cap that declares its true length
        # is ALSO shorter than `Content-Length` after the capped read, and must
        # not be mistaken for a truncation and downloaded again.
        if len(body) > MAX_BYTES:
            raw = body
            break
        # `HTTPResponse.read(amt)` is a SIZED read: a relay that drops the tail of
        # the stream as the server closes the connection returns a SHORT body
        # without raising `IncompleteRead` -- observed at 8,463 of a declared
        # 23,349 bytes. The mismatch, not the JSON error a truncated document
        # decodes into, is what a truncated response looks like, and it is
        # transient, so it earns a retry before the failure is remembered.
        expected = _declared_length(declared)
        if expected is not None and len(body) < expected:
            logger.warning(
                "truncated response from %s (got %d of %d bytes; attempt %d/%d)",
                url,
                len(body),
                expected,
                attempt,
                FETCH_ATTEMPTS,
            )
            continue
        raw = body
        break
    if raw is None:
        return None
    if len(raw) > MAX_BYTES:
        logger.warning("%s exceeds %d bytes; ignoring it", url, MAX_BYTES)
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("%s is not valid JSON: %s", url, exc)
        return None
    return doc if isinstance(doc, dict) else None


def _download() -> dict[str, Any] | None:
    """Fetch THIS module's document. The registry's own call into the seam."""
    return fetch_document(OFFICIAL_CATALOG_URL)


def load_official_catalog(fetcher: Any = None) -> list[dict[str, Any]]:
    """Return the catalog's entries, or an empty list if it is unusable.

    *fetcher* is injected by tests. Empty is always a safe answer: the store
    renders the seed index and the built-ins discovered from disk, which is what
    it did before this module existed.
    """
    doc = _read_cache()
    if doc is None and _failed_recently():
        # Answer from the seed WITHOUT another attempt -- the point of remembering
        # the failure is not paying its timeout again.
        return []
    if doc is None:
        doc = (fetcher or _download)()
        if doc is None:
            _write_failure()
        else:
            _write_cache(doc)
    if doc is None:
        return []

    # One rulebook, two reporting styles: this reader logs and degrades to `[]` so the
    # store still renders, while `fetch_inventory_entries` raises so a caller cannot
    # mistake a bad envelope for "no such app". What makes an envelope bad is stated once,
    # in `_envelope_error` -- spelled twice, a schema bump or a new tombstone key updated
    # here would silently weaken the other reader.
    problem = _envelope_error(doc)
    if problem is not None:
        logger.warning("ignoring the official catalog: %s", problem)
        return []
    return [a for a in doc["apps"] if isinstance(a, dict) and isinstance(a.get("name"), str)]


#: Mirrors `ASSET_REF_PATTERN` in the catalog's publisher: a ref is a PATH, never
#: a URL. Checking for `"://"` is not enough -- `javascript:alert(1)` and
#: `data:image/svg+xml,…` carry no slashes after the colon, so a substring test
#: passes them and they get concatenated onto the base URL. Accepting exactly
#: what the publisher is allowed to emit is the useful symmetry.
_REF_RE = re.compile(
    r"^(?![a-zA-Z][a-zA-Z0-9+.-]*:)(?!//)(?!.*(?:^|/)\.\.(?:/|$))/?[A-Za-z0-9_./-]+$"
)


def _resolve_ref(ref: Any) -> str:
    """Turn a published asset ref into something a browser can load.

    An absolute ref is a built-in's client-local path and is already correct. A
    relative one is catalog-relative, so it resolves against the catalog base --
    NOT against the app's repository, which is the whole point of the catalog
    hosting the bytes. Anything that is not a plain path is dropped: the ref
    contract forbids a URL, and honouring one would let the document choose a
    host for an ``<img>``.
    """
    if not isinstance(ref, str) or not _REF_RE.match(ref):
        return ""
    if ref.startswith("/"):
        return ref
    return OFFICIAL_CATALOG_BASE + ref


def _resolve_ref_list(refs: Any) -> list[str]:
    """Resolve a published LIST of asset refs, dropping every unusable one.

    For ``screenshotRefs``. Each member goes through :func:`_resolve_ref`, so a
    member that is the wrong type, carries a scheme, or tries to traverse is
    dropped -- the same rule the scalar refs already enforce, applied per entry.

    The absent case and the unreadable case are kept DISTINCT, which is the
    whole reason this returns a list and the caller sets the field on a truthy
    result. A non-``list`` input (absent, or a hostile non-list type) answers
    ``[]``, and a list whose every member is unusable also answers ``[]`` -- so
    the caller leaves the field UNSET in both, and "no screenshots" never
    renders as a present-but-empty gallery. A dropped member is a swallowed
    miss on purpose: the alternative is emitting a ref this client already knows
    a browser cannot load, which is the guaranteed-404 ``<img>`` this module
    exists to avoid. Order is preserved for the members that survive; a catalog
    screenshot list is not index-paired with anything, so dropping one shifts
    only its own position.

    ``list`` specifically, not any iterable: a bare ``str`` is iterable and
    would resolve one ref per character.
    """
    if not isinstance(refs, list):
        return []
    return [resolved for ref in refs if (resolved := _resolve_ref(ref))]


def _curated_str(value: Any) -> str:
    """A curated display string, or ``""`` for anything that is not one.

    Every field below arrives from a document fetched over the network, so its
    TYPE is as untrusted as its content. A wrong type is not hypothetical
    tidiness: unguarded, ``{"tags": 5}`` reaches ``list(5)`` and turns one
    malformed entry into an HTTP 500 for the whole store, and a non-string
    ``displayName`` reaches the browser to be sorted and lowercased there.
    Returning ``""`` collapses both into the falsy case the callers already
    handle, so a bad field degrades that field and nothing else.
    """
    return value if isinstance(value, str) else ""


def _curated_tags(value: Any) -> list[str]:
    """The curated tag list, keeping only the string members.

    A ``list`` is required rather than any iterable: a bare ``str`` is iterable
    and would silently become one tag per character.
    """
    if not isinstance(value, list):
        return []
    return [t for t in value if isinstance(t, str)]


def _curated_links(entry: dict[str, Any]) -> list[dict[str, str]]:
    """The entry's store-page ``links``, checked by the same rule as ``app.json``."""
    if "links" not in entry:
        return []
    return sanitize_links(entry["links"], app_name=_curated_str(entry.get("name")))


#: The permissions the trust prompt names before install, each a literal ``true``.
_DISCLOSED_PERMISSIONS = (
    "sessionApproval",
    "workerAutoApprove",
    "chatSlots",
    "hiddenSessions",
    "webhookSource",
    "mcpInventory",
    "sandboxedChildren",
    "members",
    "unattended",
    "slack",
    "pods",
    "pullRequests",
    "hosts",
    "webhookConnections",
)


def _disclosed_permissions_manifest(entry: dict[str, Any]) -> dict[str, Any] | None:
    """:func:`_disclosed_grants`, plus the ``ownerActions`` rows the trust prompt lists.

    Each row is ``{kind, performer, words, risk, entry}``
    (``owner_actions_manifest.disclosed``): who does it, what it does and its class,
    which says whether "Trust all tools" answers it.
    """
    disclosed = _disclosed_grants(entry)
    try:
        from kiro_crew.apps.owner_actions_manifest import disclosed as owner_action_rows

        rows = owner_action_rows(entry)
    except (TypeError, ValueError, AttributeError):
        logger.debug("app %s: invalid ownerActions omitted", entry.get("name"), exc_info=True)
        rows = []
    if not rows:
        return disclosed
    return {**(disclosed or {}), "ownerActions": rows}


def _disclosed_grants(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Project the explicit grants the trust prompt discloses before install.

    ``memberThreads`` rides along only with ``sessionApproval``, the grant it scopes.
    ``reachableByUserSessions`` is a list of verbs and ``desktopCapabilities`` a list
    of capabilities, each kept to the known ones; ``browser`` (``apps/browser_sdk.py``)
    is a list of verbs too, ``kiroOperations`` a list of the valid operation names
    (``apps/kiro_operations.py``), ``connectionCalls`` a list of the valid ``<slug>/<tool>``
    entries (``apps/connection_call_grants.py``), ``harnessRequirements`` a list of the guarantee
    names this host knows (``apps/harness_requirements.py``), ``githubCli`` a list of the catalog's ``gh``
    commands (``apps/github_cli_commands.py``), ``crewApi`` a list of Crew API scopes
    (``apps/crew_api_grant.py``) and ``workflows`` a list of the valid workflow ids
    (``apps/app_workflows.py``). ``chatLaunch`` is kept only as it
    parses (``apps/chat_launch.py``), normalized. ``api`` is kept to its non-empty
    string entries, the ones the scope check can match. A top-level ``agentTools``
    block is kept to each tool's name and description (:func:`_disclosed_agent_tools`).
    """
    try:
        tools = _disclosed_agent_tools(entry.get("agentTools"))
    except (TypeError, ValueError, AttributeError):
        logger.debug("app %s: invalid agentTools omitted", entry.get("name"), exc_info=True)
        tools = None
    permissions = entry.get("permissions")
    if not isinstance(permissions, dict):
        return {"agentTools": tools} if tools else None
    disclosed: dict[str, Any] = {
        key: True for key in _DISCLOSED_PERMISSIONS if permissions.get(key) is True
    }
    if reach := declared_verbs(permissions.get(USER_SESSION_REACH_KEY)):
        disclosed[USER_SESSION_REACH_KEY] = reach
    if desktop := declared_capabilities(permissions.get(DESKTOP_CAPABILITIES_KEY)):
        disclosed[DESKTOP_CAPABILITIES_KEY] = desktop
    if browser := declared_browser_verbs(permissions.get(BROWSER_KEY)):
        disclosed[BROWSER_KEY] = browser
    if launch := parse_chat_launch(permissions.get(CHAT_LAUNCH_KEY), str(entry.get("name", ""))):
        disclosed[CHAT_LAUNCH_KEY] = launch.to_dict()
    # Deferred, like the grant registration: off an MCP server's pre-list budget.
    from kiro_crew.apps.kiro_operations import GRANT_FAMILY as KIRO_OPERATIONS_KEY
    from kiro_crew.apps.kiro_operations import declared_operations

    if operations := declared_operations(permissions.get(KIRO_OPERATIONS_KEY)):
        disclosed[KIRO_OPERATIONS_KEY] = operations
    from kiro_crew.apps.connection_call_grants import GRANT_FAMILY as CONNECTION_CALLS_KEY
    from kiro_crew.apps.connection_call_grants import declared_entries as connection_calls

    if calls := connection_calls(permissions.get(CONNECTION_CALLS_KEY)):
        disclosed[CONNECTION_CALLS_KEY] = calls
    from kiro_crew.apps.harness_requirements import GRANT_KEY as HARNESS_REQUIREMENTS_KEY
    from kiro_crew.apps.harness_requirements import declared_requirements

    if requirements := declared_requirements(permissions.get(HARNESS_REQUIREMENTS_KEY)):
        disclosed[HARNESS_REQUIREMENTS_KEY] = requirements
    from kiro_crew.apps.github_cli_commands import GRANT_FAMILY as GITHUB_CLI_KEY
    from kiro_crew.apps.github_cli_commands import declared_commands as github_cli_commands

    if gh_commands := github_cli_commands(permissions.get(GITHUB_CLI_KEY)):
        disclosed[GITHUB_CLI_KEY] = gh_commands
    from kiro_crew.apps.crew_api_grant import GRANT_FAMILY as CREW_API_KEY
    from kiro_crew.apps.crew_api_grant import declared_scopes as crew_api_scopes

    if crew_scopes := crew_api_scopes(permissions.get(CREW_API_KEY)):
        disclosed[CREW_API_KEY] = crew_scopes
    from kiro_crew.apps.aws_cli_operations import GRANT_KEY as AWS_CLI_KEY
    from kiro_crew.apps.aws_cli_operations import declared_aws_operations

    if aws_operations := declared_aws_operations(permissions.get(AWS_CLI_KEY)):
        disclosed[AWS_CLI_KEY] = aws_operations
    from kiro_crew.apps.app_workflows import GRANT_FAMILY as WORKFLOWS_KEY
    from kiro_crew.apps.app_workflows import declared_workflows

    if workflows := declared_workflows(permissions.get(WORKFLOWS_KEY)):
        disclosed[WORKFLOWS_KEY] = workflows
    from kiro_crew.apps.host_data_grants import GRANT_KEY as HOST_DATA_KEY
    from kiro_crew.apps.host_data_grants import declared_host_data

    if host_data := declared_host_data(permissions.get(HOST_DATA_KEY)):
        disclosed[HOST_DATA_KEY] = host_data
    from kiro_crew.apps.browser_recipes import GRANT_FAMILY as BROWSER_RECIPES_KEY
    from kiro_crew.apps.browser_recipes import browser_recipe_grant_entries

    if recipes := browser_recipe_grant_entries(permissions)[BROWSER_RECIPES_KEY]:
        # Disclosed as the raw recipes, each one exactly as it will be approved.
        disclosed[BROWSER_RECIPES_KEY] = [json.loads(e) for e in recipes]
    api = permissions.get("api")
    if isinstance(api, list) and (paths := [p for p in api if isinstance(p, str) and p.strip()]):
        disclosed["api"] = paths
    if not disclosed:
        return {"agentTools": tools} if tools else None
    if disclosed.get("sessionApproval") and permissions.get("memberThreads") is True:
        disclosed["memberThreads"] = True
    return {"permissions": disclosed, **({"agentTools": tools} if tools else {})}


def _disclosed_agent_tools(block: Any) -> dict[str, Any] | None:
    """The tools an entry's ``agentTools`` block names, as the trust prompt lists them.

    Each tool's name, description and grant entry (``agent_tool_grants.tool_entry``),
    kept as the manifest parser keeps them (``apps/manifest_agent_tools.py``). The
    prompt sends back the entries it listed, and the install approves only those the
    cloned manifest still declares, so a block that changed since this row was
    disclosed approves no changed tool.
    """
    from kiro_crew.apps.agent_tool_grants import tool_entry  # noqa: PLC0415
    from kiro_crew.apps.manifest_agent_tools import AgentToolsConfig  # noqa: PLC0415

    parsed = AgentToolsConfig.from_value(block) if isinstance(block, dict) else None
    if parsed is None or parsed.errors or not parsed.tools or not parsed.route:
        return None
    return {
        "tools": [
            {"name": t.name, "description": t.description, "entry": tool_entry(parsed.route, t)}
            for t in parsed.tools
        ]
    }


#: The largest integer JavaScript can represent exactly (2**53 - 1). A star
#: count above this is not a plausible count, and forwarding one lets a
#: hostile document render hundreds of digits into the store's layout.
_STARS_MAX = 9_007_199_254_740_991


def _curated_stars(entry: dict[str, Any]) -> int | None:
    """The entry's baked ``stargazersCount``, or ``None`` when absent/invalid.

    The publisher generates this field for git-source entries only, so a
    non-git entry never yields one here regardless of what the document says.
    ``bool`` is excluded explicitly (it subclasses ``int``), and the value is
    bounded to the JS safe-integer range: the document arrived over the
    network, so its types and magnitudes are as untrusted as its content.
    Absence means "unknown", never zero.
    """
    source = entry.get("source")
    if not isinstance(source, dict) or source.get("type") != "git":
        return None
    stars = entry.get("stargazersCount")
    if isinstance(stars, bool) or not isinstance(stars, int):
        return None
    if stars < 0 or stars > _STARS_MAX:
        return None
    return stars


#: The publisher's ``updatedAt`` spelling: UTC, whole seconds (``2026-10-27T21:33:03Z``).
_UPDATED_AT_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")


def valid_updated_at(value: Any) -> bool:
    """Whether *value* is a well-formed ``updatedAt`` timestamp.

    Display-ordering data only (the store's "Recently updated" sort), never a
    trust cue. The shape is pinned so a hostile or garbled value cannot reach
    the browser; the browser still parses defensively and sorts an unparseable
    value as undated.
    """
    if not isinstance(value, str) or not _UPDATED_AT_RE.match(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


#: A git object name as the published document must spell it: sha1 (40 hex) or
#: sha256 (64 hex). Defined here rather than imported from ``registry`` because
#: that module imports THIS one; the duplication is one regex against a circular
#: import.
#:
#: Every pattern in this group ends at ``\Z``, not ``$``. Python's ``$`` matches
#: before a trailing newline, so ``$`` here accepted a 40-hex pin with ``"\n"``
#: appended -- a value that then reaches a ``git`` argument vector. Interior line
#: breaks are caught by the character classes; only the trailing one needs the
#: stricter anchor, which is exactly the case an interior-newline test misses.
#: One slug segment, which is what an app name has to be before it can become a
#: directory. The name reaches ``app_source_dir(name)`` and the persistent app
#: data root, so a document-supplied ``"../../x"`` or an absolute value would
#: escape into paths this client owns. The url, commit and subdir were validated
#: from the start; the name reaching a filesystem path was the gap.
_MAX_NAME_LEN = 64

_COMMIT_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")

#: An https clone URL with no room for a control character, whitespace, or a
#: leading ``-``. The scheme restriction is the load-bearing part: ``ext::``
#: hands a command line to a shell and ``file://`` reads local paths, and this
#: value reaches ``git`` on the user's machine.
_CLONE_URL_RE = re.compile(r"^https://[^\s\x00-\x1f\x7f]+\Z")

#: A contained relative path inside the app's repository. No leading slash, no
#: ``..`` segment, no backslash: the value is joined to a clone root, and the
#: join is re-checked there -- this is the first of the two gates, not the only
#: one.
_SUBDIR_RE = re.compile(r"^(?!/)(?!.*(?:^|/)\.\.(?:/|\Z))[A-Za-z0-9_./-]+\Z")


def _coordinates(source: Any) -> dict[str, str] | None:
    """Validated fetch coordinates for a ``git`` source, or None to skip the row.

    This is the FIRST place the document's ``source`` block is examined at all:
    ``load_official_catalog`` checks the envelope and each entry's ``name``, and
    nothing below it looked inside ``source``. So every field is validated here
    for TYPE as well as shape -- the document arrives over the network, and a
    coordinate that reaches ``git`` unchecked is an argument-injection surface,
    not a cosmetic problem.

    A row that fails any check is DROPPED rather than repaired. There is no safe
    repair for a coordinate: guessing a branch when the pin is malformed would
    install bytes nobody attested, which is the one outcome the pin exists to
    prevent.
    """
    if not isinstance(source, dict) or source.get("type") != "git":
        return None
    url = source.get("url")
    commit = source.get("ref")
    subdir = source.get("subdir", "")
    if not isinstance(url, str) or not _CLONE_URL_RE.match(url):
        return None
    if not isinstance(commit, str) or not _COMMIT_RE.match(commit):
        return None
    if subdir not in ("", None):
        if not isinstance(subdir, str) or not _SUBDIR_RE.match(subdir):
            return None
    return {"url": url, "commit": commit, "subdirectory": subdir or ""}


def newer_adoption_pin(name: str, source: Any, version: str) -> AdoptionPin | None:
    """This build's adoption pin for *name* when it is newer than the catalog row, else None.

    The catalog lists what the newest STABLE release pins: its gate refuses a ref
    whose ``app.json`` needs a newer Kiro Crew. So on a newer build the row can name
    an older version than the pin this wheel ships, and installing or updating from
    the row would put that older version back. The pin is a constant of this build,
    so it is trusted as far as the wheel is. It applies only to the same repository
    at its root, and only when this build's App Kit level meets the pin's minimum.
    The install still reads the pinned commit's own ``minKiroCrewVersion`` before it
    builds anything. A row with no readable ``version`` never takes the pin
    (``_version_newer`` answers False), which keeps the catalog's commit.

    Only a pin that carries its ``disclosure`` is taken. The row's trust card then
    shows that disclosure (:func:`pinned_manifest`) instead of the catalog's, which
    describes the older version, so the card lists what the install approves.
    """
    pinned = adoption_pin(name)
    if pinned is None or not pinned.disclosure:
        return None
    if not isinstance(source, dict) or source.get("subdir"):
        return None
    if source.get("url") != pinned.repository:
        return None
    from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL
    from kiro_crew.apps.registry_pipeline.catalog import _version_newer

    if pinned.min_app_sdk_level > APP_SDK_LEVEL or not _version_newer(pinned.version, version):
        return None
    return pinned


def pin_disclosure(app_json: dict[str, Any]) -> dict[str, Any]:
    """What a pin row's ``disclosure`` holds for the pinned *app_json*.

    The catalog's own projection (:func:`_disclosed_permissions_manifest`), so the card
    reads a pinned row exactly as it reads a catalog row; ``{}`` when it discloses
    nothing. ``scripts/adoption_pin.py`` writes and verifies it from the pinned tree.
    """
    return _disclosed_permissions_manifest(app_json) or {}


def pinned_manifest(pinned: AdoptionPin) -> dict[str, Any] | None:
    """The row ``manifest`` for a store row that took *pinned*, or None when it discloses nothing."""
    disclosure = json.loads(pinned.disclosure)
    return disclosure or None


def _take_pin(row: dict[str, Any], pinned: AdoptionPin) -> None:
    """Point *row* at *pinned*'s version and disclosure, in place."""
    row["version"] = pinned.version
    if manifest := pinned_manifest(pinned):
        row["manifest"] = manifest
    else:
        row.pop("manifest", None)


def inventory(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Materialise installable rows from the catalog's ``git`` entries.

    This is what makes the catalog the SHELF rather than a decoration on one:
    :func:`annotate` can only change a row that already exists, so an app the
    catalog lists but the bundled seed does not would otherwise be unlistable and
    therefore uninstallable -- adding one would require shipping a release.

    ``builtin`` entries produce nothing here on purpose. Their code ships in the
    wheel and is discovered from disk; a row for code this client does not have
    would render an install control that cannot work.

    Two fields are deliberately ABSENT from the rows this returns:

    - ``branch``, because these rows are pinned. Emitting one would let the
      install path silently fall back to a branch tip (``entry.get("branch",
      "main")``) and succeed, recording the tip's commit as provenance while the
      pin did nothing -- the one failure mode here that is both quiet and
      "successful". Callers assert on ``commit`` instead.
    - ``_index_author``, so these rows do NOT mint the verified badge. The
      catalog's signature is not checked yet, and the same restraint already
      governs :func:`annotate`'s curated author.

    ``version`` IS set, and it is the point: the store owns update availability.
    A developer pushing to their repository is not an approved update; a
    republished catalog entry is. This is also what lets the caller skip the
    per-app manifest clone, since the row already carries everything the list
    renders.
    """
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        name = entry.get("name")
        if not isinstance(name, str):
            continue
        # `app_name_error` is the project's SINGLE app-name contract -- its own
        # docstring says every path admitting an app funnels through it so a name
        # refused at one door cannot enter by another. A local regex here was exactly
        # that other door: it accepted reserved names like `system` (which shadows a
        # notification channel namespace) and Windows device names, and those reach
        # the build before any canonical check runs.
        if app_name_error(name) is not None:
            logger.warning("dropping catalog entry with inadmissible name %r", name)
            continue
        if len(name) > _MAX_NAME_LEN:
            # NOT a competing identity rule -- `app_name_error` owns admissibility,
            # including its own APP_NAME_MAX_LENGTH bound. The official catalog keeps
            # this tighter bound for its own entries; a name between the two limits
            # is a valid app name that this catalog does not list.
            logger.warning("dropping catalog entry with an over-long name %r", name)
            continue
        if name in seen:
            # Two rows with one name make identity ambiguous: consent is shown for
            # whichever row the listing rendered, while a later name-only lookup can
            # resolve the other one -- a different repository under a granted name.
            logger.warning("dropping duplicate catalog entry for %r", name)
            continue
        coords = _coordinates(entry.get("source"))
        if coords is None:
            continue
        row: dict[str, Any] = {
            "name": name,
            "gitUrl": coords["url"],
            # `repo` is the legacy alias `_entry_git_url` falls back to, and
            # `_pinned_registry_entry` matches an installed app's recorded
            # sourceUrl against it. Both names carry one value.
            "repo": coords["url"],
            "commit": coords["commit"],
            "_catalog": True,
        }
        if coords["subdirectory"]:
            row["subdirectory"] = coords["subdirectory"]
        if version := _curated_str(entry.get("version")):
            row["version"] = version
        pinned = newer_adoption_pin(name, entry.get("source"), row.get("version", ""))
        if display := _curated_str(entry.get("displayName")):
            row["displayName"] = display
        if summary := _curated_str(entry.get("summary")):
            row["description"] = summary
        if tags := _curated_tags(entry.get("tags")):
            row["tags"] = tags
        if manifest := _disclosed_permissions_manifest(entry):
            row["manifest"] = manifest
        if pinned:
            row["commit"] = pinned.commit
            _take_pin(row, pinned)
        # `author` is deliberately NOT set here even though the catalog states one.
        # `list_registry` snapshots `_index_author = entry["author"]`
        # unconditionally, and `_apply_trust_fields` derives the first-party
        # `verified` badge from that snapshot -- so an author on this row is a path
        # from an unsigned document to the badge. :func:`annotate` sets it for
        # DISPLAY after the snapshot has already been taken, which is the whole
        # reason that ordering exists.
        if icon := _resolve_ref(entry.get("iconRef")):
            row["iconUrl"] = icon
        if dark := _resolve_ref(entry.get("iconRefDark")):
            row["iconUrlDark"] = dark
        if hero := _resolve_ref(entry.get("heroRef")):
            row["heroImage"] = hero
        if hero_detail := _resolve_ref(entry.get("heroDetailRef")):
            row["heroImageDetail"] = hero_detail
        if shots := _resolve_ref_list(entry.get("screenshotRefs")):
            row["screenshots"] = shots
        if links := _curated_links(entry):
            row["links"] = links
        if (stars := _curated_stars(entry)) is not None:
            row["stargazersCount"] = stars
        # Every row here is git-sourced (`_coordinates` drops the rest). Absence
        # means unknown: the store's "Recently updated" sort lists it last.
        updated = entry.get("updatedAt")
        if valid_updated_at(updated):
            row["updatedAt"] = updated
        seen.add(name)
        rows.append(row)
    return rows


def _envelope_error(doc: Any) -> str | None:
    """Why *doc* is not a usable catalog envelope, or None when it is.

    ONE copy of the rules, because this document's two readers disagree only about how to
    REPORT a bad envelope, never about what makes one bad. Spelled twice, a schema bump or
    a new tombstone key updated in one place silently weakened the other.

    ``type(...) is int`` rather than ``==`` or ``isinstance``: ``1.0 == 1`` and
    ``True == 1`` are both true in Python and ``bool`` subclasses ``int``, so either
    looser test accepts a document whose version field is not an integer at all.
    """
    if not isinstance(doc, dict):
        return "the official catalog could not be fetched or is not a JSON object"
    version = doc.get("schemaVersion")
    if type(version) is not int or version != SUPPORTED_SCHEMA_VERSION:
        return f"unsupported catalog schemaVersion: {version!r}"
    for key in ("removed", "reinstated"):
        if doc.get(key):
            # A withdrawn app must never render, and this client cannot resolve the
            # tombstone lists, so the whole document is refused rather than partly used.
            return f"catalog carries a whole-document {key!r} marker"
    if not isinstance(doc.get("apps"), list):
        return "catalog document has no usable 'apps' list"
    return None


class CatalogUnavailable(Exception):
    """The catalog could not be consulted, so absence cannot be asserted.

    Exists because ``None`` and "I could not ask" are answers a caller must be able
    to tell apart. While every failure returned ``None``, a CDN outage was
    indistinguishable from "this app is not in the catalog" -- and the install path
    reads the latter as permission to use the unpinned bundled coordinates, so a
    network failure silently downgraded a pinned app to a branch tip.
    """


class CatalogNoInstallSource(CatalogUnavailable):
    """The catalog was read and names the app, but gives it no install source.

    A ``builtin`` row for an app this host does not ship, or a row whose
    ``source`` failed validation. A subclass so every ``except
    CatalogUnavailable`` keeps refusing exactly as before; only a caller that
    reports the cause to a person needs to tell it from an unreachable catalog.
    """


def log_unavailable(log: logging.Logger, what: str, exc: CatalogUnavailable) -> None:
    """Log an expected refusal as one WARNING line naming its cause.

    Offline or backing off, every store listing gets this answer, so a traceback
    per listing buries the log. Call it from the ``except`` block: the stack is
    still logged, at DEBUG.
    """
    log.warning("%s: %s", what, exc)
    log.debug("%s", what, exc_info=True)


def fetch_inventory_entries(*, ignore_failure_memory: bool = False) -> list[dict[str, Any]]:
    """The catalog's entries from a FRESH HTTPS fetch, never the on-disk cache.

    Raises :class:`CatalogUnavailable` when the document cannot be fetched or
    interpreted, so a caller cannot mistake "could not ask" for "nothing there".

    *ignore_failure_memory* is for the EXPLICIT-INSTALL path
    (:func:`inventory_for_install`). The failure memory sits beside the
    agent-writable cache file the install path is defined to ignore, and it
    records what a STORE LISTING fetch saw: one bad listing-page response must
    not turn an install click into a refusal-without-an-attempt for
    ``FAILURE_TTL``. Skipping the memory is fail-closed in the direction this
    module already reasons about (the memory can only refuse EARLIER, never
    answer): an attacker who clears it buys one real fetch attempt, which ends
    in the same refusal if the catalog is genuinely unreachable.

    This is the only source allowed to MATERIALISE inventory. The cache under the
    data home is agent-writable, which is harmless while it supplies display copy
    for rows that exist anyway (:func:`annotate` skips rows carrying ``_registry``,
    so it cannot even re-dress an external row). It is NOT harmless once a cached
    row can CREATE a listed row: a planted name would render with official
    provenance and deduplicate the real same-named external row out of the listing,
    so the consent prompt would describe an official app while the name grant it
    produces installs the external one. App trust is keyed by name, so the display
    the consent decision is made on is part of the trust boundary.
    """
    # Respect the module's failure memory before paying another timeout.
    #
    # `load_official_catalog` remembers a failed fetch precisely so the next caller does
    # not wait again, and skipping that made every store listing during a CDN outage pay
    # a full HTTPS timeout. Reading it here is safe in a way that reading cached ENTRIES
    # would not be: the memory can only make this function refuse EARLIER, never make it
    # answer. The file is agent-writable, so an attacker can clear the memory -- and the
    # worst that buys them is one real fetch attempt, which is the same fail-closed
    # answer by a slower route.
    if not ignore_failure_memory and _failed_recently():
        raise CatalogUnavailable("a recent catalog fetch failed; not retrying yet")

    doc = fetch_document(OFFICIAL_CATALOG_URL)
    if not isinstance(doc, dict):
        _write_failure()
    problem = _envelope_error(doc)
    if problem is not None:
        raise CatalogUnavailable(problem)
    assert isinstance(doc, dict)  # narrowed by _envelope_error
    return [a for a in doc["apps"] if isinstance(a, dict)]


#: Set by :func:`install_attempt` for the duration of the install's own lookup.
#: A context variable rather than a parameter because the lookup reaches
#: :func:`inventory_for_install` through ``get_registry_app``, which many other
#: callers (app list, Security panel, update candidates) share.
_INSTALL_ATTEMPT: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "official_catalog_install_attempt", default=False
)


@contextlib.contextmanager
def install_attempt() -> Iterator[None]:
    """Mark the enclosed catalog lookups as the explicit install itself.

    Inside it, :func:`inventory_for_install` makes a real fetch even under a
    fresh failure sentinel. Outside it, every lookup keeps the outage back-off.
    """
    token = _INSTALL_ATTEMPT.set(True)
    try:
        yield
    finally:
        _INSTALL_ATTEMPT.reset(token)


def inventory_for_install(name: str) -> dict[str, Any] | None:
    """The row named *name*, resolved WITHOUT reading the on-disk cache.

    The cache under the data home is not a sensitive path, so the agent's own file
    tools can write it (verified against ``security.is_sensitive_write_path``). That
    is harmless while the cache only supplies display copy, which is all
    :func:`annotate` consumes. It is NOT harmless once a row supplies install
    coordinates: an attacker who can write that file chooses which repository a name
    the owner has already permitted for execution installs from, and app trust is
    keyed by NAME. Reading coordinates from an agent-writable file would make the
    name-to-URL binding attacker-controlled.

    So the install path re-fetches the document over HTTPS and ignores the cache
    entirely. Someone able to write a local file cannot answer for
    ``apps.crew.kiro.dev``, and TLS to our own domain is the trust basis this module
    already documents. This is NOT a substitute for verifying the ``.sig`` sidecar --
    that would also close the case where the CDN itself is wrong -- but it removes
    the local surface, which is the one this client creates for itself.

    Inside :func:`install_attempt` (the explicit install only), the failure
    sentinel is ignored too. It records what a listing-page fetch saw, and
    honouring it on an install click turned one truncated store response into a
    minute of install refusals that never touched the network. Ignoring it costs
    one real fetch attempt per click and leaves the fail-closed answer
    untouched: if that fetch fails, the refusal still raises. It is OFF outside
    that block because this function
    also answers per-app lookups (the app list's trust stamping, the Security
    panel, update candidates); during an outage those must keep failing at once
    from the sentinel instead of each waiting out ``FETCH_TIMEOUT`` again.

    Returns None ONLY when a valid catalog document does not name *name* -- an
    authoritative absence. Every other outcome raises :class:`CatalogUnavailable`,
    because a caller that cannot tell "not in the catalog" from "could not reach the
    catalog" will treat a network failure as permission to install from unpinned
    coordinates.
    """
    apps = fetch_inventory_entries(ignore_failure_memory=_INSTALL_ATTEMPT.get())
    rows = list(inventory(apps))
    for row in rows:
        if row.get("name") == name:
            return row
    if any(a.get("name") == name for a in apps):
        # The catalog DOES name this app, but `inventory` dropped it -- a builtin
        # (no git coordinates) or a row whose `source` failed validation. Reporting
        # absence here would let a caller fall back to unpinned coordinates for an
        # app the catalog is actually curating.
        raise CatalogNoInstallSource(
            f"catalog names {name!r} but supplies no usable install coordinates"
        )
    return None


def annotate(rows: list[dict[str, Any]], entries: list[dict[str, Any]]) -> None:
    """Overlay curated fields from *entries* onto matching *rows*, in place.

    Curated values WIN over the manifest's, because that is what curation means:
    this document is ours, the manifest belongs to the app. `summary` lands on
    `description` -- it is the one-line list copy the store row renders.

    The curated author is applied for DISPLAY only. It deliberately does not
    reach ``_index_author``, which is what ``_apply_trust_fields`` derives the
    verified mark from: with signature verification not yet implemented, the
    catalog is trusted only as far as TLS, and TLS to a CDN is not evidence for
    a first-party badge. Wiring the author into the badge is the natural next
    step AFTER the signature is checked, not before.

    Every value is type-guarded on the way in. This runs inside the
    ``GET /api/apps/registry`` handler with no try/except above it, so a raise
    here is a 500 for the entire store -- the opposite of this module's promise
    that a bad catalog degrades to the seed.

    ``version`` is deliberately NOT overlaid. It looks like a display field and
    is not one: ``annotate`` runs BEFORE ``_enrich_with_install_status``, so a
    version written here reaches ``_version_newer`` and decides whether a row
    shows an update badge. A curated value would then be able to fabricate an
    update the app never published, or mask one it did, and it would couple this
    document to every app's release cadence forever. Version is a fact about the
    app; the manifest is where it comes from.
    """
    by_name = {e["name"]: e for e in entries}
    for row in rows:
        # Curated copy is for rows the catalog is actually talking about. Matching
        # on name alone would let an app from a user-added registry that squats
        # the name of a not-yet-seeded official app inherit that app's curated
        # description, author and CDN-hosted icon -- impersonation assembled out
        # of our own document. `_apply_trust_fields` already refuses these rows
        # the verified mark, but it runs AFTER this overlay, so the copy and the
        # icon would land regardless.
        if row.get("_registry"):
            continue
        if row.get("_catalog"):
            # Already materialised FROM this document by `inventory`, so overlaying it
            # again can only change the row if two sources disagree -- and a second
            # source for one row's identity is the thing to avoid, not a feature.
            continue
        entry = by_name.get(row.get("name"))
        if entry is None:
            continue
        if display := _curated_str(entry.get("displayName")):
            row["displayName"] = display
        if summary := _curated_str(entry.get("summary")):
            row["description"] = summary
        if tags := _curated_tags(entry.get("tags")):
            row["tags"] = tags
        if manifest := _disclosed_permissions_manifest(entry):
            row["manifest"] = manifest
        author = entry.get("author")
        if isinstance(author, dict) and (name := _curated_str(author.get("name"))):
            row["author"] = name
        if icon := _resolve_ref(entry.get("iconRef")):
            row["iconUrl"] = icon
        if dark := _resolve_ref(entry.get("iconRefDark")):
            row["iconUrlDark"] = dark
        if hero := _resolve_ref(entry.get("heroRef")):
            row["heroImage"] = hero
        if hero_detail := _resolve_ref(entry.get("heroDetailRef")):
            row["heroImageDetail"] = hero_detail
        if shots := _resolve_ref_list(entry.get("screenshotRefs")):
            row["screenshots"] = shots
        if links := _curated_links(entry):
            row["links"] = links
        # ``stargazersCount`` is deliberately NOT overlaid here. This function
        # matches rows by NAME, and a same-name SEED row can pin a DIFFERENT
        # repository than the catalog entry (seed collisions keep the pin by
        # design) — overlaying the catalog repository's star count onto a row
        # that installs another repository would forge a trust cue. Mismatched
        # display copy is survivable; a popularity number beside Install is
        # not. The count therefore flows through ``inventory()`` alone, where
        # a row's identity and its count come from the same catalog entry.


def list_catalog_rows() -> list[dict[str, Any]]:
    """Build display rows straight from the published catalog's entries.

    This is the JSON-only storefront path: the published document IS the list,
    so its curated display fields ARE the copy the store renders, and there is
    no per-app ``app.json`` to prefer over them. Rows carry identity, display
    fields, and the explicit session approval disclosure. They carry no clone
    coordinates and no ``origin`` because the catalog is trusted only as far as
    TLS, so it must not supply install coordinates or a first-party claim. Install status and trust are stamped later by
    ``registry_pipeline/catalog.py``: install status from local install state
    (``_enrich_with_install_status``), trust server-side (``_apply_trust_fields``),
    never from this document.

    Returns ``[]`` when the catalog is unavailable, which is the caller's signal
    to fall back to the seed listing offline. Every field is type-guarded on the
    way in for the same reason as ``annotate``: the document arrived over the
    network, so its types are as untrusted as its content. A name that is not
    kebab-case is dropped, because a name becomes a filesystem path on install.
    """
    rows: list[dict[str, Any]] = []
    for entry in load_official_catalog():
        name = entry.get("name")
        if not isinstance(name, str) or not KEBAB_RE.fullmatch(name):
            continue
        row: dict[str, Any] = {"name": name}
        if display := _curated_str(entry.get("displayName")):
            row["displayName"] = display
        if summary := _curated_str(entry.get("summary")):
            row["description"] = summary
        if version := _curated_str(entry.get("version")):
            row["version"] = version
        # Published beside ``version`` from the same app.json, so the listing can
        # tell an update this Kiro Crew is too old to install.
        if min_version := _curated_str(entry.get("minKiroCrewVersion")):
            row["minKiroCrewVersion"] = min_version
        if tags := _curated_tags(entry.get("tags")):
            row["tags"] = tags
        if manifest := _disclosed_permissions_manifest(entry):
            row["manifest"] = manifest
        if pinned := newer_adoption_pin(name, entry.get("source"), row.get("version", "")):
            # The catalog's floor is the older version's. The install reads the
            # pinned commit's own floor before it builds anything.
            row.pop("minKiroCrewVersion", None)
            _take_pin(row, pinned)
        author = entry.get("author")
        if isinstance(author, dict) and (author_name := _curated_str(author.get("name"))):
            row["author"] = author_name
        if icon := _resolve_ref(entry.get("iconRef")):
            row["iconUrl"] = icon
        if dark := _resolve_ref(entry.get("iconRefDark")):
            row["iconUrlDark"] = dark
        if hero := _resolve_ref(entry.get("heroRef")):
            row["heroImage"] = hero
        if hero_detail := _resolve_ref(entry.get("heroDetailRef")):
            row["heroImageDetail"] = hero_detail
        if shots := _resolve_ref_list(entry.get("screenshotRefs")):
            row["screenshots"] = shots
        if links := _curated_links(entry):
            row["links"] = links
        source = entry.get("source")
        if isinstance(source, dict):
            # The source TYPE is a display marker (builtin vs git), not install
            # coordinates: url/ref stay out, so the catalog cannot name a clone
            # target. ``registry.list_catalog_apps`` uses it to gate git rows on
            # the installable set: the seed's names plus the catalog's own pins.
            stype = _curated_str(source.get("type"))
            if stype in ("builtin", "git"):
                row["source"] = {"type": stype}
        # ``updatedAt`` only orders the "Recently updated" sort, so a poisoned
        # cache can at worst reorder rows. Git entries only, like ``inventory``.
        if row.get("source", {}).get("type") == "git" and valid_updated_at(entry.get("updatedAt")):
            row["updatedAt"] = entry["updatedAt"]
        # ``stargazersCount`` is deliberately NOT projected here: this function
        # reads ``load_official_catalog()``, which serves the agent-writable
        # CACHE — display copy degrading from a poisoned cache is survivable,
        # but a trust cue rendered beside Install is not, so the count flows
        # only through the projections fed by a fresh TLS fetch
        # (``inventory``/``annotate`` via ``fetch_inventory_entries``).
        rows.append(row)
    return rows
