"""The one HTTP sink for an owner action's answer keeps every error coded.

Five routes send what an owner action answered (``handlers.owner_action_answer``). The
error-code scan cannot read a passed-through body, so this pins the guarantee itself: an
answer at or above 400 always carries a machine-readable ``code``, the action's own when it
gave one.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.dashboard.handlers import owner_action_answer as sink


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (409, {"ok": False, "code": "not_this_app", "error": "x"}, "not_this_app"),
        (400, {"ok": False, "notice": "n"}, sink.ACTION_FAILED),
        (500, {"code": ""}, sink.ACTION_FAILED),
        (403, None, sink.ACTION_FAILED),
    ],
)
def test_an_error_answer_always_carries_a_code(status: int, body: object, code: str) -> None:
    resp = sink.action_response(status, body)
    sent = json.loads(resp.text)
    assert resp.status == status and resp.content_type == "application/json"
    assert sent["code"] == code
    if isinstance(body, dict):
        assert {k: v for k, v in sent.items() if k != "code"} == {
            k: v for k, v in body.items() if k != "code"
        }


def test_a_success_answer_is_sent_as_the_action_gave_it() -> None:
    body = {"ok": True, "job_id": "j1", "notice_params": {"user": "u"}}
    resp = sink.action_response(201, body)
    assert resp.status == 201 and json.loads(resp.text) == body
