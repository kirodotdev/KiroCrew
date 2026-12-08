"""A run the run lists serve can be opened.

The shared index keeps more rows (``cron_max_index_records``) than each job's
own file (``cron_max_records_per_job``). A job past its file's cap therefore
still has its older runs listed by ``get_all_history`` (the Executions view,
``GET /api/crons/history`` and ``kirocrew cron history --all``), and before the
fix every one of them answered ``get_run_detail`` with ``None``: the route says
"run not found" for a row the page lists. The detail of such a run is the row the
index holds (its trace went with the job file's trim).
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from kiro_crew import cron_history
from kiro_crew.cron_history import CronHistoryStore, CronRunRecord

# Past the job file's cap and still inside the index's, so the oldest runs are
# listed by the index only.
_RUNS = cron_history._MAX_RECORDS_PER_JOB + 50
_ALL = cron_history._MAX_INDEX_RECORDS
# A failed run among the oldest ones, which only the index still holds.
_TRIMMED = "hourly1-r0007"


def _record(job_id: str, n: int) -> CronRunRecord:
    return CronRunRecord(
        run_id=f"{job_id}-r{n:04d}",
        job_id=job_id,
        started_at=1_000.0 + n * 3600,
        finished_at=1_030.0 + n * 3600,
        duration_ms=30_000,
        status="failure" if n % 7 == 0 else "success",
        summary=f"run {n} summary",
        error="boom" if n % 7 == 0 else "",
        trace=f"trace of run {n}",
    )


def _fill(tmp_path: Path) -> CronHistoryStore:
    assert _RUNS < _ALL
    assert int(_TRIMMED.rsplit("r", 1)[1]) < _RUNS - cron_history._MAX_RECORDS_PER_JOB
    store = CronHistoryStore(base_dir=tmp_path)

    async def write() -> None:
        for n in range(_RUNS):
            await store.append(_record("hourly1", n))
        await store.append(_record("other", 0))

    asyncio.run(write())
    return store


def _unopenable(store: CronHistoryStore, job_ids: list[str] | None) -> list[str]:
    async def check() -> list[str]:
        rows, total = await store.get_all_history(offset=0, limit=_ALL, job_ids=job_ids)
        assert total == len(rows)
        missing = []
        for row in rows:
            if await store.get_run_detail(row["job_id"], row["run_id"]) is None:
                missing.append(row["run_id"])
        return missing

    return asyncio.run(check())


def test_every_run_the_unified_list_serves_can_be_opened(tmp_path: Path) -> None:
    store = _fill(tmp_path)
    missing = _unopenable(store, None)
    assert missing == [], (
        f"{len(missing)} of {_RUNS + 1} runs the unified history lists answer "
        f"'run not found' (oldest {missing[-1] if missing else ''})"
    )


def test_every_run_the_job_filtered_list_serves_can_be_opened(tmp_path: Path) -> None:
    store = _fill(tmp_path)
    missing = _unopenable(store, ["hourly1"])
    assert (
        missing == []
    ), f"{len(missing)} of {_RUNS} runs the job-filtered history lists answer 'run not found'"


def test_an_opened_run_past_the_job_file_reads_as_its_listed_row(tmp_path: Path) -> None:
    store = _fill(tmp_path)

    async def read():
        rows, _ = await store.get_all_history(offset=0, limit=_ALL)
        listed = next(r for r in rows if r["run_id"] == _TRIMMED)
        detail = await store.get_run_detail("hourly1", _TRIMMED)
        kept = await store.get_run_detail("hourly1", f"hourly1-r{_RUNS - 1:04d}")
        return listed, detail, kept

    listed, detail, kept = asyncio.run(read())
    assert detail == listed
    assert detail["status"] == "failure" and detail["error"] == "boom"
    assert "trace" not in detail  # the trace went with the job file's trim
    assert kept is not None and kept["trace"] == f"trace of run {_RUNS - 1}"


def test_a_run_is_still_only_found_under_its_own_job(tmp_path: Path) -> None:
    store = _fill(tmp_path)

    async def read():
        return (
            await store.get_run_detail("other", _TRIMMED),
            await store.get_run_detail("hourly1", "never-ran"),
            await store.get_run_detail("gone", _TRIMMED),
        )

    assert asyncio.run(read()) == (None, None, None)
    # The stall breaker's question stays the job file's own.
    assert store.has_run_sync("hourly1", _TRIMMED) is False
    assert store.has_run_sync("hourly1", f"hourly1-r{_RUNS - 1:04d}") is True
