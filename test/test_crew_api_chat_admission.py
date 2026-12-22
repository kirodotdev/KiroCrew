"""What happens to an app's chat turn between its reservation and its dispatch:
the engine's check, the retention renewal, the audit row and a close by the owner.

The routes run on ``test_crew_api_chat_conversations``'s harness.
"""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest
from test_crew_api_chat_conversations import (  # noqa: F401 -- fixtures register by import
    BOT,
    PATH,
    WRITE,
    _as_grant,
    _base_grants,
    _hermetic_home,
    _open,
    _preview_on,
    _slot_of,
    _turn,
)
from test_crew_api_chat_conversations import client as _chat_client
from test_crew_api_chat_conversations import grants as _grants_fixture
from test_crew_api_grant_turn import GRANT, _contract_error

from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, Caller
from kiro_crew.testing.wait import await_until

client = _chat_client
grants = _grants_fixture


@pytest.mark.asyncio
async def test_an_engine_refused_chat_turn_does_not_renew_retention(client, monkeypatch) -> None:
    conversations = client.app[CONVERSATIONS_KEY]
    now = [conversations.clock()]
    monkeypatch.setattr(conversations, "clock", lambda: now[0])
    _r, opened = await _open(client, {"title": "Work"})
    response, first = await _turn(client, opened["id"])
    assert response.status == 200, first
    record = conversations.load(opened["id"], Caller(GRANT))
    response_path = client.app[responses.STORE_KEY]._path(first["id"])
    retained_at = response_path.stat().st_mtime_ns
    gate = responses._engine_refusal

    async def _refuse(*_args):
        return responses.Refusal(503, "instance_unavailable", "sign in first")

    monkeypatch.setattr(responses, "_engine_refusal", _refuse)
    now[0] += 60

    response, body = await _turn(client, opened["id"])

    _contract_error(response, body, 503, "instance_unavailable")
    assert conversations.load(opened["id"], Caller(GRANT))["updated_at"] == record["updated_at"]
    assert response_path.stat().st_mtime_ns == retained_at
    monkeypatch.setattr(responses, "_engine_refusal", gate)
    now[0] += 60
    response, body = await _turn(client, opened["id"])
    assert response.status == 200, body
    assert conversations.load(opened["id"], Caller(GRANT))["updated_at"] == int(now[0])
    assert response_path.stat().st_mtime_ns != retained_at


@pytest.mark.parametrize("hold", ["_engine_refusal", "_audit"])
@pytest.mark.asyncio
async def test_a_chat_the_owner_closes_during_admission_is_409_and_runs_nothing(
    client, monkeypatch, hold
) -> None:
    _r, opened = await _open(client, {"title": "Work"})
    slot = _slot_of(client, opened["id"])
    gate = getattr(responses, hold)

    async def _closed_meanwhile(*args):
        assert slot._turn_admission_reserved and slot.task is None
        await await_until(
            asyncio.ensure_future(chat_handlers.close_slot(client.state, slot, slot.key)),
            what="the owner's close during the app turn's admission",
        )
        assert client.state.get_slot(slot.key) is None
        return await gate(*args)

    monkeypatch.setattr(responses, hold, _closed_meanwhile)
    spawn = Mock(wraps=responses.spawn_guarded_turn)
    monkeypatch.setattr(responses, "spawn_guarded_turn", spawn)

    response, body = await _turn(client, opened["id"])

    _contract_error(response, body, 409, "chat_closed")
    spawn.assert_not_called()
    assert client.turn.entered == []
    assert not any(row["role"] == "user" for row in slot.messages)
    assert slot.task is None and not slot._turn_admission_reserved


@pytest.mark.asyncio
async def test_a_chat_with_a_working_directory_is_refused_and_opens_nothing(
    client, tmp_path
) -> None:
    before = set(client.state._slots)
    body = {"metadata": {}, "crew": {"chat": {"title": "Work"}, "workdir": str(tmp_path)}}

    response = await client.post(PATH, json=body, headers=_as_grant(scopes=WRITE))

    error = _contract_error(response, await response.json(), 400, "invalid_request")
    assert error["message"] == "crew.chat and crew.workdir cannot be asked for together"
    assert set(client.state._slots) == before
    assert client.app[CONVERSATIONS_KEY].listed(Caller(GRANT)) == []


@pytest.mark.asyncio
async def test_a_chat_turn_that_wants_its_answer_as_data_is_refused(client, monkeypatch) -> None:
    _r, opened = await _open(client, {"title": "Work"})
    slot = _slot_of(client, opened["id"])
    spawn = Mock(wraps=responses.spawn_guarded_turn)
    monkeypatch.setattr(responses, "spawn_guarded_turn", spawn)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    fmt = {"type": "json_schema", "name": "verdict", "schema": schema, "strict": True}

    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "hi", "conversation": opened["id"], "text": {"format": fmt}},
        headers=_as_grant(scopes=WRITE),
    )

    error = _contract_error(response, await response.json(), 400, "invalid_request")
    assert error["message"] == "text.format json_schema is not served in a chat an app opened"
    spawn.assert_not_called()
    assert not any(row["role"] == "user" for row in slot.messages)
    assert slot.task is None and not slot._turn_admission_reserved
