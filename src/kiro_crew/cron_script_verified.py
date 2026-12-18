"""Run a script cron's VERIFIED bytes, never a file that can change after the check.

A job that names the digest its script must have (a Bot page's refresh script, whose
file name is its sha256: ``dashboard.page_refresh``) is approved for those bytes only,
and ``crons/`` stays writable by agents. So the launcher (:func:`kiro_crew.cron_script.
run_script_sandboxed`) reads the file ONCE, checks the digest on the bytes it read, and
runs a private copy of them from a private folder of its own, which is also the run's
import folder: a swap of the live file after the check reaches nothing, and neither
does a module planted beside it, since the live folder is not on the import path.

Part of :mod:`kiro_crew.cron_script`; the launcher is its only caller.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import shutil
import tempfile

from kiro_crew.cron_script_grants import _read_script_body

#: The run's error when the file does not hold the bytes its job names.
CHANGED_ERROR = "Error: the script changed on disk after it was approved; nothing ran"


def stage_verified_body(
    file_path: str, expected_sha256: str, body: bytes | None = None
) -> tuple[str | None, str | None]:
    """``(copy path, None)`` to run, or ``(None, error)`` to run nothing.

    ``(None, None)`` when the job names no digest (the live file runs, as before), or
    when *body* is given: a granted run already sends its verified bytes over stdin,
    so only their digest is checked. The copy is a ``0600`` file alone in a fresh
    ``mkdtemp`` folder (``0700``); the caller runs with that folder as its import
    folder and drops it with :func:`discard` after the run.
    """
    if not expected_sha256:
        return None, None
    granted = body is not None
    if body is None:
        try:
            body = _read_script_body(file_path)
        except ValueError as exc:
            return None, f"Script unreadable: {exc}"
    if not hmac.compare_digest(hashlib.sha256(body).hexdigest(), expected_sha256):
        return None, CHANGED_ERROR
    if granted:
        return None, None
    folder = tempfile.mkdtemp(prefix="kirocrew_cron_body_")
    copy_path = os.path.join(folder, os.path.basename(file_path))
    try:
        fd = os.open(copy_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return copy_path, None


def discard(copy_path: str | None) -> None:
    """Drop the private folder :func:`stage_verified_body` made, if it made one."""
    if copy_path:
        shutil.rmtree(os.path.dirname(copy_path), ignore_errors=True)
