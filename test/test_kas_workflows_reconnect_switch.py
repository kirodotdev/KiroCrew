"""A reconnect message that waited in a busy chat's queue does nothing once Kiro Workflows is off.

The routes refuse a reconnect and a resume while ``agent.kas_workflows`` is off
(``handlers.kas_workflows._refusal``). The route queues its reconnect message behind
the chat's running turn; when the switch goes off before the queue drains, the
message's turn spends its token and answers with the routes' own refusal, and
reattaches, resumes and prompts nothing.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from kas_workflow_helpers import FakeRuntime
from test_kas_workflows_router import _launched, _loaded, _Provider

from kiro_crew.dashboard.chat_runner import _Flow, _turn_kas_workflows
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import wire
from kiro_crew.kas_workflows.router import STALE_RUNNING_PAUSE_REASON


@pytest.mark.parametrize("switch", [True, False], ids=["switch-on", "switch-off"])
@pytest.mark.asyncio
async def test_a_queued_reconnect_reattaches_only_while_kas_workflows_is_on(
    tmp_path, monkeypatch, switch
):
    router, chat_rt, _sink = await _launched(tmp_path)  # run w1 in chat-1
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    chat_rt.alive = False  # the process that drove it is gone
    message = router.prepare_reconnect("chat-1")  # the route queued it behind a turn
    new_rt = FakeRuntime()
    new_rt.answers[wire.METHOD_LOAD] = _loaded("paused", STALE_RUNNING_PAUSE_REASON)
    rows: list[str] = []
    slot = SimpleNamespace(key="chat-1", append=lambda _role, text, _cls: rows.append(text))
    turn = SimpleNamespace(
        client=_Provider(new_rt),
        is_new=False,
        message=message,
        slot=slot,
        state=SimpleNamespace(push_slots_update=lambda: None),
        _kas_observe=False,
    )
    cfg = SimpleNamespace(agent=SimpleNamespace(acp_backend="kas", kas_workflows=switch))

    # The queue drains: the message's turn holds the chat's session now.
    flow = await _turn_kas_workflows(turn, cfg, reconnect=True, observes_run_parent=False)

    assert flow is _Flow.END, "no prompt goes to the model either way"
    assert router._reconnects == {}, "the message's token is spent"
    if switch:
        assert [m for m, _ in new_rt.calls] == [wire.METHOD_LOAD, wire.METHOD_RESUME]
        assert "resuming" in rows[0]
    else:
        assert new_rt.calls == [], "nothing is loaded or resumed"
        assert rows == [
            "Kiro Workflows is turned off. Until it is on again, you can only stop a run"
        ]
