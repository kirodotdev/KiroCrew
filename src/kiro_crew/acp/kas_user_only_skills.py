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
        for match in sorted(glob.iglob(pattern, recursive=True)):
            if match in seen or not os.path.isfile(match):
                continue
            seen.add(match)
            if len(seen) > scope._MAX_SKILL_FILES:
                return held - offered
            raw = safe_read_prefix(_share_as_drive(match), scope._FRONTMATTER_BYTES)
            if raw is None:
                continue
            name = scope._name_in(raw, Path(match))
            if name and scope._literal(name):
                head = raw.decode("utf-8-sig", errors="replace")
                target = held if user_only(parse_frontmatter(head, SKILL_LOADER)) else offered
                target.add(name)
    return held - offered


def held_in_default_trees(trees: list[str]) -> set[str]:
    """:func:`user_only_names` of the default-tree globs *trees*, where Crew's own catalog
    serves the skill. Blocking.

    ``~/.kiro/skills`` is in the catalog only as an extra skill path (the user's, or the
    edition's), and Kiro cloud's replica never is. A workspace tree is in *trees* only for
    a trusted project, which the catalog serves too.
    """
    from kiro_crew.acp.kas_skill_scope import skill_names
    from kiro_crew.config import paths
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.kiro_cloud_skills import replica_skill_globs
    from kiro_crew.skills import skills_dir
    from kiro_crew.skills_discovery import _read_edition_paths, _screen_extra_paths

    folder = paths.kiro_home() / "skills"
    unserved = set(replica_skill_globs())
    extra = _screen_extra_paths(KiroCrewConfig.load())
    if folder.resolve() not in {
        skills_dir().resolve(),
        *extra,
        *(_read_edition_paths(extra) or []),
    }:
        unserved.add(str(Path(glob.escape(str(folder))) / "*" / "SKILL.md"))
    held = user_only_names([tree for tree in trees if tree not in unserved])
    return held - skill_names([tree for tree in trees if tree in unserved]) if held else held
