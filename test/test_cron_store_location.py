"""The cron store sits in its own directory, and an old-location file moves there once.

The directory exists so the sandbox can seal it read-only for a whole session (see
``test_cron_store_sandbox_seal``). These tests pin the move at first start: a fresh data
home, an old-location file, both locations, and a file the agent could plant later.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kiro_crew.cron import CronService
from kiro_crew.cron_service.store import _CRONS_FILE, STORE_DIR, quarantine_dir
from kiro_crew.cron_service.store_location import (
    LEGACY_CRONS_FILE,
    MARKER,
    migrate_legacy_store,
    store_path,
    writable_store_path,
)
from kiro_crew.snapshot_components import COMPONENTS, CRONS_HOME_FILE


def _job_names(base: Path) -> list[str]:
    return sorted(j.name for j in CronService(base_dir=base).list_jobs(include_disabled=True))


def _legacy_store(base: Path, name: str) -> Path:
    """Write a store with one job at the old location, through a real service."""
    scratch = base / "scratch-writer"
    CronService(base_dir=scratch).add_job(name=name, message="go", every_secs=3600)
    legacy = base / LEGACY_CRONS_FILE
    legacy.write_bytes((scratch / _CRONS_FILE).read_bytes())
    return legacy


def test_the_store_path_is_inside_the_sealed_directory() -> None:
    assert _CRONS_FILE == f"{STORE_DIR}/crons.json"
    assert CRONS_HOME_FILE == _CRONS_FILE
    assert COMPONENTS["crons"].files == (_CRONS_FILE,)


def test_a_fresh_data_home_gets_the_directory_and_the_marker(tmp_path: Path) -> None:
    assert writable_store_path(tmp_path) == tmp_path / _CRONS_FILE
    assert (tmp_path / STORE_DIR / MARKER).is_file()
    assert not (tmp_path / LEGACY_CRONS_FILE).exists()
    CronService(base_dir=tmp_path).add_job(name="new", message="go", every_secs=3600)
    assert (tmp_path / _CRONS_FILE).is_file()
    assert not (tmp_path / LEGACY_CRONS_FILE).exists()


def test_an_old_location_store_moves_with_its_jobs(tmp_path: Path) -> None:
    legacy = _legacy_store(tmp_path, "kept")
    before = legacy.read_bytes()

    migrate_legacy_store(tmp_path)

    assert not legacy.exists()
    assert (tmp_path / _CRONS_FILE).read_bytes() == before
    assert _job_names(tmp_path) == ["kept"]


def test_a_reader_finds_jobs_at_the_old_location_and_writes_nothing(tmp_path: Path) -> None:
    legacy = _legacy_store(tmp_path, "kept")
    before = sorted(p.name for p in tmp_path.iterdir())

    path = store_path(tmp_path)

    assert path == legacy
    assert json.loads(path.read_text(encoding="utf-8"))["jobs"][0]["name"] == "kept"
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_a_reader_never_reads_a_file_planted_after_the_move(tmp_path: Path) -> None:
    migrate_legacy_store(tmp_path)
    _legacy_store(tmp_path, "planted")

    assert store_path(tmp_path) == tmp_path / _CRONS_FILE


def test_both_locations_on_the_first_run_keep_the_new_store_and_the_old_copy(
    tmp_path: Path,
) -> None:
    CronService(base_dir=tmp_path).add_job(name="current", message="go", every_secs=3600)
    legacy = _legacy_store(tmp_path, "stale")
    # Hand the first-run decision back: this is an install that never ran the move.
    (tmp_path / STORE_DIR / MARKER).unlink(missing_ok=True)
    stale = legacy.read_bytes()

    migrate_legacy_store(tmp_path)

    assert _job_names(tmp_path) == ["current"]
    assert not legacy.exists()
    (kept,) = (tmp_path / "cron-history" / "migrated").iterdir()
    assert kept.name.startswith(f"{LEGACY_CRONS_FILE}.")
    assert kept.read_bytes() == stale


def test_a_file_planted_at_the_old_location_after_the_first_run_is_never_adopted(
    tmp_path: Path,
) -> None:
    """The data home outside the store directory is writable from the sandbox."""
    migrate_legacy_store(tmp_path)
    planted = _legacy_store(tmp_path, "planted")
    assert not (tmp_path / _CRONS_FILE).exists()

    migrate_legacy_store(tmp_path)

    assert not (tmp_path / _CRONS_FILE).exists(), "a planted store became the job store"
    assert _job_names(tmp_path) == []
    assert not planted.exists()
    assert len(list((tmp_path / "cron-history" / "migrated").iterdir())) == 1


def test_a_second_run_changes_nothing(tmp_path: Path) -> None:
    _legacy_store(tmp_path, "kept")
    migrate_legacy_store(tmp_path)
    after_first = (tmp_path / _CRONS_FILE).read_bytes()

    migrate_legacy_store(tmp_path)

    assert (tmp_path / _CRONS_FILE).read_bytes() == after_first
    assert not (tmp_path / "cron-history" / "migrated").exists()


def test_a_service_started_on_the_old_layout_serves_and_saves_in_the_new_one(
    tmp_path: Path,
) -> None:
    _legacy_store(tmp_path, "kept")
    svc = CronService(base_dir=tmp_path)
    svc.add_job(name="added", message="go", every_secs=3600)

    assert _job_names(tmp_path) == ["added", "kept"]
    assert not (tmp_path / LEGACY_CRONS_FILE).exists()


def test_a_quarantine_copy_still_lands_in_cron_history(tmp_path: Path) -> None:
    store = tmp_path / _CRONS_FILE
    assert quarantine_dir(store) == tmp_path / "cron-history" / "quarantine"


def _symlinked_legacy(base: Path, name: str, where: Path, link_to: str) -> Path:
    """An old-location store that is a link to a real store written at *where*."""
    legacy = _legacy_store(base, name)
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_bytes(legacy.read_bytes())
    legacy.unlink()
    legacy.symlink_to(link_to)
    return legacy


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink fixture")
def test_a_relative_link_at_the_old_location_keeps_its_jobs_after_the_move(tmp_path: Path) -> None:
    legacy = _symlinked_legacy(
        tmp_path, "kept", tmp_path / "elsewhere" / "jobs.json", "elsewhere/jobs.json"
    )

    migrate_legacy_store(tmp_path)

    moved = tmp_path / _CRONS_FILE
    assert moved.is_file() and not moved.is_symlink()
    assert _job_names(tmp_path) == ["kept"]
    assert not os.path.lexists(legacy)


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink fixture")
def test_a_link_leaving_the_data_home_is_not_adopted(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "outside" / "jobs.json"
    legacy = _symlinked_legacy(home, "foreign", outside, str(outside))

    migrate_legacy_store(home)

    assert not (home / _CRONS_FILE).exists()
    assert outside.is_file()
    assert not os.path.lexists(legacy)
    assert len(list((home / "cron-history" / "migrated").iterdir())) == 1


def test_the_commands_skill_points_a_sandboxed_agent_at_the_cron_tools() -> None:
    skill = Path(__file__).parents[1] / "src/kiro_crew/builtin_skills/kirocrew-commands/SKILL.md"
    text = skill.read_text(encoding="utf-8")
    section = text[text.index("## Cron Jobs") :]
    for tool in ("cron_add", "cron_update", "cron_remove", "cron_pause", "cron_resume"):
        assert tool in section


def test_a_writer_is_refused_while_the_old_location_store_could_not_be_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure other than a busy lock (``test_cron_store_unmoved_busy``) refuses writers."""
    from contextlib import contextmanager

    from kiro_crew.cron_service import store_location
    from kiro_crew.cron_service.store_location import CronStoreMigrationError

    legacy = _legacy_store(tmp_path, "kept")
    before = legacy.read_bytes()

    @contextmanager
    def _held(*_args: object, **_kwargs: object):
        raise PermissionError(13, "Permission denied", str(tmp_path / ".crons.lock"))
        yield

    monkeypatch.setattr(store_location, "cron_store_lock", _held)

    with pytest.raises(CronStoreMigrationError):
        writable_store_path(tmp_path)
    with pytest.raises(CronStoreMigrationError):
        CronService(base_dir=tmp_path).add_job(name="late", message="go", every_secs=3600)

    assert legacy.read_bytes() == before
    assert not (tmp_path / _CRONS_FILE).exists()
    assert store_path(tmp_path) == legacy


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_the_store_directory_is_born_owner_only(tmp_path: Path) -> None:
    previous = os.umask(0o022)
    try:
        writable_store_path(tmp_path)
    finally:
        os.umask(previous)
    assert (tmp_path / STORE_DIR).stat().st_mode & 0o077 == 0


def test_the_store_directory_is_handed_to_the_owner_only_tightening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import platform_compat

    tightened: list[Path] = []
    monkeypatch.setattr(
        platform_compat, "restrict_dir_to_owner", lambda p: tightened.append(Path(p))
    )
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    writable_store_path(fresh)
    assert fresh / STORE_DIR in tightened

    moved = tmp_path / "moved"
    moved.mkdir()
    _legacy_store(moved, "kept")
    tightened.clear()
    migrate_legacy_store(moved)
    assert _job_names(moved) == ["kept"]
    assert moved / STORE_DIR in tightened


def _lock_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import contextmanager

    from kiro_crew.cron_service import store_location

    @contextmanager
    def _held(*_args: object, **_kwargs: object):
        raise TimeoutError("the store lock is held")
        yield

    monkeypatch.setattr(store_location, "cron_store_lock", _held)


def _held_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import contextmanager

    from kiro_crew.cron_service import store_location

    @contextmanager
    def _held(*_args: object, **_kwargs: object):
        raise AssertionError("the store lock was taken")
        yield

    monkeypatch.setattr(store_location, "cron_store_lock", _held)


def test_a_reader_lists_the_jobs_of_an_unmigrated_home_without_moving_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a sandboxed ``cron list`` does: the store directory cannot be written."""
    legacy = _legacy_store(tmp_path, "kept")
    _held_lock(monkeypatch)

    assert _job_names(tmp_path) == ["kept"]
    assert legacy.is_file()
    assert not (tmp_path / _CRONS_FILE).exists()


def test_the_async_factory_neither_moves_the_store_nor_takes_its_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    _legacy_store(tmp_path, "kept")
    _held_lock(monkeypatch)

    async def _build() -> list[str]:
        svc = await CronService.create(base_dir=tmp_path)
        return sorted(j.name for j in svc.list_jobs(include_disabled=True))

    assert asyncio.run(_build()) == ["kept"]


def test_a_service_built_before_a_startup_migration_moved_the_store_loads_its_jobs(
    tmp_path: Path,
) -> None:
    """The gateway's boot order: ``create()``, a startup migration's write, then ``start()``."""
    import asyncio

    from kiro_crew.cron_service.identity import migrate_legacy_member_schedules

    legacy = _legacy_store(tmp_path, "kept")

    async def _boot() -> tuple[list[str], list[str], int]:
        svc = await CronService.create(base_dir=tmp_path)
        migrate_legacy_member_schedules(tmp_path)  # moves the store into cron-store/
        assert not legacy.exists()
        enabled = svc.count_enabled_from_disk()
        await svc.start()
        try:
            loaded = sorted(j.name for j in svc.list_jobs(include_disabled=True))
            fresh = sorted(j.name for j in await svc.list_jobs_async(include_disabled=True))
        finally:
            await svc.stop()
        return loaded, fresh, enabled

    assert asyncio.run(_boot()) == (["kept"], ["kept"], 1)


def test_the_first_write_moves_the_store_and_keeps_its_jobs(tmp_path: Path) -> None:
    legacy = _legacy_store(tmp_path, "kept")
    svc = CronService(base_dir=tmp_path)

    svc.add_job(name="new", message="go", every_secs=3600)

    assert not legacy.exists()
    assert _job_names(tmp_path) == ["kept", "new"]


def test_the_startup_migrations_return_nothing_when_the_move_could_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.cron_service.identity import (
        migrate_legacy_member_schedules,
        migrate_member_named_template_schedules,
    )
    from kiro_crew.cron_service.owner_grant import migrate_owner_grants

    legacy = _legacy_store(tmp_path, "kept")
    before = legacy.read_bytes()
    _lock_timeout(monkeypatch)

    assert migrate_legacy_member_schedules(tmp_path) == []
    assert migrate_member_named_template_schedules(tmp_path) == []
    assert migrate_owner_grants(tmp_path) == []
    assert legacy.read_bytes() == before


def test_an_async_read_serves_the_cache_when_the_move_could_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    _legacy_store(tmp_path, "kept")
    svc = CronService(base_dir=tmp_path)
    _lock_timeout(monkeypatch)

    async def _read() -> list[str]:
        return sorted(j.name for j in await svc.list_jobs_async(include_disabled=True))

    assert asyncio.run(_read()) == ["kept"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink and permission fixture")
def test_a_linked_store_that_cannot_be_read_is_left_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "elsewhere" / "jobs.json"
    legacy = _symlinked_legacy(tmp_path, "kept", target, "elsewhere/jobs.json")
    real_read = Path.read_text

    def unreadable(self: Path, *args: object, **kwargs: object) -> str:
        if self == target.resolve():
            raise PermissionError(13, "Permission denied", str(self))
        return real_read(self, *args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as mp:
        mp.setattr(Path, "read_text", unreadable)
        migrate_legacy_store(tmp_path)

    assert legacy.is_symlink()
    assert not (tmp_path / STORE_DIR / MARKER).exists()
    assert not (tmp_path / _CRONS_FILE).exists()
    assert not (tmp_path / "cron-history" / "migrated").exists()
    assert _job_names(tmp_path) == ["kept"]


def test_startup_recovery_leaves_an_unreadable_old_store_when_the_move_cannot_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    legacy = tmp_path / LEGACY_CRONS_FILE
    legacy.write_text("{not json", encoding="utf-8")
    _lock_timeout(monkeypatch)

    async def _start() -> CronService:
        return await CronService.create(base_dir=tmp_path, quarantine_unreadable=True)

    svc = asyncio.run(_start())

    assert svc.quarantined_store is None
    assert legacy.read_text(encoding="utf-8") == "{not json"


def test_two_retirements_in_the_same_second_keep_both_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.cron_service import store_location
    from kiro_crew.testing.clock import ManualClock

    # Frozen (tick 0): both set-asides read the same second.
    ManualClock().install(monkeypatch, store_location)
    writable_store_path(tmp_path)  # the layout is recorded, so later files are set aside
    for n in (1, 2):
        (tmp_path / LEGACY_CRONS_FILE).write_text(f'{{"jobs": [], "n": {n}}}', encoding="utf-8")
        migrate_legacy_store(tmp_path)

    kept = sorted((tmp_path / "cron-history" / "migrated").iterdir())
    assert len(kept) == 2
    assert sorted(json.loads(p.read_text(encoding="utf-8"))["n"] for p in kept) == [1, 2]


def _failing_marker_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every write of the layout marker fails with ENOSPC; other writes go through."""
    from kiro_crew.cron_service import store_location

    real = store_location.atomic_write

    def failing(path: object, *args: object, **kwargs: object) -> None:
        if Path(str(path)).name == MARKER:
            raise OSError(28, "No space left on device", str(path))
        real(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(store_location, "atomic_write", failing)


def test_a_marker_that_cannot_be_written_on_a_fresh_home_refuses_the_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_seals

    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    _failing_marker_write(monkeypatch)

    with pytest.raises(sandbox_seals.SandboxCeilingUnsealable, match="cron store layout"):
        sandbox_seals._materialize_sealable_ceilings()
    assert not (home / STORE_DIR / MARKER).exists()


def test_a_move_whose_marker_cannot_be_written_adopts_nothing_and_writers_refuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.cron_service.store_location import CronStoreMigrationError

    legacy = _legacy_store(tmp_path, "kept")
    before = legacy.read_bytes()
    _failing_marker_write(monkeypatch)

    migrate_legacy_store(tmp_path)

    assert legacy.read_bytes() == before
    assert not (tmp_path / _CRONS_FILE).exists()
    assert not (tmp_path / STORE_DIR / MARKER).exists()
    with pytest.raises(CronStoreMigrationError):
        writable_store_path(tmp_path)
    assert _job_names(tmp_path) == ["kept"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink fixture")
def test_a_linked_move_whose_marker_cannot_be_written_keeps_the_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy = _symlinked_legacy(
        tmp_path, "kept", tmp_path / "elsewhere" / "jobs.json", "elsewhere/jobs.json"
    )
    _failing_marker_write(monkeypatch)

    migrate_legacy_store(tmp_path)

    assert legacy.is_symlink()
    assert not (tmp_path / _CRONS_FILE).exists()


def test_a_fresh_home_whose_marker_cannot_be_written_refuses_writers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.cron_service.store_location import CronStoreMigrationError

    _failing_marker_write(monkeypatch)

    with pytest.raises(CronStoreMigrationError, match="layout"):
        writable_store_path(tmp_path)
