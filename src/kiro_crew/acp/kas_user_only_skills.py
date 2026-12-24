"""The skills KAS must not offer the model because only the user may start them.

KAS loads its default trees by itself and does not read ``disable-model-invocation``
(:func:`kiro_crew.frontmatter.user_only`), so without a rule it lists such a skill for
the model to start. The user's ``$name`` still loads it: Crew puts that body in the turn.
A skill Crew cannot load gets no rule, because nothing else could load it.
"""

from __future__ import annotations

import glob
import os
from collections.abc import Callable, Iterator
from pathlib import Path

#: Folders below a mapping's ``**`` that :func:`_screened` goes down.
_MAX_DEPTH = 16


def is_user_only(text: str) -> bool:
    """:func:`kiro_crew.frontmatter.user_only` of a skill file's *text*, BOM or not."""
    from kiro_crew.frontmatter import SKILL_LOADER, parse_frontmatter, user_only

    return user_only(parse_frontmatter(text.removeprefix("\ufeff"), SKILL_LOADER))


def _screened(pattern: Path) -> Iterator[tuple[str, str]]:
    """``kas_skill_scope._matches`` of *pattern* with ``**`` spanning any number of folders.

    That walk reads ``**`` as one folder, so each depth is asked for in turn until a depth
    holds no folder. :data:`_MAX_DEPTH` ends a link that leads back to its own parent.
    """
    from kiro_crew.acp.kas_skill_scope import _matches

    if "**" not in pattern.parts:
        yield from _matches(str(pattern))
        return
    at = pattern.parts.index("**")
    head, tail = Path(*pattern.parts[:at]), pattern.parts[at + 1 :]
    for depth in range(_MAX_DEPTH):
        level = head.joinpath(*["*"] * depth)
        if depth and next(iter(_matches(str(level))), None) is None:
            return
        yield from _screened(level.joinpath(*tail))


def user_only_names(globs: list[str], *, whole_catalog: bool = False) -> set[str]:
    """The names KAS gives the user-only skills *globs* match, where Crew loads the skill
    instead (:func:`crew_loads`). Blocking.

    A name that another matched skill also has, one KAS is to offer, is left out: a rule
    names skills, not files, and would take that skill away too. Every match is read: a
    scan that stopped early would leave the rest offered with nothing to say so.
    """
    from kiro_crew.acp import kas_skill_scope as scope
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive
    from kiro_crew.hooks import safe_read_prefix

    held: set[str] = set()
    offered: set[str] = set()
    seen: set[str] = set()
    loads: Callable[[str], bool] | None = None
    for pattern in globs:
        # On Windows a link is vetted before anything is listed or stat-ed through it.
        if scope._SCREENS_WINDOWS_LINKS:
            matches = _screened(Path(pattern))
        else:
            matches = ((match, match) for match in glob.iglob(pattern, recursive=True))
        for match, probe in sorted(matches):
            if match in seen or not os.path.isfile(probe):
                continue
            seen.add(match)
            raw = safe_read_prefix(_share_as_drive(probe), scope._FRONTMATTER_BYTES)
            name = scope._name_in(raw, Path(match)) if raw is not None else None
            if raw is None or not name or not scope._literal(name):
                continue
            if is_user_only(raw.decode("utf-8", errors="replace")):
                loads = loads or crew_loads(whole_catalog=whole_catalog)
                (held if loads(match) else offered).add(name)
            else:
                offered.add(name)
    return held - offered


def crew_loads(*, whole_catalog: bool) -> Callable[[str], bool]:
    """Whether Crew itself can load the skill file at a path KAS matched. Blocking.

    Never one of Kiro cloud's replica. An agent with a skill scope of its own reaches
    every other file through that scope. A *whole_catalog* agent reads Crew's catalog,
    which holds a ``~/.kiro/skills`` file only where the catalog's own walk of an extra
    skill path (the user's, or the edition's) finds it and no earlier root has its key. A workspace file is matched only
    for a trusted project, which both serve.
    """
    from kiro_crew.config import paths
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.kiro_cloud_skills import replica_dir
    from kiro_crew.skills import _iter_skill_files, skills_dir
    from kiro_crew.skills_discovery import _read_edition_paths, _screen_extra_paths

    replica = Path(os.path.realpath(replica_dir()))
    folder = paths.kiro_home() / "skills"
    first: dict[str, str] = {}
    if whole_catalog:
        extra = _screen_extra_paths(KiroCrewConfig.load())
        for root in (skills_dir().resolve(), *extra, *(_read_edition_paths(extra) or [])):
            for key, path in _iter_skill_files(root):
                first.setdefault(key, os.path.realpath(path))
    served = set(first.values())

    def loads(match: str) -> bool:
        target = os.path.realpath(match)
        if Path(target).is_relative_to(replica):
            return False
        return not whole_catalog or not Path(match).is_relative_to(folder) or target in served

    return loads
