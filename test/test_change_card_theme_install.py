"""The ``theme.install`` change card: an agent proposes, the owner's press installs.

The catalog half is pure: params are checked with the installer's own rules, the
preview shows the pack, its validator result, what it replaces and the current
theme, and the apply plan is the dashboard's own Install Theme route. The
end-to-end half runs the REAL card routes, the REAL card hook and the REAL
install handler over a temporary themes directory: the agent's own direct
install is refused, nothing is installed until the owner's browser sends the
card's step, and a ``.zip`` path installs through the same code an upload uses.
"""

from __future__ import annotations

import asyncio
import json
import os
import zipfile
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
from conftest import make_dir_link, requires_symlinks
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
        ({"source": {"type": "local"}}, "invalid_param"),
        ({"source": {"type": "local", "path": ""}}, "invalid_param"),
        ({"source": {"type": "local", "path": "/tmp/x"}, "select": "yes"}, "invalid_param"),
        ({"source": {"type": "local", "path": "/tmp/x"}, "extra": 1}, "unknown_param"),
        ({"source": {"type": "github", "url": "http://github.com/a/b"}}, "invalid_param"),
        ({"source": {"type": "github", "url": "https://gitlab.com/a/b"}}, "invalid_param"),
        (
            {"source": {"type": "github", "url": "https://user:pw@github.com/a/b"}},
            "invalid_param",
        ),
        (
            {"source": {"type": "github", "url": "https://github.com/a/b?x=1"}},
            "invalid_param",
        ),
        ({"source": {"type": "zip", "path": "/tmp/pack.zip", "url": "x"}}, "unknown_param"),
    ],
)
def test_bad_params_are_refused(params, code):
    with pytest.raises(catalog.CardCatalogError) as exc:
        catalog.validate_params(KIND, params)
    assert exc.value.code == code


def test_the_kind_is_listed_for_list_change_kinds():
    listed = {k["id"]: k for k in catalog.list_kinds()}
    assert KIND in listed
    assert listed[KIND]["editable"] == ["select"]
    assert "source" in listed[KIND]["params_schema"]["properties"]


def test_params_keep_the_source_exactly_as_given():
    p = catalog.validate_params(
        KIND,
        {
            "source": {"type": "github", "url": "https://github.com/leozhad/KiroCrew"},
            "select": True,
        },
    )
    assert p == {
        "source": {"type": "github", "url": "https://github.com/leozhad/KiroCrew"},
        "select": True,
    }
    # Default-off: an omitted select is false in the stored params.
    assert (
        catalog.validate_params(KIND, {"source": {"type": "local", "path": "/p"}})["select"]
        is False
    )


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
        "replaces": True,
        "diff": {
            "added": ["topbar/dark.html"],
            "changed": ["theme.json"],
            "removed": [],
            "added_count": 1,
            "changed_count": 1,
            "removed_count": 0,
        },
        "selected_theme": "custom-matrix",
        "selected_theme_label": "Matrix",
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
    assert rows["Installed"]["after"] == "replaces this pack"
    assert rows["File changes"]["after"] == "1 added, 1 changed"
    assert rows["Current theme"]["after"] == "Matrix (unchanged)"
    assert rows["Level 2 contents"]["after"] == "overlay or top-bar HTML"
    assert preview["apply"] == [
        {
            "method": "POST",
            "path": "/api/themes/install",
            "body": {"source": {"type": "local", "path": "/packs/lcars"}},
        }
    ]
    assert preview["undo_unavailable_reason"] == catalog.UNDO_NO_IDENTITY_CHECK


def test_a_level_zero_pack_is_normal_risk_and_select_is_opt_in():
    p = catalog.validate_params(
        KIND,
        {"source": {"type": "github", "url": "https://github.com/o/r"}, "select": True},
    )
    preview = catalog.build_preview(
        KIND, p, {}, _context(level=0, level2=[], replaces=False, diff=None)
    )
    assert preview["risk"] == "normal"
    rows = {row["label"]: row for row in preview["changes"]}
    assert rows["Installed"]["after"] == "new install"
    assert rows["Current theme"]["after"] == "Matrix → LCARS"
    assert "File changes" not in rows
    assert preview["apply"][0]["body"] == {
        "source": {"type": "github", "url": "https://github.com/o/r"}
    }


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
    preview = catalog.build_preview(KIND, p, {}, _context(level2=level2, diff=None))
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
    root.mkdir()
    monkeypatch.setattr(theme_handlers, "_themes_dir", lambda: root)
    monkeypatch.setattr(theme_handlers, "_installed_theme_dir", lambda slug: root / slug)
    return root


def test_read_context_validates_the_pack_and_reads_the_selected_theme(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src", name="Leo Test Pack")
    state = MagicMock()
    slot = _ChatSlot(SLOT)
    slot.color_theme = "custom-matrix"
    state.get_slot.return_value = slot

    ctx = asyncio.run(
        readers.read_context(
            KIND,
            {"source": {"type": "local", "path": str(src)}, "select": False},
            {},
            state=state,
            app=None,
            slot_key=SLOT,
        )
    )
    assert ctx["name"] == "Leo Test Pack"
    assert ctx["slug"] == "lcars"
    assert ctx["level"] == 0
    assert ctx["variables"] == {"dark": 3, "light": 3}
    assert ctx["files"] == 2
    assert ctx["bytes"] > 0
    assert ctx["replaces"] is False
    assert ctx["destination_slug"] == "lcars"
    assert ctx["destination_digest"] == "absent"
    assert ctx["selected_theme"] == "custom-matrix"
    assert ctx["selected_theme_label"] == "matrix"


@pytest.mark.parametrize(
    "unsafe_slug",
    ["//attacker.example/share", "../outside", "nested/name", "..\\outside"],
)
def test_selected_theme_unsafe_slug_never_opens_a_path(tmp_path, monkeypatch, unsafe_slug):
    _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src", name="Safe Pack")
    state = MagicMock()
    slot = _ChatSlot(SLOT)
    slot.color_theme = f"custom-{unsafe_slug}"
    state.get_slot.return_value = slot

    def fail_reader(*_args):
        raise AssertionError("unsafe selected theme reached the filesystem reader")

    monkeypatch.setattr(theme_handlers, "_selected_theme_json", fail_reader)
    ctx = asyncio.run(
        readers.read_context(
            KIND,
            {"source": {"type": "local", "path": str(src)}, "select": False},
            {},
            state=state,
            app=None,
            slot_key=SLOT,
        )
    )

    assert ctx["selected_theme_label"] == ""
    preview = catalog.build_preview(
        KIND,
        {"source": {"type": "local", "path": str(src)}, "select": False},
        {},
        ctx,
    )
    rows = {row["label"]: row for row in preview["changes"]}
    assert rows["Current theme"]["after"] == "built-in default (unchanged)"


def test_selected_theme_label_reads_the_manifest_then_the_editor_file(tmp_path, monkeypatch):
    root = _isolate_themes(tmp_path, monkeypatch)
    (root / "matrix").mkdir()
    (root / "matrix" / "theme.json").write_text(json.dumps({"name": "Matrix Pack"}), "utf-8")
    (root / "lcars.json").write_text(json.dumps({"name": "LCARS Editor"}), "utf-8")

    assert theme_handlers.selected_theme_label("custom-matrix") == "Matrix Pack"
    assert theme_handlers.selected_theme_label("custom-lcars") == "LCARS Editor"


@requires_symlinks
def test_selected_theme_label_never_follows_a_linked_theme_file(tmp_path, monkeypatch):
    """A selected theme's manifest an agent swapped for a link is never read through."""
    root = _isolate_themes(tmp_path, monkeypatch)
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"name": "Outside"}), "utf-8")
    (root / "matrix").mkdir()
    (root / "matrix" / "theme.json").symlink_to(outside)
    (root / "matrix.json").symlink_to(outside)

    assert theme_handlers.selected_theme_label("custom-matrix") == "matrix"


def test_selected_theme_label_reads_no_manifest_over_its_cap(tmp_path, monkeypatch):
    root = _isolate_themes(tmp_path, monkeypatch)
    (root / "matrix").mkdir()
    pad = "x" * (theme_handlers._THEME_FILE_CAPS["manifest"] + 1)
    (root / "matrix" / "theme.json").write_text(json.dumps({"name": "Big", "pad": pad}), "utf-8")

    assert theme_handlers.selected_theme_label("custom-matrix") == "matrix"


def test_read_context_refuses_an_invalid_pack(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)
    bad = tmp_path / "bad"
    bad.mkdir()
    _write(bad / "theme.json", {"name": "Bad", "level": 0, "formatVersion": 1})
    with pytest.raises(catalog.CardCatalogError) as exc:
        asyncio.run(
            readers.read_context(
                KIND,
                {"source": {"type": "local", "path": str(bad)}, "select": False},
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
                {"source": {"type": "local", "path": str(bad)}, "select": False},
                {},
                state=None,
                app=None,
            )
        )

    assert exc.value.code == "invalid_theme"
    assert credential not in exc.value.message
    assert "[REDACTED: credential]" in exc.value.message


def test_preview_reports_a_reinstall_diff_and_installs_nothing(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src", name="LCARS")
    theme, err, status = theme_handlers._do_install("local", {"path": str(src)})
    assert (err, status) == (None, 200)

    # Change one file and add another, then dry-run the same pack over it.
    _write(
        src / "variables.json",
        {
            "dark": {**_VALID_VARS["dark"], "--accent-fg": "#ffffff"},
            "light": _VALID_VARS["light"],
        },
    )
    (src / "readme.md").write_text("new notes", encoding="utf-8")
    ctx = theme_handlers.preview_theme_install({"type": "local", "path": str(src)})
    assert ctx["replaces"] is True
    assert ctx["diff"]["added"] == ["readme.md"]
    assert ctx["diff"]["changed"] == ["variables.json"]
    assert ctx["diff"]["removed"] == []
    # The dry run wrote nothing: the installed pack is still the original.
    assert sorted(p.name for p in (themes_root / "lcars").iterdir()) == [
        "theme.json",
        "variables.json",
    ]


def test_replacement_preview_refuses_a_hardlinked_installed_file(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    installed = _make_theme(tmp_path / "installed", name="Installed")
    rename_with_retry(installed, themes_root / "lcars")
    installed = themes_root / "lcars"
    secret = tmp_path / "credential.txt"
    secret.write_text("protected bytes", encoding="utf-8")
    try:
        os.link(secret, installed / "planted.bin")
    except (AttributeError, OSError) as exc:
        pytest.skip(f"hard links unavailable here: {exc}")
    src = _make_theme(tmp_path / "src", name="Replacement")

    assert theme_handlers.preview_theme_install({"type": "local", "path": str(src)}) == {
        "error": "theme snapshot cannot read file: planted.bin"
    }


def test_preview_refuses_an_oversized_installed_file_and_settings_still_replaces_it(
    tmp_path, monkeypatch
):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    installed = _make_theme(themes_root / "lcars", name="Installed")
    oversized = installed / "planted.bin"
    with oversized.open("wb") as stream:
        stream.seek(max(theme_handlers._THEME_FILE_CAPS.values()) + 1)
        stream.write(b"\0")
    src = _make_theme(tmp_path / "src", name="Replacement")
    original_read_bytes = Path.read_bytes

    def _guarded_read_bytes(path):
        if path == oversized:
            raise AssertionError("preview tried to materialize the oversized destination file")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", _guarded_read_bytes)
    preview = theme_handlers.preview_theme_install({"type": "local", "path": str(src)})
    assert "per-file limit" in preview["error"]
    assert oversized.stat().st_size > max(theme_handlers._THEME_FILE_CAPS.values())

    # An install no card sent binds no destination digest, so it never reads the
    # old pack's files: a Settings reinstall still repairs the malformed pack.
    theme, error, status = theme_handlers._do_install("local", {"path": str(src)})
    assert (error, status) == (None, 200)
    assert theme is not None and theme["slug"] == "lcars"
    assert not oversized.exists()
    assert (themes_root / "lcars" / "theme.json").is_file()


def test_a_destination_snapshot_refuses_more_entries_than_a_pack_may_hold(tmp_path):
    from kiro_crew.dashboard.theme_install_snapshot import _theme_tree_digests
    from kiro_crew.dashboard.theme_validate import _THEME_ENTRIES_BY_LEVEL

    cap = max(_THEME_ENTRIES_BY_LEVEL.values())
    tree = tmp_path / "installed"
    tree.mkdir()
    for i in range(cap):
        (tree / f"f{i}").touch()
    assert len(_theme_tree_digests(tree)) == cap
    (tree / "one-more").touch()
    with pytest.raises(ValueError, match=f"more than {cap} entries"):
        _theme_tree_digests(tree)


def test_install_locks_are_a_fixed_pool_and_a_shared_lock_is_taken_once():
    from contextlib import ExitStack

    pool = theme_handlers._THEME_INSTALL_LOCKS
    locks = {id(theme_handlers._theme_install_lock(f"pack-{i}")) for i in range(1000)}
    assert theme_handlers._THEME_INSTALL_LOCKS is pool
    assert locks <= {id(lock) for lock in pool}
    assert theme_handlers._theme_install_lock("lcars") is theme_handlers._theme_install_lock(
        "lcars"
    )

    # Two slugs on one lock (the legacy "custom" and another): holding both takes
    # it once instead of blocking on itself.
    index = theme_handlers._theme_install_lock_index("custom")
    other = next(
        f"pack-{i}"
        for i in range(10_000)
        if theme_handlers._theme_install_lock_index(f"pack-{i}") == index
    )
    with ExitStack() as stack:
        theme_handlers._enter_theme_install_locks(stack, ("custom", other))
        assert theme_handlers._theme_install_lock("custom").locked()
    assert not theme_handlers._theme_install_lock("custom").locked()


def test_zip_source_validates_like_an_upload(tmp_path, monkeypatch):
    _isolate_themes(tmp_path, monkeypatch)
    src = _make_theme(tmp_path / "src", name="Zip Pack")
    archive = tmp_path / "pack.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for entry in src.rglob("*"):
            zf.write(entry, entry.relative_to(src).as_posix())
    ctx = theme_handlers.preview_theme_install({"type": "zip", "path": str(archive)})
    assert ctx["name"] == "Zip Pack"
    assert ctx["slug"] == "lcars"

    not_zip = tmp_path / "pack.txt"
    not_zip.write_text("nope", encoding="utf-8")
    assert theme_handlers.preview_theme_install({"type": "zip", "path": str(not_zip)}) == {
        "error": "theme archive must be a .zip file"
    }
    assert theme_handlers.preview_theme_install(
        {"type": "zip", "path": str(tmp_path / "missing.zip")}
    ) == {"error": f"not a file: {tmp_path / 'missing.zip'}"}


def test_zip_inside_its_destination_is_refused_and_preserved(tmp_path, monkeypatch):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    source = _make_theme(tmp_path / "source")
    archive = themes_root / "lcars" / "update.zip"
    archive.parent.mkdir(parents=True)
    with zipfile.ZipFile(archive, "w") as bundle:
        for entry in source.rglob("*"):
            bundle.write(entry, entry.relative_to(source).as_posix())

    preview = theme_handlers.preview_theme_install({"type": "zip", "path": str(archive)})
    theme, err, status, code = theme_handlers._do_install_zip_path(str(archive))

    assert "inside the install destination" in preview["error"]
    assert (theme, status, code) == (None, 400, None)
    assert err == preview["error"]
    assert archive.is_file(), "install deleted its source archive"
    assert sorted(path.name for path in archive.parent.iterdir()) == ["update.zip"]
    assert not list(themes_root.glob(".install-staging-*"))
    assert not list(themes_root.glob(".lcars.old-*"))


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
    archive = tmp_path / "pack.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.write(src / "theme.json", "theme.json")
    assert theme_handlers.preview_theme_install({"type": "zip", "path": str(archive)}) == {
        "error": "local path is not an allowed location"
    }
    assert theme_handlers.preview_theme_install({"type": "ftp", "path": "/x"}) == {
        "error": "source.type must be 'local', 'github' or 'zip'"
    }
    assert theme_handlers.preview_theme_install(
        {"type": "github", "url": "https://evil.example/a/b"}
    ) == {"error": "only https github.com URLs are allowed"}


@pytest.mark.parametrize(
    ("source", "error"),
    [
        ({"type": "local", "path": "~missing-user/pack"}, "not a directory: ~missing-user/pack"),
        ({"type": "zip", "path": "~missing-user/pack.zip"}, "not a file: ~missing-user/pack.zip"),
    ],
    ids=["local", "zip"],
)
def test_preview_refuses_an_unresolved_home_shorthand(tmp_path, monkeypatch, source, error):
    _isolate_themes(tmp_path, monkeypatch)

    def _unknown_user(_path):
        raise RuntimeError("unknown user")

    monkeypatch.setattr(Path, "expanduser", _unknown_user)

    assert theme_handlers.preview_theme_install(source) == {"error": error}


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


def test_a_proposal_cannot_tick_select_for_the_owner(tmp_path, monkeypatch):
    src = _make_theme(tmp_path / "src", name="Card Pack")
    state = _State()

    async def go(c):
        source = {"type": "local", "path": str(src)}
        r = await _propose(c, {"source": source, "select": True})
        assert r.status == 200, await r.text()
        card = await r.json()
        assert card["params"]["select"] is False
        rows = {row["label"]: row for row in card["changes"]}
        assert rows["Current theme"]["after"] == "matrix (unchanged)"

        # The owner's own edit of the card is what turns it on.
        r = await c.post(
            f"/api/cards/{card['id']}/preview",
            json={"revision": card["revision"], "params": {"source": source, "select": True}},
            headers=OWNER,
        )
        assert r.status == 200, await r.text()
        assert (await r.json())["params"]["select"] is True

    _run(state, go, monkeypatch, tmp_path)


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
        assert card["params"]["select"] is False
        rows = {row["label"]: row for row in card["changes"]}
        assert rows["Theme"]["after"] == "Card Pack (lcars)"
        assert rows["Current theme"]["after"] == "matrix (unchanged)"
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


def test_zip_path_card_installs_through_the_upload_code(tmp_path, monkeypatch):
    src = _make_theme(tmp_path / "src", name="Zip Card Pack")
    archive = tmp_path / "pack.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for entry in src.rglob("*"):
            zf.write(entry, entry.relative_to(src).as_posix())
    state = _State()

    async def go(c):
        r = await _propose(c, {"source": {"type": "zip", "path": str(archive)}})
        assert r.status == 200, await r.text()
        card = await r.json()
        r = await c.post(
            card["plan"]["apply"][0]["path"],
            json=card["plan"]["apply"][0]["body"],
            headers=_step(card),
        )
        assert r.status == 200, await r.text()
        assert (await r.json())["slug"] == "lcars"
        assert (tmp_path / "themes" / "lcars" / "variables.json").is_file()

    _run(state, go, monkeypatch, tmp_path)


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


# URLs ``urlparse`` itself rejects with ``ValueError``: an unclosed bracketed
# host, and a netloc whose NFKC form gains a delimiter (a fullwidth ``#``).
_UNPARSEABLE_GITHUB_URLS = [
    "https://[github.com/o/r",
    "https://github.com\uff03@evil.example/o/r",
    "https://github.com/o/r\ud800",
]


@pytest.mark.parametrize("url", _UNPARSEABLE_GITHUB_URLS)
def test_an_unparseable_github_url_is_a_refusal_not_a_server_error(tmp_path, monkeypatch, url):
    state = _State()
    source = {"source": {"type": "github", "url": url}}
    spawned: list[Any] = []
    monkeypatch.setattr(theme_handlers, "sandboxed_spawn_argv", spawned.append)

    async def go(c):
        # The agent's proposal names the fault, so it can correct the URL.
        r = await _propose(c, source)
        assert r.status == 400, await r.text()
        assert await r.json() == {
            "error": "only https github.com URLs are allowed",
            "code": "invalid_param",
        }
        # Install Theme refuses the same text the same way, before any clone.
        r = await c.post("/api/themes/install", json=source, headers=OWNER)
        assert r.status == 400, await r.text()
        assert await r.json() == {"error": "only https github.com URLs are allowed"}

    _run(state, go, monkeypatch, tmp_path)
    assert state._change_card_store.pending(None) == []
    assert spawned == []
    assert theme_handlers.preview_theme_install(source["source"]) == {
        "error": "only https github.com URLs are allowed"
    }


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
        # The changed source is still a pack the installer accepts, so the
        # refusal below is the identity check and not the validator.
        changed = theme_handlers.preview_theme_install({"type": "local", "path": str(src)})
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


def test_destination_changed_after_preview_is_refused_and_preserved(tmp_path, monkeypatch):
    source_a = _make_theme(tmp_path / "source-a", name="Card Pack A")
    source_b = _make_theme(tmp_path / "source-b", name="Settings Pack B")
    _change_content(source_b)
    state = _State()

    async def go(c):
        card = await (
            await _propose(c, {"source": {"type": "local", "path": str(source_a)}})
        ).json()

        # Settings installs a different same-slug pack after the card preview.
        installed = await c.post(
            "/api/themes/install",
            json={"source": {"type": "local", "path": str(source_b)}},
            headers=OWNER,
        )
        assert installed.status == 200, await installed.text()
        destination_before_press = _tree(tmp_path / "themes" / "lcars")

        pressed = await c.post(
            card["plan"]["apply"][0]["path"],
            json=card["plan"]["apply"][0]["body"],
            headers=_step(card),
        )
        assert pressed.status == 409, await pressed.text()
        assert (await pressed.json())["code"] == "changed_since_preview"
        assert _tree(tmp_path / "themes" / "lcars") == destination_before_press
        manifest = json.loads(
            (tmp_path / "themes" / "lcars" / "theme.json").read_text(encoding="utf-8")
        )
        assert manifest["name"] == "Settings Pack B"

    _run(state, go, monkeypatch, tmp_path)


def test_legacy_destination_preview_replaces_and_press_installs_there(tmp_path, monkeypatch):
    themes = _isolate_themes(tmp_path, monkeypatch)
    _legacy_pack(themes / "custom")
    source = _legacy_pack(tmp_path / "source", accent="#00aa00")

    previewed = theme_handlers.preview_theme_install({"type": "local", "path": str(source)})

    assert previewed["slug"].startswith("custom-")
    assert previewed["destination_slug"] == "custom"
    assert previewed["replaces"] is True
    assert previewed["diff"]["changed"] == ["variables.json"]
    theme, err, status = theme_handlers._do_install("local", {"path": str(source)}, previewed)
    assert (err, status) == (None, 200)
    assert theme is not None and theme["slug"] == "custom"
    assert not (themes / previewed["slug"]).exists()
    installed = json.loads((themes / "custom" / "variables.json").read_text("utf-8"))
    assert installed["dark"]["--accent"] == "#00aa00"


def test_legacy_destination_changed_after_preview_is_refused(tmp_path, monkeypatch):
    themes = _isolate_themes(tmp_path, monkeypatch)
    _legacy_pack(themes / "custom")
    source_a = _legacy_pack(tmp_path / "source-a", accent="#00aa00")
    source_b = _legacy_pack(tmp_path / "source-b", accent="#ff0000")
    previewed = theme_handlers.preview_theme_install({"type": "local", "path": str(source_a)})
    assert previewed["destination_slug"] == "custom"

    installed, err, status = theme_handlers._do_install("local", {"path": str(source_b)})
    assert (err, status) == (None, 200)
    assert installed is not None and installed["slug"] == "custom"
    destination_before_press = _tree(themes / "custom")

    theme, err, status = theme_handlers._do_install("local", {"path": str(source_a)}, previewed)
    assert (theme, err, status) == (
        None,
        theme_handlers._THEME_CHANGED_SINCE_PREVIEW,
        409,
    )
    assert _tree(themes / "custom") == destination_before_press


def test_legacy_reinstall_card_names_the_slug_it_installed_under(tmp_path, monkeypatch):
    source = _legacy_pack(tmp_path / "source", accent="#00aa00")
    state = _State()

    async def go(c):
        _legacy_pack(tmp_path / "themes" / "custom")
        r = await _propose(c, {"source": {"type": "local", "path": str(source)}})
        assert r.status == 200, await r.text()
        card = await r.json()
        rows = {row["label"]: row for row in card["changes"]}
        assert rows["Theme"]["after"] == "主题 (custom)"

        r = await c.post(
            card["plan"]["apply"][0]["path"],
            json=card["plan"]["apply"][0]["body"],
            headers=_step(card),
        )
        assert r.status == 200, await r.text()
        assert (await r.json())["slug"] == "custom"

        store = state._change_card_store
        stored = store.get(card["id"])
        # The source snapshot's own slug is hashed, and no theme is installed under it.
        source_slug = stored["context"]["slug"]
        assert source_slug.startswith("custom-")
        assert not (tmp_path / "themes" / source_slug).exists()
        assert stored["result"]["summary"] == "Done: installed theme “主题” (custom, L0)"
        heard = store.take_unreported(stored["slot_key"])
        assert [h["summary"] for h in heard] == ["Done: installed theme “主题” (custom, L0)"]

    _run(state, go, monkeypatch, tmp_path)


def test_a_new_preview_binds_the_press_to_the_changed_pack(tmp_path, monkeypatch):
    src = _make_theme(tmp_path / "src", name="Card Pack")
    state = _State()

    async def go(c):
        params = {"source": {"type": "local", "path": str(src)}, "select": False}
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


def test_a_zip_rewritten_after_the_preview_is_refused(tmp_path, monkeypatch):
    src = _make_theme(tmp_path / "src", name="Zip Card Pack")
    archive = tmp_path / "pack.zip"

    def pack() -> None:
        with zipfile.ZipFile(archive, "w") as zf:
            for entry in src.rglob("*"):
                zf.write(entry, entry.relative_to(src).as_posix())

    pack()
    state = _State()

    async def go(c):
        r = await _propose(c, {"source": {"type": "zip", "path": str(archive)}})
        assert r.status == 200, await r.text()
        card = await r.json()
        _raise_level(src)
        pack()
        r = await c.post(
            card["plan"]["apply"][0]["path"],
            json=card["plan"]["apply"][0]["body"],
            headers=_step(card),
        )
        assert r.status == 409, await r.text()
        assert (await r.json())["code"] == "changed_since_preview"
        assert list((tmp_path / "themes").iterdir()) == []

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

    # A record with no digest, or one field off, matches no staged pack.
    for expect in (
        {},
        {k: v for k, v in previewed.items() if k != "digest"},
        {k: v for k, v in previewed.items() if k not in ("destination_slug", "destination_digest")},
        {**previewed, "level": 2},
        {**previewed, "slug": "other"},
        {**previewed, "digest": "0" * 64},
        {**previewed, "destination_slug": "other"},
        {**previewed, "destination_digest": "0" * 64},
    ):
        theme, err, status = theme_handlers._do_install("local", {"path": str(src)}, expect)
        assert (theme, status) == (None, 409)
        assert err == theme_handlers._THEME_CHANGED_SINCE_PREVIEW
        assert list(themes_root.iterdir()) == []

    theme, err, status = theme_handlers._do_install("local", {"path": str(src)}, previewed)
    assert (err, status) == (None, 200)
    assert theme is not None and theme["slug"] == "lcars"
    assert _tree(themes_root / "lcars") == _tree(src)


# ── the preview refuses what the press would refuse ──
#
# Preview and install ask one helper, ``_promotion_refusal``, under the same
# destination locks. Each case below is a refusal that helper makes: the preview
# answers it as an error, so no card is built, and the install answers the same
# words with its own status.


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


def _installed_pack_holds_a_link(themes_root: Path, tmp_path: Path) -> Path:
    installed = themes_root / "lcars"
    rename_with_retry(_make_theme(themes_root), installed)
    (installed / "link.json").symlink_to(installed / "theme.json")
    return _make_theme(tmp_path / "src")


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
            "source is inside the install destination 'lcars'"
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
        pytest.param(
            _installed_pack_holds_a_link,
            "theme snapshot contains a linked file at: link.json",
            None,
            id="unreadable-destination",
            marks=requires_symlinks,
        ),
    ],
)
def test_the_preview_refuses_what_the_install_refuses(
    tmp_path, monkeypatch, arrange, message, status
):
    themes_root = _isolate_themes(tmp_path, monkeypatch)
    source = {"type": "local", "path": str(arrange(themes_root, tmp_path))}
    before = _tree(tmp_path)

    assert theme_handlers.preview_theme_install(source) == {"error": message}
    if status is None:
        # Only a card binds the destination's digest, so an install no card sent
        # never reads the old pack and replaces it.
        theme, error, got = theme_handlers._do_install("local", source)
        assert (error, got) == (None, 200) and theme is not None
        assert not (themes_root / "lcars" / "link.json").exists()
        return
    assert theme_handlers._do_install("local", source) == (None, message, status)
    assert _tree(tmp_path) == before
    assert not list(themes_root.glob(".*")), "a refused install left residue"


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
