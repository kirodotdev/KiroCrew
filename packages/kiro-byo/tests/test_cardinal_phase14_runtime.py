"""Regression tests for bounded local task bookkeeping and catalogue ranking."""
from kiro_byo.runtime.agent_runtime import AgentRegistry, AgentRuntime, AgentSpec, AgentResult
from kiro_byo.runtime import tool_catalog_search
from kiro_byo.runtime.mcp_client import McpManager, ToolBinding


def _spec(name):
    return AgentSpec(role='worker', objective='inspect', name=name)


def test_initial_plan_names_never_overwrite_existing_task():
    registry = AgentRegistry()
    pid, tasks = registry.begin_plan('s', tuple(map(_spec, ('worker', 'worker-3', 'worker'))))
    assert len({t.spec.agent_name for t in tasks}) == 3
    assert all(registry.task_for_name(pid, t.spec.agent_name) is t for t in tasks)


def test_spawn_name_collision_never_overwrites_existing_task():
    registry = AgentRegistry()
    pid, tasks = registry.begin_plan('s', tuple(map(_spec, ('worker', 'worker-3'))))
    child = registry.spawn_task(plan_id=pid, session_id='s', spec=_spec('worker'))
    assert len({t.spec.agent_name for t in (*tasks, child)}) == 3
    assert all(registry.task_for_name(pid, t.spec.agent_name) is t for t in (*tasks, child))


def test_finished_futures_do_not_bypass_bounded_task_history():
    registry = AgentRegistry(max_plans=4)
    runtime = AgentRuntime(registry, max_workers=1)
    try:
        for i in range(20):
            _, (task,) = registry.begin_plan('s', (_spec(f'worker-{i}'),))
            assert runtime.submit(task, lambda _: AgentResult(status='completed', summary='result')).result(timeout=3).status == 'completed'
    finally:
        runtime.shutdown(wait=True)
    assert len(registry.list()) == 4
    assert not runtime._futures


def test_catalogue_query_normalized_once_for_all_candidates(monkeypatch):
    manager = McpManager([], share_catalog=False)
    rows = [ToolBinding(f'mcp__fixture__doc_{i}', 'fixture', f'doc_{i}', '日本語 文書検索', {'type':'object'}) for i in range(10)]
    manager.bindings = {b.public_name:b for b in rows}
    original = tool_catalog_search.normalize
    seen = []
    def observe(value):
        if value == '文書検索':
            seen.append(value)
        return original(value)
    monkeypatch.setattr(tool_catalog_search, 'normalize', observe)
    assert manager.search_tools('文書検索', limit=12)[0] == rows
    assert len(seen) == 1


def test_group_finishes_when_shutdown_cancels_queued_future(monkeypatch):
    from threading import Event, Thread
    registry = AgentRegistry()
    _, tasks = registry.begin_plan('s', (_spec('first'), _spec('queued')))
    runtime = AgentRuntime(registry, max_workers=1)
    entered, release, submitted, done = Event(), Event(), Event(), Event()
    accepted = []
    result = []
    original_submit = runtime.submit
    def submit(*args, **kwargs):
        future = original_submit(*args, **kwargs)
        accepted.append(future)
        if len(accepted) == 2:
            submitted.set()
        return future
    monkeypatch.setattr(runtime, 'submit', submit)
    def runner(task):
        assert task is tasks[0]
        entered.set()
        assert release.wait(5)
        return AgentResult(status='completed')
    def group():
        try:
            result.extend(runtime.run_group(tasks, runner))
        finally:
            done.set()
    thread = Thread(target=group, daemon=True)
    thread.start()
    try:
        assert entered.wait(3) and submitted.wait(3)
        runtime.shutdown(wait=False)
        release.set()
        assert done.wait(2), 'shutdown cancelled a queued Future but the group still waits'
        assert [row.status for _, row in result] == ['cancelled', 'cancelled']
    finally:
        release.set()
        # Rescue the original broken implementation so a red regression does
        # not leak a test thread. A drained cancelled Future has no worker to
        # move it from CANCELLED to CANCELLED_AND_NOTIFIED.
        if not done.is_set() and len(accepted) == 2 and accepted[1].cancelled():
            accepted[1].set_running_or_notify_cancel()
        thread.join(timeout=3)
        runtime.shutdown(wait=True)
