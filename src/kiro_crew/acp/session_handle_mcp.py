"""The session's MCP servers.

The launch roster the liveness oracle attributes a tool by, the servers the silence timer
reads as network servers, the init drain, the readiness wait, OAuth and sign-in offers,
and the failed-server reattempt.

Each function here whose first parameter is ``self`` is an ``AcpSessionHandle`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_mcp_launches``, ``_mcp_network_servers``, ``_mcp_network_urls``,
``_mcp_pre_registered``, ``_mcp_reattempt_counts``, ``_mcp_reattempt_dropped``,
``_mcp_reattempt_phase``, ``_mcp_reattempt_waiting``, ``_mcp_seen_starting``,
``_mcp_sign_in_completed``, ``_mcp_sign_in_ask``, ``_mcp_sign_in_asked``, ``_mcp_sign_in_dropped``,
``_mcp_sign_in_kept_apart``, ``_mcp_sign_in_needed``, ``_mcp_wire_servers``,
``_mcp_sign_in_probed``, ``_mcp_sign_in_probes``, ``_mcp_sign_in_spent``,
``_mcp_sign_in_wanted``, ``_oauth_emitted_servers``, ``_pending_oauth_requests``.

Instance fields read: ``_mcp_report``, ``_queue``, ``_runtime``, ``_session_id``,
``_session_key``, ``_watchdog``.

The lists cover the ``self``-first functions only; ``_take_asked_sign_ins`` takes the
handle as ``handle`` and writes fields through it too.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew import platform_compat
from kiro_crew.acp import mcp_spawn_gate_read as gate_read
from kiro_crew.acp._dispatch import classify_notification, classify_tool_call
from kiro_crew.acp.client import _is_safe_oauth_url
from kiro_crew.acp.kas_mcp_lazy_sign_in import REPLACES_LINK
from kiro_crew.acp.mcp_connect_progress import McpConnectProgress
from kiro_crew.acp.mcp_reattempt import MAX_ATTEMPTS as REATTEMPT_MAX
from kiro_crew.acp.mcp_reattempt import (
    MCP_NOT_CONNECTED,
    is_recoverable_auth_failure,
    is_refused_sign_in,
    is_sse_fallback_failure,
    is_sse_passing_failure,
    is_start_timeout_failure,
    mcp_pre_registered,
)
from kiro_crew.acp.mcp_report_bound import blocked_on
from kiro_crew.acp.mcp_session_report import (
    BUCKET_CAP,
    NAME_CAP,
    STATUS_CAP,
    KasMcpReadiness,
    McpSessionReport,
    sanitize_sink_text,
)
from kiro_crew.acp.oauth_offline import with_google_offline_access
from kiro_crew.acp.session_handle_runtime_contract import (
    AcpRequestTimeout,
    AcpRuntimeDead,
    AcpRuntimeError,
)
from kiro_crew.acp.stale_compaction import consume_stale_compaction_status
from kiro_crew.acp.transport_errors import is_auth_failure_output
from kiro_crew.acp.types import (
    EVENT_MCP_SERVER_INIT_FAILURE,
    METHOD_KAS_MCP_GOVERNANCE_DISABLED,
    METHOD_KAS_MCP_STATUS,
    JsonRpcMessage,
)
from kiro_crew.config.paths import kiro_home
from kiro_crew.kas_watch_census import WatchedTree, describe, heavy_trees

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

#: The session handle's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.session_handle")


# Bounds on one session's MCP launch roster (``mcp_launch_roster``), applied where
# it is RETAINED. The population is the session's MCP servers, which the session
# report already bounds by ``BUCKET_CAP`` servers and ``NAME_CAP`` name length, so
# the roster shares those two. The argv bounds are this structure's own: a real
# launch is a command and a few dozen arguments at most, and an entry past them is
# refused whole, never truncated, because a truncated argv matches a different
# process (or none) and attribution must not rest on it.
_LAUNCH_MAX_ARGS = 64
_LAUNCH_MAX_TOKEN = 4096
# One argv per source naming the server (the agent spec, the wire array), with
# room for a wire array that names a server twice.
_LAUNCHES_PER_SERVER = 4


def _launch_argv(entry: Mapping[str, Any]) -> tuple[str, ...] | None:
    """``(command, *args)`` for one stdio server entry, or None.

    None for a remote (``url``) server, which has no process, and for an entry
    whose launch cannot be predicted: no command, or ``args`` that is not a list
    of strings (the host could not start it as written either).
    """
    command = entry.get("command")
    if not isinstance(command, str) or not command.strip():
        return None
    args = entry.get("args", ())
    if args is None:
        args = ()
    if not isinstance(args, (list, tuple)) or not all(isinstance(a, str) for a in args):
        return None
    return (command, *args)


def mcp_launch_roster(
    spec: object, wire_servers: object
) -> tuple[dict[str, tuple[tuple[str, ...], ...]], int]:
    """One session's :data:`~kiro_crew.acp.liveness.LaunchRoster`, and how many
    stdio entries it refused for a bound. Pure, and never raises.

    *spec* is the agent spec the session runs (its ``mcpServers`` map is what the
    host mounts natively); *wire_servers* is the ``mcpServers`` array the session
    sent. Either may be None or malformed, which contributes nothing. An entry is
    refused whole -- no name, no argv kept -- when its name is past ``NAME_CAP``,
    its argv past :data:`_LAUNCH_MAX_ARGS` arguments or :data:`_LAUNCH_MAX_TOKEN`
    characters in any one string, its server past ``BUCKET_CAP`` servers, or its
    launch past :data:`_LAUNCHES_PER_SERVER` for that server. A refused server is
    simply not found by the scan, which keeps its full window.
    """
    roster: dict[str, list[tuple[str, ...]]] = {}
    refused = 0

    def _add(name: object, entry: object) -> None:
        nonlocal refused
        if not isinstance(name, str) or not name or not isinstance(entry, Mapping):
            return
        argv = _launch_argv(entry)
        if argv is None:
            return
        oversized = len(argv) > _LAUNCH_MAX_ARGS + 1 or any(
            len(token) > _LAUNCH_MAX_TOKEN for token in argv
        )
        known = roster.get(name)
        if not oversized and known is not None and argv in known:
            return
        if (
            oversized
            or len(name) > NAME_CAP
            or (known is None and len(roster) >= BUCKET_CAP)
            or (known is not None and len(known) >= _LAUNCHES_PER_SERVER)
        ):
            refused += 1
            return
        roster.setdefault(name, []).append(argv)

    try:
        servers = spec.get("mcpServers") if isinstance(spec, Mapping) else None
        if isinstance(servers, Mapping):
            for name, entry in servers.items():
                _add(name, entry)
        if isinstance(wire_servers, (list, tuple)):
            for element in wire_servers:
                if isinstance(element, Mapping):
                    _add(element.get("name"), element)
    except Exception:
        logger.debug("MCP launch roster unreadable", exc_info=True)
        return {}, 0
    return {name: tuple(argvs) for name, argvs in roster.items()}, refused


def mcp_network_urls(spec: object, wire_servers: object) -> dict[str, str]:
    """The ``url`` each of one session's MCP servers was declared with, by name. Pure, never raises.

    Read from the same two sources as :func:`mcp_launch_roster`, the wire entry
    winning. A server is a network server only when no source declares it as a
    stdio ``command``, so a name both ways keeps the longer stdio bound of the
    per-call silence timer (``acp.tool_silence``) and is never probed for a
    sign-in. Bounded like the roster: at most ``BUCKET_CAP`` names of at most
    ``NAME_CAP`` characters; a url past :data:`_LAUNCH_MAX_TOKEN` characters is
    kept as ``""``, so its server stays a network server and is never probed.
    """
    url_named: dict[str, str] = {}
    stdio_named: set[str] = set()

    def _add(name: object, entry: object) -> None:
        if not isinstance(name, str) or not name or len(name) > NAME_CAP:
            return
        if not isinstance(entry, Mapping):
            return
        url = entry.get("url")
        if isinstance(url, str) and url:
            if name in url_named or len(url_named) < BUCKET_CAP:
                url_named[name] = url if len(url) <= _LAUNCH_MAX_TOKEN else ""
        elif _launch_argv(entry) is not None:
            stdio_named.add(name)

    try:
        servers = spec.get("mcpServers") if isinstance(spec, Mapping) else None
        if isinstance(servers, Mapping):
            for name, entry in servers.items():
                _add(name, entry)
        if isinstance(wire_servers, (list, tuple)):
            for element in wire_servers:
                if isinstance(element, Mapping):
                    _add(element.get("name"), element)
    except Exception:
        logger.debug("MCP network servers unreadable", exc_info=True)
        return {}
    return {name: url for name, url in url_named.items() if name not in stdio_named}


def mcp_network_servers(spec: object, wire_servers: object) -> frozenset[str]:
    """The names of one session's MCP servers declared with a ``url`` (:func:`mcp_network_urls`)."""
    return frozenset(mcp_network_urls(spec, wire_servers))


# MCP-server-init drain (parity with AcpClient._drain_notifications): after
# set_mode, briefly consume the session queue so MCP-init/oauth/config frames
# are processed before the first prompt, instead of racing into the first turn.
_MCP_DRAIN_DURATION = 1.0
_MCP_DRAIN_IDLE_EXIT = 0.25
# Hard ceiling while NO MCP server has reported yet. The idle shortcut is only
# meaningful once reporting has begun — before the first registration frame,
# queue silence just means the server is still booting (an npx-based stdio
# server spends seconds on npm resolution plus a Node boot before emitting
# anything), so the drain keeps waiting up to this ceiling instead. Sized to
# cover a realistic npx cold start (npm resolve + Node boot, observed 1-6s)
# while bounding the cost for a session whose agent config has no MCP servers
# at all — the one case that pays the full ceiling, since nothing ever arms
# the idle exit, unless the caller knows no server can report (a runtime
# declared MCP-free, or one whose process switched MCP off for a tool-less
# agent) and passes a zero ceiling. Sessions with fast servers are unaffected: their registration
# frames are staged during session/new and arm the idle exit immediately.
_MCP_DRAIN_NO_REPORT_CEILING = 6.0
# Notification actions that count as "an MCP server reported in" for the
# drain's arming logic. OAuth requests count: a server that asks for OAuth has
# booted and reached its auth step, which is the same liveness signal.
_MCP_DRAIN_REPORT_ACTIONS = frozenset(
    {
        "mcp_server_initialized",
        "mcp_server_init_failure",
        "mcp_oauth_request",
    }
)
_SENTINEL = object()

#: How long a declared-governed start waits before it may start without Crew's
#: managed servers: the same bound the init drain gives a first report.
GOVERNED_SETTLE_SECS = 6.0
#: Shared cap on the best-effort wait for mounted servers outside the required
#: barrier (:func:`wait_mounted_mcp`). Measured: the GitHub Connection bridge
#: reports 1.4-1.9 s after the first prompt would otherwise go out.
MOUNTED_MCP_WAIT_SECS = 5.0
#: Failure text on the MCP report for a managed server a governed start skipped.
GOVERNED_DROP_REASON = (
    "not started by the host: registry mode is on and a governed MCP profile drops "
    "Crew's servers. This session runs without it."
)
#: The same record where the host said, before the drop, that its governance read
#: failed and it turned MCP off (``GOVERNANCE_API_FAILURE_REASON``): a miss that a
#: new session may not repeat, so the session's notice says that and not "registry".
GOVERNANCE_UNREAD_DROP_REASON = (
    "not started by the host: it could not read the organization's MCP settings and "
    "turned MCP off. This session runs without it."
)
#: The pending state a managed server re-attempted after a start timeout reads as
#: in the readiness barrier until the host shows it acting on the reset.
STATE_REATTEMPTING = "re-attempting"
#: How far past its budget the managed-readiness barrier may wait while the
#: host's MCP connect queue keeps moving (:class:`_QueueWait`). Four times the
#: engine's default per-server connect timeout (60 s): enough for every connect
#: slot to turn over four times behind slow agent servers. Bounded so the
#: subagent startup watchdog (``subagent_parts.manager._startup_deadline``)
#: still outlives a start that spends its whole session/new budget plus this
#: wait, at the default and at the 900 s maximum budget alike.
QUEUE_EXTENSION_SECS = 240.0


def _remote_flat_launches(self: AcpSessionHandle) -> dict[str, tuple[tuple[str, ...], ...]] | None:
    """The launch roster declared to the oracle's socket scan, or None while
    the ``remote_flat`` window is off.

    None reads as undeclared, so with ``watchdog.remote_flat_probe_secs`` at
    0 the oracle never tags ``remote_flat`` and the evidence, the metric
    bucket and the window all stay as they were. Read per call, so a config
    reload that turns the key on or off takes effect on the next probe.
    """
    if self._watchdog.remote_flat_probe_secs <= 0:
        return None
    return self._mcp_launches


def _mcp_attribution_launches(
    self: AcpSessionHandle,
) -> dict[str, tuple[tuple[str, ...], ...]]:
    """The launch roster the oracle reads to sample only the in-flight tool's
    own MCP server, with no ``remote_flat`` gate.

    Read per call, like :func:`_remote_flat_launches`, so a resumed session's
    re-declared servers govern the next probe.
    """
    return self._mcp_launches


def record_mcp_launches(self: AcpSessionHandle, spec: Any, wire_servers: Any) -> None:
    """Record how this session launched its stdio MCP servers, and which are network ones.

    *spec* is the agent spec the session runs and *wire_servers* the final
    ``mcpServers`` array it sent; both were already read by the runtime, so
    this is in-memory, synchronous and never raises. Replaces any earlier
    roster: ``session/load`` re-declares the session's servers. Entries the
    roster refuses for a bound are counted and logged once per recording, so
    a server missing from the scan is never silent.
    """
    try:
        roster, refused = mcp_launch_roster(spec, wire_servers)
    except Exception:
        logger.debug("session %s: MCP launch roster not recorded", self._session_id, exc_info=True)
        roster, refused = {}, 0
    self._mcp_launches = roster
    self._mcp_wire_servers = list(wire_servers) if isinstance(wire_servers, list) else []
    self._mcp_network_urls = mcp_network_urls(spec, wire_servers)
    self._mcp_network_servers = frozenset(self._mcp_network_urls)
    self._mcp_pre_registered = mcp_pre_registered(spec, wire_servers, self._mcp_network_urls)
    if refused:
        logger.warning(
            "session %s: %d MCP server launch(es) past the roster bounds are not "
            "recorded; the remote_flat window cannot attribute a call to them",
            self._session_id,
            refused,
        )


def queued_frame_count(self: AcpSessionHandle) -> int:
    """How many frames are waiting on this session's queue right now.

    For a caller that has to decide which frames predate a request it is
    about to send: read this first, then send. The answer is only meaningful
    at that instant, which is why it is the caller's to take rather than
    something ``drain_init`` re-derives later.
    """
    return self._queue.qsize()


def _owns_mcp_frame(self: AcpSessionHandle, msg: JsonRpcMessage) -> bool:
    """Whether *msg* names THIS session as the server registration's owner.

    The one spelling of MCP-frame ownership on the shared runtime, used by
    both the raw-report path and the events that feed the live one, so the
    two cannot answer it differently.

    A POSITIVE test, deliberately: the runtime's ``fanout_no_owner`` marks a
    sessionless frame only once more than one queue is registered, because
    its original consumer (the subagent idle-stall clock) is right to treat
    a lone session as the sole owner of whatever arrives. This view is not —
    it publishes server names and failure reasons as "what THIS session
    mounted", so a co-tenant that emits a sessionless frame before it has
    registered its own queue would otherwise have its servers attributed
    here. Requiring the frame to name us refuses that regardless of how many
    queues exist, and it stays correct when a third transport arrives.
    """
    params = msg.params if isinstance(msg.params, dict) else {}
    return bool(self._session_id) and params.get("sessionId") == self._session_id


def _accept_oauth_request(self: AcpSessionHandle, msg: JsonRpcMessage) -> dict[str, str] | None:
    """Validate and deduplicate one MCP OAuth notification."""
    params = msg.params if isinstance(msg.params, dict) else {}
    server_name = str(params.get("serverName") or params.get("name") or "")
    oauth_url = with_google_offline_access(str(params.get("oauthUrl") or params.get("url") or ""))
    if not _is_safe_oauth_url(oauth_url):
        if oauth_url:
            logger.warning(
                "ACP: refusing unsafe MCP OAuth URL for %s",
                server_name or "(unknown)",
            )
        return None
    if not server_name:
        logger.warning("ACP: dropping MCP OAuth request with empty serverName")
        return None
    # A KAS mid-session link that replaces the one shown (kas_mcp_lazy_sign_in) passes.
    if server_name in self._oauth_emitted_servers and params.get(REPLACES_LINK) is not True:
        logger.debug("ACP: dropping duplicate MCP OAuth request for %s", server_name)
        return None
    self._oauth_emitted_servers.add(server_name)
    return {"serverName": server_name, "oauthUrl": oauth_url}


def pop_pending_oauth_requests(self: AcpSessionHandle) -> list[dict[str, str]]:
    """Drain OAuth requests captured while this session initialized."""
    pending = list(self._pending_oauth_requests)
    self._pending_oauth_requests.clear()
    return pending


def mcp_session_report(self: AcpSessionHandle) -> McpSessionReport:
    """This session's MCP registration report — parity with AcpClient.

    Does NOT drain: the report is the session's standing answer to "which
    servers actually started here". An unreported server means *not
    reported*, never *not mounted*.
    """
    return self._mcp_report


async def wait_mcp_ready(
    self: AcpSessionHandle,
    required: tuple[str, ...],
    timeout: float,
    *,
    stale_report_frames: int = 0,
    tool_policy: dict[str, Any] | None = None,
    injected: frozenset[str] = frozenset(),
    governed: bool = False,
    policy_hidden: frozenset[str] = frozenset(),
) -> None:
    """Wait for KAS's active managed roster and catalog, or fail before prompting.

    ``injected`` is the subset of ``required`` that travelled in the request's
    own ``mcpServers`` array, and ``policy_hidden`` the subset that lists no tool
    for this agent; see :class:`KasMcpReadiness`.

    *governed* means the operator declared registry mode. Then at
    :data:`GOVERNED_SETTLE_SECS`, and again at the deadline, if every pending
    server is one the host never named (:attr:`KasMcpReadiness.never_reported`),
    the session starts: each such server is recorded failed with
    :data:`GOVERNED_DROP_REASON`. ``kas_agents`` already logs the drop when it
    projects the agent, so nothing more is logged here. A server the host did name keeps the
    full *timeout*, so a cold server still connecting is not cut short. Every
    other guard is unchanged: a failed, disabled, auth-failed or provenance-less
    server still raises, a foreign same-named entry or a server still connecting
    still times out at the deadline, and runtime death still raises.

    A server the host's own snapshot lists as dropped by its MCP registry
    (:attr:`KasMcpReadiness.registry_filtered`) is decided at once, with no
    wait: governed, the session starts as soon as every pending server is such a
    drop; undeclared, the start fails at once naming the servers and the
    setting, instead of spending *timeout* on servers that cannot come.

    A required server that failed only because its start ran out of time is
    re-attempted once on the same deadline (:func:`_reattempt_timed_out_start`)
    before its failure ends the start.

    The deadline moves while a queue ahead of the pending servers moves: the
    host's connect queue, or, for servers launched as broker stubs, the MCP
    gateway daemon's spawn gate (:class:`_QueueWait`).

    A ``_kiro/mcp/governance_disabled`` for this session with reason
    :data:`GOVERNANCE_API_FAILURE_REASON` says the host turned MCP off after
    its governance read failed. Undeclared, it arms a checkpoint
    :data:`GOVERNED_SETTLE_SECS` later: if by then the host has named none of
    the required servers for this session, the start fails, in words a person
    can act on. Any status entry or tag for a required server before then (the host re-read
    and mounted them) keeps the ordinary wait, so a start that would have
    succeeded still does. Governed, the registry checkpoint decides as before.

    Every deadline here is on :func:`platform_compat.awake_now`, so a host that
    slept mid-start does not read the sleep as time the servers had: the loop's
    own timer counts a sleep on Windows and wakes it early, and the wait then
    goes on for the awake time still left.
    """
    readiness = KasMcpReadiness(
        self._session_id, required, tool_policy, injected, policy_hidden=policy_hidden
    )
    self._mcp_report.include_configured(required)
    # Servers re-attempted after a start timeout, each mapped to whether a status
    # snapshot since the reset has shown it in a state other than failed.
    reattempted: dict[str, bool] = {}
    start = platform_compat.awake_now()
    wait = _QueueWait.begin(self, start, timeout, required)
    # The governed checkpoint: the first moment the never-named check may start
    # the session. Past it (or without a reason) only the deadline remains.
    checkpoint = (
        start + GOVERNED_SETTLE_SECS if governed and GOVERNED_SETTLE_SECS < timeout else None
    )
    stale = max(0, stale_report_frames)
    # Whether the host said it turned this session's MCP off on a failed
    # governance read. Undeclared only; it arms ``checkpoint`` once.
    governance_off = False
    # The same word from the host on a governed start, which goes on.
    unread = False
    # Set once the checkpoint passes with ``governance_off``: the start fails as
    # soon as the queue holds no unread frame and no required server was named.
    governance_due = False
    while readiness.pending:
        now = platform_compat.awake_now()
        if checkpoint is not None and now >= checkpoint:
            checkpoint = None
            if _record_dropped(self._mcp_report, readiness, governed, unread):
                return
            governance_due = governance_off
        if governance_due and self._queue.empty():
            # Frames already queued are read first: one may name a server, or
            # be the runtime-death marker.
            if not readiness.seen:
                logger.info("Session %s: MCP off on a failed governance read", self._session_id)
                raise KasGovernanceOffError(_governance_off_message())
            governance_due = False
        remaining = (checkpoint if checkpoint is not None else wait.deadline) - now
        if checkpoint is None and remaining <= 0:
            if _record_dropped(self._mcp_report, readiness, governed, unread):
                return
            if await wait.extend(readiness, now, self._session_id):
                continue
            raise _readiness_timeout(readiness, wait)
        try:
            msg = await asyncio.wait_for(self._queue.get(), max(0.0, remaining))
        except asyncio.TimeoutError as exc:
            now = platform_compat.awake_now()
            if now < (checkpoint if checkpoint is not None else wait.deadline):
                # The loop's timer counted a sleep: wait out the awake time left.
                continue
            # The wait itself ends the stage it was bounded by, so the loop never
            # re-waits on a clock that has not moved.
            stage_was_checkpoint = checkpoint is not None
            checkpoint = None
            if _record_dropped(self._mcp_report, readiness, governed, unread):
                return
            if stage_was_checkpoint:
                governance_due = governance_off
                continue
            if await wait.extend(readiness, now, self._session_id):
                continue
            raise _readiness_timeout(readiness, wait) from exc
        if msg is None:
            self._queue.put_nowait(None)
            raise AcpRuntimeDead("Runtime exited while waiting for managed MCP readiness")
        dropped_compaction = consume_stale_compaction_status(self, msg)
        try:
            # Config/OAuth side effects also belong to external servers and
            # pre-mode frames. They must not become readiness requirements.
            self._apply_init_notification(msg, classify_notification(msg))
        except Exception:
            logger.debug("error processing init notification", exc_info=True)
        # Before the stale-frame skip: governance_disabled is session-scoped,
        # not roster-scoped, so a pre-switch count must not swallow it either.
        # Governed, the registry checkpoint keeps deciding, as for a registry
        # drop: a declared install starts without Crew's servers, and the drop
        # it records then says the read failed.
        if not governance_off and _governance_api_failure(self._session_id, msg):
            if governed:
                # shortcut: a word that arrives after the drop was recorded is not
                # read, so that start's notice names the registry; read it later if
                # a host is seen to send it that late.
                unread = True
            else:
                governance_off = True
                checkpoint = min(platform_compat.awake_now() + GOVERNED_SETTLE_SECS, wait.deadline)
        if stale:
            stale -= 1
            continue
        if dropped_compaction:
            continue
        readiness.record(msg)
        _hold_reattempted(readiness, reattempted)
        while readiness.failure:
            if not _reattempt_timed_out_start(self, readiness, reattempted):
                failure = readiness.failure
                heavy: list[WatchedTree] = []
                if sys.platform == "darwin" and _is_spawn_ebadf(failure):
                    # macOS kqueue keeps one descriptor per watched entry. Keep the
                    # bounded filesystem walk off the event loop and off other hosts.
                    heavy = await asyncio.to_thread(_heavy_watched_trees, self)
                raise AcpRuntimeError(
                    f"KAS managed MCP initialization failed: {failure}"
                    + _missing_cwd_hint(self, failure)
                    + _spawn_ebadf_hint(failure, heavy)
                )
        if readiness.registry_filtered:
            # The host said its registry dropped these: no wait makes them start.
            if governed:
                if readiness.all_pending_filtered:
                    _record_drops(
                        self._mcp_report,
                        readiness.pending_names,
                        GOVERNANCE_UNREAD_DROP_REASON if unread else GOVERNED_DROP_REASON,
                    )
                    return
            else:
                raise AcpRuntimeError(_registry_filtered_message(readiness))


#: The ``_kiro/mcp/governance_disabled`` reason that can end an undeclared
#: readiness wait early. ``api_failure`` means the host's governance READ
#: failed and it fail-closed MCP, a transient miss rather than a policy;
#: ``admin_disabled`` is a real verdict and stays on the ordinary path.
GOVERNANCE_API_FAILURE_REASON = "api_failure"


def _governance_api_failure(session_id: str, msg: JsonRpcMessage) -> bool:
    """Whether *msg* says the host fail-closed *session_id*'s MCP on a failed governance read."""
    params = msg.params if isinstance(msg.params, dict) else {}
    return (
        msg.id is None
        and msg.is_method(METHOD_KAS_MCP_GOVERNANCE_DISABLED)
        and params.get("sessionId") == session_id
        and params.get("reason") == GOVERNANCE_API_FAILURE_REASON
    )


class KasGovernanceOffError(AcpRuntimeError):
    """The host turned MCP off for this session after its governance read failed.

    ``transient = True`` because a new start re-reads governance, so the retry
    layer (``acp_error_is_transient``) tries again, as it does for a readiness
    timeout (:class:`AcpRequestTimeout`).
    """

    transient = True
    new_start_reads_again = False


def _governance_off_message() -> str:
    return (
        "This chat could not start: Kiro could not read your organization's MCP "
        "settings, so the tools this chat needs were turned off. Check that this "
        "machine is online and that your Kiro sign-in or API key still works, then send "
        "again. If it still fails, ask your organization's admin to check its MCP settings."
    )


def _reattempt_timed_out_start(
    handle: AcpSessionHandle, readiness: KasMcpReadiness, reattempted: dict[str, bool]
) -> bool:
    """Re-attempt the failing required server once if its start only ran out of time.

    A cold start behind a restart can miss the gateway's first-``initialize``
    deadline or the host's own connect timeout, and either leaves a ``failed``
    status entry whose ``errorMessage`` reads as a timeout
    (:func:`~kiro_crew.acp.mcp_reattempt.is_start_timeout_failure`). The
    runtime's ``_kiro/mcp/resetServer`` re-attempt (``begin_mcp_reattempt``)
    connects it again while this barrier keeps waiting on the same deadline.

    False, sending nothing, for any other failure state or reason, for a server
    this barrier already re-attempted, and on a host without the reset request;
    the runtime's own refusal (a sign-in holds the slot, the session is not
    registered) answers False too. The caller then fails the start.
    """
    name = readiness.failed_name
    if (
        not name
        or name in reattempted
        or readiness.states.get(name) != "failed"
        or not is_start_timeout_failure(readiness.errors.get(name))
        or not handle._session_id
    ):
        return False
    # Read with getattr: a handle built without its runtime has no re-attempt.
    runtime = getattr(handle, "_runtime", None)
    begin = getattr(runtime, "begin_mcp_reattempt", None)
    if begin is None or getattr(runtime, "reattempts_mcp_servers", False) is not True:
        return False
    if not begin(handle._session_id, name):
        return False
    reattempted[name] = False
    readiness.states[name] = STATE_REATTEMPTING
    logger.info(
        "KAS managed MCP server %s on %s timed out starting; re-attempting it once",
        sanitize_sink_text(name, NAME_CAP),
        handle._session_id,
    )
    return True


def _hold_reattempted(readiness: KasMcpReadiness, reattempted: dict[str, bool]) -> None:
    """Read a re-attempted server's failure as pending until the host acts on the reset.

    The reset goes out in the background, so a status snapshot the host sent
    before it processed the reset still lists the old failure. Until a snapshot
    lists the server in any other state (``connecting``, as the reset starts
    it), a ``failed`` entry is that stale one and reads as
    :data:`STATE_REATTEMPTING`, and so does a snapshot that does not list the
    server, which says nothing about the reset. From then on a ``failed`` entry
    is the re-attempt's own result and ends the start.
    """
    for name, acted_on in reattempted.items():
        if acted_on:
            continue
        state = readiness.states.get(name)
        if state in (None, "failed", STATE_REATTEMPTING):
            readiness.states[name] = STATE_REATTEMPTING
        elif state is not None:
            reattempted[name] = True


def _missing_cwd_hint(handle: AcpSessionHandle, failure: str) -> str:
    """Name a missing session cwd behind a ``spawn ... ENOENT`` readiness failure.

    A process spawn reports a cwd that does not exist as ENOENT on the COMMAND,
    so the failure names a binary that is usually present. When the session's
    bound cwd is gone, say so; otherwise add nothing.
    """
    if "ENOENT" not in failure:
        return ""
    cwd = getattr(handle, "_bound_cwd", "") or ""
    try:
        if not cwd or os.path.isdir(cwd):
            return ""
    except (OSError, ValueError):
        return ""
    return (
        f" (the session cwd {cwd} does not exist; a spawn reports a missing cwd"
        " as ENOENT on the command, so the named binary may be present)"
    )


def _is_spawn_ebadf(failure: str) -> bool:
    return "spawn EBADF" in failure


def _heavy_watched_trees(handle: AcpSessionHandle) -> list[WatchedTree]:
    """macOS KAS-watched trees, home and cwd, large enough to exhaust descriptors."""
    if sys.platform != "darwin":
        return []
    from kiro_crew.config.paths import kiro_agents_dir

    kiro_dirs = [kiro_home()]
    cwd = getattr(handle, "_bound_cwd", "") or ""
    if cwd:
        kiro_dirs.append(Path(cwd) / ".kiro")
    try:
        return heavy_trees(kiro_dirs, janitor_agents_dir=kiro_agents_dir())
    except (OSError, ValueError):
        return []


def _spawn_ebadf_hint(failure: str, heavy: list[WatchedTree]) -> str:
    """Give the way forward for a ``spawn EBADF`` readiness failure, or nothing.

    On macOS, kqueue holds one descriptor per watched entry. When a watched
    directory holds the person's own files (*heavy*, largest first), only moving
    unrelated contents or a named nested directory out helps: a restart starts
    the same watch again. A watched root itself remains in place because it can
    contain active Kiro settings. Numbered copies of Crew-owned specs are
    excluded only in the directory the boot janitor reclaims. On other platforms,
    and when no person's directory is known to be heavy, retain the general
    restart advice without asserting the macOS descriptor diagnosis.
    """
    if not _is_spawn_ebadf(failure):
        return ""
    if sys.platform == "darwin" and heavy:
        tree = heavy[0]
        if tree.heaviest == tree.path:
            remedy = (
                f" inspect {tree.path} and move only unrelated files inside it out of .kiro;"
                " never move the watched directory itself, then start a new chat"
            )
        else:
            remedy = f" move {tree.heaviest} out of .kiro, then start a new chat"
        return (
            f". {describe(tree)}, and it keeps one descriptor per watched file;"
            f"{remedy} (a restart does not help)"
        )
    return ". Restart Kiro Crew, then try again."


def _record_dropped(
    report: McpSessionReport, readiness: KasMcpReadiness, governed: bool, unread: bool = False
) -> bool:
    """On a governed start, record the never-named servers dropped; False otherwise.

    *unread*: the host said its governance read failed, which the record then names.
    """
    absent = readiness.never_reported if governed else ()
    if not absent:
        return False
    _record_drops(report, absent, GOVERNANCE_UNREAD_DROP_REASON if unread else GOVERNED_DROP_REASON)
    return True


def _record_drops(
    report: McpSessionReport, absent: tuple[str, ...], reason: str = GOVERNED_DROP_REASON
) -> None:
    """Record *absent* failed with *reason*, unless it has reported.

    The only thing the barrier writes to the report. A server's own frames are
    folded as they arrive, ahead of this reader, so the servers that satisfied
    the barrier are in the report already, and one that reported while the
    barrier still read it as absent keeps what its frame said.
    """
    for name in absent:
        if not report.has_reported(name):
            # Kiro Crew's own finding, not a word from the host.
            report.record_event(EVENT_MCP_SERVER_INIT_FAILURE, name, reason, from_host=False)


def _registry_filtered_message(readiness: KasMcpReadiness) -> str:
    """The start failure for servers the host's MCP registry dropped, undeclared.

    The host named them itself, so this is a decided failure, not a timeout:
    the session is not started without them (registry mode is not declared),
    and the start budget is not spent waiting for servers that cannot come.
    """
    return (
        "KAS managed MCP initialization failed: "
        f"{readiness.filtered_detail}: filtered by this account's MCP registry. "
        "Crew's servers run under a registry only once registry mode is declared "
        "and the registry's catalog lists them (see the enterprise MCP governance "
        "guide). Declare it with `kirocrew config set agent.mcp_registry_mode true` "
        "and restart: KAS sessions then start, without Crew's servers until the "
        "catalog has them."
    )


def _readiness_timeout(readiness: KasMcpReadiness, wait: _QueueWait) -> AcpRequestTimeout:
    """The deadline error, pointing at the doctor when the host never named a server.

    A server the host never named at all is what a governed MCP profile produces
    when registry mode is not declared (a declared install starts instead, see
    :func:`_record_dropped`). Silence alone is not proof of
    that, so the start still fails; the message points at ``kirocrew doctor``,
    whose MCP Governance section checks the account's identity before it advises
    the setting, rather than advising a setting that withholds every agent-spec
    server.

    A *wait* that was extended already ran past the budget while a start queue
    ahead of it kept moving (:class:`_QueueWait`); when every server it still
    waits for is ``connecting``, the message names the setting that gives a large
    agent more time. Its ``gate_waiting`` is how many starts the MCP gateway's
    spawn gate still had queued at the barrier's last read of it; when it is above
    zero the message says that queue was still busy, rather than the host's.

    A pending server that same read found in the gate's queue is named with its
    place there, how many starts it was among and how long it had waited
    (:func:`~kiro_crew.acp.mcp_spawn_gate_read.waiting_detail`): near the front, a
    larger budget would have let it start; far back behind a gate that granted
    nothing, the budget is not what held it.
    """
    pending = gate_read.waiting_detail(readiness, wait.gate_places, wait.gate_waiting)
    message = f"KAS managed MCP readiness timed out after {wait.waited:g}s: {pending}"
    extended, gate_waiting = wait.extended, wait.gate_waiting
    if readiness.never_reported:
        message += (
            ". The host never reported these servers; run `kirocrew doctor` and read its "
            "MCP Governance section to see whether an admin MCP registry applies to this "
            "account."
        )
    elif extended and readiness.all_pending_connecting and gate_waiting > 0:
        message += (
            f". The MCP gateway was still starting servers a few at a time, with "
            f"{gate_waiting} start(s) waiting; an agent with many servers may need a larger "
            "`agent.session_start_timeout_secs`."
        )
    elif extended and readiness.all_pending_connecting:
        message += (
            ". The host was still connecting this session's MCP servers a few at a time; "
            "an agent with many servers may need a larger "
            "`agent.session_start_timeout_secs`."
        )
    timeout_error = AcpRequestTimeout(message)
    timeout_error.mcp_readiness_timeout = True
    return timeout_error


@dataclass
class _QueueWait:
    """The barrier's deadline, which moves while a start queue ahead of it moves.

    KAS connects a process's MCP servers a few at a time and reports a queued
    server as ``connecting`` (see :mod:`kiro_crew.acp.mcp_connect_progress`), so
    a required server can sit in the queue past the plain budget while the
    servers ahead of it settle. At the deadline, :meth:`extend` grants one more
    *timeout* window when every pending server is ``connecting`` and the
    runtime's :attr:`McpConnectProgress.epoch` moved since the last grant, never
    past ``start + timeout + QUEUE_EXTENSION_SECS``. Without a runtime that
    tracks progress, nothing is ever extended.

    A required server that launches as a broker stub can also wait in the MCP
    gateway daemon's spawn gate, behind starts of other host processes that this
    runtime never sees settle. For such a session the gate's counts are read at
    :meth:`begin`, off the barrier's path and tried twice
    (:mod:`kiro_crew.acp.mcp_spawn_gate_read`), and once at each deadline where the
    epoch did not move: a ``granted`` count that rose since the last read, with
    starts still queued, extends the wait the same way under the same ceiling.
    A read that fails or answers nothing is no movement. Each read that answers
    also keeps where this session's pending servers stood in the gate's queue, for
    the timeout message.
    """

    progress: McpConnectProgress | None
    start: float
    timeout: float
    deadline: float
    ceiling: float
    epoch: int
    extended: bool = False
    #: The baseline gate read started at :meth:`begin`; None when no required
    #: server goes through the daemon.
    gate_baseline: asyncio.Task[gate_read.GateRead | None] | None = None
    #: ``granted`` at the last successful gate read.
    gate_granted: int | None = None
    #: ``queued`` at the last successful gate read, for the timeout message.
    gate_waiting: int = 0
    #: The session key and required servers the gate's ``waiting`` list is
    #: searched for.
    session_key: str = ""
    required: tuple[str, ...] = ()
    #: Where the last gate read placed each of this session's required servers,
    #: for the timeout message; cleared with ``gate_waiting``.
    gate_places: dict[str, gate_read.GateWaiter] = field(default_factory=dict)

    @classmethod
    def begin(
        cls,
        handle: AcpSessionHandle,
        start: float,
        timeout: float,
        required: tuple[str, ...] = (),
    ) -> _QueueWait:
        runtime = getattr(handle, "_runtime", None)
        progress = getattr(runtime, "mcp_connect_progress", None)
        if not isinstance(progress, McpConnectProgress):
            progress = None
        baseline = None
        if progress is not None and gate_read.through_gateway(handle, required):
            baseline = gate_read.start_baseline()
        return cls(
            progress=progress,
            start=start,
            timeout=timeout,
            deadline=start + timeout,
            ceiling=start + timeout + QUEUE_EXTENSION_SECS,
            epoch=progress.epoch if progress is not None else 0,
            gate_baseline=baseline,
            session_key=getattr(handle, "_session_key", "") or "",
            required=required,
        )

    @property
    def waited(self) -> float:
        """Seconds the barrier allowed, for the timeout message."""
        return self.timeout if not self.extended else float(round(self.deadline - self.start))

    async def _gate_moved(self) -> bool:
        """Whether the spawn gate granted a start since the last read and still has waiters."""
        if self.gate_baseline is None:
            return False
        if self.gate_granted is None:
            first = await self.gate_baseline
            if first is None:
                return False
            self._saw(first)
        previous = self.gate_granted
        read = await gate_read.read_spawn_gate()
        if read is None:
            # The timeout message names the gate's queue only from a read that saw it.
            self.gate_waiting = 0
            self.gate_places = {}
            return False
        self._saw(read)
        # A daemon restart starts its count over; only a rise is a grant.
        return previous is not None and read.granted > previous and read.queued > 0

    def _saw(self, read: gate_read.GateRead) -> None:
        """Keep what *read* says, for the next comparison and the timeout message."""
        self.gate_granted, self.gate_waiting = read.granted, read.queued
        self.gate_places = read.places(self.session_key, self.required)

    async def extend(self, readiness: KasMcpReadiness, now: float, session_id: str | None) -> bool:
        """Move the deadline if a queue moved; False when the start should fail."""
        if self.progress is None or not readiness.all_pending_connecting or now >= self.ceiling:
            return False
        if self.progress.epoch != self.epoch:
            self.epoch = self.progress.epoch
            queue = "the host's MCP connect queue"
        elif await self._gate_moved():
            queue = "the MCP gateway's spawn gate"
        else:
            return False
        self.deadline = min(now + self.timeout, self.ceiling)
        self.extended = True
        logger.info(
            "KAS managed MCP readiness on %s: %s still queued while %s moves; "
            "waiting until +%.0fs",
            session_id,
            ", ".join(readiness.pending_names),
            queue,
            self.deadline - self.start,
        )
        return True


async def wait_for_declared_mcp(
    self: AcpSessionHandle, timeout: float, skip: tuple[str, ...] = ()
) -> tuple[str, ...]:
    """Hold until every server the agent spec declares has reported; never raises.

    For an unattended run, before its first prompt. ``drain_init`` stops a
    second after the first server reports, so a slow server can still be
    booting when the prompt goes out, and that turn runs without its tools.
    Nobody is there to notice or retry, so this keeps draining init frames
    (exactly as ``drain_init`` handles them) until each declared server has
    reported initialized, failed or awaiting authorization, or the host said it
    will not start it (disabled, dropped by its registry), or *timeout* seconds
    pass. A server in *skip* is not waited for. Returns the declared servers
    that are not ready, in spec order; empty when all are.
    """
    waited = tuple(name for name in self._mcp_report.declared if name not in skip)
    await _drain_until_reported(self, waited, timeout)
    return self._mcp_report.declared_not_ready()


async def wait_mounted_mcp(self: AcpSessionHandle, names: tuple[str, ...], timeout: float) -> None:
    """Best effort: hold the first prompt until each of *names* has settled, or *timeout*.

    For the servers outside the required barrier (Connections, user servers), so
    turn 1's catalog has their tools. A server the host already settled
    (disabled, dropped by a registry) ends the wait for it at once. Never fails
    the start: a server still starting at *timeout* is logged and the session
    starts without it. Runtime death still raises.
    """
    if await _drain_until_reported(self, names, timeout):
        raise AcpRuntimeDead("Runtime exited while waiting for mounted MCP servers")
    late = self._mcp_report.still_starting(names)
    if late:
        logger.info(
            "Session %s starts before MCP servers reported (%gs cap): %s",
            self._session_id,
            timeout,
            ", ".join(late),
        )


async def wait_own_app_servers(
    handle: AcpSessionHandle, names: tuple[str, ...], timeout: float
) -> None:
    """Best effort: hold a start for an app agent's own app servers, at most *timeout*.

    As :func:`wait_mounted_mcp`, on its own bound and with no log line. Never
    fails the start; runtime death still raises.
    """
    if await _drain_until_reported(handle, names, timeout):
        raise AcpRuntimeDead("Runtime exited while waiting for the app's own MCP servers")


#: Late servers the first-turn hold names in its log line; the rest are counted.
_LATE_NAMES_LOGGED = 8


def still_waited_for(report: McpSessionReport) -> tuple[str, ...]:
    """The servers this session's start skipped that are still starting.

    THE answer to "which servers is a first prompt told of, or does it wait
    for". It is the report's own test (``McpSessionReport.still_starting``) over
    the servers the start left to the turn, the same test the ``[MCP SERVERS]``
    block's still-starting row is made by. So a server in a settled state
    (connected, failed, needs a sign-in, disabled, dropped by a registry) is
    never waited for, and one still starting is in the row or the prompt holds.
    On a host that has reported nothing the row claims nothing and every
    skipped server is still waited for, as the start waited before. So is one
    the host does not list as starting once a list of the report left a name
    out (``left_out``): the row does not name it, so the prompt holds.
    """
    return report.still_starting(report.left_to_turn)


def turn_is_told(report: McpSessionReport, prompt_text: str) -> bool:
    """Whether *prompt_text* tells its turn of every server its session's start left to it.

    THE decision, made once, when the prompt is about to go out. True when the
    text carries the last built ``[MCP SERVERS]`` block (its mark) and that
    block spells out every server of :func:`still_waited_for` NOW. Not decided
    when the block was built: a server can go back to connecting in between,
    and a block that left it out then tells nothing. Never true when the start
    left more servers than the report tracks (``left_omitted``), or when a list
    of the report left a name out (``left_out``, a partial report): nothing can
    say those are named.
    """
    mark, named = report.turn_told
    return (
        bool(mark)
        and mark in prompt_text
        and not (report.left_omitted or report.left_out)
        and all(name in named for name in still_waited_for(report))
    )


async def hold_untold_first_turn(handle: AcpSessionHandle, prompt_text: str = "") -> None:
    """Before a turn is sent: the brief wait the session's start left to its first turn.

    A start a person waits on does not wait for the agent's own servers
    (``mcp_start_wait.first_prompt_brief_wait``), because the turn that follows
    names the ones still starting. Only a turn whose prompt carries them does
    (:func:`turn_is_told`, asked of *prompt_text* here, when the prompt is
    about to go out). Any other first turn waits here for them
    as its start did before that rule: at most :data:`MOUNTED_MCP_WAIT_SECS`,
    never failing the turn. A cancelled wait keeps the names, so the next turn
    waits.

    It reads NO frame off the session's queue. This is a live handle, and what
    sits there between turns is the turn's own drain to keep, answer or drop (a
    command's awaited response, a stranded permission request). The report is
    folded where a frame arrives, so the wait is on the report's own signal.

    shortcut: a runtime that dies during the wait is noticed when the cap runs
    out (five seconds at most), since its notice is a queue frame. Give the
    report a death signal if that delay is ever seen.
    """
    report = getattr(handle, "_mcp_report", None)
    names = getattr(report, "left_to_turn", ())
    if not isinstance(report, McpSessionReport) or not names:
        return
    if not turn_is_told(report, prompt_text):
        deadline = time.monotonic() + max(0.0, MOUNTED_MCP_WAIT_SECS)
        moved = report.moved = report.moved or asyncio.Event()
        while True:
            # Cleared before the read: a fold between the two cannot be missed,
            # because nothing awaits between them.
            moved.clear()
            remaining = deadline - time.monotonic()
            # Servers past what the report tracks can never be seen to report,
            # so with any of those the wait runs to its cap.
            if not (still_waited_for(report) or report.left_omitted) or remaining <= 0:
                break
            try:
                await asyncio.wait_for(moved.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                break
        late = still_waited_for(report)
        if late:
            # A line read at a glance: how many, and the first few by name.
            logger.info(
                "Session %s prompts before %d MCP server(s) reported (%gs cap): %s",
                handle._session_id,
                len(late),
                MOUNTED_MCP_WAIT_SECS,
                ", ".join(late[:_LATE_NAMES_LOGGED]),
            )
    report.left_to_turn, report.left_omitted = (), 0


async def _drain_until_reported(
    handle: AcpSessionHandle, names: tuple[str, ...], timeout: float
) -> bool:
    """Drain init frames until none of *names* is still starting; True if the runtime died.

    The report is folded where a frame arrives, not here, so it can already
    name a server whose frame is still queued. The frames that are queued are
    consumed all the same: each may carry a sign-in request or a config update
    this start owes its session. Only the WAIT for more ends once every name
    has reported, or the report says it never will
    (``McpSessionReport.still_starting``: host-disabled or dropped by a
    registry), since no frame can change what is true of that one.
    """
    report = handle._mcp_report
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        pending = report.still_starting(names)
        if not pending:
            if handle._queue.empty():
                break
            msg = handle._queue.get_nowait()
        else:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                msg = await asyncio.wait_for(handle._queue.get(), timeout=remaining)
            except asyncio.TimeoutError:
                break
        if msg is None:
            # Runtime died: re-poison so the turn that follows sees it.
            await handle._queue.put(None)
            return True
        if consume_stale_compaction_status(handle, msg):
            continue
        try:
            handle._apply_init_notification(msg, classify_notification(msg))
        except Exception:
            logger.debug("declared MCP wait: error processing init frame", exc_info=True)
    return False


def _note_mcp_sign_in_status(self: AcpSessionHandle, msg: JsonRpcMessage, *, offer: bool) -> None:
    """Track which of this session's servers need an OAuth sign-in.

    Read from this session's own ``_kiro/mcp/status`` snapshots. A server is
    added on ``failedAuthorization`` and removed once it connects, is
    disabled, or leaves the snapshot. A tracked server that connects is
    also recorded as a completed sign-in for the dispatch loop to yield as
    ``EVENT_MCP_SERVER_INITIALIZED``. With ``offer`` a sign-in is then
    offered; the dispatch loop passes it, because a link started there
    arrives while the loop is reading. Session start and the pre-turn drain
    read without offering: a link they started would land between turns,
    and a start that fails is torn down.

    Bounded like the session's MCP report reads the same frame: at most
    ``STATUS_CAP`` entries, and a name over ``NAME_CAP`` is skipped rather
    than truncated, because a cut name names a server the engine does not
    have. The completed set is bounded the same way: it is drained only by
    the dispatch loop, so a completion that would take it past
    ``BUCKET_CAP`` is dropped rather than held. Every dropped entry is
    counted and the count is logged when it changes, so a server that is
    never offered a sign-in, whose completion is never yielded, or that is
    never re-attempted because the names seen starting are full, is named
    as such.
    """
    if not msg.is_method(METHOD_KAS_MCP_STATUS) or not self._owns_mcp_frame(msg):
        return
    servers = msg.params.get("servers")
    if not isinstance(servers, list):
        return
    present: set[str] = set()
    dropped = max(0, len(servers) - STATUS_CAP)
    for server in servers[:STATUS_CAP]:
        if not isinstance(server, dict) or not isinstance(server.get("name"), str):
            continue
        name = server["name"]
        if not name or len(name) > NAME_CAP:
            dropped += 1
            continue
        present.add(name)
        # A first entry that is already ``failed`` is one this session never saw
        # start: the engine handed it a binding that failed in another session.
        room = len(self._mcp_seen_starting) < BUCKET_CAP
        inherited = server.get("status") == "failed" and name not in self._mcp_seen_starting
        if server.get("status") in ("connecting", "connected") and room:
            self._mcp_seen_starting.add(name)
        if server.get("failedAuthorization") is True or (
            server.get("status") == "failed"
            and (is_refused_sign_in(server.get("errorMessage")) or name in self._mcp_sign_in_probed)
        ):
            self._mcp_sign_in_needed.add(name)
            self._mcp_reattempt_waiting.discard(name)
        elif server.get("status") == "connected" and name in self._mcp_reattempt_dropped:
            # KAS keeps a server that lost its connection ``connected``: its reset stands.
            continue
        elif server.get("status") in ("connected", "disabled"):
            tracked = name in self._mcp_sign_in_needed or (
                name in self._mcp_reattempt_waiting and self._mcp_reattempt_counts.get(name, 0) > 0
            )
            if server.get("status") == "connected" and tracked:
                # Only a server that was being signed in to (or re-attempted)
                # counts as a completion; an ordinary connected server yields
                # nothing.
                # A full set refuses the name: between-turn reads never
                # drain it, so an unbounded add grows with every snapshot.
                if (
                    name in self._mcp_sign_in_completed
                    or len(self._mcp_sign_in_completed) < BUCKET_CAP
                ):
                    self._mcp_sign_in_completed.add(name)
                else:
                    dropped += 1
            self._mcp_sign_in_needed.discard(name)
            self._mcp_reattempt_waiting.discard(name)
            self._mcp_reattempt_phase.pop(name, None)
            # A tokenless probe answers the same with or without a grant, so its
            # answer is spent once the server is up or switched off.
            if name in self._mcp_sign_in_spent or len(self._mcp_sign_in_spent) < BUCKET_CAP:
                self._mcp_sign_in_spent.add(name)
            probe = self._mcp_sign_in_probes.get(name)
            if probe is not None:
                probe.cancel()
            self._mcp_sign_in_kept_apart.discard(name)
            if name in self._mcp_sign_in_probed:
                self._mcp_sign_in_probed.discard(name)
                self._mcp_report.set_unauthorized(self._mcp_sign_in_probed)
        elif (
            server.get("status") == "failed"
            and name not in self._mcp_sign_in_needed
            and name not in self._mcp_reattempt_waiting
        ):
            error = server.get("errorMessage")
            if is_recoverable_auth_failure(error) or is_start_timeout_failure(error):
                self._mcp_reattempt_waiting.add(name)
                if is_start_timeout_failure(error):
                    # A saved sign-in whose refresh hangs fails this way.
                    self._probe_mcp_sign_in(name)
            elif is_sse_fallback_failure(error):
                self._probe_mcp_sign_in(name, passing=is_sse_passing_failure(error))
            elif inherited and room:
                self._mcp_reattempt_waiting.add(name)
            elif inherited:
                dropped += 1
        elif server.get("status") == "failed" and name not in self._mcp_sign_in_needed:
            # A waiting server failed again. A listed connect that failed ends its
            # phase, as ``"failed"`` if it was our re-attempt's and timed out;
            # under ``"sent"`` or ``"failed"`` this entry is the old failure.
            error = server.get("errorMessage")
            timed_out = is_start_timeout_failure(error)
            phase = self._mcp_reattempt_phase.get(name)
            if phase == "saved-acting" and not timed_out:
                # The one try of a sign-in saved elsewhere failed (``_try_saved_sign_in``).
                # Only a refusal asks for another; after any other end it reads failed.
                self._mcp_reattempt_waiting.discard(name)
                refused = is_sse_fallback_failure(error) and not is_sse_passing_failure(error)
                if (refused or is_auth_failure_output(str(error))) and not blocked_on(server):
                    _await_sign_in(self, name)
            elif phase in ("acting", "saved-acting") and timed_out:
                self._mcp_reattempt_phase[name] = "failed"
            elif phase in ("acting", "connecting"):
                del self._mcp_reattempt_phase[name]
            if timed_out:
                self._probe_mcp_sign_in(name)
        elif server.get("status") != "failed" and name in self._mcp_reattempt_waiting:
            # A connect is listed: our re-attempt's if one was sent.
            phase = self._mcp_reattempt_phase.get(name)
            if phase in ("saved", "saved-acting"):
                self._mcp_reattempt_phase[name] = "saved-acting"
            else:
                sent = phase in ("sent", "acting")
                self._mcp_reattempt_phase[name] = "acting" if sent else "connecting"
    self._mcp_sign_in_needed &= present
    self._mcp_sign_in_wanted &= self._mcp_sign_in_needed
    self._mcp_reattempt_waiting &= present
    for gone in self._mcp_reattempt_phase.keys() - self._mcp_reattempt_waiting:
        del self._mcp_reattempt_phase[gone]
    self._mcp_reattempt_dropped &= self._mcp_reattempt_waiting
    self._sync_mcp_reattempting()
    if dropped != self._mcp_sign_in_dropped:
        self._mcp_sign_in_dropped = dropped
        if dropped:
            logger.warning(
                "MCP sign-in tracking skipped %d status entr%s on session %s "
                "(over %d servers, a name over %d characters, %d completions "
                "still to yield, or a failed server not among the first %d seen "
                "starting); those servers are not offered a sign-in or a "
                "re-attempt, or their completion is not yielded",
                dropped,
                "y" if dropped == 1 else "ies",
                self._session_id,
                STATUS_CAP,
                NAME_CAP,
                BUCKET_CAP,
                BUCKET_CAP,
            )
    if offer:
        # A server this turn's ask named may only now be tracked.
        self._match_mcp_sign_in_ask()
        self._offer_mcp_sign_in()


def _probe_mcp_sign_in(self: AcpSessionHandle, name: str, *, passing: bool = False) -> None:
    """Ask once, in the background, whether failed server *name* wants a sign-in.

    KAS can report a remote OAuth server it holds no grant for with the error of
    its legacy SSE fallback (``SSE error: Non-200 status code (405)``) instead of
    ``failedAuthorization``, so nothing would ever offer that server a sign-in.
    The MCP Servers page's tokenless probe tells the two apart: a ``needs_auth``
    answer lists the server as awaiting authorization in the session report and
    tracks it like a ``failedAuthorization`` entry while it stays failed. The
    answer is matched against the turn's held ask when it lands, and offered at
    once if a turn is reading, because it usually lands after the turn-start
    match. Only on a host that runs sign-ins, once per server, and never for one
    that connected or was disabled this session. A connect or disable cancels a
    probe still running and ends any listing of the server as awaiting
    authorization; an answer that landed before it is kept for
    ``_take_asked_sign_ins``, which takes a server only once a re-attempt sent
    since that connect timed out. Only for a name this session declared with a
    url, and only at that url. No-ops without a running loop, like
    ``mcp_mount_check.schedule_mount_check``.

    A server waiting for a re-attempt is probed for a start timeout, which a saved
    sign-in whose refresh hangs reports, without consulting the grant vault, which
    still holds that sign-in. Its ``needs_auth`` answer counts only once a message
    names the server after a re-attempt sent since its last connect also timed out
    (``_take_asked_sign_ins``).

    The failure can be older than a sign-in the person saved elsewhere (Settings,
    another chat), before this chat inherited it or while the probe ran. Such a
    sign-in is tried once before the server is tracked (``_try_saved_sign_in``).
    """
    # Only a name this session declared with a url is probed; a url entry with a
    # placeholder ``command`` is still in ``_mcp_network_urls``, an over-long url
    # is kept there as ``""``.
    if (
        not self._mcp_network_urls.get(name)
        or name in self._mcp_sign_in_spent
        or name in self._mcp_sign_in_probes
        or len(self._mcp_sign_in_probes) >= BUCKET_CAP
    ):
        return
    # The capability that gates the per-server reset gates the consent URL too.
    if not self._runtime_reattempts_mcp():
        return
    from kiro_crew.connections import crew_oauth_proxy

    # A Crew-owned Connection runs as Crew's local bridge, which the engine's
    # sign-in cannot serve.
    if crew_oauth_proxy.is_connection_server(self._session_key, name):
        return
    # A waiting server's answer waits for a message naming it.
    on_ask = name in self._mcp_reattempt_waiting
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    url = self._mcp_network_urls[name]
    saved_elsewhere = False

    async def _ask() -> bool:
        nonlocal saved_elsewhere
        wants = await _remote_wants_sign_in(name, url, passing=passing)
        if wants is not False and not on_ask and await _saved_sign_in_unread(self, name, url):
            # Not refused yet, so only a finished sign-in may replace it.
            self._mcp_sign_in_kept_apart.add(name)
            counts = self._mcp_reattempt_counts
            saved_elsewhere = name not in counts and len(counts) < BUCKET_CAP
        return saved_elsewhere or wants is True

    probe = loop.create_task(_ask())
    self._mcp_sign_in_probes[name] = probe

    def _landed(done: asyncio.Future[bool]) -> None:
        if (
            done.cancelled()
            or (name in self._mcp_sign_in_spent and not on_ask)
            or not done.result()
        ):
            return
        if saved_elsewhere and name not in self._mcp_sign_in_needed:
            self._mcp_reattempt_waiting.add(name)
            self._mcp_reattempt_phase[name] = "saved"
            _try_saved_sign_in(self, name)
            self._sync_mcp_reattempting()
        elif not on_ask:
            _await_sign_in(self, name)
        self._match_mcp_sign_in_ask()
        if self.is_turn_active:
            self._offer_mcp_sign_in()

    probe.add_done_callback(_landed)


def _await_sign_in(handle: AcpSessionHandle, name: str) -> None:
    """Track probed server *name* as awaiting a sign-in, in the session report too."""
    handle._mcp_reattempt_waiting.discard(name)
    handle._mcp_sign_in_probed.add(name)
    handle._mcp_sign_in_needed.add(name)
    handle._mcp_report.set_unauthorized(handle._mcp_sign_in_probed)


async def _saved_sign_in_unread(handle: AcpSessionHandle, name: str, url: str) -> bool:
    """Whether a sign-in for *url* was saved that this session's engine has not read."""
    secrets = getattr(handle._runtime, "_mcp_secret_server", None)
    if secrets is None:
        return False
    try:
        return await secrets.holds_unread_sign_in(url) is True
    except Exception as exc:  # noqa: BLE001 -- unknown asks for a sign-in, as with none
        logger.debug(
            "saved MCP sign-in check of %s raised %s",
            sanitize_sink_text(name, NAME_CAP),
            type(exc).__name__,
        )
        return False


def _try_saved_sign_in(handle: AcpSessionHandle, name: str) -> None:
    """Send the one re-attempt that lets the engine use a sign-in saved elsewhere.

    For a server in phase ``"saved"``. One the runtime refuses stays owed to the next
    turn start; one answered but never listed leaves the server failed. A refusal is
    listed before the reset is answered, so the answer offers the turn's held ask again.
    """
    if (handle._session_id, name) in getattr(handle._runtime, "_mcp_reattempts", ()):
        return
    counts = handle._mcp_reattempt_counts
    if name in counts or len(counts) >= BUCKET_CAP:
        handle._mcp_reattempt_waiting.discard(name)
        return

    def _answered() -> None:
        handle._match_mcp_sign_in_ask()
        if handle.is_turn_active:
            handle._offer_mcp_sign_in()

    begin = getattr(handle._runtime, "begin_mcp_reattempt", None)
    if begin is not None and begin(handle._session_id, name, _answered):
        counts[name] = 1


async def _remote_wants_sign_in(name: str, declared_url: str, *, passing: bool) -> bool | None:
    """Whether configured remote server *name* answers the tokenless probe with ``needs_auth``.

    The probe the MCP Servers page runs (``mcp_discovery.probe_server`` on the
    ``list_servers`` row), so its SSRF vet, consent gate and header handling
    apply. False for a name with no remote row, for a row whose url is not the
    *declared_url* this session declared the name with, and for a probe that
    raised.
    Also False for a row with headers: KAS withholds them, so it reaches that
    server through Crew's local bridge or without them, never as the probe asks.
    A grant the KAS vault holds for the url does not change the answer: KAS
    reports a stored grant the server refuses at connect with the same SSE
    fallback error (KAS 0.66.179, a ``401`` with ``error="invalid_token"``).
    Except for a fallback answered with a status that passes (*passing*, see
    ``mcp_reattempt.is_sse_passing_failure``): that server refused nothing, so a
    grant the vault holds for the url makes it None: only one not yet read is tried.
    """
    from kiro_crew import mcp_discovery, mcp_grant_kas  # deferred: discovery is heavy

    try:
        rows = await asyncio.to_thread(mcp_discovery.list_servers)
        row = next((r for r in rows if r.name == name and r.is_remote), None)
        if row is None or row.headers:
            return False
        if row.url != declared_url:
            return False
        row = await mcp_discovery.probe_server(row)
        if row.status != "needs_auth":
            return False
        if passing and await mcp_grant_kas.kas_grant_observed(row.url) is True:
            return None
        return True
    except Exception as exc:  # noqa: BLE001 -- no answer leaves the failure as it reads
        logger.debug(
            "MCP sign-in probe of %s raised %s",
            sanitize_sink_text(name, NAME_CAP),
            type(exc).__name__,
        )
        return False


#: Separators an MCP server name may use between words.
_NAME_SEPARATORS = re.compile(r"[\s_.:/@-]+")
#: Trailing words that say "this is an MCP server" rather than naming it.
_GENERIC_NAME_SUFFIXES = ("mcp", "server", "mcp server")
#: An alias shorter than this is too likely to occur in unrelated prose.
_MIN_ALIAS_CHARS = 3


def mcp_server_aliases(name: str) -> tuple[str, ...]:
    """The lowercase word sequences a user may write to name server *name*.

    The configured name itself, its words split at separators
    (``power-figma-figma`` -> ``power figma figma``), the part after a
    ``namespace:`` prefix (one word only when it repeats the namespace), the
    name with a Kiro Power's ``power-`` prefix removed (``figma``; never a
    multi-word name's last word alone), and each of those without a trailing ``mcp``
    or ``server`` word. Words repeated back to back collapse (``figma
    figma`` -> ``figma``). The configured name itself (its words joined by
    single spaces) is always an alias, however short or generic, so a server
    named ``gh`` or ``mcp`` can still be named. A derived alias under
    ``_MIN_ALIAS_CHARS`` characters, or one that is only a generic word, is
    dropped. Pure.
    """
    words = [w for w in _NAME_SEPARATORS.split(name.lower()) if w]
    if not words:
        return ()
    # The full configured name, kept unfiltered.
    aliases: list[str] = [" ".join(words)]
    # Each form with the one word it may be reduced to, if any: a namespace
    # tail is a one-word alias only when that word is the namespace itself
    # (``beehive:beehive-mcp`` gives ``beehive``, while ``acme:api`` and
    # ``acme:api-server`` never give ``api``, which is everyday prose).
    forms: list[tuple[list[str], str | None]] = [(words, None)]
    if ":" in name:
        head, _, rest = name.lower().partition(":")
        tail = [w for w in _NAME_SEPARATORS.split(rest) if w]
        forms.append((tail, " ".join(w for w in _NAME_SEPARATORS.split(head) if w)))
    if words[0] == "power" and len(words) >= 3:
        # ``power-<power>-<server>`` without its prefix. Its repeated words
        # collapse below, so ``power-figma-figma`` gives ``figma``, while
        # ``power-aws-docs-search`` keeps ``aws docs search``, never ``search``.
        forms.append((words[1:], None))
    for form, one_word in forms:
        collapsed = [w for i, w in enumerate(form) if i == 0 or w != form[i - 1]]
        phrase = " ".join(collapsed)
        candidates = [phrase]
        for suffix in _GENERIC_NAME_SUFFIXES:
            if phrase.endswith(" " + suffix):
                candidates.append(phrase[: -len(suffix) - 1])
        for alias in candidates:
            if one_word is not None and " " not in alias and alias != one_word:
                continue
            if len(alias) >= _MIN_ALIAS_CHARS and alias not in _GENERIC_NAME_SUFFIXES:
                aliases.append(alias)
    return tuple(dict.fromkeys(aliases))


def text_names_mcp_server(text: str, name: str) -> bool:
    """Whether *text* names server *name* as a whole word, case-insensitive.

    Each alias from :func:`mcp_server_aliases` matches with any run of
    separators between its words, or none, and only between word boundaries, so
    ``notion`` matches "sign in to Notion" and not "notional", and ``acme-docs``
    matches "AcmeDocs". A configured name that splits a compound word
    (``work-flow``) is therefore also named by the glued word, which is accepted
    because only a server already waiting for a sign-in and named in the
    person's own message is offered. A registry
    provider whose slug is *name* adds its ``sign_in_words`` (``atlassian``:
    "jira", "confluence"), matched the same way. Pure.
    """
    from kiro_crew.connections.registry import sign_in_words

    if not text or not name:
        return False
    for alias in (*mcp_server_aliases(name), *sign_in_words(name)):
        pattern = r"[\s_.:/@-]*".join(re.escape(word) for word in alias.split(" "))
        if re.search(rf"(?<![A-Za-z0-9]){pattern}(?![A-Za-z0-9])", text, re.IGNORECASE):
            return True
    return False


def want_mcp_sign_in_named(self: AcpSessionHandle, text: str) -> None:
    """Ask for a sign-in to each unsigned server the user's message names.

    The one automatic trigger. A server that needs authorization exposes
    no tools on KAS (exposure needs a connected catalog), so the model can
    never call it, and being needed alone never offers it. The user naming
    it in their own message is the ask. *text* is the user's message as
    typed, never a composed prompt: injected context could name every
    server.

    A server whose sign-in this session already holds in the runtime is
    not asked for again, so a message naming it while its card is live
    starts no second one. Once that attempt ends (signed in, timed out, or
    left by the user), only a later message naming it offers it again.
    The offer is made at the next offer point (turn start); its link reaches
    the chat through the turn, or through the provider's consent hook when it
    lands after the turn ended. At most ``BUCKET_CAP`` names are held.

    Called from ``_run_turn`` after the pre-turn drain with that turn's ask.
    The text is held for that turn (``_mcp_sign_in_ask``) and matched again
    by ``_match_mcp_sign_in_ask`` because a named server's
    ``failedAuthorization`` status may arrive mid-turn. ``_run_turn`` clears
    it when that turn ends.
    """
    self._mcp_sign_in_ask = text or ""
    self._mcp_sign_in_asked = set()
    self._match_mcp_sign_in_ask()


def _match_mcp_sign_in_ask(self: AcpSessionHandle) -> None:
    """Mark each tracked server the held ask names as wanted, once per ask.

    A server this ask already marked is not marked again, so a sign-in that
    ends during the turn is not restarted by a later status snapshot.
    """
    text = self._mcp_sign_in_ask
    if not text or not self._session_id:
        return
    _take_asked_sign_ins(self, text)
    if not self._mcp_sign_in_needed:
        return
    holds = getattr(self._runtime, "mcp_sign_in_holds", None)
    for name in sorted(self._mcp_sign_in_needed):
        if (
            name in self._mcp_sign_in_wanted
            or name in self._mcp_sign_in_asked
            or not text_names_mcp_server(text, name)
        ):
            continue
        if holds is not None and holds(self._session_id, name):
            # Its live card is this ask's answer: a later snapshot in the
            # same turn does not start a second one once that card ends.
            if len(self._mcp_sign_in_asked) < BUCKET_CAP:
                self._mcp_sign_in_asked.add(name)
            continue
        if len(self._mcp_sign_in_wanted) >= BUCKET_CAP:
            logger.info(
                "MCP sign-in for %s not asked for on %s: %d sign-ins already wait",
                sanitize_sink_text(name, NAME_CAP),
                self._session_id,
                BUCKET_CAP,
            )
            continue
        self._mcp_sign_in_wanted.add(name)
        self._mcp_sign_in_asked.add(name)


def _take_asked_sign_ins(handle: AcpSessionHandle, text: str) -> None:
    """Track for a sign-in each waiting server *text* names whose probe asked for one.

    Taken only when a re-attempt sent since the server last connected also timed
    out (``_mcp_reattempt_phase`` ``"failed"``), its probe (``_probe_mcp_sign_in``)
    answered ``needs_auth``, and *text* names it: a server those tokens may still
    reconnect is left to its re-attempts. A taken server leaves them and is
    tracked like a ``failedAuthorization`` entry from here on, except that its
    sign-in keeps the saved tokens apart from the vault (``_offer_mcp_sign_in``):
    a mention that is no ask, or a sign-in left unfinished, does not remove them.
    A pre-registered client (``_mcp_pre_registered``) is never taken: its tokens
    may be keyed by a client secret, out of reach of that hold.
    """
    taken = False
    waiting = handle._mcp_reattempt_waiting - handle._mcp_sign_in_needed
    for name in sorted(waiting - handle._mcp_pre_registered):
        if handle._mcp_reattempt_phase.get(name) != "failed":
            continue
        probe = handle._mcp_sign_in_probes.get(name)
        if probe is None or not probe.done() or probe.cancelled():
            continue
        if probe.exception() is not None or probe.result() is not True:
            continue
        if not text_names_mcp_server(text, name):
            continue
        handle._mcp_reattempt_waiting.discard(name)
        handle._mcp_sign_in_probed.add(name)
        handle._mcp_sign_in_needed.add(name)
        handle._mcp_sign_in_kept_apart.add(name)
        taken = True
    if taken:
        handle._mcp_report.set_unauthorized(handle._mcp_sign_in_probed)
        handle._sync_mcp_reattempting()


def _offer_mcp_sign_in(self: AcpSessionHandle) -> None:
    """Ask the runtime to start one wanted sign-in, if it can take one.

    Only servers a user message asked for (``want_mcp_sign_in_named``) and
    that still need authorization are candidates. An accepted start removes
    the server from the wanted set and marks it asked for this turn, including
    a request carried over from a busy slot, so a later status snapshot cannot
    restart it for the same ask. A start the runtime refuses (its one slot is
    busy) leaves the server wanted, and the next offer point tries again.

    Called at turn start after the pre-turn drain, and from the dispatch
    loop on a status snapshot: a turn reads the link the engine sends back
    while it runs, and a dashboard chat's consent hook
    (``AcpRuntime.set_mcp_consent_hook``) draws one that lands after it ended.
    Never called during a session-start drain.

    The server's banner dedupe is cleared first: its earlier link is dead
    once a new sign-in starts, and the new link must not be dropped as a
    duplicate.

    A server ``_take_asked_sign_ins`` took may still have a working saved
    sign-in that every KAS chat reads, so its sign-in keeps that sign-in's
    vault entries apart (``SecretStorageServer.keep_apart``): the reset deletes
    none of them, and only the completed sign-in replaces them. So does any
    sign-in for a server whose names an earlier attempt on this engine still
    holds apart: it takes that hold over, so the earlier attempt's release
    never drops what this one stores.
    """
    begin = getattr(self._runtime, "begin_mcp_sign_in", None)
    if begin is None or not self._session_id:
        return
    for name in sorted(self._mcp_sign_in_wanted & self._mcp_sign_in_needed):
        if begin(self._session_id, name):
            secrets = getattr(self._runtime, "_mcp_secret_server", None)
            url = self._mcp_network_urls.get(name)
            if secrets is not None and url:
                from kiro_crew import mcp_grant_kas

                names = mcp_grant_kas.kas_saved_sign_in_names(url)
                if name in self._mcp_sign_in_kept_apart or secrets.holds_apart(names):
                    # The reset is sent by a task begin() created, which runs only
                    # once this call returns, so the names are apart before it, and
                    # that task takes the hold to end it (``_run_mcp_sign_in``).
                    runtime: Any = self._runtime
                    runtime._mcp_sign_in_apart = secrets.keep_apart(names)
            self._mcp_sign_in_wanted.discard(name)
            if len(self._mcp_sign_in_asked) < BUCKET_CAP:
                self._mcp_sign_in_asked.add(name)
            self._oauth_emitted_servers.discard(name)
            return


def _sync_mcp_reattempting(self: AcpSessionHandle) -> None:
    """Tell the MCP report which failed servers this session still re-attempts.

    Only on a host that can reconnect one server; elsewhere the set is
    empty and every credential failure is named for a new session.
    """
    report = getattr(self, "_mcp_report", None)
    if report is None:
        return
    pending: set[str] = set()
    if self._runtime_reattempts_mcp():
        pending = {
            name
            for name in self._mcp_reattempt_waiting
            if self._mcp_reattempt_counts.get(name, 0) < REATTEMPT_MAX
        }
    report.set_reattempting(pending)


def _runtime_reattempts_mcp(self: AcpSessionHandle) -> bool:
    """Whether this session's host re-attempts a failed or dropped server.

    Asks the runtime's capability rather than whether the method exists:
    every runtime has ``begin_mcp_reattempt``, and on a host without the
    reset request it refuses every call, so a server counted as pending
    there would never be named for a new session.
    """
    if getattr(self._runtime, "begin_mcp_reattempt", None) is None:
        return False
    return getattr(self._runtime, "reattempts_mcp_servers", False) is True


def _note_mcp_call_disconnected(self: AcpSessionHandle, update: dict[str, Any]) -> None:
    """Owe a re-attempt to a server whose tool call found its connection gone.

    KAS reports such a call ``failed`` with the MCP SDK's own error in its
    ``rawOutput.message`` and leaves the server ``connected`` in its status
    snapshots. The server is the one the engine names in ``_meta.kiro``, never
    the title. At most ``BUCKET_CAP`` waiting names.
    """
    if update.get("status") != "failed":
        return
    raw_output = update.get("rawOutput")
    if not isinstance(raw_output, dict) or raw_output.get("message") != MCP_NOT_CONNECTED:
        return
    name = classify_tool_call(update).mcp_server_name
    if not name or len(name) > NAME_CAP:
        return
    if name not in self._mcp_reattempt_waiting and len(self._mcp_reattempt_waiting) >= BUCKET_CAP:
        return
    self._mcp_reattempt_waiting.add(name)
    self._mcp_reattempt_dropped.add(name)


def _reattempt_failed_mcp_servers(self: AcpSessionHandle) -> None:
    """Re-attempt servers that lacked a credential, ran out of time starting, or dropped.

    Called at turn start, beside the sign-in offer: by then the user or
    the agent may have obtained the credential the server lacked, a slow
    start may finish in time, or what a dropped server's connection
    needed may be back. Each
    waiting server is re-attempted at most ``REATTEMPT_MAX`` times per
    session, and at most ``BUCKET_CAP`` distinct servers are ever counted,
    so the budget holds however many names the engine reports. A healthy
    session has no waiting server and does no work here. Nothing is sent
    while an OAuth sign-in holds the runtime's slot or on a host without
    the reset request; the runtime refuses those, no attempt is spent, and
    the server waits for the next turn. A re-attempt sent moves the server's
    ``_mcp_reattempt_phase`` on.
    """
    if not self._mcp_reattempt_waiting or not self._session_id:
        return
    begin = getattr(self._runtime, "begin_mcp_reattempt", None)
    if begin is None or not self._runtime_reattempts_mcp():
        return
    for name in sorted(self._mcp_reattempt_waiting):
        phase = self._mcp_reattempt_phase.get(name)
        if phase in ("saved", "saved-acting"):
            if phase == "saved":
                _try_saved_sign_in(self, name)
                self._sync_mcp_reattempting()
            continue
        attempts = self._mcp_reattempt_counts.get(name, 0)
        if attempts >= REATTEMPT_MAX:
            continue
        if attempts == 0 and len(self._mcp_reattempt_counts) >= BUCKET_CAP:
            continue
        if not begin(self._session_id, name):
            continue
        # It joins a connect the host listed; after a ``failed`` entry, a
        # ``failed`` entry sent before the host acts is that old failure.
        joins = self._mcp_reattempt_phase.get(name) in ("connecting", "acting")
        self._mcp_reattempt_phase[name] = "acting" if joins else "sent"
        self._mcp_reattempt_counts[name] = attempts + 1
        if attempts + 1 >= REATTEMPT_MAX:
            self._sync_mcp_reattempting()
        self._mcp_reattempt_dropped.discard(name)
        logger.info(
            "MCP server %s on %s; re-attempt %d of %d",
            sanitize_sink_text(name, NAME_CAP),
            self._session_id,
            attempts + 1,
            REATTEMPT_MAX,
        )


def _apply_init_notification(self: AcpSessionHandle, msg: JsonRpcMessage, action: str) -> None:
    """Initialization side effects shared by the drain and readiness barrier."""
    self._note_mcp_sign_in_status(msg, offer=False)
    params = msg.params if isinstance(msg.params, dict) else {}
    if action == "update":
        # KAS advertises its commands here, after the session/new answer.
        self._note_kas_advertised_commands(msg)
        update = params.get("update") or {}
        if isinstance(update, dict) and update.get("sessionUpdate") == "config_option_update":
            cfg = update.get("configOptions")
            if isinstance(cfg, list):
                self.absorb_config_options(cfg)
    elif action == "mcp_oauth_request":
        request = self._accept_oauth_request(msg)
        if request is not None:
            self._pending_oauth_requests.append(request)
    elif action == "mcp_server_init_failure":
        logger.info(
            "MCP server init failure on %s: %s",
            self._session_id,
            params.get("serverName") or "",
        )


async def drain_init(
    self: AcpSessionHandle,
    duration: float = _MCP_DRAIN_DURATION,
    idle_exit: float = _MCP_DRAIN_IDLE_EXIT,
    no_report_ceiling: float | None = None,
    stale_report_frames: int = 0,
) -> None:
    """Drain MCP-init / oauth / config frames from the queue after set_mode.

    Parity with AcpClient._drain_notifications. During session setup there is
    no in-flight prompt, so every frame on this session's queue is an
    init-time notification. Draining them here keeps them out of the first
    turn's event stream and gives MCP servers a window to report in before
    the first prompt races ahead.

    The idle shortcut means "quiet AFTER the servers reported", not "quiet,
    therefore done": until the first MCP registration frame (initialized /
    init_failure / oauth_request) is observed, queue silence is treated as a
    server still booting and the drain keeps waiting, bounded by
    ``no_report_ceiling`` (defaults to ``_MCP_DRAIN_NO_REPORT_CEILING``,
    resolved at call time so tests can shrink the module constant). Once a
    report has been seen, the drain allows up to ``duration`` more and exits
    after ``idle_exit`` seconds of silence, so warm sessions — whose
    registration frames were staged during session/new — arm immediately and
    pay no extra latency. The session's MCP report arms the shortcut too, once
    no server it declares is still starting
    (:meth:`McpSessionReport.still_starting`), whether a ``_kiro.dev/mcp/*``
    frame or a ``_kiro/mcp/status`` snapshot carried the report: KAS reports
    readiness in ``_kiro/mcp/status``, which no drain action names, so without
    this its sessions wait out the whole ceiling. ``config_option_update`` frames refresh cached
    configOptions; OAuth requests remain drainable via
    ``pop_pending_oauth_requests``; everything else is logged/discarded.
    Best-effort — never raises.

    ``stale_report_frames``: how many frames on the queue describe the roster
    that initialized during ``session/new``. For a session whose mode was
    then SWITCHED via ``set_mode``, that is the PRE-switch agent's roster,
    and the switched-to agent's own servers may still be booting. Those
    frames are still drained and processed normally; they just do not arm
    the idle shortcut. The reader has already folded them into the report,
    and the caller's ``McpSessionReport.forget_reported`` drops them there.

    The COUNT is the caller's to measure, and it must be read before the
    ``set_mode`` request goes out — the only moment "already queued" and
    "pre-switch" mean the same thing. Measuring it here instead would count
    the switched-to agent's own registrations, which the backend can emit
    before it answers set_mode, and consume them without recording: a
    session left at a false "no report" for as long as its servers keep
    talking.
    """
    if no_report_ceiling is None:
        no_report_ceiling = _MCP_DRAIN_NO_REPORT_CEILING
    start = time.monotonic()
    deadline = start + duration
    hard_deadline = start + max(duration, no_report_ceiling)
    # A nonpositive ceiling means "do not hold for a first report" — the
    # caller knows no MCP server can register (MCP-free runtime). The idle
    # shortcut is then active from the start.
    reported = no_report_ceiling <= 0.0
    # Exactly the frames the caller counted before it sent set_mode are the
    # pre-switch agent's. A count, not a test for emptiness: a queue that the
    # ACTIVE agent refills before the backlog is drained never goes empty, so
    # an emptiness test would keep the flag set for the whole drain and skip
    # recording every report the switched-to agent makes. And it comes from
    # the CALLER rather than a qsize() read here, because by the time this
    # runs the active agent's own registrations may already have landed.
    stale_frames = max(0, stale_report_frames)
    # A mode switch has already dropped what reported before the switch was
    # requested (``McpSessionReport.forget_reported``). A declared list cut at
    # its cap names only some servers, so it cannot say they all reported.
    report = self._mcp_report
    declared = report.declared if not report.declared_omitted else ()
    drained = 0
    while True:
        if not reported and declared and not report.still_starting(declared):
            reported = True
            deadline = time.monotonic() + duration
        now = time.monotonic()
        limit = deadline if reported else hard_deadline
        if now >= limit:
            break
        remaining = limit - now
        try:
            msg = await asyncio.wait_for(
                self._queue.get(),
                timeout=min(remaining, idle_exit) if reported else remaining,
            )
        except asyncio.TimeoutError:
            # Armed: queue went quiet after reporting — servers are done.
            # Unarmed: the no-report ceiling elapsed with nothing to show.
            break
        if msg is None:
            # Runtime died during init — re-poison so the next consumer sees it.
            await self._queue.put(None)
            break
        drained += 1
        # This frame is the pre-switch agent's iff the snapshot still has
        # room for it; the counter is spent here so a refill cannot buy a
        # later frame the same treatment.
        stale_backlog = stale_frames > 0
        if stale_backlog:
            stale_frames -= 1
        if consume_stale_compaction_status(self, msg):
            continue
        try:
            action = classify_notification(msg)
            if not reported and not stale_backlog and action in _MCP_DRAIN_REPORT_ACTIONS:
                # First server report: arm the idle shortcut and give the
                # remaining servers up to ``duration`` from this point.
                reported = True
                deadline = time.monotonic() + duration
            self._apply_init_notification(msg, action)
        except Exception:
            logger.debug("drain_init: error processing init frame", exc_info=True)
    if drained:
        logger.debug("drain_init: drained %d init frame(s) for %s", drained, self._session_id)
