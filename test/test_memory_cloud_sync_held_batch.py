"""The held batch: what deletes memory on this machine for a removal in the Kiro account.

``memory_cloud_sync.state`` keeps one record of the removals taken down, and states
the rule these tests hold it to: a local item is deleted only if (a) it belongs to a
complete judged batch below the brake, (b) it belongs to the held batch whose id the
owner confirmed, or (c) it belongs to the held batch at a complete pass where that
same persisted batch is below the brake.

The first part is one case per test, each a way the removals seen, judged, shown to
the owner and deleted could differ; a test's prefix (``r4_f2``) is the label of its
case in the pull request's table of findings.
The second part runs seeded interleavings of everything that touches the removals
(rounds, listings checked in parts, erase steps, a process killed after any write of
the state or local delete, the owner's apply with the id shown earlier, a listing that names every
record removed, sync turned off) and checks the rule at every local delete.
"""

from __future__ import annotations

import asyncio
import json
import random
from dataclasses import replace

import pytest
from member_memory_helpers import make_request
from memory_cloud_sync_helpers import (  # noqa: F401 -- fake_rows is a fixture
    FakeBff,
    FakeInstance,
    bff_error,
    fake_rows,
    turn_sync_setting,
)
from test_launch_source_routes import gateway  # noqa: F401 -- fixture
from test_memory_cloud_sync_engine import NAMESPACE, Machine
from test_memory_cloud_sync_erase import Account, account, home  # noqa: F401 -- fixtures

from kiro_crew.dashboard.handlers import memory_cloud_held as routes
from kiro_crew.memory_cloud_sync import control, engine, erase, service
from kiro_crew.memory_cloud_sync import state as sync_state
from kiro_crew.memory_cloud_sync.cloud import CloudMemory, Listing
from kiro_crew.memory_cloud_sync.local import LocalItem
from kiro_crew.memory_provider.contract import MemoryItem, NewItem

#: The short items saved here are not whole native rows (see the fixture).
pytestmark = pytest.mark.usefixtures("fake_rows")

BRAKE = engine.MASS_DELETE_MIN
PREFERENCES = NewItem(kind="document", text="# Preferences\n\n- Tabs.\n", title="preferences")
REPLACEMENT = NewItem(kind="document", text="# Preferences\n\n- Spaces.\n", title="preferences")


async def _no_sleep(_secs: float) -> None:
    return None


class Killed(BaseException):
    """The process died. Not an ``Exception``: nothing in the product may handle it."""


class Kill:
    """Kills the process right after one chosen step: a state write or a local delete.

    Those are the only two things a removal changes on this machine, so a kill
    after each of them in turn is a kill between any two writes of the state, on
    either side of the delete that falls between them. A dead process writes
    nothing more and deletes nothing more.
    """

    def __init__(self, monkeypatch) -> None:
        self.steps = 0
        self.at: int | None = None
        self.dead = False
        write = sync_state.SyncState.save

        def save(state: sync_state.SyncState) -> None:
            if self.dead:
                raise Killed
            write(state)
            self.step()

        monkeypatch.setattr(sync_state.SyncState, "save", save)

    def step(self) -> None:
        self.steps += 1
        if self.steps == self.at:
            self.dead = True
            raise Killed

    def run(self, at: int | None, action) -> bool:
        """Run *action*, killed after its step number *at*; whether it was killed."""
        self.steps, self.at, self.dead = 0, at, False
        try:
            action()
        except Killed:
            return True
        finally:
            self.at, self.dead = None, False
        return False


class Stores(FakeInstance):
    """An instance's memory that clears a document as the stores do: its id stays in use."""

    def __init__(self, kill: Kill | None = None) -> None:
        super().__init__()
        self.kill = kill
        self.deleted: list[LocalItem] = []
        #: Called with each item a delete is asked for, before anything is deleted.
        self.before_delete = lambda entry: None

    async def delete(self, entry: LocalItem) -> bool:
        if self.kill is not None and self.kill.dead:
            raise Killed
        self.before_delete(entry)
        if self.keep_all or entry.local_id not in self.held:
            return False
        if entry.item.kind == "document":
            blank = MemoryItem(id=entry.item.id, kind=entry.item.kind, text="")
            self.held[entry.local_id] = LocalItem(entry.store, blank, vacant=True)
        else:
            self.forget(entry)
        self.deleted.append(entry)
        if self.kill is not None:
            self.kill.step()
        return True

    def cleared(self, entry: LocalItem) -> bool:
        return self.held[entry.local_id].vacant

    def facts(self, count: int, prefix: str = "fact") -> list[LocalItem]:
        return [
            self.save(NewItem(kind="fact", text=f"{prefix} value {n}", title=f"user.{prefix}{n}"))
            for n in range(count)
        ]


class Crew:
    """A registered home's rounds, erase steps and owner actions over one ``Stores``."""

    def __init__(self, registered: Account, monkeypatch, kill: Kill | None = None) -> None:
        self.account = registered
        self.memory = Stores(kill)
        self.path = registered.home / "memory_cloud_sync" / f"{registered.namespace}.json"
        monkeypatch.setattr(service, "InstanceLocal", lambda _stores: self.memory)
        sync = engine.sync_instance

        async def unpaced(local, cloud, state):
            return await sync(local, cloud, state, sleep=_no_sleep)

        monkeypatch.setattr(service, "sync_instance", unpaced)

    def round(self) -> dict:
        status = asyncio.run(service.run_round())
        assert not str(status.get("error", "")).startswith("local:"), status
        return status

    def passed(self) -> dict:
        status = self.round()
        assert status["stopped"] == "" and "error" not in status, status
        return status["pass"]

    def state(self) -> sync_state.SyncState:
        return sync_state.load(self.path)

    def files_delete(self, entries) -> None:
        """The person deletes these memories in Kiro Files."""
        for entry in entries:
            self.account.bff.user_deletes(self.account.namespace, entry.item.text)

    def apply(self, batch: str) -> int:
        return asyncio.run(service.apply_held_removals(batch))

    def synced(self, count: int) -> list[LocalItem]:
        """*count* facts, sent, with a cursor kept for the next listing."""
        saved = self.memory.facts(count)
        assert self.passed()["pushed"] == len(self.memory.held)
        self.passed()
        assert self.state().cursor
        return saved


@pytest.fixture
def crew(account, monkeypatch) -> Crew:  # noqa: F811
    return Crew(account, monkeypatch)


# ── one test per earlier finding ─────────────────────────────────────────────


def test_r3_f2_remove_is_not_done_while_a_record_its_listing_missed_is_in_the_account(
    account, monkeypatch  # noqa: F811
) -> None:
    """A record the erase's listing does not show yet is still deleted before ``done``."""
    account.fill(3)
    whole = account.bff.__call__
    late = "memory 2"

    async def lagging(self, operation, payload):
        reply = await whole(operation, payload)
        if operation == "ListMemories" and account.left() == 3:
            # The record written last is not in the listing yet.
            reply = {"memories": [m for m in reply["memories"] if m["content"] != late]}
        return reply

    monkeypatch.setattr(FakeBff, "__call__", lagging)

    first = account.step()

    assert first["state"] == erase.MORE and first["deleted"] == 2 and account.left() == 1
    assert account.step()["state"] == erase.DONE and account.left() == 0


def test_r3_f3_a_lost_erase_reply_lets_no_round_delete_memory_on_this_machine(
    crew, monkeypatch
) -> None:
    """The account deleted a record and the reply was lost: local memory stays whole."""
    count = 2 * erase.STEP_DELETES
    crew.synced(count)
    whole = crew.account.bff.__call__

    async def lose_reply(self, operation, payload):
        reply = await whole(operation, payload)
        if operation == "DeleteMemory":
            raise bff_error(500, "InternalServerException")
        return reply

    with monkeypatch.context() as patch:
        patch.setattr(FakeBff, "__call__", lose_reply)
        answer = crew.account.step()
    # The account deleted one record and the Crew was told of none.
    assert (answer["state"], answer["deleted"]) == (erase.STOPPED, 0)
    assert crew.account.left() == count - 1

    for _ in range(3):
        assert crew.passed()["removed_here"] == 0
    assert len(crew.memory.held) == count and crew.memory.deleted == []
    assert service.held()["removals"] == count


def test_r4_f1_a_listing_checked_in_parts_deletes_nothing_before_the_whole_is_judged(crew) -> None:
    """200 of 500 removals confirmed so far are under half; they are a part, not judged."""
    count = 500
    saved = crew.synced(count)
    crew.account.bff.pruned.add(crew.state().cursor)
    crew.files_delete(saved)

    first, second = crew.passed(), crew.passed()

    for result in (first, second):
        assert result["full_listing"] and result["removed_here"] == 0
    assert first["removals_held"] == engine.MAX_LIVE_CHECKS_PER_PASS
    assert crew.state().held_batch is None, "a part of a listing is not judged"
    assert service.held()["removals"] == 0 and len(crew.memory.held) == count

    third = crew.passed()

    assert third["removed_here"] == 0 and third["removals_held"] == count
    assert len(crew.memory.held) == count and crew.memory.deleted == []
    held = service.held()
    assert (held["removals"], held["source"]) == (count, sync_state.SOURCE_LISTING)


def test_r4_f2_a_round_between_two_erase_steps_deletes_nothing_on_this_machine(crew) -> None:
    """50 of 100 erased is exactly half; the batch was held whole before the first delete."""
    count = 2 * erase.STEP_DELETES
    crew.synced(count)

    assert crew.account.step()["state"] == erase.MORE
    assert crew.account.left() == count - erase.STEP_DELETES
    between = crew.passed()

    assert between["removed_here"] == 0 and between["removals_held"] == count
    assert len(crew.memory.held) == count and crew.memory.deleted == []
    held = crew.state()
    assert len(held.held_rows()) == count and held.held_batch.source == sync_state.SOURCE_ERASE


def test_r4_f3_remove_is_done_only_once_a_record_sent_between_its_steps_is_deleted_too(
    crew,
) -> None:
    """Completion needs an empty live listing, whatever was sent while the erase ran."""
    count = 2 * erase.STEP_DELETES + 10
    crew.synced(count)
    assert crew.account.step()["state"] == erase.MORE
    # The Crew keeps running, and sends what it learned since.
    crew.memory.save(NewItem(kind="fact", text="learned during the erase", title="user.late"))
    assert crew.passed()["pushed"] == 1
    assert "learned during the erase" in crew.account.bff.contents(crew.account.namespace)

    answers = [crew.account.step() for _ in range(2)]

    assert [a["state"] for a in answers] == [erase.MORE, erase.DONE]
    assert crew.account.left() == 0
    assert len(crew.memory.held) == count + 1 and crew.memory.deleted == []


def test_r4_f4_turning_sync_off_leaves_the_held_batch_shown_and_the_owner_can_apply_it(
    crew,
) -> None:
    """The held batch is read from the sync state, which a refused round does not touch."""
    saved = crew.synced(BRAKE + 2)
    crew.files_delete(saved[1:])
    assert crew.passed()["removals_held"] == BRAKE + 1
    shown = service.held()
    turn_sync_setting(crew.account.home, False)

    for _ in range(2):
        refused = crew.round()
        assert refused["stopped"] == control.OFF_SETTING and "pass" not in refused

    assert service.held() == shown and shown["removals"] == BRAKE + 1
    crew.account.bff.calls.clear()
    assert crew.apply(shown["batch"]) == BRAKE + 1
    assert crew.memory.texts() == [saved[0].item.text]
    assert crew.account.bff.calls == [], "the account is asked nothing"
    assert service.held()["removals"] == 0


def _twenty_shown_then_thirty_held(crew) -> dict:
    saved = crew.synced(30)
    crew.files_delete(saved[:20])
    assert crew.passed()["removals_held"] == 20
    shown = service.held()
    assert shown["removals"] == 20
    crew.files_delete(saved[20:])
    assert crew.passed()["removals_held"] == 30
    return shown


def test_r5_f1_an_apply_for_the_twenty_shown_deletes_nothing_once_thirty_are_held(crew) -> None:
    """The owner confirmed 20; with 30 held by then, the apply for the 20 deletes nothing."""
    shown = _twenty_shown_then_thirty_held(crew)

    with pytest.raises(service.HeldRemovalsChanged):
        crew.apply(shown["batch"])

    assert len(crew.memory.held) == 30 and crew.memory.deleted == []
    now = service.held()
    assert now["removals"] == 30 and now["batch"] not in ("", shown["batch"])
    assert crew.apply(now["batch"]) == 30 and crew.memory.held == {}


@pytest.mark.asyncio
async def test_r5_f1_the_route_answers_409_with_the_batch_as_it_is_now(
    gateway, account, monkeypatch  # noqa: F811
) -> None:
    """The POST names its batch; one that is not the held batch is a 409 with the current one."""
    crew = Crew(account, monkeypatch)
    shown = await asyncio.to_thread(_twenty_shown_then_thirty_held, crew)

    async def audit(request, operation, outcome, resources):
        gateway.audits.append((operation, outcome, resources))

    monkeypatch.setattr(routes, "_audit", audit)
    path = "/api/memory/cloud-sync/held/apply"

    stale = await routes.api_memory_cloud_sync_held_apply(
        make_request(gateway.state, path, body={"batch": shown["batch"]}, owner=True)
    )

    answer = json.loads(stale.body)
    assert stale.status == 409 and answer["code"] == "held_changed"
    assert answer["removals"] == 30 and answer["batch"] not in ("", shown["batch"])
    assert len(crew.memory.held) == 30
    assert gateway.audits == [(routes.OPERATION_APPLY, "denied", "error=held_changed")]

    current = await routes.api_memory_cloud_sync_held_apply(
        make_request(gateway.state, path, body={"batch": answer["batch"]}, owner=True)
    )

    assert current.status == 200 and json.loads(current.body)["applied"] == 30
    assert crew.memory.held == {}


def _killed_at_every_step(tmp_path, monkeypatch, prepare, act, recover) -> int:
    """Run *act* once per state write and local delete it makes, killed after that step.

    Each run is a fresh machine made by *prepare*. After the kill the owner saves
    new preferences when the document is already cleared, *recover* runs, and the
    new text must still be there. Returns in how many runs it was saved.
    """
    kill = Kill(monkeypatch)
    replaced = 0
    for at in range(1, 200):
        machine = Machine(FakeBff(), tmp_path / f"killed-at-{at}")
        (tmp_path / f"killed-at-{at}").mkdir()
        machine.memory = Stores(kill)
        document = prepare(machine)
        killed = kill.run(at, lambda: act(machine))
        cleared = machine.memory.cleared(document)
        if killed and cleared:
            machine.memory.save(REPLACEMENT)
            replaced += 1
        recover(machine)
        if killed and cleared:
            assert REPLACEMENT.text in machine.memory.texts(), f"killed after step {at}"
            assert REPLACEMENT.text in machine.bff.contents(NAMESPACE), "and it is sent as new"
        else:
            assert PREFERENCES.text not in machine.memory.texts(), f"killed after step {at}"
        if not killed:
            return replaced
    raise AssertionError("the action never finished")


def test_r5_f2_a_pass_killed_after_any_write_never_clears_preferences_saved_since(
    tmp_path, monkeypatch
) -> None:
    """A removal replayed after a kill does not clear preferences saved after the clear."""

    def prepare(machine: Machine) -> LocalItem:
        document = machine.memory.save(PREFERENCES)
        machine.memory.facts(3)
        machine.sync()
        machine.sync()
        machine.bff.user_deletes(NAMESPACE, PREFERENCES.text)
        return document

    def recover(machine: Machine) -> None:
        machine.sync()
        machine.sync()

    replaced = _killed_at_every_step(tmp_path, monkeypatch, prepare, Machine.sync, recover)

    assert replaced, "no kill fell between the clear and the save of its removal"


def test_r5_f2_an_apply_killed_after_any_write_never_clears_preferences_saved_since(
    tmp_path, monkeypatch
) -> None:
    """The owner's action, killed and pressed again, does not clear them either."""

    def prepare(machine: Machine) -> LocalItem:
        document = machine.memory.save(PREFERENCES)
        saved = [document, *machine.memory.facts(BRAKE)]
        machine.sync()
        machine.sync()
        for entry in saved:
            machine.bff.user_deletes(NAMESPACE, entry.item.text)
        assert machine.sync().removals_held == len(saved)
        return document

    def apply(machine: Machine) -> None:
        state = machine.state()
        asyncio.run(engine.apply_held_removals(machine.memory, state, state.held_id()))

    def recover(machine: Machine) -> None:
        # The owner confirms what is still held before any round ran, then again.
        for _ in range(2):
            if machine.state().held_batch is not None:
                apply(machine)
            machine.sync()

    replaced = _killed_at_every_step(tmp_path, monkeypatch, prepare, apply, recover)

    assert replaced, "no kill fell between the clear and the save of its removal"


def test_r5_f2_a_held_document_cleared_before_a_kill_leaves_the_batch_at_the_next_round(
    tmp_path,
) -> None:
    """The new preferences are sent as a new memory without waiting for the owner."""
    machine = Machine(FakeBff(), tmp_path)
    machine.memory = Stores()
    document = machine.memory.save(PREFERENCES)
    saved = [document, *machine.memory.facts(BRAKE)]
    machine.sync()
    machine.sync()
    for entry in saved:
        machine.bff.user_deletes(NAMESPACE, entry.item.text)
    assert machine.sync().removals_held == len(saved)
    # What an apply killed right after the clear leaves: the digest it was about to
    # clear is on disk, the document is empty, and the owner then saves new text.
    state = machine.state()
    row = state.for_local(document.local_id)
    state.put(replace(row, clearing=row.local_fp))
    state.save()
    machine.memory.save(REPLACEMENT)

    result = machine.sync()

    assert result.removed_here == 0 and result.pushed == 1
    assert REPLACEMENT.text in machine.memory.texts()
    assert machine.bff.contents(NAMESPACE) == [REPLACEMENT.text]
    after = machine.state()
    assert after.get(row.record_id).status == sync_state.DEAD
    assert len(after.held_rows()) == BRAKE, "the other members are still held"


# ── the rule, over interleavings ─────────────────────────────────────────────


class Rule:
    """Checks every local delete against the rule the state module states."""

    def __init__(self, crew: Crew) -> None:
        self.crew = crew
        #: ``("round", sent)``, ``("apply", id, member record ids)`` or ``None``.
        self.during: tuple | None = None
        self.deleted_this_round = 0
        crew.memory.before_delete = self.check

    def check(self, entry: LocalItem) -> None:
        assert self.during is not None, "only a round or the owner's apply deletes here"
        disk = self.crew.state()
        row = disk.for_local(entry.local_id)
        assert row is not None and row.pending_removal, "no removal is noted for this item"
        if self.during[0] == "apply":
            _apply, confirmed, members = self.during
            assert row.record_id in members, "not in the batch the owner confirmed"
            assert confirmed and disk.held_batch is not None
            return
        assert disk.listing_check is None, "a round deleted on part of a listing"
        # (a) and (c) alike: what is pending on disk, held or not, is below the
        # brake in the brake's own numbers, and so is what this round deleted.
        pending = disk.pending_removals()
        here = sum(
            1
            for member in pending
            if (item := self.crew.memory.held.get(member.local_id)) and not item.vacant
        )
        sent = len(disk.live_rows()) + len(pending)
        assert here < 20 or here * 2 <= sent, "a round deleted for a batch over the brake"
        self.deleted_this_round += 1
        assert self.deleted_this_round < 20 or self.deleted_this_round * 2 <= self.during[1]

    def round(self) -> None:
        disk = self.crew.state()
        self.during = ("round", len(disk.live_rows()) + len(disk.pending_removals()))
        self.deleted_this_round = 0

    def apply(self, batch: str) -> bool:
        """Whether *batch* is the held batch now, so the apply may delete its members."""
        disk = self.crew.state()
        current = bool(batch) and batch == disk.held_id()
        members = {row.record_id for row in disk.held_rows()} if current else set()
        self.during = ("apply", current, members)
        return current

    def after(self) -> None:
        self.during = None
        disk = self.crew.state()  # every state a kill leaves can be read
        shown = service.held()
        assert shown["removals"] == len(disk.held_rows()) and shown["batch"] == disk.held_id()
        assert (disk.held_batch is None) == (not disk.held_rows())


def _interleave(
    crew: Crew, rule: Rule, kill: Kill, monkeypatch, rng: random.Random, steps: int
) -> list[str]:
    """Run *steps* seeded operations; returns their names for a failure message."""
    remote, memory = crew.account, crew.memory
    shown = ""
    learned = 0
    done: list[str] = []
    listed = CloudMemory.list_changes

    def maybe_killed(action) -> None:
        kill.run(rng.choice([None, None, 1, 2, 3, 4, 5, 6, 9, 14]), action)

    def a_round() -> None:
        rule.round()
        maybe_killed(crew.round)

    def hostile_round() -> None:
        async def everything_removed(client, cursor):
            listing = await listed(client, cursor)
            return Listing((), tuple(crew.state().rows), listing.cursor)

        with monkeypatch.context() as patch:
            patch.setattr(CloudMemory, "list_changes", everything_removed)
            a_round()

    def erase_step() -> None:
        maybe_killed(remote.step)

    def files_delete() -> None:
        live = list(remote.bff.live(remote.namespace))
        for rid in rng.sample(live, min(len(live), rng.choice([1, 2, 12, 25]))):
            remote.bff.records[remote.namespace][rid]["retired"] = True
            remote.bff.log[remote.namespace].append(("remove", rid))

    def lose_cursor() -> None:
        cursor = crew.state().cursor
        if cursor:
            remote.bff.pruned.add(cursor)

    def read() -> None:
        nonlocal shown
        shown = service.held()["batch"]

    def apply_shown() -> None:
        before = len(memory.deleted)
        current = rule.apply(shown)

        def press() -> None:
            try:
                crew.apply(shown)
            except service.HeldRemovalsChanged:
                assert not current, "the id on screen was the held batch and was refused"
            else:
                assert current, "an id that is not the held batch was applied"

        maybe_killed(press)
        if not current:
            assert len(memory.deleted) == before

    def learn() -> None:
        nonlocal learned
        learned += 1
        memory.save(
            NewItem(kind="fact", text=f"later value {learned}", title=f"user.later{learned}")
        )

    def forget() -> None:
        facts = [e for e in memory.held.values() if e.item.kind == "fact"]
        if facts:
            memory.forget(rng.choice(facts))

    def rewrite_preferences() -> None:
        memory.save(
            NewItem(kind="document", text=f"# Preferences\n\n- {learned}.\n", title="preferences")
        )

    operations = {
        a_round: 8,
        hostile_round: 2,
        erase_step: 2,
        files_delete: 4,
        lose_cursor: 1,
        read: 3,
        apply_shown: 3,
        learn: 2,
        forget: 1,
        rewrite_preferences: 1,
        lambda: turn_sync_setting(remote.home, False): 1,
        lambda: turn_sync_setting(remote.home, True): 2,
    }
    for _ in range(steps):
        (operation,) = rng.choices(list(operations), weights=list(operations.values()))
        done.append(getattr(operation, "__name__", "sync setting"))
        operation()
        rule.after()
    return done


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("sent", [BRAKE - 8, BRAKE + 14])
def test_no_interleaving_deletes_an_item_outside_the_rule(
    account, monkeypatch, seed, sent  # noqa: F811
) -> None:
    """Rounds, erase steps, kills, stale applies and wrong listings, in a seeded order.

    *sent* below the brake's minimum is the path where removals apply at the next
    round; above it, a wrong listing and an erase are held.
    """
    rng = random.Random(seed * 1000 + sent)
    # Small bounds, so one run meets listings checked in parts and erases of many steps.
    monkeypatch.setattr(engine, "MAX_LIVE_CHECKS_PER_PASS", 6)
    monkeypatch.setattr(engine, "SAVE_EVERY", 3)
    monkeypatch.setattr(erase, "STEP_DELETES", 7)
    kill = Kill(monkeypatch)
    crew = Crew(account, monkeypatch, kill)
    crew.memory.save(PREFERENCES)
    crew.synced(sent)

    rule = Rule(crew)

    done = _interleave(crew, rule, kill, monkeypatch, rng, steps=40)

    # Whatever happened, the owner still sees what is held and can act on it.
    turn_sync_setting(account.home, False)
    held = service.held()
    state = crew.state()
    assert held["removals"] == len(state.held_rows()), done
    if held["removals"]:
        before = len(crew.memory.held)
        members = {row.local_id for row in state.held_rows()}
        assert rule.apply(held["batch"]), done
        applied = crew.apply(held["batch"])
        gone = {entry.local_id for entry in crew.memory.deleted[-applied:]} if applied else set()
        assert gone <= members and len(crew.memory.held) >= before - applied, done


def test_a_listing_that_names_every_record_removed_deletes_nothing_until_the_owner_confirms(
    crew, monkeypatch
) -> None:
    saved = crew.synced(BRAKE + 14)
    listed = CloudMemory.list_changes

    async def everything_removed(client, cursor):
        listing = await listed(client, cursor)
        return Listing((), tuple(crew.state().rows), listing.cursor)

    with monkeypatch.context() as patch:
        patch.setattr(CloudMemory, "list_changes", everything_removed)
        wrong = crew.passed()
    assert wrong["removed_here"] == 0 and wrong["removals_held"] == len(saved)

    for _ in range(3):
        later = crew.passed()
        assert later["removed_here"] == 0 and later["pushed"] == 0
    assert len(crew.memory.held) == len(saved) and crew.memory.deleted == []
    assert len(crew.account.bff.live(crew.account.namespace)) == len(saved), "nothing is resent"


def test_an_erase_of_fewer_than_twenty_is_not_held_and_the_next_round_deletes_them(crew) -> None:
    count = BRAKE - 1
    crew.synced(count)

    assert crew.account.step()["state"] == erase.DONE
    assert crew.state().held_batch is None and service.held()["removals"] == 0
    result = crew.passed()

    assert result["removed_here"] == count and result["removals_held"] == 0
    assert crew.memory.held == {}


def test_every_way_the_state_changes_a_held_batch_is_one_write_that_loads_again(tmp_path) -> None:
    """Rows and batch are one file: no write leaves one without the other."""
    state = sync_state.load(tmp_path / "state.json")
    for n in range(3):
        state.put(sync_state.Row(f"r{n}", sync_state.LIVE, local_id=f"global|fact:{n}"))
    state.defer_removal("r0")
    state.defer_removal("r1")
    state.save()
    assert sync_state.load(state.path).held_id() == "", "pending is not held"

    state.hold(sync_state.SOURCE_LISTING, 10.0)
    state.save()
    held = sync_state.load(state.path)
    first = held.held_id()
    assert first and [row.record_id for row in held.held_rows()] == ["r0", "r1"]
    assert (held.held_batch.created_at, held.held_batch.source) == (10.0, "listing")

    held.defer_removal("r2")  # noted while held: a member at once
    held.save()
    joined = sync_state.load(state.path)
    assert len(joined.held_rows()) == 3 and joined.held_id() not in ("", first)

    joined.release_removal("r2")
    joined.settle_removal("r1")
    assert joined.held_id() not in ("", first) and len(joined.held_rows()) == 1
    joined.settle_removal("r0")
    joined.save()
    assert sync_state.load(state.path).held_batch is None, "its last member left"


@pytest.mark.parametrize(
    "tamper",
    [
        lambda body: body["held_batch"].update(record_ids=["r0"]),
        lambda body: body["held_batch"].update(record_ids=["r0", "r1", "r2"]),
        lambda body: body["held_batch"].update(source="a pass"),
        lambda body: body["held_batch"].pop("created_at"),
        lambda body: body.update(held_batch=[]),
    ],
)
def test_a_state_whose_batch_and_rows_disagree_is_refused_not_read(tmp_path, tamper) -> None:
    state = sync_state.load(tmp_path / "state.json")
    for n in range(3):
        state.put(sync_state.Row(f"r{n}", sync_state.LIVE, local_id=f"global|fact:{n}"))
    state.defer_removal("r0")
    state.defer_removal("r1")
    state.hold(sync_state.SOURCE_LISTING, 10.0)
    state.save()
    body = json.loads(state.path.read_text(encoding="utf-8"))
    tamper(body)
    state.path.write_text(json.dumps(body), encoding="utf-8")

    with pytest.raises(ValueError, match="held batch"):
        sync_state.load(state.path)
