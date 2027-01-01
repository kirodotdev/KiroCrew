"""The backup-target contract script: one walk through every operation.

It takes any object that satisfies :class:`kiro_crew.backup_target.BackupTarget` plus the
two raw-byte helpers a transport needs (``put_upload`` and ``fetch_download``), so the same
script runs against the in-process fake and against a real server.
"""

from __future__ import annotations

import hashlib
from typing import Any


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def upload_pack(target: Any, set_id: str, run_id: str, data: bytes) -> dict[str, Any]:
    """Create, PUT and finalize one pack; the declared sha256 is the bytes' own."""
    created = target.create_pack_upload(set_id, run_id, sha(data), len(data))
    if created.get("exists"):
        return created
    target.put_upload(created["uploadId"], data)
    return target.finalize_upload(created["uploadId"])


def commit_manifest(
    target: Any, set_id: str, run_id: str, manifest: bytes, if_head: str | None
) -> dict[str, Any]:
    upload = target.create_manifest_upload(set_id, run_id, sha(manifest), len(manifest))
    target.put_upload(upload["uploadId"], manifest)
    return target.commit_run(
        set_id,
        run_id,
        manifest_sha256=sha(manifest),
        manifest_upload_id=upload["uploadId"],
        if_head=if_head,
    )


def run_contract(target: Any) -> None:
    created = target.create_set("install-a", "laptop")
    set_id = created["setId"]
    assert created["created"] is True
    assert target.create_set("install-a", "laptop") == {"setId": set_id, "created": False}

    listed = target.list_sets()
    assert [s["setId"] for s in listed["sets"]] == [set_id]
    assert {"totalBytes", "usedBytes", "dailyBytes", "usedTodayBytes"} <= set(listed["quota"])

    begun = target.begin_run(set_id, install_id="install-a", crew_version="1", format_version=3)
    run_id = begun["runId"]
    assert begun["resumed"] is False

    # The same install begins again: the same open run comes back, never a refusal.
    again = target.begin_run(set_id, install_id="install-a", crew_version="1", format_version=3)
    assert again["runId"] == run_id
    assert again["resumed"] is True

    # A declared sha256 that is not the bytes' own is refused at finalize.
    pending = target.create_pack_upload(set_id, run_id, sha(b"declared"), len(b"other"))
    target.put_upload(pending["uploadId"], b"other")
    try:
        target.finalize_upload(pending["uploadId"])
    except Exception as exc:  # noqa: BLE001 - the contract names the status, not the class
        assert getattr(exc, "status", None) == 400
    else:
        raise AssertionError("finalize accepted bytes whose sha256 differs from the declared one")

    packs = [b"pack-one" * 100, b"pack-two" * 100]
    assert target.check_packs(set_id, run_id, [sha(p) for p in packs])["missing"] == [
        sha(p) for p in packs
    ]
    for pack in packs:
        upload_pack(target, set_id, run_id, pack)
    assert target.check_packs(set_id, run_id, [sha(p) for p in packs])["missing"] == []
    assert upload_pack(target, set_id, run_id, packs[0]) == {"exists": True}

    renewed = target.renew_run(set_id, run_id, install_id="install-a")
    assert renewed["leaseUntil"] <= begun["maxUntil"]

    manifest = b'{"format":"kirocrew-backup/3","run":1}'
    assert commit_manifest(target, set_id, run_id, manifest, None)["headRunId"] == run_id
    assert [r["runId"] for r in target.list_runs(set_id)] == [run_id]
    assert target.get_run(set_id, run_id)["manifest"] == manifest
    for pack in packs:
        url = target.get_pack_download(set_id, sha(pack))["url"]
        assert sha(target.fetch_download(url)) == sha(pack)

    # A second run with one changed chunk uploads exactly one new pack.
    second = target.begin_run(
        set_id, install_id="install-a", base_run_id=run_id, crew_version="1", format_version=3
    )
    assert second["resumed"] is False
    changed = b"pack-two-changed" * 100
    wanted = [sha(packs[0]), sha(changed)]
    missing = target.check_packs(set_id, second["runId"], wanted)["missing"]
    assert missing == [sha(changed)]
    for pack in (packs[0], changed):
        if sha(pack) in missing:
            upload_pack(target, set_id, second["runId"], pack)
    manifest2 = b'{"format":"kirocrew-backup/3","run":2}'
    assert (
        commit_manifest(target, set_id, second["runId"], manifest2, run_id)["headRunId"]
        == second["runId"]
    )

    # A commit whose head is stale is refused with head_moved.
    third = target.begin_run(set_id, install_id="install-a", base_run_id=second["runId"])
    try:
        commit_manifest(target, set_id, third["runId"], b"{}", run_id)
    except Exception as exc:  # noqa: BLE001
        assert getattr(exc, "code", None) == "head_moved"
    else:
        raise AssertionError("commit with a stale ifHead was accepted")
