# Platform Context (Composed Platform Providers)

The `kiro_crew.platform` package defines the **Composed Platform Providers
(CPP)** contract: the seam that lets one core serve both the open-source
edition and an enterprise companion without the core ever importing
enterprise-specific code.

> Authoring note: Kiro Crew is the public edition of this seam. The daily
> de-branding content sync from the upstream authoring home strips the
> enterprise-tinted Defaults (e.g. the internal git host, SSO sandbox dirs)
> down to the public baseline; the enterprise companion re-adds them via overrides.
> The contract (interfaces + consumption-site wiring) is generic core
> infrastructure and survives the sync.

## Model

The core defines a set of **extension points** — interfaces where behavior
differs between editions — and ships a `Default*` adapter for each that
reproduces today's Kiro Crew behavior. An enterprise companion package (module
separate from `kiro_crew`) depends on the public wheel and supplies enterprise
adapters for the same interfaces.

The dependency runs one way: **the companion depends on the core; the core never
depends on the companion.** Because the core ships a default for every
interface, the public edition is complete standalone.

Every extension point is imported from `platform/interfaces.py`, its one import
path. The boot-layer points are defined there; the install / structural points
and the feature apps are defined in `platform/interfaces_structural.py`, and the
runtime-service / frontend points in `platform/interfaces_runtime.py`, both
re-exported by `interfaces.py`. A new extension point goes to the module of its
kind.

The execution catalog reads `ProviderRegistry.agent_runtime_policy(engine_identity)`
through `current_context()` and `safe_context_call` for owner-visible member rows.
The lookup key is the agent the member runs: its `kiro_agent` through
`dispatch_kiro_agent`, so a row that recorded an agent's file name keys on the
name that file declares, falling back to its roster alias when the binding is
empty. Redacted requests neither query nor emit this metadata; template
rows never carry it. The public adapter returns `None`; companion policy is
advisory metadata, not an enforcement boundary or a public picker behavior.
Composition failures propagate, while other lookup failures log at debug and
omit the policy.

## PlatformContext

`kiro_crew.platform.context.PlatformContext` is an immutable dataclass holding the chosen adapter for every extension point, plus four carriers. Boot installs the initial context once; a validated central-governance refresh replaces the active context only to carry a new `governance` value. `policy_distribution.apply_ceiling` performs that replacement through `set_context`, and `governance_generation()` makes dependent profile snapshots refresh rather than serving a profile composed against a retired ceiling:

| Field | Kind | Default adapter | Companion supplies |
|-------|------|-----------------|--------------------|
| `contract_version` | carrier (int) | `CONTRACT_VERSION` | must match core |
| `profile` | carrier (str) | `"standalone"` | `"enterprise"` |
| `cfg` | carrier (`KiroCrewConfig`) | loaded config | same |
| `providers` | adapter | `DefaultProviderRegistry` (the baseline in `agent_sdk/backends.py`; registration is a no-op) | registers an edition backend after the core knows and verifies its routing |
| `publish` | adapter | `DefaultPublishRegistry` (registers the personal cloud drive under `PERSONAL_DRIVE_PROVIDER`; leaves the unnamed default unregistered) | registers enterprise artifact/publish providers |
| `agent_runtime` | adapter | `DefaultAgentRuntime` (`run_first_run_setup`, `works_in_place`, `worker_worktree_subpath`, `prepare_worktree` and `release_worktree` wired; `managed_mcp_servers` **RESERVED**) | extra one-time first-run provisioning; repositories a Bot's worker works in place; a per-worker worktree layout and its setup and tidy-up |
| `agent_executable` | adapter | `DefaultAgentExecutableResolver` (identity) | resolves an edition-managed launcher to its direct executable before core sandboxing |
| `gateway_lifecycle` | adapter | `DefaultGatewayLifecycleProvider` (`restart_launcher()` → `None`; `overnight_target()` and `overnight_busy()` → `""`; `overnight_supported()` → False) | stable absolute launcher for package-manager-owned gateway installs; the version its launcher reaches and the outside work the overnight update waits on (see "Gateway restart launcher") |
| `sandbox` | settings | `DefaultSandboxPolicy` (`_STRICT_DIRS`/`_CC_DIRS`) | additional edition-specific credential dirs |
| `credentials` | adapter | `DefaultCredentialPolicy` (the core credential redaction, `security.redact`; `exempt_exact_hosts()` and `token_param_exempt_url_prefixes()` → `frozenset()`) | internal token regexes + trusted-tenant exempt hosts |
| `security` | **concrete** | `PolicyAuthority()` (baseline only) | `PolicyAuthority(overlay=…)` ADD-only |
| `governance` | **concrete carrier** | `load_security_policy()` result or `None` | bundled Level-1 ceiling |
| `slack_gate` | adapter | `DefaultSlackEnterpriseGate` (default-open) | fail-closed enterprise allowlist |
| `identity` | adapter | `DefaultIdentityProvider` (`sso_status.py` stub; `whoami`/`issuer` **RESERVED**) | enterprise SSO / directory |
| `agent_identity` | adapter | `DefaultAgentIdentityProvider` (disabled: `enabled() -> False`; no workload, no Gateway spec, no tokens). Distinct from operator-SSO `identity`. `IdentityProvider.whoami` / `issuer` stay RESERVED and are not consumed to satisfy this seam. The public edition composes only the Default. | edition workload identity + token vending |
| `embeddings` | adapter | **RESERVED** — `DefaultEmbeddingSource`; the public runtime is the bundled in-process llama-cpp model, so no method is consumed (swap via `embeddings.register_embedding_backend`) | — (slot inert) |
| `mcp_tooling` | adapter | `DefaultMcpToolingProvider` (all methods empty) | enterprise MCP server + skills + provider MCP scopes |
| `agent_catalog` | adapter | `DefaultAgentCatalogProvider` (`builtin_agents()` → `[]`) | edition agent-catalog rows |
| `prompt_sources` | adapter | `DefaultPromptSourceProvider` (`prompt_source_roots()` → `[]`) | edition prompt/SOP roots |
| `skill_discovery` | adapter | `DefaultSkillDiscoveryProvider` (`skill_providers()` → `[]`) | edition skill discovery providers for the multi-provider search |
| `tips` | adapter | `DefaultTipsProvider` (`tips_pool()` → `None`) | the edition's feature-tip pool. The one **REPLACE-capable** seam: a supplied `TipsPool` takes over from the public curated file AND the docs-scan catalog instead of being unioned into them, because a public tip advertises a capability an edition build may not have or may not expose. An empty pool means "this build shows no tips". An optional `TipsPool.weights` (tip id to a finite number above zero, 1.0 when absent) scales how likely the card is to pick a tip, in both its weighted pick and its random explore pick; empty is the uniform pick |
| `denied_rules` | adapter | `DefaultDeniedRuleProvider` (`denied_rules()` → `[]`) | edition denied-command rules that are default-on but USER-DISABLEABLE (distinct from `security`, the un-weakenable overlay floor) |
| `import_sources` | adapter | `DefaultImportSourceProvider` (`import_sources()` → `[]`) | edition onboarding-import sources |
| `capability_manager` | adapter | `DefaultCapabilityManager` (`available()` → `False`) | operations-based external package manager: MCP servers, skills, agent packages, and client plugins |
| `external_access` | adapter | `DefaultExternalAccessPolicy` (`admits_registry()` → `True`; `admits_cloud_deployment()` → `True` except on native Windows, where deploy, pending confirm and verify already answered 400 "use WSL"; there `_cloud_gated` answers 403 `cloud_deployment_denied` on those routes and on the deploy config save and profile add, edit and delete routes) | allowlist installable content to an internal registry; withhold cloud deployment |
| `registry` | adapter | `DefaultAppRegistryPolicy` (public-forge baseline) | internal git hosts |
| `apps_loader` | adapter | `DefaultAppsLoader` (OSS builtins, found by scanning `apps/builtins/`; `bundled_app_names()` is `[]`, so the core names no app) | internal app sources (code-reviewer; team_manager/mimir follow-on) |
| `package_manager` | adapter | **RESERVED** — `DefaultPackageManager`; install hints are inline in `doctor_checks/features.py` (use `CapabilityManager`) | — (slot inert) |
| `knowledge` | adapter | `DefaultKnowledgeProvider` (no extra connectors) | enterprise doc connector (`extra_connectors`) |
| `memory_files` | adapter | `DefaultMemoryFilesProvider` (memory's markdown source text on local disk) | a non-local `MemoryFiles` for memory's markdown source. `memory_files_for` does not catch a provider error: `PlatformCompositionError` propagates and nothing falls back to local disk. Memory's derived state (the FTS index, the SQLite stores, the FAISS vectors) stays local and does not travel through this seam |
| `tunnel` | adapter | `DefaultTunnelProvider` (no-op); the Kiro relay client (`relay_client.provider.RelayTunnelProvider`, behind `platform.bootstrap.LazyRelayTunnelProvider`) instead when `tunnel.relay_enabled` asks for it (`remote_control/hosting.py::relay_requested`: `true`, or unset on a Crew with a personal sign-in, a team key or a workload identity) | internal tunnel supervisor, which the relay client never replaces |
| `telemetry` | adapter | `DefaultTelemetryProvider` (no-op, RUM off; OTLP destinations from `telemetry.otlp_endpoint` and `telemetry.otlp_endpoints`, then the Kiro telemetry destination from `metrics/kiro_export.py`) | RUM/Cognito config + its own OTLP collector |
| `dashboard` | adapter | `DefaultDashboardContributor` (no routes/services, no login handler, no internal-reachable paths, no company sign-in default) | secretary/taskkeeper routes + enterprise SSO PTY login |
| `front_verifier` | adapter | `DefaultFrontVerifier` (`credential_headers()` declares none, `verify()` names nobody), so `signed` mode on the trusted-front port admits no caller. Read per request by `dashboard/trusted_front.py` through `safe_context_call`. The deployment, not the verifier, sets the mode, port, bind address and owner subject (dashboard-token-auth.md, "Trusted-front port") | verifying the credential an edition's own authenticating front sends |
| `jail` | adapter | `DefaultJailProvider` (no-op, never jails) | enterprise process isolation |
| `mobile_connect` | adapter | `DefaultMobileConnectProvider` (personal-install pair: `tailnet_qr` + `login_link` (id == kind by design)) | edition-specific phone-connection methods (descriptor-only `{id, kind}`; minting stays on each method's own endpoint; an empty list hides the dashboard entry; list + mint governed by `capabilities.mobile_connect`) |
| `remote_provisioners` | adapter | `DefaultRemoteProvisionerProvider` (the built-in `aws_ec2` lane backed by `RealLaunchEngine`, the always-listed `aws_lightsail` lane backed by `LightsailLaunchEngine` (an app's pod host; see [cloud: The Lightsail lane](cloud.md#the-lightsail-lane)), **plus a conditional `aws_fargate` lane** backed by `FargateLaunchEngine` that is offered only when `cloud.json` carries a complete `fargate` block, and a conditional `microvm` lane backed by `MicroVmLaunchEngine` offered only when its `microvm` block is complete; id == kind by design for all four) | edition-specific ways to CREATE a remote instance (a managed dev environment, a container task): descriptor-only `{id, kind, label, posix_only, step_labels, confirm_before_launch, pod_transport, billed_to_owner, short_label, attaches, billing, size_shapes, status_cache_secs}` plus a `LaunchEngine` per id (`confirm_before_launch` carries what the operator must see and confirm before that lane may launch -- `POST /api/cloud/launch` requires `confirm_recipient` to equal it, so the requirement is derived from the row rather than hard-coded to one id, and a lane with nothing to confirm leaves it empty; `pod_transport` names what the lane's hosts offer `ctx.hosts.pod`, `()`, `("run",)` or `("run", "forward")`, and the engine's optional `pod_transport` method hands out that `platform/interfaces_pods.PodTransport`, see [cloud: Pods on an app's host](cloud.md#pods-on-an-apps-host); `billed_to_owner`, `short_label`, `billing` (what a machine is billed for) and `size_shapes` (the machine and shape each size key launches; an app is offered each machine once) are plain facts an app's launch dialog reads from `ctx.hosts.providers()`, and nothing in core acts on them; an engine's `provision` and `resume_provision` may take the keyword `lane_state` (`launch_job_model.LaneState`, the lane's durable notes on the job, so a restarted launch resumes from what is done); `attaches` marks a lane whose hosts the owner attaches rather than launches, which `ctx.hosts.launch` refuses `attach_only`, and core adds its own such lane, `ssh_attach`, whatever this provider returns: see [cloud: Attached hosts](cloud.md#attached-hosts)); the core's durable launch job still drives every launch, so cancel, rollback and orphan reaping are inherited rather than reimplemented |
| `cloud_instance_policy` | adapter | `DefaultCloudInstancePolicyProvider` (empty `CloudInstancePolicy`: nothing attached, boundary unchanged) | managed policies an organization requires on every EC2 crew's instance role, plus the `Allow` statements its permissions boundary needs so they are not capped away. Read and validated only by `cloud/host_policy.py`; a descriptor that fails validation refuses the launch, and so does a launch account that holds no policy at one of the ARNs. See `cloud.md` § Security model |
| `feedback` | adapter | `DefaultFeedbackTrackerProvider` (`report_issue_url()` → `None`) | the edition's issue tracker behind **Report a Problem** and `kirocrew doctor`. **REPLACE-capable** like `tips`: a supplied URL takes over from the public pre-filled GitHub bug-report link rather than being appended to it, because that link's query string is GitHub's form. The backend half of the dashboard's `setFeedbackTracker` seam (`website/docs/extension-seams.md` § "Feedback tracker"): the frontend-built links live there; this one is built by the gateway because it carries the bundle's facts |
| `browser_credentials` | adapter | `DefaultBrowserCredentialProvider` (`name()` → `None`; nothing else is called) | session cookies for Kiro's own Chromium on the edition's own domains; applied by the gateway's browser supervisor at every start and when the source or the settings changed before a navigation, never to the person's own Chrome; optional `sign_in_hosts` and `sign_in_for_origin` sign one site in when its page is sent to the edition's sign-in host ([browser](browser.md) § Credentials) |
| `speech` | adapter | `DefaultSpeechProviderRegistry` (no STT or TTS providers, `default_stt()` / `default_tts()` → `None`) | edition-registered speech-to-text and text-to-speech providers and the edition's default choice. **ADD-only**: a registered name joins the built-in `stt.provider` / `voice_reply.provider` sets and can never shadow a built-in, a retired STT name or `off` (boot raises `PlatformCompositionError`). The edition default applies only to an absent key; a stored value always wins. Validation, defaults, STT/TTS dispatch, live dictation and the capability lists route through it (pluggable speech providers RFC, [#22982](https://github.com/kirodotdev/KiroCrew/issues/22982)) |
| `acceptance_checks` | adapter | `DefaultAcceptanceCheckProvider` (`run_acceptance_check()` → exit 2, no report) | the edition's checks behind `kirocrew acceptance-check`, the goal conductor's `edition_check` ([Acceptance check command](#acceptance-check-command-edition_check)) |
| `decision_models` | adapter | `DefaultDecisionModelRegistry` (`entries()` → `()`) | decision models the edition adds to the Decision model list in Settings. **ADD-only**: an entry's id can never be a built-in model's, `none`, `custom`, `clef` or a duplicate (boot raises `PlatformCompositionError`). Config can select a registered entry by the address the owner-only provider route builds and cannot load code ([decisions § 17](decisions.md#17-decision-models-an-edition-adds-platformcontextdecision_models)) |
| `remote_sign_in` | adapter | `DefaultRemoteSignInProvider` (`provider_for()` → `None`) | the bearer the gateway's remote resource holder presents to a remote (`url`) MCP server: a `SignInProvider` (`kiro_crew.mcp_gateway.remote_sign_in`) for the url's exact endpoint (`url_key`). The holder never borrows an engine's OAuth grant: with the Default it presents the entry's own `headersHelper` bearer (run through the sandboxed stdio-MCP launcher, on POSIX hosts only: the holder runs no helper on Windows), and a server with neither is refused (`not_signed_in`) |
| `feature_apps` | tuple | **RESERVED** — `()`; apps register via `apps_loader` (provenance record only) | — (slot inert) |

> `remote_provisioners` note — this seam lets the Set-up tab under Settings →
> Remote Crew offer lanes beyond an EC2 instance in the user's own AWS account:
> `handlers_cloud._engine()` resolves the engine for a `provider_id` through the
> seam (the `state.cloud_launch_engine` hook beside it is a test seam, not a
> contract), so a deployment whose users have no AWS account of their own, or
> whose machines come from a managed dev-environment service, can add a lane
> without shadowing the panel. The seam follows `mobile_connect`
> exactly: the backend contributes descriptors (`GET /api/cloud/provisioners`),
> the frontend draws each `kind` through `registerRemoteProvisionerRenderer()`
> (the `aws_ec2` kind is drawn by the core's own form and cannot be claimed), and
> `POST /api/cloud/launch` resolves the requested `provider_id` against the same
> seam before a job file exists. What the seam deliberately does NOT hand out is
> the launch loop itself: an edition supplies the five-method `LaunchEngine` and
> `cloud/launch_job.py::run_launch` drives it, so one-launch-at-a-time, cancel,
> the two rollback paths and `reap_orphans` apply to every lane. The four step
> KEYS are therefore fixed (rollback branches on them); a descriptor may only
> relabel them. `size_key`, `profile` and `region` are the generic wires: for the
> built-in they are the EC2 ladder, an AWS profile and an AWS region; another
> provisioner reads them as its own shape, credential selector and placement,
> which is why `LaunchJobStore.create()` validates `size_key` against
> `sizes.py` for the built-in id only. The stop/start/delete lifecycle routes
> (`/api/cloud/{tag}/...`) remain EC2-specific: a lane that needs them
> contributes its own through `dashboard.contribute_routes`. No governance scope
> is added here; no lane carries one, and a
> `capabilities.remote_provisioners` row mirroring `capabilities.mobile_connect`
> is the natural follow-up for narrowing the lanes.
>
> The listing has one reader, `platform/provisioner_listing.py::offered_provisioners`:
> the Set-up tab (`handlers_cloud._provisioners`) and `kirocrew setup`'s cloud
> step both call it, so the two cannot disagree about whether the `aws_ec2` lane
> is offered. A degraded seam read falls back to the built-in descriptor alone,
> rows with a blank `id` or `kind` are dropped, and `PlatformCompositionError`
> still propagates. It lives outside the dashboard handler module so the wizard
> can read it mid-prompt without importing the aiohttp and cloud-engine graph.
>
> Contributor walkthrough: [adding-a-remote-provisioner.md](../../guides/adding-a-remote-provisioner.md).

> `external_access` note — three surfaces the core offers unconditionally, none of
> which had a composition point. Two are installable-content registries: skill
> discovery (skills.sh) and MCP server discovery (then only the official registry) hardcoded
> their public provider at registration time, so a managed deployment could not
> restrict where installable code came from without patching the core. The third is
> **cloud deployment**: `kiro_crew/deploy/` provisions S3, CloudFront, IAM roles and
> a reaper Lambda in the operator's own account and carried no capability gate at
> all — `capabilities.publish`, which bounds publish-provider destinations, does not
> reach it.
>
> `admits_registry(kind, name, api_base)` is consulted in both `_build_registry()`
> functions; a refused provider is never registered, so it is ABSENT rather than
> failing per request and no later install path is left to gate.
> `admits_cloud_deployment(target)` is consulted by `deploy/handlers.py`: the read
> at `GET /api/deploy/config` reports `cloudDeploymentEnabled` so the frontend hides
> the console instead of rendering one whose every button 403s (and, when it is
> false, `cloudDeploymentDisabledReason`: `native_windows` or `policy`, which picks
> the banner's explanation), and every mutating
> route is wrapped at registration so a new endpoint is gated by being listed rather
> than by remembering an in-handler check. Read endpoints stay open deliberately —
> a 403 on `config` would leave the page unable to explain itself. The publish
> provider listing (`apps/routes_listing.py`) asks the same question and omits the
> core deploy-web destination when it is refused.
>
> Both decisions take the concrete target as well as a label, because a name is
> self-chosen while the URL or target determines where bytes go; an allowlist pinned
> to the target stops admitting a provider that repoints at a different host.
> `_shared_access.py::admits_registry` / `admits_cloud_deployment` are the single call
> points: they deny on a composed-adapter error (reaching that fallback means an
> operator intended to restrict something), let `PlatformCompositionError`
> propagate, and SEL-audit **both** outcomes — a log carrying only denials cannot
> show whether the permitted path was ever taken.
> `admits_registry` also asks the governance key `external_access.registry_hosts`
> first, on the host of `api_base`, and the edition's adapter only when the key
> admits, so an edition cannot loosen what the operator's policy refuses
> ([governance.md](governance.md#discovery-registries--external_accessregistry_hosts)).

> `registry` note — the public `DefaultAppRegistryPolicy` encodes the
> public-forge baseline and ships no internal-host set. The enterprise companion
> re-adds the internal git host (and any further internal git hosts) via its
> own override.

Core code reads adapters directly when it has the context, or via
`current_context()` for module-level functions (e.g. `hooks.py` deny path).
`current_context()` lazily builds the standalone default if boot has not run.

`installed_context()` returns the INSTALLED context or `None` as a bare
attribute read — it never resolves, never raises, and does no I/O. Use it ONLY
where the answer for "no context" is already the conservative one, because it
skips the config load and entry-point discovery that `current_context()`
performs on every call while unbooted. A caller that must honour a companion's
policy has to go through `current_context()` and take the fail-closed
`PlatformCompositionError`.

Whether the no-context answer is conservative is a property of the CALLER, so
the accessor cannot check it and this paragraph cannot enforce it. Every call site is therefore declared in
`context.PEEK_CALLERS` with that reason, and `test_platform_cpp_seam_coverage.py`
fails the build on an undeclared peek AND on an entry whose call site is gone.
Its entries include the exempt-host lookup (below), `redact_log_via_context`, the
speech-provider, decision-model and `edition_locks.py` policy reads, the Slack worker-stop
admission checks, and `governance_parts/carriers.py::active_policy_distribution`. The gate is a review forcing
function, not a proof — it cannot verify that a written justification is true,
only that one was written where a reviewer will read it.

## Boot sequence

```python
cfg = KiroCrewConfig.load()
ctx = boot_platform(cfg)      # platform/bootstrap.py (idempotent)
```

`boot_platform` is the single idempotent entry point — `cli.main`, `gateway_entry.start` and
`run_gateway` all call it; only the first call resolves the profile and
installs the context. `bootstrap_context`:
1. `build_default_context(cfg, profile=resolve_profile(...))` composes all `Default*` adapters and selects the applicable Level-1 governance ceiling through `load_security_policy`.
2. If profile != standalone: `discover_companion_context` (fail-closed), then validate `contract_version` and the ADD-only security floor.
3. `assert_governance_paths_protected`, `assert_policy_signature_satisfied`, and `assert_profiles_within_ceiling` validate the final context before `set_context`; these gates prevent an agent-writable trust root, an absent required signature, or a profile looser than its ceiling from becoming active.
4. `ctx.providers.register_acp_backends()` once (Default no-op), then
   `agent_backend_governance.narrow_selectable_backends()` applies the
   `agent_backend` governance scope to that registry and re-resolves
   `cfg.agent.acp_backend` when it narrowed anything (best-effort).
5. `ctx.publish.register_publish_providers()` once (Default registers the personal
   cloud drive under its OWN key, `PERSONAL_DRIVE_PROVIDER`, so the destination is
   listed and selectable but does NOT capture the unnamed default — a publish that
   names no destination still resolves `DEFAULT_PROVIDER`, which stays unregistered,
   and gets a 503; a companion edition registers its own destination instead).

Steps 1 to 3 are `_composed_and_checked`, which installs nothing. A process that runs
no boot but reaches the sandbox and redaction chokepoints, a spawned app backend
calling the backend SDK's spawn, git hook, scrub or audit names
([app-kit-platform](app-kit-platform.md) §40, seam level 21), resolves its context
through `resolve_context_unbooted()`: an installed context, or the standalone default
`current_context()` builds, is returned as it is (except the standalone default of a
cache-only process, below); where `current_context()` refuses
(a profile other than standalone with nothing installed), the steps-1-to-3 context is
composed under `_BOOT_LOCK`, so the companion is exactly one boot accepts, and only its
`UNBOOTED_POLICY_SLOTS` (`sandbox`, `credentials`, `security`, `denied_rules`,
`agent_executable`, `governance`) are installed over the public default context: no
edition identity, token-vending, browser-cookie, model, speech, tunnel or remote-launch
provider reaches that process.
Steps 4 and 5 and the STT re-read do not run, so such a process registers no ACP
backend, narrows nothing and registers no publish provider, and `_BOOTED` stays unset:
a later `boot_platform` still boots in full. A refused composition raises
`PlatformCompositionError` and installs nothing. The context it installed is
remembered with a `stat` stamp of the policy's source files (the home policy, the
`KIROCREW_SECURITY_POLICY` file, the central cache document, the admission trust root;
the cache metadata only while the last recompose failed), taken before each compose:
a later call that sees the stamp move recomposes under `_BOOT_LOCK` the same way and
installs the result only when its `governance` differs, so the process's next SDK call
binds a changed ceiling. A refused recompose keeps the installed context, logs one
warning with the exception class only, and is retried when a source file moves again
(while it fails, the cache metadata counts too, so a central source's unchanged poll
retries it, at most once per refresh interval). Since it runs boot's gates, an
unrecoverable profile file makes it refuse, while a gateway adopting a central push binds
the new ceiling (`apply_ceiling` skips that refusal). The standalone default
`current_context()` built is recorded the same way when the process is cache-only
(`policy_distribution.cache_only`: an app backend of a gateway whose ceiling is central),
on its first SDK call, which composes at once because the default may predate it; its
recompose reloads `governance` alone with `load_security_policy()`, as
`build_default_context` does, and runs none of boot's gates (`bootstrap._recomposed`).
`context.is_lazy_default` names that default, and any declared install clears it. A
standalone default that is not cache-only is kept as it is, and so is a backend spawned
while its gateway ran on a local tier: it is not cache-only, so it keeps the ceiling its
first SDK call composed until the app restarts. A context anything else installed is
never recomposed.

The MCP gateway daemon, which runs no boot and no policy refresh, installs no context
at all. Before each shared-backend wrap (`backend._sandboxed_backend_argv`) and each
per-chat copy's wrap (`per_chat_copy.wrap_argv_for_copy`) it calls
`compose_policy_context_unbooted()`, which composes the same policy-only context and
returns it without installing it, and the wrap runs inside `scoped_context(policy)` on
the worker thread that builds it: `current_context()` answers that context there and
nowhere else, so every other reader in the daemon (the telemetry ceiling included)
keeps its own answer and the fail-closed refusal. Inside the scope
`governance_generation()` answers the scope's own value (scopes count down from -1, so
none equals the process's), and `governance_profiles` reads a profile store of the
scope's own (`_store()`, seeded from the process store's snapshot and publishing no
profile generation): nothing cached under the scope's ceiling, the process-wide profile
snapshot included, is served outside it, and a profiles directory that cannot be
enumerated keeps the same last-known-good profiles inside the scope as outside. Nothing
process-wide moves: no generation, no install or invalidation hook. Composed afresh for every wrap, so a
ceiling tightened since (keystone edit, central-policy cache) binds the next shared
backend or copy; a refused composition refuses the share, or the copy's start. Where the process's own context
already answers (booted, installed or the standalone default) it returns `None` and the
wrap runs unscoped, on the process's own state, profile store included.

## Profile resolution

`resolve_profile(cfg, *, entry_points)` precedence (first match wins):
0. An LTS build (`edition.is_lts()`, see [Build-time edition constant](#build-time-edition-constant)) → `enterprise`, before every step below; `KIROCREW_PROFILE`, the marker probe and entry points cannot change it. With no companion installed it boots on the core defaults; an installed companion that fails to compose still fails closed. An `oss` build skips this step.
1. `KIROCREW_PROFILE` env (`standalone` | `enterprise`; the legacy value `amazon` → enterprise; unknown → standalone).
2. Non-empty `kirocrew.plugins` entry-point group (companion installed).
3. Identity signal: a present SSO-marker directory (a cheap stat, no
   subprocess) — **only when the opt-in `KIROCREW_SSO_PROFILE_PROBE` env var
   is truthy**. The legacy name `KIROCREW_MIDWAY_PROFILE_PROBE` is honored too,
   because already-deployed managed launchers set it: dropping it would let an
   enterprise host with the marker but a missing companion resolve `standalone`
   instead of failing closed. `KIROCREW_SSO_MARKER_PATH` overrides the path that
   is stat'd (default `~/.midway`). The probe is OFF by default so a stray marker
   directory left by some other tool cannot force the public edition into the
   `enterprise` profile (which has no companion to compose and would fail-closed
   at boot, bricking every command). A companion's managed launcher sets the
   opt-in.
4. Otherwise `standalone`.

The profile is a **load trigger, not a security decision**: capability comes
from the installed companion, so a spoofed signal at worst loads a stricter
posture on a host that has nothing to enforce it. The core does NOT spawn a
`whoami` subprocess — entry-point presence + the opt-in marker stat cover
the trigger cases; the companion's own identity provider refines the principal
once loaded.

## Fail-closed discovery

`discover_companion_context` (only for non-standalone profiles) looks up the
`kirocrew.plugins` entry-point group via `importlib.metadata`:
- Empty → **raise** `PlatformCompositionError` (refuse to boot with OSS defaults).
- More than one → raise (ambiguous).
- Loads the single entry point (`build_enterprise_context`) and returns its context.

`bootstrap_context` then asserts `contract_version` match and runs
`assert_security_floor` before installing the companion context.

## Level-1 governance ceiling and distribution

`PlatformContext.governance` is the optional Level-1 `GovernanceCeiling` that enforcement chokepoints read through `current_context()`. `governance.load_security_policy` composes a **tier ladder**, highest first: the centrally distributed document, then exactly one of the local sources (an explicit `KIROCREW_SECURITY_POLICY` path, a companion-bundled policy, or the data-home policy). The central document is the authority; every tier below it may only **tighten** it, through the same per-scope AND the profile layer uses. There is no local rollback lever above the fleet: recovery from a bad publication is re-publishing a good document at the source (`governance.md` → "Loading + precedence"). No source leaves editable standalone defaults.

`policy_distribution.resolve_distribution` takes the central source from the `distribution` declaration of the highest tier that made one, or from fleet environment settings when none did, with environment settings taking precedence individually. A declared distribution source cannot carry credentials; request headers remain host-local and `cache_only()` prevents child processes from receiving the means to contact the fleet control plane.

`governance._parse_controls` rejects every unknown governed key, including an unrecognised `sandbox` child. Only documented non-governed sandbox flags are accepted in the reserved internal scope. This fails closed instead of recording a misspelled sandbox floor as a valid but unenforced policy control.

`policy_distribution.load_distributed_policy` serves a validated last-known-good cache when the source is unavailable, and its unavailable disposition decides the no-cache case. `refresh_now` rejects an invalid live candidate and retains the running ceiling; `validate_ceiling` applies the same signature and profile-floor checks as installation before `apply_ceiling` replaces the active context. This asymmetry is load-bearing: a transient outage cannot remove governance, and a malformed central update cannot weaken or interrupt a governed running host.

The cache is covered by `assert_governance_paths_protected` and is therefore part of the sensitive-path trust root: write access would let an agent substitute both policy bytes and provenance. `register_policy_fetcher` is append-only, so an edition can add a transport without shadowing a built-in fetcher or bypassing shared validation and cache handling. `distribution_posture` exposes operational state without returning the control-plane URL or request credentials. `governance_profiles.ProfileStore._ceiling_token` includes `governance_generation()` so a profile snapshot is never reused after `apply_ceiling` installs a replacement ceiling.

## ADD-only security floor

`PolicyAuthority` (concrete class in `security_authority.py`) is the deny-floor
authority. The invariant — a companion may **add** deny patterns but never
remove or weaken the floor — is enforced structurally:

- `is_denied`, `is_denied_synthesized_target` and `effective_patterns` are `@final`. No subclass overrides the
  decision or the union construction.
- The only override surface is the `SecurityOverlay` Protocol, whose
  `extra_deny_patterns()` is **concatenated** to `BASELINE_DENY`. There is no
  method anywhere that subtracts from that union.
- `assert_security_floor(authority)` (run at boot) verifies the authority is a
  `PolicyAuthority` and that it has not overridden the `@final` decision methods;
  it also keeps an `effective set ⊇ BASELINE_DENY` superset check (vacuous while
  `BASELINE_DENY` is empty) so
  a future non-empty static floor is auto-enforced. A weakening companion fails
  composition and boot aborts.
- The actual evaluation (two-pass, git-publish verb anchoring, SEL audit) is
  reused verbatim from `security.is_denied` via the `extra_patterns` parameter.

**`BASELINE_DENY` is `()` — the floor definition.** The built-in
denied-command patterns are **default-ON but user-DISABLEABLE** (Settings →
Security; see `security.md`), so they cannot be an unconditional compiled
`BASELINE_DENY = tuple(security.BUILTIN_DENY_PATTERNS)` — that would re-apply
every built-in inside `PolicyAuthority.is_denied` and make user opt-out inert.
`BASELINE_DENY` therefore narrows to the empty tuple: the static, un-weakenable
OSS floor is empty. The un-opt-out-able floor is supplied dynamically by (a)
the companion's ADD-only `SecurityOverlay` (structurally un-removable via the
`@final` union) and (b) the governance `commands`-scope **pins**
(`resolve_pinned_commands`, applied tightest-wins in `hooks.py` — see
`governance.md`). The disableable built-in rules ride in through the resolved
**effective set** (`denied_regexes`): the hooks layer computes
`compute_effective_denied(...)` and passes it into
`current_context().security.is_denied(target, extra_patterns=…,
denied_regexes=…)`. The always-on keystone denials that are NOT rule-toggleable
(git-publish / protected-branch, exfiltration shapes, sensitive-path) run
unconditionally inside `security.is_denied`, independent of the tiers. A user
opt-out of a built-in is orthogonal to — and can never weaken — the companion
overlay or the governance ceiling: the overlay travels via `extra_patterns` and
is never routed through the opt-out, and a governance pin re-adds a rule the user
disabled.

The enforcement hot path (`hooks.py` tool-deny) reads
`current_context().security.is_denied(target, extra_patterns=…,
denied_regexes=…)`, passing the resolved *effective* denied-command set (enabled
built-ins ∪ user `user_added`, with governance-pinned ids force-re-added) as
`denied_regexes`, on top of the companion overlay (glob tier) and the redefined
empty baseline. A standalone install with no opt-out and an empty overlay
resolves to today's full built-in list → behavior identical for the default
install.

> ADD-only constrains the **contract boundary** (a plugin/companion). It does
> not constrain a user who edits the open source. For managed fleets, the
> enforced controls live at the device/fleet layer (out of scope here).

## Plugin admission control

The structural gates above reject a plugin for being *wrong* (no plugin, bad
contract version, weakened floor). **Plugin admission** (`admission.py`) is the
policy layer that lets a managed fleet reject a plugin for not being *trusted* —
the control surface for a plugin marketplace and a ban capability. It runs
inside `discover_companion_context` **before `ep.load()`** (verify-before-run),
so a rejected plugin's code never executes.

Defense in depth, evaluated by `evaluate_admission(ep, policy)`:

1. **Kill-switch** (`banned`) — a fleet bans a plugin by name; the ban always
   wins, in any mode (R-08 / M-09 remote-disable).
2. **Marketplace allowlist** (`approved`) — when present, only listed plugins
   are admitted. Adding a plugin to the list *is* the marketplace review gate.
3. **Verify-before-run signature** (`require_signature`) — the plugin ships a
   signed `kirocrew_plugin.json` manifest; admission verifies the signature
   against a trust key the **policy** carries (R-11 / M-12 supply chain). POC
   uses HMAC. Production uses an asymmetric publisher key. The signature covers
   a canonical payload (name/publisher/version/capabilities and non-empty
   `config_keys`), so tampering with declared capabilities or config ownership
   invalidates it. A plugin may declare at most 200 non-empty config keys, each at
   most 200 characters long. A malformed or over-limit declaration owns no keys.
   An absent or empty declaration stays outside the payload, which preserves
   signatures generated before `config_keys` existed. After admission succeeds,
   config validation receives the declaration from the same manifest snapshot
   without importing plugin code or reading the manifest again.
4. **Capability ceiling** (`capability_ceiling`) — the manifest declares
   requested capabilities (tools, egress, credential paths); admission rejects a
   plugin whose declared capabilities exceed the fleet ceiling, or that requests
   a capability category the fleet doesn't grant at all.

**Trust-root invariant:** the policy loads from a fleet-controlled source
(`KIROCREW_ADMISSION_POLICY` env path, else `~/.kiro/crew/admission_policy.json`),
**never from the plugin** — a plugin cannot approve, sign, or un-ban itself. The
manifest is read **import-free** from the plugin's installed distribution files,
so plugin code never runs before the decision.

**Default-open / fail-closed:** first-run setup seeds a permissive default
policy (`seed_default_policy`), so a fresh install admits everything
(standalone unchanged). A present-but-unreadable policy fails closed
(enforce + signature + empty allowlist = admit nothing). A rejected plugin
raises `PluginAdmissionError` (a `PlatformCompositionError`), aborting boot.
An ABSENT policy fails closed the same way, and because the first-run seed is
marker-guarded a restart does not re-create it; the rejection therefore carries
`admission.missing_policy_remedy()`: delete the seed marker
(`.migrations/admission_policy_seeded`) to re-seed the open default when the seed
already ran, or fix the data-home write when it never managed to write the file.

Policy shape (`admission_policy.json`):
```json
{
  "mode": "enforce",
  "require_signature": true,
  "require_policy_signature": true,
  "trust_keys": {"p13n": "<publisher key>", "fleet-control": "<issuer key>"},
  "approved": ["enterprise"],
  "banned": ["some-rogue-plugin"],
  "capability_ceiling": {"egress": ["*.example.com"], "tools": ["enterprise-mcp"]}
}
```

**Strict gate-flag reading.** `require_signature` and
`require_policy_signature` are read strictly by `_coerce_flag`: a real JSON
boolean is honoured, an absent key leaves the gate off (the documented
default), and any other present value — explicit `null`, the string
`"false"`, `0`, `1` — is warned about and read as **on**, the fail-closed
direction. A plain `bool()` on the raw value would read any non-empty string
as ON but `null`/`""` as OFF, so a template rendering
`"require_policy_signature": null` would silently disable the gate. Same
strict-read shape as the `boot` gate flags in
[governance](governance.md).

**This policy is also the trust root for the security ceiling.**
`require_policy_signature` (default `false`) additionally demands a *verified*
`identity.signature` on `security_policy.json`, keyed by that document's
`identity.issuer` in `trust_public_keys` (a base64 Ed25519 public key, policy
issuers only) or else in the same `trust_keys` map — one key store, not two. An
issuer with a public key never falls back to its `trust_keys` secret. It is a
**separate** flag from `require_signature` on purpose: a fleet that signs its
plugins has not thereby promised to sign its governance ceiling, and conflating
them would break managed fleets on upgrade. The flag lives here rather than inside
the security policy because a document cannot be the authority on whether it must
be authentic. `canonical_signing_bytes` / `hmac_signature` are shared by both
checks so the two trust roots cannot drift apart. The governance loader reads
these fields through `read_policy_trust_root()` — a **side-effect-free**
reader that records no posture and emits no SEL, because unlike
`load_admission_policy` (once per process at boot) it runs on a repeating path.
See `governance.md` → "Policy authenticity".

> What admission does NOT do: it gates the *plugin contract boundary*, not a
> source-editing user. For a managed fleet the enforced root of trust is the
> signed, fleet-distributed policy + the device layer; admission is the
> in-process enforcement point that consumes them.

## Contract versioning

`CONTRACT_VERSION` bumps on any field add/rename or interface-semantics change.
A companion built against a different version refuses to compose. Because the
companion's `build_enterprise_context` starts from `build_default_context` and only
`dataclasses.replace`s the fields it overrides, any extension point the core
later adds is inherited at its default until the companion writes an override.

**Pinned at `1` pre-launch.** There is no shipped release yet and the companion
is rebuilt in lockstep with the core from the same source, so the
composition-time mismatch guard always compares `1 == 1`. Bumping per-field
would only churn the seam without protecting any deployed companion. Every seam
added pre-launch landed under this same `1`, with no bump:

- the `governance` carrier (the enterprise security ceiling);
- the `agent_executable` resolver (edition-neutral direct-executable resolution
  before the core applies its sandbox);
- the `knowledge` (connector registry), `dashboard` (route/service/login-handler
  contributor), and `jail` (process-isolation) extension points;
- the `agent_identity` slot (`AgentIdentityProvider` — agent workload identity
  and token vending, distinct from operator-SSO `identity`);
- the `front_verifier` slot (`FrontVerifier` — who a trusted front's credential
  names, for `signed` mode on the trusted-front port);
- wiring an *existing* but unconsumed Protocol method into a call site
  (e.g. `ProviderRegistry.create_factory` going live, `AppsLoader` bundling
  feature apps) — no shape change, so no bump regardless;
- adding `TunnelProvider.register_callbacks` / `status_snapshot` when the tunnel
  lifecycle was routed through the seam — a v1 method addition to an existing
  Protocol.

Start incrementing only after the first public release, when a separately-built
companion can pin against a frozen contract.

## Companion packaging

The companion declares (in its `pyproject.toml`):
```toml
[project]
dependencies = ["kirocrew"]

[project.entry-points."kirocrew.plugins"]
enterprise = "kirocrew_enterprise.compose:build_enterprise_context"

[project.scripts]
kirocrew-enterprise = "kirocrew_enterprise.cli:main"
```
The `kirocrew-enterprise` binary sets `KIROCREW_PROFILE=enterprise` and delegates to the
core `main` — the explicit composition-root path that a security review reads.

**The companion's top-level module MUST be named `kirocrew_<edition>`** — lowercase
letters, digits and underscores only, no dots or hyphens. Two matchers identify a
running gateway from its command line and neither can read the companion's entry
points: `port_resolution._gateway_module_roots()` derives the Python side's set
from the installed `kirocrew.plugins` entry points, while the desktop launcher's
`isKirocrewCommand` (`website/electron/gateway-stop.js`) runs in a process with no
view of that Python environment and matches the name against `KIROCREW_MODULE_RE`
instead. Both also require a server subcommand (`gateway`, `dashboard`, `start`)
as the first positional after the module. A companion named outside the
convention classifies as ours on the Python side but as a foreign port holder on
the desktop side, and the app refuses to start on its own gateway's port.

### Acceptance check command (`edition_check`)

The goal conductor's evaluator
(`src/kiro_crew/builtin_skills/goal-conductor/scripts/accept_eval.py`) has one
acceptance kind an edition answers:
`{"kind": "edition_check", "check": "<name>", "ref": "<id>"}`. The core names no
check. It validates both fields, runs one fixed argv, and believes the answer only
when the exit code and the printed report agree. This section is the contract an
edition builds against, and `test/test_accept_eval_edition_check.py` pins it to the
evaluator's own tables.

**Argv.** `kirocrew acceptance-check --json <check> <ref>`, run without a shell.
`<check>` matches `[a-z][a-z0-9-]{0,31}` and `<ref>` matches
`[A-Za-z0-9][A-Za-z0-9._-]{0,127}`, both with `fullmatch`, so neither can read as a
flag. A check that accepts a narrower ref checks it itself and answers exit 4.

**Report.** One JSON object on stdout. Its `check` and `ref` equal the two
arguments, its `verdict` is the one the exit code's row names, and an optional
one-line `summary` becomes the evidence. Anything else (no object, more than one,
another check or ref, a verdict that disagrees with the exit code, an exit not in
the table) reads as `error`.

| exit | report `verdict` | evaluator verdict | meaning |
|---|---|---|---|
| 0 | `pass` | `pass` | the check is met |
| 8 | `pending` | `pending` | not yet; another evaluation may pass |
| 1 | `fail` | `fail` | the work ended without meeting the check |
| 3 | `needs_person` | `refused` | waiting cannot change the answer; a person decides |
| 4 | `error` | `error` | the check exists but could not answer: a ref it does not accept, or its own system unreachable |
| 2 | (none) | `error` | usage: no installed edition provides this check |

Exit 2 has that one meaning. The public `kirocrew` knows no check, so its
`acceptance-check` exits 2 for every name, and an edition exits 2 for a check name
it does not know. An edition does not use exit 2 for anything else; a check that exists and
cannot answer uses exit 4.

**Which `kirocrew` runs.** The argv starts with the bare name, which the operating
system resolves from `PATH` in the process that runs the evaluator. The evaluator
does not look for the gateway's own install, so a `kirocrew` earlier on `PATH` (a
shim beside a virtual environment, say) answers instead. An `error` the evaluator
writes itself names what `kirocrew` on `PATH` is, so that case is visible.

**How an edition provides the command.** The core owns `acceptance-check` and
parses the argv above. After boot it hands `<check>` and `<ref>` to
`PlatformContext.acceptance_checks.run_acceptance_check(check, ref)` and exits with
the code that returns; the adapter prints the report itself. The Default knows no
check: it writes `no installed edition provides the acceptance check '<check>'` to
stderr and returns 2. A companion supplies its own adapter like any other field, so
its checks pass the same `kirocrew.plugins` admission, contract and floor gates as
the rest of it, and it claims no command name. That is how a companion installed
beside the core under its own script name (the `kirocrew-<edition>` shape above)
answers through the `kirocrew` on `PATH`. An edition that already answers the command
in its own `kirocrew` launcher keeps working, because that launcher runs before the
core `main`.

### Distribution build version

A distribution that repackages one core release as several builds of its own
(an enterprise bundle vending `0.6.0.10`, `0.6.0.11`, … of the same `0.6.0`)
names the build it shipped in a `BUILD_VERSION` file placed **beside
`kiro_crew/__init__.py`** at packaging time (declared as optional package data;
absent in this repo and in the wheels it publishes). `kiro_crew/__init__`
resolves it **at import**, replacing `__version__` for every reader — the About
page's version chip (`version_display`), `/api/status`, `/api/health`,
`kirocrew --version`, the diagnostics report, and the governance minimum-version
floor (`update_required`), which a fleet writes in the distribution's build
numbers. Two readers deliberately do not change: the anonymous usage beacon
(`beacon.release` clamps to `major.minor.patch` for cardinality, so a stamped
build sends the same value as its base), and the About page's changelog, where
`changelog.running_release` folds the stamp back onto its three-segment release
so the build marks the `0.6.0` row rather than opening an empty `0.6.0.12` row. Import time is the only point that works:
`dashboard/handlers/updates_verdict.py`, `dashboard/handlers/updates_check.py`,
`dashboard/ws.py`, `config/loader_document.py` and
`cli_server.py` bind `from kiro_crew import __version__` copies that nothing
later can reach, so this is deliberately not a `PlatformContext` field — a
context is composed after those imports.

A file in the package rather than an environment variable, on purpose: the
version feeds an enterprise ceiling (the minimum-version floor) that the local
operator must not be able to weaken, and an env var is theirs to set. The file
sits in the same site-packages tree as the code and carries exactly its trust —
whoever can write it can write `__init__.py` — so it adds no bypass the bytes did
not already have, and it is the same model the release lanes use when they
rewrite the version literal for a nightly or insider build. Being in the bytes,
it is also what a shadow-venv probe or any fresh interpreter naturally reports.

Fail-closed on shape: only the core base itself, or the base followed by exactly
one `.N` ASCII-numeric segment over a bare numeric base, is honoured (the read is
capped, and an oversized, undecodable or unreadable file falls back to the base).
A different base, a prerelease stamp, a non-numeric or second segment, or a
suffix over an `rc` / nightly base is a build this core is not; it is ignored
with one warning and the base stays, so a process can never claim bytes it does
not run. The contract is the file — its name and that shape — not a Python API;
the helpers in `kiro_crew/__init__` are private. The accepted shape parses as a
PEP 440 release wherever the version is compared (`_is_newer` orders `0.6.0.12`
above `0.6.0` and below `0.6.1`; `release_channel.channel` still reads
`stable`), and `base_version` — the stable-channel display fold — preserves the
stamped string, which is what lets the chip show it. The one reader that does
NOT take the stamp's word is the bug-report resolver
(`release_channel.provenance`, behind `kirocrew doctor --bundle` and the
dashboard's Report-a-problem link): because this rule admits a stamp only over
a bare base, a stamped build has by construction lost whatever prerelease
marker the release pipeline wrote, so the stamp claims no lane there — a
prerelease marker in the installed distribution's metadata version (which the
stamp never rewrites) or the `channel` record decides, and with neither the
report says `Not sure` rather than Stable. The public `version` field is the
release the stamp is a build of (`changelog.release_of_build`); the evidence
the resolver weighed stays in the private bundle, where `versions.txt` and
`manifest.json` both record the raw stamp (`kirocrew_version`), the folded
release (`release`), the distribution's metadata version
(`distribution_version`), the proven lane (`channel`, `unknown` when none) and
the `channel` record (`channel_record`) — the manifest spells a silent source
as JSON `null`, the text file as `unavailable` / `absent`. `collect_bundle`
resolves the provenance exactly ONCE, before it writes the first member, and
keeps that snapshot on `BundleResult.provenance`: `versions.txt`, the manifest
and the issue link are all written from it, and the terminal link `kirocrew
doctor` prints afterwards reads the same field rather than resolving again.
The resolver reads host state that can change mid-collection — the dashboard's
`set_release_channel` rewrites the `channel` record on the event loop while
the collector runs in a worker thread — so a per-member read could leave one
bundle with a `versions.txt` and a `manifest.json` that disagree about the
lane, beside a link that explains neither (pinned by
`test_one_bundle_is_written_from_one_resolution`).

Update lane. A distribution owns its own update path, normally the command
provider selected by `check_command` / `apply_command` update pins, which never
consults the public release feed. Should a stamped build reach the feed check,
`channel_move_pending` compares by **release** (`changelog.release_of_build`
folds `0.6.0.12` to `0.6.0`), so a stamped build on the lane that shipped its
release is on that lane, not permanently "ahead" of it; the `update_available`
verdict needs no fold (`0.6.0` is not newer than `0.6.0.12`). The wheel's
dist-info metadata is not touched by the stamp — `pip` and `importlib.metadata`
still report the base — so a downstream that builds its own wheel and needs
those to differ must bump its own project version as well.

### Build-time edition constant

`kiro_crew/edition.py` holds `EDITION`, one of `EDITIONS = {"oss", "lts"}`, and `is_lts()`. The checked-in value is always `"oss"`. A packaging build picks the value: `make wheel|backend-bin|desktop EDITION=lts` (only a command-line `EDITION=` counts, an exported shell `EDITION` is ignored, even under `make -e`, because the edition variables are `override`; without it, Make takes `KIROCREW_BUILD_EDITION` from the environment, else `oss`; both set and different is refused) passes it as `KIROCREW_BUILD_EDITION` to `setup.py`'s `build_py`, which rewrites the `EDITION` line in the BUILT copy only, through `kiro_crew/_edition_stamp.py`. The same variable works for a direct `python -m build` or `packaging/build-desktop.sh` run. An unknown value fails the build (Make checks first with an exact match, so `%` wildcards are refused; `build_py` checks again); an editable install (which `make.ps1 wheel` runs as a prerequisite) stamps nothing, since it runs the `oss` source tree, but still refuses an unknown value. The stamp is rewritten on every build, `oss` included, so a reused `build/` cannot carry an old LTS stamp into a default build.

Runtime code reads only the module constant, never the build variable or a config file, for the same reason as `BUILD_VERSION`: an installed build's edition is part of its bytes, not something the local operator sets. Read it at call time (`edition.is_lts()`), not as a `from kiro_crew.edition import EDITION` copy, so tests can flip it with `monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")`. Its readers are `resolve_profile` and `kiro_crew.edition_locks` (below). In `resolve_profile`, an LTS build always resolves the `enterprise` profile, so `PlatformContext.is_enterprise` stays the single property callers read and the edition only feeds it. An LTS build with no companion installed boots on the core defaults under the enterprise profile, so every LTS gate stays on (`bootstrap._lts_on_core_defaults`, RFC D1). An installed companion that is broken, rejected, ambiguous or contract-mismatched still fails closed (`discover_companion_context` or `_checked_companion` raises), and in an LTS build an entry-point scan that cannot read the metadata raises instead of reading as no companion. No environment variable or config changes the profile or the edition. An `oss` build resolves exactly as before. Tests: `test/test_edition.py`, `test/test_platform_context.py::TestLtsEditionProfile`, `test/test_platform_context.py::TestLtsBuildWithoutCompanion`, `test/test_enterprise_policy_fetch.py::TestBootWithoutCompanion`.

#### Local switches with no governance key (`edition_locks.py`)

[rfc-crew-lts-edition](../../request-for-change/rfc-crew-lts-edition.md) D3: in an LTS build only the remote policy can turn a control on, and local config, environment variables, profiles and dashboard settings may only narrow it. A control with a governance key gets that from the evaluator. A control with no key cannot be turned on by any remote rule, so its local switch is ignored: `kiro_crew/edition_locks.py` lists each one in `UNKEYED_LOCKS`, and the feature calls `local_enable_locked(<id>)` where it reads its own switch. The call returns `False` on `oss`, so nothing changes there; on LTS it returns `True` and logs one warning per control. A later change that adds a real key for a control replaces its row with a governance check.

| Control id | Local source ignored | Read site | Setting API |
|---|---|---|---|
| `tunnel` | `tunnel.enabled`, `tunnel.relay_enabled`, `slack.use_tunnel_url` | `dashboard/server_runtime/tunnel.py::_start_aea_tunnel` (the edition's own `TunnelProvider` is not a local source); `dashboard/server.py::start_dashboard`, which builds the app's `RelayIngress` off there; `platform/bootstrap.py::_public_tunnel_provider`, which never selects or imports the relay client there; all three read the relay switch through `edition_locks.py::relay_selected`; `dashboard/urls.py::slack_tunnel_opt_in`, read by `tunnel_origin_if_opted_in` and by `send_dashboard_link` before its on-demand `ensure_available()` door, so Slack links stay on the local origin | `GET /api/config/schema` marks all three paths `lockedByPolicy` |
| `telemetry.otlp_hosts` | `telemetry.otlp_endpoint`, `telemetry.otlp_endpoints` | `metrics/provider.py::_edition_locked_view`, read by `_otlp_destinations` and `otlp_egress_active` before any provider sees the config (an edition provider's own destinations stay) | `GET /api/config/schema` marks the path `lockedByPolicy` |
| `developer_mode` | `KIROCREW_DEV_MODE` (and the `-dev` home suffix for the update simulator) | `session_environment.py::session_environments_enabled` (remote placement stays off) and `dashboard/routes/system.py` (`POST /api/update/simulate` is not registered) | none; an environment variable has no setting API. The flag's on-loop persistence strictness only raises more, so it is left as is |
| `feature_previews` | `dashboard.feature_previews` and every path under it (RFC D12); `agent.kas_workflows`, the Kiro Workflows preview | `edition_locks.py::feature_previews`, read by `edition_locks.py::freeze_runtime_fabric` (through `preview_on`) and, for the frozen value, `edition_locks.py::runtime_fabric_on`, which also reads off on LTS whatever a parent passed; read by `connections/crew_oauth.py::enabled`; `kas_workflows/engine.py::kas_workflows_enabled`, the one gate of every Kiro Workflows surface; the same lock (`local_enable_locked("feature_previews")`) keeps the out-of-date Dashboard field mark and its wake off (`dashboard_agentic.py::stale_fields_enabled`), which every other build runs with no switch; `dashboard/handlers/core_config_view.py::_config_body` reports them `{}` on `GET /api/config/kirocrew` and every PATCH reply; the dashboard reads every `mc-preview-*` flag off and refuses to set one (`website/src/utils/previewFlags.ts`), and keeps conductor mode off, as it was while a preview, including before the lock is known on an uncached browser (`website/src/lib/crewMode.ts::crewModeEnabled`, `website/src/utils/editionLocks.ts::featurePreviewLockKnown`) | `GET /api/config/schema` marks every preview path `lockedByPolicy`; the dashboard takes its preview lock from that (`hooks/usePreviewFlagServerSync.ts::applyConfigLocks`) |
| `debug_tools` | Settings > Developer > Debug tools and its `mc-scroll-inspector` and `mc-slow-frame-log` keys (RFC D12) | dashboard only: `pages/settings/DeveloperPanel.tsx` drops the page, `pages/DeveloperPage.tsx` sends the old link to the first page, `dev/scrollInspector.ts` and `dev/slowFrameLog.ts` read off. No gateway route | `locked_controls: ["debug_tools"]` on `GET /api/config/kirocrew` and every PATCH reply, a field only an LTS build sends |
| `trusted_front` | `KIROCREW_TRUSTED_FRONT_MODE` | `dashboard/trusted_front.py::load_settings`, read once at gateway start: the settings read as off, so no trusted-front port is opened (see dashboard-token-auth.md, "Trusted-front port") | none; an environment variable has no setting API |

The update channel left this table when it gained its key, `updates.channel` (see governance.md, "Update pins"): an LTS build follows `lts`, its own channel, whatever the policy pins (RFC crew-lts-edition D11), and still ignores `$KIROCREW_HOME/channel`.

Each locked config path is in `CONFIG_PATH_LOCKS`, or (for the preview switches) matched by its `dashboard.feature_previews` prefix in `config_path_locked`, which the schema endpoint reads. The dashboard shows a "Locked by policy" badge beside a schema setting reference with `lockedByPolicy` (`settingRef/SettingRef.tsx`) and beside the computer-use toggle, which it greys out, when its GET carries `locked_by_policy` (`settings/ComputerUsePanel.tsx`). A lock no enterprise policy term can lift names the edition instead of a policy: `edition_locks.locked_by_edition(scope)` is true in an LTS build when no `enterprise_policy_translate.MANAGED` row lands on or inside the scope, every schema `lockedByPolicy` path belongs to an `UNKEYED_LOCKS` control and so always reads as the edition's, and the computer-use and credential-redaction GETs add `locked_by_edition`; the badge then reads "Not available in this edition". A new `MANAGED` term flips the wording back with no other change. A write of a `CONFIG_PATH_LOCKS` value is still stored and is ignored on read, so a saved setting never loops on an error. A preview path is refused instead: `PATCH /api/config/kirocrew` answers 409 `locked_by_policy` and a change card does not offer it, because the dashboard draws no switch for it to save from. A value written another way is still read as off. Tests: `test/test_lts_unkeyed_locks.py`, `test/test_lts_edition_lock_notice.py`, `test/test_lts_feature_previews_off.py`, `website/src/test/ltsFeaturePreviewsOff.test.tsx`.

### LTS gate (login half)

The second reader of `is_lts()` is the LTS gate ([RFC](../../request-for-change/rfc-crew-lts-edition.md), "LTS gate"). `kiro_crew/lts_gate.py` holds `LtsGate`: open, or closed while any reason holds it (`close(reason)` / `clear(reason)`, each concern clearing only its own reason; `status()` returns `open` plus the reasons). An LTS build does not start without a login or without its governance rules (`kiro_crew/lts_boot.py`). Every check reads one sign-in (RFC D4, `kiro_crew/lts_sign_in.py` `select`): Crew's own vault sign-in, the only source today. No vault entry is not signed in; a lapsed entry is not signed in but still names its account. `kiro-cli whoami` is not the LTS gate. The resolver does not read the edition; the enterprise wiring calls it. The rules fetch reads it first, so in `cli.main` the sign-in check and the fetch are one step inside `boot_platform`, before any port binds. A `PlatformCompositionError` from `boot_platform` in `cli.main` or `run_gateway` goes to `refuse_policy_boot`, which prints what failed and a fix sentence picked from the recorded cause (no sign-in names `kirocrew kas login --provider idc ...`; unusable, unreachable, refused, not eligible, account changed, bad rules) and exits 1. `GatewayOrchestrator.run` and both server entrypoints call `require_kiro_login`, which re-checks the same resolver (a plain store read) and does the same on a refusal. Both run before the HTTP server binds, so a failed boot never serves the gateway (the one exception, a signed-out `gateway` start, is the sign-in-only app below); the desktop app shows that stderr in its start-failure window's log pane. Those checks run before the bind with their own limits (vault refresh 30 s, policy fetch 10 s), so an LTS desktop build waits that much longer for its local gateway: `packaging/build-desktop.sh` stages `website/electron/EDITION` from the same `KIROCREW_BUILD_EDITION` stamp (LTS only), `website/electron/edition.js` reads it, and `gatewayWaitTimeoutMs` adds 80 s for a spawned local gateway. An `oss` desktop build stages nothing and keeps its 120 s wait for a spawned local gateway (30 s for a connection tab). Both gateway entrypoints then call `install_lts_gate` (`dashboard/lts_gate_middleware.py`), whose login source is `SignInLoginSource`, the same resolver; in an LTS build it puts a gate on the app that starts OPEN, refuses to install when the resolver finds no sign-in, and an `oss` build gets nothing. `LoginWatch` keeps `login_required` in step with the sign-in while the gateway runs: `SignInLoginSource.login_verified` re-reads the vault store off the loop, and a refusal or a read that raises answers signed out. It checks at once on startup, then every 5 s while closed and every 60 s while open (a close wakes a watch sleeping its open interval, so it moves to the closed cadence at once), so a new sign-in reopens the gate within one 5 s check. A check also fails when the sign-in names an account other than the one the account lock pinned. While signed out the source reads the store on every check; while signed in it reads again once the last read is 60 s old, whatever the watch's budget. Each request also reads the latched `authenticated` verdict, which only ever closes the gate. An ACP auth failure (`mark_signed_out`) does not reach the gate directly: the resolver reads stores, not the issuer. A vault sign-in whose access token has expired and whose refresh the issuer refused (`TokenStore.refresh_rejected`) is unusable, so the gate closes on it; saving a new sign-in clears the marker. Only the watch's check reopens it. An LTS build never assumes readiness: `KiroPrerequisiteService` drops `assume_ready` (`--test-mode`) there, so test mode cannot open the gate without a probe. `kirocrew doctor` prints a `sign-in:` row in the Platform block of an LTS build (`lts_sign_in.describe()`), a refusal counting as a blocking issue. A signed-out `gateway` start serves the sign-in-only app instead (below).

While closed (a login lost or expired while running), the gate middleware (inserted right after token auth in both chains) serves only `ALLOWED_WHILE_CLOSED` (method-scoped: the login status `GET /api/kiro-prerequisite` and its two owner-only remedies `POST /api/kiro-prerequisite/repair-specs` and `/update-cli`, the session-cookie routes `GET /api/auth/me` and `POST /api/auth/refresh`, session revocation `POST /api/auth/logout` and `POST /api/logout`, `GET /api/token/local`, the `/api/health|live|ready` probes, `POST /api/shutdown`, and the shell's static files) and answers a SPA document navigation with the static shell. Every other request, an unknown route and any WebSocket upgrade included, is refused 403 `lts_gate_closed` with the `reason`; under `/v1/`, except the frozen `/v1/chat/completions`, the refusal has the Crew API's error body, `X-Request-Id` and `Crew-API-Version` instead, and no `reason`. Closing the gate also closes every connection that carried a gated request while it was open (tracked per connection until it closes, since aiohttp sends a returned response such as a download after the middleware returns). While closed, `GET /api/kiro-prerequisite` and both remedy POSTs (the dashboard caches each as its status) report `lts_login_required: true` and `initial_setup_complete: false`, and `KiroPrerequisiteGate` skips every bypass that would render the app (`ready`, an established install, another usable harness), so its first-run screens run in order: a missing CLI or a sandbox refusal shows its own remedy, then the sign-in step; the other-agents picker, which writes config, is hidden. That applies until the app has first been shown: a relock of a dashboard already in use keeps the app mounted and on screen, its requests refused until sign-in, and adds `KiroPrerequisiteRelockNotice` beside it: a display-only card (`pointer-events-none`, nothing focusable, no handlers, so it cannot reach an open dialog or popover) in the local pane's overlay container, saying to run the gateway's `lts_sign_in_command` in a terminal: the status carries it while the gate is closed, and it is `kirocrew kas login --provider idc ...`, because the gate reads Crew's vault sign-in (a non-owner is told to ask the owner). A first-run (never shown) closed gate renders `LtsSignInRequired`, the same command with a copy button and Check again, and no kiro-cli install or sign-in step. The dashboard's own vault sign-in routes (`/api/kas-login/*`) stay outside `ALLOWED_WHILE_CLOSED`, so recovery is that CLI command; on-screen sign-in is the signed-out sign-in screen task. A gateway that sends no `lts_sign_in_command` keeps the older `kiro-cli login` notice. The status poll clears it once the gate reopens. A managed MCP server whose tool-policy read meets that 403 records `gateway_locked`, which is in `mcp_shared_policy._UNRESOLVED_REFUSES_CALL`, so its tools refuse the call rather than drop the operator's exclusions. The on-disk marker is untouched. `test/test_lts_gate.py` walks the dashboard and MCP route tables and pins which registered routes stay open. A governance fetch failure at boot exits (above); a failed refresh while running is meant to close the same gate under its own reason, and that is not wired yet. Tests: `test/test_lts_boot.py`.

#### Sign-in-only app (RFC D5)

A `gateway` start with nobody signed in, or with a sign-in that has lapsed (expired and cannot be renewed), does not exit at once (`cli._serve_sign_in_first`, `kiro_crew/lts_signin_gateway.py`). It applies when `boot_platform` failed with recorded cause `CAUSE_NO_SIGN_IN` or `CAUSE_SIGN_IN_UNUSABLE`, or when `boot_platform` passed (rules from the cache) and `require_kiro_login` refused before the bind: it raises `lts_boot.SignInRefused` (still `SystemExit(1)`), and `cli._sign_in_after_refusal` opens the screen once the gateway has unwound and released its lock, so a start that is signed in pays no extra read; in both cases only while `signed_in()` (the resolver's `select`: "no sign-in", or a selection whose `problem` is set, reads as signed out) finds no usable sign-in. A sign-in that can still renew counts as signed in, so a refresh that failed for another reason (the network) exits as before. A kiro-cli sign-in with no profile beside an empty vault is "no sign-in" (`lts_sign_in._select`), so the screen opens and signing in to Kiro Crew fixes it. An unreadable vault, a vault sign-in with no profile, two accounts, any other composition failure, `--test-mode`, `--json-ready` or `--headless`, and a process inside a Crew agent sandbox all exit as before. The app is a separate aiohttp application bound to `127.0.0.1`; for a gateway the desktop app spawned (`KIROCREW_DESKTOP_GATEWAY`, set by `website/electron/gateway-supervisor.js`) it also binds `::1` when it can, publishes one in-memory secret as `run/gateway-<port>-<address>.secret` for each address held (withdrawn when it stops), and serves `GET /api/token/local` (loopback, that secret and the host-process check; 503 off the desktop app), so the window mints its token as it does for the dashboard. Every token that route mints carries the `boot` claim (`boot_id.BOOT_BOUND_LOCAL_MINTS_KEY`). The second listener, the sidecars and their Windows guards are the dashboard's own `listener_claims` functions run on a state of the sign-in app's own (`_start_secondary_loopback_site`, `_note_listener_sidecar`, `_republish_listener_sidecar`, `_arm_listener_guard`, `_arm_secondary_listener_guard`, `_withdraw_listener_sidecar`), with each guard armed right after its listener starts and before any sidecar write (a closed primary stops the sign-in screen with its refusal; a closed second listener is dropped and gets no sidecar, so the window falls back to the link), and each claim reconciled with `_reconcile_listener_publication` once written, so a lost listener behaves as it does in the dashboard; a listener-lost exit the guards request is read off `shutdown_event` in the sign-in wait and ends the process with `LISTENER_LOST_EXIT_CODE`. When both families are published the desktop gateway prints no link and opens no browser; when they are not (no `::1` here, or a file not written), the window cannot mint, so it prints and renews the link as a browser start does and opens the browser though the desktop app passes `--no-open`; after a usable sign-in the status carries `lts_restarting: true` instead of `lts_start_command`, the page shows its spinner, and the process exits `SIGNED_IN_RESTART_EXIT_CODE` (79), on which the supervisor respawns the gateway and reconnects the main window (`gateway-supervisor.js` `restartExitedGateway`). It composes no platform and starts no agent, cron, channel or session. Its routes are an allow-list (`ALLOWED_ROUTES` and the `/assets/` and `/fonts/` prefixes): the SPA shell and its static files, `/api/theme/boot`, `/api/health` and `/api/live`, a synthetic `GET /api/kiro-prerequisite` carrying `lts_sign_in_only: true`, `GET /api/token/local`, and Crew's own sign-in `GET /api/kas-login` and `POST /api/kas-login/{device,poll,cancel}`. The outermost middleware answers 404 to anything else, WebSocket upgrades included. The dashboard's deny-audit, Host, CSRF and token middlewares follow, and the sign-in handlers keep their owner check. `POST /api/kas-login/device` accepts only `provider: "idc"` (400 `organisation_sign_in_required` otherwise), since a personal account has no organisation profile; the browser-redirect flow and sign-out are not served. The gateway prints a `http://127.0.0.1:<port>?token=` link and opens it unless `--no-open` or `dashboard.auto_open_browser` is off, or the shell is a headless remote one (SSH or Session Manager, `dashboard.urls.is_remote_session`; no `DISPLAY` or `WAYLAND_DISPLAY`; not macOS), which the opener thread (`_open_browser`) checks after the app listens. A link is accepted only within `LINK_WINDOW_SECS` (5 minutes), so while nobody has signed in the app prints a fresh link 30 s before the last one stops working (it does not open the browser again). `KiroPrerequisiteGate` renders `KasLoginGate organisationOnly` (Company SSO alone, already open). A lapsed sign-in is still stored, so `GET /api/kas-login` reads it as signed in; the synthetic status therefore carries `lts_sign_in_lapsed` (read once when the app starts), and the page passes `startInReauth` so the form opens over it. Once `signed_in()` sees a sign-in, the synthetic status carries `lts_signed_in_restart: true` and the page shows "Signed in. Start Kiro Crew again."; the app waits up to 15 s for that read, stops and closes its socket. A sign-in the next start could not use (lapsed, no profile, unreadable; `lts_sign_in.resolve`) exits with its own cause instead; otherwise it prints the same line with the start command and exits 0. The sign-in link carries the `boot` claim, so its session dies with the process and no other session is revoked. The app holds the data home's `GatewayLock` while it serves. No gateway starts in that process, so no listening socket is handed from the sign-in app to a gateway: the next start loads the rules with the new sign-in on the normal path. Tests: `test/test_lts_signin_gateway.py` walks every dashboard and MCP route and asserts each one off the allow-list answers 403 or 404, with and without the owner token.

#### Organisation-only sign-in in the running app

Once an LTS gateway is up, every surface that starts Crew's own sign-in offers and accepts Company SSO alone, as the sign-in-only app does. A Builder ID or social sign-in saved in the vault would become the one LTS sign-in, which `lts_sign_in.select` then refuses (a Builder ID one stores no profile: `not_eligible`), so the gate would close on the whole dashboard with no sign-in route left open. The rule is `lts_sign_in.provider_eligible(provider, policy)`: only `ORGANISATION_PROVIDER` (`"idc"`) under the LTS policy, any provider under `oss`. `POST /api/kas-login/device` and `POST /api/kas-login/loopback` answer any other provider with 400 `organisation_sign_in_required` before a sign-in starts. `GET /api/kas-login` carries `organisation_only: true`, and the sign-in chooser (`KasLoginGate`, its Settings card included) then shows the Company SSO form alone. `kirocrew kas login` exits 2 for any other `--provider`, its default `builder_id` included, and names the Company SSO command. An `oss` build is unchanged. Tests: `test/test_kas_login_api.py`, `test/test_cli_kas_login.py`, `website/src/components/KasLoginGate.test.tsx`.

#### LTS hardcoded Red controls (`edition_locks.py`)

The LTS edition RFC ([rfc-crew-lts-edition](../../request-for-change/rfc-crew-lts-edition.md), appendix "Red") lists controls governance cannot reach. An LTS build hardcodes them at each feature's own on/off read through the same module: `locked_off()` is true in an LTS build; `follows_policy(decision)` serves the rows the RFC writes as "follows `<key>`; off by default" by accepting a permit only when the policy layer gave it (`layer` `policy` or `both`, not `default` or a `profile` alone); `sandbox_mode_floor()` / `unsandboxed_exec_floor()` are the one sandbox floor. An `oss` build passes every site unchanged. Which policy tier may widen a key (remote versus a local `security_policy.json`) is the RFC's D3 work, not these helpers.

| Red control | LTS behaviour | Where |
|---|---|---|
| Hooks by name | Follows `capabilities.script_hooks`, off by default: no script hook runs and no user kiro hook is installed (asked on the host key) until the policy enables it; once on, its `events` list (if named) also drops the user kiro hooks of each refused event | `hook_runtime/governance_gate.py::_script_hooks_capability_denied`, `agent_materialization/kiro_hooks.py::_user_kiro_hooks_locked` and `_drop_refused_kiro_hook_events` |
| Webhooks by source | Follows the `webhooks` scope, off by default (baseline): a source runs only when the policy names it, whatever the stored switch says | `webhook_sources.py::source_refusal`, asked by `webhooks.py::WebhookTokenStore.is_switch_on` (`/api/hooks/agent` and `/api/hooks/send`, source `agent`) and `webhook_sources.py::app_source_refusal` for an app declaring `permissions.webhookSource` (source: the app's name; Ops Mission Control's `/webhook` ingress is `ops-mission-control`) |
| Signed extensions only, Extension versions | Follow install: `capabilities.extension_install`, off in the baseline, so both are off until a policy turns install on (see `docs/system-specs/modules/governance.md`, "Extensions, app versions and developer mode") | `platform/capability_bound.py::BoundedCapabilityManager` install ops and `sync_plugins` |
| Workload identity, Identity settings | `capabilities.agentcore` off: no posture, Gateway URL or workload name | `platform/governance_parts/carriers.py::agentcore_posture` |
| Content sent to external decisions | Never sent to hosted Jev, to a host under its domain, or to an endpoint written by hand, whatever any tier says (RFC D13). The baseline turns `capabilities.decisions` on with a `providers` allow list of the local presets, `sagemaker` and `clef` (Clef's exact documented address and model only), so those follow the row and a policy deny turns them off; the owner's consent is still needed. The wake judge falls to its LLM lane when the configured endpoint is refused. Each refusal is audited | `decisions/capability.py::edition_refuses`, `::targets_denied`; `platform/governance_parts/baseline.py` |
| Managed update commands | Off; the built-in updater path applies | `platform/update_provider.py::resolve_provider` |
| Minimum sandbox level (Green since RFC D7; this local lock stays) | a requested `off` tier is clamped to the shipped default before the governance floor, and a declared `sandbox_allow_unsandboxed_exec: true` reads as the platform default; tighter values still apply | `edition_locks.py::sandbox_mode_floor`, read by `sandbox_tiers.py::_clamp_sandbox_mode_to_floor` (the clamp every spawn path shares); `edition_locks.py::unsandboxed_exec_floor`, read by `sandbox_unavailable.py::_allow_unsandboxed_exec` (the one unsandboxed-exec gate) |

RFC D7 moved "Minimum sandbox level" to Green: the organisation's `crew_sandbox_min_level` can now raise the floor (`enterprise_policy_translate.sandbox_floor`, see `governance.md`), and the local lock above still keeps a local `off` from going below Crew's default. Session runtimes, KAS spend cap, boot requirements and image share/copy have no code here: the RFC records that Crew cannot handle them. Tests: `test/test_edition_red_controls.py`.

## Runtime Fabric switch

`edition_locks.runtime_fabric_on()` is the Runtime Fabric switch. The gateway freezes it once at start (`freeze_runtime_fabric`, see config.md, `dashboard.feature_previews.runtime_fabric`), and an LTS build reads it off. The contract is that **with the switch off, Kiro Crew is main**: the same code paths, served settings, texts and test results as the main commit the branch was cut from. The switch-on code lives beside main's code and is reached only through a read of the switch. This section names the parts of that contract and the guards that hold it. The guards are `scripts/rf_switch_guards.py` and its siblings (`rf_switch_guards_g3.py`, `rf_switch_guards_g4.py`, `rf_switch_guards_merge.py`, `rf_switch_guards_repin.py`, `rf_switch_guards_rows.py`, `rf_switch_guards_settings.py`, `rf_switch_guards_twins.py`, `rf_switch_guards_ungated.py`), their data is `test/runtime_fabric_guard_data.py`, and their tests are the `test/test_runtime_fabric_*` files. Every guard failure message names this section. A static pin prints it in the failing test's captured output, because the caller's assert fails after the pin returns.

### Seams and twins

- **A seam** is a main function that reads the switch: `SWITCH_SEAMS` in the guard data lists each one with its lane. A seam does main's work when the switch is off and calls the switch-on code when it is on. A function that reads a stored copy of the switch (`SWITCH_COPIES`) or that a ruling pins (`OFF_PINNED`) counts as a seam for Guard 4.
- **A fabric-only module** (`FABRIC_ONLY`, mostly `*_fabric.py`) holds switch-on code only. Main's code imports one only inside the on branch of a switch read, or of a call to a switch proxy (`SWITCH_PROXIES`: a function that is False or None off, such as `edition_locks.limit_lifted`).
- **A twin** is a function in a fabric-only module written from another function: the switch-on copy of its logic. `test/runtime_fabric_twin_sources.tsv` lists each main function a twin was written from, and `test/runtime_fabric_twin_own_sources.tsv` each function of the branch's own that one was written from (see "Twin pins").
- **Moved code** is main's code in a new module, so that a switch-on copy or a line cap could stand beside it. It runs with the switch off too. `test/runtime_fabric_moved_names.tsv` lists each private name that is no longer importable from its old module, with its new home; every other moved name is still served there. A merge of main puts main's later edit of such a function in the old file, so whoever merges carries it to the new home; the `ungated` and `shaped` rows of Guard 4 go red until they do.

The twins stay on purpose: with the switch off the code that runs must be main's, so a shared body would change what runs off. When the preview graduates or is dropped, one side of each pair is deleted.

### The guards and what each proves

| Guard | Command or test | What it proves |
|---|---|---|
| Guard 1, `switch-reads` | `test_runtime_fabric_switch_guards.py` | The switch is read only in a fabric-only module, in `edition_locks`, or in a listed seam, never at import time, under a cache decorator or into a global. So switch-off behaviour can differ from main only inside a seam. |
| Guard 2, `fabric-imports` | same file | A fabric-only module is imported only in the on branch of a switch read or under `TYPE_CHECKING`, and no module-level table names one. |
| Guard 2, `off-start` | same file | A fresh interpreter with the switch off imports `OFF_START_ENTRIES` and loads no fabric-only module; with `--against-base`, nothing main does not load beyond `OFF_LOAD_ALLOWED`. |
| `off-settings` | `rf_switch_guards_settings.py` | The settings served with the switch off are main's, beyond `OFF_SETTINGS_EXTRA`. |
| Guard 3, `main-tests` | the guard script, on a heavy box | Main's own copy of each test file the branch changed runs against the tree with the switch off. Each failing id is in `GUARD3_KNOWN` with a class, and the classes `OFF-BEHAVIOUR` and `UNKNOWN` hold no id. A listed id of a file that ran and passed fails the run too (`main_tests_red`): its row is dropped, so a later red under the same id is new. A row whose id ends in `[*]` holds whichever parametrize index of its test fails, and it passes now only when no index fails: the census test fails in the part that deals the head's own file, and that part moves when a test file changes size. Each copy is `<name>__on_main.py` beside the head's file in a private checkout of the tree (`rf_switch_guards_g3.private_tree`: a detached git worktree at HEAD with the checkout's index, its tracked and untracked files as they stand, each file a copy, removed after the run), never in the checkout itself: a copy there was read by every other run in it while it existed (a `rglob` of `test/` ignores `.gitignore`). `.gitignore` lists the pattern, so a `git ls-files --others --exclude-standard` scan run by a copy in the private checkout does not read one. A green also needs a complete run (`judge_completeness`): pytest exits 0 or 1 with a junit report, an exit 1 names a failing id, a collection error (junit's testcase with no classname, the module's dotted path as its name) is the failing id of its file, each file runs at least one test unless `GUARD3_ALL_SKIP` lists it with a reason, and pytest gets no argument after `--`; a listed file that runs a test is red until its row is dropped. Under xdist a collection error exits 1, the exit of an ordinary red, so the per-file count is what catches it. The count says each file ran a test, not that each test ran, so a run given pytest arguments is `incomplete`: one can narrow it (`-k`, `-m`, `-x`, a node id) and the junit report holds no trace of what it left out. Those arguments are for debugging a red. The run prints the main it compared with and why (`main_in_tree()`) before pytest starts, and leaves `build/rf-guard3/<UTC time>-<main>/` (`junit.xml`, and `run.json` with the main, the head, whether its files, untracked ones too, differed from it, the files, pytest's exit and arguments, and the verdict). A SIGTERM (`timeout`, a cancelled job) removes the private checkout as a normal end does. |
| Guard 4, `off-projection` | `test_every_seam_keeps_its_pinned_off_projection` and its neighbours | Each seam folded off (the switch read replaced by `False`) has the digest pinned in `test/runtime_fabric_guard4_rows.tsv`. A `main` row equals main's function, a `shaped` row names why it is not, and an `ungated` row is a main function the branch edits without a switch read, with a reason too (`G4-no-reason` while either reads `TODO`). A seam with no row is `G4-unpinned`, a row that names no seam is `G4-stale`, and a fold the guard cannot do exactly is `G4-inexact`. |
| Docstring rows | `test_every_main_docstring_the_branch_rewords_is_a_row` | Each docstring of main's (a module's, a class's, a function's) that the tree words otherwise than the main it holds is a row of `test/runtime_fabric_main_docstrings.tsv`, and each row is one. The rows only shrink: a note on what the switch changes goes on the fabric side (a twin, a seam's on branch, a fabric module's docstring), so a new note in main's prose is red, and a docstring put back to main's drops its row. |
| Twin pins | `test_fabric_copies_follow_main.py` | Main's own function a twin was written from still has the digest it had at the main commit the twin was last reconciled with. So an edit of main's reaches the person who must port it, at every clone shape, and the branch's own edit of that function does not count. |
| Static pins | `runtime_fabric_main_parent.static_pin` and its callers | A value of main's (a text, a list, a digest) that a switch-off test compares with is main's. |

### The row a finding asks for

A guard that finds something no table lists prints, under the finding, the file and the row to add (`rf_switch_guards_rows.py`):

| Finding | Row and file |
|---|---|
| `G1-not-a-seam`, a caller of a switch-valued function | the `SWITCH_SEAMS` entry of `test/runtime_fabric_guard_data.py`; then `off-projection` prints the function's Guard 4 row |
| `G4-unpinned`, a main function edited without a switch read | the whole line of `test/runtime_fabric_guard4_rows.tsv` that `pin` writes. A clone without `MAIN_BASE` cannot know main's columns, so it prints the command instead |
| `pin-twins` of a function no row lists | the line of `test/runtime_fabric_twin_sources.tsv`, or of `test/runtime_fabric_twin_own_sources.tsv` where main has no such function. No guard finds a twin nobody listed: name the function when you write the twin |
| `G2-new-off`, `off-settings`, a longer `__all__` off, a name gone from its old module | the entry of `OFF_BOOT_EXCEPTIONS`, `OFF_SETTINGS_EXTRA` or `OFF_ALL_ADDED` or the line of `test/runtime_fabric_moved_names.tsv`; for the first two, the next line of `test/runtime_fabric_off_exceptions.tsv` too |
| Guard 3 `new` | the line of `test/runtime_fabric_guard3_ids.tsv` |
| the ON lane's unexplained red | the line of `test/runtime_fabric_on_differs.tsv` |

The row is a form, not a permission. A part only a person knows is a `TODO` reason or `<...>`, and the check that reads it stays red until it is written: a `shaped` or `ungated` row its reason, a ledger line its row. A finding that is a defect whatever a table says (a drifted digest, a setting main serves and the tree does not, a `NEVER_LEDGER` red) prints no row.

### MAIN_BASE, the main the tree holds, and S16

`MAIN_BASE` in the guard data is the main commit the rows were last pinned against. A check of a pin reads it. A check of the tree against main reads `rf_switch_guards_merge.main_in_tree()` instead: the main commit the tree holds. In CI's merge of the PR into main that is the first parent. Elsewhere it is the newest of the merge-base with a main ref, the main that a merge of main brought in, and `MAIN_BASE`. So a merge of main past `MAIN_BASE` does not count main's own edits as the branch's. On such a tree, Guard 4 judges a row whose digest fails again, against main's function there. If main's function is unchanged since `MAIN_BASE`, the change is the branch's (red). If the ordered `-`/`+` lines are the ones stored at `MAIN_BASE` (the row's `delta`), the change is main's edit merged (green).

Written exception S16: at a depth-1 checkout of a merge, the first parent is not in the clone, so main's side cannot be read. There the G4-drift of a row that stores a `main_digest` and a static pin that does not match are set aside and named in the skip. The depth-2 jobs judge them on the same PR.

### Twin pins

A row of `test/runtime_fabric_twin_sources.tsv` holds a main function (`main`), the digest of main's own function at `reconciled` (`main_digest`), the main commit the twins were last reconciled with (`reconciled`), an optional `span` and the twins. The test reads main's function at `main_in_tree()`: the first parent of CI's merge, or the main that a merge of main brought in. So CI's merge is red once main edits the function after `reconciled`, and the branch's own edit of that function (a switch read, a shaped off path) never counts. Where `main_in_tree()` names no main, a main row skips naming why. A row of `test/runtime_fabric_twin_own_sources.tsv` holds a function of the branch's own and its switch-off digest, and the test reads it on the tree.

A `span` is a JSON list of `[anchor, count]` pairs: the statement whose first line holds `anchor`, and `count` statements from it in its block. Only that part of the function is digested, for a twin that copied a few lines of a long function. The three pairs with the most main edits are span-pinned: `TurnDriver._drive` to `resend_events`, `create_session._persist_birth` to `birth_refusals`, and `spawn_backend` to `spawn_copy`.

A red row names the twin, prints `git log -L` of main's function since `reconciled` (only the command where the clone lacks that commit), and asks for the re-pin after the merge of main:

```bash
python3 scripts/rf_switch_guards.py pin-twins kiro_crew.messaging.driver:TurnDriver._drive
python3 scripts/rf_switch_guards.py pin-twins all
```

Carry main's change into each twin first, or note why it does not apply. `pin-twins` writes main's digest at `main_in_tree()` and sets `reconciled` to that commit. An own row is pinned to the tree.

### Re-pinning after a merge of main

After the branch merges main, the main the tree holds is newer than `MAIN_BASE`, and `pin` refuses until the two agree. One command does the re-pin:

```bash
python3 scripts/rf_switch_guards.py repin -n 8
python3 scripts/rf_switch_guards.py repin --no-guard3
```

`repin` takes `main_in_tree()` as `MAIN_BASE`, re-pins every Guard 4 row against it and recomputes the `ungated` rows. It writes `MAIN_BASE` only once Guard 3 ran on the test files due and needs no person: a run that was stopped, skipped Guard 3 (`--no-guard3`) or found a red leaves the old value, so the next `repin` runs the same files again. A `shaped` or `ungated` row whose main function changed gets `TODO` back in its reason, so `G4-no-reason` asks a person to read it again. A row that stores no `main_digest` keeps its reason. The command prints only what a person reads: a new or dropped row, a changed kind or `delta`, a reason set back to `TODO`, and a reason that still reads `TODO` from an earlier run. It only counts a row whose digest moved with main's edit merged. It then lists each twin row whose main function main changed. Last, it runs Guard 3 on the test files that both the branch and main changed since the old `MAIN_BASE` (`--no-guard3` prints that command instead). It exits 1 while something needs a person, 2 where the main the tree holds is not named, and 0 once this PR has landed.

Then a person does the rest:

1. Read each printed row and write its reason.
2. Port each listed twin, then run `pin-twins` for its row.
3. Clear each printed Guard 3 line by its key:
   - `new`: add the printed row, with the id's class and reason, to `GUARD3_KNOWN`'s file;
   - `now_pass`: drop the row;
   - `must_be_zero`: an `OFF-BEHAVIOUR` or `UNKNOWN` id failed, so switch off differs from main: fix the code, never re-class the id;
   - `not_run`: the file ran no test. Fix a collection error (its id is under `new` too). Where main's copy skips every test on this host by design, add a `GUARD3_ALL_SKIP` row that says why;
   - `skip_runs`: the file of a `GUARD3_ALL_SKIP` row ran a test, so drop the row;
   - `incomplete`: the run did not finish, wrote no junit report, exited 1 with no failing id in it, or got pytest arguments after `--`. Run Guard 3 again on the same files with no argument after `--`.
4. Run the `test_runtime_fabric_*` tests. A static pin whose value main moved fails there with the value to pin.

The re-pin goes in a commit of its own.

### Landed mode

Once the PR lands, main holds `test/runtime_fabric_guard4_rows.tsv`, and `main_in_tree()` says so: its reason starts `landed:` (`rf_switch_guards_merge.LANDED`). It reads that from the merge-base with a main ref, or from GitHub's own test merge into a main that holds the file. That merge is read before any merge of main, because a later PR branched before the landing has a head without the file, as main had. From then on switch off equals main by construction, so a drift check finds no bug and only fires on a legal edit:

- every G4-drift is set aside (`drift_aside`), and `off-projection` skips the `main` row check against `MAIN_BASE`;
- the checks of the pins at `MAIN_BASE` skip (`G4-not-main`, the stored `main_digest`);
- the checks of the tree against main skip: a row's `delta`, the ungated rows, Guard 3, `off-settings`, `off-start --against-base` and the line target. Each skip names the landing. A guard's CLI arm prints it and exits 0;
- a static pin that does not match skips naming the landing;
- the twin pins are diff-scoped. A row is judged only when the change edits its function, and the change must re-pin it. The test measures the change from the merge-base with a main ref. On a push to main and on GitHub's merge of a later PR, it measures it from HEAD's first parent.

Guard 4's structural findings (`G4-inexact`, `G4-stale`, `G4-unpinned`, `G4-no-reason`), Guard 1, Guard 2 and `off-start` stay. They are the contract after the landing. After the landing Guard 3 skips and no comparison with a fixed main is kept: main then holds the seams and the twins, so there is no second side to compare. Each later change carries its own proof instead: the diff-scoped twin pins make a change that edits a twin's main function re-pin it, and Guard 4's structural findings hold every seam. The `build/rf-guard3/` evidence a run leaves is the record of the comparison with a fixed main while the branch is open.

A clone can also hold a main that cannot be named at all: no main ref and no merge of main. There the drift checks skip with that reason too. That is the G4-drift that needs main's side, as under S16, and a static pin that does not match. CI's merge names main by its first parent, so no CI job runs in that shape.

`test_runtime_fabric_main_in_tree.py` pins this on synthetic repositories. The landing squash is green when the pins lag main by one pinned-function edit and one unrelated main commit. After the landing, an edit of a seam is green, on a push to main and on GitHub's merge of a later PR. An edit of a twin source with no re-pin is red, and with its re-pin it is green. Before the landing, CI's merge is red once main edits a twin source. The branch's own merge of that main and a commit on it are red too, until the re-pin.

### The ON ledger and the ON lane

The guards prove the switch-off half. Main's tests with the switch on are the other half. A test runs with the switch off by default, because the floor `test/conftest_limits_on._runtime_fabric_off` clears it. The plugin `scripts.ci_runtime_fabric_on` sets `KIROCREW_RUNTIME_FABRIC=1` on the floor's own `_floor_monkeypatch` after that floor. Load it with `python -m pytest -p scripts.ci_runtime_fabric_on`, and main's tests run with the switch truly on.

- `test/runtime_fabric_on_differs.tsv` is the ON ledger (`test_id`, `row`, `class`, `reason`): each main test id that is red with the switch on by design. `class` is `intended_row_ok` or `intended_needs_row`, and `row` names a row of `test/runtime_fabric_on_rows.tsv`.
- `test/runtime_fabric_on_rows.tsv` (`row`, `title`, `differs_on`, `who`, `why`) lists what the switch changes on purpose.
- `test/runtime_fabric_off_exceptions.tsv` (`row`, `differs_off`, `who`, `pinned_by`) lists the written switch-off exceptions, S16 among them.
- No id of a `NEVER_LEDGER` file can be in the ledger: the sandbox and app ceilings, the denied commands, what a scheduled or worker run may do unasked, the harness-parity pins and the MCP-statelessness pin. A file split out of one of them and named for it (`test_denied_commands_security_cost.py`) is held the same way (`never_ledger`). A red there is a defect. The property test `test/test_runtime_fabric_on_ledger.py` checks the tables with no switch-on run.

The ON lane is the workflow "Runtime Fabric On (advisory)", job "Main's tests with the switch on". It runs on a pull request whose diff touches the fabric, its guards or the test floor, and nightly. Its CLI, `scripts.ci_runtime_fabric_on_lane`, picks the test files (`files`) and compares the red set with the ledger (`compare`). The lane is advisory: `pr-readiness.yml` does not list it, and a red nightly run files one issue through the scheduled-failure watch. docs/ci/ci-and-reviews.md documents the lane, in the section "Main's tests run with the runtime fabric on in their own advisory lane". docs/system-specs/common/testing-conventions.md documents the plugin, in the section "Running main's tests with the runtime fabric on".

## Gateway restart launcher

`PlatformContext.gateway_lifecycle` composes a `GatewayLifecycleProvider`.
`restart_launcher() -> str | None` returns an absolute stable launcher pathname;
`DefaultGatewayLifecycleProvider` returns `None`. A companion opts in through
`dataclasses.replace(ctx, gateway_lifecycle=provider)` at its trusted composition
root, only for installs its launcher owns. This is lifecycle selection, not an
update authorization setting: no request, config or environment command selects
it, and update governance is unchanged. `CONTRACT_VERSION` remains 1.

`gateway_restart.resolve_restart_launcher()` is the shared selector for dashboard
restart (including update apply) and the orchestrator's automatic-update restart.
Both import it before an update can retire the running package tree and call it
off-loop before saving or draining sessions. The provider must load its own
dependencies at composition and return cheaply without deferred imports. A
provider error or an explicit empty, relative, missing, non-file or non-executable
target refuses restart; only `None` reaches the interpreter, which normally takes
the existing `respawn_executable()` → `reexec_python_module()` path, including
core-managed virtual environments.

The core executes `[launcher, *sys.argv[1:]]` directly, without a shell or Python
`-m` prefix, and never resolves the launcher's symlinks: dispatch may depend on
its basename. `reexec_launcher` preserves the inherited environment, including
instance home and port, while pinning Python's UTF-8 stream settings. The launcher
owns choosing the current bundle/interpreter and replacing version-specific
`PYTHONPATH` and other environment entries before loading that bundle. Windows
launchers must be native `.exe` files; each argument is quoted for the CRT's
`execv` command-line reconstruction. POSIX receives the original argv unchanged.
The existing restart coalescing, callback fence and drain ordering remain with
their callers. CLI service-manager restarts are independent and unchanged.

Validation establishes availability at selection time, not future execution:
an updater must keep the stable launcher usable through handoff. The core does
not retry a failed explicit launcher with the old Python bundle. When it is the
*interpreter* an update retires, the guard below is what keeps the gateway
serving.

### The overnight update's two questions

`GatewayLifecycleProvider` carries two v1 methods the overnight update
(`kiro_crew.update_overnight`, [slack-gateway](slack-gateway.md)) asks off the
event loop, through `safe_context_call` (an older companion without them, or one
that raises, answers `""`; `PlatformCompositionError` propagates):

- `overnight_target() -> str`: a version a restart now would bring in through
  this edition's `restart_launcher()`, or `""` to leave it to the core (a staged
  managed-venv build). It never installs anything, and answers a version only
  when the launcher really starts it: the cycle restarts for it, once a night.
- `overnight_supported() -> bool`: True when this edition's restart path can
  bring an update in overnight on this install. `update_overnight.applies()`
  reads it for `overnight_update_applies` on `GET /api/update/auto` and
  `GET /api/update/check`, so Settings > About keeps the Update overnight switch
  usable where the core's own effect only notifies (a policy provider). Cheap,
  installs nothing; an error or an older companion answers False.
- `overnight_busy() -> str`: a reason, while work the core census cannot see
  runs (a terminal chat outside the gateway, say). It only keeps the cycle's
  60-second grace going; the restart runs when the grace ends.

Defaults `""` for the strings and False for `overnight_supported`, so a
standalone process behaves as before the seam.

### The pruned-interpreter guard

`resolve_restart_launcher()` returning `None` and the interpreter no longer
existing is a real state: an `apply_command` that installs into a new versioned
tree and prunes the old one deletes the interpreter the running gateway was
launched from.

What made that state costly was the ORDERING, not the missing file. A restart
saved, fenced, closed every session and only then raised `ENOENT` from
`os.execv`. Admission itself can come back (`_finish_auto_update_apply` calls
`resume_turn_admission_after_update()`) but the sessions `close_all()` tore down
do not. What survived was a gateway with no sessions, running a different version
from the install on disk. The dashboard's path is worse by one step: its
`close_all()` sets the closing flag without owning the update pause, so
`resume_...` returns early and admission stays shut as well.

The dashboard's `_restart_gateway`, the only in-app restart, therefore asks before
the point of no return: it refuses with `Cannot restart: invalid Python executable
path` while every session is still answerable, and does not drain on the chance
that a restart might still work. The boot-time apply (`update_boot_apply`) asks
the same question before it execs, with no session to lose.

Asking early narrows that failure; it cannot remove it. The target can be
replaced between the check and the call, and a file that is present and carries
the exec bit can still be an image this kernel refuses — a wrong architecture, a
truncated binary, a script whose interpreter is gone. The kernel is the authority
on all of those and reports them as `OSError` from `execv` itself, so the exec
site is the only place they can be answered. Both consumers answer by exiting:
`platform_compat.exit_after_failed_restart_exec()` logs CRITICAL naming the
target and calls `os._exit(1)`. Returning instead is what produced the original
defect — the orchestrator's caller catches `Exception`, logs and sleeps, and the
dashboard's path would fall through to `return True` and report a restart that
did not happen. Exiting makes the failure visible to whatever started the
gateway, frees the port so the operator's own relaunch can bind, and refuses to
serve the version skew. Reopening admission is not an alternative: the closed
sessions do not come back, and the skew would then be served. Because `os._exit`
runs no `atexit` handler, that function repeats the two bounded best-effort
flushes the force-exit signal handler performs — the CRITICAL line is the whole
diagnosis and is queued, not yet on disk. Only the event log's flush is bounded there:
the `gateway.log` tail goes through `cli.drain_log_queue_before_hard_exit()`, the shared
async hard-exit drain for that queue, so every hard-exit path keeps one spelling and one
ceiling for it. The event log's own ceiling is derived the way that function derives
its own — the inner bound plus one second — rather than chosen independently.

There is deliberately NO second pathname for an operator to declare as a fallback
exec target. Validating one is not reachable. A pathname's bytes do not decide
what the kernel execs: a `#!` line delegates to an interpreter the check never
sees, and a header that parses can still belong to a truncated binary. The only
way to learn the answer for certain is to exec the candidate, which means either
running an arbitrary operator-supplied binary or booting a second gateway. So the
recovery is repair-then-relaunch, which an operator can actually perform and the
core can describe honestly.

## Consumption-site wiring

Core consumption sites read the context rather than a module global. Standalone
behavior is unchanged because each Default adapter delegates to that same global.
Wired sites:

- `cli.py:main` / `gateway_entry.py:start` / `slack/gateway_runtime/process_entry.py:run_gateway` — `boot_platform(cfg)` once at
  startup (gateway raises fail-closed; cli is defensive — standalone never raises). A
  `PlatformCompositionError` in the first two still stops every command except `doctor` and the
  sign-in verbs, but as one `❌ <error>` line plus a `kirocrew doctor` hint and exit 1, not a
  traceback (an LTS build's policy refusal exits through `refuse_policy_boot` first).
- `slack/gateway_runtime/service_boot.py` gateway boot — `AgentRuntime.run_first_run_setup()` through
  `safe_context_call`, never a direct import of `agent.run_first_run_setup`,
  which would bypass the seam; routing it through the context makes first-run
  provisioning genuinely extensible (an edition adds its own one-time steps).
  The Default adapter delegates to that same function, so standalone behavior is
  byte-identical — asserted in `test_cpp_wiring_standalone.py`
  (`test_default_agent_runtime_delegates_to_agent_first_run_setup` +
  `test_gateway_first_run_setup_routes_through_the_seam`). Best-effort: the
  gateway's surrounding `except` keeps a failure non-fatal to startup, and
  `PlatformCompositionError` still propagates fail-closed.
- Agent-spec rebuild callers — a `PlatformCompositionError` out of
  `rebuild_agent_config` stops the rebuild before any spec is composed from the
  open-source defaults, which is the fail-closed outcome; every caller runs after
  its own config write has landed, so none re-raises it. The
  dashboard save paths handle it apart from an ordinary rebuild failure: an ERROR
  gateway-log line naming governance (`COMPOSITION_REFUSED_LOG`), and where the
  response carries a reason, that reason names it too — `rebuild.error` on MCP apply
  is `AGENT_SPEC_COMPOSITION_REFUSED`, and an OAuth client change's stale-projection
  error says the enterprise setup could not be built. Those paths are MCP apply
  (`dashboard/handlers/mcp.py`), an OAuth client change
  (`dashboard/handlers/connections.py`), disconnect (`connections/ownership.py`),
  endpoint migration (`connections/endpoint_migration.py`), a template MCP addition
  (`dashboard/handlers/template_server_request.py`) and the shared
  `rebuild_agent_spec` behind MCP custom writes and MCP import. A response whose
  only field is the `agent_spec_rewritten` boolean keeps that shape and reports
  `false`. The boot, config-watch, MCP-broker, session-consent, launch-resolve and
  readiness-gate rebuilds, and the worker and heartbeat re-derives, keep their
  broad degrade: boot is where composition is enforced, and the heartbeat spawn
  gate refuses the start.
- `sandbox_argv.py` — `_live_plan_host`, the plan host `_build_launcher_script` /
  `_build_seatbelt_profile` both plan with, sources the sensitive-dir lists from
  `current_context().sandbox` through `sandbox._sandbox_policy` (Seatbelt's
  `.aws`-exclusion at the cc tier is preserved, as that renderer's declared capability). `sandbox_argv.py`'s
  `namespace_argv` / `sandbox_exec_argv` resolve argv[0] through
  `current_context().agent_executable` before applying the core sandbox. The
  public Default is identity; a companion may return the direct
  executable behind an edition-managed launcher to avoid nested isolation, but
  cannot disable or weaken the outer sandbox. A transient adapter error falls
  back to the original executable (outer sandbox still applies); a
  `PlatformCompositionError` propagates fail-closed.
  `kiro_cli.mandatory_mcps_drop_allowed` resolves the spawned path and the
  install it is compared with (the pin, or the `PATH`-only install) through the
  same seam before its checks, so the Tool Search
  deferral gate judges the executable that will run, not the launcher.
- `hooks.py` — the deny check routes through `current_context().security.is_denied`;
  the kiro-hooks egress (`dashboard/handlers/hooks_scripts.py`) scrubs command/matcher
  through the shared `redact_via_context` shim.
- Credential redaction — all egress scrubs route through the single
  `kiro_crew.platform.redact_via_context` shim (the one canonical
  fail-closed-aware shim; modules import it as `redact`). Covers: `agent_parts/spec_build.py`
  SEL-audit callers, `mcp_core_parts/` chat-history/crew output, `mcp_cron_vet.py`
  deny-reason + script-vet and `mcp_cron.py` timezone messages, and the file-content egress the
  `dashboard/handlers/files.py` facade serves (the outbox's slot append in
  `dashboard/file_api/outbox.py`, file_read in `dashboard/file_api/editor.py`,
  file-watch and the download gate in `dashboard/file_api/transfer.py`) as well as
  the filename/path/description gates.
  Standalone is byte-for-byte the prior
  exfil-then-credential two-pass (the Default `CredentialPolicy.redact` delegates
  to `security.redact`); a loaded companion adds its internal-token regexes
  uniformly across every egress surface.
- Content scans (`binary_content_is_flagged`, `wide_content_is_flagged`) are serialized
  behind one re-entrant lock (`_SCAN_LOCK`) and their verdicts are kept in a 256-entry LRU
  (`_SCAN_VERDICTS`) keyed by (scan kind, SHA-256 of the bytes, `governance_generation()`,
  `redaction_seams.generation()`), so the same file served repeatedly is scanned once. A
  verdict is kept only if neither the governance generation, the published redaction setting,
  nor this thread's redact-degrade count moved while it ran, so an
  answer the bare baseline gave in the active context's place is never reused; a scan that
  raises caches nothing and still fails closed. Inside `scan_verdicts_not_kept()` (a
  context variable) a scan still reads the kept verdicts and runs in full but keeps none:
  the file diff's vet of a media or byte side scans many one-off windows of one file, which
  would otherwise evict every other caller's verdicts.
- Gate-side LOG lines (`kiro_crew.platform.redact_log_via_context`) — the same
  companion-aware redaction for an operational log or audit line, which unlike an
  egress sink cannot afford to raise. `redact_via_context` propagates
  `PlatformCompositionError` because refusing to SEND is both safe and the point;
  a log line is not an output boundary, and there the same raise buys nothing
  while costing availability. The two no-companion states are treated
  DIFFERENTLY, and conflating them is the subtle part: a context that IS
  installed whose policy failed to compose withholds the line's TEXT
  (`LOG_WITHHELD_PLACEHOLDER`), because the host is known non-standalone and the
  baseline would be a real downgrade; whereas NO installed context keeps the
  baseline, because nothing there evidences a companion and withholding would
  destroy diagnostics. Transient adapter errors still degrade to baseline
  (inherited), so a merely flaky companion does not blank the logs. Its callers
  span the ACP client, agent-spec build, cron tools, dashboard handlers and Slack
  gateway runtime; among them are
  `platform/update_provider.py` (a failed update command's stderr),
  `task_planner.py` (an unparseable LLM response before the diagnostic ERROR
  line) and `name_grant.py` (a model-authored tool title before the shared SEL
  row — the one that PERSISTS rather than rotating out of a log window).
  Resolves NOTHING: the no-context branch is answered by the bare
  `installed_context()` read, whose contract this fits exactly — the no-context
  answer is the same as the default-context answer, since
  `DefaultCredentialPolicy.redact` delegates to `security.redact` — so a
  per-line caller never re-pays the unmemoized config load described in the
  exemption bullet below.
- `mcp_gateway/backend.py` deliberately stays on the baseline redactor for its
  backend stderr and spawn-argv log lines. `gatewayd` is NOT the composition
  process: it never runs `boot_platform` and never installs a context (see the
  reasoning at `mcp_gateway/app_call.py`, which relies on the same fact for the
  security ceiling; its one telemetry-only composition, under
  `mcp_gateway/daemon/telemetry.py::_compose_and_apply` below, installs nothing). So
  routing those sites through the context could not reach a
  companion policy in the first place, and would only trade the baseline for a
  lazily-composed standalone default resolved per stderr line on the event loop.
  Closing this residual means handing gatewayd a composed context, the same
  remedy that module already names for the ceiling, and is a separate change.
- **Which spelling a gate-side log line uses is gated in CI**
  (`test_security_posture.TestGateSideLogRedactorSpelling`). The egress
  classification (`security_posture._REDACTION_SINKS` vs
  `NON_EGRESS_REDACTION_MODULES`) is a different axis and cannot cover this one:
  all three sites converged above sat correctly bucketed as non-egress, with
  accurate reasons, while reading the companion-blind baseline pass. The gate
  scans for the PROPERTY — a baseline redactor's result reaching a log or audit
  write, either nested in the call or through a local assigned from one in the
  same scope — rather than for a filename or a subject name, because a grep
  scoped to files mentioning stderr is exactly what missed `task_planner.py` and
  `name_grant.py`. `_BASELINE_LOG_SITE_CENSUS` in `test/test_security_posture.py` records the
  per-module residual and owns the counts; it is a census, NOT an approved-exception list and NOT a to-do
  list, since for a process that never composes — gatewayd above — the baseline
  is the honest answer. Growth in any module, or a first site in a module absent
  from it, fails until someone either calls `redact_log_via_context` or raises
  that number and records which PROCESS the site runs in and why the baseline is
  correct there. A count that has fallen must be lowered, so a converted module
  does not leave free slots behind.
- Exfil exact-host heuristic exemption (`CredentialPolicy.exempt_exact_hosts()`) —
  `security.scan_exfiltration_urls` (the request-blocking URL scan) reads the
  companion-supplied exact-host set and, for a URL whose domain is an EXACT
  member, skip ONLY the base64-blob / query-length heuristics (which
  false-positive on legitimate long base64 document pointers, e.g. SharePoint
  `:fl:` / Loop `nav=<base64>` links). **Narrow-only:** the exemption can only
  relax the heuristics, NEVER the hard-credential floor — the S3-presigned
  fast-path and the unconditional `_HARD_CREDENTIAL_RE` path+query scan run FIRST
  (before the exemption is consulted), so a real AWS key / SSH-or-PEM header /
  Slack token on an exempted host — including one embedded in the URL PATH — is
  still flagged. Matched EXACTLY (not by suffix) so a shared
  multi-tenant domain does not exempt every tenant. The set is guarded with
  `getattr(policy, "exempt_exact_hosts", None)` (a pre-method companion adapter
  degrades to the empty set) and is NEVER sourced from `config.json` — an
  agent-writable exemption would be a hole in the blocking ceiling, so the
  companion adapter is the only supplier. EVERY failure degrades to
  `frozenset()` — the empty set means MORE flagging (every host runs the
  heuristics), the safe direction, and stricter than any companion-supplied list
  could be; NO logging on the degrade path (runs inside the stdio MCP servers).
- Token-parameter URL prefixes
  (`CredentialPolicy.token_param_exempt_url_prefixes()`): the token-parameter
  pass redacts every `token=` URL value by name. It skips only a literal `?token=`
  immediately after a companion-supplied `https://host/path` prefix whose local
  boundary and preceding text prove it is not nested in another destination,
  whose value is one URL-safe/base64 run plus closers, and which no rule-table hit
  claimed. The
  preceding-text guard rejects URL, backslash, scheme and HTML
  destination signals — any `&` (character reference) or `<` (tag) counts, scanned
  over the raw text and never decoded — after blanking earlier links that already
  passed the exemption together with their own `<` autolink opener, so a list of
  approval links remains usable without making whitespace a trust boundary.
  Context-incomplete streaming windows never apply the exemption; the complete
  stored message may apply it when the destination guards can inspect all prior text.
  While the prefix set is non-empty, the dashboard's per-delta redaction of the text
  it accumulates for that stored message leaves the `token` parameter row to the
  whole-segment run (`redact_credentials(..., defer_token_param=True)`), so a delta
  cut inside the link cannot redact a value the whole text would exempt; the rule
  table still runs per delta, and the live wire window still redacts the value.
  For links the user must open whose token is a lookup key, e.g. a one-time
  approval workflow. Read lazily on the first token-parameter match via
  `installed_context()` (declared in `PEEK_CALLERS`) with the same degrade
  contract as `exempt_exact_hosts`: no context, a pre-method adapter, an
  exception or a member without a path all mean MORE redaction. The display
  redaction memo reads the prefix set once per render and hands that one snapshot
  to its key and to the `token` parameter row
  (`redact_credentials(..., token_param_prefixes=...)`), so a cached entry is always
  judged under the set its key names. Public default:
  `frozenset()`; never sourced from `config.json`.
  The set is read via `installed_context()`, so a process with no installed
  context takes that same empty set WITHOUT resolving one: resolving would load
  config and discover entry points per call, and on a non-standalone profile
  `current_context()` never memoizes its fail-closed verdict, so a per-line
  caller (`_pump_stderr` redacting backend stderr) would re-pay that synchronous
  I/O for every line on the gateway event loop. This is deliberately INVERTED vs
  `redact_via_context`, which must keep propagating: that seam SUBSTITUTES a
  companion's redaction for the baseline, so a missing context there would fail
  OPEN, whereas here it fails STRICTER. Because this lookup only ever RELAXES the
  heuristics, it can never be the reason a credential reaches a log — the
  credential pass (`redact_credentials`) is independent of it and unchanged by a
  missing context. **Deferred-import exception:** `security` reads the set
  through a FUNCTION-LOCAL import of `kiro_crew.platform.context` (the `sel.py`
  pattern), so the CPP import-direction invariant holds — `platform/defaults.py`
  imports `security` at module load, and `security` never reaches `platform` at
  module-load time (only at call time). v1 method addition to the existing
  `CredentialPolicy` Protocol; no `CONTRACT_VERSION` bump; `DefaultCredentialPolicy`
  returns `frozenset()` so standalone redaction is byte-identical.
- `agent_parts/spec_build.py` and `agent.py` — `current_context().mcp_tooling.extra_mcp_servers()` merged
  additively into the agent config build, each entry carrying the `env` the user
  set on that server in `~/.kiro/crew/mcp.json` over the shipped keys
  (`agent_materialization/mcp_sources.py`, `seed_edition_servers`), so a spec
  derived from the build (a Bot's worker, research, the team lead) runs it with
  that env (minus a key holding a `secret://` reference, which only the gateway
  resolves); the dynamic refresh also re-pins an existing entry's
  `command`/`args`, puts back any `env` key the edition ships that the entry
  lacks (a key the user set keeps the user's value), and keeps its other keys. A
  server first
  supplied on an existing spec gains its `@name` ref in `tools` once
  (`agent_materialization/guide_platform.py`, `grant_edition_refs_once`).
- `slack/events.py` / `slack/handler_runtime/dispatch.py` / `dashboard/handlers_system.py` —
  Slack enterprise gate + SSO status route through `slack_gate` / `identity`.
- `mcp_gateway/manager.py` — `GatewayManager._spawn_once` resolves
  `current_context().identity.credential_watch_paths()` (v1 method addition to
  `IdentityProvider`; Default returns `[]`) and threads each path to the
  gateway daemon as a repeatable `--credential-watch-path` argv flag. The seam
  is resolved in the **already-booted gateway process**, never in the daemon:
  gatewayd is a separately spawned subprocess that does not call
  `boot_platform`, and `current_context()`'s lazy default fails closed on
  non-standalone profiles — so the argv flag is the only channel. Absent flag
  (the public default) ⇒ the daemon creates no watcher task and its run flow is
  byte-identical. With a flag, `mcp_gateway/credwatch.py` polls the file and
  fires only on a **content-digest** change (an mtime bump with byte-identical
  content — the no-op-rewrite storm — never fires; the first observation is the
  silent baseline, whether the file is present OR **absent**). An absent
  baseline that later **appears** DOES fire (a "no credential -> credential"
  transition drains any backend prewarmed during the absent startup window —
  prewarm is scheduled before the watcher's first probe), and a **present ->
  absent** deletion fires too (credential *revocation* — otherwise pooled
  backends keep the revoked credential until deadline/restart); the baseline
  moves to absent so a re-appearance fires again. Genuine absence only — a
  transient stat/read `OSError` is skipped without firing. Firing triggers a
  blue-green drain (`pool.drain_all_to_bluegreen`) + re-warm so pooled backends
  respawn with the rotated credential. The core
  never hardcodes or interprets any credential path/content — the bytes are
  only hashed. Read through `safe_context_call` (fallback `[]`), so a
  pre-method companion adapter degrades to no-watcher instead of raising.
- `slack/gateway_runtime/cron_fire.py` — before a scheduled agent turn (a
  message job, a Bot's goal check-in or stale-wake tick) starts, the cron
  callback asks `IdentityProvider.credential_freshness()` (v1 method addition;
  Default returns `None`) through `preflight.expired_host_credential`, on a
  worker thread under `safe_context_call` (fallback `None`), waiting at most
  `_CREDENTIAL_FRESHNESS_TIMEOUT_SECS`, or the job's gate budget when that is
  shorter (an answer later than that holds nothing). The answer is a
  `CredentialFreshness(expired, remedy)`: an edition whose tools sign in with
  the host operator's own credential reads it there, and says `expired` only
  for a credential it READ as expired, never for one it could not read. An
  expired answer leaves the run unstarted and tells its owner `remedy`, once
  per wait ([learn-cron-dashboard](learn-cron-dashboard.md)). A manual Run, command and
  script jobs are not asked, nor is a job set not to wait
  (`CronJob.wait_for_host_sign_in` false). Any reading at all, expired or not,
  is also what `preflight.has_host_sign_in()` reads to offer that field. The public build answers `None`, so every run
  starts as before.
- `mcp_gateway/daemon/telemetry.py::_compose_and_apply`: **the one exception to "the
  daemon never composes": telemetry only.** On a consenting non-standalone host
  the daemon calls `platform/bootstrap.py::compose_telemetry_provider` on a
  background thread, after its startup recorder build. That runs the same
  profile resolution, fleet admission gate, contract check and
  `assert_security_floor` as `bootstrap_context`, builds the edition's whole
  context, keeps ONLY `.telemetry` for OTLP destination resolution, and never
  calls `set_context`: every other `current_context()` reader in the daemon,
  including the security ceiling (`app_call.py`) and the backend log redactor
  (`backend.py`), keeps its no-context behavior. The companion's construction
  side effects therefore also run in the daemon; measured on an edition install
  against a data home the main process had already set up, that was about 1.1 s,
  no file created or changed, and two helper threads. Rule for later seams: a
  SECURITY seam must never be resolved through `compose_telemetry_provider` (it
  discards everything but `.telemetry`); it keeps the parent-resolves-and-passes
  channel above. **Why telemetry does not use that channel:** an
  `OtlpDestination` carries `session`, an authenticated transport whose
  `Session.auth` is re-evaluated on every export so a short-lived rotating
  credential is re-read each time (see `OtlpDestination` in
  `platform/interfaces_runtime.py`). A live session cannot cross a process
  boundary. Passing the endpoint plus a credential by argv, environment or file
  would freeze that credential at spawn in a long-lived daemon, which is exactly
  what the `session` seam exists to avoid, and would place a bearer secret in the
  daemon's environment or on disk. A watch path (the credential-watch flag above)
  is not secret and does not rotate, which is why argv suits it.
- `apps/manager_builtins.py` — builtin discovery + orphan detection merge
  `current_context().apps_loader` sources.
- `apps/registry_pipeline/sources.py` / `apps/routes_art.py` — clone-sandbox-mode decision routes
  through `current_context().registry` (`_context_clone_sandbox_mode`). Edition hooks may
  block, so the async registry paths (`checkout.py`, `indexes.py`, `manifests.py`,
  `store_art.py`, `routes_art.py`) never call it on the event loop; each awaits
  `asyncio.to_thread(_context_clone_sandbox_mode, git_url)`.
- Telemetry `record_event` sites — `dashboard/server_runtime/diagnostics.py` records `gateway_start`
  at boot. Every engine that lands a model turn records one `interaction` event
  for it, beside its landed-turn bookkeeping (`record_success` or
  `note_turn_landed`); a cancelled, stalled or failed turn emits nothing. The
  sites and their `surface`: `_turn_context_usage` (`dashboard/chat_turn/turn_stats.py`,
  `"dashboard"`), `slack/handler_runtime/turn.py` and `slack/transport_dispatch.py`
  (`"slack"`), `subagent_manager/run_turn.py` (`"subagent"`),
  `slack/gateway_runtime/cron_turn.py` and `cron_turn_sequence.py` (`"cron"`, once
  per landed step), `task_executor.py` (`"task"`), `dashboard/handlers/hooks.py` (`"webhook"`),
  `slack/gateway_runtime/heartbeat_turns.py` (`"heartbeat"`),
  `slack/gateway_runtime/runtime_charge.py` (`"subagent_report"`, the parent turn
  that reads a sub-agent's report), `telegram/dispatch/turn_engine.py`
  (`"telegram"`) and `messaging/dispatch.py` (the channel name). The two background
  channels in `llm_helpers_parts/background_turns.py` report `"background"`, so an
  edition provider counts the unattended calls the model backend also serves:
  `run_bg_oneliner` once its drive returned an answer, under `sel_session_key`
  (default `_bg`), and `background_turn` once the caller's block exited without
  raising and the turn billed (a block that sent nothing reports nothing), under
  the turn's session key. A call refused while host memory is critical, refused by
  the background spec check, cut by a timeout or failed emits nothing; neither
  channel calls the other, so a call is counted once. The Default provider's
  `record_event` is the only core consumer, so core itself counts nothing twice.
  `test/test_interaction_telemetry_surfaces.py` pins the list and fails on a new
  module that books a landed turn without reporting or a recorded reason.
  **The interaction payload is strictly metadata — `session_key`, `surface`, and
  `model` — never prompt/response text or file contents.** All sites are
  best-effort (try/except-Exception, debug log); the Default provider is a no-op
  so standalone is byte-identical.
  On a KAS turn whose `turn_completion` listed backend request ids, the payload also
  carries `request_ids` (`list[str]`, the engine's id for each model request whose
  response opened in the turn, the turn's own and its native sub-agents'; deduped, at
  most 256 ids of at most 128 id characters, a malformed entry dropped; unioned across
  the attempts of one turn by `_sum_usage`) and `credits` (`float`, the turn's credit
  total), plus `request_ids_dropped` (`int`, only when above zero: listed entries
  the list does not carry, malformed or past the cap, also logged per frame, so a cut
  list never reads as whole). They are read from the turn's `TurnUsage` the way billing is
  (`provider_last_turn_usage(..., consume=False)`, or the usage a caller already read
  and passes as `usage=`), so the usage row still finds its total. A site whose turn
  can send a timed-out-call continuation without `stream_and_collect` passes the
  completion's usage, which folds every prompt of the turn (the task runner, the
  Slack handler's `completion_usage`, and the `TurnDriver.completion_usage` the
  channel, Telegram and Slack transport sites read); a sub-agent reports each prompt
  as it ends, so its live stats are that prompt's own;
  the two background channels pass the usage they accounted, as does the Runtime
  Fabric's background turn on the KAS process its chat is on
  (`fabric_person_background_turns`). A turn with no listed id, and every other
  backend (kiro-cli, Claude), carries neither field, so its payload is unchanged.
  Core never invents an id: a model request the engine names no id for (one that
  failed before its response opened, an engine-internal retry, a call outside the
  owned turn) is not in `request_ids`, and an edition provider that wants a row for
  it mints its own.
- Preflight checks (`IdentityProvider.preflight_checks()`) —
  `kiro_crew.preflight.run_preflight_checks()` runs seam-supplied pre-launch
  checks at exactly two sites: `gateway_entry.start` (before
  faulthandler/lock/`asyncio.run`) and `_token` in `cli_server_requests.py` (before TTL
  parsing). The method returns **already-resolved callables** — checks are
  never `module:function` strings resolved from config (an agent-writable
  config importing arbitrary callables at next start would be a code-exec
  escalation). `SystemExit` from a check propagates so a check can abort the
  launch; every other exception is logged and swallowed per check. When called
  with no explicit list, the runner resolves the checks through
  `safe_context_call` (fallback `[]`), so a transient context failure can never
  block standalone startup while `PlatformCompositionError` still propagates
  fail-closed. `DefaultIdentityProvider.preflight_checks()` returns `[]` —
  standalone startup is byte-identical; the companion returns e.g. an
  SSO-session freshness prompt. Placement rationale: the checks cannot live in
  `boot_platform` (it runs for every subcommand, incl. the mcp-core/mcp-cron
  stdio servers where an interactive prompt would corrupt the JSON-RPC stream)
  nor in `DashboardContributor.start_services` (it never runs for `token` and
  fires only inside gateway async startup) — so the two command dispatch sites
  host the call. v1 method addition to the existing `IdentityProvider`
  Protocol; no `CONTRACT_VERSION` bump.
- `tunnel/manager.py` — the tunnel **lifecycle** routes through the seam. The
  stub `TunnelManager` delegates `start` / `stop` / `public_url` UNCONDITIONALLY
  to `current_context().tunnel` (via `safe_context_call` / `async_safe_context_call`
  — re-raise `PlatformCompositionError`, degrade other errors); there is **no**
  `isinstance`/identity check against `DefaultTunnelProvider` (that would be an
  edition branch by proxy). `start()` first registers the connect/disconnect
  CORS-reflection callbacks with the provider (`register_callbacks`), then
  delegates `start()`; when the provider is not enabled (the public Default) it
  falls through to the byte-identical "not available in OSS" disabled notice. The
  `status` property prefers the provider's `status_snapshot()` and otherwise
  reports its own local `TunnelStatus` — the Default returns `None`, so the
  standalone `/api/tunnel/status` payload and `test_tunnel_manager.py` assertions
  are unchanged. Precedence: an explicit local lifecycle write wins — `stop()`
  (STOPPED) and the OSS-disabled `start()` (DISABLED) pin the local status so a
  stale/lagging companion snapshot cannot resurrect a "connected" state after
  teardown; the next `start()` clears the pin. The snapshot is projected onto a
  FRESH `TunnelStatus` each read, so a key a later snapshot omits (e.g. a cleared
  `error`/`url`) resets to its default rather than persisting a stale value.
  `public_url` returns the provider URL only while state is CONNECTED (mirrors
  the pre-seam stub), so a companion that keeps its last URL while
  RECONNECTING/ERROR is not reported as live. `register_callbacks` +
  `status_snapshot` are a v1 addition to the
  existing `TunnelProvider` Protocol (no `CONTRACT_VERSION` bump).
  **`ensure_available(*, install=True) -> str`** is a further v1 addition (no
  bump): an idempotent "make the tunnel reachable, provisioning on demand" entry
  point returning one of `"connected"` / `"starting"` / `"disabled"` /
  `"unavailable"`. WIRED at `slack/allowlist.py::send_dashboard_link`, which
  calls it (via `async_safe_context_call`) only when a tunnel URL is wanted for a
  Slack dashboard link but none is live yet; the `DefaultTunnelProvider` returns
  `"disabled"`, so the standalone path is unchanged (it still falls back to the
  local URL). Narrow-only: the method can start/provision a companion tunnel but
  never bypasses the `tunnel/setup.py` token-auth deny gate. The token-auth
  deny gate in `tunnel/setup.py` is evaluated BEFORE the manager is constructed or
  `start()` reached, so a companion tunnel cannot start without dashboard token
  auth; the connect/disconnect callbacks and `/api/tunnel/status` stay wrapped
  AROUND the provider. **Teardown is wired at
  `dashboard/server_runtime/tunnel.py::_wire_tunnel_shutdown`** — an `app.on_cleanup` hook that
  reads `state.tunnel_manager` lazily (the manager is assigned later, by
  `setup_tunnel`). It covers BOTH start paths, because a live tunnel does not
  imply a manager: with a manager it calls `TunnelManager.stop()`; with
  `state.tunnel_manager` still `None` — the on-demand link path
  (`slack.use_tunnel_url` → `ensure_available()`) provisions and starts a tunnel
  straight on the provider and never constructs a manager — it stops
  `current_context().tunnel` directly. Exactly one path runs per shutdown (the
  manager delegates to the same provider), so nothing is stopped twice, and both
  are idempotent, so a shutdown path that runs twice is harmless. Both paths go
  through one guard: bounded by `_TUNNEL_STOP_TIMEOUT_SECS`, every failure logged
  and swallowed — including a fail-closed `current_context()` lookup, which is
  evaluated INSIDE the guard — so a hanging or raising provider cannot block or
  abort the remaining `on_cleanup` handlers. **Registration order is
  load-bearing:** the hook is appended immediately after the `web.Application` is
  created, ahead of every other cleanup registration and well before
  `runner.setup()` freezes the signal lists. aiohttp dispatches `on_cleanup` in
  registration order under a hard shutdown deadline, so a tunnel hook queued
  behind the other subsystems can be starved (instances cleanup waiting on SSH
  children that ignore SIGTERM eats the deadline, the gateway force-exits, and
  the tunnel is never stopped); the lazy `state.tunnel_manager` read is what makes
  the early registration safe. Because the manager is edition-neutral, one hook
  tears down EVERY provider (the Default's `stop()` is a no-op).
  `start_api_server` (the `--slack-only`/headless path) never calls
  `setup_tunnel`, so it needs no hook.
  Import direction: `tunnel/` imports
  `kiro_crew.platform.context`; `platform/` keeps zero imports of `kiro_crew.tunnel`.
  **The relay client in the slot.** `build_default_context` fills the slot through
  `platform/bootstrap.py::_public_tunnel_provider`: the no-op
  `DefaultTunnelProvider` unless `edition_locks.py::relay_selected` says
  `tunnel.relay_enabled` asks for the relay and `local_enable_locked("tunnel")` is
  false, and
  then `bootstrap.py::LazyRelayTunnelProvider`, which builds
  `relay_client/provider.py::public_tunnel_provider`'s `RelayTunnelProvider`, the
  Kiro relay's host leg (protocol v1), on its first `start()` or `status_snapshot()`.
  Neither `relay_selected` nor the wrapper imports `relay_client/`, so a composition
  that never starts a tunnel (a hook, an MCP server, a CLI command) never loads it;
  `_start_aea_tunnel` hands the guard the loaded provider. Only the
  public composition calls it, so a companion that composes its own context keeps
  its own provider and never gets the relay client. The choice is made once, at
  composition (the key is `restart=True`), and construction does no I/O. The manager stays edition-neutral
  and drives it like any provider: `start()` is reached only through
  `tunnel/setup.py`'s `--no-tunnel` and token-auth gates, and the provider's
  `ensure_available()` only reports state, because the on-demand link path that
  calls it passes neither gate. Relayed requests go to the gateway's own loopback
  TCP listener through `relay_client/ingress.py::LoopbackIngress`, with headers
  stamped by the dashboard app's `dashboard/kiro_relay/ingress.py::RelayIngress`,
  which owns the relay-path header rule (the caller in `x-kiro-relay-user` and the
  per-process handover credential). The gateway publishes that app's ingress to the
  relay client in `_start_aea_tunnel` only when `relay_selected` says yes,
  before the tunnel starts.

  **Which Crews host.** `remote_control/hosting.py::relay_requested` is the one
  answer, and `relay_selected`, `RelaySettings.from_config`, the Remote Control
  guard and `remote_control/setting.py::requested` all ask it. `tunnel.relay_enabled`
  stores three values: `true` (`kirocrew remote-control on`) hosts, `false`
  (`off`, a pod seed, or a full save by an older build, whose default was `false`)
  never hosts, and unset
  (`null` or absent, the field default) hosts on a personal sign-in
  (`tunnel.relay_lease_credential` empty or `kiro-sign-in`, no
  `relay_lease_token_type`, and no `KIROCREW_WORKLOAD_IDENTITY`), and when
  `tunnel.relay_lease_credential` names a credential other than `kiro-sign-in`
  and it is a team key (`relay_lease_token_type` `API_KEY`) or the deployment sets
  `KIROCREW_WORKLOAD_IDENTITY`. A stored value always wins, so no install is
  migrated: an older install that stores nothing hosts after the upgrade on a
  personal sign-in or a team key, and `kirocrew remote-control off` stores `false`.
  A personal Crew that hosts only by default (`hosting.py::personal_by_default`) is
  quiet while it cannot host yet: `/api/tunnel/status` keeps the reason in `error`
  and adds `reason: "personal_default"` while the state is `starting`,
  `reconnecting` or `stopped` with no error or with an eligibility hold, and the
  Overview tile renders nothing for it. The lease client raises its sign-in and
  access-refusal holds with `cannot_host_yet` (`lease.py::_Later`,
  `token_source.py::HostTokenRetryLater`); the relay client's snapshot and
  `tunnel/manager.py::TunnelStatus` carry it. A fault on the way (a timeout, a
  refused connection, a 5xx) and an `error` state are never marked, so they show
  as for any Crew. A gateway bound to one non-loopback address
  (`provider.py::RelayBindUnreachable`) leaves such a Crew `stopped` with one
  WARNING, until a start on a loopback or wildcard bind; any other unusable setting
  stays an `error`. A Crew with no Kiro sign-in or no Kiro profile is held like
  Builder ID (`LeaseSignInCannotHost`, 60 s recheck), at INFO when it was never
  signed in. The rule reads only the
  config object and the environment, so `relay_selected` stays free of I/O.
  `tunnel.relay_enabled` is a fail-closed path (`validation._FAIL_CLOSED_PATHS`):
  a quoted `"false"` is kept and reads as off instead of falling back to unset.
  `gateway --test-mode` and `--seed` imply `--no-tunnel`, so a test or seeded
  gateway never registers whatever its config. The first time a Crew connects
  only because of the unset default, `remote_control/default_notice.py` logs one
  line and rings one `system.agent` bell note naming who can now reach it and the
  off command, and records it in `<data home>/remote-control-notice.json` so it is
  said once. A personal Crew's text (`PERSONAL_TEXT`) says only the owner's own
  Kiro account can reach it, that it reaches their chats and settings, and both
  off routes; a team or workload Crew keeps `TEXT`. The gateway picks between them
  from the config the relay started with (`server_runtime/tunnel.py`), not from a
  later edit. `GET /api/remote-control`
  adds `cannot_host_yet: true` when the relay client's snapshot carries that flag
  on a Crew `personal_by_default` holds for, and the Settings Remote Control card
  then shows one line in place of its not-connected hints. A bind the relay cannot
  reach (`stopped`) is not marked there: no sign-in helps it. The route also adds
  `stop_reason`, the Tunnel tile's error, while the relay client has stopped and
  does not retry, and reports `restart_needed` while a relay that is not connected
  runs on `tunnel.relay_lease_*` values since changed to ones the relay's settings
  check passes, or whose start those values refused once the saved ones pass. A Builder ID or social sign-in, which can never host, is refused
  before any request as `lease.LeaseSignInCannotHost`; the lease client holds on a
  fixed `SIGN_IN_CANNOT_HOST_RECHECK_SECONDS` step and logs it once. With the switch off, it imports no relay client modules;
  the headless API server builds none, so the relay client does not start there.
  The client binds the host connection in that ingress once `ready` arrives, with
  the Crew kind and owner the host token names, and unbinds it when the connection
  ends. Each connection records its host credential, which a service source answers
  with (`relay_client/services.py::host_credential`), at `ready`, and drops it as
  soon as it starts to close.
  When the relay sends `reconnect` (`max-age` or `drain`), the client opens
  the next connection before the old one closes (`client.py::RelayClient._move`).
  A move whose replacement is ready while the old connection still serves leaves
  no gap, so it keeps `connected_at` and the status uptime goes on; a move whose
  old connection ended first, and a redial after an end, start it again. Each
  move writes one INFO line,
  `relay connection moved (<reason>); <n> moves since the relay client started`,
  that passes the `kiro_crew` gate at its WARNING default through
  `log_gate.info_past_default_gate`, the helper `dashboard/ws_close_log.py` uses. A drain the relay ends with 1012 while relayed
  HTTP requests are still open logs how many it cut, at WARNING
  (`test_relay_client_move_visible.py`). The loopback session keeps no cookies and follows no redirects. The host
  token comes through `relay_client/token_source.py::HostTokenSource`. When
  `tunnel.relay_lease_url` names a lease service, the source is the lease client,
  `relay_client/lease.py::LeaseHostTokenSource`: it calls `RenewCrewLease` on the
  answer's schedule with the credential `tunnel.relay_lease_credential` points at
  (`secret://NAME` or a file, never the value), and hands each new host token to
  the client. When it is empty and no edition names the relay, the lease client
  calls the built-in control plane URL for the Crew's Region: the sign-in
  profile's (`lease.py::built_in_lease_url`), else
  `provider.py::RelaySettings.built_in_lease_url`: `tunnel.relay_lease_region`,
  us-east-1 when that is empty, for a crew key and a JWT-SVID lease alike. A value the person did not give (absent, null, empty or
  blank) leases from us-east-1; any value they gave must be a known Region, or the
  relay refuses and sends nothing. A Region outside
  the table refuses to start the relay, never another Region. A set
  `tunnel.relay_lease_url` must name exactly one of that table's hosts, or one of
  the exact host names in the `KIROCREW_RELAY_LEASE_HOSTS` environment variable
  (comma-separated, read once when the lease module loads; no setting can add one),
  on the default https port, or loopback for a local test lease service
  (`lease.py::lease_service_url_problem`); any other host refuses the start, and
  every call checks its URL again before the credential goes in a header. With `kiro-sign-in`, or with the
  credential and `tunnel.relay_lease_token_type` both empty while neither
  `KIROCREW_WORKLOAD_IDENTITY` (`kiro_crew/workload_identity.py`) nor the
  `agent_identity` seam names a workload identity (`provider.py::RelaySettings.validate`), a
  personal Crew leases with the Crew's
  own Kiro sign-in (`relay_client/lease_signin.py::read_lease_sign_in`), refreshed
  as needed, and sends that sign-in's `profileArn`. Each call's `connectedCount` is `RelayClient.connected_people()`:
  the distinct relayed callers with a WebSocket open on a serving connection, so
  one person on two tabs counts once. It is display-only, so a count that cannot
  be read is sent as 0 and never fails the renewal. Each call's
  `relay.connectionStatus` is `RelayClient.relay_connected()`; the call before the
  dial sends `NOT_CONNECTED`, so a connection reaching `ready` calls
  `HostTokenSource.relay_ready()`, and the lease client renews at once (a hold
  still applying) when the last call it sent said `NOT_CONNECTED`. Teammates'
  Crew lists read the control plane's copy, so without it a started host reads
  as reconnecting until the next renewal, about a minute. A refusal's status text and
  log line end with the service's own `message` (`lease.py::refusal_message`):
  whitespace collapsed, credentials redacted, at most 200 characters, and dropped
  whole when it holds an ARN (`arn:`, spaces allowed before the colon), twelve
  digits with at most one space, `.` or `-` between any two, an AWS access key
  id, or a character outside ASCII letters, digits, spaces and `.,;:'()?!-`,
  since teammates can read the tunnel status. A workload lease's refusals are in
  [kas-auth](kas-auth.md#workload-identity-in-place-of-a-sign-in). When the relay stops, it
  makes one best-effort `ReleaseCrewInstanceLease` call, bounded by `RELEASE_TIMEOUT_SECONDS`, so the
  Crew shows as disconnected, and a team Crew can move to another instance, as
  soon as it stops instead of when the lease lapses. With no lease service, the
  default source refuses, so the client reports why it cannot connect.
  `relay_client/` imports nothing from `kiro_crew.tunnel`, which keeps the import
  direction above.
- `dashboard/server.py` (the gate in `dashboard/server_runtime/tunnel.py`) — tunnel enable-gate
  ORs in `current_context().tunnel.enabled()`. **Dashboard contributor:**
  in `start_dashboard` only, the `/api/sso-login` route binds
  `dashboard.sso_login_handler()` (or the built-in stub when `None`),
  `dashboard.contribute_routes(app)` mounts edition routes before the SPA
  catch-all + `AppRunner.setup()`, and `dashboard.start_services(app)` /
  `stop_services(app)` ride `app.on_startup` / `app.on_cleanup` — appended BEFORE
  `runner.setup()` freezes the signal lists. The sync calls fail-closed via
  `safe_context_call`; the two async lifecycle hooks via `async_safe_context_call`
  (the async sibling — same re-raise-`PlatformCompositionError` / degrade-other
  contract, centralized so the fail-closed policy cannot diverge). `stop_services`
  takes the same `app` handle as `start_services` (symmetric) so a companion need
  not stash services in process-global state. `start_services` is awaited before the
  whole application answers. Every enabled app is still owed its start then, and none starts before
  `start_services` has returned: it must not wait for an app, and leaves that to a task.
- `dashboard/server_runtime/security_middleware.py` `_mixed_internal_api_paths()` — unions
  `dashboard.mixed_internal_api_paths()` into the module-level
  `_MIXED_INTERNAL_API_PATHS` at BOTH `token_auth_middleware` construction sites
  (the dashboard chain and the headless `--slack-only` one), so the two cannot
  gate different route sets. It exists because an edition mounts its routes
  through `contribute_routes`, so the core cannot name them in a frozenset —
  without it an edition's own MCP tool authenticating with the loopback
  `X-Internal-Secret` handshake is not recognized as internal at all and answers
  `Token required` on every call. ADD-ONLY with two core-enforced limits: a
  contributed path matching a CORE STRICT entry is DROPPED and SEL-audited
  (strict hard-denies off-loopback where mixed accepts a validated cookie, so
  admitting one would soften a deliberately loopback-only route), and the result
  is a union so a contribution can never remove a core entry. BOTH outcomes are
  recorded — the admitted set is logged and SEL-audited at composition time
  alongside the drop audit, because a dropped contribution is invisible to the
  EDITION while an honoured one is invisible to the OPERATOR, and SEL is what has
  to distinguish a widened deployment from stock; a public build contributes
  nothing and stays silent. The degraded-contributor path goes through
  `safe_context_call`, not a hand-written `try/except`: a
  `PlatformCompositionError` is RE-RAISED (a host that could not compose its
  companion must abort, never fall back to open-source defaults) while any other
  contributor failure degrades to no contribution. The contribution is also
  MATERIALIZED inside that thunk, so a generator raising part-way through
  iteration degrades instead of escaping middleware construction and stopping the
  gateway from binding at all. The overlap is checked in BOTH directions by
  `_would_soften_a_strict_path`: the request is what
  gets prefix-matched, so a contributed ANCESTOR of a strict entry reclassifies it
  exactly as a child does — a request for the strict path then matches both sets,
  and token_auth's off-loopback arm tests `_matches_mixed` first. Every degraded
  contributor shape — raising, absent method, non-iterable, non-path entries —
  contributes nothing rather than widening the set on a value the core could not
  check; a contributor predating the seam is NOT logged as a fault, while one
  that raises is.
- `dashboard/handlers_system.py` — `frontend_rum_config()` added to the status
  payload only when non-None.
- `config/loader.py` `build_provider_factory(cfg)` — the
  LLM-provider factory build sites (`cli_chat`, `cli_server`,
  `session.reload_provider_factory`, `slack/gateway`, `cli`, `cli_commands_eval`, `cli_knowledge`) route
  through `current_context().providers.create_factory(cfg)` instead of
  `cfg.create_provider_factory()` directly. The Default returns exactly
  `cfg.create_provider_factory()` (identity), so the public edition is unchanged;
  the companion selects its Bedrock-hosted backend only when opted in. The
  fallback is passed as a lazy `fallback_factory` so the happy path builds the
  factory exactly once (no eager double-build) and a failure inside the fallback
  is still caught by the shim.
- `dashboard/handlers/knowledge_lifecycle.py` — the `SyncScheduler` connector map merges
  `current_context().knowledge.extra_connectors(cfg)` after the built-ins
  (`local_folder`/`obsidian_vault`); Default returns `{}` so standalone is
  unchanged.
- `cli.py` `main` (jail gate, factored into `cli_jail._jail_reexec_gate`) +
  `cli_doctor.py` — for `_JAILED_COMMANDS`
  (`chat`/`run`/`consolidate`/`eval` — the rule is "every command that
  builds a provider factory / runs in-process agent work"; `gateway` is excluded
  so its execv self-update path is never nested in a jail). Order: (0) **re-entry
  guard** — if the `KIROCREW_JAILED` marker is PRESENT (any non-empty value) we
  are already the jailed child, so return immediately (no re-probe / re-jail).
  The gate sets this marker right before invoking the backend so the re-exec'd
  child inherits it; a `try/finally` restores the prior value on the no-re-exec
  paths so it never leaks into an in-process run. A companion that re-execs with
  a fresh environment MUST set the marker to any non-empty value (detection is by
  presence, not truthiness) or the on-mode child would re-probe, get an "already
  jailed" `None`, and deadlock on the fail-closed floor. (1) if `off` this
  invocation (`--no-jail` OR `KIROCREW_NO_JAIL` truthy — `1`/`true`/`yes`/`on`
  via the shared `env_flag_enabled`, so a `=0`/`=false` typo does NOT bypass
  isolation), or the re-normalized `agent.jail` mode is `off`, return and run
  in-process (no probe). (2) Probe `current_context().jail.available()`: a clean
  `False` (the public Default) is a pure no-op even under `mode == "on"` (exactly
  as the help text promises) and `_child_argv()` is not even built; a
  `PlatformCompositionError` always propagates; a *transient probe error* degrades
  to no-op under `auto` but FAILS CLOSED (`exit 2`) under `on` (availability
  unknown ≠ absent — an on-mode host must not run un-jailed on a flaky probe).
  (3) With a backend present, `jail.maybe_reexec_into_jail(_child_argv(), mode)`
  runs; a non-`None` return is the jailed child's exit code (propagated via
  `sys.exit`). Single fail-closed floor: under `mode == "on"`, anything other than
  a real re-exec (`None` return OR a swallowed backend error) refuses to run
  un-jailed (`exit 2`). The mode is re-normalized at the gate via `_normalize_jail`
  (so a programmatically-set off-spec value is handled like the load-time path);
  `--no-jail` is accepted on every jailed subparser. `cli_doctor` reports
  `jail.available()` / `status_detail()`. The host probes a companion backend
  builds on — `sandbox.userns_available()` / `sandbox.is_wsl()` — are CACHED
  and never block on a running event loop (`userns_available()` delegates to
  the probe-cache machinery; a cold on-loop call defers to the background warm
  and returns `False` with a transient classification). Boot code should call
  `sandbox.prewarm_backend()` before companion composition so the cache is warm
  by the time a jail backend probes it.


### Edition seam additions (v1, no `CONTRACT_VERSION` bump)

Existing-Protocol methods added / wired so a companion can re-introduce behavior
the public fork dropped without the core importing it. All are v1 additions (a
`Default*` no-op reproduces today's OSS behavior exactly — a standalone process
is byte-identical) with no `CONTRACT_VERSION` bump.

- `AgentRuntime.works_in_place(repo: str) -> bool`: asked by
  `crewmate_worktree.ensure` with the real path of a repository's checkout root,
  before it makes a Bot worktree of it. Exactly `True` means the repository's build
  needs its checkout where it is: the Bot gets no worktree of it (no branch
  is cut, no folder is made) and the worker's project is left where it was, as for
  a path in no repository (crew-mode.md, "Each Bot works in a git worktree of its
  own"). Asked off the event loop, so it may read the filesystem. Default `False`
  (every repository gets a Bot worktree). The read goes through
  `safe_context_call`, so an older companion's `AttributeError`, or any other
  raise, answers `False`, and `PlatformCompositionError` propagates out of
  `ensure`.
- `SandboxPolicy.session_masks(identity: SpawnIdentity) -> SessionMasks`: asked by
  the agent launch tail (`acp/launch.py::resolve_session_masks`) once per spawn, off
  the event loop, with `SpawnIdentity.session_key` naming the session the process is
  started for (empty for a pooled or background runtime). Its hidden directories must
  exist before spawning and join the harness's mask. All paths and containment checks
  use canonical spellings; its existing read-only directories become live read-only
  windows strictly inside its own mask, never inside a harness mask. ADD-only and
  fail-closed, including a wrap that returns unwrapped argv; the contract is in
  [security](security.md) ("Per-session masks"). Default `SessionMasks()`; a
  companion without the method asks for nothing.
- `AgentRuntime.worker_worktree_subpath(repo: str) -> tuple[str, ...] | None`:
  asked by `crewmate_worktree.ensure` on a worker's turn, with the repository's
  checkout root. `None` (Default): the Bot's one shared worktree, as above. One to
  three plain folder names (each one the name cleaning keeps as it is, never `.`
  or `..`): the worker gets its own worktree at
  `<Bot worktrees>/workers/<worker>/<names...>` on
  `<prefix><slug>/<worker>/<repo>`, removed when its session is closed
  (crew-mode.md). Any other answer is `None` with a warning; read through
  `safe_context_call` like `works_in_place`. `spawn_run`'s `isolate: "worktree"`
  (`make_run_worktree`) asks it too and refuses a repository it gives a layout
  for, since the run's folder beside the checkout has none (subagent.md).
- `AgentRuntime.prepare_worktree(repo: str, path: str) -> None`: called by
  `crewmate_worktree.ensure` once, right after a `git worktree add` it made
  succeeds, in either layout. A raise undoes the add (folder, registration, and
  a branch it cut) and refuses that worktree. Default: nothing; a runtime without
  the method skips it.
- `AgentRuntime.release_worktree(repo: str, path: str) -> None`: called after
  each `git worktree remove` the gateway runs on a Bot's worktree succeeds. A
  kept (dirty) worktree is not released, and a raise is logged. Default: nothing.
- `SlackEnterpriseGate.heartbeat_safe_tools() -> frozenset[str]` — consulted by
  `slack/gateway_runtime/tool_policy.py::_is_heartbeat_safe_tool` after the core
  branches, matched only as the exact trusted `@server/tool` identity. Default
  `frozenset()`. ADD-only; never sourced from config. The `@server/` prefixes of
  its pins also decide which default-spec servers
  `worker_agent.heartbeat_mirrored_servers()` mounts on the heartbeat agent after
  `HEARTBEAT_MIRRORED_SERVERS`: each is copied verbatim (narrowing filters
  included) minus `autoApprove`, which would let kiro-cli approve a call before
  `_heartbeat_approval` and its SEL audit saw it; a name the default spec does not
  mount is skipped; the spawn-path fingerprint and freshness check read the same
  list. The read goes through `safe_context_call`, so an older companion's
  `AttributeError` degrades to the core list and `PlatformCompositionError`
  re-raises.
- `AppsLoader.registry_rows() -> List[Dict]` — ADD-only merged by
  `apps/registry_pipeline/sources.py::_load_registry_file` after bundled `app-registry.json`
  (same-`name` core row wins). Default `[]`.
- `AppsLoader.default_registries() -> List[Dict]` — external app registries the
  edition pins, merged with the operator's `config.registries` by
  `apps/registry_pipeline/sources.py::_effective_registries`, which is the single list every
  registry consumer reads (index fetch/refresh, the trusted-host allowlist, row
  lookup, install, the blob-proxy allowlist). Rows are the field shape of
  `ExternalRegistryConfig` (`{name, repo, branch, label, review, trust}`).
  `label` (a display name shown instead of the `name` id) and `review` (`""` /
  `"curated"` / `"community"`, which badge the dashboard renders) are display-only
  and change no security posture; an unrecognised `review` degrades to `""` (no
  claim) and is logged, never dropping the row, since a display field must not be
  able to remove a registry from install and the security gates. `label` never replaces
  the id: cache paths and installed apps' `_registry` tags are keyed by it. Unlike
  `registry_rows`, the **edition row wins** a `name` collision — and when the two
  rows name DIFFERENT repositories, **neither** is served, because the index cache
  is keyed by name and the displaced row's cache would otherwise be read under the
  winner's identity. Merged at the
  consumption sites, never inside `KiroCrewConfig`, so a config save can never
  persist an edition default into the operator's file. Default `[]`.
  A row may carry `allowDefaultInstall: true`, which lets that registry's index
  mark apps `defaultInstall` for a one-time install and trust grant on first
  boot. Honoured only for a pinned row in force at the `owner` tier; contract in
  [app-kit-platform](app-kit-platform.md) §15.1.
  A row may also carry `appNamespace: "<namespace>"`. An app installed from that
  registry then has the public app id `<namespace>.<name>` in `kirocrew.app.*`
  metrics instead of `private` (`apps/store_origin.py`). Read only from a pinned
  build row that is still served (a name an operator registry also claims is
  served by neither, so stays `private`), and only when that registry's cached
  index lists the app at the clone target its install record names. An id that
  does not match `^[a-z0-9][a-z0-9._-]{0,63}$` stays
  `private`. A destination sees these names only when it lists
  the namespace in `OtlpDestination.named_entity_namespaces`; otherwise it gets `private`.
- `TelemetryProvider.otlp_destinations(cfg) -> Sequence[OtlpDestination]` — the
  OTLP collectors this edition sends telemetry to. Read by
  `metrics/provider.py::_otlp_destinations` once per recorder build (through
  `safe_context_call`, fallback `()`), which attaches one
  `PeriodicExportingMetricReader` per destination naming the `"metrics"` signal,
  AFTER the built-in local JSONL reader. ADD-only: an edition can add a
  destination but can never remove or replace the local sink, relax consent or
  attribute sanitisation, or set the export cadence. `OtlpDestination` carries
  `name` (non-secret, log-safe — the endpoint value is never logged), `endpoint`,
  `signals`, and an optional authenticated `session`; the session is the seam a
  ROTATING credential composes against, since `requests` re-evaluates
  `Session.auth` per export where `OTEL_EXPORTER_OTLP_HEADERS` freezes at
  construction (a destination built in code carries static headers on
  `Session.headers`; one declared as data names them in `headers_env`).
  Must be cheap and side-effect-free per call: it is read once per recorder build
  AND on every egress-posture read (Privacy panel status, each `telemetry.enabled`
  write), so an edition builds its transport once rather than minting a credential
  inside it. A provider that does not implement the method answers "no
  destinations" rather than "unknown", so a pre-seam edition keeps the two
  surfaces agreeing. Signal-agnostic on purpose: the OTLP metric, span and log
  exporters take the same constructor arguments, so a later core that emits traces
  or logs reads the same descriptor instead of needing another method. Deny-by-
  default — an empty `endpoint`, or a signal this core does not emit, is dropped.
  Default: one destination for a non-empty `telemetry.otlp_endpoint`
  (byte-identical to the endpoint-only exporter it replaced), then one per
  enabled `telemetry.otlp_endpoints` entry; none when neither is set.
  An override that should keep the operator's entries returns
  `metrics.otlp_endpoints.config_destinations(cfg)` first; a destination it
  returns from code cannot be removed or turned off from config (the Privacy panel
  lists it as set by the build), and still passes every gate.
- `DashboardContributor.on_user_message(app, message)` — fired once per user
  message by `dashboard/chat_api/chat_send.py::api_chat` before the turn, inside a
  fail-safe `safe_context_call`. OBSERVER only. Default no-op.
- `McpToolingProvider.extra_skills()` — WIRED: `SkillsLoader.__init__`
  appends returned paths as lowest-precedence extra skill roots (sensitivity- +
  existence-checked), and the loader asks again before each catalog walk
  (`_refresh_edition_paths`): a changed answer replaces those roots, a failed
  lookup keeps them. Default `[]`.
- `AgentCatalogProvider.builtin_agents() -> List[Dict[str, Any]]` — ADD-only
  agent-catalog rows merged by `agent_discovery.list_agents()` AFTER the on-disk
  scan of `~/.kiro/agents` and, when the caller supplies a `project_dir`,
  `<project>/.kiro/agents` (via `_with_edition_agents`, through
  `safe_context_call`), de-duped by name so an on-disk agent of the same name
  wins. Within the on-disk scan a **project** agent shadows a user-level one of
  the same name (and the shadowing is logged), mirroring kiro-cli — which resolves
  `--agent` against its cwd first, and which Kiro Crew spawns with the session's
  project directory as that cwd, so the project entry is the one that would
  actually run. Kiro Crew's legacy `<project>/.kiro/*.agent-spec.json` convention is
  deliberately NOT scanned here (only the Slack handler opts into it): kiro-cli
  cannot activate such a name, and this list is a dispatch surface. Each row is a
  plain dict of `AgentInfo` fields (`name` required;
  `filename`/`description`/`model`/`skills`/`mcp_servers`/`source`/`package`/`scope`
  optional). **EXECUTABLE INVARIANT:** every returned row MUST be spawnable —
  the edition guarantees a resolvable agent config exists for its `name`
  (materialized under `~/.kiro/agents` or otherwise resolvable by the ACP
  backend). `list_agents()` is the single executable-agent allowlist consumed by
  `_do_agents_sync()` (which PERSISTS rows into `config.json`'s `cfg.agents`),
  `subagent._validate_agent()` (spawn), and conductor generation, so a
  catalog-only row with no config behind it would be persisted and offered for
  spawning yet fail at ACP `session/set_mode` — do NOT return non-executable
  rows. Default `[]` (discovery is the on-disk scan only). **Split out of
  `McpToolingProvider` into its own Protocol** — agent-catalog contribution is a
  distinct concern from MCP tooling; each edition hook lands on its own interface
  rather than accreting onto the nearest existing one.
- **Agent packages + plugins.** Beside install/uninstall for MCP servers and
  skills, `install_agent/uninstall_agent(package)` let an edition manage the agent
  packages `list_agents()` shows
  (`POST /api/capability/agents/{install,uninstall}`); both rebuild the
  agent config and clear the `list_agents()` cache, because an agent package
  carries agents PLUS its own skills and prompt sources.
  Alongside them, three ops cover **plugin packages** — agent-client integrations
  an edition's package manager installs next to the agent packages themselves:
  `async list_plugins() -> List[Dict[str, Any]]` (informational rows),
  `async plugins_out_of_sync() -> List[str]` (the DRIFT set: packages installed as
  agents but missing their plugin counterpart — which presents to a user as an
  agent their client cannot see), and `async sync_plugins() -> CapabilityResult`
  (the writer that reconciles the drift). `GET /api/capability/plugins` returns the
  rows and the drift set in ONE response so the UI cannot render a list and a
  reconcile affordance that disagree mid-install. All three are deliberately
  client-agnostic: the core neither knows nor names any particular editor or CLI,
  and an edition with no plugin concept returns `[]`/`[]` — for
  `plugins_out_of_sync` an empty list genuinely means "in sync", which is why its
  Default is not a fail-closed error like the mutation stubs.
  **Implementer note (learned wiring a real edition):** package managers commonly
  publish one plugin per package SUBSET (`<Package>-<subset>`) while agent
  packages carry the bare `<Package>`. Comparing the two name spaces directly
  reports EVERY package as drifted. Resolve a plugin's owner by matching against
  the known installed package set (longest match wins) rather than splitting on a
  separator — a split silently misattributes any package whose own name contains
  that separator, which makes the package permanently "drifted" so every
  `sync_plugins` reinstalls a plugin that already exists.
- `CapabilityManager` (operations-based external package/capability manager).
  The seam names OPERATIONS, not a binary whose exact CLI grammar the core would
  hardcode: the
  edition implements OPERATIONS and OWNS its own invocation grammar, output
  parsing, and error translation; the core (`/api/capability/*` handlers +
  `mcp.py` uninstall) calls an operation and only serializes the result / applies
  side effects (config sync, agent rebuild). Ops: `available() -> bool`
  (asked on every request and never cached by the core, so a CLI installed after
  boot is used from the next request; a manager MAY add an OPTIONAL synchronous,
  I/O-free `unavailable_reason() -> str` saying why it is unavailable and what to
  do, asked only right after `available()` returned False so it reads the state
  that probe left, which `BoundedCapabilityManager` passes through and MCP
  discovery search shows as the edition provider's `unavailable` outcome, see
  [mcp.md](../../architecture/mcp.md), "Availability is asked on every search"; it
  MAY also add an OPTIONAL synchronous, I/O-free `registry_name() -> str`, what its
  users call its MCP registry, which the MCP store shows as the source's name in
  place of "Packages");
  `async list_mcp()/list_skills()/list_agents() -> List[Dict[str, Any]]`
  (structured entries — the manager parses its own output; the core keeps no
  text grammar; **`list_skills()` containment invariant:** every skill row MUST
  live under an `McpToolingProvider.extra_skills()` root, because the skill
  browser (`/api/skills/<name>/-/tree` + detail) resolves paths by
  searching those roots — a row outside them lists but 404s on tree/detail, so an
  edition satisfying both Protocols MUST keep them consistent; the core enforces
  this at runtime — `collect_skills_blocking` logs a loud warning for any listed
  row outside every `extra_skills()` root. Two further constraints bind the keys
  an edition may hand out. **A root the core already keys itself is not
  `package/` territory:** `~/.kiro/skills`, the data home skills dir, configured
  `skills.extra_paths`, and the active project's `.kiro/skills` are keyed
  `kiro-user/`, `kiro-workspace/`, or unprefixed, so advertising one of them from
  `extra_skills()` (legitimate — it makes the loader index it) does NOT also
  expose it under `package/`; `_edition_package_roots()` computes that difference
  once and both catalog enumeration and path resolution read it, so the two
  cannot drift. **Resolution is exact-first and refuses ambiguity:** a
  `package/<name>` request prefers `<root>/<name>/SKILL.md` over a nested
  `<root>/<Pkg>/<name>/SKILL.md`, and when two DISTINCT files tie within a tier
  it resolves to `None` — HTTP 404, with the competing candidates logged — rather
  than picking one (paths that merely symlink to the same file are not a tie).
  **Each copy stays addressable by a qualified key:** `package/<qualifier>:<rel>`,
  where `<qualifier>` (`package_root_qualifier`) is 16 lowercase hex of a blake2b
  digest of the resolved package root, so a symlink alias of a root shares its
  qualifier (Windows' `\\?\` extended-length prefix is folded off first, so that
  spelling shares it too, and root and file identity comparisons fold it the same
  way), and the resolver searches only the root it names
  (`split_package_key` accepts that exact shape only, so a directory whose own
  name holds `:` still resolves unqualified). The catalog walks each package
  root on its own and `fold_package_keys` qualifies only a relative path that two
  distinct files claim; every other key stays `package/<rel>`. `/api/skills`
  rekeys each package row that shares its key with a different file to the
  catalog's key for that file (`_qualify_colliding_package_rows`), so an edition
  need not key same-named skills apart. The bare key two distinct files claim
  still resolves to `None` and 404s on detail. The `$` picker and a skills-only
  hook's directive both emit the qualifier-free leaf, because the `$` token
  grammar stops at `:`);
  `async install_mcp/uninstall_mcp(server_id)`,
  `async install_skill/uninstall_skill(package)`,
  `async install_agent/uninstall_agent(package)` → `CapabilityResult(ok, message)`
  (the manager translates its own errors — the core never matches
  package-manager error strings, and **no Amazon-internal `version_set` field is
  exposed** on the op or the public `/api/capability/skills/install` schema;
  **LIVENESS:** operations MUST be internally time-bounded — a slow companion
  op must not stall MCP handlers. As defense-in-depth the core also wraps every
  mutation op with `asyncio.wait_for` via
  `platform.capability_bound.BoundedCapabilityManager`, applied at **context
  composition** (`PlatformContext.__post_init__` binds every `CapabilityManager`
  once, idempotently — so the companion's `dataclasses.replace` path is not
  double-wrapped). Applying it at the seam — not at the dashboard accessor
  `_capability_manager()` — means EVERY reader of
  `current_context().capability_manager` inherits the bound, whether it goes
  through that accessor or reads the context directly (a subagent, conductor,
  MCP-tool, or apps-backend consumer), so a future non-dashboard call site cannot
  silently obtain an unbounded manager and reintroduce the hang class. Bounds are
  DIFFERENTIATED: tight `CAPABILITY_UNINSTALL_TIMEOUT` (60s) for uninstall,
  generous `CAPABILITY_INSTALL_TIMEOUT` (600s) for install so a legitimate cold
  package-manager download is not cancelled mid-mutation (which could leave
  partial state), and a tight `CAPABILITY_READ_TIMEOUT` (30s) on the async READ
  ops (`list_mcp`/`list_skills`/`list_agents`/`registry`/`list_plugins`/
  `plugins_out_of_sync`) — the dashboard POLLS those list endpoints, so a stalled
  unbounded read would accumulate pending gateway tasks on every poll (the same
  wedge class the bound exists to prevent), even though reads mutate nothing.
  `sync_plugins` takes the INSTALL bound (it may shell a package manager once per
  drifted package). Only the synchronous `available()` probe (no subprocess or network call; at most a cheap PATH lookup while a CLI is missing) and the optional, I/O-free `unavailable_reason()` and `registry_name()` beside it are unwrapped. `/api/mcp/apply` orders the two mutations to be both
  lock-safe and race-safe: it runs the companion `uninstall_mcp` calls FIRST, in
  a phase BEFORE acquiring the process-wide MCP file lock (`_get_mcp_lock`) —
  deduped by name, bounded-concurrent (`_MCP_DEFERRED_UNINSTALL_CONCURRENCY`)
  under ONE phase-level `asyncio.wait_for` deadline — then removes the scope-file
  config entries under the lock. So no slow companion op is awaited while the
  lock is held (no timeout×N stall, and the batch is capped by
  `_MCP_APPLY_MAX_CHANGES`), AND the package is removed before its config is
  (config removal is the last, lock-serialized step). Because the apply is a
  two-phase TRANSACTION and the file lock only serializes individual writes (not
  the phase boundary), the whole apply additionally runs under a process-wide
  async apply mutex (`_get_apply_lock`, spanning BOTH phases) so two concurrent
  applies cannot interleave (one re-adding a server from a preserved spec after
  another removed its package); the narrower file lock is retained inside for
  cross-process coordination with `bridges_mcp_config.py`;

  > **Uninstall ordering & the crash window.** Package-first ordering (chosen
  > for the concurrent-re-add TOCTOU fix above) flips the partial-failure
  > DIRECTION from benign (config removed, package orphaned-but-harmless) to
  > harmful (package removed, config persists → the server fails at every
  > subsequent session start until re-applied). The core closes this: BOTH phases
  > run inside one outer `try`, whose `finally` calls a guaranteed-cleanup sweep
  > (`_sweep_dangling_uninstalls`) that re-purges — via the shared, idempotent
  > `_purge_server_config` — the config of every REQUESTED uninstall the locked
  > loop did not reach. It sweeps by REQUEST, matching Phase 2's own uninstall
  > branch (which removes config unconditionally, without consulting the companion
  > outcome): keying on the request rather than on a `capability_results` entry
  > closes the window where a cancellation lands the instant AFTER the companion
  > removed a package but BEFORE its result was recorded (which would otherwise
  > leave config dangling). Removing config for a requested uninstall is the user's
  > intent and errs toward the BENIGN failure direction (config gone, package
  > possibly orphaned-but-harmless — recoverable by reinstall) rather than the
  > harmful one. Wrapping BOTH phases (not just the locked loop) is load-bearing: a
  > `CancelledError` raised DURING Phase 1 — gateway shutdown / client disconnect,
  > before the Phase-2 lock is ever taken — must still trigger the sweep. The sweep
  > is a blocking acquire→purge→release (its own `_McpFileLockSync`) dispatched to
  > a **worker thread** via `run_in_executor`, and the `finally` awaits that future
  > to completion (shielded) before re-raising. Running it off the event loop
  > satisfies two constraints at once: (1) **deadlock-free** — a loop-blocking
  > acquire here would wedge any other task that holds the MCP lock (it could never
  > resume to release it), violating `no-blocking-call-on-event-loop`; off the loop
  > the lock-holder resumes normally; and (2) **runs-to-completion** — a worker
  > thread is not cancelled when the request task is, and awaiting the future
  > before re-raising means the purge finishes even on cancellation (an
  > un-awaited/shield-only future would run orphaned and loop teardown could
  > destroy it mid-write). This narrows the window to the irreducible hard-kill
  > case (SIGKILL / power loss between the Phase-1 op and the config write), which
  > is itself self-healing: the same package-then-config apply is idempotent, so a
  > re-apply (or a manual uninstall) converges the state. `list_mcp` is a pass-
  > through read and does NOT auto-reconcile — the sweep + idempotent re-apply are
  > the recovery path.

  `async registry(query: str | None = None) -> List[Dict]` (the manager parses its
  own registry output into entries; the core passes them through as
  `{"servers": [...]}`). MCP discovery reads each row's `id`, `title`,
  `description`, `installed` and an optional `featured`: a row whose `featured`
  is literally `true` joins the Browse view's starting list after the
  bundled rows (`CapabilityProvider.featured`), and is all an edition that
  withholds the official registry shows there. That list reads the unfiltered
  listing, so a featured row must fall within its first `_LIST_LIMIT_GUARD`
  rows. The public
  `DefaultCapabilityManager.available()` is `False` → the handlers return HTTP 503;
  a companion implements registry-backed management. The Protocol names
  operations so no external CLI grammar fossilizes in the core. An MCP
  provider's `is_available` (the capability one asks `available()`) is an
  edition hook and may block, so `mcp_providers.base.ProviderRegistry.search_with_outcomes`, the
  async `mcp_discover` handlers and the MCP change-card reader never call it on
  the event loop; each runs it through `asyncio.to_thread`.

  > `query` is an optional free-text filter HINT, sent only by MCP discovery
  > search (`mcp_providers/capability.py`); the browse endpoint
  > `GET /api/capability/mcp/registry` omits it and gets the full listing. The
  > provider hands on at most `_LIST_LIMIT_GUARD` (500) entries, and when a query
  > is present that cap applies to the MATCHES: it bounds the fan-out, never the
  > searchable window. So a manager whose registry is larger than the cap does NOT
  > have to filter server-side to stay searchable, and ignoring the hint costs
  > nothing but the work of returning its own catalog — it is a cost hint, not a
  > correctness one. The hint is feature-detected on the signature
  > (`mcp_utils.registry_accepts_query`) and forwarded by
  > `BoundedCapabilityManager`, so an edition still on the zero-arg signature
  > keeps working.

  **Second consumer — App Kit dependency resolution.** `apps/dependencies.py`
  resolves an app manifest's `dependencies.capabilities.{mcp,skills}` through
  `install_mcp`/`install_skill` (and `uninstall_*` on cleanup) rather than
  shelling out to a named binary, reading the manager via `current_context()` so
  it inherits the `BoundedCapabilityManager` timeout wrapper. The seam is probed
  **lazily** — a commands-only manifest never touches it. When `available()` is
  `False` the entries are recorded as `failed` (unresolved) and the app still
  installs, so a public install surfaces the unmet dependency instead of silently
  reporting success. `dependencies.capabilities.agents` is **declarable but never
  gateway-installed**: `CapabilityManager` does expose `install_agent` /
  `uninstall_agent` (and `/api/capability/agents/{install,uninstall}` routes),
  but `apps/dependencies.py` does not call `install_agent`, so those entries
  always report unresolved — declare them `managedBy: app` or install them out
  of band. The wire key `aim`
  is a deprecated READ alias (`Dependencies.from_dict`) that is never
  re-emitted, so a manifest round-trip migrates it; ledger keys/types likewise
  resolve the pre-rename `aim/*` / `aim.*` spellings so an upgraded install does
  not orphan tracked dependencies.
- `McpToolingProvider.custom_agent_servers() -> Tuple[str, ...]` — WIRED:
  `acp/default_crew_servers.with_default_crew_servers` adds each named
  `extra_mcp_servers()` entry this host supplies to the spec a custom agent's
  session runs, at spawn and never in the user's file, built as
  `mcp_sources.seed_edition_servers` builds it and without `autoApprove`, under
  the custom-agent opt-outs, and not for a Crew Mode conductor. Where a wildcard
  of the agent's own `allowedTools` reaches it, kiro-cli does not get it. KAS
  adds an `ask` rule for `<server>/*` whenever `allowedTools` is a non-empty
  list, unless it names the server and no wildcard reaches it after trimming
  entries. Its calls still prompt otherwise, and a KAS agent that grants no
  tools gets it too. A `permissions` block that would not carry the required
  rule keeps it out there as well. An edition check
  that reports where it is mounted judges the spec
  `default_crew_servers.session_spec_on(backend, agent, spec)` returns, the one
  list of the spawns that add it, so it never counts the server where a spawn
  does not add it. Read through `getattr`, so an edition provider that predates
  it names none. Default `()`. v1 addition, no `CONTRACT_VERSION` bump.
- `McpToolingProvider.launch_token_normalizer(token: str) -> str` — WIRED:
  `mcp_gateway.launch_approval_normalize.normalized_command_hash` maps each
  argument of an MCP launch through it (the command stays literal in the
  digest, so a changed program is still refused), in the gateway's rewrite pass
  (`LaunchApprovals.admit`) and the operator's approval writer
  (`launch_approval.approve`), so an approved launch whose only change is a
  folded version folder keeps its approval (security.md). `hashing.hash_command`
  never calls it, so the pool key, the broker stub and gatewayd's check stay
  literal. A launch whose arguments it leaves unchanged, a call that raises or returns a
  non-string, and a provider without the method (read through `getattr`) fold
  nothing. Default returns the token unchanged. v1 addition, no
  `CONTRACT_VERSION` bump.
- `McpToolingProvider.mcp_call_meta(server: str, session_key: str,
  command_args_hash: str, env_hash: str) -> Dict[str, Optional[str]]` — WIRED:
  the `params._meta` keys the gateway alone sets on a `tools/call` to `server`
  from `session_key` (`""` when the gateway cannot name the caller).
  `backend_stubs.forward_from_stub` calls it for every `tools/call`,
  synchronously on gatewayd's loop, in the same step as the caller block, so no
  await separates the two; `backend_wire._apply_edition_call_meta` applies the
  answer right after `backend._strip_caller_meta`. Each named key is first
  removed from what the stub sent, then set when its value is a non-empty
  string, so a stub can never name its own value. Every key must have the form
  `prefix/name`; an answer with any other key, a non-string value, or a hook that
  raises is a failed lookup, and the gateway then drops every `prefix/name` key
  the stub sent and sets none (fail closed; the call is still forwarded).
  `command_args_hash` and `env_hash` are the receiving backend's launch identity:
  `Backend.launch_hash` (`hashing.hash_command` of the command and args the spawn
  ran) and `Backend.launch_env_hash` (`launch_approval.env_fingerprint` of the
  declared env that spawn applied), so an edition binds a value to its own launch
  rather than to any server of that name. gatewayd composes no platform, so the
  provider is composed alone (`bootstrap.compose_mcp_tooling_provider`), once,
  off the loop, at gatewayd start (`backend_wire._compose_call_meta_provider`);
  with none composed every lookup fails closed. The hook must be cheap and must
  not raise. Read through `getattr`, so a provider without it names no key.
  Default returns `{}`. v1 addition, no `CONTRACT_VERSION` bump.
- `McpToolingProvider.folder_free_mcp_servers() -> FrozenSet[str]` — WIRED:
  `mcp_gateway.folder_use` reads it through `getattr`, so MCP Management shares a
  listed server with the page-wide switch like Kiro Crew's own instead of keeping
  it in each chat until the person turns its Share switch on (spec:
  `mcp-shareability.md`, "Folder use gates routing"). Default empty set; no
  `CONTRACT_VERSION` bump.
- `McpToolingProvider.extra_mcp_body_fields() -> Tuple[Tuple[str, str, str], ...]`
  — WIRED: `security.mcp_body_fields.reviewed_rows` adds each `(server, tool,
  field)` row that passes `is_valid_row` (no `kirocrew-*` server, no field a
  server runs) to `DEFAULT_BODY_FIELDS`, so the tool_input gate reads that field
  of an MCP server the edition ships as a message body, not a command line, and
  the dashboard's Message body fields section lists it with the defaults
  (security.md). Read through `getattr`, so an edition provider that predates it
  adds none. Default `()`; no `CONTRACT_VERSION` bump.
- `McpToolingProvider.per_chat_mcp_servers() -> FrozenSet[str]` — WIRED:
  `mcp_gateway.folder_use.edition_per_chat` reads it through `getattr`, so the
  gateway start never shares a listed server and keeps it in each chat even where
  `stub_overrides` already says `true`, and MCP Management reports it as not
  shareable. A name in `ssh_auth_sock_consent.json` `mcp_gateway_backends`, or
  with a `secret://` reference in any declaration, is shared as before (spec:
  `mcp-shareability.md`, "Auto-share at gateway start").
  Default empty set; no `CONTRACT_VERSION` bump.
- `McpToolingProvider.mcp_share_now(server: str) -> str` — WIRED: `"share"` when
  `server` may run in the gateway for a stub that attaches now, else `"per_chat"`.
  `gatewayd._acquire_backend` calls it (`backend_wire._edition_shares_now`)
  synchronously on gatewayd's loop, like `mcp_call_meta`, for a stub's first
  `ensure_backend` (`new_attach`) and for a prewarm: never for a reconnect, a
  resource-subscription holder or a respawn, so a running stub keeps its shared
  backend. A new stub process in a running chat (kiro-cli restarted the server) is
  a first attach and is asked. The hook answers at once from what the edition
  already holds and never blocks; a probe, its age and its refresh are the
  edition's own, off this call. On `"per_chat"` the attach is refused with
  `_RunsPerChat` (a fall-back-eligible `_TargetUnknown` with its own reason text),
  so the stub runs its own copy when the host budget allows one, unless an `env`
  value of `server` in some declaration is a `secret://` reference, or the
  declarations could not all be read (`backend_wire._declares_vault_reference`,
  off the loop): only the gateway resolves one, so that server stays in the
  gateway. A hook that raises or answers anything else means `"per_chat"`; a
  provider without it shares. Unlike `per_chat_mcp_servers`, read when the agent
  configs are rewritten, this answer may change while the gateway runs. A legacy
  stub that opens with `initialize` instead of `ensure_backend` is not asked and
  shares. Protocol and Default return `"share"`; no `CONTRACT_VERSION` bump.
- `McpToolingProvider.extra_mcp_scopes() -> List[McpScope]` — provider-specific
  GLOBAL MCP config scopes. `/api/mcp/apply` and the MCP uninstall path write
  each returned scope's `global_json` (and strip its `agent_mcp_file`) IN
  ADDITION to the core Kiro global, keyed by `f"{scope.id}Global"` in the request
  body. Default `[]` → **the core writes the Kiro global ONLY**; a companion
  returns e.g. the Claude Code scope (`~/.claude.json`) to keep that provider's
  config in sync. Backed by the frozen dataclass
  `McpScope(id: str, global_json: Path, agent_mcp_file: Optional[Path] = None, label: str = "")`
  in `interfaces.py`: `id` is the short scope key used in the request body
  (`f"{id}Global"`, e.g. `ccGlobal`), `global_json` is the provider's global MCP
  config file, `agent_mcp_file` is the rendered per-agent MCP file to strip
  on uninstall (or `None`), and `label` is the human display name the dashboard
  shows on the scope badge (e.g. `Claude`; defaults to `id`). All are v1 additions
  to the existing `McpToolingProvider` Protocol; the `Default*` returns empty/`None`
  so a standalone process is byte-identical, and no `CONTRACT_VERSION` bump.
  MCP **discovery** (`mcp_discovery._extra_scope_sources`) reads this SAME seam,
  so the scopes discovery scans are exactly the scopes apply/uninstall manage:
  the core scans the Kiro globals only, and a companion's provider scope
  (`~/.claude.json` → `ccGlobal`) is both scanned AND managed — no
  discover-but-can't-uninstall "zombie" servers. The dashboard is seam-aware too:
  `GET /api/mcp/scopes` (`api_mcp_global_scopes`) returns the configured extra
  scopes as `[{id: "<id>Global", label}]`, and the Installed-Integrations
  "Globals" column renders the core **Kiro** badge unconditionally plus one badge
  per returned scope — so a companion re-surfaces its Claude toggle with no core
  edit, and the public build (empty list) shows Kiro only.
  - **`/api/mcp/apply` omitted-field semantics (contract).** A per-server change
    object carries a presence boolean per scope. Every scope key, `kirocrew`, the
    core `kiroGlobal` and each seam scope `f"{id}Global"`, is `omit → preserve`: an
    omitted key leaves that file as it is, the entry and its `disabled` flag,
    and only an explicit `false` turns the server off in Kiro Crew or removes it
    from a global. A page therefore sends only the scope its user changed, so a copy
    of the others that another tab made stale is never written back. When the change
    removes the last global entry, the store first gets what only that entry said
    ([mcp](../../architecture/mcp.md)); with `kirocrew` left out, the on or off state
    the server had goes along. The
    OSS SPA does not know a companion's scope keys, so it omits them, and
    omit-preserve keeps an unrelated apply from silently deleting a
    companion-managed server from its provider global (e.g. `~/.claude.json`); a
    direct caller that leaves out `kiroGlobal` likewise keeps the server in
    `~/.kiro/settings/mcp.json`. A frontend that toggles a scope MUST send that
    scope's boolean explicitly to change it.
- `PromptSourceProvider.prompt_source_roots() -> List[Path]` — WIRED: the dashboard
  prompt listing (`handlers/__init__._list_aim_prompts`) walks each returned root
  generically (`rglob('*.sop.md')`) for prompt/SOP markdown. Default
  `[]` so the standalone edition lists only `~/.kiro/prompts` user prompts; a
  companion returns its resolved package prompt roots. **Split out of
  `McpToolingProvider` into its own Protocol** (a distinct concern). v1 addition;
  `Default` returns `[]`.
- `SkillDiscoveryProvider.skill_providers() -> List[SkillProvider]` — WIRED: the
  dashboard discover registry (`handlers/discover._build_registry`) registers each
  returned provider after the built-in one, gated per provider by the same
  `external_access.admits_registry("skill", name, api_base)` decision the built-in
  provider passes through — a managed allowlist applies uniformly, with no
  edition-specific carve-out. ADD-only and de-duped by name (the built-in wins a
  collision, so an edition cannot silently replace an identity the policy
  admitted). Each returned object implements the
  `kiro_crew.skill_providers.base.SkillProvider` protocol and SHOULD expose an
  `api_base` naming its catalog endpoint (the identity an allowlist is written
  against; a provider without one is gated on an empty base). Provider-sourced
  result fields flow through the existing `_redact_external` scrub before
  reaching the dashboard. Read fail-closed through `safe_context_call` (fallback
  `[]`). Default `[]`, so the public edition searches only the built-in catalog.
  A provider's `is_available` is an edition hook and may block, so the async
  discover paths (`ProviderRegistry.search_with_outcomes`, `api_skills_discover`
  and its featured rows, `api_skills_discover_install`,
  `api_skills_discover_preview`) never call `provider_available` on the event
  loop; each runs it through `asyncio.to_thread`.
  v1 addition; `Default` returns `[]`.
- `ImportSourceProvider.import_sources() -> List[ImportSource]` — WIRED:
  `onboarding_import._sources()` unions the returned descriptors over the core
  builtins for every scan, apply, and id-validation path, so a registered source
  is accepted by `/api/onboarding/import/*` and rendered by the import wizard with
  no core branching. Default `[]`, so the public edition offers only the foreign
  agents it ships. One descriptor carries id, display name, root resolution, and
  the agent's own managed MCP server names, so a registration cannot
  half-work; a malformed one (no id, a reserved id, no
  resolvable root, an id that reuses a builtin, a traversing `home_dir`, or a
  `stale_mcp_binaries` entry naming a shared runtime) is dropped with a warning
  rather than shadowing a builtin or reclaiming unrelated MCP servers. A
  descriptor names neither a reader nor a layout: the engine does all reading, so a
  registered source cannot bypass the content gates inside the engine's readers.
  `superseded` is a separate opt-in: only an agent this product REPLACES has its
  leftover MCP entries reclaimed from the user's global provider config, because a
  live foreign agent's servers are still in use. A registered source is read as an
  install of this product's own on-disk layout — a predecessor, a rename, or a
  fork. v1 addition; `Default` returns `[]`.
- `FeedbackTrackerProvider.report_issue_url(bundle, note, *, prefill) -> Optional[str]`
  — WIRED: `diagnostics._tracker_issue_url`, once per bundle for the dashboard's
  `BundleResult.github_issue_url` (`prefill=True`) and once per `kirocrew doctor`
  print (`terminal_issue_url`, `prefill=False`). `None` (the Default) keeps the
  public pre-filled GitHub link byte-for-byte; a string REPLACES it. `prefill`
  names the surface: the dashboard renders the URL from a JSON field no redactor
  scans, while a terminal print crosses `redact_exfiltration_urls`, which masks
  the credential values inside a URL and leaves the rest of it as written. Read through `safe_context_call` (fallback `None`):
  diagnostics catches `PlatformCompositionError`, logs a warning and returns an
  empty issue link while keeping the bundle usable, without a standalone fallback.
  `kirocrew doctor --bundle` prints the bundle path and explains why the link is
  skipped. Any other error, a non-string or an empty string degrades to the public
  link. The wire field keeps its `github_issue_url` name (a rename is a take-away
  change). v1
  addition; the second half of the frontend `setFeedbackTracker` seam.
- `SpeechProviderRegistry.stt_providers()` / `tts_providers()` / `default_stt()` / `default_tts()` -- WIRED through `kiro_crew.speech_providers`: `config.sections_stt.valid_stt_providers()` (the `stt.provider` loader, `stt_provider_is_coerced`, `kirocrew config set stt.provider`) and `voice_reply.valid_providers()` / `default_provider()` (`resolve_configured_provider`) union the registered names with the built-ins, and an absent key takes the edition default. An unusable stored value keeps its built-in fallback (STT fails closed to `off`, TTS falls back to `system`), so an edition default is never reached through a typo. Read through `installed_context()` (declared in `PEEK_CALLERS`): the STT half runs inside `KiroCrewConfig.load()`, where `current_context()` would re-enter the load; the no-context answer is the built-in sets. Because the boot config is loaded before any context exists, `bootstrap_context` re-reads `stt` once after install when the registry adds an STT provider or default (a no-op for the Default). The schema's `stt.provider` enum still lists only the built-ins; validation holds a registered value aside across the enum check. `validate_speech_registry` refuses, at boot, a name that collides with a built-in, retired or `off` provider, a duplicate or blank name, or a default naming no provider. Dispatch: every site keeps its built-in branches first and asks the registry only for a name that is not a built-in (`speech_providers.stt_provider()` / `tts_provider()` answer `None` for every built-in). `transcribe.availability_detail` / `is_available` answer through the provider's `check()`, `transcribe_audio` calls `transcribe_file`, `voice_reply.is_available` calls `check()`, `voice_reply.synthesize_speech` and `/api/voice/synthesize` call `synthesize` (one format per stream, `audio/mpeg` or `audio/wav`, at most 64 MiB, joined into one replay clip), and `/api/ws/stt` grants `stt_stream.streaming_providers()`: the built-ins plus a registered provider whose `streaming` is exactly `True`, whose `open_stream()` session runs through the same loop as `apple`. A registered STT provider may also set an optional `identifies_languages`; when it is exactly `True`, `speech_providers.language_identifying_stt_names` adds it after the built-in `transcribe` to the `language_identification_providers` list `GET /api/config/stt` serves, so the Settings page offers it the Mixed languages picker, and the provider reads `SttConfig.transcribe_language_identification` itself. A registered STT provider that reads only 16 kHz mono 16-bit PCM WAV may set an optional `needs_pcm_wav`; when it is exactly `True`, `transcribe_audio` converts any other clip with core's audio decoder before `transcribe_file` sees it (see stt-streaming.md, Registered providers). Core calls every provider method on the caller's own event loop and pins none. Provider rule: a provider must not keep a loop-bound client (an aiohttp or httpx session) across calls; it creates one per call or keeps one per loop, because the gateway, a channel and a blocking caller may each call it from a different loop. Blocking callers (`transcribe.is_available`, `voice_reply.is_available`, run off-loop by Slack, Discord, Telegram, meetings and voice replies) use `check_status_sync`, which runs the check on a fresh loop in a daemon thread and waits at most `CHECK_TIMEOUT_SECS` plus a one-second grace, so a provider that ignores cancellation holds only that thread. A `check()` is bounded by `CHECK_TIMEOUT_SECS` and fail-closed: a timeout, a raise or a malformed status reads as unavailable, and an `action` survives only as `{kind: "login", label}`. Capabilities: `GET /api/config/stt` and `GET /api/voice/config` each serve `providers`, one row per selectable provider (a built-in is `{name, builtin: true}` with no probe; a registered one is `{name, label, builtin, available, reason, action, error}`; `error` is true only when the check timed out or raised, never for an answered "not available"), built-ins first in the picker's order, then the registered ones (STT keeps `off` last). Saving: `KiroCrewConfig.save()` writes a stored, non-built-in `stt.provider` back as stored when the snapshot degraded it to `off` and the registry is still pending or registers the name (`_restore_stored_stt_provider`), so a config loaded before boot never persists `off` over an edition choice; standalone still saves an unknown name as `off`. v1 addition; `Default` registers nothing.
- `SpeechProviderRegistry.duplex_providers()` -- optional, so a registry without it registers none; `Default` has none. Core's own provider (`speech_providers.DUPLEX_BUILTIN`) is listed before an edition's, and its name is reserved. `validate_speech_registry` reads it once at boot and checks the names as for the other two (`off` is reserved too), and the full bootstrap keeps that very tuple as it installs the context (`keep_duplex_providers`; a policy-only composition keeps none), for the life of the process: `speech_providers.duplex_providers()` / `duplex_provider(name)` answer from that and core's own alone, so an edition that adds or drops one needs a restart. Each also needs a `description` of 1 to 200 characters (where the sound goes, what is kept), or boot refuses the registry, as for an optional `learn_more_url` that is no https address of at most 300 characters. A `DuplexProvider` has `name`, `description`, `ends_utterances`, `check()` and `open_session()`, which get the `stt` config; the session and its events are in `interfaces_runtime.py`. It may also be a `ConversingProvider`: `converses`, `conversation_secs` and `open_conversation(setup)`, optional, read by `speech_providers.converses`, for a model that talks by itself and calls core's tools. One without them is never asked. WIRED: only the desktop agent's voice socket, for the provider the owner picked by name (computer-use.md, "A duplex voice provider"). Never selected by config and never a default.
- `speech` capability `providers` list -- the dashboard half of the slot. `GET /api/config/stt` and `GET /api/voice/config` each serve `providers`: one entry per selectable provider, built-ins first in today's order. A built-in entry is `{name, builtin: true}` and runs no probe; a registered entry is `{name, label, builtin, available, reason, action, error}`, where `available` / `reason` come from the provider's `check()`, `action` is `{"kind": "login", "label": <account>}` or null, and `error` is true only when `check_status` timed out or raised (false for a missing login or install). The Settings pickers (`SttSettings`, `VoicePanel`) render their options from it through `website/src/lib/speechProviders.ts`, and fall back to their hardcoded built-in options when an older gateway serves no list. An unavailable registered provider stays selectable and shows its `reason` under the picker (`SpeechProviderNotice`): an `error` row through `ErrorNotice`, any other as status text with its sign-in hint; built-ins keep their existing availability UI, so a standalone install shows no new text. Field contract: `stt-streaming.md` § "The capability `providers` list"; TTS precedence: `voice-streaming.md` § "Registered providers".

- `BrowserCredentialProvider` — `name() -> Optional[str]`, `domains() -> Sequence[str]`,
  `cookies(target: BrowserCredentialTarget) -> Sequence[Dict]`, `fingerprint() ->
  Optional[str]`, `status() -> Optional[Dict]`, `default_settings() -> Dict` — WIRED:
  `browser_harness.supervisor.HarnessSupervisor` applies it with CDP
  `Storage.setCookies` on the gateway's own relay connection: in `_start` before the
  daemon (every launch and relaunch of Kiro's Chromium), and in
  `refresh_credentials_if_source_changed()`, which the op route calls before every
  agent `navigate`/`tabs` and which re-pulls only when `fingerprint()` or the
  resolved `browser.credentials` settings changed, or the earliest `expires` the
  provider gave for a cookie the gateway set has passed. `BrowserCredentialTarget` is
  `{kind, headless, reason, start_url}` with `kind` always `kiro_chromium`, `reason`
  `start|source_changed` and `start_url` empty (`start_url` is a v1 addition with an
  empty default; no `CONTRACT_VERSION` bump). OPT-IN: `browser.credentials.enabled` (unset takes
  `default_settings()`, else off) and a cookie's domain must be in BOTH `domains()`
  and `browser.credentials.domains`. Cookies are CDP `Network.CookieParam` dicts,
  always set as session cookies (`expires` is never passed to Chromium: it drops an
  expired cookie, and the gateway remembers it in memory to delete the cookie once
  it passes). At each re-apply a cookie the gateway set that expired, or that a pull
  which succeeded leaves out, is deleted from the browser. `status()` is
  reduced to `{needs_refresh, message}`. A provider reading a file uses
  `browser_harness.credential_files` and raises its `CredentialSourceError`, which
  reads as a status (`needs_refresh` when missing), never a crash. `name()` `None`
  (the Default) means no other method is called, so the public browser is
  byte-identical. `domains()`, `cookies()` and `status()` run in a worker thread
  (15 s each; `fingerprint()` 2 s); `name()` and `default_settings()` may be read on
  the event loop and must answer from memory. A raise is a reason code, never its
  message. The provider runs in the gateway: the edition keeps whatever it reads from
  HIDDEN through its own sandbox policy, and the core changes no sandbox list for it.
  Status reaches `GET /api/browser/status` as `credentials`; each apply that set a
  cookie writes one SEL row (provider, count, domains). Read through
  `current_context()`; a `PlatformCompositionError` fails the browser start, any
  other lookup error means no provider. v1 addition.
- `BrowserCredentialProvider.sign_in_hosts() -> Sequence[str]` and
  `sign_in_for_origin(target, origin, sign_in_url, *, site_cookies) -> Mapping` —
  OPTIONAL, not Protocol members: read with `getattr`; both must be callable and
  `sign_in_hosts()` must name at least one exact host, else nothing is intercepted.
  The Default has neither, so the public browser never intercepts. WIRED:
  `browser_harness.sign_in_guard`, on Kiro's Chromium with the opt-in on, on the
  relay's own session of each agent tab. `sign_in_hosts()` answers from memory;
  `sign_in_for_origin` runs in a worker thread bounded at 15 s, `target.reason`
  `navigate`, `renew` or `page_request` (an empty sign-in URL for a page's own
  request: start at the origin, at `target.start_url` when it is set, the page of
  it the request was redirected from). It assists and never blocks: a bounce it signs is
  opened again, and any other answer lets the bounce go on to the sign-in host, so
  the browser signs in with its own seeded session.
  Its *origin* is not checked against `domains()` or `browser.credentials.domains`,
  which scope only the bulk `cookies()` pull, and may be a host a page moved the tab
  to or named, so the provider MUST refuse an origin its own sign-in service does
  not serve. It answers `{"ok": True, "cookies": [...]}` (the site's
  own cookies for that one origin, plus an optional `landing` URL the tab opens
  when the sign-in's result is a one-time value in the URL; opened only on the
  origin's host, a host the op asked for or the page the tab showed, through the
  caller's URL gate, never
  written to the audit log) or `{"ok": False, "reason": <code>, "message":
  ...}` with a reason from a fixed generic set (`not_signed_in`,
  `device_check_failed`, `signer_missing`, `signer_timeout`, `refused`, `other`).
  The agent, the live card and the SEL see the host, the outcome and the code,
  never a URL or value ([browser](browser.md) § Credentials, "Signing one origin
  in"). v1 addition, no `CONTRACT_VERSION` bump.
- `BrowserCredentialProvider.sign_in_hop(hop_url) -> Optional[str]` — OPTIONAL,
  read with `getattr`, used only beside the two above; the Default has none. WIRED:
  `browser_harness.sign_in_guard` + `sign_in_hop`. Asked, in a worker thread
  bounded at 15 s, for a tab's main-frame `GET` to a sign-in host the signer did not
  sign: one a sign-in host's own server 3xx named, or a move the site made itself
  (never a posted form, a held tab or the agent's own `navigate`), after the caller's
  chat, the ceiling and the switch pass. It answers the callback URL that step would
  redirect to, or `None`. The tab gets a `302` to it only when it is `https`,
  printable ASCII with no space, has no user name, is at most 16384 characters, is on
  one of the step's hosts (for a step a sign-in host named: a sign-in host, one the
  tab's own redirect chain came through, the page it showed or a host its op asked
  for; for a move the site made: only that site), and passes the caller's URL gate,
  read again after the answer; anything else lets the step go on as before. At most
  `HOPS_MAX` (6) steps per tab per 30 s; past it, one `not_signed` row with
  `reason=rate_cap`. SEL and the op's block get `via=hop` and the
  step's host, never the callback ([browser](browser.md) § Credentials, "A step at
  the sign-in service"). v1 addition, no `CONTRACT_VERSION` bump.
- `BrowserCredentialProvider.sign_in_fetch(url, origin) -> Optional[str]` —
  OPTIONAL, read with `getattr`, used only beside `sign_in_hop`; the Default has
  none. WIRED: `browser_harness.sign_in_guard` + `sign_in_hop`. Asked, bounded at
  15 s, for a page's own `fetch` or XHR `GET` to a sign-in host whose `Origin` is the
  page the tab shows and whose URL carries one `https` `redirect_uri` on that page's
  own host, when the caller's URL gate allows that page and the person does not hold
  the tab. It answers the body the sign-in host would have given that page, issued to
  that host only, or `None`; the request is then answered `200`, readable by that
  origin only, at most `FETCHES_MAX` (12) per page load and `FETCHES_WINDOW_MAX`
  (72) per tab per 30 s. SEL gets `via=hop_fetch`
  and the page's host, never the body. v1
  addition, no `CONTRACT_VERSION` bump. No other sign-in seam exists.

**`McpToolingProvider` is intentionally scoped to MCP tooling only** —
`extra_mcp_servers()`, `extra_skills()`, and `extra_mcp_scopes()`. Agent
catalogs, prompt sources and capability management each own a dedicated Protocol
(`AgentCatalogProvider`, `PromptSourceProvider`, `CapabilityManager`) so the CPP
layer keeps its "one adapter per concern" shape; every edition hook lands on its
own interface rather than accreting onto the nearest existing one.

**Agent discovery.** `agent_discovery.py`, the facade of the `agent_discovery_parts/` owners,
owns it, and `AgentInfo` is the record
it yields. The `source` classification is generic — no product-specific hardcode:
`"kirocrew"` for `kirocrew.json` / `kirocrew-lite.json` / `kirocrew-guest.json`, `"package"` for a
package-installed agent, `"builtin"` for the rest. It has many consumers —
`agent`, `session`, `context`, `subagent`, `mcp_core`, `cron_script`,
`slack/handler` and several dashboard modules among them — so treat any list here as
representative rather than exhaustive.
- **There is no browser-auth provider hook.** The agent's browser is the user's
  own Chrome (or Kiro's Chromium) behind the gateway's CDP relay
  ([browser module spec](browser.md)); a login happens when the person takes
  the live card over and signs in themselves, never through an in-process
  provider and never through the agent.
- `hooks.register_internal_read_path(read_id, rel_path)` — guarded seam adding a
  fixed-path entry to `_INTERNAL_READ_ALLOWLIST` (rejects `..`/absolute/
  non-sensitive/repoint).
- `agent_spec_injections.register_spec_injection_filter(name, filter)` — names one
  exact entry another tool injects into every agent spec, so the knowledge spec
  repair leaves a file carrying only that injection alone and its view is built from
  the template. A filter's answer counts only when its output equals the template
  exactly, and the view is the template, so a filter grants nothing. The same filters
  let the dashboard-author installer confirm a file as its own when the filtered spec
  reproduces the recorded ownership digest, so the rebuild still rewrites it from
  the template. Every managed writer of that spec records its digest over the
  filtered spec (`worker_agent.dashboard_author_ownership_digest`), so an injected
  identifier that changes per launch never enters the record. The public core
  registers none.
- `background_backend.register_background_backend_policy(name, policy)` — lets an
  edition run `kirocrew-lite` background turns (consolidation, titles, the `_bg`
  one-liners) on another harness than its chats. A policy gets the chats' backend
  and the `agent` section and answers a backend or `None`; the first answer wins,
  and it counts only when `selectable_backends()` holds it and it serves background
  work the same way as the chats' backend (both on a shared runtime, or neither), so
  a policy never starts a harness the selection gate would refuse. A policy must be
  cheap and pure: it is asked on every background acquire. A factory-built background
  session carries the answer through that gate as its `backend_override`. The
  public core registers none, so background turns follow chats
  ([session](session.md), "The background backend").
- `config.overlay_owners.register_overlay_owner(key_path, owner)`: claims a
  `config.local.json` key the edition enforces, such as an `overnight_update` value it
  writes back on every boot. When the overlay sets the key, `overlay_pin(*key_path)`
  asks the owner with the value it holds; a mapping with a non-empty `label` (and an
  optional `detail`) makes the pin `overlay_source: "policy"` with that
  `overlay_policy`, and `None` leaves it the person's own (`"user"`). A surface that
  reports the pin then names the policy instead of advising a removal the edition
  undoes ([cli](cli.md), the `overnight_update` paragraph). An owner changes only what a
  surface says, never the overlay or the merged value; one that raises or answers
  without a usable label counts as no policy, and label and detail are cut to 120
  and 400 characters. Asked off the event loop on each pin read, so it may read a
  file. The public core registers none.
- `security._SENSITIVE_HOME_DIRS` gains the SSO cookie directory (live SSO
  bearer cookie; inert on a host without it).
- `config.knowledge.doc_ingest_hosts` (list) — SSRF-safe allowlist for the
  server-side fetch path only; empty = deny-by-default. The agent-driven
  `auto_add_documents` path is NOT gated
  on it: the agent hands over text it already fetched, Kiro Crew fetches nothing.
- `KiroCrewConfig._extra_sections` (private) — unknown top-level config.json
  sections captured at `load()`, re-emitted by `to_dict()`, so an edition
  section is not dropped on `save()`/PATCH. Excluded from the JSON schema
  (`build_json_schema` skips leading-underscore fields). Data-preservation half
  of the eventual `ConfigSchemaContributor`; Settings-visibility half is TODO.
- ACP claude seam (inert on kiro-cli, and implemented in the core because CC is
  selectable): `AcpClient._session_mcp_servers()` translates the materialized
  kiro agent spec (`acp/session_mcp.py`) and feeds both `session/new` +
  `session/load` `mcpServers` — gated on membership in
  `ACP_BACKENDS_SESSION_MCP_ARRAY`, not on `_is_claude`, since reading no agent
  file is a property of the transport rather than of Anthropic; the claude adapter's
  launch (`ClaudeLaunch.resolve_spawn`) calls `_write_claude_local_settings()` (still identity-gated — it writes a literal
  `.claude/` path) on the PRIMARY
  spawn path (permission mode, `availableModels`, resolved model — snapshotted and
  restored by `_reset_state`); `AcpClient`/`AcpProvider` take a `permission_mode`
  kwarg (Default `None`); `acp/types.py` adds `CC_PERMISSION_MODE_DEFAULT` /
  `CC_PERMISSION_MODE_AUTO`.
- Slack message-gate seams (let an edition compose a fail-closed
  challenge-and-redirect posture without editing the core; `InterceptDecision`
  enum = `PROCESS | REDIRECTED | DROPPED`):
  - `SlackEnterpriseGate.intercept_message(orch, *, channel, sender_id,
    clean_text, thread_ts, msg_ts) -> InterceptDecision` — wired in
    `slack/events.py::_route_message`, and through
    `slack/message_gate.py::turn_admitted` at the entry points that start a turn
    listed under "Other entry points" below. Default `PROCESS` (inline,
    OSS-identical).
    **Ordering is security-critical:** the call site is placed after the
    user-allowlist check and the two activation drops that record nothing
    (`activation=off` without a `!channel` command; an unmentioned message in a
    `mention`/`review` channel that thread-follow does not admit; a bound
    Slack code channel answers without a mention, so there that drop waits for
    the code-channel gate), and BEFORE
    any content is recorded or processed
    (observe-mode `channel_history.push`, audio transcription, image/file
    download, and the non-observe history push all follow it), so an unverified
    sender's content can never be persisted to channel history where a later
    verified turn could pull it into agent context and bypass the gate. Gated on
    `_user_authorized` (an unauthorized sender is not a challenge candidate and
    keeps its ephemeral-rejection UX). Invoked through
    `safe_context_call(..., fallback=DROPPED)`: a raised adapter error degrades
    deny-by-default, a `PlatformCompositionError` is re-raised. The public
    Default cannot raise, so standalone never reaches the fallback.
  - `DashboardContributor.on_token_consumed(user_id, channel, session_exp,
    thread_ts)` — fired in `dashboard/token_auth.py` after `bind_token_peer` on the
    first (non-cookie) exchange, with `channel`/`thread_ts` read from the token's
    signed `extra` payload. OBSERVER only; the anchor a challenge auth-window
    opens on. Default no-op. `safe_context_call(fallback=None)` re-raises
    `PlatformCompositionError` — no outer `except` wraps it (that would swallow
    the invariant).
  - `DashboardContributor.decorate_reply(text, *, channel, user_id) -> str` —
    outbound-reply transform, AFTER the redaction passes. Default identity. Wired
    on BOTH Slack reply paths: native `slack/handler_runtime/delivery.py::_deliver_answer` AND the
    default `slack/renderer.py::SlackRenderer.on_done` (the `handle_message_transport`
    path that normal non-review traffic uses — `SlackRenderer` takes a `user_id`
    kwarg for it). Decorator-introduced text is re-scanned (`redact_exfiltration_urls`
    + `redact_credentials`) on both paths so a decorator cannot smuggle a credential, inside a URL or
    not, past redaction; the native path logs only the redaction COUNT
    (never the warning strings, which embed a truncated credential prefix).

  Interceptor ordering + dedup + audit (security-critical, all in `_route_message`):
  the `intercept_message` call runs after the user-allowlist check, the
  activation drops above, and the interceptor-specific retry-dedup guard, but
  BEFORE any content recording/processing. A message the bot ignores anyway is
  dropped with its usual `slack.message` SEL denial and never reaches the
  interceptor, so an edition's challenge is not posted on unaddressed messages
  in shared channels. Observe mode records history, so its push stays after the
  interceptor. A non-`PROCESS` decision (1) records an `intercept:<msg_ts>` key in
  the `SeenCache` so a Slack ack-timeout re-delivery does not re-mint the challenge
  (PROCESS never records, preserving the paired `app_mention`/`message` dual-event
  and the standalone inline path), and (2) emits a
  `sel().log_api_access(operation="slack.message.intercept")` audit event — the
  interceptor is a permission decision distinct from the allowlist check, so its
  verdict reaches the SEL trail.

  Other entry points (`slack/message_gate.py::turn_admitted`): five other paths that
  hand new text to an agent turn ask the same seam, synchronously, through
  `safe_context_call(..., fallback=DROPPED)`, and start the turn only on `PROCESS`:
  `/kirocrew conductor <goal>` (after `conductor_thread.refusal`, before the
  `Conductor: <goal>` parent post), an `action::` button on a card or the Home tab
  (`_route_action_to_session`, the Home tab judged on the DM it posts into; before
  the card edit and the label post), an OPTIONS answer, one click or "Choose
  several..." (`_answer_options`, before the claim and the card edit, so a refused
  card stays answerable), a review-mode revision (before the draft pop, so the draft
  is kept) and the Forward to Agent shortcut (judged on the DM, before the thread
  post). A code channel's commands ask it too: `/summarize`, `/wrap-up` and
  `/create-pr`, and the context bar's Create PR button, which runs `/create-pr`
  (`code_channels/commands.run_command`, after its origin, archive, PR-capability and
  policy checks, before the wrap-up is armed and the reply is sent), and so does each
  commenter's batch of new plan-canvas comments (`code_channels/comments._deliver`,
  after the live fences, before the route; a refused batch is marked read, as an
  unauthorized commenter's is, so the minute poll does not ask again). Each asks
  after its own sender and channel checks and before its first side effect, so a
  refused action leaves nothing behind and can be repeated once the edition's step
  is done. It passes `clean_text=""` and `msg_ts=""` (a gate must not
  replay a button answer or a slash command as a chat prompt) and the thread the turn
  runs in, `None` for a new thread, and keeps no dedup key, so a repeated delivery
  asks again. A non-`PROCESS` answer writes
  the same `slack.message.intercept` denied row, its `error` naming the entry point.
  Control actions never ask: Stop, approve/deny of a pending tool call, resume, and
  the other slash subcommands.
  A Slack channel server's events (a Bot with its own Slack app) ask it too, through the
  same function with `thread_ts=None`, since that turn runs in the Bot's own chat. There
  `orch.slack` is the Bot's own connection and has only `post_message` and
  `post_ephemeral`, so a gate must do without any other call on it, and
  `orch.channel_event` says whether the owner wrote it (`by_owner`) and whether the Bot was
  spoken to (`addressed`). Such a Bot may hear everyone in a channel, and unlike the
  built-in path above this one asks about a message not addressed to it too. So a gate
  gives a sign-in link to the owner alone and stays quiet about a message not addressed to
  the Bot. It starts the line and answers without waiting for it. Order, the one ask per
  event and the line to the person:
  [channel-host](channel-host.md), Inbound.
- `apps/routes_art.py` — `_fetch_git_blob`'s per-URL clone-sandbox-mode decision
  routes through `_context_clone_sandbox_mode` (same as the registry's clone
  sites in `apps/registry_pipeline/`), so a companion's extended trusted-host set
  applies to registry-blob fetches too. The other `wrap_argv` sites run local
  lifecycle scripts (no per-URL git host), so they have no clone decision to
  route.

## Reserved (declared-inert) contract surface

Some published extension points have **no consumption site** in the core:
overriding them changes nothing. That is legitimate — the contract is kept stable
pre-launch — but it MUST NOT be silent. An implementor reads `PlatformContext`,
writes an adapter, `dataclasses.replace`s it in, and needs to find out
immediately, not after a debugging session.

Three arms make the inertness impossible to miss:

1. **Declaration at the dataclass.** `context.RESERVED_SLOTS` (whole fields) and
   `context.RESERVED_METHODS` (individual methods on otherwise-live fields) each
   map a name → the reason it is inert **and the wired alternative**. Every
   reserved field also carries a `[RESERVED]` marker comment on its declaration
   in `PlatformContext`, so the fact is visible in the source an edition author
   actually reads — not only in an `interfaces.py` docstring.
2. **A loud runtime signal.** `PlatformContext.__post_init__` calls
   `_warn_reserved_slots`, which logs ONE warning per reserved slot carrying a
   non-default value, naming the offending adapter and the alternative. It
   **warns rather than raises**: an edition may compose an adapter in
   anticipation of a slot being wired, and refusing to compose would turn a
   harmless forward-looking override into a boot failure (a breaking change for
   an existing companion). Deduped per `(slot, adapter type)` per process, so a
   composition root that rebuilds the context does not spam the log. Class
   identity (not `isinstance`) decides "is default", so a companion **subclass**
   of a `Default*` adapter still warns — it can change behavior.
3. **An anti-rot gate.** `test/test_platform_cpp_seam_coverage.py` drives off
   `dataclasses.fields(PlatformContext)` and discovers real consumption sites by
   `ast` analysis of `src/kiro_crew` (excluding `platform/` itself and
   `_vendor/`). It asserts, in both directions:
   - every field is EITHER consumed by non-`platform` core code OR listed in
     `RESERVED_SLOTS` — so a **new** field with no call site fails the build
     instead of becoming the next dead seam;
   - every `RESERVED_SLOTS`/`RESERVED_METHODS` entry has NO consumption site — so
     **wiring** a reserved slot fails the build until its entry is deliberately
     removed, and a marker can never go stale and mislead the next reader.

   Two boot-protocol carriers (`contract_version`, `publish`) are consumed only
   by `bootstrap.py` itself and are enumerated in the test's
   `_BOOT_CONSUMED_IN_PLATFORM`; a companion test proves each is genuinely read
   there, so the allowance cannot be used to park a dead field.

Current reserved surface:

| Slot / method | Why inert | Use instead |
|---|---|---|
| `embeddings` (whole slot) | the public embedding runtime is the bundled in-process llama.cpp model — there is no HTTP embed path to source a model/endpoint/signature from | `embeddings.register_embedding_backend()` |
| `package_manager` (whole slot) | external-tool install hints (ffmpeg, faiss, the `voice-aws` extra) are inline brew/pip text in `doctor_checks/features.py`, not a single plan-resolution point | `CapabilityManager` for registry-backed MCP/skill/agent installs |
| `feature_apps` (whole slot) | bundled apps are discovered via `AppsLoader` and registered by `apps/manager_builtins.py`; the tuple is a provenance record only | `AppsLoader.manifest_sources()` / `bundled_app_names()` |
| `AgentRuntime.managed_mcp_servers` | the agent config is built from the `agent._MANAGED_MCP_SERVERS` global directly | `McpToolingProvider.extra_mcp_servers()` (wired, ADD-only) |
| `IdentityProvider.whoami` / `.issuer` | nothing in the core displays the principal or branches on the issuer | return them in the wired `status()` payload |

`FeatureApp` is deliberately the ONE Protocol with no `Default*` adapter: it
describes a single app (an item), not a policy the core queries, so there is no
behavior for a default to reproduce — the default for the *slot* is the empty
tuple `build_default_context` already composes. A `DefaultFeatureApp` would have
to invent a fictional app to be instantiable.

Removing a reserved slot outright would be a contract-narrowing change (an
out-of-tree companion that composes it today would fail to compose), so the
slots are kept and marked rather than deleted. None of this warrants a
`CONTRACT_VERSION` bump: no field is added, removed, or renamed, and no
interface semantics change — the version stays pinned at 1 pre-launch.
