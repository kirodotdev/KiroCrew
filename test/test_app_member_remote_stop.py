"""A remote credential paused or revoked puts an App's running Bot turns back to asking.

The owner's ``owner_remote`` credentials are made, paused and revoked in a real grant
record; the App's installed grant and its list are the ``world`` fixture's.
"""

from __future__ import annotations

import threading
from typing import Any
from unittest.mock import Mock

import pytest
from test_app_member_unattended import (  # noqa: F401 -- world registers by import
    APP,
    _event,
    _Owner,
    _run,
    world_fixture,
)

from kiro_crew.apps import app_member_unattended as mu
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry
from kiro_crew.hooks import HookManager

OWNER = "owner"


@pytest.fixture(name="remote")
def remote_fixture(world, monkeypatch, tmp_path) -> la.LocalAuthorization:
    """A real record for the credentials, with the turn's own grant readable in it."""
    audit = Mock(spec=["log_api_access"])
    monkeypatch.setattr(la, "sel", lambda: audit)
    monkeypatch.setattr(entry, "sel", lambda: audit)
    store = la.LocalAuthorization(tmp_path / "local-grants" / "state.json", b"k" * 32)
    monkeypatch.setattr(store, "stopped_in_memory", lambda _gid: world["stopped"])
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    monkeypatch.setattr(mu, "_grant_holding_entitlement", lambda _app: "lag_1")
    return store


def _credential(store: la.LocalAuthorization) -> str:
    terms = entry.EntryTerms("Phone", ["owner:read"], [], {}, kind=la.KIND_OWNER_REMOTE, days=30)
    grant, _client_id, _secret = entry.create(store, terms, caller=OWNER)
    return str(grant["grant_id"])


def _revoke(store: la.LocalAuthorization, grant_id: str) -> None:
    assert store.revoke_grant(grant_id, caller=OWNER) is True


def _pause(store: la.LocalAuthorization, grant_id: str) -> None:
    assert store.update(grant_id, pause=True, bots=None, caller=OWNER) is not None


def _pause_then_resume(store: la.LocalAuthorization, grant_id: str) -> None:
    _pause(store, grant_id)
    assert store.resume(grant_id, caller=OWNER) is not None


STOPS = [_revoke, _pause, _pause_then_resume]


def _turn() -> mu.MemberUnattended:
    rung = _run(mu.for_turn(APP, session_key="k", agent="scout", hooks=HookManager()))
    assert rung is not None
    return rung


@pytest.mark.parametrize("stop", STOPS)
@pytest.mark.parametrize("turn_started", ["before", "after"])
@pytest.mark.parametrize("listed", [True, False])
def test_a_turn_started_before_a_credential_stopped_asks(
    world, remote, stop, turn_started, listed
) -> None:
    credential = _credential(remote)
    if turn_started == "before":
        rung = _turn()
        stop(remote, credential)
    else:
        stop(remote, credential)
        rung = _turn()
    if not listed:
        world["listed"] = None
    owner = _Owner()
    unasked = listed and turn_started == "after"
    for _call in range(2):
        assert _run(rung.approver(owner)(_event())) is unasked
    assert len(owner.asked) == (0 if unasked else 2)


@pytest.mark.parametrize("stop", STOPS)
def test_each_call_is_judged_as_it_is_cleared(world, remote, stop) -> None:
    credential = _credential(remote)
    rung = _turn()
    owner = _Owner()
    assert _run(rung.approver(owner)(_event())) is True
    stop(remote, credential)
    assert _run(rung.approver(owner)(_event())) is False
    assert len(owner.asked) == 1


@pytest.mark.parametrize("stop", STOPS)
def test_a_stop_while_the_call_is_being_cleared_asks(world, remote, monkeypatch, stop) -> None:
    from kiro_crew.dashboard import crew_api_unattended as cu

    credential = _credential(remote)
    rung = _turn()
    reads: list[int] = []

    def _listed(_grant_id: str, _event: Any, **_kw: Any) -> Any:
        reads.append(1)
        # The third read is the one after the audit row: the owner acts beside it.
        if len(reads) == 3:
            other = threading.Thread(target=stop, args=(remote, credential))
            other.start()
            other.join(30)
        return world["listed"]

    monkeypatch.setattr(cu, "listed_call", _listed)
    owner = _Owner()
    assert _run(rung.approver(owner)(_event())) is False
    assert len(owner.asked) == 1
    assert [r["outcome"] for r in world["rows"]] == ["auto_approved", "auto_approve_declined"]


@pytest.mark.parametrize("stop", STOPS)
def test_a_stop_after_the_call_was_cleared_withdraws_it_under_the_lock(world, remote, stop) -> None:
    credential = _credential(remote)
    rung = _turn()
    assert _run(rung.approver(_Owner())(_event())) is True
    assert rung.withdrawal() is None
    stop(remote, credential)
    assert rung.withdrawal() is not None


def test_a_change_that_stops_no_credential_leaves_the_turn_as_it_was(world, remote) -> None:
    credential = _credential(remote)
    rung = _turn()
    _credential(remote)
    assert entry.renew(remote, credential, 30, caller=OWNER) is not None
    assert remote.update(credential, pause=False, bots=None, caller=OWNER) is not None
    owner = _Owner()
    assert _run(rung.approver(owner)(_event())) is True
    assert owner.asked == []
