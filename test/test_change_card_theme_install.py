"""The manifest-only ``theme.install`` card and its Settings-owned press."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from guide_route_helpers import in_dashboard_turn
from redaction_structured_cases import github_fine_grained
from theme_install_helpers import _VALID_VARS, _make_theme, _write

import kiro_crew.dashboard.handlers.themes as theme_handlers
import kiro_crew.dashboard.theme_validate as theme_validate
from conftest import requires_symlinks
from kiro_crew import change_card_catalog as catalog
from kiro_crew.dashboard import change_cards_readers as readers
from kiro_crew.dashboard import theme_sources
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.state import _ChatSlot

KIND = "theme.install"
SLOT = "chat-1"
SK = f"dashboard:{SLOT}"
AGENT = {"X-Test-Auth": "internal", "X-Session-Key": SK}
OWNER = {"X-Test-Auth": "owner"}
#: An absolute folder on every platform (a Windows path needs its drive).
_PACKS = Path(Path.cwd().anchor, "packs")


def _any_read(_path: str) -> bool:
    """A read check that permits every path, for tests of the manifest reader itself."""
    return True


def _source(path: Path) -> dict[str, Any]:
    return {"type": "local", "path": str(path)}


def _context(**extra: Any) -> dict[str, Any]:
    context = {
        "name": "LCARS",
        "slug": "lcars",
        "destination_slug": "lcars",
        "emoji": "🖖",
        "level": 0,
        "variables": {"dark": None, "light": None},
        "action": "install",
    }
    context.update(extra)
    return context


@pytest.mark.parametrize(
    "params,code",
    [
        ({}, "invalid_param"),
        ({"source": "local"}, "invalid_param"),
        ({"source": {"type": "ftp", "path": "/tmp/x"}}, "invalid_param"),
        ({"source": {"type": "local"}}, "invalid_param"),
        ({"source": {"type": "local", "path": ""}}, "invalid_param"),
        ({"source": {"type": "local", "path": "/tmp/x", "extra": 1}}, "unknown_param"),
        ({"source": {"type": "local", "path": "/tmp/x\udcff"}}, "invalid_param"),
        ({"source": {"type": "local", "path": "./daybreak"}}, "invalid_param"),
        ({"source": {"type": "local", "path": "daybreak"}}, "invalid_param"),
    ],
)
def test_bad_params_are_refused(params, code):
    with pytest.raises(catalog.CardCatalogError) as exc:
        catalog.validate_params(KIND, params)
    assert exc.value.code == code


def test_a_home_relative_path_is_kept_exactly_as_given():
    # ``~`` names the owner's home, not the gateway's working folder.
    params = {"source": {"type": "local", "path": "~/daybreak"}}
    assert catalog.validate_params(KIND, params) == params


def test_a_card_path_is_judged_by_its_text_with_no_account_lookup(monkeypatch):
    # Validation runs on the event loop, where a ``~name`` lookup could block.
    def no_lookup(_path: str) -> str:
        raise AssertionError("validation looked up a home folder")

    monkeypatch.setattr(os.path, "expanduser", no_lookup)
    home = {"source": {"type": "local", "path": "~/daybreak"}}
    assert catalog.validate_params(KIND, home) == home
    with pytest.raises(catalog.CardCatalogError) as exc:
        catalog.validate_params(KIND, {"source": {"type": "local", "path": "~designer/daybreak"}})
    assert exc.value.code == "invalid_param"


@pytest.mark.parametrize(
    "path,ok",
    [(r"\packs\daybreak", False), (r"C:\packs\daybreak", True), (r"~\daybreak", True)],
)
def test_a_windows_card_path_needs_a_drive(monkeypatch, path, ok):
    # A Windows path rooted with no drive resolves on the gateway's own drive.
    import ntpath
    from pathlib import PureWindowsPath
    from types import SimpleNamespace

    from kiro_crew import change_card_theme_install as theme_kind

    monkeypatch.setattr(theme_kind, "Path", PureWindowsPath, raising=False)
    monkeypatch.setattr(theme_kind, "os", SimpleNamespace(path=ntpath), raising=False)
    params = {"source": {"type": "local", "path": path}}
    if ok:
        assert catalog.validate_params(KIND, params) == params
        return
    with pytest.raises(catalog.CardCatalogError) as exc:
        catalog.validate_params(KIND, params)
    assert exc.value.code == "invalid_param"


def test_preview_shape_labels_install_and_declared_level_two_as_code_exec():
    params = catalog.validate_params(KIND, {"source": _source(_PACKS / "lcars")})
    preview = catalog.build_preview(KIND, params, {}, _context(level=2))

    assert preview["title"] == "Install theme “LCARS”"
    assert preview["risk"] == "code_exec"
    rows = {row["label"]: row["after"] for row in preview["changes"]}
    assert rows == {
        "Theme": "LCARS (lcars)",
        "Action": "Install new theme",
        "Source": f"local folder: {_PACKS / 'lcars'}",
        "Level": "L2",
    }
    assert preview["apply"] == [
        {
            "method": "POST",
            "path": "/api/themes/install",
            "body": {"source": _source(_PACKS / "lcars")},
        }
    ]


def test_preview_shape_labels_an_existing_destination_as_update():
    params = catalog.validate_params(KIND, {"source": _source(_PACKS / "lcars")})
    preview = catalog.build_preview(KIND, params, {}, _context(action="update"))

    assert preview["title"] == "Update theme “LCARS”"
    rows = {row["label"]: row["after"] for row in preview["changes"]}
    assert rows["Action"] == "Update installed theme"
    assert "May run script" not in rows
    # The dashboard words the title, the action row and the button from these.
    by_field = {row["field"]: row for row in preview["changes"]}
    assert (by_field["theme"]["name"], by_field["action"]["action"]) == ("LCARS", "update")
    assert by_field["source"]["path"] == params["source"]["path"]
    assert preview["risk"] == "normal"
    assert (
        catalog.result_summary(
            KIND, params, "applied", preview["title"], context=_context(action="update")
        )
        == "Done: updated theme “LCARS” (lcars, L0)"
    )


def _isolate_themes(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "themes"
    root.mkdir(exist_ok=True)
    monkeypatch.setattr(theme_handlers, "_themes_dir", lambda: root)
    monkeypatch.setattr(theme_handlers, "_installed_theme_dir", lambda slug: root / slug)
    # The source records (themes/.sources) live outside the handler family.
    monkeypatch.setattr(theme_sources, "_themes_dir", lambda: root)
    return root


def _edit_manifest(pack: Path, **fields: Any) -> None:
    manifest = json.loads((pack / "theme.json").read_text(encoding="utf-8"))
    manifest.update(fields)
    _write(pack / "theme.json", manifest)


def test_preview_reads_only_the_manifest_and_reports_install_or_update(tmp_path, monkeypatch):
    themes = _isolate_themes(tmp_path, monkeypatch)
    pack = _make_theme(tmp_path / "source", name="Card Pack")
    (pack / "variables.json").unlink()

    preview = theme_handlers.preview_theme_install(_source(pack), _any_read)
    assert preview == {
        "name": "Card Pack",
        "slug": "lcars",
        "destination_slug": "lcars",
        "emoji": "🖖",
        "level": 0,
        "variables": {"dark": None, "light": None},
        "action": "install",
        "installed": None,
    }

    (themes / "lcars").mkdir()
    update = theme_handlers.preview_theme_install(_source(pack), _any_read)
    assert update["action"] == "update"
    assert isinstance(update["installed"], str) and update["installed"]


@requires_symlinks
def test_preview_refuses_a_linked_manifest(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)
    pack = _make_theme(tmp_path / "source")
    outside = tmp_path / "outside.json"
    outside.write_text((pack / "theme.json").read_text(encoding="utf-8"), encoding="utf-8")
    (pack / "theme.json").unlink()
    (pack / "theme.json").symlink_to(outside)

    assert "error" in theme_handlers.preview_theme_install(_source(pack), _any_read)


@requires_symlinks
def test_preview_refuses_a_manifest_linked_inside_the_pack(tmp_path, monkeypatch):
    # The press copies with an lstat walk that refuses any linked entry, so a
    # card for this pack could never apply even though the target is in the pack.
    _isolate_themes(tmp_path, monkeypatch)
    pack = _make_theme(tmp_path / "source")
    (pack / "real.json").write_bytes((pack / "theme.json").read_bytes())
    (pack / "theme.json").unlink()
    (pack / "theme.json").symlink_to(pack / "real.json")

    assert "error" in theme_handlers.preview_theme_install(_source(pack), _any_read)


@pytest.mark.parametrize("where", ["destination", "under_destination", "holds_themes_dir"])
def test_preview_refuses_a_source_the_install_refuses(tmp_path, monkeypatch, where):
    themes = _isolate_themes(tmp_path, monkeypatch)
    pack = _make_theme(tmp_path / "source")
    if where == "destination":
        shutil.copytree(pack, themes / "lcars")
        source = themes / "lcars"
    elif where == "under_destination":
        shutil.copytree(pack, themes / "lcars" / "inner")
        source = themes / "lcars" / "inner"
    else:
        inner = pack / "themes"
        inner.mkdir()
        monkeypatch.setattr(theme_handlers, "_themes_dir", lambda: inner)
        monkeypatch.setattr(theme_handlers, "_installed_theme_dir", lambda slug: inner / slug)
        source = pack

    assert "error" in theme_handlers.preview_theme_install(_source(source), _any_read)


@pytest.mark.parametrize("field", ["name", "emoji"])
def test_preview_refuses_manifest_text_that_is_not_utf8(tmp_path, monkeypatch, field):
    _isolate_themes(tmp_path, monkeypatch)
    pack = _make_theme(tmp_path / "source")
    _edit_manifest(pack, **{field: "Pack \ud800"})

    assert "error" in theme_handlers.preview_theme_install(_source(pack), _any_read)


def _failed_press(store: CardStore, body: dict[str, Any]) -> dict[str, Any]:
    """A theme card whose install step failed with the route's *body*."""
    params = catalog.validate_params(KIND, {"source": _source(_PACKS / "lcars")})
    rec = store.propose(
        slot_key=SLOT,
        session_key=SK,
        kind=KIND,
        params=params,
        reason="install the pack",
        preview=catalog.build_preview(KIND, params, {}, _context()),
        before={},
        context=_context(),
    )
    store.begin_step(rec, revision=rec["revision"], op="apply", index=0)
    store.record_failure(rec, op="apply", index=0, status=400, body=body)
    return rec


def test_a_press_failure_whose_text_is_not_utf8_is_still_recorded(tmp_path):
    # A validator message can carry a file's own text, such as a variables key.
    store = CardStore(tmp_path / "change_cards.json")
    body = {"error": "'dark' key 'x\ud800' is not allowed", "code": "invalid\ud800"}
    rec = _failed_press(store, body)

    asyncio.run(store.flush(strict=True))
    assert rec["status"] == "failed"


def test_a_press_failure_naming_a_secret_looking_key_is_not_stored(tmp_path):
    secret = github_fine_grained()
    path = tmp_path / "change_cards.json"
    store = CardStore(path)
    body = {"error": f"'dark' key '{secret}' is not allowed", "code": "invalid_theme"}
    rec = _failed_press(store, body)
    asyncio.run(store.flush(strict=True))

    assert rec["status"] == "failed"
    assert rec["error"]["message"] == (
        "Settings did not install this theme (field 'dark'). "
        "Install it from Settings → Display → Install Theme to see what to fix."
    )
    assert secret not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "body,stored",
    [
        (
            {"error": "'dark' key 'warp-core-7' is not a recognized theme variable"},
            "Settings did not install this theme (field 'dark'). "
            "Install it from Settings → Display → Install Theme to see what to fix.",
        ),
        (
            {"error": "theme.json 'overlays' must be a list", "code": "invalid_theme"},
            "Settings did not install this theme (field 'overlays'). "
            "Install it from Settings → Display → Install Theme to see what to fix.",
        ),
        (
            {"error": "unexpected file in theme: 'warp-core-7.bin'"},
            "Settings did not install this theme. "
            "Install it from Settings → Display → Install Theme to see what to fix.",
        ),
    ],
)
def test_a_theme_press_failure_stores_only_its_code_and_field(tmp_path, body, stored):
    # The route's text can quote the pack (a variables key, a file name), and the
    # card and the agent's status show what is stored: the code and the field only.
    path = tmp_path / "change_cards.json"
    store = CardStore(path)
    rec = _failed_press(store, body)
    asyncio.run(store.flush(strict=True))

    assert rec["error"]["message"] == stored
    assert "warp-core-7" not in path.read_text(encoding="utf-8")


def test_refused_proposal_returns_fixed_text_not_manifest_content(monkeypatch):
    planted = "manifest says secret-value"
    monkeypatch.setattr(theme_handlers, "_theme_install_admission", lambda **_k: None)
    monkeypatch.setattr(
        theme_handlers, "preview_theme_install", lambda _source, _read_allowed: {"error": planted}
    )

    with pytest.raises(catalog.CardCatalogError) as exc:
        readers._theme_install_context({"source": _source(_PACKS / "bad")})

    assert exc.value.code == "invalid_theme"
    assert exc.value.message == (
        "that folder is not a valid theme pack; open it in Settings to see why"
    )
    assert planted not in exc.value.message


def test_shared_json_reader_converts_recursion_to_validation_error(tmp_path, monkeypatch):
    manifest = tmp_path / "theme.json"
    manifest.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        theme_validate,
        "loads_user_json",
        lambda _raw: (_ for _ in ()).throw(RecursionError("deep")),
    )

    assert theme_validate._read_json_file(manifest, 1024) == (
        None,
        "theme.json is nested too deeply",
    )


def test_installed_identity_treats_recursive_json_as_no_identity(tmp_path, monkeypatch):
    themes = _isolate_themes(tmp_path, monkeypatch)
    installed = themes / "lcars"
    installed.mkdir()
    (installed / "theme.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        theme_handlers,
        "loads_user_json",
        lambda _raw: (_ for _ in ()).throw(RecursionError("deep")),
    )

    assert theme_handlers._installed_theme_identity("lcars") is None


class _State:
    owner_id = ""

    def __init__(self) -> None:
        self._slots = {SLOT: in_dashboard_turn(_ChatSlot(SLOT))}
        self._change_card_store = CardStore(None)
        self.conversation_log = None
        self.push_slots_update = MagicMock()

    def get_slot(self, name: str):
        return self._slots.get(name)

    async def deliver_ws_owners(self, kind: str, payload: dict[str, Any]) -> int:
        return 1

    def broadcast_ws(self, kind: str, payload: dict[str, Any]) -> None:
        return None


@web.middleware
async def _fake_auth(request: web.Request, handler):
    if request.headers.get("X-Test-Auth") == "internal":
        request["user"] = "kiro-cli"
        request["internal_auth"] = True
        request["peer_verified"] = True
    else:
        request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


class _Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


def _run(state: _State, fn, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(routes, "sel", lambda: _Audit())
    monkeypatch.setattr(theme_handlers, "_theme_install_admission", lambda **_k: None)
    _isolate_themes(tmp_path, monkeypatch)

    async def main():
        app = web.Application(middlewares=[_fake_auth, routes.change_card_middleware])
        app["state"] = state
        routes.register_change_card_routes(app)
        app.router.add_post("/api/themes/install", theme_handlers.api_themes_install)
        async with TestClient(TestServer(app)) as client:
            await fn(client)
            if routes._BACKGROUND:
                await asyncio.gather(*list(routes._BACKGROUND))

    asyncio.run(main())


async def _propose(client: TestClient, pack: Path):
    return await client.post(
        "/api/cards/agent/propose",
        json={"kind": KIND, "params": {"source": _source(pack)}},
        headers=AGENT,
    )


def _step(card: dict[str, Any]) -> dict[str, str]:
    return {
        "X-Test-Auth": "owner",
        "X-Card-Id": card["id"],
        "X-Card-Revision": str(card["revision"]),
        "X-Card-Op": "apply",
        "X-Card-Step": "0",
    }


def test_owner_press_runs_the_settings_install_route(tmp_path, monkeypatch):
    pack = _make_theme(tmp_path / "source", name="Card Pack")
    state = _State()

    async def go(client: TestClient):
        response = await _propose(client, pack)
        assert response.status == 200, await response.text()
        card = await response.json()
        assert card["plan"]["apply"] == [
            {
                "method": "POST",
                "path": "/api/themes/install",
                "body": {"source": _source(pack)},
            }
        ]

        direct = await client.post(
            "/api/themes/install", json={"source": _source(pack)}, headers=AGENT
        )
        assert direct.status == 403

        pressed = await client.post(
            "/api/themes/install",
            json={"source": _source(pack)},
            headers=_step(card),
        )
        assert pressed.status == 200, await pressed.text()
        assert (tmp_path / "themes" / "lcars" / "theme.json").is_file()
        assert state._change_card_store.get(card["id"])["status"] == "applied"

    _run(state, go, monkeypatch, tmp_path)


def test_a_re_preview_asks_the_agents_that_proposed_the_card(tmp_path, monkeypatch):
    # The chat switches agent between the proposal and the owner's re-preview.
    pack = _make_theme(tmp_path / "source", name="Card Pack")
    state = _State()
    state._slots[SLOT].agent = "agent-a"
    asked: list[dict[str, Any]] = []

    async def go(client: TestClient):
        monkeypatch.setattr(theme_handlers, "_theme_install_admission", lambda **k: asked.append(k))
        proposed = await _propose(client, pack)
        assert proposed.status == 200, await proposed.text()
        card = await proposed.json()
        state._slots[SLOT].agent = "agent-b"
        revised = await client.post(
            f"/api/cards/{card['id']}/preview",
            json={"revision": card["revision"], "params": {"source": _source(pack)}},
            headers=OWNER,
        )
        assert revised.status == 200, await revised.text()
        assert [(k["session_key"], k["agents"]) for k in asked] == [
            (SK, ("agent-a",)),
            (SK, ("agent-a", "agent-b")),
        ]
        stored = state._change_card_store.get(card["id"])
        assert stored["context"]["proposer_agents"] == ["agent-a"]

    _run(state, go, monkeypatch, tmp_path)


@pytest.mark.parametrize(
    "field,value",
    [("slug", "changed"), ("level", 2), ("name", "Renamed"), ("emoji", "🛸")],
)
def test_press_refuses_a_changed_manifest_fact(tmp_path, monkeypatch, field, value):
    # The press has no separate read of the source folder: this 409 comes from
    # the install comparing its STAGED, validated copy with the card.
    pack = _make_theme(tmp_path / "source", name="Card Pack")
    state = _State()

    async def go(client: TestClient):
        card = await (await _propose(client, pack)).json()
        _edit_manifest(pack, **{field: value})
        pressed = await client.post(
            "/api/themes/install",
            json={"source": _source(pack)},
            headers=_step(card),
        )
        assert pressed.status == 409, await pressed.text()
        assert await pressed.json() == {
            "error": "theme changed since preview",
            "code": "changed_since_preview",
        }
        assert not (tmp_path / "themes" / "lcars").exists()

    _run(state, go, monkeypatch, tmp_path)


def test_press_refuses_when_a_pack_appeared_after_an_install_preview(tmp_path, monkeypatch):
    pack = _make_theme(tmp_path / "source", name="Card Pack")
    other = _make_theme(tmp_path / "other", name="Card Pack")
    state = _State()

    async def go(client: TestClient):
        card = await (await _propose(client, pack)).json()
        assert card["title"] == "Install theme “Card Pack”"
        installed = await client.post(
            "/api/themes/install", json={"source": _source(other)}, headers=OWNER
        )
        assert installed.status == 200, await installed.text()
        before = (tmp_path / "themes" / "lcars" / "theme.json").read_bytes()

        pressed = await client.post(
            "/api/themes/install",
            json={"source": _source(pack)},
            headers=_step(card),
        )
        assert pressed.status == 409, await pressed.text()
        assert (await pressed.json())["code"] == "changed_since_preview"
        assert (tmp_path / "themes" / "lcars" / "theme.json").read_bytes() == before

    _run(state, go, monkeypatch, tmp_path)


def test_press_refuses_an_update_after_a_settings_reinstall(tmp_path, monkeypatch):
    original = _make_theme(tmp_path / "original", name="Original")
    replacement = _make_theme(tmp_path / "replacement", name="Replacement")
    newer = _make_theme(tmp_path / "newer", name="Newer")
    state = _State()

    async def go(client: TestClient):
        installed = await client.post(
            "/api/themes/install", json={"source": _source(original)}, headers=OWNER
        )
        assert installed.status == 200, await installed.text()
        card = await (await _propose(client, replacement)).json()
        assert card["title"] == "Update theme “Replacement”"
        reinstalled = await client.post(
            "/api/themes/install", json={"source": _source(newer)}, headers=OWNER
        )
        assert reinstalled.status == 200, await reinstalled.text()
        before = (tmp_path / "themes" / "lcars" / "theme.json").read_bytes()

        pressed = await client.post(
            "/api/themes/install", json={"source": _source(replacement)}, headers=_step(card)
        )
        assert pressed.status == 409, await pressed.text()
        assert (await pressed.json())["code"] == "changed_since_preview"
        assert (tmp_path / "themes" / "lcars" / "theme.json").read_bytes() == before

    _run(state, go, monkeypatch, tmp_path)


def test_press_refuses_an_install_onto_a_pack_the_promotion_restores(tmp_path, monkeypatch):
    # A Settings update stopped between its two renames: the slot is empty and
    # the pack waits in its journaled backup, so the card previews an Install.
    # The press restores that pack before it swaps, and must refuse then.
    original = _make_theme(tmp_path / "original", name="Original")
    pack = _make_theme(tmp_path / "source", name="Card Pack")
    state = _State()

    async def go(client: TestClient):
        installed = await client.post(
            "/api/themes/install", json={"source": _source(original)}, headers=OWNER
        )
        assert installed.status == 200, await installed.text()
        themes = tmp_path / "themes"
        before = (themes / "lcars" / "theme.json").read_bytes()
        backup = theme_sources.backup_name("lcars", "0123456789ab")
        assert theme_sources.write_swap_journal(
            "lcars", backup, theme_handlers._dir_identity(themes / "lcars")[1]
        )
        (themes / "lcars").rename(themes / backup)  # rename-ok: a swap stopped between renames

        card = await (await _propose(client, pack)).json()
        assert card["title"] == "Install theme “Card Pack”"
        pressed = await client.post(
            "/api/themes/install", json={"source": _source(pack)}, headers=_step(card)
        )
        assert pressed.status == 409, await pressed.text()
        assert (await pressed.json())["code"] == "changed_since_preview"
        assert (themes / "lcars" / "theme.json").read_bytes() == before
        assert not (themes / backup).exists()
        assert not [p for p in themes.iterdir() if p.name.startswith(".install-staging-")]

    _run(state, go, monkeypatch, tmp_path)


@pytest.mark.parametrize("slug", theme_validate._OFFICIAL_THEME_SLUGS)
def test_preview_refuses_the_slug_of_a_theme_that_ships_with_kiro_crew(tmp_path, monkeypatch, slug):
    pack = _make_theme(tmp_path / "source", name="Card Pack")
    _edit_manifest(pack, slug=slug)
    state = _State()

    async def go(client: TestClient):
        proposed = await _propose(client, pack)
        assert proposed.status == 400, await proposed.text()
        assert (await proposed.json())["code"] == "theme_name_taken"
        assert state._change_card_store.pending(SLOT) == []

    _run(state, go, monkeypatch, tmp_path)


def test_preview_reads_the_manifest_through_the_settings_copy_gate(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)
    pack = _make_theme(tmp_path / "source")
    real = theme_handlers.safe_read_file_bytes_nolink
    gates: list[Any] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        gates.append(kwargs.get("canonical_gate"))
        return real(*args, **kwargs)

    monkeypatch.setattr(theme_handlers, "safe_read_file_bytes_nolink", spy)
    preview = theme_handlers.preview_theme_install(_source(pack), _any_read)
    assert preview["action"] == "install"
    assert gates[0] is True


def test_preview_refuses_a_slug_owned_by_an_editor_theme(tmp_path, monkeypatch):
    pack = _make_theme(tmp_path / "source", name="Card Pack")
    state = _State()

    async def go(client: TestClient):
        _write(tmp_path / "themes" / "lcars.json", {"name": "Editor LCARS"})
        proposed = await _propose(client, pack)
        assert proposed.status == 400, await proposed.text()
        assert (await proposed.json())["code"] == "theme_name_taken"
        assert state._change_card_store.pending(SLOT) == []

    _run(state, go, monkeypatch, tmp_path)


def test_press_binds_manifest_facts_and_installs_current_variables(tmp_path, monkeypatch):
    pack = _make_theme(tmp_path / "source", name="Card Pack")
    state = _State()

    async def go(client: TestClient):
        card = await (await _propose(client, pack)).json()
        changed = {
            "dark": {**_VALID_VARS["dark"], "--accent": "#ff0000"},
            "light": _VALID_VARS["light"],
        }
        _write(pack / "variables.json", changed)

        pressed = await client.post(
            "/api/themes/install",
            json={"source": _source(pack)},
            headers=_step(card),
        )
        assert pressed.status == 200, await pressed.text()
        installed = json.loads(
            (tmp_path / "themes" / "lcars" / "variables.json").read_text(encoding="utf-8")
        )
        assert installed["dark"]["--accent"] == "#ff0000"

    _run(state, go, monkeypatch, tmp_path)


_LEGACY_NAME = "\u4e3b\u9898"  # all non-ASCII: such a pack sits at the constant `custom`


def _legacy_pack(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _write(
        root / "theme.json", {"name": _LEGACY_NAME, "emoji": "x", "level": 0, "formatVersion": 1}
    )
    _write(root / "variables.json", _VALID_VARS)
    return root


def test_legacy_custom_pack_is_previewed_and_pressed_as_its_update(tmp_path, monkeypatch):
    pack = _legacy_pack(tmp_path / "source" / "pack")
    state = _State()

    async def go(client: TestClient):
        _legacy_pack(tmp_path / "themes" / "custom")
        card = await (await _propose(client, pack)).json()
        assert card["title"] == f"Update theme “{_LEGACY_NAME}”"

        pressed = await client.post(
            "/api/themes/install", json={"source": _source(pack)}, headers=_step(card)
        )
        assert pressed.status == 200, await pressed.text()
        assert (await pressed.json())["slug"] == "custom"
        assert sorted(p.name for p in (tmp_path / "themes").iterdir()) == [".sources", "custom"]

    _run(state, go, monkeypatch, tmp_path)


def test_preview_refuses_when_the_proposer_may_not_read_the_legacy_manifest(tmp_path, monkeypatch):
    # The legacy-slot test reads the installed pack's own manifest, so the
    # proposer's read check is asked of it too, and a refusal is no card at all.
    themes = _isolate_themes(tmp_path, monkeypatch)
    pack = _legacy_pack(tmp_path / "source" / "pack")
    _legacy_pack(themes / "custom")
    installed = str(themes / "custom" / "theme.json")
    asked: list[str] = []

    def read_allowed(path: str) -> bool:
        asked.append(path)
        return not path.startswith(str(themes))

    preview = theme_handlers.preview_theme_install(_source(pack), read_allowed)

    assert preview == {"error": "invalid theme manifest"}
    assert installed in asked
    # With the read allowed, the same pack previews as the legacy slot's update.
    allowed = theme_handlers.preview_theme_install(_source(pack), _any_read)
    assert (allowed["destination_slug"], allowed["action"]) == ("custom", "update")


def test_preview_of_a_non_ascii_pack_asks_no_read_of_an_absent_legacy_slot(tmp_path, monkeypatch):
    # With no `custom` slot there is no legacy pack to compare, so a profile that
    # may not read the themes directory still gets the card the install would make.
    themes = _isolate_themes(tmp_path, monkeypatch)
    pack = _legacy_pack(tmp_path / "source" / "pack")
    asked: list[str] = []

    def read_allowed(path: str) -> bool:
        asked.append(path)
        return not path.startswith(str(themes))

    preview = theme_handlers.preview_theme_install(_source(pack), read_allowed)

    assert "error" not in preview
    assert preview["destination_slug"] != "custom"
    assert preview["action"] == "install"
    assert not [path for path in asked if path.startswith(str(themes))]


def test_press_refuses_when_the_legacy_destination_appeared_after_preview(tmp_path, monkeypatch):
    pack = _legacy_pack(tmp_path / "source" / "pack")
    state = _State()

    async def go(client: TestClient):
        card = await (await _propose(client, pack)).json()
        assert card["title"] == f"Install theme “{_LEGACY_NAME}”"
        legacy = _legacy_pack(tmp_path / "themes" / "custom")
        before = (legacy / "theme.json").read_bytes()

        pressed = await client.post(
            "/api/themes/install", json={"source": _source(pack)}, headers=_step(card)
        )
        assert pressed.status == 409, await pressed.text()
        assert (await pressed.json())["code"] == "changed_since_preview"
        assert (legacy / "theme.json").read_bytes() == before
        assert sorted(p.name for p in (tmp_path / "themes").iterdir()) == ["custom"]

    _run(state, go, monkeypatch, tmp_path)


def test_local_source_refuses_unknown_home_and_unreadable_folder(tmp_path, monkeypatch):
    assert theme_handlers._resolve_local_source("~kirocrew-no-such-user-q7/pack")[0] is None

    locked = tmp_path / "locked-pack"
    locked.mkdir()
    real_is_dir = Path.is_dir

    def is_dir(self: Path, *args: Any, **kwargs: Any) -> bool:
        if self.name == "locked-pack":
            raise PermissionError(13, "Permission denied")
        return real_is_dir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    assert theme_handlers._resolve_local_source(str(locked)) == (
        None,
        f"not a directory: {locked}",
    )


def test_existing_pack_is_labelled_and_updated(tmp_path, monkeypatch):
    original = _make_theme(tmp_path / "original", name="Original")
    replacement = _make_theme(tmp_path / "replacement", name="Replacement")
    _write(
        replacement / "variables.json",
        {
            "dark": {**_VALID_VARS["dark"], "--accent": "#ff0000"},
            "light": _VALID_VARS["light"],
        },
    )
    state = _State()

    async def go(client: TestClient):
        installed = await client.post(
            "/api/themes/install", json={"source": _source(original)}, headers=OWNER
        )
        assert installed.status == 200, await installed.text()

        proposed = await _propose(client, replacement)
        assert proposed.status == 200, await proposed.text()
        card = await proposed.json()
        assert card["title"] == "Update theme “Replacement”"
        rows = {row["label"]: row["after"] for row in card["changes"]}
        assert rows["Action"] == "Update installed theme"

        pressed = await client.post(
            "/api/themes/install",
            json={"source": _source(replacement)},
            headers=_step(card),
        )
        assert pressed.status == 200, await pressed.text()
        installed_vars = json.loads(
            (tmp_path / "themes" / "lcars" / "variables.json").read_text(encoding="utf-8")
        )
        assert installed_vars["dark"]["--accent"] == "#ff0000"

    _run(state, go, monkeypatch, tmp_path)


def test_manifest_only_proposal_leaves_full_validation_to_settings(tmp_path, monkeypatch):
    pack = _make_theme(tmp_path / "source", name="Incomplete")
    (pack / "variables.json").unlink()
    state = _State()

    async def go(client: TestClient):
        proposed = await _propose(client, pack)
        assert proposed.status == 200, await proposed.text()
        card = await proposed.json()

        pressed = await client.post(
            "/api/themes/install",
            json={"source": _source(pack)},
            headers=_step(card),
        )
        assert pressed.status == 400, await pressed.text()
        assert "missing variables.json" in (await pressed.json())["error"]

    _run(state, go, monkeypatch, tmp_path)
