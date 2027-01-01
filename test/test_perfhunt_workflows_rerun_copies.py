"""Every copy of the run record a workflow checkpoint builds is written.

A subtree rerun replays its cached calls back to back and queues a checkpoint
every fifth replayed event, so a copy (``to_store_json``) that a checkpoint
builds and then drops rebuilds the record on the event loop for a write that
never happens. Real ``WorkflowRunner`` + ``RunRegistry`` + ``WorkflowRunStore``
with a stub agent, run with the execution guard a service run has (a hop to a
worker thread before every call) and with none, where every checkpoint of a
burst is queued in one loop step; no gateway, no kiro-cli. Spec:
``docs/system-specs/modules/workflows.md`` (``registry.py``).
"""

from __future__ import annotations

import asyncio
import json

import pytest

from kiro_crew.workflows.registry import RunHandle, RunRegistry
from kiro_crew.workflows.runner import WorkflowRunner
from kiro_crew.workflows.store import WorkflowRunStore

SCRIPT = (
    'META = {"name": "per-step review"}\n'
    "async def workflow(ctx):\n"
    "    answers = []\n"
    "    for i in range(ctx.args['steps']):\n"
    "        answers.append(await ctx.agent(f'review part {i}'))\n"
    "    return {'answers': answers}\n"
)


async def _guard() -> None:
    """What ``WorkflowScope.validate`` costs a call in a service run: a thread hop."""
    await asyncio.to_thread(lambda: None)


@pytest.mark.asyncio
@pytest.mark.parametrize("guard", [_guard, None], ids=["thread-hop", "no-guard"])
@pytest.mark.parametrize("steps", [20, 100])
async def test_a_rerun_copies_only_the_records_it_writes(
    tmp_path, monkeypatch, steps, guard
) -> None:
    store = WorkflowRunStore(tmp_path / "workflows")
    registry = RunRegistry(store=store)

    async def agent(prompt: str, opts: dict) -> str:
        # The rerun's one live call: a real step outlasts a checkpoint write, so
        # the checkpoints its replays queued land before it answers.
        handle = registry.get("wf_rerun")
        while handle is not None and handle._pending_checkpoints:
            await asyncio.gather(*handle._pending_checkpoints)
            # A gather of done tasks does not yield; let their discard callbacks run.
            await asyncio.sleep(0)
        return f"{prompt}: " + "x" * 1000

    def runner() -> WorkflowRunner:
        return WorkflowRunner(agent_fn=agent, audit=lambda *a, **k: None, execution_guard=guard)

    await runner().run_background(
        SCRIPT, registry=registry, run_id="wf_first", now="t", args={"steps": steps}
    )
    prior = registry.get("wf_first")
    await prior.task

    copies = {"built": 0, "written": 0}
    real_build = RunHandle.to_store_json
    real_save = WorkflowRunStore.save

    def build(self: RunHandle) -> dict:
        if self.run_id == "wf_rerun":
            copies["built"] += 1
        return real_build(self)

    def save(self: WorkflowRunStore, run_id: str, store_json: dict) -> None:
        if run_id == "wf_rerun":
            copies["written"] += 1
        real_save(self, run_id, store_json)

    monkeypatch.setattr(RunHandle, "to_store_json", build)
    monkeypatch.setattr(WorkflowRunStore, "save", save)
    await runner().run_background(
        SCRIPT,
        registry=registry,
        run_id="wf_rerun",
        now="t",
        args={"steps": steps},
        replay_results=dict(prior.agent_results),
        replay_before=steps - 1,
        replay_fingerprints=dict(prior.agent_fingerprints),
    )
    rerun = registry.get("wf_rerun")
    await rerun.task

    assert rerun.status == "finished" and rerun.result == prior.result
    assert copies["built"] == copies["written"], (
        f"a rerun replaying {steps - 1} calls built {copies['built']} copies of its run "
        f"record and wrote {copies['written']}"
    )
    stored = json.loads(store._path_for("wf_rerun").read_text(encoding="utf-8"))
    assert len(stored["events"]) == len(rerun.events)
    assert stored["result"] == rerun.result
