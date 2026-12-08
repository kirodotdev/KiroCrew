"""A re-run row (``taskrunner:<run>~N``) that adoption settles ``unknown_side_effect``
must still reach the operator as the "Run not auto-resumed" notice.

The first execution of a run writes the container row ``taskrunner:<run>``. Every
later execution (a Resume of a paused run, a retry of a failed one) finds that row
terminal and is given ``taskrunner:<run>~2``, ``~3`` ... (``RunnerAdmission.accept``).
When the gateway stops during such an execution of a run with no git worktree, the
adoption sweep settles that row ``unknown_side_effect`` and the run stays ``paused``;
taskrunner.md § Adoption after a restart says a notice tells the operator to review
and resume by hand. Real ``TaskRunner``, real SQLite store under ``tmp_path``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import test_taskrunner_taskq as taskq
from overload_fakes import Clock
from test_taskrunner_taskq import _admission, _done, _provider, _run, _runner

from kiro_crew.taskq import model as m
from kiro_crew.taskq.adapters import runner as r
from kiro_crew.taskq.store import TaskStore
from kiro_crew.taskrunner import Step

clock = taskq.clock  # the fixtures, made visible to this module
store = taskq.store


def _left_running_by_a_dead_gateway(
    store: TaskStore, row_id: str, run_id: str, *, names_its_run: bool
) -> None:
    params: dict[str, object] = {r.PARAM_SAFE_RETRY: False}
    if names_its_run:
        params["task_id"] = run_id
    store.accept_one(m.TaskRecord(id=row_id, kind=m.KIND_TASKRUNNER_STEP, params=params))
    store.claim(row_id, owner="dead")
    store.transition(row_id, m.STARTING)
    store.transition(row_id, m.RUNNING)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stem", "suffix", "names_its_run"),
    [
        ("spec", "", True),
        ("spec", "~2", True),
        ("spec", "~3", True),
        # A spec file named ``draft~blue.md`` mints ``draft~blue_<ns>``, which
        # ``owner_of`` would cut at its first ``~``.
        ("draft~blue", "", True),
        ("draft~blue", "~2", True),
        # A row without ``params.task_id`` falls back to parsing its id.
        ("spec", "~2", False),
        ("draft~blue", "", False),
    ],
    ids=[
        "first-row",
        "re-run-row",
        "third-row",
        "tilde-in-spec-name",
        "tilde-in-spec-name-re-run-row",
        "re-run-row-without-task-id",
        "tilde-in-spec-name-without-task-id",
    ],
)
async def test_an_unsafe_re_run_row_still_tells_the_operator(
    tmp_path: Path, store: TaskStore, clock: Clock, stem: str, suffix: str, names_its_run: bool
) -> None:
    run_id = f"{stem}_1765000000000000000"
    row_id = f"taskrunner:{run_id}{suffix}"
    if suffix:
        # The earlier executions' rows ended (the operator paused the run, then resumed it).
        for n in ["", *(f"~{i}" for i in range(2, int(suffix[1:])))]:
            earlier = f"taskrunner:{run_id}{n}"
            store.accept_one(
                m.TaskRecord(id=earlier, kind=m.KIND_TASKRUNNER_STEP, params={"task_id": run_id})
            )
            store.cancel(earlier, reason="run paused")
    _left_running_by_a_dead_gateway(store, row_id, run_id, names_its_run=names_its_run)

    notices: list[str] = []

    async def _notify(title, body, *args, **kw):
        notices.append(title)

    provider = _provider(lambda n, msg: _done())
    runner = _runner(tmp_path, provider, _admission(store, clock))
    runner._on_notify = _notify
    run = _run(tmp_path, Step(index=1, title="x", description="d"), task_id=run_id)
    run.status = "paused"
    runner._runs[run_id] = run

    report = await runner.adopt_task_rows()

    assert report.unknown_side_effect == [row_id]
    assert store.get(row_id).state == m.UNKNOWN_SIDE_EFFECT
    assert run.status == "paused" and run_id not in runner._tasks and not provider.calls
    told = [n for n in notices if "not auto-resumed" in n]
    assert len(told) == 1, (
        f"row {row_id} was settled unknown_side_effect and run {run_id} stays paused, "
        f"but the operator got {len(told)} 'Run not auto-resumed' notices (all notices: {notices})"
    )
