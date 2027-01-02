"""Own an ``AcpClient`` child process after it is spawned.

The stderr drain, process-tree tracking, kill, failed-start classification, state reset,
the workspace and sandbox discards, re-binding a live process to the session it serves,
and shutdown.

Each function here whose first parameter is ``self`` is an ``AcpClient`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_background_launches``, ``_between_turn_credits``,
``_bound_workspace_fd``, ``_buffer``, ``_cancel_grace_secs``, ``_cancel_ts``,
``_cancelled``, ``_capability_projection_gaps``, ``_channel_id``, ``_child_pids``,
``_confirmed_capability_session``, ``_consult_future``, ``_copilot_mcp_config_path``,
``_crew_bridge_snapshots``, ``_fork_request``, ``_kill_sent``, ``_last_activity``,
``_last_stop_reason``, ``_liveness_oracle``, ``_loaded_capability_template``,
``_mcp_json_names``, ``_mcp_lag_dropped``, ``_mcp_launch_left_out``, ``_mcp_ref_spec``,
``_mcp_report``,
``_mcp_report_frame_floor``,
``_mcp_spec_dropped``, ``_mcp_stub_lost``, ``_mcp_withheld``, ``_member_stub_allowlist``,
``_mimocode_governed_stop``, ``_mimocode_repeats``,
``_oauth_emitted_servers``, ``_opencode_launch_stamps``, ``_pending_oauth_requests``,
``_pi_mcp_handoff``,
``_pi_mcp_refused``, ``_pi_mcp_server_names``, ``_pi_switched_off_tools``,
``_pi_worker_stub_names``, ``_pid``,
``_process``, ``_process_adapter``, ``_process_instance``, ``_process_tree_confirmed_dead``,
``_prompt_or_tool_seen``, ``_resume_session_id``, ``_resumed``, ``_retryable_stderr_line``,
``_running_leftovers``,
``_sandbox_cleanup``,
``_scope_unit``, ``_session_agent_spec``, ``_session_harness_deny_rules``, ``_session_id``,
``_session_key``,
``_session_mcp_cache``, ``_session_mcp_snapshot``, ``_session_mcp_unhonoured``,
``_spawn_start_token``, ``_spawn_work_dir``, ``_spec_denied_tools``,
``_spec_shell_allowlist``, ``_spec_write_allowlist``, ``_spec_write_cwd``,
``_spec_zero_tools``, ``_started_servers``, ``_stderr_lines``, ``_stderr_task``, ``_stdin_stalled``,
``_unreaped_pids``, ``_windows_cleanup_receipt``, ``_windows_tree_cleanup_failed``,
``prompt_unanswered``.

Instance fields read: ``_acp_backend``, ``_entitlement_probe_inflight``, ``_mcp_gateway_socket``,
``_native_skill_projection``, ``_permission_gate_events``, ``_permission_options``,
``_sandbox_hidden_dirs``, ``_sandbox_mode``,
``_sandbox_wrapped_by_crew``, ``_start_time``, ``_stub_session_token``, ``_work_dir``,
``last_prompt_stats``, ``memory_mode``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
from typing import TYPE_CHECKING, Any, Awaitable, Callable, TypeVar

from kiro_crew import platform_compat, process_identity
from kiro_crew.acp import raw_sdk_tasks, runtime_process_tree, transport_errors
from kiro_crew.acp._dispatch import BackgroundLaunchRecord
from kiro_crew.acp.client_spawn_env import KIRO_CLI_BIN
from kiro_crew.acp.client_timeouts import (
    _CANCEL_GRACE_SECS,
    _EOF_EXIT_GRACE_SECS,
    _SUPPRESSED_STDERR_SUMMARY_INTERVAL_SECS,
)
from kiro_crew.acp.liveness import LivenessOracle, _consume_future_exception
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.mimocode_repeated_result import RepeatedResults
from kiro_crew.acp.runtime_process_tree import ChildRecord
from kiro_crew.acp.runtime_tree_kill import kill_ending_session_leftovers
from kiro_crew.acp.stale_compaction import clear_stale_compaction_state
from kiro_crew.acp.transport_errors import (
    AcpDelegateLaunchFailed,
    AcpError,
    AcpSandboxInitFailed,
    delegate_launch_failed,
    delegate_launch_failure_message,
    is_sandbox_init_failure_output,
    registration_throttle_line,
    sandbox_init_failure,
)
from kiro_crew.acp.transport_framing import settle_drain
from kiro_crew.executors import subprocess_executor
from kiro_crew.mcp_gateway.claim import RekeyHandoff, forget_agent_binding, schedule_claim
from kiro_crew.mcp_gateway.runtime_confinement import confinement_mode
from kiro_crew.mcp_server_policy import bind_session_servers
from kiro_crew.opencode_mcp_launch import claim_marker, failure_marker, stamp_present
from kiro_crew.sandbox import (
    BoundWorkspaceMismatch,
    release_bound_agent_workspace,
    resolve_bound_session_workspace,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.session_pid import _replace_child_pids
from kiro_crew.session_token_sig import schedule_session_token_publish

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient

#: The client's own logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.client")


_T = TypeVar("_T")


# High-frequency, content-free adapter stderr lines that _drain_stderr() drops
# instead of forwarding as per-line WARNINGs. The driving case is
# claude-agent-acp's "Unexpected case: {...thinking_tokens...}": the adapter's
# `switch (message.subtype)` (dist/acp-agent.js) does not list the backend's
# `thinking_tokens` system subtype, so its `default: unreachable(message)` logs
# one line per token delta, about 10 lines/sec while thinking. The payload is
# only estimated_tokens/_delta/uuid/session_id, so dropping it loses nothing.
# The real fix is upstream (add the case or bump the vendored adapter).
#
# Dropped rather than downgraded because gateway.log rotates at 2MB x 3
# (cli_logging.py), so a burst would push real diagnostics out, and each
# forwarded line costs a synchronous file write plus two redaction passes on the
# gateway event loop. This reduces log volume; it is not a fix for any stall.
#
# The second marker is the same branch's echo of a session title: the adapter
# reports the `session_title_changed` system message once for each name Crew gives
# a session (`ACP_BACKENDS_CREW_NAMES_SESSION`), and its payload is that name, so
# the line tells the operator nothing.
#
# Match a stable substring, not the full JSON, and keep the tuple NARROW so a
# genuine error line is never swallowed.
_SUPPRESSED_STDERR_MARKERS = ("thinking_tokens", '"subtype":"session_title_changed"')


def _is_process_alive(self: AcpClient) -> bool:
    return self._process is not None and self._process.returncode is None


def is_responsive(self: AcpClient, stale_threshold: float = 600.0) -> bool:
    """True if process is alive AND has had I/O activity within threshold seconds."""
    if not self._is_process_alive() or getattr(self, "_stdin_stalled", False):
        return False
    return (platform_compat.awake_now() - self._last_activity) < stale_threshold


def touch_activity(self: AcpClient) -> None:
    """Refresh _last_activity without I/O. Used by long-running MCP tools
    (e.g. the `wait` tool) to prevent is_responsive() from flagging a
    deliberately-idle session as stale and triggering SIGTERM."""
    self._last_activity = platform_compat.awake_now()


def set_resume_session_id(self: AcpClient, sid: str) -> None:
    """Set a kiro-cli session ID to restore via session/load on next ensure_ready()."""
    self._resume_session_id = sid


def set_fork_request(self: AcpClient, source_sid: str, message_id: str) -> None:
    """Start the next ensure_ready() from a fork of *source_sid* cut at *message_id*.

    Consumed by that handshake whether or not the fork succeeds; when it does
    not, the handshake falls back to session/new.
    """
    self._fork_request = (source_sid, message_id)


def rekey(
    self: AcpClient,
    session_key: str,
    channel_id: str | None = None,
    crew_agent: str = "",
    watchdog: object | None = None,
) -> RekeyHandoff:
    """Re-key this client for a different session (used by warm pool).

    Returns the identity hand-off it started: the claim and the signed-mapping
    publication. The async caller awaits them with
    ``mcp_gateway.claim.await_rekey_handoff`` before the session's first request.

    ``crew_agent`` and ``watchdog`` exist only for signature parity with
    AcpSessionProvider.rekey (session_allocation_parts/get_or_create.py calls
    provider.client.rekey uniformly): this client's dispatch loop carries no
    per-agent watchdog snapshot, so both are accepted and deliberately not
    stored."""
    from kiro_crew.aws_vend import state as aws_state

    # A process handed from one chat to another loses its AWS hand-out bearer:
    # what the earlier chat left running under it would ask as the later chat.
    if self._session_key and self._session_key != session_key:
        aws_state.forget_host(self)
    self._session_key = session_key
    if self._started_servers is not None:
        bind_session_servers(session_key, self._started_servers)
    self._channel_id = channel_id
    self._last_activity = platform_compat.awake_now()
    # The prompt stats' context fields describe whatever this runtime did
    # BEFORE the handoff — carry_over() deliberately preserves them across
    # turn boundaries, so without this reset a recycled runtime hands its
    # previous session's context_pct to the new chat and the first
    # check_context_usage() compacts an empty conversation.
    self.last_prompt_stats.reset_context_state()
    # Credits held between turns belong to the session served before the
    # claim; the claiming session's first turn must not bill them.
    self._between_turn_credits = 0.0
    # Claim-push: tell gatewayd this runtime PID now belongs to
    # ``session_key`` so every MCP stub connection under it carries the
    # right ``_meta.caller`` immediately — event-driven replacement for
    # the stub-side recaller poll (whose bounded budget stranded pool
    # runtimes claimed late). No-ops without a gateway socket or a live
    # process.
    claim_task = schedule_claim(
        self._mcp_gateway_socket,
        self._process.pid if self._process else None,
        session_key,
        channel_id,
        self._stub_session_token,
        self._spawn_work_dir,
        acp_backend=getattr(self, "_acp_backend", ""),
        sandbox_mode=confinement_mode(self),
    )
    # The token deliberately SURVIVES a rekey (see __init__: a fresh one would
    # leave the live MCP children carrying a name no claim will ever mention
    # again), so the signed mapping is what has to move to the claiming
    # session. Without this, a child spawned for the previous session resolves
    # its token to that session's key until the first turn republishes — and
    # the claiming session's first tool call is exactly what happens in
    # between. Offloads its own file I/O.
    publication = schedule_session_token_publish(self._stub_session_token, session_key)
    return claim_task, publication


def reclaim(self: AcpClient) -> None:
    """Re-push this session's claim, naming it by its stub token.

    Idempotent: gatewayd skips a connection whose caller is already this
    session, so the steady-state effect is refreshing the token binding.
    That refresh is the point — the binding lives only in the daemon's
    memory, so a gatewayd respawn under a live session leaves its stubs
    holding a token nothing names, and a token nothing names is refused
    rather than resolved from the process tree. Called at the start of every
    turn by the shared identity publisher, so a restart costs at most the
    turn it happened in.

    No-ops without a token (no stubs injected), without a socket, or without
    a live process — the same preconditions ``schedule_claim`` enforces.
    """
    if not self._stub_session_token:
        return
    schedule_claim(
        self._mcp_gateway_socket,
        self._process.pid if self._process else None,
        self._session_key or "",
        self._channel_id,
        self._stub_session_token,
        self._spawn_work_dir,
        acp_backend=getattr(self, "_acp_backend", ""),
        sandbox_mode=confinement_mode(self),
    )


# ── Process Management ──


def _discard_sandbox_cleanup(self: AcpClient) -> None:
    """Unlink and forget the sandbox temp file allocated by ``wrap_argv``.

    wrap_argv writes a launcher/profile file that the spawned child
    consumes at exec. Once no child will exec it — the spawn failed, was
    cancelled, or the process is being reset — it must be removed here, or
    each attempt leaks one file into the temp dir for the gateway's
    lifetime (nothing else references the path after ``_spawn`` reassigns
    ``self._sandbox_cleanup``).
    """
    if self._sandbox_cleanup:
        try:
            os.remove(self._sandbox_cleanup)
        except OSError:
            pass
        self._sandbox_cleanup = None


async def _discard_bound_workspace(self: AcpClient) -> None:
    """Close the parent copy of a macOS workspace identity off-loop."""
    descriptor = getattr(self, "_bound_workspace_fd", None)
    self._bound_workspace_fd = None
    work_dir = getattr(self, "_work_dir", None)
    if work_dir is not None:
        self._spawn_work_dir = str(work_dir)
    if descriptor is not None:
        await release_bound_agent_workspace(descriptor)


async def _session_work_dir(self: AcpClient) -> str:
    """Return the ACP cwd backed by the process's bound directory identity.

    Unbound -- every platform but macOS, where nothing binds -- this is the
    spawn's own pathname and there is nothing to re-check.

    Bound, the descriptor is re-verified and the peer receives the DESCRIPTOR's
    own name. The rule itself is ``sandbox.resolve_bound_session_workspace``,
    shared with ``AcpRuntime._session_work_dir`` so the two halves of this
    boundary cannot drift; only the error type is this front end's. Fails the
    session rather than falling back to the bind-time spelling; see the runtime's
    method for the residual limit a string cannot close.

    A conversation bound to a working directory is checked again here, right
    before its cwd goes out, so a folder put at that name during ``initialize``
    never receives the session (``launch.refuse_moved_workspace``).
    """
    from kiro_crew import session_mounts

    if session_mounts.confined(self._session_key):
        from kiro_crew.acp.launch import refuse_moved_workspace

        await asyncio.to_thread(refuse_moved_workspace, self._session_key)
    if self._bound_workspace_fd is None:
        return self._spawn_work_dir
    try:
        return await resolve_bound_session_workspace(self._bound_workspace_fd, self._spawn_work_dir)
    except BoundWorkspaceMismatch as exc:
        raise AcpError(
            "A delegated macOS Kiro process is bound to one exact workspace; "
            "respawn it bound to the requested workspace"
        ) from exc
    except OSError as exc:
        raise AcpError("Cannot verify the macOS session workspace binding") from exc


async def _cleanup_failed_live_spawn(self: AcpClient) -> None:
    """Kill a failed live child and always release its workspace binding."""
    try:
        await self._kill_process_ending_leftovers(force=True)
    finally:
        await self._discard_bound_workspace()
        # A failed startup that already wrote the seed owns one too, and the
        # session it belonged to is over -- so it is discarded on exactly the
        # terms a graceful shutdown uses. In the `finally` for the same reason
        # the caller puts `_reset_state` in one: this is the last chance.
        await self._discard_settings_seed()


async def _to_thread_guarding_sandbox(
    self: AcpClient, fn: Callable[..., _T], /, *args: Any, **kwargs: Any
) -> _T:
    """``asyncio.to_thread`` that discards the sandbox file on failure.

    After ``wrap_argv`` has allocated the sandbox temp file, every
    suspension point before the exec is a leak window: a cancellation
    (turn cancel, session close, shutdown) unwinds ``_spawn`` without
    reaching ``_reset_state``, orphaning the file. Route any offload in
    that window through here so the file is removed before re-raising.
    """
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except BaseException:
        self._discard_sandbox_cleanup()
        raise


async def _drain_stderr(
    self: AcpClient, stderr: asyncio.StreamReader, *, label: str = KIRO_CLI_BIN
) -> None:
    # Count of suppressed high-frequency marker lines (see
    # _SUPPRESSED_STDERR_MARKERS) and the time of the last throttled summary
    # (platform_compat.awake_now()), so a thinking burst is observable in the log
    # without re-introducing the per-delta flood it replaced.
    suppressed = 0
    last_summary = platform_compat.awake_now()
    while True:
        line = await stderr.readline()
        if not line:
            break
        text = line.decode(errors="replace").strip()
        if not text:
            continue
        # Liveness must advance for EVERY line, including suppressed ones:
        # the adapter is provably alive while emitting them, and the idle
        # watchdog (is_responsive) must not kill an actively-thinking turn.
        # One read of the idle clocks' clock (platform_compat.awake_now()),
        # reused for the throttle check below.
        now = platform_compat.awake_now()
        self._last_activity = now
        if any(marker in text for marker in _SUPPRESSED_STDERR_MARKERS):
            # Drop the line: no per-occurrence WARNING, and crucially do not
            # append to the bounded _stderr_lines ring buffer — otherwise a
            # thinking burst evicts the last real errors from diagnostics.
            suppressed += 1
            if now - last_summary >= _SUPPRESSED_STDERR_SUMMARY_INTERVAL_SECS:
                logger.debug("suppressed %d adapter stderr marker line(s)", suppressed)
                suppressed = 0
                last_summary = now
            continue
        if self.memory_mode == "persistent":
            self._stderr_lines.append(text)
            if transport_errors.classify_provider_error(text).retryable:
                self._retryable_stderr_line = (now, text)
            redacted, _ = redact_exfiltration_urls(text)
            redacted, _ = redact_credentials(redacted)
            logger.warning("%s stderr: %s", label, redacted)
    if suppressed:
        # Flush the residual count once the stream closes so the final burst
        # is still accounted for.
        logger.debug("suppressed %d adapter stderr marker line(s)", suppressed)


async def _snapshot_process_tree(self: AcpClient) -> None:
    """Discover and track the full process tree after MCP servers are loaded.

    Merges with any early snapshot taken in _spawn().  MCP servers
    (the internal MCP server, node) may not exist until after _initialize_session().

    On Windows, where the POSIX walk cannot see a descendant
    (``runtime_process_tree.walk_observes_descendants``), this is the guarded
    pass :meth:`refresh_process_tree` runs, with no retry.
    """
    if not runtime_process_tree.walk_observes_descendants():
        await self.refresh_process_tree()
        return
    _loop = asyncio.get_running_loop()
    descendants = await _loop.run_in_executor(
        subprocess_executor(), runtime_process_tree._get_child_pids, self._pid
    )
    # Retry once: children may not have forked yet.
    if not descendants and await runtime_process_tree.wait_for_descendants(
        runtime_process_tree.EMPTY_WALK_RETRY_DELAY
    ):
        descendants = await _loop.run_in_executor(
            subprocess_executor(), runtime_process_tree._get_child_pids, self._pid
        )

    new_pids = [p for p in descendants if p not in self._child_pids]
    if new_pids:
        captured = await _loop.run_in_executor(
            subprocess_executor(), runtime_process_tree._capture_child_records, new_pids
        )
        self._child_pids.update(runtime_process_tree._identified_children(captured))

    if self._child_pids:
        from kiro_crew.session import _track_child_pids

        # Exclusive file lock + read-modify-append + per-child start-id
        # reads -- blocking syscalls that must not run on the event loop.
        # Ride the same executor as the twin call site in _spawn().
        await _loop.run_in_executor(
            subprocess_executor(),
            functools.partial(_track_child_pids, self._child_pids, parent_pid=self._pid or 0),
        )
        logger.info("Tracked %d descendant PIDs for PID %d", len(self._child_pids), self._pid)


async def refresh_process_tree(self: AcpClient) -> None:
    """Record the descendants the live leader has started since the last snapshot.

    The startup snapshot runs once, after session initialise; a turn that
    runs a command which forks its own children adds processes it never
    saw. A teardown takes its kill handle from ``_child_pids``, and a
    leaderless group may only be signalled while a RECORDED member vouches
    for it (``process_identity._group_member_vouches``), so a group only
    late children keep alive was reported and never reaped. Teardown calls
    this just before it takes the handle.

    Walks only a leader that is ours and alive: the asyncio process has no
    return code yet AND the pid still reads back the recorded start id, both
    before the walk and after it. A pid recycled during the walk would name
    another tree, so the new records are dropped then. A dead leader gets no
    walk: its children are reparented and out of its reach. Each new child
    is kept only when a second walk still finds it under the leader and its
    start id still reads back as the one captured, and it is persisted with
    that captured id (``_replace_child_pids``), never re-read at write time.
    Never removes a record. A recorded pid whose start id fails to read
    back is captured again (the leader's tree reused the number), and the
    in-memory record is updated only if the client still holds the same
    process after the write.

    The walk is :func:`runtime_process_tree.guarded_tree_pass` in add-only
    mode, the same pass ``AcpRuntime._snapshot_descendants`` runs in replace
    mode, with the same Windows walk. It stays add-only: the teardown checks each recorded child's
    identity before it signals one (``_kill_escaped_children``), so a pid
    that left is skipped there rather than dropped here.
    """
    # The client's own process object, not a shared runtime: one client
    # owns exactly one process, and that object is what is compared after
    # the walk to tell a respawn apart.
    process = self._process
    start = self._start_time
    if process is None or process.returncode is not None or start is None:
        return
    pid = process.pid
    if not pid:
        return

    def _leader_holds() -> bool:
        return self._process is process and platform_compat.get_process_start_id(pid) == start

    # On Windows the walk is the runtime's own: ``attributed_descendants`` from
    # the leader's spawn identity, every parent-child edge attributed by creation
    # order, so the rows name the exact processes the dead-parent sweep may end.
    walk: Callable[[int], list[int]] = (
        runtime_process_tree._get_child_pids
        if runtime_process_tree.walk_observes_descendants()
        else functools.partial(platform_compat.attributed_descendants, root_token=start)
    )
    result = await runtime_process_tree.guarded_tree_pass(
        pid,
        self._child_pids,
        probes=runtime_process_tree.TreeProbes(
            walk=walk,
            capture=runtime_process_tree._capture_child_records,
            start_id=platform_compat.get_process_start_id,
            write=_replace_child_pids,
        ),
        executor=subprocess_executor(),
        root_holds=_leader_holds,
        replace=False,
        # The write awaited: a reset or respawn may have replaced the process
        # meanwhile, and its record must not gain the previous one's children.
        still_owner=lambda: self._process is process,
    )
    if result.outcome == "write_failed":
        logger.warning(
            "Process tree refresh for PID %d: tracking write failed; %d child(ren) left "
            "unrecorded",
            pid,
            len(result.confirmed),
        )
        return
    if result.outcome != "written":
        return
    self._child_pids.update(result.confirmed)
    logger.info(
        "Refreshed process tree for PID %d: %d new descendant(s)", pid, len(result.confirmed)
    )


async def _kill_process(
    self: AcpClient,
    *,
    force: bool = False,
    exit_grace: float = 0.0,
    process: Any = None,
    start_time: str | None = None,
    child_pids: dict[int, ChildRecord] | None = None,
) -> None:
    """Kill the subprocess and wait for it to exit.

    Uses process groups (killpg) for clean tree kill, then sweeps
    child PIDs that escaped to a different PGID.

    Args:
        force: If True, kill immediately (used during shutdown).
        exit_grace: Seconds to wait, once the pipes are closed, for the child
            to exit on its own before it is killed. Closing stdin is how an ACP
            client ends a session, and the agent tidies up on it (kiro-cli
            removes its session lock); a SIGKILL sent at once skips that. Zero,
            the default, kills without waiting: for a child that stopped
            reading stdin, and for one that must not run a moment longer.
        process: A process captured before the caller awaited, with its
            ``start_time`` identity and ``child_pids`` snapshot. The kill then
            targets only that process and reads none of ``_process``,
            ``_pid``, ``_start_time`` or ``_child_pids``; it writes
            ``_kill_sent`` and ``_windows_tree_cleanup_failed`` only while that
            process is still this client's, so a replacement spawned meanwhile
            is never signalled, waited on or marked. ``None`` kills the
            current process.
    """
    captured = process is not None
    proc = process if captured else self._process

    def owns() -> bool:
        # Re-read at each write, with no await between the check and the write.
        return not captured or proc is self._process

    if proc and platform_compat.IS_WINDOWS:
        if owns():
            self._windows_tree_cleanup_failed = True
        await platform_compat.terminate_windows_asyncio_tree(proc)
        if owns():
            self._windows_tree_cleanup_failed = False
        return
    if not proc or proc.returncode is not None:
        return
    pid = proc.pid if captured else self._pid
    if pid is None:  # narrow for mypy — set at _spawn time under the process guard
        return
    root_start = start_time if captured else getattr(self, "_start_time", None)
    # Read while the leader is alive: the only group id a signal may use once
    # the leader has exited, when its number is free for another process.
    group = process_identity.isolated_group_of(pid, root_start) if exit_grace > 0 else None
    # Close pipes first to unblock any pending reads/writes
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe:
            try:
                pipe.close()  # type: ignore[union-attr]
            except Exception:
                # One pipe that fails to close must not stop the others or the cleanup below.
                pass

    # Snapshot child PIDs before killing — children in different
    # process groups survive killpg (kiro-cli-chat acp leak).
    # Merge stored snapshot (from init, catches reparented-to-init PIDs)
    # with fresh scan (catches children spawned after init).
    _loop = asyncio.get_running_loop()
    fresh = await _loop.run_in_executor(
        subprocess_executor(), runtime_process_tree._get_child_pids, pid
    )
    stored = (child_pids or {}) if captured else self._child_pids
    # Build merged dict: pid → (start_time, basename) (stored has both, fresh needs capture)
    merged: dict[int, ChildRecord] = dict(stored)
    new_pids = [p for p in fresh if p not in merged]
    if new_pids:
        # capture (start_time, basename) off-loop — on macOS these spawn `ps`
        merged.update(
            await _loop.run_in_executor(
                subprocess_executor(), runtime_process_tree._capture_child_records, new_pids
            )
        )

    cancelled = False
    if exit_grace > 0:

        async def _finish_exited() -> None:
            # The child exited on its own, so its pid is not ours to signal.
            # What it left behind is still killed: the group first, while a
            # recorded child in it can vouch that the group is this client's
            # (which also reaches a member no tree walk saw), then each
            # recorded child that sits in another group. A group that nothing
            # vouches for is not signalled; the helper logs that itself.
            await process_identity._finish_gone_leader(
                process_identity.ProcessHandle(
                    pid=pid,
                    start_id=root_start,
                    pgid=group,
                    child_pids=merged,
                ),
                who="ACP stop",
                key=f"PID {pid}",
            )
            await _loop.run_in_executor(
                subprocess_executor(), runtime_process_tree._kill_escaped_children, merged
            )

        try:
            await asyncio.wait_for(proc.wait(), timeout=exit_grace)
        except asyncio.TimeoutError:
            pass  # still running: killed below, the same way as without a wait
        except asyncio.CancelledError:
            # A shutdown is when a cancel arrives, and nothing of the child
            # may outlive it. The stop is finished below without waiting and
            # with the children recorded before the wait: one whose parent
            # exited since is in no later walk. The cancel goes on after it.
            cancelled = True
        if proc.returncode is not None:
            await _finish_exited()
            if cancelled:
                raise asyncio.CancelledError
            return

    if not force and not cancelled:
        try:
            # POSIX: killpg(getpgid) tears down the whole group (setsid at
            # spawn). Windows: taskkill /T /F walks the child tree instead
            # (no process groups) — platform_compat dispatches both. Async
            # variant offloads the Windows taskkill spawn to
            # subprocess_executor so the event loop keeps ticking while
            # taskkill.exe runs.
            if owns():
                self._kill_sent = (int(platform_compat.SIGTERM), "stop requested")
            logger.info("Sending SIGTERM to ACP PID %s (reason: stop requested)", pid)
            await platform_compat.kill_process_tree_async(pid, platform_compat.SIGTERM)
        except (ProcessLookupError, OSError):
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
            # _kill_escaped_children -> _is_our_child -> _get_start_time/
            # _read_basename spawn `ps` on macOS; run it off the loop.
            await _loop.run_in_executor(
                subprocess_executor(), runtime_process_tree._kill_escaped_children, merged
            )
            return
        except asyncio.TimeoutError:
            pass
    # Force kill (async variant offloads Windows taskkill).
    reason = "forced stop" if force else "SIGTERM timed out"
    if owns():
        self._kill_sent = (int(platform_compat.SIGKILL), reason)
    logger.info("Sending SIGKILL to ACP PID %s (reason: %s)", pid, reason)
    try:
        await platform_compat.kill_process_tree_async(pid, platform_compat.SIGKILL)
    except (ProcessLookupError, OSError):
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass
    await _loop.run_in_executor(
        subprocess_executor(), runtime_process_tree._kill_escaped_children, merged
    )
    try:
        await asyncio.wait_for(proc.wait(), timeout=1.0)
    except asyncio.TimeoutError:
        logger.warning("PID %s did not exit after force kill", pid)
    if cancelled:
        raise asyncio.CancelledError


def _reset_state(self: AcpClient) -> None:
    """Reset all session state (call after process is dead)."""
    cleanup = getattr(self._process, "_windows_cleanup_state", None)
    if platform_compat.IS_WINDOWS and isinstance(
        cleanup, platform_compat._PendingWindowsTreeCleanup
    ):
        if not cleanup.retired:
            self._windows_tree_cleanup_failed = True
            # The receipt the cleanup sweep retires once the tree is drained: the
            # evidence a Bot-chat close retry reads (``windows_receipt_retired``).
            self._windows_cleanup_receipt = cleanup
    if getattr(self, "_windows_tree_cleanup_failed", False) is True:
        logger.warning("Retaining Windows client PID %s after incomplete tree cleanup", self._pid)
        return
    if self._process:
        for pipe in (self._process.stdin, self._process.stdout, self._process.stderr):
            if pipe:
                try:
                    pipe.close()  # type: ignore[union-attr]
                except Exception:
                    # One pipe that fails to close must not stop the others or the cleanup below.
                    pass
    # Claude Code's background tasks ran in the dead process (``acp.raw_sdk_tasks``).
    raw_sdk_tasks.forget_tasks(self)
    # Clean up sandbox temp files (macOS seatbelt profile)
    self._discard_sandbox_cleanup()
    # The process this projection's views were prepared for is dead, so its
    # lease goes now and this home's unleased views are pruned at once,
    # rather than whenever the object is collected or the next spawn prunes
    # (the Kiro IDE lists every view left in the agents directory). The
    # object stays: a frame still being drained may name one of its aliases.
    # A respawn prepares a fresh projection. getattr: clients built without
    # __init__ in tests.
    projection = getattr(self, "_native_skill_projection", None)
    if projection is not None:
        try:
            projection.release()
        except Exception:
            logger.debug("skill projection release failed", exc_info=True)
    # The pi MCP handoff file of a spawn that never reached an established
    # session: one unlink, held for a retry at the next Pi start when it fails.
    handoff_path, _payload = getattr(self, "_pi_mcp_handoff", ("", b""))
    self._pi_mcp_handoff = ("", b"")
    self._pi_mcp_server_names = ()
    self._pi_mcp_refused = ()
    self._pi_switched_off_tools = frozenset()
    if handoff_path:
        from kiro_crew.acp.harness.pi import reset_pi_mcp_handoff

        reset_pi_mcp_handoff(handoff_path)
    # The Copilot CLI launch MCP config of a spawn that never reached initialize
    # (a spawn error after resolve_spawn wrote it): one unlink.
    copilot_config = getattr(self, "_copilot_mcp_config_path", "")
    self._copilot_mcp_config_path = ""
    if copilot_config:
        try:
            os.remove(copilot_config)
        except OSError:
            pass
    # The opencode 2.x launch stamps no server claimed, their claim files, and the
    # failure markers of those that could not run: a stamp carries a server's
    # environment, so all three go with the process.
    stamps = getattr(self, "_opencode_launch_stamps", None) or {}
    for stamp in stamps.values():
        for path in (stamp, claim_marker(stamp), failure_marker(stamp)):
            try:
                os.remove(path)
            except OSError:
                pass
    self._opencode_launch_stamps = {
        name: stamp for name, stamp in stamps.items() if stamp_present(stamp)
    }
    # A backend that seeds a per-session settings file drops its in-memory claim
    # here; the disk half went with ``_discard_settings_seed`` before this ran.
    self._reset_settings_seed_state()
    # Drop the translated MCP array: the spec is read PER SPAWN, which is what
    # lets installing or toggling a server take effect on the next session, so
    # a replacement process must not inherit this one's snapshot.
    self._session_mcp_cache = None
    self._started_servers = None
    # The Connection bridges that array projected end with this process: their
    # proxy entries and launch snapshots go now. A respawn projects fresh ones.
    bridged = getattr(self, "_crew_bridge_snapshots", None)
    self._crew_bridge_snapshots = []
    if bridged:
        from kiro_crew.acp import kas_env_launch

        kas_env_launch.discard_batch([], bridged)
    self._session_mcp_snapshot = None
    self._session_agent_spec = None
    self._member_stub_allowlist = None
    self._pi_worker_stub_names = frozenset()
    self._loaded_capability_template = ""
    self._capability_projection_gaps = ()
    # Per SESSION, not per spawn: a replacement process' session is judged on its
    # own consumed spec, even when it resumes the same id.
    self._confirmed_capability_session = ""
    # Same per-spawn freshness rule as the array above: an edited spec must be
    # what the next session's guard judges, not this one's.
    self._mcp_ref_spec = None
    self._mcp_json_names = ()
    self._mcp_spec_dropped = ()
    self._mcp_launch_left_out = ()
    self._mcp_withheld = ()
    self._mcp_lag_dropped = ()
    self._mcp_stub_lost = ()
    self._spec_denied_tools = frozenset()
    self._spec_shell_allowlist = None
    self._spec_write_allowlist = None
    self._spec_write_cwd = ""
    self._spec_zero_tools = False
    self._session_mcp_unhonoured = frozenset()
    self._session_harness_deny_rules = ()
    # The adapter carries its launch's read-back, so dropping it drops that too.
    self._process_adapter = None
    self._mimocode_governed_stop = None
    self._mimocode_repeats = RepeatedResults()
    # Save PID state before clearing it. A root is confirmed exited only
    # when its own Process reports a reaped return code; a missing or
    # unreadable PID is not enough to reclaim its working directory.
    root_confirmed_dead = bool(self._process and self._process.returncode is not None)
    saved_pid = None if platform_compat.IS_WINDOWS else self._pid
    had_process = self._process is not None or saved_pid is not None
    saved_start_token = self._spawn_start_token
    saved_child_pids = self._child_pids
    self._process = None
    self._pid = None
    self._stdin_stalled = False
    self._spawn_start_token = None
    # The instance id names the process that just ended; a replacement spawn
    # mints its own, so nothing may keep answering with this one in between.
    self._process_instance = ""
    self._scope_unit = ""
    # A walk wedged on the dead PID's /proc entry can never speak for the
    # replacement process, so release it with the oracle it sampled into.
    self._retire_liveness_state()
    self._session_id = None
    self.prompt_unanswered = False
    # The next session is opened (or reloaded) on a new process, and which
    # pictures its conversation carries is not known here.
    self._forget_sent_images()
    # The launches this record holds died with the process whose harness
    # started them (a backgrounded command or Workflow runs in that
    # process's own tree). Carrying it across a respawn would grant the
    # FRESH tree the watchdog's background-work hold — and its hard-ceiling
    # grace — on behalf of work that is already dead. "Never reset per
    # turn" (see __init__) is a statement about turns, not processes.
    self._background_launches = BackgroundLaunchRecord()
    # The cost baseline is deliberately left as it is. What the replacement
    # process's counter starts from depends on how its session opens:
    # session/new starts a fresh ledger at zero (begin_cost_session), while a
    # restore of this same session brings the old ledger back from the
    # harness transcript (restore_cost_session keeps the baseline). Zeroing
    # here re-billed the whole lifetime on the first turn after every resume.
    self._buffer.clear()
    # An approval the dead process asked for has no one left to answer: an
    # ``approve_tool`` on its id must not write an allow to the next process,
    # whose own request ids can repeat it. The same two maps the per-turn
    # clear in ``client_turn`` empties.
    getattr(self, "_permission_options", {}).clear()
    getattr(self, "_permission_gate_events", {}).clear()
    # The replacement process cannot send an abandoned compaction's terminal.
    clear_stale_compaction_state(self)
    self._stderr_lines.clear()
    self._retryable_stderr_line = None
    # A fresh process opens a fresh registration window: cleared WITH the
    # ring, so the latch and the evidence it gates always describe the same
    # child.
    self._prompt_or_tool_seen = False
    if self._stderr_task and not self._stderr_task.done():
        self._stderr_task.cancel()
    self._stderr_task = None
    self._cancelled = False
    self._cancel_ts = 0.0
    self._cancel_grace_secs = _CANCEL_GRACE_SECS
    self._resumed = False
    # _turn_done is deliberately NOT rebuilt here. Its state is the truth
    # about the TURN, not the process: the prompt entries clear() it before
    # ensure_ready(), and ensure_ready() reaches this reset on the
    # dead-process respawn branch -- rebuilding the Event there (set OR
    # unset) would misreport the whole respawned turn. Cleared stays
    # cleared (turn in flight, the shutdown drain must wait for it); set
    # stays set (idle, see __init__). Waiters on the old object also keep
    # their Event instead of being orphaned.
    self._last_stop_reason = ""
    self._pending_oauth_requests.clear()
    self._oauth_emitted_servers.clear()
    # A retired session's report must not be read as the next one's. This
    # view exists to be evidence, and stale evidence is worse than none:
    # the replacement process re-initializes its servers from scratch and
    # will report again. Its reader follows the new one.
    # ``getattr``: a client built without ``__init__`` (tests) has none to retire.
    retired = getattr(self, "_mcp_report", None)
    self._mcp_report = McpSessionReport()
    if retired is not None:
        retired.hand_over(self._mcp_report)
    #: Index into ``_mcp_notifications`` below which frames belong to a PRIOR
    #: session attempt and must not reach the report. See
    #: ``_begin_session_report``.
    self._mcp_report_frame_floor = 0
    # Untrack PIDs from the orphan tracking files — but ONLY those confirmed
    # dead. A child or root still alive after teardown survived the kill
    # (killpg only reaches the kiro-cli process group, so children in other
    # groups can outlive it, and a mid-init crash can race the descendant
    # scan in _kill_process()). Retaining a survivor's entry keeps it visible
    # to the periodic orphan sweep and next-startup cleanup_orphaned_sessions(),
    # which reap it; untracking one would orphan it permanently (all sweep
    # mechanisms key off these files) — the memory-leak this guards against.
    # These untrack helpers live in kiro_crew.session, which imports this
    # module transitively, so they must be imported inline.
    from kiro_crew.session import _untrack_child_pids, _untrack_pid, _untrack_session_pid
    from kiro_crew.session_pid import (
        _pid_gone_or_unmanaged,
        _untrack_pid_if_dead,
        _untrack_root_by_identity,
    )

    survivors: list[int] = []
    if saved_child_pids:
        dead_children = {
            pid: rec for pid, rec in saved_child_pids.items() if _pid_gone_or_unmanaged(pid)
        }
        survivors = [p for p in saved_child_pids if p not in dead_children]
        if dead_children:
            try:
                _untrack_child_pids(dead_children)
            except Exception:
                logger.debug("untracking child PIDs %s failed", list(dead_children), exc_info=True)
        if survivors:
            logger.warning(
                "Retained tracking for %d live child PID(s) that survived "
                "teardown; orphan sweep will reap them: %s",
                len(survivors),
                survivors,
            )
    # Untrack parent kiro-cli PID (only if confirmed dead) -- by IDENTITY,
    # the way AcpRuntime retires on both its paths. "Confirmed dead" is a
    # fact about the process, not about its number: the kernel can hand the
    # number to a root spawned since, and a prefix-matched untrack would take
    # the successor's lines with it. The token read at spawn names the line
    # that is ours; the bare line goes only while the number is dead at that
    # moment. A root whose identity could not be read at spawn keeps the
    # prefix-matched untrack it always had.
    if saved_pid is not None:
        if _pid_gone_or_unmanaged(saved_pid):
            try:
                if saved_start_token:
                    if not _untrack_root_by_identity(saved_pid, saved_start_token):
                        _untrack_pid_if_dead(saved_pid)
                else:
                    _untrack_pid(saved_pid)
                    _untrack_session_pid(saved_pid)
            except Exception:
                logger.debug("untracking PID %s failed", saved_pid, exc_info=True)
        else:
            logger.warning(
                "Retained tracking for live root PID %s that survived "
                "teardown; orphan sweep will reap it",
                saved_pid,
            )
    self._child_pids = {}
    # A job left in the session that the stop could not end is no tracked child: nothing
    # signals it later, but the tree is not gone while it runs. Not probed again here, on
    # the loop: the close retry does that in a worker thread.
    leftovers, self._running_leftovers = getattr(self, "_running_leftovers", ()), ()
    survivors += [p for p in leftovers if p not in survivors]
    # A reset with no process behind it (already reaped by an earlier reset) keeps
    # the verdict that reset wrote, so a tree confirmed dead is not re-read as
    # unconfirmed and an unconfirmed one is not read as dead.
    if had_process:
        self._process_tree_confirmed_dead = root_confirmed_dead and not survivors
        # What a later Bot-chat close retry re-checks (``TreeSurvivors``).
        self._unreaped_pids = tuple(survivors) + (
            (saved_pid,) if saved_pid is not None and not root_confirmed_dead else ()
        )


async def _classify_failed_start(self: AcpClient, classify: Callable[[], Awaitable[_T]]) -> _T:
    """Run one of ``ensure_ready``'s failure-arm classifiers, cleaning up on a cancel.

    Each classifier settles the stderr drain first, which waits, and a cancel
    landing in that wait propagates (see :func:`settle_drain`). The failure arm
    has already decided to discard this child by then, and leaving it would
    keep a live process with a half-built session that the next
    ``ensure_ready`` takes the warm path straight back onto. So the cleanup the
    arm would have run runs before the cancel goes on, with the reset in a
    ``finally`` so a second cancel during the kill still clears the state. A
    cleanup failure is logged rather than raised: it must not replace the
    cancel, which is what the caller is owed.
    """
    try:
        return await classify()
    except asyncio.CancelledError:
        try:
            await self._cleanup_failed_live_spawn()
        except Exception:
            logger.warning("ACP failed-start cleanup after a cancel failed", exc_info=True)
        finally:
            self._reset_state()
        raise


async def _settle_stderr(self: AcpClient, timeout: float = 0.5) -> None:
    """Bounded wait for the stderr drain, so its ring can be read consistently.

    Same budget as the EOF branch of :meth:`_read_message`, lifted here because
    the other failure shapes that reach a classifier -- an ``initialize``
    timeout, an ``OSError`` on the write after the child died -- never pass
    through it. A cancel of the caller propagates; see :func:`settle_drain`.
    """
    await settle_drain(self._stderr_task, timeout)


async def _sandbox_init_failure(self: AcpClient) -> AcpSandboxInitFailed | None:
    """The classified sandbox-init error for this child's stderr, or ``None``.

    Reads the ring buffer rather than the exception: the refusal is printed by
    the child (or by the wrapper that could not start it), and the exception
    that reaches the caller is whatever transport symptom followed -- an EOF,
    an ``initialize`` timeout, a broken pipe.

    Returns ``None`` when nothing was retained, which is the case for a
    restricted-memory session: stderr is not kept there by design, so this
    cannot classify and must not guess. Those sessions keep today's retry
    behaviour rather than getting a made-up verdict.

    Settles the drain first, for the reason the EOF branch of
    ``_read_message`` does: the ring is filled by the drain task while the
    failure that brings us here can arrive from the stdout side or from a
    timeout that never touched it, so a straight read can miss a line already
    in the pipe. Bounded, and swallowing everything except a cancel of the
    caller -- this is already a failure path (see :func:`settle_drain`).
    """
    await self._settle_stderr()
    if not self._stderr_lines:
        return None
    haystack = "\n".join(self._stderr_lines)
    if not is_sandbox_init_failure_output(haystack):
        return None
    # The WHOLE tail, not its last line: the launcher's own refusal line is
    # what corroboration keys on, and a burst can end on the child's generic
    # "failed to spawn" instead. It classifies the tail redacted as one text;
    # the error shows it with a key the child wrapped across two lines masked.
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped

    detail, _ = redact_exfiltration_urls(join_redacting_wrapped(self._stderr_lines))
    detail, _ = redact_credentials(detail)
    classified, _ = redact_exfiltration_urls(haystack)
    classified, _ = redact_credentials(classified)
    return await sandbox_init_failure(
        detail,
        crew_wrap=self._sandbox_wrapped_by_crew,
        mode=self._sandbox_mode,
        extra_hidden_dirs=self._sandbox_hidden_dirs,
        corroboration_output=classified,
    )


async def _delegate_launch_failure(self: AcpClient) -> AcpDelegateLaunchFailed | None:
    """The delegate-launch error for this child's stderr, or ``None``.

    The ``AcpClient`` side of the classification ``AcpRuntime`` latches per
    stderr line: the same shared :func:`delegate_launch_failure_message`
    signature, read off the ring buffer the way :meth:`_sandbox_init_failure`
    reads it, so the two transports cannot disagree about what a
    ``kiro-cli-chat`` launch failure is. ``None`` when nothing was retained (a
    restricted-memory session keeps no stderr by design, so it keeps today's
    behaviour rather than a guessed verdict). The message is fixed wording, so
    no child output rides it and nothing needs redacting.
    """
    await self._settle_stderr()
    if not self._stderr_lines:
        return None
    message = delegate_launch_failure_message("\n".join(self._stderr_lines))
    if message is None:
        return None
    return await delegate_launch_failed(message)


async def _registration_throttle_line(self: AcpClient) -> str | None:
    """One redacted stderr line showing a throttled registration, or ``None``.

    Refuses to classify once this process has produced a non-thinking text
    chunk or dispatched a tool (``_prompt_or_tool_seen``): the transient
    verdict this evidence buys licenses the retry ladders to act, and a
    stale throttle line surviving in the ring past real work must never
    hand that verdict to a death whose replay could repeat side effects.
    The latch clears with the ring on respawn, so a recovered throttle
    followed by a fresh child opens a fresh window.

    Returns ``None`` when nothing was retained, which is the case for a
    restricted-memory session: stderr is not kept there by design, so this
    cannot classify and must not guess. Those sessions keep the generic
    death surface rather than getting a made-up verdict.

    Settles the drain first, for the reason :meth:`_sandbox_init_failure`
    does: the ring is filled by the drain task while the death that brings
    us here is discovered on the stdout side, so a straight read can miss a
    line already in the pipe. Redacted before it leaves: the line rides an
    exception message that reaches session cards and persisted errors, and
    child stderr is untrusted subprocess output that can echo a credential.
    """
    if getattr(self, "_prompt_or_tool_seen", True):
        return None
    await self._settle_stderr()
    if not self._stderr_lines:
        return None
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped, shown_line

    tail = "\n".join(self._stderr_lines)
    line = registration_throttle_line(tail)
    if line is None:
        return None
    # Redacted alone below, the line could keep half of a key the child wrapped
    # across two lines, so it is quoted from the tail with that key masked.
    line = shown_line(tail, join_redacting_wrapped(self._stderr_lines), line)
    line, _ = redact_exfiltration_urls(line)
    line, _ = redact_credentials(line)
    return line


async def _kill_process_ending_leftovers(self: AcpClient, **kill_kwargs: Any) -> None:
    """Run ``_kill_process(**kill_kwargs)`` and end the jobs the root left in its session.

    Every stop of a live agent goes through here: ``shutdown``, a failed start or fresh
    conversation, and the stops that end one mid-session (a gate tripwire, a stalled tool
    or stdin, a steer loop that ignored its cancel). A job the agent's shell left running
    sits in the root's session but outside its tree: no walk from the root finds it and
    no group signal reaches it, so the kill alone leaves it running after the session.
    ``kill_ending_session_leftovers`` ends it once the root is gone. The keywords pass
    through unchanged, because the claude idle reader wraps ``_kill_process`` in a
    function that takes only ``force``.

    A stop that awaits before it kills passes ``process`` (with its ``start_time`` and
    ``child_pids``), captured before that await: the session read and the kill then
    target that process alone, through the class's ``_kill_process``, and the idle
    reader is cancelled only while that process is still this client's.

    A job that could not be ended is kept in ``_running_leftovers`` for ``_reset_state``,
    which writes the verdict on the process after this, unless a replacement has taken
    the process's place: the verdict is then the replacement's.
    """
    captured = kill_kwargs.get("process")
    kill: Callable[[], Awaitable[None]]
    if captured is None:
        for key in ("process", "start_time", "child_pids"):
            kill_kwargs.pop(key, None)
        process = getattr(self, "_process", None)
        start_id = getattr(self, "_start_time", None)
        kill = functools.partial(self._kill_process, **kill_kwargs)
    else:
        process = captured
        start_id = kill_kwargs.get("start_time")

        async def kill_captured() -> None:
            if captured is getattr(self, "_process", None):
                self._cancel_idle_reader()
            await type(self)._kill_process(self, **kill_kwargs)

        kill = kill_captured

    def note_running_leftovers(pids: tuple[int, ...]) -> None:
        if process is getattr(self, "_process", None):
            self._running_leftovers = pids

    await kill_ending_session_leftovers(
        process.pid if process is not None and process.returncode is None else None,
        start_id,
        kill,
        note_running_leftovers,
    )


async def shutdown(self: AcpClient) -> None:
    """Gracefully stop the ACP process."""
    # This session is ending for good (a rekey reuses the runtime and never
    # calls shutdown), so drop its agent binding: the cache then holds only
    # live sessions and a long-lived one is never pushed out by newer ones.
    forget_agent_binding(getattr(self, "_stub_session_token", ""))
    if self._process is not None:
        self._process_tree_confirmed_dead = False
    # Tear down an in-flight entitlement probe first: its throwaway client
    # spawned its OWN kiro-cli (and whatever MCP servers that started), and
    # nothing else reaps it -- `_kill_process` below kills only THIS session's
    # tree. Cancelling the future runs `_probe_advertised_models`'s `finally`,
    # which shields the probe client's own `shutdown()`, so the probe process
    # dies with the client that spawned it instead of outliving it ~270s (or,
    # on loop teardown, forever, until the next-startup PID sweep). Bounded so
    # a wedged probe cannot hold this shutdown.
    inflight = getattr(self, "_entitlement_probe_inflight", None)
    if inflight is not None and not inflight.done():
        from kiro_crew.acp.runtime import _TERMINATE_TIMEOUT

        inflight.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(inflight), timeout=_TERMINATE_TIMEOUT)
        except (Exception, asyncio.CancelledError):
            logger.debug("entitlement probe teardown on shutdown failed", exc_info=True)
    # `_reset_state` in a `finally`, because `_kill_process` can leave
    # through several doors: it awaits four `run_in_executor` calls (child
    # scan, record capture, escaped-child sweep) that are not individually
    # guarded, `subprocess_executor()` refuses new work once the loop is
    # tearing down, and `asyncio.CancelledError` is a `BaseException` --
    # shutdown being exactly when cancellation arrives.
    #
    # Nothing retries. Every caller treats this as terminal and drops the
    # client immediately afterwards (`AcpWorker` and `_shutdown_quietly`
    # both `except Exception: log` and then set their reference to None), so
    # a skipped reset is permanent: the pipes stay open, the sandbox temp
    # files stay on disk, and for the claude backend
    # `.claude/settings.local.json` -- written to hold `bypassPermissions`
    # for the session -- survives the process it belonged to.
    #
    # Running it after a failed kill is safe by construction: `_reset_state`
    # untracks only PIDs it confirms dead and deliberately RETAINS tracking
    # for survivors so the orphan sweep still reaps them.
    #
    # For kiro-cli the kill waits first. The child has just read EOF on stdin,
    # which is the ordinary end of an ACP session, and kiro-cli removes its
    # session lock on it: it is given `_EOF_EXIT_GRACE_SECS` to exit, and one
    # still running then is killed. Every other backend is killed at once,
    # with the plain `force=True` call: the claude idle reader wraps
    # `_kill_process` in a function that takes only that keyword, and a gateway
    # stop closes these sessions in batches inside one time budget, where a
    # wait per session could leave the later ones unclosed.
    #
    # What the root left in its session outside its tree is ended once the kill
    # has returned or raised (`_kill_process_ending_leftovers`).
    try:
        if self._is_kiro:
            await self._kill_process_ending_leftovers(force=True, exit_grace=_EOF_EXIT_GRACE_SECS)
        else:
            await self._kill_process_ending_leftovers(force=True)
    finally:
        await self._discard_bound_workspace()
        # `finally` for the same reason the kill above has one: `_reset_state`
        # untracks the PIDs and must run even if the seed's await is cancelled.
        # The settle is shielded, so the disk half completes either way.
        try:
            await self._discard_settings_seed()
        finally:
            self._reset_state()  # untracks all PIDs (root + children)


def _retire_liveness_state(self: AcpClient) -> None:
    """Release the tracked consult and swap in a fresh, configured oracle.

    Both boundaries that drop a movement baseline — turn start in
    ``_prompt_loop`` under ``_turn_lock``, and process reset — retire rather
    than ``reset()``,
    and both must retire the future TOGETHER with the oracle. Their lifetimes
    cannot diverge: if only the oracle were replaced, a walk wedged during the
    previous turn would answer every later poll with "prior consult still in
    flight", so the new turn never samples its own process and the 90s cutoff
    completes it early — the truncation this gate exists to prevent.

    Releasing the future costs at most one abandoned worker per boundary
    instead of per silent read, which is the bound this gate is actually for.
    A walk submitted through ``_consult_liveness_model_wait`` already carries a
    retrieval callback from submission time, so its eventual exception is
    consumed even though nobody awaits it any more; the consume/attach here
    additionally covers a future that did not come from that path.

    ``fresh()`` carries the configuration over: a default-constructed
    replacement would silently repoint a caller-supplied /proc root, clock or
    sampling interval. ``getattr`` because the low-level PID lifecycle tests
    build clients with ``__new__``.
    """
    prior_consult = getattr(self, "_consult_future", None)
    self._consult_future = None
    if prior_consult is not None:
        if prior_consult.done():
            _consume_future_exception(prior_consult)
        else:
            prior_consult.add_done_callback(_consume_future_exception)
    retiring = getattr(self, "_liveness_oracle", None)
    self._liveness_oracle = retiring.fresh() if retiring is not None else LivenessOracle()
