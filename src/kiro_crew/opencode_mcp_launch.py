"""Start one of Crew's MCP servers for an opencode 2.x session, from a one-use stamp.

On opencode 2.x Crew mounts its servers in the inline ``OPENCODE_CONFIG_CONTENT``
document, which the harness also hands to its shell tool. So the document names only
this launcher and a random stamp id. The stamp, written owner-only into the session
process's own temp directory just before the spawn, holds the server's real argv and
environment (the session identity among them). This launcher reads it, removes it,
drops ``OPENCODE_CONFIG_CONTENT`` and runs the server. When the server's command
cannot run, it leaves an empty ``<id>.failed`` marker before it removes the stamp, so
Crew reports that server as not started. Before it removes the stamp it also holds an
exclusive lock on a ``<id>.claim`` file through a close-on-exec descriptor, so the lock
lasts until the server's image replaces the launcher or the launcher exits, and a
failed exec writes its marker while the lock is still held.

On Windows ``os.execve`` with an environment crashes CPython, so the launcher starts
the server as a child that inherits its standard streams, releases the claim once the
child is running, and exits with the child's exit code. A ``.cmd`` or ``.bat`` server
starts as one ``cmd.exe`` line, so each argument reaches it as given. A child that
cannot be started writes the marker while the lock is still held.

Run as ``python -m kiro_crew.opencode_mcp_launch <stamp-id>``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

STAMP_DIR_NAME = "kirocrew-opencode-mcp"
MODULE = "kiro_crew.opencode_mcp_launch"
_ID = re.compile(r"\A[0-9a-f]{32}\Z")
_DROPPED_ENV = ("OPENCODE_CONFIG_CONTENT",)
_EXEC_REPLACES_LAUNCHER = os.name != "nt"


def stamp_dir(temp_root: str | None) -> Path:
    """The stamp directory under *temp_root*, the session process's ``TMPDIR``."""
    return Path(temp_root or tempfile.gettempdir()) / STAMP_DIR_NAME


def write_stamps(directory: Path, launches: Mapping[str, Mapping[str, object]]) -> list[Path]:
    """Write each launch in *launches* as ``<id>.json``, owner-only and new.

    Blocking. Refuses an id of the wrong shape and a file that already exists.
    """
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # noqa: E501  # fmt: skip
    written: list[Path] = []
    try:
        for stamp_id, launch in launches.items():
            if not _ID.match(stamp_id):
                raise ValueError(f"not a stamp id: {stamp_id!r}")
            path = directory / f"{stamp_id}.json"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            written.append(path)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(launch, handle)
    except BaseException:
        for path in written:
            with contextlib.suppress(OSError):
                os.remove(path)
        raise
    return written


def stamp_present(stamp: str | Path) -> bool:
    try:
        os.lstat(stamp)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def failure_marker(stamp: str | Path) -> Path:
    """The empty marker left beside *stamp* when its server could not be started."""
    return Path(stamp).with_suffix(".failed")


def claim_marker(stamp: str | Path) -> Path:
    """The file whose lock the launcher of *stamp* holds until its server starts or it exits."""
    return Path(stamp).with_suffix(".claim")


def _hold_claim(path: Path) -> int:
    from kiro_crew.platform_compat import acquire_lock

    fd = os.open(claim_marker(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        acquire_lock(fd, exclusive=True)
    except OSError:
        os.close(fd)
        raise
    return fd


def _drop_claim(claim: int) -> None:
    from kiro_crew.platform_compat import release_lock

    release_lock(claim)
    os.close(claim)


def _mark_failed(path: Path) -> None:
    try:
        os.close(os.open(failure_marker(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:
        pass


def _launch(launch: object) -> tuple[str, list[str], dict[str, str]]:
    argv = launch.get("argv") if isinstance(launch, dict) else None
    env = launch.get("env") if isinstance(launch, dict) else None
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        raise ValueError("the stamp names no command")
    if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
        raise ValueError("the stamp's environment is not a string map")
    child = {k: v for k, v in os.environ.items() if k not in _DROPPED_ENV}
    child.update({str(k): v for k, v in env.items()})
    target = shutil.which(argv[0], path=child.get("PATH", os.defpath))
    if target is None:
        raise ValueError(f"cannot run {argv[0]!r}")
    return target, argv, child


def _claim(stamp_id: str) -> tuple[Path, str, list[str], dict[str, str], int]:
    if not _ID.match(stamp_id):
        raise ValueError("not a stamp id")
    path = stamp_dir(os.environ.get("TMPDIR")) / f"{stamp_id}.json"
    with open(path, encoding="utf-8") as handle:
        try:
            launch = json.load(handle)
        except ValueError:
            launch = None
    try:
        target, argv, env = _launch(launch)
    except ValueError:
        _mark_failed(path)
        os.unlink(path)
        raise
    claim = _hold_claim(path)
    os.unlink(path)
    return path, target, argv, env, claim


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        sys.stderr.write(f"usage: python -m {MODULE} <stamp-id>\n")
        return 2
    try:
        path, target, command, env, claim = _claim(argv[0])
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"{MODULE}: cannot start the server: {exc}\n")
        return 1
    if not _EXEC_REPLACES_LAUNCHER:
        return _run_child(path, target, command, env, claim)
    try:
        os.execve(target, command, env)
    except (OSError, ValueError) as exc:
        _mark_failed(path)
        os.close(claim)
        sys.stderr.write(f"{MODULE}: cannot start the server: {exc}\n")
    return 1


def _run_child(path: Path, target: str, command: list[str], env: dict[str, str], claim: int) -> int:
    from kiro_crew.deploy.engine import aws_spawn_command
    from kiro_crew.shell_quoting import WindowsCommandLine

    line = aws_spawn_command([target, *command[1:]])
    try:
        if isinstance(line, WindowsCommandLine):
            child = subprocess.Popen(line, env=env)
        else:
            child = subprocess.Popen(line, env=env)
    except (OSError, ValueError) as exc:
        _mark_failed(path)
        _drop_claim(claim)
        sys.stderr.write(f"{MODULE}: cannot start the server: {exc}\n")
        return 1
    _drop_claim(claim)
    return child.wait()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
