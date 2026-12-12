"""The cycle colouring the session tree's fold uses (``session_tree.fold_citations``)."""

from __future__ import annotations

from collections.abc import Mapping


def _cycle_members(edge: Mapping[str, str]) -> set[str]:
    """Every node that lies ON a cycle of *edge* (child -> parent), by colouring.

    A node that merely leads INTO a cycle is not a member: its chain ends at a
    member, which the fold then treats as that chain's root.
    """
    white, grey, black = 0, 1, 2
    colour: dict[str, int] = {}
    members: set[str] = set()
    for start in edge:
        if colour.get(start, white) != white:
            continue
        path: list[str] = []
        cursor: str | None = start
        while cursor is not None and colour.get(cursor, white) == white:
            colour[cursor] = grey
            path.append(cursor)
            cursor = edge.get(cursor)
        if cursor is not None and colour.get(cursor) == grey:
            members.update(path[path.index(cursor) :])
        for node in path:
            colour[node] = black
    return members
