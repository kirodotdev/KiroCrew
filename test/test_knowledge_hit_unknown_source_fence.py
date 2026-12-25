"""A local knowledge hit whose source lookup found nothing is fenced as untrusted.

``HybridRetriever._attach_citation_sources`` sets ``source_type`` from the
``sources`` row. When that row is gone (the source was deleted mid-search) or the
lookup raises ``sqlite3.OperationalError``, the hit keeps no ``source_type``, so
who wrote it is unknown: ``local_knowledge_search`` and the chat's knowledge card
fence it as they fence an agent-written hit. A hit whose source is found and is
the owner's prints as before.

The ``store`` fixture comes from ``knowledge_helpers.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from knowledge_helpers import store_fixture  # noqa: F401

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.dashboard.handlers.knowledge_agent_context import _build_context_card
from kiro_crew.knowledge.retrieval import HybridRetriever

# The fence both outputs write (``context_assembly.markers``), spelled out so the
# test reads the output only.
FENCE_OPEN = "<<<UNTRUSTED_AGENT_WRITTEN_DOCUMENT"
FENCE_CLOSE = ">>>END_UNTRUSTED_AGENT_WRITTEN_DOCUMENT"


class _FailingSourceLookup:
    """``store.db`` whose ``sources`` lookup raises, as a locked or damaged database does."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def execute(self, sql: str, *args):
        if "FROM sources" in sql:
            raise sqlite3.OperationalError("database is locked")
        return self._db.execute(sql, *args)

    def __getattr__(self, name: str):
        return getattr(self._db, name)


def _hit(store, source_id: str) -> dict:
    item = store.add_item("Deploy notes", "run the deploy", "doc", source_id=source_id)
    return {
        "id": item,
        "title": "Deploy notes",
        "content": "run the deploy",
        "score": 0.9,
        "source": source_id,
    }


def _enriched(store, hit: dict, db=None) -> dict:
    results = [hit]
    retriever = HybridRetriever(store)
    if db is not None:
        retriever.store = SimpleNamespace(db=db)
    retriever._attach_citation_sources(results)
    return results[0]


def _tool_output(tmp_path, result: dict) -> str:
    db_dir = tmp_path / "workspace" / "knowledge"
    db_dir.mkdir(parents=True, exist_ok=True)
    (db_dir / "knowledge.db").touch()
    with (
        patch("kiro_crew.mcp_core.config_dir", return_value=tmp_path),
        patch("kiro_crew.mcp_core.HybridRetriever") as retriever,
        patch("kiro_crew.mcp_core.KnowledgeStore"),
        patch("kiro_crew.mcp_core.create_embedder_from_config", return_value=None),
    ):
        retriever.return_value.search.return_value = [dict(result)]
        from kiro_crew.mcp_core import _call_tool_inner

        return _call_tool_inner("local_knowledge_search", {"query": "deploy"})


def _assert_fenced(tmp_path, result: dict) -> None:
    assert not result.get("source_type")
    card = _build_context_card(result, result["content"], 5)
    assert card["prompt"] is not None and FENCE_OPEN in card["prompt"]
    assert "run the deploy" in card["prompt"].split(FENCE_OPEN)[1]
    out = _tool_output(tmp_path, result)
    inside = out[out.index(FENCE_OPEN) : out.rindex(FENCE_CLOSE)]
    assert "## Deploy notes" in inside and "run the deploy" in inside


def test_a_hit_whose_source_was_deleted_is_fenced(store, tmp_path) -> None:
    sid = store.add_source("docs", "web", "https://docs.example.com")
    # The hit names a source the lookup does not find (deleted after the search
    # read the item; the store's foreign key keeps the row while the item exists).
    hit = {**_hit(store, sid), "source": "deleted-source-id"}

    _assert_fenced(tmp_path, _enriched(store, hit))


def test_a_hit_whose_source_lookup_fails_is_fenced(store, tmp_path) -> None:
    sid = store.add_source("docs", "web", "https://docs.example.com")
    hit = _hit(store, sid)

    _assert_fenced(tmp_path, _enriched(store, hit, db=_FailingSourceLookup(store.db)))


def test_an_owner_hit_whose_source_is_found_is_not_fenced(store, tmp_path) -> None:
    sid = store.add_source("docs", "web", "https://docs.example.com")
    result = _enriched(store, _hit(store, sid))

    assert result["source_type"] == "web"
    assert _build_context_card(result, result["content"], 5)["prompt"] is None
    assert FENCE_OPEN not in _tool_output(tmp_path, result)


@pytest.mark.parametrize("source_type", ["web", "local_folder", "artifact"])
def test_a_found_owner_source_of_each_type_is_not_fenced(store, tmp_path, source_type) -> None:
    sid = store.add_source("docs", source_type, f"{source_type}://root")
    result = _enriched(store, _hit(store, sid))

    assert _build_context_card(result, result["content"], 5)["prompt"] is None
