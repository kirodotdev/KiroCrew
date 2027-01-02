"""``ctx.parallel`` and ``ctx.pipeline`` take what main takes, the switch on or off.

Main never calls ``len()`` on their input, so a generator or a ``zip`` runs there.
With the runtime fabric on the entry bound counts the input once and keeps it.
"""

from __future__ import annotations

import pytest

from kiro_crew import edition_locks
from kiro_crew.testing.wait import finished
from kiro_crew.workflows.runner import MAX_FANOUT_ENTRIES, WorkflowRunner

NOW = "2026-10-28T00:00:00Z"

_INPUTS = {
    "list": "['a', 'b', 'c']",
    "generator": "(x for x in 'abc')",
    "zip": "zip('abc', 'xyz')",
}


async def _run(body: str):
    script = 'META = {"name": "f"}\nasync def workflow(ctx):\n' f"    return {body}\n"

    async def agent_fn(prompt: str, opts: dict):
        return "ok:" + prompt

    runner = WorkflowRunner(agent_fn=agent_fn, concurrency=4, audit=lambda *a, **k: None)
    return await finished(runner.run(script, run_id="wf_f", now=NOW), "runner.run(script)")


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(_INPUTS))
async def test_parallel_takes_any_iterable_main_takes(shape):
    thunks = {
        "list": "[ctx.agent(x) for x in 'abc']",
        "generator": "(ctx.agent(x) for x in 'abc')",
        "zip": "(t for t, _ in zip([ctx.agent(x) for x in 'abc'], 'xyz'))",
    }[shape]
    res = await _run(f"await ctx.parallel({thunks})")
    assert res.ok, res.error
    assert res.result == ["ok:a", "ok:b", "ok:c"]


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(_INPUTS))
async def test_pipeline_takes_any_iterable_main_takes(shape):
    src = _INPUTS[shape]
    res = await _run(f"await ctx.pipeline({src}, lambda prev, item, i: str(prev) + '!')")
    assert res.ok, res.error
    assert len(res.result) == 3 and all(str(r).endswith("!") for r in res.result)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["parallel", "pipeline"])
async def test_over_the_cap_is_refused_on_and_runs_off(kind):
    n = MAX_FANOUT_ENTRIES + 1
    if kind == "parallel":
        body = f"await ctx.parallel((lambda: 1) for _ in range({n}))"
    else:
        body = f"await ctx.pipeline((x for x in range({n})), lambda prev, item, i: prev)"
    res = await _run(body)
    if edition_locks.runtime_fabric_on():
        assert not res.ok
        assert f"at most {MAX_FANOUT_ENTRIES} per call" in str(res.error)
    else:
        assert res.ok, res.error
        assert len(res.result) == n


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["parallel", "pipeline"])
async def test_on_a_generator_over_the_cap_is_refused(kind, runtime_fabric_on):
    n = MAX_FANOUT_ENTRIES + 1
    if kind == "parallel":
        body = f"await ctx.parallel((lambda: 1) for _ in range({n}))"
    else:
        body = f"await ctx.pipeline(zip(range({n}), range({n})), lambda prev, item, i: prev)"
    res = await _run(body)
    assert not res.ok
    assert f"at most {MAX_FANOUT_ENTRIES} per call" in str(res.error)


@pytest.mark.parametrize("kind", ["parallel", "pipeline"])
def test_on_the_bound_reads_one_entry_past_the_cap_never_the_whole_input(kind, runtime_fabric_on):
    """A huge or endless input is not built whole before the cap is checked."""
    from kiro_crew.workflows import BudgetExceeded
    from kiro_crew.workflows.runner import _refuse_oversized_fanout

    pulled: list[int] = []

    def entries():
        for i in range(MAX_FANOUT_ENTRIES * 4):
            pulled.append(i)
            yield i

    with pytest.raises(BudgetExceeded, match=f"at most {MAX_FANOUT_ENTRIES} per call"):
        _refuse_oversized_fanout(kind, entries())
    assert len(pulled) == MAX_FANOUT_ENTRIES + 1
