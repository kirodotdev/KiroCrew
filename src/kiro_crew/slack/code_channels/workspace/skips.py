"""Why a channel has no worktree, and when that answer is asked again.

A skip is *settled* when binding again at once would decide the same. Git
refusing to open the project folder is settled too, so the session runs in its
project, but the folder's owner can fix it (``git init``, a ``safe.directory``
entry, a permission change). :class:`SkipRecheck` asks git again at most once
per :data:`RECHECK_SECS`, so a fixed folder gets its worktree on a later turn.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.slack.code_channels.workspace import git_ops
from kiro_crew.slack.code_channels.workspace.store import WorkspaceRecord

if TYPE_CHECKING:
    from kiro_crew.slack.code_channels.workspace.service import ProjectReader

WORKTREE_REFUSED = "worktree_refused"  # git_ops.WorktreeRefused: the repository refuses one
#: ``worktree_skipped`` reasons that are git refusing to open the project folder
#: at all: settled, and re-checked, because the owner can fix the folder.
_GIT_REFUSALS = frozenset(
    {
        "not_a_repo",
        "broken_gitfile",
        "git_dubious_ownership",
        "git_permission_denied",
        "git_probe_failed",
    }
)
#: ``worktree_skipped`` reasons that describe the project or host, so binding
#: again at once would decide the same. Any other reason is a git error and is
#: retried, at most :data:`_MAX_BIND_ATTEMPTS` times in all.
_SETTLED_SKIPS = _GIT_REFUSALS | {
    "",
    "no_project",
    "project_missing",
    "sensitive_path",
    "sandbox_unavailable",
    WORKTREE_REFUSED,
}
_MAX_BIND_ATTEMPTS = 3
#: The least time between two re-checks of one channel's refused folder: a
#: project that is no repository on purpose costs one git probe per interval.
RECHECK_SECS = 60.0


def worktree_settled(record: WorkspaceRecord) -> bool:
    """Whether the channel's session can run now: it has its worktree, its
    project needs none (a settled skip), or every bind attempt failed. A git
    error is unsettled only while a retry is left: once the attempts are spent
    no later turn could get a worktree, so the session runs in its project."""
    return (
        bool(record.worktree)
        or record.worktree_skipped in _SETTLED_SKIPS
        or record.bind_attempts >= _MAX_BIND_ATTEMPTS
    )


def skip_for(refusal: str) -> str:
    """The ``worktree_skipped`` reason for a ``git_ops.toplevel_or_refusal`` code."""
    return "not_a_repo" if refusal == "not_a_git_repository" else refusal


def _refusal_changed(project: str, skipped: str) -> bool:
    """Blocking: whether binding ``project`` now would decide other than ``skipped``.

    A repository with no commit yet still counts as refused: a bind there settles
    on :data:`WORKTREE_REFUSED`, which is never asked again, so the first commit
    after a ``git init`` would come too late. A probe that fails changes nothing.
    """
    try:
        path = os.path.realpath(project)
        if not os.path.isdir(path):
            return False
        root, refusal, _line = git_ops.toplevel_or_refusal(path)
        if not root:
            return skip_for(refusal) != skipped
        return any(git_ops.resolve_commit(root, r) for r in ("HEAD", "refs/remotes/origin/HEAD"))
    except (git_ops.SandboxUnavailable, subprocess.TimeoutExpired, OSError):
        return False


class SkipRecheck:
    """Asks git again about a refused project folder, for ``WorkspaceService``.

    Its state, clock and project reader are the service's own.
    """

    if TYPE_CHECKING:
        _binds: dict[str, asyncio.Future[WorkspaceRecord | None]]
        _rechecked: dict[str, float]
        _clock: Callable[[], float]
        _project_of: ProjectReader | None

        async def _session_project(self, binding: Any) -> str: ...

    async def _skip_outdated(self, record: WorkspaceRecord, binding: Any) -> bool:
        """Whether git answers the stored refusal differently now, so bind again.

        The first check in a process is always due, so a restart re-checks. A
        session that has moved to another project keeps it: a bind would move
        the session out of the project its user picked.
        """
        if record.worktree or record.worktree_skipped not in _GIT_REFUSALS:
            return False
        if record.key in self._binds:
            return True  # a bind is replacing this answer: the caller joins it
        last = self._rechecked.get(record.key)
        if last is not None and self._clock() - last < RECHECK_SECS:
            return False
        project = record.resolved_project or record.project_dir
        if self._project_of is not None and binding.session_key:
            current = await self._session_project(binding)
            if not current or not await asyncio.to_thread(
                lambda: os.path.realpath(current) == os.path.realpath(project)
            ):
                return False
        self._rechecked[record.key] = self._clock()
        return await asyncio.to_thread(_refusal_changed, project, record.worktree_skipped)
