"""A per-chat copy starts only once its scope unit is on disk.

``backend_record.publish`` asks the daemon's one record writer (``write_loop``, the
fabric's half of ``sweepers._backend_record_writer``) for a write and says whether it
was written, and the copy's start refuses the copy when it was not: unrecorded, a
gatewayd that died would leave the copy's scope to no reap.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import sys
import threading
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.mcp_gateway import backend_record, per_chat_copy
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.testing.wait import DEFAULT_INTERVAL_SECS, async_wait_until, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "asks_wait")

UNIT_A = "kirocrew-pc-0123456789abcdef.scope"


@pytest.fixture
def asks_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the writer's own answer ends an ask; the case about the bound sets its own."""
    monkeypatch.setattr(backend_record, "PUBLISH_WAIT_SECS", 3600.0)  # flake-ok: never waited out


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    per_chat_copy._LIVE_SCOPES.clear()
    backend_record.set_target(None, None)
    yield
    per_chat_copy._LIVE_SCOPES.clear()
    backend_record.set_target(None, None)


def _pool(identities: list[tuple[int, Any]]) -> MagicMock:
    pool = MagicMock()
    pool.live_backend_identities = MagicMock(return_value=identities)
    pool.live_set_changed = asyncio.Event()
    return pool


def _disk_full(path: Path, record: str) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


@contextlib.asynccontextmanager
async def _writer(
    record: Path, pool: Any, write: Callable[[Path, str], Any] | None = None
) -> AsyncIterator["asyncio.Task[None]"]:
    """The record writer running for *pool*, with *record* as its target, writing with
    *write* (``atomic_write`` when ``None``)."""
    backend_record.set_target(record, pool)
    task = asyncio.ensure_future(backend_record.write_loop(pool, record, 3600.0, write))
    await async_wait_until(lambda: backend_record._WRITER.get("task") is task)
    try:
        yield task
    finally:
        task.cancel()
        with contextlib.suppress(BaseException):
            await task


@pytest.mark.asyncio
async def test_a_good_write_is_on_disk_and_says_so(tmp_path: Path) -> None:
    record = tmp_path / "gw.sock.backends"
    per_chat_copy._LIVE_SCOPES[UNIT_A] = (0, None)
    pool = _pool([(1234, "s")])
    async with _writer(record, pool):
        assert await finished(backend_record.publish(), "the write is answered") is True
    assert record.read_text(encoding="utf-8") == f"1234 s\n- - {UNIT_A}"


@pytest.mark.asyncio
async def test_a_failed_write_says_so_and_leaves_the_old_record(tmp_path: Path) -> None:
    record = tmp_path / "gw.sock.backends"
    record.write_text("1234 s", encoding="utf-8")
    async with _writer(record, _pool([(1234, "s"), (5678, "t")]), _disk_full):
        assert await finished(backend_record.publish(), "the write is answered") is False
    assert record.read_text(encoding="utf-8") == "1234 s"


@pytest.mark.asyncio
async def test_with_no_target_nothing_is_asked(tmp_path: Path) -> None:
    async with _writer(tmp_path / "gw.sock.backends", _pool([])):
        backend_record.set_target(None, None)
        assert await finished(backend_record.publish(), "the ask is refused") is False
        assert backend_record._ASKS == []


@pytest.mark.asyncio
async def test_an_ask_before_the_writer_starts_is_answered_once_it_runs(tmp_path: Path) -> None:
    """``run_gatewayd`` starts the writer after the front: a copy that starts first waits."""
    record, pool = tmp_path / "gw.sock.backends", _pool([(1234, "s")])
    backend_record.set_target(record, pool)
    asked = asyncio.ensure_future(backend_record.publish())
    await async_wait_until(lambda: len(backend_record._ASKS) == 1)
    assert not asked.done()
    async with _writer(record, pool):
        assert await finished(asked, "the ask is answered") is True
    assert record.read_text(encoding="utf-8") == "1234 s"


@pytest.mark.asyncio
async def test_once_the_writer_has_ended_the_ask_is_refused_at_once(tmp_path: Path) -> None:
    """No wait at all: the bound would otherwise hold every copy start for its length."""
    record, pool = tmp_path / "gw.sock.backends", _pool([])
    async with _writer(record, pool):
        pass
    assert backend_record._WRITER == {"ended": True}
    assert await finished(backend_record.publish(), "the ask is refused") is False
    assert backend_record._ASKS == []


@pytest.mark.asyncio
async def test_a_writer_that_ends_while_an_ask_waits_answers_it_false(tmp_path: Path) -> None:
    entered, release = threading.Event(), threading.Event()

    def _held(path: Path, record: str) -> None:
        entered.set()
        assert release.wait(30), "the test never let the write go on"

    try:
        async with _writer(tmp_path / "gw.sock.backends", _pool([]), _held) as task:
            asked = asyncio.ensure_future(backend_record.publish())
            await async_wait_until(entered.is_set)
            task.cancel()
            assert await finished(asked, "the ask is answered") is False
    finally:
        release.set()


@pytest.mark.asyncio
async def test_a_writer_that_never_starts_is_waited_for_only_so_long(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One bound for the whole wait, the writer's start and its answer together."""
    monkeypatch.setattr(backend_record, "PUBLISH_WAIT_SECS", 0.0)
    backend_record.set_target(tmp_path / "gw.sock.backends", _pool([]))
    assert await backend_record.publish() is False
    assert backend_record._ASKS == []


@pytest.mark.asyncio
async def test_a_copy_start_cancelled_while_it_waits_leaves_no_ask_and_no_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox

    monkeypatch.setattr(
        per_chat_copy,
        "wrap_argv_for_copy",
        lambda launch, cmd, args, **kw: (["systemd-run", "--unit", UNIT_A, "--", cmd], None),
    )
    spawned = AsyncMock(side_effect=AssertionError("the copy was started unrecorded"))
    monkeypatch.setattr(sandbox, "create_subprocess_limited", spawned)
    backend_record.set_target(tmp_path / "gw.sock.backends", _pool([]))  # no writer yet
    start, _on_disk = _copy_start(tmp_path, monkeypatch, tmp_path / "gw.sock.backends")
    task = asyncio.ensure_future(start())
    await async_wait_until(lambda: len(backend_record._ASKS) == 1)
    assert UNIT_A in per_chat_copy._LIVE_SCOPES
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert backend_record._ASKS == []
    assert UNIT_A not in per_chat_copy._LIVE_SCOPES
    spawned.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_write_that_fails_with_a_bug_ends_the_writer_and_refuses_the_ask(
    tmp_path: Path,
) -> None:
    def _bug(path: Path, record: str) -> None:
        raise ValueError("bug")

    pool = _pool([])
    backend_record.set_target(tmp_path / "gw.sock.backends", pool)
    task = asyncio.ensure_future(
        backend_record.write_loop(pool, tmp_path / "gw.sock.backends", 3600.0, _bug)
    )
    await async_wait_until(lambda: backend_record._WRITER.get("task") is task)
    assert await finished(backend_record.publish(), "the ask is refused") is False
    with pytest.raises(ValueError):
        await finished(task, "the writer ends on the bug")


@pytest.mark.asyncio
async def test_a_failed_write_starts_no_copy_and_the_chat_gets_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox
    from kiro_crew.mcp_gateway.daemon import admission_protocol

    wrap_file = tmp_path / "launcher.sh"
    wrap_file.write_text("")
    monkeypatch.setattr(
        per_chat_copy,
        "wrap_argv_for_copy",
        lambda launch, cmd, args, **kw: (
            ["systemd-run", "--scope", "--unit", UNIT_A, "--", cmd, *args],
            str(wrap_file),
        ),
    )
    spawned = AsyncMock(side_effect=AssertionError("the copy was started unrecorded"))
    monkeypatch.setattr(sandbox, "create_subprocess_limited", spawned)
    launch = per_chat_copy.parse_launch(
        {
            "wrap": {"mode": "standard"},
            "background": False,
            "scoped": True,
            "wrapped": False,
            "rlimit": "session-host",
            "env": {"PATH": "/usr/bin"},
            "work_dir": str(tmp_path),
            "scope_owner": "dashboard:chat-1",
            "slice": "kirocrew-agents-i.slice",
        }
    )
    assert launch is not None
    key = PoolKey(
        server_name="browser",
        command_args_hash="a" * 8,
        effective_env_hash="e" * 8,
        work_dir=str(tmp_path),
        binary_version="1",
        os_uid=1000,
    )
    async with _writer(tmp_path / "gw.sock.backends", _pool([]), _disk_full):
        with pytest.raises(RuntimeError) as refused:
            await per_chat_copy.spawn_copy(
                key, launch, "node", ["s.js"], {}, str(tmp_path), 10.0, "g", "a"
            )
    spawned.assert_not_awaited()
    assert UNIT_A not in per_chat_copy._LIVE_SCOPES
    assert not wrap_file.exists()

    # The chat's stub is answered with that error, terminal: no exec of its own.
    frames: list[dict[str, Any]] = []

    async def _sent(writer: Any, frame: dict[str, Any]) -> None:
        frames.append(frame)

    monkeypatch.setattr(admission_protocol, "_write_json_line", _sent)
    monkeypatch.setattr(admission_protocol, "facade", MagicMock())
    await admission_protocol._refuse_ensure_backend(
        refused.value,
        MagicMock(),
        MagicMock(),
        exclusive=False,
        caller=None,
        pool_key=key,
        admission=None,
    )
    assert frames == [
        {
            "type": "rejected",
            "reason": "internal error: the MCP server was not started: "
            "gatewayd could not save its process record",
        }
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="a copy's scope unit is systemd's")
@pytest.mark.asyncio
async def test_a_copy_the_http_front_starts_before_the_first_heartbeat_is_recorded(
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The HTTP front serves before the heartbeat runs: a copy it starts then is on
    disk before its process starts, and the old record was moved aside first."""
    from kiro_crew import sandbox
    from kiro_crew.mcp_gateway import gatewayd as gw
    from kiro_crew.mcp_gateway import http_front, http_listener, transport

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    sock = short_sock_dir / "gw.sock"
    await asyncio.to_thread(transport.prepare_dir, sock)
    record = backend_record.record_path(sock)
    record.write_text("222 b\n", encoding="utf-8")
    monkeypatch.setattr(
        per_chat_copy,
        "wrap_argv_for_copy",
        lambda launch, cmd, args, **kw: (["systemd-run", "--unit", UNIT_A, "--", cmd], None),
    )
    on_disk: list[str] = []

    async def _process_starts(*_a: Any, **_kw: Any) -> Any:
        on_disk.append(record.read_text(encoding="utf-8") if record.exists() else "absent")
        raise OSError(errno.EAGAIN, "stop here")

    monkeypatch.setattr(sandbox, "create_subprocess_limited", _process_starts)
    from kiro_crew.mcp_gateway.daemon import sweepers

    real_detach, real_write = backend_record.detach, sweepers.atomic_write

    def _detach(path: Path) -> list[Path]:
        aside = real_detach(path)
        on_disk.append("moved aside: " + aside[0].read_text(encoding="utf-8"))
        return aside

    def _write(path: Path, text: str) -> None:
        real_write(path, text)
        on_disk.append("written")

    monkeypatch.setattr(backend_record, "detach", _detach)
    monkeypatch.setattr(sweepers, "atomic_write", _write)
    launch = per_chat_copy.parse_launch(
        {
            "wrap": {"mode": "standard"},
            "background": False,
            "scoped": True,
            "wrapped": False,
            "rlimit": "session-host",
            "env": {"PATH": "/usr/bin"},
            "work_dir": str(tmp_path),
            "scope_owner": "dashboard:chat-1",
            "slice": "kirocrew-agents-i.slice",
        }
    )
    assert launch is not None
    key = PoolKey(
        server_name="browser",
        command_args_hash="a" * 8,
        effective_env_hash="e" * 8,
        work_dir=str(tmp_path),
        binary_version="1",
        os_uid=1000,
    )
    stop = asyncio.Event()
    copies: list[asyncio.Future[None]] = []

    async def _copy() -> None:
        # The front hands a request on and returns; the copy starts on its own task,
        # here before run_gatewayd has started the record writer.
        with pytest.raises(OSError):
            await per_chat_copy.spawn_copy(
                key, launch, "node", [], {}, str(tmp_path), 10.0, "g", "a"
            )
        stop.set()

    async def _front_starts(*_a: Any) -> None:
        copies.append(asyncio.ensure_future(_copy()))

    monkeypatch.setattr(http_listener, "adopt_handed", lambda fd: object())
    monkeypatch.setattr(http_front, "start", _front_starts)
    monkeypatch.setattr(backend_record, "_kill_pinned", AsyncMock(return_value="not_found"))
    daemon = gw.run_gatewayd(  # flake-ok: no backend starts, so no idle bound runs out
        sock, max_backends=1, idle_timeout_secs=60, stop_event=stop
    )
    await finished(daemon, "the daemon serves, its front starts a copy, and it stops")
    await finished(copies[0], "the copy start ends")
    assert on_disk == ["moved aside: 222 b\n", "written", f"- - {UNIT_A}"]
    assert backend_record._TARGET == {}


@pytest.mark.skipif(sys.platform == "win32", reason="the daemon's endpoint is a socket here")
@pytest.mark.asyncio
async def test_the_daemon_clears_the_target_even_when_its_heartbeat_never_ran(
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No later publish writes the record of a daemon that has stopped."""
    from kiro_crew.mcp_gateway import gatewayd as gw
    from kiro_crew.mcp_gateway import transport

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    sock = short_sock_dir / "gw.sock"
    await asyncio.to_thread(transport.prepare_dir, sock)
    stop = asyncio.Event()
    seen: list[Any] = []

    async def _heartbeat(*_a: Any, **_kw: Any) -> None:
        seen.append(backend_record._TARGET.get("path"))
        stop.set()

    monkeypatch.setattr(gw, "_heartbeat_sweeper", _heartbeat)
    daemon = gw.run_gatewayd(  # flake-ok: no backend starts, so no idle bound runs out
        sock, max_backends=1, idle_timeout_secs=60, stop_event=stop
    )
    await finished(daemon, "the daemon starts and stops")
    assert seen == [backend_record.record_path(sock)]
    assert backend_record._TARGET == {}
    assert await finished(backend_record.publish(), "the ask is refused") is False
    assert not backend_record.record_path(sock).exists()


class _ProcessStubbed(OSError):
    """The copy reached its process start, which the test stubs out."""


def _copy_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: Path) -> Any:
    """A copy start with a scope unit whose process start reads the record on disk."""
    from kiro_crew import sandbox

    monkeypatch.setattr(
        per_chat_copy,
        "wrap_argv_for_copy",
        lambda launch, cmd, args, **kw: (["systemd-run", "--unit", UNIT_A, "--", cmd], None),
    )
    on_disk: list[str] = []

    async def _process_starts(*_a: Any, **_kw: Any) -> Any:
        on_disk.append(record.read_text(encoding="utf-8") if record.exists() else "absent")
        raise _ProcessStubbed("the process start is stubbed")

    monkeypatch.setattr(sandbox, "create_subprocess_limited", _process_starts)
    launch = per_chat_copy.parse_launch(
        {
            "wrap": {"mode": "standard"},
            "background": False,
            "scoped": True,
            "wrapped": False,
            "rlimit": "session-host",
            "env": {"PATH": "/usr/bin"},
            "work_dir": str(tmp_path),
            "scope_owner": "dashboard:chat-1",
            "slice": "kirocrew-agents-i.slice",
        }
    )
    assert launch is not None
    key = PoolKey(
        server_name="browser",
        command_args_hash="a" * 8,
        effective_env_hash="e" * 8,
        work_dir=str(tmp_path),
        binary_version="1",
        os_uid=1000,
    )

    async def start() -> BaseException:
        try:
            await per_chat_copy.spawn_copy(
                key, launch, "node", [], {}, str(tmp_path), 10.0, "g", "a"
            )
        except Exception as exc:
            return exc
        raise AssertionError("the stubbed process start always raises")

    return start, on_disk


def _heartbeat_ended() -> bool:
    return not any(
        t.get_name() == "mcp-gateway-heartbeat-sweeper" and not t.done()
        for t in asyncio.all_tasks()
    )


@pytest.mark.skipif(sys.platform == "win32", reason="a copy's scope unit is systemd's")
@pytest.mark.asyncio
async def test_a_copy_that_reaches_its_write_while_the_stop_drains_is_recorded(
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch, drain_open: None
) -> None:
    """The heartbeat has ended when the stop begins, while the front still drains its
    calls: a copy that reaches its write then is on the record before its process."""
    from kiro_crew.mcp_gateway import gatewayd as gw
    from kiro_crew.mcp_gateway import http_front, http_listener, transport

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    sock = short_sock_dir / "gw.sock"
    await asyncio.to_thread(transport.prepare_dir, sock)
    start, on_disk = _copy_start(tmp_path, monkeypatch, backend_record.record_path(sock))
    stop = asyncio.Event()
    draining = asyncio.Event()
    outcomes: list[BaseException] = []
    copies: list[asyncio.Future[None]] = []

    async def _late_copy() -> None:
        await draining.wait()
        await async_wait_until(_heartbeat_ended)
        outcomes.append(await finished(start(), "the late copy start"))

    async def _front_starts(*_a: Any) -> None:
        copies.append(asyncio.ensure_future(_late_copy()))

    async def _begin_stop() -> None:
        draining.set()

    monkeypatch.setattr(http_listener, "adopt_handed", lambda fd: object())
    monkeypatch.setattr(http_front, "start", _front_starts)
    monkeypatch.setattr(http_front, "begin_stop", _begin_stop)
    # The front's call is in flight until the copy start has ended: the stop drains it.
    monkeypatch.setattr(http_front, "calls_in_flight", lambda: int(not copies[0].done()))
    daemon = asyncio.ensure_future(
        gw.run_gatewayd(  # flake-ok: no backend starts, so no idle bound runs out
            sock, max_backends=1, idle_timeout_secs=60, stop_event=stop
        )
    )
    await async_wait_until(lambda: bool(copies) and bool(backend_record._TARGET))
    stop.set()
    await finished(daemon, "the daemon drains the copy start and stops")
    assert on_disk == [f"- - {UNIT_A}"]
    assert [type(exc) for exc in outcomes] == [_ProcessStubbed]  # not a refusal
    assert backend_record._TARGET == {}


@pytest.mark.skipif(sys.platform == "win32", reason="a copy's scope unit is systemd's")
@pytest.mark.asyncio
async def test_a_stray_cancel_that_ends_the_heartbeat_leaves_copies_recorded(
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel not aimed at the heartbeat ends it inside a tick; the daemon serves on
    and the next copy is still on the record before its process starts."""
    from kiro_crew.mcp_gateway import gatewayd as gw
    from kiro_crew.mcp_gateway import http_front, http_listener, transport
    from kiro_crew.mcp_gateway.pool import BackendPool

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    sock = short_sock_dir / "gw.sock"
    await asyncio.to_thread(transport.prepare_dir, sock)
    start, on_disk = _copy_start(tmp_path, monkeypatch, backend_record.record_path(sock))
    ticks: list[int] = []
    real_snapshot = BackendPool.snapshot

    async def _snapshot(self: Any) -> Any:
        ticks.append(1)
        if len(ticks) == 2:
            raise asyncio.CancelledError
        return await real_snapshot(self)

    monkeypatch.setattr(BackendPool, "snapshot", _snapshot)
    # A short tick only brings the second tick sooner; nothing waits on its length.
    monkeypatch.setattr(gw, "_HEARTBEAT_SWEEP_INTERVAL_SECS", DEFAULT_INTERVAL_SECS)
    monkeypatch.setattr(http_listener, "adopt_handed", lambda fd: object())
    monkeypatch.setattr(http_front, "start", AsyncMock())
    stop = asyncio.Event()
    daemon = asyncio.ensure_future(
        gw.run_gatewayd(  # flake-ok: no backend starts, so no idle bound runs out
            sock, max_backends=1, idle_timeout_secs=60, stop_event=stop
        )
    )
    try:
        await async_wait_until(lambda: len(ticks) >= 2 and _heartbeat_ended())
        assert not daemon.done()
        outcome = await finished(start(), "the copy start")
    finally:
        stop.set()
        await finished(daemon, "the daemon stops")
    assert len(ticks) == 2
    assert on_disk == [f"- - {UNIT_A}"]
    assert isinstance(outcome, _ProcessStubbed)  # not a refusal


@pytest.mark.asyncio
async def test_a_write_no_thread_could_run_leaves_the_writer_alive(tmp_path: Path) -> None:
    """At the host's thread limit ``asyncio.to_thread`` raises ``RuntimeError``."""
    record, fails = tmp_path / "gw.sock.backends", [True]

    def no_thread_once(path: Path, text: str) -> None:
        if fails and fails.pop():
            raise RuntimeError("can't start new thread")
        path.write_text(text, encoding="utf-8")

    async with _writer(record, _pool([(1234, "s")]), no_thread_once):
        assert await finished(backend_record.publish(), "the write is answered") is False
        assert await finished(backend_record.publish(), "the next write is answered") is True
    assert record.read_text(encoding="utf-8") == "1234 s"
