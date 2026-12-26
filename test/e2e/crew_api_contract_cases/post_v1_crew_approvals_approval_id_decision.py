"""``POST /v1/crew/approvals/{approval_id}/decision``: the embed credential's answer.

The approval waits on a turn the app with Bots runs in a conversation of its own. The
``embed`` caller is the embed page after the owner signed it in for that conversation
(``Gateway.sign_in_frame``). The embed page's own routes are in
``test/test_crew_api_embed.py``.
"""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, EMBED, OWNER, Case

# The approval the case raised, and the gateway it waits on, for the checks after.
_raised: dict[str, Any] = {}


def _signed_in_for_one_that_waits(gateway: Any) -> dict[str, str]:
    approval_id = gateway.app_pending_approval()
    gateway.sign_in_frame(approval_id)
    _raised.update(gateway=gateway, id=approval_id)
    return {"approval_id": approval_id}


def _signed_in_for_one_answered(gateway: Any) -> dict[str, str]:
    found = _signed_in_for_one_that_waits(gateway)
    gateway.settle()  # the owner denies it
    return found


def _signed_in_for_another_conversation(gateway: Any) -> dict[str, str]:
    _signed_in_for_one_that_waits(gateway)
    gateway.settle()
    # The owner's own turn's approval: of no conversation this credential is bound to.
    return {"approval_id": gateway.decided_approval()}


def _still_waits(_body: Any) -> None:
    assert _raised["gateway"].approval_state(_raised["id"]) == "pending"


def _is(state: str) -> Any:
    def check(body: Any) -> None:
        assert body["state"] == state and body["decided_at"] is not None, body
        assert body["decided_by"] == {"kind": "owner"}, body
        assert _raised["gateway"].answered_by(_raised["id"])["via"] == "embed"

    return check


CASES = [
    Case(
        "the embed page allows an approval its conversation waits on",
        EMBED,
        200,
        json={"decision": "allow"},
        path=_signed_in_for_one_that_waits,
        check=_is("allowed"),
    ),
    Case(
        "the embed page denies an approval its conversation waits on",
        EMBED,
        200,
        json={"decision": "deny"},
        path=_signed_in_for_one_that_waits,
        check=_is("denied"),
    ),
    Case(
        "an approval already answered is refused",
        EMBED,
        409,
        "approval_already_resolved",
        json={"decision": "allow"},
        path=_signed_in_for_one_answered,
    ),
    Case(
        "a decision the API does not know is refused",
        EMBED,
        400,
        "invalid_request",
        json={"decision": "allow_always"},
        path=_signed_in_for_one_that_waits,
        check=_still_waits,
    ),
    Case(
        "an approval of another conversation is not found",
        EMBED,
        404,
        "not_found",
        json={"decision": "allow"},
        path=_signed_in_for_another_conversation,
    ),
    Case(
        "an app cannot answer an approval that waits",
        APP,
        403,
        "approval_requires_first_party",
        json={"decision": "allow"},
        path=_signed_in_for_one_that_waits,
        check=_still_waits,
    ),
    Case(
        "the owner answers on the Owner route, not here",
        OWNER,
        403,
        "approval_requires_first_party",
        json={"decision": "allow"},
        path=_signed_in_for_one_that_waits,
        check=_still_waits,
    ),
]
