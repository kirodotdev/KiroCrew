"""A per-chat copy starts only once its scope unit is on disk.

``backend_record.publish`` says whether it wrote the record, and the copy's start
refuses the copy when it did not: unrecorded, a gatewayd that died would leave the
copy's scope to no reap.
"""

from __future__ import annotations

import asyncio
import errno
import threading
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.mcp_gateway import backend_record, per_chat_copy
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.testing.wait import async_wait_until, finished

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
            "reason": "internal error: per-chat copy not started: "
            "its scope unit was not recorded",
        }
    ]


@pytest.mark.asyncio
async def test_a_cancel_during_the_write_cannot_let_an_older_record_land_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second publish waits for the cancelled one's write thread to end."""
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
    older = asyncio.ensure_future(backend_record.publish())
    newer = None
    try:
        await async_wait_until(entered.is_set)
        older.cancel()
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
