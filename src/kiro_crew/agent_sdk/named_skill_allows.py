"""The skills of ``~/.kiro/skills`` and a trusted workspace's ``.kiro/skills`` that a
custom agent's own ``permissions`` allow by name.

KAS's own skill tool keeps such a skill for the agent's sessions
(:mod:`kiro_crew.acp.kas_skill_scope`). Kiro Crew's session skill scope adds such a
skill when it passes the checks of :func:`with_named_skill_allows`. ``skill_search``
and a ``$name`` token then reach it on every harness. This module reads the ACP
layer and Crew's skill catalog behind the agent-SDK boundary, and matches names as
KAS's tool does.
"""

from __future__ import annotations

import glob
import logging
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.skills import SkillsLoader, _ScopedSkillEntry

__all__ = ["with_named_skill_allows"]

logger = logging.getLogger(__name__)

#: The loader :func:`_loader` hands out, or ``None`` before the first read.
_catalog_loader: SkillsLoader | None = None
_catalog_loader_lock = threading.Lock()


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

    The scope holds the entries that Crew's skill catalog serves for *globs* and
    their companions (``skill_runtime.catalog._scoped_entries``). The session scope
    readers add the companion of each skill they list
    (``agent_discovery.with_companion_skills``), so a skill comes in with its
    companion or not at all. A skill stays out when *spec* also denies or asks for
    it, or for a companion the scope does not already hold as the same file, by
    skill name or folder name. It also stays out when it or its companion has the
    name of an entry (:func:`_entry_name`), or a folder name that, in any case,
    ends an entry's key. The agent's own copy of a name thus keeps its key, and a
    ``$`` token of its folder name keeps resolving to it
    (``skill_runtime.search.resolve_dollar_skills`` matches a key's last segment).

    A skill also stays out when its file or its companion's resolves outside its
    tree and outside ``skills_discovery._trusted_skill_roots``. That is the link the
    catalog's walk of the tree refuses (``skills_discovery._iter_skill_files``),
    whereas the catalog admits a mapped file through its own folder's real path. A
    skill stays out unless each companion has a name, or the companion's folder is
    not a link and :func:`_may_exist` then finds no entry at the companion's path. A
    broken link and a file or folder the process cannot read are such cases.

    The skills of a trusted workspace's ``.kiro/skills`` are the catalog's rows of
    that tree, which the confined walk (``skills_discovery._iter_skill_files`` with
    ``confine_to``) lists without any linked entry. Only the tree's top-level skills
    count, as KAS reads the tree, and a companion there has a name only when it is
    one of those rows. Each of their names is read through the catalog's
    descriptor-confined reader (:func:`_entry_name`).

    When the catalog says the scope is still building
    (``SkillsLoader.catalog_status``), or when it serves more entries for the scope
    than one read covers (``kas_skill_scope._MAX_SKILL_FILES``), *globs* come back
    unchanged and a warning names the agent. No entry's name is read then. When
    ``~/.kiro/skills`` or the workspace's tree holds more skills than one read
    covers, the read keeps only the first of them, the skills among those can still
    join, and one warning names the agent. When two files in the trees share a name,
    the first in tree order that no check keeps out counts. Each added path is
    escaped.

    The catalog is read through one loader per process (:func:`_loader`), so a
    trusted workspace's use of its trust is recorded once
    (``skills_body_reads._audit_project_skill_enforcement``). The rows it serves can
    be as old as its cache (``skills_discovery._ITER_CACHE_TTL_SECS``).

    Blocking file I/O: reads the catalog, which walks each mapping outside its
    roots, and the names of the entries it serves. It reads ``~/.kiro/skills`` and
    the names of the workspace tree's rows only when *spec* allows a name that none
    of the entries has, and skips the files already read. It then reads the
    companions of each candidate whose name the scope does not hold yet. On Windows,
    the reads of ``~/.kiro/skills`` and of the companions check each link before
    they list or stat anything through it (``kas_skill_scope._matches``). A link
    that the check refuses leaves out every skill below it. It resolves the paths of
    a candidate that passes the name and rule checks.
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
    served = _served(with_companion_skills(globs), project_dir)
    if served is None:
        logger.warning(
            "Skill scope of agent %r: the skill catalog is still building; "
            "no default-tree skill it allows by name is added",
            agent,
        )
        return globs
    entries, rows = served
    if len(entries) > _MAX_SKILL_FILES:
        logger.warning(
            "Skill scope of agent %r: more than %d skill files matched; "
            "no default-tree skill it allows by name is added",
            agent,
            _MAX_SKILL_FILES,
        )
        return globs
    names: dict[str, str | None] = {}

    def name_of(path: Path, within: str | None, root: str | None) -> str | None:
        identity = _identity(str(path))
        if identity not in names:
            names[identity] = _entry_name(path, within, root)
        return names[identity]

    taken = {
        name
        for entry in entries
        if (name := name_of(entry.path, entry.project_root, entry.mapping_root))
    }
    if allowed <= taken:
        return globs
    listed = {_identity(str(entry.path)) for entry in entries}
    leaves = {entry.key.rsplit("/", 1)[-1].casefold() for entry in entries}
    workspace = {str(path): name_of(path, within, None) for path, within in rows[:_MAX_SKILL_FILES]}
    held = {str(entry.path) for entry in entries}
    home, home_complete = _allowed_default_tree_files(
        spec, None, skip=held, replica=False, screen_links=True
    )
    candidates = [(name, path) for name, path in home if name not in taken]
    candidates += [
        (other, path)
        for path, other in workspace.items()
        if other and other in allowed and other not in taken
    ]
    if not (home_complete and len(rows) <= _MAX_SKILL_FILES):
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

    added: list[str] = []
    for name, path in candidates:
        if name in taken:
            continue
        entry = glob.escape(path)
        pairs = with_companion_skills([path])[1:]
        if path in workspace:
            companions = {pair: workspace[pair] for pair in pairs if pair in workspace}
        else:
            companions = _skill_files([glob.escape(pair) for pair in pairs], screen_links=True)[0]
        # The scope readers add each companion with its skill without checking it, so
        # each companion must clear the skill here. cleared checks for a link before
        # _may_exist runs, so no call resolves a path through a linked folder.
        if not all(cleared(pair, companions) for pair in pairs):
            continue
        group = {path: name, **companions}
        new = {file: other for file, other in group.items() if _identity(file) not in listed}
        found = {other for other in new.values() if other}
        folders = {leaf(file) for file in new}
        if found & taken or folders & leaves:
            continue
        if any(restricted(file, other) for file, other in new.items()):
            continue
        if not all(contained(file) for file in new):
            continue
        added.append(entry)
        listed.update(_identity(file) for file in new)
        taken |= found
        leaves |= folders
    return [*globs, *added]


def _served(
    scope: list[str], project_dir: str | Path | None
) -> tuple[list[_ScopedSkillEntry], list[tuple[Path, str]]] | None:
    """The entries Crew's skill catalog serves for the globs *scope*, and the
    ``<folder>/SKILL.md`` rows of a trusted workspace's ``.kiro/skills``, or ``None``
    while the catalog says the scope is still building.

    Each row comes as its path, spelled under the workspace's canonical trust key,
    and that key. The rows come in key order, and the read keeps at most one more
    of them than ``kas_skill_scope._MAX_SKILL_FILES``.
    """
    from kiro_crew.acp.kas_skill_scope import _MAX_SKILL_FILES
    from kiro_crew.skill_runtime.catalog import _iter_rows

    if not scope and not project_dir:
        return [], []
    loader = _loader()
    entries = loader._scoped_entries(project_dir, scope)
    rows: list[tuple[Path, str]] = []
    for key, path, within in _iter_rows(loader, project_dir) if project_dir else ():
        if within and key != "." and "/" not in key:
            rows.append((path, within))
            if len(rows) > _MAX_SKILL_FILES:
                break
    if loader.catalog_status(project_dir) == "building":
        return None
    return entries, rows


def _entry_name(path: Path, within: str | None, root: str | None) -> str | None:
    """The name ``kas_skill_scope._skill_name`` reads for the catalog's skill file
    *path*, or ``None`` when the read is refused.

    A row of the trusted workspace *within* is read through the catalog's reader for
    it (``SkillsLoader._read_enumerated_skill_bytes``), confined to that workspace and
    at most ``skills_body_reads.PROJECT_SKILL_BODY_CAP`` bytes, as the catalog reads
    its metadata. A mapped skill is read confined to *root*, the root the catalog
    admitted it under, by the descriptor-confined read that reader makes
    (``hooks.safe_read_file_bytes_nolink``). That read keeps only the first
    ``kas_skill_scope._FRONTMATTER_BYTES`` of the file, the bytes KAS reads a name
    from, so a longer file still has a name. A skill of Crew's own roots, with
    neither, is read as ``kas_skill_scope._skill_name`` reads a file.
    """
    from kiro_crew.acp.kas_skill_scope import _FRONTMATTER_BYTES, _name_in, _skill_name
    from kiro_crew.hooks import safe_read_file_bytes_nolink
    from kiro_crew.skills import PROJECT_SKILL_BODY_CAP

    if within is None and root is None:
        return _skill_name(path)
    if within is None:
        raw = safe_read_file_bytes_nolink(
            str(path),
            within_root=root,
            max_bytes=_FRONTMATTER_BYTES,
            allow_truncate=True,
            within_root_is_canonical=True,
        )
    else:
        raw = _loader()._read_enumerated_skill_bytes(
            path, within, max_bytes=PROJECT_SKILL_BODY_CAP, canonical_root=root
        )
    return None if raw is None else _name_in(raw, path)


def _loader() -> SkillsLoader:
    """The process's loader for :func:`_served`, built again after it closes."""
    global _catalog_loader
    from kiro_crew.skills import SkillsLoader

    with _catalog_loader_lock:
        if _catalog_loader is None or _catalog_loader._closed:
            # A scope read writes nothing. The gateway's startup syncs the builtin
            # skills.
            _catalog_loader = SkillsLoader(install_builtins=False)
        return _catalog_loader


def _identity(path: str) -> str:
    """*path* as the catalog compares two spellings of one file."""
    return os.path.normcase(os.path.abspath(path))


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
