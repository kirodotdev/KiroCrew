"""Dashboard restore: stage privately, then activate under the gateway lock at boot.

The home is the member-memory fixture's: the Global V1 database and two crewmates'
private Memory V2 databases, all open the way a gateway keeps them. The snapshot comes
from a stand-in for ``RestoreRemote``; nothing here reads a vault or opens a socket.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from member_memory_helpers import env  # noqa: F401 -- a fixture used by name
from memory_cloud_sync_helpers import FakeBff, fake_login, refuse_sync
from test_memory_cloud_sync_restore import OWNER, SOURCE, VERSION, _jsonl
from test_memory_cloud_sync_restore_stores import UPDATED, _doc, _fact, _lesson

from kiro_crew import memory_stores, sandbox_memory_generation
from kiro_crew import snapshot as snapshot_facade
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.config import loader
from kiro_crew.context import ContextBuilder
from kiro_crew.gateway_lock import GatewayLock
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_cloud_sync import (
    cloud,
    control,
    engine,
)
from kiro_crew.memory_cloud_sync import instance as sync_instance
from kiro_crew.memory_cloud_sync import (
    records,
    restore,
    restore_layout,
    restore_live,
    restore_record,
    restore_remote,
    service,
)
from kiro_crew.memory_cloud_sync.restore_snapshot import InvalidSnapshot
from kiro_crew.memory_generation import memory_home
from kiro_crew.memory_provider.builtin import BUILTIN
from kiro_crew.memory_provider.contract import NewItem, ProviderScope
from kiro_crew.sqlite_uri import read_only_uri
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout, finished
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database

pytestmark = pytest.mark.skipif(os.name != "posix", reason="the load requires POSIX publication")

EPISODE_ID = "episode:4719f366-0677-11ef-9262-0242ac120002"
EPISODE_TEXT = "The synthetic billing job finished before midnight."


def _episode(label: str = "member:alice") -> dict:
    row = _fact(label)
    native = {"conversation_id": "conv-7", "session_key": "session:billing", "confidence": 0.6}
    proof = {"status": "active", "valid_from": "", "valid_until": ""}
    row.update(
        id=records.remote_id(label, EPISODE_ID, 0), title="", content=EPISODE_TEXT, scopes=[]
    )
    row["summary"] = EPISODE_TEXT
    row["metadata"] = {
        "crew.sync": "1",
        "crew.store": label,
        "crew.kind": "episode",
        "crew.id": EPISODE_ID,
        "crew.source": "extraction",
        "crew.session_key": "session:billing",
        "crew.tags": '["billing"]',
        "crew.importance": "0.7",
        "crew.episode": json.dumps(native),
        "crew.record_meta": json.dumps(proof),
        "crew.created_at": row["metadata"]["crew.created_at"],
        "crew.updated_at": row["metadata"]["crew.updated_at"],
    }
    return row


#: The same key in the Global store and in a private store, with different values.
ROWS = [
    _fact(),
    _fact("member:alice", raw='"Central time"'),
    _lesson("member:alice", "rule"),
    _lesson("global", "finding"),
    _fact("global", "pref.layout", '{"custom field" : [0, false, "café"]}'),
    _episode(),
    _doc("preferences"),
    _doc("history"),
]


class Remote:
    """The pinned sign-in's view of one account: a catalog, one snapshot, a final check."""

    def __init__(self, data: bytes, *, owner=OWNER, final=None, catalog=None) -> None:
        self.data, self.owner = data, owner
        self.final = owner if final is None else final
        self.listed = catalog if catalog is not None else {SOURCE: ("Old laptop", 1_800_000_000)}
        self.downloads = 0
        self.checks: list = []
        #: What the account answers for one registration instead of ``owner``: another
        #: owner's binding, or the error to raise. Keyed by instance id.
        self.registrations: dict = {}
        self.lookups: list = []

    async def catalog(self):
        return dict(self.listed)

    async def download(self, instance_id, write):
        self.downloads += 1
        await write(self.data)
        return self.owner

    async def registered_owner(self, instance_id):
        self.lookups.append(instance_id)
        answer = self.registrations.get(instance_id, self.owner)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def verify_unchanged(self, instance_id, version, *, record_revisions):
        self.checks.append((instance_id, version, dict(record_revisions)))
        if isinstance(self.final, Exception):
            raise self.final
        return self.final


@pytest.fixture(name="home")
def registered_destination(env, monkeypatch, request):  # noqa: F811 -- the imported fixture
    """Default to a real, confirmed sync registration in this synthetic home."""
    monkeypatch.setattr(service, "_shared_crew", lambda: False)
    # These tests are about staging and activation, on any host. Whether this host
    # has Crew's native sandbox is test_sandbox_memory_generation.py's subject.
    monkeypatch.setattr(
        sandbox_memory_generation, "require_generation_publication_platform", lambda: None
    )
    vault = _Vault(["gen"])
    _real_sign_in_check(monkeypatch, vault)
    monkeypatch.setattr(service, "_sign_in", vault.signin_generation)
    bff = FakeBff(owner_binding=OWNER)
    fake_login(monkeypatch, bff)
    monkeypatch.setattr(engine, "WRITE_PAUSE_SECS", 0.0)
    state = SimpleNamespace(
        remote=None, tiers=env.tiers, path=env.home, bff=bff, vault=vault, booting=False
    )

    def memory_for(memory_store=None, **_kwargs):
        name = memory_store or ""
        workspace = memory_stores.resolve_store_path(name).parent if name else None
        return MemoryStore(workspace, memory_version=2 if name else 1, vector_store=env.tiers[name])

    monkeypatch.setattr(ContextBuilder, "get_memory_for", staticmethod(memory_for))
    monkeypatch.setattr(
        ContextBuilder,
        "get_lessons_for",
        staticmethod(lambda **_: SimpleNamespace(load_all=lambda: [])),
    )

    async def login():
        # A gateway start reads this machine only. Capturing a credential there is the
        # first step of any request, so it fails the test instead of answering.
        assert not state.booting, "a gateway start asked for a Kiro credential"
        assert state.remote is not None
        return state.remote

    monkeypatch.setattr(restore, "_login", login)

    def load(rows=ROWS, source=SOURCE, remote=None, migrating=False, **header):
        state.remote = remote or Remote(_jsonl(rows, **header))
        return asyncio.run(restore_live.load(source, migrating))

    def refused(**kwargs) -> str:
        with pytest.raises(restore_live.LoadRefused) as caught:
            load(**kwargs)
        return caught.value.code

    def activate():
        sent, waited = list(bff.calls), vault.waited
        state.booting = True
        try:
            with GatewayLock(env.home) as lock:
                restore_live.activate_pending(lock)
        finally:
            state.booting = False
        assert bff.calls == sent, "a gateway start called the Kiro service"
        assert vault.waited == waited, "a gateway start waited for the sign-out lock"

    def close_stores():
        for tier in env.tiers.values():
            tier.close()
        env.tiers.clear()

    def reopen():
        # Simulate gateway startup, without redirecting an old connection to a new DB.
        close_stores()
        config = loader.KiroCrewConfig.load()
        db = VectorMemoryStore(config=config)
        db.init()
        env.tiers[""] = db
        for name, info in config.memory_stores.items():
            if name != "default":
                env.tiers[name] = open_member_database(
                    memory_stores.resolve_store_path(name),
                    member_id=info.owner_member_id,
                    store_id=name,
                )

    state.load, state.refused, state.activate = load, refused, activate
    state.close_stores, state.reopen = close_stores, reopen
    registration = getattr(request, "param", "confirmed")
    if registration == "confirmed":
        result = asyncio.run(service.run_round())
        assert not result.get("error") and not result["stopped"], result
        state.own_id = result["instance"]["id"]
        assert sync_instance.recorded(service._dir()).owner_binding == OWNER
    elif registration == "unconfirmed":
        sync_instance.load_or_create(service._dir(), credential_pin="a" * 64, sign_in="gen")
    else:
        assert registration == "missing"
    bff.calls.clear()
    return state


def _scope(store: str) -> ProviderScope:
    member = store.removeprefix("member-") if store != "default" else None
    return ProviderScope(store, member, "persistent", "test")


def _get(store: str, item_id: str):
    return BUILTIN.blocking_get(_scope(store), item_id)


def _raw(home, store: str, key: str) -> str:
    return home.tiers["" if store == "default" else store].get_semantic(key)["value_json"]


def _fingerprint(path: Path) -> dict:
    """Every file of the home that holds memory, config or sync state, by content."""
    found = {}
    for file in sorted(path.rglob("*")):
        relative = file.relative_to(path).as_posix()
        if not file.is_file() or relative.startswith(("transfer-staging", "config-provenance")):
            continue
        if relative == "config.json":
            # A config write stamps when it happened; what is declared is what counts.
            declared = json.loads(file.read_text())
            declared.pop("meta", None)
            found[relative] = declared
            continue
        if file.name.endswith((".lock", "-shm", "-wal")) or "/." in "/" + relative:
            continue
        if file.suffix == ".db":
            with closing(sqlite3.connect(read_only_uri(file), uri=True)) as db:
                tables = [
                    name
                    for (name,) in db.execute(
                        "SELECT name FROM sqlite_schema WHERE type='table' "
                        "AND name IN ('semantic_memory','episodic_memories','memory_items',"
                        "'memory_history','memory_record_meta','memory_meta')"
                    )
                ]
                found[relative] = {
                    t: db.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in tables
                }
        else:
            found[relative] = file.read_bytes()
    return found


def test_the_whole_instance_is_visible_after_boot_each_store_apart(home) -> None:
    assert home.load()["loaded"] == len(ROWS)
    assert _get("default", "fact:user.timezone") is None
    home.close_stores()
    home.activate()
    home.reopen()

    # The same key, read back from each store through the provider the gateway uses.
    assert _get("default", "fact:user.timezone").text == "Pacific time"
    assert _get("member-alice", "fact:user.timezone").text == "Central time"
    assert _raw(home, "default", "user.timezone") == '"Pacific time"'
    assert _raw(home, "member-alice", "user.timezone") == '"Central time"'
    assert _raw(home, "default", "pref.layout") == '{"custom field" : [0, false, "café"]}'
    assert BUILTIN.blocking_get(_scope("member-bob"), "fact:user.timezone") is None

    for row in ROWS[:6]:
        meta = row["metadata"]
        store = "default" if meta["crew.store"] == "global" else "member-alice"
        item = _get(store, meta["crew.id"])
        assert (item.id, item.kind, item.text) == (
            meta["crew.id"],
            meta["crew.kind"],
            row["content"],
        )
        assert list(item.scopes) == row["scopes"] and (item.title or "") == row["title"]
        # The provider shows an episode's creation time only; its row is read below.
        for name in ("created_at",) if item.kind == "episode" else ("created_at", "updated_at"):
            stamp = datetime.fromisoformat(meta["crew." + name]).timestamp()
            assert getattr(item, name) == stamp
    episode = home.tiers["member-alice"]._fetch_one_locked(
        "SELECT conversation_id, session_key, tags, importance, confidence, source, updated_at "
        "FROM memory_items WHERE id = ?",
        (EPISODE_ID.removeprefix("episode:"),),
    )
    assert tuple(episode) == (
        "conv-7",
        "session:billing",
        '["billing"]',
        0.7,
        0.6,
        "extraction",
        UPDATED,
    )

    memory = memory_home(home.path) / "workspace" / "memory"
    assert (memory / "preferences.md").read_bytes() == _doc("preferences")["content"].encode()
    assert (memory / "history" / "2026-11-08.md").read_text() == "Activity on Sunday.\n"

    record = restore_live.read_record()
    assert (record["state"], record["source_id"], record["count"]) == ("loaded", SOURCE, len(ROWS))
    saved = sync_instance.recorded(service._dir())
    assert (
        saved.source_id == SOURCE
        and saved.owner_binding == OWNER
        and saved.id == home.own_id != SOURCE
    )
    assert not list((home.path / "transfer-staging").glob("*"))
    # Asked once, when the load was confirmed. The gateway start asked nothing.
    assert home.remote.checks == [(SOURCE, VERSION, {r["id"]: r["revision"] for r in ROWS})]
    assert home.remote.lookups == [home.own_id]


def test_a_crewmate_this_home_does_not_have_gets_a_private_store_as_a_restored_home_does(home):
    rows = [_fact(), _fact("member:carol", raw='"Mountain time"'), _lesson("member:carol", "rule")]
    assert home.load(rows)["crewmates_added"] == 1
    assert "carol" not in loader.KiroCrewConfig.load().agents
    home.close_stores()
    home.activate()
    home.reopen()
    config = json.loads(loader.config_path().read_text())
    agent = config["agents"]["carol"]
    name = agent["memory_store"]
    assert agent["member_id"] == agent["display_name"] == "carol"
    assert config["memory_stores"][name] == {
        "memory_version": 2,
        "owner_member_id": "carol",
        "owner_member": "carol",
    }
    directory = memory_home(home.path) / "memory_stores" / name
    assert (directory / "memory" / "preferences.md").read_text() == "# Member Preferences\n"
    assert all(p.stat().st_mode & 0o077 == 0 for p in directory.rglob("*"))
    with closing(sqlite3.connect(read_only_uri(directory / "memory.db"), uri=True)) as db:
        found = db.execute("SELECT key, value_json FROM semantic_memory ORDER BY key").fetchall()
    assert [key for key, _ in found] == ["lesson.original42", "user.timezone"]
    assert found[1][1] == '"Mountain time"'
    # The crewmates the home had keep their own stores and rows.
    assert config["agents"]["alice"]["memory_store"] == "member-alice"
    assert _get("member-alice", "fact:user.timezone") is None


# ── who is signed in ─────────────────────────────────────────────────────────


class _Vault:
    """The vault's sign-in as the terminal restore's own check reads it."""

    def __init__(self, generations) -> None:
        self.generations = list(generations)
        self.held_elsewhere = False  # another command holds the sign-out lock
        self.waited = 0  # acquisitions that would wait for that holder

    def with_signout_lock(self, action):
        self.waited += 1
        action()

    def try_with_signout_lock(self, action):
        if self.held_elsewhere:
            return False
        action()
        return True

    def signin_generation(self):
        return self.generations.pop(0) if len(self.generations) > 1 else self.generations[0]

    def resolve(self):
        return SimpleNamespace(is_usable=lambda: True, identity="identity_center")

    def refresh_rejected_strict(self, identity):
        return False

    def refused_in_process(self, token):
        return False


def _real_sign_in_check(monkeypatch, vault) -> None:
    from kiro_crew import cli_setup_restore

    # Exercise the real generation checks without consulting the host vault.
    monkeypatch.setattr(cli_setup_restore, "default_token_store", lambda: vault)


def test_nobody_signed_in_lists_nothing_and_loads_nothing(home, monkeypatch) -> None:
    before = _fingerprint(home.path)
    _real_sign_in_check(monkeypatch, _Vault([""]))
    home.remote = Remote(_jsonl(ROWS))
    monkeypatch.setattr(restore, "_login", lambda: pytest.fail("no credential may be captured"))
    assert asyncio.run(restore_live.sources(False)) == ([], restore_live.NOT_SIGNED_IN)
    with pytest.raises(restore_live.LoadRefused, match=restore_live.NOT_SIGNED_IN):
        asyncio.run(restore_live.load(SOURCE, False))
    assert home.remote.downloads == 0 and _fingerprint(home.path) == before


@pytest.mark.parametrize("how", ["setting", "policy"])
def test_a_crew_with_account_sync_off_lists_nothing_and_asks_the_service_nothing(
    home, monkeypatch, how
) -> None:
    """The reason reaches the page; the vault is not read and no credential is captured."""
    code = refuse_sync(monkeypatch, home.path, how)
    before = _fingerprint(home.path)
    home.remote = Remote(_jsonl(ROWS))
    monkeypatch.setattr(restore, "_login", lambda: pytest.fail("no credential may be captured"))
    monkeypatch.setattr(
        home.vault, "signin_generation", lambda: pytest.fail("the vault may not be read")
    )

    assert asyncio.run(restore_live.sources(False)) == ([], code)
    with pytest.raises(restore_live.LoadRefused, match=code):
        asyncio.run(restore_live.load(SOURCE, False))

    assert home.remote.downloads == 0 and home.remote.lookups == []
    assert home.bff.calls == [] and _fingerprint(home.path) == before


def test_settings_that_cannot_be_read_make_the_load_unavailable(home, monkeypatch) -> None:
    monkeypatch.setattr(control, "refusal", lambda **_: control.UNREADABLE)
    monkeypatch.setattr(restore, "_login", lambda: pytest.fail("no credential may be captured"))

    assert asyncio.run(restore_live.sources(False)) == ([], restore_live.UNAVAILABLE)


def test_a_host_that_cannot_restore_is_told_before_anything_else_is_read(home, monkeypatch) -> None:
    monkeypatch.setattr(control, "host_can_restore", lambda: False)
    monkeypatch.setattr(control, "refusal", lambda **_: pytest.fail("asked past the host check"))
    monkeypatch.setattr(restore, "_login", lambda: pytest.fail("no credential may be captured"))

    assert asyncio.run(restore_live.sources(False)) == ([], restore_live.UNSUPPORTED)
    assert home.refused() == restore_live.UNSUPPORTED


def test_a_workload_identity_is_not_a_persons_sign_in(home, monkeypatch) -> None:
    from kiro_crew import workload_identity

    monkeypatch.setattr(workload_identity, "active", lambda *_a, **_k: True)
    assert asyncio.run(restore_live.sources(False)) == ([], restore_live.NOT_SIGNED_IN)
    assert home.refused() == restore_live.NOT_SIGNED_IN


def test_a_sign_in_that_changed_while_the_snapshot_was_fetched_loads_nothing(
    home, monkeypatch
) -> None:
    before = _fingerprint(home.path)
    # Captured as "first", still "first" after the capture, another person's at the write.
    _real_sign_in_check(monkeypatch, _Vault(["first", "first", "second"]))
    remote = Remote(_jsonl(ROWS))

    async def login():
        return remote

    monkeypatch.setattr(restore, "_login", login)
    with pytest.raises(restore_live.LoadRefused, match=restore_live.SIGN_IN_CHANGED):
        asyncio.run(restore_live.load(SOURCE, False))
    assert remote.downloads == 1 and _fingerprint(home.path) == before


# ── the list ─────────────────────────────────────────────────────────────────


def test_the_list_is_the_accounts_other_instances_newest_sync_first(home) -> None:
    home.remote = Remote(
        b"",
        catalog={
            home.own_id: ("This Crew", 1_800_000_500),
            SOURCE: ("Old laptop", 1_800_000_000),
            "d" * 32: ("Desk", 1_800_000_900),
            "e" * 32: ("https://example.invalid/?token=x", None),
        },
    )
    instances, reason = asyncio.run(restore_live.sources(False))
    assert reason == ""
    assert instances == [
        {"id": "d" * 32, "name": "Desk", "synced_at": 1_800_000_900},
        {"id": SOURCE, "name": "Old laptop", "synced_at": 1_800_000_000},
        # A label that is not safe to show is withheld; the instance is still listed.
        {"id": "e" * 32, "name": "", "synced_at": None},
    ]


def test_an_account_with_no_other_instance_says_so(home) -> None:
    home.remote = Remote(b"", catalog={home.own_id: ("This Crew", 1)})
    assert asyncio.run(restore_live.sources(False)) == ([], restore_live.NO_INSTANCES)
    home.remote = Remote(b"", catalog={})
    assert asyncio.run(restore_live.sources(False)) == ([], restore_live.NO_INSTANCES)


# ── refusals: the home is left exactly as it was ─────────────────────────────


def _put(store: str, item: NewItem) -> str:
    result = BUILTIN.blocking_put(_scope(store), item, "k")
    assert result.outcome == "inserted", result
    return result.id


def test_a_home_that_holds_memory_of_its_own_is_refused(home) -> None:
    _put("member-bob", NewItem(kind="fact", text="bob's own", title="user.bob"))
    before = _fingerprint(home.path)
    # bob is not even in the snapshot: any memory of the home's own refuses the load.
    assert home.refused() == restore_live.NOT_EMPTY
    assert home.remote.downloads == 0 and _fingerprint(home.path) == before
    assert asyncio.run(restore_live.sources(False)) == ([], restore_live.NOT_EMPTY)


def test_a_memory_the_home_saved_and_deleted_still_counts(home) -> None:
    item_id = _put("default", NewItem(kind="fact", text="short lived", title="user.gone"))
    assert BUILTIN.blocking_delete(_scope("default"), item_id).outcome == "deleted"
    assert _get("default", item_id) is None
    assert home.refused() == restore_live.NOT_EMPTY


@pytest.mark.parametrize(
    "relative, content, allowed",
    [
        (
            "workspace/memory/preferences.md",
            "# User Preferences\n\n<!-- Learned from conversations -->\n",
            True,
        ),
        (
            "workspace/memory/projects.md",
            "# Active Projects\n\n<!-- Current work context -->\n",
            True,
        ),
        ("memory_stores/member-alice/memory/preferences.md", "# Member Preferences\n", True),
        ("workspace/memory/preferences.md", "# User Preferences\n\n- Likes tea.\n", False),
        ("memory_stores/member-bob/memory/projects.md", "# Member Projects\n\nShip it.\n", False),
        ("workspace/memory/history/2026-12-01.md", "A day of work.\n", False),
        ("lessons.jsonl", '{"rule": "an old file-only lesson"}\n', False),
    ],
)
def test_empty_means_nothing_but_the_seeded_anchors(home, relative, content, allowed) -> None:
    target = home.path / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    if allowed:
        assert home.load()["loaded"] == len(ROWS)
    else:
        before = _fingerprint(home.path)
        assert home.refused() == restore_live.NOT_EMPTY
        assert home.remote.downloads == 0 and _fingerprint(home.path) == before


def test_a_second_load_is_refused_and_changes_nothing(home) -> None:
    home.load()
    home.close_stores()
    home.activate()
    before = _fingerprint(home.path)
    assert home.refused() == restore_live.ALREADY_LOADED
    assert home.refused(source="d" * 32) == restore_live.ALREADY_LOADED
    assert home.remote.downloads == 0 and _fingerprint(home.path) == before
    instances, reason = asyncio.run(restore_live.sources(False))
    assert (instances, reason) == ([], restore_live.ALREADY_LOADED)
    assert restore_live.loaded_summary(restore_live.read_record())["count"] == len(ROWS)


def test_a_shared_crew_is_refused(home, monkeypatch) -> None:
    monkeypatch.setattr(service, "_shared_crew", lambda: True)
    assert home.refused() == restore_live.SHARED_CREW
    assert asyncio.run(restore_live.sources(False)) == ([], restore_live.SHARED_CREW)
    assert home.remote.downloads == 0


def test_a_store_a_memory_provider_replaces_is_refused(home, monkeypatch) -> None:
    from kiro_crew.memory_provider import resolver

    replaced: set = set()
    monkeypatch.setattr(
        resolver,
        "builtin_background_allowed",
        lambda store=None, config=None: (store or "default") not in replaced,
    )
    for store in ("default", "member-bob"):
        replaced.clear()
        replaced.add(store)
        assert home.refused() == restore_live.PROVIDER_MANAGED
        assert asyncio.run(restore_live.sources(False)) == ([], restore_live.PROVIDER_MANAGED)
        assert home.remote.downloads == 0


def test_an_unsupported_home_logs_which_check_refused_and_nothing_of_the_home(
    home, monkeypatch, caplog
) -> None:
    """``unsupported`` stands for dozens of layout checks; the log names the one that refused."""

    def unrecognized(config, stores):
        restore_layout._refuse()

    monkeypatch.setattr(restore_layout, "fingerprint", unrecognized)
    with caplog.at_level("INFO", logger="kiro_crew.memory_cloud_sync"):
        assert restore_live.availability(False) == restore_live.UNSUPPORTED
    (line,) = [
        record.getMessage()
        for record in caplog.records
        if "memory load refused" in record.getMessage()
    ]
    assert re.fullmatch(
        r"memory load refused: unsupported \(test_memory_cloud_sync_restore_live\.py:\d+\)", line
    )

    # A direct raise names itself, and the shared helper's own frame is never the answer.
    try:
        raise restore_live.LoadRefused(restore_live.UNSUPPORTED)
    except restore_live.LoadRefused as refusal:
        assert restore_live.refusing_check(refusal).startswith(
            "test_memory_cloud_sync_restore_live.py:"
        )
    assert restore_live.refusing_check(restore_live.LoadRefused(restore_live.UNSUPPORTED)) == ""


@pytest.mark.parametrize("migrating", [True, None])
def test_the_boot_migration_or_memory_that_has_not_started_is_refused(home, migrating) -> None:
    assert home.refused(migrating=migrating) == restore_live.MIGRATION_RUNNING
    assert asyncio.run(restore_live.sources(migrating)) == ([], restore_live.MIGRATION_RUNNING)
    assert home.remote.downloads == 0


def test_the_choice_must_be_another_instance_of_the_list(home) -> None:
    assert home.refused(source=home.own_id) == restore_live.OWN_INSTANCE
    for bad in ("", "../" + "a" * 29, "A" * 32, "a" * 31, "a" * 32 + "\n"):
        assert home.refused(source=bad) == restore_live.INVALID_INSTANCE
    assert home.remote.downloads == 0


@pytest.mark.parametrize("home", ["missing", "unconfirmed"], indirect=True)
def test_a_home_without_confirmed_registration_cannot_stage(home) -> None:
    before = _fingerprint(home.path)
    assert home.refused() == restore_live.SYNC_PENDING
    assert home.remote.downloads == 0 and _fingerprint(home.path) == before


def test_a_crewmate_of_that_name_without_private_memory_is_a_conflict(home) -> None:
    def add_member(config):
        config["agents"]["carol"] = {"memory_store": "default"}
        return config

    loader.update_config_locked(mutate=add_member)
    before = _fingerprint(home.path)
    assert home.refused(rows=[_fact("member:carol")]) == restore_live.CREWMATE_CONFLICT
    assert _fingerprint(home.path) == before


# ── a snapshot that must not be loaded ───────────────────────────────────────


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xff\n",
        b"{}\n",
        _jsonl([], instanceId="d" * 32),
        _jsonl([], format="kiro-crew-memory/2"),
        _jsonl([], count=20001),
        _jsonl([], count=1),
        _jsonl([_fact()], count=0),
        _jsonl([_fact(), _fact()]),
        _jsonl([{**_fact(), "status": "retired"}]),
        _jsonl([{**_fact(), "summary": "Unknown independent meaning"}]),
        _jsonl([_fact(), {**_lesson("member:alice", "rule"), "id": "arbitrary"}]),
        _jsonl([*ROWS, {**_fact("member:bob"), "topic": "unsupported field"}]),
    ],
)
def test_a_malformed_over_limit_or_unsupported_snapshot_loads_nothing(home, data) -> None:
    before = _fingerprint(home.path)
    remote = Remote(data)
    with pytest.raises(InvalidSnapshot, match="line"):
        home.load(remote=remote)
    assert not remote.checks and _fingerprint(home.path) == before
    assert restore_live.read_record() == {}


@pytest.mark.parametrize("kind", ["conflict", "gone", "not_found", "unavailable"])
def test_a_stale_snapshot_loads_nothing(home, kind) -> None:
    before = _fingerprint(home.path)
    remote = Remote(_jsonl(ROWS), final=cloud.CloudError("ListMemoryChanges", kind))
    with pytest.raises(cloud.CloudError) as caught:
        home.load(remote=remote)
    assert caught.value.kind == kind and len(remote.checks) == 1
    assert _fingerprint(home.path) == before and restore_live.read_record() == {}


def test_a_memory_deleted_in_the_cloud_after_the_snapshot_is_never_loaded(home) -> None:
    """The real freshness check: the snapshot still holds a record the person deleted."""
    from kiro_crew.memory_cloud_sync.restore_remote import RestoreRemote

    deleted = ROWS[0]["id"]
    namespace = records.namespace_for_instance(SOURCE)

    class Account(RestoreRemote):
        def __init__(self) -> None:
            self.asked: list = []

        async def _bff(self, operation, payload):
            self.asked.append(operation)
            if operation == "GetMemory":
                row = records.instance_input(
                    SOURCE, "Old laptop", host="h", version="1", synced_at=1
                )
                row["metadata"][records.META_OWNER_BINDING] = OWNER
                return {
                    "memory": {
                        **row,
                        "memoryId": SOURCE,
                        "namespace": records.INSTANCES_NAMESPACE,
                        "status": "active",
                    }
                }
            if operation == "ListMemories":
                live = [r for r in ROWS if r["id"] != deleted]
                return {
                    "memories": [
                        {"memoryId": r["id"], "status": "active", "revision": r["revision"]}
                        for r in live
                    ]
                }
            return {"namespace": namespace, "from": VERSION, "to": VERSION, "changes": []}

        async def download(self, instance_id, write):
            await write(_jsonl(ROWS))  # Files still serves the older snapshot
            return OWNER

    before = _fingerprint(home.path)
    remote = Account()
    with pytest.raises(cloud.CloudError) as caught:
        home.load(remote=remote)
    assert caught.value.kind == cloud.KIND_CONFLICT and "ListMemories" in remote.asked
    assert _fingerprint(home.path) == before
    assert _get("default", "fact:user.timezone") is None


def test_another_accounts_instance_loads_nothing(home) -> None:
    # This home's own registration is bound to OWNER; the snapshot's owner is someone else.
    before = _fingerprint(home.path)
    for remote in (
        Remote(_jsonl(ROWS), owner="b" * 64),
        Remote(_jsonl(ROWS), final="b" * 64),
        Remote(_jsonl(ROWS), owner="not a binding"),
    ):
        with pytest.raises(cloud.CloudError) as caught:
            home.load(remote=remote)
        assert caught.value.kind == cloud.KIND_ACCOUNT_UNVERIFIED
        assert _fingerprint(home.path) == before


def test_disconnect_does_not_release_store_lock_while_confirmed_load_is_running(home):
    async def run():
        started, finish = asyncio.Event(), asyncio.Event()

        class SlowDownload(Remote):
            async def download(self, instance_id, destination):
                started.set()
                await finish.wait()
                return await super().download(instance_id, destination)

        home.remote = SlowDownload(_jsonl(ROWS))
        caller = asyncio.create_task(restore_live.load(SOURCE, False))
        await await_until(started, what="the download to start")
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert service.store_lock().locked()
        try:
            with pytest.raises(restore_live.LoadRefused) as caught:
                await restore_live.load(SOURCE, False)
            assert caught.value.code == restore_live.IN_PROGRESS
        finally:
            finish.set()

        async def released() -> None:
            async with service.store_lock():
                pass

        await finished(released(), "the store lock to be released")

    asyncio.run(run())
    assert home.remote.downloads == 1 and (home.path / "memory-generation/pending").is_dir()
    assert _get("default", "fact:user.timezone") is None


# ── where the load's file work runs ──────────────────────────────────────────


def _nothing_staged(home) -> None:
    """No published stage, no receipt, and no scratch tree left under the staging root."""
    assert not (home.path / "memory-generation/pending").exists()
    assert not (home.path / "memory-generation/active").exists()
    assert not list((home.path / "transfer-staging").glob("*"))
    assert restore_live.read_record() == {}


class _FileWork:
    """Which thread each piece of a load's file work ran on, while :meth:`watching`.

    Two layers. The named steps are the load's own: pinning the generation parent,
    the scratch tree, the raw download, the build, the digest, the rename. The ``os``
    calls are everything beneath them, so a step added later is seen without a name.
    """

    _OS_CALLS = ("open", "mkdir", "fsync", "unlink", "rmdir", "rename", "replace")

    def __init__(self, monkeypatch) -> None:
        self.threads: dict[str, set[int]] = {}
        self._on = False
        for name in self._OS_CALLS:
            self._call(monkeypatch, os, name, "os." + name)
        self._call(monkeypatch, restore_live, "materialize", "decode the download")
        self._call(monkeypatch, restore_layout, "fingerprint", "inspect the home")
        self._call(monkeypatch, restore_layout, "build", "build the generation")
        self._call(monkeypatch, restore_live, "_flush_home", "flush the generation")
        self._call(monkeypatch, restore_record, "tree_digest", "hash the generation")
        self._call(monkeypatch, restore_live, "rename_noreplace", "publish the generation")
        self._scope(monkeypatch, restore_live, "pinned_generation_parent", "generation parent")
        self._scope(monkeypatch, snapshot_facade, "scratch_tree", "scratch tree")
        real_file, note = restore_live.tempfile.TemporaryFile, self._note

        class Download:
            """The raw download, with the thread of every use recorded."""

            def __init__(self, **kwargs) -> None:
                note("create the download")
                self._file = real_file(**kwargs)

            def __enter__(self):
                self._file.__enter__()
                return self

            def __exit__(self, *exc):
                note("discard the download")
                return self._file.__exit__(*exc)

            def write(self, chunk):
                note("write the download")
                return self._file.write(chunk)

            def seek(self, offset):
                note("rewind the download")
                return self._file.seek(offset)

            def readline(self, limit):
                note("read the download")
                return self._file.readline(limit)

        monkeypatch.setattr(restore_live.tempfile, "TemporaryFile", Download)

    def _note(self, name: str) -> None:
        if self._on:
            self.threads.setdefault(name, set()).add(threading.get_ident())

    def _call(self, monkeypatch, owner, attribute: str, name: str) -> None:
        real = getattr(owner, attribute)

        def recorded(*args, **kwargs):
            self._note(name)
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, attribute, recorded)

    def _scope(self, monkeypatch, owner, attribute: str, name: str) -> None:
        real = getattr(owner, attribute)

        @contextmanager
        def recorded(*args, **kwargs):
            self._note("enter the " + name)
            with real(*args, **kwargs) as value:
                try:
                    yield value
                finally:
                    self._note("leave the " + name)

        monkeypatch.setattr(owner, attribute, recorded)

    @contextmanager
    def watching(self):
        self._on = True
        try:
            yield
        finally:
            self._on = False


_STAGING_STEPS = {
    "enter the generation parent",
    "leave the generation parent",
    "enter the scratch tree",
    "leave the scratch tree",
    "create the download",
    "write the download",
    "rewind the download",
    "read the download",
    "discard the download",
    "decode the download",
    "inspect the home",
    "build the generation",
    "flush the generation",
    "hash the generation",
    "os.open",
    "os.mkdir",
    "os.fsync",
    "os.unlink",
    "os.rmdir",
}


@pytest.mark.parametrize("outcome", ["staged", "refused after the build"])
def test_no_file_work_of_a_load_runs_on_the_event_loop(home, monkeypatch, outcome) -> None:
    """Open, download, build, flush, hash, publish and removal: the loop only awaits."""
    work = _FileWork(monkeypatch)
    final = None if outcome == "staged" else cloud.CloudError("ListMemoryChanges", "conflict")
    home.remote = Remote(_jsonl(ROWS), final=final)
    loop_thread: list[int] = []

    async def run():
        loop_thread.append(threading.get_ident())
        with work.watching():
            return await restore_live.load(SOURCE, False)

    if outcome == "staged":
        assert asyncio.run(run())["loaded"] == len(ROWS)
        assert (home.path / "memory-generation/pending").is_dir()
        expected = _STAGING_STEPS | {"publish the generation"}
    else:
        with pytest.raises(cloud.CloudError):
            asyncio.run(run())
        # The scratch tree removed here is the whole built generation, stores included.
        _nothing_staged(home)
        expected = _STAGING_STEPS
    assert expected <= work.threads.keys(), expected - work.threads.keys()
    on_loop = sorted(name for name, threads in work.threads.items() if loop_thread[0] in threads)
    assert on_loop == []
    assert not list((home.path / "transfer-staging").glob("*"))


class _Streamed(Remote):
    """Answers the snapshot through the real body reader, in chunks, as Files does."""

    def __init__(self, data: bytes, chunk: int = 1024) -> None:
        super().__init__(data)
        self.chunk = chunk
        self.handed = 0

    async def download(self, instance_id, write):
        self.downloads += 1
        data, size = self.data, self.chunk
        parts = [data[at : at + size] for at in range(0, len(data), size)]

        class Body:
            status = 200
            content_type = "application/x-ndjson"
            content_length = None  # a chunked body: only the reader's own count bounds it
            headers: dict = {}

            async def iter_chunked(self, _size):
                for part in parts:
                    yield part

        body = Body()
        body.content = body

        async def counted(chunk: bytes) -> None:
            self.handed += len(chunk)
            await write(chunk)

        await restore_remote._copy_body(
            body,
            counted,
            restore_remote.MAX_SNAPSHOT_BYTES,
            "FilesDownload",
            "application/x-ndjson",
        )
        return self.owner


def test_a_download_past_the_size_limit_is_refused_and_stages_nothing(home, monkeypatch) -> None:
    data = _jsonl(ROWS)
    before = _fingerprint(home.path)
    limit = len(data) - 1
    with monkeypatch.context() as patch:
        patch.setattr(restore_remote, "MAX_SNAPSHOT_BYTES", limit)
        remote = _Streamed(data)
        with pytest.raises(cloud.CloudError) as refused:
            home.load(remote=remote)
    assert refused.value.kind == cloud.KIND_INVALID
    # Nothing past the limit reached the disk, and the load asked for no final check.
    assert 0 < remote.handed <= limit and not remote.checks
    _nothing_staged(home)
    assert _fingerprint(home.path) == before
    # The same body inside the limit loads: the refusal left nothing in its way.
    assert home.load(remote=_Streamed(data))["loaded"] == len(ROWS)
    assert (home.path / "memory-generation/pending").is_dir()


@pytest.mark.parametrize(
    "failing",
    ["download", "snapshot", "build", "final check", "destination", "sign-in", "publication"],
)
def test_a_load_that_fails_at_any_step_removes_its_scratch_tree(home, monkeypatch, failing):
    before = _fingerprint(home.path)
    remote = Remote(_jsonl(ROWS))
    raised: type[BaseException] = cloud.CloudError
    if failing == "download":

        async def broken(instance_id, write):
            await write(remote.data[:100])
            raise cloud.CloudError("FilesDownload", cloud.KIND_UNAVAILABLE)

        monkeypatch.setattr(remote, "download", broken)
    elif failing == "snapshot":
        remote.data, raised = remote.data[:-40], InvalidSnapshot
    elif failing == "build":

        def refuse(*_args, **_kwargs):
            raise restore_live.LoadRefused(restore_live.CREWMATE_CONFLICT)

        monkeypatch.setattr(restore_layout, "build", refuse)
        raised = restore_live.LoadRefused
    elif failing == "final check":
        remote.final = cloud.CloudError("ListMemoryChanges", cloud.KIND_GONE)
    elif failing == "destination":
        remote.registrations[home.own_id] = cloud.CloudError("GetMemory", cloud.KIND_FORBIDDEN)
    elif failing == "sign-in":
        home.vault.generations = ["gen", "gen", "other"]
        raised = restore_live.LoadRefused
    else:

        def full(*_args, **_kwargs):
            raise OSError(28, "synthetic: no space left")

        monkeypatch.setattr(restore_live, "rename_noreplace", full)
        raised = OSError
    with pytest.raises(raised):
        home.load(remote=remote)
    _nothing_staged(home)
    assert _fingerprint(home.path) == before


def test_a_load_cancelled_mid_build_waits_for_the_build_then_removes_its_tree(
    home, monkeypatch
) -> None:
    """A step in its thread cannot be stopped: the removal waits for it, in a worker."""
    entered, release, closing = threading.Event(), threading.Event(), threading.Event()
    events: list[str] = []
    seen: dict = {}
    real_build, real_close = restore_layout.build, restore_live._Staging.close

    def held(stage, *args, **kwargs):
        seen["stage"] = stage
        entered.set()
        assert release.wait(default_timeout()), "the test never released the build"
        added = real_build(stage, *args, **kwargs)
        events.append("built")
        return added

    def close(staging) -> None:
        seen["closing thread"] = threading.get_ident()
        closing.set()
        real_close(staging)
        events.append("removed")

    monkeypatch.setattr(restore_layout, "build", held)
    monkeypatch.setattr(restore_live._Staging, "close", close)

    async def run() -> None:
        home.remote = Remote(_jsonl(ROWS))
        caller = asyncio.create_task(restore_live.load(SOURCE, False))
        await async_wait_until(entered.is_set, describe=lambda: "the build has not started")
        assert restore_live._active_load is not None
        restore_live._active_load.cancel()
        await async_wait_until(closing.is_set, describe=lambda: "the removal has not started")
        # The removal is in its thread and the build has not returned: the tree stands.
        assert seen["stage"].is_dir() and events == []
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert seen["closing thread"] != threading.get_ident()

        async def released() -> None:
            async with service.store_lock():
                pass

        await finished(released(), "the store lock to be released")

    asyncio.run(run())
    assert events == ["built", "removed"]
    assert not seen["stage"].exists()
    _nothing_staged(home)
    assert restore_live._active_load is None
    # The home takes the next load: nothing of the cancelled one is in its way.
    assert home.load()["loaded"] == len(ROWS)
