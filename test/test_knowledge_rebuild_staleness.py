"""The corpus rebuild's single-flight window across DST and host zone changes.

``start_rebuild_job`` refuses a second rebuild while a rebuild row in ``processing``
heartbeated within ``_REBUILD_STALE_AFTER``. Those stamps are UTC instants, so the
window is ten real minutes whatever the local wall clock does; a stamp an older build
wrote without an offset reads as local time. The ``store`` fixture comes from
``knowledge_helpers.py``; ``local_tz`` sets the process's zone.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from knowledge_helpers import store_fixture  # noqa: F401

from kiro_crew.embeddings import PRIORITY_NORMAL
from kiro_crew.testing.clock import ManualClock

# New York leaves 02:00 EST for 03:00 EDT at 07:00Z on 8 Mar 2026 and leaves 02:00 EDT
# for 01:00 EST at 06:00Z on 1 Nov 2026; Singapore (+08:00) and Pitcairn (-08:00) keep
# one offset all year.
_NEW_YORK = "America/New_York"
_SPRING_FORWARD = datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc)
_FALL_BACK = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)
_WEST, _EAST = "Pacific/Pitcairn", "Asia/Singapore"
_ZONE_DAY = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
_MINUTE = timedelta(minutes=1)


def _rebuild_clock(monkeypatch, at: datetime) -> ManualClock:
    """Freeze the clock the rebuild owner stamps and judges its job row by at instant *at*."""
    from kiro_crew.knowledge import ingestion

    clock = ManualClock(start=at.timestamp())
    clock.install(monkeypatch, ingestion, time=False, datetime=True)
    return clock


def _rebuild_rows(store) -> dict:
    rows = store.db.execute(
        "SELECT id, status, error FROM ingestion_jobs WHERE source_id IS NULL"
    ).fetchall()
    return {r["id"]: (r["status"], r["error"]) for r in rows}


def _stamps(store, job_id: str) -> tuple[str, str]:
    row = store.db.execute(
        "SELECT created_at, updated_at FROM ingestion_jobs WHERE id = ?", (job_id,)
    ).fetchone()
    return row["created_at"], row["updated_at"]


class TestRebuildStalenessOnInstants:
    @pytest.mark.parametrize(
        ("beat_zone", "claim_zone", "beat", "minutes", "live"),
        [
            pytest.param(
                _NEW_YORK, _NEW_YORK, _SPRING_FORWARD - 2 * _MINUTE, 3, True, id="spring-live"
            ),
            pytest.param(
                _NEW_YORK, _NEW_YORK, _SPRING_FORWARD - 15 * _MINUTE, 15, False, id="spring-dead"
            ),
            pytest.param(_NEW_YORK, _NEW_YORK, _FALL_BACK - 2 * _MINUTE, 7, True, id="fall-live"),
            pytest.param(
                _NEW_YORK, _NEW_YORK, _FALL_BACK - 10 * _MINUTE, 15, False, id="fall-dead"
            ),
            pytest.param(_EAST, _WEST, _ZONE_DAY, 5, True, id="westward-live"),
            pytest.param(_EAST, _WEST, _ZONE_DAY, 15, False, id="westward-dead"),
            pytest.param(_WEST, _EAST, _ZONE_DAY, 5, True, id="eastward-live"),
            pytest.param(_WEST, _EAST, _ZONE_DAY, 15, False, id="eastward-dead"),
        ],
    )
    def test_the_window_is_ten_real_minutes_across_a_clock_change(
        self, store, local_tz, monkeypatch, beat_zone, claim_zone, beat, minutes, live
    ):
        # A rebuild that last stamped its row `minutes` real minutes ago keeps the slot
        # while that is inside the window and is swept once it is past it, whatever the
        # wall clock did in between (the zone change is the process's own, as after a
        # restart on a host moved to another zone).
        from kiro_crew.knowledge.ingestion import start_rebuild_job

        local_tz(beat_zone)
        clock = _rebuild_clock(monkeypatch, beat)
        first = start_rebuild_job(store)
        beat_wall = datetime.fromtimestamp(beat.timestamp())
        local_tz(claim_zone)
        clock.advance(minutes * 60)
        claim = beat + timedelta(minutes=minutes)
        crossed = datetime.fromtimestamp(claim.timestamp()) - beat_wall
        assert crossed != claim - beat, "the case crosses no clock change"

        second = start_rebuild_job(store)

        if live:
            assert second is None
            assert _rebuild_rows(store) == {first: ("processing", None)}
        else:
            assert second is not None
            assert _rebuild_rows(store) == {
                first: ("abandoned", "abandoned: updated_at past staleness window"),
                second: ("processing", None),
            }

    @pytest.mark.parametrize("zone", ["UTC", "Pacific/Kiritimati", "America/St_Johns"])
    def test_a_steady_clock_keeps_the_window_and_its_edge(self, store, local_tz, monkeypatch, zone):
        # No clock change: a claim one microsecond inside the window is refused and one
        # at the window's edge sweeps the row, as the claim always did.
        from kiro_crew.knowledge.ingestion import _REBUILD_STALE_AFTER, start_rebuild_job

        local_tz(zone)
        clock = _rebuild_clock(monkeypatch, datetime(2026, 6, 16, 12, 0, tzinfo=timezone.utc))
        first = start_rebuild_job(store)
        assert start_rebuild_job(store) is None
        clock.advance((_REBUILD_STALE_AFTER - timedelta(microseconds=1)).total_seconds())
        assert start_rebuild_job(store) is None
        clock.advance(0.000001)

        second = start_rebuild_job(store)

        assert second is not None
        assert _rebuild_rows(store) == {
            first: ("abandoned", "abandoned: updated_at past staleness window"),
            second: ("processing", None),
        }

    def test_a_row_from_an_older_build_reads_as_local_time(self, store, local_tz, monkeypatch):
        # An older build stamped rebuild rows with naive local time. 01:50 on 1 Nov in
        # New York names 05:50Z (the hour's first pass): a claim 5 real minutes later is
        # refused, and one 15 real minutes later, at 01:05 EST, sweeps the row.
        from kiro_crew.knowledge.ingestion import start_rebuild_job

        local_tz(_NEW_YORK)
        store.db.execute(
            "INSERT INTO ingestion_jobs (id, source_id, status, created_at, updated_at) "
            "VALUES ('olderbuild01', NULL, 'processing', ?, ?)",
            ("2026-11-01T01:45:00", "2026-11-01T01:50:00"),
        )
        store.db.commit()
        clock = _rebuild_clock(monkeypatch, _FALL_BACK - 5 * _MINUTE)
        assert start_rebuild_job(store) is None
        clock.advance(10 * 60)

        job_id = start_rebuild_job(store)

        assert job_id is not None
        assert _rebuild_rows(store) == {
            "olderbuild01": ("abandoned", "abandoned: updated_at past staleness window"),
            job_id: ("processing", None),
        }

    @pytest.mark.asyncio
    async def test_no_second_rebuild_starts_while_the_first_heartbeats(
        self, store, local_tz, monkeypatch
    ):
        # Each embed takes four real minutes and the run crosses New York's 02:00 EST ->
        # 03:00 EDT; a claim between items must find the running job's heartbeat fresh.
        from kiro_crew.knowledge.ingestion import rebuild_embeddings, start_rebuild_job

        local_tz(_NEW_YORK)
        clock = _rebuild_clock(monkeypatch, _SPRING_FORWARD - 8 * _MINUTE)
        for i in range(4):
            store.add_item(f"beat {i}", "body", "document")
        job_id = start_rebuild_job(store)
        claims: list = []
        beats: list[str] = []

        class _SlowEmbedder:
            model, dim, content_budget = "fake-embed", 4, 10_000

            def embed_for_item(self, title, summary, content=None, *, priority=PRIORITY_NORMAL):
                clock.advance(4 * 60)
                claims.append(start_rebuild_job(store))
                beats.append(_stamps(store, job_id)[1])
                return [0.1, 0.2, 0.3, 0.4]

        processed = await rebuild_embeddings(store, _SlowEmbedder(), job_id=job_id, pace=False)

        assert processed == 4
        assert claims == [None] * 4
        assert list(_rebuild_rows(store)) == [job_id]
        # Every stamp on the row is UTC with its offset, one instant whatever the zone:
        # the claim's, each heartbeat an embed saw, and the last one the run left.
        stamps = [*_stamps(store, job_id), *beats]
        assert {datetime.fromisoformat(s).utcoffset() for s in stamps} == {timedelta(0)}
        assert len(set(beats)) == 4, f"the row's heartbeat did not advance: {beats}"
