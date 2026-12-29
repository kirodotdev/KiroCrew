"""Local authorization: the owner pauses, narrows and resumes a grant.

A paused grant keeps its record and its tokens. Its access token still verifies, marked
paused, so token auth can refuse it ``grant_paused``; its refresh token still rotates and
the app can still give it up. A revoke and the grant's own expiry win over a pause.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import Mock

import pytest
from test_local_authorization import (
    ASK,
    ISSUER,
    REDIRECT,
    SUBJECT,
    VERIFIER,
    _code,
    _pending,
    _tokens,
)
from test_local_authorization import audit as _audit_fixture
from test_local_authorization import clock as _clock_fixture
from test_local_authorization import store as _store_fixture

from kiro_crew.dashboard import local_authorization as la

audit = _audit_fixture
clock = _clock_fixture
store = _store_fixture

BOTS = ["alpha", "beta", "gamma"]
MEMBER_IDS = {"alpha": "m-alpha", "beta": "m-beta", "gamma": "m-gamma"}


def _bot_grant(store: la.LocalAuthorization, clock) -> dict[str, Any]:
    """A grant holding ``bots:chat`` and ``bots:read`` with three Bots."""
    query = {**ASK, "scope": "bots:chat bots:read"}
    kind, view = store.authorize(query, bots=BOTS)
    assert kind == "created"
    request_id = str(view["request_id"])
    store.decide(
        request_id,
        True,
        ["bots:chat", "bots:read"],
        bots=BOTS,
        identities=MEMBER_IDS,
        caller=SUBJECT,
    )
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = store.authorize({**query, "request_id": request_id}, bots=BOTS)
    assert kind == "redirect"
    code = location.split("code=")[1].split("&")[0]
    return store.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)


def _pause(store: la.LocalAuthorization, grant_id: str, bots=None):
    return store.update(grant_id, pause=True, bots=bots, caller=SUBJECT)


def _record(store: la.LocalAuthorization) -> dict[str, Any]:
    return json.loads(store._path.read_text(encoding="utf-8"))


def test_a_pause_is_stored_and_the_token_verifies_marked_paused(store, clock, audit):
    tokens = _tokens(store, clock)
    clock.now += 7
    audit.reset_mock()
    view, newly = _pause(store, tokens["grant_id"])
    assert newly is True
    assert (view["status"], view["pause"]) == ("paused", {"by": "user", "at": int(clock.now)})
    stored = _record(store)["grants"][tokens["grant_id"]]
    assert (stored["status"], stored["pause"]) == ("paused", {"by": "user", "at": int(clock.now)})
    credential = store.verify(tokens["access_token"])
    assert credential is not None and credential.paused is True
    assert audit.log_api_access.call_args.kwargs["operation"] == "local_auth.pause"
    asked, _done = audit.log_api_access.call_args_list[-2:]
    assert (asked.kwargs["outcome"], asked.kwargs["critical"]) == ("requested", True)


def test_a_pause_holds_across_a_restart(store, clock, tmp_path):
    tokens = _tokens(store, clock)
    _pause(store, tokens["grant_id"])
    again = la.LocalAuthorization(store._path, b"k" * 32, clock)
    credential = again.verify(tokens["access_token"])
    assert credential is not None and credential.paused is True
    assert again.grant(tokens["grant_id"])["status"] == "paused"


def test_a_record_written_without_a_pause_reads_active(store, clock):
    tokens = _tokens(store, clock)
    stored = _record(store)["grants"][tokens["grant_id"]]
    assert "pause" not in stored and stored["status"] == "active"
    credential = store.verify(tokens["access_token"])
    assert credential is not None and credential.paused is False
    assert store.grant(tokens["grant_id"])["pause"] is None


def test_a_status_this_build_does_not_know_is_refused_everywhere(store, clock):
    tokens = _tokens(store, clock)
    record = _record(store)
    record["grants"][tokens["grant_id"]]["status"] = "throttled"
    store._write(json.dumps(record))
    assert store.verify(tokens["access_token"]) is None
    assert store.grants() == []
    assert store.resume(tokens["grant_id"], caller=SUBJECT) is None
    with pytest.raises(la.AuthError):
        store.refresh("notely-desktop", tokens["refresh_token"], "", ISSUER)


def test_pausing_a_paused_grant_writes_nothing_and_keeps_its_first_time(store, clock, audit):
    tokens = _tokens(store, clock)
    first, _ = _pause(store, tokens["grant_id"])
    clock.now += 60
    audit.reset_mock()
    store._write = Mock(side_effect=AssertionError("no write"))
    again, newly = _pause(store, tokens["grant_id"])
    assert newly is False and again["pause"] == first["pause"]
    audit.log_api_access.assert_not_called()


def test_resume_makes_it_active_and_is_idempotent(store, clock, audit):
    tokens = _tokens(store, clock)
    _pause(store, tokens["grant_id"])
    audit.reset_mock()
    view = store.resume(tokens["grant_id"], caller=SUBJECT)
    assert (view["status"], view["pause"]) == ("active", None)
    assert "pause" not in _record(store)["grants"][tokens["grant_id"]]
    assert store.verify(tokens["access_token"]).paused is False
    assert audit.log_api_access.call_args.kwargs["operation"] == "local_auth.resume"
    audit.reset_mock()
    store._write = Mock(side_effect=AssertionError("no write"))
    assert store.resume(tokens["grant_id"], caller=SUBJECT)["status"] == "active"
    audit.log_api_access.assert_not_called()


@pytest.mark.parametrize("how", ["owner", "app", "replayed-refresh", "replayed-code"])
def test_every_revoke_ends_a_paused_grant_and_it_cannot_be_resumed(store, clock, how):
    if how == "replayed-code":
        request_id = _pending(store)
        store.decide(request_id, True, None, caller=SUBJECT)
        code = _code(store, clock, request_id)
        tokens = store.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    else:
        tokens = _tokens(store, clock)
    _pause(store, tokens["grant_id"])
    if how == "owner":
        assert store.revoke_grant(tokens["grant_id"], caller=SUBJECT) is True
    elif how == "app":
        assert store.revoke_token(tokens["refresh_token"]) is True
    elif how == "replayed-refresh":
        store.refresh("notely-desktop", tokens["refresh_token"], "", ISSUER)
        with pytest.raises(la.AuthError):
            store.refresh("notely-desktop", tokens["refresh_token"], "", ISSUER)
    else:
        with pytest.raises(la.AuthError):
            store.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    assert _record(store)["grants"][tokens["grant_id"]]["status"] == "revoked"
    assert "pause" not in _record(store)["grants"][tokens["grant_id"]]
    assert store.verify(tokens["access_token"]) is None
    assert store.refused_as(tokens["access_token"]) == (la.REVOKED, tokens["grant_id"])
    assert store.resume(tokens["grant_id"], caller=SUBJECT) is None
    assert _pause(store, tokens["grant_id"]) is None


def test_a_paused_grant_refreshes_and_the_new_token_is_paused_too(store, clock):
    tokens = _tokens(store, clock)
    _pause(store, tokens["grant_id"])
    fresh = store.refresh("notely-desktop", tokens["refresh_token"], "", ISSUER)
    credential = store.verify(fresh["access_token"])
    assert credential is not None and credential.paused is True


def test_a_pause_stops_no_clock(store, clock):
    tokens = _tokens(store, clock)
    _pause(store, tokens["grant_id"])
    # The refresh runs out unused while paused: the grant is gone.
    clock.now += la.REFRESH_IDLE_SECS + 1
    assert store.grant(tokens["grant_id"]) is None
    assert store.resume(tokens["grant_id"], caller=SUBJECT) is None
    assert _pause(store, tokens["grant_id"]) is None


def test_a_paused_grant_past_its_expiry_is_gone(store, clock):
    tokens = _tokens(store, clock)
    _pause(store, tokens["grant_id"])
    record = _record(store)
    record["grants"][tokens["grant_id"]]["expires_at"] = clock.now + 10
    store._write(json.dumps(record))
    clock.now += 11
    assert store.grant(tokens["grant_id"]) is None
    assert store.verify(tokens["access_token"]) is None
    assert store.resume(tokens["grant_id"], caller=SUBJECT) is None
    assert _pause(store, tokens["grant_id"]) is None


def test_a_paused_grant_runs_no_turn_and_resume_gives_its_bots_back(store, clock):
    tokens = _bot_grant(store, clock)
    assert store.bots_a_turn_may_run(tokens["grant_id"], MEMBER_IDS) == BOTS
    _pause(store, tokens["grant_id"])
    assert store.bots_a_turn_may_run(tokens["grant_id"], MEMBER_IDS) == []
    # The list a paused grant shows still holds its Bots.
    assert store.grant(tokens["grant_id"])["bots"]["ids"] == BOTS
    store.resume(tokens["grant_id"], caller=SUBJECT)
    assert store.bots_a_turn_may_run(tokens["grant_id"], MEMBER_IDS) == BOTS


def test_removing_bots_drops_them_with_their_member_ids(store, clock, audit):
    tokens = _bot_grant(store, clock)
    audit.reset_mock()
    view, newly = store.update(tokens["grant_id"], pause=False, bots=["gamma"], caller=SUBJECT)
    assert newly is False and view["status"] == "active"
    assert view["bots"] == {"mode": "selected", "ids": ["gamma"]}
    stored = _record(store)["grants"][tokens["grant_id"]]
    assert stored["bot_member_ids"] == {"gamma": "m-gamma"}
    assert store.bots_in_range(tokens["grant_id"], MEMBER_IDS) == ["gamma"]
    assert audit.log_api_access.call_args.kwargs["operation"] == "local_auth.update_bots"


def test_bots_can_only_be_removed(store, clock):
    tokens = _bot_grant(store, clock)
    before = _record(store)
    with pytest.raises(la.BotsNotHeld):
        store.update(tokens["grant_id"], pause=True, bots=["alpha", "delta"], caller=SUBJECT)
    # Nothing is changed, the pause in the same call included.
    assert _record(store) == before


def test_an_update_that_cannot_be_written_leaves_the_grant_active(store, clock):
    tokens = _tokens(store, clock)
    store._write = Mock(side_effect=OSError("disk"))
    with pytest.raises(OSError):
        _pause(store, tokens["grant_id"])
    fresh = la.LocalAuthorization(store._path, b"k" * 32, clock)
    assert fresh.verify(tokens["access_token"]).paused is False


@pytest.mark.parametrize("fails", ["audit", "replace"])
def test_a_pause_that_is_not_written_is_not_stopped_in_memory(
    store, clock, audit, monkeypatch, fails
):
    grant_id = _tokens(store, clock)["grant_id"]
    if fails == "audit":
        audit.log_api_access.side_effect = OSError("audit")
    else:
        monkeypatch.setattr(la, "atomic_write", Mock(side_effect=OSError("disk")))
    with pytest.raises(OSError):
        _pause(store, grant_id)
    assert _record(store)["grants"][grant_id]["status"] == la.ACTIVE
    assert store.stopped_in_memory(grant_id) is False
    assert store.in_memory_stop(grant_id) == ""


def test_a_pause_is_pending_in_memory_while_its_record_replaces_the_file(store, clock, monkeypatch):
    grant_id = _tokens(store, clock)["grant_id"]
    real = la.atomic_write
    seen = []

    def write(path, serialized, **kwargs):
        seen.append(store.in_memory_stop(grant_id))
        real(path, serialized, **kwargs)
        # The file holds the pause; the write has not returned yet.
        seen.append(store.in_memory_stop(grant_id))

    monkeypatch.setattr(la, "atomic_write", write)
    _pause(store, grant_id)
    assert seen == [la.STOP_PENDING, la.STOP_PENDING]
    assert store.in_memory_stop(grant_id) == la.STOP_WRITTEN


def _stop(store: la.LocalAuthorization, grant_id: str, how: str) -> None:
    if how == "revoke":
        store.revoke_grant(grant_id, caller=SUBJECT)
    else:
        _pause(store, grant_id)


@pytest.mark.parametrize("fails", ["audit", "write"])
@pytest.mark.parametrize("how", ["revoke", "pause"])
def test_a_stop_that_was_not_written_stores_nothing(store, clock, audit, monkeypatch, how, fails):
    """A pause then stops nothing; a revoke the owner asked for keeps the grant refused."""
    tokens = _tokens(store, clock)
    with monkeypatch.context() as patch:
        if fails == "audit":
            patch.setattr(audit.log_api_access, "side_effect", OSError("the log is full"))
        else:
            patch.setattr(la, "atomic_write", Mock(side_effect=OSError("the disk is full")))
        with pytest.raises(OSError):
            _stop(store, tokens["grant_id"], how)
    assert store._load()["grants"][tokens["grant_id"]]["status"] == "active"
    credential = store.verify(tokens["access_token"])
    if how == "revoke":
        assert credential is None
        assert store.in_memory_stop(tokens["grant_id"]) == la.STOP_PENDING
        return
    assert credential is not None and credential.paused is False
    assert store.stopped_in_memory(tokens["grant_id"]) is False


@pytest.mark.parametrize("how", ["revoke", "pause"])
def test_a_stop_is_seen_in_memory_from_its_write_on(store, clock, monkeypatch, how):
    tokens = _tokens(store, clock)
    seen: list[bool] = []
    write = la.atomic_write

    def _written(*args, **kwargs):
        seen.append(store.stopped_in_memory(tokens["grant_id"]))
        write(*args, **kwargs)

    monkeypatch.setattr(la, "atomic_write", _written)
    _stop(store, tokens["grant_id"], how)
    assert seen == [True]
    assert store.stopped_in_memory(tokens["grant_id"]) is True


@pytest.mark.parametrize("how", ["revoke", "pause"])
def test_a_stop_whose_record_was_replaced_stays_when_the_sync_fails(store, clock, monkeypatch, how):
    tokens = _tokens(store, clock)
    monkeypatch.setattr(la, "fsync_dir", Mock(side_effect=OSError("the disk is full")))
    with pytest.raises(OSError):
        _stop(store, tokens["grant_id"], how)
    assert store.stopped_in_memory(tokens["grant_id"]) is True


def test_a_grant_the_record_dropped_stays_stopped_and_is_not_kept_in_memory(store, clock):
    gone = [_tokens(store, clock)["grant_id"] for _ in range(3)]
    for grant_id in gone:
        store.revoke_grant(grant_id, caller=SUBJECT)
    clock.now = max(_record(store)["grants"][gid]["expires_at"] for gid in gone) + 1
    for _ in range(2):  # the first write drops them, the next has them in no record
        kept = _tokens(store, clock)["grant_id"]
    assert not set(gone) & set(_record(store)["grants"])
    assert all(store.stopped_in_memory(grant_id) for grant_id in gone)
    assert store.stopped_in_memory(kept) is False
    assert la._WORKING[str(store._path)][0] <= set(_record(store)["grants"])


def test_a_grant_another_process_wrote_works_once_the_record_is_read(store, clock):
    """The CLI writes the record too, from a process of its own."""
    kept = _tokens(store, clock)["grant_id"]
    record = _record(store)
    record["grants"]["grt_madebythecli0001"] = dict(record["grants"][kept])
    record["grants"][kept]["status"] = "paused"
    store._path.write_text(json.dumps(record), encoding="utf-8")
    assert store.works_now("grt_madebythecli0001")
    assert store.stopped_in_memory("grt_madebythecli0001") is False
    assert store.stopped_in_memory(kept) is True
    record["grants"]["grt_damaged00000001"] = {"status": "active"}
    record["grants"]["grt_damaged00000002"] = 7
    store._path.write_text(json.dumps(record), encoding="utf-8")
    assert store.works_now("grt_madebythecli0001")
    assert store.stopped_in_memory("grt_damaged00000001") is True
    store._path.unlink()
    assert store.works_now("grt_madebythecli0001") is False
    assert store.stopped_in_memory("grt_madebythecli0001") is True


def test_a_grant_is_stopped_until_its_resume_is_written(store, clock, monkeypatch):
    tokens = _tokens(store, clock)
    _pause(store, tokens["grant_id"])
    seen: list[bool] = []

    def _failed(*_args, **_kwargs):
        seen.append(store.stopped_in_memory(tokens["grant_id"]))
        raise OSError("the disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(la, "atomic_write", _failed)
        with pytest.raises(OSError):
            store.resume(tokens["grant_id"], caller=SUBJECT)
    assert seen == [True]
    assert store.stopped_in_memory(tokens["grant_id"]) is True
    store.resume(tokens["grant_id"], caller=SUBJECT)
    assert store.stopped_in_memory(tokens["grant_id"]) is False


def test_an_owner_change_needs_a_subject(store, clock):
    tokens = _tokens(store, clock)
    with pytest.raises(ValueError):
        store.update(tokens["grant_id"], pause=True, bots=None, caller="")
    with pytest.raises(ValueError):
        store.resume(tokens["grant_id"], caller="")
