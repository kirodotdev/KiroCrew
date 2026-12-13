"""``POST /v1/responses/{response_id}/cancel``.

The cases call it on a turn that had ended. A turn cancelled while it runs is in
``test/test_crew_api_response_cancel.py``: the one turn these cases can hold is a turn
that waits on a tool approval, and the stand-in engine does not hear a stop during
that wait. An app's cancel of a running turn is in
``test/test_crew_api_response_cancel_app.py``.
"""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, APP_WITH_BOTS, OWNER, Case


def _is_the_turn_that_ran(body: Any) -> None:
    assert body["status"] == "completed", body
    assert any(item.get("type") == "message" for item in body["output"]), body


CASES = [
    Case(
        "a turn that had ended answers its state unchanged",
        OWNER,
        200,
        path=lambda gateway: {"response_id": gateway.kept_response()},
        check=_is_the_turn_that_ran,
    ),
    Case(
        "a response nobody ran is not found",
        OWNER,
        404,
        "not_found",
        path={"response_id": "resp_" + "0" * 32},
    ),
    Case(
        "a turn an app's own grant ran, and that had ended, answers its state unchanged",
        APP_WITH_BOTS,
        200,
        path=lambda gateway: {"response_id": gateway.bot_app_kept_response()},
        check=_is_the_turn_that_ran,
    ),
    Case(
        "the owner's turn is not found to an app",
        APP,
        404,
        "not_found",
        path=lambda gateway: {"response_id": gateway.kept_response()},
    ),
]
