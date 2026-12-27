"""The instance stream: ``GET /v1/crew/events`` with no ``conversation``, what the gateway
keeps of it (``crew_api_instance_events``) and the changes that write it.

The route runs around the same stand-in for ``_run_chat`` as ``test_crew_api_responses.py``,
with the credential published as ``test_crew_api_events_sse.py`` publishes it.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from conftest_resets_token_auth import drain_crew_stream_pool
from test_crew_api_conversations import _Clock, _conversations, _create, _refusal
from test_crew_api_events_sse import SSE, _Stream
from test_crew_api_events_sse import client as _sse_client
from test_crew_api_responses import AS_OWNER, ASK, CALLERS, _ask, _valid
from test_local_authorization import ISSUER, REDIRECT, SUBJECT, VERIFIER, _tokens

from kiro_crew import executors, member_records
from kiro_crew.dashboard import crew_api_events as events
from kiro_crew.dashboard import crew_api_instance_events as instance_events
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.crew_api_conversations import OWNER, ConversationStore
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.crew_api_instance_events import (
    CONVERSATION_CREATED,
    CONVERSATION_DELETED,
    GRANT_REVOKED,
    OWNER_STREAM,
    InstanceLog,
)
from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK, ResponseStore
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

client = _sse_client  # the route fixture of the SSE tests

PATH = "/v1/crew/events"
GRANT = "grt_" + "A" * 16
OTHER = "grt_" + "B" * 16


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
    return InstanceLog(directory=tmp_path / "instance", clock=clock)


@pytest.fixture
def audit(monkeypatch):
    audit = Mock(spec=["log_api_access"])
    monkeypatch.setattr(la, "sel", lambda: audit)
    return audit


@pytest.fixture
def grants(tmp_path, clock, audit, log) -> la.LocalAuthorization:
    return la.LocalAuthorization(
        tmp_path / "local-grants" / "state.json", b"k" * 32, clock, instance_events=log
    )


def _page(log: InstanceLog, key: str = OWNER_STREAM, since: int = 0) -> list[dict[str, Any]]:
    return list(log.events_after(key, since, 1000)["events"])


def _kinds(log: InstanceLog, key: str = OWNER_STREAM) -> list[str]:
    return [event["type"] for event in _page(log, key)]


def _fail_writes_of(monkeypatch, log: InstanceLog, name: str) -> None:
    """Make every write of the stream file *name* fail, whether whole or added to."""
    for method in ("_write", "_add"):
        write = getattr(log, method)

        def _fails(path: Path, text: str, write: Any = write) -> None:
            if path.name == name:
                raise OSError("disk full")
            write(path, text)

        monkeypatch.setattr(log, method, _fails)


# ── the record ───────────────────────────────────────────────────────────────


def test_each_reader_has_its_own_numbering_and_one_event_has_one_id(log) -> None:
    log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32)
    log.announce(GRANT_REVOKED, None, (OWNER_STREAM, GRANT), grant_id=GRANT)
    owner, grant = _page(log), _page(log, GRANT)
    assert [event["seq"] for event in owner] == [1, 2]
    # The grant's stream counts its own events only: nothing shows the owner's first one.
    assert [(event["seq"], event["type"]) for event in grant] == [(1, GRANT_REVOKED)]
    assert grant[0]["event_id"] == owner[1]["event_id"]
    assert _page(log, OTHER) == []
    for event in owner:
        _valid("Event", event)
        assert event["response"] is None


@pytest.mark.parametrize("key", ["", "conv_" + "1" * 32, "grt_short", "../owner", "owner.gap"])
def test_a_key_that_names_no_stream_writes_nothing(log, key) -> None:
    with pytest.raises(ValueError):
        log.announce(CONVERSATION_CREATED, None, (key,))
    with pytest.raises(ValueError):
        log.events_after(key, 0, 10)
    log.prepare((key,))  # quiet, and still writes nothing
    assert not log.directory.exists() or list(log.directory.iterdir()) == []


def test_a_line_that_is_no_instance_event_makes_the_stream_unbelievable(log) -> None:
    log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32)
    path = log.directory / "owner.jsonl"
    line = json.loads(path.read_text(encoding="utf-8"))
    # A conversation stream's event: a response id and its own type.
    foreign = {**line, "seq": 2, "type": "turn.started", "response": "resp_" + "2" * 32}
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(foreign) + "\n")
    log._ends.clear()
    with pytest.raises(Resync) as told:
        log.events_after(OWNER_STREAM, 0, 10)
    assert told.value.latest_seq == 3  # one gap above the highest number named


def test_an_event_that_was_not_written_leaves_the_stream_broken_until_it_reads_whole(
    log, monkeypatch
) -> None:
    log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32)
    with monkeypatch.context() as failing:
        _fail_writes_of(failing, log, "owner.jsonl")
        log.announce(CONVERSATION_CREATED, "conv_" + "2" * 32)
    assert (log.directory / "owner.gap").exists()
    with pytest.raises(Resync) as told:
        log.events_after(OWNER_STREAM, 1, 10)
    # The read mended it: one gap line above the newest line, and no marker.
    assert (told.value.oldest_seq, told.value.latest_seq) == (2, 2)
    assert not (log.directory / "owner.gap").exists()
    log.announce(CONVERSATION_DELETED, "conv_" + "1" * 32)
    assert [event["seq"] for event in log.events_after(OWNER_STREAM, 2, 10)["events"]] == [3]


def test_a_change_with_uncertain_commit_breaks_every_stream(log) -> None:
    keys = (OWNER_STREAM, GRANT)
    for key in keys:
        log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32, (key,))
    with pytest.raises(OSError, match="commit uncertain"):
        with log.change(keys):
            raise OSError("commit uncertain")
    assert log._changes == 0
    for key in keys:
        with pytest.raises(Resync):
            log.events_after(key, 1, 10)


@pytest.mark.parametrize(
    "error", [ValueError("record full"), la.AuthError("invalid_grant", "refused")]
)
def test_a_change_refused_without_an_io_error_leaves_the_stream_whole(log, clock, error) -> None:
    log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32)
    with pytest.raises(type(error)) as raised:
        with log.change():
            raise error
    assert raised.value is error
    assert log._changes == 0
    assert not log._broken(OWNER_STREAM)
    log.closed_cleanly()
    after = InstanceLog(directory=log.directory, clock=clock)
    assert after.events_after(OWNER_STREAM, 1, 10)["events"] == []
    assert after.events_after(OWNER_STREAM, None, 10)["latest_seq"] == 1


def test_a_process_keeps_one_open_marker_and_takes_it_away_when_it_stops_cleanly(
    log, tmp_path, clock
) -> None:
    marker = log.directory / "owner.open"
    log.prepare()
    assert marker.exists()
    for number in range(3):
        log.announce(CONVERSATION_CREATED, "conv_" + str(number) * 32)
    # One marker for the process, not one per event, and it stays while the process runs.
    assert sorted(path.name for path in log.directory.iterdir()) == ["owner.jsonl", "owner.open"]
    log.closed_cleanly()
    assert not marker.exists()
    after = InstanceLog(directory=log.directory, clock=clock)
    assert [event["seq"] for event in after.events_after(OWNER_STREAM, 1, 10)["events"]] == [2, 3]


def test_a_process_that_dies_between_a_change_and_its_event_is_not_forgotten(log, clock) -> None:
    log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32)
    log.prepare()
    # The change is written here, and the process dies before its event is.
    after = InstanceLog(directory=log.directory, clock=clock)
    with pytest.raises(Resync) as told:
        after.events_after(OWNER_STREAM, 1, 10)
    assert told.value.latest_seq == 2
    assert [event["seq"] for event in after.events_after(OWNER_STREAM, 2, 10)["events"]] == []


def test_a_change_made_before_any_read_after_a_crash_still_tells_readers_to_resync(
    log, clock
) -> None:
    log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32)
    log.prepare()
    # The process dies here. The next one's first act is a change, not a read.
    after = InstanceLog(directory=log.directory, clock=clock)
    after.prepare()
    after.announce(CONVERSATION_CREATED, "conv_" + "2" * 32)
    with pytest.raises(Resync):
        after.events_after(OWNER_STREAM, 1, 10)
    page = after.events_after(OWNER_STREAM, None, 10)
    assert page["latest_seq"] == 3  # 2 is the gap the lost event left


def test_a_second_process_on_the_same_records_takes_the_first_ones_marker_as_a_loss(
    log, clock
) -> None:
    """One gateway runs on a data home (``gateway_lock``). Were a second process to
    write the stream while the first runs, the first one's marker reads to it as a
    gateway that died: its readers resync, and no event is passed over unseen."""
    log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32)
    second = InstanceLog(directory=log.directory, clock=clock)
    second.announce(CONVERSATION_CREATED, "conv_" + "2" * 32)
    page = second.events_after(OWNER_STREAM, None, 10)
    # 1 is the first's event, 2 the gap the second took its marker for, 3 its own.
    assert page["latest_seq"] == 3
    with pytest.raises(Resync):
        second.events_after(OWNER_STREAM, 1, 10)
    # The first finds the file is not as it wrote it, reads it whole, and numbers on.
    log.announce(CONVERSATION_CREATED, "conv_" + "3" * 32)
    assert second.events_after(OWNER_STREAM, None, 10)["latest_seq"] == 4


class _Died(BaseException):
    """The process ends here."""


def test_a_change_in_flight_at_the_shutdown_step_keeps_the_marker(log, clock) -> None:
    log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32)
    with pytest.raises(_Died):
        with log.change():
            # The change is written; the shutdown step runs; the process dies before
            # the change's event is written.
            log.closed_cleanly()
            raise _Died
    assert (log.directory / "owner.open").exists()
    after = InstanceLog(directory=log.directory, clock=clock)
    with pytest.raises(Resync):
        after.events_after(OWNER_STREAM, 1, 10)
    # With no change in flight the shutdown step takes the marker away.
    log.closed_cleanly()
    assert not (log.directory / "owner.open").exists()


def test_a_revocation_cut_by_the_shutdown_step_is_not_forgotten(
    grants, clock, log, monkeypatch
) -> None:
    tokens = _tokens(grants, clock)
    log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32)
    mark = log.events_after(OWNER_STREAM, None, 10)["latest_seq"]
    write = grants._write

    def _written_then_cut(*args) -> None:
        write(*args)
        log.closed_cleanly()
        raise _Died

    monkeypatch.setattr(grants, "_write", _written_then_cut)
    with pytest.raises(_Died):
        grants.revoke_grant(tokens["grant_id"], caller=SUBJECT)
    assert grants.verify(tokens["access_token"]) is None  # the revocation was stored
    after = InstanceLog(directory=log.directory, clock=clock)
    with pytest.raises(Resync):
        after.events_after(OWNER_STREAM, mark, 10)


def test_a_stream_broken_in_memory_only_keeps_its_open_marker_at_a_clean_stop(
    log, monkeypatch
) -> None:
    log.prepare()
    with monkeypatch.context() as failing:
        _fail_writes_of(failing, log, "owner.jsonl")
        _fail_writes_of(failing, log, "owner.gap")
        log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32)
    assert OWNER_STREAM in log._unmarked
    log.closed_cleanly()
    # The marker is all that tells the next process an event was lost.
    assert (log.directory / "owner.open").exists()


def test_the_gateway_has_one_instance_log_for_each_data_home(tmp_path, monkeypatch) -> None:
    first = instance_events.gateway_instance_log()
    assert instance_events.gateway_instance_log() is first
    assert first.directory.parts[-3:] == ("member-records", "crew-api-events", "instance")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "other"))
    assert instance_events.gateway_instance_log() is not first


def test_the_end_of_a_test_waits_for_the_work_it_queued_on_the_streams_pool() -> None:
    """Run in the next test, such work calls ``gateway_instance_log()`` for this test's
    home and replaces the log the next test's route shares (``drain_crew_stream_pool``)."""
    started, release = threading.Event(), threading.Event()

    def _queued() -> None:
        started.set()
        release.wait(FALLBACK_TIMEOUT_SECS)

    job = executors.crew_stream_executor().submit(_queued)
    try:
        assert started.wait(FALLBACK_TIMEOUT_SECS)
        # A bound the drain must reach: the job above cannot end before release.
        assert not drain_crew_stream_pool(timeout=0.01)
        release.set()
        assert drain_crew_stream_pool()
        assert job.done()
    finally:
        release.set()


# ── the changes that write it: conversations ─────────────────────────────────


@pytest.fixture
def store(tmp_path, clock) -> ConversationStore:
    return ConversationStore(directory=tmp_path / "conversations", clock=clock)


def test_a_conversation_made_and_deleted_is_announced_with_its_id_alone(store, tmp_path) -> None:
    made = store.create({"note": "SECRET-META"}, OWNER)
    assert store.delete(made["id"], OWNER, ResponseStore(directory=tmp_path / "r")) is True
    page = _page(store.instance)
    assert [(e["type"], e["conversation"], e["data"]) for e in page] == [
        (CONVERSATION_CREATED, made["id"], {}),
        (CONVERSATION_DELETED, made["id"], {}),
    ]
    assert "SECRET-META" not in (store.instance.directory / "owner.jsonl").read_text("utf-8")
    # A second delete finds nothing and announces nothing.
    assert store.delete(made["id"], OWNER, ResponseStore(directory=tmp_path / "r")) is False
    assert len(_page(store.instance)) == 2


def test_a_conversation_whose_record_was_not_written_is_not_announced(store, monkeypatch) -> None:
    def _full(_record: dict[str, Any]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "_write", _full)
    with pytest.raises(OSError):
        store.create({}, OWNER)
    assert store.listed(OWNER) == []
    with pytest.raises(Resync):
        store.instance.events_after(OWNER_STREAM, 0, 10)
    assert _page(store.instance, since=1) == []


def test_a_conversation_written_before_an_io_error_leaves_a_gap(store, clock, monkeypatch) -> None:
    store.create({}, OWNER)
    mark = store.instance.events_after(OWNER_STREAM, None, 10)["latest_seq"]
    conversation_id = "conv_" + "2" * 32
    write = store._write

    def _written_then_failed(record: dict[str, Any]) -> None:
        write(record)
        raise OSError("directory sync failed")

    monkeypatch.setattr(store, "_write", _written_then_failed)
    with pytest.raises(OSError, match="directory sync failed"):
        store.create({}, OWNER, conversation_id=conversation_id)
    assert store.load(conversation_id, OWNER) is not None
    with pytest.raises(Resync):
        store.instance.events_after(OWNER_STREAM, mark, 10)
    store.instance.closed_cleanly()
    after = InstanceLog(directory=store.instance.directory, clock=clock)
    with pytest.raises(Resync):
        after.events_after(OWNER_STREAM, mark, 10)


def test_a_delete_that_failed_is_not_announced(store, tmp_path, monkeypatch) -> None:
    made = store.create({}, OWNER)
    assert _kinds(store.instance) == [CONVERSATION_CREATED]

    def _stuck(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("no")

    with monkeypatch.context() as stuck:
        stuck.setattr(Path, "unlink", _stuck)
        with pytest.raises(OSError):
            store.delete(made["id"], OWNER, ResponseStore(directory=tmp_path / "r"))
    assert store.load(made["id"], OWNER) is not None
    with pytest.raises(Resync):
        store.instance.events_after(OWNER_STREAM, 1, 10)
    assert _page(store.instance, since=2) == []


def test_an_event_that_was_not_written_leaves_the_conversation_made(store, monkeypatch) -> None:
    with monkeypatch.context() as failing:
        _fail_writes_of(failing, store.instance, "owner.jsonl")
        made = store.create({}, OWNER)
    assert store.load(made["id"], OWNER) is not None
    with pytest.raises(Resync):
        store.instance.events_after(OWNER_STREAM, 0, 10)


def test_a_conversation_removed_because_its_time_is_up_is_not_announced(store, clock) -> None:
    made = store.create({}, OWNER)
    clock.now += 10**9
    assert store.load(made["id"], OWNER) is None
    assert _kinds(store.instance) == [CONVERSATION_CREATED]


# ── the changes that write it: grants ────────────────────────────────────────


def _revoked(log: InstanceLog) -> list[dict[str, Any]]:
    return [event for event in _page(log) if event["type"] == GRANT_REVOKED]


def test_a_grant_the_owner_revokes_is_announced_once_with_its_id_alone(grants, clock, log) -> None:
    tokens = _tokens(grants, clock)
    assert grants.revoke_grant(tokens["grant_id"], caller=SUBJECT) is True
    assert grants.revoke_grant(tokens["grant_id"], caller=SUBJECT) is True
    [event] = _revoked(log)
    # No reason, no app name: the grant's id alone.
    assert (event["conversation"], event["data"]) == (None, {"grant_id": tokens["grant_id"]})
    _valid("Event", event)


def test_a_grant_the_app_gives_up_is_announced_once(grants, clock, log) -> None:
    tokens = _tokens(grants, clock)
    assert grants.revoke_token(tokens["refresh_token"]) is True
    assert grants.revoke_token(tokens["refresh_token"]) is False
    assert [e["data"]["grant_id"] for e in _revoked(log)] == [tokens["grant_id"]]


def test_a_code_used_twice_revokes_and_announces_the_grant_once(grants, clock, log) -> None:
    from test_local_authorization import _code, _pending

    request_id = _pending(grants)
    grants.decide(request_id, True, caller=SUBJECT)
    code = _code(grants, clock, request_id)
    tokens = grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    for _ in range(2):
        with pytest.raises(la.AuthError):
            grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    assert [e["data"]["grant_id"] for e in _revoked(log)] == [tokens["grant_id"]]


def test_a_refresh_token_that_comes_back_revokes_and_announces_the_grant(
    grants, clock, log
) -> None:
    first = _tokens(grants, clock)
    grants.refresh("notely-desktop", first["refresh_token"], "", ISSUER)
    with pytest.raises(la.AuthError):
        grants.refresh("notely-desktop", first["refresh_token"], "", ISSUER)
    assert [e["data"]["grant_id"] for e in _revoked(log)] == [first["grant_id"]]


def test_a_revocation_whose_record_was_not_written_is_not_announced(
    grants, clock, log, monkeypatch
) -> None:
    by_owner, by_app = _tokens(grants, clock), _tokens(grants, clock)

    def _full(*_args) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(grants, "_write", _full)
    with pytest.raises(OSError):
        grants.revoke_grant(by_owner["grant_id"], caller=SUBJECT)
    with pytest.raises(OSError):
        grants.revoke_token(by_app["refresh_token"])
    # Neither is stored. Only the owner's revoke is in effect all the same.
    assert grants.verify(by_owner["access_token"]) is None
    assert grants.verify(by_app["access_token"]) is not None
    with pytest.raises(Resync):
        log.events_after(OWNER_STREAM, 0, 10)
    assert _page(log, since=1) == []


@pytest.mark.parametrize("revocation", ["owner", "token", "code_reuse", "refresh_replay"])
def test_a_revocation_written_before_an_io_error_leaves_a_gap(
    grants, clock, log, monkeypatch, revocation
) -> None:
    from test_local_authorization import _code, _pending

    code = ""
    if revocation == "code_reuse":
        request_id = _pending(grants)
        grants.decide(request_id, True, caller=SUBJECT)
        code = _code(grants, clock, request_id)
        tokens = grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    else:
        tokens = _tokens(grants, clock)
    if revocation == "refresh_replay":
        grants.refresh("notely-desktop", tokens["refresh_token"], "", ISSUER)
    log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32)
    mark = log.events_after(OWNER_STREAM, None, 10)["latest_seq"]
    watched = _WatchedLock()
    monkeypatch.setattr(la, "_LOCK", watched)
    write, break_stream = grants._write, log._break
    broken: list[str] = []

    def _written_then_failed(*args) -> None:
        write(*args)
        raise OSError("directory sync failed")

    def _break_unlocked(key: str) -> None:
        assert not watched.locked(), "stream broken inside _LOCK"
        assert RETENTION_LOCK._is_owned()
        broken.append(key)
        break_stream(key)

    monkeypatch.setattr(grants, "_write", _written_then_failed)
    monkeypatch.setattr(log, "_break", _break_unlocked)
    with pytest.raises(OSError, match="directory sync failed"):
        if revocation == "owner":
            grants.revoke_grant(tokens["grant_id"], caller=SUBJECT)
        elif revocation == "token":
            grants.revoke_token(tokens["refresh_token"])
        elif revocation == "code_reuse":
            grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
        else:
            grants.refresh("notely-desktop", tokens["refresh_token"], "", ISSUER)
    assert grants.verify(tokens["access_token"]) is None
    # A revoke of the owner's that failed marks the grant's own stream too.
    own = [tokens["grant_id"]] if revocation == "owner" else []
    assert broken == [OWNER_STREAM, *own]
    with pytest.raises(Resync):
        log.events_after(OWNER_STREAM, mark, 10)
    log.closed_cleanly()
    after = InstanceLog(directory=log.directory, clock=clock)
    with pytest.raises(Resync):
        after.events_after(OWNER_STREAM, mark, 10)


def test_a_grant_that_expires_is_not_announced(grants, clock, log) -> None:
    tokens = _tokens(grants, clock)
    clock.now += la.REFRESH_MAX_SECS + 1
    assert grants.verify(tokens["access_token"]) is None
    assert grants.revoke_grant(tokens["grant_id"], caller=SUBJECT) is False
    assert _revoked(log) == []


def _expired_by_the_owner(grants, clock) -> None:
    tokens = _tokens(grants, clock)
    clock.now += la.REFRESH_MAX_SECS + 1
    assert grants.revoke_grant(tokens["grant_id"], caller=SUBJECT) is False


def _expired_by_the_app(grants, clock) -> None:
    tokens = _tokens(grants, clock)
    clock.now += la.REFRESH_MAX_SECS + 1
    grants.revoke_token(tokens["refresh_token"])


def _expired_and_its_code_used_again(grants, clock) -> None:
    from test_local_authorization import _code, _pending

    request_id = _pending(grants)
    grants.decide(request_id, True, caller=SUBJECT)
    code = _code(grants, clock, request_id)
    grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    clock.now += la.REFRESH_MAX_SECS + 1
    with pytest.raises(la.AuthError):
        grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)


def _expired_and_its_rotated_token_used_again(grants, clock) -> None:
    first = _tokens(grants, clock)
    grants.refresh("notely-desktop", first["refresh_token"], "", ISSUER)
    clock.now += la.REFRESH_MAX_SECS + 1
    with pytest.raises(la.AuthError):
        grants.refresh("notely-desktop", first["refresh_token"], "", ISSUER)


@pytest.mark.parametrize(
    "revoke",
    [
        _expired_by_the_owner,
        _expired_by_the_app,
        _expired_and_its_code_used_again,
        _expired_and_its_rotated_token_used_again,
    ],
)
def test_a_revoke_that_finds_its_grant_past_its_expiry_stores_nothing_and_sends_nothing(
    grants, clock, log, revoke
) -> None:
    revoke(grants, clock)
    # The event follows the stored record: the grant is gone from it, not revoked.
    assert grants.grants() == []
    assert _revoked(log) == []


def test_the_directory_that_names_the_events_directory_is_synced(log, monkeypatch) -> None:
    synced: list[Path] = []
    sync = instance_events.fsync_dir

    def _watched(path: Path) -> None:
        synced.append(Path(path))
        sync(path)

    monkeypatch.setattr(instance_events, "fsync_dir", _watched)
    log.announce(CONVERSATION_CREATED, "conv_" + "1" * 32)
    assert log.directory.parent.parent in synced


def test_a_deletion_is_synced_before_it_is_announced(store, tmp_path, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_conversations as conversations

    made = store.create({}, OWNER)
    order: list[str] = []
    sync, announce = conversations.fsync_dir, store.instance.announce

    def _sync(path: Path) -> None:
        order.append("sync")
        sync(path)

    def _announce(*args: Any, **kwargs: Any) -> None:
        order.append("announce")
        announce(*args, **kwargs)

    monkeypatch.setattr(conversations, "fsync_dir", _sync)
    monkeypatch.setattr(store.instance, "announce", _announce)
    assert store.delete(made["id"], OWNER, ResponseStore(directory=tmp_path / "r")) is True
    assert order[:2] == ["sync", "announce"]


class _WatchedLock:
    """Stands in for ``local_authorization._LOCK`` and fails when it is taken while
    this thread holds ``RETENTION_LOCK``, the lock the instance stream is written under."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.taken = 0

    def __enter__(self) -> _WatchedLock:
        assert not RETENTION_LOCK._is_owned(), "_LOCK taken inside RETENTION_LOCK"
        self._lock.acquire()
        self.taken += 1
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._lock.release()

    def locked(self) -> bool:
        return self._lock.locked()


def test_the_grant_lock_and_the_stream_lock_are_never_held_together(
    grants, clock, log, monkeypatch
) -> None:
    watched = _WatchedLock()
    monkeypatch.setattr(la, "_LOCK", watched)
    touched: list[str] = []
    for name in ("_promise", "_put"):
        original = getattr(InstanceLog, name)

        def _checked(self: InstanceLog, *args: Any, original: Any = original, name: str = name):
            assert not watched.locked(), f"the stream written ({name}) inside _LOCK"
            touched.append(name)
            return original(self, *args)

        monkeypatch.setattr(InstanceLog, name, _checked)
    from test_local_authorization import _code, _pending

    # Each of the four ways a grant becomes revoked.
    owner = _tokens(grants, clock)
    grants.revoke_grant(owner["grant_id"], caller=SUBJECT)
    app = _tokens(grants, clock)
    grants.revoke_token(app["refresh_token"])
    stolen = _tokens(grants, clock)
    grants.refresh("notely-desktop", stolen["refresh_token"], "", ISSUER)
    with pytest.raises(la.AuthError):
        grants.refresh("notely-desktop", stolen["refresh_token"], "", ISSUER)
    request_id = _pending(grants)
    grants.decide(request_id, True, caller=SUBJECT)
    code = _code(grants, clock, request_id)
    grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    with pytest.raises(la.AuthError):
        grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    assert len(_revoked(log)) == 4
    assert watched.taken and "_put" in touched and "_promise" in touched


# ── the route ────────────────────────────────────────────────────────────────


async def _get(client, headers: dict[str, str] | None = None, **query: Any):
    response = await client.get(
        PATH,
        params={name: str(value) for name, value in query.items()},
        headers=AS_OWNER if headers is None else headers,
    )
    return response, await response.json()


def _route_log(client) -> InstanceLog:
    return _conversations(client).instance


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, SSE], ids=["json", "sse"])
async def test_the_route_resolves_the_instance_off_loop_but_listens_on_loop(
    client, monkeypatch, headers
) -> None:
    log = _route_log(client)
    loop_thread = threading.current_thread()
    resolved: list[threading.Thread] = []

    def _instance(_store: ConversationStore) -> InstanceLog:
        resolved.append(threading.current_thread())
        return log

    def _on_loop(method):
        def call(*args, **kwargs):
            assert threading.current_thread() is loop_thread
            return method(*args, **kwargs)

        return Mock(side_effect=call)

    listen, unlisten = _on_loop(log.listen), _on_loop(log.unlisten)
    monkeypatch.setattr(ConversationStore, "instance", property(_instance))
    monkeypatch.setattr(log, "listen", listen)
    monkeypatch.setattr(log, "unlisten", unlisten)
    response = await client.get(PATH, headers={**AS_OWNER, **headers})
    try:
        assert response.status == 200
        if headers:
            assert await _Stream(response).frame() == "id: 0"
            log.close()
            assert await response.content.read() == b""
        else:
            assert (await response.json())["events"] == []
        assert resolved and all(thread is not loop_thread for thread in resolved)
        listen.assert_called_once_with(OWNER_STREAM)
        assert unlisten.called
        assert not log._waiting
    finally:
        response.close()


@pytest.mark.asyncio
async def test_shutdown_resolves_the_instance_off_loop_but_closes_on_loop(
    client, monkeypatch
) -> None:
    log = _route_log(client)
    loop_thread = threading.current_thread()
    resolved: list[threading.Thread] = []
    closed: list[threading.Thread] = []
    cleaned: list[threading.Thread] = []
    close, closed_cleanly = log.close, log.closed_cleanly

    def _instance(_store: ConversationStore) -> InstanceLog:
        resolved.append(threading.current_thread())
        return log

    def _close() -> None:
        closed.append(threading.current_thread())
        close()

    def _clean() -> None:
        cleaned.append(threading.current_thread())
        closed_cleanly()

    monkeypatch.setattr(ConversationStore, "instance", property(_instance))
    monkeypatch.setattr(log, "close", _close)
    monkeypatch.setattr(log, "closed_cleanly", _clean)
    await events.close_event_waits(client.app)
    assert resolved and all(thread is not loop_thread for thread in resolved)
    assert closed == [loop_thread]
    assert cleaned and all(thread is not loop_thread for thread in cleaned)
    assert _conversations(client).events.closed and log.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, SSE], ids=["json", "sse"])
@pytest.mark.parametrize("error", [OSError, member_records.RecordsNotMoved])
async def test_an_instance_resolution_error_answers_unavailable(
    client, monkeypatch, headers, error
) -> None:
    def _unavailable(_store: ConversationStore) -> InstanceLog:
        raise error("records unavailable")

    monkeypatch.setattr(ConversationStore, "instance", property(_unavailable))
    response, body = await _get(client, headers={**AS_OWNER, **headers})
    _refusal(response, body, 503, "instance_unavailable")


@pytest.mark.asyncio
async def test_shutdown_logs_an_instance_resolution_error_and_returns(
    client, monkeypatch, caplog
) -> None:
    log = _route_log(client)
    close = Mock()

    def _unavailable(_store: ConversationStore) -> InstanceLog:
        raise member_records.RecordsNotMoved("records unavailable")

    monkeypatch.setattr(ConversationStore, "instance", property(_unavailable))
    monkeypatch.setattr(log, "close", close)
    await events.close_event_waits(client.app)
    assert _conversations(client).events.closed
    close.assert_not_called()
    assert "Crew API instance stream was not closed: RecordsNotMoved" in caplog.text


@pytest.mark.asyncio
async def test_the_owner_reads_the_conversations_made_and_deleted(client) -> None:
    response, page = await _get(client, since=0)
    assert (response.status, page["events"], page["latest_seq"]) == (200, [], 0)
    _response, made = await _create(client)
    _response, turn = await _ask(client, ASK)  # a turn that starts its own conversation
    response = await client.delete(f"/v1/conversations/{made['id']}", headers=AS_OWNER)
    assert response.status == 200
    response, page = await _get(client, since=0)
    assert response.status == 200
    _valid("EventPage", page)
    assert [(e["seq"], e["type"], e["conversation"]) for e in page["events"]] == [
        (1, CONVERSATION_CREATED, made["id"]),
        (2, CONVERSATION_CREATED, turn["conversation"]["id"]),
        (3, CONVERSATION_DELETED, made["id"]),
    ]
    response, page = await _get(client, since=1, limit=1)
    assert ([e["seq"] for e in page["events"]], page["has_more"]) == ([2], True)
    response, page = await _get(client, limit=0)
    assert (page["events"], page["latest_seq"]) == ([], 3)
    response, body = await _get(client, since=4)
    _refusal(response, body, 410, "resync_required")


@pytest.mark.asyncio
async def test_a_retried_create_answered_from_its_key_announces_nothing_more(client) -> None:
    again = {**AS_OWNER, "Idempotency-Key": "slice-i-key"}
    _response, first = await _create(client, {}, headers=again)
    _response, second = await _create(client, {}, headers=again)
    assert first["id"] == second["id"]
    _response, page = await _get(client, since=0)
    assert [(e["type"], e["conversation"]) for e in page["events"]] == [
        (CONVERSATION_CREATED, first["id"])
    ]


@pytest.mark.asyncio
async def test_a_reader_told_to_resync_follows_the_recipe_and_misses_nothing(
    client, monkeypatch
) -> None:
    log = _route_log(client)
    _response, kept = await _create(client)
    with monkeypatch.context() as failing:
        _fail_writes_of(failing, log, "owner.jsonl")
        _response, lost = await _create(client)
    response, body = await _get(client, since=1)
    error = _refusal(response, body, 410, "resync_required")
    latest = error["latest_seq"]
    # The recipe: read the current state, then continue from latest_seq.
    response = await client.get("/v1/conversations", headers=AS_OWNER)
    listed = [conversation["id"] for conversation in (await response.json())["data"]]
    assert response.status == 200 and {kept["id"], lost["id"]} <= set(listed)
    response = await client.get("/v1/crew/owner/grants", headers=AS_OWNER)
    assert response.status == 200
    response, page = await _get(client, since=latest)
    assert (response.status, page["events"]) == (200, [])
    _response, later = await _create(client)
    response, page = await _get(client, since=latest)
    assert [(e["seq"], e["conversation"]) for e in page["events"]] == [(latest + 1, later["id"])]


@pytest.mark.asyncio
async def test_an_open_sse_stream_hears_each_change_as_it_happens(
    client, tmp_path, monkeypatch
) -> None:
    response = await client.get(PATH, headers={**AS_OWNER, **SSE})
    assert response.status == 200
    assert response.headers["Content-Type"].startswith("text/event-stream")
    stream = _Stream(response)
    assert await stream.frame() == "id: 0"
    _response, made = await _create(client)
    event = await stream.event()
    assert (event["type"], event["conversation"]) == (CONVERSATION_CREATED, made["id"])
    # A grant revoked in a worker thread wakes the stream too.
    log = _route_log(client)
    grant_clock = _Clock()
    grants = la.LocalAuthorization(
        tmp_path / "grants-of-test" / "state.json", b"k" * 32, grant_clock, instance_events=log
    )
    monkeypatch.setattr(la, "sel", lambda: Mock(spec=["log_api_access"]))
    tokens = _tokens(grants, grant_clock)  # type: ignore[arg-type]
    await asyncio.to_thread(lambda: grants.revoke_grant(tokens["grant_id"], caller=SUBJECT))
    event = await stream.event()
    assert (event["type"], event["data"]) == (GRANT_REVOKED, {"grant_id": tokens["grant_id"]})
    response.close()


@pytest.mark.asyncio
async def test_a_line_end_in_an_event_cannot_forge_a_frame(client) -> None:
    response = await client.get(PATH, headers={**AS_OWNER, **SSE})
    stream = _Stream(response)
    assert await stream.frame() == "id: 0"
    _route_log(client).announce(GRANT_REVOKED, None, grant_id="x\n\nevent: forged\r\u2028y")
    frame = await stream.frame()
    lines = frame.split("\n")
    assert [line.split(": ", 1)[0] for line in lines] == ["id", "event", "data"]
    assert "\r" not in frame and "\u2028" not in frame
    assert json.loads(lines[2].split(": ", 1)[1])["data"]["grant_id"].startswith("x\n\nevent")
    response.close()


@pytest.mark.asyncio
async def test_instance_and_conversation_streams_count_against_one_ceiling(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(events, "MAX_WAITING", 2)
    _response, made = await _create(client)
    counter = _conversations(client).events
    held = [
        asyncio.ensure_future(_get(client, since=1, wait=30)),
        asyncio.ensure_future(_get(client, conversation=made["id"], since=0, wait=30)),
    ]

    async def _both() -> bool:
        return counter.waits == {"owner": 2}

    await async_wait_until(_both)
    response, body = await _get(client, since=1, wait=30)
    assert _refusal(response, body, 429, "concurrency_limit")["limit"] == "event_streams"
    response = await client.get(PATH, headers={**AS_OWNER, **SSE})
    assert response.status == 429
    # The gateway's stop ends both waits and takes the instance stream's marker away.
    await events.close_event_waits(client.app)
    for request in held:
        response, page = await await_until(request, what="a held request's answer")
        assert (response.status, page["events"]) == (200, [])
    assert not (_route_log(client).directory / "owner.open").exists()
    assert counter.waits == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", CALLERS)
async def test_only_the_machine_owner_reads_the_instance_stream(
    client, monkeypatch, caller
) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    log = _route_log(client)

    def _no_read(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a refused caller must not reach the stream or wait")

    monkeypatch.setattr(log, "events_after", _no_read)
    monkeypatch.setattr(log, "listen", _no_read)
    for headers in ({}, SSE):
        response, body = await _get(client, headers={**caller, **headers}, since=0, wait=30)
        _refusal(response, body, 403, "owner_only")
    assert _conversations(client).events.waits == {}


def test_the_spec_names_every_type_the_instance_stream_writes() -> None:
    from test_crew_api_events import OPERATION

    named = OPERATION["responses"]["200"]["content"]["text/event-stream"]["x-crew-sse-events"]
    assert set(instance_events.TYPES) <= set(named)
    assert not set(OPERATION["x-crew-not-served-yet"]["events"]) & set(instance_events.TYPES)
    assert "422" in OPERATION["responses"]  # still answered for the other parts
