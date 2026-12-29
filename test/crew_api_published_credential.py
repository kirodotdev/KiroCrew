"""For route tests that publish an app credential on the request by hand, as token auth
does for a verified one: no grant record holds it, so judging it again would refuse it.

Import :func:`published_credential_holds` into a test module and every request of that
module keeps its credential until it is answered. What the second judgement refuses is
``test_crew_api_open_request_scopes``, against a real grant record.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.dashboard import crew_api_auth


@pytest.fixture(autouse=True)
def published_credential_holds(_floor_monkeypatch) -> None:
    async def _still_good(*_args: Any, **_kwargs: Any) -> None:
        return None

    _floor_monkeypatch.setattr(crew_api_auth, "credential_refusal", _still_good)
