"""The managed-source screen: member essentials never read managed memory or member state.

A source under a ``memory*``, ``lessons*`` or ``.lessons*`` entry at the top of a
workspace that is not admin state itself is refused, unless that entry is a named
consolidation run directory. So is any other source under an admin root (the data
home, ``~/.kiro/crew``, ``~/.kirocrew``), unless such a workspace holds it.
:mod:`kiro_crew.member_essential_context` screens every path it reads with
:func:`_refuse_managed_source`. A member build reuses one fully admitted root table;
a table with a lexical fallback stays in one document read. Both use
:func:`_managed_roots_scope`.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
from collections.abc import Iterator
from pathlib import Path

from kiro_crew.config import KiroCrewConfig, config_dir, load_memo
from kiro_crew.config.loader import workspace_dir_for
from kiro_crew.hooks import validate_file_path
from kiro_crew.member_essential_limits import _ManagedEssentialSourceError
from kiro_crew.session_work_dir import DERIVED_NAME_RE

#: Top-level workspace names the product itself writes as managed state. An entry
#: the prefix prune catches under one of these names is the store working as
#: intended; any other name is a prefix collision with ordinary project content.
_MANAGED_EXACT_NAMES = frozenset({"memory", "lessons", ".lessons"})
#: Managed files whose name may carry a suffix (SQLite ``-wal``/``-shm`` sidecars).
_MANAGED_NAME_STEMS = ("memory.db", "memory_index.db", "lessons.jsonl")


def _is_prefix_collision(name: str) -> bool:
    """Whether a pruned top-level *name* is ordinary content, not managed state."""
    folded = name.casefold()
    return folded not in _MANAGED_EXACT_NAMES and not folded.startswith(_MANAGED_NAME_STEMS)


def _is_consolidation_run_dir(name: str) -> bool:
    """Whether a top-level workspace *name* is the directory one memory pass runs in.

    A member's consolidation call is keyed ``memory-consolidation:<store>:<call id>``
    and runs in that key's directory under the workspace root, so its project IS this
    name and starts with ``memory``. It is not the store: the store's own entries are
    ``memory``, ``memory.db*``, ``memory_index.db*`` and the lessons files, none of which
    has this shape. The name is judged by the exact pattern ``session_work_dir`` mints
    (lowercase store, 32 hex call id, nothing after it), so a near miss stays managed.
    """
    return name.startswith("memory-consolidation_") and DERIVED_NAME_RE.match(name) is not None


_RootTable = tuple[list[Path], list[Path], dict[Path, Path]]
#: Each active scope carries an optional build table holder, an optional document
#: table holder, and the lexical fallbacks collected only while a table is read.
#: Each holder is empty until its first check and then contains one table plus its
#: :func:`_admitted_workspaces`.
_managed_roots: contextvars.ContextVar[
    tuple[
        list[tuple[_RootTable, list[Path]]] | None,
        list[tuple[_RootTable, list[Path]]] | None,
        list[Path] | None,
    ]
    | None
] = contextvars.ContextVar("kirocrew_member_managed_roots", default=None)


def _managed_root_table(*, refuse_unverifiable: bool = False) -> _RootTable:
    """The admin roots, the workspace roots, and their compared spellings, read now.

    With *refuse_unverifiable*, a root the path screen cannot admit raises
    :class:`_ManagedEssentialSourceError` instead of keeping its lexical spelling.
    """
    cfg = load_memo.memoized("context.config", KiroCrewConfig.load, lambda c: c)
    roots = [config_dir(), Path.home() / ".kiro/crew", Path.home() / ".kirocrew"]
    workspaces = [config_dir() / "workspace"]
    workspaces.extend(workspace_dir_for(name) for name in cfg.workspaces)
    resolved_roots = {
        root: (
            _comparable_root(root, refuse_unverifiable=True)
            if refuse_unverifiable
            else _comparable_root(root)
        )
        for root in dict.fromkeys([*roots, *workspaces])
    }
    return roots, workspaces, resolved_roots


@contextlib.contextmanager
def _managed_roots_scope(*, lazy: bool = False) -> Iterator[None]:
    """Read the root table once for one document read; nested scopes reuse it.

    One member turn checks ~37 paths, and each fresh table costs a config load per
    workspace plus a guarded resolve per root (~16 ms). The table lives only for
    this scope: the next turn reads configuration and link targets again.

    *lazy* is for a whole member build (``member_gates._build_v2_essentials``): the
    table is read when a check first needs it, so a build that returns before any
    check reads none. The build keeps a table for its later document reads only when
    the path screen admitted every root of it; a table that kept a root's lexical
    spelling serves one document read, and the next one reads the roots again.
    """
    scoped = _managed_roots.get()
    if lazy:
        if scoped is not None:
            yield
            return
        token = _managed_roots.set(([], None, None))
        try:
            yield
        finally:
            _managed_roots.reset(token)
        return
    if scoped is not None and scoped[1] is not None:
        yield
        return
    build = None if scoped is None else scoped[0]
    token = _managed_roots.set((build, [], None))
    try:
        _scoped_roots()
        yield
    finally:
        _managed_roots.reset(token)


def _scoped_roots() -> tuple[_RootTable, list[Path]]:
    """The current build or document root table, read on its first ask.

    Outside a scope a fresh table is read for this one ask. A fully admitted table
    is kept by an open build; a table with a lexical fallback is kept only by an
    open document scope.
    """
    scoped = _managed_roots.get()
    if scoped is None:
        build = document = None
    else:
        build, document, _fallbacks = scoped
        if build:
            return build[0]
        if document:
            return document[0]
    fallbacks: list[Path] = []
    token = _managed_roots.set((build, document, fallbacks))
    try:
        table = _managed_root_table()
    finally:
        _managed_roots.reset(token)
    read = (table, _admitted_workspaces(table))
    if document is not None:
        document.append(read)
    if build is not None and not fallbacks:
        build.append(read)
    return read


def _refuse_managed_source(path: Path, *, discovery: bool = False) -> None:
    """Resources cannot reopen Global V1 or a peer's managed member state.

    The ROOTS are compared in their realpath spelling; the CANDIDATE is only
    ``abspath``-normalized. The asymmetry is deliberate on both sides.

    Roots must resolve because ``abspath`` follows no link: a candidate that
    arrived resolved -- as an expanded glob match does -- matches no root whose
    spelling still carries a symlink, which skips this isolation entirely on a
    host whose home is reached through one. A workspace root is configuration,
    but configuration a dashboard caller can write (an absolute ``dir``), so it
    is resolved through the same ``validate_file_path`` screen as everything
    else here (:func:`_comparable_root`): a UNC-shaped root is compared
    lexically instead of being resolved, because ``realpath`` on it would be
    the outbound SMB probe.

    The candidate must NOT resolve, because it can be an unvalidated caller path
    and ``realpath`` on one is itself an outbound probe for a UNC target on
    Windows -- the same reason ``validate_file_path`` screens UNC shapes BEFORE
    resolving anything. Callers that hold a validated path pass it already
    resolved, so those comparisons are exact; ``_read`` additionally re-checks the
    validated path, so the pre-validation call never has to be the deciding one.

    *discovery* is set only where a wildcard walk decides whether to descend into an
    entry it found. There a consolidation run directory is still pruned like any other
    ``memory*`` name: leftovers from finished calls hold no guide, and descending
    into them would spend the walk's entry cap on residue. Everywhere else the path
    was named, so it is the exact run-directory name that is allowed, not the prefix.
    """
    table, admitted = _scoped_roots()
    _refuse_managed_candidate(path, table, admitted, discovery=discovery)


def _admitted_workspaces(table: _RootTable) -> list[Path]:
    """The resolved workspace roots of *table* that a candidate is compared against.

    A workspace that is an admin root, holds one, or sits under one at a managed
    top-level entry is admin state itself, so it is left out and the admin-root check
    judges a candidate inside it. That overlap reads the table alone, never a candidate,
    so it is judged once per table instead of once per screened path. The list keeps
    the table's ``workspaces`` order and any repeat, so a candidate meets the same
    workspace first that it always did.
    """
    roots, workspaces, resolved_roots = table
    admitted = []
    for workspace in workspaces:
        workspace = resolved_roots[workspace]
        admin_overlap = False
        for admin in roots:
            admin = resolved_roots[admin]
            if admin.is_relative_to(workspace):
                admin_overlap = True
            elif workspace.is_relative_to(admin):
                top = workspace.relative_to(admin).parts[0].casefold()
                if top in {
                    "members",
                    "member-rules",
                    "member-records",
                    "backups",
                    "trust",
                } or top.startswith(("memory", "lessons")):
                    admin_overlap = True
        if not admin_overlap:
            admitted.append(workspace)
    return admitted


def _refuse_managed_candidate(
    path: Path, table: _RootTable, admitted: list[Path], *, discovery: bool = False
) -> None:
    """:func:`_refuse_managed_source` against one already-read root *table*.

    *admitted* is :func:`_admitted_workspaces` of that same *table*.
    """
    roots, _workspaces, resolved_roots = table
    candidate = Path(os.path.abspath(path))
    in_workspace = False
    for workspace in admitted:
        if candidate.is_relative_to(workspace):
            parts = candidate.relative_to(workspace).parts
            if (
                parts
                and parts[0].casefold().startswith(("memory", "lessons", ".lessons"))
                and (discovery or not _is_consolidation_run_dir(parts[0]))
            ):
                raise _ManagedEssentialSourceError(
                    f"Essential source {path}: managed memory/member state cannot be a project resource",
                    workspace_entry=parts[0],
                )
            in_workspace = True
    if not in_workspace and any(candidate.is_relative_to(resolved_roots[root]) for root in roots):
        raise _ManagedEssentialSourceError(
            f"Essential source {path}: managed memory/member state cannot be a project resource"
        )


def _share_as_drive(raw: str) -> str:
    """:func:`kiro_crew.dashboard.chat_folders_paths._share_as_drive`, imported when first used."""
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive

    return _share_as_drive(raw)


def _readable_project(project: str | None) -> str | None:
    """*project*, or ``None`` for a WSL distro folder the readers here may not open.

    The project gate admits that folder and the file gate refuses it
    (``chat_folders_paths._wsl_share_without_drive``), so the essentials are built as for a
    member with no project and open nothing under the folder. Other code, such as the
    harness itself, may still read there. Every other project is returned as given, and
    ``_admitted_project_root`` still refuses an unsafe one.
    """
    from kiro_crew.dashboard.chat_folders_paths import _wsl_share_without_drive

    return None if project and _wsl_share_without_drive(project) else project


def _comparable_root(root: Path, *, refuse_unverifiable: bool = False) -> Path:
    """The spelling a root is compared against in :func:`_refuse_managed_source`.

    Resolved through ``validate_file_path`` when that screen admits the root, so
    a symlinked spelling matches resolved candidates. A root the screen refuses
    (a UNC share not on the trusted list, a sensitive path) is never handed to
    ``realpath`` -- on Windows that resolution is itself the network probe --
    and keeps the lexical ``abspath`` comparison this check always had, unless
    *refuse_unverifiable* asks for :class:`_ManagedEssentialSourceError` instead.
    """
    admitted = _admitted_root(root)
    if admitted is None:
        if refuse_unverifiable:
            raise _ManagedEssentialSourceError(
                f"Essential source {root}: managed root cannot be verified"
            )
        scoped = _managed_roots.get()
        if scoped is not None and scoped[2] is not None:
            scoped[2].append(root)
        return Path(os.path.abspath(root))
    return admitted


def _admitted_root(root: Path) -> Path | None:
    """Normalize a declared root to the spelling admitted paths are compared against.

    ``validate_file_path`` returns a fully RESOLVED path, so a root that still carries a symlink in
    its own spelling matches no document at all: on a host whose ``$HOME`` is ``/home/<user>``
    linking to ``/local/home/<user>``, ``Path.home()`` IS the link, every admitted path resolves
    past it, and the containment check below is false for every source. The ``project`` root is
    already stored resolved by ``documents_for_member``; this gives a root taken from
    ``Path.home()`` the same treatment instead of leaving the caller to remember it.

    Containment stays exact -- a document's real path must still sit inside the real root -- and
    this says nothing about paths BELOW the root, which the walk still refuses when they are, or sit
    under, a link. Only the declared root's own spelling is normalized, and that root comes from
    configuration rather than from scanned content.
    """
    admitted = validate_file_path(_share_as_drive(str(root)))
    return None if admitted is None else Path(admitted)
