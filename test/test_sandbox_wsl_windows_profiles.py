"""On a WSL host the sandbox treats a Windows profile's places like the same ones in ``$HOME``.

The users folder is a temporary one and WSL is reported by patching ``sandbox_probe.is_wsl``.
The plan cases read the plan a spawn gets; the stage cases run the launcher's own mask stages
on it with a bind that hides its target. No sandbox is launched and no real home is read.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest
from test_sandbox_launcher_program import CoveringLibc, launch, rendered_payload
from wsl_windows_profile_helpers import _path_gate_defaults  # noqa: F401 - autouse

from kiro_crew import sandbox, sandbox_launcher_program, sandbox_plan, sandbox_probe
from kiro_crew.security import paths as security_paths

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace backend is Linux only"
)

_CREW = ".kiro/crew"
#: A file of each kind of place, spelled as Windows may spell it.
_FILES = (
    ".AWS/credentials",
    ".AWS/config",
    ".ssh/id_rsa",
    ".ssh/known_hosts",
    ".azure/token.json",
    ".config/gcloud/creds.db",
    ".npmrc",
    f"{_CREW}/.env",
    f"{_CREW}/denied_commands.json",
    f"{_CREW}/run/note",
    f"{_CREW}/trust/note",
    "project/notes.txt",
)


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    from kiro_crew.sandbox_moved_stores import _MOVED_STORE_VARS

    _floor_monkeypatch.setattr(sandbox, "_ssh_supports_accept_new", lambda: True)
    _floor_monkeypatch.setattr(sandbox, "_backend", "namespace")
    home = tmp_path / "home"
    (home / _CREW).mkdir(parents=True)
    _floor_monkeypatch.setenv("HOME", str(home))
    for _rel, name, _leaf, _is_file in _MOVED_STORE_VARS:
        _floor_monkeypatch.delenv(name, raising=False)
    for name in ("KIROCREW_POD", "KIROCREW_HOME"):
        _floor_monkeypatch.delenv(name, raising=False)
    _floor_monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    return home


@pytest.fixture
def profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One Windows profile holding :data:`_FILES`, and a link to it, on a WSL host."""
    users = tmp_path / "Users"
    for name in _FILES:
        path = users / "dev" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("made up", encoding="utf-8")
    os.symlink(users / "dev", users / "All Users")
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: True)
    monkeypatch.setattr(security_paths, "_WSL_WINDOWS_USERS", str(users))
    monkeypatch.setattr(security_paths, "_MOUNTINFO", str(tmp_path / "mountinfo"))
    monkeypatch.setattr(security_paths, "_WSL_LISTING_TTL_SECS", 0.0)
    return users / "dev"


def _plan(tier: str, **kwargs) -> sandbox_plan.ConfinementPlan:
    return sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, tier, **kwargs)


def _in(profile: Path, paths) -> set[str]:
    root = f"{profile}/"
    return {path.removeprefix(root) for path in paths if path.startswith(root)}


_EVERY_TIER = {".azure", ".config/gcloud", f"{_CREW}/.env"}


@pytest.mark.parametrize(
    ("tier", "hidden", "readable"),
    [
        ("standard", _EVERY_TIER, set()),
        ("cc", _EVERY_TIER | {".AWS", ".npmrc"}, {".AWS/config"}),
        ("strict", _EVERY_TIER | {".AWS", ".npmrc", ".ssh"}, {".ssh/known_hosts"}),
    ],
)
def test_each_tier_treats_a_windows_profile_like_the_wsl_home(
    profile: Path, tier: str, hidden: set[str], readable: set[str]
) -> None:
    plan = _plan(tier)
    assert _in(profile, plan.sensitive_files) == hidden
    assert _in(profile, (source for source, _name in plan.expose)) == readable
    sealed = _in(profile, plan.readonly)
    assert {f"{_CREW}/denied_commands.json", f"{_CREW}/run"} <= sealed
    assert all(place.startswith(f"{_CREW}/") for place in sealed)
    # A rename of a folder above Crew data would carry it out; the profile itself stays free.
    assert _in(profile, plan.runtime_ancestor_guards) == {".kiro", _CREW}
    assert str(profile) not in plan.runtime_ancestor_guards
    # An operator may still open the profile for writing: each mask and seal lands on top.
    assert not plan.refusals


def test_nothing_changes_off_wsl(profile: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)
    before = sorted(profile.rglob("*"))
    for tier in ("standard", "cc", "strict"):
        assert str(profile.parent) not in repr(_plan(tier))
    assert sorted(profile.rglob("*")) == before


def test_absent_deny_settings_are_all_that_is_created_in_a_windows_data_home(
    profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = profile / _CREW / "denied_commands.json"
    created.unlink()
    (profile.parent / "guest" / ".kiro").mkdir(parents=True)  # a profile with no data home
    before = set(profile.parent.rglob("*"))
    plan = _plan("standard")
    assert set(profile.parent.rglob("*")) - before == {created}
    assert str(created) in plan.readonly

    # The install that owns the folder reads the created file as it reads no file.
    from kiro_crew import hooks
    from kiro_crew.config import loader
    from kiro_crew.dashboard.handlers import security

    def read() -> tuple:
        return (
            hooks.load_denied_commands_state(),
            security._read_denied_data(),
            security._read_denied_strict(),
        )

    monkeypatch.setattr(loader, "denied_commands_path", lambda: created)
    monkeypatch.setattr(security, "denied_commands_path", lambda: created)
    empty = read()
    created.unlink()
    assert read() == empty == ({}, {}, {})


def test_a_listing_that_fails_or_hangs_lets_the_command_start(
    profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_wsl_profiles

    real = os.scandir

    def denied(path):
        if str(path) == str(profile / _CREW):
            raise PermissionError(13, "denied", str(path))
        return real(path)

    monkeypatch.setattr(sandbox_wsl_profiles.os, "scandir", denied)
    found = _in(profile, _plan("strict").sensitive_files)
    assert ".AWS" in found and f"{_CREW}/.env" not in found
    monkeypatch.setattr(sandbox_wsl_profiles.os, "scandir", real)

    release = threading.Event()
    starts: list[int] = []

    def held(*_args):
        starts.append(1)
        release.wait(60)
        return sandbox_wsl_profiles.WslProfileTargets()

    with monkeypatch.context() as patched:
        patched.setattr(sandbox_wsl_profiles, "_targets", held)
        patched.setattr(sandbox_wsl_profiles, "_LISTING_BUDGET_SECS", 0.01)
        try:
            for _spawn in range(2):
                assert _in(profile, _plan("strict").sensitive_files) == set()
            assert starts == [1]  # the second spawn neither waits nor starts another
        finally:
            release.set()
            sandbox_wsl_profiles._missed[0].result(timeout=60)
    assert ".AWS" in _in(profile, _plan("strict").sensitive_files)


@pytest.mark.parametrize("own", ["home", "crew"])
def test_a_home_or_data_home_inside_the_profile_keeps_its_own_rules(
    profile: Path, _home: Path, monkeypatch: pytest.MonkeyPatch, own: str
) -> None:
    if own == "home":
        monkeypatch.setenv("HOME", str(profile))
        monkeypatch.setattr(sandbox, "config_dir", lambda: _home / _CREW)
    else:
        monkeypatch.setattr(sandbox, "config_dir", lambda: profile / _CREW)
    plan = _plan("strict")
    masked = [path for path in plan.sensitive_dirs if path.startswith(f"{profile}/")]
    assert len(masked) == len(set(masked))
    assert f"{profile}/{_CREW}/denied_commands.json" in plan.readonly
    assert (".AWS" in _in(profile, plan.sensitive_dirs)) == (own == "crew")


@pytest.mark.parametrize("tier", ["cc", "strict"])
def test_the_launcher_hides_a_linked_store_once_and_keeps_its_readable_file(
    profile: Path, _home: Path, tmp_path: Path, tier: str
) -> None:
    """``~/.aws`` and ``~/.ssh`` linked into the profile, run through the mask stages."""
    os.symlink(profile / ".AWS", _home / ".aws")
    os.symlink(profile / ".ssh", _home / ".ssh")
    argv = sandbox.namespace_argv(["/bin/true"], tier)
    script = Path(next(a for a in argv if a.endswith(".py") and "kirocrew_sandbox_" in a))
    try:
        payload = rendered_payload(script.read_text(encoding="utf-8"))
    finally:
        script.unlink()
    assert str(profile / ".ssh") not in payload["sensitive_dirs"]
    run = launch(tmp_path, dict(payload, stand_in_roots=[]), libc=CoveringLibc(), environ={})
    sandbox_launcher_program.preread_exposed_files(run)
    sandbox_launcher_program.place_masks(run)
    assert not (profile / ".AWS" / "credentials").exists()
    assert (profile / ".AWS" / "config").exists() == (tier == "cc")
    assert (_home / ".ssh" / "known_hosts").read_text(encoding="utf-8") == "made up"
    assert (_home / ".ssh" / "id_rsa").exists() == (tier == "cc")
    assert (profile / "project" / "notes.txt").read_text(encoding="utf-8") == "made up"
