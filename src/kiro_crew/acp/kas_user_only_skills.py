"""The skills KAS must not offer the model because only the user may start them.

KAS loads its default trees by itself and does not read ``disable-model-invocation``
(:func:`kiro_crew.frontmatter.user_only`), so without a rule it lists such a skill for
the model to start. The user's ``$name`` still loads it: Crew puts that body in the turn.
A skill Crew cannot load gets no rule, because nothing else could load it.
"""

from __future__ import annotations

import fnmatch
import glob
import json
import os
from collections.abc import Iterable, Iterator
from functools import cached_property
from pathlib import Path
from typing import Any


def is_user_only(text: str) -> bool:
    """:func:`kiro_crew.frontmatter.user_only` of a skill file's *text*, read as Crew's catalog
    reads it: with or without a BOM, and with any line ending."""
    from kiro_crew.frontmatter import SKILL_LOADER, parse_frontmatter, user_only
    from kiro_crew.skills_body_reads import _normalize_skill_text

    return user_only(parse_frontmatter(_normalize_skill_text(text), SKILL_LOADER))


def _screened(pattern: Path, above: tuple[str, ...] = ()) -> Iterator[tuple[str, str]]:
    """``kas_skill_scope._matches`` of *pattern* with ``**`` spanning any number of folders,
    as ``glob`` reads it. That walk reads ``**`` as one folder, so each folder is asked for
    in turn. *above* holds the real folders on the way down: a link back to one ends there.
    """
    from kiro_crew.acp.kas_skill_scope import _matches

    if "**" not in pattern.parts:
        yield from _matches(str(pattern))
        return
    at = pattern.parts.index("**")
    head, rest = Path(*pattern.parts[:at]), pattern.parts[at:]
    yield from _screened(head.joinpath(*rest[1:]))
    for child, probe in _matches(str(head / "*")):
        if not os.path.isdir(probe):
            if len(rest) == 1:  # a last ``**`` names files too
                yield child, probe
            continue
        real = os.path.realpath(probe)
        if real not in above:
            yield from _screened(Path(glob.escape(child)).joinpath(*rest), (*above, real))


class SkillReach:
    """Who can load a skill file of one KAS session: Crew for the user, or KAS under the
    file's own name. Each folder is walked once, when it is first asked about. Blocking.

    *scope* is the session's mapped skills, ``None`` for the whole catalog, *project* the
    folder Crew reads them in, and *agent*'s *spec* what the turn adds to them.
    *workspaces* are the folders whose ``.kiro/skills`` KAS may have been matched in, and
    *resources* the paths of the spec's ``skill://`` entries.
    """

    def __init__(
        self,
        *,
        scope: list[str] | None,
        project: str | Path | None = None,
        agent: str = "",
        spec: dict[str, Any] | None = None,
        workspaces: Iterable[str | Path | None] = (),
        resources: Iterable[str] = (),
    ) -> None:
        self._scope = scope
        self._project = str(project) if project else None
        self._agent, self._spec = agent, spec or {}
        self._workspaces = list(dict.fromkeys(str(w) for w in workspaces if w))
        self._resource_globs = list(resources)

    @cached_property
    def _served(self) -> set[str]:
        """The user-only files Crew delivers in this scope, shared by one session start."""
        from kiro_crew.build_reuse import reuse
        from kiro_crew.skill_runtime.served import readable_user_only_files

        scope = None if self._scope is None else tuple(self._scope)
        spec = json.dumps(self._spec, sort_keys=True, default=str)
        return reuse(
            ("skills-served", scope, self._project, self._agent, spec),
            lambda: readable_user_only_files(
                self._project, self._scope, agent=self._agent, spec=self._spec
            ),
            weight=lambda files: sum(
                map(len, (*files, *(scope or ()), self._project or "", self._agent, spec))
            ),
        )

    @cached_property
    def _native_globs(self) -> list[str]:
        """The default trees KAS loads by itself."""
        from kiro_crew.acp.kas_skill_scope import _default_tree_globs

        return [g for w in (*self._workspaces, None) for g in _default_tree_globs(w)]

    def crew_loads(self, match: str) -> bool:
        """Whether Crew itself can load the user-only file at *match*, a path KAS matched.

        Never one of Kiro cloud's replica. Crew's catalog refuses files KAS reads: one
        linked from outside the folders it admits, and, for a whole-catalog agent, any in
        ``~/.kiro/skills`` that no extra skill path covers.
        """
        from kiro_crew.kiro_cloud_skills import replica_dir

        target = os.path.realpath(match)
        if Path(target).is_relative_to(os.path.realpath(replica_dir())):
            return False
        return target in self._served

    def kas_loads(self, match: str) -> bool:
        """Whether KAS loads the file at *match* under its own name. True when the file
        cannot be read here: KAS reads it by itself."""
        from kiro_crew.acp import kas_skill_scope as scope

        path = Path(match)
        facts = scope._skill_facts(path)
        if facts is None:
            return True
        # Told by the patterns, not by a scan: one stops at a bound and skips hidden folders.
        if _matches_any(match, self._native_globs) and not _matches_any(
            match, self._resource_globs
        ):
            return facts.loads_native
        return facts.loads_resource


def _matches_any(path: str, globs: Iterable[str]) -> bool:
    """Whether one of *globs* can name *path*. A ``*`` also spans folders and matches a
    leading dot, so this can answer yes for a file ``glob`` would not list."""
    path = os.path.normpath(path)
    return any(
        fnmatch.fnmatch(path, spelled)
        for pattern in map(os.path.normpath, globs)
        for spelled in (pattern, pattern.replace(f"{os.sep}**{os.sep}", os.sep))
    )


def _with_hidden(globs: list[str]) -> Iterator[str]:
    """Each glob, and for one that ends in ``*/SKILL.md`` the same folder's dot-prefixed
    children: KAS loads those too, while ``*`` skips them."""
    for pattern in globs:
        yield pattern
        path = Path(pattern)
        if path.parent.name == "*":
            yield str(path.parent.parent / ".*" / path.name)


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

    reach = reach or SkillReach(scope=globs, resources=globs)
    held: set[str] = set()
    others: dict[str, list[str]] = {}
    seen: set[str] = set()
    for pattern in _with_hidden(globs):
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
