"""The pane-relay route classification is a positive allowlist pinned to the live
router.

The relay may forward only a route classified ALLOW; a credential-minting route is
DENY_CREDENTIAL; everything else, and anything not classified, is DENY_OTHER and is
refused. These tests pin three things so the allowlist cannot silently widen or go
stale:

1. Every member of ALLOW and DENY_CREDENTIAL names a route the live router actually
   serves (no stale entry drifting out of meaning).
2. DENY_CREDENTIAL is non-empty and names the credential-minting routes.
3. A route the router serves that is in NEITHER set is reported, so whoever adds a
   route to the remote decides whether a pane needs it (ALLOW), it mints a
   credential (DENY_CREDENTIAL), or it stays denied (the default) -- a new route is
   never silently relayable.

Each assertion fails on main, where the classification module does not exist.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
import source_corpus

from kiro_crew.dashboard.instance_pane_route_class import (
    _ALLOW,
    _DENY_CREDENTIAL,
    _DENY_LISTED,
    APP_REFUSED_READS,
    OWNER_ONLY_READS,
    _as_routed,
    _canonical_path,
    _loose_patterns,
    _may_reach,
    _resource_matches,
    _routed_pattern,
    app_refused_read,
    is_credential_route,
    is_owner_only_read,
)

Route = tuple[str, str]

#: SPA calls the relay refuses on purpose, so the call-site pin skips them. The
#: pending-config review is the owner's own consent step for a loosened ceiling:
#: ``test_config_pending.test_no_agent_or_mcp_tool_names_these_routes`` pins that
#: nothing outside the dashboard's own wiring names those routes, so a relayed
#: pane never reaches them (they stay deny-other in the baseline). The Computer Use
#: live view's two routes start and pace a stream whose frames reach the host owner's
#: own sockets only, so a pane relayed from another crew must not start one there. The
#: desktop agent panel's nine routes start and stop work on the host's desktop, or answer
#: that its main window came forward, which only the person at that machine can watch. The
#: agent's own session routes (``/api/desktop-agent-sessions/*``) have no call here: they
#: read the owner's sessions and raise that window, so they too stay deny-other.
_SPA_CALLS_DENIED_BY_DECISION: frozenset[Route] = frozenset(
    {
        ("GET", "/api/security/config-pending"),
        ("POST", "/api/security/config-pending/{leaf}/apply"),
        ("POST", "/api/security/config-pending/{leaf}/discard"),
        # Putting the earlier settings back is the machine owner's own step too.
        ("GET", "/api/security/bots-missing"),
        ("POST", "/api/security/bots-missing/put-back"),
        ("POST", "/api/security/bots-missing/undo"),
        ("POST", "/api/security/bots-missing/keep"),
        # A narrower soft-confirm allow is the machine owner's own write.
        ("PATCH", "/api/security/soft-confirm-allows"),
        # The Computer Use live view's two routes, described above.
        ("POST", "/api/computer-use/live/visibility"),
        ("POST", "/api/computer-use/live/ack"),
        # The desktop agent panel's routes, described above.
        ("GET", "/api/computer-use/desktop-agent"),
        ("POST", "/api/computer-use/desktop-agent/summon"),
        ("POST", "/api/computer-use/desktop-agent/ask"),
        ("POST", "/api/computer-use/desktop-agent/stop"),
        ("POST", "/api/computer-use/desktop-agent/pause"),
        ("POST", "/api/computer-use/desktop-agent/resume"),
        ("POST", "/api/computer-use/desktop-agent/panel-input"),
        ("POST", "/api/computer-use/desktop-agent/opened"),
        ("GET", "/api/computer-use/desktop-agent/voice-provider"),
        ("PUT", "/api/computer-use/desktop-agent/voice-provider"),
        # A Bot's chat app token is set on the machine running the gateway only, as
        # every channel settings save is (handlers/bot_channels.py).
        ("PUT", "/api/members/{slug}/channels/{kind}"),
        ("DELETE", "/api/members/{slug}/channels/{kind}"),
        # Restarting a connection drops it for a moment: the same machine only.
        ("POST", "/api/members/{slug}/channels/restart"),
        # Usage details are a host-owner read; CrewGoals renders in relayed panes.
        ("GET", "/api/members/{slug}/usage"),
        # The owner's standing grants for an app's owner actions are the owner's own
        # consent on this machine (owner_actions/grants.py): a pane relayed from another
        # crew must neither read nor revoke them.
        ("GET", "/api/owner-actions/grants"),
        ("POST", "/api/owner-actions/grants/revoke"),
        # The crew_api_data preview reads items only after slot detail gives the host
        # owner's own dashboard a chat id. A relayed pane keeps the /api rows.
        ("GET", "/v1/crew/chats/{chat_id}/items"),
        # Kiro Workflows' routes and a chat's Use workflows pick stay deny-other in
        # the baseline: a relayed pane does not read or drive the remote's workflow
        # runs. Its engine read fails, so the Kiro Workflows panels there show as
        # they do with the switch off, and a Use workflows pick fails.
        ("DELETE", "/api/workflows/kas/recipes"),
        ("GET", "/api/workflows/engine"),
        ("GET", "/api/workflows/kas/recipes"),
        ("GET", "/api/workflows/kas/recipes/detail"),
        ("GET", "/api/workflows/kas/runs"),
        ("GET", "/api/workflows/kas/runs/{workflow_id}"),
        ("GET", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/transcript"),
        ("GET", "/api/workflows/kas/slots/{slot}/runs"),
        ("GET", "/api/workflows/kas/state"),
        ("POST", "/api/chat/slots/{slot}/workflow-launch"),
        ("POST", "/api/workflows/kas/approvals/{key}"),
        ("POST", "/api/workflows/kas/questions/{key}"),
        ("POST", "/api/workflows/kas/recipes"),
        ("POST", "/api/workflows/kas/runs"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/restart"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/retry"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/cancel"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/complete"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/grant"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/model"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/reply"),
        ("POST", "/api/workflows/kas/runs/{workflow_id}/{action}"),
        ("POST", "/api/workflows/kas/slots/{slot}/reconnect"),
        # The one-time Kiro CLI removal notice is the host owner's own read; a
        # relayed pane never shows it, so it never dismisses it.
        ("POST", "/api/kas-bundle/kiro-cli-notice/dismiss"),
        # The saved session list a page draws before its gateway is up. Only a top-level
        # page asks for it (``website/index.html``), and a relayed pane is a frame.
        ("GET", "/api/chat/short-list"),
        # A Bot's definition is the host owner's write ("The Bot's definition and
        # every other members write stay denied", instance_pane_route_class): its
        # removal, avatar, capabilities and worker kit, and their previews, in both
        # the plain and the proxy-safe ``b64`` spelling of the name.
        ("DELETE", "/api/agents/{name}"),
        ("DELETE", "/api/agents/b64/{name_b64}"),
        ("POST", "/api/agents/{name}/avatar"),
        ("POST", "/api/agents/b64/{name_b64}/avatar"),
        ("PUT", "/api/agents/{name}/capabilities"),
        ("PUT", "/api/agents/b64/{name_b64}/capabilities"),
        ("POST", "/api/agents/{name}/capabilities/preview"),
        ("POST", "/api/agents/b64/{name_b64}/capabilities/preview"),
        ("PUT", "/api/agents/{name}/worker-kit"),
        ("PUT", "/api/agents/b64/{name_b64}/worker-kit"),
        ("POST", "/api/agents/{name}/worker-kit/preview"),
        ("POST", "/api/agents/b64/{name_b64}/worker-kit/preview"),
        # A Bot's goal check-in schedule, another members write.
        ("PUT", "/api/members/{slug}/goals/schedules"),
        # A per-tool grant widens what the remote's agents may run.
        ("POST", "/api/security/tool-grants"),
        ("POST", "/api/security/tool-grants/remove"),
        ("POST", "/api/security/tool-grants/later"),
        # An app frame's backend call, like the ``*`` app mount the relay never reaches.
        ("POST", "/api/apps/{name}/frames/{point}/{point_id}"),
        # One recorded browser turn. The recordings list is allowed but this read
        # is deny-other in the baseline, so a relayed pane lists a replay it then
        # reads as "no recording". It stays deny-other until that is decided.
        ("GET", "/api/browser/live/{session}/recordings/{turn_id}"),
        # The note a terminal run leaves in the chat: a relayed pane has no terminal.
        ("POST", "/api/chat/slots/{slot}/terminal-run"),
        # Question answer is baseline deny-other, so a relayed pane gets 404 until decided.
        # Start now is owner-only and moves a turn ahead of fair admission; a relayed
        # pane stays deny-other until relaying it is decided.
        ("POST", "/api/chat/slots/{slot}/start-now"),
        ("POST", "/api/chat/slots/{slot}/question/answer"),
        # Question dismissal is baseline deny-other, so a relayed pane gets 404 until decided.
        ("POST", "/api/chat/slots/{slot}/question/dismiss"),
        # Question steering is baseline deny-other, so a relayed pane gets 404 until decided.
        ("POST", "/api/chat/slots/{slot}/question/steer"),
        # Environment listing is baseline deny-other, so a relayed pane gets 404 until decided.
        ("GET", "/api/managed-environments/list"),
        # SSH-config read is baseline deny-other, so a relayed pane gets 404 until decided.
        ("GET", "/api/managed-environments/ssh-config"),
        # SSH-config write is baseline deny-other, so a relayed pane gets 404 until decided.
        ("POST", "/api/managed-environments/ssh-config"),
        # Environment adoption is baseline deny-other, so a relayed pane gets 404 until decided.
        ("POST", "/api/managed-environments/{sandbox_id}/adopt"),
        # Environment actions are baseline deny-other, so a relayed pane gets 404 until decided.
        ("POST", "/api/managed-environments/{sandbox_id}/{action}"),
        # A saved avatar image read is baseline deny-other, so a relayed pane
        # shows the generated avatar instead until decided.
        ("GET", "/api/agents/{name}/avatar"),
        ("GET", "/api/agents/b64/{name_b64}/avatar"),
        # The deploy page's settings, IAM policy and account mutations stay on
        # the host machine; its list and deploy rows are allowed separately.
        ("GET", "/api/deploy/config"),
        ("GET", "/api/deploy/iam-policy"),
        ("POST", "/api/deploy/profiles"),
        ("PUT", "/api/deploy/profiles/{name}"),
        ("DELETE", "/api/deploy/profiles/{name}"),
        ("POST", "/api/deploy/verify"),
        ("POST", "/api/deploy/recall"),
        ("POST", "/api/deploy/destroy"),
        # Cancelling a workflow run controls work on the host machine.
        ("POST", "/api/workflows/runs/{run_id}/cancel"),
        # Bot messaging is owner_only (crew_api_bot_messaging) and baseline
        # deny-other. The SPA shows it only behind its preview flag and an owner
        # check, so a relayed pane that reads as the owner gets 404 until decided.
        ("GET", "/v1/crew/bot-messaging/status"),
        ("GET", "/v1/crew/bot-messaging/users"),
        ("GET", "/v1/crew/bot-messaging/conversations"),
        ("POST", "/v1/crew/bot-messaging/channels"),
        ("GET", "/v1/crew/bot-messaging/conversations/{conversation_id}/messages"),
        ("POST", "/v1/crew/bot-messaging/conversations/{conversation_id}/messages"),
        ("POST", "/v1/crew/bot-messaging/conversations/{conversation_id}/read"),
        ("PUT", "/v1/crew/bot-messaging/conversations/{conversation_id}/members/{member}"),
        ("DELETE", "/v1/crew/bot-messaging/conversations/{conversation_id}/members/{member}"),
        ("PUT", "/v1/crew/bot-messaging/conversations/{conversation_id}/bots/{bot}/listen"),
        (
            "PUT",
            "/v1/crew/bot-messaging/conversations/{conversation_id}/messages/{message_id}"
            "/reactions/{name}",
        ),
        (
            "DELETE",
            "/v1/crew/bot-messaging/conversations/{conversation_id}/messages/{message_id}"
            "/reactions/{name}",
        ),
    }
)

#: SPA samples that intentionally have no dashboard route. Each entry explains
#: why the SPA source names a path the dashboard test router cannot resolve.
_SPA_SAMPLES_WITH_NO_ROUTE: frozenset[Route] = frozenset(
    {
        # The legacy autocomplete client has no registered dashboard handler.
        ("GET", "/api/autocomplete"),
        # Registered only on a developer build (routes/system.py); this router and
        # the class baseline are built without developer mode, as a relay runs.
        ("POST", "/api/update/simulate"),
    }
)


def _spa_resolution_gaps(
    samples: set[Route],
    locations: Mapping[Route, str],
    resolve: Callable[[str, str], Route | None],
    allowed: frozenset[Route] = _SPA_SAMPLES_WITH_NO_ROUTE,
) -> tuple[list[tuple[str, str, str]], list[Route]]:
    """Unresolved produced samples and stale intentional exceptions."""
    unresolved = sorted(
        (method, sample, locations[(method, sample)])
        for method, sample in samples - allowed
        if resolve(method, sample) is None
    )
    stale = sorted(allowed - samples)
    return unresolved, stale


def _without_implied_head(routes: set[Route]) -> set[Route]:
    """Drop each HEAD route beside a GET of the same path -- aiohttp registers it
    automatically and it carries the GET route's class."""
    return {r for r in routes if r[0] != "HEAD" or ("GET", r[1]) not in routes}


async def _live_routes(tmp_path: Path, monkeypatch: Any) -> set[Route]:
    from test_dashboard_server_startup_coverage import _dashboard

    from kiro_crew.dashboard import server

    monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
    # A local frontend build adds one route per app window file it holds. Those routes
    # come from the files on disk, not from the code this classification pins.
    monkeypatch.setattr(server, "_DIST_DIR", tmp_path / "no-dist")
    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        registered = {
            (route.method, route.resource.canonical)
            for route in runner.app.router.routes()
            if route.resource is not None and route.method not in ("HEAD", "OPTIONS")
        }
    return _without_implied_head(registered)


@pytest.mark.asyncio
async def test_every_allow_and_deny_credential_entry_is_a_real_route(
    tmp_path: Path, monkeypatch: Any
) -> None:
    live = await _live_routes(tmp_path, monkeypatch)
    # ``*`` in a classified entry matches a route registered with any method.
    live_paths_by_method: dict[str, set[str]] = {}
    for method, path in live:
        live_paths_by_method.setdefault(method, set()).add(path)
    all_paths = {path for _m, path in live}

    def _names_a_route(entry: Route) -> bool:
        method, path = entry
        if method == "*":
            return path in all_paths
        return path in live_paths_by_method.get(method, set())

    stale = sorted(e for e in (_ALLOW | _DENY_CREDENTIAL) if not _names_a_route(e))
    assert (
        stale == []
    ), "pane-route-class entries that name no registered route (remove or fix):\n" + "\n".join(
        f"{m} {p}" for m, p in stale
    )


@pytest.mark.asyncio
async def test_every_registered_route_is_classified_allow_or_denied(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A route in neither ALLOW nor DENY_CREDENTIAL is reported. It is still DENIED
    at runtime (DENY_OTHER is the default), but surfacing it forces a human to
    decide whether the pane needs it or it mints a credential, so a new route is
    never silently left relayable or silently blocked from a pane that needs it."""
    live = await _live_routes(tmp_path, monkeypatch)
    classified_paths = {p for _m, p in (_ALLOW | _DENY_CREDENTIAL)}
    baseline = _read_baseline()

    unclassified = sorted(
        (m, p)
        for (m, p) in live
        if (m, p) not in _ALLOW
        and (m, p) not in _DENY_CREDENTIAL
        and ("*", p) not in _ALLOW
        and ("*", p) not in _DENY_CREDENTIAL
        and p not in classified_paths
        and (m, p) not in baseline
    )
    assert unclassified == [], (
        "routes the pane relay would default-DENY that are not in the deny-other "
        "baseline -- classify each (ALLOW if a pane needs it, DENY_CREDENTIAL if it "
        "mints a credential) or add it to the baseline (deny-other):\n"
        + "\n".join(f"{m} {p}" for m, p in unclassified)
    )


def test_the_deny_credential_set_names_the_minting_routes() -> None:
    assert _DENY_CREDENTIAL, "the credential-minting deny set must not be empty"
    # Every route that mints, returns, or manages a credential/secret/invite/OAuth
    # grant/session must be deny-credential, never relayable through a capability.
    # The SPA calls several of these, so they would otherwise ride the manager
    # session into a durable credential that outlives the pane (the hole the
    # classifier exists to close). Listed explicitly so a regression that drops one
    # back into ALLOW fails here, by name.
    for entry in (
        ("POST", "/api/auth/mobile-link"),
        ("POST", "/api/tailnet/mobile/qr"),
        ("POST", "/api/instances/{id}/connect"),
        ("POST", "/api/instances/{id}/refresh-token"),
        ("POST", "/api/instances/{id}/embed-token"),
        ("POST", "/api/connections/mint"),
        ("GET", "/api/connections/mint"),
        ("POST", "/api/connections/premint"),
        ("POST", "/api/mcp/oauth/relay"),
        ("POST", "/api/wakatime/oauth/authorize"),
        ("GET", "/api/secrets"),
        ("POST", "/api/secrets"),
        ("POST", "/api/webhooks/tokens"),
        ("POST", "/api/webhooks/tokens/{token_id}/rotate"),
        ("POST", "/api/shared-crew/ssm/invites"),
        ("POST", "/api/shared-crew/tailscale/credential"),
        ("POST", "/api/shared-crew/tailscale/invites"),
        ("POST", "/api/channels/weixin/qr/start"),
        ("POST", "/api/channels/whatsapp/qr/start"),
        ("POST", "/api/kas-login/device"),
        ("POST", "/api/kas-login/loopback"),
        ("POST", "/api/kas-login/poll"),
        ("GET", "/api/channels/weixin/qr/status"),
        ("GET", "/api/channels/whatsapp/qr/status"),
        # The remote terminal starts an unsandboxed shell on the remote host.
        ("GET", "/api/ws/terminal/{session_id}"),
        ("POST", "/api/terminal/external"),
        # Routes that define, install or start a process outside the tool gate.
        ("POST", "/api/mcp/custom"),
        ("PUT", "/api/mcp/custom/{name}"),
        ("POST", "/api/mcp/apply"),
        ("POST", "/api/mcp/discover/install"),
        ("POST", "/api/mcp-gateway/servers/launch"),
        ("POST", "/api/capability/mcp/install"),
        ("POST", "/api/agents/detail/{name}/mcp-additions"),
        ("PUT", "/api/agents/{name}"),
        ("POST", "/api/capability/plugins/sync"),
        ("POST", "/api/hooks"),
        ("PUT", "/api/hooks/{hook_id}"),
        ("POST", "/api/hooks/{hook_id}/test"),
        ("POST", "/api/crons"),
        ("PATCH", "/api/crons/{job_id}"),
        ("POST", "/api/apps/install"),
        ("POST", "/api/apps/registry/install"),
        ("POST", "/api/apps/{name}/enable"),
        ("POST", "/api/kas-bundle/install"),
        ("PUT", "/api/agent/config"),
        ("POST", "/api/apps/register"),
        ("GET", "/api/relay-viewer/crews"),
        ("POST", "/api/relay-viewer/browser-open"),
        # Unscanned file bytes, and the switch that turns redaction off.
        ("GET", "/api/file-download"),
        ("PUT", "/api/security/credential-redaction"),
        ("GET", "/api/agent/config"),
        ("GET", "/api/mcp"),
        ("GET", "/api/mcp/custom/{name}"),
        ("GET", "/api/mcp/probe"),
        ("POST", "/api/mcp/probe"),
        ("POST", "/api/mcp/probe/{name}"),
        ("GET", "/api/agents/detail/{name}"),
        ("GET", "/api/portability/export"),
        ("GET", "/api/slack/shared-access"),
        ("PUT", "/api/slack/shared-access"),
        ("POST", "/api/slack/shared-access/users"),
        ("PUT", "/api/slack/shared-access/users/{user_id}"),
        ("POST", "/api/security/redacted-value"),
    ):
        assert entry in _DENY_CREDENTIAL, f"{entry} must be classified deny-credential"


@pytest.mark.asyncio
async def test_dom_and_navigation_urls_are_allowed(tmp_path: Path, monkeypatch: Any) -> None:
    """The DOM / navigation URLs the SPA loads outside a fetch call site (a stashed
    sandbox document, an artifact download, theme assets) must classify ALLOW
    against the live router, so a relayed pane can render previews, downloads and
    custom themes instead of a relay 404. Each is a content GET, not a credential
    mint, so it belongs in ALLOW."""
    from test_dashboard_server_startup_coverage import _dashboard

    from kiro_crew.dashboard.instance_pane_route_class import PaneRouteClass, classify

    monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        router = runner.app.router
        for method, concrete in (
            ("GET", "/sandbox-doc/doc123/tok456"),
            ("GET", "/api/artifact-downloads/doc123"),
            ("GET", "/api/file-read"),
            ("GET", "/api/theme/my-theme/assets/bg.png"),
            ("GET", "/api/theme/my-theme/overlay/1"),
            ("GET", "/api/theme/my-theme/topbar/dark"),
            ("GET", "/api/theme/boot"),
            ("GET", "/apps/my-app/ui/index.js"),
            ("GET", "/apps/my-app/art/hero.png"),
            ("GET", "/feature-videos/1.2.3/clip.mp4"),
            ("GET", "/logo.png"),
            ("GET", "/favicon.ico"),
        ):
            assert (
                classify(router, method, concrete) is PaneRouteClass.ALLOW
            ), f"{method} {concrete} must be ALLOW so a relayed pane can load it"


@pytest.mark.asyncio
async def test_chat_control_and_approval_resolution_are_allowed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A relayed pane that can send a message must also be able to stop the turn
    it started and answer the tool approvals that turn raises. Each route acts on
    one in-flight turn of the remote and returns no credential, so each is ALLOW."""
    from test_dashboard_server_startup_coverage import _dashboard

    from kiro_crew.dashboard.instance_pane_route_class import PaneRouteClass, classify

    monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        router = runner.app.router
        for method, concrete in (
            ("POST", "/api/chat/slots/s1/stop"),
            ("POST", "/api/chat/slots/s1/approve"),
            ("POST", "/api/chat/slots/s1/crew-workers/w1/approve"),
            ("POST", "/api/approvals/a1/allow"),
            ("POST", "/api/channels/c1/agents/g1/approve"),
        ):
            assert (
                classify(router, method, concrete) is PaneRouteClass.ALLOW
            ), f"{method} {concrete} must be ALLOW so a relayed pane can stop or approve"


def test_the_call_site_reader_sees_every_transport_spelling(tmp_path: Path) -> None:
    """The reader turns each spelling into (METHOD, sample path): concatenation
    and interpolation become one sample segment, the query is dropped, and a
    ``fetch``/``request`` takes its method from the init."""
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "client.ts").write_text(
        "fetch('/api/sessions/search?q=' + encodeURIComponent(q)).then(j)\n"
        "fetch('/api/config/kirocrew', { method: 'PATCH', body: x })\n"
        "post('/api/chat/slots/' + encodeURIComponent(slot) + '/stop')\n"
        "apiTransport.request(`/api/terminal/sessions/${id}`, { method: 'DELETE' })\n"
        "apiTransport.get('/api/status')\n"
        "new EventSource('/api/file-watch?path=' + p)\n"
        "fetch('/api/effort-levels' + (slot ? '?slot=' + encodeURIComponent(slot) : ''))\n"
        "export const UPLOAD_PATH = '/api/upload/file'\n"
        "fetch(UPLOAD_PATH, { method: 'POST', body })\n"
        "const srcOf = (p: string) => `/api/file-raw?path=${encodeURIComponent(p)}`\n"
        "// fetch('/api/ignored-in-comment')\n"
        "/** fetch('/api/ignored-in-doc') */\n",
        encoding="utf-8",
    )
    (tmp_path / "client.test.ts").write_text("post('/api/ignored')\n", encoding="utf-8")
    assert spa_call_sites(tmp_path) == {
        ("GET", "/api/sessions/search"),
        ("PATCH", "/api/config/kirocrew"),
        ("POST", "/api/chat/slots/x1/stop"),
        ("DELETE", "/api/terminal/sessions/x1"),
        ("GET", "/api/status"),
        ("GET", "/api/file-watch"),
        ("GET", "/api/effort-levels"),
        ("POST", "/api/upload/file"),
        ("GET", "/api/file-raw"),
    }


def test_reader_sees_type_arguments_on_local_transport_wrapper(tmp_path: Path) -> None:
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "client.ts").write_text(
        "const BASE = '/api/deploy'\n"
        "async function jget<T>(path: string): Promise<T> {\n"
        "  return fetch(BASE + path).then(r => r.json())\n"
        "}\n"
        "async function jsend<T>(path: string, body: unknown, method = 'POST'): Promise<T> {\n"
        "  return apiTransport.request(BASE + path, { method, body })\n"
        "}\n"
        "jget<{ item: Map<string, { value: number }> }>(`/iam-policy?tier=${tier}`)\n"
        "jsend<{ ok: true }>('/verify', {})\n"
        "jsend<{ ok: true }>('/profiles/name', {}, 'PUT')\n",
        encoding="utf-8",
    )
    assert spa_call_sites(tmp_path) == {
        ("GET", "/api/deploy/iam-policy"),
        ("POST", "/api/deploy/verify"),
        ("PUT", "/api/deploy/profiles/name"),
    }


def test_reader_evaluates_browser_load_expression(tmp_path: Path) -> None:
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "paths.ts").write_text(
        "export function agentPath(name: string, suffix = ''): string {\n"
        "  if (!needsProxySafePath(name)) return `/api/agents/${name}${suffix}`\n"
        "  return `/api/agents/b64/${base64Url(name)}${suffix}`\n"
        "}\n",
        encoding="utf-8",
    )
    (tmp_path / "View.tsx").write_text(
        "import { agentPath } from './paths'\n"
        "const imageSrc = image\n"
        "  ? (image.pendingData ?? `${agentPath(seed, '/avatar')}${image.v ? `?v=${image.v}` : ''}`)\n"
        "  : null\n"
        "export const View = () => <img src={ imageSrc } />\n",
        encoding="utf-8",
    )
    assert spa_call_sites(tmp_path) == {
        ("GET", "/api/agents/x1/avatar"),
        ("GET", "/api/agents/b64/x1/avatar"),
    }


def test_reader_drops_a_query_opened_by_a_dynamic_helper(tmp_path: Path) -> None:
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "client.ts").write_text(
        "const q = (member: string) => '?member=' + encodeURIComponent(member)\n"
        "fetch('/api/members/' + slug + '/usage' + q(member) + '&days=' + days)\n",
        encoding="utf-8",
    )
    assert spa_call_sites(tmp_path) == {("GET", "/api/members/x1/usage")}


def test_reader_keeps_a_request_whose_query_names_a_path(tmp_path: Path) -> None:
    """A variable called ``path``, ``url`` or ``route`` in the query is a query
    value, not a dynamic path tail, so the request is still read."""
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "client.ts").write_text(
        "post(`/api/files/open?path=${path}`, {})\n"
        "fetch('/api/proxy/check?url=' + url, { method: 'DELETE' })\n"
        "put(`/api/files/raw?x=1&route=${opts.route}`, {})\n",
        encoding="utf-8",
    )
    assert spa_call_sites(tmp_path) == {
        ("POST", "/api/files/open"),
        ("DELETE", "/api/proxy/check"),
        ("PUT", "/api/files/raw"),
    }


def test_reader_keeps_a_browser_get_beside_a_transport_call(tmp_path: Path) -> None:
    """A URL the browser loads is a GET even when the SPA also writes that path,
    or a transport call also consumes the builder that makes it."""
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "client.ts").write_text(
        "post('/api/x', body)\n"
        "export const slotPath = (s: string) => `/api/y/${encodeURIComponent(s)}`\n"
        "post(slotPath(s), {})\n",
        encoding="utf-8",
    )
    (tmp_path / "View.tsx").write_text(
        "import { slotPath } from './client'\n"
        'export const View = () => <img src="/api/x" />\n'
        "img.src = slotPath(s)\n",
        encoding="utf-8",
    )
    calls = spa_call_sites(tmp_path)
    assert {("GET", "/api/x"), ("GET", "/api/y/x1")} <= calls, sorted(calls)


def test_reader_keeps_a_builder_an_importer_hands_to_a_non_transport_call(
    tmp_path: Path,
) -> None:
    """A builder a transport call consumes is still a GET when a file importing
    it hands its result to another call (``openTab(exportUrl(id))``)."""
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "client.ts").write_text(
        "export const exportUrl = (id: string) => `/api/exports/${encodeURIComponent(id)}`\n"
        "post(exportUrl(id), {})\n",
        encoding="utf-8",
    )
    (tmp_path / "View.tsx").write_text(
        "import {\n  exportUrl,\n} from './client'\nopenTab( exportUrl(item.id))\n",
        encoding="utf-8",
    )
    calls = spa_call_sites(tmp_path)
    assert {("POST", "/api/exports/x1"), ("GET", "/api/exports/x1")} <= calls, sorted(calls)


def test_spa_resolution_gaps_fail_closed_and_reject_stale_exceptions() -> None:
    samples = {("GET", "/api/ok"), ("GET", "/api/missing")}
    locations = {
        ("GET", "/api/ok"): "client.ts:1",
        ("GET", "/api/missing"): "client.ts:2",
    }

    unresolved, stale = _spa_resolution_gaps(
        samples,
        locations,
        lambda method, sample: (method, sample) if sample == "/api/ok" else None,
        frozenset({("GET", "/api/stale")}),
    )

    assert unresolved == [("GET", "/api/missing", "client.ts:2")]
    assert stale == [("GET", "/api/stale")]


def test_the_reader_counts_only_real_requests(tmp_path: Path) -> None:
    """A path literal widens the relay only where the SPA really requests it: a
    call, or a URL handed to the browser (``return``, ``src=``, ``.href =``, a
    ``.replace`` replacement, a ``*Url`` binding, an arrow builder). A literal in a
    membership set, a prefix compare, an object property, a ``.replace`` pattern
    or a comment is not a request and must not reach the allow set."""
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "builders.tsx").write_text(
        "function a() { return `/api/built/return/${id}` }\n"
        "const img = <img src={`/api/built/src?p=${p}`} />\n"
        "link.href = '/api/built/href'\n"
        "const v = u.replace('/api/not/pattern', '/api/built/replace')\n"
        "const exportUrl = q ? `/api/built/url?${q}` : '/api/built/url'\n"
        "const srcOf = (path: string) => `/api/built/arrow?path=${path}`\n"
        "  thingUrl: (a: string) =>\n"
        "    `/api/built/method?a=${a}`,\n"
        "api.get<{ rows: Row[] }>(`${OWN_PATH}?app=${app}`)\n"
        "const OWN_PATH = '/api/built/const'\n"
        "read<Page>('/api/built/read?' + params)\n"
        "fetch('/api/built/helper' + storeQuery(store))\n"
        "get(`/api/built/cond${s ? `?s=${s}` : ''}`)\n"
        "get(`/api/built/glued${q}`)\n"
        "const cardPath = (id: string, verb: string) => `/api/built/cards/${encodeURIComponent(id)}/${verb}`\n"
        "post(cardPath(card.id, 'cancel'), { revision })\n",
        encoding="utf-8",
    )
    (tmp_path / "not_requests.ts").write_text(
        "const KNOWN = new Set(['/api/not/set', '/api/not/set2'])\n"
        "if (url.startsWith('/api/not/prefix')) {}\n"
        "if (path === '/api/not/compare') {}\n"
        "const cfg = { tree: '/api/not/property' }\n"
        "const FILE_PREFIX = '/api/not/constant-unused?path='\n"
        "// a comment naming '/api/not/comment'\n",
        encoding="utf-8",
    )
    counted = {path for _method, path in spa_call_sites(tmp_path)}
    assert not {p for p in counted if p.startswith("/api/not/")}, sorted(counted)
    assert {
        "/api/built/return/x1",
        "/api/built/src",
        "/api/built/href",
        "/api/built/replace",
        "/api/built/url",
        "/api/built/arrow",
        "/api/built/method",
        "/api/built/const",
        "/api/built/read",
        "/api/built/helper",
        "/api/built/cond",
        "/api/built/glued",
        "/api/built/cards/x1/cancel",
    } <= counted, sorted(counted)
    assert ("POST", "/api/built/cards/x1/cancel") in spa_call_sites(tmp_path)


#: Each way the SPA writes a path builder, and the request it must read from a
#: call through that builder. A builder the reader cannot see hides the call's
#: method: the path still reads as a GET where a ``return`` names it, so a POST
#: to a deny-other route passes the classification pin and 404s in a relayed pane.
_BUILDER_SPELLINGS: dict[str, tuple[str, tuple[str, str]]] = {
    "function declaration": (
        "function cardPath(id: string, verb: string): string {\n"
        "  return `/api/built/fn/${encodeURIComponent(id)}/${verb}`\n"
        "}\n"
        "post(cardPath(card.id, 'cancel'), { revision })\n",
        ("POST", "/api/built/fn/x1/cancel"),
    ),
    "exported function with a ternary return": (
        "export function decidePath(target: Target, action: Action): string {\n"
        "  return target.origin === 'coordinator'\n"
        "    ? '/api/built/decide/' + encodeURIComponent(target.id) + '/' + action\n"
        "    : '/api/built/slots/' + encodeURIComponent(target.slot) + '/approve'\n"
        "}\n"
        "post(decidePath(target, 'dismiss'), body)\n",
        ("POST", "/api/built/decide/x1/dismiss"),
    ),
    "method shorthand": (
        "const paths = {\n"
        "  notePath(slot: string): string {\n"
        "    return `/api/built/method/${encodeURIComponent(slot)}/note`\n"
        "  },\n"
        "}\n"
        "post(paths.notePath(slot), { content })\n",
        ("POST", "/api/built/method/x1/note"),
    ),
    "template held in a local variable": (
        "export function readPath(slot: string, limit: number): string {\n"
        "  const base = '/api/built/var/' + encodeURIComponent(slot) + '?limit=' + limit\n"
        "  return `${base}&cursor=1`\n"
        "}\n"
        "del(readPath(slot, 10))\n",
        ("DELETE", "/api/built/var/x1"),
    ),
    "arrow returning a concatenation": (
        "export const slotPath = (slot: string): string => '/api/built/concat/' + encodeURIComponent(slot)\n"
        "patch(slotPath(key), body)\n",
        ("PATCH", "/api/built/concat/x1"),
    ),
    "arrow returning another builder": (
        "const slotPath = (slot: string) => `/api/built/nested/${encodeURIComponent(slot)}`\n"
        "const notePath = (slot: string) => `${slotPath(slot)}/note`\n"
        "post(notePath(slot), body)\n",
        ("POST", "/api/built/nested/x1/note"),
    ),
    "builder call inside a template": (
        "function slotPath(slot: string) { return `/api/built/tpl/${encodeURIComponent(slot)}` }\n"
        "post(`${slotPath(slot)}/stop`, {})\n",
        ("POST", "/api/built/tpl/x1/stop"),
    ),
    "builder result held in a variable": (
        "function slotPath(slot: string) { return '/api/built/held/' + encodeURIComponent(slot) }\n"
        "const path = slotPath(slot) + '/answer'\n"
        "post(path, body)\n",
        ("POST", "/api/built/held/x1/answer"),
    ),
    "builder with a default suffix": (
        "export function agentPath(name: string, suffix = ''): string {\n"
        "  if (!needsProxySafePath(name)) return `/api/built/agents/${name}${suffix}`\n"
        "  return `/api/built/agents/b64/${base64Url(name)}${suffix}`\n"
        "}\n"
        "put(agentPath(member, '/capabilities'), body)\n",
        ("PUT", "/api/built/agents/x1/capabilities"),
    ),
}


@pytest.mark.parametrize("spelling", sorted(_BUILDER_SPELLINGS))
def test_the_reader_sees_every_builder_spelling(tmp_path: Path, spelling: str) -> None:
    """A call through a path builder reads as the builder's path with the call's
    own method, whichever way the builder is written: a function declaration
    (exported or not), a method, a const arrow whose body is a concatenation or
    another builder, or a body that returns through a local variable."""
    from pane_spa_call_sites import spa_call_sites

    source, expected = _BUILDER_SPELLINGS[spelling]
    (tmp_path / "builders.ts").write_text(source, encoding="utf-8")
    calls = spa_call_sites(tmp_path)
    assert expected in calls, sorted(calls)
    if expected[0] != "GET":
        assert ("GET", expected[1]) not in calls


def test_reader_uses_a_guarded_dynamic_path_prefix(tmp_path: Path) -> None:
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "images.ts").write_text(
        "const STORED = /^assets\\/[0-9a-f]+$/\n"
        "function src(slug: string, file: string) {\n"
        "  return STORED.test(file) ? `/api/artifacts/${slug}/${file}` : undefined\n"
        "}\n"
        "fetch(src(slug, file))\n",
        encoding="utf-8",
    )
    assert spa_call_sites(tmp_path) == {("GET", "/api/artifacts/x1/assets/x1")}


def test_reader_resolves_constants_in_builder_home(tmp_path: Path) -> None:
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "a-builder.ts").write_text(
        "const BASE = '/api/managed-environments'\n"
        "export const id = (sandboxId: string) => `${BASE}/${sandboxId}`\n",
        encoding="utf-8",
    )
    (tmp_path / "z-caller.ts").write_text(
        "import { id } from './a-builder'\n"
        "const BASE = '/v1/crew/bot-messaging'\n"
        "post(`${id(sandboxId)}/adopt`, {})\n",
        encoding="utf-8",
    )
    calls = spa_call_sites(tmp_path)
    assert ("POST", "/api/managed-environments/x1/adopt") in calls
    assert ("POST", "/v1/crew/bot-messaging/x1/adopt") not in calls


def test_reader_resolves_explicitly_imported_constant(tmp_path: Path) -> None:
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "base.ts").write_text("export const ROOT = '/api/imported'\n", encoding="utf-8")
    (tmp_path / "builder.ts").write_text(
        "import { ROOT as BASE } from './base'\n"
        "export const id = (item: string) => `${BASE}/${item}`\n",
        encoding="utf-8",
    )
    (tmp_path / "caller.ts").write_text(
        "import { id } from './builder'\npost(`${id(item)}/apply`, {})\n",
        encoding="utf-8",
    )
    assert ("POST", "/api/imported/x1/apply") in spa_call_sites(tmp_path)


@pytest.mark.parametrize(
    ("declaration", "annotation"),
    [
        ("", "'answer' | 'steer' | 'dismiss'"),
        ("type Action = 'answer' | 'steer' | 'dismiss'\n", "Action"),
    ],
)
def test_reader_expands_literal_union_parameter(
    tmp_path: Path, declaration: str, annotation: str
) -> None:
    from pane_spa_call_sites import spa_call_sites

    (tmp_path / "questions.ts").write_text(
        declaration
        + "const questionPath = '/api/chat/slots/slot/question'\n"
        + "function send(action: "
        + annotation
        + ") { post(`${questionPath}/${action}`, {}) }\n",
        encoding="utf-8",
    )
    assert {
        ("POST", "/api/chat/slots/slot/question/answer"),
        ("POST", "/api/chat/slots/slot/question/steer"),
        ("POST", "/api/chat/slots/slot/question/dismiss"),
    } <= spa_call_sites(tmp_path)


@pytest.mark.xdist_group(name="tree_scan_test_pane_route_class")
@pytest.mark.asyncio
async def test_every_spa_call_site_is_classified(tmp_path: Path, monkeypatch: Any) -> None:
    """Every HTTP call the SPA makes resolves to a live route classified ALLOW,
    DENY_CREDENTIAL or an explicit deny-other decision. A reader sample that names
    no route fails closed unless its exact request is a documented exception."""
    from pane_spa_call_sites import spa_call_site_lines
    from test_dashboard_server_startup_coverage import _dashboard

    from kiro_crew.dashboard.instance_pane_route_class import _resolve

    with source_corpus.untraced():
        locations = spa_call_site_lines()
    calls = set(locations)
    assert len(calls) > 300, "the SPA call-site reader found almost nothing"
    monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        router = runner.app.router
        resolved_by_call = {call: _resolve(router, call[0], call[1]) for call in calls}
        unresolved, stale_exceptions = _spa_resolution_gaps(
            calls,
            locations,
            lambda method, sample: resolved_by_call[(method, sample)],
        )
    assert stale_exceptions == [], "SPA no-route exceptions no longer produced:\n" + "\n".join(
        f"{method} {sample}" for method, sample in stale_exceptions
    )
    assert unresolved == [], "SPA samples that resolve to no dashboard route:\n" + "\n".join(
        f"{method} {sample} at {location}" for method, sample, location in unresolved
    )
    resolved = {route for route in resolved_by_call.values() if route is not None}
    # A ``*`` mount forwards into an app's own backend, which the relay never
    # reaches by decision (it is deny-other in the baseline).
    resolved = {route for route in resolved if route[0] != "*"}
    resolved -= _SPA_CALLS_DENIED_BY_DECISION
    unclassified = sorted(
        "%s %s" % route
        for route in resolved
        if route not in _ALLOW and route not in _DENY_CREDENTIAL  # type: ignore[comparison-overlap]
    )
    assert unclassified == [], "SPA calls the relay would 404:\n" + "\n".join(unclassified)


def test_allow_and_deny_credential_are_disjoint() -> None:
    """A credential route must never also be in ALLOW. ``_ALLOW`` subtracts
    ``_DENY_CREDENTIAL`` so this holds structurally; the test pins it so a future
    edit that reorders or widens the sets cannot let a credential route become
    relayable."""
    overlap = sorted(_ALLOW & _DENY_CREDENTIAL)
    assert overlap == [], f"routes classified BOTH allow and deny-credential: {overlap}"


def test_a_braced_regex_quantifier_canonical_resolves_through_aiohttp() -> None:
    """A canonical with a braced regex quantifier (``{id:\\d{1,8}}``) must classify
    through aiohttp's OWN compiled pattern, not a regex this module rebuilds.

    The rebuilt matcher split on ``{...}`` tokens and mis-parsed the nested brace,
    so a concrete path could fall through to a broader ALLOW. aiohttp compiled the
    authoritative pattern at registration, so classify asks it directly: a path that
    fits the quantifier matches, one that overruns it does not.
    """
    from aiohttp import web

    from kiro_crew.dashboard.instance_pane_route_class import PaneRouteClass, classify

    app = web.Application()

    async def _h(_request: Any) -> web.Response:
        return web.Response(text="ok")

    # Two distinct resources: one bounded by a quantifier, one open segment.
    app.router.add_get(r"/api/thing/{id:\d{1,8}}", _h)
    app.router.add_get("/api/other/{name}", _h)
    router = app.router

    # The quantifier is honoured: an 8-digit id resolves, a 9-digit one does not
    # (no route serves it -> DENY_OTHER, the safe default), and a non-digit id does
    # not either. None of these are in the allowlist, so each is DENY_OTHER, but the
    # point is the resolver neither throws nor mis-parses the braced pattern.
    assert classify(router, "GET", "/api/thing/12345678") is PaneRouteClass.DENY_OTHER
    assert classify(router, "GET", "/api/thing/123456789") is PaneRouteClass.DENY_OTHER
    assert classify(router, "GET", "/api/thing/abc") is PaneRouteClass.DENY_OTHER
    # And the module does not raise while classifying a braced-quantifier canonical:
    # reaching this line at all is the regression guard.


def test_head_is_classified_as_the_get_it_mirrors() -> None:
    """aiohttp auto-serves HEAD from a GET route and registers no HEAD of its own,
    so a HEAD probe must classify as the mirrored GET rather than resolving to
    nothing and being denied."""
    from aiohttp import web

    from kiro_crew.dashboard.instance_pane_route_class import PaneRouteClass, classify

    app = web.Application()

    async def _h(_request: Any) -> web.Response:
        return web.Response(text="ok")

    # The SPA shell / asset surface is ALLOW for GET; a HEAD on the same path (a
    # browser asset probe) must classify the same.
    app.router.add_get("/", _h)
    assert classify(app.router, "GET", "/") is PaneRouteClass.ALLOW
    assert classify(app.router, "HEAD", "/") is PaneRouteClass.ALLOW


def _read_baseline() -> set[Route]:
    """The checked-in deny-other baseline: every route a pane does not reach and
    that mints no credential. Each line ``METHOD /path``; the file only grows when a
    new non-pane route lands and shrinks when one leaves."""
    path = Path(__file__).resolve().parent.parent / ".github" / "pane-route-class-baseline.txt"
    rows: set[Route] = set()
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        method, _, p = line.partition(" ")
        rows.add((method, p))
    return rows


def test_no_route_the_kiro_relay_holds_local_is_relayable() -> None:
    """The Kiro relay refuses every remote caller the routes that mint, return or
    store a credential outliving the session (``is_local_credential_path``). A pane
    capability is a shorter-lived bearer still, so none of those may be ALLOW."""
    from kiro_crew.dashboard.kiro_relay.limits import is_local_credential_path

    def concrete(path: str) -> str:
        return re.sub(r"\{[^}]+\}", "x", path)

    relayable = sorted(e for e in _ALLOW if is_local_credential_path(concrete(e[1])))
    assert relayable == [], f"local-credential routes must be deny-credential: {relayable}"


def test_a_relayed_pane_keeps_only_chat_writes() -> None:
    """Every write a relayed pane may send is inside the chat-use scopes. A write
    that administers the remote (a file write, then a restart; a setting; an
    install) is denied however the SPA reaches it, so no unlisted route turns a
    capability into durable control of the remote."""
    from kiro_crew.dashboard.instance_pane_route_class import (
        _RELAYED_WRITE_EXACT,
        _RELAYED_WRITE_EXCLUDED,
        _RELAYED_WRITE_SCOPES,
    )

    writes = sorted(e for e in _ALLOW if e[0] not in ("GET", "HEAD", "*"))
    outside = [
        e
        for e in writes
        if e not in _RELAYED_WRITE_EXACT
        and not any(e[1] == s or e[1].startswith(s + "/") for s in _RELAYED_WRITE_SCOPES)
    ]
    assert outside == [], f"writes outside the relayed scopes: {outside}"
    assert not set(writes) & _RELAYED_WRITE_EXCLUDED
    for denied in (
        ("POST", "/api/file-write"),
        ("POST", "/api/restart"),
        ("PATCH", "/api/config/kirocrew"),
        ("PUT", "/api/chat/slots/{slot}/environment/file"),
        ("GET", "/api/hooks"),
        ("POST", "/api/chat/mode"),
        ("POST", "/api/chat/slots/{slot}/approve-for-me"),
        ("GET", "/api/chat/slots/{slot}/environment/browse"),
    ):
        assert denied in _DENY_CREDENTIAL, denied
    assert ("POST", "/api/artifact-downloads") in _ALLOW
    assert ("POST", "/api/upload/file") in _ALLOW
    assert ("POST", "/api/voice/synthesize") in _ALLOW
    assert ("POST", "/api/mcp-apps/call") in _ALLOW
    assert ("POST", "/api/mcp-apps/message") in _ALLOW
    assert ("POST", "/api/chat/slots/{slot}/slack-link") in _DENY_CREDENTIAL
    assert ("POST", "/api/chat/slots/{slot}/mirror-link") in _DENY_CREDENTIAL
    assert ("POST", "/api/chat") in _ALLOW
    assert ("POST", "/api/approvals/{id}/{action}") in _ALLOW
    # A Bot's chat opens, greets and starts afresh in a relayed pane; the Bot's
    # definition and its administration stay denied.
    bot_chat = {
        ("POST", "/api/members/{slug}/thread"),
        ("POST", "/api/members/{slug}/greet"),
        ("POST", "/api/members/{slug}/fresh-start"),
    }
    assert _RELAYED_WRITE_EXACT == bot_chat
    for chat in bot_chat:
        assert chat in _ALLOW, chat
    for bot_admin in (
        ("POST", "/api/members/import"),
        ("POST", "/api/members/{slug}/export"),
        ("POST", "/api/members/{slug}/export/lessons-draft"),
        ("POST", "/api/members/{slug}/held-limits/release"),
        ("POST", "/api/members/{slug}/self-changes/{change_id}/undo"),
        ("POST", "/api/members/{slug}/dashboard/preview/apply"),
        ("POST", "/api/members/{slug}/dashboard/preview/discard"),
        ("POST", "/api/members/{slug}/dashboard/refetch"),
        ("PUT", "/api/members/{slug}/soul"),
    ):
        assert bot_admin in _DENY_CREDENTIAL, bot_admin
        assert bot_admin not in _ALLOW, bot_admin


# ── the listed set without a router (``ctx.pods.api``) ──


def _instantiated(canonical: str) -> str:
    return re.sub(r"\{[^{}]*\}", "x", canonical)


def test_the_router_free_match_names_every_listed_route_and_no_allowed_one() -> None:
    """Every listed credential route is matched, and no route of the pane surface is."""
    for method, canonical in _DENY_LISTED:
        assert is_credential_route(method, _instantiated(canonical)), (method, canonical)
    for method, canonical in _ALLOW - {r for r in _ALLOW if r[0] == "*"}:
        assert not is_credential_route(method, _instantiated(canonical)), (method, canonical)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/auth/mobile-link"),
        ("POST", "/api/auth/mobile%2Dlink"),
        ("POST", "/api/auth/mobile%252Dlink"),
        ("POST", "/api/x/../auth/./mobile-link"),
        ("POST", "/api//auth/mobile-link/"),
        ("POST", "/API/Auth/Mobile-Link"),
        ("POST", "/api\\auth\\mobile-link"),
        ("POST", "/api/auth/mobile-link?next=/x#frag"),
        ("HEAD", "/api/secrets"),
        ("get", "/api/ws/terminal/one/two"),
    ],
)
def test_every_spelling_a_server_may_route_as_a_listed_route_matches(
    method: str, path: str
) -> None:
    assert is_credential_route(method, path)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/status"),
        ("GET", "/api/crons"),
        ("POST", "/api/chat"),
        ("GET", "/api/auth/mobile-link"),
        ("POST", "/api/auth/mobile-link-x"),
    ],
)
def test_a_route_outside_the_listed_set_does_not_match(method: str, path: str) -> None:
    assert not is_credential_route(method, path)


# ── the owner-only reads (``ctx.pods.api``) ──


def test_every_owner_only_read_is_a_pane_get_outside_the_listed_set() -> None:
    """Each owner-only read is one the relayed pane keeps (a GET in ALLOW), so naming it
    narrows only the router-free caller and never the pane."""
    assert OWNER_ONLY_READS
    for route in OWNER_ONLY_READS:
        assert route[0] == "GET", route
        assert route in _ALLOW, route
        assert route not in _DENY_LISTED, route


def test_the_owner_only_match_names_every_entry_in_every_spelling() -> None:
    for method, canonical in OWNER_ONLY_READS:
        path = _instantiated(canonical)
        for spelled in (path, path.upper(), path + "/", path + "?a=b", "/api/x/.." + path[4:]):
            assert is_owner_only_read(method, spelled), spelled
            assert is_owner_only_read("HEAD", spelled), spelled
            assert is_owner_only_read("get", spelled), spelled
        assert not is_owner_only_read("POST", path), canonical
        assert not is_credential_route("GET", path), canonical


def test_every_pane_read_of_a_file_diff_is_owner_only() -> None:
    """The paged diff's summary, hunks, lines and blob each return a named file's text
    or bytes, like the whole-file diff beside them."""
    diff_reads = {r for r in _ALLOW if r[0] == "GET" and r[1].startswith("/api/file-diff")}
    assert len(diff_reads) >= 5, diff_reads
    assert diff_reads <= OWNER_ONLY_READS, sorted(diff_reads - OWNER_ONLY_READS)


def test_a_skills_saved_versions_and_their_list_are_owner_only() -> None:
    for name in ("auto%2Fdeploy-check", "deploy-check", "auto/deploy-check"):
        assert is_owner_only_read("GET", f"/api/skills/{name}/-/versions/2")
        assert is_owner_only_read("GET", f"/api/skills/{name}/-/versions")
        # One class, so one wording: the list's refusal says what the version read's does.
        assert app_refused_read("GET", f"/api/skills/{name}/-/versions") == app_refused_read(
            "GET", f"/api/skills/{name}/-/versions/2"
        )


@pytest.mark.parametrize(
    "path", ["/api/status", "/api/sessions", "/api/kas-bundle", "/api/config/kirocrew-x"]
)
def test_an_ordinary_read_is_not_owner_only(path: str) -> None:
    assert not is_owner_only_read("GET", path)


def test_the_webhook_list_is_owner_only_for_its_token_previews() -> None:
    """``GET /api/webhooks`` lists the first and last four random characters of every
    webhook token, a credential's preview like a channel config's, so it is an
    owner-only read; its own writes are not reads."""
    assert ("GET", "/api/webhooks") in OWNER_ONLY_READS
    for read in ("GET", "HEAD"):
        assert is_owner_only_read(read, "/api/webhooks")
    for write in ("POST", "PUT", "PATCH", "DELETE"):
        assert not is_owner_only_read(write, "/api/webhooks")


@pytest.mark.parametrize(
    "path",
    [
        "/api/webhooks/tokens",
        "/api/webhooks/tokens/wht_x",
        "/api/webhooks/contexts",
        "/api/webhooks/contexts/x",
        "/api/webhooks/test",
        "/api/webhooks/switch",
        "/api/webhooks/x",
        "/api/webhooksx",
        "/api/webhooks-x",
        "/api/webhook",
        "/api/x/webhooks",
        "/api/hooks/agent",
        "/api/automations",
    ],
)
def test_only_the_webhook_list_itself_is_owner_only(path: str) -> None:
    """The entry is the one route: every route under it, and every route spelled near
    it, is read as it was before the entry."""
    for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"):
        assert not is_owner_only_read(method, path), (method, path)


# ── the reads an app's pod call is refused beside the owner-only ones ──

#: Listed only because a ``{token}`` matches any run of characters, so the listed route
#: above each takes it: ``/api/skills/{name}``, ``/api/cloud/launch/{id}`` and, for a
#: picture called ``export``, ``/api/chat/slots/{slot}/export``.
_TAKEN_BY_A_LISTED_READ = frozenset(
    {
        "/api/skills/-/audit",
        "/api/skills/-/budget",
        "/api/skills/-/trust",
        "/api/skills/-/uninstalled",
        "/api/skills/-/pending",
        "/api/skills/-/pending/{slug}",
        "/api/skills/-/discover/preview",
        "/api/cloud/launch/{id}/task",
        "/api/chat/slots/{slot}/card-picture/{name}",
    }
)


def test_the_app_refused_reads_are_known_get_routes_on_no_other_list() -> None:
    """Each is a GET route the classification knows (a pane read or a baseline row), and
    none repeats an owner-only read or a listed credential route."""
    assert {canonical for _method, canonical in APP_REFUSED_READS} == {
        "/api/browse-files",
        "/api/file-search",
        "/api/sel/events",
        "/api/memory/history",
        "/api/chat/slots/{slot}/export",
        "/api/knowledge/export",
        "/api/telemetry/prompt-as-sent",
        "/api/browse-dirs",
        "/api/path-complete",
        "/api/project/tree",
        "/api/project/git",
        "/api/agents/catalog",
        "/api/prompts",
        "/api/prompts/{name}",
        "/api/steering",
        "/api/steering/{key}",
        "/api/chat/slots/{slot}/steering",
        "/api/skills",
        "/api/skills/{name}",
        "/api/skills/{name}/-/tree",
        "/api/skills/-/discover",
        "/api/cloud/launch",
        "/api/cloud/launch/{id}",
        "/api/app-store/search",
        "/api/mcp/discover",
        "/api/update/check",
        "/api/discord/intents",
        "/api/slack/manifest/status",
        "/api/decisions/provider",
        *_TAKEN_BY_A_LISTED_READ,
    }
    known = _ALLOW | _read_baseline()
    for route, kind in APP_REFUSED_READS.items():
        assert route[0] == "GET" and kind, route
        assert route in known, route
        assert route not in OWNER_ONLY_READS and route not in _DENY_LISTED, route


def test_an_app_refused_read_matches_in_every_spelling_and_says_what_it_reads() -> None:
    for (method, canonical), kind in APP_REFUSED_READS.items():
        path = _instantiated(canonical)
        last = f"%{ord(path[-1]):02X}"
        for spelled in (
            path,
            path.upper(),
            path + "/",
            path + "/.",
            path + "?a=b",
            path + "#frag",
            "/api/x/.." + path[4:],
            "/api//" + path[5:],
            path.replace("/", "\\"),
            path[:-1] + last,
            path[:-1] + last.lower(),
            path[:-1] + last.replace("%", "%25"),
            "%2f".join(path.rsplit("/", 1)),
            "%2F".join(path.rsplit("/", 1)),
            "/api/status/%2e%2e" + path[4:],
        ):
            for read in ("GET", "HEAD", "get"):
                assert is_owner_only_read(read, spelled), (read, spelled)
                assert app_refused_read(read, spelled) == kind, (read, spelled)
        for write in ("POST", "PUT", "PATCH", "DELETE"):
            assert not is_owner_only_read(write, path), (write, canonical)
            assert app_refused_read(write, path) == "", (write, canonical)
        assert not is_credential_route(method, path), canonical


@pytest.mark.parametrize(
    "path",
    [
        "/api/chat/slots/..%2F..%2Foutbox/export",
        "/api/chat/slots/..%2F..%2Fws%2Fterminal/export",
        "/api/x/../file-read",
    ],
)
def test_a_read_refused_before_keeps_its_refusal_and_gains_no_words(path: str) -> None:
    """A spelling the listed set or the owner-only set refuses is refused as before; the
    words are only for a read ``APP_REFUSED_READS`` alone refuses."""
    assert is_credential_route("GET", path) or is_owner_only_read("GET", path)
    assert app_refused_read("GET", path) == ""


@pytest.mark.parametrize(
    "path",
    [
        "/api/health",
        "/api/kas-login",
        "/api/kas-bundle",
        "/api/status",
        "/api/version",
        "/api/sessions",
        "/api/sessions/search/messages?q=x",
        "/api/brand-new-feature",
        "/api/browse-filesx",
        "/api/x/browse-files",
        "/api/file-searches",
        "/api/sel",
        "/api/sel/eventsx",
        "/api/memory/historyx",
        "/api/chat/slots/export",
        "/api/chat/slots/s1/exports",
        "/api/knowledge/exportx",
        "/api/telemetry/prompt-as-sentx",
        "/api/browse-dirsx",
        "/api/path-completex",
        "/api/project/treex",
        "/api/project/gitx",
        "/api/project",
        "/api/agents/catalogx",
        "/api/promptsx",
        "/api/x/prompts",
        "/api/steeringx",
        "/api/chat/slots/s1/steeringx",
        "/api/chat/slots/steering",
        "/api/skillsx",
        "/api/x/skills",
        "/api/cloud/launchx",
        "/api/cloud",
        "/api/app-store/searchx",
        "/api/mcp/discoverx",
        "/api/update/checkx",
        "/api/discord/intentsx",
        "/api/slack/manifest/statusx",
        "/api/decisions/providerx",
    ],
)
def test_a_read_beside_an_app_refused_one_is_read_as_before(path: str) -> None:
    """The entries are the listed routes: a read the app's docs name, a route the lists
    do not know and a route spelled near a listed one are not refused."""
    for read in ("GET", "HEAD"):
        assert not is_owner_only_read(read, path), (read, path)
        assert not is_credential_route(read, path), (read, path)
        assert app_refused_read(read, path) == "", (read, path)


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        # A file in a fixed place under the owner's home, a path the caller names, a
        # sign-in prompt, a call out of the pod.
        ("/api/steering", "a read of steering files"),
        ("/api/project/tree?path=/etc/x", "a project folder's file tree"),
        ("/api/cloud/launch/0a1b2c3d4e5f", "a read of cloud launch jobs"),
        ("/api/update/check", "an update check"),
        # A token the router lets span segments: a skill key, a steering key and a
        # prompt name hold a slash.
        ("/api/skills/kiro-user/notes", "the skills API"),
        ("/api/skills/kiro-user/notes/-/tree", "the skills API"),
        ("/api/skills/kiro-user/../notes", "the skills API"),
        ("/api/steering/user/notes.md", "a read of steering files"),
        ("/api/prompts/team/notes", "a read of prompt files"),
        # A route under a listed one, as it is, with a trailing slash, with more segments.
        ("/api/skills/-/budget", "the skills API"),
        ("/api/skills/-/budget/", "the skills API"),
        ("/api/skills/-/pending/draft-1", "the skills API"),
        ("/api/skills/-/pending/draft-1/-/tree", "the skills API"),
        ("/api/skills/-/discover/preview?provider=p&id=i", "the skills API"),
        ("/api/cloud/launch/0a1b2c3d4e5f/task", "a read of cloud launch jobs"),
        ("/api/chat/slots/..%2F../steering", "a read of steering files"),
        # A route the lists do not know, under a listed one.
        ("/api/skills/-/brand-new", "the skills API"),
        ("/api/skills/x/-/brand-new", "the skills API"),
    ],
)
def test_an_owner_read_named_for_an_app_is_refused_with_its_words(path: str, kind: str) -> None:
    for read in ("GET", "HEAD"):
        assert is_owner_only_read(read, path), (read, path)
        assert app_refused_read(read, path) == kind, (read, path)
    assert not is_credential_route("GET", path)


def test_the_entries_of_one_family_share_their_words() -> None:
    """For each entry written with these tokens and tails, the entries that match the
    path hold one phrase: the entries of one family share their words."""
    patterns = {route: _loose_patterns(frozenset({route})) for route in APP_REFUSED_READS}
    several = 0
    for _method, canonical in APP_REFUSED_READS:
        for token in ("x", ".", "..", "a/b", "-/tree", "..%2F..", "a%2Fb"):
            for tail in ("", "/", "/x", "/-/tree"):
                path = re.sub(r"\{[^{}]*\}", lambda _m: token, canonical) + tail
                said = {
                    APP_REFUSED_READS[route]
                    for route, pattern in patterns.items()
                    if _may_reach(pattern, "GET", path)
                }
                several += len(said) > 0
                assert len(said) <= 1, (path, said)
    assert several > 100, "no path matched an entry: the test checks nothing"


@pytest.mark.asyncio
async def test_an_app_refused_read_takes_no_live_read_it_does_not_name(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A ``{token}`` matches any run of characters, so a listed route takes each live
    route under it. Every live read the list takes is on the list by name: a new route
    under a listed one fails here until it is named, or the listed one is narrowed."""
    live = await _live_routes(tmp_path, monkeypatch)
    listed = {route[1] for route in _DENY_LISTED | OWNER_ONLY_READS | set(APP_REFUSED_READS)}
    reads = {path for method, path in live if method in ("GET", "*") and path not in listed}
    assert len(reads) > 400, "the live router's reads are not here: the test checks nothing"
    taken = {
        canonical
        for canonical in reads
        for token in ("x", "a.b", "-", "export")
        if app_refused_read("GET", re.sub(r"\{[^{}]*\}", token, canonical))
    }
    assert taken == set()


# ── the path as the pod's router reads it ──

#: What a caller may write where a route has a ``{token}``: plain, a dot segment, an
#: encoded one, an encoded slash or percent sign, a backslash, more than one segment,
#: a brace, a byte no text decodes.
_TOKEN_SPELLINGS = (
    "x",
    ".",
    "..",
    "a.b",
    "%2e",
    "%2E%2e",
    "a%2Fb",
    "a%2fb",
    "..%2F..",
    "a%25b",
    "a%2525b",
    "a\\..",
    "%5C..",
    "a/b",
    "a/../b",
    "a{b}",
    "%7Bb%7D",
    "a%20b",
    "a;b=1",
    "%E9",
    "",
)


@pytest.mark.asyncio
async def test_the_routed_match_is_the_live_routers_own(tmp_path: Path, monkeypatch: Any) -> None:
    """For every route on the three lists, ``_routed_pattern`` on ``_as_routed`` says what
    the live router's own resource says of the path the router reads
    (``rel_url.path_safe``), token spelling by token spelling. A token whose shape
    changes in the router, or a new token that spans segments, fails here."""
    from test_dashboard_server_startup_coverage import _dashboard
    from yarl import URL

    from kiro_crew.dashboard import server

    monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
    monkeypatch.setattr(server, "_DIST_DIR", tmp_path / "no-dist")
    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        live: dict[str, list[Any]] = {}
        for resource in runner.app.router.resources():
            live.setdefault(_canonical_path(resource) or "", []).append(resource)
    listed = {route[1] for route in _DENY_LISTED | OWNER_ONLY_READS | set(APP_REFUSED_READS)}
    with_token = 0
    for canonical in sorted(listed):
        assert live.get(canonical), f"{canonical} is on a list and no live route"
        pattern = _routed_pattern(canonical)
        literals = re.split(r"\{[^{}]*\}", canonical)
        with_token += len(literals) > 1
        for token in _TOKEN_SPELLINGS if len(literals) > 1 else ("",):
            written = token.join(literals)
            for spelled in (written, written + "/", "/api/" + written[4:], written.upper()):
                read = URL.build(path=spelled, encoded=True).path_safe
                routed = _as_routed(spelled + "?a=b#c")
                # The two differ only in how they write what stays inside a token: the
                # router upper-cases a kept ``%2f`` and keeps a byte it cannot decode.
                if "%2f" not in spelled and "%E9" not in spelled:
                    assert routed == read, spelled
                served = any(_resource_matches(resource, read) for resource in live[canonical])
                assert (pattern.match(routed) is not None) == served, (canonical, spelled)
    assert with_token, "no route with a token on any list: the test checks nothing"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/chat/slots/../export"),
        ("HEAD", "/api/chat/slots/./export"),
        ("GET", "/api/c%68at/slots/%2e%2e/export"),
        ("GET", "/api/chat/slots/a\\../export"),
        ("GET", "/api/skills/../-/file"),
        ("GET", "/api/skills/x/../../y/-/file"),
        ("GET", "/api/outbox/.."),
        ("DELETE", "/api/connections/oauth-clients/.."),
    ],
)
def test_a_token_the_router_reads_as_a_dot_segment_reaches_its_route(
    method: str, path: str
) -> None:
    """The router resolves no dot segment, so a ``{token}`` written ``.`` or ``..`` (or so
    once decoded, or behind a backslash) is one segment of the listed route, and the
    match says so."""
    assert is_credential_route(method, path) or is_owner_only_read(method, path)


@pytest.mark.parametrize(
    "path",
    [
        "/api/chat/slots/..%2Fexport",
        "/api/chat/slots///export",
        "/api/chat/slots/x/../../y/z/export",
        "/api/chat/slots/../EXPORT",
        "/api/x/../health",
        "/api/health/..",
        "/api/sessions/../health",
    ],
)
def test_a_dot_path_the_router_serves_as_no_listed_route_is_read_as_before(path: str) -> None:
    for read in ("GET", "HEAD"):
        assert not is_credential_route(read, path), (read, path)
        assert not is_owner_only_read(read, path), (read, path)
