"""A turn cancelled during one of Crew's fallback swaps keeps the record that undoes it.

Crew moves a chat off its model three ways: the throttle walk
(``advance_fallback_candidate``), the refusal hop (``_refusal_fallback_swap``)
and the model-access swap (``_on_acp_model_access``). Each awaits the provider's
``set_model``, which records the new model and then still awaits its own work
(the effort re-apply, the settings re-seed). A Stop or a bounded wait can cancel
the turn at any of those awaits. Once the switch has landed the chat runs the
substitute, so the record the next turn's restore reads must exist; a cancel
before the switch lands leaves the chat on its model with no record.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from chat_test_helpers import _make_state
from test_acp_provider_set_model_effort import _provider
from turn_harness import Raise, ScriptedProvider, TurnContext, TurnScript, run_turn

from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.llm_helpers import (
    TURN_FALLBACK_ATTR,
    FallbackState,
    advance_fallback_candidate,
    probe_fallback_restore,
)
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.wait import await_until

PRIMARY, FALLBACK = "claude-opus-4.7", "claude-sonnet-4.6"

#: Every await of a provider's ``set_model``, and whether the switch has landed there.
AWAIT_POINTS = {
    "switch request": False,
    "after the switch landed": True,
    "effort write": True,
}


class _Gate:
    """Holds the first pass through one await until the test has cancelled the turn.

    The release lets a write that shields itself from the cancel finish at once.
    """

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.used = False

    async def hold(self) -> None:
        if self.used:
            return
        self.used = True
        self.entered.set()
        await self.release.wait()


def _acp_provider_on_primary(gate: _Gate, where: str) -> AcpProvider:
    """The real ``AcpProvider.set_model`` over a client that pauses at *where*."""
    applied: list[tuple[str, str]] = []
    provider = _provider(ACP_BACKEND_CLAUDE, PRIMARY, applied)
    provider._effort_per_model[PRIMARY] = "high"
    client = provider._client
    client._resolved_model_id = PRIMARY
    set_option = client.set_config_option

    async def _set_model(wire: str) -> None:
        if where == "switch request":
            await gate.hold()
        client._model = client._resolved_model_id = wire
        if where == "after the switch landed":
            await gate.hold()

    async def _set_option(config_id: str, value: str) -> None:
        if where == "effort write":
            await gate.hold()
        await set_option(config_id, value)

    client.set_model = _set_model
    client.set_config_option = _set_option
    return provider


async def _cancel_when_held(gate: _Gate, task: asyncio.Task[Any]) -> None:
    await await_until(gate.entered, what="the swap reaching the held await")
    task.cancel()
    gate.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
@pytest.mark.parametrize("where", sorted(AWAIT_POINTS))
async def test_a_cancelled_throttle_walk_leaves_a_marker_the_restore_reads(where: str) -> None:
    gate = _Gate()
    provider = _acp_provider_on_primary(gate, where)
    walk = asyncio.ensure_future(
        advance_fallback_candidate(provider, FallbackState((FALLBACK,)), surface="test")
    )
    await _cancel_when_held(gate, walk)

    landed = AWAIT_POINTS[where]
    assert provider._client._model == (FALLBACK if landed else PRIMARY)
    assert getattr(provider, TURN_FALLBACK_ATTR, None) == ((PRIMARY, FALLBACK) if landed else None)

    await probe_fallback_restore(provider, surface="test")
    assert provider._client._model == PRIMARY
    assert getattr(provider, TURN_FALLBACK_ATTR, None) is None


class _Client:
    """A dashboard session's client that pauses in ``set_model``, after the switch when *landed*."""

    def __init__(self, gate: _Gate, landed: bool, model: str) -> None:
        self._gate = gate
        self._landed = landed
        self.served_model = model
        self._explicit_pick_epoch = 0

    async def set_model(self, target: str) -> None:
        if not self._landed:
            await self._gate.hold()
        self.served_model = target
        if self._landed:
            await self._gate.hold()


def _slot(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return _make_state(tmp_path).get_or_create_slot("s1")


@pytest.mark.asyncio
@pytest.mark.parametrize("landed", [True, False])
async def test_a_cancelled_dashboard_walk_keeps_the_slot_record(
    landed: bool, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.chat_runner import (
        _fallback_swap_for_turn,
        _probe_fallback_restore_for_slot,
    )

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner._agent_fallback_chain", lambda: (FALLBACK,)
    )
    slot = _slot(tmp_path, monkeypatch)
    gate = _Gate()
    client = _Client(gate, landed, PRIMARY)
    await _cancel_when_held(gate, asyncio.ensure_future(_fallback_swap_for_turn(slot, client)))

    assert client.served_model == (FALLBACK if landed else PRIMARY)
    assert slot._active_fallback_model == (FALLBACK if landed else "")
    assert slot._fallback_primary_model == (PRIMARY if landed else "")

    await _probe_fallback_restore_for_slot(slot, client)
    assert client.served_model == PRIMARY
    assert slot._active_fallback_model == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("landed", [True, False])
async def test_a_cancelled_refusal_hop_keeps_the_record_its_restore_reads(
    landed: bool, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.chat_runner import _refusal_fallback_swap, _restore_refusal_fallback
    from kiro_crew.dashboard.chat_utils import effective_session_key

    slot = _slot(tmp_path, monkeypatch)
    gate = _Gate()
    client = _Client(gate, landed, PRIMARY)
    hop = asyncio.ensure_future(
        _refusal_fallback_swap(slot, client, FALLBACK, session_key=effective_session_key(slot))
    )
    await _cancel_when_held(gate, hop)

    assert client.served_model == (FALLBACK if landed else PRIMARY)
    assert slot._refusal_fallback_primary == (PRIMARY if landed else "")
    assert slot._refusal_fallback_candidate == (FALLBACK if landed else "")

    await _restore_refusal_fallback(slot, client)
    assert client.served_model == PRIMARY
    assert slot._refusal_fallback_primary == ""


class _AccessSwapCancelled(ScriptedProvider):
    """A session whose account refuses its model, and whose swap is cancelled.

    *landed* says whether the switch had landed when the cancel reached it.
    """

    landed = True
    _served = PRIMARY

    @property
    def served_model(self) -> str:
        return self._served

    async def set_model(self, model: str) -> None:
        self.record("set_model", model)
        if self.landed:
            self._served = model
        raise asyncio.CancelledError


class _AccessSwapCancelledBeforeLanding(_AccessSwapCancelled):
    landed = False


def _access_rejection(model: str, advertised: list[str]) -> AcpError:
    exc = AcpError(f"Your account does not have access to model '{model}'.", transient=False)
    exc.rejected_model = model  # type: ignore[attr-defined]
    exc.advertised = list(advertised)  # type: ignore[attr-defined]
    return exc


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [_AccessSwapCancelled, _AccessSwapCancelledBeforeLanding])
async def test_a_cancelled_model_access_swap_keeps_the_slot_record(
    provider: type[_AccessSwapCancelled],
) -> None:
    seen: dict[str, Any] = {}

    def _setup(ctx: TurnContext) -> None:
        seen["slot"] = ctx.slot

    await run_turn(
        TurnScript(
            events=[Raise(_access_rejection(PRIMARY, [FALLBACK]))],
            provider=provider,
            setup=_setup,
        )
    )

    slot = seen["slot"]
    assert slot._active_fallback_model == (FALLBACK if provider.landed else "")
    assert slot._fallback_primary_model == (PRIMARY if provider.landed else "")
