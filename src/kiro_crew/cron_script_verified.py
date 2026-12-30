"""Run a script cron's VERIFIED bytes, never a file that can change after the check.

A job that names the digest its script must have (a Bot page's refresh script, whose
file name is its sha256: ``dashboard.page_refresh``) is approved for those bytes only,
and ``crons/`` stays writable by agents. So the launcher (:func:`kiro_crew.cron_script.
run_script_sandboxed`) reads the file ONCE, checks the digest on the bytes it read, and
hands the child THOSE bytes over its stdin: no file is reopened after the check, so a
swap of the live file (or of any copy) reaches nothing, and the run's import path holds
no folder anyone can plant a module in.

Part of :mod:`kiro_crew.cron_script`; the launcher is its only caller.
"""

from __future__ import annotations

import hashlib
import hmac

from kiro_crew.cron_script_grants import _read_script_body

#: The run's error when the file does not hold the bytes its job names.
CHANGED_ERROR = "Error: the script changed on disk after it was approved; nothing ran"


def verified_body(
    file_path: str, expected_sha256: str, body: bytes | None = None
) -> tuple[bytes | None, str | None]:
    """``(bytes, None)`` to run those bytes, or ``(None, error)`` to run nothing.

    ``(None, None)`` when the job names no digest (the live file runs, as before), or
    when *body* is given: a granted run already sends its verified bytes over stdin,
    so only their digest is checked.
    """
    if not expected_sha256:
        return None, None
    granted = body is not None
    if body is None:
        try:
            body = _read_script_body(file_path)
        except ValueError as exc:
            from kiro_crew.hooks import FileTooLargeError

            if isinstance(exc.__cause__, FileTooLargeError):
                return None, CHANGED_ERROR  # over the cap no approved script reaches
            return None, f"Script unreadable: {exc}"
    if not hmac.compare_digest(hashlib.sha256(body).hexdigest(), expected_sha256):
        return None, CHANGED_ERROR
    return (None, None) if granted else (body, None)
