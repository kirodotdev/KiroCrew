"""OAuth-style refresh tokens for the KiroCrew dashboard.

Adds a paired refresh cookie alongside the existing access cookie
(``mc_token_<port>``) so users do not need to re-mint via the
``kirocrew token`` URL every ~20 hours.

Design (full spec in ``docs/system-specs/modules/dashboard-token-auth.md``):

- Refresh cookie ``mc_refresh_<port>`` is path-restricted to
  ``/api/auth/refresh`` — narrower attack surface than the access cookie.
- Lifetime up to 30 days (``MAX_REFRESH_TTL_SECS``), HMAC-signed with the
  same persistent ``token_signing.key`` secret as the access cookie.
- Rotation-on-use: each ``/api/auth/refresh`` call mints a fresh pair and
  marks the prior ``jti`` consumed.
- Reuse detection (RFC 6819 §5.2.2.3): a consumed ``jti`` presented again
  outside the multi-tab grace window auto-revokes the entire chain.
- 60-second same-IP grace window absorbs benign multi-tab races.
- Peer binding: a chain opened by a daemon-verified tailnet peer records that
  peer, and only that peer may rotate it (see ``bind_chain_peer``).
- Persistence: ``~/.kiro/crew/refresh_chains.json`` (mode ``0600``).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Mapping

from kiro_crew import platform_compat
from kiro_crew.atomic_write import (
    atomic_write,
    fsync_dir,
    replace_with_retry,
    retry_read_sharing_window,
)
from kiro_crew.config import write_provenance
from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard.boot_id import current_boot_id
from kiro_crew.dashboard.revocation_gen import (
    current_revocation_gen,
    current_revocation_gen_or_none,
)
from kiro_crew.dashboard.token_secret import _get_secret, auth_store_staging_dir
from kiro_crew.dashboard.urls import dashboard_path_prefix

if TYPE_CHECKING:
    from aiohttp import web

logger = logging.getLogger(__name__)


# --- Constants ---------------------------------------------------------------

# Maximum refresh-cookie lifetime. After this much idle time the user
# will be forced through the regular ``kirocrew token`` URL flow again
# to start a fresh chain.
MAX_REFRESH_TTL_SECS = 30 * 86400  # 30 days

# Cookies are path-restricted so they are only sent on the refresh
# endpoint, never on regular dashboard traffic.
#
# Scope = "/api/auth" (NOT "/api/auth/refresh") so the cookie is also
# sent to "/api/auth/logout" — without this, logout cannot read the
# refresh cookie and chain revocation silently fails. The HttpOnly +
# SameSite=Lax + same-origin Origin-check protections are unchanged;
# only the path scope is one segment broader so logout works. Any
# future "/api/auth/*" handler that should NOT see the refresh cookie
# must add its own scrubbing — but that's a deliberate choice we'd
# rather make than have logout silently no-op.
#
# Behind a prefix-stripping proxy the browser-facing path is
# ``<prefix>/api/auth``: writers take it from ``refresh_cookie_path``.
REFRESH_COOKIE_PATH = "/api/auth"

# Per-port cookie name prefixes. Browser cookies are NOT isolated by port
# (RFC 6265 §8.5), so on 127.0.0.1 every gateway instance ever run on a
# different port leaves its own ``mc_token_<port>`` / ``mc_refresh_<port>``
# pair in the single shared cookie jar. Nothing pruned them, so the Cookie
# header grew without bound until it crossed aiohttp's ``max_field_size``
# and every request 400'd (``LineTooLong``) inside the C parser, before any
# handler could run. Callers expire the OTHER-port pairs on a successful
# auth so the jar self-trims — see ``foreign_port_cookies``.
ACCESS_COOKIE_PREFIX = "mc_token_"
REFRESH_COOKIE_PREFIX = "mc_refresh_"
ACCESS_COOKIE_PATH = "/"

# Only trim the jar once it is actually approaching the header limit. Below
# this, per-port cookies coexist untouched — so a developer legitimately
# running two LIVE gateways in one browser (e.g. the main instance plus an
# isolated test pod) does not have one session's refresh expire the other's
# cookie. Pruning kicks in only when accumulation (mostly dead ports whose
# gateways no longer exist) genuinely threatens overflow. 6 KiB leaves ample
# headroom under the raised 32 KiB parser limit AND under the stock 8190-byte
# default any fronting proxy might still enforce.
COOKIE_JAR_PRUNE_THRESHOLD_BYTES = 6 * 1024

# Multi-tab grace window: a jti consumed within this many seconds is
# still accepted from the same chain + same source IP. The handler
# returns the most-recently-issued replacement pair instead of
# minting yet another rotation. Outside this window, reuse is
# treated as theft and the chain is revoked.
REFRESH_GRACE_SECS = 60

# Verified-device grace window: how long the chain head of a chain bound to one
# tailnet NODE (a ``ts:node:`` peer key) may still be replayed, when the caller has
# just been verified as that node. A phone's home-screen web app can be suspended
# after the server rotated its cookie and before the new ``Set-Cookie`` was stored,
# so it comes back minutes later presenting the head it already spent. The caller's
# identity was checked against the chain's pinned node before reuse detection runs,
# so such a replay comes from the device the session belongs to, and the source-IP
# test cannot tell devices apart behind ``tailscale serve`` (every request reaches
# the gateway from 127.0.0.1). It equals the access token's lifetime
# (``token_auth_tokens.MAX_SESSION_TTL_SECS``), so the access token in the pair
# this re-serves is still live; defined here rather than imported to keep this
# module's imports light, and pinned equal by a test. Only the head qualifies: an
# older consumed jti, a login-scoped or unbound chain, and an unverified caller
# keep the 60-second rule above. The refresh handler asks for this window only for a
# connection the kernel proves came from ``tailscaled``, and serves the pair only
# while its access token can still be set as a cookie.
REFRESH_PEER_GRACE_SECS = 20 * 3600

# Prefix of a peer key that names one tailnet node (``tailnet.peer_pin_key``). A
# login-scoped key names a person, whose other devices it also matches, so it does
# not show that a replay came from the device the session was issued to.
_NODE_PEER_KEY_PREFIX = "ts:node:"


class SuccessorRotationPending(Exception):
    """A verified-device replay arrived while the head's replacement is being rotated.

    The cached pair then holds a refresh token that is already spent, so it must not
    be served; the replay is not reuse either. The caller answers with a retry.
    """


def _longest_grace_window(entry_peer_key: str) -> float:
    """The longest window a grace entry bound to *entry_peer_key* can ever answer."""
    if entry_peer_key.startswith(_NODE_PEER_KEY_PREFIX):
        return REFRESH_PEER_GRACE_SECS
    return REFRESH_GRACE_SECS


def _grace_window(entry_peer_key: str, caller_peer_key: str) -> float:
    """How long a grace entry bound to *entry_peer_key* answers *caller_peer_key*.

    The long window applies only when the caller was verified as exactly the node
    the entry was recorded for; anything else gets :data:`REFRESH_GRACE_SECS`.
    """
    if caller_peer_key and caller_peer_key == entry_peer_key:
        return _longest_grace_window(entry_peer_key)
    return REFRESH_GRACE_SECS


def grace_clock_now() -> float:
    """Seconds on the clock the multi-tab grace window is aged on beside the wall clock.

    The platform deadline clock (``platform_compat.deadline_now()``): on Linux, macOS and
    Windows a wall-clock step cannot move it and a host suspend does not stop it. Only
    differences between two readings in this process mean anything.
    """
    return platform_compat.deadline_now()


# Longest a duplicate refresh waits for the rotation write that is still in flight for its
# own jti. Past it the duplicate is answered as retryable instead of being judged on a state
# that has not settled.
REFRESH_PENDING_WAIT_SECS = 15.0

#: Why :func:`validate_refresh_token` refuses a chain with no ``family`` claim: one
#: minted before credential families, which cannot be told from an app's chain.
PRE_FAMILY_CHAIN_REASON = "chain predates credential families"

# Grace acceptance is CHAIN-HEAD-ONLY. We retain exactly ONE recently-consumed
# jti per chain — the single most-recently-rotated one (the chain head) — as
# the authenticator for a same-IP, in-window replay. A bounded history of the
# last N consumed jtis would let several lagging tabs each authenticate a benign
# race, but it deliberately weakens the RFC 6819 §5.2.2.3 reuse signal (any of
# the last N consumed jtis, replayed same-IP within the window, resolves to the
# live head instead of tripping chain revocation).
# The maintainer chose the STRONGER posture: only the chain head is accepted, so
# any OLDER rotated jti replayed within the window is treated as token reuse and
# revokes the chain. This keeps an undiluted theft signal at the cost of some
# multi-tab UX (a second stale tab racing a refresh may be logged out). The
# single-tab / single-refresh false-revocation race (a duplicate request
# presenting the just-consumed head) is still absorbed. Keep this behaviour and
# the spec (``docs/system-specs/modules/dashboard-token-auth.md`` — "Multi-tab
# grace window") in sync.

# Persistence file name (resolved against ``config_dir()`` lazily so
# imports stay cheap).
_STATE_FILE_NAME = "refresh_chains.json"

#: The persisted record lists, in the order ``_persist`` writes them. Named once
#: so ``_load`` cannot check a different set than ``_persist`` produces.
_RECORD_KEYS = ("consumed_jtis", "revoked_chains", "chain_peers")


# --- Persisted-record decoding -----------------------------------------------


def _record_list(data: object, key: str) -> list[dict] | None:
    """Return ``data[key]``'s mapping records, or ``None`` if it is CORRUPT.

    The one place every persisted record list is decoded, and the one place that
    distinguishes the two cases a bare ``.get(key, [])`` collapses together:

    - **absent** (no such key) -> ``[]``. A fresh install has no records, and an
      install that never revoked anything has no ``revoked_chains``. Nothing was
      lost, so empty is the truth.
    - **present but not a list** (``{"revoked_chains": null}``, a scalar, an
      object) -> ``None``, meaning CORRUPT. Records existed and cannot be read.

    That distinction is load-bearing, because these lists are security controls,
    not a cache. Reading a corrupt ``revoked_chains`` as empty makes
    ``is_chain_revoked`` answer False for a chain that ``POST /api/auth/logout``
    already killed, so a stolen refresh cookie rotates into fresh credentials --
    and nothing self-corrects it: reuse detection only re-fires on a jti replay
    the attacker need not cause, so the window persists until an unrelated logout
    or restart. Same shape for ``consumed_jtis`` (RFC 6819 §5.2.2.3 reuse
    detection) and ``chain_peers`` (the device binding, whose loss makes a chain
    replayable from any allowed node). :meth:`_load` therefore marks the store
    DEGRADED on ``None`` and :func:`validate_refresh_token` refuses to rotate,
    rather than silently dropping the control.

    A non-mapping ELEMENT is different again and is simply filtered: the callers'
    per-field guards already skip it, and one junk entry beside good ones is not
    evidence the good ones are untrustworthy.

    Note what this does NOT change: an unparseable FILE keeps starting empty
    (see :meth:`_load`; one that fails to read degrades). ``atomic_write`` makes a torn write
    impossible, so a file that will not parse at all is better read as "not our
    state" than as "our records, lost" -- and that behaviour is pinned by
    ``test_tr_i_17_corrupted_state_file_starts_empty``.

    Deliberately a chokepoint rather than three guards: the original crash was
    reported against ``chain_peers`` alone, but it was never specific to that
    key, and guarding only the reported one leaves the identical defect on its
    two siblings.
    """
    if not isinstance(data, dict):
        return None
    if key not in data:
        return []
    raw = data.get(key)
    if not isinstance(raw, list):
        # Logs the JSON field NAME and a type name, never a record value. The
        # rule fires on the format string itself, whose "refresh_tokens:"
        # prefix contains "token".
        logger.warning(  # nosemgrep: python-logger-credential-disclosure
            "refresh_tokens: %s is %s, not a list; refusing to rotate until repaired",
            key,
            type(raw).__name__,
        )
        return None
    return [entry for entry in raw if isinstance(entry, dict)]


# --- State manager -----------------------------------------------------------


class RefreshStateManager:
    """Thread-safe state for refresh-token rotation and chain revocation.

    Persists consumed-``jti``, revoked-``chain_id`` and per-chain peer-binding
    records to disk so reuse-detection and identity-binding state survive
    gateway restarts. Atomic-rename writes guard against truncation on crash.

    The multi-tab grace state (``_grace_replacements``) is deliberately
    IN-MEMORY only — it is never serialized by ``_persist()``/``_load()``.
    A gateway restart that lands inside a 60s grace window therefore drops the
    grace entry while ``consumed_jtis`` survives, so a lagging tab's in-flight
    refresh could still hit reuse-detection. This is a rare, self-correcting
    window (the user simply re-mints via the ``kirocrew token`` URL) and keeping
    short-lived race state off disk avoids persisting live token material.
    Because the entry never outlives the process, its age is measured on the wall
    clock and also on :func:`grace_clock_now`, a clock that keeps counting through a
    suspend (``CLOCK_BOOTTIME`` on Linux). So a wall clock set back cannot keep it
    alive past the window, even across a suspend. The refresh handler takes both
    samples when it starts on the request. An entry for a chain bound to one tailnet
    node is kept for up to ``REFRESH_PEER_GRACE_SECS`` instead, so that node can
    recover a lost rotation response (see ``grace_replacement``); a restart still
    drops it.
    """

    def __init__(self, state_path: Path | None = None) -> None:
        # Guards the in-memory records and the degraded mark, and is never held across file
        # I/O: the event loop takes it for every refresh check (see ``_persist``).
        self._lock = threading.Lock()
        # Serializes one whole mutate -> evict -> persist -> rollback sequence. ``_lock`` alone
        # is not enough: it guards each step, so two concurrent rotations can interleave
        # between them, and then one thread's write snapshots the OTHER's half-applied
        # mutation. If that other thread's own write then fails and it rolls its memory back,
        # the jti it retired is already on disk with no grace entry beside it, and the next
        # start reads that as a reuse and revokes the chain.
        #
        # A second lock rather than making ``_lock`` reentrant, because the sequence spans
        # calls that each take ``_lock`` for themselves and a plain Lock is what those already
        # expect. LOCK ORDER, and it is the whole safety argument: this one is taken FIRST and
        # ``_lock`` inside it, never the reverse.
        self._write_sequence_lock = threading.Lock()
        # jti -> session_exp (eviction floor)
        self._consumed_jtis: dict[str, float] = {}
        # chain_id -> exp (the latest member's session_exp)
        self._revoked_chains: dict[str, float] = {}
        # chain_id -> (peer_key, exp) for a chain opened by a daemon-verified
        # tailnet peer. A peer key is an IDENTIFIER, not a credential (see
        # tailnet.peer_pin_key), so unlike the grace replacements this is safe to
        # persist — and it MUST be, or a gateway restart would silently downgrade
        # every bound chain to unbound, which is the shape of gap this record
        # exists to close.
        self._chain_peers: dict[str, tuple[str, float]] = {}
        # chain_id -> (jti, ts, ip, replacement_pair_json, steady_ts) for the single
        # most-recently-consumed jti on the chain (the CHAIN HEAD). The
        # multi-tab grace window re-serves this replacement pair instead of
        # minting yet another rotation when the just-consumed head jti is
        # replayed same-IP within the window.
        #
        # Exactly ONE entry per chain (chain-head-only): each consumption
        # OVERWRITES the prior entry, so only the newest jti authenticates a
        # grace replay. An older rotated jti no longer matches and is treated
        # as token reuse — preserving the undiluted RFC 6819 §5.2.2.3 theft
        # signal. The recorded replacement always carries the current live
        # head token, so re-serving it can never roll a shared cookie jar back
        # to an already-consumed jti.
        #
        # The fifth field is the write's ``grace_clock_now()`` reading. The sixth is the
        # peer key the rotation bound the chain to ("" for an unbound chain); it decides
        # whether the verified-device window applies.
        self._grace_replacements: dict[str, tuple[str, float, str, str, float, str]] = {}
        # The rotation whose write is in flight, per chain: ``(jti, ip, done)``. Set in the
        # same critical section that marks the jti consumed and removed in the one that
        # installs the grace entry or rolls the mark back, so a duplicate refresh that finds a
        # consumed jti with no grace entry can tell "the write has not landed yet" from "this
        # jti was spent long ago". ``done`` is set only after that removal.
        self._pending_rotations: dict[str, tuple[str, str, threading.Event]] = {}
        # Record keys whose persisted value was present but unreadable. Non-empty
        # means the security controls this store enforces cannot be trusted, so
        # ``validate_refresh_token`` refuses every rotation until the file is
        # repaired -- see ``_record_list`` for why empty is not a safe reading.
        self._corrupt_keys: tuple[str, ...] = ()
        # Why a write could not be published, or "" when the last one landed. A record this
        # store accepted but could not persist is the same class of untrustworthy as one it
        # could not READ: the next start would load a store missing that revocation and read
        # it as "nothing revoked". So it degrades the store rather than logging and moving
        # on, and validation fails closed until a later write succeeds.
        self._persist_failure: str = ""
        # Why the state file is there but could not be read (e.g. another process holds it
        # without read sharing on Windows), or "". Degrades the store like a corrupt key, but
        # ``degraded_reason`` re-tries the read so it clears by itself once the holder lets go.
        self._unreadable: str = ""
        self._state_path = state_path
        self._load()

    # -- public API --

    def mark_consumed(
        self,
        jti: str,
        chain_id: str,
        exp: float,
        ip: str,
        replacement: str,
        peer_key: str = "",
    ) -> bool:
        """Record that ``jti`` was used to mint ``replacement``.

        Returns whether the record was PERSISTED. A caller that publishes a replacement pair
        must treat ``False`` as a failure and withhold it: the in-memory state says the jti is
        spent, but nothing on disk does, so the next start would accept it again.

        On ``False`` the in-memory writes are ROLLED BACK, so the presented token is left
        exactly as usable as the caller's own refusal message says it is. Note that the store
        marks itself degraded on the same failure and its reader fails closed on that mark,
        so while the process stays up every refresh is refused regardless -- the rollback is
        what keeps memory from claiming a rotation that no client ever received.

        ``replacement`` is the JSON-encoded payload we returned to the
        client (so the multi-tab grace window can return the same pair).

        ``peer_key`` re-stamps the chain's peer binding with the rotation's own
        expiry. Passed here rather than through a second call so one rotation
        still costs exactly one state write — and so a bound chain can never
        record a consumption without also carrying its binding forward.

        Auto-evicts expired entries on each call so the on-disk file
        cannot grow without bound (e.g. an attacker pumping rotations
        with a stolen refresh cookie before reuse-detection fires).
        """
        # One sequence at a time. Without this the mutation, the write and the rollback are
        # three separately-locked steps, so a concurrent rotation can persist a snapshot that
        # already holds this call's mutation -- and then a rollback here retires a jti that is
        # on disk, which the next start reads as a reuse.
        with self._write_sequence_lock:
            done = threading.Event()
            try:
                return self._mark_consumed_locked(
                    jti, chain_id, exp, ip, replacement, peer_key, done
                )
            finally:
                # Normally a no-op: both outcomes below removed the record already. It keeps
                # an exception out of ``_persist`` from leaving a waiter's record behind.
                with self._lock:
                    entry = self._pending_rotations.get(chain_id)
                    if entry is not None and entry[2] is done:
                        del self._pending_rotations[chain_id]
                done.set()

    def _mark_consumed_locked(
        self,
        jti: str,
        chain_id: str,
        exp: float,
        ip: str,
        replacement: str,
        peer_key: str,
        done: threading.Event,
    ) -> bool:
        """Body of :meth:`mark_consumed`; the caller holds ``_write_sequence_lock``."""
        with self._lock:
            # Captured BEFORE the mutation so a write that never reaches disk can be undone
            # exactly. Restoring the prior value rather than deleting matters for a chain
            # that already had a peer binding or a grace entry: dropping those would retire
            # a record this rotation was not asked to touch.
            jti_was_consumed = jti in self._consumed_jtis
            prior_peer = self._chain_peers.get(chain_id)
            self._consumed_jtis[jti] = exp
            self._pending_rotations[chain_id] = (jti, ip, done)
            if peer_key:
                self._chain_peers[chain_id] = (peer_key, exp)
        self.evict_expired()
        # THIS call's own result, not the store-wide degraded mark. Rotations run
        # concurrently under asyncio.to_thread, so the shared field can already carry
        # another thread's failure -- and rolling back on that would retire a jti whose
        # own write reached disk, leaving the next start to read it as a reuse and revoke
        # the chain. Degrading the store is also not enough on its own: the mark gates
        # validation in THIS process, while the record meant to retire this jti is only in
        # memory, so a restart loads a file that never saw it, clears the mark with it, and
        # the spent token authenticates again. The caller has to be able to decline to
        # publish, which it cannot do if this reports success either way.
        failure = self._persist()
        if failure:
            # Undo the jti and peer writes as well. The caller declines to publish and tells
            # the client its token was NOT rotated, so leaving the jti marked spent would
            # contradict that in memory: the presented token is the one the client still
            # holds. The grace payload was never installed, so there is nothing to undo
            # for it. Eviction's own removals are left alone -- an expired entry is gone on
            # its own merits, not because of this write.
            with self._lock:
                if not jti_was_consumed:
                    self._consumed_jtis.pop(jti, None)
                if peer_key:
                    if prior_peer is None:
                        self._chain_peers.pop(chain_id, None)
                    else:
                        self._chain_peers[chain_id] = prior_peer
                self._pending_rotations.pop(chain_id, None)
            return False
        # Installed only once the write landed, so a replay can never be handed a
        # replacement whose rotation the caller then declines to publish. Until here the
        # jti reads as consumed and the peer as bound (reuse detection fails closed), and
        # a same-IP replay finds no grace entry but does find the pending record. Chain-head-
        # only: record ONLY this (the newest) consumed jti as the grace authenticator,
        # overwriting any prior entry for the chain. Only that newest jti authenticates a
        # same-IP replay; an older rotated one trips reuse-detection instead.
        with self._lock:
            self._grace_replacements[chain_id] = (
                jti,
                time.time(),
                ip,
                replacement,
                grace_clock_now(),
                peer_key,
            )
            self._pending_rotations.pop(chain_id, None)
        return True

    def await_pending_rotation(
        self,
        chain_id: str,
        jti: str,
        ip: str,
        timeout: float = REFRESH_PENDING_WAIT_SECS,
    ) -> bool:
        """Wait for the in-flight rotation of ``jti`` on ``chain_id`` from ``ip``, if any.

        Returns whether such a rotation was pending when called. It blocks for at most
        ``timeout`` seconds, so it belongs on a worker thread, never the event loop. A
        pending rotation for a different jti or a different address does not match: that
        duplicate is not the benign same-client race and is judged as reuse.

        The caller re-reads :meth:`grace_replacement` afterwards. It holds the replacement
        only if the write landed; a failed or timed-out write leaves it absent.
        """
        with self._lock:
            entry = self._pending_rotations.get(chain_id)
        if entry is None or entry[0] != jti or entry[1] != ip:
            return False
        entry[2].wait(timeout)
        return True

    def is_consumed(self, jti: str) -> bool:
        with self._lock:
            return jti in self._consumed_jtis

    def bind_chain_peer(self, chain_id: str, peer_key: str, exp: float) -> None:
        """Record that ``chain_id`` may only be rotated for ``peer_key``.

        Called at initial mint (the ``?token=`` exchange) and re-stamped on each
        rotation. The binding is ALSO signed into the refresh token itself; this
        server-side copy is a second, independent authority: a signed claim binds
        only a chain whose mint path remembered to set it. A record the presented
        token cannot influence is what makes a forgetful mint path fail closed
        rather than unbound.

        An empty ``peer_key`` is a no-op rather than a stored empty: absent means
        "unbound, today's semantics", and writing a blank record would make an
        unbound chain indistinguishable from a bound one whose key was lost.
        """
        if not peer_key:
            return
        # Same sequence lock as the other two writers, because this one mutates, evicts and
        # persists exactly as they do: without it a concurrent rotation's write can snapshot
        # this binding half-applied, and if that rotation's own write then fails it rolls its
        # own records back while this one is already on disk.
        with self._write_sequence_lock:
            with self._lock:
                self._chain_peers[chain_id] = (peer_key, exp)
            self.evict_expired()
            self._persist()

    def degraded_reason(self) -> str:
        """Why this store cannot be trusted, or ``""`` when it can.

        Non-empty in two cases, and they are the same failure seen from either side.

        A persisted record list was present but unreadable, which would otherwise read as
        "no revocations, no consumed jtis, no device bindings" -- i.e. as every control
        being satisfied.

        Or a record this store ACCEPTED could not be published. The caller above has already
        reported a successful rotation or logout by then, so a silent failure means the next
        start loads a store missing that revocation and reads it the same way. Reporting it
        here is what turns a lost write into a refusal instead of a bypass.

        Callers fail closed on it, mirroring how ``validate_refresh_token`` already treats an
        unreadable revocation counter.
        """
        # Same lock as every writer, so no write runs against the half-loaded store, and the
        # mark is cleared only after the records are in memory. Not waited for: the logout
        # route calls this on the event loop, and a busy lock just means "re-try next call".
        if self._unreadable and self._write_sequence_lock.acquire(blocking=False):
            try:
                if self._unreadable and self._load():
                    self._unreadable = ""
            finally:
                self._write_sequence_lock.release()
        with self._lock:
            reasons = []
            if self._unreadable:
                reasons.append(self._unreadable)
            if self._corrupt_keys:
                reasons.append("unreadable persisted state: " + ", ".join(self._corrupt_keys))
            if self._persist_failure:
                reasons.append(self._persist_failure)
            return "; ".join(reasons)

    def chain_peer(self, chain_id: str) -> str:
        """The peer key ``chain_id`` is bound to, or ``""`` when unbound.

        ``""`` covers both a chain opened with no verified peer and every chain
        that predates this record — absent binding means unbound semantics, so an
        upgrade does not log out the whole outstanding 30-day window.
        """
        with self._lock:
            entry = self._chain_peers.get(chain_id)
            return entry[0] if entry else ""

    def revoke_chain(self, chain_id: str, exp: float) -> bool:
        """Revoke ``chain_id``, returning whether the revocation was PERSISTED.

        A caller that reports a successful logout must treat ``False`` as a failure and
        withhold it, for the reason :meth:`mark_consumed` states: the degraded mark this sets
        gates validation in THIS process only, and it gates the very writes that would
        re-persist the record, so the restart an operator is told to perform loads a store that
        never saw the revocation and accepts the chain again. The presented token is typically
        one the client is discarding anyway, which is exactly why a silent failure here is
        worse than elsewhere -- nobody looks again.

        No rollback, unlike a rotation: a revocation that did not reach disk is still worth
        having in memory, since it refuses the chain for the life of this process and undoing
        it would reopen the chain the caller asked to close.
        """
        # Same sequence lock as a rotation, so "one mutation and its write at a time" holds for
        # every writer rather than most of them.
        with self._write_sequence_lock:
            with self._lock:
                self._revoked_chains[chain_id] = exp
                # Drop any grace replacement so a revoked chain cannot
                # be served from cache.
                self._grace_replacements.pop(chain_id, None)
                # The chain is dead; its binding has nothing left to authorize and
                # must not outlive it for a future chain_id that collides.
                self._chain_peers.pop(chain_id, None)
            self.evict_expired()
            return not self._persist()

    def is_chain_revoked(self, chain_id: str) -> bool:
        with self._lock:
            return chain_id in self._revoked_chains

    def grace_replacement(
        self,
        chain_id: str,
        jti: str,
        ip: str,
        now: float | None = None,
        mono_now: float | None = None,
        *,
        verified_peer_key: str = "",
    ) -> str | None:
        """Return the CHAIN-HEAD replacement payload if the multi-tab grace applies.

        Grace acceptance is **chain-head-only**: we retain exactly one
        recently-consumed jti per chain — the most-recently-rotated one (the
        chain head) — and only accept a replay of *that* jti. The presented
        ``jti`` must equal the recorded head jti, and the replay must be from
        the same source IP within ``REFRESH_GRACE_SECS``, measured on both the
        wall clock and :func:`grace_clock_now`. If so we re-serve the head's
        replacement pair (which carries the current live, not-yet-consumed
        refresh token) instead of minting yet another rotation — absorbing the
        benign single-refresh race where a duplicate request presents the
        just-consumed head.

        ``now`` (wall clock) and ``mono_now`` (:func:`grace_clock_now`, which
        keeps counting through a suspend, ``CLOCK_BOOTTIME`` on Linux) are the
        two samples. Each defaults to a reading taken here. The refresh handler
        passes both as taken when it started on the request, so time spent awaiting
        peer verification or a pending rotation does not count against the
        request.

        Any OLDER rotated jti (one the active tab has already rotated past) does
        NOT match the head and returns ``None``, so the caller treats it as
        token reuse and revokes the chain. This is the deliberate, stronger
        RFC 6819 §5.2.2.3 posture chosen by the maintainer over a wider
        multi-jti history: it keeps the theft signal undiluted at the cost of
        some multi-tab UX (a second stale tab racing a refresh may be logged
        out). Because only the live head pair is ever recorded and served, a
        slow lagging response can never roll a shared cookie jar back to an
        already-consumed jti.

        ``verified_peer_key`` is the tailnet identity the caller has JUST been
        verified as, against the chain's pinned peer. Pass it only after that
        check, and only for a connection proven to come from the tailnet proxy.
        When it equals the node-scoped key the head's rotation bound the
        chain to, the window is ``REFRESH_PEER_GRACE_SECS`` instead of
        ``REFRESH_GRACE_SECS``: that device recovering a rotation response it
        never stored. It is measured on the same two clocks. Every other condition
        is unchanged, so an older jti or another address still gets ``None``.
        With this key, a head that qualifies while another rotation of the chain is
        being written raises :class:`SuccessorRotationPending`: the pair it would
        serve is already being spent.

        Returns the JSON-encoded head payload to re-serve, or ``None`` if no
        grace applies.
        """
        if now is None:
            now = time.time()
        if mono_now is None:
            mono_now = grace_clock_now()
        with self._lock:
            entry = self._grace_replacements.get(chain_id)
            if entry is None:
                return None
            head_jti, ts, cached_ip, replacement, steady_ts, bound_peer_key = entry
            # Chain-head-only: accept a replay of ONLY the single most-recently-
            # rotated jti. Anything older is suspected reuse -> no grace.
            if jti != head_jti:
                return None
            if cached_ip != ip:
                return None
            window = _grace_window(bound_peer_key, verified_peer_key)
            if now - ts > window:
                return None
            if mono_now - steady_ts > window:
                return None
            # Read under the same lock as the entry: ``_mark_consumed_locked`` marks
            # the served token spent and records the rotation in one critical section,
            # and installs the new head and drops the record in another.
            if verified_peer_key and chain_id in self._pending_rotations:
                raise SuccessorRotationPending
            return replacement

    def evict_expired(self, now: float | None = None) -> None:
        """Drop entries whose expiry has passed."""
        if now is None:
            now = time.time()
        steady_now = grace_clock_now()
        with self._lock:
            for jti, exp in list(self._consumed_jtis.items()):
                if exp < now:
                    self._consumed_jtis.pop(jti, None)
            for chain_id, exp in list(self._revoked_chains.items()):
                if exp < now:
                    self._revoked_chains.pop(chain_id, None)
            for chain_id, peer_entry in list(self._chain_peers.items()):
                if peer_entry[1] < now:
                    self._chain_peers.pop(chain_id, None)
            for chain_id, entry in list(self._grace_replacements.items()):
                # Grace entries are short-lived: drop any older than 2x the
                # grace window on either clock, the wall clock or the
                # grace_clock_now() clock, which keeps counting through a suspend.
                # A node-bound entry is kept for the verified-device window instead,
                # or the replay that window allows would find nothing to re-serve.
                keep = max(REFRESH_GRACE_SECS * 2, _longest_grace_window(entry[5]))
                if now - entry[1] > keep or steady_now - entry[4] > keep:
                    self._grace_replacements.pop(chain_id, None)

    def clear_all(self) -> None:
        """Wipe all rotation/revocation state (test-isolation helper)."""
        # The fourth writer, and it takes the sequence lock for the same reason the other
        # three do. A helper is still a writer: the rule is "one mutation and its write at a
        # time", and an invariant that covers every writer except the convenient one is the
        # one the next reader trips on.
        with self._write_sequence_lock:
            with self._lock:
                self._consumed_jtis.clear()
                self._revoked_chains.clear()
                self._chain_peers.clear()
                self._grace_replacements.clear()
            self._persist()

    # -- persistence --

    def _load(self) -> bool:
        """Load the state file; ``False`` when it is there but could not be read."""
        if self._state_path is None or not self._state_path.exists():
            return True
        try:
            raw = retry_read_sharing_window(self._state_path.read_text, self._state_path)
        except FileNotFoundError:
            return True
        except OSError as e:
            # The records are still on disk, so "empty" would drop every revocation and the
            # next write would publish that. Degrade instead; ``degraded_reason`` re-tries.
            # Logs the state-file path and the error, never a record value.
            logger.error(  # nosemgrep: python-logger-credential-disclosure
                "refresh_tokens: could not read %s (%s); refusing to rotate refresh "
                "tokens until it can be read",
                self._state_path,
                e,
            )
            self._unreadable = f"state file could not be read ({type(e).__name__})"
            return False
        self._load_records(raw)
        return True

    def _load_records(self, raw: str) -> None:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            logger.warning(
                "refresh_tokens: failed to load state from %s (%s); starting empty",
                self._state_path,
                e,
            )
            return
        if not isinstance(data, dict):
            # Valid JSON, wrong shape (a list or scalar at the top level). It
            # parsed, so this is not the "unreadable file" case above: something
            # replaced our records with a document that cannot hold any. Refuse
            # rather than read it as "no records" -- see ``_record_list``.
            #
            # Logs the state-file PATH and a type name, never a record value; the
            # rule fires on the format string's "refresh_tokens:" prefix.
            logger.error(  # nosemgrep: python-logger-credential-disclosure
                "refresh_tokens: state in %s is %s, not an object; refusing to "
                "rotate any refresh token until it is repaired or removed",
                self._state_path,
                type(data).__name__,
            )
            self._corrupt_keys = ("<document>",)
            return
        # Decoded BEFORE the lock so a corrupt list is detected before any record
        # is admitted: a partial load must not leave the store looking populated.
        records = {key: _record_list(data, key) for key in _RECORD_KEYS}
        corrupt = tuple(key for key, value in records.items() if value is None)
        if corrupt:
            # Logs the unreadable KEY NAMES and the state-file path, never a
            # record value; the rule fires on the "refresh_tokens:" prefix.
            logger.error(  # nosemgrep: python-logger-credential-disclosure
                "refresh_tokens: %s in %s could not be read; refusing to rotate "
                "any refresh token until it is repaired or removed. Reading it as "
                "empty would drop revocations and reuse-detection state.",
                ", ".join(corrupt),
                self._state_path,
            )
            self._corrupt_keys = corrupt
            return
        with self._lock:
            # A single corrupt `exp` (e.g. "abc" or null) must not brick the
            # store: float() raises TypeError/ValueError, and this runs in the
            # RefreshStateManager constructor, so an unguarded coercion made
            # _get_state() — and thus EVERY /api/auth/refresh call — 500 until
            # the file was hand-repaired. Skip the malformed entry instead.
            for entry in records["consumed_jtis"] or []:
                if "jti" in entry and "exp" in entry:
                    try:
                        self._consumed_jtis[str(entry["jti"])] = float(entry["exp"])
                    except (TypeError, ValueError):
                        logger.warning(
                            "refresh_tokens: dropping consumed_jti with bad exp: %r", entry
                        )
            for entry in records["revoked_chains"] or []:
                if "chain_id" in entry and "exp" in entry:
                    try:
                        self._revoked_chains[str(entry["chain_id"])] = float(entry["exp"])
                    except (TypeError, ValueError):
                        logger.warning(
                            "refresh_tokens: dropping revoked_chain with bad exp: %r", entry
                        )
            # Peer bindings. Absent for every chain written before this record
            # existed, which IS the migration: no record means unbound, i.e. the
            # pre-change semantics, so an upgrade does not invalidate the
            # outstanding 30-day window. A malformed record is DROPPED rather
            # than read as unbound-but-present for the same reason the two loops
            # above skip theirs: one bad entry must not take the file with it.
            for entry in records["chain_peers"] or []:
                if not ("chain_id" in entry and entry.get("peer_key") and "exp" in entry):
                    if entry:
                        logger.warning("refresh_tokens: dropping malformed chain_peer: %r", entry)
                    continue
                try:
                    self._chain_peers[str(entry["chain_id"])] = (
                        str(entry["peer_key"]),
                        float(entry["exp"]),
                    )
                except (TypeError, ValueError):
                    logger.warning("refresh_tokens: dropping chain_peer with bad exp: %r", entry)

    def _set_persist_failure(self, failure: str) -> str:
        """Set the store-wide degraded mark (``""`` clears it) and return ``failure``.

        Takes ``_lock`` for the assignment only: :meth:`degraded_reason` reads the mark under
        it on the event loop, while :meth:`_persist` runs its I/O on a worker without it.
        """
        with self._lock:
            self._persist_failure = failure
        return failure

    def _persist(self) -> str:
        """Write the state file, returning THIS call's failure reason or ``""`` on success.

        The return value is per-invocation; :attr:`_persist_failure` is store-wide and stays
        the degraded mark that :meth:`degraded_reason` reports. A caller deciding what to do
        about ITS OWN write must read the return value: callers run concurrently under
        ``asyncio.to_thread``, so the shared field can already carry another thread's failure,
        and a caller that rolled back on it would undo a record of its own that reached disk.

        The caller must hold ``_write_sequence_lock``; ``_lock`` is held only while the state
        is snapshotted and while the degraded mark is set, never across the I/O.
        """
        if self._state_path is None:
            # Nothing to persist to, so there is no write for this call to have lost.
            return ""
        if self._unreadable:
            # Same reason as the corrupt-key guard below: the records we could not read are
            # still in the file, and our in-memory copy does not have them.
            # Logs the state-file path only, never a record value; the rule fires on the
            # "refresh_tokens:" prefix.
            logger.warning(  # nosemgrep: python-logger-credential-disclosure
                "refresh_tokens: not persisting over %s, which could not be read",
                self._state_path,
            )
            return self._unreadable
        if self._corrupt_keys:
            # Writing here would replace the operator's unreadable file with our
            # (empty) in-memory state: the records would be gone for good, and the
            # NEXT start would load a clean empty store and silently resume
            # rotating -- turning a refusal into exactly the bypass it prevents.
            # Leave the file alone so it can be inspected and repaired.
            # Logs the state-file path and the unreadable KEY NAMES, never a
            # record value; the rule fires on the "refresh_tokens:" prefix.
            logger.warning(  # nosemgrep: python-logger-credential-disclosure
                "refresh_tokens: not persisting over unreadable state in %s "
                "(%s); repair or remove the file, then restart the gateway",
                self._state_path,
                ", ".join(self._corrupt_keys),
            )
            # This call wrote nothing, so it reports a failure like any other. The refresh
            # route cannot actually reach here -- ``degraded_reason`` already names corrupt
            # keys and ``validate_refresh_token`` fails closed on it before a rotation is
            # attempted -- so this is about not lying to a caller rather than a live path.
            return "unreadable persisted state: " + ", ".join(self._corrupt_keys)
        # Snapshot under ``_lock``, then release it before any I/O. The event loop takes
        # ``_lock`` for every refresh check: ``validate_refresh_token`` calls
        # ``degraded_reason`` and ``is_chain_revoked`` for each GET /api/auth/me and
        # POST /api/auth/refresh, and the refresh handler then calls ``chain_peer``,
        # ``is_consumed`` and ``grace_replacement``. The write below creates, syncs and renames
        # a new file, which on-access antivirus scanning can hold for seconds, so a lock held
        # across it would park the loop until the loop watchdog kills the gateway.
        #
        # A check during the write answers from memory: ``mark_consumed`` has already marked its
        # jti consumed and its peer bound, which fails closed whether or not the write lands,
        # but it installs the grace replacement only after the write succeeds, so a replay
        # never receives a pair whose rotation can still be declined.
        #
        # Concurrent writers still cannot clobber each other's rename (thread A snapshots S1,
        # thread B mutates and persists S2, then A's rename puts stale S1 back and B's
        # consumed-jti record is lost, so reuse detection would not fire for it after a
        # restart). Every caller holds ``_write_sequence_lock`` from its mutation through this
        # write, so one snapshot at a time is written and the last rename carries the newest
        # state.
        with self._lock:
            data = {
                "consumed_jtis": [
                    {"jti": jti, "exp": exp} for jti, exp in self._consumed_jtis.items()
                ],
                "revoked_chains": [
                    {"chain_id": cid, "exp": exp} for cid, exp in self._revoked_chains.items()
                ],
                "chain_peers": [
                    {"chain_id": cid, "peer_key": key, "exp": exp}
                    for cid, (key, exp) in self._chain_peers.items()
                ],
            }
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            # Create-empty → tighten-DACL → write, NOT write-then-restrict:
            # on Windows restrict_to_owner REPLACES the file's DACL rather
            # than setting it at create time, so if the payload were written
            # first the temp would carry the parent-inherited DACL during that
            # window and a local co-tenant able to enumerate ~/.kiro/crew
            # could read the consumed-JTI + revoked-chain state (breaking
            # RFC-6819 §5.2.2.3 reuse-detection secrecy) or, worse,
            # truncate the temp before the rename and substitute state that
            # un-revokes a stolen chain. atomic_write applies the lockdown
            # before any payload byte, and names the temp via mkstemp
            # (random + O_EXCL) rather than a predictable sibling, so the
            # substitution above has no name to pre-plant.
            #
            # restrict_on_error="warn" preserves this call site's original
            # policy: publish anyway and log. Escalating to a raise would
            # hit the outer OSError handler below and drop the
            # reuse-detection record entirely, which is worse than a state
            # file another local user can read.
            #
            # Staged in _AUTH_STORE_STAGING_LEAF rather than beside the state
            # file, then renamed onto it. mkstemp already denies the attacker
            # a NAME to pre-plant, but a temp beside the state file sits in
            # the data-home root, which is sandbox-visible and same-uid
            # writable: an agent listing that directory during the write can
            # link(2) the temp and keep reading the consumed-JTI and
            # revoked-chain state after the rename, and a crash between write
            # and rename leaves the same unmasked file behind. The staging
            # directory is masked in every agent namespace and fenced from the
            # file tools as a whole directory, so no name inside it is
            # reachable either way. Both steps are atomic renames, so the
            # destination is never partial.
            payload = json.dumps(data, separators=(",", ":")).encode("utf-8")
            try:
                staging = auth_store_staging_dir(self._state_path.parent)
            except OSError as exc:
                # Publishing through the state file's own directory instead would put a
                # full copy of the chain state at a sandbox-visible, same-uid writable
                # name for the length of the write -- the exposure the staging directory
                # exists to close -- so this does not fall back there. Dropping the write
                # silently is not the alternative either: the caller has already reported
                # a successful rotation or logout. Degrading the store is both, and the
                # existing reader fails closed on it, so a spent or revoked token is
                # REFUSED rather than accepted after the next start.
                failure = self._set_persist_failure(
                    "auth-store staging directory unusable, so the last record was not "
                    f"persisted ({exc})"
                )
                logger.warning(  # nosemgrep: python-logger-credential-disclosure -- the rule fires on the "refresh_tokens:" prefix; the arguments are the state-file path and an OSError, never a record value.  # noqa: E501  # fmt: skip
                    "refresh_tokens: auth-store staging directory unusable for %s (%s); "
                    "the record was NOT persisted and this store is now degraded, so "
                    "every refresh validation fails closed. Repair the staging "
                    "directory and restart the gateway.",
                    self._state_path,
                    exc,
                )
                return failure
            staged = staging / (f"{self._state_path.name}.{os.getpid()}.{os.urandom(8).hex()}.tmp")
            # ``fsync=True`` because the caller publishes a rotated cookie pair on
            # the strength of this return: without it the consumed JTI is only in
            # the page cache, and a power-off leaves a store where the refresh
            # token this request burned validates AGAIN on the next start.
            # The Linux launcher masks this file and pins the inode its pre-spawn pass
            # saw, so a save landing between the pass and the pin refused the spawn. The
            # staged inode is the one the rename below publishes, so it is recorded as
            # the gateway's own write before either rename (``config.write_provenance``).
            atomic_write(
                staged,
                payload,
                fsync=True,
                restrict_to_owner=True,
                restrict_on_error="warn",
                on_staged=(
                    write_provenance.staging_hook(self._state_path) if os.name == "posix" else None
                ),
            )
            try:
                replace_with_retry(staged, self._state_path)
            except OSError:
                # Nothing was published; drop our candidate so it cannot
                # linger holding a full copy of the chain state.
                staged.unlink(missing_ok=True)
                raise
            # Syncing the file forced its DATA; the NAME that reaches it lives in the
            # parent directory, so until that is synced the rename can be lost while
            # this call has already reported success. A failure here is therefore this
            # call's failure: the record may not survive a crash, and the reader must
            # fail closed rather than accept a token a lost record was meant to burn.
            try:
                fsync_dir(self._state_path.parent)
            except OSError as exc:
                failure = self._set_persist_failure(
                    "the record was written but its name was not made durable " f"({exc})"
                )
                logger.warning(  # nosemgrep: python-logger-credential-disclosure -- the rule fires on the "refresh_tokens:" prefix; the arguments are the state-file path and an OSError, never a record value.  # noqa: E501  # fmt: skip
                    "refresh_tokens: persisted state to %s but could not sync its "
                    "directory (%s); the record may not survive a crash, so this "
                    "store is now degraded and every refresh validation fails "
                    "closed. Repair the storage fault and restart the gateway.",
                    self._state_path,
                    exc,
                )
                return failure
            # The record is on disk AND its name is durable, so this store is
            # trustworthy again whatever an earlier write did.
            return self._set_persist_failure("")
        except OSError as e:
            # An ordinary write fault -- a full disk, a read-only home -- reaches here.
            # The caller has already reported a successful rotation or logout, so the
            # record cannot simply be dropped: the next start would load a store missing
            # it and read that as nothing revoked. Degrade instead, so the existing
            # fail-closed reader refuses rather than accepting a spent token.
            failure = self._set_persist_failure(f"the last record was not persisted ({e})")
            logger.warning(  # nosemgrep: python-logger-credential-disclosure -- the rule fires on the "refresh_tokens:" prefix; the arguments are the state-file path and an OSError, never a record value.  # noqa: E501  # fmt: skip
                "refresh_tokens: failed to persist state to %s (%s); this store is now "
                "degraded, so every refresh validation fails closed. Repair the storage "
                "fault and restart the gateway.",
                self._state_path,
                e,
            )
            return failure


# --- Module-level singleton --------------------------------------------------

_state_singleton: RefreshStateManager | None = None
_state_singleton_lock = threading.Lock()


def _get_state() -> RefreshStateManager:
    """Return the lazily-initialized module singleton."""
    global _state_singleton
    if _state_singleton is None:
        with _state_singleton_lock:
            if _state_singleton is None:
                _state_singleton = RefreshStateManager(state_path=config_dir() / _STATE_FILE_NAME)
    return _state_singleton


def bind_chain_peer(chain_id: str, peer_key: str, exp: float) -> None:
    """Record a chain's peer binding on the module singleton.

    A module-level entry point so ``token_auth`` can record the binding at
    initial mint without reaching into the private singleton accessor, keeping
    the import direction one-way (``token_auth`` → ``refresh_tokens``).

    Does synchronous file I/O — callers on the event loop must wrap it in
    ``asyncio.to_thread``.
    """
    _get_state().bind_chain_peer(chain_id, peer_key, exp)


# --- Token generation / validation -------------------------------------------


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    padding = 4 - len(s) % 4
    return base64.urlsafe_b64decode(s + "=" * (padding % 4))


def _sign(payload: bytes) -> str:
    """HMAC-SHA256 sign with the persistent token-signing secret."""
    return _b64url_encode(hmac.new(_get_secret(), payload, hashlib.sha256).digest())


def generate_refresh_token(
    user_id: str,
    *,
    chain_id: str | None = None,
    ttl_seconds: int = MAX_REFRESH_TTL_SECS,
    boot: str = "",
    require_peer: bool = False,
    peer_key: str = "",
    owner_mint: bool = False,
    family: str = "",
    ancestors: str = "",
    embed_parent_port: str = "",
    embed_forward_port: str = "",
) -> tuple[str, str, str, float]:
    """Generate a refresh token.

    Returns ``(token, chain_id, jti, session_exp)``.

    Pass ``chain_id`` to continue an existing rotation chain (during refresh).
    Omit it to start a fresh chain (initial mint after ``kirocrew token``
    URL is consumed).

    Pass ``boot`` to scope the chain to one gateway process — see
    ``boot_id.current_boot_id``. Callers pass through the value they were given
    rather than this function reading the live id, so a token's binding stays a
    function of the credential it was rotated from. Empty string means unbound,
    which is every caller that does not opt in.
    """
    if require_peer and not peer_key:
        raise ValueError("require_peer refresh tokens must carry their original peer_key")
    if peer_key and not require_peer:
        raise ValueError("peer_key requires require_peer")
    now = time.time()
    session_ttl = min(ttl_seconds, MAX_REFRESH_TTL_SECS)
    if chain_id is None:
        chain_id = os.urandom(6).hex()  # 12 hex chars / 48 bits
    jti = os.urandom(12).hex()  # 24 hex chars / 96 bits

    payload_dict = {
        "sub": user_id,
        "kind": "refresh",
        "chain_id": chain_id,
        "jti": jti,
        "iat": now,
        "session_exp": now + session_ttl,
        # Revocation generation: validate_refresh_token rejects a token whose
        # gen is below the current persisted value, so revoke_all_sessions()
        # (kirocrew logout) ends refresh chains, not just access cookies.
        "gen": current_revocation_gen(),
    }
    if boot:
        # Omitted rather than written empty so an unbound chain's payload is
        # byte-identical to what it was before this claim existed.
        payload_dict["boot"] = boot
    if require_peer:
        # A chain whose safety rests on a daemon-verified tailnet identity rather
        # than on process lifetime. ``api_auth_refresh`` refuses to rotate it
        # while no peer resolves, so the long-lived credential can never be
        # rotated by a caller whose identity could not be established. Omitted
        # when false for the same byte-identity reason as ``boot``.
        payload_dict["require_peer"] = "1"
        if peer_key:
            # The original daemon-verified device binding must survive a
            # gateway restart along with the chain.  The HMAC-signed claim is
            # authoritative; an in-memory access-token pin is only a hot-path
            # mirror and cannot safely be re-created by whichever allowed node
            # presents a stolen cookie first after restart.
            payload_dict["peer_key"] = peer_key
    if owner_mint:
        # Carried across rotation like ``boot`` so the access token a refresh
        # mints keeps the owner-mint claim (see token_auth_tokens.OWNER_MINT_CLAIM).
        payload_dict["owner_mint"] = "1"
    if family:
        # The link this chain descends from (``token_auth_tokens.FAMILY_CLAIM``), carried
        # across rotation so ``revoke_token_family`` ends the chain with its link.
        payload_dict["family"] = family
    if ancestors:
        # The families that link descends from (``token_auth_tokens.ANCESTORS_CLAIM``),
        # carried with ``family`` so revoking any of them ends the chain too.
        payload_dict["ancestors"] = ancestors
    if embed_parent_port:
        # The embedding parent dashboard's port (``token_embed_parent_port``).
        # Carried across rotation so the access token a refresh mints keeps the
        # CSP ``frame-ancestors`` parent; without it the framed pane goes blank
        # on its next load after the first refresh.
        payload_dict["embed_parent_port"] = embed_parent_port
    if embed_forward_port:
        # The pane's own forward port (``apps/pane_ports.py``), carried with the
        # parent port it pairs with so a rotated session still binds the app web
        # origin record to the port the hub minted for.
        payload_dict["embed_forward_port"] = embed_forward_port
    payload = json.dumps(payload_dict, separators=(",", ":")).encode()
    encoded_payload = _b64url_encode(payload)
    signature = _sign(payload)
    return f"{encoded_payload}.{signature}", chain_id, jti, now + session_ttl


def validate_refresh_token(token: str) -> tuple[bool, str, str, str, str, float]:
    """Return ``(valid, user_id, reason, chain_id, jti, session_exp)``.

    Validates HMAC, ``kind=refresh``, ``session_exp``, that the chain has not
    been revoked, and that the token's revocation generation is current (a
    ``revoke_all_sessions()`` bump rejects it with reason ``"session
    revoked"``), and that the chain carries a ``family`` that is not revoked (a chain
    without one predates families and is refused, :data:`PRE_FAMILY_CHAIN_REASON`).
    Does NOT consult the consumed-jti map — callers decide whether
    to apply consumption semantics (the refresh endpoint does, the ``/auth/me``
    peek does not).
    """
    parts = token.split(".", 1)
    if len(parts) != 2:
        return False, "", "malformed token", "", "", 0.0
    encoded_payload, sig = parts
    try:
        payload_bytes = _b64url_decode(encoded_payload)
    except (ValueError, TypeError):
        return False, "", "malformed token", "", "", 0.0
    expected = _sign(payload_bytes)
    # Compared as BYTES: the signature comes off a request cookie, and
    # ``hmac.compare_digest`` raises TypeError on a str holding a non-ASCII
    # character, which turned a forged cookie into a 500 instead of a denial.
    if not hmac.compare_digest(expected.encode(), sig.encode("utf-8", "surrogatepass")):
        return False, "", "bad signature", "", "", 0.0
    try:
        payload = json.loads(payload_bytes)
    except json.JSONDecodeError:
        return False, "", "malformed payload", "", "", 0.0
    if payload.get("kind") != "refresh":
        return False, "", "wrong token kind", "", "", 0.0
    user_id = str(payload.get("sub", ""))
    chain_id = str(payload.get("chain_id", ""))
    jti = str(payload.get("jti", ""))
    session_exp = float(payload.get("session_exp", 0))
    now = time.time()
    if session_exp < now:
        return False, user_id, "expired", chain_id, jti, session_exp
    if not chain_id or not jti:
        return False, "", "missing claims", "", "", 0.0
    state = _get_state()
    # Fail closed when the persisted state could not be read. Placed BEFORE the
    # revocation check because that check is the one being bypassed: a corrupt
    # ``revoked_chains`` read as empty makes ``is_chain_revoked`` answer False for
    # a chain logout already killed, and nothing self-corrects it. Same posture
    # and same wording shape as the unreadable-revocation-counter check below.
    degraded = state.degraded_reason()
    if degraded:
        return False, user_id, f"refresh state unavailable ({degraded})", chain_id, jti, session_exp
    if state.is_chain_revoked(chain_id):
        return False, user_id, "chain revoked", chain_id, jti, session_exp
    # Revocation generation: mirrors the access-cookie semantics in
    # validate_token(), making the persisted counter authoritative over BOTH
    # cookie types — revoke_all_sessions() (kirocrew logout) bumps it once and
    # every outstanding refresh token is rejected, with no chain enumeration.
    # Tokens minted before this claim existed default to gen 0, so they are
    # rejected once any logout has ever bumped the counter (deliberate
    # fail-closed posture); on installs that never ran a logout, gen is 0 and
    # legacy tokens keep validating. Fail-closed on I/O too: when the persisted
    # counter cannot be read, the token cannot be proven un-revoked, so it is
    # rejected (the next validation retries the read).
    current_gen = current_revocation_gen_or_none()
    if current_gen is None:
        return False, user_id, "revocation state unavailable", chain_id, jti, session_exp
    if int(payload.get("gen", 0)) < current_gen:
        return False, user_id, "session revoked", chain_id, jti, session_exp
    # Boot binding: mirrors the access-cookie check in ``token_auth``. Checked
    # HERE as well as there because this is the one credential that can outlive
    # an access cookie — rejecting the chain is what stops a restart-orphaned
    # refresh cookie from minting a brand-new session on the phone's next visit.
    token_boot = str(payload.get("boot", ""))
    if token_boot and token_boot != current_boot_id():
        return False, user_id, "session ended at gateway restart", chain_id, jti, session_exp
    family = payload.get("family", "")
    ancestors = payload.get("ancestors", "")
    family = family if isinstance(family, str) else ""
    ancestors = ancestors if isinstance(ancestors, str) else ""
    if not family:
        # Every chain the exchange mints carries ``family`` (the link's nonce, which
        # every signed token has) and every rotation carries it on, so a chain without
        # one predates families. It may be one an app token opened when app exchanges
        # were given a chain: its rotations drop the ``app`` claim and nothing on it
        # names the app, so a disable or uninstall cannot end it, and it cannot be
        # told from an owner's chain. Every one is refused: a browser that signed in
        # before the upgrade signs in again once.
        return False, user_id, PRE_FAMILY_CHAIN_REASON, chain_id, jti, session_exp
    # Deferred: the access-token module owns the family denylist and is the heavier
    # import, and this module must stay importable without it.
    from kiro_crew.dashboard.token_auth_tokens import credential_family_refusal

    family_refusal = credential_family_refusal(family, ancestors)
    if family_refusal:
        return False, user_id, family_refusal, chain_id, jti, session_exp
    return True, user_id, "", chain_id, jti, session_exp


def _refresh_token_str_claim(token: str, claim: str) -> str:
    """A refresh token's string *claim*, or ``""`` when it is absent or not a string."""
    try:
        payload = json.loads(_b64url_decode(token.split(".")[0]))
    except Exception:
        return ""
    value = payload.get(claim, "") if isinstance(payload, dict) else ""
    return value if isinstance(value, str) else ""


def refresh_token_family(token: str) -> str:
    """A refresh chain's ``family`` claim, or ``""`` when it has none.

    Same read-only, validate-first contract as :func:`refresh_token_boot`.
    """
    return _refresh_token_str_claim(token, "family")


def refresh_token_ancestors(token: str) -> str:
    """A refresh chain's ``ancestors`` claim, or ``""`` when it has none.

    Same read-only, validate-first contract as :func:`refresh_token_boot`.
    """
    return _refresh_token_str_claim(token, "ancestors")


def refresh_token_boot(token: str) -> str:
    """Return a refresh token's ``boot`` claim, or ``""`` when unbound.

    A read-only accessor rather than a seventh element on
    ``validate_refresh_token``'s return tuple: three call sites unpack that
    tuple, and widening it to carry a value only the rotation path needs would
    make the other two carry an unused placeholder.

    Does NOT validate — callers use this only AFTER
    :func:`validate_refresh_token` has accepted the token, which is also what
    makes returning ``""`` on a decode failure safe here: an undecodable token
    never reaches this function. Treating a failure as unbound is the
    conservative direction anyway, since an unbound rotation is refused by the
    caller rather than silently promoted.
    """
    try:
        payload = json.loads(_b64url_decode(token.split(".")[0]))
    except Exception:
        return ""
    if not isinstance(payload, dict):
        return ""
    value = payload.get("boot", "")
    return value if isinstance(value, str) else ""


def refresh_token_owner_minted(token: str) -> bool:
    """Whether a refresh chain was opened by an owner-identity mint.

    Same read-only, validate-first contract as :func:`refresh_token_boot`. A
    decode failure answers False: the claim only relabels a denial, so losing it
    falls back to the generic 403.
    """
    try:
        payload = json.loads(_b64url_decode(token.split(".")[0]))
    except Exception:
        return False
    return isinstance(payload, dict) and str(payload.get("owner_mint", "")) == "1"


def refresh_token_embed_parent_port(token: str) -> str:
    """A refresh chain's ``embed_parent_port`` claim, or ``""`` when it has none.

    Same read-only, validate-first contract as :func:`refresh_token_boot`. Only a
    decimal port in range is returned, the shape ``token_embed_parent_port``
    accepts, so a rotation never carries a claim the CSP reader would refuse.
    """
    return _refresh_token_port_claim(token, "embed_parent_port")


def refresh_token_embed_forward_port(token: str) -> str:
    """A refresh chain's ``embed_forward_port`` claim, or ``""`` when it has none.

    The same contract as :func:`refresh_token_embed_parent_port`.
    """
    return _refresh_token_port_claim(token, "embed_forward_port")


def _refresh_token_port_claim(token: str, claim: str) -> str:
    try:
        payload = json.loads(_b64url_decode(token.split(".")[0]))
    except Exception:
        return ""
    if not isinstance(payload, dict):
        return ""
    value = payload.get(claim, "")
    if isinstance(value, str) and value.isdigit() and 1 <= int(value) <= 65535:
        return value
    return ""


def refresh_token_requires_peer(token: str) -> bool:
    """Whether this chain may only rotate for a daemon-verified tailnet peer.

    Set on the QR "persistent" session shape and on every ordinary Phase-3
    session whose chain was opened by a verified peer, i.e. on any
    chain whose safety rests on identity rather than on this process's lifetime.
    Same read-only, validate-first contract as :func:`refresh_token_boot`, and
    the same conservative failure direction is NOT available here: a decode
    failure must answer ``True``, not ``False``. Answering ``False`` would let an
    undecodable-but-signed token rotate without the identity check the chain was
    minted to require, which is the one outcome this claim exists to prevent.
    """
    try:
        payload = json.loads(_b64url_decode(token.split(".")[0]))
    except Exception:
        return True
    if not isinstance(payload, dict):
        return True
    return str(payload.get("require_peer", "")) == "1"


def refresh_token_peer_key(token: str) -> str:
    """Return the signed device binding carried by an identity-bound chain.

    Callers use this only after :func:`validate_refresh_token` succeeds.  An
    empty result is deliberately unusable for a ``require_peer`` chain: it
    identifies a legacy token minted before peer bindings were carried across
    restarts, and accepting it would restore first-verified-device takeover.
    """
    try:
        payload = json.loads(_b64url_decode(token.split(".")[0]))
    except Exception:
        return ""
    if not isinstance(payload, dict):
        return ""
    value = payload.get("peer_key", "")
    return value if isinstance(value, str) else ""


def refresh_cookie_name(port: str | int) -> str:
    """Mirror the existing per-port pattern used for the access cookie."""
    return f"{REFRESH_COOKIE_PREFIX}{port}"


def refresh_cookie_path(request: web.Request) -> str:
    """The refresh cookie's path: ``/api/auth`` under the sub-path of ``dashboard.url``.

    ``/api/auth`` itself when that sub-path is at or under ``/api/auth``.
    """
    # nosemgrep: python.flask.security.audit.directly-returned-format-string.directly-returned-format-string -- a cookie Path value, never a response body
    path = dashboard_path_prefix(request.app.get("dashboard_url", "")) + REFRESH_COOKIE_PATH
    # At or under /api/auth the browser already sends /api/auth: one path, one copy.
    return REFRESH_COOKIE_PATH if path.startswith(REFRESH_COOKIE_PATH + "/") else path


def bears_session_cookie_for_host(host_header: str, cookies: Mapping[str, str]) -> bool:
    """True if *cookies* hold an access or refresh cookie for the Host's port.

    The pair is keyed by the browser-facing port in the Host header (see
    token_auth_tokens' ``_cookie_port_from_host``), so another gateway's pair in
    the same jar does not count. Only presence is checked: whether the session
    is valid stays token_auth's call. A Host with no port names no cookie.
    """
    port = host_header.rsplit(":", 1)[-1].strip() if ":" in host_header else ""
    if not port.isdigit():
        return False
    return f"{ACCESS_COOKIE_PREFIX}{port}" in cookies or refresh_cookie_name(port) in cookies


def foreign_port_cookies(
    cookie_names: Iterable[str], current_port: str | int, refresh_path: str = REFRESH_COOKIE_PATH
) -> list[tuple[str, str]]:
    """Return ``(name, path)`` pairs for per-port auth cookies of OTHER ports.

    ``cookie_names`` is what the browser sent (e.g. ``request.cookies``);
    ``current_port`` is the port THIS gateway resolved for the request
    (``_cookie_port_from_host``), whose own pair is always preserved.
    ``refresh_path`` is where this request's refresh cookie lives
    (``refresh_cookie_path``).

    The returned ``path`` matches how each cookie was originally set
    (access = ``/``, refresh = ``<prefix>/api/auth``) because cookie deletion is
    path-sensitive: a ``Set-Cookie`` with ``max_age=0`` only removes a
    cookie when its ``path`` matches the one used to set it. Suffixes must
    be digit-only, so non-port names — including the legacy ``mc_token``
    (no suffix) — are never touched.

    Callers expire the returned cookies on successful auth so the shared
    127.0.0.1 jar self-trims and can never grow past aiohttp's header limit.
    """
    current = str(current_port)
    stale: list[tuple[str, str]] = []
    for name in cookie_names:
        for prefix, path in (
            (ACCESS_COOKIE_PREFIX, ACCESS_COOKIE_PATH),
            (REFRESH_COOKIE_PREFIX, refresh_path),
        ):
            if not name.startswith(prefix):
                continue
            suffix = name[len(prefix) :]
            if suffix.isdigit() and suffix != current:
                stale.append((name, path))
            break
    return stale


def cookie_jar_needs_pruning(cookies: Mapping[str, str]) -> bool:
    """True when the incoming cookie jar is large enough to warrant trimming.

    Approximates the wire size of the ``Cookie`` request header (``name=value``
    pairs joined by ``"; "``). Kept as a cheap gate so pruning only fires once
    accumulation approaches the limit — see ``COOKIE_JAR_PRUNE_THRESHOLD_BYTES``
    for why small jars are deliberately left alone.
    """
    return _cookie_jar_bytes(cookies) > COOKIE_JAR_PRUNE_THRESHOLD_BYTES


def _cookie_jar_bytes(cookies: Mapping[str, str]) -> int:
    return sum(len(name) + len(value) + 2 for name, value in cookies.items())


def _cookie_token_issued_at(value: str) -> float:
    """The ``iat`` a cookie's token payload carries, or 0 when it has none.

    Read without the key: another port's token is signed with that gateway's
    key, and this answer only orders cookies for pruning, never trusts one.
    """
    try:
        return float(json.loads(_b64url_decode(value.split(".", 1)[0]))["iat"])
    except Exception:
        return 0.0


def prunable_foreign_port_cookies(
    cookies: Mapping[str, str], current_port: str | int, refresh_path: str = REFRESH_COOKIE_PATH
) -> list[tuple[str, str]]:
    """The :func:`foreign_port_cookies` a successful auth should expire now.

    None while the jar is under ``COOKIE_JAR_PRUNE_THRESHOLD_BYTES``. Above it,
    whole ports are dropped until the jar is back under it, the port whose
    newest token was issued longest ago first. "Another port" is not "a dead
    port": a hub page with embedded panes holds its live siblings' cookies in
    this same jar, and a live gateway keeps re-issuing its tokens while a dead
    one's only age, so dead ports usually go before live ones (best effort: a
    sibling idle for hours can sort before a port that died minutes ago). A
    payload with no readable ``iat`` sorts first. Foreign ports keep going
    until the jar is under the threshold or none remain, as before.
    """
    if not cookie_jar_needs_pruning(cookies):
        return []
    by_port: dict[str, list[tuple[str, str]]] = {}
    for name, path in foreign_port_cookies(cookies, current_port, refresh_path):
        by_port.setdefault(name.rsplit("_", 1)[1], []).append((name, path))
    newest = {
        port: max(_cookie_token_issued_at(cookies[name]) for name, _path in pairs)
        for port, pairs in by_port.items()
    }
    size = _cookie_jar_bytes(cookies)
    stale: list[tuple[str, str]] = []
    for port in sorted(by_port, key=lambda p: (newest[p], p)):
        if size <= COOKIE_JAR_PRUNE_THRESHOLD_BYTES:
            break
        for name, path in by_port[port]:
            stale.append((name, path))
            size -= len(name) + len(cookies[name]) + 2
    return stale
