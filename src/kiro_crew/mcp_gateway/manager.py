"""Supervise the KiroCrew MCP gateway subprocess.

Lifecycle:

1. :meth:`GatewayManager.start` — spawn ``python -m
   kiro_crew.mcp_gateway.gatewayd``, wait until the unix socket appears,
   then round-trip one ping/pong to confirm the daemon is serving.
2. Background watchdog — detect exit and respawn with exponential backoff.
3. :meth:`GatewayManager.shutdown` — SIGTERM → SIGKILL the daemon on
   KiroCrew shutdown.

Gateway failures are non-fatal for KiroCrew. If the daemon crashes, the
stub's graceful-fallback path exec's the real MCP binary directly, so
sessions keep working — the only loss is the RAM sharing benefit until
the daemon recovers.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import random
import signal
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Optional

import kiro_crew.mcp_gateway.manager_http_regrant as _regrant
from kiro_crew import opt2_pycache, platform_compat
from kiro_crew.code_fingerprint import code_fingerprint, warm_code_fingerprint
from kiro_crew.config.paths import config_dir
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.env import (
    fit_child_path,
    hand_registered_path_dirs,
    mcp_runtime_path,
    pinned_gateway_spec_path,
    resolve_krb5_ccname,
)
from kiro_crew.jsonl_util import rotate_jsonl_at
from kiro_crew.mcp_gateway import agent_socket, backend_record, daemon_endpoint, transport
from kiro_crew.mcp_gateway.daemon_endpoint import _SOCKET_POLL_INTERVAL_SECS
from kiro_crew.mcp_gateway.folder_scope import shared_crew_off
from kiro_crew.mcp_gateway.hashing import GATEWAY_PATH_ENV, gateway_path
from kiro_crew.mcp_gateway.pool import READ_BUFFER_LIMIT_BYTES
from kiro_crew.mcp_gateway.shutdown_budget import TOTAL_SHUTDOWN_BUDGET_SECS, copy_scope_stops_secs
from kiro_crew.mcp_gateway.tab_tenancy import ceiling_bundled
from kiro_crew.metrics.events import (
    LIVENESS_ESCALATED_LATENCY_MS,
    LIVENESS_ESCALATED_PROBES,
    emit_counter,
    emit_histogram,
)
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.recovery.ladder import L4_GATEWAYD, LADDER, default_ladder
from kiro_crew.sandbox import _SENSITIVE_ENV_PREFIXES as _SANDBOX_SENSITIVE_ENV_PREFIXES

logger = logging.getLogger(__name__)

# Size past which a gatewayd spawn moves ``mcp-gatewayd.stdout`` to ``.1``.
_GATEWAYD_LOG_MAX_BYTES = 10 * 1024 * 1024

# Max time to wait for the gateway's unix socket to appear after spawn.
_SOCKET_READY_TIMEOUT_SECS = 5.0
# Total wait while the spawned daemon is still running past the fast bound. A
# cold start on a slow host (on-access antivirus scanning every imported file is
# common on Windows) can take longer than 5s to bind; killing that daemon drops
# every session to per-session MCP, which spawns many more cold processes.
_SOCKET_READY_SLOW_START_SECS = 30.0
# Ping/pong round-trip deadline after the socket appears. The daemon is
# serving if it echoes a pong within this window; otherwise we treat the
# spawn as failed and fall back to per-session MCP.
_PING_TIMEOUT_SECS = 2.0
# Interval between liveness probes in the watchdog. A ping round-trip
# failure (detailed below) promotes the daemon from "alive" to "zombie"
# and triggers the same respawn path we use for crashes. We cannot rely
# on ``proc.wait()`` alone — the accept loop can die silently while the
# Python process stays alive, leaving the socket unreachable.
_LIVENESS_PING_INTERVAL_SECS = 30.0
# Consecutive ping failures tolerated before declaring the daemon a
# zombie. Three gives ~90s of grace — enough for transient chaos-induced
# ping timeouts (stub kill-storms, socket drains, pool-wide eviction
# cycles) to self-heal without the watchdog tripping and killing a
# daemon that would have recovered on its own. Empirically, the 2-fail
# threshold raced with run_chaos.py and produced spurious
# "gatewayd_pid_changed_unexpectedly" during legitimate chaos tests.
#
# Reaching the threshold takes more than three quiet cycles: a cycle counts only
# when NEITHER probe answered (``_ping_with_escalation``), because the fast bound
# measures load rather than liveness and on its own cannot tell a dead accept
# loop from an event loop that is merely saturated. Under a wide fan-out that
# confusion killed a live daemon ten times in thirty-five minutes, and each kill
# severed every session's kirocrew-core transport.
_LIVENESS_MAX_CONSECUTIVE_FAILURES = 3
# Deadline for the ESCALATED probe, run once after a fast ping misses. The fast
# ping's 2s bound measures load, not liveness: a daemon carrying 100+ concurrent
# connections can be entirely healthy and still not reach its pong handler
# inside 2s, and because ``_ping_raw`` gives up at its own deadline the manager
# never SEES the late reply — so no amount of evidence in the pong helps unless
# something waits long enough to collect it. That is this probe's whole job. It
# runs at most once per interval, so the cost is one slow round-trip on a box
# already in trouble, and it is what makes "busy" distinguishable from "dead".
_LIVENESS_ESCALATED_TIMEOUT_SECS = 20.0
# SIGTERM → SIGKILL grace period on shutdown. DERIVED, never a literal: a
# hand-written 5.0 here was shorter than gatewayd's own 10s drain window, so the
# supervisor SIGKILLed every restart that had attached stubs before the daemon
# could reach ``pool.shutdown_all()``. Sourcing it from the daemon's published
# budget makes that inversion unrepresentable.
_SHUTDOWN_GRACE_SECS = TOTAL_SHUTDOWN_BUDGET_SECS
# Respawn backoff: the L4 rung of the shared recovery ladder. Floor and cap are
# READ from ``recovery.ladder.LADDER`` rather than held here so the gatewayd
# supervisor, the backend respawn, the ACP runtime rebuild and the task store
# retry on one schedule with one jitter (RFC overload-resilience §7). The two
# names stay because the stub mirrors the cap by name and a test pins it.
_L4_POLICY = LADDER.layer(L4_GATEWAYD)
_RESPAWN_BACKOFF_START_SECS = _L4_POLICY.base_secs
_RESPAWN_BACKOFF_MAX_SECS = _L4_POLICY.max_secs
# How many times start() will re-run assess-then-spawn before giving up. Two,
# because the socket can change hands exactly once under a single start: a stale
# incumbent yields and another gateway instance on the same machine wins the
# freed lock first. Round two assesses that daemon; the cap is what stops two
# instances trading the socket in a loop, and giving up is an ERROR rather than a
# silent success against a daemon that cannot serve the configured stems.
_ELECTION_ROUNDS = 2
# Lifetime cap on stand-down requests one manager will issue. _ELECTION_ROUNDS
# bounds hand-offs WITHIN one start(); this bounds them across the whole process,
# which is the case the other cap cannot reach: the watchdog also assesses
# incumbents, on an unbounded respawn loop, so two long-lived gateway instances
# sharing a socket path with divergent stub sets would otherwise stand each
# other's daemon down on every respawn, forever. Past the cap this manager stops
# asking and adopts whatever holds the socket, logging why -- a bounded number of
# cycles followed by a loud, stable, still-degrading-safely state. Removing the
# oscillation entirely needs an ownership/generation lease so one instance is the
# authorised successor; that is a protocol design and is deliberately not
# invented here.
_MAX_STAND_DOWN_REQUESTS = 3
# How often the watchdog RE-checks an adopted daemon's target coverage.
# Deliberately much slower than the liveness ping: drift is a
# config-vs-daemon mismatch that only changes when a gateway restarts or
# its stub_servers set is edited, so probing it on every ping would buy
# nothing and would spend the _MAX_STAND_DOWN_REQUESTS budget within ~90s
# against an incumbent that refuses to yield. At five minutes a genuinely
# stale survivor is repaired within one interval instead of living until
# the next full gateway start, while a refusing incumbent still settles
# after three asks -- bounded contention, not an unbounded loop.
_DRIFT_RECHECK_INTERVAL_SECS = 300.0

# What to do about the daemon holding the socket. Plain strings rather than an
# Enum so they read the same in a log line as in a branch.
#: Keep the incumbent (it covers our stems, or it will not yield and still serves).
_ADOPT = "adopt"
#: It released the socket; put our own daemon there.
_SPAWN = "spawn"
#: Neither is safe right now -- fail the start rather than report a false ready.
_ABORT = "abort"

# Outcomes of a stand-down request. _DRAINING must stay distinct from _REFUSED:
# a daemon that ACCEPTED has already closed its accept loop and so is not
# adoptable, while one that REFUSED is still serving and is.
_RELEASED = "released"
_DRAINING = "draining"
_REFUSED = "refused"

# Python module invoked as the gateway daemon. Kept as a constant so
# tests can monkey-patch it and the spawn path stays one line.
_GATEWAYD_MODULE = "kiro_crew.mcp_gateway.gatewayd"

# Env-var prefixes scrubbed before spawning the gateway daemon and every
# pooled MCP backend it spawns. Reuse sandbox's canonical all-modes list so
# the AWS/SSH/GPG/credential-helper prefixes stay in sync going forward
# (the previous hand-maintained tuple carried a stale
# "Mirrors sandbox" comment that could silently drift). ``AWS_ACCESS`` is kept
# on top because the daemon is more exposed than a credential_process-backed
# session. The scrub always runs; the one thing added back after it is the
# gateway's boot-time ``SSH_AUTH_SOCK``, for the backends an operator names
# (``agent_socket``), on its own channel and never through this list.
#
# We deliberately do NOT scrub ``sandbox._AGENT_DENIED_ENV_KEYS``
# (SLACK_BOT_TOKEN/APP/USER, KIROCREW_OWNER_ID). config/loader_config.py seeds those
# into os.environ specifically so TRUSTED children — the gateway, its pooled
# MCP backends, and cron — inherit them (a pooled slack-mcp needs its Slack
# token). The sandbox strips those keys from the LLM *agent* subprocess via
# wrap_argv(); MCP backends sit on the trusted side of that boundary in both
# per-session and pooled topologies, so scrubbing them here would break those
# servers without closing any privilege gap.
_SENSITIVE_ENV_PREFIXES: tuple[str, ...] = (
    "AWS_ACCESS",
    *_SANDBOX_SENSITIVE_ENV_PREFIXES,
)

#: gatewayd's env key for the one directory every backend it spawns runs in
#: (:attr:`GatewaySpec.backend_work_dir`). In the daemon's env, not argv, like the
#: target map; read by ``daemon.launch._backend_work_dir``.
BACKEND_WORK_DIR_ENV = "KIROCREW_MCP_BACKEND_WORK_DIR"


def is_credential_env_key(key: str) -> bool:
    """Return ``True`` if ``key`` matches :data:`_SENSITIVE_ENV_PREFIXES`.

    The single matching rule behind :func:`_scrub_sensitive_env`, exposed so the
    declared-env forwarding path can refuse to re-introduce a credential key
    that the daemon scrub deliberately removed. Note this list is BROADER than
    ``hashing.ENV_SCRUB_PREFIXES`` (it also covers ``AWS_ACCESS``,
    ``SSH_AUTH_SOCK``, ``GNUPGHOME``, ``GIT_ASKPASS``), so forwarding must
    honour both.

    The match folds case: Windows env names are case-insensitive, so a child
    reads ``ssh_auth_sock`` as ``SSH_AUTH_SOCK``.
    """
    upper = key.upper()
    return any(upper.startswith(prefix) for prefix in _SENSITIVE_ENV_PREFIXES)


def _scrub_sensitive_env(env: dict[str, str]) -> dict[str, str]:
    """Return a copy of ``env`` with ``_SENSITIVE_ENV_PREFIXES`` keys removed.

    Called before spawning the gateway daemon so MCP backends the daemon
    spawns do NOT inherit credential env vars. File-level sensitive paths
    (``~/.aws``, ``~/.ssh`` ...) are still reachable — those are protected
    per-session by the kiro-cli sandbox's bind-mounts and the hook layer's
    ``is_sensitive_path()`` check; the gateway daemon does not defeat
    either of those. See ``security.md``.
    """
    return {k: v for k, v in env.items() if not is_credential_env_key(k)}


@dataclass(frozen=True)
class GatewaySpec:
    """Immutable launch parameters for the gateway daemon."""

    socket_path: Path
    idle_timeout_secs: int = 300
    max_backends: int = 64  # keep in sync w/ McpGatewayConfig.max_backends (cover N agents x S servers)
    mcp_target_env: dict[str, str] = None  # type: ignore[assignment]
    prewarm_count: int = 0  # keep in sync w/ McpGatewayConfig.prewarm_count; 0 = disabled
    # McpGatewayConfig.keep_alive_servers; empty = every backend idles out.
    keep_alive_servers: tuple[str, ...] = ()
    # Admission (keep in sync w/ McpGatewayConfig.spawn_concurrency_* etc.).
    spawn_concurrency_initial: int = 4
    spawn_concurrency_min: int = 1
    spawn_concurrency_max: int = 8
    spawn_queue_wait_secs: int = 600
    initialize_timeout_secs: int = 10
    # Host budget ceilings; 0 = derive from the resource_status sample taken at
    # spawn (procs, fds) or unbounded (rss_mb).
    host_budget_max_procs: int = 0
    host_budget_max_rss_mb: int = 0
    host_budget_max_fds: int = 0
    # The ``work_dir`` the rewrite wrote into every stub. Handed to gatewayd in
    # its env (``BACKEND_WORK_DIR_ENV``) so the daemon spawns backends in this
    # directory, never one a register frame names. Empty = the daemon resolves
    # the default work dir itself.
    backend_work_dir: str = ""

    def __post_init__(self) -> None:
        # dataclass(frozen) + mutable default → use object.__setattr__.
        if self.mcp_target_env is None:
            object.__setattr__(self, "mcp_target_env", {})


class GatewayManager:
    """Supervise a single gateway daemon subprocess."""

    #: Class-level default so the attribute is TOTAL regardless of construction
    #: path. Call sites and tests build this object via ``__new__``, bypassing
    #: ``__init__``, and an instance-only attribute would raise AttributeError on
    #: every such path the moment the adoption gate reads it.
    _stand_downs_issued: int = 0
    #: Monotonic stamp of the last adopted-daemon drift re-check. Same
    #: class-level-default reasoning as ``_stand_downs_issued`` above: the
    #: watchdog reads it on paths that build this object via ``__new__``.
    _last_drift_check: float = 0.0
    #: Whether the spent-stand-down-budget settle has been announced. The
    #: watchdog re-enters ``_repair_or_adopt`` on every drift re-check for as
    #: long as a refusing incumbent holds the socket, and the settle verdict
    #: never changes once the budget is spent — so it is logged at ERROR once
    #: and at DEBUG thereafter. Class-level default for the same ``__new__``
    #: reasoning as above.
    _cap_settle_logged: bool = False
    #: The port this gateway's listener bound, once the gateway has told this
    #: manager (:meth:`set_owner_port`); ``None`` before that. The daemon binds
    #: pooled control-plane backends to it, so it comes only from the gateway's
    #: own record of its bind, never from an environment read before the bind.
    #: Class-level default for the same ``__new__`` reasoning as above.
    _owner_port: Optional[int] = None
    #: Whether the current run of failed announces was already logged at WARNING.
    _owner_port_warned: bool = False
    #: Whether adopting an unowned daemon was already logged at WARNING.
    _unowned_adoption_warned: bool = False
    #: Whether a socket path too long to bind was already logged at WARNING.
    _socket_refusal_warned: bool = False
    _replay_task: Optional[asyncio.Task[None]] = None

    def __init__(self, spec: GatewaySpec) -> None:
        self._spec = spec
        self._process: asyncio.subprocess.Process | None = None
        self._watchdog: asyncio.Task[None] | None = None
        self._stopping = False
        self._adopted = False
        self._stand_downs_issued = 0
        self._last_drift_check = 0.0
        self._cap_settle_logged = False
        self._owner_port = None
        self._owner_port_warned = False
        self._unowned_adoption_warned = False
        self._lifecycle_lock = asyncio.Lock()
        # Detached fire-and-forget telemetry tasks (saturation-signal emits).
        # Held only so the event loop keeps a strong reference until each
        # finishes; each removes itself on done. Never awaited by any caller.
        self._telemetry_tasks: set[asyncio.Task[None]] = set()

    @property
    def socket_path(self) -> Path:
        return self._spec.socket_path

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def start(self) -> bool:
        """Spawn the daemon and wait for its socket to appear.

        Returns ``True`` on success, ``False`` on any failure. Never raises —
        callers treat a ``False`` return as "fall back to per-session MCP".
        """
        async with self._lifecycle_lock:
            started = await self._start_locked()
        if started and self._owner_port is not None:
            # Spawned or adopted, the daemon now serving may not hold this
            # gateway's port: an adopted one holds its previous owner's, and the
            # boot spawn holds none. A miss is retried by the watchdog.
            await self._send_owner_port()
        return started

    def set_owner_port(self, port: int) -> bool:
        """Record the port this gateway's listener bound, without sending it.

        For a manager created after the bind (a broker restart), before
        :meth:`start`: the spawn passes it on argv and the start announces it.
        Returns False, and keeps the previous value, for anything but an ``int``
        in 1..65535.
        """
        if type(port) is not int or not 0 < port < 65536:
            logger.warning("mcp-gateway: ignoring an owner port that is not a port: %r", port)
            return False
        self._owner_port = port
        return True

    @property
    def owner_port(self) -> Optional[int]:
        """The stored port (:meth:`set_owner_port`), or ``None`` before the bind."""
        return self._owner_port

    async def announce_owner_port(self, port: int) -> bool:
        """Record this gateway's bound port and send it to the daemon.

        The daemon binds pooled Kiro Crew control-plane backends to this port and
        holds any that it cannot bind until the port arrives. Returns whether the
        daemon acknowledged it. A miss never fails anything: it is logged, and the
        watchdog sends the stored port again on its next liveness reconcile, as it
        does after every respawn and adoption.
        """
        if not self.set_owner_port(port):
            return False
        return await self._send_owner_port()

    async def _send_owner_port(self) -> bool:
        """Send the stored port on its own connection; True iff the daemon took it."""
        port = self._owner_port
        if port is None:
            return False
        reply = await self._control_roundtrip(
            {
                "type": "owner-port",
                "port": port,
                "shared_crew_off": shared_crew_off(),
                "ceiling_bundled": ceiling_bundled(),
            }
        )
        if reply is not None and reply.get("type") == "owner-port-set" and reply.get("port") == port:
            self._owner_port_warned = False
            logger.info("mcp-gateway: the daemon on %s has owner port %d", self._spec.socket_path, port)
            return True
        # WARNING once per run of misses: the watchdog retries every liveness
        # interval, and a daemon that keeps refusing must not flood the log.
        log = logger.debug if self._owner_port_warned else logger.warning
        self._owner_port_warned = True
        log(
            "mcp-gateway: the daemon on %s did not take owner port %d (%s); an owned "
            "daemon holds pooled Kiro Crew backends for the port, while an unowned "
            "daemon, or one whose host reports no peer pid, binds them from its "
            "environment; the watchdog sends it again to an owned daemon that waits "
            "for it. To fix a daemon that keeps refusing, stop it; this gateway then "
            "starts its own, which takes the port",
            self._spec.socket_path,
            port,
            (reply or {}).get("reason") or (reply or {}).get("type") or "no answer",
        )
        return False

    async def _reconcile_owner_port(self, pong: dict) -> None:
        """Send the stored port again when the daemon that answered lacks it.

        Read off the liveness pong the watchdog fetches anyway. A pong with no
        ``owner_port`` key is from a daemon that predates the announce, which
        cannot take it. An unowned daemon, and an owned one whose pong shows
        ``owner_port`` 0 with ``owner_port_unverifiable``, bind from their
        environment and refuse every announce. Nothing is sent to any of them:
        a send every liveness interval would only add a refused frame and a
        ``denied`` audit row each time. A pong without
        ``owner_port_unverifiable`` is from an older daemon and is reconciled.
        """
        if self._owner_port is None or "owner_port" not in pong or self._unowned(pong):
            return
        if pong.get("owner_port") == 0 and pong.get("owner_port_unverifiable") is True:
            return
        if (
            pong.get("owner_port") != self._owner_port
            or ("shared_roots" in pong and pong.get("shared_roots") is not shared_crew_off())
            or ("tab_tenancy" in pong and pong.get("tab_tenancy") is ceiling_bundled())
        ):
            # A respawned daemon starts with Shared Crew read as on and with
            # no tab calls of its own.
            await self._send_owner_port()

    _reconcile_http_grants = _regrant.reconcile_http_grants
    _replay_bindings_when_ready = _regrant.replay_bindings_when_ready

    @staticmethod
    def _unowned(pong: Optional[dict]) -> bool:
        """True for a pong from a daemon started without ``--owner-pid``.

        Only a daemon that knows the ``owner-port`` frame (its pong has the
        ``owner_port`` key) counts: it refuses every announce and binds pooled
        Kiro Crew control-plane backends from its own environment.
        """
        if not pong or "owner_port" not in pong:
            return False
        owner = pong.get("owner_pid")
        return type(owner) is int and owner == 0

    def _warn_if_unowned(self, pong: Optional[dict]) -> None:
        """Say once, at WARNING, that the adopted daemon takes no port from this gateway."""
        if self._unowned_adoption_warned or not self._unowned(pong):
            return
        self._unowned_adoption_warned = True
        logger.warning(
            "mcp-gateway: the adopted daemon on %s (pid %s) was started without "
            "--owner-pid, so it refuses this gateway's port and binds pooled Kiro "
            "Crew control-plane servers from its own environment, which can name "
            "another gateway's port. To fix it, stop the hand-started daemon; this "
            "gateway then starts its own",
            self._spec.socket_path,
            (pong or {}).get("pid", "?"),
        )

    async def _start_locked(self) -> bool:
        """Inner start implementation, called under ``_lifecycle_lock``."""
        if self.is_running:
            return True
        # An already-adopted manager already has a live watchdog supervising
        # the incumbent (see the adoption path below). A second start() must
        # not re-enter it and overwrite self._watchdog — that would orphan the
        # first watchdog task (it keeps running but shutdown() can no longer
        # cancel it). is_running is False here because an adopted manager holds
        # no _process, so this explicit guard is required.
        if self._adopted:
            return True
        # Also refused before the adoption ping, whose connect would warn on the same limit.
        if self._socket_path_refused():
            return False

        # Singleton adoption: if a healthy daemon already owns the socket
        # (a sibling manager in this process won the spawn race, or a
        # survivor from a prior gateway), adopt it instead of spawning a
        # competitor. gatewayd's flock guard already makes a duplicate spawn
        # a clean no-op, but adopting skips the wasted spawn/exit churn.
        #
        # Bounded election, because the socket can change hands once under a
        # single start: a stale incumbent yields, and a DIFFERENT daemon (a
        # second gateway instance on the same machine) can win the freed lock
        # before our own spawn does. Round two assesses that daemon the same way
        # round one assessed the first, and the cap is what stops two instances
        # trading the socket indefinitely.
        if not runtime_fabric_on():  # on, ``_regrant`` waits for it where a pong is compared
            await warm_code_fingerprint()  # off-loop once, before _code_drift reads it
        for _attempt in range(_ELECTION_ROUNDS):
            incumbent = await _regrant.incumbent(self)
            if incumbent is not None:
                if self._owned_by_a_live_other(incumbent):
                    # Another gateway process still owns this daemon. Two
                    # gateways on one data home is not a supported layout,
                    # and adopting the daemon would tear it out from under
                    # its owner -- or, on a managed-service restart racing
                    # the old process's exit, adopt a daemon whose owner
                    # sweeper is about to take it down mid-traffic. Neither
                    # is ours to serve from. Refuse the broker; stubs fall
                    # back to per-session exec, which keeps every tool
                    # working, and the next start meets a free socket once
                    # the owner and its daemon have gone.
                    logger.error(
                        "mcp-gateway: the daemon on %s is owned by another LIVE gateway "
                        "(pid %s) — not adopting it. Two gateways on one data home is "
                        "unsupported; if this is a restart, the previous gateway has not "
                        "finished exiting. Starting without a shared broker.",
                        self._spec.socket_path,
                        incumbent.get("owner_pid"),
                    )
                    return False
                # Adoption skips _spawn_once, which is the ONLY place
                # spec.mcp_target_env is applied. Check the incumbent actually
                # covers what this spec would have given it, and say so if not.
                missing = self._adoption_drift(incumbent)
                stale_code = self._code_drift(incumbent)
                orphaned = self._orphaned(incumbent)
                if not missing and not stale_code and not orphaned:
                    return self._adopt_incumbent(incumbent)
                verdict = await self._repair_or_adopt(missing, stale_code, orphaned)
                if verdict == _ADOPT:
                    return self._adopt_incumbent(incumbent)
                if verdict == _ABORT:
                    # A draining incumbent: no longer adoptable (it has closed
                    # its accept loop) and not yet replaceable (it still holds
                    # the lock). Reporting ready here would be worse than the
                    # drift -- it would hand sessions a daemon that accepts
                    # nothing. Fail the start; the socket frees itself moments
                    # later and the next start converges.
                    return False
                # _SPAWN: the incumbent released the socket. Fall through.

            spawned = await _regrant.spawn_and_confirm(self)
            if spawned is None:
                return False
            if (
                not self._adoption_drift(spawned)
                and not self._code_drift(spawned)
                and not self._owned_by_a_live_other(spawned)
                and not self._orphaned(spawned)
            ):
                if self.is_running:
                    self._watchdog = asyncio.create_task(
                        self._run_watchdog(), name="mcp-gateway-watchdog"
                    )
                    logger.info(
                        "mcp-gateway: started pid=%s socket=%s",
                        self._process.pid if self._process else "?",
                        self._spec.socket_path,
                    )
                    return True
                # Our spawn lost the lock, but whoever holds it covers what we
                # need. Adopt rather than fight: a fit daemon is fit regardless
                # of who started it, and leaving _adopted False here would send
                # the watchdog spawning doomed competitors.
                return self._adopt_incumbent(spawned)
            # A foreign daemon holds the socket and cannot serve our stems. Drop
            # our exited handle and let the next round assess it as an incumbent.
            logger.warning(
                "mcp-gateway: our spawn on %s lost the election to a daemon that "
                "cannot serve this gateway (target stems or code revision) — "
                "re-electing",
                self._spec.socket_path,
            )
            self._process = None
        logger.error(
            "mcp-gateway: could not put a daemon covering the configured target "
            "stems on %s within %d election rounds; gateway unavailable",
            self._spec.socket_path, _ELECTION_ROUNDS,
        )
        return False

    def _adopt_incumbent(self, pong: Optional[dict] = None) -> bool:
        """Adopt the daemon on the socket and supervise it. Always ``True``.

        *pong* is the adopted daemon's ping reply, read only for the warning
        that an unowned daemon binds pooled control-plane servers from its own
        environment.
        """
        self._adopted = True
        self._process = None
        # The caller just assessed coverage, so start the watchdog's
        # re-check clock here: the first re-check lands one full interval
        # from now rather than immediately repeating that assessment.
        self._last_drift_check = time.monotonic()
        logger.info(
            "mcp-gateway: a healthy daemon already owns %s — adopting "
            "(no spawn)", self._spec.socket_path,
        )
        self._warn_if_unowned(pong)
        # Supervise even when adopting: the adopted daemon may be a
        # prior-gateway survivor with no other watchdog in this process.
        # The watchdog's adopted branch re-checks liveness by ping and
        # re-elects (spawns a replacement) if the adopted daemon dies.
        self._watchdog = asyncio.create_task(
            self._run_watchdog(), name="mcp-gateway-watchdog"
        )
        return True

    def _owned_by_a_live_other(self, pong: dict) -> bool:
        """True when the pong names an owner that is alive and is not this process.

        The supervisor an in-app restart through a supervising launcher leaves
        behind counts as this process: a live ancestor whose image is not a
        Python interpreter (``platform_compat.is_exec_supervisor_of_this_process``).
        A live gateway ancestor still runs Python and stays a rival.

        ``owner_pid`` 0 or absent means an operator-run or pre-owner daemon: no
        one else's, so adoptable on the other gates. A dead owner is an orphan
        (its sweeper will take it down shortly) and is adoptable on the other
        gates too -- adopting it costs nothing and bridges the gap until it
        exits and the watchdog spawns ours.
        """
        owner = pong.get("owner_pid")
        if isinstance(owner, bool) or not isinstance(owner, int) or owner <= 0:
            return False
        if owner == os.getpid():
            return False
        if platform_compat.is_exec_supervisor_of_this_process(owner):
            # The supervisor an in-app restart through a supervising launcher
            # left behind: this gateway's own previous image, now running the
            # launcher. The code and orphan gates still apply to its daemon.
            return False
        return platform_compat.pid_exists(owner)

    def _orphaned(self, pong: dict) -> bool:
        """True when the pong names an owner that has exited.

        Such a daemon is already scheduled to leave: its owner-liveness sweeper
        ends it within two probes of noticing. Adopting it would hand every
        session a broker that exits under them mid-call, so it is treated as
        DRAINING -- asked to stand down now (it confirms its owner is gone before
        agreeing) and replaced by a daemon this process owns. No owner recorded
        (0 or absent) is not an orphan: nothing is scheduled to end it.
        """
        owner = pong.get("owner_pid")
        if isinstance(owner, bool) or not isinstance(owner, int) or owner <= 0:
            return False
        if owner == os.getpid():
            return False
        return not platform_compat.pid_exists(owner)

    def _code_drift(self, pong: dict) -> bool:
        """True when the incumbent runs different code than this process.

        The pong carries the daemon's ``code_fingerprint``. A daemon that omits it (a
        pre-fingerprint build) is stale by construction: it predates this code, so it is treated as
        drifted rather than as unverifiable. A daemon resolving every stem can still be running a
        checkout two days old, and the target check cannot see that -- this is the check that can.
        So is a daemon started with the other Runtime Fabric value (a pong without it reads off).
        """
        theirs = pong.get("fingerprint")
        if not isinstance(theirs, str) or theirs != code_fingerprint():
            return True
        # Same code, but folding launch approvals against another gateway PATH
        # part (a package installer moved PATH across an in-place restart): its
        # checks would refuse every launch this gateway approves.
        ours, launch = pinned_gateway_spec_path(), opt2_pycache.launch_drifted(pong)
        other_part = ours is not None and pong.get("gateway_path") != ours
        return launch or other_part or (pong.get("runtime_fabric") is True) != runtime_fabric_on()

    async def _repair_or_adopt(
        self, missing: list[str], stale_code: bool = False, orphaned: bool = False
    ) -> str:
        """Try to replace a stale incumbent; decide what the caller does next.

        Returns :data:`_SPAWN` (it yielded, put our own daemon there),
        :data:`_ADOPT` (it will not yield -- keep it, degraded, and say so) or
        :data:`_ABORT` (it accepted but is still draining, so it is neither
        adoptable nor replaceable right now).

        The ``_ADOPT`` branch is the deliberate fail-open and it preserves main's
        prior behaviour exactly: an incumbent that refuses is still SERVING, so
        adopting keeps every server it can resolve working, and the stubs for the
        stems it cannot resolve degrade to per-session exec rather than dying.
        Refusing to adopt would instead leave the socket held by a daemon nobody
        supervises and no working broker at all.
        """
        grounds: list[str] = []
        if missing:
            grounds.append(f"cannot resolve {', '.join(missing)}")
        if stale_code:
            grounds.append("runs different code than this gateway")
        if orphaned:
            grounds.append("belongs to a gateway that has exited and is about to stop itself")
        if self._stand_downs_issued >= _MAX_STAND_DOWN_REQUESTS:
            # Oscillation guard. Reached only when this process has already asked
            # _MAX_STAND_DOWN_REQUESTS times: either another live gateway
            # instance keeps re-winning the socket with a different target map,
            # or the incumbent predates the stand-down grounds this code sends
            # (a survivor from a replaced install) and will never honour one.
            # Settle instead of trading the socket forever.
            #
            # Settling is a DECISION, so it is announced once. The watchdog's
            # drift re-check lands here every _DRIFT_RECHECK_INTERVAL_SECS for
            # as long as the incumbent holds the socket, and re-logging the
            # same settled verdict at ERROR turned one upgrade skew into a
            # permanent ~288-line/day log storm in the field. Repeats go to
            # DEBUG; _adoption_drift's own WARNING still names any newly
            # missing stems each re-check, so new degradation stays visible.
            log = logger.debug if self._cap_settle_logged else logger.error
            self._cap_settle_logged = True
            log(
                "mcp-gateway: incumbent on %s still %s, but this gateway has "
                "already issued %d stand-downs — adopting it instead of "
                "contending further. %s",
                self._spec.socket_path,
                " and ".join(grounds),
                self._stand_downs_issued,
                "Another gateway instance is likely sharing this socket path "
                "with a different stub set; these servers' stubs stay on "
                "per-session exec."
                if missing
                else "Run `kirocrew restart` to replace it.",
            )
            return _ADOPT
        logger.warning(
            "mcp-gateway: incumbent on %s %s — asking it to stand down so a daemon "
            "matching this gateway can bind",
            self._spec.socket_path, " and ".join(grounds),
        )
        outcome = await self._request_stand_down(
            missing, stale_code=stale_code, orphaned=orphaned
        )
        if outcome == _RELEASED:
            logger.info(
                "mcp-gateway: stale incumbent stood down and released %s — "
                "spawning a daemon for the current target map",
                self._spec.socket_path,
            )
            return _SPAWN
        if outcome == _DRAINING:
            logger.error(
                "mcp-gateway: incumbent on %s accepted the stand-down but had not "
                "released the socket within %.0fs. It is draining and no longer "
                "accepting, so it is NOT adopted — adopting a daemon that cannot "
                "accept would make every server unreachable instead of only the "
                "drifted ones. Starting without a shared broker; sessions fall "
                "back to per-session MCP and the next start finds it free.",
                self._spec.socket_path, _SHUTDOWN_GRACE_SECS + copy_scope_stops_secs(),
            )
            return _ABORT
        if stale_code:
            # Fail-open like the drift case (a refusing daemon is still serving),
            # but say plainly what it costs: every control frame this gateway
            # exchanges with that daemon's pooled backends may be one revision
            # out of step.
            logger.error(
                "mcp-gateway: adopting a daemon on %s that runs DIFFERENT CODE than "
                "this gateway and refused to stand down. Pooled MCP backends may "
                "speak a stale protocol (session directives, app calls); run "
                "`kirocrew restart` to replace it.",
                self._spec.socket_path,
            )
        return await _regrant.adopt_or_restart(self)

    async def _spawn_and_confirm(self) -> Optional[dict]:
        """Spawn a daemon and return the ``pong`` of whoever ends up serving.

        ``None`` means the start failed outright (spawn raised, shutdown
        intervened, the endpoint never appeared, or nothing answered) and the
        process handle is already cleaned up.

        A returned pong is NOT proof the daemon is ours: gatewayd's flock guard
        makes a duplicate spawn exit rc=0 without binding, so on a contended
        socket the answer can come from a foreign daemon. The caller decides by
        coverage, which is why this returns the frame rather than a bool.
        """
        # Clear any stale socket from a prior crash.
        #
        # These two setup steps touch the filesystem, so they can raise (a full
        # disk, a vanished parent dir, a permission change on the socket dir)
        # -- and they sit OUTSIDE the try that guards _spawn_once below. Guard
        # them here, at the producer, rather than at a caller: both call sites
        # (_start_locked and the watchdog's _reconcile_adopted) already treat a
        # None return as "the start failed outright", which is this method's
        # documented contract, and only a guard here makes start()'s own
        # "Never raises" contract true. An escape from this method reaches
        # `await manager.start()` in the gateway bootstrap and, from the
        # watchdog, terminates the supervisor task outright.
        try:
            await self._clear_stale_socket()
        # Owner-only containing directory: the socketsec model calls this the
        # primary access boundary (a 0600 socket alone is insufficient on a
        # shared host), and on Windows it is where the singleton lock file and
        # the out-of-band reap list live since the pipe itself has no entry.
        # Off the event loop: prepare_dir does blocking filesystem work
        # (directory creation plus the owner-only DACL on Windows), and this runs
        # inside the live gateway's loop (dashboard toggle -> _init_mcp_gateway
        # -> start()), so calling it inline stalls chat turns and the liveness
        # heartbeat. Mirrors the log-file hunk below, which offloads the same
        # helper.
            await asyncio.to_thread(transport.prepare_dir, self._spec.socket_path)
        except Exception:
            logger.exception(
                "mcp-gateway: could not prepare %s for a daemon — "
                "starting without a shared broker",
                self._spec.socket_path,
            )
            return None

        try:
            await self._spawn_once()
        except daemon_endpoint.SocketPathRefused:
            return None
        except Exception:
            logger.exception("mcp-gateway: initial spawn failed")
            return None

        # Re-check after spawn: shutdown() may have been called while we were awaiting
        # _spawn_once(). If so, terminate the freshly-spawned daemon to avoid orphaning it.
        if self._stopping:
            logger.info("mcp-gateway: stopping flag set after spawn — aborting start")
            await self._terminate_process(grace_secs=_SHUTDOWN_GRACE_SECS + copy_scope_stops_secs())
            return None

        waited = _SOCKET_READY_TIMEOUT_SECS
        ok = await self._wait_for_socket(self._spec.socket_path, waited)
        if not ok and self.is_running and not self._stopping:
            logger.info(
                "mcp-gateway daemon is still starting after %.1fs; waiting up to %.1fs",
                waited,
                _SOCKET_READY_SLOW_START_SECS,
            )
            ok = await self._wait_for_socket(
                self._spec.socket_path, _SOCKET_READY_SLOW_START_SECS - waited
            )
            waited = _SOCKET_READY_SLOW_START_SECS
        if not ok:
            logger.warning(
                "mcp-gateway socket did not appear within %.1fs; gateway unreachable",
                waited,
            )
            await self._terminate_process(grace_secs=_SHUTDOWN_GRACE_SECS + copy_scope_stops_secs())
            return None

        # One ping/pong round-trip confirms the daemon's accept loop is
        # live before we hand control back to the caller. Without this the
        # socket appearing only proves bind() succeeded; the handler task
        # might still be wiring up when the first stub connects.
        #
        # Escalated, because the miss path TERMINATES the daemon this call just
        # spawned. A cold start on a loaded host does its own work before it can
        # answer -- fingerprint warming, prewarm, socket setup -- so the fast
        # bound can time out against a daemon that is coming up correctly, and
        # killing it reports the start as failed and drops every stub to
        # per-session exec, a process pile-up.
        pong = await self._ping_with_escalation()
        if pong is None:
            logger.warning("mcp-gateway ping failed — treating start as failure")
            await self._terminate_process(grace_secs=_SHUTDOWN_GRACE_SECS + copy_scope_stops_secs())
            return None
        return pong

    async def shutdown(self) -> None:
        """Stop the watchdog and terminate the daemon."""
        # Set BEFORE contending for the lock, not inside the locked section. A
        # start() that met a stale incumbent can hold this lock for the whole
        # stand-down wait (another process's drain budget), and _stopping is the
        # only way to tell it to give up; setting it after acquiring the lock
        # would mean shutdown waits out that drain before it can even say so.
        # Safe to hoist: the flag is monotonic (only ever set on the way down)
        # and every path that reads it already treats it as "abort".
        self._stopping = True
        async with self._lifecycle_lock:
            await self._shutdown_locked()

    async def _shutdown_locked(self) -> None:
        """Inner shutdown implementation, called under ``_lifecycle_lock``."""
        self._stopping = True
        if self._replay_task is not None:
            self._replay_task.cancel()
        if self._watchdog is not None:
            self._watchdog.cancel()
            try:
                await self._watchdog
            except (asyncio.CancelledError, Exception):
                pass
            self._watchdog = None
        # Ownership discipline: an adopted manager owns no daemon (_process is None) and no socket.
        # It MUST NOT terminate a process it didn't spawn or unlink a socket a live foreign daemon
        # (a sibling manager in this process, or a prior-gateway survivor) owns.
        # _clear_stale_socket() is a connect-probe-then-unlink; in the documented false-stale window
        # it would steal a live incumbent's socket — re-introducing the exact socket-theft class the
        # flock guard eliminates. Only the owning (spawning) manager tears down.
        if self._adopted:
            return
        await self._terminate_process(grace_secs=_SHUTDOWN_GRACE_SECS + copy_scope_stops_secs())
        await self._clear_stale_socket()

    def _socket_path_refused(self) -> bool:
        """Whether gatewayd cannot bind the socket path; WARNING the first time, DEBUG after."""
        refusal = daemon_endpoint.socket_path_refusal(self._spec.socket_path)
        if refusal is not None:
            log = logger.debug if self._socket_refusal_warned else logger.warning
            self._socket_refusal_warned = True
            log("mcp-gateway: %s", refusal)
        return refusal is not None

    async def _spawn_once(self) -> None:
        """Low-level spawn — sets ``self._process``. Raises on failure."""
        if self._socket_path_refused():  # here, so that no spawn path can bypass it
            raise daemon_endpoint.SocketPathRefused(self._spec.socket_path)
        # Scrub credential env vars — the gateway daemon and every MCP
        # backend it forks would otherwise inherit AWS secrets, SSH agent
        # sockets, etc.  See ``_scrub_sensitive_env`` docstring for why the
        # sandbox's per-session env scrub is not enough on its own here.
        # ``agent.env`` goes over the inherited env first, as the agent launch lays
        # it over a kiro-cli child's env, so a shared backend sees the operator's
        # variables a per-chat server would. The scrub still drops credential names.
        # shortcut: read at spawn only, so a changed agent.env reaches shared
        # backends at the next daemon start; upgrade if it must apply live.
        from kiro_crew.mcp_gateway.rewriter_env import _configured_agent_env

        agent_env = await asyncio.to_thread(_configured_agent_env)
        base_env = _scrub_sensitive_env({**os.environ, **agent_env})
        env = {**base_env, **self._spec.mcp_target_env}
        # The backend cwd is this spec's, never one inherited from this process.
        env.pop(BACKEND_WORK_DIR_ENV, None)
        if self._spec.backend_work_dir:
            env[BACKEND_WORK_DIR_ENV] = self._spec.backend_work_dir
        # The PATH part this gateway appends to declared spec PATHs, so the
        # daemon folds it out of launch approvals as the rewriter does
        # (``hashing.gateway_path``). Computed before PATH is rewritten below.
        env[GATEWAY_PATH_ENV] = await asyncio.to_thread(gateway_path)
        hand_registered_path_dirs(env)  # gatewayd composes no platform of its own
        # Repair the Kerberos ccache pointer for pooled MCP backends so a
        # long-lived background daemon's forked children inherit a usable
        # ticket for any credential-gated MCP server. Off the loop: it stats
        # the ccache candidates and may read the krb5 config files.
        await asyncio.to_thread(resolve_krb5_ccname, env)
        # A background daemon can inherit a minimal PATH (e.g. launched from
        # Electron or under systemd-user), so extend it with the well-known MCP
        # launcher dirs. This MUST be ``mcp_runtime_path``: operator-contributed
        # MCP dirs lead (an explicitly named dir outranks a built-in guess),
        # followed by ``augmented_path`` as one block in the exact order the
        # kiro-cli spawn path uses, so wrappers that exec another BARE tool name
        # resolve it. ``mcp_search_path`` is not correct here because this is an
        # inherited daemon PATH, not a spec-authored PATH; treating it as the
        # latter would move system entries ahead of managed launcher dirs.
        #
        # Off the loop, like the other blocking calls in this method (it offloads even a
        # single chmod): on a cold cache ``mcp_runtime_path`` calls ``augmented_path``, which
        # globs every version-manager root for Node bin dirs (``_node_all_bin_dirs``, whose
        # own docstring calls repeating that glob a GIL-contention risk). Measured 5ms
        # warm-cache against 35 such dirs, but no ceiling on a slow or remote home.
        kept = env.get("PATH", "")
        env["PATH"] = fit_child_path(await asyncio.to_thread(mcp_runtime_path, kept), kept)
        # The agent socket this gateway was started with, for the shared backends
        # the operator named in ssh_auth_sock_consent.json: added after the scrub,
        # under a name the scrub matches, and only with a grant, so without one the
        # daemon env is unchanged. Not argv: any local process can read a command
        # line, only the owner an environment.
        backend_agent_socket = await asyncio.to_thread(self._backend_agent_socket)
        if backend_agent_socket:
            env[agent_socket.DAEMON_ENV] = backend_agent_socket
        own_start = await asyncio.to_thread(platform_compat.get_process_start_id, os.getpid())
        # ``-P``: the daemon inherits our cwd (home, under the service unit); -m puts it on sys.path.
        argv = platform_compat.isolated_python_argv(
            "-P", "-m", _GATEWAYD_MODULE,
            "--socket", str(self._spec.socket_path),
            # The daemon's one owner: it exits once we are gone, and our start token
            # (read above, off the loop) keeps a recycled pid from passing as us.
            "--owner-pid", str(os.getpid()),
            *(("--owner-start", own_start) if own_start else ()),
            "--idle-timeout-secs", str(self._spec.idle_timeout_secs),
            "--max-backends", str(self._spec.max_backends),
        )
        # A spawn after the listener bound (a watchdog respawn, a broker restart)
        # starts with the port, so no stub waits for an announce. Absent before
        # the bind, which keeps the boot command line unchanged.
        if self._owner_port is not None:
            argv += ["--owner-port", str(self._owner_port)]
        # Only pass --prewarm-count when enabled so the daemon command line
        # stays unchanged (and tests stay byte-identical) in the default case.
        if self._spec.prewarm_count > 0:
            argv += ["--prewarm-count", str(self._spec.prewarm_count)]
        # Same rule: nothing on the command line unless the operator named one.
        for name in self._spec.keep_alive_servers:
            argv += ["--keep-alive-server", name]
        # Admission: the spawn gate's fixed capacity and bounds, the queue wait
        # and initialize budgets, and the host-budget ceilings. Ceilings left at
        # 0 are derived in the daemon from ``--host-memory-mb``, which is
        # read HERE: the gateway process already carries the memory and cgroup
        # probes for its own sub-agent cap, and the daemon must not import them.
        argv += [
            "--spawn-concurrency", str(self._spec.spawn_concurrency_initial),
            "--spawn-concurrency-min", str(self._spec.spawn_concurrency_min),
            "--spawn-concurrency-max", str(self._spec.spawn_concurrency_max),
            "--spawn-queue-wait-secs", str(self._spec.spawn_queue_wait_secs),
            "--initialize-timeout-secs", str(self._spec.initialize_timeout_secs),
            "--host-budget-max-procs", str(self._spec.host_budget_max_procs),
            "--host-budget-max-rss-mb", str(self._spec.host_budget_max_rss_mb),
            "--host-budget-max-fds", str(self._spec.host_budget_max_fds),
            "--host-memory-mb", str(await asyncio.to_thread(self._host_memory_mb)),
        ]
        # Credential-rotation drain (seam-routed): the daemon is a separately
        # spawned process that never boots the platform, so the already-booted
        # gateway process resolves the watch paths here and threads each as a
        # repeatable argv flag. The public Default returns [] — no flag, and
        # the daemon command line stays byte-identical to today. Fail-closed
        # via safe_context_call: PlatformCompositionError propagates, any
        # other adapter failure degrades to no watcher.
        for cred_path in self._credential_watch_paths():
            argv += ["--credential-watch-path", str(cred_path)]
        http_argv, http_fds = _regrant.spawn_args(str(self._spec.socket_path))
        argv, stdin = _regrant.launch(argv, http_argv, env)  # the MCP front's held socket
        # Capture gatewayd stdout/stderr to the canonical KiroCrew log path.
        # This file persists across restarts so operators can diagnose
        # startup failures and stub rejections without attaching a debugger.
        log_path = self._gatewayd_log_path()
        mkdirs_owner_only(log_path.parent)
        with contextlib.suppress(OSError):
            log_path.parent.chmod(0o700)
        # Nothing else rotates this file and every spawn appends to it, so bound
        # it here: past the cap it moves to ``.1`` and this spawn starts fresh.
        await asyncio.to_thread(rotate_jsonl_at, log_path, _GATEWAYD_LOG_MAX_BYTES)
        # 0600 from creation: it holds every pooled backend's stdout/stderr (tokens, API keys).
        # Windows: an append-only handle. Opened off the loop in one hop: a cancel drops a file.

        def _open_log() -> BinaryIO:
            from kiro_crew.owner_only_files import open_append_only

            log = open_append_only(log_path, "ab", buffering=0)
            if log is None:
                fd = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                log = os.fdopen(fd, "ab", buffering=0)
            return log

        log_fh = await asyncio.to_thread(_open_log)
        try:
            # os.fchmod is a silent no-op on Windows, where mode bits carry no
            # access meaning -- the real carrier is the DACL. restrict_to_owner
            # is the fail-loud owner-only variant and is called by attribute so
            # the hermetic-test stub in conftest can intercept it. It does
            # blocking filesystem work, so it runs off the event loop.
            try:
                await asyncio.to_thread(platform_compat.restrict_to_owner, log_path)
            except OSError as exc:
                logger.warning("could not restrict gatewayd log %s: %s", log_path, exc)
            self._process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=stdin,
                stdout=log_fh,
                stderr=log_fh,
                env=env,
                start_new_session=True,
                # Windows ignores start_new_session: a new group keeps console Ctrl+C off gatewayd.
                creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
                pass_fds=http_fds,
            )
            _regrant.note_spawned(str(self._spec.socket_path), self._process)
        finally:
            # Subprocess inherits its own copy of the fd, so closing our parent handle is correct on
            # both success and failure paths. try/finally guards the spawn-raises case (ENOENT,
            # EACCES, MemoryError) that would otherwise leak ``log_fh`` until GC — a real risk under
            # a watchdog respawn storm.
            log_fh.close()
        # A freshly spawned daemon holds no agent bindings (they live only in its memory). Replay
        # them once it is serving, so a stub that reconnects before its session's next turn still
        # resolves its declaring agent and its private backend reads the right declared env. Covers
        # every respawn path, not only an owner-port announce the daemon that already has the port
        # on its argv never triggers.
        self._schedule_binding_replay()

    def _schedule_binding_replay(self) -> None:
        """Replay this gateway's session claims and agent bindings to its daemon, in the background.

        Fire-and-forget, best-effort like the owner-port announce. A foreign daemon refuses the
        bindings (we are not its owner): a stray replay is a no-op. A replay still retrying is
        cancelled first, so shutdown reaches the only one.
        """
        self._replay_task and self._replay_task.cancel()
        task = self._replay_task = asyncio.ensure_future(self._replay_bindings_when_ready())
        self._telemetry_tasks.add(task)
        task.add_done_callback(self._telemetry_tasks.discard)

    @staticmethod
    def _host_memory_mb() -> float:
        """MiB this gateway may use, or ``-1.0`` when it cannot be read (the daemon
        then uses its floors): the total half of ``session_transfer_intake._gateway_memory``,
        host RAM clamped to its cgroup's limit, the one figure import admission reads.

        Total, not available: a free-memory sample moved the derived process
        ceiling on every broker start and put it lowest when the host was busy.
        Blocking; callers offload it. Never raises.
        """
        try:
            from kiro_crew.dashboard.session_transfer_intake import _gateway_memory

            total_bytes = _gateway_memory()[0]
        except Exception:
            logger.debug("memory read for the daemon's host budget failed", exc_info=True)
            return -1.0
        return total_bytes / (1024.0 * 1024.0) if total_bytes else -1.0

    @staticmethod
    def _credential_watch_paths() -> list[Path]:
        """Resolve seam-supplied credential watch paths for the daemon argv.

        Reads ``current_context().identity.credential_watch_paths()`` through
        the fail-closed ``safe_context_call`` helper: a
        ``PlatformCompositionError`` (non-standalone host that failed to
        compose its companion) propagates; any other adapter failure —
        including a pre-method companion adapter missing the v1 addition —
        degrades to ``[]`` (no watcher). The public
        ``DefaultIdentityProvider`` returns ``[]``, so the standalone daemon
        command line is unchanged.
        """
        from kiro_crew.platform import current_context, safe_context_call

        return safe_context_call(
            lambda: list(current_context().identity.credential_watch_paths()),
            fallback=[],
            log_message="identity.credential_watch_paths failed; no watcher",
        )

    @staticmethod
    def _backend_agent_socket() -> Optional[str]:
        """The boot-time agent socket to offer named shared backends, or ``None``.

        ``None`` on Windows, when the gateway recorded no socket at boot, when the
        operator named no backend, and when the grant cannot be read: each leaves
        the daemon env unchanged. BLOCKING (reads the consent leaf).
        """
        if platform_compat.IS_WINDOWS:
            return None
        from kiro_crew import ssh_auth_sock_consent

        try:
            granted = ssh_auth_sock_consent.mcp_gateway_backends_granted()
        except Exception:
            logger.debug("ssh-agent backend grant unreadable; offering no socket", exc_info=True)
            return None
        if not granted:
            return None
        socket_path = agent_socket.boot_agent_socket()
        if not socket_path:
            logger.warning(
                "mcp-gateway: ssh_auth_sock_consent.json names %s, but this gateway was "
                "started without a usable SSH_AUTH_SOCK, so no backend receives one",
                ", ".join(sorted(granted)),
            )
            return None
        return socket_path

    @staticmethod
    def _gatewayd_log_path() -> Path:
        """Return the path gatewayd stdout/stderr get redirected to."""
        home = os.environ.get("KIROCREW_HOME")
        base = Path(home).expanduser() if home else config_dir()
        return base / "logs" / "mcp-gatewayd.stdout"

    async def ping(self) -> bool:
        """Public liveness probe: ``True`` iff the daemon replies pong."""
        return await self._ping_once()

    def _required_target_stems(self) -> set[str]:
        """Target-env stems the CURRENT config wants this daemon to serve.

        Derived from the spec's own ``mcp_target_env`` -- the mapping the
        rewriter just computed for the live ``stub_servers`` set -- so it needs
        no second config read and cannot disagree with what a spawn would apply.
        Stems, not server names: see ``gatewayd.resolvable_target_stems``.
        """
        stems: set[str] = set()
        for key in self._spec.mcp_target_env:
            for prefix in ("KIROCREW_MCP_TARGET_", "MC_MCP_TARGET_"):
                if key.startswith(prefix):
                    stem = key[len(prefix):].split("__", 1)[0]
                    if stem:
                        stems.add(stem)
                    break
        return stems

    def _adoption_drift(self, pong: dict) -> list[str]:
        """Warn when an incumbent daemon's target map does not cover this spec.

        Returns the sorted target stems the incumbent CANNOT resolve (empty when
        it covers everything), so the caller can both report the cost and name
        those stems in a stand-down request. Reporting is not refusing, and
        that split is deliberate: this method only MEASURES the drift, and the
        caller decides. Refusing adoption on its own would not help -- gatewayd's
        flock guard makes a competing spawn a clean no-op while the stale daemon
        keeps the socket, so a bare refusal trades a warning for an outage. The
        repair therefore goes through ``_repair_or_adopt``, which asks the
        incumbent to RELEASE the socket first (``_request_stand_down``); only
        then is a competing spawn able to bind.

        Two things still make the un-repaired case safe, and both matter because
        an incumbent may refuse: the gatewayd side answers an unknown target at
        the ensure_backend pre-flight with ``fallback: true``, so a stub degrades
        to a per-session exec instead of dying, and this method's warning makes
        the cost of that degradation visible, since it is real -- pooling and the
        strict session key are lost for every server the incumbent cannot serve.

        The drift is otherwise invisible and self-perpetuating: the target map is
        baked into the daemon's process env at ``_spawn_once`` and a frozen
        ``GatewaySpec`` is never re-applied to a survivor, so a daemon that
        predates a ``stub_servers`` change serves a stale map for as long as it
        holds the socket -- observed in the field as a 25-day-old daemon that
        silently removed ``kirocrew-core``'s entire tool surface from every
        session.
        """
        required = self._required_target_stems()
        if not required:
            return []
        reported = pong.get("targets")
        if not isinstance(reported, list):
            # A daemon too old to report coverage. Unverifiable, not proven bad
            # -- but it is exactly the pre-upgrade survivor class that carries a
            # stale map, so say so instead of assuming coverage. Treated as
            # drifted on EVERY required stem, which makes it a stand-down
            # candidate: such a daemon does not understand the frame either, so
            # it answers by closing the connection and the caller falls through
            # to adopting it with this warning already on the record.
            logger.warning(
                "mcp-gateway: incumbent daemon on %s does not report its target "
                "map (pre-upgrade daemon), so its coverage of %d configured "
                "stub target(s) cannot be verified. If a stubbed server's tools "
                "are missing from sessions, this daemon is the first thing to "
                "replace.",
                self._spec.socket_path, len(required),
            )
            return sorted(required)
        missing = sorted(required - {s for s in reported if isinstance(s, str)})
        if not missing:
            return []
        logger.warning(
            "mcp-gateway: incumbent daemon on %s is STALE -- its target map is "
            "missing %s. Its env was baked when it spawned and an adopted daemon "
            "never re-applies a new one, so these servers' stubs would degrade to "
            "per-session exec: their tools keep working, but pooling and the "
            "strict session key are LOST.",
            self._spec.socket_path, ", ".join(missing),
        )
        return missing

    async def _request_stand_down(
        self, need: list[str], *, stale_code: bool = False, orphaned: bool = False
    ) -> str:
        """Ask a stale incumbent to yield the socket.

        Returns :data:`_RELEASED` (accepted and the lock is free),
        :data:`_DRAINING` (accepted but not finished within the budget) or
        :data:`_REFUSED` (did not accept, or never answered). The caller MUST
        keep ``_DRAINING`` distinct from ``_REFUSED``: a daemon that accepted has
        already closed its accept loop, so it is no longer adoptable, whereas one
        that refused is still serving and is.

        Voluntary by design: :meth:`_clear_stale_socket` can unlink a LIVE
        incumbent's socket in its false-stale window, so the incumbent drains
        and removes its own endpoint. ``need`` lets a daemon that resolves every
        stem refuse (see ``gatewayd._apply_stand_down``).

        Waits for the singleton LOCK to free, not the endpoint to vanish: a
        draining daemon drops the endpoint first and the lock last (on Windows
        for its whole drain). A replacement spawned in that gap loses the lock,
        exits rc=0, and the start fails with no watchdog to retry.

        Bounded by the daemon's published shutdown budget; abandoned once
        ``_stopping`` is set.
        """
        self._stand_downs_issued += 1
        frame: dict[str, Any] = {"type": "stand-down", "need": sorted(need)}
        if stale_code:
            # Names OUR code so the daemon can confirm the mismatch itself; a
            # daemon on the same fingerprint refuses, which is correct.
            frame["caller_fingerprint"] = code_fingerprint()
            # The part this gateway folds approvals against, so a daemon on the
            # same code but another part yields too (``_code_drift``).
            pinned = pinned_gateway_spec_path()
            if pinned is not None:
                frame["caller_gateway_path"] = pinned
        if runtime_fabric_on():  # on every frame; absent reads off, so off it is main's frame
            frame["caller_runtime_fabric"] = True
        if orphaned:
            # A claim, not an instruction: the daemon re-checks its own owner
            # before honouring it, so a caller cannot end a daemon whose
            # gateway is alive by asserting otherwise.
            frame["orphaned"] = True
        reply = await self._control_roundtrip(frame)
        if reply is None or reply.get("type") != "standing-down":
            logger.warning(
                "mcp-gateway: stand-down request on %s was not accepted (%s)",
                self._spec.socket_path,
                (reply or {}).get("reason") or "no answer",
            )
            return _REFUSED
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _SHUTDOWN_GRACE_SECS + copy_scope_stops_secs()
        while loop.time() < deadline:
            if self._stopping:
                logger.info(
                    "mcp-gateway: abandoning the stand-down wait on %s — shutting down",
                    self._spec.socket_path,
                )
                return _DRAINING
            if await asyncio.to_thread(transport.singleton_lock_free, self._spec.socket_path):
                return _RELEASED
            await asyncio.sleep(_SOCKET_POLL_INTERVAL_SECS)
        if await asyncio.to_thread(transport.singleton_lock_free, self._spec.socket_path):
            return _RELEASED
        return _DRAINING

    async def _control_roundtrip(self, frame: dict[str, Any]) -> Optional[dict]:
        """Send one control frame on a fresh connection and return the reply.

        ``None`` on any transport, timeout, decode or non-object reply. Bounded
        by ``_PING_TIMEOUT_SECS`` at connect / drain / read, which is what keeps
        a wedged daemon from stalling gateway startup.
        """
        try:
            reader, writer = await asyncio.wait_for(
                transport.connect(self._spec.socket_path, limit=READ_BUFFER_LIMIT_BYTES),
                timeout=_PING_TIMEOUT_SECS,
            )
        except (asyncio.TimeoutError, OSError) as exc:
            logger.warning(
                "mcp-gateway %s connect failed: %s", frame.get("type", "control"), exc
            )
            return None
        try:
            writer.write(json.dumps(frame).encode("utf-8") + b"\n")
            await asyncio.wait_for(writer.drain(), timeout=_PING_TIMEOUT_SECS)
            line = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=_PING_TIMEOUT_SECS)
            msg = json.loads(line.decode("utf-8"))
            return msg if isinstance(msg, dict) else None
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError,
                asyncio.LimitOverrunError, UnicodeDecodeError, json.JSONDecodeError,
                OSError):
            return None
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                # The exchange is over; a close error changes nothing.
                pass

    async def _ping_payload(self, *, timeout: Optional[float] = None) -> Optional[dict]:
        """The daemon's ``pong`` payload, or ``None`` if it did not answer one.

        Split out of :meth:`_ping_once` so the adoption gate can read the
        coverage report the reply carries without changing the boolean contract
        the five other call sites rely on. ``timeout`` overrides the default
        round-trip deadline for the escalated liveness probe, which must outlast
        a loaded event loop to collect the load evidence at all.
        """
        msg = await self._ping_raw(timeout=timeout)
        return msg if isinstance(msg, dict) and msg.get("type") == "pong" else None

    async def _ping_once(self) -> bool:
        """Return ``True`` iff the daemon replies ``{"type":"pong"}`` within
        ``_PING_TIMEOUT_SECS``. Any transport or parse error → ``False``.

        A wider deadline belongs to the decisions that would DISPLACE a running
        daemon, which reach it through :meth:`_ping_with_escalation`.
        """
        return (await self._ping_payload()) is not None

    async def _ping_raw(self, *, timeout: Optional[float] = None) -> Optional[dict]:
        """One ping round-trip; the decoded reply, or ``None`` on any failure.

        An explicit ``timeout`` bounds the WHOLE round-trip; without one, each
        step keeps its own ``_PING_TIMEOUT_SECS``, which is what the fast-bound
        call sites have always had.

        Both halves of that are load-bearing, and the reason is arithmetic
        rather than tidiness. The escalated bound has to reach every step: the
        connect is what blocks against a saturated accept backlog, so a probe
        that widened only the connect would collect no more late pongs than the
        fast one. But it must not give each step its own 20s, because on the
        adopted path this probe's duration IS the outage window -- nothing is
        listening on that address until a replacement lands, so every attached
        stub is unable to serve a call for as long as the probe runs. Per step
        the escalated probe alone reaches 3 x 20s, and with the fast probe's own
        3 x 2s ahead of it the worst case is 66s on top of the up-to-30s notice
        latency. Shared, the pair is bounded at 26s. The outage is what the
        number buys down; the probe should not be the largest term in it.

        The fast path is deliberately NOT collapsed onto one 2s budget:
        a loaded daemon needing 1.5s to accept and 1.5s to answer passes today
        and would start reading as dead, which is the misverdict this module is
        being fixed to stop producing.
        """
        loop = asyncio.get_running_loop()

        if timeout is None:

            def _left() -> float:
                return _PING_TIMEOUT_SECS

        else:
            deadline = loop.time() + timeout

            def _left() -> float:
                # Never zero or negative: wait_for(0) raises immediately, which
                # would report a spent budget as a transport failure. Never
                # above the caller's bound either: ``deadline - now`` is a
                # rounded float and can land a hair over ``timeout`` on the
                # first step.
                return min(timeout, max(0.001, deadline - loop.time()))

        try:
            reader, writer = await asyncio.wait_for(
                transport.connect(
                    self._spec.socket_path,
                    limit=READ_BUFFER_LIMIT_BYTES,
                ),
                timeout=_left(),
            )
        except FileNotFoundError:
            # No socket (or named pipe) at the address: no daemon is running.
            # That is the expected answer on every cold start, so it is a
            # probe result, not a fault. A socket that exists but refuses or
            # times out stays at WARNING below.
            logger.debug("mcp-gateway ping: no daemon socket at %s", self._spec.socket_path)
            return None
        except (asyncio.TimeoutError, OSError) as exc:
            logger.warning("mcp-gateway ping connect failed: %s", exc)
            return None
        try:
            writer.write(b'{"type":"ping"}\n')
            try:
                await asyncio.wait_for(writer.drain(), timeout=_left())
            except (asyncio.TimeoutError, ConnectionError):
                return None
            try:
                line = await asyncio.wait_for(
                    reader.readuntil(b"\n"), timeout=_left(),
                )
            except (asyncio.TimeoutError, asyncio.IncompleteReadError,
                    asyncio.LimitOverrunError):
                return None
            try:
                msg = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return None
            return msg if isinstance(msg, dict) else None
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                # The exchange is over; a close error changes nothing.
                pass

    async def set_spawn_capacity(self, capacity: int) -> Optional[int]:
        """Move the daemon's spawn-gate capacity (adaptive controller actuator).

        Returns the capacity the daemon actually applied (it clamps to its own
        ``[floor, ceiling]``), or ``None`` when the daemon did not answer or
        rejected the frame -- the caller keeps the value pending and retries
        on its next tick rather than assuming it took effect.
        """
        reply = await self._control_roundtrip(
            {"type": "set-spawn-capacity", "capacity": int(capacity)}
        )
        if not reply or reply.get("type") != "spawn-capacity":
            return None
        applied = reply.get("capacity")
        return int(applied) if isinstance(applied, int) and not isinstance(applied, bool) else None

    async def stats(self, *, include_fallbacks: bool = True, include_backends: bool = True) -> dict:
        """Return the daemon's pool snapshot, or ``{}`` on any error.

        With *include_fallbacks* false the request asks the daemon to leave the
        stub-fallback counts out of the reply, so it skips reading and parsing
        the whole stub fallback log. With *include_backends* false it also leaves
        out the per-backend snapshot, so the daemon skips the /proc RSS walk. The
        adaptive controller samples this frame every few seconds and reads only
        ``admission``, so it passes both false; callers that want the counts or
        the backend rows leave the defaults true.
        """
        try:
            reader, writer = await asyncio.wait_for(
                transport.connect(
                    self._spec.socket_path,
                    limit=READ_BUFFER_LIMIT_BYTES,
                ),
                timeout=_PING_TIMEOUT_SECS,
            )
        except (asyncio.TimeoutError, OSError) as exc:
            logger.warning("mcp-gateway stats connect failed: %s", exc)
            return {}
        try:
            req: dict[str, object] = {"type": "stats"}
            if not include_fallbacks:
                req["fallbacks"] = False
            if not include_backends:
                req["backends"] = False
            writer.write(json.dumps(req, separators=(",", ":")).encode("utf-8") + b"\n")
            await asyncio.wait_for(writer.drain(), timeout=_PING_TIMEOUT_SECS)
            line = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=_PING_TIMEOUT_SECS)
            msg = json.loads(line.decode("utf-8"))
            return msg if isinstance(msg, dict) and msg.get("type") == "stats" else {}
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError,
                asyncio.LimitOverrunError, UnicodeDecodeError, json.JSONDecodeError):
            return {}
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                # The exchange is over; a close error changes nothing.
                pass

    async def _reconcile_adopted(self, pong: dict) -> bool:
        """Re-assess an adopted daemon's target coverage and repair a drift.

        Returns ``True`` when this call CHANGED who serves the socket (or who
        this manager thinks serves it), so the watchdog should re-enter its loop
        immediately instead of sleeping; ``False`` means nothing moved and the
        caller should sleep out its normal liveness interval.

        This closes the one gap the start-time repair cannot reach. A target map
        is baked into a daemon's process env at ``_spawn_once`` and a frozen
        ``GatewaySpec`` is never re-applied, so coverage is only ever assessed at
        a transition: adoption, or a pre-respawn gate. An adopted daemon that
        keeps answering ping sits in neither -- it is supervised purely for
        liveness -- so a survivor that goes stale AFTER adoption (the gateway
        restarts with a new ``stub_servers`` set while the daemon lives on) stays
        stale for as long as it holds the socket. That is the 25-day-old daemon
        from the field, and the reason the repair had to wait for a full gateway
        start to fire.

        Rechecking costs nothing extra on the wire: the liveness ping's own reply
        already carries the coverage report, so this reads a frame the watchdog
        was fetching anyway.
        """
        now = time.monotonic()
        # Zero means "never checked".  Treating it as a real monotonic stamp
        # suppresses every first check on a host with less uptime than the
        # interval (notably freshly provisioned macOS CI runners).
        if (
            self._last_drift_check > 0.0
            and now - self._last_drift_check < _DRIFT_RECHECK_INTERVAL_SECS
        ):
            return False
        self._last_drift_check = now
        missing = self._adoption_drift(pong)
        stale_code = self._code_drift(pong)
        orphaned = self._orphaned(pong)
        if not missing and not stale_code and not orphaned:
            return False
        verdict = await self._repair_or_adopt(missing, stale_code, orphaned)
        if verdict != _SPAWN:
            # _ADOPT: it will not yield (or this manager has spent its
            # stand-down budget) and the cost is already on the record via
            # _adoption_drift/_repair_or_adopt. _ABORT: it accepted but is still
            # draining, so right now it is neither adoptable nor replaceable --
            # the next cycle either finds the socket free (the ping fails and
            # the death path spawns a replacement) or finds a new daemon to
            # assess. Either way, keep supervising and do not spin.
            return False
        # It released the socket. Take it the same way a start would, so the
        # flock still arbitrates if a sibling gateway races us for the freed
        # lock. Drop adoption first: _spawn_and_confirm sets _process, and
        # leaving _adopted True alongside it would put the watchdog in both
        # branches at once.
        self._adopted = False
        # A setup failure inside _spawn_and_confirm surfaces as None (it guards
        # its own filesystem steps), so it lands in the restore branch below
        # rather than escaping and killing this watchdog task.
        spawned = await self._spawn_and_confirm()
        if spawned is None or not self.is_running:
            # Either nothing serves the socket now, or our spawn lost the freed
            # lock to another gateway instance. This manager holds no usable
            # process either way, so go back to adopted and let the next
            # iteration assess whoever answers -- re-checking it is bounded by
            # _MAX_STAND_DOWN_REQUESTS, so a foreign daemon that also drifted
            # cannot make this trade sockets forever. Deliberately NOT via
            # _adopt_incumbent(), which starts a second watchdog task.
            self._adopted = True
            self._process = None
            self._last_drift_check = time.monotonic()
            return True
        logger.info(
            "mcp-gateway: replaced a drifted adopted daemon on %s -- pid=%s now "
            "serves the current target map",
            self._spec.socket_path,
            self._process.pid if self._process else "?",
        )
        return True

    @staticmethod
    def _next_respawn_backoff(current: float) -> float:
        """The delay after ``current`` on the L4 schedule: doubled, capped, jittered.

        Reads the module floor/cap at call time (tests pin the floor to 0) and
        applies the ladder's equal jitter so two supervisors that lost their
        daemons together do not respawn in lock-step. Never below the floor and
        never above ``_RESPAWN_BACKOFF_MAX_SECS`` -- the value the stub's
        reconnect budget is derived from.
        """
        floor = _RESPAWN_BACKOFF_START_SECS
        cap = _RESPAWN_BACKOFF_MAX_SECS
        raw = min(max(current, floor) * 2, cap)
        if raw <= 0:
            return 0.0
        # Equal jitter over the doubled value (see recovery.policy): the low half
        # is guaranteed, the high half is drawn. The exponent is expressed as
        # "double what we slept last time" because the loop holds the delay, not
        # an attempt count.
        jittered = raw / 2.0 + random.random() * (raw / 2.0)
        return float(min(cap, max(floor, jittered)))

    async def _run_watchdog(self) -> None:
        """Supervise the daemon: respawn on exit or on liveness failure.

        Watches TWO signals so it also catches the silent-zombie mode
        (accept loop dead, Python process still alive), which watching
        ``proc.wait()`` alone would miss: (1) process exit, and
        (2) a periodic ping round-trip. Whichever fires first wins,
        after which we respawn with exponential backoff.
        """
        backoff = _RESPAWN_BACKOFF_START_SECS
        while not self._stopping:
            proc = self._process
            if proc is None:
                if self._adopted:
                    # Supervise an adopted daemon by ping (no process handle).
                    # When it dies, drop adoption and re-elect; the flock
                    # arbitrates a racing sibling. The pong also re-checks
                    # drift, since an adopted daemon never re-applies a spec.
                    # Act on ONE escalated miss, not the owned path's
                    # three-cycle grace: a gone adopted daemon leaves nothing
                    # listening, so the verdict's latency IS the outage (26s
                    # worst case vs 138s). A daemon answering either probe is
                    # alive and never displaced.
                    pong = await self._ping_with_escalation(observe=True)
                    if pong is not None:
                        await self._reconcile_owner_port(pong)
                        await self._reconcile_http_grants(pong)
                        if await self._reconcile_adopted(pong):
                            continue
                        await asyncio.sleep(_LIVENESS_PING_INTERVAL_SECS)
                        continue
                    logger.warning(
                        "mcp-gateway: adopted daemon on %s did not answer "
                        "within %.0fs — re-electing (spawning a replacement)",
                        self._spec.socket_path,
                        _LIVENESS_ESCALATED_TIMEOUT_SECS,
                    )
                    self._adopted = False
                    try:
                        await self._clear_stale_socket()
                        await self._spawn_once()
                    except daemon_endpoint.SocketPathRefused:
                        return
                    except Exception:
                        logger.exception(
                            "mcp-gateway: re-spawn after adopted-daemon "
                            "death failed — will retry"
                        )
                        # Restore adoption so the next iteration re-enters the
                        # adopted branch, re-pings (the daemon is still gone),
                        # and retries the spawn — otherwise _process stays None
                        # with _adopted False and the loop idles forever with
                        # no retry. Escalate backoff (mirroring the main
                        # proc-exit path) so a persistent spawn failure does not
                        # hot-loop at the floor interval.
                        self._adopted = True
                        await asyncio.sleep(backoff)
                        backoff = self._next_respawn_backoff(backoff)
                    else:
                        # Spawned — reset backoff; the next iteration enters the
                        # wait-race to supervise the fresh process.
                        backoff = _RESPAWN_BACKOFF_START_SECS
                    continue
                # proc is None and we are NOT adopting: we are the owner but
                # our last _spawn_once() raised (e.g. a transient fork()/open()
                # error) and left _process None. Retry the spawn here — without
                # this retry a single spawn failure would leave the watchdog
                # idling forever with no daemon and no retry (permanent wedge).
                try:
                    await self._clear_stale_socket()
                    await self._spawn_once()
                except daemon_endpoint.SocketPathRefused:
                    return
                except Exception:
                    logger.exception(
                        "mcp-gateway: owner respawn failed — will retry"
                    )
                    # Escalate backoff (mirroring the main proc-exit path) so a
                    # persistent spawn failure does not hot-loop at the floor.
                    await asyncio.sleep(backoff)
                    backoff = self._next_respawn_backoff(backoff)
                    continue
                # Spawned — reset backoff; next iteration enters the wait-race.
                backoff = _RESPAWN_BACKOFF_START_SECS
                continue

            wait_task = asyncio.ensure_future(proc.wait())
            ping_task = asyncio.ensure_future(self._liveness_probe_loop())

            exit_reason = "unknown"
            rc: Any = None
            try:
                done, _pending = await asyncio.wait(
                    {wait_task, ping_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if wait_task in done:
                    rc = wait_task.result()
                    exit_reason = f"daemon exited rc={rc}"
                elif ping_task in done:
                    # Liveness probe decided the daemon is a zombie.
                    exit_reason = ping_task.result() or "liveness probe failed"
                    # Kill the zombie so respawn gets a clean PID, with the usual SIGTERM→
                    # SIGKILL grace: it won't respond to SIGTERM, but SIGKILL always lands.
                    logger.warning(
                        "mcp-gateway: %s — killing zombie pid=%s",
                        exit_reason, proc.pid,
                    )
                    grace = _regrant.zombie_grace_secs(proc.pid, _SHUTDOWN_GRACE_SECS + copy_scope_stops_secs())
                    await self._terminate_process(grace_secs=grace)
                    rc = proc.returncode
            except asyncio.CancelledError:
                for t in (wait_task, ping_task):
                    t.cancel()
                raise
            except Exception:
                logger.exception("mcp-gateway: watchdog race failed")
                exit_reason = "watchdog race exception"
                rc = -1
            finally:
                for t in (wait_task, ping_task):
                    if not t.done():
                        t.cancel()
                        with contextlib.suppress(
                            asyncio.CancelledError, Exception
                        ):
                            await t

            # Clear the handle once we've consumed the exit so a failed
            # respawn below doesn't cause the next iteration to re-wait on
            # the same dead process, re-log the same rc, and double backoff
            # spuriously.
            self._process = None
            if self._stopping:
                return
            logger.warning(
                "mcp-gateway: %s — respawning in %.1fs", exit_reason, backoff,
            )
            await asyncio.sleep(backoff)
            backoff = self._next_respawn_backoff(backoff)
            if self._stopping:
                return
            # Before respawning, check whether another daemon already owns
            # the socket healthily — a sibling manager may have won the race,
            # or gatewayd's flock guard rejected our last spawn (it exited
            # rc=0 without binding). If so, adopt the incumbent and stand the
            # watchdog down instead of respawn-looping doomed competitors.
            #
            # Same repair gate as the startup path: the incumbent this loop meets
            # is reached by exactly the same reasoning, so a respawn must not
            # silently accept a target map startup would have tried to replace.
            #
            # No SEPARATE post-respawn coverage check is needed here, unlike in
            # _start_locked. A respawn that loses the flock exits rc=0, the
            # wait-race below observes that exit, and control returns to THIS
            # gate — so a stale daemon that won the socket is re-assessed within
            # one backoff cycle rather than accepted permanently. _start_locked
            # needed its own check because it returns to the caller instead of
            # looping back to a gate.
            incumbent = await _regrant.incumbent(self)
            if incumbent is not None and self._owned_by_a_live_other(incumbent):
                # Same rule as start: another live gateway's daemon is not ours
                # to adopt or replace. Back off and look again; the owner's exit
                # takes the daemon with it and frees the socket.
                logger.error(
                    "mcp-gateway: the daemon on %s is owned by another LIVE gateway "
                    "(pid %s) — waiting rather than adopting it",
                    self._spec.socket_path,
                    incumbent.get("owner_pid"),
                )
                await asyncio.sleep(backoff)
                backoff = self._next_respawn_backoff(backoff)
                continue
            if incumbent is not None:
                missing = self._adoption_drift(incumbent)
                stale_code = self._code_drift(incumbent)
                orphaned = self._orphaned(incumbent)
                verdict = (
                    _ADOPT
                    if not missing and not stale_code and not orphaned
                    else await self._repair_or_adopt(missing, stale_code, orphaned)
                )
                if verdict == _ABORT:
                    # Draining incumbent: neither adoptable nor replaceable yet.
                    # Back off and re-assess rather than spawning into a held lock.
                    await asyncio.sleep(backoff)
                    backoff = self._next_respawn_backoff(backoff)
                    continue
                if verdict == _ADOPT:
                    self._adopted = True
                    # Coverage was just assessed above, so start the
                    # drift re-check clock here as _adopt_incumbent
                    # does. Without it this manager's _last_drift_check
                    # stays 0.0 and the adopted branch re-assesses on
                    # its very first iteration, spending a stand-down
                    # from the cap for no new information.
                    self._last_drift_check = time.monotonic()
                    logger.info(
                        "mcp-gateway: socket %s already served by another daemon "
                        "— adopting; watchdog will supervise it via ping",
                        self._spec.socket_path,
                    )
                    self._warn_if_unowned(incumbent)
                    # continue (NOT return): re-enter the loop so the adopted
                    # branch (proc is None and self._adopted) supervises the
                    # incumbent by ping and re-elects if it later dies. Returning
                    # here would terminate the watchdog and leave the adopted
                    # daemon unsupervised.
                    continue
            try:
                await self._clear_stale_socket()
                await self._spawn_once()
            except daemon_endpoint.SocketPathRefused:
                return
            except Exception:
                logger.exception("mcp-gateway: respawn failed — will retry")
                continue
            # One L4 rebuild. The ladder counts it and, on a SECOND respawn
            # inside its cooldown, escalates to L5 -- which is a notification,
            # never an automatic gateway restart; this loop keeps supervising.
            default_ladder().record_restart(L4_GATEWAYD)
            default_ladder().observe_failure(
                L4_GATEWAYD, "gatewayd", reason=exit_reason, retry_after_secs=None
            )
            # Reset backoff after a successful respawn that stays alive
            # for at least 30s.
            await asyncio.sleep(30.0)
            if self._process is not None and self._process.returncode is None:
                backoff = _RESPAWN_BACKOFF_START_SECS
                default_ladder().observe_success(L4_GATEWAYD, "gatewayd")

    async def _liveness_probe_loop(self) -> str:
        """Ping the daemon every ``_LIVENESS_PING_INTERVAL_SECS``.

        Returns a human-readable reason string as soon as
        ``_LIVENESS_MAX_CONSECUTIVE_FAILURES`` consecutive cycles miss BOTH
        probes: each cycle is the fast ping and then, only if it missed, one
        escalated probe (see :meth:`_ping_with_escalation`), and a daemon that
        answers either one is alive. Never returns normally — either the
        coroutine is cancelled by the outer watchdog race (daemon exited
        first) or it returns a failure reason.
        """
        consecutive_failures = 0
        while True:
            if dead := await _regrant.wait_between_pings(self, _LIVENESS_PING_INTERVAL_SECS):
                return dead
            if self._stopping:
                # Outer loop will notice _stopping and exit; yield a
                # benign reason that gets ignored on stop.
                return "stopping"
            # One probe pair per cycle: the fast ping, then -- only if it missed
            # -- one escalated one. A miss is NOT yet evidence of death, because
            # the fast bound measures how loaded the daemon is and ``_ping_raw``
            # gives up at it, so a healthy daemon serving 100+ connections looks
            # identical to a dead one. Killing the wrong one costs every attached
            # session its tools.
            pong = await self._ping_with_escalation(observe=True)
            if pong is not None:
                consecutive_failures = 0
                # A daemon this watchdog respawned took the port on argv; one
                # that missed an announce gets it again here.
                await self._reconcile_owner_port(pong)
                await self._reconcile_http_grants(pong)
                continue
            consecutive_failures += 1
            logger.warning(
                "mcp-gateway: liveness ping failed (%d/%d consecutive): "
                "no reply within %.0fs",
                consecutive_failures, _LIVENESS_MAX_CONSECUTIVE_FAILURES,
                _LIVENESS_ESCALATED_TIMEOUT_SECS,
            )
            if consecutive_failures >= _LIVENESS_MAX_CONSECUTIVE_FAILURES:
                return (
                    f"zombie detected: {consecutive_failures} consecutive "
                    f"ping failures over "
                    f"{int(consecutive_failures * _LIVENESS_PING_INTERVAL_SECS)}s"
                    f" (no reply within {_LIVENESS_ESCALATED_TIMEOUT_SECS:.0f}s)"
                )

    async def _ping_with_escalation(self, *, observe: bool = False) -> Optional[dict]:
        """The daemon's pong, allowing for a loaded event loop.

        The fast probe's 2s bound measures load, not liveness, and
        :meth:`_ping_raw` gives up at that bound — so a daemon serving 100+
        connections can be entirely healthy and still look silent. One slow
        round-trip is what separates the two, and every decision that would
        DISPLACE a running daemon has to make it. ``None`` means no answer even
        with the escalated deadline.

        Not used by the one-shot assessment gates (start-up election, the
        post-respawn incumbent check) or by the public status probe. For the
        status probe that is deliberate: a UI poll is waiting on it. For the
        assessment gates it is only a scope boundary: their miss path goes
        through ``transport.remove_stale``, which leaves an endpoint that
        ``transport.probe_live`` reports live in place. See the daemon-lifecycle
        spec.

        ``observe=True`` (watchdog callers) emits a counter of escalated probes
        (``answered`` tells loaded-but-alive from dead) and the observed
        round-trip latency, so saturation is visible before it is an outage.
        The start-up caller passes False: a miss there is a daemon still coming
        up. The emit is fire-and-forget: on the adopted path this probe's
        duration IS the outage.
        """
        pong = await self._ping_payload()
        if pong is not None:
            return pong
        started = time.perf_counter()
        escalated = await self._ping_payload(timeout=_LIVENESS_ESCALATED_TIMEOUT_SECS)
        if not observe:
            # Start-up confirmation caller: a fast miss here is a daemon still
            # coming up, not a saturated one, so it is not the signal.
            return escalated
        # Read the clock the instant the probe returns, BEFORE any emit: the
        # counter/histogram calls do a lazy provider import and record
        # synchronously, and that cost must not land inside the measured span —
        # it would show up as daemon latency, worst on the sub-millisecond
        # round trip this series exists to keep honest.
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        answered = escalated is not None

        # Off the event loop AND fire-and-forget: the FIRST emit in this process
        # builds the metrics recorder synchronously (disk config load, deferred
        # SDK import, an install-id file dance — tens of ms). This runs on the
        # supervisor's own loop, and on the adopted path the probe's duration IS
        # the outage, so neither an inline emit nor an awaited thread hop may
        # extend the verdict. The emit is swallowed-error best-effort, so a
        # detached task that fails changes nothing the caller sees.
        def _emit_saturation_signal() -> None:
            emit_counter(LIVENESS_ESCALATED_PROBES, {"answered": answered})
            if answered:
                emit_histogram(
                    LIVENESS_ESCALATED_LATENCY_MS,
                    elapsed_ms,
                    {"process": "gatewayd"},
                    unit="ms",
                )

        task = asyncio.ensure_future(asyncio.to_thread(_emit_saturation_signal))
        self._telemetry_tasks.add(task)
        task.add_done_callback(self._telemetry_tasks.discard)
        return escalated

    async def _terminate_process(self, *, grace_secs: float) -> None:
        proc = self._process
        self._process = None
        if proc is None or proc.returncode is not None:
            return
        try:
            proc.send_signal(signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=grace_secs)
        except asyncio.TimeoutError:
            logger.warning("mcp-gateway: SIGTERM timeout, escalating to SIGKILL")
            try:
                proc.kill()
            except ProcessLookupError:
                return
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                logger.error("mcp-gateway: SIGKILL also timed out — pid=%s", proc.pid)
            # SIGKILL skips gatewayd's pool.shutdown_all(), so its pooled MCP
            # backends (each a session leader via start_new_session) reparent to
            # init and leak. Reap the pgids gatewayd persisted out-of-band.
            await self._reap_orphaned_backends("supervisor SIGKILLed a wedged gatewayd")
            return
        if platform_compat.IS_WINDOWS:
            # SIGTERM on Windows is TerminateProcess: gatewayd never ran its
            # drain, so its backends are as orphaned as after a SIGKILL.
            logger.info("mcp-gateway: reaping pooled backends of terminated pid=%s", proc.pid)
            await self._reap_orphaned_backends("TerminateProcess skips gatewayd's drain on Windows")

    async def _reap_orphaned_backends(self, reason: str) -> None:
        """Best-effort tree-kill of pooled backends left orphaned by a gatewayd
        that died without draining, read from the ``<socket>.backends`` record
        the daemon maintains. Only entries whose start id still matches the live
        process are signalled (:mod:`~kiro_crew.mcp_gateway.backend_record`)."""
        await backend_record.reap(
            backend_record.record_path(self._spec.socket_path),
            reason=reason,
        )

    async def _clear_stale_socket(self) -> None:
        await daemon_endpoint._clear_stale_socket(self._spec.socket_path)

    _wait_for_socket = staticmethod(daemon_endpoint._wait_for_socket)
