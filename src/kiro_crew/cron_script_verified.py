"""Run a script cron's VERIFIED bytes, never a file that can change after the check.

A job that names the digest its script must have (a Bot page's refresh script, whose
file name is its sha256: ``dashboard.page_refresh``) is approved for those bytes only,
and ``crons/`` stays writable by agents. So the launcher (:func:`kiro_crew.cron_script.
run_script_sandboxed`) reads the file ONCE, checks the digest on the bytes it read, and
runs a private copy of them: a swap of the live file after the check reaches nothing.

Part of :mod:`kiro_crew.cron_script`; the launcher is its only caller.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import tempfile

from kiro_crew.cron_script_grants import _read_script_body

#: The run's error when the file no longer holds the bytes its job names.
CHANGED_ERROR = "Error: the script changed on disk after it was approved; nothing ran"


def stage_verified_body(
    file_path: str, expected_sha256: str, body: bytes | None = None
) -> tuple[str | None, str | None]:
    """``(copy path, None)`` to run, or ``(None, error)`` to run nothing.

    ``(None, None)`` when the job names no digest (the live file runs, as before), or
    when *body* is given: a granted run already sends its verified bytes over stdin,
    so only their digest is checked. The copy is a fresh ``mkstemp`` file (``0600``)
    in the launcher's own temp directory; the caller deletes it after the run.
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
    fd, copy_path = tempfile.mkstemp(prefix="kirocrew_cron_body_", suffix=".py")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
    except BaseException:
        os.unlink(copy_path)
        raise
    return copy_path, None
