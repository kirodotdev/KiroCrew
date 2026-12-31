"""A revoke, and every other change of a grant, while a write of an event stream hangs.

Such a write holds ``RETENTION_LOCK`` until the disk answers; here another thread holds it.
The change is stored and in effect all the same, and its events follow once the lock is
free. The second half is the grant record's own write failing or hanging: a revoke the owner
asked for keeps the grant refused, and is called done only once it is stored.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import test_crew_api_grant_stream_removal as kit
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_local_authorization import ASK, ISSUER, REDIRECT, SUBJECT, VERIFIER, _pending, _tokens

from kiro_crew import executors
from kiro_crew.apps import crew_api_grant
from kiro_crew.dashboard import crew_api_bot_wake as bot_wake
from kiro_crew.dashboard import crew_api_grant_requests as grant_routes
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_revoke_asked as revoke_asked
from kiro_crew.dashboard import local_authorization_streams as streams
from kiro_crew.dashboard import remote_credential_stops
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.crew_api_instance_events import GRANT_REVOKED, OWNER_STREAM, InstanceLog
from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    wait_until,
)

_hermetic_home, clock, grants = kit._hermetic_home, kit.clock, kit.grants
_T = TypeVar("_T")
CLIENT = "notely-desktop"


@pytest.fixture
def log(tmp_path, clock, monkeypatch) -> InstanceLog:
    made = InstanceLog(directory=tmp_path / "instance", clock=clock)
    monkeypatch.setattr(kit.instance_events, "gateway_instance_log", lambda: made)
    # What waits for the held lock here never gets it: do not wait long to find out.
    monkeypatch.setattr(streams, "WAIT_SECS", 0.01)  # flake-ok: always runs out, never raced
    made.prepare()  # as the gateway's start does
    return made


@contextlib.contextmanager
def _write_hangs() -> Iterator[None]:
    """Another thread holds the streams' lock, as a write that hangs does."""
    locked, release = threading.Event(), threading.Event()

    def hold() -> None:
        with RETENTION_LOCK:
            locked.set()
            release.wait(FALLBACK_TIMEOUT_SECS)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    try:
        assert locked.wait(FALLBACK_TIMEOUT_SECS)
        yield
    finally:
        release.set()
        holder.join(FALLBACK_TIMEOUT_SECS)


def _start(call: Callable[[], _T]) -> tuple[threading.Thread, list[Any]]:
    ended: list[Any] = []

    def run() -> None:
        try:
            ended.append(call())
        except Exception as exc:  # noqa: BLE001 - the test reads it
            ended.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, ended


def _answers(call: Callable[[], _T]) -> _T:
    """What *call* returns or raises, made in a thread that would wait for the lock held."""
    thread, ended = _start(call)
    thread.join(FALLBACK_TIMEOUT_SECS / 4)
    assert ended, "it waits for the write that hangs"
    if isinstance(ended[0], Exception):
        raise ended[0]
    return ended[0]


def _settled(log: InstanceLog) -> None:
    wait_until(lambda: not log._changes)


def _record(grants: la.LocalAuthorization, grant_id: str) -> dict[str, Any]:
    return json.loads(grants._path.read_text())["grants"][grant_id]


def _told(log: InstanceLog) -> list[str]:
    page = log.events_after(OWNER_STREAM, 0, 1000)["events"]
    return [event["data"]["grant_id"] for event in page if event["type"] == GRANT_REVOKED]


def _exchange(grants: la.LocalAuthorization, code: str) -> dict[str, Any]:
    return grants.exchange_code(CLIENT, code, REDIRECT, VERIFIER, ISSUER)


def _approved(
    grants: la.LocalAuthorization, clock: Any, entitlements: tuple[str, ...] = (), **asked: str
) -> str:
    """The code of a request with the parameters *asked* that the owner approved."""
    if entitlements:
        asked["entitlements"] = " ".join(entitlements)
    request_id = _pending(grants, **asked)
    grants.decide(request_id, True, caller=SUBJECT, entitlements=list(entitlements))
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = grants.authorize({**ASK, **asked, "request_id": request_id})
    assert kind == "redirect"
    return parse_qs(urlsplit(location).query)["code"][0]


# -- a stream's write hangs ------------------------------------------------------------


@pytest.mark.parametrize("way", ["owner", "app", "code again", "refresh again"])
def test_a_revoke_is_in_effect_while_a_stream_write_hangs(grants, clock, log, way) -> None:
    code = _approved(grants, clock)
    tokens = _exchange(grants, code)
    grant_id, access = tokens["grant_id"], tokens["access_token"]
    if way == "refresh again":
        access = grants.refresh(CLIENT, tokens["refresh_token"], "", ISSUER)["access_token"]
    kit._stream(log, grant_id)
    with _write_hangs():
        if way == "owner":
            assert _answers(lambda: grants.revoke_grant(grant_id, caller=SUBJECT)) is True
        elif way == "app":
            assert _answers(lambda: grants.revoke_token(tokens["refresh_token"])) is True
        elif way == "code again":
            with pytest.raises(la.AuthError):
                _answers(lambda: _exchange(grants, code))
        else:
            with pytest.raises(la.AuthError):
                _answers(lambda: grants.refresh(CLIENT, tokens["refresh_token"], "", ISSUER))
        assert _record(grants, grant_id)["status"] == "revoked"
        assert _answers(lambda: grants.verify(access)) is None
        assert grants.stopped_in_memory(grant_id) and not grants.revoke_asked(grant_id)
        assert kit._files(log, grant_id)  # the stream waits for the lock
    _settled(log)
    assert _told(log) == [grant_id]
    assert kit._files(log, grant_id) == set()


def test_a_refresh_answers_while_a_stream_write_hangs_and_ends_the_old_token(
    grants, clock, log
) -> None:
    tokens = _tokens(grants, clock)
    with _write_hangs():
        new = _answers(lambda: grants.refresh(CLIENT, tokens["refresh_token"], "", ISSUER))
        assert _answers(lambda: grants.verify(new["access_token"])) is not None
        assert _record(grants, tokens["grant_id"])["refresh_n"] == 1
        # The old refresh token gives nothing from here on: using it again ends the grant.
        with pytest.raises(la.AuthError):
            _answers(lambda: grants.refresh(CLIENT, tokens["refresh_token"], "", ISSUER))
        assert _answers(lambda: grants.verify(new["access_token"])) is None
    _settled(log)


def test_a_refresh_that_cannot_be_stored_leaves_the_old_token_working(
    grants, clock, log, monkeypatch
) -> None:
    tokens = _tokens(grants, clock)
    with monkeypatch.context() as broken, _write_hangs():
        broken.setattr(la, "atomic_write", _full_disk)
        with pytest.raises(OSError, match="disk full"):
            _answers(lambda: grants.refresh(CLIENT, tokens["refresh_token"], "", ISSUER))
        assert _answers(lambda: grants.verify(tokens["access_token"])) is not None
    assert not grants.revoke_asked(tokens["grant_id"])
    assert grants.refresh(CLIENT, tokens["refresh_token"], "", ISSUER)["access_token"]


@pytest.mark.parametrize("change", ["pause", "entitlement", "rate"])
def test_a_grant_narrowed_while_a_stream_write_hangs_is_narrower_at_once(
    grants, clock, log, change
) -> None:
    old = _tokens(grants, clock)["grant_id"]
    kit._stream(log, old)
    clock.now += la.REFRESH_MAX_SECS - 60
    tokens = _exchange(grants, _approved(grants, clock, ("schedules.manage",)))
    clock.now += 120  # the write below also drops the old grant, whose stream then goes
    terms: dict[str, Any] = {"pause": change == "pause", "bots": None}
    if change == "entitlement":
        terms["entitlements"] = []
    elif change == "rate":
        terms["rate_limit"] = 3
    with _write_hangs():
        assert _answers(lambda: grants.update(tokens["grant_id"], caller=SUBJECT, **terms))
        seen = _answers(lambda: grants.verify(tokens["access_token"]))
        assert seen is not None
        assert seen.paused is (change == "pause")
        assert (seen.entitlements == frozenset()) is (change == "entitlement")
        assert (seen.rate_limit_per_minute == 3) is (change == "rate")
    _settled(log)
    assert kit._files(log, old) == set()


def test_a_code_is_exchanged_once_while_a_stream_write_hangs(grants, clock, log) -> None:
    code = _approved(grants, clock, scope="chats:list")
    with _write_hangs():
        tokens = _answers(lambda: _exchange(grants, code))
        assert _answers(lambda: grants.verify(tokens["access_token"])) is not None
        assert not log.holds_marker(tokens["grant_id"])
    _settled(log)
    assert log.holds_marker(tokens["grant_id"])
    with pytest.raises(la.AuthError, match="already used"):
        _exchange(grants, code)


def test_a_code_whose_exchange_cannot_be_stored_still_works(
    grants, clock, log, monkeypatch
) -> None:
    held = _tokens(grants, clock)  # the app's earlier grant, which the failure must not touch
    code = _approved(grants, clock)
    with monkeypatch.context() as broken, _write_hangs():
        broken.setattr(la, "atomic_write", _full_disk)
        with pytest.raises(OSError, match="disk full"):
            _answers(lambda: _exchange(grants, code))
        assert _answers(lambda: grants.verify(held["access_token"])) is not None
    assert grants.verify(_exchange(grants, code)["access_token"]) is not None


def test_a_resumed_grant_answers_at_once_and_its_reader_resyncs(grants, clock, log) -> None:
    grant_id = _exchange(grants, _approved(grants, clock, scope="chats:list"))["grant_id"]
    _settled(log)
    kit._stream(log, grant_id)
    cursor = log.events_after(grant_id, None, 0)["latest_seq"]
    assert log.events_after(grant_id, cursor, 10)["events"] == []
    grants.update(grant_id, pause=True, bots=None, caller=SUBJECT)
    with _write_hangs():
        assert _answers(lambda: grants.resume(grant_id, caller=SUBJECT))["status"] == la.ACTIVE
    _settled(log)
    with pytest.raises(Resync):
        log.events_after(grant_id, cursor, 10)


def test_an_event_never_written_is_a_resync_after_a_restart(
    grants, clock, log, monkeypatch
) -> None:
    grant_id = _tokens(grants, clock)["grant_id"]
    cursor = log.events_after(OWNER_STREAM, None, 0)["latest_seq"]
    pool = ThreadPoolExecutor(1)
    pool.shutdown()
    with monkeypatch.context() as stopping:
        stopping.setattr(executors, "_crew_stream_pool", pool)
        assert grants.revoke_grant(grant_id, caller=SUBJECT) is True
    log.closed_cleanly()
    with pytest.raises(Resync):
        InstanceLog(directory=log.directory, clock=clock).events_after(OWNER_STREAM, cursor, 10)


def test_a_revoke_after_the_shutdown_step_puts_the_marker_back(
    grants, clock, log, monkeypatch
) -> None:
    grant_id = _tokens(grants, clock)["grant_id"]
    log.closed_cleanly()
    assert not log.holds_marker(OWNER_STREAM)
    monkeypatch.setattr(streams, "WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    marked: list[bool] = []
    write = grants._write

    def noting(*args: Any) -> Any:
        marked.append(log._open_path(OWNER_STREAM).exists())
        return write(*args)

    monkeypatch.setattr(grants, "_write", noting)
    assert grants.revoke_grant(grant_id, caller=SUBJECT) is True
    assert marked == [True]


# -- the grant record's own write fails or hangs ---------------------------------------


def _full_disk(*_args: Any, **_kwargs: Any) -> None:
    raise OSError("disk full")


def _restarted() -> None:
    """Forget what this process holds in memory, as a gateway that starts does."""
    for held in (la._WORKING, la._RENEWED, revoke_asked._ASKED, revoke_asked._UNSETTLED):
        held.clear()


@pytest.fixture(autouse=True)
def _nothing_asked_stays() -> Iterator[None]:
    yield
    revoke_asked._ASKED.clear()
    revoke_asked._UNSETTLED.clear()


def test_a_revoke_while_a_write_hangs_is_a_resync_after_a_restart_without_a_marker(
    grants, clock, log
) -> None:
    grant_id = _tokens(grants, clock)["grant_id"]
    cursor = log.events_after(OWNER_STREAM, None, 0)["latest_seq"]
    log.closed_cleanly()  # takes the marker away
    with _write_hangs():
        assert _answers(lambda: grants.revoke_grant(grant_id, caller=SUBJECT)) is True
        # What a gateway that dies now leaves on disk.
        wait_until(log._open_path(OWNER_STREAM).exists)
        assert not log.holds_marker(OWNER_STREAM)
    _settled(log)
    # The event is written once the write ends, and the reader is told of the gap once.
    with pytest.raises(Resync):
        log.events_after(OWNER_STREAM, cursor, 10)
    assert log.holds_marker(OWNER_STREAM)


def test_revokes_are_stored_while_every_write_of_the_streams_hangs(
    grants, clock, log, monkeypatch
) -> None:
    revoked = [_tokens(grants, clock)["grant_id"] for _ in range(2)]
    log.closed_cleanly()
    disk_back, hung = threading.Event(), []
    write = log._write

    def hangs(*args: Any) -> None:
        hung.append(threading.current_thread().name)
        assert disk_back.wait(FALLBACK_TIMEOUT_SECS)
        write(*args)

    monkeypatch.setattr(log, "_write", hangs)
    try:
        for grant_id in revoked:
            assert _answers(lambda: grants.revoke_grant(grant_id, caller=SUBJECT)) is True
            assert _record(grants, grant_id)["status"] == "revoked"
        # The marker's write is shared: the second revoke starts no second one. The other
        # write is the pool's, which holds the lock.
        wait_until(lambda: len(hung) >= 2)
        assert hung.count("crew-owner-marker") == 1
    finally:
        disk_back.set()
    _settled(log)
    assert sorted(_told(log)) == sorted(revoked)


@pytest.mark.asyncio
async def test_a_revoke_that_finds_no_record_store_is_settled(
    grants, clock, log, monkeypatch
) -> None:
    grant_id = _tokens(grants, clock)["grant_id"]
    stop = AsyncMock(return_value=0)
    monkeypatch.setattr("kiro_crew.dashboard.crew_api_response_cancel.stop_turns_of_grant", stop)
    monkeypatch.setattr(la, "gateway_local_authorization", Mock(side_effect=OSError("no home")))
    answer = await grant_routes.revoke_grant(_owner_revokes(grant_id, monkeypatch))
    assert answer.status == 503 and stop.await_count == 1
    # Else no app's turn would run a call unasked again before a restart.
    assert grants.revoke_asked(grant_id) and not revoke_asked.unsettled()


def test_a_replayed_refresh_token_ends_the_grant_in_its_record_after_a_revoke_failed(
    grants, clock, log, monkeypatch
) -> None:
    first = _tokens(grants, clock)
    grant_id = first["grant_id"]
    second = grants.refresh(CLIENT, first["refresh_token"], "", ISSUER)
    with monkeypatch.context() as broken:
        broken.setattr(la, "atomic_write", _full_disk)
        with pytest.raises(OSError, match="disk full"):
            grants.revoke_grant(grant_id, caller=SUBJECT)
    with pytest.raises(la.AuthError):
        grants.refresh(CLIENT, second["refresh_token"], "", ISSUER)
    assert _record(grants, grant_id)["status"] == la.ACTIVE
    with pytest.raises(la.AuthError):
        grants.refresh(CLIENT, first["refresh_token"], "", ISSUER)
    assert _record(grants, grant_id)["status"] == "revoked"


def test_a_refresh_that_waited_for_the_record_gives_no_token_once_the_owner_revokes(
    grants, clock, log, monkeypatch
) -> None:
    tokens = _tokens(grants, clock)
    load = grants._load

    def owner_asks_meanwhile() -> dict[str, Any]:
        revoke_asked.ask(tokens["grant_id"])
        return load()

    monkeypatch.setattr(grants, "_load", owner_asks_meanwhile)
    with pytest.raises(la.AuthError) as refused:
        grants.refresh(CLIENT, tokens["refresh_token"], "", ISSUER)
    assert refused.value.error == "invalid_grant"
    assert _record(grants, tokens["grant_id"])["refresh_n"] == 0


def test_a_call_cleared_before_the_owner_revokes_is_withdrawn_before_any_thread_runs(
    monkeypatch,
) -> None:
    from kiro_crew.apps.app_member_unattended import MemberUnattended

    monkeypatch.setattr(
        "kiro_crew.dashboard.crew_api_unattended.still_approvable", lambda *_args: True
    )
    rung = MemberUnattended(
        "notes",
        "grt_app",
        session_key="k",
        agent="scout",
        hooks=None,
        remote_mark=remote_credential_stops.count(),
    )
    rung._approving = 1
    assert rung.withdrawal() is None
    attempt = revoke_asked.ask("grt_remote")
    assert rung.withdrawal() is not None
    # It failed for want of a thread: what was asked for before it stays withdrawn.
    attempt.failed()
    assert not revoke_asked.unsettled() and revoke_asked.asked("grt_remote")
    assert rung.withdrawal() is not None


@pytest.mark.asyncio
async def test_a_revoke_that_failed_settles_neither_the_next_one_nor_itself_twice(
    grants, clock, log, monkeypatch
) -> None:
    grant_id = _tokens(grants, clock)["grant_id"]
    stop = AsyncMock(return_value=0)
    monkeypatch.setattr("kiro_crew.dashboard.crew_api_response_cancel.stop_turns_of_grant", stop)
    monkeypatch.setattr(la, "atomic_write", _full_disk)
    again = revoke_asked.ask(grant_id)  # the owner asked twice, and this one still waits
    before = remote_credential_stops.count()
    answer = await grant_routes.revoke_grant(_owner_revokes(grant_id, monkeypatch))
    assert answer.status == 503
    # No turn asked for from here on runs a call unasked before the other has settled.
    assert revoke_asked.unsettled()
    # Counted once: a turn asked for after it is not stopped by the same failure.
    assert remote_credential_stops.count() == before + 1
    again.over()
    assert not revoke_asked.unsettled()


def test_a_grant_is_refused_while_the_write_of_its_revoke_hangs(
    grants, clock, log, monkeypatch
) -> None:
    tokens = _tokens(grants, clock)
    grant_id = tokens["grant_id"]
    writing, disk_back = threading.Event(), threading.Event()
    write = la.atomic_write

    def hangs(*args: Any, **kwargs: Any) -> None:
        writing.set()
        assert disk_back.wait(FALLBACK_TIMEOUT_SECS)
        write(*args, **kwargs)

    monkeypatch.setattr(la, "atomic_write", hangs)
    revoke, ended = _start(lambda: grants.revoke_grant(grant_id, caller=SUBJECT))
    try:
        assert writing.wait(FALLBACK_TIMEOUT_SECS)
        assert la._LOCK.locked()
        assert _answers(lambda: grants.verify(tokens["access_token"])) is None
        # The record does not say revoked, so the app is not told that it does.
        assert _answers(lambda: grants.refused_as(tokens["access_token"])) == ("", "")
        assert _answers(lambda: grants.works_now(grant_id)) is False
        assert _record(grants, grant_id)["status"] == la.ACTIVE and not ended
    finally:
        disk_back.set()
        revoke.join(FALLBACK_TIMEOUT_SECS)
    assert ended == [True]
    assert _record(grants, grant_id)["status"] == "revoked" and not grants.revoke_asked(grant_id)
    assert grants.refused_as(tokens["access_token"]) == (la.REVOKED, grant_id)


def test_a_revoke_that_failed_keeps_the_grant_refused_until_it_is_stored(
    grants, clock, log, monkeypatch
) -> None:
    tokens, other = _tokens(grants, clock), _tokens(grants, clock)
    grant_id = tokens["grant_id"]
    with monkeypatch.context() as broken:
        broken.setattr(la, "atomic_write", _full_disk)
        with pytest.raises(OSError, match="disk full"):
            grants.revoke_grant(grant_id, caller=SUBJECT)
    assert _record(grants, grant_id)["status"] == la.ACTIVE
    assert grants.verify(tokens["access_token"]) is None
    assert grants.in_memory_stop(grant_id) == la.STOP_PENDING
    with pytest.raises(la.AuthError) as refused:
        grants.refresh(CLIENT, tokens["refresh_token"], "", ISSUER)
    assert refused.value.error == "invalid_grant"
    # The owner still sees it, so they can revoke it again; the other grant works.
    assert grant_id in [row["grant_id"] for row in grants.grants()]
    assert grants.verify(other["access_token"]) is not None
    assert grants.revoke_grant(grant_id, caller=SUBJECT) is True
    assert not grants.revoke_asked(grant_id)
    _restarted()
    assert grants.verify(tokens["access_token"]) is None


def test_after_a_restart_a_grant_whose_revoke_failed_works_and_its_reader_resyncs(
    grants, clock, log, monkeypatch
) -> None:
    tokens = _tokens(grants, clock)
    grant_id = tokens["grant_id"]
    with monkeypatch.context() as broken:
        broken.setattr(la, "atomic_write", _full_disk)
        with pytest.raises(OSError, match="disk full"):
            grants.revoke_grant(grant_id, caller=SUBJECT)
    _settled(log)
    # An end of its turn meanwhile is a loss, not the end of the grant.
    assert bot_wake._grant_stream_open(grant_id) is None
    _restarted()
    assert grants.verify(tokens["access_token"]) is not None
    assert bot_wake._grant_stream_open(grant_id) is True
    with pytest.raises(Resync):
        InstanceLog(directory=log.directory, clock=clock).events_after(grant_id, 0, 10)


def test_a_revoke_that_may_not_be_on_disk_is_never_called_done(
    grants, clock, log, monkeypatch
) -> None:
    grant_id = _tokens(grants, clock)["grant_id"]

    def no_sync(_path: Any) -> None:
        raise OSError("sync failed")

    with monkeypatch.context() as broken:
        broken.setattr(la, "fsync_dir", no_sync)
        for _ in range(2):  # the file says revoked from the first time on
            with pytest.raises(la.RecordNotSynced):
                grants.revoke_grant(grant_id, caller=SUBJECT)
            assert _record(grants, grant_id)["status"] == "revoked"
    _settled(log)
    assert log._marker_path(grant_id).exists()
    assert grants.revoke_grant(grant_id, caller=SUBJECT) is True
    # Its stream goes with it, also when it was the second call that stored the revoke.
    _settled(log)
    assert not log._marker_path(grant_id).exists()


def _owner_revokes(grant_id: str, monkeypatch) -> web.Request:
    """The owner's request to revoke *grant_id*."""

    async def owner(*_args: Any) -> None:
        return None

    monkeypatch.setattr(grant_routes, "_host_owner_refusal", owner)
    path = f"/v1/crew/owner/grants/{grant_id}"
    request = make_mocked_request("DELETE", path, match_info={"grant_id": grant_id})
    request["user"] = SUBJECT
    return request


@pytest.mark.parametrize("stored", [True, False])
@pytest.mark.asyncio
async def test_the_revoke_route_answers_when_no_shared_thread_is_free(
    grants, clock, log, monkeypatch, stored
) -> None:
    tokens = _tokens(grants, clock)
    grant_id = tokens["grant_id"]
    stopped: list[str] = []

    async def stop(_request: Any, grant: str) -> int:
        await asyncio.to_thread(stopped.append, grant)
        return 1

    monkeypatch.setattr("kiro_crew.dashboard.crew_api_response_cancel.stop_turns_of_grant", stop)
    monkeypatch.setattr(grant_routes, "STOP_WAIT_SECS", 0.05)  # flake-ok: no thread, so it runs out
    if not stored:
        monkeypatch.setattr(la, "atomic_write", _full_disk)
    request = _owner_revokes(grant_id, monkeypatch)
    disk_back = threading.Event()
    shared = ThreadPoolExecutor(1)
    asyncio.get_running_loop().set_default_executor(shared)
    shared.submit(disk_back.wait, FALLBACK_TIMEOUT_SECS)
    try:
        answer = await grant_routes.revoke_grant(request)
        assert answer.status == (200 if stored else 503)
        assert grants.verify(tokens["access_token"]) is None
        assert _record(grants, grant_id)["status"] == ("revoked" if stored else la.ACTIVE)
        assert not stopped
    finally:
        disk_back.set()
    # The stop was not given up: it ends once a thread is free.
    await async_wait_until(lambda: stopped == [grant_id] and not grant_routes._STILL_STOPPING)


@pytest.mark.asyncio
async def test_the_revoke_route_stops_the_turns_and_answers_503_when_the_write_hangs(
    grants, clock, log, monkeypatch
) -> None:
    grant_id = _tokens(grants, clock)["grant_id"]
    disk_back = threading.Event()
    write = la.atomic_write

    def hangs(*args: Any, **kwargs: Any) -> None:
        assert disk_back.wait(FALLBACK_TIMEOUT_SECS)
        write(*args, **kwargs)

    stopped: list[str] = []
    schedules: list[str] = []

    async def stop(_request: Any, grant: str) -> int:
        stopped.append(grant)
        return 1

    async def delete_schedules(_state: Any, grant: str) -> int:
        schedules.append(grant)
        return 1

    monkeypatch.setattr("kiro_crew.dashboard.crew_api_response_cancel.stop_turns_of_grant", stop)
    monkeypatch.setattr(
        "kiro_crew.dashboard.crew_api_schedules.remove_grant_schedules", delete_schedules
    )
    monkeypatch.setattr(la, "atomic_write", hangs)
    request = _owner_revokes(grant_id, monkeypatch)
    try:
        with monkeypatch.context() as short:
            short.setattr(la, "RECORD_LOCK_SECS", 0.05)  # flake-ok: the write hangs: it runs out
            answer = await grant_routes.revoke_grant(request)
        assert answer.status == 503
        said = json.loads(answer.body)
        assert said["code"] == "instance_unavailable"
        assert "revoke it again" in said["error"]
        assert stopped == [grant_id]
        assert _record(grants, grant_id)["status"] == la.ACTIVE
        assert grants.revoke_asked(grant_id) and not schedules
    finally:
        disk_back.set()
    # Stored after the answer: the grant's schedules go all the same.
    await async_wait_until(lambda: schedules == [grant_id])
    assert not grants.revoke_asked(grant_id)
    assert (await grant_routes.revoke_grant(request)).status == 200
    assert _record(grants, grant_id)["status"] == "revoked"


@pytest.mark.asyncio
async def test_the_revoke_route_refuses_the_grant_when_every_revoke_thread_waits(
    grants, clock, log, monkeypatch
) -> None:
    tokens = _tokens(grants, clock)
    disk_back = threading.Event()
    stopped: list[str] = []

    async def stop(_request: Any, grant: str) -> int:
        stopped.append(grant)
        return 1

    monkeypatch.setattr("kiro_crew.dashboard.crew_api_response_cancel.stop_turns_of_grant", stop)
    with ThreadPoolExecutor(1) as revokes:
        monkeypatch.setattr(executors, "_crew_revoke_pool", revokes)
        revokes.submit(disk_back.wait, FALLBACK_TIMEOUT_SECS)
        try:
            request = _owner_revokes(tokens["grant_id"], monkeypatch)
            with monkeypatch.context() as short:
                short.setattr(la, "RECORD_LOCK_SECS", 0.05)  # flake-ok: no thread: it runs out
                assert (await grant_routes.revoke_grant(request)).status == 503
            assert grants.verify(tokens["access_token"]) is None
            assert _record(grants, tokens["grant_id"])["status"] == la.ACTIVE
            # The stop needs none of the threads the revokes wait on.
            assert stopped == [tokens["grant_id"]]
        finally:
            disk_back.set()
        await async_wait_until(lambda: not grants.revoke_asked(tokens["grant_id"]))
    assert _record(grants, tokens["grant_id"])["status"] == "revoked"


@pytest.mark.asyncio
async def test_a_revoke_that_gets_no_thread_answers_503_and_stops_the_turns(
    grants, clock, log, monkeypatch
) -> None:
    tokens = _tokens(grants, clock)
    stopped: list[str] = []
    built_on: list[str] = []

    async def stop(_request: Any, grant: str) -> int:
        stopped.append(grant)
        return 1

    def no_thread() -> Any:
        built_on.append(threading.current_thread().name)
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr("kiro_crew.dashboard.crew_api_response_cancel.stop_turns_of_grant", stop)
    monkeypatch.setattr(executors, "_crew_revoke_pool", None)
    monkeypatch.setattr(executors, "crew_revoke_executor", no_thread)
    before = remote_credential_stops.count()
    answer = await grant_routes.revoke_grant(_owner_revokes(tokens["grant_id"], monkeypatch))
    assert answer.status == 503 and stopped == [tokens["grant_id"]]
    assert built_on and built_on != [threading.current_thread().name]  # not on the event loop
    assert grants.verify(tokens["access_token"]) is None
    assert remote_credential_stops.count() > before and not revoke_asked.unsettled()


@pytest.mark.asyncio
async def test_the_start_builds_both_pools_off_the_event_loop(monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    built: list[tuple[str, bool]] = []
    in_loop = threading.get_ident()

    def build(name: str) -> None:
        built.append((name, threading.get_ident() == in_loop))

    async def opened(_open_streams: Any) -> None:
        built.append(("opened", False))

    monkeypatch.setattr(executors, "crew_stream_executor", lambda: build("stream"))
    monkeypatch.setattr(executors, "crew_revoke_executor", lambda: build("revoke"))
    monkeypatch.setattr(turn_events, "stream_write", opened)
    monkeypatch.setattr(turn_events, "_OPEN_TASKS", set())
    await turn_events.open_chat_turn_streams(None)
    await await_until(asyncio.gather(*turn_events._OPEN_TASKS))
    assert built == [("stream", False), ("revoke", False), ("opened", False)]


@pytest.mark.asyncio
async def test_the_gateway_starts_when_the_pools_cannot_be_built(monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    opened = AsyncMock()
    monkeypatch.setattr(turn_events, "warm_crew_executors", Mock(side_effect=MemoryError))
    monkeypatch.setattr(turn_events, "stream_write", opened)
    monkeypatch.setattr(turn_events, "_OPEN_TASKS", set())
    await await_until(asyncio.ensure_future(turn_events.open_chat_turn_streams(None)))
    await await_until(asyncio.gather(*turn_events._OPEN_TASKS))
    opened.assert_awaited_once()


@pytest.mark.asyncio
async def test_the_start_goes_on_only_when_the_pools_are_built(monkeypatch) -> None:
    """Nothing asks for the pool on the loop while a thread still builds it."""
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    building, release, opened = threading.Event(), threading.Event(), AsyncMock()

    def build() -> None:
        building.set()
        release.wait()

    monkeypatch.setattr(turn_events, "warm_crew_executors", build)
    monkeypatch.setattr(turn_events, "stream_write", opened)
    monkeypatch.setattr(turn_events, "_OPEN_TASKS", set())
    start = asyncio.ensure_future(turn_events.open_chat_turn_streams(None))
    try:
        await async_wait_until(building.is_set)  # the loop runs meanwhile
        assert not start.done() and not turn_events._OPEN_TASKS
    finally:
        release.set()
    await await_until(start)
    await await_until(asyncio.gather(*turn_events._OPEN_TASKS))
    opened.assert_awaited_once()


@pytest.mark.parametrize("error", [RuntimeError("can't start new thread"), MemoryError()])
def test_a_pool_that_cannot_be_built_does_not_keep_the_other_from_it(monkeypatch, error) -> None:
    revoke = Mock()
    monkeypatch.setattr(executors, "crew_stream_executor", Mock(side_effect=error))
    monkeypatch.setattr(executors, "crew_revoke_executor", revoke)
    executors.warm_crew_executors()
    revoke.assert_called_once()


@pytest.mark.parametrize("read", ["verify", "works_now", "workspace_roots"])
def test_a_request_that_waits_for_the_record_is_refused_when_the_owner_revokes_meanwhile(
    grants, clock, log, monkeypatch, read
) -> None:
    tokens = _tokens(grants, clock)
    grant_id = tokens["grant_id"]
    load = grants._load

    def owner_asks_meanwhile() -> dict[str, Any]:
        revoke_asked.ask(grant_id)
        return load()

    # Past the first check and inside the lock: the owner asks while the request waited.
    monkeypatch.setattr(grants, "_load", owner_asks_meanwhile)
    shown = tokens["access_token"] if read == "verify" else grant_id
    assert not getattr(grants, read)(shown)
    assert _record(grants, grant_id)["status"] == la.ACTIVE


@pytest.mark.parametrize("way", ["resume", "renew"])
def test_a_grant_whose_revoke_is_not_stored_is_not_given_back(
    grants, log, monkeypatch, way
) -> None:
    from kiro_crew.dashboard import local_authorization_entry as entry

    monkeypatch.setattr(entry, "sel", lambda: Mock(spec=["log_api_access"]))
    terms = entry.EntryTerms("Desk", ["owner:read"], [], {}, kind=la.KIND_OWNER_REMOTE)
    grant_id = entry.create(grants, terms, caller=SUBJECT)[0]["grant_id"]
    grants.update(grant_id, pause=True, bots=None, caller=SUBJECT)
    if way == "resume":  # paused because its App is off: the owner is still told of the revoke
        state = json.loads(grants._path.read_text())
        state["grants"][grant_id]["pause"]["by"] = la.PAUSED_BY_APP_OFF
        grants._path.write_text(json.dumps(state))
    with monkeypatch.context() as broken:
        broken.setattr(la, "atomic_write", _full_disk)
        with pytest.raises(OSError, match="disk full"):
            grants.revoke_grant(grant_id, caller=SUBJECT)
    before = _record(grants, grant_id)
    with pytest.raises(la.RevokeNotStored):
        if way == "resume":
            grants.resume(grant_id, caller=SUBJECT)
        else:
            entry.renew(grants, grant_id, 1, caller=SUBJECT)
    assert _record(grants, grant_id) == before
    assert grants.revoke_grant(grant_id, caller=SUBJECT) is True


def test_a_revoke_that_cannot_even_read_the_record_counts_as_a_stopped_credential(
    grants, clock, log, monkeypatch
) -> None:
    grant_id = _tokens(grants, clock)["grant_id"]
    before = remote_credential_stops.count()
    monkeypatch.setattr(la, "RECORD_LOCK_SECS", 0.01)  # flake-ok: the lock is held throughout
    with la._WRITER, pytest.raises(la.RecordBusy):
        _answers(lambda: grants.revoke_grant(grant_id, caller=SUBJECT))
    # A turn a remote credential asked for runs no further call unasked.
    assert remote_credential_stops.count() > before and grants.revoke_asked(grant_id)


@pytest.mark.parametrize("kind", ["entry", "installed"])
def test_a_grant_whose_revoke_is_not_stored_gives_no_new_token(
    grants, log, monkeypatch, kind
) -> None:
    from kiro_crew.dashboard import local_authorization_entry as entry
    from kiro_crew.dashboard import local_authorization_installed as installed

    for module in (entry, installed):
        monkeypatch.setattr(module, "sel", lambda: Mock(spec=["log_api_access"]))
    if kind == "entry":
        terms = entry.EntryTerms("Desk", ["responses:write"], [], {})
        view, client_id, secret = entry.create(grants, terms, caller=SUBJECT)
        grant_id = view["grant_id"]

        def ask() -> None:
            entry.access_token(grants, client_id, secret, ISSUER)

    else:
        monkeypatch.setattr(crew_api_grant, "install_of", lambda _name: "install-1")
        monkeypatch.setattr(la, "_app_off", lambda _grant: False)
        made = installed.InstalledTerms("Notes", ["conversations:read"], "install-1")
        grant_id = installed.turn_on(grants, "notes", made, caller="app_enable") or ""

        def ask() -> None:
            installed.access_token(grants, "notes", ISSUER)

    ask()  # it gives one until the owner asks for the revoke
    with monkeypatch.context() as broken:
        broken.setattr(la, "atomic_write", _full_disk)
        with pytest.raises(OSError, match="disk full"):
            grants.revoke_grant(grant_id, caller=SUBJECT)
    with pytest.raises((entry.Refused, installed.NoInstalledGrant)) as refused:
        ask()
    assert refused.value.reason in (entry.UNKNOWN, installed.NO_GRANT)
    if kind == "installed":
        # The owner turns the App on again: it gets a new grant, and the old one ends.
        assert installed.turn_on(grants, "notes", made, caller="app_enable") != grant_id
        assert _record(grants, grant_id)["status"] == "revoked"
        ask()
