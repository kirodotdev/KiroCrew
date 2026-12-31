"""A slow script-hook fire logs one warning naming its phases; a fast one logs nothing.

Each slow step advances a fake clock from inside itself, so host load cannot change the result.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import hook_fire_timing
from kiro_crew.hook_fire_timing import FirePhase
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHookStore

_SLOW_SECS = 2.0


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _slow_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING and r.getMessage().startswith("Slow hook fire")
    ]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(hook_fire_timing, "time", SimpleNamespace(perf_counter=fake))
    return fake


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ScriptHookStore:
    # Run the hook unsandboxed so hosts without a sandbox still reach its exit code.
    monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
    monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))
    hook_store = ScriptHookStore(tmp_path)
    hook_store.create({"name": "guard", "event": HOOK_EVENT_PRE_TOOL_USE, "command": "exit 0"})
    return hook_store


def _slow_capability(monkeypatch, clock, store):
    import kiro_crew.hooks as hooks_mod

    def slow(_session_key, _agent="", _origin="", _command=None):
        clock.now += _SLOW_SECS
        return None

    monkeypatch.setattr(hooks_mod, "_script_hooks_capability_denied", slow)


def _slow_hook_policy(monkeypatch, clock, store):
    def slow(_session_key, _hook, _command=None, _agent="", _origin=None):
        clock.now += _SLOW_SECS
        return None

    monkeypatch.setattr("kiro_crew.hook_event_governance.hook_refusal", slow)


def _slow_deny_list(monkeypatch, clock, store):
    import kiro_crew.hooks as hooks_mod

    def slow():
        clock.now += _SLOW_SECS
        return []

    monkeypatch.setattr(hooks_mod, "effective_denied_regexes_from_config", slow)


def _slow_prepare(monkeypatch, clock, store):
    def slow(argv, **kwargs):
        clock.now += _SLOW_SECS
        return list(argv), kwargs.get("env"), None

    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv", slow)


def _slow_persist(monkeypatch, clock, store):
    real = store._persist_current

    def slow():
        clock.now += _SLOW_SECS
        real()

    monkeypatch.setattr(store, "_persist_current", slow)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phase, make_slow",
    [
        ("gov_capability", _slow_capability),
        ("gov_hook", _slow_hook_policy),
        ("deny_list", _slow_deny_list),
        ("prepare", _slow_prepare),
        ("persist", _slow_persist),
    ],
)
async def test_a_slow_phase_logs_one_warning_naming_it(
    phase, make_slow, clock, store, monkeypatch, caplog
):
    make_slow(monkeypatch, clock, store)
    caplog.set_level(logging.INFO)

    results = await store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write")

    assert [r.exit_code for r in results] == [0]
    (record,) = _slow_warnings(caplog)
    assert f"{phase}=2000ms (wait 0, run 2000, resume 0)" in record.getMessage()


@pytest.mark.asyncio
async def test_a_fast_fire_logs_no_warning(clock, store, caplog):
    caplog.set_level(logging.INFO)

    results = await store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write")

    assert [r.exit_code for r in results] == [0]
    assert not [
        r for r in caplog.records if r.levelno >= logging.WARNING and r.name == "kiro_crew.hooks"
    ]


def test_a_hop_splits_pool_wait_from_work_and_loop_resume():
    phase = FirePhase("gov_hook")
    phase.started = 10.0
    phase.worker_started = 13.0
    phase.worker_ended = 13.05
    phase.ended = 13.1

    assert phase.describe(now=99.0) == "gov_hook=3100ms (wait 3000, run 50, resume 50)"


@pytest.mark.asyncio
@pytest.mark.parametrize("secs, warnings", [(1.0, 1), (0.999, 0)])
async def test_the_threshold_is_inclusive(secs, warnings, clock, store, monkeypatch, caplog):
    def slow(_session_key, _hook, _command=None, _agent="", _origin=None):
        clock.now += secs
        return None

    monkeypatch.setattr("kiro_crew.hook_event_governance.hook_refusal", slow)
    caplog.set_level(logging.INFO)

    await store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write")

    assert len(_slow_warnings(caplog)) == warnings


@pytest.mark.asyncio
async def test_a_slow_matcher_that_does_not_match_still_logs(clock, tmp_path, monkeypatch, caplog):
    import kiro_crew.hooks as hooks_mod
    from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT

    def slow_no_match(*_args):
        clock.now += _SLOW_SECS
        return False

    monkeypatch.setattr(hooks_mod, "_context_matches", slow_no_match)
    hook_store = ScriptHookStore(tmp_path)
    hook_store.create(
        {
            "name": "prompt-guard",
            "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
            "command": "exit 0",
            "matcher": "never",
        }
    )
    caplog.set_level(logging.INFO)

    assert await hook_store.fire(HOOK_EVENT_USER_PROMPT_SUBMIT, "a prompt") == []
    (record,) = _slow_warnings(caplog)
    assert "matcher=2000ms (wait 0, run 2000, resume 0)" in record.getMessage()


@pytest.mark.asyncio
async def test_a_fire_leaves_the_gc_callbacks_unchanged(store):
    import gc

    before = list(gc.callbacks)

    await store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write")

    assert gc.callbacks == before
    assert not [
        cb for cb in gc.callbacks if getattr(cb, "__module__", "") == hook_fire_timing.__name__
    ]


@pytest.mark.asyncio
async def test_a_slow_fire_cancelled_mid_hook_still_logs(clock, store, monkeypatch, caplog):
    import asyncio
    import threading

    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()

    def slow(_session_key, _hook, _command=None, _agent="", _origin=None):
        clock.now += _SLOW_SECS
        loop.call_soon_threadsafe(started.set)
        release.wait(30)
        return None

    monkeypatch.setattr("kiro_crew.hook_event_governance.hook_refusal", slow)
    caplog.set_level(logging.INFO)
    fire = asyncio.ensure_future(store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write"))
    try:
        await asyncio.wait_for(started.wait(), 30)
        fire.cancel()
        with pytest.raises(asyncio.CancelledError):
            await fire
    finally:
        release.set()

    (record,) = _slow_warnings(caplog)
    assert "gov_hook=2000ms" in record.getMessage()


def _event_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING and r.getMessage().startswith("Slow hook event")
    ]


def _add_guards(hook_store: ScriptHookStore, count: int) -> None:
    for n in range(2, count + 2):
        hook_store.create(
            {"name": f"guard-{n}", "event": HOOK_EVENT_PRE_TOOL_USE, "command": "exit 0"}
        )


def _each_hook_takes(monkeypatch: pytest.MonkeyPatch, clock: _Clock, secs: float) -> None:
    def slow(_session_key, _hook, _command=None, _agent="", _origin=None):
        clock.now += secs
        return None

    monkeypatch.setattr("kiro_crew.hook_event_governance.hook_refusal", slow)


@pytest.mark.asyncio
async def test_hooks_each_under_the_threshold_log_one_event_warning(
    clock, store, monkeypatch, caplog
):
    _add_guards(store, 2)
    _each_hook_takes(monkeypatch, clock, 0.5)
    caplog.set_level(logging.INFO)

    results = await store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write")

    assert [r.exit_code for r in results] == [0, 0, 0]
    assert _slow_warnings(caplog) == []
    (record,) = _event_warnings(caplog)
    message = record.getMessage()
    assert f"Slow hook event: {HOOK_EVENT_PRE_TOOL_USE} took 1500ms; hooks=3: " in message
    assert "guard=500ms, guard-2=500ms, guard-3=500ms; other=0ms" in message


@pytest.mark.asyncio
async def test_a_fast_event_logs_no_event_warning(clock, store, monkeypatch, caplog):
    _add_guards(store, 2)
    _each_hook_takes(monkeypatch, clock, 0.3)
    caplog.set_level(logging.INFO)

    await store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write")

    assert _event_warnings(caplog) == []
    assert _slow_warnings(caplog) == []


@pytest.mark.asyncio
async def test_one_slow_hook_alone_logs_only_its_own_line(clock, store, monkeypatch, caplog):
    _each_hook_takes(monkeypatch, clock, _SLOW_SECS)
    caplog.set_level(logging.INFO)

    await store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write")

    (hook_line,) = _slow_warnings(caplog)
    assert "guard (PreToolUse) took 2000ms: " in hook_line.getMessage()
    assert _event_warnings(caplog) == []


@pytest.mark.asyncio
async def test_one_slow_hook_and_slow_time_outside_it_log_both_lines(
    clock, store, monkeypatch, caplog
):
    _each_hook_takes(monkeypatch, clock, _SLOW_SECS)
    _slow_persist(monkeypatch, clock, store)
    caplog.set_level(logging.INFO)

    await store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write")

    (event_line,) = _event_warnings(caplog)
    assert "took 4000ms; hooks=1: guard=2000ms; other=2000ms" in event_line.getMessage()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "slow_hook, totals",
    [("guard", "guard=2000ms, guard-2=100ms"), ("guard-2", "guard=100ms, guard-2=2000ms")],
)
async def test_one_slow_hook_among_several_logs_the_event_line(
    slow_hook, totals, clock, store, monkeypatch, caplog
):
    _add_guards(store, 1)

    def one_is_slow(_session_key, hook, _command=None, _agent="", _origin=None):
        clock.now += _SLOW_SECS if hook.name == slow_hook else 0.1
        return None

    monkeypatch.setattr("kiro_crew.hook_event_governance.hook_refusal", one_is_slow)
    caplog.set_level(logging.INFO)

    await store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write")

    (hook_line,) = _slow_warnings(caplog)
    assert f"{slow_hook} (PreToolUse) took 2000ms: " in hook_line.getMessage()
    (event_line,) = _event_warnings(caplog)
    assert f"took 2100ms; hooks=2: {totals}; other=0ms" in event_line.getMessage()


@pytest.mark.asyncio
@pytest.mark.parametrize("secs_per_hook, warnings", [(0.5, 1), (0.4995, 0)])
async def test_the_event_threshold_is_inclusive(
    secs_per_hook, warnings, clock, store, monkeypatch, caplog
):
    _add_guards(store, 1)
    _each_hook_takes(monkeypatch, clock, secs_per_hook)
    caplog.set_level(logging.INFO)

    await store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write")

    assert len(_event_warnings(caplog)) == warnings
    assert _slow_warnings(caplog) == []


@pytest.mark.asyncio
async def test_a_slow_status_write_counts_as_time_outside_the_hooks(
    clock, store, monkeypatch, caplog
):
    _slow_persist(monkeypatch, clock, store)
    caplog.set_level(logging.INFO)

    await store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write")

    (event_line,) = _event_warnings(caplog)
    assert "took 2000ms; hooks=1: guard=0ms; other=2000ms" in event_line.getMessage()


@pytest.mark.asyncio
async def test_an_event_whose_hook_did_not_match_logs_no_event_line(
    clock, tmp_path, monkeypatch, caplog
):
    import kiro_crew.hooks as hooks_mod
    from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT

    def slow_no_match(*_args):
        clock.now += _SLOW_SECS
        return False

    monkeypatch.setattr(hooks_mod, "_context_matches", slow_no_match)
    hook_store = ScriptHookStore(tmp_path)
    hook_store.create(
        {
            "name": "prompt-guard",
            "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
            "command": "exit 0",
            "matcher": "never",
        }
    )
    caplog.set_level(logging.INFO)

    await hook_store.fire(HOOK_EVENT_USER_PROMPT_SUBMIT, "a prompt")

    assert len(_slow_warnings(caplog)) == 1
    assert _event_warnings(caplog) == []


@pytest.mark.asyncio
async def test_a_slow_event_cancelled_mid_hook_still_logs_the_event_line(
    clock, store, monkeypatch, caplog
):
    import asyncio
    import threading

    _add_guards(store, 1)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()

    def slow(_session_key, hook, _command=None, _agent="", _origin=None):
        if hook.name == "guard":
            clock.now += 0.5
            return None
        clock.now += 0.6
        loop.call_soon_threadsafe(started.set)
        release.wait(30)
        return None

    monkeypatch.setattr("kiro_crew.hook_event_governance.hook_refusal", slow)
    caplog.set_level(logging.INFO)
    fire = asyncio.ensure_future(store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="fs_write"))
    try:
        await asyncio.wait_for(started.wait(), 30)
        fire.cancel()
        with pytest.raises(asyncio.CancelledError):
            await fire
    finally:
        release.set()

    (event_line,) = _event_warnings(caplog)
    assert "took 1100ms; hooks=2: guard=500ms, guard-2=600ms" in event_line.getMessage()


_HOP_MARKER: ContextVar[str] = ContextVar("hop_marker", default="")


class _RefusingExecutor(ThreadPoolExecutor):
    """A default executor that runs nothing, so a hop handed to it fails the test."""

    def __init__(self) -> None:
        super().__init__(max_workers=1)
        self.submitted = 0

    def submit(self, fn, /, *args, **kwargs):  # type: ignore[override]
        self.submitted += 1
        raise RuntimeError("a hook hop reached the loop's default executor")


@pytest.mark.asyncio
async def test_a_hop_runs_on_the_hook_pool_not_the_default_executor():
    loop = asyncio.get_running_loop()
    default = _RefusingExecutor()
    loop.set_default_executor(default)
    _HOP_MARKER.set("caller")

    def check() -> tuple[str, str]:
        return threading.current_thread().name, _HOP_MARKER.get()

    try:
        timing = hook_fire_timing.HookFireTiming("guard", HOOK_EVENT_PRE_TOOL_USE)
        thread_name, seen = await asyncio.wait_for(timing.hop("gov_hook", check), 30)
    finally:
        default.shutdown(wait=True)

    assert default.submitted == 0
    assert thread_name.startswith("mc-hookhop")
    assert seen == "caller"
    pool = hook_fire_timing.hook_hop_executor()
    assert pool is hook_fire_timing.hook_hop_executor()
    assert pool._max_workers == hook_fire_timing._MAX_HOOK_HOP_WORKERS


@pytest.mark.asyncio
async def test_a_script_hook_joins_the_agent_job_on_the_hook_pool(monkeypatch):
    """The Windows agent-job join is a blocking hop, so it must not reach the default executor."""
    from kiro_crew import windows_agent_job
    from kiro_crew.hooks import ScriptHook, run_script_hook

    joined: list[str] = []
    monkeypatch.setattr(windows_agent_job, "suspended_flag", lambda: 0)  # the spawn itself
    real_contain = windows_agent_job.contain_async_child

    async def contain(proc, **kwargs):
        # Contain as Windows would: the flag was set and the child is live.
        monkeypatch.setattr(windows_agent_job, "suspended_flag", lambda: 4)
        monkeypatch.setattr(windows_agent_job, "may_be_running", lambda pid: True)
        try:
            await real_contain(proc, **kwargs)
        finally:
            monkeypatch.setattr(windows_agent_job, "suspended_flag", lambda: 0)

    monkeypatch.setattr(windows_agent_job, "contain_async_child", contain)
    monkeypatch.setattr(
        windows_agent_job, "join", lambda pid: joined.append(threading.current_thread().name) or 1
    )
    # The join is asked with ``resume=False``; on Windows the real tree Job step resumes
    # the shell, so the resume is left real.
    monkeypatch.setattr(
        "kiro_crew.sandbox.sandboxed_spawn_argv", lambda argv, *, env: (list(argv), env, None)
    )
    loop = asyncio.get_running_loop()
    default = _RefusingExecutor()
    loop.set_default_executor(default)
    hook = ScriptHook(id="guard", name="guard", event=HOOK_EVENT_PRE_TOOL_USE, command="exit 0")
    try:
        result = await asyncio.wait_for(run_script_hook(hook, "tool context"), 30)
    finally:
        default.shutdown(wait=True)
    assert default.submitted == 0
    assert result.exit_code == 0 and not result.error, result
    assert len(joined) == 1 and not joined[0].startswith("asyncio")


@pytest.mark.asyncio
async def test_a_script_hook_prepare_runs_on_its_own_pool_in_the_callers_scope(monkeypatch):
    from kiro_crew.hooks import ScriptHook, run_script_hook
    from kiro_crew.platform import context as platform_context

    # One worker, so the scoped and the unscoped prepare share a thread. Not
    # raising keeps a tree without the pool reaching the assertions below.
    monkeypatch.setattr(hook_fire_timing, "_MAX_HOOK_PREPARE_WORKERS", 1, raising=False)
    monkeypatch.setattr(hook_fire_timing, "_prepare_pool", None, raising=False)
    seen: list[tuple[str, object]] = []

    def prepare(argv, *, env):
        seen.append((threading.current_thread().name, platform_context.active_scope()))
        return list(argv), env, None

    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv", prepare)
    loop = asyncio.get_running_loop()
    default = _RefusingExecutor()
    loop.set_default_executor(default)
    hook = ScriptHook(id="guard", name="guard", event=HOOK_EVENT_PRE_TOOL_USE, command="exit 0")
    try:
        with platform_context.scoped_context(platform_context.current_context()):
            scope = platform_context.active_scope()
            scoped = await asyncio.wait_for(run_script_hook(hook, "tool context"), 30)
        unscoped = await asyncio.wait_for(run_script_hook(hook, "tool context"), 30)
    finally:
        default.shutdown(wait=True)
        if hook_fire_timing._prepare_pool is not None:
            hook_fire_timing._prepare_pool.shutdown(wait=True)

    assert default.submitted == 0
    assert (scoped.exit_code, unscoped.exit_code) == (0, 0)
    (scoped_thread, scoped_seen), (unscoped_thread, unscoped_seen) = seen
    assert scoped_thread.startswith("mc-hookprep")
    assert unscoped_thread == scoped_thread
    assert scope is not None and scoped_seen is scope
    assert unscoped_seen is None


@pytest.mark.asyncio
async def test_a_stuck_status_write_leaves_the_hook_hop_pool_free(store, monkeypatch):
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

    # A hop pool of one worker, so a status write on it would hold the whole pool.
    # Not raising keeps a tree without the save's own pool reaching the assertion.
    monkeypatch.setattr(hook_fire_timing, "_MAX_HOOK_HOP_WORKERS", 1)
    monkeypatch.setattr(hook_fire_timing, "_pool", None)
    monkeypatch.setattr(hook_fire_timing, "_persist_pool", None, raising=False)
    started = threading.Event()
    release = threading.Event()

    def stuck() -> None:
        started.set()
        release.wait(2 * FALLBACK_TIMEOUT_SECS)

    monkeypatch.setattr(store, "_persist_current", stuck)
    fire = asyncio.ensure_future(store.fire(HOOK_EVENT_PRE_TOOL_USE, "tool context"))
    try:
        await async_wait_until(started.is_set, timeout=FALLBACK_TIMEOUT_SECS)
        timing = hook_fire_timing.HookFireTiming("other", HOOK_EVENT_PRE_TOOL_USE)
        probe = asyncio.ensure_future(timing.hop("gov_hook", lambda: "ran"))
        done, _ = await asyncio.wait({probe}, timeout=FALLBACK_TIMEOUT_SECS)
    finally:
        release.set()
        await asyncio.wait_for(fire, FALLBACK_TIMEOUT_SECS)
        for name in ("_pool", "_persist_pool"):
            pool = getattr(hook_fire_timing, name, None)
            if pool is not None:
                pool.shutdown(wait=True)
    assert probe in done and probe.result() == "ran"
