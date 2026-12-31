"""The steps a session start adds inside its ``session_new`` / ``session_load`` phase.

``kirocrew.session.startup.duration`` has one point per entry of the provider start's
phase map. ``AcpRuntime.create_session`` and ``load_session`` add their own steps to
that map (``<parent>.compose``, ``.gate_wait`` on a new session, ``.rpc``, ``.mode``,
``.mcp_ready``, and ``<parent>.compose.<step>`` inside ``compose``), and the provider adds
the backoff between load attempts (``session_load.retry``). The runtime tests drive the
real start over a fake transport; the provider tests drive the provider's real start over
a runtime double.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _make_runtime, _replying_send

from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.runtime import AcpRuntimeError
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
    METHOD_SET_MODE,
)
from kiro_crew.providers import acp as acp_facade
from kiro_crew.providers import acp_runtime_start
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.ids import UNALLOCATABLE_PID

_PARENT = {"create": "session_new", "load": "session_load"}
_REQUEST = {"create": METHOD_SESSION_NEW, "load": METHOD_SESSION_LOAD}


def _rig(monkeypatch, *, refuse_mode: bool = False):
    """A started runtime whose transport answers the start; *seen* holds, for each
    method, the phase names already recorded when that method first went out."""
    rt, _, _ = _make_runtime()
    rt._can_load_session = True
    rt._acp_backend = ACP_BACKEND_KIRO
    phases: dict[str, float] = {}
    seen: dict[str, set[str]] = {}

    async def _send(method, params, timeout=None, **_kwargs):
        seen.setdefault(method, set(phases))
        if method in (METHOD_SESSION_NEW, METHOD_SESSION_LOAD):
            return {"sessionId": "sid-new", "modes": {"currentModeId": "kirocrew"}}
        if method == METHOD_SET_MODE and refuse_mode:
            raise AcpRuntimeError("set_mode refused")
        return {}

    monkeypatch.setattr(rt, "_send_and_await", _send)
    monkeypatch.setattr(
        rt, "send_request", _replying_send(lambda params: rt._session_queues[params["sessionId"]])
    )
    return rt, phases, seen


async def _start(rt, path: str, phases: dict[str, float], **kwargs):
    if path == "create":
        return await rt.create_session(cwd="/work", agent="kirocrew", phases=phases, **kwargs)
    return await rt.load_session(
        "/f.json", "sid-new", cwd="/work", agent="kirocrew", phases=phases, **kwargs
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, before_request",
    [
        (
            "create",
            {
                "session_new.compose",
                "session_new.compose.mcp",
                "session_new.compose.agents",
                "session_new.gate_wait",
            },
        ),
        ("load", {"session_load.compose", "session_load.compose.mcp"}),
    ],
)
async def test_each_step_is_added_when_it_ends(monkeypatch, path, before_request):
    rt, phases, seen = _rig(monkeypatch)
    parent = _PARENT[path]

    await _start(rt, path, phases)

    assert seen[_REQUEST[path]] == before_request
    assert seen[METHOD_SET_MODE] == before_request | {f"{parent}.rpc"}
    assert set(phases) == before_request | {f"{parent}.{s}" for s in ("rpc", "mode", "mcp_ready")}
    assert min(phases.values()) >= 0.0
    for name in before_request:
        if name.startswith(f"{parent}.compose."):
            assert phases[name] <= phases[f"{parent}.compose"]


@pytest.mark.asyncio
async def test_a_bots_new_session_times_its_steering_reads_inside_compose(monkeypatch):
    rt, phases, _ = _rig(monkeypatch)

    await _start(rt, "create", phases, member_context=True)

    assert phases["session_new.compose.steering"] <= phases["session_new.compose"]


@pytest.mark.asyncio
async def test_a_kiro_agent_load_times_its_agent_payload_inside_compose(monkeypatch):
    rt, phases, _ = _rig(monkeypatch)
    rt._acp_backend = ACP_BACKEND_KAS
    seen_by_payload: set[str] = set()

    async def _agents(agent, **_kwargs):
        seen_by_payload.update(phases)
        return SessionExtras(custom_agents=[{"id": agent, "prompt": "p", "tools": []}])

    monkeypatch.setattr(rt, "_kas_custom_agents", _agents)

    await _start(rt, "load", phases)

    assert seen_by_payload == set()
    assert phases["session_load.compose.agents"] <= phases["session_load.compose"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["create", "load"])
async def test_a_start_that_fails_inside_compose_records_none_of_its_steps(monkeypatch, path):
    rt, phases, _ = _rig(monkeypatch)
    # Every step of this path is timed (a Bot's steering, a Kiro Agent load's payload)
    # before the budget read that ends compose raises.
    if path == "load":
        rt._acp_backend = ACP_BACKEND_KAS
    parent = _PARENT[path]

    async def _budget():
        raise RuntimeError("start budget unreadable")

    monkeypatch.setattr(rt, "_session_start_budget", _budget)

    with pytest.raises(RuntimeError, match="start budget unreadable"):
        await _start(rt, path, phases, **({"member_context": True} if path == "create" else {}))

    assert f"{parent}.compose" not in phases
    assert not [name for name in phases if name.startswith(f"{parent}.compose.")]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["create", "load"])
async def test_a_start_that_fails_after_its_request_keeps_the_steps_it_entered(monkeypatch, path):
    rt, phases, _ = _rig(monkeypatch, refuse_mode=True)
    parent = _PARENT[path]

    with pytest.raises(AcpRuntimeError, match="set_mode refused"):
        await _start(rt, path, phases)

    assert {f"{parent}.rpc", f"{parent}.mode"} <= set(phases)
    assert f"{parent}.mcp_ready" not in phases


class _Recorder:
    """The start's ``kirocrew.session.startup.duration`` points, by phase."""

    def __init__(self) -> None:
        self.points: dict[str, float] = {}

    def histogram(self, name, value, *, unit="ms", attrs=None, **_kwargs) -> None:
        if name == "kirocrew.session.startup.duration":
            self.points[(attrs or {})["phase"]] = value

    def counter(self, *_args, **_kwargs) -> None:
        pass


def _kiro_provider(work_dir: str) -> AcpProvider:
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend="")
    provider._client = MagicMock()
    provider._client.backend = ""
    provider._client._work_dir = work_dir
    provider._client._agent = "kirocrew"
    provider._client._sandbox_mode = "auto"
    provider._client._extra_env = {}
    provider._client._mcp_gateway_overlay = None
    provider._client._mcp_gateway_socket = None
    provider._client._resume_session_id = ""
    provider._client._model = "auto"
    return provider


@pytest.mark.asyncio
@pytest.mark.parametrize("resume_sid", ["", "abc-123"])
async def test_a_start_s_steps_are_points_inside_their_parent(monkeypatch, tmp_path, resume_sid):
    parent = "session_load" if resume_sid else "session_new"
    provider = _kiro_provider(str(tmp_path))
    provider._client._resume_session_id = resume_sid
    monkeypatch.setattr(acp_facade, "kiro_sessions_dir", lambda: tmp_path)
    (tmp_path / "abc-123.json").write_text("{}", encoding="utf-8")
    handle = MagicMock(session_id="kiro-sess-1")
    handle.set_model = AsyncMock()

    async def _session(*_args, phases, **_kwargs):
        # The runtime's own step: an entry in the provider's map, as the runtime adds it.
        phases[f"{parent}.rpc"] = phases.get(f"{parent}.rpc", 0.0)
        return handle

    runtime = MagicMock(pid=UNALLOCATABLE_PID)
    runtime.spawn = AsyncMock()
    runtime.kill = AsyncMock()
    runtime.create_session = AsyncMock(side_effect=_session)
    runtime.load_session = AsyncMock(side_effect=_session)
    rec = _Recorder()
    with (
        patch("kiro_crew.providers.acp.AcpRuntime", return_value=runtime),
        patch(
            "kiro_crew.providers.acp.AcpSessionProvider",
            side_effect=lambda handle, runtime, **kw: MagicMock(resumed=bool(resume_sid)),
        ),
        patch("kiro_crew.metrics.provider.get_recorder", return_value=rec),
    ):
        await provider._start_kiro_runtime()

    assert 0.0 <= rec.points[f"{parent}.rpc"] <= rec.points[parent] <= rec.points["total"]
    # The provider keeps the map it filed, for the slow resume's ready line.
    assert provider.start_phases == {p: ms for p, ms in rec.points.items() if p != "total"}


@pytest.mark.asyncio
async def test_the_backoff_between_load_attempts_is_session_load_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(acp_runtime_start, "_RESUME_BACKOFF_BASE_S", 0.0)
    provider = _kiro_provider(str(tmp_path))
    handle = object()
    runtime = MagicMock()
    runtime.is_alive.return_value = True
    # The lock-file race a dying holder leaves: transient, so the load is retried.
    race = "Failed to start session: failed to re-read lock file: No such file or directory"
    runtime.load_session = AsyncMock(side_effect=[RuntimeError(race), handle])
    phases: dict[str, float] = {}

    got = await provider._load_session_with_retry(
        runtime, "/s.json", "sid", None, None, phases=phases
    )

    assert got is handle
    assert set(phases) == {"session_load.retry"}
    assert phases["session_load.retry"] >= 0.0
    assert [c.kwargs["phases"] for c in runtime.load_session.await_args_list] == [phases, phases]
