"""An app backend's environment does not carry the gateway's own packages.

A backend that starts a Python program of its own (an MCP server in another
virtualenv) passes its ``PYTHONPATH`` on. An entry naming the gateway's package
directories would make that program import the gateway's packages first.
"""

from __future__ import annotations

import os
import site
import sysconfig

import pytest
from app_backend_helpers import app_env_fixture  # noqa: F401
from app_backend_helpers import _make_app_with_backend

from kiro_crew.apps.interpreter import app_deps_dir
from kiro_crew.apps.manager import app_dir, install_app
from kiro_crew.apps.registry_pipeline import subprocess_env


def _site() -> str:
    return sysconfig.get_paths()["purelib"]


def test_gateway_site_packages_entry_is_removed_and_others_kept(tmp_path):
    own = tmp_path / "operator-lib"
    deps = tmp_path / "app-deps"
    own.mkdir()
    deps.mkdir()
    env = {"PYTHONPATH": os.pathsep.join([str(deps), _site(), str(own)])}

    subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path))

    assert env["PYTHONPATH"] == os.pathsep.join([str(deps), str(own)])


def test_pythonpath_dropped_when_only_gateway_site_packages(tmp_path):
    env = {"PYTHONPATH": _site(), "PATH": "/usr/bin"}

    subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path))

    assert "PYTHONPATH" not in env
    assert env["PATH"] == "/usr/bin"


def test_env_without_pythonpath_is_unchanged(tmp_path):
    env = {"PATH": "/usr/bin"}

    assert subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path)) == {
        "PATH": "/usr/bin"
    }


def test_an_empty_pythonpath_is_left_empty(tmp_path):
    env = {"PYTHONPATH": ""}

    subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path))

    assert env == {"PYTHONPATH": ""}


def test_relative_entries_use_backend_cwd_and_empty_entries_keep_their_order(tmp_path, monkeypatch):
    cwd = tmp_path / "backend"
    gateway = cwd / "gateway-site"
    gateway.mkdir(parents=True)
    monkeypatch.setattr(subprocess_env, "_gateway_site_dirs", lambda: [str(gateway)])
    env = {"PYTHONPATH": os.pathsep.join(["", "gateway-site", "operator-lib", ""])}

    subprocess_env.without_gateway_site_pythonpath(env, str(cwd))

    assert env["PYTHONPATH"] == os.pathsep.join(["", "operator-lib", ""])


def test_a_sole_empty_component_is_serialized_as_backend_cwd(tmp_path, monkeypatch):
    cwd = tmp_path / "backend"
    gateway = cwd / "gateway-site"
    gateway.mkdir(parents=True)
    monkeypatch.setattr(subprocess_env, "_gateway_site_dirs", lambda: [str(gateway)])
    env = {"PYTHONPATH": os.pathsep.join(["", "gateway-site"])}

    subprocess_env.without_gateway_site_pythonpath(env, str(cwd))

    assert env["PYTHONPATH"] == os.curdir


def test_running_package_parent_is_removed_but_an_unrelated_user_site_is_kept(
    tmp_path, monkeypatch
):
    purelib = tmp_path / "gateway-purelib"
    package_parent = tmp_path / "gateway-user-site"
    operator_user_site = tmp_path / "operator-user-site"
    for path in (purelib, package_parent, operator_user_site):
        path.mkdir()
    fake_module = package_parent / "kiro_crew/apps/registry_pipeline/subprocess_env.py"
    monkeypatch.setattr(subprocess_env, "__file__", str(fake_module))
    monkeypatch.setattr(
        sysconfig,
        "get_paths",
        lambda: {"purelib": str(purelib), "platlib": str(purelib)},
    )
    env = {"PYTHONPATH": os.pathsep.join([str(package_parent), str(operator_user_site)])}

    subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path))

    assert env["PYTHONPATH"] == str(operator_user_site)


def test_existing_case_variant_is_removed_by_filesystem_identity(tmp_path, monkeypatch):
    gateway = tmp_path / "Site-Packages"
    gateway.mkdir()
    case_variant = tmp_path / "site-packages"
    if not case_variant.exists():
        pytest.skip("temporary filesystem is case-sensitive")
    monkeypatch.setattr(subprocess_env, "_gateway_site_dirs", lambda: [str(gateway)])
    env = {"PYTHONPATH": str(case_variant)}

    subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path))

    assert "PYTHONPATH" not in env


def test_a_symlink_to_gateway_site_packages_is_also_removed(tmp_path):
    link = tmp_path / "site-link"
    try:
        link.symlink_to(_site(), target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    env = {"PYTHONPATH": str(link)}

    subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path))

    assert "PYTHONPATH" not in env


def test_interpreter_prefix_reported_by_site_is_not_a_gateway_package_dir(tmp_path, monkeypatch):
    prefix = tmp_path / "python-prefix"
    purelib = prefix / "Lib/site-packages"
    purelib.mkdir(parents=True)
    monkeypatch.setattr(site, "getsitepackages", lambda: [str(prefix)])
    monkeypatch.setattr(
        sysconfig,
        "get_paths",
        lambda: {"purelib": str(purelib), "platlib": str(purelib)},
    )
    env = {"PYTHONPATH": str(prefix)}

    subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path))

    assert env["PYTHONPATH"] == str(prefix)


def test_backend_filters_after_cwd_choice_before_provisioned_deps(tmp_path, app_env, monkeypatch):
    from kiro_crew.apps import backend

    name = "pythonpath-order"
    source = _make_app_with_backend(tmp_path, name=name)
    (source / "requirements.txt").write_text("example==1\n", encoding="utf-8")
    install_app(source)
    root = app_dir(name)
    deps = app_deps_dir(root)
    deps.mkdir()
    events: list[str] = []
    captured: dict[str, object] = {}

    monkeypatch.setenv("PYTHONPATH", "gateway-site")
    monkeypatch.setattr(backend, "provision_app_deps", lambda *_args: "")
    monkeypatch.setattr(backend, "_deps_tree_stamp_current", lambda *_args: True)
    monkeypatch.setattr(backend, "resolve_app_python", lambda _root: "/fake/python")

    def _filter(env, cwd):
        assert cwd == str(root)
        assert env["PYTHONPATH"] == "gateway-site"
        events.append("filtered")
        env["PYTHONPATH"] = "operator-lib"
        return env

    def _abi_matched(_root, _command):
        assert events == ["filtered"]
        events.append("deps")
        return True

    def _popen(*_args, **kwargs):
        events.append("spawn")
        captured["cwd"] = kwargs["cwd"]
        captured["env"] = dict(kwargs["env"])
        raise OSError("stop before spawning")

    monkeypatch.setattr(backend, "without_gateway_site_pythonpath", _filter)
    monkeypatch.setattr(backend, "path_command_is_abi_matched", _abi_matched)
    monkeypatch.setattr(backend, "wrap_argv", lambda argv, **_kwargs: (list(argv), None))
    monkeypatch.setattr(backend, "popen_limited", _popen)

    assert backend.start_app_backend(name) is None
    assert events == ["filtered", "deps", "spawn"]
    assert captured["cwd"] == str(root)
    child_env = captured["env"]
    assert isinstance(child_env, dict)
    assert child_env["PYTHONPATH"] == f"{deps}{os.pathsep}operator-lib"
