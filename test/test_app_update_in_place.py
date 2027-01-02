"""An app folder that is a git checkout updates its record in place (``apps.update_in_place``).

The owner pulls a new version into the checkout; ``update_app(in_place=True)`` and the
update route's ``inPlace`` bring ``installed.json`` up to it without moving a file, and
ask or hold back what the pulled manifest adds, as a folder update does.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from apps_routes_coverage_helpers import APP, _deregister_into, _install, _make_app, _setup_env

import kiro_crew.apps.routes as routes_mod
from kiro_crew.apps import (
    manager_install,
    manager_tree,
    protected_app_state,
    protected_app_ui,
    routes_install,
    update_ask,
    update_consent,
    update_in_place,
)
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    INSTALLED_META_FILENAME,
    InstalledApp,
    app_dir,
    enable_app,
    get_app,
    get_app_manifest,
    git_checkout_obstruction,
    update_app,
)
from kiro_crew.apps.manager_records import (
    _held_back_entries,
    _read_approved_grants,
    _read_installed,
    _write_installed,
)
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.apps.update_in_place import NOT_A_CHECKOUT_CODE
from kiro_crew.atomic_write import rename_with_retry


def _pull(folder: Path, version: str, **extra: Any) -> None:
    """What a `git pull` leaves: the folder's manifest at *version*, nothing else moved."""
    manifest = json.loads((folder / APP_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    manifest.update(version=version, **extra)
    (folder / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def _checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    folder = app_dir(APP)
    (folder / ".git").write_text("gitdir: ../checkout/.git/worktrees/app\n", encoding="utf-8")
    (folder / "src").mkdir()
    (folder / "src" / "main.py").write_text("VERSION = 2\n", encoding="utf-8")
    (folder / "data" / "notes.txt").write_text("the app's own data\n", encoding="utf-8")
    return folder


def _files(folder: Path) -> dict[Path, bytes]:
    """Every file but the record, which is the one thing an in-place update writes."""
    return {
        p.relative_to(folder): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file() and p.name != INSTALLED_META_FILENAME
    }


def _record() -> InstalledApp:
    record = _read_installed(APP)
    assert record is not None
    return record


class TestUpdateAppInPlace:
    def test_the_record_follows_the_pulled_files_and_no_file_changes(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        _pull(folder, "2.0.0")
        before = _files(folder)
        recorded_source = _record().source

        result = update_app(folder, expected_name=APP, in_place=True)

        assert result.ok, result.error
        assert _record().version == "2.0.0"
        assert _record().source == recorded_source
        assert _files(folder) == before
        assert git_checkout_obstruction(folder)

    def test_registry_selection_survives_but_commit_attestations_do_not(
        self, tmp_path, monkeypatch
    ):
        folder = _checkout(tmp_path, monkeypatch)
        record = replace(
            _record(),
            source=f"registry:{APP}",
            sourceUrl="https://example.org/app",
            sourceRegistry="community",
            sourceCommit="previous",
            sourceSigner="previous signer",
        )
        _write_installed(APP, record)
        _pull(folder, "2.0.0")
        result = update_app(folder, expected_name=APP, in_place=True)
        assert result.ok, result.error
        updated = _record()
        assert (updated.source, updated.sourceUrl, updated.sourceRegistry) == (
            record.source,
            record.sourceUrl,
            record.sourceRegistry,
        )
        assert (updated.sourceCommit, updated.sourceSigner) == ("", "")

    def test_a_linked_app_folder_is_refused(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        checkout = tmp_path / "checkout"
        rename_with_retry(folder, checkout)
        folder.symlink_to(checkout, target_is_directory=True)
        _pull(checkout, "2.0.0")
        before = (checkout / INSTALLED_META_FILENAME).read_bytes()

        result = update_app(folder, expected_name=APP, in_place=True)

        assert result.error_code == NOT_A_CHECKOUT_CODE, result.error
        assert (checkout / INSTALLED_META_FILENAME).read_bytes() == before

    def test_saved_data_must_be_recovered_before_an_update(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        saved = folder.parent / f".{APP}-data-tmp"
        rename_with_retry(folder / "data", saved)
        _pull(folder, "2.0.0")
        result = update_app(folder, expected_name=APP, in_place=True)
        assert not result.ok and str(saved) in result.error
        assert _record().version == "1.0.0"
        assert not (folder / "data").exists()
        assert (saved / "notes.txt").read_text() == "the app's own data\n"

    def test_record_write_failure_restores_the_served_ui(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        ui = folder / "ui"
        ui.mkdir()
        script = ui / "app.js"
        script.write_bytes(b"old")
        protected_app_ui.record_folder(folder.parent, APP)
        script.write_bytes(b"new")
        _pull(folder, "2.0.0")

        def unwritable(*args, **kwargs):
            raise OSError("record is read-only")

        monkeypatch.setattr(update_in_place, "_write_installed", unwritable)
        result = update_app(folder, expected_name=APP, in_place=True)
        assert not result.ok and "record is read-only" in result.error
        assert _record().version == "1.0.0"
        assert (protected_app_ui.copy_root(APP) / script.name).read_bytes() == b"old"

    def test_a_failure_after_the_record_is_written_puts_the_old_record_back(
        self, tmp_path, monkeypatch
    ):
        folder = _checkout(tmp_path, monkeypatch)
        assert enable_app(APP).ok
        _pull(folder, "2.0.0")
        real = protected_app_state.set_owner_disabled

        def no_reenable(name, disabled):
            if not disabled:
                raise OSError("owner flag is read-only")
            return real(name, disabled)

        monkeypatch.setattr(protected_app_state, "set_owner_disabled", no_reenable)
        result = update_app(folder, expected_name=APP, in_place=True)
        assert not result.ok and "owner flag is read-only" in result.error
        assert _record().version == "1.0.0"

    def test_interruption_during_ui_publication_leaves_the_app_off(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        assert enable_app(APP).ok
        _pull(folder, "2.0.0")

        class Interrupted(BaseException):
            pass

        def interrupt(*args):
            raise Interrupted()

        monkeypatch.setattr(protected_app_ui, "record", interrupt)
        with pytest.raises(Interrupted):
            update_app(folder, expected_name=APP, in_place=True)
        assert protected_app_state.owner_disabled(APP)
        assert _record().version == "1.0.0"

    def test_a_second_pull_at_the_same_version_needs_fresh_consent(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        _pull(folder, "2.0.0")
        with update_ask.asking(None):
            asked = update_app(folder, expected_name=APP, in_place=True)
        assert asked.error_code == update_ask.ASK_CODE
        _pull(folder, "2.0.0", displayName="Another checkout revision")
        with update_ask.asking(asked.asks["consent"]):
            changed = update_app(folder, expected_name=APP, in_place=True)
        assert changed.error_code == update_ask.ASK_CODE
        assert changed.asks["consent"] != asked.asks["consent"]
        with update_ask.asking(changed.asks["consent"]):
            assert update_app(folder, expected_name=APP, in_place=True).ok

    def test_manifest_changed_while_copying_ui_is_refused(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        _pull(folder, "2.0.0")
        record = protected_app_ui.record

        def edited(*args):
            previous = record(*args)
            _pull(folder, "3.0.0")
            return previous

        monkeypatch.setattr(protected_app_ui, "record", edited)
        result = update_app(folder, expected_name=APP, in_place=True)
        assert not result.ok and "app.json" in result.error
        assert _record().version == "1.0.0"

    def test_a_folder_that_is_not_a_checkout_is_refused(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        (folder / ".git").unlink()
        _pull(folder, "2.0.0")
        before = _files(folder)

        result = update_app(folder, expected_name=APP, in_place=True)

        assert not result.ok
        assert result.error_code == NOT_A_CHECKOUT_CODE, result.error
        assert "not a git checkout" in result.error
        assert _record().version == "1.0.0"
        assert _files(folder) == before

    def test_another_folder_is_refused(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        other = tmp_path / "other"
        other.mkdir()
        (other / APP_MANIFEST_FILENAME).write_bytes((folder / APP_MANIFEST_FILENAME).read_bytes())

        result = update_app(other, expected_name=APP, in_place=True)

        assert result.error_code == NOT_A_CHECKOUT_CODE, result.error
        assert _record().version == "1.0.0"

    def test_a_checkout_cannot_replace_a_shipped_registration_source(self, tmp_path, monkeypatch):
        from kiro_crew.apps import execution

        folder = _checkout(tmp_path, monkeypatch)
        _pull(folder, "2.0.0")
        monkeypatch.setattr(execution, "shipped_builtin_app_root", lambda name: tmp_path / "wheel")
        result = update_app(folder, expected_name=APP, in_place=True)
        assert not result.ok and "shipped copy" in result.error
        assert _record().version == "1.0.0"

    def test_malformed_crons_do_not_retire_the_previous_declarations(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        _pull(folder, "2.0.0", crons=[None])
        result = update_app(folder, expected_name=APP, in_place=True)
        assert not result.ok and "crons" in result.error
        assert _record().version == "1.0.0"

    @pytest.mark.parametrize("enabled", [False, True])
    def test_a_missing_cron_file_refuses_only_an_enabled_app(self, tmp_path, monkeypatch, enabled):
        folder = _checkout(tmp_path, monkeypatch)
        if enabled:
            assert enable_app(APP).ok
        cron = {"name": "refresh", "every": 3600, "agent": "helper", "message": "refresh"}
        _pull(folder, "2.0.0", crons=[cron], permissions={"cron": True})
        assert not (folder / "app-crons.json").exists()

        result = manager_install.update_app(folder, expected_name=APP, in_place=True)

        if enabled:
            assert not result.ok and "app-crons.json" in result.error
            assert _record().version == "1.0.0"
        else:
            assert result.ok, result.error
            assert _record().version == "2.0.0"
            assert not (folder / "app-crons.json").exists()

    def test_what_the_pulled_manifest_adds_at_once_is_asked_first(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        _pull(folder, "2.0.0", permissions={"memory": "shared"})

        with update_ask.asking(None):
            asked = update_app(folder, expected_name=APP, in_place=True)
        assert asked.error_code == update_ask.ASK_CODE, asked.error
        assert "memory" in asked.asks["added"]["permissions"]
        assert _record().version == "1.0.0"

        with update_ask.asking(asked.asks["consent"]):
            result = update_app(folder, expected_name=APP, in_place=True)
        assert result.ok, result.error
        assert _record().version == "2.0.0"

    def test_an_automatic_update_never_widens_in_place(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        _pull(folder, "2.0.0")

        with update_consent.refusing_permission_widening():
            result = update_app(folder, expected_name=APP, in_place=True)

        assert result.error_code == update_consent.NEEDS_CONSENT_CODE, result.error
        assert _record().version == "1.0.0"

    def test_a_pulled_grant_stays_held_back_until_approved(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        _pull(folder, "2.0.0", permissions={"api": ["/api/chat"]})

        result = update_app(folder, expected_name=APP, in_place=True)

        assert result.ok, result.error
        assert "approve" in result.message, result.message
        manifest = json.loads((folder / APP_MANIFEST_FILENAME).read_text(encoding="utf-8"))
        from kiro_crew.apps.manager_records import _effective_approved_grants

        approved = _effective_approved_grants(APP, _record())
        assert _held_back_entries(approved, grant_source(manifest))["api"] == ["/api/chat"]

    def test_session_control_in_the_pulled_manifest_turns_the_app_off(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        _pull(folder, "2.0.0", permissions={"sessionApproval": True})

        result = update_app(folder, expected_name=APP, in_place=True)

        assert result.ok, result.error
        assert result.notice == "session_approval_reconsent"
        assert not _record().enabled

    def test_a_missing_cron_file_does_not_block_an_update_that_turns_the_app_off(
        self, tmp_path, monkeypatch
    ):
        folder = _checkout(tmp_path, monkeypatch)
        assert enable_app(APP).ok
        cron = {"name": "refresh", "every": 3600, "agent": "helper", "message": "refresh"}
        _pull(folder, "2.0.0", crons=[cron], permissions={"cron": True, "sessionApproval": True})

        result = update_app(folder, expected_name=APP, in_place=True)

        assert result.ok, result.error
        assert _record().version == "2.0.0"
        assert not _record().enabled
        assert not (folder / "app-crons.json").exists()


class TestDeferringSetOfACheckout:
    @pytest.mark.parametrize("checkout", [True, False])
    def test_a_plain_read_fixes_the_manifest_only_outside_a_checkout(
        self, tmp_path, monkeypatch, checkout
    ):
        folder = _checkout(tmp_path, monkeypatch)
        if not checkout:
            (folder / ".git").unlink()
        _pull(folder, "1.0.0", permissions={"api": ["/api/chat"]})
        protected_app_state.write_grants_text(APP, '{"approveDeclared": true}')

        approved = _read_approved_grants(APP)

        assert approved is not None
        assert approved["api"] == ([] if checkout else ["/api/chat"])
        stored = protected_app_state.read_grants_text(APP)
        assert (stored == '{"approveDeclared": true}') is checkout

    @pytest.mark.asyncio
    @pytest.mark.parametrize("source", ["", "/elsewhere"])
    async def test_the_update_sequence_refuses_a_source_with_in_place(
        self, tmp_path, monkeypatch, source
    ):
        _checkout(tmp_path, monkeypatch)
        status, body = await routes_install.apply_app_update(APP, source=source, in_place=True)
        assert (status, body["code"]) == (400, "invalid_in_place")
        assert _record().version == "1.0.0"


class TestUpdateRouteInPlace:
    @pytest.mark.asyncio
    async def test_activation_uses_the_approved_manifest_after_a_later_pull(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.apps.bridges import _registration_source

        folder = _checkout(tmp_path, monkeypatch)
        assert enable_app(APP).ok
        _pull(folder, "2.0.0")
        observed = []

        def register(name):
            manifest, _ = _registration_source(name)
            assert manifest is not None
            observed.append(("register", manifest.version))

        def start(name):
            manifest = get_app_manifest(name)
            assert manifest is not None
            observed.append(("start", manifest.version))

        async def on_enable(name, manifest):
            observed.append(("onEnable", manifest["version"]))
            return None, False

        monkeypatch.setattr(routes_mod, "stop_app_backend", lambda _: _pull(folder, "3.0.0"))
        monkeypatch.setattr(routes_mod, "register_app", register)
        monkeypatch.setattr(routes_mod, "start_app_backend", start)
        monkeypatch.setattr(routes_mod, "_run_on_enable_script", on_enable)
        async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
            response = await client.post(f"/api/apps/{APP}/update", json={"inPlace": True})
            assert response.status == 409
            body = {"inPlace": True, "permissionsConsent": (await response.json())["consent"]}
            response = await client.post(f"/api/apps/{APP}/update", json=body)
            assert response.status == 200, await response.text()
        assert observed == [("register", "2.0.0"), ("start", "2.0.0"), ("onEnable", "2.0.0")]
        live = get_app_manifest(APP)
        assert live is not None and live.version == "3.0.0"

    @pytest.mark.asyncio
    async def test_in_place_restarts_the_backend_and_keeps_every_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        folder = _checkout(tmp_path, monkeypatch)
        assert enable_app(APP).ok
        _pull(folder, "2.0.0")
        before = _files(folder)
        calls: list[str] = []
        monkeypatch.setattr(routes_mod, "register_app", lambda n: calls.append("register"))
        monkeypatch.setattr(routes_mod, "deregister_app", _deregister_into(calls))
        monkeypatch.setattr(routes_mod, "stop_app_backend", lambda n: calls.append("stop"))
        monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: calls.append("start"))

        async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
            # No approved manifest is left to compare with, so the first press asks
            # about everything that works at once, before anything stops.
            resp = await client.post(f"/api/apps/{APP}/update", json={"inPlace": True})
            asked = await resp.json()
            assert resp.status == 409, asked
            assert asked["code"] == update_ask.ASK_CODE
            assert calls == []
            body = {"inPlace": True, "permissionsConsent": asked["consent"]}
            resp = await client.post(f"/api/apps/{APP}/update", json=body)
            assert resp.status == 200, await resp.text()
        assert calls[:2] == ["stop", "deregister (agents kept)"], calls
        assert calls[-1] == "start", calls
        app = get_app(APP)
        assert app is not None and app["version"] == "2.0.0"
        assert _files(folder) == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("body", "code"),
        [
            ({"inPlace": True, "source": "/elsewhere"}, "invalid_in_place"),
            ({"inPlace": True, "source": ""}, "invalid_in_place"),
            ({"inPlace": "yes"}, "invalid_in_place"),
        ],
    )
    async def test_a_malformed_in_place_request_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: dict[str, Any], code: str
    ) -> None:
        _checkout(tmp_path, monkeypatch)
        async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
            resp = await client.post(f"/api/apps/{APP}/update", json=body)
            assert resp.status == 400
            assert (await resp.json())["code"] == code
        app = get_app(APP)
        assert app is not None and app["version"] == "1.0.0"

    @pytest.mark.asyncio
    async def test_in_place_over_a_plain_folder_refuses_before_anything_stops(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        folder = _checkout(tmp_path, monkeypatch)
        (folder / ".git").unlink()
        calls: list[str] = []
        monkeypatch.setattr(routes_mod, "stop_app_backend", lambda n: calls.append("stop"))

        async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
            resp = await client.post(f"/api/apps/{APP}/update", json={"inPlace": True})
            data = await resp.json()
        assert resp.status == 400, data
        assert data["code"] == NOT_A_CHECKOUT_CODE
        assert calls == []

    @pytest.mark.asyncio
    async def test_version_refusal_keeps_the_running_app(self, tmp_path, monkeypatch):
        folder = _checkout(tmp_path, monkeypatch)
        assert enable_app(APP).ok
        _pull(folder, "2.0.0", minKiroCrewVersion="999.0.0")
        calls = []
        monkeypatch.setattr(routes_mod, "stop_app_backend", lambda name: calls.append("stop"))
        monkeypatch.setattr(routes_mod, "deregister_app", _deregister_into(calls))
        monkeypatch.setattr(routes_mod, "start_app_backend", lambda name: calls.append("start"))
        async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
            response = await client.post(f"/api/apps/{APP}/update", json={"inPlace": True})
            body = await response.json()
        assert response.status == 400 and "999.0.0" in body["error"], body
        assert calls == []
        assert _record().version == "1.0.0"

    @pytest.mark.asyncio
    async def test_first_checkout_permission_snapshot_uses_only_stored_entries(
        self, tmp_path, monkeypatch
    ):
        folder = _checkout(tmp_path, monkeypatch)
        assert enable_app(APP).ok
        protected_app_state.write_grants_text(APP, '{"approveDeclared": true}')
        _pull(folder, "2.0.0", permissions={"api": ["/api/chat"]})
        async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
            response = await client.post(f"/api/apps/{APP}/update", json={"inPlace": True})
            body = await response.json()
            if response.status == 409:
                response = await client.post(
                    f"/api/apps/{APP}/update",
                    json={"inPlace": True, "permissionsConsent": body["consent"]},
                )
            assert response.status == 200, await response.text()
        stored = protected_app_state.read_grants_text(APP)
        assert stored is not None and json.loads(stored)["api"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("matches_manifest", [False, True])
    async def test_checkout_cron_file_survives_an_update(
        self, tmp_path, monkeypatch, matches_manifest
    ):
        from kiro_crew.apps.bridges import _cron_defs_from_manifest

        folder = _checkout(tmp_path, monkeypatch)
        assert enable_app(APP).ok
        cron_file = folder / "app-crons.json"
        if matches_manifest:
            cron = {"name": "refresh", "every": 3600, "agent": "helper", "message": "refresh"}
            _pull(folder, "2.0.0", crons=[cron], permissions={"cron": True})
            manifest = get_app_manifest(APP)
            assert manifest is not None
            definitions, _ = _cron_defs_from_manifest(APP, manifest)
            contents = (json.dumps(definitions) + "\n").encode()
        else:
            _pull(folder, "2.0.0")
            contents = b'[{"name":"locally edited"}]\n'
        cron_file.write_bytes(contents)
        async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
            response = await client.post(f"/api/apps/{APP}/update", json={"inPlace": True})
            body = await response.json()
            if response.status == 409:
                response = await client.post(
                    f"/api/apps/{APP}/update",
                    json={"inPlace": True, "permissionsConsent": body["consent"]},
                )
            assert response.status == (200 if matches_manifest else 400), await response.text()
            if not matches_manifest:
                assert "app-crons.json" in (await response.json())["error"]
                assert _record().version == "1.0.0"
        assert cron_file.read_bytes() == contents

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("removed", "steps"), [(1, 1), (0, 0)])
    async def test_a_pull_that_drops_the_last_mcp_server_reaches_open_chats(
        self, tmp_path, monkeypatch, removed, steps
    ):
        import kiro_crew.dashboard.handlers.template_server_request as tsr
        from kiro_crew.apps.bridges import RegistrationResult

        folder = _checkout(tmp_path, monkeypatch)
        assert enable_app(APP).ok
        _pull(folder, "2.0.0")
        reached: list[object] = []

        async def reach(request: object) -> int:
            reached.append(request)
            return 0

        monkeypatch.setattr(tsr, "_reach_sessions", reach)
        monkeypatch.setattr(
            routes_mod,
            "deregister_app",
            lambda name, keep_agents=False: RegistrationResult(mcp_removed=removed),
        )
        monkeypatch.setattr(routes_mod, "stop_app_backend", lambda name: None)
        monkeypatch.setattr(routes_mod, "start_app_backend", lambda name: None)
        async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
            response = await client.post(f"/api/apps/{APP}/update", json={"inPlace": True})
            body = await response.json()
            if response.status == 409:
                response = await client.post(
                    f"/api/apps/{APP}/update",
                    json={"inPlace": True, "permissionsConsent": body["consent"]},
                )
            assert response.status == 200, await response.text()
            assert "_mcp_removed" not in await response.json()
        assert len(reached) == steps

    def test_the_checkout_refusal_names_the_in_place_flag(self, tmp_path, monkeypatch):
        import socket

        folder = _checkout(tmp_path, monkeypatch)
        monkeypatch.setattr(socket, "AF_UNIX", getattr(socket, "AF_UNIX", 1), raising=False)
        refusal = manager_tree.git_checkout_obstruction(folder)
        assert f"kirocrew app update {APP} --in-place" in refusal

    def test_native_windows_is_not_sent_to_an_in_place_cli_it_cannot_run(
        self, tmp_path, monkeypatch
    ):
        import socket

        folder = _checkout(tmp_path, monkeypatch)
        monkeypatch.delattr(socket, "AF_UNIX", raising=False)
        refusal = manager_tree.git_checkout_obstruction(folder)
        assert "--in-place" not in refusal
        assert "remove the .git entry and update again" in refusal
