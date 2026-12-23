"""Starting a chat in a shared folder when its server, runner or transcript is missing.

``test_kirocrew_server_folders`` covers the server's side of a shared folder. Here is the
computer that opens one: what it tells the person when it cannot, and what a chat keeps
of a start that failed half way.
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

import pytest

from kiro_crew.connected_servers import (
    folder_choices,
    folder_client,
    mirror,
    pool_client,
    store,
)
from kiro_crew.connected_servers.client import ServerRefused
from kiro_crew.session_environment import SessionEnvironmentUnavailable

SID = "ps-0123456789ab"
FID = "f-" + "a" * 16
LEASE = "l-" + "b" * 16
FIRST, SECOND = "fs-" + "c" * 16, "fs-" + "d" * 16
CHOICE = folder_choices.choice_id(SID, FID)
CHAT = "dashboard:chat"


class _Choices:
    """The computer's record of where each chat runs."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, str]] = {}

    def placement(self, key: str) -> dict[str, str]:
        return dict(self.rows.get(key, {}))

    def set(self, key: str, _choice: str, _provider: str, *, placement: dict[str, str]) -> None:
        self.rows[key] = placement


class _Server:
    """A connected server with one shared folder; each call may be told to fail."""

    def __init__(self) -> None:
        self.fail: dict[str, Exception] = {}
        self.folder: dict[str, Any] = {"id": FID, "name": "Launch", "lease_id": LEASE}
        self.lease: dict[str, Any] = {"state": "active", "pool_name": "Linux", "runner_name": "r1"}
        self.entries: list[dict[str, Any]] = []
        self.made: list[str] = []

    def _maybe(self, call: str) -> None:
        if call in self.fail:
            raise self.fail[call]

    async def open_folder(self, _url: str, _token: str, _fid: str) -> dict[str, Any]:
        self._maybe("open")
        return self.folder

    async def create_session(self, _url: str, _token: str, _fid: str) -> dict[str, Any]:
        self._maybe("create")
        self.made.append((FIRST, SECOND)[len(self.made)])
        return {"id": self.made[-1]}

    async def get_lease(self, _url: str, _token: str, _lid: str) -> dict[str, Any]:
        self._maybe("lease")
        return self.lease

    async def list_all_entries(self, *_args: str) -> list[dict[str, Any]]:
        self._maybe("entries")
        return self.entries

    async def list_folders(self, _url: str, _token: str) -> list[dict[str, Any]]:
        self._maybe("list")
        return [self.folder, {"name": "no id"}, {"id": "../x"}, {"id": FID, "can_open": False}]


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _Server:
    made = _Server()
    row = {"id": SID, "url": "https://crews.example", "name": "Corp"}
    for name in ("open_folder", "create_session", "list_all_entries", "list_folders"):
        monkeypatch.setattr(folder_client, name, getattr(made, name))
    monkeypatch.setattr(pool_client, "get_lease", made.get_lease)
    monkeypatch.setattr(store, "server", lambda sid: row if sid == SID else None)
    monkeypatch.setattr(store, "servers", lambda: [row])
    monkeypatch.setattr(
        store, "connection", lambda _sid: store.Connection("t", "id", "Ada", "ada@corp.example")
    )
    monkeypatch.setattr("kiro_crew.connected_servers.flag.runner_pools_enabled", lambda: True)
    monkeypatch.setattr("kiro_crew.edition_locks.local_enable_locked", lambda _name: False)
    return made


def _start(choices: _Choices, key: str = CHAT, owner: str = CHAT, choice: str = CHOICE) -> Any:
    return folder_choices.prepare_folder_session(choices, key, owner, choice)


@pytest.mark.asyncio
async def test_a_chat_starts_in_the_folders_lease_and_keeps_its_session(server: _Server) -> None:
    choices = _Choices()
    first = await _start(choices)
    assert (first.lease_id, first.wire_key, first.created) == (LEASE, FIRST, True)
    assert first.runner_name == "r1" and first.profile_name == "Launch on Corp"
    again = await _start(choices)
    assert (again.wire_key, again.created, server.made) == (FIRST, False, [FIRST])


@pytest.mark.asyncio
async def test_a_start_that_failed_on_the_runner_uses_the_same_session_next_time(
    server: _Server,
) -> None:
    choices = _Choices()
    server.fail["lease"] = ServerRefused("POOL_FULL", "every runner is busy")
    with pytest.raises(SessionEnvironmentUnavailable, match="Corp would not open.*busy"):
        await _start(choices)
    server.fail.clear()
    # The folder's list would otherwise gain an empty session for each try.
    assert (await _start(choices)).wire_key == FIRST and server.made == [FIRST]


@pytest.mark.asyncio
async def test_a_folder_moved_to_another_runner_is_followed(server: _Server) -> None:
    choices = _Choices()
    await _start(choices)
    server.folder["lease_id"] = "l-" + "e" * 16
    moved = await _start(choices)
    assert moved.lease_id == choices.rows[CHAT]["lease"] == "l-" + "e" * 16
    assert moved.wire_key == FIRST


@pytest.mark.asyncio
async def test_a_shared_session_is_the_one_everyone_talks_in(server: _Server) -> None:
    choices = _Choices()
    server.folder["session"] = {"id": SECOND}
    prepared = await _start(choices)
    assert (prepared.wire_key, prepared.join, server.made) == (SECOND, True, [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lease_id", "refused", "said"),
    [
        ("", None, "Corp has no runner for this folder"),
        (LEASE, ServerRefused("NOT_FOUND", "this folder is not shared with you"), "not shared"),
    ],
)
async def test_a_folder_that_will_not_open_says_why_and_makes_nothing(
    server: _Server, lease_id: str, refused: Optional[Exception], said: str
) -> None:
    choices = _Choices()
    server.folder["lease_id"] = lease_id
    if refused is not None:
        server.fail["open"] = refused
    with pytest.raises(SessionEnvironmentUnavailable, match=said):
        await _start(choices)
    assert choices.rows == {} and server.made == []


@pytest.mark.asyncio
async def test_a_server_no_longer_connected_says_where_to_connect_it(server: _Server) -> None:
    gone = folder_choices.choice_id("ps-ba9876543210", FID)
    with pytest.raises(SessionEnvironmentUnavailable, match="Settings > Session Environments"):
        await _start(_Choices(), choice=gone)
    with pytest.raises(SessionEnvironmentUnavailable, match="not readable"):
        await _start(_Choices(), choice="local")


@pytest.mark.asyncio
async def test_a_subagent_waits_for_its_chat_and_then_runs_beside_it(server: _Server) -> None:
    choices = _Choices()
    with pytest.raises(SessionEnvironmentUnavailable, match="Start the parent chat first"):
        await _start(choices, key="subagent:1")
    assert server.made == []
    await _start(choices)
    helper = await _start(choices, key="subagent:1")
    assert helper.wire_key.startswith(FIRST + ".") and helper.join is False
    assert server.made == [FIRST]


@pytest.mark.asyncio
async def test_a_transcript_that_cannot_be_read_does_not_stop_the_chat(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mirror, "pending_for_runner", lambda entries: entries)
    monkeypatch.setattr(mirror, "seed_text", lambda entries: f"{len(entries)} turns")
    server.entries = [{}, {}]
    assert (await _start(_Choices())).seed == "2 turns"
    for failure in (ServerRefused("SERVER_ERROR", "no"), asyncio.TimeoutError(), OSError()):
        server.made.clear()
        server.fail["entries"] = failure
        prepared = await _start(_Choices())
        assert (prepared.seed, prepared.wire_key) == ("", FIRST)


# -- the picker -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_server_that_does_not_answer_leaves_its_folders_out(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = {"id": "ps-ba9876543210", "url": "https://other.example", "name": "Other"}
    row = {"id": SID, "url": "https://crews.example", "name": "Corp"}
    monkeypatch.setattr(store, "servers", lambda: [other, row])

    def connection(sid: str) -> Any:
        if sid == other["id"]:
            raise RuntimeError("the vault is locked")
        return store.Connection("t", "id", "Ada", "ada@corp.example")

    monkeypatch.setattr(store, "connection", connection)
    server.folder.update(lease_state="released", runner_name="r1", owner={"name": "Bea"})
    [listed] = await folder_choices.picker_rows()
    assert (listed["id"], listed["owner"]) == (CHOICE, "Bea")
    assert listed["runner_name"] == ""  # its lease is on no runner now

    server.fail["list"] = ServerRefused("SERVER_ERROR", "down")
    assert await folder_choices.picker_rows() == []
    monkeypatch.setattr(store, "connection", lambda _sid: None)
    assert await folder_choices.picker_rows() == []


@pytest.mark.asyncio
async def test_no_folder_is_offered_while_runner_pools_are_off(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kiro_crew.connected_servers.flag.runner_pools_enabled", lambda: False)
    assert await folder_choices.picker_rows() == []


@pytest.mark.asyncio
async def test_a_server_signed_out_of_is_said_before_the_folder_is_opened(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "connection", lambda _sid: None)
    with pytest.raises(SessionEnvironmentUnavailable, match="sign"):
        await _start(_Choices())
    assert server.made == []


@pytest.mark.parametrize("extra", ["\n", " ", "x"])
def test_an_id_with_anything_after_it_names_no_folder_and_no_session(extra: str) -> None:
    assert folder_choices.parse_choice_id(CHOICE) == (SID, FID)
    assert folder_choices.parse_choice_id(CHOICE + extra) is None
    assert folder_choices.is_session_key(FIRST) and not folder_choices.is_session_key(FIRST + extra)
