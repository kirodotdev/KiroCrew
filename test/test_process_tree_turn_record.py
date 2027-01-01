"""A prompt turn records its late children while its leader is still alive.

The teardown refresh walks the leader's tree only while the leader reads back
as this run's process. A leader that exits on its own -- a crash, or an exit
after a turn forked a long-lived child -- leaves nothing to walk once teardown
starts, so late children were never recorded and the group they kept alive was
reported ``kill failed`` and never reaped. ``record_live_children_after_turn``
runs the same guarded walk at the END of each prompt turn, where the leader is
still live, so the kill handle a later teardown takes already carries them.

The POSIX case walks a real leader that forks a child and then exits before
teardown: after the turn's record, the recorded child still vouches for the
leaderless group it keeps alive. A second POSIX case lets the real leader exit
and be reaped before teardown: the group id the turn end verified is still on
the kill handle, and the gone-leader path finds the group and signals it. The
helper's own guards (bound, swallow a
timeout or error, propagate a cancel, no-op on a dead leader) and the per-turn
wiring in both providers are pinned with lighter doubles.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import signal
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew import platform_compat
from kiro_crew.acp.client import AcpClient
from kiro_crew.process_identity import (
    ProcessHandle,
    _finish_gone_leader,
    _group_member_vouches,
    process_handle_of,
    record_live_children_after_turn,
)
from kiro_crew.testing.wait import async_wait_until, await_until

posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="process groups are POSIX; Windows uses the tree pin"
)

#: Forks a child that stays the leader's descendant (the leader waits, alive).
_FORK_CHILD = "read go; sleep 60 & echo $!; wait"


def _client_for(process: asyncio.subprocess.Process) -> AcpClient:
    """An ACP client that owns *process* the way ``_spawn`` leaves it, with an empty record."""
    client = AcpClient.__new__(AcpClient)
    client._process = process
    client._pid = process.pid
    client._start_time = platform_compat.get_process_start_id(process.pid)
    client._child_pids = {}
    return client


def _handle_for(client: AcpClient) -> ProcessHandle:
    """The kill handle a teardown would take from a session running *client*."""
    session = SimpleNamespace(provider=SimpleNamespace(_client=client))
    return process_handle_of(session)


def _leader_gone(handle: ProcessHandle) -> ProcessHandle:
    """The same handle with a root whose identity fails to read back as this run's process."""
    return dataclasses.replace(handle, start_id="not-this-run")


@pytest.fixture
def _tracking_file(tmp_path: Path) -> Iterator[Path]:
    """The record persists like the startup snapshot; keep that file in tmp."""
    with patch("kiro_crew.session_pid.config_dir", return_value=tmp_path):
        yield tmp_path


@asynccontextmanager
async def _leader(script: str) -> AsyncIterator[asyncio.subprocess.Process]:
    """A leader in its own session running *script*; its whole group is killed on exit."""
    process = await asyncio.create_subprocess_exec(
        "sh",
        "-c",
        script,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        yield process
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        await await_until(asyncio.ensure_future(process.wait()), what="the leader's reap")


async def _fork_now(process: asyncio.subprocess.Process) -> int:
    """Have the leader fork now; return the new child pid."""
    assert process.stdin is not None and process.stdout is not None
    process.stdin.write(b"go\n")
    await process.stdin.drain()
    line = await await_until(
        asyncio.ensure_future(process.stdout.readline()), what="the leader's fork report"
    )
    return int(line.strip())


@posix_only
class TestATurnRecordsItsLateChildrenBeforeTheLeaderExits:
    @pytest.mark.asyncio
    async def test_a_turn_record_lets_a_late_child_vouch_once_the_leader_is_gone(
        self, _tracking_file: Path
    ) -> None:
        """Acceptance: a turn forks a long-lived child, then the leader exits.

        The per-turn walk records the child while the leader is alive, so the
        kill handle a later teardown takes (with the group id read while the
        group still stands) has a member that vouches for the leaderless group
        -- the leader's own exit is modelled by a root identity that fails to
        read back, the exact check that lets the root vouch.
        """
        async with _leader(_FORK_CHILD) as leader:
            client = _client_for(leader)
            child = await _fork_now(leader)

            # The turn ends here: record the late child while the leader lives.
            await record_live_children_after_turn(client)
            handle = _handle_for(client)

            assert child in handle.child_pids, "the late child is missing from the kill handle"
            assert handle.pgid == leader.pid
            assert (
                _group_member_vouches(_leader_gone(handle)) is True
            ), "a leaderless group the run's own late child keeps alive was refused"
            tracked = (_tracking_file / "kiro_pids.txt").read_text(encoding="utf-8")
            assert f"{child}:{leader.pid}:" in tracked, "the record did not persist the child"

    @pytest.mark.asyncio
    async def test_without_the_turn_record_the_group_cannot_vouch_once_the_leader_is_gone(
        self,
    ) -> None:
        """Pins what the turn record exists for: the startup record alone is empty."""
        async with _leader(_FORK_CHILD) as leader:
            client = _client_for(leader)
            await _fork_now(leader)

            handle = _handle_for(client)
            assert handle.child_pids == {}
            assert _group_member_vouches(_leader_gone(handle)) is False


#: Forks a child, then exits on a second line: the child stays in the group.
_FORK_CHILD_THEN_EXIT = "read go; sleep 60 </dev/null >/dev/null 2>&1 & echo $!; read done; exit 0"


def _standing(pid: int) -> bool:
    """Whether *pid* is still running (alive and not a zombie)."""
    return platform_compat.pid_exists(pid) and platform_compat.pid_is_zombie(pid) is not True


async def _until_gone(pid: int) -> None:
    """Wait for *pid* to stop running; a hang fails the test by name."""
    await async_wait_until(
        lambda: not _standing(pid),
        off_loop=True,
        describe=lambda: f"pid {pid} still running after the group signal",
    )


@posix_only
class TestTheVerifiedGroupOutlivesALeaderReapedBeforeTeardown:
    """A real leader exits and is reaped; teardown still finds and signals its group."""

    @pytest.mark.asyncio
    async def test_a_reaped_leaders_group_is_found_and_signalled(
        self, _tracking_file: Path
    ) -> None:
        async with _leader(_FORK_CHILD_THEN_EXIT) as leader:
            client = _client_for(leader)
            child = await _fork_now(leader)
            await record_live_children_after_turn(client)

            assert leader.stdin is not None
            leader.stdin.write(b"done\n")
            await leader.stdin.drain()
            await await_until(asyncio.ensure_future(leader.wait()), what="the leader's exit")
            assert _standing(child), "the late child should outlive its leader"

            handle = _handle_for(client)
            assert handle.pgid == leader.pid, "the verified group id was lost with the leader"
            assert await _finish_gone_leader(handle, who="test", key="run") is None
            await _until_gone(child)

    @pytest.mark.asyncio
    async def test_without_the_turn_record_the_reaped_leaders_group_is_not_signalled(
        self,
    ) -> None:
        """Pins what the retained id is for: the teardown read alone finds no group."""
        async with _leader(_FORK_CHILD_THEN_EXIT) as leader:
            client = _client_for(leader)
            child = await _fork_now(leader)

            assert leader.stdin is not None
            leader.stdin.write(b"done\n")
            await leader.stdin.drain()
            await await_until(asyncio.ensure_future(leader.wait()), what="the leader's exit")

            handle = _handle_for(client)
            assert handle.pgid is None
            failure = await _finish_gone_leader(handle, who="test", key="run")
            assert failure is not None and "not signalled" in failure
            assert _standing(child), "an unverified group must never be signalled"

    def test_a_group_retained_for_another_incarnation_is_not_used(self) -> None:
        client = SimpleNamespace(
            _pid=4242,
            _start_time="new-start",
            _child_pids={},
            _kc_verified_group=(4242, "old-start", 4242),
        )
        with patch("kiro_crew.process_identity.isolated_group_of", return_value=None):
            assert _handle_for(client).pgid is None  # type: ignore[arg-type]
            client._kc_verified_group = (4243, "new-start", 4243)
            assert _handle_for(client).pgid is None  # type: ignore[arg-type]
            client._kc_verified_group = (4242, "new-start", 4242)
            assert _handle_for(client).pgid == 4242  # type: ignore[arg-type]

    def test_a_live_read_wins_over_the_retained_id(self) -> None:
        client = SimpleNamespace(
            _pid=4242,
            _start_time="s",
            _child_pids={},
            _kc_verified_group=(4242, "s", 9999),
        )
        with patch("kiro_crew.process_identity.isolated_group_of", return_value=4242):
            assert _handle_for(client).pgid == 4242  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_a_failed_read_keeps_the_earlier_retained_id(self) -> None:
        client = SimpleNamespace(_pid=4242, _start_time="s", _kc_verified_group=(4242, "s", 4242))
        with patch("kiro_crew.process_identity.isolated_group_of", return_value=None):
            await record_live_children_after_turn(client)
        assert client._kc_verified_group == (4242, "s", 4242)

    @pytest.mark.asyncio
    async def test_a_leader_is_read_once_for_all_that_share_it(self) -> None:
        runtime = SimpleNamespace()
        chats = [SimpleNamespace(_pid=4242, _start_time="s", _runtime=runtime) for _ in range(2)]
        with patch("kiro_crew.process_identity.isolated_group_of", return_value=4242) as read:
            for chat in (*chats, *chats):
                await record_live_children_after_turn(chat)
            assert read.call_count == 1
            assert {chat._kc_verified_group for chat in chats} == {(4242, "s", 4242)}
            chats[0]._start_time = "later"  # another process behind the same runtime
            await record_live_children_after_turn(chats[0])
            assert read.call_count == 2
        assert chats[0]._kc_verified_group == (4242, "later", 4242)

    @pytest.mark.asyncio
    async def test_a_source_without_a_usable_identity_retains_nothing(self) -> None:
        for source in (
            SimpleNamespace(),
            SimpleNamespace(_pid=None, _start_time="s"),
            SimpleNamespace(_pid=1, _start_time="s"),
            SimpleNamespace(_pid=4242, _start_time=None),
        ):
            await record_live_children_after_turn(source)
            assert not hasattr(source, "_kc_verified_group")


class TestTheHelperIsGuardedAndBestEffort:
    @pytest.mark.asyncio
    async def test_a_record_that_hangs_is_abandoned_within_the_timeout(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        cancelled = asyncio.Event()

        class _Hangs:
            async def refresh_process_tree(self) -> None:
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise

        with patch("kiro_crew.process_identity.TREE_REFRESH_TIMEOUT", 0.05):
            await record_live_children_after_turn(_Hangs())
        assert cancelled.is_set(), "the bound returned without ending the hung record"
        assert "timed out" in caplog.text

    @pytest.mark.asyncio
    async def test_a_record_that_raises_does_not_fail_the_turn(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        class _Raises:
            async def refresh_process_tree(self) -> None:
                raise OSError("proc unreadable")

        await record_live_children_after_turn(_Raises())
        assert "failed" in caplog.text

    @pytest.mark.asyncio
    async def test_a_source_without_an_async_refresh_is_a_quiet_no_op(self) -> None:
        await record_live_children_after_turn(SimpleNamespace())
        await record_live_children_after_turn(SimpleNamespace(refresh_process_tree=None))
        await record_live_children_after_turn(SimpleNamespace(refresh_process_tree=lambda: None))

    @pytest.mark.asyncio
    async def test_a_cancellation_propagates_so_the_teardown_path_is_unchanged(self) -> None:
        class _Cancels:
            async def refresh_process_tree(self) -> None:
                raise asyncio.CancelledError

        # Propagated, not swallowed: the teardown caller releases its lease and
        # records the undecided kill in its own except-CancelledError handler,
        # and the turn-end caller runs this last in its finally after releasing,
        # so there is nothing left for a swallow to protect.
        with pytest.raises(asyncio.CancelledError):
            await record_live_children_after_turn(_Cancels())


class TestBothProvidersRecordAtTurnEnd:
    """Each provider's prompt turn runs the recorder for its own leader."""

    @pytest.mark.asyncio
    async def test_the_shared_provider_ends_the_turn_before_it_records(self) -> None:
        from kiro_crew.acp.session_provider import AcpSessionProvider

        order: list[str] = []

        async def _record(source: Any) -> None:
            order.append("record")

        async def _stream(*_a: Any, **_k: Any) -> AsyncIterator[Any]:
            if False:  # pragma: no cover - empty turn
                yield None

        provider = AcpSessionProvider.__new__(AcpSessionProvider)
        provider.essential_delivery = SimpleNamespace(stream=_stream)  # type: ignore[attr-defined]
        provider._handle = SimpleNamespace(prompt=lambda *a, **k: None)  # type: ignore[attr-defined]
        provider._claim_shared_turn = lambda: None  # type: ignore[method-assign]
        provider.reclaim = lambda: None  # type: ignore[method-assign]

        async def _end(_claim: Any) -> None:
            order.append("end")

        provider._end_shared_turn = _end  # type: ignore[method-assign]

        with patch(
            "kiro_crew.acp.session_provider.record_live_children_after_turn",
            side_effect=_record,
        ):
            async for _e in provider.stream("hi"):
                pass

        assert order == ["end", "record"], (
            "the shared turn must release its tenancy before it records, so the "
            "release is never delayed or skipped by the bounded walk"
        )

    @pytest.mark.asyncio
    async def test_the_dedicated_provider_records_its_client_at_turn_end(self) -> None:
        from kiro_crew.providers.acp import AcpProvider

        calls: list[Any] = []

        async def _record(source: Any) -> None:
            calls.append(source)

        async def _stream(*_a: Any, **_k: Any) -> AsyncIterator[Any]:
            if False:  # pragma: no cover - empty turn
                yield None

        client = SimpleNamespace(stream_events=lambda *a, **k: None)
        provider = AcpProvider.__new__(AcpProvider)
        provider._client = client  # type: ignore[attr-defined]
        provider.essential_delivery = SimpleNamespace(stream=_stream)  # type: ignore[attr-defined]

        async def _ready() -> None:
            return None

        provider._ready_confirmed_session = _ready  # type: ignore[method-assign]

        with patch(
            "kiro_crew.providers.acp_turns.record_live_children_after_turn",
            side_effect=_record,
        ):
            async for _e in provider.stream("hi"):
                pass

        assert calls == [client], "the dedicated turn did not record its own client"


class TestAGroupThatMayNotBeSignalledGetsAMomentToEnd:
    """The children of a leader that exited can be exiting too: they are not processes left running."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("pgid", [4242, None], ids=["verified-group", "unverified-group"])
    async def test_a_group_that_ends_by_itself_is_a_finished_teardown(
        self, pgid: int | None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        handle = ProcessHandle(pid=4242, start_id="gone", pgid=pgid, child_pids={})
        with (
            patch("kiro_crew.platform_compat.get_process_start_id", return_value=None),
            patch(
                "kiro_crew.platform_compat.pgroup_exists", side_effect=[True, True, False]
            ) as probe,
            patch("kiro_crew.platform_compat.kill_process_group") as group_kill,
        ):
            assert await _finish_gone_leader(handle, who="test", key="run") is None

        assert probe.call_count == 3
        group_kill.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_group_that_stays_is_reported_and_not_signalled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr("kiro_crew.process_identity._GROUP_SETTLE_SECS", 0)
        handle = ProcessHandle(pid=4242, start_id="gone", pgid=4242, child_pids={})
        with (
            patch("kiro_crew.platform_compat.get_process_start_id", return_value=None),
            patch("kiro_crew.platform_compat.pgroup_exists", return_value=True),
            patch("kiro_crew.platform_compat.kill_process_group") as group_kill,
        ):
            failure = await _finish_gone_leader(handle, who="test", key="run")

        assert failure is not None and "still has members" in failure
        group_kill.assert_not_called()
