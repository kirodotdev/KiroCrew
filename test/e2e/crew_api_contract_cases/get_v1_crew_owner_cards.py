"""``GET /v1/crew/owner/cards``.

The contract gateway's Bots raise no change card, so the owner's list holds none; the
cards a Bot raises and their answers are pinned by ``test_crew_api_owner_cards.py``.
"""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_list(body: Any) -> None:
    assert isinstance(body["cards"], list), body


CASES = [
    Case("the owner lists the change cards", OWNER, 200, check=_a_list),
    Case("an app is refused on an Owner route", APP, 403, "owner_only"),
]
