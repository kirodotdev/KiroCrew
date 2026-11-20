"""A conversation's ``surface_tag``: which surface, and which thread on it, it works on.

Pure and import-light, because the slot codec reads it on every hydration. The tag is
set once, when the conversation is created, and is never authority on its own: the
stored metadata line is agent-editable, so a tag only says where to look, and
:func:`kiro_crew.surfaces.store.surface_for_conversation` requires the surface unit to
name the same conversation before anything is granted.
"""

from __future__ import annotations

import re
from typing import Any

#: A surface id: the ``srf_`` prefix and the hex the store mints.
SURFACE_ID_RE = re.compile(r"^srf_[0-9a-f]{16}\Z")

#: A thread id on a surface. One plain name, so it can sit in a path or a log line.
THREAD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


def surface_tag(raw: Any) -> "dict[str, str] | None":
    """*raw* as a valid tag (``{"id"}`` or ``{"id", "thread"}``), or ``None``."""
    if not isinstance(raw, dict):
        return None
    surface_id = raw.get("id")
    if not isinstance(surface_id, str) or not SURFACE_ID_RE.match(surface_id):
        return None
    thread = raw.get("thread")
    if thread is None or thread == "":
        return {"id": surface_id}
    if not isinstance(thread, str) or not THREAD_ID_RE.match(thread):
        return None
    return {"id": surface_id, "thread": thread}
