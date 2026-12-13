"""``permissions.unattended`` (seam level 44): declared, shown at install, held on an update.

An app that declares it may run a pooled agent task unattended
(``apps/agent_turn_unattended.py``). What is pinned here is the declaration's own life,
the shape ``permissions.members`` set (``apps/flag_grant.py`` is now the reading both
share): only the literal ``true`` declares it, it is an explicit-only staged grant family
an install approves and an update that adds it holds for the owner, the reading refuses in
order (not declared, not approved, not enabled) and refuses when it cannot read, the trust
prompt and the install summary show it, an adopted copy may declare it only where the wheel
copy does, and a task's grant (``worker_auto_approve.hold_turn_grant``) is the
``SafetyOverride`` scoped grant every app teardown ends.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import safety_override as so_mod
from kiro_crew.apps import flag_grant, host_exec_grants, manager, point_grants, unattended_grant
from kiro_crew.apps import worker_auto_approve as waa
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.config.resolution import reset_degraded_observations

APP = "unattended-app"
UNATTENDED = unattended_grant.UNATTENDED
#: A grant lifetime no case waits on.
TTL = 900


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch, sel_private_root):
    """Every test writes into its own data home and SEL root, with a fresh override."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "config.json").write_text("{}", encoding="utf-8")
    reset_degraded_observations()
    so_mod.reset_yolo_policy_state()
    so_mod.reset_singleton()
    _floor_monkeypatch.setattr(waa, "_held", {})
    yield
    so_mod.reset_yolo_policy_state()
    so_mod.reset_singleton()
    reset_degraded_observations()


def _manifest(**perms: Any) -> AppManifest:
    return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})


def _app_source(tmp_path: Path, sub: str, *, version: str, declare: bool) -> Path:
    src = tmp_path / sub / APP
    src.mkdir(parents=True)
    permissions: dict[str, Any] = {"storage": True}
    if declare:
        permissions["unattended"] = True
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Unattended App",
        "description": "Runs its own agents unattended",
        "author": "tester",
        "permissions": permissions,
    }
    (src / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    return src


@pytest.fixture()
def installs(monkeypatch) -> None:
    """Third-party installs allowed and the owner's enable standing, as after a trust."""
    from kiro_crew.apps import execution as execution_mod

    monkeypatch.setattr(execution_mod, "third_party_execution_allowed", lambda: True)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda n: True)


# ── the declaration ─────────────────────────────────────────────────────────


def test_only_the_literal_true_declares_it() -> None:
    for loose in ("true", 1, None):
        assert Permissions.from_dict({"unattended": loose}).unattended is False
    declared = Permissions.from_dict({"unattended": True})
    assert declared.unattended is True and declared.to_dict() == {"unattended": True}


def test_the_grant_is_an_explicit_only_staged_family() -> None:
    family = unattended_grant.GRANT_FAMILY
    assert family in point_grants.point_grant_families()
    assert family in point_grants.explicit_only_grant_families()
    assert unattended_grant.unattended_grant_entries({"unattended": True}) == {
        family: [unattended_grant.GRANT_ENTRY]
    }
    for loose in ({"unattended": "true"}, {"unattended": 1}, {}):
        assert unattended_grant.unattended_grant_entries(loose) == {family: []}


def test_an_update_that_adds_it_waits_for_the_owner(tmp_path, installs) -> None:
    from kiro_crew.apps.manager import (
        approved_manifest_permissions,
        enable_app,
        get_app,
        install_app,
        update_app,
    )

    installed = install_app(_app_source(tmp_path, "v1", version="1.0.0", declare=False))
    assert installed.ok, installed.error
    assert enable_app(APP).ok
    assert UNATTENDED.refusal(APP) == flag_grant.NOT_DECLARED
    assert "unattendedGrant" not in (get_app(APP) or {})
    updated = update_app(_app_source(tmp_path, "v2", version="2.0.0", declare=True))
    assert updated.ok, updated.error
    row = get_app(APP)
    assert row is not None and row["unattendedGrant"] == {"approved": False, "staged": True}
    assert UNATTENDED.refusal(APP) == flag_grant.NOT_APPROVED
    # The flag stays a flag in the hook context; every task reads the approval itself.
    assert approved_manifest_permissions(row)["unattended"] is True

    consent = {unattended_grant.GRANT_FAMILY: [unattended_grant.GRANT_ENTRY]}
    approved = enable_app(APP, grants_consent=consent)
    assert approved.ok, approved.error
    assert get_app(APP)["unattendedGrant"] == {"approved": True, "staged": False}
    assert UNATTENDED.refusal(APP) == ""


def test_an_install_approves_what_its_trust_prompt_showed(tmp_path, installs) -> None:
    from kiro_crew.apps.manager import enable_app, get_app, install_app

    installed = install_app(_app_source(tmp_path, "v1", version="1.0.0", declare=True))
    assert installed.ok, installed.error
    assert enable_app(APP).ok
    assert get_app(APP)["unattendedGrant"] == {"approved": True, "staged": False}
    assert UNATTENDED.refusal(APP) == ""


def test_the_reading_refuses_in_order_and_when_it_cannot_read(monkeypatch) -> None:
    state: dict[str, Any] = {"declares": True, "approved": True, "enabled": True}

    def _live(name: str) -> AppManifest | None:
        return _manifest(unattended=True) if state["declares"] else _manifest()

    monkeypatch.setattr(manager, "get_app_manifest", _live)
    monkeypatch.setattr(
        manager,
        "staged_app_grants",
        lambda _n, _f, read: list(read()) if state["approved"] else [],
    )
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda _n: state["enabled"])
    assert UNATTENDED.refusal(APP) == ""
    state["enabled"] = False
    assert UNATTENDED.refusal(APP) == flag_grant.NOT_ENABLED
    state["approved"] = False
    assert UNATTENDED.refusal(APP) == flag_grant.NOT_APPROVED
    state["declares"] = False
    assert UNATTENDED.refusal(APP) == flag_grant.NOT_DECLARED

    def _unreadable(_name: str) -> None:
        raise OSError("record unreadable")

    monkeypatch.setattr(manager, "get_app_manifest", _unreadable)
    assert UNATTENDED.refusal(APP) == flag_grant.NOT_ENABLED


def test_the_trust_prompt_and_the_install_summary_show_it() -> None:
    disclosed = _disclosed_permissions_manifest({"permissions": {"unattended": True}})
    assert disclosed is not None and disclosed["permissions"]["unattended"] is True
    for value in ("true", False):
        disclosed = _disclosed_permissions_manifest({"permissions": {"unattended": value}})
        assert "unattended" not in ((disclosed or {}).get("permissions") or {})
    summary = format_permissions_summary(_manifest(unattended=True))
    assert "Unattended:" in summary and "never asked" in summary
    assert "Unattended:" not in format_permissions_summary(_manifest())


def test_an_adopted_copy_may_declare_it_only_where_the_wheel_copy_does() -> None:
    def _baseline(**perms: Any) -> GrantBaseline:
        return GrantBaseline(permissions=Permissions.from_dict(perms), grants=None, approved=None)

    adopted = _manifest(unattended=True)
    assert widening_refusal(adopted, _baseline()) == "permission_widening"
    assert widening_refusal(adopted, _baseline(unattended=True)) is None
    assert widening_refusal(_manifest(), _baseline(unattended=True)) is None


# ── a task's grant ──────────────────────────────────────────────────────────


def _live(scope: str) -> bool:
    return so_mod.safety_override().scope_remaining_secs(scope) > 0


def _hold(name: str, holds: Any) -> str:
    """``hold_turn_grant`` with the one lifetime every case uses, which no case waits on."""
    hold = waa.hold_turn_grant
    return hold(APP, name, ttl_secs=TTL, holds=holds)  # flake-ok: a grant lifetime, not waited on


def test_a_task_grant_is_a_scoped_override_in_its_own_namespace() -> None:
    scope = _hold("task-1a2b", lambda _app: True)
    assert scope == "app:unattended-app:turn:task-1a2b:autoapprove"
    assert scope != waa.grant_scope(APP, "task-1a2b")
    assert waa.turn_grant_live(scope) is True and _live(scope)
    waa.release_turn_grant(APP, scope)
    assert waa.turn_grant_live(scope) is False
    assert waa.turn_grant_live("") is False


def test_no_task_grant_without_the_seams_own_reading() -> None:
    assert _hold("task-1", lambda _app: False) == ""
    assert waa._held == {}


def test_a_task_grant_minted_while_a_disable_lands_is_released() -> None:
    answers = iter([True, False])
    scope = waa.turn_scope(APP, "task-1")
    assert _hold("task-1", lambda _app: next(answers)) == ""
    assert not _live(scope) and waa._held == {}


@pytest.mark.parametrize("stop", ["opens_during_the_mint", "is_open_before_it"])
def test_a_task_grant_is_not_left_behind_by_a_stop_of_the_app(monkeypatch, stop: str) -> None:
    """A teardown's revoke can run before a racing mint registers its scope."""
    from kiro_crew.apps import sandboxed_child_host

    states = (
        [sandboxed_child_host.StopState(0, False), sandboxed_child_host.StopState(1, True)]
        if stop == "opens_during_the_mint"
        else [sandboxed_child_host.StopState(1, True)]
    )
    reads = iter(states)
    monkeypatch.setattr(sandboxed_child_host, "stop_state", lambda _app: next(reads))
    scope = waa.turn_scope(APP, "task-1")
    assert _hold("task-1", lambda _app: True) == ""
    assert not _live(scope) and waa._held == {}


def test_a_teardown_that_lands_while_a_grant_is_minted_leaves_no_live_scope(monkeypatch) -> None:
    """The fence opens and the revoke runs while the mint is inside: no scope survives."""
    import threading

    from kiro_crew.apps import sandboxed_child_host

    bound = 30.0  # names a hang only; every wait below ends on its own signal
    activating, finish = threading.Event(), threading.Event()
    override = type(so_mod.safety_override())
    activate = override.activate_scoped

    def _held_open(self: Any, *args: Any, **kwargs: Any) -> Any:
        activating.set()
        assert finish.wait(bound)
        return activate(self, *args, **kwargs)

    monkeypatch.setattr(override, "activate_scoped", _held_open)
    stopping = threading.Event()
    monkeypatch.setattr(
        sandboxed_child_host,
        "stop_state",
        lambda _app: sandboxed_child_host.StopState(int(stopping.is_set()), stopping.is_set()),
    )
    minted: dict[str, str] = {}
    minter = threading.Thread(target=lambda: minted.update(scope=_hold("task-1", lambda _a: True)))
    minter.start()
    assert activating.wait(bound)
    # The teardown opens the app's stop fence, then revokes, while the grant is minting.
    stopping.set()
    revoker = threading.Thread(target=waa.revoke_app, args=(APP,))
    revoker.start()
    finish.set()
    minter.join(bound)
    revoker.join(bound)
    assert not minter.is_alive() and not revoker.is_alive()
    assert not _live(waa.turn_scope(APP, "task-1")) and waa._held == {}


def test_every_app_teardown_ends_a_live_task_grant() -> None:
    scope = _hold("task-1", lambda _app: True)
    assert scope and _live(scope)
    assert waa.revoke_app(APP) == 1
    assert waa.turn_grant_live(scope) is False


def test_the_approval_mode_ceiling_refuses_a_task_grant() -> None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import context as ctx_mod
    from kiro_crew.platform.bootstrap import build_default_context
    from kiro_crew.platform.governance import parse_policy

    base = build_default_context(KiroCrewConfig.load())
    ceiling = parse_policy(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "approval_modes": {"mode": "deny", "deny": ["yolo"]},
        }
    )
    ctx_mod.set_context(dataclasses.replace(base, governance=ceiling))
    try:
        assert _hold("task-1", lambda _app: True) == ""
        assert waa._held == {}
    finally:
        ctx_mod.reset_context()


@pytest.mark.parametrize("name", ["", "has space", "x:y", "a" * 129])
def test_a_malformed_task_name_is_refused(name: str) -> None:
    with pytest.raises(ValueError):
        waa.turn_scope(APP, name)
