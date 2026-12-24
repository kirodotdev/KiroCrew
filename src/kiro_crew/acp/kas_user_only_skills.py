"""The deny rules that keep a user-only skill out of what KAS offers the model.

KAS loads its default trees by itself and does not read ``disable-model-invocation``
(:func:`kiro_crew.frontmatter.user_only`), so without a rule it lists such a skill for
the model to start. The user's ``$name`` still loads it: Crew puts that body in the turn.
A skill Crew's catalog does not hold gets no rule, because nothing else could load it.
"""

from __future__ import annotations

import glob
import os
from pathlib import Path


def user_only_names(globs: list[str]) -> set[str]:
    """The names KAS gives the user-only skills *globs* match. Blocking.

    A name that another matched skill also has, one the model may start, is left out:
    a rule names skills, not files, and would take that skill away too.
    """
    from kiro_crew.acp import kas_skill_scope as scope
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive
    from kiro_crew.frontmatter import SKILL_LOADER, parse_frontmatter, user_only
    from kiro_crew.hooks import safe_read_prefix

    held: set[str] = set()
    offered: set[str] = set()
    seen: set[str] = set()
    for pattern in globs:
        # On Windows a link is vetted before anything is listed or stat-ed through it.
        if scope._SCREENS_WINDOWS_LINKS:
            matches = scope._matches(pattern)
        else:
            matches = ((match, match) for match in glob.iglob(pattern, recursive=True))
        for match, probe in sorted(matches):
            if match in seen or not os.path.isfile(probe):
                continue
            seen.add(match)
            if len(seen) > scope._MAX_SKILL_FILES:
                return held - offered
            raw = safe_read_prefix(_share_as_drive(probe), scope._FRONTMATTER_BYTES)
            if raw is None:
                continue
            name = scope._name_in(raw, Path(match))
            if name and scope._literal(name):
                head = raw.decode("utf-8-sig", errors="replace")
                target = held if user_only(parse_frontmatter(head, SKILL_LOADER)) else offered
                target.add(name)
    return held - offered


def served_trees(trees: list[str]) -> list[str]:
    """The default-tree globs *trees* whose skills Crew's own catalog serves. Blocking.

    ``~/.kiro/skills`` is in the catalog only as an extra skill path (the user's, or the
    edition's), and Kiro cloud's replica never is. A workspace tree is in *trees* only for
    a trusted project, which the catalog serves too.
    """
    from kiro_crew.config import paths
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.kiro_cloud_skills import replica_skill_globs
    from kiro_crew.skills import skills_dir
    from kiro_crew.skills_discovery import _read_edition_paths, _screen_extra_paths

    folder = paths.kiro_home() / "skills"
    unserved = set(replica_skill_globs())
    extra = _screen_extra_paths(KiroCrewConfig.load())
    roots = {skills_dir().resolve(), *extra, *(_read_edition_paths(extra) or [])}
    if folder.resolve() not in roots:
        unserved.add(str(Path(glob.escape(str(folder))) / "*" / "SKILL.md"))
    return [tree for tree in trees if tree not in unserved]


def held_in_default_trees(trees: list[str]) -> set[str]:
    """:func:`user_only_names` of the :func:`served_trees` among *trees*, less a name that
    a skill of the other trees has. Blocking."""
    from kiro_crew.acp.kas_skill_scope import skill_names

    served = served_trees(trees)
    held = user_only_names(served)
    return held - skill_names([tree for tree in trees if tree not in served]) if held else held
