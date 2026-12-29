"""A new chat created in a colored folder starts in that folder's color.

The color is the chat's own custom color, set once at creation: the person can
recolor the chat, and a chat that already exists keeps the color it has.
"""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app as _make_chat_app
from chat_test_helpers import _make_state

from kiro_crew.dashboard.chat_persistence import (
    _rehydrate_slot_from_history,
    save_slot_off_loop,
)

FOLDER_ID = "f-design"
FOLDER_HEX = "#22c55e"


@pytest.fixture(autouse=True)
def _isolate_config_dir(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)


def _make_app(state):
    """The chat routes under the owner's claims, plus the create route."""
    from kiro_crew.dashboard.chat import api_chat_slot_create

    app = _make_chat_app(state)
    app.router.add_post("/api/chat/slots", api_chat_slot_create)
    return app


def _state_with_folder(tmp_path, color):
    state = _make_state(tmp_path)
    folder = {"id": FOLDER_ID, "name": "Design", "order": 0}
    if color:
        folder["color"] = color
    state._folders.append(folder)
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "folder_color, expected_hex",
    [(FOLDER_HEX, FOLDER_HEX), ("", None)],
    ids=["colored", "uncolored"],
)
async def test_a_new_chat_takes_the_folders_color(tmp_path, folder_color, expected_hex) -> None:
    state = _state_with_folder(tmp_path, folder_color)

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots", json={"name": "s1", "folder_id": FOLDER_ID})
        body = await resp.json()

    assert resp.status == 200
    assert (body["color_hex"], body["color_index"]) == (expected_hex, None)
    slot = state._slots["s1"]
    assert (slot.color_hex, slot.color_index) == (expected_hex, None)


@pytest.mark.asyncio
async def test_the_color_survives_a_restart(tmp_path) -> None:
    """The color is saved with the chat, so the chat comes back from disk colored."""
    state = _state_with_folder(tmp_path, FOLDER_HEX)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots", json={"name": "s1", "folder_id": FOLDER_ID})
    assert resp.status == 200
    slot = state._slots["s1"]
    slot.append("user", "hello")
    slot.drain()
    assert await save_slot_off_loop(state, slot, force=True)
    del state._slots["s1"]

    back = _rehydrate_slot_from_history(state, "s1")

    assert back is not None
    assert (back.color_hex, back.folder_id) == (FOLDER_HEX, FOLDER_ID)


@pytest.mark.asyncio
async def test_the_person_can_recolor_it(tmp_path) -> None:
    state = _state_with_folder(tmp_path, FOLDER_HEX)

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots", json={"name": "s1", "folder_id": FOLDER_ID})
        assert resp.status == 200
        recolor = await client.patch("/api/chat/slots/s1/color", json={"color_index": 4})

    assert recolor.status == 200
    assert (state._slots["s1"].color_index, state._slots["s1"].color_hex) == (4, None)


@pytest.mark.asyncio
async def test_an_open_chat_filed_into_the_folder_keeps_its_color(tmp_path) -> None:
    state = _state_with_folder(tmp_path, FOLDER_HEX)

    async with TestClient(TestServer(_make_app(state))) as client:
        first = await client.post("/api/chat/slots", json={"name": "s1"})
        assert first.status == 200
        again = await client.post("/api/chat/slots", json={"name": "s1", "folder_id": FOLDER_ID})

    assert again.status == 200
    slot = state._slots["s1"]
    assert slot.folder_id == FOLDER_ID
    assert (slot.color_hex, slot.color_index) == (None, None)


@pytest.mark.asyncio
async def test_a_chat_recreated_in_place_of_another_skips_the_folder_color(tmp_path) -> None:
    """A memory mode switch recreates the chat and carries that chat's own color.

    The folder's tags still apply to the recreated chat, as to any new one.
    """
    state = _state_with_folder(tmp_path, FOLDER_HEX)
    state._folders[0]["tags"] = ["t1"]
    state._tags = [{"id": "t1", "name": "t1", "color": "#6b7280", "order": 0}]
    state._tags_authoritative = True

    async with TestClient(TestServer(_make_app(state))) as client:
        old = await client.post("/api/chat/slots", json={"name": "s1"})
        assert old.status == 200
        resp = await client.post(
            "/api/chat/slots", json={"folder_id": FOLDER_ID, "project_from_slot": "s1"}
        )
        body = await resp.json()

    assert resp.status == 200, body
    slot = state._slots[body["key"]]
    assert slot.key != "s1"
    assert slot.folder_id == FOLDER_ID
    assert (slot.color_hex, slot.color_index) == (None, None)
    assert slot.tags == ["t1"]
