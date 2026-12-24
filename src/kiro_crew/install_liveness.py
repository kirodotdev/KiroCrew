"""Whether the install THIS process was imported from still exists.

An update installs the next version beside the running one and later prunes
the old directory, while long-lived processes started from it keep running.
Everything they already imported keeps working; everything they import LATER
fails with ``ModuleNotFoundError: No module named 'kiro_crew.<x>'`` -- the
package object is still in ``sys.modules`` but the file behind the submodule is
gone. A process in that state cannot heal itself: every lazily imported verb
stays broken until it is replaced.

Stdlib-only and imported at boot by the processes that consult it, so the
check itself can never be the import that fails after a prune.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

#: Set by the MCP gateway pool on every backend it spawns. Only there does an
#: exit lead to a respawn: the pool records the death and relaunches on the
#: next call. A server kiro-cli launched directly (the default, pool-less
#: topology) has no respawner, so exiting would take its tools away for the
#: rest of the session. Not ``KIROCREW_SPAWNED``: that marker is also set on
#: agent runtimes and so is inherited by the servers they launch directly.
#: A compile-time constant, so it cannot split or collapse pool identity.
POOLED_BACKEND_ENV = "KIROCREW_MCP_POOLED_BACKEND"
POOLED_BACKEND_VALUE = "1"

#: Set by the pool beside the marker: the command it launched this backend with.
#: The pool respawns from the same frozen target, so an exit only gets this
#: process replaced if that command still resolves. A launcher inside the
#: pruned tree is gone with it, and the respawn would fail and leave the session
#: with no first-party tools at all. Derived from the PoolKey's own command, so
#: it cannot split or collapse pool identity either.
POOLED_RESPAWN_COMMAND_ENV = "KIROCREW_MCP_POOLED_RESPAWN_COMMAND"

#: Package directory of the running process, fixed at import time. Resolved so
#: a symlinked launch path (a stable link repointed at the next version) is
#: judged by the tree the modules were actually read from.
_PACKAGE_ROOT = Path(__file__).resolve().parent

#: Folders an install keeps its interpreter and launchers in, below its root.
_SCRIPTS_FOLDERS = frozenset({"bin", "scripts"})


def _one_line(value: str) -> str:
    """*value* as one line that always encodes as UTF-8.

    A line break becomes a space, so the value cannot add a record line. An
    undecodable path byte (a ``surrogateescape`` character) is backslash-escaped,
    so the dump header's strict UTF-8 write cannot fail on it.
    """
    text = value.encode("utf-8", "backslashreplace").decode("utf-8")
    return " ".join(text.splitlines()) or "unknown"


def _read_build_identity() -> tuple[str, str]:
    """``(version, install folder)`` of this process, ``"unknown"`` for either that cannot be read.

    Never raises. Called once at import, so the last-resort crash writers
    name the build that is running without any lookup while the process dies.
    """
    try:
        from kiro_crew import __version__

        version = _one_line(str(__version__))
    except Exception:
        version = "unknown"
    try:
        install = _one_line(str(_PACKAGE_ROOT))
    except Exception:
        install = "unknown"
    return version, install


#: ``(version, install folder)`` this process was imported from, fixed at
#: import time. ``crash.log`` records and the loop-stall dump header carry it,
#: so a record still names the build that wrote it after an update.
BUILD_IDENTITY = _read_build_identity()

#: Process exit status for "my install is gone, replace me". ``EX_TEMPFAIL``:
#: an MCP server (``mcp_shared``) exits with it, so the pool records a death
#: and the next call respawns the server from the current install.
INSTALL_PRUNED_EXIT_CODE = 75


def install_pruned(package_root: Path | None = None) -> bool:
    """True when the running package's ``__init__.py`` has disappeared.

    One ``stat``. ``__init__.py`` rather than the directory: a prune that
    leaves an empty directory node behind is still a prune, and a source tree
    mid-``git checkout`` never deletes the package's own ``__init__.py``.
    """
    root = package_root if package_root is not None else _PACKAGE_ROOT
    return not (root / "__init__.py").is_file()


def is_pooled_backend() -> bool:
    """True when the MCP gateway pool spawned this process (its marker is set).

    Such a process answers into the gateway's broker, never to the client
    directly, so a frame it writes has not yet reached the client.
    """
    return os.environ.get(POOLED_BACKEND_ENV) == POOLED_BACKEND_VALUE


def respawned_by_pool() -> bool:
    """True when this process is a pooled backend AND exiting gets it replaced.

    The pool relaunches from the command it spawned this backend with, so that
    command must still resolve. Absent or unresolvable means no working
    respawn: the caller keeps its transport instead of exiting. So does a
    command inside the pruned tree itself: a prune can leave a file behind
    (Windows refuses to delete a running ``python.exe``), but a relaunch from
    there cannot import the package that went with it.
    """
    if not is_pooled_backend():
        return False
    command = os.environ.get(POOLED_RESPAWN_COMMAND_ENV, "")
    if not command:
        return False
    resolved = command if os.path.isabs(command) else shutil.which(command)
    if resolved is None or not (os.path.isfile(resolved) and os.access(resolved, os.X_OK)):
        return False
    return not (install_pruned() and _inside_running_tree(Path(resolved)))


def _inside_running_tree(command: Path) -> bool:
    """True when *command* sits in the install the running package came from.

    The install tree is the command's folder (a ``python.exe`` beside the
    package's ``Lib``), or the parent of a ``bin``/``Scripts`` folder (a venv's
    interpreter or launcher), when it is an ancestor of the package folder.
    Only a scripts folder climbs one level: versions installed side by side
    share their parent, so any other parent would claim the current install
    too. A filesystem root is never taken for an install tree. Only the
    folder is resolved, never the command itself: a venv's ``bin/python`` is
    often a link to an interpreter outside the venv.
    """
    package = Path(os.path.realpath(_PACKAGE_ROOT))
    anchor = Path(os.path.realpath(os.path.dirname(os.path.abspath(command))))
    if anchor.name.lower() in _SCRIPTS_FOLDERS:
        anchor = anchor.parent
    return anchor != anchor.parent and package.is_relative_to(anchor)
