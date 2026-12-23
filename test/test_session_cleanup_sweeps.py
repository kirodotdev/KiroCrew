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


#: (sweep, the dependency its pass is, what the pass answers when it removed something)
SWEEPS: list[tuple[Callable[..., Any], str, Any]] = [
    (sweeps._sweep_sandbox_artifacts, "cleanup_stale_sandbox_profiles", 3),
    (sweeps._sweep_member_pid_bindings, "prune_member_pid_bindings", 3),
    (sweeps._sweep_session_staging_temps, "sweep_session_staging_temps", 3),
    (sweeps._sweep_session_roots, "cleanup_orphaned_session_roots", 3),
    (sweeps._sweep_shell_audit_log, "rotate_shell_audit_log", True),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("sweep", "dep", "removed"), SWEEPS, ids=[row[1] for row in SWEEPS])
async def test_a_sweep_reports_what_it_removed_and_a_failed_pass_raises_nothing(
    sweep, dep, removed
) -> None:
    told = _cleanup(**{dep: lambda: removed})
    await sweep(told)
    (line,) = told._deps.logger.info.call_args_list
    assert line.args[1:] == (() if removed is True else (removed,))
    quiet = _cleanup(**{dep: lambda: type(removed)(0)})
    await sweep(quiet)
    quiet._deps.logger.info.assert_not_called()
    failing = _cleanup(**{dep: _fails})
    await sweep(failing)
    failing._deps.logger.info.assert_not_called()
    # The failure is logged by its type only; the session-root sweep swallows it silently.
    logged = [call.args[1:] for call in failing._deps.logger.debug.call_args_list]
    assert logged == ([] if sweep is sweeps._sweep_session_roots else [("OSError",)])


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
