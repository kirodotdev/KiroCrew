"""Memory cloud sync over Crew's real stores: one home's databases, one fake account.

A round reads the home's Global V1 database and two crewmates' private Memory V2
databases through ``memory_cloud_sync.local``, with the real config deciding which
stores are sent. These tests check what the account then holds for each store, that a
memory the person deletes in Kiro Files is deleted from the right database and no
other, and that a round changes local memory in no other way.
"""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

import pytest
from member_memory_helpers import env  # noqa: F401 -- a fixture used by name
from memory_cloud_sync_helpers import FakeBff, fake_login

from kiro_crew.context import ContextBuilder
from kiro_crew.memory_cloud_sync import engine, records, service
from kiro_crew.memory_provider.builtin import BUILTIN
from kiro_crew.memory_provider.contract import NewItem, ProviderScope

LESSON = "Run the linter before every push."
EPISODE = "Moved the billing job to the nightly queue after the Friday outage."


@pytest.fixture
def home(env, monkeypatch):  # noqa: F811 -- the imported fixture
    """A home with the global store and two crewmates' private stores, signed in."""
    from pathlib import Path as _Path

    from memory_cloud_sync_helpers import turn_sync_setting

    # The owner's choice; account memory sync is off by default.
    turn_sync_setting(_Path(os.environ["KIROCREW_HOME"]), True)
    bff = FakeBff()
    fake_login(monkeypatch, bff)
    monkeypatch.setattr(service, "_sign_in", lambda: "gen-1")
    monkeypatch.setattr(service, "_shared_crew", lambda: False)
    monkeypatch.setattr(engine, "WRITE_PAUSE_SECS", 0.0)
    monkeypatch.setattr(
        ContextBuilder,
        "get_memory_for",
        staticmethod(
            lambda memory_store=None, **_k: SimpleNamespace(
                vector_store=env.tiers[memory_store or ""], markdown_snapshot=lambda: {}
            )
        ),
    )
    monkeypatch.setattr(
        ContextBuilder,
        "get_lessons_for",
        staticmethod(lambda **_k: SimpleNamespace(load_all=lambda: [])),
    )

    def run() -> dict:
        status = asyncio.run(service.run_round())
        assert status["stopped"] == "" and "error" not in status, status
        return status["pass"]

    first = asyncio.run(service.run_round())
    namespace = records.namespace_for_instance(first["instance"]["id"])
    return SimpleNamespace(
        tiers=env.tiers, bff=bff, run=run, namespace=namespace, instance=first["instance"]
    )


def _scope(store: str) -> ProviderScope:
    member = store.removeprefix("member-") if store != "default" else None
    return ProviderScope(store, member, "persistent", "test")


def _put(store: str, item: NewItem) -> str:
    result = BUILTIN.blocking_put(_scope(store), item, "k")
    assert result.outcome == "inserted", result
    return result.id


def _by_store(home) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for entry in home.bff.live(home.namespace).values():
        found.setdefault(entry["metadata"]["crew.store"], []).append(entry["content"])
    return {store: sorted(texts) for store, texts in found.items()}


def test_every_store_of_the_home_is_in_the_instances_namespace_under_its_own_label(home) -> None:
    _put("default", NewItem(kind="fact", text="global fact", title="user.global"))
    _put("member-alice", NewItem(kind="fact", text="alice fact", title="user.alice"))
    _put("member-alice", NewItem(kind="episode", text=EPISODE, meta={"crew.tags": '["billing"]'}))
    _put("member-bob", NewItem(kind="rule", text=LESSON, meta={"negative": "docs-only changes"}))

    sent = home.run()

    assert sent["pushed"] == 4
    assert _by_store(home) == {
        "global": ["global fact"],
        "member:alice": sorted(["alice fact", EPISODE]),
        "member:bob": [LESSON],
    }
    assert sorted(home.bff.records) == sorted(["CREW-INSTANCES", home.namespace])


def _private_target(number: int) -> tuple[str, str, str]:
    # Reuse one native fact as the inventory for each independent cloud label.
    return ("member-alice", "alice", f"member:m{number:03}")


def test_private_store_limit_keeps_global_and_first_labels(home, monkeypatch) -> None:
    _put("default", NewItem(kind="fact", text="global fact", title="user.global"))
    _put("member-alice", NewItem(kind="fact", text="private fact", title="user.private"))
    targets = [_private_target(n) for n in reversed(range(129))] + [("", "", "global")]
    monkeypatch.setattr(service, "targets", lambda: targets)

    home.run()

    assert set(_by_store(home)) == {"global", *(_private_target(n)[2] for n in range(128))}
    assert service.read_status()["pass"]["held"] == {"private_store_limit": 1}
    targets.reverse()
    assert home.run()["held"] == {"private_store_limit": 1}
    assert "member:m128" not in _by_store(home)


def test_removed_targets_still_count_in_an_existing_namespaces_budget(home, monkeypatch) -> None:
    _put("member-alice", NewItem(kind="fact", text="private fact", title="user.private"))
    targets = [_private_target(n) for n in range(1, 129)]
    monkeypatch.setattr(service, "targets", lambda: targets)
    assert home.run()["pushed"] == 128
    # An existing installation has item checkpoints but no store reservations.
    path = service._dir() / f"{home.namespace}.json"
    checkpoint = json.loads(path.read_text(encoding="utf-8"))
    checkpoint.pop("private_stores", None)
    path.write_text(json.dumps(checkpoint), encoding="utf-8")
    targets[:] = [_private_target(0), _private_target(128)]

    result = home.run()

    assert result["pushed"] == result["pushed_removed"] == 0
    assert result["held"] == {"private_store_limit": 1}
    assert set(_by_store(home)) == {_private_target(n)[2] for n in range(1, 129)}


def test_unacknowledged_private_put_reserves_its_slot_across_rounds(home, monkeypatch) -> None:
    from kiro_crew.memory_cloud_sync.cloud import KIND_UNAVAILABLE, CloudError, CloudMemory

    monkeypatch.setattr(records, "MAX_PRIVATE_STORES", 1)
    targets = [_private_target(1)]
    monkeypatch.setattr(service, "targets", lambda: targets)
    _put("member-alice", NewItem(kind="fact", text="private fact", title="user.private"))
    put = CloudMemory.put

    async def lose_reply(memory, payload):
        await put(memory, payload)
        raise CloudError("PutMemory", KIND_UNAVAILABLE)

    with monkeypatch.context() as patch:
        patch.setattr(CloudMemory, "put", lose_reply)
        assert asyncio.run(service.run_round())["error"] == KIND_UNAVAILABLE
    targets[:] = [_private_target(0)]

    assert home.run()["held"] == {"private_store_limit": 1}
    assert _by_store(home) == {"member:m001": ["private fact"]}


def test_large_inventory_resumes_without_blocking_other_stores(home, monkeypatch) -> None:
    from dataclasses import replace

    from kiro_crew.memory_provider import builtin, migration

    monkeypatch.setattr(migration, "MAX_ITEMS", 2)
    monkeypatch.setattr(builtin, "CAPABILITIES", replace(builtin.CAPABILITIES, max_page=1))
    for number in range(12):
        _put("default", NewItem(kind="fact", text=f"fact {number}", title=f"user.f{number}"))
    _put("member-alice", NewItem(kind="fact", text="alice fact", title="user.alice"))

    home.run()
    first = _by_store(home)
    assert first["member:alice"] == ["alice fact"]
    assert 0 < len(first["global"]) < 12
    for _ in range(12):
        assert home.run()["pushed_removed"] == 0
        if len(_by_store(home)["global"]) == 12:
            break
    assert _by_store(home)["global"] == sorted(f"fact {number}" for number in range(12))


def test_next_inventory_pass_recovers_fact_shifted_behind_saved_offset(home, monkeypatch) -> None:
    from dataclasses import replace

    from kiro_crew.memory_provider import builtin

    # Eight single-row pages reproduce the 800-of-801 boundary without 801 writes.
    monkeypatch.setattr(builtin, "CAPABILITIES", replace(builtin.CAPABILITIES, max_page=1))
    ids = {
        f"fact {n}": _put("default", NewItem(kind="fact", text=f"fact {n}", title=f"user.f{n}"))
        for n in range(9)
    }
    assert home.run()["pushed"] == 8
    first = _by_store(home)["global"]
    (skipped,) = ids.keys() - set(first)
    removed = first[0]
    assert BUILTIN.blocking_delete(_scope("default"), ids[removed]).outcome == "deleted"

    # The delete moves the ninth row before the saved offset when the listing keeps its
    # order: resuming then reaches the end without it, and the pass after that starts at
    # the beginning and sends it. Either way two passes send it once.
    assert home.run()["pushed"] + home.run()["pushed"] == 1
    assert skipped in _by_store(home)["global"]
    assert _by_store(home)["global"] == sorted(ids.keys() - {removed})


def test_one_round_confirms_deletions_outside_its_inventory_slice_in_both_stores(
    home, monkeypatch
) -> None:
    from dataclasses import replace

    from kiro_crew.memory_cloud_sync import local
    from kiro_crew.memory_provider import builtin

    ids = {}
    for store in ("default", "member-alice"):
        for n in range(12):
            ids[store, n] = _put(store, NewItem(kind="fact", text=f"v{n}", title=f"user.f{n}"))
    assert home.run()["pushed"] == 24
    for store in ("default", "member-alice"):
        assert BUILTIN.blocking_delete(_scope(store), ids[store, 9]).outcome == "deleted"

    # The round reads one row of each store and asks about all twelve of each in batches.
    monkeypatch.setattr(builtin, "CAPABILITIES", replace(builtin.CAPABILITIES, max_page=1))
    monkeypatch.setattr(local, "_PAGES_PER_STORE", 1)
    monkeypatch.setattr(local, "_TOMBSTONE_BATCH", 4)
    asked = []
    confirm = local.InstanceLocal.confirmed_deletions

    async def counted(reader, missing):
        asked.append(len(missing))
        return await confirm(reader, missing)

    monkeypatch.setattr(local.InstanceLocal, "confirmed_deletions", counted)

    assert home.run()["pushed_removed"] == 2
    assert asked == [24]
    kept = sorted(f"v{n}" for n in range(12) if n != 9)
    assert _by_store(home) == {"global": kept, "member:alice": kept}


def test_unreadable_member_store_never_deletes_a_previously_uploaded_item(
    home, monkeypatch
) -> None:
    import sqlite3

    _put("member-bob", NewItem(kind="fact", text="bob fact", title="user.bob"))
    home.run()
    home.bff.calls.clear()
    ensure = ContextBuilder.ensure_store

    async def unreadable(store):
        if store == "member-bob":
            raise sqlite3.OperationalError("database is locked")
        return await ensure(store)

    monkeypatch.setattr(ContextBuilder, "ensure_store", staticmethod(unreadable))
    status = asyncio.run(service.run_round())
    assert status["error"] == "local:OperationalError"
    assert home.bff.calls == [] and _by_store(home) == {"member:bob": ["bob fact"]}


def test_the_instance_is_listed_once_in_the_list_of_instances(home) -> None:
    _put("default", NewItem(kind="fact", text="global fact", title="user.global"))
    home.run()

    (entry,) = home.bff.live("CREW-INSTANCES").values()

    assert entry["memoryId"] == home.instance["id"]
    assert entry["metadata"]["crew.kind"] == "instance"
    assert entry["metadata"]["crew.namespace"] == home.namespace
    assert entry["content"] == home.instance["name"]


def test_a_record_carries_the_row_as_the_store_holds_it(home) -> None:
    _put("member-bob", NewItem(kind="rule", text=LESSON, meta={"negative": "docs-only changes"}))
    _put("member-bob", NewItem(kind="fact", text="Pacific time", title="user.timezone"))
    home.run()
    held = {e["metadata"]["crew.id"]: e for e in home.bff.live(home.namespace).values()}

    fact = held["fact:user.timezone"]
    (lesson_id,) = [item_id for item_id in held if item_id.startswith("lesson:")]
    lesson = held[lesson_id]
    row = home.tiers["member-bob"].get_semantic(lesson_id.split(":", 1)[1])

    assert fact["metadata"]["crew.value"] == '"Pacific time"' and fact["title"] == "user.timezone"
    assert lesson["metadata"]["crew.value"] == row["value_json"]
    assert json.loads(lesson["metadata"]["crew.value"])["negative"] == "docs-only changes"
    assert lesson["metadata"]["crew.kind"] == "rule" and lesson["metadata"]["negative"]
    assert lesson["metadata"]["crew.created_at"][:4].isdigit()


def test_a_second_round_on_real_stores_sends_and_changes_nothing(home) -> None:
    _put("default", NewItem(kind="fact", text="global fact", title="user.global"))
    _put("member-alice", NewItem(kind="episode", text=EPISODE))
    _put("member-bob", NewItem(kind="rule", text=LESSON))
    home.run()
    home.bff.calls.clear()

    again = home.run()

    assert (again["pushed"], again["pushed_removed"], again["removed_in_account"]) == (0, 0, 0)
    assert again["held"] == {} and again["items"] == 3
    assert [c for c in home.bff.calls if c[0] in ("PutMemory", "DeleteMemory")] == []


def test_a_memory_deleted_in_files_stays_in_every_store_and_only_its_record_is_gone(home) -> None:
    fact = NewItem(kind="fact", text="Pacific time", title="user.timezone")
    for store in ("default", "member-alice", "member-bob"):
        _put(store, fact)
    home.run()
    home.run()
    (alice_record,) = [
        rid
        for rid, e in home.bff.live(home.namespace).items()
        if e["metadata"]["crew.store"] == "member:alice"
    ]
    home.bff.records[home.namespace][alice_record]["retired"] = True
    home.bff.log[home.namespace].append(("remove", alice_record))

    noted = home.run()

    assert noted["removed_in_account"] == 1 and noted["pushed"] == 0
    assert home.tiers["member-alice"].get_semantic("user.timezone") is not None
    assert home.tiers["member-bob"].get_semantic("user.timezone") is not None
    assert home.tiers[""].get_semantic("user.timezone") is not None
    assert _by_store(home) == {"global": ["Pacific time"], "member:bob": ["Pacific time"]}
    assert home.run()["pushed"] == 0, "alice's fact is not sent back"


@pytest.mark.parametrize("kind", ["rule", "episode"])
def test_a_lesson_or_episode_deleted_in_files_stays_in_the_real_database(home, kind) -> None:
    text = LESSON if kind == "rule" else EPISODE
    item_id = _put("member-bob", NewItem(kind=kind, text=text))
    home.run()
    home.run()
    home.bff.user_deletes(home.namespace, text)

    noted = home.run()

    assert noted["removed_in_account"] == 1
    assert asyncio.run(BUILTIN.get(_scope("member-bob"), item_id)) is not None
    assert home.run()["pushed"] == 0, "it is not sent back"


def test_what_crew_itself_deletes_or_changes_follows_in_the_account(home) -> None:
    _put("member-bob", NewItem(kind="fact", text="Pacific time", title="user.timezone"))
    lesson_id = _put("member-bob", NewItem(kind="rule", text=LESSON))
    home.run()
    bob = home.tiers["member-bob"]
    assert bob.set_semantic("user.timezone", "Eastern time", 1.0, "user_explicit") is None
    assert BUILTIN.blocking_delete(_scope("member-bob"), lesson_id).outcome == "deleted"

    changed = home.run()

    assert (changed["pushed"], changed["pushed_removed"]) == (1, 1)
    assert _by_store(home) == {"member:bob": ["Eastern time"]}


def test_a_round_never_adds_or_changes_local_memory(home) -> None:
    _put("member-bob", NewItem(kind="fact", text="Pacific time", title="user.timezone"))
    home.run()
    # Another writer puts a record into this instance's namespace and changes ours.
    (ours,) = home.bff.live(home.namespace)
    home.bff.records[home.namespace][ours]["entry"]["content"] = "Changed in the cloud"
    asyncio.run(
        home.bff(
            "PutMemory",
            {
                "namespace": home.namespace,
                "clientToken": "crew-" + "0" * 40 + "-0",
                "content": "Written elsewhere.",
                "title": "user.other",
                "metadata": {
                    "crew.sync": "1",
                    "crew.kind": "fact",
                    "crew.store": "member:bob",
                    "crew.id": "fact:user.other",
                },
            },
        )
    )

    home.run()

    bob = home.tiers["member-bob"]
    assert bob.get_semantic("user.timezone")["value_json"] == '"Pacific time"'
    assert bob.get_semantic("user.other") is None


def test_the_state_and_status_files_hold_no_memory_text(home) -> None:
    _put("member-alice", NewItem(kind="fact", text="alice fact", title="user.alice"))
    home.run()

    for path in service._dir().iterdir():  # noqa: SLF001 - the directory under test
        assert "alice fact" not in path.read_text(), path.name
