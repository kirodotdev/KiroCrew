"""``POST /v1/crew/owner/cards/{card_id}/decision``.

The contract gateway's Bots raise no change card, so these cases answer a card nobody
raised; applying, undoing and dismissing a card a Bot raised are pinned by
``test_crew_api_owner_cards.py``.
"""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

_NOBODY_RAISED = {"card_id": "cc_" + "A" * 16}

CASES = [
    Case(
        "a card nobody raised is not found",
        OWNER,
        404,
        "not_found",
        json={"decision": "apply"},
        path=_NOBODY_RAISED,
    ),
    Case(
        "a decision the API does not know is refused",
        OWNER,
        400,
        "invalid_request",
        json={"decision": "maybe"},
        path=_NOBODY_RAISED,
    ),
    Case(
        "an app cannot answer a card",
        APP,
        403,
        "owner_only",
        json={"decision": "apply"},
        path=_NOBODY_RAISED,
    ),
]
