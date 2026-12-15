"""Kiro Workflows code runs only on Kiro Agent, and there only with the switch on.

A dashboard turn on another harness builds no workflow router and tells it about no
chat, and a message there that has the shape of a reconnect or observe marker reaches
the model as the person's text, unless the router queued that marker for the chat
before it moved off Kiro Agent: the router answers that one as before. On Kiro Agent
with ``agent.kas_workflows`` off an ordinary turn builds no router either; a marker is
still answered without a prompt there (``test_kas_workflows_reconnect_switch.py``).
Importing the ACP runtime, and the harness check of a turn, load no workflow module.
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


@pytest.mark.parametrize("message", [RECONNECT, OBSERVE], ids=["reconnect", "observe"])
def test_a_marker_shaped_message_no_router_issued_reaches_another_harness_model(message):
    # Given: a workflow router that exists but issued no such token for this chat
    router_mod.get_router()
    # When: the person sends a message shaped like a reconnect or observe marker on
    # a dashboard chat on a harness without Kiro Agent's workflow engine
    record = asyncio.run(run_turn(TurnScript(message=message), slot=SlotSpec()))
    # Then: the model gets it as the person's text
    assert any(message in call.args[0] for call in record.calls("stream"))


def test_a_reconnect_the_router_queued_is_answered_after_the_backend_changed():
    # Given: a reconnect message the router queued for the chat, and the chat's
    # session now on another harness, as after agent.acp_backend changed
    router = router_mod.get_router()
    message = router.prepare_reconnect("chat-1")
    # When: the queued message runs as the chat's turn
    record = asyncio.run(run_turn(TurnScript(message=message, user_row=False), slot=SlotSpec()))
    # Then: the routes' own refusal is the reply, no prompt is sent, and the token is spent
    assert record.calls("stream") == []
    assert [row["content"] for row in record.rows("assistant")] == [
        "Kiro Agent is not the selected agent, so its workflows are unavailable"
    ]
    assert router._reconnects == {}


def test_an_observe_the_router_queued_is_answered_on_a_chat_moved_off_kiro_agent():
    # Given: a run's end observe message the router queued for the chat, whose run
    # still lives in its old Kiro Agent session while the chat moved to another harness
    router = router_mod.get_router()
    message = router.prepare_observe("chat-1", "deploy", "completed", "acp-old-session")
    # When: the queued message runs as the chat's turn, with Kiro Workflows on
    record = asyncio.run(
        run_turn(
            TurnScript(message=message, user_row=False),
            slot=SlotSpec(),
            config={"agent": {"acp_backend": "kas", "kas_workflows": True}},
        )
    )
    # Then: the router's own answer is the reply, and no prompt is sent
    assert record.calls("stream") == []
    assert [row["content"] for row in record.rows("assistant")] == [
        "This chat is not running on Kiro Agent, so there is no Kiro Agent reply to show."
    ]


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


def test_the_harness_check_of_a_turn_on_another_harness_loads_no_workflow_module():
    # Given: a fresh interpreter with the chat turn's code loaded
    # When: a turn on another harness asks whether its session runs on Kiro Agent
    on_kiro_agent, loaded = _probe(
        "import json, sys\n"
        "from types import SimpleNamespace as NS\n"
        "from kiro_crew.dashboard.chat_turn.kas_workflow_turn import _on_kiro_agent\n"
        "before = {m for m in sys.modules if m.startswith('kiro_crew.kas_workflows.')}\n"
        "on = _on_kiro_agent(NS(client=NS(runtime=NS(acp_backend='kiro'), session_id='s1')))\n"
        "after = {m for m in sys.modules if m.startswith('kiro_crew.kas_workflows.')}\n"
        "print(json.dumps([on, sorted(after - before)]))\n"
    )
    # Then: it is not, and the check loaded no Kiro Workflows module
    assert (on_kiro_agent, loaded) == (False, [])
