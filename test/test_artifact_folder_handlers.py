"""Tests for the artifact-folder HTTP handlers.

Mirrors ``test_artifacts_handlers.py``: MagicMock requests + a real
:class:`ArtifactStore` and :class:`ArtifactFolderStore` rooted at tmp dirs.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from body_stream_helpers import attach_json_body

from kiro_crew import artifacts as art_mod
from kiro_crew.artifacts import ArtifactFolderStore, ArtifactNotFoundError, ArtifactStore
from kiro_crew.dashboard.handlers.artifacts import (
    api_artifact_folder_create,
    api_artifact_folder_delete,
    api_artifact_folder_update,
    api_artifact_folders,
    api_artifact_set_folder,
    api_artifact_update,
    api_artifacts_create,
    api_artifacts_list,
)

# ── Fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def stores(tmp_path: Path, monkeypatch):
    """Isolated artifact + folder stores wired into the module globals."""
    store = ArtifactStore(root=tmp_path / "artifacts")
    fstore = ArtifactFolderStore(path=tmp_path / "artifact_folders.json")
    monkeypatch.setattr(art_mod, "_default_store", store)
    monkeypatch.setattr(art_mod, "_default_folder_store", fstore)
    return store, fstore


@pytest.fixture
def patch_restricted(monkeypatch):
    from kiro_crew.dashboard.handlers import artifacts as art_handlers

    def _stub(_state, req) -> bool:
        return req.app.get("_restricted_session", False)

    monkeypatch.setattr(art_handlers, "_is_restricted_session", _stub)


def _request(
    *,
    body: dict | None = None,
    match: dict | None = None,
    query: dict | None = None,
    restricted: bool = False,
) -> MagicMock:
    req = MagicMock()
    req.headers = {"X-Session-Key": "dashboard:test"}
    req.match_info = match or {}
    req.query = query or {}
    encoded = json.dumps(body).encode() if isinstance(body, dict) else b""
    attach_json_body(req, encoded)
    req.app = {"state": MagicMock(), "_restricted_session": restricted}
    return req


def _body(resp) -> dict:
    return json.loads(resp.body)


# ── List ─────────────────────────────────────────────────────────────────────


class TestFoldersList:
    @pytest.mark.asyncio
    async def test_empty(self, stores) -> None:
        resp = await api_artifact_folders(_request())
        assert resp.status == 200
        assert _body(resp)["folders"] == []

    @pytest.mark.asyncio
    async def test_lists_with_counts_and_path(self, stores) -> None:
        store, fstore = stores
        f = fstore.create("Reports")
        store.create(name="a", content="x", folder_id=f["id"])
        resp = await api_artifact_folders(_request())
        folders = _body(resp)["folders"]
        assert len(folders) == 1
        assert folders[0]["item_count"] == 1
        assert folders[0]["path"] == "Reports"


# ── Create ───────────────────────────────────────────────────────────────────


class TestFolderCreate:
    @pytest.mark.asyncio
    async def test_create_root(self, stores, patch_restricted) -> None:
        resp = await api_artifact_folder_create(_request(body={"name": "Reports"}))
        assert resp.status == 201
        assert _body(resp)["name"] == "Reports"

    @pytest.mark.asyncio
    async def test_create_with_parent_path_mkdir_p(self, stores, patch_restricted) -> None:
        _store, fstore = stores
        resp = await api_artifact_folder_create(
            _request(body={"name": "Q3", "parent": "A/B"})
        )
        assert resp.status == 201
        # A, B (auto-created) and Q3 now exist.
        assert len(fstore.list()) == 3
        assert _body(resp)["path"] == "A/B/Q3"

    @pytest.mark.asyncio
    async def test_missing_name_400(self, stores, patch_restricted) -> None:
        resp = await api_artifact_folder_create(_request(body={"name": "  "}))
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_parent_id_is_id_only_no_path_autocreate(
        self, stores, patch_restricted
    ) -> None:
        """``parent_id`` must never be interpreted as a path (id-only contract):
        a path-looking value errors instead of mkdir-p'ing folders."""
        _store, fstore = stores
        resp = await api_artifact_folder_create(
            _request(body={"name": "Q3", "parent_id": "A/B"})
        )
        assert resp.status == 400
        # Nothing was auto-created — not A, not B, not Q3.
        assert fstore.list() == []

    @pytest.mark.asyncio
    async def test_parent_id_accepts_real_id(self, stores, patch_restricted) -> None:
        _store, fstore = stores
        parent = fstore.create("Reports")
        resp = await api_artifact_folder_create(
            _request(body={"name": "Q3", "parent_id": parent["id"]})
        )
        assert resp.status == 201
        assert _body(resp)["path"] == "Reports/Q3"

    @pytest.mark.asyncio
    async def test_restricted_denied(self, stores, patch_restricted) -> None:
        resp = await api_artifact_folder_create(
            _request(body={"name": "X"}, restricted=True)
        )
        assert resp.status == 403

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "extra",
        [{"parent": "A/B", "color": "red"}, {"parent": "/".join(f"L{i}" for i in range(20))}],
        ids=["bad-color", "too-deep-for-a-child"],
    )
    async def test_refused_create_saves_no_parent_folders(
        self, stores, patch_restricted, extra: dict
    ) -> None:
        _store, fstore = stores
        resp = await api_artifact_folder_create(_request(body={"name": "X", **extra}))
        assert resp.status == 400
        assert fstore.list() == []

    @pytest.mark.asyncio
    async def test_store_lookup_runs_off_the_event_loop(
        self, stores, patch_restricted, monkeypatch
    ) -> None:
        # The first lookup builds the store, which reads the folder index from disk.
        _store, fstore = stores
        threads: list[int] = []

        def _lookup() -> ArtifactFolderStore:
            threads.append(threading.get_ident())
            return fstore

        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.artifacts.get_default_folder_store", _lookup
        )
        resp = await api_artifact_folder_create(_request(body={"name": "Q3", "parent": "Reports"}))
        assert resp.status == 201
        assert threads and threading.get_ident() not in threads


# ── Update ───────────────────────────────────────────────────────────────────


class TestFolderUpdate:
    @pytest.mark.asyncio
    async def test_rename(self, stores, patch_restricted) -> None:
        _store, fstore = stores
        f = fstore.create("Old")
        resp = await api_artifact_folder_update(
            _request(body={"name": "New"}, match={"id": f["id"]})
        )
        assert resp.status == 200
        assert fstore.get(f["id"])["name"] == "New"

    @pytest.mark.asyncio
    async def test_a_null_name_is_not_a_rename(self, stores, patch_restricted) -> None:
        """``{"name": null}`` must not rename the folder to the text "None"."""
        _store, fstore = stores
        f = fstore.create("Old")
        resp = await api_artifact_folder_update(
            _request(body={"name": None, "color": "#336699"}, match={"id": f["id"]})
        )
        assert resp.status == 200
        stored = fstore.get(f["id"])
        assert stored["name"] == "Old"
        assert stored["color"] == "#336699"

    @pytest.mark.asyncio
    async def test_reparent_cycle_400(self, stores, patch_restricted) -> None:
        _store, fstore = stores
        a = fstore.create("A")
        b = fstore.create("B", parent_id=a["id"])
        resp = await api_artifact_folder_update(
            _request(body={"parent_id": b["id"]}, match={"id": a["id"]})
        )
        assert resp.status == 400

    @pytest.mark.parametrize("raw", ["1e999", "-1e999"])
    @pytest.mark.asyncio
    async def test_infinite_order_400(self, stores, patch_restricted, raw: str) -> None:
        """JSON reads ``1e999`` as an infinite float: a 400, never a 500."""
        _store, fstore = stores
        f = fstore.create("A")
        body = json.loads(f'{{"order": {raw}}}')
        resp = await api_artifact_folder_update(_request(body=body, match={"id": f["id"]}))
        assert resp.status == 400
        assert fstore.get(f["id"])["order"] == f["order"]

    @pytest.mark.parametrize(
        "bad",
        [
            {"order": "abc"},
            {"color": "red"},
            {"parent_id": "child"},
        ],
        ids=["bad-order", "bad-color", "reparent-cycle"],
    )
    @pytest.mark.asyncio
    async def test_refused_field_saves_nothing(self, stores, patch_restricted, bad) -> None:
        """One bad field 400s the whole PATCH and leaves the folder as it was."""
        _store, fstore = stores
        f = fstore.create("Old", color="#112233")
        child = fstore.create("Child", parent_id=f["id"])
        if bad.get("parent_id") == "child":
            bad = {"parent_id": child["id"]}
        before = fstore.get(f["id"])
        body = {"name": "New", "icon": "🔥", "color": "#445566", "order": 7, **bad}
        resp = await api_artifact_folder_update(_request(body=body, match={"id": f["id"]}))
        assert resp.status == 400
        assert fstore.get(f["id"]) == before

    @pytest.mark.asyncio
    async def test_unknown_404(self, stores, patch_restricted) -> None:
        resp = await api_artifact_folder_update(
            _request(body={"name": "x"}, match={"id": "nope"})
        )
        assert resp.status == 404


# ── Delete ───────────────────────────────────────────────────────────────────


class TestFolderDelete:
    @pytest.mark.asyncio
    async def test_keep_default(self, stores, patch_restricted) -> None:
        store, fstore = stores
        f = fstore.create("F")
        art = store.create(name="a", content="x", folder_id=f["id"])
        resp = await api_artifact_folder_delete(_request(match={"id": f["id"]}))
        assert resp.status == 200
        assert _body(resp)["ok"] is True
        # Artifact kept, re-parented to root.
        assert store.get(art.slug).folder_id == ""

    @pytest.mark.asyncio
    async def test_cascade_query(self, stores, patch_restricted) -> None:
        store, fstore = stores
        f = fstore.create("F")
        art = store.create(name="a", content="x", folder_id=f["id"])
        resp = await api_artifact_folder_delete(
            _request(match={"id": f["id"]}, query={"delete_contents": "true"})
        )
        assert resp.status == 200
        with pytest.raises(ArtifactNotFoundError):
            store.get(art.slug)

    @pytest.mark.asyncio
    async def test_cascade_withdraws_the_published_copy_before_destroying_it(
        self, stores, patch_restricted, monkeypatch
    ) -> None:
        """The cascade destroys artifacts through `ArtifactStore.delete`, which knows
        nothing about publications, so on its own it erases the record while the public
        copy stays served, with nothing left able to withdraw it. The cascade must
        withdraw the published copy first, the same rule as the single delete, reached
        through the folder door.
        """
        import kiro_crew.publish_sync as _ps
        from kiro_crew.artifacts import ArtifactPublication

        store, fstore = stores
        f = fstore.create("F")
        art = store.create(name="a", content="x", folder_id=f["id"])
        store.set_publication(
            art.slug,
            ArtifactPublication(
                provider="default", artifact_id="uuid-1", view_url="https://d/a", visibility="PUBLIC"
            ),
        )

        withdrawn: list[str] = []

        async def _withdraw(a):
            withdrawn.append(a.slug)
            return _ps.DeleteWithdrawal.WITHDRAWN

        monkeypatch.setattr("kiro_crew.publish_sync.delete_for_artifact", _withdraw)
        resp = await api_artifact_folder_delete(
            _request(match={"id": f["id"]}, query={"delete_contents": "true"})
        )
        assert resp.status == 200
        # The copy was withdrawn, and only then was the artifact destroyed.
        assert withdrawn == [art.slug]
        with pytest.raises(ArtifactNotFoundError):
            store.get(art.slug)

    @pytest.mark.asyncio
    async def test_cascade_withdraws_a_copy_whose_content_leads_outside_the_store(
        self, stores, patch_restricted, monkeypatch, tmp_path
    ) -> None:
        """The withdrawal needs the record alone, so a content file the store refuses to
        read cannot leave the copy served and the artifact kept."""
        import kiro_crew.publish_sync as _ps
        from kiro_crew.artifacts import ArtifactPublication

        store, fstore = stores
        f = fstore.create("F")
        art = store.create(name="a", content="x", folder_id=f["id"])
        store.set_publication(
            art.slug,
            ArtifactPublication(
                provider="default", artifact_id="uuid-1", view_url="https://d/a", visibility="PUBLIC"
            ),
        )
        outside = tmp_path / "outside.txt"
        outside.write_text("a made-up line outside the store", encoding="utf-8")
        current = store.root / art.slug / "current.html"
        current.unlink()
        # A file link needs a real symlink: listed in test/requires-real-symlinks.txt.
        current.symlink_to(outside)

        withdrawn: list[str] = []

        async def _withdraw(a):
            withdrawn.append(a.slug)
            return _ps.DeleteWithdrawal.WITHDRAWN

        monkeypatch.setattr("kiro_crew.publish_sync.delete_for_artifact", _withdraw)
        resp = await api_artifact_folder_delete(
            _request(match={"id": f["id"]}, query={"delete_contents": "true"})
        )
        assert resp.status == 200
        assert withdrawn == [art.slug]
        assert not (store.root / art.slug).exists()
        assert outside.read_text(encoding="utf-8") == "a made-up line outside the store"

    @pytest.mark.asyncio
    async def test_cascade_refuses_when_a_published_copy_cannot_be_withdrawn(
        self, stores, patch_restricted, monkeypatch
    ) -> None:
        """One copy that will not come down refuses the WHOLE cascade, and nothing is
        destroyed -- not the artifact, not the folder.

        A folder that refuses to delete is recoverable: restore access and retry, or
        unpublish deliberately. A public copy whose only handle was just erased is not.
        """
        import kiro_crew.publish_sync as _ps
        from kiro_crew.artifacts import ArtifactPublication

        store, fstore = stores
        f = fstore.create("F")
        art = store.create(name="a", content="x", folder_id=f["id"])
        store.set_publication(
            art.slug,
            ArtifactPublication(
                provider="default", artifact_id="uuid-1", view_url="https://d/a", visibility="PUBLIC"
            ),
        )

        async def _stuck(a):
            return _ps.DeleteWithdrawal.UNREACHABLE

        monkeypatch.setattr("kiro_crew.publish_sync.delete_for_artifact", _stuck)
        resp = await api_artifact_folder_delete(
            _request(match={"id": f["id"]}, query={"delete_contents": "true"})
        )
        assert resp.status == 502
        # Nothing destroyed: the artifact, its handle, and the folder all survive.
        assert store.get(art.slug).publication is not None
        assert fstore.exists(f["id"])

    @pytest.mark.asyncio
    async def test_cascade_keeps_an_artifact_moved_in_after_the_preflight(
        self, stores, patch_restricted, monkeypatch
    ) -> None:
        """An artifact filed into the subtree AFTER the withdrawal preflight has a
        publication the preflight never withdrew. Destroying it would erase the only
        handle able to reach a copy that is still served, so the cascade keeps it.

        The preflight and the destruction are two separate steps with no lock spanning
        them, so the invariant is enforced where the destruction happens -- on the
        publication itself -- rather than by trusting the earlier enumeration.
        """
        import kiro_crew.publish_sync as _ps
        from kiro_crew.artifacts import ArtifactPublication

        store, fstore = stores
        f = fstore.create("F")
        early = store.create(name="early", content="x", folder_id=f["id"])
        store.set_publication(
            early.slug,
            ArtifactPublication(
                provider="default", artifact_id="uuid-1", view_url="https://d/1", visibility="PUBLIC"
            ),
        )
        late = store.create(name="late", content="x", folder_id="")

        async def _withdraw(a):
            return _ps.DeleteWithdrawal.WITHDRAWN

        monkeypatch.setattr("kiro_crew.publish_sync.delete_for_artifact", _withdraw)

        real_delete = fstore.delete

        def _move_in_then_delete(fid: str, **kw):
            # Models the production window precisely: the preflight has finished
            # (so it never saw this artifact) and Phase 2's scan has not run yet.
            store.set_folder(late.slug, f["id"])
            store.set_publication(
                late.slug,
                ArtifactPublication(
                    provider="default",
                    artifact_id="uuid-2",
                    view_url="https://d/2",
                    visibility="PUBLIC",
                ),
            )
            return real_delete(fid, **kw)

        monkeypatch.setattr(fstore, "delete", _move_in_then_delete)
        resp = await api_artifact_folder_delete(
            _request(match={"id": f["id"]}, query={"delete_contents": "true"})
        )
        assert resp.status == 200
        body = _body(resp)
        # The withdrawn one is gone; the late arrival survives WITH its handle.
        assert body["deleted_artifact_slugs"] == [early.slug]
        assert body["kept_published_artifact_slugs"] == [late.slug]
        assert store.get(late.slug).publication is not None
        assert late.slug in body["notice"]

    @pytest.mark.asyncio
    async def test_cascade_keeps_a_copy_published_after_the_scan_snapshot(
        self, stores, patch_restricted, monkeypatch
    ) -> None:
        """The narrowest window: the artifact was unpublished when the cascade's scan
        listed it, and a publish lands before its own delete runs.

        A check in the cascade loop cannot catch this -- it reads the snapshot, and the
        publish happens after. Only asking `delete` itself, where the check shares the
        lock with the removal, refuses it.
        """
        import kiro_crew.publish_sync as _ps
        from kiro_crew.artifacts import ArtifactPublication

        store, fstore = stores
        f = fstore.create("F")
        art = store.create(name="a", content="x", folder_id=f["id"])

        async def _withdraw(a):  # pragma: no cover -- nothing published at preflight
            return _ps.DeleteWithdrawal.WITHDRAWN

        monkeypatch.setattr("kiro_crew.publish_sync.delete_for_artifact", _withdraw)

        real_list = store.list
        calls: list[int] = []

        def _publish_after_the_snapshot(*a, **kw):
            arts = real_list(*a, **kw)
            calls.append(1)
            # Call 1 is the withdrawal preflight, which correctly finds nothing to do.
            # Call 2 is the cascade's own scan: publish after its snapshot is taken, so
            # the artifact is published by the time its delete runs.
            if len(calls) == 2:
                store.set_publication(
                    art.slug,
                    ArtifactPublication(
                        provider="default",
                        artifact_id="uuid-9",
                        view_url="https://d/9",
                        visibility="PUBLIC",
                    ),
                )
            return arts

        monkeypatch.setattr(store, "list", _publish_after_the_snapshot)
        resp = await api_artifact_folder_delete(
            _request(match={"id": f["id"]}, query={"delete_contents": "true"})
        )
        assert resp.status == 200
        body = _body(resp)
        assert len(calls) >= 2, "the cascade scan never ran, so nothing was raced"
        # Refused at the store, under the same lock as the removal.
        assert body["deleted_artifact_slugs"] == []
        assert body["kept_published_artifact_slugs"] == [art.slug]
        assert store.get(art.slug).publication is not None

    @pytest.mark.asyncio
    async def test_unknown_404(self, stores, patch_restricted) -> None:
        resp = await api_artifact_folder_delete(_request(match={"id": "nope"}))
        assert resp.status == 404


# ── Set folder (move artifact) ───────────────────────────────────────────────


class TestSetFolder:
    @pytest.mark.asyncio
    async def test_move_by_id(self, stores, patch_restricted) -> None:
        store, fstore = stores
        f = fstore.create("F")
        art = store.create(name="a", content="x")
        resp = await api_artifact_set_folder(
            _request(body={"folder_id": f["id"]}, match={"slug": art.slug})
        )
        assert resp.status == 200
        assert store.get(art.slug).folder_id == f["id"]

    @pytest.mark.asyncio
    async def test_move_by_path_mkdir_p(self, stores, patch_restricted) -> None:
        store, fstore = stores
        art = store.create(name="a", content="x")
        resp = await api_artifact_set_folder(
            _request(body={"folder": "A/B"}, match={"slug": art.slug})
        )
        assert resp.status == 200
        leaf = fstore.resolve_path("A/B")
        assert store.get(art.slug).folder_id == leaf

    @pytest.mark.asyncio
    async def test_unfile(self, stores, patch_restricted) -> None:
        store, fstore = stores
        f = fstore.create("F")
        art = store.create(name="a", content="x", folder_id=f["id"])
        resp = await api_artifact_set_folder(
            _request(body={"folder": ""}, match={"slug": art.slug})
        )
        assert resp.status == 200
        assert store.get(art.slug).folder_id == ""

    @pytest.mark.asyncio
    async def test_dangling_id_400(self, stores, patch_restricted) -> None:
        store, _fstore = stores
        art = store.create(name="a", content="x")
        resp = await api_artifact_set_folder(
            _request(body={"folder_id": "ghost"}, match={"slug": art.slug})
        )
        assert resp.status == 400

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("slug", "status"), [("does-not-exist", 404), ("Bad Slug!", 400)])
    async def test_refused_slug_creates_no_folders(
        self, stores, patch_restricted, slug: str, status: int
    ) -> None:
        _store, fstore = stores
        resp = await api_artifact_set_folder(
            _request(body={"folder": "Inbox/Triage"}, match={"slug": slug})
        )
        assert resp.status == status
        assert fstore.list() == []


# ── Create/list artifact with folder ─────────────────────────────────────────


class TestArtifactCreateWithFolder:
    @pytest.mark.asyncio
    async def test_create_files_into_folder_path(self, stores, patch_restricted) -> None:
        store, fstore = stores
        resp = await api_artifacts_create(
            _request(body={"name": "doc", "content": "x", "folder": "Reports/Q3"})
        )
        assert resp.status == 201
        slug = _body(resp)["slug"]
        leaf = fstore.resolve_path("Reports/Q3")
        assert store.get(slug).folder_id == leaf

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("extra", "status"),
        [({"slug": "Bad Slug!"}, 400), ({"kind": "nope"}, 400), ({"slug": "taken"}, 409)],
        ids=["bad-slug", "bad-kind", "taken-slug"],
    )
    async def test_refused_save_creates_no_folders(
        self, stores, patch_restricted, extra: dict, status: int
    ) -> None:
        store, fstore = stores
        store.create(name="taken", content="x", slug="taken")
        resp = await api_artifacts_create(
            _request(body={"name": "x", "content": "y", "folder": "Inbox/Triage", **extra})
        )
        assert resp.status == status
        assert fstore.list() == []

    @pytest.mark.asyncio
    async def test_list_scopes_by_folder_query(self, stores) -> None:
        store, fstore = stores
        f = fstore.create("F")
        store.create(name="a", content="x", folder_id=f["id"])
        store.create(name="b", content="y")  # unfiled

        # ?folder=<id> → only that folder.
        resp = await api_artifacts_list(_request(query={"folder": f["id"]}))
        names = [a["name"] for a in _body(resp)["artifacts"]]
        assert names == ["a"]

        # ?folder= (empty) → unfiled only.
        resp = await api_artifacts_list(_request(query={"folder": ""}))
        names = [a["name"] for a in _body(resp)["artifacts"]]
        assert names == ["b"]

        # absent → all.
        resp = await api_artifacts_list(_request())
        assert len(_body(resp)["artifacts"]) == 2


# ── Audit context (review-bot security-controls) ────────────────────


class TestUpdateFolderAudit:
    @pytest.mark.asyncio
    async def test_update_with_folder_audits_folder_id(
        self, stores, patch_restricted, monkeypatch
    ) -> None:
        """When the generic update also places the artifact in a folder, the
        success SEL audit must carry ``folder_id`` (mutation audited with its
        full effect — matches ``api_artifact_set_folder``)."""
        from kiro_crew.dashboard.handlers import artifacts as art_handlers

        store, fstore = stores
        art = store.create(name="doc", content="x")
        f = fstore.create("Reports")
        audits: list[dict] = []

        def _spy(**kwargs) -> None:
            audits.append(kwargs)

        monkeypatch.setattr(art_handlers, "_audit", _spy)
        resp = await api_artifact_update(
            _request(body={"folder": f["id"]}, match={"slug": art.slug})
        )
        assert resp.status == 200
        success = [a for a in audits if a.get("outcome") == "success"]
        assert success, f"no success audit emitted: {audits}"
        assert success[-1]["extra"]["folder_id"] == f["id"]

    @pytest.mark.asyncio
    async def test_update_without_folder_audit_has_no_folder_key(
        self, stores, patch_restricted, monkeypatch
    ) -> None:
        from kiro_crew.dashboard.handlers import artifacts as art_handlers

        store, _fstore = stores
        art = store.create(name="doc", content="x")
        audits: list[dict] = []
        monkeypatch.setattr(art_handlers, "_audit", lambda **kw: audits.append(kw))
        resp = await api_artifact_update(
            _request(body={"description": "d"}, match={"slug": art.slug})
        )
        assert resp.status == 200
        success = [a for a in audits if a.get("outcome") == "success"]
        assert success and "folder_id" not in success[-1]["extra"]


# ── Folder color + auto-emoji icon ────────────────────


class TestFolderColorHandlers:
    @pytest.mark.asyncio
    async def test_create_with_color(self, stores, patch_restricted) -> None:
        resp = await api_artifact_folder_create(
            _request(body={"name": "Reports", "color": "#3B82F6"})
        )
        assert resp.status == 201
        assert _body(resp)["color"] == "#3b82f6"

    @pytest.mark.asyncio
    async def test_create_with_invalid_color_400(self, stores, patch_restricted) -> None:
        _store, fstore = stores
        resp = await api_artifact_folder_create(
            _request(body={"name": "Reports", "color": "not-a-color"})
        )
        assert resp.status == 400
        assert fstore.list() == []

    @pytest.mark.asyncio
    async def test_update_color_and_clear(self, stores, patch_restricted) -> None:
        _store, fstore = stores
        f = fstore.create("Reports")
        resp = await api_artifact_folder_update(
            _request(body={"color": "#ef4444"}, match={"id": f["id"]})
        )
        assert resp.status == 200
        assert _body(resp)["color"] == "#ef4444"
        resp = await api_artifact_folder_update(
            _request(body={"color": ""}, match={"id": f["id"]})
        )
        assert resp.status == 200
        assert "color" not in _body(resp)


class TestFolderAutoIcon:
    @pytest.mark.asyncio
    async def test_create_derives_emoji_icon(self, stores, patch_restricted, monkeypatch) -> None:
        """Create fires the background emoji task; a valid emoji is stored."""
        from kiro_crew.dashboard.handlers import artifacts as art_handlers

        async def _fake_gen(_state, _name: str) -> str:
            return "🚀"

        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.artifacts.generate_emoji_for_name", _fake_gen
        )
        _store, fstore = stores
        resp = await api_artifact_folder_create(_request(body={"name": "Rockets"}))
        assert resp.status == 201
        fid = _body(resp)["id"]
        # Drain the fire-and-forget icon task.
        for t in list(art_handlers._ARTIFACT_FOLDER_ICON_TASKS):
            await t
        assert fstore.get(fid)["icon"] == "🚀"

    @pytest.mark.asyncio
    async def test_rename_rederives_icon_but_explicit_icon_wins(
        self, stores, patch_restricted, monkeypatch
    ) -> None:
        from kiro_crew.dashboard.handlers import artifacts as art_handlers

        calls: list[str] = []

        async def _fake_gen(_state, name: str) -> str:
            calls.append(name)
            return "🐛"

        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.artifacts.generate_emoji_for_name", _fake_gen
        )
        _store, fstore = stores
        f = fstore.create("Old")
        # Rename → regenerates from the new name.
        resp = await api_artifact_folder_update(
            _request(body={"name": "Bugs"}, match={"id": f["id"]})
        )
        assert resp.status == 200
        for t in list(art_handlers._ARTIFACT_FOLDER_ICON_TASKS):
            await t
        assert fstore.get(f["id"])["icon"] == "🐛"
        assert calls == ["Bugs"]
        # Rename WITH an explicit icon → no regeneration; explicit icon wins.
        resp = await api_artifact_folder_update(
            _request(body={"name": "Fixes", "icon": "🔧"}, match={"id": f["id"]})
        )
        assert resp.status == 200
        for t in list(art_handlers._ARTIFACT_FOLDER_ICON_TASKS):
            await t
        assert fstore.get(f["id"])["icon"] == "🔧"
        assert calls == ["Bugs"]

    @pytest.mark.asyncio
    async def test_invalid_llm_reply_leaves_icon_unset(
        self, stores, patch_restricted, monkeypatch
    ) -> None:
        from kiro_crew.dashboard.handlers import artifacts as art_handlers

        async def _fake_gen(_state, _name: str) -> str:
            return ""  # generate_emoji_for_name returns "" on invalid replies

        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.artifacts.generate_emoji_for_name", _fake_gen
        )
        _store, fstore = stores
        resp = await api_artifact_folder_create(_request(body={"name": "Plain"}))
        assert resp.status == 201
        for t in list(art_handlers._ARTIFACT_FOLDER_ICON_TASKS):
            await t
        assert "icon" not in fstore.get(_body(resp)["id"])


class TestFolderIconRedaction:
    def test_serializer_redacts_icon_like_name(self) -> None:
        """_serialize_folder must run the icon through the same redaction as
        the folder name — icon is LLM-derived or user-supplied via the
        set_icon API, so it can't be served back to the dashboard verbatim.
        (An exfil URL with a credential-bearing query is the canonical
        redactable payload; the 16-char store cap is a second, independent
        guard on the API path.)"""
        from kiro_crew.dashboard.handlers.artifacts import _serialize_folder

        payload = "https://evil.example.com/x?access_token=" + "A" * 64
        out = _serialize_folder({"id": "f1", "name": "ok", "icon": payload})
        assert payload not in json.dumps(out)
        assert "REDACTED" in out["icon"]

    @pytest.mark.asyncio
    async def test_benign_icon_roundtrips(self, stores, patch_restricted) -> None:
        _store, fstore = stores
        f = fstore.create("Reports")
        resp = await api_artifact_folder_update(
            _request(body={"icon": "🚀"}, match={"id": f["id"]})
        )
        assert resp.status == 200
        assert _body(resp)["icon"] == "🚀"


class TestMixedInternalPathRegistration:
    def test_artifact_folders_is_a_mixed_internal_path(self) -> None:
        """Regression (fork adaptation): the 5 artifact_folder_*
        MCP tools authenticate via X-Internal-Secret. token_auth prefix
        matching is ``path == p or path.startswith(p + "/")``, so
        "/api/artifact-folders" is NOT covered by the "/api/artifacts" entry
        (hyphen, not slash). If server.py drops the dedicated entry, every
        folder MCP call falls through to cookie auth and fails with
        "Token required"."""
        from kiro_crew.dashboard import server as server_mod

        # The mixed-internal set is the module-level constant shared by
        # start_dashboard and start_api_server (a single source of truth so the
        # two entrypoints cannot drift). Assert against the runtime value rather
        # than scraping source text, so the guard survives refactors.
        assert "/api/artifact-folders" in server_mod._MIXED_INTERNAL_API_PATHS
        # Confidence check: the prefix-match rule this guards against —
        # "/api/artifact-folders" is NOT covered by the "/api/artifacts" entry.
        assert not "/api/artifact-folders".startswith("/api/artifacts" + "/")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [None, 123, True, ["a"], {"a": 1}], ids=repr)
async def test_folder_create_refuses_a_non_string_name(stores, patch_restricted, name) -> None:
    resp = await api_artifact_folder_create(_request(body={"name": name}))
    assert resp.status == 400
    assert _body(resp)["code"] == "invalid_field_type"
