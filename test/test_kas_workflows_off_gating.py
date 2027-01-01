"""Kiro Workflows code runs only on Kiro Agent, and there only with the switch on.

A dashboard turn on another harness builds no workflow router and tells it about no
chat, and a message there that has the shape of a reconnect or observe marker reaches
the model as the person's text, unless the router sent it: its queue entry carries
``DRAINS_ALONE_META``, or the router started the turn itself. The router answers that
one as before, whatever this process still remembers of its token, also when a recovery
requeued it; a person's edit of its queued text makes it the person's. On Kiro Agent with
``agent.kas_workflows`` off an ordinary turn builds no router either; a marker is still
answered without a prompt there (``test_kas_workflows_reconnect_switch.py``). Importing
the ACP runtime, and the harness check of a turn, load no workflow module.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from kas_workflow_helpers import ChatProvider, FakeRuntime
from test_perf_boot_path import _probe
from turn_harness import SlotSpec, TurnScript, run_turn

from kiro_crew.dashboard.chat_runner import _turn_kas_workflows
from kiro_crew.dashboard.chat_utils import _dequeue_next_message
from kiro_crew.dashboard.chat_utils_injected_rows import DRAINS_ALONE_META
from kiro_crew.dashboard.slot_queue_repository import (
    SlotQueueRepository,
    durable_queue_entries,
    sanitize_restored_queue,
)
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows.router_base import MARKER_TTL_SECS

#: A reconnect message and an observe message, each with a token no router issued.
RECONNECT = "Reconnect workflow runs (reconnect " + "0" * 32 + ")"
OBSERVE = "[Workflow `deploy` completed] The run ended. (observe " + "0" * 32 + ")"

#: Kiro Workflows on, with the chat's session on another harness.
SWITCHED_ON = {"agent": {"acp_backend": "kas", "kas_workflows": True}}

#: The routes' own refusal of a reconnect while Kiro Agent is not the selected agent.
NOT_SELECTED = "Kiro Agent is not the selected agent, so its workflows are unavailable"
RECONNECT_EXPIRED = (
    "That reconnect request has expired or belongs to another chat; nothing was done."
)
RECONNECT_NOT_ON_KIRO_AGENT = (
    "This chat is not running on Kiro Agent, so its workflow runs cannot reconnect."
)
OBSERVE_EXPIRED = (
    "That workflow summary request has expired or belongs to another chat; nothing was read."
)
OBSERVE_NOT_ON_KIRO_AGENT = (
    "This chat is not running on Kiro Agent, so there is no Kiro Agent reply to show."
)


def _drained(message: str, *, restored: bool = False) -> dict:
    """The ``_run_chat`` inputs the queue drain gives the turn of a marker the router queued.

    *restored*: the entry went through a gateway restart, written by the durable
    queue and read back by the next process.
    """
    entry = {"id": "q-marker", "content": message, "kind": "", "meta": {DRAINS_ALONE_META: True}}
    if restored:
        (entry,) = sanitize_restored_queue(durable_queue_entries([entry]))
    return {"_queued_entries": (entry,)}


def _answers(record) -> list[str]:
    return [row["content"] for row in record.rows("assistant")]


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


@pytest.mark.parametrize("kind", ["reconnect", "observe"])
def test_a_persons_text_with_a_token_the_router_issued_reaches_another_harness_model(kind):
    # Given: a reconnect or observe message the router issued for this chat, which the
    # person typed or pasted themselves on a chat on another harness
    router = router_mod.get_router()
    message = (
        router.prepare_reconnect("chat-1")
        if kind == "reconnect"
        else router.prepare_observe("chat-1", "deploy", "completed", "acp-old-session")
    )
    # When: the person sends it, so it reaches the turn with no queue entry of the router's
    record = asyncio.run(run_turn(TurnScript(message=message), slot=SlotSpec()))
    # Then: the model gets it as the person's text
    assert any(message in call.args[0] for call in record.calls("stream"))


def test_a_reconnect_the_router_queued_is_answered_after_the_backend_changed():
    # Given: a reconnect message the router queued for the chat, and the chat's
    # session now on another harness, as after agent.acp_backend changed
    router = router_mod.get_router()
    message = router.prepare_reconnect("chat-1")
    # When: the queued message runs as the chat's turn
    record = asyncio.run(
        run_turn(
            TurnScript(message=message, user_row=False, run_kwargs=_drained(message)),
            slot=SlotSpec(),
        )
    )
    # Then: the routes' own refusal is the reply, no prompt is sent, and the token is spent
    assert record.calls("stream") == []
    assert _answers(record) == [NOT_SELECTED]
    assert router._reconnects == {}


def test_a_reconnect_restored_after_a_restart_is_answered_on_a_chat_moved_off_kiro_agent(
    monkeypatch,
):
    # Given: a reconnect entry the router queued, written to disk and read back by the
    # next gateway process, whose fresh router holds no token
    message = router_mod.get_router().prepare_reconnect("chat-1")
    monkeypatch.setattr(router_mod, "_ROUTER", None)
    router_mod.get_router()
    # When: the restored entry runs as the turn of a chat now on another harness
    record = asyncio.run(
        run_turn(
            TurnScript(
                message=message, user_row=False, run_kwargs=_drained(message, restored=True)
            ),
            slot=SlotSpec(),
        )
    )
    # Then: the routes' own refusal is the reply, and no prompt is sent
    assert record.calls("stream") == []
    assert _answers(record) == [NOT_SELECTED]


def test_a_reconnect_whose_token_the_ttl_prune_removed_is_answered_with_the_routers_row():
    # Given: a reconnect queued behind a long turn, whose token a later reconnect for
    # another chat pruned once it was older than the marker lifetime
    router = router_mod.get_router()
    message = router.prepare_reconnect("chat-1")
    start = router._clock()
    router._clock = lambda: start + MARKER_TTL_SECS + 1
    router.prepare_reconnect("chat-2")
    # When: it runs as the turn of a chat now on another harness, with Kiro Workflows on
    record = asyncio.run(
        run_turn(
            TurnScript(message=message, user_row=False, run_kwargs=_drained(message)),
            slot=SlotSpec(),
            config=SWITCHED_ON,
        )
    )
    # Then: the router's expired row is the reply, and no prompt is sent
    assert record.calls("stream") == []
    assert _answers(record) == [RECONNECT_EXPIRED]


@pytest.mark.parametrize(
    ("restored", "answer"),
    [(False, RECONNECT_NOT_ON_KIRO_AGENT), (True, RECONNECT_EXPIRED)],
    ids=["token-live", "after-restart"],
)
def test_a_queued_reconnect_on_another_harness_with_the_switch_on_gets_the_routers_row(
    monkeypatch, restored, answer
):
    # Given: a reconnect the router queued for the chat, with Kiro Workflows on; after
    # a restart no router exists yet when the restored entry runs
    message = router_mod.get_router().prepare_reconnect("chat-1")
    if restored:
        monkeypatch.setattr(router_mod, "_ROUTER", None)
    # When: it runs as the turn of a chat now on another harness
    record = asyncio.run(
        run_turn(
            TurnScript(
                message=message, user_row=False, run_kwargs=_drained(message, restored=restored)
            ),
            slot=SlotSpec(),
            config=SWITCHED_ON,
        )
    )
    # Then: the router answers it, and no prompt is sent
    assert record.calls("stream") == []
    assert _answers(record) == [answer]


def test_an_observe_the_router_queued_is_answered_on_a_chat_moved_off_kiro_agent():
    # Given: a run's end observe message the router queued for the chat, whose run
    # still lives in its old Kiro Agent session while the chat moved to another harness
    router = router_mod.get_router()
    message = router.prepare_observe("chat-1", "deploy", "completed", "acp-old-session")
    # When: the queued message runs as the chat's turn, with Kiro Workflows on
    record = asyncio.run(
        run_turn(
            TurnScript(message=message, user_row=False, run_kwargs=_drained(message)),
            slot=SlotSpec(),
            config=SWITCHED_ON,
        )
    )
    # Then: the router's own answer is the reply, and no prompt is sent
    assert record.calls("stream") == []
    assert _answers(record) == [OBSERVE_NOT_ON_KIRO_AGENT]


def test_an_observe_entry_past_its_lifetime_is_answered_with_the_routers_row():
    # Given: a run's end observe message the router queued, which waited past the
    # marker lifetime, so the router dropped its token
    router = router_mod.get_router()
    message = router.prepare_observe("chat-1", "deploy", "completed", "acp-old-session")
    start = router._clock()
    router._clock = lambda: start + MARKER_TTL_SECS + 1
    # When: it runs as the turn of a chat now on another harness, with Kiro Workflows on
    record = asyncio.run(
        run_turn(
            TurnScript(message=message, user_row=False, run_kwargs=_drained(message)),
            slot=SlotSpec(),
            config=SWITCHED_ON,
        )
    )
    # Then: the router's expired row is the reply, and no prompt is sent
    assert record.calls("stream") == []
    assert _answers(record) == [OBSERVE_EXPIRED]


@pytest.mark.parametrize("sender", ["queued", "started"])
def test_a_marker_requeued_by_its_turns_recovery_is_still_the_routers(sender):
    # Given: a reconnect the router queued, or started on an idle chat, for a chat now on
    # another harness, whose session claim fails because that harness's process died
    from kiro_crew.acp.transport_errors import AcpProcessDied

    message = router_mod.get_router().prepare_reconnect("chat-1")
    marked = _drained(message) if sender == "queued" else {"_router_marker": True}
    first = asyncio.run(
        run_turn(
            TurnScript(
                message=message,
                user_row=False,
                run_kwargs=marked,
                allocation_error=AcpProcessDied("runtime died"),
            ),
            slot=SlotSpec(),
            config=SWITCHED_ON,
        )
    )
    [retry] = first.successors
    entries = retry.kwargs["_queued_entries"]
    # When: the entry the recovery queued drains as the chat's next turn
    record = asyncio.run(
        run_turn(
            TurnScript(
                message=entries[0]["content"],
                user_row=False,
                run_kwargs={"_queued_entries": entries},
            ),
            slot=SlotSpec(),
            config=SWITCHED_ON,
        )
    )
    # Then: no attempt sends a prompt, and the router answers the retry
    assert first.calls("stream") == [] and record.calls("stream") == []
    assert _answers(record) == [RECONNECT_NOT_ON_KIRO_AGENT]


def test_a_persons_edit_of_the_routers_queued_marker_reaches_the_model():
    # Given: a reconnect the router queued for a chat now on another harness, whose text a
    # person replaced in the queue with another reconnect message they pasted
    router = router_mod.get_router()
    pasted = router.prepare_reconnect("chat-1")
    (queued,) = _drained(router.prepare_reconnect("chat-1"))["_queued_entries"]
    owner = SimpleNamespace(_queue=[queued])
    assert SlotQueueRepository().queue_edit_by_id(
        owner, "q-marker", pasted, directive_user_origin=True
    )
    [entry] = owner._queue
    # When: the edited entry drains as the chat's turn, with Kiro Workflows on
    record = asyncio.run(
        run_turn(
            TurnScript(
                message=pasted,
                user_row=False,
                run_kwargs={"_queued_entries": (entry,), "_directive_user_origin": True},
            ),
            slot=SlotSpec(),
            config=SWITCHED_ON,
        )
    )
    # Then: the entry still drains alone and counts as edited, and the model gets the text
    assert entry["meta"][DRAINS_ALONE_META] is True and entry["edit_rev"] == 1
    assert any(pasted in call.args[0] for call in record.calls("stream"))


def test_a_persons_edit_of_the_routers_queued_entry_still_drains_alone():
    # Given: a Kiro Agent chat with Kiro Workflows on and queued messages set to merge,
    # whose queue holds a reconnect the router queued, which a person then edited,
    # and the person's next message behind it
    router = router_mod.get_router()
    (queued,) = _drained(router.prepare_reconnect("chat-1"))["_queued_entries"]
    following = {
        "id": "q-next",
        "content": "and the tests",
        "kind": "",
        "meta": {},
        "_directive_user_origin": True,
    }
    queue = [queued, following]
    slot = SimpleNamespace(_queue=queue, queue_pop=queue.pop)
    assert SlotQueueRepository().queue_edit_by_id(
        slot, "q-marker", router.prepare_reconnect("chat-1"), directive_user_origin=True
    )
    # When: the chat drains its queue
    turns = []
    while slot._queue:
        _text, consumed = _dequeue_next_message(slot, merge_enabled=True)
        turns.append([entry["id"] for entry in consumed])
    # Then: the edited entry is a turn of its own, merged with nothing
    assert turns == [["q-marker"], ["q-next"]]


@pytest.mark.parametrize(
    ("sender", "answer"),
    [("reconnect", RECONNECT_NOT_ON_KIRO_AGENT), ("observe", OBSERVE_NOT_ON_KIRO_AGENT)],
)
def test_a_marker_the_router_starts_on_an_idle_chat_off_kiro_agent_is_answered(
    monkeypatch, sender, answer
):
    # Given: the router's own sender, starting its marker at once on an idle chat
    from kiro_crew.dashboard.handlers import kas_workflows as kas_handlers

    router = router_mod.get_router()
    inputs: list[dict] = []

    async def _inputs(_state, _slot, _message, **kwargs):
        inputs.append(kwargs)

    # The sender hands the chat's slot the runner it starts, with the inputs it gives it.
    monkeypatch.setattr("kiro_crew.dashboard.chat._run_chat", _inputs)
    started: list[tuple[str, object]] = []
    slot = SimpleNamespace(
        key="chat-1",
        running=False,
        window_pending=False,
        enqueue_or_run_prompt=lambda prompt, run, _state, **_kw: started.append((prompt, run)),
    )
    state = SimpleNamespace(get_slot=lambda _key: slot, push_slots_update=lambda: None)
    if sender == "reconnect":
        asyncio.run(kas_handlers._send_reconnect(state, router, "chat-1"))
    else:
        message = router.prepare_observe("chat-1", "deploy", "completed", "acp-old-session")
        kas_handlers.observe_turn_starter(state)("chat-1", message)
    [(message, run)] = started
    asyncio.run(run(state, slot, message))
    # When: the turn it started runs on a chat now on another harness, with Kiro Workflows on
    record = asyncio.run(
        run_turn(
            TurnScript(message=message, user_row=False, run_kwargs=inputs[0]),
            slot=SlotSpec(),
            config=SWITCHED_ON,
        )
    )
    # Then: the router answers it, and no prompt is sent
    assert record.calls("stream") == []
    assert _answers(record) == [answer]


@pytest.mark.asyncio
async def test_an_ordinary_turn_on_kiro_agent_with_the_switch_off_builds_no_router():
    # Given: a chat's turn that holds a Kiro Agent session, with Kiro Workflows off
    rows: list[str] = []
    turn = _kiro_agent_turn(FakeRuntime(), rows)
    cfg = SimpleNamespace(agent=SimpleNamespace(acp_backend="kas", kas_workflows=False))

    # When: the turn reaches its workflow phase
    flow = await _turn_kas_workflows(turn, cfg, reconnect=False, observes_run_parent=False)

    # Then: the turn goes on, with no row and no workflow router built
    assert flow is None and rows == []
    assert router_mod._ROUTER is None


def _kiro_agent_turn(runtime: FakeRuntime, rows: list[str]) -> SimpleNamespace:
    """A chat-1 turn that holds the Kiro Agent session ``acp-parent`` on *runtime*."""
    return SimpleNamespace(
        client=ChatProvider(runtime),
        is_new=True,
        message="hello",
        slot=SimpleNamespace(
            key="chat-1",
            agent="",
            _app=None,
            linked_session_key="",
            append=lambda _role, text, _cls: rows.append(text),
        ),
        state=SimpleNamespace(push_slots_update=lambda: None),
        _kas_observe=False,
        _directive_self_wake=False,
        session_key="dashboard:chat-1",
    )


async def _session_started_with_switch(monkeypatch, on: bool) -> None:
    """Start chat-1's Kiro Agent session with the switch read *on* or off at that moment."""
    from kiro_crew.kas_workflows import chat as kas_chat

    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: on)
    assert await kas_chat.wants_workflows("dashboard:chat-1") is on
    # The router builds in these tests, so the start sends what the switch asked for,
    # and records ``acp-parent`` once Kiro Agent accepted it with the tools.
    if on:
        kas_chat.note_workflow_chat("dashboard:chat-1", "acp-parent")


def _step_asks(runtime: FakeRuntime) -> bool:
    """Whether a step's permission request, from a run chat-1's model started, is held for a person.

    A request the router does not claim is refused by the reader loop.
    """
    from kiro_crew.kas_workflows import wire

    sink = router_mod.get_router().sink_for(runtime)
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w1", "workflowName": "x", "parentSessionId": "acp-parent"},
    )
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w1", "nodeId": "a", "type": "step", "sessionId": "step-1"},
    )
    return sink.claims_step_request("step-1", "session/request_permission")


@pytest.mark.asyncio
async def test_a_switch_turned_on_after_admission_still_shows_a_steps_permission_request(
    monkeypatch,
):
    # Given: a cold Kiro Agent chat whose turn read Kiro Workflows off at admission, and
    # whose session then started after the owner turned it on, so it has the workflow tools
    runtime = FakeRuntime()
    await _session_started_with_switch(monkeypatch, on=True)
    off = SimpleNamespace(agent=SimpleNamespace(acp_backend="kas", kas_workflows=False))

    # When: the turn reaches its workflow phase, and a run its model starts has a step ask
    flow = await _turn_kas_workflows(
        _kiro_agent_turn(runtime, []), off, reconnect=False, observes_run_parent=False
    )

    # Then: the step's permission request is held for the person, not refused
    assert flow is None
    assert _step_asks(runtime)


@pytest.mark.asyncio
async def test_a_session_started_with_workflows_still_sends_a_steps_ask_here_after_the_switch_off(
    monkeypatch,
):
    # Given: a Kiro Agent chat whose session started with Kiro Workflows on, so it has the
    # workflow tools, after which the owner turned the switch off while the gateway ran
    from kiro_crew.kas_workflows import chat as kas_chat

    runtime = FakeRuntime()
    await _session_started_with_switch(monkeypatch, on=True)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: False)
    off = SimpleNamespace(agent=SimpleNamespace(acp_backend="kas", kas_workflows=False))
    turn = _kiro_agent_turn(runtime, [])
    turn.is_new = False

    # When: the chat's next turn reaches its workflow phase, and a run its model starts
    # has a step ask
    flow = await _turn_kas_workflows(turn, off, reconnect=False, observes_run_parent=False)

    # Then: the workflow router takes the step's permission request, to refuse it unasked
    assert flow is None
    assert _step_asks(runtime)


@pytest.mark.asyncio
async def test_a_linked_result_tab_whose_session_got_the_tools_judges_a_steps_ask_by_its_mode(
    monkeypatch,
):
    # Given: a result tab linked to chat-1's dashboard session, whose turn read Kiro
    # Workflows off at admission, and whose fresh Kiro Agent session then started under
    # chat-1's key after the owner turned it on, so it has the workflow tools
    runtime = FakeRuntime()
    await _session_started_with_switch(monkeypatch, on=True)
    off = SimpleNamespace(agent=SimpleNamespace(acp_backend="kas", kas_workflows=False))
    turn = _kiro_agent_turn(runtime, [])
    turn.slot.key = "result-tab-1"
    turn.slot.linked_session_key = "dashboard:chat-1"

    # When: the tab's turn reaches its workflow phase, and a run its model starts has a
    # step ask
    flow = await _turn_kas_workflows(turn, off, reconnect=False, observes_run_parent=False)

    # Then: the step's permission request is claimed, to be judged under the tab's
    # approval mode, not refused
    assert flow is None
    assert _step_asks(runtime)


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
