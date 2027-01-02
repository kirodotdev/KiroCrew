"""Which governed scopes exist, and which archetype each one is.

``SCOPE_CATALOG`` is the single place a scope name binds to an archetype, a matcher and a
scale; ``register_scope`` extends it, ``_SCOPE_ALIASES`` maps the profile's ``folders.*``
spelling onto ``filesystem.*``. A new governed scope is a row here.

Served through :mod:`kiro_crew.platform.governance`, which callers and tests import
and patch; this module never imports it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Mapping

from kiro_crew.platform.governance_parts.matching import (
    _DEFAULT_MATCHER,
    _MATCHERS,
    _ORDINAL_SCALES,
)

# ──────────────────────────────────────────────────────────────────────────
# Scope catalog — names → archetype kind + matcher/scale binding
# ──────────────────────────────────────────────────────────────────────────
# This is the ONLY place a scope name is associated with an archetype.  The
# evaluator iterates this catalog; it never hard-codes "if scope == 'tools'".
# Extending the model = adding a row here + (maybe) a matcher/scale entry.
RULESET = "ruleset"

ORDINAL = "ordinal"

CAPABILITY = "capability"

SCOPEDMAP = "scopedmap"

# SCOPE_CATALOG key whose deny-mode deny list is force-pinned (un-opt-out-able).
COMMANDS_SCOPE = "commands"

# SCOPE_CATALOG key of the ordinal that makes a ``commands`` rule judge each command
# of a shell chain (``evaluator.command_chain_refusal``).
COMMAND_CHAINS_SCOPE = "command_chains"


@dataclass(frozen=True)
class ScopeSpec:
    """Catalog entry describing how a named governed scope is parsed + composed."""

    kind: str
    matcher: str = _DEFAULT_MATCHER
    ordinal_scale: str = ""
    capability_default: bool = False  # see the CAPABILITY-DEFAULT CONTRACT note below
    # for CapabilityGate: scope-name -> matcher for its inner ScopedRulesets
    scope_matchers: Mapping[str, str] = field(default_factory=dict)
    # Identifiers this scope may never forbid, checked at PARSE time so a policy
    # that removes the floor is refused instead of booting into a state with no
    # usable option. Data rather than a scope-name branch in the parser: the
    # loader's contract is that registering a scope needs no loader edit, and a
    # second scope with a floor should be a catalog entry, not another `if`.
    always_permitted: tuple[str, ...] = ()
    #: Identifiers a PROFILE (or the policy ``fallback``) may not forbid, on top of
    #: ``always_permitted``: ones only the installed policy enforces, so a profile deny
    #: would describe a control that does not hold.
    profile_always_permitted: tuple[str, ...] = ()


# ── CAPABILITY-DEFAULT CONTRACT (read before touching any capability_default) ──
#
# ``capability_default`` supplies ``enabled`` when the capability's KEY IS PRESENT
# in the document but its ``enabled`` field is omitted, e.g.
#
#     "capabilities": {"publish": {"scopes": {"destinations": {...}}}}
#
# which configures publish's destinations without stating whether publish is on,
# and therefore resolves to this default.  That is the ONLY case it covers.
#
# It does NOT apply when the key is absent.  ``_parse_controls`` materializes only
# the children physically present in the document, so an unnamed capability is an
# absent scope, and ``resolve`` PERMITS an absent scope (``_PERMIT_NOT_GOVERNED``)
# exactly as it does for an unnamed ``mcp``, ``commands`` or ``network.egress``.
# Omission means ungoverned-and-permitted for every archetype; capabilities are
# not a special case, and making them one would put a namespace-specific rule in
# a loader whose whole contract is that a newly registered scope family parses
# without a loader edit.
#
# Consequence for authors, and the reason a governed fleet should enumerate all of
# them: a policy cannot deny a capability by leaving it out.  ``kirocrew policy
# validate`` reports a partially-governed ``capabilities`` block so the gap is
# visible instead of implied.
#
# An LTS build is the exception: there an unnamed scope is answered by the
# built-in baseline (``baseline.py``, RFC D3), so a new row here also needs a row
# in ``BASELINE_CONTROLS`` or ``BASELINE_UNGATED``; a test fails until it has one.
#
# The absent-key semantics below are verified by executing parse_policy + resolve,
# not inferred from the comments.

# Built-in catalog.
#
# APPEND-ONLY CONTRACT: add a row, or retire one — never RENAME a scope in place.
# Two things depend on it. A policy naming a retired scope fails closed at boot
# (unless ``RETIRED_SCOPES`` lists it, with the row that covers it), so
# a rename is a visible migration on the ceiling; and a PROFILE naming an
# unregistered ``capabilities.*`` child that declares ``enabled: true`` is
# deliberately TOLERATED (skipped + recorded on ``Profile.unknown_scopes``, see
# ``_parse_controls``) so a data home shared with an edition that registers extra
# rows still loads. A rename would land in that tolerant path and silently stop
# governing, instead of surfacing. (A renamed row declared ``enabled: false`` still
# fails closed — the asymmetry is documented on ``_parse_controls``.)
SCOPE_CATALOG: Dict[str, ScopeSpec] = {
    "tools": ScopeSpec(RULESET, matcher="identifier"),
    # Tool-approval modes (KGL ``permission_mode``): ``normal``, ``trust_reads``,
    # ``trust`` and ``yolo``, e.g. ``{"approval_modes": {"mode": "allow", "allow":
    # ["normal", "trust_reads"]}}``. An absent scope permits every mode (unchanged
    # behavior).
    #
    # ``normal`` is the one mode this scope may not forbid, enforced at parse time:
    # denying it would leave no selectable mode and brick tool approval, and the
    # trust-root ``security_policy.json`` is the one file the dashboard may not
    # rewrite to repair itself. A policy deny of ``trust`` or ``trust_reads`` holds where
    # the grant is set and where it is honoured (``kiro_crew.approval_mode_policy``).
    # Only the installed policy narrows those two, so a profile may not deny them.
    "approval_modes": ScopeSpec(
        RULESET,
        matcher="identifier",
        always_permitted=("normal",),
        profile_always_permitted=("trust", "trust_reads"),
    ),
    "mcp": ScopeSpec(RULESET, matcher="mcp"),
    # Which MCP servers a person may add, install and run, by what the server IS and
    # not by the name it was given: its address, its package or its command
    # (``platform.mcp_identity``).
    #   {"mcp_servers": {"mode": "allow", "allow": ["https://mcp.example.com",
    #    "npm:@playwright/mcp", "oci:ghcr.io/acme/*", "command:/opt/acme/bin/*"]}}
    # Asked by ``mcp_server_policy`` at add, update, install, session start and tool
    # call. Kiro Crew's own servers and an installed app's are never asked: the
    # ``apps`` scopes answer for an app. An absent scope permits every server
    # (unchanged behavior), in an LTS build too (``BASELINE_UNGATED``).
    "mcp_servers": ScopeSpec(RULESET, matcher="mcp_server"),
    # Which KGL web terms (``web_fetch``, ``web_search``) a KAS permission request
    # may be approved for with no person asked: trust, YOLO or any other
    # auto-approve. The LTS policy fetch denies a term an ``ask`` rule names, so
    # that request always reaches the approval card (``kiro_crew.web_ask_rule``).
    # An absent scope permits both (unchanged behavior).
    "unattended_web_tools": ScopeSpec(RULESET, matcher="identifier"),
    "apps": ScopeSpec(RULESET, matcher="identifier"),
    # Which app versions may be installed and loaded, as ``<app>@<version>``
    # (``{"mode": "allow", "allow": ["file-explorer@1.*"]}``). Asked by
    # ``apps.admission.app_admission_denied`` at install, update, boot and enable
    # (``extension_governance.app_version_denied``). RFC LTS edition,
    # appendix row "App versions".
    "app_versions": ScopeSpec(RULESET, matcher="identifier"),
    "commands": ScopeSpec(RULESET, matcher="command"),
    # How a ``commands`` rule reads a shell chain: ``"whole"`` (the reading an
    # unnamed key keeps) or ``"each"``, which also asks ``commands`` about every
    # command of the chain at the tool-call gate and for a cron ``command`` body, so
    # ``git *`` does not admit ``git status && python3 -c x``. Strictest-of, so
    # either level turns it on and neither turns the other's off.
    COMMAND_CHAINS_SCOPE: ScopeSpec(ORDINAL, ordinal_scale="command_chains"),
    "filesystem.read": ScopeSpec(RULESET, matcher="path"),
    "filesystem.write": ScopeSpec(RULESET, matcher="path"),
    "folders.read": ScopeSpec(RULESET, matcher="path"),
    "folders.write": ScopeSpec(RULESET, matcher="path"),
    "network.egress": ScopeSpec(RULESET, matcher="host"),
    # Which skill and MCP discovery registries the Discover surfaces (and the
    # agent's ``skill_discover``, which goes through the same endpoint) may query,
    # by the host of the provider's ``api_base``:
    #   {"external_access.registry_hosts": {"mode": "allow", "allow": ["skills.sh"]}}
    # One list covers both catalogs, so an allow list that names only skill hosts
    # also drops every MCP source. Asked by
    # ``extension_governance.registry_host_denied`` from
    # ``_shared_access.admits_registry``, where the edition's ``external_access``
    # policy must admit too. RFC LTS edition, appendix row "Extension sources".
    "external_access.registry_hosts": ScopeSpec(RULESET, matcher="host"),
    "channels": ScopeSpec(SCOPEDMAP),
    "approval_mode": ScopeSpec(ORDINAL, ordinal_scale="approval"),
    "sandbox.min_level": ScopeSpec(ORDINAL, ordinal_scale="sandbox"),
    # Admin control over the auto-approve (YOLO) durations a user may select.
    # Members are duration selections. Two are security-relevant: "permanent"
    # (the never-expiring grant an operator DECLARES via
    # ``agent.dangerouslySkipPermissions``, re-established every startup) and
    # "until_shutdown" (an ad-hoc grant with no timed expiry, kept across a restart
    # until the user stops Kiro Crew).
    # Deny-by-default is open (standalone permits it), and an enterprise POLICY
    # can remove it, e.g.
    #   {"yolo_duration": {"mode": "deny", "deny": ["permanent", "until_shutdown"]}}
    # which forces a declared grant back onto the ordinary ad-hoc TTL. Consulted
    # by kiro_crew.safety_override at the activation seam, against the HOST
    # profile and fail-closed.
    "yolo_duration": ScopeSpec(RULESET, matcher="identifier"),
    # Which ACP harness a deployment may select (``agent.acp_backend``).
    #
    # Distinct from the selectable-backend REGISTRY in ``kiro_crew.acp_backends``:
    # that answers "what can this BUILD serve", which is a capability fact and is
    # not governable. This row answers "what may THIS DEPLOYMENT select", so a
    # managed fleet can qualify one harness and bound the rest.
    #
    # ADDITIVE over a floor -- the semantics the selectable-backend design settled on:
    #   {"agent_backend": {"mode": "allow", "allow": ["claude"]}}
    # means "ALSO allow claude", not "only claude" — ``kiro`` stays selectable
    # because ``acp_backends.GOVERNANCE_FLOOR_BACKEND`` is never submitted to this
    # scope at all. The alternative reading (exclusive) can empty the set, and an
    # install with no startable harness cannot be recovered from the dashboard,
    # since the trust-root policy is the one file it may not write.
    #
    # Members are POLICY ids, not the code's spelling: ``kiro`` / ``kas`` /
    # ``claude`` (see ``acp_backends.POLICY_ID_BY_BACKEND``) — the kiro backend is
    # the empty string internally, which no identifier matcher can carry.
    #
    # Consulted by ``kiro_crew.agent_backend_governance`` at exactly ONE place: it
    # recomputes the ``acp_backends`` registry from ``bootstrap_context`` at each
    # process boot (a runtime ceiling install deliberately does not re-run it).
    # Deliberately NOT consulted at provider construction — harness-parity H13 forbids
    # the Kiro construction path gaining a conditional in service of an adapter, and a
    # test asserts ``create_provider_factory`` contains no governance call. The
    # existing single gate ``resolve_selected_backend`` reads the narrowed registry, so
    # it degrades a denied persisted value with no second check.
    "agent_backend": ScopeSpec(RULESET, matcher="identifier"),
    # Which inbound webhook sources may start work (RFC crew-lts-edition,
    # appendix rows "Incoming webhooks" and Red "Webhooks by source"). Members are
    # source ids: ``agent`` (``POST /api/hooks/agent``) and the name of each app
    # whose manifest declares ``permissions.webhookSource`` (that app's own inbound
    # route), e.g. ``{"webhooks": {"mode": "allow", "allow": ["agent"]}}``. Asked by
    # ``kiro_crew.webhook_sources.source_refusal`` at each source's entry, policy
    # layer only (a request carries no session). An absent scope leaves each source
    # to its own switch.
    "webhooks": ScopeSpec(RULESET, matcher="identifier"),
    # Which embedding sources memory may use (RFC crew-lts-edition D13, policy term
    # ``embedding_model_use``). Members are ``bundled``, ``custom`` and ``ollama``,
    # never a model name, e.g.
    #   {"memory.embedding_sources": {"mode": "allow", "allow": ["bundled", "ollama"]}}
    # Asked by ``kiro_crew.embedding_source_governance`` in an LTS build only, policy
    # layer only; an ``oss`` build never evaluates it, so this row is data there.
    "memory.embedding_sources": ScopeSpec(RULESET, matcher="identifier"),
    # Capabilities (registered defaults — see the CAPABILITY-DEFAULT CONTRACT above):
    "capabilities.spawn": ScopeSpec(
        CAPABILITY, capability_default=True, scope_matchers={"agents": "identifier"}
    ),
    "capabilities.memory_writes": ScopeSpec(CAPABILITY, capability_default=True),
    # Copying Crew's saved memory to the signed-in Kiro account, and loading it from
    # there into a new home (``memory_cloud_sync``): memory text leaves the machine.
    # Default True: the policy permits it unless it says otherwise; the owner's own
    # setting, off by default, is what turns sync on. A policy sets
    # ``{"capabilities": {"memory_cloud_sync": {"enabled": false}}}`` to forbid it,
    # and then no request of the feature is made: no registration, upload, listing
    # or download. Asked by ``memory_cloud_sync.control.refusal`` at every entry
    # point that would send one (the sync round, the first-run list and load, the
    # start that publishes a staged load, the terminal restore) and by the two
    # write paths of ``memory.cloud_sync_enabled`` (the dashboard PATCH and
    # ``kirocrew config set``), which refuse an enabling write so a forbidden host
    # does not store ``true`` behind a switch that does nothing. Writing ``false``
    # stays allowed. POLICY LAYER ONLY: a round is process-wide and carries no
    # session. Data row only; CONTRACT_VERSION and the evaluator are untouched.
    "capabilities.memory_cloud_sync": ScopeSpec(CAPABILITY, capability_default=True),
    # Web browsing (the ``browser`` MCP tool driving the agent's browser) is a
    # governable egress surface: an enterprise policy that denies it must stop
    # the agent browsing through the tool, not only through the shell
    # ``commands`` path. Default True (on) — like memory_writes, an ordinary capability
    # that is available unless a policy explicitly sets
    # ``{"capabilities": {"browse": {"enabled": false}}}``. One deny turns the whole
    # browser off: the gateway asks this row again at every browser route and in the
    # engine itself (``browser_harness/governance.py``; an agent's own ``task``
    # profile only at an op's start, ending that op), and
    # ``GET /api/dashboard/config`` reports it as ``browse_enabled``.
    "capabilities.browse": ScopeSpec(CAPABILITY, capability_default=True),
    # Inner ``events`` ruleset (``identifier`` matcher): which hook trigger events
    # may fire a script hook once the capability is on, by event name --
    # ``AgentSpawn``, ``PreToolUse``, ``Stop`` and the rest (``hooks.HOOK_EVENT_*``)
    # (RFC crew-lts-edition, appendix row "Hook trigger events"). Queried as
    # ``events:<event>`` by ``hook_runtime.governance_gate`` before a hook runs, and
    # for each event of the user's kiro hooks before they are installed. An unnamed
    # ruleset permits every event. Inner ``hooks`` ruleset (``identifier``): which
    # hooks may run, by ``hook_event_governance.hook_policy_name`` -- an agent
    # spec's hook as ``<agent>/<Event>/<n>``, a Hooks-page hook by its name -- and,
    # for a spec hook document with a name of its own, ``hook_stable_name`` too.
    # Queried as ``hooks:<name>``; an unnamed ruleset permits every hook.
    "capabilities.script_hooks": ScopeSpec(
        CAPABILITY,
        capability_default=False,
        # ``commands`` names a hook by its whole command string, compared exactly.
        scope_matchers={"events": "identifier", "hooks": "identifier", "commands": "exact"},
    ),
    "capabilities.cron": ScopeSpec(CAPABILITY, capability_default=False),
    "capabilities.messaging": ScopeSpec(CAPABILITY, capability_default=False),
    # Agent workload identity + Gateway MCP (opt-in, like messaging/publish).
    # Inner ``posture`` is policy data (``workload`` | ``login``), not a second
    # scope and not an evaluator input. An ``enabled: true`` document with a
    # missing or unknown posture fails closed — treated as disabled, or
    # boot-abort when ``boot.fail_closed``. Data row only; CONTRACT_VERSION
    # and the evaluator are untouched.
    "capabilities.agentcore": ScopeSpec(CAPABILITY, capability_default=False),
    # Publishing an artifact's bytes to an external destination is an
    # exfil/external-side-effect surface (like messaging), so it is opt-in
    # (capability_default=False): a policy that names ``publish`` while omitting
    # ``enabled`` — typically to configure its destinations — resolves to denied.
    # Note this does NOT make omission of the whole key deny: an unnamed publish
    # is ungoverned and permitted (see the CAPABILITY-DEFAULT CONTRACT above).
    # The inner ``destinations`` ruleset
    # bounds WHICH publish-provider ids are allowed once the capability is on
    # (the direct analogue of capabilities.spawn's ``agents`` ruleset).  WHO
    # implements a destination is the orthogonal CPP PublishRegistry seam; this
    # gate only decides WHETHER + to WHERE.  Not a lever over ``git push`` (deny
    # floor) or ``network.egress`` (fetch host) — those are separate planes.
    #
    # Three more inner rulesets (RFC crew-lts-edition, appendix rows "Deploy
    # regions", "Publish audiences", "Deploy accounts"), checked before anything is
    # uploaded (``publish_governance``): ``regions`` (the cloud region a deploy
    # writes to), ``audience`` (who may read the result: ``public``, ``shared`` or
    # ``private``) and ``accounts`` (the cloud account id a deploy writes to).
    "capabilities.publish": ScopeSpec(
        CAPABILITY,
        capability_default=False,
        scope_matchers={
            "destinations": "identifier",
            "regions": "identifier",
            "audience": "identifier",
            "accounts": "identifier",
        },
    ),
    # Installed theme packs may ship a persona.md whose (consent-gated) text is
    # injected into the agent's FIRST turn — third-party text entering the
    # model's context (mirrors capabilities.publish being a governable external
    # surface). Making it a capability row lets an enterprise POLICY
    # force-disable persona injection wholesale. Default True: naming the row
    # without ``enabled`` keeps personas working (this is a tone-only surface; the deny floor +
    # PreToolUse gate still bind every action the persona could ask for), while
    # a governing policy can pin it off. Data row only — CONTRACT_VERSION and
    # the evaluator are untouched (per spec).
    "capabilities.theme_persona": ScopeSpec(CAPABILITY, capability_default=True),
    # Installing a theme pack fetches third-party content server-side (a local
    # dir move or a ``git clone`` from a remote URL), stores it, and serves its
    # sandboxed JS + assets into the operator's dashboard — a content-ingestion
    # surface that, like capabilities.publish, an enterprise POLICY must be able
    # to close. Making install a capability row lets a managed-fleet ceiling
    # ban pack installation wholesale (consulted in ``api_themes_install``).
    # Default True: naming the row without ``enabled`` keeps install working for the
    # standalone single-user owner; a governing policy can pin it off. Data row only —
    # CONTRACT_VERSION and the evaluator are untouched (mirrors theme_persona).
    "capabilities.theme_install": ScopeSpec(CAPABILITY, capability_default=True),
    # A Bot's own goal and milestone changes applied without the owner's card,
    # for the Bots whose owner listed them in ``agents.<name>.self_apply``
    # (``dashboard.handlers.member_self_apply``). Default True: the owner's
    # per-Bot list is the opt-in; a governing policy can pin it off, and every
    # Bot's change is then a card again. Data row only (mirrors theme_install).
    "capabilities.bot_self_apply": ScopeSpec(CAPABILITY, capability_default=True),
    # The anonymous heartbeat (``beacon.py``) and official-app install receipt
    # (``apps/install_receipt.py``) are the repo's only default-on egress family.
    # Both use fixed anonymous payloads and the same effective consent gate. A
    # managed fleet frequently may not egress to a vendor endpoint at all — so
    # unlike the user-facing Settings toggle (which the agent and the operator can
    # both flip), an enterprise POLICY needs to pin it off in a way the running app
    # cannot undo. This row is what makes that possible: it is read from the
    # trust-root ``security_policy.json``, which sits in
    # ``security._SENSITIVE_HOME_DIRS``, so the agent can neither read nor rewrite
    # its own ceiling.
    #
    # Default True: naming the row without ``enabled`` keeps the documented default-on
    # behavior for the
    # standalone user, who still has the toggle, the CLI, and the env var. Consulted
    # at THREE chokepoints, because any one alone would be a half-control:
    #   * ``beacon.should_send`` — blocks the send itself (the actual egress);
    #   * the dashboard config PATCH allowlist — refuses a re-enable write with 403,
    #     so a pinned host cannot be left storing ``beacon_enabled: true`` and
    #     showing a toggle that does nothing;
    #   * ``kirocrew telemetry enable`` — exits 1 without writing, for the same
    #     reason as the PATCH refusal on a headless host.
    # Writing ``false`` stays allowed at both write chokepoints (tightest-wins).
    # POLICY LAYER ONLY: ``beacon.is_governance_pinned_off`` requires
    # ``layer == "policy"``, so a Level-2 profile pinning this row does NOT suppress
    # the beacon — the probe is process-wide and carries no session, so a
    # per-surface profile is not the question it answers.
    # Data row only — CONTRACT_VERSION and the evaluator are untouched (mirrors
    # theme_install).
    #
    # Inner ``otlp_hosts`` ruleset (``host`` matcher): which OTLP collector hosts
    # the metrics exporter may send to (RFC crew-lts-edition, appendix row
    # "Diagnostic telemetry target"). Queried as ``otlp_hosts:<host>`` for every
    # destination before its reader is built and before each export
    # (``metrics/otlp_governance.py``), policy layer only like the beacon probe. A policy that names the row with
    # ``enabled: false`` therefore stops OTLP export too; an unnamed ruleset
    # leaves every host permitted, as before.
    "capabilities.telemetry": ScopeSpec(
        CAPABILITY, capability_default=True, scope_matchers={"otlp_hosts": "host"}
    ),
    # Auto-deriving the dashboard's OWN tailnet origin (``dashboard/tailnet.py``,
    # RFC §4). When ``dashboard.tailscale.enabled`` is on, the gateway shells out
    # to the local ``tailscale`` daemon at startup and, on success, puts the
    # resulting MagicDNS name into the CSRF origin allowlist (with
    # ``dashboard.tailscale.https_port`` in the origin when it is not 443) and the
    # DNS-rebinding ``Host`` barrier. A managed fleet frequently may not do
    # either half: some hosts must not invoke the tailnet CLI at all, and — the
    # sharper case — an origin set that only a fleet-controlled ``dashboard.url``
    # is allowed to widen must not be widenable by a name the app derived for
    # itself. The operator-facing switch is reachable from ``config.json``, the
    # ``config.local.json`` overlay and the CLI, so exactly like
    # ``capabilities.telemetry`` it is a control the running app (and its agent)
    # can lift; this row is the one it cannot, because it is read from the
    # trust-root ``security_policy.json``, which sits in
    # ``security._SENSITIVE_HOME_DIRS`` — the agent can neither read nor rewrite
    # its own ceiling.
    #
    # Default True: naming this row without ``enabled`` must keep TODAY's behaviour
    # byte-for-byte. The feature is already off by default in config, so a default
    # of False would deny tailnet derivation for a policy that mentioned the row
    # only to configure something about it. (An unnamed row is ungoverned and
    # permitted regardless of this default — see the CAPABILITY-DEFAULT CONTRACT
    # above.) An enterprise that wants it off says so.
    # Consulted at THREE chokepoints, because any one alone is a half-control:
    #   * ``tailnet.resolve_tailnet_host`` — returns "" so no origin is derived
    #     and the daemon is not even consulted (the action itself);
    #   * the dashboard config PATCH allowlist — refuses an ENABLING write with
    #     403, so a pinned host cannot be left storing ``enabled: true`` behind a
    #     control that does nothing;
    #   * ``kirocrew config set dashboard.tailscale.enabled true`` — exits 1
    #     without writing, for the same reason on a headless host.
    # Writing ``false`` stays allowed at both write chokepoints (tightest-wins).
    # POLICY LAYER ONLY: ``tailnet.is_governance_pinned_off`` requires
    # ``layer == "policy"``, so a Level-2 profile pinning this row does NOT
    # suppress the derivation — the probe runs once at gateway startup, is
    # process-wide and carries no session, so a per-surface profile is not the
    # question it answers.
    # Data row only — CONTRACT_VERSION and the evaluator are untouched (mirrors
    # telemetry).
    "capabilities.tailnet_origin": ScopeSpec(CAPABILITY, capability_default=True),
    # The gateway's TCP bind address (RFC appendix row "Bind address and tunnel").
    # Queried with the canonical IP text by ``dashboard.urls.bind_address_for``
    # whenever the address is not ``127.0.0.1`` (today only ``KIROCREW_BIND``
    # widens it). A refused address binds loopback. Policy layer only.
    "bind_address": ScopeSpec(RULESET, matcher="ip"),
    # Extra dashboard origins beyond this machine's loopback origins on the bound
    # port (RFC appendix row "Dashboard origins"): ``dashboard.url``, the
    # configured host, ``KIROCREW_CORS_ORIGINS``, ``KIROCREW_ALLOWED_LOOPBACK_PORTS``
    # and the rest. Queried per origin (``scheme://host[:port]``) by
    # ``dashboard.urls.build_allowed_origins``; a refused origin is dropped. The
    # tailnet origin answers to ``capabilities.tailnet_origin`` instead. The
    # ``origin`` matcher keeps IPv6 brackets literal.
    "dashboard_origins": ScopeSpec(RULESET, matcher="origin"),
    # Desktop control (RFC appendix row "Desktop control"). ANDed with the
    # operator's ``computer_use.json`` opt-in in ``computer_use.enable_state``;
    # a policy-layer ``enabled: false`` keeps the feature off. Default True so
    # naming the row without ``enabled`` keeps today's behaviour.
    "capabilities.computer_use": ScopeSpec(CAPABILITY, capability_default=True),
    # Keeping the screen awake while Computer Use runs. ANDed with the owner's
    # ``keep_screen_awake`` in ``computer_use.json`` (``enable_state``): the hold
    # also keeps the screen saver and its lock from starting, including a lock a
    # device-management profile sets, so a policy-layer ``enabled: false`` forbids
    # it on its own while Computer Use itself stays allowed. Default True so naming
    # the row without ``enabled`` keeps the owner's setting in charge.
    "capabilities.keep_screen_awake": ScopeSpec(CAPABILITY, capability_default=True),
    # "Connect your phone": minting a live mobile session credential (tailnet QR
    # or one-time login link) is an auth-surface widening an enterprise POLICY
    # must be able to close wholesale or narrow per method. The ``methods``
    # ruleset binds on the MobileConnectMethod ids the CPP seam contributes
    # (mirrors capabilities.publish's ``destinations``); WHO implements a method
    # is the orthogonal MobileConnectProvider seam — this gate only decides
    # WHETHER + WHICH. Default True: naming the row without ``enabled`` keeps
    # the personal-install pair working; a governing policy can pin it off.
    # Enforced fail-closed at the methods listing AND at each mint endpoint
    # (the filtered list is presentation, never the control). Data row only —
    # CONTRACT_VERSION and the evaluator are untouched (mirrors publish).
    "capabilities.mobile_connect": ScopeSpec(
        CAPABILITY, capability_default=True, scope_matchers={"methods": "identifier"}
    ),
    # "Share as image": the dashboard turns an assistant reply into a branded
    # PNG card and offers a prefilled post to X / LinkedIn. The card itself is
    # rendered and exported in the browser (no upload — copy / download stay
    # local), but the intent buttons hand the reply's caption text to a
    # third-party site in a URL, so the feature is an egress path for agent
    # output that a managed fleet may forbid wholesale. There is no server-side
    # share action to refuse; the control is the dashboard entry, and the
    # dashboard learns whether to draw it from ``GET /api/dashboard/config``
    # (``social_share_enabled``), which resolves this row server-side so the
    # frontend never guesses. Default True: naming the row without ``enabled``
    # keeps the entry for the standalone user; a governing ceiling — policy or
    # a profile bound to the dashboard surface — withdraws it
    # (``dashboard/social_share.py``: evaluated on the pinned ``dashboard:ui``
    # surface through ``vet_and_audit``, fail-closed, mirroring the
    # mobile_connect listing). Data row only — CONTRACT_VERSION and the
    # evaluator are untouched.
    #
    # Inner ``sites`` ruleset (``identifier`` matcher): which share destinations
    # the dashboard may offer, by id -- ``x``, ``linkedin``, ``instagram`` (the
    # Instagram link the Wrapped menu opens) and ``native`` (the device share
    # panel, which can reach any app) (``social_share.SHARE_SITES``).
    # ``GET /api/dashboard/config`` reports the permitted ids as
    # ``social_share_sites`` and the dashboard offers only those destinations.
    "capabilities.social_share": ScopeSpec(
        CAPABILITY, capability_default=True, scope_matchers={"sites": "identifier"}
    ),
    # Bot export and import. A ``.kirobot`` file carries a Bot's rules, goals, cron
    # jobs with their scripts and the skills its sender wrote: exporting one moves
    # that off the machine in a download, importing one creates an agent from a file
    # the organisation did not author. Both are owner-only dashboard actions with no
    # other control, so a managed fleet may forbid them wholesale. Default True:
    # naming the row without ``enabled`` keeps both for the standalone user; a
    # governing ceiling withdraws them (``dashboard/bot_share.py``: evaluated on the
    # pinned ``dashboard:ui`` surface through ``vet_and_audit``, fail-closed, in
    # front of ``POST /api/members/{slug}/export``, ``POST /api/members/import``, the
    # press of the ``crewmate.import`` card and ``CrewmateSDK.propose``).
    # Data row only -- CONTRACT_VERSION and the evaluator are untouched.
    "capabilities.bot_share": ScopeSpec(CAPABILITY, capability_default=True),
    # Hosted feature-video clips: the gateway fetches a signed manifest from a
    # vendor CDN and then downloads media from it into the data home
    # (``feature_videos_manifest`` / ``feature_videos_cache``). That is outbound
    # traffic to a vendor endpoint plus third-party bytes landing on disk, which a
    # managed fleet frequently may not do at all — so this row sits in the egress
    # family with ``capabilities.telemetry`` and ``capabilities.publish`` rather
    # than with the advisory probes, and is enforced FAIL-CLOSED: an unevaluable
    # ceiling denies.
    #
    # Default True: naming the row without ``enabled`` keeps the documented
    # behaviour for the standalone user, who additionally has the
    # ``dashboard.feature_videos_enabled`` kill switch and a URL override. (An
    # unnamed row is ungoverned and permitted regardless of this default — see the
    # CAPABILITY-DEFAULT CONTRACT above.) An enterprise that wants no vendor fetch
    # says so, and unlike the config switches this row is read from the trust-root
    # ``security_policy.json``, which the agent cannot REWRITE through its file
    # tools (``security._SENSITIVE_HOME_DIRS``, the read+write fence, so those
    # tools cannot read it either) or from a shell the OS sandbox confines, which
    # mounts the keystone read-only. A shell READ of it is permitted
    # by design (see ``security/paths.py``) — the ceiling is not a secret, it is a
    # bound — and ``kirocrew policy show`` prints the same posture summary.
    # Consulted at THREE chokepoints, because any one alone is a half-control:
    #   * the manifest fetch — no request is made, so nothing is learned;
    #   * each clip request in the download pass — no media lands on disk;
    #   * ``POST /api/feature-videos/fetch-all`` — refused 403 rather than
    #     accepted into a task that would deny itself.
    # All three are server-side, and that is the whole surface: the browser is
    # never handed a CDN url (an uncached hosted clip is not offered at all), so
    # there is no client-side fetch for the ceiling to miss.
    # Already-cached clips keep playing under a denial: withdrawing bytes already
    # on disk is a separate decision this row does not make.
    # Data row only — CONTRACT_VERSION and the evaluator are untouched (mirrors
    # social_share).
    #
    # Inner ``hosts`` ruleset (``host`` matcher): which hosts the manifest and
    # its media may be fetched from (a mirror named by the URL override included).
    # Queried as ``hosts:<host>`` before each manifest request and each clip or
    # poster request (``feature_videos_manifest.host_denied``).
    "capabilities.feature_videos_download": ScopeSpec(
        CAPABILITY, capability_default=True, scope_matchers={"hosts": "host"}
    ),
    # The milestones table (``milestones.py``): the top-bar indicator, panel,
    # new-chat feature cards and quiet notices. Local only -- no egress, no model
    # call -- so this is a presentation switch a managed fleet may pin off, and it
    # outranks ``dashboard.milestones_enabled``. Read through ``policy_permits``
    # by ``GET /api/milestones``; a denial answers ``enabled: false``. Default
    # True keeps the feature for the standalone user; the LTS baseline
    # leaves it open (``BASELINE_UNGATED``, RFC D3).
    # Data row only.
    "capabilities.milestones": ScopeSpec(CAPABILITY, capability_default=True),
    # The Jev decision seam: an enabled, sampled session sends message excerpts and
    # skill descriptions to an external, PAID provider endpoint and spends the
    # operator's account to do it. The keystone ``decisions_consent.json`` is the
    # OWNER's switch -- it is not a ceiling, and an owner who consented on a managed
    # machine has still consented to something a fleet may not permit at all. So
    # this row is the fleet's side of the same question, and it sits in the egress
    # family with ``capabilities.telemetry`` / ``publish`` /
    # ``feature_videos_download`` rather than with the advisory probes.
    #
    # Default True: naming the row without ``enabled`` keeps the documented
    # behaviour for the standalone user, whose consent keystone is still the thing
    # that turns the seam on. A governing ceiling -- policy or a profile bound to the
    # dashboard surface -- withdraws it at TWO chokepoints
    # (``decisions/capability.py``: evaluated on the pinned ``dashboard:ui``
    # surface through ``vet_and_audit``, fail-closed, mirroring social_share): the
    # consent PUT refuses to enable, and the gate's own consent read reports NOT
    # consented, so a keystone that already says ``true`` is inert rather than
    # carried over. ``GET /api/dashboard/config`` reports the answer as
    # ``decisions_enabled``, and under a denial the Feature Previews card draws the
    # administrator's notice in place of its controls.
    # Data row only -- CONTRACT_VERSION and the evaluator are untouched (mirrors
    # social_share).
    #
    # Three inner rulesets bound WHAT the seam may use once it is on, each queried
    # by ``decide`` before a request is sent (``capability.targets_denied``):
    # ``models`` (``identifier``: the model id the request names), ``points``
    # (``identifier``: the decision point, e.g. ``skills.select``) and
    # ``endpoints`` (``host``: the provider endpoint's host). ``models`` and
    # ``endpoints`` bind the decision provider, so the judge's LLM lane, which
    # runs on the session's own model provider, is asked about its point only.
    # They bind local presets too, because a ``capabilities.decisions`` answer
    # already does.
    #
    # A fourth, ``providers`` (``identifier``), is the per-model allow list: one
    # entry per decision model the picker offers, by its picker id (``jev`` for the
    # hosted provider, each local preset id, ``sagemaker``). ``capability.provider_id``
    # names the configured one, and every check that reads this row for the configured
    # provider asks it too, so a refused model is neither selectable nor used. ``none``
    # is never asked, and neither is an endpoint the owner wrote by hand. An LTS
    # build refuses hosted Jev and every hand-written endpoint in code, whatever
    # this list says (``capability.edition_refuses``).
    "capabilities.decisions": ScopeSpec(
        CAPABILITY,
        capability_default=True,
        scope_matchers={
            "models": "identifier",
            "points": "identifier",
            "endpoints": "host",
            "providers": "identifier",
        },
    ),
    # The same seam answered by a LOCAL PRESET model on this machine
    # (``decisions/local_models.py``) instead of hosted Jev. Nothing leaves the
    # machine and nothing is spent, so a fleet that permits hosted Jev can still
    # withdraw local models by pinning THIS row off. It only narrows: a pinned
    # ``capabilities.decisions`` deny still withdraws local models too, as it did
    # before this row existed. Same two chokepoints and the same fail-closed probe
    # (``decisions/capability.py``), selected by whether the configured provider is
    # a route-built preset address -- a hand-written loopback address can be a
    # tunnel to hosted Jev and stays under the row above. Default True: an omitted
    # row permits, as for every capability.
    # Data row only -- CONTRACT_VERSION and the evaluator are untouched.
    "capabilities.decisions_local": ScopeSpec(CAPABILITY, capability_default=True),
    # Installing extensions through the edition's ``CapabilityManager``: MCP
    # servers, skills, agent packages and plugin sync. Off pins every install,
    # uninstall and sync shut. Inner ``extensions`` ruleset (``identifier``): what
    # may be installed, as ``<kind>:<id>`` (``mcp:github``, ``plugin:reviewer``).
    # Enforced at the seam every caller goes through
    # (``capability_bound.BoundedCapabilityManager``, via
    # ``extension_governance``). Default True: naming the row without ``enabled``
    # keeps install working. RFC LTS edition, appendix rows "Extension
    # install", "Extension uninstall" and "Plugin sync". Named by the RFC's policy
    # term, not its ``capability_install`` Crew key: an edition may already
    # ``register_scope`` that name with its own spec, and a second spec under one
    # name makes ``register_scope`` raise at composition.
    "capabilities.extension_install": ScopeSpec(
        CAPABILITY, capability_default=True, scope_matchers={"extensions": "identifier"}
    ),
    # App developer mode (``apps/dev_mode.py``): live reload and ``no-store``
    # serving of an app's own UI tree. Asked at the toggle and on every read, so a
    # policy that turns it off also stops apps already in dev mode. Default True.
    # ``extension_governance.developer_mode_permitted`` is the one reader. RFC
    # LTS edition, appendix row "App developer mode".
    "capabilities.app_dev_mode": ScopeSpec(CAPABILITY, capability_default=True),
    # Kiro Cloud Sessions, a session environment that has been removed. Nothing
    # reads this row any more. It stays so a policy that names it still parses: an
    # unknown governed key fails the whole policy closed (``parsing``), and the
    # row has no successor for ``RETIRED_SCOPES``. Data row only.
    "capabilities.kiro_cloud_sessions": ScopeSpec(CAPABILITY, capability_default=False),
    # Opt-in: on a host whose policy governs any scope, credential redaction stays on
    # unless the top policy tier enables this row (``redaction_switch.owner_may_disable``,
    # policy layer only). The row of the owner's one setting, on every path. Data row only.
    "capabilities.credential_redaction_off": ScopeSpec(CAPABILITY, capability_default=False),
}

#: Retired scopes a policy or profile may still name, each with the row that governs
#: what it did. A grant of a retired row (``{"enabled": true}``) grants nothing; any
#: other value is read as a deny of the successor, so retiring a row never loosens a
#: ceiling. Either way a warning names it, and the policy still loads.
RETIRED_SCOPES: Dict[str, str] = {
    # Governed the output-seams switch, which is now part of the one redaction setting.
    "capabilities.credential_redaction_seams_off": "capabilities.credential_redaction_off",
}


def register_scope(name: str, spec: ScopeSpec) -> None:
    """Register a new governed scope (extensibility seam).

    Raises on a conflicting redefinition so a typo cannot shadow a built-in.
    """
    existing = SCOPE_CATALOG.get(name)
    if existing is not None and existing != spec:
        raise ValueError(f"scope {name!r} already registered with a different spec")
    if spec.ordinal_scale and spec.ordinal_scale not in _ORDINAL_SCALES:
        raise ValueError(f"scope {name!r} references unknown ordinal scale {spec.ordinal_scale!r}")
    if spec.matcher not in _MATCHERS:
        raise ValueError(f"scope {name!r} references unknown matcher {spec.matcher!r}")
    SCOPE_CATALOG[name] = spec


# Scope aliases: the provider doc names the profile's path scopes ``folders.read``/
# ``folders.write`` but the policy names them ``filesystem.read``/``.write`` (App.
# A.3 note + the worked example). They are the SAME path ceiling — both resolve
# through the ``path`` matcher and the gate queries ``filesystem.*`` — so a
# ``folders.*`` key is normalized to its ``filesystem.*`` scope at parse time.
# Without this, a profile's ``folders.write`` would land in a separate control
# key and silently fail to narrow the ``filesystem.write`` the gate evaluates.
_SCOPE_ALIASES: Dict[str, str] = {
    "folders.read": "filesystem.read",
    "folders.write": "filesystem.write",
}
