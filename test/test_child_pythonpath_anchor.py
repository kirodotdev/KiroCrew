"""A Python child started in another directory keeps a relative PYTHONPATH (#57446).

A source checkout run as ``PYTHONPATH=src`` with no installed copy starts children that
must import ``kiro_crew`` too. A child whose working directory is elsewhere (the
restarted gateway and the detached restart in the home directory, an app backend in the
app's folder) resolved ``src`` there and exited ``No module named kiro_crew``. Both CLI
entry points make the entries absolute before anything spawns.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import pythonpath_anchor
from kiro_crew.pythonpath_anchor import anchor_pythonpath

_SRC = Path(__file__).resolve().parents[1] / "src"


def test_relative_and_empty_entries_are_anchored_and_absolute_ones_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    absolute = str(tmp_path / "abs")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(["src", "", absolute]))
    anchor_pythonpath()
    cwd = os.getcwd()
    assert os.environ["PYTHONPATH"].split(os.pathsep) == [os.path.join(cwd, "src"), cwd, absolute]


@pytest.mark.parametrize("value", [None, ""])
def test_no_pythonpath_is_left_alone(value: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    if value is None:
        monkeypatch.delenv("PYTHONPATH", raising=False)
    else:
        monkeypatch.setenv("PYTHONPATH", value)
    anchor_pythonpath()
    assert os.environ.get("PYTHONPATH") == value


def test_the_module_imports_stdlib_only() -> None:
    """``_bootstrap`` imports it before the package's dependencies are known to exist."""
    tree = ast.parse(Path(pythonpath_anchor.__file__).read_text(encoding="utf-8"))
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported <= {"__future__", "os"}


_PYTHON_M = """
import runpy, sys
sys.argv = ["kirocrew", "--version"]
try:
    runpy.run_module("kiro_crew", run_name="__main__", alter_sys=True)
except SystemExit:
    pass
"""

_CONSOLE_SCRIPT = """
import sys
from kiro_crew._bootstrap import main
sys.argv = ["kirocrew", "--version"]
main()
"""

_PRINT_WHAT_A_CHILD_ELSEWHERE_INHERITS = """
import subprocess, tempfile
with tempfile.TemporaryDirectory() as elsewhere:
    subprocess.run(
        [sys.executable, "-c", "import os; print(os.environ['PYTHONPATH'])"],
        cwd=elsewhere,
        check=True,
    )
"""


@pytest.mark.parametrize("entry", [_PYTHON_M, _CONSOLE_SCRIPT], ids=["python-m", "console-script"])
def test_both_entry_points_hand_children_an_absolute_pythonpath(entry: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", entry + _PRINT_WHAT_A_CHILD_ELSEWHERE_INHERITS],
        cwd=_SRC.parent,
        env={**os.environ, "PYTHONPATH": "src"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,  # flake-ok: a hang guard on a child interpreter, not a race window
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-1] == str(_SRC)
