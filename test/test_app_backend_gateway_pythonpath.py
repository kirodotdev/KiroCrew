"""An app backend removes only redundant interpreter site directories.

A backend that starts a Python program of its own (an MCP server in another
virtualenv) passes its ``PYTHONPATH`` on. Only entries the backend interpreter
already receives with its user site disabled are safe to remove.
"""

from __future__ import annotations

import os
import site
import sys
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


def test_source_checkout_src_dir_is_kept(tmp_path, monkeypatch):
    interpreter = tmp_path / "python"
    purelib = interpreter / "site-packages"
    source_root = tmp_path / "checkout/src"
    purelib.mkdir(parents=True)
    (source_root / "kiro_crew/apps/registry_pipeline").mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(interpreter))
    monkeypatch.setattr(sys, "base_prefix", str(interpreter))
    monkeypatch.setattr(
        subprocess_env,
        "__file__",
        str(source_root / "kiro_crew/apps/registry_pipeline/subprocess_env.py"),
    )
    monkeypatch.setattr(
        sysconfig,
        "get_paths",
        lambda: {"purelib": str(purelib), "platlib": str(purelib)},
    )
    env = {"PYTHONPATH": str(source_root)}

    subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path))

    assert env["PYTHONPATH"] == str(source_root)


def test_user_site_dir_is_kept(tmp_path, monkeypatch):
    interpreter = tmp_path / "python"
    purelib = interpreter / "site-packages"
    user_site = tmp_path / "user-site"
    purelib.mkdir(parents=True)
    user_site.mkdir()
    monkeypatch.setattr(sys, "prefix", str(interpreter))
    monkeypatch.setattr(sys, "base_prefix", str(interpreter))
    monkeypatch.setattr(site, "getusersitepackages", lambda: str(user_site))
    monkeypatch.setattr(
        sysconfig,
        "get_paths",
        lambda: {"purelib": str(purelib), "platlib": str(purelib)},
    )
    env = {"PYTHONPATH": str(user_site)}

    subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path))

    assert env["PYTHONPATH"] == str(user_site)


@pytest.mark.parametrize(("include_system_site", "removed"), [("TrUe", True), ("FALSE", False)])
def test_venv_base_site_follows_include_system_site_packages(
    tmp_path, monkeypatch, include_system_site, removed
):
    venv = tmp_path / "venv"
    venv_site = venv / "site-packages"
    base = tmp_path / "base"
    base_exec = tmp_path / "base-exec"
    base_site = base / "site-packages"
    venv_site.mkdir(parents=True)
    base_site.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(
        f"Include-System-Site-Packages = {include_system_site}\n", encoding="utf-8"
    )
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", str(base))
    monkeypatch.setattr(sys, "base_exec_prefix", str(base_exec))
    monkeypatch.setattr(site, "getsitepackages", lambda *_args, **_kwargs: [])

    def _paths(*, vars=None):
        if vars is None:
            return {"purelib": str(venv_site), "platlib": str(venv_site)}
        assert vars == {"base": str(base), "platbase": str(base_exec)}
        return {"purelib": str(base_site), "platlib": str(base_site)}

    monkeypatch.setattr(sysconfig, "get_paths", _paths)
    env = {"PYTHONPATH": str(base_site)}

    subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path))

    if removed:
        assert "PYTHONPATH" not in env
    else:
        assert env["PYTHONPATH"] == str(base_site)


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
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "exec_prefix", str(prefix))
    monkeypatch.setattr(sys, "base_prefix", str(prefix))
    monkeypatch.setattr(sys, "base_exec_prefix", str(prefix))
    monkeypatch.setattr(site, "getsitepackages", lambda *_args, **_kwargs: [str(prefix)])
    monkeypatch.setattr(
        sysconfig,
        "get_paths",
        lambda **_kwargs: {"purelib": str(purelib), "platlib": str(purelib)},
    )
    env = {"PYTHONPATH": str(prefix)}

    subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path))

    assert env["PYTHONPATH"] == str(prefix)


@pytest.mark.parametrize("include_system_site", [True, False])
def test_dist_packages_follows_include_system_site_packages(
    tmp_path, monkeypatch, include_system_site
):
    venv = tmp_path / "venv"
    venv_site = venv / "site-packages"
    base = tmp_path / "base"
    base_exec = tmp_path / "base-exec"
    base_site = base / "site-packages"
    dist_packages = base / "lib/python3/dist-packages"
    venv_site.mkdir(parents=True)
    base_site.mkdir(parents=True)
    base_exec.mkdir()
    dist_packages.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(
        f"include-system-site-packages = {'true' if include_system_site else 'false'}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "exec_prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", str(base))
    monkeypatch.setattr(sys, "base_exec_prefix", str(base_exec))

    def _paths(*, vars=None):
        if vars is None:
            return {"purelib": str(venv_site), "platlib": str(venv_site)}
        assert vars == {"base": str(base), "platbase": str(base_exec)}
        return {"purelib": str(base_site), "platlib": str(base_site)}

    def _system_sites(prefixes=None):
        assert prefixes == [str(base), str(base_exec)]
        return [str(base), str(dist_packages)]

    monkeypatch.setattr(sysconfig, "get_paths", _paths)
    monkeypatch.setattr(site, "getsitepackages", _system_sites)
    env = {"PYTHONPATH": os.pathsep.join([str(base), str(dist_packages)])}

    subprocess_env.without_gateway_site_pythonpath(env, str(tmp_path))

    if include_system_site:
        assert env["PYTHONPATH"] == str(base)
    else:
        assert env["PYTHONPATH"] == os.pathsep.join([str(base), str(dist_packages)])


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
