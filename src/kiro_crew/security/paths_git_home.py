"""The home folder Git for Windows uses, as one more root of the credential targets.

``Path.home()`` reads ``USERPROFILE`` on Windows and never ``HOME``. Git for Windows
takes its home from ``HOME`` when set, then from ``HOMEDRIVE`` plus ``HOMEPATH``,
and only then from ``USERPROFILE``. When Git's choice names another folder, the
``.git-credentials``, ``.netrc`` and ``.ssh`` Git reads live there, so
:func:`paths_targets._resolve_root_anchors` anchors every home leaf under it as
well (#52167). Off Windows ``Path.home()`` already reads ``HOME``, so there is no
second folder and nothing is added.

This reads the environment only. It does not stat the folder, because the read
gate resolves its roots on the event loop and a home on a slow share must not
stall it. A value naming no folder therefore still anchors targets in the read
gate, which only refuses names that hold nothing. The sandbox mask labels real
files, so it drops such a root itself (:func:`paths._anchored_home_targets`).
"""

from __future__ import annotations

import os


def _is_windows() -> bool:
    return os.name == "nt"


def git_home_root(logical_home: str) -> str | None:
    """Git for Windows' home folder when it is not *logical_home*, else ``None``."""
    if not _is_windows():
        return None
    raw = os.environ.get("HOME", "")
    if not raw:
        drive, rest = os.environ.get("HOMEDRIVE", ""), os.environ.get("HOMEPATH", "")
        raw = drive + rest if drive and rest else ""
    if not raw:
        return None
    root = os.path.normpath(os.path.expanduser(raw))
    if not os.path.isabs(root):
        return None
    if os.path.normcase(root) == os.path.normcase(os.path.normpath(logical_home)):
        return None
    return root
