"""PoolKey + BackendPool — the correctness-critical sharing boundary.

Two sessions sharing a single backend MUST produce the same answers as if
each had its own backend. Every attribute that changes backend behavior
MUST be in :class:`PoolKey`, or two sessions can see cross-tenant state.

The 6 dimensions captured below are the spawn-time inputs that influence a
Kiro MCP subprocess: identity (``server_name``), execution
(``command_args_hash``, ``effective_env_hash``, ``work_dir``,
``binary_version``), and security (``os_uid``).

The rule cuts both ways. An attribute that does NOT change backend
behavior must stay OUT of the key: the hash is injective over every field,
so a difference in one that isolates nothing still forks a process. Four
fields labeled "security boundary" are in that class and are not key
dimensions: ``sandbox_mode``, ``autoapprove_set_hash``, ``approval_mode``
and ``trust_all_tools``.

* **A pooled backend has one tier whatever the session's.** ``gatewayd``
  spawns it in the global ``standard`` sandbox (see the security boundary note
  in ``backend.spawn_backend``), and a session confined beyond that tier never
  attaches to it (``session_confinement.uses_shared_backends``: its stubs run
  each server per chat). Partitioning by tier would buy a second process confined the same.
* **Approval is decided before a call reaches the gateway.** Tool visibility,
  the ``allowedTools`` grants (a verb a server's autoApprove keeps among them, as
  an entry of the agent's skill view: kiro-cli has no autoApprove field), the
  approval mode and trust-all are kiro-cli's own per-agent decision, taken
  against the agent's view and overlay entry. What arrives
  at the stub is a ``tools/call`` kiro-cli has already authorised, so a
  backend never reads these values and cannot act on them. The rewriter keeps
  each agent's ``autoApprove`` on its own wrapped entry, so each agent's own
  list survives sharing.
* **Keying on them costs a process and buys nothing.** The split they
  produce today is per agent, across a change to ``agent.approval_mode`` or
  ``agent.sandbox`` or that agent's own autoApprove list, since the first two
  are host-wide (``launch_resolve.rewrite_kwargs``). Two agents whose only
  difference is approval posture are interchangeable from the backend's side,
  so once agent identity stops being a dimension they share one process; the
  four fields must be out of the key for that to be true.

``os_uid`` stays. The cross-OS-user boundary is real and is independently
enforced (the socket is ``0600`` and the daemon checks the peer uid), so the
dimension costs nothing it does not also deliver.

Those four fields are still ACCEPTED on a register payload and simply
ignored, the same wire-compat treatment ``user_identity`` and ``channel_id``
get: a stub and a daemon are upgraded separately, and a rejected register
silently un-pools an install.

There is deliberately NO agent dimension. The agent name never reaches the
backend process: the spawn is decided by ``command_args_hash``,
``effective_env_hash``, ``work_dir`` and ``binary_version``, all of which
already differ whenever two agents declare a server differently. Two agents
that declare one server IDENTICALLY therefore asked for the same process,
and giving each its own was pure duplication — on a host running several
agents a common server ran up to five indistinguishable backends. What the
name was still reached for is answered per call or per content instead:

* The MCP Apps governance check reads the agent ``gatewayd`` stamped on the
  render's own spool record at interception, taken from the producing stub's
  Register frame (``app_call._agent_for_call``), and fails closed when the
  record names none. So each call is governed by the agent that actually made
  it rather than the producing registrant's, and the answer comes from a
  record only ``gatewayd`` writes rather than from a store the governed agent
  could edit.
* The declared-env sidecar keeps its ``(agent, server)`` file name, and the
  daemon reads the agent off the Register frame instead of off this key. That
  file holds one declaration's full env, rotating secrets included, and
  ``effective_env_hash`` deliberately excludes those keys -- so naming it from
  this key would put two agents' different credentials on one file name. One
  name per declaration keeps that substitution unrepresentable while leaving
  pool identity agent-free: two agents declaring a server identically still
  share one backend and read byte-identical copies of their own file.
* The status page's metrics row drops its ``agent`` key rather than replacing
  it. Nothing in ``src/kiro_crew`` read that key and the dashboard card
  rendered no column for it, so a row that names the process it describes --
  server, pid, stubs -- loses nothing an operator had.

There is deliberately NO config-snapshot dimension either. A
``config_snapshot_hash`` the stub still sends is ignored: its value is a
constant run of 64 zero bytes, so it partitions nothing. Real config drift is
carried by the execution-shape fields, which are recomputed from the spec the
stub was launched with.

There is deliberately NO channel dimension. A channel is not a trust
boundary and never was a usable proxy for one:

* It is not a consistent unit. On Slack a channel is a ROOM shared by many
  people, so two different humans in one channel landed on the same backend
  anyway — the isolation it advertised was never delivered. On Telegram the
  same field held a per-user id. A dimension whose meaning changes per
  transport cannot carry a security invariant.
* It over-partitions the common case. One person reaching the same agent
  from the dashboard and from a chat transport would burn a separate backend
  per surface, which is exactly the memory pooling exists to reclaim.
* It is redundant with a mechanism that already works. ``gatewayd`` stamps
  ``_meta.kirocrew.caller`` (session key, session type, principal, channel)
  onto every forwarded ``tools/call``, so a channel-aware backend learns the
  channel PER CALL and does not need a process to itself.

There is deliberately NO per-principal dimension either. Kiro Crew is
single-operator: a Slack bot and a cron job are the same operator's
automations, not separate principals, so a multi-principal shared gateway
is not a supported deployment model. A ``user_identity`` key field would be
a misleading affordance: nothing populates a ``KIROCREW_PRINCIPAL`` source,
so such a field collapses to the OS user and isolates nothing. The
cross-OS-user boundary that IS real is carried by ``os_uid``. If
multi-principal isolation is ever wanted, it needs a real design (what
counts as a principal on an unattended surface is the hard part); adding a
key field would be the small part.

Stable hashing uses SHA-256 over a JSON-serialized tuple with sorted keys.
Python's built-in ``hash()`` is intentionally non-deterministic across
processes (``PYTHONHASHSEED``) so it cannot be used for pool identity.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import time
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Mapping, Optional

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import read_limits
from kiro_crew.mcp_gateway.breaker import CircuitBreaker
from kiro_crew.mcp_gateway.hashing import format_pool_label
from kiro_crew.mcp_gateway.resident_slot import ResidentSlot
from kiro_crew.mcp_utils import mcp_server_alias

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.backend import Backend

logger = logging.getLogger(__name__)


# Per-stream byte ceiling for ``readuntil(b"\n")`` across the gateway, passed
# as ``limit=`` to every asyncio reader this module creates (subprocess pipes,
# unix sockets). The value and its resolution order live in the stdlib-only
# ``read_limits`` leaf so ``mcp_gateway.stub`` can read the same ceiling without
# importing this module and the config package behind it; the names below are
# the surface callers of this module already use.
_DEFAULT_READ_BUFFER_LIMIT = read_limits._DEFAULT_READ_BUFFER_LIMIT
_resolve_read_buffer_limit = read_limits.resolve_read_buffer_limit


def _config_readable_at_import() -> bool:
    """Whether the two ceilings below may read config while this module is imported.

    Reading config resolves its path, which creates the data home, and importing the
    gateway must create nothing. A home that does not exist yet holds no config, so
    there the environment and the built-in default decide.
    """
    from kiro_crew.config.paths import peek_data_home

    return peek_data_home().is_dir()


_READ_CONFIG_AT_IMPORT = _config_readable_at_import()

READ_BUFFER_LIMIT_BYTES: int = (
    read_limits.resolve_read_buffer_limit()
    if _READ_CONFIG_AT_IMPORT
    else read_limits._env_read_buffer_limit() or _DEFAULT_READ_BUFFER_LIMIT
)


# Default spill threshold — responses larger than this (but under the read
# limit) get their text content spilled to file and truncated inline.
# Config-driven via ``mcp_gateway.response_spill_threshold_bytes`` / env var
# ``KIROCREW_MCP_SPILL_THRESHOLD``.
_DEFAULT_SPILL_THRESHOLD = 256 * 1024


def _resolve_spill_threshold(*, read_config: bool = True) -> int:
    """Resolve the spill threshold.

    Precedence: env var ``KIROCREW_MCP_SPILL_THRESHOLD`` → config key
    ``mcp_gateway.response_spill_threshold_bytes`` → hard-coded default. Config
    read mirrors _resolve_read_buffer_limit. *read_config* False skips the config
    key, for the import-time read on a host with no data home yet.
    """
    raw = os.environ.get("KIROCREW_MCP_SPILL_THRESHOLD")
    if raw:
        try:
            val = int(raw)
            if val >= 0:
                return val
        except (ValueError, TypeError):
            pass
    if not read_config:
        return _DEFAULT_SPILL_THRESHOLD
    try:
        from kiro_crew.config.loader import _raw_config, config_local_path, read_merged_config_files
        from kiro_crew.config.resolution import _deep_merge

        # config.local.json merged over config.json, as the loader reads them.
        merged = _deep_merge(_raw_config(), read_merged_config_files(config_local_path()))
        cfg_val = (merged.get("mcp_gateway") or {}).get("response_spill_threshold_bytes")
        if isinstance(cfg_val, int) and not isinstance(cfg_val, bool) and cfg_val >= 0:
            return cfg_val
    except Exception:
        logger.debug("mcp spill threshold: config unavailable, using default", exc_info=True)
    return _DEFAULT_SPILL_THRESHOLD


RESPONSE_SPILL_THRESHOLD_BYTES: int = _resolve_spill_threshold(read_config=_READ_CONFIG_AT_IMPORT)


def backend_rss_kb(pid: Optional[int]) -> int:
    """Resident set size (KiB) for ``pid`` **and all its descendants**.

    The one RSS probe for a pooled backend, shared by
    :meth:`BackendPool.metrics_snapshot_async` and the exported pool gauges
    (``metrics/mcp_gateway_gauges.py``), with
    :meth:`BackendPool.live_pooled_backends` as the shared population, so both
    report the same memory figure. Linux walks ``/proc``; Windows sums the
    lineage-validated tree (``platform_compat.proc_rss_tree_mb_for_pid``) and
    macOS the footprint tree (``platform_compat.darwin_footprint_tree_mb``,
    which counts compressed and swapped pages), so a macOS figure is not a
    Linux RSS.
    Blocking: call it off the event loop.

    A pooled MCP backend is frequently a thin launcher (e.g.
    a ``slack-mcp`` launcher or an ``example-mcp`` shim) whose real
    memory lives in a child process. Counting only ``pid``'s own ``VmRSS``
    under-reports the true footprint by ~30x, so we sum the whole subtree.

    Delegates to :func:`platform_compat.proc_subtree_sample`, the one shared
    ``/proc`` subtree walker, rather than a local copy of that BFS and of the
    process ceiling. ``rss`` is the only reading asked for, so the pool pays no
    ``/proc/<pid>/stat`` read per process for a CPU figure it does not surface,
    and an unreadable root pid
    still returns -1 without walking anything.

    Returns -1 if ``pid`` is falsy or its own status cannot be read; otherwise
    the summed KiB (descendants that vanish mid-walk are simply skipped, so the
    result degrades gracefully to parent-only when ``children`` is unreadable).
    """
    if pid and platform_compat.IS_MACOS:
        # The footprint walk, not the child-only subtree sample: it also counts
        # the backend's session members, so a worker whose launcher exited stays
        # measured.
        mb = platform_compat.darwin_footprint_tree_mb(pid)
        return -1 if mb is None else int(mb * 1024)
    rss_kb = platform_compat.proc_subtree_sample(pid, jiffies=False, counts=False).rss_kb
    if rss_kb >= 0 or not pid or platform_compat.IS_LINUX:
        return rss_kb
    # No ``/proc``: the Windows lineage-validated walk, or the macOS footprint
    # walk (a backend is a session leader, so its session is its own tree).
    if platform_compat.IS_WINDOWS:
        mb = platform_compat.proc_rss_tree_mb_for_pid(pid)
    else:
        mb = platform_compat.darwin_footprint_tree_mb(pid)
    return -1 if mb is None else int(mb * 1024)


# --- PoolKey ----------------------------------------------------------------


@dataclass(frozen=True)
class PoolKey:
    """Immutable identity of a poolable MCP backend.

    Fields are ordered so the dataclass repr is stable and grep-friendly in
    logs. Content-hashed fields use the ``_hash`` suffix and carry SHA-256
    hex digests of the underlying structure so two keys only collide when
    the inputs are semantically equal, not by coincidence.
    """

    # Identity
    server_name: str

    # Execution shape
    command_args_hash: str
    effective_env_hash: str
    work_dir: str
    binary_version: str

    # Security boundary
    os_uid: int

    # --- Constructors ------------------------------------------------------

    @classmethod
    def from_register(cls, register: Mapping[str, Any]) -> "PoolKey":
        """Build a :class:`PoolKey` from a stub's ``Register`` payload.

        The caller is responsible for providing pre-computed content hashes
        for the structured fields (command_args, env). This mirrors the Rust
        stub's ``build_pool_key`` helper: the stub has the raw inputs and
        knows how to hash them, the gateway just validates and stores.

        Raises :class:`ValueError` on missing or malformed fields.
        """
        missing = [
            f.name
            for f in cls.__dataclass_fields__.values()  # type: ignore[attr-defined]
            if f.name not in register
        ]
        if missing:
            raise ValueError(f"Register payload missing required fields: {missing}")

        # A ``channel_id`` on the payload is IGNORED here, not rejected: the
        # stub still reports it because gatewayd threads it into the per-call
        # caller identity (see ``_build_caller_block``), and an older stub
        # against a newer daemon must keep registering cleanly. It is simply
        # not a pool dimension — see the module docstring. The same applies to
        # ``user_identity`` and to the four approval/sandbox fields
        # (``sandbox_mode``, ``autoapprove_set_hash``, ``approval_mode``,
        # ``trust_all_tools``): stubs send them, nothing here reads them, and
        # the module docstring records why none of them isolates anything.
        #
        # ``agent_name`` and ``config_snapshot_hash`` join that list. Both are
        # still SENT (see ``stub.build_register_payload``), and ``agent_name``
        # is still READ off this frame by ``daemon.connection``'s
        # ``stub_agent`` — which names a private backend's declared-env sidecar
        # and is stamped onto an app render's spool record — but gatewayd
        # threads it nowhere near pool identity. Neither partitions the pool:
        # the agent never reaches the backend process, and the snapshot hash is
        # a constant run of zeros.
        #
        # ``os_uid`` IS a dimension, so it is type-checked rather than coerced:
        # ``int()`` on a bool silently passes, and a stub sending a JSON string
        # or a bool could otherwise land in the wrong uid partition.
        os_uid = register["os_uid"]
        if isinstance(os_uid, bool) or not isinstance(os_uid, int):
            raise ValueError(f"os_uid must be int, got {type(os_uid).__name__}")

        try:
            return cls(
                server_name=str(register["server_name"]),
                command_args_hash=str(register["command_args_hash"]),
                effective_env_hash=str(register["effective_env_hash"]),
                work_dir=str(register["work_dir"]),
                binary_version=str(register["binary_version"]),
                os_uid=os_uid,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Register payload has malformed field: {exc}") from exc

    # --- Hashing -----------------------------------------------------------

    def stable_hash(self) -> str:
        """Deterministic SHA-256 hex digest suitable as a dict key across
        processes.

        Built from ``json.dumps(asdict(self), sort_keys=True)``: sorting
        fixes key order, ``asdict`` recursively unwraps the dataclass, and
        SHA-256 is collision-resistant for security-identity purposes.
        """
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def without_build(self) -> "PoolKey":
        """This key with ``binary_version`` blanked: the same server launched the
        same way, whichever build of its binary. ``max_backends`` counts these,
        so a server's older builds take no slot beside its newest one."""
        return replace(self, binary_version="")

    def human_readable(self) -> str:
        """Short log-friendly label. NOT collision-resistant — use
        :meth:`stable_hash` as the actual pool dict key.

        Delegates to :func:`kiro_crew.mcp_gateway.hashing.format_pool_label`, which
        reads the same fields off a Register payload, so the stub's log line
        and the daemon's name one identity the same way.
        """
        return format_pool_label(asdict(self))


# --- BackendPool skeleton ---------------------------------------------------


class BackendUnavailable(RuntimeError):
    """Raised by :meth:`BackendPool.get_or_create` when the circuit breaker
    is OPEN for a server, i.e. the backend has been crashing on spawn. The
    connection handler turns this into a classed ``capacity`` reply carrying
    ``retry_after_secs`` and NO fallback tag: a refusal about the host or the
    moment never authorises the stub's own exec, because concurrent fallbacks are
    the unaccounted fan-out the daemon exists to bound."""


class PoolAtCapacity(RuntimeError):
    """Raised by :meth:`BackendPool.add` when the pool is full and no idle
    backend can be evicted to make room (every slot is actively attached).
    A new build of a server already in the pool is never refused for this.
    The connection handler turns this into a ``rejected`` reply of class
    ``capacity`` carrying ``retry_after_secs`` and NO ``fallback`` tag: this is
    a property of the host, not of the target, so authorising the stub's own
    unpooled exec would add a process to a host that just refused one -- and the
    daemon cannot even charge that exec, because a stub predating
    ``spawn_queue`` closes its socket before exec'ing. A stub that understands
    the class answers kiro-cli a typed error and keeps serving; one that does
    not takes its terminal exit and that session loses this server's tools."""


# Default deadline (seconds) for draining backends during a blue-green
# credential-rotation cutover. A draining backend serves in-flight requests
# until either its refcount drops to 0 or this deadline expires, whichever
# comes first.
DRAIN_DEADLINE_SECS = 60.0


# Maximum re-spawn attempts when a blue-green cutover keeps landing inside the
# spawn window. Bounds a pathological drain-storm from looping forever; after
# this many collisions the last-spawned backend is pooled as-is (it raced the
# most recent rotation and will be caught by the next drain / idle sweep).
_MAX_SPAWN_DRAIN_RETRIES = 3


class _DrainedDuringSpawn(RuntimeError):
    """Internal signal: a blue-green cutover advanced the drain epoch while a
    backend was being spawned, or the backend fails the caller's ``reusable``
    check (what it was spawned for was retired meanwhile), so
    :meth:`BackendPool.add` refused to insert it into the active pool. Caught by
    :meth:`get_or_create`, which discards the backend and respawns fresh."""


@dataclass
class _DrainingBackend:
    """A backend removed from the active pool and finishing in-flight work.

    The heartbeat sweeper reaps it when ``refcount == 0`` or the deadline
    passes, whichever first. ``digest`` is retained so the reaper can skip a
    backend that is still reserved (handed out but not yet attached): reaping
    it at refcount==0 would kill it out from under a stub mid-``attach_stub``.
    """

    backend: "Backend"
    deadline: float  # monotonic deadline
    digest: str


@dataclass(frozen=True)
class ServerDrain:
    """What :meth:`BackendPool.drain_server` did to one server's backends.

    ``evicted`` were idle and are already shut down. ``draining`` were in use
    (or reserved mid-attach) and keep serving their in-flight calls until their
    refcount reaches zero or the drain deadline passes. ``private`` are
    connection-private backends of the same server, left alone: each belongs to
    one session for that session's lifetime and no later acquire can reach it,
    so it ends with its session rather than on a deadline.
    """

    evicted: int
    draining: int
    private: int


class BackendPool:
    """Collection of running backends keyed by :meth:`PoolKey.stable_hash`.

    Provides add/get/evict/shutdown_all, idle-timeout sweeping, LRU
    eviction under capacity pressure, and refcount-aware drain.

    All methods assume single-threaded access from the asyncio event loop
    and serialize mutations through ``_lock``. Attempting to share the
    pool across loops or threads is a usage error.
    """

    def __init__(
        self,
        max_backends: int,
        *,
        breaker: Optional[CircuitBreaker] = None,
    ) -> None:
        if max_backends < 1:
            raise ValueError(f"max_backends must be >= 1, got {max_backends}")
        self._max_backends = max_backends
        #: Servers whose idle backend the sweeper keeps (:meth:`evict_idle`). A
        #: ``replace-targets`` frame may change it while the daemon runs.
        self.keep_alive_servers: frozenset[str] = frozenset()
        #: Aliases of the servers taken off this daemon while it ran (``replace-targets``).
        #: Their backends finish the calls they run and get no new one.
        self.dropped_servers: frozenset[str] = frozenset()
        # Optional shared circuit breaker keyed by ``server_name``. ``None``
        # disables breaking entirely (the default, so existing call sites and
        # tests keep their behavior); ``run_gatewayd`` injects a live breaker.
        self._breaker = breaker
        self._backends: dict[str, "Backend"] = {}
        self._lock = asyncio.Lock()
        # Per-digest spawn locks dedupe concurrent first-attach for the same
        # PoolKey so the pool only ever spawns one backend per key even when
        # two stubs register at the exact same tick. Entries are cleaned up
        # when the corresponding backend is evicted from ``_backends``.
        self._spawn_locks: dict[str, asyncio.Lock] = {}
        # Digests of backends handed out by get_or_create/get that the caller
        # has not yet attached via ``attach_stub``. A reserved backend MUST
        # NOT be selected by the idle or LRU sweeper even though its refcount
        # is still 0. Callers MUST call :meth:`unreserve` after attaching (or
        # if they bail without attaching).
        # Per-digest reservation refcount (not a set): concurrent reservers of
        # the same key must not collapse, or one caller's unreserve would drop
        # another's eviction protection. A digest is reserved iff count > 0.
        self._reserved_digests: dict[str, int] = {}
        # Resident slots claimed for spawns not yet landed in ``_backends``,
        # keyed by digest. Counted as occupied by every capacity check so a
        # burst of distinct keys cannot all pass ``add``'s door at once; at most
        # one per digest because the per-key spawn lock serialises spawns.
        self._resident_pending: dict[str, ResidentSlot] = {}
        # Strong refs to fire-and-forget shutdown tasks, each with the backend it
        # reaps. The event loop keeps only a weak reference to a bare create_task,
        # so without this an evicted backend's shutdown task can be GC'd before
        # it reaps the subprocess — leaking the process + its pipes, the exact
        # exhaustion eviction exists to prevent. Dropped via a done-callback.
        self._shutdown_tasks: dict[asyncio.Task[None], "Backend"] = {}
        # Counters surfaced via :meth:`stats` for tests and operator tooling.
        # Mutations happen under ``_lock`` (or inside the ``get_or_create``
        # spawn-lock for ``spawns``) so they are race-free.
        self._evictions_idle = 0
        self._evictions_lru = 0
        self._spawns = 0
        # Count of capacity-driven rejections (pool full, nothing evictable).
        # Surfaced in :meth:`stats` so a sustained-overflow fallback storm is
        # observable rather than invisible in the stub's best-effort log.
        self._capacity_rejects = 0
        # Blue-green draining: backends moved here continue serving in-flight
        # requests but are invisible to acquire. The heartbeat sweeper reaps
        # them on refcount==0 or deadline expiry.
        self._draining: list[_DrainingBackend] = []
        # Backends bound to ONE connection, keyed by stub_uuid. Deliberately a
        # separate map from ``_backends``: an entry here is never a reuse
        # candidate (that is the point), sits at refcount 1 for its whole life,
        # and is released when its stub disconnects rather than by the idle or
        # LRU sweeper. Keeping it out of ``_backends`` also keeps it out of the
        # ``_max_backends`` budget — a refcount-1 backend can never be an
        # eviction victim, so counting these would let them accumulate as
        # unevictable occupants until a new SHARED acquire finds nothing to
        # evict and is rejected outright.
        self._exclusive: dict[str, "Backend"] = {}
        # Blue-green cutover generation. Bumped on every drain so an in-flight
        # spawn that started before a credential rotation can detect that a
        # cutover landed while it was suspended and refuse to pool its
        # (now stale-credential) backend as active. See ``get_or_create``.
        self._drain_epoch = 0
        # The same guard scoped to ONE server: ``drain_server`` bumps only the
        # named server's entry, so a spawn of that server that started before
        # the recycle (reading its old boot-time input) is refused, while a
        # spawn of any other server is not made to respawn for nothing. Keyed by
        # server name; an entry exists only for a server an operator recycled.
        self._server_drain_epochs: dict[str, int] = {}
        # Set whenever a backend joins or leaves the sets live_backend_identities
        # reads (a reaped one once it is down); the backend record writer waits on it.
        self.live_set_changed = asyncio.Event()

    @property
    def max_backends(self) -> int:
        return self._max_backends

    def __len__(self) -> int:
        # Snapshot read; concurrent add/evict may race but length is
        # advisory (used for metrics / capacity heuristics only).
        return len(self._backends)

    def stats(self) -> dict[str, int]:
        """Point-in-time counters for tests and diagnostics."""
        return {
            "size": len(self._backends),
            "max_backends": self._max_backends,
            "evictions_idle": self._evictions_idle,
            "evictions_lru": self._evictions_lru,
            "spawns": self._spawns,
            "capacity_rejects": self._capacity_rejects,
            "draining": len(self._draining),
            "resident_pending": len(self._resident_pending),
            # Reported separately because these sit outside ``max_backends`` by
            # design: an operator reading "size" against the budget would
            # otherwise have no way to see the per-connection processes at all.
            "exclusive": len(self._exclusive),
        }

    async def metrics_snapshot_async(self) -> dict[str, Any]:
        """Per-backend snapshot, taken off the event loop.

        Snapshots per-backend identity under the pool lock (fast, on-loop),
        then performs the blocking ``/proc`` RSS walk off the event loop via
        ``asyncio.to_thread``. Snapshotting first is load-bearing: iterating
        ``_backends`` in the worker thread can race a concurrent add/evict
        ("dict changed size during iteration").

        ``stubs`` is ``refcount``, which is ``len(_stub_inboxes)`` — the number
        of attached stub CONNECTIONS. It is named for what it counts because it
        is not a session count and cannot be read as one: an agent runtime opens
        ONE stub per MCP server however many sessions it hosts, so a runtime
        serving several sessions contributes 1. As a session count it is a lower
        bound, and every figure derived from it (the pool's own "what this would
        cost unpooled" estimate) inherits that. The session count is not
        derivable here: the pool knows stub uuids and caller identities pushed to
        it, not the set of sessions riding each stub.
        """
        now = time.monotonic()
        async with self._lock:
            entries = [
                (
                    {
                        "server": b.pool_key.server_name,
                        # No agent key. The agent is not a pool dimension, so a
                        # row describes a process one or several agents share and
                        # there is no single agent to name.
                        "pid": b.pid,
                        "stubs": b.refcount,
                        "idle_s": round(max(0.0, now - b.last_used_at), 1),
                    },
                    b.pid,
                )
                for b in self.live_pooled_backends()
            ]
            base = self.stats()
        pids = [pid for _, pid in entries]
        rss_by_pid = await asyncio.to_thread(lambda: {pid: backend_rss_kb(pid) for pid in pids})
        rows: list[dict[str, Any]] = []
        for row, pid in entries:
            row["rss_kb"] = rss_by_pid.get(pid, -1)
            rows.append(row)
        return {**base, "backends": rows}

    def note_backend_death(self, breaker_key: str, uptime_secs: float) -> None:
        """Record that the backend identified by ``breaker_key`` died after
        ``uptime_secs``.

        ``breaker_key`` MUST be the PoolKey ``stable_hash()`` (a per-identity
        digest), NOT the bare ``server_name``: in the shared pool one server
        name maps to many distinct PoolKeys, so keying the breaker by name
        would let a healthy same-named sibling zero another identity's
        fast-death tally (defeating the breaker) and let one identity's crash
        loop trip the breaker for every co-tenant. Delegates to the circuit
        breaker (no-op when no breaker is wired). The breaker itself ignores
        deaths whose uptime exceeds its fast-death threshold, so callers can
        pass the real uptime unconditionally.
        """
        if self._breaker is not None:
            self._breaker.record_death(breaker_key, uptime_secs)

    def note_backend_healthy(self, breaker_key: str) -> None:
        """Record that the backend identified by ``breaker_key`` (the PoolKey
        ``stable_hash()`` — see :meth:`note_backend_death`) is healthy,
        clearing any accumulated fast-death tally and closing an OPEN breaker.
        No-op when no breaker is wired."""
        if self._breaker is not None:
            self._breaker.record_healthy(breaker_key)

    def live_backend_identities(self) -> list[tuple[int, Optional[str]]]:
        """``(pid, start_id)`` of every pooled, draining and connection-private
        backend, and of every one a tracked shutdown (:meth:`spawn_shutdown`) is
        still taking down. Each is a session leader (``start_new_session=True``, so
        ``pid == pgid``), and the record writer persists these out-of-band so a
        supervising manager or the next daemon can reap survivors of a gatewayd
        that died without running :meth:`shutdown_all`.

        Draining backends (blue-green cutover) keep running as live session
        leaders for up to :data:`DRAIN_DEADLINE_SECS` after leaving the active
        index, so they MUST appear here too, or a gatewayd SIGKILLed during the
        drain window leaves them orphaned. The start id is the one each backend
        captured at spawn (:attr:`Backend.start_id`), never re-read here.
        """
        backends = list(self._backends.values())
        backends.extend(e.backend for e in self._draining)
        # Connection-private backends are ordinary child processes; being outside
        # the reuse index and the capacity budget does not make them any less
        # orphanable by a SIGKILLed gatewayd.
        backends.extend(self._exclusive.values())
        backends.extend(self._shutdown_tasks.values())
        return [(b.pid, b.start_id) for b in backends if b.pid is not None]

    async def add(
        self,
        key: PoolKey,
        backend: "Backend",
        *,
        reserve: bool = False,
        spawn_epoch: Optional[tuple[int, int]] = None,
        reusable: Optional[Callable[["Backend"], bool]] = None,
    ) -> None:
        """Register a freshly-spawned backend under ``key``.

        Raises :class:`RuntimeError` if another backend is already attached
        under the same key; callers should consult :meth:`get_or_create`
        which handles dedup and LRU eviction automatically.

        If the pool is at :attr:`max_backends` capacity, one idle entry is
        evicted via LRU policy (lowest ``last_used_at``) before insertion.
        A backend with active refcount is NOT a valid eviction target —
        :meth:`_pick_lru_idle_locked` returns ``None`` if every entry is
        in use, and ``add`` then raises :class:`PoolAtCapacity` unless a
        server's other builds fill the pool (:meth:`_make_room_locked`). The spawn path
        in :meth:`get_or_create` translates that into a classed ``capacity``
        rejection the stub must WAIT on -- never an authorisation to run the
        backend unpooled, which would put the launch outside every budget.

        ``spawn_epoch`` is the :meth:`_spawn_epoch` value (the pool-wide
        :attr:`_drain_epoch` and this server's own recycle epoch) observed by
        the caller immediately before it started spawning. If a blue-green
        cutover advanced either while the spawn was in flight, the backend
        was launched with the pre-rotation credential and MUST NOT be pooled
        as active — :class:`_DrainedDuringSpawn` is raised so
        :meth:`get_or_create` discards it and respawns fresh. ``None`` (the
        default) disables the guard. ``reusable`` is the same guard for a
        caller's own condition: checked under the lock that
        :meth:`drain_matching_to_bluegreen` takes, so a backend that a retirement
        made stale while it spawned is never pooled.
        """
        digest = key.stable_hash()
        async with self._lock:
            if spawn_epoch is not None and spawn_epoch != self._spawn_epoch(key.server_name):
                raise _DrainedDuringSpawn(
                    f"blue-green cutover during spawn of {key.human_readable()}"
                )
            if reusable is not None and not reusable(backend):
                raise _DrainedDuringSpawn(
                    f"target of {key.human_readable()} retired during its spawn"
                )
            if digest in self._backends:
                raise RuntimeError(
                    f"pool key collision: {key.human_readable()} already has a backend"
                )
            slot = self._resident_pending.pop(digest, None)
            if slot is not None:
                # The capacity check already ran when the slot was reserved,
                # before the spawn; the slot now becomes the entry.
                slot._consume()
            else:
                await self._make_room_locked(key)
            self._backends[digest] = backend
            self.live_set_changed.set()
            if reserve:
                # Reserve UNDER the insert lock so a concurrent add() under
                # capacity pressure can't LRU-evict this brand-new idle,
                # unreserved backend in the window before the caller reserves.
                self._reserved_digests[digest] = self._reserved_digests.get(digest, 0) + 1

    async def get_or_create(
        self,
        key: PoolKey,
        spawn: Callable[[], Awaitable["Backend"]],
        *,
        reusable: Optional[Callable[["Backend"], bool]] = None,
    ) -> "Backend":
        """Return the backend for ``key``, spawning via ``spawn()`` if absent.

        Concurrent callers with the same key serialise through a per-digest
        :class:`asyncio.Lock` so ``spawn()`` only runs once even under a
        burst of simultaneous first-attaches. Dead backends (``is_alive``
        false) are treated as absent: the stale entry is evicted and
        ``spawn()`` runs again.

        ``reusable`` (``None`` = every live backend is) is the caller's own
        condition on a backend it may be handed. A live entry that fails it is
        retired to the draining list, where its in-flight calls finish, and a
        fresh one is spawned. A fresh one that fails it (what it was spawned for
        was retired while it spawned) is discarded and spawned again, like a
        backend that raced a blue-green cutover.

        The returned backend is **reserved** against idle/LRU eviction. The
        caller MUST call :meth:`unreserve` once ``backend.attach_stub``
        completes (or if the caller bails without attaching).
        """

        def _usable(backend: "Backend") -> bool:
            return (
                backend.is_alive
                and not backend.quarantined
                and not backend.unshareable_reason
                and (reusable is None or reusable(backend))
            )

        digest = key.stable_hash()
        existing = await self.get(key)
        if existing is not None and _usable(existing):
            self.reserve(key)
            return existing

        # Serialise per-key so we spawn exactly once. Grabbing (or creating)
        # the per-key lock needs to be atomic against other callers that
        # would otherwise instantiate a second Lock — briefly hold _lock.
        async with self._lock:
            lock = self._spawn_locks.get(digest)
            if lock is None:
                lock = asyncio.Lock()
                self._spawn_locks[digest] = lock

        try:
            async with lock:
                # Double-check after acquiring the per-key lock: another task
                # may have completed the spawn while we were queued.
                existing = await self.get(key)
                if existing is not None and _usable(existing):
                    self.reserve(key)
                    return existing
                if existing is not None and existing.is_alive and not existing.quarantined:
                    # Live but failing ``reusable``: retired, not killed, so the
                    # calls its attached stubs have in flight still finish. The
                    # per-key spawn lock stays held for the respawn below.
                    await self._retire_to_draining(digest, existing)
                    existing = None
                if existing is not None and existing.is_alive and existing.quarantined:
                    # Quarantine enforcement: never hand a quarantined backend to
                    # a new stub — it may still be executing cancelled (possibly
                    # wedged) work. Shut it down and spawn a fresh one.
                    logger.info(
                        "get_or_create: backend pid=%s for %s is quarantined — "
                        "shutting down and spawning fresh",
                        existing.pid,
                        key.server_name,
                    )
                    try:
                        await existing.shutdown()
                    except Exception:
                        logger.debug("quarantined backend shutdown failed", exc_info=True)
                    # We hold the per-key spawn lock — keep it across the evict
                    # (fork convention; a plain evict would drop it and allow a
                    # concurrent get_or_create to spawn a duplicate backend).
                    await self.evict(key, keep_spawn_lock=True)
                    existing = None
                if existing is not None:
                    # Stale/dead entry — record the death against the breaker
                    # (a no-op when the death was slow or the breaker disabled)
                    # and drop it so the replacement slot is free.
                    self.note_backend_death(
                        existing.pool_key.stable_hash(),
                        time.monotonic() - existing.created_at,
                    )
                    # We hold the per-key spawn lock here and respawn under it
                    # below, so keep it: dropping it while stale.shutdown() yields
                    # would let a concurrent get_or_create create a second lock
                    # and spawn a duplicate backend.
                    stale = await self.evict(key, keep_spawn_lock=True)
                    if stale is not None:
                        # Tracked, so the record keeps it until it is down.
                        await asyncio.shield(self.spawn_shutdown(stale))

                # Circuit breaker: refuse to respawn a server that is
                # crash-looping, so the gateway stops churning spawns against a
                # broken binary. The stub is told to retry, never to exec its own:
                # a breaker-open answer is capacity-classed. Checked AFTER
                # recording the stale death above so the death that trips the
                # breaker blocks this very respawn.
                if self._breaker is not None and not self._breaker.allow(key.stable_hash()):
                    raise BackendUnavailable(
                        f"circuit breaker OPEN for server {key.server_name!r}; "
                        "refusing to spawn (recent crash loop)"
                    )

                # Spawn under an epoch guard: if a blue-green cutover advances
                # the drain epoch while spawn() is suspended, the backend was
                # launched with the pre-rotation credential — add() rejects it
                # with _DrainedDuringSpawn and we respawn fresh. Bounded retries
                # keep a pathological drain storm from looping forever.
                #
                # The epoch guard stays ARMED on EVERY attempt (including the
                # last): disabling it on the final try would let a rotation racing
                # that spawn admit a stale-credential backend into the active pool
                # AFTER the drain completed, defeating revocation. If the retries
                # are exhausted (a persistent rotation storm), we discard the last
                # backend and raise BackendUnavailable — a capacity-classed refusal
                # the stub retries against, never an unaccounted per-session exec —
                # rather than pooling a possibly-stale backend.
                for _attempt in range(_MAX_SPAWN_DRAIN_RETRIES + 1):
                    spawn_epoch = self._spawn_epoch(key.server_name)
                    backend = await spawn()
                    try:
                        await self.add(
                            key,
                            backend,
                            reserve=True,
                            spawn_epoch=spawn_epoch,
                            reusable=reusable,
                        )
                    except _DrainedDuringSpawn as superseded:
                        # Stale backend raced a rotation or a retirement — discard
                        # it (shielded so a concurrent cancel can't orphan it) and
                        # respawn against what is current now.
                        logger.info(
                            "get_or_create: %s — discarding stale backend and respawning",
                            superseded,
                        )
                        # Track the reap so daemon shutdown can join it if this
                        # caller is cancelled while preserving retry ordering.
                        reap = self.spawn_shutdown(backend)
                        with contextlib.suppress(Exception):
                            await asyncio.shield(reap)
                        continue
                    except BaseException:
                        # BaseException (incl. CancelledError): a cancel delivered
                        # during add() or the _spawns lock would otherwise skip
                        # cleanup and orphan the just-spawned subprocess (never
                        # inserted into _backends, so unreachable by evict_idle /
                        # shutdown_all). Shield the shutdown so the cancel can't
                        # abort it mid-way.
                        try:
                            await asyncio.shield(backend.shutdown(timeout=2.0))
                        except Exception:
                            pass
                        raise
                    async with self._lock:
                        self._spawns += 1
                    return backend
                # Retries exhausted under a persistent rotation storm: the last
                # backend was already discarded by the final _DrainedDuringSpawn
                # branch. Refuse as capacity rather than pooling a stale one.
                raise BackendUnavailable(
                    f"repeated blue-green cutover during spawn of "
                    f"{key.server_name!r}; refusing to pool a possibly-stale "
                    f"backend (credential rotation storm)"
                )
        finally:
            # Reap the per-digest spawn lock on the error paths (breaker OPEN,
            # spawn failure, capacity) where no backend landed in _backends —
            # otherwise it is never reaped (every cleanup site keys off a live
            # backend) and _spawn_locks grows unbounded under a crash loop.
            # Only reap when the lock is idle (no holder, no queued waiter): a
            # queued waiter proceeds to spawn (or reaps it on its own failure).
            async with self._lock:
                if digest not in self._backends:
                    # A slot claimed for this spawn that never landed (retries
                    # exhausted, spawn raised past the closure's own release)
                    # would otherwise hold a capacity unit forever.
                    leftover = self._resident_pending.get(digest)
                    if leftover is not None and _lock_idle(lock):
                        leftover.release()
                if (
                    digest not in self._backends
                    and self._spawn_locks.get(digest) is lock
                    and _lock_idle(lock)
                ):
                    self._spawn_locks.pop(digest, None)

    async def get(self, key: PoolKey) -> Optional["Backend"]:
        """Return the backend attached to ``key``, or ``None`` if absent."""
        digest = key.stable_hash()
        async with self._lock:
            return self._backends.get(digest)

    async def get_by_digest(self, digest: str) -> Optional["Backend"]:
        """Return the ALIVE backend whose storage digest is exactly ``digest``.

        Used by the MCP Apps ``app-call`` control path: the spool record binds
        the PRODUCING backend's full PoolKey digest, and the callback resolves
        exclusively through it. Resolving by server name alone would let an
        app callback land on a co-pooled tenant's backend for the same server
        (different credentials / sandbox / approval identity) — an exact-digest
        match makes cross-partition execution impossible; a dead or evicted
        backend is a plain deny, never a fallback.

        A per-connection backend's storage digest carries its ``stub_uuid``, so
        two connections to the same server under an identical PoolKey do NOT
        share a digest. That is what preserves the exact-match guarantee here:
        without it an app callback could resolve onto another session's private
        backend for the same server. A backend of a dropped server is not returned:
        it only finishes the calls it runs (:attr:`dropped_servers`).
        """
        async with self._lock:
            backend = self._backends.get(digest)
            if backend is None:
                backend = next(
                    (b for b in self._exclusive.values() if b.storage_digest == digest),
                    None,
                )
        if (
            backend is not None
            and backend.is_alive
            and mcp_server_alias(backend.pool_key.server_name) not in self.dropped_servers
        ):
            return backend
        return None

    def spawn_shutdown(self, backend: "Backend") -> "asyncio.Task[None]":
        """Reap ``backend`` on the event loop without awaiting it here.

        Used where the caller may itself be cancelled: an ``await`` on a
        cancelled task re-raises before the shutdown runs, leaking the child.
        The task is strongly referenced until done, since the loop holds only a
        weak reference to a bare ``create_task`` -- and :meth:`shutdown_all`
        joins it, so a reap the daemon's teardown interrupted is still finished
        before the daemon returns. The stub-disconnect path in ``gatewayd`` reaps
        a connection-private backend this way for exactly that reason: the
        connection handler is what teardown cancels. A caller may await the
        returned task through ``asyncio.shield`` to preserve its own ordering.
        """
        task = asyncio.create_task(_safe_shutdown(backend))
        self._shutdown_tasks[task] = backend
        task.add_done_callback(self._shutdown_done)
        return task

    def _shutdown_done(self, task: "asyncio.Task[None]") -> None:
        # The backend is down: only now may the record drop it.
        self._shutdown_tasks.pop(task, None)
        self.live_set_changed.set()

    async def acquire_exclusive(
        self,
        key: PoolKey,
        stub_uuid: str,
        spawn: Callable[[], Awaitable["Backend"]],
    ) -> "Backend":
        """Spawn a backend bound to ``stub_uuid`` alone and register it.

        Never consults ``_backends``, so an identical PoolKey arriving on
        another connection can never resolve onto this backend. Also skips the
        ``_max_backends`` budget -- this is the process topology the host would
        have with no gateway at all, and subjecting it to the pooling capacity
        limit would let opted-out connections reject pooled ones.

        The caller MUST call :meth:`release_exclusive` when the connection ends.
        """
        backend = await spawn()
        # Before registering: ``storage_digest`` derives from this, and both the
        # app-call resolver and the spool record read it the moment the backend
        # is reachable.
        backend.exclusive_token = stub_uuid
        try:
            async with self._lock:
                existing = self._exclusive.pop(stub_uuid, None)
                self._exclusive[stub_uuid] = backend
                self.live_set_changed.set()
                self._spawns += 1
        except BaseException:
            # Between spawn() returning and registration completing the child is
            # reachable from NOTHING: not the connection teardown, not
            # shutdown_all. Acquiring ``_lock`` can yield, so a cancel landing
            # here would leak the process. Reap it on the way out, as a tracked
            # task rather than an await — this handler may itself be cancelled,
            # and an await would re-raise before the shutdown ran.
            self.spawn_shutdown(backend)
            raise
        if existing is not None:
            # stub_uuid is a fresh uuid4 per connection, so this means the same
            # connection registered twice. Track the loser so daemon shutdown
            # can join its reap if this caller is cancelled while waiting.
            await asyncio.shield(self.spawn_shutdown(existing))
        return backend

    async def release_exclusive(self, stub_uuid: str) -> Optional["Backend"]:
        """Unregister ``stub_uuid``'s private backend and return it for shutdown.

        Returns ``None`` when the connection had no private backend -- the
        normal case for a pooled stub, which makes this safe to call
        unconditionally on every disconnect.
        """
        async with self._lock:
            return self._exclusive.pop(stub_uuid, None)

    async def reserve_resident_slot(self, key: PoolKey) -> ResidentSlot:
        """Claim a ``max_backends`` slot for ``key`` BEFORE spawning into it.

        Raises :class:`PoolAtCapacity` when the pool is full of attached or
        already-claimed entries and no idle one can be LRU-evicted
        (:meth:`_make_room_locked`) -- with nothing
        spawned, so the caller has nothing to reap. Idempotent per
        digest while a claim is pending: the per-key spawn lock means one spawn
        per digest is in flight, and a blue-green retry inside it reuses the
        same slot. A digest that already has a live entry gets a consumed
        (no-op) slot, since ``get_or_create`` reuses that entry instead.
        """
        digest = key.stable_hash()
        async with self._lock:
            pending = self._resident_pending.get(digest)
            if pending is not None:
                return pending
            slot = ResidentSlot(self, digest, key.without_build())
            if digest in self._backends:
                slot._consume()
                return slot
            await self._make_room_locked(key)
            self._resident_pending[digest] = slot
            return slot

    async def _make_room_locked(self, key: PoolKey) -> None:
        """Make room for a new entry under ``key`` or raise :class:`PoolAtCapacity`.

        Caller MUST hold ``self._lock``. The cap counts servers, not builds
        (:meth:`PoolKey.without_build`): an upgrade re-keys a server while old
        stubs stay attached, and counting every build refused the new one. So a
        new build of a counted server, or another server while fewer than the
        cap are counted, is admitted with nothing evicted. Only for a server with
        no slot at a full count does the LRU evict another server's backends, and
        only from a server whose entries can all go, since that frees a slot.
        """
        while (entries := len(self._backends) + len(self._resident_pending)) >= self._max_backends:
            counted = {b.pool_key.without_build() for b in self._backends.values()}
            counted.update(s.key for s in self._resident_pending.values())
            if key.without_build() in counted or len(counted) < self._max_backends:
                logger.info(
                    "pool holds %d entries (cap %d); admitting %s, since a server's "
                    "other builds take no slot of their own",
                    entries,
                    self._max_backends,
                    key.human_readable(),
                )
                return
            # A slot frees only once every entry of one server has gone, so the
            # LRU takes from one server whose entries can all go; evicting part
            # of a server still in use frees nothing.
            if await self._evict_lru_locked(self._freeable_server_locked().__contains__) is None:
                break
        else:
            return
        self._capacity_rejects += 1
        raise PoolAtCapacity(
            f"pool at capacity ({self._max_backends}) and no idle "
            f"backend to evict for {key.human_readable()}"
        )

    def _release_resident_slot(self, slot: ResidentSlot) -> None:
        # Synchronous: a dict pop on the single event loop needs no lock, and
        # the release runs from ``finally`` blocks that must not yield.
        if self._resident_pending.get(slot.digest) is slot:
            self._resident_pending.pop(slot.digest, None)

    @property
    def resident_pending(self) -> int:
        """Slots claimed for spawns that have not landed yet."""
        return len(self._resident_pending)

    def reserve(self, key: PoolKey) -> None:
        """Mark ``key`` as in-flight (handed out, not yet attached).

        A reserved backend is invisible to the idle/LRU sweeper even at
        refcount==0. The caller MUST call :meth:`unreserve` once
        ``backend.attach_stub`` completes (or if the caller bails without
        attaching). This method is NOT async — it runs under the caller's
        existing context and does not need the pool lock because set-add on
        a small CPython set is thread-safe for single-writer (the event loop).
        """
        digest = key.stable_hash()
        self._reserved_digests[digest] = self._reserved_digests.get(digest, 0) + 1

    def backends_hosting_stub(self, stub_uuid: str) -> list["Backend"]:
        """Live backends whose inbox table names ``stub_uuid`` — normally at
        most one; a list because a stub mid-respawn can transiently appear
        on two. Covers BOTH pooled and exclusive (private) backends: a
        private stub rekeys the same way a pooled one does, and omitting it
        would leave the previous caller's subscriptions routing to the new
        owner. Read-only snapshot for callers that must reach the backend a
        stub is attached to (e.g. the claim rekey's subscription eviction).
        """
        return [
            b
            for b in (*self._backends.values(), *self._exclusive.values())
            if stub_uuid in b._stub_inboxes
        ]

    def unreserve(self, key: PoolKey) -> None:
        """Release the in-flight reservation for ``key``.

        Safe to call even if the key was never reserved (idempotent discard).
        """
        digest = key.stable_hash()
        remaining = self._reserved_digests.get(digest, 0) - 1
        if remaining > 0:
            self._reserved_digests[digest] = remaining
        else:
            self._reserved_digests.pop(digest, None)

    async def evict(
        self,
        key: PoolKey,
        *,
        keep_spawn_lock: bool = False,
        expected: Optional["Backend"] = None,
    ) -> Optional["Backend"]:
        """Detach the backend for ``key`` from the pool and return it.

        Caller is responsible for shutting the backend down. Returns
        ``None`` if no backend was registered. In-flight reservations are
        NOT cleared here — they settle through their balanced
        ``reserve``/``unreserve`` pairs (see the body comment).

        Set ``keep_spawn_lock`` when the caller already holds the per-key
        spawn lock and is about to respawn under it (the ``get_or_create``
        stale-replacement path). Popping the lock there would let a
        concurrent ``get_or_create`` for the same key create a fresh lock,
        bypass serialisation, and spawn a duplicate backend while this
        caller yields on ``stale.shutdown()``.
        """
        digest = key.stable_hash()
        async with self._lock:
            if expected is not None and self._backends.get(digest) is not expected:
                # A concurrent respawn replaced the backend under this digest
                # since the caller decided to evict (heartbeat sweep TOCTOU):
                # do not evict the innocent freshly-installed newcomer.
                return None
            backend = self._backends.pop(digest, None)
            self.live_set_changed.set()
            if not keep_spawn_lock:
                self._spawn_locks.pop(digest, None)
            # Do NOT clear _reserved_digests here. Reservations are a balanced
            # refcount (every reserve() has a matching unreserve() in a finally)
            # keyed by digest, not by Backend instance. If a concurrent caller
            # reserved this digest for a soon-to-be-replaced backend, zeroing
            # the count here would let a fresh add(reserve=True) set count=1 and
            # then the original caller's stale unreserve() drop it back to 0 —
            # under-protecting the respawned backend against the LRU sweeper
            # before it is attached. Letting the balanced pairs settle keeps the
            # new generation protected.
            return backend

    async def evict_idle(
        self,
        older_than_secs: float,
        *,
        include_pinned: bool = False,
        keep_alive_servers: frozenset[str] = frozenset(),
    ) -> int:
        """Evict every backend whose ``last_used_at`` is older than the
        threshold AND whose refcount has dropped to zero. A backend with
        attached stubs is never evicted — doing so would yank the socket
        out from under an active session.

        Prewarmed backends are ``pinned`` and sit at ``refcount == 0``
        forever (nothing stays attached to a warm-but-unused backend), so the
        plain idle rule would reclaim the exact backend prewarming exists to
        keep ready. The idle sweeper therefore skips pinned backends
        (``include_pinned=False``, the default). The credential-refresh drain
        passes ``include_pinned=True`` to deliberately force pinned backends
        down so they respawn with the fresh credential. The pinned set is
        bounded by the configured prewarm count (small, operator-controlled),
        so exempting it cannot starve the capacity cap.

        ``keep_alive_servers`` names servers the operator asked to keep for the
        daemon's whole run (``mcp_gateway.keep_alive_servers``): their idle
        backends are skipped too, so a server that holds an OAuth sign-in only in
        memory signs in once per run. Only the build a stub attached to most
        recently is kept per server (:meth:`PoolKey.without_build`); its other
        builds, left behind by an upgrade, idle out like any backend. The
        capacity LRU and the credential drain still reclaim them.

        Returns the number of backends evicted. The caller is NOT expected
        to shut down the returned backends (this method does that
        internally) so the scheduler loop can stay a tight
        ``await pool.evict_idle(...)``.
        """
        cutoff = time.monotonic() - older_than_secs
        async with self._lock:
            kept: dict[PoolKey, tuple[float, str]] = {}
            for digest, backend in self._backends.items():
                if backend.pool_key.server_name in keep_alive_servers:
                    server = backend.pool_key.without_build()
                    latest = kept.get(server)
                    if latest is None or backend.last_attached_at >= latest[0]:
                        kept[server] = (backend.last_attached_at, digest)
            kept_digests = {digest for _, digest in kept.values()}
            stale = [
                (digest, backend)
                for digest, backend in self._backends.items()
                if backend.refcount == 0
                and digest not in self._reserved_digests
                and backend.last_used_at < cutoff
                and (include_pinned or not backend.pinned)
                and digest not in kept_digests
            ]
            for digest, _ in stale:
                del self._backends[digest]
                self._spawn_locks.pop(digest, None)
            self._evictions_idle += len(stale)
        for _, backend in stale:
            logger.info(
                "evicting idle backend pool=%s age=%.1fs",
                backend.pool_key.human_readable(),
                time.monotonic() - backend.last_used_at,
            )
        # Tracked reaps, handed out before the first await (as drain_server does).
        reaps = [self.spawn_shutdown(backend) for _, backend in stale]
        if reaps:
            await asyncio.shield(asyncio.gather(*reaps))
        return len(stale)

    async def _evict_lru_locked(
        self, eligible: Callable[[str], bool] = lambda _digest: True
    ) -> Optional["Backend"]:
        """Pick and remove the least-recently-used idle backend whose digest
        ``eligible`` accepts. Caller MUST hold ``self._lock``. Returns the
        evicted backend (NOT yet shut down) or ``None`` if no entry is evictable.
        """
        victim = self._pick_lru_idle_locked(eligible)
        if victim is None:
            return None
        digest, backend = victim
        del self._backends[digest]
        # Drop the per-key spawn lock too — LRU eviction otherwise leaks a
        # Lock object per evicted digest for the life of the pool. Safe: an
        # LRU victim is idle (refcount 0, unreserved) so no in-flight spawn
        # holds this lock.
        self._spawn_locks.pop(digest, None)
        self._evictions_lru += 1
        logger.info(
            "LRU-evicting backend pool=%s last_used_age=%.2fs",
            backend.pool_key.human_readable(),
            backend._now() - backend.last_used_at,
        )
        # Shut down outside the lock — but the caller is already inside it.
        # A tracked task, so ``add`` is not blocked.
        self.spawn_shutdown(backend)
        return backend

    def _pick_lru_idle_locked(
        self, eligible: Callable[[str], bool] = lambda _digest: True
    ) -> Optional[tuple[str, "Backend"]]:
        """Find the idle (refcount=0, unreserved) entry whose digest
        ``eligible`` accepts with the smallest ``last_used_at``. Returns
        ``None`` if every such entry is in use or reserved. Caller MUST hold
        ``self._lock``.
        """
        oldest: Optional[tuple[str, "Backend"]] = None
        for digest, backend in self._backends.items():
            if not eligible(digest) or not self._lru_evictable_locked(digest, backend):
                continue
            if oldest is None or backend.last_used_at < oldest[1].last_used_at:
                oldest = (digest, backend)
        return oldest

    def _lru_evictable_locked(self, digest: str, backend: "Backend") -> bool:
        """Whether the capacity LRU may take ``backend``: idle and unreserved.

        A pinned (prewarmed) backend is never the LRU victim under capacity
        pressure — it is the warm backend a later attach reuses. The pinned set
        is bounded by the prewarm count, so skipping it cannot deadlock the cap;
        a dead pinned slot is still recycled by the heartbeat sweeper. Caller
        MUST hold ``self._lock``.
        """
        return backend.refcount == 0 and digest not in self._reserved_digests and not backend.pinned

    def _freeable_server_locked(self) -> set[str]:
        """Digests of the least recently used server whose every entry the LRU
        may take and which has no pending slot, or an empty set: evicting those
        frees one ``max_backends`` slot. Caller MUST hold ``self._lock``."""
        pending = {slot.key for slot in self._resident_pending.values()}
        servers: dict[PoolKey, list[tuple[str, "Backend"]]] = {}
        for digest, backend in self._backends.items():
            servers.setdefault(backend.pool_key.without_build(), []).append((digest, backend))
        best: Optional[tuple[float, set[str]]] = None
        for server, entries in servers.items():
            if server in pending or not all(self._lru_evictable_locked(d, b) for d, b in entries):
                continue
            last_used = max(b.last_used_at for _, b in entries)
            if best is None or last_used < best[0]:
                best = (last_used, {d for d, _ in entries})
        return best[1] if best is not None else set()

    async def drain_all_to_bluegreen(
        self,
        deadline_secs: float = DRAIN_DEADLINE_SECS,
    ) -> int:
        """Move ALL active backends (including refcount>0 and pinned) to the
        draining list for a blue-green cutover.

        Draining backends are removed from the acquire index — subsequent
        ``get_or_create`` calls will spawn fresh backends. Draining backends
        keep serving in-flight requests until reaped by
        :meth:`reap_draining`.

        Returns the count of backends moved to draining.
        """
        deadline = time.monotonic() + deadline_secs
        async with self._lock:
            # Bump the cutover generation so any in-flight spawn that started
            # before this drain (reading the pre-rotation credential) is
            # rejected by add()'s epoch guard and respawned fresh, instead of
            # landing a stale-credential backend in the freshly-drained pool.
            self._drain_epoch += 1
            return self._drain_locked(list(self._backends.keys()), deadline)

    async def drain_matching_to_bluegreen(
        self,
        retire: Callable[["Backend"], bool],
        deadline_secs: float = DRAIN_DEADLINE_SECS,
    ) -> int:
        """Move the active backends for which ``retire`` is true to the draining list.

        :meth:`drain_all_to_bluegreen` for a subset: the rest stay pooled, and the
        drain epoch is not bumped, so no other key's in-flight spawn is discarded.
        A spawn of a retired kind that lands after this call is kept out by the
        ``reusable`` check its caller passes to :meth:`get_or_create`.

        Returns the count of backends moved to draining.
        """
        deadline = time.monotonic() + deadline_secs
        async with self._lock:
            digests = [digest for digest, backend in self._backends.items() if retire(backend)]
            return self._drain_locked(digests, deadline)

    def _drain_locked(self, digests: list[str], deadline: float) -> int:
        """Move ``digests`` from the active index to the draining list. Caller holds ``_lock``."""
        for digest in digests:
            backend = self._backends.pop(digest)
            # Do NOT pop a spawn lock held by an in-flight spawn for this
            # digest — the epoch guard (or the caller's ``reusable`` check)
            # now handles the in-flight backend,
            # and popping a held lock breaks the fork convention (a
            # concurrent get_or_create would create a fresh lock and could
            # double-spawn / hit the pool-key-collision RuntimeError). Only
            # reap an idle lock (no holder, no waiter).
            lock = self._spawn_locks.get(digest)
            if lock is not None and _lock_idle(lock):
                self._spawn_locks.pop(digest, None)
            self._draining.append(
                _DrainingBackend(backend=backend, deadline=deadline, digest=digest)
            )
        return len(digests)

    async def _retire_to_draining(self, digest: str, backend: "Backend") -> None:
        """Move ``backend`` to the draining list if it is still the entry for ``digest``.

        For :meth:`get_or_create`, which holds the per-key spawn lock and
        respawns under it, so the lock is kept.
        """
        async with self._lock:
            if self._backends.get(digest) is not backend:
                return
            del self._backends[digest]
            self._draining.append(
                _DrainingBackend(
                    backend=backend,
                    deadline=time.monotonic() + DRAIN_DEADLINE_SECS,
                    digest=digest,
                )
            )

    def _spawn_epoch(self, server_name: str) -> tuple[int, int]:
        """The generation a spawn of ``server_name`` is checked against in :meth:`add`.

        The pool-wide credential-rotation epoch and the server's own recycle
        epoch: a spawn is stale when EITHER moved while it was in flight.
        """
        return (self._drain_epoch, self._server_drain_epochs.get(server_name, 0))

    async def drain_server(
        self,
        server_name: str,
        deadline_secs: float = DRAIN_DEADLINE_SECS,
        *,
        wait: bool = True,
    ) -> ServerDrain:
        """Recycle every pooled backend of one server so the next acquire boots fresh.

        For a server whose pool key did not change but whose boot-time input
        did -- a token it reads from a file at start-up, or an env key the
        pool-identity hash leaves out -- nothing else replaces the running
        process short of restarting the whole daemon. Idle backends (refcount 0,
        not reserved), prewarmed ones included, are shut down now. In-use or
        reserved ones move to the blue-green draining list with the same
        deadline the credential-rotation cutover uses, so their in-flight calls
        finish and :meth:`reap_draining` takes them down. Either way the
        backend leaves the acquire index at once, so the next session to attach
        spawns a new process.

        Only this server's recycle epoch is bumped, so a spawn of it already in
        flight (started on the old input) is refused by :meth:`add` and
        respawned, while spawns of other servers are untouched.
        Connection-private backends are counted and left alone (see
        :class:`ServerDrain`).

        ``wait=False`` returns before the idle ones are down, for a caller whose peer
        waits less than a backend may take to end: their reaps are tracked all the same.
        """
        deadline = time.monotonic() + deadline_secs
        idle: list["Backend"] = []
        moved = 0
        async with self._lock:
            self._server_drain_epochs[server_name] = (
                self._server_drain_epochs.get(server_name, 0) + 1
            )
            for digest in [
                d for d, b in self._backends.items() if b.pool_key.server_name == server_name
            ]:
                backend = self._backends.pop(digest)
                # Same spawn-lock rule as _drain_locked: only an idle
                # lock is reaped, a held one belongs to an in-flight spawn.
                lock = self._spawn_locks.get(digest)
                if lock is not None and _lock_idle(lock):
                    self._spawn_locks.pop(digest, None)
                if backend.refcount == 0 and digest not in self._reserved_digests:
                    idle.append(backend)
                else:
                    self._draining.append(
                        _DrainingBackend(backend=backend, deadline=deadline, digest=digest)
                    )
                    moved += 1
            private = sum(
                1 for b in self._exclusive.values() if b.pool_key.server_name == server_name
            )
        # Hand every idle backend to spawn_shutdown before the first await:
        # they already left _backends, so if teardown cancels this handler
        # mid-drain, shutdown_all still finds and joins their reaps.
        reaps = [self.spawn_shutdown(backend) for backend in idle]
        if reaps and wait:
            await asyncio.shield(asyncio.gather(*reaps))
        return ServerDrain(evicted=len(idle), draining=moved, private=private)

    async def reap_draining(self) -> list["Backend"]:
        """Reap draining backends whose refcount hit 0 or whose deadline
        expired.

        Returns the list of reaped backends (already shut down). Called by
        the heartbeat sweeper on each tick.
        """
        now = time.monotonic()
        reaped: list["Backend"] = []
        async with self._lock:
            for entry in self._draining:
                expired = now >= entry.deadline
                # A reserved-but-unattached draining backend (handed out by
                # get_or_create, refcount still 0, attach_stub not yet run) must
                # NOT be reaped on the refcount==0 rule — that would kill it out
                # from under a stub mid-attach. The deadline still force-kills it
                # so a bailed reservation cannot pin a draining backend forever.
                reserved = entry.digest in self._reserved_digests
                if expired or (entry.backend.refcount == 0 and not reserved):
                    reaped.append(entry.backend)
        for backend in reaped:
            if backend.refcount > 0:
                # Deadline expired with stubs still attached — broadcast gone
                # so stubs can transparently respawn onto a fresh backend.
                await backend._broadcast_backend_gone(
                    "draining deadline expired (credential-rotation cutover)"
                )
        async with self._lock:
            # Only those still draining (shutdown_all may have taken the rest), by
            # identity: Backend is a dataclass, so ``==`` would compare its fields.
            chosen = {id(backend) for backend in reaped}
            reaped = [e.backend for e in self._draining if id(e.backend) in chosen]
            self._draining = [e for e in self._draining if id(e.backend) not in chosen]
            # Each leaves _draining with a tracked reap and no await between, so the
            # record keeps it until it is down and a cancel leaves none untracked.
            reaps = [self.spawn_shutdown(backend) for backend in reaped]
        if reaps:
            await asyncio.shield(asyncio.gather(*reaps))
        return reaped

    @property
    def draining_count(self) -> int:
        """Number of backends currently in the draining list."""
        return len(self._draining)

    async def snapshot(self) -> list[tuple[PoolKey, "Backend"]]:
        """Return a point-in-time list of (key, backend) pairs. Intended
        for diagnostics and idle-sweep logic.

        The key is reconstructed via ``backend.pool_key`` — the pool does
        not store the ``PoolKey`` object separately since the digest alone
        is enough for routing.
        """
        async with self._lock:
            return [(b.pool_key, b) for b in self._backends.values()]

    def live_pooled_backends(self) -> list["Backend"]:
        """The population every pool memory figure counts: pooled backends that are alive.

        One rule for both readers of "what pooling costs and saves": the control
        snapshot (:meth:`metrics_snapshot_async`, served to the dashboard) and the
        exported pool gauges (``metrics/mcp_gateway_gauges.py``), so the two
        cannot disagree. DRAINING backends (a credential-rotation cutover's old
        process, finishing in-flight calls) and connection-private backends (held
        apart from the reuse index, never shared) are left out: neither is a
        process a session could be pooled onto. :meth:`all_backends` is the
        lifecycle view that includes them.

        Synchronous and lock-free (a list copy of the index, safe to call from the
        metric reader's thread); the async snapshot calls it under the pool lock.
        """
        return [b for b in list(self._backends.values()) if b.is_alive]

    def all_backends(self) -> list["Backend"]:
        """Return all current backends (non-async, lock-free snapshot).

        Used by the abort handler which needs to iterate backends to cancel
        in-flight requests for specific stubs. The list is a snapshot so
        mutations during iteration are safe.

        Includes backends that are DRAINING (moved out of ``_backends`` by a
        blue-green credential-rotation cutover but still finishing in-flight
        calls until refcount-0 or the drain deadline). Omitting them would let a
        stop/abort during the drain window miss in-flight calls on the old
        backend, which would then run to completion instead of being cancelled.

        Includes connection-private backends for the same reason. They are held
        apart from ``_backends`` to keep them out of the reuse index and the
        capacity budget — not out of the process lifecycle. Omitting them here
        would let a shutdown decide no work is outstanding and discard a private
        backend's pending reply, and would leave a stop/abort unable to cancel
        its in-flight calls.
        """
        return (
            list(self._backends.values())
            + [e.backend for e in self._draining]
            + list(self._exclusive.values())
        )

    async def shutdown_all(self, timeout: float = 5.0) -> None:
        """Shut down every registered backend and clear the pool.

        Errors from individual backend shutdowns are logged by the backend
        module; this method completes once every shutdown task has
        finished (successfully or not) so the server loop can ``os.unlink``
        its socket without leaving orphans behind.
        """
        async with self._lock:
            backends = list(self._backends.values())
            # Also collect draining backends so they don't leak on shutdown.
            backends.extend(entry.backend for entry in self._draining)
            # Per-connection backends are reaped on their stub's disconnect, but
            # a daemon teardown races that — collect them or they outlive the
            # gateway as orphans holding their pipes open.
            backends.extend(self._exclusive.values())
            self._backends.clear()
            self._spawn_locks.clear()
            self._draining.clear()
            self._exclusive.clear()
            self._resident_pending.clear()
            pending = list(self._shutdown_tasks)
        # Shutdowns are independent: fan out + join with gather.
        # ``return_exceptions=True`` keeps one slow/bad backend from
        # blocking the others (Python 3.10 has no TaskGroup).
        if backends:
            await asyncio.gather(
                *[b.shutdown(timeout=timeout) for b in backends],
                return_exceptions=True,
            )
        # Also join any in-flight LRU-eviction shutdown tasks so a backend
        # evicted moments before teardown is fully reaped, not orphaned.
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


def _lock_idle(lock: asyncio.Lock) -> bool:
    """True if ``lock`` is unheld and has no queued waiters — safe to reap the
    per-digest spawn lock without racing a pending acquirer (a waiter released
    but not yet scheduled still shows in ``_waiters``)."""
    if lock.locked():
        return False
    waiters = getattr(lock, "_waiters", None)
    return not waiters


async def _safe_shutdown(backend: "Backend") -> None:
    """Shutdown wrapper for fire-and-forget calls from LRU eviction.

    Swallows exceptions so an uncatchable error in one backend's teardown
    does not bring down the caller's LRU-insert path.
    """
    try:
        await backend.shutdown(timeout=2.0)
    except Exception:  # pragma: no cover — defensive only
        logger.exception("background shutdown of evicted backend failed")
