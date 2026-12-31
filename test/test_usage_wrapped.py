"""Tests for kiro_crew.dashboard.handlers.usage_wrapped (the Wrapped year totals)."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.dashboard.handlers.usage_wrapped as wrapped_mod
import kiro_crew.model_registry as model_registry
import kiro_crew.sel as sel_mod
from kiro_crew.dashboard.handlers.usage_wrapped import api_usage_wrapped, year_totals


def _ts(day: str, hour: int = 12) -> str:
    # A LOCAL wall time, so the row's local day is ``day`` in every zone.
    return datetime.fromisoformat(f"{day}T{hour:02d}:00:00").astimezone().isoformat()


def _rec(day: str, slot: str, **over) -> dict:
    rec = {
        "_type": "tokens",
        "ts": _ts(day),
        "slot": slot,
        "agent": "kirocrew",
        "model": "claude-opus-4.5",
        "provider": "acp",
        "credits": 1.0,
        "duration_ms": 1_800_000,
        "surface": "dashboard",
    }
    rec.update(over)
    return rec


@pytest.fixture
def shard_dir(tmp_path, monkeypatch):
    d = tmp_path / "tokens"
    d.mkdir()
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", d)
    return d


def _write(shard_dir, day: str, records: list[dict]) -> None:
    (shard_dir / f"{day}.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8"
    )


def test_an_empty_store_answers_zeros(shard_dir):
    out = year_totals(2026)
    assert out["turns"] == 0
    assert out["hours"] == 0
    assert out["models"] == []
    assert out["busiest_day"] == ""
    assert out["busiest_sessions"] == 0
    assert out["on_their_own_share"] == 0.0
    assert len(out["weekly_hours"]) == 53


def test_totals_hours_credits_and_the_busiest_day(shard_dir):
    _write(
        shard_dir, "2026-03-02", [_rec("2026-03-02", "chat-1-1"), _rec("2026-03-02", "chat-2-2")]
    )
    _write(
        shard_dir,
        "2026-03-03",
        [
            _rec("2026-03-03", "chat-1-1"),
            _rec("2026-03-03", "chat-3-3"),
            _rec("2026-03-03", "chat-4-4"),
        ],
    )

    out = year_totals(2026)

    assert out["turns"] == 5
    assert out["hours"] == 2.5
    assert out["credits"] == 5
    assert out["busiest_day"] == "2026-03-03"
    assert out["busiest_sessions"] == 3
    assert out["usual_sessions"] == 2  # (2 + 3) / 2, rounded half to even
    assert "active_days" not in out
    assert "first_day" not in out


def test_sub_agent_slots_are_not_counted_as_sessions(shard_dir):
    day = "2026-04-01"
    _write(
        shard_dir,
        day,
        [
            _rec(day, "chat-1-1"),
            _rec(day, "chat-2-2"),
            _rec(day, "subagent:a1"),
            _rec(day, "subagent:b2"),
            _rec(day, "subagent:c3"),
        ],
    )

    out = year_totals(2026)

    assert out["turns"] == 5  # their turns still count
    assert out["busiest_day"] == day
    assert out["busiest_sessions"] == 2
    assert out["usual_sessions"] == 2


def test_weeks_are_seven_day_buckets_of_the_calendar_year(shard_dir):
    # Buckets count from 1 January of the year itself, never from an ISO week.
    for day in ("2026-01-01", "2026-01-07", "2026-01-08", "2026-12-31"):
        _write(shard_dir, day, [_rec(day, "chat-1-1")])

    weeks = year_totals(2026)["weekly_hours"]

    assert len(weeks) == 53
    assert weeks[0] == 1.0  # 1 and 7 January
    assert weeks[1] == 0.5  # 8 January
    assert weeks[52] == 0.5  # 31 December, the short last bucket
    assert sum(weeks) == 2.0


def test_housekeeping_turns_count_toward_nothing(shard_dir):
    # A background writer keeps the parent chat's key and marks the surface, so
    # both spellings must drop the turn.
    _write(
        shard_dir,
        "2026-03-02",
        [
            _rec("2026-03-02", "chat-1-1"),
            _rec("2026-03-02", "chat-1-1", surface="bg:session_summary"),
            _rec("2026-03-02", "_consolidate"),
        ],
    )

    out = year_totals(2026)

    assert out["turns"] == 1
    assert out["hours"] == 0.5


def test_on_their_own_reads_the_session_key_not_the_surface(shard_dir):
    _write(
        shard_dir,
        "2026-03-02",
        [
            _rec("2026-03-02", "chat-1-1"),
            # A cron key is unattended work even when the row says "dashboard".
            _rec("2026-03-02", "cron:nightly", surface="dashboard"),
            _rec("2026-03-02", "subagent:abc"),
            # A dashboard key is a person's chat even when the row says "cron".
            _rec("2026-03-02", "chat-2-2", surface="cron"),
        ],
    )

    out = year_totals(2026)

    assert out["turns"] == 4
    assert out["on_their_own"] == 2
    assert out["on_their_own_share"] == 0.5


def test_models_are_ranked_with_the_rest_folded_into_one_bucket(shard_dir):
    recs = (
        [_rec("2026-03-02", "chat-1-1", model="a")] * 4
        + [_rec("2026-03-02", "chat-1-1", model="b")] * 3
        + [_rec("2026-03-02", "chat-1-1", model="c")] * 2
        + [_rec("2026-03-02", "chat-1-1", model="d")]
    )
    _write(shard_dir, "2026-03-02", recs)

    models = year_totals(2026)["models"]

    assert [m["model"] for m in models] == ["a", "b", "c", ""]
    assert [m["turns"] for m in models] == [4, 3, 2, 1]
    assert sum(m["share"] for m in models) == pytest.approx(1.0)


def test_model_shares_include_turns_without_a_model(shard_dir):
    day = "2026-03-02"
    records = [_rec(day, "chat-1-1", model="a")] + [_rec(day, "chat-1-1", model="")] * 9
    _write(shard_dir, day, records)

    assert year_totals(2026)["models"] == [
        {"model": "a", "turns": 1, "share": 0.1},
        {"model": "", "turns": 9, "share": 0.9},
    ]


def test_other_years_and_bad_rows_are_left_out(shard_dir):
    _write(shard_dir, "2025-12-31", [_rec("2025-12-31", "chat-1-1")])
    (shard_dir / "2026-03-02.jsonl").write_text(
        "not json\n"
        + json.dumps({"_type": "other"})
        + "\n"
        + json.dumps(_rec("2026-03-02", "chat-1-1"))
        + "\n",
        encoding="utf-8",
    )

    out = year_totals(2026)

    assert out["turns"] == 1


async def _get(query: str, app_name: str = "") -> tuple[int, dict]:
    app = web.Application()

    @web.middleware
    async def stamp_app(request, handler):
        if app_name:
            request["app"] = app_name
        return await handler(request)

    app.middlewares.append(stamp_app)
    app.router.add_get("/api/usage/wrapped", api_usage_wrapped)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/usage/wrapped" + query)
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_the_route_answers_the_requested_year(shard_dir):
    _write(shard_dir, "2025-06-01", [_rec("2025-06-01", "chat-1-1")])

    status, body = await _get("?year=2025")

    assert status == 200
    assert body["year"] == 2025
    assert body["turns"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "year", [None, "", "26", "abcd", "20261", "-202", "%C2%B2026", "%D9%A2%D9%A0%D9%A2%D9%A6"]
)
async def test_a_malformed_year_is_a_400(shard_dir, year):
    # None sends no year at all: the year is required.
    status, body = await _get("" if year is None else f"?year={year}")

    assert (status, body["code"]) == (400, "invalid_year")


@pytest.mark.asyncio
async def test_an_app_token_is_answered_404_and_audited(shard_dir, monkeypatch):
    calls: list[dict] = []

    class _Sel:
        def log_api_access(self, **kw):
            calls.append(kw)

    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel())

    status, body = await _get("?year=2026", app_name="some-app")

    assert (status, body["code"]) == (404, "not_found")
    assert calls == [
        {
            "caller": "some-app",
            "operation": "usage_wrapped",
            "outcome": "denied",
            "source": "app_isolation",
            "error": "dashboard-only endpoint",
        }
    ]


# --- Each shard is read once; past days' subtotals survive a restart ---------


def _restart(monkeypatch) -> None:
    """Forget every in-memory subtotal, as a new gateway process starts with none."""
    monkeypatch.setattr(wrapped_mod, "_memo", {}, raising=False)
    monkeypatch.setattr(wrapped_mod, "_on_disk", {}, raising=False)
    for name in ("_classified", "_folds", "_classes_on_disk"):
        monkeypatch.setattr(wrapped_mod, name, {}, raising=False)


def _append(shard_dir, day: str, records: list[dict]) -> None:
    with (shard_dir / f"{day}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write("".join(json.dumps(r) + "\n" for r in records))


def _blank_keeping_stamp(shard_dir, day: str) -> None:
    """Blank a shard's rows but keep its size and mtime: a read of it now counts nothing,
    so an answer that still counts its rows did not read it again."""
    path = shard_dir / f"{day}.jsonl"
    st = path.stat()
    path.write_bytes(b" " * (st.st_size - 1) + b"\n")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def _three_days(shard_dir) -> None:
    _write(
        shard_dir, "2026-03-01", [_rec("2026-03-01", "chat-1-1"), _rec("2026-03-01", "chat-2-2")]
    )
    _write(shard_dir, "2026-03-02", [_rec("2026-03-02", "chat-1-1", model="gpt-5", credits=0.3)])
    _write(shard_dir, "2026-03-03", [_rec("2026-03-03", "chat-3-3")])


def test_a_second_ask_reads_no_unchanged_shard(shard_dir):
    _three_days(shard_dir)
    first = year_totals(2026)
    for day in ("2026-03-01", "2026-03-02", "2026-03-03"):
        _blank_keeping_stamp(shard_dir, day)

    assert year_totals(2026) == first


def test_a_row_added_today_is_counted_without_reading_past_days_again(shard_dir):
    _three_days(shard_dir)
    assert year_totals(2026)["turns"] == 4
    _blank_keeping_stamp(shard_dir, "2026-03-01")

    _append(shard_dir, "2026-03-03", [_rec("2026-03-03", "chat-4-4")])
    out = year_totals(2026)

    assert out["turns"] == 5
    assert out["busiest_sessions"] == 2
    assert out["busiest_day"] == "2026-03-03"


def test_a_past_day_that_changes_is_read_again(shard_dir):
    _three_days(shard_dir)
    year_totals(2026)

    _append(shard_dir, "2026-03-01", [_rec("2026-03-01", "chat-9-9")])
    out = year_totals(2026)

    assert out["turns"] == 5
    assert out["busiest_day"] == "2026-03-01"
    assert out["busiest_sessions"] == 3


def test_after_a_restart_past_days_come_from_the_disk_cache(shard_dir, monkeypatch):
    _three_days(shard_dir)
    before = year_totals(2026)
    _blank_keeping_stamp(shard_dir, "2026-03-01")
    _blank_keeping_stamp(shard_dir, "2026-03-02")

    _restart(monkeypatch)
    assert year_totals(2026) == before


def test_after_a_restart_the_newest_shard_is_read_again(shard_dir, monkeypatch):
    _three_days(shard_dir)
    year_totals(2026)
    _blank_keeping_stamp(shard_dir, "2026-03-03")

    _restart(monkeypatch)
    out = year_totals(2026)

    assert out["turns"] == 3
    assert out["busiest_day"] == "2026-03-01"


def test_the_answer_is_the_same_cold_warm_and_after_a_restart(shard_dir, monkeypatch):
    _three_days(shard_dir)
    _write(
        shard_dir,
        "2026-01-07",
        [_rec("2026-01-07", "subagent:a1"), _rec("2026-01-07", "chat-5-5", surface="bg:summary")],
    )
    cold = year_totals(2026)
    warm = year_totals(2026)
    _restart(monkeypatch)
    restarted = year_totals(2026)

    assert json.dumps(cold) == json.dumps(warm) == json.dumps(restarted)


def test_a_past_day_changed_while_the_gateway_was_down_is_read_again(shard_dir, monkeypatch):
    _three_days(shard_dir)
    year_totals(2026)
    _restart(monkeypatch)

    _append(shard_dir, "2026-03-02", [_rec("2026-03-02", "chat-7-7")])

    assert year_totals(2026)["turns"] == 5


_VERSION = getattr(wrapped_mod, "CACHE_VERSION", 1)


@pytest.mark.parametrize(
    "cache",
    [
        "{not json",
        json.dumps({"version": _VERSION + 1, "year": 2026, "shards": {}}),
        json.dumps({"version": _VERSION, "year": 2025, "shards": {}}),
        json.dumps(
            {
                "version": _VERSION,
                "year": 2026,
                "shards": {
                    "2026-03-01.jsonl": {"size": 1, "mtime_ns": 1, "totals": {"turns": "9"}}
                },
            }
        ),
    ],
    ids=["not-json", "other-version", "other-year", "bad-entry"],
)
def test_an_unusable_cache_file_is_read_as_a_miss(shard_dir, monkeypatch, cache):
    _three_days(shard_dir)
    expected = year_totals(2026)
    _restart(monkeypatch)
    (shard_dir.parent / "wrapped-2026.json").write_text(cache, encoding="utf-8")

    assert year_totals(2026) == expected


def test_a_cached_entry_whose_shard_stamp_differs_is_not_used(shard_dir, monkeypatch):
    _three_days(shard_dir)
    year_totals(2026)
    cache = shard_dir.parent / "wrapped-2026.json"
    raw = json.loads(cache.read_text(encoding="utf-8"))
    for groups in raw["shards"]["2026-03-01.jsonl"]["totals"]["buckets"].values():
        for group in groups:
            group[5] = 999
    cache.write_text(json.dumps(raw), encoding="utf-8")
    # The shard on disk is the same file; only its stamp moves, by two seconds: a volume
    # with coarse stamps stores a smaller step as the stamp it had.
    st = (shard_dir / "2026-03-01.jsonl").stat()
    os.utime(shard_dir / "2026-03-01.jsonl", ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    _restart(monkeypatch)

    assert year_totals(2026)["turns"] == 4


def _utc_rows(shard_dir) -> None:
    # One hour each, at 7 Jan 23:30 UTC and 9 Jan 12:00 UTC: in UTC they fall in
    # weeks 0 and 1, an hour east of UTC both fall in week 1.
    for day, stamp in (
        ("2026-01-07", "2026-01-07T23:30:00+00:00"),
        ("2026-01-09", "2026-01-09T12:00:00+00:00"),
    ):
        _write(shard_dir, day, [_rec(day, "chat-1-1", ts=stamp, duration_ms=3_600_000)])


def _fresh(monkeypatch, shard_dir) -> dict:
    _restart(monkeypatch)
    (shard_dir.parent / "wrapped-2026.json").unlink(missing_ok=True)
    return year_totals(2026)


def test_a_zone_change_in_the_running_gateway_moves_rows_to_their_new_days(
    shard_dir, monkeypatch, local_tz
):
    _utc_rows(shard_dir)
    local_tz("UTC")
    assert year_totals(2026)["weekly_hours"][:2] == [1.0, 1.0]

    local_tz("Europe/Paris")
    moved = year_totals(2026)

    assert moved["weekly_hours"][:2] == [0.0, 2.0]
    assert moved == _fresh(monkeypatch, shard_dir)


def test_a_disk_cache_written_in_another_zone_answers_for_the_new_zone(
    shard_dir, monkeypatch, local_tz
):
    _utc_rows(shard_dir)
    local_tz("UTC")
    year_totals(2026)

    local_tz("Europe/Paris")
    _restart(monkeypatch)
    after = year_totals(2026)

    assert after["weekly_hours"][:2] == [0.0, 2.0]
    assert after == _fresh(monkeypatch, shard_dir)


@pytest.mark.skipif(
    not hasattr(time, "tzset"), reason="shifting the local zone needs POSIX time.tzset"
)
@pytest.mark.parametrize(
    "first, second, stamp, first_day, second_day",
    [
        # UTC+0 in winter and UTC+1 in summer, summer starting on 8 March 2026 at
        # 23:00 in one and at midnight in the other.
        (
            "UTC0DST,M3.2.0/23,M11.1.0/2",
            "UTC0DST,M3.2.0/24,M11.1.0/2",
            "2026-03-08T23:30:00+00:00",
            "2026-03-09",
            "2026-03-08",
        ),
        # Plain UTC against a ten-minute summer at 23:10-23:20 UTC.
        (
            "UTC0",
            "UTC0DST,M3.2.0/23:10,M3.2.0/24:20",
            "2026-03-08T23:15:00+00:00",
            "2026-03-08",
            "2026-03-09",
        ),
    ],
    ids=["switch-hour", "short-summer"],
)
def test_two_tz_rules_that_place_a_row_on_other_days_are_told_apart(
    shard_dir, monkeypatch, first, second, stamp, first_day, second_day
):
    _write(shard_dir, "2026-03-08", [_rec("2026-03-08", "chat-1-1", ts=stamp)])
    mp = pytest.MonkeyPatch()
    try:
        mp.setenv("TZ", first)
        time.tzset()
        assert year_totals(2026)["busiest_day"] == first_day

        mp.setenv("TZ", second)
        time.tzset()
        assert year_totals(2026)["busiest_day"] == second_day
        _restart(monkeypatch)
        assert year_totals(2026)["busiest_day"] == second_day
    finally:
        mp.undo()
        time.tzset()


def test_the_disk_cache_holds_no_local_day(shard_dir):
    _three_days(shard_dir)
    year_totals(2026)

    raw = json.loads((shard_dir.parent / "wrapped-2026.json").read_text(encoding="utf-8"))
    keys = [k for shard in raw["shards"].values() for k in shard["totals"]["buckets"]]

    assert keys and all(k.isdigit() and int(k) % 900 == 0 for k in keys)


def test_models_tied_on_turns_rank_in_the_order_the_rows_first_name_them(shard_dir):
    # Two rows each; the row order, not the bucket order, decides the tie.
    day = "2026-03-01"
    _write(
        shard_dir,
        day,
        [
            _rec(day, "chat-1-1", model="gpt-5", ts="2026-03-01T12:40:00+00:00"),
            _rec(day, "chat-1-1", model="claude-opus-4.5", ts="2026-03-01T12:05:00+00:00"),
            _rec(day, "chat-1-1", model="claude-opus-4.5", ts="2026-03-01T12:41:00+00:00"),
            _rec(day, "chat-1-1", model="gpt-5", ts="2026-03-01T12:06:00+00:00"),
        ],
    )

    assert [m["model"] for m in year_totals(2026)["models"]] == ["gpt-5", "claude-opus-4.5"]


@pytest.mark.parametrize("year", [1, 9999])
def test_a_year_at_the_edge_of_the_calendar_answers_zeros(shard_dir, year):
    assert year_totals(year)["turns"] == 0


def _naive_rows(shard_dir, day: str, stamp: str) -> None:
    """Two sessions on one naive stamp, then a later one-session shard, so the
    naive shard is a past day the disk cache keeps and the busiest day."""
    _write(shard_dir, day, [_rec(day, "chat-1-1", ts=stamp), _rec(day, "chat-3-3", ts=stamp)])
    later = day[:5] + "12-31" if day[5:] < "12-31" else day
    _write(shard_dir, later, [_rec(later, "chat-2-2", ts=later + "T12:00:00+00:00")])


@pytest.mark.skipif(
    not hasattr(time, "tzset"), reason="shifting the local zone needs POSIX time.tzset"
)
@pytest.mark.parametrize("through_disk", [False, True], ids=["warm", "disk"])
def test_a_row_stamped_with_no_zone_gets_its_day_from_the_zone_in_force(
    shard_dir, monkeypatch, through_disk
):
    # 23:45 on 8 March does not exist in a zone whose summer starts at 23:30
    # that day, so the stamp reads as 00:45 on 9 March there.
    _naive_rows(shard_dir, "2026-03-08", "2026-03-08T23:45:00")
    mp = pytest.MonkeyPatch()
    try:
        mp.setenv("TZ", "UTC0")
        time.tzset()
        assert year_totals(2026)["busiest_day"] == "2026-03-08"

        mp.setenv("TZ", "UTC0DST,M3.2.0/23:30,M11.1.0/2")
        time.tzset()
        if through_disk:
            _restart(monkeypatch)
        assert year_totals(2026)["busiest_day"] == "2026-03-09"
    finally:
        mp.undo()
        time.tzset()


@pytest.mark.parametrize("through_disk", [False, True], ids=["warm", "disk"])
def test_a_naive_row_on_a_day_apia_skipped_moves_to_the_next_day(
    shard_dir, monkeypatch, local_tz, through_disk
):
    # Apia went from 29 to 31 December 2011.
    _naive_rows(shard_dir, "2011-12-30", "2011-12-30T12:00:00")
    local_tz("UTC")
    assert year_totals(2011)["busiest_day"] == "2011-12-30"

    local_tz("Pacific/Apia")
    if through_disk:
        _restart(monkeypatch)
    assert year_totals(2011)["busiest_day"] == "2011-12-31"


def test_a_year_before_buckets_is_read_from_its_rows_on_every_ask(shard_dir):
    year = wrapped_mod.BUCKETS_FROM_YEAR - 1
    day = f"{year}-03-01"
    _write(shard_dir, day, [_rec(day, "chat-1-1")])
    assert year_totals(year)["turns"] == 1

    _blank_keeping_stamp(shard_dir, day)

    assert year_totals(year)["turns"] == 0
    assert not (shard_dir.parent / f"wrapped-{year}.json").exists()


@pytest.mark.parametrize(
    "spoil",
    [
        lambda b: {"N2026-99-99T00:00:00": next(iter(b.values()))},
        lambda b: {"L2026-03-01": next(iter(b.values()))},
        lambda b: {str(int(next(iter(b))) + 60): next(iter(b.values()))},
        lambda b: {"9" * 30: next(iter(b.values()))},
        lambda b: {k: [[*g[:6], float("nan"), *g[7:]] for g in v] for k, v in b.items()},
        lambda b: {k: [[*g[:7], float("inf"), g[8]] for g in v] for k, v in b.items()},
        lambda b: {"9" * 5000: next(iter(b.values()))},
    ],
    ids=[
        "bad-wall-date",
        "old-day-key",
        "off-the-quarter",
        "out-of-range",
        "nan",
        "inf",
        "5000-digit-key",
    ],
)
def test_a_cached_bucket_that_is_not_well_formed_is_a_miss(shard_dir, monkeypatch, spoil):
    _three_days(shard_dir)
    expected = year_totals(2026)
    cache = shard_dir.parent / "wrapped-2026.json"
    raw = json.loads(cache.read_text(encoding="utf-8"))
    totals = raw["shards"]["2026-03-01.jsonl"]["totals"]
    totals["buckets"] = spoil(totals["buckets"])
    # json.dumps writes NaN and Infinity unless told not to, as a hand edit could.
    cache.write_text(json.dumps(raw), encoding="utf-8")
    _restart(monkeypatch)

    assert year_totals(2026) == expected


def test_cached_buckets_whose_sum_overflows_answer_from_the_rows(shard_dir, monkeypatch):
    _three_days(shard_dir)
    _write(shard_dir, "2026-03-04", [_rec("2026-03-04", "chat-5-5")])
    expected = year_totals(2026)
    cache = shard_dir.parent / "wrapped-2026.json"
    raw = json.loads(cache.read_text(encoding="utf-8"))
    for name in ("2026-03-01.jsonl", "2026-03-02.jsonl"):
        for groups in raw["shards"][name]["totals"]["buckets"].values():
            for group in groups:
                group[7] = 1e308
    cache.write_text(json.dumps(raw), encoding="utf-8")
    _restart(monkeypatch)

    assert year_totals(2026) == expected


# --- Names and channels come from the rules in force, not from the cache -------


def _alias_days(shard_dir) -> None:
    # Past days and today all name the same model under an old id.
    for day in ("2026-03-01", "2026-03-02", "2026-03-03"):
        _write(shard_dir, day, [_rec(day, "chat-1-1", model="old-model-id")])


@pytest.mark.parametrize("through_disk", [False, True], ids=["warm", "disk"])
def test_a_model_alias_added_in_a_release_folds_past_days_into_one_model(
    shard_dir, monkeypatch, through_disk
):
    _alias_days(shard_dir)
    assert [m["model"] for m in year_totals(2026)["models"]] == ["old-model-id"]

    real = model_registry.canonicalize_for_provider

    def renamed(model, provider):
        return "new-model-id" if model == "old-model-id" else real(model, provider)

    monkeypatch.setattr(model_registry, "canonicalize_for_provider", renamed)
    if through_disk:
        _restart(monkeypatch)
    _append(shard_dir, "2026-03-03", [_rec("2026-03-03", "chat-2-2", model="old-model-id")])
    out = year_totals(2026)

    assert out["models"] == [{"model": "new-model-id", "turns": 4, "share": 1.0}]
    # The same answer one pass over the rows gives, as main computes it.
    assert out == wrapped_mod._rows_totals(2026)


@pytest.mark.parametrize("through_disk", [False, True], ids=["warm", "disk"])
def test_a_channel_rule_changed_in_a_release_applies_to_past_days(
    shard_dir, monkeypatch, through_disk
):
    for day in ("2026-03-01", "2026-03-02", "2026-03-03"):
        _write(shard_dir, day, [_rec(day, "chat-1-1"), _rec(day, "chat-2-2")])
    before = year_totals(2026)
    assert before["turns"] == 6
    assert before["on_their_own"] == 0

    real = usage_mod.usage_channel_of

    def reclassified(slot, agent=""):
        if slot == "chat-1-1":
            return "cron"
        if slot == "chat-2-2":
            return "background"
        return real(slot, agent)

    monkeypatch.setattr(usage_mod, "usage_channel_of", reclassified)
    if through_disk:
        _restart(monkeypatch)
    out = year_totals(2026)

    # chat-1-1 now runs on its own; chat-2-2 is now housekeeping and counts nowhere.
    assert out["turns"] == 3
    assert out["on_their_own"] == 3
    assert out == wrapped_mod._rows_totals(2026)


def _many_slots(shard_dir) -> None:
    # Enough distinct slots for the answers file to be written.
    day = "2026-03-01"
    _write(shard_dir, day, [_rec(day, f"chat-{i}-{i}") for i in range(300)])
    _write(shard_dir, "2026-03-02", [_rec("2026-03-02", "chat-1-1")])


def _mark_chat_0_as_cron(shard_dir) -> None:
    path = shard_dir.parent / "wrapped-classes.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["channel"] = [[s, a, "cron" if s == "chat-0-0" else v] for s, a, v in raw["channel"]]
    path.write_text(json.dumps(raw), encoding="utf-8")


def test_a_restart_reads_the_slot_answers_this_release_wrote(shard_dir, monkeypatch):
    _many_slots(shard_dir)
    assert year_totals(2026)["on_their_own"] == 0
    assert (shard_dir.parent / "wrapped-classes.json").is_file()
    _mark_chat_0_as_cron(shard_dir)

    _restart(monkeypatch)

    # The stored answer is used, so chat-0-0 was not classified again.
    assert year_totals(2026)["on_their_own"] == 1


def test_slot_answers_another_release_wrote_are_classified_again(shard_dir, monkeypatch):
    _many_slots(shard_dir)
    year_totals(2026)
    _mark_chat_0_as_cron(shard_dir)

    _restart(monkeypatch)
    monkeypatch.setattr(wrapped_mod, "_release", lambda: "a-later-release")

    out = year_totals(2026)
    assert out["on_their_own"] == 0
    assert out == wrapped_mod._rows_totals(2026)
