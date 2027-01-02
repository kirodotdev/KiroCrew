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
import tempfile
import threading

from kiro_crew import macos_acl, platform_compat

logger = logging.getLogger("kiro_crew.sandbox")

#: Whether :func:`_tmux_socket_dir` has logged, in this process, that it has no directory.
_tmux_socket_dir_warned = False
#: The ``kirocrew-<uid>-*`` path this process made with ``mkdtemp``, used while
#: ``kirocrew-<uid>`` is unusable.
_tmux_spare_dir = ""
#: Held for each whole choice, so spawns prepared on several threads agree on one spare.
_tmux_dir_lock = threading.Lock()


def _tmux_socket_dir(uid: int, base: str = "/tmp") -> str:
    """The tmux socket directory for this uid's sandboxed spawns, or "" when none can be made.

    ``<base>/kirocrew-<uid>``, made private to *uid* again on every namespace and Seatbelt
    spawn (:func:`_make_private`), so neither a ``/tmp`` cleaner nor a sandboxed command
    that changed the path takes it from the next spawn. When the path cannot be made
    private, a directory this process makes beside it with ``mkdtemp``, kept for the process
    and checked the same way on each spawn; it uses or changes no other path.
    Only when no private directory can be made does the spawn go on without one, with one
    warning per process naming the path and both reasons.
    """
    global _tmux_socket_dir_warned, _tmux_spare_dir
    path = os.path.join(base, f"kirocrew-{uid}")
    with _tmux_dir_lock:
        reason = _make_private(path, uid)
        if not reason:
            return path
        spare = _tmux_spare_dir
        if spare and not _make_private(spare, uid):
            return spare
        try:
            spare = tempfile.mkdtemp(prefix=f"kirocrew-{uid}-", dir=base)
        except OSError as exc:
            spare, spare_reason = "", exc.strerror or type(exc).__name__
        else:
            spare_reason = _make_private(spare, uid, made=True)
            if spare_reason:
                with contextlib.suppress(OSError):
                    os.rmdir(spare)
                spare = ""
        if not spare:
            if not _tmux_socket_dir_warned:
                _tmux_socket_dir_warned = True
                msg = (
                    "Sandboxed commands keep tmux's default socket directory: %s is unusable"
                    " (%s), and no private directory could be made beside it (%s)"
                )
                logger.warning(msg, path, reason, spare_reason)
            return ""
        _tmux_spare_dir = spare
        msg = "Sandboxed commands use %s for tmux: %s is unusable (%s)"
        logger.warning(msg, spare, path, reason)
        return spare


def _make_private(path: str, uid: int, *, made: bool = False) -> str:
    """Make *path* a directory only *uid* can use: "" when it is one, else the reason.

    Missing: made 0700. *uid*'s own directory with another mode, when it can be opened:
    reset to 0700 through a descriptor that follows no link and checked again. On macOS
    an extended ACL can let another account in whatever the mode says: a directory this
    process has just made (here, or *made* by the caller) has the entries its folder
    handed down cleared, and any other directory with one is not used. What is not used,
    a link included, is left as it is. It removes nothing.
    """
    try:
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        else:
            made = True
        st = os.lstat(path)
        if st.st_uid != uid:
            return "another user owns it"
        if not stat.S_ISDIR(st.st_mode):
            return "it is a link" if stat.S_ISLNK(st.st_mode) else "it is not a directory"
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            st = os.fstat(fd)
            if st.st_uid != uid:
                return "another user owns it"
            if platform_compat.IS_MACOS and macos_acl.has_extended_acl(fd):
                if made:
                    macos_acl.clear_extended_acl(fd)
                if not made or macos_acl.has_extended_acl(fd):
                    return "it has an access control list"
            if stat.S_IMODE(st.st_mode) != 0o700:
                # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
                os.fchmod(fd, 0o700)
                if stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
                    return "its mode cannot be set to 0700"
        finally:
            os.close(fd)
    except OSError as exc:
        return exc.strerror or type(exc).__name__
    return ""
