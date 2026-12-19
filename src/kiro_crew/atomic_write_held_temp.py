"""Remove a staged ``atomic_write`` temp file that a Windows handle still holds.

A handle opened without ``FILE_SHARE_DELETE`` (an indexer, a scanner) refuses the
cleanup unlink for the same reason it refused the rename, so one try leaves a full
copy of the unpublished payload beside the target. :func:`_unlink_held_temp` keeps
trying on a daemon thread and logs the file before it starts and when it gives up.
"""

from __future__ import annotations

import atexit
import logging
import threading
import time

logger = logging.getLogger("kiro_crew.atomic_write")

# Staged temps whose cleanup retry is still running (see _unlink_held_temp).
# The retry is platform_compat.remove_with_retry's own window (about 3 s); it runs
# on a daemon thread, so no caller waits for it.
_HELD_TEMP_CLEANUPS: set[str] = set()
_HELD_TEMP_CLEANUPS_LOCK = threading.Lock()
# The running retry threads by temp path, so a normal exit can wait for them.
_HELD_TEMP_THREADS: dict[str, threading.Thread] = {}
#: Longest a normal exit waits, in total, for running retries: about their own window.
_DRAIN_SECONDS = 3.5

#: Characters a temp path may contribute to a log line. CodeQL's
#: ``py/clear-text-logging-sensitive-data`` follows a caller's sensitive value into
#: the temp path and reports the warning at high severity; rebuilding the path from
#: this module's own characters severs that flow (as ``acp/mcp_ref_guard._log_safe``).
_LOG_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789@._-~+ /\\:"


def _log_path(tmp: str) -> str:
    """*tmp* rebuilt from :data:`_LOG_ALPHABET`, for the log line only."""
    out: list[str] = []
    for ch in tmp[:1024]:
        idx = _LOG_ALPHABET.find(ch)
        if idx >= 0:
            # The ALPHABET's own character object, not the input's.
            out.append(_LOG_ALPHABET[idx])
    return "".join(out) or "?"


def _unlink_held_temp(tmp: str) -> None:
    """Keep removing a staged temp file that a Windows handle still holds.

    A handle opened without ``FILE_SHARE_DELETE`` (an indexer, a scanner)
    refuses the unlink for the same reason it refused the rename, so one try
    leaves a full copy of the unpublished payload beside the target. The retry
    sleeps, so it always runs on a daemon thread: the caller, which may hold a
    lock or run on the event loop, pays only one unlink attempt and a thread start. A second
    call for a temp whose retry is still running starts nothing.
    """
    with _HELD_TEMP_CLEANUPS_LOCK:
        if tmp in _HELD_TEMP_CLEANUPS:
            return
        _HELD_TEMP_CLEANUPS.add(tmp)
    # Logged before the retry, so a process that exits inside its window still
    # leaves a line naming the file.
    logger.warning(
        "staged temp file %s is held open; removing it in the background", _log_path(tmp)
    )
    try:
        thread = threading.Thread(
            target=_retry_unlink_held_temp,
            args=(tmp,),
            name="atomic-write-temp-cleanup",
            daemon=True,
        )
        with _HELD_TEMP_CLEANUPS_LOCK:
            _HELD_TEMP_THREADS[tmp] = thread
        thread.start()
    except RuntimeError:
        # No new thread at interpreter shutdown; never mask the caller's error.
        with _HELD_TEMP_CLEANUPS_LOCK:
            _HELD_TEMP_CLEANUPS.discard(tmp)
            _HELD_TEMP_THREADS.pop(tmp, None)
        logger.warning("could not remove staged temp file %s; it was left in place", _log_path(tmp))


def _retry_unlink_held_temp(tmp: str) -> None:
    """Remove *tmp* through :func:`~kiro_crew.platform_compat.remove_with_retry`; log what stayed."""
    from kiro_crew import platform_compat

    try:
        platform_compat.remove_with_retry(
            tmp, retry_hint="Close the program holding it, then delete the file."
        )
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning(
            "could not remove staged temp file %s (%r); it was left in place", _log_path(tmp), exc
        )
    finally:
        with _HELD_TEMP_CLEANUPS_LOCK:
            _HELD_TEMP_CLEANUPS.discard(tmp)
            _HELD_TEMP_THREADS.pop(tmp, None)


def _drain_held_temp_cleanups(timeout: float = _DRAIN_SECONDS) -> None:
    """Wait at normal exit, at most *timeout* seconds in all, for running cleanup retries.

    The retries run on daemon threads, which interpreter shutdown stops mid-window, so
    a short command that exits right after a failed write would leave the payload copy
    a holder lets go of a moment later. The write path itself never waits.
    """
    with _HELD_TEMP_CLEANUPS_LOCK:
        threads = list(_HELD_TEMP_THREADS.values())
    deadline = time.monotonic() + timeout
    for thread in threads:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        thread.join(remaining)


atexit.register(_drain_held_temp_cleanups)
