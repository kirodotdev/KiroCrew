"""``GET /v1/crew/owner/decision-cards/{card_id}``."""

from __future__ import annotations

from e2e.crew_api_contract_spec import APP, OWNER, Case

CARD = {"card_id": "0" * 32}

CASES = [
    # The contract gateway runs with the decision_cards Feature Preview off. With it on:
    # ``crew_api_contract_decision_cards_on.py``.
    Case(
        "the owner is told that the preview is off", OWNER, 422, "capability_unavailable", path=CARD
    ),
    Case("an app is refused on an Owner route", APP, 403, "owner_only", path=CARD),
]
