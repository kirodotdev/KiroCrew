"""Deleting an instance's memory from the Kiro account, one bounded step at a time.

``memory_cloud_sync.erase.erase_step`` is what a removed Crew runs when its owner
chose to delete its memory from the account. It must delete only the records of this
home's own instance, only for the sign-in the service confirms as the owner, in
bounded and paced steps that can be repeated after a failure; it must leave the
registration and this machine as they were, and delete nothing when the policy
forbids account memory, no sign-in is stored or the owner cannot be confirmed.
"""

from __future__ import annotations

import asyncio

import pytest
from member_memory_helpers import forget_declared_stores, write_member_home
from memory_cloud_sync_helpers import (  # noqa: F401 -- fake_rows is a fixture
    FakeBff,
    FakeInstance,
    bff_error,
    fake_rows,
    refuse_sync,
    signed_login,
    turn_sync_setting,
)

from kiro_crew.memory_cloud_sync import cloud, control, engine, erase, records, service
from kiro_crew.memory_cloud_sync import state as sync_state
from kiro_crew.memory_cloud_sync.cloud import CloudMemory
from kiro_crew.memory_provider.contract import NewItem

#: The short items saved here are not whole native rows (see the fixture).
pytestmark = pytest.mark.usefixtures("fake_rows")


class Account:
    """A home that finished its registration, signed in to a fake account."""

    def __init__(self, home, monkeypatch) -> None:
        self.home = home
        self.bff = FakeBff()
        self.sign_in = signed_login(monkeypatch, self.bff)
        monkeypatch.setattr(service, "targets", lambda: [])
        first = asyncio.run(service.run_round())
        assert "error" not in first and first["stopped"] == "", first
        self.iid: str = first["instance"]["id"]
        self.namespace = records.namespace_for_instance(self.iid)
        self.sleeps: list[float] = []
        self.bff.calls.clear()

    def fill(self, count: int) -> None:
        """Put *count* records in the instance's namespace, as passes did."""

        async def put() -> None:
            for index in range(count):
                await self.bff(
                    "PutMemory",
                    {
                        "namespace": self.namespace,
                        "clientToken": records.remote_id("global", f"fact:{index}", 0),
                        "content": f"memory {index}",
                    },
                )

        asyncio.run(put())
        self.bff.calls.clear()

    def step(self) -> dict:
        async def sleep(secs: float) -> None:
            self.sleeps.append(secs)

        return asyncio.run(erase.erase_step(sleep=sleep))

    def left(self) -> int:
        return len(self.bff.live(self.namespace))

    def sent(self, operation: str) -> list[str]:
        return [rid for op, rid in self.bff.calls if op == operation]

    def files(self) -> dict[str, bytes]:
        directory = self.home / "memory_cloud_sync"
        return {path.name: path.read_bytes() for path in sorted(directory.iterdir())}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    write_member_home(tmp_path, "alice", "bob")
    turn_sync_setting(tmp_path, True)  # the owner's choice; it is off by default
    forget_declared_stores(monkeypatch)
    return tmp_path


@pytest.fixture
def account(home, monkeypatch) -> Account:
    return Account(home, monkeypatch)


def _answer(state: str, deleted: int = 0, remaining: int = 0, reason: str = "") -> dict:
    return {"state": state, "deleted": deleted, "remaining": remaining, "reason": reason}


# ── what a step deletes ──────────────────────────────────────────────────────


def test_steps_delete_every_record_and_nothing_else(account) -> None:
    account.fill(2 * erase.STEP_DELETES + 20)
    other = records.namespace_for_instance("b" * 32)
    asyncio.run(account.bff("PutMemory", {"namespace": other, "clientToken": "r", "content": "x"}))
    before = account.files()

    answers = [account.step(), account.step(), account.step()]

    assert answers == [
        _answer(erase.MORE, erase.STEP_DELETES, erase.STEP_DELETES + 20),
        _answer(erase.MORE, erase.STEP_DELETES, 20),
        _answer(erase.DONE, 20, 0),
    ]
    assert account.left() == 0
    # The registration stays, so Kiro Files still lists the instance, now empty.
    assert list(account.bff.live(records.INSTANCES_NAMESPACE)) == [account.iid]
    assert account.iid not in account.sent("DeleteMemory")
    # Another instance of the same account, and this machine, are as they were.
    assert len(account.bff.live(other)) == 1
    assert account.files() == before
    assert account.sent("PutMemory") == ["r"]


def test_each_delete_is_paced_as_a_pass_paces_its_writes(account) -> None:
    account.fill(7)
    assert account.step() == _answer(erase.DONE, 7, 0)
    assert account.sleeps == [engine.WRITE_PAUSE_SECS] * 7


def test_a_step_never_deletes_more_than_its_share(account) -> None:
    account.fill(erase.STEP_DELETES + 1)
    account.step()
    assert len(account.sent("DeleteMemory")) == erase.STEP_DELETES


def test_a_listing_that_comes_in_pages_is_followed_to_its_end(account, monkeypatch) -> None:
    account.fill(25)
    whole = account.bff.__call__
    pages: list[int] = []

    async def paged(self, operation, payload):
        if operation == "ListMemories":
            pages.append(int(payload.get("nextToken", 0)))
            payload = {**payload, "maxResults": 10}
        return await whole(operation, payload)

    monkeypatch.setattr(FakeBff, "__call__", paged)

    assert account.step() == _answer(erase.DONE, 25, 0)
    assert pages == [0, 10, 20, 0] and account.left() == 0


def test_done_requires_a_fresh_empty_live_listing(account, monkeypatch) -> None:
    account.fill(1)
    whole = account.bff.__call__
    added = False

    async def lagging(self, operation, payload):
        nonlocal added
        if operation == "ListMemoryChanges":
            return {"namespace": account.namespace, "changes": [], "to": "stale"}
        reply = await whole(operation, payload)
        if operation == "DeleteMemory" and not added:
            added = True
            await whole(
                "PutMemory",
                {
                    "namespace": account.namespace,
                    "clientToken": records.remote_id("global", "late", 0),
                    "content": "late",
                },
            )
        return reply

    monkeypatch.setattr(FakeBff, "__call__", lagging)
    assert account.step() == _answer(erase.MORE, 1, 1)
    assert account.step() == _answer(erase.DONE, 1)
    assert account.left() == 0 and account.sent("ListMemoryChanges") == []


@pytest.mark.parametrize("bad", [{}, {"memories": [], "nextToken": ""}, {"memories": [{}]}])
def test_invalid_verification_never_answers_done(account, monkeypatch, bad) -> None:
    account.fill(1)
    whole = account.bff.__call__

    async def invalid(self, operation, payload):
        if operation == "ListMemories" and not account.left():
            return bad
        return await whole(operation, payload)

    monkeypatch.setattr(FakeBff, "__call__", invalid)
    assert account.step() == _answer(erase.STOPPED, 1, reason=cloud.KIND_INVALID)


def test_an_erase_repeated_after_it_finished_deletes_nothing_more(account) -> None:
    account.fill(3)
    assert account.step()["state"] == erase.DONE
    account.bff.calls.clear()

    assert account.step() == _answer(erase.DONE)
    assert account.sent("DeleteMemory") == []


def test_a_namespace_nothing_was_ever_sent_to_is_already_done(account) -> None:
    assert account.step() == _answer(erase.DONE)
    assert account.sent("DeleteMemory") == []


# ── a failure, and the step after it ─────────────────────────────────────────


def test_a_step_the_account_stops_reports_what_it_deleted_and_the_next_finishes(
    account, monkeypatch
) -> None:
    account.fill(12)
    whole = account.bff.__call__
    deletes = 0

    async def throttled_at_the_fifth(self, operation, payload):
        nonlocal deletes
        if operation == "DeleteMemory":
            deletes += 1
            if deletes == 5:
                raise bff_error(429, "ThrottlingException")
        return await whole(operation, payload)

    monkeypatch.setattr(FakeBff, "__call__", throttled_at_the_fifth)

    assert account.step() == _answer(erase.STOPPED, 4, 0, cloud.KIND_THROTTLED)
    assert account.left() == 8
    assert account.step() == _answer(erase.DONE, 8, 0)
    assert account.left() == 0


def test_a_listing_that_fails_deletes_nothing(account) -> None:
    account.fill(3)
    account.bff.fail_next["ListMemories"] = bff_error(500, "InternalServerException")

    assert account.step() == _answer(erase.STOPPED, reason=cloud.KIND_UNAVAILABLE)
    assert account.left() == 3 and account.sent("DeleteMemory") == []


# ── who is refused, with nothing deleted ─────────────────────────────────────


def _nothing_was_sent(account) -> None:
    assert account.bff.calls == [] and account.left() == 3


def test_a_policy_that_forbids_account_memory_stops_it_before_the_vault_is_read(
    account, home, monkeypatch
) -> None:
    account.fill(3)
    refuse_sync(monkeypatch, home, "policy")
    monkeypatch.setattr(service, "_sign_in", lambda: pytest.fail("a refused erase read the vault"))

    assert account.step() == _answer(erase.STOPPED, reason=control.OFF_POLICY)
    _nothing_was_sent(account)


def test_a_refusal_by_the_policy_is_written_to_the_security_log(account, home, monkeypatch) -> None:
    from kiro_crew import edition_locks

    asked: list[str] = []
    permits = edition_locks.policy_permits

    def record(scope, *, audit_tool=""):
        asked.append(audit_tool)
        return permits(scope)

    refuse_sync(monkeypatch, home, "policy")
    monkeypatch.setattr(edition_locks, "policy_permits", record)

    account.step()
    assert erase.AUDIT_ERASE in asked


def test_a_policy_installed_between_two_deletes_stops_the_next_one(
    account, home, monkeypatch
) -> None:
    account.fill(3)
    whole = account.bff.__call__

    async def forbid_after_the_first_delete(self, operation, payload):
        answer = await whole(operation, payload)
        if operation == "DeleteMemory":
            refuse_sync(monkeypatch, home, "policy")
        return answer

    monkeypatch.setattr(FakeBff, "__call__", forbid_after_the_first_delete)

    assert account.step() == _answer(erase.STOPPED, 1, 0, control.OFF_POLICY)
    assert account.left() == 2


def test_the_owner_who_turned_sync_off_can_still_delete_the_accounts_copy(
    account, home, monkeypatch
) -> None:
    account.fill(3)
    assert refuse_sync(monkeypatch, home, "setting") == control.OFF_SETTING
    assert control.refusal() == control.OFF_SETTING

    assert account.step() == _answer(erase.DONE, 3, 0)
    assert account.left() == 0


def test_without_a_sign_in_nothing_is_signed_or_sent(account, monkeypatch) -> None:
    account.fill(3)
    monkeypatch.setattr(service, "_sign_in", lambda: None)

    assert account.step() == _answer(erase.STOPPED, reason=cloud.KIND_SIGN_IN)
    _nothing_was_sent(account)


@pytest.mark.parametrize("registration", ["another owner", "missing", "unreadable"])
def test_a_sign_in_the_service_does_not_confirm_as_the_owner_deletes_nothing(
    account, registration
) -> None:
    """Every account has a namespace of this name: only the owner's is emptied."""
    account.fill(3)
    if registration == "another owner":
        account.bff.owner_binding = "2" * 64
    elif registration == "missing":
        account.bff.records[records.INSTANCES_NAMESPACE][account.iid]["retired"] = True
    else:
        account.bff.owner_binding = None

    assert account.step() == _answer(erase.STOPPED, reason=cloud.KIND_ACCOUNT_UNVERIFIED)
    assert account.left() == 3 and account.sent("DeleteMemory") == []
    assert account.sent("ListMemories") == []


def test_another_identity_signed_in_during_a_step_sends_nothing_more(account, monkeypatch) -> None:
    account.fill(3)
    whole = account.bff.__call__

    async def sign_in_again_after_the_first_delete(self, operation, payload):
        answer = await whole(operation, payload)
        if operation == "DeleteMemory":
            account.sign_in.generation = "gen-2"
        return answer

    monkeypatch.setattr(FakeBff, "__call__", sign_in_again_after_the_first_delete)

    assert account.step() == _answer(erase.STOPPED, 1, 0, cloud.KIND_ACCOUNT_UNVERIFIED)
    assert account.left() == 2


def test_a_home_that_never_registered_has_nothing_in_the_account(home, monkeypatch) -> None:
    bff = FakeBff()
    signed_login(monkeypatch, bff)

    assert asyncio.run(erase.erase_step()) == _answer(erase.DONE)
    assert bff.calls == []
    assert not (home / "memory_cloud_sync").exists()


def test_a_registration_the_service_never_confirmed_sent_no_memory(home, monkeypatch) -> None:
    bff = FakeBff()
    signed_login(monkeypatch, bff)
    monkeypatch.setattr(service, "targets", lambda: [])
    bff.fail_next["PutMemory"] = bff_error(403, "MemorySyncDisabledException")
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_DISABLED
    bff.calls.clear()

    assert asyncio.run(erase.erase_step()) == _answer(erase.DONE)
    assert bff.calls == []


def test_a_missing_instance_record_beside_what_an_instance_left_is_never_called_done(
    account,
) -> None:
    """A partial restore lost ``instance.json``: the records it sent are still there."""
    account.fill(3)
    (account.home / "memory_cloud_sync" / "instance.json").unlink()

    assert account.step() == _answer(erase.STOPPED, reason=erase.REASON_LOCAL)
    _nothing_was_sent(account)
    assert account.left() == 3


def test_a_home_loaded_from_another_that_has_not_registered_sent_no_memory(
    account, home, monkeypatch
) -> None:
    """It holds its source's owner proof and no registration of its own yet."""
    from kiro_crew.memory_cloud_sync import instance

    directory = home / "staging" / "memory_cloud_sync"
    instance.create_restored(directory, account.iid, account.bff.owner_binding)
    monkeypatch.setattr(service, "_dir", lambda: directory)
    account.fill(3)  # the source's records, which are not this home's to delete

    assert account.step() == _answer(erase.DONE)
    assert account.bff.calls == [] and account.left() == 3


def test_an_instance_record_that_cannot_be_read_stops_it(account) -> None:
    account.fill(3)
    (account.home / "memory_cloud_sync" / "instance.json").write_text("{", encoding="utf-8")

    assert account.step() == _answer(erase.STOPPED, reason=erase.REASON_LOCAL)
    _nothing_was_sent(account)


def test_an_erase_session_reads_and_deletes_and_never_writes_a_record(account) -> None:
    async def put() -> None:
        session = await erase._EraseSession.from_login()
        await session.call("PutMemory", {"namespace": account.namespace, "clientToken": "r"})

    with pytest.raises(ValueError):
        asyncio.run(put())
    assert account.bff.calls == []


def test_a_step_waits_for_a_round_that_holds_the_stores(account, monkeypatch) -> None:
    account.fill(1)

    async def scenario() -> list[str]:
        order: list[str] = []
        lock = service.store_lock()
        attempted = asyncio.Event()

        def observed_lock() -> asyncio.Lock:
            attempted.set()
            return lock

        monkeypatch.setattr(service, "store_lock", observed_lock)
        async with lock:
            step = asyncio.create_task(erase.erase_step(sleep=lambda _s: asyncio.sleep(0)))
            await attempted.wait()
            assert not step.done()
            order.append(f"round holds the lock, {account.left()} left")
        await step
        order.append(f"step ran, {account.left()} left")
        return order

    assert asyncio.run(scenario()) == ["round holds the lock, 1 left", "step ran, 0 left"]


# ── what the Crew's next pass does with it ───────────────────────────────────


def _erased_then_synced(account, count: int) -> tuple[FakeInstance, engine.PassResult]:
    memory = FakeInstance()
    for index in range(count):
        memory.save(NewItem(kind="fact", text=f"value {index}", title=f"user.fact{index}"))
    path = account.home / "memory_cloud_sync" / f"{account.namespace}.json"

    async def a_pass() -> engine.PassResult:
        return await engine.sync_instance(
            memory,
            CloudMemory(account.namespace, account.bff),
            sync_state.load(path),
            sleep=lambda _s: asyncio.sleep(0),
        )

    assert asyncio.run(a_pass()).pushed == len(memory.held) == count
    assert account.step()["state"] == erase.DONE and account.left() == 0
    return memory, asyncio.run(a_pass())


NOTHING_HELD = {"removals": 0, "unconfirmed": 0, "deletions": 0, "batch": "", "source": ""}


def _state(account) -> sync_state.SyncState:
    return sync_state.load(account.home / "memory_cloud_sync" / f"{account.namespace}.json")


@pytest.mark.parametrize("listing", ["from a cursor", "from the start"])
def test_an_erase_over_the_brake_is_held_whole_before_its_first_delete(
    account, monkeypatch, listing
):
    """Rounds between steps and a restart delete nothing on this machine."""
    memory = FakeInstance()
    count = 2 * erase.STEP_DELETES
    for i in range(count):
        memory.save(NewItem(kind="fact", text=f"value {i}", title=f"user.fact{i}"))
    monkeypatch.setattr(service, "InstanceLocal", lambda _: memory)
    sync = engine.sync_instance

    async def unpaced(local, cloud, state):
        return await sync(local, cloud, state, sleep=lambda _: asyncio.sleep(0))

    def round_pass() -> dict:
        return asyncio.run(service.run_round())["pass"]

    monkeypatch.setattr(service, "sync_instance", unpaced)
    assert round_pass()["pushed"] == count
    if listing == "from a cursor":
        round_pass()
        assert _state(account).cursor
    whole = account.bff.__call__
    acknowledged: list[str] = []

    async def watch(self, operation, payload):
        if operation == "DeleteMemory":
            held = _state(account)
            assert len(held.held_rows()) == count, "held on disk before each step's first delete"
            assert held.held_batch.source == sync_state.SOURCE_ERASE
            # Each acknowledgement is on disk before the next delete is sent, and
            # nothing else is confirmed.
            confirmed = sorted(row.record_id for row in held.held_rows() if row.confirmed)
            assert confirmed == sorted(acknowledged)
        reply = await whole(operation, payload)
        if operation == "DeleteMemory":
            acknowledged.append(payload["memoryId"])
        return reply

    monkeypatch.setattr(FakeBff, "__call__", watch)
    assert account.step()["state"] == erase.MORE
    assert account.left() == count - erase.STEP_DELETES
    # Fresh rounds load the state from disk; no browser or erase task survives. A
    # listing from the start shows the records not deleted yet as live, and they
    # stay held all the same: the erase is in progress and is deleting them.
    for _ in range(2):
        result = round_pass()
        assert result["removals_held"] == count and result["removed_here"] == 0
        assert len(memory.held) == count
    shown = service.held()
    assert (shown["removals"], shown["unconfirmed"]) == (erase.STEP_DELETES, erase.STEP_DELETES)
    assert shown["source"] == sync_state.SOURCE_ERASE
    while (answer := account.step())["state"] == erase.MORE:
        assert len(memory.held) == count
    assert answer["state"] == erase.DONE and account.left() == 0
    result = round_pass()
    assert result["removals_held"] == count and result["removed_here"] == 0
    done = service.held()
    assert (done["removals"], done["unconfirmed"]) == (count, 0)
    assert done["batch"] != shown["batch"], "the id names which members are confirmed"
    assert len(memory.held) == count
    assert asyncio.run(service.apply_held_removals(done["batch"])) == count
    assert memory.held == {} and service.held()["removals"] == 0


def test_the_next_pass_of_a_crew_that_keeps_running_holds_a_large_erase(account) -> None:
    """The dialog says so: to a pass, an erase is the person's deletes in the account.

    They are every record the Crew sent, so from :data:`.engine.MASS_DELETE_MIN` on
    the pass holds them: the memory stays on the Crew's machine and is not sent back.
    """
    count = engine.MASS_DELETE_MIN + 10

    memory, result = _erased_then_synced(account, count)

    assert result.removals_held == count and result.removed_here == 0
    assert len(memory.held) == count and result.pushed == 0 and account.left() == 0


def test_the_next_pass_of_a_crew_with_a_few_memories_deletes_them_here(account) -> None:
    count = engine.MASS_DELETE_MIN - 1

    memory, result = _erased_then_synced(account, count)

    assert result.removed_here == count and result.removals_held == 0
    assert memory.held == {} and result.pushed == 0 and account.left() == 0


def _crew_memory(monkeypatch, memory: FakeInstance) -> None:
    async def no_stores():
        return []

    monkeypatch.setattr(service, "_open_stores", no_stores)
    monkeypatch.setattr(service, "InstanceLocal", lambda _stores: memory)


def test_the_owner_applies_a_held_erase_on_the_crew_and_the_count_clears(
    account, monkeypatch
) -> None:
    count = engine.MASS_DELETE_MIN + 10
    memory, _result = _erased_then_synced(account, count)
    batch = _state(account).held_id()
    _crew_memory(monkeypatch, memory)
    assert service.held() == {
        "removals": count,
        "unconfirmed": 0,
        "deletions": 0,
        "batch": batch,
        "source": sync_state.SOURCE_ERASE,
    }
    account.bff.calls.clear()

    applied = asyncio.run(service.apply_held_removals(batch))

    assert applied == count and memory.held == {}
    assert service.held() == NOTHING_HELD
    assert account.bff.calls == [], "the account is asked nothing"


def test_a_batch_that_changed_since_the_owner_was_shown_it_is_not_applied(
    account, monkeypatch
) -> None:
    """The owner confirms the batch on screen, not the one the state holds by then."""
    count = engine.MASS_DELETE_MIN + 10
    memory, _result = _erased_then_synced(account, count)
    state = _state(account)
    shown = state.held_id()
    # One member left since the count was shown: another batch.
    state.settle_removal(state.held_rows()[0].record_id)
    state.save()
    _crew_memory(monkeypatch, memory)

    for stale in (shown, ""):
        with pytest.raises(service.HeldRemovalsChanged):
            asyncio.run(service.apply_held_removals(stale))
    assert len(memory.held) == count, "nothing is deleted for a batch the owner was not shown"
    assert asyncio.run(service.apply_held_removals(service.held()["batch"])) == count - 1


def test_a_shared_crew_applies_no_held_removal(account, monkeypatch) -> None:
    monkeypatch.setattr(service, "_shared_crew", lambda: True)

    with pytest.raises(ValueError, match="shared_crew"):
        asyncio.run(service.apply_held_removals("any"))


def test_the_held_read_takes_no_count_from_the_status(account) -> None:
    service._write_status(  # noqa: SLF001 -- a status no round of this version writes
        {"pass": {"removals_held": 30, "deletions_held": True}, "last_held": {"removals_held": 30}}
    )

    assert service.held() == NOTHING_HELD
