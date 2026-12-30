"""An app whose update was killed is back at the next start, at the old version and whole.

The kill is a ``BaseException`` out of one step of the swap, so no rollback runs. What the
update replaces outside the app's folder (approved permissions, startup approval, the
owner's disable, the UI script copy) must come back with the files.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from app_manager_helpers import app_home_fixture  # noqa: F401 - fixture
from app_manager_helpers import _make_app_source

from kiro_crew.apps import (
    interrupted_updates,
    manager,
    manager_adopt,
    manager_records,
    protected_app_state,
    protected_app_ui,
)

NAME = "test-app"
STARTUP = '{"approved": "1.0.0"}'


class _HardKill(BaseException):
    """Stands in for the process dying: no ``except Exception`` arm catches it."""


def _source(tmp_path: Path, version: str) -> Path:
    api = ["/api/status"] if version == "1.0.0" else ["/api/status", "/api/apps"]
    src = _make_app_source(tmp_path / version, version=version, permissions={"api": api})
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


def _kill_update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    source = _source(tmp_path, "2.0.0")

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


@pytest.mark.asyncio
async def test_approvals_that_cannot_be_put_back_keep_the_app_away_until_they_can(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _installed(tmp_path)
    _kill_update(tmp_path, monkeypatch, "_write_installed")

    def _refuse(*_args: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as refusing:
        refusing.setattr(protected_app_state, "write_startup_text", _refuse)
        await interrupted_updates.recover_all()
        assert manager._read_installed(NAME) is None

    await interrupted_updates.recover_all()
    assert manager._read_installed(NAME) is not None
    assert _outside() == before
