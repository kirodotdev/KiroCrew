"""``GET /v1/crew/owner/artifacts``: the whole library, in one answer."""

from __future__ import annotations

from typing import Any

from e2e.crew_api_contract_spec import APP, OWNER, Case


def _a_library(body: Any) -> None:
    assert isinstance(body["artifacts"], list), body
    assert isinstance(body["output_cap"], int), body


CASES = [
    Case("the owner reads the artifact library", OWNER, 200, check=_a_library),
    Case("an app is refused on an Owner route", APP, 403, "owner_only"),
]
