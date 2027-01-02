"""Where :func:`augmented_path`'s anchor scan finds the system section of a PATH.

An FHS ``PATH`` starts it at ``/usr/bin`` and its siblings; a NixOS ``PATH`` has
none of those, so its system profile starts it instead.
"""

from __future__ import annotations

import os

import pytest

import kiro_crew.env as env_mod
from kiro_crew.env import augmented_path


@pytest.fixture(autouse=True)
def _posix_anchoring(_floor_monkeypatch):
    """Anchoring is POSIX-only; pin it so these tests also run on Windows CI."""
    _floor_monkeypatch.setattr(env_mod.platform_compat, "IS_WINDOWS", False)


def test_nixos_system_profile_starts_the_system_section(tmp_path, monkeypatch) -> None:
    """A NixOS PATH has no ``/usr/bin``: its system profile is the system section.

    ``~/.local/bin`` listed after the profile must not become an anchor that puts
    the mise shims behind the profile; they go ahead of it, as on an FHS distro.
    """
    system = "/run/current-system/sw/bin"
    if not os.path.isabs(system):
        pytest.skip("os.path flavour does not treat the POSIX path as absolute")
    monkeypatch.setattr(os.path, "expanduser", lambda p: str(tmp_path) if p == "~" else p)
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "mise"))
    shims = tmp_path / "mise" / "shims"
    shims.mkdir(parents=True)
    local_bin = os.path.normpath(f"{tmp_path}/.local/bin")
    env_mod._node_all_bin_dirs.cache_clear()
    try:
        dirs = augmented_path(os.pathsep.join([system, local_bin])).split(os.pathsep)
    finally:
        env_mod._node_all_bin_dirs.cache_clear()
    assert dirs.index(str(shims)) < dirs.index(system)


def test_nix_darwin_system_profile_does_not_end_the_anchor_scan(tmp_path, monkeypatch) -> None:
    """A nix-darwin PATH has ``/usr/bin`` too, so that starts its system section.

    ``/usr/local/bin`` between the two stays an anchor, behind the user's Nix profile.
    """
    if not os.path.isabs("/usr/local/bin"):
        pytest.skip("os.path flavour does not treat the POSIX path as absolute")
    monkeypatch.setattr(os.path, "expanduser", lambda p: str(tmp_path) if p == "~" else p)
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "mise"))
    nix_profile_bin = str(tmp_path / ".nix-profile" / "bin")
    base = [nix_profile_bin, "/run/current-system/sw/bin", "/usr/local/bin", "/usr/bin"]
    env_mod._node_all_bin_dirs.cache_clear()
    try:
        dirs = augmented_path(os.pathsep.join(base)).split(os.pathsep)
    finally:
        env_mod._node_all_bin_dirs.cache_clear()
    assert dirs.index(nix_profile_bin) < dirs.index("/usr/local/bin")
