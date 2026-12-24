"""One chat's spend since its first turn: ``telemetry_chat_spend.chat_spend`` and its route.

Drives the real reader over synthetic shard rows in a temp shard directory, the
fixture ``test_usage_turns`` uses.
"""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import telemetry_chat_spend as spend_mod
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.dashboard.handlers.telemetry_chat_spend import api_usage_chat_spend, chat_spend

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
#: A chat opened 120 days before NOW, past the Spend tab's 90-day ceiling.
OPENED = NOW - timedelta(days=120)
SLOT = f"chat-7-{int(OPENED.timestamp())}"


@pytest.fixture(autouse=True)
def _isolated_shards(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", tmp_path)
    # Subagent parts come from the crew log, which these tests do not write.
    _floor_monkeypatch.setattr(spend_mod, "subagent_credit_parts", lambda slots: ({}, False))
    return tmp_path


def _row(ts, slot=SLOT, **extra):
    row = {
        "_type": "tokens",
        "ts": ts.isoformat(),
        "slot": slot,
        "model": "model-a",
        "agent": "kirocrew",
        "input": 100,
        "output": 20,
        "cache_create": 5,
        "cache_read": 1000,
        "credits": 1.0,
        "context_used": 50_000,
        "context_window": 200_000,
    }
    row.update(extra)
    return row


def _write(shard_dir, rows):
    for r in rows:
        day = datetime.fromisoformat(r["ts"]).astimezone().strftime("%Y-%m-%d")
        with (shard_dir / f"{day}.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(r) + "\n")


def _now(monkeypatch):
    # The shard lister reads the wall clock; pin it with the reader's own clock.
    import kiro_crew.dashboard.handlers.usage_store as store

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz is None else NOW.astimezone(tz)

    monkeypatch.setattr(store, "datetime", _Frozen)
    return NOW.timestamp()


def test_every_turn_since_the_chat_opened_counts(_isolated_shards, monkeypatch):
    now = _now(monkeypatch)
    _write(
        _isolated_shards,
        [
            _row(OPENED + timedelta(hours=1), credits=2.0),
            _row(NOW - timedelta(days=100), credits=3.0, model="model-b", agent="other"),
            _row(NOW - timedelta(hours=1), credits=0.5),
            _row(NOW - timedelta(hours=1), slot="chat-8-1", credits=99.0),
        ],
    )
    out = chat_spend(SLOT, now=now)
    assert out["unit"] == "credits"
    assert out["credits"] == 5.5, "a turn older than the Spend tab's 90 days still counts"
    assert out["turns"] == 3
    assert [(m["name"], m["credits"]) for m in out["by_model"]] == [
        ("model-b", 3.0),
        ("model-a", 2.5),
    ]
    assert {a["name"]: a["turns"] for a in out["by_agent"]} == {"other": 1, "kirocrew": 2}
    assert [p["name"] for p in out["by_purpose"]] == ["turn"]
    assert out["tokens"] == {"input": 300, "output": 60, "cache_create": 15, "cache_read": 3000}
    assert out["tokens_reported"] == 3
    assert out["usd"] is None


def test_a_helper_call_is_its_own_purpose(_isolated_shards, monkeypatch):
    now = _now(monkeypatch)
    t0 = NOW - timedelta(hours=5)
    _write(
        _isolated_shards,
        [
            _row(t0),
            # A title helper on the chat's key.
            _row(t0 + timedelta(minutes=1), surface="bg:chat_title"),
            _row(t0 + timedelta(minutes=2)),
        ],
    )
    out = chat_spend(SLOT, now=now)
    assert {p["name"]: p["turns"] for p in out["by_purpose"]} == {"turn": 2, "helper_title": 1}
    assert "compactions" not in out


def test_a_linked_cron_tab_reads_the_jobs_rows_and_its_runs(_isolated_shards, monkeypatch):
    now = _now(monkeypatch)
    t = NOW - timedelta(hours=1)
    _write(
        _isolated_shards,
        [
            _row(t, slot="cron:nightly", credits=1.0),
            _row(t, slot="cron:nightly:run-7", credits=2.0),
            _row(t, slot="cron:nightly-other", credits=50.0),
            _row(t, slot="cron-nightly", credits=0.5),
        ],
    )
    out = chat_spend("cron-nightly", linked="cron:nightly", now=now)
    assert out["credits"] == 3.5 and out["turns"] == 3
    assert {p["name"] for p in out["by_purpose"]} == {"automation", "turn"}


def test_a_dollar_billed_chat_reads_in_dollars(_isolated_shards, monkeypatch):
    now = _now(monkeypatch)
    _write(
        _isolated_shards,
        [
            _row(NOW - timedelta(hours=2), credits=0, cost=0.01234),
            _row(NOW - timedelta(hours=1), credits=0, cost=0.02),
        ],
    )
    out = chat_spend(SLOT, now=now)
    assert out["unit"] == "usd"
    assert out["credits"] == 0.0323
    assert out["turns"] == 2
    assert out["credits_subagents"] is None


def test_a_tab_linked_to_a_dashboard_chat_reads_the_chats_bare_key_rows(
    _isolated_shards, monkeypatch
):
    now = _now(monkeypatch)
    t = NOW - timedelta(hours=1)
    _write(
        _isolated_shards,
        [
            _row(t, slot="chat-5-1798000000", credits=3.0),
            _row(t, slot="workflow-run-9", credits=1.0),
            _row(t, slot="chat-6-1798000000", credits=40.0),
        ],
    )
    out = chat_spend("workflow-run-9", linked="dashboard:chat-5-1798000000", now=now)
    assert out["credits"] == 4.0 and out["turns"] == 2


def test_a_bad_dollar_amount_beside_valid_credits_keeps_the_turn(_isolated_shards, monkeypatch):
    now = _now(monkeypatch)
    _write(_isolated_shards, [_row(NOW - timedelta(hours=2), credits=2.0, cost=0.5)])
    day = NOW.astimezone().strftime("%Y-%m-%d")
    with (_isolated_shards / f"{day}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps(_row(NOW - timedelta(hours=1), credits=1.0)).replace(
                '"credits": 1.0', '"credits": 1.0, "cost": 1e999'
            )
            + "\n"
        )
    out = chat_spend(SLOT, now=now)
    assert out["credits"] == 3.0 and out["turns"] == 2
    assert out["usd"] == {"credits": 0.5}


def test_a_linked_tab_sums_the_sub_agent_parts_of_every_key_its_rows_carry(
    _isolated_shards, monkeypatch, _floor_monkeypatch
):
    now = _now(monkeypatch)
    t = NOW - timedelta(hours=1)
    _write(
        _isolated_shards,
        [_row(t, slot="chat-5-1798000000", credits=3.0), _row(t, slot="workflow-run-9")],
    )
    asked: list[list[str]] = []

    def parts(slots):
        asked.append(list(slots))
        return {s: (2.5 if s == "chat-5-1798000000" else None) for s in slots}, False

    _floor_monkeypatch.setattr(spend_mod, "subagent_credit_parts", parts)
    out = chat_spend("workflow-run-9", linked="dashboard:chat-5-1798000000", now=now)
    assert asked == [["workflow-run-9", "chat-5-1798000000"]]
    assert out["credits_subagents"] == 2.5


def test_a_bad_credit_amount_beside_a_valid_dollar_charge_keeps_the_turn(
    _isolated_shards, monkeypatch
):
    now = _now(monkeypatch)
    _write(_isolated_shards, [_row(NOW - timedelta(hours=2), credits=2.0)])
    day = NOW.astimezone().strftime("%Y-%m-%d")
    with (_isolated_shards / f"{day}.jsonl").open("a", encoding="utf-8") as fh:
        line = json.dumps(_row(NOW - timedelta(hours=1), credits=7.0, cost=0.5))
        fh.write(line.replace('"credits": 7.0', '"credits": 1e999') + "\n")
    out = chat_spend(SLOT, now=now)
    assert out["turns"] == 2
    assert out["credits"] == 2.0
    assert out["usd"] == {"credits": 0.5}
    assert out["tokens"]["input"] == 200


def test_a_chat_billed_in_both_units_counts_each_turn_once_with_both_amounts(
    _isolated_shards, monkeypatch
):
    now = _now(monkeypatch)
    _write(
        _isolated_shards,
        [
            _row(NOW - timedelta(hours=2), credits=2.0, model="model-a"),
            _row(NOW - timedelta(hours=1), credits=0, cost=0.5, model="model-b"),
        ],
    )
    out = chat_spend(SLOT, now=now)
    assert out["unit"] == "credits"
    assert out["credits"] == 2.0
    assert out["turns"] == 2, "a dollar turn is a turn of the chat"
    assert out["usd"] == {"credits": 0.5}
    assert {(m["name"], m["credits"], m["usd"], m["turns"]) for m in out["by_model"]} == {
        ("model-a", 2.0, 0.0, 1),
        ("model-b", 0.0, 0.5, 1),
    }


def test_a_first_sub_agent_read_in_flight_is_pending_not_unreported(
    _isolated_shards, monkeypatch, _floor_monkeypatch
):
    now = _now(monkeypatch)
    _write(_isolated_shards, [_row(NOW - timedelta(hours=1))])
    _floor_monkeypatch.setattr(spend_mod, "subagent_credit_parts", lambda slots: ({}, True))
    out = chat_spend(SLOT, now=now)
    assert out["credits_subagents"] is None
    assert out["subagents_pending"] is True


def test_a_chat_with_no_rows_is_empty_not_an_error(_isolated_shards, monkeypatch):
    out = chat_spend(SLOT, now=_now(monkeypatch))
    assert out["turns"] == 0 and out["credits"] == 0.0
    assert out["tokens_reported"] == 0 and out["by_model"] == []


def test_non_finite_and_torn_rows_are_skipped(_isolated_shards, monkeypatch):
    now = _now(monkeypatch)
    _write(_isolated_shards, [_row(NOW - timedelta(hours=1), credits=2.0)])
    day = NOW.astimezone().strftime("%Y-%m-%d")
    with (_isolated_shards / f"{day}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_row(NOW, credits=float("inf"))).replace("Infinity", "1e999") + "\n")
        fh.write('{"_type": "tokens", "slot": "' + SLOT + '", "trunc')
    out = chat_spend(SLOT, now=now)
    assert out["credits"] == 2.0 and out["turns"] == 1


def _app(request_app=""):
    app = web.Application()

    @web.middleware
    async def stamp(request, handler):
        request["app"] = request_app
        return await handler(request)

    app.middlewares.append(stamp)
    app.router.add_get("/api/usage/chat-spend", api_usage_chat_spend)
    live = {"cron-nightly": SimpleNamespace(linked_session_key="cron:nightly")}
    app["state"] = SimpleNamespace(get_slot=live.get)
    return app


@pytest.mark.asyncio
async def test_the_route_answers_the_dashboard(_isolated_shards, monkeypatch):
    now = _now(monkeypatch)
    monkeypatch.setattr(spend_mod, "time", SimpleNamespace(time=lambda: now))
    slot = SLOT
    _write(_isolated_shards, [_row(NOW - timedelta(hours=1), credits=1.5)])
    async with TestClient(TestServer(_app())) as client:
        resp = await client.get("/api/usage/chat-spend", params={"slot": slot})
        assert resp.status == 200
        body = await resp.json()
        assert body["slot"] == slot and body["credits"] == 1.5
        resp = await client.get("/api/usage/chat-spend")
        assert resp.status == 400
        assert (await resp.json())["code"] == "slot_required"
        resp = await client.get("/api/usage/chat-spend", params={"slot": "x" * 300})
        assert resp.status == 400


@pytest.mark.asyncio
async def test_the_route_reads_a_live_tabs_linked_session(_isolated_shards, monkeypatch):
    now = _now(monkeypatch)
    monkeypatch.setattr(spend_mod, "time", SimpleNamespace(time=lambda: now))
    _write(_isolated_shards, [_row(NOW - timedelta(hours=1), slot="cron:nightly", credits=4.0)])
    async with TestClient(TestServer(_app())) as client:
        resp = await client.get("/api/usage/chat-spend", params={"slot": "cron-nightly"})
        assert resp.status == 200
        assert (await resp.json())["credits"] == 4.0


@pytest.mark.asyncio
async def test_an_app_caller_is_refused_and_audited(_isolated_shards, monkeypatch):
    import kiro_crew.sel as sel_mod

    calls: list[dict] = []

    class _Sel:
        def log_api_access(self, **kw):
            calls.append(kw)

    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel())
    async with TestClient(TestServer(_app("acme-app"))) as client:
        resp = await client.get("/api/usage/chat-spend", params={"slot": SLOT})
        assert resp.status == 404
    assert calls and calls[0]["outcome"] == "denied" and calls[0]["caller"] == "acme-app"
