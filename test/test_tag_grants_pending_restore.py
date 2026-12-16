"""A restore carries agent tag write grants as PENDING; only the owner's confirm signs one.

Each grant-store row is signed with a key the source install's own secret certifies, so a
copied store never verifies on another host, and signing it at restore would mint agent
authority from a bundle. The snapshot carries each custom grant's content unsigned, the
restore records it in a pending list inside the protected ``tag-grants/`` leaf, and the
tag stays human-only until the dashboard owner confirms it in the tag manager.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import tarfile
import threading
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from chat_test_helpers import _make_state, _make_tags_app
from pinned_staging_helpers import _symlink_or_skip
from test_snapshot import _setup_fake_kirocrew, unpinnable_argv

from kiro_crew import snapshot as snap
from kiro_crew.dashboard import chat_tag_grants, chat_tags, token_secret
from kiro_crew.dashboard.session_directive_apply import apply_session_directive
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.wait import async_wait_until, default_timeout

ADD_REMOVE = "0a1b2c3d4e5f"
ADD_ONLY = "abcdef012345"
TAGS = [
    {"id": ADD_REMOVE, "name": "Customer", "color": "#6b7280", "order": 0, "status": False},
    {"id": ADD_ONLY, "name": "Waiting", "color": "#6b7280", "order": 1, "status": True},
]


def _reset_grant_cache() -> None:
    chat_tag_grants._cache = None
    chat_tag_grants._degraded = None
    chat_tag_grants._quarantined_this_boot = False
    chat_tag_grants._quarantine_repaired = False


@pytest.fixture(autouse=True)
def _per_host_secret(tmp_path, _floor_monkeypatch):
    """Each fake host signs with its own secret, and no real home is ever read."""
    _floor_monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    _floor_monkeypatch.setattr(
        token_secret,
        "_get_secret",
        lambda: b"host-secret:" + os.environ["KIROCREW_HOME"].encode(),
    )
    _floor_monkeypatch.setattr(
        token_secret,
        "get_persisted_secret",
        lambda: b"host-secret:" + os.environ["KIROCREW_HOME"].encode(),
    )
    _reset_grant_cache()
    yield
    _reset_grant_cache()


def _host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> Path:
    home = tmp_path / name
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    _setup_fake_kirocrew(home)
    _reset_grant_cache()
    return home


def _source_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _host(tmp_path, monkeypatch, "source")
    assert chat_tag_grants.seed_default_grants([])
    chat_tag_grants.mint_grant(ADD_REMOVE, policy="add-remove", status=False)
    chat_tag_grants.mint_grant(ADD_ONLY, policy="add-only", status=True)
    out = tmp_path / "out"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    return next(out.glob("kirocrew-snapshot-*.tar.gz"))


def _restored_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bundle: Path, tags: str | None = None
) -> Path:
    dst = _host(tmp_path, monkeypatch, "restored")
    # The vocabulary the restore finds; a permission is kept only for a tag in it.
    (dst / "tags.json").write_text(json.dumps(TAGS) if tags is None else tags, encoding="utf-8")
    assert snap.restore_main([str(bundle), "--mode", "replace", "--force", *unpinnable_argv()]) == 0
    return dst


def _booted_state(home: Path):
    state = _make_state(home)
    state._tags = [dict(t) for t in TAGS]
    state.save_tags_snapshot([dict(t) for t in TAGS])
    return state


async def _agent_adds(state, tag_id: str) -> tuple[str, list[str]]:
    caller = _ChatSlot(key="caller")
    state._slots[caller.key] = caller
    result = await apply_session_directive(
        state,
        caller,
        "dashboard:caller",
        "chat_tag",
        {"add": [tag_id]},
        producer_is_user_facing=True,
    )
    return result, list(caller.tags)


def test_the_bundle_carries_grant_contents_and_no_signature(tmp_path, monkeypatch):
    bundle = _source_bundle(tmp_path, monkeypatch)
    with tarfile.open(bundle) as tf:
        names = [m.name for m in tf.getmembers()]
        (carried,) = [m for m in tf.getmembers() if m.name.endswith("/tag-grants-carried.json")]
        document = json.load(tf.extractfile(carried))

    assert not any("/tag-grants/" in n or n.endswith("/tag-grants") for n in names)
    assert document == {
        "version": 1,
        "grants": {
            ADD_REMOVE: {"policy": "add-remove"},
            ADD_ONLY: {"policy": "add-only"},
        },
    }


def test_a_restore_without_a_persisted_secret_records_no_pending_grants(
    tmp_path, monkeypatch, capsys
):
    bundle = _source_bundle(tmp_path, monkeypatch)

    def unavailable_secret():
        raise RuntimeError("persisted secret unavailable")

    monkeypatch.setattr(token_secret, "get_persisted_secret", unavailable_secret)
    dst = _restored_host(tmp_path, monkeypatch, bundle)

    assert not (dst / "tag-grants" / "pending-grants.json").exists()
    output = capsys.readouterr().out
    assert (
        "tag-grants: could not record the carried grants (persisted secret unavailable)" in output
    )
    assert "agent permission(s) carried as pending" not in output


@pytest.mark.parametrize("damage", ["forged_row", "missing_key", "uncertified_key"])
def test_a_forged_source_store_carries_nothing(tmp_path, monkeypatch, damage):
    src = _host(tmp_path, monkeypatch, "source")
    assert chat_tag_grants.seed_default_grants([])
    store = chat_tag_grants._store_path()
    key_file = chat_tag_grants._store_key_path()
    if damage == "forged_row":
        forged = json.loads(store.read_text())
        forged["grants"][ADD_REMOVE] = {"policy": "add-remove", "status": False}
        store.write_text(json.dumps(forged))
    elif damage == "missing_key":
        key_file.unlink()
    else:
        key_doc = json.loads(key_file.read_text())
        key_doc["cert"] = "0" * len(str(key_doc["cert"]))
        key_file.write_text(json.dumps(key_doc))

    with pytest.raises(chat_tag_grants.GrantStoreUnreadable):
        chat_tag_grants.carried_grants_from_store(src)


def _empty_store_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    src = _host(tmp_path, monkeypatch, "source")
    store = src / "tag-grants" / chat_tag_grants._store_path().name
    store.parent.mkdir(parents=True, exist_ok=True)
    if store.exists() or store.is_symlink():
        store.unlink()
    return src, store


@pytest.mark.parametrize("entry", ["directory", "fifo", "dangling_link"])
def test_a_non_file_at_the_store_path_is_an_omission_not_no_grants(tmp_path, monkeypatch, entry):
    """Only a path with nothing at all reads as no store; anything else cannot be used."""
    src, store = _empty_store_folder(tmp_path, monkeypatch)
    if entry == "directory":
        store.mkdir()
    elif entry == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("no FIFOs on this platform")
        os.mkfifo(store)
    else:
        _symlink_or_skip(store, tmp_path / "gone.json")

    with pytest.raises(chat_tag_grants.GrantStoreUnreadable):
        chat_tag_grants.carried_grants_from_store(src)


@pytest.mark.parametrize("entry", ["file", "dangling_link"])
def test_a_bad_store_folder_is_an_omission_not_no_grants(tmp_path, monkeypatch, entry):
    """The same holds one level up: only a missing tag-grants folder is no store."""
    src = _host(tmp_path, monkeypatch, "source")
    folder = src / "tag-grants"
    if folder.is_dir() and not folder.is_symlink():
        for child in folder.iterdir():
            child.unlink()
        folder.rmdir()
    if entry == "file":
        folder.write_text("not a folder", encoding="utf-8")
    else:
        _symlink_or_skip(folder, tmp_path / "gone")

    with pytest.raises(chat_tag_grants.GrantStoreUnreadable):
        chat_tag_grants.carried_grants_from_store(src)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions")
def test_an_inaccessible_store_is_an_omission_even_where_exists_hides_errors(tmp_path, monkeypatch):
    """Newer Pythons answer exists() False on an error; that must not read as no store."""
    src, store = _empty_store_folder(tmp_path, monkeypatch)
    store.write_text("{}", encoding="utf-8")

    def hides_errors(check):
        def query(self, *args, **kwargs):
            try:
                return check(self, *args, **kwargs)
            except OSError:
                return False

        return query

    for name in ("exists", "is_symlink", "is_file", "is_dir"):
        monkeypatch.setattr(Path, name, hides_errors(getattr(Path, name)))
    store.parent.chmod(0)
    try:
        with pytest.raises((OSError, chat_tag_grants.GrantStoreUnreadable)):
            chat_tag_grants.carried_grants_from_store(src)
    finally:
        store.parent.chmod(0o700)


@pytest.mark.parametrize("missing", ["folder", "store"])
def test_a_missing_store_still_reads_as_no_grants(tmp_path, monkeypatch, missing):
    src, store = _empty_store_folder(tmp_path, monkeypatch)
    if missing == "folder":
        for child in store.parent.iterdir():
            child.unlink()
        store.parent.rmdir()

    assert chat_tag_grants.carried_grants_from_store(src) == {}


def test_a_store_that_does_not_verify_is_an_omission_keep_does_not_prune(tmp_path, monkeypatch):
    """A snapshot that cannot verify the store records a skip, so --keep keeps the last grants."""
    first = _source_bundle(tmp_path, monkeypatch)
    out = first.parent
    # An older name, so the next run in the same second cannot replace it.
    bundle = first.rename(out / "kirocrew-snapshot-20200101T000000Z.tar.gz")
    store = chat_tag_grants._store_path()
    forged = json.loads(store.read_text())
    forged["grants"][ADD_REMOVE] = {"policy": "add-only", "status": False}
    store.write_text(json.dumps(forged))

    assert snap.snapshot_main([str(out), "--keep", "1", *unpinnable_argv()]) == 0

    bundles = sorted(out.glob("kirocrew-snapshot-*.tar.gz"))
    assert bundle in bundles and len(bundles) == 2
    newest = next(b for b in bundles if b != bundle)
    with tarfile.open(newest) as tf:
        names = [m.name for m in tf]
        manifest = json.loads(
            tf.extractfile(next(n for n in names if n.endswith("/MANIFEST.json"))).read()
        )
    assert not any(n.endswith("/tag-grants-carried.json") for n in names)
    assert any(
        s.get("reason") == "unreadable_entry" and str(s.get("path", "")).endswith("tag-grants")
        for s in manifest["skipped"]
    ), manifest["skipped"]


@pytest.mark.asyncio
async def test_a_pending_grant_authorizes_nothing_before_it_is_confirmed(tmp_path, monkeypatch):
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)

    # The restore wrote the pending list and signed nothing in the grant store.
    assert not (dst / "tag-grants" / "agent-tag-policy.json").exists()
    assert chat_tag_grants.read_pending_grants() == {
        ADD_REMOVE: "add-remove",
        ADD_ONLY: "add-only",
    }

    state = _booted_state(dst)
    app = _make_tags_app(state)  # boots the store the way the gateway does
    chat_tag_grants.refresh_cache()
    for tag_id in (ADD_REMOVE, ADD_ONLY):
        assert chat_tag_grants.resolve_grant(tag_id) == ("none", False)
        assert not chat_tag_grants.has_grant_row(tag_id)
    result, tags = await _agent_adds(state, ADD_REMOVE)
    assert result.startswith("Error: ")
    assert tags == []

    async with TestClient(TestServer(app)) as client:
        listed = {t["id"]: t for t in await (await client.get("/api/chat/tags")).json()}
    assert listed[ADD_REMOVE]["agent"] == "none"
    assert listed[ADD_REMOVE]["agent_provenanced"] is False
    assert listed[ADD_REMOVE]["agent_carried"] == "add-remove"


@pytest.mark.asyncio
async def test_confirming_mints_a_grant_signed_with_this_hosts_key(tmp_path, monkeypatch):
    bundle = _source_bundle(tmp_path, monkeypatch)
    source_key = json.loads((tmp_path / "source" / "tag-grants" / ".signing-key").read_text())
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    state = _booted_state(dst)
    app = _make_tags_app(state)

    async with TestClient(TestServer(app)) as client:
        confirmed = await client.post(
            f"/api/chat/tags/{ADD_REMOVE}/adopt",
            json={"status": False, "confirm_carried": "add-remove"},
        )
        body = await confirmed.json()
    assert confirmed.status == 200, body
    assert body["agent"] == "add-remove"
    assert body["agent_provenanced"] is True

    # Signed with the restored host's own certified key, not the source's.
    local_key = json.loads((dst / "tag-grants" / ".signing-key").read_text())
    assert local_key["key"] != source_key["key"]
    raw = json.loads(chat_tag_grants._store_path().read_text())
    assert chat_tag_grants._provenance_valid(raw)
    chat_tag_grants.refresh_cache()
    assert chat_tag_grants.resolve_grant(ADD_REMOVE) == ("add-remove", False)
    assert ADD_REMOVE not in chat_tag_grants.read_pending_grants()
    result, tags = await _agent_adds(state, ADD_REMOVE)
    assert tags == [ADD_REMOVE], result


@pytest.mark.asyncio
async def test_a_plain_adoption_declines_the_carried_grant(tmp_path, monkeypatch):
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    app = _make_tags_app(_booted_state(dst))

    async with TestClient(TestServer(app)) as client:
        declined = await client.post(f"/api/chat/tags/{ADD_ONLY}/adopt", json={"status": True})
        assert declined.status == 200
        # A confirm after the decline finds nothing to confirm.
        late = await client.post(
            f"/api/chat/tags/{ADD_ONLY}/adopt", json={"status": True, "confirm_carried": "add-only"}
        )
    assert late.status == 409
    chat_tag_grants.refresh_cache()
    assert chat_tag_grants.resolve_grant(ADD_ONLY) == ("none", True)
    assert ADD_ONLY not in chat_tag_grants.read_pending_grants()


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["add-only", "add-remove"])
async def test_an_explicit_decline_mints_none_and_drops_pending(tmp_path, monkeypatch, policy):
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    chat_tag_grants.add_pending_grants({ADD_ONLY: policy})
    app = _make_tags_app(_booted_state(dst))
    audited: list[dict] = []

    class _Recorder:
        def log_api_access(self, **kwargs):
            audited.append(kwargs)

    recorder = _Recorder()
    monkeypatch.setattr(chat_tags, "sel", lambda: recorder)

    async with TestClient(TestServer(app)) as client:
        declined = await client.post(
            f"/api/chat/tags/{ADD_ONLY}/adopt", json={"status": True, "decline_carried": policy}
        )
        await declined.read()
    assert declined.status == 200, await declined.text()
    chat_tag_grants.refresh_cache()
    assert chat_tag_grants.resolve_grant(ADD_ONLY) == ("none", True)
    assert ADD_ONLY not in chat_tag_grants.read_pending_grants()
    # The audit trail tells an owner's decline apart from a plain adoption.
    adopted = [
        e for e in audited if e["operation"] == "chat.tag_adopt" and e["outcome"] == "allowed"
    ]
    assert [e["resources"] for e in adopted] == [f"{ADD_ONLY} declined={policy}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["add-only", "add-remove"])
async def test_a_decline_after_confirmation_preserves_the_confirmed_row(
    tmp_path, monkeypatch, policy
):
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    chat_tag_grants.add_pending_grants({ADD_ONLY: policy})
    app = _make_tags_app(_booted_state(dst))

    async with TestClient(TestServer(app)) as client:
        confirmed = await client.post(
            f"/api/chat/tags/{ADD_ONLY}/adopt", json={"status": True, "confirm_carried": policy}
        )
        assert confirmed.status == 200, await confirmed.text()
        before = chat_tag_grants._store_path().read_bytes()
        declined = await client.post(
            f"/api/chat/tags/{ADD_ONLY}/adopt", json={"status": True, "decline_carried": policy}
        )
        await declined.read()
    assert declined.status == 409, await declined.text()
    assert (await declined.json())["code"] == "carried_grant_changed"
    assert chat_tag_grants._store_path().read_bytes() == before
    chat_tag_grants.refresh_cache()
    assert chat_tag_grants.resolve_grant(ADD_ONLY) == (policy, True)
    assert ADD_ONLY not in chat_tag_grants.read_pending_grants()


@pytest.mark.asyncio
async def test_a_decline_binds_the_policy_the_owner_was_shown(tmp_path, monkeypatch):
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    app = _make_tags_app(_booted_state(dst))
    chat_tag_grants.add_pending_grants({ADD_ONLY: "add-remove"})

    async with TestClient(TestServer(app)) as client:
        declined = await client.post(
            f"/api/chat/tags/{ADD_ONLY}/adopt",
            json={"status": True, "decline_carried": "add-only"},
        )
        await declined.read()
    assert declined.status == 409, await declined.text()
    assert (await declined.json())["code"] == "carried_grant_changed"
    chat_tag_grants.refresh_cache()
    assert not chat_tag_grants.has_grant_row(ADD_ONLY)
    assert chat_tag_grants.read_pending_grants()[ADD_ONLY] == "add-remove"


@pytest.mark.asyncio
async def test_a_plain_adoption_without_a_carried_grant_is_idempotent(tmp_path, monkeypatch):
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    chat_tag_grants.drop_pending_grant(ADD_ONLY)
    app = _make_tags_app(_booted_state(dst))

    async with TestClient(TestServer(app)) as client:
        for _ in range(2):
            adopted = await client.post(f"/api/chat/tags/{ADD_ONLY}/adopt", json={"status": True})
            assert adopted.status == 200, await adopted.text()
    chat_tag_grants.refresh_cache()
    assert chat_tag_grants.resolve_grant(ADD_ONLY) == ("none", True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"confirm_carried": "add-only", "decline_carried": "add-only"},
        {"decline_carried": "none"},
        {"decline_carried": None},
        {"decline_carried": []},
    ],
)
async def test_invalid_carried_decisions_change_nothing(tmp_path, monkeypatch, fields):
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    app = _make_tags_app(_booted_state(dst))
    pending = chat_tag_grants.read_pending_grants()

    async with TestClient(TestServer(app)) as client:
        refused = await client.post(
            f"/api/chat/tags/{ADD_ONLY}/adopt", json={"status": True, **fields}
        )
        await refused.read()
    assert refused.status == 400
    assert (await refused.json())["code"] == "invalid_adoption"
    chat_tag_grants.refresh_cache()
    assert not chat_tag_grants.has_grant_row(ADD_ONLY)
    assert chat_tag_grants.read_pending_grants() == pending


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tamper",
    [
        lambda doc: doc["grants"][ADD_ONLY].update(policy="add-remove"),
        lambda doc: doc.update(mac="0" * 64),
        lambda doc: doc["grants"].update({"fedcba987654": {"policy": "add-remove"}}),
    ],
    ids=["policy-raised", "mac-replaced", "row-added"],
)
async def test_a_tampered_pending_list_is_refused(tmp_path, monkeypatch, tamper):
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    pending = dst / "tag-grants" / "pending-grants.json"
    doc = json.loads(pending.read_text())
    tamper(doc)
    pending.write_text(json.dumps(doc))
    app = _make_tags_app(_booted_state(dst))

    assert chat_tag_grants.read_pending_grants() == {}
    async with TestClient(TestServer(app)) as client:
        listed = {t["id"]: t for t in await (await client.get("/api/chat/tags")).json()}
        confirmed = await client.post(
            f"/api/chat/tags/{ADD_ONLY}/adopt", json={"status": True, "confirm_carried": "add-only"}
        )
    assert listed[ADD_ONLY]["agent_carried"] is None
    assert confirmed.status == 409
    chat_tag_grants.refresh_cache()
    assert not chat_tag_grants.has_grant_row(ADD_ONLY)


@pytest.mark.asyncio
async def test_a_confirm_binds_the_policy_the_owner_was_shown(tmp_path, monkeypatch):
    """A later restore that widened the pending entry is not confirmed by an older dialog."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    app = _make_tags_app(_booted_state(dst))
    # The owner was shown add-only; a second restore then carried add-remove.
    chat_tag_grants.add_pending_grants({ADD_ONLY: "add-remove"})

    async with TestClient(TestServer(app)) as client:
        stale = await client.post(
            f"/api/chat/tags/{ADD_ONLY}/adopt", json={"status": True, "confirm_carried": "add-only"}
        )
    assert stale.status == 409
    chat_tag_grants.refresh_cache()
    assert not chat_tag_grants.has_grant_row(ADD_ONLY)


@pytest.mark.asyncio
async def test_a_confirm_uses_the_tags_current_status(tmp_path, monkeypatch):
    """The owner confirms a policy; a status changed since the snapshot does not block it."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    state = _booted_state(dst)
    for tag in state._tags:
        if tag["id"] == ADD_ONLY:
            tag["status"] = False  # a status tag on the source
    app = _make_tags_app(state)

    async with TestClient(TestServer(app)) as client:
        confirmed = await client.post(
            f"/api/chat/tags/{ADD_ONLY}/adopt",
            json={"status": False, "confirm_carried": "add-only"},
        )
    assert confirmed.status == 200, await confirmed.text()
    chat_tag_grants.refresh_cache()
    assert chat_tag_grants.resolve_grant(ADD_ONLY) == ("add-only", False)


@pytest.mark.asyncio
async def test_deleting_a_tag_drops_its_pending_grant(tmp_path, monkeypatch):
    """A re-planted id of a deleted tag carries nothing an owner click could confirm."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    state = _booted_state(dst)
    app = _make_tags_app(state)

    async with TestClient(TestServer(app)) as client:
        deleted = await client.delete(f"/api/chat/tags/{ADD_REMOVE}")
        assert deleted.status == 200, await deleted.text()
        # An agent writes the same id back into its writable vocabulary.
        state._tags.append(dict(TAGS[0]))
        state.save_tags_snapshot([dict(t) for t in state._tags])
        listed = {t["id"]: t for t in await (await client.get("/api/chat/tags")).json()}
        confirmed = await client.post(
            f"/api/chat/tags/{ADD_REMOVE}/adopt",
            json={"status": False, "confirm_carried": "add-remove"},
        )
    assert listed[ADD_REMOVE]["agent_carried"] is None
    assert confirmed.status == 409
    assert ADD_REMOVE not in chat_tag_grants.read_pending_grants()
    assert chat_tag_grants.read_pending_grants() == {ADD_ONLY: "add-only"}
    chat_tag_grants.refresh_cache()
    assert not chat_tag_grants.has_grant_row(ADD_REMOVE)


@pytest.mark.asyncio
async def test_a_delete_whose_pending_drop_fails_changes_nothing(tmp_path, monkeypatch):
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    state = _booted_state(dst)
    app = _make_tags_app(state)

    def _refuse(_entries):
        raise OSError("disk full")

    monkeypatch.setattr(chat_tag_grants, "_write_pending", _refuse)
    async with TestClient(TestServer(app)) as client:
        deleted = await client.delete(f"/api/chat/tags/{ADD_REMOVE}")
    assert deleted.status == 500
    assert any(t["id"] == ADD_REMOVE for t in state._tags)
    assert chat_tag_grants.read_pending_grants()[ADD_REMOVE] == "add-remove"


@pytest.mark.asyncio
async def test_a_delete_whose_tag_list_write_fails_keeps_the_pending_grant(tmp_path, monkeypatch):
    """The tag stays after a failed delete, and so does the permission it was offering."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    state = _booted_state(dst)
    app = _make_tags_app(state)

    def _disk_full(_snapshot):
        raise OSError("disk full")

    monkeypatch.setattr(state, "save_tags_snapshot", _disk_full)
    async with TestClient(TestServer(app)) as client:
        deleted = await client.delete(f"/api/chat/tags/{ADD_REMOVE}")
        await deleted.read()
    assert deleted.status == 500
    assert any(t["id"] == ADD_REMOVE for t in state._tags)
    assert chat_tag_grants.read_pending_grants()[ADD_REMOVE] == "add-remove"


@pytest.mark.asyncio
async def test_a_failed_delete_puts_back_what_the_drop_removed(tmp_path, monkeypatch):
    """The rollback uses the drop's own read, not a separate one that can miss."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    state = _booted_state(dst)
    app = _make_tags_app(state)

    def _disk_full(_snapshot):
        raise OSError("disk full")

    monkeypatch.setattr(state, "save_tags_snapshot", _disk_full)
    # A separate soft read that failed for a moment would report nothing pending.
    monkeypatch.setattr(chat_tags, "read_pending_grants", lambda: {})
    async with TestClient(TestServer(app)) as client:
        deleted = await client.delete(f"/api/chat/tags/{ADD_REMOVE}")
        await deleted.read()
    assert deleted.status == 500
    assert chat_tag_grants.read_pending_grants()[ADD_REMOVE] == "add-remove"


async def _let_the_cancel_unwind() -> None:
    # Loop turns, not wall time: an undrained handler finishes unwinding within a
    # few turns once the cancel is delivered, while a drained one stays parked on
    # the worker the test holds.
    for _ in range(50):
        await asyncio.sleep(0)


async def _settle_paused_delete(
    task: asyncio.Future,
    entered: threading.Event,
    release: threading.Event,
    finished: threading.Event,
) -> BaseException | object:
    """Release the paused worker and settle the handler, within the shared timeout.

    Runs on every exit, a failed assertion included, so neither the worker thread nor
    the handler can write after the fixture resets the environment. It never raises:
    a cleanup problem comes back as the outcome, so a failed assertion in the test is
    the error the run reports, not a cleanup timeout that replaced it.
    """
    release.set()
    if not entered.is_set():
        # The worker was never reached, so nothing is paused: fail fast with the
        # test's own message instead of waiting out the timeout on a worker that
        # never started.
        task.cancel()
        return AssertionError("the paused worker was never reached")
    worker_lost: BaseException | None = None
    try:
        await async_wait_until(
            finished.is_set,
            timeout=default_timeout(),
            describe=lambda: "paused worker still running",
        )
    except Exception as exc:  # reported below; the handler is settled either way
        worker_lost = exc
    # The handler may still owe the pending restore after the worker returned, so it
    # gets its own bound rather than relying on the worker's signal.
    done, _pending = await asyncio.wait({task}, timeout=default_timeout())
    if not done:
        return AssertionError("delete handler still running after the shared timeout (lost run)")
    if worker_lost is not None:
        return worker_lost
    (outcome,) = await asyncio.gather(task, return_exceptions=True)
    return outcome


@pytest.mark.asyncio
async def test_a_cancelled_delete_finishes_putting_the_pending_grant_back(tmp_path, monkeypatch):
    """A cancel during the rollback waits for the restore before the handler lets go."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    state = _booted_state(dst)
    app = _make_tags_app(state)

    def _disk_full(_snapshot):
        raise OSError("disk full")

    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    real_add = chat_tag_grants.add_pending_grants

    def _slow_add(entries, **kwargs):
        entered.set()
        try:
            assert release.wait(10)
            return real_add(entries, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(state, "save_tags_snapshot", _disk_full)
    monkeypatch.setattr(chat_tags, "add_pending_grants", _slow_add)
    request = make_mocked_request(
        "DELETE", f"/api/chat/tags/{ADD_REMOVE}", match_info={"id": ADD_REMOVE}, app=app
    )
    task = asyncio.ensure_future(chat_tags.api_chat_tag_delete(request))
    try:
        await async_wait_until(entered.is_set, describe=lambda: "pending restore not reached")
        task.cancel()
        await _let_the_cancel_unwind()
        assert not task.done(), "the handler let go while its pending restore was still running"
    finally:
        outcome = await _settle_paused_delete(task, entered, release, finished)
    assert isinstance(outcome, asyncio.CancelledError), outcome
    assert chat_tag_grants.read_pending_grants()[ADD_REMOVE] == "add-remove"


@pytest.mark.asyncio
async def test_a_cancelled_delete_finishes_re_minting_the_grant(tmp_path, monkeypatch):
    """A cancel during the grant re-mint waits for it, so no later DELETE can race it."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    state = _booted_state(dst)
    app = _make_tags_app(state)
    chat_tag_grants.mint_grant(ADD_REMOVE, policy="add-remove", status=False)

    def _disk_full(_snapshot):
        raise OSError("disk full")

    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    real_mint = chat_tag_grants.mint_grant

    def _slow_mint(*args, **kwargs):
        entered.set()
        try:
            assert release.wait(10)
            return real_mint(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(state, "save_tags_snapshot", _disk_full)
    monkeypatch.setattr(chat_tags, "mint_grant", _slow_mint)
    request = make_mocked_request(
        "DELETE", f"/api/chat/tags/{ADD_REMOVE}", match_info={"id": ADD_REMOVE}, app=app
    )
    task = asyncio.ensure_future(chat_tags.api_chat_tag_delete(request))
    try:
        await async_wait_until(entered.is_set, describe=lambda: "grant re-mint not reached")
        task.cancel()
        await _let_the_cancel_unwind()
        assert not task.done(), "the handler let go while its grant re-mint was still running"
    finally:
        outcome = await _settle_paused_delete(task, entered, release, finished)
    assert isinstance(outcome, asyncio.CancelledError), outcome
    chat_tag_grants.refresh_cache()
    assert chat_tag_grants.resolve_grant(ADD_REMOVE) == ("add-remove", False)
    # The cancel landed during the re-mint; the pending put-back after it still ran.
    assert chat_tag_grants.read_pending_grants()[ADD_REMOVE] == "add-remove"


@pytest.mark.asyncio
async def test_a_delete_with_an_unreadable_pending_list_changes_nothing(tmp_path, monkeypatch):
    """A list that could not be read this instant is not "nothing pending"."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    state = _booted_state(dst)
    app = _make_tags_app(state)

    read = chat_tag_grants._read_bounded_json
    pending_path = chat_tag_grants._pending_path()

    def _pending_unreadable(path, limit):
        if path == pending_path:
            raise OSError("I/O error")
        return read(path, limit)

    with monkeypatch.context() as m:
        m.setattr(chat_tag_grants, "_read_bounded_json", _pending_unreadable)
        async with TestClient(TestServer(app)) as client:
            deleted = await client.delete(f"/api/chat/tags/{ADD_REMOVE}")
    assert deleted.status == 500
    assert any(t["id"] == ADD_REMOVE for t in state._tags)
    assert chat_tag_grants.read_pending_grants()[ADD_REMOVE] == "add-remove"


def _rewritten_bundle(tmp_path: Path, bundle: Path, edit) -> Path:
    work = tmp_path / "unpacked"
    with tarfile.open(bundle) as tf:
        tf.extractall(work, filter="data")
    (root,) = work.iterdir()
    doc = json.loads((root / "tag-grants-carried.json").read_text())
    edit(doc)
    (root / "tag-grants-carried.json").write_text(json.dumps(doc))
    broken = tmp_path / "broken.tar.gz"
    with tarfile.open(broken, "w:gz") as tf:
        tf.add(str(root), arcname=root.name)
    return broken


@pytest.mark.parametrize(
    "edit",
    [
        lambda doc: doc["grants"].update({"review": {"policy": "add-remove"}}),
        lambda doc: doc["grants"][ADD_ONLY].update(policy=[]),
        lambda doc: doc["grants"][ADD_ONLY].update(policy={"x": 1}),
    ],
    ids=["default-id", "list-policy", "object-policy"],
)
def test_a_damaged_carried_document_restores_no_pending_grants(tmp_path, monkeypatch, capsys, edit):
    bundle = _source_bundle(tmp_path, monkeypatch)
    broken = _rewritten_bundle(tmp_path, bundle, edit)

    dst = _restored_host(tmp_path, monkeypatch, broken)

    assert not (dst / "tag-grants" / "pending-grants.json").exists()
    assert "tag-grants: not restored" in capsys.readouterr().out


def test_a_row_carrying_a_status_bit_is_refused(tmp_path, monkeypatch, capsys):
    """Carried and pending rows hold the policy only; a ``status`` key is a malformed row."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    with_status = {ADD_ONLY: {"policy": "add-only", "status": True}}
    with pytest.raises(chat_tag_grants.GrantStoreUnreadable):
        chat_tag_grants.parse_carried_grants({"version": 1, "grants": with_status})

    broken = _rewritten_bundle(tmp_path, bundle, lambda doc: doc["grants"].update(with_status))
    dst = _restored_host(tmp_path, monkeypatch, broken)
    assert not (dst / "tag-grants" / "pending-grants.json").exists()
    assert "tag-grants: not restored" in capsys.readouterr().out

    # A pending list signed by this host over a status-bearing row is refused too.
    chat_tag_grants.add_pending_grants({ADD_REMOVE: "add-remove"})
    pending = dst / "tag-grants" / "pending-grants.json"
    doc = json.loads(pending.read_text())
    doc["grants"][ADD_REMOVE]["status"] = False
    doc["mac"] = chat_tag_grants._pending_mac(doc["grants"])
    pending.write_text(json.dumps(doc))
    assert chat_tag_grants.read_pending_grants() == {}


def test_a_permission_for_a_tag_this_computer_lacks_is_not_recorded(tmp_path, monkeypatch, capsys):
    """An id an agent could later plant in tags.json carries no confirmable permission."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    assert set(chat_tag_grants.read_pending_grants()) == {ADD_REMOVE, ADD_ONLY}
    capsys.readouterr()

    # The tag is gone by the next restore: neither the bundle's entry nor the one
    # already pending is kept for it.
    (dst / "tags.json").write_text(json.dumps(TAGS[:1]), encoding="utf-8")
    assert snap.restore_main([str(bundle), "--mode", "replace", "--force", *unpinnable_argv()]) == 0

    assert chat_tag_grants.read_pending_grants() == {ADD_REMOVE: "add-remove"}
    output = capsys.readouterr().out
    assert "tag-grants: 1 agent permission(s) not restored: no such tag on this computer" in output


def test_a_tag_that_already_has_a_grant_row_records_no_pending_grant(tmp_path, monkeypatch, capsys):
    """A settled tag keeps no pending entry, carried or left over, and none is reported."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    _restored_host(tmp_path, monkeypatch, bundle)
    # The tag got a row on this computer while its earlier pending entry stayed
    # (a drop that failed after a decision, for example).
    chat_tag_grants.mint_grant(ADD_ONLY, policy="none", status=True)
    assert ADD_ONLY in chat_tag_grants.read_pending_grants()
    capsys.readouterr()

    assert snap.restore_main([str(bundle), "--mode", "replace", "--force", *unpinnable_argv()]) == 0

    assert chat_tag_grants.read_pending_grants() == {ADD_REMOVE: "add-remove"}
    chat_tag_grants.refresh_cache()
    assert chat_tag_grants.resolve_grant(ADD_ONLY) == ("none", True)
    output = capsys.readouterr().out
    assert (
        "tag-grants: 1 agent permission(s) not restored: "
        "the tag already has a permission on this computer"
    ) in output
    assert "tag-grants: 1 agent permission(s) carried as pending" in output


def test_a_move_to_a_new_computer_keeps_the_carried_grants_pending(tmp_path, monkeypatch):
    """A move to a new computer: the bundle brings the tag list, so the restore offers its grants."""
    src = _host(tmp_path, monkeypatch, "source")
    (src / "tags.json").write_text(json.dumps(TAGS), encoding="utf-8")
    assert chat_tag_grants.seed_default_grants([])
    chat_tag_grants.mint_grant(ADD_REMOVE, policy="add-remove", status=False)
    chat_tag_grants.mint_grant(ADD_ONLY, policy="add-only", status=True)
    out = tmp_path / "out"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    bundle = next(out.glob("kirocrew-snapshot-*.tar.gz"))

    dst = _host(tmp_path, monkeypatch, "restored")
    (dst / "tags.json").unlink(missing_ok=True)
    assert snap.restore_main([str(bundle), "--mode", "replace", "--force", *unpinnable_argv()]) == 0

    assert [t["id"] for t in json.loads((dst / "tags.json").read_text(encoding="utf-8"))] == [
        t["id"] for t in TAGS
    ]
    assert chat_tag_grants.read_pending_grants() == {
        ADD_REMOVE: "add-remove",
        ADD_ONLY: "add-only",
    }
    assert not (dst / "tag-grants" / "agent-tag-policy.json").exists()


def test_a_bundle_carrying_no_grants_still_prunes_gone_tags(tmp_path, monkeypatch):
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    assert set(chat_tag_grants.read_pending_grants()) == {ADD_REMOVE, ADD_ONLY}
    empty = _rewritten_bundle(tmp_path, bundle, lambda doc: doc["grants"].clear())

    (dst / "tags.json").write_text(json.dumps(TAGS[:1]), encoding="utf-8")
    assert snap.restore_main([str(empty), "--mode", "replace", "--force", *unpinnable_argv()]) == 0

    assert chat_tag_grants.read_pending_grants() == {ADD_REMOVE: "add-remove"}


def test_an_unreadable_pending_list_is_kept_not_replaced(tmp_path, monkeypatch, capsys):
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    pending = dst / "tag-grants" / "pending-grants.json"
    before = pending.read_bytes()
    real_read = chat_tag_grants._read_bounded_json

    def unreadable(path, limit):
        if path == pending:
            raise PermissionError("pending list unreadable")
        return real_read(path, limit)

    monkeypatch.setattr(chat_tag_grants, "_read_bounded_json", unreadable)
    capsys.readouterr()
    assert snap.restore_main([str(bundle), "--mode", "replace", "--force", *unpinnable_argv()]) == 0

    assert pending.read_bytes() == before
    assert "tag-grants: could not record the carried grants" in capsys.readouterr().out


def test_a_failed_probe_of_the_pending_list_keeps_it(tmp_path, monkeypatch):
    """Newer Pythons answer exists() False on an EIO; that must not read as no list."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    pending = dst / "tag-grants" / "pending-grants.json"
    before = pending.read_bytes()
    real_exists, real_stat = Path.exists, os.stat

    def hides_errors(self, *args, **kwargs):
        return False if self == pending else real_exists(self, *args, **kwargs)

    def eio(path, *args, **kwargs):
        if os.fspath(path) == os.fspath(pending):
            raise OSError(errno.EIO, "probe failed", os.fspath(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", hides_errors)
    monkeypatch.setattr(os, "stat", eio)
    with pytest.raises(OSError):
        chat_tag_grants.add_pending_grants({ADD_ONLY: "add-remove"})
    monkeypatch.setattr(os, "stat", real_stat)

    assert pending.read_bytes() == before


def test_a_non_ascii_pending_mac_is_refused_not_a_crash(tmp_path, monkeypatch):
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    pending = dst / "tag-grants" / "pending-grants.json"
    doc = json.loads(pending.read_text())
    doc["mac"] = "é"
    pending.write_text(json.dumps(doc))

    assert chat_tag_grants.read_pending_grants() == {}
    # A refused list confirms nothing, so the restore replaces it with what it carried.
    assert snap.restore_main([str(bundle), "--mode", "replace", "--force", *unpinnable_argv()]) == 0
    assert set(chat_tag_grants.read_pending_grants()) == {ADD_REMOVE, ADD_ONLY}


def test_a_restore_that_keeps_nothing_still_prunes_gone_tags(tmp_path, monkeypatch, capsys):
    """Every carried id filtered out: entries already pending for gone tags are dropped too."""
    bundle = _source_bundle(tmp_path, monkeypatch)
    dst = _restored_host(tmp_path, monkeypatch, bundle)
    assert set(chat_tag_grants.read_pending_grants()) == {ADD_REMOVE, ADD_ONLY}

    # Both tags left this computer's list without the delete route (an edit to tags.json).
    (dst / "tags.json").write_text("[]", encoding="utf-8")
    assert snap.restore_main([str(bundle), "--mode", "replace", "--force", *unpinnable_argv()]) == 0

    assert chat_tag_grants.read_pending_grants() == {}
    assert not (dst / "tag-grants" / "pending-grants.json").exists()
    assert "2 agent permission(s) not restored" in capsys.readouterr().out


@pytest.mark.parametrize(
    "tags",
    [
        "\ufeff" + json.dumps(TAGS),
        json.dumps([*TAGS, {"name": "no id"}, {"id": 1}, {"id": ""}, {"id": [ADD_ONLY]}, "x"]),
    ],
    ids=["utf8-bom", "rows-the-tag-store-keeps-but-skips"],
)
def test_a_vocabulary_the_tag_store_loads_keeps_the_carried_grants(
    tmp_path, monkeypatch, capsys, tags
):
    bundle = _source_bundle(tmp_path, monkeypatch)

    _restored_host(tmp_path, monkeypatch, bundle, tags=tags)

    assert set(chat_tag_grants.read_pending_grants()) == {ADD_REMOVE, ADD_ONLY}
    assert "2 agent permission(s) carried as pending" in capsys.readouterr().out


@pytest.mark.parametrize(
    "tags",
    ["not json", json.dumps({"id": ADD_ONLY}), "\ufeff" + json.dumps({"id": ADD_ONLY})],
    ids=["not-json", "not-a-list", "bom-not-a-list"],
)
def test_an_unreadable_vocabulary_records_no_permission(tmp_path, monkeypatch, capsys, tags):
    bundle = _source_bundle(tmp_path, monkeypatch)

    dst = _restored_host(tmp_path, monkeypatch, bundle, tags=tags)

    assert not (dst / "tag-grants" / "pending-grants.json").exists()
    assert "tag-grants: not restored (the tag list" in capsys.readouterr().out
