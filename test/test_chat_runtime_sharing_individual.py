"""Only one known person's sessions share a chat process.

``shared_crew.attribution.individual_principal_id`` is the one judgement of whose
process a session may share, and it is a positive list: a person (``HUMAN``) the
server established as the local operator, a tailnet login, an SSM invite or a
person the Kiro relay named. Every other class shares with nobody. Before, only
Unknown was refused, so every caller of one app token, or of the internal secret,
created slots under ONE system principal, and two people's chats made that way
landed on one KAS process.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sharing_isolated import _people_isolated  # noqa: F401

from kiro_crew.acp import chat_runtime_sharing as sharing
from kiro_crew.acp import chat_runtime_sharing_fabric as sharing_fabric
from kiro_crew.shared_crew import identity
from kiro_crew.shared_crew.admission_gate import AUTOMATION_PRINCIPAL
from kiro_crew.shared_crew.attribution import (
    SLOT_ATTRIBUTION_ATTR,
    individual_principal_id,
    restore_from_metadata,
    stamp_creator,
)
from kiro_crew.shared_crew.contracts import (
    SESSION_ATTRIBUTION_META_KEY,
    ActorContext,
    AttributionAvailability,
    Principal,
    PrincipalKind,
    Provenance,
    SessionAttribution,
    Transport,
)

#: The head's sharing rules are the runtime fabric's; main's preview answer is
#: pinned by main's own copy of these tests (Guard 3).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _human(pid: str, provenance: Provenance) -> Principal:
    return Principal(id=pid, kind=PrincipalKind.HUMAN, provenance=provenance)


_PEOPLE = {
    "local_operator": identity.local_operator_principal("owner-token"),
    "tailnet_login": identity.tailnet_principal(
        "alice@example.com", "a", Provenance.TAILSCALE_SERVE
    ),
    "ssm_invite": identity.ssm_principal("inv-1"),
}

_NOT_ONE_PERSON = {
    "unknown": Principal.unknown(),
    "internal_secret": identity.derive_principal(
        internal=True,
        app="",
        token_subject="",
        serve_peer=None,
        direct_peer=None,
        remote="127.0.0.1",
        forwarded=False,
    ),
    "app_token": identity.app_principal("notes"),
    "automation": AUTOMATION_PRINCIPAL,
    "tagged_machine": identity.tailnet_principal(
        "tagged-devices", "ci-node", Provenance.TAILSCALE_DIRECT
    ),
    "human_without_provenance": _human("p_noprov", Provenance.NONE),
    "human_marked_internal": _human("p_internal", Provenance.INTERNAL),
    "not_a_principal": "p_alice",
}


@pytest.mark.parametrize("name", sorted(_PEOPLE))
def test_one_known_person_is_individual(name):
    assert individual_principal_id(_PEOPLE[name]) == _PEOPLE[name].id


@pytest.mark.parametrize("name", sorted(_NOT_ONE_PERSON))
def test_every_other_class_is_not(name):
    assert individual_principal_id(_NOT_ONE_PERSON[name]) == ""


def _slot(key: str, creator: Principal) -> SimpleNamespace:
    """A slot whose creator THIS process stamped from a request."""
    slot = SimpleNamespace(key=key, _created_by="", _origin="", _attribution=None)
    stamp_creator(slot, ActorContext(principal=creator, request_id="r", transport=Transport.HTTP))
    return slot


@pytest.fixture
def gateway_reader():
    """The gateway's own reader over a slot table the test fills in."""
    from kiro_crew.dashboard.state_parts.dashboard_state import _share_principal

    state = SimpleNamespace(_slots={})
    sharing_fabric.set_share_principal_reader(lambda key: _share_principal(state, key))
    yield state._slots
    sharing_fabric.set_share_principal_reader(None)


@pytest.mark.parametrize("name", sorted(set(_NOT_ONE_PERSON) - {"not_a_principal"}))
def test_two_slots_one_non_person_created_never_share(gateway_reader, name):
    """Alice's and Bob's chats both opened through one app (or the internal secret)
    record the same system creator: they must still be two scopes."""
    creator = _NOT_ONE_PERSON[name]
    gateway_reader["chat-alice"] = _slot("chat-alice", creator)
    gateway_reader["chat-bob"] = _slot("chat-bob", creator)
    alice = sharing_fabric.share_principal_of("dashboard:chat-alice")
    bob = sharing_fabric.share_principal_of("dashboard:chat-bob")
    assert alice == "dashboard:chat-alice" and bob == "dashboard:chat-bob"


def test_two_people_never_share_and_one_person_does(gateway_reader):
    alice = identity.tailnet_principal("alice@example.com", "a", Provenance.TAILSCALE_SERVE)
    bob = identity.tailnet_principal("bob@example.com", "b", Provenance.TAILSCALE_SERVE)
    gateway_reader["chat-1"] = _slot("chat-1", alice)
    gateway_reader["chat-2"] = _slot("chat-2", alice)
    gateway_reader["chat-3"] = _slot("chat-3", bob)
    one, two, three = (sharing_fabric.share_principal_of(f"dashboard:chat-{n}") for n in (1, 2, 3))
    assert one == two == alice.id
    assert three == bob.id


def test_an_agent_edited_creator_record_cannot_join_another_person_s_process(gateway_reader):
    """The session metadata line is agent-editable. An agent that writes Alice's
    principal into its own chat's record, and has it restored (a gateway restart),
    or swaps the slot's attribution in place, must not land on Alice's process."""
    alice = identity.local_operator_principal("alice-token")
    gateway_reader["chat-alice"] = _slot("chat-alice", alice)
    assert sharing_fabric.share_principal_of("dashboard:chat-alice") == alice.id

    forged = {
        SESSION_ATTRIBUTION_META_KEY: SessionAttribution(
            creator=alice, availability=AttributionAvailability.RECORDED
        ).to_dict()
    }
    restored = SimpleNamespace(key="chat-mallory", _created_by="", _origin="", _attribution=None)
    restore_from_metadata(restored, forged)
    assert restored._attribution is not None and restored._attribution.creator.id == alice.id
    gateway_reader["chat-mallory"] = restored
    assert sharing_fabric.share_principal_of("dashboard:chat-mallory") == "dashboard:chat-mallory"

    # A live slot whose attribution is replaced after its stamp does not match the stamp.
    bob = identity.local_operator_principal("bob-token")
    swapped = _slot("chat-bob", bob)
    setattr(
        swapped,
        SLOT_ATTRIBUTION_ATTR,
        SessionAttribution(creator=alice, availability=AttributionAvailability.RECORDED),
    )
    gateway_reader["chat-bob"] = swapped
    assert sharing_fabric.share_principal_of("dashboard:chat-bob") == "dashboard:chat-bob"
