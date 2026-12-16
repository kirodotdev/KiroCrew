"""Agent tag-write grants — protected identity and policy for ``chat_tag``.

A tag's agent-write policy (``add-remove`` | ``add-only`` | ``none``) decides
whether the ``chat_tag`` session directive may mutate that tag on a session.
``tags.json`` is agent-writable, so neither policy nor trusted tag identity can
come from its rows. The authorization record lives instead in
``<data home>/tag-grants/agent-tag-policy.json``, a dedicated leaf masked from
sandboxed processes and fenced from agent file tools and shell. Only the
gateway opens it directly.

Authenticated dashboard create records an identity row for every new tag:
``none``/non-status for a plain label and ``add-remove``/status for a workflow
state. PATCH may change policy or status only when that row already exists; the
dashboard-owner adoption action records a ``none`` row for a legacy tag, and
delete revokes it. Boot seeding reads only code-constant workflow-state ids,
never ``tags.json``. A pre-existing custom tag without a row remains human-only
until explicit dashboard-owner adoption.

Each row records the protected STATUS bit used by set_state eligibility,
mutual-exclusivity stripping, and the no-status-tag-through-add rule. An absent,
unreadable, malformed, or newer-schema store fails closed to
``("none", False)``. A legitimate custom tag whose protected identity is lost
requires explicit owner adoption; honoring a forged row hands the agent a
human-reserved tag.

A restore never writes this store. It records the grants a snapshot carried in a
separate pending list in the same leaf (see the section at the end), which grants
nothing until the owner confirms an entry through adoption.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import stat
import threading
import time
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, fsync_dir
from kiro_crew.board_tag_grammar import DEFAULT_TAG_IDS, is_grantable_tag_id
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard import token_secret
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

#: A dedicated top-level crew-home leaf, masked HIDDEN by every sandbox mode
#: (``sandbox._CREW_HIDDEN_LEAVES`` + pre-created via
#: ``_CREW_PRECREATE_HIDDEN_DIR_LEAVES``) and fenced from agent file tools by
#: ``security._CREW_SECRET_LEAVES``. NOT ``trust/``: that directory must stay
#: sandbox read-write (``_CREW_SANDBOX_VISIBLE_LEAVES`` — the SEL log appends
#: and ``sel_hmac.key`` reads happen in-sandbox), so an authorization store
#: living there is forgeable by a spawned agent script's plain ``open()``,
#: which never routes through the file-tool gate. Only the GATEWAY process
#: reads or writes grants, so the mask breaks no consumer. Top-level because a
#: mask covers the leaf, not its ancestors.
_STORE_SUBDIR = "tag-grants"

#: There is deliberately NO read of any other location — in particular no
#: migration from ``trust/``. That directory is sandbox read-write, so a file
#: there can only be agent-planted (no shipped build writes grants anywhere
#: but this store), and promoting its bytes into the protected store would
#: hand an in-sandbox forgery real authorization on the next boot. Grants are
#: minted exclusively through the authenticated dashboard CRUD and the
#: trusted-constant seeding below.

_STORE_FILENAME = "agent-tag-policy.json"

#: A store written by a newer build is treated as unreadable (fail closed)
#: rather than guessed at.
_SCHEMA_VERSION = 1

#: Bound the cost of a pathological store. A document with more rows is
#: rejected WHOLE (the reader fails closed; never truncated), and mint
#: refuses new rows at the cap — see _parse_rows and mint_grant.
_MAX_GRANT_ROWS = 4096

#: Upper bound on the store-key file (``{"key": <64 hex>, "cert": <64 hex>}`` is
#: ~160 bytes); anything larger is not a key this module wrote.
_MAX_STORE_KEY_BYTES = 4096

#: Upper bound on the grants document. ``_MAX_GRANT_ROWS`` rows of the widest
#: legal shape fit in well under this; anything larger is not a store this
#: module wrote and is read as malformed (quarantine) rather than parsed.
_MAX_STORE_BYTES = 2 * 1024 * 1024

#: The policies a store row may carry. ``none`` rows record protected
#: dashboard-create identity without granting write authority; for workflow
#: states they also preserve the STATUS bit used by exclusivity semantics.
#: Absence of a row still resolves to ``("none", False)``, the maximally-closed
#: state, but is not provenance for a later PATCH mint.
_ROW_POLICIES = frozenset({"add-remove", "add-only", "none"})

#: The closed grant grammar lives in the dependency-free
#: :mod:`kiro_crew.board_tag_grammar` (``context.py`` screens the [BOARD] rail
#: with it and must stay dashboard-free); re-exported here for the mint and
#: its callers.
__all__ = ["DEFAULT_TAG_IDS", "is_grantable_tag_id"]


#: Cached ``(stat_signature, {tag_id: (policy, status)}, retry_at)`` — the resolver
#: runs on the event loop inside the chat_tag applier and the per-turn context
#: injection, so re-parsing per call would be a read per tag; a stat signature
#: is one syscall total. ``retry_at`` is the ``time.monotonic()`` reading after
#: which ``_load_rows`` reads the store again, set only when this snapshot came
#: from a read of the store or its key that raised ``OSError``: fixing the key's
#: permission moves no field of the store's stat signature, and on Windows neither
#: does fixing the store's (``st_ctime_ns`` is the creation time there).
_StoreSignature = tuple[int, int, int, int, int]
_cache: tuple[_StoreSignature, dict[str, tuple[str, bool]], float | None] | None = None

#: How long ``_load_rows`` serves a snapshot whose read raised ``OSError``.
_UNREADABLE_RETRY_S = 5.0

#: Why the store is currently serving ZERO or REDUCED grants for a reason
#: other than a human's decision: unreadable document, store gone, or a boot
#: quarantine that discarded rows this process cannot recover. ``None`` while
#: the installed snapshot came from a healthy read. The ``chat_tag`` applier
#: reads this so an agent's refusal says the store is unavailable instead of
#: ``tag_policy_denied`` -- the latter reads as a deliberate human reservation
#: and sends the operator debugging a "broken" feature from gateway logs. A
#: quarantine REDUCES grants for the life of the process: the re-seeded store
#: is healthy but every custom identity it held is gone until the tag is
#: explicitly adopted, so a rowless refusal keeps naming the store.
_degraded: str | None = None
_quarantined_this_boot = False
#: True once the reseed that followed a boot quarantine was written, read
#: back from disk, and verified under the certified store key. Cleared by
#: every quarantine. While a quarantine stands unrepaired the write gate stays
#: closed: the quarantined rows are never trusted, and there is no verified
#: store for an authenticated write to land in.
_quarantine_repaired = False


def store_degraded() -> str | None:
    """Why grants are unavailable or reduced, or ``None`` when the store is healthy.

    Delegates to :func:`capture_grants_snapshot` so the verdict logic lives in
    exactly one place (the ``grants_reduced`` axis) and cannot drift from the
    atomic snapshot the slot-tags gate reads.
    """
    return capture_grants_snapshot().grants_reduced()


def store_write_blocked() -> str | None:
    """Why an authenticated write must refuse, or ``None`` when it may land.

    Distinct from :func:`store_degraded`, which keeps naming a boot quarantine
    for the whole process because the grants it REDUCED stay reduced. A write
    asks a narrower question: does the CURRENT installed store verify? A
    missing or unreadable snapshot fails closed, and so does a quarantine
    whose reseed was never read back and verified. Once
    :func:`seed_default_grants` has proven the replacement store on disk, the
    quarantine is exactly what explicit dashboard-owner adoption repairs, and
    refusing that adoption until a restart would leave the one recovery path
    the quarantine points at closed.

    Delegates to :func:`capture_grants_snapshot` so the ``write_blocked`` axis
    is defined once.
    """
    return capture_grants_snapshot().write_blocked()


class GrantsSnapshot:
    """One immutable read of the grants cache: health plus the row map.

    Taken under ``_cache_lock`` so the health verdict and the rows it is paired
    with come from the SAME installed cache state — a concurrent refresh or
    write cannot swap the cache between a health check and a row lookup
    (the stale-health window a split read would open). Every method serves
    only the captured values and touches neither the module globals nor the
    filesystem, so an evaluation of a whole tag diff against one snapshot is
    atomic with respect to cache installs. Create it with
    :func:`capture_grants_snapshot`.

    Two distinct health axes, because a reader must not conflate them:

    * ``write_blocked`` — whether an authenticated WRITE may land (mirrors
      :func:`store_write_blocked`); clears once a reseed verifies.
    * ``grants_reduced`` — whether the installed rows are REDUCED from what the
      operator established (mirrors :func:`store_degraded`), which stays true for
      the life of a boot quarantine even after the reseed verifies. A caller
      that must not treat a FORMERLY-reserved tag now missing from the rows as
      an ordinary label reads THIS axis: after a quarantine a lost reservation
      and a never-reserved label both read as rowless, so a tag-grants gate
      fails a rowless tag closed while ``grants_reduced`` holds.
    """

    __slots__ = ("_write_blocked", "_grants_reduced", "_rows")

    def __init__(
        self,
        write_blocked: str | None,
        grants_reduced: str | None,
        rows: dict[str, tuple[str, bool]],
    ) -> None:
        self._write_blocked = write_blocked
        self._grants_reduced = grants_reduced
        self._rows = rows

    def write_blocked(self) -> str | None:
        """Why an authenticated write must refuse against this snapshot, or ``None``."""
        return self._write_blocked

    def grants_reduced(self) -> str | None:
        """Why the installed rows are reduced from the operator's set, or ``None``.

        Stays set for the life of a boot quarantine even after the reseed
        verifies and :meth:`write_blocked` clears, because the custom identities
        the quarantine discarded are gone until the owner re-adopts them.
        """
        return self._grants_reduced

    def grant_record(self, tag_id: str) -> tuple[str, bool, bool]:
        """``(policy, status, row_exists)`` for ``tag_id`` from this snapshot."""
        if not tag_id:
            return ("none", False, False)
        row = self._rows.get(tag_id)
        if row is None:
            return ("none", False, False)
        return (row[0], row[1], True)

    def grant(self, tag_id: str) -> tuple[str, bool]:
        """``(policy, status)`` for ``tag_id`` from this snapshot."""
        policy, status, _exists = self.grant_record(tag_id)
        return (policy, status)

    def has_row(self, tag_id: str) -> bool:
        """Whether this snapshot carries a protected row for ``tag_id``."""
        return self.grant_record(tag_id)[2]


def capture_grants_snapshot() -> GrantsSnapshot:
    """Atomically snapshot cache health (both axes) and the installed row map.

    One critical section under ``_cache_lock``, mirroring both
    :func:`store_write_blocked` (``write_blocked``) and :func:`store_degraded`
    (``grants_reduced``), so a caller evaluating a tag diff reads health and
    every grant row from a single consistent cache state. Call
    :func:`refresh_cache` first (off the event loop) to install a fresh
    snapshot; this accessor then only reads the installed one and never touches
    the filesystem.
    """
    with _cache_lock:
        # write_blocked: can an authenticated write land? (clears on verified reseed)
        if _degraded is not None:
            write_blocked: str | None = _degraded
        elif _quarantined_this_boot and not _quarantine_repaired:
            write_blocked = "quarantined"
        else:
            write_blocked = None
        # grants_reduced: are the rows reduced from the operator's set? A boot
        # quarantine keeps this true for the whole process even after repair,
        # because the discarded custom identities do not come back until the
        # owner adopts them.
        if _quarantined_this_boot:
            grants_reduced: str | None = "quarantined"
        else:
            grants_reduced = _degraded
        rows = _cache[1] if _cache is not None else {}
    return GrantsSnapshot(write_blocked, grants_reduced, rows)


# Serializes snapshot installs (refresh vs authenticated write): see
# _load_rows' install-time signature re-verification.
_cache_lock = threading.Lock()


class GrantStoreTransientReadError(OSError):
    """A store file exists but could not be READ this instant (EIO, EACCES, a
    race with a writer). Distinct from an unreadable DOCUMENT: nothing was
    read, so nothing can be judged forged, and the boot pass must not
    quarantine on it -- it resolves zero grants for this boot and leaves the
    files exactly as they are."""


class GrantStoreUnreadable(RuntimeError):
    """The store exists but cannot be trusted to round-trip.

    Raised to the WRITE paths, so a mint or revoke refuses instead of
    replacing rows it could not read, and to the snapshot reader
    (:func:`carried_grants_from_store`), so a snapshot records an omission.
    Never raised to the resolver, which fails closed by granting nothing.
    """


def _store_dir() -> Path:
    """The grants directory, verified real and restricted to the owner.

    Mirrors ``skill_trust._trust_dir``: ``is_link_or_junction`` (a Windows
    directory junction is not a symlink, so ``is_symlink`` would walk through
    a planted one), then ``make_owner_only_dir`` + ``restrict_dir_to_owner``
    rather than ``mkdir(mode=0o700)`` — POSIX mode bits are a NO-OP on
    Windows, and a permissive data-home DACL would leave THE authorization
    store for ``chat_tag`` forgeable by another local account (Opus review
    finding).
    """
    directory = config_dir() / _STORE_SUBDIR
    if platform_compat.is_link_or_junction(directory):
        logger.error("%s is a link; removing it before writing grant state", directory)
        platform_compat.unlink_link_or_junction(directory)
    platform_compat.make_owner_only_dir(directory)
    platform_compat.restrict_dir_to_owner(directory)
    return directory


def _store_path() -> Path:
    return config_dir() / _STORE_SUBDIR / _STORE_FILENAME


#: Domain separator for the store's provenance MAC, so a signature minted here
#: can never validate as a dashboard auth token or vice versa.
_PROVENANCE_DOMAIN = b"kiro-crew:chat-tag-grants:v1\x00"

#: Domain separator for the store key's CERTIFICATE, distinct from the row
#: MAC's domain so neither value can stand in for the other.
_KEY_CERT_DOMAIN = b"kiro-crew:chat-tag-grants:key-cert:v1\x00"

_STORE_KEY_FILENAME = ".signing-key"


def _store_key_path() -> Path:
    return config_dir() / _STORE_SUBDIR / _STORE_KEY_FILENAME


def _key_cert(key: bytes) -> str:
    """Certify the store key under ``token_signing.key``.

    The certificate is what ties the store's OWN key to a secret that is
    unreadable and unwritable from every agent plane in the builds that ship
    it — a pre-upgrade plant can write both the store and a key file, but it
    cannot mint this value. A token-key rotation therefore breaks the
    certificate and the boot pass quarantines the store: at that moment a
    legitimate store and a planted self-signed one are indistinguishable, so
    the only safe answer is the fail-closed one. Custom tag authority is
    restored by explicit dashboard-owner adoption.
    """
    return hmac.new(token_secret._get_secret(), _KEY_CERT_DOMAIN + key, hashlib.sha256).hexdigest()


def _read_bounded_json(path: Path, limit: int) -> Any:
    """Parse ``path`` as JSON without an unbounded read.

    Both files this module owns live in a leaf that is gateway-only once the
    store exists, but the directory is unmasked until the boot that creates
    it, so a file planted there beforehand must cost the boot at most
    ``limit`` bytes. A non-regular file or one over the limit raises like a
    malformed document does, which the callers already treat as
    quarantine-and-reseed.
    """
    return json.loads(_read_bounded_text(path, limit))


def _read_bounded_text(path: Path, limit: int) -> str:
    """Decode ``path`` as UTF-8, refusing a non-regular file or one over ``limit`` bytes."""
    st = path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
        raise ValueError(f"{path.name}: not a regular file under {limit} bytes")
    with path.open("rb") as fh:
        return fh.read(limit).decode("utf-8")


def _load_store_key() -> tuple[bytes | None, bool]:
    """Return ``(key, certified)``; ``(None, False)`` when absent/malformed.

    Bounded read (see ``_read_bounded_json``): an oversized or non-regular
    key file is malformed, which quarantines and re-seeds exactly like a bad
    certificate does. A file that exists but cannot be read right now raises
    :class:`GrantStoreTransientReadError` instead -- see the boot pass.
    """
    path = _store_key_path()
    if not path.exists():
        return (None, False)
    try:
        raw = _read_bounded_json(path, _MAX_STORE_KEY_BYTES)
    except OSError as exc:
        # The file is THERE but could not be read this instant (EIO, EACCES,
        # a race with a writer). That is not evidence of a forgery, so it
        # must not become a quarantine: raise, and let the boot pass leave
        # the store untouched for this boot.
        raise GrantStoreTransientReadError(str(exc)) from exc
    except Exception:
        return (None, False)  # read fine, not a key this module wrote: malformed
    try:
        key = bytes.fromhex(raw["key"])
        cert = raw["cert"]
    except Exception:
        return (None, False)
    if len(key) < 32 or not isinstance(cert, str):
        return (None, False)
    try:
        certified = hmac.compare_digest(cert, _key_cert(key))
    except Exception:
        certified = False
    return (key, certified)


def _write_store_key(key: bytes) -> None:
    _store_dir()
    payload = json.dumps({"key": key.hex(), "cert": _key_cert(key)}) + "\n"
    atomic_write(_store_key_path(), payload, restrict_to_owner=True)


def _ensure_store_key() -> bytes:
    """The certified store key, minting one when absent (writer path).

    An EXISTING but uncertified key is refused rather than replaced: only the
    boot pass (:func:`seed_default_grants`) may decide between re-certifying
    it (gateway-observed token-key regeneration) and quarantining it (plant),
    and a writer clobbering it would destroy the evidence that decision
    needs.
    """
    key, certified = _load_store_key()
    if key is not None and certified:
        return key
    if key is not None:
        raise GrantStoreUnreadable("store key present but not certified")
    fresh = secrets.token_bytes(32)
    _write_store_key(fresh)
    return fresh


def _rows_mac(key: bytes, grants: dict[str, Any]) -> str:
    payload = _PROVENANCE_DOMAIN + json.dumps(grants, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def _provenance_mac(grants: dict[str, Any]) -> str:
    """Row MAC under the (minted-on-demand) certified store key."""
    return _rows_mac(_ensure_store_key(), grants)


def _rows_verify(key: bytes, raw: dict[str, Any]) -> bool:
    mac = raw.get("provenance")
    grants = raw.get("grants")
    if not isinstance(mac, str) or not isinstance(grants, dict):
        return False
    return hmac.compare_digest(mac, _rows_mac(key, grants))


def _provenance_valid(raw: dict[str, Any]) -> bool:
    """Full chain: certified store key AND rows verifying under it."""
    key, certified = _load_store_key()
    if key is None or not certified:
        return False
    return _rows_verify(key, raw)


def _quarantine_store(path: Path, reason: str) -> None:
    """Move an unverifiable store aside; never delete evidence.

    The rename keeps the bytes for the operator to inspect while making the
    load path start from the fail-closed empty state. Refused outright when
    the parent directory is a link or junction — a planted link would carry
    the rename to an arbitrary target — and the boot pass removes such a link
    via :func:`_store_dir` before calling here. Rename failures fall through:
    the reader already refuses the document, so the store stays inert either
    way.
    """
    if platform_compat.is_link_or_junction(path.parent):
        logger.error("agent-tag-policy store %s: %s; parent is a link, not renaming", path, reason)
        return
    global _quarantined_this_boot, _quarantine_repaired
    with _cache_lock:
        _quarantined_this_boot = True
        # A fresh quarantine reopens the question of whether a verified store
        # exists: only ``seed_default_grants``' read-back of its reseed can
        # answer it again.
        _quarantine_repaired = False
    stamp = int(time.time())
    target = path.with_name(f"{path.name}.quarantined-{stamp}")
    # Never overwrite an earlier quarantine: the renamed bytes are the evidence
    # an operator inspects, and a same-second collision would replace them.
    suffix = 1
    while target.exists():
        target = path.with_name(f"{path.name}.quarantined-{stamp}-{suffix}")
        suffix += 1
    try:
        path.rename(target)
        logger.error("agent-tag-policy store %s: %s; quarantined to %s", path, reason, target)
    except OSError:
        logger.error("agent-tag-policy store %s: %s; quarantine rename failed", path, reason)


def _stat_signature(path: Path) -> _StoreSignature | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _parse_rows(raw: Any, *, allow_oversized: bool = False) -> dict[str, tuple[str, bool]]:
    """Parse a loaded store document into ``{tag_id: (policy, status)}``.

    Every malformed row is dropped individually (fail closed per row), so one
    bad entry cannot take the legitimate grants beside it down with it.
    """
    if not isinstance(raw, dict) or raw.get("version") != _SCHEMA_VERSION:
        raise GrantStoreUnreadable("unrecognized schema")
    grants = raw.get("grants")
    if not isinstance(grants, dict):
        raise GrantStoreUnreadable("grants is not an object")
    if len(grants) > _MAX_GRANT_ROWS and not allow_oversized:
        # REJECT rather than truncate: silently dropping rows past the cap
        # would corrupt the effective authorization state while every write
        # that produced it reported success. The reader
        # path converts this into fail-closed zero grants. Writers pass
        # ``allow_oversized`` so an oversized (hand-grown/corrupt) store can
        # still be REPAIRED through revoke — mint separately refuses to add
        # new rows at or past the cap.
        raise GrantStoreUnreadable(f"more than {_MAX_GRANT_ROWS} grant rows")
    rows: dict[str, tuple[str, bool]] = {}
    for tag_id, row in grants.items():
        if not isinstance(tag_id, str) or not tag_id:
            continue
        if not isinstance(row, dict):
            continue
        policy = row.get("policy")
        if not isinstance(policy, str) or policy not in _ROW_POLICIES:
            continue
        # The status bit must be an ACTUAL boolean: a JSON string "false" is
        # truthy, so coercing would let a malformed row mint workflow-state
        # identity. Anything non-boolean fails closed.
        status_raw = row.get("status", False)
        rows[tag_id] = (policy, status_raw is True)
    return rows


def _load_rows() -> dict[str, tuple[str, bool]]:
    """Read the store for the resolver: any failure yields ZERO grants."""
    global _cache, _degraded
    path = _store_path()
    sig = _stat_signature(path)
    if sig is None:
        # The store is GONE (deleted/renamed). The resolver is cache-only, so
        # leaving the old snapshot installed would keep authorizing revoked
        # grants until the next write — clear it so
        # every resolve fails closed to ("none", False). Clear the cache and
        # set the health flag in ONE critical section so a reader cannot pair a
        # healthy flag with the just-cleared cache.
        with _cache_lock:
            _cache = None
            _degraded = "missing"
        return {}
    with _cache_lock:
        if _cache is not None and _cache[0] == sig:
            retry_at = _cache[2]
            if retry_at is None or time.monotonic() < retry_at:
                return _cache[1]
    healthy = False
    read_failed = False
    try:
        raw = _read_bounded_json(path, _MAX_STORE_BYTES)
        if not _provenance_valid(raw):
            raise GrantStoreUnreadable("provenance MAC missing or invalid")
        rows = _parse_rows(raw)
        healthy = True
    except Exception as exc:
        logger.warning("agent-tag-policy store unreadable; resolving zero grants")
        # Cache the fail-closed empty result FOR THIS SIGNATURE: without it,
        # every resolver call re-reads and re-parses the malformed file — and
        # the off-thread ``refresh_cache`` pre-warm caches nothing, so those
        # rereads land synchronously on the gateway event loop (a
        # finding). A rewrite of the store changes the signature and re-reads.
        rows = {}
        read_failed = isinstance(exc, OSError)
    with _cache_lock:
        # Install ONLY if the store still carries the signature this read was
        # taken at: a concurrent authenticated write may have installed a
        # NEWER snapshot while we were parsing, and letting this stale read
        # overwrite it would restore revoked authorization until the next
        # refresh. The writer's install also holds this
        # lock, so the orderings interleave safely: a writer that lands after
        # our re-stat blocks until our install completes and then installs
        # the fresh snapshot last.
        #
        # The health flag is set in THIS SAME critical section as the row
        # install, not a second one: a reader (``capture_grants_snapshot``)
        # takes ``_cache`` and ``_degraded`` together under this lock, so a
        # split install/flag would let it observe a healthy ``_degraded`` paired
        # with our fail-closed empty rows — a reserved tag then reads as a
        # healthy rowless label. Only touch ``_degraded``
        # when we actually install, so a newer concurrent write's health is not
        # clobbered by this stale read.
        #
        # Three outcomes from the install-time re-stat, so a signature change
        # between the opening stat and here cannot leave a stale HEALTHY cache
        # authorizing writes against a store that has since vanished:
        reinstall_sig = _stat_signature(path)
        if reinstall_sig is None:
            # The store vanished (deleted/renamed) mid-read. Clear the cache and
            # mark it missing in this one section — do NOT keep the snapshot we
            # just read, which may already be revoked. Fail closed.
            _cache = None
            _degraded = "missing"
            return {}
        if reinstall_sig == sig:
            # Still the store we read: install our rows and the paired health.
            _cache = (sig, rows, time.monotonic() + _UNREADABLE_RETRY_S if read_failed else None)
            _degraded = None if healthy else "unreadable"
        # Otherwise the signature DIFFERS but the store still exists: a
        # concurrent authenticated write installed a NEWER snapshot (and set its
        # own health) under this lock while we parsed. Leave it — clobbering it
        # with this stale read would restore revoked authorization, the exact
        # case the signature guard exists to prevent.
    return rows


def refresh_cache() -> None:
    """Read and parse the store off the caller's thread of choice.

    The async call sites (the ``chat_tag`` applier, the per-turn board
    context injection) run this via ``asyncio.to_thread`` BEFORE resolving,
    so the full read+parse never happens on the gateway event loop; the
    subsequent sync :func:`resolve_grant` calls then serve the installed
    snapshot and are entirely filesystem-free (the resolver never stats or
    reads — see its docstring).
    """
    _load_rows()


def resolve_grant_record(tag_id: str) -> tuple[str, bool, bool]:
    """Resolve ``(policy, status, row_exists)`` from one cached snapshot.

    Policy and provenance are projected together so a writer installing a new
    snapshot between separate lookups cannot combine values from two versions.
    This function never touches the filesystem and fails closed when no row is
    installed.
    """
    if not tag_id:
        return ("none", False, False)
    snapshot = _cache
    if snapshot is None:
        return ("none", False, False)
    row = snapshot[1].get(tag_id)
    if row is None:
        return ("none", False, False)
    return (row[0], row[1], True)


def resolve_grant(tag_id: str) -> tuple[str, bool]:
    """Resolve ``(policy, status)`` for a tag id from the cached snapshot.

    ``("none", False)`` for an unknown id, an empty id, or when no snapshot
    has been loaded. This function NEVER touches the filesystem: a signature
    miss between an off-thread ``refresh_cache`` and this call must not turn
    into a synchronous read+parse on the gateway event loop (a
    finding) — the resolver serves the immutable snapshot the last refresh
    (or write) installed, and staleness is bounded by the callers'
    refresh-before-resolve discipline. Fail-closed on a missing snapshot.
    """
    policy, status, _row_exists = resolve_grant_record(tag_id)
    return (policy, status)


def has_grant_row(tag_id: str) -> bool:
    """True when the cached snapshot carries a protected row for ``tag_id``.

    Distinct from :func:`resolve_grant`, whose ``("none", False)`` default is
    deliberately indistinguishable from a minted none-row: policy resolution
    must fail closed either way. Existence identifies dashboard-minted tags at
    the PATCH seam. Same snapshot discipline as the resolver: cache-only,
    never touches the filesystem, fail-closed (no snapshot reads as no row).
    """
    return resolve_grant_record(tag_id)[2]


def _read_for_write(path: Path) -> dict[str, Any]:
    """Load the raw document for read-modify-write; refuse when untrustworthy."""
    if not path.exists():
        return {"version": _SCHEMA_VERSION, "grants": {}}
    try:
        raw = _read_bounded_json(path, _MAX_STORE_BYTES)
    except Exception as exc:
        raise GrantStoreUnreadable(str(exc)) from exc
    if not _provenance_valid(raw):
        raise GrantStoreUnreadable("provenance MAC missing or invalid")
    _parse_rows(raw, allow_oversized=True)  # schema check; raises GrantStoreUnreadable
    return raw


def _write_document(path: Path, document: dict[str, Any]) -> None:
    # Directory via the owner-only helper (never a bare mkdir), and the write
    # with ``restrict_to_owner=True`` — it implies 0o600 on POSIX and applies
    # a real owner-only ACL on Windows, where a ``mode=`` argument is a no-op
    # and would leave this authorization store forgeable by another local
    # account (mirrors skill_trust's write).
    _store_dir()
    grants = document.get("grants")
    if isinstance(grants, dict):
        document = dict(document)
        document["provenance"] = _provenance_mac(grants)
    payload = json.dumps(document, indent=2, sort_keys=True) + "\n"
    atomic_write(path, payload, restrict_to_owner=True, fsync=True)
    # Install the fresh snapshot directly: the resolver is cache-only (it
    # never reloads), so a bare invalidation here would
    # leave every grant resolving ("none", False) until the next off-thread
    # refresh. Writers already run off the event loop via ``asyncio.to_thread``.
    global _cache, _degraded
    sig = _stat_signature(path)
    if sig is not None:
        with _cache_lock:
            _cache = (sig, _parse_rows(document, allow_oversized=True), None)
            # A document this process just wrote and re-parsed is a healthy
            # store; a "missing"/"unreadable" flag from an earlier read is over.
            _degraded = None
    fsync_dir(path.parent)


def mint_grant(tag_id: str, *, policy: str, status: bool) -> None:
    """Record (or update) a grant row. Caller is an authenticated dashboard write.

    ``policy`` may be ``"none"``: such a row grants no write authority but
    records dashboard provenance and the protected STATUS bit. Use
    :func:`revoke_grant` only for tag deletion; ordinary PATCH transitions keep
    the identity row.
    """
    if policy not in _ROW_POLICIES:
        raise ValueError(f"not a recordable policy: {policy!r}")
    if not tag_id:
        raise ValueError("empty tag id")
    path = _store_path()
    document = _read_for_write(path)
    grants = document.setdefault("grants", {})
    if tag_id not in grants and len(grants) >= _MAX_GRANT_ROWS:
        # Enforce the cap at WRITE time, before persisting: adding a row the
        # parser refuses (never silently drops) would report
        # success for a grant that never takes effect.
        # Updating an EXISTING row is always allowed. The CRUD callers turn
        # this into a 500 and roll their vocabulary write back.
        raise GrantStoreUnreadable(f"grant store is at its {_MAX_GRANT_ROWS}-row cap")
    grants[tag_id] = {"policy": policy, "status": bool(status)}
    _write_document(path, document)


def revoke_grant(tag_id: str) -> None:
    """Remove a grant row; a missing row is already the revoked state."""
    path = _store_path()
    if not path.exists():
        return
    document = _read_for_write(path)
    grants = document.get("grants", {})
    if tag_id in grants:
        del grants[tag_id]
        _write_document(path, document)


def seed_default_grants(default_status_tag_ids: list[str]) -> bool:
    """One-time seed of the store from TRUSTED CODE CONSTANTS only.

    Runs at boot when the store file does not exist. Rows are minted solely
    for the ids passed in — the caller supplies the DEFAULT workflow-state tag
    ids from the code-level seed vocabulary. ``tags.json`` is never an identity
    source because promoting its rows would turn agent-controlled data into
    authorization. A pre-existing custom tag therefore requires explicit
    dashboard-owner adoption, which is the migration cost of not laundering the
    file's contents into the trust store. Returns True when a store was written;
    never overwrites a store that verifies.

    This is also the store's RECOVERY AUTHORITY, run before any resolver
    traffic. Decisions, in order:

    - The store directory is realized via :func:`_store_dir` FIRST, which
      removes a link or junction planted at the directory name — every read
      and every quarantine rename below happens inside a real directory, so
      a planted link can never carry a rename to an arbitrary target.
    - An UNCERTIFIED store key is quarantined together with the store, and
      trusted constants are reseeded. This covers a token-key rotation too:
      at that moment a legitimate store and a planted self-signed one are
      indistinguishable, so the fail-closed answer is the only safe one, and
      custom tag identity is restored only by explicit dashboard-owner adoption.
    - A store whose rows fail verification under the certified key is
      quarantined and reseeded from trusted constants: forged rows stop
      resolving on the very boot that finds them, not when a human notices.
    - The reseed is READ BACK and verified before authenticated writes may
      land on it (:func:`_mark_reseed_verified`). The quarantine keeps
      REDUCING grants for the process (:func:`store_degraded`), but the
      dashboard-owner adoption that restores a custom tag's identity works on
      this same boot rather than after a restart (:func:`store_write_blocked`).
    """
    _store_dir()  # link guard BEFORE any path read or rename
    path = _store_path()
    try:
        key, certified = _load_store_key()
    except GrantStoreTransientReadError:
        # Fail closed WITHOUT mutation: the key could not be read, which is
        # not evidence about its contents. Quarantining here would turn a
        # transient I/O error into the permanent loss of every custom identity.
        logger.warning("agent-tag-policy store key unreadable at boot; leaving store untouched")
        return False
    if key is not None and not certified:
        # An uncertified key is quarantined UNCONDITIONALLY. A token-key
        # regeneration also lands here and costs the stored grants — that is
        # deliberate: at that moment a legitimate store and an agent-planted
        # self-signed one are cryptographically indistinguishable (the old
        # token key that could tell them apart is gone), so certifying
        # either certifies both, and a forged authorization blessed once
        # persists forever. The loss fails CLOSED (every tag resolves to
        # ``("none", False)``), default status ids re-seed below on this
        # same boot. A custom tag whose identity was quarantined requires
        # explicit dashboard-owner adoption; PATCH cannot recreate provenance.
        _quarantine_store(_store_key_path(), "store key not certified at boot")
        _quarantine_store(path, "store present with an uncertified key")
        key = None
    if path.exists():
        if key is not None and certified:
            try:
                raw_doc = _read_bounded_json(path, _MAX_STORE_BYTES)
            except OSError:
                # Same rule as the key: a document that exists but could not
                # be read is not a forgery. Zero grants this boot, no rename.
                logger.warning("agent-tag-policy store unreadable at boot; leaving store untouched")
                return False
            except Exception:
                # Read fine, but not a document this module wrote (oversized,
                # not JSON): that IS evidence, and it is quarantined below.
                verified = False
            else:
                try:
                    verified = _rows_verify(key, raw_doc)
                except Exception:
                    verified = False
            if verified:
                return False
            _quarantine_store(path, "provenance MAC missing or invalid at boot")
        else:
            _quarantine_store(path, "store present without a certified key")
    if path.exists():
        # Quarantine rename failed; the readers refuse the document, so
        # seeding over it is not required for safety — skip rather than
        # clobber bytes the operator may want to inspect.
        return False
    grants: dict[str, Any] = {}
    for tag_id in default_status_tag_ids:
        if isinstance(tag_id, str) and tag_id:
            grants[tag_id] = {"policy": "add-remove", "status": True}
    try:
        _write_document(path, {"version": _SCHEMA_VERSION, "grants": grants})
    except Exception:
        # A failed seed leaves no store: every tag resolves to "none" until a
        # dashboard write mints a row — closed, never open.
        logger.warning("agent-tag-policy seed failed; store not written", exc_info=True)
        return False
    _mark_reseed_verified(path)
    return True


def _mark_reseed_verified(path: Path) -> None:
    """Reopen the write gate only for a reseed that verifies FROM DISK.

    ``_write_document`` installs the snapshot from the document in memory; a
    quarantine is repaired by what actually reached the file. The document is
    read back through the same bounded reader, provenance chain and parser
    the resolver trusts, and the installed snapshot must carry that file's
    signature. A reseed that does not verify is uninstalled so the resolver
    serves zero grants for it, and the quarantine stays unrepaired -- an
    authenticated write then refuses instead of landing on bytes nobody has
    checked.

    Expected read-back failures are caught by type: ``OSError`` from the file
    reads (including :class:`GrantStoreTransientReadError`), ``ValueError``
    from the bounded reader and the JSON/UTF-8 decode, ``TypeError`` from
    ``hmac.compare_digest`` on a non-ASCII MAC, and
    :class:`GrantStoreUnreadable` from the checks here. Anything else is a
    bug and propagates to the boot caller, but the ``finally`` still
    uninstalls the snapshot first, so an unexpected error fails closed too.
    """
    global _cache, _degraded, _quarantine_repaired
    verified = False
    try:
        raw = _read_bounded_json(path, _MAX_STORE_BYTES)
        if not isinstance(raw, dict):
            raise GrantStoreUnreadable("store document is not an object")
        if not _provenance_valid(raw):
            raise GrantStoreUnreadable("provenance MAC missing or invalid")
        _parse_rows(raw)
        sig = _stat_signature(path)
        with _cache_lock:
            if sig is None or _cache is None or _cache[0] != sig:
                raise GrantStoreUnreadable("installed snapshot is not the written store")
            _degraded = None
            _quarantine_repaired = True
        verified = True
    except (OSError, ValueError, TypeError, GrantStoreUnreadable):
        logger.error("agent-tag-policy reseed does not verify; store not trusted", exc_info=True)
    finally:
        if not verified:
            with _cache_lock:
                _cache = None
                _degraded = "unreadable"


def seed_status_identity_rows(default_status_tag_ids: list[str]) -> bool:
    """Ensure every DEFAULT workflow-state id carries a status-identity row.

    Upgraded installs predate the store, and without a row the applier reads
    a default status tag as non-status: ``set_state`` then skips exclusive-
    peer stripping and two mutually exclusive workflow states persist. Rows
    are minted as ``{"policy": "none", "status": True}``: the identity bit
    CONSTRAINS (peer exclusivity) and grants no agent write authority, so a
    tag id restored into agent-writable tags.json inherits nothing, which is
    what keeps this safe where whole-grant upgrade seeding is not. Ids come
    from TRUSTED CODE CONSTANTS only; existing rows are never touched.
    Returns True when the document was modified.
    """
    ids = [t for t in default_status_tag_ids if isinstance(t, str) and t]
    if not ids:
        return False
    path = _store_path()
    try:
        document = _read_for_write(path)
    except GrantStoreUnreadable:
        # An unreadable store fails closed everywhere else; seeding must not
        # be the write that papers over it.
        logger.warning("status-identity seed skipped: store unreadable", exc_info=True)
        return False
    grants = document.setdefault("grants", {})
    missing = [t for t in ids if t not in grants]
    if not missing or len(grants) + len(missing) > _MAX_GRANT_ROWS:
        return False
    for tag_id in missing:
        grants[tag_id] = {"policy": "none", "status": True}
    try:
        _write_document(path, document)
    except Exception:
        logger.warning("status-identity seed failed; store unchanged", exc_info=True)
        return False
    return True


# ── Grants a restore carried: pending until the owner confirms them ──────────
#
# A snapshot carries each custom tag's grant POLICY only, never its status bit
# (the confirm mints with the tag's current status) and never its MAC: the MAC
# is under the source install's own store key, which is
# certified by a secret that stays on that host. A restore writes what the
# bundle carried to the pending list below, inside this same protected leaf,
# and signs nothing in the grant store. A pending entry authorizes NOTHING: the
# resolver reads only the signed store, so a restored custom tag resolves
# ``("none", False)`` exactly as a never-adopted one does. Only the owner's
# adoption action (``api_chat_tag_adopt``) turns a pending entry into a grant,
# after the owner has seen its policy, and that mint is the ordinary
# authenticated write signed with THIS host's store key.
#
# The pending list carries its own MAC under ``token_signing.key`` with a
# separate domain, so a file planted or edited in this leaf is refused whole
# rather than shown to the owner as what the bundle carried. The MAC proves the
# list was written by this host's restore; it is not a grant and grants nothing.

_PENDING_FILENAME = "pending-grants.json"
_PENDING_DOMAIN = b"kiro-crew:chat-tag-grants:pending:v1\x00"

#: The policies worth carrying. A ``none`` row grants nothing, so confirming it
#: would be the plain adoption the owner already has.
_CARRIED_POLICIES = frozenset({"add-remove", "add-only"})


def _pending_path() -> Path:
    return config_dir() / _STORE_SUBDIR / _PENDING_FILENAME


def _pending_mac(entries: dict[str, Any]) -> str:
    payload = _PENDING_DOMAIN + json.dumps(entries, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hmac.new(token_secret.get_persisted_secret(), payload, hashlib.sha256).hexdigest()


def _carried_entries(raw: Any) -> dict[str, str]:
    """Strictly parse ``{tag_id: {"policy"}}`` into ``{tag_id: policy}``; raise on anything else.

    One bad entry refuses the whole document: this is either a list this module
    wrote or one it did not, and a partial reading of the latter is still a
    reading of something nobody signed. A row carrying any key besides
    ``policy`` is refused like any other malformed row.
    """
    if not isinstance(raw, dict) or len(raw) > _MAX_GRANT_ROWS:
        raise GrantStoreUnreadable("carried grants are not an object under the row cap")
    entries: dict[str, str] = {}
    for tag_id, row in raw.items():
        if not is_grantable_tag_id(tag_id) or tag_id in DEFAULT_TAG_IDS:
            raise GrantStoreUnreadable("carried grant names a tag id that cannot carry one")
        if not isinstance(row, dict) or set(row) != {"policy"}:
            raise GrantStoreUnreadable("carried grant row has the wrong shape")
        policy = row["policy"]
        if not isinstance(policy, str) or policy not in _CARRIED_POLICIES:
            raise GrantStoreUnreadable("carried grant row has an invalid policy")
        entries[tag_id] = policy
    return entries


def carried_grants_from_store(home: Path) -> dict[str, dict[str, Any]]:
    """The custom grants *home*'s store holds, for a snapshot to carry (``{}`` for none).

    Read by the SOURCE host's snapshot, outside any sandbox. Only a store whose
    rows verify under its certified key is carried: a store the source itself
    would quarantine at boot is not this install's grants. Default workflow
    states are left out (every host seeds them) and so are ``none`` rows.
    Raises ``OSError`` when a file is there but cannot be read, and
    :class:`GrantStoreUnreadable` when the store is there but does not verify:
    either way the snapshot records an omission, not an empty set of grants.
    """
    # The folder is screened for links below; a linked store FILE is followed, and
    # whatever it reaches must verify under a key this host's own secret certifies,
    # which a planted file cannot carry.
    store_dir = home / _STORE_SUBDIR
    path = store_dir / _STORE_FILENAME
    # Only a missing folder, or a missing store in a real folder, is "no store".
    # lstat, not exists(): exists() reads an error as absence on newer Pythons.
    # Any other entry or error is one this read cannot use: an omission, not an
    # empty set, so a --keep prune does not drop the last bundle holding grants.
    try:
        folder = store_dir.lstat()
    except FileNotFoundError:
        return {}
    if not stat.S_ISDIR(folder.st_mode) or platform_compat.is_link_or_junction(store_dir):
        raise GrantStoreUnreadable("the store folder is not a real directory")
    try:
        path.lstat()
    except FileNotFoundError:
        return {}
    if not path.is_file():
        raise GrantStoreUnreadable("the store is not a regular file")
    try:
        if not (store_dir / _STORE_KEY_FILENAME).is_file():
            raise GrantStoreUnreadable("the store has no key file")
        key_doc = _read_bounded_json(store_dir / _STORE_KEY_FILENAME, _MAX_STORE_KEY_BYTES)
        key = bytes.fromhex(key_doc["key"])
        if len(key) < 32 or not hmac.compare_digest(str(key_doc["cert"]), _key_cert(key)):
            raise GrantStoreUnreadable("the store key is not certified")
        raw = _read_bounded_json(path, _MAX_STORE_BYTES)
        if not isinstance(raw, dict) or not _rows_verify(key, raw):
            raise GrantStoreUnreadable("the store rows do not verify")
        rows = _parse_rows(raw)
    except OSError:
        raise  # could not be read this instant: the snapshot records an omission
    except Exception as exc:
        logger.warning("agent-tag-policy store not carried: it does not verify")
        if isinstance(exc, GrantStoreUnreadable):
            raise
        raise GrantStoreUnreadable("the store does not verify") from exc
    carried = {
        tag_id: {"policy": policy}
        for tag_id, (policy, _status) in rows.items()
        if policy in _CARRIED_POLICIES
        and is_grantable_tag_id(tag_id)
        and tag_id not in DEFAULT_TAG_IDS
    }
    return carried


def parse_carried_grants(raw: Any) -> dict[str, str]:
    """Validate a bundle's carried-grants document into ``{tag_id: policy}``.

    Raises :class:`GrantStoreUnreadable` for anything else.
    """
    if not isinstance(raw, dict) or raw.get("version") != _SCHEMA_VERSION:
        raise GrantStoreUnreadable("unrecognized carried-grants schema")
    return _carried_entries(raw.get("grants"))


def _write_pending(entries: dict[str, str]) -> None:
    path = _pending_path()
    if not entries:
        path.unlink(missing_ok=True)
        return
    _store_dir()
    rows = {t: {"policy": p} for t, p in sorted(entries.items())}
    document = {"version": _SCHEMA_VERSION, "grants": rows, "mac": _pending_mac(rows)}
    atomic_write(
        path, json.dumps(document, indent=2, sort_keys=True) + "\n", restrict_to_owner=True
    )


def _read_pending_or_raise() -> dict[str, str]:
    """The verified pending list, ``{tag_id: policy}``; ``{}`` when absent or it does not verify.

    Raises when the list could not be READ (an I/O error, no secret to check
    it with): that says nothing about its contents, so a writer removing an
    entry must not take it as "nothing pending".
    """
    path = _pending_path()
    # Not Path.exists(): from Python 3.14 it reads a failed probe (EIO) as absent.
    if platform_compat.stat_unless_absent(path) is None:
        return {}
    try:
        raw = _read_bounded_json(path, _MAX_STORE_BYTES)
        if not isinstance(raw, dict) or raw.get("version") != _SCHEMA_VERSION:
            raise GrantStoreUnreadable("unrecognized pending-grants schema")
        mac, rows = raw.get("mac"), raw.get("grants")
        if not isinstance(mac, str) or not isinstance(rows, dict):
            raise GrantStoreUnreadable("pending grants carry no MAC")
        if not hmac.compare_digest(mac, _pending_mac(rows)):
            raise GrantStoreUnreadable("pending grants MAC invalid")
        return _carried_entries(rows)
    except (ValueError, TypeError, RecursionError, GrantStoreUnreadable):
        # TypeError: ``compare_digest`` refuses a non-ASCII MAC; RecursionError:
        # a document nested past the JSON parser's depth. Both are a list that
        # does not verify, not one that could not be read.
        logger.warning("pending tag grants refused: the list does not verify")
        return {}


def read_pending_grants() -> dict[str, str]:
    """The verified pending list, ``{tag_id: policy}``; ``{}`` when absent or refused.

    A document that does not verify is refused WHOLE and logged: nothing from
    it is shown to the owner or confirmable.
    """
    try:
        return _read_pending_or_raise()
    except Exception:
        logger.warning("pending tag grants refused: the list could not be read")
        return {}


def vocabulary_tag_ids() -> set[str]:
    """The tag ids in the data home's ``tags.json``, read bounded.

    A restore keeps a carried grant only for an id this returns. That narrows
    what the owner is offered; it is not authority, since agents can write this
    file: only the owner's confirm signs a grant. The file is read the way the
    tag store loads it: one leading UTF-8 byte-order mark is accepted, and a row
    that is not an object with a non-empty string ``id`` is skipped, as the
    store keeps such a row on disk without making it a tag. Raises ``OSError``
    or ``ValueError`` for a file that is missing, unparsable or not a list, so
    the caller records nothing rather than guessing.
    """
    try:
        rows = loads_user_json(_read_bounded_text(config_dir() / "tags.json", _MAX_STORE_BYTES))
    except RecursionError as exc:
        raise ValueError(str(exc)) from exc
    if not isinstance(rows, list):
        raise ValueError("not a list")
    return {
        row["id"]
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("id"), str) and bool(row["id"])
    }


def add_pending_grants(carried: dict[str, str], *, keep: set[str] | None = None) -> int:
    """Add a restore's carried grants to the pending list; returns how many it holds.

    The restore's only write in this leaf. Entries already pending stay unless
    the bundle names the same tag, which then takes the bundle's, or *keep* is
    given and does not name it (the tag is gone). An existing list that
    does not verify is replaced: it confirms nothing either way. One that could
    not be READ raises instead, so the entries in it are not lost.
    """
    entries = _read_pending_or_raise()
    if keep is not None:
        entries = {tag_id: row for tag_id, row in entries.items() if tag_id in keep}
    entries.update(carried)
    if len(entries) > _MAX_GRANT_ROWS:
        raise GrantStoreUnreadable(f"more than {_MAX_GRANT_ROWS} pending grants")
    _write_pending(entries)
    return len(entries)


def drop_pending_grant(tag_id: str) -> str | None:
    """Remove *tag_id* from the pending list (the owner confirmed, declined or deleted it).

    Returns the policy it removed, or ``None`` when there was none, from the same
    read the removal used, so a caller that may need to put it back holds exactly
    what left the list. Raises when the list could not be read or rewritten, so a
    caller never reports the entry gone while it is still there.
    """
    entries = _read_pending_or_raise()
    dropped = entries.pop(tag_id, None)
    if dropped is not None:
        _write_pending(entries)
    return dropped
