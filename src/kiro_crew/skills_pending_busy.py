"""A pending skill candidate that another program holds open right now.

The pinned candidate read refuses a tree that is not plain files and directories, and
that refusal is final. A file held open without read sharing (a scanner, an editor) or
answering ``EBUSY`` fails the same read for a moment only, and must not be reported as
the same refusal: the files ARE a plain directory, and the read succeeds once the
holder lets go. :class:`PendingCandidateBusy` carries that case to the detail route,
which answers a retryable 503 instead of the structural 404.

Lives outside the ``skills`` facade's owner modules on purpose: it is not a loader
member and nothing reaches it through the facade.
"""

from __future__ import annotations

import errno

from kiro_crew.platform_compat_files import _SHARING_VIOLATION_WINERRORS


class PendingCandidateBusy(OSError):
    """A pending candidate's file could not be opened or read because it is in use."""


def is_busy_error(exc: BaseException) -> bool:
    """True only for a Windows sharing or lock violation, or ``EBUSY``.

    Every other failure -- a refused link (``ELOOP``/``ENOTDIR``), a non-regular entry,
    a hardlink, a file over its cap, a plain permission refusal -- stays a refusal.
    """
    if not isinstance(exc, OSError):
        return False
    if getattr(exc, "winerror", None) in _SHARING_VIOLATION_WINERRORS:
        return True
    return exc.errno == errno.EBUSY
