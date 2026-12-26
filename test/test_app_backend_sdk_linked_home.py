"""``hide_data_home`` on a home that is a link (``/home/u -> /mnt/home/u``).

``config_dir()`` is written through the link, and so is every leaf the sandbox pins in the
default data home. The mask handed to the Linux launcher has to go by the same name, or the
launcher finds each leaf absent under the mask and refuses the child.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from test_sandbox_launcher_program import launch, rendered_payload

import kiro_crew.sandbox as sb
from kiro_crew import sandbox_launcher_program as program
from kiro_crew import sandbox_moved_stores as stores
from kiro_crew.apps.backend_sdk import spawn
from kiro_crew.apps.context import AppContext

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="only the Linux launcher looks leaves up by name"
)

_SECRETS = (".env", "refresh_chains.json", "token_signing.key")
_WORK = ".kiro/crew/apps/demo/data/work"


@pytest.fixture()
def home(tmp_path, monkeypatch) -> Path:
    """``$HOME``, written through a link at its parent, with a default data home. The two names
    are of one length, so no comparison can pass by cutting the wrong prefix."""
    crew = tmp_path / "disk" / "u" / ".kiro" / "crew"
    (crew / "profiles").mkdir(parents=True)
    (crew / "security_policy.json").write_text('{"version": 1, "boot": {}}', encoding="utf-8")
    for leaf in _SECRETS:
        (crew / leaf).write_text("SECRET\n", encoding="utf-8")
    (tmp_path / "home").symlink_to(tmp_path / "disk", target_is_directory=True)
    home = tmp_path / "home" / "u"
    (home / _WORK).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    # No inherited variable moves a masked store, or a pod's home, out of ``tmp_path``.
    moved = [
        name for _rel, name, _leaf, _file in stores._MOVED_STORE_VARS if name != "XDG_CONFIG_HOME"
    ]
    for name in (*moved, "KIROCREW_POD", "KIROCREW_OS_HOME", "KIROCREW_HOME", "KIRO_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("KIROCREW_SECURITY_POLICY", raising=False)
    monkeypatch.setattr(sb, "_backend", "namespace")
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda _mode: True)
    return home


def _masks(
    home: Path, *, cwd: Path | None = None, hide_kiro_home: bool = False
) -> spawn.SpawnMasks:
    ctx = AppContext(name="demo", data_dir=home / ".kiro/crew/apps/demo/data")
    return spawn._resolved_masks((), "strict", False, ctx, cwd, None, hide_kiro_home=hide_kiro_home)


def _plan(home: Path, **asked) -> dict:
    return _payload(_masks(home, **asked).options())


def _payload(options: spawn.SpawnOptions, prepare=sb.sandboxed_spawn_argv) -> dict:
    """What the launcher is given, through the call the SDK makes for every child."""
    argv, _env, _script = prepare(["/usr/bin/env", "true"], "strict", **options)
    script = Path(next(a for a in argv if a.endswith(".py") and "kirocrew_sandbox_" in a))
    plan = rendered_payload(script.read_text(encoding="utf-8"))
    script.unlink()
    return plan


def _run_launcher(home: Path, tmp_path: Path, plan: dict) -> None:
    # The launcher's binds are renames here, so nothing of this machine may be masked.
    for path in map(os.path.realpath, (*plan["sensitive_dirs"], *plan["sensitive_files"])):
        assert path.startswith(f"{tmp_path}/") or not os.path.lexists(path), path
    run = launch(tmp_path, dict(plan, stand_in_roots=[]), environ={"HOME": str(home)})
    program.check_crew_home_aliases(run)
    program.preread_exposed_files(run)
    program.place_masks(run)
    program.confirm_crew_home_aliases(run)


@pytest.mark.parametrize("hide_kiro_home", [False, True], ids=["data-home", "kiro-home"])
def test_the_child_starts_and_reaches_no_secret_by_either_name(
    home, tmp_path, hide_kiro_home
) -> None:
    """The plan of a strict spawn, run through the launcher's own mask stages."""
    _run_launcher(home, tmp_path, _plan(home, hide_kiro_home=hide_kiro_home))
    for crew in (home / ".kiro/crew", (home / ".kiro/crew").resolve()):
        for leaf in _SECRETS:
            assert not (crew / leaf).exists() or not (crew / leaf).read_bytes()
        assert json.loads((crew / "security_policy.json").read_text())["version"] == 1


@pytest.mark.parametrize("hide_kiro_home", [False, True], ids=["data-home", "kiro-home"])
def test_a_home_link_re_aimed_after_the_plan_refuses(home, tmp_path, hide_kiro_home) -> None:
    """The written name would then mask another folder and leave the real data home in view."""
    plan = _plan(home, hide_kiro_home=hide_kiro_home)
    shutil.copytree(tmp_path / "disk", tmp_path / "other")
    home.parent.unlink()
    home.parent.symlink_to(tmp_path / "other", target_is_directory=True)
    with pytest.raises(SystemExit, match="BLOCKED"):
        _run_launcher(home, tmp_path, plan)


def test_an_async_spawn_is_given_the_same_rules(home) -> None:
    options = _masks(home, cwd=home / _WORK).options()

    def prepare(*args, **kwargs):
        return asyncio.run(sb.sandboxed_spawn_argv_async(*args, **kwargs))

    asked, plan = _payload(options), _payload(options, prepare)
    assert list(plan["sensitive_dir_ids"]) == [str(home / ".kiro/crew")]
    for key in ("sensitive_dir_ids", "private_dir_ids", "sensitive_dirs", "readonly_windows"):
        assert plan[key] == asked[key], key


def test_the_masks_and_windows_go_by_the_written_name(home, tmp_path, monkeypatch) -> None:
    (tmp_path / "srv").mkdir()
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "srv"))
    # A probe that fails now may pass when the spawn is admitted.
    monkeypatch.setattr(sb, "_backend", "none")
    masks = _masks(home, cwd=home / _WORK, hide_kiro_home=True)
    crew, work, real_work = home / ".kiro/crew", str(home / _WORK), os.path.realpath(home / _WORK)
    assert set(masks.hidden[-2:]) == {str(home / ".kiro"), str(tmp_path / "srv")}
    found = os.stat(tmp_path / "disk/u/.kiro")
    assert masks.hidden_ids == ((str(home / ".kiro"), found.st_dev, found.st_ino),)
    assert masks.private_dirs == (work,)
    assert [entry[0] for entry in masks.private_dir_ids] == [work, str(crew / "profiles")]
    assert masks.readonly_windows == (str(crew / "profiles"),)
    assert str(crew / "security_policy.json") in masks.expose_files
    # The child still starts in the resolved path, which is checked again before it does.
    assert masks.cwd == real_work
    masks.confirm_cwd()


@pytest.mark.parametrize("why", ["macos", "written-resolved", "second-link"])
def test_the_resolved_name_is_kept_elsewhere(home, monkeypatch, why) -> None:
    """The macOS profile matches resolved paths, and ``KIROCREW_HOME`` is read resolved. A
    data home behind a second link is left as it was: the launcher still refuses the child."""
    if why == "macos":
        monkeypatch.setattr(sys, "platform", "darwin")
    elif why == "written-resolved":
        monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro/crew"))
    else:
        (home / ".kiro/crew").rename(home / ".kirocrew")  # rename-ok: this file runs on Linux only
        (home / ".kiro/crew").symlink_to("../.kirocrew", target_is_directory=True)
    masks, crew = _masks(home), os.path.realpath(home / ".kiro/crew")
    assert (masks.hidden[-1], masks.readonly_windows) == (crew, (f"{crew}/profiles",))
    assert masks.hidden_ids == ()


@pytest.mark.parametrize(
    "variable, value, cwd",
    [
        ("KIROCREW_SECURITY_POLICY", "settings/policy.json", ""),
        ("KIRO_HOME", "", ""),
        ("KIRO_HOME", "", "settings"),
        ("KIRO_HOME", "", "agents/sub"),
        ("DOCKER_CONFIG", "docker", ""),
        ("DOCKER_CONFIG", "docker", "docker/sub"),
    ],
    ids=["policy", "kiro-home", "above", "in-agents", "docker", "in-docker"],
)
def test_a_working_directory_the_launcher_would_open_a_rule_in_is_refused(
    home, monkeypatch, variable, value, cwd
) -> None:
    """The launcher puts a mask or a seal below the window back by name, and would miss one
    the host names resolved, or one the window lies in: the child could read the credentials
    or write the policy. A policy named as written is put back, so the child starts."""
    work = home / _WORK
    for folder in ("agents/sub", "settings", "docker/sub"):
        (work / folder).mkdir(parents=True)
    (work / "settings/policy.json").write_text('{"version": 1, "boot": {}}', encoding="utf-8")
    (work / "settings/mcp.json").write_text("{}", encoding="utf-8")
    if variable == "KIROCREW_SECURITY_POLICY":
        monkeypatch.setenv(variable, str(work / value))
        assert str(work / value) in _plan(home, cwd=work)["readonly_dirs"]
    monkeypatch.setenv(variable, os.path.realpath(work / value))
    with pytest.raises(sb.SandboxCeilingUnsealable, match="would not close again"):
        _plan(home, cwd=work / cwd)


def test_a_working_directory_is_known_by_its_identity_too(home, monkeypatch) -> None:
    """On a file system that ignores case one folder has two names, and realpath keeps each."""
    twin, identities = home / ".kiro/crew/apps/demo/data/twin", stores._identities
    twin.mkdir()
    for folder in (twin, home / _WORK):
        (folder / "policy.json").write_text('{"version": 1, "boot": {}}', encoding="utf-8")
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", os.path.realpath(twin / "policy.json"))
    _plan(home, cwd=home / _WORK)
    monkeypatch.setattr(
        stores, "_identities", lambda path: identities(path.replace("/twin", "/work"))
    )
    with pytest.raises(sb.SandboxCeilingUnsealable, match="would not close again"):
        _plan(home, cwd=home / _WORK)


def test_the_read_only_profiles_window_seals_a_policy_named_resolved(home, monkeypatch) -> None:
    """A mask there still has to be put back: read-only does not stop a read."""
    profiles = Path(os.path.realpath(home / ".kiro/crew/profiles"))
    (profiles / "policy.json").write_text('{"version": 1, "boot": {}}', encoding="utf-8")
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", str(profiles / "policy.json"))
    assert str(home / ".kiro/crew/profiles") in _plan(home)["readonly_windows"]
    (profiles / "docker").mkdir()
    monkeypatch.setenv("DOCKER_CONFIG", str(profiles / "docker"))
    with pytest.raises(sb.SandboxCeilingUnsealable, match="would not close again"):
        _plan(home)


def test_a_rule_not_there_yet_counts_under_another_spelling_of_the_working_directory(
    home, monkeypatch
) -> None:
    """The child could create it, and it has no identity: the folder above it that is there has."""
    (home / ".kiro/crew/apps/demo/data/twin").mkdir()
    registry = os.path.realpath(home / ".kiro/crew/apps/demo/data/twin/kiro")
    monkeypatch.setenv("KIRO_HOME", registry)
    _plan(home, cwd=home / _WORK)
    shutil.rmtree(registry, ignore_errors=True)
    identities = stores._identities
    monkeypatch.setattr(
        stores, "_identities", lambda path: identities(path.replace("/twin", "/work"))
    )
    with pytest.raises(sb.SandboxCeilingUnsealable, match="would not close again"):
        _plan(home, cwd=home / _WORK)


def test_a_working_directory_outside_the_home_is_checked_too(home, tmp_path, monkeypatch) -> None:
    """An app's data folder may lead into a ``KIRO_HOME`` elsewhere, which has one name only."""
    (tmp_path / "srv/agents/demo/work").mkdir(parents=True)
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "srv"))
    data = home / ".kiro/crew/apps/demo/data"
    shutil.rmtree(data)
    data.symlink_to(tmp_path / "srv/agents/demo", target_is_directory=True)
    with pytest.raises(sb.SandboxCeilingUnsealable, match="would not close again"):
        _plan(home, cwd=data / "work", hide_kiro_home=True)


def test_a_profiles_folder_made_for_the_spawn_is_checked_too(home, monkeypatch) -> None:
    """On a first spawn the window is there only once the spawn is prepared."""
    profiles = home / ".kiro/crew/profiles"
    profiles.rmdir()
    monkeypatch.setenv("DOCKER_CONFIG", os.path.realpath(profiles))
    with pytest.raises(sb.SandboxCeilingUnsealable, match="would not close again"):
        _plan(home)
    assert profiles.is_dir()


@pytest.mark.parametrize("hide_kiro_home", [False, True], ids=["data-home", "kiro-home"])
def test_a_home_link_re_aimed_before_the_plan_refuses(home, tmp_path, hide_kiro_home) -> None:
    """Each mask is tied to the folder the SDK found, not only to the name it has now."""
    (home / ".kiro/crew/profiles").rmdir()
    options = _masks(home, hide_kiro_home=hide_kiro_home).options()
    shutil.copytree(tmp_path / "disk", tmp_path / "other")
    home.parent.unlink()
    home.parent.symlink_to(tmp_path / "other", target_is_directory=True)
    with pytest.raises(SystemExit, match="not the directory this spawn approved"):
        _run_launcher(home, tmp_path, _payload(options))
