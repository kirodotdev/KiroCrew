"""``contributes.releaseNotes``: the read, the host's seen state, the routes, the lifecycle.

Apps are installed for real into the per-test ``KIROCREW_HOME`` (``app_home``), so the
listing, the rows and the install/uninstall steps run the code the gateway runs.
"""

from __future__ import annotations

import itertools
import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from app_manager_helpers import app_home_fixture  # noqa: F401 -- requested by name
from app_manager_helpers import _make_app_source
from sandbox_governance_mask_helpers import _no_host_ssh_probe  # noqa: F401
from sandbox_governance_mask_helpers import _POSIX_ONLY

from kiro_crew import hooks, sandbox, sandbox_plan, security
from kiro_crew.apps import release_notes, release_notes_read, release_notes_routes
from kiro_crew.apps import release_notes_state as state
from kiro_crew.apps.release_notes_parse import MAX_FILE_BYTES, section_hash
from kiro_crew.dashboard.handlers import source_providers
from kiro_crew.testing.wait import default_timeout

APP = "notes-app"
CHANGELOG = "## 1.1.0\n- second\n\n## 1.0.0\n- first\n"


_sources = itertools.count()


def _install(
    tmp_path: Path,
    name: str = APP,
    *,
    file: str = "CHANGELOG.md",
    text: str = CHANGELOG,
    version: str = "1.0.0",
    **extra: Any,
) -> Path:
    from kiro_crew.apps.manager import app_dir, enable_app, install_app

    src = _make_app_source(
        tmp_path / f"src-{next(_sources)}",
        name=name,
        version=version,
        contributes={"releaseNotes": {"file": file}},
        **extra,
    )
    target = src / file
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    result = install_app(src)
    assert result.ok, result.error
    enabled = enable_app(name)
    assert enabled.ok, enabled.error
    return app_dir(name)


def _notes(name: str = APP) -> Path:
    from kiro_crew.apps.manager import app_dir

    return app_dir(name) / "CHANGELOG.md"


def _write(path: Path, text: str, mtime_ns: int) -> None:
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(mtime_ns, mtime_ns))


# ── the read ─────────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("app_home")
class TestTheRead:
    def test_a_link_inside_the_app_root_is_read(self, tmp_path: Path) -> None:
        root = _install(tmp_path)
        (root / "docs").mkdir()
        (root / "docs" / "notes.md").write_text("## In tree\nx\n", encoding="utf-8")
        _notes().unlink()
        _notes().symlink_to(root / "docs" / "notes.md")
        sections = release_notes_read.read_sections(APP, "CHANGELOG.md")
        assert [s.key for s in sections or []] == ["In tree"]

    def test_a_link_leaving_the_app_root_reads_as_no_notes(self, tmp_path: Path) -> None:
        _install(tmp_path)
        outside = tmp_path / "outside.md"
        outside.write_text("## Secret\nx\n", encoding="utf-8")
        _notes().unlink()
        _notes().symlink_to(outside)
        assert release_notes_read.read_sections(APP, "CHANGELOG.md") is None

    def test_a_linked_parent_under_data_leaving_the_root_reads_as_no_notes(
        self, tmp_path: Path
    ) -> None:
        root = _install(tmp_path, file="data/CHANGELOG.md")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "CHANGELOG.md").write_text("## Secret\nx\n", encoding="utf-8")
        (root / "data" / "notes").symlink_to(elsewhere)
        assert release_notes_read.read_sections(APP, "data/notes/CHANGELOG.md") is None

    def test_a_refused_candidate_is_not_resolved_or_statted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.apps import manager

        root = _install(tmp_path)
        resolved_root = os.path.realpath(root)
        candidate = os.path.join(resolved_root, "CHANGELOG.md")
        notes = str(_notes())
        screened: list[str] = []

        def refuse(path: str) -> None:
            screened.append(path)
            return None

        # Spies that record and pass through: ``os`` is process-wide, so a raising
        # stand-in would also fail any other thread of the worker that stats a file.
        touched: list[str] = []
        real_realpath, real_stat = os.path.realpath, os.stat

        def realpath_spy(path: Any, *args: Any, **kwargs: Any) -> str:
            touched.append(os.fspath(path))
            return real_realpath(path, *args, **kwargs)

        def stat_spy(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
            touched.append(os.fspath(path))
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(manager, "app_dir", lambda _name: root)
        monkeypatch.setattr(hooks, "validate_file_path", refuse)
        monkeypatch.setattr(release_notes_read.os.path, "realpath", realpath_spy)
        monkeypatch.setattr(release_notes_read.os, "stat", stat_spy)

        assert release_notes_read.read_sections(APP, "CHANGELOG.md") is None
        assert screened == [candidate]
        assert candidate not in touched and notes not in touched

    def test_a_hardlinked_file_reads_as_no_notes(self, tmp_path: Path) -> None:
        _install(tmp_path)
        os.link(_notes(), tmp_path / "second-name.md")
        assert release_notes_read.read_sections(APP, "CHANGELOG.md") is None

    def test_a_directory_or_a_missing_file_reads_as_no_notes(self, tmp_path: Path) -> None:
        _install(tmp_path)
        _notes().unlink()
        assert release_notes_read.read_sections(APP, "CHANGELOG.md") is None
        _notes().mkdir()
        assert release_notes_read.read_sections(APP, "CHANGELOG.md") is None

    def test_a_file_over_the_byte_cap_returns_only_the_whole_sections(self, tmp_path: Path) -> None:
        _install(tmp_path)
        whole = "## Kept\nshort\n"
        cut = "## Cut\n" + "y" * MAX_FILE_BYTES + "\n"
        _notes().write_text(whole + cut, encoding="utf-8")
        sections = release_notes_read.read_sections(APP, "CHANGELOG.md")
        assert [s.key for s in sections or []] == ["Kept"]

    def test_a_changed_file_is_read_again(self, tmp_path: Path) -> None:
        _install(tmp_path)
        _write(_notes(), "## One\nx\n", 1_000_000_000)
        assert [s.key for s in release_notes_read.read_sections(APP, "CHANGELOG.md") or []] == [
            "One"
        ]
        _write(_notes(), "## Two\nxx\n", 2_000_000_000)
        assert [s.key for s in release_notes_read.read_sections(APP, "CHANGELOG.md") or []] == [
            "Two"
        ]


# ── the host's seen state ────────────────────────────────────────────────────


@pytest.mark.usefixtures("app_home")
class TestTheSeenState:
    def test_an_empty_document_reads_as_no_entries(self) -> None:
        state.state_path().parent.mkdir(parents=True, exist_ok=True)
        state.state_path().write_text("{}", encoding="utf-8")
        assert state.read_all() == {}

    def test_a_write_over_an_empty_document_succeeds(self) -> None:
        state.state_path().parent.mkdir(parents=True, exist_ok=True)
        state.state_path().write_text("{}", encoding="utf-8")
        assert state.baseline(APP, ["a"]).baselined

    @pytest.mark.parametrize(
        "content",
        ['{"version": 1, "apps": {"x": ', '{"version": 2, "apps": {}}', "[1, 2]"],
    )
    def test_a_rewrite_never_replaces_a_record_it_cannot_read(self, content: str) -> None:
        # Display reads take it as empty; a rewrite refuses, so the owner's record is
        # never published over with an empty one.
        state.state_path().parent.mkdir(parents=True, exist_ok=True)
        state.state_path().write_text(content, encoding="utf-8")
        assert state.read_all() == {}
        for write in (
            lambda: state.baseline(APP, ["a"]),
            lambda: state.mark_seen(APP, ["a"], None),
            lambda: state.set_muted(APP, True, None),
            lambda: state.forget(APP),
        ):
            with pytest.raises(state.StateUnreadable):
                write()
        # An install's reset leaves it alone and lets the install go on: display
        # reads already take the record as holding no apps.
        state.reset_introduced(APP)
        assert state.state_path().read_text(encoding="utf-8") == content

    def test_a_failed_open_abandons_the_rewrite(self, monkeypatch) -> None:
        state.baseline(APP, ["a"])
        before = state.state_path().read_text(encoding="utf-8")
        real_read_text = Path.read_text

        def refuse(path: Path, *args: Any, **kwargs: Any) -> str:
            if path == state.state_path():
                raise PermissionError(13, "denied")
            return real_read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", refuse)
        with pytest.raises(PermissionError):
            state.mark_seen(APP, ["b"], None)
        monkeypatch.setattr(Path, "read_text", real_read_text)
        assert state.state_path().read_text(encoding="utf-8") == before

    def test_the_record_holds_hashes_never_keys(self) -> None:
        state.baseline(APP, ["1.0.0 secret heading"])
        text = state.state_path().read_text(encoding="utf-8")
        assert "secret heading" not in text
        assert section_hash("1.0.0 secret heading") in text

    def test_a_second_baseline_changes_nothing(self) -> None:
        state.baseline(APP, ["1.0.0"])
        state.baseline(APP, ["1.0.0", "1.1.0"])
        assert state.read_app(APP).seen == {section_hash("1.0.0")}

    def test_concurrent_baselines_record_one_baseline(self) -> None:
        barrier = threading.Barrier(2, timeout=default_timeout())
        errors: list[BaseException] = []

        def post(keys: list[str]) -> None:
            try:
                barrier.wait()
                state.baseline(APP, keys)
            except BaseException as exc:  # pragma: no cover - reported below
                errors.append(exc)

        threads = [threading.Thread(target=post, args=(k,)) for k in (["a"], ["b"])]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=default_timeout())
        assert not errors and not any(t.is_alive() for t in threads)
        assert state.read_app(APP).seen in ({section_hash("a")}, {section_hash("b")})

    def test_a_seen_post_prunes_to_the_current_sections_and_introduces(self) -> None:
        state.baseline(APP, ["old", "kept"])
        assert not state.read_app(APP).introduced
        entry = state.mark_seen(APP, ["new"], ["kept", "new"])
        assert entry.seen == {section_hash("kept"), section_hash("new")}
        assert entry.introduced

    def test_a_seen_post_with_no_keys_does_not_introduce(self) -> None:
        state.baseline(APP, ["a"])
        assert not state.mark_seen(APP, [], ["a"]).introduced

    def test_a_mute_introduces(self) -> None:
        entry = state.set_muted(APP, True, None)
        assert entry.muted and entry.introduced and not entry.baselined

    def test_reset_and_forget(self) -> None:
        state.reset_introduced(APP)
        assert not state.state_path().exists()
        state.mark_seen(APP, ["a"], None)
        state.reset_introduced(APP)
        assert state.read_app(APP) == state.AppNotesState(seen=frozenset({section_hash("a")}))
        state.forget(APP)
        assert state.read_app(APP) is None


# ── the listing ──────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("app_home")
class TestTheListing:
    def test_first_sight_is_pending_and_the_read_writes_nothing(self, tmp_path: Path) -> None:
        _install(tmp_path)
        assert release_notes.unseen_listing() == {"apps": [], "baselinePending": [APP]}
        assert not state.state_path().exists()

    def test_a_section_added_after_the_baseline_shows_alone(self, tmp_path: Path) -> None:
        _install(tmp_path)
        state.baseline(APP, ["1.1.0", "1.0.0"])
        _notes().write_text("## 1.2.0\n- third\n\n" + CHANGELOG, encoding="utf-8")
        (part,) = release_notes.unseen_listing()["apps"]
        assert part["name"] == APP and part["displayName"] == "Test App"
        assert part["sections"] == [{"key": "1.2.0", "title": "1.2.0", "body": "- third"}]
        assert part["omittedKeys"] == [] and part["introduced"] is False

    def test_more_than_ten_unseen_shows_the_ten_newest_and_omits_the_rest(
        self, tmp_path: Path
    ) -> None:
        _install(tmp_path, text="## base\nx\n")
        state.baseline(APP, ["base"])
        _notes().write_text("".join(f"## r{i}\nb\n" for i in range(14, 0, -1)) + "## base\nx\n")
        (part,) = release_notes.unseen_listing()["apps"]
        assert [s["key"] for s in part["sections"]] == [f"r{i}" for i in range(14, 4, -1)]
        assert part["omittedKeys"] == ["r4", "r3", "r2", "r1"]
        state.mark_seen(APP, [s["key"] for s in part["sections"]] + part["omittedKeys"], None)
        assert release_notes.unseen_listing()["apps"] == []

    def test_a_disabled_or_muted_app_is_not_read(self, tmp_path: Path, monkeypatch) -> None:
        from kiro_crew.apps.manager import disable_app, enable_app

        _install(tmp_path)
        state.baseline(APP, [])
        assert disable_app(APP).ok
        reads: list[str] = []
        real_read = release_notes_read.read_sections

        def spy(name: str, rel_file: str) -> object:
            reads.append(name)
            return real_read(name, rel_file)

        monkeypatch.setattr(release_notes_read, "read_sections", spy)
        assert release_notes.unseen_listing() == {"apps": [], "baselinePending": []}
        assert reads == [] and state.read_app(APP) is not None
        assert enable_app(APP).ok
        assert release_notes.unseen_listing()["apps"] and reads == [APP]
        state.set_muted(APP, True, None)
        assert release_notes.unseen_listing()["apps"] == []

    def test_three_apps_per_dialog_by_install_name_and_pending_does_not_count(
        self, tmp_path: Path
    ) -> None:
        for name in ("e-app", "d-app", "c-app", "b-app"):
            _install(tmp_path, name=name)
            state.baseline(name, [])
        _install(tmp_path, name="a-app")
        listing = release_notes.unseen_listing()
        assert [p["name"] for p in listing["apps"]] == ["b-app", "c-app", "d-app"]
        assert listing["baselinePending"] == ["a-app"]

    def test_a_missing_file_is_neither_shown_nor_pending(self, tmp_path: Path) -> None:
        _install(tmp_path)
        _notes().unlink()
        assert release_notes.unseen_listing() == {"apps": [], "baselinePending": []}


# ── the routes ───────────────────────────────────────────────────────────────


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    written: list[dict[str, Any]] = []

    class _Sel:
        def log_api_access(self, **row: Any) -> None:
            written.append(dict(row))

    monkeypatch.setattr(release_notes_routes, "sel", lambda: _Sel())
    monkeypatch.setattr(
        source_providers,
        "is_owner_dashboard_request",
        lambda request: request.get("owner_for_test") is True,
    )
    return written


def _routes_app(identity: str) -> web.Application:
    @web.middleware
    async def auth(request: web.Request, handler: Any) -> web.StreamResponse:
        if identity == "app":
            request["app"] = APP
        elif identity == "internal":
            request["internal_auth"] = True
        elif identity == "owner":
            request["owner_for_test"] = True
            request["user"] = "owner"
        return await handler(request)

    app = web.Application(middlewares=[auth])
    release_notes_routes.register_release_notes_routes(app)
    return app


async def _call(identity: str, method: str, path: str, body: Any = None) -> tuple[int, Any]:
    async with TestClient(TestServer(_routes_app(identity))) as client:
        resp = await client.request(method, path, json=body)
        return resp.status, await resp.json()


_LIST = "/api/release-notes/apps"
_SEEN = f"/api/release-notes/apps/{APP}/seen"
_MUTE = f"/api/release-notes/apps/{APP}/mute"
_STATE = f"/api/release-notes/apps/{APP}"


@pytest.mark.asyncio
@pytest.mark.usefixtures("app_home")
@pytest.mark.parametrize(
    ("identity", "code"),
    [
        ("app", "app_token_forbidden"),
        ("internal", "dashboard_session_required"),
        ("other-dashboard", "owner_only"),
    ],
)
async def test_only_the_owners_dashboard_reaches_any_route(
    identity: str, code: str, rows: list[dict[str, Any]], tmp_path: Path
) -> None:
    _install(tmp_path)
    for method, path, body in (
        ("GET", _LIST, None),
        ("GET", _STATE, None),
        ("POST", _SEEN, {"baseline": True}),
        ("POST", _MUTE, {"muted": True}),
    ):
        status, answer = await _call(identity, method, path, body)
        assert (status, answer.get("code")) == (403, code), path
    assert not state.state_path().exists()
    if identity != "other-dashboard":
        assert [(r["operation"], r["outcome"]) for r in rows] == [
            ("apps.release_notes.read", "denied"),
            ("apps.release_notes.read_state", "denied"),
            ("apps.release_notes.mark_seen", "denied"),
            ("apps.release_notes.mute", "denied"),
        ]


@pytest.mark.asyncio
@pytest.mark.usefixtures("app_home")
async def test_an_app_granted_the_path_by_its_api_patterns_is_still_refused(
    rows: list[dict[str, Any]], tmp_path: Path
) -> None:
    _install(tmp_path, permissions={"api": ["/api/release-notes/*"]})
    status, answer = await _call("app", "POST", _SEEN, {"keys": ["1.0.0"]})
    assert (status, answer["code"]) == (403, "app_token_forbidden")


@pytest.mark.asyncio
@pytest.mark.usefixtures("app_home")
async def test_the_owners_flow_baselines_shows_marks_seen_and_mutes(
    rows: list[dict[str, Any]], tmp_path: Path
) -> None:
    _install(tmp_path)
    assert await _call("owner", "GET", _LIST) == (200, {"apps": [], "baselinePending": [APP]})
    assert await _call("owner", "POST", _SEEN, {"baseline": True}) == (
        200,
        {"baselined": True, "introduced": False, "muted": False},
    )
    _notes().write_text("## 1.2.0\n- third\n\n" + CHANGELOG, encoding="utf-8")
    status, listing = await _call("owner", "GET", _LIST)
    assert status == 200 and [s["key"] for s in listing["apps"][0]["sections"]] == ["1.2.0"]
    assert listing["apps"][0]["introduced"] is False
    status, entry = await _call("owner", "POST", _SEEN, {"keys": ["1.2.0"]})
    assert (status, entry["introduced"]) == (200, True)
    assert await _call("owner", "GET", _LIST) == (200, {"apps": [], "baselinePending": []})
    status, entry = await _call("owner", "POST", _MUTE, {"muted": True})
    assert (status, entry["muted"]) == (200, True)
    assert await _call("owner", "GET", _STATE) == (
        200,
        {"declared": True, "baselined": True, "introduced": True, "muted": True},
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("app_home")
@pytest.mark.parametrize(
    ("path", "body"),
    [
        (_SEEN, {"baseline": False}),
        (_SEEN, {"keys": "1.0.0"}),
        (_SEEN, {"keys": [""]}),
        (_SEEN, {"keys": ["a"] * 201}),
        # Within the key rules but past the body cap.
        (_SEEN, {"keys": ["k" * 1000] * 200}),
        (_SEEN, {"keys": [], "baseline": True}),
        (_SEEN, ["1.0.0"]),
        (_MUTE, {"muted": "yes"}),
        (_MUTE, {}),
    ],
)
async def test_a_malformed_body_is_refused_and_writes_nothing(
    path: str, body: Any, rows: list[dict[str, Any]], tmp_path: Path
) -> None:
    _install(tmp_path)
    status, answer = await _call("owner", "POST", path, body)
    assert (status, answer["code"]) == (400, "bad_request")
    assert not state.state_path().exists()


@pytest.mark.asyncio
@pytest.mark.usefixtures("app_home")
async def test_an_app_that_declares_nothing_or_is_not_installed_is_404(
    rows: list[dict[str, Any]], tmp_path: Path
) -> None:
    from kiro_crew.apps.manager import install_app

    assert install_app(_make_app_source(tmp_path, name=APP)).ok
    status, answer = await _call("owner", "POST", _MUTE, {"muted": True})
    assert (status, answer["code"]) == (404, "release_notes_not_declared")
    status, answer = await _call(
        "owner", "POST", "/api/release-notes/apps/nope/mute", {"muted": True}
    )
    assert status == 404
    assert not state.state_path().exists()


# ── rows ─────────────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("app_home")
def test_an_installed_row_carries_the_host_field(tmp_path: Path) -> None:
    from kiro_crew.apps.manager import get_app, install_app, list_apps

    _install(tmp_path)
    assert install_app(_make_app_source(tmp_path / "plain", name="plain-app")).ok
    assert get_app(APP)["releaseNotes"] == {"declared": True}
    # The owner's switch never reaches a row: the app's own token can read its row.
    state.set_muted(APP, True, None)
    listed = {row["name"]: row for row in list_apps()}
    assert listed[APP]["releaseNotes"] == {"declared": True}
    assert get_app(APP)["releaseNotes"] == {"declared": True}
    assert "releaseNotes" not in listed["plain-app"]
    assert "releaseNotes" not in get_app(APP)["manifest"].get("contributes", {})


def test_a_registry_row_carries_declared_from_its_untrusted_manifest() -> None:
    from kiro_crew.apps.registry_pipeline.manifests import _merge_manifest

    entry = {"name": APP, "repo": "https://github.com/o/r"}
    declares = {"contributes": {"releaseNotes": {"file": "CHANGELOG.md"}}}
    assert _merge_manifest(entry, declares)["releaseNotes"] == {"declared": True}
    assert "releaseNotes" not in _merge_manifest(entry, {})
    malformed = {"contributes": {"releaseNotes": {"file": "x.txt"}}}
    assert "releaseNotes" not in _merge_manifest(entry, malformed)


# ── the lifecycle ────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("app_home")
class TestTheLifecycle:
    def test_an_uninstall_that_keeps_data_keeps_the_entry_and_a_reinstall_shows_new_notes(
        self, tmp_path: Path
    ) -> None:
        from kiro_crew.apps.manager import uninstall_app

        _install(tmp_path)
        state.baseline(APP, ["1.1.0", "1.0.0"])
        state.mark_seen(APP, ["1.1.0"], None)
        assert state.read_app(APP).introduced
        assert uninstall_app(APP).ok
        assert state.read_app(APP) is not None
        _install(tmp_path, version="1.2.0", text="## 1.2.0\n- third\n\n" + CHANGELOG)
        listing = release_notes.unseen_listing()
        assert listing["baselinePending"] == []
        (part,) = listing["apps"]
        assert [s["key"] for s in part["sections"]] == ["1.2.0"]
        assert part["introduced"] is False

    def test_a_purge_removes_the_entry_and_a_reinstall_is_a_first_sight(
        self, tmp_path: Path
    ) -> None:
        from kiro_crew.apps.manager import uninstall_app

        _install(tmp_path)
        state.baseline(APP, ["1.1.0", "1.0.0"])
        assert uninstall_app(APP, keep_data=False).ok
        assert state.read_app(APP) is None
        _install(tmp_path, version="1.2.0", text="## 1.2.0\nx\n" + CHANGELOG)
        assert release_notes.unseen_listing() == {"apps": [], "baselinePending": [APP]}

    def test_an_install_over_a_record_that_does_not_parse_goes_on(self, tmp_path: Path) -> None:
        state.state_path().parent.mkdir(parents=True, exist_ok=True)
        state.state_path().write_text('{"version": 2}', encoding="utf-8")
        _install(tmp_path)
        assert state.state_path().read_text(encoding="utf-8") == '{"version": 2}'

    def test_an_install_that_cannot_reset_the_entry_installs_nothing(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from kiro_crew.apps.manager import get_app

        def refuse(name: str) -> None:
            raise OSError("read-only")

        monkeypatch.setattr(state, "reset_introduced", refuse)
        src = _make_app_source(
            tmp_path, name=APP, contributes={"releaseNotes": {"file": "CHANGELOG.md"}}
        )
        (src / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
        from kiro_crew.apps.manager import install_app

        result = install_app(src)
        assert not result.ok and "release-notes" in (result.error or "")
        assert get_app(APP) is None

    def test_an_app_declaring_no_notes_installs_when_the_entry_cannot_be_reset(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from kiro_crew.apps.manager import get_app, install_app

        tried: list[str] = []

        def refuse(name: str) -> None:
            tried.append(name)
            raise OSError("read-only")

        monkeypatch.setattr(state, "reset_introduced", refuse)
        result = install_app(_make_app_source(tmp_path, name=APP))
        assert result.ok, result.error
        assert tried == [APP]
        assert get_app(APP) is not None

    def test_an_update_reads_the_new_package_outside_data_and_keeps_data(
        self, tmp_path: Path
    ) -> None:
        from kiro_crew.apps.manager import app_dir, update_app

        _install(tmp_path)
        root = app_dir(APP)
        (root / "data").mkdir(exist_ok=True)
        (root / "data" / "LOG.md").write_text("## runtime\nr\n", encoding="utf-8")
        src = _make_app_source(
            tmp_path / "update",
            name=APP,
            version="1.1.0",
            contributes={"releaseNotes": {"file": "CHANGELOG.md"}},
        )
        (src / "CHANGELOG.md").write_text("## 2.0.0\nnew\n", encoding="utf-8")
        (src / "data").mkdir()
        (src / "data" / "LOG.md").write_text("## packaged\np\n", encoding="utf-8")
        assert update_app(src, expected_name=APP).ok
        package = release_notes_read.read_sections(APP, "CHANGELOG.md") or []
        runtime = release_notes_read.read_sections(APP, "data/LOG.md") or []
        assert [s.key for s in package] == ["2.0.0"]
        assert [s.key for s in runtime] == ["runtime"]


# ── the sandbox and the file tools ───────────────────────────────────────────


@_POSIX_ONLY
@pytest.mark.usefixtures("app_home")
@pytest.mark.parametrize("mode", ("standard", "cc", "strict"))
def test_no_sandboxed_child_can_read_the_record(mode: str) -> None:
    """An app backend spawns in ``standard`` and agents in every mode: all mask the record.

    A read-only seal or a visible leaf would let any app's backend read every app's
    mute and seen sections, which only the gateway may read.
    """
    from kiro_crew.config.paths import data_home

    rel = state.state_path().relative_to(data_home().resolve()).as_posix()
    exposed = (*sandbox._CREW_READONLY_LEAVES, *sandbox._CREW_SANDBOX_VISIBLE_LEAVES)
    assert not any(rel == leaf or rel.startswith(leaf + "/") for leaf in exposed)
    hidden = [leaf for leaf in sandbox._CREW_HIDDEN_LEAVES if rel.startswith(leaf + "/")]
    assert hidden, f"{rel} is under no hidden crew-home leaf"
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
    profile = sandbox._build_seatbelt_profile(mode)
    for prefix in (".kiro/crew", ".kirocrew"):
        target = os.path.join(os.path.expanduser("~"), f"{prefix}/{hidden[0]}")
        assert target in plan.sensitive_dirs, f"{rel} readable through the {mode} sandbox"
        assert f'(deny file-read* (subpath "{target}"))' in profile
        assert security.is_sensitive_path(f"~/{prefix}/{rel}")


def test_the_record_parses_as_json_with_a_version(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(state, "state_path", lambda: tmp_path / "rn.json")
    monkeypatch.setattr(state, "_lock", lambda: _NullLock())
    state.baseline(APP, ["a"])
    record = json.loads((tmp_path / "rn.json").read_text(encoding="utf-8"))
    assert record["version"] == 1 and set(record["apps"][APP]) == {
        "baselined",
        "introduced",
        "muted",
        "seen",
    }


class _NullLock:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> None:
        return None
