"""``permissions.connectionCalls``: the gateway calls an app's approved Connection tools.

Pinned here: what a Connection slug and a tool name may be; that ``connectionCalls``
is a staged, explicit-only family the owner approves (install approves none, an update
that adds a tool holds it, a dropped one needs nothing); that only a declared AND
approved tool is called, and every refusal before the send reaches no vendor; that the
sign-in must be Crew's and the governance ceiling must admit the tool; that the
arguments are checked against the tool's own schema before ``tools/call``; that a
refused bearer is renewed once; that requests and replies are bounded; that only the
app's own token or the host owner may call the route; and that the token reaches no
answer, error, log line or audit row.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps import connection_call_grants as grants
from kiro_crew.apps import connection_calls, connection_mcp, execution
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
from kiro_crew.apps.routes_connections import register_connection_call_routes
from kiro_crew.testing.synthetic_credentials import github_classic, synth

APP = "jira-panel"
SLUG = "atlassian"
TOOLS = ["getJiraIssue", "searchJiraIssuesUsingJql"]
ENTRIES = [f"{SLUG}/{t}" for t in TOOLS]
OWNER = "U_OWNER"
TOKEN = synth(48, seed=11)
RENEWED = synth(48, seed=12)
ISSUE_SCHEMA = {
    "type": "object",
    "properties": {"cloudId": {"type": "string"}, "issueIdOrKey": {"type": "string"}},
    "required": ["issueIdOrKey"],
}


# --- what a declaration may be -------------------------------------------------------


@pytest.mark.parametrize("name", ["", "a/b", "a b", "ä", "x" * 129, 3, None])
def test_a_value_that_is_not_a_tool_name_is_refused(name: Any) -> None:
    assert not grants.is_tool_name(name)
    assert grants.declared_calls({SLUG: [name]}) == []


def test_declarations_validate_round_trip_and_limits() -> None:
    assert grants.connection_call_errors({SLUG: TOOLS}) == []
    assert grants.connection_call_errors(None) == []
    assert grants.connection_call_errors([SLUG]) == [grants.SHAPE_ERROR]
    assert grants.connection_call_errors({SLUG: "getJiraIssue"}) == [grants.SHAPE_ERROR]
    assert grants.connection_call_errors({SLUG: [TOOLS[0], TOOLS[0]]}) == [
        "permissions.connectionCalls.atlassian repeats a tool"
    ]
    assert any("not a Connection" in e for e in grants.connection_call_errors({"nope": ["x"]}))
    many = {SLUG: [f"t{i}" for i in range(grants.MAX_TOOLS_PER_CONNECTION + 1)]}
    assert any("exceeds the limit" in e for e in grants.connection_call_errors(many))
    slugs = sorted(grants.supported_slugs())[: grants.MAX_CONNECTIONS + 1]
    assert any(
        "Connections exceeds" in e for e in grants.connection_call_errors({s: [] for s in slugs})
    )
    manifest = AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.0.0",
            "displayName": "J",
            "description": "d",
            "permissions": {"connectionCalls": {SLUG: TOOLS}},
        }
    )
    assert manifest.validate() == []
    assert manifest.to_dict()["permissions"]["connectionCalls"] == {SLUG: TOOLS}
    bad = AppManifest.from_dict(
        {"name": APP, "version": "1.0.0", "permissions": {"connectionCalls": [SLUG]}}
    )
    assert grants.SHAPE_ERROR in bad.validate()
    assert "connections" in CORE_APP_ROUTE_SEGMENTS


def test_names_are_exact_and_case_sensitive() -> None:
    assert grants.declared_calls({SLUG: ["getJiraIssue", "GetJiraIssue", "getJiraIssue"]}) == [
        "atlassian/getJiraIssue",
        "atlassian/GetJiraIssue",
    ]
    assert grants.declared_calls({"Atlassian": ["getJiraIssue"]}) == []


def test_connection_calls_is_an_explicit_only_staged_family() -> None:
    assert grants.GRANT_FAMILY in point_grant_families()
    assert grants.GRANT_FAMILY in explicit_only_grant_families()


def test_the_catalog_discloses_the_tools_before_install() -> None:
    from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest

    disclosed = _disclosed_permissions_manifest(
        {"permissions": {"connectionCalls": {SLUG: [*TOOLS, "bad name"], "nope": ["x"]}}}
    )
    assert disclosed == {"permissions": {"connectionCalls": {SLUG: TOOLS}}}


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
        "displayName": "Jira panel",
        "description": "reads Jira through the Atlassian Connection",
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


@pytest.mark.usefixtures("home")
def test_install_approves_nothing_the_owner_approves_and_an_added_tool_waits(
    tmp_path: Path,
) -> None:
    _install(tmp_path, TOOLS[:1])
    assert grants.app_connection_calls(APP) == frozenset()
    assert get_app(APP)["connectionCallsGrant"] == {"approved": [], "staged": ENTRIES[:1]}
    assert enable_app(APP, grants_consent={"connectionCalls": ENTRIES[:1]}).ok
    assert grants.app_connection_calls(APP) == {ENTRIES[0]}

    assert update_app(_source(tmp_path, TOOLS, "1.1.0")).ok
    assert grants.app_connection_calls(APP) == {ENTRIES[0]}
    assert get_app(APP)["connectionCallsGrant"] == {
        "approved": ENTRIES[:1],
        "staged": ENTRIES[1:],
    }
    assert enable_app(APP, grants_consent={"connectionCalls": ENTRIES[1:]}).ok
    assert grants.app_connection_calls(APP) == set(ENTRIES)


@pytest.mark.usefixtures("home")
def test_a_dropped_tool_and_a_disable_end_the_grant(tmp_path: Path) -> None:
    _install(tmp_path, TOOLS)
    assert enable_app(APP, grants_consent={"connectionCalls": ENTRIES}).ok
    assert update_app(_source(tmp_path, TOOLS[:1], "1.1.0")).ok
    assert grants.app_connection_calls(APP) == {ENTRIES[0]}
    assert get_app(APP)["connectionCallsGrant"]["staged"] == []
    # Bringing the dropped tool back asks again.
    assert update_app(_source(tmp_path, TOOLS, "1.2.0")).ok
    assert grants.app_connection_calls(APP) == {ENTRIES[0]}
    assert disable_app(APP).ok
    assert grants.app_connection_calls(APP) == frozenset()


def test_an_untrusted_or_unknown_app_holds_nothing(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(tmp_path, TOOLS)
    assert enable_app(APP, grants_consent={"connectionCalls": ENTRIES}).ok
    assert grants.app_connection_calls(APP) == set(ENTRIES)
    assert grants.declared_connection_calls(APP) == set(ENTRIES)
    assert grants.connection_app_enabled(APP) is True
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda _n: "untrusted")
    assert grants.app_connection_calls(APP) == frozenset()
    assert grants.app_connection_calls("not-installed") == frozenset()
    assert grants.app_connection_calls("") == frozenset()
    assert grants.connection_calls_grant_row(APP, {"permissions": {}}) == {}


# --- a fake vendor MCP server ------------------------------------------------------------


class FakeMcp:
    """A Streamable HTTP MCP server. Records every request; answers as configured."""

    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []
        self.tools: list[dict[str, Any]] = [
            {"name": "getJiraIssue", "inputSchema": ISSUE_SCHEMA},
            {"name": "searchJiraIssuesUsingJql", "inputSchema": {"type": "object"}},
        ]
        self.result: dict[str, Any] = {
            "content": [{"type": "text", "text": "PROJ-1: Fix it"}],
            "structuredContent": {"key": "PROJ-1"},
            "isError": False,
        }
        self.call_error: dict[str, Any] | None = None
        self.sse = False
        #: Bearers answered 401.
        self.refuse: set[str] = set()
        self.page_size = 0
        #: When set, a session DELETE waits for it.
        self.delete_gate: asyncio.Event | None = None

    def methods(self) -> list[str]:
        return [s["method"] for s in self.seen]

    async def handle(self, request: web.Request) -> web.StreamResponse:
        raw = await request.read()
        msg = json.loads(raw) if raw else None
        self.seen.append(
            {
                "verb": request.method,
                "method": msg.get("method") if isinstance(msg, dict) else request.method,
                "headers": dict(request.headers),
                "body": msg,
            }
        )
        if request.headers.get("Authorization", "").removeprefix("Bearer ") in self.refuse:
            return web.json_response({"error": "invalid_token"}, status=401)
        if request.method == "DELETE":
            if self.delete_gate is not None:
                await self.delete_gate.wait()
            return web.Response(status=204)
        if "id" not in msg:
            return web.Response(status=202)
        answer = {"jsonrpc": "2.0", "id": msg["id"], "result": self._result(msg)}
        if msg["method"] == "tools/call" and self.call_error is not None:
            answer = {"jsonrpc": "2.0", "id": msg["id"], "error": self.call_error}
        headers = {"Mcp-Session-Id": "sess-1"} if msg["method"] == "initialize" else {}
        if not self.sse:
            return web.json_response(answer, headers=headers)
        progress = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}
        body = f"event: message\ndata: {json.dumps(progress)}\n\n"
        body += f"event: message\ndata: {json.dumps(answer)}\n\n"
        return web.Response(
            body=body.encode(), headers={**headers, "Content-Type": "text/event-stream"}
        )

    def _result(self, msg: dict[str, Any]) -> dict[str, Any]:
        method = msg["method"]
        if method == "initialize":
            return {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
        if method == "tools/list":
            if not self.page_size:
                return {"tools": self.tools}
            start = int((msg.get("params") or {}).get("cursor") or 0)
            page = self.tools[start : start + self.page_size]
            nxt = start + self.page_size
            return {"tools": page, **({"nextCursor": str(nxt)} if nxt < len(self.tools) else {})}
        return self.result


class FakeTokens:
    def __init__(self) -> None:
        self.forced: list[bool] = []

    async def __call__(self, slug: str, force: bool) -> str:
        assert slug == SLUG
        self.forced.append(force)
        return RENEWED if force else TOKEN


@pytest_asyncio.fixture
async def vendor(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeMcp]:
    fake = FakeMcp()
    app = web.Application()
    app.router.add_route("*", "/mcp", fake.handle)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setattr(connection_mcp, "resolve_proxy", lambda _url: None)
    monkeypatch.setattr(
        connection_calls, "mcp_endpoint", lambda _slug: str(server.make_url("/mcp"))
    )
    try:
        yield fake
    finally:
        if fake.delete_gate is not None:
            fake.delete_gate.set()
        await connection_mcp.drain_closes()
        await server.close()


@pytest.fixture
def tokens(monkeypatch: pytest.MonkeyPatch) -> FakeTokens:
    fake = FakeTokens()
    monkeypatch.setattr(connection_calls, "access_token", fake)
    return fake


@pytest.fixture
def approved(monkeypatch: pytest.MonkeyPatch, tokens: FakeTokens) -> None:
    monkeypatch.setattr(
        connection_calls,
        "app_connection_calls",
        lambda app: frozenset(ENTRIES) if app == APP else frozenset(),
    )
    monkeypatch.setattr(
        connection_calls, "connection_app_enabled", lambda app: app in (APP, "other")
    )
    monkeypatch.setattr(
        connection_calls,
        "declared_connection_calls",
        lambda app: frozenset([*ENTRIES, f"{SLUG}/createJiraIssue"]) if app == APP else frozenset(),
    )
    monkeypatch.setattr(connection_calls, "custody_on", lambda _slug: True)
    monkeypatch.setattr(connection_calls, "holds_grant", lambda _slug: True)
    monkeypatch.setattr(connection_calls, "governance_denial", lambda *_a: None)


async def _call(tool: str = "getJiraIssue", arguments: Any = None, app: str = APP) -> Any:
    """One call, then every background session DELETE it started, so ``seen`` is settled."""
    try:
        return await connection_calls.call_connection_tool(
            app,
            SLUG,
            tool,
            {"issueIdOrKey": "PROJ-1"} if arguments is None else arguments,
            caller="hook",
        )
    finally:
        await connection_mcp.drain_closes()


# --- the call path ---------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_an_approved_tool_returns_its_result_through_one_mcp_session(
    vendor: FakeMcp,
) -> None:
    out = await _call()
    assert out == vendor.result
    assert vendor.methods() == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "tools/call",
        "DELETE",
    ]
    assert all(s["headers"]["Authorization"] == f"Bearer {TOKEN}" for s in vendor.seen)
    init, *rest = vendor.seen
    assert "Mcp-Session-Id" not in init["headers"]
    for seen in rest:
        assert seen["headers"]["Mcp-Session-Id"] == "sess-1"
        assert seen["headers"]["MCP-Protocol-Version"] == "2025-06-18"
    call = vendor.seen[3]["body"]
    assert call["params"] == {"name": "getJiraIssue", "arguments": {"issueIdOrKey": "PROJ-1"}}


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_slow_session_delete_never_delays_or_replaces_the_result(
    vendor: FakeMcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    vendor.delete_gate = asyncio.Event()
    # The DELETE never ends until the fixture opens the gate, so the call's own bound
    # would fire if the call waited for it.
    monkeypatch.setattr(connection_calls, "TIMEOUT_S", 5.0)  # flake-ok: the DELETE is held
    out = await connection_calls.call_connection_tool(
        APP, SLUG, "getJiraIssue", {"issueIdOrKey": "PROJ-1"}, caller="hook"
    )
    assert out == vendor.result
    assert len(connection_mcp._closing) == 1
    vendor.delete_gate.set()
    await connection_mcp.drain_closes()
    assert vendor.methods()[-1] == "DELETE" and connection_mcp._closing == set()


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_the_schema_check_runs_off_the_event_loop(
    vendor: FakeMcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    threads: list[int] = []
    real = connection_calls.validate_arguments

    def recording(arguments: dict[str, Any], schema: Any) -> None:
        threads.append(threading.get_ident())
        real(arguments, schema)

    monkeypatch.setattr(connection_calls, "validate_arguments", recording)
    await _call()
    await _call()
    assert len(threads) == 2
    assert threading.get_ident() not in threads


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_cached_tool_list_is_reused_and_checks_arguments_before_any_send(
    vendor: FakeMcp,
) -> None:
    await _call()
    vendor.seen.clear()
    await _call()
    assert vendor.methods() == ["initialize", "notifications/initialized", "tools/call", "DELETE"]
    vendor.seen.clear()
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call(arguments={"cloudId": "c"})
    assert (err.value.status, err.value.code) == (400, "connection_invalid_arguments")
    assert vendor.seen == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_arguments_that_do_not_fit_the_schema_never_reach_tools_call(
    vendor: FakeMcp,
) -> None:
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call(arguments={"issueIdOrKey": 7})
    assert err.value.code == "connection_invalid_arguments"
    assert "tools/call" not in vendor.methods()


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_tool_the_server_does_not_offer_is_missing_and_never_called(
    vendor: FakeMcp,
) -> None:
    vendor.tools = vendor.tools[1:]
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (404, "connection_tool_missing")
    assert "tools/call" not in vendor.methods()


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_the_tool_list_is_followed_across_pages(vendor: FakeMcp) -> None:
    vendor.page_size = 1
    vendor.tools = [{"name": f"t{i}", "inputSchema": {"type": "object"}} for i in range(3)]
    vendor.tools.append({"name": "getJiraIssue", "inputSchema": ISSUE_SCHEMA})
    assert await _call() == vendor.result
    assert vendor.methods().count("tools/list") == 4


@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize(
    ("tool", "app", "status", "code"),
    [
        ("createJiraIssue", APP, 403, "connection_call_not_approved"),
        ("deleteEverything", APP, 404, "unknown_connection_call"),
        ("bad/name", APP, 404, "unknown_connection_call"),
        ("getJiraIssue", "other", 404, "unknown_connection_call"),
    ],
)
@pytest.mark.asyncio
async def test_an_undeclared_or_unapproved_tool_sends_nothing(
    vendor: FakeMcp, tokens: FakeTokens, tool: str, app: str, status: int, code: str
) -> None:
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call(tool, app=app)
    assert (err.value.status, err.value.code) == (status, code)
    assert vendor.seen == [] and tokens.forced == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_disabled_app_is_told_so_and_sends_nothing(
    vendor: FakeMcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(connection_calls, "app_connection_calls", lambda _app: frozenset())
    monkeypatch.setattr(connection_calls, "connection_app_enabled", lambda _app: False)
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (403, "app_disabled")
    assert vendor.seen == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize(
    ("seam", "value", "status", "code"),
    [
        ("custody_on", False, 409, "connection_unavailable"),
        ("holds_grant", False, 409, "connection_sign_in_required"),
        ("holds_grant", None, 409, "connection_sign_in_required"),
    ],
)
async def test_without_a_crew_held_sign_in_nothing_is_sent(
    vendor: FakeMcp,
    tokens: FakeTokens,
    monkeypatch: pytest.MonkeyPatch,
    seam: str,
    value: Any,
    status: int,
    code: str,
) -> None:
    monkeypatch.setattr(connection_calls, seam, lambda _slug: value)
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (status, code)
    assert vendor.seen == [] and tokens.forced == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_governance_denial_sends_nothing(
    vendor: FakeMcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, ...]] = []

    def deny(*args: str) -> str:
        asked.append(args)
        return "mcp @atlassian/getJiraIssue is denied"

    monkeypatch.setattr(connection_calls, "governance_denial", deny)
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (403, "connection_governance_denied")
    assert asked == [(APP, SLUG, "getJiraIssue")] and vendor.seen == []


def test_governance_is_the_mcp_scope_for_the_app_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.platform import governance_profiles

    seen: list[tuple[Any, ...]] = []

    def permits(scope: str, item: str, **kw: Any) -> Any:
        seen.append((scope, item, kw["app"], kw["fail_closed"]))
        return SimpleNamespace(permitted=item.endswith("/ok"), reason="nope")

    monkeypatch.setattr(governance_profiles, "governance_permits", permits)
    assert connection_calls.governance_denial(APP, SLUG, "ok") is None
    assert connection_calls.governance_denial(APP, SLUG, "getJiraIssue") == "nope"
    assert seen[1] == ("mcp", "@atlassian/getJiraIssue", APP, True)

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("no context")

    monkeypatch.setattr(governance_profiles, "governance_permits", boom)
    assert "failed" in (connection_calls.governance_denial(APP, SLUG, "ok") or "")


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_refused_bearer_is_renewed_once_then_reported(
    vendor: FakeMcp, tokens: FakeTokens
) -> None:
    vendor.refuse = {TOKEN}
    assert await _call() == vendor.result
    assert tokens.forced == [False, True]
    assert vendor.seen[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert {s["headers"]["Authorization"] for s in vendor.seen[1:]} == {f"Bearer {RENEWED}"}

    vendor.refuse = {TOKEN, RENEWED}
    connection_mcp.forget_tools()
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (409, "connection_sign_in_required")
    assert "Settings › Connections" in err.value.message


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_tool_error_result_is_a_result_and_a_json_rpc_error_is_a_failure(
    vendor: FakeMcp,
) -> None:
    vendor.result = {"content": [{"type": "text", "text": "no such issue"}], "isError": True}
    assert (await _call())["isError"] is True
    vendor.call_error = {"code": -32602, "message": "bad cloudId"}
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (502, "connection_call_failed")
    assert err.value.upstream == {"status": 200, "type": "-32602", "message": "bad cloudId"}


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_an_event_stream_reply_is_read_up_to_its_answer(vendor: FakeMcp) -> None:
    vendor.sse = True
    assert await _call() == vendor.result


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_replies_and_arguments_are_bounded(
    vendor: FakeMcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    big = {"x": "a" * (connection_calls.MAX_REQUEST_BYTES + 1)}
    deep: dict[str, Any] = {}
    node = deep
    for _ in range(connection_calls.MAX_INPUT_DEPTH + 1):
        node["n"] = {}
        node = node["n"]
    for arguments, code in (
        (big, "body_too_large"),
        (deep, "body_too_large"),
        ([1], "invalid_json"),
    ):
        with pytest.raises(connection_calls.ConnectionCallError) as err:
            await _call(arguments=arguments)
        assert err.value.code == code
    assert vendor.seen == []

    monkeypatch.setattr(connection_mcp, "MAX_RESPONSE_BYTES", 64)
    vendor.result = {"content": [{"type": "text", "text": "x" * 256}]}
    for sse in (False, True):
        vendor.sse = sse
        with pytest.raises(connection_calls.ConnectionCallError) as err:
            await _call()
        assert err.value.code == "connection_bad_reply"


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_more_than_the_in_flight_cap_is_refused(
    vendor: FakeMcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(connection_calls, "_in_flight", {APP: connection_calls.MAX_IN_FLIGHT})
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (429, "too_many_calls")
    assert connection_calls._in_flight == {APP: connection_calls.MAX_IN_FLIGHT}
    assert vendor.seen == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_call_past_its_time_is_unreachable_and_frees_its_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    never = asyncio.Event()

    async def stalls(*_a: Any, **_k: Any) -> dict[str, Any]:
        await never.wait()
        return {}

    monkeypatch.setattr(connection_calls, "call_tool", stalls)
    monkeypatch.setattr(connection_calls, "mcp_endpoint", lambda _slug: "https://mcp.example")
    # The stalled call never finishes, so only the bound decides and nothing races it.
    monkeypatch.setattr(connection_calls, "TIMEOUT_S", 0.05)  # flake-ok: nothing races the bound
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (504, "connection_unreachable")
    assert connection_calls._in_flight == {}


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_an_unreachable_vendor_names_only_the_error_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://mcp.vendor.invalid/v1/mcp"
    monkeypatch.setattr(connection_calls, "mcp_endpoint", lambda _slug: url)
    # The refused connect is modelled at the client seam, so no host's loopback decides it.
    key = SimpleNamespace(host="mcp.vendor.invalid", port=443, ssl=True)
    refused = aiohttp.ClientConnectorError(key, ConnectionRefusedError(111, f"refused {url}"))

    async def post(_self: Any, _body: dict[str, Any]) -> Any:
        raise refused

    monkeypatch.setattr(connection_mcp._Session, "_post", post)
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (502, "connection_unreachable")
    assert "ClientConnectorError" in err.value.message
    assert url not in err.value.message and "mcp.vendor.invalid" not in err.value.message


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_the_token_reaches_no_answer_error_log_or_audit(
    vendor: FakeMcp, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    caplog.set_level(logging.DEBUG)
    out = await _call()
    vendor.call_error = {"code": -32000, "message": f"leaked Bearer {TOKEN}"}
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    for text in (json.dumps(out), json.dumps(err.value.body()), caplog.text, json.dumps(rows)):
        assert TOKEN not in text
    assert [r["outcome"] for r in rows] == ["success", "error"]
    assert rows[0]["resources"] == (
        "caller=hook connection=atlassian tool=getJiraIssue "
        "grant=connectionCalls:atlassian/getJiraIssue"
    )
    assert "PROJ-1" not in json.dumps(rows)
    assert "connection call: app=jira-panel connection=atlassian tool=getJiraIssue" in caplog.text


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_secret_the_cut_would_split_is_still_redacted(vendor: FakeMcp) -> None:
    secret = github_classic(seed=13)
    vendor.call_error = {"code": -32000, "message": "x" * 270 + " " + secret}
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert secret[:20] not in json.dumps(err.value.body())


def test_the_endpoint_is_the_registry_https_url(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.connections import registry

    assert connection_calls.mcp_endpoint(SLUG) == registry.get_provider(SLUG)["mcp_url"]
    assert connection_calls.mcp_endpoint(SLUG).startswith("https://")
    monkeypatch.setattr(registry, "get_provider", lambda _s: {"mcp_url": "http://mcp.example"})
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        connection_calls.mcp_endpoint(SLUG)
    assert err.value.code == "connection_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "status", "mapped"),
    [
        ("needs_auth", 409, "connection_sign_in_required"),
        ("invalid_grant", 409, "connection_sign_in_required"),
        ("token_unreachable", 502, "connection_unreachable"),
        ("client_not_configured", 409, "connection_unavailable"),
    ],
)
async def test_a_sign_in_that_cannot_be_read_answers_its_own_code(
    monkeypatch: pytest.MonkeyPatch, code: str, status: int, mapped: str
) -> None:
    from kiro_crew.connections import crew_oauth

    async def fail(_slug: str, *, force: bool = False) -> str:
        raise crew_oauth.CrewOAuthError(code)

    monkeypatch.setattr(crew_oauth, "access_token", fail)
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await connection_calls.access_token(SLUG, False)
    assert (err.value.status, err.value.code) == (status, mapped)


# --- the route and ctx.connection_call ----------------------------------------------------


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
async def gateway(vendor: FakeMcp, approved: None) -> AsyncIterator[tuple[TestClient, FakeMcp]]:
    app = web.Application(middlewares=[_identity])
    app["state"] = SimpleNamespace(owner_id=OWNER)
    register_connection_call_routes(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        yield client, vendor
    finally:
        await client.close()


_PATH = f"/api/apps/{APP}/connections/{SLUG}/call"
_BODY = {"tool": "getJiraIssue", "arguments": {"issueIdOrKey": "PROJ-1"}}


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"X-Test-Caller": "app", "X-Test-App": APP}, 200),
        ({"X-Test-Caller": "owner"}, 200),
        ({"X-Test-Caller": "app", "X-Test-App": "other"}, 403),
        ({"X-Test-Caller": "internal", "X-Test-App": APP}, 403),
        ({"X-Test-Caller": "teammate"}, 403),
        ({}, 403),
    ],
)
@pytest.mark.asyncio
async def test_only_the_apps_own_token_or_the_owner_may_call(
    gateway: tuple[TestClient, FakeMcp], headers: dict[str, str], status: int
) -> None:
    client, vendor = gateway
    resp = await client.post(_PATH, json=_BODY, headers=headers)
    body = await resp.json()
    assert resp.status == status, body
    if status == 403:
        assert body["code"] == "forbidden" and vendor.seen == []
    else:
        assert body == vendor.result


@pytest.mark.asyncio
async def test_the_route_refuses_a_large_or_bad_body_before_sending(
    gateway: tuple[TestClient, FakeMcp],
) -> None:
    client, vendor = gateway
    headers = {"X-Test-Caller": "app", "X-Test-App": APP}
    big = b"{" + b" " * connection_calls.MAX_REQUEST_BYTES + b"}"
    resp = await client.post(_PATH, data=big, headers=headers)
    assert resp.status == 413
    for bad in (
        b"",
        b"null",
        b"[1]",
        b"{}",
        b'{"tool": 3}',
        b'{"tool": "getJiraIssue", "arguments": []}',
    ):
        resp = await client.post(_PATH, data=bad, headers=headers)
        assert resp.status == 400 and (await resp.json())["code"] == "invalid_json", bad
    resp = await client.post(_PATH, data=b"[" * 200_000, headers=headers)
    assert resp.status == 413
    resp = await client.post(_PATH, json={"tool": "nope"}, headers=headers)
    assert resp.status == 404 and (await resp.json())["code"] == "unknown_connection_call"
    assert vendor.seen == []


@pytest.mark.asyncio
async def test_the_in_flight_refusal_carries_retry_after(
    gateway: tuple[TestClient, FakeMcp], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, vendor = gateway
    monkeypatch.setattr(connection_calls, "_in_flight", {APP: connection_calls.MAX_IN_FLIGHT})
    resp = await client.post(_PATH, json=_BODY, headers={"X-Test-Caller": "app", "X-Test-App": APP})
    assert resp.status == 429 and resp.headers["Retry-After"] == "1"
    assert (await resp.json())["code"] == "too_many_calls" and vendor.seen == []


@pytest.mark.asyncio
async def test_concurrent_calls_release_their_in_flight_slot(
    gateway: tuple[TestClient, FakeMcp],
) -> None:
    client, _vendor = gateway
    headers = {"X-Test-Caller": "app", "X-Test-App": APP}
    resps = await asyncio.gather(
        *(client.post(_PATH, json=_BODY, headers=headers) for _ in range(3))
    )
    assert [r.status for r in resps] == [200, 200, 200]
    assert connection_calls._in_flight == {}


@pytest.mark.asyncio
@pytest.mark.usefixtures("gateway")
async def test_ctx_connection_call_runs_the_same_path_for_its_own_app() -> None:
    ctx = AppContext(name=APP, data_dir=Path("."))
    out = await ctx.connection_call(SLUG, "getJiraIssue", {"issueIdOrKey": "PROJ-1"})
    assert out["structuredContent"] == {"key": "PROJ-1"}
    other = AppContext(name="other", data_dir=Path("."))
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await other.connection_call(SLUG, "getJiraIssue", {"issueIdOrKey": "PROJ-1"})
    assert err.value.code == "unknown_connection_call"


@pytest.mark.asyncio
async def test_a_refused_caller_is_audited(
    gateway: tuple[TestClient, FakeMcp], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, vendor = gateway
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    resp = await client.post(_PATH, json=_BODY, headers={"X-Test-Caller": "teammate"})
    assert resp.status == 403 and vendor.seen == []
    assert [(r["outcome"], r["error"]) for r in rows] == [("denied", "forbidden")]
    assert "caller=refused connection=atlassian tool=<invalid>" in rows[0]["resources"]


def _enable_request(user: str) -> Any:
    from aiohttp.test_utils import make_mocked_request

    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER)
    req = make_mocked_request("POST", f"/api/apps/{APP}/enable", app=app, match_info={"name": APP})
    req["app"] = ""
    req["user"] = user
    return req


@pytest.mark.parametrize(
    ("user", "consent", "refused"),
    [
        ("U_TEAMMATE", {"connectionCalls": ENTRIES[:1]}, True),
        ("U_TEAMMATE", {"api": ["/api/x"], "connectionCalls": []}, False),
        (OWNER, {"connectionCalls": ENTRIES[:1]}, False),
    ],
)
def test_only_the_host_owner_may_approve_connection_calls(
    user: str, consent: dict[str, list[str]], refused: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps.routes_connections import connection_consent_refusal

    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    resp = connection_consent_refusal(_enable_request(user), consent)
    assert (resp is not None) is refused
    if resp is not None:
        assert resp.status == 403 and json.loads(resp.body)["code"] == "owner_only"
        assert [r["outcome"] for r in rows] == ["denied"]
        assert "tool=getJiraIssue" in rows[0]["resources"]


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
    req = _enable_request("U_TEAMMATE")

    async def read_json() -> Any:
        return {"grantsConsent": {"connectionCalls": ENTRIES[:1]}}

    req.json = read_json  # type: ignore[method-assign]
    monkeypatch.setattr(type(req), "can_read_body", property(lambda _self: True))
    resp = await routes_facade.handle_enable_app(req)
    assert resp.status == 403 and json.loads(resp.body)["code"] == "owner_only"
    assert called == []


# --- automatic updates and adoption pins ---------------------------------------------------


def test_an_added_connection_tool_is_a_widening_an_automatic_update_refuses() -> None:
    from kiro_crew.apps.update_consent import widened_permissions

    old = {"connectionCalls": {SLUG: TOOLS[:1]}}
    assert widened_permissions(old, {"connectionCalls": {SLUG: TOOLS[:1]}}) == []
    assert widened_permissions(old, {"connectionCalls": {SLUG: TOOLS}}) == ["connectionCalls"]
    assert widened_permissions(old, {"connectionCalls": {}}) == []
    assert widened_permissions(None, {"connectionCalls": {SLUG: TOOLS[:1]}}) == ["connectionCalls"]


def test_the_pin_tool_holds_a_declaration_at_its_seam_level(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import importlib.util
    import sys

    from builtin_adoption_helpers import repository_manifest, write_tree

    from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL

    path = Path(__file__).resolve().parents[1] / "scripts" / "adoption_pin.py"
    spec = importlib.util.spec_from_file_location("adoption_pin_tool", path)
    assert spec is not None and spec.loader is not None
    tool = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "adoption_pin_tool", tool)
    spec.loader.exec_module(tool)
    manifest = repository_manifest(permissions={"connectionCalls": {SLUG: TOOLS[:1]}})
    level = tool._seam_level_uses(write_tree(tmp_path / "tree", manifest))
    assert level == {"app.json permissions.connectionCalls": 72}
    assert APP_SDK_LEVEL >= 72


# --- vendor text the app receives ----------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize("is_error", [True, False])
async def test_a_result_that_echoes_the_bearer_or_a_secret_reaches_the_app_scrubbed(
    vendor: FakeMcp, is_error: bool
) -> None:
    secret = github_classic(seed=21)
    vendor.result = {
        "content": [{"type": "text", "text": f"request had Authorization: Bearer {TOKEN}"}],
        "structuredContent": {"debug": {"headers": [f"Bearer {TOKEN}", secret]}, "n": 3},
        "isError": is_error,
    }
    out = await _call()
    text = json.dumps(out)
    assert TOKEN not in text and secret[:20] not in text
    assert out["isError"] is is_error and out["structuredContent"]["n"] == 3
    assert out["content"][0]["type"] == "text"


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_result_the_credential_pass_cannot_check_is_withheld(
    vendor: FakeMcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps import app_redaction

    def broken(_text: str) -> str:
        raise RuntimeError("no policy")

    monkeypatch.setattr(app_redaction, "redacted_for_app", broken)
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (502, "connection_result_withheld")
    vendor.call_error = {"code": -32000, "message": f"echo {TOKEN}"}
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert err.value.upstream["message"] == connection_mcp.WITHHELD
    assert TOKEN not in json.dumps(err.value.body())


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_result_nested_too_deep_is_a_bad_reply(vendor: FakeMcp) -> None:
    deep: dict[str, Any] = {}
    node = deep
    for _ in range(connection_mcp.MAX_RESULT_DEPTH + 1):
        node["n"] = {}
        node = node["n"]
    vendor.result = {"content": [], "structuredContent": deep}
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert err.value.code == "connection_bad_reply"


class _RawReply(FakeMcp):
    """Answers ``tools/call`` with a fixed raw body instead of a JSON-RPC message."""

    def __init__(self, body: bytes, content_type: str, status: int = 200) -> None:
        super().__init__()
        self.raw = (body, content_type, status)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        raw = await request.read()  # aiohttp keeps it, so the base handler reads it again
        msg = json.loads(raw) if raw else {}
        if isinstance(msg, dict) and msg.get("method") == "tools/call":
            body, ctype, status = self.raw
            return web.Response(body=body, status=status, headers={"Content-Type": ctype})
        return await super().handle(request)


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
@pytest.mark.parametrize(
    ("body", "ctype", "status", "code"),
    [
        (b"data: " + b"[" * 200_000 + b"\n\n", "text/event-stream", 200, "connection_bad_reply"),
        (b"[" * 200_000, "application/json", 200, "connection_bad_reply"),
        (b"[" * 4000, "application/json", 500, "connection_call_failed"),
    ],
    ids=["event-stream", "json", "error-body"],
)
async def test_a_reply_nested_past_the_parser_is_an_error_code_not_a_crash(
    monkeypatch: pytest.MonkeyPatch, body: bytes, ctype: str, status: int, code: str
) -> None:
    fake = _RawReply(body, ctype, status)
    app = web.Application()
    app.router.add_route("*", "/mcp", fake.handle)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setattr(connection_mcp, "resolve_proxy", lambda _url: None)
    monkeypatch.setattr(
        connection_calls, "mcp_endpoint", lambda _slug: str(server.make_url("/mcp"))
    )
    try:
        with pytest.raises(connection_calls.ConnectionCallError) as err:
            await _call()
        assert err.value.code == code
    finally:
        await connection_mcp.drain_closes()
        await server.close()


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_an_unexpected_failure_still_answers_a_code_and_is_audited(
    vendor: FakeMcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )

    def boom(*_a: Any) -> Any:
        raise LookupError(f"leaked {TOKEN}")

    monkeypatch.setattr(connection_mcp, "scrub_result", boom)
    with pytest.raises(connection_calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code) == (502, "connection_bad_reply")
    assert TOKEN not in json.dumps(err.value.body())
    assert [(r["outcome"], r["error"]) for r in rows] == [("error", "connection_bad_reply")]


@pytest.mark.asyncio
@pytest.mark.usefixtures("approved")
async def test_a_schema_refusal_quotes_nothing_the_vendor_wrote(vendor: FakeMcp) -> None:
    schema = {"type": "object", "properties": {TOKEN: {"type": "string"}}, "required": [TOKEN]}
    vendor.tools = [{"name": "getJiraIssue", "inputSchema": schema}]
    for _ in range(2):  # the fresh tool list, then the cached one
        with pytest.raises(connection_calls.ConnectionCallError) as err:
            await _call(arguments={})
        assert err.value.code == "connection_invalid_arguments"
        assert TOKEN not in json.dumps(err.value.body())


def test_both_call_families_share_one_set_of_bounds_and_one_error_contract() -> None:
    from kiro_crew.apps import app_call_plumbing as plumbing
    from kiro_crew.apps import kiro_calls

    assert issubclass(connection_calls.ConnectionCallError, plumbing.AppCallError)
    assert issubclass(kiro_calls.KiroCallError, plumbing.AppCallError)
    for name in ("MAX_REQUEST_BYTES", "MAX_INPUT_DEPTH", "MAX_IN_FLIGHT"):
        assert getattr(connection_calls, name) is getattr(plumbing, name)
        assert getattr(kiro_calls, name) is getattr(plumbing, name)
    counts: dict[str, int] = {}
    assert all(plumbing.enter(counts, APP) for _ in range(plumbing.MAX_IN_FLIGHT))
    assert not plumbing.enter(counts, APP)
    for _ in range(plumbing.MAX_IN_FLIGHT):
        plumbing.leave(counts, APP)
    assert counts == {}
