"""GATE: Kiro Crew core does not depend on the Research Lab (``auto-research``) app's code.

Research Lab ships no wheel copy: its backend and dashboard page run from its own
repository at the commit its adoption pin names, so nothing in core Python may import
it or name it. The one core decision that depends on the app, whether the autonudge
stop of a legacy loop keeps a tombstone, asks the generic ``stopped_loop_tombstone``
seam in :mod:`kiro_crew.apps.seams`, and the adopted tree registers the provider
(app-kit-platform.md § 30). Core's own ``kirocrew-research`` service agent, which the
app's campaign worker runs as, is not the app and stays. The scans are the shared ones
in ``test/core_app_independence.py``.

Two properties are pinned:

1. **No core module or script imports the app.** Every module under
   ``src/kiro_crew`` outside ``apps/builtins/``, and every script under
   ``scripts/``, is parsed. ``import``, ``from ... import`` (relative ones
   resolved), ``from kiro_crew.apps.builtins import auto_research``,
   ``importlib.import_module`` and ``__import__`` with a literal name are all in
   scope, and the probes below fail if any of those forms stops being caught.
2. **No core string names the app.** A path built from ``"auto_research"``, or a
   lookup keyed on the app id ``"auto-research"``, reaches the app as surely as an
   import does. Docstrings are prose and are not read. The strings kept on purpose are
   the one stated exception below, and a new one fails here.

If this goes red because core reached for the app, add a generic, app-keyed seam
the app fills instead. Do not add an exemption.
"""

from __future__ import annotations

import ast
from pathlib import Path

import core_app_independence as independence
import pytest

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_core_auto_research_decoupling")

APP_PACKAGE = "kiro_crew.apps.builtins.auto_research"
#: The package directory name and the app id: every spelling that addresses the app.
APP_NAMES = ("auto_research", "auto-research")

#: (path relative to ``src/kiro_crew``, or to the repo root for a script, the
#: literal): the strings core keeps on purpose. One stated exception: core's own move of
#: the campaigns database out of the place an earlier built-in kept it beside
#: ``app.json`` (``research_lab_state``), and the row key binding that move to the app in
#: the adoption machinery's table ``apps/legacy_state_moves``, so adoption runs it on the
#: former built-in's provenance. A layout core itself created, not a capability the app
#: asks for (app-kit-platform.md § 33, "A legacy state move holds the swap"); both go
#: once no supported upgrade path can still hold that layout.
KNOWN_NAME_REFERENCES: frozenset[tuple[str, str]] = frozenset(
    {
        ("research_lab_state.py", "auto-research"),
        ("apps/legacy_state_moves.py", "auto-research"),
    }
)


@pytest.fixture(scope="module")
def core_trees() -> dict[Path, ast.AST]:
    """The parsed core files that mention the app at all."""
    return independence.core_trees(APP_NAMES)


def test_no_core_module_or_script_imports_the_app(core_trees):
    offenders = independence.core_app_imports(core_trees, APP_PACKAGE)
    hint = "core imports the Research Lab app; add a generic seam the app fills instead:\n"
    assert not offenders, hint + "\n".join(offenders)


def test_no_core_string_names_the_app(core_trees):
    unexpected, found = independence.core_name_strings(core_trees, APP_NAMES, KNOWN_NAME_REFERENCES)
    assert not unexpected, "a core string names the Research Lab app:\n" + "\n".join(unexpected)
    assert found == KNOWN_NAME_REFERENCES


def test_the_wheel_ships_no_copy_of_the_app():
    """The package directory is gone, so a builtin lookup cannot resolve it."""
    import kiro_crew.apps.builtins as builtins_pkg

    assert not (Path(builtins_pkg.__file__).parent / "auto_research" / "app.json").exists()
    assert "auto_research" not in builtins_pkg.BUILTIN_NAMES


@pytest.mark.parametrize(
    ("source", "importer", "is_package"),
    [
        (
            "from kiro_crew.apps.builtins.auto_research.session_keys import is_owned_research_slot",
            "kiro_crew.dashboard.x",
            False,
        ),
        ("import kiro_crew.apps.builtins.auto_research.handlers", "kiro_crew.x", False),
        ("from kiro_crew.apps.builtins import auto_research", "kiro_crew.x", False),
        ("from ..apps.builtins.auto_research import session_keys", "kiro_crew.dashboard.y", False),
        ("from .builtins.auto_research import session_keys", "kiro_crew.apps.y", False),
        ("from .builtins import auto_research", "kiro_crew.apps", True),
        (
            "import importlib\n"
            "importlib.import_module('kiro_crew.apps.builtins.auto_research.session_keys')",
            "kiro_crew.x",
            False,
        ),
        ("__import__('kiro_crew.apps.builtins.auto_research')", "kiro_crew.x", False),
        (
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n"
            "    from kiro_crew.apps.builtins.auto_research.session_keys import (\n"
            "        is_owned_research_slot,\n"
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
        "import kiro_crew.apps.builtins.auto_research_other",
    ],
)
def test_the_scan_leaves_other_imports_alone(source):
    assert not independence.app_imports(ast.parse(source), APP_PACKAGE, "kiro_crew.x", False)


def test_the_string_scan_skips_docstrings_but_not_paths_or_ids():
    tree = ast.parse(
        '"""Mentions auto_research in prose."""\n'
        'KEYS = ("apps", "builtins", "auto_research", "session_keys.py")\n'
        'APP = "auto-research"\n'
    )
    assert sorted(independence.name_strings(tree, APP_NAMES)) == [
        (2, "auto_research"),
        (3, "auto-research"),
    ]
