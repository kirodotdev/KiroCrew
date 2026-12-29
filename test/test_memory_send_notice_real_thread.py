"""The memory.send notice reaches a real bot's own chat (Ray's second live run, 12-06).

Nothing on the receiving side is faked: real bots with their own member ids and
shown names in ``config.json``, the receiver's chat opened through the real
``POST /api/members/{slug}/thread``, a real ``DashboardState``, and the real
``memory_send_notice.post``. The earlier tests replaced the binding lookup and the
slot lookup, so they could not see where the row went on a real gateway.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from chat_test_helpers import _make_state
from member_memory_helpers import forget_declared_stores, write_member_manifest

from kiro_crew.dashboard import memory_send_notice

pytestmark = pytest.mark.xdist_group("member_memory_api")

# Real bots carry a member id that is not their key, and a shown name.
RECEIVER, RECEIVER_ID, RECEIVER_NAME = "headless-crew", "headless-crew-4f2a9c", "Headless Crew"
SENDER, SENDER_ID, SENDER_NAME = "slack", "slack-8b2d83", "Slack Issues"


def _write_home(home) -> None:
    config = {"memory_stores": {"default": {}}, "agents": {}}
    bots = ((RECEIVER, RECEIVER_ID, RECEIVER_NAME), (SENDER, SENDER_ID, SENDER_NAME))
    for key, member_id, shown in bots:
        store = f"member-{member_id}"
        directory = home / "memory_stores" / store
        config["memory_stores"][store] = write_member_manifest(directory, member_id)
        config["agents"][key] = {
            "memory_store": store,
            "member_id": member_id,
            "display_name": shown,
        }
    (home / "config.json").write_text(json.dumps(config), encoding="utf-8")


@pytest.mark.asyncio
async def test_the_notice_lands_in_the_receivers_own_chat(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _write_home(tmp_path)
    forget_declared_stores(monkeypatch)
    memory_send_notice.reset()
    state = _make_state(tmp_path)
    # The thread-open route's own key and binding writer, as it binds a V2 bot.
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.handlers.members_thread import _bind_thread, _member_thread_slot
    from kiro_crew.members import DM_SLOT_MODE, member_slug

    cfg = KiroCrewConfig.load()
    slug = member_slug(RECEIVER, cfg)
    thread_key, store = _member_thread_slot(cfg, RECEIVER, slug)
    await asyncio.to_thread(_bind_thread, slug, RECEIVER, None, thread_key, store)
    state.get_or_create_slot(name=thread_key, agent=RECEIVER, mode=DM_SLOT_MODE)
    job = {"copied": 12, "existing": 0, "kept_own": 0, "deleted": 0, "failed": 0}
    told = await memory_send_notice.post(state, {"to": RECEIVER, "sender": SENDER}, job)
    assert told["outcome"] == "posted" and told["chat"] == thread_key, told
    slot = state.get_slot(thread_key)
    surfaces = [((m.get("meta") or {}).get("card") or {}).get("surface") for m in slot.messages]
    assert surfaces.count("received") == 1, surfaces
    memory_send_notice.reset()


@pytest.mark.asyncio
async def test_a_receiver_whose_chat_was_never_opened_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _write_home(tmp_path)
    forget_declared_stores(monkeypatch)
    memory_send_notice.reset()
    state = _make_state(tmp_path)
    job = {"copied": 12, "existing": 0, "kept_own": 0, "deleted": 0, "failed": 0}
    told = await memory_send_notice.post(state, {"to": RECEIVER, "sender": SENDER}, job)
    assert told == {"outcome": "no_bound_chat", "to": RECEIVER}
    memory_send_notice.reset()
