"""A ceiling pin of the pin-only ADA row reaches the gates that pass no denied set."""

from __future__ import annotations

from dataclasses import replace

import pytest

from kiro_crew import hooks, security
from kiro_crew.computer_use import policy
from kiro_crew.computer_use.types import AppRef, PolicyConfig
from kiro_crew.platform import governance as gov
from kiro_crew.platform.context import current_context, scoped_context
from kiro_crew.security import denied_rules

PATTERN = r"ada\s+credentials\s+print"
COMMAND = "ada credentials print --account 1"
_APP = AppRef(name="Zibblefax", pid=4242, bundle_id="com.example.zibblefax")


def _ceiling(pinned: bool) -> gov.GovernanceCeiling | None:
    if not pinned:
        return None
    control = gov.ScopedRuleset(mode=gov.MODE_DENY, deny=(PATTERN,), matcher="command")
    return gov.GovernanceCeiling(
        version=gov.POLICY_VERSION, boot=gov.BootControls(), controls={gov.COMMANDS_SCOPE: control}
    )


@pytest.mark.parametrize("pinned", [False, True])
def test_default_denied_set_follows_the_ceiling_pin(pinned: bool) -> None:
    with scoped_context(replace(current_context(), governance=_ceiling(pinned))):
        reason = security.is_denied(COMMAND)
        typed = policy.check_input_target(_APP, None, COMMAND, PolicyConfig())
    assert (reason is not None) is pinned
    assert (typed is not None) is pinned
    if pinned:
        assert PATTERN in reason


@pytest.mark.parametrize("pinned", [False, True])
def test_config_fallback_follows_the_ceiling_pin(
    pinned: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def _broken() -> dict:
        calls.append(1)
        raise OSError("unreadable")

    # The function is composed onto the hooks facade and resolves names there.
    monkeypatch.setattr(hooks, "load_denied_commands_state", _broken)
    with scoped_context(replace(current_context(), governance=_ceiling(pinned))):
        effective = hooks.effective_denied_regexes_from_config()
    assert calls, "the fallback branch did not run"
    assert (PATTERN in effective) is pinned
    # The fallback is the default: every built-in row ships off.
    assert not set(security.BUILTIN_DENY_PATTERNS) & set(effective)


def test_pin_resolution_failure_keeps_the_default_set(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise() -> set[str]:
        raise RuntimeError("governance unavailable")

    monkeypatch.setattr(denied_rules, "pinned_builtin_command_ids", _raise)
    defaults = denied_rules.default_effective_denied()
    # No pin resolves and no built-in row ships on, so the default is empty.
    assert list(defaults) == []
    # With no set at all, ``is_denied`` still judges every catalog row.
    assert security.is_denied("rm -rf /") is not None
    assert security.is_denied(COMMAND) is None
