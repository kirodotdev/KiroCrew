"""`session_send`'s tool layer: what it forwards, and what it reports back.

Three delivery outcomes reach this layer from the API (`steered`, `started`,
neither), and a caller coordinating several sessions acts on the difference. A
steer that quietly fell back to the queue while the report says "queued" reads as
"the target was busy" — true, but not the thing that happened — so each outcome is
asserted on its own.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew.mcp_dashboard import TABLE
from kiro_crew.mcp_tools.dashboard_client import DashboardRequest, InMemoryDashboardClient
from kiro_crew.mcp_tools.table import Caller, ToolContext
from kiro_crew.validation import SESSION_SEND_SCHEMA, ValidationError, validate_tool_args


def _send(args: dict, resp: dict) -> tuple[str, DashboardRequest]:
    """One ``session_send`` frame; the reply text and the request the route got."""
    dash = InMemoryDashboardClient({"POST /api/session-control/send": resp})
    out = TABLE.call("session_send", args, ToolContext(dash, Caller.strict("dashboard:chat-1-100")))
    (request,) = dash.requests
    return out, request


class TestSteerForwarding:
    def test_steer_is_forwarded_to_the_api(self) -> None:
        _, sent = _send(
            {"target": "chat-2", "message": "stop that", "steer": True},
            {"ok": True, "target": "chat-2", "started": False, "steered": True},
        )
        assert sent.path == "/api/session-control/send"
        # ``receipt`` asks the gateway for this call's outgoing-card record, and
        # ``request_id`` lets it answer a resend from the first reply.
        request_id = sent.body.pop("request_id")
        assert sent.body.pop("request_attempt") == 0
        assert re.fullmatch(r"[0-9a-f]{32}", request_id)
        assert sent.body == {
            "target": "chat-2",
            "message": "stop that",
            "steer": True,
            "receipt": True,
        }
        assert sent.session_key == "dashboard:chat-1-100"

    def test_omitting_steer_forwards_false_rather_than_nothing(self) -> None:
        """The API defaults it too, but an explicit false keeps the wire payload
        one shape: a missing key and a false key must not be two cases downstream."""
        _, sent = _send(
            {"target": "chat-2", "message": "later is fine"},
            {"ok": True, "target": "chat-2", "started": False, "steered": False},
        )
        assert sent.body["steer"] is False


class TestOutcomeReports:
    def test_a_steered_delivery_says_it_cut_into_the_running_turn(self) -> None:
        out, _ = _send(
            {"target": "chat-2", "message": "stop that", "steer": True},
            {"ok": True, "target": "chat-2", "started": False, "steered": True},
        )
        assert "Steered" in out and "chat-2" in out
        assert "Queued" not in out

    def test_a_started_turn_is_reported_as_delivered(self) -> None:
        out, _ = _send(
            {"target": "chat-2", "message": "pick this up", "steer": True},
            {"ok": True, "target": "chat-2", "started": True, "steered": False},
        )
        assert "started a turn" in out

    def test_a_steer_that_fell_back_to_the_queue_says_so(self) -> None:
        """The caller asked for an interruption and did not get one, and nothing
        holds it for a tool boundary. Reporting a plain queue would leave it
        believing the target was interrupted."""
        out, _ = _send(
            {"target": "chat-2", "message": "stop that", "steer": True},
            {"ok": True, "target": "chat-2", "started": False, "steered": False},
        )
        assert "Queued" in out
        assert "Your steer could not go into the running turn, so it was queued instead." in out

    def test_a_held_steer_says_pending_steer(self) -> None:
        """The caller asked for an interruption that has not landed yet: say it is
        held for the next tool boundary, never that it was queued or delivered."""
        out, _ = _send(
            {"target": "chat-2", "message": "stop that", "steer": True},
            {
                "ok": True,
                "target": "chat-2",
                "started": False,
                "steered": False,
                "pending_steer": True,
                "steer_id": "abc",
                "steer_state": "pending-steer",
            },
        )
        assert "pending-steer" in out
        assert "Queued" not in out and "Steered" not in out

    def test_a_held_steer_reply_names_the_unconfirmed_ending(self) -> None:
        """A held steer can also end ``unconfirmed``: neither delivered nor queued.
        A reply that only says "do not re-send it" leaves the sender waiting on a
        steer that will never run."""
        out, _ = _send(
            {"target": "chat-2", "message": "stop that", "steer": True},
            {
                "ok": True,
                "target": "chat-2",
                "started": False,
                "steered": False,
                "pending_steer": True,
                "steer_id": "abc",
                "steer_state": "pending-steer",
            },
        )
        assert "Do not re-send it while it reads pending-steer, delivered or queued." in out
        assert "unconfirmed@<time>" in out
        assert "it may not have run and it is not queued" in out
        assert "session_read_message" in out
        assert "send it again if the target did not act on it" in out

    def test_a_re_sent_steer_still_on_its_way_is_reported_as_such(self) -> None:
        out, _ = _send(
            {"target": "chat-2", "message": "stop that", "steer": True},
            {
                "ok": True,
                "target": "chat-2",
                "started": False,
                "steered": False,
                "pending_steer": False,
                "steer_id": "abc",
                "steer_state": "steering",
            },
        )
        assert "Already on its way" in out and "Nothing was sent again" in out
        assert "Queued" not in out and "Delivered" not in out

    def test_a_plain_queued_delivery_does_not_mention_steering(self) -> None:
        out, _ = _send(
            {"target": "chat-2", "message": "after this turn"},
            {"ok": True, "target": "chat-2", "started": False, "steered": False},
        )
        assert "Queued" in out
        assert "steer" not in out.lower()

    def test_a_send_whose_fence_lift_was_not_saved_says_the_save_is_unconfirmed(self) -> None:
        out, _ = _send(
            {"target": "chat-2", "message": "continue"},
            {
                "ok": True,
                "target": "chat-2",
                "started": True,
                "steered": False,
                "fence_lift_unconfirmed": True,
            },
        )
        assert "started a turn" in out
        assert "fence lift save was not confirmed" in out
        assert "That alone is no reason to send again" in out

    def test_a_pending_steer_whose_fence_lift_was_not_saved_claims_no_delivery(self) -> None:
        out, _ = _send(
            {"target": "chat-2", "message": "continue", "steer": True},
            {
                "ok": True,
                "target": "chat-2",
                "steered": False,
                "pending_steer": True,
                "steer_id": "s-1",
                "fence_lift_unconfirmed": True,
            },
        )
        assert "pending-steer" in out
        assert "fence lift save was not confirmed" in out
        assert "Note: delivered" not in out and "do not send it again" not in out


class TestSchema:
    def test_a_non_boolean_steer_is_refused_at_the_schema(self) -> None:
        """The model supplies these arguments, so a string "true" is a real input
        shape. Coercing it would steer on a value the caller never meant as one."""
        with pytest.raises(ValidationError):
            validate_tool_args(
                {"target": "chat-2", "message": "hi", "steer": "true"}, SESSION_SEND_SCHEMA
            )

    def test_steer_defaults_to_false(self) -> None:
        cleaned = validate_tool_args({"target": "chat-2", "message": "hi"}, SESSION_SEND_SCHEMA)
        assert cleaned["steer"] is False
