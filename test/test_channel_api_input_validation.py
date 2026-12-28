"""The input contract the dashboard Channels write API enforces."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web

from kiro_crew.channel import ChannelManager
from kiro_crew.dashboard.handlers_channel import (
    api_channel_approve_agent,
    api_channel_clear_context,
    api_channel_create,
    api_channel_post,
)


def _request(manager: ChannelManager, body: object, **match_info: str) -> MagicMock:
    request = MagicMock()
    request.get = {}.get  # no claims: a caller with no app claim
    request.app = {
        "state": SimpleNamespace(channel_manager=manager, sessions=MagicMock(reset=AsyncMock()))
    }
    request.match_info = match_info
    request.json = AsyncMock(return_value=body)
    return request


async def _invoke(handler, request) -> web.StreamResponse:
    """Return HTTP exceptions as responses, matching aiohttp middleware."""
    try:
        return await handler(request)
    except web.HTTPException as exc:
        return exc


@pytest.fixture
def manager(tmp_path) -> ChannelManager:
    return ChannelManager(channels_dir=str(tmp_path / "channels"))


@pytest.mark.asyncio
async def test_create_rejects_non_object_json(manager):
    response = await _invoke(api_channel_create, _request(manager, ["not", "an", "object"]))

    assert response.status == 400
    assert json.loads(response.text)["code"] == "body_not_object"
    assert manager.count == 0


@pytest.mark.asyncio
async def test_create_validates_agent_objects_before_mutating(manager):
    response = await _invoke(
        api_channel_create,
        _request(manager, {"topic": "incident", "agents": ["not-an-agent-object"]}),
    )

    assert response.status == 400
    assert json.loads(response.text)["code"] == "channel_agent_type_invalid"
    assert manager.count == 0


@pytest.mark.asyncio
async def test_create_rejects_non_string_topic_before_mutating(manager):
    response = await _invoke(
        api_channel_create,
        _request(manager, {"topic": ["not", "a", "string"]}),
    )

    assert response.status == 400
    assert manager.count == 0


@pytest.mark.asyncio
async def test_create_rejects_invalid_agent_policy_before_mutating(manager):
    response = await _invoke(
        api_channel_create,
        _request(
            manager,
            {
                "topic": "incident",
                "agents": [{"role": "Responder", "approval": "invalid-policy"}],
            },
        ),
    )

    assert response.status == 400
    assert manager.count == 0


@pytest.mark.asyncio
async def test_shared_channel_body_rejects_non_object_json(manager):
    channel = manager.create("incident")
    response = await _invoke(
        api_channel_post,
        _request(manager, None, id=channel.id),
    )

    assert response.status == 400


@pytest.mark.asyncio
async def test_approval_rejects_non_object_json(manager):
    channel = manager.create("incident")
    agent = channel.add_agent(role="Orchestrator", is_orchestrator=True)
    response = await _invoke(
        api_channel_approve_agent,
        _request(manager, "approved", id=channel.id, aid=agent.id),
    )

    assert response.status == 400


@pytest.mark.asyncio
async def test_clear_context_rejects_non_object_json(manager):
    channel = manager.create("incident")
    response = await _invoke(
        api_channel_clear_context,
        _request(manager, 42, id=channel.id),
    )

    assert response.status == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_id", [["a1"], {"id": "a1"}, 5], ids=repr)
async def test_clear_context_refuses_an_agent_id_that_is_not_a_string(manager, agent_id):
    channel = manager.create("incident")
    response = await _invoke(
        api_channel_clear_context,
        _request(manager, {"scope": "agent", "agent_id": agent_id}, id=channel.id),
    )

    assert response.status == 400
    assert json.loads(response.text)["code"] == "invalid_field_type"


def _non_json_request(manager: ChannelManager, body: object, **match_info: str) -> MagicMock:
    """A request whose JSON body is declared ``text/plain``."""
    request = _request(manager, body, **match_info)
    request.can_read_body = True
    request.content_type = "text/plain"
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler,match_info",
    [
        (api_channel_create, {}),
        (api_channel_post, {"id": "c1"}),
        (api_channel_approve_agent, {"id": "c1", "aid": "a1"}),
        (api_channel_clear_context, {"id": "c1"}),
    ],
)
async def test_a_non_json_media_type_is_refused_415(manager, handler, match_info):
    """``_json_object`` reads through ``read_bounded_json``."""
    if match_info:
        channel = manager.create(topic="incident")
        assert channel is not None
        match_info = {**match_info, "id": channel.id}
        if "aid" in match_info:
            agent = channel.add_agent(role="Orchestrator", is_orchestrator=True)
            match_info["aid"] = agent.id
    request = _non_json_request(manager, {"topic": "x", "text": "hi"}, **match_info)
    response = await _invoke(handler, request)

    assert response.status == 415
    assert json.loads(response.text)["code"] == "unsupported_media_type"
    request.json.assert_not_called()
