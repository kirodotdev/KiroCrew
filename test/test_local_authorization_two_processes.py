"""The grant record is changed by two processes: the gateway, and ``kirocrew app`` when it
reaches no gateway. Here the second one is a real process."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from app_manager_helpers import _make_app_source, app_home_fixture  # noqa: F401 - fixture
from chat_test_helpers import _make_state

import kiro_crew
from kiro_crew import member_records, platform_compat
from kiro_crew.apps import crew_api_grant, manager
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

#: One worker, so the processes these tests start do not all start at once.
pytestmark = pytest.mark.xdist_group("local_authorization_two_processes")

KEY = b"k" * 32
#: Turns app "b" off as the CLI does. With "hold" it stops between reading the record and
#: writing it, says so, and goes on when told to.
OTHER = """
import sys
from pathlib import Path
from unittest.mock import Mock
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed

installed.sel = lambda: Mock()
encode = la.LocalAuthorization._encode

def held(self, state, now):
    print("read", flush=True)
    sys.stdin.readline()
    return encode(self, state, now)

if sys.argv[2] == "hold":
    la.LocalAuthorization._encode = held
installed.turn_off(la.LocalAuthorization(Path(sys.argv[1]), b"k" * 32), "b", caller="cli")
"""


#: Approves one more scope of the App as the owner's page does. It says when it has to wait
#: for the App's lock.
APPROVES = """
import sys
from kiro_crew import platform_compat
from kiro_crew.apps import manager

manager.list_apps()
real = platform_compat.file_lock

def file_lock(fd, **kwargs):
    try:
        with real(fd, wait=False):
            pass
    except OSError:
        print("waits", flush=True)
    return real(fd, **kwargs)

print("ready", flush=True)
sys.stdin.readline()
platform_compat.file_lock = file_lock
done = manager.enable_app("crew-app", grants_consent={"crewApi": [sys.argv[1]]})
print("approved" if done.ok else done.error, flush=True)
"""

#: Updates the App from the folder it is given. It stops while the App's old files are moved
#: aside, says so, and goes on when told to.
UPDATES = """
import sys
from pathlib import Path
from kiro_crew.apps import manager, manager_install

real = manager_install._move_in_new_entries

def move_in(*args, **kwargs):
    print("moved out", flush=True)
    sys.stdin.readline()
    return real(*args, **kwargs)

manager_install._move_in_new_entries = move_in
done = manager.update_app(Path(sys.argv[1]))
print("updated" if done.ok else done.error, flush=True)
"""


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> la.LocalAuthorization:
    monkeypatch.setattr(la, "sel", lambda: Mock())
    monkeypatch.setattr(installed, "sel", lambda: Mock())
    return la.LocalAuthorization(tmp_path / "local-grants" / "state.json", KEY)


@pytest.fixture
def grants(store: la.LocalAuthorization) -> dict[str, str]:
    """The working grant of app "a" and of app "b"."""
    terms = installed.InstalledTerms("Notes", ["responses:write"], "digest")
    made = {app: installed.turn_on(store, app, terms, caller="app_enable") for app in ("a", "b")}
    return {app: str(grant_id) for app, grant_id in made.items()}


def _other(store: la.LocalAuthorization, how: str):
    return _process(store._path.parents[1], OTHER, str(store._path), how)


@contextmanager
def _process(cwd: Path, script: str, *args: str) -> Iterator[subprocess.Popen[str]]:
    source = str(Path(kiro_crew.__file__).parents[1])
    path = os.pathsep.join(filter(None, [source, os.environ.get("PYTHONPATH")]))
    with subprocess.Popen(
        [sys.executable, "-c", script, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        encoding="utf-8",
        cwd=cwd,
        env={**os.environ, "PYTHONPATH": path},
    ) as process:
        # A process that hangs is ended, so a read of its output ends too.
        limit = threading.Timer(FALLBACK_TIMEOUT_SECS, process.kill)
        limit.start()
        try:
            yield process
        finally:
            limit.cancel()
            process.kill()


def _status(store: la.LocalAuthorization, grant_id: str) -> str:
    with la._LOCK:
        return str(store._load()["grants"][grant_id]["status"])


def test_a_revoke_made_while_another_process_changes_the_record_is_kept(store, grants, monkeypatch):
    moved_on = threading.Event()  # the revoke waits for its turn, or is done
    open_lock_file = platform_compat.open_lock_file

    def waits(*args, **kwargs):
        moved_on.set()
        return open_lock_file(*args, **kwargs)

    def revoke() -> None:
        store.revoke_grant(grants["a"], caller="owner")
        moved_on.set()

    with _other(store, "hold") as other:
        assert other.stdout.readline() == "read\n"
        monkeypatch.setattr(platform_compat, "open_lock_file", waits)
        thread = threading.Thread(target=revoke)
        thread.start()
        assert moved_on.wait(FALLBACK_TIMEOUT_SECS)
        other.communicate("go\n", timeout=FALLBACK_TIMEOUT_SECS)
        thread.join(FALLBACK_TIMEOUT_SECS)
        assert other.returncode == 0 and not thread.is_alive()
    assert _status(store, grants["a"]) == "revoked"
    assert _status(store, grants["b"]) == la.PAUSED


def test_a_revoke_that_does_not_get_its_turn_fails_and_stores_nothing(store, grants, monkeypatch):
    with _other(store, "hold") as other, monkeypatch.context() as at_once:
        at_once.setattr(la, "RECORD_LOCK_SECS", 0, raising=False)
        assert other.stdout.readline() == "read\n"
        with pytest.raises(ValueError, match="lock could not be taken"):
            store.revoke_grant(grants["a"], caller="owner")
        assert _status(store, grants["a"]) == la.ACTIVE
        # The owner asked, so the grant is refused though the record does not say so yet.
        assert store.stopped_in_memory(grants["a"]) is True
        assert store.works_now(grants["a"]) is False
    # The holder was killed: its lock went with it.
    assert store.revoke_grant(grants["a"], caller="owner") is True


@pytest.mark.asyncio
async def test_a_change_on_the_event_loop_never_waits_for_another_thread(store, grants):
    with la._WRITER:  # as a thread that waits for another process holds it
        with pytest.raises(la.RecordBusy, match="being changed"):
            store.revoke_grant(grants["a"], caller="owner")
    assert _status(store, grants["a"]) == la.ACTIVE


@pytest.mark.asyncio
async def test_the_gateway_answers_while_a_change_waits_for_another_process(
    store, grants, monkeypatch, tmp_path
):
    """The owner's revoke waits in a worker, so other requests are answered meanwhile."""
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    waiting = threading.Event()
    take = platform_compat.open_lock_file

    def open_lock_file(path):
        waiting.set()
        return take(path)

    @web.middleware
    async def as_owner(request, handler):
        request["user"], request["app"] = "U_OWNER", ""
        return await handler(request)

    app = web.Application(middlewares=[as_owner])
    app["state"] = _make_state(tmp_path)
    app["state"].owner_id = "U_OWNER"
    crew_api.register(app)
    async with TestClient(TestServer(app)) as client:
        with _other(store, "hold") as other:
            assert await asyncio.to_thread(other.stdout.readline) == "read\n"
            monkeypatch.setattr(platform_compat, "open_lock_file", open_lock_file)
            url = "/v1/crew/owner/grants"
            revoke = asyncio.ensure_future(client.delete(f"{url}/{grants['a']}"))
            await async_wait_until(waiting.is_set)
            listed = await client.get(url)
            assert listed.status == 200 and not revoke.done()
            assert grants["a"] in await listed.text()
            await asyncio.to_thread(other.communicate, "go\n", FALLBACK_TIMEOUT_SECS)
            assert (await revoke).status == 200
    assert _status(store, grants["a"]) == "revoked"
    assert _status(store, grants["b"]) == la.PAUSED


def test_a_stop_another_process_wrote_is_in_memory_from_the_next_read(store, grants):
    with _other(store, "at once") as other:
        other.communicate(timeout=FALLBACK_TIMEOUT_SECS)
        assert other.returncode == 0
    assert store.works_now(grants["a"]) is True  # any read of the record
    assert store.stopped_in_memory(grants["b"]) is True
    assert store.stopped_in_memory(grants["a"]) is False


def test_a_grant_a_write_dropped_stays_stopped_in_memory_after_a_read(store, grants):
    later = la.LocalAuthorization(store._path, KEY, clock=lambda: 9e9)
    later.authorize(
        {
            "response_type": "code",
            "client_id": "notely",
            "redirect_uri": "http://127.0.0.1:53124/callback",
            "scope": "responses:write",
            "state": "s",
            "code_challenge": "c" * 43,
            "code_challenge_method": "S256",
        }
    )
    assert store.stopped_in_memory(grants["a"]) is True
    assert store.works_now(grants["a"]) is False
    assert store.stopped_in_memory(grants["a"]) is True


@pytest.fixture
def source(tmp_path, app_home, _floor_monkeypatch):
    """Makes the folder of a version of the App that asks for these scopes."""
    _floor_monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)
    _floor_monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: app_home)

    def make(version: str, *scopes: str) -> Path:
        permissions = {"crewApi": list(scopes)}
        return _make_app_source(
            tmp_path / version, name="crew-app", version=version, permissions=permissions
        )

    return make


def test_an_update_another_process_finishes_while_a_start_judges_the_app_keeps_its_grant(
    tmp_path, source, monkeypatch
):
    """The start begins while the App's files are moved aside, so the App is not listed. The
    update ends while the start waits for the App's record lock, and the start then judges
    the App as the update left it."""
    assert manager.install_app(source("1.0.0", "responses:write")).ok
    assert manager.enable_app("crew-app").ok
    store = la.gateway_local_authorization()
    token = installed.access_token(store, "crew-app", "http://127.0.0.1")["access_token"]
    with_grant, judge = installed.apps_with_grant, crew_api_grant._reconcile_app
    file_lock, listed, judged = platform_compat.file_lock, [], []
    with _process(tmp_path, UPDATES, str(source("1.1.0", "responses:write"))) as other:
        assert other.stdout.readline() == "moved out\n"

        def names(store):
            listed.append((manager.list_apps(), with_grant(store)))
            start.setattr(platform_compat, "file_lock", lets_the_update_end)
            return listed[0][1]

        def lets_the_update_end(*args, **kwargs):
            start.setattr(platform_compat, "file_lock", file_lock)
            other.stdin.write("go\n")
            other.stdin.flush()
            return file_lock(*args, **kwargs)

        def judges(name: str) -> None:
            judged.append((name, manager._update_in_progress(name)))
            judge(name)

        with monkeypatch.context() as start:
            start.setattr(installed, "apps_with_grant", names)
            start.setattr(crew_api_grant, "_reconcile_app", judges)
            # The update ends in its own time, also on a slow machine.
            start.setattr(la, "RECORD_LOCK_SECS", FALLBACK_TIMEOUT_SECS)
            asyncio.run(crew_api_grant.reconcile_after_listen())
        said, _ = other.communicate(timeout=FALLBACK_TIMEOUT_SECS)
    assert (listed, said, other.returncode) == ([([], ["crew-app"])], "updated\n", 0)
    assert judged == [("crew-app", False)]
    (grant,) = store.grants()
    assert (grant["status"], grant["scopes"]) == (la.ACTIVE, ["responses:write"])
    assert store.verify(token).paused is False
    # An App that is gone still loses its grant.
    with monkeypatch.context() as unwritten:
        unwritten.setattr(installed, "remove", Mock())
        assert manager.uninstall_app("crew-app").ok
    assert store.verify(token).paused is True
    asyncio.run(crew_api_grant.reconcile_after_listen())
    assert store.verify(token) is None


def test_an_app_another_process_turns_on_while_a_start_judges_it_keeps_its_grant(
    tmp_path, source, monkeypatch
):
    """The other process turns the App on once the start has read that it is off."""
    assert manager.install_app(source("1.0.0", "responses:write")).ok
    assert manager.enable_app("crew-app").ok
    with monkeypatch.context() as unwritten:  # the pause of the disable did not land
        unwritten.setattr(installed, "turn_off", Mock())
        assert manager.disable_app("crew-app").ok
    store = la.gateway_local_authorization()
    load, said = la.LocalAuthorization._load, []
    with _process(tmp_path, APPROVES, "responses:write") as other:
        assert other.stdout.readline() == "ready\n"

        def first_load(self):
            if not said:  # the start decided, and has not written
                other.stdin.write("go\n")
                other.stdin.flush()
                said.append(other.stdout.readline())  # it waits for the start, or is done
            return load(self)

        with monkeypatch.context() as start:
            start.setattr(la.LocalAuthorization, "_load", first_load)
            asyncio.run(crew_api_grant.reconcile_after_listen())
        rest, _ = other.communicate(timeout=FALLBACK_TIMEOUT_SECS)
    assert other.returncode == 0 and "approved\n" in said + [rest]
    assert [g["status"] for g in store.grants()] == [la.ACTIVE]


def test_what_another_gateway_approves_while_a_start_narrows_is_kept(tmp_path, source, monkeypatch):
    """The other gateway approves a scope once the start has read the approval and before
    the start writes the grant."""
    both = ["responses:write", "conversations:read"]
    assert manager.install_app(source("1.0.0", both[0])).ok
    assert manager.enable_app("crew-app").ok
    assert manager.update_app(source("1.1.0", *both)).ok
    store = la.gateway_local_authorization()
    assert [g["scopes"] for g in store.grants()] == [both[:1]]
    with _process(tmp_path, APPROVES, both[1]) as other:
        assert other.stdout.readline() == "ready\n"
        real_narrow, said = installed.narrow, []

        def narrow(*args, **kwargs):
            other.stdin.write("go\n")
            other.stdin.flush()
            said.append(other.stdout.readline())  # it waits for the start, or is done
            return real_narrow(*args, **kwargs)

        with monkeypatch.context() as watched:
            watched.setattr(installed, "narrow", narrow)
            la._WORKING.clear()
            asyncio.run(crew_api_grant.reconcile_after_listen())
        rest, _ = other.communicate(timeout=FALLBACK_TIMEOUT_SECS)
    assert other.returncode == 0 and "approved\n" in said + [rest]
    (grant,) = store.grants()
    assert grant["scopes"] == both
    with la._LOCK:
        assert store._load()["grants"][grant["grant_id"]]["scopes"] == both
