"""ADA credential printing is opt-in denied, without dropping persisted pins."""

from __future__ import annotations

from dataclasses import replace

import pytest

from kiro_crew import security
from kiro_crew.dashboard.handlers.security import build_denied_commands_snapshot
from kiro_crew.hooks import HooksConfig, resolve_effective_denied_regexes
from kiro_crew.platform import governance as gov
from kiro_crew.platform import governance_profiles as profiles
from kiro_crew.platform.context import current_context, scoped_context

RULE_ID = "credential-exfil-ada-credentials-print"
# The current spelling is also the persisted spelling from before default opt-out.
PATTERN = r"ada\s+credentials\s+print"
COMMAND = "ada credentials print --account 123 --role Admin"


def _control() -> gov.ScopedRuleset:
    return gov.ScopedRuleset(mode=gov.MODE_DENY, deny=(PATTERN,), matcher="command")


def test_unpinned_ada_is_not_default_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profiles, "all_profile_pinned_commands", lambda: ())
    with scoped_context(replace(current_context(), governance=None)):
        effective = resolve_effective_denied_regexes(HooksConfig())
        assert PATTERN not in effective
        assert RULE_ID not in {rule.id for rule in security.BUILTIN_DENIED_RULES}
        assert PATTERN not in security.BUILTIN_DENY_PATTERNS
        assert security.is_denied(COMMAND, denied_regexes=effective) is None
        assert security.is_denied(COMMAND) is None
        assert RULE_ID not in {row["id"] for row in security.builtin_denied_rules()}
        snapshot = build_denied_commands_snapshot()
        assert RULE_ID not in {row["id"] for row in snapshot["builtins"]}


def test_persisted_ada_pattern_still_resolves() -> None:
    assert security._rule_id_for_pattern(PATTERN) == RULE_ID


@pytest.mark.parametrize("disable_all", [False, True])
@pytest.mark.parametrize(
    "command", [COMMAND, 'sh -c "ada credentials print"', "ADA.EXE credentials print"]
)
def test_ceiling_pin_refuses_despite_opt_out(disable_all: bool, command: str) -> None:
    ceiling = gov.GovernanceCeiling(
        version=gov.POLICY_VERSION,
        boot=gov.BootControls(),
        controls={gov.COMMANDS_SCOPE: _control()},
    )
    with scoped_context(replace(current_context(), governance=ceiling)):
        pins = security.pinned_builtin_command_ids()
        effective = resolve_effective_denied_regexes(
            HooksConfig(
                denied_commands_disable_all=disable_all,
                denied_commands_disabled_ids=[RULE_ID],
            )
        )
        assert PATTERN in effective
        assert RULE_ID in pins
        reason = security.is_denied(command, denied_regexes=effective)
        assert reason is not None
        assert PATTERN in reason


@pytest.mark.parametrize(
    "command", ["ada credentials print --help", "grep 'ada credentials print' f"]
)
def test_pinned_ada_keeps_argv_semantics(command: str) -> None:
    effective = security.compute_effective_denied(
        security.BUILTIN_DENIED_RULES, (), True, (), (RULE_ID,)
    )
    assert PATTERN in effective
    assert security.is_denied(command, denied_regexes=effective) is None


@pytest.mark.parametrize("source", ["ceiling", "profile"])
def test_pinned_ada_snapshot_is_locked(source: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A ceiling pin holds in every session, so the row is on and locked. A pin from
    a governance profile alone holds only for sessions bound to it, so the row shows
    the owner's own choice (off until they turn it on) with ``lock_reason`` profile."""
    ceiling = gov.GovernanceCeiling(
        version=gov.POLICY_VERSION,
        boot=gov.BootControls(),
        controls={gov.COMMANDS_SCOPE: _control()},
    )
    monkeypatch.setattr(
        profiles, "all_profile_pinned_commands", lambda: (PATTERN,) if source == "profile" else ()
    )
    with scoped_context(
        replace(current_context(), governance=ceiling if source == "ceiling" else None)
    ):
        snapshot = build_denied_commands_snapshot()
        row = next(row for row in snapshot["builtins"] if row["id"] == RULE_ID)
        assert row["pinned"]
        if source == "ceiling":
            assert row["enabled"]
            assert row["lock_reason"] == "policy"
        else:
            assert not row["enabled"]
            assert row["lock_reason"] == "profile"
            assert RULE_ID not in security.pinned_builtin_command_ids()
            assert PATTERN not in resolve_effective_denied_regexes(HooksConfig())


def test_bound_profile_pin_refuses_only_its_command() -> None:
    profile = gov.Profile(name="p", controls={gov.COMMANDS_SCOPE: _control()})
    assert not gov.gate_decision(None, profile, f"Running: {COMMAND}").permitted
    assert gov.gate_decision(None, None, f"Running: {COMMAND}").permitted
    assert gov.gate_decision(None, profile, "Running: ada credentials update").permitted
    assert gov.gate_decision(None, profile, "Running: ada credentials print --help").permitted
    assert gov.gate_decision(None, profile, "Running: grep 'ada credentials print' f").permitted


def test_pin_does_not_change_other_governance_patterns() -> None:
    assert (
        gov.ScopedRuleset(mode=gov.MODE_DENY, deny=("ada *",), matcher="command")
        .permits(COMMAND)
        .permitted
        is False
    )
    assert (
        gov.ScopedRuleset(mode=gov.MODE_ALLOW, allow=(PATTERN,), matcher="command")
        .permits(COMMAND)
        .permitted
        is False
    )
    assert (
        gov.ScopedRuleset(mode=gov.MODE_DENY, deny=(PATTERN,), matcher="identifier")
        .permits(COMMAND)
        .permitted
        is True
    )
