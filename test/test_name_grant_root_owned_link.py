"""A shadow onto another trusted-directory program through a root-owned link.

The gateway image keeps the distro's ``/usr/bin/python3`` (3.9, for dnf) and puts
a root-owned ``/usr/local/bin/python3 -> /usr/bin/python3.12`` ahead of it on
``PATH``. Such a name is pinnable by one human approval; every other shadow stays
a hard refusal.
"""

from __future__ import annotations

import os

import pytest
from test_name_grant import _program, world  # noqa: F401

from kiro_crew import name_grant, platform_compat

pytestmark = pytest.mark.skipif(
    platform_compat.IS_WINDOWS,
    reason="resolution fixtures rely on the POSIX execute bit and a ':'-joined PATH",
)


class TestRootOwnedLinkOntoAnotherSystemProgram:
    def _gateway_image_layout(self, world, monkeypatch):
        # The official gateway image: `/usr/bin/python3 -> python3.9` for
        # dnf, and a root-owned `/usr/local/bin/python3 -> /usr/bin/python3.12`
        # ahead of it on PATH.
        system_dir, _ = world
        local_dir = system_dir.parent / "local" / "bin"
        local_dir.mkdir(parents=True)
        _program(system_dir, "python3.9")
        (system_dir / "python3").symlink_to("python3.9")
        current = _program(system_dir, "python3.12")
        (local_dir / "python3").symlink_to(current)
        monkeypatch.setattr(
            name_grant,
            "_agent_search_path",
            lambda: os.pathsep.join([str(local_dir), str(system_dir)]),
        )
        return local_dir, current

    def test_root_owned_link_to_another_system_program_is_pinnable(self, world, monkeypatch):
        local_dir, _ = self._gateway_image_layout(world, monkeypatch)
        monkeypatch.setattr(
            platform_compat,
            "_is_root_owned_path",
            lambda path: path == str(local_dir / "python3"),
        )
        refusal = name_grant.name_grant_refusal("python3 --version")
        # Never silently vouched for: a person's approval has to identify it once.
        assert refusal is not None and refusal.code == name_grant.UNWITNESSED
        name_grant.pin_human_approval("python3 --version")
        assert name_grant.name_grant_refusal("python3 --version") is None
        assert name_grant.name_grant_refusal("python3 -c 'print(1)'") is None

    def test_same_layout_not_root_owned_stays_shadowed(self, world, monkeypatch):
        # The real ownership walk: this test's tree is the test account's own.
        self._gateway_image_layout(world, monkeypatch)
        refusal = name_grant.name_grant_refusal("python3 --version")
        assert refusal is not None and refusal.code == name_grant.SHADOWED
        name_grant.pin_human_approval("python3 --version")
        again = name_grant.name_grant_refusal("python3 --version")
        assert again is not None and again.code == name_grant.SHADOWED

    def test_root_owned_link_to_a_non_system_file_stays_shadowed(self, world, monkeypatch):
        # Root ownership only admits a link onto ANOTHER trusted-directory program;
        # a root-owned copy elsewhere (a store path, /opt) still shadows.
        system_dir, _ = world
        local_dir = system_dir.parent / "local" / "bin"
        _program(system_dir, "head")
        other = _program(system_dir.parent / "opt" / "bin", "head")
        local_dir.mkdir(parents=True)
        (local_dir / "head").symlink_to(other)
        monkeypatch.setattr(
            name_grant,
            "_agent_search_path",
            lambda: os.pathsep.join([str(local_dir), str(system_dir)]),
        )
        monkeypatch.setattr(platform_compat, "_is_root_owned_path", lambda path: True)
        refusal = name_grant.name_grant_refusal("head -5 /etc/hosts")
        assert refusal is not None and refusal.code == name_grant.SHADOWED

    def test_root_owned_link_to_a_system_dispatcher_is_refused(self, world, monkeypatch):
        system_dir, _ = world
        local_dir = system_dir.parent / "local" / "bin"
        _program(system_dir, "head")
        env = _program(system_dir, "env")
        local_dir.mkdir(parents=True)
        (local_dir / "head").symlink_to(env)
        monkeypatch.setattr(
            name_grant,
            "_agent_search_path",
            lambda: os.pathsep.join([str(local_dir), str(system_dir)]),
        )
        monkeypatch.setattr(platform_compat, "_is_root_owned_path", lambda path: True)
        refusal = name_grant.name_grant_refusal("head -5 /etc/hosts")
        assert refusal is not None and refusal.code == name_grant.DISPATCHER
