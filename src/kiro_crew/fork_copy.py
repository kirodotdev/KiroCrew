"""A fork's own copy of its source chat's project, named so the source can be read back.

``dashboard/chat_fork_worktree.py`` makes the copy on a :func:`new_branch` branch, and
``handlers/worktree.create_worktree`` puts it beside the source as
``<source>-wt-<branch>``. :func:`sources_of` reads that name back, so the copy's
``[PROJECT]`` line can say where its copied rows point with nothing kept per session.
"""

from __future__ import annotations

import os
import re
import secrets

#: ``<source>-wt-fork-<8 hex>``: the folder ``create_worktree`` names for a :func:`new_branch`.
_COPY_NAME = re.compile(r"(.+)-wt-fork-[0-9a-f]{8}")


def new_branch() -> str:
    """A new branch for a fork's copy, ``fork-<8 hex>``."""
    return f"fork-{secrets.token_hex(4)}"


def sources_of(project: str) -> list[str]:
    """Every folder *project* was copied from that still stands, nearest first; else empty.

    A copy is a linked worktree (its ``.git`` is a file) whose name is its source's name
    plus ``-wt-fork-<8 hex>``. A fork of a copy is a copy of that copy, and its rows came
    from every chat up the chain, so the walk names each folder the name leads to that
    still holds a checkout, past one removed in between. The worktree route copies only a
    project stored as its own real path, so each folder named here is the one its chat's
    ``[PROJECT]`` line told its agent it works in. Each name is shorter than the name it
    is read from, so the walk ends.
    """
    if not os.path.isfile(os.path.join(project, ".git")):
        return []
    head, name = os.path.split(project.rstrip("/\\") or project)
    sources: list[str] = []
    while (match := _COPY_NAME.fullmatch(name)) is not None:
        name = match.group(1)
        source = os.path.join(head, name)
        if os.path.exists(os.path.join(source, ".git")):
            sources.append(source)
    return sources
