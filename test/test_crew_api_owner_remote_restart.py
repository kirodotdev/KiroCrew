"""The health and the restart of a Bot, with the owner's ``owner_remote`` credential.

``test_crew_api_owner_remote.py`` covers the credential itself and its other routes; its
helpers serve these two routes over the same seeded config.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import test_crew_api_app_credential as kit
import test_crew_api_owner_bot_config as bot_tests
from aiohttp import web
from guide_route_helpers import run_guide_app
from test_crew_api_owner_remote import (
    BOT,
    CREDENTIAL,
    NEW,
    TERMS,
    _as,
    _bots,
    _refusal,
    _take_over,
    _with,
)

from kiro_crew import members as members_mod
from kiro_crew.dashboard import (
    crew_api_idempotency,
    crew_api_owner_bot_config,
    crew_api_owner_bot_restart,
    crew_api_owner_remote,
)
from kiro_crew.dashboard import routes as routes_pkg

audit = kit.audit
bot = bot_tests.bot

#: The two routes of ``bots:restart``, each ``(method, suffix, answer)``: the Bot has no chat.
RESTARTS = [("GET", "/health", 200), ("POST", "/restart", 409)]


def _own(bot, method, name, suffix, credential=CREDENTIAL):
    """One route under a Bot, as the gateway registers it, as *credential* or the owner."""
    app = web.Application()
    routes_pkg.register_all(app)
    served = next(
        r.handler
        for r in app.router.routes()
        if r.method == method and r.resource is not None and r.resource.canonical == BOT + suffix
    )
    handler = served if credential is None else _as(credential, served)

    async def go(client):
        sent = await client.request(
            method, BOT.format(slug=name) + suffix, headers={"X-Test-Auth": "owner"}
        )
        return sent.status, await sent.json()

    return run_guide_app(go, bot["state"], extra_routes=[(method, BOT + suffix, handler)])


@pytest.mark.parametrize(("method", "suffix", "answer"), RESTARTS)
def test_it_watches_and_restarts_only_the_bots_it_made(
    bot, monkeypatch, method, suffix, answer
) -> None:
    foreign = (403, "insufficient_scope", "slug")
    rows = AsyncMock()
    monkeypatch.setattr(crew_api_owner_bot_config, "_audit_soon", rows)
    assert _refusal(_own(bot, method, bot["slug"], suffix)) == foreign
    (row,) = rows.await_args_list
    assert row.args[1:] == (f"crew_api.owner_bots.{suffix[1:]}", "denied", {"bot": bot["slug"]})
    made = _bots(bot, "PUT", NEW, TERMS)[1]
    other = _with(grant_id="grt_remote00000002")
    assert _refusal(_own(bot, method, made["slug"], suffix, other)) == foreign
    # Its own, also after a renewal, and the owner's both ways.
    for credential in (CREDENTIAL, _with(renewals=1), None):
        assert _own(bot, method, made["slug"], suffix, credential)[0] == answer
    assert _own(bot, method, bot["slug"], suffix, None)[0] == answer


@pytest.mark.parametrize("change", ["ended", "taken", "gone"])
def test_a_restart_asks_again_right_before_the_stop(bot, monkeypatch, change) -> None:
    """The change lands while the request waits, after the first check passed."""
    made = _bots(bot, "PUT", NEW, TERMS)[1]
    key = members_mod.DM_SLOT_KEY_PREFIX + made["slug"]
    bot["state"]._slots = {key: SimpleNamespace(key=key)}
    members_mod.write_dm_binding(made["slug"], member=NEW, slot_key=key)
    begun = AsyncMock(return_value=web.json_response({}))
    monkeypatch.setattr(crew_api_owner_bot_restart, "_restarted", begun)
    assert _own(bot, "POST", made["slug"], "/restart")[0] == 200
    begun.assert_awaited_once()
    begun.reset_mock()

    async def _meanwhile(request, _body, work, **_kwargs):
        if change == "ended":
            monkeypatch.setattr(crew_api_owner_remote, "stopped", lambda *_a: True)
        elif change == "taken":
            _take_over()
        else:
            cfg = bot_tests.KiroCrewConfig.load()
            del cfg.agents[NEW]
            cfg.save()
            bot_tests._invalidate_config_cache()
        return await work()

    monkeypatch.setattr(crew_api_idempotency, "run_once", _meanwhile)
    status, body = _own(bot, "POST", made["slug"], "/restart")
    wanted = {"ended": (401, "token_revoked"), "taken": (403, "insufficient_scope")}
    assert (status, body["error"]["code"]) == wanted.get(change, (404, "not_found"))
    begun.assert_not_awaited()
