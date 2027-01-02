"""First-run publication boundary. Run this file directly for an offline synthetic smoke."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest
from test_memory_cloud_sync_restore_stores import _doc, _fact, _lesson, _read_in_fresh_crew

from kiro_crew.memory_cloud_sync import cloud, records, restore
from kiro_crew.memory_cloud_sync.restore_snapshot import MAX_ROWS, InvalidSnapshot

pytestmark = pytest.mark.skipif(os.name != "posix", reason="exclusive staged POSIX install")
SOURCE = "c" * 32
VERSION = "019f0000-0000-7000-8000-000000000010"
OWNER = "a" * 64
_ROWS = [_fact(), _fact("member:mate", raw='"Central time"'), _lesson("member:mate", "rule")]


def _jsonl(rows, **changes):
    header = dict(
        format="kiro-crew-memory/1",
        instanceId=SOURCE,
        instanceName="Synthetic",
        generatedAt="2026-12-18T00:00:00Z",
        version=VERSION,
        count=len(rows),
    )
    return b"".join(
        json.dumps(obj, ensure_ascii=False).encode() + b"\n"
        for obj in [{**header, **changes}, *rows]
    )


class Offline:
    """Only tests supply bytes or owner proofs. No endpoint, token or offline flag in setup."""

    def __init__(self, data, final_owner=OWNER):
        self.data = data
        self.final_owner = final_owner
        self.downloads = 0
        self.checks = []

    async def download(self, instance_id, write):
        self.downloads += 1
        await write(self.data)
        return OWNER

    async def verify_unchanged(self, instance_id, version, *, record_revisions):
        self.checks.append((instance_id, version, record_revisions))
        if isinstance(self.final_owner, Exception):
            raise self.final_owner
        return self.final_owner


def _install(remote, destination, source=SOURCE):
    return asyncio.run(restore._install(remote, source, destination))


def test_supported_snapshot_is_independent_readable_crew_home(tmp_path):
    remote = Offline(_jsonl(_ROWS))
    home = tmp_path / "copy"
    assert _install(remote, home) == 3
    assert remote.downloads == 1
    assert remote.checks == [(SOURCE, VERSION, {r["id"]: r["revision"] for r in _ROWS})]
    saved = json.loads((home / "memory_cloud_sync/instance.json").read_text())
    assert saved["source_id"] == SOURCE and saved["owner_binding"] == OWNER
    assert records.is_instance_id(saved["id"]) and saved["id"] != SOURCE
    assert not list(home.rglob("*.jsonl")) and not list(tmp_path.glob(".crew-restore-*"))
    actual = _read_in_fresh_crew(home, _ROWS)
    assert [x[1]["text"] for x in actual] == [r["content"] for r in _ROWS]
    assert actual[0][0] != actual[1][0] == actual[2][0]
    assert [x[2] for x in actual] == [r["metadata"]["crew.value"] for r in _ROWS]
    with pytest.raises(FileExistsError):
        _install(remote, home)
    assert remote.downloads == 1


def test_restored_preferences_do_not_require_legacy_migration(tmp_path):
    doc = _doc("preferences")
    text = "- I prefer dark mode\n"
    doc.update(content=text, summary=text)
    home = tmp_path / "copy"
    assert _install(Offline(_jsonl([doc])), home) == 1
    assert (home / "workspace/memory/preferences.md").read_text(encoding="utf-8") == text
    config = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert config.get("memory", {}).get("migrated", False) is True


def test_active_episode_without_source_validity_cannot_become_recallable(tmp_path):
    row = _fact()
    local_id = "episode:4719f366-0677-11ef-9262-0242ac120002"
    row.update(
        content="The synthetic billing job finished before midnight.",
        title="",
        id=records.remote_id("global", local_id, 0),
    )
    row["summary"] = row["content"]
    row["metadata"] = {
        "crew.sync": "1",
        "crew.store": "global",
        "crew.kind": "episode",
        "crew.id": local_id,
        "crew.importance": "0.7",
        "crew.episode": '{"conversation_id":null}',
        "crew.created_at": row["createdAt"],
        "crew.updated_at": row["createdAt"],
    }
    with pytest.raises(InvalidSnapshot, match="line 3"):
        _install(Offline(_jsonl([_fact(), row])), tmp_path / "copy")
    assert not list(tmp_path.iterdir())


def test_separate_installs_get_separate_ids_and_stores(tmp_path):
    ids, stores = set(), set()
    for name in ("first", "second"):
        home = tmp_path / name
        _install(Offline(_jsonl(_ROWS)), home)
        ids.add(json.loads((home / "memory_cloud_sync/instance.json").read_text())["id"])
        stores.add(json.loads((home / "config.json").read_text())["agents"]["mate"]["memory_store"])
    assert len(ids) == len(stores) == 2 and SOURCE not in ids


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xff\n",
        b"[]\n",
        b"{}\n",
        _jsonl([], instanceId="d" * 32),
        _jsonl([], version="latest"),
        _jsonl([], version=VERSION.replace("7000", "4000")),
        _jsonl([], count=False),
        _jsonl([], count=MAX_ROWS + 1),
        _jsonl([], generatedAt="yesterday"),
        _jsonl([], format="kiro-crew-memory/2"),
        _jsonl([], unexpected=True),
        _jsonl([], count=1),
        _jsonl([_fact()], count=0),
        _jsonl([]) + b"\n",
        _jsonl([_fact()]).replace(b'"status": "active"', b'"status":"retired", "status":"active"'),
        _jsonl([_fact(), _fact()]),
        _jsonl([_fact(), {**_fact(), "id": records.remote_id("global", "fact:user.timezone", 1)}]),
        _jsonl([_fact(), {**_lesson("member:mate", "rule"), "id": "arbitrary"}]),
        _jsonl([{**_fact(), "status": "retired"}]),
        _jsonl([{**_fact(), "scope": []}]),
        _jsonl([{**_fact(), "revision": True}]),
        _jsonl([{**_fact(), "scopes": [4]}]),
        _jsonl([{**_fact(), "metadata": {**_fact()["metadata"], "crew.store": "member:../mate"}}]),
        _jsonl([{**_fact(), "summary": "Unknown independent meaning"}]),
        _jsonl([_fact(), {**_fact(), "metadata": {**_fact()["metadata"], "crew.kind": "episode"}}]),
    ],
)
def test_invalid_files_never_publish_partial_home_or_run_freshness(tmp_path, data):
    remote = Offline(data)
    with pytest.raises(InvalidSnapshot, match="line"):
        _install(remote, tmp_path / "new")
    assert not remote.checks and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "final",
    [
        "b" * 64,
        cloud.CloudError("ListMemoryChanges", "gone"),
        cloud.CloudError("ListMemories", "conflict"),
    ],
)
def test_freshness_or_owner_failure_discards_completed_staging(tmp_path, final):
    remote = Offline(_jsonl(_ROWS), final)
    with pytest.raises(cloud.CloudError):
        _install(remote, tmp_path / "new")
    assert len(remote.checks) == 1 and not list(tmp_path.iterdir())


def test_publish_never_overwrites_concurrent_initialization(tmp_path):
    home = tmp_path / "raced"

    class Raced(Offline):
        async def verify_unchanged(self, *args, **kwargs):
            home.mkdir()
            (home / "config.json").write_bytes(b"keep these exact bytes")
            return await super().verify_unchanged(*args, **kwargs)

    with pytest.raises(FileExistsError):
        _install(Raced(_jsonl(_ROWS)), home)
    assert [p.name for p in home.iterdir()] == ["config.json"]
    assert (home / "config.json").read_bytes() == b"keep these exact bytes"
    assert list(tmp_path.iterdir()) == [home]


@pytest.mark.parametrize("kind", ["directory", "dangling", "db"])
def test_preexisting_or_link_never_even_downloads(tmp_path, kind):
    target = tmp_path / "existing"
    if kind == "directory":
        target.mkdir()
    elif kind == "dangling":
        target.symlink_to(tmp_path / "missing")
    else:
        target.write_bytes(b"existing db")
    remote = Offline(_jsonl([]))
    with pytest.raises(FileExistsError):
        _install(remote, target)
    assert remote.downloads == 0


def test_unsupported_exclusive_rename_has_no_fallback(tmp_path, monkeypatch):
    def unavailable(*args, **kwargs):
        raise NotImplementedError

    monkeypatch.setattr(restore, "rename_noreplace", unavailable)
    with pytest.raises(NotImplementedError):
        _install(Offline(_jsonl([])), tmp_path / "new")
    assert not list(tmp_path.iterdir())


def test_shared_home_refuses_before_login(monkeypatch):
    from kiro_crew.memory_cloud_sync import service

    monkeypatch.setattr(service, "_shared_crew", lambda: True)
    with pytest.raises(cloud.CloudError, match="forbidden"):
        restore.list_instances()


def _smoke() -> None:
    # The optional *synthetic* file is test input, never a setup CLI option.
    data = Path(sys.argv[1]).read_bytes() if len(sys.argv) > 1 else _jsonl(_ROWS)
    header, *rows = [json.loads(line) for line in data.splitlines()]
    with tempfile.TemporaryDirectory(prefix=".restore-smoke-", dir=Path.cwd()) as tmp:
        root = Path(tmp)
        # Both writes are the standalone smoke's own process (this file run as a script).
        os.environ["KIROCREW_HOME"] = str(root / "offline-owner")  # flake-ok: not a test
        os.environ["HOME"] = str(root / "offline-user")  # flake-ok: not a test
        target = root / "new-home"
        count = _install(Offline(data), target, header["instanceId"])
        results = _read_in_fresh_crew(target, rows)
        assert count == len(results) == len(rows)
        for row, (_, item, raw) in zip(rows, results, strict=True):
            assert item["text"] == row["content"]
            if "crew.value" in row["metadata"]:
                assert raw == row["metadata"]["crew.value"]
            print(row["metadata"]["crew.store"], item["id"], repr(item["text"]))
        print(f"Read {count} records in a fresh Crew process. Disposable local home only.")


if __name__ == "__main__":
    _smoke()
