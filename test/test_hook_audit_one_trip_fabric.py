"""The bundled audit hook with Runtime Fabric on: a command's line outlives its run.

Where Crew fires an agent spec's hooks, the gateway runs the bundled ``postToolUse`` hook
itself: its checks, then one line appended to ``audit.log``. With the switch on the two are
handed to the worker pools in one go, so a turn that ends meanwhile does not stop them, the
turn waits for the event loop once, and the gateway's stop waits for a line on its way. A run
cut just ahead of its hooks is cut in them instead; one cut before it has the command's
result leaves no line.

A test that takes ``fabric`` runs with the switch off and on and says what each side does.
``test_both_sides_answer_alike`` fires the same inputs through both and compares all they
leave behind: results, hook fields, security rows in order, lines and exceptions.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import re
import threading
import types
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_kas_spec_hooks_channel_turn as channel_turns
from acp_frame_replay_harness import CORPUS, read_fixture
from chat_runner_coverage_helpers import _drive
from clock_tick_helpers import assert_elapsed_at_least
from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions
from test_kas_spec_hooks_turn_loop import _kas_turn, _write_spec

import kiro_crew.hooks as hooks_mod
from kiro_crew import hook_fire_timing, platform_compat, pre_exec_stops, shell_audit_record
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.tool_call_facts import ToolCallFacts
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_ELICITATION_REQUEST,
    EVENT_PERMISSION_REQUEST,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.dashboard import chat_tool_data, crew_tool_data
from kiro_crew.execution_context import execution_for_store
from kiro_crew.hooks import (
    HOOK_EVENT_POST_TOOL_USE,
    HOOK_EVENT_PRE_TOOL_USE,
    ScriptHook,
    ScriptHookStore,
    ToolHookResult,
)
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.providers.acp_turns import _to_llm_event
from kiro_crew.providers.base import LLMEvent
from kiro_crew.sel import SecurityEventLog
from kiro_crew.shell_audit_record import _bundled_audit_entries
from kiro_crew.slack.renderer import SlackRenderer
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_persistence import _agent_dir
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    default_timeout,
)

_SKIPPED = "skipped the audit.log append: earlier appends are still waiting"
_LOGGER = "kiro_crew.hook_audit_fabric"


def _audit_hook(**changes: Any) -> ScriptHook:
    """The bundled audit hook as a spec's own slot gives it."""
    ((_key, _index, entry),) = _bundled_audit_entries()
    hook = ScriptHook(
        id=f"spec:a:{HOOK_EVENT_POST_TOOL_USE}:0",
        name="a spec hook",
        event=HOOK_EVENT_POST_TOOL_USE,
        matcher=entry["matcher"],
        command=entry["command"],
        spec_origin="user",
        bundled_audit=True,
    )
    return dataclasses.replace(hook, **changes)


@pytest.fixture
def crew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    return home


@pytest.fixture
def store(tmp_path: Path) -> ScriptHookStore:
    return ScriptHookStore(tmp_path / "hooks")


@pytest.fixture(autouse=True)
def _own_pools(_floor_monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Hook pools of this test's own, with every worker it held let go at the end."""
    _floor_monkeypatch.setattr(hook_fire_timing, "_pool", None)
    _floor_monkeypatch.setattr(hook_fire_timing, "_audit_pool", None)
    _floor_monkeypatch.setattr(_Held, "made", [])
    yield
    _let_go()
    _drain()


def _drain() -> None:
    """Return once every call handed to the two pools has ended, in the order they chain."""
    for name in ("_pool", "_audit_pool"):
        pool = getattr(hook_fire_timing, name)
        if pool is not None:
            pool.shutdown(wait=True)


def _waiting() -> int:
    """How many appends were handed over and have not ended."""
    pool = hook_fire_timing.hook_audit_executor()
    return pool._work_queue.qsize() + len(pool._running)


class _Held:
    """*real*, held on its worker until the test lets it go."""

    made: list[_Held] = []

    def __init__(self, real: Callable[..., Any] = lambda *_a, **_k: None) -> None:
        self._real = real
        self.reached = threading.Event()
        self.go = threading.Event()
        self.made.append(self)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.reached.set()
        assert self.go.wait(default_timeout())
        return self._real(*args, **kwargs)


def _let_go() -> None:
    for held in _Held.made:
        held.go.set()


async def _hold_every_worker(pool: ThreadPoolExecutor) -> None:
    """Return once each of *pool*'s workers runs a call of the test's."""
    holds = [_Held() for _ in range(pool._max_workers)]
    for held in holds:
        pool.submit(held)
    await async_wait_until(lambda: all(held.reached.is_set() for held in holds))


def _hold_append(monkeypatch: pytest.MonkeyPatch) -> _Held:
    held = _Held(shell_audit_record.append_shell_audit_record)
    monkeypatch.setattr(shell_audit_record, "append_shell_audit_record", held)
    return held


def _hold_checks(monkeypatch: pytest.MonkeyPatch) -> _Held:
    held = _Held(hooks_mod._script_hooks_capability_denied)
    monkeypatch.setattr(hooks_mod, "_script_hooks_capability_denied", held)
    return held


def _fire(
    store: ScriptHookStore,
    *hooks: ScriptHook,
    command: str = "ls",
    event: str = HOOK_EVENT_POST_TOOL_USE,
    **changes: Any,
) -> Any:
    call = {
        "tool_name": "List the files",
        "tool_input": {"command": command},
        "tool_response": {"output": "a.txt"},
        "session_key": "dashboard:chat-1",
        "extra_hooks": hooks,
        "extra_hooks_tool_names": ("execute_bash",),
        "acp_session_id": "s-1",
        **changes,
    }
    return asyncio.ensure_future(store.fire(event, **call))


async def _cut(fire: asyncio.Future[Any]) -> None:
    """End the fire as the end of its turn does."""
    fire.cancel()
    with pytest.raises(asyncio.CancelledError):
        await fire


def _stop(occasion: str = "exit", timeout: float | None = None) -> asyncio.Future[None]:
    """The gateway's stop, as far as the work registered with it goes."""
    return asyncio.ensure_future(pre_exec_stops.run_pre_exec_stops(timeout, occasion=occasion))


def _payloads(crew: Path) -> list[dict]:
    log = crew / "audit.log"
    lines = log.read_bytes().splitlines() if log.exists() else []
    return [json.loads(line.split(b" BASH: ", 1)[1]) for line in lines]


def _logged(crew: Path) -> list[str]:
    """The command of each line in ``audit.log``, in order."""
    return [payload["tool_input"]["command"] for payload in _payloads(crew)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cut_while", "on_main"),
    [
        ("the checks wait for a worker", 0),
        ("the checks run", 0),
        ("the record waits for a worker", 0),
        ("the line is being written", 1),
    ],
)
async def test_a_turn_that_ends_during_the_hook_leaves_the_line(
    crew: Path,
    store: ScriptHookStore,
    fabric: bool,
    monkeypatch: pytest.MonkeyPatch,
    cut_while: str,
    on_main: int,
) -> None:
    reached: Callable[[], Any]
    if cut_while in ("the checks run", "the line is being written"):
        hold = _hold_checks if cut_while == "the checks run" else _hold_append
        reached = hold(monkeypatch).reached.is_set
    else:
        waits_for_checks = cut_while == "the checks wait for a worker"
        pool = (
            hook_fire_timing.hook_hop_executor()
            if waits_for_checks
            else hook_fire_timing.hook_audit_executor()
        )
        await _hold_every_worker(pool)
        reached = pool._work_queue.qsize
    fire = _fire(store, _audit_hook())
    await async_wait_until(reached)

    await _cut(fire)
    _let_go()
    _drain()

    assert _logged(crew) == ["ls"] * (1 if fabric else on_main)


@pytest.mark.asyncio
async def test_a_fire_waits_for_the_event_loop_once(
    crew: Path, store: ScriptHookStore, fabric: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = asyncio.get_running_loop()
    real = loop.call_soon_threadsafe
    woken_by: list[str] = []

    def counted(callback: Any, *args: Any, **kwargs: Any) -> Any:
        woken_by.append(threading.current_thread().name.partition("_")[0])
        return real(callback, *args, **kwargs)

    monkeypatch.setattr(loop, "call_soon_threadsafe", counted)
    (result,) = await _fire(store, _audit_hook())

    assert (result.exit_code, result.error) == (0, "")
    hook_wakes = [name for name in woken_by if name.startswith("mc-hook")]
    assert hook_wakes == (["mc-hookaudit"] if fabric else ["mc-hookhop", "mc-hookaudit"])
    assert _logged(crew) == ["ls"]


@pytest.mark.asyncio
async def test_a_slow_fires_line_names_an_append_that_waits_for_a_worker(
    crew: Path, store: ScriptHookStore, fabric: bool, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    monkeypatch.setattr(hook_fire_timing, "SLOW_FIRE_WARN_MS", 0.0)
    await _hold_every_worker(hook_fire_timing.hook_audit_executor())
    with caplog.at_level(logging.WARNING, logger=hooks_mod.logger.name):
        hook = _audit_hook(timeout=0.01)  # flake-ok: the held workers never take the record
        await await_until(_fire(store, hook))
    _let_go()
    (line,) = [
        r.getMessage()
        for r in caplog.records
        if r.name == hooks_mod.logger.name and r.getMessage().startswith("Slow hook fire")
    ]
    steps = re.findall(r"(\w+)=\d+ms", line.partition("other=")[0])
    assert steps == [
        "gates",
        "gov_origin",
        "gov_capability",
        "gov_event",
        "gov_hook",
        "deny_list",
        "audit_append",
    ]


@pytest.mark.asyncio
async def test_a_busy_pools_log_line_names_the_trips_work(
    crew: Path, store: ScriptHookStore, runtime_fabric_on, monkeypatch: pytest.MonkeyPatch
) -> None:
    checks, append = _hold_checks(monkeypatch), _hold_append(monkeypatch)
    fire = _fire(store, _audit_hook())
    named = "1x kiro_crew.hook_audit_fabric.AuditTrip."
    await async_wait_until(checks.reached.is_set)
    assert f"{named}_check at " in hook_fire_timing.hook_hop_executor().describe_running()
    checks.go.set()
    await async_wait_until(append.reached.is_set)
    assert f"{named}_write at " in hook_fire_timing.hook_audit_executor().describe_running()
    append.go.set()
    await await_until(fire)


@pytest.mark.asyncio
async def test_commands_that_finish_together_all_get_their_line(
    crew: Path, store: ScriptHookStore, fabric: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    append = _hold_append(monkeypatch)
    names = [f"cmd-{i}" for i in range(3 * hook_fire_timing._MAX_AUDIT_APPENDS_WAITING)]
    hook = _audit_hook(timeout=FALLBACK_TIMEOUT_SECS)
    fires = [_fire(store, hook, command=name) for name in names]
    await async_wait_until(lambda: _waiting() + sum(fire.done() for fire in fires) == len(names))
    append.go.set()
    results = [result for (result,) in await await_until(asyncio.gather(*fires))]

    logged = _logged(crew)
    assert len(logged) == len(set(logged))
    lost = set(names) - set(logged)
    assert bool(lost) is not fabric
    assert [r.error for r in results if r.error] == [_SKIPPED] * len(lost)


@pytest.mark.asyncio
async def test_a_stuck_data_home_still_skips_records_past_the_bound(
    crew: Path, store: ScriptHookStore, runtime_fabric_on, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import hook_audit_fabric

    now = [1000.0]
    monkeypatch.setattr(hook_audit_fabric, "_monotonic", lambda: now[0])
    monkeypatch.setattr(hook_fire_timing, "_MAX_AUDIT_APPEND_WORKERS", 1)
    monkeypatch.setattr(hook_fire_timing, "_MAX_AUDIT_APPENDS_WAITING", 1)
    append = _hold_append(monkeypatch)
    hook = _audit_hook(timeout=FALLBACK_TIMEOUT_SECS)
    # At the bound, yet no record has waited past its hook's limit: a third joins them.
    waiting = [_fire(store, hook, command=name) for name in "abc"]
    await async_wait_until(lambda: _waiting() == 3)
    now[0] += FALLBACK_TIMEOUT_SECS
    (skipped,) = await await_until(_fire(store, hook, command="d"))
    assert (skipped.exit_code, skipped.error) == (1, _SKIPPED)
    assert _waiting() == 3
    append.go.set()
    await await_until(asyncio.gather(*waiting))
    # Written, they hold nobody back: records that fill the queue again all join again.
    append = _hold_append(monkeypatch)
    after = [_fire(store, hook, command=name) for name in "efg"]
    await async_wait_until(lambda: _waiting() + sum(fire.done() for fire in after) == 3)
    append.go.set()
    results = await await_until(asyncio.gather(*after))
    assert [result.error for (result,) in results] == ["", "", ""]
    assert sorted(_logged(crew)) == list("abcefg")


@pytest.mark.asyncio
async def test_one_stuck_append_skips_no_other_commands_record(
    crew: Path, store: ScriptHookStore, runtime_fabric_on, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import hook_audit_fabric

    now = [1000.0]
    monkeypatch.setattr(hook_audit_fabric, "_monotonic", lambda: now[0])
    hook = _audit_hook(timeout=FALLBACK_TIMEOUT_SECS)
    with monkeypatch.context() as patch:
        append = _hold_append(patch)
        stuck = _fire(store, hook, command="stuck")
        await async_wait_until(append.reached.is_set)
    now[0] += FALLBACK_TIMEOUT_SECS  # past its limit, with the second worker free
    (result,) = await await_until(_fire(store, hook, command="next"))
    assert (result.exit_code, result.error) == (0, "")
    assert _logged(crew) == ["next"]
    append.go.set()
    await await_until(stuck)
    assert _logged(crew) == ["next", "stuck"]


@pytest.mark.asyncio
async def test_a_record_that_waited_past_the_hooks_limit_is_still_written(
    crew: Path, store: ScriptHookStore, fabric: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _hold_every_worker(hook_fire_timing.hook_audit_executor())
    hook = _audit_hook(timeout=0.01)  # flake-ok: the held workers never take the record
    (result,) = await await_until(_fire(store, hook))
    _let_go()
    _drain()

    assert (result.exit_code, result.error) == (-1, "Timed out after 0.01s")
    assert result.command == ""
    assert (hook.last_status, hook.run_count) == ("timeout", 1)
    assert _logged(crew) == (["ls"] if fabric else [])


@pytest.mark.asyncio
async def test_checks_that_outlast_the_hooks_limit_are_waited_for(
    crew: Path, store: ScriptHookStore, runtime_fabric_on, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limit is the append's. A check is a policy's answer, and the fire waits for it."""
    from kiro_crew import hook_audit_fabric

    waits: list[None] = []

    def stopped_clock() -> float:  # so the append's own limit never comes
        waits.append(None)
        return 1000.0

    monkeypatch.setattr(hook_audit_fabric, "_monotonic", stopped_clock)
    checks = _hold_checks(monkeypatch)
    hook = _audit_hook(timeout=0.05)  # flake-ok: the append's clock is stopped
    fire = _fire(store, hook)
    await async_wait_until(lambda: len(waits) > 2)
    checks.go.set()
    (result,) = await await_until(fire)
    assert (result.exit_code, result.error) == (0, "")
    assert_elapsed_at_least(result.duration_ms / 1000, hook.timeout)
    assert _logged(crew) == ["ls"]


@pytest.mark.asyncio
@pytest.mark.parametrize("occasion", ["exit", "restart"])
async def test_the_gateways_stop_waits_for_every_line_on_its_way(
    crew: Path,
    store: ScriptHookStore,
    runtime_fabric_on,
    monkeypatch: pytest.MonkeyPatch,
    occasion: str,
) -> None:
    from kiro_crew import hook_audit_fabric

    real = hooks_mod._script_hooks_capability_denied
    checks = {key: _Held(real) for key in ("one", "two")}
    monkeypatch.setattr(
        hooks_mod, "_script_hooks_capability_denied", lambda key, *rest: checks[key](key, *rest)
    )
    for key, held in checks.items():
        fire = _fire(store, _audit_hook(), command=key, session_key=key)
        await async_wait_until(held.reached.is_set)
        await _cut(fire)

    stop = _stop(occasion)
    for trip in tuple(hook_audit_fabric._trips):  # in the order the stop comes to them
        for _ in range(5):
            await asyncio.sleep(0)
        assert not stop.done()
        checks[trip._event["tool_input"]["command"]].go.set()
        await asyncio.wait_for(asyncio.wrap_future(trip.done), default_timeout())
    await await_until(stop)
    # What follows the stop is the exec or the exit: the lines have to be there now.
    assert sorted(_logged(crew)) == ["one", "two"]


@pytest.mark.asyncio
async def test_a_stuck_line_holds_the_stop_no_longer_than_its_bound(
    crew: Path, store: ScriptHookStore, runtime_fabric_on, monkeypatch: pytest.MonkeyPatch
) -> None:
    append = _hold_append(monkeypatch)
    fire = _fire(store, _audit_hook())
    await async_wait_until(append.reached.is_set)
    await _cut(fire)
    await await_until(_stop(timeout=0.01))  # flake-ok: the held append never ends before it
    assert _logged(crew) == []
    append.go.set()
    _drain()
    assert _logged(crew) == ["ls"]


@pytest.mark.asyncio
async def test_a_stop_with_no_line_on_its_way_does_nothing(
    crew: Path, store: ScriptHookStore, runtime_fabric_on, caplog: pytest.LogCaptureFixture
) -> None:
    await _fire(store, _audit_hook())
    with caplog.at_level(logging.WARNING, logger="kiro_crew.pre_exec_stops"):
        await await_until(_stop())
    assert pre_exec_stops._stops
    assert [r.getMessage() for r in caplog.records if r.name == "kiro_crew.pre_exec_stops"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("cut_in", ["the audit hook", "a hook ahead of it"])
async def test_a_line_that_fails_after_its_turn_ended_is_logged(
    crew: Path,
    store: ScriptHookStore,
    runtime_fabric_on,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    cut_in: str,
) -> None:
    def refused(*_args: Any) -> None:
        raise OSError(28, f"No space left on {SAMPLE_SLACK_BOT_TOKEN}")

    held = _Held(refused)
    monkeypatch.setattr(shell_audit_record, "append_shell_audit_record", held)
    reached: Callable[[], Any] = held.reached.is_set
    if cut_in == "a hook ahead of it":
        store.create({"name": "mine", "event": HOOK_EVENT_POST_TOOL_USE, "command": "true"})
        reached = _hold_own_hooks(monkeypatch).copy
    fire = _fire(store, _audit_hook())
    await async_wait_until(reached)
    await _cut(fire)
    await async_wait_until(held.reached.is_set)
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        held.go.set()
        _drain()
    (line,) = [r.getMessage() for r in caplog.records if r.name == _LOGGER]
    assert line.startswith(
        "Hook a spec hook (PostToolUse) failed: "
        "could not append to audit.log: [Errno 28] No space left on "
    )
    assert SAMPLE_SLACK_BOT_TOKEN not in line


async def _until_cut() -> None:
    await asyncio.wait_for(asyncio.Event().wait(), default_timeout())


def _hold_own_hooks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Keep every hook but the audit hook running until the fire is cut; the ids that ran."""
    real = hooks_mod.run_script_hook
    ran: list[str] = []

    async def run(hook: ScriptHook, *args: Any, **kwargs: Any) -> Any:
        ran.append(hook.id)
        if not hook.bundled_audit:
            await _until_cut()
        return await real(hook, *args, **kwargs)

    monkeypatch.setattr(hooks_mod, "run_script_hook", run)
    return ran


def _own_hook_after_it() -> ScriptHook:
    """A person's own hook in the same spec, which the spec build places after the audit hook."""
    return _audit_hook(id="spec:a:PostToolUse:1", command="true", bundled_audit=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call", "hook", "owed"),
    [
        pytest.param({}, {}, True, id="a shell call"),
        pytest.param({"extra_hooks_tool_names": ("fs_read",)}, {}, False, id="another tool"),
        pytest.param(
            {"extra_hooks_tool_names": None, "tool_match_names": ("execute_bash",)},
            {},
            True,
            id="known by the names stored hooks match",
        ),
        pytest.param(
            {"extra_hooks_tool_names": None, "tool_name": "execute_bash"},
            {},
            True,
            id="known by its title",
        ),
        pytest.param({"extra_hooks_tool_names": None}, {}, False, id="known by no shell name"),
        pytest.param({"event": HOOK_EVENT_PRE_TOOL_USE}, {}, False, id="a call that has not run"),
        pytest.param({}, {"enabled": False}, False, id="the audit hook is off"),
    ],
)
async def test_a_turn_that_ends_in_a_persons_own_hook_leaves_the_line(
    crew: Path,
    store: ScriptHookStore,
    fabric: bool,
    monkeypatch: pytest.MonkeyPatch,
    call: dict[str, Any],
    hook: dict[str, Any],
    owed: bool,
) -> None:
    """A Hooks-page hook runs ahead of the audit hook, for as long as its script takes.

    The fire holds the agent's hooks of every event, as each caller hands them over.
    """
    event = call.get("event", HOOK_EVENT_POST_TOOL_USE)
    mine = store.create({"name": "mine", "event": event, "command": "true"})
    ran = _hold_own_hooks(monkeypatch)
    fire = _fire(store, _audit_hook(**hook), _own_hook_after_it(), **call)
    await async_wait_until(ran.copy)
    await _cut(fire)
    await await_until(_stop())
    assert ran == [mine.id, _audit_hook().id][: 1 + (fabric and owed)]
    of_the_cut_fire = _payloads(crew)
    await _fire(ScriptHookStore(crew), _audit_hook(**hook), **call)
    of_a_whole_one = _payloads(crew)[len(of_the_cut_fire) :]
    assert bool(of_a_whole_one) is owed
    assert of_the_cut_fire == (of_a_whole_one if fabric else [])


@pytest.mark.asyncio
async def test_a_turn_that_ends_after_the_audit_hook_adds_no_second_line(
    crew: Path, store: ScriptHookStore, fabric: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = _hold_own_hooks(monkeypatch)
    fire = _fire(store, _audit_hook(), _own_hook_after_it())
    await async_wait_until(lambda: _own_hook_after_it().id in ran)
    await _cut(fire)
    await await_until(_stop())
    _drain()
    assert ran == [_audit_hook().id, _own_hook_after_it().id]
    assert _logged(crew) == ["ls"]


# ── a whole run, cut once its command has finished ──


class _Frames(asyncio.Queue[JsonRpcMessage]):
    """What the engine sent a session, and when its run took the end of its command."""

    command_ended = False
    cut = False

    def get_nowait(self) -> JsonRpcMessage:
        message = super().get_nowait()
        update = (message.params or {}).get("update") or {}
        self.command_ended = self.command_ended or update.get("status") == "completed"
        return message


async def _recorded_command(frames: _Frames, output: str) -> AsyncIterator[LLMEvent]:
    """A recorded KAS shell command as the real session handle reads it, *output* for its own."""
    runtime = MagicMock(acp_backend=ACP_BACKEND_KAS, pid=None, _remote_workspace=None)
    runtime.send_notification = AsyncMock()
    handle = AcpSessionHandle("sess_kas_1", frames, runtime)
    handle._turn_done.clear()
    _meta, recorded = read_fixture(CORPUS / "kas" / "bundle-tool-path.jsonl")
    for update in [(frame.get("params") or {}).get("update") or {} for frame in recorded]:
        if "toolCallId" not in update:
            continue
        if output and update["status"] == "completed":
            update["content"][0]["content"]["text"] = output
        params = {"sessionId": "sess_kas_1", "update": update}
        frames.put_nowait(JsonRpcMessage(method="session/update", params=params))
    frames.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "end_turn"}))
    async for event in handle._dispatch_events(1, default_timeout()):
        yield _to_llm_event(event)


@types.coroutine
def _cut_at(run: Coroutine[Any, Any, Any], frames: _Frames, wait: int) -> Iterator[Any]:
    """Drive *run*; its task is cancelled at its *wait*-th wait after its command's end."""
    step: Callable[[], Any] = partial(run.send, None)
    while True:
        try:
            waited = step()
        except StopIteration:
            return
        if frames.command_ended:
            wait -= 1
            if wait == 0:
                frames.cut = True
                task = asyncio.current_task()
                assert task is not None
                task.cancel()
        try:
            step = partial(run.send, (yield waited))
        except BaseException as exc:
            step = partial(run.throw, exc)


def _sub_agents_run(client: Any, tmp_path: Path, name: str) -> Coroutine[Any, Any, None]:
    sessions = _mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    sessions.get_approval_policy = MagicMock(return_value="auto")
    context = _mock_ctx_builder_auto_spawn()
    context.hooks.on_tool_call = MagicMock(return_value=ToolHookResult.allow())
    manager = SubagentManager(sessions=sessions, ctx_builder=context)
    manager.hook_store = ScriptHookStore(tmp_path / "hooks")
    info = SubagentInfo(execution_context=execution_for_store(""), id=name, task="t")
    _agent_dir(name).mkdir(parents=True)
    manager._log_spawned(info)
    return manager._run_inner(info, f"subagent:{name}")


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
@pytest.mark.parametrize(
    ("whose", "output", "lines"),
    [
        pytest.param("a chat", "", [1, 1, 1, 1], id="a chat"),
        pytest.param("a sub-agent", "", [1, 1, 1, 1], id="a sub-agent"),
        # The line holds the redacted output, and one this long is redacted in a worker first.
        pytest.param("a chat", "a log line\n" * 1500, [1, 0, 1, 1], id="a long output"),
    ],
)
async def test_a_run_cut_once_its_command_has_finished_leaves_the_line(
    crew: Path,
    tmp_path: Path,
    runtime_fabric_on,
    monkeypatch: pytest.MonkeyPatch,
    whose: str,
    output: str,
    lines: list[int],
) -> None:
    """A recorded KAS shell command through the real session handle and run loop: whole, then
    cut at the first wait after the frame that ends it, at the second, and at the third."""
    ((key, _index, entry),) = _bundled_audit_entries()
    spec_hooks._cache.clear()
    _write_spec(tmp_path, {key: [entry]})
    monkeypatch.setattr("kiro_crew.subagent.Stats", MagicMock())
    monkeypatch.setattr("kiro_crew.subagent.sel", MagicMock())
    left = []
    for wait in range(len(lines)):
        frames = _Frames()
        state, client, slot = _kas_turn(tmp_path, is_new=False)
        client.stream = MagicMock(side_effect=lambda *_a, **_k: _recorded_command(frames, output))
        if whose == "a chat":
            run = _drive(state, slot)
        else:
            run = _sub_agents_run(client, tmp_path, f"run{wait}")
        ran = asyncio.ensure_future(_cut_at(run, frames, wait))
        await async_wait_until(ran.done)
        assert ran.cancelled() or ran.exception() is None
        assert frames.cut is (wait > 0)
        _drain()
        monkeypatch.setattr(hook_fire_timing, "_pool", None)
        monkeypatch.setattr(hook_fire_timing, "_audit_pool", None)
        left.append(len(_payloads(crew)) - sum(left))
    spec_hooks._cache.clear()
    assert left == lines


@pytest.mark.asyncio
async def test_a_channel_turn_cut_while_slack_is_told_of_a_command_leaves_the_line(
    crew: Path,
    tmp_path: Path,
    store: ScriptHookStore,
    fabric: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A command that failed after the next call closed its card has the card written again,
    ahead of its hooks."""
    ((key, _index, entry),) = _bundled_audit_entries()
    spec_hooks._cache.clear()
    channel_turns._write_spec({key: [entry]})
    monkeypatch.setattr(hooks_mod, "_global_script_hook_store", store)
    call, asked, ended, *rest = channel_turns._shell_call(finished=True)
    the_next = dataclasses.replace(call, tool_call_id="t2")
    failed = dataclasses.replace(ended, tool_status="failed")
    told = asyncio.Event()

    async def append_task(*_args: Any, details: str = "", **_kwargs: Any) -> bool:
        if "failed" in details:
            told.set()
            await _until_cut()
        return True

    slack = AsyncMock(append_task=append_task)
    provider = channel_turns._Provider([call, asked, the_next, failed, *rest], tmp_path)
    turn = channel_turns._driver(provider)
    turn.renderer = SlackRenderer(slack, "C1", "t1", reactions_enabled=False)
    run = asyncio.ensure_future(turn.run("run touch"))
    await await_until(told)
    await _cut(run)
    await turn.renderer.close()  # As its dispatcher does: the card has a timer.
    _drain()
    spec_hooks._cache.clear()
    assert _logged(crew) == ["touch /tmp/hooktest-ran"] * fabric


@pytest.mark.asyncio
async def test_a_cut_ahead_of_the_hooks_comes_at_the_next_wait(runtime_fabric_on) -> None:
    from kiro_crew.hook_audit_fabric import ahead_of_hooks

    did: list[Any] = []

    async def turn() -> None:
        did.append(await ahead_of_hooks(asyncio.sleep(0, "read")))
        did.append(await ahead_of_hooks(_until_cut()))
        did.append("the hooks")
        await _until_cut()
        did.append("more")

    run = asyncio.ensure_future(turn())
    await async_wait_until(did.copy)
    run.cancel("its chat was deleted")
    with pytest.raises(asyncio.CancelledError, match="its chat was deleted"):
        await run
    assert did == ["read", None, "the hooks"]


@pytest.mark.asyncio
async def test_a_time_limit_that_ends_ahead_of_the_hooks_stays_a_time_limit(
    runtime_fabric_on,
) -> None:
    from kiro_crew.hook_audit_fabric import ahead_of_hooks

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0):
            await ahead_of_hooks(_until_cut())
            await _until_cut()
    task = asyncio.current_task()
    assert task is not None and task.cancelling() == 0


@pytest.mark.asyncio
async def test_a_run_nobody_cut_waits_for_its_step_alone(runtime_fabric_on) -> None:
    from kiro_crew.hook_audit_fabric import ahead_of_hooks, stop_if_cut

    async def no_wait() -> str:
        return "read"

    for step, what in ((ahead_of_hooks(no_wait()), "read"), (stop_if_cut(), None)):
        with pytest.raises(StopIteration) as ended:
            step.send(None)
        assert ended.value.value == what


#: Read by a worker thread, for which a turn waits. A short one is read at once.
_LONG_TEXT = "x" * chat_tool_data._INLINE_CHARS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "goes_on"),
    [(EVENT_TOOL_RESULT, True), (EVENT_TOOL_CALL, False), (EVENT_PERMISSION_REQUEST, False)],
)
async def test_a_turn_goes_on_past_a_cut_for_a_result_alone(
    fabric: bool, monkeypatch: pytest.MonkeyPatch, kind: str, goes_on: bool
) -> None:
    """Its call has run. What follows another frame could still approve one."""
    facts = ToolCallFacts(raw_input={"command": _LONG_TEXT})
    event = LLMEvent(kind=kind, tool_call_id="call-1", tool_facts=facts)
    read: list[Any] = []

    async def turn() -> None:
        new = SimpleNamespace(_tool_data_sent={})
        read.append(await chat_tool_data._patch(new, "call-1", event))

    await turn()
    assert read == [crew_tool_data.shown_facts(facts)]
    read.clear()
    held = _Held()
    monkeypatch.setattr(chat_tool_data, "_shown_once", held)
    run = asyncio.ensure_future(turn())
    await async_wait_until(held.reached.is_set)
    await _cut(run)
    held.go.set()
    assert read == [({}, {})] * (fabric and goes_on)


_ANOTHER_CALL = {"tool_call_id": "t2"}
_A_QUESTION = {
    "kind": EVENT_ELICITATION_REQUEST,
    "elicitation": {"mode": "form", "message": "Sure?", "fields": []},
}


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
@pytest.mark.parametrize(
    ("whose", "asks"),
    [
        pytest.param("a chat", _ANOTHER_CALL, id="a chat-another call"),
        pytest.param("a chat", _A_QUESTION, id="a chat-a question"),
        pytest.param("a sub-agent", _ANOTHER_CALL, id="a sub-agent-another call"),
        pytest.param("a channel", _ANOTHER_CALL, id="a channel-another call"),
    ],
)
async def test_a_run_cut_at_a_result_goes_on_for_its_hooks_alone(
    crew: Path,
    tmp_path: Path,
    store: ScriptHookStore,
    fabric: bool,
    monkeypatch: pytest.MonkeyPatch,
    whose: str,
    asks: dict[str, Any],
) -> None:
    """With the switch off it ends right there. The result is a read's, whose hooks wait for
    nothing, and the frame behind it asks for what the run says yes to by itself: another call,
    or a question of the one it approved."""
    spec_hooks._cache.clear()
    _write_spec(tmp_path, {})
    channel_turns._write_spec({})
    monkeypatch.setattr(hooks_mod, "_global_script_hook_store", store)
    monkeypatch.setattr("kiro_crew.subagent.Stats", MagicMock())
    monkeypatch.setattr("kiro_crew.subagent.sel", MagicMock())
    call, asked, _ended, *rest = channel_turns._shell_call(finished=True)
    reads = dataclasses.replace(call, tool_call_id="read", tool_kind="read", is_shell=False)
    read = LLMEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id="read",
        tool_output="text",
        tool_final=True,
        tool_status="completed",
        tool_facts=ToolCallFacts(raw_input={"path": "notes.txt", "text": _LONG_TEXT}),
    )
    behind = dataclasses.replace(asked, request_id="r2", **asks)
    fire = ScriptHookStore.fire
    fired: list[str] = []

    async def noted(self: ScriptHookStore, event: str, *args: Any, **kwargs: Any) -> Any:
        fired.append(event)
        return await fire(self, event, *args, **kwargs)

    monkeypatch.setattr(ScriptHookStore, "fire", noted)
    for wait, answers in ((0, ["r1", "r2"]), (1, ["r1"])):
        frames = _Frames()
        fired.clear()
        yes: list[str] = []

        async def stream(*_args: Any) -> AsyncIterator[LLMEvent]:
            for event in [asked, reads, read, behind, *rest]:
                frames.command_ended = frames.command_ended or event is read
                yield event

        async def says_yes(request_id: str, *_args: Any, **_kwargs: Any) -> bool:
            yes.append(request_id)
            return True

        state, client, slot = _kas_turn(tmp_path, is_new=False)
        state._yolo = True
        client.stream = MagicMock(side_effect=stream)
        client.approve_tool = client.answer_elicitation = says_yes
        if whose == "a chat":
            run = _drive(state, slot)
        elif whose == "a sub-agent":
            run = _sub_agents_run(client, tmp_path, f"run{wait}")
        else:
            # What the gate grants by name stands on every system, as in that file's own tests.
            stands = AsyncMock(return_value=None)
            monkeypatch.setattr("kiro_crew.name_grant.refusal_for_event", stands)
            provider = channel_turns._Provider([], tmp_path)
            provider.stream, provider.approve_tool = stream, says_yes
            turn = channel_turns._driver(provider)
            turn.renderer.on_tool_result = lambda *_args: asyncio.sleep(0)
            run = turn.run("go")
        ran = asyncio.ensure_future(_cut_at(run, frames, wait))
        await async_wait_until(ran.done)
        assert frames.cut is (wait > 0)
        assert (HOOK_EVENT_POST_TOOL_USE in fired) is (wait == 0 or fabric)
        assert yes == answers
    spec_hooks._cache.clear()


# ── the same inputs through both sides ──

#: Set in the comparing test's own context, which its worker calls run in copies of.
_COMPARING: ContextVar[bool] = ContextVar("audit_one_trip_comparing", default=False)
_Patch = pytest.MonkeyPatch


@dataclasses.dataclass
class _Case:
    """What one comparison fires, the patches around it, and whether it logs a line."""

    hook: ScriptHook = dataclasses.field(default_factory=_audit_hook)
    call: dict[str, Any] = dataclasses.field(default_factory=dict)
    arrange: Callable[[_Patch, Path], None] = lambda _patch, _crew: None
    line: bool = True


def _profile(**script_hooks: Any) -> Callable[[_Patch, Path], None]:
    """Judge the hook under a profile whose ``capabilities.script_hooks`` row is this."""
    from kiro_crew.platform import context as platform_context
    from kiro_crew.platform import governance_profiles
    from kiro_crew.platform.governance import parse_profile

    profile = parse_profile({"name": "p", "capabilities": {"script_hooks": script_hooks}})

    def arrange(patch: _Patch, _crew: Path) -> None:
        patch.setattr("kiro_crew.edition.EDITION", "oss")
        ctx = SimpleNamespace(governance=None, security=platform_context.current_context().security)
        patch.setattr(platform_context, "current_context", lambda: ctx)
        patch.setattr(governance_profiles, "resolve_active_scope", lambda *_a, **_k: profile)

    return arrange


def _scope(name: str, mode: str, *items: str) -> dict[str, Any]:
    return {"enabled": True, "scopes": {name: {"mode": mode, mode: list(items)}}}


def _operators_rule(patch: _Patch, _crew: Path) -> None:
    from kiro_crew.security.denied_rules import EffectiveDenied

    rule = EffectiveDenied([r"os\.write\(fd,r\)"], [])
    patch.setattr(hooks_mod, "effective_denied_regexes_from_config", lambda: rule)


def _fails_with(exc: BaseException) -> Callable[[_Patch, Path], None]:
    def arrange(patch: _Patch, _crew: Path) -> None:
        def fail(*_args: Any) -> None:
            raise exc

        patch.setattr(shell_audit_record, "append_shell_audit_record", fail)

    return arrange


class _NoException(BaseException):
    """What an ``except Exception`` lets by."""


def _checks_raise(exc: BaseException) -> Callable[[_Patch, Path], None]:
    def arrange(patch: _Patch, _crew: Path) -> None:
        def fail(*_args: Any) -> None:
            raise exc

        patch.setattr(hooks_mod, "_script_hooks_capability_denied", fail)

    return arrange


def _a_folder_there(_patch: _Patch, crew: Path) -> None:
    (crew / "audit.log").mkdir()


def _link(make: Callable[[Path, Path], None]) -> Callable[[_Patch, Path], None]:
    def arrange(_patch: _Patch, crew: Path) -> None:
        (crew.parent / "outside").write_bytes(b"")
        make(crew.parent / "outside", crew / "audit.log")

    return arrange


def _unlogged(arrange: Callable[[_Patch, Path], None], **changes: Any) -> _Case:
    return _Case(_audit_hook(**changes), arrange=arrange, line=False)


_ODD = 'echo "ünï 日本 \u2028"\r\nls \x1b[0m\t\\ "$HOME" && printf \'%s\\n\' a'
_CASES: dict[str, Callable[[], _Case]] = {
    "a short call": _Case,
    "a hook of a project's spec": lambda: _Case(_audit_hook(spec_origin="project")),
    "odd characters": lambda: _Case(call={"tool_input": {"command": _ODD}}),
    "no input and no output": lambda: _Case(call={"tool_input": None, "tool_response": None}),
    "a long output": lambda: _Case(call={"tool_response": {"output": "a log line\r\n" * 2500}}),
    "the longer copy for spec hooks": lambda: _Case(
        call={"extra_hooks_tool_response": {"output": "x" * 9000, "truncated": True}}
    ),
    "a sub-agent's call": lambda: _Case(
        call={
            "subagent_id": "sub-1",
            "parent_session_key": "dashboard:chat-9",
            "agent_role": "worker",
            "session_key": "subagent:sub-1",
            "session_model": "auto",
        }
    ),
    "no session": lambda: _Case(call={"session_key": None, "acp_session_id": None}),
    "another tool": lambda: _Case(call={"extra_hooks_tool_names": ("fs_write",)}, line=False),
    "copies of two agents folded into one": lambda: _Case(
        _audit_hook(joined=(_audit_hook(id="spec:b:PostToolUse:0", name="b"),))
    ),
    "hooks turned off": lambda: _unlogged(_profile(enabled=False)),
    "the event not allowed": lambda: _unlogged(_profile(**_scope("events", "allow", "PreToolUse"))),
    "the name not allowed": lambda: _unlogged(_profile(**_scope("hooks", "allow", "b/*"))),
    "the command not allowed": lambda: _unlogged(_profile(**_scope("commands", "allow", "true"))),
    "the command allowed": lambda: _Case(
        arrange=_profile(**_scope("commands", "allow", _audit_hook().command))
    ),
    "the operator's own deny rule": lambda: _unlogged(_operators_rule, spec_origin="project"),
    "checks that raise": lambda: _unlogged(_checks_raise(PlatformCompositionError("no edition"))),
    "checks that raise no Exception": lambda: _unlogged(_checks_raise(_NoException())),
    "a payload JSON cannot hold": lambda: _Case(
        call={"tool_input": {"command": object()}}, line=False
    ),
    "a full disk": lambda: _unlogged(_fails_with(OSError(28, "No space left on device"))),
    "an error that quotes a secret": lambda: _unlogged(
        _fails_with(OSError(13, f"Permission denied: {SAMPLE_SLACK_BOT_TOKEN}"))
    ),
    "an append that breaks": lambda: _unlogged(_fails_with(RuntimeError("broken"))),
    "an append that raises no Exception": lambda: _unlogged(_fails_with(_NoException())),
    "a folder at the name": lambda: _unlogged(_a_folder_there),
}
if not platform_compat.IS_WINDOWS:
    _CASES["a symlink at the name"] = lambda: _unlogged(_link(lambda to, at: at.symlink_to(to)))
    _CASES["a second hard link"] = lambda: _unlogged(_link(os.link))


async def _left_behind(case: _Case, on: bool, base: Path) -> dict[str, Any]:
    """Everything one fire of *case* leaves, with the folder's own name taken out."""
    crew = base / "crew"
    crew.mkdir(parents=True)
    hook = dataclasses.replace(case.hook)
    rows: list[dict[str, Any]] = []
    warned: list[str] = []

    def row(_self: Any, event: Any, **_kwargs: Any) -> None:
        if _COMPARING.get():
            kept = dataclasses.asdict(event)
            rows.append({k: v for k, v in kept.items() if k not in ("event_id", "timestamp")})

    def append(env: dict[str, str], record: bytes) -> None:
        if _COMPARING.get():
            rows.append({"append": dict(env), "record": record.decode()})
        appends(env, record)

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if on else "0")
        patch.setenv("KIROCREW_HOME", str(crew))
        case.arrange(patch, crew)
        appends = shell_audit_record.append_shell_audit_record
        patch.setattr(shell_audit_record, "append_shell_audit_record", append)
        patch.setattr(SecurityEventLog, "log", row)
        patch.setattr(hooks_mod.logger, "warning", lambda text, *args: warned.append(text % args))
        try:
            results = await await_until(_fire(ScriptHookStore(base / "h"), hook, **case.call))
            ended: Any = [dataclasses.asdict(result) for result in results]
        except (Exception, _NoException) as exc:
            ended = repr(exc)
    for result in ended if isinstance(ended, list) else ():
        del result["duration_ms"]
    log = crew / "audit.log"
    left = {
        "ended": ended,
        "hook": (hook.run_count, hook.last_status, hook.last_error, bool(hook.last_run)),
        "rows": rows,
        # How long a fire took is the machine's doing, not the side's.
        "warned": [text for text in warned if not text.startswith("Slow hook fire")],
        # Each line without its stamp: a second can pass between the two sides.
        "lines": [line[20:] for line in log.read_bytes().splitlines()] if log.is_file() else None,
    }
    told = json.dumps(left, default=repr)
    for written in (repr(str(crew)).strip("'"), str(crew)):  # an error quotes a path's repr
        told = told.replace(json.dumps(written).strip('"'), "<crew>")
    return json.loads(told)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _CASES)
async def test_both_sides_answer_alike(tmp_path: Path, name: str) -> None:
    case = _CASES[name]()
    _COMPARING.set(True)
    # Names of one length: a warning is cut at a fixed width.
    off = await _left_behind(case, False, tmp_path / "old")
    on = await _left_behind(case, True, tmp_path / "new")
    assert on == off
    assert SAMPLE_SLACK_BOT_TOKEN not in json.dumps(on)
    # The comparison is of something: the case ends as it says, its checks on record.
    assert bool(on["lines"]) is case.line
    assert on["rows"] or not case.line


@pytest.mark.asyncio
async def test_a_persons_own_hook_takes_no_trip(
    crew: Path, store: ScriptHookStore, runtime_fabric_on, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same command anywhere but the bundled slot runs as the script it is."""
    from kiro_crew import hook_audit_fabric

    trips: list[tuple] = []
    monkeypatch.setattr(hook_audit_fabric, "AuditTrip", lambda *args: trips.append(args))
    _profile(enabled=False)(monkeypatch, crew)  # refused, so no process starts
    (result,) = await _fire(store, _audit_hook(bundled_audit=False))
    assert result.refused
    assert trips == []
