"""The skills KAS must not offer the model because only the user may start them.

KAS loads its default trees by itself and does not read ``disable-model-invocation``
(:func:`kiro_crew.frontmatter.user_only`), so without a rule it lists such a skill for
the model to start. The user's ``$name`` still loads it: Crew puts that body in the turn.
A skill Crew cannot load gets no rule, because nothing else could load it.
"""

from __future__ import annotations

import glob
import os
from collections.abc import Iterable, Iterator
from functools import cached_property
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


class SkillReach:
    """Who can load a skill file of one KAS session: Crew for the user, or KAS under the
    file's own name. Each folder is walked once, when it is first asked about. Blocking.

    *whole_catalog* is :func:`kas_skill_scope.reads_whole_catalog`, *workspaces* the
    folders whose ``.kiro/skills`` the session may load, and *resources* the paths of the
    spec's ``skill://`` entries.
    """

    def __init__(
        self,
        *,
        whole_catalog: bool = False,
        workspaces: Iterable[str | Path | None] = (),
        resources: Iterable[str] = (),
    ) -> None:
        self._whole_catalog = whole_catalog
        self._workspaces = [Path(w) for w in dict.fromkeys(workspaces) if w]
        self._resource_globs = list(resources)

    @cached_property
    def _catalog(self) -> dict[str, str]:
        """The real path of each file Crew's catalog holds outside a project, by key."""
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.skills import _iter_skill_files, skills_dir
        from kiro_crew.skills_discovery import _read_edition_paths, _screen_extra_paths

        first: dict[str, str] = {}
        extra = _screen_extra_paths(KiroCrewConfig.load())
        for root in (skills_dir().resolve(), *extra, *(_read_edition_paths(extra) or [])):
            for key, path in _iter_skill_files(root):
                first.setdefault(key, os.path.realpath(path))
        return first

    @cached_property
    def _served(self) -> set[str]:
        """The files of ``~/.kiro/skills``, by real path, and of each workspace, as KAS
        spells them, that Crew's catalog serves."""
        from kiro_crew.skill_runtime.catalog import _project_rows
        from kiro_crew.skill_trust import canonical_key
        from kiro_crew.skills import project_skill_tree_present

        served = set(self._catalog.values())
        for workspace in self._workspaces:
            key = canonical_key(workspace) if project_skill_tree_present(workspace) else None
            for _name, path, _within in _project_rows(key, set(self._catalog)) if key else ():
                served.add(str(workspace / path.relative_to(str(key))))
        return served

    @cached_property
    def _kas_files(self) -> tuple[set[Path], set[Path]]:
        """The files KAS loads from a default tree, and those it loads as resources."""
        from kiro_crew.acp import kas_skill_scope as scope

        native: set[Path] = set()
        for workspace in (*self._workspaces, None):
            native.update(scope._kept_files(scope._default_tree_globs(workspace)))
        return native, set(scope._kept_files(self._resource_globs))

    def crew_loads(self, match: str) -> bool:
        """Whether Crew itself can load the skill file at *match*, a path KAS matched.

        Never one of Kiro cloud's replica. An agent with a skill scope of its own reaches
        every other file through that scope. A whole-catalog agent reads Crew's catalog,
        which holds a ``~/.kiro/skills`` file only below an extra skill path (the user's,
        or the edition's), and no workspace file whose link leaves the project.
        """
        from kiro_crew.config import paths
        from kiro_crew.kiro_cloud_skills import replica_dir

        target = os.path.realpath(match)
        if Path(target).is_relative_to(os.path.realpath(replica_dir())):
            return False
        if not self._whole_catalog or match in self._served:
            return True
        return Path(match).is_relative_to(paths.kiro_home() / "skills") and target in self._served

    def kas_loads(self, match: str) -> bool:
        """Whether KAS loads the file at *match* under its own name. True when the file
        cannot be read here: KAS reads it by itself."""
        from kiro_crew.acp import kas_skill_scope as scope

        path = Path(match)
        facts = scope._skill_facts(path)
        if facts is None:
            return True
        native, resources = self._kas_files
        # A file in neither set lies past the bound on their scan: the laxer check decides.
        if path in native and path not in resources:
            return facts.loads_native
        return facts.loads_resource


def user_only_names(globs: list[str], reach: SkillReach | None = None) -> set[str]:
    """The names KAS gives the user-only skills *globs* match, where Crew loads the skill
    instead (:meth:`SkillReach.crew_loads`). Blocking.

    A name that KAS also gives another matched skill, one it is to offer, is left out: a
    rule names skills, not files, and would take that skill away too. Every match is read:
    a scan that stopped early would leave the rest offered with nothing to say so.
    """
    from kiro_crew.acp import kas_skill_scope as scope
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive
    from kiro_crew.hooks import safe_read_prefix

    reach = reach or SkillReach(resources=globs)
    held: set[str] = set()
    others: dict[str, list[str]] = {}
    seen: set[str] = set()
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
            # The one read a start shares; a file it refuses to copy KAS still loads.
            facts = scope._skill_facts(Path(match))
            if facts is not None:
                name, user_only = facts.authored, facts.user_only
            else:
                raw = safe_read_prefix(_share_as_drive(probe), scope._FRONTMATTER_BYTES)
                if raw is None:
                    continue
                name = scope._name_in(raw, Path(match))
                user_only = is_user_only(raw.decode("utf-8", errors="replace"))
            if not name or not scope._literal(name):
                continue
            if user_only and reach.crew_loads(match):
                held.add(name)
            else:
                others.setdefault(name, []).append(match)
    return {name for name in held if not any(map(reach.kas_loads, others.get(name, ())))}
