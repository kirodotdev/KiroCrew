"""How many ``deniedCommands`` entries Kiro Crew checks beside a KAS grant.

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
#: ``spec_denied_gate.REFUSAL_GROUP``.
GROUP = 64
_ALLOWED = [r"python3?\b.*"]
_RUN = "python3 ~/.kiro/crew/crons/brief_day.py"


def _denies(count: int) -> list[str]:
    """``tool0 push`` to ``tool<count-1> push``, each its own entry."""
    return [rf"tool{i}\s+push( .*)?" for i in range(count)]


def _settings(denied: list[str]) -> dict[str, Any]:
    return {"shell": {"allowedCommands": _ALLOWED, "deniedCommands": denied}}


def _lost(denied: list[str], **spec: Any) -> list[str]:
    spec = {"name": "a", "toolsSettings": _settings(denied), **spec}
    return kas_agents.spec_keys_without_carrier(spec, translates_tools_settings=True)


def _over(lost: list[str]) -> list[str]:
    return [key for key in lost if "past the check limit" in key]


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
    assert not _over(_lost(denied))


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
        f"the {LIMIT} Kiro Crew checks, so Kiro Crew pre-approves none of its allowedCommands"
    ) in notice
    assert "past the check limit" not in notice
    assert item not in kas_lost_names(_settings(denied))


def test_a_long_deny_list_with_an_unreadable_entry_is_not_called_too_long() -> None:
    """An entry Crew cannot read keeps the grant at the prompt whatever the length,
    and is named for that, never as the bound."""
    denied = [*_denies(LIMIT + 1), r"\bx\b{start}"]
    assert not _over(_lost(denied))


@pytest.mark.parametrize(
    "spec",
    [
        {"toolsSettings": {"shell": {"deniedCommands": _denies(LIMIT + 1)}}},
        {"permissions": {"rules": [{"capability": "shell", "effect": "ask"}]}},
    ],
    ids=["no-grant", "authored-ask"],
)
def test_the_bound_is_named_only_when_shortening_the_list_lifts_the_grant(spec) -> None:
    """With no ``allowedCommands``, or one an authored rule holds anyway, a shorter
    list would pre-approve nothing, so the notice does not ask for one."""
    assert not _over(_lost(_denies(LIMIT + 1), **spec))


def test_the_count_item_is_recognized_only_whole() -> None:
    """An authored entry quoted inside another item never reads as the count item,
    so ``kas_lost_names`` keeps that item."""
    from kiro_crew.acp.kas_unread_commands import is_denies_over_limit_item

    item = "toolsSettings.shell.deniedCommands past the check limit: 1025"
    assert is_denies_over_limit_item(item)
    for other in (
        f"toolsSettings.web_fetch.blocked: https://x/{item}",
        f"{item} x",
        "toolsSettings.shell.deniedPaths past the check limit: 1025",
    ):
        assert not is_denies_over_limit_item(other), other


def _redirects(count: int) -> list[str]:
    """Entries Crew reads that the refusal row does not refuse on its own."""
    return [f"echo{i} .* > /etc/hosts" for i in range(count)]


def test_the_record_keeps_the_written_order() -> None:
    denied = [*_redirects(100), *(rf"job{i}\s+push( .*)?" for i in range(20))]
    _, grant = _project(toolsSettings=_settings(denied))
    assert grant is not None and list(grant.denied_commands) == denied


def test_a_list_within_the_group_is_matched_as_written() -> None:
    """Up to ``GROUP`` entries are one group in written order, so no entry is
    matched behind another it was not behind before."""
    from kiro_crew.platform.spec_denied_gate import refusal_groups

    denied = (*_redirects(GROUP - 1), "job\\s+push")
    assert refusal_groups(denied) == (denied,)


def test_a_longer_list_is_matched_in_groups_no_larger_than_one() -> None:
    from kiro_crew.platform.spec_denied_gate import refusal_groups

    refused = tuple(rf"job{i}\s+push" for i in range(GROUP + 1))
    denied = (*_redirects(GROUP), *refused)
    assert refusal_groups(denied) == (denied[:GROUP], refused[:GROUP], denied[GROUP:])


@pytest.mark.parametrize(
    ("denied", "names"),
    [
        (_denies(LIMIT), (0, GROUP - 1)),
        ([*_redirects(200), *_denies(20)], (0, 19)),
    ],
    ids=["leading", "refusable-behind-redirects"],
)
def test_entries_refuse_on_a_budget_of_their_own(monkeypatch, denied, names) -> None:
    """A judge that runs out on any group longer than ``GROUP`` still refuses
    what the leading entries, or the first entries the row refuses, name."""
    from kiro_crew.platform import spec_denied_gate

    assert spec_denied_gate.REFUSAL_GROUP == GROUP
    real = spec_denied_gate.shell_denies_match

    def judge(patterns: tuple[str, ...], command: str | None) -> bool | None:
        return None if len(patterns) > GROUP else real(patterns, command)

    monkeypatch.setattr(spec_denied_gate, "shell_denies_match", judge)
    out, grant = _project(toolsSettings=_settings(denied))
    for i in names:
        verdict = _judge(_shell(f"tool{i} push img"), out, grant)
        assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies"), i
