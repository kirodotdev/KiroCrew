"""A per-chat copy is started exactly as the chat's engine starts its children."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import sandbox as sandbox_mod
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import per_chat_copy
from kiro_crew.mcp_gateway.backend import Backend
from kiro_crew.mcp_gateway.daemon import spawn as daemon_spawn
from kiro_crew.mcp_gateway.pool import BackendPool, PoolKey
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _wire(mode: str = "standard", **over: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "wrap": {
            "mode": mode,
            "strip_python_env": True,
            "forward_ssh_auth_sock": False,
            "extra_hidden_dirs": ["/home/u/.aws"],
            "extra_private_dirs": ["/scratch/engine-1"],
            "extra_readonly_windows": [],
            "extra_expose_files": [],
            "project_folder": "/work/chat",
            "is_kiro_cli": False,
        },
        "background": True,
        "scoped": True,
        "wrapped": True,
        "rlimit": "session-host",
        "env": {"PATH": "/usr/bin", "TMPDIR": "/scratch/engine-1", "FROM_ENGINE": "1"},
        "work_dir": "/work/chat",
        "scope_owner": "dashboard:chat-1",
        "slice": "kirocrew-agents-i.slice",
        "session_scope": "s" * 32,
    }
    raw.update(over)
    return raw


def test_a_well_formed_launch_parses_and_its_repr_names_no_value() -> None:
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    assert launch.wrap_kwargs["extra_hidden_dirs"] == ("/home/u/.aws",)
    assert "/scratch" not in repr(launch) and "FROM_ENGINE" not in repr(launch)


@pytest.mark.parametrize(
    "bad",
    [
        {"wrap": {"mode": "standard", "seal_everything": True}},
        {"wrap": {"mode": 3}},
        {"env": {"A": 1}},
        {"scoped": "yes"},
        {"work_dir": ""},
        {"scope_owner": ""},
        {"env": {f"K{i}": "v" for i in range(per_chat_copy.MAX_ENV_ENTRIES + 1)}},
        {"env": {"BIG": "x" * (per_chat_copy.MAX_LAUNCH_BYTES + 1)}},
    ],
)
def test_a_malformed_or_oversized_launch_is_refused(bad: dict[str, Any]) -> None:
    assert per_chat_copy.parse_launch(_wire(**bad)) is None


@pytest.mark.parametrize("mode", ["standard", "strict"])
def test_the_copy_is_wrapped_with_the_engines_arguments_one_for_one(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    seen: dict[str, Any] = {}

    def wrap(argv: list[str], **kwargs: Any) -> tuple[list[str], str | None]:
        seen["argv"], seen["kwargs"] = list(argv), dict(kwargs)
        return ["launcher", *argv], None

    monkeypatch.setattr(sandbox_mod, "wrap_argv", wrap)
    monkeypatch.setattr(sandbox_mod, "wrapped_by_crew_sandbox", lambda argv: argv[0] == "launcher")
    monkeypatch.setattr(
        sandbox_mod,
        "cgroup_scope_argv",
        lambda argv: ["scope", "--slice=kirocrew-agents-i.slice", "--", *argv],
    )
    monkeypatch.setattr(sandbox_mod, "background_scope_argv", lambda argv: ["bg", *argv])
    launch = per_chat_copy.parse_launch(_wire(mode))
    assert launch is not None
    argv, _ = per_chat_copy.wrap_argv_for_copy(
        launch, "node", ["server.js"], cgroup_scope_argv=sandbox_mod.cgroup_scope_argv
    )
    assert seen["argv"] == ["node", "server.js"]
    assert seen["kwargs"] == dict(launch.wrap_kwargs)
    assert seen["kwargs"]["mode"] == mode
    assert argv == [
        "bg",
        "scope",
        "--slice=kirocrew-agents-i.slice",
        "--",
        "launcher",
        "node",
        "server.js",
    ]


def test_no_copy_starts_without_the_engines_sandbox_or_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sandbox_mod, "wrap_argv", lambda argv, **kw: (list(argv), None))
    monkeypatch.setattr(sandbox_mod, "wrapped_by_crew_sandbox", lambda argv: False)
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    with pytest.raises(RuntimeError, match="sandbox"):
        per_chat_copy.wrap_argv_for_copy(
            launch, "node", [], cgroup_scope_argv=sandbox_mod.cgroup_scope_argv
        )
    monkeypatch.setattr(sandbox_mod, "wrapped_by_crew_sandbox", lambda argv: True)
    monkeypatch.setattr(sandbox_mod, "cgroup_scope_argv", lambda argv: argv)
    with pytest.raises(RuntimeError, match="scope"):
        per_chat_copy.wrap_argv_for_copy(
            launch, "node", [], cgroup_scope_argv=sandbox_mod.cgroup_scope_argv
        )


@pytest.mark.parametrize(
    "wrap_over", [{"exec_cwd": "/apps/copy"}, {"is_kiro_cli": True}], ids=["exec_cwd", "own"]
)
def test_an_engine_spawn_the_daemon_cannot_reproduce_keeps_the_stub(
    wrap_over: dict[str, Any],
) -> None:
    raw = _wire()
    raw["wrap"].update(wrap_over)
    launch = per_chat_copy.parse_launch(raw)
    assert launch is not None
    assert per_chat_copy.reproducible(launch) is False


def test_the_copy_key_is_chat_server_program_and_launch() -> None:
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    a = per_chat_copy.copy_key("chat-1", "browser", "id", launch)
    again = per_chat_copy.parse_launch(_wire())
    assert again is not None
    assert a == per_chat_copy.copy_key("chat-1", "browser", "id", again)
    assert a != per_chat_copy.copy_key("chat-2", "browser", "id", launch)
    assert a != per_chat_copy.copy_key("chat-1", "browser", "id2", launch)


@pytest.mark.parametrize(
    "over",
    [
        {"env": {"PATH": "/usr/bin"}},
        {"work_dir": "/work/other"},
        {"slice": "kirocrew-agents-j.slice"},
        {"rlimit": "tool"},
        {"background": False},
        {"wrapped": False},
        {"scoped": False},
        {"wrap": dict(_wire()["wrap"], extra_hidden_dirs=["/home/u/.aws", "/home/u/.kube"])},
    ],
)
def test_two_launches_that_differ_in_anything_never_share_a_copy(over: dict[str, Any]) -> None:
    one = per_chat_copy.parse_launch(_wire())
    other = per_chat_copy.parse_launch(_wire(**over))
    assert one is not None and other is not None
    assert per_chat_copy.copy_key("c", "b", "i", one) != per_chat_copy.copy_key(
        "c", "b", "i", other
    )


async def _copy_spawn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, declared: dict[str, str]
) -> tuple[dict[str, Any], Any, Backend, Path]:
    """What ``_acquire_backend`` spawns a copy with, its declared env *declared*."""
    key = PoolKey(
        server_name="browser",
        command_args_hash="a" * 8,
        effective_env_hash="e" * 8,
        work_dir=str(tmp_path),
        binary_version="1.0",
        os_uid=1000,
    )
    process = MagicMock()
    process.returncode = None
    process.pid = 99_999_999_999
    process.wait = AsyncMock(return_value=0)
    now = time.monotonic()
    backend = Backend(
        pool_key=key,
        process=process,
        stdin=MagicMock(),
        stdout=MagicMock(),
        created_at=now,
        last_used_at=now,
    )

    async def _noop_pump() -> None:
        return None

    backend.run_stdout_pump = _noop_pump  # type: ignore[method-assign]
    spawn = AsyncMock(return_value=backend)
    monkeypatch.setattr(gw, "spawn_backend", spawn)
    monkeypatch.setattr(
        gw, "_declared_env_for_private_backend", lambda _key, declaring_agent: dict(declared)
    )
    monkeypatch.setattr(gw, "resolve_secret_uris", lambda env, _home: (dict(env), set()))
    monkeypatch.setattr(gw, "_spawns_own_control_plane", lambda *_a, **_kw: False)
    monkeypatch.setenv("ONLY_IN_GATEWAYD", "daemon-value")
    gatewayd_env = {**os.environ, "SLACK_BOT_TOKEN": "trusted-side-only"}
    work = tmp_path / "chat"
    work.mkdir()
    launch = per_chat_copy.parse_launch(_wire(work_dir=str(work)))
    assert launch is not None

    def _resolver(_key: PoolKey) -> tuple[str, list[str], dict[str, str], str]:
        return "server-bin", ["--stdio"], dict(gatewayd_env), str(tmp_path)

    await gw._acquire_backend(
        BackendPool(max_backends=2),
        key,
        _resolver,
        exclusive_stub_uuid="front-1",
        declaring_agent="worker",
        per_chat=launch,
    )
    assert spawn.await_args is not None
    return dict(spawn.await_args.kwargs), launch, backend, work


@pytest.mark.asyncio
async def test_the_copy_gets_the_engines_env_and_folder_never_the_daemons(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kwargs, launch, backend, work = await _copy_spawn(monkeypatch, tmp_path, {"API_MODE": "x"})
    env = kwargs["env"]
    assert "ONLY_IN_GATEWAYD" not in env
    assert "SLACK_BOT_TOKEN" not in env
    assert env["FROM_ENGINE"] == "1" and env["TMPDIR"] == "/scratch/engine-1"
    assert env["API_MODE"] == "x"
    assert kwargs["work_dir"] == str(work)
    assert kwargs["per_chat"] is launch
    assert per_chat_copy.launch_of(backend) is launch


def test_the_copys_scope_sits_in_the_engines_slice_or_no_copy_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import sandbox_slice

    monkeypatch.setattr(sandbox_mod, "wrap_argv", lambda argv, **kw: (["launcher", *argv], None))
    monkeypatch.setattr(sandbox_mod, "wrapped_by_crew_sandbox", lambda argv: True)
    monkeypatch.setattr(
        sandbox_mod, "cgroup_scope_argv", lambda argv: ["scope", "--slice=other.slice", "--", *argv]
    )
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    with pytest.raises(RuntimeError, match="slice"):
        per_chat_copy.wrap_argv_for_copy(
            launch, "node", [], cgroup_scope_argv=sandbox_mod.cgroup_scope_argv
        )
    monkeypatch.setattr(sandbox_mod, "detect_backend", lambda mode: "linux")
    monkeypatch.setattr(sandbox_mod, "_probe_cgroup_scope", lambda: (True, ""))
    monkeypatch.setattr(sandbox_slice, "scope_parent_slice_name", lambda: "kirocrew-agents-i.slice")
    assert per_chat_copy.reproducible(launch) is True
    # A Shared Crew principal's slice is not one gatewayd can name: the stub stays.
    principal = per_chat_copy.parse_launch(_wire(slice="kirocrew-agents-i-p-alice.slice"))
    assert principal is not None and per_chat_copy.reproducible(principal) is False
    unnamed = per_chat_copy.parse_launch(_wire(slice=""))
    assert unnamed is not None and per_chat_copy.reproducible(unnamed) is False


@pytest.mark.parametrize("step", ["cgroup_scope", "background_scope", "slice", "name"])
def test_a_scope_step_that_raises_removes_the_wraps_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, step: str
) -> None:
    """The wrap's launcher file is not left behind when a step after the wrap raises."""
    from kiro_crew import sandbox_slice

    wrap_file = tmp_path / "launcher.sh"
    wrap_file.write_text("")

    def boom(*_args: Any) -> Any:
        raise OSError(f"{step} failed")

    def scope(argv: list[str]) -> list[str]:
        return ["systemd-run", "--scope", "--slice=kirocrew-agents-i.slice", "--", *argv]

    monkeypatch.setattr(
        sandbox_mod, "wrap_argv", lambda argv, **kw: (["launcher", *argv], str(wrap_file))
    )
    monkeypatch.setattr(sandbox_mod, "wrapped_by_crew_sandbox", lambda argv: True)
    monkeypatch.setattr(sandbox_mod, "cgroup_scope_argv", boom if step == "cgroup_scope" else scope)
    monkeypatch.setattr(
        sandbox_mod, "background_scope_argv", boom if step == "background_scope" else (lambda a: a)
    )
    if step == "slice":
        monkeypatch.setattr(sandbox_slice, "scope_slice_of", boom)
    if step == "name":
        monkeypatch.setattr(sandbox_slice, "name_scope_unit", boom)
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    with pytest.raises(OSError, match=step):
        per_chat_copy.wrap_argv_for_copy(
            launch, "node", [], cgroup_scope_argv=sandbox_mod.cgroup_scope_argv
        )
    assert not wrap_file.exists()


def test_the_scope_slice_is_read_off_a_scope_argv() -> None:
    from kiro_crew.sandbox_slice import scope_slice_of

    assert scope_slice_of(["/usr/bin/systemd-run", "--slice=a.slice", "-p", "X=1", "--", "x"]) == (
        "a.slice"
    )
    assert scope_slice_of(["node", "--slice=not-a-scope"]) == ""


def test_the_copy_carries_the_launchers_session_scope_value() -> None:
    from kiro_crew.acp import kas_mcp_session_scope
    from kiro_crew.acp.child_spawn_record import ChildSpawnRecord

    record = ChildSpawnRecord(
        wrap_kwargs={"mode": "standard"},
        background_scope=False,
        scoped=False,
        rlimit_profile="session-host",
        env={"PATH": "/usr/bin", "BASH_FUNC_which%%": "() { :; }"},
    )
    launch = per_chat_copy.parse_launch(
        per_chat_copy.launch_wire(record, "/work/chat", "dashboard:chat-1")
    )
    assert launch is not None
    env = per_chat_copy.copy_env(launch)
    element = {"name": "browser", "command": "npx", "args": ["server"], "env": []}
    _agents, (scoped,) = kas_mcp_session_scope.scope_stdio_servers(
        None, [element], "dashboard:chat-1"
    )
    launcher_env = {e["name"]: e["value"] for e in scoped["env"]}
    name = kas_mcp_session_scope.SESSION_SCOPE_ENV
    assert env[name] == launcher_env[name]
    # Nothing of the engine's is filtered.
    assert env["BASH_FUNC_which%%"] == "() { :; }"


@pytest.mark.asyncio
async def test_spawn_copy_wraps_then_starts_under_the_engines_rlimit_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}

    async def limited(*argv: str, **kwargs: Any) -> Any:
        seen["argv"], seen["kwargs"] = list(argv), kwargs
        raise OSError("stop here")

    monkeypatch.setattr(sandbox_mod, "create_subprocess_limited", limited)
    wrap_file = tmp_path / "launcher.sh"
    wrap_file.write_text("")
    monkeypatch.setattr(
        per_chat_copy,
        "wrap_argv_for_copy",
        lambda launch, cmd, args, **kw: (["w", cmd, *args], str(wrap_file)),
    )
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    key = PoolKey(
        server_name="browser",
        command_args_hash="a" * 8,
        effective_env_hash="e" * 8,
        work_dir=str(tmp_path),
        binary_version="1.0",
        os_uid=1000,
    )
    with pytest.raises(OSError):
        await per_chat_copy.spawn_copy(
            key, launch, "srv", ["--stdio"], {"A": "1"}, str(tmp_path), 10.0, "g", "a"
        )
    assert seen["argv"] == ["w", "srv", "--stdio"]
    assert seen["kwargs"]["profile"] == "session-host" and seen["kwargs"]["env"] == {"A": "1"}
    assert seen["kwargs"]["cwd"] == str(tmp_path)
    assert not wrap_file.exists()


@pytest.mark.asyncio
async def test_a_start_cancelled_while_its_wrap_is_made_leaves_no_wrap_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    wrap_file = tmp_path / "launcher.sh"
    wrapping, may_finish = threading.Event(), threading.Event()

    def wrap(launch: Any, cmd: str, args: list[str], **kw: Any) -> tuple[list[str], str]:
        wrapping.set()
        assert may_finish.wait(FALLBACK_TIMEOUT_SECS), "the wrap was never let go"
        wrap_file.write_text("")
        return [cmd, *args], str(wrap_file)

    monkeypatch.setattr(per_chat_copy, "wrap_argv_for_copy", wrap)
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    start = asyncio.ensure_future(
        per_chat_copy.spawn_copy(
            _copy_key(tmp_path), launch, "srv", [], {}, str(tmp_path), 10.0, "g", "a"
        )
    )
    try:
        await async_wait_until(wrapping.is_set)
        start.cancel()
        await asyncio.sleep(0)
    finally:
        may_finish.set()
    with pytest.raises(asyncio.CancelledError):
        await start
    assert not wrap_file.exists()


@pytest.mark.asyncio
async def test_a_copy_is_spawned_in_its_own_process_group(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Windows ignores ``start_new_session``; the flag is 0 on POSIX, so a stand-in shows it."""
    from kiro_crew import platform_compat

    seen: dict[str, Any] = {}

    async def limited(*argv: str, **kwargs: Any) -> Any:
        seen.update(kwargs)
        raise OSError("stop here")

    monkeypatch.setattr(platform_compat, "CREATE_NEW_PROCESS_GROUP", 0x200)
    monkeypatch.setattr(sandbox_mod, "create_subprocess_limited", limited)
    wrap_file = tmp_path / "launcher.sh"
    wrap_file.write_text("")
    monkeypatch.setattr(
        per_chat_copy,
        "wrap_argv_for_copy",
        lambda launch, cmd, args, **kw: ([cmd, *args], str(wrap_file)),
    )
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    key = PoolKey(
        server_name="browser",
        command_args_hash="a" * 8,
        effective_env_hash="e" * 8,
        work_dir=str(tmp_path),
        binary_version="1.0",
        os_uid=1000,
    )
    with pytest.raises(OSError):
        await per_chat_copy.spawn_copy(
            key, launch, "srv", ["--stdio"], {"A": "1"}, str(tmp_path), 10.0, "g", "a"
        )
    assert seen.get("creationflags") == 0x200


def _copy_key(tmp_path: Path) -> PoolKey:
    return PoolKey(
        server_name="browser",
        command_args_hash="a" * 8,
        effective_env_hash="e" * 8,
        work_dir=str(tmp_path),
        binary_version="1.0",
        os_uid=1000,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("beside", "managed"),
    [(True, False), (False, False), (True, True)],
    ids=["exe-beside", "no-match", "managed-control-plane"],
)
async def test_a_windows_copy_starts_the_pathext_match_of_an_extensionless_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, beside: bool, managed: bool
) -> None:
    """As the pooled spawn (``backend.spawn_backend``): CreateProcess adds no extension
    to a path, so a launcher ``srv`` with ``srv.exe`` beside it starts ``srv.exe``, the
    path as given when nothing matches. A managed control plane starts the binary the
    daemon attested, as given."""
    from kiro_crew import platform_compat

    seen: dict[str, Any] = {}

    async def limited(*argv: str, **kwargs: Any) -> Any:
        seen["argv"] = list(argv)
        raise OSError("stop here")

    monkeypatch.setattr(sandbox_mod, "create_subprocess_limited", limited)
    monkeypatch.setattr(
        per_chat_copy,
        "wrap_argv_for_copy",
        lambda launch, cmd, args, **kw: ([cmd, *args], None),
    )
    (tmp_path / "srv").write_text("#!/bin/sh\n")
    if beside:
        (tmp_path / "srv.exe").write_bytes(b"MZ")
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)

    def _windows_which(cmd: str, mode: int = os.F_OK | os.X_OK, path: Any = None) -> Any:
        # Windows' answer for a path: the PATHEXT match, extension spelled as PATHEXT has it.
        return cmd + ".EXE" if os.path.isfile(cmd + ".exe") else None

    monkeypatch.setattr(shutil, "which", _windows_which)
    command = str(tmp_path / "srv")
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    with pytest.raises(OSError):
        await per_chat_copy.spawn_copy(
            _copy_key(tmp_path),
            launch,
            command,
            ["--stdio"],
            {"A": "1"},
            str(tmp_path),
            10.0,
            "g",
            "a",
            managed_control_plane=managed,
        )
    started = str(tmp_path / "srv.exe") if beside and not managed else command
    assert seen["argv"] == [started, "--stdio"]


@pytest.mark.asyncio
@pytest.mark.parametrize("managed", [False, True])
async def test_the_pooled_spawn_hands_a_copy_its_managed_control_plane_mark(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, managed: bool
) -> None:
    """``spawn_backend`` hands a chat's copy to ``spawn_copy`` with the mark it got, so
    the copy starts what the pooled spawn would start."""
    from kiro_crew.mcp_gateway import backend as backend_mod

    copy = AsyncMock(return_value="backend")
    monkeypatch.setattr(per_chat_copy, "spawn_copy", copy)
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    got = await backend_mod.spawn_backend(
        _copy_key(tmp_path),
        "srv",
        ["--stdio"],
        {"A": "1"},
        str(tmp_path),
        per_chat=launch,
        managed_control_plane=managed,
    )
    assert got == "backend"
    assert copy.await_args is not None
    assert copy.await_args.kwargs["managed_control_plane"] is managed


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["declared", "engine"])
async def test_a_copy_is_never_given_a_resolved_vault_secret(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, where: str
) -> None:
    key = PoolKey(
        server_name="browser",
        command_args_hash="a" * 8,
        effective_env_hash="e" * 8,
        work_dir=str(tmp_path),
        binary_version="1.0",
        os_uid=1000,
    )
    spawn = AsyncMock()
    monkeypatch.setattr(gw, "spawn_backend", spawn)
    declared = {"API_TOKEN": "secret://vault/api"} if where == "declared" else {}
    monkeypatch.setattr(
        gw, "_declared_env_for_private_backend", lambda _key, declaring_agent: dict(declared)
    )

    def _never(env: Any, home: Any) -> Any:
        raise AssertionError("a per-chat copy's environment went through secret resolution")

    monkeypatch.setattr(gw, "resolve_secret_uris", _never)
    monkeypatch.setattr(gw, "_spawns_own_control_plane", lambda *_a, **_kw: False)
    env = {"PATH": "/usr/bin"}
    if where == "engine":
        env["FROM_AGENT_ENV"] = "secret://vault/agent"
    work = tmp_path / "chat"
    work.mkdir()
    launch = per_chat_copy.parse_launch(_wire(env=env, work_dir=str(work)))
    assert launch is not None
    with pytest.raises(gw._TargetUnknown, match="never given a vault secret"):
        await gw._acquire_backend(
            BackendPool(max_backends=2),
            key,
            lambda _k: ("server-bin", [], {}, str(tmp_path)),
            exclusive_stub_uuid="front-1",
            declaring_agent="worker",
            per_chat=launch,
        )
    spawn.assert_not_awaited()


def test_the_copys_scope_is_named_as_a_copy_and_read_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sandbox_mod, "wrap_argv", lambda argv, **kw: (["launcher", *argv], None))
    monkeypatch.setattr(sandbox_mod, "wrapped_by_crew_sandbox", lambda argv: True)
    monkeypatch.setattr(
        sandbox_mod,
        "cgroup_scope_argv",
        lambda argv: ["systemd-run", "--scope", "--slice=kirocrew-agents-i.slice", "--", *argv],
    )
    monkeypatch.setattr(sandbox_mod, "background_scope_argv", lambda argv: argv)
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    first, _ = per_chat_copy.wrap_argv_for_copy(
        launch, "node", ["server.js"], cgroup_scope_argv=sandbox_mod.cgroup_scope_argv
    )
    second, _ = per_chat_copy.wrap_argv_for_copy(
        launch, "node", ["server.js"], cgroup_scope_argv=sandbox_mod.cgroup_scope_argv
    )
    unit = per_chat_copy.scope_unit_of(first)
    assert unit is not None and unit.startswith("kirocrew-pc-") and unit.endswith(".scope")
    assert first.index("--unit") < first.index("--")
    assert per_chat_copy.scope_unit_of(second) not in (None, unit)
    # A runtime's or a client's scope is never taken for a copy's.
    assert (
        per_chat_copy.scope_unit_of(["systemd-run", "--unit", "kirocrew-rt-x.scope", "--"]) is None
    )
    assert per_chat_copy.scope_unit_of(["node", "--", "--unit", "kirocrew-pc-x.scope"]) is None
    # Nor is one a server that got no scope names in its own arguments.
    assert per_chat_copy.scope_unit_of(["node", "s.js", "--unit", "kirocrew-pc-x.scope"]) is None


@pytest.mark.asyncio
async def test_when_a_copys_process_ends_its_own_scope_is_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import asyncio

    stopped: list[str] = []

    async def _stop(unit: str) -> bool:
        stopped.append(unit)
        return True

    monkeypatch.setattr(per_chat_copy, "stop_scope", _stop)
    ended = asyncio.Event()
    backend = MagicMock()
    backend.process.returncode = None
    backend.process.wait = AsyncMock(side_effect=ended.wait)
    wrap_file = tmp_path / "launcher.sh"
    wrap_file.write_text("")
    per_chat_copy.discard_wrap_on_exit(
        backend, str(wrap_file), "kirocrew-pc-0123456789abcdef.scope"
    )
    (task,) = list(per_chat_copy._WRAP_REAPS)
    assert stopped == []
    ended.set()
    await task
    assert stopped == ["kirocrew-pc-0123456789abcdef.scope"]
    assert not wrap_file.exists()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="a copy's scope is Linux's")
async def test_a_scope_stops_when_its_server_exits_though_a_child_holds_its_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """That child is what the stop ends: ``Process.wait`` waits for it too."""
    read, write = os.pipe()  # the child lives until the test closes *write*
    stopped = asyncio.Event()

    async def _stop(unit: str) -> bool:
        stopped.set()
        return True

    monkeypatch.setattr(per_chat_copy, "stop_scope", _stop)
    monkeypatch.setattr(per_chat_copy, "_EXIT_POLL_SECS", 0)
    code = (
        "import subprocess, sys; subprocess.Popen([sys.executable, '-c',"
        " 'import sys; sys.stdin.read()'], stdin=0)"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", code, stdin=read, stderr=asyncio.subprocess.PIPE
    )
    os.close(read)
    try:
        backend = MagicMock(process=process)
        per_chat_copy.discard_wrap_on_exit(backend, None, "kirocrew-pc-0123456789abcdef.scope")
        await finished(stopped.wait(), "the scope's stop")
        assert process.stderr is not None and not process.stderr.at_eof()
    finally:
        os.close(write)
        await finished(process.wait(), "the child's end")


async def _respawn_asks(monkeypatch: pytest.MonkeyPatch, old: Any, conn: Any) -> dict[str, Any]:
    from kiro_crew.mcp_gateway.daemon import replacement

    seen: dict[str, Any] = {}

    async def _acquire(pool: Any, pool_key: Any, resolver: Any, **kw: Any) -> Any:
        seen.update(kw)
        raise OSError("stop here")

    monkeypatch.setattr(gw, "_acquire_backend", _acquire)
    key = PoolKey(
        server_name="browser",
        command_args_hash="a" * 8,
        effective_env_hash="e" * 8,
        work_dir="/work/chat",
        binary_version="1.0",
        os_uid=1000,
    )
    result = await replacement._respawn_backend_for_stub_unrecorded(
        MagicMock(),
        key,
        MagicMock(),
        "stub-1",
        MagicMock(),
        {"jsonrpc": "2.0", "method": "initialize", "params": {}},
        old,
        None,
        None,
        conn=conn,
    )
    assert result is None
    return seen


def _old_copy_backend() -> Any:
    old = MagicMock(spec=["exclusive_token", "agent_for_stub", "detach_stub"])
    old.exclusive_token = "stub-1"
    old.agent_for_stub = MagicMock(return_value="agent")
    old._init_state = "ready"
    old.detach_stub = AsyncMock()
    return old


@pytest.mark.asyncio
async def test_a_respawned_copy_comes_back_from_its_own_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    old = _old_copy_backend()
    per_chat_copy.remember_launch(old, launch)
    seen = await _respawn_asks(monkeypatch, old, None)
    assert seen["per_chat"] is launch and seen["exclusive_stub_uuid"] == "stub-1"


@pytest.mark.asyncio
async def test_a_copy_backend_without_its_launch_respawns_from_the_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    conn = MagicMock()
    conn.per_chat = launch
    conn.caller = None
    seen = await _respawn_asks(monkeypatch, _old_copy_backend(), conn)
    assert seen["per_chat"] is launch


def _reproducible_host(monkeypatch: pytest.MonkeyPatch, backend: str, scope_ok: bool) -> None:
    from kiro_crew import sandbox_slice

    monkeypatch.setattr(sandbox_mod, "detect_backend", lambda mode: backend)
    monkeypatch.setattr(sandbox_mod, "_probe_cgroup_scope", lambda: (scope_ok, ""))
    monkeypatch.setattr(sandbox_slice, "scope_parent_slice_name", lambda: "kirocrew-agents-i.slice")


def test_a_chat_whose_sandbox_this_host_cannot_apply_keeps_its_stub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None and launch.wrapped_by_crew
    _reproducible_host(monkeypatch, "linux", True)
    assert per_chat_copy.reproducible(launch) is True
    _reproducible_host(monkeypatch, "none", True)
    assert per_chat_copy.reproducible(launch) is False


@pytest.mark.asyncio
async def test_a_chat_whose_engine_asked_for_off_keeps_its_stub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A record whose mode is ``off`` is not reproducible: the grant serves nothing per chat.

    Even when a floor raised the engine's own wrap to a Crew sandbox, so it never runs
    as a copy wrapped from ``off``. The same launch at ``standard`` is served per chat.
    """
    from kiro_crew.mcp_gateway import http_front

    real = sandbox_mod.detect_backend
    # ``off`` is answered by the real function (no backend, no probe); any other
    # mode as a host with a backend.
    monkeypatch.setattr(
        sandbox_mod, "detect_backend", lambda mode: real(mode) if mode == "off" else "linux"
    )
    me = os.getpid()
    answers = {}
    for mode in ("off", "standard"):
        frame = {"launch": _wire(mode, scoped=False), "servers": {}}
        answers[mode] = await http_front.prepare_per_chat(frame, me, me)
    assert "launch" not in answers["off"]
    assert answers["standard"]["launch"].wrap_kwargs["mode"] == "standard"


def test_a_scoped_chat_on_a_host_with_no_scope_keeps_its_stub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None and launch.scoped
    _reproducible_host(monkeypatch, "linux", False)
    assert per_chat_copy.reproducible(launch) is False


def test_what_a_declared_env_says_of_a_copy_names_a_vault_secret_apart() -> None:
    import json

    from kiro_crew.mcp_gateway.rewriter_overlay import (
        env_sidecar_dir,
        env_sidecar_name,
        resolve_overlay_dir,
    )

    register = {"server_name": "browser", "agent_name": "a"}
    sidecars = env_sidecar_dir(resolve_overlay_dir())
    sidecars.mkdir(parents=True, exist_ok=True)
    sidecar = sidecars / env_sidecar_name("a", "browser")
    assert per_chat_copy.keeps_its_stub(register) == ""  # it declares none
    sidecar.write_text("{", encoding="utf-8")
    assert per_chat_copy.keeps_its_stub(register) == ""  # nor does a file nobody can read
    sidecar.write_text(json.dumps({"A": "1"}), encoding="utf-8")
    assert per_chat_copy.keeps_its_stub(register) == ""
    # A server that pushes while nobody calls it starts with its session.
    sidecar.write_text(json.dumps({"KIROCREW_MCP_LAZY": "off"}), encoding="utf-8")
    assert per_chat_copy.keeps_its_stub(register) not in ("", per_chat_copy.VAULT)
    assert per_chat_copy.keeps_its_stub({**register, "agent_name": "b"}) == ""  # its own agent's
    # With a secret too, no process of the chat's own could run it, lazy or not.
    declared = {"A": "secret://vault/a", "KIROCREW_MCP_LAZY": "off"}
    sidecar.write_text(json.dumps(declared), encoding="utf-8")
    assert per_chat_copy.keeps_its_stub(register) == per_chat_copy.VAULT


@pytest.mark.asyncio
async def test_a_refused_declared_temp_keeps_the_engines_temp_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        daemon_spawn,
        "classify_declared_temp_env",
        lambda env: ((), {"TMPDIR": (str(env["TMPDIR"]), "sealed")}, ""),
    )
    kwargs, _launch, _backend, _work = await _copy_spawn(
        monkeypatch, tmp_path, {"TMPDIR": "/tmp", "API_MODE": "x"}
    )
    assert kwargs["env"]["TMPDIR"] == "/scratch/engine-1"
    assert kwargs["env"]["API_MODE"] == "x"


def test_two_registers_that_differ_only_in_their_agent_get_two_copies() -> None:
    from kiro_crew.mcp_gateway import http_front

    def _register(agent: str) -> dict[str, Any]:
        return {
            "type": "register",
            "server_name": "browser",
            "command_args_hash": "c" * 64,
            "effective_env_hash": "e" * 64,
            "work_dir": "/w",
            "binary_version": "b",
            "os_uid": 1000,
            "agent_name": agent,
        }

    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    a = http_front._per_chat_keys("browser", _register("agent-a"), launch)
    b = http_front._per_chat_keys("browser", _register("agent-b"), launch)
    assert a[0] != b[0]
    # Nor a record: each agent's copy starts with its own declared env, secrets included.
    assert a[1] != b[1]
    assert a[0] == http_front._per_chat_keys("browser", _register("agent-a"), launch)[0]


def test_an_unscoped_copy_s_argv_gets_no_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server argument ``--scope`` and the wrap's ``--`` name nothing."""
    monkeypatch.setattr(
        sandbox_mod,
        "wrap_argv",
        lambda argv, **kw: (["bwrap", "--ro-bind", "/", "/", "--", *argv], None),
    )
    monkeypatch.setattr(sandbox_mod, "wrapped_by_crew_sandbox", lambda argv: True)
    monkeypatch.setattr(sandbox_mod, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(sandbox_mod, "background_scope_argv", lambda argv: argv)
    launch = per_chat_copy.parse_launch(_wire(scoped=False, background=False))
    assert launch is not None and not launch.scoped
    argv, _ = per_chat_copy.wrap_argv_for_copy(
        launch, "node", ["s.js", "--scope"], cgroup_scope_argv=sandbox_mod.cgroup_scope_argv
    )
    assert argv == ["bwrap", "--ro-bind", "/", "/", "--", "node", "s.js", "--scope"]
    assert per_chat_copy.scope_unit_of(argv) is None


@pytest.mark.asyncio
async def test_scope_stops_in_flight_hold_no_shared_worker_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Copies ending together leave ``to_thread`` callers undelayed."""
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from kiro_crew import session_scope_reap

    release = threading.Event()
    ended = asyncio.Event()
    stopping: list[str] = []

    def _blocking_stop(unit: str) -> bool:
        stopping.append(unit)
        assert release.wait(FALLBACK_TIMEOUT_SECS), "release was never set"
        return True

    class _Proc:
        returncode = None

        def __init__(self, unit: str) -> None:
            self.unit = unit

        async def communicate(self) -> tuple[bytes, None]:
            stopping.append(self.unit)
            await ended.wait()
            self.returncode = 0
            return b"", None

    async def _exec(*argv: str, **kwargs: Any) -> _Proc:
        assert argv[1:3] == ("--user", "stop")
        return _Proc(argv[3])

    monkeypatch.setattr(session_scope_reap, "_systemctl_stop", _blocking_stop)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _exec)
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "trusted_system_bin_quiet", lambda name: "/usr/bin/x")
    monkeypatch.setattr(per_chat_copy, "_SCOPE_STOP_SECS", None)  # the test ends the stops
    loop = asyncio.get_running_loop()
    pool = ThreadPoolExecutor(max_workers=2)
    loop.set_default_executor(pool)
    units = [f"kirocrew-pc-{n:016x}.scope" for n in range(4)]
    before = set(per_chat_copy._WRAP_REAPS)
    reaps: set[Any] = set()
    try:
        for unit in units:
            monkeypatch.setitem(per_chat_copy._LIVE_SCOPES, unit, (0, None))
            backend = MagicMock()
            backend.process.wait = AsyncMock(return_value=0)
            per_chat_copy.discard_wrap_on_exit(backend, None, unit)
        reaps = set(per_chat_copy._WRAP_REAPS) - before
        assert len(reaps) == 4
        # Every stop is in flight: on a worker thread, two would hold the whole pool.
        await async_wait_until(lambda: len(stopping) >= 2, describe=lambda: stopping)
        # Bounded: a stop that holds a worker makes this time out instead of hang.
        assert (
            await finished(asyncio.to_thread(lambda: 7), "a to_thread call during the stops") == 7
        )
        await async_wait_until(lambda: len(stopping) == 4, describe=lambda: stopping)
        assert sorted(stopping) == units and not any(task.done() for task in reaps)
    finally:
        release.set()
        ended.set()
        await finished(asyncio.gather(*reaps), "the scope stops")
        pool.shutdown(wait=True)
    assert not set(units) & set(per_chat_copy._LIVE_SCOPES), "a stop was not taken as done"


def test_an_unscoped_launch_on_a_scoping_host_gets_a_named_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scope this host adds is named, so it is stopped and recorded."""
    monkeypatch.setattr(sandbox_mod, "wrap_argv", lambda argv, **kw: (["launcher", *argv], None))
    monkeypatch.setattr(sandbox_mod, "wrapped_by_crew_sandbox", lambda argv: True)
    monkeypatch.setattr(
        sandbox_mod, "cgroup_scope_argv", lambda argv: ["systemd-run", "--scope", "--", *argv]
    )
    monkeypatch.setattr(sandbox_mod, "background_scope_argv", lambda argv: argv)
    launch = per_chat_copy.parse_launch(_wire(scoped=False, background=False))
    assert launch is not None and not launch.scoped
    argv, _ = per_chat_copy.wrap_argv_for_copy(
        launch, "node", ["s.js", "--scope"], cgroup_scope_argv=sandbox_mod.cgroup_scope_argv
    )
    unit = per_chat_copy.scope_unit_of(argv)
    assert unit is not None and unit.startswith(per_chat_copy.COPY_SCOPE_UNIT_PREFIX)
    assert argv.index("--unit") < argv.index("--")


@pytest.mark.asyncio
async def test_a_scope_stop_that_times_out_kills_and_reaps_systemctl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hung ``systemctl`` is killed and waited for, never left."""
    import asyncio

    from kiro_crew import platform_compat

    events: list[str] = []
    killed = asyncio.Event()

    class _Hung:
        returncode = None

        async def communicate(self) -> tuple[bytes, bytes]:
            events.append("asked")
            await killed.wait()
            return b"", b""

        async def wait(self) -> int:
            events.append("reaped")
            return -9

        def kill(self) -> None:
            events.append("kill")
            killed.set()

    async def _exec(*argv: str, **kwargs: Any) -> _Hung:
        return _Hung()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _exec)
    monkeypatch.setattr(platform_compat, "trusted_system_bin_quiet", lambda name: "/usr/bin/x")
    # The fake systemctl never answers before its kill: a zero bound takes the timeout.
    monkeypatch.setattr(per_chat_copy, "_SCOPE_STOP_SECS", 0)
    assert await per_chat_copy.stop_scope("kirocrew-pc-0123456789abcdef.scope") is False
    assert events[-2:] == ["kill", "reaped"]


class _FakeSystemctl:
    """``systemctl --user`` answering as real systemd does (shown on this host)."""

    def __init__(self, stop_rc: int | None, load_state: str) -> None:
        self.stop_rc, self.load_state = stop_rc, load_state
        self.calls: list[tuple[str, ...]] = []

    async def exec(self, *argv: str, **kwargs: Any) -> Any:
        import asyncio

        self.calls.append(argv[2:])
        fake = self
        hang = asyncio.Event()

        class _Proc:
            returncode: int | None = None

            async def communicate(self) -> tuple[bytes, bytes]:
                if argv[2] == "stop":
                    if fake.stop_rc is None:
                        await hang.wait()
                    self.returncode = fake.stop_rc
                    return b"", b""
                self.returncode = 0
                return (fake.load_state + "\n").encode(), b""

            async def wait(self) -> int:
                return -9

            def kill(self) -> None:
                hang.set()

        return _Proc()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, stop_rc, load_state, gone",
    [
        ("exited, scope collected", 5, "not-found", True),
        ("SIGKILLed, scope collected", 5, "not-found", True),
        ("a name never created", 5, "not-found", True),
        ("orphan child, stopped", 0, "not-found", True),
        ("stop refused, unit still loaded", 1, "loaded", False),
        ("stop hung past its bound", None, "loaded", False),
    ],
)
async def test_a_unit_systemd_no_longer_knows_counts_as_stopped(
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    stop_rc: int | None,
    load_state: str,
    gone: bool,
) -> None:
    """Systemd's ``LoadState`` ``not-found`` is what "gone" means."""
    import asyncio

    from kiro_crew import platform_compat

    fake = _FakeSystemctl(stop_rc, load_state)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake.exec)
    monkeypatch.setattr(platform_compat, "trusted_system_bin_quiet", lambda name: "/usr/bin/x")
    if stop_rc is None:
        monkeypatch.setattr(per_chat_copy, "_SCOPE_STOP_SECS", 0)
    assert await per_chat_copy.stop_scope("kirocrew-pc-0123456789abcdef.scope") is gone, case


@pytest.mark.asyncio
async def test_with_no_systemctl_a_unit_is_not_taken_as_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "trusted_system_bin_quiet", lambda name: None)
    assert await per_chat_copy.stop_scope("kirocrew-pc-0123456789abcdef.scope") is False


@pytest.mark.asyncio
async def test_an_ordinary_copy_end_leaves_no_unit_and_a_clean_stop_no_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Five copies end; their scopes were collected by systemd."""
    import asyncio

    from kiro_crew import platform_compat

    fake = _FakeSystemctl(5, "not-found")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake.exec)
    monkeypatch.setattr(platform_compat, "trusted_system_bin_quiet", lambda name: "/usr/bin/x")
    per_chat_copy._LIVE_SCOPES.clear()
    for i in range(5):
        unit = f"kirocrew-pc-{i:016x}.scope"
        per_chat_copy._LIVE_SCOPES[unit] = (4000 + i, "s")
        backend = MagicMock()
        backend.process.wait = AsyncMock(return_value=0)
        per_chat_copy.discard_wrap_on_exit(backend, None, unit)
    assert await per_chat_copy.finish_scope_stops(60.0) == []
    assert per_chat_copy._LIVE_SCOPES == {}


_SCOPE = ["systemd-run", "--user", "--scope", "--slice=kirocrew-agents-i.slice", "--"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "over", "expected"),
    [
        (
            "scoped",
            {"background": False},
            [*_SCOPE[:4], "--unit", "kirocrew-pc-00112233aabbccdd.scope", "--"],
        ),
        ("unscoped", {"scoped": False, "background": False}, None),
        (
            "background",
            {"background": True},
            [
                *_SCOPE[:3],
                "-p",
                "CPUWeight=bg",
                _SCOPE[3],
                "--unit",
                "kirocrew-pc-00112233aabbccdd.scope",
                "--",
            ],
        ),
        ("cannot-scope", {"background": False}, RuntimeError),
    ],
)
async def test_the_spawned_copy_argv_for_each_kind_of_scope(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
    over: dict[str, Any],
    expected: Any,
) -> None:
    """The argv ``spawn_copy`` hands the spawn primitive, scope kind by scope kind."""
    import secrets

    from kiro_crew.mcp_gateway import backend_record

    seen: dict[str, Any] = {}

    async def limited(*argv: str, **kwargs: Any) -> Any:
        seen["argv"] = list(argv)
        raise OSError("stop here")

    wrap_file = tmp_path / "launcher.sh"
    monkeypatch.setattr(sandbox_mod, "create_subprocess_limited", limited)
    monkeypatch.setattr(
        sandbox_mod, "wrap_argv", lambda argv, **kw: (["launcher", *argv], str(wrap_file))
    )
    monkeypatch.setattr(sandbox_mod, "wrapped_by_crew_sandbox", lambda argv: True)
    monkeypatch.setattr(
        sandbox_mod,
        "cgroup_scope_argv",
        (lambda argv: argv) if case == "cannot-scope" else (lambda argv: [*_SCOPE, *argv]),
    )
    monkeypatch.setattr(
        sandbox_mod,
        "background_scope_argv",
        lambda argv: [*argv[:3], "-p", "CPUWeight=bg", *argv[3:]],
    )
    monkeypatch.setattr(secrets, "token_hex", lambda n: "00112233aabbccdd")
    monkeypatch.setattr(backend_record, "publish", AsyncMock())
    if case == "unscoped":
        monkeypatch.setattr(sandbox_mod, "cgroup_scope_argv", lambda argv: argv)
    launch = per_chat_copy.parse_launch(_wire(**over))
    assert launch is not None
    key = PoolKey(
        server_name="browser",
        command_args_hash="a" * 8,
        effective_env_hash="e" * 8,
        work_dir=str(tmp_path),
        binary_version="1.0",
        os_uid=1000,
    )
    wrap_file.write_text("")
    raises = RuntimeError if expected is RuntimeError else OSError
    with pytest.raises(raises):
        await per_chat_copy.spawn_copy(
            key, launch, "node", ["s.js"], {}, str(tmp_path), 10.0, "g", "a"
        )
    if expected is RuntimeError:
        assert "argv" not in seen
    elif expected is None:
        assert seen["argv"] == ["launcher", "node", "s.js"]
    else:
        assert seen["argv"] == [*expected, "launcher", "node", "s.js"]
    assert not wrap_file.exists()
    assert per_chat_copy._LIVE_SCOPES == {}


@pytest.mark.asyncio
async def test_a_copy_carries_the_identity_of_the_launch_it_was_approved_as(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``mcp_call_meta`` compares it with the edition's own launch: the wrap is not in it."""
    from kiro_crew.mcp_gateway import hashing

    monkeypatch.setattr(
        per_chat_copy, "wrap_argv_for_copy", lambda launch, cmd, args, **kw: ([cmd, *args, "w"], "")
    )
    launch = per_chat_copy.parse_launch(_wire())
    assert launch is not None
    command, args = sys.executable, ["-c", "pass"]
    backend = await per_chat_copy.spawn_copy(
        _copy_key(tmp_path), launch, command, args, dict(os.environ), str(tmp_path), 10.0, "g", "a"
    )
    await finished(backend.process.wait(), "the copy exits")
    await finished(backend._stderr_task, "its stderr ends")
    assert backend.launch_hash == hashing.hash_command(command, args)
    assert backend.launch_argv == (command, *args)  # what a forced stop reads


def _launch_recorded_as(profile: str, argv: list[str]) -> per_chat_copy.PerChatLaunch:
    """The copy launch the engine's own record gives, recorded by the spawn's writer."""
    from types import SimpleNamespace

    from kiro_crew.acp import child_spawn_record, launch_fabric

    host = SimpleNamespace(
        _launch_process_cwd="",
        _spawn_work_dir="/work/chat",
        _bound_workspace_fd=None,
        _sandbox_wrapped_by_crew=True,
    )
    launch_fabric.record_child_spawn(
        host,
        wrap_kwargs={"mode": "standard"},
        background=False,
        session_host_profile=profile,
        env={"PATH": "/usr/bin"},
        argv=argv,
        agent_env={},
    )
    record = child_spawn_record.record_of(host)
    assert record is not None
    launch = per_chat_copy.parse_launch(
        per_chat_copy.launch_wire(record, "/work/chat", "dashboard:chat-1")
    )
    assert launch is not None
    return launch


_ENGINE = ["/opt/bin/engine", "acp"]
_IN_SLICE = ["scope", "--slice=kirocrew-agents-i.slice"]


@pytest.mark.parametrize(
    ("profile", "argv", "scoped"),
    [
        (
            sandbox_mod.RLIMIT_PROFILE_SESSION_HOST,
            [*_IN_SLICE, "-p", "CPUWeight=100", "--", *_ENGINE],
            True,
        ),
        (
            sandbox_mod.RLIMIT_PROFILE_UNWEIGHTED_SESSION_HOST,
            [*_IN_SLICE, "-p", "MemoryMax=1G", "--", *_ENGINE],
            True,
        ),
        (sandbox_mod.RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST, _ENGINE, False),
    ],
    ids=["weighted", "unweighted", "unbounded"],
)
def test_a_copy_of_any_scoped_engine_gets_its_engines_slice_checks(
    monkeypatch: pytest.MonkeyPatch, profile: str, argv: list[str], scoped: bool
) -> None:
    """Every engine in a scope, CPU weight or none, is a scoped launch: its copy is
    refused (the chat keeps its stub) unless the daemon's slice is the engine's, and
    is put in that slice. An engine with no scope gets no scope and no slice check."""
    from kiro_crew import sandbox_slice

    launch = _launch_recorded_as(profile, argv)
    assert launch.scoped is scoped
    assert launch.rlimit_profile == profile
    monkeypatch.setattr(sandbox_mod, "detect_backend", lambda mode: "linux")
    monkeypatch.setattr(sandbox_mod, "_probe_cgroup_scope", lambda: (True, ""))
    monkeypatch.setattr(sandbox_slice, "scope_parent_slice_name", lambda: "kirocrew-agents-i.slice")
    assert per_chat_copy.reproducible(launch) is True
    monkeypatch.setattr(sandbox_slice, "scope_parent_slice_name", lambda: "kirocrew-gatewayd.slice")
    assert per_chat_copy.reproducible(launch) is (not scoped)

    monkeypatch.setattr(sandbox_mod, "wrap_argv", lambda argv, **kw: (["launcher", *argv], None))
    monkeypatch.setattr(sandbox_mod, "wrapped_by_crew_sandbox", lambda argv: True)
    monkeypatch.setattr(
        sandbox_mod,
        "cgroup_scope_argv",
        lambda argv: ["scope", "--slice=kirocrew-gatewayd.slice", "--", *argv],
    )
    if scoped:
        with pytest.raises(RuntimeError, match="slice"):
            per_chat_copy.wrap_argv_for_copy(
                launch, "node", [], cgroup_scope_argv=sandbox_mod.cgroup_scope_argv
            )
    monkeypatch.setattr(
        sandbox_mod,
        "cgroup_scope_argv",
        lambda argv: [*_IN_SLICE, "--", *argv],
    )
    copy_argv, _cleanup = per_chat_copy.wrap_argv_for_copy(
        launch, "node", [], cgroup_scope_argv=sandbox_mod.cgroup_scope_argv
    )
    assert sandbox_slice.scope_slice_of(copy_argv) == "kirocrew-agents-i.slice"
