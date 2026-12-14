"""A fixed default patrol fires in a Slack thread and a Discord or Webex DM with the text
of the switch the gateway runs under now; a conductor's own message is sent as written.

The dashboard path is ``test_runtime_fabric_patrol_fire``. Here the loop is stored with
``AutoNudgeService.add`` under the text one switch armed it with and fired through the
real channel fire functions under the other, with the prompt read off the session.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from test_channel_wake_prompt_pictures import (  # noqa: F401 - fixtures register by import
    _PRINCIPAL,
    _clean_approval_state,
    _discord,
    _drop_live_config_snapshot,
    _slack_orchestrator,
    _SlackSession,
    _webex,
)
from webex_dispatch_helpers import _EMAIL

from kiro_crew import conductor_patrol, fabric_texts_on
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.slack import gateway as gw

pytestmark = pytest.mark.usefixtures("close_skills_loaders")

ON_TEXT = fabric_texts_on.ON_TEXTS["patrol_message"]
OFF_TEXT = conductor_patrol.PATROL_MESSAGE


@pytest.fixture(params=[False, True], ids=["fired-off", "fired-on"])
def fabric(request) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    return request.param


async def _stored(base, key: str, message: str, default_patrol: bool):
    """The loop as the gateway arms and stores it, read back from its file."""
    svc = AutoNudgeService(base_dir=base)
    try:
        await svc.add(
            slot_key=key,
            message=message,
            idle_secs=conductor_patrol.PATROL_INTERVAL_SECS,
            max_cycles=conductor_patrol.PATROL_MAX_CYCLES,
            watch=conductor_patrol.PATROL_WATCH,
            gate=True,
            default_patrol=default_patrol,
        )
    finally:
        svc.stop()
    reloaded = AutoNudgeService(base_dir=base)
    try:
        reloaded._load()
        loop = reloaded.get_by_slot(key)
    finally:
        reloaded.stop()
    assert loop is not None and loop.message == message
    return loop


async def _fire(path: str, tmp_path, monkeypatch, message: str, default_patrol: bool) -> str:
    """Fire one stored loop down *path*; the prompt its session was sent."""
    if path == "slack":
        monkeypatch.setattr(gw, "_persist_turn_row", AsyncMock())
        session = _SlackSession()
        orch = _slack_orchestrator(tmp_path, session)
        loop = await _stored(tmp_path / "store", "slack:111.222", message, default_patrol)
        assert await orch._fire_slack_nudge(loop) is True
    elif path == "discord":
        orch, dispatcher, session = _discord(tmp_path)
        key = dispatcher.current_session_key(_PRINCIPAL)
        loop = await _stored(tmp_path / "store", key, message, default_patrol)
        assert await orch._fire_discord_nudge(loop) is True
    else:
        orch, dispatcher, session = _webex(tmp_path)
        key = dispatcher.current_session_key(_EMAIL)
        loop = await _stored(tmp_path / "store", key, message, default_patrol)
        assert await orch._fire_webex_nudge(loop) is True
    assert loop.message == message  # the stored row is never rewritten
    [prompt] = session.prompts
    return prompt


PATHS = ["slack", "discord", "webex"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("armed", [OFF_TEXT, ON_TEXT], ids=["armed-off", "armed-on"])
async def test_a_fixed_patrol_fires_the_current_switchs_text(
    fabric, path, armed, tmp_path, monkeypatch
):
    prompt = await _fire(path, tmp_path, monkeypatch, armed, default_patrol=True)
    # Off, main's fire paths send the stored text, whichever run armed it.
    want = ON_TEXT if fabric else armed
    other = ({ON_TEXT, OFF_TEXT} - {want}).pop()
    assert want in prompt and other not in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    "message", ["check the PR", OFF_TEXT, ON_TEXT], ids=["custom", "main-text", "on-text"]
)
async def test_a_conductors_own_message_fires_as_written(
    fabric, path, message, tmp_path, monkeypatch
):
    prompt = await _fire(path, tmp_path, monkeypatch, message, default_patrol=False)
    assert message in prompt
    for text in {ON_TEXT, OFF_TEXT} - {message}:
        assert text not in prompt
