"""Tests for cron execution history store and cron.py concurrent guard."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import logging
import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew import atomic_write as atomic_write_mod
from kiro_crew import cron_history as cron_history_mod
from kiro_crew.cron_history import _SUMMARY_CAP, CronHistoryStore, CronRunRecord

# ── Helpers ──────────────────────────────────────────────────────────────


def _record(job_id: str = "job1", run_id: str = "run1", **kw) -> CronRunRecord:
    return CronRunRecord(
        run_id=run_id,
        job_id=job_id,
        trigger=kw.get("trigger", "scheduled"),
        started_at=kw.get("started_at", time.time()),
        finished_at=kw.get("finished_at", time.time() + 1),
        duration_ms=kw.get("duration_ms", 1000),
        status=kw.get("status", "success"),
        summary=kw.get("summary", "ok"),
        trace=kw.get("trace", "trace data"),
        error=kw.get("error", ""),
    )


@pytest.fixture
def store(tmp_path: Path) -> CronHistoryStore:
    return CronHistoryStore(base_dir=tmp_path)


# ── append ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_append_writes_job_file_and_index(store: CronHistoryStore, tmp_path: Path) -> None:
    rec = _record()
    await store.append(rec)

    job_file = tmp_path / "cron-history" / "job1.jsonl"
    index_file = tmp_path / "cron-history" / "_index.jsonl"
    assert job_file.exists()
    assert index_file.exists()

    job_data = json.loads(job_file.read_text(encoding="utf-8").strip())
    assert job_data["run_id"] == "run1"
    assert job_data["trace"] == "trace data"

    idx_data = json.loads(index_file.read_text(encoding="utf-8").strip())
    assert idx_data["run_id"] == "run1"
    assert "trace" not in idx_data


@pytest.mark.asyncio
async def test_append_caps_summary_and_trace(store: CronHistoryStore, tmp_path: Path) -> None:
    rec = _record(summary="x" * 900, trace="y" * 60_000)
    await store.append(rec)

    job_file = tmp_path / "cron-history" / "job1.jsonl"
    data = json.loads(job_file.read_text(encoding="utf-8").strip())
    # An EXACT length, not a bound: a cut summary spends the whole budget, so
    # anything shorter means a cap moved or the split lost characters.
    assert len(data["summary"]) == _SUMMARY_CAP
    # Head, marker on its own line, then the kept end — see truncate_summary
    # and test_cron_history_summary_truncation.py for what survives a cut.
    head, marker, kept = data["summary"].split("\n")
    assert marker == "..."
    assert set(head) == set(kept) == {"x"}
    assert len(head) + len(kept) + len(marker) + 2 == _SUMMARY_CAP
    assert data["trace"].endswith("...[truncated]")


# ── get_job_history ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_job_history_newest_first(store: CronHistoryStore) -> None:
    for i in range(5):
        await store.append(_record(run_id=f"r{i}"))

    records, total = await store.get_job_history("job1")
    assert total == 5
    assert records[0]["run_id"] == "r4"
    assert records[-1]["run_id"] == "r0"


@pytest.mark.asyncio
async def test_get_job_history_offset_limit(store: CronHistoryStore) -> None:
    for i in range(10):
        await store.append(_record(run_id=f"r{i}"))

    records, total = await store.get_job_history("job1", offset=2, limit=3)
    assert total == 10
    assert len(records) == 3
    assert records[0]["run_id"] == "r7"


@pytest.mark.asyncio
async def test_get_job_history_excludes_trace(store: CronHistoryStore) -> None:
    await store.append(_record(trace="secret trace"))
    records, _ = await store.get_job_history("job1")
    assert "trace" not in records[0]


@pytest.mark.asyncio
async def test_get_job_history_nonexistent_job(store: CronHistoryStore) -> None:
    records, total = await store.get_job_history("nope")
    assert records == []
    assert total == 0


# ── get_run_detail ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_run_detail_includes_trace(store: CronHistoryStore) -> None:
    await store.append(_record(trace="full trace"))
    detail = await store.get_run_detail("job1", "run1")
    assert detail is not None
    assert detail["trace"] == "full trace"


@pytest.mark.asyncio
async def test_get_run_detail_not_found(store: CronHistoryStore) -> None:
    await store.append(_record())
    assert await store.get_run_detail("job1", "nonexistent") is None


@pytest.mark.asyncio
async def test_get_run_detail_missing_job(store: CronHistoryStore) -> None:
    assert await store.get_run_detail("nope", "run1") is None


def _count_decodes(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    decoded: list[bytes] = []
    real = cron_history_mod._served_row
    monkeypatch.setattr(
        cron_history_mod, "_served_row", lambda line: decoded.append(line) or real(line)
    )
    return decoded


@pytest.mark.parametrize("rows", [10, 50, 100])
def test_a_run_detail_decodes_only_the_row_that_holds_its_id(
    store: CronHistoryStore, monkeypatch: pytest.MonkeyPatch, rows: int
) -> None:
    run_ids = [f"job1r{n:04d}" for n in range(rows)]
    lines = [
        json.dumps(
            {
                "run_id": run_id,
                "job_id": "job1",
                "status": "success",
                "summary": "ok",
                "trace": "x" * (2048 + (n * 491) % (48 * 1024)) + "\u00e9t\u00e9\n\tdone",
            }
        )
        for n, run_id in enumerate(run_ids)
    ]
    (store._dir / "job1.jsonl").write_text("\n".join(lines) + "\n")
    decoded = _count_decodes(monkeypatch)

    for run_id in (run_ids[0], run_ids[rows // 2], run_ids[-1]):
        decoded.clear()
        detail = store._get_run_detail_sync("job1", run_id)
        assert detail is not None and detail["run_id"] == run_id
        assert len(decoded) == 1, f"{len(decoded)} of {rows} rows decoded for {run_id}"

    decoded.clear()
    assert store.has_run_sync("job1", "absent") is False
    assert decoded == []


def test_a_run_detail_answers_as_a_full_scan_does(store: CronHistoryStore) -> None:
    lines = [
        b'{"run_id": "a1", "summary": "first"}',
        b"not json a1",
        b'{"run_id": "a10", "summary": "other"}',
        b'{"run_id": "a1", "summary": 7}',
        b'{"run_id": "a1", "summary": "second"}',
        b'{"run_id": "\\u0062b", "summary": "escaped"}',
        b'{"run_id": "cc", "summary": "names a1 in its text"}',
        b"\xff\xfe a1",
        b'{"run_id": "d\\u0064", "summary": "escaped before the literal"}',
        b'{"run_id": "dd", "summary": "literal after the escaped"}',
        b'{"run_id": "\\u006Ae", "summary": "upper-case hex escape"}',
        b'{"run_id": "je", "summary": "literal after the upper-case escape"}',
        b'{"run_id": "g\\/h", "summary": "escaped slash"}',
        b'{"run_id": "g/h", "summary": "literal slash"}',
        b'{"run_id": "\\u00e9t\\u00e9", "summary": "escaped non-ASCII"}',
        '{"run_id": "\u00e9t\u00e9", "summary": "literal non-ASCII"}'.encode(),
        b'{"run_id": "trace", "trace": "\\\\u0074race"}',
        b'{"run_id": "x\\ty", "summary": "control character"}',
    ]
    (store._dir / "j.jsonl").write_bytes(b"\n".join(lines) + b"\n")

    def full_scan(run_id: str) -> dict | None:
        for line in lines:
            row = cron_history_mod._served_row(line)
            if row is not None and row.get("run_id") == run_id:
                return row
        return None

    rows = [cron_history_mod.parse_json_object_line(line) for line in lines]
    stored_ids = {row["run_id"] for row in rows if row is not None}
    for run_id in sorted(stored_ids) + ["a", "zz", ""]:
        assert store._get_run_detail_sync("j", run_id) == full_scan(run_id), run_id
        assert store.has_run_sync("j", run_id) is (full_scan(run_id) is not None), run_id
    assert store._get_run_detail_sync("j", "dd")["summary"] == "escaped before the literal"
    assert store._get_run_detail_sync("missing", "a1") is None


# ── get_all_history ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_all_history_from_index(store: CronHistoryStore) -> None:
    await store.append(_record(job_id="a", run_id="r1"))
    await store.append(_record(job_id="b", run_id="r2"))

    records, total = await store.get_all_history()
    assert total == 2
    assert records[0]["run_id"] == "r2"


@pytest.mark.asyncio
async def test_get_all_history_filter_by_job_id(store: CronHistoryStore) -> None:
    await store.append(_record(job_id="a", run_id="r1"))
    await store.append(_record(job_id="b", run_id="r2"))
    await store.append(_record(job_id="a", run_id="r3"))

    records, total = await store.get_all_history(job_ids=["a"])
    assert total == 2
    assert all(r["job_id"] == "a" for r in records)


async def _busy_and_daily(tmp_path: Path) -> CronHistoryStore:
    """A minute job pushing all but one of a daily job's 8 runs out of the index.

    Small caps stand in for the defaults (2,000 / 100) so the store fills in a
    few dozen appends: the index keeps 20 rows, each job file 10.
    """
    store = CronHistoryStore(
        base_dir=tmp_path, cron_max_records_per_job=10, cron_max_index_records=20
    )
    for i in range(7):
        await store.append(_record(job_id="daily", run_id=f"d{i}", finished_at=1000.0 + i))
    for i in range(30):
        await store.append(_record(job_id="minute", run_id=f"m{i}", finished_at=2000.0 + i))
        if i == 25:
            await store.append(_record(job_id="daily", run_id="d7", finished_at=2025.5))
    return store


@pytest.mark.asyncio
async def test_job_filtered_history_serves_runs_that_left_the_index(tmp_path: Path) -> None:
    store = await _busy_and_daily(tmp_path)

    records, total = await store.get_all_history(job_ids=["daily"], limit=100)
    assert total == 8
    assert [r["run_id"] for r in records] == [f"d{i}" for i in range(7, -1, -1)]
    assert all("trace" not in r for r in records)


@pytest.mark.asyncio
async def test_unfiltered_history_still_reads_only_the_index(tmp_path: Path) -> None:
    store = await _busy_and_daily(tmp_path)
    index = [
        json.loads(line)
        for line in (tmp_path / "cron-history" / "_index.jsonl").read_text().splitlines()
    ]

    records, total = await store.get_all_history(limit=100)
    assert total == 20
    assert records == index[::-1]
    page, page_total = await store.get_all_history(offset=5, limit=3)
    assert page_total == 20
    assert page == index[::-1][5:8]


@pytest.mark.asyncio
async def test_job_ids_off_the_directory_or_onto_the_index_add_no_file_rows(
    tmp_path: Path,
) -> None:
    store = await _busy_and_daily(tmp_path)
    (tmp_path / "escape.jsonl").write_text(json.dumps(_record(job_id="x").to_dict()) + "\n")

    assert await store.get_all_history(job_ids=["../escape"]) == ([], 0)
    assert await store.get_all_history(job_ids=["_index"]) == ([], 0)


@pytest.mark.asyncio
async def test_get_all_history_no_index(store: CronHistoryStore) -> None:
    records, total = await store.get_all_history()
    assert records == []
    assert total == 0


@pytest.mark.asyncio
async def test_non_object_jsonl_rows_do_not_break_history_reads_or_delete(
    store: CronHistoryStore, tmp_path: Path
) -> None:
    await store.append(_record(job_id="job1", run_id="r1", trace="private"))
    await store.append(_record(job_id="keep", run_id="r2"))
    history_dir = tmp_path / "cron-history"
    job_file = history_dir / "job1.jsonl"
    index_file = history_dir / "_index.jsonl"
    invalid = 'null\n[]\n123\n"foo"\ntrue\n{broken\n'
    retained = index_file.read_text(encoding="utf-8").splitlines()[1]
    job_file.write_text(job_file.read_text(encoding="utf-8") + invalid, encoding="utf-8")
    index_file.write_text(invalid + index_file.read_text(encoding="utf-8"), encoding="utf-8")

    job_rows, job_total = await store.get_job_history("job1")
    assert job_total == 1
    assert [row["run_id"] for row in job_rows] == ["r1"]
    assert "trace" not in job_rows[0]
    assert (await store.get_run_detail("job1", "r1"))["trace"] == "private"
    assert await store.get_run_detail("job1", "missing") is None

    all_rows, all_total = await store.get_all_history()
    assert all_total == 2
    assert [row["run_id"] for row in all_rows] == ["r2", "r1"]
    page, page_total = await store.get_all_history(offset=1, limit=1)
    assert page_total == 2
    assert [row["run_id"] for row in page] == ["r1"]
    empty_page, job_total = await store.get_job_history("job1", offset=1, limit=1)
    assert job_total == 1
    assert empty_page == []
    filtered_rows, filtered_total = await store.get_all_history(job_ids=["job1"])
    assert filtered_total == 1
    assert [row["run_id"] for row in filtered_rows] == ["r1"]

    assert await store.delete_job_history("job1") is True
    remaining, total = await store.get_all_history()
    assert total == 1
    assert [row["run_id"] for row in remaining] == ["r2"]
    assert index_file.read_text(encoding="utf-8") == retained + "\n"


# ── rotate ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_rotate_trims_to_max(store: CronHistoryStore) -> None:
    for i in range(150):
        await store.append(_record(run_id=f"r{i}"))

    await store.rotate("job1")
    records, total = await store.get_job_history("job1", limit=200)
    assert total == 100
    assert records[0]["run_id"] == "r149"


@pytest.mark.asyncio
async def test_rotate_noop_under_limit(store: CronHistoryStore) -> None:
    for i in range(5):
        await store.append(_record(run_id=f"r{i}"))

    await store.rotate("job1")
    _, total = await store.get_job_history("job1")
    assert total == 5


@pytest.mark.asyncio
async def test_rotate_nonexistent_job(store: CronHistoryStore) -> None:
    await store.rotate("nope")
    # Rotating creates nothing for a job that never ran.
    assert await store.get_job_history("nope") == ([], 0)


# ── rotate_all ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_rotate_all_trims_jobs_and_index(store: CronHistoryStore, tmp_path: Path) -> None:
    for i in range(110):
        await store.append(_record(job_id="big", run_id=f"r{i}"))

    await store.rotate_all()
    _, total = await store.get_job_history("big", limit=200)
    assert total == 100


# ── delete_job_history ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_delete_removes_file_and_cleans_index(store: CronHistoryStore, tmp_path: Path) -> None:
    await store.append(_record(job_id="del_me", run_id="r1"))
    await store.append(_record(job_id="keep", run_id="r2"))

    result = await store.delete_job_history("del_me")
    assert result is True

    job_file = tmp_path / "cron-history" / "del_me.jsonl"
    assert not job_file.exists()

    records, _ = await store.get_all_history()
    assert all(r["job_id"] != "del_me" for r in records)


@pytest.mark.asyncio
async def test_delete_nonexistent_returns_false(store: CronHistoryStore) -> None:
    assert await store.delete_job_history("nope") is False


# ── path traversal ───────────────────────────────────────────────────────


def test_path_traversal_blocked(store: CronHistoryStore) -> None:
    with pytest.raises(ValueError, match="Path traversal blocked"):
        store._job_path("../etc/passwd")


def test_path_traversal_dotdot_in_name(store: CronHistoryStore) -> None:
    with pytest.raises(ValueError, match="Path traversal blocked"):
        store._job_path("../../secret")


# ── TOCTOU: get after delete ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_job_history_after_delete(store: CronHistoryStore) -> None:
    await store.append(_record())
    await store.delete_job_history("job1")
    records, total = await store.get_job_history("job1")
    assert records == []
    assert total == 0


# ── atomic rotation ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_rotate_atomic_no_corruption(store: CronHistoryStore, tmp_path: Path) -> None:
    for i in range(150):
        await store.append(_record(run_id=f"r{i}"))

    await store.rotate("job1")

    job_file = tmp_path / "cron-history" / "job1.jsonl"
    lines = job_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 100
    for line in lines:
        json.loads(line)  # all lines valid JSON

    tmp_file = tmp_path / "cron-history" / "job1.tmp"
    assert not tmp_file.exists()


# ── CronRunRecord ────────────────────────────────────────────────────────


def test_record_to_dict_excludes_trace() -> None:
    rec = _record(trace="hidden")
    d = rec.to_dict(include_trace=False)
    assert "trace" not in d


def test_record_from_dict_ignores_extra_keys() -> None:
    data = {"run_id": "x", "job_id": "y", "extra_field": "ignored"}
    rec = CronRunRecord.from_dict(data)
    assert rec.run_id == "x"
    assert rec.job_id == "y"


# ── cron.py: concurrent guard & run claim ────────────────────────────────


@pytest.mark.asyncio
async def test_run_job_returns_false_when_already_executing() -> None:
    from kiro_crew.cron import CronJob, CronService, RunClaims, _RunClaim

    svc = CronService.__new__(CronService)
    svc._jobs = [CronJob(id="j1", name="test", schedule="* * * * *", message="hi")]
    svc._runs = RunClaims()
    svc._claims = {"j1": _RunClaim(trigger="scheduled", claimed_at=0.0)}
    svc._loop = None
    svc._file = None

    with patch.object(svc, "_synced_snapshot", lambda include_disabled=True: list(svc._jobs)):
        result = await svc.run_job("j1")
    assert result is False


@pytest.mark.asyncio
async def test_run_job_stores_manual_trigger_meta() -> None:
    from kiro_crew.cron import CronJob, CronService, RunClaims

    svc = CronService.__new__(CronService)
    svc._jobs = [CronJob(id="j1", name="test", schedule="* * * * *", message="hi")]
    svc._runs = RunClaims()
    svc._loop = None
    svc._file = None

    seen: list[object] = []

    async def fake_run(job, claim=None):
        seen.append(claim)

    with patch.object(svc, "_run_job_isolated", side_effect=fake_run), patch.object(
        svc, "_synced_snapshot", lambda include_disabled=True: list(svc._jobs)
    ):
        await svc.run_job("j1")

    (claim,) = seen
    assert claim.trigger == "manual"
    # The wrapper's backstop releases the whole claim once the run task is done.
    assert "j1" not in svc._claims


# ── Run-result freshness (stale-summary fabrication regression) ──────────
#
# ``job.last_result`` is a cross-run context-carry field: failure paths
# (timeout, callback exception, no-output command) and script Skip end the
# run WITHOUT assigning it. The history recorder must not attribute the
# carried-over previous result to the current run — a timed-out run was
# observed recording the prior success's summary verbatim.


def _read_history_rows(tmp_path: Path, job_id: str) -> list[dict]:
    job_file = tmp_path / "cron-history" / f"{job_id}.jsonl"
    assert job_file.exists(), "history record was not written"
    return [
        json.loads(line)
        for line in job_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _freshness_job(**kw):
    from kiro_crew.cron import CronJob, CronSchedule

    return CronJob(
        id=kw.pop("id", "j1"),
        name=kw.pop("name", "test"),
        message=kw.pop("message", "go"),
        schedule=kw.pop("schedule", CronSchedule(kind="every", every_secs=60)),
        **kw,
    )


class TestRunResultFreshness:
    def test_timeout_does_not_inherit_previous_result(self, tmp_path: Path) -> None:
        """A timed-out run must record its own error, not the prior run's summary."""
        import asyncio

        from kiro_crew.cron import CronService

        async def _hang(*args, **kwargs):
            await asyncio.sleep(9999)

        svc = CronService(base_dir=tmp_path)
        job = _freshness_job(last_result="prior run success summary", timeout_secs=0)
        svc._jobs = [job]
        svc._save()
        with patch.object(svc, "_execute", side_effect=_hang), patch(
            "kiro_crew.cron._JOB_TIMEOUT_SECS", 0.05
        ):
            asyncio.run(svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled")))

        (row,) = _read_history_rows(tmp_path, job.id)
        assert row["status"] == "failure"
        assert row["summary"].startswith("Timed out")
        assert row["trace"] == ""
        assert row["error"].startswith("Timed out")
        assert "prior run success summary" not in json.dumps(row)
        # Context-carry is preserved: the next run's prompt still sees the
        # last produced result (value-equal; the run itself made no new one).
        assert job.last_result == "prior run success summary"

    def test_first_run_timeout_with_no_prior_result(self, tmp_path: Path) -> None:
        """None snapshot branch: first-ever run timing out records its error."""
        import asyncio

        from kiro_crew.cron import CronService

        async def _hang(*args, **kwargs):
            await asyncio.sleep(9999)

        svc = CronService(base_dir=tmp_path)
        job = _freshness_job(timeout_secs=0)
        assert job.last_result is None
        svc._jobs = [job]
        svc._save()
        with patch.object(svc, "_execute", side_effect=_hang), patch(
            "kiro_crew.cron._JOB_TIMEOUT_SECS", 0.05
        ):
            asyncio.run(svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled")))

        (row,) = _read_history_rows(tmp_path, job.id)
        assert row["status"] == "failure"
        assert row["summary"].startswith("Timed out")
        assert row["trace"] == ""

    def test_fresh_result_still_attributed(self, tmp_path: Path) -> None:
        """A run that produces a new result records it as summary and trace."""
        import asyncio

        from kiro_crew.cron import CronService

        async def _produce(job, meta=None):
            job.set_run_result("new run output")
            job.last_status = "ok"
            job.last_error = None

        svc = CronService(base_dir=tmp_path)
        job = _freshness_job(last_result="prior run output")
        svc._jobs = [job]
        svc._save()
        with patch.object(svc, "_execute", side_effect=_produce):
            asyncio.run(svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled")))

        (row,) = _read_history_rows(tmp_path, job.id)
        assert row["status"] == "success"
        assert row["summary"] == "new run output"
        assert row["trace"] == "new run output"

    def test_reassigning_identical_interned_literal_counts_as_fresh(
        self, tmp_path: Path
    ) -> None:
        """Re-producing the interned literal "ok" (script-ok path) is fresh.

        String identity/equality cannot distinguish this from a result-less
        run — CPython interns the literal — which is why freshness comes
        from the ``result_produced`` marker set by ``set_run_result``.
        """
        import asyncio

        from kiro_crew.cron import CronService

        async def _script_ok(job, meta=None):
            job.set_run_result("ok")  # interned literal, same object every run
            job.last_status = "ok"
            job.last_error = None

        svc = CronService(base_dir=tmp_path)
        job = _freshness_job(last_result="ok")
        svc._jobs = [job]
        svc._save()
        with patch.object(svc, "_execute", side_effect=_script_ok):
            asyncio.run(svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled")))

        (row,) = _read_history_rows(tmp_path, job.id)
        assert row["status"] == "success"
        assert row["summary"] == "ok"

    def test_repeated_single_char_result_counts_as_fresh(self, tmp_path: Path) -> None:
        """Re-producing a single-char result (e.g. "y") is fresh.

        CPython caches single-character latin-1 strings as singletons, so
        even a re-boxed snapshot ``(s + " ")[:-1]`` collapses back to the
        cached object — the case that broke the identity-snapshot approach.
        The ``result_produced`` marker is immune to it.
        """
        import asyncio

        from kiro_crew.cron import CronService

        async def _one_char(job, meta=None):
            job.set_run_result("y")
            job.last_status = "ok"
            job.last_error = None

        svc = CronService(base_dir=tmp_path)
        job = _freshness_job(last_result="y")
        svc._jobs = [job]
        svc._save()
        with patch.object(svc, "_execute", side_effect=_one_char):
            asyncio.run(svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled")))

        (row,) = _read_history_rows(tmp_path, job.id)
        assert row["status"] == "success"
        assert row["summary"] == "y"
        assert row["trace"] == "y"

    def test_successful_run_without_result_records_empty_summary(
        self, tmp_path: Path
    ) -> None:
        """A run ending ok without producing output (e.g. script Skip, command
        with empty output) must not surface the previous run's result."""
        import asyncio

        from kiro_crew.cron import CronService

        async def _no_output(job, meta=None):
            job.last_status = "ok"
            job.last_error = None

        svc = CronService(base_dir=tmp_path)
        job = _freshness_job(last_result="prior run output")
        svc._jobs = [job]
        svc._save()
        with patch.object(svc, "_execute", side_effect=_no_output):
            asyncio.run(svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled")))

        (row,) = _read_history_rows(tmp_path, job.id)
        assert row["status"] == "success"
        assert row["summary"] == ""
        assert row["trace"] == ""
        # Carried-over context is untouched for the next prompt build.
        assert job.last_result == "prior run output"

    def test_freshness_marker_resets_between_runs(self, tmp_path: Path) -> None:
        """A producing run followed by a result-less run on the SAME job
        object must not leak run 1's freshness marker into run 2's history."""
        import asyncio

        from kiro_crew.cron import CronService

        async def _produce(job, meta=None):
            job.set_run_result("run one output")
            job.last_status = "ok"
            job.last_error = None

        async def _no_output(job, meta=None):
            job.last_status = "ok"
            job.last_error = None

        svc = CronService(base_dir=tmp_path)
        job = _freshness_job()
        svc._jobs = [job]
        svc._save()
        with patch.object(svc, "_execute", side_effect=_produce):
            asyncio.run(svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled")))
        with patch.object(svc, "_execute", side_effect=_no_output):
            asyncio.run(svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled")))

        row1, row2 = _read_history_rows(tmp_path, job.id)
        assert row1["summary"] == "run one output"
        assert row2["status"] == "success"
        assert row2["summary"] == ""
        assert row2["trace"] == ""
        # Context-carry for the next prompt still holds run 1's value.
        assert job.last_result == "run one output"


# ── Unusable history directory degrades instead of killing cron ───────────
#
# `_deny_leaf` refuses only paths naming the ``cron-history`` leaf; the sibling job
# store stays writable. The denial is PERSISTENT, as a sandbox profile's is, so
# later paths such as `rotate_all()` (awaited unguarded by `start()`) meet it too.
#
# Branch table for `_prepare_dir` / `_probe_usable` (every row is covered
# below), where "stat" stands for the stat + directory-scan pair that
# `Path.exists()` and `Path.glob()` need:
#
#   mkdir ok                          -> enabled
#   mkdir denied, stat ok,  open ok   -> enabled  (existing but un-mkdir-able)
#   mkdir denied, stat DENIED, open ok-> disabled (lock file alone is not proof)
#   mkdir denied, all denied          -> disabled
#   mkdir EEXIST, stat DENIED         -> disabled, DEBUG only (sandbox mask)
#   mkdir EEXIST, stat ok, not a dir  -> disabled, WARNING (a real fault)
#   constructed enabled, later OSError-> degrades to disabled, never raises


def _leaf_denier(func, leaf: str):
    def _wrapped(path, *a, **kw):
        if isinstance(path, (str, os.PathLike)) and leaf in os.fspath(path):
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return func(path, *a, **kw)

    return _wrapped


@contextlib.contextmanager
def _deny_leaf(*names: str, leaf: str = "cron-history"):
    """Refuse EPERM for each ``os.<name>`` call that targets *leaf*."""
    with contextlib.ExitStack() as stack:
        for name in names:
            stack.enter_context(patch(f"os.{name}", _leaf_denier(getattr(os, name), leaf)))
        yield


def test_mkdir_denied_but_dir_usable_keeps_history_enabled(tmp_path: Path) -> None:
    """An existing directory whose mkdir is refused is still usable.

    ``mkdir(parents=True, exist_ok=True)`` raises anyway because pathlib
    consults ``Path.is_dir()`` to decide whether ``exist_ok`` applies. Without
    the tolerant construction this raises PermissionError out of
    ``CronHistoryStore.__init__``.
    """
    (tmp_path / "cron-history").mkdir()
    with _deny_leaf("mkdir"):
        store = CronHistoryStore(base_dir=tmp_path)
        assert store.enabled is True


@pytest.mark.asyncio
async def test_mkdir_denied_but_dir_usable_still_persists(tmp_path: Path) -> None:
    """That tolerated store is a real store, with the denial still in force."""
    (tmp_path / "cron-history").mkdir()
    with _deny_leaf("mkdir"):
        store = CronHistoryStore(base_dir=tmp_path)
        await store.append(_record(job_id="j1", run_id="r1"))
        rows, total = await store.get_job_history("j1")
        assert store.enabled is True
        assert total == 1
        assert rows[0]["run_id"] == "r1"


def test_stat_denied_disables_history_even_when_lock_opens(tmp_path: Path) -> None:
    """A stat-denied directory is NOT usable, however well the lock file opens.

    ``Path.exists()`` and ``Path.glob()`` re-raise EPERM (pathlib's
    ``_ignore_error`` covers ENOENT/ENOTDIR/EBADF/ELOOP, not EPERM), so a
    probe that only opened the lock file reported this store as enabled and the
    read/rotate paths then raised.
    """
    (tmp_path / "cron-history").mkdir()
    with _deny_leaf("mkdir", "stat", "scandir", "listdir"):
        store = CronHistoryStore(base_dir=tmp_path)
        assert store.enabled is False


def _exists_mkdir(func, leaf: str):
    def _wrapped(path, *a, **kw):
        if isinstance(path, (str, os.PathLike)) and leaf in os.fspath(path):
            raise FileExistsError(errno.EEXIST, "File exists")
        return func(path, *a, **kw)

    return _wrapped


def _confined(value: bool):
    return patch.object(cron_history_mod, "_sandbox_confined", return_value=value)


def _masked_mkdir_eexist():
    return patch("os.mkdir", _exists_mkdir(os.mkdir, "cron-history"))


def _masked_mkdir_eperm():
    return _deny_leaf("mkdir")


@pytest.mark.parametrize("mkdir_shape", [_masked_mkdir_eexist, _masked_mkdir_eperm])
def test_sandbox_masked_dir_logs_debug_not_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, mkdir_shape
) -> None:
    """A sandbox mask is expected, so it must not print a fault warning.

    Under an agent's sandbox the healthy history dir answers EPERM to stat,
    and mkdir answers EEXIST or EPERM depending on the route. History stays
    off in that process because the gateway records runs, so a WARNING on
    every ``kirocrew cron`` CLI run would only be misread as a fault.
    """
    (tmp_path / "cron-history").mkdir()
    caplog.set_level(logging.DEBUG, logger="kiro_crew.cron_history")
    with _confined(True), mkdir_shape(), _deny_leaf("stat", "scandir", "listdir"):
        store = CronHistoryStore(base_dir=tmp_path)
    assert store.enabled is False
    ours = [r for r in caplog.records if r.name == "kiro_crew.cron_history"]
    assert not [r for r in ours if r.levelno >= logging.WARNING]
    assert any(
        r.levelno == logging.DEBUG and "not available in this sandbox" in r.getMessage()
        for r in ours
    )


def test_regular_file_at_history_path_still_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A regular file where the dir should be is a real fault: keep the WARNING."""
    (tmp_path / "cron-history").write_text("not a directory")
    caplog.set_level(logging.DEBUG, logger="kiro_crew.cron_history")
    with _confined(True):
        store = CronHistoryStore(base_dir=tmp_path)
    assert store.enabled is False
    assert any(
        r.levelno == logging.WARNING and "cron history disabled" in r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.cron_history"
    )


def test_denied_missing_dir_still_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Stat denied on a name the parent does not list is not a mask: warn."""
    caplog.set_level(logging.DEBUG, logger="kiro_crew.cron_history")
    with _confined(True), _deny_leaf("mkdir", "stat", "scandir", "listdir"):
        store = CronHistoryStore(base_dir=tmp_path)
    assert store.enabled is False
    assert any(
        r.levelno == logging.WARNING and "cron history disabled" in r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.cron_history"
    )


def test_unconfined_process_with_mask_shape_still_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The gateway is not sandboxed, so the same denial there is a real fault.

    A listed name whose stat is refused can also come from an operator's
    symlink into storage with an unsearchable ancestor. Without evidence of
    agent confinement that must stay a WARNING.
    """
    (tmp_path / "cron-history").mkdir()
    caplog.set_level(logging.DEBUG, logger="kiro_crew.cron_history")
    with _confined(False), _deny_leaf("mkdir", "stat", "scandir", "listdir"):
        store = CronHistoryStore(base_dir=tmp_path)
    assert store.enabled is False
    assert any(
        r.levelno == logging.WARNING and "cron history disabled" in r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.cron_history"
    )


def test_sandbox_confined_reads_the_launch_mark_and_the_probe() -> None:
    """``cli.main`` pops the env marker, so the noted launch mark must count."""
    from kiro_crew import sandbox_launch_mark

    with (
        patch.object(sandbox_launch_mark, "launched_in_sandbox", return_value=True),
        patch("kiro_crew.sandbox_unavailable.agent_confinement_evidence", return_value=None),
    ):
        assert cron_history_mod._sandbox_confined() is True
    with (
        patch.object(sandbox_launch_mark, "launched_in_sandbox", return_value=False),
        patch(
            "kiro_crew.sandbox_unavailable.agent_confinement_evidence",
            return_value="cgroup scope",
        ),
    ):
        assert cron_history_mod._sandbox_confined() is True
    with (
        patch.object(sandbox_launch_mark, "launched_in_sandbox", return_value=False),
        patch("kiro_crew.sandbox_unavailable.agent_confinement_evidence", return_value=None),
    ):
        assert cron_history_mod._sandbox_confined() is False
    with (
        patch.object(sandbox_launch_mark, "launched_in_sandbox", return_value=False),
        patch(
            "kiro_crew.sandbox_unavailable.agent_confinement_evidence",
            side_effect=RuntimeError("probe broke"),
        ),
    ):
        assert cron_history_mod._sandbox_confined() is False


def test_unwritable_dir_disables_history_without_raising(tmp_path: Path) -> None:
    """A wholly denied directory disables history instead of raising."""
    with _deny_leaf("mkdir", "stat", "scandir", "listdir", "open"):
        store = CronHistoryStore(base_dir=tmp_path)
        assert store.enabled is False


@pytest.mark.asyncio
async def test_disabled_store_operations_are_inert(tmp_path: Path) -> None:
    """Every entry point no-ops on a disabled store; none of them raise."""
    with _deny_leaf("mkdir", "stat", "scandir", "listdir", "open"):
        store = CronHistoryStore(base_dir=tmp_path)
        assert store.enabled is False
        await store.append(_record(job_id="j1", run_id="r1"))
        assert await store.get_job_history("j1") == ([], 0)
        assert await store.get_all_history() == ([], 0)
        assert await store.get_run_detail("j1", "r1") is None
        assert await store.delete_job_history("j1") is False
        await store.rotate("j1")
        await store.rotate_all()


@pytest.mark.asyncio
async def test_runtime_oserror_degrades_instead_of_propagating(tmp_path: Path) -> None:
    """A store that constructed healthy still degrades on a later failure.

    The invariant is enforced at the store, so it does not depend on each of
    the service's call sites wrapping history in try/except.
    """
    store = CronHistoryStore(base_dir=tmp_path)
    assert store.enabled is True
    with patch.object(
        store, "_rotate_all_sync", side_effect=PermissionError(errno.EPERM, "nope")
    ):
        await store.rotate_all()
    assert store.enabled is False
    # Subsequent operations are inert rather than raising.
    await store.append(_record(job_id="j1", run_id="r1"))
    assert await store.get_all_history() == ([], 0)


@pytest.mark.asyncio
async def test_transient_oserror_costs_one_record_and_stays_enabled(tmp_path: Path) -> None:
    """A full disk must not disable history for the process's lifetime.

    Only a denial is a standing condition. Disabling on any OSError would lose
    every subsequent run's record over a momentary ENOSPC — strictly worse than
    the pre-existing behaviour, where each call site caught its own failure and
    the next run wrote normally.
    """
    store = CronHistoryStore(base_dir=tmp_path)
    with patch.object(
        store, "_append_sync", side_effect=OSError(errno.ENOSPC, "No space left on device")
    ):
        await store.append(_record(job_id="j1", run_id="lost"))
    assert store.enabled is True, "a transient failure must not disable history"
    # The next write lands normally.
    await store.append(_record(job_id="j1", run_id="kept"))
    rows, total = await store.get_job_history("j1")
    assert total == 1
    assert rows[0]["run_id"] == "kept"


@pytest.mark.asyncio
async def test_denial_errnos_disable_but_transient_ones_do_not(tmp_path: Path) -> None:
    """Pin the exact errno split `_degrade` keys on."""
    for code in (errno.EPERM, errno.EACCES, errno.EROFS):
        store = CronHistoryStore(base_dir=tmp_path)
        with patch.object(store, "_append_sync", side_effect=OSError(code, "denied")):
            await store.append(_record(job_id="j", run_id="r"))
        assert store.enabled is False, f"errno {code} is a denial and must disable"
    for code in (errno.ENOSPC, errno.EMFILE, errno.EIO):
        store = CronHistoryStore(base_dir=tmp_path)
        with patch.object(store, "_append_sync", side_effect=OSError(code, "transient")):
            await store.append(_record(job_id="j", run_id="r"))
        assert store.enabled is True, f"errno {code} is transient and must NOT disable"


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["of a job", "of all jobs", "of one run", "for a rewrite"])
@pytest.mark.parametrize(
    "windows, denied, stays_on",
    [(True, 1, True), (True, None, False), (False, 1, False)],
    ids=["a moment", "for good", "not on Windows"],
)
async def test_a_read_that_meets_a_replace_on_windows_does_not_turn_history_off(
    store: CronHistoryStore,
    monkeypatch: pytest.MonkeyPatch,
    read: str,
    windows: bool,
    denied: "int | None",
    stays_on: bool,
) -> None:
    """There a file is denied to a reader for the moment in which it is replaced. A denial
    that lasts, and any on a system that lets the two overlap, turns history off as ever."""
    await store.append(_record(job_id="job1", run_id="r1"))
    real, tries = Path.read_bytes, []

    def _meets(path: Path) -> bytes:
        tries.append(path.name)
        if denied is None or len(tries) <= denied:
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(path)

    monkeypatch.setattr(atomic_write_mod, "_REPLACE_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(atomic_write_mod.platform_compat, "IS_WINDOWS", windows)
    monkeypatch.setattr(Path, "read_bytes", _meets)
    if read == "of a job":
        found = (await store.get_job_history("job1"))[1] == 1
    elif read == "of all jobs":
        found = (await store.get_all_history())[1] == 1
    elif read == "of one run":
        found = await store.get_run_detail("job1", "r1") is not None
    else:
        monkeypatch.setattr(store, "_lock", lambda: 0)
        monkeypatch.setattr(store, "_unlock", lambda fd: None)

        def failed(row: CronRunRecord, _lines: list[bytes], at: int) -> int:
            row.status = "failure"
            return at

        await store.file_again("job1", "r1", failed)
        monkeypatch.setattr(Path, "read_bytes", real)
        (row,), _ = await store.get_job_history("job1") if store.enabled else (({},), 0)
        found = row.get("status") == "failure"
    assert (found, store.enabled) == (stays_on, stays_on)
    assert len(tries) >= 2 if stays_on else tries


def test_cron_service_survives_unusable_history_dir(tmp_path: Path) -> None:
    """CronService still constructs and schedules when history is unusable.

    This is the reported blast radius: the store is built in
    ``CronService.__init__``, so a throw there takes the whole cron subsystem
    down — gateway scheduler, MCP ``cron_add``/``cron_list``/``cron_trigger``
    and ``kirocrew cron list`` alike, none of which need history to work.
    """
    from kiro_crew.cron import CronService

    with _deny_leaf("mkdir", "stat", "scandir", "listdir", "open"):
        svc = CronService(base_dir=tmp_path)
        assert svc.get_history().enabled is False
        assert svc.list_jobs() == []


def test_cron_service_start_survives_stat_denied_history(tmp_path: Path) -> None:
    """``start()`` must not raise when the history leaf is stat-denied.

    ``start()`` awaits ``rotate_all()`` WITHOUT a try/except, so a store that
    wrongly reports itself enabled turns this into a fatal gateway-startup
    error even though the constructor survived.
    """
    from kiro_crew.cron import CronService

    async def _boot() -> None:
        with _deny_leaf("mkdir", "stat", "scandir", "listdir"):
            svc = await CronService.create(base_dir=tmp_path)
            assert svc.get_history().enabled is False
            try:
                await svc.start()
            finally:
                await svc.stop()

    (tmp_path / "cron-history").mkdir(exist_ok=True)
    asyncio.run(_boot())


def test_create_factory_prepares_history_off_the_event_loop(tmp_path: Path) -> None:
    """``CronService.create()`` must resolve history usability off the loop.

    Directory setup is synchronous filesystem I/O, so ``prepare()`` must run in a
    worker thread, never on the gateway's sole event loop.
    """
    import threading

    from kiro_crew.cron import CronService

    async def _boot() -> None:
        loop_thread = threading.get_ident()
        prepare_threads: list[int] = []
        orig = CronHistoryStore.prepare

        def _track(self: CronHistoryStore) -> None:
            prepare_threads.append(threading.get_ident())
            return orig(self)

        with patch.object(CronHistoryStore, "prepare", _track):
            svc = await CronService.create(base_dir=tmp_path)

        assert prepare_threads, "the factory must still prepare the history store"
        assert all(t != loop_thread for t in prepare_threads), (
            "history prepare() must run in a worker thread, never on the event loop"
        )
        assert svc.get_history().enabled is True

    asyncio.run(_boot())


def test_deferred_store_reads_as_disabled_until_prepared(tmp_path: Path) -> None:
    """A deferred store is disabled until prepare() runs.

    Fail-safe direction: a read racing the prepare degrades to empty history
    rather than touching a directory whose usability is still unknown.
    """
    store = CronHistoryStore(base_dir=tmp_path, _defer_prepare=True)
    assert store.enabled is False
    store.prepare()
    assert store.enabled is True
    # Idempotent: a second prepare neither re-probes nor flips the verdict.
    store.prepare()
    assert store.enabled is True


# ── append enforces the caps (not only an explicit rotate) ───────────────


@pytest.fixture
def small_store(tmp_path: Path) -> CronHistoryStore:
    """Store with tiny caps so the bound is reachable without thousands of writes."""
    return CronHistoryStore(
        base_dir=tmp_path,
        cron_max_records_per_job=5,
        cron_max_index_records=8,
    )


@pytest.mark.asyncio
async def test_append_bounds_the_job_file_without_an_explicit_rotate(
    small_store: CronHistoryStore,
) -> None:
    """The per-job cap must hold continuously, not just after a rotate call.

    ``rotate_all`` runs once, from ``CronService.start``. A gateway that stays up
    keeps appending, so a cap enforced only at startup does not bound anything
    for the lifetime of the process — which is exactly when the history grows.
    """
    for i in range(12):
        await small_store.append(_record(run_id=f"r{i}"))

    records, total = await small_store.get_job_history("job1", limit=50)
    assert total == 5, "job file grew past cron_max_records_per_job"
    # Newest kept, oldest dropped — same end state an explicit rotate produces.
    assert [r["run_id"] for r in records] == ["r11", "r10", "r9", "r8", "r7"]


@pytest.mark.asyncio
async def test_append_bounds_the_global_index(
    small_store: CronHistoryStore, tmp_path: Path
) -> None:
    """The index is read whole on every dashboard history request, so it is
    the file whose unbounded growth costs the most."""
    for i in range(20):
        await small_store.append(_record(job_id=f"job{i % 3}", run_id=f"r{i}"))

    index_path = tmp_path / "cron-history" / "_index.jsonl"
    index_lines = index_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(index_lines) == 8, "index grew past cron_max_index_records"
    # Newest-first retention across jobs, matching rotate_all's behaviour.
    assert [json.loads(ln)["run_id"] for ln in index_lines] == [f"r{i}" for i in range(12, 20)]


@pytest.mark.asyncio
async def test_append_under_the_cap_keeps_every_record(
    small_store: CronHistoryStore,
) -> None:
    """Negative control: the trim must not fire AT or below the cap.

    The retained rows alone cannot see a needless rewrite, so ``replace_with_retry`` is
    spied. Exactly 5 records sit the file ON the cap, where a ``<=`` -> ``<`` slip shows.
    """
    with patch.object(cron_history_mod, "replace_with_retry") as replace_spy:
        for i in range(5):
            await small_store.append(_record(run_id=f"r{i}"))
        replace_spy.assert_not_called()

    records, total = await small_store.get_job_history("job1", limit=50)
    assert total == 5
    assert [r["run_id"] for r in records] == ["r4", "r3", "r2", "r1", "r0"]


@pytest.mark.asyncio
async def test_append_trim_preserves_the_full_trace_of_kept_records(
    small_store: CronHistoryStore,
) -> None:
    """Trimming rewrites the job file; the surviving records must stay intact,
    including the trace that only ``get_run_detail`` returns."""
    for i in range(9):
        await small_store.append(_record(run_id=f"r{i}", trace=f"trace-{i}"))

    detail = await small_store.get_run_detail("job1", "r8")
    assert detail is not None
    assert detail["trace"] == "trace-8"
    assert await small_store.get_run_detail("job1", "r0") is None


@pytest.mark.asyncio
async def test_append_for_a_job_named_index_does_not_truncate_the_global_index(
    small_store: CronHistoryStore, tmp_path: Path
) -> None:
    """A job whose id is ``_index`` must not trim the shared index at the
    smaller per-job cap.

    ``_job_path('_index')`` resolves onto ``_index.jsonl``; such an id arrives only
    through an imported or hand-edited ``crons.json``.
    """
    for i in range(12):
        await small_store.append(_record(job_id="_index", run_id=f"r{i}"))

    index_path = tmp_path / "cron-history" / "_index.jsonl"
    index_lines = index_path.read_text(encoding="utf-8").strip().splitlines()
    # Bounded by the INDEX cap (8), not the per-job cap (5).
    assert len(index_lines) == 8


# ── append-time trim is safe against a lock-free reader (Windows) ─────────


@pytest.mark.asyncio
async def test_append_trim_replaces_through_the_retrying_helper(
    small_store: CronHistoryStore,
) -> None:
    """The append-time trim must replace through ``replace_with_retry``.

    On Windows a lock-free dashboard read holding the file open makes a bare
    ``os.replace`` raise EACCES, which would reach ``_degrade`` and disable history.
    """
    replaced: list[str] = []
    real = cron_history_mod.replace_with_retry

    def _spy(src, dst):
        replaced.append(os.path.basename(str(dst)))
        return real(src, dst)

    with patch.object(cron_history_mod, "replace_with_retry", _spy):
        for i in range(12):  # crosses the per-job (5) and index (8) caps
            await small_store.append(_record(run_id=f"r{i}"))

    # Both files were trimmed, and every trim went through the retrying helper,
    # so neither replace can raise a bare Windows sharing violation.
    assert "job1.jsonl" in replaced
    assert "_index.jsonl" in replaced


# ── _lock fd on acquire failure ────────────────────────────────────────────


def test_lock_closes_fd_when_acquire_raises(store: CronHistoryStore) -> None:
    """A lock-acquire timeout must not leak the ``.history.lock`` fd.

    ``_lock`` opens the lock file and then acquires it. When the acquire raises
    (an ``OSError`` on timeout), no fd has been returned for the caller to
    close, so ``_lock`` closes it itself before re-raising. A leaked handle on
    Windows blocks deleting the lock file or the history folder.
    """
    from kiro_crew import platform_compat

    store._dir.mkdir(parents=True, exist_ok=True)

    opened: dict[str, int] = {}
    real_open = platform_compat.open_create_or_existing

    def _spy_open(*args, **kwargs):
        fd = real_open(*args, **kwargs)
        opened["fd"] = fd
        return fd

    closed: list[int] = []
    real_close = os.close

    def _spy_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    with patch.object(platform_compat, "open_create_or_existing", _spy_open), patch.object(
        platform_compat, "acquire_lock", side_effect=OSError(errno.EAGAIN, "timeout")
    ), patch("os.close", _spy_close):
        with pytest.raises(OSError):
            store._lock()
        fd = opened["fd"]
        assert fd in closed, "the opened lock fd was not closed on acquire failure"
        with pytest.raises(OSError):
            os.fstat(fd)  # a closed fd raises EBADF


def test_lock_returns_open_fd_on_success(store: CronHistoryStore) -> None:
    """The normal acquire path still hands back a usable, open fd."""
    from kiro_crew import platform_compat

    store._dir.mkdir(parents=True, exist_ok=True)
    fd = store._lock()
    try:
        os.fstat(fd)  # open fd: no raise
        # The fd really holds the lock: a second opener cannot take it.
        with platform_compat.open_lock_file(store._lock_path()) as other:
            assert platform_compat.try_acquire_lock(other, exclusive=True) is False
    finally:
        store._unlock(fd)
