"""A cancelled turn during Crew's restore to the primary keeps the primary's effort.

Crew's throttle and refusal restore (``probe_fallback_restore``) switches a
session back to its primary through ``AcpProvider.set_model``, which re-applies
the chat's effort after the switch. A Stop or a bounded wait can cancel the turn
at any await of that restore. Wherever it lands, the next prompt must run on the
primary at the chat's configured effort: a cancel before the switch lands leaves
the fallback record for the next turn's restore, and one after it lets the
effort write finish before the cancel goes on.
"""

from __future__ import annotations

import asyncio

import pytest
from test_acp_provider_set_model_effort import _provider

from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, effort_config_option_id
from kiro_crew.llm_helpers import TURN_FALLBACK_ATTR, probe_fallback_restore
from kiro_crew.providers import acp_model_effort
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.wait import async_wait_until, await_until

PRIMARY, FALLBACK = "claude-opus-4.7", "claude-sonnet-4.6"
PRIMARY_EFFORT = (effort_config_option_id(ACP_BACKEND_CLAUDE), "high")


class _Gate:
    """Holds the first pass through one await of the restore until released."""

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


def _on_its_fallback(
    applied: list[tuple[str, str]], gate: _Gate, where: str, *, hung_effort: bool = False
) -> AcpProvider:
    """A session Crew moved from PRIMARY to FALLBACK, with *gate* at *where*.

    *hung_effort* makes the effort write wait forever, as a backend that never answers.
    """
    provider = _provider(ACP_BACKEND_CLAUDE, FALLBACK, applied)
    provider._effort_per_model[PRIMARY] = "high"
    setattr(provider, TURN_FALLBACK_ATTR, (PRIMARY, FALLBACK))
    client = provider._client
    client._resolved_model_id = FALLBACK
    set_option = client.set_config_option

    async def _set_model(wire: str) -> None:
        if where == "switch request":
            await gate.hold()
        applied.append(("model", wire))
        client._model = client._resolved_model_id = wire
        if where == "after the switch landed":
            # The client's own work after the model is recorded (the settings re-seed).
            await gate.hold()

    async def _set_option(config_id: str, value: str) -> None:
        if where == "effort write":
            await gate.hold()
        if hung_effort:
            await asyncio.Event().wait()
        await set_option(config_id, value)

    client.set_model = _set_model
    client.set_config_option = _set_option
    return provider


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["switch request", "after the switch landed", "effort write"])
async def test_the_next_prompt_runs_the_primary_at_its_effort_after_a_cancelled_restore(
    where: str,
) -> None:
    applied: list[tuple[str, str]] = []
    gate = _Gate()
    provider = _on_its_fallback(applied, gate, where)

    restore = asyncio.ensure_future(probe_fallback_restore(provider))
    await await_until(gate.entered, what=f"the restore's {where}")
    restore.cancel()
    gate.release.set()
    with pytest.raises(asyncio.CancelledError):
        await restore
    # The next turn starts with the same restore probe.
    await probe_fallback_restore(provider)

    assert provider._client._model == PRIMARY
    assert applied[-2:] == [("model", PRIMARY), PRIMARY_EFFORT]
    assert getattr(provider, TURN_FALLBACK_ATTR) is None


def _effort_writes_running() -> list[asyncio.Task[object]]:
    return [
        task
        for task in asyncio.all_tasks()
        if getattr(task.get_coro(), "__name__", "") == "_reapply_effort_after_switch"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["after the switch landed", "effort write"])
async def test_a_cancel_waits_for_a_hung_effort_write_only_so_long(
    where: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(acp_model_effort, "_EFFORT_WRITE_CANCEL_WAIT_SECS", 0.0)
    applied: list[tuple[str, str]] = []
    gate = _Gate()
    provider = _on_its_fallback(applied, gate, where, hung_effort=True)

    restore = asyncio.ensure_future(probe_fallback_restore(provider))
    await await_until(gate.entered, what=f"the restore's {where}")
    restore.cancel()
    gate.release.set()
    with pytest.raises(asyncio.CancelledError):
        await restore

    # The wait ran out, so the cancel went on and took the write with it: a write
    # left running would read the session's replies beside the next prompt.
    await async_wait_until(lambda: not _effort_writes_running(), describe=_effort_writes_running)
    assert applied == [("model", PRIMARY)]
