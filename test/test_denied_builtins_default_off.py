"""Built-in denied-command rules ship off; an owner turns each one on.

A built-in or edition-contributed row is enforced only while its id is in the
keystone ``denied_commands.json`` ``enabled_ids`` (and not in ``disabled_ids``,
with ``disable_all`` false), or while governance pins it. The always-on floors
that have no toggle and the owner's own ``user_added`` rules need no opt-in.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew import hooks, security
from kiro_crew.computer_use import policy
from kiro_crew.computer_use.types import AppRef, PolicyConfig
from kiro_crew.config import loosening_provenance
from kiro_crew.dashboard.handlers import security as panel
from kiro_crew.platform import governance as gov
from kiro_crew.platform.context import current_context, scoped_context

RM_ID = "local-destructive-rm-rf-root"
# A path under the root, not the root itself: the row refuses it, the always-on
# rm floor (``rm_floor.RM_UNGATED_FLOOR_IDS``) does not, so it shows the row's switch.
RM_COMMAND = "rm -rf /opt/build"
PUSH_ID = "git-publish-push-protected-branch-name"
PUSH_COMMAND = "git push origin main"
IMDS_ID = "credential-exfil-imds-any"
IMDS_COMMAND = "curl http://169.254.169.254/latest/meta-data/"
_APP = AppRef(name="Zibblefax", pid=4242, bundle_id="com.example.zibblefax")


@pytest.fixture
def keystone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path / "denied_commands.json"


def _seed(path: Path, state: dict) -> None:
    path.write_text(json.dumps(state), encoding="utf-8")


def _effective(state: dict) -> list[str]:
    return hooks.resolve_effective_denied_regexes(
        hooks.HooksConfig.from_dict({"denied_commands": state})
    )


def _pin(pattern: str) -> gov.GovernanceCeiling:
    control = gov.ScopedRuleset(mode=gov.MODE_DENY, deny=(pattern,), matcher="command")
    return gov.GovernanceCeiling(
        version=gov.POLICY_VERSION, boot=gov.BootControls(), controls={gov.COMMANDS_SCOPE: control}
    )


def _shipped_patterns() -> set[str]:
    return {r.pattern for r in security.BUILTIN_DENIED_RULES} | {
        r.pattern for r in security.edition_denied_rules()
    }


# ── the resolver ──


def test_a_fresh_install_enforces_no_built_in_row(keystone: Path) -> None:
    effective = hooks.effective_denied_regexes_from_config()
    assert not set(effective) & _shipped_patterns()
    assert security.is_denied(RM_COMMAND, denied_regexes=effective) is None
    assert security.is_denied(PUSH_COMMAND, denied_regexes=effective) is None


def test_an_existing_opt_out_file_without_enabled_ids_enforces_no_built_in_row() -> None:
    other = next(r.id for r in security.BUILTIN_DENIED_RULES if r.id != RM_ID)
    effective = _effective({"disable_all": False, "disabled_ids": [other], "user_added": []})
    assert not set(effective) & _shipped_patterns()


def test_enabled_ids_turns_a_row_on() -> None:
    effective = _effective({"enabled_ids": [RM_ID, PUSH_ID]})
    assert security.is_denied(RM_COMMAND, denied_regexes=effective) is not None
    assert security.is_denied(PUSH_COMMAND, denied_regexes=effective) is not None
    # Only the rows named: another built-in stays off.
    assert security.is_denied("terraform destroy", denied_regexes=effective) is None


def test_disabled_ids_and_disable_all_still_win() -> None:
    both = _effective({"enabled_ids": [RM_ID], "disabled_ids": [RM_ID]})
    assert not set(both) & _shipped_patterns()
    assert not set(_effective({"enabled_ids": [RM_ID], "disable_all": True})) & _shipped_patterns()


def test_a_governance_pin_forces_a_row_on_with_nothing_enabled() -> None:
    pattern = security._RULES_BY_ID[RM_ID].pattern
    with scoped_context(replace(current_context(), governance=_pin(pattern))):
        effective = _effective({"disable_all": True})
    assert pattern in effective
    assert security.is_denied(RM_COMMAND, denied_regexes=effective) is not None


def test_user_added_rules_need_no_opt_in() -> None:
    state = {"user_added": [{"id": "user-1", "pattern": "frobnicate", "enabled": True}]}
    assert security.is_denied("frobnicate now", denied_regexes=_effective(state)) is not None


@pytest.mark.parametrize(
    "command",
    [
        "kirocrew restart",
        "kirocrew gateway restart",
        "git push origin $(echo main)",
    ],
)
def test_the_floors_with_no_toggle_refuse_with_nothing_enabled(command: str) -> None:
    effective = _effective({})
    assert not set(effective) & _shipped_patterns()
    assert security.is_denied(command, denied_regexes=effective) is not None


def test_the_rule_keyed_structural_gates_are_off_until_enabled() -> None:
    off = security.enabled_rule_ids(_effective({}))
    on = security.enabled_rule_ids(_effective({"enabled_ids": [IMDS_ID]}))
    assert security.audit_bash_exfiltration(IMDS_COMMAND, enabled_ids=off) is None
    assert security.is_sensitive_bash_command(IMDS_COMMAND, enabled_ids=off) is None
    assert security.is_sensitive_bash_command(IMDS_COMMAND, enabled_ids=on) is not None


def test_the_no_config_default_is_pins_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security.denied_rules, "pinned_builtin_command_ids", lambda: set())
    assert not set(security.default_effective_denied()) & _shipped_patterns()


# ── the keystone state and its read-failure fallback ──


def test_hooks_config_round_trips_enabled_ids() -> None:
    cfg = hooks.HooksConfig.from_dict({"denied_commands": {"enabled_ids": [RM_ID, "", 3]}})
    assert cfg.denied_commands_enabled_ids == [RM_ID]
    assert cfg.denied_commands_state()["enabled_ids"] == [RM_ID]
    spliced = hooks.splice_denied_commands(hooks.HooksConfig(), {"enabled_ids": [PUSH_ID]})
    assert spliced.denied_commands_enabled_ids == [PUSH_ID]


def test_a_read_that_raises_keeps_the_rows_the_last_good_read_enabled(
    keystone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = next(r.id for r in security.BUILTIN_DENIED_RULES if r.id not in {RM_ID, PUSH_ID})
    _seed(keystone, {"enabled_ids": [RM_ID, PUSH_ID, other], "disabled_ids": [other]})
    first = hooks.load_denied_commands_state()
    assert first["enabled_ids"] == [RM_ID, PUSH_ID, other]

    def _raise(*_a: object, **_k: object) -> bytes:
        raise OSError("sharing violation")

    monkeypatch.setattr(loosening_provenance, "reconciled_bytes", _raise)
    served = hooks.load_denied_commands_state()
    assert sorted(served.get("enabled_ids", [])) == sorted([RM_ID, PUSH_ID])
    assert "disabled_ids" not in served and "disable_all" not in served


def test_a_first_read_that_raises_serves_the_default(
    keystone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _raise(*_a: object, **_k: object) -> bytes:
        raise OSError("sharing violation")

    monkeypatch.setattr(loosening_provenance, "reconciled_bytes", _raise)
    assert hooks.load_denied_commands_state() == {}


def test_a_hand_edit_of_enabled_ids_is_listed_as_a_security_key() -> None:
    keys = loosening_provenance._SECURITY_KEYS[loosening_provenance.LEAF_DENIED_COMMANDS]
    assert "enabled_ids" in keys


def test_a_hand_edit_with_a_malformed_enabled_ids_is_refused() -> None:
    assert panel.denied_edit_problem({}, {"enabled_ids": "all"}) is not None
    assert panel.denied_edit_problem({}, {"enabled_ids": [RM_ID]}) is None


# ── computer-use typed text ──


def test_typed_text_follows_the_owners_opt_in(keystone: Path) -> None:
    assert policy.check_input_target(_APP, None, RM_COMMAND, PolicyConfig()) is None
    assert policy.check_input_target(_APP, None, IMDS_COMMAND, PolicyConfig()) is None
    _seed(keystone, {"enabled_ids": [RM_ID, IMDS_ID]})
    assert policy.check_input_target(_APP, None, RM_COMMAND, PolicyConfig()) is not None
    assert policy.check_input_target(_APP, None, IMDS_COMMAND, PolicyConfig()) is not None


# ── the heartbeat-scoped manager ──


def test_the_heartbeat_manager_carries_enabled_ids() -> None:
    from kiro_crew.slack import gateway

    user = hooks.HookManager(
        hooks.HooksConfig.from_dict({"denied_commands": {"enabled_ids": [RM_ID]}})
    )
    scoped = gateway._build_heartbeat_hooks(user)
    assert scoped._config.denied_commands_enabled_ids == [RM_ID]


# ── Settings > Security ──


@pytest.fixture
def mock_sel():
    with patch("kiro_crew.dashboard.handlers.security._sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


def _client() -> TestClient:
    app = web.Application()
    app.router.add_get("/api/security/denied-commands", panel.api_denied_commands_list)
    app.router.add_patch(
        "/api/security/denied-commands/builtins/{id}", panel.api_denied_command_builtin_toggle
    )
    return TestClient(TestServer(as_owner(app)))


def test_the_snapshot_shows_built_ins_off_except_the_floor_rows(keystone: Path) -> None:
    snap = panel.build_denied_commands_snapshot()
    floor = security.floor_enforced_builtin_command_ids()
    on = {r["id"] for r in snap["builtins"] if r["enabled"]}
    assert on == set(floor)
    assert snap["effective_count"] == len(floor)


# The rows the always-on environment-credential check runs by id.
ENV_CRED_IDS = frozenset(
    {
        "credential-exfil-env-grep-aws",
        "credential-exfil-env-awk-sed-aws",
        "credential-exfil-printenv-aws",
    }
)


def test_every_row_the_env_credential_check_runs_is_a_floor_row() -> None:
    shared = {rule.id for rule in security._ENV_CRED_SHARED_RULES}
    assert shared == ENV_CRED_IDS
    assert shared <= security.floor_enforced_builtin_command_ids()


def test_the_snapshot_shows_the_env_credential_rows_on_and_locked(keystone: Path) -> None:
    _seed(keystone, {"disabled_ids": sorted(ENV_CRED_IDS)})
    rows = {r["id"]: r for r in panel.build_denied_commands_snapshot()["builtins"]}
    for rid in ENV_CRED_IDS:
        assert rows[rid]["enabled"] is True
        assert rows[rid]["lock_reason"] == "floor"


@pytest.mark.asyncio
@pytest.mark.parametrize("rule_id", sorted(ENV_CRED_IDS))
async def test_the_toggle_refuses_to_turn_an_env_credential_row_off(
    keystone: Path, mock_sel, rule_id: str
) -> None:
    async with _client() as client:
        resp = await client.patch(
            f"/api/security/denied-commands/builtins/{rule_id}", json={"enabled": False}
        )
        assert resp.status == 409
        assert (await resp.json())["code"] == "floor_enforced"
    assert not keystone.exists() or rule_id not in keystone.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_the_toggle_writes_enabled_ids_and_round_trips(keystone: Path, mock_sel) -> None:
    _seed(keystone, {"disabled_ids": [RM_ID]})
    async with _client() as client:
        resp = await client.patch(
            f"/api/security/denied-commands/builtins/{RM_ID}", json={"enabled": True}
        )
        assert resp.status == 200
        body = await resp.json()
        assert next(r for r in body["builtins"] if r["id"] == RM_ID)["enabled"] is True
        saved = json.loads(keystone.read_text(encoding="utf-8"))
        assert saved["enabled_ids"] == [RM_ID]
        assert RM_ID not in saved.get("disabled_ids", [])
        effective = hooks.effective_denied_regexes_from_config()
        assert security.is_denied(RM_COMMAND, denied_regexes=effective) is not None

        resp = await client.patch(
            f"/api/security/denied-commands/builtins/{RM_ID}", json={"enabled": False}
        )
        assert resp.status == 200
        body = await resp.json()
        assert next(r for r in body["builtins"] if r["id"] == RM_ID)["enabled"] is False
    saved = json.loads(keystone.read_text(encoding="utf-8"))
    assert RM_ID not in saved["enabled_ids"]
    effective = hooks.effective_denied_regexes_from_config()
    assert security.is_denied(RM_COMMAND, denied_regexes=effective) is None


def test_the_cli_deny_list_lists_rows_that_are_not_turned_on(
    keystone: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from kiro_crew import cli_commands_security

    _seed(keystone, {"enabled_ids": [RM_ID]})
    cli_commands_security._security(argparse.Namespace(sec_action="deny-list"))
    out = capsys.readouterr().out
    enforced, _, rest = out.partition("\n\n")
    assert security._RULES_BY_ID[RM_ID].pattern in enforced
    assert "terraform destroy.*" not in enforced
    assert "terraform destroy.*" in rest
    assert "not turned on" in rest


def _pin_rm(monkeypatch: pytest.MonkeyPatch, *, ceiling: bool) -> None:
    from kiro_crew.security import denied_rules

    monkeypatch.setattr(
        denied_rules, "pinned_builtin_command_ids", lambda: {RM_ID} if ceiling else set()
    )
    monkeypatch.setattr(denied_rules, "pinned_builtin_command_ids_for_snapshot", lambda: {RM_ID})


def _rm_row(snap: dict) -> dict:
    return next(r for r in snap["builtins"] if r["id"] == RM_ID)


def test_a_profile_only_pin_shows_what_the_gate_enforces(
    keystone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A profile pin binds only the sessions bound to that profile, so the row is
    off and unlocked for the owner until they turn it on."""
    _pin_rm(monkeypatch, ceiling=False)
    snap = panel.build_denied_commands_snapshot()
    row = _rm_row(snap)
    assert (row["enabled"], row["pinned"], row["lock_reason"]) == (False, True, "profile")
    assert snap["effective_count"] == len(security.floor_enforced_builtin_command_ids())
    effective = hooks.effective_denied_regexes_from_config()
    assert security.is_denied(RM_COMMAND, denied_regexes=effective) is None

    _seed(keystone, {"enabled_ids": [RM_ID]})
    row = _rm_row(panel.build_denied_commands_snapshot())
    assert (row["enabled"], row["lock_reason"]) == (True, "profile")


def test_a_ceiling_pin_shows_on_and_locked(keystone: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_rm(monkeypatch, ceiling=True)
    row = _rm_row(panel.build_denied_commands_snapshot())
    assert (row["enabled"], row["pinned"], row["lock_reason"]) == (True, True, "policy")


@pytest.mark.asyncio
async def test_the_owner_can_turn_a_profile_only_pin_on_but_not_off(
    keystone: Path, monkeypatch: pytest.MonkeyPatch, mock_sel
) -> None:
    _pin_rm(monkeypatch, ceiling=False)
    url = f"/api/security/denied-commands/builtins/{RM_ID}"
    async with _client() as client:
        resp = await client.patch(url, json={"enabled": True})
        assert resp.status == 200
        assert _rm_row(await resp.json())["enabled"] is True
        resp = await client.patch(url, json={"enabled": False})
        assert resp.status == 409
    effective = hooks.effective_denied_regexes_from_config()
    assert security.is_denied(RM_COMMAND, denied_regexes=effective) is not None


# ── kirocrew policy show ──


def test_policy_show_counts_the_rules_the_owner_gets(
    keystone: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The agent reads ``policy show`` to plan; it must name the rules that are on,
    not the whole catalog."""
    import argparse

    from kiro_crew import cli_commands_security

    _seed(keystone, {"enabled_ids": [RM_ID]})
    floor = security.floor_enforced_builtin_command_ids()
    off_id = next(
        r.id for r in security.BUILTIN_DENIED_RULES if r.id != RM_ID and r.id not in floor
    )
    total = len(security.BUILTIN_DENIED_RULES) + len(security.edition_denied_rules())
    with patch(
        "kiro_crew.platform.context.current_context",
        return_value=MagicMock(governance=None),
    ):
        cli_commands_security._policy(argparse.Namespace(policy_action="show", ids=True))
    out = capsys.readouterr().out
    assert f"commands.denied: {len(floor) + 1} of {total} rules on" in out
    assert RM_ID in out
    assert off_id not in out


# ── a pin-only row the owner turned on ──

ADA_ID = "credential-exfil-ada-credentials-print"
ADA_COMMAND = "ada credentials print --account 1 --role r"


def test_a_pin_only_row_named_in_enabled_ids_is_enforced_with_no_pin() -> None:
    """Settings lists a profile-pinned pin-only row with a live switch; the owner's
    opt-in must be enforced in every session, not only in the profile's."""
    pattern = security._RULES_BY_ID[ADA_ID].pattern
    effective = security.compute_effective_denied(
        security.BUILTIN_DENIED_RULES, (), False, (), (), enabled_ids=[ADA_ID]
    )
    assert effective == [pattern]
    assert pattern in effective.shipped
    assert security.is_denied(ADA_COMMAND, denied_regexes=effective) is not None
    assert (
        security.compute_effective_denied(
            security.BUILTIN_DENIED_RULES, (), False, (), (), enabled_ids=[]
        )
        == []
    )
    assert (
        security.compute_effective_denied(
            security.BUILTIN_DENIED_RULES, [ADA_ID], False, (), (), enabled_ids=[ADA_ID]
        )
        == []
    )
    assert (
        security.compute_effective_denied(
            security.BUILTIN_DENIED_RULES, (), True, (), (), enabled_ids=[ADA_ID]
        )
        == []
    )


def test_the_gate_enforces_a_pin_only_row_the_owner_turned_on(keystone: Path) -> None:
    _seed(keystone, {"enabled_ids": [ADA_ID]})
    effective = hooks.effective_denied_regexes_from_config()
    assert security.is_denied(ADA_COMMAND, denied_regexes=effective) is not None
    default = security.default_effective_denied(enabled_ids=[ADA_ID])
    assert security.is_denied(ADA_COMMAND, denied_regexes=default) is not None


def _pin_ada(monkeypatch: pytest.MonkeyPatch, pins: set[str]) -> None:
    from kiro_crew.security import denied_rules

    monkeypatch.setattr(denied_rules, "pinned_builtin_command_ids", lambda: set())
    monkeypatch.setattr(denied_rules, "pinned_builtin_command_ids_for_snapshot", lambda: pins)


def _ada_row(snap: dict) -> dict | None:
    return next((r for r in snap["builtins"] if r["id"] == ADA_ID), None)


def test_the_snapshot_keeps_an_opted_in_pin_only_row_after_its_pin_goes(
    keystone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pin_ada(monkeypatch, set())
    assert _ada_row(panel.build_denied_commands_snapshot()) is None
    _seed(keystone, {"enabled_ids": [ADA_ID]})
    row = _ada_row(panel.build_denied_commands_snapshot())
    assert row is not None
    assert (row["enabled"], row["pinned"], row["lock_reason"]) == (True, False, None)
    _seed(keystone, {"enabled_ids": [ADA_ID], "disabled_ids": [ADA_ID]})
    assert _ada_row(panel.build_denied_commands_snapshot()) is None


@pytest.mark.asyncio
async def test_the_owner_turns_off_a_pin_only_row_once_its_pin_goes(
    keystone: Path, monkeypatch: pytest.MonkeyPatch, mock_sel
) -> None:
    pins = {ADA_ID}
    _pin_ada(monkeypatch, pins)
    url = f"/api/security/denied-commands/builtins/{ADA_ID}"
    async with _client() as client:
        resp = await client.patch(url, json={"enabled": True})
        assert resp.status == 200
        row = _ada_row(await resp.json())
        assert row is not None and (row["enabled"], row["lock_reason"]) == (True, "profile")
        effective = hooks.effective_denied_regexes_from_config()
        assert security.is_denied(ADA_COMMAND, denied_regexes=effective) is not None
        resp = await client.patch(url, json={"enabled": False})
        assert resp.status == 409

        pins.clear()
        resp = await client.patch(url, json={"enabled": False})
        assert resp.status == 200
        assert _ada_row(await resp.json()) is None
    saved = json.loads(keystone.read_text(encoding="utf-8"))
    assert ADA_ID not in saved["enabled_ids"]
    effective = hooks.effective_denied_regexes_from_config()
    assert security.is_denied(ADA_COMMAND, denied_regexes=effective) is None
