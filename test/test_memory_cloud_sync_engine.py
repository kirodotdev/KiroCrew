"""Memory cloud sync, one pass at a time: an instance's memory goes up, the person's deletions come down.

Each test runs passes of ``memory_cloud_sync.engine.sync_instance`` for one instance
against a fake account (``memory_cloud_sync_helpers.FakeBff``) and reads what the
account and the instance hold afterwards. A pass must make the account hold what the
instance holds, delete here only what the person deleted there, never bring anything
else down, and never delete or bring back a memory on its own.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from member_memory_helpers import env  # noqa: F401 -- fixture with real V1 and V2 databases
from memory_cloud_sync_helpers import (  # noqa: F401 -- fake_rows is a fixture
    FakeBff,
    FakeInstance,
    bff_error,
    fake_rows,
)

from kiro_crew.memory_cloud_sync import engine, records
from kiro_crew.memory_cloud_sync import state as sync_state
from kiro_crew.memory_cloud_sync.cloud import CloudError, CloudMemory, Listing
from kiro_crew.memory_cloud_sync.local import InstanceLocal, LocalItem, StoreLocal
from kiro_crew.memory_provider.contract import (
    MemoryItem,
    NewItem,
    ProviderScope,
    ProviderUnavailable,
)

NAMESPACE = "CREW-" + "a" * 32

#: The short items saved here are not whole native rows (see the fixture).
pytestmark = pytest.mark.usefixtures("fake_rows")


async def _no_sleep(_secs: float) -> None:
    return None


class Machine:
    """One Crew instance: its memory and the sync state it keeps on disk."""

    def __init__(self, bff: FakeBff, tmp_path) -> None:
        self.memory = FakeInstance()
        self.bff = bff
        self.path = tmp_path / f"{NAMESPACE}.json"

    def sync(self, **options) -> engine.PassResult:
        state = sync_state.load(self.path)
        return asyncio.run(
            engine.sync_instance(
                self.memory, CloudMemory(NAMESPACE, self.bff), state, sleep=_no_sleep, **options
            )
        )

    def state(self) -> sync_state.SyncState:
        return sync_state.load(self.path)

    def lose_state(self) -> None:
        self.path.unlink()


@pytest.fixture
def bff() -> FakeBff:
    return FakeBff()


@pytest.fixture
def a(bff, tmp_path) -> Machine:
    return Machine(bff, tmp_path)


LESSON = NewItem(kind="rule", text="Run the linter before every push.")
FACT = NewItem(kind="fact", text="Pacific time", title="user.timezone")
EPISODE = NewItem(
    kind="episode",
    text="Moved the billing job to the nightly queue.",
    # What the store reader adds for an episode it can prove is still recalled.
    meta={"crew.record_meta": '{"status":"active","valid_from":"","valid_until":""}'},
)
MEMBER = "member:mate"


def _writes(bff: FakeBff) -> list[tuple[str, str]]:
    return [call for call in bff.calls if call[0] in ("PutMemory", "DeleteMemory")]


def test_everything_the_instance_holds_is_in_its_namespace_after_a_pass(a, bff) -> None:
    a.memory.save(LESSON)
    a.memory.save(FACT, value='"Pacific time"')
    a.memory.save(EPISODE, MEMBER)

    result = a.sync()

    assert result.pushed == 3 and result.items == 3
    assert bff.contents(NAMESPACE) == a.memory.texts()
    assert sorted(bff.records) == [NAMESPACE], "nothing goes to another namespace"


def test_each_record_names_its_store_its_local_id_and_its_stored_value(a, bff) -> None:
    fact = a.memory.save(FACT, MEMBER, value='"Pacific time"')
    a.sync()

    (entry,) = bff.live(NAMESPACE).values()

    assert entry["metadata"]["crew.store"] == MEMBER
    assert entry["metadata"]["crew.id"] == fact.item.id == "fact:user.timezone"
    assert entry["metadata"]["crew.kind"] == "fact"
    assert entry["metadata"]["crew.value"] == '"Pacific time"'
    assert entry["metadata"]["crew.created_at"].startswith("1970-01-24T")
    assert entry["title"] == "user.timezone"


def test_the_same_key_in_two_stores_is_two_records(a, bff) -> None:
    a.memory.save(FACT, "global")
    a.memory.save(FACT, MEMBER)

    a.sync()

    stores = sorted(e["metadata"]["crew.store"] for e in bff.live(NAMESPACE).values())
    assert stores == ["global", MEMBER]


def test_a_second_pass_with_nothing_new_writes_nothing(a, bff) -> None:
    for item in (LESSON, FACT, EPISODE):
        a.memory.save(item)
    a.sync()
    bff.calls.clear()

    again = a.sync()

    assert _writes(bff) == [] and again.pushed == again.pushed_removed == again.removed_here == 0


def test_a_local_change_updates_the_same_record(a, bff) -> None:
    a.memory.save(FACT, value='"Pacific time"')
    a.sync()
    a.memory.save(
        NewItem(kind="fact", text="Eastern time", title="user.timezone"), value='"Eastern time"'
    )

    result = a.sync()

    assert result.pushed == 1 and bff.contents(NAMESPACE) == ["Eastern time"]
    (entry,) = bff.live(NAMESPACE).values()
    assert entry["revision"] == 2 and entry["metadata"]["crew.value"] == '"Eastern time"'


def test_a_change_of_the_stored_value_alone_is_sent(a, bff) -> None:
    a.memory.save(LESSON, value='{"rule": "Run the linter before every push."}')
    a.sync()
    a.memory.save(
        LESSON, value='{"rule": "Run the linter before every push.", "trigger": "git push"}'
    )

    assert a.sync().pushed == 1


def test_an_item_crew_removes_itself_is_removed_from_the_account(a, bff) -> None:
    lesson = a.memory.save(LESSON)
    a.memory.save(FACT)
    a.sync()
    a.memory.forget(lesson)

    result = a.sync()

    assert result.pushed_removed == 1 and bff.contents(NAMESPACE) == [FACT.text]


def test_one_stores_tombstone_does_not_delete_another_stores_unlisted_item(a, bff) -> None:
    global_item = a.memory.save(FACT)
    member_item = a.memory.save(FACT, MEMBER)
    a.sync()
    member_record = a.state().for_local(member_item.local_id).record_id
    a.memory.forget(global_item)
    # No tombstone: a filtered or partial listing can omit a live item.
    del a.memory.held[member_item.local_id]

    assert a.sync().pushed_removed == 1
    assert set(bff.live(NAMESPACE)) == {member_record}
    a.memory.held[member_item.local_id] = member_item
    assert a.sync().pushed == 0
    assert a.state().for_local(member_item.local_id).record_id == member_record


def test_an_excluded_stores_local_delete_waits_for_its_tombstone_to_be_read(a, bff) -> None:
    fact = a.memory.save(FACT, MEMBER)
    a.sync()
    a.memory.excluded.add(MEMBER)
    a.memory.forget(fact)

    assert a.sync().pushed_removed == 0 and bff.contents(NAMESPACE) == [FACT.text]
    a.memory.excluded.clear()
    assert a.sync().pushed_removed == 1 and bff.contents(NAMESPACE) == []


@pytest.mark.parametrize("prune_cursor", [False, True])
def test_cloud_removal_waits_for_the_excluded_store_without_blocking_the_cursor(
    a, bff, prune_cursor
) -> None:
    fact = a.memory.save(FACT, MEMBER)
    a.sync()
    a.sync()
    cursor = a.state().cursor
    if prune_cursor:
        bff.pruned.add(cursor)
    a.memory.excluded.add(MEMBER)
    removed = bff.user_deletes(NAMESPACE, FACT.text)
    a.memory.save(LESSON)
    removal_cursor = f"v{len(bff.log[NAMESPACE])}"

    held = a.sync()
    assert held.full_listing == prune_cursor and held.pushed == 1 and held.removed_here == 0
    assert a.state().cursor == removal_cursor
    assert a.state().for_local(fact.local_id).record_id == removed
    assert a.memory.texts(MEMBER) == [FACT.text]
    bff.calls.clear()
    a.sync()
    assert ("GetMemory", removed) not in bff.calls and not _writes(bff)

    a.memory.save(NewItem(kind="fact", title=FACT.title, text="Changed while hidden"), MEMBER)
    a.memory.excluded.clear()
    assert a.sync().removed_here == 1
    assert a.sync().pushed == 0 and not _writes(bff)
    assert a.memory.texts(MEMBER) == [] and bff.contents(NAMESPACE) == [LESSON.text]


def test_deferred_removal_finishes_on_a_local_tombstone_without_an_outbound_delete(a, bff) -> None:
    fact = a.memory.save(FACT, MEMBER)
    a.sync()
    a.memory.excluded.add(MEMBER)
    bff.user_deletes(NAMESPACE, FACT.text)
    a.sync()
    a.memory.forget(fact)
    a.memory.excluded.clear()
    bff.calls.clear()

    a.sync()
    assert a.state().for_local(fact.local_id) is None and not _writes(bff)
    # Now this is a new save, rather than a stale item returning from an excluded store.
    a.memory.save(FACT, MEMBER)
    assert a.sync().pushed == 1


@pytest.mark.parametrize("failure", ["not_ready", "locked"])
def test_an_unreadable_index_aborts_before_consuming_a_cloud_removal(
    a, bff, monkeypatch, failure
) -> None:
    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.context import ContextBuilder

    a.memory.save(FACT, MEMBER)
    a.sync()
    a.sync()
    cursor = a.state().cursor
    bff.user_deletes(NAMESPACE, FACT.text)
    bff.calls.clear()

    def locked(*_args):
        raise sqlite3.OperationalError("database is locked")

    vectors = (
        SimpleNamespace(algorithm_version="v2", _fetch_all_locked=locked)
        if failure == "locked"
        else None
    )
    monkeypatch.setattr(
        ContextBuilder, "get_memory_for", lambda **_: SimpleNamespace(vector_store=vectors)
    )
    with monkeypatch.context() as patch:
        patch.setattr(a, "memory", InstanceLocal([StoreLocal("member-mate", MEMBER)]))
        with pytest.raises(ProviderUnavailable):
            a.sync()
    assert a.state().cursor == cursor and not bff.calls
    assert a.sync().removed_here == 1 and not _writes(bff)


def test_real_tombstones_are_store_scoped(env, monkeypatch) -> None:  # noqa: F811
    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory_provider.builtin import BUILTIN

    monkeypatch.setattr(
        ContextBuilder,
        "get_memory_for",
        lambda memory_store=None: SimpleNamespace(vector_store=env.tiers[memory_store or ""]),
    )
    stores = [StoreLocal("", "global"), StoreLocal("member-alice", "member:alice", "alice")]
    local = InstanceLocal(stores)
    missing = set()
    expected = set()
    for store in stores:
        scope = ProviderScope(store.store or "default", None, "persistent", "test")
        for item in (FACT, EPISODE):
            saved = BUILTIN.blocking_put(scope, item, "k")
            assert saved.outcome == "inserted"
            local_id = f"{store.label}|{saved.id}"
            missing.add(local_id)
            if store.label == "global" or item.kind == "episode":
                assert BUILTIN.blocking_delete(scope, saved.id).outcome == "deleted"
                expected.add(local_id)
        for unsupported in (
            "doc:preferences",
            "doc:history.2026-01-01",
            "lesson:jsonl.other",
            "unknown:user.timezone",
        ):
            missing.add(f"{store.label}|{unsupported}")
    missing.update(("global|fact:user.never_saved", "member:bob|fact:user.timezone"))

    assert asyncio.run(local.confirmed_deletions(missing)) == expected


def test_a_memory_the_person_deletes_in_files_is_deleted_here(a, bff) -> None:
    a.memory.save(LESSON)
    a.memory.save(FACT)
    a.sync()
    bff.user_deletes(NAMESPACE, FACT.text)

    result = a.sync()
    after = a.sync()

    assert result.removed_here == 1 and a.memory.texts() == [LESSON.text]
    assert after.pushed == 0 and bff.contents(NAMESPACE) == [LESSON.text], "it is not sent back"


def test_the_persons_delete_wins_over_a_local_change_made_meanwhile(a, bff) -> None:
    a.memory.save(FACT)
    a.sync()
    bff.user_deletes(NAMESPACE, FACT.text)
    a.memory.save(NewItem(kind="fact", text="Eastern time", title="user.timezone"))

    result = a.sync()

    assert result.removed_here == 1 and result.pushed == 0
    assert a.memory.texts() == [] and bff.contents(NAMESPACE) == []


def test_a_delete_made_while_the_cursor_was_lost_is_still_applied(a, bff) -> None:
    a.memory.save(LESSON)
    a.memory.save(FACT)
    a.sync()
    a.sync()
    bff.pruned.add(a.state().cursor)
    bff.user_deletes(NAMESPACE, FACT.text)

    result = a.sync()

    # A listing from the start names no removal: the sent record it does not name is
    # asked for by id, and the cloud answers it deleted.
    assert result.full_listing and result.removed_here == 1
    assert a.memory.texts() == [LESSON.text] and bff.contents(NAMESPACE) == [LESSON.text]
    assert a.state().cursor is not None


def test_a_record_a_listing_from_the_start_does_not_name_yet_is_not_read_as_deleted(
    a, bff, monkeypatch
) -> None:
    a.memory.save(LESSON)
    a.sync()
    # The listing lags the write: it names nothing yet, and the record is live.
    lagging = bff.__call__

    async def call(operation, payload):
        answer = await lagging(operation, payload)
        if operation == "ListMemoryChanges":
            answer["changes"] = []
        return answer

    state = a.state()
    result = asyncio.run(
        engine.sync_instance(a.memory, CloudMemory(NAMESPACE, call), state, sleep=_no_sleep)
    )

    assert result.removed_here == 0 and a.memory.texts() == [LESSON.text]


def test_the_cursor_waits_until_every_unlisted_record_was_asked_for(a, bff, monkeypatch) -> None:
    for n in range(5):
        a.memory.save(NewItem(kind="fact", text=f"value {n}", title=f"user.fact{n}"))
    a.sync()
    for n in range(5):
        bff.user_deletes(NAMESPACE, f"value {n}")
    monkeypatch.setattr(engine, "MAX_LIVE_CHECKS_PER_PASS", 3)

    first = a.sync()
    second = a.sync()

    assert (first.removed_here, second.removed_here) == (0, 5)
    assert a.memory.texts() == [] and a.state().cursor is not None


@pytest.mark.parametrize("removed", [3, 7])
def test_lagging_full_listing_checks_each_id_once_before_deciding(a, bff, monkeypatch, removed):
    saved = _facts(a, 12)
    a.sync()
    a.sync()
    state = a.state()
    bff.pruned.add(state.cursor)
    # Every row is unlisted, including a live prefix longer than the check budget.
    ordered = sorted(saved, key=lambda item: state.for_local(item.local_id).record_id)
    for entry in ordered[-removed:]:
        bff.user_deletes(NAMESPACE, entry.item.text)
    target_cursor = f"v{len(bff.log[NAMESPACE])}"
    original = CloudMemory.list_changes

    async def lagging(client, cursor):
        listing = await original(client, cursor)
        return listing if cursor is not None else Listing((), listing.removed, listing.cursor)

    monkeypatch.setattr(CloudMemory, "list_changes", lagging)
    monkeypatch.setattr(engine, "MAX_LIVE_CHECKS_PER_PASS", 2)
    monkeypatch.setattr(engine, "MASS_DELETE_MIN", 4)
    checked = []
    for turn in range(6):
        if turn == 1:
            # A deletion after the saved listing must still reach the next delta.
            bff.user_deletes(NAMESPACE, ordered[0].item.text)
        bff.calls.clear()
        result = a.sync()  # reload state from disk every time
        chunk = [rid for op, rid in bff.calls if op == "GetMemory"]
        assert len(chunk) == 2 and not set(chunk).intersection(checked)
        checked.extend(chunk)
        if turn < 5:
            assert result.removed_here == 0 and len(a.memory.held) == len(saved)
            assert a.state().cursor == state.cursor
    assert a.state().cursor == target_cursor
    if removed == 7:
        assert result.removed_here == 0 and result.removals_held == removed
        assert a.sync().removals_held == removed + 1
    else:
        assert result.removed_here == removed and result.removals_held == 0
        assert a.sync().removed_here == 1


def test_interrupted_check_resumes_at_the_unanswered_id(a, bff, monkeypatch):
    saved = _facts(a, 4)
    a.sync()
    for entry in saved:
        bff.user_deletes(NAMESPACE, entry.item.text)
    calls = []
    original = CloudMemory.is_live

    async def interrupted(client, rid):
        calls.append(rid)
        if len(calls) == 3:
            raise CloudError("GetMemory", "unavailable")
        return await original(client, rid)

    monkeypatch.setattr(CloudMemory, "is_live", interrupted)
    with pytest.raises(CloudError):
        a.sync()
    assert _pending_removals(a) == 2 and len(a.memory.held) == 4
    assert a.sync().removed_here == 4
    assert len(calls) == 5 and calls[2] == calls[3] and len(set(calls)) == 4


def test_nothing_the_account_holds_is_ever_brought_down(a, bff) -> None:
    a.memory.save(LESSON)
    a.sync()
    # A record this instance never sent appears in its namespace.
    asyncio.run(
        bff(
            "PutMemory",
            {
                "namespace": NAMESPACE,
                "clientToken": "crew-" + "0" * 40 + "-0",
                "content": "Written elsewhere.",
                "metadata": {"crew.sync": "1", "crew.kind": "fact", "crew.store": "global"},
            },
        )
    )

    result = a.sync()

    assert a.memory.texts() == [LESSON.text] and result.pushed_removed == 0
    assert "Written elsewhere." in bff.contents(NAMESPACE), "and it is not deleted either"


def test_an_item_saved_again_after_crew_removed_it_goes_out_as_the_next_generation(a, bff) -> None:
    fact = a.memory.save(FACT)
    a.sync()
    a.memory.forget(fact)
    a.sync()
    a.memory.save(FACT)

    result = a.sync()

    assert result.pushed == 1 and bff.contents(NAMESPACE) == [FACT.text]
    assert [records.generation_of(rid) for rid in bff.live(NAMESPACE)] == [1]


def test_a_memory_learned_again_after_the_person_deleted_it_is_sent_again(a, bff) -> None:
    a.memory.save(FACT)
    a.sync()
    bff.user_deletes(NAMESPACE, FACT.text)
    a.sync()
    a.memory.save(FACT)

    result = a.sync()

    assert result.pushed == 1 and bff.contents(NAMESPACE) == a.memory.texts() == [FACT.text]


def test_after_the_state_is_lost_the_same_records_are_written_not_new_ones(a, bff) -> None:
    for item in (LESSON, FACT, EPISODE):
        a.memory.save(item)
    a.sync()
    before = set(bff.live(NAMESPACE))
    a.lose_state()

    result = a.sync()

    assert result.pushed == 3 and set(bff.live(NAMESPACE)) == before
    assert a.sync().pushed == 0


def test_a_deleted_record_the_lost_state_no_longer_explains_is_not_sent_or_deleted(a, bff) -> None:
    a.memory.save(FACT)
    a.sync()
    bff.user_deletes(NAMESPACE, FACT.text)
    a.lose_state()

    result = a.sync()
    again = a.sync()

    # The person's delete or an old one of Crew's own: the pass cannot tell, so the
    # memory is neither brought back in the account nor deleted here.
    assert result.held == {"deleted_in_cloud": 1} and again.held == {}
    assert result.pushed == again.pushed == 0 and result.removed_here == 0
    assert bff.contents(NAMESPACE) == [] and a.memory.texts() == [FACT.text]


def test_a_write_that_collides_with_another_is_sent_again_on_the_next_pass(a, bff) -> None:
    a.memory.save(FACT)
    a.sync()
    a.memory.save(NewItem(kind="fact", text="Eastern time", title="user.timezone"))
    bff.fail_next["PutMemory"] = bff_error(409, "ConflictException")

    collided = a.sync()
    retried = a.sync()

    assert collided.pushed == 0 and retried.pushed == 1
    assert a.memory.texts() == ["Eastern time"], "a live record is not read as deleted"
    assert bff.contents(NAMESPACE) == ["Eastern time"]


def test_a_delete_the_store_refuses_keeps_the_item_and_does_not_send_it_again(a, bff) -> None:
    a.memory.save(NewItem(kind="document", text="# Preferences\n", title="preferences"))
    a.sync()
    bff.user_deletes(NAMESPACE, "# Preferences\n")
    a.memory.keep_all = True

    refused = a.sync()
    again = a.sync()

    assert refused.removed_here == 0 and a.memory.texts() == ["# Preferences\n"]
    assert refused.pushed == again.pushed == 0 and bff.contents(NAMESPACE) == []


def _emptied(a, entry) -> None:
    """The store still holds the document *entry* was, with nothing saved in it."""
    blank = MemoryItem(id=entry.item.id, kind=entry.item.kind, text="")
    a.memory.held[entry.local_id] = LocalItem(entry.store, blank, vacant=True)


def test_a_vacant_document_is_never_sent_and_is_no_proof_of_a_deletion(a, bff) -> None:
    document = NewItem(kind="document", text="# Preferences\n\n- Tabs.\n", title="preferences")
    entry = a.memory.save(document)
    a.sync()
    _emptied(a, entry)
    bff.calls.clear()

    emptied = a.sync()

    assert (emptied.items, emptied.pushed, emptied.pushed_removed) == (0, 0, 0)
    assert _writes(bff) == [] and bff.contents(NAMESPACE) == [document.text]


def test_a_removal_listed_for_a_vacant_document_is_settled_and_spares_text_saved_afterwards(
    a, bff
) -> None:
    document = NewItem(kind="document", text="# Preferences\n\n- Tabs.\n", title="preferences")
    entry = a.memory.save(document)
    a.sync()
    _emptied(a, entry)
    removed = bff.user_deletes(NAMESPACE, document.text)

    settled = a.sync()
    rewritten = a.memory.save(NewItem(kind="document", text="# Spaces\n", title="preferences"))
    sent = a.sync()

    assert settled.removed_here == 0 and a.state().get(removed).status == sync_state.DEAD
    assert (sent.removed_here, sent.pushed) == (0, 1)
    assert a.memory.texts() == ["# Spaces\n"] == bff.contents(NAMESPACE)
    assert a.state().for_local(rewritten.local_id).generation == 1


def test_a_put_conflict_defers_a_refused_local_delete_instead_of_minting_a_new_id(
    a, bff, monkeypatch
) -> None:
    a.memory.save(FACT)
    a.sync()
    a.sync()
    removed = bff.user_deletes(NAMESPACE, FACT.text)
    a.memory.save(NewItem(kind="fact", title=FACT.title, text="Changed here"))
    a.memory.keep_all = True

    # The put sees the retired ID before the changes feed reports its removal.
    async def lagging_listing(_self, cursor):
        return Listing((), (), cursor)

    with monkeypatch.context() as patch:
        patch.setattr(CloudMemory, "list_changes", lagging_listing)
        first = a.sync()
        assert first.removed_here == 0 and ("GetMemory", removed) in bff.calls
        bff.calls.clear()
        assert a.sync().pushed == 0 and not _writes(bff)
    a.memory.keep_all = False
    assert a.sync().removed_here == 1 and not _writes(bff)
    assert not a.memory.texts() and not bff.live(NAMESPACE)


def test_an_instance_that_lost_most_of_its_items_does_not_delete_them_from_the_account(
    a, bff
) -> None:
    saved = [
        a.memory.save(NewItem(kind="fact", text=f"value {n}", title=f"user.fact{n}"))
        for n in range(engine.MASS_DELETE_MIN + 2)
    ]
    a.sync()
    for entry in saved[1:]:
        a.memory.forget(entry)

    result = a.sync()

    assert result.deletions_held == engine.MASS_DELETE_MIN + 1 and result.pushed_removed == 0
    assert len(bff.live(NAMESPACE)) == engine.MASS_DELETE_MIN + 2


def test_a_few_removals_among_many_items_are_sent(a, bff) -> None:
    saved = [
        a.memory.save(NewItem(kind="fact", text=f"value {n}", title=f"user.fact{n}"))
        for n in range(engine.MASS_DELETE_MIN * 3)
    ]
    a.sync()
    for entry in saved[: engine.MASS_DELETE_MIN]:
        a.memory.forget(entry)

    result = a.sync()

    assert result.pushed_removed == engine.MASS_DELETE_MIN and result.deletions_held == 0


def _facts(a, count: int) -> list[LocalItem]:
    return [
        a.memory.save(NewItem(kind="fact", text=f"value {n}", title=f"user.fact{n}"))
        for n in range(count)
    ]


def _pending_removals(a) -> int:
    return len(a.state().pending_removals())


def test_a_few_removals_the_account_lists_among_many_items_are_applied_here(a, bff) -> None:
    saved = _facts(a, engine.MASS_DELETE_MIN * 3)
    a.sync()
    for entry in saved[: engine.MASS_DELETE_MIN]:
        bff.user_deletes(NAMESPACE, entry.item.text)

    result = a.sync()

    assert result.removed_here == engine.MASS_DELETE_MIN and result.removals_held == 0
    assert len(a.memory.held) == engine.MASS_DELETE_MIN * 2 and _pending_removals(a) == 0


def test_removals_that_are_most_of_what_was_sent_are_held_and_delete_nothing_here(a, bff) -> None:
    """A wrong or hostile listing names nearly every record removed: the stores stay whole."""
    total = engine.MASS_DELETE_MIN + 2
    saved = _facts(a, total)
    a.sync()
    for entry in saved[1:]:
        bff.user_deletes(NAMESPACE, entry.item.text)
    bff.calls.clear()

    first = a.sync()
    second = a.sync()

    for result in (first, second):
        assert result.removals_held == total - 1 and result.removed_here == 0
        assert result.pushed == 0 and result.pushed_removed == 0, "held items are not sent back"
    assert len(a.memory.held) == total, "nothing is deleted on this instance"
    assert _pending_removals(a) == total - 1, "each pairing is kept for a later pass"
    assert not _writes(bff)


def test_exactly_the_threshold_is_held_only_when_it_is_more_than_half(a, bff) -> None:
    saved = _facts(a, engine.MASS_DELETE_MIN * 2)
    a.sync()
    for entry in saved[: engine.MASS_DELETE_MIN]:
        bff.user_deletes(NAMESPACE, entry.item.text)

    # Twenty of forty is not more than half: the person's deletes apply.
    assert a.sync().removed_here == engine.MASS_DELETE_MIN
    for entry in saved[engine.MASS_DELETE_MIN :]:
        bff.user_deletes(NAMESPACE, entry.item.text)

    # Twenty of the twenty that are left is.
    held = a.sync()
    assert held.removals_held == engine.MASS_DELETE_MIN and held.removed_here == 0
    assert len(a.memory.held) == engine.MASS_DELETE_MIN


def test_an_emptied_account_is_held_while_the_listing_from_the_start_is_still_asked_about(
    a, bff, monkeypatch
) -> None:
    """A pass reports only confirmed removals and keeps the whole batch intact."""
    total = engine.MASS_DELETE_MIN * 3
    asked = engine.MASS_DELETE_MIN + 5
    saved = _facts(a, total)
    a.sync()
    a.sync()
    bff.pruned.add(a.state().cursor)
    for entry in saved:
        bff.user_deletes(NAMESPACE, entry.item.text)
    monkeypatch.setattr(engine, "MAX_LIVE_CHECKS_PER_PASS", asked)

    first = a.sync()

    # The removals found so far are under half of what was sent, and the records not
    # asked about yet may be removed as well: nothing is deleted on a partial answer.
    assert first.full_listing and first.removed_here == 0 and first.removals_held == asked
    assert len(a.memory.held) == total

    second = a.sync()
    third = a.sync()

    assert (second.removals_held, third.removals_held) == (asked * 2, total)
    assert second.removed_here == 0 and third.removed_here == 0
    assert len(a.memory.held) == total and _pending_removals(a) == total


def test_held_removals_apply_once_they_are_no_longer_most_of_what_was_sent(a, bff) -> None:
    total = engine.MASS_DELETE_MIN + 2
    saved = _facts(a, total)
    a.sync()
    for entry in saved[1:]:
        bff.user_deletes(NAMESPACE, entry.item.text)
    assert a.sync().removals_held == total - 1

    # The instance keeps learning: the held removals become the smaller part.
    for n in range(total):
        a.memory.save(NewItem(kind="fact", text=f"later {n}", title=f"user.later{n}"))
    growing = a.sync()
    assert growing.removals_held == total - 1 and growing.pushed == total
    held = a.state()
    members = {row.local_id for row in held.held_rows()}
    assert len(members) == total - 1

    released = a.sync()

    assert released.removed_here == total - 1 and released.removals_held == 0
    assert len(a.memory.held) == total + 1 and _pending_removals(a) == 0
    assert a.state().held_batch is None
    assert members.isdisjoint(a.memory.held), "exactly the batch that was held is applied"
    assert sorted(bff.contents(NAMESPACE)) == a.memory.texts()


def test_a_batch_that_grew_in_the_pass_that_would_release_it_is_judged_as_it_is_then(
    a, bff
) -> None:
    """The release is a judgment of the batch as that pass leaves it, not as it was."""
    total = engine.MASS_DELETE_MIN + 2
    saved = _facts(a, total)
    a.sync()
    for entry in saved[1:]:
        bff.user_deletes(NAMESPACE, entry.item.text)
    assert a.sync().removals_held == total - 1
    later = [
        a.memory.save(NewItem(kind="fact", text=f"later {n}", title=f"user.later{n}"))
        for n in range(total)
    ]
    assert a.sync().pushed == total
    # 21 held of 44 sent would be released by the next pass. That pass is also
    # listed 3 more removals: 24 of 44 is over the brake again.
    for entry in later[:3]:
        bff.user_deletes(NAMESPACE, entry.item.text)

    result = a.sync()

    assert result.removed_here == 0 and result.removals_held == total + 2
    assert len(a.memory.held) == total * 2 and len(a.state().held_rows()) == total + 2


def test_records_a_listing_names_that_this_instance_never_sent_release_nothing(
    a, bff, monkeypatch
) -> None:
    """What was sent is counted from this instance's own accepted writes, not a listing."""
    total = engine.MASS_DELETE_MIN + 2
    saved = _facts(a, total)
    a.sync()
    for entry in saved[1:]:
        bff.user_deletes(NAMESPACE, entry.item.text)
    assert a.sync().removals_held == total - 1
    rows = len(a.state().rows)
    listed = CloudMemory.list_changes
    invented = tuple(records.remote_id("global", f"fact:invented{n}", 0) for n in range(500))

    async def inflated(client, cursor):
        listing = await listed(client, cursor)
        return Listing(listing.written + invented, listing.removed, listing.cursor)

    monkeypatch.setattr(CloudMemory, "list_changes", inflated)
    for _ in range(2):
        result = a.sync()
        assert result.removed_here == 0 and result.removals_held == total - 1
    bff.pruned.add(a.state().cursor)
    from_the_start = a.sync()

    assert from_the_start.full_listing and from_the_start.removed_here == 0
    assert len(a.state().rows) == rows and len(a.state().held_rows()) == total - 1
    assert len(a.memory.held) == total


def test_a_removal_listed_while_a_batch_is_held_joins_it_and_renames_it(a, bff) -> None:
    """One delete in Kiro Files is not applied past a held batch: it is held with it."""
    total = engine.MASS_DELETE_MIN + 2
    saved = _facts(a, total)
    extra = a.memory.save(LESSON)
    a.sync()
    for entry in saved:
        bff.user_deletes(NAMESPACE, entry.item.text)
    assert a.sync().removals_held == total
    shown = a.state().held_id()
    bff.user_deletes(NAMESPACE, extra.item.text)

    result = a.sync()

    assert result.removed_here == 0 and result.removals_held == total + 1
    assert len(a.memory.held) == total + 1
    state = a.state()
    assert len(state.held_rows()) == total + 1 and state.held_id() not in ("", shown)
    assert state.held_batch.source == sync_state.SOURCE_LISTING


def test_a_held_record_a_listing_from_the_start_shows_live_leaves_the_batch(a, bff) -> None:
    """A listing named records removed that the account still holds: they are let go."""
    total = engine.MASS_DELETE_MIN + 2
    saved = _facts(a, total)
    a.sync()
    a.sync()
    listed = CloudMemory.list_changes

    async def wrong(client, cursor):
        listing = await listed(client, cursor)
        return Listing((), tuple(bff.live(NAMESPACE)), listing.cursor)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(CloudMemory, "list_changes", wrong)
        assert a.sync().removals_held == total
    assert len(a.memory.held) == total and len(a.state().held_rows()) == total
    bff.pruned.add(a.state().cursor)

    result = a.sync()

    assert result.full_listing and result.removals_held == 0 and result.removed_here == 0
    state = a.state()
    assert state.held_batch is None and len(state.live_rows()) == total
    assert len(a.memory.held) == total == len(saved)


def test_a_held_removal_the_owner_deletes_here_is_settled_without_a_delete(a, bff) -> None:
    total = engine.MASS_DELETE_MIN + 2
    saved = _facts(a, total)
    a.sync()
    for entry in saved[1:]:
        bff.user_deletes(NAMESPACE, entry.item.text)
    assert a.sync().removals_held == total - 1
    for entry in saved[1:]:
        a.memory.forget(entry)

    result = a.sync()

    assert result.removals_held == 0 and result.removed_here == 0
    assert result.deletions_held == 0 and result.pushed_removed == 0
    assert _pending_removals(a) == 0 and a.memory.texts() == [saved[0].item.text]


def test_a_put_the_account_answers_as_deleted_is_applied_by_the_next_pull(a, bff, monkeypatch):
    """The answer to a put deletes nothing by itself, however many puts get it."""
    saved = _facts(a, engine.MASS_DELETE_MIN + 2)
    a.sync()
    for entry in saved:
        bff.user_deletes(NAMESPACE, entry.item.text)
        a.memory.save(
            NewItem(kind="fact", text="changed " + entry.item.text, title=entry.item.title)
        )
    listed = CloudMemory.list_changes

    async def lagging_listing(self, cursor):
        return Listing((), (), cursor)

    with monkeypatch.context() as patch:
        patch.setattr(CloudMemory, "list_changes", lagging_listing)
        first = a.sync()
    assert first.removed_here == 0 and first.pushed == 0
    assert len(a.memory.held) == len(saved) and _pending_removals(a) == len(saved)
    assert CloudMemory.list_changes is listed

    second = a.sync()

    assert second.removals_held == len(saved) and second.removed_here == 0
    assert len(a.memory.held) == len(saved)


def test_a_pass_sends_at_most_its_allowance_and_the_next_sends_the_rest(a, bff) -> None:
    for n in range(5):
        a.memory.save(NewItem(kind="fact", text=f"value {n}", title=f"user.fact{n}"))

    first = a.sync(max_writes=2)
    second = a.sync(max_writes=10)

    assert (first.pushed, first.pending) == (2, 3)
    assert (second.pushed, second.pending) == (3, 0)
    assert len(bff.live(NAMESPACE)) == 5


def test_a_pass_out_of_writes_builds_nothing_for_the_items_it_cannot_send(
    a, bff, monkeypatch
) -> None:
    for n in range(5):
        a.memory.save(NewItem(kind="fact", text=f"value {n}", title=f"user.fact{n}"))
    built = []
    outbound = records.outbound

    def counted(item, value=""):
        built.append(item.id)
        return outbound(item, value)

    monkeypatch.setattr(records, "outbound", counted)

    first = a.sync(max_writes=2)

    assert (first.pushed, first.pending) == (2, 3) and len(built) == 2


@pytest.mark.parametrize(
    ("status", "kind", "expected"),
    [
        (429, "ThrottlingException", "throttled"),
        (503, "ServiceUnavailableException", "unavailable"),
        (403, "MemorySyncDisabledException", "disabled"),
        (403, "ForbiddenException", "forbidden"),
    ],
)
def test_a_pass_stops_when_the_cloud_stops_taking_writes_and_keeps_what_it_did(
    a, bff, status, kind, expected
) -> None:
    for n in range(3):
        a.memory.save(NewItem(kind="fact", text=f"value {n}", title=f"user.fact{n}"))
    a.sync(max_writes=1)
    bff.fail_next["PutMemory"] = bff_error(status, kind)

    with pytest.raises(CloudError) as stopped:
        a.sync()
    resumed = a.sync()

    assert stopped.value.kind == expected
    assert resumed.pushed == 2, "the item sent before the stop is not sent again"
    assert len(bff.live(NAMESPACE)) == 3


def test_an_item_read_shortened_is_never_sent_short_and_goes_out_once_it_is_whole(a, bff) -> None:
    from kiro_crew.memory_provider.contract import TRUNCATED_MARK

    a.memory.save(NewItem(kind="fact", text="a long value" + TRUNCATED_MARK, title="user.long"))

    first = a.sync()
    second = a.sync()
    a.memory.save(NewItem(kind="fact", text="a short value", title="user.long"))
    third = a.sync()

    assert first.held == {"too_long": 1} and second.held == {}
    assert first.pushed == second.pushed == 0 and third.pushed == 1
    assert bff.contents(NAMESPACE) == ["a short value"]


def test_an_item_the_cloud_refuses_as_invalid_is_held_not_retried_every_pass(a, bff) -> None:
    a.memory.save(FACT)
    bff.fail_next["PutMemory"] = bff_error(400, "BadRequestException")

    first = a.sync()
    bff.calls.clear()
    second = a.sync()

    assert first.held == {"refused": 1} and second.held == {}
    assert _writes(bff) == []


def test_a_credential_is_redacted_on_the_way_out_and_kept_here(a, bff) -> None:
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    a.memory.save(
        NewItem(kind="fact", text=f"deploy token is {secret}", title="user.deploy"),
        value=f'"deploy token is {secret}"',
    )

    a.sync()
    echo = a.sync()

    (entry,) = bff.live(NAMESPACE).values()
    assert secret not in entry["content"] and secret not in entry["metadata"]["crew.value"]
    assert secret in a.memory.texts()[0], "the local item is never rewritten"
    assert echo.pushed == 0


def test_a_credential_in_a_fact_key_is_never_sent_and_the_item_stays_here(a, bff) -> None:
    from kiro_crew.testing.synthetic_credentials import synth

    # The key is the item's id, and the id travels in the record's metadata as written.
    token = "dop_v1_" + synth(64, "0123456789abcdef", seed=5)
    a.memory.save(
        NewItem(kind="fact", text="the deploy token", title=f"user.{token}"),
        value='"the deploy token"',
    )

    first = a.sync()
    second = a.sync()

    assert first.held == {"credential_in_id": 1} and second.held == {}
    assert first.pushed == 0 and bff.live(NAMESPACE) == {}
    assert not any(token in payload for payload in bff.payloads)
    assert a.memory.texts() == ["the deploy token"], "the local item is never rewritten"


def test_the_state_holds_ids_and_digests_never_memory_text(a, bff) -> None:
    for item in (LESSON, FACT, EPISODE):
        a.memory.save(item)
    a.sync()

    on_disk = a.path.read_text()

    for item in (LESSON, FACT, EPISODE):
        assert item.text not in on_disk


def test_bad_listing_preserves_last_complete_cursor(a, bff):
    a.memory.save(FACT, value='"Pacific time"')
    a.sync()
    a.sync()
    before = a.state().cursor
    assert before
    bff.log[NAMESPACE].append(("remove", "invalid"))
    with pytest.raises(CloudError) as err:
        a.sync()
    assert err.value.kind == "unavailable"
    assert a.state().cursor == before


def test_colliding_scrubbed_fact_keys_hold_back_the_record(a, bff):
    import json

    from redaction_structured_cases import github_classic

    raw = json.dumps({github_classic(seed=i): i for i in (7, 8)})
    a.memory.save(
        NewItem(
            kind="fact",
            title="user.note",
            text=raw,
            meta={
                "crew.value_json": "1",
                "crew.source": "user_explicit",
                "crew.confidence": "0.87",
            },
        ),
        value=raw,
    )
    result = a.sync()
    assert result.held == {"unrestorable": 1}
    assert not bff.live(NAMESPACE)


@pytest.mark.parametrize("delivered", [True, False])
def test_delete_without_ack_preserves_same_key_replacement(a, bff, monkeypatch, delivered):
    original = a.memory.save(FACT)
    a.sync()
    (old_id,) = bff.live(NAMESPACE)
    a.memory.forget(original)
    delete = CloudMemory.delete

    async def lose_ack(client, record_id):
        if delivered:
            await delete(client, record_id)
        raise CloudError("DeleteMemory", "unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(CloudMemory, "delete", lose_ack)
        with pytest.raises(CloudError):
            a.sync()
    a.memory.save(NewItem(kind="fact", title=FACT.title, text="Replacement"))
    a.sync()
    assert a.memory.texts() == bff.contents(NAMESPACE) == ["Replacement"]
    assert old_id not in bff.live(NAMESPACE)


def test_the_owner_applies_held_removals_without_a_request_to_the_account(a, bff) -> None:
    total = engine.MASS_DELETE_MIN + 2
    saved = _facts(a, total)
    a.sync()
    for entry in saved[1:]:
        bff.user_deletes(NAMESPACE, entry.item.text)
    assert a.sync().removals_held == total - 1
    bff.calls.clear()

    state = a.state()
    applied = asyncio.run(engine.apply_held_removals(a.memory, state, state.held_id()))

    assert applied == total - 1 and bff.calls == []
    assert a.memory.texts() == [saved[0].item.text] and _pending_removals(a) == 0
    after = a.sync()
    assert after.removals_held == 0 and after.removed_here == 0
    assert after.pushed == 0 and after.pushed_removed == 0 and after.deletions_held == 0


def test_applying_saves_a_cleared_document_before_the_next_delete(a, bff) -> None:
    """A cleared document keeps its id, so its removal is on disk before the apply goes on."""
    total = engine.MASS_DELETE_MIN + 2
    document = a.memory.save(NewItem(kind="document", text="# Preferences\n", title="preferences"))
    saved = [document, *_facts(a, total)]
    a.sync()
    for entry in saved:
        bff.user_deletes(NAMESPACE, entry.item.text)
    assert a.sync().removals_held == len(saved)
    state = a.state()
    record_id = state.for_local(document.local_id).record_id
    on_disk_at_each_delete = []
    delete = a.memory.delete

    async def watched(entry) -> bool:
        if document.local_id not in a.memory.held:
            on_disk_at_each_delete.append(a.state().get(record_id).status)
        return await delete(entry)

    a.memory.delete = watched

    assert asyncio.run(engine.apply_held_removals(a.memory, state, state.held_id())) == len(saved)
    assert on_disk_at_each_delete and set(on_disk_at_each_delete) == {sync_state.DEAD}


def test_applying_keeps_the_pairing_of_an_item_the_store_refuses_to_delete(a, bff) -> None:
    total = engine.MASS_DELETE_MIN + 2
    saved = _facts(a, total)
    a.sync()
    for entry in saved[1:]:
        bff.user_deletes(NAMESPACE, entry.item.text)
    a.sync()
    a.memory.keep_all = True
    state = a.state()

    assert asyncio.run(engine.apply_held_removals(a.memory, state, state.held_id())) == 0
    assert len(a.memory.held) == total and _pending_removals(a) == total - 1
    assert len(a.state().held_rows()) == total - 1, "what was not deleted is still held"


def test_applying_with_nothing_held_deletes_nothing(a, bff) -> None:
    saved = _facts(a, 3)
    a.sync()

    for named in ("", "0" * 32):
        with pytest.raises(engine.HeldRemovalsChanged):
            asyncio.run(engine.apply_held_removals(a.memory, a.state(), named))
    assert len(a.memory.held) == len(saved)
