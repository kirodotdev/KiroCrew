"""Sections for the external processes, hosts and sources Kiro Crew reaches.

Owns the DTOs and defaults for ``mcp`` and ``mcp_gateway`` (including the MCP stub
roster readers the gateway seed shares), ``instances``, ``tunnel``, ``publish``,
``aws``, the external app ``registries`` and the per-app user settings ``apps``. The
instance bounds come from ``instances.constants``. ``config.sections`` re-exports
every name; this module never imports it, the loader, schema or validation.

``ComputerUseConfig`` is defined in ``config.sections_computer_use``. It is imported
here so ``config.integration_sections.ComputerUseConfig`` stays the same class for
any caller that imports it by this path.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kiro_crew.config.fields import _meta, _safe_bool, _safe_dict, _safe_list, field_default
from kiro_crew.config.sections_computer_use import ComputerUseConfig  # noqa: F401
from kiro_crew.config.sections_mcp_events import McpEventSubscriptionsConfig
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.instances.constants import CONNECT_TIMEOUT_CEILING_SECS as _CONNECT_TIMEOUT_CEILING
from kiro_crew.instances.constants import DEFAULT_MAX_RECOVERY_ATTEMPTS as _DEFAULT_MAX_RECOVERY
from kiro_crew.instances.constants import DEFAULT_PROBE_FAILURE_THRESHOLD as _DEFAULT_PROBE_FAILS
from kiro_crew.instances.constants import DEFAULT_RECOVER_BACKOFF_MAX_SECS as _DEFAULT_BACKOFF_MAX
from kiro_crew.instances.constants import DEFAULT_SSH_COMPRESSION as _DEFAULT_SSH_COMPRESSION
from kiro_crew.instances.constants import DEFAULT_TUNNEL_BASE_PORT as _DEFAULT_TUNNEL_BASE_PORT
from kiro_crew.instances.constants import DEFAULT_WARM_SET_CAP as _DEFAULT_WARM_SET_CAP
from kiro_crew.instances.constants import MAX_RECOVERY_ATTEMPTS_CEILING as _MAX_RECOVERY_CEILING
from kiro_crew.instances.constants import MINT_TIMEOUT_CEILING_SECS as _MINT_TIMEOUT_CEILING
from kiro_crew.instances.constants import MINT_TIMEOUT_FLOOR_SECS as _MINT_TIMEOUT_FLOOR
from kiro_crew.instances.constants import (
    RECOVER_BACKOFF_MAX_CEILING_SECS as _RECOVER_BACKOFF_CEILING,
)
from kiro_crew.instances.constants import WARM_SET_CAP_AUTO as _WARM_SET_CAP_AUTO
from kiro_crew.remote_control.defaults import REMOTE_CONTROL_ON_BY_DEFAULT


def _resolve_stub_roster(mcp_gateway_data: dict) -> list[str]:
    """The stub set as CONFIGURED, before the operator's own deviations.

    This is the layer a distribution owns: an edition that wants its known
    servers stubbed out of the box ships them here, and keeps shipping them as
    the roster grows. Operator deviations live in ``stub_overrides`` and are
    applied over this by :func:`_resolve_stub_servers` — which is what lets the
    two move independently. Read this directly ONLY to answer "what does the
    roster say"; everything that wants the set actually in effect wants
    :func:`_resolve_stub_servers`.

    ``poolable_servers`` is the deprecated spelling and is consulted ONLY when
    ``stub_servers`` is absent from the file. Key presence, not truthiness, is
    the test: an operator who wrote ``stub_servers: []`` chose to stub nothing,
    and silently falling back to a stale ``poolable_servers`` would re-stub
    servers they had just cleared.

    The migration reproduces the stub set the operator was ALREADY RUNNING, which
    is why it is also conditional on ``enabled``. Before the stub became its own
    per-server decision, the broker was gated on ``enabled`` alone, so a config
    with ``enabled: false`` produced no broker, no overlay and no stub no matter
    what ``poolable_servers`` held. Migrating that list unconditionally would
    hand such an install a daemon and a stub process per server on upgrade —
    inventing the very topology change this design exists to make optional. An
    operator whose gateway was off keeps nothing running and opts in per server.
    """
    if "stub_servers" in mcp_gateway_data:
        source = mcp_gateway_data.get("stub_servers")
    elif _safe_bool(mcp_gateway_data.get("enabled", False), False):
        source = mcp_gateway_data.get("poolable_servers")
    else:
        source = None
    return [s for s in _safe_list(source) if isinstance(s, str) and s]


def _resolve_stub_overrides(mcp_gateway_data: dict) -> dict[str, bool]:
    """The operator's per-server stub DECISIONS — what they changed, not the result.

    Sparse by construction, and that is the whole point. A flat resulting list
    can only be REPLACED: an operator who unstubs one server out of a shipped
    roster would have to restate the survivors, and that restated list then
    shadows the roster permanently — the next name the distribution adds never
    reaches them, because their file already answers the question. Recording the
    DECISION instead leaves every server they did not speak about following the
    roster.

    Absent means "no opinion", which is why a key whose value equals the roster's
    answer is pruned on write rather than stored: an override that agrees with
    its base is indistinguishable from silence in effect, but not in future —
    stored, it would freeze that server against a later roster change, which is
    the shadowing this map exists to avoid.

    Non-bool values are dropped rather than coerced. A truthy string here would
    be an operator's typo, and guessing which way they meant it is worse than
    leaving that server on the roster's answer.
    """
    raw = _safe_dict(
        mcp_gateway_data.get("stub_overrides", field_default(McpGatewayConfig, "stub_overrides"))
    )
    return {
        name: value
        for name, value in raw.items()
        if isinstance(name, str) and name and isinstance(value, bool)
    }


#: The managed server whose stub decision the followers below inherit.
MANAGED_STUB_LEADER = "kirocrew-core"

#: Kiro Crew's own managed servers that are stubbed whenever
#: :data:`MANAGED_STUB_LEADER` is, unless an operator override says otherwise.
#:
#: Each one is launched from Kiro Crew's own install (so its launch needs no
#: operator approval, see ``rewriter._is_managed_launch``), is handed the
#: per-session token by gatewayd (``daemon.control_plane.CONTROL_PLANE_BACKENDS``)
#: and advertises ``kirocrew.caller-identity``, refusing a caller the gateway
#: cannot name. That is the same footing ``kirocrew-core`` stands on, so an
#: install that stubs it has already accepted everything sharing these costs.
#: Leaving them out cost a full Python process per session for each one a spec
#: declares (``kirocrew-guide`` is in every default spec).
#:
#: Being in the stub set mounts nothing: the rewriter wraps only servers a spec
#: already declares, so an opt-in server still reaches only the agents granted it.
#:
#: This is ``mcp_discovery._MANAGED_SERVERS_CALLER_AWARE`` minus the leader,
#: ``kirocrew-computer`` and ``kirocrew-secrets``. It is spelled out rather than
#: derived because this module may import only ``config.fields`` (the config
#: boundary contract) and ``mcp_discovery`` pulls in aiohttp and the probe
#: executor. A ratchet test pins the equality, so a new caller-aware server fails
#: it until it is placed here or in the test's exclusions with a reason.
#:
#: ``kirocrew-cron`` keeps nothing per session in its process: every tool takes
#: the caller from the injected block (``mcp_core_parts.identity``), the delivery
#: channel too (gatewayd exports no ``KIROCREW_CHANNEL_ID`` to a pooled backend),
#: and the job store is opened per call. Each KAS sub-agent otherwise started its
#: own ``kirocrew mcp-cron``.
#:
#: ``kirocrew-computer`` drives the desktop and pools only behind a
#: per-connection tenant nonce (``mcp_caller.POOLING_REQUIRES_TENANT_NONCE``), so
#: it stays an explicit choice. ``kirocrew-secrets`` is an opt-in,
#: credential-bearing egress server this layer was not measured on, and stays one
#: operator toggle away like any other server.
MANAGED_STUB_FOLLOWERS: tuple[str, ...] = (
    "kirocrew-cron",
    "kirocrew-guide",
    "kirocrew-mate",
    "kirocrew-panel",
    "kirocrew-dashboard",
    "kirocrew-work",
    "kirocrew-crew-log",
    "kirocrew-debug",
)


def _resolve_stub_base(mcp_gateway_data: dict, **fabric: object) -> list[str]:
    """The roster plus the managed servers that follow the control plane.

    This is the answer an operator who has said nothing about a server gets: the
    layer :func:`_resolve_stub_overrides` deviates FROM. It differs from
    :func:`_resolve_stub_roster` only by :data:`MANAGED_STUB_FOLLOWERS`, appended
    when the leader is stubbed by the roster or by an override. Writers persist the
    roster, never this. The seed asks this whether a name is already stubbed. The
    dashboard writer never prunes a follower decision at all (see
    ``_record_stub_decisions``), because this base moves with the leader.
    *fabric*: ``stub_base_on``'s keywords, read only with the Runtime Fabric on.
    """
    if runtime_fabric_on(fabric.get("document")):
        from kiro_crew.config.integration_sections_fabric import stub_base_on  # noqa: PLC0415

        return stub_base_on(mcp_gateway_data, **fabric)
    roster = _resolve_stub_roster(mcp_gateway_data)
    overrides = _resolve_stub_overrides(mcp_gateway_data)
    if not overrides.get(MANAGED_STUB_LEADER, MANAGED_STUB_LEADER in roster):
        return roster
    present = set(roster)
    return roster + [name for name in MANAGED_STUB_FOLLOWERS if name not in present]


def _resolve_stub_servers(mcp_gateway_data: dict, **fabric: object) -> list[str]:
    """Which MCP servers are given a stub, roster and operator decisions together.

    The set in EFFECT: :func:`_resolve_stub_base` supplies the configured base
    (the roster, plus :data:`MANAGED_STUB_FOLLOWERS` when the leader is
    stubbed) and :func:`_resolve_stub_overrides` the operator's deviations from it, so a
    distribution can grow the roster without overwriting a choice the operator
    made, and the operator can turn any single server off without pinning
    themselves to today's roster.

    Roster order is preserved (the resolver has always handed back what the file
    held, duplicates included, and ``_freeze_stub_servers`` is what normalizes on
    write); servers added by an override are appended in sorted order, because
    they have no position in the file to preserve. A server ``mcp_gateway.cwd_use``
    answers ``uses_cwd`` is dropped last, whatever put it in.
    """
    roster = _resolve_stub_base(mcp_gateway_data, **fabric)
    overrides = _resolve_stub_overrides(mcp_gateway_data)
    if overrides:
        resolved = [name for name in roster if overrides.get(name, True)]
        already = set(resolved)
        resolved.extend(
            name for name, on in sorted(overrides.items()) if on and name not in already
        )
    else:
        resolved = roster
    # A server the operator kept one per chat is never routed: a
    # routed backend runs in one fixed directory, so it would act on the wrong one.
    cwd_use = _resolve_cwd_use(mcp_gateway_data)
    return [name for name in resolved if cwd_use.get(name) != _CWD_USES]


#: ``mcp_gateway.cwd_use`` values: the operator's answer to "share this server
#: across chats?". ``uses_cwd`` keeps one per chat because the server reads the
#: folder it starts in; ``not_used`` shares it. Absent means unanswered.
_CWD_USES = "uses_cwd"
_CWD_NOT_USED = "not_used"
_CWD_ANSWERS = frozenset({_CWD_USES, _CWD_NOT_USED})


def _resolve_cwd_use(mcp_gateway_data: dict) -> dict[str, str]:
    """The operator's per-server working-directory answers, unknown values dropped.

    A dropped value reads as unanswered, which never routes a server that is not
    routed already (the dashboard asks before routing), so a typo cannot share a
    server the operator did not clear.
    """
    raw = _safe_dict(mcp_gateway_data.get("cwd_use", {}))
    return {
        name: value
        for name, value in raw.items()
        if isinstance(name, str) and name and isinstance(value, str) and value in _CWD_ANSWERS
    }


def _resolve_cwd_use_launch(mcp_gateway_data: dict) -> dict[str, str]:
    """The launch each ``not_used`` answer was given for, non-string entries dropped.

    Value: the sorted, comma-joined command+args hashes of every definition under
    that name when the operator answered (``launch_approval.serialize_identities``).
    """
    raw = _safe_dict(mcp_gateway_data.get("cwd_use_launch", {}))
    return {
        name: value
        for name, value in raw.items()
        if isinstance(name, str) and name and isinstance(value, str) and value
    }


def effective_cwd_answer(
    answer: str | None, bound_launch: str | None, current_launch: str | None
) -> str | None:
    """The answer that holds for the launch a name declares now.

    A ``not_used`` answer belongs to the launch it was given for: when the name
    now declares a different launch, the answer reads as unanswered so the
    operator is asked again. An answer recorded before bindings existed
    (*bound_launch* ``None``), or a launch that cannot be read now
    (*current_launch* ``None``), keeps the answer as it is today.
    """
    if answer != _CWD_NOT_USED or bound_launch is None or current_launch is None:
        return answer
    return answer if bound_launch == current_launch else None


@dataclass
class PublishConfig:
    """Operator-facing controls for artifact publishing.

    Publishing an artifact to an external destination is provided by a
    ``publish_provider`` registered through the ``platform`` CPP seam
    (``PublishRegistry``). The public edition registers NO provider, so
    publishing is unavailable regardless of these settings; a companion edition
    registers a concrete destination.

    This ``allowed_destinations`` list is the STANDALONE operator's narrowing
    knob (default-open, mirroring ``SlackConfig.allowed_enterprise_ids``): empty
    means "allow every registered destination". It is enforced at the publish
    handler chokepoint IN ADDITION TO the governance ceiling
    (``capabilities.publish``) — like the Slack allowlist, config can only
    NARROW, never widen: a destination denied by the enterprise policy cannot be
    re-permitted here (the security policy is never merged from ``config.json``).
    """

    allowed_destinations: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Allowed Publish Destinations",
            "Publish-provider ids the operator permits (registry keys). "
            "Empty list allows all registered destinations (default-open). "
            "Cannot widen past the enterprise governance ceiling.",
            tags=["publish"],
        ),
    )
    #: Extra filesystem roots (beyond the user's home dir) that an artifact may
    #: be relocated to point at (the dashboard's
    #: ``PATCH /api/artifacts/{slug}/relocate`` route). Relocate is confined to the user home by default so an agent cannot
    #: aim an artifact at ``/etc/passwd`` or another user's files and exfiltrate
    #: them via a later artifact GET; each entry here widens the allowed set to an
    #: additional absolute root (e.g. a shared project dir). Paths are expanded +
    #: realpath-resolved; a relocate target must resolve under the home dir OR one
    #: of these roots (AND still pass the sensitive-path denylist).
    relocate_roots: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Artifact Relocate Roots",
            "Extra absolute filesystem roots an artifact may be relocated into, "
            "beyond your home directory. Empty = home-only (the secure default). "
            "The sensitive-path denylist (~/.aws, ~/.ssh, ~/.kiro/crew, …) still "
            "applies inside every allowed root.",
            tags=["artifacts"],
        ),
    )


#: ``app_updates.mode`` values. ``off`` keeps the one bell note per new version
#: and ``on`` applies the update.
APP_UPDATE_MODES = ("off", "on")

#: ``apps.<name>.auto_update`` values: follow the global mode, always, never.
APP_AUTO_UPDATE_OVERRIDES = ("", "always", "never")


@dataclass
class AppSettingsConfig:
    """The user's own settings for one installed app, ``apps.<name>``."""

    model: str = field(
        default="",
        metadata=_meta(
            "Model",
            "Model this app's sessions and background agents start on when nothing "
            "more specific picks one. Empty inherits, so the app runs exactly as it "
            "would without this setting. A model picked for the session, the app's "
            "own pick (a Research campaign, the Spec Builder default), and a model "
            "pinned on the agent or crew all win over it; it wins over the global "
            "default. A model this account cannot run is withheld like any other "
            "pin.",
        ),
    )
    mute_sessions: bool = field(
        default=False,
        metadata=_meta(
            "Mute sessions this app opens",
            "Mute the chat sessions this app opens, as a session's own mute does: "
            "a finished turn plays no chime, shows no toast and marks nothing "
            "unread, and the notes those sessions post arrive silenced. A tool "
            "approval, a question for you and a failed turn still reach you. "
            "Your own sessions are unaffected.",
        ),
    )
    auto_update: str = field(
        default="",
        metadata=_meta(
            "Update automatically",
            "Overrides 'Update apps automatically' for this app. Empty follows the "
            "global setting, 'always' updates this app automatically whatever the "
            "global setting says, and 'never' keeps it at its installed version.",
            enum=list(APP_AUTO_UPDATE_OVERRIDES),
        ),
    )


@dataclass
class AppUpdatesConfig:
    """How installed apps are kept current, ``app_updates``."""

    mode: str = field(
        default="off",
        metadata=_meta(
            "Update apps automatically",
            "'off' tells you once when a new version of an installed app is "
            "published. 'on' checks every 6 hours and installs it once the app is "
            "idle, through the same steps as the Update button. An update that asks "
            "for new permissions always waits for you.",
            enum=list(APP_UPDATE_MODES),
        ),
    )


@dataclass
class TemplateSettingsConfig:
    """The user's own settings for one agent template, ``templates.<name>``."""

    model: str = field(
        default="",
        metadata=_meta(
            "Model",
            "Model every session on this agent template starts on, in place of the "
            "model the template's own file pins. Empty inherits that pin, so the "
            "template runs exactly as it would without this setting. A model picked "
            "for the session and a model pinned on a crew that uses the template "
            "win over it; it wins over the app and global defaults. Only the model "
            "is read: a crew sharing the template's name lends a template session "
            "nothing. A model this account cannot run is withheld like any other "
            "pin.",
        ),
    )


@dataclass
class ExternalRegistryConfig:
    """An external app registry source (org-owned repo with app.json files)."""

    name: str = field(
        default="",
        metadata=_meta("Name", "Human-readable registry name (e.g. 'identityservices')."),
    )
    repo: str = field(
        default="",
        metadata=_meta("Repo", "Git URL of the repo containing apps (https or ssh)."),
    )
    branch: str = field(
        default="main",
        metadata=_meta("Branch", "Git branch to read from."),
    )
    label: str = field(
        default="",
        metadata=_meta(
            "Label",
            "Display name shown instead of the registry id (e.g. 'Community apps' "
            "for the id 'community'). DISPLAY ONLY: the id in `name` stays the "
            "identity every cache path and every installed app's `_registry` tag "
            "is keyed by, so a label change never moves an app or re-fetches an "
            "index. Empty means the id is shown as-is. Setting it HERE has no "
            "effect, for the same reason `trust` does not: this file is "
            "agent-writable, so only a build-pinned row may claim one.",
        ),
    )
    review: str = field(
        default="",
        metadata=_meta(
            "Review",
            "How thoroughly the listings in this registry were reviewed before "
            "being published, which is what the UI tells the user. 'curated' "
            "means the owning team reviewed each listing; 'community' means "
            "contributors listed apps after a lighter review, so nothing here is "
            "vetted; empty (the default) makes no claim either way and renders "
            "exactly as it did before this field existed. It changes NO security "
            "posture: `trust` alone selects the credential posture for cloning, "
            "so a 'curated' registry at the untrusted index tier still clones "
            "credential-free. Setting it HERE has no effect (see `label`): only a "
            "build-pinned row may claim a tier.",
            enum=["", "curated", "community"],
        ),
    )
    trust: str = field(
        default="index",
        metadata=_meta(
            "Trust",
            "How much a registry's INDEX is trusted, which selects the credential "
            "posture for cloning the apps it lists. 'index' (the default) treats the "
            "index as untrusted content: every app it lists is cloned credential-free "
            "so a hostile entry cannot read a private sibling repo with this machine's "
            "git identity. 'owner' means the index is under change control the build "
            "owns, so its apps may clone with this machine's credentials. Setting it "
            "HERE has no effect: the row's own value is ignored, because this file is "
            "agent-writable and a tier read from it would not be your assertion. "
            "'owner' is honoured only for registries the build supplies, or for a "
            "row whose repository you granted in Settings > Security (stored in the "
            "keystone registry_trust.json). A value other than 'index' on a "
            "configured registry is read as 'index'.",
        ),
    )


@dataclass
class McpResourceSubscriptionsConfig:
    """``mcp_gateway.resource_subscriptions``: sessions holding MCP resource subscriptions.

    ``rfc-mcp-resource-subscriptions.md`` §4.6 and §4.8. ``enabled`` starts and
    stops the service on the broker that runs it, or with none for remote
    subscriptions alone (:mod:`kiro_crew.dashboard.mcp_subscription_switches`); a
    subscribe also reads it per call, so turning it off refuses the next one at once.
    A running service takes a new ``wake_window_secs`` and ``wakes_per_day`` in place.
    ``max_pinned_backends`` is read per call from the live snapshot.
    """

    enabled: bool = field(
        default=False,
        metadata=_meta(
            "Resource Subscriptions",
            "Let a session keep an MCP resource subscription after its kiro-cli "
            "exits. Kiro Crew then holds one gateway connection per session and "
            "server for it. Off, every subscribe is refused and the holders stop; "
            "stored subscriptions are kept and resumed when it is turned on again. "
            "Default False -- opt-in.",
        ),
    )
    event_service: bool = field(
        default=False,
        metadata=_meta(
            "Durable Resource Wakes",
            "Send resource wakes through the Event service into the chat's own "
            "durable inbox instead of straight into the chat, so a wake that is "
            "owed or waiting survives a gateway restart. Needs Resource "
            "Subscriptions on and the chat wake inbox (channel_servers.wakes) set. "
            "A wake keeps today's rights. A change restarts resource subscriptions "
            "alone. "
            "Default False -- opt-in.",
            component="mcp_subscriptions",
        ),
    )
    max_pinned_backends: int = field(
        default=16,
        metadata=_meta(
            "Pinned Backends Cap",
            "How many shared MCP backends resource subscriptions may keep "
            "resident at once. A held backend is never evicted, so without a cap "
            "holders could fill max_backends and refuse backends to sessions that "
            "hold no subscription. Counts backends, not sessions: sessions with "
            "one server configuration share one backend. A subscribe that would "
            "pin one more is refused with a reason. Default 16.",
        ),
    )
    wake_window_secs: float = field(
        default=60.0,
        metadata=_meta(
            "Wake Coalescing Window",
            "Seconds a subscription's updates are folded into one wake. 0 removes "
            "the coalescing delay; text past the per-wake size limit is still "
            "folded, with a dropped-text notice. At most 86400 (one day); a larger "
            "value is ignored. A window already open keeps its length. Default 60.",
        ),
    )
    wakes_per_day: int = field(
        default=48,
        metadata=_meta(
            "Wakes Per Day",
            "How many wakes one subscription may deliver per UTC day before it "
            "pauses until the next day. 0 means no daily limit. Default 48.",
        ),
    )
    remote_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Remote Server Subscriptions",
            "Also let a session subscribe on a remote (url) MCP server, not only on "
            "servers the gateway runs. Kiro Crew then holds one connection per "
            "server and sign-in, and presents, in this order, a bearer from this "
            "build's sign-in provider for that url, or one the server entry's own "
            "headersHelper prints (run in the sandbox stdio MCP servers run in; "
            "on POSIX hosts only, never on Windows), renewed when it expires; it "
            "never uses the chats' own sign-in. A server with neither is refused "
            "(not_signed_in). Needs Resource Subscriptions on; no stdio MCP server "
            "has to be routed through the gateway. "
            "A change restarts resource subscriptions alone; a subscribe "
            "made after turning it off "
            "is refused at once. Default False -- opt-in.",
            component="mcp_subscriptions",
        ),
    )


@dataclass
class McpGatewayConfig:
    """Sidecar MCP broker daemon — shares MCP backends across sessions."""

    enabled: bool = field(
        default=True,
        metadata=_meta(
            "Share MCP Backends",
            "Let sessions with an identical server configuration share one MCP "
            "server process instead of each getting its own. Off, every session "
            "gets its own backend — the same process topology as running without "
            "the broker. This switch does not start the broker: the broker starts "
            "iff some server is stubbed, and this chooses whether stubbed servers "
            "share one backend or get one per session; see "
            "docs/architecture/design-notes/mcp-stub-decoupling.md. "
            "Default True: on, every stdio server is stubbed and shared at "
            "gateway start unless you turned that server off.",
        ),
    )
    apps_enabled: bool = field(
        default=True,
        metadata=_meta(
            "MCP Apps (retired, opt-out still honoured)",
            "RETIRED GOING FORWARD, but a stored `false` KEEPS ITS OPT-OUT. Nothing "
            "writes this key any more and MCP Management does not surface it: MCP "
            "Apps capability follows whether a server gets a stub, because the stub "
            "is what carries the render and callback path, so a preference cannot "
            "grant it. It can still WITHHOLD it — a released version treated "
            "`false` here as a trustworthy opt-out, so an operator who turned MCP "
            "Apps off stays off (tightest-wins: it beats KIROCREW_MCP_APPS=1, and an "
            "unreadable config fails closed). Absent defaults True, so 'not "
            "configured' is not an opt-out. To GET server-authored UI, turn on the "
            "server's stub in MCP Management — and clear a stored `false` here if "
            "you have one. The only other MCP Apps preference is where it renders "
            "(dashboard.mcp_app_panel). "
            "See docs/architecture/design-notes/mcp-stub-decoupling.md.",
        ),
    )
    forward_declared_env: bool = field(
        default=True,
        metadata=_meta(
            "Forward Declared Env",
            "Apply a pooled server's declared env (mcpServers.<name>.env) to the "
            "shared backend. Only non-secret keys are forwarded — rotating-secret "
            "and credential-prefixed keys are never applied to a shared backend, "
            "and gatewayd re-hashes the sidecar at spawn and forwards nothing on "
            "mismatch, so every forwarded key is one all co-tenants of that "
            "backend declared identically. Turn it OFF to make an env-declaring "
            "server run unwrapped (no stub, no pooling) instead.",
            component="mcp_broker",
        ),
    )
    socket_path: str = field(
        default="",
        metadata=_meta(
            "Socket Path",
            "Local endpoint for the broker. Empty -> "
            "$KIROCREW_HOME/mcp-gateway/gateway.sock. A unix socket at this path "
            "on POSIX; on Windows the path is not created, it only derives the "
            "named-pipe name and locates the lock file beside it.",
            component="mcp_broker",
        ),
    )
    overlay_dir: str = field(
        default="",
        metadata=_meta(
            "Overlay Dir",
            "Directory of rewritten agent JSON. Broker stubs from these specs are "
            "injected into each kiro-cli session via ACP session/new. "
            "Empty -> $KIROCREW_HOME/mcp-gateway/agents.",
            component="mcp_broker",
        ),
    )
    idle_timeout_secs: int = field(
        default=300,
        metadata=_meta(
            "Idle Timeout",
            "Seconds a refcount=0 MCP backend is kept before drain. Sizes the "
            "daemon's idle sweeper at startup, so it rides the broker's command "
            "line and a change restarts the shared MCP servers.",
            component="mcp_broker",
        ),
    )
    resolve_once_refresh_hours: int = field(
        default=24,
        metadata=_meta(
            "Pre-resolve Refresh",
            "Hours before an UNPINNED npm-launcher MCP server (an npx spec at "
            "@latest, a range, or no version) is re-resolved from the registry. "
            "Pre-resolving lets a launch exec the installed tree directly, so "
            "session start does no dependency resolution and needs no network; "
            "this is how often that resolution is refreshed so such a spec still "
            "tracks upstream. A spec pinned to an exact version ignores this -- "
            "re-asking about an exact version cannot change the answer. 0 "
            "re-resolves on every prefetch pass; a server with no resolution yet "
            "simply launches the way it does today.",
        ),
    )
    max_backends: int = field(
        default=64,
        metadata=_meta(
            "Max Backends",
            "Max concurrent pooled MCP backends before the pool refuses a new one. "
            "The broker raises it to the number of stub_servers when that is higher, "
            "so every stubbed server can hold one backend; a lower value does not cap "
            "the pool below that. When nothing is idle, only each server's newest "
            "build counts: older builds still serving chats do not take its slot. "
            "Must be >= the number of distinct (agent x server) backends that can be "
            "live at once: each agent keeps its own backend per server, so N concurrent "
            "agents with ~S servers each need N*S slots. Bounded by design: idle "
            "backends drain after idle_timeout_secs, so steady-state RAM tracks real "
            "concurrency, not this ceiling.",
            component="mcp_broker",
        ),
    )
    spawn_concurrency_initial: int = field(
        default=4,
        metadata=_meta(
            "Spawn Concurrency",
            "How many MCP backend spawn+initialize windows the broker runs at once, "
            "across every server and session (pooled, private and respawned alike). "
            "Further spawns wait their turn in FIFO order and the waiting stub is "
            "kept informed, so a burst of new sessions cold-starts its servers a few "
            "at a time instead of forking hundreds of processes against one disk. "
            "This is the starting value the adaptive controller moves between "
            "spawn_concurrency_min and spawn_concurrency_max. Distinct from "
            "max_backends, which bounds how many backends stay RESIDENT.",
            component="mcp_broker",
        ),
    )
    spawn_concurrency_min: int = field(
        default=1,
        metadata=_meta(
            "Spawn Concurrency Floor",
            "Lowest value the adaptive controller may cut spawn concurrency to "
            "under host pressure. At least 1: something always makes progress.",
            component="mcp_broker",
        ),
    )
    spawn_concurrency_max: int = field(
        default=8,
        metadata=_meta(
            "Spawn Concurrency Ceiling",
            "Highest value the adaptive controller may raise spawn concurrency to "
            "when spawns keep succeeding without pressure. The broker uses the "
            "subagent ceiling instead (agent.max_subagents, or "
            "agent.subagent_auto_max when that is 0) when it is higher, so a "
            "fan-out the subagent cap admits is not queued behind backend "
            "initializations.",
            component="mcp_broker",
        ),
    )
    spawn_queue_wait_secs: int = field(
        default=600,
        metadata=_meta(
            "Spawn Queue Wait",
            "Longest a session's stub is held in the broker's spawn queue before it "
            "is refused for capacity. The default matches the stub's own reconnect "
            "budget (a constant, mcp_gateway/stub.py _RECONNECT_TOTAL_BUDGET_SECS): "
            "for that long kiro-cli's transport stays open and the server's tools "
            "stay listed. This is a ceiling on the wait, never the wait itself -- "
            "the daemon waits the smaller of this and the budget the stub asked "
            "for, less a margin, so the refusal always reaches a stub that is still "
            "listening. Raising this above 600 therefore buys a queued stub no "
            "extra wait, because what the stub asked for caps it first; raise that "
            "constant to wait longer. A spent wait is reported to the session as a "
            "typed error naming the class and a retry hint, never as a crashed "
            "server.",
            component="mcp_broker",
        ),
    )
    initialize_timeout_secs: int = field(
        default=10,
        metadata=_meta(
            "Initialize Timeout",
            "Seconds a freshly spawned backend has to answer its first MCP "
            "initialize once the session sends it. A backend that stays silent is "
            "failed and reaped so its slot frees; the broker waits at most 30 "
            "seconds of it on the spawn permit, and a backend whose handshake "
            "fails keeps the permit up to 30 more while it exits. Raise it for servers whose "
            "startup is legitimately slow (large runtimes, remote resolution). "
            "The effective deadline is floored at 90 seconds (a cold-start "
            "floor, the time a chat waits for a starting server): a configured "
            "value below it is lifted, a value above it is used as is.",
            component="mcp_broker",
        ),
    )
    host_budget_max_procs: int = field(
        default=0,
        metadata=_meta(
            "Host Budget: Processes",
            "Ceiling on MCP backend processes the broker is answerable for on this "
            "host -- pooled, private and the per-session exec a stub runs when the "
            "broker cannot serve it, charged identically. 0 (default) derives it "
            "from this machine's memory (total RAM, or a container's memory limit "
            "when lower) at about 150 MB per backend, never below max_backends.",
            component="mcp_broker",
        ),
    )
    host_budget_max_rss_mb: int = field(
        default=0,
        metadata=_meta(
            "Host Budget: Memory (MiB)",
            "Ceiling on the summed per-backend memory estimate the broker admits. "
            "0 (default) leaves memory to the process ceiling above.",
            component="mcp_broker",
        ),
    )
    host_budget_max_fds: int = field(
        default=0,
        metadata=_meta(
            "Host Budget: Descriptors",
            "Ceiling on the file descriptors the broker itself holds for backends "
            "(three pipes each). 0 (default) derives it from the broker's own "
            "open-file limit, leaving room for stub connections.",
            component="mcp_broker",
        ),
    )
    stub_servers: list[str] = field(
        # Asked at each construction: empty with the Runtime Fabric off, as on main.
        default_factory=lambda: _resolve_stub_servers({}),
        metadata=_meta(
            "Routed Servers",
            "MCP server names given a stub. The stub interposes a "
            "stub, which is what makes server-authored UI (MCP Apps) and backend "
            "sharing possible for that server — so it is the one per-server "
            "decision. Empty by default: an unstubbed server is launched by the "
            "session itself, the same process topology as running without the "
            "broker, and an empty list means no broker runs at all. Whether "
            "stubbed servers SHARE one backend is the separate global switch "
            "(mcp_gateway.enabled). Managed from MCP Management.",
            component="mcp_broker",
        ),
    )
    poolable_servers: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Poolable Servers (deprecated)",
            "DEPRECATED alias for stub_servers. Read only when stub_servers "
            "is absent AND mcp_gateway.enabled is true, so a config written before the stub became the per-server "
            "decision keeps working: a server that was pooled already had a stub, "
            "so migrating it to the stub set preserves its behaviour. There is no "
            "per-server sharing switch any more — sharing is global over the "
            "stub set.",
            component="mcp_broker",
        ),
    )
    stub_overrides: dict[str, bool] = field(
        default_factory=dict,
        metadata=_meta(
            "Stub Overrides",
            "Per-server deviations from stub_servers: a name mapped to true is "
            "stubbed even when the roster omits it, false leaves it direct even "
            "when the roster carries it. Holds what you CHANGED, not the result, "
            "so a name you never touched keeps following the roster — which is "
            "what lets an edition that ships its own stub_servers grow that list "
            "without overwriting your choices, and lets you turn one server off "
            "without pinning yourself to today's roster. Written by MCP "
            "Management when a toggle disagrees with the roster, and dropped "
            "again when you toggle it back to agree. Empty by default.",
            component="mcp_broker",
        ),
    )
    cwd_use: dict[str, str] = field(
        default_factory=dict,
        metadata=_meta(
            "Working Folder Answers",
            "Per server, whether it reads the folder it starts in: uses_cwd (it "
            "does, so each chat launches its own) or not_used (it can start in one "
            "folder for all chats). "
            "A routed server runs in one fixed folder outside the project, shared "
            "by every chat, so MCP Management routes a server only after it is "
            "answered not_used, and a server answered uses_cwd is never routed. "
            "Kiro Crew's own servers, and those the edition lists, are not asked: "
            "they never read the folder. A server seen asking a chat for its roots "
            "keeps one copy per chat and is not asked, unless it is answered "
            "not_used, uses a secret:// reference, or the edition lists it; "
            "then the usual rules apply. "
            "A server missing here is unanswered. Written by MCP Management.",
            component="mcp_broker",
        ),
    )
    cwd_use_launch: dict[str, str] = field(
        default_factory=dict,
        metadata=_meta(
            "Working Folder Answer Launches",
            "Per server, the launch (command and arguments, hashed) a not_used "
            "answer in cwd_use was given for. When the server is later declared "
            "with a different command or arguments, MCP Management asks the "
            "working-folder question again before routing it. An answer with no "
            "entry here keeps working as given. Written by MCP Management.",
            component="mcp_broker",
        ),
    )
    #: The roster EXACTLY as the file states it, carried so a full-file rewrite
    #: can put it back.
    #:
    #: :attr:`stub_servers` above holds the EFFECTIVE set, because that is what all
    #: seven of its consumers want (routing, the page's rows, ``stub_count``, the
    #: doctor). But ``save()`` round-trips this dataclass through ``asdict``, so a
    #: field whose value differs from the file's is a landmine: emitting the
    #: effective set would rewrite ``stub_servers`` without the servers the operator
    #: opted out of, turning a reversible deviation into a permanent deletion from a
    #: layer that is not ours to edit -- and it would happen on any unrelated
    #: ``save()``. Carrying the roster lets :meth:`KiroCrewConfig.to_dict` emit the
    #: file's own value instead.
    #:
    #: Excluded from serialization (``repr=False``, popped by ``to_dict``) -- it is
    #: not a config key and must never be written back as one. The leading
    #: underscore keeps it out of the config schema/baseline machinery, which skips
    #: private fields (same convention as ``_degraded_sections``); consumers read
    #: the :attr:`stub_roster` property.
    _stub_roster: list[str] = field(
        default_factory=list,
        repr=False,
        compare=False,
    )

    @property
    def stub_roster(self) -> list[str]:
        """The stub roster as configured, before operator deviations."""
        return self._stub_roster

    pool_identity_env: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Pool Identity Env Keys",
            "Env variable NAMES whose value is part of a shared backend's "
            "identity. Names listed here are folded into the backend's env hash "
            "even when they look like a rotating secret (AWS_SECRET*, "
            "AWS_SESSION*, OAUTH*), which is what makes them safe to apply to a "
            "shared backend: two sessions declaring different values get "
            "different backends instead of colliding onto one. Use it to let a "
            "server that authenticates from such a variable be shared at all — "
            "by default it declares one, so nothing is forwarded and the server "
            "runs unwrapped. The cost is the reason the exclusion exists: "
            "rotating a named value re-partitions that server's pool, so the "
            "next session cold-starts a backend. Exact names, not prefixes. "
            "Names the daemon's own credential scrub removes (AWS_ACCESS*, "
            "AWS_SECRET*, AWS_SESSION*, SSH_AUTH_SOCK*, GNUPGHOME*, "
            "GIT_ASKPASS*) are ignored here — that scrub is a separate, broader "
            "guard this setting does not lift. Empty by default.",
            component="mcp_broker",
        ),
    )
    prewarm_count: int = field(
        default=0,
        metadata=_meta(
            "Prewarm Count",
            "Number of MCP backends, by hottest observed pool key (agent x server), "
            "to spawn at gateway startup, before the first session connects. "
            "Removes the cold-start latency on the first new-chat after a "
            "gateway restart or after all backends have idled out — the steady "
            "state already reuses warm backends within the idle timeout. The "
            "hot set is learned from prior registers and persisted beside the "
            "socket. A pool key has no channel dimension, so a prewarmed backend "
            "is reused by every later matching new-chat on any channel. 0 (default) "
            "disables prewarming — no hot-key file is read or written.",
            component="mcp_broker",
        ),
    )
    keep_alive_servers: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Keep-Alive Servers",
            "MCP server names whose shared backend is kept for the whole gateway "
            "run instead of being drained after idle_timeout_secs. For a server "
            "that keeps its sign-in only in memory, this makes it sign in once per "
            "run instead of again after each idle drain. Applies only to a server "
            "that is stubbed (stub_servers) and shared (enabled); a server not "
            "named here keeps the idle drain, except an enabled app's server, which "
            "every chat mounts and is kept without being named. After the server is "
            "upgraded, only the build a chat reached last is kept; its older builds "
            "drain after idle_timeout_secs. The max_backends cap and a "
            "credential-file change can still restart it. Empty by default.",
            component="mcp_broker",
        ),
    )
    read_buffer_limit_bytes: int = field(
        default=64 * 1024 * 1024,
        metadata=_meta(
            "Read Buffer Limit",
            "Maximum bytes for a single MCP response line before asyncio drops it. "
            "Default 64 MiB. Responses exceeding this are fast-failed with -32000. "
            "Env override: KIROCREW_MCP_READ_LIMIT.",
            component="mcp_broker",
        ),
    )
    response_spill_threshold_bytes: int = field(
        default=256 * 1024,
        metadata=_meta(
            "Response Spill Threshold",
            "Tool-call responses larger than this (bytes) have their text content "
            "written to $KIROCREW_HOME/mcp_spill/ and truncated inline to 16 KiB + "
            "a file path marker. Default 256 KiB. Set 0 to disable spilling. "
            "Env override: KIROCREW_MCP_SPILL_THRESHOLD. Read by the MCP broker "
            "when it starts, like every other field of this section.",
            component="mcp_broker",
        ),
    )
    resource_subscriptions: McpResourceSubscriptionsConfig = field(
        default_factory=McpResourceSubscriptionsConfig,
        metadata=_meta(
            "Resource Subscriptions",
            "MCP resource subscriptions a session keeps after its kiro-cli exits.",
        ),
    )
    event_subscriptions: McpEventSubscriptionsConfig = field(
        default_factory=McpEventSubscriptionsConfig,
        metadata=_meta(
            "Event Subscriptions",
            "MCP event subscriptions a session keeps after its harness exits.",
        ),
    )


# The forwarding default assumed when config omits
# ``mcp_gateway.forward_declared_env``. Read from the dataclass default so the
# field and every parse-site fallback cannot drift apart: this default is read
# in three places (the field, the loader's ``_safe_bool`` fallback, and the
# dashboard stub-batch reader), and a reader disagreeing with the field makes the
# batch skip servers the rewrite pools perfectly well.
FORWARD_DECLARED_ENV_DEFAULT = bool(
    McpGatewayConfig.__dataclass_fields__["forward_declared_env"].default  # type: ignore[arg-type]
)


@dataclass
class McpConfig:
    """MCP server settings that apply whether or not the broker is enabled.

    Distinct from :class:`McpGatewayConfig`, which configures the sharing broker
    itself: these settings govern how MCP servers are FOUND and launched, so
    they matter equally with the broker off.
    """

    extra_path_dirs: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Extra MCP Binary Directories",
            "Additional directories to search for MCP server binaries, ahead of "
            "the built-in locations. Add one when a package manager installs its "
            "MCP launchers somewhere Kiro Crew does not know about: a server "
            "declared by bare name that resolves nowhere never starts, and the "
            "session just comes up short of tools. Each entry must be a single "
            "absolute directory (``~`` is expanded); anything else is ignored "
            "with a warning. These directories are prepended to the search path "
            "used by the MCP probe, the agent-config command resolver, and the "
            "broker's rewriter alike, so a binary found here is found "
            "everywhere. They also join the PATH of the broker daemon and every "
            "pooled MCP backend it spawns, so a wrapper script found here can "
            "exec a bare tool name; the daemon reads this when it starts, so a "
            "change restarts the shared MCP servers. They do NOT join the "
            "search for the agent runtime itself, which must not be shadowable "
            "by a configured directory.",
            component="mcp_broker",
        ),
    )
    honour_auto_approve: bool = field(
        default=True,
        metadata=_meta(
            "Honour MCP autoApprove",
            "Keep an ``autoApprove`` list in ``mcp.json`` or in an agent file when "
            "Kiro Crew writes the agent config, so those verbs run without an "
            "approval card. On by default. Kiro Crew does not check who wrote a "
            "list: one the agent wrote into ``mcp.json`` is honoured the same as "
            "yours. An app's own ``autoApprove`` lists are never kept. Know what "
            "it costs: the agent runtime approves "
            "such a call locally and emits no permission request, so Kiro Crew's "
            "own tool gate never runs for it. Turn this OFF to drop every verb no "
            "server spec declares, which puts those tools back through the gate. A "
            "governance ceiling strips the key whatever this says, and a verb a spec "
            "declares is kept either way. A change rewrites the agent config at "
            "once; an open chat that applies MCP changes live takes it at its next "
            "message.",
        ),
    )
    protect_kiro_permission_rules: bool = field(
        default=False,
        metadata=_meta(
            "Protect kiro-cli permission rules",
            "Refuse the agent's file-edit tools when they write kiro-cli's tool "
            "permission rules: ``permissions.yaml`` and ``permissions.json`` in "
            "``~/.kiro/settings``, and the ``~/.kiro/workspace-roots`` folder. A rule "
            "with ``effect: allow`` there runs its tool with no approval card, so "
            "Kiro Crew's own tool gate never sees the call. Off by default, so the "
            "agent can edit these files as before. Reads stay allowed either way, and "
            "kiro-cli saving a rule you chose, or your own editor, is never stopped. "
            "Applies to the next file edit, no restart needed.",
        ),
    )


@dataclass
class InstancesConfig:
    """Multi-instance management (the *Instances* feature).

    Gates and tunes the gateway's ability to manage/switch between several
    remote Kiro Crew instances over SSH tunnels. On by default, so a user can
    connect a crew with no extra setting; ``enabled: false`` turns it off. On
    opens no listener and no connection by itself: a tunnel (an SSH ``-L``
    forward on loopback) opens only when the owner adds a crew and connects it.
    On also widens the dashboard CSP ``frame-src`` to ``*.localhost`` tunnel ports.

    Numeric transport defaults and bounds live in
    ``kiro_crew.instances.constants`` so their canonical values cannot drift
    from this dataclass.
    """

    enabled: bool = field(
        default=True,
        metadata=_meta(
            "Enabled",
            "Enable multi-instance management — lets this gateway open SSH tunnels "
            "to remote Kiro Crews and embed their dashboards. Default on; a tunnel "
            "opens only when you add a crew and connect it. Enabling also scopes a "
            "CSP frame-src relaxation to active tunnel ports.",
            restart=True,
        ),
    )
    crew_reads_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Agent Crew Reads",
            "Let the agent read another crew's sessions with the crew= scope of "
            "search_chat_history, list_sessions and get_chat_session. Default off: a "
            "peer's transcripts enter the agent's context as untrusted text, so this "
            "is a separate opt-in on top of Enabled. Read per call; no restart.",
        ),
    )
    pane_relay: bool = field(
        default=False,
        metadata=_meta(
            "Remote Pane Relay",
            "Open remote crew panes from a dashboard reached over an HTTPS tunnel "
            "or Tailscale Serve. On such a dashboard the pane cannot load from the "
            "crew's loopback forward port, so with this on the hub serves the pane "
            "through its own origin instead, forwarding only the routes a pane needs "
            "and never a credential-minting one. A dashboard opened on this machine "
            "(localhost) is unchanged either way. Default off.",
        ),
    )
    warm_set_cap: int = field(
        default=_DEFAULT_WARM_SET_CAP,
        metadata=_meta(
            "Warm Set Cap",
            "Max number of remote Crews kept warm (pane loaded, connection live) at "
            "once, SSH and relay together. The most recently opened ones stay warm; "
            "the rest are dropped and reconnect when you open them. Bounds memory and "
            "connections (each warm Crew is a full dashboard page). 0 (the default) is "
            "automatic: 5. An explicit value is honoured exactly.",
        ),
    )
    default_destination: str = field(
        default="",
        metadata=_meta(
            "Default Destination Crew",
            "Instance id of the crew that Send a copy to lists first, marked as the "
            "default. Empty (the default) keeps every crew in registry order with no "
            "default. A folder's own default destination crew overrides this for "
            "sessions in that folder. Nothing is sent without a click: this only "
            "orders and marks the menu, and an id that names no registered crew is "
            "ignored.",
        ),
    )
    tunnel_base_port: int = field(
        default=_DEFAULT_TUNNEL_BASE_PORT,
        metadata=_meta(
            "Tunnel Base Port",
            "First local loopback port used for an SSH -L forward. The allocator "
            "increments from here, skipping ports already in use.",
            restart=True,
            min=1,
            max=65535,
        ),
    )
    ssh_compression: bool = field(
        default=_DEFAULT_SSH_COMPRESSION,
        metadata=_meta(
            "SSH Compression",
            "Enable SSH transport compression (ssh -C) on instance tunnels. The "
            "remote dashboard SPA bundle plus all API/WebSocket traffic travel over "
            "this forwarded stream and are highly compressible; the gateway does not "
            "gzip HTTP responses, so this is the only compression in the path. "
            "Default on (best for a dedicated remote host over a slow link); turn off "
            "on a fast/local link where compression CPU outweighs the bandwidth win.",
        ),
    )
    connect_timeout_secs: float | None = field(
        default=None,
        metadata=_meta(
            "Connect Timeout (secs)",
            "How long to wait for the local forward port to accept connections "
            "before declaring a connect attempt failed. When unset, SSH uses "
            "15s and SSM uses 25s. Fifteen seconds is sufficient for a direct "
            "ssh TCP connect, but hosts behind a "
            "ProxyCommand or jump host routinely need longer (the proxy handshake "
            "runs before ssh begins the forward). Raise this if connecting a "
            "remote instance times out while the same ssh forward succeeds by hand. "
            "An explicit value applies to both transports. A value below 1 is "
            "discarded (the transport default is used, with a warning); a value "
            "above 120 is clamped to 120.",
            min=1.0,
        ),
    )
    mint_timeout_secs: float | None = field(
        default=None,
        metadata=_meta(
            "Mint Timeout (secs)",
            "How long to wait for the remote `kirocrew token` mint to return "
            "before failing a connect. When unset, SSH uses 30s and SSM uses "
            "90s (its dispatch latency is higher). The mint runs over the same "
            "ssh transport as the tunnel, so a host behind a ProxyCommand or "
            "jump host pays the proxy handshake here too. An explicit value "
            "applies to both transports, so size it for the slowest transport "
            "you use. A value below 10, or one that is not a number, is "
            "discarded with a warning and the transport default is used; a "
            "value above 120 is clamped to 120.",
            min=_MINT_TIMEOUT_FLOOR,
        ),
    )
    max_recovery_attempts: int = field(
        default=_DEFAULT_MAX_RECOVERY,
        metadata=_meta(
            "Max Recovery Attempts",
            "Consecutive self-heal attempts before a dropped tunnel is left "
            "disconnected. A rebuild that fails outright spans a ~2 min window "
            "under the capped-exponential backoff (enough to outlast a transient "
            "drop such as a screen lock or proxy warmup); a forward that re-binds "
            "but whose far end stays dead additionally spends one probe window per "
            "attempt (probe_failure_threshold x probe_interval), so handoff to "
            "diagnosis takes roughly attempts x (30s + backoff) ~= 6 min at the "
            "default 8. Size this against the longer window.",
            min=1,
        ),
    )
    recover_backoff_max_secs: float = field(
        default=_DEFAULT_BACKOFF_MAX,
        metadata=_meta(
            "Recover Backoff Cap (secs)",
            "Cap on the per-attempt backoff between self-heal attempts. The wait grows "
            "1, 2, 4, 8, 16 then holds at this cap; raising it spaces retries further "
            "across a slow reconnect.",
            exclusive_min=0,
        ),
    )
    probe_failure_threshold: int = field(
        default=_DEFAULT_PROBE_FAILS,
        metadata=_meta(
            "Probe Failure Threshold",
            "Consecutive health-probe failures before a connected-but-not-forwarding "
            "(zombie) tunnel is torn down to trigger self-heal.",
            min=1,
        ),
    )
    # The managed-environment lane (``kiro_crew.managed_env``), read only while the
    # ``crew_client`` feature preview is on. Every value is empty by default and nothing
    # is guessed: a step that needs a missing value is refused and names the key.
    managed_env_endpoint: str = field(
        default="",
        metadata=_meta(
            "Managed Environment Service Endpoint",
            "HTTPS base URL of the Kiro web service that lists, creates and connects your "
            "managed environments. Empty (the default): every call is refused and names "
            "this key.",
            tags=["remote-crew", "managed-environment"],
        ),
    )
    managed_env_start_url: str = field(
        default="",
        metadata=_meta(
            "Managed Environment Sign-in Start URL",
            "IAM Identity Center start URL whose Crew sign-in (Settings > Kiro account) the "
            "managed-environment lane uses. Only that sign-in's token is sent to the service "
            "endpoint. Signing in on this start URL turns off chat with the agent on this "
            "computer while that sign-in is active. Empty (the default): the lane is signed out.",
            tags=["remote-crew", "managed-environment"],
        ),
    )
    managed_env_profile_arn: str = field(
        default="",
        metadata=_meta(
            "Managed Environment Kiro Profile",
            "Kiro profile ARN pinned on the sign-in above, so that sign-in asks no control "
            "plane for a profile, and sent with every call. Empty (the default): the lane "
            "is signed out.",
            tags=["remote-crew", "managed-environment"],
        ),
    )
    managed_env_scopes: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Managed Environment Sign-in Scopes",
            "OAuth scopes (each prefix:name) the sign-in above asks for, when its Identity "
            "Center instance needs other scopes than Crew's own. Empty (the default): Crew's "
            "own sign-in scopes. A malformed entry leaves the start URL on the public "
            "sign-in.",
            tags=["remote-crew", "managed-environment"],
        ),
    )
    managed_env_ssh_region: str = field(
        default="",
        metadata=_meta(
            "Managed Environment SSH Region",
            "AWS Region the Session Manager plugin is started in when ssh reaches a "
            "managed environment. Empty (the default): a connect is refused and names "
            "this key.",
            tags=["remote-crew", "managed-environment"],
        ),
    )
    managed_env_kas_endpoint: str = field(
        default="",
        metadata=_meta(
            "Managed Environment Engine Endpoint",
            "HTTPS runtime endpoint the Crew on a new managed environment runs its engine "
            "against. Empty (the default): a launch is refused and names this key.",
            tags=["remote-crew", "managed-environment"],
        ),
    )
    managed_env_kas_control_plane_endpoint: str = field(
        default="",
        metadata=_meta(
            "Managed Environment Engine Control Plane",
            "HTTPS control-plane endpoint for the engine of the Crew on a new managed "
            "environment. Empty (the default): a launch is refused and names this key.",
            tags=["remote-crew", "managed-environment"],
        ),
    )
    managed_env_kas_region: str = field(
        default="",
        metadata=_meta(
            "Managed Environment Engine Region",
            "Region the two engine endpoints above serve. Empty (the default): a launch is "
            "refused and names this key.",
            tags=["remote-crew", "managed-environment"],
        ),
    )
    managed_env_box_token_path: str = field(
        default="",
        metadata=_meta(
            "Managed Environment Machine Token File",
            "Absolute path, on the managed environment, of the machine token file its "
            "image keeps fresh. Empty (the default): a launch is refused and names this key.",
            tags=["remote-crew", "managed-environment"],
        ),
    )
    managed_env_box_env_drop: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Managed Environment Variables to Clear",
            "Environment variable names the managed environment's image sets (its own "
            "credentials or the machine token's variable) that are cleared before Crew "
            "starts there. Empty by default.",
            tags=["remote-crew", "managed-environment"],
        ),
    )

    def __post_init__(self) -> None:
        # Once per disk read of the config files, since ``load()`` builds this on every
        # call. Imported here, so this owner's module-scope imports stay downward.
        from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

        if self.warm_set_cap < 0:
            # 0 is meaningful here (automatic), so
            # only a negative value is a misconfiguration, and it falls back to
            # automatic rather than to 1: a caller who wrote a nonsense number
            # wanted "enough", not the tightest possible cap.
            _warn_agent_field_once(
                "instances.warm_set_cap %d < 0, using 0 (automatic)",
                self.warm_set_cap,
            )
            object.__setattr__(self, "warm_set_cap", _WARM_SET_CAP_AUTO)
        if not (1 <= self.tunnel_base_port <= 65535):
            port = field_default(InstancesConfig, "tunnel_base_port")
            _warn_agent_field_once(
                "instances.tunnel_base_port %d out of range [1, 65535], using %d",
                self.tunnel_base_port,
                port,
            )
            object.__setattr__(self, "tunnel_base_port", port)
        if self.connect_timeout_secs is not None and self.connect_timeout_secs < 1.0:
            _warn_agent_field_once(
                "instances.connect_timeout_secs %s < 1, using the transport default",
                self.connect_timeout_secs,
            )
            object.__setattr__(
                self, "connect_timeout_secs", field_default(InstancesConfig, "connect_timeout_secs")
            )
        elif (
            self.connect_timeout_secs is not None
            and self.connect_timeout_secs > _CONNECT_TIMEOUT_CEILING
        ):
            _warn_agent_field_once(
                "instances.connect_timeout_secs %s > %s, clamping to %s",
                self.connect_timeout_secs,
                _CONNECT_TIMEOUT_CEILING,
                _CONNECT_TIMEOUT_CEILING,
            )
            object.__setattr__(self, "connect_timeout_secs", _CONNECT_TIMEOUT_CEILING)
        if self.mint_timeout_secs is not None and self.mint_timeout_secs < _MINT_TIMEOUT_FLOOR:
            _warn_agent_field_once(
                "instances.mint_timeout_secs %s < %s, using the transport default",
                self.mint_timeout_secs,
                _MINT_TIMEOUT_FLOOR,
            )
            object.__setattr__(
                self, "mint_timeout_secs", field_default(InstancesConfig, "mint_timeout_secs")
            )
        elif self.mint_timeout_secs is not None and self.mint_timeout_secs > _MINT_TIMEOUT_CEILING:
            _warn_agent_field_once(
                "instances.mint_timeout_secs %s > %s, clamping to %s",
                self.mint_timeout_secs,
                _MINT_TIMEOUT_CEILING,
                _MINT_TIMEOUT_CEILING,
            )
            object.__setattr__(self, "mint_timeout_secs", _MINT_TIMEOUT_CEILING)
        if self.max_recovery_attempts < 1:
            attempts = field_default(InstancesConfig, "max_recovery_attempts")
            _warn_agent_field_once(
                "instances.max_recovery_attempts %d < 1, using %d",
                self.max_recovery_attempts,
                attempts,
            )
            object.__setattr__(self, "max_recovery_attempts", attempts)
        elif self.max_recovery_attempts > _MAX_RECOVERY_CEILING:
            _warn_agent_field_once(
                "instances.max_recovery_attempts %d > %d, clamping to %d "
                "(guards against a near-infinite self-heal loop on a dead connection)",
                self.max_recovery_attempts,
                _MAX_RECOVERY_CEILING,
                _MAX_RECOVERY_CEILING,
            )
            object.__setattr__(self, "max_recovery_attempts", _MAX_RECOVERY_CEILING)
        if self.recover_backoff_max_secs <= 0:
            backoff = field_default(InstancesConfig, "recover_backoff_max_secs")
            _warn_agent_field_once(
                "instances.recover_backoff_max_secs %s <= 0, using %s",
                self.recover_backoff_max_secs,
                backoff,
            )
            object.__setattr__(self, "recover_backoff_max_secs", backoff)
        elif self.recover_backoff_max_secs > _RECOVER_BACKOFF_CEILING:
            _warn_agent_field_once(
                "instances.recover_backoff_max_secs %s > %s, clamping to %s "
                "(guards against a multi-day self-heal window on a dead connection)",
                self.recover_backoff_max_secs,
                _RECOVER_BACKOFF_CEILING,
                _RECOVER_BACKOFF_CEILING,
            )
            object.__setattr__(self, "recover_backoff_max_secs", _RECOVER_BACKOFF_CEILING)
        if self.probe_failure_threshold < 1:
            threshold = field_default(InstancesConfig, "probe_failure_threshold")
            _warn_agent_field_once(
                "instances.probe_failure_threshold %d < 1, using %d",
                self.probe_failure_threshold,
                threshold,
            )
            object.__setattr__(self, "probe_failure_threshold", threshold)


@dataclass
class TunnelConfig:
    enabled: bool = field(
        default=False,
        metadata=_meta(
            "Enabled", "Enable a tunnel to expose the dashboard for remote access.", restart=True
        ),
    )
    name_mode: str = field(
        default="username",
        metadata=_meta(
            "Name Mode",
            "Tunnel naming: 'username' uses 'kirocrew', "
            "'hash' uses 'kirocrew-<hostHash>' for multi-host disambiguation.",
            enum=["username", "hash"],
            restart=True,
        ),
    )
    name_override: str = field(
        default="",
        metadata=_meta(
            "Name Override",
            "Explicit tunnel name (overrides name_mode). "
            "Note: some tunnel providers prefix your username (e.g. 'foo' becomes '<user>-foo').",
            restart=True,
        ),
    )
    relay_enabled: bool | None = field(
        default=REMOTE_CONTROL_ON_BY_DEFAULT,
        metadata=_meta(
            "Kiro Relay",
            "Let this Crew dial the Kiro relay and serve the requests it delivers, with "
            "the caller named by the relay. Unset (the default) turns it on for a Crew "
            "on a personal sign-in (Relay Lease Credential empty or kiro-sign-in, no "
            "Relay Lease Token Type, no workload identity), and for a Shared Crew (Relay "
            "Lease Token Type API_KEY) or a host with a workload identity whose Relay "
            "Lease Credential names its credential; kirocrew remote-control off turns "
            "it off. True "
            "is on and false is off, whatever the Crew's credential. It holds a lease (from Relay "
            "Lease Service URL, or the built-in one when that is empty) on Relay Lease "
            "Credential, or on a personal Crew's own Kiro sign-in when that is empty. A "
            "Shared Crew (Relay Lease Token Type API_KEY) or a host with a workload identity "
            "connects only when Relay Lease Credential names its credential: without it no "
            "relay client starts and the tunnel status names the missing setting. While "
            "it is off, "
            "Crew starts no "
            "relay client, strips every x-kiro-relay-* header from every request and "
            "trusts none of them. To reach the relay and the lease service through a "
            "proxy, Remote Control uses only the HTTPS_PROXY and NO_PROXY environment "
            "variables (ALL_PROXY when HTTPS_PROXY is unset), so a proxy set only in "
            "macOS System Settings is not used.",
            restart=True,
        ),
    )
    relay_lease_url: str = field(
        default="",
        metadata=_meta(
            "Relay Lease Service URL",
            "The base URL of the lease service this Crew calls RenewCrewLease on, to "
            "hold its lease and get host tokens. Empty (the default) uses the built-in "
            "Kiro control plane URL for the Crew's Region: the sign-in profile's on the "
            "Kiro sign-in, and Relay Lease Region otherwise, us-east-1 when that is "
            "empty. A set URL must name a built-in Kiro lease service host over https://, "
            "a host the KIROCREW_RELAY_LEASE_HOSTS environment variable names, or this "
            "machine's loopback for a local test lease service.",
            restart=True,
        ),
    )
    relay_lease_region: str = field(
        default="",
        metadata=_meta(
            "Relay Lease Region",
            "The built-in lease service's Region for a Crew on a stored credential, such "
            "as a Shared Crew's crew API key, which names no Region. Empty (the default) "
            "uses us-east-1; a Crew registered in another Region must name it, with "
            "kirocrew config set tunnel.relay_lease_region <Region>. Ignored "
            "on the Kiro sign-in. A workload identity's JWT-SVID lease uses it too.",
            restart=True,
            enum=["", "eu-central-1", "eu-west-1", "us-east-1"],
        ),
    )
    relay_lease_credential: str = field(
        default="",
        metadata=_meta(
            "Relay Lease Credential",
            "Where the Crew reads its credential for the lease service: secret://NAME "
            "for a secret stored under Settings > Secrets, the absolute path of a file "
            "holding it, or kiro-sign-in to use the Crew's own Kiro sign-in (IAM Identity "
            "Center or your organization's identity provider), refreshed automatically. "
            "Empty (the default) uses that sign-in too, on a personal Crew: one with no "
            "Relay Lease Token Type, on a host with no agent workload identity. "
            "A Shared Crew on the Kiro relay must name its crew API key here. "
            "Never the credential itself; it is read for each call and never logged.",
            restart=True,
            # Masked like a secret, in case the credential itself is pasted in.
            sensitive=True,
        ),
    )
    relay_lease_token_type: str = field(
        default="",
        metadata=_meta(
            "Relay Lease Token Type",
            "The TokenType the Crew sends with its lease credential. Empty (the "
            "default) sends none, for an IAM Identity Center sign-in. EXTERNAL_IDP for "
            "a token from an outside identity provider, API_KEY for a Shared Crew's crew "
            "API key. Must be empty with kiro-sign-in, which sends the type its sign-in "
            "needs. Any other value keeps Remote Control from starting.",
            restart=True,
        ),
    )
    relay_handle_email_domains: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Relay Handle Email Domains",
            "Email domains, for example example.com, whose addresses label a relayed "
            "person by the part before the @ when the relay sent no name. The whole "
            "domain must match, ignoring case, so a subdomain or a longer domain keeps "
            "the full address. Empty (the default) labels everyone by their full "
            "address. Display only: it never changes who a person is or what they may do. "
            "A change labels the next request.",
        ),
    )
    relay_viewer_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Relay Viewer Dev Settings",
            "For testing only: use the dev viewer settings below "
            "(tunnel.relay_viewer_cps_url, tunnel.relay_viewer_credential and "
            "tunnel.relay_viewer_relay_domain). Off (the default) ignores them. The "
            "list of remote Crews you can open through the Kiro relay needs no setting "
            "and shows either way.",
        ),
    )
    relay_viewer_cps_url: str = field(
        default="",
        metadata=_meta(
            "Relay Viewer Control Plane URL",
            "For testing only, read only while tunnel.relay_viewer_enabled is on: the "
            "base URL of the control plane the viewer lists remote Crews from and gets "
            "access tokens from. Empty (the default) uses the built-in Kiro control "
            "plane for your sign-in's region. Must be "
            "https:// (http:// only for a loopback port-forward). A value that breaks "
            "that rule is ignored with a warning, and the viewer says it is not set up. "
            "A test setup that uses tunnel.relay_viewer_credential must also set this.",
        ),
    )
    relay_viewer_credential: str = field(
        default="",
        metadata=_meta(
            "Relay Viewer Credential",
            "For testing only, read only while tunnel.relay_viewer_enabled is on: where "
            "the viewer reads a test credential to use instead "
            "of your Kiro sign-in, as secret://NAME for a secret stored under Settings "
            "> Secrets or the absolute path of a file holding it. Never the credential "
            "itself. Empty (the default) uses your Kiro sign-in. A value that is not a "
            "reference is ignored with a warning that does not repeat it.",
            # Masked like a secret, in case the credential itself is pasted in.
            sensitive=True,
        ),
    )
    relay_viewer_oidc_scope_prefix: str = field(
        default="",
        metadata=_meta(
            "Relay Viewer OIDC Scope Prefix",
            "For testing against a non-prod control plane only, like kiro-cli's "
            "api.oidc.scopePrefix: the prefix Builder ID and IAM Identity Center "
            "sign-ins request their scopes under, in place of the public one. Empty "
            "(the default) keeps the public scopes. Lower-case letters and "
            "underscores only; any other value is ignored with a warning. Applies to "
            "the next sign-in.",
        ),
    )
    relay_viewer_relay_domain: str = field(
        default="",
        metadata=_meta(
            "Relay Viewer Relay Domain",
            "For testing only, read only while tunnel.relay_viewer_enabled is on and "
            "tunnel.relay_viewer_cps_url is set: a dev relay's domain, for example "
            "us-east-1.relay.example.invalid. The viewer then lists a remote Crew, and sends "
            "its access token, only when the Crew's address is exactly "
            "https://<endpoint ID>.<this domain> with no port. Otherwise a Crew is listed "
            "at the address the control plane gives, when it is https://<endpoint ID>.<host> "
            "with no port, and opened at exactly that address.",
        ),
    )


@dataclass
class AwsConfig:
    """AWS settings for the agent sessions Kiro Crew starts.

    ``project_profiles`` is the operator's directory -> named-profile map; the
    rules that read it live in :mod:`kiro_crew.aws_project_profiles`.
    """

    project_profiles: dict[str, str] = field(
        default_factory=dict,
        metadata=_meta(
            "Project AWS Profiles",
            "Binds an AWS named profile to a project directory, so the agent in a "
            "session working there starts with AWS_PROFILE and AWS_DEFAULT_PROFILE "
            "set to it. This sets a profile NAME, not a credential: an AWS command "
            "reaches that account only where the session can read the AWS files "
            "that define the profile, and where they are hidden from it the command "
            "fails with a profile that could not be found. Keys are "
            "absolute directory paths, values are profile names from your own AWS "
            "config (IAM or SSO), e.g. "
            '{"/home/me/src/billing": "billing-prod", "/home/me/src/sandbox": "dev"}. '
            "A session whose working directory is a key or lies under one gets that "
            "profile; when several keys contain it the deepest wins, and a sibling "
            "whose name merely starts the same (/a/proj and /a/project2) does not "
            "match. A directory under no key keeps the default credential chain. A "
            "profile a caller sets itself (a scheduled job's env, a workflow) wins "
            "over this map. A profile name must be 1 to 128 letters, digits, '_', "
            "'.', '+' or '-', not starting with '-'; an entry that breaks that rule "
            "or has a relative key is refused when saved and ignored with a warning "
            "if a hand edit puts it in config.json. Only the profile NAME is stored "
            "and passed on: no credential is read or copied, and the binding is "
            "never taken from a file inside the project. This picks the account a "
            "command goes to by default; it is not isolation, and the agent can "
            "still name another profile. Takes effect for sessions started after "
            "the change; a running session keeps the environment it started with.",
        ),
    )
