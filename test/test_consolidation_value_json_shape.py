"""A consolidation fact answered as ``value_json`` is written as if it were ``value``.

The prompt asks for semantic items as ``{"key", "value", "confidence"}`` but shows
the stored rows as ``{"key", "value_json", "confidence"}``. Answers that copied the
table's shape lost every fact of their pass ("item carries no value"). A whole pass
on a real V1 store and a real member database pins that the same fact written
under ``value_json`` (JSON text) leaves exactly the rows and events it leaves
under ``value``, and that every other shape is still the writers' to refuse.
All data here is synthetic.
"""

from __future__ import annotations

import json
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from consolidation_lease_helpers import lease_aware_log

from kiro_crew import memory_stores
from kiro_crew.history import HistoryConsolidator
from kiro_crew.testing.wait import finished
from kiro_crew.vector_memory import (
    VectorMemoryStore,
    create_member_database,
    open_member_database,
)

_KEY = "project.widgetd.ci"


def _consolidator(vector_store) -> HistoryConsolidator:
    log = lease_aware_log()
    log.snapshot_for_consolidation.return_value = (
        [{"role": "user", "content": "the widgetd CI runs on GitHub Actions"}],
        1,
        0,
        0,
    )
    log.consolidation_retry_state.return_value = (0, 0.0)
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    return HistoryConsolidator(
        log=log, memory=memory, sessions=None, vector_store=vector_store, migrated=True
    )


def _store_for(path: str, tmp_path, monkeypatch: pytest.MonkeyPatch, opened):
    """A real store and a consolidator writing to it: a V1 store or a V2 member database."""
    tmp_path.mkdir()
    if path == "v1":
        store = opened(VectorMemoryStore(db_path=tmp_path / "mem.db"))
        store.init()
        return store, _consolidator(store)
    from kiro_crew.context import ContextBuilder
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    db_path = tmp_path / "memory_stores" / "alice-store" / "memory.db"
    create_member_database(db_path, member_id="alice-id", store_id="alice-store")
    store = opened(open_member_database(db_path, member_id="alice-id", store_id="alice-store"))
    execution = ExecutionContext(
        "alice-id", MemoryStoreRef("alice-store", "alice-id"), "member", "kirocrew", "persistent"
    )
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution", lambda _key: execution
    )
    monkeypatch.setattr("kiro_crew.memory_stores.memory_store_version", lambda _store: 2)
    monkeypatch.setattr(ContextBuilder, "ensure_store", AsyncMock(return_value=store))
    c = _consolidator(store)
    monkeypatch.setattr(ContextBuilder, "get_memory_for", lambda **_kwargs: c._memory)
    return store, c


async def _run(c: HistoryConsolidator, *items: object) -> object:
    """One pass whose model answers *items*; kind routing's label call labels all facts."""

    async def fake_llm(prompt: str, *, memory_store: str = "", session_key: str = "") -> dict:
        if prompt.startswith("Label stored memory items."):
            return {"kinds": {}}
        return {"semantic": list(items)}

    with patch.object(c, "_call_llm", side_effect=fake_llm):
        return await finished(c._consolidate("k", include_history=False), "consolidation pass")


def _left(store: VectorMemoryStore) -> dict:
    """The rows and events a pass leaves, less ids and times."""
    with store._db_lock:
        found = {
            "rows": store.db.execute(
                "SELECT key, value_json, is_deleted FROM semantic_memory ORDER BY key"
            ).fetchall(),
            "events": store.db.execute(
                "SELECT event_type, memory_type, memory_key, old_value, new_value, source "
                "FROM memory_events ORDER BY id"
            ).fetchall(),
        }
    return {name: [tuple(row) for row in rows] for name, rows in found.items()}


async def _pass_over(path, tmp_path, monkeypatch, opened, *items: object) -> dict:
    store, c = _store_for(path, tmp_path, monkeypatch, opened)
    assert await _run(c, *items) is None
    return _left(store)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["v1", "member"])
async def test_a_pass_answered_in_the_tables_shape_writes_every_fact(
    tmp_path, monkeypatch: pytest.MonkeyPatch, opened, path: str
) -> None:
    # The shape a real answer had: every item of the pass under value_json, as JSON
    # text, beside the fields the prompt asks for.
    facts = {
        _KEY: "GitHub Actions, required checks: lint, unit, e2e",
        "project.widgetd.release_cadence": "Releases every Thursday",
        "project.widgetd.test_command": "make check JOBS=4",
    }
    answer = [
        {"key": key, "value_json": json.dumps(value), "confidence": 0.9, "delete": False}
        for key, value in facts.items()
    ]

    left = await _pass_over(path, tmp_path / "pass", monkeypatch, opened, *answer)

    stored = {key: json.loads(value) for key, value, deleted in left["rows"] if not deleted}
    assert stored == facts


# What the model may send under value_json, beside what it means under value.
_SAME_FACT = [
    pytest.param("GitHub Actions", id="text"),
    pytest.param(42, id="integer"),
    pytest.param(3.5, id="float"),
    pytest.param(True, id="boolean"),
    pytest.param("", id="empty-text"),
    pytest.param({"runner": "GitHub Actions"}, id="object"),
    pytest.param(["lint", "unit"], id="list"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["v1", "member"])
@pytest.mark.parametrize("value", _SAME_FACT)
async def test_value_json_text_is_written_as_its_value_would_be(
    tmp_path, monkeypatch: pytest.MonkeyPatch, opened, path: str, value: object
) -> None:
    # Whatever the writers do with a value (write it, refuse it as empty, refuse an
    # object), they do the same with that value sent as JSON text under value_json.
    as_value = {"key": _KEY, "value": value, "confidence": 0.9}
    as_text = {"key": _KEY, "value_json": json.dumps(value), "confidence": 0.9}

    want = await _pass_over(path, tmp_path / "value", monkeypatch, opened, as_value)
    got = await _pass_over(path, tmp_path / "value_json", monkeypatch, opened, as_text)

    assert got == want


# Nearby items whose fact is read from value_json, each beside the item it equals.
_NEARBY = [
    pytest.param(
        {"key": _KEY, "value": None, "value_json": '"GitHub Actions"', "confidence": 0.9},
        {"key": _KEY, "value": "GitHub Actions", "confidence": 0.9},
        id="null-value-beside-value-json",
    ),
    pytest.param(
        {"key": _KEY, "value": "Buildkite", "value_json": '"GitHub Actions"', "confidence": 0.9},
        {"key": _KEY, "value": "Buildkite", "confidence": 0.9},
        id="value-wins-over-value-json",
    ),
    pytest.param(
        {"key": _KEY, "value_json": '"GitHub Actions"', "confidence": 0.9, "note": "extra"},
        {"key": _KEY, "value": "GitHub Actions", "confidence": 0.9, "note": "extra"},
        id="an-extra-field",
    ),
    pytest.param(
        {"key": _KEY, "value_json": '"GitHub Actions"'},
        {"key": _KEY, "value": "GitHub Actions"},
        id="no-confidence",
    ),
    pytest.param(
        {"value_json": '"GitHub Actions"', "confidence": 0.9},
        {"value": "GitHub Actions", "confidence": 0.9},
        id="no-key",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["v1", "member"])
@pytest.mark.parametrize(("sent", "means"), _NEARBY)
async def test_nearby_items_meet_the_writers_as_the_item_they_mean(
    tmp_path, monkeypatch: pytest.MonkeyPatch, opened, path: str, sent: dict, means: dict
) -> None:
    want = await _pass_over(path, tmp_path / "means", monkeypatch, opened, means)
    got = await _pass_over(path, tmp_path / "sent", monkeypatch, opened, sent)

    assert got == want


# value_json that carries no fact a writer could take as it stands: still no value.
_NO_FACT = [
    pytest.param("null", id="json-null"),
    pytest.param("GitHub Actions", id="not-json-text"),
    pytest.param("", id="empty-string"),
    pytest.param(7, id="not-a-string"),
    pytest.param(None, id="null"),
    # Past the decoder's recursion limit: skips this item, never fails the pass.
    pytest.param("[" * 100_000, id="nested-too-deep"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["v1", "member"])
@pytest.mark.parametrize("text", _NO_FACT)
async def test_value_json_with_no_readable_fact_is_still_no_value(
    tmp_path, monkeypatch: pytest.MonkeyPatch, opened, caplog, path: str, text: object
) -> None:
    sent = {"key": _KEY, "value_json": text, "confidence": 0.9}
    with caplog.at_level(logging.INFO, logger="kiro_crew.history"):
        got = await _pass_over(path, tmp_path / "sent", monkeypatch, opened, sent)
    want = await _pass_over(
        path, tmp_path / "none", monkeypatch, opened, {"key": _KEY, "confidence": 0.9}
    )

    assert got == want
    assert got["rows"] == []
    if path == "v1":
        lines = [r.getMessage() for r in caplog.records]
        assert f"Semantic consolidation skipped {_KEY!r}: item carries no value" in lines


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["v1", "member"])
@pytest.mark.parametrize("key", [_KEY, "lesson.ci"])
@pytest.mark.parametrize("field", ["value", "value_json"])
async def test_a_pass_reads_a_text_delete_as_the_boolean(
    path: str, key: str, field: str, tmp_path, monkeypatch, opened
) -> None:
    fact = '"GitHub Actions"' if field == "value_json" else "GitHub Actions"
    item = {"key": key, field: fact, "confidence": 0.9}

    async def left(name: str, **delete: object) -> dict:
        return await _pass_over(path, tmp_path / name, monkeypatch, opened, {**item, **delete})

    written = await left("bool", delete=False)
    assert await left("text", delete="false") == written
    assert (await left("unreadable", delete="maybe"))["rows"] == []


@pytest.mark.asyncio
async def test_a_member_text_delete_raises_a_proposal_only_when_it_reads_as_true(
    tmp_path, monkeypatch, opened
) -> None:
    async def proposals(name: str, delete: object) -> int:
        store, c = _store_for("member", tmp_path / name, monkeypatch, opened)
        assert store.set_semantic(_KEY, "GitHub Actions", 0.9, source="user_explicit") is None
        await _run(c, {"key": _KEY, "value": "GitHub Actions", "delete": delete})
        with store._db_lock:
            return store.db.execute(
                "SELECT count(*) FROM memory_revisions "
                "WHERE operation = 'forget' AND status = 'conflict'"
            ).fetchone()[0]

    assert await proposals("true", "true") == 1
    assert await proposals("false", "false") == 0
    assert await proposals("unreadable", "maybe") == 0


def test_an_answer_with_nothing_to_read_comes_back_unchanged() -> None:
    from kiro_crew.consolidation_semantic_shape import value_from_value_json

    log = logging.getLogger("test")
    delete = {"key": _KEY, "value_json": '"x"', "delete": True}
    for result in (
        {"semantic": [{"key": _KEY, "value": "x"}, delete, "not an item"]},
        {"semantic": "not a list"},
        {"episodic": []},
    ):
        assert value_from_value_json(result, log) is result


def test_the_log_line_counts_items_and_names_no_key_or_value(caplog) -> None:
    from kiro_crew.consolidation_semantic_shape import value_from_value_json

    secret_key, secret = "project.do_not_log_key", "DO-NOT-LOG-THIS-VALUE"
    result = {"semantic": [{"key": secret_key, "value_json": json.dumps(secret)}]}
    name = "test.consolidation_value_json_shape"
    with caplog.at_level(logging.INFO, logger=name):
        read = value_from_value_json(result, logging.getLogger(name))

    assert read["semantic"] == [{"key": secret_key, "value": secret}]
    assert result["semantic"][0] == {"key": secret_key, "value_json": json.dumps(secret)}
    # Only this test's logger: a stray record from another component is not this line.
    (line,) = [r.getMessage() for r in caplog.records if r.name == name]
    assert line.startswith("Consolidation read 1 semantic item(s) from value_json")
    assert secret_key not in line and secret not in line
