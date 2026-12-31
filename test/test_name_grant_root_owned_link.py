"""A shadow onto another version of the same program through a root-owned link.

The gateway image keeps the distro's ``/usr/bin/python3`` (3.9, for dnf) and puts
a root-owned ``/usr/local/bin/python3 -> /usr/bin/python3.12`` ahead of it on
``PATH``. Such a name is pinnable by one human approval; every other shadow stays
a hard refusal.
"""

from __future__ import annotations

import os

import pytest
import test_name_grant
from test_name_grant import _program

from kiro_crew import name_grant, platform_compat

#: The hermetic search path and system-directory stand-in the name_grant tests share.
world = test_name_grant.world

pytestmark = pytest.mark.skipif(
    platform_compat.IS_WINDOWS,
    reason="resolution fixtures rely on the POSIX execute bit and a ':'-joined PATH",
)


@pytest.fixture(autouse=True)
def _fresh_pins(_floor_monkeypatch):
    """Each test gets its own pin store, and no pin it takes outlives it."""

    _floor_monkeypatch.setattr(name_grant, "_PINS", type(name_grant._PINS)())


def _local_link(world, monkeypatch, name: str, target: str) -> str:
    """Put ``usr/local/bin/<name> -> target`` first on the search path; return the link."""

    system_dir, _ = world
    local_dir = system_dir.parent / "local" / "bin"
    local_dir.mkdir(parents=True)
    link = local_dir / name
    link.symlink_to(target)
    monkeypatch.setattr(
        name_grant,
        "_agent_search_path",
        lambda: os.pathsep.join([str(local_dir), str(system_dir)]),
    )
    return str(link)


def _gateway_image_layout(world, monkeypatch) -> str:
    # The official gateway image: `/usr/bin/python3 -> python3.9` for dnf, and a
    # root-owned `/usr/local/bin/python3 -> /usr/bin/python3.12` ahead of it.
    system_dir, _ = world
    _program(system_dir, "python3.9")
    (system_dir / "python3").symlink_to("python3.9")
    return _local_link(world, monkeypatch, "python3", _program(system_dir, "python3.12"))


class TestRootOwnedLinkOntoAnotherVersion:
    def test_root_owned_link_to_another_version_is_pinnable(self, world, monkeypatch):
        link = _gateway_image_layout(world, monkeypatch)
        monkeypatch.setattr(platform_compat, "_is_root_owned_path", lambda path: path == link)
        refusal = name_grant.name_grant_refusal("python3 --version")
        # Never silently vouched for: a person's approval has to identify it once.
        assert refusal is not None and refusal.code == name_grant.UNWITNESSED
        name_grant.pin_human_approval("python3 --version")
        assert name_grant.name_grant_refusal("python3 --version") is None
        assert name_grant.name_grant_refusal("python3 -c 'print(1)'") is None

    def test_same_layout_not_root_owned_stays_shadowed(self, world, monkeypatch):
        # The real ownership walk: this test's tree is the test account's own.
        _gateway_image_layout(world, monkeypatch)
        refusal = name_grant.name_grant_refusal("python3 --version")
        assert refusal is not None and refusal.code == name_grant.SHADOWED
        name_grant.pin_human_approval("python3 --version")
        again = name_grant.name_grant_refusal("python3 --version")
        assert again is not None and again.code == name_grant.SHADOWED

    def test_root_owned_link_to_a_non_system_copy_stays_shadowed(self, world, monkeypatch):
        # A root-owned copy outside the trusted directories (a store path, /opt)
        # still shadows, version suffix or not.
        system_dir, _ = world
        _program(system_dir, "python3")
        other = _program(system_dir.parent / "opt" / "bin", "python3.12")
        _local_link(world, monkeypatch, "python3", other)
        monkeypatch.setattr(platform_compat, "_is_root_owned_path", lambda path: True)
        refusal = name_grant.name_grant_refusal("python3 --version")
        assert refusal is not None and refusal.code == name_grant.SHADOWED

    def test_root_owned_link_to_a_different_program_stays_shadowed(self, world, monkeypatch):
        # The read-only policy judges `grep`'s arguments, so a root-owned
        # `grep -> /usr/bin/rg` must never pin: `rg --pre` runs a program.
        system_dir, _ = world
        _program(system_dir, "grep")
        _local_link(world, monkeypatch, "grep", _program(system_dir, "rg"))
        monkeypatch.setattr(platform_compat, "_is_root_owned_path", lambda path: True)
        refusal = name_grant.name_grant_refusal("grep x a.txt")
        assert refusal is not None and refusal.code == name_grant.SHADOWED
        name_grant.pin_human_approval("grep x a.txt")
        again = name_grant.name_grant_refusal("grep --pre=sh x a.txt")
        assert again is not None and again.code == name_grant.SHADOWED
