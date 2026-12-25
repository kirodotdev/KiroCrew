"""A goose session on a shared process is held to its agent spec as on its own process.

goose never reads ``toolsSettings``: Crew's gate refuses what a spec's shell and write
allowlists do not cover, from what each permission request carries. With the runtime
fabric on, cron runs, app turns and workflow steps may share a goose process, so its
sessions' requests carry the allowlists too, and the process runs on a goose home Crew
builds, where every shell and write call asks. With the fabric off the shared process is
main's preview.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from test_goose_session_home import (
    _AGENT,
    _FRAMES,
    _LIVE_COMMAND,
    _OPTIONS,
    _SHELL,
    _WRITE,
    _auto_refusal,
    _client,
    _live_shell_request,
    _user_home,
    _write_request,
    _write_spec,
)
from test_goose_shared_runtime import _goose_runtime, _modes, _Plane

from kiro_crew.acp.harness import SpawnContext
from kiro_crew.acp.harness import goose as goose_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.harness.base import HarnessAdapter
from kiro_crew.acp.runtime_spawn_launch import _point_private_state_at_scratch, _seed_private_state
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError
from kiro_crew.acp.types import AcpEvent, JsonRpcMessage
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_GOOSE,
    ACP_BACKENDS_CHAT_RUNTIME_SHARING,
    ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS,
)
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp

_posix = pytest.mark.skipif(os.name == "nt", reason="a goose home is built on POSIX hosts only")
_CRON = "cron:probe"


@pytest.fixture(autouse=True)
def _no_host_profile(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    """No governance profile on the host decides any of these calls."""
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)
    gp.reset_store()
    yield
    gp.reset_store()
    ctx_mod.reset_context()


# ── One shared session's permission requests ───────────────────────────────────────


def _live_frames() -> list[dict[str, Any]]:
    text = (_FRAMES / "turn-live.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()[1:]]


_SID = next(
    f["params"]["sessionId"]
    for f in _live_frames()
    if f.get("method") == "session/request_permission"
)


def _shared(work_dir: Path, *, load: bool = False) -> tuple[Any, Any]:
    """A cron session opened (or restored) on a shared goose process."""
    runtime = _goose_runtime(_Plane({"sessionId": _SID, "modes": _modes("approve")}))
    if load:
        runtime._can_load_session = True
        start = runtime.load_session("", _SID, cwd=str(work_dir), agent=_AGENT, session_key=_CRON)
    else:
        start = runtime.create_session(cwd=str(work_dir), agent=_AGENT, session_key=_CRON)
    return runtime, asyncio.run(start)


def _shell_request(handle: Any) -> AcpEvent:
    """The live capture's shell call, asked on *handle*."""
    for frame in _live_frames():
        if frame.get("method") == "session/update":
            handle._handle_update_frame(
                JsonRpcMessage(method="session/update", params=frame["params"])
            )
        elif frame.get("method") == "session/request_permission":
            event = handle._build_permission_event(
                JsonRpcMessage(id=frame["id"], method=frame["method"], params=frame["params"])
            )
            assert event is not None
            return event
    raise AssertionError("no permission request in the capture")


def _measured(handle: Any, tool: str, extension: str, raw: dict[str, Any]) -> AcpEvent:
    """goose 1.61.1's frames for *tool*, as ``test_goose_session_home`` replays them."""
    call = {"toolCallId": f"call-{tool}", "status": "pending", "title": tool, "rawInput": raw}
    meta = {"goose": {"toolCall": {"toolName": tool, "extensionName": extension}}}
    update = {**call, "sessionUpdate": "tool_call", "_meta": meta}
    handle._handle_update_frame(
        JsonRpcMessage(method="session/update", params={"sessionId": _SID, "update": update})
    )
    params = {"sessionId": _SID, "toolCall": {**call, "kind": "other"}, "options": _OPTIONS}
    event = handle._build_permission_event(
        JsonRpcMessage(id=f"req-{tool}", method="session/request_permission", params=params)
    )
    assert event is not None
    return event


def _stamps(event: AcpEvent) -> tuple[Any, Any, str]:
    return event.spec_shell_allowlist, event.spec_write_allowlist, event.spec_write_cwd


@pytest.mark.parametrize("load", [False, True], ids=["new", "restored"])
def test_rf_row_64_a_shared_goose_cron_is_refused_an_unlisted_command(
    tmp_path, agents_dir, runtime_fabric_on, load
) -> None:
    _write_spec(agents_dir, _SHELL)
    own = _live_shell_request(_client(tmp_path))
    event = _shell_request(_shared(tmp_path, load=load)[1])
    assert _stamps(event) == _stamps(own) == (("git status",), None, str(tmp_path))
    reason = _auto_refusal(event)
    assert reason is not None and "denyByDefault" in reason
    assert reason == _auto_refusal(own)


def test_rf_row_64_a_shared_goose_cron_still_runs_a_listed_command(
    tmp_path, agents_dir, runtime_fabric_on
) -> None:
    _write_spec(agents_dir, {"shell": {"denyByDefault": True, "allowedCommands": [_LIVE_COMMAND]}})
    assert _auto_refusal(_shell_request(_shared(tmp_path)[1])) is None


@pytest.mark.parametrize("tool", ["write", "edit"])
def test_rf_row_64_a_shared_goose_cron_writes_only_inside_the_allowed_paths(
    tmp_path, agents_dir, runtime_fabric_on, tool
) -> None:
    _write_spec(agents_dir, _WRITE)
    handle = _shared(tmp_path)[1]
    body = {"before": "a", "after": "b"} if tool == "edit" else {"content": "x\n"}
    outside, inside = tmp_path / "src" / "a.py", tmp_path / "docs" / "a.md"
    refused = _measured(handle, tool, "developer", {"path": str(outside), **body})
    assert _stamps(refused) == _stamps(_write_request(_client(tmp_path), tool, outside))
    reason = _auto_refusal(refused)
    assert reason is not None and "fallbackAction" in reason
    assert (
        _auto_refusal(_measured(handle, tool, "developer", {"path": str(inside), **body})) is None
    )


def test_rf_row_64_neighbours_on_one_process_keep_their_own_allowlists(
    tmp_path, agents_dir, runtime_fabric_on
) -> None:
    """The lists are each session's: a neighbour whose spec sets none is not restricted."""
    _write_spec(agents_dir, _SHELL)
    open_spec = {"name": "open", "prompt": "p", "tools": ["*"], "mcpServers": {}}
    (agents_dir / "open.json").write_text(json.dumps(open_spec), encoding="utf-8")
    plane = _Plane({"sessionId": _SID, "modes": _modes("approve")})
    runtime = _goose_runtime(plane)

    async def _both() -> tuple[Any, Any]:
        first = await runtime.create_session(
            cwd=str(tmp_path), agent=_AGENT, session_key="cron:one"
        )
        plane._response = {"sessionId": "s-open", "modes": _modes("approve")}
        second = await runtime.create_session(
            cwd=str(tmp_path), agent="open", session_key="cron:two"
        )
        return first, second

    first, second = asyncio.run(_both())
    assert first.spec_shell_allowlist == ("git status",)
    assert second.spec_shell_allowlist is None and second.spec_write_allowlist is None


def test_rf_row_64_a_withheld_array_still_reads_the_spec(
    tmp_path, agents_dir, runtime_fabric_on
) -> None:
    """goose's own shell runs with no MCP array, so its spec is read all the same."""
    _write_spec(agents_dir, {**_SHELL, **_WRITE})
    harness = harness_for(ACP_BACKEND_GOOSE)
    handle = _Handle()

    async def _run() -> None:
        state = await _prepare(harness, tmp_path)
        await harness.adopt_session_spec(state, None)
        harness.bind_session_handle(state, handle)

    asyncio.run(_run())
    assert handle.spec_shell_allowlist == ("git status",)
    assert (
        handle.spec_write_allowlist
        == _write_request(_client(tmp_path), "write", tmp_path / "a").spec_write_allowlist
    )


class _Handle:
    """What the harness stamps, at the handle's own defaults."""

    spec_shell_allowlist: Any = None
    spec_write_allowlist: Any = None
    spec_write_cwd = ""


async def _prepare(harness: Any, work_dir: Path) -> Any:
    return await harness.prepare_session(
        work_dir=work_dir,
        agent=_AGENT,
        model="",
        session_key=_CRON,
        channel_id="",
        memory_mode="persistent",
    )


def test_rf_row_64_main_s_goose_marker_takes_no_allowlist(
    tmp_path, agents_dir, monkeypatch
) -> None:
    """Fabric off: the handle keeps its defaults, as with main's harness."""
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    _write_spec(agents_dir, _SHELL)
    harness = harness_for(ACP_BACKEND_GOOSE)
    handle = _Handle()

    async def _run() -> None:
        state = await _prepare(harness, tmp_path)
        assert type(state) is goose_mod._GooseSession
        await harness.adopt_session_spec(state, {"toolsSettings": _SHELL})
        harness.bind_session_handle(state, handle)

    asyncio.run(_run())
    assert vars(handle) == {}


def test_every_sharing_harness_crew_enforces_the_spec_on_stamps_its_handle() -> None:
    """Crew's gate reads the allowlists off the request, so a harness in both sets that
    leaves the base hooks in place would run a shared session's calls unjudged."""
    both = ACP_BACKENDS_CHAT_RUNTIME_SHARING & ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS
    assert ACP_BACKEND_GOOSE in both
    for backend in sorted(both):
        kind = type(harness_for(backend))
        for hook in ("adopt_session_spec", "bind_session_handle"):
            assert getattr(kind, hook) is not getattr(HarnessAdapter, hook), (backend, hook)


# ── The process's goose home ───────────────────────────────────────────────────────


def _plan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    async def _resolved(backend: str) -> tuple[str, list[str], str, str]:
        return "goose", ["goose", "acp"], "goose acp", "goose"

    async def _no_mask(preflight: Any, backend: str, mode: str) -> tuple[str, ...]:
        return ()

    monkeypatch.setattr(goose_mod.launch_mod, "resolve_self_served_launch", _resolved)
    monkeypatch.setattr(goose_mod.launch_mod, "_run_preflight_bounded", _no_mask)
    ctx = SpawnContext(
        agent=_AGENT, work_dir=tmp_path, model=None, environ={}, home=tmp_path, session=None
    )
    return asyncio.run(harness_for(ACP_BACKEND_GOOSE).resolve_spawn(ctx))


def _child_env(plan: Any, env: dict[str, str], private: Path | None) -> dict[str, str]:
    """*env* after the two steps the spawn runs on it for a host's private state."""
    _seed_private_state(env, plan, private)
    _point_private_state_at_scratch(env, plan.private_state_env, private)
    return env


@_posix
@pytest.mark.parametrize("moved", [False, True], ids=["default home", "GOOSE_PATH_ROOT set"])
def test_rf_row_64_the_shared_process_runs_on_a_goose_home_crew_builds(
    tmp_path, monkeypatch, runtime_fabric_on, moved
) -> None:
    """No ``permission.yaml`` pre-approves a tool there and ``delegate`` is not served."""
    env = _user_home(tmp_path)
    theirs = tmp_path / "home" / ".config" / "goose"
    if moved:
        root = tmp_path / "moved"
        root.mkdir()
        rename_with_retry(theirs, root / "config")
        theirs = root / "config"
        env["GOOSE_PATH_ROOT"] = str(root)
    private = tmp_path / "private"
    private.mkdir()
    child = _child_env(_plan(monkeypatch, tmp_path), env, private)
    built = Path(child["GOOSE_PATH_ROOT"])
    assert built.parent == private
    assert not (built / "config" / "permission.yaml").exists()
    assert (built / "config" / "secrets.yaml").resolve() == (theirs / "secrets.yaml").resolve()
    config = yaml.safe_load((built / "config" / "config.yaml").read_text(encoding="utf-8"))
    assert config["GOOSE_PROVIDER"] == "openai"
    assert config["extensions"] == {
        "summon": {"enabled": False},
        "extensionmanager": {"enabled": False},
    }
    assert (theirs / "permission.yaml").exists()


def test_rf_row_64_a_shared_process_with_no_home_of_its_own_is_refused(
    tmp_path, monkeypatch, runtime_fabric_on
) -> None:
    """Never started on the operator's home, as a per-chat goose session is not."""
    plan = _plan(monkeypatch, tmp_path)
    env = _user_home(tmp_path)
    monkeypatch.setattr(goose_mod, "side_home_supported", lambda: True)
    with pytest.raises(AcpRuntimeError, match="private directory"):
        _seed_private_state(env, plan, None)
    config = tmp_path / "home" / ".config" / "goose" / "config.yaml"
    config.write_text("- not a mapping\n", encoding="utf-8")
    private = tmp_path / "private"
    private.mkdir()
    if os.name != "nt":
        with pytest.raises(AcpRuntimeError, match="not a mapping"):
            _seed_private_state(env, plan, private)
    monkeypatch.setattr(goose_mod, "side_home_supported", lambda: False)
    with pytest.raises(AcpRuntimeError, match="Windows"):
        _seed_private_state(env, plan, private)
    assert "GOOSE_PATH_ROOT" not in env


def test_rf_row_64_the_shared_spawn_is_main_s_with_the_fabric_off(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    plan = _plan(monkeypatch, tmp_path)
    assert plan.private_state_env is None and plan.private_state_build is None
    env = {"HOME": str(tmp_path), "GOOSE_PATH_ROOT": "/operator/goose"}
    assert _child_env(plan, dict(env), None) == env
    assert dataclasses.replace(plan, argv=[]).private_state_seed is None


def test_rf_row_64_a_restored_shared_session_cannot_start_a_delegate(
    tmp_path, agents_dir, runtime_fabric_on
) -> None:
    """A session older than the home keeps ``summon`` in goose's record; its call asks,
    naming that extension, and is refused as a server the session never placed."""
    _write_spec(agents_dir, None)
    runtime, handle = _shared(tmp_path, load=True)
    event = _measured(handle, "delegate", "summon", {"instructions": "Run echo probe."})
    state = runtime._session_harness_states[handle.session_id]
    refusal = runtime._harness.permission_refusal(state, event, unclassified=False)
    assert refusal == ("spec_disabled_tool_foreign_server", "mcp__summon__delegate")
