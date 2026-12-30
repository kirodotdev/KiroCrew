"""A private store's ``learn_add`` answers first and embeds after.

``POST /api/lessons`` on a V2 store writes the row with no vector, answers, and
hands the key to ``vector_memory_runtime.lesson_embed_after``. These pin what the
person sees: the answer does not wait on the model, the row is on disk when it
comes, the vector lands later through the repair sweep's own step, and nothing a
save taught is folded away or left pointing at nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import memory_recall_tools, pinned_memory
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.dashboard.handlers import cron
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until
from kiro_crew.vector_memory import create_member_database, open_member_database
from kiro_crew.vector_memory_runtime import lesson_embed_after
from kiro_crew.vector_memory_runtime.embedding_repair import backfill_missing_embeddings

RULE = "Run the release checklist before tagging a build"


class _Model:
    """An embedder that holds every call until the test opens its gate."""

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.entered = threading.Event()
        self.calls: list[str] = []
        #: Threads that asked, other than the embed job's own.
        self.elsewhere: list[str] = []

    def __call__(self, text: str) -> list[float]:
        self.calls.append(text)
        name = threading.current_thread().name
        if not name.startswith("mc-lesson-embed"):
            self.elsewhere.append(name)
        self.entered.set()
        assert self.gate.wait(FALLBACK_TIMEOUT_SECS), "the test never opened the gate"
        # The same vector for every text: any cosine pass would call them duplicates.
        return [1.0, 0.0, 0.0, 0.0]


@pytest.fixture
def store(tmp_path, monkeypatch):
    from kiro_crew import memory_stores, vector_memory

    # The sweep idles between rows at the bulk duty; a test has no host to spare.
    monkeypatch.setattr(vector_memory, "bulk_pace_delay", lambda _elapsed: 0.0)

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    path = tmp_path / "memory_stores" / "member-store" / "memory.db"
    create_member_database(path, member_id="member-id", store_id="member-store")
    opened = open_member_database(path, member_id="member-id", store_id="member-store")
    opened.embed_fn = _Model()
    try:
        yield opened
    finally:
        opened.embed_fn.gate.set()
        lesson_embed_after.stop(wait=True)
        lesson_embed_after.resume()
        opened.close()


async def _save(store, rules: list[str]) -> list[dict]:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    app = web.Application()
    app["state"] = SimpleNamespace(push_refresh=MagicMock())
    app.router.add_post("/api/lessons", cron.api_lessons_create)
    answers = []
    with (
        patch.object(cron, "_recognize_session", new=AsyncMock(return_value=None)),
        patch.object(cron, "_is_restricted_session", return_value=False),
        patch.object(cron, "resolve_lesson_memory_store", new=AsyncMock(return_value=("", None))),
        patch.object(cron, "_prepare_member_lesson_store", new=AsyncMock(return_value=None)),
        patch.object(cron, "_get_memory", return_value=MagicMock(vector_store=store)),
        patch.object(cron, "emit_lessons_changed"),
    ):
        async with TestClient(TestServer(app)) as client:
            for rule in rules:
                resp = await client.post(
                    "/api/lessons",
                    json={"rule": rule, "category": "knowledge"},
                    headers={"X-Session-Key": "dashboard:ui"},
                )
                assert resp.status == 200
                answers.append(await resp.json())
    return answers


def _on_disk(store, key: str) -> tuple[int, bool] | None:
    """``(is_deleted, has a vector)`` read on a connection of its own."""
    db = sqlite3.connect(store._db_path)
    try:
        row = db.execute(
            "SELECT is_deleted, embedding IS NOT NULL FROM semantic_memory WHERE key = ?",
            (key,),
        ).fetchone()
    finally:
        db.close()
    return None if row is None else (row[0], bool(row[1]))


async def _wait_idle(store) -> None:
    """Until *store*'s job has left of its own accord: nothing stops it."""
    await async_wait_until(
        lambda: id(store) not in lesson_embed_after._running,
        off_loop=True,
        describe=lambda: f"jobs still running: {len(lesson_embed_after._running)}",
    )


async def _entered(model) -> None:
    await async_wait_until(model.entered.is_set, describe=lambda: "the job never asked the model")


@pytest.mark.asyncio
async def test_the_answer_comes_while_the_embed_is_held_and_the_row_is_on_disk(store) -> None:
    (answer,) = await _save(store, [RULE])

    assert answer["outcome"] == "inserted" and answer["superseded"] == []
    assert _on_disk(store, answer["key"]) == (0, False)
    assert store.embed_fn.elsewhere == []
    # The answer came before the model was asked; the job asks it after.
    await _entered(store.embed_fn)
    store.embed_fn.gate.set()
    await _wait_for_vector(store, answer["key"])


async def _wait_for_vector(store, key: str) -> None:
    await async_wait_until(
        lambda: _on_disk(store, key) == (0, True),
        off_loop=True,
        describe=lambda: f"{key} on disk: {_on_disk(store, key)}",
    )


@pytest.mark.asyncio
async def test_a_word_search_finds_the_lesson_before_its_vector(store) -> None:
    (answer,) = await _save(store, [RULE])

    assert store.embed_fn.elsewhere == []
    found = await asyncio.to_thread(
        memory_recall_tools.run, store, "words", "release checklist", None, lambda t: t
    )
    assert RULE in str(found)
    assert _on_disk(store, answer["key"]) == (0, False)
    store.embed_fn.gate.set()


@pytest.mark.asyncio
async def test_a_stop_between_the_answer_and_the_embed_leaves_it_to_the_repair_sweep(
    store,
) -> None:
    await asyncio.to_thread(lesson_embed_after.stop, wait=True)  # the gateway stopped first
    (answer,) = await _save(store, [RULE])
    assert store.embed_fn.calls == []
    assert _on_disk(store, answer["key"]) == (0, False)

    store.embed_fn.gate.set()
    await asyncio.to_thread(backfill_missing_embeddings, store, pace=False)
    assert _on_disk(store, answer["key"]) == (0, True)


@pytest.mark.asyncio
async def test_a_pin_made_right_after_the_save_still_points_at_the_row(store) -> None:
    (answer,) = await _save(store, [RULE])
    key = answer["key"]
    # What a pin made now records: the row's life (its incarnation token).
    before = await asyncio.to_thread(pinned_memory.read_record, store, "directive", key)
    assert before.live and before.incarnation

    store.embed_fn.gate.set()
    await _wait_for_vector(store, key)

    after = await asyncio.to_thread(pinned_memory.read_record, store, "directive", key)
    assert after.live and after.incarnation == before.incarnation and after.text == before.text
    assert [row["key"] for row in await asyncio.to_thread(store.get_lessons)] == [key]


@pytest.mark.asyncio
async def test_a_lesson_deleted_before_its_vector_lands_stays_deleted(store) -> None:
    (answer,) = await _save(store, [RULE])
    key = answer["key"]
    await _entered(store.embed_fn)

    assert await asyncio.to_thread(store.delete_semantic, key, "user_explicit")
    store.embed_fn.gate.set()
    await _wait_idle(store)

    assert store.embed_fn.elsewhere == []

    assert _on_disk(store, key) in (None, (1, False))
    assert await asyncio.to_thread(store.get_lessons) == []


@pytest.mark.asyncio
async def test_twenty_saves_keep_twenty_rows(store) -> None:
    rules = [f"{RULE} number {index}" for index in range(20)]
    answers = await _save(store, rules)
    store.embed_fn.gate.set()
    for answer in answers:
        await _wait_for_vector(store, answer["key"])

    assert [a["outcome"] for a in answers] == ["inserted"] * 20
    assert all(a["superseded"] == [] and "winner" not in a for a in answers)
    keys = {row["key"] for row in await asyncio.to_thread(store.get_lessons)}
    assert keys == {a["key"] for a in answers}
    # Each lesson's key is its own text's: none was folded into another.
    assert len({hashlib.md5(r.encode()).hexdigest() for r in rules}) == len(keys) == 20


@pytest.mark.asyncio
async def test_a_save_during_a_running_job_is_served_by_that_job(store) -> None:
    (first,) = await _save(store, [RULE])
    await _entered(store.embed_fn)
    (running,) = lesson_embed_after._running.values()

    (second,) = await _save(store, [f"{RULE} twice"])
    assert list(lesson_embed_after._running.values()) == [running]

    store.embed_fn.gate.set()
    await _wait_for_vector(store, first["key"])
    await _wait_for_vector(store, second["key"])
    assert store.embed_fn.elsewhere == []


@pytest.mark.asyncio
async def test_a_job_a_stop_left_running_writes_nothing_after_a_restart(store) -> None:
    (first,) = await _save(store, [RULE])
    await _entered(store.embed_fn)
    lesson_embed_after.stop()  # the gateway does not wait for its jobs
    lesson_embed_after.resume()  # and a new one starts in this process

    (second,) = await _save(store, [f"{RULE} again"])
    store.embed_fn.gate.set()
    await _wait_for_vector(store, second["key"])
    await _wait_idle(store)
    # The old job took the first key and left at the stop; the repair visit fills it.
    assert _on_disk(store, first["key"]) == (0, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["v1", "shadow"])
async def test_a_save_that_needs_its_vector_still_embeds_before_the_write(
    store, tmp_path, monkeypatch, why
) -> None:
    from kiro_crew import memory_tier_policy
    from kiro_crew.vector_memory import VectorMemoryStore

    target = store
    if why == "v1":
        target = VectorMemoryStore(db_path=tmp_path / "v1.db", embedding_dim=4)
        target.init()
        target.embed_fn = _Model()
    else:
        monkeypatch.setattr(
            memory_tier_policy, "configured_mode", lambda: memory_tier_policy.MODE_SHADOW
        )
    target.embed_fn.gate.set()
    try:
        (answer,) = await _save(target, [RULE])
        assert answer["outcome"] == "inserted"
        assert target.embed_fn.elsewhere  # asked on the request path
        assert lesson_embed_after._running == {}
    finally:
        if target is not store:
            target.close()


def test_the_gateway_stop_ends_the_jobs() -> None:
    from kiro_crew.slack.gateway_runtime import memory_lifecycle

    gateway = SimpleNamespace(_memory_repair_stop=threading.Event(), _memory_startup=None)
    memory_lifecycle._stop_memory_startup(gateway)
    assert lesson_embed_after._stopping.is_set()


def test_a_gateway_that_becomes_ready_accepts_jobs_again() -> None:
    from kiro_crew.slack.gateway_runtime import memory_lifecycle

    lesson_embed_after.stop()
    gateway = SimpleNamespace(
        _memory_startup=SimpleNamespace(stopped=False, ready=True, store_errors={"default": "x"}),
        _auto_migrate_task=None,
        _memory_repair_task=object(),  # already running: nothing else starts
    )
    memory_lifecycle._start_memory_after_ready(gateway)
    assert not lesson_embed_after._stopping.is_set()
