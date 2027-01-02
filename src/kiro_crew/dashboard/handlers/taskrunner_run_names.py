"""What names a Task Runner run: its id or name in a route, one attempt of it, the name a person types.

Pure functions. :mod:`kiro_crew.dashboard.handlers.taskrunner` imports them, and callers and
tests read and replace them there.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.taskrunner import TaskRunner


def _canonical_task_reference(runner: TaskRunner, reference: str, *, first: bool = False) -> str:
    runs = runner._runs
    if reference in runs:
        return reference
    matches = [run for run in runs.values() if run.name == reference]
    return matches[0 if first else -1].task_id if matches else reference


#: Statuses a run passes through on its way to the one it settles on during cleanup.
_SETTLING_STATUS = {"cancelling": "cancelled", "pausing": "paused"}


def _completion_identity(run, branch: str) -> tuple[str, float, str, str]:
    """One run attempt in one state: executing, resuming and retrying each stamp a new start.

    The status separates a click while the run is still going from a click on its
    outcome, so the outcome's results and prompt reach a chat of their own. A
    status the run settles out of during cleanup counts as the one it settles on.
    The finish time is not part of it: the runner announces a completion and then
    stamps the finish time again once its sessions are cleaned up, so a click on
    either side of that cleanup is still the same attempt.
    """
    status = _SETTLING_STATUS.get(run.status, run.status)
    return (run.task_id, run.started_at, status, branch)


def parse_run_name(value: object) -> tuple[str | None, str | None]:
    """Return ``(value.strip(), None)`` for a string run name, else ``(None, error)``.

    The trimmed name may be empty; each caller keeps its own rule for that.
    """
    if not isinstance(value, str):
        return None, "name must be a string"
    return value.strip(), None
