"""Memory cloud sync: the cloud record of an item, and the state file of an instance.

``records`` decides which namespace an instance syncs to, how a record names its
store and its id, and how an item becomes a ``PutMemory`` input. ``state`` is what a
machine keeps between passes. Both are data rules a pass depends on without checking
again.
"""

from __future__ import annotations

import json
import re

import pytest
from memory_cloud_sync_helpers import fake_rows, owner_only  # noqa: F401 -- a fixture

from kiro_crew.memory_cloud_sync import records
from kiro_crew.memory_cloud_sync import state as sync_state
from kiro_crew.memory_provider.contract import MemoryItem, NewItem

#: The BFF's ``MemoryId`` and ``MemoryNamespace`` pattern.
BFF_NAME = re.compile(r"^[A-Za-z0-9-]+$")
INSTANCE = "0123456789abcdef0123456789abcdef"

#: The short items saved here are not whole native rows (see the fixture).
pytestmark = pytest.mark.usefixtures("fake_rows")


def test_each_instance_has_its_own_namespace_and_the_list_of_instances_another() -> None:
    namespace = records.namespace_for_instance(INSTANCE)

    assert namespace == "CREW-" + INSTANCE and BFF_NAME.match(namespace)
    assert records.namespace_for_instance("f" * 32) != namespace
    assert records.INSTANCES_NAMESPACE == "CREW-INSTANCES"
    assert records.INSTANCES_NAMESPACE != records.namespace_for_instance("f" * 32)


@pytest.mark.parametrize("bad", ["", "INSTANCES", "a" * 31, "A" * 32, "g" * 32, "../" + "a" * 29])
def test_only_a_minted_instance_id_names_a_namespace(bad) -> None:
    assert not records.is_instance_id(bad)
    with pytest.raises(ValueError):
        records.namespace_for_instance(bad)


def test_a_record_names_the_global_store_or_a_crewmate_never_the_store_directory() -> None:
    assert records.store_label("", "", 1) == "global"
    assert records.store_label("member-mate-0a1b", "mate", 2) == "member:mate"
    assert records.store_label("member-mate-ffff", "mate", 2) == "member:mate"


@pytest.mark.parametrize(
    ("store", "member", "version"),
    [
        ("finance", "", 1),  # a named V1 store has no owner to name
        ("member-x", "", 2),
        ("member-x", "a/b", 2),
        ("member-x", "a b", 2),
        ("member-x", "x" * 300, 2),
    ],
)
def test_a_store_without_a_spellable_owner_is_not_sent(store, member, version) -> None:
    assert records.store_label(store, member, version) is None


def test_a_record_id_is_one_the_service_takes_and_names_its_store_and_generation() -> None:
    first = records.remote_id("global", "fact:user.timezone", 0)
    again = records.remote_id("global", "fact:user.timezone", 1)
    other = records.remote_id("member:mate", "fact:user.timezone", 0)

    assert BFF_NAME.match(first) and len(first) <= 128
    assert first != again and first[:-1] == again[:-1]
    assert other != first, "the same key in another store is another record"
    assert (records.generation_of(first), records.generation_of(again)) == (0, 1)
    assert records.generation_of("0195f2c0-7b1a-7c3e-9d4f-2a6b8c0d1e2f") == 0


def test_the_digest_follows_content_provenance_and_the_stored_value() -> None:
    base = MemoryItem(
        id="fact:user.tz",
        kind="fact",
        text="Pacific",
        title="user.tz",
        scopes=("repo:a", "repo:b"),
        created_at=1.0,
        updated_at=2.0,
        meta={"crew.source": "consolidation", "crew.confidence": "0.8"},
    )
    same = NewItem(
        kind="fact",
        text="Pacific",
        title="user.tz",
        scopes=("repo:b", "repo:a"),
        meta={"crew.source": "owner", "crew.confidence": "0.9"},
    )

    assert records.fingerprint(base) != records.fingerprint(
        same
    ), "a writer or confidence change must reach the snapshot"
    assert records.fingerprint(base, '"Pacific"') != records.fingerprint(base, '"PST"')
    for changed in (
        NewItem(kind="fact", text="Eastern", title="user.tz", scopes=("repo:a", "repo:b")),
        NewItem(kind="preference", text="Pacific", title="user.tz", scopes=("repo:a", "repo:b")),
        NewItem(kind="fact", text="Pacific", title="user.zone", scopes=("repo:a", "repo:b")),
        NewItem(kind="fact", text="Pacific", title="user.tz", scopes=("repo:a",)),
    ):
        assert records.fingerprint(changed) != records.fingerprint(base)


def test_a_record_carries_what_a_reader_needs_to_rebuild_the_row() -> None:
    item = MemoryItem(
        id="lesson:lesson.abc",
        kind="finding",
        text="The staging queue drops messages over 256 KB.",
        scopes=("repo:acme/billing",),
        meta={"negative": "prod", "crew.category": "knowledge", "crew.source": "user_explicit"},
        created_at=1_700_000_000.0,
        updated_at=1_700_000_500.0,
    )
    value = json.dumps({"rule": item.text, "negative": "prod", "applies": "on_topic"})

    payload = records.put_input(
        "CREW-" + INSTANCE,
        records.remote_id("member:mate", item.id, 0),
        "member:mate",
        item.id,
        records.outbound(item, value),
    )

    assert payload["content"] == item.text and payload["scopes"] == ["repo:acme/billing"]
    assert payload["memoryType"] == "SEMANTIC" and "title" not in payload
    assert payload["createdAt"] == 1_700_000_000_000
    assert payload["metadata"] == {
        "crew.sync": "1",
        "crew.kind": "finding",
        "crew.store": "member:mate",
        "crew.id": "lesson:lesson.abc",
        "crew.value": value,
        "crew.created_at": "2023-11-14T22:13:20+00:00",
        "crew.updated_at": "2023-11-14T22:21:40+00:00",
        "negative": "prod",
        "crew.category": "knowledge",
        "crew.source": "user_explicit",
    }


def test_a_preference_is_typed_as_one_for_the_service() -> None:
    item = NewItem(
        kind="preference",
        text="Short replies.",
        title="pref.style",
        meta={"kms.crewOwnerBinding": "forged"},
    )

    payload = records.put_input("CREW-" + INSTANCE, "crew-x-0", "global", "fact:pref.style", item)

    assert payload["memoryType"] == "USER_PREFERENCE" and payload["title"] == "pref.style"
    assert "kms.crewOwnerBinding" not in payload["metadata"]


@pytest.mark.parametrize(
    ("item", "reason"),
    [
        (NewItem(kind="fact", text="   ", title="user.k"), "text_length"),
        (
            NewItem(kind="fact", text="x" * (records.MAX_CONTENT_CHARS + 1), title="k"),
            "text_length",
        ),
        (NewItem(kind="fact", text="cut [truncated]", title="user.k"), "too_long"),
        (NewItem(kind="fact", text="v", title="t" * (records.MAX_TITLE_CHARS + 1)), "title_length"),
        (NewItem(kind="rule", text="v", scopes=("s" * (records.MAX_SCOPE_CHARS + 1),)), "scopes"),
        (
            NewItem(
                kind="rule", text="v", meta={f"k{n}": "v" for n in range(records.MAX_META_PAIRS)}
            ),
            "meta",
        ),
        (
            NewItem(
                kind="rule", text="v", meta={"negative": "n" * (records.MAX_META_VALUE_CHARS + 1)}
            ),
            "meta",
        ),
    ],
)
def test_an_item_past_the_services_bounds_is_refused_by_name_never_cut(item, reason) -> None:
    item_id = "fact:user.k" if item.kind == "fact" else "lesson:lesson.abc"
    with pytest.raises(records.Unsendable) as refused:
        records.put_input("CREW-" + INSTANCE, "crew-x-0", "global", item_id, item)

    assert refused.value.reason == reason


@pytest.mark.parametrize(
    ("kind", "item_id"),
    [
        ("rule", "lesson:jsonl.0123456789abcdef"),  # a row of the lessons file
        ("fact", "fact:team.oncall"),  # a key namespace this home's configuration adds
        ("fact", "lesson:lesson.abc"),  # the kind and the id name different things
        ("note", "note:1"),  # a kind nobody registered
    ],
)
def test_an_item_of_a_kind_without_both_ways_back_is_never_a_record(kind, item_id) -> None:
    with pytest.raises(records.Unsendable) as refused:
        records.put_input(
            "CREW-" + INSTANCE, "crew-x-0", "global", item_id, NewItem(kind=kind, text="text")
        )

    assert refused.value.reason == "unsupported_kind"


def test_an_id_the_outbound_redaction_would_change_is_refused_not_sent_or_renamed() -> None:
    from kiro_crew.testing.synthetic_credentials import synth

    token = "dop_v1_" + synth(64, "0123456789abcdef", seed=5)
    item = records.outbound(
        MemoryItem(id=f"fact:user.{token}", kind="fact", text="v", title=f"user.{token}"), '"v"'
    )
    assert token not in (item.title or ""), "the title is redacted; the id is not a field of it"

    with pytest.raises(records.Unsendable) as refused:
        records.put_input("CREW-" + INSTANCE, "crew-x-0", "global", f"fact:user.{token}", item)

    assert refused.value.reason == "credential_in_id"
    # An ordinary key of the same namespace is sent with its id as written.
    plain = records.outbound(
        MemoryItem(id="fact:user.deploy_host", kind="fact", text="v", title="user.deploy_host"),
        '"v"',
    )
    sent = records.put_input(
        "CREW-" + INSTANCE, "crew-x-0", "global", "fact:user.deploy_host", plain
    )
    assert sent["metadata"][records.META_ITEM_ID] == "fact:user.deploy_host"


def test_the_instance_record_names_the_instance_and_its_namespace() -> None:
    payload = records.instance_input(
        INSTANCE, "Work laptop", host="laptop-7", version="1.2.3", synced_at=1_700_000_000.4
    )

    assert payload["namespace"] == "CREW-INSTANCES" and payload["clientToken"] == INSTANCE
    assert payload["title"] == payload["content"] == "Work laptop"
    assert payload["metadata"] == {
        "crew.sync": "1",
        "crew.kind": "instance",
        "crew.namespace": "CREW-" + INSTANCE,
        "crew.host": "laptop-7",
        "crew.version": "1.2.3",
        "crew.synced_at": "1700000000",
    }


# ── state ────────────────────────────────────────────────────────────────────


def test_a_state_comes_back_from_disk_as_it_was_saved(tmp_path) -> None:
    state = sync_state.load(tmp_path / "sync" / "CREW-GLOBAL.json")
    state.sign_in = "gen-1"
    state.cursor = "v7"
    state.listing_check = sync_state.ListingCheck("v10", ["r1"])
    state.put(sync_state.Row("r1", sync_state.LIVE, "fact:a", 0, "fact:a", "l1", "c1"))
    state.put(sync_state.Row("r2", sync_state.DEAD, "fact:b", 2))
    state.save()

    loaded = sync_state.load(state.path)

    assert (loaded.sign_in, loaded.cursor) == ("gen-1", "v7")
    assert loaded.listing_check == state.listing_check
    assert loaded.rows == state.rows
    assert loaded.for_local("fact:a").record_id == "r1"
    assert loaded.next_generation("fact:b") == 3 and loaded.next_generation("fact:a") == 0
    assert owner_only(state.path)


def test_a_missing_state_is_empty_and_a_damaged_one_is_refused(tmp_path) -> None:
    path = tmp_path / "CREW-GLOBAL.json"
    assert sync_state.load(path).rows == {}

    for body in (
        "not json",
        "[]",
        json.dumps({"version": 99, "rows": []}),
        json.dumps({"version": 1}),
    ):
        path.write_text(body)
        # Starting empty over it would send everything again and forget every deletion.
        with pytest.raises(ValueError):
            sync_state.load(path)
    path.write_text(json.dumps({"version": 1, "rows": [{"record_id": "r", "status": "nope"}]}))
    with pytest.raises(ValueError):
        sync_state.load(path)


@pytest.mark.parametrize(
    "check", [None, {}, {"cursor": 5, "remaining": []}, {"cursor": "v1", "remaining": ["absent"]}]
)
def test_a_damaged_listing_checkpoint_is_not_treated_as_complete(tmp_path, check) -> None:
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"version": 1, "rows": [], "listing_check": check}))
    with pytest.raises(ValueError, match="listing check"):
        sync_state.load(path)


def test_one_local_item_is_paired_with_one_record(tmp_path) -> None:
    state = sync_state.load(tmp_path / "s.json")
    state.put(sync_state.Row("r1", sync_state.LIVE, "fact:a", 0, "fact:a"))
    state.put(sync_state.Row("r2", sync_state.LIVE, "fact:a", 1, "fact:a"))

    assert state.for_local("fact:a").record_id == "r2"
    assert state.get("r1").status == sync_state.UNPAIRED and state.get("r1").local_id == ""

    state.put(sync_state.Row("r2", sync_state.DEAD, "fact:a", 1))
    assert state.for_local("fact:a") is None and state.live_rows() == []


def test_a_reset_forgets_the_rows_and_the_cursor_of_the_other_sign_in(tmp_path) -> None:
    state = sync_state.load(tmp_path / "s.json")
    state.cursor = "v3"
    state.listing_check = sync_state.ListingCheck(None, ["r1"])
    state.put(sync_state.Row("r1", sync_state.LIVE, "fact:a", 0, "fact:a"))

    state.reset("gen-2")

    assert state.listing_check is None
    assert (state.sign_in, state.cursor, state.rows) == ("gen-2", None, {})
    assert state.for_local("fact:a") is None
