"""A backend started from the desktop bundle without the app finds the staged KAS engine.

The shell names the staged root (``KIROCREW_BUNDLED_KAS_DIR``) only for the gateway
it spawns. The bundled ``kirocrew.cmd`` a headless Windows host runs, and the
bundle's macOS launcher, reach the same backend with no shell around it, so
``kiro_crew.desktop_kas_root`` names the root from the interpreter's own location.
The entry point's half is pinned in ``test_main_entrypoint_cov80.py``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest

from kiro_crew.acp import kas_bundle
from kiro_crew.constants import BUNDLED_KAS_DIR_ENV

_VERSION = "0.66.33"

# Where each desktop build puts its interpreter under ``backend-dist``
# (packaging/build-desktop.sh: the Windows tree keeps python.exe at its root, the
# POSIX trees keep it in bin/).
_INTERPRETERS = {
    "windows": ("kirocrew-backend", "python.exe"),
    "macos": ("kirocrew-backend-arm64", "bin", "python3.12"),
    "linux": ("kirocrew-backend", "bin", "python3.12"),
}


def _backend_dist(tmp_path: Path, *, staged: bool = True) -> Path:
    dist = tmp_path / "Kiro Crew" / "resources" / "backend-dist"
    (dist / "kas").mkdir(parents=True)
    if staged:
        (dist / "kas" / "BUNDLED-VERSION").write_text(f"{_VERSION}\n", encoding="utf-8")
    return dist


def _stage_engine(root: Path) -> None:
    """The install record and the two files it names, as ``install_bundle`` lays them."""
    home = root / _VERSION
    (home / "bundle").mkdir(parents=True)
    (home / "bundle" / "acp-server.js").write_text("", encoding="utf-8")
    node = home / "node" / ("node.exe" if os.name == "nt" else "node")
    node.parent.mkdir()
    node.write_bytes(b"")
    node.chmod(0o755)
    record = {
        "acp_server": "bundle/acp-server.js",
        "node_bin": f"node/{node.name}",
        "node_version": "v22.23.4",
    }
    (home / kas_bundle.KAS_BUNDLE_INSTALL_RECORD_NAME).write_text(
        json.dumps(record), encoding="utf-8"
    )


@pytest.fixture
def kas_root() -> ModuleType:
    # Imported per test, not at the top: without the module these tests error at
    # setup, and a run of both changed files still reaches the entry point's own
    # assertion (test_main_entrypoint_cov80.py) instead of stopping at collection.
    from kiro_crew import desktop_kas_root

    return desktop_kas_root


@pytest.mark.parametrize("layout", sorted(_INTERPRETERS))
def test_a_bundled_interpreter_names_the_root_staged_beside_it(
    kas_root: ModuleType, tmp_path: Path, layout: str
) -> None:
    dist = _backend_dist(tmp_path)
    exe = dist.joinpath(*_INTERPRETERS[layout])
    env: dict[str, str] = {}
    kas_root.export_staged_kas_root(env, executable=str(exe))
    assert env == {BUNDLED_KAS_DIR_ENV: str(dist / "kas")}


def test_a_root_already_named_wins(kas_root: ModuleType, tmp_path: Path) -> None:
    # The shell's own export, a pod's or an operator's: never replaced.
    dist = _backend_dist(tmp_path)
    env = {BUNDLED_KAS_DIR_ENV: "/elsewhere/kas"}
    kas_root.export_staged_kas_root(env, executable=str(dist.joinpath(*_INTERPRETERS["windows"])))
    assert env == {BUNDLED_KAS_DIR_ENV: "/elsewhere/kas"}


def test_a_blank_value_counts_as_unset(kas_root: ModuleType, tmp_path: Path) -> None:
    # The blank an unbundled shell leaves behind, read the way bundled_kas_root reads it.
    dist = _backend_dist(tmp_path)
    env = {BUNDLED_KAS_DIR_ENV: "   "}
    kas_root.export_staged_kas_root(env, executable=str(dist.joinpath(*_INTERPRETERS["windows"])))
    assert env == {BUNDLED_KAS_DIR_ENV: str(dist / "kas")}


def test_a_build_that_staged_no_engine_names_nothing(kas_root: ModuleType, tmp_path: Path) -> None:
    # BUNDLE_KAS=0: the directory may exist, but the build wrote no BUNDLED-VERSION.
    dist = _backend_dist(tmp_path, staged=False)
    env: dict[str, str] = {}
    kas_root.export_staged_kas_root(env, executable=str(dist.joinpath(*_INTERPRETERS["windows"])))
    assert env == {}


def test_an_interpreter_outside_a_desktop_bundle_names_nothing(
    kas_root: ModuleType, tmp_path: Path
) -> None:
    # A source checkout or a pip install, even one with a "kas" directory nearby.
    (tmp_path / "kas").mkdir()
    (tmp_path / "kas" / "BUNDLED-VERSION").write_text(f"{_VERSION}\n", encoding="utf-8")
    assert kas_root.staged_kas_root(str(tmp_path / "venv" / "Scripts" / "python.exe")) is None
    assert kas_root.staged_kas_root(str(tmp_path / "venv" / "bin" / "python3.12")) is None


def test_an_unknown_interpreter_names_nothing_even_inside_a_bundle(
    kas_root: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A blank sys.executable must not fall back to the working directory, which can
    # sit inside a bundle (a command run from the backend tree).
    dist = _backend_dist(tmp_path)
    (dist / "kirocrew-backend").mkdir()
    monkeypatch.chdir(dist / "kirocrew-backend")
    monkeypatch.setattr(sys, "executable", "")
    assert kas_root.staged_kas_root() is None


def test_this_test_interpreter_is_not_a_desktop_bundle(kas_root: ModuleType) -> None:
    # The default reads sys.executable, which here is a development interpreter.
    assert kas_root.staged_kas_root() is None


def test_the_named_root_is_where_the_engine_lookup_finds_the_apps_copy(
    kas_root: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dist = _backend_dist(tmp_path)
    _stage_engine(dist / "kas")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "empty-home"))
    env: dict[str, str] = {}
    kas_root.export_staged_kas_root(env, executable=str(dist.joinpath(*_INTERPRETERS["windows"])))
    monkeypatch.setenv(BUNDLED_KAS_DIR_ENV, env[BUNDLED_KAS_DIR_ENV])
    found = kas_bundle.installed_bundle(version=_VERSION)
    assert found is not None
    assert found.bundled is True
    assert found.root == dist / "kas" / _VERSION
