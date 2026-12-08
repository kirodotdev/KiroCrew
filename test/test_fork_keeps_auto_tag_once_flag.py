"""A fork keeps its parent's auto-tag once-flag, so a project tag the person removed stays removed.

``maybe_auto_tag`` runs once per conversation and then never again, "even if the user
manually removes the tag later -- respect the removal" (its once-guard). A fork copies
the parent's tags, project and title, so it is the same conversation's tag state carried
on: when the parent has had its attempt, the fork's first message must not run the pass
again and put back the project tag the person took off.
"""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard import chat_auto_tag
from kiro_crew.dashboard.chat_utils_slots import slot_history_key


@pytest.mark.parametrize("removed_from", ["chat", "vocabulary"])
@pytest.mark.asyncio
async def test_a_fork_does_not_put_back_a_removed_project_tag(tmp_path, monkeypatch, removed_from):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)

    async def _flag(name: str, default: bool) -> bool:
        # The shipped defaults: project tags on, topic tags off.
        return {"project_tags_enabled": True, "topic_tags_enabled": False}.get(name, default)

    monkeypatch.setattr(chat_auto_tag, "_dashboard_flag", _flag)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("src")
    slot.project = str(tmp_path / "my-app")
    slot.append("user", "fix the login bug", "msg msg-u")
    slot.append("assistant", "done", "msg msg-a")
    slot.drain()

    # The first message tagged the chat "my-app"; the person then removed the tag.
    await chat_auto_tag.maybe_auto_tag(state, slot)
    project_tag = next(t for t in state._tags if t.get("name") == "my-app")
    assert slot.tags == [project_tag["id"]]
    slot.tags = []
    slot.bump_tags_revision()
    if removed_from == "vocabulary":
        # The person deleted the "my-app" tag in the tag manager altogether.
        state._tags = [t for t in state._tags if t["id"] != project_tag["id"]]
    vocabulary_before = [dict(t) for t in state._tags]

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/src/fork", json={})
        assert resp.status == 200
        data = await resp.json()
    fork = state._slots[data["key"]]
    assert fork.tags == []

    # The fork's birth save carries the flag, so a fork restored after a restart
    # does not run the pass either.
    line = state.conversation_log.get_metadata(slot_history_key(fork))
    assert line.get("auto_tagged") is True

    # The person sends the fork its first message: the send path runs the pass
    # (chat_send.py), and the once-guard decides whether it does anything.
    await chat_auto_tag.maybe_auto_tag(state, fork)

    shown = [next((t["name"] for t in state._tags if t["id"] == tid), tid) for tid in fork.tags]
    assert fork.tags == [], (
        f"the fork's first message re-ran auto-tag and applied {shown!r}, a project tag "
        "the person had removed from the chat it was forked from"
    )
    assert state._tags == vocabulary_before
