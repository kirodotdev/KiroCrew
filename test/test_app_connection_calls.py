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
import dataclasses
import json
import logging
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps import connection_call_grants as grants
from kiro_crew.apps import connection_call_routes
from kiro_crew.apps import connection_calls as calls
from kiro_crew.apps import execution, mcp_reply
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
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until, finished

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


#: The id of the sign-in the tests hold for :data:`SLUG`, and of one that replaced it.
GRANT_A = "a" * 32
GRANT_B = "b" * 32


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> dict[str, str | None]:
    """The grant id Crew holds per Connection; set a value to ``None`` for "not connected"."""
    ids: dict[str, str | None] = {SLUG: GRANT_A, "notion": GRANT_A}
    monkeypatch.setattr(grants, "held_grant_id", lambda slug: ids.get(slug))
    monkeypatch.setattr(grants, "_crew_sign_in_on", lambda: True)
    monkeypatch.setattr(grants, "_owner_block", lambda _slug: None)
    return ids


def _approve(entries: list[str], shown: dict[str, str] | None = None) -> Any:
    """The owner's Approve on the app's page, sending the grant ids the page showed."""
    shown = {SLUG: GRANT_A} if shown is None else shown
    return enable_app(
        APP, grants_consent={"connectionCalls": entries}, connection_call_grants=shown
    )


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


@pytest.mark.usefixtures("home", "held")
def test_a_refused_connection_stores_no_agent_tool_approved_beside_it(tmp_path: Path) -> None:
    """One Approve can name both families: it stores both or neither."""
    from kiro_crew.apps.manager_records import _effective_approved_grants, grant_source

    source = _source(tmp_path, [TOOL])
    manifest = json.loads((source / APP_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    manifest["backend"] = {"entryPoint": "server.py", "port": "auto"}
    manifest["agentTools"] = {
        "route": "agent-tools",
        "tools": [
            {
                "name": "jira_board_note",
                "title": "Post a note",
                "description": "Post one note.",
                "inputSchema": {"type": "object", "properties": {}},
                "maxResultChars": 50,
            }
        ],
    }
    (source / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    (source / "server.py").write_text("", encoding="utf-8")
    assert install_app(source).ok
    consent = {
        "agentTools": grant_source(manifest)["agentTools"],
        "connectionCalls": [f"{SLUG}/{TOOL}"],
    }
    assert consent["agentTools"]

    def _stored() -> dict[str, list[str]]:
        approved = _effective_approved_grants(APP, _read_installed(APP))
        assert approved is not None
        return {family: approved[family] for family in consent}

    refused = enable_app(APP, grants_consent=consent, connection_call_grants={SLUG: GRANT_B})
    assert not refused.ok
    assert _stored() == {"agentTools": [], "connectionCalls": []}
    assert enable_app(APP, grants_consent=consent, connection_call_grants={SLUG: GRANT_A}).ok
    assert _stored() == consent


def test_connection_calls_is_an_explicit_only_staged_family() -> None:
    assert grants.GRANT_FAMILY in point_grant_families()
    assert grants.GRANT_FAMILY in explicit_only_grant_families()


def _row() -> dict[str, Any]:
    return dict(get_app(APP)["connectionCallsGrant"])


@pytest.mark.usefixtures("home", "held")
def test_install_approves_nothing_the_owner_approves_and_an_added_tool_waits(
    tmp_path: Path,
) -> None:
    read, write = f"{SLUG}/{TOOL}", f"{SLUG}/{WRITE}"
    _install(tmp_path, [TOOL])
    assert grants.app_connection_calls(APP) == frozenset()
    assert _row() == {
        "approved": [],
        "staged": [read],
        "grants": {SLUG: GRANT_A},
        "refused": [],
        "unreadable": [],
    }
    assert _approve([read]).ok
    assert grants.app_connection_calls(APP) == {read}
    assert grants.connection_call_bindings(APP) == {read: GRANT_A}

    assert update_app(_source(tmp_path, [TOOL, WRITE], "1.1.0")).ok
    # The approved tool keeps working; the added one waits for the owner.
    assert grants.app_connection_calls(APP) == {read}
    assert _row()["approved"] == [read] and _row()["staged"] == [write]
    assert _approve([write]).ok
    assert grants.app_connection_calls(APP) == {read, write}


@pytest.mark.usefixtures("home", "held")
def test_a_dropped_tool_and_a_disable_end_the_grant(tmp_path: Path) -> None:
    read = f"{SLUG}/{TOOL}"
    _install(tmp_path, [TOOL, WRITE])
    assert _approve([read, f"{SLUG}/{WRITE}"]).ok
    assert update_app(_source(tmp_path, [TOOL], "1.1.0")).ok
    assert grants.app_connection_calls(APP) == {read}
    assert disable_app(APP).ok
    assert grants.app_connection_calls(APP) == frozenset()


@pytest.mark.usefixtures("home", "held")
def test_an_uninstall_and_reinstall_approves_nothing(tmp_path: Path) -> None:
    from kiro_crew.apps.manager import uninstall_app

    read = f"{SLUG}/{TOOL}"
    _install(tmp_path, [TOOL])
    assert _approve([read]).ok
    assert grants.app_connection_calls(APP) == {read}
    assert uninstall_app(APP).ok
    assert grants.app_connection_calls(APP) == frozenset()
    assert grants.connection_call_bindings(APP) == {}
    assert install_app(_source(tmp_path / "again", [TOOL])).ok
    meta = _read_installed(APP)
    assert meta is not None
    meta.enabled = True
    _write_installed(APP, meta)
    assert grants.app_connection_calls(APP) == frozenset()


@pytest.mark.usefixtures("held")
def test_an_untrusted_or_unknown_app_holds_nothing(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(tmp_path, [TOOL])
    assert _approve([f"{SLUG}/{TOOL}"]).ok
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
        #: When set, every ``tools/list`` page names a next page.
        self.next_cursor: str | None = None
        self.delay = 0.0
        #: Rewrites the text of a ``tools/call`` answer, for one ``json.dumps`` cannot write.
        self.rewrite: Callable[[str], str] = str
        #: Set when a ``tools/call`` arrives; while ``hold`` is set the answer waits on it.
        self.called = asyncio.Event()
        self.hold: asyncio.Event | None = None
        #: The method whose request is read and then dropped with no answer.
        self.drop: str | None = None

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
        if method == self.drop:
            assert request.transport is not None
            request.transport.abort()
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
            if self.next_cursor is not None:
                result["nextCursor"] = self.next_cursor
        else:
            self.called.set()
            if self.hold is not None:
                await self.hold.wait()
            if self.delay:
                await asyncio.sleep(self.delay)  # flake-ok: a slow vendor for the timeout test
            if self.error is not None:
                return web.json_response({"jsonrpc": "2.0", "id": msg["id"], "error": self.error})
            result = self.result
        text = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result})
        if method == "tools/call":
            text = self.rewrite(text)
        headers = {"Mcp-Session-Id": "sess-1"} if method == "initialize" else {}
        if self.stream:
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", **headers})
            await resp.prepare(request)
            await resp.write(b": keep-alive\n\n")
            await resp.write(b'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n')
            await resp.write(b"data: " + text.encode() + b"\n\n")
            return resp
        return web.Response(text=text, content_type="application/json", headers=headers)

    def methods(self) -> list[str]:
        return [s["method"] for s in self.seen]


class FakeSeams:
    def __init__(self, url: str) -> None:
        self.url = url
        self.state = "ok"
        self.denial: str | None = None
        self.tokens: list[bool] = []
        #: The revision each token read named as refused (``None`` on the first read).
        self.refused: list[str | None] = []
        #: The revisions marked dead after the vendor refused the renewed token.
        self.dead: list[str | None] = []
        self.refuse_token = False
        #: The grant id each token read returns, first read then renewal.
        self.grants: list[str] = [GRANT_A, GRANT_A]

    def endpoint(self, _slug: str) -> str:
        return self.url

    def sign_in_state(self, _slug: str) -> str:
        return self.state

    async def access_token(self, _slug: str, refused: str | None) -> tuple[str, str, str]:
        renew = refused is not None
        self.tokens.append(renew)
        self.refused.append(refused)
        if self.refuse_token:
            raise calls.ConnectionCallError(409, "connection_sign_in_required", "Not connected.")
        return (RENEWED if renew else TOKEN), self.grants[1 if renew else 0], f"rev-{int(renew)}"

    def governance_denial(self, _app: str, _slug: str, _tool: str) -> str | None:
        return self.denial

    async def note_dead(self, _slug: str, revision: str | None) -> None:
        self.dead.append(revision)

    def seams(self) -> calls.Seams:
        return calls.Seams(
            endpoint=self.endpoint,
            sign_in_state=self.sign_in_state,
            access_token=self.access_token,
            note_dead=self.note_dead,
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
    monkeypatch.setattr(calls, "connect_block", lambda _slug: None)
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
    # The owner approved it under the sign-in the fake seams hold (GRANT_A).
    monkeypatch.setattr(
        calls, "connection_call_bindings", lambda app: {read: GRANT_A} if app == APP else {}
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
async def test_a_tool_past_the_pages_read_is_not_reported_missing(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    """A list still continuing after the last page read is partial, also from the cache."""
    fake, _seams = mcp
    fake.next_cursor = "more"
    fake.tools = [{"name": "somethingElse", "inputSchema": {"type": "object"}}]
    calls._tools_cache.clear()
    for _ in range(2):
        with pytest.raises(calls.ConnectionCallError) as err:
            await _call()
        assert (err.value.status, err.value.code) == (502, "connection_tool_list_truncated")
    assert fake.methods().count("tools/list") == calls.MAX_TOOL_PAGES
    assert "tools/call" not in fake.methods()
    # A tool on the pages read still runs from the partial list.
    fake.tools = [{"name": TOOL, "inputSchema": SCHEMA}]
    calls._tools_cache.clear()
    assert await _call() == RESULT
    assert "tools/call" in fake.methods()


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_provider_403_is_a_permission_denial_not_a_sign_in(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    fake, seams = mcp
    fake.status_for = {"tools/call": 403}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (403, "connection_permission_denied")
    assert err.value.upstream == {"status": 403, "type": "", "message": ""}
    assert calls.SIGN_IN_HINT not in err.value.message
    assert seams.dead == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_407_is_an_upstream_failure_not_a_sign_in(mcp: tuple[FakeMcp, FakeSeams]) -> None:
    fake, seams = mcp
    fake.status_for = {"tools/call": 407}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (502, "connection_call_failed")
    assert err.value.upstream == {"status": 407, "type": "", "message": ""}
    assert seams.dead == []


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
    # The renewal names the revision the 401 refused, so a pair another call renewed
    # since is sent as it is instead of being refreshed a second time.
    assert seams.refused == [None, "rev-0"]
    assert fake.seen[0]["auth"] == f"Bearer {TOKEN}"
    assert {s["auth"] for s in fake.seen[1:]} == {f"Bearer {RENEWED}"}

    fake.seen.clear()
    seams.tokens.clear()
    fake.unauthorized = 2
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (409, "connection_sign_in_required")
    assert seams.tokens == [False, True] and len(fake.seen) == 2
    # The renewed grant the vendor also refused is marked dead, so the page offers Connect.
    assert seams.dead == ["rev-1"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_refused_renewal_refreshes_the_connection_row(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import crewmate_harness_notice
    from kiro_crew.dashboard import connect_card_raise

    fake, seams = mcp
    live = dataclasses.replace(seams.seams(), note_dead=calls._note_dead)
    monkeypatch.setattr(calls, "DEFAULT_SEAMS", live)
    pushed: list[str] = []
    state = SimpleNamespace(push_refresh=pushed.append)
    monkeypatch.setattr(crewmate_harness_notice, "_STATE", state)
    monkeypatch.setattr(connect_card_raise, "_dead", {})
    monkeypatch.setattr(connect_card_raise, "grant_revision", lambda _slug: "rev-1")

    assert await _call() == RESULT
    fake.unauthorized = 1
    assert await _call() == RESULT
    assert pushed == []

    fake.unauthorized = 2
    with pytest.raises(calls.ConnectionCallError):
        await _call()
    assert connect_card_raise.grant_needs_auth(SLUG)
    assert pushed == ["mcp_servers"]


@pytest.mark.parametrize(
    ("grants_read", "unauthorized", "sent", "outcome"),
    [
        # A held, approved under A: runs.
        ([GRANT_A, GRANT_A], 0, [TOKEN], "runs"),
        # A refreshed (same grant) on a 401: runs with the renewed token.
        ([GRANT_A, GRANT_A], 1, [TOKEN, RENEWED], "runs"),
        # B replaced A before the first read: B's token is never sent.
        ([GRANT_B, GRANT_B], 0, [], "refused"),
        # B replaced A before the renewal: only A's token went out.
        ([GRANT_A, GRANT_B], 1, [TOKEN], "refused"),
        # A pair with no id (connected before grant ids): no approval names it.
        (["", ""], 0, [], "refused"),
    ],
    ids=["held", "refreshed", "replaced", "replaced-before-renewal", "no-id"],
)
@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_token_is_sent_only_under_the_grant_it_was_approved_for(
    mcp: tuple[FakeMcp, FakeSeams],
    rows: list[tuple[str, str]],
    grants_read: list[str],
    unauthorized: int,
    sent: list[str],
    outcome: str,
) -> None:
    fake, seams = mcp
    seams.grants = grants_read
    fake.unauthorized = unauthorized
    if outcome == "runs":
        assert await _call() == RESULT
        assert rows == [("success", "")]
    else:
        with pytest.raises(calls.ConnectionCallError) as err:
            await _call()
        assert (err.value.status, err.value.code) == (409, "connection_grant_changed")
        assert rows == [("denied", "grant changed")]
        _no_token(err.value.body())
    assert sorted({s["auth"] for s in fake.seen}) == sorted({f"Bearer {t}" for t in sent})


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_deleted_grant_sends_nothing(mcp: tuple[FakeMcp, FakeSeams]) -> None:
    # Disconnected: no pair to read, so no token and nothing sent.
    fake, seams = mcp
    seams.refuse_token = True
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.code == "connection_sign_in_required" and fake.seen == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_tool_list_read_with_another_grant_is_not_reused(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, seams = mcp
    assert await _call() == RESULT
    assert fake.methods().count("tools/list") == 1
    # The same tool approved under B, now held: the list is read again with B.
    read = f"{SLUG}/{TOOL}"
    monkeypatch.setattr(calls, "connection_call_bindings", lambda _app: {read: GRANT_B})
    seams.grants = [GRANT_B, GRANT_B]
    assert await _call() == RESULT
    assert fake.methods().count("tools/list") == 2


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_the_proxy_lookup_runs_off_the_event_loop_once_per_call(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    fake, _seams = mcp
    loop_thread = threading.get_ident()
    seen: list[int] = []

    def lookup(_url: str) -> None:
        seen.append(threading.get_ident())

    monkeypatch.setattr(calls, "resolve_proxy", lookup)
    fake.unauthorized = 1
    assert await _call() == RESULT
    # One lookup for the whole call (four requests and the renewal), never on the loop.
    assert len(seen) == 1 and seen[0] != loop_thread


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_an_unusable_proxy_is_a_transport_error_naming_no_proxy(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.http_proxy import ProxyUnavailable

    fake, _seams = mcp

    def lookup(_url: str) -> None:
        raise ProxyUnavailable("socks5://proxy.internal.test:1080")

    monkeypatch.setattr(calls, "resolve_proxy", lookup)
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (502, "connection_unreachable")
    assert "proxy.internal.test" not in json.dumps(err.value.body())
    assert fake.seen == []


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

    monkeypatch.setattr(mcp_reply, "MAX_RESPONSE_BYTES", 64)
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.code == "connection_bad_reply"

    monkeypatch.setattr(mcp_reply, "MAX_RESPONSE_BYTES", 8 * 1024 * 1024)
    # The vendor never answers in time, so the call is 504 wherever the bound lands.
    monkeypatch.setattr(calls, "TIMEOUT_S", 0.2)  # flake-ok: outcome does not depend on speed
    fake.delay = 5.0
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.status == 504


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
    session = calls._Session(None, "https://example.invalid", TOKEN, None, calls._Sent())  # type: ignore[arg-type]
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
    async def renewal_echoes(_slug: str, refused: str | None) -> tuple[str, str, str]:
        if refused is not None:
            raise calls.ConnectionCallError(
                409, "connection_sign_in_required", f"no {TOKEN}", upstream={"m": [TOKEN]}
            )
        return TOKEN, GRANT_A, "rev-0"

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
async def test_a_vendor_error_writes_one_row_and_says_the_tool_may_have_run(
    mcp: tuple[FakeMcp, FakeSeams], rows: list[tuple[str, str]]
) -> None:
    fake, _seams = mcp
    fake.error = {"code": -32603, "message": "boom"}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.message == f"boom. {_MAY_HAVE_RUN}"
    assert err.value.upstream == {"status": 200, "type": "-32603", "message": "boom"}
    assert rows == [("error", "connection_call_failed (outcome unknown)")]
    assert calls._in_flight == {}


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_timeout_after_the_tool_was_called_says_it_may_have_run(
    mcp: tuple[FakeMcp, FakeSeams],
    monkeypatch: pytest.MonkeyPatch,
    rows: list[tuple[str, str]],
) -> None:
    fake, _seams = mcp
    fake.hold = asyncio.Event()  # never set during the call: the vendor never answers

    async def _deadline(work: Any, timeout: float) -> Any:
        # ``wait_for`` at its deadline, reached exactly when the vendor has the tool call.
        task = asyncio.ensure_future(work)
        await await_until(fake.called)
        task.cancel()
        await asyncio.wait({task})
        raise asyncio.TimeoutError

    timed = SimpleNamespace(**{**vars(asyncio), "wait_for": _deadline})
    monkeypatch.setattr(calls, "asyncio", timed)
    try:
        with pytest.raises(calls.ConnectionCallError) as err:
            await finished(_call(), "the call ends while the vendor holds its answer")
    finally:
        fake.hold.set()
    assert (err.value.status, err.value.code) == (504, "connection_bad_reply")
    assert _MAY_HAVE_RUN in err.value.message
    assert rows == [("error", "connection_bad_reply (outcome unknown)")] and calls._in_flight == {}


_MAY_HAVE_RUN = "The tool may have run: check before you call again."


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize("dropped", ["initialize", "tools/list", "tools/call"])
async def test_a_dropped_connection_is_safe_to_retry_only_before_the_tool_is_called(
    mcp: tuple[FakeMcp, FakeSeams], rows: list[tuple[str, str]], dropped: str
) -> None:
    """A vendor that did the write and lost the reply must not read as "try again"."""
    fake, _seams = mcp
    fake.drop = dropped
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    ran = dropped == "tools/call"
    code = "connection_bad_reply" if ran else "connection_unreachable"
    assert (err.value.status, err.value.code) == (502, code)
    assert (_MAY_HAVE_RUN in err.value.message) is ran
    assert rows == [("error", f"{code} (outcome unknown)" if ran else code)]
    assert fake.methods().count(dropped) == 1, "nothing is sent twice"


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize("refused", ["initialize", "tools/call"])
async def test_a_refused_connection_is_safe_to_retry_at_any_step(
    mcp: tuple[FakeMcp, FakeSeams],
    monkeypatch: pytest.MonkeyPatch,
    rows: list[tuple[str, str]],
    refused: str,
) -> None:
    fake, _seams = mcp
    post = aiohttp.ClientSession.post

    def _post(self: Any, url: str, *, data: bytes, **kwargs: Any) -> Any:
        if json.loads(data)["method"] == refused:
            key: Any = SimpleNamespace(host="vendor.test", port=443, ssl=True)
            raise aiohttp.ClientConnectorError(key, ConnectionRefusedError())
        return post(self, url, data=data, **kwargs)

    monkeypatch.setattr(aiohttp.ClientSession, "post", _post)
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (502, "connection_unreachable")
    assert rows == [("error", "connection_unreachable")]
    assert "tools/call" not in fake.methods()


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_tool_call_the_vendor_refused_with_401_did_not_run(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    """So a timeout during the renewal that follows leaves nothing unknown."""
    fake, seams = mcp
    sent = calls._Sent()
    fake.status_for = {"tools/call": 401}
    async with aiohttp.ClientSession() as http:
        async with calls._Session(http, seams.url, TOKEN, None, sent) as session:
            with pytest.raises(calls._Unauthorized):
                await session.call(TOOL, dict(ARGS))
    assert sent.tool_call is False


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_bad_reply_before_the_tool_is_called_does_not_say_it_ran(
    mcp: tuple[FakeMcp, FakeSeams], rows: list[tuple[str, str]]
) -> None:
    fake, _seams = mcp
    fake.tools = "not a list"  # type: ignore[assignment]
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.code == "connection_bad_reply"
    assert _MAY_HAVE_RUN not in err.value.message
    assert rows == [("error", "connection_bad_reply")] and "tools/call" not in fake.methods()


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize("result", [{}, {"content": None}, {"content": ["ok"]}], ids=json.dumps)
async def test_a_malformed_tool_result_says_the_tool_may_have_run(
    mcp: tuple[FakeMcp, FakeSeams], rows: list[tuple[str, str]], result: dict[str, Any]
) -> None:
    """An app that failed on it and called again would do the write twice."""
    fake, _seams = mcp
    fake.result = result
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (502, "connection_bad_reply")
    assert err.value.message.endswith(_MAY_HAVE_RUN)
    assert rows == [("error", "connection_bad_reply (outcome unknown)")]


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize("status", [202, 204, 303, 403, 429, 500, 504])
async def test_a_tool_call_answered_with_no_result_may_have_run_unless_refused(
    mcp: tuple[FakeMcp, FakeSeams], rows: list[tuple[str, str]], status: int
) -> None:
    """A front end can answer 5xx once the tool ran; a 4xx refused the call before it."""
    fake, _seams = mcp
    fake.status_for = {"tools/call": status}
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    code = "connection_bad_reply" if status < 400 else "connection_call_failed"
    code = "connection_permission_denied" if status == 403 else code
    ran = not 400 <= status < 500
    assert (err.value.status, err.value.code) == (403 if status == 403 else 502, code)
    assert err.value.message.endswith(_MAY_HAVE_RUN) is ran
    assert rows == [("error", f"{code} (outcome unknown)" if ran else code)]


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_malformed_error_beside_a_result_is_not_a_success(
    mcp: tuple[FakeMcp, FakeSeams], rows: list[tuple[str, str]]
) -> None:
    fake, _seams = mcp
    fake.rewrite = lambda text: text.replace('"result": ', '"error": "failed", "result": ', 1)
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert err.value.code == "connection_bad_reply"
    assert rows == [("error", "connection_bad_reply (outcome unknown)")]


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_null_error_beside_a_result_is_no_error(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    """Older JSON-RPC libraries send both members on every answer."""
    fake, _seams = mcp
    fake.rewrite = lambda text: text.replace('"result": ', '"error": null, "result": ', 1)
    assert await _call() == RESULT


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_an_internal_error_after_the_tool_was_called_says_it_may_have_run(
    mcp: tuple[FakeMcp, FakeSeams],
    monkeypatch: pytest.MonkeyPatch,
    rows: list[tuple[str, str]],
) -> None:
    def _boom(*_a: Any) -> Any:
        raise RuntimeError("after the answer")

    monkeypatch.setattr(calls, "answer_size", _boom)
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (500, "connection_call_internal_error")
    assert _MAY_HAVE_RUN in err.value.message
    assert rows == [("error", "RuntimeError (outcome unknown)")]


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_call_whose_deadline_has_passed_sends_nothing(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    fake, seams = mcp
    now = asyncio.get_running_loop().time()
    with pytest.raises(calls.ConnectionCallError) as err:
        await calls.call_connection_tool(
            APP,
            SLUG,
            TOOL,
            dict(ARGS),
            caller="backend",
            deadline=now,  # flake-ok: already over, so no wait depends on speed
        )
    assert (err.value.status, err.value.code) == (504, "connection_unreachable")
    assert fake.seen == [] and seams.tokens == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize("check", ["approval", "sign_in_state", "governance_denial"])
async def test_a_check_that_hangs_ends_at_the_calls_deadline(
    mcp: tuple[FakeMcp, FakeSeams],
    monkeypatch: pytest.MonkeyPatch,
    rows: list[tuple[str, str]],
    check: str,
) -> None:
    """The deadline runs from the entry of the call: a stuck disk holds neither app nor slot."""
    fake, _seams = mcp
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()

    def _hangs(*_a: Any) -> Any:
        loop.call_soon_threadsafe(entered.set)
        release.wait(FALLBACK_TIMEOUT_SECS)
        return frozenset() if check == "approval" else None

    async def _deadline(work: Any, timeout: float) -> Any:
        # ``wait_for`` at its deadline, reached exactly when the check hangs.
        assert timeout == calls.TIMEOUT_S
        task = asyncio.ensure_future(work)
        await await_until(entered)
        task.cancel()
        await asyncio.wait({task})
        raise asyncio.TimeoutError

    if check == "approval":
        monkeypatch.setattr(calls, "app_connection_calls", _hangs)
    else:
        hung = dataclasses.replace(calls.DEFAULT_SEAMS, **{check: _hangs})
        monkeypatch.setattr(calls, "DEFAULT_SEAMS", hung)
    timed = SimpleNamespace(**{**vars(asyncio), "wait_for": _deadline})
    monkeypatch.setattr(calls, "asyncio", timed)
    try:
        with pytest.raises(calls.ConnectionCallError) as err:
            await finished(_call(), "the call ends while its check still hangs")
    finally:
        release.set()
    assert (err.value.status, err.value.code) == (504, "connection_unreachable")
    assert rows == [("error", "connection_unreachable")], "nothing was sent, so nothing ran"
    assert calls._in_flight == {} and not fake.called.is_set()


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

    monkeypatch.setattr(calls, "connect_block", lambda _s: None)
    monkeypatch.setattr(crew_oauth, "is_custom_key", lambda _s: True)
    assert calls._sign_in_state(SLUG) == "unavailable"
    monkeypatch.setattr(crew_oauth, "is_custom_key", lambda _s: False)
    monkeypatch.setattr(crew_oauth, "custody_on", lambda _s: True)
    for held, state in ((True, "ok"), (False, "sign_in"), (None, "ok")):
        monkeypatch.setattr(crew_oauth, "holds_grant", lambda _s, h=held: h)
        assert calls._sign_in_state(SLUG) == state


@pytest.mark.asyncio
async def test_the_real_token_seam_maps_refusals(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.connections import crew_oauth

    async def refuse(_slug: str, *, refused: str | None = None) -> Any:
        raise crew_oauth.CrewOAuthError("needs_auth")

    async def unreachable(_slug: str, *, refused: str | None = None) -> Any:
        raise crew_oauth.CrewOAuthError("token_unreachable")

    asked: list[str | None] = []

    async def held(_slug: str, *, refused: str | None = None) -> Any:
        asked.append(refused)
        return crew_oauth.Tokens(TOKEN, None, None, "", grant=GRANT_A), "rev-7"

    # The token, the grant id and the revision come from one pair; the refused
    # revision is passed through for the renewal to check.
    monkeypatch.setattr(crew_oauth, "usable_grant", held)
    assert await calls._access_token(SLUG, None) == (TOKEN, GRANT_A, "rev-7")
    assert await calls._access_token(SLUG, "rev-7") == (TOKEN, GRANT_A, "rev-7")
    assert asked == [None, "rev-7"]
    marked: list[str | None] = []

    async def note(_slug: str, revision: str | None) -> None:
        marked.append(revision)

    monkeypatch.setattr(calls, "_note_dead", note)
    monkeypatch.setattr(calls, "connect_block", lambda _s: None)
    monkeypatch.setattr(crew_oauth, "usable_grant", refuse)
    with pytest.raises(calls.ConnectionCallError) as err:
        await calls._access_token(SLUG, None)
    assert err.value.code == "connection_sign_in_required"

    async def rejected(_slug: str, *, refused: str | None = None) -> Any:
        exc = crew_oauth.CrewOAuthError("needs_auth")
        exc.revision, exc.rejected = "rev-8", True
        raise exc

    async def not_rejected(_slug: str, *, refused: str | None = None) -> Any:
        exc = crew_oauth.CrewOAuthError("needs_auth")
        exc.revision = "rev-9"
        raise exc

    # The grant marked dead is the one the provider refused: the renewal's own when its
    # token endpoint rejected it, else the one the 401 named; nothing when none is stored.
    monkeypatch.setattr(crew_oauth, "usable_grant", rejected)
    with pytest.raises(calls.ConnectionCallError):
        await calls._access_token(SLUG, "rev-7")
    monkeypatch.setattr(crew_oauth, "usable_grant", not_rejected)
    with pytest.raises(calls.ConnectionCallError):
        await calls._access_token(SLUG, "rev-7")
    assert marked == [None, "rev-8", "rev-7"]
    monkeypatch.setattr(crew_oauth, "usable_grant", unreachable)
    with pytest.raises(calls.ConnectionCallError) as err:
        await calls._access_token(SLUG, "rev-7")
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
async def test_a_body_the_route_refuses_writes_one_row(
    gateway: tuple[TestClient, FakeMcp], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal before the call path is audited by its code, never with the body."""
    client, fake = gateway
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    headers = {"X-Test-Caller": "app", "X-Test-App": APP}
    secret = "body-secret-text"
    resp = await client.post(_PATH, json={"tool": TOOL, "arguments": [secret]}, headers=headers)
    assert resp.status == 400
    big = b"{" + b" " * calls.MAX_REQUEST_BYTES + b"}"
    resp = await client.post(_PATH, data=big, headers=headers)
    assert resp.status == 413
    assert [(r["outcome"], r["error"]) for r in rows] == [
        ("denied", "invalid_json"),
        ("denied", "body_too_large"),
    ]
    assert all(f"caller=backend connection={SLUG} tool=<invalid>" in r["resources"] for r in rows)
    assert secret not in json.dumps(rows) and fake.seen == []


@pytest.mark.asyncio
async def test_a_stalled_upload_ends_at_the_deadline_and_calls_no_vendor(
    gateway: tuple[TestClient, FakeMcp], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The body that arrives after the deadline starts no write at the vendor."""
    client, fake = gateway
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    # The upload never ends before its answer, so this is 504 wherever the bound lands.
    monkeypatch.setattr(calls, "TIMEOUT_S", 0.2)  # flake-ok: outcome does not depend on speed
    rest = asyncio.Event()
    body = json.dumps({"tool": TOOL, "arguments": ARGS}).encode()

    async def _upload() -> AsyncIterator[bytes]:
        yield body[:5]
        await rest.wait()
        yield body[5:]

    headers = {"X-Test-Caller": "app", "X-Test-App": APP}
    try:
        resp = await finished(client.post(_PATH, data=_upload(), headers=headers), "the answer")
        answer = await resp.json()
    finally:
        rest.set()
    assert (resp.status, answer["code"]) == (504, "connection_unreachable")
    assert [r["error"] for r in rows] == ["connection_unreachable"] and fake.seen == []


@pytest.mark.asyncio
async def test_the_upload_and_the_call_share_one_deadline(
    gateway: tuple[TestClient, FakeMcp], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _fake = gateway
    loop = asyncio.get_running_loop()
    read_body = connection_call_routes._read_body
    began: list[float] = []
    given: list[float] = []

    async def _read(request: web.Request) -> bytes:
        began.append(loop.time())
        return await read_body(request)

    async def _tool(*_a: Any, deadline: float, **_kw: Any) -> dict[str, Any]:
        given.append(deadline)
        return RESULT

    monkeypatch.setattr(connection_call_routes, "_read_body", _read)
    monkeypatch.setattr(connection_call_routes, "call_connection_tool", _tool)
    headers = {"X-Test-Caller": "app", "X-Test-App": APP}
    resp = await client.post(_PATH, json={"tool": TOOL, "arguments": ARGS}, headers=headers)
    assert resp.status == 200
    assert given[0] - calls.TIMEOUT_S <= began[0], "it started before the body was read"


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


#: Chinese text near the limit: three bytes a character in UTF-8, six when escaped.
_CJK_FITS = "\u4e2d" * (calls.MAX_REQUEST_BYTES // 3 - 100)
_CJK_TOO_BIG = "\u4e2d" * (calls.MAX_REQUEST_BYTES // 3 + 100)


@pytest.mark.parametrize("path", ["route", "hook"])
@pytest.mark.parametrize(
    ("text", "refusal"),
    [
        (_CJK_FITS, None),
        (_CJK_TOO_BIG, (413, "body_too_large")),
        ("half \ud83d", (400, "invalid_json")),
    ],
    ids=["fits", "too-big", "lone-surrogate"],
)
@pytest.mark.asyncio
async def test_the_argument_limit_counts_utf8_bytes_on_both_paths(
    gateway: tuple[TestClient, FakeMcp],
    path: str,
    text: str,
    refusal: tuple[int, str] | None,
) -> None:
    client, fake = gateway
    args = {"issueIdOrKey": text}
    if path == "route":
        # A lone surrogate reaches the route only as a ``\\ud83d`` escape.
        escaped = refusal == (400, "invalid_json")
        raw = json.dumps({"tool": TOOL, "arguments": args}, ensure_ascii=escaped).encode()
        resp = await client.post(
            _PATH, data=raw, headers={"X-Test-Caller": "app", "X-Test-App": APP}
        )
        got = None if resp.status == 200 else (resp.status, (await resp.json())["code"])
    else:
        try:
            await AppContext(name=APP, data_dir=Path(".")).connection_call(SLUG, TOOL, args)
            got = None
        except calls.ConnectionCallError as exc:
            got = (exc.status, exc.code)
    assert got == refusal
    if refusal:
        assert fake.seen == []
    else:
        assert fake.seen[-1]["params"]["arguments"] == args


#: Vendor text that is not JSON a caller can read, put where the marker stands. ``1e400``
#: is valid text that Python reads as infinity.
_BAD_NUMBERS = ["NaN", "Infinity", "-Infinity", "1e400"]
_LONG_INTEGER = "9" * 5000
_MARK = "@@"


def _raw_answer(fake: FakeMcp, marked: Any, raw: str) -> None:
    """Have the vendor's ``tools/call`` answer carry *raw* where *marked* holds the marker."""
    fake.result = marked
    fake.rewrite = lambda text: text.replace(f'"{_MARK}"', raw)


@pytest.mark.parametrize("path", ["route", "hook"])
@pytest.mark.parametrize("stream", [False, True], ids=["json", "event-stream"])
@pytest.mark.parametrize(
    "raw",
    [*_BAD_NUMBERS, _LONG_INTEGER, "[" * 100_000 + "]" * 100_000],
    ids=[*_BAD_NUMBERS, "long-integer", "too-deep"],
)
@pytest.mark.asyncio
async def test_an_answer_json_cannot_carry_is_a_bad_reply_and_never_a_success(
    gateway: tuple[TestClient, FakeMcp],
    monkeypatch: pytest.MonkeyPatch,
    raw: str,
    stream: bool,
    path: str,
) -> None:
    client, fake = gateway
    fake.stream = stream
    _raw_answer(fake, {"content": [], "structuredContent": {"score": _MARK}}, raw)
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    if path == "route":
        resp = await client.post(
            _PATH,
            json={"tool": TOOL, "arguments": ARGS},
            headers={"X-Test-Caller": "app", "X-Test-App": APP},
        )
        got = (resp.status, (await resp.json())["code"])
    else:
        with pytest.raises(calls.ConnectionCallError) as err:
            await AppContext(name=APP, data_dir=Path(".")).connection_call(SLUG, TOOL, dict(ARGS))
        got = (err.value.status, err.value.code)
    assert got == (502, "connection_bad_reply")
    assert [(r["outcome"], r["error"]) for r in rows] == [
        ("error", "connection_bad_reply (outcome unknown)")
    ]


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_another_messages_bad_number_does_not_end_the_call(
    mcp: tuple[FakeMcp, FakeSeams],
) -> None:
    fake, _seams = mcp
    fake.stream = True
    fake.rewrite = lambda text: (
        '{"jsonrpc":"2.0","method":"notifications/progress","params":{"p":NaN}}\n\ndata: ' + text
    )
    assert await _call() == RESULT


@pytest.mark.parametrize("stream", [False, True], ids=["json", "event-stream"])
@pytest.mark.asyncio
async def test_half_a_surrogate_pair_in_an_answer_reaches_the_app_as_valid_json(
    gateway: tuple[TestClient, FakeMcp], stream: bool
) -> None:
    """The route writes it as an escape, which every JSON reader accepts."""
    client, fake = gateway
    fake.stream = stream
    fake.result = {"content": [{"type": "text", "text": "half \ud83d"}]}
    resp = await client.post(
        _PATH,
        json={"tool": TOOL, "arguments": ARGS},
        headers={"X-Test-Caller": "app", "X-Test-App": APP},
    )
    body = await resp.read()
    assert resp.status == 200 and b"half \\ud83d" in body
    assert json.loads(body) == fake.result
    hook = AppContext(name=APP, data_dir=Path("."))
    assert await hook.connection_call(SLUG, TOOL, dict(ARGS)) == fake.result


@pytest.mark.asyncio
async def test_a_vendor_error_with_half_a_surrogate_pair_is_valid_json(
    gateway: tuple[TestClient, FakeMcp],
) -> None:
    client, fake = gateway
    fake.error = {"code": -32000, "message": "half \ud83d"}
    resp = await client.post(
        _PATH,
        json={"tool": TOOL, "arguments": ARGS},
        headers={"X-Test-Caller": "app", "X-Test-App": APP},
    )
    assert resp.status == 502
    assert json.loads(await resp.read())["code"] == "connection_call_failed"


@pytest.mark.parametrize("raw", _BAD_NUMBERS)
@pytest.mark.asyncio
async def test_a_request_number_json_cannot_carry_is_refused(
    gateway: tuple[TestClient, FakeMcp], raw: str
) -> None:
    client, fake = gateway
    body = f'{{"tool": "{TOOL}", "arguments": {{"issueIdOrKey": {raw}}}}}'
    resp = await client.post(
        _PATH, data=body.encode(), headers={"X-Test-Caller": "app", "X-Test-App": APP}
    )
    assert (resp.status, (await resp.json())["code"]) == (400, "invalid_json")
    assert fake.seen == []


@pytest.mark.usefixtures("home", "held")
@pytest.mark.asyncio
async def test_only_the_approved_one_of_two_tools_runs_until_the_other_is_approved(
    mcp: tuple[FakeMcp, FakeSeams], tmp_path: Path
) -> None:
    """The stored approval decides the call: nothing about the grant is faked here."""
    fake, _seams = mcp
    await asyncio.to_thread(_install, tmp_path, [TOOL, WRITE])
    assert (await asyncio.to_thread(_approve, [f"{SLUG}/{TOOL}"])).ok
    assert await _call() == RESULT
    fake.seen.clear()
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call(tool=WRITE, args={})
    assert (err.value.status, err.value.code) == (403, "connection_call_not_approved")
    assert fake.seen == []
    assert (await asyncio.to_thread(_approve, [f"{SLUG}/{WRITE}"])).ok
    assert await _call(tool=WRITE, args={}) == RESULT
    assert await _call() == RESULT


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
