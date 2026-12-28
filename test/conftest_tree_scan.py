"""The ``tree_scan`` xdist groups: which items belong to one, and releasing their memos.

Part of ``test/conftest.py``, which imports these names for its collection and teardown
hooks. Plain module, never collected.
"""

from __future__ import annotations

import functools
import os
import sys
from collections.abc import Iterable
from types import FunctionType, ModuleType

import pytest

_TEST_DIR = os.path.dirname(os.path.abspath(__file__)) + os.sep


def in_tree_scan_group(item: pytest.Item) -> bool:
    """Whether *item*'s closest ``xdist_group`` mark names a ``tree_scan`` group."""
    marker = item.get_closest_marker("xdist_group")
    if marker is None:
        return False
    name = marker.kwargs.get("name", marker.args[0] if marker.args else "")
    return isinstance(name, str) and name.startswith("tree_scan")


def _xdist_group_name(item: pytest.Item | None) -> object:
    marker = item.get_closest_marker("xdist_group") if item is not None else None
    if marker is None:
        return None
    return marker.kwargs.get("name", marker.args[0] if marker.args else "")


#: Test modules whose items ran in the ``tree_scan`` group this worker is inside now.
_TREE_SCAN_GROUP_MODULES: dict[str, ModuleType] = {}


def is_test_helper(module: ModuleType) -> bool:
    """Whether *module* is a helper file under ``test/``: not a test module, not a conftest."""
    file = getattr(module, "__file__", None)
    if not isinstance(file, str) or not os.path.abspath(file).startswith(_TEST_DIR):
        return False
    return not os.path.basename(file).startswith(("test_", "conftest"))


def _test_helpers_reached(modules: Iterable[ModuleType]) -> dict[str, ModuleType]:
    """Every helper module under ``test/`` that *modules* import, directly or through
    another helper: as a module, or as a function or class taken from one."""
    reached: dict[str, ModuleType] = {}
    pending = list(modules)
    while pending:
        for value in list(vars(pending.pop()).values()):
            if isinstance(value, ModuleType):
                module: ModuleType | None = value
            elif isinstance(value, (FunctionType, type, functools._lru_cache_wrapper)):
                owner = getattr(value, "__module__", None)
                module = sys.modules.get(owner) if isinstance(owner, str) else None
            else:
                continue
            if module is None or module.__name__ in reached or not is_test_helper(module):
                continue
            reached[module.__name__] = module
            pending.append(module)
    return reached


#: ``(module, memo)`` pairs a group's end leaves filled. Each holds no file text and no
#: parsed tree, and gives every group the same answer, so emptying it would only make the
#: next group pay for it again.
#:
#: ``source_corpus._repo_files_under`` is the checkout's file list behind
#: ``source_corpus.repo_files``: about 28k paths and 36 MiB, which every group that reads
#: the tree holds while it runs anyway. The ``git ls-files`` behind it takes 1.2-1.5 s on
#: a fast host and a facade patch scan 2.5-4 s after it, so emptying it at each group's
#: end would add a third to every such scan. It is keyed on the checkout root, so a test
#: that points ``repo_root`` at a temporary checkout is never handed this list.
KEPT_ACROSS_GROUPS = frozenset({("source_corpus", "_repo_files_under")})


def _clear_own_memos(module: ModuleType) -> None:
    for name, value in list(vars(module).items()):
        if (
            isinstance(value, functools._lru_cache_wrapper)
            and getattr(value, "__module__", None) == module.__name__
            and (module.__name__, name) not in KEPT_ACROSS_GROUPS
        ):
            value.cache_clear()


def release_tree_scan_memos(item: pytest.Item, nextitem: pytest.Item | None) -> None:
    """Empty the module-level ``lru_cache``s of a ``tree_scan`` group once it is done.

    A tree scan memoises its corpus (file texts, parsed patch sites) in its own test
    module, or in a helper module under ``test/`` it imports, so the group's tests read
    the tree once. pytest keeps every module object for the session, and a helper stays
    in ``sys.modules``, so without this the memo lived for the rest of the worker:
    ``test_facade_mirror_guards.py`` alone kept 360 MiB of test-tree text and events.
    ``--dist loadgroup`` runs a group's items back to back on one worker, including the
    ``test_facade_shared_checks.py`` params that reuse another module's memo, so the memo
    is released when the next item is in a different group, never in the middle.
    Only caches defined in the group's own modules and in the helpers they reach are
    cleared, less the memos :data:`KEPT_ACROSS_GROUPS` names; a cache in ``src`` or a
    third-party module is left alone.
    """
    if not in_tree_scan_group(item):
        return
    module = getattr(item, "module", None)
    if module is not None:
        _TREE_SCAN_GROUP_MODULES[module.__name__] = module
    if nextitem is not None and _xdist_group_name(nextitem) == _xdist_group_name(item):
        return
    group_modules = list(_TREE_SCAN_GROUP_MODULES.values())
    for owner in (*group_modules, *_test_helpers_reached(group_modules).values()):
        _clear_own_memos(owner)
    _TREE_SCAN_GROUP_MODULES.clear()
