"""A shared chat goes by the same name on every computer it is open on.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Shared folders". The server and the
links are real; each person's computer is a dashboard state of its own.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from kirocrew_server_helpers import Browser
from kirocrew_server_pool_helpers import LINUX, enroll_token, pool_of, world
from test_connected_servers_sharing import SERVER, _As, _token

from kiro_crew.connected_servers import folder_client, incoming, mirror, shared_titles, shares
from kiro_crew.connected_servers import store as server_store
from kiro_crew.connected_servers.client import ServerRefused
from kiro_crew.dashboard.state import NEW_SESSION_TITLE
from kiro_crew.testing.synthetic_credentials import github_classic

SECRET = github_classic()
ADAS, BEAS = "chat-1-1766300000", "chat-2-1766300000"


class _Two:
    """Ada's folder, shared with Bea, one chat in it, and each one's computer."""

    def __init__(self, signed: _As, states: dict[str, Any], folder: str) -> None:
        self.signed, self.folder, self.session = signed, folder, ""
        self.slots = {"ada": states["ada"]._slots[ADAS], "bea": states["bea"]._slots[BEAS]}
        self.readers = {who: incoming.IncomingTurns(state) for who, state in states.items()}

    async def start(self, title: str = "") -> None:
        """Ada's chat gets its session on the server, under ``title``, and Bea opens it."""
        made = await folder_client.create_session(
            self.signed.url, self.signed.tokens["ada"], self.folder, title
        )
        self.session = str(made["id"])
        for who, key in (("ada", ADAS), ("bea", BEAS)):
            self.signed.who = who
            shares.join_session(key, SERVER, self.folder, self.session)

    async def pass_of(self, who: str) -> None:
        self.signed.who = who
        await self.readers[who].pull()

    async def listed(self) -> str:
        (row,) = await folder_client.list_sessions(
            self.signed.url, self.signed.tokens["bea"], self.folder
        )
        return str(row["title"])

    def rename(self, who: str, title: str) -> None:
        self.slots[who].title, self.slots[who]._titled = title, True

    def names(self) -> tuple[str, str]:
        return self.slots["ada"].display_title, self.slots["bea"].display_title


@asynccontextmanager
async def _two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str = "folder"
) -> AsyncIterator[_Two]:
    monkeypatch.setattr(mirror, "gated", lambda: False)
    monkeypatch.setattr(mirror, "runner_target", lambda _key: None)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    states = {}
    for who, key in (("ada", ADAS), ("bea", BEAS)):
        states[who] = _make_state(tmp_path)
        monkeypatch.setattr(states[who], "broadcast_ws", MagicMock())
        states[who].get_or_create_slot(key)
    async with world(tmp_path / "server") as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        await w.enroll(token["secret"], "linux-1", LINUX)
        bea = Browser(w.client)
        await bea.dev_login("bea@corp.example", "Bea")
        signed = _As(w, {"ada": await _token(w.ada), "bea": await _token(bea)})
        monkeypatch.setattr(server_store, "server", signed.server)
        monkeypatch.setattr(server_store, "connection", signed.connection)
        monkeypatch.setattr(shares, "path", lambda: tmp_path / signed.who / "shares.json")
        folder = await folder_client.create_folder(
            signed.url,
            signed.tokens["ada"],
            "Plan",
            pool["id"],
            [{"type": "email", "id": "bea@corp.example"}],
            kind,
        )
        two = _Two(signed, states, str(folder["id"]))
        if kind == "session":
            two.session = str(folder["session"]["id"])
            shares.link_session(ADAS, SERVER, two.folder, two.session, own=True)
            signed.who = "bea"
            shares.join_session(BEAS, SERVER, two.folder, two.session)
        yield two


@pytest.mark.asyncio
@pytest.mark.parametrize("before", ["", NEW_SESSION_TITLE])
async def test_a_chat_named_after_it_was_shared_gets_its_name_on_every_computer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    async with _two(tmp_path, monkeypatch) as two:
        # The stand-in is no name, on the session or on the chat Bea opened on it.
        await two.start(before)
        if before:
            two.rename("bea", before)
        await two.pass_of("bea")
        await two.pass_of("ada")
        assert await two.listed() == before

        two.rename("ada", "Fix the header")
        await two.pass_of("ada")
        assert await two.listed() == "Fix the header"
        await two.pass_of("bea")
        assert two.names() == ("Fix the header", "Fix the header")

        # Renamed later, by either of them.
        two.rename("ada", "Fix the footer")
        await two.pass_of("ada")
        await two.pass_of("bea")
        assert two.names() == ("Fix the footer", "Fix the footer")
        two.rename("bea", "Fix both")
        await two.pass_of("bea")
        await two.pass_of("ada")
        assert two.names() == ("Fix both", "Fix both")

        # Settled: nothing more is sent.
        monkeypatch.setattr(folder_client, "rename_session", MagicMock(side_effect=AssertionError))
        await two.pass_of("ada")
        await two.pass_of("bea")


@pytest.mark.asyncio
async def test_a_chat_shared_on_its_own_is_renamed_by_its_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _two(tmp_path, monkeypatch, "session") as two:
        long = "Plan the launch of the new site, its rollback and everybody's part in it"
        two.rename("ada", long)
        await two.pass_of("ada")
        # The server keeps 64 characters of it; Ada's own chat keeps it whole.
        await two.pass_of("ada")
        await two.pass_of("bea")
        assert two.names() == (long, long[:64].strip())

        # Bea's own name for it stays hers, asked of the server once, until Ada's next.
        two.rename("bea", "Launch")
        await two.pass_of("bea")
        refused = MagicMock(side_effect=AssertionError)
        with monkeypatch.context() as m:
            m.setattr(folder_client, "rename_session", refused)
            await two.pass_of("bea")
        await two.pass_of("ada")
        assert two.names() == (long, "Launch")
        two.rename("ada", "Launch day")
        await two.pass_of("ada")
        await two.pass_of("bea")
        assert two.names() == ("Launch day", "Launch day")


@pytest.mark.asyncio
async def test_a_name_is_sent_during_the_chats_first_turn_and_again_after_an_outage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _two(tmp_path, monkeypatch) as two:
        await two.start()
        # As a new chat is: on the folder's runner, its first turn not over, no link yet.
        two.signed.who = "ada"
        (tmp_path / "ada" / "shares.json").unlink()
        monkeypatch.setattr(mirror, "runner_target", lambda _k: (SERVER, two.folder, two.session))
        two.slots["ada"]._turn_admission_reserved = True
        two.rename("ada", "Fix the header")

        real = folder_client.rename_session

        async def down(*_args: Any) -> None:
            raise ServerRefused("UNREACHABLE", "down", status=502)

        monkeypatch.setattr(folder_client, "rename_session", down)
        await two.pass_of("ada")
        monkeypatch.setattr(folder_client, "rename_session", real)
        two.readers["ada"]._retry.clear()
        await two.pass_of("ada")
        assert await two.listed() == "Fix the header"


@pytest.mark.asyncio
async def test_a_private_chats_name_stays_here_and_a_taken_one_is_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _two(tmp_path, monkeypatch) as two:
        await two.start()
        two.slots["ada"].memory_mode = "incognito"
        two.rename("ada", "Nobody's business")
        await two.pass_of("ada")
        assert await two.listed() == ""

        two.slots["ada"].memory_mode = "persistent"
        two.rename("ada", f"Use {SECRET}")
        await two.pass_of("ada")
        await two.pass_of("bea")
        assert two.names()[1].startswith("Use ")
        assert SECRET not in two.names()[1]


def test_a_stand_in_is_not_a_name() -> None:
    for title in (NEW_SESSION_TITLE, " \n", None):
        assert shared_titles.real_title(title) == ""
    assert shared_titles.real_title("Chat about\nboats") == "Chat about boats"
    assert len(shared_titles.session_title("x" * 300)) == shared_titles.MAX_SESSION_TITLE
