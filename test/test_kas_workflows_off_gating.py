"""Kiro Workflows code runs only on Kiro Agent, and there only with the switch on.

A dashboard turn on another harness builds no workflow router and tells it about no
chat, and a message there that has the shape of a reconnect or observe marker reaches
the model as the person's text. On Kiro Agent with ``agent.kas_workflows`` off an
ordinary turn builds no router either; a marker is still answered without a prompt
there (``test_kas_workflows_reconnect_switch.py``). Importing the ACP runtime loads no
workflow module.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from kas_workflow_helpers import ChatProvider, FakeRuntime
from test_perf_boot_path import _probe
from turn_harness import SlotSpec, TurnScript, run_turn

from kiro_crew.dashboard.chat_runner import _turn_kas_workflows
from kiro_crew.kas_workflows import router as router_mod

#: A reconnect message and an observe message, each with a token no router issued.
RECONNECT = "Reconnect workflow runs (reconnect " + "0" * 32 + ")"
OBSERVE = "[Workflow `deploy` completed] The run ended. (observe " + "0" * 32 + ")"


def test_a_turn_on_another_harness_builds_no_workflow_router():
    # Given: a dashboard chat on a harness without Kiro Agent's workflow engine
    # When: the person sends an ordinary message
    record = asyncio.run(run_turn(TurnScript(message="hello"), slot=SlotSpec()))
    # Then: the message reaches the model, and no workflow router was built
    assert any("hello" in call.args[0] for call in record.calls("stream"))
    assert router_mod._ROUTER is None


@pytest.mark.parametrize("message", [RECONNECT, OBSERVE], ids=["reconnect", "observe"])
def test_a_marker_shaped_message_on_another_harness_reaches_the_model(message):
    # Given: a dashboard chat on a harness without Kiro Agent's workflow engine
    # When: the person sends a message shaped like a reconnect or observe marker
    record = asyncio.run(run_turn(TurnScript(message=message), slot=SlotSpec()))
    # Then: the model gets it as the person's text, and no workflow router was built
    assert any(message in call.args[0] for call in record.calls("stream"))
    assert router_mod._ROUTER is None


@pytest.mark.asyncio
async def test_an_ordinary_turn_on_kiro_agent_with_the_switch_off_builds_no_router():
    # Given: a chat's turn that holds a Kiro Agent session, with Kiro Workflows off
    rows: list[str] = []
    turn = SimpleNamespace(
        client=ChatProvider(FakeRuntime()),
        is_new=False,
        message="hello",
        slot=SimpleNamespace(key="chat-1", append=lambda _role, text, _cls: rows.append(text)),
        state=SimpleNamespace(push_slots_update=lambda: None),
        _kas_observe=False,
    )
    cfg = SimpleNamespace(agent=SimpleNamespace(acp_backend="kas", kas_workflows=False))

    # When: the turn reaches its workflow phase
    flow = await _turn_kas_workflows(turn, cfg, reconnect=False, observes_run_parent=False)

    # Then: the turn goes on, with no row and no workflow router built
    assert flow is None and rows == []
    assert router_mod._ROUTER is None


def test_importing_the_acp_runtime_loads_no_workflow_module():
    # Given: a fresh interpreter
    # When: it imports the ACP runtime, as every harness's session does
    loaded = _probe(
        "import json, sys\n"
        "import kiro_crew.acp.runtime\n"
        "print(json.dumps(sorted(m for m in sys.modules "
        "if m.startswith('kiro_crew.kas_workflows.'))))\n"
    )
    # Then: no Kiro Workflows module came with it
    assert loaded == []
