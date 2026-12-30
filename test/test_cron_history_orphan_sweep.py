"""The start's history sweep removes a gone job's file once its runs left the index.

A gone job that no caller removed (a one-shot that removed itself, an id no
store holds) leaves a job file behind. ``rotate_all`` removes a job file when no
live job holds its id and no index row names it, so the folder does not grow
with every job id that ever ran, and keeps every live job's file whatever the
index says.
"""

from __future__ import annotations

import errno
import json
import time
from pathlib import Path

import pytest

from kiro_crew import cron_history
from kiro_crew.cron import CronService
from kiro_crew.cron_history import CronHistoryStore, CronRunRecord
from kiro_crew.cron_service.store import quarantine_dir


def _record(job_id: str, run_id: str) -> CronRunRecord:
    now = time.time()
    return CronRunRecord(run_id=run_id, job_id=job_id, started_at=now, finished_at=now + 1)


def _files(tmp_path: Path) -> set[str]:
    return {p.name for p in (tmp_path / "cron-history").glob("*.jsonl")}


def _small(tmp_path: Path) -> CronHistoryStore:
    return CronHistoryStore(base_dir=tmp_path, cron_max_records_per_job=5, cron_max_index_records=4)


def test_gone_job_whose_runs_left_the_index_is_removed(tmp_path: Path) -> None:
    store = _small(tmp_path)
    for i in range(3):
        store.append_sync(_record(f"gone{i}", f"g{i}"))
    for i in range(4):
        store.append_sync(_record("busy", f"b{i}"))  # pushes every gone row out of the index
    store.append_sync(_record("quiet", "q0"))

    store._rotate_all_sync({"busy", "quiet"})

    assert _files(tmp_path) == {"_index.jsonl", "busy.jsonl", "quiet.jsonl"}


def test_live_job_is_kept_with_no_index_row(tmp_path: Path) -> None:
    store = _small(tmp_path)
    store.append_sync(_record("live", "l0"))
    for i in range(4):
        store.append_sync(_record("busy", f"b{i}"))

    store._rotate_all_sync({"live", "busy"})

    assert "live.jsonl" in _files(tmp_path)


def test_gone_job_still_in_the_index_is_kept(tmp_path: Path) -> None:
    store = _small(tmp_path)
    store.append_sync(_record("selfremoved", "s0"))

    store._rotate_all_sync(set())

    assert "selfremoved.jsonl" in _files(tmp_path)


def test_index_id_matches_without_case(tmp_path: Path) -> None:
    store = _small(tmp_path)
    store.append_sync(_record("abc", "r0"))
    index = tmp_path / "cron-history" / "_index.jsonl"
    index.write_text(json.dumps({"run_id": "r0", "job_id": "ABC"}) + "\n")

    store._rotate_all_sync(set())

    assert "abc.jsonl" in _files(tmp_path)


def test_torn_index_line_naming_the_id_keeps_the_file(tmp_path: Path) -> None:
    store = _small(tmp_path)
    store.append_sync(_record("torn", "t0"))
    index = tmp_path / "cron-history" / "_index.jsonl"
    index.write_text('{"run_id": "t0", "job_id": "torn", "sum\n')

    store._rotate_all_sync(set())

    assert "torn.jsonl" in _files(tmp_path)


def test_no_index_file_removes_nothing(tmp_path: Path) -> None:
    store = _small(tmp_path)
    store.append_sync(_record("orphan", "o0"))
    (tmp_path / "cron-history" / "_index.jsonl").unlink()

    store._rotate_all_sync(set())

    assert "orphan.jsonl" in _files(tmp_path)


def test_without_live_ids_nothing_is_swept(tmp_path: Path) -> None:
    store = _small(tmp_path)
    store.append_sync(_record("orphan", "o0"))
    for i in range(4):
        store.append_sync(_record("busy", f"b{i}"))

    store._rotate_all_sync(None)

    assert "orphan.jsonl" in _files(tmp_path)


def test_one_sweep_removes_a_bounded_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cron_history, "_SWEEP_MAX_REMOVALS", 2)
    store = _small(tmp_path)
    for i in range(5):
        store.append_sync(_record(f"gone{i}", f"g{i}"))
    for i in range(4):
        store.append_sync(_record("busy", f"b{i}"))

    store._rotate_all_sync({"busy"})
    assert len(_files(tmp_path) - {"_index.jsonl", "busy.jsonl"}) == 3
    store._rotate_all_sync({"busy"})
    assert len(_files(tmp_path) - {"_index.jsonl", "busy.jsonl"}) == 1


@pytest.mark.asyncio
async def test_a_refused_unlink_keeps_history_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _small(tmp_path)
    store.append_sync(_record("held", "h0"))
    store.append_sync(_record("free", "f0"))
    for i in range(4):
        store.append_sync(_record("busy", f"b{i}"))
    real_unlink = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == "held.jsonl":
            raise PermissionError(errno.EACCES, "in use")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)

    await store.rotate_all({"busy"})

    assert store.enabled
    assert _files(tmp_path) == {"_index.jsonl", "busy.jsonl", "held.jsonl"}


@pytest.mark.asyncio
async def test_start_sweeps_gone_jobs_and_keeps_live_ones(tmp_path: Path) -> None:
    seed = CronService(base_dir=tmp_path)
    job = seed.add_job(name="kept", message="m", every_secs=3600)
    history = CronHistoryStore(base_dir=tmp_path, cron_max_index_records=2000)
    history.append_sync(_record(job.id, "k0"))
    history.append_sync(_record("orphanjob", "o0"))
    # The index keeps neither run: the live job's file must stay, the orphan's go.
    (tmp_path / "cron-history" / "_index.jsonl").write_text(
        json.dumps({"run_id": "x", "job_id": "other"}) + "\n"
    )

    service = await CronService.create(base_dir=tmp_path)
    await service.start()
    try:
        assert f"{job.id}.jsonl" in _files(tmp_path)
        assert "orphanjob.jsonl" not in _files(tmp_path)
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_start_with_an_unreadable_store_sweeps_nothing(tmp_path: Path) -> None:
    history = CronHistoryStore(base_dir=tmp_path)
    history.append_sync(_record("jobinbrokenstore", "o0"))
    (tmp_path / "cron-history" / "_index.jsonl").write_text(
        json.dumps({"run_id": "x", "job_id": "other"}) + "\n"
    )
    seed = CronService(base_dir=tmp_path)
    seed.add_job(name="any", message="m", every_secs=3600)
    seed._path.write_text("{not json")

    service = await CronService.create(base_dir=tmp_path, quarantine_unreadable=True)
    await service.start()
    try:
        assert "jobinbrokenstore.jsonl" in _files(tmp_path)
    finally:
        await service.stop()

    # A later start loads the now-empty store cleanly; the quarantine copy still
    # holds the job, so its history stays.
    again = await CronService.create(base_dir=tmp_path, quarantine_unreadable=True)
    await again.start()
    try:
        assert again.quarantined_store is None
        assert "jobinbrokenstore.jsonl" in _files(tmp_path)
    finally:
        await again.stop()


@pytest.mark.asyncio
async def test_start_keeps_the_file_of_a_row_the_decoder_drops(tmp_path: Path) -> None:
    seed = CronService(base_dir=tmp_path)
    job = seed.add_job(name="row", message="m", every_secs=3600)
    document = json.loads(seed._path.read_text())
    document["jobs"][0]["name"] = 7  # not a string: the load drops the row
    seed._path.write_text(json.dumps(document))
    history = CronHistoryStore(base_dir=tmp_path)
    history.append_sync(_record(job.id, "r0"))
    (tmp_path / "cron-history" / "_index.jsonl").write_text(
        json.dumps({"run_id": "x", "job_id": "other"}) + "\n"
    )

    service = await CronService.create(base_dir=tmp_path)
    await service.start()
    try:
        assert service.get_job(job.id) is None
        assert f"{job.id}.jsonl" in _files(tmp_path)
    finally:
        await service.stop()


def test_an_unlistable_quarantine_folder_sweeps_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = CronService(base_dir=tmp_path)
    seed.add_job(name="any", message="m", every_secs=3600)
    held = quarantine_dir(seed._path)
    held.mkdir(parents=True)
    real_iterdir = Path.iterdir

    def iterdir(self: Path):  # type: ignore[no-untyped-def]
        if self == held:
            raise PermissionError(errno.EACCES, "denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    from kiro_crew.cron_service.service.service_lifecycle import _history_live_ids

    assert _history_live_ids(seed._path, list(seed._jobs)) is None


def test_an_id_naming_a_file_by_another_spelling_keeps_it(tmp_path: Path) -> None:
    store = _small(tmp_path)
    store.append_sync(_record("./weekly", "w0"))
    assert "weekly.jsonl" in _files(tmp_path)

    store._rotate_all_sync({"./weekly"})

    assert "weekly.jsonl" in _files(tmp_path)


def test_an_id_no_file_name_holds_sweeps_nothing(tmp_path: Path) -> None:
    store = _small(tmp_path)
    store.append_sync(_record("orphan", "o0"))
    for i in range(4):
        store.append_sync(_record("busy", f"b{i}"))

    store._rotate_all_sync({"busy", "../outside"})

    assert "orphan.jsonl" in _files(tmp_path)


def test_an_index_spelled_in_upper_case_is_never_swept(tmp_path: Path) -> None:
    store = _small(tmp_path)
    store.append_sync(_record("busy", "b0"))
    folder = tmp_path / "cron-history"
    (folder / "_index.jsonl").rename(folder / "_INDEX.jsonl")
    (folder / "_index.jsonl").write_text(json.dumps({"run_id": "b0", "job_id": "busy"}) + "\n")

    store._rotate_all_sync({"busy"})

    assert "_INDEX.jsonl" in _files(tmp_path)


def test_a_symlinked_job_file_is_never_swept(tmp_path: Path) -> None:
    store = _small(tmp_path)
    store.append_sync(_record("archive", "a0"))
    folder = tmp_path / "cron-history"
    (folder / "weekly.jsonl").symlink_to(folder / "archive.jsonl")

    store._rotate_all_sync({"weekly"})

    assert {"weekly.jsonl", "archive.jsonl"} <= _files(tmp_path)


def test_a_symlink_loop_in_an_id_sweeps_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _small(tmp_path)
    store.append_sync(_record("orphan", "o0"))
    for i in range(4):
        store.append_sync(_record("busy", f"b{i}"))
    real_resolve = Path.resolve

    def resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "loop.jsonl":
            raise RuntimeError("Symlink loop")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)

    store._rotate_all_sync({"busy", "loop"})

    assert "orphan.jsonl" in _files(tmp_path)
