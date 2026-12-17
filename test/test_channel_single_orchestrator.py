"""A room has one orchestrator seat, so a top-level human post gets one answer."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.dashboard.handlers_channel as handlers
from kiro_crew.channel import ChannelManager


def _add_request(manager: ChannelManager, channel_id: str, body: dict) -> MagicMock:
    request = MagicMock()
    request.app = {
        "state": SimpleNamespace(channel_manager=manager, sessions=MagicMock(), _yolo=False)
    }
    request.match_info = {"id": channel_id}
    request.json = AsyncMock(return_value=body)
    return request


def _seats_reached(channel) -> list[str]:
    return [aid for aid, agent in channel.members.items() if not agent.inbox.empty()]


@pytest.fixture(autouse=True)
def _no_agent_loops(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(handlers, "_spawn_agent_task", MagicMock())


@pytest.mark.asyncio
async def test_second_orchestrator_from_add_route_replaces_the_first(tmp_path):
    manager = ChannelManager(channels_dir=str(tmp_path / "channels"))
    channel = manager.create("incident")
    first = channel.add_agent(role="Lead", is_orchestrator=True)

    response = await handlers.api_channel_add_agent(
        _add_request(manager, channel.id, {"role": "Second lead", "is_orchestrator": True})
    )

    assert response.status == 200
    second_id = json.loads(response.text)["agent"]["id"]
    assert channel.orchestrator_id == second_id
    assert [a.id for a in channel.members.values() if a.is_orchestrator] == [second_id]
    for agent in channel.members.values():
        agent.state = "listening"
    await channel.post("human", "status?", from_role="Human")
    assert _seats_reached(channel) == [second_id]
    assert first.inbox.empty()


def _room_with_two_flagged_seats(orchestrator_id: str | None) -> dict:
    def seat(seat_id: str) -> dict:
        return {"id": seat_id, "role": seat_id, "is_orchestrator": True, "listen_mode": "all"}

    return {
        "id": "room1",
        "topic": "incident",
        "orchestrator_id": orchestrator_id,
        "members": {"old": seat("old"), "new": seat("new")},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("saved_orchestrator_id", "kept"),
    [("new", "new"), ("gone", "old"), (None, "old")],
)
async def test_restored_room_keeps_one_orchestrator(tmp_path, saved_orchestrator_id, kept):
    channels_dir = tmp_path / "channels"
    channels_dir.mkdir()
    (channels_dir / "room1.json").write_text(
        json.dumps(_room_with_two_flagged_seats(saved_orchestrator_id))
    )

    channel = ChannelManager(channels_dir=str(channels_dir)).get("room1")

    assert channel.orchestrator_id == kept
    assert [a.id for a in channel.members.values() if a.is_orchestrator] == [kept]
    for agent in channel.members.values():
        agent.state = "listening"
    await channel.post("human", "status?", from_role="Human")
    assert _seats_reached(channel) == [kept]


def _dismiss_request(manager: ChannelManager, channel_id: str, agent_id: str) -> MagicMock:
    request = _add_request(manager, channel_id, {})
    request.match_info = {"id": channel_id, "aid": agent_id}
    return request


@pytest.mark.asyncio
async def test_dismissing_the_orchestrator_hands_the_seat_to_the_earliest_member(tmp_path):
    manager = ChannelManager(channels_dir=str(tmp_path / "channels"))
    channel = manager.create("incident")
    lead = channel.add_agent(role="Lead", is_orchestrator=True)
    first = channel.add_agent(role="First", listen_mode="silent")
    channel.add_agent(role="Second")

    response = await handlers.api_channel_dismiss_agent(
        _dismiss_request(manager, channel.id, lead.id)
    )

    assert response.status == 200
    assert channel.orchestrator_id == first.id
    assert [a.id for a in channel.members.values() if a.is_orchestrator] == [first.id]
    for agent in channel.members.values():
        agent.state = "listening"
    await channel.post("human", "status?", from_role="Human")
    assert _seats_reached(channel) == [first.id]
    restored = ChannelManager(channels_dir=str(tmp_path / "channels")).get(channel.id)
    assert restored.orchestrator_id == first.id


@pytest.mark.asyncio
async def test_dismissing_the_orchestrator_skips_a_failed_seat(tmp_path):
    manager = ChannelManager(channels_dir=str(tmp_path / "channels"))
    channel = manager.create("incident")
    lead = channel.add_agent(role="Lead", is_orchestrator=True)
    crashed = channel.add_agent(role="Crashed")
    running = channel.add_agent(role="Running")
    crashed.state = "failed"
    running.state = "listening"

    await handlers.api_channel_dismiss_agent(_dismiss_request(manager, channel.id, lead.id))

    assert channel.orchestrator_id == running.id
    await channel.post("human", "status?", from_role="Human")
    assert _seats_reached(channel) == [running.id]


@pytest.mark.asyncio
async def test_dismissing_a_specialist_keeps_the_orchestrator(tmp_path):
    manager = ChannelManager(channels_dir=str(tmp_path / "channels"))
    channel = manager.create("incident")
    lead = channel.add_agent(role="Lead", is_orchestrator=True)
    worker = channel.add_agent(role="Worker")

    await handlers.api_channel_dismiss_agent(_dismiss_request(manager, channel.id, worker.id))

    assert channel.orchestrator_id == lead.id
    assert lead.is_orchestrator


@pytest.mark.asyncio
async def test_a_seat_added_after_the_last_one_left_becomes_the_orchestrator(tmp_path):
    manager = ChannelManager(channels_dir=str(tmp_path / "channels"))
    channel = manager.create("incident")
    lead = channel.add_agent(role="Lead", is_orchestrator=True)

    await handlers.api_channel_dismiss_agent(_dismiss_request(manager, channel.id, lead.id))
    assert channel.orchestrator_id is None
    newcomer = channel.add_agent(role="Newcomer")

    assert channel.orchestrator_id == newcomer.id
    assert newcomer.is_orchestrator


@pytest.mark.asyncio
async def test_restored_room_whose_orchestrator_was_removed_gets_one(tmp_path):
    channels_dir = tmp_path / "channels"
    channels_dir.mkdir()
    seat = {"id": "kept", "role": "kept", "is_orchestrator": False, "listen_mode": "mention"}
    (channels_dir / "room1.json").write_text(
        json.dumps(
            {"id": "room1", "topic": "t", "orchestrator_id": "gone", "members": {"kept": seat}}
        )
    )

    channel = ChannelManager(channels_dir=str(channels_dir)).get("room1")

    assert channel.orchestrator_id == "kept"
    assert channel.members["kept"].is_orchestrator


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("saved_orchestrator_id", "flagged", "kept"),
    [
        ("second", None, "second"),
        ("second", "first", "first"),
        ("gone", None, "first"),
        (None, None, "first"),
        (["second"], None, "first"),
        ({"second": True}, None, "first"),
    ],
)
async def test_restored_room_without_a_flagged_seat_takes_the_one_its_file_names(
    tmp_path, saved_orchestrator_id, flagged, kept
):
    channels_dir = tmp_path / "channels"
    channels_dir.mkdir()
    members = {
        seat_id: {"id": seat_id, "role": seat_id, "is_orchestrator": seat_id == flagged}
        for seat_id in ("first", "second")
    }
    room = {"id": "room1", "topic": "t", "members": members}
    if saved_orchestrator_id is not None:
        room["orchestrator_id"] = saved_orchestrator_id
    (channels_dir / "room1.json").write_text(json.dumps(room))

    channel = ChannelManager(channels_dir=str(channels_dir)).get("room1")

    assert channel.orchestrator_id == kept
    assert [a.id for a in channel.members.values() if a.is_orchestrator] == [kept]
    assert channel.members[kept].listen_mode.value == "all"
    for agent in channel.members.values():
        agent.state = "listening"
    await channel.post("human", "status?", from_role="Human")
    assert _seats_reached(channel) == [kept]
