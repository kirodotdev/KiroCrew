"""A warm-pool claim spells its model switch in the harness's model-id namespace.

``session_allocation_parts.get_or_create`` reads the namespace as
``SessionCapabilities.model_id_namespace`` (through the allocation's
``provider_model_namespace`` dependency), not off the harness's name. Only the
``claude_code`` namespace has ids of its own in the registry, so claude takes
``to_provider_id`` and every other backend, an unknown one included, takes kiro's
``to_acp_id`` spelling, exactly as before the read moved.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_runtime_helpers import _make_runtime, _register
from session_pool_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolate_config_dir,
    _make_manager,
    _make_provider,
)

from kiro_crew.agent_sdk import capabilities as caps_mod
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_MODEL_AT_LAUNCH,
)
from kiro_crew.agent_sdk.capabilities import MODEL_NAMESPACE_CLAUDE_CODE, capabilities_for

#: A canonical key the two spellings translate differently.
REQUESTED = "opus-4.8-1m"
CLAUDE_SPELLING = "global.anthropic.claude-opus-4-8[1m]"
KIRO_SPELLING = "claude-opus-4.8"

#: What each backend's switch sent before the namespace was read as a capability.
#: Written out per backend so a changed answer names its harness.
EXPECTED = {
    "": KIRO_SPELLING,
    "kas": KIRO_SPELLING,
    "claude": CLAUDE_SPELLING,
    "codex": KIRO_SPELLING,
    "opencode": KIRO_SPELLING,
    "pi": KIRO_SPELLING,
    "goose": KIRO_SPELLING,
    "deepseek": KIRO_SPELLING,
    "copilot": KIRO_SPELLING,
    "mimocode": KIRO_SPELLING,
    "antigravity": KIRO_SPELLING,
    "some-harness-nobody-registered": KIRO_SPELLING,
}


def _pooled(backend: str) -> MagicMock:
    from kiro_crew.providers.acp import AcpProvider

    pooled = _make_provider()
    pooled.__class__ = AcpProvider
    pooled.client = MagicMock()
    pooled.client.backend = backend
    pooled.client.set_model = AsyncMock()
    pooled.client.resumed = False
    pooled.client._session_id = "fake-sid"
    return pooled


async def _switch(backend: str) -> MagicMock:
    mgr, _factory = _make_manager(pool_agent="kirocrew")
    pooled = _pooled(backend)
    mgr._drain_and_claim = AsyncMock(return_value=pooled)
    mgr._schedule_replenish = MagicMock()
    with patch.object(type(mgr), "_resolve_agent_model", return_value="default-model"):
        await mgr.get_or_create("test-key", agent="kirocrew", model=REQUESTED)
    return pooled.client.set_model


def test_the_table_covers_every_switching_backend() -> None:
    """A backend added later must get a row here, so its answer is a decision."""
    switching = set(ACP_BACKENDS_KNOWN) - set(ACP_BACKENDS_MODEL_AT_LAUNCH)
    assert switching <= set(EXPECTED)


def test_only_claude_reports_the_claude_code_namespace() -> None:
    named = {
        b
        for b in ACP_BACKENDS_KNOWN
        if capabilities_for(b).model_id_namespace == MODEL_NAMESPACE_CLAUDE_CODE
    }
    assert named == {ACP_BACKEND_CLAUDE}


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", sorted(EXPECTED))
async def test_each_backend_switches_with_the_spelling_it_used_before(backend: str) -> None:
    set_model = await _switch(backend)
    set_model.assert_awaited_once_with(EXPECTED[backend])


@pytest.mark.asyncio
async def test_the_spelling_follows_the_capability_not_the_backend_name(monkeypatch) -> None:
    """Give codex claude's namespace and its switch takes claude's spelling."""
    real = caps_mod.capabilities_for

    def _codex_on_claude_ids(backend: str):
        record = real(backend)
        if backend == ACP_BACKEND_CODEX:
            return dataclasses.replace(record, model_id_namespace=MODEL_NAMESPACE_CLAUDE_CODE)
        return record

    monkeypatch.setattr(caps_mod, "capabilities_for", _codex_on_claude_ids)
    set_model = await _switch(ACP_BACKEND_CODEX)
    set_model.assert_awaited_once_with(CLAUDE_SPELLING)


_SNAPSHOT = [{"modelId": "claude-opus-5.5"}]


async def _claim_unserved(fresh) -> MagicMock:
    """Claim a pooled process whose snapshot lacks the pin; *fresh* is the live answer."""
    mgr, _factory = _make_manager(pool_agent="kirocrew")
    pooled = _pooled("")
    pooled.client.model_pin_refused = ""
    if isinstance(fresh, BaseException):
        pooled.client.refresh_available_models = AsyncMock(side_effect=fresh)
    else:
        pooled.client.refresh_available_models = AsyncMock(return_value=fresh)
    pooled.available_models = MagicMock(return_value=_SNAPSHOT)
    mgr._drain_and_claim = AsyncMock(return_value=pooled)
    mgr._schedule_replenish = MagicMock()
    with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-5.5"):
        await mgr.get_or_create("test-key", agent="kirocrew", model="gpt-6.1-sol")
    pooled.client.refresh_available_models.assert_awaited_once()
    return pooled


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fresh",
    [_SNAPSHOT, [], RuntimeError("probe failed")],
    ids=["fresh-answer-lacks-it", "empty-answer", "probe-failed"],
)
async def test_a_claim_refuses_an_unserved_model_only_after_a_fresh_answer(fresh) -> None:
    """A run that named the model can then tell it never ran, as after a cold start.

    An empty or failed probe is no evidence, so the snapshot's verdict stands.
    """
    pooled = await _claim_unserved(fresh)

    pooled.client.set_model.assert_not_awaited()
    assert pooled.client.model_pin_refused == "gpt-6.1-sol"


@pytest.mark.asyncio
async def test_a_claim_switches_to_a_model_the_fresh_answer_serves() -> None:
    """A startup snapshot that missed an entitled model does not refuse it."""
    pooled = await _claim_unserved(_SNAPSHOT + [{"modelId": "gpt-6.1-sol"}])

    pooled.client.set_model.assert_awaited_once_with("gpt-6.1-sol")
    assert pooled.client.model_pin_refused == ""


#: Every claim state, with the refusal the claim must leave: (pool pin, startup
#: refusal, requested model, harness, advertised, expected record, switch sent).
_CLAIM_STATES = [
    # Asks for the pool's own pin, which the account is not served: it never runs.
    ("gpt-6.1-sol", "gpt-6.1-sol", "gpt-6.1-sol", "", _SNAPSHOT, "gpt-6.1-sol", None),
    # Asks for the pool's own pin, served: nothing to record.
    ("claude-opus-5.5", "", "claude-opus-5.5", "", _SNAPSHOT, "", None),
    # Asks for another served model: the switch decides, the old refusal goes.
    ("gpt-6.1-sol", "gpt-6.1-sol", "claude-opus-5.5", "", _SNAPSHOT, "", "claude-opus-5.5"),
    # Another harness's model inherits the pooled one: not a refusal of this pin.
    ("claude-opus-5.5", "template-pin", "another-harness-model", "", _SNAPSHOT, "", None),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pool_pin", "startup", "requested", "backend", "advertised", "record", "switched"),
    _CLAIM_STATES,
    ids=["own-pin-refused", "own-pin-served", "switch-served", "foreign-harness"],
)
async def test_a_claim_leaves_the_refusal_that_describes_its_own_model(
    pool_pin, startup, requested, backend, advertised, record, switched, monkeypatch
) -> None:
    from kiro_crew import model_scope

    foreign = requested == "another-harness-model"
    monkeypatch.setattr(model_scope, "pin_applies", lambda *_a, **_k: not foreign)
    mgr, _factory = _make_manager(pool_agent="kirocrew")
    pooled = _pooled(backend)
    pooled.client.model_pin_refused = startup
    pooled.client.refresh_available_models = AsyncMock(return_value=advertised)
    pooled.available_models = MagicMock(return_value=advertised)
    mgr._drain_and_claim = AsyncMock(return_value=pooled)
    mgr._schedule_replenish = MagicMock()
    with patch.object(type(mgr), "_resolve_agent_model", return_value=pool_pin):
        await mgr.get_or_create("test-key", agent="kirocrew", model=requested)

    assert pooled.client.model_pin_refused == record
    if switched is None:
        pooled.client.set_model.assert_not_awaited()
    else:
        pooled.client.set_model.assert_awaited_once_with(switched)


class TestAClaimThatNeverRunsThePinLeavesNoPick:
    """A claim whose switch is refused or foreign-scope never runs the pin, so it
    must leave no pick: the pool default's own pick would make persist_spawn_records
    record the served id as the pick, and the downgrade note compares it with itself."""

    _POOL_PICK = "claude-opus-5.5"  # the id _apply_startup_model recorded at pool start

    @pytest.mark.asyncio
    async def test_a_refused_claim_clears_the_pool_default_pick(self) -> None:
        mgr, _factory = _make_manager(pool_agent="kirocrew")
        pooled = _pooled("")
        pooled.client.picked_model = self._POOL_PICK
        pooled.client.model_pin_refused = ""
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.available_models = MagicMock(return_value=_SNAPSHOT)
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()
        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-5.5"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="gpt-6.1-sol")

        assert pooled.client.model_pin_refused == "gpt-6.1-sol"
        assert pooled.client.set_model.await_count == 0
        assert pooled.client.picked_model == ""

    @pytest.mark.asyncio
    async def test_a_foreign_scope_claim_clears_the_pool_default_pick(self, monkeypatch) -> None:
        from kiro_crew import model_scope

        monkeypatch.setattr(model_scope, "pin_applies", lambda *_a, **_k: False)
        mgr, _factory = _make_manager(pool_agent="kirocrew")
        pooled = _pooled("")
        pooled.client.picked_model = self._POOL_PICK
        pooled.client.model_pin_refused = ""
        pooled.client.refresh_available_models = AsyncMock(return_value=_SNAPSHOT)
        pooled.available_models = MagicMock(return_value=_SNAPSHOT)
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()
        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-5.5"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="another-harness-model")

        assert pooled.client.model_pin_refused == ""
        assert pooled.client.set_model.await_count == 0
        assert pooled.client.picked_model == ""


#: The pool default a shared-runtime claim inherits, and the pin the claim applies.
_POOL_MODEL = "kas-pool-model"
_NEW_MODEL = "kas-new-model"


def _shared_pooled(advertised: list[str]) -> tuple[MagicMock, Any, Any]:
    """A claimed process whose client is a real ``AcpSessionProvider`` over a live handle."""
    from kiro_crew.acp.runtime import AcpSessionHandle
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.providers.acp import AcpProvider

    rt, _, _proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    queues = _register(rt, "sA")

    async def _answer(_method: str, _params: dict, **_kw: object):
        future = asyncio.get_running_loop().create_future()
        future.set_result({})
        return future

    rt.send_request_for_answer = _answer

    async def _probe(*_a: object, **_k: object) -> list[dict[str, str]]:
        return [{"modelId": m} for m in advertised]

    rt.probe_advertised_models = _probe
    handle = AcpSessionHandle("sA", queues["sA"], rt)
    handle._available_models = [{"modelId": m} for m in advertised]
    provider = AcpSessionProvider(handle, rt)
    # What the pool's own start recorded (apply_configured_model).
    handle.picked_model = _POOL_MODEL

    pooled = _make_provider()
    pooled.__class__ = AcpProvider
    pooled.client = provider
    # The real AcpProvider.available_models delegates to the session provider.
    pooled.available_models = MagicMock(return_value=[{"modelId": m} for m in advertised])
    return pooled, provider, handle


def _claiming_manager() -> Any:
    mgr, _factory = _make_manager(pool_agent="kirocrew")
    return mgr


class TestTheSharedRuntimeClaimRecordsItsPick:
    """A claim of a shared-runtime process records its pick on the handle: after a
    successful switch the applied id, after a refused one nothing -- the pool
    default's own pick survives neither."""

    @pytest.mark.asyncio
    async def test_a_successful_claim_switch_records_the_applied_id(self) -> None:
        pooled, _provider, handle = _shared_pooled([_POOL_MODEL, _NEW_MODEL])
        mgr = _claiming_manager()
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()
        with patch.object(type(mgr), "_resolve_agent_model", return_value=_POOL_MODEL):
            await mgr.get_or_create("test-key", agent="kirocrew", model=_NEW_MODEL)

        assert handle.model_pin_refused == ""  # the switch was sent and served
        assert handle.picked_model == _NEW_MODEL  # read on the handle, not via the provider

    @pytest.mark.asyncio
    async def test_a_refused_claim_leaves_no_pick_on_the_handle(self) -> None:
        pooled, _provider, handle = _shared_pooled([_POOL_MODEL])
        mgr = _claiming_manager()
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()
        with patch.object(type(mgr), "_resolve_agent_model", return_value=_POOL_MODEL):
            await mgr.get_or_create("test-key", agent="kirocrew", model=_NEW_MODEL)

        assert handle.model_pin_refused == _NEW_MODEL  # the pin never ran
        assert pooled.client.picked_model == ""
        assert handle.picked_model == ""  # the pool default's pick did not survive
