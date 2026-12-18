"""The webhook token is read from a bearer in any case and after any run of spaces.

``POST /api/hooks/agent`` and ``GET /api/hooks/agent/status`` read the bearer the way
the rest of the gateway does (``crew_api_auth.bearer_credential``): the scheme compares
case-insensitively and the credential is stripped. A bearer still wins over
``X-KiroCrew-Token``, and a wrong token is still refused and counted by the throttle.
"""

from __future__ import annotations

import pytest
from webhooks_api_helpers import wired_fixture  # noqa: F401
from webhooks_api_helpers import _payload, _req

from kiro_crew import webhooks
from kiro_crew.dashboard.handlers import hooks as H
from kiro_crew.dashboard.token_auth_paths import AGENT_HOOK_STATUS_PATH

pytestmark = pytest.mark.asyncio

KEY = "hook:review:pr-123"


@pytest.mark.parametrize("spelling", ["bearer {}", "BEARER {}", "Bearer  {}"])
async def test_a_bearer_in_any_spelling_authenticates_both_webhook_routes(wired, spelling):
    raw, _secret, entry = webhooks.token_store().create("Poller", require_signature=False)
    other_raw, _other_secret, _other = webhooks.token_store().create(
        "Deploy bot", require_signature=False
    )
    webhooks.run_store().record(
        outcome=webhooks.OUTCOME_COMPLETED, session_key=KEY, token_id=entry["id"]
    )
    auth = {"Authorization": spelling.format(raw)}

    posted = await H.api_hooks_agent(_req("POST", "/api/hooks/agent", {}, headers=auth))
    status = await H.api_hooks_agent_status(
        _req("GET", f"{AGENT_HOOK_STATUS_PATH}?sessionKey={KEY}", headers=auth)
    )
    both = _req("POST", "/api/hooks/agent", headers={**auth, "x-kirocrew-token": other_raw})

    # Past authentication, the empty body is the first thing refused.
    assert (posted.status, (await _payload(posted))["code"]) == (400, "message_required")
    assert (status.status, (await _payload(status))["outcome"]) == (200, "completed")
    assert H._verify_hook_token(both) == entry["id"]

    wrong = {"Authorization": spelling.format("kc_whk_wrong")}
    for _ in range(webhooks._AUTH_FAIL_LIMIT):
        refused = await H.api_hooks_agent(_req("POST", "/api/hooks/agent", {}, headers=wrong))
        assert refused.status == 401
    throttled = await H.api_hooks_agent(_req("POST", "/api/hooks/agent", {}, headers=auth))
    assert throttled.status == 429
