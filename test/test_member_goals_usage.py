"""The Bot's Usage card: ``GET /api/members/{slug}/usage``.

What these tests pin:

* the period sums count the Bot's thread rows inside the period and at or after
  its thread binding's ``created_ts``, and nothing else;
* a worker session bound on the slot's ``workstreams`` fold is counted by its key,
  whichever layer prefix the bind carried, and its key never reaches the answer;
* a figure nothing measured is ``None`` ("Not reported"), never ``0``, decided
  as the Daily History cell is;
* a fold that dropped units, boards or tasks says ``partial`` ("At least"), a
  fold that is not warm reads ``pending`` and asks one prime;
* the runs of a scheduled job whose stored ``member_id`` is the Bot's count under
  every key a run is filed by, and a reply typed in a tab linked to one counts by
  its ``transcript``; a job store present but unusable says ``partial``, and no
  job id reaches the answer;
* ``last_used`` is the newest counted row's time, chosen by the parsed epoch and
  sent as UTC, ``None`` when the period counts no row;
* ``models`` sums the same counted rows per canonical model id (a blank model is
  one ``""`` entry), each pair decided as the totals are, credit models first by
  credits, then dollar-only ones by cost, then by id;
* the route keeps the goals GET's gate: another Bot's binding, an app caller and
  an unknown period all get no figures;
* a sub-agent row whose ``root_session_key`` is the Bot's thread or a worker session
  counts in ``subagent_credits`` and in no other figure, a nested run's included,
  and a repeat open counts it the same from the kept rows; an unstamped row and
  another Bot's sub-agent row count nowhere.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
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
from member_memory_helpers import declare_v2_store

from kiro_crew import cron as cron_mod
from kiro_crew import members as members_mod
from kiro_crew import model_registry
from kiro_crew.acp.types import TurnUsage
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, _invalidate_config_cache
from kiro_crew.crew_log import projection, slot_prime
from kiro_crew.crew_log.entry_types import WORK_ENTRY_TYPE
from kiro_crew.crew_log.projection_kernel import Checkpoint
from kiro_crew.crew_log.schema import Entry
from kiro_crew.cron_service.store import _CRONS_FILE, _is_loadable_record
from kiro_crew.dashboard.handlers import member_usage
from kiro_crew.dashboard.handlers import usage as usage_rows
from kiro_crew.dashboard.handlers.members_thread import _member_thread_slot

ROUTE = ("GET", "/api/members/{slug}/usage", member_usage.api_member_usage)
#: As ``session_create`` answers it (``target`` is the bare slot key) and a
#: conductor may hand it to ``bind`` with the dashboard layer prefix.
WORKER = "chat-7-worker"
OTHER = "chat-8-unbound"
DAY = 86400.0
#: The Bot's roster ``member_id``, which a job made as the Bot stores.
MEMBER_ID = "m-scout"
JOB = "a1b2c3d4"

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


def _row(
    slot: str,
    at: float,
    tz: timezone | None = None,
    *,
    model: str = "auto",
    provider: str = "acp",
    **usage: Any,
) -> None:
    """One per-turn row through the product's writer, stamped *at* (in *tz*, else local).

    Keyed by the bare slot key, as ``turn_stats`` writes a dashboard turn
    (``persist_token_record_async(slot.key, ...)``), a worker session's included.
    """
    when = datetime.fromtimestamp(at, tz) if tz else datetime.fromtimestamp(at).astimezone()
    record = usage_rows._build_token_record(slot, model, TurnUsage(**usage), provider, when)
    usage_rows._write_token_record(record, when)


def _utc(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def _bind(member: str, created: float) -> tuple[str, str]:
    """Bind *member*'s thread as opening its chat does, created at *created*."""
    slug = _slug(member)
    slot, store = _member_thread_slot(KiroCrewConfig.load(), member, slug)
    members_mod.write_dm_binding(slug, member=member, slot_key=slot, memory_store=store)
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
        "subagent_credits": None,
        "last_used": _utc(_now - DAY),
        "models": [{"model": "auto", "credits": 4.5, "cost": None}],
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
        "subagent_credits": None,
        "last_used": _utc(_now - DAY),
        "models": [{"model": "auto", "credits": None, "cost": 0.42}],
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


def _seed_member_id() -> None:
    """The Bot with its own member store, so its roster entry carries ``member_id``."""
    _seed()
    store = "member-" + MEMBER_ID
    declare_v2_store(cron_mod.config_dir(), store, MEMBER_ID)
    path = cron_mod.config_dir() / "config.json"
    raw = json.loads(path.read_text())
    raw.setdefault("memory_stores", {})[store] = {
        "memory_version": 2,
        "owner_member": MEMBER_ID,
        "owner_member_id": MEMBER_ID,
    }
    raw["agents"][ORDINARY].update(memory_store=store, member_id=MEMBER_ID)
    path.write_text(json.dumps(raw))
    _invalidate_config_cache()


def _job(job_id: Any, **fields: Any) -> dict[str, Any]:
    """One stored job record, paused, as the scheduler loads it."""
    return {
        "id": job_id,
        "name": f"job {job_id}",
        "message": "check the queue",
        "schedule": {"kind": "every", "every_ms": 3_600_000},
        "enabled": False,
        **fields,
    }


def _store(*records: dict[str, Any]) -> None:
    path = cron_mod.config_dir() / _CRONS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"jobs": list(records)}))


def _job_usage(_floor_monkeypatch, _now, *records: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Bind the Bot with its member id, store *records* and seed one 1-credit thread row."""
    _seed_member_id()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot, WORKER))
    _store(*records)
    _row(slot, _now - DAY, credits=1.0)
    return slug, slot


@pytest.mark.parametrize(
    "key",
    [f"cron:{JOB}", f"cron:{JOB}:9f8e7d6c"],
    ids=["persistent", "stateless-run"],
)
def test_a_scheduled_job_run_of_the_bot_is_counted_under_its_run_key(
    _floor_monkeypatch, _now, key: str
):
    assert _is_loadable_record(_job(JOB, member_id=MEMBER_ID))
    slug, _slot = _job_usage(_floor_monkeypatch, _now, _job(JOB, member_id=MEMBER_ID))
    _row(key, _now - DAY, credits=2.5)
    status, text, body = _get(slug)
    assert status == 200, text
    assert body["usage"]["credits"] == 3.5 and body["usage"]["partial"] is False
    assert JOB not in text and f"job {JOB}" not in text


def test_every_step_of_a_bot_job_sequence_is_counted(_floor_monkeypatch, _now):
    record = _job(JOB, member_id=MEMBER_ID, agent_sequence=["planner", "writer"])
    slug, _slot = _job_usage(_floor_monkeypatch, _now, record)
    _row(f"cron:{JOB}:planner", _now - DAY, credits=2.0)
    _row(f"cron:{JOB}:writer", _now - DAY, credits=4.0)
    assert _get(slug)[2]["usage"]["credits"] == 7.0


def test_a_reply_in_a_tab_linked_to_the_job_counts_by_its_transcript(_floor_monkeypatch, _now):
    slug, _slot = _job_usage(_floor_monkeypatch, _now, _job(JOB, member_id=MEMBER_ID))
    when = datetime.fromtimestamp(_now - DAY).astimezone()
    for tab, transcript in (("chat-31", f"cron:{JOB}"), ("chat-32", f"cron:{JOB}:9f8e7d6c")):
        record = usage_rows._build_token_record(
            tab, "auto", TurnUsage(credits=0.5), "acp", when, transcript=transcript
        )
        usage_rows._write_token_record(record, when)
    assert _get(slug)[2]["usage"]["credits"] == 2.0


def test_a_tab_named_like_the_job_without_a_link_is_not_counted(_floor_monkeypatch, _now):
    slug, _slot = _job_usage(_floor_monkeypatch, _now, _job(JOB, member_id=MEMBER_ID))
    _row(f"cron-{JOB}-notes", _now - DAY, credits=6.0)
    _row(f"cron_{JOB}_notes", _now - DAY, credits=6.0)
    _row(f"cron:{JOB}0", _now - DAY, credits=6.0)
    assert _get(slug)[2]["usage"]["credits"] == 1.0


def test_a_row_of_a_worker_and_of_a_job_counts_once(_floor_monkeypatch, _now):
    """A fold worker key comes from the caller, so it can be a job's run key."""
    _seed_member_id()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot, f"cron:{JOB}"))
    _store(_job(JOB, member_id=MEMBER_ID))
    _row(f"cron:{JOB}", _now - DAY, credits=2.5)
    assert _get(slug)[2]["usage"]["credits"] == 2.5


@pytest.mark.parametrize(
    "fields",
    [{"member_id": "m-other"}, {}, {"member_id": ""}, {"owner_member_id": MEMBER_ID}],
    ids=["another-bot", "no-member", "empty-member", "made-by-the-bot-only"],
)
def test_a_job_not_bound_to_the_bot_is_not_counted(_floor_monkeypatch, _now, fields):
    slug, _slot = _job_usage(_floor_monkeypatch, _now, _job(JOB, **fields))
    _row(f"cron:{JOB}", _now - DAY, credits=9.0)
    assert _get(slug)[2]["usage"]["credits"] == 1.0


def test_a_bot_with_no_member_id_counts_no_job_rows(_floor_monkeypatch, _now):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot))
    _store(_job(JOB, member_id=""))
    _row(slot, _now - DAY, credits=1.0)
    _row(f"cron:{JOB}", _now - DAY, credits=9.0)
    usage = _get(slug)[2]["usage"]
    assert usage["credits"] == 1.0 and usage["partial"] is False


@pytest.mark.parametrize("bad_id", [None, 7, "", ["x"]])
def test_a_job_record_with_no_string_id_is_skipped(_floor_monkeypatch, _now, bad_id):
    slug, _slot = _job_usage(
        _floor_monkeypatch,
        _now,
        _job(JOB, member_id=MEMBER_ID),
        _job(bad_id, member_id=MEMBER_ID),
    )
    _row(f"cron:{JOB}", _now - DAY, credits=2.0)
    _row("cron:", _now - DAY, credits=9.0)
    _row("cron:None", _now - DAY, credits=9.0)
    _row("cron:7", _now - DAY, credits=9.0)
    assert _get(slug)[2]["usage"]["credits"] == 3.0


def test_a_job_row_before_the_binding_is_not_counted(_floor_monkeypatch, _now):
    slug, _slot = _job_usage(_floor_monkeypatch, _now, _job(JOB, member_id=MEMBER_ID))
    _row(f"cron:{JOB}", _now - 5 * DAY, credits=8.0)
    _row(f"cron:{JOB}:9f8e7d6c", _now - DAY, credits=2.0)
    assert _get(slug)[2]["usage"]["credits"] == 3.0


@pytest.mark.parametrize(
    "raw",
    ["{not json", json.dumps({"jobs": [{}]}), json.dumps([])],
    ids=["unparseable", "no-loadable-record", "wrong-shape"],
)
def test_a_job_store_that_cannot_be_used_reads_at_least(_floor_monkeypatch, _now, raw: str):
    slug, _slot = _job_usage(_floor_monkeypatch, _now)
    (cron_mod.config_dir() / _CRONS_FILE).write_text(raw)
    usage = _get(slug)[2]["usage"]
    assert usage["partial"] is True and usage["credits"] == 1.0


def test_a_missing_job_store_is_no_jobs_not_at_least(_floor_monkeypatch, _now):
    slug, _slot = _job_usage(_floor_monkeypatch, _now)
    (cron_mod.config_dir() / _CRONS_FILE).unlink()
    usage = _get(slug)[2]["usage"]
    assert usage["partial"] is False and usage["credits"] == 1.0


def test_last_used_is_the_newest_counted_row_of_thread_worker_and_job(_floor_monkeypatch, _now):
    _seed_member_id()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot, WORKER))
    _store(_job(JOB, member_id=MEMBER_ID))
    at = float(int(_now))
    _row(slot, at - 3 * 3600, credits=1.0)
    _row(WORKER, at - 2 * 3600, credits=1.0)
    _row(f"cron:{JOB}:9f8e7d6c", at - 3600, credits=1.0)
    status, text, body = _get(slug)
    assert status == 200, text
    assert body["usage"]["last_used"] == _utc(at - 3600)
    _row(WORKER, at - 60, credits=1.0)
    assert _get(slug)[2]["usage"]["last_used"] == _utc(at - 60)
    assert WORKER not in text and JOB not in text


def test_last_used_is_chosen_by_epoch_across_a_dst_change(_floor_monkeypatch, _now):
    """01:30 EDT, then 01:10 EST forty minutes later: the newer stamp is the smaller string."""
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot))
    newer = float(int(_now)) - 3600
    older = newer - 40 * 60
    edt, est = timezone(timedelta(hours=-4)), timezone(timedelta(hours=-5))
    _row(slot, older, edt, credits=1.0)
    _row(slot, newer, est, credits=1.0)
    stamps = [
        json.loads(line)["ts"]
        for path in usage_rows._shards_in_window(7)
        for line in path.read_text().splitlines()
    ]
    assert min(stamps) == datetime.fromtimestamp(newer, est).isoformat()
    last_used = _get(slug)[2]["usage"]["last_used"]
    assert last_used == _utc(newer) and last_used.endswith("+00:00")


def test_another_bots_newer_row_does_not_move_last_used(_floor_monkeypatch, _now):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot))
    _row(slot, _now - DAY, credits=1.0)
    _row(members_mod.DM_SLOT_KEY_PREFIX + "someone-else", _now - 60, credits=5.0)
    _row(OTHER, _now - 60, credits=5.0)
    assert _get(slug)[2]["usage"]["last_used"] == _utc(_now - DAY)


@pytest.mark.parametrize("seed", ["none", "before-the-binding", "before-the-period", "another-bot"])
def test_last_used_is_null_when_the_period_counts_no_row(_floor_monkeypatch, _now, seed: str):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot))
    days = 30 if seed == "before-the-binding" else 1
    if seed == "before-the-binding":
        _row(slot, _now - 5 * DAY, credits=1.0)
    elif seed == "before-the-period":
        _row(slot, _now - 2 * DAY, credits=1.0)
    elif seed == "another-bot":
        _row(OTHER, _now - 60, credits=1.0)
    usage = _get(slug, days)[2]["usage"]
    assert usage["status"] == "reported" and usage["last_used"] is None


def _models_usage(_floor_monkeypatch, _now) -> tuple[str, str]:
    """The Bot bound three days ago with a warm fold and no row yet."""
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot))
    return slug, slot


def test_each_model_sums_its_own_rows_and_the_models_add_up_to_the_totals(_floor_monkeypatch, _now):
    slug, slot = _models_usage(_floor_monkeypatch, _now)
    _row(slot, _now - DAY, model="model-a", credits=1.25, cost_usd=0.1)
    _row(slot, _now - DAY, model="model-a", credits=0.75, cost_usd=0.2)
    _row(slot, _now - DAY, model="model-b", credits=0.1, cost_usd=0.3)
    usage = _get(slug)[2]["usage"]
    assert usage["models"] == [
        {"model": "model-a", "credits": 2.0, "cost": pytest.approx(0.3)},
        {"model": "model-b", "credits": 0.1, "cost": 0.3},
    ]
    assert sum(m["credits"] for m in usage["models"]) == pytest.approx(usage["credits"])
    assert sum(m["cost"] for m in usage["models"]) == pytest.approx(usage["cost"])


def test_a_claude_code_id_and_its_migrated_alias_are_one_entry(_floor_monkeypatch, _now):
    alias, key = next(
        (alias, key)
        for key, entry in model_registry._REGISTRY.items()
        for alias in entry.get("aliases") or ()
        if alias != key and model_registry.canonicalize_for_provider(alias, "claude_code") == key
    )
    slug, slot = _models_usage(_floor_monkeypatch, _now)
    _row(slot, _now - DAY, model=key, provider="claude_code", cost_usd=0.5)
    _row(slot, _now - DAY, model=alias, provider="claude_code", cost_usd=0.25)
    assert _get(slug)[2]["usage"]["models"] == [{"model": key, "credits": None, "cost": 0.75}]


def test_a_blank_model_is_one_entry_keyed_by_the_empty_id(_floor_monkeypatch, _now):
    slug, slot = _models_usage(_floor_monkeypatch, _now)
    _row(slot, _now - DAY, model="", credits=1.0)
    _row(slot, _now - DAY, model="", cost_usd=0.04)
    assert _get(slug)[2]["usage"]["models"] == [{"model": "", "credits": 1.0, "cost": 0.04}]


def test_models_are_ordered_by_credits_then_dollar_only_by_cost_then_by_id(
    _floor_monkeypatch, _now
):
    slug, slot = _models_usage(_floor_monkeypatch, _now)
    _row(slot, _now - DAY, model="usd-small", cost_usd=0.5)
    _row(slot, _now - DAY, model="usd-big", cost_usd=9.0)
    _row(slot, _now - DAY, model="credits-b", credits=1.0)
    _row(slot, _now - DAY, model="credits-a", credits=1.0)
    _row(slot, _now - DAY, model="credits-top", credits=3.0)
    models = [m["model"] for m in _get(slug)[2]["usage"]["models"]]
    assert models == ["credits-top", "credits-a", "credits-b", "usd-big", "usd-small"]


def test_a_dollar_billed_model_reports_cost_and_no_credits(_floor_monkeypatch, _now):
    slug, slot = _models_usage(_floor_monkeypatch, _now)
    _row(slot, _now - DAY, model="model-a", credits=2.0)
    _row(slot, _now - DAY, model="model-c", cost_usd=0.042)
    models = _get(slug)[2]["usage"]["models"]
    assert models[1] == {"model": "model-c", "credits": None, "cost": 0.042}


@pytest.mark.parametrize("seed", ["another-bot", "before-the-binding", "before-the-period"])
def test_a_row_the_period_does_not_count_adds_no_model(_floor_monkeypatch, _now, seed: str):
    slug, slot = _models_usage(_floor_monkeypatch, _now)
    _row(slot, _midday_today(_now), model="counted", credits=1.0)
    if seed == "another-bot":
        _row(members_mod.DM_SLOT_KEY_PREFIX + "someone-else", _now - 60, model="x", credits=5.0)
        _row(OTHER, _now - 60, model="y", credits=5.0)
    elif seed == "before-the-binding":
        _row(slot, _now - 5 * DAY, model="x", credits=5.0)
    else:
        # Before local midnight, in a shard the Today scan still reads.
        midnight = datetime.fromtimestamp(_now).replace(hour=0, minute=0, second=0, microsecond=0)
        _row(slot, midnight.timestamp() - 60, model="x", credits=5.0)
    days = 30 if seed == "before-the-binding" else 1 if seed == "before-the-period" else 7
    models = _get(slug, days)[2]["usage"]["models"]
    assert [m["model"] for m in models] == ["counted"]


def test_a_period_with_no_counted_row_lists_no_model(_floor_monkeypatch, _now):
    slug, slot = _models_usage(_floor_monkeypatch, _now)
    _row(slot, _now - 2 * DAY, model="model-a", credits=1.0)
    assert _get(slug, 1)[2]["usage"]["models"] == []


def test_a_model_entry_carries_only_its_id_credits_and_cost(_floor_monkeypatch, _now):
    slug, slot = _models_usage(_floor_monkeypatch, _now)
    _row(
        slot,
        _now - DAY,
        model="model-a",
        credits=1.0,
        cost_usd=0.1,
        input_tokens=10,
        output_tokens=5,
        num_turns=2,
    )
    _status, text, body = _get(slug)
    assert [set(m) for m in body["usage"]["models"]] == [{"model", "credits", "cost"}]
    assert slot not in text


# ── sub-agent runs the Bot's sessions start ─────────────────────────────────


def _child_row(root: str, at: float, *, run: str = "a1", **usage: Any) -> None:
    """One sub-agent row through the product's writer, stamped with *root* when given."""
    when = datetime.fromtimestamp(at).astimezone()
    record = usage_rows._build_token_record(
        f"subagent:{run}", "auto", TurnUsage(**usage), "acp", when, root_session_key=root
    )
    usage_rows._write_token_record(record, when)


def test_a_sub_agent_row_started_by_the_bot_counts_beside_its_own_credits(_floor_monkeypatch, _now):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot, "dashboard:" + WORKER))
    _row(slot, _now - DAY, credits=1.0)
    # A Bot's own chat starts no sub-agents; the sessions doing its tasks do, and the
    # root names one with or without the layer prefix.
    _child_row("dashboard:" + WORKER, _now - DAY, run="t1", credits=4.0)
    _child_row(WORKER, _now - DAY, run="t2", credits=2.5)
    # Inside 30 days, but before the binding, so outside every period.
    _child_row("dashboard:" + WORKER, _now - 5 * DAY, run="t3", credits=9.0)
    _status, text, body = _get(slug)
    usage = body["usage"]
    assert usage["subagent_credits"] == 6.5
    # Beside, never inside: the other figures count the Bot's own rows only.
    assert usage["credits"] == 1.0
    assert usage["models"] == [{"model": "auto", "credits": 1.0, "cost": None}]
    assert "subagent:" not in text and slot not in text
    # A repeat open reads the kept rows of each shard, root included, and agrees.
    assert _get(slug)[2]["usage"] == usage


def test_a_nested_run_counts_for_the_bot_whose_session_started_its_tree(_floor_monkeypatch, _now):
    """A nested run's row names the top session (lineage_root), not the run that spawned it."""
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot, "dashboard:" + WORKER))
    _child_row("dashboard:" + WORKER, _now - DAY, run="parent01", credits=1.5)
    _child_row("dashboard:" + WORKER, _now - DAY, run="child002", credits=0.5)
    assert _get(slug)[2]["usage"]["subagent_credits"] == 2.0


def test_an_unstamped_sub_agent_row_counts_for_no_bot(_floor_monkeypatch, _now):
    """A row written before the stamp names no session, so it stays uncounted."""
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot))
    _row(slot, _now - DAY, credits=1.0)
    _child_row("", _now - DAY, credits=4.0)
    usage = _get(slug)[2]["usage"]
    assert usage["subagent_credits"] is None
    assert usage["credits"] == 1.0


def test_a_sub_agent_row_of_another_bots_session_is_not_counted(_floor_monkeypatch, _now):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot))
    _child_row(
        "dashboard:" + members_mod.DM_SLOT_KEY_PREFIX + "someone-else", _now - DAY, credits=7.0
    )
    _child_row("dashboard:" + OTHER, _now - DAY, run="a2", credits=3.0)
    assert _get(slug)[2]["usage"]["subagent_credits"] is None


def test_a_sub_agent_row_without_usage_reads_not_reported_in_credits(_floor_monkeypatch, _now):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot, "dashboard:" + WORKER))
    _row(slot, _now - DAY, credits=1.0)
    when = datetime.fromtimestamp(_now - DAY).astimezone()
    record = usage_rows._build_token_record(
        "subagent:no-usage",
        "auto",
        None,
        "acp",
        when,
        root_session_key="dashboard:" + WORKER,
    )
    usage_rows._write_token_record(record, when)
    usage = _get(slug)[2]["usage"]
    assert usage["subagent_credits"] is None
    assert usage["credits"] == 1.0


def test_a_dollar_billed_sub_agent_part_reads_not_reported_in_credits(_floor_monkeypatch, _now):
    _seed()
    slug, slot = _bind(ORDINARY, _now - 3 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot, "dashboard:" + WORKER))
    _child_row("dashboard:" + WORKER, _now - DAY, cost_usd=0.3)
    assert _get(slug)[2]["usage"]["subagent_credits"] is None
