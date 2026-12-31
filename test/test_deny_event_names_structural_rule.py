"""A structural denial's ``deny_event`` names the rule that decided it.

An argv-structural floor refuses on the shape of the command, not on the text of
its catalog pattern, so the ``deny_pattern`` it records is a regex the input does
not match. The refusal text already carries the deciding rule and component as a
diagnostic line; the audit row must carry them too, or a reader of the log is left
with a pattern that provably cannot explain the block.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401

import kiro_crew.sel as sel_mod
from kiro_crew import security
from kiro_crew.security import deny_gate

# Built by concatenation so this file never carries a denied command line itself.
# The self host sits inside a config value, so the catalog regex cannot match it
# and only the argv floor refuses it.
_STRUCTURAL_DENIED = "git -c core.sshCommand='ssh " + "localhost' clone far:x"
_REGEX_DENIED = "aws ec2 " + "terminate-" + "instances --instance-ids i-1"


@pytest.fixture
def deny_events(monkeypatch: pytest.MonkeyPatch) -> list[sel_mod.SecurityEvent]:
    """Every ``deny_event`` row the deny gate writes."""
    rows: list[sel_mod.SecurityEvent] = []

    class _RecordingLog:
        def log(self, event: sel_mod.SecurityEvent) -> None:
            if event.event_type == "deny_event":
                rows.append(event)

    monkeypatch.setattr(deny_gate, "sel", lambda: _RecordingLog())
    return rows


def test_a_structural_denial_records_its_rule_and_component(
    deny_events: list[sel_mod.SecurityEvent],
) -> None:
    assert security.is_denied(_STRUCTURAL_DENIED) is not None

    assert len(deny_events) == 1
    metadata = deny_events[0].metadata
    assert metadata.get("rule") == "sandbox-escape-ssh-self"
    assert metadata.get("component") == "argv-floor"


def test_a_pattern_denial_records_no_rule_or_component(
    deny_events: list[sel_mod.SecurityEvent],
) -> None:
    assert security.is_denied(_REGEX_DENIED) is not None

    assert len(deny_events) == 1
    assert "rule" not in deny_events[0].metadata
    assert "component" not in deny_events[0].metadata
