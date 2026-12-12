"""Tests for the folder-scaffold endpoints.

The scan endpoint is a preview, so what is pinned there is mostly what it does
NOT do: it creates no folder, it refuses exactly the roots manual folder
creation refuses, and it never offers to re-create a folder the user already
has. The scaffold endpoint is the half that writes, so what is pinned here is
that it writes only what the server itself just offered, nests what it creates
the way the preview showed it, and never removes anything — including the
folders a failed creation leaves behind. The scanner's own detection rules are
covered by the engine suites; the layouts below are the smallest ones that
exercise an endpoint concern.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from kiro_crew.apps.core_route_grants import RouteGrant
from kiro_crew.apps.host_exec_grants import grant_host_exec
from kiro_crew.apps.manager import INSTALLED_META_FILENAME, app_dir, enable_app, install_app
from kiro_crew.dashboard import chat_folder_scaffold
from kiro_crew.dashboard.chat_folder_scaffold import (
    MAX_REPORTED_UNKNOWN,
    STATUS_EMPTY,
    STATUS_OK,
    _scan_off_loop,
    api_chat_folders_scaffold,
    api_chat_folders_scan,
)
from kiro_crew.dashboard.chat_folders import (
    FolderCreateError,
    FolderOwnershipError,
    create_folder_record,
)


def _make_scaffold_app(state: Any) -> web.Application:
    """Minimal aiohttp app with the folder-scaffold endpoints."""

    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/project-scaffold/scan", api_chat_folders_scan)
    app.router.add_post("/api/project-scaffold/create", api_chat_folders_scaffold)
    return app


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path / "home")
    (tmp_path / "home").mkdir()
    # The endpoints answer only while an enabled app holds an approved grant for
    # them (the app that ships them is off by default); every test here is about
    # what a granted host does, so the gate is opened once for the suite and
    # closed again only by the refusal tests.
    monkeypatch.setattr(chat_folder_scaffold, "core_route_grant", _granted)
    return _make_state(tmp_path)


def _granted(path: str, namespace: str) -> RouteGrant:
    """The gate's answer on a host where an enabled app holds the grant."""

    return RouteGrant(holder="folder-app")


class TestDisabledApp:
    """The app that ships these endpoints is off by default. They are plain
    dashboard routes, not behind the app-backend proxy, so the proxy's
    enablement gate never sees them and a dashboard-user token bypasses the
    app-scope check — without their own gate they would answer for a person who
    never turned such an app on. The gate asks what the apps declare, never an
    app's name."""

    @pytest.mark.asyncio
    async def test_both_endpoints_refuse_with_403_and_audit_denied(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _sibling_repos(tmp_path / "work")
        asked: list[tuple[str, str]] = []

        def _off(path: str, namespace: str) -> RouteGrant:
            asked.append((path, namespace))
            return RouteGrant(disabled_declarers=("folder-app", "other-app"))

        monkeypatch.setattr(chat_folder_scaffold, "core_route_grant", _off)
        events: list[dict[str, Any]] = []
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold.sel",
            lambda: mock.Mock(log_api_access=lambda **kw: events.append(kw)),
        )
        bodies = []
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            for url in ("/api/project-scaffold/scan", "/api/project-scaffold/create"):
                resp = await client.post(url, json={"root": str(root), "selected": []})
                assert resp.status == 403
                bodies.append(await resp.json())
        # The refusal names the first app that declares the route and is off, in
        # the shape the app proxy's own refusal has.
        assert (
            bodies == [{"code": "app_not_enabled", "error": "app 'folder-app' is not enabled"}] * 2
        )
        # The gate asked about each route inside the scaffold namespace, nothing
        # was scanned or created, and both refusals are in the trail as denials.
        assert asked == [
            ("/api/project-scaffold/scan", "/api/project-scaffold"),
            ("/api/project-scaffold/create", "/api/project-scaffold"),
        ]
        assert state._folders == []
        denied = [e for e in events if e.get("outcome") == "denied"]
        assert [e["resources"] for e in denied] == [
            "/api/project-scaffold/scan",
            "/api/project-scaffold/create",
        ]
        assert {e["error"] for e in denied} == {"app is not enabled"}

    @pytest.mark.asyncio
    async def test_with_no_declaring_app_the_refusal_names_none(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _sibling_repos(tmp_path / "work")
        monkeypatch.setattr(chat_folder_scaffold, "core_route_grant", lambda p, n: RouteGrant())
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            resp = await client.post("/api/project-scaffold/scan", json={"root": str(root)})
            assert resp.status == 403
            assert await resp.json() == {
                "code": "app_not_enabled",
                "error": "no enabled app is approved to use this route",
            }
        assert state._folders == []


def _declaring_app(tmp_path: Path, name: str, api: list[str]) -> Path:
    """A manifest-only app folder declaring *api*, ready for ``install_app``."""

    src = tmp_path / "sources" / name
    src.mkdir(parents=True)
    manifest = {
        "name": name,
        "version": "1.0.0",
        "displayName": "Folder App",
        "description": "calls the scaffold endpoints",
        "author": "tester",
        "permissions": {"api": api},
    }
    (src / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    return src


class TestGrantFromARealRecord:
    """The gate end to end against real app records, so it is the declaration and
    the owner's recorded enable that open the routes, whatever the app is called."""

    @pytest.fixture
    def home_state(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        (home / "config.json").write_text(
            json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
        )
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: home)
        return _make_state(tmp_path)

    @pytest.mark.asyncio
    async def test_any_app_declaring_the_namespace_opens_the_routes_once_enabled(
        self, home_state: Any, tmp_path: Path
    ) -> None:
        root = _sibling_repos(tmp_path / "work")
        assert install_app(_declaring_app(tmp_path, "folder-maker", ["/api/project-scaffold"])).ok
        async with TestClient(TestServer(_make_scaffold_app(home_state))) as client:
            resp = await client.post("/api/project-scaffold/scan", json={"root": str(root)})
            assert resp.status == 403
            assert await resp.json() == {
                "code": "app_not_enabled",
                "error": "app 'folder-maker' is not enabled",
            }

            assert enable_app("folder-maker").ok
            status, body = await _scan(client, root)
            assert status == 200, body
            assert body["status"] == STATUS_OK

    @pytest.mark.asyncio
    async def test_a_record_forged_enabled_is_refused_until_the_owner_enable_is_recorded(
        self, home_state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``installed.json`` is writable from the sandbox, so only the sealed owner-enable
        marker opens the routes; both refusals keep the turned-off app's code and audit row."""
        root = _sibling_repos(tmp_path / "work")
        assert install_app(_declaring_app(tmp_path, "folder-maker", ["/api/project-scaffold"])).ok
        events: list[dict[str, Any]] = []
        audit = mock.Mock(log_api_access=lambda **kw: events.append(kw))
        monkeypatch.setattr(chat_folder_scaffold, "sel", lambda: audit)
        record = app_dir("folder-maker") / INSTALLED_META_FILENAME
        async with TestClient(TestServer(_make_scaffold_app(home_state))) as client:
            assert (await _scan(client, root))[1]["error"] == "app 'folder-maker' is not enabled"
            forged = {**json.loads(record.read_text(encoding="utf-8")), "enabled": True}
            record.write_text(json.dumps(forged), encoding="utf-8")
            status, body = await _scan(client, root)
            assert (status, body["code"]) == (403, "app_not_enabled")
            assert body["error"] == (
                "app 'folder-maker' reads enabled, but its enable was not recorded; "
                "turn it off and on again"
            )
            assert grant_host_exec("folder-maker")
            status, body = await _scan(client, root)
            assert status == 200, body
        denied = [e for e in events if e.get("outcome") == "denied"]
        assert len(denied) == 2 and denied[0] == denied[1]
        assert [denied[0][k] for k in ("operation", "resources", "error")] == [
            "chat.folder_scaffold_disabled_app",
            "/api/project-scaffold/scan",
            "app is not enabled",
        ]

    @pytest.mark.asyncio
    async def test_an_enabled_app_with_only_a_broad_entry_leaves_them_off(
        self, home_state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import kiro_crew.apps.manifest as manifest_mod

        # Install now refuses a one-segment entry (``manifest.api_entry_errors``); an
        # app installed before that rule still holds one, so install as such an app did.
        monkeypatch.setattr(manifest_mod, "api_entry_errors", lambda _name, _entries: [])
        root = _sibling_repos(tmp_path / "work")
        assert install_app(_declaring_app(tmp_path, "broad-app", ["/api"])).ok
        assert enable_app("broad-app").ok
        async with TestClient(TestServer(_make_scaffold_app(home_state))) as client:
            resp = await client.post("/api/project-scaffold/scan", json={"root": str(root)})
            assert resp.status == 403
            assert (await resp.json())["code"] == "app_not_enabled"


def _sibling_repos(root: Path) -> Path:
    """Two sibling repositories under a plain directory: both AUTO."""

    root.mkdir()
    for name in ("api", "web"):
        (root / name / ".git").mkdir(parents=True)
    return root


def _monorepo(root: Path) -> Path:
    """A repo whose own manifest declares two members: both OFFERED.

    The root carrying a manifest puts everything below it inside a package, which
    is the tier split worth exercising through the endpoint — a payload where
    nothing is ticked by default has to still be a usable preview.
    """

    root.mkdir()
    (root / ".git").mkdir()
    (root / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}), encoding="utf-8")
    for name in ("alpha", "beta"):
        member = root / "packages" / name
        member.mkdir(parents=True)
        (member / "package.json").write_text("{}", encoding="utf-8")
    return root


def _nested(root: Path) -> Path:
    """Two repositories, one of which holds a nested manifest.

    Spans both tiers and two group levels, which is what the selection-default
    and grouping assertions need from one layout.
    """

    root.mkdir()
    (root / "other" / ".git").mkdir(parents=True)
    (root / "repo" / ".git").mkdir(parents=True)
    # A manifest INSIDE a repository is the ambiguous case — offered, unticked.
    (root / "repo" / "sub").mkdir()
    (root / "repo" / "sub" / "pyproject.toml").write_text("", encoding="utf-8")
    return root


def _deep(root: Path) -> Path:
    """Three candidate levels: a repository, a manifest inside it, a ``.kiro``.

    The middle candidate is OFFERED, so a default selection leaves it out — which
    is the layout the nearest-created-ancestor parenting rule needs.
    """

    root.mkdir()
    (root / "repo" / ".git").mkdir(parents=True)
    (root / "repo" / "mid").mkdir()
    (root / "repo" / "mid" / "pyproject.toml").write_text("", encoding="utf-8")
    (root / "repo" / "mid" / "leaf" / ".kiro").mkdir(parents=True)
    return root


async def _scan(client: TestClient, root: Any) -> tuple[int, dict[str, Any]]:
    resp = await client.post("/api/project-scaffold/scan", json={"root": str(root)})
    return resp.status, await resp.json()


async def _scaffold(
    client: TestClient, root: Any, selected: Any = ()
) -> tuple[int, dict[str, Any]]:
    resp = await client.post(
        "/api/project-scaffold/create",
        json={"root": str(root), "selected": [str(path) for path in selected]},
    )
    return resp.status, await resp.json()


def _by_project_dir(state: Any) -> dict[str, dict[str, Any]]:
    """Folders keyed by the project directory they were created on."""

    return {f["project_dir"]: f for f in state._folders}


class TestScanPreview:
    @pytest.mark.asyncio
    async def test_returns_candidates_with_tier_name_and_path(
        self, state: Any, tmp_path: Path
    ) -> None:
        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scan(client, root)

        assert status == 200
        assert body["status"] == STATUS_OK
        assert [(c["name"], c["tier"]) for c in body["candidates"]] == [
            ("api", "auto"),
            ("web", "auto"),
        ]
        assert [c["path"] for c in body["candidates"]] == [
            str(root / "api"),
            str(root / "web"),
        ]
        assert body["root"] == str(root)

    @pytest.mark.asyncio
    async def test_creates_nothing(self, state: Any, tmp_path: Path) -> None:
        """A preview is a preview: no folder may exist afterwards."""

        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scan(client, root)

        assert status == 200
        assert len(body["candidates"]) == 2
        assert state._folders == []

    @pytest.mark.asyncio
    async def test_monorepo_members_are_offered_unticked(self, state: Any, tmp_path: Path) -> None:
        """Inside a package every nested manifest is ambiguous, so nothing is ticked."""

        root = _monorepo(tmp_path / "mono")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            _, body = await _scan(client, root)

        selection = {c["name"]: (c["tier"], c["selected"]) for c in body["candidates"]}
        assert selection == {"alpha": ("offered", False), "beta": ("offered", False)}
        # Declared membership is reported alongside the manifest that was found.
        assert body["candidates"][0]["signals"] == ["manifest:package.json", "member"]

    @pytest.mark.asyncio
    async def test_selection_default_follows_tier(self, state: Any, tmp_path: Path) -> None:
        """A tree holding both tiers: AUTO ticked, OFFERED unticked, one payload."""

        root = _nested(tmp_path / "mixed")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            _, body = await _scan(client, root)

        selection = {c["name"]: (c["tier"], c["selected"]) for c in body["candidates"]}
        assert selection == {
            "other": ("auto", True),
            "repo": ("auto", True),
            "sub": ("offered", False),
        }

    @pytest.mark.asyncio
    async def test_signals_explain_each_candidate(self, state: Any, tmp_path: Path) -> None:
        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            _, body = await _scan(client, root)

        assert all(c["signals"] == ["git"] for c in body["candidates"])

    @pytest.mark.asyncio
    async def test_empty_root_is_a_status_not_an_error(self, state: Any, tmp_path: Path) -> None:
        """Zero candidates must be answerable — a 200 a surface can branch on."""

        root = tmp_path / "bare"
        (root / "notes").mkdir(parents=True)
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scan(client, root)

        assert status == 200
        assert body["status"] == STATUS_EMPTY
        assert body["candidates"] == []

    @pytest.mark.asyncio
    async def test_warnings_are_reported_not_raised(self, state: Any, tmp_path: Path) -> None:
        """A declaration that cannot be parsed costs that declaration, not the scan."""

        root = tmp_path / "mono"
        root.mkdir()
        (root / ".git").mkdir()
        (root / "package.json").write_text("{not json", encoding="utf-8")
        (root / "svc" / ".git").mkdir(parents=True)
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scan(client, root)

        assert status == 200
        assert [c["name"] for c in body["candidates"]] == ["svc"]
        assert len(body["warnings"]) == 1
        assert "package.json" in body["warnings"][0]


class TestScanRootValidation:
    @pytest.mark.asyncio
    async def test_relative_root_rejected(self, state: Any) -> None:
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scan(client, "relative/path")

        assert status == 400
        assert body["error"] == "Project directory must be an absolute path"
        assert body["code"] == "folder_scan_root_invalid"

    @pytest.mark.asyncio
    async def test_missing_root_rejected(self, state: Any, tmp_path: Path) -> None:
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scan(client, tmp_path / "does-not-exist")

        assert status == 400
        assert body["error"] == "Project directory must be an existing directory"
        assert body["code"] == "folder_scan_root_invalid"

    @pytest.mark.asyncio
    async def test_sensitive_root_rejected(self, state: Any) -> None:
        """The scan refuses what manual folder creation refuses, same wording."""

        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scan(client, "~/.ssh")

        assert status == 400
        assert body["error"] == "project_dir refers to a sensitive path"
        assert body["code"] == "folder_scan_root_invalid"

    @pytest.mark.asyncio
    async def test_absent_root_field_rejected(self, state: Any) -> None:
        """An empty root is caller error, not a scan of nothing."""

        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            resp = await client.post("/api/project-scaffold/scan", json={})
            assert resp.status == 400
            body = await resp.json()

        assert body["code"] == "folder_scan_root_required"

    @pytest.mark.asyncio
    async def test_non_object_body_rejected(self, state: Any) -> None:
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            resp = await client.post("/api/project-scaffold/scan", json=["/tmp"])
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_json"

    @pytest.mark.asyncio
    async def test_malformed_json_rejected(self, state: Any) -> None:
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            resp = await client.post(
                "/api/project-scaffold/scan",
                data="{not json",
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_json"


class TestReconcileOverlay:
    @pytest.mark.asyncio
    async def test_existing_candidate_marked_and_unticked(self, state: Any, tmp_path: Path) -> None:
        """A re-scan must not offer to duplicate a folder the user already has."""

        root = _sibling_repos(tmp_path / "work")
        state._folders = [
            {
                "id": "f-api",
                "name": "api",
                "order": 0,
                "collapsed": False,
                "project_dir": str(root / "api"),
            }
        ]
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            _, body = await _scan(client, root)

        overlay = {c["name"]: (c["existing"], c["selected"]) for c in body["candidates"]}
        assert overlay == {"api": (True, False), "web": (False, True)}
        # Still reported: "already set up" is information, not a reason to hide it.
        assert len(body["candidates"]) == 2

    @pytest.mark.asyncio
    async def test_new_package_since_a_prior_scan_is_still_offered(
        self, state: Any, tmp_path: Path
    ) -> None:
        root = _sibling_repos(tmp_path / "work")
        state._folders = [
            {"id": "f-api", "name": "api", "order": 0, "project_dir": str(root / "api")},
            {"id": "f-web", "name": "web", "order": 1, "project_dir": str(root / "web")},
        ]
        (root / "batch" / ".git").mkdir(parents=True)
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            _, body = await _scan(client, root)

        new = [c for c in body["candidates"] if not c["existing"]]
        assert [(c["name"], c["tier"], c["selected"]) for c in new] == [("batch", "auto", True)]

    @pytest.mark.asyncio
    async def test_match_is_exact_not_by_prefix(self, state: Any, tmp_path: Path) -> None:
        """A folder on a SIBLING directory must not mark a candidate as taken."""

        root = _sibling_repos(tmp_path / "work")
        (root / "api2" / ".git").mkdir(parents=True)
        state._folders = [
            {"id": "f-api", "name": "api", "order": 0, "project_dir": str(root / "api")}
        ]
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            _, body = await _scan(client, root)

        overlay = {c["name"]: c["existing"] for c in body["candidates"]}
        assert overlay == {"api": True, "api2": False, "web": False}

    @pytest.mark.asyncio
    async def test_root_reconcile_state_reported_separately(
        self, state: Any, tmp_path: Path
    ) -> None:
        """The root's folder is created by the scaffold step, so it gets its own flag."""

        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            _, before = await _scan(client, root)
            assert before["root_existing"] is False

            state._folders = [{"id": "f-root", "name": "work", "project_dir": str(root)}]
            _, after = await _scan(client, root)

        assert after["root_existing"] is True

    @pytest.mark.asyncio
    async def test_unusable_folder_entries_do_not_break_the_overlay(
        self, state: Any, tmp_path: Path
    ) -> None:
        """The folder store is loaded unvalidated, so a junk entry must be skipped."""

        root = _sibling_repos(tmp_path / "work")
        state._folders = [
            "not a folder",
            {"id": "f-none", "name": "No project"},
            {"id": "f-blank", "name": "Blank", "project_dir": ""},
            {"id": "f-null", "name": "Null", "project_dir": None},
            {"id": "f-api", "name": "api", "project_dir": str(root / "api")},
        ]
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scan(client, root)

        assert status == 200
        assert {c["name"]: c["existing"] for c in body["candidates"]} == {
            "api": True,
            "web": False,
        }


class TestScanDepthBound:
    @pytest.mark.asyncio
    async def test_the_scan_is_bounded_by_the_scanner_default(
        self, state: Any, tmp_path: Path
    ) -> None:
        """The bound is the scanner's own default, not a configuration key.

        Pinned from the endpoint rather than from ``project_scan`` directly so the
        endpoint is shown to inherit the bound: nothing here passes a depth, so a
        caller that later started passing one would have to update this test.
        """

        root = tmp_path / "deep"
        # One level past DEFAULT_DEPTH_CAP (5), so it is reached only if the bound
        # is absent; its sibling at the cap is reached either way.
        (root / "a" / "b" / "c" / "d" / "e" / "too_deep").mkdir(parents=True)
        (root / "a" / "b" / "c" / "d" / "e" / "too_deep" / ".git").mkdir()
        (root / "a" / "b" / "c" / "d" / "at_cap").mkdir(parents=True)
        (root / "a" / "b" / "c" / "d" / "at_cap" / ".git").mkdir()

        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            _, body = await _scan(client, root)

        assert [c["name"] for c in body["candidates"]] == ["at_cap"]


class _StubConfig:
    """Stands in for ``KiroCrewConfig`` so ``.load()`` returns a chosen config."""

    def __init__(self, cfg: Any) -> None:
        self._cfg = cfg

    def load(self) -> Any:
        return self._cfg


class TestScaffoldCreation:
    @pytest.mark.asyncio
    async def test_root_folder_is_created_for_the_scan_root(
        self, state: Any, tmp_path: Path
    ) -> None:
        """The scan root always gets a folder — it is what the rest nests under."""

        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root)

        assert status == 200
        assert [entry["path"] for entry in body["created"]] == [str(root)]
        folder = _by_project_dir(state)[str(root)]
        assert folder["name"] == "work"
        assert folder["parent_id"] == ""

    @pytest.mark.asyncio
    async def test_selected_candidates_become_folders_under_the_root(
        self, state: Any, tmp_path: Path
    ) -> None:
        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [root / "api", root / "web"])

        assert status == 200
        assert body["failed"] == []
        folders = _by_project_dir(state)
        assert sorted(folders) == sorted([str(root), str(root / "api"), str(root / "web")])
        root_id = folders[str(root)]["id"]
        assert folders[str(root / "api")]["parent_id"] == root_id
        assert folders[str(root / "web")]["parent_id"] == root_id
        # A folder's project_dir is what makes a chat opened in it scope-correct,
        # so it is the candidate's own path, not the root's.
        assert folders[str(root / "api")]["project_dir"] == str(root / "api")
        assert folders[str(root / "api")]["name"] == "api"

    @pytest.mark.asyncio
    async def test_unselected_candidate_gets_no_folder(self, state: Any, tmp_path: Path) -> None:
        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [root / "api"])

        assert status == 200
        assert sorted(_by_project_dir(state)) == sorted([str(root), str(root / "api")])
        assert [entry["path"] for entry in body["created"]] == [str(root), str(root / "api")]

    @pytest.mark.asyncio
    async def test_empty_selection_creates_only_the_root_folder(
        self, state: Any, tmp_path: Path
    ) -> None:
        """ "Just the root, none of the packages" is a real answer, not a no-op."""

        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [])

        assert status == 200
        assert list(_by_project_dir(state)) == [str(root)]
        assert body["skipped_existing"] == []

    @pytest.mark.asyncio
    async def test_children_are_created_after_their_parent(
        self, state: Any, tmp_path: Path
    ) -> None:
        """Every folder names a parent that already exists when it is created."""

        root = _deep(tmp_path / "work")
        selected = [root / "repo", root / "repo" / "mid", root / "repo" / "mid" / "leaf"]
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, selected)

        assert status == 200
        assert body["failed"] == []
        folders = _by_project_dir(state)
        assert folders[str(root / "repo")]["parent_id"] == folders[str(root)]["id"]
        assert folders[str(root / "repo" / "mid")]["parent_id"] == folders[str(root / "repo")]["id"]
        assert (
            folders[str(root / "repo" / "mid" / "leaf")]["parent_id"]
            == folders[str(root / "repo" / "mid")]["id"]
        )
        # Creation order, not just the final links: a parent appearing after its
        # child would mean the child named an id that did not exist yet.
        order = [entry["path"] for entry in body["created"]]
        assert order == [str(root)] + [str(path) for path in selected]

    @pytest.mark.asyncio
    async def test_skipped_middle_candidate_reparents_to_nearest_created_ancestor(
        self, state: Any, tmp_path: Path
    ) -> None:
        """A partial selection nests as deeply as it can rather than flattening."""

        root = _deep(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, _ = await _scaffold(
                client, root, [root / "repo", root / "repo" / "mid" / "leaf"]
            )

        assert status == 200
        folders = _by_project_dir(state)
        assert str(root / "repo" / "mid") not in folders
        assert (
            folders[str(root / "repo" / "mid" / "leaf")]["parent_id"]
            == folders[str(root / "repo")]["id"]
        )


class TestScaffoldSelectionRederivation:
    @pytest.mark.asyncio
    async def test_path_the_scan_does_not_offer_is_rejected(
        self, state: Any, tmp_path: Path
    ) -> None:
        """A selection is only ever a pick from what this server just found."""

        root = _sibling_repos(tmp_path / "work")
        # A real directory inside the root, but one the scanner offers no
        # candidate for: no signal, so no folder may be created on it.
        (root / "notes").mkdir()
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [root / "api", root / "notes"])

        assert status == 400
        assert body["code"] == "folder_scaffold_selection_stale"
        assert body["unknown"] == [str(root / "notes")]
        # Refused wholesale: the selection the user confirmed does not describe
        # the tree, so none of it is acted on.
        assert state._folders == []

    @pytest.mark.asyncio
    async def test_path_outside_the_scan_root_is_rejected(self, state: Any, tmp_path: Path) -> None:
        """The one that matters: a forged path cannot smuggle in a folder."""

        root = _sibling_repos(tmp_path / "work")
        elsewhere = tmp_path / "elsewhere"
        (elsewhere / ".git").mkdir(parents=True)
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [elsewhere])

        assert status == 400
        assert body["code"] == "folder_scaffold_selection_stale"
        assert state._folders == []

    @pytest.mark.asyncio
    async def test_a_stale_scan_no_longer_naming_a_candidate_is_rejected(
        self, state: Any, tmp_path: Path
    ) -> None:
        """The preview's own paths go stale when the tree changes under it."""

        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            _, preview = await _scan(client, root)
            assert [c["path"] for c in preview["candidates"]] == [
                str(root / "api"),
                str(root / "web"),
            ]
            # The package the user saw is gone by the time they confirm.
            (root / "api" / ".git").rmdir()
            status, body = await _scaffold(client, root, [c["path"] for c in preview["candidates"]])

        assert status == 400
        assert body["unknown"] == [str(root / "api")]

    @pytest.mark.asyncio
    async def test_reported_unknown_paths_are_capped(self, state: Any, tmp_path: Path) -> None:
        """The rejected list is caller-controlled, so the response cannot grow with it."""

        root = _sibling_repos(tmp_path / "work")
        forged = [str(root / f"ghost{index}") for index in range(MAX_REPORTED_UNKNOWN + 10)]
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, forged)

        assert status == 400
        assert len(body["unknown"]) == MAX_REPORTED_UNKNOWN

    @pytest.mark.asyncio
    async def test_selected_must_be_a_list_of_strings(self, state: Any, tmp_path: Path) -> None:
        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            for selected in ("everything", {"path": 1}, [1, 2], [None]):
                resp = await client.post(
                    "/api/project-scaffold/create",
                    json={"root": str(root), "selected": selected},
                )
                assert resp.status == 400
                assert (await resp.json())["code"] == "folder_scaffold_selection_invalid"
        assert state._folders == []

    @pytest.mark.asyncio
    async def test_null_selection_is_an_empty_selection(self, state: Any, tmp_path: Path) -> None:
        """A surface with nothing ticked may send null; it means the root only."""

        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            resp = await client.post(
                "/api/project-scaffold/create", json={"root": str(root), "selected": None}
            )
            assert resp.status == 200
        assert list(_by_project_dir(state)) == [str(root)]

    @pytest.mark.asyncio
    async def test_root_is_validated_exactly_as_the_scan_validates_it(self, state: Any) -> None:
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, "relative/path")

        assert status == 400
        assert body["error"] == "Project directory must be an absolute path"
        assert body["code"] == "folder_scan_root_invalid"

    @pytest.mark.asyncio
    async def test_sensitive_root_rejected(self, state: Any) -> None:
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, "~/.ssh")

        assert status == 400
        assert body["error"] == "project_dir refers to a sensitive path"
        assert state._folders == []

    @pytest.mark.asyncio
    async def test_malformed_json_rejected(self, state: Any) -> None:
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            resp = await client.post(
                "/api/project-scaffold/create",
                data="{not json",
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_json"


class TestScaffoldReconcile:
    @pytest.mark.asyncio
    async def test_existing_candidate_is_skipped_not_duplicated(
        self, state: Any, tmp_path: Path
    ) -> None:
        root = _sibling_repos(tmp_path / "work")
        state._folders = [
            {
                "id": "f-api",
                "name": "api",
                "order": 0,
                "parent_id": "",
                "project_dir": str(root / "api"),
            }
        ]
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [root / "api", root / "web"])

        assert status == 200
        assert body["skipped_existing"] == [str(root / "api")]
        assert [entry["path"] for entry in body["created"]] == [str(root), str(root / "web")]
        assert [f["id"] for f in state._folders if f["project_dir"] == str(root / "api")] == [
            "f-api"
        ]

    @pytest.mark.asyncio
    async def test_existing_root_is_skipped_and_still_the_parent(
        self, state: Any, tmp_path: Path
    ) -> None:
        """A re-scan of an already-scaffolded root files new packages under it."""

        root = _sibling_repos(tmp_path / "work")
        state._folders = [
            {"id": "f-root", "name": "work", "order": 0, "parent_id": "", "project_dir": str(root)}
        ]
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [root / "web"])

        assert status == 200
        assert body["skipped_existing"] == [str(root)]
        assert _by_project_dir(state)[str(root / "web")]["parent_id"] == "f-root"

    @pytest.mark.asyncio
    async def test_children_of_an_existing_folder_are_parented_to_it(
        self, state: Any, tmp_path: Path
    ) -> None:
        root = _deep(tmp_path / "work")
        state._folders = [
            {
                "id": "f-repo",
                "name": "repo",
                "order": 0,
                "parent_id": "",
                "project_dir": str(root / "repo"),
            }
        ]
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, _ = await _scaffold(client, root, [root / "repo", root / "repo" / "mid"])

        assert status == 200
        assert _by_project_dir(state)[str(root / "repo" / "mid")]["parent_id"] == "f-repo"

    @pytest.mark.asyncio
    async def test_rerunning_the_same_scaffold_creates_nothing(
        self, state: Any, tmp_path: Path
    ) -> None:
        root = _sibling_repos(tmp_path / "work")
        selected = [root / "api", root / "web"]
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            await _scaffold(client, root, selected)
            after_first = copy.deepcopy(state._folders)
            status, body = await _scaffold(client, root, selected)

        assert status == 200
        assert body["created"] == []
        assert sorted(body["skipped_existing"]) == sorted(
            [str(root)] + [str(path) for path in selected]
        )
        assert state._folders == after_first


class TestScaffoldPartialFailure:
    @pytest.mark.asyncio
    async def test_one_refused_folder_costs_only_that_folder(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """What was created stays created: no rollback deletion on partial failure."""

        root = _sibling_repos(tmp_path / "work")

        async def _refuse_web(state_arg: Any, **kwargs: Any) -> dict[str, Any]:
            if kwargs.get("project_dir") == str(root / "web"):
                raise FolderCreateError("folder store is full", "folder_store_full")
            return await create_folder_record(state_arg, **kwargs)

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold.create_folder_record", _refuse_web
        )
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [root / "api", root / "web"])

        assert status == 200
        assert [entry["path"] for entry in body["created"]] == [str(root), str(root / "api")]
        assert body["failed"] == [
            {
                "path": str(root / "web"),
                "error": "folder store is full",
                "code": "folder_store_full",
            }
        ]
        # The successful half survives — deleting it could delete a folder that
        # already holds conversations.
        assert sorted(_by_project_dir(state)) == sorted([str(root), str(root / "api")])

    @pytest.mark.asyncio
    async def test_an_ownership_refusal_is_audited_as_denied(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A foreign-owned parent is a security decision, so the trail says denied.

        Worth pinning because nothing else notices: the refusal is fail-safe —
        the folder is not created and the path is reported — so a trail that
        recorded it as an allow would still look like a working endpoint.
        """
        root = _sibling_repos(tmp_path / "work")

        async def _refuse_web(state_arg: Any, **kwargs: Any) -> dict[str, Any]:
            if kwargs.get("project_dir") == str(root / "web"):
                raise FolderOwnershipError()
            return await create_folder_record(state_arg, **kwargs)

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold.create_folder_record", _refuse_web
        )
        events: list[dict[str, Any]] = []
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold.sel",
            lambda: mock.Mock(log_api_access=lambda **kw: events.append(kw)),
        )
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [root / "api", root / "web"])

        assert status == 200
        assert [entry["path"] for entry in body["failed"]] == [str(root / "web")]
        denied = [event for event in events if event.get("outcome") == "denied"]
        assert [event["resources"] for event in denied] == [str(root / "web")]
        assert denied[0]["error"] == "folder_not_owned"

    @pytest.mark.asyncio
    async def test_a_store_write_failure_is_reported_not_raised(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _sibling_repos(tmp_path / "work")

        async def _fail_web(state_arg: Any, **kwargs: Any) -> dict[str, Any]:
            if kwargs.get("project_dir") == str(root / "web"):
                raise OSError("No space left on device")
            return await create_folder_record(state_arg, **kwargs)

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold.create_folder_record", _fail_web
        )
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [root / "api", root / "web"])

        assert status == 200
        assert body["failed"][0]["path"] == str(root / "web")
        assert body["failed"][0]["code"] == "folder_create_failed"

    @pytest.mark.asyncio
    async def test_root_failure_stops_before_creating_children(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without a root folder the selection would land as unrelated top-level folders."""

        root = _sibling_repos(tmp_path / "work")

        async def _refuse(state_arg: Any, **kwargs: Any) -> dict[str, Any]:
            raise FolderCreateError("name required")

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold.create_folder_record", _refuse
        )
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [root / "api", root / "web"])

        assert status == 200
        assert body["created"] == []
        assert [entry["path"] for entry in body["failed"]] == [str(root)]
        assert state._folders == []

    @pytest.mark.asyncio
    async def test_a_candidate_swapped_for_a_symlink_after_the_scan_is_refused(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A directory substituted after the scan must not bind a folder elsewhere.

        A symlink swapped in between scan and create resolves outside the confirmed tree.
        The swap is staged inside the scan wrapper to land in exactly that window.
        """

        root = _sibling_repos(tmp_path / "work")
        outside = tmp_path / "outside"
        outside.mkdir()

        async def _scan_then_swap(scan_root: str, identity: Any = None) -> Any:
            tree = await _scan_off_loop(scan_root, identity)
            api = root / "api"
            api.rename(tmp_path / "moved-aside")
            api.symlink_to(outside, target_is_directory=True)
            return tree

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold._scan_off_loop", _scan_then_swap
        )
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [root / "api", root / "web"])

        assert status == 200
        failed = {entry["path"]: entry for entry in body["failed"]}
        assert set(failed) == {str(root / "api")}
        assert failed[str(root / "api")]["code"] == "folder_project_dir_moved"
        dirs = _by_project_dir(state)
        assert str(outside) not in dirs
        assert str(root / "api") not in dirs
        # The swap costs only its own path: the rest of the selection lands.
        assert str(root / "web") in dirs

    @pytest.mark.asyncio
    async def test_the_root_swapped_for_a_symlink_after_the_scan_is_refused(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A swapped root is refused before any folder is created."""

        root = _sibling_repos(tmp_path / "work")
        outside = tmp_path / "outside"
        outside.mkdir()

        async def _scan_then_swap(scan_root: str, identity: Any = None) -> Any:
            tree = await _scan_off_loop(scan_root, identity)
            root.rename(tmp_path / "moved-aside")
            root.symlink_to(outside, target_is_directory=True)
            return tree

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold._scan_off_loop", _scan_then_swap
        )
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            status, body = await _scaffold(client, root, [root / "api"])

        assert status == 200
        assert body["created"] == []
        assert [entry["path"] for entry in body["failed"]] == [str(root)]
        assert body["failed"][0]["code"] == "folder_project_dir_moved"
        assert state._folders == []


# Filesystem work plus an aiohttp server per example is far past Hypothesis'
# default per-example deadline. The shared profile already lifts it; restating it
# keeps this property correct if that profile is ever narrowed, while leaving
# ``max_examples`` to the profile.
_P7_SETTINGS = settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])


def _additive_layout(base: Path) -> tuple[Path, list[str]]:
    """A tree with candidates at three levels, plus the paths it offers.

    Fixed rather than generated: the property below quantifies over *selections*
    and over which folders already exist, and the scanner's own answer for random
    trees is what the engine property suite covers.
    """

    root = base / "work"
    (root / "api" / ".git").mkdir(parents=True)
    (root / "web" / ".git").mkdir(parents=True)
    (root / "web" / "pkg").mkdir()
    (root / "web" / "pkg" / "package.json").write_text("{}", encoding="utf-8")
    (root / "web" / "pkg" / "inner" / ".kiro").mkdir(parents=True)
    return root, [
        str(root / "api"),
        str(root / "web"),
        str(root / "web" / "pkg"),
        str(root / "web" / "pkg" / "inner"),
    ]


_CANDIDATE_COUNT = 4
_FLAGS = st.lists(st.booleans(), min_size=_CANDIDATE_COUNT, max_size=_CANDIDATE_COUNT)


def _preexisting_folder(index: int, project_dir: str) -> dict[str, Any]:
    """A folder already in the store, carrying a value nothing may rewrite."""

    return {
        "id": f"pre{index}",
        "name": f"kept-{index}",
        "order": index,
        "collapsed": True,
        "hidden": False,
        "parent_id": "",
        "project_dir": project_dir,
        "default_agent": "",
        # Not a field the scaffold path writes; present so a settings-preserving
        # assertion has something to be about beyond the fields it does write.
        "color": "#22c55e",
    }


class TestAdditiveScaffold:
    """Property 7: scaffolding only ever adds.

    Existing folders stay byte-identical and the added ones are exactly the selected
    candidates that had none, so a re-scan never rewrites the user's setup.
    """

    @_P7_SETTINGS
    @given(selection=_FLAGS, preexisting=_FLAGS, root_exists=st.booleans())
    def test_scaffolding_only_adds_folders(
        self,
        tmp_path_factory: pytest.TempPathFactory,
        selection: list[bool],
        preexisting: list[bool],
        root_exists: bool,
    ) -> None:
        # Per-example directories: Hypothesis creates a fixture once per test, not
        # once per example, so the area is session-scoped and isolation comes from
        # a fresh sub-directory here.
        base = tmp_path_factory.mktemp("additive")
        home = base / "home"
        home.mkdir()
        root, offered = _additive_layout(base)
        selected = [path for path, ticked in zip(offered, selection) if ticked]
        already = [path for path, ticked in zip(offered, preexisting) if ticked]
        if root_exists:
            already = [str(root)] + already
        before = [
            _preexisting_folder(index, project_dir) for index, project_dir in enumerate(already)
        ]

        with (
            mock.patch("kiro_crew.dashboard.state.config_dir", lambda: home),
            # This test builds its own state rather than using the `state`
            # fixture, so the enablement gate is opened here the same way.
            mock.patch.object(chat_folder_scaffold, "core_route_grant", _granted),
        ):
            state = _make_state(base)
            state._folders = copy.deepcopy(before)
            body = asyncio.run(self._scaffold_once(state, root, selected))
            after = copy.deepcopy(state._folders)
            # Additive twice over: a second identical run is a no-op, which is
            # what a user re-scanning an unchanged project must get.
            repeat = asyncio.run(self._scaffold_once(state, root, selected))

        by_id = {folder["id"]: folder for folder in after}
        for folder in before:
            # Byte-identical, not merely present: no rename, no re-placement, no
            # settings change.
            assert by_id.get(folder["id"]) == folder

        expected_new = ({str(root)} | set(selected)) - set(already)
        assert body["failed"] == []
        assert {entry["path"] for entry in body["created"]} == expected_new
        offered_again = {str(root)} | set(selected)
        assert sorted(body["skipped_existing"]) == sorted(set(already) & offered_again)
        assert {folder["project_dir"] for folder in after} == set(already) | expected_new
        # Nothing dangling: every parent named by a created folder resolves.
        ids = set(by_id)
        assert all(folder["parent_id"] in ids or not folder["parent_id"] for folder in after)
        assert repeat["created"] == []
        assert state._folders == after

    @staticmethod
    async def _scaffold_once(state: Any, root: Path, selected: list[str]) -> dict[str, Any]:
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            _, body = await _scaffold(client, root, selected)
            return body


class TestRouteRegistration:
    """The handler must be reachable in the running dashboard, not just in
    the private apps these tests build. Registration lives in the route
    table (``dashboard/routes/``, one module per section; ``sessions``
    carries the folder routes), so this guard inspects that module's source
    the same way the repo's YAML guard inspects call sites -- it fails if the ``add_post`` line for the
    scan route is ever dropped."""

    def test_facade_reexports_the_scan_handler(self) -> None:
        from kiro_crew.dashboard import chat

        assert chat.api_chat_folders_scan is api_chat_folders_scan

    def test_facade_reexports_the_scaffold_handler(self) -> None:
        from kiro_crew.dashboard import chat

        assert chat.api_chat_folders_scaffold is api_chat_folders_scaffold

    def test_route_table_registers_the_scan_route(self) -> None:
        import inspect

        from kiro_crew.dashboard.routes import sessions

        source = inspect.getsource(sessions)
        assert (
            'add_post("/api/project-scaffold/scan", chat.api_chat_folders_scan)' in source
        ), "POST /api/project-scaffold/scan is not registered in the route table"

    def test_route_table_registers_the_scaffold_route(self) -> None:
        import inspect

        from kiro_crew.dashboard.routes import sessions

        source = inspect.getsource(sessions)
        assert (
            'add_post("/api/project-scaffold/create", chat.api_chat_folders_scaffold)' in source
        ), "POST /api/project-scaffold/create is not registered in the route table"


def _make_scaffold_app_with_claim(state: Any, app_claim: str) -> web.Application:
    """The scaffold endpoints behind a stand-in for the token middleware.

    Mirrors ``test_chat_folder_ownership.py``: the middleware publishes the
    validated app claim, which is the only place ``_effective_request_app``
    may read it from — never the body.
    """

    app = _make_scaffold_app(state)

    @web.middleware
    async def _publish_app(request: web.Request, handler: Any) -> Any:
        request["app"] = app_claim
        return await handler(request)

    app.middlewares.append(_publish_app)
    return app


class TestScaffoldOwnership:
    """Scaffolded folders get the SAME app-ownership isolation a hand-created
    folder gets: the caller's identity is derived from the middleware claim,
    stamped as ``owner_app``, and an unattributable caller is refused."""

    @pytest.mark.asyncio
    async def test_an_apps_scaffold_stamps_every_folder_with_that_app(
        self, state: Any, tmp_path: Path
    ) -> None:
        root = _sibling_repos(tmp_path / "work")
        selected = [str(root / "api"), str(root / "web")]
        app = _make_scaffold_app_with_claim(state, "issue-radar")
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/project-scaffold/create", json={"root": str(root), "selected": selected}
            )
            assert resp.status == 200
            body = await resp.json()
        assert len(body["created"]) == 3
        assert [f.get("owner_app") for f in state._folders] == ["issue-radar"] * 3

    @pytest.mark.asyncio
    async def test_a_persons_scaffold_leaves_the_owner_key_absent(
        self, state: Any, tmp_path: Path
    ) -> None:
        # Absent, not empty: "absent means the person" is the one on-disk
        # representation (see chat_folders._folder_owner_app).
        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            resp = await client.post(
                "/api/project-scaffold/create", json={"root": str(root), "selected": None}
            )
            assert resp.status == 200
        assert state._folders and all("owner_app" not in f for f in state._folders)

    @pytest.mark.asyncio
    async def test_an_unattributable_caller_is_refused_before_anything_is_created(
        self, state: Any, tmp_path: Path
    ) -> None:
        # A ``dashboard:`` session key naming a popped slot cannot be
        # attributed, so handing it the person's authority over the person's
        # folder tree is refused — the same rule the folder-create route
        # applies to this write.
        root = _sibling_repos(tmp_path / "work")
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            resp = await client.post(
                "/api/project-scaffold/create",
                json={"root": str(root), "selected": None},
                headers={"X-Session-Key": "dashboard:gone-9-9"},
            )
            assert resp.status == 403
            assert (await resp.json())["code"] == "caller_unattributable"
        assert state._folders == []

    @pytest.mark.asyncio
    async def test_an_internal_caller_is_rate_limited_at_the_endpoint(
        self, state: Any, tmp_path: Path
    ) -> None:
        """One scaffold call consumes one budget unit; without this check the
        scaffold route is the loophole around the create route's limiter.

        Mutation guard: drop the ``allow_create`` call and the burst all
        returns 200.
        """
        from kiro_crew.dashboard import create_rate_limit

        create_rate_limit.reset_for_tests()
        try:
            root = _sibling_repos(tmp_path / "work")
            headers = {
                "X-Internal-Secret": "s3cret",
                "X-Internal-Caller": "kirocrew-dashboard",
            }
            async with TestClient(TestServer(_make_scaffold_app(state))) as client:
                allowed = 0
                for _ in range(create_rate_limit.MAX_FOLDER_CREATES_PER_WINDOW + 3):
                    resp = await client.post(
                        "/api/project-scaffold/create",
                        json={"root": str(root), "selected": None},
                        headers=headers,
                    )
                    if resp.status == 200:
                        allowed += 1
                    else:
                        assert resp.status == 429
                        assert (await resp.json())["code"] == "create_rate_limited"
            assert allowed == create_rate_limit.MAX_FOLDER_CREATES_PER_WINDOW
        finally:
            create_rate_limit.reset_for_tests()

    @pytest.mark.asyncio
    async def test_the_browser_is_not_rate_limited(self, state: Any, tmp_path: Path) -> None:
        # Same carve-out as the create route: a request without the internal
        # secret is the person's own browser.
        from kiro_crew.dashboard import create_rate_limit

        create_rate_limit.reset_for_tests()
        try:
            root = _sibling_repos(tmp_path / "work")
            async with TestClient(TestServer(_make_scaffold_app(state))) as client:
                for _ in range(create_rate_limit.MAX_FOLDER_CREATES_PER_WINDOW + 3):
                    resp = await client.post(
                        "/api/project-scaffold/create", json={"root": str(root), "selected": None}
                    )
                    assert resp.status == 200, "a browser scaffold must never be throttled"
        finally:
            create_rate_limit.reset_for_tests()


class TestSensitiveRootContainment:
    """A root that is an ANCESTOR of a protected location is refused before any
    work starts: the scan sweeps everything below the root, so containment is
    the direction the folder validator's own is-this-path-protected check
    cannot answer."""

    @pytest.mark.asyncio
    async def test_a_root_containing_a_sensitive_path_is_refused(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _sibling_repos(tmp_path / "work")
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold.path_contains_sensitive",
            lambda p: str(p) == str(root),
        )
        # A security refusal, so the trail must say denied — pinned because the
        # refusal is fail-safe and a generic 400 alone would look like a working
        # endpoint in the audit log.
        events: list[dict[str, Any]] = []
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold.sel",
            lambda: mock.Mock(log_api_access=lambda **kw: events.append(kw)),
        )
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            for url in ("/api/project-scaffold/scan", "/api/project-scaffold/create"):
                resp = await client.post(url, json={"root": str(root)})
                assert resp.status == 400
                assert (await resp.json())["code"] == "folder_scan_root_invalid"
        assert state._folders == []
        denied = [event for event in events if event.get("outcome") == "denied"]
        assert [event["resources"] for event in denied] == [str(root), str(root)]
        assert {event["operation"] for event in denied} == {"chat.folder_scan_root"}


class TestRootReplacedAfterValidation:
    """The root is validated on one thread and scanned on another. The identity
    recorded at validation travels with the request, and a root whose name now
    reaches a different inode is refused BEFORE the first read — the whole walk
    would otherwise run against a tree the validation never saw."""

    @pytest.mark.asyncio
    async def test_a_root_whose_identity_cannot_be_read_is_refused_not_scanned_unpinned(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # ``scan`` treats a missing expectation as "no caller pinned this"; the
        # endpoints must never hand it one. A root that vanished between the isdir
        # check and the identity read is a 400, and no scan runs at all.
        root = _sibling_repos(tmp_path / "work")
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold.root_identity", lambda path: None
        )
        scanned: list[str] = []

        async def _never(root_arg: str, identity: Any = None) -> Any:
            scanned.append(root_arg)
            raise AssertionError("scan must not run for a root with no identity")

        monkeypatch.setattr("kiro_crew.dashboard.chat_folder_scaffold._scan_off_loop", _never)
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            for url in ("/api/project-scaffold/scan", "/api/project-scaffold/create"):
                resp = await client.post(url, json={"root": str(root), "selected": []})
                assert resp.status == 400
                assert (await resp.json())["code"] == "folder_scan_root_invalid"
        assert scanned == []
        assert state._folders == []

    @pytest.mark.asyncio
    async def test_create_refuses_a_previewed_root_that_now_resolves_elsewhere(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Between the preview and the click the root itself is replaced by a
        # symlink. The page submits the CANONICAL root the scan answered with, so
        # a re-resolution that lands anywhere else is a redirect, not a spelling:
        # refused before the scan, even with nothing selected — the one case the
        # offered-set cross-check cannot catch.
        root = _sibling_repos(tmp_path / "work")
        outside = tmp_path / "outside"
        outside.mkdir()
        root.rename(tmp_path / "moved-aside")
        root.symlink_to(outside, target_is_directory=True)
        scanned: list[str] = []

        async def _never(root_arg: str, identity: Any = None) -> Any:
            scanned.append(root_arg)
            raise AssertionError("scan must not run for a redirected root")

        monkeypatch.setattr("kiro_crew.dashboard.chat_folder_scaffold._scan_off_loop", _never)
        events: list[dict[str, Any]] = []
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold.sel",
            lambda: mock.Mock(log_api_access=lambda **kw: events.append(kw)),
        )
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            resp = await client.post(
                "/api/project-scaffold/create", json={"root": str(root), "selected": []}
            )
            # Read inside the client's scope: the body is not guaranteed to be
            # buffered once the connection is closed (it is not on Windows).
            body = await resp.json()
        assert resp.status == 400
        assert body["code"] == "folder_scan_root_invalid"
        assert "moved or replaced after the scan" in body["error"]
        assert scanned == []
        assert state._folders == []
        denied = [e for e in events if e.get("outcome") == "denied"]
        assert [e["error"] for e in denied] == ["root replaced after validation"]
        # The audit names where the name now leads, so the trail shows the redirect.
        assert denied[0]["resources"] == os.path.realpath(outside)

    @pytest.mark.asyncio
    async def test_a_root_swapped_between_validation_and_scan_is_refused(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _sibling_repos(tmp_path / "work")
        real_resolve = chat_folder_scaffold._resolve_root

        def _resolve_then_swap(body: object) -> Any:
            resolved, identity = real_resolve(body)
            # Validation saw the real directory; before the scan runs, the same
            # name is made to reach somewhere else.
            aside = tmp_path / "moved-aside"
            Path(resolved).rename(aside)
            Path(resolved).symlink_to(aside, target_is_directory=True)
            return resolved, identity

        monkeypatch.setattr(chat_folder_scaffold, "_resolve_root", _resolve_then_swap)
        events: list[dict[str, Any]] = []
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_folder_scaffold.sel",
            lambda: mock.Mock(log_api_access=lambda **kw: events.append(kw)),
        )
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            for url in ("/api/project-scaffold/scan", "/api/project-scaffold/create"):
                # Reset the tree for the second endpoint.
                if (tmp_path / "moved-aside").exists():
                    Path(root).unlink()
                    (tmp_path / "moved-aside").rename(root)
                resp = await client.post(url, json={"root": str(root), "selected": []})
                assert resp.status == 400
                body = await resp.json()
                assert body["code"] == "folder_scan_root_invalid"
                assert "moved or replaced after the scan" in body["error"]
        assert state._folders == []
        denied = [e for e in events if e.get("outcome") == "denied"]
        assert len(denied) == 2
        assert {e["error"] for e in denied} == {"root replaced after validation"}


class TestConcurrentScaffoldDedup:
    """Two concurrent scaffolds of the same tree persist ONE folder per
    directory: the uniqueness check runs inside the locked append, so both
    racers cannot observe a path unclaimed and both create it."""

    @pytest.mark.asyncio
    async def test_concurrent_scaffolds_create_each_folder_exactly_once(
        self, state: Any, tmp_path: Path
    ) -> None:
        root = _sibling_repos(tmp_path / "work")
        selected = [str(root / "api"), str(root / "web")]
        async with TestClient(TestServer(_make_scaffold_app(state))) as client:
            r1, r2 = await asyncio.gather(
                client.post(
                    "/api/project-scaffold/create",
                    json={"root": str(root), "selected": selected},
                ),
                client.post(
                    "/api/project-scaffold/create",
                    json={"root": str(root), "selected": selected},
                ),
            )
            assert r1.status == 200 and r2.status == 200
            b1, b2 = await r1.json(), await r2.json()
        # One folder per directory, whatever the interleaving.
        dirs = [str(f.get("project_dir") or "") for f in state._folders]
        assert sorted(dirs) == sorted([str(root), str(root / "api"), str(root / "web")])
        # Every directory is accounted for on both responses (created or
        # skipped), and nothing is reported failed.
        for body in (b1, b2):
            assert body["failed"] == []
            covered = {c["path"] for c in body["created"]} | set(body["skipped_existing"])
            assert covered == {str(root), str(root / "api"), str(root / "web")}


class TestCreateValidatesOffTheLoop:
    """``_validate_project_dir`` is ``realpath`` + ``isdir`` + a sensitive-path
    scan — all blocking syscalls, and a folder can live on a network mount. The
    scaffold calls ``create_folder_record`` once per selected directory in a
    loop, so running the validator on the loop thread would stall every chat, WS
    push and heartbeat behind one unresponsive mount for the whole scaffold. The
    assertion is the thread identity, not the call graph: a refactor that inlines
    the validator back onto the loop fails here."""

    @pytest.mark.asyncio
    async def test_project_dir_validation_runs_off_the_loop_thread(
        self, state: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import threading

        from kiro_crew.dashboard import chat_folders as cf

        target = tmp_path / "repo"
        target.mkdir()
        real_validate = cf._validate_project_dir
        ran_on: list[int] = []

        def spy(raw: str) -> tuple[str, str | None]:
            ran_on.append(threading.get_ident())
            return real_validate(raw)

        monkeypatch.setattr(cf, "_validate_project_dir", spy)
        loop_thread = threading.get_ident()
        folder = await create_folder_record(state, name="repo", project_dir=str(target))

        assert folder["project_dir"] == str(target.resolve())
        assert ran_on, "the create path never validated the directory"
        assert all(t != loop_thread for t in ran_on)

    @pytest.mark.asyncio
    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="Win32 drops a trailing space, so proj and 'proj ' are one directory",
    )
    async def test_project_dir_with_trailing_space_is_not_collapsed_into_sibling(
        self, state: Any, tmp_path: Path
    ) -> None:
        from kiro_crew.dashboard.chat_folder_scaffold import folder_ids_by_project_dir
        from kiro_crew.dashboard.chat_folders_paths import _folder_declared_project

        sibling = tmp_path / "proj"
        spaced = tmp_path / "proj "
        sibling.mkdir()
        spaced.mkdir()

        folder = await create_folder_record(state, name="proj ", project_dir=str(spaced))

        assert folder["project_dir"] == str(spaced.resolve())
        assert folder["project_dir"] != str(sibling.resolve())
        assert _folder_declared_project([folder], folder["id"]) == (
            str(spaced.resolve()),
            None,
        )
        assert folder_ids_by_project_dir([folder]) == {str(spaced.resolve()): folder["id"]}
