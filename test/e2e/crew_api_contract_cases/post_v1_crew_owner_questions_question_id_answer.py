"""``POST /v1/crew/owner/questions/{question_id}/answer``."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case

_ACCEPT = {"action": "accept", "content": {"confirm": True}}

# The question a refused case raised, and the gateway it waits on: the check after the
# refusal reads its state again.
_raised: dict[str, Any] = {}


def _one_that_waits(gateway: Any) -> dict[str, str]:
    _raised.update(gateway=gateway, id=gateway.pending_question())
    return {"question_id": _raised["id"]}


def _still_waits(_body: Any) -> None:
    assert _raised["gateway"].question(_raised["id"])["state"] == "pending"


def _is(state: str) -> Any:
    def check(body: Any) -> None:
        assert body["state"] == state and body["id"] == _raised["id"], body

    return check


CASES = [
    Case(
        "the owner answers a form that waits",
        OWNER,
        200,
        json=_ACCEPT,
        path=_one_that_waits,
        check=_is("answered"),
    ),
    Case(
        "the owner declines a form that waits",
        OWNER,
        200,
        json={"action": "decline"},
        path=_one_that_waits,
        check=_is("declined"),
    ),
    Case(
        "a form without its required field stays waiting",
        OWNER,
        400,
        "invalid_answer",
        json={"action": "accept", "content": {}},
        path=_one_that_waits,
        check=_still_waits,
    ),
    Case(
        "an action the API does not know is refused",
        OWNER,
        400,
        "invalid_request",
        json={"action": "maybe"},
        path=_one_that_waits,
        check=_still_waits,
    ),
    Case(
        "a question already answered is refused",
        OWNER,
        409,
        "question_already_resolved",
        json=_ACCEPT,
        path=lambda gateway: {"question_id": gateway.answered_question()},
    ),
    Case(
        "a question nobody asked is not found",
        OWNER,
        404,
        "not_found",
        json=_ACCEPT,
        path={"question_id": "que_" + "0" * 32},
    ),
    Case(
        "an app cannot answer a question that waits",
        APP,
        403,
        "owner_only",
        json=_ACCEPT,
        path=_one_that_waits,
        check=_still_waits,
    ),
]
