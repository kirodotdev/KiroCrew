"""V2 recall records use in ``memory_usage``, never on the memory rows."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import memory_usage
from kiro_crew import recall_pool as rp
from kiro_crew.dashboard import member_memory_records as records
from kiro_crew.vector_memory import VectorMemoryStore, create_member_database, open_member_database


@pytest.fixture
def v2(tmp_path):
    path = tmp_path / "member-alice" / "memory.db"
    create_member_database(path, member_id="alice", store_id="member-alice")
    store = open_member_database(path, member_id="alice", store_id="member-alice")
    try:
        yield store
    finally:
        store.close()


def _usage(store) -> dict[str, tuple[str, int]]:
    rows = store.db.execute("SELECT ident, last_used_at, uses FROM memory_usage").fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


def _items(store) -> list[tuple]:
    return store.db.execute("SELECT * FROM memory_items ORDER BY id").fetchall()


def test_record_adds_uses_and_creates_the_table_on_first_write(v2):
    assert memory_usage.read(v2, ["key:a"]) == {}
    memory_usage.record(v2, {"key:a": 2, "e1": 1, "": 5, "key:z": 0})
    first = _usage(v2)
    assert set(first) == {"key:a", "e1"} and first["key:a"][1] == 2
    memory_usage.record(v2, {"key:a": 1})
    assert memory_usage.read(v2, ["key:a", "e1", "missing"]) == {
        "key:a": (_usage(v2)["key:a"][0], 3),
        "e1": first["e1"],
    }


def test_a_v2_read_buffers_its_use_and_the_flush_writes_only_the_side_table(v2):
    v2.set_semantic("project.db", "postgres 13", 0.9, "user_explicit")
    assert v2.write_lesson("Run postgres migrations before deploy", "tool", applies="always")
    lesson_key = v2.get_lessons()[0]["key"]
    items_before = _items(v2)
    try:
        with memory_usage.collect() as uses:
            assert "postgres 13" in v2.get_semantic_context("project db postgres", 1500)
            assert "postgres migrations" in v2.get_lessons_context("postgres migrations", 0)
        memory_usage.keep(uses, "persistent")
        # The read committed nothing: no table yet, rows unchanged.
        assert memory_usage.read(v2, ["key:project.db"]) == {}
        rp.flush_touches()
        used = _usage(v2)
        assert used["key:project.db"][1] == 1
        assert used[f"key:{lesson_key}"][1] == 1
        with memory_usage.collect() as uses:
            v2.get_semantic_context("project db postgres", 1500)
        memory_usage.keep(uses, "persistent")
        # A read outside any collection (a dashboard preview) records nothing.
        v2.get_semantic_context("project db postgres", 1500)
        rp.flush_touches()
        assert _usage(v2)["key:project.db"][1] == 2
        assert _items(v2) == items_before
    finally:
        rp.flush_touches()


def test_memory_list_shows_v2_use_only_where_it_was_recorded(v2):
    v2.set_semantic("project.db", "postgres 13", 0.9, "user_explicit")
    v2.set_semantic("project.ci", "jenkins", 0.9, "user_explicit")
    entries = [{"kind": "fact", "id": "project.db"}, {"kind": "fact", "id": "project.ci"}]
    assert records._last_used(v2, entries) == {}
    memory_usage.record(v2, {"key:project.db": 4})
    used = records._last_used(v2, entries)
    assert set(used) == {"project.db"} and used["project.db"][1] == 4


def test_a_v1_store_keeps_its_column_and_gets_no_side_table(tmp_path):
    store = VectorMemoryStore(db_path=tmp_path / "v1.db")
    store.init()
    try:
        store.db.execute(
            "INSERT INTO episodic_memories (id, text, created_at) VALUES ('e1', 'x', '2026-01-01')"
        )
        store.db.commit()
        store._touch_last_accessed(["e1"])
        stamp = store.db.execute(
            "SELECT last_accessed_at FROM episodic_memories WHERE id='e1'"
        ).fetchone()[0]
        assert stamp
        assert not rp._pending_touches
        assert memory_usage.read(store, ["e1"]) == {}
    finally:
        store.close()


def _recall_request():
    request = MagicMock()
    request.path = "/api/memory/recall"
    flags = {"internal_auth": True}
    request.get = lambda key, default=None: flags.get(key, default)
    request.query = {"q": "project db postgres"}
    request.headers = {"X-Session-Key": "dashboard:alice"}
    request.app["state"]._owner_ws_clients = set()
    return request


async def _recall(store, memory_mode: str, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import memory_member as mm

    monkeypatch.setattr(mm, "_recognize_session", AsyncMock(return_value=None))
    monkeypatch.setattr(mm, "_blocks_reads_session", lambda *_a, **_kw: False)
    monkeypatch.setattr(mm, "resolve_lesson_memory_store", AsyncMock(return_value=("", None)))
    monkeypatch.setattr(mm, "vector_memory_for_store", AsyncMock(return_value=store))
    monkeypatch.setattr(mm, "markdown_memory_for_store", AsyncMock(return_value=None))
    monkeypatch.setattr(mm, "requesting_slot_project", lambda *_a, **_kw: None)
    monkeypatch.setattr(mm, "resolve_session_memory_mode", AsyncMock(return_value=memory_mode))
    response = await mm.api_memory_recall(_recall_request())
    assert response.status == 200, response.text
    assert "postgres 13" in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("memory_mode", ["incognito", "temporary"])
async def test_a_private_session_recall_records_no_use(v2, monkeypatch, memory_mode):
    v2.set_semantic("project.db", "postgres 13", 0.9, "user_explicit")
    try:
        await _recall(v2, memory_mode, monkeypatch)
        assert not rp._pending_touches
        rp.flush_touches()
        assert memory_usage.read(v2, ["key:project.db"]) == {}
        await _recall(v2, "persistent", monkeypatch)
        rp.flush_touches()
        assert memory_usage.read(v2, ["key:project.db"])["key:project.db"][1] == 1
    finally:
        rp.flush_touches()


@pytest.mark.parametrize("memory_mode", ["incognito", "temporary"])
def test_a_private_session_turn_keeps_no_use(v2, memory_mode):
    v2.set_semantic("project.db", "postgres 13", 0.9, "user_explicit")
    with memory_usage.collect() as uses:
        assert "postgres 13" in v2.get_semantic_context("project db postgres", 1500)
    assert uses
    memory_usage.keep(uses, memory_mode)
    assert not rp._pending_touches


# ---- a use is recorded only for what reached the model ----------------------------------


@pytest.fixture
def v2e(tmp_path):
    """A V2 store whose episodes match any query by vector."""
    path = tmp_path / "member-bob" / "memory.db"
    create_member_database(path, member_id="bob", store_id="member-bob")
    store = open_member_database(path, member_id="bob", store_id="member-bob", embedding_dim=2)
    store._faiss_index = None
    store.embed_fn = lambda _query: [1, 0]
    try:
        yield store
    finally:
        store.close()


def _episode(store, text: str, when: str = "") -> str:
    assert store.write_episodic(text, embedding=[1, 0])
    ident = next(r["id"] for r in store.get_episodic_list() if r["text"] == text)
    if when:
        store.db.execute(f"UPDATE {store._epi_rel} SET created_at=? WHERE id=?", (when, ident))
        store.db.commit()
        store._invalidate_episodic_scoring()
    return ident


def _noted(uses) -> dict[str, int]:
    out: dict[str, int] = {}
    for _store, counts in uses.values():
        out.update(counts)
    return out


def _returned(result: dict) -> set[str]:
    evidence = result["retrieval"]
    return {row["id"] for row in [*evidence["facts"], *evidence["episodes"]]}


def test_a_dated_recall_records_only_the_episodes_it_returns(v2e):
    from kiro_crew.memory_recall_filters import parse_filters

    ids = {
        day: _episode(v2e, f"launch plan episode {day}", f"2026-{day}T12:00:00+00:00")
        for day in ("09-30", "10-01", "10-31", "11-01")
    }
    october, _ = parse_filters({"since": "2026-10-01", "until": "2026-11-01"})
    with memory_usage.collect() as uses:
        result = v2e.recall("launch plan", cap=3000, filters=october)
    assert _returned(result) == {ids["10-01"], ids["10-31"]}
    assert _noted(uses) == {ids["10-01"]: 1, ids["10-31"]: 1}


def test_a_recall_records_only_the_episodes_the_keep_hook_kept(v2e):
    for n in range(3):
        _episode(v2e, f"deploy runbook step {n}")
    with memory_usage.collect() as uses:
        result = v2e.recall("deploy runbook", cap=3000, keep=lambda rows: rows[:1])
    assert len(result["retrieval"]["episodes"]) == 1
    assert _noted(uses) == {i: 1 for i in _returned(result)}


def test_a_recall_records_only_the_episodes_its_budget_fits(v2e):
    for n in range(3):
        _episode(v2e, f"deploy runbook step {n} " + "x" * 400)
    with memory_usage.collect() as uses:
        result = v2e.recall("deploy runbook", cap=700)
    assert 0 < len(result["retrieval"]["episodes"]) < 3
    assert _noted(uses) == {i: 1 for i in _returned(result)}


def test_a_recall_records_its_lessons_only_when_the_payload_carries_them(v2e):
    assert v2e.write_lesson("Run postgres migrations before deploy", "tool", applies="always")
    ident = f"key:{v2e.get_lessons()[0]['key']}"
    with memory_usage.collect() as uses:
        result = v2e.recall("postgres migrations", cap=3000)
    assert result["lessons_context"] and _noted(uses) == {ident: 1}
    # A share too small for the block's frame: the block is cut to nothing.
    with memory_usage.collect() as uses:
        result = v2e.recall("postgres migrations", cap=300)
    assert not result["lessons_context"] and ident not in _noted(uses)


def test_the_episodic_block_records_only_the_lines_it_kept(v2e):
    long_id = _episode(v2e, "deploy runbook long " + "x" * 600)
    short_id = _episode(v2e, "deploy runbook short")
    with memory_usage.collect() as uses:
        block = v2e.get_episodic_context(query_text="deploy runbook", cap=200)
    assert short_id in block and long_id not in block
    assert _noted(uses) == {short_id: 1}


@pytest.mark.asyncio
async def test_a_recall_keeps_only_what_the_final_payload_carries(monkeypatch):
    from collections import Counter

    from kiro_crew.dashboard.handlers import memory_member as mm

    kept: list = []
    monkeypatch.setattr(memory_usage, "keep", lambda uses, _mode: kept.append(uses))
    monkeypatch.setattr(mm, "resolve_session_memory_mode", AsyncMock(return_value="persistent"))
    store = object()
    uses = {id(store): (store, Counter({"key:a": 1, "e1": 1, "key:lesson.x": 1}))}
    payload = {"retrieval": {"facts": [{"id": "key:a"}], "episodes": []}, "lessons_context": ""}
    await mm._record_recall_use(MagicMock(), "dashboard:s", uses, payload)
    assert dict(kept[0][id(store)][1]) == {"key:a": 1}
    payload["lessons_context"] = "[lessons]"
    await mm._record_recall_use(MagicMock(), "dashboard:s", uses, payload)
    assert dict(kept[1][id(store)][1]) == {"key:a": 1, "key:lesson.x": 1}


async def _dashboard_turn(tmp_path, monkeypatch, *, during_build=None) -> list:
    """Run one dashboard turn whose build notes a use; return what reached the buffer."""
    import asyncio

    from chat_test_helpers import _make_state, drain_background_tasks

    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.memory import MemoryStore
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
    from kiro_crew.skills import SkillsLoader
    from kiro_crew.testing.wait import finished

    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "workspace"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    state = _make_state(tmp_path, context_builder=builder)
    store = object()
    slot = state.get_or_create_slot("usage-chat")

    def build(message, *_args, **_kwargs):
        memory_usage.note(store, ["e1"])
        if during_build is not None:
            during_build(slot)
        return (message, None)

    state.context_builder.build_message = MagicMock(side_effect=build)
    state.context_builder.ensure_store = AsyncMock(return_value=object())
    provider = MagicMock()

    async def stream(*_args, **_kwargs):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        yield LLMEvent(kind=EVENT_COMPLETE)

    provider.stream = stream
    state.sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    state.sessions.consume_replay_suppression = MagicMock(return_value=False)
    state.sessions.consume_needs_reinjection = MagicMock(return_value=False)
    state.sessions.record_failure = AsyncMock()
    state.broadcast_ws = MagicMock()
    queued: list = []
    monkeypatch.setattr(rp, "_queue_touches", lambda s, counts: queued.append(dict(counts)))
    monkeypatch.setattr(chat_runner, "title_then_refresh", AsyncMock())
    monkeypatch.setattr(chat_runner, "generate_session_summary", AsyncMock())
    slot.append("user", "plan it")
    await asyncio.wait_for(chat_runner._run_chat(state, slot, "plan it"), 30)
    await finished(drain_background_tasks(state), "draining the background tasks")
    state.context_builder.build_message.assert_called_once()
    return queued


@pytest.mark.asyncio
async def test_a_dispatched_turn_keeps_its_uses_once(tmp_path, monkeypatch):
    assert await _dashboard_turn(tmp_path, monkeypatch) == [{"e1": 1}]


@pytest.mark.asyncio
async def test_a_turn_stopped_before_dispatch_keeps_no_use(tmp_path, monkeypatch):
    def press_stop(slot):
        slot._stop_generation = getattr(slot, "_stop_generation", 0) + 1

    assert await _dashboard_turn(tmp_path, monkeypatch, during_build=press_stop) == []


@pytest.mark.asyncio
async def test_a_paused_turn_keeps_no_use_and_its_resume_keeps_one(tmp_path, monkeypatch):
    from kiro_crew import crew_pause

    monkeypatch.setattr(crew_pause, "holds_slot", lambda _slot: True)
    monkeypatch.setattr(crew_pause, "owe_turn", lambda _key, **_: True)
    assert await _dashboard_turn(tmp_path / "paused", monkeypatch) == []
    # Resume all lifts the hold and runs the owed turn again.
    monkeypatch.setattr(crew_pause, "holds_slot", lambda _slot: False)
    assert await _dashboard_turn(tmp_path / "resumed", monkeypatch) == [{"e1": 1}]
