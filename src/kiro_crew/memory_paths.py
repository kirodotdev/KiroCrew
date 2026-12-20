"""Bind trusted memory I/O to one published generation, never the whole workspace."""

from __future__ import annotations

import os
import sys
import unicodedata
from collections.abc import Callable
from contextlib import contextmanager
from functools import partial, wraps
from pathlib import Path

from kiro_crew.memory_generation import memory_home

# The POSIX boot fence requires the lifetime locks and queued-writer checks below.
RESTORE_WRITER_PROTOCOL = 1


class RetiredMemoryPath(ValueError):
    """Reopen the store after restore instead of using the old path or handle."""


def check_generation(legacy_home: Path | None) -> None:
    # The active generation is one-shot. Only handles opened on the original
    # layout can go stale. Custom stores and post-publication handles have none.
    if legacy_home is not None and memory_home(legacy_home) != legacy_home:
        raise RetiredMemoryPath("Memory was restored; reopen the store before using it.")


def _compare_path(path: Path) -> Path:
    # APFS may be case- and normalization-insensitive. Fold only for *refusal*
    # and lifetime admission, never to grant access or choose a destination.
    if sys.platform == "darwin":
        return Path(unicodedata.normalize("NFD", str(path)).casefold())
    return path


def _legacy_memory_location(home: Path, path: Path) -> bool:
    return (
        path.is_relative_to(home / "memory_stores")
        or path.is_relative_to(home / "workspace/memory")
        or path
        in (home / "memory.db", home / "memory_index.db", home / "workspace/memory_index.db")
    )


class MemoryPaths:
    """One selection for all the paths of an operation. Does not create files."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.root = memory_home(home)

    def reject_retired_store(self, path: Path) -> None:
        # A caller holding an explicitly named pre-restore private path must
        # re-resolve its membership. Don't silently treat it as a custom V1 DB.
        if self.root == self.home:
            return
        if path.is_relative_to(self.home / "memory_stores"):
            raise RetiredMemoryPath("Private memory moved; resolve the store again.")
        # Resolve only local paths. A UNC probe can send credentials even when
        # the caller would subsequently refuse the file; never follow one here.
        if os.name == "nt":
            from kiro_crew.hooks import is_unc_shape

            if is_unc_shape(str(path)):
                raise ValueError("Cannot verify a remote memory path")
        home = _compare_path(self.home.resolve())
        real = _compare_path(path.resolve())
        if _legacy_memory_location(home, real):
            raise RetiredMemoryPath("Memory moved; resolve the store again.")
        if real in (home, home / "workspace") and path not in (self.home, self.home / "workspace"):
            raise RetiredMemoryPath("Memory moved; resolve the workspace again.")

    def legacy_binding(self, path: Path) -> Path | None:
        if self.home != self.root:
            return None
        # Windows does not publish restores. Do not resolve a UNC path there.
        real = _compare_path(path.resolve() if os.name == "posix" else path)
        home = _compare_path(self.home.resolve())
        if real in (home, home / "workspace") or _legacy_memory_location(home, real):
            return self.home
        return None


@contextmanager
def checked_writer_lock(lock, legacy_home: Path | None):
    with lock:
        check_generation(legacy_home)
        yield


@contextmanager
def legacy_writer(legacy_home: Path | None, *, current_home: Callable[[], Path] | None = None):
    """Fence the legacy home selected by this writer's own path resolver."""
    if legacy_home is None or os.name != "posix":
        yield
        return
    from kiro_crew.archive_layout import require_visible_backup_home
    from kiro_crew.config.paths import peek_data_home
    from kiro_crew.memory_cloud_sync.restore_layout import _global_use, _sidecar

    resolve_home = current_home or peek_data_home
    if resolve_home() != legacy_home:
        raise RetiredMemoryPath("The memory home changed before writer admission.")
    require_visible_backup_home(legacy_home)
    check_generation(legacy_home)

    # Only the OS home itself may be a link. Leave every descendant as spelled
    # for the no-follow walk; both home spellings must lock the publisher's inode.
    user_home = Path.home()
    physical = legacy_home
    if legacy_home.is_relative_to(user_home):
        physical = user_home.resolve() / legacy_home.relative_to(user_home)
    with _sidecar(physical, _global_use(physical), exclusive=False):
        if resolve_home() != legacy_home or legacy_home.resolve(strict=True) != physical:
            raise RetiredMemoryPath("The memory home changed while waiting for writer admission.")
        check_generation(physical)
        yield


def path_writer(db_path: Path):
    """Admission for maintenance writers that have a path rather than a store handle."""
    from kiro_crew.config.paths import peek_data_home

    paths = MemoryPaths(peek_data_home())
    paths.reject_retired_store(db_path)
    return legacy_writer(paths.legacy_binding(db_path))


def database_writer(method):
    @wraps(method)
    def guarded(db_path, *args, **kwargs):
        with path_writer(Path(db_path)):
            return method(db_path, *args, **kwargs)

    return guarded


@contextmanager
def store_admission(store, *, writer: bool = False):
    """Admit one operation of an open store handle to the layout the handle was opened on."""
    from kiro_crew import memory_stores

    home = store._legacy_memory_home
    check_generation(home)
    if store._memory_store_name:
        with memory_stores.memory_store_namespace_lock():
            # The namespace selected by the lock may already be the new one.
            check_generation(home)
            yield
    elif writer:
        with legacy_writer(home):
            yield
    else:
        yield


def named_store_operation(method, *, writer: bool = False):
    """Hold replacement admission over the operation, including a queued opener."""

    @wraps(method)
    def guarded(self, *args, **kwargs):
        with store_admission(self, writer=writer):
            return method(self, *args, **kwargs)

    return guarded


memory_store_writer = partial(named_store_operation, writer=True)
