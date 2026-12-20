"""Read the ``view_file`` a ``dashboard_save`` names, through the outbound-file gate.

A Bot's page can be larger than the model writes in one tool call, so ``dashboard_save``
also takes the page as a path (``rfc-dashboard-save-from-file.md`` §2.1). The gateway
reads it, outside the agent's sandbox, so the path is a caller-supplied name and is
held to the gate a channel already applies to a local file an agent names
(``messaging/outbound_files.py``):

1. The path must be absolute, with no ``.`` or ``..`` part and, on POSIX, no
   trailing ``/``; then ``outbound_files.local_path`` screens a UNC shape on Windows
   before anything touches the disk.
2. It must lie inside a root derived from the VETTED session, never from the
   request: the session provider's working directory and its own ``$KIROCREW_SCRATCH``
   allocation (``outbound_files.session_scratch_root``). The browser snapshot root that
   ``approved_roots`` adds for pictures is not one: a page is not a screenshot.
3. The operator's ``filesystem.read`` ceiling (POLICY ∩ PROFILE) must permit the
   path twice: as given, before anything touches the disk, and as the real path of
   the OPENED descriptor, before a byte is read, so a link swapped between the two
   cannot pass. The PreToolUse gate never judges ``view_file`` (it reads only
   ``TARGET_PATH_KEYS``), so this reader asks ``governance_reads.read_permitted``
   itself, fail-closed and SEL-audited.
4. The rest is the channel gate's own single-file check,
   ``outbound_files.read_admitted_file``, in its order: the linked-ancestor and leaf
   link screens, ``security.is_sensitive_path``, and the read pinned to the opened
   descriptor inside the admitting root, bounded by ``MAX_VIEW_HTML_BYTES``.
5. Every refusal returns the SAME sentence as a missing file, so the reply cannot
   tell "exists but refused" from "not there"; only a file over the cap says so.
"""

from __future__ import annotations

import os
import re
from typing import Any, Callable

from kiro_crew.artifact_store.dashboard_package import MAX_VIEW_HTML_BYTES
from kiro_crew.messaging import outbound_files
from kiro_crew.messaging.outbound_files import ApprovedRoot, lexically_within, session_scratch_root

#: One sentence for every path the gate does not admit, a missing file included.
VIEW_FILE_UNREADABLE = (
    "`view_file` names no file this save can read. Give an absolute path to an HTML "
    "file inside your working directory or your $KIROCREW_SCRATCH directory, or send "
    "the page inline as `view`; nothing was written"
)
VIEW_FILE_TOO_LARGE = (
    f"`view_file` is over the {MAX_VIEW_HTML_BYTES}-byte limit for a page; nothing was written"
)
VIEW_FILE_NOT_TEXT = "`view_file` is not UTF-8 text; nothing was written"


def session_roots(provider: Any) -> tuple[ApprovedRoot, ...]:
    """The roots a ``view_file`` may lie in, from the session's live provider.

    The working directory counts only when absolute, and the scratch allocation only
    beside it, the way ``_mirror_upload_roots`` reads them for a mirrored reply. No
    provider, or no absolute cwd, is no root at all: the file path is refused and an
    inline ``view`` still saves.
    """
    return _roots(
        str(getattr(provider, "cwd", "") or ""),
        str(getattr(provider, "work_scratch_dir", None) or ""),
    )


def _roots(cwd: str, work_scratch_dir: str) -> tuple[ApprovedRoot, ...]:
    """:func:`session_roots` from the provider's two values. Blocking: checks the disk."""
    if not os.path.isabs(cwd):
        return ()
    roots = [ApprovedRoot(lexical=os.path.abspath(cwd), read_root=cwd)]
    scratch = session_scratch_root(work_scratch_dir)
    if scratch is not None:
        roots.append(scratch)
    return tuple(roots)


def read_session_view_file(
    raw: str, cwd: str, work_scratch_dir: str, read_allowed: Callable[[str], bool]
) -> tuple[str | None, str | None]:
    """:func:`read_view_file` inside the roots of a session with this *cwd* and scratch.

    Blocking from the roots on (the scratch root is checked on disk), so the route
    reads the two provider values on the event loop and runs this in one worker thread.
    """
    return read_view_file(raw, _roots(cwd, work_scratch_dir), read_allowed)


def read_view_file(
    raw: str, roots: tuple[ApprovedRoot, ...], read_allowed: Callable[[str], bool]
) -> tuple[str | None, str | None]:
    """``(html, None)`` for an admitted file, else ``(None, refusal)``. Blocking.

    *read_allowed* is the caller's governance read check for one path
    (``governance_reads.read_permitted`` bound to the vetted session); it is
    required, so no caller can read a ``view_file`` without it.

    shortcut: a root spelled by its Windows 8.3 short name is not matched (the
    outbound gate matches it); add ``short_path_name`` here if a Windows Bot's cwd is
    ever reported in that form.
    """
    # A NUL names no file on any OS; refused here rather than raising further down.
    if not isinstance(raw, str) or "\x00" in raw or not os.path.isabs(raw):
        return None, VIEW_FILE_UNREADABLE
    # A `.` or `..` part is refused, not collapsed: collapsing it before the link
    # checks can name a different file than the OS reaches through a linked folder.
    if any(part in (".", "..") for part in re.split(r"[\\/]" if os.name == "nt" else "/", raw)):
        return None, VIEW_FILE_UNREADABLE
    # A trailing `/` names a directory on POSIX; abspath would drop it and read the file.
    if os.name != "nt" and raw.endswith("/"):
        return None, VIEW_FILE_UNREADABLE
    # Lexical, UNC screen first: nothing below may probe a share the policy refuses.
    path = outbound_files.local_path(raw)
    if path is None:
        return None, VIEW_FILE_UNREADABLE
    # The path as given, judged on its text: nothing resolves it first, so a link
    # is never followed (on Windows, to a share) before the screens below run.
    if not read_allowed(str(path)):
        return None, VIEW_FILE_UNREADABLE
    root = next((r for r in roots if lexically_within(str(path), r.lexical)), None)
    if root is None:
        return None, VIEW_FILE_UNREADABLE
    data = outbound_files.read_admitted_file(
        raw,
        path,
        root,
        MAX_VIEW_HTML_BYTES,
        outbound_files.REASON_OVER_FILE_BYTES,
        "over the page limit",
        # The real path of the file actually opened: a folder link inside the root
        # that reaches a denied path is caught here, with no window to swap it.
        opened_path_allowed=read_allowed,
    )
    if isinstance(data, outbound_files.Rejection):
        if data.reason == outbound_files.REASON_OVER_FILE_BYTES:
            return None, VIEW_FILE_TOO_LARGE
        return None, VIEW_FILE_UNREADABLE
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, VIEW_FILE_NOT_TEXT
