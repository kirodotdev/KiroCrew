"""An app whose update was killed is back at the next start, at the old version and whole.

The kill is a ``BaseException`` out of one step of the swap, so no rollback runs. What the
update replaces outside the app's folder (approved permissions, startup approval, the
owner's disable, the UI script copy) must come back with the files.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from app_manager_helpers import app_home_fixture  # noqa: F401 - fixture
from app_manager_helpers import _make_app_source

from kiro_crew.apps import (
    bot_grant_store,
    interrupted_updates,
    manager,
    manager_adopt,
    manager_records,
    protected_app_state,
    protected_app_ui,
    startup_modules,
)
from kiro_crew.memory_provider import consent

NAME = "test-app"
STARTUP = '{"approved": "1.0.0"}'


class _HardKill(BaseException):
    """Stands in for the process dying: no ``except Exception`` arm catches it."""


def _source(tmp_path: Path, version: str, **manifest: Any) -> Path:
    api = ["/api/status"] if version == "1.0.0" else ["/api/status", "/api/apps"]
    fields = {"permissions": {"api": api}, "ui": {"startup": "app.js"}, **manifest}
    src = _make_app_source(tmp_path / version, version=version, **fields)
    (src / "ui").mkdir()
    (src / "ui" / "app.js").write_text(f"v = {version!r}", encoding="utf-8")
    return src


def _outside() -> dict[str, object]:
    copy = protected_app_ui.copy_root(NAME)
    return {
        "grants": protected_app_state.read_grants_text(NAME),
        "startup": protected_app_state.read_startup_text(NAME),
        "disabled": protected_app_state.owner_disabled(NAME),
        "scripts": {p.name: p.read_text(encoding="utf-8") for p in copy.rglob("*.js")},
    }


def _installed(tmp_path: Path) -> dict[str, object]:
    assert manager.install_app(_source(tmp_path, "1.0.0")).ok
    assert manager.enable_app(NAME).ok
    protected_app_state.write_startup_text(NAME, STARTUP)
    return _outside()


#: The step of the swap the kill replaces: the record is out and the old files are not; all
#: are out; the scripts are copied and the permissions are not; only the record is missing.
KILLS = ["_rename_pinned", "_move_in_new_entries", "_write_approved_grants", "_write_installed"]


def _once_then(kill: Callable[..., None]) -> Callable[..., None]:
    """The real ``write_update_stem`` for the note an update writes, *kill* for its removal."""
    real = protected_app_state.write_update_stem

    def _write(name: str, stem: str | None, prior: Any = None) -> None:
        real(name, stem, prior) if stem is not None else kill()

    return _write


def _kill_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str, **manifest: Any
) -> None:
    source = _source(tmp_path, "2.0.0", **manifest)

    def _die(*_args: object, **_kwargs: object) -> None:
        raise _HardKill

    with monkeypatch.context() as killing:
        killing.setattr(manager_records._UpdateMarker, "__exit__", lambda *_a: None)
        killing.setattr(manager, step, _die)
        with pytest.raises(_HardKill):
            manager.update_app(source)
    assert manager._read_installed(NAME) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("step", KILLS)
async def test_the_next_start_brings_the_old_version_back_whole(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    before = _installed(tmp_path)
    _kill_update(tmp_path, monkeypatch, step)

    await interrupted_updates.recover_all()

    (app,) = [a for a in manager.list_apps() if a["name"] == NAME]
    assert (app["version"], app["enabled"]) == ("1.0.0", True)
    manifest = json.loads((manager.app_dir(NAME) / "app.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "1.0.0"
    assert _outside() == before
    assert manager.swap_leftover_names() == []
    assert manager.update_app(_source(tmp_path / "again", "2.0.0")).ok


@pytest.mark.asyncio
async def test_a_kill_before_the_script_copy_takes_no_older_copy(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _installed(tmp_path)
    # A kill just after an earlier update's record leaves the copy before it set aside.
    older = protected_app_ui.copy_root(NAME).with_name(f".old-{NAME}-0badf00d")
    older.mkdir()
    (older / "app.js").write_text("v = 'older'", encoding="utf-8")
    _kill_update(tmp_path, monkeypatch, "_move_in_new_entries")

    await interrupted_updates.recover_all()

    assert _outside() == before


def test_a_kill_after_the_new_record_leaves_no_older_script_copy(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(tmp_path)

    def _die(*_args: object, **_kwargs: object) -> None:
        raise _HardKill

    with monkeypatch.context() as killing:
        killing.setattr(manager_records._UpdateMarker, "__exit__", lambda *_a: None)
        killing.setattr(protected_app_ui, "discard", _die)
        with pytest.raises(_HardKill):
            manager.update_app(_source(tmp_path, "2.0.0"))
    assert protected_app_ui._set_aside_copies(NAME)
    monkeypatch.setattr(manager_adopt, "_leftover_owner_dead", lambda _stem: True)

    assert manager.recover_interrupted_adoption(NAME) is False
    assert manager.sweep_completed_swap_leftovers(NAME)

    assert protected_app_ui._set_aside_copies(NAME) == []
    copy = protected_app_ui.copy_root(NAME) / "app.js"
    assert copy.read_text(encoding="utf-8") == "v = '2.0.0'"


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["install", "install-uninstall"])
async def test_a_killed_update_never_comes_back_over_a_later_install_or_uninstall(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    _installed(tmp_path)
    _kill_update(tmp_path, monkeypatch, "_write_installed")
    assert manager.install_app(_source(tmp_path / "again", "2.0.0")).ok
    if then == "install-uninstall":
        assert manager.uninstall_app(NAME).ok

    await interrupted_updates.recover_all()

    record = manager._read_installed(NAME)
    assert (record.version if record else None) == ("2.0.0" if then == "install" else None)


def _set_api(*entries: str) -> None:
    stored = json.loads(protected_app_state.read_grants_text(NAME) or "{}")
    protected_app_state.write_grants_text(NAME, json.dumps({**stored, "api": list(entries)}))


def _revoke_startup() -> None:
    # What ``kirocrew app startup --revoke`` runs; it needs no install record.
    assert "error" not in startup_modules.set_approval(NAME, False)


#: What changed while only the update was dead, and what the old version then holds:
#: its approved ``api`` entries, whether its startup approval stands, and whether it is on.
LATER = {
    "startup revoked": (_revoke_startup, ["/api/status"], False, True),
    "permission taken back": (lambda: _set_api(), [], True, True),
    "permission given to the new version": (
        lambda: _set_api("/api/status", "/api/apps"),
        ["/api/status"],
        True,
        True,
    ),
    "turned off": (
        lambda: protected_app_state.set_owner_disabled(NAME, True),
        ["/api/status"],
        True,
        False,
    ),
    "set damaged": (
        lambda: protected_app_state.write_grants_text(NAME, "{"),
        [],
        True,
        True,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", LATER)
async def test_the_tighter_of_the_old_value_and_a_later_change_stands(
    app_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    _installed(tmp_path)
    _kill_update(tmp_path, monkeypatch, "_write_installed")
    later: Callable[[], None]
    later, api, startup, on = LATER[change]
    later()

    await interrupted_updates.recover_all()

    assert manager._read_approved_grants(NAME)["api"] == api
    assert (protected_app_state.read_startup_text(NAME) == STARTUP) is startup
    (app,) = [a for a in manager.list_apps() if a["name"] == NAME]
    assert (app["version"], app["enabled"]) == ("1.0.0", on)


@pytest.mark.asyncio
async def test_a_second_try_gives_back_nothing_the_first_withheld(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = {"api": ["/api/status", "/api/apps"]}
    assert manager.install_app(_source(tmp_path, "1.0.0", permissions=held)).ok
    assert manager.enable_app(NAME).ok
    kept = {"api": ["/api/status"]}
    _kill_update(tmp_path, monkeypatch, "_write_installed", permissions=kept)
    # Both hold only /api/status, which is also exactly what the update wrote.
    _set_api("/api/status", "/api/crons")

    def _die(*_args: object, **_kwargs: object) -> None:
        raise _HardKill

    with monkeypatch.context() as killing:
        killing.setattr(protected_app_state, "set_owner_disabled", _die)
        with pytest.raises(_HardKill):
            interrupted_updates.restore_outside_the_tree(NAME)
    assert manager._read_approved_grants(NAME)["api"] == ["/api/status"]

    await interrupted_updates.recover_all()

    assert manager._read_installed(NAME) is not None
    assert manager._read_approved_grants(NAME)["api"] == ["/api/status"]


@pytest.mark.asyncio
async def test_what_the_killed_update_wrote_itself_is_undone(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _installed(tmp_path)
    # Gives up its one permission, and asks for session control, which turns it off.
    asks = {"permissions": {"api": [], "sessionApproval": True}}
    _kill_update(tmp_path, monkeypatch, "_write_installed", **asks)
    assert protected_app_state.owner_disabled(NAME)
    assert manager._read_approved_grants(NAME)["api"] == []

    await interrupted_updates.recover_all()

    assert _outside() == before


@pytest.mark.asyncio
async def test_a_kill_while_the_new_files_are_copied_leaves_the_app_on(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _installed(tmp_path)
    source = _source(tmp_path, "2.0.0", permissions={"sessionApproval": True})

    def _die(*_args: object, **_kwargs: object) -> None:
        raise _HardKill

    with monkeypatch.context() as killing:
        killing.setattr(manager_records._UpdateMarker, "__exit__", lambda *_a: None)
        killing.setattr(manager, "copy_app_tree_as_installed", _die)
        with pytest.raises(_HardKill):
            manager.update_app(source)

    await interrupted_updates.recover_all()

    assert _outside() == before


@pytest.mark.asyncio
async def test_an_uninstall_killed_after_the_files_are_gone_stays_an_uninstall(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(tmp_path)
    remove = manager._rmtree_app_dir

    def _die(*_args: object, **_kwargs: object) -> None:
        raise _HardKill

    def _remove_and_die(folder: Path) -> None:
        remove(folder)
        raise _HardKill

    with monkeypatch.context() as killing:
        killing.setattr(manager_records._UpdateMarker, "__exit__", lambda *_a: None)
        # The new record is written; what names the old tree is not cleared yet.
        killing.setattr(protected_app_state, "write_update_stem", _once_then(_die))
        with pytest.raises(_HardKill):
            manager.update_app(_source(tmp_path, "2.0.0"))
    assert interrupted_updates.recorded_updates() == [NAME]
    with monkeypatch.context() as killing:
        killing.setattr(manager, "_rmtree_app_dir", _remove_and_die)
        with pytest.raises(_HardKill):
            manager.uninstall_app(NAME)

    await interrupted_updates.recover_all()

    assert manager._read_installed(NAME) is None


@pytest.mark.asyncio
async def test_a_failed_reinstall_leaves_no_record_without_its_files(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(tmp_path)
    _kill_update(tmp_path, monkeypatch, "_rename_pinned")

    def _full(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as failing:
        failing.setattr(manager, "_copy_app_tree", _full)
        assert not manager.install_app(_source(tmp_path / "again", "2.0.0")).ok

    await interrupted_updates.recover_all()

    assert manager._read_installed(NAME) is None


@pytest.mark.parametrize("removal", ["install", "uninstall"])
def test_an_update_record_that_stays_stops_the_removal_before_any_file(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, removal: str
) -> None:
    _installed(tmp_path)
    if removal == "install":
        _kill_update(tmp_path, monkeypatch, "_rename_pinned")
    else:
        protected_app_state.write_update_stem(NAME, "1-0badf00d")
    files = sorted(manager.app_dir(NAME).rglob("*"))

    def _refuse(_folder: Path) -> None:
        raise OSError("no sync")

    monkeypatch.setattr(protected_app_state, "fsync_dir", _refuse)
    if removal == "install":
        result = manager.install_app(_source(tmp_path / "again", "2.0.0"))
    else:
        result = manager.uninstall_app(NAME)

    assert not result.ok
    assert sorted(manager.app_dir(NAME).rglob("*")) == files


#: Where the install is refused, and what a refusal there may take from the owner: a disk
#: error in the removals themselves can lose what an earlier one removed, never the sites.
REFUSALS = {
    "data name taken": set(),
    "note": set(),
    "data in use": set(),
    "consent": set(),
    "bots": {"consent"},
    "sites": {"consent", "bots"},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["_rename_pinned", "_write_installed"])
@pytest.mark.parametrize("refusal", REFUSALS)
async def test_a_refused_install_leaves_the_old_app_to_the_next_start(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refusal: str, step: str
) -> None:
    _installed(tmp_path)
    record = manager._read_installed(NAME)
    assert record is not None
    since = record.installedAt
    kept = manager.app_dir(NAME) / "data" / "kept.txt"
    kept.write_text("mine", encoding="utf-8")
    bot_grant_store.write_granted_bots(NAME, since, ["mate"])
    consent.grant_egress(f"app:{NAME}/memory", "1.0.0", since)
    with protected_app_state.owner_browser_sites_update(NAME, since) as sites:
        sites["disabled"] = ["https://off.example.com"]
    decided = protected_app_state.read_owner_browser_sites(NAME, since)
    _kill_update(tmp_path, monkeypatch, step)
    note = protected_app_state._read_update_record(NAME)

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("in use")

    real_rename = manager.rename_with_retry
    aside = manager.app_dir(NAME).parent / f".{NAME}-data-tmp"
    with monkeypatch.context() as failing:
        if refusal == "data name taken":
            aside.write_text("", encoding="utf-8")
        elif refusal == "note":
            failing.setattr(protected_app_state, "fsync_dir", _fail)
        elif refusal == "data in use":
            failing.setattr(
                manager,
                "rename_with_retry",
                lambda src, dst, *a, **k: (_fail if dst == aside else real_rename)(
                    src, dst, *a, **k
                ),
            )
        elif refusal == "consent":
            failing.setattr(consent, "revoke_app", _fail)
        elif refusal == "bots":
            failing.setattr(bot_grant_store, "remove_granted_bots", _fail)
        else:
            failing.setattr(protected_app_state, "forget_owner_browser_sites", _fail)
        assert not manager.install_app(_source(tmp_path / "again", "2.0.0")).ok
    if refusal == "data name taken":
        aside.unlink()

    assert note is not None
    assert protected_app_state._read_update_record(NAME) == note
    assert kept.read_text(encoding="utf-8") == "mine"
    assert not aside.exists()

    await interrupted_updates.recover_all()

    back = manager._read_installed(NAME)
    assert back is not None and back.version == "1.0.0"
    assert kept.read_text(encoding="utf-8") == "mine"
    assert decided["disabled"] == ["https://off.example.com"]
    assert protected_app_state.read_owner_browser_sites(NAME, since) == decided
    lost = REFUSALS[refusal]
    assert bot_grant_store.read_granted_bots(NAME, since) == ([] if "bots" in lost else ["mate"])
    grants = [grant["provider_id"] for grant in consent.read_grants()]
    assert grants == ([] if "consent" in lost else [f"app:{NAME}/memory"])


@pytest.mark.asyncio
async def test_an_app_another_process_holds_is_left_for_the_next_start(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _installed(tmp_path)
    _kill_update(tmp_path, monkeypatch, "_write_installed")
    monkeypatch.setattr(interrupted_updates, "_LOCK_WAIT_SECONDS", 0.0)

    # Held by this thread; the recovery runs in a worker thread, so it has to wait.
    with manager.app_record_lock(NAME):
        await interrupted_updates.recover_all()
        assert manager._read_installed(NAME) is None

    await interrupted_updates.recover_all()
    assert _outside() == before


def test_a_finished_update_leaves_nothing_for_the_start_to_look_at(
    app_home: Path, tmp_path: Path
) -> None:
    assert interrupted_updates.recorded_updates() == []
    _installed(tmp_path)
    assert manager.update_app(_source(tmp_path, "2.0.0")).ok
    assert interrupted_updates.recorded_updates() == []


@pytest.mark.asyncio
async def test_approvals_that_cannot_be_put_back_keep_the_app_away_until_they_can(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _installed(tmp_path)
    _kill_update(tmp_path, monkeypatch, "_write_installed")

    def _refuse(*_args: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as refusing:
        refusing.setattr(protected_app_state, "write_grants_text", _refuse)
        await interrupted_updates.recover_all()
        assert manager._read_installed(NAME) is None

    await interrupted_updates.recover_all()
    assert manager._read_installed(NAME) is not None
    assert _outside() == before
