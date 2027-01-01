"""``renew`` under an ``approval_modes`` deny of ``yolo``: it arms nothing.

Split from ``test_approval_modes_enforcement`` (file line cap); its isolation
fixture and ceiling-install helpers are reused.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from test_approval_modes_enforcement import (  # noqa: F401  (_isolate: autouse fixture)
    _deny,
    _install_no_policy,
    _install_unrelated_ceiling,
    _isolate,
)


class TestRenewDoesNotArmAGrantWhilePolicyDenies:
    """``renew`` re-arms a grant that lapsed in the last five minutes.

    A deny revokes a LIVE grant when its ceiling installs, but a grant that already
    reached its deadline is not one to revoke: ``revoke_for_policy`` reads ``_active``,
    which lazy expiry cleared, and the lapsed deadline that keeps the grace window
    open is left alone. ``renew`` decided on that deadline without reading policy, so
    under a deny it answered "renewed" and armed a grant that never passed the gate:
    masked while the deny held, live as soon as a ceiling permitted ``yolo`` again.
    """

    def _lapsed_in_grace(self, monkeypatch):
        """A grant that reached its own deadline one second ago, policy permitting."""
        from kiro_crew import platform_compat
        from kiro_crew import safety_override as so

        _install_no_policy()
        so.reset_singleton()
        monkeypatch.setattr(so, "sel", lambda: MagicMock())
        override = so.safety_override()
        assert override.activate("slack").active is True
        with override._lock:
            override._expires_at = platform_compat.deadline_now() - 1.0
        assert override.is_active() is False, "lazy expiry reconciles the lapse"
        assert override.has_grant() is False
        return so, override

    def _assert_not_armed(self, override, deadline_before: float) -> None:
        with override._lock:
            assert override._active is False, "a renew under a deny must not arm the grant"
            assert (
                override._expires_at == deadline_before
            ), "a renew under a deny must not give the grant a new deadline"

    def test_a_lapsed_grant_is_not_rearmed_and_a_later_permit_finds_nothing(self, monkeypatch):
        """The reported sequence: lapse, deny, renew within grace, permit."""
        so, override = self._lapsed_in_grace(monkeypatch)
        with override._lock:
            deadline_before = override._expires_at

        _deny("yolo")
        result = override.renew("slack")

        assert result.renewed is False, "a renew under a deny must be refused"
        assert result.reason == "not_active", "the shape every caller already answers"
        assert result.ttl == 0
        self._assert_not_armed(override, deadline_before)

        _install_no_policy()
        assert (
            override.is_active() is False
        ), "a grant that never passed the policy gate must not be live once the deny lifts"
        assert override.remaining_secs() == 0

    def test_the_refusal_is_audited(self, monkeypatch):
        so, override = self._lapsed_in_grace(monkeypatch)
        _deny("yolo")
        recorded: list[dict] = []
        fake_sel = MagicMock()
        fake_sel.log_api_access = lambda **kw: recorded.append(kw)
        monkeypatch.setattr(so, "sel", lambda: fake_sel)

        assert override.renew("slack").renewed is False

        # One refusal row, and no "renewed" row for an extension that did not happen.
        assert [r["outcome"] for r in recorded] == ["denied"]
        assert recorded[0]["operation"] == "safety_override:renew"
        assert "approval_modes" in recorded[0]["resources"]

    def test_a_deny_installed_during_the_renew_audit_is_not_committed_past(self, monkeypatch):
        """The gate is a check and the commit is the act, with the audit write between.

        The deny lands after the gate passed. Its revocation finds no grant, because
        this one is still lapsed, so only the read under the lock can refuse.
        """
        so, override = self._lapsed_in_grace(monkeypatch)
        with override._lock:
            deadline_before = override._expires_at
        real = so.SafetyOverride._log_sel
        fired: list[str] = []

        def _log_sel(self, **kw):
            if kw.get("critical") and not fired:
                fired.append(kw.get("operation", ""))
                _deny("yolo")
            return real(self, **kw)

        monkeypatch.setattr(so.SafetyOverride, "_log_sel", _log_sel)

        result = override.renew("slack")

        assert fired == ["safety_override:renew"], "the deny must land during the audit"
        assert result.renewed is False
        assert result.reason == "not_active"
        self._assert_not_armed(override, deadline_before)

        _install_no_policy()
        assert override.is_active() is False

    @pytest.mark.parametrize("permanent", [False, True], ids=["timed", "declared"])
    def test_a_masked_live_grant_is_not_extended(self, monkeypatch, permanent):
        """The floor for a teardown that did not complete: the verdict denies, the grant stands."""
        from kiro_crew import safety_override as so

        _install_no_policy()
        so.reset_singleton()
        monkeypatch.setattr(so, "sel", lambda: MagicMock())
        override = so.safety_override()
        if permanent:
            assert override.activate_declared().active is True
        else:
            assert override.activate("slack").active is True
        with override._lock:
            deadline_before = override._expires_at
        monkeypatch.setattr(so, "_yolo_policy_permitted", False)
        monkeypatch.setattr(so, "_yolo_policy_resolved", True)

        result = override.renew("slack")

        assert result.renewed is False
        assert result.reason == "not_active"
        with override._lock:
            assert override._expires_at == deadline_before
            assert override._last_renewed_by == ""

    def test_a_deny_landing_during_the_duration_read_is_not_answered_renewed(self, monkeypatch):
        """The verdict is withdrawn before the revocation runs, so a declared grant still stands."""
        from kiro_crew import safety_override as so

        _install_no_policy()
        so.reset_singleton()
        recorded: list[dict] = []
        fake_sel = MagicMock()
        fake_sel.log_api_access = lambda **kw: recorded.append(kw)
        monkeypatch.setattr(so, "sel", lambda: fake_sel)
        override = so.safety_override()
        assert override.activate_declared().active is True
        recorded.clear()

        def _withdraw_the_verdict() -> tuple[int, bool]:
            monkeypatch.setattr(so, "_yolo_policy_permitted", False)
            return 3600, False

        override.duration_resolver = _withdraw_the_verdict

        result = override.renew("slack")

        assert result.renewed is False
        assert result.reason == "not_active"
        assert [r["outcome"] for r in recorded] == ["denied"]
        assert "approval_modes" in recorded[0]["resources"]

    @pytest.mark.parametrize("lapsed", [True, False], ids=["in-grace", "live"])
    def test_renew_still_works_while_policy_permits(self, monkeypatch, lapsed):
        """The gate must not make renewal unreachable, under a ceiling that permits."""
        from kiro_crew import safety_override as so

        if lapsed:
            override = self._lapsed_in_grace(monkeypatch)[1]
        else:
            _install_no_policy()
            so.reset_singleton()
            monkeypatch.setattr(so, "sel", lambda: MagicMock())
            override = so.safety_override()
            assert override.activate("slack").active is True
        _install_unrelated_ceiling()

        result = override.renew("slack")

        assert result.renewed is True
        assert result.ttl > 0
        assert override.is_active() is True

    @pytest.mark.asyncio
    async def test_the_shared_yolo_command_answers_not_active(self, monkeypatch):
        """What the owner reads: ``/yolo renew`` under a deny says the grant is not active."""
        from kiro_crew.messaging import commands

        so, override = self._lapsed_in_grace(monkeypatch)
        monkeypatch.setattr(commands, "sel", lambda: MagicMock())
        _deny("yolo")

        reply = await commands.run_yolo_command(
            "renew",
            source="telegram",
            caller="telegram:1",
            caller_is_owner=True,
            phrasing=commands.YOLO_PHRASING_PLAIN,
            settings_refusal=lambda _caller, _source, _resource: "",
        )

        assert reply == "🔴 YOLO is not active — use /yolo on first."
        assert override.has_grant() is False
