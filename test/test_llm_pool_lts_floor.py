"""The knowledge pool never falls back to Kiro CLI, in any build.

The pool once ran on Kiro CLI whenever the selected backend could not carry its
zero-tool session (KAS outside the gateway included), except in an LTS build
(RFC D6). The Kiro CLI harness is removed, so every build refuses those cases
before any process exists, and a stored ``"kiro"`` reads as KAS.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from llm_pool_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _zero_tool_client,
)

from kiro_crew.agent_sdk import backends as acp_backends
from kiro_crew.knowledge import llm_pool as llm_pool_mod
from kiro_crew.knowledge.llm_pool import (
    AcpWorker,
    KnowledgeHarnessUnavailable,
    _get_acp_backend,
)

KIRO = acp_backends.ACP_BACKEND_KIRO
KAS = acp_backends.ACP_BACKEND_KAS
OPENCODE = acp_backends.ACP_BACKEND_OPENCODE


@pytest.fixture(autouse=True)
def _registry(_floor_monkeypatch):
    baseline = set(acp_backends._baseline)
    selectable = set(acp_backends._selectable)
    llm_pool_mod._WARNED_UNSAFE_BACKENDS.clear()
    yield
    acp_backends._baseline.clear()
    acp_backends._baseline.update(baseline)
    acp_backends._selectable.clear()
    acp_backends._selectable.update(selectable)


@pytest.fixture(params=["oss", "lts"])
def edition(request, monkeypatch):
    monkeypatch.setattr("kiro_crew.edition.EDITION", request.param)
    return request.param


def _selectable(monkeypatch, *backends):
    monkeypatch.setattr(acp_backends, "_baseline", set(backends))
    monkeypatch.setattr(acp_backends, "_selectable", set(backends))


CONFIGS = [{}, {"agent": {"acp_backend": "kas"}}, {"agent": {"acp_backend": "codex"}}]


KIRO_PICK = {"agent": {"acp_backend": acp_backends.STORED_BACKEND_KIRO}}


class TestTheBackendChoice:
    @pytest.mark.parametrize("config", CONFIGS, ids=["default", "kas", "codex"])
    def test_no_build_falls_back_to_kiro_cli(self, edition, monkeypatch, config):
        _selectable(monkeypatch, KAS, acp_backends.ACP_BACKEND_CODEX)
        with pytest.raises(KnowledgeHarnessUnavailable) as exc:
            _get_acp_backend(config)
        message = str(exc.value)
        assert message.startswith("knowledge_harness_unavailable:")
        assert "Nothing runs on another harness" in message
        assert "kiro-cli" not in message

    def test_a_stored_kiro_pick_reads_as_kas_and_needs_the_gateway(self, edition, monkeypatch):
        _selectable(monkeypatch, KAS)
        with pytest.raises(KnowledgeHarnessUnavailable):
            _get_acp_backend(KIRO_PICK)


class TestThePoolSpawnsNothingWhenRefused:
    @pytest.mark.asyncio
    async def test_a_refused_worker_starts_no_client(self, edition, monkeypatch, tmp_path):
        _selectable(monkeypatch, KAS)
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch(
                "kiro_crew.knowledge.llm_pool.AcpClient",
                side_effect=AssertionError("no process may start"),
            ),
        ):
            worker = AcpWorker()
            with pytest.raises(KnowledgeHarnessUnavailable):
                await worker.start()
        assert worker._client is None

    @pytest.mark.asyncio
    async def test_an_unconfirmed_spec_does_not_restart_on_kiro(
        self, edition, monkeypatch, tmp_path
    ):
        _selectable(monkeypatch, KAS, OPENCODE)
        first = _zero_tool_client()
        first.is_ready = True
        first.backend = OPENCODE
        first.spec_zero_tools = False
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch("kiro_crew.knowledge.llm_pool.AcpClient", side_effect=[first]) as mk,
        ):
            worker = AcpWorker(acp_backend=OPENCODE)
            with pytest.raises(KnowledgeHarnessUnavailable):
                await worker.start()
        assert mk.call_count == 1, "a Kiro CLI worker was started after the refusal"
        first.shutdown.assert_awaited_once()
        assert worker._client is None

    @pytest.mark.asyncio
    async def test_a_worker_left_on_kiro_cli_never_restarts_on_it(
        self, edition, monkeypatch, tmp_path
    ):
        _selectable(monkeypatch, KAS)
        with (
            patch("pathlib.Path.home", return_value=tmp_path),
            patch(
                "kiro_crew.knowledge.llm_pool.AcpClient",
                side_effect=AssertionError("no process may start"),
            ),
        ):
            worker = AcpWorker(acp_backend=KIRO)
            with pytest.raises(KnowledgeHarnessUnavailable):
                await worker.start()
        assert worker._client is None
