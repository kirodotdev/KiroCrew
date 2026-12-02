"""The Goals tab's Usage section: ``GET /api/members/{slug}/usage``.

What these tests pin:

* the period sums count the Bot's thread rows inside the period and at or after
  its thread binding's ``created_ts``, and nothing else;
* a worker session bound on the slot's ``workstreams`` fold is counted by its key,
  whichever layer prefix the bind carried, and its key never reaches the answer;
* a figure nothing measured is ``None`` ("Not reported"), never ``0``, decided
  as the Daily History cell is;
* a fold that dropped units, boards or tasks says ``partial`` ("At least"), a
  fold that is not warm reads ``pending`` and asks one prime;
* the route keeps the goals GET's gate: another Bot's binding, an app caller and
  an unknown period all get no figures.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from guide_route_helpers import FakeState, run_guide_app
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
)

from kiro_crew import members as members_mod
from kiro_crew.acp.types import TurnUsage
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, _invalidate_config_cache
from kiro_crew.crew_log import projection, slot_prime
from kiro_crew.crew_log.entry_types import WORK_ENTRY_TYPE
from kiro_crew.crew_log.projection_kernel import Checkpoint
from kiro_crew.crew_log.schema import Entry
from kiro_crew.dashboard.handlers import member_usage
from kiro_crew.dashboard.handlers import usage as usage_rows

ROUTE = ("GET", "/api/members/{slug}/usage", member_usage.api_member_usage)
#: As ``session_create`` answers it (``target`` is the bare slot key) and a
#: conductor may hand it to ``bind`` with the dashboard layer prefix.
WORKER = "chat-7-worker"
OTHER = "chat-8-unbound"
DAY = 86400.0

_seq = iter(range(1, 10_000))


@pytest.fixture(autouse=True)
def _now(_floor_monkeypatch):
    """One clock: the module's own ``time.time`` frozen at the test's start."""
    now = time.time()
    _floor_monkeypatch.setattr(member_usage, "time", SimpleNamespace(time=lambda: now))
    return now


def _midday_today(now: float) -> float:
    """A stamp after local midnight and before *now*, whatever the hour."""
    midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.timestamp() + (now - midnight.timestamp()) / 2


def _row(slot: str, at: float, **usage: Any) -> None:
    """One per-turn row through the product's writer, stamped *at*.

    Keyed by the bare slot key, as ``turn_stats`` writes a dashboard turn
    (``persist_token_record_async(slot.key, ...)``), a worker session's included.
    """
    when = datetime.fromtimestamp(at).astimezone()
    record = usage_rows._build_token_record(slot, "auto", TurnUsage(**usage), "acp", when)
    usage_rows._write_token_record(record, when)


def _bind(member: str, created: float) -> tuple[str, str]:
    """Bind *member*'s thread as opening its chat does, created at *created*."""
    slug = _slug(member)
    slot = members_mod.DM_SLOT_KEY_PREFIX + slug
    members_mod.write_dm_binding(slug, member=member, slot_key=slot)
    path = members_mod.dm_binding_path(slug)
    binding = json.loads(path.read_text())
    binding["created_ts"] = datetime.fromtimestamp(created, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    path.write_text(json.dumps(binding))
    return slug, slot


def _entry(etype: str, data: dict[str, Any]) -> Entry:
    return Entry(type=etype, seq=next(_seq), time=1_767_441_600_000, src="test", data=data)


def _state(slot: str, *workers: str) -> Checkpoint:
    """The slot's ``workstreams`` fold state with one task bound to each of *workers*."""
    entries = [
        _entry("session/opened", {"slot": slot}),
        _entry(WORK_ENTRY_TYPE, {"action": "goal", "slot": slot, "goal": "ship", "round": 1}),
    ]
    for n, worker in enumerate(workers):
        item = f"it_{n}"
        entries += [
            _entry(WORK_ENTRY_TYPE, {"action": "create", "slot": slot, "item_id": item}),
            _entry(
                WORK_ENTRY_TYPE,
                {"action": "bind", "slot": slot, "item_id": item, "worker_session_key": worker},
            ),
        ]
    start = projection.initial("workstreams")
    bind = projection._FOLDS["workstreams"].bind_slot
    assert bind is not None
    bind(start.state, slot)
    return projection.advance(start, entries)


def _serve_fold(monkeypatch, checkpoint: Checkpoint) -> list[tuple[str, str, bool]]:
    asked: list[tuple[str, str, bool]] = []

    def read(slot: str, name: str, *, cold: bool = True, **_kw: Any):
        asked.append((slot, name, cold))
        return checkpoint, 1

    monkeypatch.setattr(projection, "read_slot_state", read)
    return asked


def _get(slug: str, days: Any = None, *, member: str = ORDINARY, auth: str = "owner"):
    query = f"?member={member}" + ("" if days is None else f"&days={days}")

    async def go(c):
        r = await c.get(f"/api/members/{slug}/usage{query}", headers={"X-Test-Auth": auth})
        return r.status, await r.text()

    status, text = run_guide_app(go, FakeState(), extra_routes=[ROUTE])
    return status, text, json.loads(text)


def test_thread_rows_count_inside_the_period_and_after_the_binding(_floor_monkeypatch, _now):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 12 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot))
    _row(slot, _midday_today(_now), credits=1.25)
    _row(slot, _now - 10 * DAY, credits=2.0)
    # Inside 30 days, but before the binding: a thread the store change replaced.
    _row(slot, _now - 14 * DAY, credits=8.0)
    # Another Bot's thread in the same shards.
    _row(members_mod.DM_SLOT_KEY_PREFIX + "someone-else", _now - DAY, credits=50.0)
    credits = {days: _get(slug, days)[2]["usage"]["credits"] for days in (1, 7, 30)}
    assert credits == {1: 1.25, 7: 1.25, 30: 3.25}
    status, _text, body = _get(slug)
    assert status == 200 and body["days"] == 7 and body["usage"]["credits"] == 1.25


def test_today_starts_at_local_midnight_on_a_dst_change_day(local_tz):
    local_tz("America/New_York")
    # Noon EDT on the spring-forward day; that day's midnight was still EST.
    now = datetime(2026, 3, 8, 16, tzinfo=timezone.utc).timestamp()
    midnight = datetime(2026, 3, 8, 5, tzinfo=timezone.utc).timestamp()
    assert member_usage._period_start(1, now) == midnight


def test_a_worker_bound_on_the_fold_is_counted_by_its_key(_floor_monkeypatch, _now):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    asked = _serve_fold(_floor_monkeypatch, _state(slot, "dashboard:" + WORKER))
    _row(slot, _now - DAY, credits=1.0)
    _row(WORKER, _now - DAY, credits=3.5)
    _row(OTHER, _now - DAY, credits=40.0)
    status, text, body = _get(slug)
    assert status == 200, text
    assert body["usage"] == {
        "status": "reported",
        "partial": False,
        "credits": 4.5,
        "cost": None,
        "model_calls": None,
        "input_tokens": None,
        "output_tokens": None,
    }
    # The request path never folds cold, and reads the Bot's own thread fold.
    assert asked == [(slot, "workstreams", False)]
    assert WORKER not in text and OTHER not in text


def test_a_credit_billed_period_reports_no_tokens_cost_or_model_calls(_floor_monkeypatch, _now):
    """kiro-cli writes tokens, cost and turns as a hard zero: nothing measured them."""
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot))
    _row(slot, _now - DAY, credits=0.75)
    usage = _get(slug)[2]["usage"]
    assert usage["credits"] == 0.75
    assert [usage[k] for k in ("cost", "model_calls", "input_tokens", "output_tokens")] == [
        None
    ] * 4


def test_a_dollar_billed_period_reports_cost_and_no_credits(_floor_monkeypatch, _now):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot))
    _row(slot, _now - DAY, cost_usd=0.42, input_tokens=1200, output_tokens=300, num_turns=3)
    usage = _get(slug)[2]["usage"]
    assert usage == {
        "status": "reported",
        "partial": False,
        "credits": None,
        "cost": 0.42,
        "model_calls": 3,
        "input_tokens": 1200,
        "output_tokens": 300,
    }


def test_a_period_with_no_rows_reads_zero_credits_as_the_daily_history_does(
    _floor_monkeypatch, _now
):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot))
    usage = _get(slug)[2]["usage"]
    assert usage["credits"] == 0.0 and usage["cost"] is None and usage["model_calls"] is None


@pytest.mark.parametrize("short", ["omitted", "units_omitted", "tasks_omitted"])
def test_a_fold_that_dropped_rows_reads_at_least(_floor_monkeypatch, _now, short: str):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    checkpoint = _state(slot, WORKER)
    state = checkpoint.state
    if short == "tasks_omitted":
        next(iter(state["boards"].values()))["tasks_omitted"] = 2
    else:
        state[short] = 1
    _serve_fold(_floor_monkeypatch, checkpoint)
    assert _get(slug)[2]["usage"]["partial"] is True


def test_a_fold_that_is_not_warm_reads_still_counting_and_asks_one_prime(_floor_monkeypatch, _now):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    primed: list[tuple[str, str, bool]] = []

    def read(slot: str, name: str, **_kw: Any):
        raise projection.SlotFoldNotReady(slot, name)

    def schedule(slot: str, name: str, *, for_reader: bool = False) -> bool:
        primed.append((slot, name, for_reader))
        return True

    _floor_monkeypatch.setattr(projection, "read_slot_state", read)
    _floor_monkeypatch.setattr(slot_prime, "schedule", schedule)
    _row(slot, _now - DAY, credits=1.0)
    status, _text, body = _get(slug)
    assert status == 200
    assert body["usage"] == {"status": "pending"}
    assert primed == [(slot, "workstreams", True)]


def test_an_unreadable_fold_gives_no_figures(_floor_monkeypatch, _now):
    _seed()
    slug, _slot = _bind(ORDINARY, _now - 3 * DAY)

    def read(*_a: Any, **_kw: Any):
        raise OSError("disk")

    _floor_monkeypatch.setattr(projection, "read_slot_state", read)
    status, _text, body = _get(slug)
    assert status == 200 and body["usage"] is None


def test_a_binding_naming_another_bot_gives_no_figures(_floor_monkeypatch, _now):
    """``scout`` and ``Scout!`` share a slug and so a thread slot; the thread is ``scout``'s."""
    _seed()
    cfg = KiroCrewConfig.load()
    cfg.agents["Scout!"] = KiroCrewAgentConfig(kiro_agent=cfg.default_agent)
    cfg.save()
    _invalidate_config_cache()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    asked = _serve_fold(_floor_monkeypatch, _state(slot))
    _row(slot, _now - DAY, credits=1.0)
    status, _text, body = _get(slug, member="Scout!")
    assert status == 200 and body["usage"] is None
    assert asked == []


def test_an_app_caller_is_refused(_floor_monkeypatch, _now):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    asked = _serve_fold(_floor_monkeypatch, _state(slot))
    status, _text, body = _get(slug, auth="app")
    assert status == 404 and "usage" not in body
    assert asked == []


@pytest.mark.parametrize("days", ["2", "0", "abc", "7.0", ""])
def test_a_period_other_than_today_7_or_30_days_is_refused(_floor_monkeypatch, _now, days: str):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    asked = _serve_fold(_floor_monkeypatch, _state(slot))
    status, _text, body = _get(slug, days)
    assert status == 400 and body["code"] == "invalid_days"
    assert asked == []
