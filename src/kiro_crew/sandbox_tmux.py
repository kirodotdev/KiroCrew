"""The tmux socket directory of a uid's sandboxed spawns.

``sandbox_argv`` asks for it before every Linux namespace and macOS Seatbelt spawn and
hands it on as ``TMUX_TMPDIR`` (the launcher's ``scrub_env``, or the Seatbelt ``env``
prefix), so a sandboxed ``tmux`` keeps its servers apart from the user's own.
"""

from __future__ import annotations

import contextlib
import logging
import os
import stat

logger = logging.getLogger("kiro_crew.sandbox")

#: Whether :func:`_tmux_socket_dir` has logged its warning in this process.
_tmux_socket_dir_warned = False


def _tmux_socket_dir(uid: int, base: str = "/tmp") -> str:
    """The tmux socket directory for this uid's sandboxed spawns, or "" when it is unusable.

    ``<base>/kirocrew-<uid>``, made 0700 when missing, used only as a directory (not a
    link) *uid* owns with no group or other bits, and never changed. Asked on every
    namespace and Seatbelt spawn, so it comes back after a ``/tmp`` cleaner; on failure the
    spawn goes on without it and one warning per process names the path and the reason.
    """
    global _tmux_socket_dir_warned
    path = os.path.join(base, f"kirocrew-{uid}")
    try:
        with contextlib.suppress(FileExistsError):
            os.mkdir(path, 0o700)
        st = os.lstat(path)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
    else:
        if not stat.S_ISDIR(st.st_mode):
            reason = "it is not a directory"
        elif st.st_uid != uid:
            reason = "another user owns it"
        elif st.st_mode & 0o077:
            reason = "other users can open it"
        else:
            return path
    if not _tmux_socket_dir_warned:
        _tmux_socket_dir_warned = True
        msg = "Sandboxed commands keep tmux's default socket directory: %s is unusable (%s)"
        logger.warning(msg, path, reason)
    return ""
