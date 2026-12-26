"""An agent's own ``learn_list`` page stamps its store for Dreaming, like a non-auto recall.

``retire_unused`` reads a lesson as unused when no injection receipt of its store
names it and no unreceipted stamp of the store falls inside the 30-day span. A
``learn_list`` page hands the agent every listed lesson's whole rule, and the rule
block's own omission notice sends the agent there ("read them with learn_list"), yet
it writes no receipt line. So ``api_lessons`` stamps the caller's store when the
agent's own page lists a keyed lesson, and stamps nothing when nothing was served.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import make_request

from kiro_crew import context, injection_receipts
from kiro_crew.config import loader
from kiro_crew.dashboard.handlers import cron
from kiro_crew.learn import Lesson, LessonStore
from kiro_crew.memory_dream import Row
from kiro_crew.memory_dream_retire import HOLD_NO_COVERAGE, read_usage, retire_hold

env = _member_env

STORE = "member-alice"
FINDING = "When the flywheel canary stalls, re-run the gyroscope telemetry export first"


def _dream(env, mode: str) -> None:
    config = env.home / "config.json"
    raw = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
    raw.setdefault("memory", {})["dream"] = mode
    config.write_text(json.dumps(raw), encoding="utf-8")
    loader._invalidate_config_cache()


@pytest.fixture
def receipts(env, tmp_path, monkeypatch):
    folder = tmp_path / "injections"
    monkeypatch.setattr(injection_receipts, "_receipt_dir", lambda: folder)
    monkeypatch.setattr(context, "_vector_stores", dict(env.tiers))
    monkeypatch.setattr(context, "_memory_stores", {})
    env.state.push_refresh = lambda _resource: None
    env.state.get_slot = lambda *_args, **_kwargs: None
    env.state._background_tasks = set()
    env.state.lessons = LessonStore(base_dir=tmp_path / "global-lessons")
    _dream(env, "propose")
    env.tiers[STORE].write_lesson(FINDING, applies="on_topic")
    return folder


def _stamps(folder) -> set[str]:
    root = folder / "unreceipted"
    return {p.name for p in root.iterdir()} if root.is_dir() else set()


async def _list(env, **flags):
    response = await cron.api_lessons(make_request(env.state, "/api/lessons", **flags))
    assert response.status == 200, response.text
    return response


def _rules(response) -> list[str]:
    return [row["rule"] for row in json.loads(response.text)["lessons"]]


@pytest.mark.asyncio
async def test_an_agent_page_stamps_its_bot_store(env, receipts) -> None:
    response = await _list(env, internal=True)
    assert FINDING in _rules(response), "the page carried no lesson; the fixture is wrong"
    # The agent was handed the lesson's rule and no receipt line names it ...
    assert not list(receipts.glob("*.jsonl"))
    # ... so its own store is stamped, and only that one.
    assert _stamps(receipts) == {STORE}
    assert injection_receipts.unreceipted_at(receipts, STORE) is not None


@pytest.mark.asyncio
async def test_a_listed_lesson_is_held_from_retire_unused(env, receipts) -> None:
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=60)).isoformat()
    # One shard from before the span: the receipts reach back far enough to judge use.
    receipts.mkdir(parents=True)
    (receipts / f"{(now - timedelta(days=40)).date().isoformat()}.jsonl").write_text(
        "", encoding="utf-8"
    )
    response = await _list(env, internal=True)
    [listed] = [row for row in json.loads(response.text)["lessons"] if row["rule"] == FINDING]
    row = Row(
        key=listed["key"],
        value={"rule": FINDING, "applies": "on_topic", "category": "x", "negative": ""},
        source="consolidation",
        blob=None,
        updated_at=old,
        created_at=old,
    )
    usage = read_usage(receipts, STORE, now)
    assert listed["key"] not in usage.used
    assert retire_hold(row, usage, now) == HOLD_NO_COVERAGE
    assert retire_hold(row, read_usage(receipts, "never-listed", now), now) is None


@pytest.mark.asyncio
async def test_a_global_session_stamps_the_default_store(env, receipts) -> None:
    env.tiers[""].write_lesson(FINDING, applies="on_topic")
    response = await _list(env, internal=True, session="dashboard:plain")
    assert FINDING in _rules(response)
    assert _stamps(receipts) == {"default"}


@pytest.mark.asyncio
async def test_a_jsonl_page_names_no_key_and_does_not_stamp(env, receipts) -> None:
    # A JSONL row has no memory key for a receipt to name, and Dreaming reads no JSONL tier.
    env.state.lessons.save(Lesson(ts="2026-01-01T00:00:00", rule=FINDING, category="knowledge"))
    response = await _list(env, internal=True, session="dashboard:plain")
    assert FINDING in _rules(response)
    assert _stamps(receipts) == set()


@pytest.mark.asyncio
async def test_the_owner_lessons_page_does_not_stamp(env, receipts) -> None:
    # The person's own Lessons page is not the agent reading its lessons.
    env.tiers[""].write_lesson(FINDING, applies="on_topic")
    response = await _list(env, owner=True, session="")
    assert FINDING in _rules(response)
    assert _stamps(receipts) == set()


@pytest.mark.asyncio
async def test_a_page_past_the_end_does_not_stamp(env, receipts) -> None:
    response = await _list(env, internal=True, query={"offset": 50})
    assert json.loads(response.text)["lessons"] == []
    assert _stamps(receipts) == set()


@pytest.mark.asyncio
async def test_dreaming_off_does_not_stamp(env, receipts) -> None:
    _dream(env, "off")
    response = await _list(env, internal=True)
    assert FINDING in _rules(response)
    assert _stamps(receipts) == set()


@pytest.mark.asyncio
async def test_a_failing_stamp_leaves_the_page_unchanged(env, receipts, monkeypatch) -> None:
    served = await _list(env, internal=True)
    calls: list[object] = []

    def refuse(store):
        calls.append(store)
        raise RuntimeError("stamp failed")

    monkeypatch.setattr(injection_receipts, "stamp_unreceipted", refuse)
    again = await _list(env, internal=True)
    assert calls == [STORE]
    assert again.text == served.text
