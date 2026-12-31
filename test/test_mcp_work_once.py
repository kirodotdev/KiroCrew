"""``mcp_work_once.post_once``: one request id per write, resent only while the reply is lost.

The gateway half (``session_control_replay.once`` on the work-ledger routes) and the
whole round trip are ``test_work_report_lost_reply.py``. These pin the client's own
decisions against a fake post: when it resends, what it reports, and the budget that
keeps a tool call inside the harness's MCP timeout.
"""

from __future__ import annotations

import urllib.error
from collections.abc import Callable
from typing import Any, Union

import pytest

from kiro_crew import mcp_core, mcp_work, mcp_work_once
from kiro_crew.acp.kas_settings_mcp import KIRO_CLI_MCP_TIMEOUT_MS
from kiro_crew.dashboard import session_control_replay as replay
from kiro_crew.dashboard.handlers.work_ledger_refusals import _validation_code
from kiro_crew.validation import (
    WORK_LEDGER_RECORD_SCHEMA,
    WORK_REPORT_SCHEMA,
    ValidationError,
    validate_tool_args,
)

_LOST = {"error": "<urlopen error timed out>", "transport_error": True}
_NO_DEADLINE = float("inf")

Answer = Union[dict[str, Any], Callable[[dict[str, Any]], dict[str, Any]]]


@pytest.fixture(autouse=True)
def _no_pause(_floor_monkeypatch):
    _floor_monkeypatch.setattr(mcp_work_once, "PAUSE_S", 0.0)


def _replay_of(payload: dict[str, Any], *, attempt: int = 0) -> Answer:
    """The gateway answering a resend from post *attempt*'s kept reply, *payload*."""
    return lambda body: {
        **payload,
        replay.REQUEST_ID_FIELD: body[replay.REQUEST_ID_FIELD],
        replay.REPLAY_FIELD: replay.REPLAY_REPLAYED,
        replay.REPLAY_ATTEMPT_FIELD: attempt,
    }


class _Gateway:
    """A fake post: answers in order, and records each body and wait it was handed."""

    def __init__(self, *answers: Answer) -> None:
        self.answers = list(answers)
        self.bodies: list[dict[str, Any]] = []
        self.waits: list[float] = []

    def __call__(self, body: dict[str, Any], wait: float) -> dict[str, Any]:
        self.bodies.append(body)
        self.waits.append(wait)
        answer = self.answers.pop(0)
        return answer(body) if callable(answer) else dict(answer)


def _send(gateway: _Gateway, deadline: float = _NO_DEADLINE) -> mcp_work_once.Sent:
    return mcp_work_once.post_once(gateway, {"status": "question"}, deadline)


def test_the_wire_names_are_the_gateways():
    """Spelled twice so the work server does not load aiohttp; pinned here."""
    assert mcp_work_once.REQUEST_ID_FIELD == replay.REQUEST_ID_FIELD
    assert mcp_work_once.ATTEMPT_FIELD == replay.ATTEMPT_FIELD
    assert mcp_work_once._REPLAY_FIELD == replay.REPLAY_FIELD
    assert mcp_work_once._REPLAYED == replay.REPLAY_REPLAYED
    assert mcp_work_once._REPLAY_ATTEMPT_FIELD == replay.REPLAY_ATTEMPT_FIELD
    assert mcp_work_once._REPLAY_UNKNOWN_CODES == {
        replay.OUTCOME_UNKNOWN_CODE,
        replay.REPLY_TOO_LARGE_CODE,
    }
    assert mcp_work_once._ROUTE_RAISED == replay._FIRST_ATTEMPT_FAILED["error"]


def test_a_whole_tool_call_stays_well_inside_the_harness_timeout():
    """The latest a post can end is the budget plus one first post's floor wait: the
    close of a verdict whose own resend used the whole budget."""
    worst = mcp_work_once.CALL_BUDGET_S + mcp_work_once.MIN_RESEND_S
    assert worst <= KIRO_CLI_MCP_TIMEOUT_MS / 1000 - 45
    assert mcp_work_once.POST_TIMEOUT_S == 30.0, "each post keeps the 30 s wait"


def test_an_answered_post_is_sent_once_under_a_fresh_id():
    gateway = _Gateway({"ok": True})
    assert _send(gateway) == mcp_work_once.Sent({"ok": True}, 1, False)
    (body,) = gateway.bodies
    assert body[replay.ATTEMPT_FIELD] == 0
    assert replay._REQUEST_ID_RE.fullmatch(body[replay.REQUEST_ID_FIELD])
    assert gateway.waits == [mcp_work_once.POST_TIMEOUT_S]


def test_a_lost_reply_is_resent_under_the_same_id_and_a_replay_is_no_double():
    gateway = _Gateway(_LOST, _replay_of({"ok": True}))
    sent = _send(gateway)
    assert (sent.tries, sent.resent_unprotected) == (2, False)
    assert sent.resp["ok"] is True
    assert len({body[replay.REQUEST_ID_FIELD] for body in gateway.bodies}) == 1
    assert [body[replay.ATTEMPT_FIELD] for body in gateway.bodies] == [0, 1]


def test_a_first_post_that_was_never_sent_is_sent_again():
    """A failure while connecting reached no gateway, so the write is safe to send again."""
    never_sent = mcp_core._transport_failure(
        urllib.error.URLError(FileNotFoundError(2, "no agent socket")), True
    )
    gateway = _Gateway(never_sent, {"ok": True})
    sent = _send(gateway)
    assert (sent.tries, sent.resp["ok"]) == (2, True)
    assert len({body[replay.REQUEST_ID_FIELD] for body in gateway.bodies}) == 1


def test_posts_that_were_all_never_sent_are_no_possible_double_or_unknown():
    never_sent = mcp_core._transport_failure(
        urllib.error.URLError(FileNotFoundError(2, "no agent socket")), True
    )
    sent = _send(_Gateway(never_sent, {"ok": True, replay.REPLAY_FIELD: replay.REPLAY_FIRST}))
    assert (sent.tries, sent.resent_unprotected) == (2, False)
    every = _send(_Gateway(*[never_sent] * mcp_work_once.MAX_ATTEMPTS))
    assert every.tries == mcp_work_once.MAX_ATTEMPTS
    assert "transport_error" not in every.resp


def test_a_replay_of_the_first_post_that_was_sent_is_no_double():
    never_sent = mcp_core._transport_failure(
        urllib.error.URLError(FileNotFoundError(2, "no agent socket")), True
    )
    sent = _send(_Gateway(never_sent, _LOST, _replay_of({"ok": True}, attempt=1)))
    assert (sent.tries, sent.resent_unprotected) == (3, False)


def test_a_resend_that_was_never_sent_keeps_the_first_posts_outcome_unknown():
    never_sent = mcp_core._transport_failure(
        urllib.error.URLError(FileNotFoundError(2, "no agent socket")), True
    )
    sent = _send(_Gateway(*[_LOST] + [never_sent] * (mcp_work_once.MAX_ATTEMPTS - 1)))
    assert sent.tries == mcp_work_once.MAX_ATTEMPTS
    assert sent.resp["transport_error"] is True


def test_a_resend_the_gateway_ran_again_is_reported_as_a_possible_double():
    """A restart between the posts loses the kept reply: the resend runs as new work."""
    sent = _send(_Gateway(_LOST, {"ok": True, replay.REPLAY_FIELD: replay.REPLAY_FIRST}))
    assert (sent.tries, sent.resent_unprotected) == (2, True)


def test_a_replay_of_a_later_post_is_a_possible_double():
    """When two replies were lost, a replay of the second says nothing about the first."""
    sent = _send(_Gateway(_LOST, _LOST, _replay_of({"ok": True}, attempt=1)))
    assert (sent.tries, sent.resent_unprotected) == (3, True)


def test_a_refusal_is_not_resent():
    refused = {"error": "item it_1 is accepted", "code": "item_closed"}
    sent = _send(_Gateway(refused))
    assert (sent.resp, sent.tries) == (refused, 1)


def test_a_refused_resend_keeps_the_first_posts_outcome_unknown():
    """A resend refused on its own terms says nothing about the first post."""
    sent = _send(_Gateway(_LOST, {"error": "not private", "code": "channel_session"}))
    assert sent.resp["transport_error"] is True
    assert sent.resp["code"] == "channel_session"


def test_a_replayed_refusal_is_the_first_posts_own_answer():
    refused = {"error": "item it_1 is accepted", "code": "item_closed"}
    sent = _send(_Gateway(_LOST, _replay_of(refused)))
    assert "transport_error" not in sent.resp
    assert sent.resp["code"] == "item_closed"


def test_a_replay_that_cannot_show_the_first_outcome_stays_unknown():
    unknown = {"error": "first attempt failed", "code": replay.OUTCOME_UNKNOWN_CODE}
    sent = _send(_Gateway(_LOST, _replay_of(unknown)))
    assert sent.resp["transport_error"] is True


def test_every_reply_lost_stops_after_the_attempt_cap():
    gateway = _Gateway(*[_LOST] * mcp_work_once.MAX_ATTEMPTS)
    sent = _send(gateway)
    assert sent.tries == mcp_work_once.MAX_ATTEMPTS
    assert sent.resp["transport_error"] is True
    assert gateway.answers == []


def test_a_gateway_without_the_replay_gets_the_write_without_an_id():
    """An older gateway refuses the id as an unknown key before doing anything."""
    unknown = {
        "error": "request_id: unknown field for tool 'work_report'; accepted fields: status",
        "code": "invalid_value",
    }
    gateway = _Gateway(unknown, {"ok": True})
    sent = _send(gateway)
    assert sent == mcp_work_once.Sent({"ok": True}, 1, False)
    assert gateway.bodies[1] == {"status": "question"}


@pytest.mark.parametrize(
    "schema, write",
    [
        (WORK_REPORT_SCHEMA, {"status": "progress", "summary": "s"}),
        (WORK_LEDGER_RECORD_SCHEMA, {"action": "decide", "item_id": "it_1", "decision": "d"}),
    ],
)
def test_the_older_refusal_is_read_off_the_routes_own_validator(schema, write):
    """The shape ``_predates_replay`` matches is what the route answers an unknown key."""
    body = {**write, mcp_work_once.REQUEST_ID_FIELD: "a" * 32}
    with pytest.raises(ValidationError) as refused:
        validate_tool_args(body, schema)
    resp = {"error": str(refused.value), "code": _validation_code(refused.value)}
    assert mcp_work_once._predates_replay(resp), resp


def test_another_unknown_field_refusal_is_the_writes_own():
    refused = {"error": "verdict: unknown field for tool 'work_report'", "code": "invalid_value"}
    gateway = _Gateway(refused)
    assert _send(gateway).resp == refused
    assert len(gateway.bodies) == 1


def test_no_resend_once_the_call_budget_is_spent():
    """A write's first post still goes out, with the floor wait; its lost reply is not resent."""
    gateway = _Gateway(_LOST)
    assert _send(gateway, float("-inf")).tries == 1
    assert gateway.waits == [mcp_work_once.MIN_RESEND_S]


def test_a_close_with_a_verdict_sends_each_write_under_its_own_id(monkeypatch):
    """Two writes, two ids: a resend of the close is never answered from the verdict."""
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "chat-x")
    bodies: list[dict[str, Any]] = []

    def _post(path: str, body: dict | None = None, **k: Any) -> dict:
        bodies.append(dict(body or {}))
        item = {"item_id": "it_00000002", "state": "accepted", "verdict": "pass"}
        return {"ok": True, "action": (body or {}).get("action"), "item": item}

    monkeypatch.setattr(mcp_work, "_post", _post)
    out = mcp_work._call_tool_inner(
        "work_ledger_record",
        {"action": "close", "item_id": "it_00000002", "state": "accepted", "verdict": "pass"},
    )
    assert out == "Recorded close. item=it_00000002 state=accepted verdict=pass"
    assert [body["action"] for body in bodies] == ["verdict", "close"]
    assert len({body[replay.REQUEST_ID_FIELD] for body in bodies}) == 2


def test_a_refused_close_keeps_the_warning_that_its_verdict_may_be_doubled(monkeypatch):
    """The verdict's resend ran as a new write, then the close was refused."""
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "chat-x")
    verdict = {"ok": True, "action": "verdict", "item": {"item_id": "it_00000002"}}
    refused = {"error": "item 'it_00000002' is accepted", "code": "item_closed"}
    answers = [_LOST, {**verdict, replay.REPLAY_FIELD: replay.REPLAY_FIRST}, refused]
    monkeypatch.setattr(mcp_work, "_post", lambda *a, **k: dict(answers.pop(0)))
    out = mcp_work._call_tool_inner(
        "work_ledger_record",
        {"action": "close", "item_id": "it_00000002", "state": "accepted", "verdict": "pass"},
    )
    assert out.startswith("Error: the verdict was recorded but the item was not closed:"), out
    assert out.endswith("may be recorded twice."), out


def test_a_possible_double_is_said_on_the_tools_reply(monkeypatch):
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "chat-x")
    answers = [_LOST, {"ok": True, "status": "question", "item_id": "it_00000001"}]
    monkeypatch.setattr(mcp_work, "_post", lambda *a, **k: dict(answers.pop(0)))
    out = mcp_work._call_tool_inner("work_report", {"status": "question", "summary": "s"})
    assert out.startswith("Recorded. status=question item=it_00000001\nWarning:"), out
    assert "may be recorded twice" in out
