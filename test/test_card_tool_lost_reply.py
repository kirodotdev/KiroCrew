# SPDX-License-Identifier: Apache-2.0
"""A tool that raises a change card and loses the gateway's reply says the outcome is unknown.

``mcp_core_parts.gateway._post`` sets ``transport_error`` when the request may have
reached the gateway before this client stopped waiting, most often its 30 s read
timeout while the route is still raising the card. The card then still lands in the
chat. Telling the agent "No card was shown; answer in words", or giving it a bare
error, makes it ask again, so the owner gets a second card for the same ask.

Every agent route that raises a card is covered: the Bot's own
``/api/member/self/propose`` (every ``kirocrew-mate`` card tool, read from
``mcp_mate._PROPOSALS``), the guide's ``propose_change`` and ``guide_start``, and
``request_server`` / ``propose_hook``.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from kiro_crew import mcp_core, mcp_guide, mcp_mate
from kiro_crew.mcp_tools import server_request

_LOST = {"error": "timed out", "transport_error": True}
_REFUSED = {"error": "that is not offered", "code": "invalid_request"}


def _mate(tool: str) -> Callable[[pytest.MonkeyPatch, dict], str]:
    def call(monkeypatch: pytest.MonkeyPatch, reply: dict) -> str:
        monkeypatch.setattr(mcp_mate, "_post", lambda *_a, **_k: dict(reply))
        monkeypatch.setattr(mcp_mate, "_strict_session_key", lambda: ("dashboard_chat-1", ""))
        # The reply text does not depend on the ask, so no tool needs valid arguments.
        return mcp_mate._call_tool_inner(tool, {})

    return call


def _guide(tool: str, args: dict) -> Callable[[pytest.MonkeyPatch, dict], str]:
    def call(monkeypatch: pytest.MonkeyPatch, reply: dict) -> str:
        monkeypatch.setattr(mcp_guide, "_post", lambda *_a, **_k: dict(reply))
        monkeypatch.setattr(mcp_guide, "_strict_session_key", lambda: ("dashboard:chat-1", ""))
        return mcp_guide._call_tool_inner(tool, dict(args))

    return call


def _core(tool: str, args: dict) -> Callable[[pytest.MonkeyPatch, dict], str]:
    def call(monkeypatch: pytest.MonkeyPatch, reply: dict) -> str:
        monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda r: ("dashboard:c", ""))
        monkeypatch.setattr(mcp_core, "_post", lambda *_a, **_k: dict(reply))
        return getattr(server_request, tool)(tool, dict(args))

    return call


_CARD_TOOLS: dict[str, Callable[[pytest.MonkeyPatch, dict], str]] = {
    **{tool: _mate(tool) for tool in mcp_mate._PROPOSALS},
    "propose_change": _guide("propose_change", {"kind": "setting.change", "params": {}}),
    "guide_start": _guide("guide_start", {"actions": [{"id": "ui.show"}]}),
    "request_server": _core("request_server", {"source": "gateway", "server": "github"}),
    "propose_hook": _core("propose_hook", {"name": "no-checkout", "does": "Stops checkout"}),
}


def test_the_mate_card_tools_are_read_from_a_non_empty_registry():
    # An empty registry would leave the mate half of this file testing nothing.
    assert mcp_mate._PROPOSALS


@pytest.mark.parametrize("tool", sorted(_CARD_TOOLS))
def test_a_lost_reply_says_the_outcome_is_unknown_and_to_check_before_asking_again(
    monkeypatch, tool
):
    text = _CARD_TOOLS[tool](monkeypatch, _LOST)
    assert text.startswith("Error: timed out. The outcome is unknown"), text
    assert "No card was shown" not in text, text
    assert "look at this chat" in text.lower() and "before you ask again" in text, text


@pytest.mark.parametrize("tool", sorted(_CARD_TOOLS))
def test_a_refusal_is_still_a_plain_refusal(monkeypatch, tool):
    text = _CARD_TOOLS[tool](monkeypatch, _REFUSED)
    assert text.startswith("Error: that is not offered"), text
    assert "outcome is unknown" not in text, text
