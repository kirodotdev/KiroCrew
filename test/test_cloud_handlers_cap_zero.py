"""The cloud preflight's 503 body for a host whose user-namespace cap reads as 0,
and for one whose AppArmor setting stops the sandbox, on the machine or in a container."""

from __future__ import annotations

import threading

import pytest
from test_cloud_handlers import _body, _posix_host, _req, _state  # noqa: F401

from kiro_crew.dashboard import handlers_cloud as hc


@pytest.mark.asyncio
class TestPreflightCapZeroRefusal:
    @pytest.mark.parametrize("kind", ["transient", "no_backend"])
    async def test_preflight_cap_zero_refusal_names_the_disabled_cap(
        self, tmp_path, monkeypatch, kind
    ):
        """A cap read as 0 is named for any kind, never as a limit a moment clears."""
        import kiro_crew.sandbox
        from kiro_crew.sandbox import SandboxUnavailableError

        def _refused(p, r):
            raise SandboxUnavailableError(
                "refused",
                kind=kind,
                detail="probe",
                remedy=kiro_crew.sandbox.REMEDY_USERNS_CAP_ZERO,
            )

        monkeypatch.setattr(hc.iam, "reachability_check", _refused)
        resp = await hc.api_cloud_preflight(
            _req("GET", "/api/cloud/preflight", state=_state(tmp_path))
        )
        assert resp.status == 503
        body = _body(resp)
        assert body["code"] == "sandbox_unavailable"
        assert body["kind"] == kind
        assert body["detail"] == "probe"
        assert body["remedy"] == "userns_cap_zero"
        assert "user.max_user_namespaces=0" in body["error"]
        assert "kirocrew doctor" in body["error"]
        assert "credentials were not checked" in body["error"]
        error = body["error"].lower()
        for phrase in ("temporary", "try again", "in a moment"):
            assert phrase not in error, phrase


@pytest.mark.asyncio
class TestPreflightAppArmorRefusal:
    @pytest.mark.parametrize(
        "appimage, command",
        [
            (None, "kirocrew service install"),
            (
                "/opt/Kiro Crew.AppImage",
                "/opt/kc/bin/kirocrew sandbox install-profile --path '/opt/Kiro Crew.AppImage'",
            ),
        ],
    )
    async def test_preflight_apparmor_refusal_gives_the_fix_for_this_launch(
        self, tmp_path, monkeypatch, appimage, command
    ):
        """An AppArmor denial carries the install guide's fix, not a pointer to doctor."""
        from kiro_crew.sandbox import REMEDY_APPARMOR_USERNS, SandboxUnavailableError

        def _refused(p, r):
            raise SandboxUnavailableError(
                "refused", kind="no_backend", detail="probe", remedy=REMEDY_APPARMOR_USERNS
            )

        monkeypatch.setattr(hc.iam, "reachability_check", _refused)
        if appimage is None:
            monkeypatch.delenv("APPIMAGE", raising=False)
        else:
            monkeypatch.setenv("APPIMAGE", appimage)
        loop_thread = threading.get_ident()

        def _cli() -> str:
            # The lookup reads the AppImage mount, so it stays off the event loop.
            assert threading.get_ident() != loop_thread
            return "/opt/kc/bin/kirocrew"

        monkeypatch.setattr("kiro_crew.sandbox._bundled_cli_invocation", _cli)
        resp = await hc.api_cloud_preflight(
            _req("GET", "/api/cloud/preflight", state=_state(tmp_path))
        )
        assert resp.status == 503
        body = _body(resp)
        assert body["remedy"] == "apparmor_userns"
        assert body.get("fix_command") == command
        assert f"Run `{command}`" in body["error"]
        assert "kirocrew doctor" not in body["error"]
        assert "credentials were not checked" in body["error"]

    async def test_preflight_in_a_container_points_to_the_fix_on_its_host(
        self, tmp_path, monkeypatch
    ):
        """No command on this machine lifts the host's restriction, so none is offered."""
        from kiro_crew import sandbox

        def _refused(p, r):
            raise sandbox.SandboxUnavailableError(
                "refused", kind="no_backend", detail="probe", remedy="container_apparmor_userns"
            )

        monkeypatch.setattr(hc.iam, "reachability_check", _refused)
        resp = await hc.api_cloud_preflight(
            _req("GET", "/api/cloud/preflight", state=_state(tmp_path))
        )
        assert resp.status == 503
        body = _body(resp)
        assert body["remedy"] == "container_apparmor_userns"
        assert body["fix_command"] is None
        assert "docker.md#hosts-that-restrict-user-namespaces" in body["error"]
        assert "service install" not in body["error"]
        assert "credentials were not checked" in body["error"]
