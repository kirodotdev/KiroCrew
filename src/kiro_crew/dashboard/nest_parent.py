"""The owner-named tab parent: a display-only edge in the sidebar's lineage join.

``POST /api/chat/slots`` lets the host owner name an open tab as a new tab's
``parent``. The slot records it as ``_nest_parent`` (with ``_nest_minted``, the
in-process witness), kept apart from ``_created_by``, and
``session_memory.lineage_parents`` nests the row there with ``via: "nest"`` on its
``parent`` payload. The parent created nothing, so every reader that acts on a
CREATOR (Crew Mode's tree, the Crew API's ``parent_id``) reads such an edge as no
edge at all. A leaf with no ``kiro_crew`` imports, so those readers load it at import.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

#: ``parent.via`` on a row the lineage join nested by ``nest_parent`` rather than by a
#: creator edge. Omitted on every other edge.
NEST_VIA: Final = "nest"


def witnessed_nest_parent(slot: Any) -> str:
    """*slot*'s ``_nest_parent`` when THIS process set it at mint, else ``""``.

    The one value a slot row carries as ``nest_parent``. A value restored from the
    agent-editable metadata line is a claim (``_nest_minted`` stays False), so it never
    reaches a row and the lineage join never nests on it.
    """
    if not getattr(slot, "_nest_minted", False):
        return ""
    parent = getattr(slot, "_nest_parent", "")
    return parent if isinstance(parent, str) else ""


def is_nest_edge(parent: object) -> bool:
    """Whether *parent* (a row's ``parent`` payload) is the owner's display nesting."""
    return isinstance(parent, Mapping) and parent.get("via") == NEST_VIA


def creator_edge(parent: Any) -> Mapping[str, Any] | None:
    """*parent* when it is a creator edge payload, else ``None`` (absent, null or nest)."""
    if not isinstance(parent, Mapping) or is_nest_edge(parent):
        return None
    return parent
