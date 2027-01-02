"""A per-chat copy's scope never outlives the gatewayd that started it.

The copy's line in ``<socket>.backends`` names its scope unit; the reap that already
ends a dead generation's backends (the next gatewayd at boot, the manager after a
SIGKILL) stops it, whatever became of the copy's pid.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.mcp_gateway import backend_record, per_chat_copy
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.testing.wait import async_wait_until, finished

#: Per-chat copies and their scope units exist only with the runtime fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

UNIT_A = "kirocrew-pc-0123456789abcdef.scope"
UNIT_B = "kirocrew-pc-fedcba9876543210.scope"


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    per_chat_copy._LIVE_SCOPES.clear()
    backend_record.set_target(None, None)
    yield
    per_chat_copy._LIVE_SCOPES.clear()
    backend_record.set_target(None, None)


@pytest.fixture
def stopped(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    async def _stop(unit: str) -> bool:
        seen.append(unit)
        return True

    monkeypatch.setattr(per_chat_copy, "stop_scope", _stop)
    return seen


def test_a_copy_s_line_names_its_unit_and_other_lines_are_unchanged() -> None:
    record = backend_record.render(
        [(111, "s1"), (222, "s2"), (333, None)], [(222, "s2", UNIT_A), (444, "s4", UNIT_B)]
    )
    # A copy the pool does not list (444) is recorded by its unit alone.
    assert record.splitlines() == ["111 s1", f"222 s2 {UNIT_A}", "333", f"- - {UNIT_B}"]
    assert backend_record.parse(record) == [(111, "s1"), (222, "s2"), (333, None)]
    assert backend_record.parse_units(record) == [UNIT_A, UNIT_B]
    # No copy (an unscoped launch, Mac, Windows): the record is what it was.
    assert backend_record.render([(111, "s1")]) == "111 s1"


@pytest.mark.asyncio
async def test_a_dead_gatewayd_s_copy_scopes_are_stopped_even_when_their_pids_are_gone(
    tmp_path: Path, stopped: list[str]
) -> None:
    record = tmp_path / "gw.sock.backends"
    # Pids no process has (the copies ended with gatewayd); a scope still holds
    # their browsers.
    record.write_text(f"999999999 s1 {UNIT_A}\n999999998 s2 {UNIT_B}\n", encoding="utf-8")
    await backend_record.reap(record, reason="test")
    assert stopped == [UNIT_A, UNIT_B]
    assert not record.exists()


@pytest.mark.asyncio
async def test_a_kept_scope_survives_a_clock_that_did_not_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows' clock steps every 16 ms: the kept record must not take the detached one's name."""
    monkeypatch.setattr(backend_record, "time", SimpleNamespace(time_ns=lambda: 7))
    record = backend_record.record_path(tmp_path / "gw.sock")
    record.write_text(f"999999999 s1 {UNIT_A}\n", encoding="utf-8")

    async def _stop(_unit: str) -> bool:
        return False

    monkeypatch.setattr(per_chat_copy, "stop_scope", _stop)
    await backend_record.reap_all(backend_record.detach(record), reason="test")
    (kept,) = backend_record.detach(record)
    assert UNIT_A in kept.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_a_scope_that_did_not_stop_is_tried_again_at_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = backend_record.record_path(tmp_path / "gw.sock")
    record.write_text(f"999999999 s1 {UNIT_A}\n999999998 s2 {UNIT_B}\n", encoding="utf-8")
    tried: list[str] = []
    up = {UNIT_A}

    async def _stop(unit: str) -> bool:
        tried.append(unit)
        return unit in up

    monkeypatch.setattr(per_chat_copy, "stop_scope", _stop)
    await backend_record.reap_all(backend_record.detach(record), reason="test")
    (kept,) = backend_record.detach(record)
    assert backend_record.parse_units(kept.read_text(encoding="utf-8")) == [UNIT_B]
    # No pid goes with it: the next reap signals no process for it.
    assert backend_record.parse(kept.read_text(encoding="utf-8")) == []
    up.add(UNIT_B)
    await backend_record.reap_all([kept], reason="test")
    assert tried == [UNIT_A, UNIT_B, UNIT_B] and backend_record.detach(record) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fabric", [True, False], ids=["on", "off"])
async def test_a_record_that_cannot_be_rewritten_is_not_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fabric: bool
) -> None:
    from kiro_crew import session_scope_reap

    async def _stop(unit: str) -> bool:
        return False

    monkeypatch.setattr(per_chat_copy, "stop_scope", _stop)
    monkeypatch.setattr(session_scope_reap, "_systemctl_stop", lambda unit: False)
    monkeypatch.setattr(backend_record, "_scope_absent", lambda unit: False)
    monkeypatch.setattr(backend_record, "runtime_fabric_on", lambda: fabric)
    record = tmp_path / "gw.sock.backends.reaping.1.1"
    record.write_text(f"999999999 s1 {UNIT_A}\n", encoding="utf-8")
    with monkeypatch.context() as full:
        full.setattr(backend_record, "_keep_units", lambda path, units: False)
        await backend_record.reap(record, reason="test")
    assert record.exists()
    await backend_record.reap(record, reason="test")
    (kept,) = tmp_path.iterdir()
    assert kept != record
    assert backend_record.parse_units(kept.read_text(encoding="utf-8")) == [UNIT_A]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer,kept", [("not-found", 0), ("loaded", 1), ("", 1), (OSError("no bus"), 1)]
)
async def test_off_only_a_scope_systemd_says_it_does_not_know_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: Any, kept: int
) -> None:
    from kiro_crew import session_scope_reap

    monkeypatch.setattr(session_scope_reap, "_systemctl_stop", lambda unit: False)
    compat = backend_record.platform_compat
    monkeypatch.setattr(compat, "trusted_system_bin_quiet", lambda name: "/usr/bin/systemctl")

    def show(argv: list[str], **_kw: Any) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return MagicMock(returncode=0 if answer else 1, stdout=answer + "\n")

    monkeypatch.setattr(backend_record.subprocess, "run", show)
    monkeypatch.setattr(backend_record, "runtime_fabric_on", lambda: False)
    record = tmp_path / "gw.sock.backends.reaping.1.1"
    record.write_text(f"999999999 s1 {UNIT_A}\n", encoding="utf-8")
    await backend_record.reap(record, reason="test")
    assert len(list(tmp_path.iterdir())) == kept


@pytest.mark.asyncio
async def test_a_reap_stops_no_unit_it_did_not_name(tmp_path: Path, stopped: list[str]) -> None:
    record = tmp_path / "gw.sock.backends"
    record.write_text(
        "999999999 s kirocrew-rt-0123456789abcdef.scope\n"
        "999999998 s kirocrew-pc-x.scope\n"
        "999999997 s run-r1.scope\n"
        "999999996 s\n",
        encoding="utf-8",
    )
    await backend_record.reap(record, reason="test")
    assert stopped == []


@pytest.mark.asyncio
async def test_a_reap_hands_systemctl_no_unit_that_starts_with_a_dash(
    tmp_path: Path, stopped: list[str]
) -> None:
    """A rewritten row cannot turn the unit argument into a ``systemctl`` option."""
    record = tmp_path / "gw.sock.backends"
    record.write_text(
        "999999999 s --all\n"
        "999999998 s -kirocrew-pc-0123456789abcdef.scope\n"
        "999999997 s --user=kirocrew-pc-0123456789abcdef.scope\n"
        f"999999996 s {UNIT_A}\n",
        encoding="utf-8",
    )
    await backend_record.reap(record, reason="test")
    assert stopped == [UNIT_A]
    assert not any(unit.startswith("-") for unit in stopped)


@pytest.mark.asyncio
async def test_two_sockets_records_never_mix(tmp_path: Path, stopped: list[str]) -> None:
    """Two homes, two sockets: each gatewayd's reap reads only its own socket's record."""
    mine = backend_record.record_path(tmp_path / "home-a" / "gw.sock")
    theirs = backend_record.record_path(tmp_path / "home-b" / "gw.sock")
    mine.parent.mkdir()
    theirs.parent.mkdir()
    mine.write_text(f"999999999 s {UNIT_A}\n", encoding="utf-8")
    theirs.write_text(f"999999998 s {UNIT_B}\n", encoding="utf-8")
    await backend_record.reap_all(backend_record.detach(mine), reason="test")
    assert stopped == [UNIT_A] and theirs.exists()
    assert backend_record.parse_units(theirs.read_text(encoding="utf-8")) == [UNIT_B]


@pytest.mark.asyncio
async def test_a_copy_s_unit_is_on_disk_as_soon_as_it_starts_and_gone_when_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stopped: list[str]
) -> None:
    """A gatewayd killed within a minute of a copy's start still leaves its unit."""
    ended = asyncio.Event()

    class _Proc:
        pid = 4242
        returncode = None
        stdin = MagicMock()
        stdout = MagicMock()
        stderr = None

        async def wait(self) -> int:
            await ended.wait()
            return 0

    at_spawn: list[str] = []

    async def _spawn(*argv: str, **kwargs: Any) -> _Proc:
        at_spawn.append(record.read_text(encoding="utf-8"))
        return _Proc()

    from kiro_crew import platform_compat, sandbox

    monkeypatch.setattr(sandbox, "create_subprocess_limited", _spawn)
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: "s4242")
    monkeypatch.setattr(
        per_chat_copy,
        "wrap_argv_for_copy",
        lambda launch, cmd, args, **kw: (
            ["systemd-run", "--scope", "--unit", UNIT_A, "--", cmd, *args],
            None,
        ),
    )
    pool = MagicMock()
    pool.live_backend_identities = MagicMock(return_value=[])
    pool.live_set_changed = asyncio.Event()
    record = tmp_path / "gw.sock.backends"
    backend_record.set_target(record, pool)
    writer = asyncio.ensure_future(backend_record.write_loop(pool, record, 3600.0))
    await async_wait_until(lambda: backend_record._WRITER.get("task") is writer)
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
    await per_chat_copy.spawn_copy(key, launch, "node", ["s.js"], {}, str(tmp_path), 10.0, "g", "a")
    # Written before systemd-run ran: the reap reads the unit, no pid yet.
    assert at_spawn == [f"- - {UNIT_A}"]
    assert backend_record.parse(at_spawn[0]) == []
    assert backend_record.parse_units(at_spawn[0]) == [UNIT_A]
    pool.live_backend_identities = MagicMock(return_value=[(4242, "s4242")])
    await backend_record.publish()
    assert record.read_text(encoding="utf-8") == f"4242 s4242 {UNIT_A}"
    ended.set()
    for task in list(per_chat_copy._WRAP_REAPS):
        await task
    assert stopped == [UNIT_A]
    pool.live_backend_identities = MagicMock(return_value=[])
    await backend_record.publish()
    assert record.read_text(encoding="utf-8") == ""
    writer.cancel()
    await finished(writer, "the writer ends")


def test_every_unit_gets_its_own_line_whatever_its_pid_or_start_id() -> None:
    """Never keyed by pid."""
    mid_start = backend_record.render([], [(0, None, UNIT_A), (0, None, UNIT_B)])
    assert backend_record.parse_units(mid_start) == [UNIT_A, UNIT_B]
    other_id = backend_record.render([(4242, "pool-id")], [(4242, "copy-id", UNIT_A)])
    assert backend_record.parse_units(other_id) == [UNIT_A]
    assert backend_record.parse(other_id) == [(4242, "pool-id")]
    unknown = backend_record.render([(4242, None)], [(4242, "copy-id", UNIT_A)])
    assert backend_record.parse_units(unknown) == [UNIT_A]
    # A pid the pool lists with another start id keeps both lines apart.
    assert backend_record.render([(500, "B")], [(500, "A", UNIT_A)]).splitlines() == [
        "500 B",
        f"- - {UNIT_A}",
    ]


@pytest.mark.asyncio
async def test_a_stop_that_fails_keeps_its_unit_for_the_next_reap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    async def _fails(unit: str) -> bool:
        return False

    monkeypatch.setattr(per_chat_copy, "stop_scope", _fails)
    backend = MagicMock()
    backend.process.wait = AsyncMock(return_value=0)
    per_chat_copy._LIVE_SCOPES[UNIT_A] = (4242, "s")
    per_chat_copy.discard_wrap_on_exit(backend, None, UNIT_A)
    for task in list(per_chat_copy._WRAP_REAPS):
        await task
    assert UNIT_A in per_chat_copy._LIVE_SCOPES
    assert backend_record.parse_units(backend_record.render([], per_chat_copy.live_scopes())) == [
        UNIT_A
    ]


@pytest.mark.asyncio
async def test_a_start_cancelled_at_its_record_write_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No pending unit and no wrap file after a cancel there."""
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
    entered = asyncio.Event()

    async def _publish() -> None:
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(backend_record, "publish", _publish)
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
    start = asyncio.ensure_future(
        per_chat_copy.spawn_copy(key, launch, "node", ["s.js"], {}, str(tmp_path), 10.0, "g", "a")
    )
    await finished(entered.wait(), "the start is writing its record")
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    assert UNIT_A not in per_chat_copy._LIVE_SCOPES
    assert not wrap_file.exists()


@pytest.mark.asyncio
async def test_the_record_writer_writes_the_unit_a_copy_start_asks_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through ``sweepers._backend_record_writer``, the daemon's one record writer."""
    from kiro_crew.mcp_gateway.daemon import sweepers

    record = tmp_path / "gw.sock.backends"
    pool = MagicMock()
    pool.live_backend_identities = MagicMock(return_value=[])
    pool.live_set_changed = asyncio.Event()
    backend_record.set_target(record, pool)
    writer = asyncio.ensure_future(sweepers._backend_record_writer(pool, record, 3600.0))
    try:
        await async_wait_until(lambda: backend_record._WRITER.get("task") is not None)
        per_chat_copy._LIVE_SCOPES[UNIT_A] = (0, None)
        assert await backend_record.publish() is True
        assert backend_record.parse_units(record.read_text(encoding="utf-8")) == [UNIT_A]
    finally:
        writer.cancel()
        await finished(writer, "the writer ends")


@pytest.mark.asyncio
async def test_publish_writes_through_the_one_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.mcp_gateway.daemon import sweepers

    written: list[str] = []
    monkeypatch.setattr(sweepers, "atomic_write", lambda path, record: written.append(record))
    record = tmp_path / "gw.sock.backends"
    pool = MagicMock()
    pool.live_backend_identities = MagicMock(return_value=[(1234, "s")])
    pool.live_set_changed = asyncio.Event()
    backend_record.set_target(record, pool)
    writer = asyncio.ensure_future(sweepers._backend_record_writer(pool, record, 3600.0))
    try:
        await async_wait_until(lambda: backend_record._WRITER.get("task") is not None)
        assert await backend_record.publish() is True
    finally:
        writer.cancel()
        await finished(writer, "the writer ends")
    assert written == ["1234 s"]
