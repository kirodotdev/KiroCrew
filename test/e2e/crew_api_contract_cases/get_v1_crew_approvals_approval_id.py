"""``GET /v1/crew/approvals/{approval_id}``.

An app's read of the approval its own turn waits on is in
``test/test_crew_api_public_approvals_app.py``.
"""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, APP_WITH_BOTS, OWNER, Case


def _waits(body: Any) -> None:
    assert body["state"] == "pending" and body["decided_by"] is None, body
    assert body["answerable_by_you"] is True, body


def _was_allowed(body: Any) -> None:
    assert body["state"] == "allowed" and body["decided_at"] is not None, body
    # Who answered is the Owner route's to say.
    assert body["decided_by"] == {"kind": "owner"}, body
    assert body["answerable_by_you"] is False, body


CASES = [
    Case(
        "the owner reads an approval that waits",
        OWNER,
        200,
        path=lambda gateway: {"approval_id": gateway.pending_approval()},
        check=_waits,
    ),
    Case(
        "the owner reads an approval that was answered",
        OWNER,
        200,
        path=lambda gateway: {"approval_id": gateway.decided_approval()},
        check=_was_allowed,
    ),
    Case(
        "an approval nobody asked for is not found",
        OWNER,
        404,
        "not_found",
        path={"approval_id": "apr_" + "0" * 32},
    ),
    Case(
        "the approval the owner's turn waits on is not found to an app",
        APP,
        404,
        "not_found",
        path=lambda gateway: {"approval_id": gateway.pending_approval()},
    ),
    Case(
        "an app without conversations:read is refused",
        APP_WITH_BOTS,
        403,
        "insufficient_scope",
        path={"approval_id": "apr_" + "0" * 32},
    ),
]
