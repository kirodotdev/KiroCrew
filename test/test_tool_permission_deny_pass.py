"""A spawned sub-agent's deny-rule hit under its chat's live YOLO (``Policy.deny_pass``).

The rule is a decision entry under ``docs/decisions/``.
Driven through ``settle`` with the test adapters of ``test_tool_permission.py``.
"""

from __future__ import annotations

import dataclasses

import pytest
from test_tool_permission import (
    RecordingWire,
    Scripted,
    _event,
    _low_fidelity_event,
    _policy,
)

from kiro_crew.constants import DENY_CAUSE_POLICY
from kiro_crew.tool_permission import AcpWire, Ask, Refusal, Settled, SubagentRows, settle


class _WaivableGate:
    """A gate refusing on one unlocked deny rule unless the ask carries its waiver."""

    def __init__(self, log: list) -> None:
        self.log = log

    def judge(self, ask: Ask) -> Refusal | None:
        self.log.append(("gate", tuple(sorted(ask.deny_waivers))))
        if "rule-1" in ask.deny_waivers:
            return None
        return Refusal.host(
            "hook_deny", "denied: rule-1", DENY_CAUSE_POLICY, {"rule_id": "deny-rules"}
        )


def _deny_pass(log: list, keys: frozenset[str]):
    async def _pass(ask: Ask, refusal: Refusal) -> frozenset[str]:
        log.append(("pass", refusal.rung))
        return keys

    return _pass


@pytest.mark.asyncio
async def test_a_deny_pass_judges_again_with_the_key_waived_and_allows_once(monkeypatch):
    """A spawned sub-agent under its chat's live YOLO: the gate judges again with only
    the passed key waived, and the call is approved once with nobody asked."""
    from kiro_crew import mate_held_rules

    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [])
    log: list = []
    policy = _policy(
        log,
        gate=_WaivableGate(log),
        deny_pass=_deny_pass(log, frozenset({"rule-1"})),
        responders=(Scripted(log, "callback", False),),
    )
    ask = Ask(_event(), RecordingWire(log), "k")
    settled = await settle(ask, policy)
    assert settled == Settled("auto_approved", "deny_override", "rule")
    assert ask.deny_waivers == {"rule-1"}
    assert [e for e in log if e[0] in ("gate", "pass", "allow", "ask")] == [
        ("gate", ()),
        ("pass", "hook_deny"),
        ("gate", ("rule-1",)),
        ("allow", "req-1"),
    ]


@pytest.mark.asyncio
async def test_a_pass_a_person_allowed_on_the_card_settles_as_the_persons(monkeypatch):
    """Normal or Trust: the owner allowed the chat's override card, so the call is
    approved by a person, after the same second judgement."""
    from kiro_crew import mate_held_rules

    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [])
    log: list = []

    async def _card(ask: Ask, refusal: Refusal) -> frozenset[str]:
        ask.deny_waived_by_person = True
        return frozenset({"rule-1"})

    policy = _policy(log, gate=_WaivableGate(log), deny_pass=_card)
    ask = Ask(_event(), RecordingWire(log), "k")
    assert await settle(ask, policy) == Settled("approved", "deny_override", "person")
    assert [e for e in log if e[0] == "gate"] == [("gate", ()), ("gate", ("rule-1",))]
    row = SubagentRows("sub-1").approval(ask, Settled("approved", "deny_override", "person"))
    assert row["outcome"] == "approved"
    assert row["metadata"]["scope"] == "once"
    assert "answered_by" not in row["metadata"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [True, False])
async def test_session_overrides_reach_the_first_judgement(monkeypatch, answer):
    """A rule the chat allows for this session is waived from the first judgement
    on, so the call meets the surface's own prompt, as the chat's own call does."""
    from kiro_crew import mate_held_rules

    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [])
    log: list = []

    async def _session(ask: Ask) -> frozenset[str]:
        return frozenset({"rule-1"})

    async def _no_pass(ask: Ask, refusal: Refusal) -> frozenset[str]:
        raise AssertionError("no refusal reaches the pass")

    policy = _policy(
        log,
        gate=_WaivableGate(log),
        deny_pass=_no_pass,
        responders=(Scripted(log, "callback", answer),),
    )
    policy = dataclasses.replace(policy, session_waivers=_session)
    settled = await settle(Ask(_event(), RecordingWire(log), "k"), policy)
    assert settled.approved is answer
    assert [e for e in log if e[0] == "gate"] == [("gate", ("rule-1",))]
    assert any(e[0] == "ask" for e in log)


@pytest.mark.asyncio
async def test_a_pass_adds_its_key_to_the_session_overrides(monkeypatch):
    """The second judgement keeps the chat's session overrides beside the new key."""
    from kiro_crew import mate_held_rules

    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [])
    log: list = []

    class _Gate:
        def judge(self, ask: Ask) -> Refusal | None:
            log.append(("gate", tuple(sorted(ask.deny_waivers))))
            if "rule-1" in ask.deny_waivers and "rule-2" in ask.deny_waivers:
                return None
            return Refusal.host(
                "hook_deny", "denied: rule-1", DENY_CAUSE_POLICY, {"rule_id": "deny-rules"}
            )

    async def _session(ask: Ask) -> frozenset[str]:
        return frozenset({"rule-2"})

    policy = dataclasses.replace(
        _policy(log, gate=_Gate(), deny_pass=_deny_pass(log, frozenset({"rule-1"}))),
        session_waivers=_session,
    )
    ask = Ask(_event(), RecordingWire(log), "k")
    settled = await settle(ask, policy)
    assert settled == Settled("auto_approved", "deny_override", "rule")
    assert [e for e in log if e[0] == "gate"] == [
        ("gate", ("rule-2",)),
        ("gate", ("rule-1", "rule-2")),
    ]
    # The audit row names only the key this answer waived, not the session's.
    row = SubagentRows("sub-1").approval(ask, settled)
    assert row["metadata"]["rule"] == "rule-1"


class _TwoRuleGate:
    """A gate refusing on rule-1, and on rule-2 whatever is waived."""

    def __init__(self, log: list) -> None:
        self.log = log

    def judge(self, ask: Ask) -> Refusal | None:
        self.log.append(("gate", tuple(sorted(ask.deny_waivers))))
        rule = "rule-2" if "rule-1" in ask.deny_waivers else "rule-1"
        return Refusal.host(
            "hook_deny", f"denied: {rule}", DENY_CAUSE_POLICY, {"rule_id": "deny-rules"}
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("still_refused", [True, False])
async def test_a_persons_grant_is_kept_only_once_the_second_judgement_allows(
    monkeypatch, still_refused
):
    """Another rule still refuses, or the chat stopped qualifying: nothing is kept."""
    from kiro_crew import mate_held_rules

    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [])
    log: list = []
    kept: list = []

    async def _card(ask: Ask, refusal: Refusal) -> frozenset[str]:
        ask.deny_waived_by_person = True
        ask.deny_waiver_scope = "session"
        ask.deny_commit = lambda: bool(kept.append("kept")) or still_refused
        return frozenset({"rule-1"})

    gate = _TwoRuleGate(log) if still_refused else _WaivableGate(log)
    policy = _policy(log, gate=gate, deny_pass=_card)
    settled = await settle(Ask(_event(), RecordingWire(log), "k"), policy)
    assert not settled.approved
    assert kept == ([] if still_refused else ["kept"])


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["no_pass", "nothing_waived", "held", "low_fidelity"])
async def test_without_a_deny_pass_the_refusal_stands(monkeypatch, case):
    """Normal and Trust (no key passed), a surface with no pass, a held Bot limit or a
    low-fidelity child: the gate's refusal is final, as before."""
    from kiro_crew import mate_held_rules

    held = ["deny shell"] if case == "held" else []
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: held)
    log: list = []
    keys = frozenset() if case == "nothing_waived" else frozenset({"rule-1"})
    policy = _policy(
        log,
        gate=_WaivableGate(log),
        deny_pass=None if case == "no_pass" else _deny_pass(log, keys),
    )
    event = _low_fidelity_event(identity_verified=False) if case == "low_fidelity" else _event()
    settled = await settle(Ask(event, RecordingWire(log), "k"), policy)
    assert settled.outcome == "refused" and settled.rung == "hook_deny"
    assert ("allow", "req-1") not in log
    assert log.count(("gate", ())) == 1 and ("gate", ("rule-1",)) not in log


@pytest.mark.asyncio
async def test_acp_wire_carries_a_passed_key_to_the_transport_floor():
    calls: list = []

    class _WaiverClient:
        async def approve_tool(self, request_id, **kw):
            calls.append((request_id, kw))
            return True

    ask = Ask(_event(), None, "k")
    ask.deny_waivers = frozenset({"rule-1"})
    assert await AcpWire(_WaiverClient()).allow(ask) is True
    assert calls == [("req-1", {"deny_waivers": frozenset({"rule-1"})})]


def test_a_deny_pass_approval_row_names_yolo():
    ask = Ask(_event(), None, "subagent:a1")
    ask.deny_pass_keys = frozenset({"rule-1"})
    ask.deny_waivers = frozenset({"rule-1"})
    row = SubagentRows("a1").approval(ask, Settled("auto_approved", "deny_override", "rule"))
    assert row["outcome"] == "auto_approved"
    assert row["metadata"] == {
        "subagent_id": "a1",
        "reason": "deny_override",
        "scope": "once",
        "answered_by": "yolo",
        "rule": "rule-1",
    }
