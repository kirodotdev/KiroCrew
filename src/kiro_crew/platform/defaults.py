"""Default adapters — the public open-source behavior for every extension point.

Each ``Default*`` adapter delegates to the existing module-level symbol it
replaces (``agent._MANAGED_MCP_SERVERS``, ``sandbox._STRICT_DIRS``,
``security.redact``, ``sso_status.*``, ``embeddings._MODEL_ID``, …) so the
standalone edition is behaviorally identical to today — the contract adds an
indirection layer, not a behavior change.

The Amazon companion subclasses or replaces these in its composition root.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import sys
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    FrozenSet,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

if TYPE_CHECKING:
    from kiro_crew.publish_provider import PublishProvider
    from kiro_crew.platform.interfaces import (
        BrowserCredentialTarget,
        CredentialFreshness,
        DecisionModelEntry,
        ImportSource,
        InboundToken,
        McpScope,
        MemoryRoots,
        SessionPrincipal,
        SttProvider,
        TtsProvider,
        WorkloadIdentity,
    )
    from kiro_crew.security import DeniedCommandRule
    from kiro_crew.skill_providers.base import SkillProvider
    from kiro_crew.tips_pool import TipsPool
    from kiro_crew.diagnostics import BundleResult

from kiro_crew import security, sso_status
from kiro_crew.platform.interfaces import (
    BUILTIN_PROVISIONER_ID,
    CapabilityResult,
    CloudInstancePolicy,
    InterceptDecision,
    MobileConnectMethod,
    OtlpDestination,
    RemoteProvisioner,
    SessionMasks,
    SpawnIdentity,
)

# ``agent``, ``sandbox``, ``embeddings``, ``apps.registry`` and ``slack.enterprise``
# import ``kiro_crew.platform`` at module-load time, so importing them at the top
# of this module (loaded during ``platform`` package init via ``bootstrap``)
# would create a cycle — those stay local to each method and carry a
# ``# circular import`` annotation.  ``security`` and ``sso_status`` are imported at
# top level here because neither reaches ``platform`` at MODULE-LOAD time.
# Exception (deferred-only): ``security.scan_exfiltration_urls`` /
# ``redact_exfiltration_urls`` read ``current_context().credentials
# .exempt_exact_hosts()`` through a FUNCTION-LOCAL import of
# ``kiro_crew.platform.context`` (the ``sel.py`` deferred pattern).  Because that
# reach-back is deferred to call time — never at ``security`` module load — the
# top-level ``security`` import above stays cycle-free.


class DefaultProviderRegistry:
    """Registers nothing: every KNOWN backend is already in the baseline."""

    def create_factory(self, cfg: Any) -> Callable[..., Any]:
        return cfg.create_provider_factory()

    def agent_runtime_policy(self, engine_identity: str) -> dict[str, Any] | None:
        return None

    def register_acp_backends(self) -> None:
        # Nothing to register, and nothing this seam could register: the baseline now
        # covers every id in ``ACP_BACKENDS_KNOWN``, and
        # ``register_selectable_backend`` rejects an id outside that set, so there is
        # no id it accepts that is not already selectable. The seam stays because the
        # ProviderRegistry protocol declares it and an edition overrides this method;
        # an edition adding a genuinely new harness has to widen
        # ``ACP_BACKENDS_KNOWN`` as well, which is a core change, not an extension
        # point this hook opens on its own.
        return None


class DefaultPublishRegistry:
    """Registers the personal cloud drive as an OPT-IN publish destination.

    The seam itself stays destination-agnostic: this registry is the ONLY place the
    public edition names a concrete provider, and ``publish_sync`` reaches it through
    the neutral ``publish_provider`` registry, so a companion edition that registers a
    different destination never loads this code.  The structural twin of
    ``DefaultProviderRegistry.register_acp_backends``.

    The drive registers under its OWN key, not ``DEFAULT_PROVIDER``, so it is available
    and selectable without being the edition's default: ``publish_sync`` resolves an
    unnamed destination through the default key, which stays unregistered here, so a
    publish that names nothing still gets a 503.  What holds the default back is a
    cross-store contract for whether a publication exists, which is being built
    separately -- see ``personal_drive.PERSONAL_DRIVE_PROVIDER``.  Whether a publish is
    PERMITTED remains the orthogonal decision of the governance ceiling
    (``capabilities.publish``) and the operator's ``publish.allowed_destinations``
    narrowing knob; this seam only decides who implements the transfer.
    """

    #: The key the drive registers under, spelled here so bootstrap does not have to
    #: import the provider module to learn it. It is deliberately duplicated rather than
    #: imported, and `test_boot_does_not_import_the_publish_stack` pins that this literal
    #: still equals `personal_drive.PERSONAL_DRIVE_PROVIDER`, so the copy cannot drift.
    _PERSONAL_DRIVE_KEY = "personal-drive"

    def register_publish_providers(self) -> None:
        """Register the drive's FACTORY without importing the provider module.

        `no-new-work-on-gateway-boot-path`: this runs inside platform bootstrap, before
        the socket is bound, so anything imported here is added to every gateway's
        time-to-ready. Importing the provider eagerly costs ~0.5s of cumulative import
        (it reaches the deploy engine's profile registry, the artifact store and the
        validation stack), for a destination most installs never select -- the drive is
        opt-in, so a publish that does not name it never touches this code at all.

        The registry is already factory-based and instantiates lazily, so only the IMPORT
        needed moving: it now happens on first selection, inside the closure. The import
        also has to stay deferred for the original reason, which is unchanged -- the
        provider reaches config-resolving code that installs this very platform context.
        """
        from kiro_crew.publish_provider import register_provider

        def _build() -> PublishProvider:
            from kiro_crew.publish import personal_drive

            return personal_drive.PersonalDriveProvider()

        register_provider(self._PERSONAL_DRIVE_KEY, _build)


class DefaultGatewayLifecycleProvider:
    """Keep the core's interpreter and managed-venv restart resolution."""

    def restart_launcher(self) -> str | None:
        return None

    def overnight_target(self) -> str:
        return ""

    def overnight_supported(self) -> bool:
        return False

    def overnight_busy(self) -> str:
        return ""


class DefaultAgentRuntime:
    """Today's managed MCP servers + first-run setup; no repository is worked in place."""

    def managed_mcp_servers(self) -> Dict[str, dict]:
        # RESERVED (see context.RESERVED_METHODS['agent_runtime']): no core call
        # site reads this — the agent config is built from the
        # ``agent._MANAGED_MCP_SERVERS`` global directly.  Kept faithful to that
        # global so the method is correct if it is ever wired; contribute extra
        # servers through the WIRED ``McpToolingProvider.extra_mcp_servers()``.
        from kiro_crew import agent  # circular import: agent imports platform

        return dict(agent._MANAGED_MCP_SERVERS)

    def run_first_run_setup(self) -> None:
        # WIRED: ``slack/gateway_runtime/service_boot.py`` gateway boot calls this through the seam.
        # Delegating to the real ``agent.run_first_run_setup`` makes the routing
        # behavior-preserving for the standalone edition — byte-for-byte the same
        # first-run wiring (PATH shim + admission-policy seed + one-time stale
        # managed-MCP purge) the gateway would otherwise invoke directly.  A companion
        # overrides this to add its own one-time provisioning on top (and should
        # call the same underlying function, or super(), to keep the core steps).
        from kiro_crew import agent  # circular import: agent imports platform

        agent.run_first_run_setup()

    def works_in_place(self, repo: str) -> bool:
        # WIRED: ``crewmate_worktree.ensure``. Every repository gets a Bot worktree.
        return False

    def worker_worktree_subpath(self, repo: str) -> "tuple[str, ...] | None":
        # WIRED: ``crewmate_worktree.ensure``. A Bot's workers share its one worktree.
        return None

    def prepare_worktree(self, repo: str, path: str) -> None:
        # WIRED: ``crewmate_worktree.ensure``, after ``git worktree add``.
        return None

    def release_worktree(self, repo: str, path: str) -> None:
        # WIRED: ``crewmate_worktree``, after each ``git worktree remove``.
        return None


class DefaultAgentExecutableResolver:
    """Use the executable selected by the public installation unchanged."""

    def resolve_executable(self, executable: str) -> str:
        return executable


class DefaultSandboxPolicy:
    """Today's open-source sensitive-dir lists from ``sandbox_tiers.py``."""

    def strict_dirs(self) -> List[str]:
        from kiro_crew import sandbox  # circular import: sandbox imports platform

        return list(sandbox._STRICT_DIRS)

    def cc_dirs(self) -> List[str]:
        from kiro_crew import sandbox  # circular import: sandbox imports platform

        return list(sandbox._CC_DIRS)

    def session_masks(self, identity: SpawnIdentity) -> SessionMasks:
        # Nothing per session: every spawn keeps exactly the harness's own mask.
        return SessionMasks()


class DefaultCredentialPolicy:
    """Today's AKIA/ASIA + exfil redaction passes from ``security.py``."""

    def redact(self, text: str) -> str:
        return security.redact(text)

    def exempt_exact_hosts(self) -> "frozenset[str]":
        # The public edition exempts no hosts from the exfil heuristics — the
        # base64-blob / query-length checks run for every domain, so redaction
        # is byte-identical to today.  The companion returns its trusted-tenant
        # host set (empty = MORE redaction, the safe direction).
        return frozenset()

    def token_param_exempt_url_prefixes(self) -> "frozenset[str]":
        # No exemptions: pass 4 redacts every `token=` value, as before.
        return frozenset()


class DefaultSlackEnterpriseGate:
    """Default-open gate delegating to ``slack/enterprise.py``.

    ``extra_ids`` is accepted for protocol compatibility and IGNORED: the module
    re-reads ``slack.allowed_enterprise_ids`` itself, which is the same key the
    callers derive this value from, so a passed set is at best a duplicate and
    at worst an older copy naming ids the operator removed.
    """

    def validate_enterprise(self, bot_token: str, *, extra_ids: "set[str] | None" = None) -> bool:
        # deferred: defaults.py loads at platform-init (bootstrap imports it);
        # importing slack.enterprise eagerly would pull the slack + config stack
        # into every boot. No import cycle here — kept local for lazy loading.
        from kiro_crew.slack import enterprise

        return enterprise.validate_enterprise(bot_token, extra_ids=extra_ids)

    def check_message_origin(self, event_team_id: str) -> bool:
        # deferred: see validate_enterprise above (lazy-load the slack stack;
        # no cycle).
        from kiro_crew.slack import enterprise

        return enterprise.check_message_origin(event_team_id)

    def heartbeat_safe_tools(self) -> "frozenset[str]":
        # The public edition adds no tools to the heartbeat allowlist — the set
        # stays exactly the core heartbeat allowlist. The companion returns its
        # internal read-only tool names.
        return frozenset()

    def intercept_message(
        self,
        orch: Any,
        *,
        channel: str,
        sender_id: str,
        clean_text: str,
        thread_ts: "str | None",
        msg_ts: str,
    ) -> "InterceptDecision":
        # The public edition processes every allowed message inline — no
        # challenge-and-redirect. Returning PROCESS keeps _route_message
        # byte-identical to the pre-seam OSS behavior.
        return InterceptDecision.PROCESS


class DefaultIdentityProvider:
    """No-SSO local identity — the ``sso_status.py`` no-op stubs."""

    def status(self) -> Dict[str, object]:
        return sso_status.sso_status()

    async def status_line(self, prefix: str = "*SSO:*") -> str:
        return await sso_status.get_sso_status_line(prefix)

    def whoami(self) -> Optional[str]:
        # RESERVED (see context.RESERVED_METHODS['identity']): no core call site.
        # The public edition has no SSO principal beyond what kiro-cli reports.
        return None

    def issuer(self) -> Optional[str]:
        # RESERVED (see context.RESERVED_METHODS['identity']): no core call site.
        return None

    def preflight_checks(self) -> List[Callable[[], None]]:
        # The public edition runs no pre-launch checks — gateway/token startup
        # is unchanged.  The companion returns its SSO-session checks here.
        return []

    def credential_watch_paths(self) -> List[Path]:
        # The public edition watches no credential files — the MCP gateway
        # daemon runs with no rotation watcher. A companion returns its
        # rotated-credential file path(s) here.
        return []

    def credential_freshness(self) -> Optional[CredentialFreshness]:
        # The public edition's tools sign in on their own, so no host sign-in
        # can hold a scheduled run. A companion reads its host credential here.
        return None


class DefaultAgentIdentityProvider:
    """Disabled agent-identity seam — standalone has no workload or Gateway.

    ``enabled()`` is False so every public call site is a no-op. Other methods
    return the disabled answer (``None`` / ``{}`` / the input principal) so a
    ``safe_context_call`` fallback that degrades to the same values cannot
    flip the seam on.
    """

    def enabled(self) -> bool:
        return False

    def workload_identity(self) -> "WorkloadIdentity | None":
        return None

    def status(self) -> Dict[str, object]:
        # Display-only. Never token material — a token-like key here would
        # leak bearer into the dashboard status payload.
        return {}

    def gateway_mcp_spec(self) -> Dict[str, object] | None:
        return None

    async def annotate_principal(self, principal: "SessionPrincipal") -> "SessionPrincipal":
        return principal

    async def vend_workload_access_token(self, principal: "SessionPrincipal") -> str | None:
        return None

    async def vend_gateway_inbound_token(
        self, principal: "SessionPrincipal"
    ) -> "InboundToken | None":
        return None


class DefaultEmbeddingSource:
    """Bundled in-process model (vendored llama.cpp), unsigned local inference.

    RESERVED slot (see ``context.RESERVED_SLOTS['embeddings']``): the core has no
    HTTP embed path, so NO method here is consumed.  Kept faithful to today's
    model id so the adapter is correct if the slot is ever wired; a companion
    supplying a different runtime composes an ``EmbeddingBackend`` via
    ``embeddings.register_embedding_backend`` instead.
    """

    def registry_model(self) -> str:
        from kiro_crew import embeddings  # circular import: embeddings imports platform

        return embeddings._MODEL_ID

    def endpoint_url(self) -> Optional[str]:
        # In-process runtime — no remote endpoint.
        return None

    def sign_request(
        self, method: str, url: str, headers: dict, body: "bytes | str"
    ) -> Optional[dict]:
        # Unsigned: in-process inference makes no HTTP requests.
        return None


class DefaultMcpToolingProvider:
    """No extra MCP servers, skills, or provider scopes beyond the managed set."""

    def extra_mcp_servers(self) -> Dict[str, dict]:
        return {}

    def extra_skills(self) -> List[Path]:
        return []

    def agent_owned_skill_roots(self) -> List[Path]:
        return []

    def extra_mcp_scopes(self) -> List["McpScope"]:
        return []

    def kas_relayed_env_references(self) -> FrozenSet[str]:
        return frozenset()

    def custom_agent_servers(self) -> Tuple[str, ...]:
        return ()

    def launch_token_normalizer(self, token: str) -> str:
        return token

    def mcp_call_meta(
        self, server: str, session_key: str, command_args_hash: str, env_hash: str
    ) -> Dict[str, Optional[str]]:
        return {}

    def mcp_share_now(self, server: str) -> str:
        return "share"

    def folder_free_mcp_servers(self) -> FrozenSet[str]:
        return frozenset()

    def extra_mcp_body_fields(self) -> Tuple[Tuple[str, str, str], ...]:
        return ()

    def per_chat_mcp_servers(self) -> FrozenSet[str]:
        return frozenset()


class DefaultAgentCatalogProvider:
    """No edition agent-catalog rows — discovery is the on-disk scan only."""

    def builtin_agents(self) -> List[Dict[str, Any]]:
        return []


class DefaultPromptSourceProvider:
    """No edition prompt/SOP roots — only user-authored prompts are listed."""

    def prompt_source_roots(self) -> List[Path]:
        return []


class DefaultSkillDiscoveryProvider:
    """No edition skill discovery providers — the built-in catalog only."""

    def skill_providers(self) -> List["SkillProvider"]:
        return []


class DefaultTipsProvider:
    """No edition tip pool — the public curated file + docs-scan catalog.

    ``None`` is the "public pool unchanged" answer, so the standalone edition is
    behaviorally identical to before the seam existed.
    """

    def tips_pool(self) -> "Optional[TipsPool]":
        return None


class DefaultDeniedRuleProvider:
    """No edition denied-command rules — the built-in catalog only."""

    def denied_rules(self) -> List["DeniedCommandRule"]:
        return []


class DefaultImportSourceProvider:
    """No edition import sources — the onboarding importer offers the builtins only."""

    def import_sources(self) -> List["ImportSource"]:
        return []


class DefaultCapabilityManager:
    """Unavailable capability manager — the public edition ships no external
    package manager, so ``/api/capability/*`` report 503. Every operation is a
    fail-closed no-op that MUST NOT be reached (handlers guard on ``available()``)."""

    def available(self) -> bool:
        return False

    async def list_mcp(self) -> List[Dict[str, Any]]:
        return []

    async def install_mcp(self, server_id: str) -> "CapabilityResult":
        return CapabilityResult(ok=False, message="capability manager not available")

    async def uninstall_mcp(self, server_id: str) -> "CapabilityResult":
        return CapabilityResult(ok=False, message="capability manager not available")

    async def registry(self, query: Optional[str] = None) -> List[Dict[str, Any]]:
        return []

    async def list_skills(self) -> List[Dict[str, Any]]:
        return []

    async def install_skill(self, package: str) -> "CapabilityResult":
        return CapabilityResult(ok=False, message="capability manager not available")

    async def uninstall_skill(self, package: str) -> "CapabilityResult":
        return CapabilityResult(ok=False, message="capability manager not available")

    async def list_agents(self) -> List[Dict[str, Any]]:
        return []

    async def install_agent(self, package: str) -> "CapabilityResult":
        return CapabilityResult(ok=False, message="capability manager not available")

    async def uninstall_agent(self, package: str) -> "CapabilityResult":
        return CapabilityResult(ok=False, message="capability manager not available")

    async def list_plugins(self) -> List[Dict[str, Any]]:
        return []

    async def plugins_out_of_sync(self) -> List[str]:
        # Empty = "in sync", which is the correct answer for an edition with no
        # plugin concept (not merely a fail-closed stub).
        return []

    async def sync_plugins(self) -> "CapabilityResult":
        return CapabilityResult(ok=False, message="capability manager not available")


class DefaultExternalAccessPolicy:
    """Admits every external service — today's open-source behaviour.

    The public build queries skills.sh and the built-in MCP sources and offers
    cloud deployment, so the default must stay permissive or an ordinary install
    would lose both browsers and the deploy page. A managed edition overrides this
    to allowlist its own registry and to withhold cloud deployment.

    The one exception is cloud deployment on native Windows, where the deploy
    scripts need bash. Deploy, pending confirm and verify already answered 400
    there with a "use WSL" message, so admitting it would advertise a deploy page
    and a Publish destination that always fail. Withholding it makes
    ``_cloud_gated`` answer 403 ``cloud_deployment_denied`` on those routes and on
    the deploy config save and profile add, edit and delete routes, which had no
    Windows check. Recall, destroy and teardown stay ungated.
    """

    def admits_registry(self, kind: str, name: str, api_base: str) -> bool:
        return True

    def admits_cloud_deployment(self, target: str) -> bool:
        return os.name != "nt"


class DefaultAppRegistryPolicy:
    """Today's public trusted-host set + clone-sandbox-mode decision.

    Delegates to ``_PUBLIC_GIT_HOSTS`` (``apps/registry_pipeline/git_targets.py``, read
    through the ``apps.registry`` facade) — the public-forge set
    (github / gitlab / bitbucket / sr.ht / codeberg), with NO internal host
    trusted.  A clone from any host outside that set runs ``strict`` sandbox
    mode.  The Amazon companion's ``AmazonAppRegistryPolicy`` overrides
    ``public_git_hosts()`` to add the internal git hosts so its registry clones
    are trusted; the public Default never trusts an internal host.
    """

    def public_git_hosts(self) -> "frozenset[str]":
        from kiro_crew.apps import registry  # circular import: apps.registry imports platform

        return registry._PUBLIC_GIT_HOSTS

    def clone_sandbox_mode(self, git_url: str, trusted_hosts: "frozenset[str] | None") -> str:
        from kiro_crew.apps import registry  # circular import: apps.registry imports platform

        return registry._clone_sandbox_mode(git_url, trusted_hosts)


class DefaultAppsLoader:
    """The open-source ``apps/builtins/`` set."""

    def bundled_app_names(self) -> List[str]:
        # The public core names no app: its builtins are found by scanning
        # ``apps/builtins/`` (``discover_builtin_apps``), which orphan detection
        # already reads. A companion declares the feature apps it bundles here.
        return []

    def manifest_sources(self) -> List[Path]:
        return []

    def registry_rows(self) -> List[Dict[str, Any]]:
        # The public edition bundles no extra App-Store rows beyond
        # apps/app-registry.json. A companion returns its internal catalog rows.
        return []

    def default_registries(self) -> List[Dict[str, Any]]:
        # The public edition pins no external registry: the only registries are
        # the ones the operator typed into config.registries. A companion returns
        # its organisation's official registry, optionally with the display-only
        # `label` (a human name shown instead of the `name` id) and `review`
        # (`""` / `"curated"` / `"community"`, which badge the dashboard shows).
        return []


class DefaultPackageManager:
    """Public brew/winget/pip install strategy (the inline hints in doctor_checks/features.py).

    RESERVED slot (see ``context.RESERVED_SLOTS['package_manager']``): no core
    call site routes installs through this seam — ``doctor_checks/features.py``
    keeps its inline per-tool hints.  Use ``CapabilityManager`` for registry-backed
    installs of MCP servers / skills / agent packages.
    """

    def install_plan(self, tool: str) -> List[str]:
        # The public edition has no managed installer; callers fall back to
        # their existing inline brew/winget/pip hints when the plan is empty.
        return []

    def which(self, tool: str) -> Optional[str]:
        return shutil.which(tool)


class DefaultTunnelProvider:
    """Disabled tunnel — the ``tunnel/manager.py`` stub is a no-op."""

    #: True only on the public composition's own choice while the Kiro relay is off at
    #: boot (``bootstrap._public_tunnel_provider``): after ``remote-control on`` a
    #: restart composes the relay there. An edition's own no-op tunnel leaves it unset,
    #: so ``remote_control.setting.edition_tunnel`` can tell the two apart.
    kiro_relay_off_at_boot = False

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def public_url(self) -> str:
        return ""

    def enabled(self) -> bool:
        return False

    def register_callbacks(
        self,
        *,
        on_connect: Optional[Callable[[str], Any]] = None,
        on_disconnect: Optional[Callable[[], Any]] = None,
    ) -> None:
        # No managed tunnel → the connect/disconnect reflection callbacks never
        # fire.  The stub TunnelManager keeps them for import compatibility.
        return None

    def status_snapshot(self) -> Optional[Dict[str, Any]]:
        # None → the stub TunnelManager reports its own local status, so the
        # standalone ``/api/tunnel/status`` payload is byte-identical to today.
        return None

    async def ensure_available(self, *, install: bool = True) -> str:
        # Standalone never auto-provisions a tunnel — pure no-op, so a shared
        # dashboard link falls back to the local host:port exactly as today.
        return "disabled"


class DefaultTelemetryProvider:
    """No-op telemetry; RUM stays disabled (frontend shim already no-op)."""

    def record_event(self, event_type: str, data: dict) -> None:
        return None

    def frontend_rum_config(self) -> Optional[dict]:
        return None

    def otlp_destinations(self, cfg: Any) -> "tuple[OtlpDestination, ...]":
        # One destination per configured entry, then the Kiro telemetry
        # destination this build ships (metrics/kiro_export.py). Nothing is sent
        # to any of them until the core's consent gate allows export.
        # telemetry.otlp_endpoint, when it is a non-empty string, is the FIRST
        # entry and is byte-identical to the one destination this method
        # returned before the list existed (no narrowing). Each enabled
        # telemetry.otlp_endpoints entry follows. Read with getattr so any
        # telemetry-config shape works, and never logged here: an endpoint can
        # carry credentials in userinfo or query parameters.
        # circular import: this module loads during ``platform`` package init,
        # and the parser reaches ``metrics`` (which imports ``platform``).
        from kiro_crew.metrics import kiro_export, otlp_endpoints

        return (*otlp_endpoints.config_destinations(cfg), *kiro_export.destinations())


class DefaultMemoryFilesProvider:
    """Local-disk memory files — today's behaviour, unchanged.

    Every store gets a :class:`~kiro_crew.memory_files.LocalMemoryFiles`, which is
    the gate/reader/writer code lifted out of ``MemoryStore`` without alteration,
    so the public edition reads and writes memory with the same syscalls in the
    same order as before this seam existed.

    The import is deferred: ``memory_files`` pulls in ``hooks``, ``pinned_fs`` and
    ``memory_startup``, and this module is imported at boot by every edition
    including ones that never touch memory.
    """

    def files_for(self, roots: "MemoryRoots") -> Any:
        from kiro_crew.memory_files import LocalMemoryFiles

        return LocalMemoryFiles(roots)


class DefaultKnowledgeProvider:
    """No extra connectors — the public edition ships only the built-in set."""

    def extra_connectors(self, cfg: Any) -> Dict[str, Any]:
        return {}


class DefaultDashboardContributor:
    """No-op dashboard contributor — no edition routes, services, or login handler."""

    def contribute_routes(self, app: Any) -> None:
        return None

    async def start_services(self, app: Any) -> None:
        return None

    async def stop_services(self, app: Any) -> None:
        return None

    def sso_login_handler(self) -> Optional[Callable[..., Any]]:
        # None → the dashboard keeps its built-in /api/sso-login stub handler.
        return None

    def company_sign_in_defaults(self) -> Dict[str, str]:
        # The public edition knows no company portal: the form starts empty.
        return {}

    def idc_sign_in_profiles(self) -> Dict[str, Dict[str, Any]]:
        # No start URL has an edition form: every IdC sign-in is the public one.
        return {}

    def mixed_internal_api_paths(self) -> "frozenset[str]":
        # The public edition mounts no routes, so it has none to make reachable
        # by an internal loopback caller. Empty keeps the middleware's admitted
        # set byte-identical to the core's own.
        return frozenset()

    def on_user_message(self, app: Any, message: str) -> None:
        # The public edition observes no chat messages. A companion uses this to
        # e.g. auto-ingest doc links pasted into chat.
        return None

    def on_token_consumed(
        self,
        user_id: str,
        channel: str,
        session_exp: float,
        thread_ts: "str | None",
    ) -> None:
        # The public edition opens no Slack auth window on token consumption.
        return None

    def decorate_reply(self, text: str, *, channel: str, user_id: str) -> str:
        # The public edition sends replies unchanged (no expiry footer / window
        # refresh — there is no challenge window in OSS).
        return text


class DefaultFrontVerifier:
    """Verifies nothing: ``signed`` mode on the trusted-front port admits no caller.

    No header is declared and ``verify`` names nobody, so a ``safe_context_call``
    fallback that degrades to the same answers cannot open the port.
    """

    def credential_headers(self) -> Tuple[str, ...]:
        return ()

    async def verify(self, headers: Mapping[str, str], *, entry: str) -> None:
        return None


class DefaultJailProvider:
    """No jail — the public edition never re-execs into a process isolation jail."""

    def available(self) -> bool:
        return False

    def status_detail(self) -> str:
        return "no jail provider (public edition)"

    def maybe_reexec_into_jail(self, argv: List[str], mode: str) -> Optional[int]:
        # None → no re-exec; the command runs in-process exactly as today.
        return None


class DefaultMobileConnectProvider:
    """The personal-install phone-connection pair.

    ``tailnet_qr`` rides the existing tailnet publish + QR mint surface
    (``/api/tailnet/mobile/*``); ``login_link`` rides the one-time mobile
    sign-in link (``/api/auth/mobile-link``).  Descriptors only — each method's
    own endpoint keeps its full guard stack.  An enterprise companion replaces
    this list via ``dataclasses.replace(ctx, mobile_connect=...)``.
    """

    def connect_methods(self) -> List[MobileConnectMethod]:
        return [
            MobileConnectMethod(id="tailnet_qr", kind="tailnet_qr"),
            MobileConnectMethod(id="login_link", kind="login_link"),
        ]


#: The descriptor the public build ships. Module-level so the handler's
#: degraded-seam fallback and the Default adapter cannot drift apart.
BUILTIN_REMOTE_PROVISIONER = RemoteProvisioner(
    id=BUILTIN_PROVISIONER_ID,
    kind=BUILTIN_PROVISIONER_ID,
    label="AWS EC2 in your own account",
    posix_only=True,
    # Run Command and Session Manager port forwards (``cloud/ec2_pod_transport.py``).
    pod_transport=("run", "forward"),
    billed_to_owner=True,
    short_label="EC2",
    billing=("instance",),
    # ``cloud/sizes.py``'s tiers, held equal by a test (this module stays off the cloud
    # import graph).
    size_shapes=(
        ("light", "t4g.xlarge", 4, 16),
        ("balanced", "m7g.2xlarge", 8, 32),
        ("power", "m7g.4xlarge", 16, 64),
        ("light-x86", "t3.xlarge", 4, 16),
        ("balanced-x86", "m7i.2xlarge", 8, 32),
        ("power-x86", "m7i.4xlarge", 16, 64),
    ),
)

#: The id a launch request names as ``provider_id`` for the Lightsail lane.
LIGHTSAIL_PROVISIONER_ID = "aws_lightsail"

#: The Lightsail lane (``cloud/lightsail_engine.py``): an app's pod host on a Lightsail
#: instance in the owner's account, reached over Systems Manager as a hybrid-activated node;
#: its public ports are closed as soon as Lightsail allows it after the create. Always listed; a launch whose account lacks the node role is
#: refused at preflight with the command that prints it. ``kind`` equals the id and no
#: Set-up renderer claims it, so the owner's Set-up tab skips it: the lane is for apps
#: (``ctx.hosts``), and an owner's own launch on it is refused.
LIGHTSAIL_REMOTE_PROVISIONER = RemoteProvisioner(
    id=LIGHTSAIL_PROVISIONER_ID,
    kind=LIGHTSAIL_PROVISIONER_ID,
    label="Amazon Lightsail in your own account",
    posix_only=True,
    step_labels=(("provision", "Create the Lightsail host"), ("connect", "Check the host")),
    pod_transport=("run", "forward"),
    billed_to_owner=True,
    short_label="Lightsail",
    # The bundle by the hour, and every Run Command and session on a hybrid node.
    billing=("instance", "run_command", "session"),
    # ``cloud/lightsail_sizes.py``'s map, held equal by a test: Lightsail is x86_64 only,
    # so a tier's two keys launch one bundle, and an app is offered it once.
    size_shapes=(
        ("light", "xlarge_3_0", 4, 16),
        ("light-x86", "xlarge_3_0", 4, 16),
        ("balanced", "2xlarge_3_0", 8, 32),
        ("balanced-x86", "2xlarge_3_0", 8, 32),
        ("power", "4xlarge_3_0", 16, 64),
        ("power-x86", "4xlarge_3_0", 16, 64),
    ),
    # ``LightsailPodTransport.STEADY_KEEP_SECS``, held equal by a test.
    status_cache_secs=600.0,
)

#: The id a launch request names as ``provider_id`` for the Fargate lane.
FARGATE_PROVISIONER_ID = "aws_fargate"

#: The Fargate descriptor. ``kind`` equals the id, so the dashboard looks for a
#: renderer registered under that kind and skips the row when none is, rather than
#: handing the EC2 form a lane that takes no instance type.
FARGATE_REMOTE_PROVISIONER = RemoteProvisioner(
    id=FARGATE_PROVISIONER_ID,
    kind=FARGATE_PROVISIONER_ID,
    label="AWS Fargate in your own account",
    posix_only=True,
    billed_to_owner=True,
    short_label="Fargate",
)

#: The id a launch request names as ``provider_id`` for the Lambda MicroVM lane.
MICROVM_PROVISIONER_ID = "microvm"


class RecipientMoved(RuntimeError):
    """The lane would launch something other than what the operator confirmed.

    Raised where the confirmation is compared against the configuration the engine
    is actually built from, which is a SECOND read of the file the published
    recipient came from.

    A ``RuntimeError`` rather than the dashboard's own ``LaunchUnavailable``,
    because this module is below the dashboard and must not import from it. The
    launch path already reports an engine that refuses to be constructed, and the
    message is written for the operator who has to act on it.
    """


#: The MicroVM descriptor. ``kind`` equals the id, so the dashboard looks for a
#: renderer registered under that kind and skips the row when none is.
#:
#: The steps are RELABELLED rather than inherited. The built-in wording -- "create
#: the instance and install Kiro Crew" -- is false on this lane: the crew image is
#: already built, nothing is installed at launch, and the step that actually takes
#: the time is waiting for the guest to enroll itself as a managed node.
MICROVM_REMOTE_PROVISIONER = RemoteProvisioner(
    id=MICROVM_PROVISIONER_ID,
    kind=MICROVM_PROVISIONER_ID,
    label="AWS Lambda MicroVM in your own account",
    posix_only=True,
    billed_to_owner=True,
    short_label="MicroVM",
    step_labels=(
        ("preflight", "Check the region and this lane's configuration"),
        ("provision", "Run the MicroVM and wait for the crew to enroll"),
        ("signin", "Confirm the crew's credential was delivered"),
        ("connect", "Add the crew to your Instances list"),
    ),
)


class DefaultFeedbackTrackerProvider:
    """No edition tracker: Report a Problem links to the public repository.

    ``None`` is the "public link unchanged" answer, so the standalone edition is
    behaviourally identical to before the seam existed.
    """

    def report_issue_url(
        self, bundle: "BundleResult", note: str, *, prefill: bool
    ) -> Optional[str]:
        return None


class DefaultAcceptanceCheckProvider:
    """No edition checks: every name answers exit 2, no installed edition provides it."""

    def run_acceptance_check(self, check: str, ref: str) -> int:
        print(f"no installed edition provides the acceptance check {check!r}", file=sys.stderr)
        return 2


class DefaultRemoteSignInProvider:
    """No edition sign-in: the gateway presents no bearer to a remote MCP server."""

    def provider_for(self, url: str) -> None:
        return None


class DefaultBrowserCredentialProvider:
    """No edition credentials: Kiro's Chromium starts with an empty profile.

    ``name()`` answers ``None``, which tells the supervisor not to call the others,
    so the public browser is unchanged by the seam's existence.
    """

    def name(self) -> Optional[str]:
        return None

    def domains(self) -> Sequence[str]:
        return ()

    def cookies(self, target: "BrowserCredentialTarget") -> Sequence[Dict[str, Any]]:
        return []

    def fingerprint(self) -> Optional[str]:
        return None

    def status(self) -> Optional[Dict[str, Any]]:
        return None

    def default_settings(self) -> Dict[str, Any]:
        return {}


class DefaultSpeechProviderRegistry:
    """No edition speech providers: only the built-in STT and TTS sets exist.

    Empty tuples and ``None`` defaults, so the valid ``stt.provider`` and
    ``voice_reply.provider`` sets, their defaults and their warning text are
    exactly what they were before the seam existed.
    """

    def stt_providers(self) -> "Tuple[SttProvider, ...]":
        return ()

    def tts_providers(self) -> "Tuple[TtsProvider, ...]":
        return ()

    def default_stt(self) -> Optional[str]:
        return None

    def default_tts(self) -> Optional[str]:
        return None


class DefaultDecisionModelRegistry:
    """No edition decision models: the Decision model list holds the built-in ones."""

    def entries(self) -> "Tuple[DecisionModelEntry, ...]":
        return ()


class DefaultCloudInstancePolicyProvider:
    """Nothing added: an EC2 crew's role carries Session Manager's policy only."""

    def instance_policy(self) -> CloudInstancePolicy:
        return CloudInstancePolicy()


class DefaultRemoteProvisionerProvider:
    """The provisioners the core ships: EC2 always, Fargate when it is configured.

    ``provisioners()`` always returns the ``aws_ec2`` descriptor and ``engine_for``
    hands out ``RealLaunchEngine`` for it, so the stock Set-up tab and its launch
    path are unchanged. A companion still replaces this whole object via
    ``dataclasses.replace(ctx, remote_provisioners=...)`` to add a lane of its own
    (or withdraw the AWS one on a fleet whose users have no AWS account).

    **The Fargate lane is offered only when ``cloud.json`` configures it, and that
    is deliberate.** ``FargateLaunchEngine`` refuses to guess a placement, an image
    or a secret ARN -- an unnamed subnet is the same class of error as deleting a
    task on a guess -- so a lane offered without those fields is a lane that
    rejects every launch made through it, spending an operator's attention at
    launch time on a mistake that was visible when they saved the file.
    ``FargateConfig`` is the judge: complete means the lane exists, anything else
    means it does not.

    Registering it does NOT put a row in the Set-up selector on its own.
    ``RemoteProvisioner.kind`` names a frontend form and the dashboard skips a kind
    it cannot draw; no ``registerRemoteProvisionerRenderer`` claims this kind today,
    so the lane is reachable through the API and absent from the selector until one
    does -- absent rather than broken, which is what that skip exists for.

    Every cloud import here is DEFERRED, and not only for weight.
    ``kiro_crew.cloud`` reaches ``kiro_crew.sandbox``, which imports
    ``kiro_crew.platform.current_context``, so a module-level import raises
    ``ImportError: cannot import name 'current_context' from partially initialized
    module`` -- this module is loaded during ``platform`` init. Measured after
    bootstrap, ``kiro_crew.cloud.config`` alone is 105 ms and 122 modules against a
    126 ms init, so deferring is also what keeps a lane most deployments have not
    configured from doubling startup.
    """

    def provisioners(self) -> List[RemoteProvisioner]:
        rows = [BUILTIN_REMOTE_PROVISIONER, LIGHTSAIL_REMOTE_PROVISIONER]
        config = self._fargate_config()
        if config is not None:
            # The row carries the resolved credential recipient, so the operator READS it
            # where they choose the lane instead of discovering it in a refusal. This is the
            # display half of the confirmation: without it "confirm the recipient" is a
            # copy-paste of a string the operator never had a chance to judge.
            rows.append(
                dataclasses.replace(
                    FARGATE_REMOTE_PROVISIONER,
                    confirm_before_launch=config.credential_recipient(),
                )
            )
        # The `microvm` lane, offered when and only when its block is complete.
        #
        # The row carries what the owner confirms -- the base, the crew bundle and
        # the key -- for the same reason the Fargate row carries its recipient:
        # a value obtainable only by attempting a launch and reading the refusal
        # makes confirming a ritual rather than a decision.
        #
        # An incomplete block publishes nothing rather than publishing a row whose
        # every launch is refused, which is the same rule `MicroVmConfig.is_complete`
        # applies to a zero lifetime and to a buildable block with no bundle.
        microvm = self._microvm_config()
        if microvm is not None:
            rows.append(
                dataclasses.replace(
                    MICROVM_REMOTE_PROVISIONER,
                    confirm_before_launch=microvm.launch_recipient(),
                )
            )
        return rows

    def engine_for(self, provisioner_id: str, *, confirmed_recipient: str = "") -> Any:
        if provisioner_id == BUILTIN_PROVISIONER_ID:
            # circular import: ``cloud.launch_engine`` reaches this module through its own
            # graph, so a module-scope import here closes the loop. Deferring also keeps
            # platform init off the cloud module graph entirely.
            from kiro_crew.cloud.launch_engine import RealLaunchEngine

            # No credential recipient to confirm: this lane creates an instance from a
            # CloudFormation template shipped with the product, and nothing in
            # ``cloud.json`` chooses what receives a credential. A value passed for it
            # is ignored rather than refused, so a caller may confirm uniformly.
            return RealLaunchEngine()
        if provisioner_id == LIGHTSAIL_PROVISIONER_ID:
            # Deferred for the circular import the built-in lane's branch names. Nothing in
            # ``cloud.json`` chooses what its credential reaches, so no recipient is read.
            from kiro_crew.cloud.lightsail_engine import LightsailLaunchEngine

            return LightsailLaunchEngine()
        if provisioner_id == MICROVM_PROVISIONER_ID:
            return self._microvm_engine(confirmed_recipient=confirmed_recipient)
        if provisioner_id != FARGATE_PROVISIONER_ID:
            raise KeyError(provisioner_id)
        config = self._fargate_config()
        if config is None:
            # The same KeyError an unknown id raises. A caller naming an
            # unconfigured lane and one naming a nonexistent lane are in the same
            # position -- there is no engine -- and a second failure mode would ask
            # every caller to learn a distinction that changes nothing they can do.
            raise KeyError(provisioner_id)
        # circular import: each of these reaches ``kiro_crew.platform.defaults`` through its
        # own module graph, so a module-scope import here closes the loop -- importing any one
        # of them alone already pulls this module in. Deferring is also what keeps platform
        # init light, per the class note above.
        from kiro_crew.cloud.fargate.identity import SecretRef
        from kiro_crew.cloud.fargate.runtask import Placement
        from kiro_crew.cloud.fargate_engine import FargateLaunchEngine, FargateLaunchSpec
        from kiro_crew.sandbox import require_unaliased_cloud_config

        # The strict no-alias refusal lives HERE, at the point the saved block becomes a
        # launch, and not on the universal spawn path. An alias on this file lets a write
        # reach the inode by a name no seal covers, and the field it would reach chooses the
        # container the model credential is delivered to -- so the launch is refused. On the
        # spawn path the same refusal refused every sandboxed spawn on a host whose files
        # legitimately carry a second name (stow, chezmoi, `rsync --link-dest`), which is the
        # whole box for one lane's exposure.
        require_unaliased_cloud_config()

        return FargateLaunchEngine(
            FargateLaunchSpec(
                placement=Placement(
                    cluster=config.cluster,
                    subnets=tuple(config.subnets),
                    security_groups=tuple(config.security_groups),
                    assign_public_ip=config.assign_public_ip,
                ),
                image=config.image,
                secrets=tuple(SecretRef(name=name, arn=arn) for name, arn in config.secrets),
                cpu_architecture=config.cpu_architecture,
                # Carried through UNCHECKED and UNRESOLVED. This is the operator's
                # confirmation, so it must reach the engine as they gave it: comparing it
                # here, against the same read of ``cloud.json`` that built the spec, would
                # be the file confirming itself. ``provision`` resolves the recipient from
                # the spec and compares, and it refuses an empty value.
                confirmed_recipient=confirmed_recipient,
                # The operator's own trust-boundary claim, read from the block they
                # wrote. It is the only field here that loosens a posture, and it is
                # read rather than asked for at launch because the statement it makes --
                # these are the operator's own crews, and they bear the risk of what
                # those crews read -- is a property of the lane, not of one launch.
                # Absent means not claimed, so a lane that says nothing keeps the
                # container's sandboxed-only refusal.
                internal_only=config.internal_only,
            ),
            # What bounds the task's cost. Passed rather than left to default, which is
            # the whole point: the engine defaults to six hours, and until this argument
            # existed that default was reachable only by editing Python -- so a task the
            # RFC itself says may run for hours was stopped by its owner's next launch
            # with no operator-reachable way to ask for longer.
            #
            # ``config`` is complete here (``_fargate_config`` yields only complete
            # blocks), and ``is_complete`` already called this same method, so the numbers
            # are ones ``TaskBounds`` accepts and this cannot raise. A block that omits
            # the key produces exactly the engine's own defaults, so the lane's
            # behaviour is unchanged for every operator who does not set it. The
            # population cap has no key at all and always stays the engine's.
            bounds=config.task_bounds(),
        )

    @staticmethod
    def _microvm_engine(*, confirmed_recipient: str = "") -> Any:
        """The MicroVM engine, or ``KeyError`` when the lane is not configured.

        The same ``KeyError`` an unknown id raises, for the reason the Fargate
        branch gives: a caller naming an unconfigured lane and one naming a
        nonexistent lane are in the same position, and a second failure mode would
        ask every caller to learn a distinction that changes nothing they can do.
        """
        config = DefaultRemoteProvisionerProvider._microvm_config()
        if config is None:
            raise KeyError(MICROVM_PROVISIONER_ID)
        # The confirmation is checked against THIS config object -- the same one
        # the spec below is built from -- and not against a later read of the
        # file. ``provisioners()`` published a recipient, the operator confirmed
        # that string, and this is a SECOND read: an edit in between, or one
        # racing a launch whose store checks are still running, means the owner
        # approved one image and key and a different pair would be used. The
        # recipient names exactly those two, which is why it is the thing to
        # compare.
        #
        # Refused when a confirmation was supplied and does not match, and when
        # one was supplied and this config publishes none at all -- an
        # incomplete block answers "" and must not read as agreement.
        if confirmed_recipient:
            current = str(config.launch_recipient() or "")
            if current != confirmed_recipient:
                raise RecipientMoved(
                    f"provisioner {MICROVM_PROVISIONER_ID!r} would launch a crew the operator "
                    "did not confirm: its configuration changed after the recipient was "
                    "approved. Nothing was launched; re-read the lane's recipient and confirm "
                    "it again"
                )
        # circular import: each of these reaches this module through its own graph.
        from kiro_crew.cloud.microvm.engine import MicroVmLaunchEngine
        from kiro_crew.sandbox import require_unaliased_cloud_config

        # The same no-alias refusal the Fargate branch makes, at the same point and
        # for the same reason: an alias on ``cloud.json`` lets a write reach the
        # inode by a name no seal covers, and the field it would reach chooses the
        # image this lane runs and the bucket the crew's home is written to.
        require_unaliased_cloud_config()

        return MicroVmLaunchEngine(spec=config.launch_spec())

    @staticmethod
    def _microvm_config() -> Any:
        """The configured MicroVM block, or ``None``. A read failure is ``None``.

        Read per call and failure-tolerant, both for the reasons
        :meth:`_fargate_config` states: an edit takes effect on the next request,
        and one malformed block must not take the whole provisioner list down and
        hide the ``aws_ec2`` lane with it.
        """
        try:
            from kiro_crew.cloud.config import CloudConfig

            return CloudConfig.load().microvm_config()
        except Exception:  # noqa: BLE001 - a config read must not break the selector
            return None

    @staticmethod
    def _fargate_config() -> Any:
        """The configured Fargate block, or ``None``. A read failure is ``None``.

        Read PER CALL, so an operator who edits ``cloud.json`` gets the new answer
        from the next request rather than the next gateway restart, and a lane
        removed from the file leaves the selector for the same reason.

        A failure returns ``None`` rather than raising because this runs while the
        selector is being built: raising would take the whole provisioner list down
        over one malformed block and hide the ``aws_ec2`` lane too, turning one
        lane's misconfiguration into a Set-up tab that shows nothing.
        """
        try:
            # circular import: ``cloud.config`` reaches this module through its own graph, so a
            # module-scope import here closes the loop; the class note above carries the
            # measured startup cost that makes deferring worth it on its own.
            from kiro_crew.cloud.config import CloudConfig

            return CloudConfig.load().fargate_config()
        except Exception:  # noqa: BLE001 - a config read must not break the selector
            return None
