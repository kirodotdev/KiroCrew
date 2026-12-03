"""The cloud preflight's 503 body for a host whose user-namespace cap reads as 0,
and for one whose AppArmor setting denies the sandbox."""

from __future__ import annotations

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

    async def test_preflight_apparmor_refusal_names_service_install(self, tmp_path, monkeypatch):
        """An AppArmor userns denial names its fix, not a pointer to doctor."""
        import kiro_crew.sandbox
        from kiro_crew.sandbox import SandboxUnavailableError

        def _refused(p, r):
            raise SandboxUnavailableError(
                "refused",
                kind="no_backend",
                detail="unshare(NEWNS) failed: errno 1",
                remedy=kiro_crew.sandbox.REMEDY_APPARMOR_USERNS,
            )

        monkeypatch.setattr(hc.iam, "reachability_check", _refused)
        resp = await hc.api_cloud_preflight(
            _req("GET", "/api/cloud/preflight", state=_state(tmp_path))
        )
        assert resp.status == 503
        body = _body(resp)
        assert body["code"] == "sandbox_unavailable"
        assert body["remedy"] == "apparmor_userns"
        assert "`kirocrew service install` (it needs sudo)" in body["error"]
        assert "credentials were not checked" in body["error"]
        assert "kirocrew doctor" not in body["error"]

    @pytest.mark.parametrize("floor", [False, True])
    async def test_preflight_says_whether_a_floor_overrides_the_optout(
        self, tmp_path, monkeypatch, floor
    ):
        """A governance ``sandbox.min_level`` floor makes the opt-out powerless."""
        import kiro_crew.sandbox
        from kiro_crew.dashboard.handlers import kiro_prerequisite
        from kiro_crew.sandbox import SandboxUnavailableError

        def _refused(p, r):
            raise SandboxUnavailableError(
                "refused",
                kind="no_backend",
                detail="probe",
                remedy=kiro_crew.sandbox.REMEDY_APPARMOR_USERNS,
            )

        monkeypatch.setattr(hc.iam, "reachability_check", _refused)
        monkeypatch.setattr(kiro_prerequisite, "unsandboxed_optout_effective", lambda: not floor)
        resp = await hc.api_cloud_preflight(
            _req("GET", "/api/cloud/preflight", state=_state(tmp_path))
        )
        assert resp.status == 503
        assert _body(resp)["unsandboxed_optout"] == ("overridden" if floor else "available")


def test_the_optout_check_follows_the_governance_floor(monkeypatch):
    """The check the preflight sends is false under a ``sandbox.min_level`` floor."""
    import kiro_crew.sandbox
    from kiro_crew.config import loader
    from kiro_crew.dashboard.handlers import kiro_prerequisite

    monkeypatch.setattr(loader, "unsandboxed_exec_platform_default", lambda: False)
    monkeypatch.setattr(kiro_crew.sandbox, "_floor_mandates_sandbox", lambda floor: True)
    assert kiro_prerequisite.unsandboxed_optout_effective() is False
    monkeypatch.setattr(kiro_crew.sandbox, "_floor_mandates_sandbox", lambda floor: False)
    assert kiro_prerequisite.unsandboxed_optout_effective() is True
