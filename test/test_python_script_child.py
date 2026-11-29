"""Tests for the one-child-per-module Python script runner in ``python_script_child``.

The prove.py tests read only the verdicts it hands back, so what keeps each case
equal to its own ``python script.py`` run is pinned here: a case sees its own argv,
working directory and environment and nothing a previous case left behind, an exit
code, an uncaught exception or a dead child is reported the way a process would, and a
case that gives no verdict fails by name.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from python_script_child import PythonScriptChild

# The tests share the module's one child; the group keeps its cold starts, the first
# and one after each case that ends it, off other workers (D8).
pytestmark = pytest.mark.xdist_group(name="python_script_child_self_test")

_SCRIPT = """\
import json, os, sys, threading

action = sys.argv[1]
if action == "show":
    print(json.dumps({
        "name": __name__,
        "argv": sys.argv[1:],
        "cwd": os.getcwd(),
        "mark": os.environ.get("CASE_MARK"),
        "left": os.environ.get("LEFT_BY_A_CASE"),
        "path0": sys.path[0],
    }))
    os.environ["LEFT_BY_A_CASE"] = "1"
    os.chdir(os.path.dirname(os.getcwd()))
elif action == "exit":
    sys.exit(int(sys.argv[2]))
elif action == "raise":
    raise ValueError("raised by the case")
elif action == "die":
    os.write(2, b"dying\\n")
    os._exit(int(sys.argv[2]))
elif action == "hang":
    threading.Event().wait()
"""

_CHILD: list[PythonScriptChild] = []
_SCRIPT_DIR: list[Path] = []


@pytest.fixture(scope="module", autouse=True)
def _child(tmp_path_factory):
    script = tmp_path_factory.mktemp("script-child") / "script.py"
    script.write_text(_SCRIPT, encoding="utf-8")
    _CHILD.append(PythonScriptChild(str(script)))
    _SCRIPT_DIR.append(script.parent)
    yield
    _SCRIPT_DIR.pop()
    _CHILD.pop().close()


def _show(cwd: Path) -> dict[str, object]:
    r = _CHILD[-1].run(["show", "x"], cwd=str(cwd))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_each_case_runs_as_its_own_main_with_its_own_argv_cwd_and_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_dir, second_dir = tmp_path / "first", tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()

    monkeypatch.setenv("CASE_MARK", "first")
    first = _show(first_dir)
    monkeypatch.delenv("CASE_MARK")
    second = _show(second_dir)

    assert first["name"] == second["name"] == "__main__"
    assert first["argv"] == second["argv"] == ["show", "x"]
    assert os.path.realpath(str(first["cwd"])) == os.path.realpath(first_dir)
    assert os.path.realpath(str(second["cwd"])) == os.path.realpath(second_dir)
    assert (first["mark"], second["mark"]) == ("first", None)
    assert (first["left"], second["left"]) == (None, None)
    assert os.path.realpath(str(first["path0"])) == os.path.realpath(_SCRIPT_DIR[-1])


def test_an_exit_code_an_uncaught_exception_and_a_dead_child_are_reported(tmp_path: Path) -> None:
    child = _CHILD[-1]
    assert child.run(["exit", "3"], cwd=str(tmp_path)).returncode == 3

    raised = child.run(["raise"], cwd=str(tmp_path))
    assert raised.returncode == 1
    assert "ValueError: raised by the case" in raised.stderr

    with pytest.raises(AssertionError, match=r"exited with 7: dying"):
        child.run(["die", "7"], cwd=str(tmp_path))
    assert child.run(["exit", "0"], cwd=str(tmp_path)).returncode == 0


def test_a_case_that_gives_no_verdict_fails_by_name_and_the_next_case_gets_a_fresh_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = _CHILD[-1]
    with monkeypatch.context() as patch:
        patch.setattr("python_script_child.default_timeout", lambda: 1.0)
        with pytest.raises(AssertionError, match=r"gave no verdict within 1\.0s"):
            child.run(["hang"], cwd=str(tmp_path))
    assert child.run(["exit", "0"], cwd=str(tmp_path)).returncode == 0
