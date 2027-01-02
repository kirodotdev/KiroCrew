"""Reclaim the sandbox artifacts a spawn leaves behind in the run and pi-gate directories.

One of the owners ``kiro_crew.sandbox`` is carved into: every name here stays readable and
patchable as ``kiro_crew.sandbox.<name>``. The artifact families and the age threshold are
``sandbox_argv``'s, which writes the files.
"""

from __future__ import annotations

import errno
import logging
import os
import time
from typing import TYPE_CHECKING

from kiro_crew import platform_compat, sandbox_mount_sweep
from kiro_crew.sandbox_run_dir import (
    _LAUNCHER_MAX_AGE_SECONDS,
    _LAUNCHER_SCRIPT_SUFFIX,
    _LEGACY_LAUNCHER_DIR,
    _PI_GATE_DIR_ARTIFACTS,
    _RUN_DIR_ARTIFACTS,
    _SANDBOX_ARTIFACT_PREFIX,
)

if TYPE_CHECKING:
    from pathlib import Path

# Logged under the sandbox's name, which operator log filters, level settings
# and the tests' caplog scopes key on.
logger = logging.getLogger("kiro_crew.sandbox")


def cleanup_stale_sandbox_profiles(*, data_home: Path, legacy_dir: str | None = None) -> int:
    """Remove orphan sandbox files from runtime artifact directories and legacy /tmp.

    A file is removed when EITHER:
      - The tagged PID is dead (``platform_compat.pid_exists`` is False), OR
      - The file mtime is older than _LAUNCHER_MAX_AGE_SECONDS (the launcher
        is consumed exactly once at child exec, so old files are garbage
        regardless of PID liveness — this handles the spawner-PID design
        where the gateway PID is always alive for current-generation files).

    Also sweeps legacy /tmp/kirocrew_sandbox_*.py files that predate the
    migration to <config_dir>/run/ — these have no PID segment, so only the
    age threshold applies — plus the orphaned bind-mount sources the namespace
    launcher stages on tmpfs (see _cleanup_stale_sandbox_mount_sources).

    Called from the periodic cleanup sweep in session_parts/sweeps.py, offloaded to the
    maintenance executor (blocking I/O).  Safe to call from sync contexts too.

    *data_home* is the data home every path below is rooted at. The sweep runs on
    a pool thread, and a pool thread resolves ``config_dir()`` whenever it happens
    to be scheduled, which, under the test suite, is routinely AFTER the test
    that queued it has torn down its ``KIROCREW_HOME`` pin, so the sweep then
    walked (and could stamp or remove under) the operator's real ``~/.kiro/crew``.
    The caller that knows the home resolves it on ITS thread and passes it in;
    there is deliberately no default, so no future caller can reopen that path.

    Returns:
        Number of stale files removed.
    """
    now = time.time()
    if legacy_dir is None:
        legacy_dir = _LEGACY_LAUNCHER_DIR
    artifact_dirs = (
        (str(data_home / "run"), _RUN_DIR_ARTIFACTS),
        (str(data_home / "pi-gate"), _PI_GATE_DIR_ARTIFACTS),
    )
    removed = 0

    # ── Sweep runtime artifact directories (PID + age) ──
    for artifact_dir, families in artifact_dirs:
        artifact_fd: int | None = None
        try:
            if platform_compat.IS_WINDOWS:
                # Windows has no os-level pinned-directory primitive, so this
                # check-then-act arm retains an accepted replacement window.
                if platform_compat.is_link_or_junction(artifact_dir):
                    logger.warning(
                        "Refusing to sweep linked or non-directory artifact directory: %s",
                        artifact_dir,
                    )
                    continue
                if not os.path.isdir(artifact_dir):
                    continue
                entries = os.listdir(artifact_dir)
            else:
                try:
                    artifact_fd = os.open(
                        artifact_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                    )
                except OSError as exc:
                    if exc.errno == errno.ENOENT:
                        continue
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        logger.warning(
                            "Refusing to sweep linked or non-directory artifact directory: %s",
                            artifact_dir,
                        )
                        continue
                    raise
                with os.scandir(artifact_fd) as iterator:
                    entries = [entry.name for entry in iterator]

            for entry in entries:
                prefix = next((p for p in families if entry.startswith(p)), None)
                if prefix is None:
                    continue
                suffix = next((x for x in families[prefix] if entry.endswith(x)), None)
                if suffix is None:
                    continue
                filepath = os.path.join(artifact_dir, entry)
                # Age check first — handles the spawner-PID design flaw. Not for the
                # gate artifacts (pi and dsh): those are written once per gateway
                # process and REUSED by every later spawn of that process, so their
                # age says nothing, and the PID in their name is the owner's own.
                try:
                    if artifact_fd is None:
                        mtime = os.stat(filepath).st_mtime
                    else:
                        mtime = os.stat(entry, dir_fd=artifact_fd, follow_symlinks=False).st_mtime
                except OSError:
                    continue
                if prefix == _SANDBOX_ARTIFACT_PREFIX and (now - mtime) > _LAUNCHER_MAX_AGE_SECONDS:
                    try:
                        if artifact_fd is None:
                            os.remove(filepath)
                        else:
                            os.unlink(entry, dir_fd=artifact_fd)
                        removed += 1
                    except OSError:
                        pass
                    continue
                # Fresh file — fall back to PID liveness check
                middle = entry[len(prefix) : -len(suffix)]
                pid = sandbox_mount_sweep._parse_pid_segment(middle.split("_", 1)[0])
                if pid is None:
                    continue
                # Liveness probe via the shim — NEVER raw os.kill(pid, 0), which
                # TERMINATES the target process on Windows (see platform_compat).
                try:
                    alive = platform_compat.pid_exists(pid)
                except OverflowError:
                    alive = False  # absurd pid digits from a corrupt filename — stale
                if not alive:
                    try:
                        if artifact_fd is None:
                            os.remove(filepath)
                        else:
                            os.unlink(entry, dir_fd=artifact_fd)
                        removed += 1
                    except OSError:
                        pass
        finally:
            if artifact_fd is not None:
                os.close(artifact_fd)

    # ── Sweep legacy /tmp/kirocrew_sandbox_*.py (age only, no PID segment) ──
    if os.path.isdir(legacy_dir):
        try:
            with os.scandir(legacy_dir) as it:
                for dentry in it:
                    if not dentry.name.startswith(_SANDBOX_ARTIFACT_PREFIX):
                        continue
                    if not dentry.name.endswith(_LAUNCHER_SCRIPT_SUFFIX):
                        continue
                    try:
                        mtime = dentry.stat().st_mtime
                    except OSError:
                        continue
                    if (now - mtime) > _LAUNCHER_MAX_AGE_SECONDS:
                        try:
                            os.remove(dentry.path)
                            removed += 1
                        except OSError:
                            pass
        except OSError:
            pass

    removed += sandbox_mount_sweep._cleanup_stale_sandbox_mount_sources()
    removed += sandbox_mount_sweep._cleanup_legacy_mount_source_residue(data_home)
    removed += sandbox_mount_sweep._cleanup_retired_acp_snapshot_dir(data_home)
    return removed
