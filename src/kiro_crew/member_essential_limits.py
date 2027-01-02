"""What a member essentials source must fit, and the errors a source that does not raises.

:mod:`kiro_crew.member_essential_context` reads these caps for the whole envelope, one
source file, one directory walk and the document count, and raises these errors for a
source it cannot include completely and safely. Each error reports that facade as its
module, the path callers import it from.
"""

from __future__ import annotations

ESSENTIAL_MAX_CHARS = 65_000
_MAX_SOURCE_BYTES = ESSENTIAL_MAX_CHARS * 4
_MAX_DIRECTORY_ENTRIES = 2048
_MAX_DOCUMENTS = 64


class MemberEssentialContextError(ValueError):
    """A declared essential source cannot be included completely and safely."""


class _ManagedEssentialSourceError(MemberEssentialContextError):
    """A managed source is excluded from wildcard discovery, never readable.

    *workspace_entry* is the top-level workspace entry name that matched the
    managed-name prefix, or ``None`` when the source sits under an admin root.
    """

    def __init__(self, message: str, *, workspace_entry: str | None = None) -> None:
        super().__init__(message)
        self.workspace_entry = workspace_entry


class _UnreadableEssentialSourceError(MemberEssentialContextError):
    """An admitted, contained source the no-follow descriptor read refused, or not UTF-8.

    Raised only after the path screen, the admitted-root containment check and
    the managed-state isolation have all passed, when
    :func:`safe_read_file_bytes_nolink` still returns nothing (the file is a hard
    link, carries a reparse point the read does not open, changed shape between
    the walk and the open, or is otherwise not a regular file it may read), or
    when the bytes it returns are not UTF-8 text. A steering document refused
    this way is left out and named; every other source keeps failing closed.
    """


class _OversizedEssentialSourceError(_UnreadableEssentialSourceError):
    """An admitted source larger than the per-file read cap, ``_MAX_SOURCE_BYTES``.

    Nothing past the cap is read. A steering document refused this way is left
    out and named with its *size*, like any other unreadable steering, because
    it could never fit the essentials envelope whole and a truncated prefix would
    present partial rules as complete. Every other source keeps failing closed,
    and the message names the file, its size and the cap.
    """

    def __init__(self, message: str, *, size: int) -> None:
        super().__init__(message)
        self.size = size


class _OutsideRootEssentialSourceError(MemberEssentialContextError):
    """A source whose real path is not inside its admitted root; nothing was read.

    Raised by :func:`_read` only for the containment failure, after the path
    screen admitted both the source and the root. A resource the template
    declares by absolute path and that fails this way is left out unread and
    named (see :func:`_outside_declared_note`); every other source keeps
    failing closed.
    """


# Named by the path callers import them from: a traceback renders a raised class as
# ``module.qualname``, so this module's name must not leak into that text.
MemberEssentialContextError.__module__ = "kiro_crew.member_essential_context"
_ManagedEssentialSourceError.__module__ = "kiro_crew.member_essential_context"
_UnreadableEssentialSourceError.__module__ = "kiro_crew.member_essential_context"
_OversizedEssentialSourceError.__module__ = "kiro_crew.member_essential_context"
_OutsideRootEssentialSourceError.__module__ = "kiro_crew.member_essential_context"
