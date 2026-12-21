"""Which skills a KAS session may load: Crew's skill scope as ``skill`` deny rules.

kiro-cli (v2) and KAS (v3) build a session's skill catalog differently. On kiro-cli
Crew's native launch turns ``chat.disableInheritingDefaultResources`` on, so the
session loads only the skills its spec maps (or the inherited trees, served by Crew's
``skill_search``). KAS reads no
``cli.json``: it loads every skill under ``~/.kiro/skills``, Kiro cloud's replica
(:mod:`kiro_crew.kiro_cloud_skills`) and the workspace's ``.kiro/skills`` on top of
the injected agent's ``resources`` (measured on kiro-cli 2.35.1: a spec mapping 3
skills ran with 45 on KAS and with 3 through Crew's v2 path). A replica skill is
offered wherever no rule narrows the catalog, where a default-tree scope is held to
the trees Crew admits, and to an agent whose own ``permissions`` allow it by name; a
mapped scope does not take it in, and it is never copied.

The ``customAgents`` wire has no field that turns that off, but its ``permissions``
does reach the catalog: KAS drops every skill the policy denies under the ``skill``
capability, keyed on the skill's name, from the list its skill tool offers. So the
v2 scope is re-expressed as one deny rule: ``deny skill`` with the in-scope names as
``exclude``. Measured on the same spec, the rule took the session from 45 skills to
the spec's 3. A deny only narrows, so it needs no pass through the governance ceiling.

KAS ANDs ``exclude`` patterns onto every statement it compiles and does not split
them; its compiler records that a condition tree past roughly 114 patterns overflows
cedar-wasm's stack, and Crew bounds every rule it sends at
``kas_permissions._MAX_PATTERNS_PER_RULE`` (64) for that reason (measured live here
up to 35). Past that bound the rule is written the other way round: one ``deny`` per
out-of-scope name found in the trees KAS loads by default, which splits like any
``match`` list. That form cannot see a skill added to those trees after session
start, and a name with glob characters cannot be denied literally, so such a skill
stays offered.

The scope is read from the spec the session is projected with (``skill://``
entries, else the inherited trees for a spec that may inherit them) -- the rules
``agent_discovery.agent_skill_globs`` applies on kiro-cli -- plus every default-tree
skill the spec's own ``permissions`` allow by name: KAS loads those trees anyway,
and denying a skill the agent's author explicitly allows would override the
author. Skill files are read through ``hooks.safe_read_prefix``; a skill whose
opened file ``kas_prompt_paths.is_unsafe_prompt_path`` refuses is never copied.

KAS also refuses a SKILL.md kiro-cli loads (:func:`refused_skill_copies`): one with no
front matter, no ``name`` or ``description``, or front matter its YAML parser rejects,
and, in its default trees, a name outside ``[a-z0-9-]`` or a description over 1024
characters. kiro-cli falls back to the path and "No description available"; KAS drops
the skill without a word. For each in-scope skill KAS would drop, Crew writes a fixed
copy under the data home and adds it to the agent's ``resources`` as ``skill://``.

See ``docs/system-specs/modules/memory-skills-hooks.md`` (KAS skill scope).
"""

from __future__ import annotations

import contextlib
import fnmatch
import functools
import glob
import hashlib
import itertools
import json
import logging
import os
import stat
import time
import weakref
from collections.abc import Callable, Collection, Generator, Iterator
from contextvars import ContextVar
from pathlib import Path, PurePath
from typing import Any, NamedTuple

from kiro_crew.acp.kas_permissions import _MAX_PATTERN_LENGTH, _MAX_PATTERNS_PER_RULE

logger = logging.getLogger(__name__)

#: KAS's capability for a skill (``CAPABILITY_BY_TOOL["disclose_context"]``).
SKILL_CAPABILITY = "skill"

#: How many skill files one scope resolution reads, at most.
_MAX_SKILL_FILES = 2048

#: How much of a skill file is read for its frontmatter.
_FRONTMATTER_BYTES = 64 * 1024

#: Characters KAS's matcher reads as a pattern; a name carrying one cannot be an
#: exact ``exclude`` entry, so it is left out (left denied) rather than widened.
_PATTERN_CHARS = frozenset("*?[]{}")


def _skill_name(path: Path) -> str | None:
    """The skill's frontmatter ``name`` as KAS reads it (:func:`_kas_reading`), else
    as Crew's own reader reads it, else its directory's name. KAS has no such
    fallback and drops a skill without a name; :func:`refused_skill_copies` gives
    that skill a copy KAS loads."""
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive
    from kiro_crew.frontmatter import SKILL_LOADER, parse_frontmatter
    from kiro_crew.hooks import safe_read_prefix

    # A ``skill://`` path comes from a spec, which may point anywhere: the read
    # goes through the sensitive-path fence and refuses a credential store.
    raw = safe_read_prefix(_share_as_drive(str(path)), _FRONTMATTER_BYTES)
    if raw is None:
        return None
    # ``utf-8-sig``, as every SKILL.md reader decodes: a BOM would hide the fence.
    head = raw.decode("utf-8-sig", errors="replace")
    name = (_kas_reading(head).name or "").strip()
    if not name:
        name = (parse_frontmatter(head, SKILL_LOADER).get("name") or "").strip()
    if not name:
        name = path.parent.name if path.name == "SKILL.md" else path.stem
    return name or None


def _literal(name: str) -> bool:
    """Whether *name* can be a policy pattern that matches only itself."""
    return len(name) <= _MAX_PATTERN_LENGTH and not (_PATTERN_CHARS & set(name))


#: Whether :func:`_matches` screens each link it meets. True on Windows only, where a
#: link can point at a network share and a stat through it opens an SMB connection.
_SCREENS_WINDOWS_LINKS = os.name == "nt"

#: How many folders deep all ``**`` parts of one pattern descend together on Windows.
#: A link that the screen admits can lead back up its own tree, and the walk stops at
#: this depth instead of looping.
_MAX_RECURSIVE_DEPTH = 255


class _WalkTooWide(Exception):
    """Raised by the Windows walk of :func:`_matches` at its folder bound."""


def _matches(pattern: str) -> Iterator[tuple[str, str]]:
    """Each path that *pattern* matches, as ``glob.iglob(pattern, recursive=True)``
    finds it, paired with the path to probe it by.

    On POSIX the two are the same. On Windows the walk passes a symbolic link or a junction only
    after :func:`_admitted` vets it, before anything is listed or stat-ed through it. The path to
    probe names the vetted target, so no probe runs through the link itself. A link that the check
    refuses is left out with everything below it. Each match is still spelled through the link, as
    the pattern names it. Like glob, the walk lists every folder of a tree without links. Below the
    links it follows, it lists at most :data:`_MAX_SKILL_FILES` folders and then raises
    :class:`_WalkTooWide`, so links that lead back up a tree cannot make it loop. A final separator
    or ``.`` part matches as it does in glob.
    """
    if not _SCREENS_WINDOWS_LINKS:
        return ((match, match) for match in glob.iglob(pattern, recursive=True))
    matches, last = _screened_matches(pattern), os.path.basename(pattern)
    if last == "." and not glob.has_magic(PurePath(pattern).name):
        return ((m, p) for m, p in matches if os.path.lexists(os.path.join(p, os.curdir)))
    return ((m, p) for m, p in matches if last not in ("", ".") or os.path.isdir(p))


def _admitted(path: str) -> str | None:
    """*path* as the Windows checks of ``hooks.screen_file_path`` admit it, with each
    link on it replaced by the target that the checks vetted, or ``None``.

    The checks run in the order that function runs them, without its sensitive-path
    fence. The path must be one the OS can represent. An extended-length local
    spelling (``\\\\?\\C:\\...``) is folded to its plain form. A network share outside
    the folders this gateway writes to (``hooks.unc_probe_allowed``) is refused, as
    spelled and again as an absolute path. The shared link screen
    (``hooks._screen_windows_links``) then refuses a link whose target it refuses,
    such as a share. The screen reads each link's own target and resolves nothing
    through a link.
    """
    from kiro_crew import hooks

    if not hooks._is_representable_path(path):
        return None
    folded = hooks._fold_extended_length_local(path)
    if hooks.is_unc_shape(folded) and not hooks.unc_probe_allowed(folded):
        return None
    target = os.path.abspath(folded)
    if hooks.is_unc_shape(target) and not hooks.unc_probe_allowed(target):
        return None
    return hooks._screen_windows_links(target)


def _literal_count(pattern: PurePath) -> int:
    """How many of the parts of *pattern* come before its first wildcard part.

    The drive and root count as literal, as glob counts them. The ``?`` of an
    extended-length drive (``\\\\?\\C:\\``) is therefore not a wildcard.
    """
    parts = pattern.parts
    literal = 1 if pattern.anchor else 0
    while literal < len(parts) and not glob.has_magic(parts[literal]):
        literal += 1
    return literal


def _screened_matches(pattern: str) -> Iterator[tuple[str, str]]:
    """:func:`_matches` on Windows, starting at the pattern's literal prefix. The walk
    spells that prefix as :class:`pathlib.Path` spells it."""
    path = Path(pattern)
    parts = path.parts
    literal = _literal_count(path)
    spelled = os.path.join(*parts[:literal]) if literal else ""
    probe = _admitted(spelled or os.curdir)
    if probe is not None:
        yield from _descend(spelled, probe, parts[literal:], 0, itertools.count(1), False)


def _descend(
    spelled: str, probe: str, rest: tuple[str, ...], depth: int, listed: Iterator[int], linked: bool
) -> Iterator[tuple[str, str]]:
    """The matches of the pattern parts *rest* below the folder *spelled*, which
    *probe* names with no link on it, as glob reads each kind of part.

    *depth* counts the folders that all ``**`` parts of the pattern have descended together.
    *listed* numbers the folders that the walk lists below a link it followed, and *linked* says
    whether *spelled* lies below one. A literal part that the OS cannot represent
    (``hooks._is_representable_path``) matches nothing, as in glob.
    """
    from kiro_crew import hooks
    from kiro_crew.platform_compat_links import is_link_or_junction

    if not rest:
        if os.path.lexists(probe):
            yield spelled, probe
        return
    part, tail = rest[0], rest[1:]
    if part == "**":
        if tail or os.path.isdir(probe):
            yield from _descend(spelled, probe, tail, depth, listed, linked)
        if depth < _MAX_RECURSIVE_DEPTH:
            entries = _folder_entries(probe, listed, linked, folders_only=bool(tail), hidden=False)
            for name, child, is_folder, below in entries:
                if is_folder or (is_folder is None and os.path.isdir(child)):
                    yield from _descend(
                        os.path.join(spelled, name), child, rest, depth + 1, listed, below
                    )
                else:
                    yield os.path.join(spelled, name), child
        return
    if glob.has_magic(part):
        hidden = part.startswith(".")
        entries = _folder_entries(probe, listed, linked, folders_only=bool(tail), hidden=hidden)
        for name, child, _is_folder, below in entries:
            if fnmatch.fnmatch(name, part):
                yield from _descend(os.path.join(spelled, name), child, tail, depth, listed, below)
        return
    child = os.path.join(probe, part)
    if not hooks._is_representable_path(child) or not os.path.lexists(child):
        return
    via = is_link_or_junction(child)
    target = _admitted(child) if via else child
    if target is not None:
        yield from _descend(os.path.join(spelled, part), target, tail, depth, listed, linked or via)


def _folder_entries(
    folder: str, listed: Iterator[int], counted: bool, *, folders_only: bool, hidden: bool
) -> Iterator[tuple[str, str, bool | None, bool]]:
    """The name of each entry of *folder*, with the path to probe it by, whether the
    entry is a folder, and whether a listing of the entry counts toward the folder bound.

    A name that starts with "." is left out unless *hidden* is true. With *folders_only*, an entry
    that is not a folder is left out. A link stands for the target :func:`_admitted` vets, and one
    it refuses is left out. For a link, the third value is ``None`` unless *folders_only* is true,
    so a caller that does not read it costs no stat of the target. A folder that cannot be listed
    has no entries, as glob treats it. When *counted* is true, the listing takes a number from
    *listed*, and a number past :data:`_MAX_SKILL_FILES` raises :class:`_WalkTooWide` before the
    folder is listed. An entry's listing counts when *counted* is true or the entry is a link.
    """
    if counted and next(listed) > _MAX_SKILL_FILES:
        raise _WalkTooWide(folder)
    try:
        with os.scandir(folder) as scan:
            entries = list(scan)
    except OSError:
        return
    for entry in entries:
        if not hidden and entry.name.startswith("."):
            continue
        try:
            is_link = _is_link_entry(entry)
        except OSError:
            continue
        if not is_link:
            is_folder: bool | None = entry.is_dir(follow_symlinks=False)
            if is_folder or not folders_only:
                yield entry.name, entry.path, is_folder, counted
            continue
        target = _admitted(entry.path)
        if target is None:
            continue
        is_folder = os.path.isdir(target) if folders_only else None
        if is_folder or not folders_only:
            yield entry.name, target, is_folder, True


def _within_bound(
    matches: Iterator[tuple[str, str]], pattern: str, stops: list[str]
) -> Iterator[tuple[str, str]]:
    """The pairs of *matches* that the walk of *pattern* yields before its folder bound.
    A walk that stops there (:class:`_WalkTooWide`) joins *stops*, and one warning names
    its pattern."""
    try:
        yield from matches
    except _WalkTooWide:
        stops.append(pattern)
        logger.warning(
            "KAS skill scope: the walk of %s lists more than %d folders; the rest is left out",
            pattern,
            _MAX_SKILL_FILES,
        )


def _skill_files(
    globs: list[str],
    *,
    ordered: bool = True,
    skip: Collection[str] = (),
    prune: Callable[[str], Callable[[str], bool] | None] | None = None,
    walk: Callable[[str], Iterator[tuple[str, str]]] | None = None,
) -> tuple[dict[str, str | None], bool]:
    """Each skill file *globs* match, as its path mapped to its :func:`_skill_name`,
    and whether the walk read every match. *walk*, when given, walks each pattern in
    place of :func:`_matches`, and must yield the same pairs and check links the same way.

    A file two globs match is read and counted once. A path in *skip* counts
    without being read or listed. A match whose ``stat`` fails, such as one behind
    a folder the process may not search, counts as no file. *prune* maps each
    pattern to ``None`` or to a predicate of the pattern's matches. A file that the
    predicate is true for counts, but only a pattern whose predicate is not true
    for the file reads and lists it. The walk stops past
    :data:`_MAX_SKILL_FILES` files and then answers ``False``. With *ordered*, each
    pattern's matches are listed whole and read in sorted order. Without it, they
    are read in the order the file system lists them, so the listing also stops at
    the bound. Each pattern is walked by :func:`_matches`, so on Windows a link is
    checked before anything is listed or stat-ed through it. A walk that stops at its
    folder bound keeps what it found (:func:`_within_bound`), and the read goes on to
    the next pattern. The read then answers ``False``.
    """
    names: dict[str, str | None] = {}
    counted: set[str] = set()
    pruned: set[str] = set()
    stops: list[str] = []
    for pattern in globs:
        skips = prune(pattern) if prune is not None else None
        matches = _within_bound((walk or _matches)(pattern), pattern, stops)
        for match, probe in sorted(matches) if ordered else matches:
            if match in counted and match not in pruned:
                continue
            if match not in counted:
                if not os.path.isfile(probe):
                    continue
                counted.add(match)
                if len(counted) > _MAX_SKILL_FILES:
                    return names, False
            if skips is not None and skips(match):
                pruned.add(match)
                continue
            pruned.discard(match)
            if match not in skip:
                names[match] = _skill_name(Path(match))
    return names, not stops


def skill_names(globs: list[str]) -> set[str]:
    """The names of the skill files *globs* match, bounded by :data:`_MAX_SKILL_FILES`."""
    names, complete = _skill_files(globs)
    if not complete:
        logger.warning(
            "KAS skill scope: more than %d skill files matched, or a walk listed more folders "
            "than that; the rest are left out",
            _MAX_SKILL_FILES,
        )
    return {name for name in names.values() if name}


def _default_tree_globs(work_dir: str | Path | None, *, replica: bool = True) -> list[str]:
    """The skill trees KAS loads for every session, whatever the agent maps, as far
    as Crew admits them: ``~/.kiro/skills``, Kiro cloud's replica
    (:mod:`kiro_crew.kiro_cloud_skills`) and, only for a project trust admits, the
    workspace's ``.kiro/skills`` (KAS loads that one either way). With *replica*
    false, the replica is left out. Each root is escaped, so a folder name holding
    ``[`` matches itself."""
    from kiro_crew.config import paths
    from kiro_crew.kiro_cloud_skills import replica_skill_globs
    from kiro_crew.skills import project_skill_tree_present

    def tree(root: Path) -> str:
        return str(Path(glob.escape(str(root))) / "*" / "SKILL.md")

    globs = [tree(paths.kiro_home() / "skills"), *(replica_skill_globs() if replica else [])]
    if work_dir and project_skill_tree_present(work_dir):
        globs.append(tree(Path(work_dir) / ".kiro" / "skills"))
    return globs


def default_tree_skill_names(work_dir: str | Path | None) -> set[str]:
    """The names KAS gives the skills it loads by itself for a session no rule
    narrows: the trees of :func:`_default_tree_globs`, read as :func:`skill_names`
    reads them. Blocking."""
    return skill_names(_default_tree_globs(work_dir))


class WorkspaceSkillCensusIncomplete(RuntimeError):
    """The workspace's skills could not all be named, so a deny list built from them
    would leave the rest offered. :func:`skill_scope_rules` lets it propagate so the
    caller denies every skill instead, except where it narrows a default-tree scope
    (:func:`_unadmitted_workspace_skills`)."""


def _workspace_skill_files(root: Path) -> list[tuple[str, Path]]:
    """``(folder, SKILL.md)`` for each skill file KAS reads in *root*'s ``.kiro/skills``.

    KAS (``scanSkillsDirectory``) reads ``<entry>/SKILL.md`` for every top-level
    entry that is a directory or a link, whatever its name (a dot folder or
    ``node_modules`` too), following a link anywhere on that path. Crew follows no
    link here, so anything on that path it cannot see as KAS does raises
    :class:`WorkspaceSkillCensusIncomplete`: a link, a directory it cannot open or
    list, or a ``SKILL.md`` that is not a regular file. Only absence is no skill: no
    tree, a folder without ``SKILL.md``, or an entry that is neither a directory nor
    a link, which KAS never opens.
    """
    from kiro_crew.skills import _open_project_dir_chain

    base = root / ".kiro" / "skills"
    for part in (root / ".kiro", base):
        try:
            mode = os.lstat(part).st_mode
        except (FileNotFoundError, NotADirectoryError):
            return []
        except OSError as exc:
            raise WorkspaceSkillCensusIncomplete(
                f"workspace {os.fspath(part)!r} could not be read"
            ) from exc
        if stat.S_ISLNK(mode):
            raise WorkspaceSkillCensusIncomplete(
                f"workspace {os.fspath(part)!r} is a link KAS follows"
            )
        if not stat.S_ISDIR(mode):
            return []
    fd = _open_project_dir_chain(base)
    if fd is None:
        raise WorkspaceSkillCensusIncomplete(f"workspace {os.fspath(base)!r} could not be opened")
    files: list[tuple[str, Path]] = []
    try:
        # Streamed: only a folder or link is kept, and the cap is enforced on the
        # first one past it, so a huge listing is neither held nor read to its end.
        folders: list[tuple[str, bool]] = []
        with os.scandir(fd) as scan:
            for entry in scan:
                link = entry.is_symlink()
                if not (link or entry.is_dir(follow_symlinks=False)):
                    continue
                if len(folders) >= _MAX_SKILL_FILES:
                    raise WorkspaceSkillCensusIncomplete(
                        f"workspace has more than {_MAX_SKILL_FILES} skill folders, the most one scope reads"
                    )
                folders.append((entry.name, link))
        for name, link in sorted(folders):
            if link:
                raise WorkspaceSkillCensusIncomplete(
                    f"workspace skill {name!r} is a link KAS follows"
                )
            try:
                skill = os.stat(f"{name}/SKILL.md", dir_fd=fd, follow_symlinks=False).st_mode
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(skill):
                raise WorkspaceSkillCensusIncomplete(
                    f"workspace skill {name!r} has a SKILL.md that is not a regular file"
                )
            files.append((name, base / name / "SKILL.md"))
    except OSError as exc:
        raise WorkspaceSkillCensusIncomplete(
            f"workspace {os.fspath(base)!r} could not be listed"
        ) from exc
    finally:
        os.close(fd)
    return files


#: ``FILE_ATTRIBUTE_REPARSE_POINT``; :mod:`stat` defines it on Windows only.
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _is_link_entry(entry: os.DirEntry[str]) -> bool:
    """Whether a listed entry is a link or any other reparse point, read from the
    listing itself: on Windows ``DirEntry`` answers from the directory's own find
    data and opens nothing, where ``os.lstat`` would resolve a reparse point that is
    not a name surrogate."""
    # shortcut: a cloud-files (OneDrive) placeholder below the cwd counts as a reparse
    # point too, so such a project's .kiro tree still fails closed, as on main; refusing
    # only name surrogates (st_reparse_tag) would admit it if one is ever reported.
    if entry.is_symlink() or entry.is_junction():
        return True
    attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    return bool(attributes & _FILE_ATTRIBUTE_REPARSE_POINT)


def _windows_same_name(listed: str, name: str) -> bool:
    """Whether Windows may open *listed* as *name*. Matched widely, through both
    ``casefold`` and ``upper`` (NTFS folds by an upper-case table, so ``.kıro``
    opens as ``.kiro``), since an over-match only fails closed."""
    return listed.casefold() == name.casefold() or listed.upper() == name.upper()


def _listed(parent: Any, name: str) -> os.DirEntry[str] | None:
    """The entry KAS opens as *parent*/*name*, from *parent*'s listing, or ``None``.

    Windows matches names case-blind, so there any entry that folds to *name* is the
    one; two such entries (a case-sensitive folder) cannot be told apart and raise.
    """
    from kiro_crew.platform_compat_links import IS_POSIX

    found: list[os.DirEntry[str]] = []
    # By path on Windows, which is sound only while *parent* is pinned: its handle
    # holds no FILE_SHARE_DELETE, so it and every folder above it cannot be renamed
    # or replaced by a junction until the pin closes.
    try:
        with os.scandir(parent.fileno() if IS_POSIX else parent.path) as scan:
            for entry in scan:
                if entry.name == name if IS_POSIX else _windows_same_name(entry.name, name):
                    found.append(entry)
    except OSError as exc:
        # A folder KAS may search but Crew cannot list fails closed here.
        raise WorkspaceSkillCensusIncomplete(
            f"workspace {parent.path!r} could not be listed"
        ) from exc
    if len(found) > 1:
        raise WorkspaceSkillCensusIncomplete(
            f"workspace {os.path.join(parent.path, name)!r} has more than one entry of that name"
        )
    return found[0] if found else None


def _pinned_child(parent: Any, name: str) -> Any:
    """*parent*'s child directory *name*, pinned, or ``None`` when KAS finds no
    directory there. A link or reparse point raises: KAS follows it."""
    entry = _listed(parent, name)
    if entry is None:
        return None
    path = os.path.join(parent.path, entry.name)
    if _is_link_entry(entry):
        raise WorkspaceSkillCensusIncomplete(f"workspace {path!r} is a link KAS follows")
    if not entry.is_dir(follow_symlinks=False):
        return None
    try:
        # The open itself refuses a reparse point at the name (CreateFileW with
        # FILE_FLAG_OPEN_REPARSE_POINT on Windows, O_NOFOLLOW on POSIX).
        return parent.child(entry.name)
    except OSError as exc:
        raise WorkspaceSkillCensusIncomplete(f"workspace {path!r} could not be opened") from exc


def _pinned_workspace_skill_files(root: Path) -> Generator[tuple[str, Path], None, None]:
    """:func:`_workspace_skill_files` for a platform without descriptor-relative
    opens (Windows), as a generator: each ``(folder, SKILL.md)`` is yielded while
    every folder on its path is pinned (``platform_compat_links.PinnedDirectory``),
    so the caller's read of it goes by a path nothing can re-point. The same entries
    raise as there. *root* is already resolved; nothing below it is resolved by path
    except through a pin.
    """
    from kiro_crew.platform_compat_links import IS_POSIX, PinnedDirectory, pin_directory

    try:
        # *root* is realpath's answer, so a cloud-files (OneDrive) folder is opened as
        # the folder it is; every entry below it is still refused on any reparse point
        # (_is_link_entry, and the pins below keep links_only off).
        top = PinnedDirectory(pin_directory(root, links_only=True), os.fspath(root))
    except OSError as exc:
        raise WorkspaceSkillCensusIncomplete(
            f"workspace {os.fspath(root)!r} could not be opened"
        ) from exc
    with top:
        kiro = _pinned_child(top, ".kiro")
        if kiro is None:
            return
        with kiro:
            skills = _pinned_child(kiro, "skills")
            if skills is None:
                return
            with skills:
                folders: list[str] = []
                try:
                    # By path on Windows: sound only inside these pins (see _listed).
                    with os.scandir(skills.fileno() if IS_POSIX else skills.path) as scan:
                        for entry in scan:
                            if _is_link_entry(entry):
                                raise WorkspaceSkillCensusIncomplete(
                                    f"workspace skill {entry.name!r} is a link KAS follows"
                                )
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                            if len(folders) >= _MAX_SKILL_FILES:
                                raise WorkspaceSkillCensusIncomplete(
                                    f"workspace has more than {_MAX_SKILL_FILES} skill folders, the most one scope reads"
                                )
                            folders.append(entry.name)
                except OSError as exc:
                    raise WorkspaceSkillCensusIncomplete(
                        f"workspace {skills.path!r} could not be listed"
                    ) from exc
                for name in sorted(folders):
                    # Judged from the listing above; the open refuses a reparse point.
                    try:
                        folder = skills.child(name)
                    except OSError as exc:
                        raise WorkspaceSkillCensusIncomplete(
                            f"workspace skill {name!r} could not be opened"
                        ) from exc
                    with folder:
                        skill_md = _listed(folder, "SKILL.md")
                        if skill_md is None:
                            continue
                        if _is_link_entry(skill_md) or not skill_md.is_file(follow_symlinks=False):
                            raise WorkspaceSkillCensusIncomplete(
                                f"workspace skill {name!r} has a SKILL.md that is not a regular file"
                            )
                        yield name, Path(folder.path) / skill_md.name


#: How much of a failed census's message is kept for the later askers of a start.
_MAX_CENSUS_MESSAGE = 1024

#: The censuses of the session start in progress: a reference to its
#: ``build_reuse.one_build`` block, and each ``cwd``'s literal names or failure message.
_CENSUSES: ContextVar[tuple[weakref.ref[Any], dict[str, frozenset[str] | str]] | None] = ContextVar(
    "kas_workspace_censuses", default=None
)


def _workspace_skill_names(work_dir: str | Path | None) -> set[str]:
    """:func:`_census`'s literal names, taken once per session start for each *work_dir*.

    The parent and each sub-agent target of one start ask about the same ``cwd``.
    The answer is kept beside ``build_reuse``'s budget, not in it: a wide parent's
    skill reads can fill that budget first, and each target would census again. It
    holds at most :data:`_MAX_SKILL_FILES` names of at most ``_MAX_PATTERN_LENGTH``
    characters; :func:`skill_scope_rules` denies no other name. Outside a
    ``one_build`` block every call censuses. A census that raised raises again, as
    the same message, for every asker; only the message is kept, so the error has
    no ``__cause__``.
    """
    from kiro_crew import build_reuse

    def census() -> frozenset[str] | str:
        try:
            return frozenset(filter(_literal, _census(work_dir)))
        except WorkspaceSkillCensusIncomplete as exc:
            return str(exc)[:_MAX_CENSUS_MESSAGE]

    build = build_reuse._KEPT.get()
    if build is None:
        got = census()
    else:
        slot = _CENSUSES.get()
        if slot is None or slot[0]() is not build:
            # A weak reference, so the slot never keeps a finished start's answers.
            slot = (weakref.ref(build), {})
            _CENSUSES.set(slot)
        cwd = os.fspath(work_dir) if work_dir else ""
        if cwd not in slot[1]:
            slot[1][cwd] = census()
        got = slot[1][cwd]
    if isinstance(got, str):
        raise WorkspaceSkillCensusIncomplete(got)
    return set(got)


def _unadmitted_workspace_skills(work_dir: str | Path | None) -> bool:
    """Whether KAS may load a skill from *work_dir*'s ``.kiro/skills`` that Crew's
    project trust has not admitted: the census names one, or cannot tell. KAS loads
    no workspace skill whose name is not literal, so the census's filter hides none."""
    from kiro_crew.skills import project_skill_tree_present

    if project_skill_tree_present(work_dir):
        return False
    try:
        return bool(_workspace_skill_names(work_dir))
    except WorkspaceSkillCensusIncomplete:
        return True


def _census(work_dir: str | Path | None) -> frozenset[str]:
    """The names KAS may give the skills in *work_dir*'s ``.kiro/skills``, trusted or not.

    KAS loads that tree for every session whatever Crew's project trust says, while
    :func:`_default_tree_globs` lists it for a trusted project only, so the
    deny-by-name form names its skills from here too. The tree is listed as KAS lists
    it (:func:`_workspace_skill_files`, or :func:`_pinned_workspace_skill_files` where
    there are no descriptor-relative opens) and each file read through the no-link
    read. Each skill is named as KAS names it
    (:func:`_kas_reading`), not by its folder, and every front-matter ``name`` is
    kept, whether or not KAS would accept the rest: denying a name KAS does not
    load costs nothing.

    For a deny list a partial census leaves the skills it missed offered, so every
    skill it cannot name raises :class:`WorkspaceSkillCensusIncomplete`: a platform
    a *work_dir* that is not
    verifiably the absolute directory ACP names (it is never trimmed), a tree past
    :data:`_MAX_SKILL_FILES` folders, one Crew cannot list as KAS does, a skill file
    the read refuses, front matter still open at :data:`_FRONTMATTER_BYTES` (KAS
    reads the whole file), or front matter whose ``name`` only Crew's reader refuses.
    """
    from kiro_crew import skill_trust
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive
    from kiro_crew.hooks import safe_read_file_bytes_nolink

    if not work_dir:
        return frozenset()
    # The cwd exactly as ACP sends it: ``skill_trust.canonical_key`` expands ``~``,
    # which can name a different checkout than the one KAS reads.
    raw_dir = os.fspath(work_dir)
    try:
        key = os.path.realpath(raw_dir) if os.path.isabs(raw_dir) else ""
        verified = bool(key) and os.path.isdir(key)
    except (OSError, ValueError):
        verified = False
    if not verified:
        raise WorkspaceSkillCensusIncomplete(
            f"workspace {raw_dir!r} is not a directory Crew can verify"
        )
    names: set[str] = set()
    # shortcut: on Windows the cwd and the folders above it are resolved by path (the
    # realpath above), as KAS and _skill_scope's callers already do; everything below
    # them is pinned. A handle-relative NtCreateFile walk would close that too.
    if skill_trust.project_skill_traversal_supported():
        files = (f for f in _workspace_skill_files(Path(key)))
    else:
        files = _pinned_workspace_skill_files(Path(key))
    with contextlib.closing(files):
        for folder, path in files:
            # One byte past the bound tells a file that fits from one that was cut.
            raw = safe_read_file_bytes_nolink(
                _share_as_drive(str(path)),
                within_root=key,
                max_bytes=_FRONTMATTER_BYTES + 1,
                allow_truncate=True,
                within_root_is_canonical=True,
            )
            if raw is None:
                raise WorkspaceSkillCensusIncomplete(
                    f"workspace skill {folder!r} could not be read"
                )
            reading = _kas_reading(raw.decode("utf-8", errors="replace"))
            if reading.unclosed and len(raw) > _FRONTMATTER_BYTES:
                raise WorkspaceSkillCensusIncomplete(
                    f"workspace skill {folder!r} has front matter running past the "
                    f"{_FRONTMATTER_BYTES} bytes read"
                )
            # Only the name is denied by, so a name read cleanly beside another field
            # of the wrong type still counts; a name Crew could not read does not.
            if reading.unproven and reading.name is None:
                raise WorkspaceSkillCensusIncomplete(
                    f"workspace skill {folder!r} has front matter Crew's reader refuses and KAS's may not"
                )
            if reading.name:
                names.add(reading.name)
    return frozenset(names)


def _spec_globs(
    agent: str, spec: dict[str, Any], spec_path: Path, work_dir: Any
) -> list[str] | None:
    """The skill globs *spec* resolves to under ``agent_skill_globs``' rules, or
    ``None`` for an unmapped whole-catalog template.

    Its ``skill://`` entries, else the inherited trees for a spec that may inherit
    them (kiro-cli's rule, so inherited trees count); for the crewmate's conductor,
    its entries plus those trees.
    """
    from kiro_crew.agent_discovery import (
        WHOLE_CATALOG_TEMPLATES,
        can_inherit_skills,
        expand_skill_uri,
        inherited_skill_globs,
        mate_conductor_scope,
        skill_resource_uris,
    )

    globs = [
        g
        for uri in skill_resource_uris(spec)
        if (g := expand_skill_uri(uri, spec_path, project_dir=work_dir))
    ]
    if globs:
        # The crewmate conductor's mapping adds to the inherited trees, by the one
        # rule ``agent_skill_globs`` returns through.
        return mate_conductor_scope(agent, spec, globs, work_dir)
    if agent in WHOLE_CATALOG_TEMPLATES:
        return None
    return inherited_skill_globs(work_dir) if can_inherit_skills(spec) else []


def scope_globs(
    agent: str,
    spec: dict[str, Any],
    *,
    agents_dir: Path,
    work_dir: str | Path | None,
) -> list[str] | None:
    """The skill globs this session loads on kiro-cli, or ``None`` for the default trees.

    ``None`` is the whole catalog (an unmapped template in ``WHOLE_CATALOG_TEMPLATES``:
    ``kirocrew``, ``kirocrew-worker`` and the crewmate's conductor and worker)
    or a scope that is exactly the default trees KAS loads by itself, as Crew admits
    them (:func:`skill_scope_rules`).

    The scope is read from *spec*, the spec this session is projected with, and
    from nothing else. Never re-resolved by name: a checkout spec that shadows a
    user-level name is not the one KAS runs (``harness/kas.resolve_projected_spec``).
    Never from the session key's skill-scope pin (``skill_scope_pin``) either: the
    gateway sets that pin per turn, after the session is built, so a session
    started for a turn that switched away from an app agent would still read the
    app's file. An app-bound session's projected spec IS its registered file
    (``apps.agent_launch.read_bound_app_spec``), and a crewmate worker's is already
    its merged session spec.
    """
    globs = _spec_globs(agent, spec, agents_dir / f"{agent}.json", work_dir)
    if globs is None or _inherits_default_trees(agent, spec, globs, work_dir):
        return None
    return [*globs, *_allowed_default_tree_skills(spec, work_dir)]


def _authored_skill_allows(spec: dict[str, Any]) -> set[str]:
    """The skill names *spec*'s own ``permissions`` allow by name.

    Only a plain ``{capability: skill, effect: allow, match: [...]}`` rule counts,
    and only its literal entries: a rule with any other key (a condition, an
    ``exclude``) or a pattern entry does not say which skills it means.
    """
    block = spec.get("permissions")
    rules = block.get("rules") if isinstance(block, dict) else None
    names: set[str] = set()
    for rule in rules if isinstance(rules, list) else []:
        if not isinstance(rule, dict) or set(rule) - {"capability", "effect", "match"}:
            continue
        if rule.get("capability") != SKILL_CAPABILITY or rule.get("effect") != "allow":
            continue
        match = rule.get("match")
        if isinstance(match, list):
            names.update(m for m in match if isinstance(m, str) and _literal(m))
    return names


def _allowed_default_tree_skills(spec: dict[str, Any], work_dir: str | Path | None) -> list[str]:
    """The default-tree skill files whose name *spec*'s own ``permissions`` allow.

    KAS loads the default trees for every session. The deny rule would refuse a
    skill there that the agent's author allowed by name, and the author's allow is
    the narrower statement of intent, so such a skill stays in scope. Each path is
    escaped, because :func:`skill_names` reads the list as globs. When the trees
    hold more skill files than one walk reads, the files found before that bound
    still count. A warning then says that an allowed skill past the bound stays
    denied.
    """
    pairs, complete = _allowed_default_tree_files(spec, work_dir)
    if not complete:
        logger.warning(
            "KAS skill scope: the default skill trees hold more than %d skill files; "
            "a skill the agent allows by name past them stays denied",
            _MAX_SKILL_FILES,
        )
    return [glob.escape(path) for _name, path in pairs]


def _allowed_default_tree_files(
    spec: dict[str, Any],
    work_dir: str | Path | None,
    *,
    skip: Collection[str] = (),
    replica: bool = True,
) -> tuple[list[tuple[str, str]], bool]:
    """The files of :func:`_allowed_default_tree_skills` as ``(name, path)`` pairs,
    and whether the walk read every file of the trees.

    The name is the one :func:`_skill_name` reads, which a plain allow rule of
    *spec* lists (:func:`_authored_skill_allows`). The pairs come in tree order.
    The trees are walked as :func:`_skill_files` walks them, with *skip*, so at
    most :data:`_MAX_SKILL_FILES` files count. With *replica* false, Kiro cloud's
    replica is not walked. Each path is unescaped.
    """
    allowed = _authored_skill_allows(spec)
    if not allowed:
        return [], True
    names, complete = _skill_files(_default_tree_globs(work_dir, replica=replica), skip=skip)
    pairs = [(name, path) for path, name in names.items() if name is not None and name in allowed]
    return pairs, complete


def _inherits_default_trees(
    agent: str, spec: dict[str, Any], globs: list[str], work_dir: str | Path | None
) -> bool:
    """Whether the scope IS the default trees, which KAS loads on its own.

    Asked on the trees, not on the glob list alone: with neither tree on disk an
    inheriting agent resolves to ``[]``, the same answer as an agent that may not
    inherit, and only the second is held to no skills.
    """
    from kiro_crew.agent_discovery import (
        WHOLE_CATALOG_TEMPLATES,
        can_inherit_skills,
        inherited_skill_globs,
        skill_resource_uris,
    )
    from kiro_crew.agent_sdk.drivers import acp as acp_driver

    if globs:
        return sorted(globs) == sorted(inherited_skill_globs(work_dir))
    return (
        agent not in WHOLE_CATALOG_TEMPLATES
        and not skill_resource_uris(spec)
        and can_inherit_skills(spec)
        and acp_driver.inherits_default_resources(work_dir)
    )


def skill_scope_rules(
    globs: list[str] | None,
    *,
    work_dir: str | Path | None = None,
    also_allowed: frozenset[str] = frozenset(),
    session_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """The ``permissions`` rules that hold a KAS session to the skills *globs* match.

    ``None`` (:func:`scope_globs`: a whole-catalog template, or a scope that is the
    default trees KAS already loads) adds nothing, unless the session's workspace
    holds skills trust has not admitted (:func:`_unadmitted_workspace_skills`): the
    scope is then the default trees as Crew admits them. An empty scope denies every
    skill. *also_allowed* are names in scope that *globs* do not show: the copies
    :func:`refused_skill_copies` made. *session_dir* is the ``cwd`` the session
    is created with, whose ``.kiro/skills`` KAS loads; *work_dir* when ``None``. A
    sub-agent on its parent's runtime may run in another checkout than the
    runtime's *work_dir*.
    """
    if globs is None:
        if not _unadmitted_workspace_skills(session_dir or work_dir):
            return []
        globs = _default_tree_globs(session_dir or work_dir)
    names = sorted(n for n in skill_names(globs) | also_allowed if _literal(n))
    if not names:
        return [{"capability": SKILL_CAPABILITY, "effect": "deny"}]
    if len(names) <= _MAX_PATTERNS_PER_RULE:
        return [{"capability": SKILL_CAPABILITY, "exclude": names, "effect": "deny"}]
    in_scope = set(names)
    workspace = _workspace_skill_names(session_dir or work_dir)
    # Only literal names become ``match`` entries: KAS reads them as globs, so a
    # name like ``*`` would deny the in-scope skills too. Such a skill stays offered.
    loaded = skill_names(_default_tree_globs(work_dir)) | workspace
    outside = sorted(n for n in loaded if n not in in_scope and _literal(n))
    logger.info(
        "KAS skill scope maps %d skills, over the %d an exclude list may hold; "
        "denying the %d default-tree skills outside it by name instead",
        len(names),
        _MAX_PATTERNS_PER_RULE,
        len(outside),
    )
    step = _MAX_PATTERNS_PER_RULE
    return [
        {"capability": SKILL_CAPABILITY, "match": outside[i : i + step], "effect": "deny"}
        for i in range(0, len(outside), step)
    ]


#: How many skill names one skill-scope record repeats before it summarises.
_SKILL_SCOPE_AUDIT_NAMES = 40


def _skill_scope_summary(rules: tuple[dict[str, Any], ...]) -> str:
    """What the skill-scope denies keep and take away, in a bounded line."""
    kept: list[str] = []
    denied: list[str] = []
    deny_all = False
    for rule in rules:
        if rule.get("exclude"):
            kept.extend(rule["exclude"])
        elif rule.get("match"):
            denied.extend(rule["match"])
        else:
            deny_all = True

    def _names(names: list[str]) -> str:
        shown = ", ".join(names[:_SKILL_SCOPE_AUDIT_NAMES])
        more = len(names) - _SKILL_SCOPE_AUDIT_NAMES
        return f"{shown}, and {more} more" if more > 0 else shown

    if kept:
        return f"every skill denied except {len(kept)}: {_names(kept)}"
    if denied:
        return f"{len(denied)} default-tree skills denied by name: {_names(denied)}"
    return "every skill denied" if deny_all else "no skill rule"


# --- Skills KAS refuses (P0-26) -------------------------------------------------------

#: The characters KAS's ``isValidSkillName`` allows in a name, besides ``-``.
_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")
_MAX_NAME_CHARS = 64
#: KAS's ``isValidSkillDescription`` bound, in UTF-16 units (JavaScript's length).
_MAX_DESCRIPTION_UNITS = 1024
#: kiro-cli's text for a skill with no description (``format_skill_hint``).
_NO_DESCRIPTION = "No description available"
#: The largest skill file Crew copies; KAS reads skill files whole.
# shortcut: a SKILL.md over 1 MiB gets no copy and stays dropped; raise if one is seen.
_MAX_COPY_BYTES = 1024 * 1024
#: Where the copies live, under the data home (``atomic_write`` makes it 0700).
COPY_DIR_NAME = "kas-skills"


class SkillCopy(NamedTuple):
    """A copy of a skill KAS would drop: the name KAS gives it and its ``skill://`` URI."""

    name: str
    uri: str


@functools.cache
def _kas_yaml_loader() -> type:
    """A YAML loader closer to js-yaml's: it refuses a duplicate key, and reads
    ``1e3`` as a number (YAML 1.2), as KAS does."""
    import yaml  # type: ignore[import-untyped]

    from kiro_crew.yaml_safe import NoAliasSafeLoader

    class _Loader(NoAliasSafeLoader):  # type: ignore[misc]
        def construct_mapping(self, node: Any, deep: bool = False) -> Any:
            seen: set[Any] = set()
            for key_node, _ in node.value:
                key = self.construct_object(key_node, deep=deep)
                if key in seen:
                    raise yaml.constructor.ConstructorError(
                        None, None, "duplicated mapping key", key_node.start_mark
                    )
                seen.add(key)
            return super().construct_mapping(node, deep=deep)

    # PyYAML asks a resolver's pattern only for ``.match(value)``.
    _Loader.add_implicit_resolver("tag:yaml.org,2002:float", _Yaml12Float(), list("-+0123456789."))
    return _Loader


def _digits(text: str, i: int) -> int:
    """The index after the ASCII digits that start at *i* in *text*."""
    while i < len(text) and "0" <= text[i] <= "9":
        i += 1
    return i


class _Yaml12Float:
    """YAML 1.2's plain float form, which PyYAML's 1.1 resolver misses (``1e3``):
    an optional sign, then ``.5``, ``5`` or ``5.`` / ``5.5``, then an optional
    exponent ``e`` / ``E``, optional sign, digits."""

    def match(self, value: str) -> bool:
        i = 1 if value[:1] in ("+", "-") else 0
        if value[i : i + 1] == ".":
            end = _digits(value, i + 1)
            if end == i + 1:
                return False
        else:
            end = _digits(value, i)
            if end == i:
                return False
            if value[end : end + 1] == ".":
                end = _digits(value, end + 1)
        if value[end : end + 1] in ("e", "E"):
            exp = end + 1 + (1 if value[end + 1 : end + 2] in ("+", "-") else 0)
            end = _digits(value, exp)
            if end == exp:
                return False
        return end == len(value)


def _only_comments(matter: str) -> bool:
    """KAS's ``isEmpty``: every line blank or a ``#`` comment with text after it."""
    for line in matter.split("\n"):
        stripped = line.lstrip()
        if stripped and not (stripped.startswith("#") and len(stripped) > 1):
            return False
    return True


def _load_one_yaml(matter: str) -> Any:
    """The one YAML document in *matter*; ``ValueError`` when it holds more."""
    loader = _kas_yaml_loader()(matter)
    try:
        data = loader.get_data() if loader.check_data() else None
        if loader.check_data():
            raise ValueError("expected a single document in the stream")
        return data
    finally:
        loader.dispose()


class _KasReading(NamedTuple):
    """:func:`_kas_reading`'s answer for one skill file's text."""

    front: dict[str, Any] | None
    body: str
    #: An opening fence with no closing one: KAS reads the whole file as front matter.
    unclosed: bool
    #: ``front`` is ``None`` from a step where Crew's reader is not KAS's: a language
    #: whose name Crew trims differently, a YAML or JSON error, or a field of
    #: another type. Such a ``None`` is no evidence that KAS refuses the skill.
    unproven: bool
    #: The front matter's ``name`` when the document read as a mapping whose ``name``
    #: is a string, kept even when another field fails the schema, ``None`` otherwise.
    name: str | None


def _kas_front_matter(text: str) -> tuple[dict[str, Any] | None, str]:
    """KAS's reading of *text*: ``(front matter, body)``, the front matter ``None``
    when KAS finds none or refuses it (:func:`_kas_reading`)."""
    reading = _kas_reading(text)
    return reading.front, reading.body


def _kas_reading(text: str) -> _KasReading:
    """KAS's reading of *text*, with what Crew cannot vouch for marked.

    Follows ``utils/front-matter`` (``extractFrontMatter`` and ``parseFrontMatter``
    with ``SkillFrontMatterSchema``): an opening ``---`` not followed by a fourth
    ``-``, an optional language, a closing ``\\n---``; one YAML (or JSON) document
    that is a non-empty mapping whose ``name``, ``description``, ``license`` and
    ``compatibility``, when set, are strings and whose ``metadata`` is a mapping.
    The body is the text after the closing fence, or the whole text with none.
    """
    import yaml  # type: ignore[import-untyped]

    text = text.removeprefix("\ufeff")
    if not text.startswith("---") or text[3:4] == "-":
        return _KasReading(None, text, False, False, None)
    rest = text[3:]
    newline = rest.find("\n")
    first = rest if newline == -1 else rest[:newline].removesuffix("\r")
    language = first.strip().lower()
    if language:
        rest = rest[len(first) :]
    close = rest.find("\n---")
    unclosed = close == -1
    matter = rest if unclosed else rest[:close]
    # No closing fence: KAS reads the whole text as front matter. The body is kept
    # whole for a copy, so a leading Markdown rule cannot erase the skill.
    body = text if unclosed else rest[close + 4 :].removeprefix("\r").removeprefix("\n")
    if _only_comments(matter):
        return _KasReading(None, body, unclosed, False, None)
    try:
        if language == "json":
            data = json.loads(matter)
        elif language in ("", "yaml", "yml"):
            # shortcut: PyYAML reads YAML 1.1 (``yes`` is a bool) where KAS's
            # reader uses the 1.2 core schema, and aliases are refused here; such a
            # skill gets a copy KAS did not need. Swap in a 1.2 reader if one is reported.
            data = _load_one_yaml(matter)
        else:
            # JavaScript's ``trim`` strips a U+FEFF that ``str.strip`` keeps.
            return _KasReading(None, body, unclosed, True, None)
    # PyYAML's constructors raise LookupError or AttributeError on a bad explicit
    # tag (``!!int ""``, ``!!bool maybe``, ``!!timestamp x``) and OverflowError on
    # an oversized base-60 float.
    except (
        ValueError,
        TypeError,
        LookupError,
        AttributeError,
        ArithmeticError,
        RecursionError,
        yaml.YAMLError,
    ):
        return _KasReading(None, body, unclosed, True, None)
    if not isinstance(data, dict) or not data:
        return _KasReading(None, body, unclosed, False, None)
    name = data["name"] if isinstance(data.get("name"), str) else None
    if any(
        k in data and not isinstance(data[k], str)
        for k in ("name", "description", "license", "compatibility")
    ) or ("metadata" in data and not isinstance(data["metadata"], dict)):
        return _KasReading(None, body, unclosed, True, name)
    return _KasReading(data, body, unclosed, False, name)


def _utf16_len(text: str) -> int:
    return sum(2 if ord(c) > 0xFFFF else 1 for c in text)


def _cut_utf16(text: str, units: int) -> str:
    used = 0
    for i, c in enumerate(text):
        used += 2 if ord(c) > 0xFFFF else 1
        if used > units:
            return text[:i]
    return text


def _kas_loads(front: dict[str, Any] | None, *, native: bool) -> bool:
    """Whether KAS loads a skill with *front* matter: as a ``skill://`` resource
    (``resource-resolver.readSkill``) or, *native*, from a default tree
    (``validateSkillMd``, which also checks the name and description)."""
    if front is None or not front.get("name") or not front.get("description"):
        return False
    if not native:
        return True
    name, description = front["name"], front["description"]
    return _valid_kas_name(name) and _utf16_len(description) <= _MAX_DESCRIPTION_UNITS


def _valid_kas_name(name: str) -> bool:
    """KAS's ``isValidSkillName``: 1-64 of ``a-z0-9-``, no edge or double hyphen."""
    return (
        0 < len(name) <= _MAX_NAME_CHARS
        and all(c in _NAME_CHARS or c == "-" for c in name)
        and not name.startswith("-")
        and not name.endswith("-")
        and "--" not in name
    )


def _kas_name(raw: str) -> str:
    """*raw* as a name KAS accepts, or ``""``: each run of other characters is one ``-``."""
    out: list[str] = []
    for c in raw.lower():
        if c in _NAME_CHARS:
            out.append(c)
        elif out and out[-1] != "-":
            out.append("-")
    return "".join(out).strip("-")[:_MAX_NAME_CHARS].rstrip("-")


def _yaml_quoted(text: str) -> str:
    """*text* as a YAML double-quoted string, which every YAML reader reads as a
    string (a bare ``1e3`` is a number to KAS). JSON's escapes are YAML's; the
    characters YAML may not hold raw are escaped too."""
    out: list[str] = []
    for c in json.dumps(text, ensure_ascii=False):
        code = ord(c)
        if code == 0x7F or (0x80 <= code <= 0x9F and code != 0x85) or code in (0xFFFE, 0xFFFF):
            out.append(f"\\u{code:04x}")
        else:
            out.append(c)
    return "".join(out)


def _restricted_by_author(spec: dict[str, Any], names: set[str]) -> bool:
    """Whether the spec's own ``permissions`` deny or ask for a skill under one of
    *names*. Such a rule does not match a copy's new name, so that skill gets no
    copy."""
    from kiro_crew.acp.kas_permissions import META_CAPABILITY_EXPANSION

    block = spec.get("permissions")
    rules = block.get("rules") if isinstance(block, dict) else None
    for rule in rules if isinstance(rules, list) else []:
        if not isinstance(rule, dict) or rule.get("effect") not in ("deny", "ask"):
            continue
        capability = rule.get("capability")
        if not isinstance(capability, str):
            continue
        if SKILL_CAPABILITY not in META_CAPABILITY_EXPANSION.get(capability, (capability,)):
            continue
        match = rule.get("match")
        # No ``match``, or an empty one, is every skill to KAS (``isUnconditionalMatch``).
        listed = [p for p in match if isinstance(p, str)] if isinstance(match, list) else []
        patterns = listed or ["*"]
        exclude = rule.get("exclude")
        excluded = [p for p in exclude if isinstance(p, str)] if isinstance(exclude, list) else []
        for name in names:
            if any(_rule_matches(name, p) for p in patterns) and not any(
                _cedar_like(name, p) for p in excluded
            ):
                return True
    return False


def _cedar_like(text: str, pattern: str) -> bool:
    """KAS's skill-name match (``policy/cedar-compiler.ts``, ``globToCedarLike``):
    Cedar ``like``, where ``*`` is any run of characters and every other
    character, ``?`` and ``[`` included, is itself."""
    parts = pattern.split("*")
    if len(parts) == 1:
        return text == pattern
    head, *middle, tail = parts
    if len(text) < len(head) + len(tail) or not text.startswith(head) or not text.endswith(tail):
        return False
    at, end = len(head), len(text) - len(tail)
    for part in middle:
        found = text.find(part, at, end)
        if found == -1:
            return False
        at = found + len(part)
    return True


def _rule_matches(text: str, pattern: str) -> bool:
    """A ``match`` entry as KAS compiles it: ``like``, and for a pattern ending in
    `` *`` also the bare prefix (``matchConditionsForPattern``)."""
    bare = pattern[:-2] if pattern.endswith(" *") else ""
    return _cedar_like(text, pattern) or (bool(bare) and "*" not in bare and text == bare)


def _kiro_cli_names(text: str) -> set[str]:
    """The ``name`` kiro-cli reads from *text*, whatever KAS makes of it.

    ``format_skill_hint``: front matter opens with a ``---`` line and closes at
    the next line that trims to ``---``; the last line starting ``name:`` wins,
    trimmed. The unquoted form is added too, so a rule on either reaches it.
    """
    text = text.removeprefix("\ufeff")
    if not (text.startswith("---\n") or text.startswith("---\r\n")):
        return set()
    lines = text.splitlines()
    closing = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), None)
    if closing is None:
        return set()
    names = [line[len("name:") :].strip() for line in lines[1:closing] if line.startswith("name:")]
    if not names or not names[-1]:
        return set()
    name = names[-1]
    quoted = len(name) > 1 and name[0] == name[-1] and name[0] in "\"'"
    return {name, name[1:-1].strip() if quoted else name}


def _free_name(base: str, taken: set[str]) -> str:
    """*base*, or *base* with the first ``-N`` suffix no skill in *taken* uses."""
    name, n = base, 1
    while name in taken:
        n += 1
        suffix = f"-{n}"
        name = base[: _MAX_NAME_CHARS - len(suffix)].rstrip("-") + suffix
    return name


def _copy_text(path: Path, front: dict[str, Any] | None, body: str, name: str) -> str:
    """The copy of the skill at *path*: valid front matter, a note, the original body."""
    description = (front or {}).get("description") or ""
    if not description:
        first = next((ln.strip().lstrip("#").strip() for ln in body.splitlines() if ln.strip()), "")
        description = first or _NO_DESCRIPTION
    description = _cut_utf16(description, _MAX_DESCRIPTION_UNITS).strip() or _NO_DESCRIPTION
    head = f"name: {_yaml_quoted(name)}\ndescription: {_yaml_quoted(description)}\n"
    note = (
        f"_Kiro Crew copied this skill from `{path}` so KAS can load it. "
        f"Relative paths in it are relative to `{path.parent}`._"
    )
    return f"---\n{head}---\n{note}\n\n{body}"


def _resource_globs(spec: dict[str, Any], spec_path: Path, work_dir: Any) -> list[str]:
    """The paths of *spec*'s ``skill://`` entries, which KAS reads as resources."""
    from kiro_crew.agent_discovery import expand_skill_uri, skill_resource_uris

    return [
        g
        for uri in skill_resource_uris(spec)
        if (g := expand_skill_uri(uri, spec_path, project_dir=work_dir))
    ]


def _matched_files(globs: list[str]) -> list[Path]:
    """The files *globs* match, at most :data:`_MAX_SKILL_FILES` of them. The files
    past that bound are counted and named in one warning. Each pattern is walked by
    :func:`_matches`, so on Windows a link is checked before anything is listed or
    stat-ed through it. A walk that stops at its folder bound (:class:`_WalkTooWide`)
    keeps the files it found before the bound, and a warning names the pattern."""
    files: list[Path] = []
    seen: set[Path] = set()
    left_out = 0
    for pattern in globs:
        for match, probe in sorted(_within_bound(_matches(pattern), pattern, [])):
            path = Path(match)
            if path in seen or not os.path.isfile(probe):
                continue
            seen.add(path)
            if len(files) < _MAX_SKILL_FILES:
                files.append(path)
            else:
                left_out += 1
    if left_out:
        logger.warning(
            "KAS skill copies: %d skill files matched past the %d read; they get no copy",
            left_out,
            _MAX_SKILL_FILES,
        )
    return files


def _kept_files(globs: list[str]) -> list[Path]:
    """:func:`_matched_files`, matched once per session start (``build_reuse``)."""
    from kiro_crew.build_reuse import reuse

    return list(
        reuse(
            ("skill-files", tuple(globs)),
            lambda: tuple(_matched_files(globs)),
            weight=lambda files: sum(map(len, globs)) + sum(len(str(f)) for f in files),
        )
    )


def _kept_skill_read(
    path: Path,
) -> tuple[int, str, dict[str, Any] | None, str, os.stat_result, int] | None:
    """*path*'s size, text, KAS reading (:func:`_kas_front_matter`), and its stat and
    the clock (``time.time_ns``) just before that read, read once per session start
    (``build_reuse``); ``None`` when the stat fails or the screened read refuses it.

    A copy's text reaches the model, as a file:// prompt does, so the file actually
    opened must pass the prompt fence too.
    """
    from kiro_crew.build_reuse import reuse
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive
    from kiro_crew.hooks import safe_read_prefix

    def read() -> tuple[int, str, dict[str, Any] | None, str, os.stat_result, int] | None:
        # Stat first: a file changed between the two is kept under its older
        # identity, so the next start's stat differs and reads it again.
        seen = time.time_ns()
        try:
            st = path.stat()
        except OSError:
            return None
        raw = safe_read_prefix(
            _share_as_drive(str(path)), _MAX_COPY_BYTES + 1, refuse=_unsafe_to_copy
        )
        if raw is None:
            return None
        text = raw.decode("utf-8", errors="replace")
        front, body = _kas_front_matter(text)
        return len(raw), text, front, body, st, seen

    # The body and the front matter are both read out of the text (no YAML alias
    # is accepted), so three times the text bounds all three.
    return reuse(
        ("skill-read", str(path)),
        read,
        weight=lambda kept: len(str(path)) + (3 * len(kept[1]) if kept else 0),
    )


def _is_under(path: str, root: str) -> bool:
    """Whether real path *path* is *root* or inside it."""
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # another drive, on Windows
        return False


def _unsafe_to_copy(opened: str) -> bool:
    """Whether the kernel path of an opened skill file is one a prompt may not carry."""
    from kiro_crew.acp.kas_prompt_paths import is_unsafe_prompt_path

    return is_unsafe_prompt_path(Path(opened))


#: What :func:`_skill_facts` learned of each skill file, kept across session starts
#: under the identity the file had just before it was read (:func:`_identity`), so a
#: new chat does not screen and parse an unchanged tree again.
_SKILL_FACTS: dict[str, tuple[tuple[int, ...], tuple[int, str, bool, bool]]] = {}
# shortcut: cleared whole when full; the next start reads every file again, never a wrong answer.
_SKILL_FACTS_MAX = 4 * _MAX_SKILL_FILES
#: A file changed this recently is not kept: a kernel with coarse timestamps can give
#: a second same-size write within one tick the same identity.
_SETTLED_NS = 2_000_000_000


def _identity(st: os.stat_result) -> tuple[int, ...]:
    """A file's device, inode, size, modification and change times."""
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _skill_facts(path: Path) -> tuple[int, str, bool, bool] | None:
    """*path*'s size, its name, and whether KAS loads it from a default tree and as a
    ``skill://`` resource, from :func:`_kept_skill_read`; ``None`` when the screened
    read refuses it.

    Kept across session starts while the file keeps the identity it had when it
    was read. No text is kept and a refusal is not kept: a copy is always made from
    a fresh screened read.
    """
    try:
        current = _identity(path.stat())
    except OSError:
        return None
    kept = _SKILL_FACTS.get(str(path))
    if kept is not None and kept[0] == current:
        return kept[1]
    read = _kept_skill_read(path)
    if read is None:
        _SKILL_FACTS.pop(str(path), None)
        return None
    size, _text, front, _body, st, seen = read
    native, resource = _kas_loads(front, native=True), _kas_loads(front, native=False)
    # Only a name KAS accepts can clash with a copy's (``_free_name``), so no other is kept.
    name = str((front or {})["name"]) if resource else ""
    facts = (size, name if _valid_kas_name(name) else "", native, resource)
    if seen - max(st.st_mtime_ns, st.st_ctime_ns) >= _SETTLED_NS:
        if len(_SKILL_FACTS) >= _SKILL_FACTS_MAX:
            _SKILL_FACTS.clear()
        _SKILL_FACTS[str(path)] = (_identity(st), facts)
    return facts


def refused_skill_copies(
    agent: str,
    spec: dict[str, Any],
    globs: list[str] | None,
    *,
    agents_dir: Path,
    work_dir: str | Path | None,
) -> list[SkillCopy]:
    """Copies of the in-scope skills KAS would drop, written for it to load.

    In scope is what *globs* (:func:`scope_globs`) match, or every default-tree
    skill when *globs* is ``None``. A skill is dropped when no way KAS reaches it
    loads it: the default trees (strict check) and the spec's ``skill://`` entries,
    forwarded as they are (front matter, name and description only). The copy gets
    a name KAS accepts, unused by any skill KAS loads, and a description: the
    original's, else the first line of the body, else kiro-cli's
    "No description available", cut to 1024. Each copy is rewritten at every
    session start from a fresh screened read, so it follows the original; what
    the other files told the last start is reused while they are unchanged
    (:func:`_skill_facts`). A skill that cannot be read or written gets no copy
    and stays dropped, as before.
    """
    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.build_reuse import reuse
    from kiro_crew.config import paths
    from kiro_crew.kiro_cloud_skills import replica_dir

    native = set(_kept_files(_default_tree_globs(work_dir)))
    resource = set(_kept_files(_resource_globs(spec, agents_dir / f"{agent}.json", work_dir)))
    in_scope = sorted(native) if globs is None else _kept_files(globs)
    # Kiro cloud's skills are KAS's own to load: a copy would put the replica's
    # text and path in front of the agent, so one KAS refuses stays refused. Told by
    # where the file is, not by a second read of the replica that a sync could race.
    replica = os.path.realpath(replica_dir())
    taken: set[str] = set()
    refused: list[Path] = []
    for path in sorted(native | resource | set(in_scope)):
        facts = _skill_facts(path)
        if facts is None:
            continue
        size, name, loads_native, loads_resource = facts
        if (path in native and loads_native) or (path in resource and loads_resource):
            taken.add(name)
        elif (
            path in in_scope
            and not _is_under(os.path.realpath(path), replica)
            and size <= _MAX_COPY_BYTES
        ):
            refused.append(path)
    copies: list[SkillCopy] = []
    root = paths.data_home() / COPY_DIR_NAME
    for path in refused:
        read = _kept_skill_read(path)
        if read is None or read[0] > _MAX_COPY_BYTES:
            continue
        _size, text, front, body, _st, _seen = read
        # Every name a rule may have been written against: kiro-cli's (read
        # whether or not KAS accepts the front matter), the folder, the path.
        authored = {str(path), path.parent.name if path.name == "SKILL.md" else path.stem}
        authored |= _kiro_cli_names(text)
        if isinstance((front or {}).get("name"), str):
            authored.add(front["name"].strip())  # type: ignore[index]
        if _restricted_by_author(spec, authored):
            logger.info(
                "KAS skill %r is denied or asked under its own name; no copy", os.fspath(path)
            )
            continue
        base = (
            _kas_name(str((front or {}).get("name") or ""))
            or _kas_name(path.parent.name if path.name == "SKILL.md" else path.stem)
            or "skill"
        )
        name = _free_name(base, taken)
        # Keyed by the name too: another session may give the same skill another
        # name, and must not rewrite this session's copy.
        key = f"{path.resolve()}\0{name}"
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
        target = root / digest / "SKILL.md"
        try:
            # ``restrict_to_owner`` refuses a link planted in the parent chain, so
            # the gateway never writes where a sandboxed agent pointed it. Two
            # targets of one start that copy one skill under one name write it once.
            copy_text = _copy_text(path, front, body, name)
            written = hashlib.sha256(copy_text.encode("utf-8")).hexdigest()
            reuse(
                ("skill-copy", str(target), written),
                functools.partial(
                    atomic_write, target, copy_text, newline="", restrict_to_owner=True
                ),
                weight=lambda _: len(str(target)) + len(written),
            )
        except OSError:
            logger.warning(
                "KAS skill copy of %r could not be written", os.fspath(path), exc_info=True
            )
            continue
        taken.add(name)
        copies.append(SkillCopy(name, f"skill://{target}"))
    if copies:
        logger.info(
            "KAS would drop %d skill(s) kiro-cli loads; loading fixed copies: %s",
            len(copies),
            ", ".join(c.name for c in copies),
        )
    return copies
