"""By default every caller shares one pool of agent processes (one local user).

Different people, an app's agent turn, a system caller and an unknown caller all
take the one pool principal, and an app turn is an origin that shares. Turning on
``agent.chat_runtime_sharing_isolate_people`` restores the one-person rule (pinned
by the modules that import ``sharing_isolated``).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.acp import chat_runtime_sharing as sharing
from kiro_crew.acp import chat_runtime_sharing_fabric as sharing_fabric
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.shared_crew import identity
from kiro_crew.shared_crew.attribution import stamp_creator
from kiro_crew.shared_crew.contracts import ActorContext, Principal, Transport

#: The head's sharing rules are the runtime fabric's; main's preview answer is
#: pinned by main's own copy of these tests (Guard 3).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _slot(key: str, creator: Principal) -> SimpleNamespace:
    slot = SimpleNamespace(key=key, _created_by="", _origin="", _attribution=None)
    stamp_creator(slot, ActorContext(principal=creator, request_id="r", transport=Transport.HTTP))
    return slot


@pytest.fixture
def slots():
    from kiro_crew.dashboard.state_parts.dashboard_state import _share_principal

    state = SimpleNamespace(_slots={})
    sharing_fabric.set_share_principal_reader(lambda key: _share_principal(state, key))
    yield state._slots
    sharing_fabric.set_share_principal_reader(None)


def test_the_setting_ships_unset():
    """Unset follows Shared Crew (``test_chat_runtime_sharing_people_default``)."""
    assert KiroCrewConfig().agent.chat_runtime_sharing_isolate_people is None


def test_every_caller_takes_the_pool_by_default(slots, monkeypatch):
    monkeypatch.setattr(sharing_fabric, "isolates_people", lambda: False)
    slots["chat-a"] = _slot("chat-a", identity.local_operator_principal("alice"))
    slots["chat-b"] = _slot("chat-b", identity.local_operator_principal("bob"))
    slots["chat-u"] = _slot("chat-u", Principal.unknown())
    keys = ["dashboard:chat-a", "dashboard:chat-b", "dashboard:chat-u", "dashboard:chat-gone"]
    assert {sharing_fabric.share_principal_of(k) for k in keys} == {sharing_fabric.POOL_PRINCIPAL}


def test_isolating_people_restores_the_one_person_rule(slots, monkeypatch):
    monkeypatch.setattr(sharing_fabric, "isolates_people", lambda: True)
    slots["chat-a"] = _slot("chat-a", identity.local_operator_principal("alice"))
    slots["chat-u"] = _slot("chat-u", Principal.unknown())
    assert sharing_fabric.share_principal_of("dashboard:chat-a") != sharing_fabric.POOL_PRINCIPAL
    assert sharing_fabric.share_principal_of("dashboard:chat-u") == "dashboard:chat-u"


@pytest.mark.parametrize(
    "session_key",
    [
        "meetings-meetings-note-taker-rf-m1",
        # A consolidation lane and a Bot's consolidation call: no KAS of their own.
        "_consolidate",
        "_consolidate-5",
        "memory-consolidation:member-rfbot-1:0a1b2c",
        # A workflow step: a warm pool worker, a cold stage, an unpooled step.
        "wf-pool:wf_000002:3",
        "wf:wf_000002:7",
        "wf-unpooled:wf_000002:0",
    ],
)
@pytest.mark.parametrize("isolated, reason", [(False, ""), (True, "origin_not_dashboard")])
def test_an_app_or_consolidation_turn_shares_unless_people_are_isolated(
    monkeypatch, isolated, reason, session_key
):
    monkeypatch.setattr(sharing_fabric, "isolates_people", lambda: isolated)
    got = sharing_fabric.chat_sharing_ineligible_reason(
        session_key=session_key,
        memory_mode="persistent",
        sharing_enabled=True,
        backend=ACP_BACKEND_KAS,
        member_context=None,
        remote_workspace=False,
        kas_engine_ready=True,
        member_scope_known=True,
        harness_enabled=True,
    )
    assert got == reason
