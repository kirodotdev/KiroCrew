"""A held Bot's rules that cannot be read hold every call, never none (``mate_held_rules``).

Each reader of a Bot's held rules answers the same way when the record breaks:
a ``rules`` value that is not a list, or any error reading the rules, reads as
the one :data:`~kiro_crew.mate_held_rules.UNREADABLE` rule under ``ANY``. The
gate holds the call, the worker spec keeps no pre-approval, a claude session
asks on every built-in and MCP server, a Kiro CLI helper is refused and a spawn
is held. With no ``migrated.json`` nothing is read
and nothing changes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import kiro_crew.config.paths as paths_mod
from kiro_crew import mate_held_rules
from kiro_crew.mate_held_rules import UNREADABLE
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent


def _spec() -> dict:
    """A fresh worker spec that pre-approves the shell (a strip may edit it in place)."""
    return {"name": "w", "tools": ["execute_bash"], "allowedTools": ["execute_bash"]}


@pytest.fixture
def ledger(monkeypatch, tmp_path) -> Path:
    mates = tmp_path / "home" / "mates" / "agents"
    mates.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: tmp_path / "home")
    return mates.parent / "migrated.json"


@pytest.fixture
def broken(ledger, monkeypatch) -> None:
    """A ledger with a held Bot whose rules raise when read."""
    rules = [{"text": "deny shell", "capability": "shell"}]
    ledger.write_text(json.dumps({"held_rules": {"zxc": {"member_id": "m1", "rules": rules}}}))

    def _raise(_key: str, _agent: str) -> list:
        raise RuntimeError("record broke")

    monkeypatch.setattr(mate_held_rules, "_bot_rules", _raise)


def _event(kind: str) -> LLMEvent:
    return LLMEvent(kind=EVENT_PERMISSION_REQUEST, title="a call", request_id="r1", tool_kind=kind)


def _malformed(ledger: Path, entry: dict | None = None) -> None:
    entry = {"member_id": "", "rules": 5} if entry is None else entry
    ledger.write_text(json.dumps({"held_rules": {"zxc": entry}}))


#: A held entry whose ``rules`` is not a list: a number, null, or no key at all.
MALFORMED = pytest.mark.parametrize(
    "entry",
    [
        {"member_id": "", "rules": 5},
        {"member_id": "", "rules": None},
        {"member_id": ""},
        {"member_id": "", "rules": [None]},
        {"member_id": "", "rules": [{"text": "deny shell", "capability": 7}]},
        {"member_id": "", "rules": [{"text": "deny shell", "capability": "shel"}]},
        {"member_id": "", "rules": [{"text": "deny aws", "capability": "tool:use_aw"}]},
        {"member_id": "", "rules": [{"text": "deny shell", "capability": False}]},
        {"member_id": "", "rules": []},
    ],
    ids=[
        "number",
        "null",
        "missing",
        "non-object-rule",
        "non-string-capability",
        "unknown-capability",
        "misspelled-tool",
        "falsy-capability",
        "empty",
    ],
)


@MALFORMED
def test_a_rules_value_that_is_not_a_list_holds_every_call_of_its_bot_only(ledger, entry):
    _malformed(ledger, entry)

    assert mate_held_rules.held_for(_event("read"), agent="zxc") == [UNREADABLE]
    assert mate_held_rules.held_for(_event("read"), agent="other") == []


@MALFORMED
def test_a_rules_value_that_is_not_a_list_strips_its_bots_pre_approvals(ledger, entry):
    _malformed(ledger, entry)

    assert mate_held_rules.strip_held_approvals(_spec(), "", "zxc")["allowedTools"] == []
    assert mate_held_rules.strip_held_approvals(_spec(), "", "other") == _spec()


@MALFORMED
def test_the_profile_shows_a_damaged_entry_as_unreadable_not_as_no_limits(ledger, entry):
    _malformed(ledger, entry)

    assert mate_held_rules.held_rules_of("zxc", "m1") is None
    assert mate_held_rules.held_rules_of("other", "m1") == []


def test_a_rules_value_that_is_not_a_list_holds_a_queued_spawn(ledger):
    """The spawn pump admits a queued spawn with no tool call, so the marker itself holds it."""
    _malformed(ledger)

    assert mate_held_rules.held_spawn_limits("k", "zxc") == [UNREADABLE]
    assert mate_held_rules.held_spawn_limits("k", "other") == []


def test_rules_that_cannot_be_read_hold_the_call_and_the_spawn(broken):
    assert mate_held_rules.held_for(_event("read"), session_key="k") == [UNREADABLE]
    assert mate_held_rules.held_spawn_limits("k") == [UNREADABLE]


def test_rules_that_cannot_be_read_make_a_claude_session_ask_on_everything(broken):
    asks = mate_held_rules.claude_ask_rules("k", ["gh"])

    assert {"Bash", "Read", "Write", "mcp__gh"} <= set(asks)
    assert mate_held_rules.claude_holds_mcp("k") is True


def test_rules_that_cannot_be_read_refuse_a_kiro_cli_helper(broken):
    assert mate_held_rules.kiro_cli_helper_refusal("subagent:k", "helper")


def test_a_ledger_that_raises_strips_every_pre_approval(ledger, monkeypatch):
    _malformed(ledger)

    def _raise() -> dict:
        raise RuntimeError("record broke")

    monkeypatch.setattr(mate_held_rules, "_held_entries", _raise)

    assert mate_held_rules.strip_held_approvals(_spec(), "m1", "zxc")["allowedTools"] == []


def test_with_no_ledger_nothing_is_held_or_stripped(ledger):
    assert not ledger.exists()
    assert mate_held_rules.held_for(_event("execute"), session_key="k", agent="zxc") == []
    assert mate_held_rules.held_spawn_limits("k", "zxc") == []
    assert mate_held_rules.claude_ask_rules("k", ["gh"]) == []
    assert mate_held_rules.claude_holds_mcp("k") is False
    assert mate_held_rules.kiro_cli_helper_refusal("subagent:k", "helper") == ""
    assert mate_held_rules.strip_held_approvals(_spec(), "m1", "zxc") == _spec()
    assert mate_held_rules.held_child_spec(_spec(), "k") == _spec()


@pytest.mark.parametrize("capability", ["shell", "*", "none", "tool:use_aws"])
def test_every_capability_a_writer_records_reads_as_written(ledger, capability):
    rule = {"text": "a limit", "capability": capability}
    _malformed(ledger, {"member_id": "", "rules": [rule]})

    assert mate_held_rules.held_rules_of("zxc", "m1") == [rule]


@pytest.mark.parametrize("rule", [{"text": "a limit"}, {"text": "a limit", "capability": None}])
def test_the_profile_shows_a_rule_with_no_capability_as_every_call_and_releases_it(ledger, rule):
    """The Profile tab reads each limit's capability as a string; a missing one is ``ANY``."""
    _malformed(ledger, {"member_id": "", "rules": [rule]})

    shown = mate_held_rules.held_rules_of("zxc", "m1")
    assert shown == [{"text": "a limit", "capability": mate_held_rules.ANY}]
    assert mate_held_rules.release_held("zxc", "m1", shown) is True
    assert mate_held_rules.held_rules_of("zxc", "m1") == []


@pytest.mark.parametrize(
    "rule", [{}, {"text": "a limit", "capability": None}], ids=["empty", "null"]
)
def test_a_rule_with_no_capability_holds_a_queued_spawn(ledger, rule):
    """A rule with no capability covers every call, so the spawn the pump admits is held too."""
    _malformed(ledger, {"member_id": "", "rules": [rule]})

    assert mate_held_rules.held_spawn_limits("k", "zxc") == [rule.get("text") or UNREADABLE]
    assert mate_held_rules.held_spawn_limits("k", "other") == []


def test_releasing_a_rule_with_no_capability_keeps_the_bots_own_asks(ledger, monkeypatch):
    """The Profile shows such a rule as ``*``, but the release removes only asks the
    hold wrote: a capability-less rule names none, so the Bot's own asks stay."""
    read_ask = {"capability": "fs_read", "effect": "ask"}
    entry = {"member_id": "", "rules": [{"text": "a limit"}]}
    ledger.write_text(
        json.dumps({"threads": {"zxc": {"from": "old"}}, "held_rules": {"zxc": entry}})
    )
    monkeypatch.setattr("kiro_crew.mate_mount_repair._old_agent", lambda source: {})
    bot = ledger.parent / "agents" / "zxc.json"
    bot.write_text(json.dumps({"permissions": {"rules": [read_ask]}}))

    shown = mate_held_rules.held_rules_of("zxc", "m1")
    assert mate_held_rules.release_held("zxc", "m1", shown) is True
    assert json.loads(bot.read_text())["permissions"]["rules"] == [read_ask]
