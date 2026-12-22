"""GATES D1–D5 — KiroCrew-native ctx primitives wired through the runner.

D1 ctx.cron, D2 ctx.nudge, D3 ctx.memory/ctx.learn, D4 ctx.approve,
D5 ctx.send_slack/ctx.send_message. Each delegates to an injected port (the real
CronSDK/AutoNudgeService/MemoryStore/LessonStore/approval/messaging wiring is the
gateway's job; here we assert the ctx surface calls the port with the right args).
A primitive with no port wired raises a clear RuntimeError (not NotImplementedError).

All against stubs — no real service, no network, no kiro-cli.
See ``docs/system-specs/modules/workflows.md`` and GATES.md (D1–D5).
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest

from kiro_crew.workflows.runner import WorkflowRunner

pytestmark = pytest.mark.asyncio

NOW = "2026-06-18T00:00:00Z"


async def _echo(prompt: str, opts: dict):
    return f"echo:{prompt}"


def _runner(ports: dict, **kwargs) -> WorkflowRunner:
    return WorkflowRunner(agent_fn=_echo, ports=ports, audit=lambda *a, **k: None, **kwargs)


# D1 — ctx.cron


async def test_d1_cron_port_invoked() -> None:
    class CronStub:
        def __init__(self):
            self.calls = []

        def ensure(self, name, *, cron_expr, workflow, **kw):
            self.calls.append((name, cron_expr, workflow))

    cron = CronStub()
    script = (
        'META = {"name": "c"}\n'
        "async def workflow(ctx):\n"
        "    ctx.cron.ensure('daily', cron_expr='0 9 * * *', workflow='ticket-triage')\n"
        "    return 'ok'\n"
    )
    res = await _runner({"cron": cron}).run(script, run_id="wf_cron", now=NOW)
    assert res.ok, res.error
    assert cron.calls == [("daily", "0 9 * * *", "ticket-triage")]


# D2 — ctx.nudge


async def test_d2_nudge_port_invoked() -> None:
    seen = {}

    def nudge_fn(*, session_key, idle_secs, message, max_cycles, notify=None):
        seen.update(
            session_key=session_key,
            idle_secs=idle_secs,
            message=message,
            max_cycles=max_cycles,
            has_notify=notify is not None,
        )

    script = (
        'META = {"name": "n"}\n'
        "async def workflow(ctx):\n"
        "    ctx.nudge(idle_secs=120, message='still there?')\n"
        "    return 'ok'\n"
    )
    res = await _runner({"nudge": nudge_fn}).run(
        script, run_id="wf_n", now=NOW, session_key="dashboard:chat-1-9"
    )
    assert res.ok, res.error
    # The run's originating session_key is threaded through to the port, along
    # with a notify emitter so outcomes surface in the run event stream.
    assert seen == {
        "session_key": "dashboard:chat-1-9",
        "idle_secs": 120,
        "message": "still there?",
        "max_cycles": 0,
        "has_notify": True,
    }


# D3 — ctx.memory / ctx.learn (cross-run state)


async def test_d3_memory_get_set_and_learn() -> None:
    class MemStub:
        def __init__(self):
            self.store = {"seen": [1, 2]}

        def get(self, key, default=None):
            return self.store.get(key, default)

        def set(self, key, value):
            self.store[key] = value

    class LearnStub:
        def __init__(self):
            self.added = []

        def add(self, rule, scope="workspace"):
            self.added.append((rule, scope))

    mem, learn = MemStub(), LearnStub()
    script = (
        'META = {"name": "m"}\n'
        "async def workflow(ctx):\n"
        "    prev = ctx.memory.get('seen', default=[])\n"
        "    ctx.memory.set('seen', prev + [3])\n"
        "    ctx.learn.add('downweight noisy finder X')\n"
        "    return prev\n"
    )
    res = await _runner({"memory": mem, "learn": learn}).run(script, run_id="wf_m", now=NOW)
    assert res.ok, res.error
    assert res.result == [1, 2]
    assert mem.store["seen"] == [1, 2, 3]  # persisted across the run
    assert learn.added == [("downweight noisy finder X", "workspace")]


# D4 — ctx.approve (human-in-the-loop gate)


async def test_d4_approve_resolves_decision() -> None:
    async def approve_fn(prompt: str) -> bool:
        return "ship" in prompt

    script = (
        'META = {"name": "a"}\n'
        "async def workflow(ctx):\n"
        "    yes = await ctx.approve('ship it?')\n"
        "    no = await ctx.approve('delete everything?')\n"
        "    return [yes, no]\n"
    )
    res = await _runner({"approve": approve_fn}).run(script, run_id="wf_a", now=NOW)
    assert res.ok, res.error
    assert res.result == [True, False]


async def test_d4_approve_emits_a_correlated_request_event() -> None:
    seen = []

    async def approve_fn(prompt: str, approval_id: str) -> bool:
        seen.append((prompt, approval_id))
        return True

    script = (
        'META = {"name": "a"}\n'
        "async def workflow(ctx):\n"
        "    return await ctx.approve('ship it?')\n"
    )
    res = await _runner({"approve": approve_fn}).run(script, run_id="wf_b", now=NOW)
    assert res.ok, res.error
    assert res.result is True
    requests = [e for e in res.events if e.type == "approval_requested"]
    assert len(requests) == 1
    assert requests[0].data == {
        "prompt": "ship it?",
        "approval_id": seen[0][1],
    }
    assert seen[0][0] == "ship it?"
    assert seen[0][1].startswith("wf:wf_b:approval:")


async def test_d4_approve_caps_the_wait_below_the_run_ceiling() -> None:
    seen = {}

    async def approve_fn(prompt: str, approval_id: str, timeout_secs: int) -> bool:
        seen["timeout_secs"] = timeout_secs
        seen["prompt"] = prompt
        return True

    script = (
        'META = {"name": "a"}\n'
        "async def workflow(ctx):\n"
        "    return await ctx.approve('x' * 5000)\n"
    )
    res = await _runner({"approve": approve_fn}).run(script, run_id="wf_c", now=NOW)
    assert res.ok, res.error
    assert 0 < seen["timeout_secs"] < 3600
    assert len(seen["prompt"]) == 4001
    assert seen["prompt"].endswith("…")


async def test_d4_refused_approve_yields_and_caps_request_events() -> None:
    async def approve_fn(prompt: str) -> bool:
        return False

    script = (
        'META = {"name": "a"}\n'
        "async def workflow(ctx):\n"
        "    for _ in range(100):\n"
        "        if await ctx.approve('again?'):\n"
        "            return True\n"
        "    return False\n"
    )
    turns = 0

    async def ticker() -> None:
        nonlocal turns
        while True:
            turns += 1
            await asyncio.sleep(0)

    tick = asyncio.ensure_future(ticker())
    try:
        res = await _runner({"approve": approve_fn}).run(script, run_id="wf_refused", now=NOW)
    finally:
        tick.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await tick

    assert res.ok, res.error
    assert res.result is False
    # The retry loop is bounded by its own counter, so a healthy run finishes.
    # Each refusal yields one loop turn, so the side task is not starved.
    assert turns >= 50, turns
    requests = [e for e in res.events if e.type == "approval_requested"]
    assert len(requests) == 20
    assert any(
        "further refused approval requests" in str(e.data.get("message", ""))
        for e in res.events
        if e.type == "log"
    )


async def test_d4_approval_after_the_refusal_cap_is_still_recorded() -> None:
    calls = 0

    async def approve_fn(prompt: str) -> bool:
        nonlocal calls
        calls += 1
        return calls > 20

    script = (
        'META = {"name": "a"}\n'
        "async def workflow(ctx):\n"
        "    for _ in range(25):\n"
        "        if await ctx.approve('again?'):\n"
        "            return True\n"
        "    return False\n"
    )
    res = await _runner({"approve": approve_fn}).run(
        script, run_id="wf_admitted_after_cap", now=NOW
    )
    assert res.ok, res.error
    assert res.result is True
    requests = [e for e in res.events if e.type == "approval_requested"]
    assert len(requests) == 21
    assert requests[-1].data["approval_id"].endswith(":21")


async def test_d4_parallel_approvals_share_one_cap_notice_without_duplicate_events() -> None:
    first_gate = asyncio.Event()
    later_gate = asyncio.Event()
    first_entered = 0
    later_entered = 0

    async def approve_fn(prompt: str) -> bool:
        nonlocal first_entered, later_entered
        if prompt == "first":
            first_entered += 1
            if first_entered == 20:
                first_gate.set()
            await first_gate.wait()
            return False
        later_entered += 1
        if later_entered == 3:
            later_gate.set()
        await later_gate.wait()
        return prompt == "admit"

    script = (
        'META = {"name": "a"}\n'
        "async def workflow(ctx):\n"
        "    first = await ctx.parallel([lambda: ctx.approve('first') for _ in range(20)])\n"
        "    later = await ctx.parallel([\n"
        "        lambda: ctx.approve('refused'),\n"
        "        lambda: ctx.approve('admit'),\n"
        "        lambda: ctx.approve('refused'),\n"
        "    ])\n"
        "    return [first, later]\n"
    )
    res = await _runner({"approve": approve_fn}).run(script, run_id="wf_parallel_approval", now=NOW)
    assert res.ok, res.error
    assert res.result == [[False] * 20, [False, True, False]]

    requests = [e for e in res.events if e.type == "approval_requested"]
    approval_ids = [e.data["approval_id"] for e in requests]
    # Only the first wave and the later approved call are recorded. The approved
    # call already had its card, so it must not gain a second request event.
    assert len(requests) == 21
    assert len(set(approval_ids)) == 21
    assert requests[-1].data == {
        "prompt": "admit",
        "approval_id": "wf:wf_parallel_approval:approval:22",
    }
    cap_logs = [
        e
        for e in res.events
        if e.type == "log" and "further refused approval requests" in str(e.data.get("message", ""))
    ]
    assert len(cap_logs) == 1


async def test_d4_refused_approve_loop_can_be_cancelled() -> None:
    started = asyncio.Event()

    async def approve_fn(prompt: str) -> bool:
        started.set()
        return False

    script = (
        'META = {"name": "a"}\n'
        "async def workflow(ctx):\n"
        "    while True:\n"
        "        await ctx.approve('again?')\n"
    )
    runner = _runner({"approve": approve_fn}, timeout_secs=3600)
    task = asyncio.ensure_future(runner.run(script, run_id="wf_cancel_refused", now=NOW))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    res = await task
    assert res.ok is False
    assert res.error == "cancelled"
    assert res.events[-1].type == "run_cancelled"


async def test_d4_refused_approve_loop_ends_at_the_ceiling() -> None:
    async def approve_fn(prompt: str) -> bool:
        return False

    script = (
        'META = {"name": "a"}\n'
        "async def workflow(ctx):\n"
        "    while True:\n"
        "        await ctx.approve('again?')\n"
    )
    runner = _runner({"approve": approve_fn}, timeout_secs=0.05)
    res = await asyncio.wait_for(
        runner.run(script, run_id="wf_refused_ceiling", now=NOW), timeout=2
    )
    assert res.ok is False
    assert res.error == "timeout"
    assert res.events[-1].type == "run_failed"
    assert res.events[-1].data["where"] == "ceiling"


# D5 — ctx.send_slack / ctx.send_message


async def test_d5_send_slack_and_message() -> None:
    sent = []

    async def slack_fn(target, text):
        sent.append(("slack", target, text))

    async def msg_fn(channel, text):
        sent.append(("msg", channel, text))

    script = (
        'META = {"name": "s"}\n'
        "async def workflow(ctx):\n"
        "    await ctx.send_slack(ctx.owner_dm, 'digest')\n"
        "    await ctx.send_message('C123', 'hi')\n"
        "    return 'ok'\n"
    )
    res = await _runner({"send_slack": slack_fn, "send_message": msg_fn}).run(
        script, run_id="wf_s", now=NOW, owner_dm="U_OWNER"
    )
    assert res.ok, res.error
    assert sent == [("slack", "U_OWNER", "digest"), ("msg", "C123", "hi")]


# Unwired ports → clear RuntimeError (run_failed, not a crash)


async def test_unwired_primitive_fails_cleanly() -> None:
    script = (
        'META = {"name": "x"}\n'
        "async def workflow(ctx):\n"
        "    await ctx.approve('go?')\n"
        "    return 1\n"
    )
    res = await _runner({}).run(script, run_id="wf_x", now=NOW)
    assert res.ok is False
    assert res.events[-1].type == "run_failed"
    assert "approve" in res.error
