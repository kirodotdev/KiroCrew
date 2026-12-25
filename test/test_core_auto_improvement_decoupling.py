"""GATE: Kiro Crew core does not depend on the Auto-Improvement app's code.

Auto-Improvement ships from its own repository and runs at the commit its row in
``apps/adoption-pins.json`` names. The app reaches the core only through the core's
surfaces (the app imports core, never the other way round), so core has no seam for it.
The scans are the shared ones in ``test/core_app_independence.py``.

Pinned here:

1. **No core module or script imports the app.** Every module under
   ``src/kiro_crew`` outside ``apps/builtins/``, and every script under
   ``scripts/``, is parsed. ``import``, ``from ... import`` (relative ones
   resolved), ``from kiro_crew.apps.builtins import auto_improvement``,
   ``importlib.import_module`` and ``__import__`` with a literal name are all in
   scope, and the probes below fail if any of those forms stops being caught.
2. **No core string names the app.** A path built from ``"auto_improvement"``, or a
   lookup keyed on the app id ``"auto-improvement"``, reaches the app as surely as an
   import does. Docstrings are prose and are not read.
3. **The wheel ships no copy of it.**

If this goes red because core reached for the app, add a generic, app-keyed seam in
:mod:`kiro_crew.apps.seams` the app fills instead. Do not add an exemption.
"""

from __future__ import annotations

import ast
from pathlib import Path

import core_app_independence as independence
import pytest

import kiro_crew

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_core_auto_improvement_decoupling")

APP_PACKAGE = "kiro_crew.apps.builtins.auto_improvement"
#: The package directory name and the app id: every spelling that addresses the app.
APP_NAMES = ("auto_improvement", "auto-improvement")


@pytest.fixture(scope="module")
def core_trees() -> dict[Path, ast.AST]:
    """The parsed core files that mention the app at all."""
    return independence.core_trees(APP_NAMES)


def test_no_core_module_or_script_imports_the_app(core_trees):
    offenders = independence.core_app_imports(core_trees, APP_PACKAGE)
    assert not offenders, (
        "core imports the Auto-Improvement app; add a generic seam in "
        "kiro_crew.apps.seams the app fills instead:\n" + "\n".join(offenders)
    )


def test_no_core_string_names_the_app(core_trees):
    unexpected, _ = independence.core_name_strings(core_trees, APP_NAMES, frozenset())
    assert not unexpected, "a core string names the Auto-Improvement app:\n" + "\n".join(unexpected)


def test_the_wheel_ships_no_copy_of_the_app():
    """The app runs from its own repository; no copy may come back into the package."""
    from kiro_crew.apps.builtins import BUILTIN_NAMES

    assert "auto_improvement" not in BUILTIN_NAMES
    package = Path(kiro_crew.__file__).resolve().parent
    assert not (package / "apps" / "builtins" / "auto_improvement").exists()


@pytest.mark.parametrize(
    ("source", "importer", "is_package"),
    [
        (
            "from kiro_crew.apps.builtins.auto_improvement.spine.git_safety import git_argv",
            "kiro_crew.x",
            False,
        ),
        ("import kiro_crew.apps.builtins.auto_improvement.backend.routes", "kiro_crew.x", False),
        ("from kiro_crew.apps.builtins import auto_improvement", "kiro_crew.x", False),
        ("from ..apps.builtins.auto_improvement import spine", "kiro_crew.dashboard.y", False),
        ("from .builtins.auto_improvement.backend import store", "kiro_crew.apps.y", False),
        ("from .builtins import auto_improvement", "kiro_crew.apps", True),
        (
            "import importlib\n"
            "importlib.import_module('kiro_crew.apps.builtins.auto_improvement.backend.crew')",
            "kiro_crew.x",
            False,
        ),
        ("__import__('kiro_crew.apps.builtins.auto_improvement')", "kiro_crew.x", False),
        (
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n"
            "    from kiro_crew.apps.builtins.auto_improvement.spine.agent_runner import (\n"
            "        SessionAgentRunner,\n"
            "    )",
            "kiro_crew.x",
            False,
        ),
    ],
)
def test_the_scan_catches_every_import_form(source, importer, is_package):
    assert independence.app_imports(ast.parse(source), APP_PACKAGE, importer, is_package)


@pytest.mark.parametrize(
    "source",
    [
        "from kiro_crew.apps import seams",
        "from kiro_crew.apps.builtins import BUILTIN_NAMES",
        "import kiro_crew.apps.builtins.auto_improvement_other",
    ],
)
def test_the_scan_leaves_other_imports_alone(source):
    assert not independence.app_imports(ast.parse(source), APP_PACKAGE, "kiro_crew.x", False)


def test_the_string_scan_skips_docstrings_but_not_paths_or_ids():
    tree = ast.parse(
        '"""Mentions auto_improvement in prose."""\n'
        "# the auto-improvement runner, in a comment\n"
        'KEYS = ("apps", "builtins", "auto_improvement", "spine")\n'
        'APP = "auto-improvement"\n'
        'url = f"/api/apps/auto-improvement/{route}"\n'
    )
    assert sorted(independence.name_strings(tree, APP_NAMES)) == [
        (3, "auto_improvement"),
        (4, "auto-improvement"),
        (5, "/api/apps/auto-improvement/"),
    ]
