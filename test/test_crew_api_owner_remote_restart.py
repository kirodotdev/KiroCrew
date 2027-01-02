"""The health and the restart of a Bot, with the owner's ``owner_remote`` credential, and what
the owner may not give back to it while its end is not stored.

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
    GRANTS,
    NEW,
    OWNER,
    TERMS,
    _as,
    _bots,
    _made,
    _refusal,
    _renew,
    _send,
    _take_over,
    _with,
    gateway,
)
from token_auth_helpers import _session_token

from kiro_crew import members as members_mod
from kiro_crew.dashboard import (
    crew_api_idempotency,
    crew_api_owner_bot_config,
    crew_api_owner_bot_restart,
    crew_api_owner_remote,
    remote_woken,
)
from kiro_crew.dashboard import routes as routes_pkg

audit, clock, store = kit.audit, kit.clock, kit.store
served_gateway = gateway  # the fixture, by the name that the tests here ask for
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
    rows = AsyncMock()
    monkeypatch.setattr(crew_api_owner_bot_config, "_audit_soon", rows)
    status, body = _own(bot, "POST", made["slug"], "/restart")
    wanted = {"ended": (401, "token_revoked"), "taken": (403, "insufficient_scope")}
    assert (status, body["error"]["code"]) == wanted.get(change, (404, "not_found"))
    begun.assert_not_awaited()
    # A refusal for the credential's sake is in the security log, with its reason.
    reasons = {"ended": ["token-revoked"], "taken": ["not-made-by-this-credential"]}
    assert [row.kwargs["error"] for row in rows.await_args_list] == reasons.get(change, [])
    assert all(row.args[2] == "denied" for row in rows.await_args_list)


@pytest.mark.asyncio
async def test_a_credential_is_not_given_back_while_its_end_cannot_be_stored(
    served_gateway, monkeypatch
) -> None:
    """A Bot it woke still has to stop, and after that nothing else would say so."""
    at = served_gateway
    made = (await _made(at))["grant"]
    path = f"{GRANTS}/{made['id']}"
    owner = {"token": _session_token(OWNER), "at_entry": False}
    typed = {"headers": {"Content-Type": "application/json"}}
    full = [True]

    def keep_end(grant: str, _seen: dict | None = None) -> None:
        assert grant == made["id"]
        if full:
            raise OSError("disk full")

    monkeypatch.setattr(remote_woken, "keep_end", keep_end)
    await _send(at, "PATCH", path, data='{"status": "paused"}', **owner, **typed)
    assert (await _renew(at, made["id"])).status == 503
    resume = await _send(at, "POST", f"{path}/resume", data="{}", **owner, **typed)
    assert resume.status == 503
    (row,) = (await (await _send(at, "GET", GRANTS, **owner)).json())["data"]
    assert (row["status"], row["expires_at"]) == ("paused", made["expires_at"])
    full.clear()
    resume = await _send(at, "POST", f"{path}/resume", data="{}", **owner, **typed)
    assert (resume.status, (await resume.json())["status"]) == (200, "active")
    assert (await _renew(at, made["id"])).status == 200
