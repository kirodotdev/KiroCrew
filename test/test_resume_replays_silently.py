"""Opening a chat from History sends none of its old rows to the open pages.

A page takes a ``chat_message`` frame as new writing and appends the row below the
rows it holds. The resume route answers with the chat's newest 200 rows while the
slot loads its newest 500, so an old row sent live would be one the page cannot
recognise, and it would stand under the newest question. Two real sockets watch each
resume, one for the page that opens the chat and one for a second page or phone.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard import revocation_gen, token_auth
from kiro_crew.testing.wait import finished

_KEY = "dashboard:lighthouse"
#: More rows than the resume loads (500), so the page (200) is only part of the window.
_ROWS = 600
_PAGE = 200


@pytest.fixture
def state(tmp_path, monkeypatch):
    # Real authentication with isolated signing state: a socket receives chat rows
    # only for the dashboard user the auth middleware vouches for.
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(token_auth, "_get_secret", lambda: b"resume-replay-test-signing-key")
    monkeypatch.setattr(token_auth, "_state", token_auth.TokenStateManager())
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    monkeypatch.setattr(token_auth, "_revoked_store_singleton", None)
    monkeypatch.setattr(revocation_gen, "_gen", 0)
    stopped = asyncio.Event()
    monkeypatch.setattr("kiro_crew.dashboard.ws.shutdown_event", stopped)
    state = _make_state(tmp_path)
    monkeypatch.setattr(state, "status_snapshot", lambda **_kwargs: {})
    yield state
    stopped.set()


def _write_transcript(state, *, closed: bool) -> None:
    """A finished chat on disk: questions and answers, each with its row id."""
    log = state.conversation_log
    log.append(_KEY, "user", "row 0", entry=_row(0))
    with log._path(_KEY).open("a", encoding="utf-8") as transcript:
        transcript.writelines(json.dumps(_row(n)) + "\n" for n in range(1, _ROWS))
    if closed:
        log.update_metadata(_KEY, {"closed": True, "closed_at": 1.0})


def _row(n: int) -> dict:
    minute = f"2026-01-01T{n // 60:02d}:{n % 60:02d}:00+00:00"
    role = "assistant" if n % 2 else "user"
    return {"role": role, "content": f"row {n}", "ts": minute, "meta": {"mid": f"m{n}"}}


async def _first_chat_row(socket) -> dict:
    while True:
        frame = await socket.receive_json()
        if frame.get("type") == "chat_message":
            return frame["data"]


@pytest.mark.asyncio
@pytest.mark.parametrize("closed", [False, True], ids=["left-open-by-a-stop", "closed"])
async def test_the_first_row_a_page_hears_after_a_resume_is_a_new_one(state, closed):
    from kiro_crew.dashboard.ws import api_ws

    await asyncio.to_thread(_write_transcript, state, closed=closed)
    app = _make_app(state)
    app.middlewares.insert(0, token_auth.token_auth_middleware())
    app["allowed_origins"] = set()
    app.router.add_get("/api/ws", api_ws)

    async with TestClient(TestServer(app)) as client:
        origin = str(client.make_url("/")).rstrip("/")
        app["allowed_origins"].add(origin)
        client.session.headers["Origin"] = origin
        token = {"token": token_auth.generate_token("local-app")}
        pages = [await client.ws_connect("/api/ws", params=token) for _ in range(2)]
        for page in pages:
            first = await finished(page.receive_json(), "a socket's initial slots frame")
            assert first["type"] == "slots"

        answered = await client.post(
            "/api/chat/slots/lighthouse/resume", params=token, json={"key": _KEY}
        )
        assert answered.status == 200
        body = await answered.json()
        state.get_slot("lighthouse").append("assistant", "written after the open")

        heard = [
            (await finished(_first_chat_row(page), "a chat row on the socket"))["content"]
            for page in pages
        ]

    assert heard == ["written after the open"] * 2, "an old row was sent as if it were new"
    assert [m["content"] for m in body["messages"]] == [
        f"row {n}" for n in range(_ROWS - _PAGE, _ROWS)
    ]
    assert (body["next_before"], body["total"]) == (_ROWS - _PAGE, _ROWS)
