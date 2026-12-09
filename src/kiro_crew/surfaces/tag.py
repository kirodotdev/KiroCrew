"""A conversation's ``surface_tag``: which surface it conducts.

Pure and import-light, because the slot codec reads it on every hydration. The tag is
set once, when the conversation is created, and is never authority on its own: the
stored metadata line is agent-editable, so a tag only says where to look, and
:func:`kiro_crew.surfaces.store.surface_for_conversation` requires the surface unit to
name the same conversation as its conductor before anything is granted.
"""

from __future__ import annotations

import re
from typing import Any

#: A surface id: the ``srf_`` prefix and the hex the store mints.
SURFACE_ID_RE = re.compile(r"^srf_[0-9a-f]{16}\Z")


def surface_tag(raw: Any) -> "dict[str, str] | None":
    """*raw* as a valid tag (``{"id"}``), or ``None``.

    A tag with any other member is not a tag: a surface has one conversation, its
    conductor, and nothing else is named by a tag.
    """
    if not isinstance(raw, dict) or set(raw) != {"id"}:
        return None
    surface_id = raw.get("id")
    if not isinstance(surface_id, str) or not SURFACE_ID_RE.match(surface_id):
        return None
    return {"id": surface_id}
