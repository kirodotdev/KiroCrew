"""An LTS build never asks the user to install kiro-cli or to run ``kiro-cli login``.

RFC crew-lts-edition D4. Each server-side change is pinned twice: what an LTS
build now says, and that the ``oss`` build says exactly what it said before.
The sign-in resolver's text is pinned in ``test_lts_sign_in.py``; the setup
gate's screens in ``website/src/test/KiroPrerequisiteGate.kasBundle.test.tsx``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from kiro_prerequisite_helpers import _agents_dir_never_the_real_home  # noqa: F401
from kiro_prerequisite_helpers import _isolate_agent_specs  # noqa: F401
from kiro_prerequisite_helpers import _no_audit

from kiro_crew import cli_setup
from kiro_crew.dashboard.handlers.kiro_prerequisite import api_kiro_prerequisite_status
from kiro_crew.kiro_prerequisite import KiroPrerequisiteService


def _edition(monkeypatch: pytest.MonkeyPatch, lts: bool) -> None:
    monkeypatch.setattr("kiro_crew.edition.EDITION", "lts" if lts else "oss")


def _service(tmp_path: Path) -> KiroPrerequisiteService:
    return KiroPrerequisiteService(
        platform_name="linux",
        environ={"HOME": str(tmp_path), "PATH": ""},
        home=tmp_path,
        audit_writer=_no_audit,
    )


class TestSnapshotNamesTheBundleRoute:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", [True, False])
    async def test_an_lts_snapshot_carries_the_route(self, tmp_path, monkeypatch, route) -> None:
        _edition(monkeypatch, lts=True)
        # An LTS process reads the sandbox floor from its booted governance
        # context, which this unit test does not boot.
        monkeypatch.setattr("kiro_crew.sandbox._governance_sandbox_floor", lambda: None)
        monkeypatch.setattr(
            KiroPrerequisiteService, "_kas_bundle_route", staticmethod(lambda: route)
        )

        snapshot = await _service(tmp_path).snapshot()

        assert snapshot["kas_bundle_route"] is route
        assert snapshot["kiro_cli_offered"] is False

    @pytest.mark.asyncio
    async def test_an_oss_snapshot_that_runs_kiro_cli_keeps_its_shape(
        self, tmp_path, monkeypatch
    ) -> None:
        _edition(monkeypatch, lts=False)
        monkeypatch.setattr(
            "kiro_crew.kiro_prerequisite_probe._kiro_cli_outside_installation", lambda: False
        )

        def never() -> bool:
            raise AssertionError("this oss snapshot must not resolve the KAS route")

        monkeypatch.setattr(KiroPrerequisiteService, "_kas_bundle_route", staticmethod(never))

        snapshot = await _service(tmp_path).snapshot()

        assert "kas_bundle_route" not in snapshot
        assert "kiro_cli_offered" not in snapshot
        assert "kiro_cli_unused" not in snapshot

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", [True, False])
    async def test_an_oss_snapshot_where_nothing_runs_kiro_cli_says_so(
        self, tmp_path, monkeypatch, route
    ) -> None:
        # First run included: no selectable harness runs kiro-cli, so the gate
        # shows no kiro-cli screen. Only LTS stops offering Kiro CLI.
        _edition(monkeypatch, lts=False)
        monkeypatch.setattr(
            "kiro_crew.kiro_prerequisite_probe._kiro_cli_outside_installation", lambda: True
        )
        monkeypatch.setattr(
            KiroPrerequisiteService, "_kas_bundle_route", staticmethod(lambda: route)
        )

        snapshot = await _service(tmp_path).snapshot()

        assert snapshot["initial_setup_complete"] is False
        assert snapshot["kiro_cli_unused"] is True
        assert snapshot["kas_bundle_route"] is route
        assert "kiro_cli_offered" not in snapshot


class TestNonOwnerPayload:
    @staticmethod
    async def _non_owner_body(tmp_path: Path, monkeypatch, snapshot: dict[str, Any]) -> dict:
        service = _service(tmp_path)

        async def fixed(*, force: bool = False, coalesce: bool = False) -> dict[str, Any]:
            del force, coalesce
            return snapshot

        monkeypatch.setattr(service, "snapshot", fixed)
        app = web.Application()
        app["state"] = SimpleNamespace(owner_id="configured-owner")
        app["kiro_prerequisite_service"] = service
        request = make_mocked_request("GET", "/api/kiro-prerequisite", app=app)
        request["user"] = "allowed-user"
        request["app"] = ""
        response = await api_kiro_prerequisite_status(request)
        assert response.status == 200
        return json.loads(response.body)

    @pytest.mark.asyncio
    async def test_the_lts_route_reaches_a_non_owner(self, tmp_path, monkeypatch) -> None:
        body = await self._non_owner_body(
            tmp_path,
            monkeypatch,
            {"ready": False, "kiro_cli_offered": False, "kas_bundle_route": True},
        )
        assert body["setup_allowed"] is False
        assert body["kas_bundle_route"] is True
        assert body["kiro_cli_offered"] is False

    @pytest.mark.asyncio
    async def test_an_oss_engine_only_state_reaches_a_non_owner(
        self, tmp_path, monkeypatch
    ) -> None:
        # The OSS facts pass through as they are: no LTS ``kiro_cli_offered``.
        body = await self._non_owner_body(
            tmp_path,
            monkeypatch,
            {"ready": False, "kiro_cli_unused": True, "kas_bundle_route": True},
        )
        assert body["kiro_cli_unused"] is True
        assert body["kas_bundle_route"] is True
        assert "kiro_cli_offered" not in body

    @pytest.mark.asyncio
    async def test_a_failed_lts_probe_still_carries_the_route(self, tmp_path, monkeypatch) -> None:
        _edition(monkeypatch, lts=True)
        monkeypatch.setattr("kiro_crew.agent_sdk.kas_bundle.kas_bundle_route", lambda: True)
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.kiro_prerequisite.login_screen_required",
            lambda _app: False,
        )
        service = _service(tmp_path)

        async def broken(*, force: bool = False, coalesce: bool = False) -> dict[str, Any]:
            raise OSError("marker write failed")

        monkeypatch.setattr(service, "snapshot", broken)
        app = web.Application()
        app["state"] = SimpleNamespace(owner_id="configured-owner")
        app["kiro_prerequisite_service"] = service
        request = make_mocked_request("GET", "/api/kiro-prerequisite", app=app)
        request["user"] = "allowed-user"
        request["app"] = ""
        body = json.loads((await api_kiro_prerequisite_status(request)).body)
        assert body["kas_bundle_route"] is True
        assert body["kiro_cli_offered"] is False
        # The owner reads that the status could not be read, so the gate shows the
        # error before any sandbox or spec fact the fallback cannot know.
        owner = make_mocked_request("GET", "/api/kiro-prerequisite", app=app)
        owner["user"] = "configured-owner"
        owner["app"] = ""
        body = json.loads((await api_kiro_prerequisite_status(owner)).body)
        assert body["status_check_failed"] is True
        assert "marker write failed" in body["probe_error"]

    @pytest.mark.asyncio
    async def test_an_oss_non_owner_payload_keeps_its_shape(self, tmp_path, monkeypatch) -> None:
        body = await self._non_owner_body(tmp_path, monkeypatch, {"ready": False})
        assert body["setup_allowed"] is False
        assert "kas_bundle_route" not in body


class TestSetupPrerequisites:
    @staticmethod
    def _run(monkeypatch, capsys, *, lts: bool) -> str:
        _edition(monkeypatch, lts=lts)
        monkeypatch.setattr(cli_setup.shutil, "which", lambda _name: None)
        monkeypatch.setattr(cli_setup.kas_bundle, "kas_bundle_route", lambda: False)
        monkeypatch.setattr(cli_setup, "_crew_signed_in", lambda: False)
        assert cli_setup._ensure_prerequisites() is True
        return capsys.readouterr().out

    def test_lts_setup_never_asks_for_kiro_cli(self, monkeypatch, capsys) -> None:
        assert "kiro-cli" not in self._run(monkeypatch, capsys, lts=True)

    def test_a_signed_out_setup_prints_the_sign_in_hint(self, monkeypatch, capsys) -> None:
        """The real check: ``engine_sign_in`` answers ``NONE`` when nobody is signed in
        (never ``None``), and setup then prints the hint."""
        from kiro_crew.agent_sdk import engine_sign_in as signin

        _edition(monkeypatch, lts=False)
        monkeypatch.setattr(cli_setup.shutil, "which", lambda _name: None)
        monkeypatch.setattr(
            signin, "engine_sign_in", lambda **_k: signin.EngineSignIn(signin.NONE, "", False)
        )
        assert cli_setup._crew_signed_in() is False
        assert cli_setup._ensure_prerequisites() is True
        assert "kirocrew kas login" in capsys.readouterr().out

    def test_a_fresh_oss_setup_names_crews_sign_in_not_kiro_cli(self, monkeypatch, capsys) -> None:
        """Every KAS chat reads Crew's own sign-in, so a fresh install with no kiro-cli
        is sent to that sign-in, never told to install or sign in to kiro-cli."""
        out = self._run(monkeypatch, capsys, lts=False)
        assert "kiro-cli" not in out
        assert "kirocrew kas login" in out
