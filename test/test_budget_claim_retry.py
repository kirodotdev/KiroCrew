"""A retry inside a session claim keeps a budget count (``claims._budget_claim``).

A reset that pops a session whose permit a turn still holds ends that turn's
agent-budget claim (``retire_turn_permit`` -> ``claims.end_turn_claim``). The same
task then re-enters ``get_or_create`` for the successor inside its outer claim. A
turn is never uncounted and never counted twice: the retry takes a claim of its
own, decided for THIS claim, not by whether another turn holds the key.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew import claims_fabric
from kiro_crew.agent_budget import AGENT_BUDGET
from kiro_crew.session_parts import claims
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import await_until

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

KEY = "dashboard:chat-retry-1"
BUDGET_KEY = claims.canonical_key(KEY)


def _claims() -> int:
    held = AGENT_BUDGET._held.get(BUDGET_KEY)
    return 0 if held is None else held.claims


async def _end_own_claim() -> None:
    """What ``retire_turn_permit`` does for the turn holding the permit."""
    claims_fabric.end_turn_claim(asyncio.current_task(), KEY)


class _Other:
    """A second turn on the same chat, holding its own claim until told to end."""

    def __init__(self) -> None:
        self.inside = asyncio.Event()
        self.leave = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    async def _run(self) -> None:
        async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
            self.inside.set()
            await self.leave.wait()
        AGENT_BUDGET.release(BUDGET_KEY)  # its turn ends

    async def __aenter__(self) -> "_Other":
        self.task = asyncio.ensure_future(self._run())
        await await_until(asyncio.ensure_future(self.inside.wait()), what="the other claim")
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.leave.set()
        assert self.task is not None
        await await_until(self.task, what="the other claim's end")


@pytest.fixture(autouse=True)
def _clean_budget():
    yield
    while AGENT_BUDGET.holds(BUDGET_KEY):
        AGENT_BUDGET.release(BUDGET_KEY)


@pytest.mark.asyncio
async def test_a_retry_after_the_claim_was_released_takes_a_claim_again():
    async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
        await _end_own_claim()
        async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
            assert AGENT_BUDGET.holds(BUDGET_KEY)
    AGENT_BUDGET.release(BUDGET_KEY)
    assert not AGENT_BUDGET.holds(BUDGET_KEY)


@pytest.mark.asyncio
async def test_a_retry_while_the_claim_is_held_counts_nothing():
    async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
        async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
            pass
        assert _claims() == 1
    AGENT_BUDGET.release(BUDGET_KEY)
    assert not AGENT_BUDGET.holds(BUDGET_KEY)


@pytest.mark.asyncio
async def test_a_retry_beside_another_turn_on_the_chat_holds_its_own_count():
    async with _Other():
        async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
            assert _claims() == 2
            await _end_own_claim()
            assert _claims() == 1
            async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
                assert _claims() == 2  # two live turns, two counts
        AGENT_BUDGET.release(BUDGET_KEY)  # this turn ends
        assert _claims() == 1  # the other turn is still counted
    assert _claims() == 0


@pytest.mark.asyncio
async def test_a_failing_retry_ends_no_other_turns_claim():
    async with _Other():
        with pytest.raises(RuntimeError):
            async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
                await _end_own_claim()
                async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
                    raise RuntimeError("the successor's start failed")
        assert _claims() == 1  # the other turn's claim stands
    assert _claims() == 0


@pytest.mark.asyncio
async def test_a_failed_claim_leaves_a_lifetime_holders_give_back_to_its_release():
    """An idle holder gave its claim back and owes one release. A report's claim on the
    key that fails meanwhile ends its own count, so nothing stays held."""
    AGENT_BUDGET.take_now(BUDGET_KEY)
    AGENT_BUDGET.give_back(BUDGET_KEY)
    with pytest.raises(RuntimeError):
        async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
            raise RuntimeError("the permit never came free")
    assert _claims() == 0
    AGENT_BUDGET.take_now(BUDGET_KEY)  # the holder's next task, given back again
    AGENT_BUDGET.give_back(BUDGET_KEY)
    AGENT_BUDGET.release(BUDGET_KEY)  # its one release, at the end of its life
    assert _claims() == 0 and BUDGET_KEY not in AGENT_BUDGET._given_back


# -- a reset through the real retire_turn_permit: a count belongs to the task that took it


def _retire(holder: "asyncio.Task[object] | None") -> None:
    """A teardown verb popping KEY's session whose locked permit *holder* holds."""
    import functools
    from types import SimpleNamespace

    from kiro_crew.session_lifecycle_parts import turn_stop

    svc = SimpleNamespace(state=SimpleNamespace(orphaned_holders={}))
    svc._orphan_turn_holder = functools.partial(turn_stop._orphan_turn_holder, svc)
    svc._wake_turn_waiters = turn_stop._wake_turn_waiters
    semaphore = asyncio.Semaphore(1)
    semaphore._value = 0  # held: the turn permit of the popped session
    turn_stop.retire_turn_permit(svc, KEY, SimpleNamespace(turn_owner=holder, semaphore=semaphore))


@pytest.mark.asyncio
async def test_a_claimless_holders_reset_leaves_the_parked_claimant_its_count():
    """A compaction or recycle task holds the permit with no count of its own."""
    recycle = asyncio.ensure_future(asyncio.Event().wait())
    try:
        async with claims_fabric._budget_claim(
            KEY, StartPriority.FOREGROUND
        ):  # the parked claimant
            _retire(recycle)
            assert _claims() == 1  # the holder took none, so none ends
            async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):  # its retry
                assert _claims() == 1
        AGENT_BUDGET.release(BUDGET_KEY)
    finally:
        recycle.cancel()
    assert _claims() == 0


@pytest.mark.asyncio
async def test_a_reset_of_another_turns_permit_ends_that_turns_count_only():
    async def other_turn() -> None:
        async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
            pass  # its get_or_create returned; its count stands until its release

    other = asyncio.ensure_future(other_turn())
    await await_until(other, what="the other turn's claim")
    async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):  # the parked claimant
        assert _claims() == 2
        _retire(other)
        assert _claims() == 1
        async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):  # its retry
            assert _claims() == 1  # its own count, still standing
    AGENT_BUDGET.release(BUDGET_KEY)
    assert _claims() == 0


@pytest.mark.asyncio
async def test_a_reset_of_a_try_acquire_holders_permit_ends_its_count():
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    async def taken(_key: str) -> bool:
        return True

    @asynccontextmanager
    async def identity(**_kwargs):
        yield

    manager = SimpleNamespace(
        cancel_idle_compaction=lambda _k: None,
        _acquire_after_identity_check=identity,
        get_provider=lambda _k: None,
        _allocation_boundary=lambda: SimpleNamespace(try_acquire=taken),
    )

    async def channel_compact() -> None:
        assert await claims.try_acquire(manager, KEY)

    holder = asyncio.ensure_future(channel_compact())
    await await_until(holder, what="the try_acquire holder")
    async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):  # a parked claimant
        assert _claims() == 2
        _retire(holder)
        assert _claims() == 1
    AGENT_BUDGET.release(BUDGET_KEY)
    assert _claims() == 0


@pytest.mark.asyncio
async def test_a_reset_of_the_claiming_tasks_own_permit_lets_its_retry_count():
    async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
        _retire(asyncio.current_task())
        assert _claims() == 0
        async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
            assert _claims() == 1
    AGENT_BUDGET.release(BUDGET_KEY)
    assert _claims() == 0


@pytest.mark.asyncio
async def test_a_permit_handed_to_a_claimant_not_yet_run_ends_no_count():
    async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
        _retire(None)  # release cleared the holder; the waiter has not named itself
        assert _claims() == 1
    AGENT_BUDGET.release(BUDGET_KEY)
    assert _claims() == 0


@pytest.mark.asyncio
async def test_a_reset_through_retire_turn_permit_beside_another_turn_keeps_both_counted():
    async with _Other():
        async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
            _retire(asyncio.current_task())
            assert _claims() == 1
            async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
                assert _claims() == 2
        AGENT_BUDGET.release(BUDGET_KEY)
        assert _claims() == 1
    assert _claims() == 0


@pytest.mark.asyncio
async def test_two_resets_inside_one_claim_leave_each_retry_counted():
    async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
        for _ in range(2):
            _retire(asyncio.current_task())
            assert _claims() == 0
            async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
                assert _claims() == 1
        async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
            assert _claims() == 1  # a retry while its count stands takes none
    AGENT_BUDGET.release(BUDGET_KEY)
    assert _claims() == 0


# -- release() ends the record of the task holding the permit


def _manager(holder: "asyncio.Task[object] | None") -> object:
    """A session manager whose KEY session's permit *holder* holds; release frees it."""
    from types import SimpleNamespace

    alloc = SimpleNamespace(
        _sessions={BUDGET_KEY: SimpleNamespace(turn_owner=holder)},
        release=lambda key, cleanup=False, wake_queue=False: True,
    )
    return SimpleNamespace(
        _allocation_boundary=lambda: alloc, _fold_key=lambda k: k, parent_turns=None
    )


@pytest.mark.asyncio
async def test_a_task_whose_turn_was_released_counts_its_next_retry():
    """A channel drain runs many turns on one key: a released turn leaves no record."""
    me = asyncio.current_task()
    async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
        pass
    claims.release(_manager(me), KEY)  # the first turn ends
    assert _claims() == 0
    async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):  # the next turn
        _retire(me)
        async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):  # its retry
            assert _claims() == 1
    AGENT_BUDGET.release(BUDGET_KEY)
    assert _claims() == 0


@pytest.mark.asyncio
async def test_a_release_by_another_task_ends_the_permit_holders_record():
    async def turn() -> None:
        async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):
            pass  # holds the permit and its count past get_or_create

    holder = asyncio.ensure_future(turn())
    await await_until(holder, what="the holder's claim")
    async with claims_fabric._budget_claim(KEY, StartPriority.FOREGROUND):  # this task's own turn
        assert _claims() == 2
        claims.release(_manager(holder), KEY)  # this task releases the holder's lease
        assert _claims() == 1
        _retire(holder)  # the holder took a count and it already ended: none more goes
        assert _claims() == 1
        _retire(asyncio.current_task())  # this task's own count is still its own
        assert _claims() == 0


def test_a_release_off_the_loop_frees_the_permit():
    """No loop runs and the session names no holder: the release still goes through."""
    from types import SimpleNamespace

    freed: list[str] = []
    alloc = SimpleNamespace(
        _sessions={}, release=lambda key, cleanup=False, wake_queue=False: freed.append(key)
    )
    manager = SimpleNamespace(
        _allocation_boundary=lambda: alloc, _fold_key=lambda k: k, parent_turns=None
    )
    claims.release(manager, KEY)
    assert freed == [KEY]


@pytest.mark.asyncio
async def test_a_failed_shared_open_keeps_the_steps_link_to_its_run():
    """The claim the failed open gives back drops its key's parent; a run's link is kept,
    so the dedicated start that follows still borrows from the run."""
    import contextlib
    from types import SimpleNamespace

    from kiro_crew.agent_budget import workflow_run_key

    step = "wf:run-a11:0"

    async def _open(*_a, **_k):
        raise RuntimeError("the chat's process refused the step")

    manager = SimpleNamespace(
        get_provider=lambda key: None,
        _acquire_after_identity_check=lambda **_k: contextlib.nullcontext(),
        _allocation_boundary=lambda: SimpleNamespace(open_task_session=_open),
    )
    AGENT_BUDGET.note_parent(step, workflow_run_key("run-a11"))
    try:
        with pytest.raises(RuntimeError):
            opened = claims_fabric.open_task_session(
                manager, KEY, step, start_priority=StartPriority.FOREGROUND
            )
            await await_until(asyncio.ensure_future(opened), what="the failed shared open")
        assert not AGENT_BUDGET.holds(claims.canonical_key(step))
        assert AGENT_BUDGET._parent_of(claims.canonical_key(step)) == workflow_run_key("run-a11")
    finally:
        AGENT_BUDGET._parents.pop(claims.canonical_key(step), None)
