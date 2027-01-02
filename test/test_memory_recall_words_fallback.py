"""A member recall that runs out of time answers words-only, under the same rules.

The route's wait for its full recall is replaced here by one that reports "not in
time" at once, so the full recall is given up before it starts and every answer
below is the words-only one: no timing decides which path a test takes.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import threading
import time
from unittest.mock import AsyncMock

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import memory_graph_activity, memory_recall_fallback, memory_usage
from kiro_crew import recall_pool as rp
from kiro_crew import recall_pool_v2
from kiro_crew.dashboard.handlers import memory_member
from kiro_crew.embeddings import EmbeddingWork, embedding_work
from kiro_crew.executors import RECALL_TIMEOUT_SECS
from kiro_crew.vector_memory_runtime.recall import WORDS_ONLY_NOTICE

pytestmark = pytest.mark.xdist_group("member_memory_api")

env = _member_env


async def _out_of_time(_task, _timeout) -> bool:
    """The full recall did not answer in time; it is given up before it starts."""
    return False


@pytest.fixture
def out_of_time(monkeypatch):
    """Every recall gives its full search up at once and answers words-only."""
    monkeypatch.setattr(memory_recall_fallback, "_answered_in_time", _out_of_time)
    full = AsyncMock(side_effect=AssertionError("the full recall must not answer"))
    monkeypatch.setattr(recall_pool_v2, "answer", full)
    yield
    memory_recall_fallback.shutdown()


async def _recall(env, query, **kwargs) -> dict:
    response = await memory_member.api_memory_recall(request(env, query=query, **kwargs))
    assert response.status == 200, response.text
    return json.loads(response.text)


@pytest.mark.asyncio
async def test_a_recall_out_of_time_answers_words_only_from_its_own_store(env, out_of_time):
    for name, marker in (("", "GLOBALSECRET"), ("member-bob", "BOBSECRET"), ("member-alice", "ALICEFACT")):
        env.tiers[name].set_semantic(
            "project.database", f"PostgreSQL {marker}", 1.0, "user_explicit"
        )
    result = await _recall(env, {"q": "PostgreSQL database"}, internal=True)
    assert result["store"] == "member-alice"
    assert WORDS_ONLY_NOTICE in result["recall_notice"]
    text = json.dumps(result)
    assert "ALICEFACT" in text
    assert "GLOBALSECRET" not in text and "BOBSECRET" not in text


@pytest.mark.asyncio
async def test_a_words_only_answer_keeps_the_callers_filters(env, out_of_time):
    tier = env.tiers["member-alice"]
    assert (
        tier.set_semantic(
            "project.owner_old",
            "owner of billing is Dana",
            1,
            "user_explicit",
            metadata={"valid_from": "2026-01-01", "valid_until": "2026-03-10"},
        )
        is None
    )

    async def keys(**filters):
        result = await _recall(
            env, {"q": "owner of billing", "store": "member-alice", **filters}, owner=True
        )
        assert WORDS_ONLY_NOTICE in result["recall_notice"]
        return [row["key"] for row in result["retrieval"]["facts"]]

    assert await keys() == []
    assert await keys(as_of="2026-03-03") == ["project.owner_old"]
    assert await keys(as_of="2026-03-03", kind="episode") == []


@pytest.mark.asyncio
async def test_a_words_only_answer_runs_the_keep_hook_and_commits_only_its_decision(
    env, out_of_time, monkeypatch
):
    tier = env.tiers["member-alice"]
    assert tier.write_episodic(
        "We chose PostgreSQL for the billing database", defer_embedding=True
    )
    seen: list = []

    def keep_for(_state, _session, _query, pending, _store=None):
        def keep(episodes):
            pending.append("words decision")
            return []

        return keep

    committed: list = []

    async def commit(_session, pending, _payload):
        committed.append(list(pending))

    monkeypatch.setattr(memory_member, "_memory_recall_keep", keep_for)
    monkeypatch.setattr(memory_member, "_commit_and_record_recall", commit)
    result = await _recall(env, {"q": "PostgreSQL billing database"}, internal=True)
    seen.extend(result["retrieval"]["episodes"])
    assert seen == []
    assert committed == [["words decision"]]
    assert WORDS_ONLY_NOTICE in result["recall_notice"]


@pytest.mark.asyncio
@pytest.mark.parametrize("memory_mode,uses", [("persistent", 1), ("incognito", 0)])
async def test_a_words_only_answer_notes_its_uses_by_the_sessions_memory_mode(
    env, out_of_time, monkeypatch, memory_mode, uses
):
    tier = env.tiers["member-alice"]
    tier.set_semantic("project.db", "postgres 13", 0.9, "user_explicit")
    monkeypatch.setattr(
        memory_member, "resolve_session_memory_mode", AsyncMock(return_value=memory_mode)
    )
    try:
        result = await _recall(env, {"q": "project db postgres"}, internal=True)
        assert WORDS_ONLY_NOTICE in result["recall_notice"]
        rp.flush_touches()
        noted = memory_usage.read(tier, ["key:project.db"])
        assert (noted["key:project.db"][1] if noted else 0) == uses
    finally:
        rp.flush_touches()


@pytest.mark.asyncio
async def test_a_words_only_answer_carries_its_lesson_receipts_to_the_graph(
    env, out_of_time, monkeypatch
):
    tier = env.tiers["member-alice"]
    assert tier.write_lesson("Run postgres migrations before deploy", "tool", applies="always")
    lesson = tier.get_lessons()[0]["key"]
    announced: list = []
    monkeypatch.setattr(memory_graph_activity, "owner_watching", lambda _state: True)
    monkeypatch.setattr(
        memory_graph_activity,
        "announce",
        lambda _state, _store, _kind, ids: announced.append(list(ids)),
    )
    result = await _recall(env, {"q": "postgres migrations deploy"}, internal=True)
    assert WORDS_ONLY_NOTICE in result["recall_notice"]
    assert result["lessons_context"]
    assert any(lesson in str(ident) for ident in announced[0])


@pytest.mark.asyncio
async def test_a_full_recall_given_up_before_it_starts_reads_nothing(monkeypatch):
    monkeypatch.setattr(memory_recall_fallback, "_answered_in_time", _out_of_time)
    full = AsyncMock(return_value={"answer": "full"})

    def words(pending: list):
        pending.append("words decision")
        return lambda: {"answer": "words"}

    decisions: list = []
    work = EmbeddingWork(time.monotonic() + RECALL_TIMEOUT_SECS, phases=[("authorize", 0.0)])
    token = embedding_work.set(work)
    try:
        answer = await memory_recall_fallback.answer(full, words, decisions, receipts=False)
    finally:
        embedding_work.reset(token)
        memory_recall_fallback.shutdown()
    assert answer == {"answer": "words"}
    assert decisions == ["words decision"]
    full.assert_not_called()


@pytest.mark.asyncio
async def test_a_given_up_full_recall_is_stopped_and_its_late_notes_are_dropped(monkeypatch):
    store = object()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    full_work: list = []

    def late_read(pending: list) -> None:
        try:
            assert release.wait(30)
            memory_usage.note(store, ["late"])
            pending.append("late decision")
        finally:
            finished.set()

    async def full(pending: list) -> dict:
        full_work.append(embedding_work.get())
        loop = asyncio.get_running_loop()
        read = loop.run_in_executor(None, contextvars.copy_context().run, late_read, pending)
        started.set()
        await read
        return {"answer": "full"}

    def words(pending: list):
        def call() -> dict:
            memory_usage.note(store, ["words"])
            pending.append("words decision")
            return {"answer": "words"}

        return call

    async def give_up_once_started(_task, _timeout) -> bool:
        await started.wait()
        return False

    monkeypatch.setattr(memory_recall_fallback, "_answered_in_time", give_up_once_started)
    decisions: list = []
    work = EmbeddingWork(time.monotonic() + RECALL_TIMEOUT_SECS, phases=[("authorize", 0.0)])
    token = embedding_work.set(work)
    try:
        with memory_usage.collect() as uses:
            answer = await memory_recall_fallback.answer(full, words, decisions, receipts=False)
            # The full recall's read ends after the answer; what it notes goes nowhere.
            release.set()
            assert await asyncio.to_thread(finished.wait, 30)
    finally:
        embedding_work.reset(token)
        release.set()
        memory_recall_fallback.shutdown()
    assert answer == {"answer": "words"}
    assert full_work[0].cancelled.is_set() and not work.cancelled.is_set()
    assert decisions == ["words decision"]
    assert {ident for _store, counts in uses.values() for ident in counts} == {"words"}
