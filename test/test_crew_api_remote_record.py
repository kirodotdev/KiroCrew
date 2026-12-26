"""``GET /api/crew-api/remote-credential-record``: one boolean, for this machine's tool servers.

Served behind the real entry gate and token auth on both ports, with the real strict list.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import pytest_asyncio
import test_crew_api_app_credential as kit
import test_entry_gate
from test_entry_gate import _two_ports
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _session_token,
    clear_nonces,
)

from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry
from kiro_crew.dashboard.server import _MIXED_INTERNAL_API_PATHS, _STRICT_INTERNAL_API_PATHS
from kiro_crew.dashboard.server_runtime import mcp_routes
from kiro_crew.dashboard.token_auth import internal_path_matches, token_auth_middleware

audit, clock, store = kit.audit, kit.clock, kit.store

ROUTE = "/api/crew-api/remote-credential-record"
SECRET = "test-internal-secret"
OWNER = "owner"
DAY = 24 * 3600
INTERNAL = {"X-Internal-Secret": SECRET}


@pytest_asyncio.fixture(params=[True, False], ids=["local-only", "remote-access-on"])
async def gateway(request, monkeypatch, store, audit):
    """*local_only* off reads a strict path as one a browser may call too."""
    register = test_entry_gate.crew_api.register

    def _with_the_route(app) -> None:
        register(app)
        app.router.add_get(
            ROUTE,
            mcp_routes._deferred("crew_api_remote_record", "api_crew_api_remote_credential_record"),
        )

    monkeypatch.setattr(test_entry_gate.crew_api, "register", _with_the_route)
    auth = token_auth_middleware(
        internal_paths=_STRICT_INTERNAL_API_PATHS,
        mixed_internal_paths=_MIXED_INTERNAL_API_PATHS,
        internal_secret=SECRET,
        local_only=request.param,
    )
    async for served in _two_ports(monkeypatch, auth):
        yield served


async def _ask(gateway, *, at_entry: bool = False, headers=INTERNAL) -> tuple[int, dict]:
    resp = await gateway.send(ROUTE, entry=at_entry, headers=headers)
    return resp.status, json.loads(await resp.text())


def _made(store, **terms) -> tuple[dict, str, str]:
    return entry.create(
        store,
        entry.EntryTerms(
            client_name="Night runner",
            scopes=["responses:write"],
            bots=[],
            identities={},
            **{"kind": la.KIND_OWNER_REMOTE, "days": 1, **terms},
        ),
        caller=OWNER,
    )


def _grant_id(store) -> str:
    return next(iter(store._load()["grants"]))


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["active", "paused", "revoked", "expired"])
async def test_a_record_of_a_remote_credential_is_held_in_every_status(
    gateway, store, clock, status
) -> None:
    _made(store)
    grant_id = _grant_id(store)
    if status == "paused":
        store.update(grant_id, pause=True, bots=None, caller=OWNER)
    elif status == "revoked":
        assert store.revoke_grant(grant_id, caller=OWNER)
    elif status == "expired":
        clock.now += DAY + 1
        _made(store, kind=la.KIND_ENTRY)  # any later write, which drops what has ended
    assert grant_id in store._load()["grants"]
    assert await _ask(gateway) == (200, {"held": True})


@pytest.mark.asyncio
async def test_other_kinds_of_grant_and_no_record_are_a_no(gateway, store, clock) -> None:
    assert await _ask(gateway) == (200, {"held": False})
    _made(store, kind=la.KIND_ENTRY)
    kit._grant(store, clock)
    state = store._load()
    state["grants"]["grt_installed"] = {
        **next(iter(state["grants"].values())),
        "kind": la.KIND_INSTALLED,
    }
    store._path.write_text(json.dumps(state), encoding="utf-8")
    assert sorted(la._kind(g) for g in state["grants"].values()) == ["entry", "installed", "local"]
    assert await _ask(gateway) == (200, {"held": False})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    ["{", "[]", '{"requests": {}, "grants": []}', '{"requests": {}, "grants": {"g": "x"}}'],
)
async def test_a_record_that_cannot_be_read_is_an_error_and_never_a_no(
    gateway, store, text
) -> None:
    Path(store._path).parent.mkdir(parents=True, exist_ok=True)
    Path(store._path).write_text(text, encoding="utf-8")
    status, answer = await _ask(gateway)
    assert (status, answer["code"]) == (503, "record_unreadable")
    assert "held" not in answer


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["anonymous", "wrong secret", "app token", "owner", "remote"])
async def test_only_the_internal_secret_is_answered(gateway, store, who) -> None:
    """Remote included: its token is good on the entry port, where the path is not served."""
    _view, client_id, secret = _made(store)
    cookie = f"mc_token_{gateway.client.port}"
    issuer = f"http://127.0.0.1:{gateway.entry_port}"
    remote = entry.access_token(store, client_id, secret, issuer)[1]["access_token"]
    headers = {
        "anonymous": {},
        "wrong secret": {"X-Internal-Secret": "x"},
        "app token": {"Cookie": f"{cookie}={_session_token(OWNER, app='notes')}"},
        "owner": {"Authorization": f"Bearer {_session_token(OWNER)}"},
        "remote": {"Authorization": f"Bearer {remote}"},
    }[who]
    for at_entry in (False, True):
        status, answer = await _ask(gateway, at_entry=at_entry, headers=headers)
        refused = (400 if who == "wrong secret" else 404,) if at_entry else (401, 403)
        assert status in refused, (who, at_entry)
        assert "held" not in answer


@pytest.mark.asyncio
async def test_the_entry_port_refuses_even_the_secret(gateway, store) -> None:
    _made(store)
    status, answer = await _ask(gateway, at_entry=True)
    assert status == 400, "a header of this machine's own processes is refused there"
    assert "held" not in answer


def test_the_path_is_strictly_internal() -> None:
    assert internal_path_matches(ROUTE, _STRICT_INTERNAL_API_PATHS)
    assert not internal_path_matches(ROUTE, _MIXED_INTERNAL_API_PATHS)
