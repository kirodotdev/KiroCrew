"""The organization sign-in row of MCP Servers (KAS Enterprise-Managed Authorization).

The setup writes the Kiro-global ``mcp.json``'s ``identityProvider`` block; the row
reads the sign-in's presence from the MCP sign-in vault under the engine's own key;
a sign-in runs on an engine of its own and ends when the engine reports it signed
in or ends the attempt.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from handlers_mcp_coverage_helpers import _payload, _request

from kiro_crew import mcp_grant_kas
from kiro_crew.connections import mint as _mint
from kiro_crew.connections import mint_kas as _mint_kas
from kiro_crew.connections import mint_kas_idp as idp
from kiro_crew.dashboard.handlers import mcp as _mcp
from kiro_crew.dashboard.handlers import mcp_org_sign_in as handler
from kiro_crew.testing.wait import async_wait_until

_ISSUER = "https://idp.example.com/oauth2"
_CLIENT_ID = "placeholder-client"
_URL = "https://idp.example.com/oauth2/authorize?client_id=placeholder-client"


def _vault() -> Any:
    from kiro_crew.config.paths import data_home
    from kiro_crew.secrets import SecretVault

    return SecretVault(mcp_grant_kas.grant_store_root(data_home()))


def _write(document: dict[str, Any]) -> None:
    path = _mcp._global_mcp_json()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def _read() -> dict[str, Any]:
    return json.loads(_mcp._global_mcp_json().read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _fresh_row(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(mcp_grant_kas, "persistence_enabled", lambda: True)


def test_the_vault_key_is_the_engines():
    # Computed with node from KAS's IdentityProviderConnection.storageKey formula.
    assert mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID) == (
        "kiro.mcp.idp.5726b923f2ed74e39c08865ad8a32e62fc6f920df9ebaae9f3ff207a75086ac4.session"
    )


@pytest.mark.asyncio
async def test_setup_writes_the_block_and_keeps_the_servers():
    _write({"mcpServers": {"a": {"command": "x"}}})
    resp = await handler.api_mcp_org_sign_in_setup(
        _request({"issuer": f" {_ISSUER} ", "clientId": _CLIENT_ID, "name": "Example"})
    )
    assert resp.status == 200
    assert _read() == {
        "mcpServers": {"a": {"command": "x"}},
        "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID, "name": "Example"},
    }
    assert _payload(resp) == {
        "state": "signed_out",
        "issuer": _ISSUER,
        "host": "idp.example.com",
        "name": "Example",
        "clientId": _CLIENT_ID,
    }


@pytest.mark.asyncio
async def test_setup_keeps_the_issuers_other_fields_and_drops_them_for_a_new_issuer():
    override = {"tokenEndpoint": f"{_ISSUER}/token"}
    _write(
        {
            "mcpServers": {},
            "identityProvider": {"issuer": _ISSUER, "clientId": "old", "name": "Old", **override},
        }
    )

    await handler.api_mcp_org_sign_in_setup(
        _request({"issuer": _ISSUER, "clientId": _CLIENT_ID, "name": ""})
    )
    assert _read()["identityProvider"] == {"issuer": _ISSUER, "clientId": _CLIENT_ID, **override}

    other = "https://other-idp.example.com"
    await handler.api_mcp_org_sign_in_setup(_request({"issuer": other, "clientId": _CLIENT_ID}))
    assert _read()["identityProvider"] == {"issuer": other, "clientId": _CLIENT_ID}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"issuer": "http://idp.example.com", "clientId": "c"}, "issuer_invalid"),
        ({"issuer": "https://idp.example.com?x=1", "clientId": "c"}, "issuer_invalid"),
        ({"issuer": "https://u:p@idp.example.com", "clientId": "c"}, "issuer_invalid"),
        # What the sign-in's own endpoint approval refuses, setup refuses too.
        ({"issuer": "https://10.0.0.5", "clientId": "c"}, "issuer_invalid"),
        ({"issuer": "https://localhost/realms/x", "clientId": "c"}, "issuer_invalid"),
        ({"issuer": "https://idp.example.com:99999", "clientId": "c"}, "issuer_invalid"),
        ({"issuer": _ISSUER, "clientId": ""}, "client_id_invalid"),
        ({"issuer": _ISSUER, "clientId": "c", "name": 7}, "name_invalid"),
    ],
)
async def test_a_bad_setup_writes_nothing(body, code):
    _write({"mcpServers": {}})
    resp = await handler.api_mcp_org_sign_in_setup(_request(body))
    assert resp.status == 400 and _payload(resp)["code"] == code
    assert _read() == {"mcpServers": {}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("document", "state"),
    [
        ({"mcpServers": {}}, "not_configured"),
        ({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER}}, "invalid_config"),
        ({"mcpServers": {}, "identityProvider": "x"}, "invalid_config"),
    ],
)
async def test_the_row_says_what_is_configured(document, state):
    _write(document)
    resp = await handler.api_mcp_org_sign_in_status(_request(method="GET"))
    assert _payload(resp)["state"] == state


@pytest.mark.asyncio
async def test_the_row_is_unavailable_while_sign_in_saving_is_off(monkeypatch):
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    monkeypatch.setattr(mcp_grant_kas, "persistence_enabled", lambda: False)
    assert _payload(await handler.api_mcp_org_sign_in_status(_request()))["state"] == "unavailable"
    resp = await handler.api_mcp_org_sign_in_start(_request({}))
    assert resp.status == 409 and _payload(resp)["code"] == "org_sign_in_unavailable"


@pytest.mark.asyncio
async def test_a_saved_sign_in_reads_signed_in_and_sign_out_removes_it():
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, "{}")
    assert _payload(await handler.api_mcp_org_sign_in_status(_request()))["state"] == "signed_in"

    resp = await handler.api_mcp_org_sign_in_sign_out(_request({}))

    assert _payload(resp)["state"] == "signed_out"
    assert key not in _vault().list_names()


@pytest.mark.asyncio
async def test_start_needs_a_setup():
    _write({"mcpServers": {}})
    resp = await handler.api_mcp_org_sign_in_start(_request({}))
    assert resp.status == 409 and _payload(resp)["code"] == "org_not_configured"


class _FakeRuntime:
    def __init__(self, *, begins: bool = True) -> None:
        self.begins = begins
        self.holds = False
        self.link: str | None = None
        self.result: bool | None = None

    def begin_identity_provider_sign_in(self) -> bool:
        self.holds = self.begins
        return self.begins

    def identity_provider_sign_in_holds(self) -> bool:
        return self.holds

    def identity_provider_link(self) -> str | None:
        return self.link

    def identity_provider_result(self) -> bool | None:
        return self.result

    def answer(self, ok: bool) -> None:
        self.result, self.holds = ok, False


class _FakeProcess:
    def __init__(self, runtime: _FakeRuntime) -> None:
        self.runtime = runtime
        self.handle = None

    def is_process_alive(self) -> bool:  # pid-owner-ok: a test double
        return True


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    runtime = _FakeRuntime()
    process = _FakeProcess(runtime)
    disposed: list[dict[str, Any]] = []

    async def open_process(name, holdings, *, identity_provider=False):
        assert identity_provider, "no session, MCP kept on"
        holdings["client"] = process
        return process

    async def dispose(entry):
        disposed.append(dict(entry))
        entry.clear()

    monkeypatch.setattr(_mint, "write_serverless_mint_spec", lambda label: (label, "/x.json"))
    monkeypatch.setattr(_mint_kas, "open_process", open_process)
    monkeypatch.setattr(_mint, "_dispose_mint", dispose)
    monkeypatch.setattr(idp, "_POLL_SECONDS", 0)
    monkeypatch.setattr(idp, "oauth_url_contains_credential", lambda url, alias: False)
    approved: list[tuple[str, str, str]] = []

    async def approve(issuer, url, scope):
        approved.append((issuer, url, scope))
        return True

    monkeypatch.setattr(idp, "approve_identity_provider_endpoint", approve)
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    return SimpleNamespace(runtime=runtime, process=process, disposed=disposed, approved=approved)


async def _until(predicate) -> None:
    await async_wait_until(predicate)


@pytest.mark.asyncio
async def test_a_sign_in_shows_the_link_then_ends_signed_in(engine):
    engine.runtime.link = _URL

    first = _payload(await handler.api_mcp_org_sign_in_start(_request({})))
    assert first["state"] == "signing_in"
    await _until(lambda: idp.row_view().get("oauthUrl") == _URL)
    assert _payload(await handler.api_mcp_org_sign_in_status(_request()))["oauthUrl"] == _URL
    assert engine.approved == [(_ISSUER, _URL, idp.SPEC_LABEL)]

    engine.runtime.answer(True)
    await _until(lambda: idp.row_view()["state"] == "signed_in")
    assert [d.get("client") for d in engine.disposed if d.get("client")] == [engine.process]


@pytest.mark.asyncio
async def test_a_second_start_joins_the_running_sign_in(engine):
    await handler.api_mcp_org_sign_in_start(_request({}))
    token = idp._row["token"]
    await handler.api_mcp_org_sign_in_start(_request({}))
    assert idp._row["token"] == token
    await idp.cancel()


@pytest.mark.asyncio
async def test_a_sign_in_that_ends_before_its_link_fails_the_row(engine):
    await handler.api_mcp_org_sign_in_start(_request({}))
    await _until(lambda: engine.runtime.holds)
    engine.runtime.answer(False)
    await _until(lambda: idp.row_view()["state"] == "failed")
    assert idp.row_view()["reason"] == "mint_sign_in_ended"


@pytest.mark.asyncio
async def test_an_engine_that_refuses_the_sign_in_fails_the_row(engine):
    engine.runtime.begins = False
    await handler.api_mcp_org_sign_in_start(_request({}))
    await _until(lambda: idp.row_view()["state"] == "failed")
    body = _payload(await handler.api_mcp_org_sign_in_status(_request()))
    assert body["state"] == "signed_out" and body["reason"] == "sign_in_refused"


@pytest.mark.asyncio
async def test_an_attempt_the_engine_ends_unsigned_expires(engine):
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request({}))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    engine.runtime.answer(False)
    await _until(lambda: idp.row_view()["state"] == "expired")
