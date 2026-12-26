"""The archive sweep and the memory-backup rotation delete nothing on a defaults read.

``KiroCrewConfig.load()`` answers a ``config.json`` or ``config.local.json`` that does
not parse with the declared defaults and marks the snapshot. Both passes below delete
by a setting the owner may have raised (``session.archive_retention_days`` of -1,
``memory.backup_keep`` above 7), so a pass that acted on the defaults would delete
what the owner kept. Each case is run with the broken text in each file, and with a
parseable file as the control that the pass still runs.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import history_files
from kiro_crew import memory_backup as mb
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, resolve_store_path

pytestmark = pytest.mark.xdist_group("memory_backup")

_DAY = 86400


def _point_home_at(
    monkeypatch: pytest.MonkeyPatch, home: Path, base: str, local: str | None
) -> None:
    """Make *home* the data home with *base* as ``config.json`` and *local* as the overlay."""
    import kiro_crew.config.paths as paths
    from kiro_crew import memory_stores
    from kiro_crew.config.loader import _invalidate_config_cache

    home = home.resolve()
    (home / "config.json").write_text(base, encoding="utf-8")
    if local is not None:
        (home / "config.local.json").write_text(local, encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    monkeypatch.setattr(paths, "_config_dir_memo", None, raising=False)
    monkeypatch.setattr(memory_stores, "_DECLARED_MEMO", None, raising=False)
    _invalidate_config_cache()


def _layers(setting: dict, broken: str | None) -> tuple[str, str | None]:
    """``(config.json, config.local.json)`` holding *setting*, one of them torn when *broken*."""
    good = json.dumps(setting)
    torn = good[:-1] + ",}"
    if broken == "base":
        return torn, None
    if broken == "overlay":
        return "{}", torn
    return good, None


# --- the archive retention sweep ---------------------------------------------------


@pytest.fixture
def sweep_recorder(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The retention values the crew-log half of the sweep was handed."""
    from kiro_crew.crew_log import store

    calls: list[int] = []
    monkeypatch.setattr(store, "sweep_expired", lambda days, now=None: calls.append(days))
    monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
    return calls


def _old_segments(sessions: Path, count: int = 2) -> list[Path]:
    adir = sessions / "archive"
    adir.mkdir(parents=True)
    # flake-ok: the sweep compares mtimes to the real clock, so the backdating reads it too
    forty_days_ago = time.time() - 40 * _DAY
    made = []
    for i in range(count):
        seg = adir / f"dashboard_chat-{i}__2026110{i + 1}-000000.jsonl"
        seg.write_text("{}\n", encoding="utf-8")
        os.utime(seg, (forty_days_ago, forty_days_ago))
        made.append(seg)
    return made


@pytest.mark.parametrize("broken", ["base", "overlay"])
@pytest.mark.parametrize("days", [-1, 30])
def test_the_archive_sweep_deletes_nothing_while_a_config_file_does_not_parse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sweep_recorder: list[int],
    broken: str,
    days: int,
) -> None:
    _point_home_at(
        monkeypatch, tmp_path, *_layers({"session": {"archive_retention_days": days}}, broken)
    )
    sessions = tmp_path / "sessions"
    segments = _old_segments(sessions)

    assert history_files._cleanup_old_archives(base=sessions) == 0

    assert all(seg.exists() for seg in segments)
    assert sweep_recorder == []


@pytest.mark.parametrize(("days", "left", "swept"), [(-1, 2, []), (30, 0, [30]), (0, 0, [0])])
def test_a_parseable_retention_setting_still_decides_the_sweep(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sweep_recorder: list[int],
    days: int,
    left: int,
    swept: list[int],
) -> None:
    _point_home_at(
        monkeypatch, tmp_path, *_layers({"session": {"archive_retention_days": days}}, None)
    )
    sessions = tmp_path / "sessions"
    segments = _old_segments(sessions)

    history_files._cleanup_old_archives(base=sessions)

    assert sum(seg.exists() for seg in segments) == left
    assert sweep_recorder == swept


def test_a_failing_config_load_deletes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sweep_recorder: list[int]
) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    def refuse() -> None:
        raise OSError("config folder unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(refuse))
    sessions = tmp_path / "sessions"
    segments = _old_segments(sessions)

    assert history_files._cleanup_old_archives(base=sessions) == 0

    assert all(seg.exists() for seg in segments)
    assert sweep_recorder == []


def test_the_sweep_after_the_file_is_fixed_catches_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sweep_recorder: list[int]
) -> None:
    _point_home_at(
        monkeypatch, tmp_path, *_layers({"session": {"archive_retention_days": 30}}, "base")
    )
    sessions = tmp_path / "sessions"
    segments = _old_segments(sessions)
    history_files._cleanup_old_archives(base=sessions)
    assert all(seg.exists() for seg in segments)

    _point_home_at(
        monkeypatch, tmp_path, *_layers({"session": {"archive_retention_days": 30}}, None)
    )
    monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
    history_files._cleanup_old_archives(base=sessions)

    assert not any(seg.exists() for seg in segments)
    assert sweep_recorder == [30]


# --- the memory-backup rotation ----------------------------------------------------


#: Stamped backups each case plants, past the default ``backup_keep``.
_OLD = 12


def _store_with_old_backups(count: int = _OLD) -> Path:
    """Open the default store and plant *count* stamped backups, one a day, all old."""
    from kiro_crew.vector_memory import VectorMemoryStore

    store = VectorMemoryStore()
    try:
        store.init()
        store.set_semantic("project.p", "v", 1.0, "user_explicit")
    finally:
        store.close()
    db = resolve_store_path(DEFAULT_MEMORY_STORE)
    out_dir = mb.backup_dir_for(db)
    out_dir.mkdir(parents=True, exist_ok=True)
    # flake-ok: the interval guard and the prune compare stamps to the real clock
    today = datetime.now(timezone.utc)
    for day in range(2, count + 2):
        stamp = (today - timedelta(days=day)).strftime("%Y%m%dT%H%M%SZ")
        (out_dir / f"{db.stem}.{stamp}.db").write_bytes(b"")
    return db


def _backups(db: Path) -> int:
    return len(mb.list_backups(db, stamped_only=True))


async def _heartbeat_pass() -> None:
    from unittest.mock import MagicMock

    from kiro_crew.heartbeat import HeartbeatService

    service = HeartbeatService(MagicMock(), consolidator=MagicMock())
    try:
        await service._back_up_memory()
    finally:
        service.stop()


def _cli_backup(keep: int | None) -> None:
    from kiro_crew.cli_commands import _memory_backup_cmd

    _memory_backup_cmd("backup", SimpleNamespace(keep=keep))


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["base", "overlay"])
async def test_the_heartbeat_takes_a_backup_and_prunes_nothing_on_a_defaults_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    _point_home_at(monkeypatch, tmp_path, *_layers({"memory": {"backup_keep": 30}}, broken))
    db = _store_with_old_backups()

    await _heartbeat_pass()

    assert _backups(db) == _OLD + 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("keep", "left"), [(30, _OLD + 1), (7, 7)])
async def test_a_parseable_backup_keep_still_rotates_the_heartbeat_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keep: int, left: int
) -> None:
    _point_home_at(monkeypatch, tmp_path, *_layers({"memory": {"backup_keep": keep}}, None))
    db = _store_with_old_backups()

    await _heartbeat_pass()

    assert _backups(db) == left


@pytest.mark.parametrize("broken", ["base", "overlay"])
def test_the_cli_without_keep_prunes_nothing_on_a_defaults_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _point_home_at(monkeypatch, tmp_path, *_layers({"memory": {"backup_keep": 30}}, broken))
    db = _store_with_old_backups()

    _cli_backup(None)

    assert _backups(db) == _OLD + 1
    assert "removed 0 old" in capsys.readouterr().out


@pytest.mark.parametrize("broken", ["base", None])
def test_a_keep_given_on_the_cli_still_prunes_to_that_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str | None
) -> None:
    _point_home_at(monkeypatch, tmp_path, *_layers({"memory": {"backup_keep": 30}}, broken))
    db = _store_with_old_backups()

    _cli_backup(5)

    assert _backups(db) == 5


def test_the_cli_takes_its_copy_and_prunes_nothing_when_the_config_load_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    _point_home_at(monkeypatch, tmp_path, *_layers({"memory": {"backup_keep": 30}}, None))
    db = _store_with_old_backups()

    def refuse() -> None:
        raise OSError("config folder unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(refuse))
    _cli_backup(None)

    assert _backups(db) == _OLD + 1


def test_an_unknown_keep_still_reclaims_a_stale_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _point_home_at(monkeypatch, tmp_path, *_layers({"memory": {"backup_keep": 30}}, "base"))
    db = _store_with_old_backups()
    stage = mb.backup_dir_for(db) / f".{db.stem}.killed.partial"
    stage.write_bytes(b"")
    # flake-ok: the stage cleanup compares its mtime to the real clock
    stale = time.time() - mb.STALE_STAGE_SECONDS - 60
    os.utime(stage, (stale, stale))

    _cli_backup(None)

    assert not stage.exists()
    assert _backups(db) == _OLD + 1


# --- a config.local.json that is there but does not read ---------------------------


#: Overlay shapes that do not read, and the one (a missing overlay) that is just absent.
_UNREAD_OVERLAYS = ["dangling-link", "unreadable", "directory", "empty"]


def _shape_overlay(monkeypatch: pytest.MonkeyPatch, home: Path, shape: str) -> None:
    """Put *shape* where ``config.local.json`` goes, over a base of ``{}``.

    The owner's setting lived only in the overlay, so every shape here leaves the
    load with the defaults for it. Each shape is made the same way on every host: the
    link is a symlink, or a junction on Windows, whose target is then removed; the
    unreadable file is refused at the loader's read, as a file the process may not open
    is, whatever the host's permission bits allow."""
    from kiro_crew.config import loader, loader_locations
    from kiro_crew.config.loader import _invalidate_config_cache
    from kiro_crew.testing.links import make_dir_link

    _point_home_at(monkeypatch, home, "{}", None)
    local = home.resolve() / "config.local.json"
    if shape == "dangling-link":
        target = home.resolve() / "moved-away"
        target.mkdir()
        make_dir_link(local, target)
        target.rmdir()
        assert os.path.lexists(local) and not local.exists()
    elif shape == "unreadable":
        local.write_text('{"memory": {"backup_keep": 30}}', encoding="utf-8")
        real_read = loader_locations.read_config_text

        def refuse_overlay(path: Path, **how: bool) -> str:
            if Path(path).name == "config.local.json":
                raise PermissionError(13, "Permission denied", str(path))
            return real_read(path, **how)

        monkeypatch.setattr(loader, "read_config_text", refuse_overlay)
        _invalidate_config_cache()
        assert loader.KiroCrewConfig.load()._overlay_unreadable is True
    elif shape == "directory":
        local.mkdir()
    elif shape == "empty":
        local.write_text("", encoding="utf-8")
    _invalidate_config_cache()


@pytest.mark.parametrize("shape", _UNREAD_OVERLAYS)
def test_the_archive_sweep_deletes_nothing_while_the_overlay_does_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sweep_recorder: list[int], shape: str
) -> None:
    _shape_overlay(monkeypatch, tmp_path, shape)
    sessions = tmp_path / "sessions"
    segments = _old_segments(sessions)

    assert history_files._cleanup_old_archives(base=sessions) == 0

    assert all(seg.exists() for seg in segments)
    assert sweep_recorder == []


@pytest.mark.parametrize("shape", _UNREAD_OVERLAYS)
def test_the_cli_without_keep_prunes_nothing_while_the_overlay_does_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    _shape_overlay(monkeypatch, tmp_path, shape)
    db = _store_with_old_backups()

    _cli_backup(None)

    assert _backups(db) == _OLD + 1


def test_a_missing_overlay_still_prunes_by_the_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sweep_recorder: list[int]
) -> None:
    _shape_overlay(monkeypatch, tmp_path, "missing")
    sessions = tmp_path / "sessions"
    segments = _old_segments(sessions)
    db = _store_with_old_backups()

    history_files._cleanup_old_archives(base=sessions)
    _cli_backup(None)

    assert not any(seg.exists() for seg in segments)
    assert sweep_recorder == [30]
    assert _backups(db) == 7
