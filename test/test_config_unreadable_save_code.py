"""A save refused because config.json does not parse names that reason by code.

``load()`` answers defaults for such a file and every writer fails closed, so the
dashboard's toggles and the first-run profile both refuse. The page can only say
why, and point at the bell note that names the line, when the answer carries
``config_unreadable``: the code the theme PUT already answers. These are the
other savers a person reaches first: the dashboard toggles, the first-run profile
and the Subagent settings card.

The refusal's notice links the bell note that names the line, so a refused save
also rings that note again when the bell holds none (dismissed or pruned), and
leaves a stored note alone.

The conftest pins ``KIROCREW_HOME`` per test, so ``config_dir()`` is a fresh temp dir.
"""

from __future__ import annotations

import asyncio
import errno
import functools
import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.config.paths import config_dir
from kiro_crew.notifications import config_syntax_note
from kiro_crew.notifications.bus import NotificationBus

#: One trailing comma: the shape a hand edit leaves most often.
BROKEN = b'{"dashboard": {"session_grid": true, "onboarded": true,}}\n'


@pytest.fixture(autouse=True)
def _fresh_watcher() -> Iterator[None]:
    """Each test starts with no process watcher, so no reporter is wired."""
    live.reset_for_tests()
    yield
    live.reset_for_tests()


@pytest.fixture
def broken_config() -> bytes:
    path = config_dir() / "config.json"
    path.write_bytes(BROKEN)
    _invalidate_config_cache()
    return BROKEN


class _State:
    """The dashboard state the handlers and the note publisher read."""

    def __init__(self) -> None:
        self.owner_id = ""
        self.push_refresh = MagicMock()
        self.subagents = MagicMock()
        self._notification_log: list[dict] = []
        self.notification_bus = NotificationBus(sink=self._deliver)
        self.last_notification_persist: asyncio.Future[bool] | None = None
        self.pushed = 0

    def _deliver(self, note: dict) -> None:
        self.pushed += 1
        self._notification_log[:] = [
            n
            for n in self._notification_log
            if not (n.get("source") == note.get("source") and n.get("key") == note.get("key"))
        ]
        self._notification_log.append(note)
        done: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        done.set_result(True)
        self.last_notification_persist = done

    async def dismiss_notification(self, *, source: str, key: str) -> tuple[bool, bool]:
        held = [
            n for n in self._notification_log if (n.get("source"), n.get("key")) == (source, key)
        ]
        self._notification_log[:] = [n for n in self._notification_log if n not in held]
        return bool(held), True

    def notes(self) -> list[dict]:
        return [n for n in self._notification_log if n.get("key") == config_syntax_note.KEY]


def _client(state: _State | None = None) -> TestClient:
    from kiro_crew.dashboard.handlers import api_kirocrew_config, api_kirocrew_config_patch
    from kiro_crew.dashboard.handlers.files import api_dashboard_config

    app = web.Application()
    app["state"] = state or _State()
    app.router.add_put("/api/dashboard/config", api_dashboard_config)
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    app.router.add_put("/api/config/kirocrew", api_kirocrew_config)
    return TestClient(TestServer(as_owner(app)))


#: The Subagent settings card's Save: the agent-settings PUT on the config route.
_SUBAGENT_SAVE = {"agent": {"subagent_max_turns": 50}}


@pytest.mark.asyncio
async def test_a_dashboard_toggle_on_an_unreadable_config_answers_config_unreadable(
    broken_config: bytes,
) -> None:
    async with _client() as client:
        resp = await client.put("/api/dashboard/config", json={"session_grid": True})
        answer = await resp.json()

    assert resp.status == 500, answer
    assert answer == {"error": "failed to read config file", "code": "config_unreadable"}
    assert (config_dir() / "config.json").read_bytes() == broken_config


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "body"),
    [("patch", {"path": "dashboard.user_role", "value": "developer"}), ("put", _SUBAGENT_SAVE)],
    ids=["first-run-profile", "subagent-settings"],
)
async def test_a_config_route_save_on_an_unreadable_config_answers_config_unreadable(
    broken_config: bytes, method: str, body: dict
) -> None:
    async with _client() as client:
        resp = await getattr(client, method)("/api/config/kirocrew", json=body)
        answer = await resp.json()

    try:
        json.loads(broken_config)
    except json.JSONDecodeError as err:
        parse = err
    assert resp.status == 500, answer
    # The screens drawn before the app save through this route and can't open the
    # bell note, so the refusal names the file and where it stops parsing.
    assert answer == {
        "error": "failed to read config file",
        "code": "config_unreadable",
        "path": str(config_dir() / "config.json"),
        "line": parse.lineno,
        "column": parse.colno,
        "reason": parse.msg,
    }
    assert (config_dir() / "config.json").read_bytes() == broken_config


@pytest.mark.asyncio
async def test_a_refused_patch_on_a_config_that_parses_but_is_no_object_names_only_the_path() -> (
    None
):
    path = config_dir() / "config.json"
    path.write_bytes(b"[]\n")
    _invalidate_config_cache()
    async with _client() as client:
        resp = await client.patch(
            "/api/config/kirocrew", json={"path": "dashboard.user_role", "value": "developer"}
        )
        answer = await resp.json()

    assert resp.status == 500, answer
    # No line or column to name: the file parses, it just isn't one settings object.
    assert answer == {
        "error": "failed to read config file",
        "code": "config_unreadable",
        "path": str(path),
        "line": None,
        "column": None,
        "reason": None,
    }
    assert path.read_bytes() == b"[]\n"


def _no_object(path: Path) -> None:
    path.write_bytes(b"[]\n")


def _not_utf8(path: Path) -> None:
    path.write_bytes(b'{"agent": {"model": "\xff"}}\n')


def _a_folder(path: Path) -> None:
    path.mkdir()


def _no_read_permission(path: Path) -> None:
    path.write_bytes(b'{"agent": {"subagent_max_turns": 9}}\n')
    path.chmod(0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "spoil",
    [
        _no_object,
        _not_utf8,
        _a_folder,
        pytest.param(
            _no_read_permission,
            marks=pytest.mark.skipif(
                os.name == "nt" or os.geteuid() == 0, reason="needs a non-root POSIX user"
            ),
        ),
    ],
    ids=["not-an-object", "not-utf-8", "a-folder", "no-read-permission"],
)
async def test_a_subagent_settings_save_on_a_config_it_cannot_read_names_only_the_path(
    spoil: Callable[[Path], None],
) -> None:
    """No position to name: the file is there, but cannot be read as one settings object."""
    path = config_dir() / "config.json"
    spoil(path)
    _invalidate_config_cache()
    before = path.stat()
    async with _client() as client:
        resp = await client.put("/api/config/kirocrew", json=_SUBAGENT_SAVE)
        answer = await resp.json()

    assert resp.status == 500, answer
    assert answer == {
        "error": "failed to read config file",
        "code": "config_unreadable",
        "path": str(path),
        "line": None,
        "column": None,
        "reason": None,
    }
    after = path.stat()
    assert (after.st_ino, after.st_mtime_ns, after.st_size) == (
        before.st_ino,
        before.st_mtime_ns,
        before.st_size,
    ), "nothing was written over it"


@pytest.mark.asyncio
async def test_a_subagent_settings_save_that_cannot_write_answers_config_write_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A full disk leaves a readable config as it was: a write failure, not a read one."""
    from kiro_crew.config import loader_document

    def _disk_full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    path = config_dir() / "config.json"
    path.write_bytes(b'{"agent": {"subagent_max_turns": 9}}\n')
    _invalidate_config_cache()
    monkeypatch.setattr(loader_document, "write_config_atomically", _disk_full)
    state = _State()
    async with _client(state) as client:
        resp = await client.put("/api/config/kirocrew", json=_SUBAGENT_SAVE)
        answer = await resp.json()

    assert resp.status == 500, answer
    assert answer == {"error": "failed to write config file", "code": "config_write_failed"}
    assert path.read_bytes() == b'{"agent": {"subagent_max_turns": 9}}\n'
    assert state.notes() == []


_SAVES = [
    ("put", "/api/dashboard/config", {"session_grid": True}),
    ("patch", "/api/config/kirocrew", {"path": "dashboard.user_role", "value": "developer"}),
    ("put", "/api/config/kirocrew", _SUBAGENT_SAVE),
]
_SAVE_IDS = ["dashboard-put", "config-patch", "config-put"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "route", "body"), _SAVES, ids=_SAVE_IDS)
async def test_a_refused_save_rings_the_note_the_notice_links_when_the_bell_lost_it(
    broken_config: bytes, method: str, route: str, body: dict
) -> None:
    """Dismissed (or pruned) since the start report: the refusal puts it back."""
    state = _State()
    assert state.notes() == []
    async with _client(state) as client:
        resp = await getattr(client, method)(route, json=body)
        assert resp.status == 500
    notes = state.notes()
    assert len(notes) == 1, notes
    assert notes[0]["source"] == config_syntax_note.SOURCE
    assert "config.json" in notes[0]["title"]
    assert "line 1" in notes[0]["body"].lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "route", "body"), _SAVES, ids=_SAVE_IDS)
async def test_a_refused_save_rings_the_note_after_the_config_lock_is_released(
    broken_config: bytes, method: str, route: str, body: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Storing the note must not hold other saves behind the config lock."""
    from kiro_crew.dashboard.handlers import files
    from kiro_crew.dashboard.handlers.agents import _get_config_lock

    held: list[bool] = []

    async def _ring(_state: object) -> bool:
        held.append(_get_config_lock().locked())
        return True

    monkeypatch.setattr(config_syntax_note, "ring_for_refused_save", _ring)
    monkeypatch.setattr(files, "ring_for_refused_save", _ring)
    async with _client() as client:
        resp = await getattr(client, method)(route, json=body)
        assert resp.status == 500
    assert held == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "route", "body"), _SAVES, ids=_SAVE_IDS)
async def test_a_refused_save_leaves_a_note_the_bell_still_holds_alone(
    broken_config: bytes, method: str, route: str, body: dict
) -> None:
    state = _State()
    assert await config_syntax_note.ring_for_refused_save(state) is True
    assert state.pushed == 1
    async with _client(state) as client:
        for _ in range(2):
            resp = await getattr(client, method)(route, json=body)
            assert resp.status == 500
    assert state.pushed == 1
    assert len(state.notes()) == 1


@pytest.mark.asyncio
async def test_a_note_that_cannot_be_stored_does_not_change_the_refusal(
    broken_config: bytes,
) -> None:
    state = _State()

    def _not_stored(note: dict) -> None:
        state._notification_log.append(note)
        done: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        done.set_result(False)
        state.last_notification_persist = done

    state.notification_bus = NotificationBus(sink=_not_stored)
    async with _client(state) as client:
        resp = await client.put("/api/dashboard/config", json={"session_grid": True})
        answer = await resp.json()
    assert resp.status == 500
    assert answer["code"] == "config_unreadable"


@pytest.mark.asyncio
async def test_a_refused_save_keeps_the_live_watchers_note(broken_config: bytes) -> None:
    """The watcher's note says the loaded settings still hold; it must not be replaced
    by the start report's "running on defaults" note."""
    state = _State()
    assert await config_syntax_note.publish_tear(state, ("config.json line 1 column 57",)) is True
    live = state.notes()[0]
    async with _client(state) as client:
        for method, route, body in _SAVES:
            resp = await getattr(client, method)(route, json=body)
            assert resp.status == 500
    assert state.notes() == [live]
    assert state.pushed == 1


def _break_after_boot() -> None:
    """Write the broken file with a later mtime, so the watcher sees a new save."""
    path = config_dir() / "config.json"
    path.write_bytes(BROKEN)
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    _invalidate_config_cache()


def _wire_watcher(state: _State) -> live.ConfigWatch:
    w = live.watch()
    w.prime(KiroCrewConfig.load())
    w.tear_reporter = functools.partial(config_syntax_note.publish_tear, state)
    return w


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "route", "body"), _SAVES, ids=_SAVE_IDS)
async def test_a_refused_save_after_a_live_tear_rings_the_watchers_note_again(
    method: str, route: str, body: dict
) -> None:
    """Booted on a good file, torn by a hand edit, note dismissed: the loaded settings
    still hold, so the note put back says so, not that defaults run."""
    (config_dir() / "config.json").write_text('{"dashboard": {"onboarded": true}}\n')
    _invalidate_config_cache()
    state = _State()
    w = _wire_watcher(state)
    _break_after_boot()
    assert await w.refresh_now() is None
    assert "settings it has loaded" in state.notes()[0]["body"]
    await state.dismiss_notification(source=config_syntax_note.SOURCE, key=config_syntax_note.KEY)
    assert state.notes() == []

    async with _client(state) as client:
        resp = await getattr(client, method)(route, json=body)
        assert resp.status == 500
    notes = state.notes()
    assert len(notes) == 1, notes
    assert "settings it has loaded" in notes[0]["body"]
    assert "default settings" not in notes[0]["body"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "route", "body"), _SAVES, ids=_SAVE_IDS)
async def test_a_refused_save_on_a_gateway_booted_torn_rings_the_start_note(
    broken_config: bytes, method: str, route: str, body: dict
) -> None:
    state = _State()
    _wire_watcher(state)
    async with _client(state) as client:
        resp = await getattr(client, method)(route, json=body)
        assert resp.status == 500
    notes = state.notes()
    assert len(notes) == 1, notes
    assert "default settings" in notes[0]["body"]
    assert "settings it has loaded" not in notes[0]["body"]
