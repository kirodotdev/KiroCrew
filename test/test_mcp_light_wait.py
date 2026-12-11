"""A relayed server waits for its first request as a light interpreter (``mcp_light_wait``).

Once the gateway's list is out, ``mcp_listing_relay.wait_lightly`` ``exec``s the server's
own command line again on Linux, with ``mcp_light_wait.ENV`` set; the package's
``__init__`` waits there before any other import, holding only ``os``, ``sys`` and
``json``. What is held here: the wait reads only a whole plain ping or notification,
answers the ping with the bytes the loop writes, and leaves anything else unread in
stdin's buffer; it loads none of the package; the start-up then resumes past the relayed
answers and serves the request; ``wait_lightly`` execs only where the launch, the stdio
and the platform let it start again as it was (never off Linux: Windows reads stdin
through a pump thread, macOS is not yet measured), and the process it resumes into never
execs again.
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import subprocess
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp_shared_helpers import _framing_undetected  # noqa: F401 -- autouse fixture
from test_mcp_slim_entry import _child_env

import kiro_crew
from kiro_crew import (
    inherited_signal_ignores,
)
from kiro_crew import mcp_light_wait as light
from kiro_crew import mcp_listing_relay as relay
from kiro_crew import (
    mcp_shared_wire,
    platform_compat,
    sandbox_launch_mark,
)
from kiro_crew.platform import tree_liveness
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kiro_crew.validation_parts.wire_envelopes import validate_jsonrpc_response

posix_only = pytest.mark.skipif(not platform_compat.IS_POSIX, reason="the light wait is POSIX only")
#: The module's one interpreter child is shared by its tests: one worker runs them (D8).
pytestmark = pytest.mark.xdist_group(name="mcp_light_wait")

_PING = {"jsonrpc": "2.0", "id": 7, "method": "ping"}
_NOTE = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}}
_CALL = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "alpha"}}
_LIST = {"jsonrpc": "2.0", "id": 4, "method": "tools/list"}


def _bare(*frames: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(f).encode() + b"\n" for f in frames)


def _sized(frame: dict[str, Any]) -> bytes:
    body = json.dumps(frame).encode()
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


def test_its_constants_are_the_relays() -> None:
    assert light.MAX_CARRIED_BEFORE_BOOT == relay.MAX_CARRIED_BEFORE_BOOT


@pytest.mark.parametrize(
    ("held", "framing", "expected"),
    [
        (_bare(_PING), "bare", "ping"),
        (_bare(_NOTE), "bare", "notification"),
        (_sized(_PING), "content-length", "ping"),
        (_bare(_CALL), "bare", None),  # a request: the server's
        (_bare({**_PING, "id": True}), "bare", None),  # an id the validator may read otherwise
        (_bare({**_PING, "extra": 1}), "bare", None),
        (_bare({**_NOTE, "params": [1]}), "bare", None),
    ],
)
def test_only_a_plain_ping_or_notification_is_read_here(
    held: bytes, framing: str, expected: str | None
) -> None:
    frame = light.one_frame(held, framing)
    assert frame is not None and frame[0] == len(held)
    assert light.kind(frame[1]) == expected


@pytest.mark.parametrize(
    ("held", "framing"),
    [
        (_bare(_PING)[:-1], "bare"),  # no whole line yet
        (_sized(_PING)[:-3], "content-length"),  # no whole body yet
        (_sized(_PING), "bare"),  # a header on a bare stream
        (_bare(_PING), "content-length"),
        (b"[1, 2]\n", "bare"),
        (b"{not json}\n", "bare"),
        (_bare(_PING), None),
        (_bare({**_NOTE, "params": {"x": "y" * light.MAX_FRAME_BYTES}}), "bare"),
    ],
)
def test_a_frame_it_is_not_sure_of_is_not_read(held: bytes, framing: str | None) -> None:
    assert light.one_frame(held, framing) is None


@pytest.mark.parametrize("framing", ["bare", "content-length"])
def test_a_ping_is_answered_with_the_bytes_the_loop_writes(framing: str) -> None:
    read_fd, write_fd = os.pipe()
    try:
        light.answer_ping("p-1", framing, write_fd)
        got = os.read(read_fd, 4096)
    finally:
        os.close(read_fd)
        os.close(write_fd)
    body = json.dumps(validate_jsonrpc_response({"jsonrpc": "2.0", "id": "p-1", "result": {}}))
    if framing == "bare":
        assert got == body.encode() + b"\n"
    else:
        assert got == _sized(json.loads(body))


def _pipe_buffer(data: bytes, *, close: bool) -> tuple[io.BufferedReader, int]:
    read_fd, write_fd = os.pipe()
    os.write(write_fd, data)
    if close:
        os.close(write_fd)
        write_fd = -1
    return io.open(read_fd, "rb"), write_fd


def test_the_wait_ends_on_a_request_and_leaves_it_unread() -> None:
    buffer, write_fd = _pipe_buffer(_bare(_NOTE, _PING, _CALL, _LIST), close=False)
    out_r, out_w = os.pipe()
    try:
        assert light.wait(buffer, "bare", out_w) == [_NOTE]
        assert os.read(out_r, 4096) == _bare({"jsonrpc": "2.0", "id": 7, "result": {}})
        stdin = io.TextIOWrapper(buffer)
        assert mcp_shared_wire._read_message(stdin) == _CALL  # still there, for the loop
        assert mcp_shared_wire._read_message(stdin) == _LIST
    finally:
        buffer.close()
        for fd in (write_fd, out_r, out_w):
            os.close(fd)


def test_a_client_that_leaves_first_boots_nothing() -> None:
    buffer, _ = _pipe_buffer(_bare(_NOTE), close=True)
    with buffer:
        assert light.wait(buffer, "bare", 1) is None


def test_a_ping_to_a_closed_stdout_ends_the_wait_for_the_loop() -> None:
    buffer, write_fd = _pipe_buffer(_bare(_NOTE, _PING), close=False)
    out_r, out_w = os.pipe()
    os.close(out_r)  # the client stopped reading
    try:
        assert light.wait(buffer, "bare", out_w) == [_NOTE]
    finally:
        buffer.close()
        os.close(write_fd)
        os.close(out_w)


def test_notifications_alone_end_the_wait_at_the_cap() -> None:
    note = b'{"jsonrpc":"2.0","method":"n"}\n'  # 65 of these fit one 4 KB pipe buffer
    buffer, write_fd = _pipe_buffer(note * (light.MAX_CARRIED_BEFORE_BOOT + 1), close=False)
    try:
        assert len(light.wait(buffer, "bare", 1)) == light.MAX_CARRIED_BEFORE_BOOT
    finally:
        buffer.close()
        os.close(write_fd)


#: One child for the module (D8). It is the process ``wait_lightly`` execs, minus the
#: exec itself: the waiter is loaded by its path (as the package's ``__init__`` loads it,
#: before any other import), waits with the state naming this pid, reports what it has
#: loaded once the wait ends, then runs ``python -m kiro_crew mcp-guide``, which resumes.
_LIGHT_PROGRAM = (
    "import importlib.util, os, sys\n"
    "name, path, state = 'kiro_crew.mcp_light_wait', sys.argv[1], sys.argv[2]\n"
    "spec = importlib.util.spec_from_file_location(name, path)\n"
    "light = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(light)\n"
    "sys.modules[name] = light\n"
    "os.environ[light.ENV] = state.replace('PID', str(os.getpid()))\n"
    "light.run_from_package()\n"
    "import json, runpy\n"
    "print('MODULES ' + json.dumps(sorted(sys.modules)), file=sys.stderr, flush=True)\n"
    "sys.argv[:] = ['kiro_crew', 'mcp-guide']\n"
    "runpy.run_module('kiro_crew', run_name='__main__', alter_sys=True)\n"
)


@pytest.fixture(scope="module")
def light_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[list[dict], set[str]]:
    """The answers the light process wrote, and the modules it held when its wait ended:
    a ping, a notification, then ``tools/list``, which boots ``python -m kiro_crew
    mcp-guide`` in the same process."""
    if not platform_compat.IS_POSIX:
        pytest.skip("the light wait is POSIX only")
    tmp_path = tmp_path_factory.mktemp("light")
    (tmp_path / "home").mkdir()
    state = json.dumps(
        {
            "pid": 0,
            "command": "mcp-guide",
            "framing": "bare",
            "init": {"protocolVersion": "2024-11-05", "capabilities": {}},
            "fetch_ms": 1.0,
            "sandbox": False,
            "lock": -1,
        }
    ).replace('"pid": 0', '"pid": PID')
    done = subprocess.run(
        [sys.executable, "-c", _LIGHT_PROGRAM, light.__file__, state],
        input=_bare(_PING, _NOTE, _LIST),
        env=_child_env(tmp_path, KIROCREW_PROJECT_DIR=str(tmp_path)),
        cwd=str(tmp_path),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,  # half pytest's own 120 s: a stuck child fails here
        check=False,
    )
    stderr = done.stderr.decode()
    marked = [line for line in stderr.splitlines() if line.startswith("MODULES ")]
    assert done.returncode == 0 and marked, stderr[-2000:]
    answers = [json.loads(line) for line in done.stdout.decode().splitlines()]
    return answers, set(json.loads(marked[-1][len("MODULES ") :]))


@posix_only
def test_the_waiting_process_loads_nothing_of_the_package(
    light_run: tuple[list[dict], set[str]],
) -> None:
    answers, loaded = light_run
    assert answers[0] == {"jsonrpc": "2.0", "id": 7, "result": {}}  # answered light
    forbidden = {"asyncio", "ssl", "_ssl", "hashlib", "_hashlib", "urllib", "logging"}
    assert not forbidden & loaded
    assert {m for m in loaded if m.startswith("kiro_crew")} == {"kiro_crew.mcp_light_wait"}


@posix_only
def test_the_first_request_boots_the_server_in_the_same_process(
    light_run: tuple[list[dict], set[str]],
) -> None:
    """End to end: the request the wait left unread is served by the booted loop, past
    the relayed answers."""
    answers, _ = light_run
    assert len(answers) == 2
    assert answers[1]["id"] == 4 and answers[1]["result"]["tools"]  # the booted loop's own list


def test_the_package_waits_before_it_imports_anything_else() -> None:
    """``kiro_crew/__init__`` reads the marker and waits before its first other import."""
    tree = ast.parse(Path(kiro_crew.__file__).read_text(encoding="utf-8"))
    body = [n for n in tree.body if not isinstance(n, ast.Expr)]  # the docstring
    assert [ast.unparse(n) for n in body[:2]] == ["from __future__ import annotations", "import os"]
    hook = body[2]
    assert isinstance(hook, ast.If) and repr(light.ENV) in ast.unparse(hook.test)
    assert "run_from_package" in ast.unparse(hook)


@pytest.mark.parametrize("pid", ["other", "missing"])
def test_a_marker_this_process_did_not_set_waits_for_nothing(
    pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {"framing": "bare"}
    if pid == "other":
        state["pid"] = os.getpid() + 1  # inherited from a parent, or set by hand
    monkeypatch.setenv(light.ENV, json.dumps(state))
    monkeypatch.setattr(light, "resumed", None)
    light.run_from_package()  # returns at once: no read of stdin
    assert light.resumed is None and light.ENV not in os.environ


# ── wait_lightly / resume_after_light_wait ──────────────────────────────────


_LAUNCH = ["/v/bin/python", "-P", "-m", "kiro_crew", "mcp-guide"]


@pytest.fixture
def can_exec(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str], dict[str, str]]]:
    """Every condition for the exec met, and ``os.execve`` recorded instead of run."""
    calls: list[tuple[str, list[str], dict[str, str]]] = []
    main = types.ModuleType("__main__")
    main.__spec__ = types.SimpleNamespace(name="kiro_crew.__main__")  # type: ignore[assignment]
    monkeypatch.setitem(sys.modules, "__main__", main)
    monkeypatch.setattr(sys, "orig_argv", _LAUNCH)
    monkeypatch.setattr(platform_compat, "IS_POSIX", True)
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(mcp_shared_wire, "_framing", "bare")
    monkeypatch.setattr(relay, "_stdio_handed_over", lambda: True)
    monkeypatch.setattr(relay, "_OUTCOME", relay._Outcome())
    monkeypatch.setattr(tree_liveness, "_HELD_FD", None)
    monkeypatch.setattr(
        os, "execve", lambda exe, args, env: calls.append((exe, list(args), dict(env)))
    )
    return calls


def _listed() -> relay.RelayedFrames:
    frames = relay.RelayedFrames()
    frames.init_params, frames.listed = {"capabilities": {"x": 1}}, True
    return frames


def test_the_relayed_server_runs_its_own_command_line_again_to_wait(
    can_exec: list[tuple[str, list[str], dict[str, str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same interpreter, same command line, so /proc reads as the declared launch (the MCP
    footprint, the ACP liveness oracle); the marker carries what the re-run resumes from."""
    kept: list[str] = []

    @contextlib.contextmanager
    def keep() -> Iterator[tuple[int, ...]]:
        kept.append("in")
        assert can_exec == []
        yield ()
        kept.append("out")

    monkeypatch.setattr(inherited_signal_ignores, "kept_across_exec", keep)
    read_fd, write_fd = os.pipe()
    monkeypatch.setattr(tree_liveness, "_HELD_FD", read_fd)
    monkeypatch.setattr(sandbox_launch_mark, "_launched_in_sandbox", True)
    try:
        relay.wait_lightly("mcp-guide", _listed())
        assert os.get_inheritable(read_fd)  # the tree hold lasts through the exec
    finally:
        os.close(read_fd)
        os.close(write_fd)
    assert kept == ["in", "out"]  # the exec runs inside kept_across_exec
    ((exe, args, env),) = can_exec
    assert exe == sys.executable and args == _LAUNCH
    state = json.loads(env[light.ENV])
    assert state == {
        "pid": os.getpid(),
        "command": "mcp-guide",
        "framing": "bare",
        "init": {"capabilities": {"x": 1}},
        "fetch_ms": 0.0,
        "sandbox": True,
        "lock": read_fd,
    }
    assert {k: v for k, v in env.items() if k != light.ENV} == dict(os.environ)


@pytest.mark.parametrize(
    "why",
    [
        "windows",
        "macos",
        "framing",
        "frozen",
        "resumed",
        "pending",
        "pump",
        "entry",
        "stdio",
        "executable",
        "launch",
    ],
)
def test_where_it_cannot_start_again_as_it_was_it_waits_in_place(
    why: str, can_exec: list[tuple[str, list[str], dict[str, str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    frames = _listed()
    if why == "windows":  # stdin is read by a pump thread there: that path stays as it is
        monkeypatch.setattr(platform_compat, "IS_POSIX", False)
        monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    elif why == "macos":  # not yet measured or tested there: waits in place
        monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    elif why == "framing":
        monkeypatch.setattr(mcp_shared_wire, "_framing", None)
    elif why == "frozen":
        monkeypatch.setattr(sys, "frozen", True, raising=False)
    elif why == "resumed":
        relay._OUTCOME.resumed = True
    elif why == "pending":
        frames.pending.append(_CALL)  # a healed retry: the request is read already
    elif why == "pump":
        frames.pump = object()  # type: ignore[assignment]
    elif why == "executable":
        monkeypatch.setattr(sys, "executable", "")  # Python could not name its own binary
    elif why == "launch":
        monkeypatch.setattr(sys, "orig_argv", [])
    elif why == "entry":
        monkeypatch.setitem(sys.modules, "__main__", types.ModuleType("__main__"))
    else:
        monkeypatch.setattr(relay, "_stdio_handed_over", lambda: False)
    relay.wait_lightly("mcp-guide", frames)
    assert can_exec == []


def test_a_failed_exec_leaves_the_server_waiting_in_place(
    can_exec: list[tuple[str, list[str], dict[str, str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(exe: str, args: list[str], env: dict[str, str]) -> None:
        raise OSError("no exec")

    monkeypatch.setattr(os, "execve", refuse)
    read_fd, write_fd = os.pipe()
    monkeypatch.setattr(tree_liveness, "_HELD_FD", read_fd)
    try:
        relay.wait_lightly("mcp-guide", _listed())  # returns
        assert not os.get_inheritable(read_fd)
    finally:
        os.close(read_fd)
        os.close(write_fd)


def test_the_resumed_process_takes_the_order_from_the_relayed_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(relay, "_OUTCOME", relay._Outcome())
    monkeypatch.setattr(mcp_shared_wire, "_framing", None)
    monkeypatch.setattr(sandbox_launch_mark, "_launched_in_sandbox", False)
    monkeypatch.setattr(tree_liveness, "_HELD_FD", None)
    read_fd, write_fd = os.pipe()
    os.set_inheritable(read_fd, True)
    state = {
        "command": "mcp-guide",
        "framing": "content-length",
        "init": {"a": 1},
        "fetch_ms": 2,
        "sandbox": True,
        "lock": read_fd,
    }
    monkeypatch.setattr(light, "resumed", (state, [_NOTE]))
    try:
        frames = relay.relay_before_boot("mcp-guide")  # resumes: the one attempt, made
        assert tree_liveness.held_lock_fd() == read_fd and not os.get_inheritable(read_fd)
    finally:
        os.close(read_fd)
        os.close(write_fd)
    assert mcp_shared_wire._framing == "content-length"
    assert sandbox_launch_mark.launched_in_sandbox()
    assert frames is not None and frames.listed and frames.init_params == {"a": 1}
    assert list(frames.pending) == [_NOTE]
    relay.wait_lightly("mcp-guide", frames)  # never again: nothing to exec, returns
