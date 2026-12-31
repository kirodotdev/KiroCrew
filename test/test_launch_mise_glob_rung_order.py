"""The mise-installs rung of the Node adapter ladder picks the newest numbered Node.

``acp.launch._resolve_node_adapter_argv`` globs ``<mise data>/installs/node/*/bin/<adapter>``
when ``mise which`` cannot answer (a launchd or systemd gateway whose PATH has no
``mise``). The rung keeps one hit, and ranks the version folders with
``env._node_version_key``: numbered versions compared by their numbers, highest first,
and an alias folder (``lts-iron``) below every numbered one. The argv then pairs the
adapter with the ``bin/node`` of the same version folder.

Pure path logic on a ``tmp_path`` tree: no process starts and the host's mise is never read.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import launch as launch_mod

_BIN = "claude-agent-acp"
_OVERRIDE_ENV = "KIROCREW_TEST_UNSET_ADAPTER_BIN"

# The argv's ``bin/node`` is taken only when that file is executable, which a
# file with no extension never is on Windows.
pytestmark = pytest.mark.skipif(
    platform_compat.IS_WINDOWS, reason="POSIX executable-resolution semantics only"
)


def _install(installs: Path, version: str, *, adapter: bool = True) -> None:
    """A mise Node install at *version* holding ``node`` and, when *adapter*, the adapter bin."""
    bin_dir = installs / version / "bin"
    bin_dir.mkdir(parents=True)
    files = [("node", "#!/bin/sh\nexit 0\n")]
    if adapter:
        files.append((_BIN, "#!/usr/bin/env node\n"))
    for name, body in files:
        f = bin_dir / name
        f.write_text(body, encoding="utf-8")
        f.chmod(0o755)


@pytest.fixture
def installs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """mise's Node installs folder under *tmp_path*, with every other rung silent."""
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "mise"))
    monkeypatch.delenv(_OVERRIDE_ENV, raising=False)
    # `mise which` cannot answer (daemon PATH) and the augmented PATH is empty.
    monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
    monkeypatch.setattr(client_mod, "augmented_path", lambda base: str(empty))
    path = tmp_path / "mise" / "installs" / "node"
    path.mkdir(parents=True)
    return path


def _resolve() -> list[str]:
    argv, _searched = launch_mod._resolve_node_adapter_argv(
        bin_name=_BIN,
        override_env=_OVERRIDE_ENV,
        vendored_entry=lambda: None,
        package_entry=Path("@agentclientprotocol", _BIN, "dist", "index.js"),
    )
    assert argv, "the mise-installs rung found nothing"
    return argv


def _assert_pair(argv: list[str], installs: Path, version: str) -> None:
    """The argv is ``[<version>/bin/node, <version>/bin/<adapter>]``."""
    folder = (installs / version).resolve()
    assert argv == [str(folder / "bin" / "node"), str(folder / "bin" / _BIN)], argv


@pytest.mark.parametrize(
    ("versions", "want"),
    [
        (("22.9.0", "22.12.0"), "22.12.0"),
        (("20.18.0", "22.9.0", "22.12.0"), "22.12.0"),
        (("22.12.0", "lts-iron"), "22.12.0"),
        (("22.12.0",), "22.12.0"),
        (("lts-iron",), "lts-iron"),
    ],
    ids=["minor-past-nine", "three-versions", "alias-beside-version", "one-version", "only-alias"],
)
def test_mise_rung_picks_the_highest_numbered_node(installs, versions, want):
    for version in versions:
        _install(installs, version)
    _assert_pair(_resolve(), installs, want)


def test_a_newer_install_without_the_adapter_falls_through(installs):
    _install(installs, "22.9.0")
    _install(installs, "22.12.0", adapter=False)
    _assert_pair(_resolve(), installs, "22.9.0")


@pytest.mark.parametrize("shape", ["directory", "broken-symlink"])
def test_a_newer_adapter_entry_that_is_not_a_file_falls_through(installs, tmp_path, shape):
    # The glob yields this entry, so the rung's is-a-file check is what skips it.
    _install(installs, "22.10.0")
    _install(installs, "22.12.0", adapter=False)
    entry = installs / "22.12.0" / "bin" / _BIN
    if shape == "directory":
        entry.mkdir()
    else:
        entry.symlink_to(tmp_path / "gone" / _BIN)
    _assert_pair(_resolve(), installs, "22.10.0")


def test_mise_which_still_outranks_the_installs_glob(installs, monkeypatch):
    _install(installs, "20.18.0")
    _install(installs, "22.12.0")
    answered = installs / "20.18.0" / "bin" / _BIN
    monkeypatch.setattr(client_mod, "_mise_which", lambda tool: str(answered))
    _assert_pair(_resolve(), installs, "20.18.0")
