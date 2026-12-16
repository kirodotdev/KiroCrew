"""Tests for kiro_crew.dashboard.handlers.usage_wrapped (the Wrapped year totals)."""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.dashboard.handlers.usage as usage_mod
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
