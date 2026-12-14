"""A per-chat copy starts only once its scope unit is on disk.

``backend_record.publish`` says whether it wrote the record, and the copy's start
refuses the copy when it did not: unrecorded, a gatewayd that died would leave the
copy's scope to no reap.
"""

from __future__ import annotations

import asyncio
import errno
import sys
import threading
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.mcp_gateway import backend_record, per_chat_copy
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.testing.wait import DEFAULT_INTERVAL_SECS, async_wait_until, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

UNIT_A = "kirocrew-pc-0123456789abcdef.scope"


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
    return pool


def _disk_full(path: Path, record: str) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.asyncio
async def test_a_good_write_is_on_disk_and_says_so(tmp_path: Path) -> None:
    record = tmp_path / "gw.sock.backends"
    per_chat_copy._LIVE_SCOPES[UNIT_A] = (0, None)
    backend_record.set_target(record, _pool([(1234, "s")]))
    assert await backend_record.publish() is True
    assert record.read_text(encoding="utf-8") == f"1234 s\n- - {UNIT_A}"


@pytest.mark.asyncio
async def test_a_failed_write_says_so_and_leaves_the_old_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "gw.sock.backends"
    record.write_text("1234 s", encoding="utf-8")
    monkeypatch.setattr(backend_record, "write", _disk_full)
    backend_record.set_target(record, _pool([(1234, "s"), (5678, "t")]))
    assert await backend_record.publish() is False
    assert record.read_text(encoding="utf-8") == "1234 s"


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
    monkeypatch.setattr(backend_record, "write", _disk_full)
    backend_record.set_target(tmp_path / "gw.sock.backends", _pool([]))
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


@pytest.mark.asyncio
async def test_a_write_that_fails_with_a_bug_is_raised_not_read_as_a_full_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _bug(path: Path, record: str) -> None:
        raise ValueError("bug")

    monkeypatch.setattr(backend_record, "write", _bug)
    backend_record.set_target(tmp_path / "gw.sock.backends", _pool([]))
    with pytest.raises(ValueError):
        await backend_record.publish()


@pytest.mark.parametrize("every_task", [False, True], ids=["the_caller", "every_task"])
@pytest.mark.asyncio
async def test_a_cancel_during_the_write_cannot_let_an_older_record_land_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, every_task: bool
) -> None:
    """A second publish waits for the cancelled one's write thread to end, also when
    the cancel reaches every task, as a loop's teardown sends it."""
    record = tmp_path / "gw.sock.backends"
    real_write = backend_record.write
    entered, release = threading.Event(), threading.Event()
    landed: list[str] = []

    def _write(path: Path, text: str) -> None:
        if not entered.is_set():  # the first, older write is held mid-way
            entered.set()
            assert release.wait(30), "the test never let the older write go on"
        real_write(path, text)
        landed.append(text)

    monkeypatch.setattr(backend_record, "write", _write)
    identities: list[tuple[int, Any]] = [(1111, "old")]
    pool = MagicMock()
    pool.live_backend_identities = MagicMock(side_effect=lambda: list(identities))
    backend_record.set_target(record, pool)
    before = asyncio.all_tasks()
    older = asyncio.ensure_future(backend_record.publish())
    newer = None
    try:
        await async_wait_until(entered.is_set)
        for task in asyncio.all_tasks() - before if every_task else {older}:
            task.cancel()
        per_chat_copy._LIVE_SCOPES[UNIT_A] = (0, None)
        identities.append((2222, "new"))
        newer = asyncio.ensure_future(backend_record.publish())
        lock = backend_record._PUBLISH_LOCK
        assert lock is not None
        # The newer publish is either done (the lock was let go) or queued on it.
        await async_wait_until(lambda: newer.done() or bool(lock._waiters))
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await finished(older, "the cancelled publish ends")
    assert newer is not None
    assert await finished(newer, "the newer publish ends") is True
    await async_wait_until(lambda: len(landed) == 2)  # both threads have written
    assert record.read_text(encoding="utf-8") == f"1111 old\n2222 new\n- - {UNIT_A}"
    assert landed == ["1111 old", f"1111 old\n2222 new\n- - {UNIT_A}"]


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
    real_detach, real_write = backend_record.detach, backend_record.write

    def _detach(path: Path) -> list[Path]:
        aside = real_detach(path)
        on_disk.append("moved aside: " + aside[0].read_text(encoding="utf-8"))
        return aside

    def _write(path: Path, text: str) -> None:
        real_write(path, text)
        on_disk.append("written")

    monkeypatch.setattr(backend_record, "detach", _detach)
    monkeypatch.setattr(backend_record, "write", _write)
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

    async def _front_starts(*_a: Any) -> None:
        with pytest.raises(OSError):
            await per_chat_copy.spawn_copy(
                key, launch, "node", [], {}, str(tmp_path), 10.0, "g", "a"
            )
        stop.set()

    monkeypatch.setattr(http_listener, "adopt_handed", lambda fd: object())
    monkeypatch.setattr(http_front, "start", _front_starts)
    monkeypatch.setattr(backend_record, "_kill_pinned", AsyncMock(return_value="not_found"))
    daemon = gw.run_gatewayd(  # flake-ok: no backend starts, so no idle bound runs out
        sock, max_backends=1, idle_timeout_secs=60, stop_event=stop
    )
    await finished(daemon, "the daemon serves, its front starts a copy, and it stops")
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
    assert await backend_record.publish() is False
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
    tmp_path: Path, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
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
        outcomes.append(await start())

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
        outcome = await start()
    finally:
        stop.set()
        await finished(daemon, "the daemon stops")
    assert len(ticks) == 2
    assert on_disk == [f"- - {UNIT_A}"]
    assert isinstance(outcome, _ProcessStubbed)  # not a refusal
