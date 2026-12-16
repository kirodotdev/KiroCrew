"""GATE: Kiro Crew core does not depend on the Crew Companion (``crew-companion``) app's code.

Crew Companion ships no wheel copy: its backend and dashboard page run from its own
repository at the commit its adoption pin names, so nothing in core Python may import
it or name it. The desktop windows and their main-process code
(``website/src/apps/crew-companion/``, ``website/electron/crew-companion/``) are the
app-kit-platform §9 exception and are held by
``website/electron/test/app-window-host-independence.test.js``, not here. The scans
are the shared ones in ``test/core_app_independence.py``.

Two properties are pinned:

1. **No core module or script imports the app.** Every module under
   ``src/kiro_crew`` outside ``apps/builtins/``, and every script under
   ``scripts/``, is parsed. ``import``, ``from ... import`` (relative ones
   resolved), ``from kiro_crew.apps.builtins import crew_companion``,
   ``importlib.import_module`` and ``__import__`` with a literal name are all in
   scope, and the probes below fail if any of those forms stops being caught.
2. **No core string names the app but the pinned list.** A path built from
   ``"crew-companion"``, or a lookup keyed on the app id, reaches the app as surely
   as an import does. Docstrings are prose and are not read. The strings kept on
   purpose are listed below with their reason, and a new one fails here.

If this goes red because core reached for the app, add a generic, app-keyed seam
the app fills instead. Do not add an exemption.
"""

from __future__ import annotations

import ast
from pathlib import Path

import core_app_independence as independence
import pytest

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_core_crew_companion_decoupling")

APP_PACKAGE = "kiro_crew.apps.builtins.crew_companion"
#: The package directory name and the app id.
APP_NAMES = ("crew_companion", "crew-companion")

#: (path relative to ``src/kiro_crew``, or to the repo root for a script, the
#: literal): the strings core keeps on purpose.
KNOWN_NAME_REFERENCES: frozenset[tuple[str, str]] = frozenset(
    {
        # The gateway's appearance-pack library, which the dashboard's crew avatars
        # use and which the app reaches as ``ctx.appearance_packs``, keeps the same
        # two wire names in every library it serves: the colour file each library
        # directory already holds (renaming it would read every recoloured pack as
        # un-recoloured) and the ``kind`` of an exported bundle, which an import
        # checks. They name the format, not the app's code.
        ("appearance_packs/store.py", "crew-companion-colours.json"),
        ("appearance_packs/transfer.py", "crew-companion-pack"),
    }
)


@pytest.fixture(scope="module")
def core_trees() -> dict[Path, ast.AST]:
    """The parsed core files that mention the app at all."""
    return independence.core_trees(APP_NAMES)


def test_no_core_module_or_script_imports_the_app(core_trees):
    offenders = independence.core_app_imports(core_trees, APP_PACKAGE)
    hint = "core imports the Crew Companion app; add a generic seam the app fills instead:\n"
    assert not offenders, hint + "\n".join(offenders)


def test_the_strings_naming_the_app_are_the_pinned_list(core_trees):
    unexpected, found = independence.core_name_strings(core_trees, APP_NAMES, KNOWN_NAME_REFERENCES)
    assert not unexpected, "a core string names the Crew Companion app:\n" + "\n".join(unexpected)
    assert found == KNOWN_NAME_REFERENCES


def test_the_wheel_ships_no_copy_of_the_app():
    """The package directory is gone, so a builtin lookup cannot resolve it."""
    import kiro_crew.apps.builtins as builtins_pkg

    assert not (Path(builtins_pkg.__file__).parent / "crew_companion" / "app.json").exists()
    assert "crew_companion" not in builtins_pkg.BUILTIN_NAMES


@pytest.mark.parametrize(
    ("source", "importer", "is_package"),
    [
        (
            "from kiro_crew.apps.builtins.crew_companion.hooks import on_startup",
            "kiro_crew.dashboard.x",
            False,
        ),
        ("import kiro_crew.apps.builtins.crew_companion.store", "kiro_crew.x", False),
        ("from kiro_crew.apps.builtins import crew_companion", "kiro_crew.x", False),
        ("from ..apps.builtins.crew_companion import reminders", "kiro_crew.dashboard.y", False),
        ("from .builtins.crew_companion.backend import routes", "kiro_crew.apps.y", False),
        ("from .builtins import crew_companion", "kiro_crew.apps", True),
        (
            "import importlib\n"
            "importlib.import_module('kiro_crew.apps.builtins.crew_companion.store')",
            "kiro_crew.x",
            False,
        ),
        ("__import__('kiro_crew.apps.builtins.crew_companion')", "kiro_crew.x", False),
        (
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n"
            "    from kiro_crew.apps.builtins.crew_companion import store",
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
        "import kiro_crew.apps.builtins.crew_companion_extras",
    ],
)
def test_the_scan_leaves_other_imports_alone(source):
    assert not independence.app_imports(ast.parse(source), APP_PACKAGE, "kiro_crew.x", False)


def test_the_string_scan_skips_docstrings_but_not_ids_or_urls():
    tree = ast.parse(
        '"""Mentions crew-companion in prose."""\n'
        "# the desktop companion (crew-companion)\n"
        '_APPS = ("", "crew-companion")\n'
        'pkg = "kiro_crew.apps.builtins." + "crew_companion"\n'
        'url = f"/api/apps/crew-companion/{name}"\n'
    )
    assert sorted(independence.name_strings(tree, APP_NAMES)) == [
        (3, "crew-companion"),
        (4, "crew_companion"),
        (5, "/api/apps/crew-companion/"),
    ]
