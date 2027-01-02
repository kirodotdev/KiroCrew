"""What a gateway start does to the installed Apps' Crew API grants, and what a change of the
grant record answers, while another writer holds one of their locks.

The start judges one App at a time (``crew_api_grant.reconcile_after_listen``)."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
from app_manager_helpers import _make_app_source, app_home_fixture  # noqa: F401 - fixture

from kiro_crew import member_records, platform_compat
from kiro_crew.apps import crew_api_grant, manager, manager_records
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

BOTH = ["responses:write", "conversations:read"]
LEFT = ["responses:write"]


@pytest.fixture
def turned_on(tmp_path, app_home, _floor_monkeypatch):
    """Installs an App of this name that asks for :data:`BOTH`, and turns it on."""
    _floor_monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)
    _floor_monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: app_home)

    def make(name: str) -> str:
        source = _make_app_source(tmp_path / name, name=name, permissions={"crewApi": BOTH})
        assert manager.install_app(source).ok
        assert manager.enable_app(name).ok
        grant_id = crew_api_grant.installed_grant_id(name)
        assert grant_id is not None
        return grant_id

    return make


def _take_back(monkeypatch, *names: str) -> None:
    """The owner's approval of each App drops to :data:`LEFT`, and its grant is not narrowed."""
    with monkeypatch.context() as unwritten:
        unwritten.setattr(installed, "narrow", Mock())
        for name in names:
            manager._write_approved_grants(name, {"crewApi": LEFT})


def _start() -> None:
    """A gateway start: nothing in memory, then its reconcile."""
    la._WORKING.clear()
    asyncio.run(crew_api_grant.reconcile_after_listen())


def _grants() -> dict:
    path = la.gateway_local_authorization()._path
    return json.loads(path.read_text(encoding="utf-8"))["grants"]


class _Watched:
    """*lock*, telling in *moved_on* when somebody has to wait for it."""

    def __init__(self, lock, moved_on: threading.Event) -> None:
        self._lock, self._moved_on, self.waits = lock, moved_on, 0

    def __enter__(self) -> None:
        if not self._lock.acquire(blocking=False):
            self.waits += 1
            self._moved_on.set()
            self._lock.acquire()

    def __exit__(self, *_exc) -> None:
        self._lock.release()


@pytest.mark.parametrize("change", ["revoke", "pause"])
def test_an_owners_change_refused_as_busy_answers_before_the_writer_is_done(
    turned_on, monkeypatch, change
):
    """The writer holds the writer's lock and the record's inner one."""
    grant_id = turned_on("crew-app")
    store = la.gateway_local_authorization()
    before = _grants()
    moved_on = threading.Event()  # the change answered, or waits for the inner lock
    inner = _Watched(la._LOCK, moved_on)
    monkeypatch.setattr(la, "RECORD_LOCK_SECS", 0)
    monkeypatch.setattr(la, "_LOCK", inner)

    def make() -> None:
        if change == "revoke":
            store.revoke_grant(grant_id, caller="owner")
        else:
            store.update(grant_id, pause=True, bots=None, caller="owner")

    answers: list[str] = []

    def ask() -> None:
        try:
            make()
            answers.append("done")
        except la.RecordBusy:
            answers.append("busy")
        moved_on.set()

    thread = threading.Thread(target=ask)
    with la._WRITER, inner:
        thread.start()
        assert moved_on.wait(FALLBACK_TIMEOUT_SECS)
        answered = list(answers)
    thread.join(FALLBACK_TIMEOUT_SECS)
    assert not thread.is_alive()
    assert (answered, inner.waits) == (["busy"], 0)
    # It said so because nothing was changed; asked again, it is made.
    assert _grants() == before
    make()
    assert _grants()[grant_id]["status"] == ("revoked" if change == "revoke" else la.PAUSED)


def test_a_start_waits_for_a_short_holder_of_the_apps_record_lock(turned_on, monkeypatch):
    """The holder changes no grant, so nobody else would write what the start has to."""
    grant_id = turned_on("crew-app")
    _take_back(monkeypatch, "crew-app")
    holding, leave = threading.Event(), threading.Event()

    def hold() -> None:
        with manager.app_record_lock("crew-app"):
            holding.set()
            leave.wait(FALLBACK_TIMEOUT_SECS)

    real, waited = platform_compat.file_lock, []

    def file_lock(fd, **kwargs):
        if threading.current_thread() is not holder and not leave.is_set():
            waited.append(kwargs["timeout"])
            if kwargs["timeout"]:
                leave.set()  # the start waits: the holder lets go
        return real(fd, **kwargs)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert holding.wait(FALLBACK_TIMEOUT_SECS)
        monkeypatch.setattr(platform_compat, "file_lock", file_lock)
        _start()
    finally:
        leave.set()
        holder.join(FALLBACK_TIMEOUT_SECS)
    assert not holder.is_alive()
    assert _grants()[grant_id]["scopes"] == LEFT
    assert waited == [la.RECORD_LOCK_SECS]  # at most what any change waits


def test_a_start_holds_only_the_lifecycle_lock_of_the_app_it_judges(turned_on, monkeypatch):
    """So an owner's disable of another App does not wait for this one's locks."""
    names = ["app-a", "app-b"]
    ids = [turned_on(name) for name in names]
    _take_back(monkeypatch, *names)
    judge, held = crew_api_grant._reconcile_app, {}

    def judged(name: str) -> None:
        held[name] = [other for other in names if manager.app_lifecycle_lock(other).locked()]
        judge(name)

    monkeypatch.setattr(crew_api_grant, "_reconcile_app", judged)
    _start()
    assert held == {"app-a": ["app-a"], "app-b": ["app-b"]}
    assert not any(manager.app_lifecycle_lock(name).locked() for name in names)
    assert [_grants()[grant_id]["scopes"] for grant_id in ids] == [LEFT, LEFT]


def test_a_narrowing_that_fails_for_one_app_is_still_made_for_the_next(turned_on, monkeypatch):
    first, second = turned_on("app-a"), turned_on("app-b")
    _take_back(monkeypatch, "app-a", "app-b")
    narrow, asked = installed.narrow, []

    def fails_once(store, app, scopes, **kwargs):
        asked.append(app)
        if app == "app-a":
            raise OSError("disk full")
        return narrow(store, app, scopes, **kwargs)

    sent = Mock(spec=["log_api_access"])
    with monkeypatch.context() as failing:
        failing.setattr(installed, "narrow", fails_once)
        failing.setattr("kiro_crew.sel.sel", lambda: sent)
        _start()
    assert asked == ["app-a", "app-b"]
    assert (_grants()[first]["scopes"], _grants()[second]["scopes"]) == (BOTH, LEFT)
    row = sent.log_api_access.call_args.kwargs
    assert (row["operation"], row["outcome"], row["error"], row["resources"]) == (
        "local_auth.installed.narrow",
        "failed",
        "OSError",
        f"grant={first} app=app-a",
    )


def test_a_start_keeps_the_grant_of_an_app_a_killed_update_left_marked(turned_on, monkeypatch):
    grant_id = turned_on("crew-app")
    _take_back(monkeypatch, "crew-app")
    before = _grants()
    marker = Path(manager_records._update_marker_dir("crew-app"))
    marker.mkdir(parents=True)
    assert manager._read_installed("crew-app") is not None  # the record still reads
    _start()
    assert _grants() == before
    marker.rmdir()
    _start()
    assert _grants()[grant_id]["scopes"] == LEFT


@pytest.mark.parametrize("app_is", ["on", "off"])
def test_a_start_keeps_an_owners_pause_and_its_time(turned_on, app_is):
    grant_id = turned_on("crew-app")
    store = la.gateway_local_authorization()
    store.update(grant_id, pause=True, bots=None, caller="owner")
    if app_is == "off":
        assert manager.disable_app("crew-app").ok
    state = json.loads(store._path.read_text(encoding="utf-8"))
    pause = state["grants"][grant_id]["pause"]
    assert pause["by"] != la.PAUSED_BY_APP_OFF
    pause["at"] = 1  # long ago, so a pause made again would show
    store._path.write_text(json.dumps(state), encoding="utf-8")
    _start()
    assert (_grants()[grant_id]["status"], _grants()[grant_id]["pause"]) == (la.PAUSED, pause)


def test_a_read_in_another_thread_clears_no_stop_that_is_being_written(turned_on, monkeypatch):
    grant_id = turned_on("crew-app")
    store = la.gateway_local_authorization()
    write, seen = la.atomic_write, []

    def read() -> None:
        # The first look of a change, and the start's own: neither takes the record's lock.
        seen.append(installed.grant_id_of(store, "crew-app"))
        seen.append(installed.apps_with_grant(store))

    def slow_write(path, *args, **kwargs):
        thread = threading.Thread(target=read)
        thread.start()
        thread.join(FALLBACK_TIMEOUT_SECS)
        seen.append(store.stopped_in_memory(grant_id))
        return write(path, *args, **kwargs)

    monkeypatch.setattr(la, "atomic_write", slow_write)
    store.update(grant_id, pause=True, bots=None, caller="owner")
    assert seen == [grant_id, ["crew-app"], True]
    assert store.stopped_in_memory(grant_id) is True
