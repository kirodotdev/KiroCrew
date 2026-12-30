"""Deleting an instance's memory from the Kiro account, one bounded step at a time.

``memory_cloud_sync.erase.erase_step`` is what a removed Crew runs when its owner
chose to delete its memory from the account. It must delete only the records of this
home's own instance, only for the sign-in the service confirms as the owner, in
bounded and paced steps that can be repeated after a failure and that empty a
namespace of any size; it must leave the registration and this machine as they
were, and delete nothing when the policy forbids account memory, the Crew is no
longer a personal one, no sign-in is stored or the owner cannot be confirmed.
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

    # ``remaining`` counts what a step listed: the first read one page of 100.
    assert answers == [
        _answer(erase.MORE, erase.STEP_DELETES, 100 - erase.STEP_DELETES),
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


def test_a_step_lists_no_further_than_the_records_it_needs(account) -> None:
    account.fill(3 * cloud.MEMORIES_PAGE_SIZE)

    assert account.step()["state"] == erase.MORE
    assert len(account.sent("ListMemories")) == 1


def test_a_namespace_too_large_for_one_listing_is_emptied_a_step_at_a_time(account) -> None:
    """More records than a listing follows: a step still deletes its share."""
    held = cloud.MAX_LIST_PAGES * cloud.MEMORIES_PAGE_SIZE + 1
    account.fill(held)

    first = account.step()

    assert (first["state"], first["deleted"]) == (erase.MORE, erase.STEP_DELETES)
    assert account.left() == held - erase.STEP_DELETES
    assert account.step()["deleted"] == erase.STEP_DELETES


def _too_large_above(monkeypatch, account, fits: int) -> list[tuple[int, str]]:
    """Refuse a ``ListMemories`` reply of more than *fits* records as too large to read."""
    from kiro_crew.apps.kiro_calls import ReplyTooLarge

    whole = account.bff.__call__
    asked: list[tuple[int, str]] = []

    async def bounded(self, operation, payload):
        if operation == "ListMemories":
            asked.append((payload["maxResults"], payload.get("nextToken", "")))
            if payload["maxResults"] > fits:
                raise ReplyTooLarge(502, "kiro_bad_reply", "The Kiro reply is too large.")
        return await whole(operation, payload)

    monkeypatch.setattr(FakeBff, "__call__", bounded)
    return asked


def test_a_page_too_large_to_read_is_asked_for_again_with_fewer_records(
    account, monkeypatch
) -> None:
    account.fill(60)
    asked = _too_large_above(monkeypatch, account, fits=30)

    assert account.step() == _answer(erase.MORE, erase.STEP_DELETES, 10)
    # Halved at the same cursor until the reply fits, then kept for the next pages.
    assert asked == [(100, ""), (50, ""), (25, ""), (25, "25"), (25, "50")]
    assert account.step() == _answer(erase.DONE, 10, 0)
    assert account.left() == 0


def test_one_record_too_large_to_read_stops_the_step_with_nothing_deleted(
    account, monkeypatch
) -> None:
    account.fill(3)
    asked = _too_large_above(monkeypatch, account, fits=0)

    assert account.step() == _answer(erase.STOPPED, reason=cloud.KIND_TOO_LARGE)
    assert [size for size, _ in asked] == [100, 50, 25, 12, 6, 3, 1]
    assert account.left() == 3 and account.sent("DeleteMemory") == []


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


@pytest.mark.parametrize(
    "token", ["", 7, None, "t" * 4097], ids=["empty", "number", "null", "too long"]
)
def test_a_page_with_a_malformed_cursor_is_refused_before_its_records_are_deleted(
    account, monkeypatch, token
) -> None:
    account.fill(erase.STEP_DELETES + 1)
    whole = account.bff.__call__

    async def malformed(self, operation, payload):
        reply = await whole(operation, payload)
        if operation == "ListMemories" and payload["namespace"] == account.namespace:
            reply = {**reply, "nextToken": token}
        return reply

    monkeypatch.setattr(FakeBff, "__call__", malformed)

    assert account.step() == _answer(erase.STOPPED, reason=cloud.KIND_INVALID)
    assert account.sent("DeleteMemory") == [] and account.left() == erase.STEP_DELETES + 1


def test_a_listed_row_that_names_another_namespace_stops_the_erase(account, monkeypatch) -> None:
    """A listed row may name no namespace; one that names another proves nothing is this one's."""
    account.fill(3)
    whole = account.bff.__call__
    other = records.namespace_for_instance("b" * 32)

    async def misnamed(self, operation, payload):
        reply = await whole(operation, payload)
        if operation == "ListMemories" and payload["namespace"] == account.namespace:
            first, *rest = reply["memories"]
            reply = {**reply, "memories": [*rest, {**first, "namespace": other}]}
        return reply

    monkeypatch.setattr(FakeBff, "__call__", misnamed)

    assert account.step() == _answer(erase.STOPPED, reason=cloud.KIND_INVALID)
    assert account.sent("DeleteMemory") == [] and account.left() == 3


def test_a_listing_checks_a_page_cursor_before_it_hands_the_page_over() -> None:
    row = {"memoryId": "one"}

    async def send(operation, payload):
        # The second reply repeats the cursor the listing was just asked with.
        return {"memories": [row], "nextToken": "next"}

    seen: list[list] = []

    async def collect() -> None:
        async for page in cloud.memory_pages(send, "ns", slots=1000):
            seen.append(page)

    with pytest.raises(cloud.CloudError) as refused:
        asyncio.run(collect())
    assert refused.value.kind == cloud.KIND_INVALID
    # The first page's cursor was good; the second repeats it and is never handed over.
    assert seen == [[row]]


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


def test_a_crew_that_became_shared_deletes_nothing_from_its_owners_account(
    account, monkeypatch
) -> None:
    """It keeps the owner's sign-in and a finished registration; neither is used."""
    account.fill(3)
    monkeypatch.setattr(service, "_shared_crew", lambda: True)
    monkeypatch.setattr(service, "_sign_in", lambda: pytest.fail("a refused erase read the vault"))
    monkeypatch.setattr(
        erase.sync_instance_id, "recorded", lambda _: pytest.fail("the registration was read")
    )

    assert account.step() == _answer(erase.STOPPED, reason=erase.REASON_SHARED)
    _nothing_was_sent(account)


def test_a_crew_that_becomes_shared_between_two_deletes_stops_the_next_one(
    account, monkeypatch
) -> None:
    account.fill(3)
    whole = account.bff.__call__

    async def share_after_the_first_delete(self, operation, payload):
        answer = await whole(operation, payload)
        if operation == "DeleteMemory":
            monkeypatch.setattr(service, "_shared_crew", lambda: True)
        return answer

    monkeypatch.setattr(FakeBff, "__call__", share_after_the_first_delete)

    assert account.step() == _answer(erase.STOPPED, 1, 0, erase.REASON_SHARED)
    assert account.left() == 2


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


@pytest.mark.parametrize("field", ["instance", "instance_record_at", "instance_record_name"])
def test_status_alone_can_prove_a_missing_registration(home, monkeypatch, field) -> None:
    import json

    directory = home / "memory_cloud_sync"
    directory.mkdir()
    (directory / "status.json").write_text(json.dumps({field: None}), encoding="utf-8")
    bff = FakeBff()
    signed_login(monkeypatch, bff)

    assert asyncio.run(erase.erase_step()) == _answer(erase.STOPPED, reason=erase.REASON_LOCAL)
    assert bff.calls == []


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


@pytest.mark.parametrize("count", [3, engine.MASS_DELETE_MIN + 10])
def test_an_erase_changes_nothing_on_the_crews_machine_and_its_memory_is_not_sent_back(
    account, count
) -> None:
    """Few records or many: the account is emptied and the Crew keeps every item."""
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

    assert asyncio.run(a_pass()).pushed == count
    before, files = dict(memory.held), account.files()

    while account.step()["state"] == erase.MORE:
        pass

    assert account.left() == 0 and memory.held == before
    assert account.files() == files, "an erase writes nothing in the sync directory"
    result = asyncio.run(a_pass())
    assert result.removed_in_account == count and result.pushed == 0
    assert memory.held == before and account.left() == 0
    memory.save(NewItem(kind="fact", text="learned afterwards", title="user.later"))
    assert asyncio.run(a_pass()).pushed == 1, "a new memory is sent as before"
    assert account.bff.contents(account.namespace) == ["learned afterwards"]
