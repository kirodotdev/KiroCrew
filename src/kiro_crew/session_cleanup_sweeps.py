"""The leftover sweeps a cleanup tick runs: the shell audit log, staged temps, member pid
bindings, the bytecode cache, sandbox artifacts, session roots and the session token
mappings.

Each function here is a ``SessionCleanup`` method: the class binds it by name
(``session_cleanup.py``), so it reads and writes the cleanup's own state on the
instance, and a patch of the method on the class or on an instance reaches every
caller. It logs under ``kiro_crew.session_cleanup``.
"""

from __future__ import annotations

import asyncio

from kiro_crew import session_cleanup_token_sweep as _token_sweep


async def _sweep_session_roots(self) -> None:
    try:
        roots_killed = await asyncio.get_running_loop().run_in_executor(
            self._deps.get_subprocess_executor(),
            self._deps.cleanup_orphaned_session_roots,
        )
        if roots_killed:
            self._deps.logger.info(
                "Periodic sweep: cleaned %d orphaned session root processes",
                roots_killed,
            )
    except Exception:
        pass


async def _sweep_sandbox_artifacts(self) -> None:
    try:
        sandbox_removed = await asyncio.get_running_loop().run_in_executor(
            self._deps.get_maintenance_executor(),
            self._deps.cleanup_stale_sandbox_profiles,
        )
        if sandbox_removed:
            self._deps.logger.info(
                "Periodic sweep: removed %d stale sandbox artifacts",
                sandbox_removed,
            )
    except Exception as exc:
        self._deps.logger.debug(
            "sandbox launcher sweep failed: %s",
            type(exc).__name__,
        )


async def _maybe_sweep_session_token_mappings(self) -> None:
    await _token_sweep.maybe_sweep_session_token_mappings(self)


async def _sweep_session_token_mappings(self) -> None:
    """Retract aged ``session_token_*.sig`` mappings (``session_cleanup_token_sweep``)."""
    await _token_sweep.sweep_session_token_mappings(self)


async def _sweep_member_pid_bindings(self) -> None:
    """Collect aged per-pid member-memory binding records.

    A removed routing path wrote one record per agent process and deleted
    none, and nothing else sweeps them, so they accumulate for the install's
    life (165,975 files measured on an operator host). The pass itself is in
    ``member_memory_auth.prune_legacy_member_pid_bindings``; it needs a caller
    on a bounded cadence, which is what this one is. Blocking unlinks, so it
    runs on the maintenance executor for the same reason the session-pid
    mapping sweep does: the directory is same-uid agent-writable, and
    filesystem work over such a path on the event loop parks the gateway.
    """
    try:
        removed = await asyncio.get_running_loop().run_in_executor(
            self._deps.get_maintenance_executor(),
            self._deps.prune_member_pid_bindings,
        )
        if removed:
            self._deps.logger.info(
                "Periodic sweep: pruned %d stale member-memory pid binding(s)",
                removed,
            )
    except Exception as exc:
        self._deps.logger.debug(
            "member-memory pid binding sweep failed: %s",
            type(exc).__name__,
        )


async def _sweep_session_staging_temps(self) -> None:
    """Reclaim staging temps a killed writer left in the sessions directory.

    A writer that is killed between staging a transcript and renaming it into
    place leaves the staging file behind, and no in-process handler can remove
    it. The same pass prunes ``*.jsonl.lock`` sentinels whose transcript is
    gone and which no process holds. The pass is
    ``session_staging_sweep.sweep_session_staging_temps``, age-gated so a live
    write is never touched. Blocking filesystem work over
    an agent-writable directory, so it runs on the maintenance executor like
    the other sweeps.
    """
    try:
        removed = await asyncio.get_running_loop().run_in_executor(
            self._deps.get_maintenance_executor(),
            self._deps.sweep_session_staging_temps,
        )
        if removed:
            self._deps.logger.info(
                "Periodic sweep: removed %d orphaned session staging/lock file(s)",
                removed,
            )
    except Exception as exc:
        self._deps.logger.debug(
            "session staging temp sweep failed: %s",
            type(exc).__name__,
        )


async def _sweep_shell_audit_log(self) -> None:
    """Bound the bundled shell-audit hook's ``audit.log``.

    The hook in ``config/defaults.json`` is one shell append with no size
    check, so nothing on the writing side ever bounds the file. The bound is
    ``shell_audit_log.rotate_shell_audit_log`` (one ``.1`` generation at a
    named cap, try-locked, never raises); it needs a caller on a bounded
    cadence, which is what this tick is -- the same cadence that retracts
    session-pid mappings, capped by :data:`MAX_TICK_INTERVAL_SECS`, so the
    live file can overshoot the cap by at most one tick's worth of shell
    activity. On the maintenance executor for the same reason as its
    siblings: the data home is same-uid agent-writable, and a stat plus a
    rename over such a path is filesystem work the event loop must not do.
    """
    try:
        rotated = await asyncio.get_running_loop().run_in_executor(
            self._deps.get_maintenance_executor(),
            self._deps.rotate_shell_audit_log,
        )
        if rotated:
            self._deps.logger.info(
                "Periodic sweep: rotated the shell audit log; one previous generation kept"
            )
    except Exception as exc:
        self._deps.logger.debug(
            "shell audit log sweep failed: %s",
            type(exc).__name__,
        )


async def _maybe_prune_pycache(self) -> None:
    now = self._deps.monotonic()
    last = self.state.last_pycache_gc
    if last is not None and now - last < self._deps.get_pycache_gc_interval_secs():
        return

    # Stamp before the walk so a failed prune retries at the bounded GC
    # cadence, not on every cleanup tick.
    self.state.last_pycache_gc = now
    try:
        removed, freed = await asyncio.get_running_loop().run_in_executor(
            self._deps.get_maintenance_executor(),
            self._deps.prune_pycache,
        )
        if removed:
            self._deps.logger.info(
                "Periodic sweep: pruned %d bytecode-cache files (%d MiB)",
                removed,
                freed // (1024 * 1024),
            )
    except Exception as exc:
        self._deps.logger.debug(
            "bytecode-cache GC failed: %s",
            type(exc).__name__,
        )
