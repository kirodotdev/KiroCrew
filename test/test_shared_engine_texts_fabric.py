"""What a person and a parent agent are told when a shared engine stops.

Pins runtime-ownership.md, "What the notices say": the retry row and a failed sub-agent name
the shared process, a chat alone on its engine keeps main's words, and so does everything
with the switch off.
"""

from __future__ import annotations

import pytest
from turn_harness import Do, Raise, TurnContext, TurnScript, run_turn

from kiro_crew import runtime_death
from kiro_crew.acp.transport_errors import AcpError, AcpProcessDied
from kiro_crew.acp.types import EVENT_COMPLETE, AcpEvent
from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.dashboard.chat_utils import TRANSIENT_NOTICE_META_KEY, TRANSIENT_RETRY_KIND
from kiro_crew.subagent_shared_death_fabric import (
    SHARED_ENGINE_STOPPED_TEXT,
    name_shared_death,
)


@pytest.fixture
def fresh_streaks(monkeypatch) -> None:
    monkeypatch.setattr(runtime_death, "_shared_streaks", {})


def _switch(monkeypatch, on: bool) -> None:
    if on:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)


def _died(tenants: int):
    def announce(ctx: TurnContext) -> None:
        runtime_death.announce(
            ctx.provider, reason="exit", expected=False, leases=tenants, acp_sessions=tenants
        )

    return announce


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "end",
    [
        lambda: Raise(AcpProcessDied("process exited")),
        lambda: Raise(AcpError("process exited")),
        lambda: AcpEvent(kind=EVENT_COMPLETE, stop_reason="error: process exited"),
    ],
    ids=["died", "acp-error", "error-stop"],
)
@pytest.mark.parametrize(
    "on, tenants, shared", [(True, 2, True), (True, 1, False), (False, 2, False)]
)
async def test_rf_row_63_the_retry_row_names_a_shared_restart(
    monkeypatch, fresh_streaks, end, on, tenants, shared
) -> None:
    _switch(monkeypatch, on)
    record = await run_turn(TurnScript(events=[Do(_died(tenants)), end()]))
    [row] = record.rows("error")
    assert row["meta"]["kind"] == TRANSIENT_RETRY_KIND
    assert (row["content"] == gn.GATEWAY_SHARED_RUNTIME_RETRYING_TEXT) is shared
    token = row["meta"][TRANSIENT_NOTICE_META_KEY]
    assert (token == gn.GATEWAY_NOTICE_SHARED_RUNTIME_RETRYING) is shared


def _provider(tenants: int) -> object:
    """The dead runtime itself stands for the provider in front of it."""
    runtime = type("Runtime", (), {})()
    runtime_death.announce(
        runtime, reason="exit", expected=False, leases=tenants, acp_sessions=tenants
    )
    return runtime


def test_rf_row_62_a_sub_agent_names_the_shared_engine_that_stopped() -> None:
    died = AcpProcessDied("process exited")
    text = name_shared_death("AcpProcessDied: process exited", died, _provider(5), budget=4000)
    assert text == f"{SHARED_ENGINE_STOPPED_TEXT} AcpProcessDied: process exited"
    assert len(name_shared_death("x" * 500, died, _provider(5), budget=200)) == 200
    for exc, provider in ((died, _provider(1)), (ValueError("no"), _provider(5)), (died, None)):
        assert name_shared_death("as it was", exc, provider, budget=4000) == "as it was"
