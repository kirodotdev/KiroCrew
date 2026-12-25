"""Helpers the WSL Windows profile tests share; a module that imports the fixture runs under it."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew.security import paths as security_paths


@pytest.fixture(autouse=True)
def _path_gate_defaults(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The path gate's settings from the environment at their defaults, whatever the host set.

    The target sets' longest expiry and cost ratio are read at import
    (``KIROCREW_PATH_GATE_TTL_MAX_SECS``, ``KIROCREW_PATH_GATE_TTL_COST_RATIO``), and the roots
    a set is anchored on at each check: a harness home there with a linked credential would
    pin the sets' expiry. The suite already points ``XDG_CONFIG_HOME`` at a temporary folder.
    A test that needs another value sets it after this.
    """
    _floor_monkeypatch.setattr(  # flake-ok: the shipped default, in place of the host's setting
        security_paths, "_HOME_TARGETS_TTL_MAX_SECS", security_paths._TTL_MAX_SECS_DEFAULT
    )
    _floor_monkeypatch.setattr(
        security_paths, "_HOME_TARGETS_TTL_COST_RATIO", security_paths._TTL_COST_RATIO_DEFAULT
    )
    for name in (*security_paths._ADAPTER_ROOT_ENVS, "KIROCREW_OS_HOME"):
        if name != "XDG_CONFIG_HOME":
            _floor_monkeypatch.delenv(name, raising=False)


def _dev(path: Path) -> str:
    """The ``MAJOR:MINOR`` a mount table records for the device *path* is on."""
    st = os.stat(path)
    return f"{os.major(st.st_dev)}:{os.minor(st.st_dev)}"
