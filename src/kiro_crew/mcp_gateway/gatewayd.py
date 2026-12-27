"""Asyncio unix-socket server for the KiroCrew MCP gateway.

This module is the entry point for ``python -m
kiro_crew.mcp_gateway.gatewayd`` and for in-process use by
:class:`kiro_crew.mcp_gateway.manager.GatewayManager`.
The daemon wires the full bidirectional JSON-RPC pump on top of the
register skeleton:

* Register handshake (unchanged from M1) produces the :class:`PoolKey`.
* First non-register message triggers a lazy backend spawn through
  :meth:`BackendPool.get_or_create` — concurrent stubs with the same key
  share one backend, with spawn-dedup handled inside the pool.
* Stub→gateway pump reads line-delimited JSON-RPC and forwards through
  :meth:`Backend.forward_from_stub`, which handles id rewriting, caller-
  identity injection, and initialize caching.
* Gateway→stub pump drains the per-stub inbox queue populated by the
  backend's stdout task.
* Handshake phase has a timeout; the bridge phase is NOT timeout-wrapped
  (learned correction — a single timeout around the bridge silently kills
  healthy long-lived sessions).

Graceful shutdown: setting the ``stop_event`` stops accepts, drains
in-flight connection handlers up to ``_SHUTDOWN_DRAIN_SECS``, shuts the
pool down, and unlinks the socket before return. SIGTERM/SIGINT handlers
installed by the caller should just forward into ``stop_event.set()``.

This module is the daemon's executable, its only import path and its one patch
surface. The rules live in private owners under :mod:`kiro_crew.mcp_gateway.daemon`,
one per responsibility (``docs/system-specs/modules/mcp-gateway-daemon-lifecycle.md``
maps them), and every name an owner defines is re-exported below as the owner's own
object. Every public name ``gatewayd`` imported from the rest of the package before
the owners moved out still resolves on it; an owner reads the ones marked ``not a
seam`` from its own globals, so a patch of one here does not reach the owner. What
stays here is what repository guards read in this file by path or by source, and the
state it writes: :func:`run_gatewayd` (bootstrap, task wiring and shutdown, with the
lifecycle identity it publishes and the shutdown drain's write accounting),
:func:`_acquire_backend` (the spawn transaction), :func:`main` (the process's one
``asyncio.run``) and the ``_ensure_ssl_certs()`` call that must precede every
import. An owner reads each name a test patches here through
``daemon.facade`` at call time, so a patch of ``gatewayd.X`` reaches every caller.
"""

from __future__ import annotations

# System-trust injection is process-local and must run before imports below can
# create or cache an SSLContext. Environment-only CA settings are inherited
# from GatewayManager, but Security.framework-backed contexts are not. The
# inherited llama.cpp path is removed before any thread or child process exists
# because a concurrent environment snapshot can observe a removal between
# enumerating and reading the key.
from kiro_crew._llama_lib_path import drop_inherited_lib_path
from kiro_crew._ssl_compat import _ensure_ssl_certs

_ensure_ssl_certs()
drop_inherited_lib_path()

import asyncio
import contextlib
import functools
import logging
import os
import site  # noqa: F401 - tests patch user-site probing through gatewayd.site
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import kiro_crew  # noqa: F401 - tests read the package root through gatewayd.kiro_crew
from kiro_crew.code_fingerprint import code_fingerprint  # noqa: F401 - not a seam
from kiro_crew.code_fingerprint import warm_code_fingerprint
from kiro_crew.config.loader import (  # noqa: F401 - patched as gatewayd.KiroCrewConfig
    KiroCrewConfig,
)
from kiro_crew.config.loader import config_dir as _config_dir
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.env import (
    REGISTERED_PATH_DIRS_ENV,
    adopt_registered_path_dirs,
    mcp_search_path,
    spec_path_key,
)
from kiro_crew.executors import configure_default_executor  # noqa: F401 - not a seam
from kiro_crew.executors import subprocess_executor  # noqa: F401 - not a seam
from kiro_crew.executors import maintenance_executor

# A name imported from outside the daemon with ``noqa: F401`` is a patch seam: this
# module does not call it, an owner reads it through ``daemon.facade``. One marked
# ``not a seam`` only keeps a public import resolving here; an owner reads its own.
from kiro_crew.mcp_caller import CallerContext  # noqa: F401 - not a seam
from kiro_crew.mcp_caller import new_tenant_nonce  # noqa: F401 - not a seam
from kiro_crew.mcp_caller import _parent_pid as _ppid_fn  # noqa: F401
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway import backend_caller_scope as _scope_hooks
from kiro_crew.mcp_gateway import socketsec  # noqa: F401
from kiro_crew.mcp_gateway import tool_surface  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway import backend_record, credwatch, hazards, launch_approval, transport
from kiro_crew.mcp_gateway.admission import SpawnGateClosed  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.admission import SpawnGateTimeout  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.admission import (
    DEFAULT_CAPACITY,
    DEFAULT_CEILING,
    DEFAULT_FLOOR,
    OUTCOME_FAILURE,
    OUTCOME_NEUTRAL,
    SPAWN_PERMIT_INIT_WINDOW_SECS,
    Admission,
    OnQueued,
    Permit,
    QueueTag,
    SpawnGate,
)
from kiro_crew.mcp_gateway.apps import sweep_spool as apps_sweep_spool
from kiro_crew.mcp_gateway.backend import INTERNAL_STUB_PREFIXES  # noqa: F401
from kiro_crew.mcp_gateway.backend import BackendGone  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.backend import Backend, BackendSandboxRefused, spawn_backend
from kiro_crew.mcp_gateway.backend_tmp import sweep_all_backend_tmp  # noqa: F401
from kiro_crew.mcp_gateway.backend_wire import _compose_call_meta_provider
from kiro_crew.mcp_gateway.breaker import CircuitBreaker

# Every name an owner defines is bound here to the object the owner holds.
from kiro_crew.mcp_gateway.daemon import _FACADE
from kiro_crew.mcp_gateway.daemon.admission_protocol import (  # noqa: F401
    _CAPACITY_FAILURES,
    _CAPACITY_RETRY_AFTER_SECS,
    _LEGACY_SPAWN_WAIT_SECS,
    _MAX_PENDING_BYTES,
    _MAX_PENDING_FRAMES,
    _PRESSURE_ERRNOS,
    _QUEUE_REFUSAL_MARGIN_SECS,
    REJECT_CLASS_CAPACITY,
    REJECT_CLASS_COMPAT,
    REJECT_CLASS_ISOLATION,
    _await_answering_pings,
    _capacity_rejection,
    _classify_rejection,
    _negotiated_wait_budget,
    _PeerGone,
    _refuse_ensure_backend,
    _refuse_lazy_spawn,
    _Rejection,
    _reply_rejected,
    _target_unknown_log_reason,
)
from kiro_crew.mcp_gateway.daemon.audit import (  # noqa: F401
    _FRONT_KEYS_MAX,
    _FRONT_REFUSALS,
    _FRONT_WINDOW_SECS,
    _audit_abort_applied,
    _audit_agent_binding,
    _audit_agent_socket_decision,
    _audit_caller_claimed,
    _audit_caller_rekey,
    _audit_declaring_agent_denied,
    _audit_disconnect_cancel,
    _audit_front,
    _audit_owner_port,
    _audit_peer_allowed,
    _audit_peer_denied,
    _audit_peer_identity_denied,
    _audit_peer_identity_resolved,
    _audit_pool_fallback,
    _audit_pool_rejected,
    _audit_prewarm_spawn,
    _audit_recaller_rejected,
    _audit_recycle_server,
    _audit_replace_targets,
    _audit_replacement_validated,
    _audit_reserved_stub_prefix_denied,
    _audit_spawn_capacity,
    _audit_stand_down,
    _write_front,
    flush_front_refusals,
)
from kiro_crew.mcp_gateway.daemon.cli import (  # noqa: F401
    _DEFAULT_SOCKET_NAME,
    _DEFAULT_SOCKET_SUBDIR,
    _amain,
    _build_argparser,
    _default_cli_socket_path,
)
from kiro_crew.mcp_gateway.daemon.connection import (  # noqa: F401
    _ERA_PROBE_METHOD,
    _JSONRPC_METHOD_NOT_FOUND,
    REGISTERED_CAPABILITIES,
    _admission,
    _attest_control_plane,
    _await_declaring_agent,
    _barred,
    _confined,
    _declaring_agent,
    _drop_if_confined,
    _frame_lines,
    _handle_connection,
    _holds_answer_off_the_table,
    _is_era_probe,
    _method_not_found,
    _read_line_or_gone,
    _should_leave_unshareable,
    _stale_call_refusal,
    _teardown_connection,
    _warn_no_declared_env,
)
from kiro_crew.mcp_gateway.daemon.control import (  # noqa: F401
    _RECYCLE_SERVER_NAME_MAX,
    _REGRANTED,
    _apply_abort,
    _apply_agent_binding,
    _apply_claim,
    _apply_confinement,
    _apply_owner_port,
    _apply_recycle_server,
    _apply_replace_targets,
    _apply_set_spawn_capacity,
    _apply_stand_down,
    _audit_http_grant,
    _claimed_for,
    _control_sender_refusal,
    _granted_for,
    _owner_sender_refusal,
    _pong_payload,
    _replace_targets_refusal,
    _serve_control_frame,
    _session_mounts_reply,
)
from kiro_crew.mcp_gateway.daemon.control_plane import (  # noqa: F401
    CONTROL_PLANE_BACKENDS,
    _caller_for_backend,
    _deny_control_plane,
    _kiro_crew_import_is_shadowed,
    _spawns_own_control_plane,
    _user_site_holds_our_package,
    _user_site_roots,
)
from kiro_crew.mcp_gateway.daemon.diagnostics import (  # noqa: F401
    _ZOMBIE_DIAGNOSTIC_MAX_BYTES,
    _ZOMBIE_PROBE_INTERVAL_SECS,
    _collect_task_stacks,
    _count_open_fds,
    _emit_backend_acquire_metric,
    _emit_lazy_load_metrics,
    _read_rss_kb,
    _snapshot_state,
    _write_diagnostic,
    _zombie_diagnostic,
    _zombie_diagnostic_path,
)
from kiro_crew.mcp_gateway.daemon.identity import (  # noqa: F401
    _AGENT_BINDINGS,
    _CONFINED_RUNTIMES,
    _CONFINED_TOKENS,
    _CONN_INDEX,
    _MAX_EVICTED_KEYS,
    _MAX_MOUNT_SESSIONS,
    _MAX_MOUNTS_PER_SESSION,
    _MAX_TOKEN_BINDINGS,
    _MAX_UNMATCHED_SESSION_KEY_LEN,
    _MAX_UNMATCHED_TOKEN_LEN,
    _MOUNT_LEDGER_SINCE,
    _MOUNT_NAME_CAP,
    _SESSION_MOUNTS,
    _SESSION_MOUNTS_EVICTED,
    _SESSION_MOUNTS_OVERFLOWED,
    _TOKEN_BINDINGS,
    _UNMATCHED_CLAIM_WARN_SECS,
    _UNMATCHED_CLAIMS,
    _UNMATCHED_CLAIMS_EVICTED,
    _answers_as,
    _apply_recaller,
    _attested_session_key,
    _bind_agents,
    _bind_token,
    _caller_confined,
    _caller_from_register,
    _claim_has_stub,
    _confine,
    _conn_index_add,
    _conn_index_discard,
    _mount_key,
    _note_unmatched_claim,
    _peer_admitted,
    _pid_live_tenants,
    _record_session_mount,
    _refresh_bound_agents,
    _register_pids,
    _release_token,
    _resolve_peer_identity,
    _resolve_register_identity,
    _sent_by_owner,
    _session_mounts,
    _session_mounts_complete,
    _store_mount_entry,
    _StubConn,
    _token_agents,
    _token_caller,
    _token_is_unbound,
    _warn_unmatched_claims,
)
from kiro_crew.mcp_gateway.daemon.launch import (  # noqa: F401
    _LAUNCH_APPROVAL_SNAPSHOT,
    _OWNER_PORT_DECLINES_WARNED,
    CHAT_IDENTITY_ENV,
    OwnerPortUnproven,
    TargetResolver,
    _approval_env_identity,
    _await_owner_port,
    _backend_work_dir,
    _binds_from_environment,
    _call_with_approval_snapshot,
    _coherent_env_sidecars,
    _declared_env_for_private_backend,
    _declared_env_launch_approved,
    _declared_env_pairs,
    _declared_env_to_forward,
    _declared_non_secret_env,
    _env_sidecar_dir_for_config,
    _is_port_number,
    _launch_approved_from_snapshot,
    _load_env_sidecar,
    _note_owner_port_unknown,
    _owner_label,
    _owner_port_pending,
    _read_declared_env_sidecar,
    _resolve_once_home,
    _resolve_target_off_loop,
    _target_spec,
    _target_unknown_reason,
    _TargetUnknown,
    agent_socket_resolver,
    bind_control_plane_to_owner,
    bound_to_owner_port,
    declared_launch,
    env_target_resolver,
    resolvable_target_stems,
    resolve_once_resolver,
)
from kiro_crew.mcp_gateway.daemon.replacement import (  # noqa: F401
    _init_timeout_of,
    _live_session_key,
    _refuse_replacement,
    _rekey_refusal_reason,
    _ReplacementRefused,
    _respawn_backend_for_stub,
    _respawn_backend_for_stub_unrecorded,
)
from kiro_crew.mcp_gateway.daemon.session_describe import (  # noqa: F401
    _LIVE_CONNS,
    _attributed,
    _describes,
    _oversized,
    describe_session_reply,
    forget_live_conn,
    track_initialize,
    track_live_conn,
)
from kiro_crew.mcp_gateway.daemon.sweepers import (  # noqa: F401
    _HEARTBEAT_SWEEP_INTERVAL_SECS,
    _OWNER_LIVENESS_INTERVAL_SECS,
    _OWNER_LIVENESS_MISSES,
    _SOCKET_LIVENESS_MISSES,
    _backend_record_writer,
    _backend_tmp_sweeper,
    _heartbeat_sweeper,
    _idle_sweeper,
    _owner_liveness_sweeper,
    _socket_liveness_sweeper,
    _telemetry_consent_sweeper,
)
from kiro_crew.mcp_gateway.daemon.warm_pool import (  # noqa: F401
    _CREDENTIAL_WATCH_INTERVAL_SECS,
    _HOT_KEYS_FLUSH_INTERVAL_SECS,
    _PREWARM_SPAWN_WAIT_SECS,
    _PREWARM_TOPUP_INTERVAL_SECS,
    _drain_and_rewarm_on_credential_change,
    _hot_keys_flush_sweeper,
    _prewarm_topup_sweeper,
    _Prewarmer,
    _PrewarmStoodDown,
)
from kiro_crew.mcp_gateway.daemon.wire import (  # noqa: F401
    _MAX_FRAME_BYTES,
    _REGISTER_TIMEOUT_SECS,
    _STUB_KEEPALIVE_TIMEOUT_SECS,
    _STUB_PROBES,
    _WRITE_REPLY_TIMEOUT_SECS,
    STUB_KEEPALIVE_TYPE,
    _drain_inbox_to_stub,
    _finish_write,
    _is_ping_frame,
    _jsonrpc_error,
    _jsonrpc_parse_error,
    _probe_stub_transports,
    _read_first_frame,
    _stub_probe_add,
    _stub_probe_discard,
    _StubProbe,
    _write_json_line,
)
from kiro_crew.mcp_gateway.hashing import hash_command  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.hashing import hash_effective_env  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.hashing import non_secret_env  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.host_budget import HostBudgetExhausted  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.host_budget import (
    HostBudget,
    HostBudgetLimits,
    HostCharge,
    resolve_limits,
)
from kiro_crew.mcp_gateway.manager import is_credential_env_key  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.pool import DRAIN_DEADLINE_SECS  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.pool import BackendUnavailable  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.pool import PoolAtCapacity  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.pool import (
    _MAX_SPAWN_DRAIN_RETRIES,
    READ_BUFFER_LIMIT_BYTES,
    BackendPool,
    PoolKey,
)
from kiro_crew.mcp_gateway.prewarm import prewarm_from_payloads  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.prewarm import HotKeyStore, default_hot_keys_path
from kiro_crew.mcp_gateway.resolve_once import resolved_launch  # noqa: F401
from kiro_crew.mcp_gateway.rewriter import env_sidecar_dir  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.rewriter import env_sidecar_name  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.rewriter import resolve_overlay_dir  # noqa: F401 - not a seam
from kiro_crew.mcp_gateway.rewriter import (  # noqa: F401
    forward_declared_env_enabled,
    pool_identity_env_keys,
    records_dir,
)
from kiro_crew.mcp_gateway.secret_uri import SECRET_URI_PREFIX, resolve_secret_uris
from kiro_crew.mcp_gateway.shutdown_budget import COPY_SCOPE_STOPS_SECS as _COPY_SCOPE_STOPS_SECS
from kiro_crew.mcp_gateway.shutdown_budget import DRAIN_SECS, POOL_SHUTDOWN_SECS
from kiro_crew.mcp_gateway.spill import cleanup_old_spill_files
from kiro_crew.mcp_gateway.stub import TARGET_UNKNOWN_REASON
from kiro_crew.mcp_gateway.stub import fallback_counts as stub_fallback_counts  # noqa: F401
from kiro_crew.mcp_server_policy import shared_server
from kiro_crew.metrics import mcp_gateway_gauges
from kiro_crew.metrics.provider import get_recorder  # noqa: F401
from kiro_crew.metrics.provider import _CONSENT_RECHECK_SECS
from kiro_crew.peer_resolve import resolve_peer_identity  # noqa: F401 - not a seam
from kiro_crew.platform_compat import _UTF8_PROCESS_ENV, IS_WINDOWS
from kiro_crew.platform_compat import count_open_fds as _shared_count_open_fds  # noqa: F401
from kiro_crew.platform_compat import get_process_start_id as _get_process_start_id
from kiro_crew.platform_compat import pid_exists as _pid_exists  # noqa: F401
from kiro_crew.platform_compat import proc_rss_bytes as _proc_rss_bytes  # noqa: F401
from kiro_crew.platform_compat import process_start_time as _process_start_time
from kiro_crew.platform_compat_offloop_spawn import gateway_loop_factory
from kiro_crew.sandbox import warm_backend  # noqa: F401
from kiro_crew.sandbox import (
    CANONICAL_TEMP_KEYS,
    classify_declared_temp_env,
    declared_temp_refusal_reasons,
    format_declared_temp_refusals,
)
from kiro_crew.security import redact
from kiro_crew.sel import SecurityEventLog  # noqa: F401
from kiro_crew.start_priority import StartPriority

logger = logging.getLogger(__name__)

# Graceful-shutdown drain window: how long in-flight tool calls get to finish
# their current JSON-RPC round-trip before gatewayd cancels them and tears down
# the pool. Sourced from the shared budget module so the supervisor's
# SIGTERM→SIGKILL grace is always derived from (and therefore covers) it.
_SHUTDOWN_DRAIN_SECS = DRAIN_SECS

#: How often the consent sweeper forces a ``telemetry.enabled`` re-read. Half the
#: provider's recheck window, so a withdrawal is applied within one tick plus the
#: read (about 15 s) and always inside the window the metrics spec promises,
#: whatever the asyncio timer jitter. Each tick is one config read on a worker
#: thread (a fingerprint-cache hit when the file did not change).
_CONSENT_SWEEP_SECS = _CONSENT_RECHECK_SECS / 2

#: The gateway PID this daemon was spawned for; 0 when run by hand. Read by
#: :func:`_pong_payload` so a pinger can tell an ORPHAN (owner dead) from a
#: daemon another live gateway still owns, and by the stand-down handler.
_OWNER_PID: int = 0

#: The owner's ``get_process_start_id`` token, read once before the bind (the
#: baseline the owner-liveness sweeper compares against), or ``None`` when it
#: was unreadable. The owner check (``control._owner_sender_refusal``) requires
#: the owner pid to still carry it, so a recycled pid number is not the owner.
_OWNER_START_TIME: Optional[str] = None

#: The port the owning gateway's listener bound, as that gateway announced it:
#: the ``owner-port`` control frame (``control._apply_owner_port``), or
#: ``--owner-port`` on an owned daemon spawned after the bind. An unowned daemon
#: refuses every announce and ignores the flag, so it stays 0 there, and the
#: daemon binds pooled control-plane backends from its own environment, as before
#: the announce existed: the environment the resolver built, unchanged. 0 until
#: known. On an owned daemon, pooled control-plane backends wait for it
#: (:func:`_await_owner_port`), are bound to it
#: (:func:`bind_control_plane_to_owner`), and are not reused after it changes
#: (:func:`bound_to_owner_port`). Written only by :func:`_set_owner_port`.
_OWNER_PORT: int = 0

#: True on an owned daemon that cannot verify an announce, so pooled
#: control-plane backends bind from its environment instead of waiting.
#: ``run_gatewayd`` sets it at start on a platform with no peer-pid mechanism
#: (``socketsec.PEER_IDENTITY_SUPPORTED`` is False), so such a daemon never
#: waits, even before the first announce. ``control._apply_owner_port`` also
#: sets it on the first ``owner-port`` frame whose sender pid cannot be read, on
#: any platform: a Darwin getsockopt failure or a Windows pipe handle that does
#: not resolve can cost that read on every frame. While :data:`_OWNER_PORT` is 0,
#: the daemon binds pooled control-plane backends from its own environment,
#: unchanged. A verified port always wins over it. Written only by
#: :func:`_set_owner_port_unverifiable`.
_OWNER_PORT_UNVERIFIABLE: bool = False

#: ``(loop, event)``: the event :func:`_set_owner_port` sets, made for the running
#: loop on first use by :func:`_owner_port_event`. ``None`` until a wait asks.
_OWNER_PORT_EVENT: Optional[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = None


def _wake_owner_port_waiters() -> None:
    """Set the owner-port event, so every acquisition that waits on it re-checks."""
    global _OWNER_PORT_EVENT
    if _OWNER_PORT_EVENT is None:
        return
    try:
        current = asyncio.get_running_loop()
    except RuntimeError:
        current = None
    if _OWNER_PORT_EVENT[0] is current:
        _OWNER_PORT_EVENT[1].set()
    else:
        # Made on another loop, so nothing on this one waits on it.
        _OWNER_PORT_EVENT = None


def _set_owner_port(port: int) -> int:
    """Record the owner's port and wake every acquisition that waits for it.

    Returns the previous value. A port of 0 clears it (a fresh ``run_gatewayd``).
    """
    global _OWNER_PORT
    previous = _OWNER_PORT
    _OWNER_PORT = port
    if port > 0:
        _wake_owner_port_waiters()
    return previous


def _set_owner_port_unverifiable(unverifiable: bool) -> bool:
    """Record whether no announce can be verified on this host, and wake waiters.

    ``run_gatewayd`` sets it on an owned daemon whose platform has no peer-pid
    mechanism (``socketsec.PEER_IDENTITY_SUPPORTED`` is False), and clears it on
    every other start. ``control._apply_owner_port`` sets it when a sender's pid
    cannot be read, on any platform. Every acquisition that waits for the port
    then wakes and binds from the daemon's environment. Returns the previous
    value.
    """
    global _OWNER_PORT_UNVERIFIABLE
    previous = _OWNER_PORT_UNVERIFIABLE
    _OWNER_PORT_UNVERIFIABLE = unverifiable
    if unverifiable:
        _wake_owner_port_waiters()
    return previous


def _owner_port_event() -> asyncio.Event:
    """The event that is set once no pooled control-plane backend waits for the port.

    That is once :data:`_OWNER_PORT` is known, or once
    :data:`_OWNER_PORT_UNVERIFIABLE` switched the daemon to its environment.
    Made for the running loop.
    """
    global _OWNER_PORT_EVENT
    loop = asyncio.get_running_loop()
    if _OWNER_PORT_EVENT is None or _OWNER_PORT_EVENT[0] is not loop:
        event = asyncio.Event()
        if _OWNER_PORT > 0 or _OWNER_PORT_UNVERIFIABLE:
            event.set()
        _OWNER_PORT_EVENT = (loop, event)
    return _OWNER_PORT_EVENT[1]


#: This daemon's own ``process_start_time`` token, computed once at startup
#: (off the loop) so the pong can publish it without a syscall or a ``ps``.
_OWN_START_TIME: str = ""


#: ``(loop, event)`` woken whenever an agent binding is recorded, so a stub that
#: registered a private backend before its binding arrived (a warm-pool race, or
#: a reconnect to a restarted daemon) can re-check and pick its declaring agent
#: up. The mirror of :data:`_OWNER_PORT_EVENT`; made for the running loop on
#: first use.
_AGENT_BINDING_EVENT: Optional[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = None


def _wake_agent_binding_waiters() -> None:
    """Pulse the agent-binding event, so every private-backend wait re-checks."""
    global _AGENT_BINDING_EVENT
    if _AGENT_BINDING_EVENT is None:
        return
    try:
        current = asyncio.get_running_loop()
    except RuntimeError:
        current = None
    if _AGENT_BINDING_EVENT[0] is current:
        event = _AGENT_BINDING_EVENT[1]
        event.set()
        event.clear()
    else:
        _AGENT_BINDING_EVENT = None


def _agent_binding_event() -> asyncio.Event:
    """The event pulsed on each recorded agent binding. Made for the running loop."""
    global _AGENT_BINDING_EVENT
    loop = asyncio.get_running_loop()
    if _AGENT_BINDING_EVENT is None or _AGENT_BINDING_EVENT[0] is not loop:
        _AGENT_BINDING_EVENT = (loop, asyncio.Event())
    return _AGENT_BINDING_EVENT[1]


#: Number of stub writers currently inside their write+drain critical section
#: (see :func:`_drain_inbox_to_stub`). A frame there has been dequeued but not
#: yet flushed, so it is invisible to BOTH the inbox depth and the pending map.
#: Process-global by design: the shutdown drain asks a process-global question
#: ("is any reply mid-flight?"), and the writer coroutine holds no backend
#: reference to hang per-backend state on.
_active_stub_writes = 0


@contextlib.contextmanager
def _counted_stub_write() -> Iterator[None]:
    """Mark a stub write+drain as in progress for the shutdown drain predicate.

    Sync context manager wrapped around an ``async with`` block: the increment
    lands before the awaits and the ``finally`` decrement runs on completion,
    error, AND cancellation, so a cancelled writer cannot leak the counter and
    wedge every future shutdown into the full drain window.
    """
    global _active_stub_writes
    _active_stub_writes += 1
    try:
        yield
    finally:
        _active_stub_writes -= 1


def _has_outstanding_work(pool: BackendPool) -> bool:
    """Return ``True`` if any client response is still undelivered.

    This is the shutdown drain predicate, and it covers every stage a reply can
    occupy between the backend and the stub socket:

    1-3. :attr:`Backend.outstanding_work` — awaiting the backend reply, mid
         MCP-Apps delivery, or queued for the stub writer.
    4.   :data:`_active_stub_writes` — dequeued and inside the write+drain
         critical section, so invisible to both the pending map and the queue
         depth.

    5.   Fabric on: an HTTP call the front has not answered (``calls_in_flight``).

    Stage 4 is the LAST application-level stage: once ``drain()`` returns the
    bytes are in the kernel socket buffer and delivery is not ours to
    guarantee. So this predicate is complete, not merely one stage deeper.

    ``all_backends()`` deliberately includes DRAINING backends (a blue-green
    credential cutover may be mid-flight), so a restart cannot cut a call a
    draining backend still serves.
    """
    if _active_stub_writes:
        return True
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway import gatewayd_fabric  # noqa: PLC0415 -- on only

        if gatewayd_fabric.calls_in_flight():
            return True
    return any(backend.outstanding_work for backend in pool.all_backends())


async def run_gatewayd(
    socket_path: Path | str,
    *,
    max_backends: int,
    idle_timeout_secs: int,
    stop_event: asyncio.Event,
    target_resolver: Optional[TargetResolver] = None,
    prewarm_count: int = 0,
    credential_watch_paths: Optional[list[Path]] = None,
    backend_agent_socket: Optional[str] = None,
    owner_pid: int = 0,
    owner_start: str = "",
    owner_port: int = 0,
    spawn_concurrency: int = DEFAULT_CAPACITY,
    spawn_concurrency_min: int = DEFAULT_FLOOR,
    spawn_concurrency_max: int = DEFAULT_CEILING,
    spawn_queue_wait_secs: float = 600.0,
    initialize_timeout_secs: float = 10.0,
    host_budget_limits: Optional[HostBudgetLimits] = None,
    keep_alive_servers: frozenset[str] = frozenset(),
    http_listen_fd: int = -1,
) -> None:
    """Run the gateway until ``stop_event`` is set.

    Args:
        socket_path: Absolute path for the unix socket. Parent directories
            are created if missing; a stale socket left by a prior crash
            is removed before bind.
        max_backends: Pool capacity. When the pool is full and a new key
            arrives, :meth:`BackendPool.get_or_create` evicts the least-
            recently-used idle entry before spawning the new one.
        idle_timeout_secs: A backend whose stubs have all detached and
            whose ``last_used_at`` is older than this is evicted by the
            idle sweeper (runs every ``idle_timeout_secs / 4``, minimum
            500 ms).
        keep_alive_servers: Server names whose idle backend the sweeper
            keeps for the daemon's whole run, one build per launch
            (``PoolKey.without_build``; ``mcp_gateway.keep_alive_servers``,
            empty by default).
        stop_event: Caller-owned event. Setting it triggers graceful
            shutdown: accept loop exits, in-flight handlers get
            ``_SHUTDOWN_DRAIN_SECS`` to finish, then everything cancels,
            the pool shuts down, and the socket is unlinked.
        target_resolver: Callable mapping :class:`PoolKey` to the spawn
            4-tuple ``(command, args, env, work_dir)``. Pass ``None`` to
            use the default :func:`env_target_resolver`. Tests supply a
            custom resolver to avoid coupling to environment variables.
        prewarm_count: Number of hottest observed PoolKeys (persisted in
            ``hot-keys.json`` beside the socket) to spawn at startup. ``0``
            (default) disables prewarming and its file I/O. Clamped to
            ``max_backends - 1``, since prewarmed backends are pinned and
            would leave no reclaimable slot.
        credential_watch_paths: Credential files to watch. A content-digest
            change drains ALL pooled backends via blue-green cutover so they
            respawn with the fresh credential, then re-warms. ``None`` or
            empty creates no watcher. The daemon never interprets the paths.
        backend_agent_socket: The ssh-agent socket the supervising gateway was
            started with (``agent_socket.DAEMON_ENV``, which ``_amain`` takes out
            of the environment). When given, the resolver is wrapped by
            :func:`agent_socket_resolver`, which offers it as ``SSH_AUTH_SOCK``
            to the backends the operator names in
            ``ssh_auth_sock_consent.json``. ``None`` (the default) wraps
            nothing, so the run is byte-identical to a daemon without it.
        owner_start: The owner's own process start token (``--owner-start``),
            read by the owner before the spawn. When set it is the baseline the
            owner checks compare against; empty reads the owner pid's token here.
        owner_port: The port the owner's listener already bound, when the
            owner spawns this daemon after its bind (``--owner-port``). ``0``
            (the boot spawn) leaves it to the ``owner-port`` announce. Kept only
            on an owned daemon, and only when it is a port number.
        spawn_concurrency: Daemon-wide number of backend spawn+initialize
            windows allowed in flight at once (the :class:`SpawnGate`
            capacity); ``spawn_concurrency_min`` / ``_max`` clamp it and are
            the bounds the adaptive controller moves it within. Every spawn
            path -- pooled, private, respawn, prewarm -- takes a permit.
        spawn_queue_wait_secs: Longest a stub that negotiated ``spawn_queue``
            may be held in the gate's FIFO before a ``capacity`` rejection.
            A stub's own ``wait_budget_secs`` can only shorten it.
        initialize_timeout_secs: Bound on a backend's first ``initialize``
            window, threaded onto every spawned :class:`Backend`. The gate
            permit is held for the same window.
        host_budget_limits: Ceilings for the host budget every backend --
            pooled, private, fallback -- is charged against. ``None`` derives
            them (``0`` = auto) from ``max_backends`` and this process's
            descriptor limit.

    The function never raises on normal shutdown. Startup failures (e.g.
    socket directory not creatable, another daemon already bound to the
    path) propagate so the caller can surface a clear error.
    """
    # Published for the ping reply before anything can connect.
    global _OWNER_PID, _OWNER_START_TIME, _OWNER_PORT_EVENT, _AGENT_BINDING_EVENT
    _OWNER_PID = int(owner_pid) if owner_pid > 0 else 0
    _OWNER_START_TIME = None
    _OWNER_PORT_EVENT = None
    _AGENT_BINDING_EVENT = None
    # Before anything can connect too: a stub that registers first must find the
    # port a respawn after the bind was given, not wait for an announce.
    _set_owner_port(owner_port if _OWNER_PID > 0 and _is_port_number(owner_port) else 0)
    # A platform with no peer-pid mechanism can verify no announce, so its owned
    # daemon binds from its environment from the start and never waits, even
    # before the first announce. On other platforms the first frame whose pid
    # cannot be read sets the flag (``control._apply_owner_port``). An unowned
    # daemon binds from its environment anyway, so the flag is an owned
    # daemon's only.
    _set_owner_port_unverifiable(_OWNER_PID > 0 and not socketsec.PEER_IDENTITY_SUPPORTED)
    # The fingerprint the pong and the stand-down handler read is computed
    # once, HERE, off the loop: its first computation runs git (or walks the
    # package tree), and the connection handler that reads it must not pay
    # that on the event loop.
    await warm_code_fingerprint()
    # The daemon's own start-time identity, read ONCE here off the loop: on
    # macOS ``process_start_time`` is a ``ps`` subprocess, and the pong that
    # publishes it is answered from the connection handler on the loop.
    global _OWN_START_TIME
    _own_start = await asyncio.to_thread(_process_start_time, os.getpid())
    _OWN_START_TIME = _own_start or ""
    # The owner's start-time identity, read before the bind for the owner-liveness
    # watch to compare against. Read after the bind, it could land after a caller
    # had already been served, seen the owner die and asked this daemon to stand
    # down as an orphan; the watch would then find no owner to read and stop the
    # daemon under that caller instead of answering it. An unreadable start time
    # is classified here too, for the same reason: ``pid_exists`` reports False
    # only on ProcessLookupError, so False is a conclusion that the owner is gone,
    # not a read failure.
    #
    # The owner's own token (``--owner-start``), when it passed one, is the
    # baseline instead: a read here could land after the owner exited and the
    # kernel gave its pid number to another process, which would then become
    # the owner. That process carries a different token, so it is refused and
    # the watch stops this daemon. The token is ``get_process_start_id`` on both
    # sides: a kernel value on every platform, so no time zone or locale in either
    # process's environment changes it.
    baseline: Optional[str] = owner_start or None
    owner_gone = False
    if owner_pid > 0:
        if baseline is None:
            baseline = await asyncio.to_thread(_get_process_start_id, owner_pid)
        _OWNER_START_TIME = baseline
        if baseline is None:
            owner_gone = not await asyncio.to_thread(_pid_exists, owner_pid)
    socket_path = Path(socket_path)
    # Off the event loop for the same reason as the manager's call: the
    # owner-only step is blocking filesystem work (the Windows DACL is applied
    # in-process). Startup is the least contended moment in this process, but
    # the daemon's signal handlers and supervising ping are already live, so it
    # is offloaded here too.
    await asyncio.to_thread(transport.prepare_dir, socket_path)
    # Singleton guard (race-free): acquire an exclusive advisory lock on a
    # lockfile beside the endpoint BEFORE probing/unlinking/binding. Without it,
    # two daemons that start in the same instant both pass the connect-probe
    # in remove_stale, both unlink+bind, and the later bind silently
    # steals the socket from the earlier — leaving the earlier daemon
    # orphaned-but-listening. Repeated, this leaks N daemons on one socket
    # path and splits stub<->backend routing across them, surfacing to
    # kiro-cli as intermittent "transport closed". The lock lets exactly one
    # daemon win; losers exit cleanly below. The OS releases the lock on
    # process death, so there is no stale-lock mode.
    lock_fd = await asyncio.to_thread(transport.acquire_singleton_lock, socket_path)
    if lock_fd is None:
        logger.warning(
            "gatewayd: exiting without binding (singleton guard): %s",
            transport.singleton_refusal_message(socket_path),
        )
        return
    # The lock proves no other daemon serves this socket, so a backend record
    # still on disk was left by a generation that died without draining (crash,
    # OOM-kill, an outside SIGKILL) and nobody else will act on it: the record
    # writer below would overwrite it. Move it aside now; the kills run as a
    # background task below, so how much leaked does not delay the bind the
    # manager is timing.
    try:
        stale_records = await asyncio.to_thread(
            backend_record.detach, backend_record.record_path(socket_path)
        )
    except OSError:
        # Serving over a record that could not be moved aside would overwrite
        # it on the first record write (backend_record.detach). Refuse to start;
        # the manager's respawn retries, and stubs use per-session exec meanwhile.
        logger.error(
            "gatewayd: could not move the previous backend record aside -- refusing to start",
            exc_info=True,
        )
        await asyncio.to_thread(transport.release_singleton_lock, lock_fd)
        raise
    await transport.remove_stale(socket_path)

    resolver = target_resolver if target_resolver is not None else env_target_resolver
    # Pre-resolved npm specs launch straight from the store; everything else is
    # handed through unchanged. Wrapping an INJECTED resolver too keeps the
    # behaviour identical whether the daemon resolves from env or a test's stub.
    resolver = resolve_once_resolver(resolver)
    # Outermost, so the socket lands after every resolver step has built the env.
    if backend_agent_socket:
        resolver = agent_socket_resolver(resolver, backend_agent_socket)
        logger.info("gatewayd: offering the gateway's ssh-agent socket to operator-named backends")
    # Shared circuit breaker keyed by server name: a server
    # that crash-loops on spawn trips OPEN and get_or_create rejects further
    # spawns so the stub falls back to per-session exec instead of churning.
    breaker = CircuitBreaker()
    pool = BackendPool(max_backends=max_backends, breaker=breaker)
    # The pool gauges (backends.live / sessions.attached / backends.rss_bytes /
    # process.rss_bytes) read this pool at metric collection; unbound below once
    # the pool is torn down.
    mcp_gateway_gauges.bind_pool(pool)
    # One admission state for the daemon: the global spawn gate (bounds
    # spawn+initialize windows in flight, FIFO past that) and the host budget
    # (charges every process this daemon is answerable for). Built beside the
    # pool because every spawn path -- pooled, private, respawn, prewarm --
    # runs through ``_acquire_backend`` and takes both.
    if host_budget_limits is None:
        host_budget_limits = resolve_limits(
            max_procs=0,
            max_rss_mb=0,
            max_fds=0,
            memory_mb=None,
            max_backends=max_backends,
        )
    admission = Admission(
        gate=SpawnGate(
            spawn_concurrency,
            floor=max(1, spawn_concurrency_min),
            ceiling=max(max(1, spawn_concurrency_min), spawn_concurrency_max),
        ),
        budget=HostBudget(host_budget_limits),
        initialize_timeout_secs=initialize_timeout_secs,
        spawn_queue_wait_secs=spawn_queue_wait_secs,
    )
    connections: set[asyncio.Task[None]] = set()

    # MCP Apps spool hygiene: reap records past their 24h TTL at every daemon
    # start (write_spool also sweeps opportunistically per write). Offloaded —
    # it walks a directory — and best-effort: a failed sweep must never stop
    # the daemon from serving.
    try:
        swept = await asyncio.to_thread(apps_sweep_spool)
        if swept:
            logger.info("mcp-apps: startup sweep removed %d expired spool record(s)", swept)
    except Exception:
        logger.debug("mcp-apps: startup spool sweep failed", exc_info=True)

    # Clamp prewarm_count below pool capacity. Prewarmed backends are pinned —
    # exempt from the idle sweeper and LRU eviction — so prewarming every slot
    # would leave no reclaimable capacity for a live stub whose key isn't in the
    # warm set, and get_or_create would raise PoolAtCapacity for real sessions.
    # Reserve at least one unpinned slot. (A misconfigured prewarm_count must
    # never be able to starve live traffic.)
    if prewarm_count > 0 and prewarm_count >= max_backends:
        clamped = max(0, max_backends - 1)
        logger.warning(
            "prewarm_count=%d >= max_backends=%d would pin the whole pool; "
            "clamping to %d to reserve capacity for live sessions",
            prewarm_count,
            max_backends,
            clamped,
        )
        prewarm_count = clamped

    # Hot-key store powers warm-pool prewarming. Only instantiated when
    # prewarming is enabled; otherwise ``None`` and the record path is a
    # no-op so the default (disabled) build pays nothing.
    hot_keys: Optional[HotKeyStore] = (
        HotKeyStore(default_hot_keys_path(socket_path)) if prewarm_count > 0 else None
    )

    # Observed-hazard sink. Unconditional, unlike the hot-key store: this is
    # how a server that misbehaves under sharing gets its recommendation
    # withdrawn, and that must not depend on prewarming being enabled. Prior
    # observations are loaded so a daemon restart does not forget them — and
    # that read is offloaded, because a slow ledger store would otherwise delay
    # socket readiness and every task already on this loop.
    await asyncio.to_thread(hazards.install_sink, records_dir(socket_path))
    # The edition's ``mcp_call_meta`` provider, composed before any stub is
    # served, so the per-call lookup runs on the loop with nothing to await.
    await asyncio.to_thread(_compose_call_meta_provider)

    async def _handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter, virtual: Any = None
    ) -> None:
        task = asyncio.current_task()
        if task is not None and virtual is not None:
            connections.add(task)  # the HTTP front's own connection (``gatewayd_fabric``)
        try:
            await _handle_connection(
                reader,
                writer,
                pool,
                resolver,
                socket_path,
                hot_keys,
                stop_event=stop_event,
                admission=admission,
                virtual=virtual,
            )
        except asyncio.CancelledError:
            # Normal on shutdown — propagate for the gather() below.
            raise
        except ConnectionError:
            # Abrupt peer disconnect (ECONNRESET / EPIPE from a hard-killed
            # client) is routine — the clean-EOF sibling is already handled
            # inside _handle_connection — so don't log it as a crash.
            logger.debug("client disconnected abruptly", exc_info=True)
        except Exception:
            logger.exception("connection handler crashed")
        finally:
            if task is not None:
                connections.discard(task)
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                # The connection is over; a close error changes nothing.
                pass

    def _on_client_connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # asyncio.start_unix_server's callback isn't async; spawn the real
        # handler as a tracked task so shutdown can cancel it. Any
        # exception raised here (rare — create_task and set.add only fail
        # under resource exhaustion) would otherwise propagate into
        # asyncio's server internals and wedge the accept loop silently.
        # Explicit try/except + exception-level log keeps those failures
        # attributable.
        try:
            task = asyncio.create_task(_handle(reader, writer))
            connections.add(task)
        except Exception:
            logger.exception(
                "accept callback crashed while spawning handler; " "closing connection"
            )
            try:
                writer.close()
            except Exception:
                # The connection is over; a close error changes nothing.
                pass

    # --- Resource-guarded startup block ---
    # The singleton lock (lock_fd) and the bound endpoint are acquired/created
    # below. If ANY step between bind and the main await-stop_event raises
    # (EADDRINUSE from the bind, a hardening failure, a create_task OOM),
    # the finally block ensures both the lock and the endpoint are
    # released/torn down — preventing a leaked lock that blocks restart and
    # a dangling socket that confuses the next startup probe.
    server: Optional[transport.TransportServer] = None
    sweeper: Optional[asyncio.Task[None]] = None
    tmp_sweeper: Optional[asyncio.Task[None]] = None
    socket_liveness: Optional[asyncio.Task[None]] = None
    owner_liveness: Optional[asyncio.Task[None]] = None
    diagnostic: Optional[asyncio.Task[None]] = None
    heartbeat: Optional[asyncio.Task[None]] = None
    record_writer: Optional[asyncio.Task[None]] = None
    consent_sweeper: Optional[asyncio.Task[None]] = None
    flush_sweeper: Optional[asyncio.Task[None]] = None
    topup_sweeper: Optional[asyncio.Task[None]] = None
    credential_watchers: list[asyncio.Task[None]] = []
    boot_reap: Optional[asyncio.Task[int]] = None
    # The warm-pool passes and their tasks (a no-op owner when prewarming is off).
    prewarmer = _Prewarmer(pool, resolver, admission, hot_keys, prewarm_count)

    try:
        if stale_records:
            boot_reap = asyncio.create_task(
                backend_record.reap_all(
                    stale_records, reason="left by a previous gatewayd that did not drain"
                ),
                name="mcp-gateway-boot-reap",
            )
        # Local IPC endpoint: an AF_UNIX socket on POSIX, a named pipe on
        # Windows. ``transport`` owns the platform split so nothing here (or in
        # the stub, the manager, claim or abort) has to know which is in play.
        server = await transport.serve(
            socket_path,
            _on_client_connected,
            limit=READ_BUFFER_LIMIT_BYTES,
        )
        # Endpoint hardening: restrict the freshly-bound endpoint to the owning
        # user. POSIX tightens the socket file to 0600 here; Windows applies an
        # owner-only DACL at creation instead, because a default-descriptor pipe
        # is readable by Everyone and fixing it after the fact would leave a
        # window. Defense-in-depth on top of the 0700 $KIROCREW_HOME directory;
        # the per-connection peer check in _handle_connection is the second
        # layer.
        transport.harden_endpoint(socket_path)
        if runtime_fabric_on():
            # Kiro Crew's own servers over loopback HTTP (``gatewayd_fabric``).
            from kiro_crew.mcp_gateway import gatewayd_fabric  # noqa: PLC0415 -- on only

            await gatewayd_fabric.start_front(
                _handle, http_listen_fd, socket_path, pool, logger, resolver
            )
        # Clean up stale spill files from prior runs (older than 24h).
        try:
            await asyncio.get_running_loop().run_in_executor(
                maintenance_executor(), cleanup_old_spill_files
            )
        except Exception:  # pragma: no cover — defensive
            logger.debug("spill cleanup failed at startup", exc_info=True)
        # And the folders a server named in its temp folder, copied there whole.
        from kiro_crew.mcp_gateway import temp_result_copy  # lazy: no new facade name

        try:
            await asyncio.get_running_loop().run_in_executor(
                maintenance_executor(), temp_result_copy.cleanup_spill_copy_folders
            )
        except Exception:  # pragma: no cover — defensive
            logger.debug("copied-folder cleanup failed at startup", exc_info=True)
        logger.info(
            "gatewayd listening socket=%s max_backends=%d idle_timeout=%ds",
            socket_path,
            max_backends,
            idle_timeout_secs,
        )

        # Idle sweeper — wakes every ``idle_timeout_secs / 4`` (bounded to
        # 500 ms minimum) and evicts any backend whose stubs have all detached
        # and whose ``last_used_at`` is past the deadline.
        sweep_interval = max(0.5, float(idle_timeout_secs) / 4.0)
        sweeper = asyncio.create_task(
            _idle_sweeper(
                pool,
                idle_timeout_secs,
                sweep_interval,
                stop_event,
                keep_alive_servers=frozenset(keep_alive_servers),
            ),
            name="mcp-gateway-idle-sweeper",
        )

        # Backend temp containment: reclaim per-process temp dirs
        # whose owner is dead AND whose content is idle (see backend_tmp --
        # deletion deliberately lives ONLY here, never on a shutdown path,
        # because a launcher's exit is not proof its process tree is gone).
        # First pass at task start (same boot posture as the spool sweep),
        # then hourly; offloaded and best-effort.
        tmp_sweeper = asyncio.create_task(_backend_tmp_sweeper(), name="mcp-gateway-tmp-sweeper")

        # Socket-liveness self-exit: the daemon is its own session/group
        # leader, so a launcher that dies without signalling it (pytest
        # teardown is the common case) leaves it resident forever — and the
        # tracked-PID and orphan sweeps both exclude gateway entrypoints by
        # design. The one unreachability signal observable from inside is the
        # listening socket path this daemon created: once it is gone, no stub
        # can ever connect again. Armed HERE, only after ``transport.serve``
        # bound the endpoint — before bind, an absent path is a startup race,
        # not unreachability. POSIX-only: a Windows named pipe has no
        # directory entry to observe.
        if not IS_WINDOWS:
            socket_liveness = asyncio.create_task(
                _socket_liveness_sweeper(socket_path, sweep_interval, stop_event),
                name="mcp-gateway-socket-liveness",
            )

        # Owner-liveness self-exit: this daemon exists to serve ONE gateway
        # process -- the one that spawned it -- and has no business outliving
        # it. Its socket is spawned ``start_new_session=True`` so a SIGKILLed
        # gateway never signals it, and the next gateway to start then found
        # a healthy daemon on the socket and ADOPTED it: a daemon running the
        # code of a checkout two days old, pooling backends that spoke a
        # control-frame shape the new gateway did not read. Watching the
        # owner's PID (with its start time, so a recycled PID is not mistaken
        # for the owner) closes that: the owner dying takes the daemon down the
        # same graceful path SIGTERM takes. Not armed when no owner was named
        # (an operator running the module by hand).
        if owner_pid > 0:
            owner_liveness = asyncio.create_task(
                _owner_liveness_sweeper(
                    owner_pid, baseline, owner_gone, _OWNER_LIVENESS_INTERVAL_SECS, stop_event
                ),
                name="mcp-gateway-owner-liveness",
            )

        # Zombie diagnostic: probes
        # ``server.is_serving()`` every 30 s and dumps a post-mortem JSONL on
        # divergence. Costs ~0 in the healthy case; captures the cause of
        # accept-loop death on the first zombie event.
        diagnostic = asyncio.create_task(
            _zombie_diagnostic(server, pool, connections, stop_event),
            name="mcp-gateway-zombie-diagnostic",
        )

        # Per-backend heartbeat sweep: recycle gone/wedged
        # backends and feed the circuit breaker. First sweep fires one interval
        # after startup.
        heartbeat = asyncio.create_task(
            _heartbeat_sweeper(pool, _HEARTBEAT_SWEEP_INTERVAL_SECS, stop_event),
            name="mcp-gateway-heartbeat-sweeper",
        )
        # <socket>.backends, rewritten as the pool gains or loses a backend so a
        # daemon that dies undrained leaves a record naming every backend it held.
        record_writer = asyncio.create_task(
            _backend_record_writer(
                pool, backend_record.record_path(socket_path), _HEARTBEAT_SWEEP_INTERVAL_SECS
            ),
            name="mcp-gateway-backend-record-writer",
        )

        # Telemetry consent: nothing else in this daemon calls get_recorder() on a
        # timer, and the observable gauges export from the reader's own thread,
        # so without this an idle daemon would keep exporting after
        # ``telemetry.enabled`` is turned off.
        consent_sweeper = asyncio.create_task(
            _telemetry_consent_sweeper(_CONSENT_SWEEP_SECS, stop_event),
            name="mcp-gateway-telemetry-consent",
        )

        # Warm-pool prewarming (optional): persist observed hot keys and keep the
        # hottest backends warm. All prewarm tasks are background tasks created
        # AFTER the socket is listening, so none delays the daemon becoming
        # reachable. Disabled (hot_keys is None) => no prewarm task is created and
        # the record/IO paths are no-ops. The three triggers that keep the warm set
        # ready -- startup, the top-up sweeper and a credential rotation -- all run
        # ``prewarmer``'s one idempotent pass.
        if hot_keys is not None:
            flush_sweeper = asyncio.create_task(
                _hot_keys_flush_sweeper(hot_keys, _HOT_KEYS_FLUSH_INTERVAL_SECS, stop_event),
                name="mcp-gateway-hot-keys-flush",
            )
            topup_sweeper = asyncio.create_task(
                _prewarm_topup_sweeper(
                    prewarmer.schedule, _PREWARM_TOPUP_INTERVAL_SECS, stop_event
                ),
                name="mcp-gateway-prewarm-topup",
            )
            # (a) Warm once at startup -- initial=True loads persisted hot keys.
            prewarmer.schedule(initial=True)

        # Credential-rotation drain: on a content change of any watched
        # credential file, drain ALL pooled backends (blue-green cutover) so
        # they respawn with the fresh credential, then re-warm. Watcher tasks
        # exist ONLY when the caller supplied watch paths — the public default
        # (no paths) creates no task and the run flow is byte-identical.
        async def _on_credential_change() -> None:
            await _drain_and_rewarm_on_credential_change(pool, prewarmer.schedule)

        for cred_path in credential_watch_paths or []:
            credential_watchers.append(
                asyncio.create_task(
                    credwatch.watch_credential(
                        cred_path,
                        _CREDENTIAL_WATCH_INTERVAL_SECS,
                        stop_event,
                        _on_credential_change,
                        logger,
                    ),
                    name="mcp-gateway-credential-watcher",
                )
            )

        await stop_event.wait()
    finally:
        logger.info("gatewayd shutting down (connections=%d)", len(connections))
        # Admission closes FIRST: every queued spawn is failed with
        # SpawnGateClosed (its stub gets a capacity rejection and can retry
        # against the next daemon), every initialize watcher is cancelled
        # (releasing its permit as neutral) and every host charge is dropped.
        # Doing this before the accept loop stops means no waiter is admitted
        # into a spawn that the pool teardown below would immediately reap.
        fabric = runtime_fabric_on()
        if fabric:
            # The HTTP front takes no new work either. Marked before the gate closes, so a
            # connect the closed gate meets is left for the next daemon, not refused.
            from kiro_crew.mcp_gateway import gatewayd_fabric  # noqa: PLC0415 -- on only

            await gatewayd_fabric.begin_stop()
        with contextlib.suppress(Exception):
            await admission.close()
        # Stop accepting first, but do NOT await wait_closed() yet: since
        # Python 3.12 it waits for every accepted connection to finish, so
        # awaiting it here would block for as long as any stub stayed
        # connected -- the drain and cancel below are what let it return.
        if server is not None:
            server.close()

        # Phase 1: let outstanding CLIENT WORK finish. The wait condition is
        # deliberately "some backend still owes a response", NOT "the connection
        # set is empty". A pooled stub's bridge connection is long-lived and
        # never self-closes, so the old ``while connections`` form burned the
        # entire window on every restart that had attached stubs — and because
        # the supervisor's grace period was shorter than this window, gatewayd
        # was SIGKILLed mid-drain and never reached ``pool.shutdown_all()``.
        # ``outstanding_work`` covers all three stages a response can sit in
        # (awaiting the backend, mid-MCP-Apps delivery, queued for the stub
        # writer), so a completed-but-undelivered reply still holds the drain
        # open. An idle bridge owes nothing and is cancelled in Phase 2 below.
        if connections or (fabric and gatewayd_fabric.calls_in_flight()):
            drain_deadline = time.monotonic() + _SHUTDOWN_DRAIN_SECS
            while time.monotonic() < drain_deadline and _has_outstanding_work(pool):
                await asyncio.sleep(0.05)
        if fabric:
            await gatewayd_fabric.stop()

        # Phase 2: cancel whatever is still in-flight.
        for task in list(connections):
            task.cancel()
        if connections:
            await asyncio.gather(*connections, return_exceptions=True)
        connections.clear()

        # Now that nothing is holding a connection open, the server can finish
        # closing. Suppressed: a teardown-time error here is not worth failing
        # a shutdown that has already stopped serving.
        if server is not None:
            with contextlib.suppress(Exception):
                await server.wait_closed()

        for background in (
            sweeper,
            tmp_sweeper,
            socket_liveness,
            owner_liveness,
            diagnostic,
            heartbeat,
            record_writer,
            consent_sweeper,
            topup_sweeper,
            *credential_watchers,
        ):
            await _retire_task(background)
        credential_watchers.clear()
        if fabric:
            gatewayd_fabric.drop_record_target(pool)

        # Cancel any in-flight warm passes (startup / top-up / credential-triggered)
        # so a slow handshake cannot stall shutdown.
        await prewarmer.cancel_all()

        await _retire_task(flush_sweeper)
        # Retired like the sweepers: an interrupted reap leaves its
        # ``.reaping`` file in place, and the next boot picks it up again.
        await _retire_task(boot_reap)

        # Final flush so the last observation window isn't lost on a clean
        # shutdown. Off the loop; best-effort (we're tearing down anyway).
        if hot_keys is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(hot_keys.flush)

        await pool.shutdown_all(timeout=POOL_SHUTDOWN_SECS)
        mcp_gateway_gauges.unbind_pool(pool)
        # On, a copy's scope still live after its bounded stop keeps it, for the next reap.
        if not (
            fabric and await gatewayd_fabric.finish_scope_stops(socket_path, _COPY_SCOPE_STOPS_SECS)
        ):
            # Clean shutdown drained every backend; drop the out-of-band reap list
            # so a supervising manager never killpg's now-dead pids.
            with contextlib.suppress(OSError):
                Path(f"{socket_path}.backends").unlink()

        # Only tear down the endpoint WE bound. On the EADDRINUSE path a foreign
        # live daemon already owns it (server stays None, transport.remove_stale
        # deliberately refused to remove the live socket) — tearing down here
        # would delete the running daemon's socket and send every stub to
        # per-session fallback. Mirror the ``server.close()`` guard above.
        if server is not None:
            transport.teardown(socket_path)
        # Release the singleton lock (the OS also releases it on process
        # death; this is the clean-path release).
        with contextlib.suppress(OSError):
            await asyncio.to_thread(transport.release_singleton_lock, lock_fd)
        logger.info("gatewayd stopped")


async def _retire_task(task: Optional["asyncio.Task[Any]"]) -> None:
    """Cancel one of ``run_gatewayd``'s background tasks and wait for it to end."""
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


async def _acquire_backend(
    pool: BackendPool,
    pool_key: PoolKey,
    resolver: TargetResolver,
    *,
    exclusive_stub_uuid: str = "",
    declaring_agent: str = "",
    admission: Optional[Admission] = None,
    wait_deadline: Optional[float] = None,
    on_queued: Optional[OnQueued] = None,
    prewarm: bool = False,
    priority: StartPriority = StartPriority.BACKGROUND,
    per_chat: Any = None,
    queue_session: Optional[Callable[[], str]] = None,
) -> tuple[Backend, bool]:
    """Return ``(backend, was_spawned)`` for ``pool_key`` — spawning one via
    the resolver if absent.

    ``was_spawned`` is ``True`` iff THIS call created a new subprocess. It is
    set under the per-key create lock, so callers can gate a spawn-only SEL
    audit on it without a racy ``pool.get()`` pre-check.

    ``exclusive_stub_uuid`` non-empty routes to a backend private to that
    connection (no reuse, no pool capacity budget, released when the
    connection ends); ``was_spawned`` is then always ``True``.

    ``declaring_agent`` is the agent the daemon resolved for this connection
    (``connection._declaring_agent``), not the bare name its Register carries.
    It is NOT part of pool identity -- it never reaches ``pool_key`` -- and is
    used for exactly one thing: selecting the declared-env sidecar of a
    connection-PRIVATE backend, the one read that returns rotating secrets
    unfiltered (``launch._declared_env_for_private_backend``). A shared spawn
    ignores it, because a shared backend has no single declaring agent and
    forwards only the non-secret env every coherent sidecar agrees on. Empty
    (a stub that names no agent) forwards nothing, which is fail-closed.

    ``admission`` (``None`` = ungated, the shape unit tests use) is the
    daemon's :class:`Admission`. With it, a REAL spawn takes, in this order and
    inside the per-key spawn lock after the breaker check: a spawn-gate permit
    (FIFO, bounded by ``wait_deadline`` on the monotonic clock, ``on_queued``
    called every keepalive tick while waiting), a host-budget charge, and -- for
    a pooled backend -- a resident pool slot. Each is released in reverse on any
    failure before the fork.

    ``queue_session`` answers the asking connection's
    :func:`~kiro_crew.mcp_gateway.hashing.queue_session_digest`, which names this
    spawn in the gate snapshot's ``waiting`` list while it queues (see
    :class:`QueueTag`); ``None`` names no session.

    The GATE comes before the budget because the gate waits: a queued waiter
    holding a charge would bill the host for a process that does not exist, and
    a queue could exhaust the budget on an idle host.

    After the fork the charge is released when the process is reaped and the
    permit after the first ``initialize``, except under ``prewarm``, where the
    permit settles at once (no one initialises a warm backend until a stub
    attaches).

    A Kiro Crew control-plane backend first waits, inside the same
    ``wait_deadline``, for the port its gateway announces
    (:func:`_await_owner_port`); the prewarm pass skips such a key until the port
    is known. Its spawn is
    bound to the port current after the gate's wait, records it as
    ``Backend.owner_port``, and no control-plane backend bound to another port
    is handed out (:func:`bound_to_owner_port`): the pool refuses a pooled one,
    and a private one is discarded and spawned again.

    Raises :class:`_TargetUnknown` when the resolver has no target for the
    server (a clean rejection, not a crash), worded by
    :func:`_target_unknown_reason`; :class:`HostBudgetExhausted`,
    :class:`SpawnGateTimeout`, :class:`SpawnGateClosed` and
    :class:`PoolAtCapacity` from the three admission steps;
    :class:`OwnerPortUnproven` when the owner's port is still unknown at the
    deadline, or when it changed during every attempt
    to spawn a private backend.

    ``per_chat`` (a ``per_chat_copy.PerChatLaunch``) starts a chat's own copy: the approved
    command in the chat engine's environment, wrap and scope and the session's folder.
    """
    await _await_owner_port(
        pool_key, admission=admission, deadline=wait_deadline, on_queued=on_queued
    )
    approval_snapshot = await asyncio.to_thread(launch_approval.load_approvals)
    target = await _resolve_target_off_loop(resolver, pool_key, approval_snapshot)
    if target is None:
        raise _TargetUnknown(_target_unknown_reason(pool_key))
    command, args, env, work_dir = target
    if runtime_fabric_on() and per_chat is not None:
        work_dir = per_chat.work_dir  # a per-chat copy runs in its session's folder

    was_spawned = False
    label = pool_key.human_readable()
    if prewarm:
        charge_kind = "prewarm"
    elif exclusive_stub_uuid:
        charge_kind = "exclusive"
    else:
        charge_kind = "pooled"

    async def _spawn() -> Backend:
        # Runs only when the pool creates a new backend (guarded by the
        # per-key create lock), so this flag reports a real spawn 1:1.
        nonlocal was_spawned
        was_spawned = True
        # --- admission: permit -> budget -> resident slot, nothing forked yet ---
        # The permit is FIRST because the wait lives there: a charge taken before
        # it would price a process that does not exist for the whole wait, and a
        # queue deep enough exhausts the ceiling with an idle host. The two steps
        # after it answer immediately, so they are read against the host as it is
        # when the fork is about to happen. See this function's docstring.
        charge: Optional[HostCharge] = None
        permit: Optional[Permit] = None
        slot: Any = None
        if admission is not None:
            permit = await admission.gate.acquire(
                label=label,
                server=(pool_key.server_name, pool_key.command_args_hash),
                deadline=wait_deadline,
                on_queued=on_queued,
                priority=priority,
                tag=(
                    QueueTag(server=pool_key.server_name, session=queue_session)
                    if queue_session is not None
                    else QueueTag(server=pool_key.server_name)
                ),
            )
            try:
                charge = admission.budget.reserve(label=label, kind=charge_kind)
                if not exclusive_stub_uuid:
                    slot = await pool.reserve_resident_slot(pool_key)
            except BaseException:
                if charge is not None:
                    charge.release()
                # Our own ceilings, not the host's verdict on a fork: neutral, the
                # same outcome a resident-slot refusal has always recorded.
                permit.settle(OUTCOME_NEUTRAL)
                permit.release()
                raise
        try:
            backend = await _spawn_admitted()
        except BaseException as exc:
            # Strictly the reverse of the acquisition above: the permit is
            # released LAST because releasing it admits the next waiter, which
            # reserves the budget the line before has just given back.
            if slot is not None:
                slot.release()
            if charge is not None:
                charge.release()
            if permit is not None:
                # A fork the OS refused is what congestion looks like from
                # here; a cancellation or any other failure teaches nothing.
                # Refused for want of memory, processes or files, it is the
                # host's whichever pool asked.
                if isinstance(exc, OSError) and not isinstance(exc, asyncio.CancelledError):
                    permit.settle(OUTCOME_FAILURE, host_pressure=exc.errno in _PRESSURE_ERRNOS)
                else:
                    permit.settle(OUTCOME_NEUTRAL)
                permit.release()
            raise
        if admission is not None and charge is not None and permit is not None:
            admission.track_process(charge, backend.process.wait)
            admission.track_initialize(
                pool_key,
                init_done=backend._init_done_event,
                outcome=lambda: (backend._init_state, backend._dead_reason),
                process_exited=backend.process.wait,
            )
            if prewarm:
                permit.settle(OUTCOME_NEUTRAL)
                permit.release()
            else:
                admission.gate.watch_initialize(
                    permit,
                    init_done=backend._init_done_event,
                    init_state=lambda: backend._init_state,
                    init_refused=lambda: backend._init_refused,
                    process_exited=backend.process.wait,
                    timeout=min(backend.initialize_timeout_secs, SPAWN_PERMIT_INIT_WINDOW_SECS),
                    deadline=backend.initialize_timeout_secs,
                )
        return backend

    async def _spawn_admitted() -> Backend:
        spawn_env = dict(env)
        if runtime_fabric_on():
            from kiro_crew.mcp_gateway import gatewayd_fabric  # noqa: PLC0415 -- on only

            if per_chat is not None:
                spawn_env = gatewayd_fabric.copy_env(per_chat)
        owner_port = 0
        # Cold-spawn only (never per request), and entirely off the event loop:
        # the flag check reads config and the sidecar read touches the
        # filesystem, either of which would stall gateway traffic and heartbeat
        # processing if done inline after a config invalidation.
        # A private backend's reader is bound to THIS connection's declaring
        # agent, because it is the one that returns rotating secrets: it must
        # open the sidecar this stub's own agent declared and no other. The
        # shared reader takes no agent at all -- it forwards only the non-secret
        # env, which every sidecar coherent with this key agrees on.
        declared_env_reader = (
            functools.partial(_declared_env_for_private_backend, declaring_agent=declaring_agent)
            if exclusive_stub_uuid
            else _declared_env_to_forward
        )
        declared = dict(
            await asyncio.to_thread(
                _call_with_approval_snapshot,
                declared_env_reader,
                pool_key,
                approval_snapshot,
            )
        )
        # The spawned launch's env identity for ``mcp_call_meta``: the approval's
        # fingerprint of the declared env this spawn applies, taken from the same
        # read, before the ``PATH`` and temp handling below.
        launch_env_hash = launch_approval.env_fingerprint(declared)
        # What policy judges the process by is the launch as it was declared: below, its
        # ``PATH`` leaves this mapping, and ``resolve_once_resolver`` has already put
        # ``node`` in place of a package it prefetched.
        judged_env = declared
        declared_path_key = spec_path_key(declared)
        if declared_path_key is not None:
            declared_path = await asyncio.to_thread(
                mcp_search_path,
                declared[declared_path_key],
            )
            # The declared VALUE carries the operator's pin; the variable a
            # child reads is the one the daemon already carries (``PATH`` on
            # POSIX, where ``Path`` is a distinct variable). Writing under the
            # spec's spelling would leave a POSIX backend with no PATH at all.
            declared = {key: value for key, value in declared.items() if key.upper() != "PATH"}
            spawn_env[spec_path_key(spawn_env) or "PATH"] = declared_path
        accepted_temp_keys: tuple[str, ...] = ()
        if declared:
            # A ``secret://`` temp has no path until resolution. Classifying
            # the raw reference can both misjudge URI text as a local path and
            # echo a hostile secret name into this warning. Keep its canonical
            # key provisionally declared; ``spawn_backend`` classifies the
            # resolved value and masks it through ``secret_env_keys``.
            secret_temp_keys = {
                key.upper()
                for key, value in declared.items()
                if key.upper() in CANONICAL_TEMP_KEYS and value.startswith(SECRET_URI_PREFIX)
            }
            checkable_declared = {
                key: value
                for key, value in declared.items()
                if not (key.upper() in CANONICAL_TEMP_KEYS and value.startswith(SECRET_URI_PREFIX))
            }
            accepted_checked, refused, failure = await asyncio.to_thread(
                classify_declared_temp_env,
                checkable_declared,
            )
            accepted_set = set(accepted_checked) | secret_temp_keys
            accepted_temp_keys = tuple(key for key in CANONICAL_TEMP_KEYS if key in accepted_set)
            if refused and runtime_fabric_on() and per_chat is not None:
                accepted_temp_keys = ()
                declared = gatewayd_fabric.copy_temp_refused(
                    pool_key, refused, failure, declared, logger, redact
                )
            elif refused:
                accepted_temp_keys = ()
                logger.warning(
                    "MCP gateway backend [%s]: ignoring spec-declared %s — %s; "
                    "spawning with the managed temp instead",
                    pool_key.server_name,
                    format_declared_temp_refusals(refused, redactor=redact),
                    "; ".join(
                        declared_temp_refusal_reasons(
                            refused,
                            failure,
                            redactor=redact,
                        )
                    ),
                )
                declared = {
                    key: value
                    for key, value in declared.items()
                    if key.upper() not in CANONICAL_TEMP_KEYS
                }
                spawn_env = {
                    key: value
                    for key, value in spawn_env.items()
                    if key.upper() not in CANONICAL_TEMP_KEYS
                }
            elif accepted_temp_keys:
                declared_temp_values = {
                    key.upper(): value
                    for key, value in declared.items()
                    if key.upper() in accepted_temp_keys
                }
                declared = {
                    key: value
                    for key, value in declared.items()
                    if key.upper() not in CANONICAL_TEMP_KEYS
                }
                declared.update(declared_temp_values)
            # Declared env wins over the daemon's inherited value: the
            # operator wrote it in the agent spec for this server. Safe to
            # let it win because every key here is in the PoolKey, so no
            # co-tenant of this backend declared a different value.
            spawn_env.update(declared)
            logger.info(
                "forwarding %d declared env key(s) to backend %s: %s",
                len(declared),
                pool_key.server_name,
                # Key NAMES only. A private backend forwards secret-bearing keys
                # too, so no value may reach the log.
                ", ".join(sorted(declared)),
            )
        # Resolve secret:// URIs in env values — ephemeral, in-memory only.
        # The sidecar on disk retains the raw URI template; resolution happens
        # at spawn time so values are always fresh from the vault.
        if runtime_fabric_on() and per_chat is not None:
            _secret_keys = gatewayd_fabric.refuse_copy_secrets(pool_key, spawn_env, _TargetUnknown)
        else:
            spawn_env, _secret_keys = await asyncio.to_thread(
                resolve_secret_uris,
                spawn_env,
                Path(_config_dir()),
            )
        if pool_key.server_name in CONTROL_PLANE_BACKENDS:
            # Bound again after the gate's wait: the owner may have announced a
            # new port since resolution, and the respawn after a ``reusable``
            # refusal must not repeat the old one. This bind runs after the
            # declared merge so a spec-declared port cannot replace the proven one.
            owner_port = bind_control_plane_to_owner(spawn_env, pool_key.server_name)
        # Decided BEFORE the child exists, from the command about to be exec'd
        # plus the env and cwd it will run in, and never again: the connection
        # handler reads this flag to decide whether the session token may ride
        # in the caller block. The order is the guarantee: the verdict reads
        # the child's final env and fixed local root before foreign code can
        # run. Off the loop: the check imports ``kiro_crew.agent``, reads config
        # and stats the filesystem, and a cold spawn must not stall gateway
        # traffic or heartbeats.
        denial: list[str] = []
        control_plane = await asyncio.to_thread(
            _spawns_own_control_plane,
            pool_key.server_name,
            command,
            list(args),
            env=spawn_env,
            work_dir=work_dir,
            denial=denial,
        )
        if control_plane:
            # Defense in depth after the verdict: the fence above already
            # rejects declared launcher-control variables and checks the fixed
            # CWD or launcher directory without relying on interpreter-version
            # rules. Control planes only: a third-party backend may rely on the
            # interpreter's default ``sys.path[0]``.
            spawn_env["PYTHONSAFEPATH"] = "1"
            # Per-user site-packages runs code at interpreter startup through
            # its ``.pth`` entries, under any filename -- so inspecting it for a
            # foreign ``kiro_crew`` cannot see a startup hook. Disabling it
            # removes the whole surface, and is safe precisely when nothing
            # legitimate is there to lose: a ``--user`` install keeps user-site
            # enabled because that is where its own package lives, which the
            # fence has already matched against this process's.
            if not _user_site_holds_our_package():
                spawn_env["PYTHONNOUSERSITE"] = "1"
        # Kiro Crew's own UTF-8 pinning, applied after the verdict for every
        # pooled backend. The classifier must see every launcher-injection
        # namespace removed, so these Python keys cannot be present earlier
        # without every control plane denying its own token; and the child must
        # still build its stdio from UTF-8 rather than a Windows ANSI codepage or
        # a hostile inherited encoding. The one constant keeps this site and the
        # gateway's own process environment in step.
        if per_chat is None or not runtime_fabric_on():
            spawn_env.update(_UTF8_PROCESS_ENV)
        # The gate above may have queued this spawn. Re-read the operator's
        # approval at the last await before fork, then resolve the same PoolKey
        # again so both its environment identity and the exact command remain
        # approved. A revoked or changed launch takes the ordinary no-target path.
        fresh_approval_snapshot = await asyncio.to_thread(launch_approval.load_approvals)
        # Read on both sides of the re-resolve: ``replace-targets`` can write a new
        # mapping during any await here, and this backend is judged as what it runs.
        launch_declared = declared_launch(pool_key, command, args)
        fresh_target = await _resolve_target_off_loop(
            resolver,
            pool_key,
            fresh_approval_snapshot,
        )
        if (
            fresh_target is None
            or fresh_target[:2] != (command, args)
            or declared_launch(pool_key, command, args) != launch_declared
        ):
            raise _TargetUnknown(f"target approval changed for server {pool_key.server_name!r}")
        # The backend starts in the freshly resolved cwd. The daemon's work dir is
        # pinned in its env for its whole life (``manager.BACKEND_WORK_DIR_ENV``),
        # so this is the same directory the verdict above judged.
        # The ssh-agent socket decision is re-judged here too: a grant withdrawn, or
        # a path refused, while this spawn queued must not reach the child. A
        # socket that became available meanwhile is left out, as first decided.
        offered = env.get("SSH_AUTH_SOCK")
        if offered is not None and fresh_target[2].get("SSH_AUTH_SOCK") != offered:
            raise _TargetUnknown(
                f"ssh-agent socket decision changed for server {pool_key.server_name!r}"
            )
        if runtime_fabric_on() and per_chat is not None:
            fresh_target = (*fresh_target[:3], work_dir)  # the copy's session folder
        # Resolved before the child exists: an await after the spawn could be
        # cancelled and leave a process nothing registered or reaps.
        configured_folders = await asyncio.to_thread(
            _scope_hooks.launch_folders, list(args), fresh_target[3]
        )
        governed_as = await asyncio.to_thread(
            shared_server,
            pool_key.server_name,
            *launch_declared,
            judged_env,
        )
        try:
            backend = await spawn_backend(
                pool_key=pool_key,
                command=command,
                args=list(args),
                env=spawn_env,
                work_dir=fresh_target[3],
                per_chat=per_chat,
                # Containment yields only to temp keys cleared by the shared rule.
                # ``spawn_backend`` checks them again after secret resolution, so a
                # path hidden behind ``secret://`` cannot bypass the runtime check.
                declared_temp_keys=accepted_temp_keys,
                secret_env_keys=tuple(_secret_keys),
                # The keys this server's own declaration sets: a channel token it
                # names is kept, one only inherited from the daemon is dropped.
                declared_env_keys=tuple(declared),
                # The positive attestation, not the reserved name, keeps the
                # direct exec (``backend._sandboxed_backend_argv``).
                managed_control_plane=control_plane,
                **(
                    {"initialize_timeout_secs": admission.initialize_timeout_for(pool_key)}
                    if admission is not None
                    else {}
                ),
            )
        except BackendSandboxRefused as exc:
            # Answered as a missing target, so the stub runs the server per chat
            # inside that chat's sandbox (``stub_link.target_unknown``).
            raise _TargetUnknown(
                f"{TARGET_UNKNOWN_REASON} {pool_key.server_name!r}: {exc}"
            ) from exc
        # Security note: resolved secrets exist ONLY in the local spawn_env
        # dict passed to the child via Popen(env=...).  They are NEVER written
        # to the parent's os.environ, so /proc/<gateway_pid>/environ cannot
        # leak them — the /proc concern is architecturally moot.  The pop
        # below is defense-in-depth: it removes the plaintext from the
        # parent's Python heap once the child has inherited it at exec.
        for _sk in _secret_keys:
            spawn_env.pop(_sk, None)
        backend.control_plane = control_plane
        backend.control_plane_denial = denial[0] if not control_plane and denial else ""
        # The folders the server was configured with stay in its roots once the
        # gateway answers them (``backend_caller_scope``).
        _scope_hooks.note_launch(backend, configured_folders)
        backend.owner_port = owner_port
        backend.launch_env_hash = launch_env_hash
        backend.governed_as = governed_as
        if runtime_fabric_on():
            env_keys = [*spawn_env, *_secret_keys]
            gatewayd_fabric.note_launch(backend, per_chat, [command, *args], env_keys)
        # Start the stdout pump immediately so replies to the first
        # forwarded message can route back. The task is owned by the
        # Backend and cancelled at shutdown().
        backend._stdout_task = asyncio.create_task(
            backend.run_stdout_pump(),
            name=f"mcp-gateway-backend-stdout-{backend.pid}",
        )
        return backend

    if exclusive_stub_uuid:
        # The pooled branch's ``reusable`` check, for a private backend: one bound
        # to a port the owner has since replaced is discarded and spawned again
        # (``_spawn_admitted`` binds each attempt to the port current then), with
        # the same bound ``get_or_create`` puts on its own respawns. A refusal is
        # never the first answer: a stub that gets ``capacity`` on
        # ``ensure_backend`` serves that error for the rest of its life.
        for _attempt in range(_MAX_SPAWN_DRAIN_RETRIES + 1):
            backend = await pool.acquire_exclusive(pool_key, exclusive_stub_uuid, _spawn)
            if bound_to_owner_port(backend):
                return backend, was_spawned
            logger.info(
                "mcp-gateway: private backend pid=%s for %s was bound to owner port %d, "
                "now %d; discarding it and spawning again",
                backend.pid,
                label,
                backend.owner_port,
                _OWNER_PORT,
            )
            await pool.release_exclusive(exclusive_stub_uuid)
            # Pool ownership makes daemon shutdown join this reap if acquisition is cancelled.
            reap = pool.spawn_shutdown(backend)
            with contextlib.suppress(Exception):
                await asyncio.shield(reap)
        # Capacity-classed, never a fallback: the stub's own exec would run the
        # control-plane server inside the session's sandbox.
        raise OwnerPortUnproven(
            f"{pool_key.server_name!r}: the owner port changed during every spawn"
        )

    backend = await pool.get_or_create(pool_key, _spawn, reusable=bound_to_owner_port)
    return backend, was_spawned


def _compose_telemetry_provider() -> object:
    """The edition's telemetry provider for this daemon (see ``_prepare_telemetry``)."""
    from kiro_crew.platform.bootstrap import compose_telemetry_provider

    return compose_telemetry_provider(KiroCrewConfig.load())


class _NoDestinations:
    """Telemetry provider stand-in while the edition's is not composed: no egress."""

    def otlp_destinations(self, cfg: object) -> tuple:
        return ()


def _provider_before_composition() -> object:
    """The provider the startup build uses: the context's when one resolves.

    A standalone host resolves the lazy default context here, so its configured
    ``telemetry.otlp_endpoint`` is live from the first build exactly as before. A
    non-standalone host has no context in this process and gets no destinations
    until :func:`_compose_and_apply` lands, without logging a failure for it.
    """
    from kiro_crew.platform.context import PlatformCompositionError, current_context

    try:
        return current_context().telemetry
    except PlatformCompositionError:
        return _NoDestinations()


def _compose_and_apply() -> None:
    """Compose the edition provider OFF the startup path, then route egress to it.

    Runs on its own daemon thread. Composing builds the edition's whole context
    (admission gate, plugin load, its providers), which can take as long as the
    edition needs, so nothing on gatewayd's boot path or event loop waits for it.
    Only when composition adds a destination the startup build lacked is the
    recorder dropped and rebuilt (``shutdown`` flushes the old one to the local
    sink; the rebuild runs on the provider's own worker thread). Counters and
    histograms recorded before that swap stay local; the pool gauges are read
    live, so they lose nothing.
    """
    from kiro_crew.metrics import provider as metrics_provider

    try:
        cfg = KiroCrewConfig.load().telemetry
        had_egress = metrics_provider.otlp_egress_active(cfg)
        composed = _compose_telemetry_provider()
    except Exception:
        logger.warning(
            "gatewayd telemetry provider unavailable; OTLP egress disabled (local-only)",
            exc_info=True,
        )
        # A later rebuild (a consent or telemetry config change) retries.
        metrics_provider.use_telemetry_provider(_compose_telemetry_provider)
        return
    metrics_provider.use_telemetry_provider(lambda: composed)
    try:
        if not had_egress and metrics_provider.otlp_egress_active(cfg):
            metrics_provider.shutdown()
            metrics_provider.get_recorder()  # schedules the rebuild off this thread
    except Exception:
        logger.warning("gatewayd telemetry rebuild failed", exc_info=True)


def _prepare_telemetry() -> None:
    """Build this daemon's recorder now, and send its metrics where the edition's go.

    gatewayd never boots the platform, so on a non-standalone profile
    ``current_context()`` raises, and a recorder resolving destinations through it
    builds local-only: every metric the daemon emits (backend acquire, lazy load,
    warm pool, its process gauges) stays in the local sink.

    The first build runs HERE, before the event loop starts, so the pool gauges
    exist from startup rather than from the first metric call. It composes
    nothing: a consenting host then composes ONLY the edition's telemetry
    provider on a background thread (:func:`_compose_and_apply`), installing no
    context, so no other ``current_context()`` reader here changes and a slow
    edition never delays the daemon. An off-consent host composes nothing; if it
    opts in later, the provider's off-loop rebuild composes lazily. Best-effort:
    a failure costs telemetry, never the daemon.
    """
    try:
        from kiro_crew.metrics import provider as metrics_provider

        # Before the first build, so every resource this daemon exports carries
        # kirocrew.process.role=gatewayd and its kirocrew.process.* gauges can be
        # told apart from the main process's without a join.
        metrics_provider.mark_gatewayd_process()
        metrics_provider.use_telemetry_provider(_provider_before_composition)
        recorder = metrics_provider.get_recorder()
        if recorder.enabled:
            threading.Thread(
                target=_compose_and_apply, name="gatewayd-telemetry-compose", daemon=True
            ).start()
        else:
            metrics_provider.use_telemetry_provider(_compose_telemetry_provider)
    except Exception:
        logger.warning("gatewayd telemetry setup failed; metrics disabled", exc_info=True)


def main() -> None:
    """Sync entry point for ``python -m kiro_crew.mcp_gateway.gatewayd``."""
    from kiro_crew.inherited_signal_ignores import release_inherited_ignores

    # The daemon starts every backend: a SIGTERM ignore it inherited must not reach them.
    release_inherited_ignores()
    # Resolve (and, on first launch of an upgraded install, MIGRATE) the data home
    # NOW — synchronously, on the main thread, before the event loop starts below.
    # This is a SEPARATE process entrypoint from cli.main() (the MCP-gateway daemon
    # is spawned directly as ``python -m kiro_crew.mcp_gateway.gatewayd``), so its
    # migration cache starts empty; without this, the first config_dir() would fire
    # lazily on the event loop (e.g. via _zombie_diagnostic_path() or the pool's
    # cfg_dir lookup) and the blocking legacy→~/.kiro/crew migration (copytree +
    # os.walk under a file lock) would freeze the loop and could trip the stall
    # watchdog (no-blocking-call-on-event-loop). Idempotent + process-cached, so
    # every later config_dir() is a cheap lookup; a fresh install with no legacy
    # home just creates the directory.
    from kiro_crew.config.paths import ensure_data_home
    from kiro_crew.config.validation import prime_extension_config_keys

    ensure_data_home()
    # Before the first config load (telemetry reads it next): validation only
    # reads the app and plugin key snapshot, so an unprimed one warns about
    # every top-level section a plugin owns. Synchronous, so off the loop.
    prime_extension_config_keys()
    _prepare_telemetry()
    # The gateway's PATH part, for the launch approval fold. Taken out of the
    # env so no backend inherits it.
    from kiro_crew.mcp_gateway.hashing import GATEWAY_PATH_ENV, pin_gateway_path

    pin_gateway_path(os.environ.pop(GATEWAY_PATH_ENV, None))
    # The gateway's registered MCP dirs, for a backend that declares ``env.PATH``:
    # gatewayd composes no platform, so they arrive only from the manager.
    adopt_registered_path_dirs(os.environ.pop(REGISTERED_PATH_DIRS_ENV, None))
    # The gateway's -OO launch decision for its chat servers, so the spawn check
    # here expects the argv the gateway wrote into the specs.
    from kiro_crew import opt2_pycache

    opt2_pycache.adopt_launch_decision(os.environ.pop(opt2_pycache.LAUNCH_ENV, None))
    # The in-sandbox marker is the launcher's, for processes it confined. An
    # inherited copy here would make every backend wrap a no-op passthrough
    # (``sandbox_wrap``: "already inside a Kiro Crew sandbox"), so shared
    # backends would start outside any sandbox. Dropped, as ``cli.main`` and
    # ``mcp_entry`` drop it: a daemon that really runs inside one then fails
    # the nested wrap and refuses the share (per chat), the closed side.
    os.environ.pop("KIROCREW_SANDBOX_ACTIVE", None)
    os.environ.pop("KIROCREW_SANDBOX_LEVEL", None)
    try:
        # Windows: every spawn on this loop builds its child off-loop.
        rc = asyncio.run(_amain(), loop_factory=gateway_loop_factory())
    except KeyboardInterrupt:
        rc = 0
    sys.exit(rc)


if __name__ == "__main__":
    # ``python -m`` executes this file as ``__main__``, a module object beside the
    # one ``import kiro_crew.mcp_gateway.gatewayd`` creates. The owners under
    # ``daemon`` find the facade by that import name, so the running module is
    # registered under it first: the daemon keeps ONE facade namespace -- the one
    # its own ``run_gatewayd`` writes and its owners read -- and never imports a
    # second copy of this file.
    sys.modules[_FACADE] = sys.modules[__name__]
    main()
