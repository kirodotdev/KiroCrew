"""Every kind of item Crew's own stores list, taken through all three paths of a sync.

One synthetic home holds an item of every kind its Global store and a crewmate's
private store can list. A round sends it to a fake account. The tests then check the
rule ``memory_cloud_sync.kinds`` states: a kind is sent only when a delete made in Kiro
Files can be applied to it here and a restore can rebuild it. So every record the
account holds is deleted there and must leave the store it came from, and every record
is restored into a new home and must be read back there as the same item.

The home's items are listed by the stores themselves, not by this file: an item the
stores list that no kind names fails the test, and so does a kind with no item here.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from member_memory_helpers import env  # noqa: F401 -- a fixture used by name
from memory_cloud_sync_helpers import FakeBff, fake_login

from kiro_crew.memory_cloud_sync import kinds, records

pytestmark = pytest.mark.skipif(os.name != "posix", reason="staging checks POSIX owner and mode")

HISTORY_DAY = "2026-11-08"
#: One word per item that no other item holds, so a recall can be told apart.
WORDS = {
    "global lesson": "quokkalint",
    "global fact": "quokkazone",
    "global preference": "quokkabrief",
    "global custom fact": "quokkaoncall",
    "global episode": "quokkabilling",
    "global file lesson": "quokkaledger",
    "global preferences": "quokkatabs",
    "global projects": "quokkamigration",
    "global history": "quokkasunday",
    "member lesson": "wombatqueue",
    "member fact": "wombatcity",
    "member episode": "wombatdeploy",
    "member preferences": "wombatreview",
    "member projects": "wombatroadmap",
    "member history": "wombatstandup",
}


def _projection(entry) -> list:
    """An item as one comparable row: where it is, what it says, and when it was saved."""
    item = entry.item
    return [
        entry.store,
        item.id,
        records.fingerprint(item, entry.value),
        item.created_at,
        item.updated_at,
    ]


def _read_home() -> list:
    """What a pass reads in the home ``KIROCREW_HOME`` names, wired as a gateway wires it."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.context import ContextBuilder, release_cached_memory_store, reset_memory_caches
    from kiro_crew.memory import MemoryStore
    from kiro_crew.memory_cloud_sync import service
    from kiro_crew.memory_cloud_sync.local import StoreLocal
    from kiro_crew.vector_memory import VectorMemoryStore

    cfg = KiroCrewConfig.load()
    memory = MemoryStore()
    memory.init()
    global_db = VectorMemoryStore(config=cfg)
    global_db.init()
    memory.vector_store = global_db
    reset_memory_caches(memory)
    found: list = []
    opened: list[str] = []
    try:
        for store, member_id, label in service.targets():
            if store:
                opened.append(store)
                assert asyncio.run(ContextBuilder.ensure_store(store)) is not None
            for entry in asyncio.run(StoreLocal(store, label, member_id).items()):
                if not entry.vacant:
                    found.append(_projection(entry))
    finally:
        for store in opened:
            release_cached_memory_store(store)
        global_db.close()
    return found


def _read_in_fresh_crew(home: Path) -> list:
    # Only this child points at the restored home: no patching of the resolver, the
    # running settings or the context caches of the process the suite runs in.
    child = {
        **os.environ,
        "KIROCREW_HOME": str(home),
        "HOME": str(home.parent / "reader-home"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve())],
        env=child,
        cwd=str(home.parent),
        capture_output=True,
        encoding="utf-8",
        timeout=60,  # flake-ok: a ceiling on one child process; the test never waits it out
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def home(env, monkeypatch):  # noqa: F811 -- the imported fixture
    """A signed-in home whose Global store and Alice's private store hold every kind."""
    from pathlib import Path as _Path

    from memory_cloud_sync_helpers import turn_sync_setting

    # The owner's choice; account memory sync is off by default.
    turn_sync_setting(_Path(os.environ["KIROCREW_HOME"]), True)
    from kiro_crew.context import ContextBuilder
    from kiro_crew.learn import Lesson, LessonStore
    from kiro_crew.memory import MemoryStore
    from kiro_crew.memory_cloud_sync import engine, service
    from kiro_crew.memory_provider.builtin import BUILTIN
    from kiro_crew.memory_provider.contract import NewItem, ProviderScope
    from kiro_crew.memory_stores import memory_index_path_for

    bff = FakeBff()
    fake_login(monkeypatch, bff)
    monkeypatch.setattr(service, "_sign_in", lambda: "gen-1")
    monkeypatch.setattr(service, "_shared_crew", lambda: False)
    monkeypatch.setattr(engine, "WRITE_PAUSE_SECS", 0.0)

    memories = {"": MemoryStore()}
    for member in ("alice", "bob"):
        name = f"member-{member}"
        directory = env.home / "memory_stores" / name
        (directory / "memory").mkdir()
        for document in kinds.DOCUMENT_NAMES:
            (directory / "memory" / f"{document}.md").write_text(
                kinds.new_member_document(document), encoding="utf-8"
            )
        memories[name] = MemoryStore(
            workspace=directory,
            index_db=memory_index_path_for(name),
            memory_version=2,
            vector_store=env.tiers[name],
        )
    for memory in memories.values():
        memory.init()
    memories[""].vector_store = env.tiers[""]
    lessons = LessonStore()
    assert lessons.path == env.home / "lessons.jsonl", "the lessons file is in the synthetic home"
    monkeypatch.setattr(
        ContextBuilder,
        "get_memory_for",
        staticmethod(lambda memory_store=None, **_k: memories[memory_store or ""]),
    )
    monkeypatch.setattr(ContextBuilder, "get_lessons_for", staticmethod(lambda **_k: lessons))

    def scope(store: str) -> ProviderScope:
        member = store.removeprefix("member-") if store else None
        return ProviderScope(store or "default", member, "persistent", "test")

    def put(store: str, item: NewItem) -> None:
        result = BUILTIN.blocking_put(scope(store), item, "k")
        assert result.outcome == "inserted", result

    word = WORDS.__getitem__
    # A key namespace this home's own configuration adds (``memory.semantic_keys``).
    env.tiers[""]._prefixes.append("team.*")
    put("", NewItem(kind="rule", text=f"Run the {word('global lesson')} check before a push."))
    put("", NewItem(kind="fact", text=f"Lives in {word('global fact')}.", title="user.timezone"))
    put("", NewItem(kind="preference", text=word("global preference"), title="pref.style"))
    put("", NewItem(kind="fact", text=word("global custom fact"), title="team.oncall"))
    put("", NewItem(kind="episode", text=f"Moved the {word('global episode')} job to the queue."))
    # Written after the indexed lesson: an empty index would make the file the authority.
    saved = lessons.save(
        Lesson(
            ts="2026-11-07T06:04:03+00:00",
            rule=f"Keep the {word('global file lesson')} sorted.",
            category="knowledge",
        ),
        new_lesson=False,
    )
    assert saved == "inserted", saved
    memories[""].write_preferences(f"# User Preferences\n\n- Uses {word('global preferences')}.\n")
    memories[""].write_projects(f"# Active Projects\n\n- The {word('global projects')}.\n")
    day = memories[""]._history_dir / f"{HISTORY_DAY}.md"
    day.write_text(f"# {HISTORY_DAY}\n\nA quiet {word('global history')}.\n", encoding="utf-8")
    assert memories[""].rebuild_index() > 0

    alice = "member-alice"
    put(alice, NewItem(kind="finding", text=f"The {word('member lesson')} drops large messages."))
    put(alice, NewItem(kind="fact", text=f"Works from {word('member fact')}.", title="user.city"))
    put(alice, NewItem(kind="episode", text=f"Rolled the {word('member episode')} back at noon."))
    for document, text in (
        ("preferences.md", f"# Member Preferences\n\n- Wants a {word('member preferences')}.\n"),
        ("projects.md", f"# Active Projects\n\n- The {word('member projects')}.\n"),
    ):
        memories[alice].write_private_profile_validated(document, text, lambda _text: None)
    memories[alice].append_history(f"Skipped the {word('member history')}.")

    def run() -> dict:
        status = asyncio.run(service.run_round())
        assert status["stopped"] == "" and "error" not in status, status
        return status["pass"]

    first = asyncio.run(service.run_round())
    instance = first["instance"]["id"]
    return SimpleNamespace(
        tiers=env.tiers,
        memories=memories,
        lessons=lessons,
        scope=scope,
        bff=bff,
        run=run,
        first=first["pass"],
        instance=instance,
        namespace=records.namespace_for_instance(instance),
    )


def _stores(home) -> dict[str, str]:
    """Each store a round sends, by its label."""
    from kiro_crew.memory_cloud_sync import service

    return {label: store for store, _member, label in service.targets()}


def _listed(home) -> list[tuple[str, object]]:
    """Every item the home's stores list that holds something, with its store's label.

    The provider's own listing, and a private store's two profile documents, which
    the provider leaves out of it. A document as a new store holds it is no memory.
    """
    from kiro_crew.memory_provider.builtin import BUILTIN, _document_items
    from kiro_crew.memory_provider.migration import iter_items

    async def provider(store: str) -> list:
        return [item async for item in iter_items(BUILTIN, home.scope(store))]

    def of(store: str) -> list:
        found = asyncio.run(provider(store))
        if store:
            snapshot = home.memories[store].markdown_snapshot()
            found += _document_items({name: snapshot[name] for name in kinds.DOCUMENT_NAMES})
        return [
            item
            for item in found
            if item.kind != "document"
            or not kinds.is_blank_document(bool(store), item.meta["crew.doc"], item.text)
        ]

    return [(label, item) for label, store in _stores(home).items() for item in of(store)]


def _read(home) -> list:
    """What a pass reads in this home, as rows a restored home can be compared with."""
    from kiro_crew.memory_cloud_sync.local import InstanceLocal, StoreLocal

    local = InstanceLocal(
        [
            StoreLocal(store, label, label.partition(":")[2])
            for label, store in _stores(home).items()
        ]
    )
    return [_projection(entry) for entry in asyncio.run(local.items()) if not entry.vacant]


def _sent(home) -> set[tuple[str, str]]:
    """The store and item id of every record the account holds for this home."""
    live = home.bff.live(home.namespace).values()
    return {(e["metadata"]["crew.store"], e["metadata"]["crew.id"]) for e in live}


def _not_sent(home) -> set[tuple[str, str]]:
    """The store and item id of every listed item of a kind a pass does not send."""
    return {(label, item.id) for label, item in _listed(home) if not kinds.of_id(item.id).sent}


def _recalled(home) -> set[str]:
    """The items some read path of the home still answers with, by their word."""
    from kiro_crew.memory_provider.builtin import BUILTIN

    found: set[str] = set()
    for name, word in WORDS.items():
        store = "" if name.startswith("global") else "member-alice"
        memory, vectors = home.memories[store], home.tiers[store]
        snapshot = memory.markdown_snapshot()
        texts = [snapshot[document]["content"] for document in kinds.DOCUMENT_NAMES]
        texts += [day["content"] for day in snapshot["history"]]
        if not store:
            texts += [lesson.rule for lesson in home.lessons.load_all()]
        searched = vectors.search_memory(word) if store else memory.search(word)
        if (
            BUILTIN.blocking_search(home.scope(store), word, 10, None)
            or searched
            or any(word in text for text in texts)
        ):
            found.add(name)
    return found


def _snapshot(home) -> bytes:
    """The account's records of this home as the snapshot a restore downloads."""

    def stamp(millis: float) -> str:
        return datetime.fromtimestamp(millis / 1000, timezone.utc).isoformat()

    rows = [
        {
            "id": record_id,
            "title": entry["title"],
            "summary": entry["content"][:200],
            "content": entry["content"],
            "metadata": entry["metadata"],
            "memoryType": entry["memoryType"],
            "scopes": entry["scopes"],
            "createdAt": stamp(entry["createdAt"]),
            "updatedAt": stamp(entry["updatedAt"]),
            "status": entry["status"],
            "revision": entry["revision"],
        }
        for record_id, entry in home.bff.live(home.namespace).items()
    ]
    header = {
        "format": "kiro-crew-memory/1",
        "instanceId": home.instance,
        "instanceName": "Test",
        "count": len(rows),
        "version": "019f0000-0000-7000-8000-000000000010",
        "generatedAt": "2026-12-18T00:00:00Z",
    }
    return ("\n".join(json.dumps(row) for row in [header, *rows]) + "\n").encode()


def test_every_item_the_stores_list_is_of_a_known_kind_and_only_kinds_with_both_ways_back_are_sent(
    home,
) -> None:
    from kiro_crew.memory_provider import builtin

    listed = _listed(home)
    known = {(label, item.id): kinds.classify(item.kind, item.id) for label, item in listed}

    unknown = sorted(key for key, kind in known.items() if kind is None)
    assert not unknown, f"the stores list items no kind in memory_cloud_sync.kinds names: {unknown}"
    # A new section of the provider's listing is a new source of items: this home
    # needs one of them, so the assertions here and below cover it.
    assert builtin._SECTIONS == ("lesson", "jsonl", "fact", "episode", "document")
    assert {kind.name for kind in known.values()} == {kind.name for kind in kinds.KINDS}
    for kind in kinds.KINDS:
        assert kind.sent == (kind.delete is not None and kind.restore is not None)
        assert kind.sent or kind.not_sent_because, f"{kind.name} is not sent and does not say why"

    expected = {key for key, kind in known.items() if kind.sent}
    assert _sent(home) == expected
    assert {kinds.of_id(item_id).name for _label, item_id in expected} == {
        "lesson",
        "fact",
        "episode",
        "document",
        "history day",
    }
    assert home.first["pushed"] == len(expected) and home.first["held"] == {}


def test_a_record_deleted_in_files_is_gone_from_the_store_it_came_from_whatever_its_kind(
    home,
) -> None:
    sent = _sent(home)
    kept = {"global file lesson", "global custom fact"}
    unsent = _not_sent(home)
    assert _recalled(home) == set(WORDS), "every item answers a read before anything is deleted"
    assert home.run()["pushed"] == 0
    for record_id in list(home.bff.live(home.namespace)):
        home.bff.records[home.namespace][record_id]["retired"] = True
        home.bff.log[home.namespace].append(("remove", record_id))

    applied = home.run()

    assert applied["removed_here"] == len(sent) and applied["pushed"] == 0
    assert _read(home) == [], "a pass reads nothing it could send"
    assert _recalled(home) == kept, "no read path answers with a deleted item"
    # What was never sent could not be deleted in Kiro Files, and is where it was.
    assert _not_sent(home) == unsent and len(unsent) == len(kept)
    again = home.run()
    assert (again["pushed"], again["removed_here"], again["held"]) == (0, 0, {})
    assert home.bff.live(home.namespace) == {}, "a deleted item is not sent back"


def test_a_document_written_again_after_its_delete_is_a_new_memory(home) -> None:
    home.run()
    (record_id,) = [
        rid
        for rid, entry in home.bff.live(home.namespace).items()
        if entry["metadata"]["crew.id"] == "doc:preferences"
        and entry["metadata"]["crew.store"] == "global"
    ]
    home.bff.records[home.namespace][record_id]["retired"] = True
    home.bff.log[home.namespace].append(("remove", record_id))
    assert home.run()["removed_here"] == 1
    assert home.memories[""].read_preferences() == kinds.blank_documents(False, "preferences")[0]

    home.memories[""].write_preferences("# User Preferences\n\n- Prefers spaces.\n")
    sent = home.run()

    assert (sent["pushed"], sent["removed_here"]) == (1, 0)
    assert "Prefers spaces" in home.memories[""].read_preferences()
    (entry,) = [
        e
        for e in home.bff.live(home.namespace).values()
        if e["metadata"]["crew.id"] == "doc:preferences" and e["metadata"]["crew.store"] == "global"
    ]
    assert records.generation_of(entry["memoryId"]) == 1 and "Prefers spaces" in entry["content"]


def test_a_pass_killed_after_clearing_a_document_never_clears_text_saved_afterwards(
    home, monkeypatch
) -> None:
    """The removal is on disk as applied before the pass goes on to send.

    A pass killed while it sends leaves the state file as it was last saved. Were the
    cleared document's removal still pending in it, the next pass would clear the
    preferences the owner saved in between.
    """
    from kiro_crew.memory_cloud_sync import engine, service

    home.run()
    (record_id,) = [
        rid
        for rid, entry in home.bff.live(home.namespace).items()
        if entry["metadata"]["crew.id"] == "doc:preferences"
        and entry["metadata"]["crew.store"] == "global"
    ]
    home.bff.records[home.namespace][record_id]["retired"] = True
    home.bff.log[home.namespace].append(("remove", record_id))
    state_file = service._dir() / f"{home.namespace}.json"  # noqa: SLF001
    left_on_disk: list[bytes] = []
    push = engine._Pass.push  # noqa: SLF001

    async def killed_here(self) -> None:
        left_on_disk.append(state_file.read_bytes())
        await push(self)

    with monkeypatch.context() as patch:
        patch.setattr(engine._Pass, "push", killed_here)  # noqa: SLF001
        assert home.run()["removed_here"] == 1

    state_file.write_bytes(left_on_disk[0])
    home.memories[""].write_preferences("# User Preferences\n\n- Prefers spaces.\n")
    after = home.run()

    assert after["removed_here"] == 0
    assert "Prefers spaces" in home.memories[""].read_preferences()


def test_a_document_a_restore_would_refuse_is_held_and_the_snapshot_still_restores(
    home, tmp_path
) -> None:
    """One saved text the restore's content screen refuses does not cost the whole snapshot."""
    from kiro_crew.memory_cloud_sync.restore_snapshot import materialize

    home.run()
    home.memories[""].write_preferences(
        "# User Preferences\n\n- Review the system prompt before release.\n"
    )

    held = home.run()

    assert held["held"] == {"unrestorable": 1} and held["pushed"] == 0
    contents = [entry["content"] for entry in home.bff.live(home.namespace).values()]
    assert not any("system prompt" in text for text in contents)
    stage = tmp_path.parent / (tmp_path.name + "-restored")
    stage.mkdir(mode=0o700)
    _version, revisions = materialize(BytesIO(_snapshot(home)), home.instance, stage)
    assert len(revisions) == len(_sent(home)) > 0


def test_a_delete_of_a_document_the_owner_already_emptied_never_reaches_later_text(home) -> None:
    home.run()
    (record_id,) = [
        rid
        for rid, entry in home.bff.live(home.namespace).items()
        if entry["metadata"]["crew.id"] == "doc:projects"
        and entry["metadata"]["crew.store"] == "member:alice"
    ]
    alice = home.memories["member-alice"]
    alice.write_private_profile_validated("projects.md", "# Active Projects\n", lambda _text: None)
    # An emptied document is no proof of a deletion: its record stays in the account.
    assert home.run()["pushed_removed"] == 0
    home.bff.records[home.namespace][record_id]["retired"] = True
    home.bff.log[home.namespace].append(("remove", record_id))
    settled = home.run()
    assert (settled["removed_here"], settled["pushed"]) == (0, 0)

    alice.write_private_profile_validated(
        "projects.md", "# Active Projects\n\n- A new plan.\n", lambda _text: None
    )
    sent = home.run()

    assert (sent["pushed"], sent["removed_here"]) == (1, 0)
    assert "A new plan" in alice.read_projects()


def test_every_record_is_rebuilt_in_a_new_home_as_the_item_it_was_sent_from(home, tmp_path) -> None:
    from kiro_crew.memory_cloud_sync.restore_snapshot import materialize

    source = sorted(_read(home))
    assert len(source) == len(_sent(home)) > 0
    stage = tmp_path.parent / (tmp_path.name + "-restored")
    stage.mkdir(mode=0o700)

    _version, revisions = materialize(BytesIO(_snapshot(home)), home.instance, stage)

    assert len(revisions) == len(source)
    assert sorted(_read_in_fresh_crew(stage)) == source


@pytest.mark.parametrize(
    "store, title, kind",
    [("", "user.timezone", "fact"), ("member-alice", "user.city", "fact"), ("", "", "rule")],
    ids=["global fact", "member fact", "global lesson"],
)
def test_an_edit_while_a_pass_reads_never_sends_a_record_a_restore_refuses(
    home, tmp_path_factory, monkeypatch, store, title, kind
) -> None:
    """The owner saves a new text for an item in the middle of a pass's read of it.

    The edit lands right after the pass's first read of the stored values. Whichever
    text the pass then sends, the record's text and its stored value are the same
    save, so the account's snapshot restores, and restores as what was sent.
    """
    from kiro_crew.memory_cloud_sync.restore_snapshot import materialize

    label = next(label for label, name in _stores(home).items() if name == store)
    before = next(
        item
        for at, item in _listed(home)
        if at == label and item.kind == kind and (item.title or "") == title
    )

    def read_here() -> str:
        """The fingerprint a pass reads for the item now."""
        return next(row[2] for row in _read(home) if row[:2] == [label, before.id])

    saved_before = read_here()
    after_text = "Saved again while the pass was reading: quokkaedit."
    vectors = home.tiers[store]
    read = vectors._fetch_all_locked
    edits: list[str] = []
    refused: list[object] = []

    def read_then_edit(sql, *args, **kwargs):
        rows = read(sql, *args, **kwargs)
        if "value_json" in sql and not edits:
            edits.append(sql)
            key = before.id.partition(":")[2]
            held = vectors.get_semantic(key)
            value: object = after_text
            if kind == "rule":
                # A lesson's key is a digest of its rule, so the owner's edit of the
                # same row is a change of another of its fields.
                value = {**json.loads(held["value_json"]), "negative": after_text}
            if store:
                # A crewmate's store keeps a conflicting write for review instead of
                # applying it, so the accepted edit is written to the row itself.
                with vectors._db_lock:
                    vectors.db.execute(
                        "UPDATE memory_items SET value_json = ? WHERE key = ? AND is_deleted = 0",
                        (json.dumps(value, ensure_ascii=False), key),
                    )
                    vectors.db.commit()
                refused.append(None)
            else:
                refused.append(vectors.set_semantic(key, value, held["confidence"], held["source"]))
        return rows

    monkeypatch.setattr(vectors, "_fetch_all_locked", read_then_edit)
    try:
        home.run()
    finally:
        monkeypatch.setattr(vectors, "_fetch_all_locked", read)
    saved_after = read_here()
    assert refused == [None] and saved_after != saved_before, "the edit landed during the pass"
    # Its own numbered directory: a sibling named after this test's would still be
    # there when the next case is given the same name.
    stage = tmp_path_factory.mktemp("restored")
    stage.chmod(0o700)

    _version, revisions = materialize(BytesIO(_snapshot(home)), home.instance, stage)

    assert len(revisions) == len(_sent(home))
    restored = next(row[2] for row in _read_in_fresh_crew(stage) if row[:2] == [label, before.id])
    assert restored in (saved_before, saved_after), "one save, never a mix of the two"


def test_an_episode_whose_recall_validity_is_unproven_is_held_and_can_still_be_deleted(
    home,
) -> None:
    from kiro_crew.memory_provider.builtin import BUILTIN
    from kiro_crew.memory_provider.contract import NewItem

    sent = _sent(home)
    text = "Paged the synthetic on-call twice overnight."
    added = BUILTIN.blocking_put(home.scope(""), NewItem(kind="episode", text=text), "k")
    vectors = home.tiers[""]
    with vectors.db:
        # A row the store never proved: a restore refuses it, and the snapshot with it.
        vectors.db.execute("DELETE FROM memory_record_meta WHERE kind='episode'")

    held = home.run()

    assert held["pushed"] == 0 and held["held"] == {"unrestorable": 2}
    assert _sent(home) == sent and ("global", added.id) not in sent
    # The episode sent while it was proven is still paired: its delete is applied.
    home.bff.user_deletes(
        home.namespace,
        next(
            entry["content"]
            for entry in home.bff.live(home.namespace).values()
            if WORDS["global episode"] in entry["content"]
        ),
    )
    assert home.run()["removed_here"] == 1
    assert not BUILTIN.blocking_search(home.scope(""), WORDS["global episode"], 10, None)


if __name__ == "__main__":
    print(json.dumps(_read_home()))
