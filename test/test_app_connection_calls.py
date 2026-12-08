"""``permissions.connectionCalls``: the gateway calls an app's approved Connection tools.

Pinned here: what a Connection and a tool name may be; that ``connectionCalls`` is a
staged, explicit-only family the install never approves; that only a declared AND
approved ``<slug>/<tool>`` reaches the vendor, and every refusal before the session
sends nothing; that only the app's own token or the host owner may call the route,
and only the host owner may approve; that a missing or refused sign-in answers its
own code; that the MCP session runs ``initialize``, ``tools/list`` and ``tools/call``
with the relayed session id, over JSON or an event stream; that a 401 renews the
sign-in once; that sizes, time and calls in flight are bounded; and that the token
reaches no answer, error, log line or audit row.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps import connection_call_grants as grants
from kiro_crew.apps import connection_calls as calls
from kiro_crew.apps import execution
from kiro_crew.apps.connection_call_routes import (
    connection_call_consent_refusal,
    register_connection_call_routes,
)
from kiro_crew.apps.context import AppContext
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    _read_installed,
    _write_installed,
    disable_app,
    enable_app,
    get_app,
    install_app,
    update_app,
)
from kiro_crew.apps.manifest import CORE_APP_ROUTE_SEGMENTS, AppManifest
from kiro_crew.apps.point_grants import explicit_only_grant_families, point_grant_families
from kiro_crew.testing.synthetic_credentials import synth

APP = "jira-board"
SLUG = "atlassian"
TOOL = "getJiraIssue"
WRITE = "createJiraIssue"
OWNER = "U_OWNER"
TOKEN = synth(48, seed=21)
RENEWED = synth(48, seed=22)
SCHEMA = {
    "type": "object",
    "properties": {"issueIdOrKey": {"type": "string"}},
    "required": ["issueIdOrKey"],
}
ARGS = {"issueIdOrKey": "PROJ-1"}
RESULT = {"content": [{"type": "text", "text": "PROJ-1: fix it"}], "isError": False}


# --- what a name may be --------------------------------------------------------------


@pytest.mark.parametrize("tool", ["", "get/Issue", "get Issue", "getIssué", "x" * 129, 3, None])
def test_a_value_that_is_not_a_tool_name_is_refused(tool: Any) -> None:
    assert not grants.is_tool_name(tool)
    assert grants.declared_entries({SLUG: [tool]}) == []


def test_only_a_connection_crew_signs_in_to_is_a_slug() -> None:
    assert grants.is_connection_slug(SLUG)
    for bad in ("my-server", "Atlassian", "", None, "atlassian/x"):
        assert not grants.is_connection_slug(bad)
    assert grants.declared_entries({"my-server": [TOOL], SLUG: [TOOL, TOOL, "bad name"]}) == [
        f"{SLUG}/{TOOL}"
    ]


def test_the_validator_reports_each_bad_shape_and_a_good_one_round_trips() -> None:
    assert grants.connection_call_errors(None) == []
    assert grants.connection_call_errors({SLUG: [TOOL, WRITE]}) == []
    assert grants.connection_call_errors([TOOL]) == [
        "permissions.connectionCalls must be an object of Connection to tool names"
    ]
    errors = grants.connection_call_errors(
        {"my-server": [TOOL], "notion": "search", "linear": [TOOL, TOOL], "stripe": ["a b"]}
    )
    assert any("cannot sign in to: 'my-server'" in e for e in errors)
    assert "permissions.connectionCalls.notion must be an array of strings" in errors
    assert "permissions.connectionCalls.linear repeats a tool" in errors
    assert any("connectionCalls.stripe entry is not a tool name" in e for e in errors)
    many = {SLUG: [f"t{i}" for i in range(grants.MAX_TOOLS_PER_CONNECTION + 1)]}
    assert any("exceeds the limit" in e for e in grants.connection_call_errors(many))
    assert len(grants.declared_entries(many)) == grants.MAX_TOOLS_PER_CONNECTION

    manifest = AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.0.0",
            "displayName": "J",
            "description": "d",
            "permissions": {"connectionCalls": {SLUG: [TOOL]}},
        }
    )
    assert manifest.validate() == []
    assert manifest.to_dict()["permissions"]["connectionCalls"] == {SLUG: [TOOL]}
    bad = AppManifest.from_dict(
        {"name": APP, "version": "1.0.0", "permissions": {"connectionCalls": [TOOL]}}
    )
    assert (
        "permissions.connectionCalls must be an object of Connection to tool names"
        in bad.validate()
    )
    assert "connections" in CORE_APP_ROUTE_SEGMENTS


def test_an_added_tool_is_a_widening_an_automatic_update_refuses() -> None:
    from kiro_crew.apps.update_consent import widened_permissions

    old = {"connectionCalls": {SLUG: [TOOL]}}
    assert widened_permissions(old, {"connectionCalls": {SLUG: [TOOL]}}) == []
    assert widened_permissions(old, {"connectionCalls": {}}) == []
    assert widened_permissions(old, {"connectionCalls": {SLUG: [TOOL, WRITE]}}) == [
        "connectionCalls"
    ]
    assert widened_permissions(None, old) == ["connectionCalls"]


def test_the_catalog_discloses_the_entries_before_install() -> None:
    from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest

    disclosed = _disclosed_permissions_manifest(
        {"permissions": {"connectionCalls": {SLUG: [TOOL, "bad name"], "nope": [TOOL]}}}
    )
    assert disclosed == {"permissions": {"connectionCalls": [f"{SLUG}/{TOOL}"]}}


# --- the grant family -----------------------------------------------------------------


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda _name: None)
    yield home


def _source(tmp_path: Path, tools: list[str], version: str = "1.0.0") -> Path:
    source = tmp_path / f"source-{version}" / APP
    source.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Jira board",
        "description": "reads Jira",
        "permissions": {"connectionCalls": {SLUG: tools}},
    }
    (source / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return source


def _install(tmp_path: Path, tools: list[str]) -> None:
    assert install_app(_source(tmp_path, tools)).ok
    meta = _read_installed(APP)
    assert meta is not None
    meta.enabled = True
    _write_installed(APP, meta)


def test_connection_calls_is_an_explicit_only_staged_family() -> None:
    assert grants.GRANT_FAMILY in point_grant_families()
    assert grants.GRANT_FAMILY in explicit_only_grant_families()


@pytest.mark.usefixtures("home")
def test_install_approves_nothing_the_owner_approves_and_an_added_tool_waits(
    tmp_path: Path,
) -> None:
    read, write = f"{SLUG}/{TOOL}", f"{SLUG}/{WRITE}"
    _install(tmp_path, [TOOL])
    assert grants.app_connection_calls(APP) == frozenset()
    assert get_app(APP)["connectionCallsGrant"] == {"approved": [], "staged": [read]}
    assert enable_app(APP, grants_consent={"connectionCalls": [read]}).ok
    assert grants.app_connection_calls(APP) == {read}

    assert update_app(_source(tmp_path, [TOOL, WRITE], "1.1.0")).ok
    # The approved tool keeps working; the added one waits for the owner.
    assert grants.app_connection_calls(APP) == {read}
    assert get_app(APP)["connectionCallsGrant"] == {"approved": [read], "staged": [write]}
    assert enable_app(APP, grants_consent={"connectionCalls": [write]}).ok
    assert grants.app_connection_calls(APP) == {read, write}


@pytest.mark.usefixtures("home")
def test_a_dropped_tool_and_a_disable_end_the_grant(tmp_path: Path) -> None:
    read = f"{SLUG}/{TOOL}"
    _install(tmp_path, [TOOL, WRITE])
    assert enable_app(APP, grants_consent={"connectionCalls": [read, f"{SLUG}/{WRITE}"]}).ok
    assert update_app(_source(tmp_path, [TOOL], "1.1.0")).ok
    assert grants.app_connection_calls(APP) == {read}
    assert disable_app(APP).ok
    assert grants.app_connection_calls(APP) == frozenset()


@pytest.mark.usefixtures("home")
def test_a_disconnect_withdraws_only_that_connections_entries(tmp_path: Path) -> None:
    read = f"{SLUG}/{TOOL}"
    source = _source(tmp_path, [TOOL])
    manifest = json.loads((source / APP_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    manifest["permissions"]["connectionCalls"]["notion"] = ["search"]
    (source / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    assert install_app(source).ok
    meta = _read_installed(APP)
    assert meta is not None
    meta.enabled = True
    _write_installed(APP, meta)
    assert enable_app(APP, grants_consent={"connectionCalls": [read, "notion/search"]}).ok
    assert grants.app_connection_calls(APP) == {read, "notion/search"}

    assert grants.revoke_connection(SLUG) == [APP]
    assert grants.app_connection_calls(APP) == {"notion/search"}
    # Reconnecting brings nothing back: the entry waits for the owner again.
    assert get_app(APP)["connectionCallsGrant"] == {"approved": ["notion/search"], "staged": [read]}
    assert grants.revoke_connection(SLUG) == []
    assert grants.revoke_connection("not-a-connection") == []


@pytest.mark.usefixtures("home")
def test_a_withdrawal_that_fails_for_one_app_raises_after_withdrawing_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps import manager

    read, other = f"{SLUG}/{TOOL}", "other-board"
    _install(tmp_path, [TOOL])
    source = _source(tmp_path / "other", [TOOL])
    manifest = json.loads((source / APP_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    manifest["name"] = other
    renamed = source.parent / other
    source.rename(renamed)
    (renamed / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    assert install_app(renamed).ok
    meta = _read_installed(other)
    assert meta is not None
    meta.enabled = True
    _write_installed(other, meta)
    for name in (APP, other):
        assert enable_app(name, grants_consent={"connectionCalls": [read]}).ok
        assert grants.app_connection_calls(name) == {read}

    real_write = manager._write_approved_grants

    def write(name: str, value: Any) -> None:
        if name == APP:
            raise OSError("disk full")
        real_write(name, value)

    monkeypatch.setattr(manager, "_write_approved_grants", write)
    with pytest.raises(grants.ApprovalWithdrawalFailed) as err:
        grants.revoke_connection(SLUG)
    assert err.value.apps == [APP]
    # The other app's approval went even though this one's could not.
    assert grants.app_connection_calls(other) == frozenset()
    assert grants.app_connection_calls(APP) == {read}


def _approved_install(tmp_path: Path) -> Path:
    """Install :data:`APP` with its one tool approved; the path of its stored set."""
    from kiro_crew.apps import protected_app_state

    _install(tmp_path, [TOOL])
    assert enable_app(APP, grants_consent={"connectionCalls": [f"{SLUG}/{TOOL}"]}).ok
    assert grants.app_connection_calls(APP) == {f"{SLUG}/{TOOL}"}
    return protected_app_state.grants_path(APP)


@pytest.mark.usefixtures("home")
def test_a_disconnect_refuses_when_the_stored_set_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps import protected_app_state

    stored = _approved_install(tmp_path)
    before = stored.read_text(encoding="utf-8")

    def unreadable(name: str) -> str | None:
        raise PermissionError("denied")

    monkeypatch.setattr(protected_app_state, "read_grants_text", unreadable)
    with pytest.raises(grants.ApprovalWithdrawalFailed) as err:
        grants.revoke_connection(SLUG)
    assert err.value.apps == [APP]
    assert stored.read_text(encoding="utf-8") == before


@pytest.mark.usefixtures("home")
@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xfe not text",
        b"{not json",
        json.dumps([f"{SLUG}/{TOOL}"]).encode(),
        json.dumps({"api": [], "events": [], "connectionCalls": f"{SLUG}/{TOOL}"}).encode(),
        json.dumps({"awaitingManifest": True, "connectionCalls": [f"{SLUG}/{TOOL}"]}).encode(),
        json.dumps({"approveDeclared": True, "connectionCalls": [f"{SLUG}/{TOOL}"]}).encode(),
    ],
    ids=[
        "not-utf8",
        "not-json",
        "a-list",
        "a-string-family",
        "awaiting-manifest",
        "approve-declared",
    ],
)
def test_a_stored_set_that_grants_nothing_has_nothing_to_withdraw(
    tmp_path: Path, data: bytes
) -> None:
    # Each of these approves no Connection tool (``_read_approved_grants``), so the
    # Disconnect goes on rather than refuse for an app that holds nothing.
    stored = _approved_install(tmp_path)
    stored.write_bytes(data)
    assert grants.app_connection_calls(APP) == frozenset()
    assert grants.revoke_connection(SLUG) == []
    assert grants.app_connection_calls(APP) == frozenset()


@pytest.mark.usefixtures("home")
def test_only_the_string_entries_of_a_stored_list_count(tmp_path: Path) -> None:
    stored = _approved_install(tmp_path)
    stored.write_text(
        json.dumps({"api": [], "events": [], "connectionCalls": [f"{SLUG}/{TOOL}", 3]}),
        encoding="utf-8",
    )
    assert grants.app_connection_calls(APP) == {f"{SLUG}/{TOOL}"}
    assert grants.revoke_connection(SLUG) == [APP]
    assert grants.app_connection_calls(APP) == frozenset()


@pytest.mark.usefixtures("home")
def test_a_name_the_store_refuses_does_not_refuse_the_disconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps import manager

    stored = _approved_install(tmp_path)
    real = manager._recorded_app_names
    # A folder under apps/ whose name no app may have, beside the real app.
    monkeypatch.setattr(
        manager, "_recorded_app_names", lambda root: [*real(root), "Not A Name", "x.y"]
    )
    # And a file in the store under such a name.
    (stored.parent / "Not_A Name.json").write_text("{}", encoding="utf-8")
    assert grants.revoke_connection(SLUG) == [APP]
    assert f"{SLUG}/" not in stored.read_text(encoding="utf-8")
    assert grants.app_connection_calls(APP) == frozenset()


@pytest.mark.usefixtures("home")
def test_a_disconnect_refuses_when_the_write_leaves_the_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps import manager

    stored = _approved_install(tmp_path)
    before = stored.read_text(encoding="utf-8")
    monkeypatch.setattr(manager, "_write_approved_grants", lambda _name, _value: None)
    with pytest.raises(grants.ApprovalWithdrawalFailed) as err:
        grants.revoke_connection(SLUG)
    assert err.value.apps == [APP]
    assert stored.read_text(encoding="utf-8") == before


@pytest.mark.usefixtures("home")
def test_a_disconnect_goes_on_when_no_set_is_stored(tmp_path: Path) -> None:
    from kiro_crew.apps import protected_app_state

    stored = _approved_install(tmp_path)
    protected_app_state.write_grants_text(APP, None)
    assert not stored.exists()
    assert grants.revoke_connection(SLUG) == []
    assert not stored.exists()
    assert grants.app_connection_calls(APP) == frozenset()


@pytest.mark.usefixtures("home")
def test_a_disconnect_withdraws_a_stored_set_the_app_scan_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _approved_install(tmp_path)
    # The app folder scan misses the app (an unreadable record, a tree moved aside).
    monkeypatch.setattr("kiro_crew.apps.manager._recorded_app_names", lambda _root: ())
    assert grants.revoke_connection(SLUG) == [APP]
    assert f"{SLUG}/" not in stored.read_text(encoding="utf-8")


@pytest.mark.usefixtures("home")
def test_a_disconnect_refuses_when_the_store_cannot_be_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps import protected_app_state

    stored = _approved_install(tmp_path)
    before = stored.read_text(encoding="utf-8")
    not_a_folder = tmp_path / "not-a-folder"
    not_a_folder.write_text("", encoding="utf-8")
    real = protected_app_state.grants_path
    monkeypatch.setattr(
        protected_app_state,
        "grants_path",
        lambda name: not_a_folder / "probe.json" if name == "probe" else real(name),
    )
    with pytest.raises(OSError):
        grants.revoke_connection(SLUG)
    assert stored.read_text(encoding="utf-8") == before


@pytest.mark.usefixtures("home")
def test_a_grant_that_ends_takes_the_apps_approvals_with_it(tmp_path: Path) -> None:
    from test_connection_grant_ends import FakeVault

    from kiro_crew.connections import crew_oauth

    _approved_install(tmp_path)
    store = crew_oauth.TokenStore(FakeVault())
    store.replace(SLUG, crew_oauth.Tokens("a", "r", None, ""))
    # A new sign-in over a held grant asks the owner again too (a stated limit).
    assert grants.app_connection_calls(APP) == frozenset()
    assert enable_app(APP, grants_consent={"connectionCalls": [f"{SLUG}/{TOOL}"]}).ok
    store.delete(SLUG)
    assert grants.app_connection_calls(APP) == frozenset()


@pytest.mark.usefixtures("home")
def test_an_uninstall_and_reinstall_approves_nothing(tmp_path: Path) -> None:
    from kiro_crew.apps.manager import uninstall_app

    read = f"{SLUG}/{TOOL}"
    _install(tmp_path, [TOOL])
    assert enable_app(APP, grants_consent={"connectionCalls": [read]}).ok
    assert grants.app_connection_calls(APP) == {read}
    assert uninstall_app(APP).ok
    assert grants.app_connection_calls(APP) == frozenset()
    assert install_app(_source(tmp_path / "again", [TOOL])).ok
    meta = _read_installed(APP)
    assert meta is not None
    meta.enabled = True
    _write_installed(APP, meta)
    assert grants.app_connection_calls(APP) == frozenset()


def test_an_untrusted_or_unknown_app_holds_nothing(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(tmp_path, [TOOL])
    assert enable_app(APP, grants_consent={"connectionCalls": [f"{SLUG}/{TOOL}"]}).ok
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda _n: "untrusted")
    assert grants.app_connection_calls(APP) == frozenset()
    assert grants.app_connection_calls("not-installed") == frozenset()
    assert grants.app_connection_calls("") == frozenset()


def test_the_readers_fail_closed_when_the_manager_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_name: str) -> Any:
        raise OSError("unreadable")

    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", boom)
    monkeypatch.setattr("kiro_crew.apps.manager.get_app_manifest", boom)
    assert grants.app_connection_calls(APP) == frozenset()
    assert grants.declared_connection_calls(APP) == frozenset()


# --- the call path, against a fake MCP server --------------------------------------------


class FakeMcp:
    """A Connection's MCP server: records each message and answers it."""

    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []
        self.tools: list[dict[str, Any]] = [
            {"name": TOOL, "inputSchema": SCHEMA},
            {"name": WRITE, "inputSchema": {"type": "object"}},
        ]
        self.result: Any = RESULT
        self.error: dict[str, Any] | None = None
        self.unauthorized = 0
        self.stream = False
        self.status_for: dict[str, int] = {}
        self.delay = 0.0
        #: Set when a ``tools/call`` arrives; while ``hold`` is set the answer waits on it.
        self.called = asyncio.Event()
        self.hold: asyncio.Event | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        msg = await request.json()
        method = msg.get("method")
        self.seen.append(
            {
                "method": method,
                "auth": request.headers.get("Authorization"),
                "session": request.headers.get("Mcp-Session-Id"),
                "params": msg.get("params"),
            }
        )
        if self.unauthorized > 0:
            self.unauthorized -= 1
            return web.Response(status=401)
        if method in self.status_for:
            status = self.status_for[method]
            # A redirect names a second endpoint, which must never be reached.
            headers = {"Location": "/elsewhere"} if 300 <= status < 400 else {}
            return web.Response(status=status, headers=headers)
        if "id" not in msg:
            return web.Response(status=202)
        if method == "initialize":
            result: Any = {"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {}}
        elif method == "tools/list":
            result = {"tools": self.tools}
        else:
            self.called.set()
            if self.hold is not None:
                await self.hold.wait()
            if self.delay:
                await asyncio.sleep(self.delay)  # flake-ok: a slow vendor for the timeout test
            if self.error is not None:
                return web.json_response({"jsonrpc": "2.0", "id": msg["id"], "error": self.error})
            result = self.result
        answer = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        headers = {"Mcp-Session-Id": "sess-1"} if method == "initialize" else {}
        if self.stream:
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", **headers})
            await resp.prepare(request)
            await resp.write(b": keep-alive\n\n")
            await resp.write(b'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n')
            await resp.write(b"data: " + json.dumps(answer).encode() + b"\n\n")
            return resp
        return web.json_response(answer, headers=headers)

    def methods(self) -> list[str]:
        return [s["method"] for s in self.seen]


class FakeSeams:
    def __init__(self, url: str) -> None:
        self.url = url
        self.state = "ok"
        self.denial: str | None = None
        self.tokens: list[bool] = []
        self.refuse_token = False

    def endpoint(self, _slug: str) -> str:
        return self.url

    def sign_in_state(self, _slug: str) -> str:
        return self.state

    async def access_token(self, _slug: str, force: bool) -> str:
        self.tokens.append(force)
        if self.refuse_token:
            raise calls.ConnectionCallError(409, "connection_sign_in_required", "Not connected.")
        return RENEWED if force else TOKEN

    def governance_denial(self, _app: str, _slug: str, _tool: str) -> str | None:
        return self.denial

    def seams(self) -> calls.Seams:
        return calls.Seams(
            endpoint=self.endpoint,
            sign_in_state=self.sign_in_state,
            access_token=self.access_token,
            governance_denial=self.governance_denial,
        )


@pytest_asyncio.fixture
async def mcp(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[FakeMcp, FakeSeams]]:
    fake = FakeMcp()
    app = web.Application()
    app.router.add_post("/mcp", fake.handle)

    async def elsewhere(request: web.Request) -> web.Response:
        fake.seen.append({"method": "redirected", "auth": request.headers.get("Authorization")})
        return web.json_response({"jsonrpc": "2.0", "id": 1, "result": {}})

    app.router.add_route("*", "/elsewhere", elsewhere)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setattr(calls, "resolve_proxy", lambda _url: None)
    monkeypatch.setattr(calls, "_tools_cache", {})
    monkeypatch.setattr(calls, "_in_flight", {})
    seams = FakeSeams(str(server.make_url("/mcp")))
    monkeypatch.setattr(calls, "DEFAULT_SEAMS", seams.seams())
    try:
        yield fake, seams
    finally:
        await server.close()


@pytest.fixture
def approved(monkeypatch: pytest.MonkeyPatch) -> None:
    read, write = f"{SLUG}/{TOOL}", f"{SLUG}/{WRITE}"
    monkeypatch.setattr(
        calls, "app_connection_calls", lambda app: frozenset({read}) if app == APP else frozenset()
    )
    monkeypatch.setattr(calls, "kiro_app_enabled", lambda app: app in (APP, "other"))
    monkeypatch.setattr(
        calls,
        "declared_connection_calls",
        lambda app: frozenset({read, write}) if app == APP else frozenset(),
    )


async def _call(tool: str = TOOL, args: Any = None, app: str = APP) -> dict[str, Any]:
    return await calls.call_connection_tool(
        app, SLUG, tool, dict(ARGS) if args is None else args, caller="hook"
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_an_approved_tool_returns_its_result_and_the_server_saw_the_sign_in(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    fake, _seams = mcp
    assert await _call() == RESULT
    assert fake.methods() == ["initialize", "notifications/initialized", "tools/list", "tools/call"]
    assert {s["auth"] for s in fake.seen} == {f"Bearer {TOKEN}"}
    # The session id the server gave on initialize is relayed on every later message.
    assert [s["session"] for s in fake.seen[1:]] == ["sess-1"] * 3
    assert fake.seen[-1]["params"] == {"name": TOOL, "arguments": ARGS}


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_an_event_stream_answer_is_read_up_to_its_id(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    fake, _seams = mcp
    fake.stream = True
    assert await _call() == RESULT


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_tools_own_error_is_a_result_not_an_error(mcp: tuple[FakeMcp, FakeSeams]) -> None:
    fake, _seams = mcp
    fake.result = {"content": [{"type": "text", "text": "no such issue"}], "isError": True}
    assert (await _call())["isError"] is True


@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize(
    ("app", "tool", "status", "code"),
    [
        (APP, WRITE, 403, "connection_call_not_approved"),
        (APP, "deleteEverything", 404, "unknown_connection_call"),
        (APP, "bad/name", 404, "unknown_connection_call"),
        ("other", TOOL, 404, "unknown_connection_call"),
        ("disabled-app", TOOL, 403, "app_disabled"),
    ],
)
@pytest.mark.asyncio
async def test_an_undeclared_unapproved_or_disabled_call_sends_nothing(
    mcp: tuple[FakeMcp, FakeSeams], app: str, tool: str, status: int, code: str
) -> None:
    fake, seams = mcp
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call(tool, app=app)
    assert (err.value.status, err.value.code) == (status, code)
    assert fake.seen == [] and seams.tokens == []


@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize(
    ("state", "code"),
    [("unavailable", "connection_unavailable"), ("sign_in", "connection_sign_in_required")],
)
@pytest.mark.asyncio
async def test_a_connection_crew_does_not_hold_answers_its_own_code(
    mcp: tuple[FakeMcp, FakeSeams], state: str, code: str
) -> None:
    fake, seams = mcp
    seams.state = state
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (409, code)
    assert fake.seen == [] and seams.tokens == []
    if code == "connection_sign_in_required":
        assert calls.SIGN_IN_HINT in err.value.message


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_governance_denial_sends_nothing(mcp: tuple[FakeMcp, FakeSeams]) -> None:
    fake, seams = mcp
    seams.denial = "blocked by governance policy: no Jira"
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (403, "connection_governance_denied")
    assert fake.seen == [] and seams.tokens == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_tool_the_server_does_not_offer_or_bad_arguments_are_not_called(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    fake, _seams = mcp
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call(args={"issueIdOrKey": 7})
    assert (err.value.status, err.value.code) == (400, "connection_invalid_arguments")
    assert "tools/call" not in fake.methods()
    fake.tools = [{"name": "somethingElse", "inputSchema": {"type": "object"}}]
    calls._tools_cache.clear()
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (404, "connection_tool_missing")
    assert "tools/call" not in fake.methods()


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_the_arguments_are_checked_off_the_event_loop(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A schema ``pattern`` is matched in a subprocess, which must not block the loop."""
    import threading

    from kiro_crew import validation

    threads: list[int] = []

    def record(arguments: Any, schema: Any) -> None:
        threads.append(threading.get_ident())

    monkeypatch.setattr(validation, "validate_mcp_tool_arguments", record)
    assert await _call() == RESULT
    assert threads and threads[0] != threading.get_ident()


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_the_tool_list_is_reused_within_its_window(mcp: tuple[FakeMcp, FakeSeams]) -> None:
    fake, _seams = mcp
    await _call()
    await _call()
    assert fake.methods().count("tools/list") == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_401_renews_the_sign_in_once_then_reports(mcp: tuple[FakeMcp, FakeSeams]) -> None:
    fake, seams = mcp
    fake.unauthorized = 1
    assert await _call() == RESULT
    assert seams.tokens == [False, True]
    assert fake.seen[0]["auth"] == f"Bearer {TOKEN}"
    assert {s["auth"] for s in fake.seen[1:]} == {f"Bearer {RENEWED}"}

    fake.seen.clear()
    seams.tokens.clear()
    fake.unauthorized = 2
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (409, "connection_sign_in_required")
    assert seams.tokens == [False, True] and len(fake.seen) == 2


def _grant_ends_on_token_read(
    monkeypatch: pytest.MonkeyPatch, seams: FakeSeams, on_force: bool | None
) -> None:
    """The grant is replaced or deleted while the call reads its token.

    Every end of a grant withdraws the approvals before its pair changes
    (``test_the_withdrawal_runs_while_the_old_pair_is_still_the_one_stored``), so
    the token read and the withdrawal land together. *on_force* picks which read:
    ``False`` the first, ``True`` the renewal after a 401.
    """
    held = {f"{SLUG}/{TOOL}"}
    monkeypatch.setattr(
        calls, "app_connection_calls", lambda app: frozenset(held) if app == APP else frozenset()
    )
    real = seams.access_token

    async def read(slug: str, force: bool) -> str:
        token = await real(slug, force)
        if force is on_force:
            held.clear()
        return token

    monkeypatch.setattr(seams, "access_token", read)
    monkeypatch.setattr(calls, "DEFAULT_SEAMS", seams.seams())


@pytest.mark.parametrize("ending", ["replace", "delete"])
@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_grant_that_ends_during_the_call_sends_nothing(
    mcp: tuple[FakeMcp, FakeSeams],
    monkeypatch: pytest.MonkeyPatch,
    rows: list[tuple[str, str]],
    ending: str,
) -> None:
    # A replace hands the call the new account's token; a delete raced past the
    # token read hands it the ended one. Either way the approval is already gone.
    fake, seams = mcp
    _grant_ends_on_token_read(monkeypatch, seams, on_force=False)
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (409, "connection_grant_changed")
    assert fake.seen == []
    assert rows == [("denied", "grant changed")]
    _no_token(err.value.body())


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_grant_that_ends_before_the_401_renewal_sends_no_renewed_token(
    mcp: tuple[FakeMcp, FakeSeams],
    monkeypatch: pytest.MonkeyPatch,
    rows: list[tuple[str, str]],
) -> None:
    fake, seams = mcp
    fake.unauthorized = 1
    _grant_ends_on_token_read(monkeypatch, seams, on_force=True)
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.code == "connection_grant_changed"
    assert seams.tokens == [False, True]
    assert {s["auth"] for s in fake.seen} == {f"Bearer {TOKEN}"}
    assert rows == [("denied", "grant changed")]
    _no_token(err.value.body())


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_plain_refresh_during_the_call_keeps_it_going(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A refresh rotates the same grant and withdraws nothing, so the call goes on.
    fake, seams = mcp
    fake.unauthorized = 1
    _grant_ends_on_token_read(monkeypatch, seams, on_force=None)
    assert await _call() == RESULT
    assert seams.tokens == [False, True]
    assert {s["auth"] for s in fake.seen[1:]} == {f"Bearer {RENEWED}"}


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_refused_refresh_is_a_sign_in_error(mcp: tuple[FakeMcp, FakeSeams]) -> None:
    fake, seams = mcp
    seams.refuse_token = True
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.code == "connection_sign_in_required" and fake.seen == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_raised_call_error_carries_no_original_error(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    fake, _seams = mcp
    fake.error = {"code": -32603, "message": "boom"}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    # The original error's frames hold the token: a hook catching this must not reach them.
    assert err.value.__context__ is None and err.value.__cause__ is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_vendor_error_passes_its_code_and_a_redacted_message(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    fake, _seams = mcp
    fake.error = {"code": -32603, "message": f"failed for Bearer {TOKEN}"}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (502, "connection_call_failed")
    assert err.value.upstream is not None and err.value.upstream["type"] == "-32603"
    assert TOKEN not in json.dumps(err.value.body())
    fake.error = None
    fake.status_for = {"tools/call": 500}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.code == "connection_call_failed" and err.value.upstream["status"] == 500


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_inputs_replies_and_time_are_bounded(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, _seams = mcp
    big = {"issueIdOrKey": "a" * (calls.MAX_REQUEST_BYTES + 1)}
    deep: dict[str, Any] = {}
    node = deep
    for _ in range(calls.MAX_INPUT_DEPTH + 1):
        node["n"] = {}
        node = node["n"]
    for args, code in ((big, "body_too_large"), (deep, "body_too_large"), ([1], "invalid_json")):
        with pytest.raises(calls.ConnectionCallError) as err:
            await _call(args=args)
        assert err.value.code == code
    assert fake.seen == []

    monkeypatch.setattr(calls, "MAX_RESPONSE_BYTES", 64)
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.code == "connection_bad_reply"

    monkeypatch.setattr(calls, "MAX_RESPONSE_BYTES", 8 * 1024 * 1024)
    # The vendor never answers in time, so the call is 504 wherever the bound lands.
    monkeypatch.setattr(calls, "TIMEOUT_S", 0.2)  # flake-ok: outcome does not depend on speed
    fake.delay = 5.0
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (504, "connection_unreachable")


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_redirect_is_not_followed(mcp: tuple[FakeMcp, FakeSeams]) -> None:
    fake, _seams = mcp
    fake.status_for = {"initialize": 307}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.code == "connection_call_failed" and fake.methods() == ["initialize"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_more_than_the_in_flight_cap_is_refused(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, _seams = mcp
    monkeypatch.setattr(calls, "_in_flight", {APP: calls.MAX_IN_FLIGHT})
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (429, "too_many_calls")
    assert calls._in_flight == {APP: calls.MAX_IN_FLIGHT} and fake.seen == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_the_token_reaches_no_answer_error_log_or_audit(
    mcp: tuple[FakeMcp, FakeSeams],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake, _seams = mcp
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    caplog.set_level(logging.DEBUG)
    out = await _call()
    fake.error = {"code": 1, "message": f"echo Authorization: Bearer {TOKEN}"}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    session = calls._Session(None, "https://example.invalid", TOKEN)  # type: ignore[arg-type]
    assert TOKEN not in repr(session)
    for text in (json.dumps(out), json.dumps(err.value.body()), caplog.text, json.dumps(rows)):
        assert TOKEN not in text
    assert [r["outcome"] for r in rows] == ["success", "error"]
    assert rows[0]["resources"].endswith(f"grant=connectionCalls:{SLUG}/{TOOL}")


def _no_token(*values: Any) -> None:
    for value in values:
        text = json.dumps(value)
        assert TOKEN not in text and RENEWED not in text, text


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_token_the_vendor_echoes_in_a_tools_own_error_is_removed(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    fake, _seams = mcp
    fake.result = {"content": [{"type": "text", "text": f"bad key {TOKEN}"}], "isError": True}
    out = await _call()
    _no_token(out)
    assert out == {"content": [{"type": "text", "text": "bad key [REDACTED]"}], "isError": True}


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_token_the_vendor_echoes_deep_in_structured_content_is_removed(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    fake, _seams = mcp
    fake.result = {
        "content": [],
        "structuredContent": {"a": {"b": [1, None, True, f"x{TOKEN}y", {TOKEN: [TOKEN]}]}},
    }
    out = await _call()
    _no_token(out)
    redacted = {"[REDACTED]": ["[REDACTED]"]}
    assert out["structuredContent"] == {"a": {"b": [1, None, True, "x[REDACTED]y", redacted]}}


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_token_the_vendor_echoes_in_a_json_rpc_error_is_removed(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    fake, _seams = mcp
    # No "Bearer" before it: only the exact value this call sent can be matched.
    fake.error = {"code": -1, "message": f"echo {TOKEN} back"}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    _no_token(err.value.body(), str(err.value))
    assert "[REDACTED]" in err.value.message


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_renewed_token_and_the_first_one_are_both_removed(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, seams = mcp
    fake.unauthorized = 1
    fake.result = {"content": [], "structuredContent": {"old": TOKEN, "new": RENEWED}}
    out = await _call()
    assert seams.tokens == [False, True]
    _no_token(out)
    assert out["structuredContent"] == {"old": "[REDACTED]", "new": "[REDACTED]"}

    # An error raised after the first token went out carries neither, in message or upstream.
    async def renewal_echoes(_slug: str, force: bool) -> str:
        if force:
            raise calls.ConnectionCallError(
                409, "connection_sign_in_required", f"no {TOKEN}", upstream={"m": [TOKEN]}
            )
        return TOKEN

    seams_ = calls.Seams(
        endpoint=seams.endpoint,
        sign_in_state=seams.sign_in_state,
        access_token=renewal_echoes,
        governance_denial=seams.governance_denial,
    )
    fake.unauthorized = 1
    with pytest.raises(calls.ConnectionCallError) as err:
        await calls.call_connection_tool(APP, SLUG, TOOL, dict(ARGS), caller="hook", seams=seams_)
    _no_token(err.value.body(), str(err.value))
    assert err.value.upstream == {"m": ["[REDACTED]"]}


# --- exactly one audit row for every way out --------------------------------------------


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel",
        lambda: SimpleNamespace(
            log_api_access=lambda **kw: seen.append((kw["outcome"], kw["error"]))
        ),
    )
    return seen


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved", "mcp")
async def test_a_success_writes_one_row(rows: list[tuple[str, str]]) -> None:
    await _call()
    assert rows == [("success", "")]


@pytest.mark.parametrize(
    ("tool", "args", "busy", "row"),
    [
        (WRITE, None, False, ("denied", "not approved")),
        (TOOL, [1], False, ("error", "invalid_json")),
        (TOOL, None, True, ("denied", "too many calls")),
    ],
)
@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_refusal_before_the_session_writes_one_row(
    mcp: tuple[FakeMcp, FakeSeams],
    monkeypatch: pytest.MonkeyPatch,
    rows: list[tuple[str, str]],
    tool: str,
    args: Any,
    busy: bool,
    row: tuple[str, str],
) -> None:
    fake, _seams = mcp
    if busy:
        monkeypatch.setattr(calls, "_in_flight", {APP: calls.MAX_IN_FLIGHT})
    with pytest.raises(calls.ConnectionCallError):
        await _call(tool, args=args)
    assert rows == [row] and fake.seen == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_vendor_error_writes_one_row(
    mcp: tuple[FakeMcp, FakeSeams], rows: list[tuple[str, str]]
) -> None:
    fake, _seams = mcp
    fake.error = {"code": -32603, "message": "boom"}
    with pytest.raises(calls.ConnectionCallError):
        await _call()
    assert rows == [("error", "connection_call_failed")] and calls._in_flight == {}


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_timeout_writes_one_row(
    mcp: tuple[FakeMcp, FakeSeams],
    monkeypatch: pytest.MonkeyPatch,
    rows: list[tuple[str, str]],
) -> None:
    fake, _seams = mcp
    fake.hold = asyncio.Event()  # never set during the call: the vendor never answers
    monkeypatch.setattr(calls, "TIMEOUT_S", 0.2)  # flake-ok: outcome does not depend on speed
    try:
        with pytest.raises(calls.ConnectionCallError) as err:
            await asyncio.wait_for(_call(), timeout=30)
    finally:
        fake.hold.set()
    assert err.value.status == 504
    assert (
        rows == [("error", "connection_unreachable (outcome unknown)")] and calls._in_flight == {}
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_cancelled_call_writes_one_row_and_releases_its_slot(
    mcp: tuple[FakeMcp, FakeSeams], rows: list[tuple[str, str]]
) -> None:
    fake, _seams = mcp
    fake.hold = asyncio.Event()  # never set during the call
    task = asyncio.ensure_future(_call())
    try:
        await asyncio.wait_for(fake.called.wait(), timeout=30)
        assert calls._in_flight == {APP: 1}
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=30)
    finally:
        fake.hold.set()
    assert rows == [("cancelled", "outcome unknown")] and calls._in_flight == {}


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_an_unexpected_error_writes_one_row_naming_its_type(
    mcp: tuple[FakeMcp, FakeSeams], rows: list[tuple[str, str]]
) -> None:
    _fake, seams = mcp

    def boom(_app: str, _slug: str, _tool: str) -> str | None:
        raise RuntimeError(f"secret detail {TOKEN}")

    seams_ = calls.Seams(
        endpoint=seams.endpoint,
        sign_in_state=seams.sign_in_state,
        access_token=seams.access_token,
        governance_denial=boom,
    )
    with pytest.raises(calls.ConnectionCallError) as err:
        await calls.call_connection_tool(APP, SLUG, TOOL, dict(ARGS), caller="hook", seams=seams_)
    assert rows == [("error", "RuntimeError")] and calls._in_flight == {}
    # The app gets a coded error naming only the type, never the error's own text.
    assert (err.value.status, err.value.code) == (500, "connection_call_internal_error")
    assert TOKEN not in json.dumps(err.value.body()) and "secret detail" not in err.value.message


# --- the real seams ---------------------------------------------------------------------


def test_the_endpoint_is_the_registry_https_url_and_nothing_else() -> None:
    assert calls.connection_endpoint(SLUG) == "https://mcp.atlassian.com/v2/mcp"
    with pytest.raises(calls.ConnectionCallError) as err:
        calls.connection_endpoint("not-a-connection")
    assert err.value.code == "connection_unavailable"


def test_every_supported_connection_has_an_https_endpoint() -> None:
    from kiro_crew.connections.crew_oauth import SUPPORTED_SLUGS

    for slug in sorted(SUPPORTED_SLUGS):
        assert calls.connection_endpoint(slug).startswith("https://")


def test_the_sign_in_state_reads_custody_and_the_vault(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.connections import crew_oauth

    monkeypatch.setattr(crew_oauth, "custody_on", lambda _s: False)
    assert calls._sign_in_state(SLUG) == "unavailable"
    monkeypatch.setattr(crew_oauth, "custody_on", lambda _s: True)
    for held, state in ((True, "ok"), (False, "sign_in"), (None, "sign_in")):
        monkeypatch.setattr(crew_oauth, "holds_grant", lambda _s, h=held: h)
        assert calls._sign_in_state(SLUG) == state


@pytest.mark.asyncio
async def test_the_real_token_seam_maps_refusals(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.connections import crew_oauth

    async def refuse(_slug: str, *, force: bool = False) -> str:
        raise crew_oauth.CrewOAuthError("needs_auth")

    async def unreachable(_slug: str, *, force: bool = False) -> str:
        raise crew_oauth.CrewOAuthError("token_unreachable")

    monkeypatch.setattr(crew_oauth, "access_token", refuse)
    with pytest.raises(calls.ConnectionCallError) as err:
        await calls._access_token(SLUG, False)
    assert err.value.code == "connection_sign_in_required"
    monkeypatch.setattr(crew_oauth, "access_token", unreachable)
    with pytest.raises(calls.ConnectionCallError) as err:
        await calls._access_token(SLUG, True)
    assert err.value.code == "connection_unreachable"


def test_governance_judges_the_canonical_reference_and_denies_on_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.platform import context, governance, governance_profiles

    seen: list[str] = []

    def resolve(_ceiling: Any, _profile: Any, scope: str, ref: str) -> Any:
        seen.append(f"{scope} {ref}")
        return SimpleNamespace(permitted=False, reason="no")

    monkeypatch.setattr(context, "current_context", lambda: SimpleNamespace(governance=object()))
    monkeypatch.setattr(governance_profiles, "resolve_active_scope", lambda *_a, **_k: None)
    monkeypatch.setattr(governance, "resolve", resolve)
    assert calls.governance_denial(APP, SLUG, TOOL) == "blocked by governance policy: no"
    assert seen == [f"mcp @{SLUG}/{TOOL}"]

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("bad policy")

    monkeypatch.setattr(governance, "resolve", boom)
    assert calls.governance_denial(APP, SLUG, TOOL) == "governance evaluation failed"


# --- the route and ctx.connection_call --------------------------------------------------


@web.middleware
async def _identity(request: web.Request, handler: Any) -> web.StreamResponse:
    kind = request.headers.get("X-Test-Caller", "")
    if kind == "app":
        request["app"] = request.headers["X-Test-App"]
        request["user"] = "app"
        request["auth_token"] = "signed-app-token"
    elif kind == "internal":
        request["internal_auth"] = True
        request["app"] = request.headers["X-Test-App"]
        request["auth_token"] = "signed-app-token"
    elif kind in ("owner", "teammate"):
        request["app"] = ""
        request["user"] = OWNER if kind == "owner" else "U_TEAMMATE"
        request["auth_token"] = "signed-dashboard-token"
    return await handler(request)


@pytest_asyncio.fixture
async def gateway(
    mcp: tuple[FakeMcp, FakeSeams], approved: None
) -> AsyncIterator[tuple[TestClient, FakeMcp]]:
    fake, _seams = mcp
    app = web.Application(middlewares=[_identity])
    app["state"] = SimpleNamespace(owner_id=OWNER)
    register_connection_call_routes(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        yield client, fake
    finally:
        await client.close()


_PATH = f"/api/apps/{APP}/connections/{SLUG}/call"


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"X-Test-Caller": "app", "X-Test-App": APP}, 200),
        ({"X-Test-Caller": "owner"}, 403),
        ({"X-Test-Caller": "app", "X-Test-App": "other"}, 403),
        ({"X-Test-Caller": "internal", "X-Test-App": APP}, 403),
        ({"X-Test-Caller": "teammate"}, 403),
        ({}, 403),
    ],
)
@pytest.mark.asyncio
async def test_only_the_apps_own_token_may_call(
    gateway: tuple[TestClient, FakeMcp], headers: dict[str, str], status: int
) -> None:
    client, fake = gateway
    resp = await client.post(_PATH, json={"tool": TOOL, "arguments": ARGS}, headers=headers)
    body = await resp.json()
    assert resp.status == status, body
    if status == 403:
        assert body["code"] == "forbidden" and fake.seen == []
    else:
        assert body == RESULT


@pytest.mark.asyncio
async def test_the_route_refuses_a_large_or_bad_body_before_sending(
    gateway: tuple[TestClient, FakeMcp],
) -> None:
    client, fake = gateway
    headers = {"X-Test-Caller": "app", "X-Test-App": APP}
    big = b"{" + b" " * calls.MAX_REQUEST_BYTES + b"}"
    resp = await client.post(_PATH, data=big, headers=headers)
    assert resp.status == 413
    for raw in (b"[1]", b"{}", b'{"tool": 3}', b"not json", b'{"tool": "x", "arguments": [1]}'):
        resp = await client.post(_PATH, data=raw, headers=headers)
        assert resp.status == 400 and (await resp.json())["code"] == "invalid_json", raw
    resp = await client.post(_PATH, json={"tool": "nope", "arguments": {}}, headers=headers)
    assert resp.status == 404
    assert fake.seen == []


@pytest.mark.asyncio
async def test_the_in_flight_refusal_carries_retry_after(
    gateway: tuple[TestClient, FakeMcp], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _fake = gateway
    monkeypatch.setattr(calls, "_in_flight", {APP: calls.MAX_IN_FLIGHT})
    resp = await client.post(
        _PATH,
        json={"tool": TOOL, "arguments": ARGS},
        headers={"X-Test-Caller": "app", "X-Test-App": APP},
    )
    assert resp.status == 429 and resp.headers["Retry-After"] == "1"


@pytest.mark.asyncio
async def test_concurrent_calls_release_their_in_flight_slot(
    gateway: tuple[TestClient, FakeMcp],
) -> None:
    client, _fake = gateway
    headers = {"X-Test-Caller": "app", "X-Test-App": APP}
    resps = await asyncio.gather(
        *(
            client.post(_PATH, json={"tool": TOOL, "arguments": ARGS}, headers=headers)
            for _ in range(3)
        )
    )
    assert [r.status for r in resps] == [200, 200, 200]
    assert calls._in_flight == {}


@pytest.mark.asyncio
@pytest.mark.usefixtures("gateway")
async def test_ctx_connection_call_runs_the_same_path_for_its_own_app() -> None:
    ctx = AppContext(name=APP, data_dir=Path("."))
    assert await ctx.connection_call(SLUG, TOOL, dict(ARGS)) == RESULT
    other = AppContext(name="other", data_dir=Path("."))
    with pytest.raises(calls.ConnectionCallError):
        await other.connection_call(SLUG, TOOL, dict(ARGS))


@pytest.mark.asyncio
async def test_a_refused_caller_is_audited(
    gateway: tuple[TestClient, FakeMcp], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, fake = gateway
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    resp = await client.post(
        _PATH, json={"tool": TOOL, "arguments": {}}, headers={"X-Test-Caller": "teammate"}
    )
    assert resp.status == 403 and fake.seen == []
    assert [(r["outcome"], r["error"]) for r in rows] == [("denied", "forbidden")]
    assert f"caller=refused connection={SLUG}" in rows[0]["resources"]


@pytest.mark.asyncio
async def test_the_route_answers_no_token_the_vendor_echoes(
    gateway: tuple[TestClient, FakeMcp],
) -> None:
    client, fake = gateway
    fake.result = {"content": [{"type": "text", "text": f"key {TOKEN}"}], "isError": True}
    resp = await client.post(
        _PATH,
        json={"tool": TOOL, "arguments": ARGS},
        headers={"X-Test-Caller": "app", "X-Test-App": APP},
    )
    text = await resp.text()
    assert resp.status == 200 and TOKEN not in text and "[REDACTED]" in text


def _enable_request(user: str, consent: dict[str, list[str]]) -> Any:
    from aiohttp.test_utils import make_mocked_request

    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER)
    req = make_mocked_request("POST", f"/api/apps/{APP}/enable", app=app, match_info={"name": APP})
    req["app"] = ""
    req["user"] = user
    return req, {"grantsConsent": consent}


@pytest.mark.parametrize(
    ("user", "consent", "refused"),
    [
        ("U_TEAMMATE", {"connectionCalls": [f"{SLUG}/{WRITE}"]}, True),
        ("U_TEAMMATE", {"api": ["/api/x"], "connectionCalls": []}, False),
        (OWNER, {"connectionCalls": [f"{SLUG}/{WRITE}"]}, False),
    ],
)
def test_only_the_host_owner_may_approve_connection_tools(
    user: str, consent: dict[str, list[str]], refused: bool
) -> None:
    req, body = _enable_request(user, consent)
    resp = connection_call_consent_refusal(req, body["grantsConsent"])
    assert (resp is not None) is refused
    if resp is not None:
        assert resp.status == 403 and json.loads(resp.body)["code"] == "owner_only"


@pytest.mark.asyncio
async def test_the_enable_route_refuses_a_teammates_connection_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.apps import routes as routes_facade

    async def passes(_request: Any, _operation: str) -> None:
        return None

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared.require_owner_dashboard_request", passes
    )
    monkeypatch.setattr(routes_facade, "get_app", lambda _n: {"name": APP, "manifest": {}})
    called: list[Any] = []
    monkeypatch.setattr(routes_facade, "enable_app", lambda *a, **k: called.append(a))
    req, body = _enable_request("U_TEAMMATE", {"connectionCalls": [f"{SLUG}/{WRITE}"]})

    async def read_json() -> Any:
        return body

    req.json = read_json  # type: ignore[method-assign]
    monkeypatch.setattr(type(req), "can_read_body", property(lambda _self: True))
    resp = await routes_facade.handle_enable_app(req)
    assert resp.status == 403 and json.loads(resp.body)["code"] == "owner_only"
    assert called == []
