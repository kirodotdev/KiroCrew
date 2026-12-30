"""A private store's ``learn_add`` answers first; the repair visit embeds it later.

``POST /api/lessons`` on a V2 store writes the row with no vector, answers, and
queues the key in the store (``queue_fresh_vectors``). The gateway's standing
repair visit embeds it. These pin what the person sees: the answer does not wait
on the model, the row is on disk when it comes, the vector lands through that
visit, and nothing a save taught is folded away or left pointing at nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_v2_fresh_vectors import _gateway, _patch_visit

from kiro_crew import memory_recall_tools, pinned_memory
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.dashboard.handlers import cron
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until
from kiro_crew.vector_memory import create_member_database, open_member_database
from kiro_crew.vector_memory_runtime.embedding_repair import has_fresh_vectors

RULE = "Run the release checklist before tagging a build"
NAME = "member-store"


class _Model:
    """An embedder that holds every call until the test opens its gate."""

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.entered = threading.Event()
        self.calls: list[str] = []

    def __call__(self, text: str) -> list[float]:
        self.calls.append(text)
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
    path = tmp_path / "memory_stores" / NAME / "memory.db"
    create_member_database(path, member_id="member-id", store_id=NAME)
    opened = open_member_database(path, member_id="member-id", store_id=NAME)
    opened.embed_fn = _Model()
    _patch_visit(monkeypatch, ((NAME, opened),), lambda: True)
    try:
        yield opened
    finally:
        opened.embed_fn.gate.set()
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


async def _visit(gateway) -> None:
    """One standing repair visit, off the loop as the gateway runs it."""
    await asyncio.to_thread(gateway._repair_member_memory_once)


@pytest.mark.asyncio
async def test_the_answer_comes_without_the_model_and_the_row_is_on_disk(store) -> None:
    # The gate stays shut: an embed on the request path would hold the answer.
    (answer,) = await _save(store, [RULE])

    assert answer["outcome"] == "inserted" and answer["superseded"] == []
    assert store.embed_fn.calls == []
    assert _on_disk(store, answer["key"]) == (0, False)
    assert answer["key"] in store._fresh_vectors["directive"]


@pytest.mark.asyncio
async def test_the_vector_lands_through_the_gateways_repair_visit(store) -> None:
    (answer,) = await _save(store, [RULE])
    store.embed_fn.gate.set()

    await _visit(_gateway())

    assert _on_disk(store, answer["key"]) == (0, True)
    assert not has_fresh_vectors(store)


@pytest.mark.asyncio
async def test_a_word_search_finds_the_lesson_before_its_vector(store) -> None:
    (answer,) = await _save(store, [RULE])

    found = await asyncio.to_thread(
        memory_recall_tools.run, store, "words", "release checklist", None, lambda t: t
    )
    assert RULE in str(found)
    assert store.embed_fn.calls == []
    assert _on_disk(store, answer["key"]) == (0, False)


@pytest.mark.asyncio
async def test_a_pin_made_right_after_the_save_still_points_at_the_row(store) -> None:
    (answer,) = await _save(store, [RULE])
    key = answer["key"]
    # What a pin made now records: the row's life (its incarnation token).
    before = await asyncio.to_thread(pinned_memory.read_record, store, "directive", key)
    assert before.live and before.incarnation

    store.embed_fn.gate.set()
    await _visit(_gateway())
    assert _on_disk(store, key) == (0, True)

    after = await asyncio.to_thread(pinned_memory.read_record, store, "directive", key)
    assert after.live and after.incarnation == before.incarnation and after.text == before.text
    assert [row["key"] for row in await asyncio.to_thread(store.get_lessons)] == [key]


@pytest.mark.asyncio
async def test_a_lesson_deleted_before_its_vector_lands_stays_deleted(store) -> None:
    (answer,) = await _save(store, [RULE])
    key = answer["key"]
    visit = asyncio.ensure_future(_visit(_gateway()))
    await async_wait_until(store.embed_fn.entered.is_set, describe=lambda: "no embed asked")

    # Deleted while the visit holds the rule's vector, before it writes it.
    assert await asyncio.to_thread(store.delete_semantic, key, "user_explicit")
    store.embed_fn.gate.set()
    await asyncio.wait_for(visit, FALLBACK_TIMEOUT_SECS)

    assert _on_disk(store, key) in (None, (1, False))
    assert await asyncio.to_thread(store.get_lessons) == []


@pytest.mark.asyncio
async def test_twenty_saves_keep_twenty_rows(store) -> None:
    rules = [f"{RULE} number {index}" for index in range(20)]
    answers = await _save(store, rules)
    store.embed_fn.gate.set()
    gateway = _gateway()
    # One page of 16 a fresh visit, every other visit: four visits serve 20.
    for _ in range(4):
        await _visit(gateway)

    assert all(_on_disk(store, a["key"]) == (0, True) for a in answers)
    assert [a["outcome"] for a in answers] == ["inserted"] * 20
    assert all(a["superseded"] == [] and "winner" not in a for a in answers)
    keys = {row["key"] for row in await asyncio.to_thread(store.get_lessons)}
    assert keys == {a["key"] for a in answers}
    # Each lesson's key is its own text's: none was folded into another.
    assert len({hashlib.md5(r.encode()).hexdigest() for r in rules}) == len(keys) == 20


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
        assert target.embed_fn.calls  # asked on the request path
        assert not has_fresh_vectors(target)
    finally:
        if target is not store:
            target.close()
