"""Coverage measures built-in app code that the app module loader runs.

The loader registers a built-in app's hook files as ``_kirocrew_app_<app>.<module>``.
CI measures with package sources (``--cov=kiro_crew``), which coverage.py matches by a
module's ``__name__``, and it caches the decision per file on first sight. So a hook file
the loader ran first on an xdist worker stayed unmeasured there, its later
``kiro_crew.apps.builtins...`` imports included. ``setup.cfg`` lists every built-in app's
loader root as a source package to close that gap; these tests keep the list complete.
"""

from __future__ import annotations

import json
from pathlib import Path

import coverage

from kiro_crew.apps.module_loader import _BUILTINS_DIR, _app_namespace_root

SETUP_CFG = Path(__file__).resolve().parents[1] / "setup.cfg"


def _builtin_app_roots() -> set[str]:
    manifests = sorted(_BUILTINS_DIR.glob("*/app.json"))
    assert manifests, f"no built-in app manifests under {_BUILTINS_DIR}"
    names = {json.loads(path.read_text(encoding="utf-8"))["name"] for path in manifests}
    return {_app_namespace_root(name) for name in names}


def _configured_source_pkgs() -> set[str]:
    config = coverage.Coverage(config_file=str(SETUP_CFG)).config
    return set(config.source_pkgs)


def test_every_builtin_app_loader_root_is_a_coverage_source_package() -> None:
    missing = _builtin_app_roots() - _configured_source_pkgs()
    assert not missing, (
        f"setup.cfg [coverage:run] source_pkgs lacks {sorted(missing)}: code the app "
        "module loader runs for these apps goes unmeasured"
    )


def test_coverage_source_packages_name_only_builtin_apps() -> None:
    stale = _configured_source_pkgs() - _builtin_app_roots()
    assert not stale, f"setup.cfg [coverage:run] source_pkgs names no built-in app: {sorted(stale)}"
