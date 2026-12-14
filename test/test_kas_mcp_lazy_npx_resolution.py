"""The launcher's ``npx`` shortcut answers as ``npx`` itself would, or not at all.

``npx -y PKG@VERSION`` started in a folder takes the package from that folder's
project tree first, then from a global install, and only then from its ``_npx``
cache; a name alone or a tag is checked against the registry on every run. The
shortcut runs the cached bin only when none of those would answer otherwise, and
leaves every other case to the real ``npx``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kiro_crew import kas_mcp_lazy

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the direct start is POSIX only")

SPEC = "@x/srv@1.2.0"


def _bin(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)


@pytest.fixture
def cached(tmp_path: Path) -> tuple[dict[str, str], Path, str]:
    """An ``_npx`` install of ``SPEC`` (bin ``mcp-srv``), an empty home and a work folder."""
    install = tmp_path / "home" / ".npm" / "_npx" / "abc"
    install.mkdir(parents=True)
    (install / "package.json").write_text(json.dumps({"_npx": {"packages": [SPEC]}}))
    pkg = install / "node_modules" / "@x" / "srv"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text(json.dumps({"bin": {"mcp-srv": "index.js"}}))
    _bin(install / "node_modules" / ".bin" / "mcp-srv")
    work = tmp_path / "project" / "sub"
    work.mkdir(parents=True)
    env = {"HOME": str(tmp_path / "home")}
    return env, work, str(install / "node_modules" / ".bin" / "mcp-srv")


def _direct(env: dict[str, str], work: Path, spec: str = SPEC) -> list[str] | None:
    got = kas_mcp_lazy.direct_command(["npx", "-y", spec], env, str(work))
    return None if got is None else got[0]


def test_with_nothing_else_in_the_way_the_cached_bin_runs(cached) -> None:
    env, work, cached_bin = cached
    assert _direct(env, work) == [cached_bin]
    assert _direct(env, work, "@x/srv@^1") is None  # another spec, another install


@pytest.mark.parametrize("spec", ["@x/srv", "@x/srv@latest", "@x/srv@next"])
def test_a_name_alone_or_a_tag_runs_npx(cached, spec) -> None:
    env, work, _ = cached
    install = Path(env["HOME"]) / ".npm" / "_npx" / "abc"
    (install / "package.json").write_text(json.dumps({"_npx": {"packages": [spec]}}))
    assert _direct(env, work, spec) is None


@pytest.mark.parametrize(
    "place",
    [
        "project/node_modules/@x/srv",  # installed in the project, above the start folder
        "project/sub/node_modules/@x/srv",  # installed in the start folder itself
        f"project/node_modules/.bin/{SPEC}",  # a bin of that very name in the tree
    ],
)
def test_a_package_in_the_project_tree_runs_npx(cached, tmp_path, place) -> None:
    env, work, _ = cached
    target = tmp_path / place
    target.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir() if "/.bin/" not in place else _bin(target)
    assert _direct(env, work) is None


def test_a_project_whose_own_bin_has_that_name_runs_npx(cached, tmp_path) -> None:
    env, work, _ = cached
    (tmp_path / "project" / "package.json").write_text(json.dumps({"bin": {SPEC: "x.js"}}))
    assert _direct(env, work) is None


def test_a_global_install_runs_npx(cached, tmp_path) -> None:
    env, work, _ = cached
    prefix = tmp_path / "global"
    (prefix / "lib" / "node_modules" / "@x" / "srv").mkdir(parents=True)
    assert _direct({**env, "NPM_CONFIG_PREFIX": str(prefix)}, work) is None
    launcher_bin = tmp_path / "node" / "bin"
    _bin(launcher_bin / "npx")
    assert _direct({**env, "PATH": str(launcher_bin)}, work) is not None
    # npm's default prefix, the folder above the bin dir it runs from, holds it.
    (tmp_path / "node" / "lib" / "node_modules" / "@x" / "srv").mkdir(parents=True)
    assert _direct({**env, "PATH": str(launcher_bin)}, work) is None


@pytest.mark.parametrize(
    "npmrc, key, moves",
    [
        ("project/.npmrc", "cache", True),
        ("home/.npmrc", "prefix", True),
        ("home/.npmrc", "registry", False),
    ],
)
def test_an_npmrc_that_moves_the_cache_or_the_prefix_runs_npx(
    cached, tmp_path, npmrc, key, moves
) -> None:
    env, work, cached_bin = cached
    (tmp_path / npmrc).write_text(f"{key}={tmp_path / 'elsewhere'}\n")
    assert _direct(env, work) == (None if moves else [cached_bin])


def test_the_server_start_asks_with_the_folder_the_server_runs_in(tmp_path, monkeypatch):
    seen: list[str] = []

    def direct(argv, env, cwd):
        seen.append(cwd)
        return None

    monkeypatch.setattr(kas_mcp_lazy, "direct_command", direct)
    monkeypatch.chdir(tmp_path)
    backend = kas_mcp_lazy._Backend(["true"])
    backend.proc.wait()
    assert seen == [os.getcwd()]
