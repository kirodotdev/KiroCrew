"""The name each agent spec file declares, remembered while the file stands unchanged.

A session start finds its agent by the name a spec DECLARES, so it asks every file of the
agents folder, for its own agent and again for each agent it may delegate to. With two
hundred specs, parsing them all to find the one or two files that can be the answer is
megabytes of JSON per ask, and most of the gateway's CPU while a wave starts.

What is remembered only ever rules a file OUT (:func:`declares_another`): a file known to
declare another name is passed over without being opened. A file that may be the answer is
judged and read by the caller as if nothing were remembered, so the spec a session runs is
always the one on disk now, behind the caller's own fence.

A name is kept under the file's identity (``build_reuse.file_identity``), so a written,
replaced or linked file is asked again. A write in the same clock tick as the read would
leave that identity equal, so a file whose timestamps are younger than
:data:`SETTLED_SECS` is not remembered.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from kiro_crew.build_reuse import FileIdentity, file_identity

#: How long a file must have stood unwritten before its name is remembered: the coarsest
#: timestamp of a supported filesystem (FAT keeps two seconds).
SETTLED_SECS = 2.0
#: The most files remembered; the one remembered first goes first.
MAX_FILES = 8192
#: A longer declared name is no agent's name, so the file is read each time instead.
MAX_NAME_CHARS = 512

_LOCK = threading.Lock()
_NAMES: dict[str, tuple[FileIdentity, str | None]] = {}


def declares_another(path: Path, name: str) -> bool:
    """Whether *path* is known to declare something other than *name*.

    False for a file never read, written since, or declaring *name*: the caller then
    judges and reads it itself.
    """
    with _LOCK:
        known = _NAMES.get(str(path))
    return known is not None and known[1] != name and file_identity(path) == known[0]


def remember(path: Path, before: FileIdentity | None, declared: str | None) -> None:
    """Keep *declared* as what *path* declares, as read from the version *before* names.

    *before* is the identity taken ahead of the read, so a write that lands during the
    read leaves an identity the next ask does not find on disk.
    """
    if before is None or (declared is not None and len(declared) > MAX_NAME_CHARS):
        return
    if time.time() - max(before.mtime_ns, before.ctime_ns) / 1e9 < SETTLED_SECS:
        return
    key = str(path)
    with _LOCK:
        _NAMES.pop(key, None)
        while len(_NAMES) >= MAX_FILES:
            del _NAMES[next(iter(_NAMES))]
        _NAMES[key] = (before, declared)
