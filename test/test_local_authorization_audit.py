"""The audit rows around each write of a grant: they say what the record holds.

``requested`` comes before the write. The change's own outcome comes only once the new
record is in place, for every action of the owner's and of an App's lifecycle.
"""

from __future__ import annotations

import asyncio
import gc
import threading
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import pytest
from test_local_authorization import SUBJECT, _pending, _tokens
from test_local_authorization import audit as _audit_fixture
from test_local_authorization import clock as _clock_fixture
from test_local_authorization import store as _store_fixture

from kiro_crew.apps import crew_api_grant
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry
from kiro_crew.dashboard import local_authorization_installed as installed
from kiro_crew.testing.wait import default_timeout

audit = _audit_fixture
clock = _clock_fixture
store = _store_fixture

TERMS = installed.InstalledTerms("Notes", ["responses:write", "conversations:read"], "digest")


def _paused(store: la.LocalAuthorization, clock: Any) -> str:
    grant_id = _tokens(store, clock)["grant_id"]
    store.update(grant_id, pause=True, bots=None, caller=SUBJECT)
    return grant_id


def _app(store: la.LocalAuthorization) -> str:
    return str(installed.turn_on(store, "notes", TERMS, caller=SUBJECT))


def _approve(store, clock):
    request_id = _pending(store)
    return lambda: store.decide(request_id, True, caller=SUBJECT)


def _deny(store, clock):
    request_id = _pending(store)
    return lambda: store.decide(request_id, False, caller=SUBJECT)


def _revoke(store, clock):
    grant_id = _tokens(store, clock)["grant_id"]
    return lambda: store.revoke_grant(grant_id, caller=SUBJECT)


def _pause(store, clock):
    grant_id = _tokens(store, clock)["grant_id"]
    return lambda: store.update(grant_id, pause=True, bots=None, caller=SUBJECT)


def _limit(store, clock):
    grant_id = _tokens(store, clock)["grant_id"]
    return lambda: store.update(grant_id, pause=False, bots=None, rate_limit=5, caller=SUBJECT)


def _resume(store, clock):
    grant_id = _paused(store, clock)
    return lambda: store.resume(grant_id, caller=SUBJECT)


def _app_on(store, clock):
    return lambda: _app(store)


def _app_reinstalled(store, clock):
    _app(store)
    again = installed.InstalledTerms("Notes", ["responses:write"], "another digest")
    return lambda: installed.turn_on(store, "notes", again, caller=SUBJECT)


def _app_on_with_nothing(store, clock):
    _app(store)
    none = installed.InstalledTerms("Notes", [], "digest")
    return lambda: installed.turn_on(store, "notes", none, caller=SUBJECT)


def _app_off(store, clock):
    _app(store)
    return lambda: installed.turn_off(store, "notes", caller=SUBJECT)


def _app_narrowed(store, clock):
    _app(store)
    return lambda: installed.narrow(store, "notes", ["responses:write"], caller=SUBJECT)


def _app_removed(store, clock):
    _app(store)
    return lambda: installed.remove(store, "notes", caller=SUBJECT)


def _remote(store: la.LocalAuthorization) -> str:
    terms = entry.EntryTerms("Laptop", ["owner:read"], [], {}, kind=la.KIND_OWNER_REMOTE)
    return str(entry.create(store, terms, caller=SUBJECT)[0]["grant_id"])


def _remote_made(store, clock):
    return lambda: _remote(store)


def _remote_renewed(store, clock):
    grant_id = _remote(store)
    return lambda: entry.renew(store, grant_id, 30, caller=SUBJECT)


#: Each action, and the ``(operation, outcome)`` of the changes one write of it makes.
ACTIONS: dict[str, tuple[Callable[..., Callable[[], Any]], list[tuple[str, str]]]] = {
    "approve": (_approve, [("decide", "approved")]),
    "deny": (_deny, [("decide", "denied")]),
    "revoke": (_revoke, [("revoke", "revoked")]),
    "pause": (_pause, [("pause", "updated")]),
    "limit": (_limit, [("update_rate_limit", "updated")]),
    "resume": (_resume, [("resume", "resumed")]),
    "app on": (_app_on, [("installed.create", "updated")]),
    "app reinstalled": (
        _app_reinstalled,
        [("installed.revoke", "revoked"), ("installed.create", "updated")],
    ),
    "app on with nothing": (_app_on_with_nothing, [("installed.revoke", "revoked")]),
    "app off": (_app_off, [("installed.pause", "updated")]),
    "app narrowed": (_app_narrowed, [("installed.narrow", "updated")]),
    "app removed": (_app_removed, [("installed.revoke", "revoked")]),
    "remote made": (_remote_made, [("entry.create", "created")]),
    "remote renewed": (_remote_renewed, [("entry.renew", "renewed")]),
}


@pytest.fixture(params=ACTIONS)
def action(request, store, clock, audit, monkeypatch):
    """One action ready to run, the rows it is to leave, and the log it writes them to."""
    monkeypatch.setattr(installed, "sel", lambda: audit)
    monkeypatch.setattr(entry, "sel", lambda: audit)
    prepare, changes = ACTIONS[request.param]
    act = prepare(store, clock)
    audit.reset_mock()
    return act, changes


def _rows(audit: Mock) -> list[tuple[str, str]]:
    calls = [call.kwargs for call in audit.log_api_access.call_args_list]
    assert {call["caller"] for call in calls} == {SUBJECT}
    return [(call["operation"].removeprefix("local_auth."), call["outcome"]) for call in calls]


def _requested(changes: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(operation, "requested") for operation, _done in changes]


def test_a_change_is_logged_as_asked_for_and_then_as_done(store, audit, monkeypatch, action):
    act, changes = action
    write = la.atomic_write
    before_the_write = []

    def _write(*args, **kwargs):
        before_the_write.extend(_rows(audit))
        write(*args, **kwargs)

    monkeypatch.setattr(la, "atomic_write", _write)
    act()
    assert before_the_write == _requested(changes)
    assert _rows(audit) == _requested(changes) + changes
    # Only the first must be stored at once: a busy log holds up no change that is made.
    critical = [call.kwargs["critical"] for call in audit.log_api_access.call_args_list]
    assert critical == [True] * len(changes) + [False] * len(changes)


def test_a_change_that_was_not_written_is_never_logged_as_done(store, audit, monkeypatch, action):
    act, changes = action
    before = store._path.read_bytes() if store._path.exists() else None
    monkeypatch.setattr(la, "atomic_write", Mock(side_effect=OSError("the disk is full")))
    with pytest.raises(OSError, match="the disk is full"):
        act()
    assert _rows(audit) == _requested(changes)
    assert (store._path.read_bytes() if store._path.exists() else None) == before


def test_a_change_in_place_is_logged_as_done_though_its_sync_failed(
    store, audit, monkeypatch, action
):
    act, changes = action
    before = store._path.read_bytes() if store._path.exists() else None
    monkeypatch.setattr(la, "fsync_dir", Mock(side_effect=OSError("no sync")))
    with pytest.raises(OSError, match="no sync"):
        act()
    assert _rows(audit) == _requested(changes) + changes
    assert store._path.read_bytes() != before


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["written", "not written"])
@pytest.mark.parametrize("cancels", [0, 1, 2])
async def test_a_cancel_during_the_write_changes_neither_the_record_nor_its_rows(
    store, audit, monkeypatch, action, cancels, fails
):
    """Each route makes its change in a thread. Its request can be cancelled meanwhile."""
    act, changes = action
    before = store._path.read_bytes() if store._path.exists() else None
    loop = asyncio.get_running_loop()
    unhandled: list[str] = []
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context["message"]))
    writing: asyncio.Future[None] = loop.create_future()
    ended: asyncio.Future[None] = loop.create_future()
    go_on = threading.Event()
    write = la.atomic_write

    def held(*args: Any, **kwargs: Any) -> None:
        loop.call_soon_threadsafe(writing.set_result, None)
        assert go_on.wait(default_timeout())
        if fails:
            raise OSError("the disk is full")
        write(*args, **kwargs)

    def change() -> None:
        try:
            act()
        finally:
            loop.call_soon_threadsafe(ended.set_result, None)

    monkeypatch.setattr(la, "atomic_write", held)

    async def asked() -> str:
        route = asyncio.create_task(asyncio.to_thread(change))
        try:
            await asyncio.wait_for(writing, timeout=default_timeout())
            for _ in range(cancels):
                route.cancel()
                await asyncio.sleep(0)
        finally:
            go_on.set()
        await asyncio.wait({route}, timeout=default_timeout())
        await asyncio.wait_for(ended, timeout=default_timeout())
        return "cancelled" if route.cancelled() else type(route.exception()).__name__

    answer = await asked()
    gc.collect()  # asyncio reports an exception nobody read when its task is freed
    assert answer == ("cancelled" if cancels else "OSError" if fails else "NoneType")
    assert unhandled == []
    assert _rows(audit) == _requested(changes) + ([] if fails else changes)
    after = store._path.read_bytes() if store._path.exists() else None
    assert (after == before) is fails


def test_a_change_that_is_done_is_answered_so_though_its_last_row_is_lost(
    store, audit, monkeypatch, caplog, action
):
    act, _changes = action

    def _log(*, outcome, **_row):
        if outcome != "requested":
            raise OSError("the log is full")

    before = store._path.read_bytes() if store._path.exists() else None
    monkeypatch.setattr(audit.log_api_access, "side_effect", _log)
    act()
    assert store._path.read_bytes() != before
    assert "its audit row was not written" in caplog.text


def test_a_revoke_whose_last_row_is_lost_still_ends_the_grant(store, clock, audit, monkeypatch):
    tokens = _tokens(store, clock)
    monkeypatch.setattr(audit.log_api_access, "side_effect", [None, OSError("the log is full")])
    assert store.revoke_grant(tokens["grant_id"], caller=SUBJECT) is True
    assert store.verify(tokens["access_token"]) is None
    assert store.stopped_in_memory(tokens["grant_id"]) is True


@pytest.mark.parametrize("synced", ["written, not synced", "not written"])
@pytest.mark.parametrize("change", ["pause", "narrow", "revoke"])
def test_an_apps_change_is_logged_as_failed_only_when_the_record_lacks_it(
    store, audit, monkeypatch, change, synced
):
    _app(store)
    audit.reset_mock()
    monkeypatch.setattr(installed, "sel", lambda: audit)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)
    monkeypatch.setattr(crew_api_grant, "_approved_now", lambda _name: (["responses:write"], ""))
    step = "fsync_dir" if synced == "written, not synced" else "atomic_write"
    monkeypatch.setattr(la, step, Mock(side_effect=OSError("no disk")))
    if change == "revoke":
        crew_api_grant.after_uninstall("notes")
    else:
        crew_api_grant.after_record_write("notes", enabled=change == "narrow")
    outcomes = [call.kwargs["outcome"] for call in audit.log_api_access.call_args_list]
    done = "revoked" if change == "revoke" else "updated"
    assert outcomes == ["requested", done if step == "fsync_dir" else "failed"]
