"""How many ``deniedCommands`` entries Kiro Crew checks beside a KAS grant (#61594).

Within the bound every entry is checked, so the ``allowedCommands`` beside the list
run without a prompt and a command any entry names is refused. Past it nothing is
lifted: the grants keep their prompt, no entry stops refusing, and the
session-start notice says the bound is why.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_kas_spec_denies import _judge, _no_profiles, _project, _shell  # noqa: F401

from kiro_crew.acp import kas_agents
from kiro_crew.acp.kas_permissions import _MAX_ALLOWED_COMMANDS
from kiro_crew.agent_sdk.spec_hooks import spec_keys_notice
from kiro_crew.agent_sdk.spec_limit_loss import kas_lost_names
from kiro_crew.hooks import TOOL_AUTO_APPROVE, TOOL_DENY

LIMIT = _MAX_ALLOWED_COMMANDS
_ALLOWED = [r"python3?\b.*"]
_RUN = "python3 ~/.kiro/crew/crons/brief_day.py"


def _denies(count: int) -> list[str]:
    """``tool0 push`` to ``tool<count-1> push``, each its own entry."""
    return [rf"tool{i}\s+push( .*)?" for i in range(count)]


def _settings(denied: list[str]) -> dict[str, Any]:
    return {"shell": {"allowedCommands": _ALLOWED, "deniedCommands": denied}}


def _lost(denied: list[str]) -> list[str]:
    spec = {"name": "a", "toolsSettings": _settings(denied)}
    return kas_agents.spec_keys_without_carrier(spec, translates_tools_settings=True)


def test_the_bound_is_the_allowed_commands_one() -> None:
    from kiro_crew.acp.kas_spec_denies import _MAX_CHECKED_DENIES

    assert _MAX_CHECKED_DENIES == LIMIT == 1024


@pytest.mark.parametrize("count", [64, 65, 162, LIMIT])
def test_allowed_commands_run_beside_a_deny_list_within_the_bound(count: int) -> None:
    denied = _denies(count)
    out, grant = _project(toolsSettings=_settings(denied))
    assert grant is not None and len(grant.denied_commands) == count
    verdict = _judge(_shell(_RUN), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")
    for i in (0, count - 1):
        verdict = _judge(_shell(f"tool{i} push img"), out, grant)
        assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies"), i
    assert not [k for k in _lost(denied) if "past the check limit" in k]


def test_a_duplicated_entry_counts_once() -> None:
    """``LIMIT`` distinct entries, each written twice, are within the bound."""
    denied = _denies(LIMIT) * 2
    out, grant = _project(toolsSettings=_settings(denied))
    assert grant is not None and len(grant.denied_commands) == LIMIT
    assert _judge(_shell(_RUN), out, grant).tier == "spec-builtin-grant"
    verdict = _judge(_shell(f"tool{LIMIT - 1} push img"), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")


@pytest.mark.parametrize("count", [LIMIT + 1, LIMIT + 200])
def test_past_the_bound_grants_prompt_denies_hold_and_the_notice_says_why(count: int) -> None:
    denied = _denies(count)
    out, grant = _project(toolsSettings=_settings(denied))
    assert _judge(_shell(_RUN), out, grant).action != TOOL_AUTO_APPROVE
    for i in (0, LIMIT - 1):
        verdict = _judge(_shell(f"tool{i} push img"), out, grant)
        assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies"), i
    # Each entry past the bound grants nothing and refuses nothing at the gate,
    # so it is named; its command still asks.
    assert _judge(_shell(f"tool{count - 1} push img"), out, grant).action != TOOL_AUTO_APPROVE
    lost = _lost(denied)
    item = f"toolsSettings.shell.deniedCommands past the check limit: {count}"
    assert item in lost
    notice = spec_keys_notice("a", lost)
    assert (
        f"Agent a sets {count} toolsSettings.shell.deniedCommands entries, more than "
        f"the {LIMIT} Kiro Crew checks, so Kiro Crew pre-approves none of the commands"
    ) in notice
    assert "past the check limit" not in notice
    assert item not in kas_lost_names(_settings(denied))


def test_a_long_deny_list_with_an_unreadable_entry_is_not_called_too_long() -> None:
    """An entry Crew cannot read keeps the grant at the prompt whatever the length,
    and is named for that, never as the bound."""
    denied = [*_denies(LIMIT + 1), r"\bx\b{start}"]
    assert not [k for k in _lost(denied) if "past the check limit" in k]
