"""A grant's own instance stream goes with the grant (``local_authorization``,
``crew_api_instance_events.InstanceLog.remove_ended``).

Real records throughout: a local authorization record and an instance log of this
test's own. A revoke or an expiry removes the grant's stream file and markers once
the record is written; the startup step removes what a grant that is not live
left, and nothing when the record cannot be read.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_crew_api_conversations import _Clock
from test_local_authorization import ISSUER, REDIRECT, SUBJECT, VERIFIER, _code, _pending, _tokens

from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard import crew_api_instance_events as instance_events
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.crew_api_instance_events import (
    CHAT_TURN_COMPLETED,
    OWNER_STREAM,
    InstanceLog,
)
from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: A grant id no record holds: what a grant whose record is gone left behind.
GONE = "grt_" + "G" * 16


@pytest.fixture(autouse=True)
def _hermetic_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def log(tmp_path, clock, monkeypatch) -> InstanceLog:
    # Its lines are read right after a revoke: wait for them however slow the disk is.
    monkeypatch.setattr(
        "kiro_crew.dashboard.local_authorization_streams.WAIT_SECS", FALLBACK_TIMEOUT_SECS
    )
    log = InstanceLog(directory=tmp_path / "instance", clock=clock)
    monkeypatch.setattr(instance_events, "gateway_instance_log", lambda: log)
    return log


@pytest.fixture
def grants(tmp_path, clock, log, monkeypatch) -> la.LocalAuthorization:
    monkeypatch.setattr(la, "sel", lambda: Mock(spec=["log_api_access"]))
    store = la.LocalAuthorization(
        tmp_path / "local-grants" / "state.json", b"k" * 32, clock, instance_events=log
    )
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    return store


def _files(log: InstanceLog, key: str) -> set[str]:
    assert log.directory is not None
    return {path.name for path in log.directory.iterdir() if path.name.split(".")[0] == key}


def _stream(log: InstanceLog, key: str) -> None:
    """Give *key* a stream file, its open marker and a gap marker."""
    log.announce(
        CHAT_TURN_COMPLETED,
        None,
        (OWNER_STREAM,) if key == OWNER_STREAM else (OWNER_STREAM, key),
        chat="chat_" + "a" * 32,
        turn=1,
        result="completed",
    )
    log.lost(key)
    assert _files(log, key) == {f"{key}.jsonl", f"{key}.open", f"{key}.gap"}


def _owners_lines(log: InstanceLog) -> int:
    return len([e for e in log.events_after(OWNER_STREAM, 0, 1000)["events"]])


# -- a revoke --------------------------------------------------------------------------


def _owner_revokes(grants: la.LocalAuthorization, clock: _Clock, tokens: dict[str, Any]) -> None:
    assert grants.revoke_grant(tokens["grant_id"], caller=SUBJECT) is True


def _app_gives_up(grants: la.LocalAuthorization, clock: _Clock, tokens: dict[str, Any]) -> None:
    assert grants.revoke_token(tokens["refresh_token"]) is True


def _refresh_comes_back(
    grants: la.LocalAuthorization, clock: _Clock, tokens: dict[str, Any]
) -> None:
    grants.refresh("notely-desktop", tokens["refresh_token"], "", ISSUER)
    with pytest.raises(la.AuthError):
        grants.refresh("notely-desktop", tokens["refresh_token"], "", ISSUER)


@pytest.mark.parametrize("revoke", [_owner_revokes, _app_gives_up, _refresh_comes_back])
def test_a_revoked_grant_loses_its_stream_and_keeps_every_other(grants, clock, log, revoke) -> None:
    tokens, other = _tokens(grants, clock), _tokens(grants, clock)
    _stream(log, tokens["grant_id"])
    _stream(log, other["grant_id"])
    revoke(grants, clock, tokens)
    assert _files(log, tokens["grant_id"]) == set()
    assert _files(log, other["grant_id"]) == {
        f"{other['grant_id']}.jsonl",
        f"{other['grant_id']}.open",
        f"{other['grant_id']}.gap",
    }
    assert f"{OWNER_STREAM}.jsonl" in _files(log, OWNER_STREAM)


def test_a_code_used_twice_removes_the_grants_stream(grants, clock, log) -> None:
    request_id = _pending(grants)
    grants.decide(request_id, True, caller=SUBJECT)
    code = _code(grants, clock, request_id)
    tokens = grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    _stream(log, tokens["grant_id"])
    with pytest.raises(la.AuthError):
        grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    assert _files(log, tokens["grant_id"]) == set()


@pytest.mark.parametrize("write", ["authorize", "revoke another"])
def test_a_write_that_drops_an_expired_grant_removes_its_stream(grants, clock, log, write) -> None:
    old = _tokens(grants, clock)
    _stream(log, old["grant_id"])
    clock.now += la.REFRESH_MAX_SECS - 60
    young = _tokens(grants, clock)
    assert _files(log, old["grant_id"])  # that write was before the old grant's expiry
    clock.now += 120
    if write == "authorize":
        _pending(grants)
    else:
        assert grants.revoke_grant(young["grant_id"], caller=SUBJECT) is True
    assert _files(log, old["grant_id"]) == set()


def test_turning_an_installed_app_off_removes_an_expired_grants_stream(
    grants, clock, log, monkeypatch
) -> None:
    from kiro_crew.dashboard import local_authorization_installed as installed

    monkeypatch.setattr(installed, "sel", lambda: Mock(spec=["log_api_access"]))
    old = _tokens(grants, clock)
    _stream(log, old["grant_id"])
    clock.now += la.REFRESH_MAX_SECS - 60
    terms = installed.InstalledTerms("Notes", ["conversations:read"], "install-1")
    assert installed.turn_on(grants, "notes", terms, caller="app_enable")
    assert _files(log, old["grant_id"])  # that write was before the old grant's expiry
    clock.now += 120
    # The pause revokes nothing; its write drops the expired grant, whose stream goes.
    assert installed.turn_off(grants, "notes", caller="app_disable")
    assert _files(log, old["grant_id"]) == set()


def test_a_write_that_fails_removes_no_stream(grants, clock, log, monkeypatch) -> None:
    old = _tokens(grants, clock)
    _stream(log, old["grant_id"])
    clock.now += la.REFRESH_MAX_SECS - 60
    tokens = _tokens(grants, clock)
    _stream(log, tokens["grant_id"])
    clock.now += 120  # the old grant is past its expiry; no write has dropped it yet
    monkeypatch.setattr(grants, "_write", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError):
        grants.revoke_grant(tokens["grant_id"], caller=SUBJECT)
    with pytest.raises(OSError):
        _pending(grants)
    for key in (tokens["grant_id"], old["grant_id"]):
        assert _files(log, key) == {f"{key}.jsonl", f"{key}.open", f"{key}.gap"}


def test_a_stream_that_cannot_be_removed_never_fails_the_revoke(
    grants, clock, log, monkeypatch, caplog
) -> None:
    tokens = _tokens(grants, clock)
    _stream(log, tokens["grant_id"])
    monkeypatch.setattr(log, "remove", Mock(side_effect=OSError(f"/private/{tokens['grant_id']}")))
    with caplog.at_level(logging.WARNING):
        assert grants.revoke_grant(tokens["grant_id"], caller=SUBJECT) is True
    assert grants.verify(tokens["access_token"]) is None
    assert "OSError" in caplog.text and "/private/" not in caplog.text
    # grant.revoked is still written to the owner's stream.
    assert _owners_lines(log) == 2


def test_the_two_locks_are_never_held_together_while_a_stream_is_removed(
    grants, clock, log, monkeypatch
) -> None:
    tokens = _tokens(grants, clock)
    _stream(log, tokens["grant_id"])
    remove = log.remove
    held: list[bool] = []

    def _remove(key: str) -> None:
        free = la._LOCK.acquire(blocking=False)
        held.append(free)
        if free:
            la._LOCK.release()
        remove(key)

    monkeypatch.setattr(log, "remove", _remove)
    assert grants.revoke_grant(tokens["grant_id"], caller=SUBJECT) is True
    assert held == [True]


# -- the startup sweep -----------------------------------------------------------------


def _leftover(log: InstanceLog, key: str) -> None:
    """What a gateway that died left of *key*'s stream."""
    assert log.directory is not None
    log.directory.mkdir(parents=True, exist_ok=True)
    for suffix in (".jsonl", ".open", ".gap"):
        (log.directory / f"{key}{suffix}").write_text("1\n")


def test_the_startup_sweep_keeps_live_grants_and_the_owner_and_removes_the_rest(
    grants, clock, log
) -> None:
    expired = _tokens(grants, clock)["grant_id"]
    clock.now += la.REFRESH_MAX_SECS - 60
    live, paused, revoked = (_tokens(grants, clock)["grant_id"] for _ in range(3))
    assert grants.update(paused, pause=True, bots=None, caller=SUBJECT) is not None
    clock.now += 120
    _stream(log, OWNER_STREAM)
    for key in (expired, live, paused, revoked, GONE):
        _leftover(log, key)
    # The record still holds the revoked grant and the expired one, without a write.
    with la._LOCK:
        state = grants._load()
    state["grants"][revoked]["status"] = "revoked"
    grants._path.write_text(json.dumps(state))
    turn_events._open_streams()
    for key in (expired, revoked, GONE):
        assert _files(log, key) == set()
    for key in (live, paused):
        assert _files(log, key) == {f"{key}.jsonl", f"{key}.open", f"{key}.gap"}
    assert f"{OWNER_STREAM}.jsonl" in _files(log, OWNER_STREAM)


def test_the_startup_sweep_removes_nothing_when_the_record_cannot_be_read(
    grants, clock, log, caplog
) -> None:
    _leftover(log, GONE)
    _stream(log, OWNER_STREAM)
    grants._path.parent.mkdir(parents=True, exist_ok=True)
    grants._path.write_text("{not json")
    with caplog.at_level(logging.WARNING):
        turn_events._open_streams()
    assert _files(log, GONE) == {f"{GONE}.jsonl", f"{GONE}.open", f"{GONE}.gap"}
    assert "not json" not in caplog.text


def test_a_grant_made_while_the_sweep_runs_keeps_its_stream(grants, clock, log) -> None:
    _leftover(log, GONE)
    made: list[str] = []

    def stale_then_made() -> frozenset[str]:
        # Read outside the stream's lock, which another thread could otherwise block on.
        assert RETENTION_LOCK.acquire(blocking=False)
        RETENTION_LOCK.release()
        # The live set is read; a grant is made and its stream written before the
        # sweep removes anything.
        live = grants.live_grants()
        made.append(_tokens(grants, clock)["grant_id"])
        _stream(log, made[0])
        return live

    assert log.remove_ended(stale_then_made) == 3
    assert _files(log, GONE) == set()
    assert _files(log, made[0]) == {f"{made[0]}.jsonl", f"{made[0]}.open", f"{made[0]}.gap"}


def test_a_grant_made_before_the_live_set_is_read_keeps_its_stream(grants, clock, log) -> None:
    _leftover(log, GONE)
    made = _tokens(grants, clock)["grant_id"]
    _stream(log, made)
    assert log.remove_ended(grants.live_grants) == 3
    assert _files(log, made) == {f"{made}.jsonl", f"{made}.open", f"{made}.gap"}


def test_a_sweep_with_an_empty_directory_reads_nothing(tmp_path: Path) -> None:
    log = InstanceLog(directory=tmp_path / "missing")
    assert log.remove_ended(Mock(side_effect=AssertionError("not read"))) == 0
