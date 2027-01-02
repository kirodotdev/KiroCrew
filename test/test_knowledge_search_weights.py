"""Tests for configurable Keyword / Semantic / Knowledge Graph RRF weights."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.loader_locations import read_merged_config_files
from kiro_crew.dashboard.core_config_schema import _EDITABLE_CONFIG
from kiro_crew.knowledge import agent_search, audience
from kiro_crew.knowledge.retrieval import (
    ANY_EMBEDDING_SPACE,
    DEFAULT_SEARCH_WEIGHTS,
    HybridRetriever,
    normalize_search_weights,
    read_search_weights,
)
from kiro_crew.knowledge.search_preview import raw_search_weights
from kiro_crew.knowledge.store import KnowledgeStore


class TestKnowledgeSearchWeights(unittest.TestCase):
    @pytest.fixture(autouse=True)
    def _setup_store(self, tmp_path: Path):
        self.tmp_path = tmp_path / "weights"
        self.tmp_path.mkdir()
        self.store = KnowledgeStore(str(self.tmp_path / "weights.db"))
        self.kw_id = self.store.add_item("Exact Error String", "ORA-01555 snapshot too old", "doc")
        self.gr_id = self.store.add_item("Graph Neighbour", "linked incident doc", "doc")
        self.vec_ids = [
            self.store.add_item(f"Semantic Neighbour {n}", f"related prose {n}", "doc")
            for n in range(4)
        ]
        # Give deterministic timestamps so equal-RRF ties do not depend on clock granularity.
        for idx, item_id in enumerate([self.kw_id, self.gr_id, *self.vec_ids], start=1):
            self.store.db.execute(
                "UPDATE items SET updated_at = ? WHERE id = ?",
                (f"2026-01-01T00:00:0{idx}Z", item_id),
            )
        self.store.db.commit()
        yield
        self.store.close()

    def _make_retriever(self, calls: dict[str, int] | None = None) -> HybridRetriever:
        retriever = HybridRetriever(
            self.store,
            embedder=lambda _q: [0.0],
            embed_sig=ANY_EMBEDDING_SPACE,
        )

        def _kw(*_a, **_k):
            if calls is not None:
                calls["kw"] += 1
            return [(self.kw_id, 1)]

        def _gr(*_a, **_k):
            if calls is not None:
                calls["gr"] += 1
            return [(self.gr_id, 1)]

        def _vec(*_a, **_k):
            if calls is not None:
                calls["vec"] += 1
            return [(item_id, rank) for rank, item_id in enumerate(self.vec_ids, start=1)]

        retriever._keyword_search = _kw  # type: ignore[method-assign]
        retriever._graph_search = _gr  # type: ignore[method-assign]
        retriever._vector_search = _vec  # type: ignore[method-assign]
        return retriever

    def test_config_defaults_and_schema(self) -> None:
        cfg = KiroCrewConfig()
        self.assertEqual(
            (
                cfg.knowledge.keyword_weight,
                cfg.knowledge.graph_weight,
                cfg.knowledge.semantic_weight,
            ),
            (1.0, 1.0, 2.0),
        )
        for key in (
            "knowledge.keyword_weight",
            "knowledge.graph_weight",
            "knowledge.semantic_weight",
        ):
            self.assertIn(key, _EDITABLE_CONFIG)
            self.assertEqual(_EDITABLE_CONFIG[key]["type"], "float")
            self.assertEqual(_EDITABLE_CONFIG[key]["min"], 0.0)
            self.assertEqual(_EDITABLE_CONFIG[key]["max"], 10.0)

    def test_normalize_preserves_defaults_and_total_mass(self) -> None:
        self.assertEqual(normalize_search_weights(None), DEFAULT_SEARCH_WEIGHTS)
        self.assertEqual(normalize_search_weights((1.0, 1.0, 2.0)), (1.0, 1.0, 2.0))
        self.assertEqual(normalize_search_weights((0.0, 0.0, 0.0)), DEFAULT_SEARCH_WEIGHTS)
        uniform = normalize_search_weights((0.5, 0.5, 0.5))
        self.assertAlmostEqual(sum(uniform), 4.0)
        self.assertAlmostEqual(uniform[0], 4.0 / 3.0)
        self.assertAlmostEqual(uniform[1], 4.0 / 3.0)
        self.assertAlmostEqual(uniform[2], 4.0 / 3.0)

    def test_invalid_weights_fall_back_safely(self) -> None:
        self.assertEqual(
            normalize_search_weights((float("nan"), -2.0, True)),  # type: ignore[arg-type]
            DEFAULT_SEARCH_WEIGHTS,
        )
        self.assertEqual(
            raw_search_weights(
                {"knowledge": {"keyword_weight": 0, "graph_weight": 0, "semantic_weight": 0}}
            ),
            DEFAULT_SEARCH_WEIGHTS,
        )
        self.assertEqual(
            read_search_weights(
                {"knowledge": {"keyword_weight": 3.0, "graph_weight": 1.0, "semantic_weight": 0.0}}
            ),
            (3.0, 1.0, 0.0),
        )

    def test_zero_keyword_weight_skips_leg_and_disables_rescue(self) -> None:
        calls = {"kw": 0, "gr": 0, "vec": 0}
        retriever = self._make_retriever(calls)
        results = retriever.search("ORA-01555", limit=3, weights=(0.0, 1.0, 2.0))
        self.assertEqual(calls, {"kw": 0, "gr": 1, "vec": 1})
        self.assertNotIn(self.kw_id, [r["id"] for r in results])

    def test_zero_semantic_weight_skips_vector_leg(self) -> None:
        calls = {"kw": 0, "gr": 0, "vec": 0}
        retriever = self._make_retriever(calls)
        results = retriever.search("ORA-01555", limit=3, weights=(2.0, 1.0, 0.0))
        self.assertEqual(calls, {"kw": 1, "gr": 1, "vec": 0})
        self.assertEqual(results[0]["id"], self.kw_id)

    def test_preview_runs_legs_once_and_reports_deltas_and_breakdown(self) -> None:
        calls = {"kw": 0, "gr": 0, "vec": 0}
        retriever = self._make_retriever(calls)
        preview = retriever.preview_search(
            "ORA-01555",
            limit=6,
            baseline_weights=(1.0, 1.0, 2.0),
            proposed_weights=(4.0, 1.0, 1.0),
        )
        self.assertEqual(calls, {"kw": 1, "gr": 1, "vec": 1})
        self.assertTrue(preview["vector_available"])
        self.assertEqual(preview["proposed"][0]["id"], self.kw_id)
        self.assertEqual(preview["proposed"][0]["baseline_rank"], 6)
        self.assertEqual(preview["proposed"][0]["rank_delta"], 5)
        self.assertAlmostEqual(preview["proposed"][0]["leg_scores"]["keyword"]["share"], 1.0)
        self.assertIsNone(preview["proposed"][0]["leg_scores"]["vector"])

    def test_preview_reports_vector_available_when_semantic_weight_zero(self) -> None:
        calls = {"kw": 0, "gr": 0, "vec": 0}
        retriever = self._make_retriever(calls)
        preview = retriever.preview_search(
            "ORA-01555",
            limit=6,
            baseline_weights=(1.0, 1.0, 0.0),
            proposed_weights=(2.0, 1.0, 0.0),
        )
        self.assertEqual(calls, {"kw": 1, "gr": 1, "vec": 0})
        self.assertTrue(preview["vector_available"])

    def test_merged_config_reads_bom_and_local_overlay(self) -> None:
        cfg_path = self.tmp_path / "config.json"
        local_path = self.tmp_path / "config.local.json"
        cfg_path.write_text(
            "\ufeff" + json.dumps({"knowledge": {"keyword_weight": 2.0, "semantic_weight": 2.0}}),
            encoding="utf-8",
        )
        local_path.write_text(
            json.dumps({"knowledge": {"semantic_weight": 0.0}}),
            encoding="utf-8",
        )
        raw = read_merged_config_files(cfg_path, local_path)
        self.assertEqual(read_search_weights(raw), (8.0 / 3.0, 4.0 / 3.0, 0.0))

    def test_agent_search_skips_embedder_when_semantic_weight_zero(self) -> None:
        import asyncio

        emb = MagicMock()
        cfg = KiroCrewConfig()
        cfg.knowledge.keyword_weight = 4.0
        cfg.knowledge.graph_weight = 0.0
        cfg.knowledge.semantic_weight = 0.0
        with patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=cfg):
            ans = asyncio.run(
                agent_search.answer(
                    self.store,
                    emb,
                    "ORA-01555",
                    5,
                    source_id=None,
                    namespace=None,
                    scope=audience.EVERYTHING,
                )
            )
        self.assertTrue(ans["available"])
        self.assertTrue(any(row["id"] == self.kw_id for row in ans["results"]))
        emb.is_available.assert_not_called()
        emb.embed.assert_not_called()

    def test_tiny_weights_normalize_without_overflow(self) -> None:
        self.assertEqual(normalize_search_weights((1e-310, 0.0, 0.0)), (4.0, 0.0, 0.0))

    def test_preview_uses_library_candidate_depth(self) -> None:
        seen_limits: list[int] = []
        retriever = self._make_retriever()
        orig = retriever._keyword_search

        def _spy(query, limit=10, **kwargs):
            seen_limits.append(limit)
            return orig(query, limit=limit, **kwargs)

        with patch.object(retriever, "_keyword_search", side_effect=_spy):
            retriever.preview_search(
                "ORA-01555",
                limit=6,
                baseline_weights=(1.0, 1.0, 2.0),
                proposed_weights=(4.0, 1.0, 1.0),
            )
        self.assertEqual(seen_limits, [120])

    def test_preview_reports_vector_unavailable_when_embed_returns_none(self) -> None:
        retriever = self._make_retriever()
        with patch.object(retriever, "_vector_search", return_value=None):
            preview = retriever.preview_search(
                "ORA-01555",
                limit=6,
                baseline_weights=(1.0, 1.0, 2.0),
                proposed_weights=(2.0, 1.0, 1.0),
            )
        self.assertFalse(preview["vector_available"])

    def test_preview_keeps_true_rank_for_rescued_keyword_hit(self) -> None:
        extra_vecs = [
            self.store.add_item(f"Extra Semantic {n}", f"prose {n}", "doc") for n in range(4)
        ]
        all_vecs = self.vec_ids + extra_vecs
        retriever = HybridRetriever(
            self.store,
            embedder=lambda _q: [0.0],
            embed_sig=ANY_EMBEDDING_SPACE,
        )
        retriever._keyword_search = lambda *_a, **_k: [(self.kw_id, 1)]  # type: ignore[method-assign]
        retriever._graph_search = lambda *_a, **_k: []  # type: ignore[method-assign]
        retriever._vector_search = lambda *_a, **_k: [  # type: ignore[method-assign]
            (item_id, rank) for rank, item_id in enumerate(all_vecs, start=1)
        ]
        preview = retriever.preview_search(
            "ORA-01555",
            limit=6,
            baseline_weights=(1.0, 1.0, 2.0),
            proposed_weights=(10.0, 0.0, 1.0),
        )
        base_kw = next(r for r in preview["baseline"] if r["id"] == self.kw_id)
        self.assertEqual(base_kw["rank"], 9)
        self.assertEqual(preview["proposed"][0]["id"], self.kw_id)
        self.assertEqual(preview["proposed"][0]["baseline_rank"], 9)
        self.assertEqual(preview["proposed"][0]["rank_delta"], 8)

    def test_preview_keeps_item_held_by_readable_global_source(self) -> None:
        bot_src = self.store.add_source("Bot docs", "local_folder", "/b", audience="member-a")
        global_src = self.store.add_source("Global docs", "local_folder", "/g")
        shared_id = self.store.add_item(
            "Shared Doc", "ORA-01555 shared across sources", "doc", bot_src
        )
        self.store.add_source_location(shared_id, global_src, "/g/shared.md", 0, 10)
        global_scope = audience.scope_for(audience.GLOBAL_ONLY)
        retriever = HybridRetriever(self.store, embedder=None, embed_sig=None)
        preview = retriever.preview_search(
            "ORA-01555",
            limit=6,
            scope=global_scope,
            baseline_weights=(1.0, 1.0, 2.0),
            proposed_weights=(2.0, 1.0, 1.0),
        )
        base_hit = next(r for r in preview["baseline"] if r["id"] == shared_id)
        prop_hit = next(r for r in preview["proposed"] if r["id"] == shared_id)
        self.assertEqual(base_hit["source"], global_src)
        self.assertEqual(prop_hit["source"], global_src)

    def test_preview_reports_vector_available_when_semantic_disabled_without_embedder(self) -> None:
        retriever = HybridRetriever(self.store, embedder=None, embed_sig=None)
        preview = retriever.preview_search(
            "ORA-01555",
            limit=6,
            baseline_weights=(1.0, 1.0, 0.0),
            proposed_weights=(2.0, 1.0, 0.0),
        )
        self.assertTrue(preview["vector_available"])


@web.middleware
async def _owner_identity(request: web.Request, handler):
    request["user"] = "local-app"
    request["app"] = ""
    state = request.app.get("state")
    if state is not None:
        state.owner_id = ""
    return await handler(request)


class TestKnowledgeSearchWeightsHandlers(unittest.IsolatedAsyncioTestCase):
    @pytest.fixture(autouse=True)
    def _setup_store(self, tmp_path: Path):
        self.tmp_path = tmp_path / "weights_http"
        self.tmp_path.mkdir()
        self.store = KnowledgeStore(str(self.tmp_path / "weights_http.db"))
        self.kw_id = self.store.add_item("Exact Error String", "ORA-01555 snapshot too old", "doc")
        self.gr_id = self.store.add_item("Graph Neighbour", "linked incident doc", "doc")
        yield
        self.store.close()

    def _make_preview_app(self) -> web.Application:
        from kiro_crew.dashboard.handlers.knowledge_library import preview_search

        app = web.Application(middlewares=[_owner_identity])
        state = MagicMock()
        state.knowledge_store = self.store
        state.owner_id = ""
        app["state"] = state
        app.router.add_post("/api/knowledge/search/preview", preview_search)
        return app

    def _make_patch_app(self) -> web.Application:
        from kiro_crew.dashboard.handlers import api_kirocrew_config_patch

        app = web.Application(middlewares=[_owner_identity])
        state = MagicMock()
        state.owner_id = ""
        app["state"] = state
        app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
        return app

    async def test_preview_handler_valid_and_awaits_page_scope(self) -> None:
        async def _direct(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        async def _fake_scope(_request):
            return (audience.Scope(), None)

        cfg = KiroCrewConfig()
        with (
            patch(
                "kiro_crew.dashboard.handlers.knowledge_library.KiroCrewConfig.load",
                return_value=cfg,
            ),
            patch(
                "kiro_crew.dashboard.handlers.knowledge.page_scope",
                side_effect=_fake_scope,
            ) as mock_scope,
            patch(
                "kiro_crew.dashboard.handlers.knowledge.run_in_embed_pool",
                side_effect=_direct,
            ),
        ):
            async with TestClient(TestServer(self._make_preview_app())) as client:
                resp = await client.post(
                    "/api/knowledge/search/preview",
                    json={
                        "query": "ORA-01555",
                        "limit": 5,
                        "weights": {"keyword": 4.0, "graph": 1.0, "semantic": 1.0},
                    },
                )
                self.assertEqual(resp.status, 200)
                data = await resp.json()
        mock_scope.assert_awaited_once()
        self.assertIn("baseline", data)
        self.assertIn("proposed", data)
        self.assertEqual(data["defaults"], {"keyword": 1.0, "graph": 1.0, "semantic": 2.0})
        self.assertFalse(data["vector_available"])
        self.assertTrue(any(row["id"] == self.kw_id for row in data["proposed"]))

    async def test_preview_handler_returns_view_refusal(self) -> None:
        async def _refused(_request):
            return (None, web.json_response({"error": "denied"}, status=403))

        with (
            patch(
                "kiro_crew.dashboard.handlers.knowledge_library.KiroCrewConfig.load",
                return_value=KiroCrewConfig(),
            ),
            patch(
                "kiro_crew.dashboard.handlers.knowledge.page_scope",
                side_effect=_refused,
            ),
        ):
            async with TestClient(TestServer(self._make_preview_app())) as client:
                resp = await client.post(
                    "/api/knowledge/search/preview",
                    json={"query": "ORA-01555", "weights": {"keyword": 1.0}},
                )
                self.assertEqual(resp.status, 403)
                self.assertEqual((await resp.json())["error"], "denied")

    async def test_preview_handler_rejects_non_integer_limit(self) -> None:
        async with TestClient(TestServer(self._make_preview_app())) as client:
            for bad in (2.5, True, "5", "1e400"):
                if bad == "1e400":
                    resp = await client.post(
                        "/api/knowledge/search/preview",
                        data=b'{"query":"ORA-01555","limit":1e400}',
                        headers={"Content-Type": "application/json"},
                    )
                else:
                    resp = await client.post(
                        "/api/knowledge/search/preview",
                        json={"query": "ORA-01555", "limit": bad},
                    )
                self.assertEqual(resp.status, 400, f"expected 400 for limit={bad!r}")
                self.assertEqual((await resp.json()).get("code"), "invalid_limit")

    async def test_preview_handler_skips_embedder_when_semantic_weights_zero(self) -> None:
        async def _direct(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        async def _fake_scope(_request):
            return (audience.Scope(), None)

        embedder = MagicMock()
        app = self._make_preview_app()
        app["knowledge_embedder"] = embedder
        cfg = KiroCrewConfig()
        cfg.knowledge.semantic_weight = 0.0
        with (
            patch(
                "kiro_crew.dashboard.handlers.knowledge_library.KiroCrewConfig.load",
                return_value=cfg,
            ),
            patch(
                "kiro_crew.dashboard.handlers.knowledge.page_scope",
                side_effect=_fake_scope,
            ),
            patch(
                "kiro_crew.dashboard.handlers.knowledge.run_in_embed_pool",
                side_effect=_direct,
            ),
            patch(
                "kiro_crew.dashboard.handlers.knowledge.vector_leg",
            ) as mock_vleg,
        ):
            async with TestClient(TestServer(app)) as client:
                resp = await client.post(
                    "/api/knowledge/search/preview",
                    json={"query": "ORA-01555", "weights": {"keyword": 2.0, "semantic": 0.0}},
                )
                self.assertEqual(resp.status, 200)
        embedder.is_available_async.assert_not_called()
        mock_vleg.assert_not_called()

    async def test_preview_handler_rejects_bad_weight_type(self) -> None:
        with patch(
            "kiro_crew.dashboard.handlers.knowledge_library.KiroCrewConfig.load",
            return_value=KiroCrewConfig(),
        ):
            async with TestClient(TestServer(self._make_preview_app())) as client:
                for bad in (True, ["bad"], {"nested": 1}, "abc"):
                    resp = await client.post(
                        "/api/knowledge/search/preview",
                        json={"query": "ORA-01555", "weights": {"keyword": bad}},
                    )
                    self.assertEqual(resp.status, 400, f"expected 400 for {bad!r}")
                    self.assertIn("must be a number", (await resp.json())["error"])

    async def test_preview_handler_rejects_all_zero_weights(self) -> None:
        with patch(
            "kiro_crew.dashboard.handlers.knowledge_library.KiroCrewConfig.load",
            return_value=KiroCrewConfig(),
        ):
            async with TestClient(TestServer(self._make_preview_app())) as client:
                resp = await client.post(
                    "/api/knowledge/search/preview",
                    json={
                        "query": "ORA-01555",
                        "weights": {"keyword": 0, "graph": 0, "semantic": 0},
                    },
                )
                self.assertEqual(resp.status, 400)
                body = await resp.json()
                self.assertEqual(body["code"], "all_search_weights_zero")

    async def test_config_patch_rejects_all_search_weights_zero(self) -> None:
        cfg_path = self.tmp_path / "config.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "agents": {
                        "kirocrew": {
                            "kiro_agent": "kirocrew",
                            "workspace": "default",
                            "memory_store": "default",
                        }
                    },
                    "default_agent": "kirocrew",
                    "knowledge": {
                        "keyword_weight": 0.0,
                        "graph_weight": 0.0,
                        "semantic_weight": 2.0,
                    },
                }
            ),
            encoding="utf-8",
        )
        with patch("kiro_crew.config.loader.config_path", return_value=cfg_path):
            async with TestClient(TestServer(self._make_patch_app())) as client:
                resp = await client.patch(
                    "/api/config/kirocrew",
                    json={"path": "knowledge.semantic_weight", "value": 0.0},
                )
                self.assertEqual(resp.status, 400)
                body = await resp.json()
                self.assertEqual(body["code"], "all_search_weights_zero")


if __name__ == "__main__":
    unittest.main()
