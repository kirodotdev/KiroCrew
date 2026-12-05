"""``send_message`` must not read a lost gateway reply as "not sent".

The client sets ``transport_error`` when the request may already have reached the
gateway (most often its own read timeout while the route is still delivering). A
``Failed:`` answer then reads as undelivered, the model sends the same message
again, and the person receives it twice.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.messaging import send_message

_LOST = {"error": "timed out", "transport_error": True}


@pytest.mark.parametrize(
    "args",
    [
        {"text": "deploy done"},
        {"text": "deploy done", "channel": "C123"},
    ],
    ids=["bare", "slack-channel"],
)
def test_a_lost_reply_says_the_outcome_is_unknown(args: dict) -> None:
    with patch.object(mcp_core, "_post", return_value=dict(_LOST)):
        out = send_message("send_message", args)

    assert out.startswith("Error: timed out.")
    assert "outcome is unknown" in out
    assert "Do not send it again" in out
    assert "Failed:" not in out


def test_a_reply_without_the_transport_flag_keeps_the_failed_text() -> None:
    resp = {"error": "bad request"}
    with patch.object(mcp_core, "_post", return_value=resp):
        out = send_message("send_message", {"text": "hi"})

    assert out == f"Failed: {resp}"


def test_a_refused_channel_delivery_keeps_its_error_text() -> None:
    resp = {"error": "no such room", "code": "channel_delivery_failed"}
    with patch.object(mcp_core, "_post", return_value=resp):
        out = send_message("send_message", {"text": "hi"})

    assert out == "Error: no such room"
