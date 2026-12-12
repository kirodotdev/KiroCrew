"""A worker an agent creates from its own session is that person's work and shares their process.

On a test host a conductor dispatched 32 workers and every one that
started founded its own KAS ("no live process in this trust scope"):
``session_create`` never stamped a creator on the worker, so
``share_principal_of`` answered each worker's own key. The worker now takes the
creator this process stamped on its caller (``inherit_live_creator``), never one
read from disk. A caller with no live creator passes on nobody.

Also here: ``KIROCREW_NO_LIMITS`` lifts the per-caller session-create window
(``create_rate``) a 32-worker dispatch ran into (``create_rate_limited``).
"""

from __future__ import annotations

import pytest
from sharing_isolated import _people_isolated  # noqa: F401
from test_mate_worker_dispatch import _create, _fresh_create_budget, crewmate  # noqa: F401

from kiro_crew import limits_off
from kiro_crew.acp import chat_runtime_sharing as sharing
from kiro_crew.dashboard import create_rate_limit as crl
from kiro_crew.shared_crew import identity
from kiro_crew.shared_crew.attribution import live_slot_creator, stamp_creator
from kiro_crew.shared_crew.contracts import ActorContext, Transport

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture
def reader(crewmate):  # noqa: F811
    from kiro_crew.dashboard.state_parts.dashboard_state import _share_principal

    state = crewmate[0]
    sharing.set_share_principal_reader(lambda key: _share_principal(state, key))
    yield
    sharing.set_share_principal_reader(None)


def test_a_worker_takes_its_caller_s_live_creator(crewmate, reader):  # noqa: F811
    state, caller, _execution = crewmate
    alice = identity.local_operator_principal("alice-token")
    stamp_creator(caller, ActorContext(principal=alice, request_id="r", transport=Transport.HTTP))
    worker = state.get_slot(_create(state, caller)["target"])
    assert live_slot_creator(worker).id == alice.id
    assert sharing.share_principal_of(f"dashboard:{worker.key}") == alice.id
    assert sharing.share_principal_of(f"dashboard:{caller.key}") == alice.id


def test_a_caller_with_no_live_creator_passes_on_nobody(crewmate, reader):  # noqa: F811
    state, caller, _execution = crewmate
    worker = state.get_slot(_create(state, caller)["target"])
    assert live_slot_creator(worker).is_unknown
    key = f"dashboard:{worker.key}"
    assert sharing.share_principal_of(key) == key


def test_the_measuring_switch_lifts_the_session_create_window(monkeypatch):
    crl.reset_for_tests()
    try:
        for n in range(crl.MAX_SESSION_CREATES_PER_WINDOW):
            assert crl.allow_create(crl.SESSION_CREATE, "dashboard:conductor", now=float(n))
        assert not crl.allow_create(crl.SESSION_CREATE, "dashboard:conductor", now=30.0)
        monkeypatch.setenv(limits_off.ENV, "create_rate")
        assert crl.allow_create(crl.SESSION_CREATE, "dashboard:conductor", now=31.0)
        assert crl.has_create_budget(crl.SESSION_CREATE, "dashboard:conductor", now=31.0)
        # Only the session window: folders keep theirs, and an unattributed caller
        # is still refused.
        assert not crl.allow_create(crl.SESSION_CREATE, "", now=31.0)
        for n in range(crl.MAX_FOLDER_CREATES_PER_WINDOW):
            crl.allow_create(crl.FOLDER_CREATE, "dashboard:conductor", now=float(n))
        assert not crl.allow_create(crl.FOLDER_CREATE, "dashboard:conductor", now=32.0)
    finally:
        crl.reset_for_tests()
