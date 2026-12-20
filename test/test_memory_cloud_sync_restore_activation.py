"""A staged restore has one commit point: the pending -> active directory rename."""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import signal
from contextlib import closing

import pytest
from member_memory_helpers import env  # noqa: F401 -- dependency of the imported home fixture
from test_memory_cloud_sync_restore_live import (  # noqa: F401 -- shared registered home fixture
    EPISODE_ID,
    OWNER,
    ROWS,
    SOURCE,
    VERSION,
    Remote,
    _doc,
    _fact,
    _jsonl,
    _put,
    registered_destination,
)

from kiro_crew import memory_stores
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.config import loader
from kiro_crew.memory_cloud_sync import cloud
from kiro_crew.memory_cloud_sync import instance as sync_instance
from kiro_crew.memory_cloud_sync import records, restore_live, service
from kiro_crew.memory_generation import memory_home
from kiro_crew.memory_provider.contract import NewItem
from kiro_crew.sqlite_uri import read_only_uri

pytestmark = pytest.mark.skipif(os.name != "posix", reason="requires POSIX fork and publication")

SEED = "# User Preferences\n\n<!-- Learned from conversations -->\n"


def _member_doc(name, content):
    row = _doc(name)
    row["metadata"]["crew.store"] = "member:alice"
    row.update(
        id=records.remote_id("member:alice", row["metadata"]["crew.id"], 0),
        content=content,
        summary=content,
    )
    return row


SNAPSHOT = [
    *ROWS,
    _fact("member:carol", raw='"Mountain time"'),
    _member_doc("projects", "Alice's synthetic project.\n"),
    _member_doc("history", "Alice's synthetic day.\n"),
]


def _stage(home):
    prefs = home.path / "workspace/memory/preferences.md"
    prefs.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    prefs.write_text(SEED)

    # data_version on the SAME connection detects commits by other connections,
    # including a write and subsequent compensation that leaves the same rows.
    def versions():
        return {
            name: db.db.execute("PRAGMA data_version").fetchone()[0]
            for name, db in home.tiers.items()
        }

    before = versions()
    config = loader.config_path().read_bytes()
    home.load(SNAPSHOT)
    assert versions() == before
    assert loader.config_path().read_bytes() == config and prefs.read_text() == SEED
    _assert_view(home, active=False)


def _assert_view(home, *, active):
    """Read each store through its resolved path, with no connection held over publication."""
    root = memory_home(home.path)
    generation = home.path / "memory-generation"
    assert root == (generation / "active" if active else home.path)
    assert (generation / "pending").is_dir() == (not active)
    assert (generation / "active").is_dir() is active
    assert loader.config_path() == root / "config.json"
    config = json.loads(loader.config_path().read_bytes())
    members = {
        member: row["memory_store"]
        for member, row in config["agents"].items()
        if member in ("alice", "bob", "carol")
    }
    assert set(members) == ({"alice", "bob", "carol"} if active else {"alice", "bob"})
    assert (members["alice"], members["bob"]) == ("member-alice", "member-bob")
    assert set(config["memory_stores"]) == {"default", *members.values()}
    for label, store in [("global", "default"), *(("member:" + m, s) for m, s in members.items())]:
        path = memory_stores.resolve_store_path(store)
        assert path.is_relative_to(root)
        with closing(sqlite3.connect(read_only_uri(path), uri=True)) as db:
            rows = [r for r in SNAPSHOT if active and r["metadata"]["crew.store"] == label]
            expected = {
                r["metadata"]["crew.id"].split(":", 1)[1]: r["metadata"]["crew.value"]
                for r in rows
                if "crew.value" in r["metadata"]
            }
            assert dict(db.execute("SELECT key, value_json FROM semantic_memory")) == expected
            episodes = db.execute("SELECT id FROM episodic_memories").fetchall()
            assert episodes == (
                [(EPISODE_ID.removeprefix("episode:"),)]
                if active and label == "member:alice"
                else []
            )
            if label != "global":
                assert db.execute("SELECT day, content FROM memory_history").fetchall() == (
                    [("2026-11-08", "Alice's synthetic day.\n")]
                    if active and label == "member:alice"
                    else []
                )
        if label == "member:alice":
            projects = path.parent / "memory/projects.md"
            if active:
                assert projects.read_bytes() == b"Alice's synthetic project.\n"
            else:
                assert not projects.exists() or projects.read_text() == "# Member Projects\n"

    memory = root / "workspace/memory"
    assert (memory / "preferences.md").read_bytes() == (
        _doc("preferences")["content"].encode() if active else SEED.encode()
    )
    days = {p.name: p.read_bytes() for p in (memory / "history").glob("*.md")}
    assert days == ({"2026-11-08.md": b"Activity on Sunday.\n"} if active else {})
    record = restore_live.read_record()
    assert (record["source_id"], record["count"]) == (SOURCE, len(SNAPSHOT))
    assert (restore_live.loaded_summary(record) is not None) is active
    assert sync_instance.recorded(service._dir()).id == home.own_id


def _assert_upload_blocked(home):
    home.bff.calls.clear()
    status = asyncio.run(service.run_round())
    assert status["stopped"] == "restore_incomplete", status
    assert not home.bff.calls


def _register_source(home):
    asyncio.run(
        home.bff(
            "PutMemory",
            records.instance_input(
                SOURCE, "Synthetic laptop", host="test", version="1", synced_at=1
            ),
        )
    )


def _assert_upload_after_restart(home):
    """Read the complete published generation and verify the same source on later rounds."""
    source_reg = home.bff.records[records.INSTANCES_NAMESPACE][SOURCE].copy()
    namespace = records.namespace_for_instance(home.own_id)
    for _ in range(2):
        home.bff.calls.clear()
        status = asyncio.run(service.run_round())
        assert not status.get("error") and not status["stopped"], status
        assert status["instance"]["id"] == home.own_id
        assert [op for op, key in home.bff.calls if key == SOURCE] == ["GetMemory"]
        instance = sync_instance.recorded(service._dir())
        assert (instance.id, instance.source_id, instance.owner_binding) == (
            home.own_id,
            SOURCE,
            OWNER,
        )
    sent = {
        (r["metadata"]["crew.store"], r["metadata"]["crew.id"]): r["content"]
        for r in home.bff.live(namespace).values()
    }
    for row in SNAPSHOT:
        assert sent[row["metadata"]["crew.store"], row["metadata"]["crew.id"]] == row["content"]
    assert home.bff.records[records.INSTANCES_NAMESPACE][SOURCE] == source_reg
    assert not home.bff.live(records.namespace_for_instance(SOURCE))


def _fork_run(target, expected_exit):
    process = multiprocessing.get_context("fork").Process(target=target)
    process.start()
    try:
        process.join(30)
        assert process.exitcode == expected_exit, (process.pid, process.exitcode)
    finally:
        if process.is_alive():
            process.kill()
            process.join()
        process.close()


@pytest.mark.parametrize("side", ["before", "after"])
def test_sigkill_at_switch_never_exposes_a_mixed_home(home, side):
    _register_source(home)
    _stage(home)
    _assert_upload_blocked(home)
    home.close_stores()  # The next gateway cannot inherit open SQLite handles.

    def killed_boot():
        real = restore_live.rename_noreplace

        def at_switch(src, dst, **fds):
            if (src, dst) == ("pending", "active"):
                if side == "after":
                    real(src, dst, **fds)
                os.kill(os.getpid(), signal.SIGKILL)
            return real(src, dst, **fds)

        restore_live.rename_noreplace = at_switch
        home.activate()

    _fork_run(killed_boot, -signal.SIGKILL)

    def restart():
        # Observe first, before a boot can repair anything. In particular there
        # is no post-rename callback available to write a completion receipt.
        _assert_view(home, active=side == "after")
        if side == "before":
            _assert_upload_blocked(home)
        else:
            from kiro_crew.memory_cloud_sync.restore_record import upload_blocked

            assert not upload_blocked(service._dir())
        home.remote.checks.clear()
        home.activate()
        checks = [(SOURCE, VERSION, {r["id"]: r["revision"] for r in SNAPSHOT})]
        assert home.remote.checks == (checks if side == "before" else [])
        _assert_view(home, active=True)
        home.reopen()
        try:
            _assert_upload_after_restart(home)
        finally:
            home.close_stores()

    _fork_run(restart, 0)


def _attempt_refused_boot(home):
    # Boot may raise a fixed refusal or record it and continue serving the old
    # generation. Neither outcome may expose staged memory to a local reader.
    home.close_stores()
    try:
        home.activate()
    except (restore_live.LoadRefused, cloud.CloudError, OSError, ValueError):
        pass
    assert not (home.path / "memory-generation/active").exists()
    assert memory_home(home.path) == home.path
    assert "carol" not in loader.KiroCrewConfig.load().agents
    with closing(sqlite3.connect(read_only_uri(home.path / "memory.db"), uri=True)) as db:
        assert not db.execute("SELECT 1 FROM semantic_memory WHERE key='user.timezone'").fetchall()


@pytest.mark.parametrize("change", ["private fact", "global document", "roster"])
def test_local_write_after_post_is_not_lost_at_boot(home, change):
    _stage(home)
    if change == "private fact":
        _put("member-bob", NewItem(kind="fact", text="Local edit", title="user.bob"))
    elif change == "global document":
        (home.path / "workspace/memory/preferences.md").write_text("Local edit\n")
    else:

        def rename(config):
            config["agents"]["bob"]["display_name"] = "Local edit"
            return config

        loader.update_config_locked(mutate=rename)
    _attempt_refused_boot(home)
    if change == "private fact":
        path = memory_stores.resolve_store_path("member-bob")
        with closing(sqlite3.connect(read_only_uri(path), uri=True)) as db:
            assert db.execute(
                "SELECT value_json FROM semantic_memory WHERE key='user.bob'"
            ).fetchone() == ('"Local edit"',)
    elif change == "global document":
        assert (home.path / "workspace/memory/preferences.md").read_text() == "Local edit\n"
    else:
        assert loader.KiroCrewConfig.load().agents["bob"].display_name == "Local edit"


@pytest.mark.parametrize("changed", ["outdated", "foreign", "login", "signed out"])
def test_activation_recaptures_login_and_rechecks_the_staged_revision_set(home, changed):
    _stage(home)
    # The boot capture sees a DIFFERENT remote object from the POST's; reusing
    # the old session would pass its freshness check and publish stale data.
    remote = Remote(_jsonl(SNAPSHOT))
    home.remote = remote
    if changed == "outdated":
        remote.final = cloud.CloudError("ListMemoryChanges", cloud.KIND_CONFLICT)
    elif changed == "foreign":
        remote.final = "b" * 64
    else:
        home.vault.generations = ["other" if changed == "login" else ""]
    _attempt_refused_boot(home)
    if changed in ("outdated", "foreign"):
        assert remote.checks == [(SOURCE, VERSION, {r["id"]: r["revision"] for r in SNAPSHOT})]
    assert remote.downloads == 0


@pytest.mark.parametrize("changed", ["missing", "unconfirmed", "replaced"])
def test_boot_refuses_a_destination_registration_that_changed_since_confirm(home, changed):
    _stage(home)
    path = service._dir() / sync_instance.INSTANCE_FILE
    record = json.loads(path.read_bytes())
    if changed == "missing":
        path.unlink()
    else:
        if changed == "unconfirmed":
            record.pop("owner_binding")
            record.update(first_sign_in="gen", credential_pin="a" * 64)
        else:
            record["id"] = "d" * 32
        path.write_text(json.dumps(record))
    _attempt_refused_boot(home)
    # Never silently mint/revert an identity to make a stale staged import fit.
    if changed == "missing":
        assert not path.exists()
    else:
        assert json.loads(path.read_bytes()) == record


def test_unsafe_staged_document_is_not_published(home):
    _stage(home)
    sentinel = home.path / "synthetic-sentinel"
    sentinel.write_text("Local fixture only\n")
    staged = home.path / "memory-generation/pending/workspace/memory/preferences.md"
    staged.unlink()
    staged.symlink_to(sentinel)
    _attempt_refused_boot(home)
    assert sentinel.read_text() == "Local fixture only\n"


def test_copied_pending_tree_cannot_select_a_different_control_directory(home):
    import shutil

    _stage(home)
    home.close_stores()
    control = home.path / "memory-generation"
    control.rename(home.path / "saved-control")
    shutil.copytree(home.path / "saved-control", control)
    with pytest.raises(restore_live.LoadRefused):
        home.activate()
    assert memory_home(home.path) == home.path and (control / "pending").is_dir()
    _assert_upload_blocked(home)


def test_lost_remote_destination_is_never_reregistered_to_activate(home, monkeypatch):
    _stage(home)
    home.close_stores()

    async def gone(destination):
        assert destination == home.own_id
        raise cloud.CloudError("GetMemory", cloud.KIND_NOT_FOUND)

    monkeypatch.setattr(home.remote, "registered_owner", gone)
    home.activate()
    assert memory_home(home.path) == home.path
    assert not (home.path / "memory-generation/pending").exists()
    assert restore_live.activation_failure() == dict(
        status="activation_failed",
        reason="not_found",
        instanceId=SOURCE,
        importedRecords=len(SNAPSHOT),
    )
    assert sync_instance.recorded(service._dir()).id == home.own_id
