"""A finished channel reply never shows a control-tag line or a raw ``[OPTIONS:]`` trailer.

``<!-- keep-visible -->`` and its siblings are protocol for the dashboard, and the
prompt rules put them on the reply's final line, on either side of an
``[OPTIONS:]`` trailer. Every bridge reads the same four replies through the real
turn driver, and what reaches the platform client must hold the answer and the
choices, with no tag and no raw trailer.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_channel_empty_turn_notice import _BRIDGES, _Provider
from test_teams_renderer import _EditingClient as TeamsFake

from kiro_crew.acp.types_stop import STOP_REASON_END_TURN
from kiro_crew.messaging import TurnDriver
from kiro_crew.teams.renderer import TeamsRenderer
from kiro_crew.teams.transport import TEAMS_CAPABILITIES


def _teams(tmp_path: Path) -> tuple[Any, Callable[[], str]]:
    """Teams posts the choices as a card, so the screen reads the cards too."""
    client = TeamsFake()
    renderer = TeamsRenderer(
        client, "conv-1", "https://smba.trafficmanager.net/", TEAMS_CAPABILITIES
    )
    return renderer, lambda: "\n".join(
        client.sent + [text for _, text in client.updates] + [json.dumps(c) for c in client.cards]
    )


_SCREENS = {**_BRIDGES, "teams": _teams}

_CASES = {
    "tag-last": ("Report done.\n<!-- keep-visible -->", False),
    "options-then-tag": ("Pick one.\n[OPTIONS: Yes | No]\n<!-- keep-visible -->", True),
    "tag-then-options": ("Pick one.\n<!-- keep-visible -->\n[OPTIONS: Yes | No]", True),
    "plan-tag-last": ("Report done.\n<!-- plan_task_id:abc -->", False),
}


#: Telegram puts the choices on a keyboard this screen does not read, and WhatsApp's
#: reply drops them.
_CHOICES_OFF_SCREEN = frozenset({"telegram", "whatsapp"})


async def _screen(bridge: str, reply: str, tmp_path: Path) -> str:
    renderer, screen = _SCREENS[bridge](tmp_path)
    driver = TurnDriver(_Provider(STOP_REASON_END_TURN, text=reply), renderer, approval_mode="auto")
    try:
        await driver.run("x")
    finally:
        await renderer.close()
    return screen()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", sorted(_CASES))
@pytest.mark.parametrize("bridge", sorted(_SCREENS))
async def test_final_reply_drops_control_tags(bridge: str, case: str, tmp_path: Path) -> None:
    reply, has_options = _CASES[case]

    shown = await _screen(bridge, reply, tmp_path)

    assert "<!--" not in shown
    assert "[OPTIONS" not in shown
    assert reply.split("\n", 1)[0] in shown
    if has_options and bridge not in _CHOICES_OFF_SCREEN:
        assert "Yes" in shown and "No" in shown
