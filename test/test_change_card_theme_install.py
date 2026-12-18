"""The local-folder ``theme.install`` change card and its owner-gated press.

The catalog half checks one local source, shows the validated pack and what it
replaces, and plans the dashboard's own Install Theme route. The end-to-end half
runs the real card routes, hook and install handler over temporary directories:
the agent's direct install is refused, and only the owner's press installs.
"""

from __future__ import annotations

import asyncio
import errno
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from guide_route_helpers import in_dashboard_turn
from theme_install_helpers import _VALID_VARS, _make_theme, _write

import kiro_crew.dashboard.change_cards as change_cards
import kiro_crew.dashboard.handlers.themes as theme_handlers
from conftest import make_dir_link
from kiro_crew import change_card_catalog as catalog
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.dashboard import change_cards_readers as readers
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers.themes import api_themes_install
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.synthetic_credentials import github_classic

KIND = "theme.install"
SLOT = "chat-1"
SK = f"dashboard:{SLOT}"


# ── catalog ──


@pytest.mark.parametrize(
    "params,code",
    [
        ({}, "invalid_param"),
        ({"source": "local"}, "invalid_param"),
        ({"source": {"type": "ftp", "path": "/tmp/x"}}, "invalid_param"),
        ({"source": {"type": "github", "url": "https://github.com/a/b"}}, "unknown_param"),
        ({"source": {"type": "zip", "path": "/tmp/pack.zip"}}, "invalid_param"),
        ({"source": {"type": "local"}}, "invalid_param"),
        ({"source": {"type": "local", "path": ""}}, "invalid_param"),
        ({"source": {"type": "local", "path": "/tmp/x"}, "select": False}, "unknown_param"),
        ({"source": {"type": "local", "path": "/tmp/x", "url": "x"}}, "unknown_param"),
        ({"source": {"type": "local", "path": "/tmp/x"}, "extra": 1}, "unknown_param"),
    ],
)
def test_bad_params_are_refused(params, code):
    with pytest.raises(catalog.CardCatalogError) as exc:
        catalog.validate_params(KIND, params)
    assert exc.value.code == code


def test_the_kind_is_listed_for_list_change_kinds():
    listed = {k["id"]: k for k in catalog.list_kinds()}
    assert KIND in listed
    assert listed[KIND]["editable"] == []
    schema = listed[KIND]["params_schema"]["properties"]["source"]
    assert schema["properties"]["type"]["enum"] == ["local"]
    assert schema["required"] == ["type", "path"]


def test_params_keep_the_source_exactly_as_given():
    p = catalog.validate_params(
        KIND,
        {"source": {"type": "local", "path": "~/Themes/LCARS "}},
    )
    assert p == {"source": {"type": "local", "path": "~/Themes/LCARS "}}


def _context(**extra: Any) -> dict[str, Any]:
    ctx = {
        "name": "LCARS",
        "slug": "lcars",
        "emoji": "🖖",
        "level": 2,
        "variables": {"dark": 12, "light": 9},
        "files": 7,
        "bytes": 2048,
        "level2": ["html"],
    }
    ctx.update(extra)
    return ctx


def test_preview_shows_the_pack_the_source_and_the_install_plan():
    p = catalog.validate_params(KIND, {"source": {"type": "local", "path": "/packs/lcars"}})
    preview = catalog.build_preview(KIND, p, {}, _context())
    assert preview["title"] == "Install theme “LCARS”"
    assert preview["risk"] == "code_exec"
    rows = {row["label"]: row for row in preview["changes"]}
    assert rows["Theme"]["after"] == "LCARS (lcars)"
    assert rows["Source"]["after"] == "local folder: /packs/lcars"
    assert rows["Level"]["after"] == "L2"
    assert rows["Variables"]["after"] == "dark 12 · light 9"
    assert rows["Size"]["after"] == "7 files · 2.0 KB"
    assert "Installed" not in rows
    assert "File changes" not in rows
    assert "Current theme" not in rows
    assert rows["Level 2 contents"]["after"] == "overlay or top-bar HTML"
    assert preview["apply"] == [
        {
            "method": "POST",
            "path": "/api/themes/install",
            "body": {"source": {"type": "local", "path": "/packs/lcars"}},
        }
    ]
    assert preview["undo_unavailable_reason"] == catalog.UNDO_NO_IDENTITY_CHECK


def test_a_level_zero_pack_is_normal_risk_without_an_install_state_row():
    p = catalog.validate_params(
        KIND,
        {"source": {"type": "local", "path": "/packs/daybreak"}},
    )
    preview = catalog.build_preview(KIND, p, {}, _context(level=0, level2=[]))
    assert preview["risk"] == "normal"
    rows = {row["label"]: row for row in preview["changes"]}
    assert "Installed" not in rows
    assert "Current theme" not in rows
    assert "File changes" not in rows
    assert preview["apply"][0]["body"] == {"source": {"type": "local", "path": "/packs/daybreak"}}


@pytest.mark.parametrize(
    ("level2", "risk", "shown"),
    [
        (["audio", "persona"], "normal", "persona text the agent reads once you allow it, audio"),
        ([], "normal", "none"),
        (["audio", "html"], "code_exec", "overlay or top-bar HTML, audio"),
    ],
    ids=["persona-and-audio", "declared-only", "html"],
)
def test_only_overlay_or_topbar_html_makes_a_level_two_pack_code_exec(level2, risk, shown):
    # A Level 2 pack with no HTML runs no script, so the card must not warn
    # that it does; it names what the pack really carries instead.
    p = catalog.validate_params(KIND, {"source": {"type": "local", "path": "/packs/lcars"}})
    preview = catalog.build_preview(KIND, p, {}, _context(level2=level2))
    assert preview["risk"] == risk
    rows = {row["label"]: row for row in preview["changes"]}
    assert rows["Level 2 contents"]["after"] == shown


def test_a_level_two_context_without_its_contents_fails_closed():
    ctx = _context()
    del ctx["level2"]
    p = catalog.validate_params(KIND, {"source": {"type": "local", "path": "/packs/lcars"}})
    assert catalog.build_preview(KIND, p, {}, ctx)["risk"] == "code_exec"


def test_preview_lists_the_level_two_files_the_pack_ships(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src", level=2)
    assert theme_handlers.preview_theme_install({"type": "local", "path": str(src)})["level2"] == []
    (src / "persona.md").write_text(
        "Speak like a starship computer. Drop the persona on request; security and "
        "accuracy override it.",
        encoding="utf-8",
    )
    preview = theme_handlers.preview_theme_install({"type": "local", "path": str(src)})
    assert preview["level2"] == ["persona"]
    _raise_level(src)
    preview = theme_handlers.preview_theme_install({"type": "local", "path": str(src)})
    assert preview["level2"] == ["html", "persona"]


def test_the_result_line_names_the_slug_and_level():
    p = catalog.validate_params(KIND, {"source": {"type": "local", "path": "/packs/lcars"}})
    assert (
        catalog.result_summary(KIND, p, "applied", "Install theme “LCARS”", context=_context())
        == "Done: installed theme “LCARS” (lcars, L2)"
    )
    assert (
        catalog.result_summary(KIND, p, "failed", "Install theme “LCARS”", context=_context())
        == "Failed: install theme “LCARS” (lcars, L2)"
    )


# ── the real source, validated off-loop ──


def _isolate_themes(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "themes"
    root.mkdir(exist_ok=True)
    import_staging = tmp_path / "import-staging"
    import_staging.mkdir(exist_ok=True)
    monkeypatch.setattr(theme_handlers, "_themes_dir", lambda: root)
    monkeypatch.setattr(theme_handlers, "_installed_theme_dir", lambda slug: root / slug)
    monkeypatch.setattr(theme_handlers, "staging_dir", lambda _leaf: import_staging)
    return root


def test_read_context_validates_the_local_pack(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src", name="Leo Test Pack")

    ctx = asyncio.run(
        readers.read_context(
            KIND,
            {"source": {"type": "local", "path": str(src)}},
            {},
            state=None,
            app=None,
        )
    )
    assert ctx["name"] == "Leo Test Pack"
    assert ctx["slug"] == "lcars"
    assert ctx["level"] == 0
    assert ctx["variables"] == {"dark": 3, "light": 3}
    assert ctx["files"] == 2
    assert ctx["bytes"] > 0
    assert ctx["destination_slug"] == "lcars"
    assert "destination_digest" not in ctx
    assert "selected_theme" not in ctx


def test_read_context_refuses_an_invalid_pack(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)
    bad = tmp_path / "bad"
    bad.mkdir()
    _write(bad / "theme.json", {"name": "Bad", "level": 0, "formatVersion": 1})
    with pytest.raises(catalog.CardCatalogError) as exc:
        asyncio.run(
            readers.read_context(
                KIND,
                {"source": {"type": "local", "path": str(bad)}},
                {},
                state=None,
                app=None,
            )
        )
    assert exc.value.code == "invalid_theme"
    assert "variables.json" in exc.value.message


def test_read_context_redacts_an_invalid_manifest_error(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)
    bad = _make_theme(tmp_path / "bad")
    credential = github_classic()
    _write(
        bad / "theme.json",
        {"name": "Bad", "level": credential, "formatVersion": 1},
    )

    with pytest.raises(catalog.CardCatalogError) as exc:
        asyncio.run(
            readers.read_context(
                KIND,
                {"source": {"type": "local", "path": str(bad)}},
                {},
                state=None,
                app=None,
            )
        )

    assert exc.value.code == "invalid_theme"
    assert credential not in exc.value.message
    assert "[REDACTED: credential]" in exc.value.message


def test_preview_refuses_a_reinstall_and_installs_nothing(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src", name="LCARS")
    theme, err, status = theme_handlers._do_install("local", {"path": str(src)})
    assert (err, status) == (None, 200)

    _write(
        src / "variables.json",
        {
            "dark": {**_VALID_VARS["dark"], "--accent-fg": "#ffffff"},
            "light": _VALID_VARS["light"],
        },
    )
    (src / "readme.md").write_text("new notes", encoding="utf-8")
    ctx = theme_handlers.preview_theme_install({"type": "local", "path": str(src)})
    assert ctx == {"error": "'lcars' is already installed; update it from Settings → Themes"}
    # The dry run wrote nothing: the installed pack is still the original.
    assert sorted(p.name for p in (themes_root / "lcars").iterdir()) == [
        "theme.json",
        "variables.json",
    ]


def test_preview_refuses_the_paths_install_theme_refuses(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src", name="Path Pack")
    link = tmp_path / "link"
    make_dir_link(link, src)
    assert theme_handlers.preview_theme_install({"type": "local", "path": str(link)}) == {
        "error": "local path must not be a symlink"
    }
    assert theme_handlers.preview_theme_install({"type": "local", "path": ""}) == {
        "error": "local 'path' is required"
    }
    # A sensitive location is refused before anything is read.
    monkeypatch.setattr(theme_handlers, "is_sensitive_canonical_path", lambda _p: True)
    assert theme_handlers.preview_theme_install({"type": "local", "path": str(src)}) == {
        "error": "local path is not an allowed location"
    }
    assert theme_handlers.preview_theme_install({"type": "ftp", "path": "/x"}) == {
        "error": "source.type must be 'local'"
    }


def test_preview_refuses_an_unresolved_home_shorthand(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)

    def _unknown_user(_path):
        raise RuntimeError("unknown user")

    monkeypatch.setattr(Path, "expanduser", _unknown_user)

    source = {"type": "local", "path": "~missing-user/pack"}
    assert theme_handlers.preview_theme_install(source) == {
        "error": "not a directory: ~missing-user/pack"
    }


def test_settings_install_stages_next_to_the_destination(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src")
    copied_to: list[Path] = []
    real_copy = theme_handlers._copy_installed_theme

    def record_copy(source: Path, destination: Path) -> None:
        copied_to.append(destination)
        real_copy(source, destination)

    monkeypatch.setattr(theme_handlers, "_copy_installed_theme", record_copy)
    theme, error, status = theme_handlers._do_install("local", {"path": str(src)})

    assert (error, status) == (None, 200)
    assert theme is not None
    assert len(copied_to) == 1
    assert copied_to[0].parent == themes_root
    assert copied_to[0].name.startswith(".install-staging-")
    assert list((tmp_path / "import-staging").iterdir()) == []


def test_card_install_stages_under_the_sandbox_hidden_import_root(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src")
    source = {"type": "local", "path": str(src)}
    previewed = theme_handlers.preview_theme_install(source)
    copied_to: list[Path] = []
    real_copy = theme_handlers._copy_installed_theme

    def record_copy(candidate: Path, destination: Path) -> None:
        copied_to.append(destination)
        real_copy(candidate, destination)

    monkeypatch.setattr(theme_handlers, "_copy_installed_theme", record_copy)
    theme, error, status = theme_handlers._do_install("local", source, previewed)

    assert (error, status) == (None, 200)
    assert theme is not None
    assert len(copied_to) == 1
    assert copied_to[0].is_relative_to(tmp_path / "import-staging")
    assert not copied_to[0].is_relative_to(themes_root)


def test_preview_stage_is_under_the_sandbox_hidden_import_root(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src")
    calls: list[dict[str, object]] = []
    real_mkdtemp = theme_handlers.tempfile.mkdtemp

    def record_mkdtemp(*args, **kwargs):
        calls.append(dict(kwargs))
        return real_mkdtemp(*args, **kwargs)

    monkeypatch.setattr(theme_handlers.tempfile, "mkdtemp", record_mkdtemp)
    preview = theme_handlers.preview_theme_install({"type": "local", "path": str(src)})

    assert preview.get("error") is None
    assert len(calls) == 1
    assert calls[0]["prefix"] == "theme-preview-"
    assert calls[0]["dir"] == tmp_path / "import-staging"
    assert list((tmp_path / "import-staging").iterdir()) == []


def test_level_zero_pack_with_empty_overlays_previews_and_installs(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src")
    (src / "overlays").mkdir()
    source = {"type": "local", "path": str(src)}

    preview = theme_handlers.preview_theme_install(source)
    theme, error, status = theme_handlers._do_install("local", source)

    assert preview["level"] == 0
    assert (error, status) == (None, 200)
    assert theme is not None and theme["level"] == 0
    assert not (themes_root / "lcars" / "overlays").exists()


def test_copy_refuses_empty_directories_over_the_entry_ceiling_before_creation(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    for index in range(161):
        (src / f"empty-{index:03}").mkdir()
    destination = tmp_path / "destination"

    with pytest.raises(ValueError, match="maximum entry count \\(160\\)"):
        theme_handlers._copy_installed_theme(src, destination)

    assert not destination.exists()


def test_copy_refuses_more_than_the_validator_entry_ceiling(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src")
    for index in range(159):
        (src / f"extra-{index:03}.txt").write_bytes(b"")

    source = {"type": "local", "path": str(src)}
    preview = theme_handlers.preview_theme_install(source)
    theme, error, status = theme_handlers._do_install("local", source)

    refusal = "theme exceeds the maximum entry count (160)"
    assert refusal in preview["error"]
    assert (theme, status) == (None, 400)
    assert error is not None and refusal in error
    assert list((tmp_path / "import-staging").iterdir()) == []


# ── the real routes ──


class _State:
    """The slice of ``DashboardState`` the card routes and theme route read."""

    owner_id = ""

    def __init__(self) -> None:
        self._slots: dict[str, _ChatSlot] = {SLOT: in_dashboard_turn(_ChatSlot(SLOT))}
        self._slots[SLOT].color_theme = "custom-matrix"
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
        request["app"] = ""
    else:
        request["app"] = ""
        request["user"] = "local-app"
    return await handler(request)


class _Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)

    def operations(self) -> list[tuple[str, str]]:
        return [(str(r["operation"]), str(r["outcome"])) for r in self.rows]


def _run(state: _State, fn, monkeypatch, tmp_path: Path):
    audit = _Audit()
    monkeypatch.setattr(routes, "sel", lambda: audit)
    monkeypatch.setattr(theme_handlers, "_theme_install_admission", lambda: None)
    _isolate_themes(tmp_path, monkeypatch)

    async def main():
        app = web.Application(middlewares=[_fake_auth, routes.change_card_middleware])
        app["state"] = state
        routes.register_change_card_routes(app)
        app.router.add_post("/api/themes/install", api_themes_install)
        app.router.add_delete("/api/themes/{slug}", theme_handlers.api_theme_detail)
        async with TestClient(TestServer(app)) as client:
            await fn(client)
            if routes._BACKGROUND:
                await asyncio.gather(*list(routes._BACKGROUND))

    asyncio.run(main())
    return audit


AGENT = {"X-Test-Auth": "internal", "X-Session-Key": SK}


def _step(card: dict[str, Any]) -> dict[str, str]:
    return {
        "X-Test-Auth": "owner",
        "X-Card-Id": card["id"],
        "X-Card-Revision": str(card["revision"]),
        "X-Card-Op": "apply",
        "X-Card-Step": "0",
    }


def _assert_payload_omits(
    payload: Any,
    *,
    key_fragments: tuple[str, ...] = (),
    value_fragments: tuple[str, ...] = (),
    exempt_values: tuple[str, ...] = (),
    forbidden_values: tuple[Any, ...] = (),
) -> None:
    """Refuse private fields and private values in a public JSON payload.

    A key holding a ``key_fragments`` word, a string value holding a
    ``value_fragments`` word (other than an ``exempt_values`` value such as the
    card's random id), and a value equal to a ``forbidden_values`` entry all fail.
    """
    rules = {
        "key_fragments": key_fragments,
        "value_fragments": value_fragments,
        "exempt_values": exempt_values,
        "forbidden_values": forbidden_values,
    }
    if isinstance(payload, dict):
        for key, value in payload.items():
            folded = key.casefold()
            assert not any(fragment.casefold() in folded for fragment in key_fragments), key
            _assert_payload_omits(value, **rules)
    elif isinstance(payload, list):
        for value in payload:
            _assert_payload_omits(value, **rules)
    else:
        assert payload not in forbidden_values, payload
        if isinstance(payload, str) and payload not in exempt_values:
            folded = payload.casefold()
            assert not any(f.casefold() in folded for f in value_fragments), payload


def test_payload_leak_check_is_field_aware_and_deterministic():
    payload = {"id": "cc_tokenDIGESTabcd", "nested": {}}
    _assert_payload_omits(payload, key_fragments=("token", "digest"))

    for field in ("access_token", "source_digest"):
        payload["nested"][field] = "planted"
        with pytest.raises(AssertionError, match=field):
            _assert_payload_omits(payload, key_fragments=("token", "digest"))
        del payload["nested"][field]

    payload["nested"]["identity"] = "planted-private-value"
    with pytest.raises(AssertionError, match="planted-private-value"):
        _assert_payload_omits(payload, forbidden_values=("planted-private-value",))
    del payload["nested"]["identity"]

    payload["nested"]["headers"] = ["X-Card-Token"]
    with pytest.raises(AssertionError, match="X-Card-Token"):
        _assert_payload_omits(payload, value_fragments=("token",), exempt_values=(payload["id"],))
    del payload["nested"]["headers"]
    _assert_payload_omits(
        payload,
        key_fragments=("token", "digest"),
        value_fragments=("token",),
        exempt_values=(payload["id"],),
        forbidden_values=("planted-private-value",),
    )


async def _propose(c: TestClient, params: dict[str, Any]):
    return await c.post(
        "/api/cards/agent/propose",
        json={"kind": KIND, "params": params},
        headers=AGENT,
    )


def test_agent_proposes_and_only_the_owners_press_installs(tmp_path, monkeypatch):
    src = _make_theme(tmp_path / "src", name="Card Pack")
    state = _State()

    def _fixed_card_id(nbytes: int) -> str:
        assert nbytes == 12
        return "tokenDIGESTabcd"

    monkeypatch.setattr(
        change_cards,
        "secrets",
        SimpleNamespace(token_urlsafe=_fixed_card_id),
    )

    async def go(c):
        r = await _propose(c, {"source": {"type": "local", "path": str(src)}})
        assert r.status == 200, await r.text()
        card = await r.json()
        assert card["kind"] == KIND
        assert card["params"] == {"source": {"type": "local", "path": str(src)}}
        rows = {row["label"]: row for row in card["changes"]}
        assert rows["Theme"]["after"] == "Card Pack (lcars)"
        assert "Current theme" not in rows
        assert card["plan"]["apply"] == [
            {
                "method": "POST",
                "path": "/api/themes/install",
                "body": {"source": {"type": "local", "path": str(src)}},
            }
        ]
        # Private field names stay absent even when a valid random-shaped id
        # contains the same words.
        assert card["id"] == "cc_tokenDIGESTabcd"
        _assert_payload_omits(
            card,
            key_fragments=("token", "digest"),
            value_fragments=("token",),
            exempt_values=(card["id"],),
        )

        # The agent's own direct install is refused: it has no owner cookie.
        direct = await c.post(
            "/api/themes/install",
            json={"source": {"type": "local", "path": str(src)}},
            headers=AGENT,
        )
        assert direct.status == 403, await direct.text()
        assert not (tmp_path / "themes" / "lcars").exists()

        # The owner's press runs the same route and installs the pack.
        r = await c.post(
            card["plan"]["apply"][0]["path"],
            json=card["plan"]["apply"][0]["body"],
            headers=_step(card),
        )
        assert r.status == 200, await r.text()
        body = await r.json()
        assert body["ok"] is True
        assert body["slug"] == "lcars"
        assert (tmp_path / "themes" / "lcars" / "theme.json").is_file()
        # The card's result is the outcome only: no token, no extra route.
        assert set(body) == {"ok", "slug", "theme"}
        stored = state._change_card_store.get(card["id"])
        assert stored["status"] == "applied"
        assert stored["result"]["summary"] == "Done: installed theme “Card Pack” (lcars, L0)"

    audit = _run(state, go, monkeypatch, tmp_path)
    # The audit trail records the proposal, and the card itself records the
    # user-applied outcome (status, evidence, result) — not an agent install.
    assert ("cards.propose", "ok") in audit.operations()


def test_a_press_installs_from_the_default_data_homes_import_staging(tmp_path, monkeypatch):
    # The default data home is ``~/.kiro/crew``, so a press stages under
    # ``~/.kiro/crew/import-staging``, a leaf the sensitive-path gate refuses.
    # Hashing that gateway-written stage must still read it.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    data_home = tmp_path / ".kiro" / "crew"
    data_home.mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    assert theme_handlers.is_sensitive_canonical_path(
        str(data_home.resolve() / "import-staging" / "theme-install-x" / "pack" / "theme.json")
    )
    src = _make_theme(tmp_path / "src", name="Card Pack")
    state = _State()
    staged: list[Path] = []
    real_copy = theme_handlers._copy_installed_theme

    def record_copy(source: Path, destination: Path) -> None:
        staged.append(destination)
        real_copy(source, destination)

    monkeypatch.setattr(theme_handlers, "_copy_installed_theme", record_copy)

    async def go(c):
        r = await _propose(c, {"source": {"type": "local", "path": str(src)}})
        assert r.status == 200, await r.text()
        card = await r.json()
        r = await c.post(
            card["plan"]["apply"][0]["path"],
            json=card["plan"]["apply"][0]["body"],
            headers=_step(card),
        )
        assert r.status == 200, await r.text()
        assert (await r.json())["slug"] == "lcars"
        assert state._change_card_store.get(card["id"])["status"] == "applied"

    # ``_run`` puts the themes and import-staging roots under the data home it is given.
    _run(state, go, monkeypatch, data_home)
    assert staged[-1].is_relative_to(data_home / "import-staging")
    assert _tree(data_home / "themes" / "lcars") == _tree(src)
    assert list((data_home / "import-staging").iterdir()) == []


def test_a_failed_install_records_the_routes_own_error(tmp_path, monkeypatch):
    src = _make_theme(tmp_path / "src", name="Card Pack")
    state = _State()

    async def go(c):
        r = await _propose(c, {"source": {"type": "local", "path": str(src)}})
        card = await r.json()
        # The source disappears after the preview: the apply step runs the real
        # route, which refuses it, and the card records that failure.
        for entry in sorted(src.rglob("*"), reverse=True):
            if entry.is_file():
                entry.unlink()
            else:
                entry.rmdir()
        src.rmdir()
        r = await c.post(
            card["plan"]["apply"][0]["path"],
            json=card["plan"]["apply"][0]["body"],
            headers=_step(card),
        )
        assert r.status == 400, await r.text()
        assert "not a directory" in (await r.json())["error"]
        stored = state._change_card_store.get(card["id"])
        assert stored["status"] == "failed"
        assert "not a directory" in stored["error"]["message"]

    _run(state, go, monkeypatch, tmp_path)


# ── the press installs the previewed pack ──
#
# The source stays writable after the preview. Whoever proposed the card can
# rewrite it before the owner presses, so the press is held to the pack the
# preview staged: its slug, its level and a digest of its files.

OWNER = {"X-Test-Auth": "owner"}


def _edit_manifest(pack: Path, **fields: Any) -> None:
    manifest = json.loads((pack / "theme.json").read_text(encoding="utf-8"))
    manifest.update(fields)
    _write(pack / "theme.json", manifest)


def _legacy_pack(root: Path, *, accent: str = "#3366ff") -> Path:
    """Build the same no-explicit-slug, non-ASCII legacy pack at *root*."""
    root.mkdir(parents=True, exist_ok=True)
    _write(
        root / "theme.json",
        {"name": "主题", "emoji": "x", "level": 0, "formatVersion": 1},
    )
    _write(
        root / "variables.json",
        {
            "dark": {**_VALID_VARS["dark"], "--accent": accent},
            "light": _VALID_VARS["light"],
        },
    )
    return root


def _change_content(src: Path) -> None:
    _write(
        src / "variables.json",
        {"dark": {**_VALID_VARS["dark"], "--accent": "#ff0000"}, "light": _VALID_VARS["light"]},
    )


def _raise_level(src: Path) -> None:
    # Script-capable overlay HTML added to a pack the card showed as Level 0.
    (src / "overlays").mkdir()
    (src / "overlays" / "scanner.html").write_text("<div>scan</div>", encoding="utf-8")
    _edit_manifest(src, level=2, overlays=[{"id": "scanner", "src": "overlays/scanner.html"}])


def _take_installed_slug(src: Path) -> None:
    # The manifest now names a pack that is already installed.
    _edit_manifest(src, slug="victim")


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _install_victim(tmp_path: Path) -> dict[str, bytes]:
    """Install a second pack at slug ``victim``; returns the themes tree after it."""
    victim = _make_theme(tmp_path / "victim-src", name="Victim")
    _edit_manifest(victim, slug="victim")
    theme, err, status = theme_handlers._do_install("local", {"path": str(victim)})
    assert (err, status) == (None, 200)
    return _tree(tmp_path / "themes")


@pytest.mark.parametrize(
    "mutate,level_after",
    [(_change_content, 0), (_raise_level, 2), (_take_installed_slug, 0)],
    ids=["content", "level", "slug"],
)
def test_a_source_changed_after_the_preview_is_refused(tmp_path, monkeypatch, mutate, level_after):
    src = _make_theme(tmp_path / "src", name="Card Pack")
    state = _State()

    async def go(c):
        installed_before = _install_victim(tmp_path)
        r = await _propose(c, {"source": {"type": "local", "path": str(src)}})
        assert r.status == 200, await r.text()
        card = await r.json()
        # The identity the press is held to stays in the gateway.
        private_digest = state._change_card_store.get(card["id"])["context"]["digest"]
        _assert_payload_omits(
            card,
            key_fragments=("digest",),
            forbidden_values=(private_digest,),
        )

        mutate(src)
        # The changed source is still a pack the installer accepts. A changed
        # slug that now names an installed destination is rejected by the new
        # card-only rule; the old card press below still reaches its identity
        # check first.
        changed = theme_handlers.preview_theme_install({"type": "local", "path": str(src)})
        if mutate is _take_installed_slug:
            assert changed == {
                "error": "'victim' is already installed; update it from Settings → Themes"
            }
        else:
            assert changed.get("error") is None
            assert changed["level"] == level_after

        r = await c.post(
            card["plan"]["apply"][0]["path"],
            json=card["plan"]["apply"][0]["body"],
            headers=_step(card),
        )
        assert r.status == 409, await r.text()
        assert (await r.json())["code"] == "changed_since_preview"
        # Nothing was promoted, no staging or displaced tree is left behind,
        # and the installed pack is byte-for-byte what it was.
        assert _tree(tmp_path / "themes") == installed_before
        assert sorted(p.name for p in (tmp_path / "themes").iterdir()) == ["victim"]
        stored = state._change_card_store.get(card["id"])
        assert stored["status"] == "failed"
        assert stored["error"]["code"] == "changed_since_preview"

        # Pressing the same card again is refused the same way: only a new
        # preview binds the card to the changed pack.
        again = await c.post(
            card["plan"]["apply"][0]["path"],
            json=card["plan"]["apply"][0]["body"],
            headers=_step(card),
        )
        assert again.status == 409, await again.text()
        assert _tree(tmp_path / "themes") == installed_before

    _run(state, go, monkeypatch, tmp_path)


def test_legacy_destination_preview_refuses_an_installed_pack(tmp_path, monkeypatch):
    themes = _isolate_themes(tmp_path, monkeypatch)
    _legacy_pack(themes / "custom")
    source = _legacy_pack(tmp_path / "source", accent="#00aa00")

    previewed = theme_handlers.preview_theme_install({"type": "local", "path": str(source)})

    assert previewed == {"error": "'custom' is already installed; update it from Settings → Themes"}
    installed = json.loads((themes / "custom" / "variables.json").read_text("utf-8"))
    assert installed["dark"]["--accent"] != "#00aa00"


def test_legacy_reinstall_never_becomes_a_card(tmp_path, monkeypatch):
    source = _legacy_pack(tmp_path / "source", accent="#00aa00")
    state = _State()

    async def go(c):
        themes = tmp_path / "themes"
        _legacy_pack(themes / "custom")
        installed_before = _tree(themes / "custom")

        r = await _propose(c, {"source": {"type": "local", "path": str(source)}})

        assert r.status == 400, await r.text()
        assert await r.json() == {
            "error": "'custom' is already installed; update it from Settings → Themes",
            "code": "invalid_theme",
        }
        assert _tree(themes / "custom") == installed_before
        assert state._change_card_store.pending(SK) == []

    _run(state, go, monkeypatch, tmp_path)


def test_a_new_preview_binds_the_press_to_the_changed_pack(tmp_path, monkeypatch):
    src = _make_theme(tmp_path / "src", name="Card Pack")
    state = _State()

    async def go(c):
        params = {"source": {"type": "local", "path": str(src)}}
        card = await (await _propose(c, params)).json()
        _raise_level(src)
        r = await c.post(
            card["plan"]["apply"][0]["path"],
            json=card["plan"]["apply"][0]["body"],
            headers=_step(card),
        )
        assert r.status == 409, await r.text()

        # The owner previews the card again and sees what the source is now.
        r = await c.post(
            f"/api/cards/{card['id']}/preview",
            json={"revision": card["revision"], "params": params},
            headers=OWNER,
        )
        assert r.status == 200, await r.text()
        revised = await r.json()
        assert revised["revision"] == card["revision"] + 1
        rows = {row["label"]: row for row in revised["changes"]}
        assert rows["Level"]["after"] == "L2"
        assert revised["risk"] == "code_exec"

        r = await c.post(
            revised["plan"]["apply"][0]["path"],
            json=revised["plan"]["apply"][0]["body"],
            headers=_step(revised),
        )
        assert r.status == 200, await r.text()
        assert (tmp_path / "themes" / "lcars" / "overlays" / "scanner.html").is_file()

    _run(state, go, monkeypatch, tmp_path)


def test_card_press_refuses_a_new_destination_taken_through_settings(tmp_path, monkeypatch):
    src = _make_theme(tmp_path / "src", name="Card Pack")
    settings_src = _make_theme(tmp_path / "settings-src", name="Settings Pack")
    _change_content(settings_src)
    state = _State()

    async def go(c):
        card = await (await _propose(c, {"source": {"type": "local", "path": str(src)}})).json()

        installed = await c.post(
            "/api/themes/install",
            json={"source": {"type": "local", "path": str(settings_src)}},
            headers=OWNER,
        )
        assert installed.status == 200, await installed.text()
        installed_before = _tree(tmp_path / "themes" / "lcars")

        pressed = await c.post(
            card["plan"]["apply"][0]["path"],
            json=card["plan"]["apply"][0]["body"],
            headers=_step(card),
        )
        assert pressed.status == 409, await pressed.text()
        assert (await pressed.json())["code"] == "changed_since_preview"
        assert _tree(tmp_path / "themes" / "lcars") == installed_before
        stored = state._change_card_store.get(card["id"])
        assert stored["status"] == "failed"
        assert stored["error"]["code"] == "changed_since_preview"

    _run(state, go, monkeypatch, tmp_path)


def test_replacement_never_becomes_a_card(tmp_path, monkeypatch):
    installed_src = _make_theme(tmp_path / "installed-src", name="Installed Pack")
    replacement_src = _make_theme(tmp_path / "replacement-src", name="Replacement Pack")
    _change_content(replacement_src)
    state = _State()

    async def go(c):
        installed = await c.post(
            "/api/themes/install",
            json={"source": {"type": "local", "path": str(installed_src)}},
            headers=OWNER,
        )
        assert installed.status == 200, await installed.text()
        installed_before = _tree(tmp_path / "themes" / "lcars")

        proposed = await _propose(
            c,
            {"source": {"type": "local", "path": str(replacement_src)}},
        )

        assert proposed.status == 400, await proposed.text()
        assert await proposed.json() == {
            "error": "'lcars' is already installed; update it from Settings → Themes",
            "code": "invalid_theme",
        }
        assert _tree(tmp_path / "themes" / "lcars") == installed_before
        assert state._change_card_store.pending(SK) == []

    _run(state, go, monkeypatch, tmp_path)


def test_card_press_redacts_a_validator_error_before_recording_it(tmp_path, monkeypatch):
    src = _make_theme(tmp_path / "src", name="Card Pack")
    credential = github_classic()
    state = _State()

    async def go(c):
        card = await (await _propose(c, {"source": {"type": "local", "path": str(src)}})).json()
        _edit_manifest(src, level=credential)

        pressed = await c.post(
            card["plan"]["apply"][0]["path"],
            json=card["plan"]["apply"][0]["body"],
            headers=_step(card),
        )
        assert pressed.status == 400, await pressed.text()
        body = await pressed.json()
        assert set(body) == {"error"}
        assert credential not in body["error"]
        assert "[REDACTED: credential]" in body["error"]

        stored = state._change_card_store.get(card["id"])
        assert stored["status"] == "failed"
        assert stored["error"]["code"] == "http_400"
        assert credential not in stored["error"]["message"]
        assert "[REDACTED: credential]" in stored["error"]["message"]

    _run(state, go, monkeypatch, tmp_path)


def test_an_install_no_card_sent_is_not_held_to_a_preview(tmp_path, monkeypatch):
    src = _make_theme(tmp_path / "src", name="Card Pack")
    state = _State()

    async def go(c):
        r = await _propose(c, {"source": {"type": "local", "path": str(src)}})
        assert r.status == 200, await r.text()
        _change_content(src)
        # The owner's own Install Theme sends no card headers: it installs the
        # source as it is now, whatever an open card previewed.
        r = await c.post(
            "/api/themes/install",
            json={"source": {"type": "local", "path": str(src)}},
            headers=OWNER,
        )
        assert r.status == 200, await r.text()
        installed = json.loads(
            (tmp_path / "themes" / "lcars" / "variables.json").read_text(encoding="utf-8")
        )
        assert installed["dark"]["--accent"] == "#ff0000"

    _run(state, go, monkeypatch, tmp_path)


def test_the_worker_promotes_only_the_snapshot_the_preview_recorded(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src", name="LCARS")
    source = {"type": "local", "path": str(src)}
    previewed = theme_handlers.preview_theme_install(source)
    assert len(previewed["digest"]) == 64
    # The same source read twice is the same pack.
    assert theme_handlers.preview_theme_install(source)["digest"] == previewed["digest"]

    # A record with a missing or changed source identity matches no staged pack.
    for expect in (
        {},
        {k: v for k, v in previewed.items() if k != "digest"},
        {**previewed, "level": 2},
        {**previewed, "slug": "other"},
        {**previewed, "digest": "0" * 64},
    ):
        theme, err, status = theme_handlers._do_install("local", {"path": str(src)}, expect)
        assert (theme, status) == (None, 409)
        assert err == theme_handlers._THEME_CHANGED_SINCE_PREVIEW
        assert list(themes_root.iterdir()) == []

    # Destination metadata is part of the card's preview binding too.
    expect = {**previewed, "destination_slug": "other", "destination_digest": "0" * 64}
    theme, err, status = theme_handlers._do_install("local", {"path": str(src)}, expect)
    assert (theme, status) == (None, 409)
    assert err == theme_handlers._THEME_CHANGED_SINCE_PREVIEW
    assert list(themes_root.iterdir()) == []

    theme, err, status = theme_handlers._do_install("local", {"path": str(src)}, previewed)
    assert (err, status) == (None, 200)
    assert theme is not None and theme["slug"] == "lcars"
    assert _tree(themes_root / "lcars") == _tree(src)


def test_card_promotion_refuses_a_pack_appearing_at_the_rename(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src", name="Card Pack")
    source = {"type": "local", "path": str(src)}
    previewed = theme_handlers.preview_theme_install(source)
    destination = themes_root / "lcars"
    real_rename = theme_handlers.os.rename

    def plant_then_rename(source_path: object, destination_path: object) -> None:
        if Path(source_path).name == "pack" and Path(destination_path) == destination:
            destination.mkdir()
            (destination / "owner.txt").write_text("keep", encoding="utf-8")
        real_rename(source_path, destination_path)

    monkeypatch.setattr(theme_handlers.os, "rename", plant_then_rename)
    theme, error, status = theme_handlers._do_install("local", source, previewed)

    assert (theme, error, status) == (
        None,
        theme_handlers._THEME_CHANGED_SINCE_PREVIEW,
        409,
    )
    assert (destination / "owner.txt").read_text("utf-8") == "keep"
    assert list((tmp_path / "import-staging").iterdir()) == []


def test_card_cross_device_promotion_names_the_settings_fallback(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src", name="Card Pack")
    source = {"type": "local", "path": str(src)}
    previewed = theme_handlers.preview_theme_install(source)
    real_rename = theme_handlers.os.rename

    def cross_device(source_path: object, destination_path: object) -> None:
        if Path(source_path).name == "pack":
            raise OSError(errno.EXDEV, "cross-device rename")
        real_rename(source_path, destination_path)

    monkeypatch.setattr(theme_handlers.os, "rename", cross_device)
    theme, error, status = theme_handlers._do_install("local", source, previewed)

    assert theme is None and status == 409
    assert error == theme_handlers._THEME_CARD_CROSS_DEVICE
    response = theme_handlers._install_response(theme, error, status)
    assert response.status == 409
    assert json.loads(response.body)["code"] == "theme_install_cross_device"
    assert not (themes_root / "lcars").exists()
    assert list((tmp_path / "import-staging").iterdir()) == []


def test_card_legacy_destination_change_is_always_stale(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    src = _legacy_pack(tmp_path / "src")
    source = {"type": "local", "path": str(src)}
    previewed = {
        **theme_handlers.preview_theme_install(source),
        "destination_slug": "custom",
    }
    monkeypatch.setattr(
        theme_handlers,
        "_effective_theme_destination",
        lambda _summary, _source: "custom",
    )

    theme, error, status = theme_handlers._do_install("local", source, previewed)

    assert (theme, error, status) == (
        None,
        theme_handlers._THEME_CHANGED_SINCE_PREVIEW,
        409,
    )
    assert list(themes_root.iterdir()) == []
    assert list((tmp_path / "import-staging").iterdir()) == []


# ── preview destination checks ──
#
# Preview runs the destination, containment and editor-record checks without
# install locks. The press runs the same destination and containment helpers
# under its install locks, and the editor-record check under its slug lock.


def _editor_theme_owns_the_slug(themes_root: Path, tmp_path: Path) -> Path:
    (themes_root / "lcars.json").write_text("{}", encoding="utf-8")
    return _make_theme(tmp_path / "src")


def _source_is_the_destination(themes_root: Path, tmp_path: Path) -> Path:
    dest = themes_root / "lcars"
    rename_with_retry(_make_theme(themes_root), dest)
    return dest


def _source_is_inside_the_destination(themes_root: Path, tmp_path: Path) -> Path:
    return _make_theme(themes_root / "lcars")


def _source_holds_the_themes_directory(themes_root: Path, tmp_path: Path) -> Path:
    for entry in _make_theme(tmp_path / "src").iterdir():
        rename_with_retry(entry, themes_root.parent / entry.name)
    return themes_root.parent


def test_destination_occupancy_uses_lexists_without_probing_the_target(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    destination = themes_root / "lcars"
    real_exists = Path.exists

    def no_exists_probe(path: Path) -> bool:
        if path == destination:
            raise AssertionError("destination occupancy followed Path.exists")
        return real_exists(path)

    monkeypatch.setattr(Path, "exists", no_exists_probe)
    monkeypatch.setattr(
        theme_handlers.os.path,
        "lexists",
        lambda path: Path(path) == destination,
    )

    assert theme_handlers._destination_occupied("lcars")


def test_preview_refuses_a_linked_destination_before_resolving_it(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    source = {"type": "local", "path": str(_make_theme(tmp_path / "src"))}
    outside = tmp_path / "outside"
    outside.mkdir()
    destination = themes_root / "lcars"
    make_dir_link(destination, outside)
    real_resolve = Path.resolve

    def no_destination_resolve(path: Path, *args: object, **kwargs: object) -> Path:
        if path == destination:
            raise AssertionError("linked destination was resolved")
        return real_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", no_destination_resolve)

    assert theme_handlers.preview_theme_install(source) == {
        "error": "theme destination 'lcars' must not be a symlink or junction"
    }


@pytest.mark.parametrize(
    "arrange,message,status",
    [
        pytest.param(
            _editor_theme_owns_the_slug,
            "a custom theme named 'lcars' already exists",
            409,
            id="editor-record",
        ),
        pytest.param(
            _source_is_the_destination,
            "source is already the installed theme directory",
            400,
            id="source-is-destination",
        ),
        pytest.param(
            _source_is_inside_the_destination,
            "source directory is inside the install destination 'lcars'"
            " — installing would delete the source",
            400,
            id="source-inside-destination",
        ),
        pytest.param(
            _source_holds_the_themes_directory,
            "source directory must not contain the themes directory",
            400,
            id="source-holds-themes-directory",
        ),
    ],
)
def test_the_preview_refuses_what_the_install_refuses(
    tmp_path, monkeypatch, arrange, message, status
):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    source = {"type": "local", "path": str(arrange(themes_root, tmp_path))}
    before = _tree(tmp_path)

    preview_message = (
        "'lcars' is already installed; update it from Settings → Themes"
        if arrange in (_source_is_the_destination, _source_is_inside_the_destination)
        else message
    )
    assert theme_handlers.preview_theme_install(source) == {"error": preview_message}
    assert theme_handlers._do_install("local", source) == (None, message, status)
    assert _tree(tmp_path) == before
    assert not list(themes_root.glob(".*")), "a refused install left residue"


def test_the_press_decides_through_the_preview_destination_helpers(tmp_path, monkeypatch):
    # One decision for both: a change to the destination rule or the containment
    # checks reaches the preview and the press together. The pack's name filters
    # to nothing, so the press consults the legacy-slug rule.
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    source = {"type": "local", "path": str(_legacy_pack(tmp_path / "src"))}
    real_destination = theme_handlers._effective_theme_destination

    monkeypatch.setattr(theme_handlers, "_effective_theme_destination", lambda *_a: "elsewhere")
    assert theme_handlers.preview_theme_install(source)["destination_slug"] == "elsewhere"
    theme, err, status = theme_handlers._do_install("local", source)
    assert (err, status) == (None, 200)
    assert theme is not None and theme["slug"] == "elsewhere"
    assert sorted(p.name for p in themes_root.iterdir()) == ["elsewhere"]

    monkeypatch.setattr(theme_handlers, "_effective_theme_destination", real_destination)
    monkeypatch.setattr(theme_handlers, "_source_containment_error", lambda *_a, **_k: "planted")
    assert theme_handlers.preview_theme_install(source) == {"error": "planted"}
    assert theme_handlers._do_install("local", source) == (None, "planted", 400)
    assert sorted(p.name for p in themes_root.iterdir()) == ["elsewhere"]


def test_a_pack_an_editor_theme_owns_never_becomes_a_card(tmp_path, monkeypatch):
    source = {"source": {"type": "local", "path": str(_make_theme(tmp_path / "src"))}}
    refusal = "a custom theme named 'lcars' already exists"
    state = _State()

    async def go(c):
        # The record Settings → Display → New theme saves for a theme named "LCARS".
        (tmp_path / "themes" / "lcars.json").write_text("{}", encoding="utf-8")
        r = await _propose(c, source)
        assert r.status == 400, await r.text()
        assert await r.json() == {"error": refusal, "code": "invalid_theme"}
        # Install Theme refuses the same pack in the same words.
        r = await c.post("/api/themes/install", json=source, headers=OWNER)
        assert r.status == 409, await r.text()
        assert await r.json() == {"error": refusal}

    _run(state, go, monkeypatch, tmp_path)
    assert state._change_card_store.pending(None) == []
    assert not (tmp_path / "themes" / "lcars").exists()
