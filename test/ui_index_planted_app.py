"""Plant the one packaged app a ``find_ui`` question names, for one test.

``ui_index`` takes an app's name out of a question ("uninstall <app>") for the display
names of the packaged built-in apps it reads from ``apps/builtins`` and of the apps
installed on this host. A test that names a real built-in breaks the day that app
leaves the package, so these tests plant a packaged manifest of their own and point
the reader at it instead. The test's fresh data home records no installed app.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import ui_index

#: A display name no shipped or registry app carries.
PLANTED_APP = "Quill Harbor"


def plant_packaged_app(monkeypatch: pytest.MonkeyPatch, root: Path) -> str:
    """Make :data:`PLANTED_APP` the only packaged app ``find_ui`` knows by name.

    The manifest goes under *root* in the shape ``apps/builtins/<package>/app.json``
    has, and the reader's name cache is cleared, so the real reader parses it. Both
    are restored when the test ends.
    """
    package = root / "planted_app"
    package.mkdir(parents=True)
    manifest = {"name": "planted-app", "displayName": PLANTED_APP}
    (package / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(ui_index, "_BUILTIN_APPS_DIR", root)
    monkeypatch.setattr(ui_index, "_app_names_cache", None)
    return PLANTED_APP
