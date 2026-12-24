"""An app's own session is held to the app's scope on the MCP server routes.

``PUT`` and ``DELETE /api/mcp/servers/{name}`` admit an internal caller that carries an
attested session key. When token auth attributes that session to an installed app (the
app's cron job, chat slot, sub-agent or workflow step: ``request["app"]``), the route
applies the app's ``permissions.api`` scope, as the app's token gets it: an app that has
not declared the route is refused before any write, with the app-scope check's audit row.
The person's sessions carry no app claim and keep their admission. These cases call the
handler with a constructed request against a really installed app; no server starts.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from handlers_mcp_coverage_helpers import sandbox_fixture  # noqa: F401
from handlers_mcp_coverage_helpers import _payload, _request
from yarl import URL

from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, enable_app, install_app
from kiro_crew.dashboard import token_auth
from kiro_crew.dashboard import token_auth_app_scope as scope_mod
from kiro_crew.dashboard.handlers import mcp as mcp_mod

_APP = "test-app"
_NAME = "newsrv"
_PATH = f"/api/mcp/servers/{_NAME}"
_BODY = {"command": "node", "args": ["server.js"]}
_ATTESTED_KEY = {"X-Session-Key": f"cron:job-of-{_APP}"}


@pytest.fixture(name="writes")
def writes_fixture(sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Every config the handler tried to write; the server to delete is already there."""
    monkeypatch.setattr(mcp_mod, "_agent_home_not_owned", lambda _name: None)
    sandbox.global_json.write_text(
        json.dumps({"mcpServers": {_NAME: {"command": "old"}}}), encoding="utf-8"
    )
    seen: list[dict] = []
    original = mcp_mod._write_mcp_json

    def _record(data: dict) -> None:
        seen.append(json.loads(json.dumps(data)))
        original(data)

    monkeypatch.setattr(mcp_mod, "_write_mcp_json", _record)
    return seen


@pytest.fixture(name="audit")
def audit_fixture(tmp_path, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """A data home with third-party apps allowed, fresh scope caches, and token auth's audit rows."""
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(scope_mod, "_app_perms_cache", {})
    monkeypatch.setattr(scope_mod, "_app_grant_facts", {})
    monkeypatch.setattr(scope_mod, "_app_perms_denied", set())
    events: list[dict] = []

    class _Audit:
        def log_api_access(self, **event):
            events.append(event)

    # Through the facade: more than one token-auth owner binds ``_sel_fn``.
    monkeypatch.setattr(token_auth, "_sel_fn", _Audit)
    return events


def _install(tmp_path, api: list[str]) -> None:
    src = tmp_path / "src" / _APP
    src.mkdir(parents=True)
    manifest = {
        "name": _APP,
        "version": "1.0.0",
        "displayName": "Test App",
        "description": "app session scope",
        "author": "tester",
        "permissions": {"api": api, "events": []},
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    assert install_app(src).ok
    assert enable_app(_APP).ok


def _call(method: str, claims: dict, headers: dict):
    request = _request(
        _BODY if method == "PUT" else None, match_info={"name": _NAME}, method=method
    )
    state = {"internal_auth": True, "peer_verified": True, **claims}
    request.get = lambda key, default=None: state.get(key, default)
    for hook, impl in (
        (request.__contains__, lambda key: key in state),
        (request.__getitem__, lambda key: state[key]),
    ):
        hook.side_effect = impl
    request.headers = dict(headers)
    request.path = _PATH
    request.rel_url = URL(_PATH)
    return mcp_mod.api_mcp_server_detail(request)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ("PUT", "DELETE"))
class TestAnAppsOwnSession:
    async def test_an_undeclared_route_is_refused_before_any_write(
        self, method, writes, audit, tmp_path
    ):
        _install(tmp_path, ["=/api/artifacts"])

        resp = await _call(method, {"app": _APP}, _ATTESTED_KEY)

        assert resp.status == 403, _payload(resp)
        assert _payload(resp)["code"] == "app_permission_not_declared"
        assert writes == []
        denied = [e for e in audit if e["operation"] == "app_scope_check"]
        assert [(e["outcome"], e["resources"]) for e in denied] == [("denied", _PATH)]

    async def test_a_declared_and_approved_route_still_writes(
        self, method, writes, audit, tmp_path
    ):
        """GUARD: the app the owner approved for the route keeps it."""
        _install(tmp_path, ["/api/mcp/servers"])

        resp = await _call(method, {"app": _APP}, _ATTESTED_KEY)

        assert resp.status == 200, _payload(resp)
        assert len(writes) == 1
        assert audit == []

    async def test_an_unattested_key_is_still_refused_as_before(
        self, method, writes, audit, tmp_path
    ):
        """GUARD: the attested-session gate answers first, as before."""
        _install(tmp_path, ["/api/mcp/servers"])

        resp = await _call(method, {"app": _APP, "peer_verified": False}, {})

        assert resp.status == 403, _payload(resp)
        assert _payload(resp)["code"] == "attested_session_required"
        assert writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ("PUT", "DELETE"))
class TestASessionNoAppOwns:
    async def test_the_persons_attested_session_still_writes(self, method, writes, audit):
        """GUARD: no app claim, no app scope."""
        resp = await _call(method, {}, {"X-Session-Key": "cron:the-persons-job"})

        assert resp.status == 200, _payload(resp)
        assert len(writes) == 1
        assert audit == []

    async def test_a_local_grants_session_is_left_as_it_was(self, method, writes, audit):
        """GUARD: a local grant declares no ``permissions.api``; its session is not held to one."""
        resp = await _call(method, {"app": "local-grant:g1"}, {"X-Session-Key": "resp-g-g1"})

        assert resp.status == 200, _payload(resp)
        assert len(writes) == 1
        assert audit == []
