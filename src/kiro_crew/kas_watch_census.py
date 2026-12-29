"""Count the entries the agent engine's config watcher keeps a descriptor for.

KAS watches a fixed set of ``.kiro`` subdirectories, under the kiro home and under
each workspace, so it notices an edited prompt, skill or setting without a new
session. Its watcher descends with no depth limit and skips no ``node_modules``,
and on macOS it holds one open descriptor per watched file or directory
(``fs.watch`` is kqueue there). A node process holding more than ``OPEN_MAX``
(10,240) descriptors cannot start a child: the pipes made for its stdio get
numbers past the limit and ``spawn`` fails with ``EBADF``. So one build tree
dropped under ``~/.kiro/prompts`` stops every MCP server and the shell, and a
restart only starts the same watch again.

This module only counts. The files belong to the person, so nothing here moves
or deletes them; callers name the directory and the person moves it.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from kiro_crew.agents_janitor import _classify_junk_name

# The ``.kiro`` subdirectories KAS's config watcher arms, read from the bundled
# engine (``ConfigFileWatcher`` users: prompts, skills and steering, workflows,
# hooks, installed powers, agents, settings).
KAS_WATCHED_DIRS: tuple[str, ...] = (
    "agents",
    "hooks",
    "powers",
    "prompts",
    "settings",
    "skills",
    "steering",
    "workflows",
)

# Entries in one watched tree above which it is reported. A healthy home holds a
# few hundred to about a thousand per tree; half of ``OPEN_MAX`` leaves room for
# the descriptors the engine needs for everything else.
WATCH_ENTRY_WARN = 5_000

# A tree stops being walked past this many entries, so a huge tree costs a
# bounded scan; the count is then a floor (``truncated``).
_COUNT_CAP = 50_000

# The directory names a descent stops at: below one of these the person moves the
# whole directory, not one package inside it.
_STOP_NAMES = frozenset({"node_modules", ".git", ".venv", "venv", "dist", "build"})


@dataclass(frozen=True)
class WatchedTree:
    """One watched directory and how many entries the watcher would hold."""

    path: Path
    entries: int
    truncated: bool
    # The first directory the bounded walk could not inspect. Keeping one path
    # bounds retained error state while still preventing a false all-clear.
    unreadable: Path | None
    # The directory under *path* that holds most of its entries, or *path* itself
    # when no single subdirectory holds over half of the root's entries.
    heaviest: Path


def _walk_counts(
    root: Path, cap: int, *, exclude_janitor_own_copies: bool
) -> tuple[dict[Path, int], bool, Path | None]:
    """Return direct counts, whether *cap* stopped the walk, and one unreadable path.

    ``scandir`` is consumed incrementally so even one flat directory cannot make
    the census retain or schedule more than *cap* entries. Symlinks are counted
    as entries and not followed. Regular numbered copies of Crew-owned agent
    specs are excluded only when *root* is the directory the boot janitor sweeps.
    They still consume scan budget: if enough copies precede another subtree,
    the result is explicitly truncated rather than claiming it is light.
    """
    direct: dict[Path, int] = {}
    pending = [root]
    scanned = 0
    unreadable: Path | None = None
    while pending:
        directory = pending.pop()
        direct.setdefault(directory, 0)
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if scanned >= cap:
                        return direct, True, unreadable
                    scanned += 1
                    if (
                        exclude_janitor_own_copies
                        and directory == root
                        and _classify_junk_name(entry.name) == "own_copy"
                    ):
                        try:
                            if entry.is_file(follow_symlinks=False):
                                continue
                        except OSError:
                            if unreadable is None:
                                unreadable = Path(entry.path)
                    direct[directory] += 1
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                    except OSError:
                        if unreadable is None:
                            unreadable = Path(entry.path)
        except OSError:
            if unreadable is None:
                unreadable = directory
    return direct, False, unreadable


def _subtree_totals(direct: dict[Path, int]) -> dict[Path, int]:
    """Fold the per-directory counts into per-subtree totals."""
    totals = dict(direct)
    for path in sorted(direct, key=lambda p: len(p.parts), reverse=True):
        parent = path.parent
        if parent != path and parent in totals:
            totals[parent] += totals[path]
    return totals


def _heaviest(root: Path, totals: dict[Path, int]) -> Path:
    """Deepest child directory that still holds over half the root's entries."""
    children: dict[Path, list[Path]] = {}
    for path in totals:
        if path != root:
            children.setdefault(path.parent, []).append(path)
    root_total = totals.get(root, 0)
    here = root
    while here == root or here.name not in _STOP_NAMES:
        kids = children.get(here)
        if not kids:
            break
        best = max(kids, key=lambda p: totals[p])
        if totals[best] * 2 <= root_total:
            break
        here = best
    return here


def census_tree(
    path: Path,
    *,
    cap: int = _COUNT_CAP,
    janitor_agents_dir: Path | None = None,
) -> WatchedTree | None:
    """Count *path*'s entries, or ``None`` when it is not a real directory.

    *janitor_agents_dir* is the exact agents directory swept before KAS starts.
    Only regular own-copy files directly in that directory are omitted.
    """
    try:
        if path.is_symlink() or not path.is_dir():
            return None
    except OSError:
        return None
    exclude_janitor_own_copies = False
    if janitor_agents_dir is not None:
        try:
            exclude_janitor_own_copies = path.resolve() == janitor_agents_dir.resolve()
        except (OSError, RuntimeError):
            exclude_janitor_own_copies = path == janitor_agents_dir
    direct, truncated, unreadable = _walk_counts(
        path,
        cap,
        exclude_janitor_own_copies=exclude_janitor_own_copies,
    )
    totals = _subtree_totals(direct)
    entries = totals.get(path, 0)
    # A capped or unreadable count is only a lower bound, so it cannot prove
    # that any child contains a majority of the complete root.
    heaviest = path if truncated or unreadable is not None else _heaviest(path, totals)
    return WatchedTree(
        path=path,
        entries=entries,
        truncated=truncated,
        unreadable=unreadable,
        heaviest=heaviest,
    )


def watched_trees(
    kiro_dirs: Iterable[Path],
    *,
    cap: int = _COUNT_CAP,
    janitor_agents_dir: Path | None = None,
) -> list[WatchedTree]:
    """Census every KAS-watched subdirectory of each ``.kiro`` directory given."""
    out: list[WatchedTree] = []
    seen: set[Path] = set()
    for kiro_dir in kiro_dirs:
        for name in KAS_WATCHED_DIRS:
            path = kiro_dir / name
            if path in seen:
                continue
            seen.add(path)
            tree = census_tree(path, cap=cap, janitor_agents_dir=janitor_agents_dir)
            if tree is not None:
                out.append(tree)
    return out


def heavy_trees(
    kiro_dirs: Iterable[Path],
    *,
    warn: int | None = None,
    cap: int = _COUNT_CAP,
    janitor_agents_dir: Path | None = None,
) -> list[WatchedTree]:
    """Return the watched trees holding at least *warn* entries, largest first.

    *warn* defaults to :data:`WATCH_ENTRY_WARN`, read at call time.
    """
    bar = WATCH_ENTRY_WARN if warn is None else warn
    heavy = [
        tree
        for tree in watched_trees(
            kiro_dirs,
            cap=cap,
            janitor_agents_dir=janitor_agents_dir,
        )
        if tree.entries >= bar
    ]
    return sorted(heavy, key=lambda tree: tree.entries, reverse=True)


def describe(tree: WatchedTree, path_text: Callable[[Path], str] = str) -> str:
    """One line naming *tree*, its count and where most of it sits.

    *path_text* renders each path; a terminal caller passes a ``repr`` so a crafted
    directory name cannot carry a control sequence to the operator's terminal.
    """
    count = f"{tree.entries}{'+' if tree.truncated else ''}"
    line = f"{path_text(tree.path)} holds {count} files the agent engine watches"
    if not tree.truncated and tree.unreadable is None and tree.heaviest != tree.path:
        line += f", most of them under {path_text(tree.heaviest)}"
    return line
