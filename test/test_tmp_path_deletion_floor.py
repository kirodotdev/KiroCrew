"""pytest deletes a test's ``tmp_path`` through the interpreter's own file functions.

A test's stand-in for ``os.fstat`` or ``os.open`` still holds while pytest deletes that
test's ``tmp_path``, so ``conftest_floor_tmp._delete_tmp_path_with_the_real_calls`` sets
the stand-ins aside for the deletion. The deletion under test here is the function
pytest itself calls, ``_pytest.tmpdir.rmtree``, as this run's ``pytest_configure`` left it.
"""

from __future__ import annotations

import ast
import inspect
import os
import shutil
from pathlib import Path

import _pytest.tmpdir
import conftest_floor_tmp as floor
import pytest


def _call_id(call) -> str:
    module, name, _real = call
    return f"os.path.{name}" if module is os.path else f"os.{name}"


@pytest.mark.parametrize("call", floor._TREE_REMOVAL_CALLS, ids=_call_id)
def test_a_stand_in_a_test_left_does_not_reach_the_deletion(
    call, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, name, _real = call
    # Not always the real call: on Windows the floor wraps some to refuse a UNC path.
    before = getattr(module, name)
    doomed = tmp_path / "doomed"
    (doomed / "folder").mkdir(parents=True)
    (doomed / "folder" / "file.txt").write_text("x", encoding="utf-8")
    reached: list[tuple] = []

    def stand_in(*args, **kwargs):
        reached.append(args)
        raise OSError("the test's stand-in")

    with monkeypatch.context() as patched:
        patched.setattr(module, name, stand_in)
        _pytest.tmpdir.rmtree(doomed, ignore_errors=True)
        held_after = getattr(module, name)

    assert reached == []
    assert not doomed.exists()
    assert held_after is stand_in, "a wider-scoped fixture's patch must outlive one deletion"
    assert getattr(module, name) is before


def test_every_function_a_tree_removal_reads_off_os_is_covered() -> None:
    """The table follows this interpreter's own ``shutil``, whatever version it is."""
    read = set()
    for function in ast.walk(ast.parse(inspect.getsource(shutil))):
        if isinstance(function, ast.FunctionDef) and "rmtree" in function.name:
            for node in ast.walk(function):
                if not isinstance(node, ast.Attribute):
                    continue
                owner = {"os": os, "os.path": os.path}.get(ast.unparse(node.value))
                if inspect.isroutine(getattr(owner, node.attr, None)):
                    read.add(ast.unparse(node))
    assert {"os.open", "os.fstat"} <= read, "the scan found no removal code to read"
    assert read - {_call_id(call) for call in floor._TREE_REMOVAL_CALLS} == set()


def test_installing_twice_wraps_once() -> None:
    before = _pytest.tmpdir.rmtree
    floor._delete_tmp_path_with_the_real_calls()
    assert _pytest.tmpdir.rmtree is before


def test_a_moved_private_name_warns_and_the_run_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patched:
        patched.delattr(_pytest.tmpdir, "rmtree")
        with pytest.warns(RuntimeWarning, match=r"_pytest\.tmpdir\.rmtree"):
            floor._delete_tmp_path_with_the_real_calls()
        assert not hasattr(_pytest.tmpdir, "rmtree")
