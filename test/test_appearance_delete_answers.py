"""What ``DELETE /api/appearances/{id}`` answers when it cannot do what was asked.

The wearer guard reads the crew roster from ``KiroCrewConfig.load()``. A load
that cannot read or parse ``config.json`` or ``config.local.json`` does not
raise: it carries on without that file, so a crew only that file names is
missing, "nobody wears it" was the answer for its pack, and a pack that crew
still wears was deleted with 200. Custom art is unrecoverable once deleted.
While either file cannot be read the delete now refuses with 503
``config_unreadable``, the answer ``chat_folder_cleanup`` gives when channel
settings cannot be read, and keeps the pack. ``?force=1`` never reads the
roster, so it deletes as before.

Everything a readable config decides -- a worn pack's 409 with its crews, an
unworn pack's 200, a junk ``agents`` row -- answers as before.

A removal that raised (on Windows, a file held open past ``remove_with_retry``'s wait)
comes back from ``delete_pack`` as ``False``, as a missing pack does, so the route
answered 404 "no such appearance pack" beside a pack still listed. It now answers 500
``delete_failed``, the steering files route's failed delete, saying how to finish it. A
missing pack, an id the store refuses, a linked folder and the built-in keep 404.
"""

from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.appearance_packs import store as ap
from kiro_crew.config.loader import (
    KiroCrewAgentConfig,
    KiroCrewConfig,
    config_local_path,
    config_path,
)
from kiro_crew.dashboard import appearances as shared
from kiro_crew.platform_compat import symlink_or_junction


@pytest.fixture(autouse=True)
def _fresh_store():
    """No test may inherit another's process-global store."""
    shared._reset_for_tests()
    yield
    shared._reset_for_tests()


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch):
    """Past the owner boundary; the owner gate is covered in test_appearance_library.py."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )


def _seed_pack(ident: str = "aurora") -> Path:
    pack = shared.library_dir() / ap.PACKS_DIRNAME / ident
    pack.mkdir(parents=True, exist_ok=True)
    manifest = {
        "meta": {"id": ident, "name": ident.title(), "format": "svg"},
        "states": {"idle": "idle.svg"},
    }
    (pack / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    (pack / "idle.svg").write_text("<svg/>", "utf-8")
    return pack


def _app() -> web.Application:
    from kiro_crew.dashboard.routes import agents as agents_routes

    app = web.Application()
    app["state"] = types.SimpleNamespace(conversation_log=None)
    agents_routes.register(app)
    return app


async def _delete(path: str) -> tuple[int, dict]:
    async with TestClient(TestServer(_app())) as client:
        resp = await client.delete(path)
        return resp.status, await resp.json()


def _crew_wears(pack_id: str, name: str = "nova") -> str:
    """Save a roster where *name* wears *pack_id*; return config.json's text."""
    cfg = KiroCrewConfig.load()
    cfg.agents[name] = KiroCrewAgentConfig(
        kiro_agent="kirocrew", avatar={"kind": "pack", "id": pack_id}
    )
    cfg.save()
    return config_path().read_text("utf-8")


#: An overlay that names the wearer and was cut off mid-write.
_TORN_OVERLAY = '{"agents": {"nova": {"avatar": {"kind": "pack", "id": "aurora"}}}'


def _tear(which: str, good: str) -> None:
    """Leave the named file(s) present but unparseable, as a write cut short does."""
    if which in ("base", "both"):
        config_path().write_text(good[: len(good) // 2], "utf-8")
    if which in ("overlay", "both"):
        config_local_path().write_text(_TORN_OVERLAY, "utf-8")


_UNREADABLE = {
    "error": "the crew list could not be read, so the pack was not deleted",
    "code": "config_unreadable",
}


class TestTheCrewListCouldNotBeRead:
    @pytest.mark.asyncio
    async def test_a_worn_pack_is_kept_while_config_json_will_not_parse(self):
        _seed_pack("aurora")
        good = _crew_wears("aurora")
        _tear("base", good)

        assert await _delete("/api/appearances/aurora") == (503, _UNREADABLE)
        assert shared.get_appearance_store().pack_exists("aurora")

        # The person repairs the file: the crew is back, still wearing the pack,
        # and the ordinary guard answers at once, with no restart.
        config_path().write_text(good, "utf-8")
        assert KiroCrewConfig.load().agents["nova"].avatar == {"kind": "pack", "id": "aurora"}
        status, body = await _delete("/api/appearances/aurora")
        assert (status, body["code"], body["crews"]) == (409, "pack_in_use", ["nova"])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", [b"[]", b'{"agents": "\xff"}'], ids=["array", "not-utf-8"])
    async def test_a_config_json_that_is_no_object_or_no_text_keeps_the_pack(self, text):
        _seed_pack("aurora")
        _crew_wears("aurora")
        config_path().write_bytes(text)

        assert await _delete("/api/appearances/aurora") == (503, _UNREADABLE)
        assert shared.get_appearance_store().pack_exists("aurora")

    @pytest.mark.asyncio
    async def test_a_pack_worn_only_through_a_torn_overlay_is_kept(self):
        _seed_pack("aurora")
        _crew_wears("nebula")
        _tear("overlay", "")

        assert await _delete("/api/appearances/aurora") == (503, _UNREADABLE)
        assert shared.get_appearance_store().pack_exists("aurora")

    @pytest.mark.asyncio
    async def test_both_files_torn_keeps_the_pack(self):
        _seed_pack("aurora")
        _tear("both", _crew_wears("aurora"))

        assert await _delete("/api/appearances/aurora") == (503, _UNREADABLE)
        assert shared.get_appearance_store().pack_exists("aurora")

    @pytest.mark.asyncio
    async def test_a_pack_no_readable_crew_wears_is_kept_too(self):
        """The torn file may hold the wearer, so "nobody wears it" is unknown."""
        _seed_pack("aurora")
        _tear("base", _crew_wears("nebula"))

        assert await _delete("/api/appearances/aurora") == (503, _UNREADABLE)
        assert shared.get_appearance_store().pack_exists("aurora")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("which", ["none", "base", "overlay", "both"])
    async def test_force_deletes_a_worn_pack_in_every_state(self, which):
        _seed_pack("aurora")
        _tear(which, _crew_wears("aurora"))

        status, body = await _delete("/api/appearances/aurora?force=1")
        assert (status, body) == (200, {"ok": True, "id": "aurora"})
        assert not shared.get_appearance_store().pack_exists("aurora")

    @pytest.mark.asyncio
    async def test_with_no_config_file_an_unworn_pack_deletes(self):
        _seed_pack("aurora")
        assert not config_path().exists() and not config_local_path().exists()

        assert await _delete("/api/appearances/aurora") == (200, {"ok": True, "id": "aurora"})
        assert not shared.get_appearance_store().pack_exists("aurora")

    @pytest.mark.asyncio
    async def test_a_pack_worn_through_a_readable_overlay_names_its_crew(self):
        _seed_pack("aurora")
        _crew_wears("nebula")
        config_local_path().write_text(_TORN_OVERLAY + "}", "utf-8")

        status, body = await _delete("/api/appearances/aurora")
        assert (status, body["code"], body["crews"]) == (409, "pack_in_use", ["nova"])
        assert shared.get_appearance_store().pack_exists("aurora")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("worn", [False, True])
    async def test_a_junk_agents_row_answers_as_the_readable_rows_decide(self, worn):
        """A row the loader drops was never a crew, so it is not a reason to refuse."""
        _seed_pack("aurora")
        doc = json.loads(_crew_wears("aurora" if worn else "nebula"))
        doc["agents"]["junk"] = "x"
        config_path().write_text(json.dumps(doc), "utf-8")

        status, body = await _delete("/api/appearances/aurora")
        if worn:
            assert (status, body["code"], body["crews"]) == (409, "pack_in_use", ["nova"])
        else:
            assert (status, body) == (200, {"ok": True, "id": "aurora"})
        assert shared.get_appearance_store().pack_exists("aurora") is worn


_NOT_DELETED = {
    "error": "that pack was not fully deleted; close any program using its files "
    "and check that they can be removed, then delete it again",
    "code": "delete_failed",
}


def _held(path, *, retry_hint, attempts=None):
    """What ``remove_with_retry`` raises once a Windows hold outlasts its wait."""
    raise PermissionError(13, f"{path} is held open by another process. {retry_hint}")


class TestARemovalThatRaised:
    @pytest.mark.asyncio
    async def test_a_held_file_is_answered_as_not_deleted_and_the_pack_stays_listed(
        self, _floor_monkeypatch
    ):
        _seed_pack("aurora")
        _floor_monkeypatch.setattr(ap, "remove_with_retry", _held)

        async with TestClient(TestServer(_app())) as client:
            resp = await client.delete("/api/appearances/aurora")
            assert (resp.status, await resp.json()) == (500, _NOT_DELETED)
            listed = (await (await client.get("/api/appearances")).json())["packs"]
        assert "aurora" in [p["id"] for p in listed]

    @pytest.mark.asyncio
    async def test_a_windows_walk_that_leaves_only_the_manifest_is_not_deleted(
        self, _floor_monkeypatch
    ):
        pack = _seed_pack("aurora")
        real = ap.remove_with_retry

        def held_folder(path, *, retry_hint, attempts=None):
            if Path(path) == pack.resolve():
                _held(path, retry_hint=retry_hint)
            real(path, retry_hint=retry_hint)

        # Where rmtree walks by path, the store removes the manifest last.
        _floor_monkeypatch.setattr(ap.shutil.rmtree, "avoids_symlink_attacks", False)
        _floor_monkeypatch.setattr(ap, "remove_with_retry", held_folder)

        assert await _delete("/api/appearances/aurora") == (500, _NOT_DELETED)
        assert [p.name for p in pack.iterdir()] == ["manifest.json"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("probe", ["is_link_or_junction", "stat_unless_absent"])
    async def test_a_probe_that_raises_is_still_answered_as_not_deleted(
        self, _floor_monkeypatch, probe
    ):
        _seed_pack("aurora")
        calls: list[str] = []

        def unreadable(path):
            calls.append(Path(path).name)
            raise PermissionError(13, "permission denied")

        _floor_monkeypatch.setattr(ap, "remove_with_retry", _held)
        _floor_monkeypatch.setattr(shared, probe, unreadable)

        assert await _delete("/api/appearances/aurora") == (500, _NOT_DELETED)
        assert calls == ["aurora"]

    @pytest.mark.asyncio
    async def test_the_folder_is_answered_by_its_stat_not_by_pack_exists(self, _floor_monkeypatch):
        """From Python 3.14 the ``Path.is_dir()`` it asks reads a refused probe as absent."""
        _seed_pack("aurora")
        _floor_monkeypatch.setattr(ap, "remove_with_retry", _held)
        _floor_monkeypatch.setattr(ap.AppearanceStore, "pack_exists", lambda self, ident: False)

        assert await _delete("/api/appearances/aurora") == (500, _NOT_DELETED)

    @pytest.mark.asyncio
    async def test_an_id_the_store_refuses_is_a_404_with_no_probe(self, _floor_monkeypatch):
        """Probing ``com1`` can reach the Windows device of that name."""
        probed: list[object] = []
        _floor_monkeypatch.setattr(shared, "is_link_or_junction", probed.append)
        _floor_monkeypatch.setattr(shared, "stat_unless_absent", probed.append)

        status, body = await _delete("/api/appearances/com1")
        assert (status, body["code"], probed) == (404, "pack_not_found", [])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ident", ["gone", "alias", "kiro-ghost%20"])
    async def test_no_pack_to_delete_is_still_a_404(self, ident):
        """No folder, a link the store refuses to follow, the built-in in another spelling."""
        target = _seed_pack("aurora")
        symlink_or_junction(target, target.parent / "alias")

        status, body = await _delete(f"/api/appearances/{ident}")
        assert (status, body["code"]) == (404, "pack_not_found")
        assert [p.name for p in sorted(target.iterdir())] == ["idle.svg", "manifest.json"]
