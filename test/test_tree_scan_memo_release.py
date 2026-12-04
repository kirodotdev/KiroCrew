"""A ``tree_scan`` group's module memos are emptied when the worker leaves the group.

That covers the group's own test modules and the helper modules under ``test/`` they
import, less the memos ``KEPT_ACROSS_GROUPS`` names. ``test/conftest.py``'s teardown
hook calls ``release_tree_scan_memos``. Driven here on stand-in items so each case is
exact; the hook itself runs around every test.
"""

from __future__ import annotations

import functools
import importlib
import os
import sys
import types

import conftest_tree_scan
import pytest
import source_corpus
from conftest_tree_scan import is_test_helper, release_tree_scan_memos


class _Item:
    def __init__(self, group: str | None, module: types.ModuleType | None) -> None:
        self._mark = pytest.mark.xdist_group(name=group).mark if group else None
        self.module = module

    def get_closest_marker(self, name: str):
        return self._mark if name == "xdist_group" else None


def _module(name: str) -> types.ModuleType:
    """A module holding one memo of its own and one imported from elsewhere."""
    module = types.ModuleType(name)

    @functools.lru_cache(maxsize=None)
    def memo() -> list[str]:
        return ["text"]

    memo.__module__ = name
    module.memo = memo
    module.borrowed = functools.lru_cache(maxsize=None)(lambda: ["elsewhere"])
    module.borrowed.__module__ = "somewhere_else"
    memo()
    module.borrowed()
    return module


@pytest.fixture(autouse=True)
def _empty_group_record(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(conftest_tree_scan, "_TREE_SCAN_GROUP_MODULES", {})


def _helper(monkeypatch: pytest.MonkeyPatch, name: str, folder: str) -> types.ModuleType:
    """A stand-in for a module whose file sits in *folder*, importable by *name*."""
    module = _module(name)
    module.__file__ = os.path.join(folder, f"{name}.py")
    monkeypatch.setitem(sys.modules, name, module)
    return module


_TEST_DIR = os.path.dirname(os.path.abspath(conftest_tree_scan.__file__))


def test_the_memo_survives_inside_the_group() -> None:
    scan = _module("scan_a")

    release_tree_scan_memos(_Item("tree_scan_a", scan), _Item("tree_scan_a", _module("other")))

    assert scan.memo.cache_info().currsize == 1


def test_leaving_the_group_empties_every_module_it_ran() -> None:
    first, second = _module("scan_a"), _module("shared_checks")

    release_tree_scan_memos(_Item("tree_scan_a", first), _Item("tree_scan_a", second))
    release_tree_scan_memos(_Item("tree_scan_a", second), _Item(None, None))

    assert first.memo.cache_info().currsize == 0
    assert second.memo.cache_info().currsize == 0


def test_the_last_item_of_the_run_releases_too() -> None:
    scan = _module("scan_a")

    release_tree_scan_memos(_Item("tree_scan_a", scan), None)

    assert scan.memo.cache_info().currsize == 0


def test_only_the_modules_own_memos_are_cleared() -> None:
    scan = _module("scan_a")

    release_tree_scan_memos(_Item("tree_scan_a", scan), None)

    assert scan.borrowed.cache_info().currsize == 1


def test_a_test_outside_any_tree_scan_group_releases_nothing() -> None:
    plain = _module("plain")

    release_tree_scan_memos(_Item(None, plain), None)
    release_tree_scan_memos(_Item("other_group", plain), None)

    assert plain.memo.cache_info().currsize == 1


def test_a_helper_the_group_imports_is_emptied(monkeypatch: pytest.MonkeyPatch) -> None:
    helper = _helper(monkeypatch, "scan_helpers", _TEST_DIR)
    scan = _module("scan_a")
    scan.scan_helpers = helper

    release_tree_scan_memos(_Item("tree_scan_a", scan), None)

    assert helper.memo.cache_info().currsize == 0


def test_a_function_taken_from_a_helper_empties_that_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    helper = _helper(monkeypatch, "scan_helpers", _TEST_DIR)
    scan = _module("scan_a")
    scan.memo_from_helper = helper.memo

    release_tree_scan_memos(_Item("tree_scan_a", scan), None)

    assert helper.memo.cache_info().currsize == 0


def test_a_helper_reached_through_another_helper_is_emptied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inner = _helper(monkeypatch, "inner_helpers", os.path.join(_TEST_DIR, "e2e"))
    outer = _helper(monkeypatch, "outer_helpers", _TEST_DIR)
    outer.inner_helpers = inner
    scan = _module("scan_a")
    scan.outer_helpers = outer

    release_tree_scan_memos(_Item("tree_scan_a", scan), None)

    assert inner.memo.cache_info().currsize == 0


def test_a_helper_memo_survives_inside_the_group(monkeypatch: pytest.MonkeyPatch) -> None:
    helper = _helper(monkeypatch, "scan_helpers", _TEST_DIR)
    scan = _module("scan_a")
    scan.scan_helpers = helper

    release_tree_scan_memos(_Item("tree_scan_a", scan), _Item("tree_scan_a", scan))

    assert helper.memo.cache_info().currsize == 1


def test_a_memo_kept_across_groups_survives_leaving_the_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    helper = _helper(monkeypatch, "scan_helpers", _TEST_DIR)
    dropped = functools.lru_cache(maxsize=None)(lambda: ["text"])
    dropped.__module__ = "scan_helpers"
    helper.dropped = dropped
    dropped()
    scan = _module("scan_a")
    scan.scan_helpers = helper
    monkeypatch.setattr(
        conftest_tree_scan, "KEPT_ACROSS_GROUPS", frozenset({("scan_helpers", "memo")})
    )

    release_tree_scan_memos(_Item("tree_scan_a", scan), None)

    assert helper.memo.cache_info().currsize == 1
    assert dropped.cache_info().currsize == 0


@pytest.mark.parametrize("kept", sorted(conftest_tree_scan.KEPT_ACROSS_GROUPS), ids=".".join)
def test_every_kept_memo_is_one_its_module_defines(kept: tuple[str, str]) -> None:
    """A row naming a memo that was renamed or moved keeps nothing, and the release would
    empty the memo at every group's end without anything going red."""
    module_name, name = kept
    memo = vars(importlib.import_module(module_name)).get(name)
    assert isinstance(memo, functools._lru_cache_wrapper)
    assert memo.__module__ == module_name


def test_a_module_outside_the_test_tree_keeps_its_memos(monkeypatch: pytest.MonkeyPatch) -> None:
    product = _helper(monkeypatch, "product_module", os.path.dirname(_TEST_DIR))
    scan = _module("scan_a")
    scan.product_module = product
    scan.product_memo = product.memo

    release_tree_scan_memos(_Item("tree_scan_a", scan), None)

    assert product.memo.cache_info().currsize == 1


@pytest.mark.parametrize(
    ("module", "helper"),
    [
        (source_corpus, True),
        (conftest_tree_scan, False),
        (sys.modules[__name__], False),
        (functools, False),
    ],
    ids=["helper", "conftest-part", "test-module", "stdlib"],
)
def test_which_modules_count_as_test_helpers(module: types.ModuleType, helper: bool) -> None:
    assert is_test_helper(module) is helper
