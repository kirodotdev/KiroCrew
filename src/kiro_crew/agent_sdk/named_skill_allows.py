"""The skills of ``~/.kiro/skills`` and a trusted workspace's ``.kiro/skills`` that a
custom agent's own ``permissions`` allow by name.

KAS's own skill tool keeps such a skill for the agent's sessions
(:mod:`kiro_crew.acp.kas_skill_scope`). Kiro Crew's session skill scope adds such a
skill when it passes the checks of :func:`with_named_skill_allows`. ``skill_search``
and a ``$name`` token then reach it on every harness. This module reads the ACP
layer behind the agent-SDK boundary and matches names as KAS's tool does.
"""

from __future__ import annotations

import fnmatch
import glob
import itertools
import logging
import os
from collections.abc import Callable, Iterator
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
    agent. The same holds when the walk below a glob's prefix (:func:`_span_files`)
    lists more folders than that. When ``~/.kiro/skills`` or the workspace's tree
    holds more skill files than one walk reads, the skills found before that bound
    can still join. One warning then names the agent. When two files in the trees
    share a name, the first in tree order that no check keeps out counts. Each
    added path is escaped.

    The literal prefix of a glob is the path before its first wildcard. The
    catalog's walk of a mapping does not descend a folder that
    ``skills_discovery._skippable_skill_dir`` names. Such a name starts with
    ".", or is ``node_modules``, ``__pycache__`` or ``site-packages``. A glob of
    *globs* is not listed when a part after that prefix is such a name, or when
    the prefix lies inside the ``.kiro/skills`` folder of *project_dir*. The
    function also skips a glob whose literal prefix the path fence refuses
    (``_root_admitted``). The catalog's walk of a mapping serves no file of such a
    glob. When the prefix of a glob lies elsewhere in the ``.kiro`` folder of
    *project_dir*, *globs* come back unchanged and a warning names the agent,
    because the catalog walks such a mapping and this function does not.

    The ``.kiro`` folder of *project_dir* counts spelled as given and under its
    canonical trust key. On Windows, which gives no canonical trust key, a glob
    counts as inside that folder only when its prefix spells the folder as
    *project_dir* does. A glob that reaches that folder by another path, such as
    through a link outside it, is listed.

    A listed glob holds no name for a file it matches through a folder of such a
    name below its literal prefix (:func:`_walk_skips`), because the catalog
    serves no file that way. The file still counts toward
    ``kas_skill_scope._MAX_SKILL_FILES``. A glob whose prefix itself ends inside
    such a folder is read in full. A listed glob with a wildcard also holds the
    names of the ``SKILL.md`` files below its prefix that ``fnmatch`` matches against
    it (:func:`_span_files`). A ``*`` there also matches a path separator, and the
    catalog's walk serves each such file.

    The confined walk of ``skills_discovery._iter_skill_files`` (with
    ``confine_to``) lists a trusted workspace's ``.kiro/skills``. That walk skips
    a linked entry. Each file it lists, at any depth, that a glob of *globs* or its
    companions matches holds its name and folder name, because the catalog serves
    it. A skill stays out unless the read of each companion returns its name, or
    the companion's folder is not a link and :func:`_may_exist` then finds no
    entry at the companion's path. A broken link, a workspace file past
    ``kas_skill_scope._MAX_SKILL_FILES`` and a file or folder the process cannot
    read are such cases. Every linked companion in the workspace tree is another,
    because that walk skips it. Only the top-level skills of that tree are added,
    as KAS reads the tree.

    The names the scope reaches leave out one kind of file. The catalog also
    matches a glob against the skills of its other roots, such as Crew's own
    skills folder, a ``skills.extra_paths`` root or an app's skills folder. When
    such a root lies inside a folder that ``_skippable_skill_dir`` names below a
    glob's prefix, the read does not reach its skills. A skill added by name can
    then share a folder name with one of them, and a ``$`` token of that name then
    resolves to neither.

    Blocking file I/O: reads the names of the files that *globs* and their
    companions match, and walks the folders below the prefix of each glob with a
    wildcard. It reads the trees only when *spec* allows a name that none of
    those files has, and skips the files already read. It then reads the
    companions of each candidate whose name the scope does not hold yet. It
    resolves the paths of a candidate that passes the name and rule checks.
    """
    from kiro_crew import skills as sk
    from kiro_crew.acp.default_crew_servers import is_custom_agent
    from kiro_crew.acp.kas_skill_scope import (
        _MAX_SKILL_FILES,
        _allowed_default_tree_files,
        _authored_skill_allows,
        _matches,
        _restricted_by_author,
        _skill_files,
    )
    from kiro_crew.agent_discovery import with_companion_skills
    from kiro_crew.platform_compat_links import is_link_or_junction

    allowed = _authored_skill_allows(spec)
    if not allowed or not is_custom_agent(agent, spec):
        return globs
    kiro_folders = _workspace_kiro_folders(project_dir)
    scope = with_companion_skills(globs)
    if any(_outside_skill_tree(g, kiro_folders) for g in scope):
        logger.warning(
            "Skill scope of agent %r: a skill:// entry lies in the workspace's .kiro folder "
            "outside its skills folder, which this read does not walk; "
            "no default-tree skill it allows by name is added",
            agent,
        )
        return globs
    walked = [g for g in scope if not _skipped(g, kiro_folders) and _root_admitted(g)]
    walked_globs = set(walked)
    spans: dict[str, tuple[list[str], str]] = {}
    for g in walked:
        prefix = _span_prefix(g)
        if prefix is None:
            continue
        key = os.path.join(glob.escape(prefix), "**", "SKILL.md")
        if key not in walked_globs:
            spans.setdefault(key, ([], prefix))[0].append(g)

    def prune(pattern: str) -> Callable[[str], bool] | None:
        if pattern not in spans:
            return _walk_skips(pattern)
        spanned = spans[pattern][0]
        return lambda match: not any(fnmatch.fnmatch(match, g) for g in spanned)

    def walk(pattern: str) -> Iterator[tuple[str, str]]:
        return _span_files(spans[pattern][1]) if pattern in spans else _matches(pattern)

    def unknown() -> list[str]:
        logger.warning(
            "Skill scope of agent %r: more than %d skill files matched, or a walk listed "
            "more than %d folders; no default-tree skill it allows by name is added",
            agent,
            _MAX_SKILL_FILES,
            _MAX_SKILL_FILES,
        )
        return globs

    read, complete = _skill_files([*walked, *spans], ordered=False, prune=prune, walk=walk)
    if not complete:
        return unknown()
    taken = {name for name in read.values() if name}
    if allowed <= taken:
        return globs
    workspace, held, workspace_complete = _trusted_workspace_files(project_dir, scope)
    if held is None:
        return unknown()
    read.update(held)
    taken |= {name for name in held.values() if name}
    if allowed <= taken:
        return globs
    home, home_complete = _allowed_default_tree_files(spec, None, skip=read.keys(), replica=False)
    candidates = [(name, path) for name, path in home if name not in taken]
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


def _outside_skill_tree(pattern: str, folders: tuple[str, ...]) -> bool:
    """Whether *pattern*'s literal prefix lies in one of the ``.kiro`` *folders* but
    not in that folder's ``skills`` folder.

    The catalog walks such a mapping from its prefix
    (``skill_runtime.catalog._scoped_entries``), and :func:`_skipped` leaves it out of
    the read, so the names it reaches are not known.
    """
    from kiro_crew import skills as sk

    parts, literal = sk._literal_split(pattern)
    if not folders or literal == 0:
        return False
    prefix = os.path.abspath(str(Path(*parts[:literal])))
    return any(
        sk._within_any(prefix, (folder,))
        and not sk._within_any(prefix, (os.path.join(folder, "skills"),))
        for folder in folders
    )


def _span_prefix(pattern: str) -> str | None:
    """The literal prefix of *pattern*, or ``None`` when *pattern* has no wildcard part
    or starts with one.

    The catalog's walk of a mapping lists every ``SKILL.md`` file below that prefix.
    It keeps each file that ``fnmatch`` matches against *pattern*. In ``fnmatch``, a
    ``*`` also matches a path separator. The walk can therefore keep a file that
    glob's reading of *pattern* misses.
    """
    from kiro_crew import skills as sk

    parts, literal = sk._literal_split(pattern)
    if literal == 0 or literal == len(parts):
        return None
    return str(Path(*parts[:literal]))


def _span_files(prefix: str) -> Iterator[tuple[str, str]]:
    """The ``SKILL.md`` files that the catalog's walk of a mapping lists below the
    folder *prefix*, with the paths to probe them by.

    The pairs have the form of ``kas_skill_scope._matches`` pairs. The walk does not
    descend a folder that ``skills_discovery._skippable_skill_dir`` names, as the
    catalog's walk does not. It follows a link to a folder. On Windows it lists each
    folder through ``kas_skill_scope._folder_entries``, which checks each link before
    anything runs through it. It lists at most ``kas_skill_scope._MAX_SKILL_FILES``
    folders (behind a link or not) and then raises ``kas_skill_scope._WalkTooWide``.
    """
    from kiro_crew.acp import kas_skill_scope as ks
    from kiro_crew.skills_discovery import _skippable_skill_dir

    listed = itertools.count(1)
    if not ks._SCREENS_WINDOWS_LINKS:
        for folder, folders, files in os.walk(prefix, followlinks=True):
            if next(listed) > ks._MAX_SKILL_FILES:
                raise ks._WalkTooWide(folder)
            folders[:] = [name for name in folders if not _skippable_skill_dir(name)]
            if "SKILL.md" in files:
                path = os.path.join(folder, "SKILL.md")
                yield path, path
        return
    start = ks._admitted(prefix)
    pending = [] if start is None else [(prefix, start)]
    while pending:
        spelled, probe = pending.pop()
        for name, child, kind, _counted in ks._folder_entries(
            probe, listed, True, folders_only=False, hidden=False
        ):
            if kind or (kind is None and os.path.isdir(child)):
                if not _skippable_skill_dir(name):
                    pending.append((os.path.join(spelled, name), child))
            elif name == "SKILL.md":
                yield os.path.join(spelled, name), child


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


def _reaches(pattern: str, folder: str) -> bool:
    """Whether ``fnmatch`` can match *pattern* against a path below *folder*.

    A matched path starts with the literal prefix of *pattern*, so that prefix must
    lie in *folder* or above it. A pattern that starts with a wildcard can match.
    """
    from kiro_crew import skills as sk

    parts, literal = sk._literal_split(pattern)
    if literal == 0:
        return True
    prefix = os.path.abspath(str(Path(*parts[:literal])))
    return sk._within_any(prefix, (folder,)) or sk._within_any(folder, (prefix,))


def _trusted_workspace_files(
    project_dir: str | Path | None, scope: list[str]
) -> tuple[dict[str, str | None], dict[str, str | None] | None, bool]:
    """The files of a trusted workspace's ``.kiro/skills`` that
    :func:`with_named_skill_allows` reads, as three values.

    Each path is spelled under the tree's canonical trust key
    (``skill_trust.canonical_key``). The tree counts only when
    ``skills_discovery.project_skill_tree_present`` admits it.

    - The first value maps each ``<folder>/SKILL.md`` file to the name
      ``kas_skill_scope._skill_name`` reads. It leaves out a file at the tree's root
      or below a nested folder, because KAS reads only ``<entry>/SKILL.md`` in that
      tree (``kas_skill_scope._workspace_skill_files``). It reads at most
      ``kas_skill_scope._MAX_SKILL_FILES`` names, the first ones in the walk's sorted
      order.
    - The second value maps each file at any depth that a glob of *scope* matches,
      in the same way, because the catalog serves each such file. A path matches
      when ``fnmatch`` matches it against a glob, or against the glob with its prefix
      spelled under the trust key (``skill_runtime.catalog._project_prefix``), as the
      catalog matches the tree's rows. It is ``None`` when more than
      ``kas_skill_scope._MAX_SKILL_FILES`` files match.
    - The third value says whether the first map holds every ``<folder>/SKILL.md``
      file.
    """
    if not project_dir:
        return {}, {}, True
    from kiro_crew import skill_trust
    from kiro_crew import skills as sk
    from kiro_crew.acp.kas_skill_scope import _MAX_SKILL_FILES, _skill_name

    key = skill_trust.canonical_key(project_dir)
    if key is None or not sk.project_skill_tree_present(project_dir):
        return {}, {}, True
    tree = Path(key) / ".kiro" / "skills"
    walk = [(folder, str(path)) for folder, path in sk._iter_skill_files(tree, confine_to=(key,))]
    found = [path for folder, path in walk if folder != "." and "/" not in folder]
    names = {path: _skill_name(Path(path)) for path in found[:_MAX_SKILL_FILES]}
    spellings = dict.fromkeys(
        spelling
        for g in scope
        for spelling in (g, sk._glob_with_prefix(g, sk._project_prefix(g, project_dir, key)))
    )
    patterns = [pattern for pattern in spellings if _reaches(pattern, str(tree))]
    matched = [path for _folder, path in walk if any(fnmatch.fnmatch(path, p) for p in patterns)]
    if len(matched) > _MAX_SKILL_FILES:
        return names, None, len(found) <= _MAX_SKILL_FILES
    held = {path: names[path] if path in names else _skill_name(Path(path)) for path in matched}
    return names, held, len(found) <= _MAX_SKILL_FILES
