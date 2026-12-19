"""Chat runtime sharing: two sessions on one process, and the cap that bounds it.

Moved whole from ``test_chat_runtime_sharing.py`` (the 2,000-line cap); the
helpers it uses stay there.
"""

from __future__ import annotations

import asyncio

import pytest
from sharing_isolated import _people_isolated  # noqa: F401
from test_chat_runtime_sharing import FakeRuntime, a_key, spawner

import kiro_crew.runtime_ownership as ro
from kiro_crew.runtime_ownership import authorize_runtime_kill
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership

#: The head's sharing rules are the runtime fabric's.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


# ── Two sessions on one process ──


class TestTwoSessionsShareOneProcess:
    """The behaviour the cap exists for, and the one it must not break.

    A cap of 2 is enough to prove both directions, and small enough that the
    third session's spawn is part of the assertion rather than a detail: what
    goes wrong with a cap is either that nobody joins, or that the joiner's
    arrival lets one session's close kill the other's process.
    """

    def test_a_second_eligible_session_lands_on_the_first_process(self):
        reg = FabricRuntimeOwnership()
        rt = FakeRuntime(pid=9001)
        spawn = spawner(rt)

        first = asyncio.run(reg.acquire(a_key(), "dashboard:chat-1-1", spawn, cap=2))
        second = asyncio.run(reg.acquire(a_key(), "dashboard:chat-2-1", spawn, cap=2))

        assert first.joined is False, "the first session founds the process"
        assert second.joined is True, "the second session must JOIN, not spawn"
        assert second.runtime is rt
        assert second.leases_on_runtime == 2
        assert len(spawn.calls) == 1, "one process served both sessions"

    def test_closing_one_session_leaves_the_other_running(self):
        reg = FabricRuntimeOwnership()
        rt = FakeRuntime(pid=9002)
        spawn = spawner(rt)
        first = asyncio.run(reg.acquire(a_key(), "dashboard:chat-1-1", spawn, cap=2))
        second = asyncio.run(reg.acquire(a_key(), "dashboard:chat-2-1", spawn, cap=2))

        # The first session closes: its release must hand back NOTHING, because
        # handing the runtime back is what tells the caller to kill it.
        assert asyncio.run(reg.release(first.lease)) is None
        assert reg.leases_on_runtime(rt) == 1
        assert rt.is_alive(), "the surviving session's process must still be up"

        # And the last one out does get it back, so the process is not leaked.
        assert asyncio.run(reg.release(second.lease)) is rt
        assert reg.leases_on_runtime(rt) == 0

    def test_the_cap_is_a_ceiling_the_third_session_spawns_past(self):
        reg = FabricRuntimeOwnership()
        first_rt, second_rt = FakeRuntime(pid=9003), FakeRuntime(pid=9004)
        spawn = spawner(first_rt, second_rt)

        a = asyncio.run(reg.acquire(a_key(), "dashboard:chat-1-1", spawn, cap=2))
        b = asyncio.run(reg.acquire(a_key(), "dashboard:chat-2-1", spawn, cap=2))
        c = asyncio.run(reg.acquire(a_key(), "dashboard:chat-3-1", spawn, cap=2))

        assert (a.runtime, b.runtime) == (first_rt, first_rt)
        assert c.runtime is second_rt, "a full process must not take a third session"
        assert c.joined is False
        assert len(spawn.calls) == 2

    def test_a_session_with_a_different_key_does_not_join(self):
        reg = FabricRuntimeOwnership()
        mine, theirs = FakeRuntime(pid=9005), FakeRuntime(pid=9006)
        spawn = spawner(mine, theirs)

        asyncio.run(reg.acquire(a_key(), "dashboard:chat-1-1", spawn, cap=25))
        other = asyncio.run(
            reg.acquire(a_key(agent="kirocrew-lite"), "dashboard:chat-2-1", spawn, cap=25)
        )

        assert other.runtime is theirs, "an incompatible key must not share a process"
        assert len(spawn.calls) == 2

    def test_the_kill_gate_refuses_a_co_tenants_process(self):
        """The guard that makes the close above safe, read at the gate itself.

        A caller that signals without releasing is refusing its own teardown, and
        that is deliberate: with two sessions on one process, a kill that skipped
        the release would end the other session mid-turn.
        """
        reg = FabricRuntimeOwnership()
        rt = FakeRuntime(pid=9007)
        spawn = spawner(rt)
        first = asyncio.run(reg.acquire(a_key(), "dashboard:chat-1-1", spawn, cap=2))
        asyncio.run(reg.acquire(a_key(), "dashboard:chat-2-1", spawn, cap=2))

        # The real gate reads the module singleton, so the entries have to be
        # there rather than in a private registry.
        ro._reset_for_tests()
        try:
            live = ro.table()
            held_a = asyncio.run(live.acquire(a_key(), "dashboard:chat-1-1", spawner(rt), cap=2))
            asyncio.run(live.acquire(a_key(), "dashboard:chat-2-1", spawner(rt), cap=2))

            assert (
                authorize_runtime_kill(rt, reason="close", caller="test") is False
            ), "a process two sessions hold must not be killable"

            asyncio.run(live.release(held_a.lease))
            assert (
                authorize_runtime_kill(rt, reason="close", caller="test") is False
            ), "one release of two is still a co-tenant's live process"
        finally:
            ro._reset_for_tests()
        assert first.lease  # the private registry above is untouched by the reset

    def test_the_last_release_makes_the_process_killable(self):
        ro._reset_for_tests()
        try:
            rt = FakeRuntime(pid=9008)
            live = ro.table()
            a = asyncio.run(live.acquire(a_key(), "dashboard:chat-1-1", spawner(rt), cap=2))
            b = asyncio.run(live.acquire(a_key(), "dashboard:chat-2-1", spawner(rt), cap=2))

            asyncio.run(live.release(a.lease))
            assert asyncio.run(live.release(b.lease)) is rt
            assert authorize_runtime_kill(rt, reason="close", caller="test") is True
        finally:
            ro._reset_for_tests()

    def test_at_cap_one_nobody_ever_joins(self):
        """G1 stated as a test: the default cap is the unshared behaviour.

        Same keys, same sessions, same table -- only the cap differs, and at 1
        every acquisition founds its own process and every release is a last
        release.
        """
        reg = FabricRuntimeOwnership()
        runtimes = [FakeRuntime(pid=9100 + i) for i in range(3)]
        spawn = spawner(*runtimes)

        acquisitions = [
            asyncio.run(reg.acquire(a_key(), f"dashboard:chat-{i}-1", spawn, cap=1))
            for i in range(3)
        ]

        assert [a.joined for a in acquisitions] == [False, False, False]
        assert [a.leases_on_runtime for a in acquisitions] == [1, 1, 1]
        assert len(spawn.calls) == 3, "one process per session, as before the cap existed"
        for acq, rt in zip(acquisitions, runtimes):
            assert asyncio.run(reg.release(acq.lease)) is rt
