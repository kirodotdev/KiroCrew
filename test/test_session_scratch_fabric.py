"""Two chats on one shared Kiro engine keep their same-named scratch files apart.

The engine is one process with one environment, so both chats' shells saw one
``$KIROCREW_SCRATCH`` and the later ``run.log`` replaced the earlier one. With the
runtime fabric on each chat gets a folder of its own inside that same directory, named
on ``session/new`` and ``session/load`` (``_meta.kiro.shellEnvironment``).
"""

from __future__ import annotations

import asyncio
import errno
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_runtime_helpers import _make_runtime, _pinned_kiro_cli_version  # noqa: F401

from kiro_crew import agent_scratch
from kiro_crew import session_scratch_fabric as scratch
from kiro_crew.acp import launch_fabric
from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.types import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk import chat_runtime_sharing
from kiro_crew.testing.links import make_dir_link

pytestmark = pytest.mark.asyncio

CHAT_A, CHAT_B = "dashboard:chat-1-a", "dashboard:chat-2-b"


class _Sent(Exception):
    """Ends a start once its request is captured."""


@pytest.fixture
def engine(monkeypatch, tmp_path) -> Any:
    """A KAS runtime with a real scratch directory; ``sent`` holds each start's request."""
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setattr(agent_scratch, "config_dir", lambda: home)
    rt, _reader, _proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    rt._can_load_session = True
    rt._work_dir = tmp_path
    rt._scratch_dir = agent_scratch.allocate_scratch("runtime")
    agents = [{"id": "kirocrew", "prompt": "p"}]
    monkeypatch.setattr(
        rt, "_kas_custom_agents", AsyncMock(return_value=SessionExtras(custom_agents=agents))
    )
    sent: list[tuple[str, dict[str, Any]]] = []

    async def capture(method, params, timeout=None):
        if method in (METHOD_SESSION_NEW, METHOD_SESSION_LOAD):
            sent.append((method, params))
            raise _Sent
        return {}

    monkeypatch.setattr(rt, "_send_and_await", capture)
    # The version floor of a task run's shared process, not what is tested here.
    monkeypatch.setattr(chat_runtime_sharing, "engine_shares_chats", lambda version: True)
    return SimpleNamespace(rt=rt, sent=sent, window=rt._scratch_dir, cwd=tmp_path)


async def _kiro_meta(engine: Any, session_key: str, *, load: bool = False) -> dict[str, Any]:
    """The ``_meta.kiro`` one start of *session_key* sends."""
    kwargs = {"cwd": engine.cwd, "agent": "kirocrew", "session_key": session_key}
    with pytest.raises(_Sent):
        if load:
            await engine.rt.load_session("", "sid-1", **kwargs)
        else:
            await engine.rt.create_session(mcp_servers=[], **kwargs)
    return engine.sent[-1][1]["_meta"]["kiro"]


def _shell_scratch(meta: dict[str, Any], cwd: Path) -> Path:
    """The value the engine puts in the shell of a command run in *cwd*."""
    (value,) = {
        variables["KIROCREW_SCRATCH"]
        for root, variables in meta["shellEnvironment"].items()
        if cwd.is_relative_to(root)
    }
    return Path(value)


@pytest.mark.usefixtures("runtime_fabric_on")
class TestOn:
    async def test_two_chats_write_one_name_and_both_files_stay(self, engine) -> None:
        folders = {}
        for key in (CHAT_A, CHAT_B):
            folder = _shell_scratch(await _kiro_meta(engine, key), engine.cwd)
            (folder / "run.log").write_text(key)
            folders[key] = folder
        assert folders[CHAT_A] != folders[CHAT_B]
        for key, folder in folders.items():
            assert (folder / "run.log").read_text() == key
            # Inside the directory the sandbox already mounts for this process.
            assert folder.parent == engine.window
        assert not (engine.window / "run.log").exists()

    async def test_a_command_run_outside_the_project_folder_gets_the_same_folder(
        self, engine
    ) -> None:
        meta = await _kiro_meta(engine, CHAT_A)
        inside = _shell_scratch(meta, engine.cwd)
        assert _shell_scratch(meta, Path(engine.cwd.anchor)) == inside

    async def test_every_windows_drive_and_share_is_named(self, monkeypatch) -> None:
        """A command may run on a drive that neither the project nor the gateway is on."""
        monkeypatch.setattr(scratch.platform_compat, "IS_WINDOWS", True)
        roots = scratch._roots(r"\\host\share\project")
        assert {"C:\\", "D:\\", "Z:\\", "\\\\host\\share\\"} <= roots
        assert "" not in scratch._roots("")

    @pytest.mark.skipif(os.name == "nt", reason="Windows keeps a directory in use")
    async def test_a_gateway_whose_own_directory_is_gone_still_starts_chats(
        self, engine, monkeypatch
    ) -> None:
        def gone() -> str:
            raise FileNotFoundError(errno.ENOENT, "No such file or directory")

        monkeypatch.setattr(os, "getcwd", gone)
        params = {"cwd": str(engine.cwd)}
        sent = await scratch.with_session_scratch(engine.rt, params, CHAT_A)
        assert set(sent["_meta"]["kiro"]["shellEnvironment"]) == {"/"}

    async def test_a_load_names_the_folder_the_chat_had(self, engine) -> None:
        first = _shell_scratch(await _kiro_meta(engine, CHAT_A), engine.cwd)
        (first / "run.log").write_text("kept")
        # A gateway restart keeps the directory and nothing in memory.
        scratch._FOLDERS.clear()
        again = _shell_scratch(await _kiro_meta(engine, CHAT_A, load=True), engine.cwd)
        assert engine.sent[-1][0] == METHOD_SESSION_LOAD
        assert again == first and (again / "run.log").read_text() == "kept"

    async def test_a_sub_agent_and_a_workflow_step_use_their_chats_folder(self, engine) -> None:
        own = _shell_scratch(await _kiro_meta(engine, CHAT_A), engine.cwd)
        scratch.follow_parent("subagent:one", CHAT_A)
        scratch.follow_parent("subagent:two", "subagent:one")
        # A step on the process of a sub-agent that itself works for the chat.
        await _open_step(engine, "subagent:two", "wf:r:0", runtime=engine.rt)
        for key in ("subagent:one", "subagent:two", "wf:r:0"):
            assert _shell_scratch(await _kiro_meta(engine, key), engine.cwd) == own

    @pytest.mark.parametrize("keyed_launch", [True, False])
    async def test_every_session_of_a_task_run_works_in_one_folder(
        self, engine, keyed_launch
    ) -> None:
        run, other = "taskrunner:r1:runtime", "taskrunner:r2:runtime"
        steps = ["taskrunner:r1:task1", "taskrunner:r1:task2", "taskrunner:r1:review"]
        if keyed_launch:
            for key in (run, other):
                await _launch_env(engine, key)
        values = [await _open_step(engine, run, key) for key in steps]
        (values[0] / "build.log").write_text("built by step 1")
        assert (values[1] / "build.log").read_text() == "built by step 1"
        # A process launched without the run's key: all of them on its directory.
        expected = scratch._folder(engine.window, run) if keyed_launch else engine.window
        assert values == [expected] * 3
        for key in steps:
            assert _binding(engine, key) == str(expected)
        if keyed_launch:
            assert await _open_step(engine, other, "taskrunner:r2:task1") != expected
        # The run's process is replaced mid-run: its later sessions agree again.
        engine.rt._scratch_dir = window = agent_scratch.allocate_scratch("runtime")
        if keyed_launch:
            await _launch_env(engine, run)
        later = [await _open_step(engine, run, key) for key in (steps[1], steps[2])]
        assert later == [scratch._folder(window, run) if keyed_launch else window] * 2

    async def test_a_session_with_no_key_or_a_remote_shell_is_sent_as_built(self, engine) -> None:
        assert "shellEnvironment" not in await _kiro_meta(engine, "")
        engine.rt._remote_workspace = {"server": {}}
        params = {"cwd": str(engine.cwd)}
        assert await scratch.with_session_scratch(engine.rt, params, CHAT_A) is params

    async def test_another_harness_is_sent_as_built(self, engine) -> None:
        engine.rt._acp_backend = ACP_BACKEND_CODEX
        params = {"cwd": str(engine.cwd)}
        assert await scratch.with_session_scratch(engine.rt, params, CHAT_A) is params
        assert not list(engine.window.glob("chat-*"))

    async def test_a_link_planted_at_the_name_is_not_used(self, engine, tmp_path) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        make_dir_link(scratch._folder(engine.window, CHAT_A), outside)
        meta = await _kiro_meta(engine, CHAT_A)
        assert _shell_scratch(meta, engine.cwd) == engine.window

    async def test_a_window_that_is_gone_is_not_built_back(self, engine) -> None:
        gone = engine.window.with_name("0badc0de")
        assert scratch.open_folder(CHAT_A, gone, ACP_BACKEND_KAS) is None
        assert not gone.exists()

    async def test_a_recorded_chat_finds_its_folder_where_the_host_says_denied(
        self, engine, monkeypatch
    ) -> None:
        """Windows answers EACCES, not EEXIST, to an exclusive create over a folder."""
        folder = scratch.open_folder(CHAT_A, engine.window, ACP_BACKEND_KAS)

        def denied(path, *_args, **_kwargs):
            raise PermissionError(errno.EACCES, "Permission denied", str(path))

        with monkeypatch.context() as scoped:
            scoped.setattr(os, "open", denied)
            again = scratch.open_folder(CHAT_A, engine.window, ACP_BACKEND_KAS, recorded=True)
            other = scratch.open_folder(CHAT_B, engine.window, ACP_BACKEND_KAS, recorded=True)
        assert folder is not None and again == folder
        assert other is None

    async def test_a_child_of_a_chat_with_no_folder_stays_where_the_chat_works(
        self, engine
    ) -> None:
        # The parent runs on a harness that takes no per-session value.
        scratch.follow_parent("subagent:one", CHAT_A)
        assert scratch.open_folder("subagent:one", engine.window, ACP_BACKEND_KAS) is None

    async def test_the_launch_names_the_starting_chats_folder(self, engine, tmp_path) -> None:
        async def run(fn, *args):
            return fn(*args)

        def host(key, **fields):
            base = dict(_session_key=key, _scratch_dir=engine.window, _shared_scratch=None)
            return SimpleNamespace(**{**base, "_to_thread_guarding_sandbox": run, **fields})

        env = {"KIROCREW_SCRATCH": str(engine.window)}
        await launch_fabric.session_scratch(host(CHAT_A), ACP_BACKEND_KAS, env)
        folder = Path(env["KIROCREW_SCRATCH"])
        assert folder == _shell_scratch(await _kiro_meta(engine, CHAT_A), engine.cwd)
        # A sub-agent on a process of its own, of any harness, reads the chat's files.
        scratch.follow_parent("subagent:one", CHAT_A)
        own = host("subagent:one", _scratch_dir=tmp_path, _shared_scratch=engine.window)
        env = {"KIROCREW_SCRATCH": str(engine.window)}
        await launch_fabric.session_scratch(own, ACP_BACKEND_CODEX, env)
        assert Path(env["KIROCREW_SCRATCH"]) == folder
        # A chat on such a harness keeps the process's directory.
        env = {"KIROCREW_SCRATCH": str(engine.window)}
        await launch_fabric.session_scratch(host(CHAT_B), ACP_BACKEND_CODEX, env)
        assert env == {"KIROCREW_SCRATCH": str(engine.window)}

    async def test_a_chat_recorded_with_the_fabric_off_keeps_its_directory(self, engine) -> None:
        """Its files are in the directory itself; a chat that joins later gets a folder."""

        async def run(fn, *args):
            return fn(*args)

        async def launch(key, *, recorded) -> str:
            host = SimpleNamespace(
                _session_key=key,
                _scratch_dir=engine.window,
                _shared_scratch=engine.window if recorded else None,
                _to_thread_guarding_sandbox=run,
            )
            env = {"KIROCREW_SCRATCH": str(engine.window)}
            await launch_fabric.session_scratch(host, ACP_BACKEND_KAS, env)
            return env["KIROCREW_SCRATCH"]

        for _start in range(2):  # and again after a gateway restart
            assert await launch(CHAT_A, recorded=True) == str(engine.window)
            # Named to the engine: its own environment may hold another chat's folder.
            meta = await _kiro_meta(engine, CHAT_A, load=True)
            assert _shell_scratch(meta, engine.cwd) == engine.window
            assert _binding(engine, CHAT_A) == str(engine.window)
            other = _shell_scratch(await _kiro_meta(engine, CHAT_B), engine.cwd)
            assert other.parent == engine.window
            scratch._FOLDERS.clear()
        # A chat with a folder on its recorded directory comes back to the folder.
        assert await launch(CHAT_B, recorded=True) == str(other)

    async def test_a_shell_call_is_judged_with_the_chats_own_folder(self, engine) -> None:
        folder = scratch.open_folder(CHAT_A, engine.window, ACP_BACKEND_KAS)
        assert _binding(engine, CHAT_A) == str(folder)
        assert _binding(engine, "") == str(engine.window)

    async def test_a_spawned_run_follows_the_chat_that_started_it(
        self, engine, monkeypatch
    ) -> None:
        from kiro_crew.subagent_manager import turn_session

        monkeypatch.setattr(turn_session, "_start_session", AsyncMock(return_value=()))
        run = SimpleNamespace(parent_session_key=CHAT_A)
        await turn_session.acquire_session(
            SimpleNamespace(),  # type: ignore[arg-type]
            run,  # type: ignore[arg-type]
            "subagent:one",
            "kirocrew",
            parent_policy="auto",
            extra_kwargs={},
            use_session_sharing=False,
        )
        own = scratch.open_folder(CHAT_A, engine.window, ACP_BACKEND_KAS)
        assert scratch.open_folder("subagent:one", engine.window, ACP_BACKEND_KAS) == own


async def _launch_env(engine: Any, key: str) -> Path:
    """The scratch value the engine's process is launched with for *key*."""

    async def run(fn, *args):
        return fn(*args)

    host = SimpleNamespace(
        _session_key=key,
        _scratch_dir=engine.rt._scratch_dir,
        _shared_scratch=None,
        _to_thread_guarding_sandbox=run,
    )
    env = {"KIROCREW_SCRATCH": str(engine.rt._scratch_dir)}
    await launch_fabric.session_scratch(host, ACP_BACKEND_KAS, env)
    return Path(env["KIROCREW_SCRATCH"])


async def _open_step(engine: Any, parent: str, key: str, *, runtime: Any = None) -> Path:
    """The scratch value of a session ``open_task_session`` opens on the engine.

    *runtime* is the process a workflow step's caller chose; without it the engine
    stands for the task run's own process.
    """
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager

    manager = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    manager._get_or_bootstrap_run_runtime = AsyncMock(return_value=engine.rt)  # type: ignore[method-assign]
    before = len(engine.sent)
    try:
        with pytest.raises(_Sent):
            await manager.open_task_session(
                parent, key, agent="kirocrew", cwd=str(engine.cwd), runtime=runtime
            )
    finally:
        await manager.close_all()
    assert len(engine.sent) == before + 1
    meta = engine.sent[-1][1]["_meta"]["kiro"]
    if "shellEnvironment" not in meta:
        return engine.rt._scratch_dir
    return _shell_scratch(meta, engine.cwd)


def _binding(engine: Any, key: str) -> str:
    """The scratch value stamped on a shell call of *key*'s session on the engine."""
    from kiro_crew.acp.session_handle import AcpSessionHandle

    handle = AcpSessionHandle("sid", asyncio.Queue(), engine.rt, session_key=key)
    command = 'pkill -f "$KIROCREW_SCRATCH/run.sh"'
    update = {
        "sessionUpdate": "tool_call",
        "toolCallId": "c1",
        "kind": "execute",
        "title": command,
        "status": "in_progress",
        "rawInput": {"command": command},
    }
    handle._handle_update(
        JsonRpcMessage(method="session/update", params={"sessionId": "sid", "update": update})
    )
    call = {"title": "Run command", "toolCallId": "c1", "rawInput": {"command": command}}
    options = [{"id": "allow_once", "label": "Allow"}]
    params = {"sessionId": "sid", "toolCall": call, "options": options}
    event = handle._build_permission_event(
        JsonRpcMessage(id=9, method="session/request_permission", params=params)
    )
    assert event is not None and event.is_shell
    return event.scratch_binding


async def test_off_the_request_and_the_directory_are_mains(engine, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    for load in (False, True):
        meta = await _kiro_meta(engine, CHAT_A, load=load)
        assert "shellEnvironment" not in meta
    assert not list(engine.window.glob("chat-*"))
    assert _binding(engine, CHAT_A) == str(engine.window)
