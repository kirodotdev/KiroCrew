"""GATE: Kiro Crew core does not depend on the Issue Radar (``issue-radar``) app's code.

Issue Radar ships no wheel copy: its backend and dashboard page run from its own
repository at the commit its adoption pin names, so nothing in core Python may import
it, and every core string that still names it is one somebody decided to keep. The app
reaches core only through public surfaces it declares (its chat slots, one-shot turns,
``github_cli`` commands and worker grants, its agent tools on the ``agentTools`` seam,
the usage read), none of which names it. The scans are the shared ones in
``test/core_app_independence.py``.

Two properties are pinned:

1. **No core module or script imports the app.** Every module under
   ``src/kiro_crew`` outside ``apps/builtins/``, and every script under
   ``scripts/``, is parsed. ``import``, ``from ... import`` (relative ones
   resolved), ``from kiro_crew.apps.builtins import issue_radar``,
   ``importlib.import_module`` and ``__import__`` with a literal name are all in
   scope, and the probes below fail if any of those forms stops being caught.
2. **The strings that still name the app are a pinned, shrinking list.** A path
   built from ``"issue_radar"``, or a route or tool keyed on the app id
   ``"issue-radar"``, reaches the app as surely as an import does. Docstrings are
   prose and are not read. The rows left are listed in ``KNOWN_NAME_REFERENCES``
   with the reason each stays; a new one fails here, and so does a listed one that
   is gone.

If this goes red because core reached for the app, add a generic, app-keyed seam
the app fills instead. Do not add an exemption.
"""

from __future__ import annotations

import ast
from pathlib import Path

import core_app_independence as independence
import pytest

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_core_issue_radar_decoupling")

APP_PACKAGE = "kiro_crew.apps.builtins.issue_radar"
#: The package directory name and the app id: every spelling that addresses the app.
APP_NAMES = ("issue_radar", "issue-radar")

#: (path relative to ``src/kiro_crew``, the literal): the core strings that still
#: name the app, each with why it is not a seam. Each row is deleted together with
#: the cleanup it names.
KNOWN_NAME_REFERENCES: frozenset[tuple[str, str]] = frozenset(
    {
        # The work-dir sweep's own table of the one-run session-key shapes whose
        # derived directories it may delete. An app may not declare what the core
        # deletes, so the four tool-less model-call keys the built-in minted stay
        # listed here for the directories a host that ran it still holds.
        ("session_work_dir.py", "issue-radar-ai"),
        ("session_work_dir.py", "issue-radar-pr-ai"),
        ("session_work_dir.py", "issue-radar-reco"),
        ("session_work_dir.py", "issue-radar-tagging"),
        # The tips state loader drops cached generated tips citing the app's doc,
        # which left the tip allowlist. The row goes when that cleanup is removed.
        ("tips.py", "issue-radar-pipeline.md"),
    }
)


@pytest.fixture(scope="module")
def core_trees() -> dict[Path, ast.AST]:
    """The parsed core files that mention the app at all."""
    return independence.core_trees(APP_NAMES)


def test_no_core_module_or_script_imports_the_app(core_trees):
    offenders = independence.core_app_imports(core_trees, APP_PACKAGE)
    assert (
        not offenders
    ), "core imports the Issue Radar app; add a generic seam the app fills instead:\n" + "\n".join(
        offenders
    )


def test_the_strings_naming_the_app_are_the_pinned_list(core_trees):
    unexpected, found = independence.core_name_strings(core_trees, APP_NAMES, KNOWN_NAME_REFERENCES)
    assert not unexpected, "a core string names the Issue Radar app:\n" + "\n".join(unexpected)
    assert found == KNOWN_NAME_REFERENCES, (
        "a pinned reference is gone; delete its row from KNOWN_NAME_REFERENCES: "
        f"{sorted(KNOWN_NAME_REFERENCES - found)}"
    )


def test_the_wheel_ships_no_copy_of_the_app():
    """The package directory is gone, so a builtin lookup cannot resolve it."""
    import kiro_crew.apps.builtins as builtins_pkg

    assert not (Path(builtins_pkg.__file__).parent / "issue_radar" / "app.json").exists()
    assert "issue_radar" not in builtins_pkg.BUILTIN_NAMES


@pytest.mark.parametrize(
    ("source", "importer", "is_package"),
    [
        ("import kiro_crew.apps.builtins.issue_radar.backend.routes", "kiro_crew.x", False),
        (
            "from kiro_crew.apps.builtins.issue_radar.backend import crew_store",
            "kiro_crew.x",
            False,
        ),
        ("from kiro_crew.apps.builtins import issue_radar", "kiro_crew.x", False),
        ("from ..apps.builtins.issue_radar.backend import store", "kiro_crew.dashboard.y", False),
        ("from .builtins.issue_radar.backend import routes", "kiro_crew.apps.y", False),
        ("from .builtins import issue_radar", "kiro_crew.apps", True),
        (
            "import importlib\n"
            "importlib.import_module('kiro_crew.apps.builtins.issue_radar.backend.crew_runtime')",
            "kiro_crew.x",
            False,
        ),
        ("__import__('kiro_crew.apps.builtins.issue_radar')", "kiro_crew.x", False),
        (
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n"
            "    from kiro_crew.apps.builtins.issue_radar.backend import crew_store",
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
        "import kiro_crew.apps.builtins.issue_radar_other",
    ],
)
def test_the_scan_leaves_other_imports_alone(source):
    assert not independence.app_imports(ast.parse(source), APP_PACKAGE, "kiro_crew.x", False)


def test_the_string_scan_skips_docstrings_but_not_routes_tools_or_paths():
    tree = ast.parse(
        '"""Mentions issue-radar in prose."""\n'
        "# the issue_radar crew tools\n"
        'TOOL = "issue_radar_crew_read"\n'
        'ROUTE = f"/api/apps/issue-radar/{leaf}"\n'
        'FILE = ("apps", "builtins", "issue_radar", "backend")\n'
    )
    assert sorted(independence.name_strings(tree, APP_NAMES)) == [
        (3, "issue_radar_crew_read"),
        (4, "/api/apps/issue-radar/"),
        (5, "issue_radar"),
    ]
