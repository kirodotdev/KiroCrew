"""Host-local helpers for an app's own process: no gateway call, no host authority.

These are the parts of Kiro Crew's backend SDK (``kiro_crew.apps.backend_sdk``) that an
app can run by itself, carried here so an app that does not import ``kiro_crew`` (one
that runs on a gateway with no Python of its own) keeps the same behaviour. Standard
library only; importing this subpackage loads none of the HTTP clients' dependencies.

* Platform flags: :data:`IS_POSIX`, :data:`IS_WINDOWS`, :data:`IS_MACOS`,
  :data:`IS_LINUX`.
* Files: :func:`is_link_or_junction` (a Windows junction counts as a link),
  :func:`open_file_no_reparse` (``O_NOFOLLOW``; a reparse point refused on Windows).
* Processes: :func:`kill_and_reap` (kill a child's group and reap it, cancellation
  re-delivered), :func:`kill_process_tree` (with the broadcast guard),
  :func:`process_descendants` (one snapshot, taken before the kill),
  :func:`pid_identity_alive` and :func:`current_process_identity` (never
  ``os.kill(pid, 0)`` on Windows, where it terminates the target).
* Tools: :func:`trusted_git_bin`, :func:`trusted_system_bin` (fixed system folders,
  never ``PATH``).
* Threads: :func:`blocking_pool` (a pool whose ``submit`` never waits on a thread start).
* Git: :class:`GitHookScanError`, :func:`git_hook_disable_args_unsandboxed` and its
  async form (config hooks turned off by name, for a git this process runs),
  :func:`config_hook_disable_args` (the same listing through a caller's runner), and
  :func:`reap_stale_tmp_packs`.

What needs the host's authority (its OS sandbox, its audit log, its owner gate) is not
here: a git call that runs inside the host's sandbox lists its hook names inside that
sandbox, through the host.

Each name is a copy of the host's implementation, so a check the host tightens later
reaches an app only through a new release of this package.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ._native import IS_LINUX, IS_MACOS, IS_POSIX, IS_WINDOWS
    from .files import is_link_or_junction, open_file_no_reparse
    from .git import (
        TMP_PACK_MAX_AGE_S,
        GitHookScanError,
        config_hook_disable_args,
        git_hook_disable_args_unsandboxed,
        git_hook_disable_args_unsandboxed_async,
        reap_stale_tmp_packs,
    )
    from .liveness import current_process_identity, pid_exists, pid_identity_alive
    from .pools import EnqueueOnlyThreadPoolExecutor, blocking_pool
    from .processes import (
        REAP_TIMEOUT_SECS,
        kill_and_reap,
        kill_popen_tree,
        kill_process_tree,
        kill_process_tree_async,
        process_descendants,
        run_killing_tree_on_timeout,
    )
    from .tools import trusted_git_bin, trusted_system_bin, trusted_system_bin_quiet

#: name -> the submodule that defines it. Loaded on first use, so a caller that imports
#: one submodule (Kiro Crew's thread pools import ``pools`` alone) loads only that one.
_LAZY: dict[str, str] = {
    "IS_LINUX": "_native",
    "IS_MACOS": "_native",
    "IS_POSIX": "_native",
    "IS_WINDOWS": "_native",
    "is_link_or_junction": "files",
    "open_file_no_reparse": "files",
    "TMP_PACK_MAX_AGE_S": "git",
    "GitHookScanError": "git",
    "config_hook_disable_args": "git",
    "git_hook_disable_args_unsandboxed": "git",
    "git_hook_disable_args_unsandboxed_async": "git",
    "reap_stale_tmp_packs": "git",
    "current_process_identity": "liveness",
    "pid_exists": "liveness",
    "pid_identity_alive": "liveness",
    "EnqueueOnlyThreadPoolExecutor": "pools",
    "blocking_pool": "pools",
    "REAP_TIMEOUT_SECS": "processes",
    "kill_and_reap": "processes",
    "kill_popen_tree": "processes",
    "kill_process_tree": "processes",
    "kill_process_tree_async": "processes",
    "process_descendants": "processes",
    "run_killing_tree_on_timeout": "processes",
    "trusted_git_bin": "tools",
    "trusted_system_bin": "tools",
    "trusted_system_bin_quiet": "tools",
}


def __getattr__(name: str) -> Any:
    owner = _LAZY.get(name)
    if owner is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f"{__name__}.{owner}"), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_LAZY})


__all__ = [
    "IS_LINUX",
    "IS_MACOS",
    "IS_POSIX",
    "IS_WINDOWS",
    "REAP_TIMEOUT_SECS",
    "TMP_PACK_MAX_AGE_S",
    "EnqueueOnlyThreadPoolExecutor",
    "GitHookScanError",
    "blocking_pool",
    "config_hook_disable_args",
    "current_process_identity",
    "git_hook_disable_args_unsandboxed",
    "git_hook_disable_args_unsandboxed_async",
    "is_link_or_junction",
    "kill_and_reap",
    "kill_popen_tree",
    "kill_process_tree",
    "kill_process_tree_async",
    "open_file_no_reparse",
    "pid_exists",
    "pid_identity_alive",
    "process_descendants",
    "reap_stale_tmp_packs",
    "run_killing_tree_on_timeout",
    "trusted_git_bin",
    "trusted_system_bin",
    "trusted_system_bin_quiet",
]
