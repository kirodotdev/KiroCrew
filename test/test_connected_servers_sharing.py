"""Sharing a sidebar folder or a chat on a Kiro Crew Server, from this computer.

The share makes a shared folder on the server and links it here; each shared
chat's turns are posted to a session of that folder, read by the people it is
shared with, and handed to the folder's runner when one of them continues it.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Shared folders".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from kirocrew_server_helpers import Browser
from kirocrew_server_pool_helpers import LINUX, World, enroll_token, pool_of, world

from kiro_crew.connected_servers import folder_client, mirror, runner_session, shares, sharing
from kiro_crew.connected_servers import store as server_store
from kiro_crew.connected_servers.store import Connection
from kiro_crew.dashboard.handlers import connected_server_share

SERVER = "ps-0123456789ab"


def _row(role: str, content: str, ts: str, **meta: Any) -> dict[str, Any]:
    return {"role": role, "content": content, "ts": ts, "meta": meta}


def test_a_turn_posts_its_prompt_and_its_reply_once() -> None:
    window = [
        _row("user", "Make the header sticky", "2026-12-21T09:00:01Z"),
        _row("assistant", "Looking at header.css", "2026-12-21T09:00:02Z"),
        _row("assistant", "Done.", "2026-12-21T09:00:03Z"),
        _row("assistant", "Memory updated", "2026-12-21T09:00:04Z", kind="memory_change"),
        _row("user", "From Bea", "2026-12-21T09:00:05Z", sharedEntry=3, sharedBy="Bea"),
    ]
    entries, newest = mirror.rows_to_post(window, "")
    assert entries == [
        {"role": "user", "text": "Make the header sticky"},
        {"role": "assistant", "text": "Looking at header.css\n\nDone."},
    ]
    assert newest == "2026-12-21T09:00:05Z"
    # Nothing past what was posted: the next turn posts only its own rows.
    window.append(_row("user", "And blue", "2026-12-21T09:01:00Z"))
    assert mirror.rows_to_post(window, newest)[0] == [{"role": "user", "text": "And blue"}]


def test_the_runner_is_handed_only_the_turns_it_did_not_run() -> None:
    def entry(seq: int, role: str, ran: str) -> dict[str, Any]:
        return {"seq": seq, "role": role, "text": f"t{seq}", "ran": ran, "by": {"name": "Ada"}}

    entries = [entry(1, "user", "local"), entry(2, "assistant", "local")]
    assert mirror.pending_for_runner(entries) == entries
    entries += [entry(3, "user", "runner"), entry(4, "assistant", "runner")]
    assert mirror.pending_for_runner(entries) == []
    entries.append(entry(5, "user", "local"))
    assert [e["seq"] for e in mirror.pending_for_runner(entries)] == [5]
    seed = mirror.seed_text(mirror.pending_for_runner(entries))
    assert "Ada asked:\nt5" in seed and seed.startswith("[Shared session so far]")
    assert mirror.seed_text([]) == ""


def test_the_first_prompt_on_the_runner_carries_the_shared_context_once() -> None:
    prepared = runner_session.PreparedRunnerSession(
        server_id=SERVER,
        server_name="Server",
        url="https://server.example",
        lease_id="lease",
        session_key="dashboard:x",
        pool_name="pool",
        seed="[Shared session so far] ...",
    )
    relay = runner_session.RunnerSessionRelay(prepared, "claude")
    prompt = {"method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "hi"}]}}
    first = relay._frame(prompt)["msg"]["params"]["prompt"]
    assert [b["text"] for b in first] == ["[Shared session so far] ...", "hi"]
    again = relay._frame(prompt)["msg"]["params"]["prompt"]
    assert [b["text"] for b in again] == ["hi"]


async def _token(browser: Browser) -> str:
    status, body, _ = await browser.post("/api/v1/me/tokens", {"name": "test"})
    assert status == 201, body
    return str(body.get("secret") or body.get("token"))


class _As:
    """Which member this computer is signed in to the test server as."""

    def __init__(self, w: World, tokens: dict[str, str]) -> None:
        self.url = str(w.client.make_url("")).rstrip("/")
        self.tokens = tokens
        self.who = "ada"

    def server(self, server_id: str) -> dict[str, str] | None:
        return {"id": SERVER, "url": self.url, "name": "Corp"} if server_id == SERVER else None

    def connection(self, server_id: str) -> Connection | None:
        if server_id != SERVER:
            return None
        return Connection(self.tokens[self.who], "", self.who.title(), "")


@pytest.mark.asyncio
async def test_a_shared_folder_posts_its_chats_turns_for_the_people_it_is_shared_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shares, "path", lambda: tmp_path / "home" / "shares.json")
    monkeypatch.setattr(mirror, "runner_target", lambda _key: None)
    async with world(tmp_path / "server") as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        await w.enroll(token["secret"], "linux-1", LINUX)
        bea = Browser(w.client)
        await bea.dev_login("bea@corp.example", "Bea")
        signed = _As(w, {"ada": await _token(w.ada), "bea": await _token(bea)})
        monkeypatch.setattr(server_store, "server", signed.server)
        monkeypatch.setattr(server_store, "connection", signed.connection)

        # Ada shares her sidebar folder with Bea: one shared folder on the server.
        bea_share = [{"type": "email", "id": "bea@corp.example"}]
        shared = await sharing.share("folder", "local-1", "Site", SERVER, bea_share)
        assert [p["name"] for p in shared["people"]] == ["Bea"]
        assert shares.folder_link("local-1") == {"server": SERVER, "folder": shared["folderId"]}

        # A chat in a subfolder runs here and its turn is posted.
        window = [
            _row("user", "Make the header sticky", "2026-12-21T09:00:01Z"),
            _row("assistant", "Done: header.css pins it.", "2026-12-21T09:00:02Z"),
        ]
        folders = [{"id": "local-2", "parent_id": "local-1"}, {"id": "local-1"}]
        chain = mirror.folder_chain(folders, "local-2")
        assert chain == ["local-2", "local-1"]
        assert await mirror.post_turns("dashboard:a", "dashboard:a", "Header", chain, window) == 2
        # The next turn posts only its own rows.
        assert await mirror.post_turns("dashboard:a", "dashboard:a", "Header", chain, window) == 0

        # Bea sees the session and what was said in it.
        signed.who = "bea"
        (session,) = await folder_client.list_sessions(
            signed.url, signed.tokens["bea"], shared["folderId"]
        )
        assert session["title"] == "Header" and session["last_sender"]["name"] == "Ada"
        rows = await sharing.catch_up(SERVER, shared["folderId"], session["id"], "dashboard:b")
        assert [(r["role"], r["content"], r["meta"]["sharedBy"]) for r in rows] == [
            ("user", "Make the header sticky", "Ada"),
            ("assistant", "Done: header.css pins it.", ""),
        ]
        entries = await folder_client.list_all_entries(
            signed.url, signed.tokens["bea"], shared["folderId"], session["id"]
        )
        assert "Ada asked:\nMake the header sticky" in mirror.seed_text(
            mirror.pending_for_runner(entries)
        )

        # Bea continues on the folder's runner; her turn is posted as the runner's.
        monkeypatch.setattr(
            mirror, "runner_target", lambda _key: (SERVER, shared["folderId"], session["id"])
        )
        bea_window = [
            {**_row(r["role"], r["content"], f"2026-12-21T10:00:0{i}Z"), "meta": r["meta"]}
            for i, r in enumerate(rows)
        ] + [
            _row("user", "And make it blue", "2026-12-21T10:01:00Z"),
            _row("assistant", "Blue now.", "2026-12-21T10:01:01Z"),
        ]
        assert await mirror.post_turns("dashboard:b", "dashboard:b", "", [], bea_window) == 2
        entries = await folder_client.list_all_entries(
            signed.url, signed.tokens["bea"], shared["folderId"], session["id"]
        )
        assert [e["ran"] for e in entries] == ["local", "local", "runner", "runner"]
        assert mirror.pending_for_runner(entries) == []

        # Ada changes who it is shared with, then stops sharing it.
        signed.who = "ada"
        assert (await sharing.current("folder", "local-1"))["people"][0]["name"] == "Bea"
        changed = await sharing.share("folder", "local-1", "Site", "", [])
        assert changed["people"] == []
        assert await sharing.stop("folder", "local-1") is True
        assert shares.links() == {"version": 1, "folders": {}, "sessions": {}}
        assert await sharing.current("folder", "local-1") is None


@pytest.mark.asyncio
async def test_a_chat_shared_on_its_own_posts_what_it_already_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shares, "path", lambda: tmp_path / "home" / "shares.json")
    monkeypatch.setattr(mirror, "runner_target", lambda _key: None)
    async with world(tmp_path / "server") as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        await w.enroll(token["secret"], "linux-1", LINUX)
        signed = _As(w, {"ada": await _token(w.ada)})
        monkeypatch.setattr(server_store, "server", signed.server)
        monkeypatch.setattr(server_store, "connection", signed.connection)
        window = [
            _row("user", "Plan the launch", "2026-12-21T09:00:01Z"),
            # A reply is prose: its line breaks and tabs go to the server as written.
            _row("assistant", "Three steps:\n\t1. Build", "2026-12-21T09:00:02Z"),
        ]
        shared = await sharing.share("session", "dashboard:c", "Launch", SERVER, [], window)
        link = shares.session_link("dashboard:c")
        assert link is not None and link["own"] and link["through"] == "2026-12-21T09:00:02Z"
        entries = await folder_client.list_all_entries(
            signed.url, signed.tokens["ada"], shared["folderId"], link["session"]
        )
        assert [e["text"] for e in entries] == ["Plan the launch", "Three steps:\n\t1. Build"]
        # On the server it is a shared session, not a folder.
        (listed,) = await folder_client.list_folders(signed.url, signed.tokens["ada"])
        assert (listed["kind"], listed["name"]) == ("session", "Launch")
        assert listed["session"]["id"] == link["session"]
        # A chat shared through its folder is not a chat shared on its own.
        assert (await sharing.current("session", "dashboard:c")) is not None
        assert await sharing.current("folder", "dashboard:c") is None


@pytest.mark.asyncio
async def test_a_server_with_no_runners_says_so_instead_of_sharing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shares, "path", lambda: tmp_path / "home" / "shares.json")
    async with world(tmp_path / "server") as w:
        signed = _As(w, {"ada": await _token(w.ada)})
        monkeypatch.setattr(server_store, "server", signed.server)
        monkeypatch.setattr(server_store, "connection", signed.connection)
        with pytest.raises(sharing.ShareRefused) as refused:
            await sharing.share("folder", "local-1", "Site", SERVER, [])
        assert refused.value.code == "NO_RUNNERS"
        assert shares.links()["folders"] == {}


@pytest.mark.asyncio
async def test_people_on_the_server_are_suggested_and_an_email_not_there_yet_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shares, "path", lambda: tmp_path / "home" / "shares.json")
    async with world(tmp_path / "server") as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        await w.enroll(token["secret"], "linux-1", LINUX)
        bea = Browser(w.client)
        await bea.dev_login("bea@corp.example", "Bea")
        signed = _As(w, {"ada": await _token(w.ada)})
        monkeypatch.setattr(server_store, "server", signed.server)
        monkeypatch.setattr(server_store, "connection", signed.connection)

        found = await sharing.suggest(SERVER, "be")
        assert [(p["type"], p["name"], p["email"]) for p in found] == [
            ("member", "Bea", "bea@corp.example")
        ]
        # Ada does not suggest herself.
        assert await sharing.suggest(SERVER, "ada@") == []

        # Cy has not signed in yet: the share keeps her email until she does.
        shared = await sharing.share(
            "folder",
            "local-1",
            "Site",
            SERVER,
            [{"type": "member", "id": found[0]["id"]}, {"type": "email", "id": "cy@corp.example"}],
        )
        assert sorted((p["type"], p["name"] or p["id"]) for p in shared["people"]) == [
            ("email", "cy@corp.example"),
            ("member", "Bea"),
        ]


@pytest.mark.asyncio
async def test_the_owner_sees_the_chats_others_start_in_a_folder_they_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shares, "path", lambda: tmp_path / "home" / "shares.json")
    monkeypatch.setattr(mirror, "runner_target", lambda _key: None)
    async with world(tmp_path / "server") as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        await w.enroll(token["secret"], "linux-1", LINUX)
        bea = Browser(w.client)
        await bea.dev_login("bea@corp.example", "Bea")
        signed = _As(w, {"ada": await _token(w.ada), "bea": await _token(bea)})
        monkeypatch.setattr(server_store, "server", signed.server)
        monkeypatch.setattr(server_store, "connection", signed.connection)
        assert await sharing.teammate_chats([]) == {}

        bea_share = [{"type": "email", "id": "bea@corp.example"}]
        shared = await sharing.share("folder", "local-1", "Site", SERVER, bea_share)
        remote = shared["folderId"]
        # Ada's own chat there is in her sidebar already, open or closed.
        window = [
            _row("user", "Make the header sticky", "2026-12-21T09:00:01Z"),
            _row("assistant", "Done.", "2026-12-21T09:00:02Z"),
        ]
        assert (
            await mirror.post_turns("dashboard:a", "dashboard:a", "Header", ["local-1"], window)
            == 2
        )
        assert await sharing.teammate_chats(["dashboard:a"]) == {}
        assert await sharing.teammate_chats([]) == {}

        made = await folder_client.create_session(
            signed.url, signed.tokens["bea"], remote, "Chat 070bdb"
        )
        found = await sharing.teammate_chats(["dashboard:a"])
        assert list(found) == ["local-1"]
        assert (found["local-1"]["serverId"], found["local-1"]["folderId"]) == (SERVER, remote)
        (listed,) = found["local-1"]["sessions"]
        assert (listed["id"], listed["title"]) == (made["id"], "Chat 070bdb")
        assert listed["created_by"]["name"] == "Bea"

        # Opened here, its own chat stands for it.
        shares.join_session("dashboard:b", SERVER, remote, made["id"])
        assert await sharing.teammate_chats(["dashboard:b"]) == {}
        # Closed again, it is back in the folder.
        assert list(await sharing.teammate_chats([])) == ["local-1"]

        # Signed in as someone the folder is only shared with, it is not theirs to fill.
        signed.who = "bea"
        assert await sharing.teammate_chats([]) == {}

        # A server that will not answer hides its chats instead of failing the read.
        async def refuse(*_args: Any) -> list[dict[str, Any]]:
            raise folder_client.ServerRefused("UNREACHABLE", "no answer")

        monkeypatch.setattr(folder_client, "list_folders", refuse)
        assert await sharing.teammate_chats([]) == {}


@pytest.mark.asyncio
async def test_the_shares_read_names_the_session_each_chat_talks_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def allowed(_request: Any, _operation: str) -> None:
        return None

    monkeypatch.setattr(connected_server_share, "_gate", allowed)
    monkeypatch.setattr(shares, "path", lambda: tmp_path / "shares.json")
    monkeypatch.setattr(server_store, "servers", lambda: [{"id": SERVER}])
    monkeypatch.setattr(server_store, "connection", lambda _id: Connection("t", "", "Ada", ""))
    shares.link_folder("local-1", SERVER, "f-" + "a" * 16)
    shares.link_session("own-chat", SERVER, "f-" + "b" * 16, "fs-" + "b" * 16, own=True)
    shares.join_session("opened-chat", SERVER, "f-" + "c" * 16, "fs-" + "c" * 16)

    async def read() -> dict[str, Any]:
        resp = await connected_server_share.api_shares_get(MagicMock())
        return json.loads(resp.text or "")

    monkeypatch.setattr(connected_server_share, "_enabled", lambda: True)
    assert await read() == {
        "enabled": True,
        "folders": ["local-1"],
        "sessions": ["own-chat"],
        "joined": {
            "own-chat": {"server": SERVER, "folder": "f-" + "b" * 16, "session": "fs-" + "b" * 16},
            "opened-chat": {
                "server": SERVER,
                "folder": "f-" + "c" * 16,
                "session": "fs-" + "c" * 16,
            },
        },
    }
    monkeypatch.setattr(connected_server_share, "_enabled", lambda: False)
    assert await read() == {"enabled": False, "folders": [], "sessions": [], "joined": {}}
