"""The skills of ``~/.kiro/skills`` and a trusted workspace's ``.kiro/skills`` that a
custom agent's own ``permissions`` allow by name.

KAS's own skill tool keeps such a skill for the agent's sessions
(:mod:`kiro_crew.acp.kas_skill_scope`). Kiro Crew's session skill scope adds such a
skill when it passes the checks of :func:`with_named_skill_allows`. ``skill_search``
and a ``$name`` token then reach it on every harness. This module reads the ACP
layer behind the agent-SDK boundary and matches names as KAS's tool does.
"""

from __future__ import annotations

import glob
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

__all__ = ["with_named_skill_allows"]

logger = logging.getLogger(__name__)


def with_named_skill_allows(
    agent: str, spec: dict[str, Any], globs: list[str], project_dir: str | Path | None
) -> list[str]:
    """*globs* plus each skill of ``~/.kiro/skills`` or a trusted workspace's
    ``.kiro/skills`` that *spec*'s own ``permissions`` allow by name.

    A skill counts when a plain
    ``{"capability": "skill", "effect": "allow", "match": [...]}`` rule lists its
    name literally. The KAS skill tool keeps each such skill for *spec*
    (``kas_skill_scope.scope_globs``). This function adds only the ones that pass
    the checks below, and no skill of Kiro cloud's replica. Crew serves no replica
    skill, because only KAS loads one and applies the organization's policy to it
    (:mod:`kiro_crew.kiro_cloud_skills`). Only a custom agent
    (``default_crew_servers.is_custom_agent``) takes them.

    The session scope readers add the companion of each skill they list
    (``agent_discovery.with_companion_skills``), so a skill comes in with its
    companion or not at all. A skill stays out when *spec* also denies or asks
    for it, or for a companion the scope does not already hold as the same file,
    by skill name or folder name. It also stays out when it or its companion
    holds a skill name, or a folder name in any case, that the scope already
    reaches in another file. The agent's own copy of a name thus keeps its key,
    and a ``$`` token of its folder name keeps resolving to it
    (``skill_runtime.search.resolve_dollar_skills`` matches a key's last
    segment, which is the folder name).

    A skill also stays out when its file or its companion's resolves outside its
    tree and outside ``skills_discovery._trusted_skill_roots``. That is
    the link the catalog's walk of the tree refuses
    (``skills_discovery._iter_skill_files``), whereas the catalog admits a mapped
    file through its own folder's real path. When *globs* match more files than
    one walk reads (``kas_skill_scope._MAX_SKILL_FILES``), the names they reach
    are not all known, so *globs* come back unchanged and a warning names the
    agent. When ``~/.kiro/skills`` or the workspace's tree holds more skill files
    than one walk reads, the skills found before that bound can still join. One
    warning then names the agent. When two files in the trees share a name, the
    first in tree order that no check keeps out counts. Each added path is
    escaped.

    The literal prefix of a glob is the path before its first wildcard. The
    catalog's walk of a mapping does not descend a folder that
    ``skills_discovery._skippable_skill_dir`` names. Such a name starts with
    ".", or is ``node_modules``, ``__pycache__`` or ``site-packages``. A glob of
    *globs* is not listed when a part after that prefix is such a name, or when
    the prefix lies inside the ``.kiro`` folder of *project_dir*. The function
    also skips a glob whose literal prefix the path fence refuses
    (``_root_admitted``). The catalog serves no file of such a glob. The names of
    the files that a skipped glob matches are not among the names the scope
    already reaches.

    The ``.kiro`` folder of *project_dir* counts spelled as given and under its
    canonical trust key. On Windows, which gives no canonical trust key, a glob
    counts as inside that folder only when its prefix spells the folder as
    *project_dir* does. A glob that reaches that folder by another path, such as
    through a link outside it, is listed.

    A listed glob holds no name for a file it matches through a folder of such a
    name below its literal prefix (:func:`_walk_skips`), because the catalog
    serves no file that way. The file still counts toward
    ``kas_skill_scope._MAX_SKILL_FILES``. A glob whose prefix itself ends inside
    such a folder is read in full.

    The confined walk of ``skills_discovery._iter_skill_files`` (with
    ``confine_to``) lists a trusted workspace's ``.kiro/skills``. That walk skips
    a linked entry. A skill stays out unless the read of each companion returns
    its name, or the companion's folder is not a link and :func:`_may_exist` then
    finds no entry at the companion's path. A broken link, a workspace file past
    ``kas_skill_scope._MAX_SKILL_FILES`` and a file or folder the process cannot
    read are such cases. Every linked companion in the workspace tree is another,
    because that walk skips it. Only the top-level skills of that tree count, as
    KAS reads the tree.

    Blocking file I/O: reads the names of the files that *globs* and their
    companions match. It reads the trees only when *spec* allows a name
    that none of those files has, and skips the files already read. It then
    reads the companions of each candidate whose name the scope does not hold
    yet. It resolves the paths of a candidate that passes the name and rule
    checks.
    """
    from kiro_crew import skills as sk
    from kiro_crew.acp.default_crew_servers import is_custom_agent
    from kiro_crew.acp.kas_skill_scope import (
        _MAX_SKILL_FILES,
        _allowed_default_tree_files,
        _authored_skill_allows,
        _restricted_by_author,
        _skill_files,
    )
    from kiro_crew.agent_discovery import with_companion_skills
    from kiro_crew.platform_compat_links import is_link_or_junction

    allowed = _authored_skill_allows(spec)
    if not allowed or not is_custom_agent(agent, spec):
        return globs
    kiro_folders = _workspace_kiro_folders(project_dir)
    walked = [
        g
        for g in with_companion_skills(globs)
        if not _skipped(g, kiro_folders) and _root_admitted(g)
    ]
    read, complete = _skill_files(walked, ordered=False, prune=_walk_skips)
    if not complete:
        logger.warning(
            "Skill scope of agent %r: more than %d skill files matched; "
            "no default-tree skill it allows by name is added",
            agent,
            _MAX_SKILL_FILES,
        )
        return globs
    taken = {name for name in read.values() if name}
    if allowed <= taken:
        return globs
    home, home_complete = _allowed_default_tree_files(spec, None, skip=read.keys(), replica=False)
    candidates = [(name, path) for name, path in home if name not in taken]
    workspace, workspace_complete = _trusted_workspace_files(project_dir)
    candidates += [
        (other, path)
        for path, other in workspace.items()
        if other and other in allowed and other not in taken
    ]
    if not (home_complete and workspace_complete):
        logger.warning(
            "Skill scope of agent %r: a default skill tree holds more than %d skill "
            "files; a skill it allows by name past them is not added",
            agent,
            _MAX_SKILL_FILES,
        )

    def leaf(path: str) -> str:
        return Path(path).parent.name.casefold()

    def restricted(path: str, name: str | None) -> bool:
        folder = Path(path).parent.name
        return _restricted_by_author(spec, {folder, name} if name else {folder})

    def cleared(pair: str, companions: dict[str, str | None]) -> bool:
        if pair in companions:
            return companions[pair] is not None
        return not (is_link_or_junction(Path(pair).parent) or _may_exist(pair))

    trusted = sk._trusted_skill_roots() if candidates else ()

    def contained(path: str) -> bool:
        real = sk.validate_file_path(path)
        tree = sk.validate_file_path(str(Path(path).parent.parent))
        if real is None or tree is None:
            return False
        return sk._within_any(real, (tree, *trusted))

    listed = set(read)
    leaves = {leaf(path) for path in read}
    added: list[str] = []
    for name, path in candidates:
        if name in taken:
            continue
        entry = glob.escape(path)
        pairs = with_companion_skills([path])[1:]
        if path in workspace:
            companions = {pair: workspace[pair] for pair in pairs if pair in workspace}
        else:
            companions = _skill_files([glob.escape(pair) for pair in pairs])[0]
        # The scope readers add each companion with its skill, checked or not. A
        # companion clears the skill when the read above returns its name. A companion
        # without a name clears it only when its folder is not a link and _may_exist
        # finds no entry at its path. The link check runs first, so no call resolves a
        # path through a linked folder. A broken link, a file past the bound and a file
        # or folder the process cannot read keep the skill out.
        if not all(cleared(pair, companions) for pair in pairs):
            continue
        group = {path: name, **companions}
        new = {file: other for file, other in group.items() if file not in listed}
        names = {other for other in new.values() if other}
        folders = {leaf(file) for file in new}
        if names & taken or folders & leaves:
            continue
        if any(restricted(file, other) for file, other in new.items()):
            continue
        if not all(contained(file) for file in new):
            continue
        added.append(entry)
        listed.update(new)
        taken |= names
        leaves |= folders
    return [*globs, *added]


def _workspace_kiro_folders(project_dir: str | Path | None) -> tuple[str, ...]:
    """The ``.kiro`` folder of *project_dir*, spelled as given and, when
    ``skill_trust.canonical_key`` gives one, under its canonical trust key."""
    if not project_dir:
        return ()
    from kiro_crew import skill_trust

    roots = dict.fromkeys([os.path.abspath(project_dir), skill_trust.canonical_key(project_dir)])
    return tuple(os.path.join(root, ".kiro") for root in roots if root)


def _skipped(pattern: str, folders: tuple[str, ...]) -> bool:
    """Whether the read of the names the scope holds leaves out *pattern*.

    It leaves out a pattern with a part after its literal prefix that
    ``skills_discovery._skippable_skill_dir`` names. It also leaves out a pattern
    whose literal prefix lies in one of *folders*. The literal prefix is the path
    before the first part that holds ``*``, ``?`` or ``[``. A pattern that starts
    with such a part has no literal prefix and lies in no folder.
    """
    from kiro_crew import skills as sk
    from kiro_crew.skills_discovery import _skippable_skill_dir

    parts, literal = sk._literal_split(pattern)
    if any(_skippable_skill_dir(part) for part in parts[literal:]):
        return True
    if not folders or literal == 0:
        return False
    return sk._within_any(os.path.abspath(str(Path(*parts[:literal]))), folders)


def _walk_skips(pattern: str) -> Callable[[str], bool] | None:
    """The predicate of whether the catalog's walk of *pattern*'s mapping skips a
    match of *pattern*, or ``None`` when *pattern* has no literal prefix.

    Below the literal prefix of *pattern*, the walk
    (``skill_runtime.catalog._scoped_entries``) does not descend a folder that
    ``skills_discovery._skippable_skill_dir`` names. The predicate is true for a
    match with such a folder between that prefix and the file.
    """
    from kiro_crew import skills as sk
    from kiro_crew.skills_discovery import _skippable_skill_dir

    literal = sk._literal_split(pattern)[1]
    if literal == 0:
        return None

    def skips(match: str) -> bool:
        return any(_skippable_skill_dir(part) for part in Path(match).parts[literal:-1])

    return skips


def _root_admitted(pattern: str) -> bool:
    """Whether the path fence admits *pattern*'s literal prefix, where its walk starts.

    The prefix is the path before the first part that holds a wildcard, or the whole
    path when no part does. The catalog's ``skill_runtime.catalog._canonical_prefix``
    reads it and runs ``validate_file_path`` with ``canonical_gate=True``. On Windows
    that fence refuses a UNC path or a link to one before it follows either. It admits
    a UNC path only under the temp folder, the data home or the kiro agents folder. A
    pattern that starts with a wildcard has no prefix and is not admitted.
    """
    from kiro_crew import skills as sk

    return sk._canonical_prefix(pattern) is not None


def _may_exist(path: str) -> bool:
    """Whether an entry might be at *path*.

    The answer is false only when ``os.lstat`` reports that no entry is there
    (``FileNotFoundError`` or ``NotADirectoryError``). Any other failure, such as a
    parent folder the process may not search, leaves an entry possible.
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return True


def _trusted_workspace_files(
    project_dir: str | Path | None,
) -> tuple[dict[str, str | None], bool]:
    """Each ``<folder>/SKILL.md`` file of a trusted workspace's ``.kiro/skills``,
    mapped to the name ``kas_skill_scope._skill_name`` reads, and whether the map
    holds every such file.

    A ``SKILL.md`` file at the tree's root, or below a nested folder, does not
    count, because KAS reads only ``<entry>/SKILL.md`` in that tree
    (``kas_skill_scope._workspace_skill_files``). The tree counts only when
    ``skills_discovery.project_skill_tree_present`` admits it. Each path is
    spelled under the tree's canonical trust key (``skill_trust.canonical_key``).
    It reads at most ``kas_skill_scope._MAX_SKILL_FILES`` names, the first ones in
    the walk's sorted order.
    """
    if not project_dir:
        return {}, True
    from kiro_crew import skill_trust
    from kiro_crew import skills as sk
    from kiro_crew.acp.kas_skill_scope import _MAX_SKILL_FILES, _skill_name

    key = skill_trust.canonical_key(project_dir)
    if key is None or not sk.project_skill_tree_present(project_dir):
        return {}, True
    tree = Path(key) / ".kiro" / "skills"
    found = [
        str(path)
        for folder, path in sk._iter_skill_files(tree, confine_to=(key,))
        if folder != "." and "/" not in folder
    ]
    names = {path: _skill_name(Path(path)) for path in found[:_MAX_SKILL_FILES]}
    return names, len(found) <= _MAX_SKILL_FILES
