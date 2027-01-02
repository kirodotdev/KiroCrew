"""``GET /v1/crew/owner/questions/{question_id}``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _waits(body: Any) -> None:
    assert (body["kind"], body["state"]) == ("form", "pending"), body
    # What the server asked, as the dashboard's card shows it.
    assert body["message"] == "Really delete probe.txt?", body
    assert [field["name"] for field in body["fields"]] == ["confirm", "reason"], body


def _was_answered(body: Any) -> None:
    assert body["state"] == "answered", body
    # An ended question keeps no text and gives no answer back.
    assert not {"message", "fields", "content", "answers"} & set(body), body


CASES = [
    Case(
        "the owner reads a question that waits",
        OWNER,
        200,
        path=lambda gateway: {"question_id": gateway.pending_question()},
        check=_waits,
    ),
    Case(
        "the owner reads a question that was answered",
        OWNER,
        200,
        path=lambda gateway: {"question_id": gateway.answered_question()},
        check=_was_answered,
    ),
    Case(
        "a question nobody asked is not found",
        OWNER,
        404,
        "not_found",
        path={"question_id": "que_" + "0" * 32},
    ),
    Case("an app is refused on an Owner route", APP, 403, "owner_only"),
]
