"""The chain-state mapping and the profile-pin set each have one definition.

``SelVerification.status`` is what the audit report, ``kirocrew security verify`` and
``GET /api/sel/verify`` all say of the chain. ``profile_only_rule_ids`` is the set of
rules the owner turned off that only a governance profile pin keeps on, which the report
counts and ``security deny-list`` lists.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from types import SimpleNamespace

import pytest
from dashboard_handlers_core_coverage_helpers import _req

from kiro_crew import cli_commands, cli_security_report
from kiro_crew.dashboard.handlers import core as core_mod
from kiro_crew.platform import governance_profiles
from kiro_crew.sel import SelVerification

_CHAINS = [
    ("unverifiable", SelVerification(3, 3, False, "segment directory refused to pin")),
    ("unverifiable", SelVerification(0, 0, False, "segment directory refused to pin")),
    ("empty", SelVerification(0, 0, True, "")),
    ("intact", SelVerification(3, 3, True, "")),
    ("tampered", SelVerification(3, 1, True, "")),
]
_VERIFY_LINE = {
    "unverifiable": ("Audit history UNVERIFIABLE", 1),
    "empty": ("No security events to verify.", 0),
    "intact": ("HMAC chain intact: 3 entries verified.", 0),
    "tampered": ("HMAC chain COMPROMISED: 1/3 entries valid, 2 tampered.", 1),
}
_ROUTE_WORD = {
    "unverifiable": "unverifiable",
    "empty": "ok",
    "intact": "ok",
    "tampered": "compromised",
}


@pytest.fixture(autouse=True)
def _isolated(_floor_monkeypatch, tmp_path):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()


@pytest.mark.parametrize(("status", "result"), _CHAINS)
def test_status_names_what_a_reader_may_say_of_the_chain(status, result):
    assert result.status == status


@pytest.mark.parametrize(("status", "result"), _CHAINS)
def test_the_three_readers_agree_on_one_result(monkeypatch, tmp_path, capsys, status, result):
    log = SimpleNamespace(verify_integrity=lambda detailed: result, dropped_events=0)

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: log)
    assert cli_security_report.build_report()["facts"]["audit_chain"]["state"] == status

    monkeypatch.setattr("kiro_crew.cli_commands.sel", lambda: log)
    verify = argparse.Namespace(command="security", sec_action="verify")
    line, code = _VERIFY_LINE[status]
    if code:
        with pytest.raises(SystemExit) as exited:
            cli_commands._security(verify)
        assert exited.value.code == code
    else:
        cli_commands._security(verify)
    assert line in capsys.readouterr().out

    monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: log)
    owner = {"state": SimpleNamespace(owner_id="dashboard")}

    reply = asyncio.run(core_mod.api_sel_verify(_req(app=owner, user="dashboard")))
    assert json.loads(reply.body)["integrity"] == _ROUTE_WORD[status]


def _rows():
    def row(rid, lock_reason):
        return {"id": rid, "lock_reason": lock_reason}

    return [
        row("pinned-by-profile", "profile"),
        row("pinned-by-ceiling", "policy"),
        row("held-by-floor", "floor"),
        row("left-on", "profile"),
        row("free", None),
        {"id": "no-lock-key"},
    ]


_ROW_IDS = ["pinned-by-profile", "pinned-by-ceiling", "held-by-floor", "left-on", "free"]


def _state(disable_all=False, disabled=(), enabled=tuple(_ROW_IDS)):
    """``_denied_state``'s shape; by default the owner turned every row on."""
    return {
        "enabled_ids": list(enabled),
        "disable_all": disable_all,
        "disabled_ids": list(disabled),
        "user_added": [],
    }


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (
            _state(disabled=["pinned-by-profile", "pinned-by-ceiling", "held-by-floor", "free"]),
            {"pinned-by-profile"},
        ),
        (_state(disabled=["free"]), set()),
        (_state(), set()),
        (_state(disable_all=True), {"pinned-by-profile", "left-on"}),
        # Every rule ships off: one the owner never turned on is not on.
        (_state(enabled=()), {"pinned-by-profile", "left-on"}),
    ],
    ids=["named", "only-free", "none-off", "disable-all", "none-turned-on"],
)
def test_profile_only_rule_ids_are_the_turned_off_policy_pins_the_ceiling_does_not_hold(
    monkeypatch, state, expected
):
    from kiro_crew.dashboard.handlers.security import profile_only_rule_ids

    monkeypatch.setattr(
        "kiro_crew.security.pinned_builtin_command_ids", lambda: {"pinned-by-ceiling"}
    )
    assert profile_only_rule_ids(_rows(), state) == expected


def test_the_report_and_deny_list_agree_on_the_rules_a_profile_alone_keeps_on(
    tmp_path, monkeypatch, capsys
):
    from kiro_crew.security import builtin_denied_rules

    rule = next(r for r in builtin_denied_rules() if r["id"] == "credential-exfil-s3-cp")
    off = json.dumps({"disabled_ids": [rule["id"]]})
    (tmp_path / "home" / "denied_commands.json").write_text(off, encoding="utf-8")
    pin = rule["pattern"]
    monkeypatch.setattr(governance_profiles, "all_profile_pinned_commands", lambda: (pin,))

    counted = cli_security_report.build_report()["facts"]["denied_rules"]["profile_pinned"]
    capsys.readouterr()
    cli_commands._security(argparse.Namespace(command="security", sec_action="deny-list"))
    listed = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("  ~ ")]
    assert counted == len(listed) == 1
