"""The ``kiro_crew.computer_use`` package binds its public names on first use.

Config load imports ``computer_use.types`` in every chat helper, which runs the
package ``__init__`` first; binding the names eagerly made each helper load the
backend and the snapshot index too. Each name is still its submodule's object.
"""

from __future__ import annotations

import ast
import importlib
import subprocess
import sys
from pathlib import Path

import pytest
from test_mcp_slim_entry import _child_env

import kiro_crew.computer_use as cu
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _type_checking_imports() -> dict[str, str]:
    """The package's ``if TYPE_CHECKING:`` imports, as ``{name: module}``."""
    tree = ast.parse(Path(cu.__file__).read_text(encoding="utf-8"))
    found: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.If) and getattr(node.test, "id", None) == "TYPE_CHECKING":
            for stmt in node.body:
                found.update({alias.name: stmt.module for alias in stmt.names})
    return found


def test_the_type_checker_sees_the_names_the_package_binds() -> None:
    assert _type_checking_imports() == cu._LAZY_EXPORTS
    assert sorted(cu._LAZY_EXPORTS) == sorted(cu.__all__)


def test_every_name_is_its_submodules_object() -> None:
    for name, module in cu._LAZY_EXPORTS.items():
        assert getattr(cu, name) is getattr(importlib.import_module(module), name), name
    assert set(cu.__all__) <= set(dir(cu))


def test_an_unknown_name_is_an_attribute_error() -> None:
    with pytest.raises(AttributeError, match="no_such_name"):
        cu.no_such_name  # noqa: B018 - the access is the check


def test_importing_the_types_loads_neither_the_backend_nor_the_index(tmp_path: Path) -> None:
    probe = (
        "import sys, kiro_crew.computer_use.types\n"
        "print(sorted(m for m in sys.modules if m.startswith('kiro_crew.computer_use.')))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe],
        env=_child_env(tmp_path),
        cwd=str(tmp_path),
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        **UTF8_TEXT,
    ).stdout
    loaded = ast.literal_eval(out.strip())
    assert "kiro_crew.computer_use.types" in loaded
    assert "kiro_crew.computer_use.backend" not in loaded
    assert "kiro_crew.computer_use.index" not in loaded
