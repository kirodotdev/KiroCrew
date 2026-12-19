"""The cleanup tick's leftover sweeps (``session_cleanup_sweeps``).

Each sweep runs its pass on an executor, logs a count only when it removed
something, and logs the failure's type, never raises, when the pass fails. The
bytecode-cache prune runs at most once per GC interval and stamps before it runs.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import MagicMock

import pytest

from kiro_crew import session_cleanup_sweeps as sweeps


def _cleanup(**deps: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "get_subprocess_executor": lambda: None,
        "get_maintenance_executor": lambda: None,
        "logger": MagicMock(),
    }
    base.update(deps)
    return SimpleNamespace(_deps=SimpleNamespace(**base), state=SimpleNamespace())


def _fails() -> int:
    raise OSError("pass failed")


#: (sweep, the dependency its pass is, the count's info text, the failure's debug text)
SWEEPS: list[tuple[Callable[..., Any], str, str, str]] = [
    (
        sweeps._sweep_sandbox_artifacts,
        "cleanup_stale_sandbox_profiles",
        "Periodic sweep: removed %d stale sandbox artifacts",
        "sandbox launcher sweep failed: %s",
    ),
    (
        sweeps._sweep_member_pid_bindings,
        "prune_member_pid_bindings",
        "Periodic sweep: pruned %d stale member-memory pid binding(s)",
        "member-memory pid binding sweep failed: %s",
    ),
    (
        sweeps._sweep_session_staging_temps,
        "sweep_session_staging_temps",
        "Periodic sweep: removed %d orphaned session staging/lock file(s)",
        "session staging temp sweep failed: %s",
    ),
]
IDS = ["sandbox", "member-pid", "staging"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("sweep", "dep", "info", "debug"), SWEEPS, ids=IDS)
async def test_a_sweep_that_removed_files_logs_its_count(sweep, dep, info, debug) -> None:
    cleanup = _cleanup(**{dep: lambda: 3})
    await sweep(cleanup)
    cleanup._deps.logger.info.assert_called_once_with(info, 3)
    cleanup._deps.logger.debug.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("sweep", "dep", "info", "debug"), SWEEPS, ids=IDS)
async def test_a_sweep_that_removed_nothing_logs_nothing(sweep, dep, info, debug) -> None:
    cleanup = _cleanup(**{dep: lambda: 0})
    await sweep(cleanup)
    cleanup._deps.logger.info.assert_not_called()
    cleanup._deps.logger.debug.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("sweep", "dep", "info", "debug"), SWEEPS, ids=IDS)
async def test_a_failed_sweep_logs_the_failure_type_and_raises_nothing(
    sweep, dep, info, debug
) -> None:
    cleanup = _cleanup(**{dep: _fails})
    await sweep(cleanup)
    cleanup._deps.logger.debug.assert_called_once_with(debug, "OSError")
    cleanup._deps.logger.info.assert_not_called()


@pytest.mark.asyncio
async def test_the_session_root_sweep_logs_its_count_and_swallows_a_failure() -> None:
    cleanup = _cleanup(cleanup_orphaned_session_roots=lambda: 2)
    await sweeps._sweep_session_roots(cleanup)
    cleanup._deps.logger.info.assert_called_once_with(
        "Periodic sweep: cleaned %d orphaned session root processes", 2
    )
    failing = _cleanup(cleanup_orphaned_session_roots=_fails)
    await sweeps._sweep_session_roots(failing)
    failing._deps.logger.info.assert_not_called()


@pytest.mark.asyncio
async def test_the_shell_audit_log_sweep_logs_a_rotation_and_a_failure() -> None:
    cleanup = _cleanup(rotate_shell_audit_log=lambda: True)
    await sweeps._sweep_shell_audit_log(cleanup)
    cleanup._deps.logger.info.assert_called_once_with(
        "Periodic sweep: rotated the shell audit log; one previous generation kept"
    )
    quiet = _cleanup(rotate_shell_audit_log=lambda: False)
    await sweeps._sweep_shell_audit_log(quiet)
    quiet._deps.logger.info.assert_not_called()
    failing = _cleanup(rotate_shell_audit_log=_fails)
    await sweeps._sweep_shell_audit_log(failing)
    failing._deps.logger.debug.assert_called_once_with(
        "shell audit log sweep failed: %s", "OSError"
    )


def _pycache(now: float, last: float | None, prune: Callable[[], Any]) -> SimpleNamespace:
    cleanup = _cleanup(
        monotonic=lambda: now,
        get_pycache_gc_interval_secs=lambda: 100.0,
        prune_pycache=prune,
    )
    cleanup.state.last_pycache_gc = last
    return cleanup


@pytest.mark.asyncio
async def test_a_pycache_prune_inside_its_interval_does_not_run() -> None:
    prune = MagicMock(return_value=(1, 0))
    cleanup = _pycache(now=150.0, last=100.0, prune=prune)
    await sweeps._maybe_prune_pycache(cleanup)
    prune.assert_not_called()
    assert cleanup.state.last_pycache_gc == 100.0


@pytest.mark.asyncio
async def test_a_due_pycache_prune_stamps_runs_and_logs_whole_mebibytes() -> None:
    cleanup = _pycache(now=300.0, last=100.0, prune=lambda: (4, 3 * 1024 * 1024 + 5))
    await sweeps._maybe_prune_pycache(cleanup)
    assert cleanup.state.last_pycache_gc == 300.0
    cleanup._deps.logger.info.assert_called_once_with(
        "Periodic sweep: pruned %d bytecode-cache files (%d MiB)", 4, 3
    )


@pytest.mark.asyncio
async def test_a_failed_pycache_prune_keeps_its_stamp_and_logs_the_failure() -> None:
    cleanup = _pycache(now=50.0, last=None, prune=_fails)
    await sweeps._maybe_prune_pycache(cleanup)
    assert cleanup.state.last_pycache_gc == 50.0
    cleanup._deps.logger.debug.assert_called_once_with("bytecode-cache GC failed: %s", "OSError")
    cleanup._deps.logger.info.assert_not_called()
