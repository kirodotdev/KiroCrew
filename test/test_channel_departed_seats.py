"""A dismissed seat leaves the room's routing but stays named in its reads.

The dashboard lists a dismissed seat as done and resolves ``→ @role`` on messages
addressed to it from the room's read. Popped from ``members`` alone, the seat
vanished on the next read, so a reload dropped its row and showed its raw id.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.channel import ChannelManager
from kiro_crew.channel_departed import MAX_DEPARTED_SEATS, record_departure, restore_departed


def _room(tmp_path):
    manager = ChannelManager(channels_dir=str(tmp_path / "channels"))
    channel = manager.create("incident")
    lead = channel.add_agent(role="Lead", agent_name="kirocrew", is_orchestrator=True)
    worker = channel.add_agent(role="Worker")
    return channel, lead, worker


@pytest.mark.parametrize("dismissed", ["lead", "worker"])
def test_a_dismissed_seat_is_named_in_the_read_and_after_a_restart(tmp_path, dismissed):
    channel, lead, worker = _room(tmp_path)
    gone, kept = (lead, worker) if dismissed == "lead" else (worker, lead)

    assert channel.remove_agent(gone.id)

    expected = [{"id": gone.id, "role": gone.role, "agent_name": gone.agent_name}]
    assert gone.id not in channel.members
    assert channel.to_dict()["departed"] == expected
    assert list(channel.to_dict()["members"]) == [kept.id]
    restored = ChannelManager(channels_dir=str(tmp_path / "channels")).get(channel.id)
    assert restored.to_dict()["departed"] == expected
    assert list(restored.members) == [kept.id]
    assert restored.orchestrator_id == kept.id


def test_a_live_seat_is_not_listed_as_departed(tmp_path):
    channel, _lead, _worker = _room(tmp_path)

    assert channel.to_dict()["departed"] == []
    assert not channel.remove_agent("never-a-seat")
    assert channel.to_dict()["departed"] == []


def test_a_room_saved_before_the_record_restores_with_none(tmp_path):
    channels_dir = tmp_path / "channels"
    channels_dir.mkdir()
    (channels_dir / "room1.json").write_text(
        json.dumps({"id": "room1", "topic": "incident", "members": {}})
    )

    channel = ChannelManager(channels_dir=str(channels_dir)).get("room1")

    assert channel.to_dict()["departed"] == []


def test_restore_skips_malformed_entries_and_live_seat_ids():
    saved = [
        {"id": "a1", "role": "Lead", "agent_name": "kirocrew"},
        {"id": "a2", "role": "Live"},
        {"id": "", "role": "Empty"},
        {"id": "a3"},
        "not-a-seat",
    ]

    assert restore_departed(saved, {"a2"}) == {
        "a1": {"id": "a1", "role": "Lead", "agent_name": "kirocrew"}
    }
    assert restore_departed("not-a-list", set()) == {}


def test_the_record_keeps_only_the_newest_seats():
    departed: dict[str, dict[str, str]] = {}
    for n in range(MAX_DEPARTED_SEATS + 2):
        record_departure(departed, f"s{n}", f"Role {n}", "")

    assert len(departed) == MAX_DEPARTED_SEATS
    assert "s0" not in departed and "s1" not in departed
    assert list(departed)[-1] == f"s{MAX_DEPARTED_SEATS + 1}"
