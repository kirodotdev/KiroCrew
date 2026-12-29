"""An adoption the config lost is put back by adopting the app again."""

from __future__ import annotations

import errno
import json
import os
import shutil
from datetime import datetime, timezone
from types import SimpleNamespace

import git_repo_templates
import pytest
from builtin_adoption_helpers import (
    NAME,
    REPOSITORY,
    agent_section,
    build_world,
    requires_git,
    write_builtin_record,
)

from kiro_crew.apps import builtin_adoption as adoption
from kiro_crew.apps import (
    builtin_adoption_apply,
    builtin_adoption_gate,
    builtin_adoption_heal,
    builtin_host_grants,
    execution,
    manager,
    manager_adopt,
    manager_install,
    protected_app_state,
)
from kiro_crew.apps.builtin_adoption_state import read_adoption_markers
from kiro_crew.apps.manager_tree import ensure_update_staging_dir
from kiro_crew.apps.registry_pipeline import install
from kiro_crew.config.loader import _invalidate_config_cache
from kiro_crew.dashboard.handlers.security_audit import ConfigCorruptError

pytestmark = [requires_git, pytest.mark.asyncio]

repo_templates = git_repo_templates.repo_templates  # the fixture, bound for this module

_TRUST_KEYS = ("apps_trusted", "apps_trusted_repositories", "apps_builtin_adoption")


@pytest.fixture
def world(tmp_path, monkeypatch, repo_templates):
    w = build_world(tmp_path, monkeypatch, templates=repo_templates)
    write_builtin_record(data="user data", secret=b"keep-this")
    _invalidate_config_cache()
    return w


async def _stage():
    return await adoption.run_staging_pass(now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc))


async def _adopt() -> None:
    await _stage()
    assert await adoption.apply_builtin_adoptions() == {NAME: "applied"}


def _drop(home, *keys: str) -> None:
    path = home / "config.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    for key in keys:
        raw["agent"].pop(key, None)
    path.write_text(json.dumps(raw), encoding="utf-8")
    _invalidate_config_cache()


def _backups(home):
    return sorted((home / "app-adoption" / "backup").glob("*"))


_STRICT = f"/api/apps/{NAME}/pod/up"


def _give_host_grants(monkeypatch) -> None:
    """The test pin froze no host grants; give the app one strict path."""
    grants = SimpleNamespace(app=NAME, strict_internal_paths=(_STRICT,))
    monkeypatch.setattr(builtin_host_grants, "frozen_host_grants", lambda: (grants,))


def _strict() -> bool:
    return _STRICT in builtin_host_grants.strict_internal_paths()


def _main_strict() -> bool:
    """The rule on main: only an app with a real host grant."""
    return builtin_adoption_gate.adopted_under_pin_trust(NAME)


def _blanket(home, on: bool) -> None:
    path = home / "config.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.setdefault("agent", {})["apps_allow_third_party"] = on
    path.write_text(json.dumps(raw), encoding="utf-8")
    _invalidate_config_cache()


def _trusted(home) -> list[str]:
    return agent_section(home).get("apps_trusted", [])


async def test_a_lost_config_is_healed_with_the_pinned_tree(world):
    await _adopt()
    dest = manager.app_dir(NAME)
    (dest / "my-note.txt").write_text("local edit", encoding="utf-8")
    _drop(world.home, *_TRUST_KEYS)

    assert await _stage() == {NAME: "healed"}

    assert _trusted(world.home) == [NAME]
    assert agent_section(world.home)["apps_trusted_repositories"] == {NAME: REPOSITORY}
    assert read_adoption_markers()[NAME]["state"] == "adopted"
    assert not (dest / "my-note.txt").exists(), "only the verified tree is granted"
    assert (dest / "data" / "store.txt").read_text(encoding="utf-8") == "user data"
    assert (dest / ".app_secret").read_bytes() == b"keep-this"
    [backup] = _backups(world.home)
    assert (backup / "my-note.txt").read_text(encoding="utf-8") == "local edit"
    assert not (backup / "data").exists() and not (backup / ".app_secret").exists()
    assert await _stage() == {NAME: "skipped"}


async def test_a_revoke_keeps_the_marker_and_is_never_healed(world):
    await _adopt()
    _drop(world.home, "apps_trusted", "apps_trusted_repositories")

    assert await _stage() == {NAME: "skipped"}
    assert _trusted(world.home) == [] and _backups(world.home) == []


@pytest.mark.parametrize(
    "change",
    [
        {"sourceUrl": "https://github.com/someone/else"},
        {"version": "99.0.0"},
        {"sourceCommit": "f" * 40},
    ],
    ids=["another-repository", "newer-than-the-pin", "other-commit-same-version"],
)
async def test_a_record_that_does_not_match_the_pin_is_granted_nothing(world, change):
    await _adopt()
    path = manager.app_dir(NAME) / "installed.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**raw, **change}), encoding="utf-8")
    _drop(world.home, *_TRUST_KEYS)

    assert await _stage() == {NAME: "skipped"}
    assert _trusted(world.home) == []


async def test_without_a_ledger_nothing_is_granted(world):
    await _adopt()
    (world.home / "app-adoption" / f"{NAME}.json").unlink()
    _drop(world.home, *_TRUST_KEYS)

    assert await _stage() == {NAME: "skipped"}
    assert _trusted(world.home) == []


async def test_policy_denial_wins(world):
    await _adopt()
    _drop(world.home, *_TRUST_KEYS)
    policy = world.home / "app_admission.json"
    policy.write_text(json.dumps({"mode": "enforce", "require_signature": True}), encoding="utf-8")

    assert await _stage() == {NAME: "heal_failed"}
    assert _trusted(world.home) == [] and _backups(world.home) == []


async def test_a_heal_killed_mid_swap_is_recovered_and_healed(world):
    await _adopt()
    _drop(world.home, *_TRUST_KEYS)
    # What ``update_app`` leaves when the process dies after moving the old app aside.
    dest = manager.app_dir(NAME)
    stem = "999-deadbeef"
    retired = ensure_update_staging_dir() / f"{manager._update_retired_tree_prefix(NAME)}{stem}"
    (dest / "data").rename(dest.parent / f".{NAME}-data-tmp")
    (dest / ".app_secret").rename(dest.parent / f".{NAME}-secret-tmp")
    dest.rename(retired)
    manager._update_marker_dir(NAME).mkdir()
    (manager._update_marker_dir(NAME) / stem).touch()
    protected_app_state.write_update_stem(NAME, stem)

    assert await _stage() == {NAME: "healed"}
    assert _trusted(world.home) == [NAME]
    assert (dest / "data" / "store.txt").read_text(encoding="utf-8") == "user data"
    assert (dest / ".app_secret").read_bytes() == b"keep-this"


async def test_only_the_first_pass_of_a_start_heals(world, monkeypatch):
    await _adopt()
    passes: list[bool] = []

    async def fail_once(pin, now):
        passes.append(True)
        if len(passes) == 1:
            _drop(world.home, *_TRUST_KEYS)  # lost after this start's pass read it
            raise RuntimeError("another pin keeps the loop going")
        return "skipped"

    async def healer(_pin):
        raise AssertionError("a later pass never heals")

    async def no_wait(_seconds):
        pass

    async def first_healer(_pin):
        monkeypatch.setattr(builtin_adoption_heal, "heal_lost_adoption", healer)
        return "skipped"

    monkeypatch.setattr(builtin_adoption_apply, "_stage_one", fail_once)
    monkeypatch.setattr(builtin_adoption_heal, "heal_lost_adoption", first_healer)
    await adoption.stage_builtin_adoptions(sleep=no_wait)
    assert len(passes) >= 2


async def test_a_failed_fetch_leaves_the_app_and_is_tried_again(world, monkeypatch):
    from kiro_crew.apps import builtin_adoption_fetch as fetch_mod
    from kiro_crew.apps import builtin_adoption_heal as heal_mod

    await _adopt()
    _drop(world.home, *_TRUST_KEYS)

    async def offline(*_a, **_k):
        return fetch_mod.StageResult(None, "network_unreachable", "git")

    with monkeypatch.context() as m:
        m.setattr(heal_mod, "stage_pin", offline)
        assert await _stage() == {NAME: "heal_failed"}
    assert _trusted(world.home) == [] and _backups(world.home) == []
    assert await _stage() == {NAME: "healed"}


async def test_a_grant_that_cannot_be_written_fails_the_heal(world, monkeypatch):
    """A raise would be retried every few minutes, swapping the tree again each time."""
    await _adopt()
    _drop(world.home, *_TRUST_KEYS)

    async def unreadable(*_a, **_k):
        raise ConfigCorruptError("config.json is unreadable")

    monkeypatch.setattr(builtin_adoption_heal, "write_grant_and_marker", unreadable)

    assert await _stage() == {NAME: "heal_failed"}


async def test_a_refused_grant_swaps_nothing(world):
    await _adopt()
    _drop(world.home, *_TRUST_KEYS)
    path = world.home / "config.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["agent"]["apps_trusted_repositories"] = {NAME: "https://github.com/someone/else"}
    path.write_text(json.dumps(raw), encoding="utf-8")
    _invalidate_config_cache()

    assert await _stage() == {NAME: "heal_failed"}
    assert _backups(world.home) == []


@pytest.mark.parametrize(("grants", "started"), [({"x": 1}, []), (None, [NAME])])
async def test_a_healed_app_with_host_grants_waits_for_the_next_boot(
    world, monkeypatch, grants, started
):
    await _adopt()
    _drop(world.home, *_TRUST_KEYS)
    calls: list[str] = []

    async def _record(name, *, state):
        calls.append(name)

    monkeypatch.setattr(builtin_adoption_apply, "frozen_limit_input", lambda _pin, _key: grants)
    monkeypatch.setattr(builtin_adoption_apply, "wheel_copy_ships", lambda _name: False)
    monkeypatch.setattr(builtin_adoption_apply, "_start_swapped", _record)

    assert await _stage() == {NAME: "healed"}
    assert _trusted(world.home) == [NAME]
    await builtin_adoption_apply._start_healed(NAME, state=None)
    assert calls == started


async def test_an_adopted_record_is_known_without_its_grant(world):
    await _adopt()
    _drop(world.home, *_TRUST_KEYS)

    assert not builtin_adoption_gate.adopted_under_pin_trust(NAME)
    assert builtin_adoption_gate.adopted_record(NAME)


async def test_strict_paths_follow_main_unless_the_app_cannot_run(world, monkeypatch):
    await _adopt()
    _give_host_grants(monkeypatch)
    assert _main_strict() and _strict()  # a real host grant
    _drop(world.home, *_TRUST_KEYS)
    assert not _main_strict() and _strict()  # record lost: it cannot run
    _blanket(world.home, True)
    assert not _main_strict() and not _strict()  # runs without a grant: as on main
    # The set the gateway read at its start never loses a path main would have.
    for at_start, later in ((False, True), (True, False)):
        _blanket(world.home, at_start)
        read = _strict()
        _blanket(world.home, later)
        assert read >= _main_strict()


def _snapshot_before_each_step(monkeypatch, home, into) -> list:
    """Copy *home* before every rename, replace, move and unlink: what a kill there leaves."""
    shots: list = []
    busy = [False]

    def shoot() -> None:
        if not busy[0]:
            busy[0] = True
            try:
                shots.append(into / str(len(shots)))
                shutil.copytree(home, shots[-1], symlinks=True)
            finally:
                busy[0] = False

    def stepped(real):
        def step(*args, **kwargs):
            shoot()
            return real(*args, **kwargs)

        return step

    for module, name in ((os, "rename"), (os, "replace"), (os, "unlink"), (shutil, "move")):
        monkeypatch.setattr(module, name, stepped(getattr(module, name)))
    return shots


@pytest.mark.parametrize("marker_restored", [False, True])
async def test_a_kill_at_any_step_of_a_heal_loses_nothing(
    world, monkeypatch, tmp_path, marker_restored
):
    """From the first move to the last write: the local edit survives, the strict paths
    hold before anything is recovered, and the next boot ends adopted and granted."""
    await _adopt()
    _give_host_grants(monkeypatch)
    adopted_config = (world.home / "config.json").read_text(encoding="utf-8")
    (manager.app_dir(NAME) / "my-note.txt").write_text("local edit", encoding="utf-8")
    _drop(world.home, *_TRUST_KEYS)
    with monkeypatch.context() as stepping:
        shots = _snapshot_before_each_step(stepping, world.home, tmp_path / "shots")
        assert await _stage() == {NAME: "healed"}
    # The killed process was this one, which the sweep always reads as alive.
    monkeypatch.setattr(manager_adopt, "_leftover_owner_dead", lambda _stem: True)

    moved = [i for i, shot in enumerate(shots) if not _note_in_place(shot)]
    assert moved, "no step saw the old files out of the app folder"
    failures = []
    for step, shot in enumerate(shots):
        shutil.rmtree(world.home)
        shutil.copytree(shot, world.home, symlinks=True)
        if marker_restored:  # the owner put an earlier config back before the restart
            (world.home / "config.json").write_text(adopted_config, encoding="utf-8")
        _invalidate_config_cache()
        strict = _strict()  # nothing recovered yet
        await adoption.apply_builtin_adoptions()
        for on in (True, False):  # the start read, under each setting
            _blanket(world.home, on)
            read, main = _strict(), _main_strict()
            runs = builtin_adoption_gate.may_run_now(NAME)
            strict = strict and read >= main and (read == main if runs else read)
        manager.sweep_completed_swap_leftovers(NAME)
        await _stage()
        manager.sweep_completed_swap_leftovers(NAME)
        kept = any(world.home.rglob("my-note.txt"))
        if not (strict and kept and _trusted(world.home) == [NAME]):
            failures.append((step, len(shots), strict, kept, _trusted(world.home)))
    assert failures == []


def _note_in_place(home) -> bool:
    return (home / "apps" / NAME / "my-note.txt").is_file()


async def test_an_app_the_blanket_setting_runs_is_left_until_it_cannot_run(world, monkeypatch):
    from kiro_crew.apps import routes

    await _adopt()
    (manager.app_dir(NAME) / "my-note.txt").write_text("local edit", encoding="utf-8")
    _drop(world.home, *_TRUST_KEYS)

    async def stop(name):
        raise AssertionError("a running app is never stopped")

    monkeypatch.setattr(routes, "_stop_backend_and_observe", stop)
    _blanket(world.home, True)

    assert await _stage() == {NAME: "skipped"}
    assert _note_in_place(world.home) and _backups(world.home) == []
    assert _trusted(world.home) == [] and read_adoption_markers() == {}
    # Still served, and Update takes it.
    assert await routes._app_may_run_after_install(NAME)
    assert execution.app_execution_denied(NAME, action="activate") is None
    assert execution.repository_bound_grant_denied(NAME, repository=REPOSITORY) is None
    assert install._adoption_pending(NAME) is None

    _blanket(world.home, False)
    assert execution.app_execution_denied(NAME, action="activate") is not None
    assert await _stage() == {NAME: "healed"}
    assert _trusted(world.home) == [NAME] and not _note_in_place(world.home)


async def test_old_files_that_cannot_be_moved_are_not_swept(world, monkeypatch):
    await _adopt()
    dest = manager.app_dir(NAME)
    (dest / "my-note.txt").write_text("local edit", encoding="utf-8")
    _drop(world.home, *_TRUST_KEYS)

    def refuse(*_a, **_k):
        raise OSError(errno.ENOSPC, "no space")

    with monkeypatch.context() as full:
        full.setattr(manager_install.shutil, "move", refuse)
        assert await _stage() == {NAME: "healed"}
    manager.sweep_completed_swap_leftovers(NAME)

    [kept] = dest.parent.glob(f".kirocrew-update/.{NAME}-kept-*")
    assert (kept / "my-note.txt").read_text(encoding="utf-8") == "local edit"


class _Kill(BaseException):
    pass


async def test_a_kill_before_the_old_files_move_keeps_them(world, monkeypatch):
    await _adopt()
    dest = manager.app_dir(NAME)
    (dest / "my-note.txt").write_text("local edit", encoding="utf-8")
    _drop(world.home, *_TRUST_KEYS)

    def killed(*_a, **_k):
        raise _Kill

    with monkeypatch.context() as killing:
        killing.setattr(manager_install.shutil, "move", killed)
        with pytest.raises(_Kill):
            await _stage()
    # The killed process was this one, which the sweep always reads as alive.
    monkeypatch.setattr(manager_adopt, "_leftover_owner_dead", lambda _stem: True)
    manager.sweep_completed_swap_leftovers(NAME)

    [kept] = dest.parent.glob(f".kirocrew-update/.{NAME}-kept-*")
    assert (kept / "my-note.txt").read_text(encoding="utf-8") == "local edit"
    assert not manager_adopt._SWAP_LEFTOVER_RE.fullmatch(kept.name)
    assert await _stage() == {NAME: "healed"}
    assert _trusted(world.home) == [NAME]


async def test_a_marker_put_back_during_the_swap_is_not_granted(world, monkeypatch):
    await _adopt()
    marker = agent_section(world.home)["apps_builtin_adoption"]
    _drop(world.home, *_TRUST_KEYS)
    real = builtin_adoption_heal._recorded_elsewhere

    def put_back(pin):
        path = world.home / "config.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw.setdefault("agent", {})["apps_builtin_adoption"] = marker
        path.write_text(json.dumps(raw), encoding="utf-8")
        _invalidate_config_cache()
        return real(pin)

    monkeypatch.setattr(builtin_adoption_heal, "_recorded_elsewhere", put_back)

    assert await _stage() == {NAME: "heal_failed"}
    assert _trusted(world.home) == []
