"""``ensure_kirocrew_on_path`` judges the user's PATH, not the crew home's ``kirocrew-bin``.

``env.augmented_path`` lists ``<crew home>/kirocrew-bin`` first on every agent PATH, so a
gateway a Bot restarts (``kirocrew restart`` from its shell) inherits that directory. Its
only entry is this install's own launcher, and no terminal PATH holds it. A gateway
start's "already reachable on PATH" and "another install owns the name" checks leave it
out, so a missing or dangling ``~/.local/bin/kirocrew`` is still created or repaired.
``kirocrew setup`` (``claim_existing=True``) keeps the plain lookup.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

import kiro_crew.agent as agent_mod
from kiro_crew.env_own_kirocrew import OWN_KIROCREW_DIR
from kiro_crew.env_own_kirocrew_posix import posix_forwarder

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the ~/.local/bin shim is POSIX only (Windows returns early)"
)


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def started_from_an_agent_shell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    # An ordinary clone's marker stops the linked-worktree walk here, whatever
    # holds pytest's temp root.
    (tmp_path / ".git").mkdir()
    home = tmp_path / "home"
    crew_home = home / ".kiro" / "crew"
    this_install = _executable(tmp_path / "install" / "bin" / "kirocrew")
    own_dir = crew_home / OWN_KIROCREW_DIR
    own_dir.mkdir(parents=True)
    (own_dir / "kirocrew").symlink_to(this_install)  # what the last gateway start wrote
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True)
    other = tmp_path / "usr-bin"
    other.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew_home))
    monkeypatch.setattr(agent_mod, "_resolve_kirocrew_bin", lambda: str(this_install))
    monkeypatch.setattr(agent_mod, "_through_stable_link", lambda p: p)
    # An agent shell's PATH: the crew home's own directory first, then the rest.
    monkeypatch.setenv("PATH", os.pathsep.join([str(own_dir), str(local_bin), str(other)]))
    return {"local_bin": local_bin, "this_install": this_install, "tmp": tmp_path, "other": other}


@pytest.mark.parametrize("dangling", [False, True], ids=["missing", "dangling"])
def test_a_gateway_start_creates_or_repairs_the_shim(started_from_an_agent_shell, dangling) -> None:
    host = started_from_an_agent_shell
    link = host["local_bin"] / "kirocrew"
    if dangling:
        link.symlink_to(host["tmp"] / "pruned-tree" / "bin" / "kirocrew")

    assert agent_mod.ensure_kirocrew_on_path(bin_dir=host["local_bin"]) == str(link)
    assert os.path.realpath(link) == os.path.realpath(host["this_install"])


def test_a_managed_tree_behind_its_stable_link_is_not_taken_for_another_install(
    started_from_an_agent_shell, monkeypatch
) -> None:
    """The crew-home link names the running tree; the shim names the stable link.

    Their real paths differ, so counting the crew-home link would read it as a
    working launcher of another install and leave the shim missing.
    """
    host = started_from_an_agent_shell
    stable = _executable(host["tmp"] / "install-current" / "bin" / "kirocrew")
    monkeypatch.setattr(agent_mod, "_through_stable_link", lambda _p: str(stable))
    link = host["local_bin"] / "kirocrew"

    assert agent_mod.ensure_kirocrew_on_path(bin_dir=host["local_bin"]) == str(link)
    assert os.path.realpath(link) == os.path.realpath(stable)


def test_the_own_directory_reached_through_a_linked_home_is_still_left_out(
    started_from_an_agent_shell, monkeypatch
) -> None:
    """The agent PATH may spell the crew home through a link this process does not use."""
    host = started_from_an_agent_shell
    alias = host["tmp"] / "home-alias"
    alias.symlink_to(host["tmp"] / "home")
    aliased_own_dir = alias / ".kiro" / "crew" / OWN_KIROCREW_DIR
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(aliased_own_dir), str(host["local_bin"]), str(host["other"])])
    )
    link = host["local_bin"] / "kirocrew"

    assert agent_mod.ensure_kirocrew_on_path(bin_dir=host["local_bin"]) == str(link)
    assert os.path.realpath(link) == os.path.realpath(host["this_install"])


def test_without_the_own_directory_on_path_the_shim_is_created(
    started_from_an_agent_shell, monkeypatch
) -> None:
    """Control: the same host with a terminal PATH (no crew-home directory)."""
    host = started_from_an_agent_shell
    monkeypatch.setenv("PATH", os.pathsep.join([str(host["local_bin"]), str(host["other"])]))

    assert agent_mod.ensure_kirocrew_on_path(bin_dir=host["local_bin"]) == str(
        host["local_bin"] / "kirocrew"
    )


def test_a_gateway_start_leaves_a_working_foreign_shim(started_from_an_agent_shell) -> None:
    host = started_from_an_agent_shell
    foreign = _executable(host["tmp"] / "other-install" / "bin" / "kirocrew")
    link = host["local_bin"] / "kirocrew"
    link.symlink_to(foreign)

    assert agent_mod.ensure_kirocrew_on_path(bin_dir=host["local_bin"]) is None
    assert os.path.realpath(link) == os.path.realpath(foreign)


@pytest.mark.parametrize("shim", ["missing", "dangling", "foreign"])
def test_setup_from_an_agent_path_keeps_the_plain_lookup(started_from_an_agent_shell, shim) -> None:
    """``kirocrew setup`` run from a Bot's shell never takes the name over: it stops at
    the crew home's own link, so another install's working launcher is left alone."""
    host = started_from_an_agent_shell
    link = host["local_bin"] / "kirocrew"
    if shim == "dangling":
        link.symlink_to(host["tmp"] / "pruned-tree" / "bin" / "kirocrew")
    elif shim == "foreign":
        link.symlink_to(_executable(host["tmp"] / "other-install" / "bin" / "kirocrew"))
    before = os.readlink(link) if shim != "missing" else None

    assert agent_mod.ensure_kirocrew_on_path(bin_dir=host["local_bin"], claim_existing=True) is None
    assert (os.readlink(link) if os.path.islink(link) else None) == before


def test_a_working_launcher_elsewhere_on_path_is_still_left_alone(
    started_from_an_agent_shell,
) -> None:
    """The ownership rule still holds for a real install on the user's PATH."""
    host = started_from_an_agent_shell
    _executable(host["other"] / "kirocrew")

    assert agent_mod.ensure_kirocrew_on_path(bin_dir=host["local_bin"]) is None
    assert not (host["local_bin"] / "kirocrew").exists()
    # The crew home's own link is never touched by this step.
    own_link = Path(os.environ["KIROCREW_HOME"]) / OWN_KIROCREW_DIR / "kirocrew"
    assert os.path.realpath(own_link) == os.path.realpath(host["this_install"])


def test_setup_from_an_agent_path_reads_a_forwarder_entry_as_this_install(
    started_from_an_agent_shell,
) -> None:
    """Where the link check wrote a forwarder, setup still finds this install first."""
    host = started_from_an_agent_shell
    own_link = Path(os.environ["KIROCREW_HOME"]) / OWN_KIROCREW_DIR / "kirocrew"
    own_link.unlink()
    own_link.write_bytes(posix_forwarder(str(host["this_install"])))
    own_link.chmod(0o755)
    link = host["local_bin"] / "kirocrew"
    foreign = _executable(host["tmp"] / "other-install" / "bin" / "kirocrew")
    link.symlink_to(foreign)

    assert agent_mod.ensure_kirocrew_on_path(bin_dir=host["local_bin"], claim_existing=True) is None
    assert os.readlink(link) == str(foreign)
