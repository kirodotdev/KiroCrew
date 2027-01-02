"""App Context — scoped access to gateway services for app hooks and routes.

The AppContext is created per-app at enable time and injected into route
handlers and lifecycle hooks. It provides a controlled surface area — apps
interact with gateway services only through this interface.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.apps.agent_refresh_sdk import AgentRefresh
from kiro_crew.apps.agent_turn_sdk import AgentTurnSDK
from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL
from kiro_crew.apps.app_storage import AppStorage
from kiro_crew.apps.appearance_packs_sdk import AppearancePacks
from kiro_crew.apps.artifact_library_sdk import ArtifactLibrarySDK
from kiro_crew.apps.audit_sdk import AuditSDK
from kiro_crew.apps.aws_cli_operations import declared_aws_operations
from kiro_crew.apps.aws_cli_sdk import AwsCliSDK
from kiro_crew.apps.aws_profiles_sdk import AwsProfilesSDK
from kiro_crew.apps.browser_sdk import BrowserSDK, browser_sdk_for
from kiro_crew.apps.browser_sdk import preview_on as browser_preview_on
from kiro_crew.apps.chat_launch_sdk import ChatLaunchSDK
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.apps.crewmate_sdk import CrewmateSDK
from kiro_crew.apps.cron_sdk import CronSDK
from kiro_crew.apps.embed_sdk import EmbedSDK
from kiro_crew.apps.entry_point_admission_sdk import EntryPointAdmission
from kiro_crew.apps.event_bus import EventBus
from kiro_crew.apps.gateway_origin import loopback_gateway_origin
from kiro_crew.apps.host_data_grants import (
    ARTIFACTS_READ,
    AWS_PROFILES_EDIT,
    AWS_PROFILES_READ,
    EXPORT_ENTRIES,
    declared_host_data,
)
from kiro_crew.apps.host_exports_sdk import HostExportsSDK
from kiro_crew.apps.job_sdk import JobSDK
from kiro_crew.apps.lifecycle_sdk import AppLifecycleSDK
from kiro_crew.apps.mcp_inventory_sdk import McpInventorySDK
from kiro_crew.apps.module_loader import _log_through_kiro_crew
from kiro_crew.apps.owner_actions_sdk import AppOwnerActionsSDK
from kiro_crew.apps.scrub_sdk import ScrubSDK
from kiro_crew.apps.sealed_record_sdk import SealedRecordSDK
from kiro_crew.apps.seams_sdk import SeamsSDK
from kiro_crew.apps.spawn_sdk import SpawnSDK
from kiro_crew.apps.untrusted_text_sdk import UntrustedTextSDK
from kiro_crew.apps.webhook_source_sdk import WebhookSourceSDK
from kiro_crew.apps.worker_auto_approve import WorkerAutoApprove

if TYPE_CHECKING:
    from kiro_crew.apps.app_members_sdk import AppMembersSDK
    from kiro_crew.apps.backend_sdk.children import SandboxedChild
    from kiro_crew.apps.github_cli_sdk import GithubCliSDK
    from kiro_crew.apps.hosts_sdk import AppHostsSDK
    from kiro_crew.apps.pods_sdk import AppPodsSDK
    from kiro_crew.apps.slack_sdk import AppSlackSDK
    from kiro_crew.apps.source_sdk import AppSourceSDK
    from kiro_crew.apps.webhook_connections_sdk import AppWebhookConnectionsSDK
    from kiro_crew.apps.workflows_sdk import AppWorkflowsSDK


@dataclass
class AppHealthStatus:
    """Tracks the health of an app's subsystems after enable."""

    status: str = "healthy"  # "healthy" | "degraded" | "error"
    issues: list[str] = field(default_factory=list)
    last_checked: str = ""  # ISO 8601

    def mark_degraded(self, issue: str) -> None:
        """Mark a non-critical subsystem failure."""
        self.status = "degraded"
        self.issues.append(issue)
        self.last_checked = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def mark_error(self, issue: str) -> None:
        """Mark a critical failure."""
        self.status = "error"
        self.issues.append(issue)
        self.last_checked = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"status": self.status}
        if self.issues:
            d["issues"] = self.issues
        if self.last_checked:
            d["last_checked"] = self.last_checked
        return d


# The audit row's operation is ``<app>.<operation>``. The app names the second
# half, so it is held to a short identifier: a free-form value would let an app
# write arbitrary text into the audit log on every denied request.
_OWNER_OPERATION_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,63}")


@dataclass
class AppContext:
    """Scoped context passed to app hooks and route handlers.

    Only services declared in the app's permissions are populated;
    others are None.
    """

    name: str
    data_dir: Path
    config: dict[str, Any] = field(default_factory=dict)
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("kirocrew.app"))
    cron: CronSDK | None = None
    events: EventBus | None = None
    storage: AppStorage | None = None
    spawn: SpawnSDK | None = None
    job: JobSDK | None = None
    crewmate: CrewmateSDK | None = None
    # Bounded auto-approve grants on the app's own worker slots. Present only when
    # the manifest declares ``permissions.workerAutoApprove``; every grant re-reads
    # the live declaration, the owner's approval and ``enabled`` (worker_auto_approve).
    auto_approve: WorkerAutoApprove | None = None
    health: AppHealthStatus = field(default_factory=AppHealthStatus)
    # NOT `| None`, unlike every SDK above: those grant a capability and stay None
    # until the manifest asks for it, while this one only removes sensitive data
    # from a string the app already holds. An app that had to check for None would
    # get a silent no-redaction path on the else branch, and an app refused the
    # seam would ship its own regexes -- the outcome the seam exists to prevent.
    # See scrub_sdk.ScrubSDK. The default needs no app name to invent because the
    # SDK carries none, so a hand-built context gets the same scrubber the factory
    # would hand it rather than one attributed to an app that does not exist.
    scrub: ScrubSDK = field(default_factory=ScrubSDK)
    # `| None` like the capability SDKs above and UNLIKE `scrub`, though nothing
    # gates it either: a default instance would have to invent an app name, and a
    # row attributed to an app that does not exist defeats the attribution this
    # SDK is for -- whereas a scrubber carries no identity, so it can have one.
    # `build_app_context` always populates it, so a context built by the factory
    # never sees None.
    audit: AuditSDK | None = None
    # `| None` for the same reason as `audit`: it answers for one app, and a
    # default instance would have to invent which. `build_app_context` always
    # populates it, as the name the gateway gave the app. See
    # lifecycle_sdk.AppLifecycleSDK: the app's own switch, admission under its own
    # lifecycle lock, bounded so the app cannot keep its own disable waiting, and the
    # owner's card for its own missing host-exec grant.
    lifecycle: AppLifecycleSDK | None = None
    # The gateway's own aiohttp Application, for an app whose background work has
    # to be anchored on it -- a poller that reads the dashboard state its request
    # handlers already read, and stashes the running service where those handlers
    # look it up. Typed ``Any`` so this module keeps its aiohttp-free import.
    #
    # Populated ONLY for an app that declares a ``routes`` hook, and that gate is
    # what keeps this from being a new grant: such an app is handed the real
    # ``web.Request`` on every call, so ``request.app`` is already this same
    # object. An app with only lifecycle hooks gets ``None`` and must say so
    # rather than guess -- hence ``| None`` and no default instance.
    http_app: Any | None = None
    # Unconditional, like `scrub` and for the same reason: it adds no reach (the
    # app's in-gateway Python could import the embedder anyway) and it keeps ONE
    # shared model in memory instead of a second copy per app. See
    # embed_sdk.EmbedSDK; it carries no app identity, so the default is complete.
    embed: EmbedSDK = field(default_factory=EmbedSDK)
    # The App Kit seam level this host provides. An app built against a newer
    # seam reads it to degrade (or report itself degraded) instead of failing on
    # a missing attribute.
    sdk_level: int = APP_SDK_LEVEL
    # Agent turns on sessions under this app's key prefix (``agent_turn_sdk``).
    # A capability like ``spawn``: None unless the manifest declares
    # ``permissions.agentTurns`` and the gateway's Application was wired in.
    turns: AgentTurnSDK | None = None
    # This app's own dashboard chat slots: open, restore, turns and queue, stop,
    # archive, transcript and AutoNudge loops, under its key prefix
    # (``chat_slot_sdk``). None unless the manifest declares
    # ``permissions.chatSlots``.
    chat_slots: ChatSlotSDK | None = None
    # The ``webhooks`` governance answer for the app's own inbound route, under the
    # app's name (``webhook_source_sdk``). None unless the manifest declares
    # ``permissions.webhookSource``; an app without it refuses its webhook.
    webhook_source: WebhookSourceSDK | None = None
    # This app's ``ctx.browser`` (``browser_sdk``), built when the manifest declares
    # ``permissions.browser``; ``browser`` below hands it out only while the
    # ``app_browser_sdk`` feature preview is on.
    browser_sdk: BrowserSDK | None = None
    # The operator's MCP server and tool names, and a probe of a server the operator
    # turned on (seam level 25, ``mcp_inventory_sdk``). None unless the manifest declares
    # ``permissions.mcpInventory``; every call re-reads that declaration and the owner's
    # enable.
    mcp_inventory: McpInventorySDK | None = None
    # The ``gh`` commands the gateway runs for this app with the person's ``gh`` login
    # (seam level 32, ``github_cli_sdk``). None unless the manifest declares a
    # ``permissions.githubCli`` command; every call re-reads that declaration, the
    # approved set and the owner's enable.
    github_cli: GithubCliSDK | None = None
    # The AWS CLI through the gateway's chokepoint, with paid calls under the
    # operator's recorded consent (seam level 33, ``aws_cli_sdk``). None unless the
    # manifest declares an operation in ``permissions.awsCli``; every call re-reads
    # that declaration and the owner's enable.
    aws_cli: AwsCliSDK | None = None
    # The Dynamic Workflows this app ships, run as the app through the gateway's
    # workflow service (seam level 35, ``workflows_sdk``). None unless the manifest
    # has a ``permissions.workflows`` list and the gateway's Application was wired
    # in; every start re-reads that declaration, the approved set and the owner's
    # enable, and every read or cancel answers only for a run this app started.
    workflows: AppWorkflowsSDK | None = None
    # The Bots this app creates, runs and retires, only its own (seam level 36,
    # ``app_members_sdk``). None unless the manifest declares ``permissions.members``
    # and the gateway's Application was wired in; every call re-reads that declaration,
    # the owner's approval and the owner's enable.
    members: AppMembersSDK | None = None
    # The deploy profile registry, read and edited under its own lock (``aws_profiles_sdk``),
    # and the person's artifact library, read-only (``artifact_library_sdk``). Each is
    # None unless the manifest declares its ``permissions.hostData`` entry; every call
    # re-reads that declaration, the approved set and the owner's enable.
    aws_profiles: AwsProfilesSDK | None = None
    artifact_library: ArtifactLibrarySDK | None = None
    # The person's chat this app's page is about to open, made ready on the backend: the
    # declared folder, and the check of a transcript the gateway recorded as this app's
    # own pooled turn (seam level 40, ``chat_launch_sdk``). None unless the manifest
    # declares a well-formed ``permissions.chatLaunch``.
    chat_launch: ChatLaunchSDK | None = None
    # Redacted copies of the person's data the gateway makes into ``data_dir/exports``
    # (``host_exports_sdk``). None unless the manifest declares an ``export.*`` entry.
    host_exports: HostExportsSDK | None = None
    # The app's own messages in a Slack channel the owner configured, and its replies
    # under a thread it started (seam level 50, ``slack_sdk``). None unless the manifest
    # declares ``permissions.slack``; every call re-reads that declaration, the owner's
    # approval and the owner's enable.
    slack: AppSlackSDK | None = None
    # A running pod's API, and the owner's sign-in token for it, each only for a pod
    # pinned to the checkout the app names (seam level 79, ``pods_sdk``). None unless
    # the manifest declares ``permissions.pods``; every call re-reads that declaration,
    # the owner's approval and the owner's enable.
    pods: AppPodsSDK | None = None
    # A pull request, and its checks, read through core's own provider cache for a URL
    # the app names (seam level 97, ``source_sdk``). None unless the manifest declares
    # ``permissions.pullRequests``; every call re-reads that declaration, the owner's
    # approval and the owner's enable.
    source: AppSourceSDK | None = None
    # The app's own remote hosts, launched and removed through core's cloud launcher
    # inside the owner's ``app_hosts`` limits (seam level 105, ``hosts_sdk``). None unless
    # the manifest declares ``permissions.hosts``; every call re-reads that declaration,
    # the owner's approval and the owner's enable.
    hosts: AppHostsSDK | None = None
    # Webhook connections to this app's own Bots and chats, only the ones it made (seam
    # level 112, ``webhook_connections_sdk``). None unless the manifest declares
    # ``permissions.webhookConnections``; every call re-reads that declaration, the
    # owner's approval and the owner's enable.
    webhook_connections: AppWebhookConnectionsSDK | None = None
    # The gateway's untrusted-text screen, neutralizer and fences. Unconditional,
    # like `scrub`, and built from `name` so its audit rows name this app.
    untrusted: UntrustedTextSDK = field(init=False)
    # The gateway's appearance-pack library over this app's own `data_dir` (seam
    # level 21, ``appearance_packs_sdk``). Unconditional, like `untrusted`: it reads
    # and writes only under the data directory the app can already write, and it
    # builds its store on first use, so a context that never touches it costs nothing.
    appearance_packs: AppearancePacks = field(init=False)
    # This app's one record in the sealed ``host-exec-grants/`` folder, which every
    # sandbox mounts read-only and only the gateway writes (seam level 54,
    # ``sealed_record_sdk``). Unconditional, like `untrusted`: built from `name`, it
    # reads and writes that app's own record and no other, from code that already runs
    # in the gateway.
    sealed_record: SealedRecordSDK = field(init=False)
    # How this app's agent tools ask core for an owner action (seam level 113,
    # ``owner_actions_sdk``): it builds the answer a tool returns, and calls nothing.
    # Unconditional, like `untrusted`: core checks the app's declared kinds per request.
    owner_actions: AppOwnerActionsSDK = field(init=False)
    # This app's provider for a seam core declares and asks (seam level 66,
    # ``seams_sdk``), under its own id and for this load only. Unconditional, like
    # `sealed_record`: built from `name`, it narrows what in-process code can already
    # do through the private registry, and its refusals are the registry's own.
    seams: SeamsSDK = field(init=False)

    def __post_init__(self) -> None:
        self.untrusted = UntrustedTextSDK(self.name)
        self.appearance_packs = AppearancePacks(self.data_dir)
        self.sealed_record = SealedRecordSDK(self.name)
        self.owner_actions = AppOwnerActionsSDK(self.name, http_app=self.http_app)
        self.seams = SeamsSDK(self.name)

    @property
    def browser(self) -> BrowserSDK | None:
        """The browser tabs of this app's own slots, or ``None``.

        ``None`` unless the manifest declares ``permissions.browser`` and the
        ``app_browser_sdk`` preview is on. The preview is read at each access, so
        turning it on or off applies to a context that is already built; each call on
        the SDK re-reads the verbs the owner approved.
        """
        if self.browser_sdk is None or not browser_preview_on():
            return None
        return self.browser_sdk

    async def app_token(self) -> str:
        """An app token for this app's own calls to the gateway REST API, or ``""``.

        The token is the one ``POST /api/apps/<name>/token`` issues, so the token
        middleware confines it to the manifest's ``permissions.api``. Code that runs
        in the gateway process gets no app secret: the gateway keeps the secret where
        no sandbox reads it, and a hook has nothing to hand on to a child. ``""``
        when the owner has not enabled the app. Pass this method as the Python
        client's ``on_auth_expired`` to renew the token after a 401 or 403.

        Not gated by a permission: an app token reaches only what the app's
        declared API already allows. The import is lazy so this module keeps its
        aiohttp-free import.
        """
        from kiro_crew.dashboard.token_auth import issue_in_process_app_token

        return await asyncio.to_thread(issue_in_process_app_token, self.name)

    async def crew_api_token(self) -> str:
        """A 5-minute Crew API access token of this app's installed grant, or ``""``.

        The token the exchange gives for ``{"audience": "crew-api"}``: it calls the
        ``/v1`` routes with the scopes the owner approved in ``permissions.crewApi``.
        ``""`` when the owner has not enabled the app, it has no grant, or the grant is
        paused. Ask again when it runs out; there is no refresh token.
        """
        from kiro_crew.dashboard.app_crew_api_token import issue_in_process_crew_api_token

        origin = self.gateway_origin()
        return await asyncio.to_thread(issue_in_process_crew_api_token, self.name, origin)

    def gateway_origin(self) -> str:
        """The gateway's origin for this app's own calls to it, or ``""``.

        The origin a spawned backend gets in ``KIROCREW_GATEWAY_ORIGIN``, read when
        called: ``http://127.0.0.1:<port>`` (``[::1]`` for an IPv6-loopback bind)
        from the port the gateway holds. ``""`` when the gateway has no such
        evidence or is bound to one specific interface, which a call on this host
        cannot reach with an Origin-less request; a hook then has no base URL and
        must not guess one.
        """
        return loopback_gateway_origin()

    def verified_download(
        self, url: str, dest: str | os.PathLike[str], *, sha256: str, size: int
    ) -> Path:
        """Download one pinned https file into this app's ``data_dir`` (seam level 20).

        *dest* is a path relative to ``data_dir`` whose folders already exist;
        *sha256* and *size* are the file's digest and exact length, and nothing is
        visible at *dest* until both match. One fetch runs in a folder at a time: a
        second one is refused, never run beside it, and a refusal removes only the
        files the fetch itself created. https only, the certificate verified, and a
        redirect followed only on the same host. Returns the installed path.

        Blocking for the whole transfer, so it raises ``RuntimeError`` on the event
        loop: call it through ``asyncio.to_thread``. Raises ``ValueError`` or
        ``TypeError`` for a refused argument before anything is opened, and
        ``backend_sdk.VerifiedDownloadError`` when nothing was installed.

        Not gated by a permission: it writes only into this app's own data directory,
        which the app's code can already write. The import is lazy so this module keeps
        its light import.
        """
        from kiro_crew.apps.download_sdk import download_into

        return download_into(
            self.data_dir, url, dest, sha256=sha256, size=size, label=f"{self.name} download"
        )

    async def start_sandboxed_child(self, argv: list[str], **options: Any) -> SandboxedChild:
        """Start *argv* as a long-lived sandboxed child of this app (seam level 29).

        ``backend_sdk.children.start_child`` for this context's own ``name``, with the
        same keywords as ``backend_sdk.start_sandboxed_child`` (``hide_data_home`` may
        also be this context). The child runs in the ``standard`` (or ``strict``, or the
        install's own tier for ``INSTALL_SANDBOX_MODE``) sandbox under the host's fixed
        resource ceiling;
        the handle reads its redacted output a bounded line at a time, and its
        ``stop()`` ends only the child's own process tree. It has no pid, no signal and
        no port. Granted by ``permissions.sandboxedChildren`` (shown at install), read
        with the owner's enable on every start; a refusal raises
        ``SandboxedChildRefused`` after one denial row. The app's teardown and the
        gateway's exit stop every child it started. The import is lazy so this module
        keeps its light import.
        """
        from kiro_crew.apps.backend_sdk.children import start_child

        if "source" in options:
            raise TypeError("start_sandboxed_child takes no source")
        return await start_child(self.name, argv, source="app_context", **options)

    async def kiro_call(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Call one of this app's approved Kiro operations as the signed-in person.

        Runs the same core path as ``POST /api/apps/<name>/kiro/<operation>``
        (``apps/kiro_calls.py``), keyed on this context's own app name: the name
        must be declared in ``permissions.kiroOperations`` and approved by the owner.
        Returns the operation's output map as JSON (byte strings as base64, times as
        ISO-8601). Raises ``KiroCallError`` with the route's ``code``, ``message`` and
        ``status``. The Kiro token never reaches the app.

        Not gated by a permission here: the grant is checked on every call. The
        import is lazy so this module keeps its aiohttp-free import.
        """
        from kiro_crew.apps.kiro_calls import call_kiro_operation

        return await call_kiro_operation(self.name, operation, payload, caller="hook")

    async def connection_call(
        self, slug: str, tool: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Call one of this app's approved Connection tools with Crew's sign-in.

        Runs the same core path as ``POST /api/apps/<name>/connections/<slug>/call``
        (``apps/connection_calls.py``), keyed on this context's own app name: the
        ``<slug>/<tool>`` entry must be declared in ``permissions.connectionCalls`` and
        approved by the owner. Returns the tool's ``CallToolResult`` (``content``,
        ``structuredContent``, ``isError``). Raises ``ConnectionCallError`` with the
        route's ``code``, ``message`` and ``status``, and never hands back the token.

        A hook runs inside the gateway process (SEC-012), so this is a convenience for
        hooks, not a boundary: the boundary that keeps the token from an app is the
        backend route. Not gated by a permission here: the grant is checked on every
        call. The import is lazy so this module keeps its aiohttp-free import.
        """
        from kiro_crew.apps.connection_calls import call_connection_tool

        return await call_connection_tool(self.name, slug, tool, arguments, caller="hook")

    async def require_owner(
        self, request: Any, operation: str, *, host_only: bool = False
    ) -> Any | None:
        """``None`` when *request* comes from the dashboard owner; else the refusal.

        The refusal is the host's own response, the one its core owner-only
        routes return: a 403 ``owner_only``, or a 401 for a stale pre-owner
        session. A route handler returns it unchanged. The denial is audited as
        operation ``<app>.<operation>``: the app name comes from this context,
        so an app cannot attribute a row to another app, and an *operation* that
        is not a short identifier (letters, digits, ``_ . : -``, at most 64) is
        recorded as ``<app>.unnamed`` rather than refused, because the gate must
        still deny.

        A Shared Crew teammate has the owner's rights and passes. *host_only* (App Kit
        level 115) refuses them too, for the two reasons core keeps an action for the
        machine's owner (``shared_crew.teammate_rules.Reason``): it is a security
        setting, or it destroys something of the owner's for good.

        Not gated by a permission: it only ever removes access. The import is
        lazy so this module keeps its aiohttp-free import.
        """
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        label = (
            operation
            if isinstance(operation, str) and _OWNER_OPERATION_RE.fullmatch(operation)
            else "unnamed"
        )
        return await require_owner_dashboard_request(
            request, f"{self.name}.{label}", host_only=host_only
        )

    @property
    def skills_dir(self) -> Path:
        """Where this app's skills are registered, as an absolute path (seam level 22).

        ``kiro_crew.apps.bridges.app_skills_dir`` for this context's own ``name``, read
        at each access: the app's namespaced folder in the data home's skills
        directory, which no other app's skills reach. For an app that renders its own
        agent's prompt at runtime and tells the agent where its skills landed, since an
        agent file shipped inside the app cannot name a data-home path. Asking creates
        nothing and grants nothing: the folder is the one registration writes. The
        import is lazy so this module keeps its light import.
        """
        from kiro_crew.apps import bridges

        return Path(bridges.app_skills_dir(self.name))

    async def refresh_agents(self) -> AgentRefresh:
        """Rewrite this app's own declared agents now, while the owner's enable stands.

        ``apps.agent_refresh_sdk.refresh_own_agents`` for this context's ``name``
        (seam level 22): ``bridges.refresh_app_agents`` under the app's lifecycle lock,
        held until the rewrite's worker returns, only while the sandbox-sealed enable
        marker is present, checked before and after the rewrite. Returns an ``AgentRefresh``: the agent configs rewritten,
        the number the manifest declares, and ``refused`` (``"not_enabled"`` or
        ``"timed_out"``) when nothing was left rewritten. For an app whose agents
        derive from something it changes at runtime, such as its MCP reach policy.

        Not gated by a permission: it rewrites only the agents this app's manifest
        already declares, which the gateway rewrites itself on every enable and boot.
        """
        from kiro_crew.apps.agent_refresh_sdk import refresh_own_agents

        return await refresh_own_agents(self.name)

    @property
    def data_home(self) -> Path:
        """The gateway's data home, as an absolute path (seam level 26).

        ``kiro_crew.config.paths.config_dir()``, read at each access: ``~/.kiro/crew``
        or the ``KIROCREW_HOME`` the gateway runs under, the folder ``data_dir`` sits
        in. A spawned backend gets the same path in ``KIROCREW_HOME``; this is the
        in-process spelling of it, for an app that names a path of the gateway's own
        layout in what it renders or compares. Asking creates nothing and grants
        nothing: what the app may read or write there is unchanged. The import is lazy
        so this module keeps its light import.
        """
        from kiro_crew.config.paths import config_dir

        return Path(config_dir())

    async def model_list(self, request: Any) -> Any:
        """The dashboard's ``GET /api/models`` answer to *request* (seam level 26).

        The model list the dashboard's own pickers show, for the configured harness
        and narrowed to what the signed-in account is served, by the gateway's own
        handler given *request* (the aiohttp request this app's route is answering)
        unchanged. Returns that handler's ``web.Response`` as is, a coded 503 for a
        signed-out or cold harness included, so a route returns it straight back.
        Anything but an aiohttp request is ``TypeError``.

        Not gated by a permission: the route already holds the request, and the list
        is the one every dashboard picker shows. The import is lazy so this module
        keeps its aiohttp-free import.
        """
        from kiro_crew.apps.host_lists_sdk import host_list_response

        return await host_list_response("models", request)

    async def agent_roster(self, request: Any) -> Any:
        """The dashboard's ``GET /api/agents/catalog`` answer to *request* (seam level 26).

        The Bots and agent templates the dashboard's agent pickers offer, in their
        separate namespaces, by the gateway's own handler given *request* unchanged;
        the handler's own rules hold, so an app token that names a slot through the
        request's session key is answered only for its own slot. Returns that
        handler's ``web.Response`` as is. Anything but an aiohttp request is
        ``TypeError``.

        Not gated by a permission, for the reason :meth:`model_list` gives. The import
        is lazy so this module keeps its aiohttp-free import.
        """
        from kiro_crew.apps.host_lists_sdk import host_list_response

        return await host_list_response("agents", request)

    def entry_point_admission(self, ep: Any) -> EntryPointAdmission:
        """Whether the fleet admits the package behind *ep* (seam level 26).

        ``apps.entry_point_admission_sdk.entry_point_admission`` for this context's
        ``name``: *ep* is an ``importlib.metadata.EntryPoint`` in an entry-point group
        of the app's own, and the answer is the gateway's plugin admission policy for
        it (kill switch, allowlist, signature and capability ceiling), evaluated before
        any of the package's code runs. Read-only: it never seeds the policy, which is
        the gateway's first-run job, and never loads the entry point. Fail-closed: a
        missing or unreadable policy, an evaluation that raises and an allowed answer
        that cannot be recorded are not admitted, and so is an entry point in the
        gateway's own platform group. Every answer is audited as
        ``<app>.entry_point_admission``. Blocking: call it through
        ``asyncio.to_thread`` from the event loop.

        Not gated by a permission: it only answers, and only ever refuses.
        """
        from kiro_crew.apps.entry_point_admission_sdk import entry_point_admission

        return entry_point_admission(self.name, ep)

    async def is_restricted_session(self, request: Any) -> bool:
        """Whether *request*'s session must not leave a durable trace (seam level 22).

        ``apps.session_check_sdk.session_is_restricted`` for this context's ``name``:
        the two halves of the host's own memory write gate, in its order. Session
        recognition first, so a missing ``X-Session-Key``, a key no live slot,
        session, channel conversation or saved transcript owns, and a saved private
        mode answer ``True``; then the restricted-mode predicate (an incognito or guest
        session, an inherited mode other than persistent, a restricted slot, a channel
        conversation marked private). A request with no dashboard state, and a check
        that raises, answer ``True``. Every decision is audited as operation
        ``<app>.session_check``, the app half taken from this context, and every
        ``True`` leaves a denial as the check's last row.

        Not gated by a permission: it only ever removes access. The import is lazy so
        this module keeps its aiohttp-free import.
        """
        from kiro_crew.apps.session_check_sdk import session_is_restricted

        return await session_is_restricted(self.name, request, self.logger)

    def is_local_internal_caller(self, request: Any) -> bool:
        """Whether the gateway verified *request* as a local Kiro Crew process (seam level 31).

        ``apps.local_caller_sdk.is_local_internal_caller`` for this context's ``name``,
        read from what the token middleware recorded on the request and never from a
        header. The middleware's own verification decides it (``internal_auth``,
        written after it checked the internal secret or an agent-socket capability on
        an internal path); a request the SSM listener admitted is refused, and the
        transport must also be the dashboard's unix socket or a loopback peer, which
        narrows it and never stands in for the credential. Only an in-process route's
        handler has such a request. Every ``False`` writes a denial row as operation
        ``<app>.local_internal_caller``, and a request that cannot be read is
        ``False``.

        Not gated by a permission: it only ever refuses. The import is lazy so this
        module keeps its aiohttp-free import.
        """
        from kiro_crew.apps.local_caller_sdk import is_local_internal_caller

        return is_local_internal_caller(self.name, request)

    def checkout_start_reservation(self, path: str) -> Any:
        """Hold the checkout at *path* against removal leases while a start runs (level 57).

        ``async with ctx.checkout_start_reservation(path) as reserved:`` yields whether
        the start may go ahead: ``False`` while a removal lease names *path* (live or in
        its grace barrier), and ``False`` without this app's approved exact entry
        ``=/api/gateway/live-target/removal-lease`` and its owner's enable, read on every
        call; otherwise the start is recorded in the gateway's lease registry until the
        block exits, and a removal lease on that checkout is refused meanwhile. The check
        and the record are one step with no await between them. In-process only: the
        registry is the gateway's memory. ``apps.checkout_start_sdk``; every call writes
        one Security Event Log row as ``<app>.checkout_start_reservation``. A *path* that
        is not a non-empty ``str`` without NUL bytes raises.
        """
        from kiro_crew.apps.checkout_start_sdk import checkout_start_reservation

        return checkout_start_reservation(self.name, path)


def manifest_declares_routes(manifest: dict[str, Any]) -> bool:
    """Whether *manifest* declares a ``routes`` hook, read defensively.

    The grant decision itself, separated from the handle so a caller that must
    REMEMBER the answer can store a bool rather than a live Application: a cached
    object would pin the gateway's Application past its own lifetime, and a cached
    ``None`` could not be told apart from "this app was never granted".
    """
    return bool(manifest.get("backend", {}).get("hooks", {}).get("routes"))


def http_app_for_manifest(manifest: dict[str, Any], http_app: Any) -> Any:
    """The Application *manifest*'s app may carry on its context, or ``None``.

    ONE predicate, called by every builder, because the hazard here is two
    builders disagreeing: a startup context that carries the handle and a
    shutdown context that does not means an app can start background work it can
    never be asked to stop, and the teardown hook that exists to stop it sees
    ``None`` and returns as if there were nothing to do.

    The grant is decided by the app declaring a ``routes`` hook, and that is what
    keeps it from being a new grant at all -- see :attr:`AppContext.http_app`.

    Reading the CURRENT manifest is right only while the two contexts are built
    from one enable. A teardown that may run against a manifest the app has since
    rewritten must instead reuse the answer recorded at enable time -- see
    ``module_loader.cache_http_app_grant``.
    """
    return http_app if manifest_declares_routes(manifest) else None


def build_app_context(
    app_name: str,
    data_dir: Path,
    *,
    permissions: dict[str, Any] | None = None,
    cron_service: Any = None,
    broadcast_fn: Any = None,
    spawn_impl: Any = None,
    app_config: dict[str, Any] | None = None,
    http_app: Any = None,
    crewmate_host: Any = None,
    turn_host: Any = None,
) -> AppContext:
    """Factory that builds an AppContext based on app permissions.

    Args:
        app_name: The app's identifier.
        data_dir: The app's data directory path.
        permissions: The app's declared permissions dict from manifest.
        cron_service: The gateway's CronService instance (for CronSDK).
        broadcast_fn: The gateway's broadcast function (for EventBus).
        app_config: App-specific configuration dict.
        http_app: The gateway's aiohttp Application, or None. Passed straight
            through, NOT gated on a permission: the caller decides, because the
            decision is whether this app already reaches the object by another
            route (see ``AppContext.http_app``) and only the wiring knows that.
        crewmate_host: The gateway's Application for ``ctx.crewmate``, built
            only when the manifest declares ``proposeCrewmate``.
        turn_host: The gateway's Application for ``ctx.turns``, built only
            when the manifest declares ``agentTurns``, and for ``ctx.workflows``,
            built only when it declares ``workflows``.
            when the manifest declares ``agentTurns``, and for ``ctx.members``,
            built only when it declares ``members``.

    Returns:
        AppContext with services populated based on permissions.
    """
    perms = permissions or {}
    # ctx.logger's parent, so app records follow agent.log_level into gateway.log.
    _log_through_kiro_crew("kirocrew.app")
    ctx_logger = logging.getLogger(f"kirocrew.app.{app_name}")

    # Build CronSDK if permitted
    cron_sdk = None
    if perms.get("cron") and cron_service is not None:
        cron_sdk = CronSDK(app_name, cron_service)

    # Build EventBus if permitted
    event_bus = None
    events_list = perms.get("events", [])
    if events_list and broadcast_fn is not None:
        event_bus = EventBus(app_name, events_list, broadcast_fn)

    # Build SpawnSDK if permitted. Same shape as the others: no permission or
    # no host implementation -> None, and the app's own guard reports it.
    spawn_sdk = None
    if perms.get("spawn") is True and spawn_impl is not None:
        # The completion probe and the continuation ride on the impl callable
        # (see build_spawn_impl) so the spawn wiring stays a single parameter
        # end to end.
        spawn_sdk = SpawnSDK(
            app_name,
            spawn_impl,
            done_probe=getattr(spawn_impl, "done_probe", None),
            continue_impl=getattr(spawn_impl, "continue_impl", None),
        )

    # Build AppStorage if permitted
    app_storage = None
    if perms.get("storage"):
        app_storage = AppStorage(app_name, data_dir)

    # Build JobSDK if permitted. Unlike cron/spawn there is no host service to
    # inject: the run store IS the app's own data dir, so the permission alone
    # decides. Registering it in the process-wide lookup the shared routes read
    # is deliberately NOT done here -- that is the gateway wiring's job (see
    # hooks_integration._build_app_context_from_info), so this factory stays
    # free of process-global side effects and a test can build a context
    # without publishing an SDK to every route.
    job_sdk = None
    if perms.get("jobs"):
        job_sdk = JobSDK(app_name, data_dir)

    crewmate_sdk = None
    from kiro_crew.apps import crewmate_sdk as crewmate_mod

    if (
        crewmate_mod.PREVIEW_ENABLED
        and perms.get("proposeCrewmate") is True
        and crewmate_host is not None
    ):
        crewmate_sdk = CrewmateSDK(app_name, crewmate_host)

    turns = None
    if perms.get("agentTurns") is True and turn_host is not None:
        turns = AgentTurnSDK.for_http_app(app_name, turn_host, data_dir=data_dir)

    chat_slots = (
        ChatSlotSDK(app_name, http_app=http_app) if perms.get("chatSlots") is True else None
    )

    auto_approve = None
    if perms.get("workerAutoApprove") is True:
        try:
            auto_approve = WorkerAutoApprove(app_name)
        except ValueError:
            ctx_logger.warning("app %r: its name cannot carry an auto-approve grant", app_name)

    webhook_source = WebhookSourceSDK(app_name) if perms.get("webhookSource") is True else None
    mcp_inventory = McpInventorySDK(app_name) if perms.get("mcpInventory") is True else None
    github_cli = None
    if perms.get("githubCli"):
        # Deferred, like the sandboxed child's: this module keeps its light import.
        from kiro_crew.apps.github_cli_commands import declared_commands
        from kiro_crew.apps.github_cli_sdk import GithubCliSDK

        if declared_commands(perms.get("githubCli")):
            github_cli = GithubCliSDK(app_name)
    aws_cli = AwsCliSDK(app_name) if declared_aws_operations(perms.get("awsCli")) else None
    workflows = None
    # The hook contexts hand the approved list (``approved_manifest_permissions``), which
    # is empty while every declared workflow waits for the owner: the seam stays, and
    # each start reads the approval again.
    if isinstance(perms.get("workflows"), list) and turn_host is not None:
        from kiro_crew.apps.workflows_sdk import AppWorkflowsSDK

        workflows = AppWorkflowsSDK(app_name, turn_host)
    # The hook contexts hand ``permissions.hostData`` as declared
    # (``approved_manifest_permissions`` keeps it), so an entry the owner approves after
    # an update reaches this context; each call reads the approval again.
    host_data = set(declared_host_data(perms.get("hostData")))
    profile_entries = {AWS_PROFILES_READ, AWS_PROFILES_EDIT}
    aws_profiles = AwsProfilesSDK(app_name) if host_data & profile_entries else None
    artifact_library = ArtifactLibrarySDK(app_name) if ARTIFACTS_READ in host_data else None
    # Deferred like the manifest's own reader: the parser stays off an MCP server's
    # pre-list import budget. The gateway's Application is the one ``ctx.turns`` reads.
    from kiro_crew.apps.chat_launch import parse_chat_launch

    chat_launch = (
        ChatLaunchSDK(app_name, http_app=turn_host or http_app)
        if parse_chat_launch(perms.get("chatLaunch"), app_name) is not None
        else None
    )
    exporting = host_data & set(EXPORT_ENTRIES)
    host_exports = HostExportsSDK(app_name, Path(data_dir)) if exporting else None

    members = None
    if perms.get("members") is True and turn_host is not None:
        # Deferred: only an app that declares the grant imports the members seam.
        from kiro_crew.apps.app_members_sdk import AppMembersSDK

        members = AppMembersSDK(app_name, turn_host)

    slack = None
    if perms.get("slack") is True:
        # Deferred: only an app that declares the grant imports the Slack seam.
        from kiro_crew.apps.slack_sdk import AppSlackSDK

        slack = AppSlackSDK(app_name, http_app=turn_host or http_app)

    pods = None
    if perms.get("pods") is True:
        # Deferred: only an app that declares the grant imports the pod seam.
        from kiro_crew.apps.pods_sdk import AppPodsSDK

        pods = AppPodsSDK(app_name)

    source = None
    if perms.get("pullRequests") is True:
        # Deferred: only an app that declares the grant imports the pull request seam.
        from kiro_crew.apps.source_sdk import AppSourceSDK

        source = AppSourceSDK(app_name)

    hosts = None
    if perms.get("hosts") is True:
        # Deferred: only an app that declares the grant imports the hosts seam. The
        # gateway's Application carries the dashboard state the launcher runs on.
        from kiro_crew.apps.hosts_sdk import AppHostsSDK

        hosts = AppHostsSDK(app_name, http_app=turn_host or http_app)

    webhook_connections = None
    if perms.get("webhookConnections") is True:
        # Deferred: only an app that declares the grant imports the connections seam.
        from kiro_crew.apps.webhook_connections_sdk import AppWebhookConnectionsSDK

        webhook_connections = AppWebhookConnectionsSDK(app_name, http_app=turn_host or http_app)

    return AppContext(
        name=app_name,
        data_dir=data_dir,
        config=app_config or {},
        logger=ctx_logger,
        cron=cron_sdk,
        events=event_bus,
        storage=app_storage,
        spawn=spawn_sdk,
        job=job_sdk,
        crewmate=crewmate_sdk,
        auto_approve=auto_approve,
        # Both unconditional: see the fields' comments on AppContext.
        scrub=ScrubSDK(),
        audit=AuditSDK(app_name, named_by_gateway=True),
        lifecycle=AppLifecycleSDK(app_name, named_by_gateway=True),
        http_app=http_app,
        turns=turns,
        chat_slots=chat_slots,
        webhook_source=webhook_source,
        browser_sdk=browser_sdk_for(app_name, perms, http_app=http_app, gateway_app=turn_host),
        mcp_inventory=mcp_inventory,
        github_cli=github_cli,
        aws_cli=aws_cli,
        workflows=workflows,
        members=members,
        aws_profiles=aws_profiles,
        artifact_library=artifact_library,
        chat_launch=chat_launch,
        host_exports=host_exports,
        slack=slack,
        pods=pods,
        source=source,
        hosts=hosts,
        webhook_connections=webhook_connections,
    )
