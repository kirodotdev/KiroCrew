"""The organization sign-in row of MCP Servers (KAS Enterprise-Managed Authorization).

The setup writes the Kiro-global ``mcp.json``'s ``identityProvider`` block; the row
reads the sign-in's presence from the MCP sign-in vault under the engine's own key;
a sign-in runs on an engine of its own and ends when the engine reports it signed
in or ends the attempt.
"""

from __future__ import annotations

import asyncio
import json
import threading
import types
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
from kiro_crew.testing.wait import async_wait_until, finished

_ISSUER = "https://idp.example.com/oauth2"
_CLIENT_ID = "placeholder-client"
_URL = "https://idp.example.com/oauth2/authorize?client_id=placeholder-client"
#: A saved sign-in as the engine stores it (placeholder token text).
_SESSION = json.dumps(
    {"issuer": _ISSUER, "clientId": _CLIENT_ID, "idToken": "placeholder", "signInId": "s1"}
)
#: What the row sends with a start or a sign-out: the organization it showed.
_ORG = {"issuer": _ISSUER, "clientId": _CLIENT_ID}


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
        _request(
            {
                "issuer": _ISSUER,
                "clientId": _CLIENT_ID,
                "name": "",
                "was": {"issuer": _ISSUER, "clientId": "old"},
            }
        )
    )
    assert _read()["identityProvider"] == {"issuer": _ISSUER, "clientId": _CLIENT_ID, **override}

    other = "https://other-idp.example.com"
    await handler.api_mcp_org_sign_in_setup(
        _request({"issuer": other, "clientId": _CLIENT_ID, "was": dict(_ORG)})
    )
    assert _read()["identityProvider"] == {"issuer": other, "clientId": _CLIENT_ID}


@pytest.mark.asyncio
async def test_a_setup_that_sends_no_name_keeps_the_stored_one_whole():
    # The form sends the name only when it was edited, so changing the client ID
    # in one tab cannot put back a name another tab renamed, or cut one past 200.
    stored = "N" * 300
    _write(
        {
            "mcpServers": {},
            "identityProvider": {"issuer": _ISSUER, "clientId": "old", "name": stored},
        }
    )

    await handler.api_mcp_org_sign_in_setup(
        _request(
            {
                "issuer": _ISSUER,
                "clientId": _CLIENT_ID,
                "was": {"issuer": _ISSUER, "clientId": "old"},
            }
        )
    )
    assert _read()["identityProvider"] == {
        "issuer": _ISSUER,
        "clientId": _CLIENT_ID,
        "name": stored,
    }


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
        # Discovery reads the issuer's metadata on 443 only, so no sign-in could use it.
        ({"issuer": "https://idp.example.com:8443/realms/x", "clientId": "c"}, "issuer_invalid"),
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
        # A hand-edited issuer urlsplit cannot parse reads as a setup to fix, not a 500.
        (
            {"mcpServers": {}, "identityProvider": {"issuer": "https://[::1", "clientId": "c"}},
            "invalid_config",
        ),
        (
            {
                "mcpServers": {},
                "identityProvider": {"issuer": "https://idp.example.com:8443", "clientId": "c"},
            },
            "invalid_config",
        ),
        # Longer than setup accepts: the row's actions could not send it back.
        (
            {"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": "c" * 201}},
            "invalid_config",
        ),
        (
            {
                "mcpServers": {},
                "identityProvider": {"issuer": "https://idp.example.com:443/o", "clientId": "c"},
            },
            "signed_out",
        ),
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
    resp = await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    assert resp.status == 409 and _payload(resp)["code"] == "org_sign_in_unavailable"


@pytest.mark.asyncio
async def test_a_saved_sign_in_reads_signed_in_and_sign_out_removes_it():
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, _SESSION)
    assert _payload(await handler.api_mcp_org_sign_in_status(_request()))["state"] == "signed_in"

    resp = await handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG)))

    assert _payload(resp)["state"] == "signed_out"
    assert key not in _vault().list_names()


@pytest.mark.asyncio
async def test_setup_for_another_organization_forgets_the_old_ones_sign_in():
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, _SESSION)

    # A new name for the same organization keeps its sign-in.
    renamed = await handler.api_mcp_org_sign_in_setup(
        _request({**_ORG, "name": "Example", "was": dict(_ORG)})
    )
    assert renamed.status == 200 and key in _vault().list_names()

    other = "https://other-idp.example.com"
    resp = await handler.api_mcp_org_sign_in_setup(
        _request({"issuer": other, "clientId": _CLIENT_ID, "was": dict(_ORG)})
    )

    assert resp.status == 200
    assert key not in _vault().list_names()


@pytest.mark.asyncio
async def test_a_switch_whose_old_sign_in_cannot_be_removed_is_refused(monkeypatch):
    """The vault reads but does not take writes: the old organization's sign-in
    cannot go, so the switch writes nothing and says why, never 200."""
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, _SESSION)
    from kiro_crew.acp import kas_secret_storage

    def change_sync(self, decide):
        raise OSError("store not writable")

    monkeypatch.setattr(kas_secret_storage.McpGrantStore, "change_sync", change_sync)
    resp = await handler.api_mcp_org_sign_in_setup(
        _request(
            {"issuer": "https://other-idp.example.com", "clientId": _CLIENT_ID, "was": dict(_ORG)}
        )
    )

    assert resp.status == 503 and _payload(resp)["code"] == "org_previous_sign_in_kept"
    assert _read()["identityProvider"]["issuer"] == _ISSUER
    assert key in _vault().list_names()


def test_a_sign_out_whose_vault_write_fails_changes_nothing(monkeypatch):
    """The marker and the delete are one vault write: when it fails the sign-in is
    still saved, its row still reads signed in, and no marker stops its renewal."""
    from kiro_crew.acp import kas_secret_storage

    config = {"issuer": _ISSUER, "clientId": _CLIENT_ID}
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    marker = mcp_grant_kas.kas_idp_signed_out_marker_name(key)
    _vault().set_sync(key, _SESSION)

    def fail(self, decide):
        raise OSError("store not writable")

    monkeypatch.setattr(kas_secret_storage.McpGrantStore, "change_sync", fail)

    assert idp.forget_session(config) is None
    names = _vault().list_names()
    assert key in names and marker not in names
    assert idp.session_state(config) == "signed_in"


@pytest.mark.asyncio
async def test_the_new_sign_in_and_the_lift_of_its_marker_are_one_vault_write(monkeypatch):
    """A stop between two writes would leave a saved sign-in under a standing
    marker, which no chat may renew; one write leaves both or neither."""
    from kiro_crew.secrets import SecretVault

    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    marker = mcp_grant_kas.kas_idp_signed_out_marker_name(key)
    _vault().set_sync(marker, mcp_grant_kas.IDP_SIGNED_OUT)
    writes: list[int] = []
    original = SecretVault._write_store

    def counted(self, mutate):
        writes.append(1)
        return original(self, mutate)

    monkeypatch.setattr(SecretVault, "_write_store", counted)
    await _engine_server(signs_in_organization=True).answer(
        "_kiro/secret/store", {"key": key, "value": _SESSION}
    )

    names = _vault().list_names()
    assert key in names and marker not in names
    assert len(writes) == 1


@pytest.mark.asyncio
async def test_start_needs_a_setup():
    _write({"mcpServers": {}})
    resp = await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    assert resp.status == 409 and _payload(resp)["code"] == "org_not_configured"


class _FakeRuntime:
    def __init__(self, *, begins: bool = True) -> None:
        from kiro_crew.acp import runtime_host_requests

        # The real drain, over the fields the reader loop writes.
        self._answer_tasks: set[asyncio.Task] = set()
        self._secret_answer_tasks: set[asyncio.Task] = set()
        self._mcp_secret_server: object | None = object()
        self.drain_secret_requests = types.MethodType(
            runtime_host_requests.drain_secret_requests, self
        )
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

    first = _payload(await handler.api_mcp_org_sign_in_start(_request(dict(_ORG))))
    assert first["state"] == "signing_in"
    await _until(lambda: idp.row_view().get("oauthUrl") == _URL)
    assert _payload(await handler.api_mcp_org_sign_in_status(_request()))["oauthUrl"] == _URL
    assert engine.approved == [(_ISSUER, _URL, idp.approval_scope(_ORG))]

    engine.runtime.answer(True)
    await _until(lambda: idp.row_view()["state"] == "signed_in")
    assert [d.get("client") for d in engine.disposed if d.get("client")] == [engine.process]


@pytest.mark.asyncio
async def test_a_second_start_joins_the_running_sign_in(engine):
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    token = idp._row["token"]
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    assert idp._row["token"] == token
    await idp.cancel()


@pytest.mark.asyncio
async def test_a_sign_in_that_ends_before_its_link_fails_the_row(engine):
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: engine.runtime.holds)
    engine.runtime.answer(False)
    await _until(lambda: idp.row_view()["state"] == "failed")
    assert idp.row_view()["reason"] == "mint_sign_in_ended"


@pytest.mark.asyncio
async def test_an_engine_that_refuses_the_sign_in_fails_the_row(engine):
    engine.runtime.begins = False
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "failed")
    body = _payload(await handler.api_mcp_org_sign_in_status(_request()))
    assert body["state"] == "signed_out" and body["reason"] == "sign_in_refused"


@pytest.mark.asyncio
async def test_an_attempt_the_engine_ends_unsigned_expires(engine):
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    engine.runtime.answer(False)
    await _until(lambda: idp.row_view()["state"] == "expired")


@pytest.mark.asyncio
async def test_a_sign_out_waits_for_a_secret_write_already_on_its_way(engine):
    """A ``_kiro/secret/store`` the engine sent just before the sign-out lands
    before the saved sign-in is removed, so it cannot restore it afterwards."""
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    gate = threading.Event()

    def engine_store() -> None:
        assert gate.wait(5)
        _vault().set_sync(key, _SESSION)

    write = asyncio.ensure_future(asyncio.to_thread(engine_store))
    engine.runtime._answer_tasks.add(write)
    engine.runtime._secret_answer_tasks.add(write)
    sign_out = asyncio.ensure_future(handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG))))
    # The sign-out first stops further secret requests, then waits for this one.
    await _until(lambda: engine.runtime._mcp_secret_server is None)
    gate.set()
    resp = await sign_out

    assert write.done()
    assert _payload(resp)["state"] == "signed_out"
    assert key not in _vault().list_names()


@pytest.mark.asyncio
async def test_a_sign_out_does_not_wait_on_the_sign_in_request_itself(engine, monkeypatch):
    """The sign-in's own engine request is an answer task that waits on the person;
    a sign-out drains only secret writes, so it returns without the drain timeout."""
    # Longer than any test's bound, so a sign-out that waited on it fails by name.
    monkeypatch.setattr(idp, "_DRAIN_SECONDS", 3600.0)  # flake-ok: must not be waited on
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    sign_in_request = asyncio.ensure_future(asyncio.Event().wait())
    engine.runtime._answer_tasks.add(sign_in_request)
    try:
        resp = await finished(
            handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG))), "the sign-out"
        )
    finally:
        sign_in_request.cancel()

    assert _payload(resp)["state"] == "signed_out"


@pytest.mark.asyncio
async def test_an_unreadable_vault_is_not_reported_signed_out(monkeypatch):
    """Unknown presence is a 503, and no sign-in starts against that vault."""
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    monkeypatch.setattr(mcp_grant_kas, "kas_vault_names", lambda **_k: None)
    started: list[Any] = []

    async def start(config):
        started.append(config)

    monkeypatch.setattr(idp, "start", start)

    status = await handler.api_mcp_org_sign_in_status(_request())
    start = await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))

    assert status.status == 503 and _payload(status)["code"] == "org_vault_unreadable"
    assert start.status == 503 and started == []


@pytest.mark.asyncio
async def test_the_status_reads_the_row_as_the_loop_saw_it(engine, monkeypatch):
    """A sign-in ending while the status runs on a worker thread: the status reads
    the snapshot the event loop took, never a row cleared halfway through."""
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view().get("oauthUrl") == _URL)
    saved = dict(idp._row)
    real_status = handler._status

    def _row_cleared_first(*args: Any) -> Any:
        idp._row.clear()  # what _end does on the loop while the thread runs
        try:
            return real_status(*args)
        finally:
            idp._row.update(saved)

    monkeypatch.setattr(handler, "_status", _row_cleared_first)
    body = _payload(await handler.api_mcp_org_sign_in_status(_request()))
    assert body["state"] == "signing_in"
    assert body["oauthUrl"] == _URL


@pytest.mark.asyncio
async def test_a_cancel_after_the_sign_in_finished_keeps_it(engine):
    """The row still shows Cancel from a poll taken before the sign-in finished:
    the Cancel click must not remove the sign-in it just saved."""
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view().get("oauthUrl") == _URL)
    attempt = idp.row_view()["attempt"]
    engine.runtime.answer(True)
    await _until(lambda: idp.row_view()["state"] == "signed_in")
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, _SESSION)  # what the engine saved before it answered

    resp = await handler.api_mcp_org_sign_in_sign_out(
        _request({**_ORG, "cancel": True, "attempt": attempt})
    )

    assert resp.status == 200 and _payload(resp)["state"] == "signed_in"
    names = _vault().list_names()
    assert key in names and mcp_grant_kas.kas_idp_signed_out_marker_name(key) not in names


@pytest.mark.asyncio
async def test_a_cancel_ends_a_running_sign_in(engine):
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view().get("oauthUrl") == _URL)
    status = _payload(await handler.api_mcp_org_sign_in_status(_request(method="GET")))

    resp = await handler.api_mcp_org_sign_in_sign_out(
        _request({**_ORG, "cancel": True, "attempt": status["attempt"]})
    )

    assert resp.status == 200 and _payload(resp)["state"] == "signed_out"
    assert idp.row_view()["state"] not in ("starting", "waiting")


@pytest.mark.asyncio
async def test_a_cancel_for_another_attempt_leaves_the_running_one(engine):
    """Another tab ended attempt A and started B: A's stale Cancel ends nothing."""
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view().get("oauthUrl") == _URL)

    resp = await handler.api_mcp_org_sign_in_sign_out(
        _request({**_ORG, "cancel": True, "attempt": "an-earlier-attempt"})
    )

    assert resp.status == 200 and _payload(resp)["state"] == "signing_in"
    assert idp.row_view()["state"] == "waiting"


@pytest.mark.asyncio
async def test_a_cancel_never_removes_a_sign_in_the_attempt_already_saved(engine):
    """The engine saved the sign-in, but the row has not seen it finish: Cancel
    ends the attempt and keeps the sign-in, which only Sign out removes."""
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view().get("oauthUrl") == _URL)
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, _SESSION)

    resp = await handler.api_mcp_org_sign_in_sign_out(
        _request({**_ORG, "cancel": True, "attempt": idp.row_view()["attempt"]})
    )

    assert resp.status == 200
    assert key in _vault().list_names()


@pytest.mark.asyncio
async def test_a_sign_in_for_an_edited_block_is_not_shown_under_the_new_one(engine):
    """The block edited by hand while issuer A's sign-in waits: the row shows no
    link for B, and starting B ends A's sign-in rather than returning it."""
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    other = "https://other.example.com/oauth2"
    _write({"mcpServers": {}, "identityProvider": {"issuer": other, "clientId": _CLIENT_ID}})

    status = _payload(await handler.api_mcp_org_sign_in_status(_request()))
    assert status["issuer"] == other
    assert status["state"] == "signed_out" and "oauthUrl" not in status

    engine.runtime.link = None
    await handler.api_mcp_org_sign_in_start(_request({"issuer": other, "clientId": _CLIENT_ID}))
    assert engine.disposed, "A's engine was released"
    assert idp.row_view({"issuer": other, "clientId": _CLIENT_ID})["state"] in (
        "starting",
        "waiting",
    )


@pytest.mark.asyncio
async def test_a_start_or_sign_out_for_another_organization_is_refused():
    """Confirmed for A while B was set up from another tab: nothing runs for B."""
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, _SESSION)
    shown = {"issuer": "https://other.example.com/oauth2", "clientId": _CLIENT_ID}

    out = await handler.api_mcp_org_sign_in_sign_out(_request(dict(shown)))
    start = await handler.api_mcp_org_sign_in_start(_request({}))

    assert out.status == 409 and _payload(out)["code"] == "org_changed"
    assert start.status == 409 and _payload(start)["code"] == "org_changed"
    assert key in _vault().list_names()


@pytest.mark.asyncio
async def test_a_sign_out_whose_secret_write_outlasts_the_wait_removes_nothing(engine, monkeypatch):
    """The write may still land after the wait, so the saved sign-in is kept and
    the sign-out answers busy instead of claiming signed out."""
    monkeypatch.setattr(idp, "_DRAIN_SECONDS", 0.01)  # flake-ok: the write never lands
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, _SESSION)
    write = asyncio.ensure_future(asyncio.Event().wait())
    engine.runtime._secret_answer_tasks.add(write)
    try:
        resp = await handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG)))
    finally:
        write.cancel()

    assert resp.status == 503 and _payload(resp)["code"] == "org_sign_out_busy"
    assert key in _vault().list_names()


def test_the_endpoint_approval_scope_is_per_organization():
    a = idp.approval_scope(_ORG)
    assert a.startswith(idp.SPEC_LABEL + ":")
    assert a != idp.approval_scope(
        {"issuer": "https://other.example.com/oauth2", "clientId": _CLIENT_ID}
    )
    assert a != idp.approval_scope({"issuer": _ISSUER, "clientId": "another-client"})


class _RecordingLock:
    """Stands in for the mcp.json lock and says whether it is held."""

    def __init__(self) -> None:
        self.held = False

    async def __aenter__(self) -> None:
        self.held = True

    async def __aexit__(self, *args: Any) -> None:
        self.held = False


@pytest.mark.asyncio
async def test_a_start_checks_the_setup_and_installs_its_row_under_the_org_lock(
    monkeypatch,
):
    """Setup takes the same lock, so it cannot slip between the check and the
    start and hand the engine another organization than the row is bound to."""
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    lock = _RecordingLock()
    monkeypatch.setattr(handler, "_get_org_lock", lambda: lock)
    seen: list[tuple[str, bool]] = []
    read = handler._read_config

    def read_config():
        seen.append(("read", lock.held))
        return read()

    async def start(config):
        seen.append(("start", lock.held))

    monkeypatch.setattr(handler, "_read_config", read_config)
    monkeypatch.setattr(idp, "start", start)

    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))

    assert ("read", True) in seen and ("start", True) in seen
    assert all(held for kind, held in seen if kind == "start")


@pytest.mark.asyncio
async def test_setup_ends_the_old_sign_in_before_it_releases_the_lock(monkeypatch):
    """Else a start for the new setup could land first and be the row it cancels."""
    _write({"mcpServers": {}})
    lock = _RecordingLock()
    monkeypatch.setattr(_mcp, "_get_mcp_lock", lambda: lock)
    held: list[bool] = []

    async def cancel():
        held.append(lock.held)
        return True

    monkeypatch.setattr(idp, "cancel", cancel)
    resp = await handler.api_mcp_org_sign_in_setup(
        _request({"issuer": _ISSUER, "clientId": _CLIENT_ID})
    )

    assert resp.status == 200 and held == [True]


@pytest.mark.asyncio
async def test_a_retried_sign_out_waits_on_the_write_the_first_one_left(engine, monkeypatch):
    """The first sign-out gave up on a slow write and cleared the row; a retry
    still waits on that write, so it cannot report signed out before it lands."""
    monkeypatch.setattr(idp, "_DRAIN_SECONDS", 0.01)  # flake-ok: the write never lands
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    landed = asyncio.Event()
    write = asyncio.ensure_future(landed.wait())
    engine.runtime._secret_answer_tasks.add(write)

    first = await handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG)))
    retry = await handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG)))
    # While that write may land, the row cannot say signed out either.
    settling = await handler.api_mcp_org_sign_in_status(_request(method="GET"))
    _vault().set_sync(key, _SESSION)
    landed.set()
    await write
    after = await handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG)))

    assert first.status == 503 and retry.status == 503
    assert _payload(retry)["code"] == "org_sign_out_busy"
    assert settling.status == 503 and _payload(settling)["code"] == "org_sign_in_settling"
    assert _payload(after)["state"] == "signed_out"
    assert key not in _vault().list_names()


@pytest.mark.asyncio
async def test_a_start_is_refused_while_the_policy_leaves_kiro_agent_unselectable(monkeypatch):
    """The engine is KAS, so it starts only where the deployment's backend policy
    leaves Kiro Agent selectable."""
    from kiro_crew import acp_backends

    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    allowed = acp_backends.selectable_backends() - {acp_backends.ACP_BACKEND_KAS}
    monkeypatch.setattr(acp_backends, "selectable_backends", lambda: allowed)
    started: list[Any] = []

    async def start(config):
        started.append(config)

    monkeypatch.setattr(idp, "start", start)
    resp = await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    status = await handler.api_mcp_org_sign_in_status(_request(method="GET"))

    assert resp.status == 409 and _payload(resp)["code"] == "org_sign_in_needs_kas"
    assert started == []
    # The row says so instead of offering a sign-in that cannot run.
    assert _payload(status)["state"] == "needs_kas"


@pytest.mark.asyncio
async def test_a_sign_out_checks_the_setup_and_cancels_under_the_org_lock(monkeypatch):
    """Else a setup and start for another organization could land between the
    check and the cancel, and the stale sign-out would end that sign-in."""
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    lock = _RecordingLock()
    monkeypatch.setattr(handler, "_get_org_lock", lambda: lock)
    seen: list[tuple[str, bool]] = []
    read = handler._read_config

    def read_config():
        seen.append(("read", lock.held))
        return read()

    async def cancel():
        seen.append(("cancel", lock.held))
        return True

    monkeypatch.setattr(handler, "_read_config", read_config)
    monkeypatch.setattr(idp, "cancel", cancel)
    await handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG)))

    assert seen[:2] == [("read", True), ("cancel", True)]


@pytest.mark.asyncio
async def test_start_and_sign_out_work_on_a_read_only_settings_mount(engine, monkeypatch):
    """An admin-provisioned mcp.json on a read-only mount: its file lock cannot be
    taken, and neither start nor sign-out writes mcp.json, so both still run."""

    class _ReadOnlyLock:
        async def __aenter__(self) -> None:
            raise PermissionError(30, "Read-only file system")

        async def __aexit__(self, *args: Any) -> None:
            return None

    monkeypatch.setattr(_mcp, "_get_mcp_lock", lambda: _ReadOnlyLock())
    engine.runtime.link = _URL
    started = await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    signed_out = await handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG)))

    assert started.status == 200 and _payload(started)["state"] == "signing_in"
    assert signed_out.status == 200 and _payload(signed_out)["state"] == "signed_out"


@pytest.mark.asyncio
async def test_each_attempt_sweeps_the_mint_specs_an_exit_left(engine, monkeypatch):
    """A spec written before the gateway exited mid-attempt is reaped by the next
    attempt, as every server mint does, so agent discovery stops offering it."""
    swept: list[bool] = []
    monkeypatch.setattr(_mint, "_sweep_mint_specs", lambda: swept.append(True))
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")

    assert swept == [True]


@pytest.mark.asyncio
async def test_setup_writes_nothing_while_the_old_sign_in_may_still_save(monkeypatch):
    """The old sign-in ends before the write; when a secret write it sent may still
    land, setup answers 503 and leaves mcp.json as it was."""
    before = {"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}}
    _write(before)

    async def cancel():
        return False

    monkeypatch.setattr(idp, "cancel", cancel)
    other = "https://other.example.com/oauth2"
    resp = await handler.api_mcp_org_sign_in_setup(
        _request({"issuer": other, "clientId": "c", "was": dict(_ORG)})
    )

    assert resp.status == 503 and _payload(resp)["code"] == "org_sign_in_settling"
    assert _read() == before


@pytest.mark.asyncio
async def test_an_unreadable_mcp_json_is_not_a_block_to_fix():
    """A file that does not parse is no identityProvider block setup could repair:
    the row reads it as an error, not as invalid_config."""
    path = _mcp._global_mcp_json()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    resp = await handler.api_mcp_org_sign_in_status(_request(method="GET"))

    assert resp.status == 503 and _payload(resp)["code"] == "org_config_unreadable"


@pytest.mark.asyncio
async def test_setup_refuses_a_commented_mcp_json_before_it_ends_a_sign_in(monkeypatch):
    """The write would refuse the file anyway, so the running sign-in is kept."""
    from aiohttp import web

    path = _mcp._global_mcp_json()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{\n  // a note\n  "mcpServers": {},\n'
        f'  "identityProvider": {{"issuer": "{_ISSUER}", "clientId": "{_CLIENT_ID}"}}\n}}\n',
        encoding="utf-8",
    )
    cancelled: list[bool] = []

    async def cancel():
        cancelled.append(True)
        return True

    monkeypatch.setattr(idp, "cancel", cancel)
    with pytest.raises(web.HTTPConflict):
        await handler.api_mcp_org_sign_in_setup(
            _request(
                {"issuer": "https://other.example.com/oauth2", "clientId": "c", "was": dict(_ORG)}
            )
        )
    assert cancelled == []


@pytest.mark.asyncio
async def test_a_cancel_during_the_spec_write_still_releases_the_spec(engine, monkeypatch):
    """The write runs on a thread and finishes anyway; its spec is recorded and
    released, never left as an agent discovery offers."""
    called, gate = threading.Event(), threading.Event()

    def write(label):
        called.set()
        assert gate.wait(5)
        return (label, "/x.json")

    monkeypatch.setattr(_mint, "write_serverless_mint_spec", write)
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(called.is_set)
    watcher = idp._row["watcher"]
    watcher.cancel()
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await watcher

    assert any(entry.get("spec_path") == "/x.json" for entry in engine.disposed)


@pytest.mark.asyncio
async def test_status_reads_the_settling_writes_on_the_event_loop(monkeypatch):
    """The set changes on the loop, so it is read there, never on the status
    read's worker thread, where a concurrent change would raise."""
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    loop_thread = threading.current_thread()
    on_loop: list[bool] = []

    def writes_settling() -> bool:
        on_loop.append(threading.current_thread() is loop_thread)
        return False

    monkeypatch.setattr(idp, "writes_settling", writes_settling)
    await handler.api_mcp_org_sign_in_status(_request(method="GET"))

    assert on_loop == [True]


@pytest.mark.asyncio
async def test_the_row_settles_while_a_cancel_still_waits_on_a_write(engine):
    """Between the cancel clearing the row and its wait ending, the write may still
    land: the row reads settling, not signed out."""
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    landed = asyncio.Event()
    write = asyncio.ensure_future(landed.wait())
    engine.runtime._secret_answer_tasks.add(write)
    sign_out = asyncio.ensure_future(handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG))))
    await _until(lambda: engine.runtime._mcp_secret_server is None)

    status = await handler.api_mcp_org_sign_in_status(_request(method="GET"))
    landed.set()
    await sign_out

    assert status.status == 503 and _payload(status)["code"] == "org_sign_in_settling"


@pytest.mark.asyncio
async def test_no_sign_in_starts_while_a_write_may_still_settle(monkeypatch):
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    monkeypatch.setattr(idp, "writes_settling", lambda: True)
    started: list[Any] = []

    async def start(config):
        started.append(config)

    monkeypatch.setattr(idp, "start", start)
    resp = await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))

    assert resp.status == 503 and _payload(resp)["code"] == "org_sign_in_settling"
    assert started == []


@pytest.mark.asyncio
async def test_a_sign_out_waits_for_the_drain_of_a_flow_that_already_ended(engine, monkeypatch):
    """The engine ends the sign-in unsigned while a store is still on its way, so
    the flow's own release is draining it with the row already cleared; a sign-out
    then finds no engine on the row, and must still let that store land before it
    removes the saved sign-in, or the store would restore it."""
    monkeypatch.setattr(idp, "_DRAIN_SECONDS", 3600.0)  # flake-ok: only the store ends it
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    landed = asyncio.Event()

    async def engine_store() -> None:
        await landed.wait()
        _vault().set_sync(key, _SESSION)

    store = asyncio.ensure_future(engine_store())
    engine.runtime._secret_answer_tasks.add(store)
    engine.runtime.answer(False)
    await _until(lambda: idp.row_view()["state"] == "expired")
    await _until(lambda: engine.runtime._mcp_secret_server is None)

    store_done_at_removal: list[bool] = []
    forget = idp.forget_session

    def forget_session(config):
        store_done_at_removal.append(store.done())
        return forget(config)

    joining = asyncio.Event()
    join = getattr(idp, "_join_releases", None)

    async def join_releases(earlier):
        joining.set()
        return await join(earlier)

    monkeypatch.setattr(idp, "forget_session", forget_session)
    monkeypatch.setattr(idp, "_join_releases", join_releases, raising=False)
    sign_out = asyncio.ensure_future(handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG))))
    # The store lands once the sign-out waits on the ended flow's release, or
    # after the sign-out removed the sign-in without waiting.
    await _until(lambda: joining.is_set() or bool(store_done_at_removal) or sign_out.done())
    landed.set()
    resp = await finished(sign_out, "the sign-out")
    await finished(store, "the store")

    assert store_done_at_removal == [True]
    assert _payload(resp)["state"] == "signed_out"
    assert key not in _vault().list_names()


@pytest.mark.asyncio
async def test_an_expired_sign_in_the_engine_saved_reads_signed_out():
    """When the engine cannot renew, it saves an expiry under the same key: that is
    no sign-in, so the row offers a new one and says why."""
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    expired = {"issuer": _ISSUER, "clientId": _CLIENT_ID, "expiredAs": "a", "signInId": "s1"}
    _vault().set_sync(key, json.dumps(expired))

    body = _payload(await handler.api_mcp_org_sign_in_status(_request(method="GET")))

    assert body["state"] == "signed_out" and body["reason"] == "expired"


def _engine_server(*, signs_in_organization: bool = False) -> Any:
    from kiro_crew.acp import kas_secret_storage
    from kiro_crew.config.paths import data_home

    store = kas_secret_storage.McpGrantStore(data_home())
    if signs_in_organization:
        return kas_secret_storage.SecretStorageServer(store, signs_in_organization=True)
    return kas_secret_storage.SecretStorageServer(store)


@pytest.mark.asyncio
async def test_another_engines_late_store_cannot_restore_a_signed_out_sign_in():
    """A chat engine that read the sign-in before the sign-out renews it after: its
    store is not kept; the organization sign-in's own engine saves the new one
    and lifts the marker."""
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, _SESSION)
    chat = _engine_server()
    await chat.answer("_kiro/secret/get", {"key": key})

    await handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG)))
    await chat.answer("_kiro/secret/store", {"key": key, "value": _SESSION})
    after_sign_out = key in _vault().list_names()

    sign_in = _engine_server(signs_in_organization=True)
    await sign_in.answer("_kiro/secret/store", {"key": key, "value": _SESSION})

    assert not after_sign_out
    assert key in _vault().list_names()
    assert mcp_grant_kas.kas_idp_signed_out_marker_name(key) not in _vault().list_names()


@pytest.mark.asyncio
async def test_a_sign_out_landing_during_an_engine_store_still_wins(monkeypatch):
    """The sign-out's marker goes down before its delete, so a store already past
    its first check takes its own write back."""
    from kiro_crew.acp import kas_secret_storage

    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    # A chat engine writes the organization sign-in only over what it read
    # (none here), so its write is the revision-checked one.
    original = kas_secret_storage.McpGrantStore.store_if_revision

    async def write_then_sign_out(self, k, value, revision):
        written = await original(self, k, value, revision)
        # The sign-out's delete ran before this write; only its marker remains.
        await asyncio.to_thread(
            _vault().set_sync,
            mcp_grant_kas.kas_idp_signed_out_marker_name(k),
            mcp_grant_kas.IDP_SIGNED_OUT,
        )
        return written

    monkeypatch.setattr(kas_secret_storage.McpGrantStore, "store_if_revision", write_then_sign_out)
    await _engine_server().answer("_kiro/secret/store", {"key": key, "value": _SESSION})

    assert key not in _vault().list_names()


@pytest.mark.asyncio
async def test_a_chat_holding_an_older_sign_in_cannot_overwrite_a_fresh_one():
    """The owner signs out and in again while a chat holds the old sign-in: the
    chat's later save (an expiry record after its renewal failed) is dropped, and
    the fresh sign-in stays."""
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, _SESSION)
    chat = _engine_server()
    await chat.answer("_kiro/secret/get", {"key": key})

    await handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG)))
    fresh = json.dumps(
        {"issuer": _ISSUER, "clientId": _CLIENT_ID, "idToken": "fresh", "signInId": "s2"}
    )
    await _engine_server(signs_in_organization=True).answer(
        "_kiro/secret/store", {"key": key, "value": fresh}
    )
    expired = json.dumps({"issuer": _ISSUER, "clientId": _CLIENT_ID, "expiredAs": "s1"})
    await chat.answer("_kiro/secret/store", {"key": key, "value": expired})

    assert idp.session_state({"issuer": _ISSUER, "clientId": _CLIENT_ID}) == "signed_in"
    found = _vault().get(key)
    assert found is not None and json.loads(found.reveal())["signInId"] == "s2"


@pytest.mark.asyncio
async def test_a_chat_renews_the_sign_in_it_read():
    """Nothing changed since the chat read the sign-in: its renewal is saved."""
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, _SESSION)
    chat = _engine_server()
    await chat.answer("_kiro/secret/get", {"key": key})
    renewed = json.dumps(
        {"issuer": _ISSUER, "clientId": _CLIENT_ID, "idToken": "renewed", "signInId": "s1"}
    )

    await chat.answer("_kiro/secret/store", {"key": key, "value": renewed})

    found = _vault().get(key)
    assert found is not None and json.loads(found.reveal())["idToken"] == "renewed"


@pytest.mark.asyncio
async def test_a_start_runs_while_kiro_agent_is_selectable_but_not_the_default(engine, monkeypatch):
    """A Bot or a pinned agent runs its chats on Kiro Agent whatever
    agent.acp_backend picks, so the row serves them while Kiro Agent is selectable."""
    from kiro_crew.connections import status as _conn_status

    monkeypatch.setattr(_conn_status, "chat_backend_is_kas", lambda: False)
    engine.runtime.link = _URL
    status = _payload(await handler.api_mcp_org_sign_in_status(_request(method="GET")))
    resp = await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))

    assert status["state"] == "signed_out"
    assert resp.status == 200 and _payload(resp)["state"] == "signing_in"


@pytest.mark.asyncio
async def test_a_sign_out_landing_while_the_new_sign_in_saves_keeps_its_own_marker(monkeypatch):
    """The sign-in engine lifts only the marker it read; a sign-out landing before
    its write leaves a new one, which wins: nothing is saved and others stay fenced."""
    from kiro_crew.acp import kas_secret_storage

    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    marker = mcp_grant_kas.kas_idp_signed_out_marker_name(key)
    _vault().set_sync(marker, mcp_grant_kas.IDP_SIGNED_OUT)
    original = kas_secret_storage.McpGrantStore.change

    async def sign_out_then_change(self, decide):
        # The owner signs out after the engine read the marker, before its write.
        await asyncio.to_thread(idp.forget_session, _ORG)
        return await original(self, decide)

    monkeypatch.setattr(kas_secret_storage.McpGrantStore, "change", sign_out_then_change)
    await _engine_server(signs_in_organization=True).answer(
        "_kiro/secret/store", {"key": key, "value": _SESSION}
    )
    monkeypatch.setattr(kas_secret_storage.McpGrantStore, "change", original)
    await _engine_server().answer("_kiro/secret/store", {"key": key, "value": _SESSION})

    assert marker in _vault().list_names()
    assert key not in _vault().list_names()


@pytest.mark.asyncio
async def test_a_new_sign_in_attempt_does_not_unfence_the_other_engines(engine):
    """Starting a sign-in after a sign-out lifts nothing: a chat engine renewing
    the old sign-in meanwhile is still refused, whether or not the attempt ends
    signed in."""
    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, _SESSION)
    chat = _engine_server()
    await chat.answer("_kiro/secret/get", {"key": key})
    await handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG)))

    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    await chat.answer("_kiro/secret/store", {"key": key, "value": _SESSION})

    assert key not in _vault().list_names()


@pytest.mark.asyncio
async def test_a_stale_setup_form_cannot_overwrite_a_newer_organization(monkeypatch):
    """Two tabs opened on A; the first saved B. The second tab's save names A, so it
    is refused before anything is cancelled or written."""
    newer = {"issuer": "https://other.example.com/oauth2", "clientId": _CLIENT_ID}
    _write({"mcpServers": {}, "identityProvider": dict(newer)})
    cancelled: list[bool] = []

    async def cancel():
        cancelled.append(True)
        return True

    monkeypatch.setattr(idp, "cancel", cancel)
    resp = await handler.api_mcp_org_sign_in_setup(
        _request({"issuer": _ISSUER, "clientId": "stale", "was": dict(_ORG)})
    )

    assert resp.status == 409 and _payload(resp)["code"] == "org_changed"
    assert _read()["identityProvider"] == newer and cancelled == []


@pytest.mark.asyncio
async def test_a_sign_in_cancelled_with_nobody_ending_its_row_releases_its_spec(engine):
    """The gateway shutting down cancels the watcher once the row holds the engine
    and spec: the flow releases them itself, so no mint spec is left behind."""
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    watcher = idp._row["watcher"]
    watcher.cancel()
    with pytest.raises(asyncio.CancelledError):
        await watcher

    assert any(entry.get("spec_path") == "/x.json" for entry in engine.disposed)
    assert idp.row_view()["state"] == "expired"


@pytest.mark.asyncio
async def test_setup_writes_nothing_when_the_vault_cannot_be_read(monkeypatch):
    """Its answer reads the vault, so an unreadable one refuses before the write
    rather than reporting a failure for a setup it saved."""
    _write({"mcpServers": {}})
    monkeypatch.setattr(mcp_grant_kas, "kas_vault_names", lambda **_k: None)

    resp = await handler.api_mcp_org_sign_in_setup(
        _request({"issuer": _ISSUER, "clientId": _CLIENT_ID})
    )

    assert resp.status == 503 and _payload(resp)["code"] == "org_vault_unreadable"
    assert _read() == {"mcpServers": {}}


@pytest.mark.asyncio
async def test_setup_writes_nothing_when_the_new_organizations_entry_cannot_be_opened(monkeypatch):
    """The new organization's entry exists but its key was replaced (InvalidTag):
    setup refuses before the write, not after it saved."""
    from cryptography.exceptions import InvalidTag

    from kiro_crew.secrets import SecretVault

    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    other = "https://other-idp.example.com"
    other_key = mcp_grant_kas.kas_idp_session_entry_name(other, _CLIENT_ID)
    _vault().set_sync(other_key, _SESSION)
    real_get = SecretVault.get

    def get(self, name):
        if name == other_key:
            raise InvalidTag()
        return real_get(self, name)

    monkeypatch.setattr(SecretVault, "get", get)
    resp = await handler.api_mcp_org_sign_in_setup(
        _request({"issuer": other, "clientId": _CLIENT_ID, "was": dict(_ORG)})
    )

    assert resp.status == 503 and _payload(resp)["code"] == "org_vault_unreadable"
    assert _read()["identityProvider"]["issuer"] == _ISSUER


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "code"),
    [("issuer", "issuer_invalid"), ("clientId", "client_id_invalid"), ("name", "name_invalid")],
)
async def test_setup_refuses_a_value_with_no_utf8_form(field, code):
    """An unpaired surrogate (a JSON "\\ud800" escape) cannot be hashed into the
    vault key, so setup refuses it rather than saving a block every read 500s on."""
    body = {"issuer": _ISSUER, "clientId": _CLIENT_ID, "name": "Example"}
    body[field] = body[field] + "\ud800"
    _write({"mcpServers": {}})

    resp = await handler.api_mcp_org_sign_in_setup(_request(body))

    assert resp.status == 400 and _payload(resp)["code"] == code
    assert _read() == {"mcpServers": {}}


@pytest.mark.asyncio
async def test_a_block_whose_client_id_has_no_utf8_form_reads_as_needing_a_fix():
    raw = '{"mcpServers": {}, "identityProvider": {"issuer": "%s", "clientId": "a\\ud800b"}}'
    path = _mcp._global_mcp_json()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw % _ISSUER, encoding="utf-8")

    resp = await handler.api_mcp_org_sign_in_status(_request(method="GET"))

    assert resp.status == 200 and _payload(resp)["state"] == "invalid_config"


@pytest.mark.asyncio
async def test_a_sign_out_cancelled_mid_drain_still_releases_the_engine(engine):
    """The request is dropped while its drain waits on a store: the drain and the
    engine's teardown still finish, so no engine is left half released."""
    engine.runtime.link = _URL
    await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))
    await _until(lambda: idp.row_view()["state"] == "waiting")
    landed = asyncio.Event()
    store = asyncio.ensure_future(landed.wait())
    engine.runtime._secret_answer_tasks.add(store)
    sign_out = asyncio.ensure_future(handler.api_mcp_org_sign_in_sign_out(_request(dict(_ORG))))
    await _until(lambda: engine.runtime._mcp_secret_server is None)
    sign_out.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sign_out
    landed.set()

    await _until(lambda: any("client" in entry for entry in engine.disposed))


@pytest.mark.asyncio
async def test_a_saved_sign_in_its_key_cannot_open_is_unreadable_not_a_500(monkeypatch):
    """The vault key replaced since the sign-in was saved: status and start answer
    503 org_vault_unreadable, never a 500, and no sign-in starts."""
    from kiro_crew.config.paths import data_home

    _write({"mcpServers": {}, "identityProvider": {"issuer": _ISSUER, "clientId": _CLIENT_ID}})
    key = mcp_grant_kas.kas_idp_session_entry_name(_ISSUER, _CLIENT_ID)
    _vault().set_sync(key, _SESSION)
    key_files = list(mcp_grant_kas.grant_store_root(data_home()).rglob(".vault_key"))
    assert len(key_files) == 1
    key_files[0].write_bytes(bytes(range(32)))  # another key of the right length
    started: list[Any] = []

    async def start(config):
        started.append(config)

    monkeypatch.setattr(idp, "start", start)
    status = await handler.api_mcp_org_sign_in_status(_request(method="GET"))
    begun = await handler.api_mcp_org_sign_in_start(_request(dict(_ORG)))

    assert status.status == 503 and _payload(status)["code"] == "org_vault_unreadable"
    assert begun.status == 503 and _payload(begun)["code"] == "org_vault_unreadable"
    assert started == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/mcp/org-sign-in"),
        ("POST", "/api/mcp/org-sign-in/start"),
        ("POST", "/api/mcp/org-sign-in/sign-out"),
        ("POST", "/api/mcp/org-sign-in/setup"),
    ],
)
def test_a_shared_crew_teammate_is_refused_every_org_sign_in_route(method, path, monkeypatch):
    """Setup picks every Enterprise-Managed server's identity provider, a sign-in
    outlives the teammate's access, and the status read carries the consent link."""
    from types import SimpleNamespace

    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard import owner_identity
    from kiro_crew.dashboard.handlers import source_providers
    from kiro_crew.shared_crew import teammate_access

    monkeypatch.setattr(teammate_access, "is_shared_crew_teammate", lambda request: True)
    monkeypatch.setattr(owner_identity, "is_host_owner_dashboard_request", lambda request: False)
    request = make_mocked_request(method, path, app={"state": SimpleNamespace(owner_id="U0OWNER")})
    request["app"] = ""
    request["user"] = "U0OWNER"

    assert teammate_access.is_owner_only_for_teammates(request) is True
    assert source_providers.is_owner_dashboard_request(request) is False
