"""The composer's announced ``/agent`` switch line is a session-switch notice, not a reply.

The main composer sends ``/agent <name>`` to the agent route with ``announce``; the
route writes the "Switched to agent" line and no user row. The picker's switch writes
the same line tagged ``session_switch`` (``system_notice_kinds``), so the
last-real-reply scans (Regenerate, Rewind, the sidebar preview, backfill) skip it. The
announced line must be skipped the same way: a Regenerate pressed after it must keep
the real reply above it as the variant, not the switch line.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from test_agent_slash_command import WORKER, _chat_with_worker, _post_switch, _run_command

from kiro_crew.agent_switch_command import switch_announcement
from kiro_crew.system_notice_kinds import is_system_notice

REPLY = "The task is complete."


def _switch_rows(slot) -> list[dict]:
    return [r for r in slot.messages if r.get("content") == switch_announcement(WORKER)]


async def _regenerate_variants(state, slot) -> list[str]:
    captured: list[list[dict]] = []

    async def _capture(*_a, **_k) -> None:
        captured.append(list(slot._pending_variants))

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_capture):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(f"/api/chat/slots/{slot.key}/regenerate")
            assert resp.status == 200, await resp.text()
            if slot.task is not None:
                await slot.task
    assert len(captured) == 1, "the regenerate turn never started"
    return [v.get("content") for v in captured[0]]


@pytest.mark.asyncio
async def test_a_regenerate_after_an_announced_switch_keeps_the_real_reply(tmp_path, monkeypatch):
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    assert sum(r["role"] == "assistant" and r["content"] == REPLY for r in slot.messages) == 1
    status, body = await _post_switch(
        state, {"agent": WORKER, "agent_kind": "template", "announce": True}
    )
    assert status == 200 and body["ok"], body
    rows = _switch_rows(slot)
    assert len(rows) == 1, "one switch line"
    variants = await _regenerate_variants(state, slot)
    assert variants.count(REPLY) == 1, f"the real reply is not kept as a variant: {variants}"
    assert variants.count(switch_announcement(WORKER)) == 0
    assert (
        sum(is_system_notice(r["role"], r.get("meta")) for r in rows) == 1
    ), "the announced switch line is read as the agent's own reply"
    # The live region speaks the line the reader's own command asked for.
    assert rows[0]["meta"].get("announced") is True


@pytest.mark.asyncio
async def test_the_pickers_switch_still_writes_one_boundary_row(tmp_path, monkeypatch):
    """Left alone: the picker (no ``announce``) writes one ``session_switch`` row."""
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    before = len(slot.messages)
    status, body = await _post_switch(state, {"agent": WORKER, "agent_kind": "template"})
    assert status == 200 and body["ok"], body
    added = slot.messages[before:]
    assert [(r["content"], r["meta"]["kind"]) for r in added] == [
        (switch_announcement(WORKER), "session_switch")
    ]
    assert "announced" not in added[0]["meta"]
    assert (await _regenerate_variants(state, slot)).count(REPLY) == 1


@pytest.mark.asyncio
async def test_the_in_turn_agent_command_reply_stays_a_command_reply(tmp_path, monkeypatch):
    """Left alone: the split pane's ``/agent`` answers its own user row with a command reply."""
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    slot.append("user", f"/agent {WORKER}")
    await _run_command(state, slot, f"/agent {WORKER}")
    rows = _switch_rows(slot)
    assert len(rows) == 1
    assert rows[0]["meta"].get("localCommand") is True
    assert not is_system_notice(rows[0]["role"], rows[0].get("meta"))
