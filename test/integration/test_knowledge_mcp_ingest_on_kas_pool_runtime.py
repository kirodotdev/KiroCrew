"""A ``kas`` extraction pick, with chats on another harness, runs on the pool's own KAS.

The home's chats run on Claude Code (``agent.acp_backend: claude``), so the gateway's
background runtime is not on KAS, and ``knowledge.extraction_backend`` is ``"kas"``.
The extraction pool then starts a tool-less KAS process of its own
(``kiro_crew.knowledge.llm_pool_runtime``). The rest of the setup is the one
``test_knowledge_mcp_ingest_on_kas_signed_out.py`` uses: Kiro Crew's own sign-in in
its vault, kiro-cli signed out, ``KIROCREW_KIRO_BIN`` the signed-out launcher that
serves the KAS relay through the fake backend, which asks the host for the seeded
token before each prompt, and a scripted extraction reply.

Asserted: every extraction worker was a ``RuntimeWorker``; the pool built one KAS
process, not the background runtime, which ran the knowledge agent, served the seeded
token to the engine's callback and had KAS's MCP subsystem switched off; the relay
argv carries ``--agent-engine v3`` and ``--auth-method client``; no kiro-cli engine
start was recorded; the scripted extraction was stored; the search returns the
document with its ``**Source:**`` and ``**Link:**`` lines. After the pool scales to
zero, and after the gateway shuts down, no KAS process the pool started is alive.

Not covered, as in that test: the relay is pinned by the operator binary override, so
neither Kiro Crew's own engine bundle nor a live sign-in is exercised.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import mcp_core
from kiro_crew.acp import kas_route
from kiro_crew.acp.kas_host_auth import token_digest
from kiro_crew.agent_sdk.drivers import acp as sdk_acp
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.knowledge import llm_pool
from kiro_crew.knowledge.llm_pool_runtime import RuntimeWorker
from kiro_crew.mcp_tools import knowledge as knowledge_tools

from . import kiro_cli_signed_out_launcher as launcher
from .conftest import booted_gateway
from .test_knowledge_mcp_ingest_on_kas_signed_out import (  # noqa: F401 -- fixture by import
    _REAL_POST,
    DOC_CONTENT,
    DOC_SOURCE_URI,
    DOC_TITLE,
    SCRIPTED_SUMMARY,
    SEARCH_WORD,
    SEEDED_TOKEN,
    _as_mcp_caller,
    _has_pair,
    _launches,
    _merge_local_config,
    kas_signed_out_home,
)

pytestmark = pytest.mark.integration

SESSION_KEY = "dashboard:knowledge-kas-pool-runtime-e2e"


def _process_gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


@pytest.fixture
def chats_elsewhere_home(kas_signed_out_home: Path) -> Path:  # noqa: F811
    """That home, with chats on Claude Code and the extraction pick on KAS."""
    _merge_local_config(
        kas_signed_out_home,
        {"agent": {"acp_backend": "claude"}, "knowledge": {"extraction_backend": "kas"}},
    )
    return kas_signed_out_home


def _add_and_search(
    headers: dict[str, str], title: str, content: str = DOC_CONTENT, uri: str = DOC_SOURCE_URI
) -> tuple[str, str]:
    added = _as_mcp_caller(
        headers,
        lambda: knowledge_tools.knowledge_add_document(
            "knowledge_add_document",
            {
                "title": title,
                "content": content,
                "reason": "the user keeps their pantry notes here",
                "source_uri": uri,
            },
        ),
    )
    found = _as_mcp_caller(
        headers,
        lambda: knowledge_tools.local_knowledge_search(
            "local_knowledge_search", {"query": SEARCH_WORD}
        ),
    )
    return added, found


@pytest.mark.asyncio
async def test_a_document_added_over_mcp_is_extracted_on_the_pools_own_kas(
    chats_elsewhere_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    launch_log = tmp_path / "kiro-launches.jsonl"
    built: list[tuple[llm_pool.LLMPool, Any]] = []
    runtimes: list[Any] = []
    real_create_worker = llm_pool.LLMPool._create_worker
    real_new_runtime = sdk_acp.new_runtime

    async def _recording_create_worker(self: llm_pool.LLMPool) -> Any:
        worker = await real_create_worker(self)
        built.append((self, worker))
        return worker

    def _recording_new_runtime(**kwargs: Any) -> Any:
        runtime = real_new_runtime(**kwargs)
        runtimes.append(runtime)
        return runtime

    monkeypatch.setattr(llm_pool.LLMPool, "_create_worker", _recording_create_worker)
    monkeypatch.setattr(sdk_acp, "new_runtime", _recording_new_runtime)

    async with booted_gateway(chats_elsewhere_home) as gw:
        # The add refuses a session the gateway does not run, so the chat is open.
        gw.state.get_or_create_slot(SESSION_KEY.removeprefix("dashboard:"), origin=SlotOrigin.USER)
        headers = gw.mcp_headers(SESSION_KEY)
        monkeypatch.setattr(mcp_core, "_post", _REAL_POST)
        monkeypatch.setattr(mcp_core, "_API", gw.base_url)
        monkeypatch.setattr(mcp_core, "_API_UNIX_SOCKET", "")
        monkeypatch.setattr(mcp_core, "_API_PORT", gw.port)
        monkeypatch.setattr(
            mcp_core, "read_local_secret", lambda *_a, **_kw: headers["X-Internal-Secret"]
        )
        # The search caches its store in a module global: close it on every thread.
        monkeypatch.setattr(mcp_core, "_KNOWLEDGE_CACHE", None)

        signed_out = await asyncio.to_thread(
            kas_route.kiro_cli_signed_out,
            environ=dict(os.environ),
            home=Path(os.environ["HOME"]),
        )
        assert signed_out is True
        assert gw.state.sessions._configured_bg_backend() != "kas"

        before_ingest = len(_launches(launch_log))
        try:
            added, found = await asyncio.to_thread(_add_and_search, headers, DOC_TITLE)
        finally:
            if mcp_core._KNOWLEDGE_CACHE is not None:
                mcp_core._KNOWLEDGE_CACHE[1]._close_all_for_tests()
        window = _launches(launch_log)[before_ingest:]
        print("add_document answered:", added)
        print("kiro-cli launches:", [e["argv"] for e in _launches(launch_log)])
        assert not added.startswith("Could not add the document"), added

        source_lines = [line for line in found.splitlines() if line.startswith("**Source:**")]
        link_lines = [line for line in found.splitlines() if line.startswith("**Link:**")]
        assert SEARCH_WORD in found, found
        assert source_lines, found
        assert link_lines == [f"**Link:** {DOC_SOURCE_URI}"], found

        # Every chunk ran on the pool's own KAS process, not the background runtime.
        assert built and all(isinstance(w, RuntimeWorker) for _, w in built), built
        assert len(runtimes) == 1, runtimes
        runtime = runtimes[0]
        assert runtime is not gw.state.sessions._bg_runtime
        assert runtime._agent == llm_pool.AGENT_NAME
        assert runtime._acp_backend == "kas"
        assert runtime._kas_host_auth is True
        assert runtime._kas_served_token_digest == token_digest(SEEDED_TOKEN)
        assert runtime._mcp_switched_off is True

        kiro_cli_starts = [e for e in window if e["route"] != launcher.ROUTE_KAS_RELAY]
        assert kiro_cli_starts == [], kiro_cli_starts
        relays = [e for e in window if e["route"] == launcher.ROUTE_KAS_RELAY]
        assert relays, window
        for entry in relays:
            assert _has_pair(entry["argv"], "--agent-engine", "v3"), entry
            assert _has_pair(entry["argv"], "--auth-method", "client"), entry

        store = gw.state.knowledge_store
        rows = await asyncio.to_thread(
            lambda: store.db.execute("SELECT summary FROM items").fetchall()
        )
        assert SCRIPTED_SUMMARY in [row[0] for row in rows], rows

        # The idle scale-to-zero leaves no KAS process the pool started.
        pool = built[0][0]
        pid = runtime._pid
        assert pid
        assert await pool._maybe_scale_to_zero(force=True)
        assert not runtime.is_alive()
        assert _process_gone(pid), pid

        # The next document starts it again, and the gateway's exit stops it.
        try:
            added, _ = await asyncio.to_thread(
                _add_and_search,
                headers,
                "Spice drawer inventory",
                DOC_CONTENT + "The drawer below holds the cumin.\n",
                f"{DOC_SOURCE_URI}-drawer",
            )
        finally:
            if mcp_core._KNOWLEDGE_CACHE is not None:
                mcp_core._KNOWLEDGE_CACHE[1]._close_all_for_tests()
        assert not added.startswith("Could not add the document"), added
        assert len(runtimes) == 2, runtimes
        second_pid = runtimes[1]._pid
        assert second_pid and runtimes[1].is_alive()

    assert not runtimes[1].is_alive()
    assert _process_gone(second_pid), second_pid
