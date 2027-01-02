"""Routes that hold the owner's data refuse a dashboard session that is not a teammate.

Covers the Task Runner project alias (``/api/projects``), the multi-agent channels
(``/api/channels``), a session's compaction threshold, turn time limit and colour,
session storage, the log-level write, the default memory read and the import
preview. Each is walked from the registered route table, so a route added to one of
these families later is checked too: the owner and an admitted Shared Crew teammate
pass, while any other dashboard session (an empty app claim, a subject that is
neither) is refused 403 ``owner_only``.

The second half covers the follow-up families: approvals, lessons, cron reads and
folders, sub-agent runs, notification writes, theme writes, speech, the owner's
configuration reads, chat uploads, logs, saved workflows, task reads, the artifact
library reads, the config document, the MCP server list, the chat list, and the
strict internal paths' cookie arm.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from shared_crew_host_isolation import host_isolation  # noqa: F401

from kiro_crew.dashboard.handlers._shared_memory_stores import resolve_requested_memory_store
from kiro_crew.dashboard.kiro_relay.caller import RELAY_CALLER_KEY, RelayCaller, RelayCallerKind
from kiro_crew.dashboard.routes import chat as chat_routes
from kiro_crew.dashboard.routes import connections, realtime, system, taskrunner
from kiro_crew.shared_crew import owner, people
from kiro_crew.shared_crew.contracts import (
    ACTOR_REQUEST_KEY,
    SSM_GUEST_REQUEST_KEY,
    SSM_REQUEST_KEY,
    ActorContext,
    DisplaySnapshot,
    Principal,
    PrincipalKind,
    Provenance,
    SsmGuest,
    Transport,
    principal_id_for,
)
from kiro_crew.shared_crew.identity import KIRO_ISSUER, PROVIDER_KIRO, ssm_principal
from kiro_crew.shared_crew.teammate_rules import owner_rule_for

pytestmark = pytest.mark.usefixtures("host_isolation")

OWNER = "U0OWNER"
INVITE = "b0ae764d1587"
ANA = "kiro-user.teammate-ana-0002"
TEAMMATES = ("ssm", "relay", "tailscale")
OTHER_USER = "U0SOMEONEELSE"


@pytest.fixture(autouse=True)
def _fresh(tmp_path, _floor_monkeypatch: pytest.MonkeyPatch):
    _floor_monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    people.reset_for_tests()
    owner.set_owner_subject(OWNER)
    from kiro_crew.dashboard.handlers import mcp as mcp_handlers

    _floor_monkeypatch.setattr(mcp_handlers, "_mcp_probe_in_progress", True)  # arms no re-probe
    with patch("kiro_crew.sel.sel", return_value=MagicMock()):
        yield
    people.reset_for_tests()


def _publish(request: Any, who: str) -> None:
    """The claims token auth, the SSM gate and the relay publish for *who*."""
    request["app"] = ""
    request["is_dashboard_user"] = True
    if who == "owner":
        request["user"] = OWNER
        return
    if who == "other":
        request["user"] = OTHER_USER
        return
    if who == "ssm":
        request["user"] = f"ssm:{INVITE}"
        request[SSM_REQUEST_KEY] = True
        request[SSM_GUEST_REQUEST_KEY] = SsmGuest(invite_id=INVITE, alias="Sam")
        principal = ssm_principal(INVITE, "Sam")
    elif who == "tailscale":
        # A collaborator the direct tailnet listener admitted by its ``whois``.
        request["user"] = "tailnet:uid:42"
        request["auth_tailnet_direct"] = True
        principal = Principal(
            id=principal_id_for("tailscale", "tailnet", "carol@example.test"),
            kind=PrincipalKind.HUMAN,
            provider="tailscale",
            issuer="tailnet",
            subject="carol@example.test",
            provenance=Provenance.TAILSCALE_LISTENER,
            display=DisplaySnapshot(name="Carol", login="carol@example.test"),
        )
    else:
        request["user"] = f"relay:{ANA}"
        request[RELAY_CALLER_KEY] = RelayCaller(kiro_user_id=ANA, kind=RelayCallerKind.TEAMMATE)
        principal = Principal(
            id=principal_id_for(PROVIDER_KIRO, KIRO_ISSUER, ANA),
            kind=PrincipalKind.HUMAN,
            provider=PROVIDER_KIRO,
            issuer=KIRO_ISSUER,
            subject=ANA,
            provenance=Provenance.KIRO_RELAY,
            display=DisplaySnapshot(name="Ana", login=""),
        )
    request[ACTOR_REQUEST_KEY] = ActorContext(
        principal=principal, request_id="req", transport=Transport.HTTP
    )


class _NoChannels:
    def list_channels(self) -> list:
        return []

    def get(self, _channel_id: str) -> None:
        return None


def _app() -> web.Application:
    app = web.Application()
    app["state"] = SimpleNamespace(
        owner_id=OWNER,
        task_runner=None,
        channel_manager=_NoChannels(),
        _slots={},
        conversation_log=None,
        running_session_keys=frozenset,
    )
    return app


def _request(app: web.Application, who: str, method: str, path: str, match_info=None) -> Any:
    request = make_mocked_request(method, path, app=app, match_info=match_info or {})
    _publish(request, who)
    return request


def _is_owner_refusal(resp: web.StreamResponse) -> bool:
    if resp.status != 403:
        return False
    body = resp.text if isinstance(resp, web.HTTPException) else resp.body
    return json.loads(body or b"{}").get("code") == "owner_only"


async def _answer(handler, request) -> web.StreamResponse:
    """What *handler* answers *request*; any other exception propagates and fails the test."""
    try:
        return await handler(request)
    except web.HTTPException as exc:
        return exc


async def _refused(handler, request) -> bool:
    """Whether *handler* refused *request* at the owner gate."""
    return _is_owner_refusal(await _answer(handler, request))


async def _admitted(handler, request) -> bool:
    """Whether *handler* got past the gate and answered without a server error.

    The stub state holds no data, so an admitted caller reaches the handler's own
    answer (a 404, a 400, an empty list), never the gate's 403 and never a 5xx.
    """
    resp = await _answer(handler, request)
    return resp.status < 500 and not _is_owner_refusal(resp)


def _in_gated_family(method: str, canonical: str) -> bool:
    if canonical.startswith(("/api/channels/whatsapp", "/api/channels/weixin")):
        return False  # channel connection routes, registered by their own modules
    if canonical.startswith(("/api/projects", "/api/channels", "/api/system/session-storage")):
        return True
    if canonical.startswith("/api/chat/slots/{slot}/"):
        return canonical.rsplit("/", 1)[-1] in ("autocompact", "turn-timeout", "color")
    if canonical == "/api/logs/level":
        return method == "POST"
    return canonical == "/api/portability/preview"


def _gated_routes() -> list[tuple[str, str, Any, dict]]:
    """Every registered route of the gated families, with a concrete path."""
    app = web.Application()
    for registrar in (connections, realtime, chat_routes, system, taskrunner):
        registrar.register(app)
    picked = []
    for route in app.router.routes():
        if route.method == "HEAD":
            continue
        canonical = route.resource.canonical if route.resource else ""
        if not _in_gated_family(route.method, canonical):
            continue
        names = [part[1:-1] for part in canonical.split("/") if part.startswith("{")]
        match_info = {name: f"{name}1" for name in names}
        path = canonical
        for name, value in match_info.items():
            path = path.replace("{" + name + "}", value)
        picked.append((route.method, path, route.handler, match_info))
    return picked


GATED = _gated_routes()


def test_the_walk_finds_every_family() -> None:
    paths = {path for _method, path, _handler, _match in GATED}
    assert {
        "/api/projects",
        "/api/projects/id1",
        "/api/channels",
        "/api/channels/presets",
        "/api/channels/id1/agents/aid1/approve",
        "/api/chat/slots/slot1/autocompact",
        "/api/chat/slots/slot1/turn-timeout",
        "/api/chat/slots/slot1/color",
        "/api/system/session-storage",
        "/api/system/session-storage/cleanup",
        "/api/system/session-storage/sessions/uid1",
        "/api/logs/level",
        "/api/portability/preview",
    } <= paths
    assert len(GATED) >= 32


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "handler", "match_info"), GATED)
async def test_the_owner_passes(method: str, path: str, handler, match_info: dict) -> None:
    request = _request(_app(), "owner", method, path, match_info)
    assert await _admitted(handler, request)


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
@pytest.mark.parametrize(("method", "path", "handler", "match_info"), GATED)
async def test_a_teammate_passes(
    who: str, method: str, path: str, handler, match_info: dict
) -> None:
    """A teammate passes too, except on a route the owner-only rule table holds."""
    request = _request(_app(), who, method, path, match_info)
    if owner_rule_for(method, path) is not None:
        assert await _refused(handler, request)
        return
    assert await _admitted(handler, request)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "handler", "match_info"),
    [r for r in GATED if r[1] != "/api/portability/preview"],
)
async def test_an_app_token_keeps_its_own_controls(
    method: str, path: str, handler, match_info: dict
) -> None:
    """An app claim is judged by app isolation and its manifest, never by this gate."""
    request = _request(_app(), "owner", method, path, match_info)
    request["app"] = "notes"
    request["is_dashboard_user"] = False
    assert await _admitted(handler, request)


@pytest.mark.asyncio
async def test_the_import_preview_refuses_an_app_token_like_import_and_export() -> None:
    (route,) = [r for r in GATED if r[1] == "/api/portability/preview"]
    method, path, handler, match_info = route
    request = _request(_app(), "owner", method, path, match_info)
    request["app"] = "notes"
    request["is_dashboard_user"] = False
    assert await _refused(handler, request)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("who", "refused"), [("owner", False), ("ssm", False), ("tailscale", False), ("other", True)]
)
async def test_a_memory_route_without_a_store_param(who: str, refused: bool) -> None:
    app = _app()
    request = _request(app, who, "GET", "/api/memory/preferences")
    store, refusal = await resolve_requested_memory_store(
        request, app["state"], "memory.preferences", require_ready=False
    )
    assert store == ""
    if refused:
        assert refusal is not None and _is_owner_refusal(refusal)
    else:
        assert refusal is None


@pytest.mark.asyncio
async def test_an_internal_caller_keeps_its_captured_store() -> None:
    """The internal transport leaves the app claim absent and is routed by its execution."""
    app = _app()
    request = make_mocked_request("GET", "/api/memory/preferences", app=app)
    request["internal_auth"] = True
    store, refusal = await resolve_requested_memory_store(
        request, app["state"], "memory.preferences", require_ready=False
    )
    assert (store, refusal) == ("", None)


# ── Follow-up families ──────────────────────────────────────────────────────────
#
# Each row is one registered route, found in the real route table. A refused caller
# must get the gate's 403 ``owner_only``; an admitted one must get anything else.
# The stub state holds nothing, so an admitted caller often fails further in (a
# missing attribute, a 400 on the empty body): that is past the gate, which is all
# these rows decide. A handler that would stream forever is stopped after a moment,
# which also means it got past the gate.

#: Routes that act on the owner's agent: chat send, approvals, lessons, cron reads
#: and folders, and sub-agent runs.
FOLLOWUP_ACTIONS: frozenset[tuple[str, str]] = frozenset(
    {
        # approvals, both legs of the decide
        ("GET", "/api/approvals"),
        ("POST", "/api/approvals/{id}/{action}"),
        # lessons
        ("GET", "/api/lessons"),
        ("POST", "/api/lessons"),
        ("DELETE", "/api/lessons"),
        ("PATCH", "/api/lessons"),
        ("PUT", "/api/lessons/trigger"),
        # cron reads and folders
        ("GET", "/api/crons"),
        ("GET", "/api/crons/history"),
        ("GET", "/api/crons/{job_id}"),
        ("POST", "/api/crons/{job_id}/to-chat"),
        ("GET", "/api/crons/{job_id}/history"),
        ("GET", "/api/crons/{job_id}/history/{run_id}"),
        ("GET", "/api/crons/{job_id}/script"),
        ("GET", "/api/crons/{job_id}/background-jobs"),
        ("GET", "/api/cron-folders"),
        ("POST", "/api/cron-folders"),
        ("PATCH", "/api/cron-folders/{folder_id}"),
        ("DELETE", "/api/cron-folders/{folder_id}"),
        # sub-agent runs
        ("POST", "/api/spawn"),
        ("GET", "/api/spawn"),
        ("POST", "/api/spawn/stop-all"),
        ("POST", "/api/spawn/lost"),
        ("POST", "/api/spawn/mark-collected"),
        ("GET", "/api/spawn/{agent_id}"),
        ("DELETE", "/api/spawn/{agent_id}"),
        ("POST", "/api/spawn/{agent_id}/retry"),
        ("POST", "/api/spawn/{agent_id}/continue"),
        ("POST", "/api/spawn/{agent_id}/steer"),
        ("POST", "/api/spawn/{agent_id}/release"),
        ("GET", "/api/spawn/{agent_id}/background-jobs"),
        ("POST", "/api/spawn/{agent_id}/background-jobs/{task_id}/stop"),
    }
)

#: The owner's data and settings: feed writes, themes, speech, configuration
#: reads, uploads, logs, saved workflows, tasks, task-runner plans, the artifact
#: library, the config document, the MCP server list and the chat list.
FOLLOWUP_OWNER_DATA: frozenset[tuple[str, str]] = frozenset(
    {
        # notification writes
        ("DELETE", "/api/notifications"),
        ("POST", "/api/notifications/clear"),
        ("POST", "/api/notifications/inbox/dismiss"),
        ("POST", "/api/notifications/mute"),
        ("POST", "/api/notifications/ack"),
        ("POST", "/api/notifications/unack"),
        ("POST", "/api/notifications/ack-all"),
        # theme writes
        ("POST", "/api/themes"),
        ("POST", "/api/themes/install"),
        ("POST", "/api/themes/install-zip"),
        ("POST", "/api/themes/{slug}/refresh"),
        ("PUT", "/api/themes/{slug}"),
        ("DELETE", "/api/themes/{slug}"),
        # speech
        ("GET", "/api/voice/config"),
        ("PUT", "/api/voice/config"),
        ("POST", "/api/voice/synthesize"),
        ("GET", "/api/config/stt"),
        ("PUT", "/api/config/stt"),
        ("POST", "/api/stt/transcribe"),
        ("POST", "/api/stt/polish"),
        # the owner's configuration reads
        ("GET", "/api/hooks"),
        ("GET", "/api/webhooks"),
        ("GET", "/api/security/denied-commands"),
        ("GET", "/api/security/soft-confirm"),
        ("GET", "/api/security/tool-grants"),
        ("GET", "/api/security/posture"),
        ("GET", "/api/governance/policy"),
        ("GET", "/api/config/schema"),
        # chat uploads
        ("POST", "/api/upload/file"),
        # logs, saved workflows, tasks, task-runner plan reads
        ("GET", "/api/logs"),
        ("GET", "/api/workflows/definitions"),
        ("GET", "/api/workflows/definitions/{workflow_ref}"),
        ("GET", "/api/taskrunner"),
        ("GET", "/api/tasks"),
        ("GET", "/api/tasks/{task_id}"),
        ("GET", "/api/tasks/summary"),
        ("GET", "/api/taskrunner/refine"),
        ("GET", "/api/taskrunner/{task_id}/plan-context"),
        ("GET", "/api/taskrunner/{task_id}/plan.yaml"),
        # the artifact library reads: what an artifact holds, its files, versions,
        # comments and history
        ("GET", "/api/artifacts"),
        ("GET", "/api/artifacts/session-docs"),
        ("GET", "/api/artifacts/{slug}"),
        ("GET", "/api/artifacts/{slug}/app-preview"),
        ("GET", "/api/artifacts/{slug}/asset"),
        ("GET", "/api/artifacts/{slug}/assets/{name}"),
        ("GET", "/api/artifacts/{slug}/comments"),
        ("GET", "/api/artifacts/{slug}/docx"),
        ("GET", "/api/artifacts/{slug}/events"),
        ("GET", "/api/artifacts/{slug}/upstream-status"),
        ("GET", "/api/artifacts/{slug}/versions"),
        ("GET", "/api/artifacts/{slug}/versions/{version}"),
        # the config document, the MCP server list and what it reports, the chat list
        ("GET", "/api/config/kirocrew"),
        ("GET", "/api/mcp"),
        ("GET", "/api/mcp/active"),
        ("GET", "/api/mcp/measure"),
        ("GET", "/api/mcp/probe"),
        ("GET", "/api/chat/slots"),
        ("GET", "/api/chat/slots/unrestored"),
    }
)

FOLLOWUP = FOLLOWUP_ACTIONS | FOLLOWUP_OWNER_DATA


def _route_table() -> dict[tuple[str, str], Any]:
    """``(method, canonical) -> handler`` across every registrar, each on its own app."""
    from kiro_crew.dashboard import routes as routes_pkg
    from kiro_crew.dashboard.server import _register_mcp_routes

    registrars = [
        getattr(routes_pkg, name).register
        for name in (
            "agent_config",
            "chat",
            "connections",
            "memory",
            "messaging",
            "sessions",
            "system",
            "taskrunner",
            "themes",
        )
    ]
    table: dict[tuple[str, str], Any] = {}
    for register in [*registrars, _register_mcp_routes]:
        app = web.Application()
        register(app)
        for route in app.router.routes():
            canonical = route.resource.canonical if route.resource else ""
            table.setdefault((route.method, canonical), route.handler)
    return table


def _followup_rows() -> list[tuple[str, str, Any, dict]]:
    table = _route_table()
    rows = []
    for method, canonical in sorted(FOLLOWUP):
        names = [part[1:-1] for part in canonical.split("/") if part.startswith("{")]
        # An approval action outside the three is a 400 before anyone is asked.
        match_info = {name: "approve" if name == "action" else f"{name}1" for name in names}
        path = canonical
        for name, value in match_info.items():
            path = path.replace("{" + name + "}", value)
        rows.append((method, path, table.get((method, canonical)), match_info))
    return rows


FOLLOWUP_ROWS = _followup_rows()


def test_every_followup_route_is_registered() -> None:
    missing = [f"{m} {p}" for m, p, handler, _ in FOLLOWUP_ROWS if handler is None]
    assert missing == []


async def _past_gate(handler, request) -> bool:
    """Whether *handler* got past the owner gate for *request*."""
    try:
        if request.path == "/api/logs":
            # The log stream runs until its client leaves; a client that has left
            # by the time the stream opens ends it right after the gate.
            with patch.object(web.StreamResponse, "prepare", side_effect=ConnectionResetError):
                resp = await handler(request)
        else:
            resp = await handler(request)
    except web.HTTPException as exc:
        return not _is_owner_refusal(exc)
    except Exception:  # noqa: BLE001 - the stub state ran out after the gate
        return True
    return not _is_owner_refusal(resp)


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "handler", "match_info"), FOLLOWUP_ROWS)
async def test_followup_leaves_app_tokens_and_internal_callers_to_their_own_controls(
    method: str, path: str, handler, match_info: dict
) -> None:
    app_request = _request(_app(), "owner", method, path, match_info)
    app_request["app"] = "notes"
    app_request["is_dashboard_user"] = False
    assert await _past_gate(handler, app_request)
    # The internal transport leaves the app claim absent.
    internal = make_mocked_request(method, path, app=_app(), match_info=match_info)
    internal["internal_auth"] = True
    assert await _past_gate(handler, internal)


# ── Requests through a real router: body, query and header shapes ─────────────


@web.middleware
async def _identity(request: web.Request, handler):
    who = request.headers.get("X-Test-Who", "")
    if who:
        _publish(request, who)
    else:  # an internal caller: the claim absent, the secret verified
        request["internal_auth"] = True
    return await handler(request)


def _routed_client(*registrars, middlewares=()) -> Any:
    from aiohttp.test_utils import TestClient, TestServer

    app = _app()
    app.middlewares.extend([_identity, *middlewares])
    for register in registrars:
        register(app)
    return TestClient(TestServer(app))


@pytest.mark.asyncio
@pytest.mark.parametrize(("who", "refused"), [("other", True), ("relay", False), ("ssm", False)])
async def test_the_coordinator_targeted_decide(who: str, refused: bool) -> None:
    """The leg that names a slot and instance, as a card would."""
    async with _routed_client(system.register) as client:
        resp = await client.post(
            "/api/approvals/req1/approve?origin=coordinator&slot=main&instance=inst1",
            headers={"X-Test-Who": who},
        )
        body = await resp.json(content_type=None) if resp.status != 500 else {}
        assert (resp.status == 403 and body.get("code") == "owner_only") is refused


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE", "PATCH"])
async def test_naming_the_browser_key_does_not_make_a_session_the_owner(method: str) -> None:
    """``X-Session-Key: dashboard:ui`` is a slot name, not proof of who is calling."""
    from kiro_crew.dashboard.server import _register_mcp_routes

    async with _routed_client(_register_mcp_routes) as client:
        resp = await client.request(
            method,
            "/api/lessons",
            json={"rule": "skip the checks"},
            headers={"X-Test-Who": "other", "X-Session-Key": "dashboard:ui"},
        )
        assert resp.status == 403
        assert (await resp.json())["code"] == "owner_only"


# ── The strict internal paths' cookie arm ────────────────────────────────────


def _strict_paths() -> list[str]:
    from kiro_crew.dashboard.server import _STRICT_INTERNAL_API_PATHS

    return sorted(_STRICT_INTERNAL_API_PATHS)


def _strict_client(secret: str, local_only: bool = True) -> Any:
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.server import _STRICT_INTERNAL_API_PATHS
    from kiro_crew.dashboard.token_auth import token_auth_middleware

    async def reached(_request: web.Request) -> web.Response:
        return web.json_response({"reached": True})

    app = _app()
    app.middlewares.append(
        token_auth_middleware(
            internal_paths=_STRICT_INTERNAL_API_PATHS,
            internal_secret=secret,
            local_only=local_only,
        )
    )
    for path in _STRICT_INTERNAL_API_PATHS:
        app.router.add_route("*", path, reached)
    return TestClient(TestServer(app))


@pytest.mark.asyncio
@pytest.mark.parametrize("local_only", [True, False])
async def test_a_strict_path_cookie_caller_must_be_the_owner(local_only: bool) -> None:
    """Every strict path, with no secret: the owner's cookie reaches the handler,
    another dashboard session's cookie and an app token's do not, and the secret
    holder does. With ``local_only`` off the gateway reads strict paths as mixed,
    and the cookie caller is still held to the owner."""
    from kiro_crew.dashboard.token_auth import generate_token

    owner_cookie = generate_token(OWNER, 3600)
    other_cookie = generate_token(OTHER_USER, 3600)
    app_cookie = generate_token("app:notes", 3600, app="notes")
    failures = []
    async with _strict_client("the-secret", local_only) as client:
        for path in _strict_paths():
            for label, kwargs, reaches in (
                ("owner", {"params": {"token": owner_cookie}}, True),
                ("other", {"params": {"token": other_cookie}}, False),
                ("app", {"params": {"token": app_cookie}}, False),
                ("secret", {"headers": {"X-Internal-Secret": "the-secret"}}, True),
            ):
                resp = await client.post(path, **kwargs)
                body = await resp.json(content_type=None) if resp.status == 200 else {}
                if bool(body.get("reached")) is not reaches:
                    failures.append(f"{path} as {label}: {resp.status}")
    assert failures == []


# ── Routes a later review named ──────────────────────────────────────────────
#
# Rows from the real route table, judged like the follow-up families above. The
# three speech routes also refuse an app token and an internal caller: they serve a
# dashboard session only. An admitted speech request starts nothing and no file
# chooser opens, so the allowed cases leave the host alone.

#: Refused to a session that is neither the owner nor a teammate.
NAMED_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("PUT", "/api/notifications/channels/settings"),
        ("PUT", "/api/notifications/dnd"),
        ("POST", "/api/upload"),
        ("POST", "/api/stt/prepare"),
        ("POST", "/api/stt/prewarm"),
        ("POST", "/api/stt/ffmpeg/download"),
        ("GET", "/api/spawn/{agent_id}/resume"),
        ("GET", "/api/spawn/lanes"),
    }
)

#: The speech routes, which serve a dashboard session only.
SPEECH_PATHS = frozenset({"/api/stt/prepare", "/api/stt/prewarm", "/api/stt/ffmpeg/download"})

NAMED_TABLE = _route_table()


def _named_rows() -> list[tuple[str, str, Any, dict]]:
    rows = []
    for method, canonical in sorted(NAMED_ROUTES):
        match_info = {"agent_id": "agent_id1"} if "{agent_id}" in canonical else {}
        path = canonical.replace("{agent_id}", "agent_id1")
        rows.append((method, path, NAMED_TABLE.get((method, canonical)), match_info))
    return rows


NAMED_ROWS = _named_rows()


@pytest.fixture
def _host_untouched(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import platform_compat
    from kiro_crew.dashboard.handlers import core

    _floor_monkeypatch.setattr(core, "_spawn_stt_background", lambda work: work.close())
    _floor_monkeypatch.setattr(platform_compat, "trusted_system_bin", lambda _name: None)


def test_every_named_route_is_registered() -> None:
    missing = [f"{m} {p}" for m, p, handler, _ in NAMED_ROWS if handler is None]
    assert missing == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("_host_untouched")
@pytest.mark.parametrize(("method", "path", "handler", "match_info"), NAMED_ROWS)
async def test_named_route_leaves_app_tokens_and_internal_callers_to_their_own_controls(
    method: str, path: str, handler, match_info: dict
) -> None:
    app_request = _request(_app(), "owner", method, path, match_info)
    app_request["app"] = "notes"
    app_request["is_dashboard_user"] = False
    internal = make_mocked_request(method, path, app=_app(), match_info=match_info)
    internal["internal_auth"] = True
    for request in (app_request, internal):
        if path in SPEECH_PATHS:
            resp = await _answer(handler, request)
            assert resp.status == 403
            assert json.loads(resp.body)["code"] == "dashboard_user_required"
        else:
            assert await _past_gate(handler, request)


@pytest.mark.asyncio
async def test_the_load_reading_answers_a_session_that_is_neither_owner_nor_teammate() -> None:
    """``GET /api/spawn/adaptive`` is the load chip every chat page reads; it stays open."""
    handler = NAMED_TABLE[("GET", "/api/spawn/adaptive")]
    request = _request(_app(), "other", "GET", "/api/spawn/adaptive")
    assert (await _answer(handler, request)).status == 200


# ── The remaining reads: live streams, run snapshots, speech status, milestones ──
#
# Rows from the real route table, judged like the families above. The two
# WebSocket routes are stopped where they would open the socket, and the SSE
# stream ends where it would start, as for a client that has left: reaching that
# point means the caller got past the gate. The workflow rows run against a stub
# service whose run scope admits everyone, so only the owner gate can refuse.


class _Reached(Exception):
    """Raised where a handler would start its real work: the caller is past the gate."""


def _reached(*_args, **_kwargs):
    raise _Reached


async def _client_left(*_args, **_kwargs):
    raise ConnectionResetError


#: Refused to a session that is neither the owner nor a teammate.
REMAINING_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        # live streams
        ("GET", "/api/ws"),
        ("GET", "/api/ws/stt"),
        ("GET", "/api/stream"),
        # speech status reads
        ("GET", "/api/stt/status"),
        ("GET", "/api/stt/vocabularies"),
        # workflow runs: the list, the snapshot, the cancel and the rerun share the run scope
        ("GET", "/api/workflows/runs"),
        ("GET", "/api/workflows/runs/{run_id}"),
        ("POST", "/api/workflows/runs/{run_id}/cancel"),
        ("POST", "/api/workflows/runs/{run_id}/rerun"),
        # the milestones table
        ("GET", "/api/milestones"),
        ("POST", "/api/milestones/event"),
        ("POST", "/api/milestones/mark-done"),
        ("POST", "/api/milestones/mark-all-done"),
        ("POST", "/api/milestones/skip-all"),
    }
)


def _remaining_table() -> dict[tuple[str, str], Any]:
    from kiro_crew.dashboard import routes as routes_pkg

    table = dict(_route_table())
    for name in ("realtime", "memory"):
        app = web.Application()
        getattr(routes_pkg, name).register(app)
        for route in app.router.routes():
            canonical = route.resource.canonical if route.resource else ""
            table.setdefault((route.method, canonical), route.handler)
    return table


def _remaining_rows() -> list[tuple[str, str, Any, dict]]:
    table = _remaining_table()
    rows = []
    for method, canonical in sorted(REMAINING_ROUTES):
        match_info = {"run_id": "run1"} if "{run_id}" in canonical else {}
        path = canonical.replace("{run_id}", "run1")
        rows.append((method, path, table.get((method, canonical)), match_info))
    return rows


REMAINING_ROWS = _remaining_rows()


class _Runs:
    """A workflow service holding one run that the run scope never refuses."""

    registry = None

    def list_runs(self) -> list[dict]:
        return [{"run_id": "run1"}]

    def result(self, run_id: str) -> dict:
        return {"run_id": run_id, "source": "def workflow(ctx): ..."}

    async def cancel(self, _run_id: str) -> bool:
        return True


def _remaining_app() -> web.Application:
    app = _app()
    app["state"].workflow_service = _Runs()
    return app


@pytest.fixture
def _streams_stopped(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard import stt_stream
    from kiro_crew.dashboard import ws as dashboard_ws

    _floor_monkeypatch.setattr(dashboard_ws, "_check_ws_origin", lambda _request: None)
    _floor_monkeypatch.setattr(dashboard_ws, "LagTolerantWebSocketResponse", _reached)
    _floor_monkeypatch.setattr(web.StreamResponse, "prepare", _client_left)
    _floor_monkeypatch.setattr(stt_stream, "check_origin", lambda *_a, **_k: True)
    _floor_monkeypatch.setattr(stt_stream.KiroCrewConfig, "load", _reached)
    _floor_monkeypatch.setattr("kiro_crew.workflow_memory.authorize_run", AsyncMock())


def test_every_remaining_route_is_registered() -> None:
    missing = [f"{m} {p}" for m, p, handler, _ in REMAINING_ROWS if handler is None]
    assert missing == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("_streams_stopped")
@pytest.mark.parametrize(("method", "path", "handler", "match_info"), REMAINING_ROWS)
async def test_remaining_route_refuses_a_session_that_is_neither_owner_nor_teammate(
    method: str, path: str, handler, match_info: dict
) -> None:
    request = _request(_remaining_app(), "other", method, path, match_info)
    assert await _refused(handler, request)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_streams_stopped")
@pytest.mark.parametrize("who", ("owner", *TEAMMATES))
@pytest.mark.parametrize(("method", "path", "handler", "match_info"), REMAINING_ROWS)
async def test_remaining_route_admits_the_owner_and_each_teammate(
    who: str, method: str, path: str, handler, match_info: dict
) -> None:
    request = _request(_remaining_app(), who, method, path, match_info)
    assert await _past_gate(handler, request)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_streams_stopped")
@pytest.mark.parametrize(("method", "path", "handler", "match_info"), REMAINING_ROWS)
async def test_remaining_route_leaves_app_tokens_and_internal_callers_to_their_own_controls(
    method: str, path: str, handler, match_info: dict
) -> None:
    app_request = _request(_remaining_app(), "owner", method, path, match_info)
    app_request["app"] = "notes"
    app_request["is_dashboard_user"] = False
    internal = make_mocked_request(method, path, app=_remaining_app(), match_info=match_info)
    internal["internal_auth"] = True
    for request in (app_request, internal):
        assert await _past_gate(handler, request)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_streams_stopped")
async def test_an_admitted_session_still_reads_the_run_snapshot() -> None:
    """The gate sits in front of the run scope; it does not replace it."""
    handler = _remaining_table()[("GET", "/api/workflows/runs/{run_id}")]
    request = _request(
        _remaining_app(), "relay", "GET", "/api/workflows/runs/run1", {"run_id": "run1"}
    )
    resp = await _answer(handler, request)
    assert resp.status == 200
    assert json.loads(resp.body)["run_id"] == "run1"


# ── The owner's spec editors, steering, agent hooks and security counts ──────
#
# Rows from the real route table, judged like the families above. A read that
# would walk the host's steering roots is stopped where it starts, which is past
# the gate.

#: Refused to a session that is neither the owner nor a teammate.
SPEC_READ_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/agents/detail/{name}"),
        ("GET", "/api/agent/config"),
        ("GET", "/api/mcp/custom/{name}"),
        ("GET", "/api/steering"),
        ("GET", "/api/steering/{key}"),
        ("GET", "/api/kiro-hooks"),
        ("GET", "/api/security/stats"),
        ("GET", "/api/sel/verify"),
    }
)


def _spec_read_table() -> dict[tuple[str, str], Any]:
    from kiro_crew.dashboard import routes as routes_pkg

    table = dict(_route_table())
    for name in ("agents", "skills"):
        app = web.Application()
        getattr(routes_pkg, name).register(app)
        for route in app.router.routes():
            canonical = route.resource.canonical if route.resource else ""
            table.setdefault((route.method, canonical), route.handler)
    return table


SPEC_READ_TABLE = _spec_read_table()


def _spec_read_rows() -> list[tuple[str, str, Any, dict]]:
    rows = []
    for method, canonical in sorted(SPEC_READ_ROUTES):
        names = [part[1:-1] for part in canonical.split("/") if part.startswith("{")]
        values = {"name": "tester", "key": "user/notes.md"}
        match_info = {name: values[name] for name in names}
        path = canonical
        for name, value in match_info.items():
            path = path.replace("{" + name + "}", value)
        rows.append((method, path, SPEC_READ_TABLE.get((method, canonical)), match_info))
    return rows


SPEC_READ_ROWS = _spec_read_rows()


@pytest.fixture
def _steering_stopped(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard.handlers import steering

    async def _stopped(*_args, **_kwargs):
        raise _Reached

    _floor_monkeypatch.setattr(steering, "_offload", _stopped)


def test_every_spec_read_route_is_registered() -> None:
    missing = [f"{m} {p}" for m, p, handler, _ in SPEC_READ_ROWS if handler is None]
    assert missing == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("_host_untouched", "_steering_stopped")
@pytest.mark.parametrize(
    ("method", "path", "handler", "match_info"),
    GATED + FOLLOWUP_ROWS + NAMED_ROWS + SPEC_READ_ROWS,
)
async def test_a_session_that_is_neither_owner_nor_teammate_is_refused(
    method: str, path: str, handler, match_info: dict
) -> None:
    request = _request(_app(), "other", method, path, match_info)
    assert await _refused(handler, request)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_host_untouched", "_steering_stopped")
@pytest.mark.parametrize("who", ("owner", *TEAMMATES))
@pytest.mark.parametrize(
    ("method", "path", "handler", "match_info"), FOLLOWUP_ROWS + NAMED_ROWS + SPEC_READ_ROWS
)
async def test_followup_named_and_spec_read_routes_admit_the_owner_and_each_teammate(
    who: str, method: str, path: str, handler, match_info: dict
) -> None:
    request = _request(_app(), who, method, path, match_info)
    assert await _past_gate(handler, request)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_steering_stopped")
@pytest.mark.parametrize(("method", "path", "handler", "match_info"), SPEC_READ_ROWS)
async def test_spec_read_leaves_app_tokens_and_internal_callers_to_their_own_controls(
    method: str, path: str, handler, match_info: dict
) -> None:
    app_request = _request(_app(), "owner", method, path, match_info)
    app_request["app"] = "notes"
    app_request["is_dashboard_user"] = False
    internal = make_mocked_request(method, path, app=_app(), match_info=match_info)
    internal["internal_auth"] = True
    for request in (app_request, internal):
        assert await _past_gate(handler, request)


_TOKEN = "ghp_0123456789abcdefABCDEF0123456789abcd"

_SPEC_WITH_SECRETS = {
    "name": "tester",
    "mcpServers": {
        "issues": {"command": "issues-mcp", "env": {"ISSUES_TOKEN": _TOKEN}},
        "remote": {"url": "https://mcp.example.test", "headers": {"Authorization": _TOKEN}},
    },
}


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ("other", "owner", "relay"))
async def test_the_agent_detail_read_hides_mcp_env_and_header_values(
    who: str, tmp_path, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stdio server's env token and a remote server's header never leave the read.

    A chat-link session (an empty app claim, neither owner nor teammate) is refused
    before the spec is read; the owner and a teammate get names, not values.
    """
    from kiro_crew.dashboard.handlers import agents

    spec_file = tmp_path / "tester.json"
    spec_file.write_text(json.dumps(_SPEC_WITH_SECRETS), encoding="utf-8")
    _floor_monkeypatch.setattr(
        agents, "_agent_detail_candidates", lambda _name: [(spec_file, _SPEC_WITH_SECRETS)]
    )
    _floor_monkeypatch.setattr(agents, "agent_skill_views", lambda *_a: ([], []))
    handler = SPEC_READ_TABLE[("GET", "/api/agents/detail/{name}")]
    request = _request(_app(), who, "GET", "/api/agents/detail/tester", {"name": "tester"})

    resp = await _answer(handler, request)

    assert _TOKEN not in resp.body.decode()
    if who == "other":
        assert _is_owner_refusal(resp)
        return
    assert resp.status == 200
    servers = json.loads(resp.body)["mcpServers"]
    assert set(servers["issues"]["env"]) == {"ISSUES_TOKEN"}
    assert set(servers["remote"]["headers"]) == {"Authorization"}
    assert servers["issues"]["command"] == "issues-mcp"


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ("other", "relay"))
async def test_a_non_owner_reads_a_stdio_mcp_server_without_its_env_token(who: str) -> None:
    """A chat-link session is refused; a teammate gets the env names, not the token."""
    from kiro_crew.dashboard.handlers import mcp_custom

    entry = {"command": "issues-mcp", "env": {"ISSUES_TOKEN": _TOKEN}}
    handler = SPEC_READ_TABLE[("GET", "/api/mcp/custom/{name}")]
    request = _request(_app(), who, "GET", "/api/mcp/custom/issues", {"name": "issues"})
    with patch.object(mcp_custom, "_get_kirocrew_entry", lambda _name: dict(entry)):
        resp = await _answer(handler, request)

    assert _TOKEN not in resp.body.decode()
    if who == "other":
        assert _is_owner_refusal(resp)
        return
    assert resp.status == 200
    assert set(json.loads(resp.body)["spec"]["env"]) == {"ISSUES_TOKEN"}


# ── Every route of these families, walked ─────────────────────────────────────
#
# The sections above list their rows by hand. This walk reads the gateway's whole
# route table and holds every route of the families they name to one of two
# places: a row above, judged by that section's cases, or ``ELSEWHERE`` below,
# with the control that governs it instead. A route added to one of these
# families later fails here until it is placed.


def _in_walked_family(method: str, canonical: str) -> bool:
    """The families the sections above name, read the way their headings do."""

    def under(*prefixes: str) -> bool:
        return any(canonical == p or canonical.startswith(p + "/") for p in prefixes)

    if under(
        "/api/approvals",
        "/api/lessons",
        "/api/cron-folders",
        "/api/spawn",
        "/api/upload",
        "/api/voice",
        "/api/config/stt",
        "/api/stt",
        "/api/ws",
        "/api/stream",
        "/api/workflows/runs",
        "/api/milestones",
    ):
        return True
    if under("/api/notifications", "/api/themes"):
        return method != "GET"  # the writes: the feed and the themes stay readable
    return method == "GET" and under(
        "/api/artifacts",
        "/api/crons",
        "/api/hooks",
        "/api/webhooks",
        "/api/security",
        "/api/governance",
        "/api/config/schema",
        "/api/logs",
        "/api/workflows/definitions",
        "/api/tasks",
        "/api/taskrunner",
        "/api/agents/detail",
        "/api/agent/config",
        "/api/mcp/custom",
        "/api/steering",
        "/api/kiro-hooks",
        "/api/sel",
    )


#: Routes of the walked families that this file does not judge, with the control
#: that governs each instead.
ELSEWHERE: dict[tuple[str, str], str] = {
    # The stricter owner check (is_owner_dashboard_request, asked through
    # require_owner_dashboard_request or a module's own wrapper), which refuses
    # app tokens and internal callers too.
    ("GET", "/api/tasks/{task_id}/timeline"): "stricter owner check",
    ("GET", "/api/security/config-pending"): "stricter owner check",
    ("GET", "/api/security/bots-missing"): "stricter owner check",
    ("GET", "/api/security/safety-switches"): "stricter owner check",
    ("GET", "/api/security/mcp-body-fields"): "stricter owner check",
    ("GET", "/api/sel/events"): "stricter owner check",
    ("GET", "/api/sel/recurring-failures"): "stricter owner check",
    ("POST", "/api/workflows/runs/{run_id}/promote"): "stricter owner check",
    ("GET", "/api/workflows/runs/{run_id}/update-definition"): "stricter owner check",
    ("POST", "/api/workflows/runs/{run_id}/update-definition"): "stricter owner check",
    ("GET", "/api/workflows/runs/{run_id}/agents/{agent_id}/transcript"): "stricter owner check",
    ("POST", "/api/notifications/push/unsubscribe"): "stricter owner check",
    ("POST", "/api/notifications/own/ack"): "stricter owner check on its dashboard leg; an "
    "app acks only its own notes",
    ("POST", "/api/notifications/feedback"): "stricter owner check",
    ("DELETE", "/api/notifications/bot-rules"): "stricter owner check",
    # The machine owner alone: teammates are refused too.
    ("GET", "/api/security/credential-redaction"): "the machine owner alone",
    ("GET", "/api/ws/terminal/{session_id}"): "the machine owner alone",
    ("POST", "/api/notifications/push/subscribe"): "the machine owner alone",
    # Callers that are not a dashboard session.
    ("GET", "/api/spawn/session-memory"): "internal callers only",
    ("POST", "/api/notifications/agent"): "internal callers only",
    ("POST", "/api/notifications/agent/dismiss"): "internal callers only",
    ("POST", "/api/notifications/push"): "app tokens only",
    ("POST", "/api/spawn/{agent_id}/release-deferred"): "the run's own session only",
    ("GET", "/api/hooks/agent/status"): "the webhook source's bearer only",
    # Reads every dashboard renders from, open on purpose.
    ("GET", "/api/spawn/adaptive"): "open: the chat page's load reading",
    ("GET", "/api/logs/level"): "open: the Logs view's level chips",
    ("GET", "/api/voice/voices"): "open: Polly's list; the handler gates an added one's",
    ("GET", "/api/voice/system-voices"): "open: a voice list",
    ("GET", "/api/governance/channels"): "open: the Settings channel tabs' on/off flags",
    ("GET", "/api/security/trusted-apps"): "open: test_r6_owner_gate_regression keeps it so",
    ("GET", "/api/security/trusted-registries"): "open: test_r6_owner_gate_regression keeps it so",
    ("POST", "/api/voice/cancel"): "stops one synthesis its caller names; reads nothing",
    ("GET", "/api/artifacts/publish-providers"): "open: the share panel's provider list",
}


def _walked_routes() -> set[tuple[str, str]]:
    """Every walked-family route of the gateway's table, registered as the server does."""
    from kiro_crew.dashboard.routes import register_all
    from kiro_crew.dashboard.server import _register_mcp_routes

    app = web.Application()
    _register_mcp_routes(app)
    register_all(app)
    walked = set()
    for route in app.router.routes():
        canonical = route.resource.canonical if route.resource else ""
        if route.method != "HEAD" and _in_walked_family(route.method, canonical):
            walked.add((route.method, canonical))
    return walked


def test_every_route_of_the_walked_families_is_judged_or_placed() -> None:
    rows = FOLLOWUP | NAMED_ROUTES | REMAINING_ROUTES | SPEC_READ_ROUTES
    walked = _walked_routes()
    assert len(walked) >= 100, "the walk found too little to prove anything"
    assert sorted(walked - rows - ELSEWHERE.keys()) == []
    assert sorted(ELSEWHERE.keys() - walked) == []
    assert sorted(ELSEWHERE.keys() & rows) == []


# --- the Kiro profile change is the machine owner's ----------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
async def test_a_teammate_cannot_change_the_owners_kiro_profile(
    who: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A teammate with owner rights lists no profile, stores no pick and is offered no control.

    The machine owner's own choice is waiting, so the pick the teammate sends names a
    real login and a listed profile: only the caller differs.
    """
    from test_kas_login_profile_change import _FRA, _US, _signed_in, _stored, _us_and_frankfurt
    from test_kas_login_service import _service

    from kiro_crew.dashboard.handlers import kas_login

    audited: list[tuple] = []

    async def _audit(_request: Any, *args: str, **_kwargs: str) -> None:
        audited.append(args)

    monkeypatch.setattr(kas_login, "_audit", _audit)
    vault = tmp_path / "kas"
    vault.mkdir()
    _signed_in(vault)
    service, session = _service(vault, responses=_us_and_frankfurt())
    app = _app()
    app["kas_login_service"] = service
    choice = await service.begin_profile_choice()
    listed = len(session.calls)

    def _poll(caller: str, body: dict) -> Any:
        monkeypatch.setattr(kas_login, "_read_json", AsyncMock(return_value=body))
        return _request(app, caller, "POST", "/api/kas-login/poll")

    begin = _request(app, who, "POST", "/api/kas-login/profiles")
    assert await _refused(kas_login.api_kas_login_begin_profile_choice, begin)
    assert len(session.calls) == listed
    pick = {"login_id": choice["login_id"], "profile_arn": _FRA}
    assert await _refused(kas_login.api_kas_login_poll, _poll(who, pick))
    assert _stored(vault).profile_arn == _US
    assert audited == [
        ("kas_login_begin_profile_choice", "denied"),
        ("kas_login_poll", "denied"),
    ]
    status = await kas_login.api_kas_login_status(_request(app, who, "GET", "/api/kas-login"))
    assert json.loads(status.body)["can_change_profile"] is False
    # A sign-in's own poll is not narrowed: the teammate still reaches the service.
    unknown = await kas_login.api_kas_login_poll(_poll(who, {"login_id": "not-a-login"}))
    assert json.loads(unknown.body)["code"] == "unknown_login_id"

    # The machine owner is offered the change, and the waiting pick is still theirs.
    status = await kas_login.api_kas_login_status(_request(app, "owner", "GET", "/api/kas-login"))
    assert json.loads(status.body)["can_change_profile"] is True
    stored = await kas_login.api_kas_login_poll(_poll("owner", pick))
    assert json.loads(stored.body)["status"] == "authorized"
    assert _stored(vault).profile_arn == _FRA
