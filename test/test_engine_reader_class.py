"""An engine's reader and its exit watch do not keep the class of the work that opened it.

A pre-warm opens an engine as background work and people's chats join it later. A task
copies its creator's context, so the reader stayed marked background for the engine's
life, and every call it made for a joined chat (``_kiro/secret/get``, six in a row on
one ``session/load``) waited out ``cpu_lane.THREAD_HOLD_MAX_SECS`` behind that chat's
own turn: 13 s more to the first token. The watch ends the commands a dead engine left
running, which would wait behind the turn that goes on in their place.
"""

from __future__ import annotations

import asyncio
import contextvars
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.acp.client as client_mod
import kiro_crew.acp.runtime as runtime_mod
from kiro_crew import cpu_lane
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.enqueue_only_pool_fabric import GatedEnqueueOnlyThreadPoolExecutor
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished


class _StopSpawn(Exception):
    """Ends the start at the handshake: the reader has started by then."""


@pytest.fixture
def _fake_engine(tmp_path, monkeypatch):
    """A start whose process is a fake, stopped at the handshake."""
    import kiro_crew.agent as agent_mod
    from kiro_crew.acp import managed_agent_shadow, project_agent_commands, skill_projection
    from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION

    async def create(factory):
        return await factory()

    async def resolve_bin(*, environ=None, home=None) -> str:
        return "/usr/bin/kiro-cli"

    proc = MagicMock(pid=UNALLOCATABLE_PID, returncode=None, stderr=None, stdout=None)

    async def fake_spawn(*_a, **_kw):
        return proc

    monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )
    monkeypatch.setattr(
        "kiro_crew.platform_compat.get_process_start_id",
        lambda pid: 1.0 if pid == proc.pid else None,
    )
    monkeypatch.setattr(client_mod.platform_compat, "create_windows_cleanup_owned_process", create)
    monkeypatch.setattr(client_mod, "_resolve_kiro_bin_for_spawn", resolve_bin)
    monkeypatch.setattr(
        skill_projection,
        "prepare_native_skill_projection",
        lambda work_dir, **_kw: skill_projection.NativeSkillProjection({"kirocrew": "view-test"}),
    )
    monkeypatch.setattr(managed_agent_shadow, "managed_agent_shadow_refusal", lambda *_a: None)
    monkeypatch.setattr(project_agent_commands, "project_agent_command_refusal", lambda *_a: None)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda agent: None)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    monkeypatch.setattr(runtime_mod, "wrap_argv", lambda argv, mode, **kw: (list(argv), None))
    monkeypatch.setattr(runtime_mod, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(runtime_mod, "resolve_krb5_ccname", lambda env: None)
    monkeypatch.setattr(runtime_mod, "inject_xdist_auto_cap", lambda env: None)
    monkeypatch.setattr(runtime_mod, "finish_suspended_spawn", lambda *a, **kw: None)
    scratch = SimpleNamespace(
        allocate_scratch=lambda _: None, drop_inherited_scratch_env=lambda env: ()
    )
    monkeypatch.setattr(runtime_mod, "agent_scratch", scratch)
    monkeypatch.setattr(runtime_mod, "register_protected_pid", lambda pid: None)
    monkeypatch.setattr(runtime_mod, "_track_pid", lambda pid: None)
    monkeypatch.setattr(runtime_mod, "_track_session_pid", lambda pid, token=None: None)
    monkeypatch.setattr(AcpRuntime, "_send_and_await", AsyncMock(side_effect=_StopSpawn()))
    monkeypatch.setattr(AcpRuntime, "kill", AsyncMock())
    return AcpRuntime(work_dir=tmp_path / "workspace")


async def _classes_of_a_background_start(runtime, monkeypatch) -> tuple[dict[str, bool], bool]:
    """Open *runtime* as background work; ({the reader's, the watch's}, the opener's)
    background class."""
    seen: dict[str, bool] = {}

    def noting(name: str):
        async def body(_self) -> None:
            seen[name] = cpu_lane.THREAD_GATE.background_now()

        return body

    monkeypatch.setattr(AcpRuntime, "_reader_loop", noting("reader"))
    monkeypatch.setattr(AcpRuntime, "_exit_watch_loop", noting("exit watch"))

    async def prewarm() -> bool:
        cpu_lane.set_priority(StartPriority.BACKGROUND)
        with pytest.raises(_StopSpawn):
            await runtime.spawn()
        await finished(runtime._reader_task, "the reader")
        await finished(runtime._exit_watch_task, "the exit watch")
        return cpu_lane.THREAD_GATE.background_now()

    opener = await asyncio.create_task(prewarm(), context=contextvars.copy_context())
    return seen, opener


@pytest.mark.asyncio
async def test_an_engine_opened_by_background_work_serves_its_chats_as_nobodys_work(
    _fake_engine, runtime_fabric_on, monkeypatch
):
    seen, opener = await _classes_of_a_background_start(_fake_engine, monkeypatch)
    assert seen == {"reader": False, "exit watch": False}
    assert opener is True  # the work that opened it still yields to a person


@pytest.mark.asyncio
async def test_with_the_fabric_off_both_start_as_on_main(_fake_engine, monkeypatch):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    monkeypatch.setattr(
        cpu_lane, "outliving_task", lambda _c: pytest.fail("off never asks for the fabric's task")
    )
    seen, opener = await _classes_of_a_background_start(_fake_engine, monkeypatch)
    assert seen == {"reader": True, "exit watch": True}  # the creator's context, whole
    assert opener is True


@pytest.mark.asyncio
async def test_a_persons_turn_does_not_hold_the_calls_an_outliving_task_makes(
    runtime_fabric_on, monkeypatch
):
    monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", FALLBACK_TIMEOUT_SECS)
    gate = cpu_lane.ThreadGate()
    pool = GatedEnqueueOnlyThreadPoolExecutor(max_workers=2, thread_name_prefix="t-rd", gate=gate)
    loop = asyncio.get_running_loop()

    async def ask() -> str:
        return await loop.run_in_executor(pool, lambda: "secret")

    async def prewarm() -> tuple[asyncio.Task[str], asyncio.Task[str]]:
        cpu_lane.set_priority(StartPriority.BACKGROUND)
        return cpu_lane.outliving_task(ask()), asyncio.create_task(ask())

    gate.person_started()
    try:
        reader, own = await asyncio.create_task(prewarm(), context=contextvars.copy_context())
        assert await finished(reader, "the engine's answer") == "secret"
        await async_wait_until(lambda: len(gate._held) == 1)  # the pre-warm's own call waits
        assert not own.done()
        gate.person_ended()
        assert await finished(own, "the pre-warm's call") == "secret"
    finally:
        gate.people = 0
        gate.release_all()
        pool.shutdown(wait=True)


async def _held_until_told(kind: str, monkeypatch) -> bool:
    """Whether a background start's call waits while a person's turn runs."""
    monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", FALLBACK_TIMEOUT_SECS)
    gate = cpu_lane.ThreadGate()
    pool = GatedEnqueueOnlyThreadPoolExecutor(max_workers=1, thread_name_prefix="t-js", gate=gate)
    announced, joined = asyncio.Event(), asyncio.Event()

    async def start() -> None:
        cpu_lane.set_priority(StartPriority.BACKGROUND)
        cpu_lane.PERSON_PLACEMENT.set(kind == "focus")
        announced.set()
        await joined.wait()
        release = await cpu_lane.background_place()
        await asyncio.get_running_loop().run_in_executor(pool, lambda: None)
        release()

    task = asyncio.create_task(start(), context=contextvars.copy_context())
    await announced.wait()
    build_gate = cpu_lane._background_gate()
    gate.person_started()
    build_gate.people += 1
    try:
        if kind == "joined":
            cpu_lane.person_waits_on(task)
        joined.set()
        await async_wait_until(lambda: task.done() or bool(build_gate._waiters or gate._held))
        held = not task.done()
        build_gate.people -= 1
        build_gate._wake()
        gate.person_ended()
        await finished(task, "the start")
        return held
    finally:
        gate.people = 0
        gate.release_all()
        pool.shutdown(wait=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind, held",
    [
        ("worker", True),  # nobody waits on it: it yields to the person's turn
        ("focus", False),  # the pre-warm of a chat a person just opened
        ("joined", False),  # the person's message now waits for this very start
    ],
)
async def test_a_start_a_person_waits_for_is_not_held_behind_that_person(
    kind, held, runtime_fabric_on, monkeypatch
):
    assert await _held_until_told(kind, monkeypatch) is held


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
async def test_a_persons_claim_joined_to_a_pre_warm_lifts_its_hold(on, monkeypatch):
    from kiro_crew.agent_sdk.start_tries import StartEnd
    from kiro_crew.session_allocation_parts.joined_start import _wait_for_joined_start

    (
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
        if on
        else monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    )
    started, go = StartEnd(), asyncio.Event()

    async def prewarm() -> bool:
        cpu_lane.set_priority(StartPriority.BACKGROUND)
        await go.wait()
        started.set()
        return cpu_lane.THREAD_GATE.background_now()

    task = asyncio.create_task(prewarm(), context=contextvars.copy_context())
    service = SimpleNamespace(
        _owner=SimpleNamespace(
            _cfg=SimpleNamespace(
                agent=SimpleNamespace(session_start_timeout_secs=FALLBACK_TIMEOUT_SECS)
            )
        )
    )
    entry = (started, StartPriority.BACKGROUND, True, object(), task)
    claim = asyncio.create_task(
        _wait_for_joined_start(service, "dashboard:a", entry, StartPriority.FOREGROUND)
    )
    await async_wait_until(lambda: bool(started._waiters))
    go.set()
    await finished(claim, "the person's claim")
    assert await finished(task, "the pre-warm") is (not on)
