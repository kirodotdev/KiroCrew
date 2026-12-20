"""Map logical archive names to the live install without archiving the generation itself."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path

from kiro_crew import platform_compat, sandbox_launch_mark
from kiro_crew.memory_stores import MEMORY_DB_FILE, MEMORY_STORES_DIR_NAME, named_store_product_file
from kiro_crew.owner_only_files import SQLITE_SIDECAR_SUFFIXES

_GENERATION_PARENT = "memory-generation"
MEMORY_DOCUMENTS = "workspace/memory"
_WORKSPACE_MEMORY_SHADOWS = frozenset(
    {
        "memory",
        "lessons.jsonl",
        "memory_index.db",
        *("memory_index.db" + suffix for suffix in SQLITE_SIDECAR_SUFFIXES),
    }
)


class ArchiveLayoutError(ValueError):
    """The operation cannot read or write the authoritative archive paths."""


def _active_memory(home: Path) -> Path:
    from kiro_crew.memory_generation import memory_home

    try:
        return memory_home(home)
    except (ValueError, RuntimeError, OSError) as exc:
        raise ArchiveLayoutError("Cannot determine the active memory generation.") from exc


def require_visible_backup_home(home: Path | None = None) -> None:
    """An empty sandbox mask cannot tell an unpublished home from a restored one."""
    if not sandbox_launch_mark.launched_in_sandbox():
        return
    if home is None:
        from kiro_crew.config.paths import peek_data_home

        home = peek_data_home()
    try:
        (home / _GENERATION_PARENT).lstat()
    except FileNotFoundError:
        return  # Older sandbox installations without the permanent parent.
    except OSError:
        pass  # A denied view is no more authoritative than an empty mask.
    raise ArchiveLayoutError("The sandbox hides the memory generation; run outside it.")


def is_memory_shadow(name: str) -> bool:
    """Refuse an ambiguous spelling rather than produce colliding portable names."""
    if name in _WORKSPACE_MEMORY_SHADOWS:
        return True
    if name.split(":", 1)[0].rstrip(". ").casefold() in _WORKSPACE_MEMORY_SHADOWS:
        raise ArchiveLayoutError("An ambiguous workspace memory name prevents a portable backup.")
    return False


class ArchiveLayout:
    def __init__(self, home: Path, *, backs_up_memory: bool = False) -> None:
        self._backs_up_memory = backs_up_memory
        self.home = home
        require_visible_backup_home(home)
        self.memory = _active_memory(home)
        if self.split:
            parent = home / _GENERATION_PARENT
            if (
                self.memory != parent / "active"
                or platform_compat.is_link_or_junction(parent)
                or platform_compat.is_link_or_junction(self.memory)
            ):
                raise ArchiveLayoutError("The active memory generation is redirected.")

        self._check_global_lessons()

    def _check_global_lessons(self) -> None:
        # Neither tar restore nor ZIP import installs a root lessons.jsonl. Do not
        # follow a link, parse private lesson text, or mistake a stat failure for absence.
        if self.split and self._backs_up_memory:
            try:
                with self.pinned_root(MEMORY_DOCUMENTS) as root:
                    if platform_compat.IS_POSIX:
                        os.stat("lessons.jsonl", dir_fd=root.fileno(), follow_symlinks=False)
                    else:
                        (Path(root.path) / "lessons.jsonl").lstat()
            except FileNotFoundError:
                return
            except OSError as exc:
                raise ArchiveLayoutError(
                    "Cannot check the active generation for global lessons.jsonl."
                ) from exc
            raise ArchiveLayoutError(
                "The active generation has a global lessons.jsonl that this archive format "
                "cannot restore. Refusing an incomplete backup."
            )

    @property
    def split(self) -> bool:
        return self.memory != self.home

    def root(self, name: str) -> Path:
        if name in (
            "config.json",
            MEMORY_DB_FILE,
            "memory_index.db",
            MEMORY_STORES_DIR_NAME,
            MEMORY_DOCUMENTS,
        ):
            return self.memory
        return self.home

    def expand(self, trees: Iterable[str]) -> tuple[str, ...]:
        names = tuple(trees)
        if self.split and "workspace" in names and MEMORY_DOCUMENTS not in names:
            return (*names, MEMORY_DOCUMENTS)
        return names

    def prefix(self, name: str) -> Path:
        """Physical components below the trusted home, never part of an archive name."""
        return self.root(name).relative_to(self.home)

    def real_root(self, name: str, real_home: str) -> str:
        # The configured home may be a link. Do not realpath the generation or
        # anything below it: the ZIP walk must pin those names as given.
        return str(Path(real_home) / self.prefix(name))

    @contextmanager
    def pinned_root(self, name: str) -> Iterator[platform_compat.PinnedDirectory]:
        # Only the configured home may be reached through a link. Walk every
        # generation component through the preceding pin; never resolve a child.
        with ExitStack() as held:
            root = held.enter_context(platform_compat.pinned_directory(self.home.resolve()))
            for part in self.prefix(name).parts:
                try:
                    root = held.enter_context(root.child(part))
                except OSError as exc:
                    raise ArchiveLayoutError("Cannot open the active memory generation.") from exc
            yield root

    def uncovered(self, trees: Iterable[str]) -> list[str]:
        """Collapse only physical ancestors. Stage workspace before its memory overlay."""
        physical = {self.root(name) / name: name for name in trees}
        names = [
            name for path, name in physical.items() if physical.keys().isdisjoint(path.parents)
        ]
        if self.split and "workspace" in names and MEMORY_DOCUMENTS in names:
            names.remove(MEMORY_DOCUMENTS)
            names.append(MEMORY_DOCUMENTS)
        return names

    def check_current(self) -> None:
        if _active_memory(self.home) != self.memory:
            raise ArchiveLayoutError(
                "The active memory generation changed during the archive operation."
            )
        self._check_global_lessons()


def require_writable_archive_layout(home: Path, components: list[str] | None = None) -> None:
    """Rollback sets and merge preflights assume every selected tree lives under one root."""
    if components is not None and not {"config", "memory", "workspace"}.intersection(components):
        return
    require_visible_backup_home(home)
    if _active_memory(home) != home:
        raise ArchiveLayoutError(
            "Archive restore/import of memory, workspace or config into an active memory "
            "generation is not supported. No archive data was installed."
        )
    # Windows cannot publish a generation. A POSIX writer, however, must pin
    # the publication lock even if other components permit by-name import.
    if os.name == "posix" and not getattr(os, "O_NOFOLLOW", 0):
        raise ArchiveLayoutError("Cannot lock the memory generation safely without O_NOFOLLOW.")


def archive_write_admission(home: Path, components: list[str] | None = None):
    """A merge/replace is also a legacy Global SQLite and Markdown writer."""
    if components is not None and not {"config", "memory", "workspace"}.intersection(components):
        return nullcontext()
    from kiro_crew.memory_paths import path_writer

    require_writable_archive_layout(home, components)
    return path_writer(home / MEMORY_DB_FILE)


def require_backup_path(path: Path) -> None:
    """An explicitly supplied path cannot turn a pending database into a custom V1 store."""
    from kiro_crew.config.paths import peek_data_home

    home = peek_data_home()
    require_visible_backup_home(home)
    if os.name == "nt":
        from kiro_crew.hooks import is_unc_shape

        if is_unc_shape(str(path)):
            raise ArchiveLayoutError("Cannot back up a remote memory path.")
    refuse_shadow_store(path)
    parent = home / _GENERATION_PARENT
    try:
        parent.lstat()
    except FileNotFoundError:
        pass
    else:
        active = parent / "active"
        real_parent = home.resolve() / _GENERATION_PARENT
        real = path.resolve()
        if path.is_relative_to(parent) or real.is_relative_to(real_parent):
            if _active_memory(home) != active or not path.is_relative_to(active):
                raise ArchiveLayoutError(
                    "Cannot back up a store outside the active memory generation."
                )
            rel = path.relative_to(active)
            if real != real_parent / "active" / rel or not (
                rel.parts in ((MEMORY_DB_FILE,), ("memory_index.db",))
                or named_store_product_file(rel.parts)
            ):
                raise ArchiveLayoutError("Cannot back up an unrecognized generation store path.")


def require_backup_source(path: Path) -> None:
    """Recovery may list backups for a missing database; copying requires a private file."""
    require_backup_path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass  # An uncreated store is a normal no-op for backup_store.
    else:
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or bool(getattr(info, "st_reparse_tag", 0))
        ):
            raise ArchiveLayoutError("Cannot back up a redirected memory database.")


def refuse_shadow_store(db_path: Path) -> None:
    """A retained pre-restore path must not back up or activate a retired store."""
    from kiro_crew.config.paths import peek_data_home
    from kiro_crew.memory_paths import MemoryPaths, RetiredMemoryPath

    try:
        MemoryPaths(peek_data_home()).reject_retired_store(db_path)
    except RetiredMemoryPath as exc:
        raise ArchiveLayoutError("This memory store path belongs to the retired layout.") from exc
