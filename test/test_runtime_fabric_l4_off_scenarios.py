"""With the runtime fabric off, lane L4's seams answer main's value and read no fabric code.

One scenario per seam family: sub-agent admission, the spawn handlers and tools, the
workflow pool and runner, the task runner's start, and the rest (host memory sizing,
the config surface, the manager's construction, the run record, the welcome text).

Each test replaces the fabric-only modules (and the on-only names in shared modules)
that the family's on branches import with a tripwire: any attribute read raises and
is recorded, so a seam whose switch read went the wrong way fails here even where its
answer would happen to match. Every expected value in ``MAINS`` is what the same
scenario gives on a ``git archive`` of main at MAIN_BASE, which has no seam at all.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import time
import types
from pathlib import Path
from typing import Any, Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from admission_gate_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _close_managers,
    _TestSpawnAdmissionGateHarness,
)

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

#: The fabric-only modules each family's on branches import (lane L4's seams).
_ADMISSION_TRIPS = (
    "kiro_crew.subagent_manager.admission.fairness_fabric",
    "kiro_crew.subagent_manager.admission.start_backend",
    "kiro_crew.subagent_manager.turn_off_cap",
    "kiro_crew.agent_budget",
    "kiro_crew.limits_off",
    "kiro_crew.agent_sdk.kas_mcp_sessions",
    "kiro_crew.worker_mcp_selection",
)
_SPAWN_TRIPS = (
    "kiro_crew.agent_budget",
    "kiro_crew.budget_report",
    "kiro_crew.dashboard.continue_mcp_grant",
    "kiro_crew.dashboard.spawn_mcp_scope",
)
_WORKFLOW_TRIPS = (
    "kiro_crew.workflow_memory_fabric",
    "kiro_crew.agent_budget",
    "kiro_crew.worker_mcp_selection",
    "kiro_crew.automated_mcp_scope",
)
_TASK_TRIPS = (
    "kiro_crew.automated_mcp_scope",
    "kiro_crew.worker_mcp_selection",
    "kiro_crew.limits_off",
)
_REST_TRIPS = ("kiro_crew.limits_off", "kiro_crew.agent_budget")
#: On-only names that live in modules main has too: (module, name).
_ON_ONLY_NAMES = (
    ("kiro_crew.agent_sdk.kas_subagent_runs", "settled_unconfirmed_teardowns"),
    ("kiro_crew.agent_sdk.kas_subagent_runs", "parent_places_capped"),
    ("kiro_crew.agent_discovery_parts.agent_roster", "parsed_agent_specs"),
)


#: Lane L4's files that hold a seam: a read from any of them is the seam's off branch
#: going the wrong way. A read from another file is left to that file's lane (recorded
#: in ``_ELSEWHERE`` for the hand-over, never failed here).
_LANE_FILES = frozenset(
    f"kiro_crew/{rel}.py"
    for rel in (
        "agent_discovery_parts/agent_roster",
        "dashboard/handlers/spawn_resume",
        "dashboard/handlers/taskrunner",
        "dashboard/handlers/workflows",
        "dashboard/messaging_api/spawn",
        "dashboard/server_runtime/workflow_startup",
        "mcp_tools/spawn",
        "mcp_tools/spawn_parts/wave",
        "subagent_manager/admission/fairness",
        "subagent_manager/admission/gate",
        "subagent_manager/admission/gate_execution",
        "subagent_manager/admission/gate_pressure",
        "subagent_manager/admission/pump",
        "subagent_manager/run_lifecycle",
        "subagent_manager/run_start",
        "subagent_manager/run_turn",
        "subagent_manager/turn_session",
        "subagent_parts/admission_surface",
        "subagent_parts/config_surface",
        "subagent_parts/host_memory",
        "subagent_parts/manager",
        "subagent_parts/run_record",
        "taskrunner_parts/run_inputs",
        "taskrunner_parts/run_lifecycle",
        "workflow_memory",
        "workflows/agent_exec",
        "workflows/agent_pool",
        "workflows/runner",
        "workflows/service",
    )
)
_ELSEWHERE: set[str] = set()


def _caller(depth: int) -> str:
    frame = sys._getframe(depth)
    return frame.f_code.co_filename.replace("\\", "/").rsplit("/src/", 1)[-1]


class _Tripwire(types.ModuleType):
    """A module whose every public attribute read from a lane file raises and is
    recorded; a read from anywhere else is the real module's answer."""

    def __init__(self, name: str, real: types.ModuleType, hits: list[str]) -> None:
        super().__init__(name)
        self.__dict__["_real"] = real
        self.__dict__["_hits"] = hits

    def __getattr__(self, attr: str) -> Any:
        where = _caller(2)
        if attr.startswith("__") or where not in _LANE_FILES:
            if not attr.startswith("__"):
                _ELSEWHERE.add(f"{self.__name__}.{attr} from {where}")
            return getattr(self._real, attr)
        self._hits.append(f"{self.__name__}.{attr} from {where}:{sys._getframe(1).f_lineno}")
        raise AssertionError(f"the fabric-off path read {self.__name__}.{attr}")


def _trip(monkeypatch: pytest.MonkeyPatch, modules: tuple[str, ...]) -> list[str]:
    hits: list[str] = []
    for name in modules:
        wire = _Tripwire(name, importlib.import_module(name), hits)
        monkeypatch.setitem(sys.modules, name, wire)
        parent, _, leaf = name.rpartition(".")
        monkeypatch.setattr(sys.modules[parent], leaf, wire)
    for module, attr in _ON_ONLY_NAMES:
        owner = importlib.import_module(module)
        real = getattr(owner, attr)

        def _called(*a: Any, _n: str = f"{module}.{attr}", _real: Any = real, **k: Any) -> Any:
            where = _caller(2)
            if where not in _LANE_FILES:
                _ELSEWHERE.add(f"{_n} from {where}")
                return _real(*a, **k)
            hits.append(f"{_n} from {where}")
            raise AssertionError(f"the fabric-off path called {_n}")

        monkeypatch.setattr(owner, attr, _called)
    return hits


def _plain(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


# ── 1. sub-agent admission ───────────────────────────────────────────────────


def _gate_case(
    monkeypatch: pytest.MonkeyPatch,
    *,
    free: tuple[bool, float],
    busy: bool = False,
    level: int | None = None,
    parent: str = "sess-1",
    stagger: bool = False,
    full: int = 0,
) -> dict[str, Any]:
    from kiro_crew import platform_compat
    from kiro_crew.subagent import SubagentInfo

    harness = _TestSpawnAdmissionGateHarness()
    mgr = harness._mgr()
    mgr._is_yolo = lambda: True
    if busy:
        mgr._agents["busy"] = SubagentInfo(
            id="busy", task="w", parent_session_key="sess-0", _pid=4242
        )
    for n in range(full):
        mgr._agents[f"live{n}"] = SubagentInfo(
            id=f"live{n}", task="w", parent_session_key="sess-0", _pid=5000 + n
        )
    mgr._running_count += full
    if stagger:
        mgr._last_spawn_ts = time.monotonic()
        mgr._spawn_stagger_secs = 3600.0
    monkeypatch.setattr(platform_compat, "memory_pressure_level", lambda: level)
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    seen: list[float] = []

    def _memory(*_a: Any, min_gb: float | None = None, **_kw: Any) -> tuple[bool, float]:
        seen.append(round(float(min_gb or 0.0), 3))
        return free

    monkeypatch.setattr("kiro_crew.subagent.check_memory_available", _memory)
    _events_while_the_spawn_runs(harness, mgr)
    info, events, sel = harness._spawn_capturing_queued(mgr, parent_session_key=parent)
    outcomes = [c[1]["outcome"] for c in sel.return_value.log_tool_invocation.call_args_list]
    return {
        "queued": None if info is None else info.queued,
        "reason": None if info is None else info.queued_reason,
        "done": None if info is None else info.done,
        "error": None if info is None else info.error,
        "events": [e.get("reason") for e in events],
        "outcomes": outcomes,
        "min_gb": seen,
        "queue": len(mgr._queue),
    }


def _events_while_the_spawn_runs(harness: Any, mgr: Any) -> None:
    """Record a ``subagent_queued`` emit only while the spawn's own task runs.

    A started run outlives that task: ``asyncio.run`` cancels it, and its recovery
    and slot release emit queue-depth frames in the shutdown window, whose length
    is host load. Main's values hold no such frame; this keeps them out.

    Its recovery run can stay suspended behind the closed loop, and the finalizer of that
    run pumps the queue from whatever a later test is doing when garbage collection runs.
    Inside ``ThreadPoolExecutor.submit`` a start there submits too and deadlocks on
    submit's own lock, so nothing starts once the spawn's task is done.
    """
    spawn, sink = mgr.spawn, harness._queued_sink
    owner: list[Any] = []

    def _spawn(*a: Any, **k: Any) -> Any:
        if owner and owner[0].done():
            return None
        owner.append(asyncio.current_task())
        return spawn(*a, **k)

    def _sink() -> tuple[list[dict[str, Any]], Any]:
        events, on_event = sink()

        async def _while_owned(etype: str, info: Any, extra: dict[str, Any]) -> None:
            if owner and not owner[0].done():
                await on_event(etype, info, extra)

        return events, _while_owned

    mgr.spawn = _spawn
    harness._queued_sink = _sink


def _tree_case() -> list[Any]:
    """More starts than the cap, a queued root, the root reserve and a resume."""
    from overload_fakes import ManagerHarness

    from kiro_crew.subagent_manager.admission import FairnessSettings

    async def run() -> list[Any]:
        hz = ManagerHarness(2, FairnessSettings())
        await hz.mgr.wait_taskq_ready()
        steps: list[Any] = []
        try:
            s = hz.spawn("S", parent="dash:1")
            await hz.settle()
            r1 = hz.spawn("R1", parent="dash:other")
            r2 = hz.spawn("R2", parent="dash:other")
            await hz.settle()
            steps.append(["over_cap", hz.state(s), hz.state(r1), hz.state(r2)])
            hz.block_in_spawn_sub_agents(s, "call-s")
            a = hz.child_of(s, "A")
            await hz.settle()
            view = hz.mgr._admission.capacity_view()
            steps.append(
                ["reserve", hz.state(s), hz.state(a), hz.state(r2), view.root_slot, view.any_slot]
            )
            await hz.end(a)
            steps.append(["resume", hz.state(s), hz.live(s)._slot_released, hz.state(r2)])
            await hz.end(s)
            steps.append(["queued_runs", hz.state(r2)])
            await hz.end(r1)
            await hz.end(r2)
            steps.append(["done", hz.mgr._running_count, hz.store.count_by_state()])
        finally:
            hz.close()
        return steps

    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        return asyncio.run(run())


def _shared_case(tmp_path: Any) -> dict[str, Any]:
    """A start on a KAS parent's own process, below and at the per-parent bound."""
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
    from kiro_crew.providers.acp import AcpProvider
    from kiro_crew.subagent import SubagentInfo, SubagentManager
    from kiro_crew.subagent_manager.run_start import KAS_SHARED_CHILDREN_PER_PARENT

    cfg = MagicMock()
    cfg.agent.session_sharing = True
    cfg.agent.sandbox = "standard"
    cfg.agent.role_models = {}
    cfg.agent.role_efforts = {}
    cfg.resolve_session_effort = MagicMock(return_value="")
    out: dict[str, Any] = {}
    with patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=cfg):
        for label, backend in (("kas", ACP_BACKEND_KAS), ("kiro", ACP_BACKEND_KIRO)):
            runtime = AcpRuntime(work_dir=tmp_path, sandbox_mode="standard", acp_backend=backend)
            runtime._process = object()  # type: ignore[assignment]
            runtime._agent_capabilities = {"sessionCapabilities": {"close": {}, "delete": {}}}
            runtime._harness.bundle_engine_version = "0.66.127"
            provider = AcpProvider(acp_backend=backend)
            handle = AcpSessionHandle("sess_5d1c2b3a-4e5f-4a6b-8c7d-9e0f1a2b3c4d", None, runtime)
            provider._client = AcpSessionProvider(handle, runtime)  # type: ignore[assignment]
            sessions = MagicMock()
            sessions.get_provider = MagicMock(return_value=provider)
            sessions.is_session_sharing_eligible = MagicMock(
                side_effect=lambda _k, p=provider: p.is_session_sharing_eligible
            )
            sessions.aws_profile_split_possible = MagicMock(return_value=False)
            sessions._subagent_runtimes = {}
            mgr = SubagentManager(sessions=sessions, ctx_builder=MagicMock(), is_yolo=lambda: True)
            try:
                mgr._get_parent_runtime = MagicMock(return_value=runtime)  # type: ignore
                rows = []
                for live in (KAS_SHARED_CHILDREN_PER_PARENT - 1, KAS_SHARED_CHILDREN_PER_PARENT):
                    for key in [k for k in mgr._agents if k.startswith("s")]:
                        del mgr._agents[key]
                    for n in range(live):
                        sib = SubagentInfo(
                            id=f"s{n}", task="t", parent_session_key="dashboard:p", agent="kirocrew"
                        )
                        sib._session_sharing = True
                        mgr._agents[sib.id] = sib
                    info = SubagentInfo(
                        id=f"new{live}",
                        task="t",
                        parent_session_key="dashboard:p",
                        agent="kirocrew",
                    )
                    mgr._agents[info.id] = info
                    plan = mgr._sharing_plan(info, cfg=cfg)
                    rows.append(
                        [
                            live,
                            mgr._should_use_session_sharing(info),
                            plan.shared,
                            plan.reason,
                            mgr._run_events._kas_shared_slot_taken(info),
                        ]
                    )
                    del mgr._agents[info.id]
                    rows.append(_shared_spawn(mgr))
                out[label] = rows
            finally:
                mgr.close() if hasattr(mgr, "close") else None
    return out


def _shared_spawn(mgr: Any) -> list[Any]:
    """A spawn on the parent's process: priced at the shared start's price."""
    seen: list[float] = []

    def _memory(*_a: Any, min_gb: float | None = None, **_kw: Any) -> tuple[bool, float]:
        seen.append(round(float(min_gb or 0.0), 3))
        return True, 32.0

    async def go() -> Any:
        mgr._is_yolo = lambda: True
        with (
            patch("kiro_crew.subagent.KiroCrewConfig") as cfg,
            patch("kiro_crew.subagent.sel") as sel,
            patch("kiro_crew.subagent.check_memory_available", side_effect=_memory),
        ):
            cfg.load.return_value.agent.spawn_min_memory_gb = 4.0
            cfg.load.return_value.agent.subagent_cost_gb = 0.5
            sel.return_value.log_tool_invocation = MagicMock()
            info = mgr.spawn(task="t", parent_session_key="dashboard:p")
        return None if info is None else [info.queued, info.queued_reason]

    got = asyncio.run(go())
    for key in [k for k, v in mgr._agents.items() if v.task == "t" and not k.startswith("s")]:
        mgr._agents.pop(key, None)
    return ["spawn", got, seen]


def _spawn_async_case(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The production spawn route: ``spawn_async`` on a manager with a task store,
    which runs ``prepare_spawn`` before the row is written. Queued by the stagger, so
    no run starts that would outlive the loop."""
    from kiro_crew import platform_compat

    harness = _TestSpawnAdmissionGateHarness()
    mgr = harness._mgr()
    mgr._is_yolo = lambda: True
    mgr._last_spawn_ts = time.monotonic()
    mgr._spawn_stagger_secs = 3600.0
    monkeypatch.setattr(platform_compat, "memory_pressure_level", lambda: None)
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)

    async def go() -> list[Any]:
        with (
            patch("kiro_crew.subagent.KiroCrewConfig") as cfg,
            patch("kiro_crew.subagent.sel") as sel,
            patch("kiro_crew.subagent.check_memory_available", return_value=(True, 32.0)),
        ):
            cfg.load.return_value.agent.spawn_min_memory_gb = 4.0
            cfg.load.return_value.agent.subagent_cost_gb = 0.5
            sel.return_value.log_tool_invocation = MagicMock()
            has_store = mgr._admission.taskq_store() is not None
            info = await mgr.spawn_async("t", parent_session_key="sess-1")
            row = None if info is None else [info.queued, info.queued_reason, info.error]
        await mgr.cancel_all()
        return [has_store, row]

    got = asyncio.run(go())
    return {"store": got[0], "info": got[1]}


def _turn_seams_case() -> dict[str, Any]:
    """The turn body's shared-slot check, dependency park and retry sleep."""
    from kiro_crew.subagent_manager import turn_session

    calls: list[Any] = []

    class _Turn:
        def __init__(self, taken: bool) -> None:
            self.taken = taken

        def _kas_shared_slot_taken(self, info: Any) -> bool:
            calls.append(["taken", info])
            return self.taken

    class _Manager:
        async def _yield_for_dependency(self, info: Any, signal: Any) -> str:
            calls.append(["yield", info, signal])
            return "parked"

    async def _sleep(delay: float) -> None:
        calls.append(["sleep", delay])

    async def go() -> dict[str, Any]:
        out: dict[str, Any] = {}
        # Main has no such functions: its turn body (run_turn.py) inlined each answer.
        if hasattr(turn_session, "may_take_slot"):
            out["shared"] = [turn_session.may_take_slot(_Turn(t), "info-1") for t in (False, True)]
            out["park"] = await turn_session.park_for_dependency(
                "subagent:a1", _Manager(), "info-1", "sig-429"
            )
            with patch("asyncio.sleep", _sleep):  # flake-ok: records the retry delay, no wait
                await turn_session.sleep_before_retry("subagent:a1", 2.5)
        else:
            out["shared"] = [not _Turn(t)._kas_shared_slot_taken("info-1") for t in (False, True)]
            out["park"] = await _Manager()._yield_for_dependency("info-1", "sig-429")
            with patch("asyncio.sleep", _sleep):  # flake-ok: records the retry delay, no wait
                await asyncio.sleep(2.5)
        out["calls"] = calls
        return out

    return asyncio.run(go())


def scenario_admission(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    cases = {
        "tree": _tree_case(),  # first: the gate cases below share the data home's store
        "starts": _gate_case(monkeypatch, free=(True, 32.0)),
        "queued_by_stagger": _gate_case(monkeypatch, free=(True, 32.0), stagger=True),
        "over_cap": _gate_case(monkeypatch, free=(True, 32.0), full=3),
        "floor": _gate_case(monkeypatch, free=(False, 3.0)),
        "unmeasurable": _gate_case(monkeypatch, free=(True, -1.0), stagger=True),
        "pressure_hold": _gate_case(monkeypatch, free=(True, 8.0), busy=True, level=2),
        "pressure_nested": _gate_case(
            monkeypatch, free=(True, 8.0), busy=True, level=2, parent="subagent:busy"
        ),
        "spawn_async_queued": _spawn_async_case(monkeypatch),
        "turn_seams": _turn_seams_case(),
        "shared": _shared_case(tmp_path),
    }
    return _plain(cases)


# ── 2. the spawn handlers and tools ──────────────────────────────────────────


def _info(**kw: Any) -> Any:
    base: dict[str, Any] = {
        "id": "a1",
        "task": "do it",
        "done": False,
        "error": "",
        "error_code": "",
        "queued": False,
        "queued_reason": "",
        "queued_reason_detail": "",
        "user_stopped": False,
        "parent_session_key": "dashboard:chat-1",
    }
    base.update(kw)
    return types.SimpleNamespace(**base)


def _mgr(**kw: Any) -> Any:
    mgr = MagicMock()
    mgr.max_concurrent = 4
    mgr.all_agents = []
    mgr._agents = {}
    mgr._tasks = {}
    mgr.get.return_value = None
    for key, val in kw.items():
        setattr(mgr, key, val)
    return mgr


def _handlers_case() -> dict[str, Any]:
    from handlers_messaging_coverage_helpers import _payload, _Req, _run, _state

    import kiro_crew.dashboard.handlers.messaging as mod

    body = {"task": "x", "forecast_n": 3, "mcp_servers": ["slack"]}
    out: dict[str, Any] = {}
    for name, ret in (
        ("ok", _info(id="r1")),
        ("none", None),
        ("queued_low", _info(id="q1", queued=True, queued_reason="low_memory")),
        ("queued_cap", _info(id="q2", queued=True, queued_reason="concurrency_limit")),
        ("rejected", _info(done=True, error="cwd not allowed")),
        ("stopped", _info(id="q3", queued=True, done=True, user_stopped=True)),
    ):
        mgr = _mgr()
        mgr.spawn.return_value = ret
        resp = _run(mod.api_spawn, _Req(_state(subagents=mgr), dict(body)))
        out[f"spawn_{name}"] = [
            resp.status,
            _payload(resp),
            sorted(mgr.spawn.call_args.kwargs) if mgr.spawn.call_args else None,
        ]
    for name, ret in (("ok", _info(id="run2")), ("none", None)):
        mgr = _mgr()
        mgr.continue_conversation.return_value = ret
        req = _Req(_state(subagents=mgr), dict(body), match_info={"agent_id": "conv1"})
        resp = _run(mod.api_spawn_continue, req)
        call = mgr.continue_conversation.call_args
        out[f"continue_{name}"] = [resp.status, _payload(resp), sorted(call.kwargs)]
    from kiro_crew.dashboard.handlers import spawn_resume

    with patch("kiro_crew.resource_status.adaptive_state", return_value={}):
        resp = asyncio.run(spawn_resume.api_spawn_adaptive(None))  # type: ignore[arg-type]
    out["adaptive"] = [resp.status, sorted(json.loads(resp.text))]
    return out


def _tools_case() -> dict[str, Any]:
    from kiro_crew import mcp_core

    bodies: list[Any] = []
    gets: list[str] = []

    def _post(path: str, body: dict) -> dict:
        bodies.append([path, sorted(k for k in body if k != "batch_id")])
        if path.startswith("/api/spawn/") and path.endswith("/continue"):
            return {"id": "run2", "conversation": "conv1", "status": "spawned"}
        return {"id": f"a{len(bodies)}", "status": "spawned", "forecast": "f"}

    def _get(path: str, *_a: Any, **_k: Any) -> dict:
        gets.append(path)
        return {}

    with (
        patch.object(mcp_core, "_post", side_effect=_post),
        patch.object(mcp_core, "_get", side_effect=_get),
        patch.object(mcp_core, "_resolve_session_key", return_value="dashboard:chat-1"),
        patch.object(mcp_core, "sel", MagicMock()),
    ):
        run = mcp_core._call_tool("spawn_run", {"tasks": ["one", "two"]})
        cont = mcp_core._call_tool("spawn_continue", {"conversation": "conv1", "task": "more"})
        mcp_core._call_tool("resource_status", {})  # its text reads the live host: not kept
    return {
        "bodies": bodies,
        "gets": gets,
        "run_text": "forecast" in str(run),
        "continue_text": str(cont),
    }


def scenario_spawn(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return _plain({"handlers": _handlers_case(), "tools": _tools_case()})


# ── 3. the workflow pool, runner and service ─────────────────────────────────


class _WfProvider:
    def __init__(self, key: str) -> None:
        self.key = key

    def set_delete_delay(self, *_a: Any, **_k: Any) -> None:
        return None

    async def new_conversation(self) -> None:
        return None

    def is_process_alive(self) -> bool:
        return True


class _WfSessions:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def get_or_create(self, key: str, **kw: Any) -> tuple[Any, bool, bool]:
        self.calls.append(["get_or_create", key.split(":")[0], sorted(kw)])
        return _WfProvider(key), True, False

    def release(self, key: str, *, cleanup: bool = False) -> None:
        self.calls.append(["release", key.split(":")[0]])

    async def destroy(self, key: str) -> None:
        self.calls.append(["destroy", key.split(":")[0]])

    async def recycle_if_sandbox_tightened(self, key: str) -> bool:
        return False

    async def reset(self, key: str, *, ends_conversation: bool = False) -> None:
        self.calls.append(["reset", key.split(":")[0], ends_conversation])

    async def end_children_for(self, key: str) -> None:
        self.calls.append(["end_children", key.split(":")[0]])

    async def run_identity_check(self) -> None:
        self.calls.append(["identity_check"])

    def is_retiring(self, key: str) -> bool:
        return False


_NOW = "2026-06-18T00:00:00Z"
#: ``ctx.agent``, then one ``parallel`` past the fabric's per-call bound (main has none).
_SCRIPT = (
    'META = {"name": "demo", "description": "d"}\n'
    "async def workflow(ctx):\n"
    "    r = await ctx.agent('hello')\n"
    "    async def one():\n"
    "        return 1\n"
    "    ones = await ctx.parallel([one] * 4097)\n"
    "    return {'said': r, 'n': sum(ones)}\n"
)


async def _echo(prompt: str, opts: dict) -> str:
    return f"echo:{prompt}"


class _WfAuthorSessions(_WfSessions):
    async def get_or_create(self, key: str, **kw: Any) -> tuple[Any, bool, bool]:
        self.calls.append(["get_or_create", key.split(":")[0], sorted(kw)])
        raise ValueError("no session")  # not retryable: author re-raises at once


async def _service_case(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """One ``WorkflowService`` run's executor and an author-in-run's start."""
    import kiro_crew.workflows.agent_pool as agent_pool
    from kiro_crew.workflows import service as service_mod

    pools: list[Any] = []
    real_pool = agent_pool.WorkerPool

    def _pool(*a: Any, **kw: Any) -> Any:
        made = real_pool(*a, **kw)
        pools.append(made)
        return made

    monkeypatch.setattr(agent_pool, "WorkerPool", _pool)
    admission = MagicMock()
    svc = service_mod.WorkflowService(
        sessions=_WfSessions(), persist=False, task_admission=admission, _load_persisted=False
    )
    out: dict[str, Any] = {}
    try:
        svc._runner("wf_s", session_key="dashboard:c")
        # The lane the run's calls admit through: main's shared one takes no
        # ``with_lane``; a width gives the run a lane of its own.
        out["admission"] = [[c[0], [repr(x) for x in c[1]]] for c in admission.mock_calls]
        # Main's pool has neither knob: nothing ahead, no spare.
        out["pools"] = [
            [p._max_workers, bool(getattr(p, "_prepare_ahead", False)), getattr(p, "_spare", 0)]
            for p in pools
        ]
        for p in pools:
            await p.shutdown()
        author_sessions = _WfAuthorSessions()
        svc._sessions = author_sessions
        scope = MagicMock()
        scope.run_id = "wf_a"
        scope.prepare = AsyncMock()
        try:
            await svc.author("say hi", _memory_scope=scope)
            out["author"] = "returned"
        except Exception as exc:  # noqa: BLE001 -- the startup failure is the answer
            out["author"] = [type(exc).__name__, str(exc)]
        out["author_calls"] = author_sessions.calls
    finally:
        close = getattr(svc, "close", None)
        if close is not None:
            res = close()
            if asyncio.iscoroutine(res):
                await res
    return out


def scenario_workflow(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    import kiro_crew.dashboard.handlers.usage as usage_mod
    import kiro_crew.workflows.agent_exec as agent_exec
    import kiro_crew.workflows.agent_pool as agent_pool
    from kiro_crew.workflows import runner

    async def _stream(provider: Any, message: str, **_kw: Any) -> str:
        return f"reply:{message}"

    async def _vet(**kw: Any) -> Any:
        return kw.get("cwd")

    for module in (agent_exec, agent_pool):
        monkeypatch.setattr(module, "stream_and_collect", _stream)
        monkeypatch.setattr(module, "vet_step_spawn", _vet)
    rows: list[Any] = []
    monkeypatch.setattr(
        usage_mod, "_write_token_record", lambda record, now: rows.append(record["slot"])
    )

    async def run() -> dict[str, Any]:
        pooled = _WfSessions()
        fn, pool = agent_pool.build_pooled_agent_fn(
            pooled, run_id="wf_p", default_agent="researcher", default_model="m1", max_identities=1
        )
        try:
            replies = [
                await fn("default", {}),
                await fn("again", {}),
                await fn("override", {"model": "m2"}),
                await fn("overflow", {"model": "m3"}),
            ]
        finally:
            await pool.shutdown()
        cold = _WfSessions()
        cold_fn = agent_exec.build_agent_fn(
            cold, run_id="wf_c", default_agent="researcher", default_model="m1"
        )
        replies.append(await cold_fn("cold", {}))
        res = await runner.WorkflowRunner(agent_fn=_echo).run(_SCRIPT, run_id="wf_r", now=_NOW)
        return {
            "run": [res.ok, res.result, [e.type for e in res.events]],
            "replies": replies,
            "pooled": pooled.calls,
            "cold": cold.calls,
            "rows": [str(r).split(":")[0] for r in rows],
            "width": (
                [runner.run_width(None), runner.run_width(3)]
                if hasattr(runner, "run_width")
                else [4, 3]
            ),
            "service": await _service_case(monkeypatch),
        }

    return _plain(asyncio.run(run()))


# ── 4. the task runner's start ───────────────────────────────────────────────


def scenario_task(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from handlers_taskrunner_coverage_helpers import _body, _request, _runner, _state
    from taskrunner_switch_helpers import turn_task_runner_on

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.handlers.taskrunner import api_taskrunner_start
    from kiro_crew.taskrunner_parts import run_inputs

    turn_task_runner_on()  # a new install starts with Task Runner off
    out: dict[str, Any] = {}
    for name, extra in (
        ("plain", {}),
        ("named", {"mcp_servers": ["slack"]}),
        ("bad", {"mcp_servers": "x"}),
    ):
        runner = _runner(tmp_path)
        resp = asyncio.run(
            api_taskrunner_start(
                _request(_state(runner), json_body={"spec": "__inline__:# t", **extra})
            )
        )
        call = runner.start_background.await_args
        reply = dict(_body(resp))
        reply["spec"] = str(reply.get("spec", "")).startswith(str(tmp_path))  # a fresh name
        out[name] = [resp.status, reply, None if call is None else sorted(call.kwargs)]
    cfg = KiroCrewConfig()
    out["clamp"] = [
        run_inputs._clamp_parallel_steps(req, cfg, auto_cap=4) for req in (None, 0, 2, 9)
    ]
    return _plain(out)


# ── 5. the rest ──────────────────────────────────────────────────────────────


def scenario_rest(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from kiro_crew.agent_discovery import agent_welcome_message, clear_list_agents_cache
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.subagent import SubagentInfo, SubagentManager
    from kiro_crew.subagent_parts import config_surface

    host_memory = importlib.import_module("kiro_crew.subagent_parts.host_memory")

    cfg = KiroCrewConfig()
    out: dict[str, Any] = {}
    terms: list[Any] = []
    cfg.agent.spawn_min_memory_gb = 0.0
    for term, auto_max in ((None, 8), (2, 8), (6, 8), (50, 8), (50, 1)):
        cfg.agent.subagent_auto_max = auto_max
        # Through the facade, as main's own tests patch it: the composed functions read
        # their names from ``kiro_crew.subagent``, so a patch on the owner never reaches.
        monkeypatch.setattr(
            "kiro_crew.subagent._host_mem_term", lambda _c, settled=False, t=term: t
        )
        terms.append(
            [host_memory.compute_memory_sized_parallel_cap(cfg), host_memory._auto_ceiling(cfg)]
        )
    out["sizing"] = terms
    cfg.agent.subagent_auto_max = 8
    out["fields"] = [repr(v) for v in config_surface._sizing_fields(cfg)]
    watched: list[Any] = []

    def _watch(owner: Any, *paths: str, name: str = "") -> Any:
        watched.append([name, list(paths)])
        return None

    monkeypatch.setattr(live, "watch_object", _watch)
    sessions = MagicMock()
    sessions.get_agent_selection.return_value = ("template", "")
    sessions.reset = AsyncMock()
    mgr = SubagentManager(sessions=sessions, ctx_builder=MagicMock(), max_concurrent=3)
    out["manager"] = [watched, mgr.max_concurrent]
    info = SubagentInfo(id="x", task="t", parent_session_key="sess-1")
    out["record"] = [info.id, info.queued, info.done, info.memory_mode]
    home = tmp_path / "home"
    agents = home / ".kiro" / "agents"
    agents.mkdir(parents=True)
    (agents / "helper.json").write_text(json.dumps({"name": "helper", "welcomeMessage": "hi"}))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    clear_list_agents_cache()
    out["welcome"] = [
        agent_welcome_message("helper", agents_dir=agents),
        agent_welcome_message("absent", agents_dir=agents),
    ]
    return _plain(out)


SCENARIOS: dict[str, Callable[..., dict[str, Any]]] = {
    "admission": scenario_admission,
    "spawn": scenario_spawn,
    "workflow": scenario_workflow,
    "task": scenario_task,
    "rest": scenario_rest,
}
TRIPS = {
    "admission": _ADMISSION_TRIPS,
    "spawn": _SPAWN_TRIPS,
    "workflow": _WORKFLOW_TRIPS,
    "task": _TASK_TRIPS,
    "rest": _REST_TRIPS,
}

#: What each scenario gives on main at MAIN_BASE (a ``git archive``, no seam).
MAINS: dict[str, Any] = json.loads(
    (Path(__file__).with_name("runtime_fabric_l4_off_mains.json")).read_text(encoding="utf-8")
)


@pytest.mark.parametrize("family", list(SCENARIOS))
def test_the_off_family_answers_mains_value_and_reads_no_fabric_code(
    family: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    with monkeypatch.context() as trips:  # undone before any fixture's teardown reads
        hits = _trip(trips, TRIPS[family])
        got = SCENARIOS[family](tmp_path, monkeypatch)
    assert hits == []
    assert got == _mains_here(family)


def _mains_here(family: str) -> Any:
    """``MAINS[family]`` as main answers on this platform.

    Main's gate audits a memory guard that did not run on Linux and macOS only, and
    leaves Windows quiet (``admission/gate.py``), so there the unmeasurable start
    logs no ``memory_check_unavailable``. Everything else is compared as recorded.
    """
    from kiro_crew import platform_compat

    want = MAINS[family]
    if family == "admission" and not (platform_compat.IS_LINUX or platform_compat.IS_MACOS):
        want = {**want, "unmeasurable": {**want["unmeasurable"], "outcomes": []}}
    return want
