"""Why a Windows command-line read answered ``""``.

``platform_compat.process_command_line`` reads another process's command line on
Windows through PowerShell, and every failure answers ``""``, which its callers take
as "not ours". This module writes one line saying why, so a stop or a reclaim that
skipped a process can be explained. The line carries the pid, a reason word and the
elapsed time, never a command line or PowerShell's output, and is written once per pid
and reason, so a caller polling a gone pid writes one line, not one per poll.

Kept out of the ``platform_compat`` owners: each of their module-level names is a
name the facade serves.
"""

from __future__ import annotations

import logging
import subprocess
import time

logger = logging.getLogger("kiro_crew.platform_compat")

#: Reason -> the pids already logged for it. Each reason is bounded on its own, so
#: routine ``empty_output`` reads never use up the budget of a failed read.
_LOGGED: dict[str, set[int]] = {}
_LOGGED_MAX = 1024

#: Reason -> how many reads past its cap went unlogged. Each one at a power of two
#: (1, 2, 4, ...) still writes a line, with its pid and the count, so a full reason
#: keeps reporting while writing a logarithmic number of lines.
_SUPPRESSED: dict[str, int] = {}

#: A gone process, or a command line this account may not read (``empty_output``), is
#: routine and logs at DEBUG; every other reason is a read that failed.
_WARNING_REASONS = frozenset(
    {"no_powershell", "timeout", "exit_nonzero", "spawn_error", "decode_error"}
)


def unread_reason(exc: BaseException) -> str:
    """The reason word for the exception a PowerShell read raised."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return "timeout"
    if isinstance(exc, subprocess.CalledProcessError):
        return "exit_nonzero"
    if isinstance(exc, (OSError, subprocess.SubprocessError)):
        return "spawn_error"
    return "decode_error"


def log_unread(pid: int, reason: str, started: float, exc: BaseException | None = None) -> None:
    """Write the one line for *pid* and *reason*, unless it was written already.

    *started* is the ``time.monotonic()`` reading taken before the read began.
    """
    pids = _LOGGED.setdefault(reason, set())
    if pid in pids:
        return
    suffix = ""
    if len(pids) >= _LOGGED_MAX:
        count = _SUPPRESSED.get(reason, 0) + 1
        _SUPPRESSED[reason] = count
        if count & (count - 1):
            return
        suffix = f" unlogged_past_cap={count}"
    else:
        pids.add(pid)
    level = logging.WARNING if reason in _WARNING_REASONS else logging.DEBUG
    elapsed_ms = int((time.monotonic() - started) * 1000)
    error = f" error={type(exc).__name__}" if exc is not None else ""
    logger.log(
        level,
        "process command line unread: pid=%d reason=%s elapsed_ms=%d%s%s",
        pid,
        reason,
        elapsed_ms,
        error,
        suffix,
    )
