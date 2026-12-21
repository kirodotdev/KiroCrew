"""A staged restore has one commit point: the pending -> active directory rename.

The gateway start that makes that rename reads this machine only. ``home.activate``
fails a test when the start captures a Kiro credential or sends the service a request.
"""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import signal
import socket
from contextlib import closing

import pytest
from member_memory_helpers import env  # noqa: F401 -- dependency of the imported home fixture
from memory_cloud_sync_helpers import refuse_sync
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
from kiro_crew.apps import kiro_calls
from kiro_crew.config import loader
from kiro_crew.gateway_lock import GatewayLock
from kiro_crew.memory_cloud_sync import (
    cloud,
)
from kiro_crew.memory_cloud_sync import instance as sync_instance
from kiro_crew.memory_cloud_sync import (
    records,
    restore,
    restore_live,
    restore_record,
    restore_remote,
    service,
)
from kiro_crew.memory_generation import memory_home
from kiro_crew.memory_provider.contract import NewItem
from kiro_crew.sqlite_uri import read_only_uri
from kiro_crew.testing.clock import ManualClock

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
        home.remote.lookups.clear()
        home.activate()
        # The retried start publishes from the receipt; it asks the source nothing.
        assert home.remote.checks == [] and home.remote.lookups == []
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


def _nothing_staged(home):
    assert not (home.path / "memory-generation/pending").exists()
    assert not (home.path / "memory-generation/active").exists()
    assert not list((home.path / "transfer-staging").glob("*"))
    assert restore_live.read_record() == {} and memory_home(home.path) == home.path


@pytest.mark.parametrize(
    "changed", ["outdated", "foreign", "destination lost", "destination foreign"]
)
def test_what_only_the_kiro_service_can_confirm_is_refused_before_anything_is_staged(home, changed):
    """The source's revisions and owner, and this home's registration, as the account holds them.

    A gateway start does not ask again, so a load that fails one of these must never
    leave a stage for a start to find.
    """
    remote = Remote(_jsonl(SNAPSHOT))
    kind = cloud.KIND_ACCOUNT_UNVERIFIED
    if changed == "outdated":
        remote.final = cloud.CloudError("ListMemoryChanges", cloud.KIND_CONFLICT)
        kind = cloud.KIND_CONFLICT
    elif changed == "foreign":
        remote.final = "b" * 64
    elif changed == "destination lost":
        remote.registrations[home.own_id] = cloud.CloudError("GetMemory", cloud.KIND_NOT_FOUND)
        kind = cloud.KIND_NOT_FOUND
    else:
        remote.registrations[home.own_id] = "b" * 64
    with pytest.raises(cloud.CloudError) as refused:
        home.load(SNAPSHOT, remote=remote)
    assert refused.value.kind == kind
    # The whole generation was built, checked once against the source, and removed.
    assert remote.downloads == 1
    assert remote.checks == [(SOURCE, VERSION, {r["id"]: r["revision"] for r in SNAPSHOT})]
    _nothing_staged(home)
    home.close_stores()
    home.activate()
    _nothing_staged(home)


@pytest.mark.parametrize("changed", ["login", "signed out", "token gone"])
def test_a_sign_in_that_changed_since_confirm_is_refused_from_the_vault_alone(
    home, monkeypatch, changed
):
    _stage(home)
    asked = (list(home.remote.checks), list(home.remote.lookups), home.remote.downloads)
    if changed == "token gone":
        monkeypatch.setattr(home.vault, "resolve", lambda: None)
    else:
        home.vault.generations = ["other" if changed == "login" else ""]
    _attempt_refused_boot(home)
    assert restore_live.activation_failure() == dict(
        status="activation_failed",
        reason=restore_live.SIGN_IN_CHANGED if changed == "login" else restore_live.NOT_SIGNED_IN,
        stage_kept=False,
        instanceId=SOURCE,
        importedRecords=len(SNAPSHOT),
    )
    # The stage was verified for another sign-in: it is discarded, not kept for a retry.
    assert not (home.path / "memory-generation/pending").exists()
    assert not list((home.path / "transfer-staging").glob("*"))
    assert asked == (home.remote.checks, home.remote.lookups, home.remote.downloads)


@pytest.mark.parametrize("how", ["setting", "policy"])
def test_a_stage_is_not_published_once_account_sync_is_turned_off(home, monkeypatch, how):
    """The stage is memory fetched from the account. Off or forbidden since confirmation,
    it is discarded, and loading again takes a fresh selection once sync is allowed."""
    _stage(home)
    code = refuse_sync(monkeypatch, home.path, how)
    _attempt_refused_boot(home)
    assert restore_live.activation_failure() == dict(
        status="activation_failed",
        reason=code,
        stage_kept=False,
        instanceId=SOURCE,
        importedRecords=len(SNAPSHOT),
    )
    assert not (home.path / "memory-generation/pending").exists()
    assert not (home.path / "memory-generation/active").exists()
    assert not list((home.path / "transfer-staging").glob("*"))


def test_a_gateway_start_never_waits_for_a_vault_another_command_holds(home):
    """A terminal restore keeps the sign-out lock for its whole download. A start that
    finds it held leaves the stage where it is, and the next start publishes it."""
    _stage(home)
    home.vault.held_elsewhere = True
    _attempt_refused_boot(home)
    assert restore_live.activation_failure() == dict(
        status="activation_failed",
        reason=restore_live.IN_PROGRESS,
        stage_kept=True,
        instanceId=SOURCE,
        importedRecords=len(SNAPSHOT),
    )
    assert (home.path / "memory-generation/pending").is_dir()

    home.vault.held_elsewhere = False
    home.activate()
    home.reopen()
    _assert_view(home, active=True)
    assert restore_live.activation_failure() == {}


@pytest.mark.parametrize("receipt", ["old", "ahead of the clock", "undated"])
def test_a_stage_confirmed_more_than_a_day_from_now_is_discarded_at_the_start(
    home, monkeypatch, receipt
):
    """The stage is the source as it was at confirmation. Past the limit, or with a
    confirmation time this clock cannot place within it, a fresh selection is required
    and nothing of the stage is left."""
    clock = ManualClock()
    clock.install(monkeypatch, restore_live)
    _stage(home)
    limit = restore_live.STAGE_MAX_AGE_SECS
    if receipt == "old":
        clock.advance(limit + 61)
    else:
        path = home.path / "memory-generation/pending" / restore_record.RECORD_FILE
        record = json.loads(path.read_text())
        if receipt == "undated":
            del record["confirmed_at"]
        else:
            record["confirmed_at"] = clock.time() + limit + 61
        path.write_text(json.dumps(record))
    _attempt_refused_boot(home)
    assert restore_live.activation_failure() == dict(
        status="activation_failed",
        reason=restore_live.STAGE_EXPIRED,
        stage_kept=False,
        instanceId=SOURCE,
        importedRecords=len(SNAPSHOT),
    )
    _nothing_staged(home)


def test_a_stage_restarted_within_a_day_is_published(home, monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, restore_live)
    _stage(home)
    clock.advance(restore_live.STAGE_MAX_AGE_SECS - 60)
    home.close_stores()
    home.activate()
    home.reopen()
    _assert_view(home, active=True)


def test_a_gateway_start_activates_a_staged_load_without_one_call_to_the_kiro_service(
    home, monkeypatch
):
    _register_source(home)
    _stage(home)
    home.close_stores()

    def asked(*_args, **_kwargs):
        raise AssertionError("a gateway start called the Kiro service")

    with monkeypatch.context() as patch:
        # Every way a load or a sync round leaves this process: the credential capture,
        # the signed call, the Files session, name resolution, a connection, and the
        # event loop each of them needs.
        for owner, name in (
            (restore, "_login"),
            (restore_remote.RestoreRemote, "from_login"),
            (cloud.UploadSession, "from_login"),
            (kiro_calls.KiroSignIn, "sign"),
            (kiro_calls, "call_kiro_as_crew"),
            (restore_remote.aiohttp, "ClientSession"),
            (socket, "getaddrinfo"),
            (socket, "create_connection"),
            (asyncio, "run"),
            (asyncio, "new_event_loop"),
        ):
            patch.setattr(owner, name, asked)
        for name in ("catalog", "download", "registered_owner", "verify_unchanged"):
            patch.setattr(home.remote, name, asked)
        patch.setattr(home.bff, "__call__", asked, raising=False)
        with GatewayLock(home.path) as lock:
            restore_live.activate_pending(lock)
    assert restore_live.activation_failure() == {}
    _assert_view(home, active=True)
    home.reopen()
    try:
        _assert_upload_after_restart(home)
    finally:
        home.close_stores()


@pytest.mark.parametrize("change", ["edited", "added", "removed"])
def test_a_staged_tree_that_differs_from_its_receipt_is_not_published(home, change):
    _stage(home)
    staged = home.path / "memory-generation/pending"
    if change == "edited":
        with open(staged / "workspace/memory/preferences.md", "a", encoding="utf-8") as out:
            out.write("Not in the snapshot.\n")
    elif change == "added":
        (staged / "memory_stores/extra.md").write_text("Not in the snapshot.\n")
    else:
        (staged / "workspace/memory/history/2026-11-08.md").unlink()
    _attempt_refused_boot(home)
    assert restore_live.activation_failure()["reason"] == restore_live.UNAVAILABLE
    assert staged.is_dir()


@pytest.mark.parametrize("limit", ["MAX_STAGE_BYTES", "MAX_STAGE_ENTRIES"])
def test_a_gateway_start_stops_reading_a_staged_tree_at_the_stage_limits(home, monkeypatch, limit):
    """The limits staging publishes within are the most a start reads of ``pending``."""
    _stage(home)
    staged = home.path / "memory-generation/pending"
    read = {"bytes": 0, "names": 0}
    real_read, real_scandir = os.read, os.scandir

    def counted_read(fd, size):
        chunk = real_read(fd, size)
        read["bytes"] += len(chunk)
        return chunk

    class Counted:
        """A directory listing that counts the names it hands out."""

        def __init__(self, target):
            self.entries = real_scandir(target)

        def __enter__(self):
            self.entries.__enter__()
            return self

        def __exit__(self, *exc):
            return self.entries.__exit__(*exc)

        def __iter__(self):
            for entry in self.entries:
                read["names"] += 1
                yield entry

    if limit == "MAX_STAGE_BYTES":
        with open(staged / "padding.bin", "wb") as out:
            out.truncate(8 << 20)
        monkeypatch.setattr(restore_record, limit, 4 << 20)
    else:
        for index in range(64):
            (staged / f"extra-{index}").touch()
        monkeypatch.setattr(restore_record, limit, 16)
    home.close_stores()
    with monkeypatch.context() as patch:
        patch.setattr(restore_record.os, "read", counted_read)
        patch.setattr(restore_record.os, "scandir", Counted)
        read.update(bytes=0, names=0)
        with pytest.raises(ValueError, match="Oversize restore stage"):
            fd = os.open(staged, os.O_RDONLY | os.O_DIRECTORY)
            try:
                restore_record.tree_digest(fd)
            finally:
                os.close(fd)
    if limit == "MAX_STAGE_BYTES":
        # One read may cross the limit; nothing is read after it.
        assert read["bytes"] <= (4 << 20) + (1 << 20)
    else:
        assert read["names"] <= 16 + 1
    _attempt_refused_boot(home)
    assert restore_live.activation_failure()["reason"] == restore_live.UNAVAILABLE
    assert staged.is_dir()


def test_a_tree_past_the_stage_limits_is_never_published(home, monkeypatch):
    monkeypatch.setattr(restore_record, "MAX_STAGE_BYTES", 1024)
    with pytest.raises(ValueError, match="Oversize restore stage"):
        home.load(SNAPSHOT)
    _nothing_staged(home)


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
    control.rename(home.path / "saved-control")  # rename-ok: POSIX-only, no handle is held
    shutil.copytree(home.path / "saved-control", control)
    with pytest.raises(restore_live.LoadRefused):
        home.activate()
    assert memory_home(home.path) == home.path and (control / "pending").is_dir()
    _assert_upload_blocked(home)


def test_a_destination_lost_in_the_cloud_after_confirm_is_never_registered_again(home):
    """A start cannot see the account. The first sync round does, before it sends anything."""
    _register_source(home)
    _stage(home)
    home.close_stores()
    registry = home.bff.records[records.INSTANCES_NAMESPACE]
    registry[home.own_id]["retired"] = True
    home.activate()
    _assert_view(home, active=True)
    home.reopen()
    try:
        home.bff.calls.clear()
        status = asyncio.run(service.run_round())
        assert status["error"] == status["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED, status
        # Read, refused, and nothing written: no registration, no item of the loaded memory.
        assert {op for op, _ in home.bff.calls} == {"GetMemory"}
        assert registry[home.own_id]["retired"]
        assert not home.bff.live(records.namespace_for_instance(home.own_id))
        assert sync_instance.recorded(service._dir()).id == home.own_id
    finally:
        home.close_stores()
