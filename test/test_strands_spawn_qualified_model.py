"""``POST /api/spawn`` takes the ``<provider>/<model>`` id a Strands worker launches with.

Strands takes its model as a launch argument, and every model it runs except
``auto`` is ``<provider>/<model>`` (``strands_configured_model``), which is what
``GET /api/models?backend=strands`` lists. Past the shape gate the spawn route
checks the id against that list as it does for the advertised-list harnesses; every
other harness keeps its own answer to a qualified id. An id another harness's catalog
claims, which the Strands launch would drop, keeps the shape refusal.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew import model_registry
from kiro_crew.acp.harness.strands import strands_configured_model
from kiro_crew.acp_backends import model_registry_namespace

STRANDS_MODEL = strands_configured_model("bedrock", "us.vendor.model-v1:0")


@pytest.fixture
def backends(monkeypatch):
    """Kiro, KAS, Claude and Strands selectable and installed; no model list advertised."""
    from kiro_crew import acp_backends
    from kiro_crew.agent_sdk import backend_install
    from kiro_crew.agent_sdk.backend_install import INSTALLED, BackendInstallState

    values = ["", "claude", "kas", "strands"]
    monkeypatch.setattr(acp_backends, "selectable_backend_values", lambda: sorted(values))
    monkeypatch.setattr(
        backend_install,
        "probe_backend",
        lambda b: BackendInstallState(
            b,
            b or "kiro",
            INSTALLED,
            missing_components=(),
            install_command="",
            restart_required=False,
        ),
    )
    monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {})


def _advertise(backend: str, ids: list[str]) -> None:
    model_registry._ADVERTISED_MODELS[model_registry_namespace(backend)] = list(ids)


def _request(body: dict) -> tuple[Any, MagicMock]:
    mgr = MagicMock()
    mgr.spawn.return_value = SimpleNamespace(id="a1", done=False, error="")
    mgr.max_concurrent = 4
    state = SimpleNamespace(subagents=mgr, conversation_log=MagicMock())
    request = MagicMock()
    request.app = {"state": state}
    request.headers = {}

    async def _json() -> dict:
        return body

    request.json = _json
    return request, mgr


@pytest.mark.usefixtures("healthy_host_memory", "backends")
class TestStrandsSpawnModel:
    async def _spawn(self, **body):
        from kiro_crew.dashboard.handlers.messaging import api_spawn

        request, mgr = _request({"task": "x", **body})
        return await api_spawn(request), mgr

    def test_the_strands_id_is_provider_qualified(self):
        assert STRANDS_MODEL == "bedrock/us.vendor.model-v1:0"

    @pytest.mark.asyncio
    async def test_a_listed_strands_id_reaches_the_spawn_unchanged(self):
        _advertise("strands", [STRANDS_MODEL])
        resp, mgr = await self._spawn(backend="strands", model=STRANDS_MODEL)
        assert resp.status == 200, json.loads(resp.body)
        assert mgr.spawn.call_count == 1
        assert mgr.spawn.call_args.kwargs["model"] == STRANDS_MODEL
        assert mgr.spawn.call_args.kwargs["backend"] == "strands"

    @pytest.mark.asyncio
    async def test_an_empty_strands_list_is_trusted(self):
        resp, mgr = await self._spawn(backend="strands", model=STRANDS_MODEL)
        assert resp.status == 200, json.loads(resp.body)
        assert mgr.spawn.call_args.kwargs["model"] == STRANDS_MODEL

    @pytest.mark.asyncio
    async def test_an_unlisted_strands_id_is_refused_by_the_list_check(self):
        _advertise("strands", ["bedrock/us.vendor.other-v1:0"])
        resp, mgr = await self._spawn(backend="strands", model=STRANDS_MODEL)
        assert resp.status == 400
        payload = json.loads(resp.body)
        assert payload == {
            "error": f"model {STRANDS_MODEL!r} is not among the models backend 'strands' advertises",
            "code": "model_unavailable",
        }
        assert mgr.spawn.call_count == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["auto", "us.vendor.model-v1"])
    async def test_a_bare_strands_id_passes_the_shape_gate(self, name):
        _advertise("strands", [STRANDS_MODEL])
        resp, mgr = await self._spawn(backend="strands", model=name)
        assert resp.status == 200, json.loads(resp.body)
        assert mgr.spawn.call_args.kwargs["model"] == name

    @pytest.mark.asyncio
    @pytest.mark.parametrize("backend", ["kiro", "kas"])
    async def test_a_harness_with_no_list_refuses_a_qualified_id(self, backend):
        _advertise("strands", [STRANDS_MODEL])
        resp, mgr = await self._spawn(backend=backend, model=STRANDS_MODEL)
        assert resp.status == 400
        assert json.loads(resp.body) == {
            "error": f"backend {backend!r} does not take provider-qualified model ids",
            "code": "model_unavailable",
        }
        assert mgr.spawn.call_count == 0

    @pytest.mark.asyncio
    async def test_claude_is_still_checked_against_its_own_list(self):
        _advertise("strands", [STRANDS_MODEL])
        _advertise("claude", ["vendor/listed"])
        resp, mgr = await self._spawn(backend="claude", model=STRANDS_MODEL)
        assert resp.status == 400
        assert json.loads(resp.body)["error"] == (
            f"model {STRANDS_MODEL!r} is not among the models backend 'claude' advertises"
        )
        assert mgr.spawn.call_count == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("strands_lists", [[], [STRANDS_MODEL]], ids=["no-list", "own-list"])
    async def test_another_catalogs_qualified_id_keeps_the_shape_refusal(self, strands_lists):
        _advertise("strands", strands_lists)
        _advertise("opencode", ["local/model-1"])
        resp, mgr = await self._spawn(backend="strands", model="local/model-1")
        assert resp.status == 400
        assert json.loads(resp.body) == {
            "error": "backend 'strands' does not take provider-qualified model ids",
            "code": "model_unavailable",
        }
        assert mgr.spawn.call_count == 0

    @pytest.mark.asyncio
    async def test_a_strands_provider_id_another_catalog_also_lists_is_taken(self):
        _advertise("opencode", [STRANDS_MODEL])
        resp, mgr = await self._spawn(backend="strands", model=STRANDS_MODEL)
        assert resp.status == 200, json.loads(resp.body)
        assert mgr.spawn.call_args.kwargs["model"] == STRANDS_MODEL

    @pytest.mark.asyncio
    async def test_a_bare_id_another_catalog_claims_passes_the_shape_gate(self):
        """A bare id gets no shape or catalog check at the spawn route; the launch decides."""
        _advertise("opencode", ["model-1"])
        resp, mgr = await self._spawn(backend="strands", model="model-1")
        assert resp.status == 200, json.loads(resp.body)
        assert mgr.spawn.call_args.kwargs["model"] == "model-1"
