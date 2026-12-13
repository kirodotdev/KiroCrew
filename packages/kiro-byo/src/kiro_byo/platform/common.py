"""Platform-neutral helpers shared by concrete platform adapters.

Nothing here inspects ``os.name`` or ``sys.platform``: behaviour that actually
differs belongs in ``windows.py`` or ``posix.py``. These helpers keep the two
implementations small and keep busy-error handling identical.
"""

from __future__ import annotations

import errno
import os
import sys
import time
from pathlib import Path
from typing import Callable

DEFAULT_LOCK_TIMEOUT = 15.0
LOCK_POLL_INTERVAL = 0.01

# Lock contention is reported as EACCES by Windows ``msvcrt`` and as
# EAGAIN/EWOULDBLOCK by ``flock``. EINTR is retried rather than surfaced.
_BUSY_ERRNOS = frozenset({
    errno.EACCES,
    errno.EAGAIN,
    errno.EWOULDBLOCK,
    errno.EINTR,
})


def python_module_command(module: str, *args: str) -> list[str]:
    """Return the canonical isolated, unbuffered module invocation.

    ``-I`` ignores inherited PYTHONPATH/user site-packages and ``-u`` keeps
    JSON-RPC lines unbuffered during a cold spawn. The same argv works on
    Windows and POSIX because no shell is involved.
    """
    return [sys.executable, "-I", "-u", "-m", module, *args]


def temp_dir() -> Path:
    """Return ``tempfile``'s selected directory as a ``Path``.

    Imported lazily because the core does not normally need temporary files.
    """
    import tempfile

    return Path(tempfile.gettempdir())


def paths_equal(left: Path, right: Path) -> bool:
    """Compare two paths after resolving them and applying platform case rules.

    ``os.path.normcase`` lowercases on Windows and is a no-op on POSIX, which
    matches the recursive-proxy guard this replaced.
    """
    return os.path.normcase(str(left.resolve())) == os.path.normcase(str(right.resolve()))


def executable_file(path: Path) -> bool:
    """Return True for a regular file carrying the POSIX execute permission."""
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def validate_replace_attempts(attempts: int) -> None:
    """Reject atomic-replace retry counts outside the supported range."""
    if not 1 <= attempts <= 8:
        raise ValueError("invalid atomic replace retry count")


def retry_while_busy(
    operation: Callable[[], None],
    *,
    timeout: float,
    message: str,
    poll_interval: float = LOCK_POLL_INTERVAL,
) -> None:
    """Retry a non-blocking OS call while it reports transient contention.

    Any error outside the known busy set propagates unchanged. When the
    deadline passes, ``TimeoutError`` is raised without masking the original
    contention error as the cause chain.
    """
    # A negative timeout means "already expired": still make one non-blocking
    # attempt, then fail with TimeoutError on contention. Clamping preserves
    # the pre-consolidation lock call sites that treated a past deadline this
    # way instead of rejecting the value.
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            operation()
            return
        except OSError as exc:
            if exc.errno not in _BUSY_ERRNOS:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(message) from None
            time.sleep(min(poll_interval, remaining))
