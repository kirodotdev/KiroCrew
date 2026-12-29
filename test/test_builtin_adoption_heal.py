"""An adoption the config lost is put back by adopting the app again."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
import subprocess
import sys
import threading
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
from trusted_apps_api_helpers import _client as trusted_apps_client

from kiro_crew import platform_compat
from kiro_crew.apps import (
    backend,
    boot_latch,
    bridges,
    bridges_mcp,
)
from kiro_crew.apps import builtin_adoption as adoption
from kiro_crew.apps import (
    builtin_adoption_apply,
    builtin_adoption_gate,
    builtin_adoption_heal,
    builtin_host_grants,
    execution,
    hooks_integration,
    manager,
    manager_adopt,
    manager_install,
    protected_app_state,
)
from kiro_crew.apps.backend_runtime import pidfile, startup
from kiro_crew.apps.builtin_adoption_state import read_adoption_markers
from kiro_crew.apps.manager_tree import ensure_update_staging_dir
from kiro_crew.apps.registry_pipeline import install
from kiro_crew.apps.routes_listing import _stamp_installed_trust_repository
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


async def _boot() -> None:
    """A new gateway process up to the listener: the apply pass, then the app pass."""
    boot_latch.reset()
    await adoption.apply_builtin_adoptions()
    boot_latch.settled()


async def _stage():
    if boot_latch.held() is None:
        await _boot()
    return await adoption.run_staging_pass(now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc))


async def _adopt() -> None:
    await _stage()
    assert await adoption.apply_builtin_adoptions() == {NAME: "applied"}
    boot_latch.reset()  # what comes next is after a restart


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
    (dest / "data").rename(dest.parent / f".{NAME}-data-tmp")  # rename-ok: plants a killed swap
    secret_tmp = dest.parent / f".{NAME}-secret-tmp"
    (dest / ".app_secret").rename(secret_tmp)  # rename-ok: plants a killed swap
    dest.rename(retired)  # rename-ok: plants a killed swap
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


async def test_a_healed_app_with_host_grants_starts_in_the_same_boot(world, monkeypatch):
    await _adopt()
    _drop(world.home, *_TRUST_KEYS)
    calls: list[str] = []

    async def _record(name, *, state):
        calls.append(name)

    monkeypatch.setattr(builtin_adoption_apply, "frozen_limit_input", lambda _pin, _key: {"x": 1})
    monkeypatch.setattr(builtin_adoption_apply, "wheel_copy_ships", lambda _name: False)
    monkeypatch.setattr(builtin_adoption_apply, "_start_swapped", _record)

    assert await _stage() == {NAME: "healed"}
    assert _trusted(world.home) == [NAME]
    await builtin_adoption_apply._start_healed(NAME, state=None)
    assert calls == [NAME]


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
        assert platform_compat.rmtree_force(world.home)  # git packs are read-only
        shutil.copytree(shot, world.home, symlinks=True)
        if marker_restored:  # the owner put an earlier config back before the restart
            (world.home / "config.json").write_text(adopted_config, encoding="utf-8")
        _invalidate_config_cache()
        boot_latch.reset()  # a new process
        strict = _strict()  # nothing recovered yet
        await _boot()
        snapshot = _strict()
        for on in (True, False):  # the start read, under each setting
            _blanket(world.home, on)
            read, main = _strict(), _main_strict()
            runs = builtin_adoption_gate.may_run_now(NAME)
            strict = strict and read >= main and read == snapshot and (runs or read)
        manager.sweep_completed_swap_leftovers(NAME)
        await _boot()  # the readings above asked the gate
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
    assert await _stage() == {NAME: "skipped"}, "it ran in this boot"
    await _boot()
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


async def _lost(world) -> None:
    """An adopted app whose grant is gone, at a restart."""
    await _adopt()
    (manager.app_dir(NAME) / "my-note.txt").write_text("local edit", encoding="utf-8")
    _drop(world.home, *_TRUST_KEYS)
    await _boot()


def _untouched(world) -> bool:
    return _note_in_place(world.home) and _backups(world.home) == [] and _trusted(world.home) == []


async def test_a_grant_back_after_boot_keeps_the_strict_paths_and_swaps_nothing(world, monkeypatch):
    """The gateway read its strict paths while the app could not run."""
    await _adopt()
    _give_host_grants(monkeypatch)
    config = (world.home / "config.json").read_text(encoding="utf-8")
    _drop(world.home, *_TRUST_KEYS)
    await _boot()

    (world.home / "config.json").write_text(config, encoding="utf-8")
    _invalidate_config_cache()

    assert _strict(), "what the middleware reads later stays strict"


@pytest.mark.parametrize("asked", [execution.app_execution_denied, None], ids=["audited", "quiet"])
async def test_an_app_that_was_allowed_once_this_boot_is_not_healed(world, asked):
    """Allowed, then not: its old process may still run."""
    await _lost(world)
    _blanket(world.home, True)
    if asked is None:
        assert execution.third_party_ceiling_closed(NAME) is None
    else:
        assert asked(NAME, action="activate") is None
    _blanket(world.home, False)

    assert await _stage() == {NAME: "skipped"}
    assert _untouched(world)


@pytest.mark.parametrize("unreadable", [False, True])
async def test_a_backend_on_record_before_the_boot_waits_for_a_restart(
    world, monkeypatch, caplog, unreadable
):
    """The row is read before anything can reap it, so the reap's outcome is not trusted."""
    await _adopt()
    (manager.app_dir(NAME) / "my-note.txt").write_text("local edit", encoding="utf-8")
    _drop(world.home, *_TRUST_KEYS)
    path = pidfile._pidfile_path()
    path.write_text("{" if unreadable else json.dumps({NAME: {"pid": 0}}), encoding="utf-8")
    real = builtin_adoption_apply.apply_all

    async def _drops_the_row(**kwargs):
        path.write_text("{}", encoding="utf-8")  # as ending a backend does, in the apply pass
        return await real(**kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(builtin_adoption_apply, "apply_all", _drops_the_row)
        await _boot()
    path.write_text("{}", encoding="utf-8")  # and as the reap does

    with caplog.at_level("WARNING", logger=builtin_adoption_heal.__name__):
        assert await _stage() == {NAME: "skipped"}

    reason = (
        "the app backend pidfile could not be read"
        if unreadable
        else "an earlier backend of it is on record"
    )
    assert [r.getMessage() for r in caplog.records if "waits for a restart" in r.getMessage()] == [
        f"The adoption of {NAME} waits for a restart: {reason}"
    ]
    assert _untouched(world)
    await _boot()
    assert await _stage() == {NAME: "healed"}


async def test_a_clean_gateway_stop_leaves_no_row(world):
    """So the heal runs on the very next start after one."""
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        start_new_session=True,
    )
    try:
        started = pidfile._record_app_pid(NAME, child.pid, 1)
        backend._processes[NAME] = backend.AppProcess(
            app_name=NAME, port=1, pid=child.pid, proc=child, pid_start_time=started
        )
        assert NAME in pidfile._read_pidfile()

        await hooks_integration._stop_spawned_backends()

        assert pidfile._read_pidfile() == {} and child.poll() is not None
    finally:
        backend._processes.pop(NAME, None)
        child.kill()
        child.wait(timeout=30)


@pytest.mark.parametrize("cancel", [False, True])
async def test_a_start_during_a_heal_is_refused_and_the_claim_is_released(
    world, monkeypatch, cancel
):
    await _lost(world)
    swapping, release = asyncio.Event(), asyncio.Event()
    real = builtin_adoption_heal.write_grant_and_marker

    async def held_write(*args, **kwargs):
        swapping.set()
        await asyncio.wait_for(release.wait(), 30)
        return await real(*args, **kwargs)

    monkeypatch.setattr(builtin_adoption_heal, "write_grant_and_marker", held_write)
    heal = asyncio.create_task(_stage())
    await asyncio.wait_for(swapping.wait(), 30)
    _blanket(world.home, True)  # something allows the app while the heal runs

    # Asked on the event loop, while the heal holds the claim: answered at once.
    assert execution.app_execution_denied(NAME, action="activate") is not None
    if cancel:
        heal.cancel()
        with pytest.raises(asyncio.CancelledError):
            await heal
    else:
        release.set()
        assert await heal == {NAME: "healed"}

    assert execution.app_execution_denied(NAME, action="activate") is None


def test_the_latch_mutex_is_not_held_while_the_gate_is_asked(world):
    boot_latch.reset()
    done = threading.Event()

    def _hold() -> None:
        boot_latch.hold((n for n in [NAME] if boot_latch.admit(n)), frozenset())
        done.set()

    threading.Thread(target=_hold, daemon=True).start()
    assert done.wait(30)


@pytest.mark.parametrize("where", ["_mcp_json_path", "_LEGACY_SHARED_MCP_PATH", "unreadable", None])
async def test_an_app_whose_entries_boot_could_not_remove_is_not_healed(
    world, monkeypatch, tmp_path, where
):
    await _adopt()
    _drop(world.home, *_TRUST_KEYS)
    boot_latch.reset()
    await adoption.apply_builtin_adoptions()
    agent, shared = tmp_path / "kirocrew.json", tmp_path / "mcp.json"
    monkeypatch.setattr(bridges, "_mcp_json_path", lambda: agent)
    monkeypatch.setattr(bridges_mcp, "_LEGACY_SHARED_MCP_PATH", shared)
    left = json.dumps({"mcpServers": {f"{NAME}:tool": {"command": "x"}}})
    if where == "unreadable":
        agent.write_text("{", encoding="utf-8")
    elif where:
        (agent if where == "_mcp_json_path" else shared).write_text(left, encoding="utf-8")

    boot_latch.mark_entries_left([{"name": NAME, "enabled": True}], {NAME: None}, set())

    assert await _stage() == {NAME: "healed" if where is None else "skipped"}


async def test_an_app_left_unhealed_is_still_allowed_from_its_own_page(world):
    """The consent the app page posts, for an app the heal skips on every boot."""
    await _lost(world)
    boot_latch.mark(NAME)
    assert await _stage() == {NAME: "skipped"}
    row = _stamp_installed_trust_repository(dict(manager.get_app(NAME)))
    assert row["trustRepository"] == REPOSITORY

    async with trusted_apps_client() as client:
        answer = await client.post(
            f"/api/security/trusted-apps/{NAME}", json={"repository": row["trustRepository"]}
        )
        assert answer.status == 200, await answer.text()

    assert execution.app_execution_denied(NAME, action="activate") is None
    assert _trusted(world.home) == [NAME] and _backups(world.home) == []


@pytest.mark.parametrize("broken", [None, "removal", "write"])
async def test_the_boot_app_pass_decides_whether_a_heal_may_claim(world, monkeypatch, broken):
    """The real order: apply pass, then the pass that settles every app."""
    await _adopt()
    _drop(world.home, *_TRUST_KEYS)
    boot_latch.reset()
    await adoption.apply_builtin_adoptions()

    def _fail(*_args, **_kwargs):
        raise OSError("read-only")

    if broken == "removal":
        monkeypatch.setattr(bridges, "_deregister_mcp_servers", _fail)
    elif broken == "write":
        monkeypatch.setattr(bridges, "one_agent_config_write", _fail)
    await asyncio.to_thread(startup._settle_app_resources, manager.list_apps())

    assert await _stage() == {NAME: "skipped" if broken else "healed"}


async def test_a_cancelled_heal_keeps_the_claim_until_the_swap_ends(world, monkeypatch):
    await _lost(world)
    swapping, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    real = manager.readopt_record

    def held_swap(*args, **kwargs):
        loop.call_soon_threadsafe(swapping.set)
        assert release.wait(30)
        return real(*args, **kwargs)

    monkeypatch.setattr(manager, "readopt_record", held_swap)
    heal = asyncio.create_task(_stage())
    await asyncio.wait_for(swapping.wait(), 30)
    _blanket(world.home, True)
    for _ in range(2):
        heal.cancel()
        await asyncio.sleep(0)

    assert not heal.done()
    assert execution.app_execution_denied(NAME, action="activate") is not None
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await heal
    assert execution.app_execution_denied(NAME, action="activate") is None


@pytest.mark.parametrize(("listed", "entry"), [(True, False), (False, True), (False, False)])
async def test_the_entry_check_reads_a_commented_file_and_every_held_app(
    world, monkeypatch, tmp_path, listed, entry
):
    await _adopt()
    _drop(world.home, *_TRUST_KEYS)
    boot_latch.reset()
    await adoption.apply_builtin_adoptions()
    shared = tmp_path / "mcp.json"
    monkeypatch.setattr(bridges, "_mcp_json_path", lambda: tmp_path / "kirocrew.json")
    monkeypatch.setattr(bridges_mcp, "_LEGACY_SHARED_MCP_PATH", shared)
    name = f"{NAME}:tool" if entry else "mine"
    shared.write_text('{// mine\n"mcpServers": {"%s": {},},}' % name, encoding="utf-8")
    rows = [{"name": NAME, "enabled": True}] if listed else []

    boot_latch.mark_entries_left(rows, {NAME: None} if listed else {}, set())

    assert await _stage() == {NAME: "skipped" if entry else "healed"}
