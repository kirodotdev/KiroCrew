"""Which gh, glab and az a monitor runs: one rule, ``monitors_require_system_cli``.

Off (the default) a monitor accepts the copy its user could run in a terminal, such
as a user-owned link into a package manager's own bin directory. On, from
``monitoring.require_system_cli`` or ``KIROCREW_PROVIDER_BIN_STRICT``, it accepts
only what the strict branch of ``validate_provider_executable`` accepts, which is
the rule the glab and az monitors applied unconditionally before.

The table runs real files through the real check, on POSIX only. A root-owned
binary is borrowed from the host (``/usr/bin/true``); the user-owned ones live
under ``tmp_path``.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import github_runner
from kiro_crew.config import live
from kiro_crew.monitoring import github_workflow_run as workflow_module
from kiro_crew.monitoring import provider_cli as provider_cli_module
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_posix_walk = pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="the POSIX ownership walk needs a non-root user",
)

_ROOT_BINARY = "/usr/bin/true"
_OVERRIDE = github_runner.PROVIDER_CLI_OVERRIDE_ENV
_CLIS = ("gh", "glab", "az")


def _root_binary_or_skip() -> str:
    """The host's root-owned binary, judged by its own properties, not the check."""
    path = Path(_ROOT_BINARY)
    if path.is_symlink() or not path.is_file():
        pytest.skip(f"{_ROOT_BINARY} is not a regular file here")
    for node in (path, *path.parents):
        mode = node.lstat().st_mode
        if node.is_symlink() or node.lstat().st_uid != 0 or mode & (stat.S_IWGRP | stat.S_IWOTH):
            pytest.skip(f"{node} is not root-owned and closed to other writers here")
    return _ROOT_BINARY


def _user_binary(directory: Path, name: str, *, mode: int = stat.S_IRWXU) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    binary = directory / name
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(mode)
    return binary


def _fake_config(setting: bool, *, degraded: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        _base_unreadable=False,
        _overlay_unreadable=False,
        degraded_sections={"monitoring"} if degraded else set(),
        monitoring=SimpleNamespace(require_system_cli=setting),
    )


def _host_folders_owned_by_root(monkeypatch, tmp_path_factory) -> None:
    """State the host's folders above the pytest base temp as root's, keeping their mode.

    The walk judges every folder up to ``/``, the host's ``TMPDIR`` and ``/``
    among them. Inside a user namespace that does not map root (a container, or
    a Kiro Crew agent sandbox) those read as the overflow uid, so a user-owned
    case would be refused on a folder the test never planted. A CI runner's are
    root's already. Everything the test plants, the base temp included, keeps its
    real owner and mode.
    """
    host_folders = set(tmp_path_factory.getbasetemp().resolve().parents)
    real_stat = Path.stat

    def _stat(self, *args, **kwargs):
        info = real_stat(self, *args, **kwargs)
        if self not in host_folders:
            return info
        fields = list(info)
        fields[stat.ST_UID] = 0
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", _stat)


@pytest.fixture
def rule(monkeypatch, tmp_path_factory):
    """Set the saved setting and the environment variable for one case."""
    _host_folders_owned_by_root(monkeypatch, tmp_path_factory)
    monkeypatch.setattr(github_runner, "_RESOLVE_CACHE", {})
    monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
    monkeypatch.setattr(provider_cli_module, "agent_writable_roots", lambda: ())
    monkeypatch.delenv(github_runner.GH_PREVALIDATED_ENV, raising=False)
    for name in _OVERRIDE.values():
        monkeypatch.delenv(name, raising=False)

    def apply(*, setting: bool, env: bool) -> None:
        monkeypatch.setattr(live, "snapshot", lambda: _fake_config(setting))
        if env:
            monkeypatch.setenv(github_runner.STRICT_PROVIDER_BIN_ENV, "1")
        else:
            monkeypatch.delenv(github_runner.STRICT_PROVIDER_BIN_ENV, raising=False)

    return apply


@pytest.mark.parametrize(
    ("setting", "env", "strict"),
    [(False, False, False), (True, False, True), (False, True, True), (True, True, True)],
)
def test_the_rule_is_on_when_the_setting_or_the_variable_is(rule, setting, env, strict):
    rule(setting=setting, env=env)
    assert provider_cli_module.monitors_require_system_cli() is strict


def test_a_config_that_cannot_be_read_in_full_keeps_the_rule_on(rule, monkeypatch):
    rule(setting=False, env=False)
    monkeypatch.setattr(live, "snapshot", lambda: _fake_config(False, degraded=True))
    assert provider_cli_module.monitors_require_system_cli() is True


@_posix_walk
@pytest.mark.parametrize("executable", _CLIS)
@pytest.mark.parametrize(
    ("owner", "location", "link"),
    [
        ("root", "system", False),
        ("user", "home", False),
        ("user", "home", True),
        ("root", "home", True),
        ("user", "agent_tree", False),
        ("user", "world_writable", False),
    ],
)
@pytest.mark.parametrize(("setting", "env"), [(False, False), (True, False), (False, True)])
def test_each_monitor_cli_is_accepted_exactly_as_the_rule_says(
    rule, monkeypatch, tmp_path, executable, owner, location, link, setting, env
):
    rule(setting=setting, env=env)
    strict = setting or env
    if owner == "root":
        target = Path(_root_binary_or_skip())
    elif link:
        # A multicall launcher: one program, dispatched on the name it is run by.
        target = _user_binary(tmp_path / "pkg" / "libexec", "tool-exec")
    elif location == "world_writable":
        target = _user_binary(tmp_path / "pkg" / "bin", executable, mode=0o777)
    else:
        target = _user_binary(tmp_path / "pkg" / "bin", executable)
    if location == "agent_tree":
        monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: (tmp_path.resolve(),))
    candidate = target
    if link:
        # A package manager's own bin directory in the user's home holding a link
        # to the real program, as a no-sudo install into the home lays it out.
        launcher_dir = tmp_path / "home" / "bin"
        launcher_dir.mkdir(parents=True)
        candidate = launcher_dir / executable
        candidate.symlink_to(target)
    monkeypatch.setenv(_OVERRIDE[executable], str(candidate))

    accepted = (owner == "root" and not link) or (
        not strict and location not in ("agent_tree", "world_writable")
    )
    if accepted:
        resolved = provider_cli_module.resolve_provider_cli(executable)
        # On Linux a user-owned multicall link is launched by its own name, which
        # the program dispatches on; anything else is launched by its target.
        keeps_link = link and owner == "user" and sys.platform.startswith("linux")
        assert resolved == str(candidate if keeps_link else target.resolve())
    else:
        with pytest.raises(github_runner.SetupError) as raised:
            provider_cli_module.resolve_provider_cli(executable)
        assert raised.value.reason == "executable_untrusted"


@pytest.mark.parametrize("executable", ["glab", "az"])
@pytest.mark.parametrize(
    ("setting", "env", "protected"),
    [(False, False, False), (True, False, True), (False, True, True)],
)
def test_glab_and_az_take_one_validation_whose_strictness_is_the_rule(
    rule, monkeypatch, executable, setting, env, protected
):
    """On: the same call main made for every glab and az probe, and nothing else.
    Off: the same call with the relaxed check."""
    rule(setting=setting, env=env)
    calls: list[tuple[str, bool]] = []

    def validate(candidate: str, *, require_protected: bool = False) -> str:
        calls.append((candidate, require_protected))
        return candidate

    monkeypatch.setattr(provider_cli_module, "validate_provider_executable", validate)
    monkeypatch.setattr(
        provider_cli_module,
        "provider_executable_candidates",
        lambda name: (f"/usr/bin/{name}",),
    )
    assert provider_cli_module.resolve_provider_cli(executable) == f"/usr/bin/{executable}"
    assert calls == [(f"/usr/bin/{executable}", protected)]


def test_the_rule_relaxes_exactly_the_three_monitor_clis():
    """The maintainer's decision names gh, glab and az; nothing else widens."""
    assert provider_cli_module._RELAXABLE_MONITOR_CLIS == {"gh", "glab", "az"}
    assert provider_cli_module._RELAXABLE_MONITOR_CLIS == provider_cli_module._MONITOR_PROVIDER_CLIS


def test_the_setting_names_every_cli_it_decides():
    from dataclasses import fields

    from kiro_crew.config.service_sections import MonitoringConfig

    (spec,) = [f for f in fields(MonitoringConfig) if f.name == "require_system_cli"]
    text = " ".join(str(value) for value in spec.metadata.values())
    for executable in provider_cli_module._RELAXABLE_MONITOR_CLIS:
        assert re.search(rf"\b{executable}\b", text), executable


def test_off_the_github_monitors_resolve_gh_as_every_other_gh_caller(rule, monkeypatch):
    rule(setting=False, env=False)
    monkeypatch.setattr(provider_cli_module, "resolve_gh", lambda: "/from/resolve_gh")
    assert provider_cli_module.resolve_monitor_gh() == "/from/resolve_gh"
    assert workflow_module.GitHubWorkflowRunProvider()._resolver is (
        provider_cli_module.resolve_monitor_gh
    )


def test_run_provider_cli_still_refuses_gh(rule):
    rule(setting=False, env=False)
    with pytest.raises(github_runner.SetupError) as raised:
        provider_cli_module.run_provider_cli("gh", ["--version"], timeout=FALLBACK_TIMEOUT_SECS)
    assert raised.value.reason == "unsupported_provider"


@pytest.mark.parametrize(
    ("document", "strict"),
    [
        ({}, False),
        ({"monitoring": {}}, False),
        ({"monitoring": {"require_system_cli": True}}, True),
        ({"monitoring": {"require_system_cli": "true"}}, False),
        ({"monitoring": "on"}, True),
        ({"monitoring": ["require_system_cli"]}, True),
    ],
)
def test_the_loaded_config_decides_and_a_malformed_section_answers_strict(
    rule, monkeypatch, tmp_path, document, strict
):
    """Through the real loader: only a JSON ``true`` turns it on, an absent section
    is off, and a ``monitoring`` that is not an object is kept as degraded."""
    import json

    from kiro_crew.config import loader

    rule(setting=False, env=False)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(loader, "config_path", lambda: path)
    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(loader, "config_local_path", lambda: tmp_path / "config.local.json")
    monkeypatch.setattr(live, "snapshot", lambda: None)
    assert provider_cli_module.monitors_require_system_cli() is strict
