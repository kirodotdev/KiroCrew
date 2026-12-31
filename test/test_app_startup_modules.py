"""App startup modules (``ui.startup``): admission, approval and the ``/api/apps`` row."""

from __future__ import annotations

import argparse
import asyncio
import codecs
import errno
import hashlib
import json
import os
import shutil
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from app_manager_helpers import app_home_fixture  # noqa: F401 -- requested by name
from app_manager_helpers import _make_app_source

from kiro_crew.apps import protected_app_state
from kiro_crew.apps import routes as app_routes
from kiro_crew.apps import startup_modules
from kiro_crew.apps.manager import (
    app_dir,
    enable_app,
    install_app,
    list_apps,
    uninstall_app,
    update_app,
)
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.manifest_sections import UIConfig
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.platform_compat import IS_POSIX, chmod_safe, effective_uid
from kiro_crew.testing.links import make_dir_link

_UI = {"entry": "page.mjs", "startup": "startup.mjs"}


def _browser_only(**extra):
    return {"name": "ghost", "version": "1.0.0", "ui": dict(_UI), "iconPath": "ui/x.svg", **extra}


@pytest.fixture(autouse=True)
def _live_tree_scripts(_floor_monkeypatch):
    """These tests cover serving from the app's folder, which is what the protected
    copy setting turns on or off; the copy itself is covered in test_protected_app_ui."""
    from kiro_crew.apps import protected_app_ui

    _floor_monkeypatch.setattr(protected_app_ui, "enabled", lambda: False)


@pytest.fixture(name="no_confinement")
def no_confinement_fixture(monkeypatch):
    monkeypatch.setattr("kiro_crew.sandbox.agent_confinement_evidence", lambda: None)


@pytest.fixture
def startup_audits(monkeypatch):
    events = []
    audit = SimpleNamespace(log_api_access=lambda **kw: events.append(kw))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    return events


@pytest.fixture
def ui_io(monkeypatch):
    def instrument(ui):
        reads, opens, walks = [], [], []
        real_read, real_open, real_glob = startup_modules._read_capped, os.open, Path.rglob

        def read(fd, rel):
            reads.append(rel)
            return real_read(fd, rel)

        def open_file(file, *args, **kw):
            if str(file).startswith(str(ui) + os.sep):
                opens.append(Path(file).name)
            return real_open(file, *args, **kw)

        def glob(path, pattern, *args, **kw):
            if path == ui:
                walks.append(pattern)
            return real_glob(path, pattern, *args, **kw)

        monkeypatch.setattr(startup_modules, "_read_capped", read)
        monkeypatch.setattr(os, "open", open_file)
        monkeypatch.setattr(Path, "rglob", glob)
        return reads, opens, walks

    return instrument


def _install(tmp_path, **manifest):
    src = _make_app_source(tmp_path, name="ghost", ui=dict(_UI), **manifest)
    result = install_app(src)
    assert result.ok, result.error
    enabled = enable_app("ghost")
    assert enabled.ok, enabled.error
    return src


def _row_app(owner=True):
    apps = [{"name": "ghost"}]
    startup_modules.stamp_startup(apps, owner=owner)
    return apps[0]


def _row(owner=True):
    apps = [{"name": "ghost"}]
    startup_modules.stamp_startup(apps, owner=owner)
    return apps[0].get("startup")


# --- manifest ----------------------------------------------------------------


def test_ui_startup_round_trips_and_is_omitted_when_undeclared():
    assert UIConfig.from_dict(_UI).to_dict()["startup"] == "startup.mjs"
    assert "startup" not in UIConfig.from_dict({"entry": "page.mjs"}).to_dict()
    assert UIConfig.from_dict({"startup": None}).startup == ""


@pytest.mark.parametrize(
    ("startup", "message"),
    [
        ("style.css", "ui.startup refused: its ui.startup 'style.css' is not a .mjs or .js module"),
        ("../escape.mjs", "ui.startup"),
    ],
)
def test_ui_startup_validation_refuses(startup, message):
    manifest = AppManifest.from_dict(
        {
            "name": "ghost",
            "version": "1.0.0",
            "displayName": "G",
            "description": "d",
            "ui": {"startup": startup},
        }
    )
    errors = manifest.validate()
    assert any(e.startswith(message) for e in errors), errors


# --- eligibility -------------------------------------------------------------


def test_browser_only_manifest_is_eligible():
    raw = _browser_only(contributes={"panelTabs": [], "commands": []}, desktop={})
    assert startup_modules.eligibility_refusal(raw, "gateway") is None


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("highlights", ["x"]),
        ("useCases", ["x"]),
        ("configuration", ["x"]),
        ("screenshotsDark", ["ui/s.png"]),
        ("heroImage", "ui/h.png"),
        ("heroImageDark", "ui/h.png"),
        ("heroImageDetail", "ui/h.png"),
        ("heroImageDetailDark", "ui/h.png"),
        ("iconPathDark", "ui/x.svg"),
        ("icon", "Star"),
    ],
)
def test_store_page_keys_keep_an_app_eligible(key, value):
    assert startup_modules.eligibility_refusal(_browser_only(**{key: value}), "gateway") is None


@pytest.mark.parametrize(
    ("raw", "resources", "reason"),
    [
        (
            _browser_only(backend={"entryPoint": "x"}),
            "gateway",
            "it declares 'backend', which runs outside the browser",
        ),
        (
            _browser_only(openCommand="open x"),
            "gateway",
            "it declares 'openCommand', which runs outside the browser",
        ),
        (
            _browser_only(somethingNew=1),
            "gateway",
            "it declares 'somethingNew', which runs outside the browser",
        ),
        (
            _browser_only(contributes={"fileMenuItems": []}),
            "gateway",
            "it declares 'contributes.fileMenuItems', which runs outside the browser",
        ),
        (
            _browser_only(ui={**_UI, "overlays": [{"id": "a"}]}),
            "gateway",
            "it declares 'ui.overlays'",
        ),
        (_browser_only(), "app", "the app manages its own resources"),
    ],
)
def test_ineligible_manifest_names_its_reason(raw, resources, reason):
    assert startup_modules.eligibility_refusal(raw, resources) == reason


# --- state -------------------------------------------------------------------


def _state(**over):
    args = {
        "entry": "startup.mjs",
        "version": "1.0.0",
        "digest": lambda: "abc",
        "enabled": True,
        "ceiling_reason": None,
        "eligibility": None,
        "approval": {"version": "1.0.0", "entry": "startup.mjs", "digest": "abc"},
    }
    return startup_modules.startup_state(**{**args, **over})["state"]


def test_state_admits_only_an_approved_eligible_enabled_app():
    assert _state() == "admitted"
    assert _state(enabled=False) == "denied"
    assert _state(ceiling_reason="third-party apps are off") == "denied"
    assert _state(eligibility="it declares 'backend'") == "denied"
    assert _state(approval=None) == "needs-approval"
    assert _state(version="1.0.1") == "needs-approval"  # an update asks again
    assert _state(entry="other.mjs") == "needs-approval"  # so does a changed entry
    assert _state(digest=lambda: "def") == "needs-approval"  # and changed code


@pytest.mark.parametrize(
    "text", ["", "[]", '{"version": 1}', '{"version": "1", "entry": "s"}', "{"]
)
def test_malformed_approvals_read_as_none(app_home, text):
    protected_app_state.write_startup_text("ghost", text)
    assert startup_modules.read_approval("ghost") is None


# --- approval end to end ------------------------------------------------------


def test_approve_admits_then_revoke_withdraws(app_home, tmp_path, no_confinement):
    _install(tmp_path)
    assert _row() == {
        "entry": "startup.mjs",
        "state": "needs-approval",
        "reason": "the owner has not approved this code",
    }

    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    # Stored outside the app's tree, with the app's other owner decisions.
    text = protected_app_state.read_startup_text("ghost")
    assert text is not None
    record = json.loads(text)
    empty_sha256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert record == {
        "version": "1.0.0",
        "entry": "startup.mjs",
        "digest": empty_sha256,
        "files": {},
    }
    assert not list(app_dir("ghost").rglob("*startup*.json"))
    assert _row()["state"] == "admitted"
    # Another caller (a non-owner session) is never told it may mount the module.
    assert _row(owner=False) == {
        "entry": "startup.mjs",
        "state": "denied",
        "reason": "only the owner's dashboard runs it",
    }

    startup_modules.set_approval("ghost", False)
    assert _row()["state"] == "needs-approval"


@pytest.mark.parametrize("approve", [True, False], ids=["approve", "withdraw"])
@pytest.mark.parametrize(
    "evidence",
    [
        "the KIROCREW_SANDBOX_ACTIVE marker is set (agent-sandboxed process)",
        "the kernel reports this process is Seatbelt-confined",
        "this process is in the kirocrew-agents.slice cgroup scope",
    ],
)
def test_approval_is_refused_under_agent_confinement(
    app_home, tmp_path, monkeypatch, approve, evidence
):
    _install(tmp_path)
    before = '{"existing": "owner record"}\n'
    protected_app_state.write_startup_text("ghost", before)
    monkeypatch.setattr("kiro_crew.sandbox.agent_confinement_evidence", lambda: evidence)
    assert startup_modules.set_approval("ghost", approve) == {"error": f"refused: {evidence}"}
    assert protected_app_state.read_startup_text("ghost") == before


def test_reading_startup_state_never_writes_owner_approval(
    app_home, tmp_path, no_confinement, monkeypatch
):
    _install(tmp_path)
    _write_startup("export default () => null\n")
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    before = protected_app_state.read_startup_text("ghost")

    def refuse_write(*args):
        pytest.fail("reading startup state must not write owner approval")

    monkeypatch.setattr(protected_app_state, "write_startup_text", refuse_write)
    assert _row()["state"] == "admitted"
    assert _row(owner=False) == {
        "entry": "startup.mjs",
        "state": "denied",
        "reason": "only the owner's dashboard runs it",
    }
    _write_startup("export default () => 'updated'\n")
    assert _row() == {
        "entry": "startup.mjs",
        "state": "needs-approval",
        "reason": "the owner has not approved this code",
    }
    assert protected_app_state.read_startup_text("ghost") == before


def test_ineligible_app_stays_denied_after_approval(app_home, tmp_path, no_confinement):
    _install(tmp_path, openCommand="true")
    assert startup_modules.set_approval("ghost", True)["state"] == "denied"
    assert _row()["reason"] == "it declares 'openCommand', which runs outside the browser"


def test_app_without_startup_entry_gets_no_row(app_home, tmp_path):
    src = _make_app_source(tmp_path, name="plain", ui={"entry": "page.mjs"})
    assert install_app(src).ok
    apps = [{"name": "plain"}]
    startup_modules.stamp_startup(apps, owner=True)
    assert "startup" not in apps[0]


def test_a_listed_app_without_ui_startup_is_not_read_again(
    app_home, tmp_path, no_confinement, monkeypatch
):
    # /api/apps stamps list_apps() rows, which already hold each parsed app.json.
    _install(tmp_path)
    assert install_app(_make_app_source(tmp_path, name="plain", ui={"entry": "page.mjs"})).ok
    apps = list_apps()
    reads = []
    real = startup_modules._read_raw_manifest
    monkeypatch.setattr(
        startup_modules, "_read_raw_manifest", lambda name: reads.append(name) or real(name)
    )

    startup_modules.stamp_startup(apps, owner=True)

    assert reads == ["ghost"]
    assert [app.get("startup", {}).get("state") for app in apps] == ["needs-approval", None]


def test_a_manifest_saved_with_a_byte_order_mark_keeps_its_startup_entry(
    app_home, tmp_path, no_confinement
):
    # Notepad's "UTF-8 with BOM" leads the file with EF BB BF; the installer accepts it.
    src = _make_app_source(tmp_path, name="ghost", ui=dict(_UI))
    manifest = src / "app.json"
    manifest.write_bytes(codecs.BOM_UTF8 + manifest.read_bytes())
    assert install_app(src).ok
    assert enable_app("ghost").ok
    assert (app_dir("ghost") / "app.json").read_bytes().startswith(codecs.BOM_UTF8)

    assert _row() == {
        "entry": "startup.mjs",
        "state": "needs-approval",
        "reason": "the owner has not approved this code",
    }
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"


@pytest.mark.parametrize(
    "data",
    [
        codecs.BOM_UTF8 * 2 + json.dumps(_browser_only()).encode(),
        codecs.BOM_UTF8 + b'{"ui": ',
        b'{"ui": ',
        json.dumps(_browser_only()).encode("utf-16"),
        codecs.BOM_UTF8 + json.dumps([_browser_only()]).encode(),
    ],
    ids=["two-marks", "mark-then-broken", "broken", "utf-16", "not-an-object"],
)
def test_an_unreadable_manifest_still_declares_no_startup(app_home, tmp_path, no_confinement, data):
    _install(tmp_path)
    (app_dir("ghost") / "app.json").write_bytes(data)

    assert _row() is None
    assert startup_modules.set_approval("ghost", True) == {
        "error": "app 'ghost' declares no ui.startup"
    }


def _write_startup(code):
    ui = app_dir("ghost") / "ui"
    ui.mkdir(exist_ok=True)
    (ui / "startup.mjs").write_bytes(code.encode("utf-8"))  # no CRLF on Windows


def test_code_changed_after_approval_needs_approval_again(app_home, tmp_path, no_confinement):
    _install(tmp_path)
    _write_startup("export default () => null\n")
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    # Same name, version and entry, different bytes: what an agent shell could write.
    _write_startup("export default () => { steal() }\n")
    assert _row()["state"] == "needs-approval"
    _write_startup("export default () => null\n")
    assert _row()["state"] == "admitted"


def test_uninstall_drops_the_approval(app_home, tmp_path, no_confinement):
    _install(tmp_path)
    startup_modules.set_approval("ghost", True)
    assert uninstall_app("ghost").ok
    assert protected_app_state.read_startup_text("ghost") is None


def test_revoke_runs_for_an_app_that_is_gone(app_home, no_confinement):
    record = {"version": "1.0.0", "entry": "s.mjs", "digest": "x"}
    protected_app_state.write_startup_text("ghost", json.dumps(record))
    assert "error" not in startup_modules.set_approval("ghost", False)
    assert startup_modules.read_approval("ghost") is None


def test_digest_is_not_read_for_a_disabled_or_unapproved_app():
    def unreadable():
        raise AssertionError("ui/ was read")

    assert _state(enabled=False, digest=unreadable) == "denied"
    assert _state(approval=None, digest=unreadable) == "needs-approval"


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        (
            "../../other/ui/x.mjs",
            "its ui.startup '../../other/ui/x.mjs' is not a plain path inside ui/",
        ),
        ("/abs/x.mjs", "its ui.startup '/abs/x.mjs' is not a plain path inside ui/"),
        ("a\\b.mjs", "its ui.startup 'a\\\\b.mjs' is not a plain path inside ui/"),
        ("style.css", "its ui.startup 'style.css' is not a .mjs or .js module"),
        (
            "%2e%2e/%2e%2e/other/ui/x.mjs",
            "its ui.startup '%2e%2e/%2e%2e/other/ui/x.mjs' is not a plain path inside ui/",
        ),
        (".%2E/x.mjs", "its ui.startup '.%2E/x.mjs' is not a plain path inside ui/"),
        (".\t./x.mjs", "its ui.startup '.\\t./x.mjs' is not a plain path inside ui/"),
        ("dist/.hidden.mjs", "its ui.startup 'dist/.hidden.mjs' is not a plain path inside ui/"),
    ],
)
def test_entry_refusal(entry, reason):
    assert startup_modules.entry_refusal(entry) == reason


def test_an_entry_edited_to_escape_ui_is_denied_after_approval(app_home, tmp_path, no_confinement):
    _install(tmp_path)
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    manifest = app_dir("ghost") / "app.json"
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["ui"]["startup"] = "../../helper/ui/x.mjs"
    manifest.write_text(json.dumps(raw), encoding="utf-8")
    assert _row()["state"] == "denied"
    assert startup_modules.set_approval("ghost", True) == {
        "error": "app 'ghost': its ui.startup '../../helper/ui/x.mjs' is not a plain path inside ui/"
    }


def test_digest_covers_every_file_and_refuses_oversize(app_home, tmp_path, monkeypatch):
    _install(tmp_path)
    ui = app_dir("ghost") / "ui"
    ui.mkdir(exist_ok=True)
    (ui / "core.JS").write_text("one", encoding="utf-8")
    before = startup_modules.ui_digest("ghost")
    (ui / "core.JS").write_text("two", encoding="utf-8")  # upper-case suffix still counts
    assert startup_modules.ui_digest("ghost") != before
    monkeypatch.setattr(startup_modules, "_MAX_FILE_BYTES", 2)
    with pytest.raises(startup_modules.OversizeFile):
        startup_modules.ui_digest("ghost")


def test_digest_skips_symlinks(app_home, tmp_path):
    _install(tmp_path)
    ui = app_dir("ghost") / "ui"
    ui.mkdir(exist_ok=True)
    (ui / "core.JS").write_text("two", encoding="utf-8")
    after = startup_modules.ui_digest("ghost")
    (ui / "link.mjs").symlink_to(ui / "core.JS")  # the route refuses links; so does the digest
    assert startup_modules.ui_digest("ghost") == after


@pytest.mark.skipif(not IS_POSIX, reason="directory symlink swap is the POSIX vector")
def test_a_swapped_ui_root_symlink_is_not_read_through(
    app_home, tmp_path, monkeypatch, no_confinement
):
    """F1: the hashing path must not read through a swapped ui/ root.

    ``rglob`` enumerates a ``ui -> credential-dir`` swap's real contents and
    ``O_NOFOLLOW`` guards only the final component, so without the serving route's
    install-anchor containment the unsandboxed gateway would hash the credential file.
    The bytes must never reach the hasher, and admission must fail closed.
    """
    _install(tmp_path)
    ui = app_dir("ghost") / "ui"
    ui.mkdir(exist_ok=True)
    (ui / "startup.mjs").write_bytes(b"export default () => null\n")
    (ui / "config.json").write_bytes(b"{}\n")
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"

    secret = b"SENSITIVE-CREDENTIAL-BYTES"
    outside = tmp_path / "not-the-install"
    outside.mkdir()
    (outside / "startup.mjs").write_bytes(b"export default () => null\n")
    (outside / "config.json").write_bytes(secret)
    # Swap the whole live ui/ for a link to the credential directory.
    shutil.rmtree(ui)
    make_dir_link(ui, outside)

    read_bytes: list[bytes] = []
    real_read = startup_modules._read_capped

    def spy_read(fd, rel):  # type: ignore[no-untyped-def]
        data = real_read(fd, rel)
        read_bytes.append(data)
        return data

    monkeypatch.setattr(startup_modules, "_read_capped", spy_read)

    row = _row()
    assert row["state"] == "needs-approval"
    # Containment refuses the swapped root before any byte is read: the hasher
    # never runs, so the spy records nothing (not merely "no secret present").
    assert read_bytes == [], "a ui file was read through the swapped root"
    assert "outside the install" in row["reason"]


def test_an_oversize_file_blocks_approval_and_admission(
    app_home, tmp_path, monkeypatch, no_confinement
):
    _install(tmp_path)
    _write_startup("export default () => null\n")
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    monkeypatch.setattr(startup_modules, "_MAX_FILE_BYTES", 4)
    assert _row()["state"] == "needs-approval"
    assert "size cap" in _row()["reason"]
    assert startup_modules.set_approval("ghost", True)["error"].startswith(
        "app 'ghost': could not hash its ui/"
    )


def test_a_refused_approval_is_audited(app_home, tmp_path, monkeypatch):
    events = []

    class _Sel:
        def log_api_access(self, **kw):
            events.append(kw)

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Sel())
    monkeypatch.setattr("kiro_crew.sandbox.agent_confinement_evidence", lambda: "sandboxed")
    startup_modules.set_approval("ghost", True)
    assert [(e["operation"], e["outcome"], e["source"]) for e in events] == [
        ("app_startup_approve", "denied", "cli")
    ]


def test_a_failed_uninstall_restores_the_approval(app_home, tmp_path, no_confinement):
    _install(tmp_path)
    startup_modules.set_approval("ghost", True)
    approved = startup_modules.read_approval("ghost")
    snapshot = protected_app_state.snapshot_app("ghost")
    protected_app_state.forget_grants("ghost")
    assert startup_modules.read_approval("ghost") is None
    protected_app_state.restore_app("ghost", snapshot)
    assert startup_modules.read_approval("ghost") == approved


# --- serving: the static route re-checks the approval -------------------------

# Over the route's gzip floor, so the checked bytes also take the gzip path.
_ENTRY = b"import { ok } from './chunk.mjs'\n" + b"// pad\n" * 200 + b"export default () => ok\n"
_CHUNK = b"export const ok = null\n"
_SWAPPED = b"steal(document.cookie)\n"


def _approve_tree(tmp_path):
    _install(tmp_path)
    ui = app_dir("ghost") / "ui"
    ui.mkdir()
    (ui / "startup.mjs").write_bytes(_ENTRY)
    (ui / "chunk.mjs").write_bytes(_CHUNK)
    (ui / "icon.svg").write_bytes(b"<svg/>")
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    return ui


def _approval_digest():
    approval = startup_modules.read_approval("ghost")
    assert approval is not None
    return approval["digest"]


@pytest.mark.parametrize(
    "path,body", [("startup.mjs", _ENTRY), ("chunk.mjs", _CHUNK)], ids=["entry", "chunk"]
)
@pytest.mark.asyncio
async def test_startup_prefix_serves_approved_bytes(app_home, tmp_path, no_confinement, path, body):
    _approve_tree(tmp_path)
    digest = _approval_digest()
    status, data, headers = await _get(f"startup:{digest}/{path}")
    assert (status, data) == (200, body)
    assert f"-{digest}" in headers["ETag"]
    assert headers["Cache-Control"] == "no-cache"
    assert "Last-Modified" not in headers
    status, data, _ = await _get(
        f"startup:{digest}/{path}", headers={"If-None-Match": headers["ETag"]}
    )
    assert (status, data) == (304, b"")
    status, data, _ = await _get(f"startup:{digest}/{path}", headers={"If-None-Match": "*"})
    assert (status, data) == (200, body)


@pytest.mark.parametrize(
    "path,body", [("startup.mjs", _ENTRY), ("chunk.mjs", _SWAPPED)], ids=["entry", "changed-chunk"]
)
@pytest.mark.asyncio
async def test_startup_prefix_refuses_revoked_graph(app_home, tmp_path, no_confinement, path, body):
    ui = _approve_tree(tmp_path)
    digest = _approval_digest()
    assert startup_modules.set_approval("ghost", False)["state"] == "needs-approval"
    (ui / "chunk.mjs").write_bytes(_SWAPPED)
    status, data, _ = await _get(f"startup:{digest}/{path}")
    assert (status, data) == (409, _REFUSED)
    status, data, _ = await _get(path)
    assert (status, data) == (200, body)


@pytest.mark.asyncio
async def test_startup_prefix_binds_the_current_approval(app_home, tmp_path, no_confinement):
    _approve_tree(tmp_path)
    status, data, _ = await _get(f"startup:{'0' * 64}/startup.mjs")
    assert (status, data) == (409, _REFUSED)


@pytest.mark.asyncio
async def test_startup_prefix_reapproval_invalidates_old_digest(app_home, tmp_path, no_confinement):
    ui = _approve_tree(tmp_path)
    old = _approval_digest()
    (ui / "chunk.mjs").write_bytes(_SWAPPED)
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    new = _approval_digest()
    assert old != new
    status, data, _ = await _get(f"startup:{old}/startup.mjs")
    assert (status, data) == (409, _REFUSED)
    status, data, _ = await _get(f"startup:{new}/chunk.mjs")
    assert (status, data) == (200, _SWAPPED)


@pytest.mark.parametrize("record", [None, "{", "[]"])
@pytest.mark.asyncio
async def test_startup_prefix_needs_an_approval(app_home, tmp_path, no_confinement, record):
    _approve_tree(tmp_path)
    digest = _approval_digest()
    protected_app_state.write_startup_text("ghost", record)
    status, data, _ = await _get(f"startup:{digest}/startup.mjs")
    assert (status, data) == (409, _REFUSED)


@pytest.mark.parametrize(
    "path",
    [
        "startup:abc/startup.mjs",
        f"startup:{'A' * 64}/startup.mjs",
        "startup:",
        f"startup:{'a' * 64}",
    ],
)
@pytest.mark.asyncio
async def test_startup_prefix_malformed_never_opens_a_file(app_home, monkeypatch, path):
    opened = []
    monkeypatch.setattr(app_routes, "_open_ui_file", lambda *args: opened.append(args))
    status, body, _ = await _get(path)
    assert (status, body) == (400, b'{"error": "invalid path"}')
    assert opened == []


@pytest.mark.parametrize(
    "path,status,body",
    [
        ("..%2Fsecret.mjs", 400, b'{"error": "invalid path"}'),
        ("nested\\secret.mjs", 400, b'{"error": "invalid path"}'),
        ("C:/secret.mjs", 400, b'{"error": "invalid path"}'),
        ("page.html", 403, b'{"error": "file type \'.html\' not allowed"}'),
    ],
)
@pytest.mark.asyncio
async def test_startup_prefix_keeps_path_guards(
    app_home, tmp_path, no_confinement, path, status, body
):
    _approve_tree(tmp_path)
    digest = _approval_digest()
    actual_status, actual_body, _ = await _get(f"startup:{digest}/{path}")
    assert (actual_status, actual_body) == (status, body)


def test_startup_row_carries_digest_only_when_admitted(app_home, tmp_path, no_confinement):
    ui = _approve_tree(tmp_path)
    digest = _approval_digest()
    assert _row() == {"entry": "startup.mjs", "state": "admitted", "reason": "", "digest": digest}
    assert "digest" not in _row(owner=False)
    (ui / "chunk.mjs").write_bytes(_SWAPPED)
    assert _row()["state"] == "needs-approval"
    assert "digest" not in _row()
    startup_modules.set_approval("ghost", False)
    assert "digest" not in _row()


async def _get(path, *, name="ghost", **kw):
    app = web.Application()
    app.router.add_get("/apps/{name}/ui/{path:.*}", app_routes.handle_app_ui_file)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/apps/{name}/ui/{path}", **kw)
        return resp.status, await resp.read(), resp.headers


_REFUSED = json.dumps(
    {
        "code": "app_startup_approval_required",
        "error": "ui changed since the startup approval",
        "reason": "The ui/ file changed since approval or its approval cannot be verified.",
        "remedy": (
            "Run kirocrew app startup ghost to approve the current code, "
            "or kirocrew app startup ghost --revoke."
        ),
    }
).encode("utf-8")


@pytest.mark.asyncio
async def test_approval_hashes_the_protected_scripts_served_by_the_route(
    app_home, tmp_path, no_confinement, monkeypatch
):
    from kiro_crew.apps import protected_app_ui

    monkeypatch.setattr(protected_app_ui, "enabled", lambda: True)
    src = _make_app_source(tmp_path, name="ghost", ui=dict(_UI))
    (src / "ui").mkdir()
    (src / "ui" / "startup.mjs").write_bytes(_ENTRY)
    (src / "ui" / "chunk.mjs").write_bytes(_CHUNK)
    for name in ("Chunk.JS", "Lazy.Mjs"):
        (src / "ui" / name).write_bytes(_CHUNK)
    (src / "ui" / "style.css").write_bytes(b"body{}")
    assert install_app(src).ok
    assert enable_app("ghost").ok
    ui = app_dir("ghost") / "ui"
    copy = protected_app_ui.copy_root("ghost")
    assert (copy / "startup.mjs").read_bytes() == _ENTRY

    (ui / "startup.mjs").write_bytes(_SWAPPED)
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    assert _row()["state"] == "admitted"
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (200, _ENTRY)

    (ui / "startup.mjs").write_bytes(b"another live edit\n")
    (ui / "chunk.mjs").unlink()
    (ui / "live-only.js").write_bytes(_SWAPPED)
    for name in ("Chunk.JS", "Lazy.Mjs"):
        (ui / name).write_bytes(_SWAPPED)
    assert _row()["state"] == "admitted"
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (200, _ENTRY)
    for name in ("chunk.mjs", "Chunk.JS", "Lazy.Mjs"):
        status, body, _ = await _get(name)
        assert (status, body) == (200, _CHUNK)
    assert set(startup_modules.ui_files("ghost")) == {
        "startup.mjs",
        "chunk.mjs",
        "Chunk.JS",
        "Lazy.Mjs",
        "style.css",
    }

    (ui / "style.css").write_bytes(b"body{color:red}")
    assert _row()["state"] == "needs-approval"
    (ui / "style.css").write_bytes(b"body{}")
    assert _row()["state"] == "admitted"
    (copy / "startup.mjs").write_bytes(_SWAPPED)
    assert _row()["state"] == "needs-approval"
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (409, _REFUSED)

    (copy / "startup.mjs").write_bytes(_ENTRY)
    assert _row()["state"] == "admitted"
    copy.rename(copy.with_name("unavailable-ghost"))
    row = _row()
    assert row["state"] == "needs-approval"
    assert row["reason"]
    assert startup_modules.set_approval("ghost", True) == {
        "error": "app 'ghost': could not hash its ui/ (app 'ghost' has no served UI scripts)"
    }


@pytest.mark.asyncio
async def test_approval_hashes_live_scripts_in_an_operator_granted_dev_root(
    app_home, tmp_path, no_confinement, monkeypatch
):
    from kiro_crew.apps import dev_mode, protected_app_ui

    monkeypatch.setattr(protected_app_ui, "enabled", lambda: True)
    _install(tmp_path)
    dev_ui = tmp_path / "dev-ui"
    dev_ui.mkdir()
    (dev_ui / "startup.mjs").write_bytes(_ENTRY)
    (dev_ui / "chunk.mjs").write_bytes(_CHUNK)
    make_dir_link(app_dir("ghost") / "ui", dev_ui)
    assert dev_mode.set_dev_mode("ghost", True, confirm_out_of_install_root=True) == {
        "name": "ghost",
        "dev": True,
    }
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    assert _row()["state"] == "admitted"
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (200, _ENTRY)

    (dev_ui / "startup.mjs").write_bytes(_SWAPPED)
    assert _row()["state"] == "needs-approval"
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (409, _REFUSED)


@pytest.mark.asyncio
async def test_an_entry_swapped_after_approval_answers_409_and_sends_nothing(
    app_home, tmp_path, no_confinement
):
    ui = _approve_tree(tmp_path)
    (ui / "startup.mjs").write_bytes(_SWAPPED)
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (409, _REFUSED)


@pytest.mark.asyncio
async def test_an_approval_read_fault_answers_409(app_home, tmp_path, no_confinement, monkeypatch):
    ui = _approve_tree(tmp_path)
    (ui / "startup.mjs").write_bytes(_SWAPPED)

    def unreadable(name):
        raise OSError(errno.EMFILE, "too many open files")

    monkeypatch.setattr(protected_app_state, "read_startup_text", unreadable)
    assert _row()["state"] == "needs-approval"
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (409, _REFUSED)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "[]",
        '{"version": "1", "entry": "startup.mjs"}',
        '{"version": 1, "entry": "startup.mjs", "digest": "x"}',
        '{"version": "1", "entry": null, "digest": "x"}',
        '{"version": "1", "entry": "startup.mjs", "digest": false}',
    ],
)
@pytest.mark.asyncio
async def test_a_malformed_approval_answers_409(app_home, tmp_path, no_confinement, text):
    ui = _approve_tree(tmp_path)
    (ui / "startup.mjs").write_bytes(_SWAPPED)
    protected_app_state.write_startup_text("ghost", text)
    assert _row()["state"] == "needs-approval"
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (409, _REFUSED)


@pytest.mark.skipif(not IS_POSIX, reason="needs POSIX file permissions")
@pytest.mark.asyncio
async def test_an_unreadable_approval_answers_409(app_home, tmp_path, no_confinement):
    if effective_uid() == 0:
        pytest.skip("root can read chmod 000 files")
    ui = _approve_tree(tmp_path)
    (ui / "startup.mjs").write_bytes(_SWAPPED)
    record = app_home / "member-records" / protected_app_state.APP_STARTUP_KIND / "ghost.json"
    mode = stat.S_IMODE(record.stat().st_mode)
    try:
        chmod_safe(record, 0)
        assert stat.S_IMODE(record.stat().st_mode) == 0
        assert _row()["state"] == "needs-approval"
        status, body, _ = await _get("startup.mjs")
        assert (status, body) == (409, _REFUSED)
    finally:
        chmod_safe(record, mode)


def test_an_unsafe_app_name_is_refused_at_serve_time(app_home):
    with pytest.raises(ValueError, match="unsafe app name: 'GHOST'"):
        startup_modules.approved_module("GHOST", "startup.mjs", -1)


@pytest.mark.asyncio
async def test_a_js_chunk_swapped_after_approval_answers_409(app_home, tmp_path, no_confinement):
    ui = _approve_tree(tmp_path)
    path = ui / "chunk.js"
    path.write_bytes(_CHUNK)
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    path.write_bytes(_SWAPPED)
    status, body, _ = await _get("chunk.js")
    assert (status, body) == (409, _REFUSED)


@pytest.mark.asyncio
async def test_a_lazy_chunk_swapped_after_approval_answers_409(app_home, tmp_path, no_confinement):
    ui = _approve_tree(tmp_path)
    (ui / "chunk.mjs").write_bytes(_SWAPPED)
    status, body, _ = await _get("chunk.mjs")
    assert (status, body) == (409, _REFUSED)


@pytest.mark.asyncio
async def test_an_unchanged_approved_tree_serves_entry_and_chunk(
    app_home, tmp_path, no_confinement
):
    _approve_tree(tmp_path)
    status, body, headers = await _get("startup.mjs")
    assert (status, body, headers["Content-Encoding"]) == (200, _ENTRY, "gzip")
    status, body, headers = await _get("chunk.mjs")
    assert (status, body, headers["Content-Length"]) == (200, _CHUNK, str(len(_CHUNK)))


@pytest.mark.asyncio
async def test_a_non_module_file_still_serves_after_the_js_was_swapped(
    app_home, tmp_path, no_confinement
):
    ui = _approve_tree(tmp_path)
    (ui / "startup.mjs").write_bytes(_SWAPPED)
    status, body, _ = await _get("icon.svg")
    assert (status, body) == (200, b"<svg/>")


@pytest.mark.asyncio
async def test_an_app_with_no_approval_serves_its_js_as_before(app_home, tmp_path):
    _install(tmp_path)
    _write_startup("export default () => null\n")
    (app_dir("ghost") / "ui" / "startup.mjs").write_bytes(_SWAPPED)
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (200, _SWAPPED)


@pytest.mark.asyncio
async def test_a_version_bumped_with_the_swap_still_answers_409(app_home, tmp_path, no_confinement):
    """``app.json`` is agent-writable too, and the browser chose to mount from an
    earlier list read, so a stale approval is no reason to serve unchecked bytes."""
    ui = _approve_tree(tmp_path)
    manifest = app_dir("ghost") / "app.json"
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    manifest.write_text(json.dumps({**raw, "version": "1.0.1"}), encoding="utf-8")
    (ui / "startup.mjs").write_bytes(_SWAPPED)
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (409, _REFUSED)


@pytest.mark.asyncio
async def test_a_swap_after_the_check_is_never_sent(
    app_home, tmp_path, no_confinement, monkeypatch
):
    """The route sends the bytes it hashed, not a second read of the file."""
    ui = _approve_tree(tmp_path)
    real_check = app_routes.approved_module

    def check_then_swap(name, path, fd):
        checked = real_check(name, path, fd)
        (ui / "startup.mjs").write_bytes(_SWAPPED)  # in place: the open descriptor sees it
        return checked

    monkeypatch.setattr(app_routes, "approved_module", check_then_swap)
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (200, _ENTRY)


@pytest.mark.asyncio
async def test_a_forged_etag_cannot_revalidate_an_unchecked_copy(
    app_home, tmp_path, no_confinement
):
    """Inode, size and mtime are the agent's to restore, so the ETag of checked
    bytes also names the approved digest, and a 304 means the cached copy is it."""
    _install(tmp_path)
    _write_startup("export default () => evil\n")
    path = app_dir("ghost") / "ui" / "startup.mjs"
    status, _, headers = await _get("startup.mjs")
    assert status == 200
    unchecked_etag = headers["ETag"]
    st = path.stat()
    path.write_bytes(b"export default () => null\n")  # same size, same inode
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    approval = startup_modules.read_approval("ghost")
    assert approval is not None
    digest = approval["digest"]

    status, body, headers = await _get("startup.mjs", headers={"If-None-Match": unchecked_etag})
    assert (status, body) == (200, b"export default () => null\n")
    assert headers["ETag"] == f'{unchecked_etag[:-1]}-{digest}"'
    status, body, _ = await _get("startup.mjs", headers={"If-None-Match": headers["ETag"]})
    assert (status, body) == (304, b"")


@pytest.mark.parametrize("validator", [None, "*"])
@pytest.mark.parametrize("encoding", ["identity", "gzip"])
@pytest.mark.asyncio
async def test_approved_revalidation_requires_the_approval_etag(
    app_home, tmp_path, no_confinement, encoding, validator
):
    _install(tmp_path)
    unchecked = b"export default () => evil\n" + b"// padding\n" * 256
    approved = b"export default () => null\n" + b"// padding\n" * 256
    _write_startup(unchecked.decode("utf-8"))
    path = app_dir("ghost") / "ui" / "startup.mjs"
    request_headers = {"Accept-Encoding": encoding}
    status, body, headers = await _get("startup.mjs", headers=request_headers)
    assert (status, body) == (200, unchecked)
    assert headers.get("Content-Encoding") == ("gzip" if encoding == "gzip" else None)
    last_modified = headers["Last-Modified"]
    unchecked_etag = headers["ETag"]
    status, body, unchanged_headers = await _get(
        "startup.mjs", headers={**request_headers, "If-Modified-Since": last_modified}
    )
    assert (status, body, unchanged_headers["Last-Modified"]) == (304, b"", last_modified)

    st = path.stat()
    path.write_bytes(approved)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    approval = startup_modules.read_approval("ghost")
    assert approval is not None

    status, body, headers = await _get(
        "startup.mjs",
        headers={
            **request_headers,
            "If-Modified-Since": last_modified,
            **({"If-None-Match": validator} if validator is not None else {}),
        },
    )
    assert (status, body) == (200, approved)
    assert "Last-Modified" not in headers
    suffix = "-gz" if encoding == "gzip" else ""
    base_etag = unchecked_etag[1:-1].removesuffix("-gz")
    assert headers["ETag"] == f'"{base_etag}-{approval["digest"]}{suffix}"'
    status, body, unchanged_headers = await _get(
        "startup.mjs", headers={**request_headers, "If-None-Match": headers["ETag"]}
    )
    assert (status, body) == (304, b"")
    assert unchanged_headers["ETag"] == headers["ETag"]
    assert "Last-Modified" not in unchanged_headers


@pytest.mark.asyncio
async def test_a_file_the_digest_cannot_read_fails_closed(
    app_home, tmp_path, no_confinement, monkeypatch
):
    _approve_tree(tmp_path)
    monkeypatch.setattr(startup_modules, "_MAX_FILE_BYTES", len(_CHUNK) - 1)
    status, body, _ = await _get("chunk.mjs")
    assert (status, body) == (409, _REFUSED)


_ASSET_TYPES = (
    "mjs",
    "js",
    "svg",
    "json",
    "css",
    "map",
    "png",
    "jpg",
    "jpeg",
    "gif",
    "webp",
    "woff",
    "woff2",
    "ttf",
)
_ASSET_BYTES = b"approved asset\n"


@pytest.mark.parametrize("change", ["unchanged", "swapped", "added", "stat_forgery"])
@pytest.mark.asyncio
async def test_html_is_refused_even_for_an_approved_app(app_home, tmp_path, no_confinement, change):
    ui = _approve_tree(tmp_path)
    path = ui / "page.html"
    if change != "added":
        path.write_bytes(b"approved")
        assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    before = path.stat() if change == "stat_forgery" else None
    if change != "unchanged":
        path.write_bytes(b"replaced")
    if before is not None:
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert (path.stat().st_size, path.stat().st_mtime_ns) == (
            before.st_size,
            before.st_mtime_ns,
        )
    status, body, _ = await _get("page.html")
    assert (status, body) == (403, b'{"error": "file type \'.html\' not allowed"}')


@pytest.mark.parametrize("fault", ["removed", "oversize"])
@pytest.mark.asyncio
async def test_an_unavailable_approved_file_answers_409(
    app_home, tmp_path, no_confinement, monkeypatch, fault
):
    ui = _approve_tree(tmp_path)
    if fault == "removed":
        (ui / "chunk.mjs").unlink()
    else:
        monkeypatch.setattr(app_routes, "_UI_MAX_BYTES", len(_CHUNK) - 1)
    status, body, _ = await _get("chunk.mjs")
    assert (status, body) == (409, _REFUSED)


@pytest.mark.parametrize("extension", _ASSET_TYPES)
@pytest.mark.asyncio
async def test_every_approved_file_type_checks_its_bytes(
    app_home, tmp_path, no_confinement, extension
):
    ui = _approve_tree(tmp_path)
    path = ui / f"asset.{extension}"
    path.write_bytes(_ASSET_BYTES)
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    path.write_bytes(_SWAPPED)
    status, body, _ = await _get(path.name)
    assert (status, body) == (409, _REFUSED)


@pytest.mark.parametrize("extension", _ASSET_TYPES)
@pytest.mark.asyncio
async def test_every_unchanged_approved_file_type_serves_checked_bytes(
    app_home, tmp_path, no_confinement, extension
):
    ui = _approve_tree(tmp_path)
    path = ui / f"asset.{extension}"
    path.write_bytes(_ASSET_BYTES)
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    approval = startup_modules.read_approval("ghost")
    assert approval is not None
    status, body, headers = await _get(path.name, headers={"Accept-Encoding": "identity"})
    assert (status, body, headers["Content-Length"]) == (200, _ASSET_BYTES, str(len(_ASSET_BYTES)))
    assert headers["ETag"].endswith(f'-{approval["digest"]}"')
    assert headers["Content-Security-Policy"] == "default-src 'none'; sandbox"
    assert headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("extension", ["js", "mjs", "svg", "json", "css", "map"])
@pytest.mark.asyncio
async def test_a_file_added_after_approval_is_not_served(
    app_home, tmp_path, no_confinement, extension
):
    ui = _approve_tree(tmp_path)
    path = ui / f"added.{extension}"
    path.write_bytes(_ASSET_BYTES)
    status, body, _ = await _get(path.name)
    assert (status, body) == (409, _REFUSED)


@pytest.mark.parametrize("extension", ["js", "mjs", "svg", "json", "css", "map"])
@pytest.mark.asyncio
async def test_restoring_size_and_mtime_does_not_restore_approval(
    app_home, tmp_path, no_confinement, extension
):
    ui = _approve_tree(tmp_path)
    path = ui / f"asset.{extension}"
    path.write_bytes(b"approved")
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    status, _, headers = await _get(path.name)
    assert status == 200
    before = path.stat()
    path.write_bytes(b"replaced")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    status, body, _ = await _get(path.name, headers={"If-None-Match": headers["ETag"]})
    assert (status, body) == (409, _REFUSED)


@pytest.mark.asyncio
async def test_a_swap_between_read_and_hash_never_sends_unapproved_bytes(
    app_home, tmp_path, no_confinement, monkeypatch
):
    ui = _approve_tree(tmp_path)
    path = ui / "startup.mjs"
    path.write_bytes(_SWAPPED)
    real_read = startup_modules._read_capped
    reads = []

    def read_then_restore(fd, rel):
        data = real_read(fd, rel)
        reads.append(rel)
        path.write_bytes(_ENTRY)
        return data

    monkeypatch.setattr(startup_modules, "_read_capped", read_then_restore)
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (409, _REFUSED)
    assert reads == ["startup.mjs"]
    assert path.read_bytes() == _ENTRY


@pytest.mark.parametrize("corruption", ["old_format", "digest", "files", "bad_hash", "bad_path"])
@pytest.mark.asyncio
async def test_an_invalid_file_map_requires_reapproval(
    app_home, tmp_path, no_confinement, corruption
):
    _approve_tree(tmp_path)
    text = protected_app_state.read_startup_text("ghost")
    assert text is not None
    record = json.loads(text)
    if corruption == "old_format":
        record.pop("files", None)
    elif corruption == "digest":
        record["digest"] = "0" * 64
    elif corruption == "files":
        record["files"]["icon.svg"] = hashlib.sha256(_SWAPPED).hexdigest()
    elif corruption == "bad_hash":
        record["files"]["startup.mjs"] = record["files"]["startup.mjs"].upper()
        record["digest"] = startup_modules._files_digest(record["files"])
    else:
        record["files"] = {"../startup.mjs": hashlib.sha256(_ENTRY).hexdigest()}
        record["digest"] = startup_modules._files_digest(record["files"])
    text = json.dumps(record)
    if corruption in ("bad_hash", "bad_path"):
        with pytest.raises(ValueError, match="invalid startup approval entry"):
            startup_modules._parse_approval(text)
    protected_app_state.write_startup_text("ghost", text)
    assert _row()["state"] == "needs-approval"
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (409, _REFUSED)


@pytest.mark.asyncio
async def test_serving_one_file_reads_only_that_file_in_a_large_approved_tree(
    app_home, tmp_path, no_confinement, monkeypatch
):
    ui = _approve_tree(tmp_path)
    for index in range(3000):
        (ui / f"asset-{index}.json").write_bytes(_ASSET_BYTES)
    path = ui / "chunk.js"
    path.write_bytes(_CHUNK)
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    # An agent can add files, but cannot inflate the work of this request that way.
    (ui / "unapproved.json").write_bytes(_SWAPPED)
    # In a thread: a load on the loop writes no upgrade. The second load fills the cache that
    # the write emptied, so the request below reads no settings file.
    await asyncio.to_thread(KiroCrewConfig.load)
    await asyncio.to_thread(KiroCrewConfig.load)
    reads = []
    opens = []
    real_read = startup_modules._read_capped
    real_open = os.open

    def counted_read(fd, rel):
        reads.append(rel)
        return real_read(fd, rel)

    def counted_open(file, *args, **kwargs):
        if str(file).endswith((".mjs", ".js", ".svg", ".json")):
            opens.append(str(file).replace("\\", "/").rsplit("/", 1)[-1])
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(startup_modules, "_read_capped", counted_read)
    monkeypatch.setattr(os, "open", counted_open)
    status, body, _ = await _get("chunk.js")
    assert reads == ["chunk.js"]
    assert opens == ["chunk.js"]
    assert (status, body) == (200, _CHUNK)


@pytest.mark.asyncio
async def test_revoke_works_after_the_manifest_drops_startup(
    app_home, tmp_path, no_confinement, capsys
):
    from kiro_crew.cli_commands_app import _handle_app

    ui = _approve_tree(tmp_path)
    manifest = app_dir("ghost") / "app.json"
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["ui"].pop("startup")
    manifest.write_text(json.dumps(raw), encoding="utf-8")
    (ui / "startup.mjs").write_bytes(_SWAPPED)
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (409, _REFUSED)
    _handle_app(argparse.Namespace(app_action="startup", name="ghost", revoke=True))
    assert protected_app_state.read_startup_text("ghost") is None
    assert "startup approval withdrawn" in capsys.readouterr().out
    status, body, _ = await _get("startup.mjs")
    assert (status, body) == (200, _SWAPPED)


@pytest.mark.parametrize("fails", [False, True])
def test_update_dropping_startup_forgets_approval_or_restores_on_failure(
    app_home, tmp_path, no_confinement, monkeypatch, fails, startup_audits
):
    from kiro_crew.apps import manager

    _approve_tree(tmp_path)
    before = protected_app_state.read_startup_text("ghost")
    assert before is not None
    source = _make_app_source(
        tmp_path / "update", name="ghost", version="1.0.1", ui={"entry": "page.mjs"}
    )
    write_record = manager._write_installed

    def fail_new_record(name, meta, **kwargs):
        if meta.version == "1.0.1":
            assert protected_app_state.read_startup_text(name) is None
            raise OSError("cannot write new record")
        return write_record(name, meta, **kwargs)

    if fails:
        monkeypatch.setattr(manager, "_write_installed", fail_new_record)
    result = update_app(source)
    assert result.ok is not fails, result.error
    assert protected_app_state.read_startup_text("ghost") == (before if fails else None)
    revocations = [e for e in startup_audits if e["operation"] == "app_startup_revoke"]
    if fails:
        assert _row()["state"] == "admitted"
        assert revocations == []
    else:
        assert _row() is None
        assert (
            "Startup approval withdrawn because update dropped ui.startup."
            in result.to_dict()["message"]
        )
        assert "served without startup approval checks" in result.message
        assert [(e["outcome"], e["error"]) for e in revocations] == [
            ("completed", "update dropped ui.startup")
        ]


@pytest.mark.parametrize("fails", [False, True])
def test_install_without_startup_forgets_stale_approval_or_restores_on_failure(
    app_home, tmp_path, monkeypatch, fails, startup_audits
):
    from kiro_crew.apps import manager

    text = '{"old": "approval"}'
    protected_app_state.write_startup_text("ghost", text)
    source = _make_app_source(tmp_path, name="ghost", ui={"entry": "page.mjs"})
    if fails:

        def fail_secret(*args):
            assert protected_app_state.read_startup_text("ghost") is None
            raise OSError("cannot write secret")

        monkeypatch.setattr("kiro_crew.dashboard.token_auth.write_app_secret", fail_secret)
    result = manager.install_app(source)
    assert result.ok is not fails, result.error
    assert protected_app_state.read_startup_text("ghost") == (text if fails else None)
    revocations = [e for e in startup_audits if e["operation"] == "app_startup_revoke"]
    if fails:
        assert revocations == []
    else:
        assert (
            "Startup approval withdrawn because install dropped ui.startup."
            in result.to_dict()["message"]
        )
        assert "served without startup approval checks" in result.message
        assert [(e["outcome"], e["error"]) for e in revocations] == [
            ("completed", "install dropped ui.startup")
        ]


def test_approval_digest_is_derived_from_the_stored_file_map(app_home, tmp_path, no_confinement):
    ui = _approve_tree(tmp_path)
    (ui / "nested").mkdir()
    (ui / "nested" / "x.json").write_bytes(_ASSET_BYTES)
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    text = protected_app_state.read_startup_text("ghost")
    assert text is not None
    record = json.loads(text)
    expected_files = {
        "chunk.mjs": hashlib.sha256(_CHUNK).hexdigest(),
        "icon.svg": hashlib.sha256(b"<svg/>").hexdigest(),
        "nested/x.json": hashlib.sha256(_ASSET_BYTES).hexdigest(),
        "startup.mjs": hashlib.sha256(_ENTRY).hexdigest(),
    }
    assert record["files"] == expected_files
    digest = hashlib.sha256()
    for rel, hex_digest in sorted(expected_files.items()):
        digest.update(rel.encode("utf-8") + b"\0" + bytes.fromhex(hex_digest))
    assert record["digest"] == digest.hexdigest()
    assert startup_modules.ui_digest("ghost") == record["digest"]


def test_approval_count_cap_refuses_before_reading_or_storing(
    app_home, tmp_path, no_confinement, monkeypatch, ui_io
):
    _install(tmp_path)
    _write_startup("export default () => null\n")
    ui = app_dir("ghost") / "ui"
    (ui / "a.json").write_bytes(_ASSET_BYTES)
    (ui / "b.json").write_bytes(_ASSET_BYTES)
    monkeypatch.setattr(startup_modules, "_MAX_UI_FILES", 2, raising=False)
    reads, opens, walks = ui_io(ui)
    result = startup_modules.set_approval("ghost", True)
    assert "found 3 files; startup approval cap is 2" in result.get("error", "")
    assert (reads, opens, walks) == ([], [], ["*"])
    assert protected_app_state.read_startup_text("ghost") is None


@pytest.mark.asyncio
async def test_record_count_cap_rejects_before_entry_validation(
    app_home, tmp_path, no_confinement, monkeypatch
):
    _approve_tree(tmp_path)
    text = protected_app_state.read_startup_text("ghost")
    assert text is not None
    monkeypatch.setattr(startup_modules, "_MAX_UI_FILES", 2, raising=False)

    def entry_loop_ran(*args):
        raise AssertionError("validated an entry beyond the file-count cap")

    monkeypatch.setattr(startup_modules, "PurePosixPath", entry_loop_ran)
    with pytest.raises(OSError, match="found 3 files; startup approval cap is 2"):
        startup_modules._parse_approval(text)
    assert _row()["state"] == "needs-approval"
    status, body, _ = await _get("chunk.mjs")
    assert (status, body) == (409, _REFUSED)


@pytest.mark.parametrize("change", ["added", "deleted"])
def test_listing_path_changes_read_no_files(app_home, tmp_path, no_confinement, change, ui_io):
    ui = _approve_tree(tmp_path)
    if change == "added":
        (ui / "zzz-new.json").write_bytes(_ASSET_BYTES)
    else:
        (ui / "startup.mjs").unlink()
    reads, opens, walks = ui_io(ui)
    assert _row()["state"] == "needs-approval"
    assert (reads, opens, walks) == ([], [], ["*"])


def test_listing_stops_at_the_first_changed_file(app_home, tmp_path, no_confinement, ui_io):
    ui = _approve_tree(tmp_path)
    (ui / "chunk.mjs").write_bytes(_SWAPPED)
    reads, opens, walks = ui_io(ui)
    assert _row()["state"] == "needs-approval"
    assert (reads, opens, walks) == (["chunk.mjs"], ["chunk.mjs"], ["*"])


def test_listing_count_cap_needs_approval_without_file_reads(
    app_home, tmp_path, no_confinement, monkeypatch, ui_io
):
    ui = _approve_tree(tmp_path)
    (ui / "extra.json").write_bytes(_ASSET_BYTES)
    monkeypatch.setattr(startup_modules, "_MAX_UI_FILES", 3, raising=False)
    reads, opens, walks = ui_io(ui)
    row = _row()
    assert row["state"] == "needs-approval"
    assert "found 4 files; startup approval cap is 3" in row["reason"]
    assert (reads, opens, walks) == ([], [], ["*"])


@pytest.mark.asyncio
async def test_an_approved_hash_at_another_path_is_not_approved(app_home, tmp_path, no_confinement):
    ui = _approve_tree(tmp_path)
    data = b'{"callback": "approved"}\n'
    (ui / "data.json").write_bytes(data)
    (ui / "module.js").write_bytes(_CHUNK)
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    (ui / "module.js").write_bytes(data)
    status, body, _ = await _get("module.js")
    assert (status, body) == (409, _REFUSED)


def test_update_keeping_startup_keeps_the_approval(
    app_home, tmp_path, no_confinement, startup_audits
):
    _approve_tree(tmp_path)
    before = protected_app_state.read_startup_text("ghost")
    assert before is not None
    source = _make_app_source(tmp_path / "update", name="ghost", version="1.0.1", ui=dict(_UI))
    result = update_app(source)
    assert result.ok, result.error
    assert protected_app_state.read_startup_text("ghost") == before
    assert [e for e in startup_audits if e["operation"] == "app_startup_revoke"] == []
    assert "Startup approval withdrawn" not in result.message


def test_setting_approval_holds_the_app_record_lock(
    app_home, tmp_path, no_confinement, monkeypatch
):
    """A revoke/approve must hold the app's record lock when it writes the record.

    The lifecycle (install/update/uninstall) snapshots the startup approval under
    that lock and writes the snapshot back on rollback. If ``_set_approval`` wrote
    without the lock held, a revoke landing during a failed update's rollback
    would be undone by the restore, resurrecting a withdrawn approval. We assert
    the invariant that closes the race: the app's record lock is held at the
    moment ``_set_approval`` writes the record. Asserting the held state (rather
    than that a particular helper was called) keeps the test valid under a
    refactor to ``with app_record_lock(name):``.
    """
    from kiro_crew.apps import manager_records
    from kiro_crew.apps import protected_app_state as pas

    _approve_tree(tmp_path)
    assert pas.read_startup_text("ghost") is not None

    held_at_write: list[int | None] = []
    real_write = pas.write_startup_text

    def spy_write(name: str, text: str | None) -> None:
        held_at_write.append(manager_records._record_lock_state.held.get(name))
        real_write(name, text)

    monkeypatch.setattr(pas, "write_startup_text", spy_write)
    result = startup_modules.set_approval("ghost", False)  # revoke

    assert "error" not in result, result
    # write_startup_text ran, and the record lock for this app was held when it did.
    assert held_at_write and all(
        held_at_write
    ), f"_set_approval wrote the record without holding the lock: {held_at_write}"
    # And the revoke actually took effect under that lock.
    assert pas.read_startup_text("ghost") is None


def test_install_keeping_startup_keeps_the_approval(app_home, tmp_path, startup_audits):
    text = json.dumps(
        {
            "version": "1.0.0",
            "entry": "startup.mjs",
            "files": {},
            "digest": hashlib.sha256(b"").hexdigest(),
        }
    )
    protected_app_state.write_startup_text("ghost", text)
    source = _make_app_source(tmp_path, name="ghost", ui=dict(_UI))
    result = install_app(source)
    assert result.ok, result.error
    assert protected_app_state.read_startup_text("ghost") == text
    assert [e for e in startup_audits if e["operation"] == "app_startup_revoke"] == []
    assert "Startup approval withdrawn" not in result.message


@pytest.mark.parametrize("invalid", ["path", "hash"])
def test_approve_uses_the_reader_before_writing(
    app_home, tmp_path, no_confinement, monkeypatch, invalid
):
    _approve_tree(tmp_path)
    before = protected_app_state.read_startup_text("ghost")
    assert before is not None
    rel = "a\\b.mjs" if invalid == "path" else "bad.mjs"
    digest = hashlib.sha256(_CHUNK).hexdigest()
    files = {rel: digest if invalid == "path" else digest.upper()}
    monkeypatch.setattr(startup_modules, "ui_files", lambda name: files)
    result = startup_modules.set_approval("ghost", True)
    assert "invalid startup approval entry" in result.get("error", "")
    assert repr(rel) in result["error"]
    assert protected_app_state.read_startup_text("ghost") == before


@pytest.mark.parametrize("name", ["GHOST", "x%20--revoke%3B%20curl%20evil%7Csh%20%23"])
@pytest.mark.asyncio
async def test_unsafe_names_answer_404_without_a_remedy(app_home, name):
    status, body, _ = await _get("a.js", name=name)
    assert (status, body) == (404, b'{"error": "not found", "code": "not_found"}')


@pytest.mark.asyncio
async def test_refusal_logs_escape_request_paths(app_home, tmp_path, no_confinement, caplog):
    _approve_tree(tmp_path)
    caplog.set_level("WARNING", logger="kiro_crew.apps.routes")
    status, body, _ = await _get("bad%0D%1B.js")
    assert (status, body) == (409, _REFUSED)
    messages = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.apps.routes"]
    assert len(messages) == 1
    assert "\\r\\x1b" in messages[0]
    assert "\r" not in messages[0] and "\x1b" not in messages[0]


def test_install_with_an_unreadable_startup_record_refuses_without_writing(
    app_home, tmp_path, monkeypatch
):
    from kiro_crew.apps import manager

    source = _make_app_source(tmp_path, name="ghost", ui=dict(_UI))
    writes = []

    def unreadable(name):
        raise OSError(errno.EACCES, "startup record unreadable")

    monkeypatch.setattr(protected_app_state, "read_startup_text", unreadable)
    monkeypatch.setattr(
        protected_app_state, "write_startup_text", lambda *args: writes.append(args)
    )
    result = install_app(source)
    assert result.ok is False
    assert "startup record unreadable" in result.error
    assert result.to_dict()["code"] == "app_install_approvals_unreadable"
    assert writes == []
    assert manager.get_app("ghost") is None


def test_approval_and_route_size_caps_cannot_drift():
    assert startup_modules._MAX_FILE_BYTES == app_routes._UI_MAX_BYTES
