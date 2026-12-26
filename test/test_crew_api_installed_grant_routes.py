"""An installed App's token on the real Crew API routes: it reaches only what its own
grant made.

Each App is installed for real here: its gateway secret is written to the protected
store and its owner-enable marker is recorded, so the per-request install check reads
what a gateway reads. The requests go through the real token auth middleware and the
routes ``crew_api.register`` adds, on loopback.
"""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_crew_api_app_credential import ISSUER, _bearer, _grant
from test_crew_api_app_credential import audit as _audit_fixture
from test_crew_api_app_credential import clear_nonces as _clear_nonces_fixture
from test_crew_api_app_credential import clock as _clock_fixture
from test_crew_api_app_credential import store as _store_fixture
from test_crew_api_responses import _hermetic_home, _Turn  # noqa: F401 - autouse fixture

from kiro_crew import edition_locks, member_records
from kiro_crew.apps import crew_api_grant, protected_app_state
from kiro_crew.apps.host_exec_grants import grant_host_exec
from kiro_crew.dashboard import crew_api_grant_turn, crew_api_response_background
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.dashboard.token_auth import token_auth_middleware
from kiro_crew.testing.wait import await_until

audit = _audit_fixture
clear_nonces = _clear_nonces_fixture
clock = _clock_fixture
store = _store_fixture

APP = "notes-app"
OTHER_APP = "other-app"
OWNER = "U_HOST_OWNER"
ROSTER = {"alpha": "m-alpha", "beta": "m-beta"}
ALL = ["responses:write", "conversations:read", "bots:chat", "bots:read"]


@pytest.fixture(autouse=True)
def _a_real_install_of_each_app(request, _floor_monkeypatch):
    """Both Apps installed: a secret in the protected store, the owner-enable marker,
    the preview on and Bot alpha ticked on each App's page."""
    # After the fixtures that point the data home at this test's own directory.
    request.getfixturevalue("_hermetic_home")
    request.getfixturevalue("clear_nonces")
    _floor_monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)
    from kiro_crew.apps import bot_grants, manager

    for app in (APP, OTHER_APP):
        protected_app_state.write_secret(app, f"secret-of-{app}-1")
        assert grant_host_exec(app)
        # The App's folder, which an installed grant needs; its manifest is stubbed below.
        manager.app_dir(app).mkdir(parents=True, exist_ok=True)
    real_preview_on = edition_locks.preview_on
    _floor_monkeypatch.setattr(
        edition_locks,
        "preview_on",
        lambda name, cfg=None: name == crew_api_grant.PREVIEW_NAME or real_preview_on(name, cfg),
    )
    real_approved_now = crew_api_grant._approved_now
    _floor_monkeypatch.setattr(
        crew_api_grant,
        "_approved_now",
        lambda name: (
            real_approved_now(name)
            if (manager.app_dir(name) / "app.json").exists()
            else (list(ALL), name)
        ),
    )

    _floor_monkeypatch.setattr(bot_grants, "app_granted_bots", lambda name: ("m-alpha",))
    _floor_monkeypatch.setattr(la, "bot_identities", lambda config: dict(ROSTER))
    _floor_monkeypatch.setattr(installed, "sel", lambda: Mock(spec=["log_api_access"]))


@pytest.fixture
def enabled() -> None:
    """The Apps are enabled by their real markers (above)."""


@pytest.fixture
def rows() -> None:
    """Audit rows are stubbed above."""


def _on(store, app: str = APP) -> str:
    install = crew_api_grant.install_of(app)
    assert install is not None
    gid = installed.turn_on(
        store, app, installed.InstalledTerms(app, list(ALL), install), caller="app_enable"
    )
    assert gid is not None
    return gid


def _tok(store, app: str = APP) -> str:
    return installed.access_token(store, app, ISSUER)["access_token"]


@pytest.fixture(autouse=True)
def _lease_holds(_floor_monkeypatch) -> None:
    """These tests are about the sweep after a change. The lease of a turn asks once at its
    start, on a thread of its own, and could see the change before the sweep does."""
    _floor_monkeypatch.setattr(crew_api_response_background, "_may_continue", lambda turn: True)


@pytest_asyncio.fixture
async def real(tmp_path, monkeypatch, store, enabled, rows):
    """The real Crew API routes behind the real token auth middleware, on loopback."""
    sent = Mock(spec=["log_api_access", "log_tool_invocation"])
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sent)
    monkeypatch.setattr(responses, "sel", lambda: sent)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = OWNER

    async def _models() -> list[dict[str, Any]]:
        return [{"id": "alpha"}, {"id": "beta"}]

    async def _signed_in(*_a: Any, **_k: Any) -> bool:
        return False

    monkeypatch.setattr(responses, "usable_models_off_loop", _models)
    monkeypatch.setattr(responses, "rerun_signs_in_via_kiro_cli", _signed_in)
    turn = _Turn()
    monkeypatch.setattr(responses, "_run_chat", turn)
    monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", lambda cfg: dict(ROSTER))
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: object())
    app = web.Application(middlewares=[token_auth_middleware()])
    app["state"] = state
    crew_api.register(app)
    client = TestClient(TestServer(app, host="127.0.0.1"))
    client.state = state
    client.turn = turn
    await client.start_server()
    try:
        yield client
    finally:
        await client.close()


async def _j(resp):
    try:
        return await resp.json()
    except Exception:  # noqa: BLE001
        return await resp.text()


@pytest.mark.asyncio
async def test_a3_an_installed_token_reaches_its_own_things(real, store, enabled, rows):
    _on(store, APP)
    tok = _tok(store)
    resp = await real.post("/v1/conversations", json={}, headers=_bearer(tok))
    body = await _j(resp)
    assert resp.status == 200, body
    cid = body["id"]
    resp = await real.get(f"/v1/conversations/{cid}", headers=_bearer(tok))
    assert resp.status == 200, await _j(resp)
    resp = await real.post(
        "/v1/responses", json={"model": "alpha", "input": "hi"}, headers=_bearer(tok)
    )
    body = await _j(resp)
    assert resp.status == 200, body
    resp = await real.get(f"/v1/responses/{body['id']}", headers=_bearer(tok))
    assert resp.status == 200, await _j(resp)


async def _assert_ended_unverified(running) -> None:
    assert len(running.stops) == 1
    answer = await running.answer()
    assert (answer["status"], answer["incomplete_details"]) == (
        "incomplete",
        {"reason": "grant_unverified"},
    )


async def _things_of(real, tok: str) -> dict[str, str]:
    resp = await real.post("/v1/conversations", json={"metadata": {"k": "v"}}, headers=_bearer(tok))
    conv = await _j(resp)
    assert resp.status == 200, conv
    resp = await real.post(
        "/v1/responses", json={"model": "alpha", "input": "secret text"}, headers=_bearer(tok)
    )
    turn = await _j(resp)
    assert resp.status == 200, turn
    return {"conv": conv["id"], "turn_conv": turn["conversation"]["id"], "resp": turn["id"]}


async def _reads_of(real, tok: str, things: dict[str, str]) -> list[tuple[str, str, int]]:
    leaks = []
    paths = [
        ("GET", f"/v1/conversations/{things['conv']}"),
        ("GET", f"/v1/conversations/{things['conv']}/items"),
        ("POST", f"/v1/conversations/{things['conv']}"),
        ("GET", f"/v1/conversations/{things['turn_conv']}"),
        ("GET", f"/v1/conversations/{things['turn_conv']}/items"),
        ("GET", f"/v1/responses/{things.get('resp', '')}"),
        ("GET", f"/v1/responses/{things.get('resp', '')}/input_items"),
        ("DELETE", f"/v1/conversations/{things['conv']}"),
        ("DELETE", f"/v1/responses/{things.get('resp', '')}"),
    ]
    if "resp" not in things:
        paths = [(m, p) for m, p in paths if "/v1/responses/" not in p]
    for method, path in paths:
        kw = {"json": {"metadata": {"pwn": "1"}}} if method == "POST" else {}
        resp = await real.request(method, path, headers=_bearer(tok), **kw)
        if resp.status < 400:
            leaks.append((method, path, resp.status))
    # And the list must not name them.
    resp = await real.get("/v1/conversations", headers=_bearer(tok))
    if resp.status == 200:
        ids = {row["id"] for row in (await resp.json()).get("data", [])}
        for key in ("conv", "turn_conv"):
            if things[key] in ids:
                leaks.append(("GET", "/v1/conversations (list)", 200))
    return leaks


@pytest.mark.asyncio
async def test_a3_installed_token_cannot_touch_another_apps_installed_things(
    real, store, enabled, rows
):
    _on(store, OTHER_APP)
    theirs = await _things_of(real, _tok(store, OTHER_APP))
    _on(store, APP)
    assert await _reads_of(real, _tok(store, APP), theirs) == []


@pytest.mark.asyncio
async def test_a3_installed_token_cannot_touch_a_local_grants_things(
    real, store, clock, enabled, rows
):
    # A local grant whose client_id is the App's own name: the closest look-alike.
    local = _grant(store, clock, client_id=APP, scope="responses:write conversations:read")
    resp = await real.post(
        "/v1/conversations", json={"metadata": {"k": "v"}}, headers=_bearer(local["access_token"])
    )
    conv = await _j(resp)
    assert resp.status == 200, conv
    # A local grant runs no turn here (no Bot is in its range), so it has a conversation
    # and no response: only the conversation paths are probed.
    things = {"conv": conv["id"], "turn_conv": conv["id"]}
    _on(store, APP)
    assert await _reads_of(real, _tok(store, APP), things) == []


@pytest.mark.asyncio
async def test_a3_local_token_cannot_touch_an_installed_grants_things(
    real, store, clock, enabled, rows
):
    _on(store, APP)
    mine = await _things_of(real, _tok(store, APP))
    local = _grant(store, clock, client_id=APP, scope="responses:write conversations:read")
    assert await _reads_of(real, local["access_token"], mine) == []


@pytest.mark.asyncio
async def test_a3_a_reinstalled_apps_new_grant_cannot_read_the_old_installs_things(
    real, store, enabled, rows
):
    old_grant = _on(store, APP)
    old_things = await _things_of(real, _tok(store, APP))
    # A reinstall writes a new secret; its enable makes a new grant.
    protected_app_state.write_secret(APP, f"secret-of-{APP}-2")
    assert _on(store, APP) != old_grant
    assert await _reads_of(real, _tok(store, APP), old_things) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("audience", ["crew-api", None], ids=["crew-api", "app-kit"])
async def test_an_exchange_validated_before_reinstall_cannot_mint_the_new_installs_token(
    store, monkeypatch, audience
):
    """Install A's secret passes the check, the body is held back, the App is removed,
    installed again and turned on: neither audience mints a token for the new install."""
    from kiro_crew.dashboard import app_crew_api_token
    from kiro_crew.dashboard.handlers.core import api_app_token

    old_grant = _on(store, APP)
    old_secret = protected_app_state.read_secret(APP)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: Mock(spec=["log_api_access"]))
    validated = asyncio.Event()
    finish_body = asyncio.Event()
    read_audience = app_crew_api_token.requested_audience

    async def after_validation(request):
        # The real handler reaches this only after the real secret check succeeds.
        validated.set()
        return await read_audience(request)

    async def delayed_body():
        yield b" "  # Send the headers before holding back the rest of the body.
        await finish_body.wait()
        yield json.dumps({"audience": audience} if audience else {}).encode()

    monkeypatch.setattr(app_crew_api_token, "requested_audience", after_validation)
    app = web.Application()
    app.router.add_post("/api/apps/{name}/token", api_app_token)
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        pending = asyncio.create_task(
            client.post(
                f"/api/apps/{APP}/token",
                headers={"X-App-Secret": old_secret},
                data=delayed_body(),
            )
        )
        try:
            await await_until(validated, what="the secret check")
            installed.remove(store, APP, caller="app_lifecycle")
            protected_app_state.write_secret(APP, f"secret-of-{APP}-2")
            new_grant = _on(store, APP)
            assert new_grant != old_grant
            finish_body.set()
            response = await await_until(pending, what="the held-back exchange")
            assert response.status == 403
            body = await response.json()
            assert body["code"] == ("crew_api_grant_missing" if audience else "invalid_secret")
            assert "access_token" not in body and "token" not in body
            # The replacement install can still exchange its own secret.
            response = await client.post(
                f"/api/apps/{APP}/token",
                headers={"X-App-Secret": protected_app_state.read_secret(APP)},
                json={"audience": audience} if audience else {},
            )
            assert response.status == 200
            answer = await response.json()
            if audience:
                assert answer["grant_id"] == new_grant
            else:
                assert set(answer) == {"token", "expires_in"}
        finally:
            finish_body.set()
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("write_fails", [False, True])
@pytest.mark.parametrize("uninstalled", [False, True])
@pytest.mark.parametrize("older_install", [False, True])
async def test_uninstall_stops_its_turn_even_when_the_revoke_write_fails(
    real, store, monkeypatch, write_fails, uninstalled, older_install
):
    from test_crew_api_response_cancel import _running

    from kiro_crew.apps import routes
    from kiro_crew.apps.host_exec_grants import revoke_host_exec
    from kiro_crew.apps.manager import AppResult
    from kiro_crew.dashboard.crew_api_response_records import STORE_KEY

    grant_id = _on(store)
    token = _tok(store)
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)

    async def ask(client):
        response = await client.post(
            "/v1/responses", headers=_bearer(token), json={"model": "alpha", "input": "Wait"}
        )
        return response, await response.json()

    running = await _running(real, ask)
    if older_install:
        # Model an older install whose revoke failed, beside a newer live grant.
        old = store._working_grant(grant_id)
        protected_app_state.write_secret(APP, f"secret-of-{APP}-replacement")
        newest = _on(store)
        record = store._load()
        record["grants"][grant_id] = old
        store._write(store._encode(record, store._clock()))
        assert installed.grant_id_of(store, APP) == newest != grant_id
    write = Mock(side_effect=OSError("grant write failed")) if write_fails else store._write
    monkeypatch.setattr(store, "_write", write)

    def remove(name, **_kwargs):
        if not uninstalled:
            return AppResult(ok=False, name=name, error="removal refused")
        assert revoke_host_exec(name)
        crew_api_grant.after_uninstall(name)
        return AppResult(ok=True, name=name)

    # Only the unrelated App runtime teardown is stubbed. The grant hook, failed
    # record write, response turn and stop are real.
    monkeypatch.setattr(routes, "uninstall_app", remove)
    monkeypatch.setattr(routes, "trust_grant_removal_blocked", lambda name: None)
    monkeypatch.setattr(routes, "_refuse_while_startup_hook_runs", AsyncMock(return_value=None))
    monkeypatch.setattr(routes, "_stop_backend_and_observe", AsyncMock(return_value=(None, True)))
    monkeypatch.setattr(
        routes,
        "stop_app_hooks_for_uninstall",
        AsyncMock(return_value=SimpleNamespace(warnings=[], failures=[])),
    )
    monkeypatch.setattr(routes, "app_conversation_keys", lambda *a, **k: set())
    monkeypatch.setattr(routes, "sel", lambda: Mock(spec=["log_api_access"]))
    real.state.crons = None
    real.state.sessions.mapped_session_keys = lambda: set()
    real.state.sessions.session_keys = lambda: set()
    try:
        result = await routes._run_uninstall_fenced(
            SimpleNamespace(app=real.app),
            APP,
            {"resources": "app", "manifest": {}},
            keep_data=True,
            keep_dependencies=True,
            keep_specific=[],
        )
        assert result.status == (200 if uninstalled else 400)
        if uninstalled:
            if write_fails:
                assert write.call_count == 1
                assert store.works_now(grant_id)  # The stale record still says active.
            assert len(running.stops) == 1
            assert (await running.answer())["status"] == "cancelled"
            assert real.app[STORE_KEY].live == {}
        else:
            assert running.stops == []
            answer = await running.release()
            if older_install:
                # The turn ran to its end; its grant is the replaced install's, which is
                # handed nothing any more.
                assert answer["incomplete_details"] == {"reason": "grant_unverified"}
                assert answer["output"] == []
            else:
                assert answer["status"] == "completed"
    finally:
        real.turn.release.set()
        await asyncio.gather(running.asking, return_exceptions=True)


@pytest.mark.asyncio
async def test_disable_stops_its_turn_even_when_the_pause_write_fails(real, store, monkeypatch):
    from test_crew_api_response_cancel import _running

    from kiro_crew.apps.host_exec_grants import revoke_host_exec
    from kiro_crew.apps.routes_enable import _stop_crew_api_turns

    grant_id = _on(store)
    token = _tok(store)
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)

    async def ask(client):
        response = await client.post(
            "/v1/responses", headers=_bearer(token), json={"model": "alpha", "input": "Wait"}
        )
        return response, await response.json()

    running = await _running(real, ask)
    write = Mock(side_effect=OSError("grant write failed"))
    monkeypatch.setattr(store, "_write", write)
    try:
        assert revoke_host_exec(APP)
        crew_api_grant.after_record_write(APP, False)
        assert write.call_count == 1
        assert store.works_now(grant_id)
        await _stop_crew_api_turns(SimpleNamespace(app=real.app), APP)
        assert len(running.stops) == 1
        assert (await running.answer())["status"] == "cancelled"
    finally:
        real.turn.release.set()
        await asyncio.gather(running.asking, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["update", "register", "auto-update"])
@pytest.mark.parametrize("outcome", ["empty", "narrow", "write-failed", "rollback", "paused"])
async def test_manifest_change_stops_only_a_committed_ended_grant(
    real, store, monkeypatch, tmp_path, change, outcome
):
    from aiohttp.test_utils import make_mocked_request
    from app_manager_helpers import _make_app_source
    from test_crew_api_response_cancel import _running

    from kiro_crew.apps import manager, permissions_waiting_note, routes
    from kiro_crew.dashboard.crew_api_response_records import STORE_KEY

    config = crew_api_grant_turn.KiroCrewConfig()
    config.agent.apps_allow_third_party = True
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: config)
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    source = _make_app_source(tmp_path / "v1", name=APP, permissions={"crewApi": ALL})
    assert manager.install_app(source).ok
    assert manager.enable_app(APP).ok
    grant_id = crew_api_grant.installed_grant_id(APP)
    assert grant_id is not None
    token = _tok(store)
    scopes = ALL if outcome == "paused" else ["responses:write"] if outcome == "narrow" else []
    replacement = _make_app_source(
        tmp_path / "v2",
        name=APP,
        version="1.1.0",
        permissions={"crewApi": scopes, "sessionApproval": outcome == "paused"},
    )
    manifest = json.loads((replacement / "app.json").read_text(encoding="utf-8"))

    # Keep the real manager transaction and grant hook; stub unrelated runtime work.
    monkeypatch.setattr(routes, "stop_app_backend", lambda name: None)
    monkeypatch.setattr(routes, "_deregister_app_off_loop", AsyncMock())
    monkeypatch.setattr(routes, "_app_may_run_after_install", AsyncMock(return_value=False))
    monkeypatch.setattr(routes, "_restore_app_after_failed_update", AsyncMock(return_value=None))
    monkeypatch.setattr(routes, "_refuse_while_startup_hook_runs", AsyncMock(return_value=None))
    monkeypatch.setattr(permissions_waiting_note, "snapshot", AsyncMock(return_value=None))
    monkeypatch.setattr(permissions_waiting_note, "publish", AsyncMock())
    monkeypatch.setattr("kiro_crew.bot_chat_app_tools.after_app_change", AsyncMock())
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared.require_owner_dashboard_request",
        AsyncMock(return_value=None),
    )
    failed = []
    if outcome == "write-failed":
        monkeypatch.setattr(store, "_write", Mock(side_effect=OSError("grant write failed")))
    elif outcome == "rollback":
        write = manager.atomic_write

        def fail_once(path, text, *args, **kwargs):
            target = "app.json" if change == "register" else "installed.json"
            if path.name == target and not failed:
                failed.append(path)
                raise OSError("disk full")
            return write(path, text, *args, **kwargs)

        # The facade propagates this patch to every manager owner that binds it.
        monkeypatch.setattr(manager, "atomic_write", fail_once)

    async def ask(client):
        response = await client.post(
            "/v1/responses", headers=_bearer(token), json={"model": "alpha", "input": "Wait"}
        )
        return response, await response.json()

    if change == "auto-update":
        from kiro_crew.apps import auto_update

        # Keep the real update transaction; replace only source discovery and
        # unrelated background checks/notifications. No request reaches update_one.
        apply = routes.apply_app_update

        async def apply_source(name, **kwargs):
            return await apply(name, source=str(replacement), **kwargs)

        monkeypatch.setattr(routes, "apply_app_update", apply_source)
        monkeypatch.setattr(auto_update, "stop_reason", lambda: "")
        monkeypatch.setattr(auto_update, "restart_hold_reason", lambda: "")
        monkeypatch.setattr(auto_update, "memory_consent_reason", lambda name: "")
        monkeypatch.setattr(auto_update, "idle_reason", AsyncMock(return_value=""))
        monkeypatch.setattr(auto_update, "still_candidate_reason", lambda candidate: "")
        monkeypatch.setattr(auto_update, "record", Mock())
        monkeypatch.setattr(auto_update, "read_ledger", lambda: {})
        monkeypatch.setattr(auto_update, "deliver", Mock())

    running = await _running(real, ask)
    request = make_mocked_request("POST", "/", app=real.app, match_info={"name": APP})
    body = (
        {"source": str(replacement)}
        if change == "update"
        else {"name": APP, "version": "1.1.0", "displayName": "Notes", "manifest": manifest}
    )
    request.json = AsyncMock(return_value=body)
    try:
        if change == "auto-update":
            result = await auto_update.update_one(
                real.state, auto_update.Candidate(APP, "1.0.0", "1.1.0")
            )
            assert result == (
                auto_update.OUTCOME_FAILED
                if outcome == "rollback"
                else (
                    auto_update.OUTCOME_NEEDS_CONSENT
                    if outcome == "paused"
                    else auto_update.OUTCOME_UPDATED
                )
            )
        else:
            handler = (
                routes.handle_update_app if change == "update" else routes.handle_register_external
            )
            result = await handler(request)
            assert result.status == (
                400 if outcome == "rollback" else 200 if change == "update" else 201
            )
        if outcome == "write-failed":
            # The narrowing write failed: the record keeps its scopes, the owner's view
            # shows none, a new request is refused, and the running turn is stopped.
            assert store._load()["grants"][grant_id]["scopes"] == ALL
            assert store.works_now(grant_id)
            assert store.grant(grant_id)["scopes"] == []
            assert store.verify(token).scopes == frozenset()
            assert len(running.stops) == 1
            assert (await running.answer())["status"] == "cancelled"
            assert real.app[STORE_KEY].live == {}
        elif outcome == "empty" or (outcome == "paused" and change != "auto-update"):
            if outcome == "paused":
                assert store.grant(grant_id)["status"] == la.PAUSED
            else:
                assert not store.works_now(grant_id)
            assert len(running.stops) == 1
            assert (await running.answer())["status"] == "cancelled"
            assert real.app[STORE_KEY].live == {}
        else:
            if outcome == "rollback":
                assert failed
            assert store.works_now(grant_id)
            assert store.grant(grant_id)["scopes"] == (scopes if outcome == "narrow" else ALL)
            if outcome == "narrow":
                # The scope that lets the turn talk to its Bot is gone.
                await _assert_ended_unverified(running)
            else:
                assert running.stops == []
                assert (await running.release())["status"] == "completed"
    finally:
        real.turn.release.set()
        await asyncio.gather(running.asking, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["withdrawn", "unreadable", "unparsable", "record", "swap", "update", "held"]
)
async def test_the_sweep_stops_a_turn_only_when_the_approval_keeps_none_of_its_scopes(
    real, store, monkeypatch, tmp_path, case
):
    """The grant record stays active with its scopes and the App's requests get none.
    The running turn is stopped only when the approval was read and keeps none of
    them; an approval or record that cannot be read, an update's open swap, an update
    another process runs and a re-registration that can still roll back stop nothing."""
    from contextlib import nullcontext

    from app_manager_helpers import _make_app_source
    from test_crew_api_response_cancel import _running

    from kiro_crew.apps import manager
    from kiro_crew.dashboard.crew_api_response_cancel import stop_ended_grant_turns

    config = crew_api_grant_turn.KiroCrewConfig()
    config.agent.apps_allow_third_party = True
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: config)
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    source = _make_app_source(tmp_path / "v1", name=APP, permissions={"crewApi": ALL})
    assert manager.install_app(source).ok
    assert manager.enable_app(APP).ok
    grant_id = crew_api_grant.installed_grant_id(APP)
    assert grant_id is not None
    token = _tok(store)

    async def ask(client):
        response = await client.post(
            "/v1/responses", headers=_bearer(token), json={"model": "alpha", "input": "Wait"}
        )
        return response, await response.json()

    running = await _running(real, ask)
    manifest_path = manager.app_dir(APP) / "app.json"
    kept = manifest_path.read_text(encoding="utf-8")
    change: Any = nullcontext()
    if case == "withdrawn":
        # The manifest still declares the scopes; the owner's approval keeps none.
        grants = manager._read_approved_grants(APP) or {}
        manager._write_approved_grants(APP, {**grants, crew_api_grant.GRANT_FAMILY: []})
    elif case == "unreadable":
        unreadable = Mock(side_effect=PermissionError("approval unavailable"))
        monkeypatch.setattr(protected_app_state, "read_grants_text", unreadable)
    elif case == "unparsable":
        monkeypatch.setattr(protected_app_state, "read_grants_text", lambda name: "{not json")
    elif case == "record":
        monkeypatch.setattr(manager, "_read_installed", lambda name, **kwargs: None)
    elif case == "swap":
        change = manager._tree_swap(APP)
    elif case == "update":
        # Another process's update holds the App's update marker, not this one's swap.
        change = manager._UpdateMarker.hold(APP)
    else:
        change = crew_api_grant.held_until_commit(APP)
    try:
        with change:
            if case in ("swap", "update", "held"):
                # The new manifest declares no scope while the change can still roll back.
                bare = {**json.loads(kept), "permissions": {}}
                manifest_path.write_text(json.dumps(bare), encoding="utf-8")
            assert store.works_now(grant_id)
            assert store.verify(token).scopes == frozenset()
            stopped = await stop_ended_grant_turns(real.state)
            manifest_path.write_text(kept, encoding="utf-8")
        if case == "withdrawn":
            assert stopped == 1
            assert (await running.answer())["status"] == "cancelled"
        else:
            assert stopped == 0
            assert running.stops == []
            answer = await running.release()
            if case in ("unreadable", "unparsable", "record"):
                # Never settled: the turn ran to its end, and its text is not handed to a
                # grant that cannot be verified.
                assert answer["incomplete_details"] == {"reason": "grant_unverified"}
                assert answer["output"] == []
            else:
                assert answer["status"] == "completed"
    finally:
        real.turn.release.set()
        await asyncio.gather(running.asking, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["update", "register"])
async def test_a_sweep_that_raises_keeps_the_committed_change_a_success(
    real, store, monkeypatch, tmp_path, change
):
    from aiohttp.test_utils import make_mocked_request
    from app_manager_helpers import _make_app_source

    from kiro_crew.apps import manager, permissions_waiting_note, routes
    from kiro_crew.dashboard import crew_api_response_cancel

    config = crew_api_grant_turn.KiroCrewConfig()
    config.agent.apps_allow_third_party = True
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: config)
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    source = _make_app_source(tmp_path / "v1", name=APP, permissions={"crewApi": ALL})
    assert manager.install_app(source).ok
    assert manager.enable_app(APP).ok
    replacement = _make_app_source(
        tmp_path / "v2", name=APP, version="1.1.0", permissions={"crewApi": ["responses:write"]}
    )
    manifest = json.loads((replacement / "app.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(routes, "stop_app_backend", lambda name: None)
    monkeypatch.setattr(routes, "_deregister_app_off_loop", AsyncMock())
    monkeypatch.setattr(routes, "_app_may_run_after_install", AsyncMock(return_value=False))
    monkeypatch.setattr(routes, "_restore_app_after_failed_update", AsyncMock(return_value=None))
    monkeypatch.setattr(routes, "_refuse_while_startup_hook_runs", AsyncMock(return_value=None))
    monkeypatch.setattr(permissions_waiting_note, "snapshot", AsyncMock(return_value=None))
    monkeypatch.setattr(permissions_waiting_note, "publish", AsyncMock())
    monkeypatch.setattr("kiro_crew.bot_chat_app_tools.after_app_change", AsyncMock())
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared.require_owner_dashboard_request",
        AsyncMock(return_value=None),
    )
    sweep = AsyncMock(side_effect=OSError("the grant record cannot be read"))
    monkeypatch.setattr(crew_api_response_cancel, "stop_ended_grant_turns", sweep)
    request = make_mocked_request("POST", "/", app=real.app, match_info={"name": APP})
    body = (
        {"source": str(replacement)}
        if change == "update"
        else {"name": APP, "version": "1.1.0", "displayName": "Notes", "manifest": manifest}
    )
    request.json = AsyncMock(return_value=body)
    handler = routes.handle_update_app if change == "update" else routes.handle_register_external
    result = await handler(request)
    assert result.status == (200 if change == "update" else 201)
    sweep.assert_awaited_once()
    assert manager.get_app(APP)["version"] == "1.1.0"


@pytest.mark.asyncio
@pytest.mark.parametrize("enable_case", ["same", "replace", "on-enable-failed"])
async def test_enable_stops_only_the_older_install_grant(
    real, store, monkeypatch, tmp_path, enable_case
):
    from aiohttp.test_utils import make_mocked_request
    from app_manager_helpers import _make_app_source
    from test_crew_api_response_cancel import _running

    from kiro_crew.apps import manager, permissions_waiting_note, routes
    from kiro_crew.apps.bridges_register import RegistrationResult

    config = crew_api_grant_turn.KiroCrewConfig()
    config.agent.apps_allow_third_party = True
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: config)
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    source = _make_app_source(tmp_path / "source", name=APP, permissions={"crewApi": ALL})
    assert manager.install_app(source).ok
    assert manager.enable_app(APP).ok
    grant_id = crew_api_grant.installed_grant_id(APP)
    token = _tok(store)
    # ``_register_app_off_loop`` answers a RegistrationResult, whose ``left_out``
    # the enable route reads.
    monkeypatch.setattr(
        routes, "_register_app_off_loop", AsyncMock(return_value=RegistrationResult())
    )
    monkeypatch.setattr(routes, "start_app_backend", lambda name: None)
    monkeypatch.setattr(routes, "_backend_platform_refusal", AsyncMock(return_value=None))
    monkeypatch.setattr(
        routes,
        "_run_on_enable_script",
        AsyncMock(
            return_value=(
                ({"output": "failed"}, True) if enable_case == "on-enable-failed" else (None, False)
            )
        ),
    )
    monkeypatch.setattr(routes, "stop_app_backend", lambda name: None)
    monkeypatch.setattr(routes, "_deregister_app_off_loop", AsyncMock())
    monkeypatch.setattr(permissions_waiting_note, "publish", AsyncMock())
    monkeypatch.setattr("kiro_crew.bot_chat_app_tools.after_app_change", AsyncMock())
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared.require_owner_dashboard_request",
        AsyncMock(return_value=None),
    )

    async def ask(client):
        response = await client.post(
            "/v1/responses", headers=_bearer(token), json={"model": "alpha", "input": "Wait"}
        )
        return response, await response.json()

    running = await _running(real, ask)
    request = make_mocked_request("POST", "/", app=real.app, match_info={"name": APP})
    try:
        if enable_case == "replace":
            # A replacement install has a new secret before its owner enables it.
            protected_app_state.write_secret(APP, f"secret-of-{APP}-replacement")
        result = await routes.handle_enable_app(request)
        assert result.status == (400 if enable_case == "on-enable-failed" else 200)
        current = crew_api_grant.installed_grant_id(APP)
        if enable_case == "replace":
            assert current is not None and current != grant_id
            assert not store.works_now(grant_id)
            assert len(running.stops) == 1
            assert (await running.answer())["status"] == "cancelled"
        elif enable_case == "on-enable-failed":
            assert current == grant_id
            assert store.grant(grant_id)["status"] == la.PAUSED
            assert len(running.stops) == 1
            assert (await running.answer())["status"] == "cancelled"
        else:
            assert current == grant_id
            assert store.works_now(grant_id)
            assert running.stops == []
            assert (await running.release())["status"] == "completed"
    finally:
        real.turn.release.set()
        await asyncio.gather(running.asking, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("outcome", ["empty", "narrow", "rollback"])
async def test_registry_reinstall_stops_only_a_committed_ended_grant(
    real, store, monkeypatch, tmp_path, stream, outcome
):
    from aiohttp.test_utils import make_mocked_request
    from app_manager_helpers import _make_app_source
    from test_crew_api_response_cancel import _running

    from kiro_crew.apps import manager, permissions_waiting_note, routes
    from kiro_crew.apps.bridges import RegistrationResult

    config = crew_api_grant_turn.KiroCrewConfig()
    config.agent.apps_allow_third_party = True
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: config)
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    source = _make_app_source(tmp_path / "v1", name=APP, permissions={"crewApi": ALL})
    assert manager.install_app(source).ok
    assert manager.enable_app(APP).ok
    grant_id = crew_api_grant.installed_grant_id(APP)
    token = _tok(store)
    scopes = ["responses:write"] if outcome == "narrow" else []
    replacement = _make_app_source(
        tmp_path / "v2", name=APP, version="1.1.0", permissions={"crewApi": scopes}
    )

    async def reinstall(*args, **kwargs):
        # The registry pipeline chooses update_app for an existing managed App.
        return (await asyncio.to_thread(manager.update_app, replacement)).to_dict()

    monkeypatch.setattr(routes, "_reinstall_from_registry", reinstall)
    monkeypatch.setattr(routes, "_app_may_run_after_install", AsyncMock(return_value=False))
    monkeypatch.setattr(
        routes,
        "_suspend_app_for_session_approval_reconsent",
        AsyncMock(return_value=RegistrationResult()),
    )
    monkeypatch.setattr(routes, "_reach_bot_chats", AsyncMock())
    monkeypatch.setattr(permissions_waiting_note, "snapshot", AsyncMock(return_value=None))
    monkeypatch.setattr(permissions_waiting_note, "publish", AsyncMock())
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared.require_owner_dashboard_request",
        AsyncMock(return_value=None),
    )
    failed = []
    if outcome == "rollback":
        write = manager.atomic_write

        def fail_once(path, text, *args, **kwargs):
            if path.name == "installed.json" and not failed:
                failed.append(path)
                raise OSError("disk full")
            return write(path, text, *args, **kwargs)

        monkeypatch.setattr(manager, "atomic_write", fail_once)
    if stream:
        response = SimpleNamespace(
            status=200, prepare=AsyncMock(), write=AsyncMock(), write_eof=AsyncMock()
        )
        monkeypatch.setattr(
            routes,
            "web",
            SimpleNamespace(
                StreamResponse=lambda **kwargs: response, json_response=web.json_response
            ),
        )

    async def ask(client):
        response = await client.post(
            "/v1/responses", headers=_bearer(token), json={"model": "alpha", "input": "Wait"}
        )
        return response, await response.json()

    running = await _running(real, ask)
    request = make_mocked_request("POST", "/", app=real.app)
    request.json = AsyncMock(return_value={"name": APP})
    try:
        handler = (
            routes.handle_registry_install_stream if stream else routes.handle_registry_install
        )
        result = await handler(request)
        assert result.status == (200 if stream else 400 if outcome == "rollback" else 201)
        if outcome == "empty":
            assert not store.works_now(grant_id)
            assert len(running.stops) == 1
            assert (await running.answer())["status"] == "cancelled"
        else:
            if outcome == "rollback":
                assert failed
            assert store.works_now(grant_id)
            assert store.grant(grant_id)["scopes"] == (scopes if outcome == "narrow" else ALL)
            if outcome == "narrow":
                # The scope that lets the turn talk to its Bot is gone.
                await _assert_ended_unverified(running)
            else:
                assert running.stops == []
                assert (await running.release())["status"] == "completed"
    finally:
        real.turn.release.set()
        await asyncio.gather(running.asking, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["late-failure", "cancelled"])
@pytest.mark.parametrize("entry", ["install", "stream", "update", "auto-update", "register"])
async def test_a_version_that_landed_stops_the_turns_of_the_grant_it_ended(
    real, store, monkeypatch, tmp_path, entry, ending
):
    """The new version is in place and asks for no Crew API scope. The turn that runs on
    the old grant stops although the update then failed or was cancelled, and the
    failure is still the answer."""
    from aiohttp.test_utils import make_mocked_request
    from app_manager_helpers import _make_app_source
    from test_crew_api_response_cancel import _running

    from kiro_crew.apps import auto_update, manager, permissions_waiting_note, routes

    config = crew_api_grant_turn.KiroCrewConfig()
    config.agent.apps_allow_third_party = True
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: config)
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    source = _make_app_source(tmp_path / "v1", name=APP, permissions={"crewApi": ALL})
    assert manager.install_app(source).ok
    assert manager.enable_app(APP).ok
    grant_id = crew_api_grant.installed_grant_id(APP)
    token = _tok(store)
    replacement = _make_app_source(
        tmp_path / "v2", name=APP, version="1.1.0", permissions={"crewApi": []}
    )

    async def landed(*_args, **_kwargs):
        assert (await asyncio.to_thread(manager.update_app, replacement)).ok
        if ending == "cancelled":
            raise asyncio.CancelledError()
        return {"ok": False, "name": APP, "error": "failed late", "version_landed": True}

    async def landed_update(*_args, **_kwargs):
        return 400, await landed()

    calling: list[asyncio.Task] = []
    loop = asyncio.get_running_loop()
    register = routes.register_external_app

    def landed_registration(**kwargs):
        if ending == "cancelled":
            # It lands while this worker runs, and the worker goes on.
            sent = threading.Event()
            loop.call_soon_threadsafe(lambda: (calling[0].cancel(), sent.set()))
            assert sent.wait(30)
        result = register(**kwargs)
        assert result.record_written, result.error
        return replace(result, ok=False, error="failed late")

    refreshed = Mock()
    monkeypatch.setattr(routes, "refresh_app_config_keys", refreshed)
    monkeypatch.setattr(routes, "register_external_app", landed_registration)
    monkeypatch.setattr(routes, "_reinstall_from_registry", landed)
    monkeypatch.setattr(routes, "apply_app_update", landed_update)
    monkeypatch.setattr(permissions_waiting_note, "snapshot", AsyncMock(return_value=None))
    monkeypatch.setattr(permissions_waiting_note, "publish", AsyncMock())
    monkeypatch.setattr("kiro_crew.bot_chat_app_tools.after_app_change", AsyncMock())
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared.require_owner_dashboard_request",
        AsyncMock(return_value=None),
    )
    for name in ("stop_reason", "restart_hold_reason"):
        monkeypatch.setattr(auto_update, name, lambda: "")
    monkeypatch.setattr(auto_update, "memory_consent_reason", lambda name: "")
    monkeypatch.setattr(auto_update, "idle_reason", AsyncMock(return_value=""))
    monkeypatch.setattr(auto_update, "record", Mock())
    monkeypatch.setattr(auto_update, "read_ledger", lambda: {})
    monkeypatch.setattr(auto_update, "deliver", Mock())
    response = SimpleNamespace(
        status=200, prepare=AsyncMock(), write=AsyncMock(), write_eof=AsyncMock()
    )
    if entry == "stream":
        monkeypatch.setattr(
            routes,
            "web",
            SimpleNamespace(
                StreamResponse=lambda **kwargs: response, json_response=web.json_response
            ),
        )

    async def ask(client):
        response = await client.post(
            "/v1/responses", headers=_bearer(token), json={"model": "alpha", "input": "Wait"}
        )
        return response, await response.json()

    running = await _running(real, ask)
    request = make_mocked_request("POST", "/", app=real.app, match_info={"name": APP})
    body = {} if entry == "update" else {"name": APP}
    if entry == "register":
        manifest = json.loads((replacement / "app.json").read_text(encoding="utf-8"))
        body |= {"version": "1.1.0", "displayName": "Notes", "manifest": manifest}
    request.json = AsyncMock(return_value=body)

    async def call():
        if entry == "auto-update":
            candidate = auto_update.Candidate(APP, "1.0.0", "1.1.0")
            return await auto_update.update_one(real.state, candidate)
        handler = {
            "install": routes.handle_registry_install,
            "stream": routes.handle_registry_install_stream,
            "update": routes.handle_update_app,
            "register": routes.handle_register_external,
        }[entry]
        return await handler(request)

    try:
        if ending == "cancelled":
            # The stream runs its install in a task and ends its own response.
            calling.append(asyncio.create_task(call()))
            (answer,) = await asyncio.gather(*calling, return_exceptions=True)
            assert entry == "stream" or isinstance(answer, asyncio.CancelledError)
        else:
            answer = await call()
            if entry == "auto-update":
                assert answer == auto_update.OUTCOME_UPDATED
            elif entry == "stream":
                sent = b"".join(c.args[0] for c in response.write.await_args_list)
                assert b"failed late" in sent
            else:
                assert answer.status == 400
                assert "failed late" in json.loads(answer.text)["error"]
        if entry == "register":
            # What reads the new manifest follows it, after a cancel too.
            refreshed.assert_called_once_with()
        assert not store.works_now(grant_id)
        assert len(running.stops) == 1
        assert (await running.answer())["status"] == "cancelled"
    finally:
        real.turn.release.set()
        await asyncio.gather(running.asking, return_exceptions=True)


# ── the install identity ──────────────────────────────────────────────────────


def test_no_route_returns_the_install_identity_and_the_grant_never_holds_the_secret(store):
    from kiro_crew.dashboard.crew_api_grant_requests import _grant as owner_row
    from kiro_crew.dashboard.crew_api_grant_self import grant_self

    grant_id = _on(store, APP)
    identity = crew_api_grant.install_of(APP)
    secret = protected_app_state.read_secret(APP)
    record = store._path.read_text(encoding="utf-8")
    assert identity in record and secret not in record
    views = store.grants()
    shown = json.dumps([owner_row(v) for v in views] + [grant_self(v) for v in views])
    assert grant_id in shown
    assert identity not in shown and secret not in shown
    assert "install" not in {key for v in views for key in v}


@pytest.mark.asyncio
async def test_an_app_whose_folder_is_gone_is_refused_before_the_start_reconcile(
    real, store, monkeypatch
):
    """The App's folder goes away while its secret and enable marker stay, and the
    start's reconcile, which runs after the listener binds, has not reached it yet: its
    old token and the exchange are refused as a paused App's, and the grant is kept for
    the reconcile to revoke."""
    import shutil

    from kiro_crew.apps import manager

    gid = _on(store, APP)
    token = _tok(store, APP)
    resp = await real.get("/v1/conversations", headers=_bearer(token))
    assert resp.status == 200
    held = Mock()
    monkeypatch.setattr(crew_api_grant, "reconcile_at_start", held)
    shutil.rmtree(manager.app_dir(APP))
    resp = await real.get("/v1/conversations", headers=_bearer(token))
    assert resp.status == 403 and (await resp.json())["error"]["code"] == "grant_paused"
    with pytest.raises(installed.NoInstalledGrant) as refused:
        installed.access_token(store, APP, ISSUER)
    assert refused.value.reason == installed.PAUSED
    held.assert_not_called()
    assert store.grant(gid)["status"] == la.ACTIVE


@pytest.mark.asyncio
async def test_a_secret_rotation_that_is_not_a_reinstall_does_not_strand_the_grant_silently(
    real, store, monkeypatch
):
    """No path on main rotates a stored secret without a reinstall; if one did, the
    grant's token is refused at once, the exchange says to turn the App off and on,
    the next start revokes the grant with an audit row, and the next enable makes a new
    one."""
    old = _on(store, APP)
    token = _tok(store, APP)
    protected_app_state.write_secret(APP, f"secret-of-{APP}-rotated")
    assert store.verify(token).paused is True
    resp = await real.get("/v1/conversations", headers=_bearer(token))
    assert resp.status == 403 and (await resp.json())["error"]["code"] == "grant_paused"
    with pytest.raises(installed.NoInstalledGrant) as refused:
        installed.access_token(store, APP, ISSUER)
    assert refused.value.reason == installed.NO_GRANT
    rows = Mock(spec=["log_api_access"])
    monkeypatch.setattr(installed, "sel", lambda: rows)
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)
    # The Apps here have a folder and no install record; the start reads one.
    monkeypatch.setattr("kiro_crew.apps.manager._read_installed", lambda name: Mock())
    crew_api_grant.reconcile_at_start()
    assert store.grant(old) is None
    row = rows.log_api_access.call_args.kwargs
    assert (row["operation"], row["outcome"]) == ("local_auth.installed.revoke", "revoked")
    assert _on(store, APP) != old


@pytest.mark.asyncio
async def test_preview_off_stops_installed_turn_through_config_watch(real, store, monkeypatch):
    from test_crew_api_response_cancel import _running

    from kiro_crew.config import live
    from kiro_crew.config.live import ConfigChange
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.server import _register_config_watch

    _on(store)
    token = _tok(store)
    before = KiroCrewConfig()
    before.dashboard.feature_previews[crew_api_grant.PREVIEW_NAME] = True
    after = KiroCrewConfig()
    after.dashboard.feature_previews[crew_api_grant.PREVIEW_NAME] = False
    current = before
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: current)
    preview_on = edition_locks.preview_on
    monkeypatch.setattr(
        edition_locks,
        "preview_on",
        lambda name, cfg=None: (
            current.dashboard.feature_previews.get(name, False)
            if name == crew_api_grant.PREVIEW_NAME
            else preview_on(name, cfg)
        ),
    )
    monkeypatch.setattr(live, "_WATCH", live.ConfigWatch())
    app = web.Application()
    real.state.crons = None
    _register_config_watch(app, real.state, None)

    async def ask(client):
        response = await client.post(
            "/v1/responses", headers=_bearer(token), json={"model": "alpha", "input": "Wait"}
        )
        return response, await response.json()

    running = await _running(real, ask)
    try:
        current = after
        change = ConfigChange(
            old=before,
            new=after,
            changed=frozenset({"dashboard.feature_previews.installed_app_crew_api"}),
        )
        # Drive all matching registered callbacks, as the watcher does. Keeping
        # this independent of the applier name catches missing registration too.
        for sub in app["config_watch_subscriptions"]:
            if "dashboard.feature_previews" not in sub.prefixes:
                continue
            callback = sub.callback()
            assert callback is not None
            result = callback(change)
            if asyncio.iscoroutine(result):
                await result
        assert len(running.stops) == 1
        assert (await running.answer())["status"] == "cancelled"
    finally:
        real.turn.release.set()
        await asyncio.gather(running.asking, return_exceptions=True)
