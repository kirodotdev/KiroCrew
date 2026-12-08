"""Coverage measures built-in app code that the app module loader runs.

The loader runs a built-in app's hook files as ``_kirocrew_app_<app>.<module>``, a name
``--cov=kiro_crew`` does not match, so ``setup.cfg`` lists each app's loader root as a
coverage source package. A row left behind when an app is removed measures nothing, so it
is not checked: removing an app does not turn this test red.
"""

from __future__ import annotations

import json
from pathlib import Path

import coverage

from kiro_crew.apps.module_loader import _BUILTINS_DIR, _app_namespace_root

SETUP_CFG = Path(__file__).resolve().parents[1] / "setup.cfg"


def test_every_builtin_app_loader_root_is_a_coverage_source_package() -> None:
    manifests = sorted(_BUILTINS_DIR.glob("*/app.json"))
    assert manifests, f"no built-in app manifests under {_BUILTINS_DIR}"
    roots = {
        _app_namespace_root(json.loads(path.read_text(encoding="utf-8"))["name"])
        for path in manifests
    }
    configured = set(coverage.Coverage(config_file=str(SETUP_CFG)).config.source_pkgs)
    missing = roots - configured
    assert not missing, (
        f"setup.cfg [coverage:run] source_pkgs lacks {sorted(missing)}: code the app "
        "module loader runs for these apps goes unmeasured"
    )
