"""A stand-in for the gateway's ``POST /api/knowledge/agent-search``, for MCP tool tests.

``local_knowledge_search`` asks the gateway to search. A test of the tool's own text
replaces ``mcp_core._post`` with :func:`gateway_post`, which answers the way the route
does: :func:`kiro_crew.knowledge.agent_search.answer` on the test's store, as the
reader the test names, through a JSON round trip. Who the reader is, from a real
signed session, is the route's own test (``test_knowledge_agent_search_route.py``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from kiro_crew.knowledge import agent_search, audience

SEARCH_PATH = "/api/knowledge/agent-search"


def gateway_post(
    store: Any,
    *,
    embedder: Any = None,
    reader: audience.KnowledgeReader = audience.OWNER,
    calls: list[tuple[str, dict]] | None = None,
) -> Callable[..., dict]:
    """A ``mcp_core._post`` that answers the agent search on *store* as *reader*."""

    def _post(path: str, body: dict, *_args: Any, **_kwargs: Any) -> dict:
        if calls is not None:
            calls.append((path, dict(body)))
        assert path == SEARCH_PATH, path
        answer = asyncio.run(
            agent_search.answer(
                store,
                embedder,
                body["query"],
                body.get("limit", 3),
                source_id=body.get("source_id") or None,
                namespace=body.get("namespace") or None,
                scope=audience.scope_for(reader),
            )
        )
        return json.loads(json.dumps(answer))

    return _post
