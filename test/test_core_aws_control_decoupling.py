"""GATE: Kiro Crew core does not depend on the aws-control app's code.

AWS Control ships from its own repository and runs at the commit its row in
``apps/adoption-pins.json`` names. A core feature that needs something the app has asks a
seam in :mod:`kiro_crew.apps.seams`, and the app fills it through ``ctx.seams``. The
scans are the shared ones in ``test/core_app_independence.py``.

Pinned here:

1. **No core module imports the app.** Every module under ``src/kiro_crew``
   outside ``apps/builtins/``, and every script under ``scripts/``, is parsed.
   ``import``, ``from ... import`` (relative ones resolved), ``from
   kiro_crew.apps.builtins import aws_control``, ``importlib.import_module`` and
   ``__import__`` with a literal name are all in scope, and the probes below fail
   if any of those forms stops being caught.
2. **One core string names the package**, and ``KNOWN_NAME_REFERENCES`` says why. A
   path built from ``"aws_control"`` reaches the app as surely as an import does. A
   new one fails here, and so does a listed one that is gone.
3. **The wheel ships no copy of it.**

If this goes red because you imported the app from core, invert the dependency
through a seam instead. Do not add an exemption.
"""

from __future__ import annotations

import ast
from pathlib import Path

import core_app_independence as independence
import pytest

import kiro_crew

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_core_aws_control_decoupling")

APP_PACKAGE = "kiro_crew.apps.builtins.aws_control"
APP_NAME = "aws_control"

#: (path relative to ``src/kiro_crew``, the literal). The audit id is the one releases 0.1.2
#: to 0.1.8 of the app record their read of kiro-cli's conversation store under. A host that
#: adopted one keeps it until its owner updates the app, and without the row that release
#: leaves the conversations out of the sessions backup (``emit_internal_read_audit`` answers
#: False for an id it does not know). Later releases ask the gateway for the copy instead.
KNOWN_NAME_REFERENCES: frozenset[tuple[str, str]] = frozenset(
    {("hooks.py", "aws_control.conversation_export")}
)


@pytest.fixture(scope="module")
def core_trees() -> dict[Path, ast.AST]:
    """The parsed core files that mention the package name at all."""
    return independence.core_trees([APP_NAME])


def test_no_core_module_or_script_imports_the_app(core_trees):
    offenders = independence.core_app_imports(core_trees, APP_PACKAGE)
    assert not offenders, (
        "core imports the aws-control app; ask a seam in kiro_crew.apps.seams instead:\n"
        + "\n".join(offenders)
    )


def test_the_strings_naming_the_package_are_the_pinned_list(core_trees):
    unexpected, found = independence.core_name_strings(
        core_trees, [APP_NAME], KNOWN_NAME_REFERENCES
    )
    assert (
        not unexpected
    ), "a core string names the aws-control package; reach it through a seam:\n" + "\n".join(
        unexpected
    )
    assert found == KNOWN_NAME_REFERENCES, (
        "a pinned reference is gone; delete its row from KNOWN_NAME_REFERENCES: "
        f"{sorted(KNOWN_NAME_REFERENCES - found)}"
    )


def test_the_audit_id_of_the_adopted_releases_is_still_known():
    from kiro_crew import hooks

    assert "aws_control.conversation_export" in hooks._AUDIT_ONLY_READ_IDS


def test_the_wheel_ships_no_copy_of_the_app():
    """The app runs from its own repository; no copy may come back into the package."""
    from kiro_crew.apps.builtins import BUILTIN_NAMES

    assert APP_NAME not in BUILTIN_NAMES
    package = Path(kiro_crew.__file__).resolve().parent
    assert not (package / "apps" / "builtins" / APP_NAME).exists()


@pytest.mark.parametrize(
    ("source", "importer", "is_package"),
    [
        ("import kiro_crew.apps.builtins.aws_control.backend.accounts", "kiro_crew.x", False),
        ("from kiro_crew.apps.builtins.aws_control import seams", "kiro_crew.x", False),
        ("from kiro_crew.apps.builtins import aws_control", "kiro_crew.x", False),
        ("from ..apps.builtins.aws_control import seams", "kiro_crew.cloud.y", False),
        ("from .builtins.aws_control import seams", "kiro_crew.apps.y", False),
        ("from .builtins import aws_control", "kiro_crew.apps", True),
        (
            "import importlib\nimportlib.import_module('kiro_crew.apps.builtins.aws_control.x')",
            "kiro_crew.x",
            False,
        ),
        ("__import__('kiro_crew.apps.builtins.aws_control')", "kiro_crew.x", False),
        (
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n"
            "    from kiro_crew.apps.builtins.aws_control.backend import storage",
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
        "import kiro_crew.apps.builtins.aws_control_other",
    ],
)
def test_the_scan_leaves_other_imports_alone(source):
    assert not independence.app_imports(ast.parse(source), APP_PACKAGE, "kiro_crew.x", False)


def test_the_string_scan_skips_docstrings_but_not_paths():
    tree = ast.parse(
        '"""Mentions aws_control in prose."""\n'
        'RUNTIME = ("apps", "builtins", "aws_control", "crew")\n'
    )
    assert [literal for _line, literal in independence.name_strings(tree, [APP_NAME])] == [
        "aws_control"
    ]
