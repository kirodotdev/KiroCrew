"""Git's lazily created worktree config scope, classified as the gateway does (seam level 21).

With ``extensions.worktreeConfig=true`` git also reads ``$GIT_DIR/config.worktree``,
which it creates only when something is first written there, and a ``git config
--worktree`` probe of the absent file exits non-zero. A fail-closed guard (a filter
driver check, say) would read that as "cannot be proven safe" and refuse a healthy
repository. :func:`worktree_probe_failure_is_empty_scope` is the gateway's own answer
(``kiro_crew.git_worktree_scope``), the one the gateway's own guards of that shape ask.

Probe first, classify after: run the ``--worktree`` probe, and only when it fails ask
this, so a ``config.worktree`` written after a check is still read by the probe.
"""

from __future__ import annotations

from kiro_crew import git_worktree_scope

__all__ = ["worktree_probe_failure_is_empty_scope"]


def worktree_probe_failure_is_empty_scope(gitdir: str, base: str) -> bool:
    """Whether a FAILED ``git config --worktree`` probe only met the absent, empty scope.

    ``kiro_crew.git_worktree_scope.worktree_probe_failure_is_empty_scope``, looked up at
    call time. *gitdir* is the raw, unstripped stdout of ``git rev-parse
    --absolute-git-dir`` (decoded with ``errors="surrogateescape"``), or ``""`` when
    that probe failed; *base* anchors a relative answer. ``True`` only when
    ``config.worktree`` is absent; any entry there, an ``lstat`` error or an empty
    *gitdir* answers ``False``, so the caller keeps its refusal. It runs an ``lstat``:
    call it off the event loop.
    """
    return bool(git_worktree_scope.worktree_probe_failure_is_empty_scope(gitdir, base))
