"""``sandbox.applied_sandbox_state`` reports what a spawn gets, not the stored setting.

Settings -> Security draws its Process Sandbox row from this verdict, so each case
pins one branch of ``wrap_argv`` the row has to tell apart: the tier is off, a tier
is in force, a governed floor raised it, the host cannot build a sandbox and spawns
run without one, and the host cannot build one and spawns are refused.
"""

from __future__ import annotations

import pytest

from kiro_crew import sandbox


def _pin(
    monkeypatch: pytest.MonkeyPatch,
    *,
    backend: str = "namespace",
    floor: str | None = None,
    unsandboxed_exec: bool = False,
    inside: bool = False,
) -> None:
    """Pin every input ``applied_sandbox_state`` reads, so no case probes this host."""
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: floor)
    monkeypatch.setattr(sandbox, "_inside_kirocrew_sandbox", lambda: inside)
    monkeypatch.setattr(sandbox, "_macos_sandbox_state", lambda: None)
    monkeypatch.setattr(sandbox, "detect_backend", lambda **_: backend)
    monkeypatch.setattr(sandbox, "_allow_unsandboxed_exec", lambda: unsandboxed_exec)


def test_off_is_reported_as_off_even_where_the_host_can_sandbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pin(monkeypatch, backend="namespace")
    assert sandbox.applied_sandbox_state("off") == {
        "state": "off",
        "tier": "off",
        "raised_by_policy": False,
    }


@pytest.mark.parametrize(
    ("configured", "tier"),
    [("auto", "standard"), ("standard", "standard"), ("strict", "strict")],
)
def test_a_tier_the_host_can_build_is_enforced(
    monkeypatch: pytest.MonkeyPatch, configured: str, tier: str
) -> None:
    _pin(monkeypatch, backend="namespace")
    assert sandbox.applied_sandbox_state(configured) == {
        "state": "enforced",
        "tier": tier,
        "raised_by_policy": False,
    }


def test_a_governed_floor_raises_an_off_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    _pin(monkeypatch, backend="namespace", floor="strict")
    assert sandbox.applied_sandbox_state("off") == {
        "state": "enforced",
        "tier": "strict",
        "raised_by_policy": True,
    }


def test_a_floor_the_setting_already_meets_is_not_a_raise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pin(monkeypatch, backend="namespace", floor="standard")
    assert sandbox.applied_sandbox_state("strict")["raised_by_policy"] is False


def test_no_backend_with_unsandboxed_exec_permitted_is_unenforced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The setting says a tier; the spawn runs with no sandbox. It must not read as on."""
    _pin(monkeypatch, backend="none", unsandboxed_exec=True)
    assert sandbox.applied_sandbox_state("auto") == {
        "state": "unenforced",
        "tier": "standard",
        "raised_by_policy": False,
    }


def test_no_backend_without_the_permission_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _pin(monkeypatch, backend="none", unsandboxed_exec=False)
    assert sandbox.applied_sandbox_state("auto")["state"] == "refused"


def test_a_mandating_floor_outranks_the_unsandboxed_exec_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``wrap_argv`` refuses here whatever the opt-in says, so the row says refused."""
    _pin(monkeypatch, backend="none", unsandboxed_exec=True, floor="standard")
    assert sandbox.applied_sandbox_state("auto")["state"] == "refused"


@pytest.mark.parametrize(("exported", "tier"), [("strict", "strict"), ("", "standard")])
def test_inside_a_crew_sandbox_the_outer_tier_is_the_one_in_force(
    monkeypatch: pytest.MonkeyPatch, exported: str, tier: str
) -> None:
    """A nested spawn passes through: no backend is asked, the outer tier confines it."""
    _pin(monkeypatch, backend="none", inside=True)
    monkeypatch.setenv(sandbox._IN_SANDBOX_LEVEL_VAR, exported)
    state = sandbox.applied_sandbox_state("auto")
    assert (state["state"], state["tier"]) == ("enforced", tier)


@pytest.mark.parametrize(
    ("configured", "state", "tier"),
    [("off", "off", "off"), ("strict", "enforced", "strict")],
)
def test_the_posture_snapshot_carries_the_state_at_the_configured_tier(
    monkeypatch: pytest.MonkeyPatch, configured: str, state: str, tier: str
) -> None:
    """The host can sandbox here, so the answer follows the stored tier and nothing else."""
    from kiro_crew.security_posture import build_posture_snapshot

    _pin(monkeypatch, backend="namespace")
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: configured)
    assert build_posture_snapshot()["sandbox"] == {
        "state": state,
        "tier": tier,
        "raised_by_policy": False,
    }


def test_an_unreadable_state_degrades_to_none_and_keeps_the_controls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.security_posture import build_posture_snapshot

    def boom(configured: str) -> dict[str, object]:
        raise RuntimeError("state unavailable")

    monkeypatch.setattr(sandbox, "applied_sandbox_state", boom)
    snapshot = build_posture_snapshot()
    assert snapshot["sandbox"] is None
    assert snapshot["controls"]
