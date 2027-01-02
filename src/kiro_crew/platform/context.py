"""The PlatformContext composition object and the active-context accessor.

KiroCrew uses the Composed Platform Providers (CPP) model to share one core
between the public open-source edition and the Amazon-internal companion.  The
public core defines a set of *extension points* — interfaces in
``kiro_crew.platform.interfaces`` — and ships a ``Default*`` adapter for each
that reproduces today's open-source behavior.  An internal companion package
supplies Amazon adapters for the same interfaces.

The :class:`PlatformContext` is the frozen object, built once at boot, that
holds the chosen adapter for every extension point.  Core code reads only from
the context (directly when it has it, or via :func:`current_context` for
module-level functions), so the public core never names an Amazon class.

See ``docs/system-specs/modules/platform-context.md``.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import hashlib
import itertools
import logging
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterator, Optional, Tuple, TypeVar

if TYPE_CHECKING:  # avoid import cycles — config.loader imports heavy modules
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform.governance import GovernanceCeiling
    from kiro_crew.platform.interfaces import (
        AcceptanceCheckProvider,
        AgentCatalogProvider,
        AgentExecutableResolver,
        AgentIdentityProvider,
        AgentRuntime,
        AppRegistryPolicy,
        AppsLoader,
        BrowserCredentialProvider,
        CapabilityManager,
        CloudInstancePolicyProvider,
        CredentialPolicy,
        DashboardContributor,
        DecisionModelRegistry,
        DeniedRuleProvider,
        EmbeddingSource,
        ExternalAccessPolicy,
        FeatureApp,
        FeedbackTrackerProvider,
        FrontVerifier,
        GatewayLifecycleProvider,
        IdentityProvider,
        ImportSourceProvider,
        JailProvider,
        KnowledgeProvider,
        McpToolingProvider,
        MemoryFilesProvider,
        MobileConnectProvider,
        PackageManager,
        PromptSourceProvider,
        ProviderRegistry,
        PublishRegistry,
        RemoteProvisionerProvider,
        RemoteSignInProvider,
        SandboxPolicy,
        SkillDiscoveryProvider,
        SlackEnterpriseGate,
        SpeechProviderRegistry,
        TelemetryProvider,
        TipsProvider,
        TunnelProvider,
    )
    from kiro_crew.platform.security_authority import PolicyAuthority

# Bumped on any field add/rename or interface-semantics change.  A companion
# built against a different CONTRACT_VERSION refuses to compose (see
# bootstrap._assert_contract).
#
# PINNED AT 1 PRE-LAUNCH: there is no shipped release yet, and the companion is
# always rebuilt in lockstep with the core from the same source, so the
# composition-time mismatch guard always compares 1 == 1.  Bumping per-field
# would only churn the seam without protecting any deployed companion.  Start
# incrementing this only after the first public release, when a separately-built
# companion can pin against a frozen contract.  (Every seam added pre-launch —
# the ``governance`` carrier, then the ``knowledge``/``dashboard``/``jail``
# extension points, then ``agent_identity`` — landed under this same v1, no bump.)
CONTRACT_VERSION = 1

_logger = logging.getLogger(__name__)

# Valid profiles.  ``standalone`` is the public default; ``enterprise`` loads a
# companion package that composes a non-default context (e.g. an SSO overlay).
PROFILE_STANDALONE = "standalone"
PROFILE_ENTERPRISE = "enterprise"


class PlatformCompositionError(RuntimeError):
    """Raised when the platform context cannot be composed safely.

    This is a *fail-closed* signal: a non-standalone profile that cannot find
    its companion, a contract-version mismatch, or a companion that would
    weaken the security floor all abort boot rather than silently downgrade.
    """


# ── Reserved (declared-inert) slots ──
#
# A field listed here is part of the published contract but has NO consumption
# site in the core: overriding it changes NOTHING.  The declaration lives HERE,
# next to the dataclass an implementor actually reads, because the previous
# "NOT YET WIRED" notes were buried in ``interfaces.py``/``defaults.py``
# docstrings — invisible from the composition root where an edition author
# writes ``dataclasses.replace(ctx, package_manager=MyPackageManager())`` and
# gets silence.
#
# Two enforcement arms keep this honest and rot-proof, both in
# ``test_platform_cpp_seam_coverage.py``:
#
#   1. Every ``PlatformContext`` field must be EITHER consumed by non-platform
#      core code OR listed here.  A new field with no consumption site fails the
#      build instead of becoming the next dead seam.
#   2. A field listed here must have NO non-platform consumption site.  So
#      wiring a reserved slot fails the build until its entry is deliberately
#      REMOVED from this map — the marker cannot silently outlive the inertness
#      it documents.
#
# At runtime, ``PlatformContext.__post_init__`` logs one loud warning per
# reserved slot that carries a non-default value (see ``_warn_reserved_slots``).
# It WARNS rather than raises on purpose: an edition may legitimately compose an
# adapter in anticipation of a slot being wired (its own composition root is
# built in lockstep with the core), and refusing to compose would turn a
# forward-looking, harmless override into a boot failure — a breaking change for
# an out-of-tree companion that composes this seam today.  The warning is the
# signal; the test suite is the gate.
RESERVED_SLOTS: "dict[str, str]" = {
    "embeddings": (
        "no core call site: the public embedding runtime is the bundled "
        "in-process llama.cpp model, so there is no HTTP embed path to source a "
        "model/endpoint/signature from. Swap runtimes via "
        "embeddings.register_embedding_backend() instead."
    ),
    "package_manager": (
        "no core call site: external-tool install hints (ffmpeg, faiss, the voice-aws "
        "extra) are inline brew/winget/pip text in doctor_checks/features.py, not a "
        "single plan-resolution point this seam could own."
    ),
    "feature_apps": (
        "no core call site: bundled apps are discovered through "
        "AppsLoader.manifest_sources()/bundled_app_names() and registered by "
        "apps/manager.py. This slot is a provenance record only."
    ),
}

# Reserved METHODS on an otherwise-live field.  Same contract as
# ``RESERVED_SLOTS`` but one level finer: the field IS consumed, only these
# methods are not.  Declared here (rather than only in an ``interfaces.py``
# docstring) so the reserved surface of the contract is readable in ONE place,
# and asserted by the same coverage test — which fails if a listed method gains
# a non-platform caller, forcing the entry to be removed deliberately.
RESERVED_METHODS: "dict[str, dict[str, str]]" = {
    "agent_runtime": {
        "managed_mcp_servers": (
            "no core call site: the agent config is built from the "
            "agent._MANAGED_MCP_SERVERS module global directly. Contribute extra "
            "servers via McpToolingProvider.extra_mcp_servers(), which IS wired "
            "and merges ADD-only into the same map. (The sibling "
            "run_first_run_setup IS wired — see slack/gateway.py.)"
        ),
    },
    "identity": {
        "whoami": (
            "no core call site: the resolved principal is not displayed or "
            "authorized against anywhere in the core. IdentityProvider.status() "
            "is the wired surface — return the principal in its payload."
        ),
        "issuer": (
            "no core call site: nothing in the core branches on or displays the "
            "identity issuer. Surface it through status() instead."
        ),
    },
}


def _reserved_slot_is_default(field_name: str, value: Any) -> bool:
    """True when *value* is the stock ``Default*`` adapter for a reserved slot.

    Compares by the adapter CLASS actually composed by
    ``bootstrap.build_default_context``, resolved lazily from ``defaults`` so
    this module stays import-light and cycle-free.  Class identity (not
    ``isinstance``) is deliberate: a companion SUBCLASS of a ``Default*``
    adapter is a real override — it can change behavior — so it must still warn.

    Unknown/unresolvable adapters are treated as NON-default (warn), keeping the
    signal loud rather than silently swallowing an override.
    """
    if field_name == "feature_apps":
        # Not an adapter — the default is the empty tuple.
        return value == ()
    try:
        # circular import: this module deliberately carries NO runtime
        # ``kiro_crew`` import — every one above is inside ``TYPE_CHECKING`` —
        # because it is the leaf the rest of the platform imports.  ``defaults``
        # pulls in ``kiro_crew.security`` and ``sso_status``, which reach back
        # into ``platform.context`` for ``current_context()`` (the documented
        # ``sel.py`` deferred pattern), so importing it at module scope here
        # would close that cycle at import time.
        from kiro_crew.platform import defaults as _defaults
    except Exception:  # pragma: no cover - defensive; defaults always importable
        return False
    default_cls = _RESERVED_DEFAULT_ADAPTERS.get(field_name)
    if default_cls is None:
        return False
    return type(value) is getattr(_defaults, default_cls, None)


# Reserved slot → the name of its stock ``Default*`` adapter class in
# ``platform.defaults``.  Kept as NAMES (not imports) so ``context`` never
# imports ``defaults`` at module load.  The coverage test asserts this map's
# keys match ``RESERVED_SLOTS`` minus the non-adapter ``feature_apps`` slot, so
# a new reserved slot cannot forget its default and silently warn on every boot.
_RESERVED_DEFAULT_ADAPTERS: "dict[str, str]" = {
    "embeddings": "DefaultEmbeddingSource",
    "package_manager": "DefaultPackageManager",
}

# One warning per (slot, adapter type) per process.  ``dataclasses.replace`` may
# rebuild the context several times during a composition root, and
# ``current_context()``'s lazy default can run in short-lived subprocesses — a
# per-construction warning would spam the log for one override.  Keyed by the
# adapter type as well as the slot so a LATER, different override still reports.
_RESERVED_WARNED: "set[Tuple[str, str]]" = set()


def _warn_reserved_slots(ctx: "PlatformContext") -> None:
    """Log one loud warning per reserved slot carrying a non-default adapter.

    The runtime half of the reserved-slot contract: an edition that composes an
    adapter into an inert slot gets a visible boot-time line naming the slot, the
    adapter, why it is inert, and the wired alternative — instead of the silence
    that made these seams look live.  Deduped per process (see
    ``_RESERVED_WARNED``).

    Never raises: this is diagnostics, and a composition-time crash here would
    break the very boot path it is meant to annotate.  Called from
    ``PlatformContext.__post_init__``, so it also covers the companion's
    ``dataclasses.replace`` path.
    """
    try:
        for field_name, reason in RESERVED_SLOTS.items():
            value = getattr(ctx, field_name, None)
            if _reserved_slot_is_default(field_name, value):
                continue
            key = (field_name, f"{type(value).__module__}.{type(value).__qualname__}")
            if key in _RESERVED_WARNED:
                continue
            _RESERVED_WARNED.add(key)
            _logger.warning(
                "PlatformContext.%s is a RESERVED slot: %s composed a non-default "
                "value into it, which the core NEVER reads, so it has NO effect. %s",
                field_name,
                key[1],
                reason,
            )
    except Exception:  # pragma: no cover - diagnostics must never break boot
        _logger.debug("reserved-slot warning pass failed", exc_info=True)


@dataclass(frozen=True)
class PlatformContext:
    """Immutable bundle of the chosen adapter for every extension point.

    Built once at boot by :func:`kiro_crew.platform.bootstrap.bootstrap_context`
    and never mutated.  The public edition composes a context whose every
    interface field is a ``Default*`` adapter; the Amazon companion replaces a
    subset via ``dataclasses.replace`` in its composition root.

    **Reserved slots.**  Fields marked ``[RESERVED]`` below are published
    contract but have NO consumption site in the core — overriding one changes
    nothing.  ``RESERVED_SLOTS`` (above) carries the reason and the wired
    alternative for each, ``RESERVED_METHODS`` does the same for individual
    methods on otherwise-live fields, and composing a non-default value into a
    reserved slot logs one loud warning at boot.  Both maps are asserted against
    real consumption sites by ``test_platform_cpp_seam_coverage.py``, so a slot
    cannot stay marked once it is wired (nor be added without a marker).
    """

    # ── carriers (not interfaces) ──
    contract_version: int
    profile: str
    cfg: "KiroCrewConfig"

    # ── boot-layer extension points ──
    providers: "ProviderRegistry"
    publish: "PublishRegistry"
    # ``run_first_run_setup`` is wired (slack/gateway_runtime/service_boot.py); ``managed_mcp_servers``
    # is [RESERVED] — see RESERVED_METHODS.
    agent_runtime: "AgentRuntime"
    agent_executable: "AgentExecutableResolver"
    gateway_lifecycle: "GatewayLifecycleProvider"
    sandbox: "SandboxPolicy"
    credentials: "CredentialPolicy"
    security: "PolicyAuthority"
    slack_gate: "SlackEnterpriseGate"
    # ``whoami``/``issuer`` are [RESERVED] — see RESERVED_METHODS.
    identity: "IdentityProvider"
    # Agent workload identity / token vending. Distinct from ``identity``
    # (operator SSO). v1 addition (no CONTRACT_VERSION bump).
    agent_identity: "AgentIdentityProvider"
    embeddings: "EmbeddingSource"  # [RESERVED] — see RESERVED_SLOTS
    mcp_tooling: "McpToolingProvider"
    agent_catalog: "AgentCatalogProvider"
    prompt_sources: "PromptSourceProvider"
    skill_discovery: "SkillDiscoveryProvider"
    # The edition's feature-tip pool. The one REPLACE-capable seam in this
    # contract: a supplied pool takes over from the public curated file AND the
    # docs-scan catalog rather than being unioned into them, because a public tip
    # advertises a capability an edition build may not have. v1 addition (no
    # CONTRACT_VERSION bump).
    tips: "TipsProvider"
    # Edition-contributed denied-command rules the OPERATOR can switch off.
    # Distinct from ``security`` (the un-weakenable overlay floor).
    # v1 addition (no CONTRACT_VERSION bump).
    denied_rules: "DeniedRuleProvider"
    import_sources: "ImportSourceProvider"
    capability_manager: "CapabilityManager"

    # ── install / structural extension points ──
    external_access: "ExternalAccessPolicy"
    registry: "AppRegistryPolicy"
    apps_loader: "AppsLoader"
    package_manager: "PackageManager"  # [RESERVED] — see RESERVED_SLOTS
    knowledge: "KnowledgeProvider"
    # Where memory's markdown SOURCE text is read and written. Consumed by
    # ``MemoryStore`` and by the vector store's document ingestion; memory's
    # DERIVED state (the FTS index, the SQLite stores, the FAISS vectors) stays on
    # local disk and does not travel through this seam, because it is rebuilt from
    # the source text and a cache behind a possibly-remote boundary would cost a
    # round trip per row to reconstruct something reconstructible by definition.
    memory_files: "MemoryFilesProvider"

    # ── runtime-service / frontend extension points ──
    tunnel: "TunnelProvider"
    telemetry: "TelemetryProvider"
    dashboard: "DashboardContributor"
    # Verifies a trusted front's credential in ``signed`` mode on the trusted-front
    # port (dashboard/trusted_front.py). The Default verifies nothing. v1 addition
    # (no CONTRACT_VERSION bump).
    front_verifier: "FrontVerifier"
    jail: "JailProvider"
    mobile_connect: "MobileConnectProvider"
    # Remote-instance provisioners the Set-up tab offers (the built-in EC2 lane
    # plus whatever the edition adds), each backed by a ``LaunchEngine`` the
    # core's launch job drives. v1 addition (no CONTRACT_VERSION bump).
    remote_provisioners: "RemoteProvisionerProvider"
    # Managed policies and boundary statements added to every EC2 crew's
    # instance role (a host agent an organization requires). Empty by default.
    # v1 addition (no CONTRACT_VERSION bump).
    cloud_instance_policy: "CloudInstancePolicyProvider"
    # Where Report a Problem / `kirocrew doctor` send the user to file the
    # bundle. REPLACE-capable like ``tips``: the public pre-filled GitHub link
    # or the edition's own URL, never a merge of the two. The backend half of
    # the dashboard's ``setFeedbackTracker`` seam. v1 addition (no
    # CONTRACT_VERSION bump).
    feedback: "FeedbackTrackerProvider"
    # Session cookies for Kiro's own Chromium, applied by the gateway's browser
    # supervisor at every start and when the source or the settings changed
    # before an agent navigation; never for the person's own Chrome. The Default
    # supplies nothing. v1 addition (no CONTRACT_VERSION bump).
    browser_credentials: "BrowserCredentialProvider"
    # Edition-registered STT / TTS providers and the edition's default choice.
    # ADD-only: a name colliding with a built-in or ``off`` fails boot. Read by
    # ``kiro_crew.speech_providers``. v1 addition (no CONTRACT_VERSION bump).
    speech: "SpeechProviderRegistry"
    # The edition's checks behind ``kirocrew acceptance-check``. v1 addition (no
    # CONTRACT_VERSION bump).
    acceptance_checks: "AcceptanceCheckProvider"
    # Decision models the edition adds to the Decision model list. ADD-only: an
    # id colliding with a built-in model fails boot. Read by
    # ``kiro_crew.decision_models``. v1 addition (no CONTRACT_VERSION bump).
    decision_models: "DecisionModelRegistry"
    # The bearer the gateway's remote resource holder presents to a remote (url)
    # MCP server. Read by ``kiro_crew.mcp_gateway.remote_sign_in``. v1 addition
    # (no CONTRACT_VERSION bump).
    remote_sign_in: "RemoteSignInProvider"

    # ── bundled feature apps ──
    feature_apps: "Tuple[FeatureApp, ...]"  # [RESERVED] — see RESERVED_SLOTS

    # ── governance carrier (Level 1 enterprise security ceiling) ──
    # Frozen at boot from the trust-root policy path; ``None`` on a standalone
    # host with no policy present (editable secure-defaults).  Read at every
    # enforcement chokepoint via ``current_context().governance``.  Defaulted so
    # the single constructor and the companion's ``dataclasses.replace`` paths
    # need no change beyond opting in.
    governance: "Optional[GovernanceCeiling]" = None

    def __post_init__(self) -> None:
        """Bind the ``CapabilityManager`` bound + warn on reserved-slot overrides.

        Two composition-time concerns, both of which must run on the single
        constructor AND on the companion's ``dataclasses.replace`` path (which
        re-invokes ``__init__``).

        **Reserved-slot warning.** ``_warn_reserved_slots`` emits one loud
        warning per :data:`RESERVED_SLOTS` field that carries a non-default
        adapter, turning a silently-ignored override into a visible log line at
        boot. It warns rather than raises — see the ``RESERVED_SLOTS`` comment
        for why refusing to compose would be a breaking change.

        **``CapabilityManager`` LIVENESS bound.** Every ``CapabilityManager`` is wrapped ONCE here in
        ``BoundedCapabilityManager`` so that EVERY reader of
        ``current_context().capability_manager`` — the dashboard handlers AND any
        future non-dashboard consumer that follows the documented CPP pattern of
        reading the context directly — inherits the ``asyncio.wait_for`` mutation
        bound. Enforcing it at the seam (where the Protocol declares the contract)
        rather than at a leaf dashboard accessor closes the gap where a new call
        site could obtain an unbounded manager and reintroduce the hang class the
        bound exists to prevent.

        Runs on the single constructor AND the companion's ``dataclasses.replace``
        path (``replace`` re-invokes ``__init__``); ``bind_capability_manager`` is
        idempotent, so a ``replace`` that carries an already-bounded manager
        forward is not double-wrapped. The frozen dataclass forbids normal
        assignment, so the wrap is installed via ``object.__setattr__``.
        """
        # Deferred import: keep this module import-light and avoid any chance of
        # a cycle through the interfaces/adapters at platform package load.
        from kiro_crew.platform.capability_bound import bind_capability_manager

        object.__setattr__(
            self, "capability_manager", bind_capability_manager(self.capability_manager)
        )
        _warn_reserved_slots(self)

    @property
    def is_enterprise(self) -> bool:
        return self.profile == PROFILE_ENTERPRISE


# ── Active-context accessor ──
# Module-level functions that cannot easily take a ``ctx`` argument (e.g.
# security.is_denied, sandbox arg builders) read the process-global context set
# once at boot.  Tests that compose a non-default context must set_context()
# and reset around the test (see the reset_platform_context fixture).
_ACTIVE: Optional[PlatformContext] = None

# Bumped on EVERY install of ``_ACTIVE``, so a consumer that caches something
# derived from ``ctx.governance`` can tell that the ceiling underneath it moved.
#
# The ceiling was boot-frozen when this counter did not exist, so nothing needed
# it: a cache built after boot was built against the final answer.  Central
# policy distribution breaks that — ``policy_distribution`` installs a re-fetched
# ceiling mid-session — and the one cache that matters,
# ``governance_profiles.ProfileStore``, folds this into its freshness key.  A
# boolean "is a fallback declared" cannot carry the fact on its own: swapping one
# declared fallback for a different one leaves that boolean True on both sides, so
# the store would keep serving profiles composed against the retired ceiling.
#
# Incremented by :func:`_install`, which is the ONLY writer of ``_ACTIVE`` —
# including the lazy default and the test reset — so no future install site can
# forget to bump it.
_GOVERNANCE_GENERATION = 0
_GENERATION_LOCK = threading.Lock()

# The context the lazy default in :func:`current_context` installed, while it is still
# the active one. Written only by :func:`_install`, which clears it on every declared
# install, so it never outlives the context it names.
_LAZY_DEFAULT: Optional[PlatformContext] = None  # process-cache-ok: reset_context clears it

# Callbacks run on every DECLARED install of ``_ACTIVE`` (every one except the silent
# lazy default -- see ``register_ceiling_install_hook``), so a consumer that must
# re-derive something from the new ceiling is PUSHED the change instead of polling.
#
# The alternative — every consumer re-reading governance behind a TTL cache — was
# tried for the ``approval_modes`` YOLO verdict and is what this registry replaces:
# a cache needs a freshness key, a three-state "not resolved under this ceiling yet"
# verdict, and an off-loop refresh, and each of those carries its own window in
# which a stale answer is served. An install is a discrete event, so a consumer told
# about it holds an answer that is either current or does not exist.
#
# A registry rather than a direct import because the consumers sit ABOVE this module
# (``safety_override`` already imports from here), so calling into them by name would
# be a cycle. Each registers itself at its own import.
_CEILING_INSTALL_HOOKS: "list[Callable[[Optional[PlatformContext]], None]]" = []
# Run BEFORE ``_ACTIVE`` is reassigned, so a consumer can invalidate what it derived
# from the OUTGOING ceiling while the incoming one is not yet visible.
#
# Publishing first and invalidating after leaves a window whose width is a full
# governance resolution: the new ceiling is live, the derived answer still belongs to
# the retired one, and a concurrent authorization read is decided by the stale answer.
# For an authorization consumer that window is a bypass, so invalidation cannot be the
# second half of the install -- it has to be the first.
_CEILING_INVALIDATE_HOOKS: "list[Callable[[], None]]" = []
_HOOKS_LOCK = threading.Lock()


def register_ceiling_install_hook(cb: "Callable[[Optional[PlatformContext]], None]") -> None:
    """Call ``cb(ctx)`` after every DECLARED install of the active context.

    ``ctx`` is the context just installed, or ``None`` for :func:`reset_context` —
    a hook that caches something ceiling-derived should treat ``None`` as "there is
    no ceiling to derive from" rather than as a ceiling that permits everything.

    "Declared" excludes ONE install: the lazy default :func:`current_context` composes
    when nothing was installed. That one is reached from inside a governance read (the
    profile store resolves the active context to build its freshness key), so a hook
    that reads governance would call back into a store that is mid-load and be handed
    its fail-closed "not loaded" answer -- a verdict about nothing. It also needs no
    hook: a consumer cannot be holding anything derived from a ceiling before the first
    derivation happens, and that first derivation is what triggers the lazy install.

    Idempotent per callable, so a module imported twice under different names does
    not get its hook run twice. Registration does NOT replay the install that may
    already have happened: a hook that needs to cope with being registered late must
    say so itself (see ``safety_override.yolo_policy_permits``), because resolving
    governance from inside an import is how import cycles are born.
    """
    with _HOOKS_LOCK:
        if cb not in _CEILING_INSTALL_HOOKS:
            _CEILING_INSTALL_HOOKS.append(cb)


def register_ceiling_invalidate_hook(cb: "Callable[[], None]") -> None:
    """Call ``cb()`` just BEFORE a declared install replaces the active context.

    For a consumer whose derived value is an AUTHORIZATION answer. ``cb`` must make
    that value fail closed and must do no I/O and take no lock a reader might hold:
    it runs on the install path, ahead of the new ceiling becoming visible, and the
    matching install hook writes the real answer immediately afterwards. It is told
    nothing about the incoming ceiling on purpose -- its only job is to stop serving
    the outgoing one.

    Paired with :func:`register_ceiling_install_hook` and skipped on exactly the same
    one install (the lazy default), so a consumer registering both is masked and
    re-resolved as a unit.
    """
    with _HOOKS_LOCK:
        if cb not in _CEILING_INVALIDATE_HOOKS:
            _CEILING_INVALIDATE_HOOKS.append(cb)


def _notify_ceiling_invalidating() -> None:
    """Run the pre-publication invalidate hooks. Never raises.

    A hook that raises must not stop the install, and it cannot leave a consumer
    fail-OPEN either: the hooks here only ever withdraw a derived permission, so a
    failure at worst leaves the previous answer in place -- which is the same state
    publishing-then-invalidating had, and the install hook still corrects it.
    """
    with _HOOKS_LOCK:
        hooks = list(_CEILING_INVALIDATE_HOOKS)
    for cb in hooks:
        try:
            cb()
        except Exception:
            _logger.debug("ceiling invalidate hook %r failed", cb, exc_info=True)


def _notify_ceiling_installed(ctx: Optional[PlatformContext]) -> None:
    """Run the install hooks. Called with NO lock held, and never raises.

    Outside ``_GENERATION_LOCK`` deliberately: a hook resolves governance, which
    reads :func:`governance_generation` through ``ProfileStore``'s freshness key —
    and that takes the same non-reentrant lock, so calling a hook while holding it
    deadlocks the install. A hook that raises must not take the install down with
    it either: the context IS installed by the time these run, so a failed hook
    leaves a stale derived value, not a half-installed ceiling.
    """
    with _HOOKS_LOCK:
        hooks = list(_CEILING_INSTALL_HOOKS)
    for cb in hooks:
        try:
            cb(ctx)
        except Exception:
            _logger.debug("ceiling install hook %r failed", cb, exc_info=True)


def _install(ctx: Optional[PlatformContext], *, notify: bool = True) -> None:
    """Assign ``_ACTIVE``, bump the generation, then push to the hooks.

    The single writer of ``_ACTIVE``, which is what makes the hooks complete: every
    declared install -- boot, ``policy_distribution.apply_ceiling``, the test reset --
    goes through here, so no install site can forget to announce itself.

    Three phases, and the ORDER is the point. Invalidation runs first, so no consumer
    serves an answer derived from the outgoing ceiling once the incoming one is live;
    then the context is published; then the install hooks resolve the real answer
    against it. Publishing before invalidating leaves a governance-resolution-wide
    window in which the new ceiling is in force and the old answer is still being
    handed out -- for an authorization answer, a bypass.

    ``notify=False`` is for the lazy default alone; see
    :func:`register_ceiling_install_hook` for why that one install is silent.
    """
    global _ACTIVE, _GOVERNANCE_GENERATION, _LAZY_DEFAULT
    if notify:
        _notify_ceiling_invalidating()
    with _GENERATION_LOCK:
        _ACTIVE = ctx
        _LAZY_DEFAULT = None if notify else ctx
        _GOVERNANCE_GENERATION += 1
    if notify:
        _notify_ceiling_installed(ctx)


def governance_generation() -> int:
    """Monotonic counter of how many contexts have been installed this process.

    Read by caches keyed on the active ceiling (see ``_GOVERNANCE_GENERATION``).
    Opaque and comparison-only: callers may test it for equality with a value they
    stored, never interpret its magnitude. Inside :func:`scoped_context` it answers
    that block's own value instead.
    """
    scoped = _SCOPED.get()
    if scoped is not None:
        return scoped.generation
    with _GENERATION_LOCK:
        return _GOVERNANCE_GENERATION


def is_lazy_default(ctx: PlatformContext) -> bool:
    """Is *ctx* the standalone default :func:`current_context` built, still installed?"""
    return ctx is _LAZY_DEFAULT


def set_context(ctx: PlatformContext) -> None:
    """Install the process-global active context (called once at boot).

    Also called after boot by ``policy_distribution.apply_ceiling`` when a
    centrally-fetched policy replaces the ceiling mid-session, and by
    ``bootstrap.resolve_context_unbooted`` when it recomposes the context it
    installed, or a cache-only standalone default, after a policy file changed.
    """
    _install(ctx)


# ── Declared no-I/O peek callers ──
#
# ``installed_context()`` is the one context accessor that does NOT take the
# fail-closed path: where ``current_context()`` refuses to compose open-source
# defaults on a non-standalone host, the peek simply answers ``None``.  That is
# safe only where the no-context answer is already the conservative one — and
# that is a property of the CALLER, not of this function, so the function cannot
# check it.
#
# For a while nothing did.  The contract lived in the docstring below and in
# ``docs/system-specs/modules/platform-context.md``, and the caller set grew from
# one to three with nothing objecting — the spec sentence naming "the one such
# caller" was still describing a set of three.
#
# So the caller set is declared HERE and gated by
# ``test_platform_cpp_seam_coverage.py``, the same declared-map-plus-AST-scan
# shape :data:`RESERVED_SLOTS` uses, rot-proof in both directions:
#
#   1. Every call site of ``installed_context()`` in the package must appear in
#      this map.  A new peek fails the build until its author writes down why ITS
#      no-context answer is conservative — the review question the docstring
#      could only ask politely.
#   2. Every entry must still have a real call site.  A caller that is deleted or
#      renamed takes its entry with it, so the map cannot decay into a list of
#      permissions nobody exercises.
#
# The gate is a forcing function, not a proof: it cannot verify that a written
# justification is TRUE.  What it removes is the silent path — adding a peek now
# costs a diff to the very file whose fail-closed contract is being bypassed, and
# every justification lands in front of a reviewer.
#
# Keys are ``"<path under src/kiro_crew>::<enclosing function>"``.  Each value
# must contain the phrase ``no-context answer`` so the justification is greppable
# and cannot dodge the question it exists to answer.
PEEK_CALLERS: "dict[str, str]" = {
    "dashboard/page_summaries.py::_held_state": (
        "no-context answer is None, compared by identity at the summary send gate: "
        "a context installed between the session check and the send makes the two "
        "differ, so the prompt is not sent, the denial direction. With none installed "
        "at both points the inputs were redacted by the same bare redactor both times. "
        "The gate runs on the event loop under the transport's write lock, where "
        "composing a context is not allowed."
    ),
    "auth/login/endpoints.py::edition_idc_profiles": (
        "no-context answer is no edition sign-in profile: every IAM Identity Center "
        "start URL signs in with the public form, as before the seam existed. The "
        "sign-in-only app runs without a composed platform, so resolving one here "
        "would prevent sign-in; an installed contributor's PlatformCompositionError "
        "still propagates."
    ),
    "auth/company_sign_in.py::company_sign_in_default": (
        "no-context answer is an empty start URL and region pair, the form as it "
        "was before edition defaults. The sign-in-only app runs without a composed "
        "platform, so resolving one here would prevent sign-in. An edition default "
        "only pre-fills an editable field and grants nothing; an installed "
        "contributor's PlatformCompositionError still propagates."
    ),
    "milestones.py::_policy_permits": (
        "no-context answer is 'not permitted': with no installed policy the "
        "milestone hooks count nothing, write no state and emit no metric, which "
        "is the denial direction. The gateway and the MCP servers install a "
        "context at boot, so only an unbooted process (a bare test) is affected; "
        "composing one here would install process-wide state from a hook's "
        "worker thread."
    ),
    "security/redaction.py::_token_param_exempt_prefixes": (
        "no-context answer is the empty prefix set, which means MORE redaction: "
        "pass 4 redacts every `token=` URL value. The lookup can only skip a "
        "value no earlier credential pass claimed, so an absent context cannot "
        "be the reason a credential survives."
    ),
    "security/exfil.py::_exempt_exact_hosts": (
        "no-context answer is the empty exempt-host set, which means MORE "
        "redaction: every host runs the base64-blob / query-length heuristics. "
        "The lookup can only ever RELAX those heuristics, never the hard-"
        "credential floor, so an absent context cannot be the reason a "
        "credential survives — it is stricter than any companion-supplied "
        "exemption list could be."
    ),
    "platform/context.py::redact_log_via_context": (
        "no-context answer is the full OSS baseline redaction pass, which is "
        "byte-for-byte what each of these log sites did before adopting the "
        "helper. Nothing in that state evidences a companion whose policy is "
        "being skipped; the genuine downgrade case — a context IS installed and "
        "its policy failed to compose — is handled separately by withholding "
        "the line's text (LOG_WITHHELD_PLACEHOLDER)."
    ),
    "history_append.py::_redact_at_write_boundary": (
        "no-context answer is the full OSS baseline redaction pass, the same "
        "answer the PlatformCompositionError arm gives, so a user row is never "
        "withheld and known credentials are still removed. Resolving instead "
        "would re-pay a config load on every transcript write of a "
        "non-standalone host that never booted, or install a process-wide "
        "default context from a write path."
    ),
    "staged_start.py::fits": (
        "no-context answer is 'not a plain start': the gateway then loads everything "
        "before its listener opens, as every edition start does. It must peek: "
        "composing a default here would hide that the boot's own composition failed."
    ),
    "speech_providers.py::_installed_speech": (
        "no-context answer is 'no registered speech providers and no edition "
        "default', which is the standalone answer: the built-in STT and TTS sets. "
        "An unknown stored name then keeps its built-in fallback (STT fails closed "
        "to off, TTS falls back to the local default), so an absent context can only "
        "NARROW what is selectable, never route audio anywhere. It must peek: the STT "
        "half runs inside KiroCrewConfig.load(), and current_context() with nothing "
        "installed loads config, which would re-enter that load."
    ),
    "decision_models.py::registered": (
        "no-context answer is 'no registered decision models', which is the "
        "standalone answer: the built-in Decision model list. An edition:// address "
        "then names no entry, and the gate never sends to one. That answer is used "
        "for the list and for an entry's own address only. The rule that keeps a "
        "hand-written address off an entry's host does not peek: "
        "decision_models._claimed reads the entries through current_context() and "
        "stops the address when that read fails, because 'no entries' there would "
        "send to a host an entry claims. The peek stays for the entry's own address: "
        "the gate asks on every decision that names one, and current_context() with "
        "nothing installed loads config on each call on a host that is not standalone."
    ),
    "edition_locks.py::policy_permits": (
        "no-context answer is to fall through to current_context() and the full "
        "fail-closed evaluation, exactly as if the peek were absent. The peek only "
        "short-circuits an oss build whose INSTALLED policy does not name the scope, "
        "where the answer is the same permit that evaluation would give."
    ),
    "edition_locks.py::policy_governs": (
        "no-context answer is to fall through to current_context(), and its error "
        "answers 'governed', which refuses the item; the peek only skips that "
        "resolution on a host that already installed a context."
    ),
    "approval_mode_policy.py::_ceiling_control": (
        "no-context answer is 'no approval_modes rule', so trust and trust_reads stay "
        "permitted. Only the installed ceiling can narrow them, and with no installed "
        "context no ceiling exists that could, which is main's answer. The peek runs "
        "on the event loop, where current_context() would load config."
    ),
    "slack/code_channels/worker_stop.py::_workspace_still_admitted": (
        "no-context answer is a refusal: the Workers-tab Stop's final gate stops "
        "nothing. It re-asks a workspace gate the click already passed through "
        "current_context(), so a context is installed by then; the peek only keeps "
        "that synchronous gate from composing or loading one on the way to a stop."
    ),
    "slack/code_channels/worker_stop.py::_channel_still_admitted": (
        "no-context answer is a refusal: the Workers-tab Stop's final gate stops "
        "nothing. It re-asks the per-channel ceiling the click's entry gate already "
        "read through current_context(), so a context is installed by then; the "
        "peek only keeps that synchronous gate from composing one on the way to a stop."
    ),
    "platform/governance_parts/carriers.py::active_policy_distribution": (
        "no-context answer is an unconfigured PolicyDistribution, i.e. no "
        "central fetch. It is reached only when boot never installed a context, "
        "and then this process holds no ceiling to refresh and runs no refresher "
        "against one; it is also exactly what this function's own except-branch "
        "returns, so the peek cannot produce an answer its error path would not."
    ),
}


def installed_context() -> Optional[PlatformContext]:
    """The INSTALLED context, or ``None``. Never resolves, never raises, no I/O.

    Unlike :func:`current_context` this is a bare attribute read: it does NOT
    load config, does NOT discover plugin entry points, and does NOT compose the
    standalone default. For a caller on a hot path whose answer for "no context"
    is the same as its answer for "the default context", that resolution is pure
    cost -- and on a NON-standalone profile it is unmemoized cost, because
    ``current_context()`` deliberately never caches its fail-closed verdict, so
    every call re-pays the config load before raising.

    Use this ONLY where the no-context answer is already the conservative one.
    A caller that must honour a companion's policy has to go through
    ``current_context()`` and take the fail-closed error.

    Every call site must be declared in :data:`PEEK_CALLERS` with the reason its
    no-context answer is conservative; ``test_platform_cpp_seam_coverage.py``
    fails the build on an undeclared peek, and on a declaration whose call site
    is gone.
    """
    return _ACTIVE


@dataclass(frozen=True, eq=False)
class _Scope:
    """One :func:`scoped_context` block: the context it applies and its own generation."""

    ctx: PlatformContext
    generation: int


# The scope the running code is inside, or None.
_SCOPED: "contextvars.ContextVar[Optional[_Scope]]" = contextvars.ContextVar(
    "kiro_crew_scoped_platform_context", default=None
)
# Scope generations count DOWN from -1, so none can equal an installed generation
# (which counts up from 0) or another scope's.
_SCOPE_GENERATIONS = itertools.count(-1, -1)


def active_scope() -> Optional[object]:
    """The :func:`scoped_context` block the caller runs inside, or ``None``.

    An opaque identity, compared with ``is``: a process-wide cache holds a separate
    entry per scope, so nothing computed under a scope is served outside it.
    """
    return _SCOPED.get()


@contextlib.contextmanager
def scoped_context(ctx: PlatformContext) -> Iterator[PlatformContext]:
    """Make :func:`current_context` answer *ctx* inside the block, and install nothing.

    For a process that runs no boot and applies an edition's policy to one call (the
    MCP gateway daemon wrapping a shared backend): readers outside the block, other
    threads included, keep their own answer, and the fail-closed refusal still holds
    for them. Inside the block :func:`governance_generation` answers the block's own
    value, so a cache keyed on it never shares an entry across the boundary. Nothing
    process-wide moves: neither the process's generation nor the install hooks, which
    announce a context the whole process now runs under and a scope is not one.
    """
    token = _SCOPED.set(_Scope(ctx, next(_SCOPE_GENERATIONS)))
    try:
        yield ctx
    finally:
        _SCOPED.reset(token)


def current_context() -> PlatformContext:
    """Return the active context, lazily building the standalone default.

    A lazy default keeps import-time and test call sites working even when boot
    has not run (e.g. a unit test that imports ``security`` directly).  Normally
    boot installs the real context via :func:`set_context` at process start, so
    the lazy path runs at most once before that.

    Cost / ordering note: while ``_ACTIVE`` is None the lazy path loads config +
    resolves the profile (a cheap SSO-marker stat).  On the STANDALONE happy path it
    runs once and memoizes into ``_ACTIVE``, so subsequent hot-path callers
    (``hooks.on_tool_call``, ``redact_via_context``) pay only an attribute read.
    A NON-standalone profile re-raises every call (it never caches a fail-open
    state).  Callers that drive a process/worker without ``boot_platform`` should
    install a context first to avoid the unbooted resolution; the lazy default is
    a fallback, not the intended boot path.

    Fail-closed guard: the lazy default is only safe when the host actually
    resolves to the standalone profile.  If the profile resolves to a
    non-standalone edition (e.g. a host with the opt-in SSO-identity
    probe or ``KIROCREW_PROFILE=enterprise``) but no context was installed — meaning
    boot failed/was-skipped and a caller would otherwise get open-source defaults
    with no security overlay or credential redaction — refuse to compose and
    raise :class:`PlatformCompositionError`.  Defense-in-depth so a future
    swallowing caller cannot reintroduce the silent fail-open.

    Inside :func:`scoped_context` the scoped context is returned before any of this.
    """
    scoped = _SCOPED.get()
    if scoped is not None:
        return scoped.ctx
    if _ACTIVE is None:
        # deferred (not a cycle): keep config import off the module-load path so
        # importing kiro_crew.platform stays cheap; only the lazy-default path needs it.
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.platform.bootstrap import (  # circular import: bootstrap imports context
            build_default_context,
        )
        from kiro_crew.platform.discovery import (  # circular import: discovery imports context
            plugin_entry_points,
        )
        from kiro_crew.platform.profile import (
            resolve_profile,  # circular import: profile imports context
        )

        cfg = KiroCrewConfig.load()
        profile = resolve_profile(cfg, entry_points=plugin_entry_points())
        if profile != PROFILE_STANDALONE:
            raise PlatformCompositionError(
                f"current_context() reached with no installed context but "
                f"profile resolved to {profile!r}; refusing to compose "
                "open-source defaults (fail-closed). Boot did not run or failed "
                "to compose the companion."
            )
        # Silent: this runs INSIDE a governance read (the profile store resolves the
        # active context for its freshness key), so notifying here would re-enter a
        # store that is mid-load. Nothing needs it -- see
        # ``register_ceiling_install_hook``.
        ctx = build_default_context(cfg, profile=PROFILE_STANDALONE)
        _install(ctx, notify=False)
        # Return the value just built rather than re-reading the global: the read
        # would need a narrowing cast, and another thread could have installed a
        # different context between the install and the read.
        return ctx
    return _ACTIVE


def reset_context() -> None:
    """Clear the active context (test helper)."""
    _install(None)


_T = TypeVar("_T")


_UNSET: Any = object()


def _require_fallback(
    fallback: Any,
    fallback_factory: "Optional[Callable[[], Any]]",
    *,
    where: str = "safe_context_call",
) -> None:
    """Fail loudly at the call site if NEITHER fallback form was supplied.

    Without this guard a caller that forgot both would, on the first transient
    adapter error, silently return the ``_UNSET`` sentinel object — surfacing as
    a confusing ``AttributeError``/``TypeError`` far from the seam.  Checked
    BEFORE running ``fn`` so it raises regardless of whether ``fn`` would error.
    ``where`` names the calling helper so the error points at the function the
    developer actually called (sync vs async sibling).
    """
    if fallback is _UNSET and fallback_factory is None:
        raise TypeError(f"{where} requires either fallback= or fallback_factory=")


def _context_degrade(
    fallback: "_T",
    fallback_factory: "Optional[Callable[[], _T]]",
    log_message: "str | None",
) -> "_T":
    """Shared degrade-path policy for both safe_context_call variants.

    Centralized so a future change (log level, lazy-vs-eager handling) cannot
    diverge between the sync and async siblings.  Called only from inside their
    ``except Exception`` blocks, after ``PlatformCompositionError`` has already
    been re-raised.

    Because this runs INSIDE the caller's ``except`` handler, a raise from
    ``fallback_factory()`` would otherwise escape ``safe_context_call`` uncaught.
    So the factory call is guarded here, keeping the SAME fail-closed discipline
    as the primary thunk: a :class:`PlatformCompositionError` from the factory
    still propagates; any other factory error degrades to the eager ``fallback``
    when one was also supplied, else re-raises (there is no usable value).
    """
    if log_message is not None:
        _logger.debug(log_message, exc_info=True)
    if fallback_factory is not None:
        try:
            return fallback_factory()
        except PlatformCompositionError:
            raise
        except Exception:
            _logger.debug("fallback_factory itself failed", exc_info=True)
            if fallback is _UNSET:
                raise
            return fallback
    return fallback


def safe_context_call(
    fn: "Callable[[], _T]",
    *,
    fallback: _T = _UNSET,
    fallback_factory: "Optional[Callable[[], _T]]" = None,
    log_message: "str | None" = None,
) -> _T:
    """Run a context-reading thunk fail-closed, degrading to a fallback.

    The CPP fail-closed invariant: a :class:`PlatformCompositionError` (a
    non-standalone host that could not compose its companion) MUST abort rather
    than silently degrade to open-source defaults — so it is always re-raised.
    Any *other* exception (a transient adapter failure) degrades to the fallback
    so a best-effort lookup never breaks the caller.

    Centralizing the idiom here means a call site cannot accidentally swallow
    ``PlatformCompositionError`` by writing a bare ``except Exception``.

    The fallback is supplied EITHER eagerly via ``fallback`` OR lazily via
    ``fallback_factory`` (at least one is REQUIRED — passing neither raises
    ``TypeError`` at the call site rather than leaking the ``_UNSET`` sentinel).
    Prefer ``fallback_factory`` when building the fallback is itself expensive or
    fallible: it is invoked ONLY on the degrade path and INSIDE the ``except``
    block, so (a) a happy-path call never pays to build a fallback it discards,
    and (b) an exception raised while building the fallback is still handled here
    rather than escaping the helper uncaught.

    ``log_message`` is logged at debug on the degrade path; pass ``None`` for
    callers that must not log (e.g. a stdio MCP server whose stray writes would
    corrupt the JSON-RPC stream).
    """
    _require_fallback(fallback, fallback_factory)
    try:
        return fn()
    except PlatformCompositionError:
        raise
    except Exception:
        return _context_degrade(fallback, fallback_factory, log_message)


async def async_safe_context_call(
    fn: "Callable[[], Awaitable[_T]]",
    *,
    fallback: _T = _UNSET,
    fallback_factory: "Optional[Callable[[], _T]]" = None,
    log_message: "str | None" = None,
) -> _T:
    """Async sibling of :func:`safe_context_call` (same fail-closed contract).

    For coroutine context calls (e.g. an aiohttp ``on_startup`` / ``on_cleanup``
    hook).  ``fn`` returns an awaitable; everything else — the required-fallback
    guard, re-raise ``PlatformCompositionError``, degrade any other error via the
    shared :func:`_context_degrade` (lazy-vs-eager fallback + debug-log) — is the
    same as the sync version, so a fail-closed policy change is made in one place
    for both.
    """
    _require_fallback(fallback, fallback_factory, where="async_safe_context_call")
    try:
        return await fn()
    except PlatformCompositionError:
        raise
    except Exception:
        return _context_degrade(fallback, fallback_factory, log_message)


def redact_via_context(text: str) -> str:
    """Redact credentials/exfil from *text* through the active PlatformContext.

    The single, canonical credential-redaction shim every egress site should
    import — instead of hand-writing the ``try current_context().credentials
    .redact / except PlatformCompositionError: raise / except Exception:
    fallback`` idiom.

    Routes through ``current_context().credentials.redact`` so a loaded Amazon
    companion's extra credential/cookie regexes apply.  The Default
    ``CredentialPolicy.redact`` delegates to ``security.redact``, so a standalone
    process gets byte-for-byte today's redaction.  Recursion-safe: the Default
    delegates to the bare ``security.redact``, which never calls back into the
    context — only *callers* route through this shim.

    Fail-closed: a :class:`PlatformCompositionError` (a non-standalone host that
    could not compose its companion) is re-raised, never swallowed, so such a
    host does NOT silently downgrade redaction to the OSS baseline.  Any other
    (transient) adapter failure degrades to the bare ``security.redact`` so the
    security pass never silently disappears.

    No logging on the degrade path: this shim runs inside stdio MCP servers
    (``mcp_core`` / ``mcp_cron``) whose stray writes would corrupt the JSON-RPC
    stream. The degrade is COUNTED instead (:func:`_redact_degrades`), so the
    content-scan verdict cache never keeps an answer the baseline gave in the
    companion's place.
    """
    # Deferred import: keep ``security`` (which pulls the redaction regex stack)
    # off the platform module-load path; only the fallback path needs it, and
    # the happy path never imports it.
    try:
        return current_context().credentials.redact(text)
    except PlatformCompositionError:
        raise
    except Exception:
        from kiro_crew.security import redact as _security_redact

        global _last_redact_degrade
        _REDACT_DEGRADES.count = _redact_degrades() + 1
        _last_redact_degrade = object()
        return _security_redact(text)


#: Replaced at each such failure, whatever thread it was on.
_last_redact_degrade = object()


def last_redact_degrade() -> object:
    """The mark of the latest failure. For an answer that is kept: its masks may run on
    other threads than the one that keeps it."""
    return _last_redact_degrade


#: Per-thread count of :func:`redact_via_context` falling back to the bare
#: ``security.redact``. Per THREAD because a content scan runs on one thread and
#: brackets only its own detector calls: another egress site degrading during a
#: 12-second scan says nothing about that scan's verdict.
_REDACT_DEGRADES = threading.local()


def _redact_degrades() -> int:
    """This thread's :data:`_REDACT_DEGRADES`; comparison-only, like
    :func:`governance_generation`. A content scan reads it before and after, and a
    change means the verdict may be the baseline's rather than the active
    context's, so it is not cached."""
    count: int = getattr(_REDACT_DEGRADES, "count", 0)
    return count


def judging_state() -> tuple[int, int, int]:
    """What a verdict on a text depends on besides the text, for a caller that keeps one.

    Read it before the text is judged, and keep the verdict only if it reads the same
    after: a changed :func:`_redact_degrades` means the baseline may have answered.
    """
    from kiro_crew import redaction_seams

    return governance_generation(), redaction_seams.generation(), _redact_degrades()


#: Wide-encoding projections :func:`binary_content_is_flagged` scans beside its
#: ``latin-1`` pass, each as ``(pattern, offset, stride)``.
#:
#: A credential written as UTF-16 or UTF-32 inside an allow-listed container --
#: an ID3v2 UTF-16 tag in ``audio/mpeg``, a UTF-16BE string in
#: ``application/pdf`` -- carries NUL bytes between its characters, so a
#: single-byte projection reads ``K\x00E\x00Y`` and no detector matches. Each
#: pattern finds a run of printable ASCII at one encoding's spacing and the
#: stride lifts those characters back out; both byte orders and both widths are
#: covered, and a run at any alignment falls inside one of them.
#:
#: Matching a RUN, rather than striding the whole buffer, is what keeps this from
#: handing the detectors a second stream of high-entropy bytes: random binary
#: almost never holds a long alternating-NUL sequence, so a media file with no
#: wide text in it contributes nothing to scan and pays only the search.
_WIDE_PROJECTIONS: Tuple[Tuple["re.Pattern[bytes]", int, int], ...] = (
    (re.compile(rb"(?:[\x09\x0a\x0d\x20-\x7e]\x00){8,}"), 0, 2),
    (re.compile(rb"(?:\x00[\x09\x0a\x0d\x20-\x7e]){8,}"), 1, 2),
    (re.compile(rb"(?:[\x09\x0a\x0d\x20-\x7e]\x00\x00\x00){8,}"), 0, 4),
    (re.compile(rb"(?:\x00\x00\x00[\x09\x0a\x0d\x20-\x7e]){8,}"), 3, 4),
)


#: Verdicts of the two content scans below, keyed on everything that decides one:
#: which scan, the bytes (by SHA-256 digest), the ceiling that scanned them
#: (:func:`governance_generation`, so installing a context retires every verdict
#: the old one gave), and the owner's redaction setting as published
#: (``redaction_seams.generation``, so no verdict outlives a change of the setting).
#: A bounded LRU holding a digest and a bool per entry.
#:
#: The same bytes reach these scans again and again: ``POST /api/outbox/notify``
#: scans a file at send time, then ``GET /api/outbox/{filename}`` scans it on every
#: render of its file card and on every Range request the card's ``<video>`` issues.
#: Each pass is GIL-bound regex work over up to the 50 MB read cap -- a 44 MB MP4
#: measures about 12 s -- and the answer cannot change while the bytes and the
#: detectors do not, so every pass after the first is pure cost.
_SCAN_VERDICTS: "OrderedDict[Tuple[str, bytes, int, int], bool]" = OrderedDict()
_SCAN_VERDICTS_MAX = 256
_SCAN_VERDICTS_LOCK = threading.Lock()

#: Serializes the scans themselves. CPython's ``re`` holds the GIL for the whole of
#: a match call, so scans in several ``asyncio.to_thread`` workers gain no
#: parallelism: they pass the GIL between each other while the event loop waits
#: behind all of them, and the loop's worst gap grows with every pass in flight.
#: One at a time bounds it by the longest single pass. Measured over four outbox
#: MP4s of 24-44 MB: worst loop gap 18.7 s concurrent, 7.7 s serialized, both
#: done in about 38 s. Re-entrant because the binary scan's last leg IS the wide
#: scan, on the same thread. Never acquired while :data:`_SCAN_VERDICTS_LOCK` is held.
_SCAN_LOCK = threading.RLock()

#: True inside :func:`scan_verdicts_not_kept`: scans still read the kept verdicts
#: and still run in full, but store none.
_VERDICTS_NOT_KEPT: "contextvars.ContextVar[bool]" = contextvars.ContextVar(
    "scan_verdicts_not_kept", default=False
)


@contextlib.contextmanager
def scan_verdicts_not_kept() -> Iterator[None]:
    """Store no verdict of the content scans run in this block.

    For a caller that scans many one-off windows of one large buffer (the file
    diff's vet of a media side): each window is bytes no gate will scan again, so
    keeping its verdict would only evict the :data:`_SCAN_VERDICTS_MAX` verdicts
    other callers reuse. Nothing about the scan itself changes.
    """
    token = _VERDICTS_NOT_KEPT.set(True)
    try:
        yield
    finally:
        _VERDICTS_NOT_KEPT.reset(token)


def _scan_verdict(kind: str, raw: bytes, scan: "Callable[[bytes], bool]") -> bool:
    """``scan(raw)``, answered from :data:`_SCAN_VERDICTS` when it can be.

    A miss runs the scan under :data:`_SCAN_LOCK` and re-checks the cache once the
    lock is held, so concurrent callers holding the same bytes pay one scan between
    them. A verdict is stored only when nothing it depended on moved while it ran:
    neither the governance generation, nor the published redaction setting, nor this
    thread's :func:`_redact_degrades`, whose change means the bare baseline may have
    answered in the active context's place. An exception -- a :class:`PlatformCompositionError` on a host that could
    not compose -- propagates and stores nothing, so the scan still fails closed.

    ``hashlib`` releases the GIL while it digests a large buffer, so computing the
    key costs the event loop nothing even at the read cap.
    """
    from kiro_crew import redaction_seams

    generation = governance_generation()
    setting = redaction_seams.generation()
    # Content-addressed cache key, not a security digest: ``raw`` is hashed only to
    # recognize the same bytes again, never stored or compared as a credential, so
    # ``usedforsecurity=False`` states that intent and the strength of the hash
    # guards nothing here -- a collision would at worst reuse a verdict, which the
    # generation and degrade guards already retire. CodeQL's ``py/weak-sensitive-
    # data-hashing`` flow heuristic flags the sink because a scanned buffer can
    # carry credential bytes (that is what these functions exist to FIND); the same
    # false-positive class is suppressed the repo-standard ``lgtm`` way elsewhere.
    digest = hashlib.sha256(  # noqa: S324 -- content key, not a security digest
        raw, usedforsecurity=False
    ).digest()  # lgtm[py/weak-sensitive-data-hashing]
    key = (kind, digest, generation, setting)
    with _SCAN_VERDICTS_LOCK:
        cached = _SCAN_VERDICTS.get(key)
        if cached is not None:
            _SCAN_VERDICTS.move_to_end(key)
            return cached
    with _SCAN_LOCK:
        with _SCAN_VERDICTS_LOCK:
            cached = _SCAN_VERDICTS.get(key)
        if cached is not None:
            return cached
        degrades = _redact_degrades()
        # A safety decision: it scans in full whatever the owner's redaction setting,
        # so a verdict reached inside an output seam opened while redaction is off is
        # the verdict every other gate reads from this cache.
        from kiro_crew.security.redaction_switch import always_scan

        with always_scan():
            verdict = scan(raw)
        if (
            not _VERDICTS_NOT_KEPT.get()
            and _redact_degrades() == degrades
            and governance_generation() == generation
            and redaction_seams.generation() == setting
        ):
            with _SCAN_VERDICTS_LOCK:
                _SCAN_VERDICTS[key] = verdict
                while len(_SCAN_VERDICTS) > _SCAN_VERDICTS_MAX:
                    _SCAN_VERDICTS.popitem(last=False)
    return verdict


_Scan = Callable[[bytes], bool]


def _kept_and_serialized(kind: str) -> "Callable[[_Scan], _Scan]":
    """Route a content scan through :func:`_scan_verdict` under the name *kind*.

    A decorator rather than a wrapper call inside each scan, so the scan's own body
    -- the ``latin-1`` decode and the detector call that make it THE shared egress
    scan -- stays in the one function every gate imports.
    """

    def decorate(scan: _Scan) -> _Scan:
        @functools.wraps(scan)
        def scan_once(raw: bytes) -> bool:
            return _scan_verdict(kind, raw, scan)

        return scan_once

    return decorate


@_kept_and_serialized("wide")
def wide_content_is_flagged(raw: bytes) -> bool:
    """Whether *raw* carries credential material written at UTF-16/UTF-32 spacing.

    Every file-delivery gate runs this over every buffer it decides on, and it is
    deliberately behind neither a UTF-8 decode failure nor a MIME check. Both
    conditions are unsound gates for it: NUL-interleaved ASCII is itself valid
    UTF-8, so a buffer holding ``K\\x00E\\x00Y`` decodes cleanly and takes the
    text branch, where the detectors match contiguous ASCII and so match nothing;
    and a file needs no media extension to hold wide text, so a MIME allow-list
    does not bound which buffers can carry it.

    Cheap on a buffer that holds no wide text: :data:`_WIDE_PROJECTIONS` searches
    for a RUN of printable ASCII at each encoding's spacing, and with no run found
    this returns before any detector runs. Ordinary text and ordinary media both
    take that path. Searching for runs rather than striding the whole buffer is
    also what keeps the detectors from being handed a second stream of
    high-entropy bytes, which would widen the false-positive surface.

    What reaches this leg is wide-encoded TEXT -- an ID3v2 UTF-16 title, a UTF-16BE
    PDF string -- and a credential is exactly what this leg exists to find in it.

    Synchronous, like :func:`binary_content_is_flagged`: an async gate calls it
    through ``asyncio.to_thread`` rather than on the event loop, and the verdict is
    serialized and kept the same way (:func:`_scan_verdict`).
    """
    lifted = [
        match.group()[offset::stride]
        for pattern, offset, stride in _WIDE_PROJECTIONS
        for match in pattern.finditer(raw)
    ]
    if not lifted:
        return False
    wide = b"\n".join(lifted).decode("latin-1")
    from kiro_crew.security import refuses

    return refuses(wide, redact_via_context)


@_kept_and_serialized("binary")
def binary_content_is_flagged(raw: bytes) -> bool:
    """Whether non-UTF-8 *raw* carries credential material the scanner finds.

    The ONE binary-content scan for every file-delivery gate. A credential can
    sit inside an allow-listed media type -- base64 key material in a PDF, an
    exported token in image metadata -- and a UTF-8 decode raises before the text
    pass ever runs, so those bytes need a pass of their own. ``latin-1`` is the
    decode used because it is total: every byte maps to a code point, so no input
    can escape the scan by failing to decode.

    Totality is not enough on its own, because a single-byte projection reads a
    wide-encoded credential as characters separated by NUL and matches nothing.
    :func:`wide_content_is_flagged` covers that, and every gate calls it on its
    text branch too: a buffer whose bytes ARE valid UTF-8 never reaches here, and
    NUL-interleaved ASCII is valid UTF-8, so the wide pass cannot live behind this
    function's decode-failure entry condition alone.

    Latin-1 also splits a UTF-8 multi-byte space after ``Bearer``, so the
    ``errors="replace"`` UTF-8 projection is joined on and scanned in the same
    pass, mask and all.

    Four gates guard the ``file_send`` delivery path -- the MCP tool before any
    byte is copied, ``POST /api/outbox/notify``, ``GET /api/outbox/{filename}``,
    and the ``_gate_upload_file`` shared by the Slack and channel upload legs. The
    owner gets their own file unscanned; a non-owner outbox download and the upload
    legs scan, and they must agree on what counts as flagged content, or one
    file's verdict splits across two delivery legs. Agreement is why
    this lives here as one function rather than as the same three lines written
    out four times.

    Routed through :func:`redact_via_context`, so a loaded companion's extra
    credential regexes apply here exactly as they do on the text path. What a
    gate DOES with a positive answer is the gate's own decision, and differs:
    the owner-facing three honour the owner's recorded grant, the upload legs
    refuse unconditionally.

    Synchronous, and deliberately: the scan is CPU work over up to the 50 MB read
    cap, so an async gate must call it through ``asyncio.to_thread`` rather than
    on the event loop. A worker thread keeps the call off the loop's thread but not
    off the GIL, which the regex engine holds for a whole match call; that is why
    scans run one at a time and a verdict is kept (:func:`_scan_verdict`).
    """
    text = raw.decode("latin-1") + "\n" + raw.decode("utf-8", errors="replace")
    from kiro_crew.security import refuses

    if refuses(text, redact_via_context):
        return True
    return wide_content_is_flagged(raw)


def redact_owner_view_via_context(text: str) -> str:
    """:func:`redact_via_context` for the DASHBOARD OWNER'S own view with the switch OFF.

    Runs the same context-aware redaction -- a loaded companion's exfiltration
    carve-outs and extra patterns apply -- inside a ``redaction_switch.owner_view``
    scope, so the CORE credential pass stands down while everything else in the
    chain is unchanged. The caller has already established both facts that
    justify the scope (owner requester, switch read OFF the event loop and found
    disabled -- ``handlers/files.py`` ``_owner_view_bypasses_credential_pass``);
    when either is missing it calls :func:`redact_via_context` or ``redact``
    instead, so there is no ``bypass`` flag to thread. Use it at the file
    viewer's two handlers only; every other egress never consults the switch.
    """
    from kiro_crew.security.redaction_switch import owner_view

    with owner_view():
        return redact_via_context(text)


#: Substituted for a log line's text when redaction could not be composed. Names
#: the cause, because on the host where this fires the operator's real problem is
#: the failed companion composition, not the missing line.
LOG_WITHHELD_PLACEHOLDER = "<withheld: redaction unavailable>"


def redact_log_via_context(text: str) -> str:
    """Context-aware redaction for an operational LOG line, which must not raise.

    Same redaction as :func:`redact_via_context` -- so a loaded companion's extra
    credential/cookie regexes apply instead of the OSS baseline -- but it never
    propagates :class:`PlatformCompositionError` to the caller.

    Why a log site needs its own spelling. ``redact_via_context`` re-raises that
    error deliberately: for an EGRESS sink, refusing to send is both safe and the
    whole point. A gate-side log line is not an egress boundary, and there the
    same raise buys nothing while costing availability -- several of these sites
    log from a path whose failure is worse than a missing line (a background
    drain, a boot-time install step, an audit write).

    The two no-companion states are NOT the same, and conflating them is what
    makes this helper subtle:

    * **A context is installed but its policy could not be composed.** The host
      is known to be non-standalone and its companion genuinely failed, so the
      baseline would be a real downgrade -- exactly what
      ``redact_via_context``'s fail-closed contract exists to forbid. The line's
      TEXT is withheld (:data:`LOG_WITHHELD_PLACEHOLDER`): strictly safer than
      either raising or downgrading, and the caller's own log call still records
      that a line arrived and why its content is absent.
    * **No context is installed at all.** Nothing here evidences a companion,
      the full OSS pass still runs, and this is byte-for-byte what the site did
      before it adopted this helper -- so withholding would DESTROY diagnostics
      to protect against a companion that may not exist. Baseline it is. A
      process that deliberately does not compose (``mcp_gateway.gatewayd`` is
      one: see ``mcp_gateway/app_call.py``, "this daemon is not the composition
      process") therefore keeps its logs, and closing that residual properly
      means handing such a process a composed context -- a separate change, and
      the same remedy that module already names for the security ceiling.

    Transient (non-composition) adapter errors degrade to baseline, inherited
    from ``redact_via_context``, so a merely flaky companion does not blank the
    logs either.

    Costs NO I/O per call. ``installed_context()`` is a bare attribute read, and
    it is the right primitive here for the reason its own contract gives -- the
    no-context answer is the SAME as the default-context answer, since
    ``DefaultCredentialPolicy.redact`` delegates to ``security.redact``, so
    resolving one would be pure cost. That matters because
    ``current_context()`` never memoizes its fail-closed verdict on a
    non-standalone profile, so a per-line caller reaching it would re-pay a
    config load and an entry-point discovery for every line on the event loop
    (``docs/system-specs/modules/platform-context.md`` calls this out). Once a
    context IS installed the delegation below is also just an attribute read, so
    no path resolves.

    Callers keep their own truncation, and must apply it AFTER this returns:
    slicing a redacted string is what keeps a credential from surviving as an
    unmatchable fragment.
    """
    # Not an output seam, whatever the owner's redaction setting says. Callers clip the
    # result (``redact_log_via_context(text)[:120]``) and the clip then goes to sinks
    # that stay redacted (the dashboard's live log stream, the SEL). A credential
    # pass that stood down here would let the clip cut a raw value into a fragment no
    # later pass can match, so the redact-before-clip rule above holds with the
    # switch off too. The switch covers the log record filter alone
    # (``log_redaction.SecretRedactionFilter``).
    from kiro_crew.security.redaction_switch import always_scan

    with always_scan():
        if installed_context() is None:
            from kiro_crew.security import redact as _security_redact

            return _security_redact(text)
        try:
            return redact_via_context(text)
        except PlatformCompositionError:
            return LOG_WITHHELD_PLACEHOLDER
