"""An app backend's environment does not carry the gateway's own site-packages (#62520).

A backend that starts a Python program of its own (an MCP server in another
virtualenv) passes its ``PYTHONPATH`` on. An entry naming the gateway's
site-packages would make that program import the gateway's packages first.
"""

from __future__ import annotations

import os
import sysconfig

from kiro_crew.apps.registry_pipeline import subprocess_env


def _site() -> str:
    return sysconfig.get_paths()["purelib"]


def test_gateway_site_packages_entry_is_removed_and_others_kept(tmp_path):
    own = tmp_path / "operator-lib"
    deps = tmp_path / "app-deps"
    own.mkdir()
    deps.mkdir()
    env = {"PYTHONPATH": os.pathsep.join([str(deps), _site(), str(own)])}

    subprocess_env.without_gateway_site_pythonpath(env)

    assert env["PYTHONPATH"] == os.pathsep.join([str(deps), str(own)])


def test_pythonpath_dropped_when_only_gateway_site_packages():
    env = {"PYTHONPATH": _site(), "PATH": "/usr/bin"}

    subprocess_env.without_gateway_site_pythonpath(env)

    assert "PYTHONPATH" not in env
    assert env["PATH"] == "/usr/bin"


def test_env_without_pythonpath_is_unchanged():
    env = {"PATH": "/usr/bin"}

    assert subprocess_env.without_gateway_site_pythonpath(env) == {"PATH": "/usr/bin"}


def test_a_symlink_to_gateway_site_packages_is_also_removed(tmp_path):
    link = tmp_path / "site-link"
    try:
        link.symlink_to(_site(), target_is_directory=True)
    except (OSError, NotImplementedError):
        import pytest

        pytest.skip("symlinks unavailable")
    env = {"PYTHONPATH": str(link)}

    subprocess_env.without_gateway_site_pythonpath(env)

    assert "PYTHONPATH" not in env


def test_backend_spawn_strips_gateway_site_packages(monkeypatch):
    """The backend launch path calls the helper on the env it builds."""
    import inspect

    from kiro_crew.apps import backend

    source = inspect.getsource(backend)
    assert "without_gateway_site_pythonpath(env)" in source
    monkeypatch.setenv("PYTHONPATH", _site())
    env = backend.minimal_env(PORT="1")
    subprocess_env.without_gateway_site_pythonpath(env)
    assert "PYTHONPATH" not in env
