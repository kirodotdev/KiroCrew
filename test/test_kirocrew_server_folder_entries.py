"""A folder session's shared transcript: the entries its participants' clients post.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Shared folders" (its
transcript).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from kirocrew_server_helpers import Browser
from kirocrew_server_pool_helpers import LINUX, World, enroll_token, pool_of, world

from kiro_crew.kirocrew_server.store_folder_entries import MAX_SESSION_ENTRIES


async def _shared_session(w: World, share: bool = True) -> tuple[Browser, dict[str, Any], str]:
    pool = await pool_of(w, everyone=True)
    token = await enroll_token(w, pool["id"])
    await w.enroll(token["secret"], "linux-1", LINUX)
    bea = Browser(w.client)
    await bea.dev_login("bea@corp.example", "Bea")
    shares = [{"type": "email", "id": "bea@corp.example"}] if share else []
    status, body, _ = await w.ada.post(
        "/api/v1/folders", {"name": "Site", "pool_id": pool["id"], "shares": shares}
    )
    assert status == 201, body
    folder = body["folder"]
    status, body, _ = await w.ada.post(
        f"/api/v1/folders/{folder['id']}/sessions", {"title": "Fix the header"}
    )
    assert status == 201, body
    return bea, folder, body["session"]["id"]


@pytest.mark.asyncio
async def test_a_local_turn_posted_by_the_owner_is_read_by_who_it_is_shared_with(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        bea, folder, session = await _shared_session(w)
        path = f"/api/v1/folders/{folder['id']}/sessions/{session}/entries"
        status, body, _ = await w.ada.post(
            path,
            {
                "origin": "chat-1",
                "ran": "local",
                "entries": [
                    {"role": "user", "text": "Make the header sticky"},
                    {"role": "assistant", "text": "Done:\n\theader.css now pins it."},
                ],
            },
        )
        assert status == 201, body
        assert [e["seq"] for e in body["entries"]] == [1, 2]

        status, body, _ = await bea.get(path)
        assert status == 200, body
        rows = body["entries"]
        assert [(e["role"], e["text"], e["ran"]) for e in rows] == [
            ("user", "Make the header sticky", "local"),
            ("assistant", "Done:\n\theader.css now pins it.", "local"),
        ]
        assert rows[0]["by"]["name"] == "Ada" and rows[0]["origin"] == "chat-1"

        # Bea continues; a read after the last seen seq returns only hers.
        status, body, _ = await bea.post(
            path, {"ran": "runner", "entries": [{"role": "user", "text": "And make it blue"}]}
        )
        assert status == 201, body
        _s, body, _ = await w.ada.get(path + "?after=2")
        assert [(e["seq"], e["by"]["name"], e["ran"]) for e in body["entries"]] == [
            (3, "Bea", "runner")
        ]

        # Each prompt counts as a turn in the folder's session list.
        _s, body, _ = await bea.get(f"/api/v1/folders/{folder['id']}/sessions")
        (listed,) = body["sessions"]
        assert listed["turns"] == 2 and listed["last_sender"]["name"] == "Bea"
    turns = [e for e in w.ctx.store.audit_entries() if e.action == "folder.turn"]
    assert len(turns) == 2


@pytest.mark.asyncio
async def test_nobody_the_folder_is_not_shared_with_reads_or_posts(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        bea, folder, session = await _shared_session(w, share=False)
        path = f"/api/v1/folders/{folder['id']}/sessions/{session}/entries"
        status, _b, _ = await bea.get(path)
        assert status == 404
        status, _b, _ = await bea.post(path, {"entries": [{"role": "user", "text": "hi"}]})
        assert status == 404
        # A session of another folder is not this folder's.
        status, _b, _ = await w.ada.get(
            f"/api/v1/folders/{folder['id']}/sessions/fs-aaaaaaaaaaaaaaaa/entries"
        )
        assert status == 404


@pytest.mark.asyncio
async def test_an_entry_is_a_prompt_or_a_reply_with_text(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        _bea, folder, session = await _shared_session(w)
        path = f"/api/v1/folders/{folder['id']}/sessions/{session}/entries"
        bad: dict[str, Any]
        for bad in (
            {"entries": []},
            {"entries": [{"role": "tool", "text": "x"}]},
            {"entries": [{"role": "user", "text": ""}]},
            {"entries": [{"role": "user", "text": "a\x00b"}]},
            {"ran": "elsewhere", "entries": [{"role": "user", "text": "x"}]},
        ):
            status, _b, _ = await w.ada.post(path, bad)
            assert status == 400, bad


def test_a_session_keeps_its_newest_entries(tmp_path: Path) -> None:
    from kirocrew_server_helpers import add_member, make_ctx

    ctx = make_ctx(tmp_path)
    store = ctx.store
    member = add_member(ctx, "ada@corp.example")
    store.create_folder("f-aaaaaaaaaaaaaaaa", "Site", member.id, "p-aaaaaaaaaaaaaaaa")
    store.create_folder_session("fs-aaaaaaaaaaaaaaaa", "f-aaaaaaaaaaaaaaaa", "", member.id)
    for start in range(0, MAX_SESSION_ENTRIES + 10, 50):
        store.append_folder_entries(
            "fs-aaaaaaaaaaaaaaaa",
            member.id,
            "",
            "local",
            [("assistant", f"reply {n}") for n in range(start, start + 50)],
        )
    kept = store.folder_entries("fs-aaaaaaaaaaaaaaaa", 0, MAX_SESSION_ENTRIES + 100)
    assert len(kept) == MAX_SESSION_ENTRIES
    assert kept[-1].seq == MAX_SESSION_ENTRIES + 50 and kept[0].seq == 51
