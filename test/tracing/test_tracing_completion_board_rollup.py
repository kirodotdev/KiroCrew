"""A completion turn on a board still adds its spend to the board's roll-up.

A conductor (or a worker) on a board in ``run`` mode joins its round (its item) trace,
and that round's (item's) outcome marker sums the spend of every turn of the run
(``tracing/work.py``: "an outcome sums the whole run"). A turn that delivers one
finished async sub-agent run joins that run's trace instead (R4,
``tracing/subagents.completion_binding``), and a turn that reports a finished workflow
run joins the workflow's trace (``tracing/workflows.completion_binding``). The join may
move the turn; it must not drop the turn's spend from the board's roll-up, the way a
caller's ``traceparent`` join already keeps it
(``test_a_turn_joining_a_caller_keeps_its_round_rollup``), and the spend is counted once.

Drives the real work-ledger routes, ``trace_binding.bind_turn``, the real sub-agent
pin / bind / delivery calls and the real workflow runner on an isolated data home.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
import work_ledger_projection_helpers as helpers
from work_ledger_projection_helpers import ACCEPTANCE, CONDUCTOR, _record, _report, _Slot

from kiro_crew import crew_mode
from kiro_crew.acp.types import EVENT_COMPLETE, AcpEvent, TurnUsage
from kiro_crew.dashboard import trace_binding
from kiro_crew.tracing import provider, runs, subagents, turns, work
from kiro_crew.tracing import workers as trace_workers
from kiro_crew.tracing import workflows as trace_workflows
from kiro_crew.workflows.runner import WorkflowRunner

_isolated = helpers._isolated
recorded = helpers.recorded

NS = "00112233445566778899aabbccddeeff"
KEY = b"k" * 32
WORKER = "chat-9-worker-a"
RUN_TOOL = "mcp_kirocrew_core_spawn_run"
ONE_CALL = (
    'META = {"name": "triage"}\n'
    "async def workflow(ctx):\n"
    "    ctx.phase('read')\n"
    "    return await ctx.agent('read the issue', label='reader')\n"
)


@pytest.fixture
def spans(monkeypatch):
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider.install_for_testing(provider.new_state(SimpleSpanProcessor(exporter), NS, KEY))
    rows = {CONDUCTOR: {crew_mode.ROOT_FIELD: True}}
    monkeypatch.setattr(trace_binding, "_stamped_row", lambda state, key: rows.get(key, {}))
    exporter.rows = rows
    yield exporter
    turns.reset_for_testing()
    subagents.reset_for_testing()
    trace_workflows.reset_for_testing()
    runs.reset_for_testing()
    work.reset_for_testing()
    trace_workers.reset_for_testing()
    provider.reset_for_testing()


class _Source:
    def __init__(self, slot: str, agent: str) -> None:
        self.session_id = f"unit:{slot}"
        self._session_key = f"dashboard:{slot}"
        self._model = "auto"
        self._resolved_model_id = ""
        self.active_agent = agent


class _Sessions:
    """The one SessionManager call ``pin_origin`` makes: the parent's provider."""

    def get_provider(self, key):
        slot = key.removeprefix("dashboard:")
        return _Source(slot, "kirocrew-worker")


async def _complete(credits: float):
    yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn", usage=TurnUsage(credits=credits))


async def _turn(slot: str, *writes, credits: float) -> str:
    """One dashboard turn on *slot*, bound as ``_run_chat`` binds it; *writes* run inside it."""
    turn_id = uuid.uuid4().hex
    agent = "kirocrew-conductor" if slot == CONDUCTOR else "kirocrew-worker"
    token = await trace_binding.bind_turn(
        SimpleNamespace(), SimpleNamespace(key=slot), turn_id, top=True
    )

    async def events():
        for write in writes:
            await write()
        async for event in _complete(credits):
            yield event

    try:
        async for _ in turns.traced(_Source(slot, agent), events()):
            pass
    finally:
        turns.release_turn_root(token)
    return turn_id


def _ok(result):
    status, body = result
    assert status == 200, body
    return body


def _spawn(slot: str, agent_id: str):
    """An async ``spawn_run`` call inside *slot*'s open turn, admitted the gate's way."""

    async def call():
        unit = f"unit:{slot}"
        turns.tool_started(unit, f"tc-{agent_id}", kind="other", tool_name=RUN_TOOL)
        subagents.pin_origin(agent_id, _Sessions(), f"dashboard:{slot}")
        turns.tool_finished(unit, f"tc-{agent_id}", status="completed")

    return call


async def _child(agent_id: str, credits: float) -> None:
    """The child's run, bound as ``_run_impl`` binds it, in its own task."""
    info = SimpleNamespace(id=agent_id, conversation_key="")

    async def run():
        token = subagents.bind_child(info)
        try:
            src = _Source(f"sub-{agent_id}", "researcher")
            src._session_key = f"subagent:{agent_id}"
            async for _ in turns.traced(src, _complete(credits)):
                pass
        finally:
            turns.release_turn_root(token)

    await asyncio.get_running_loop().create_task(run())


async def _workflow_step(prompt, opts):
    """A workflow step: one traced turn of a provider, then its text."""
    src = SimpleNamespace(
        session_id=f"acp-{prompt}", _session_key="wf:run", _model="auto", _resolved_model_id=""
    )
    async for _ in turns.traced(src, _complete(0.5)):
        pass
    return f"done:{prompt}"


def _turn_span(finished, turn_id):
    (span,) = [
        s
        for s in finished
        if s.name.startswith("invoke_agent") and s.attributes.get("kirocrew.turn_id") == turn_id
    ]
    return span


def _named(finished, name):
    return [s for s in finished if s.name == name]


async def _close_round_one() -> None:
    async def bump():
        _ok(await _record(CONDUCTOR, {"action": "goal", "goal": "g", "round": 2}))

    await _turn(CONDUCTOR, bump, credits=3.0)


@pytest.mark.asyncio
async def test_a_conductor_completion_turn_counts_in_its_round_rollup(spans, recorded):
    _ok(await _record(CONDUCTOR, {"action": "goal", "goal": "g", "round": 1}))
    spawner = await _turn(CONDUCTOR, _spawn(CONDUCTOR, "sa_c"), credits=1.0)
    await _child("sa_c", credits=0.5)
    subagents.note_delivery("q-sa_c", ["sa_c"])
    with subagents.delivered(["q-sa_c"]):
        completion = await _turn(CONDUCTOR, credits=2.0)
    # The completion turn joins the run it delivers, under the turn that spawned it (R4).
    finished = spans.get_finished_spans()
    assert _turn_span(finished, completion).parent.span_id == (
        _turn_span(finished, spawner).context.span_id
    )
    await _close_round_one()
    (closed,) = _named(spans.get_finished_spans(), "conductor_mode outcome closed")
    # Three conductor turns ran in the board's first round, each counted once: 1.0 + 2.0 + 3.0.
    assert closed.attributes["kirocrew.usage.turns_total"] == 3
    assert closed.attributes["kirocrew.usage.credits_total"] == pytest.approx(6.0)


@pytest.mark.asyncio
async def test_a_worker_completion_turn_counts_in_its_items_rollup(spans, recorded):
    _ok(await _record(CONDUCTOR, {"action": "goal", "goal": "g", "round": 1}))
    made: dict[str, str] = {}

    async def create_and_bind():
        body = _ok(
            await _record(CONDUCTOR, {"action": "create", "title": "t", "acceptance": ACCEPTANCE})
        )
        made["id"] = body["item"]["item_id"]
        helpers._SLOTS[WORKER] = _Slot(created_by=CONDUCTOR)
        _ok(
            await _record(
                CONDUCTOR,
                {"action": "bind", "item_id": made["id"], "worker_session_key": WORKER},
            )
        )

    await _turn(CONDUCTOR, create_and_bind, credits=1.0)
    spans.rows[WORKER] = {crew_mode.WORKER_FIELD: CONDUCTOR, crew_mode.DISPATCHER_FIELD: CONDUCTOR}

    await _turn(WORKER, _spawn(WORKER, "sa_w"), credits=2.0)
    await _child("sa_w", credits=0.5)

    async def report():
        _ok(await _report(WORKER, {"status": "done", "summary": "s", "artifacts": {"note": "n"}}))

    # The worker reads its sub-agent's result and reports in that completion turn.
    subagents.note_delivery("q-sa_w", ["sa_w"])
    with subagents.delivered(["q-sa_w"]):
        await _turn(WORKER, report, credits=4.0)
    _ok(await _record(CONDUCTOR, {"action": "verdict", "item_id": made["id"], "verdict": "pass"}))
    _ok(await _record(CONDUCTOR, {"action": "close", "item_id": made["id"], "state": "accepted"}))
    (done,) = _named(spans.get_finished_spans(), "work_item outcome accepted")
    # Two worker turns ran on the item, each counted once: 2.0 + 4.0.
    assert done.attributes["kirocrew.usage.turns_total"] == 2
    assert done.attributes["kirocrew.usage.credits_total"] == pytest.approx(6.0)


@pytest.mark.asyncio
async def test_a_conductor_workflow_completion_turn_counts_in_its_round_rollup(spans, recorded):
    _ok(await _record(CONDUCTOR, {"action": "goal", "goal": "g", "round": 1}))
    await _turn(CONDUCTOR, credits=1.0)
    runner = WorkflowRunner(agent_fn=_workflow_step, audit=lambda *a, **k: None)
    res = await runner.run(
        ONE_CALL, run_id="wf_000201", now="2026-06-18T00:00:00Z", session_key="dashboard:x"
    )
    assert res.ok, res.error
    # As the gateway starts the turn that reports the run: its task copies this context.
    with trace_workflows.delivering("wf_000201"):
        task = asyncio.ensure_future(_turn(CONDUCTOR, credits=2.0))
    completion = await task
    finished = spans.get_finished_spans()
    (anchor,) = _named(finished, "workflow triage")
    assert _turn_span(finished, completion).parent.span_id == anchor.context.span_id
    await _close_round_one()
    finished = spans.get_finished_spans()
    (closed,) = _named(finished, "conductor_mode outcome closed")
    assert closed.attributes["kirocrew.usage.turns_total"] == 3
    assert closed.attributes["kirocrew.usage.credits_total"] == pytest.approx(6.0)
    # The workflow's own outcome closed with its one step; the report turn is not in it.
    (outcome,) = [s for s in finished if s.name.startswith("workflow outcome ")]
    assert outcome.attributes["kirocrew.usage.turns_total"] == 1
    assert outcome.attributes["kirocrew.usage.credits_total"] == pytest.approx(0.5)
