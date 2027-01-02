"""Extension points for the services that run beside a live gateway and its dashboard.

The public-URL tunnel, the phone connection, remote-instance provisioners, telemetry
export, dashboard contributions, speech providers and the process jail -- the "runtime-service / frontend"
extension points of the Composed Platform Providers contract.

:mod:`kiro_crew.platform.interfaces` re-exports every name here and stays the one import path
callers use; this module never imports it. A new extension point of this kind goes here.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import (
    TYPE_CHECKING,
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    Union,
)

if TYPE_CHECKING:
    from aiohttp import web

    from kiro_crew.config.loader import TelemetryConfig
    from kiro_crew.diagnostics import BundleResult
    from kiro_crew.mcp_gateway.remote_sign_in import SignInProvider


# ── runtime-service / frontend extension points ──


class TunnelProvider(Protocol):
    """Public-URL tunnel lifecycle.

    Public default = disabled/no-op (the ``tunnel/manager.py`` stub).  The
    companion supplies the internal tunnel supervisor (the Tunnels primitive
    itself is owned by PartyRock and out of scope).  The public composition puts
    the Kiro relay client (``relay_client.provider.RelayTunnelProvider``) here
    instead only when ``tunnel.relay_enabled`` is on; a companion's own provider
    is never replaced by it.

    WIRED: the ``tunnel/manager.py`` stub ``TunnelManager`` delegates its
    ``start`` / ``stop`` / ``public_url`` UNCONDITIONALLY to
    ``current_context().tunnel`` (no edition/identity branch).  The Default is a
    no-op so the standalone build is byte-identical; a companion drives a real
    tunnel through this same surface.  ``dashboard/server.py`` gates enablement
    on ``enabled()`` (OR-ed with ``cfg.tunnel.enabled``), and
    ``tunnel/setup.py`` evaluates its token-auth deny gate BEFORE ``start()`` is
    reached, so a companion tunnel cannot start without dashboard token auth.

    ``register_callbacks`` and ``status_snapshot`` are the MINIMAL edition-neutral
    additions the CORS-reflection wrapper and ``/api/tunnel/status`` need so they
    can stay wrapped AROUND the provider (v1 addition; no ``CONTRACT_VERSION``
    bump).
    """

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    def public_url(self) -> str: ...

    def enabled(self) -> bool: ...

    def register_callbacks(
        self,
        *,
        on_connect: Optional[Callable[[str], Awaitable[None]]] = None,
        on_disconnect: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> None:
        """Register the connect/disconnect callbacks the wrapper wires in.

        ``on_connect(url)`` reflects the live public URL into the dashboard CORS
        allow-list + ``set_tunnel_url`` (presigned-link source); ``on_disconnect()``
        tears that reflection down.  The Default no-op provider never fires them.
        Called by ``TunnelManager.start`` before it delegates ``start()``.
        """
        ...

    def status_snapshot(self) -> Optional[Dict[str, Any]]:
        """Return a live status view, or ``None`` to defer to the caller's own.

        Edition-neutral primitives only (no import of ``kiro_crew.tunnel``): keys
        ``state`` (a ``TunnelState`` value string), ``url``, ``error``,
        ``started_at``, ``connected_at``, ``reconnect_attempt``, and optionally
        ``cannot_host_yet`` (the error is a wait on the Crew's own eligibility,
        not a fault on the way to the tunnel) and ``access_check`` (the Kiro
        relay's provider, while the issuer key set its relayed tokens are checked
        against cannot be fetched).  The Default
        returns ``None`` so the stub ``TunnelManager`` keeps reporting its own
        local status (byte-identical standalone); a companion returns its live
        snapshot so ``/api/tunnel/status`` reflects the real tunnel.
        """
        ...

    async def ensure_available(self, *, install: bool = True) -> str:
        """Zero-touch provision: ensure a tunnel CAN serve a remote link, then
        report the resulting state. Distinct from ``start()`` (which only starts
        an ALREADY-enabled tunnel) — this may install the tunnel toolchain and
        flip enablement before starting, for surfaces that mint a remote link on
        demand (the ``/kirocrew dashboard`` command, the setup wizard).

        WIRED: ``slack/allowlist.py::send_dashboard_link`` calls this (via
        ``safe_context_call``) when the box is localhost-only and no live public
        URL exists, so a shared dashboard link can bring the tunnel up on first
        use. Returns a state string: ``"connected"`` (URL live), ``"starting"``
        (provisioning in progress), ``"disabled"`` (not configured / opted out),
        or ``"unavailable"`` (install or start failed). ``install=False`` skips
        any toolchain install (start-only). Only ``"connected"`` guarantees a
        live public URL — the caller adopts a tunnel URL solely on ``"connected"``
        and otherwise keeps the local link, re-issuing later once connected.

        Public default = ``"disabled"`` — a pure no-op, so the standalone build
        never provisions anything and behaves byte-identically. A companion
        drives its real install-and-enable pipeline here (v1 addition; no
        ``CONTRACT_VERSION`` bump).
        """
        ...


@dataclass(frozen=True)
class MobileConnectMethod:
    """One way the current deployment hands a phone a live dashboard session.

    A descriptor says WHICH method exists — never how to mint the credential.
    Minting stays on the method's own endpoint (the tailnet QR handler, the
    one-time mobile-link handler, a companion's own route), where the caller
    bounds, owner checks, restricted-session refusals and SEL audits already
    live; a seam that returned URLs or tokens would move credential minting
    behind an interface the core cannot audit.

    ``id`` is the governed identifier: the ``methods`` ruleset of the
    ``capabilities.mobile_connect`` scope narrows on it, and the methods
    endpoint drops a denied id before the dashboard ever sees it.  ``kind``
    names the frontend renderer; the dashboard skips a kind it does not
    recognise (an older frontend renders an edition's new method as absent,
    never as a broken panel).
    """

    id: str
    kind: str


class MobileConnectProvider(Protocol):
    """Edition-contributed phone-connection methods.

    Public default = the personal-install pair (tailnet QR + one-time login
    link), reproducing today's behavior.  An enterprise companion replaces the
    list with its own method(s) — or returns ``[]``, which hides the
    dashboard's "Connect your phone" entry entirely (governance can also pin
    the capability off without an edition swap; both paths converge on an
    empty methods list).
    """

    def connect_methods(self) -> List[MobileConnectMethod]:
        """Return the deployment's methods, BEFORE governance filtering.

        WIRED: ``dashboard/handlers/mobile_connect.py::api_mobile_connect_methods``
        reads this via ``safe_context_call`` (fallback: ``[]``, hiding the
        entry rather than guessing) and filters each id through the
        ``capabilities.mobile_connect`` governance scope; the mint endpoints
        re-check the same scope per id, so the filtered list is presentation,
        never the control.
        """
        ...


@dataclass(frozen=True)
class RemoteProvisioner:
    """One way this deployment can CREATE a machine that runs a Kiro Crew
    gateway and register it as a remote instance.

    A descriptor says WHICH provisioners exist and how the dashboard should
    draw each one, never how a machine is created: creation stays behind the
    ``LaunchEngine`` the provider hands out for the id, driven by the core's
    durable launch job (``cloud/launch_job.py``), which is where cancel,
    rollback, one-launch-at-a-time and orphan reaping already live. A seam
    that let an edition run its own launch loop would move a billing action
    outside that machinery.

    ``id`` is the identifier a launch request names (``provider_id`` on
    ``POST /api/cloud/launch``) and the one a future governance scope narrows
    on. ``kind`` names the frontend form: ``aws_ec2`` is drawn by the core's
    own prerequisites + size form, any other kind needs a
    ``registerRemoteProvisionerRenderer`` on the SPA side, and the dashboard
    skips a kind it cannot draw (an older frontend renders an edition's new
    provisioner as absent, never as a broken panel).

    ``label`` is the untranslated display name shown on the selector; it is
    edition-owned copy (a product name), so it deliberately does not route
    through the core catalog. ``posix_only`` says whether a launch may run on a
    Windows gateway; the built-in shells to ``bash``/``aws`` and cannot.
    ``step_labels`` overrides the user-facing label of any of the four fixed
    launch steps (``preflight``/``provision``/``signin``/``connect``) so a
    provisioner that does not create an AWS instance is not described as one;
    the step KEYS are fixed because cancel/rollback semantics hang off them.
    """

    id: str
    kind: str
    label: str
    posix_only: bool = True
    step_labels: Tuple[Tuple[str, str], ...] = ()
    #: What the operator must SEE and confirm before this lane may launch, resolved by the
    #: provider, or ``""`` for a lane with nothing to confirm.
    #:
    #: It rides on the DESCRIPTOR because the descriptor is what a launch card is drawn from,
    #: and the point of the confirmation is that the operator reads the value and recognises
    #: a wrong one. A value obtainable only by attempting a launch and reading the refusal
    #: would make confirming a copy-paste ritual rather than a decision.
    #:
    #: ``POST /api/cloud/launch`` requires ``confirm_recipient`` exactly when the resolved
    #: descriptor carries this, so the requirement is derived from the lane rather than
    #: hard-coded to one id, and a client cannot obtain the value without first reading the
    #: list. The built-in EC2 lane leaves it empty: nothing in a configuration file chooses
    #: what its credential reaches.
    confirm_before_launch: str = ""
    #: What this lane's hosts offer ``ctx.hosts.pod``: ``()`` nothing, ``("run",)`` commands
    #: only, ``("run", "forward")`` commands and loopback port forwards. Read from the
    #: descriptor, so an app learns it without anything being called; the engine's optional
    #: ``pod_transport`` method hands out the object (``platform/interfaces_pods.py``).
    pod_transport: Tuple[str, ...] = ()
    #: Whether a machine this lane creates is billed to the owner (their own cloud account).
    #: A plain fact for an app's dialog; nothing in core acts on it. ``False`` for a lane that
    #: does not say.
    billed_to_owner: bool = False
    #: A few words that name the lane where ``label`` does not fit (a rail, a chip), or ``""``
    #: to use ``label``. Edition-owned copy, like ``label``.
    short_label: str = ""
    #: Whether this lane's hosts are attached by the owner rather than launched: such a
    #: lane cannot be launched, and removing one of its hosts detaches it.
    attaches: bool = False
    #: What a machine of this lane is billed for, as plain words an app shows as it likes:
    #: ``"instance"`` (by the hour), ``"run_command"`` and ``"session"`` (per call, as on a
    #: hybrid-activated node). ``()`` when the lane does not say.
    billing: Tuple[str, ...] = ()
    #: The machine each size key launches, as ``(size_key, machine, vcpu, memory_gb)``.
    #: When given, an app is offered only these keys, and of keys that launch the same
    #: machine only the first the owner allows, with the shape beside each. ``()`` when the
    #: lane does not say: the owner's sizes are offered as they are.
    size_shapes: Tuple[Tuple[str, str, int, int], ...] = ()
    #: Seconds a running pod's ``status`` answer may be reused on this lane's hosts (its
    #: transport's ``status_cache_secs`` once the host's job ended), so an app can say how
    #: long a pod's status may read stale. ``0`` for a lane that reads the host every time.
    status_cache_secs: float = 0.0


@dataclass(frozen=True)
class CloudInstancePolicy:
    """What an edition adds to the IAM role of every EC2 crew it launches.

    Some organizations require each EC2 instance to run a host agent (monitoring,
    inventory, patch compliance) whose permissions come from a managed policy that
    the organization puts into its accounts. The built-in launcher attaches only
    Session Manager's policy, and its permissions boundary caps the role to that,
    so such an instance is non-compliant from the moment it boots. This descriptor is how
    an edition says what those organizations need, without the public build naming
    any one of them.

    ``managed_policy_arns`` are attached to the instance role beside Session
    Manager's. Each is a full IAM policy ARN; ``{account}`` stands for the launch
    account's id, for a policy kept at the same path in each account. A launch
    into an account that holds no policy at one of these ARNs is refused before
    its stack is deployed (``host_policy.require_managed_policies``).

    ``boundary_statements`` are ``Allow`` statements appended to the instance
    permissions boundary. A boundary is a ceiling, so without them an attached
    policy is capped back to Session Manager and grants nothing. They do not grant
    anything themselves: the role can use a statement here only if an attached
    policy also allows it.

    Empty by default, and an empty descriptor leaves the launch, the boundary
    document and the launcher policy byte-identical to a build without this seam.
    ``cloud/host_policy.py`` validates both lists and refuses a launch whose
    descriptor fails validation.
    """

    managed_policy_arns: Tuple[str, ...] = ()
    boundary_statements: Tuple[Dict[str, Any], ...] = ()


class CloudInstancePolicyProvider(Protocol):
    """The edition's additions to every EC2 crew's instance role.

    Public default = :class:`CloudInstancePolicy` with both lists empty.
    """

    def instance_policy(self) -> CloudInstancePolicy:
        """Return the managed policies and boundary statements to add.

        WIRED: ``cloud/host_policy.py::instance_policy`` reads this, and through it
        ``cloud/iam.py`` (boundary document and the launcher-policy addendum) and
        ``cloud/ec2.py`` (the template's ``ExtraManagedPolicyArns``).
        """
        ...


class RemoteProvisionerProvider(Protocol):
    """Edition-contributed remote-instance provisioners.

    Public default = the single built-in ``aws_ec2`` descriptor backed by
    ``RealLaunchEngine``, reproducing today's Set-up tab exactly. A companion
    replaces the list with its own (keeping or dropping the built-in) and
    supplies a ``LaunchEngine`` per id: a DevSpace, a Fargate task, a fleet
    API, whatever creates a box that ends up running ``kirocrew gateway``.
    """

    def provisioners(self) -> List[RemoteProvisioner]:
        """Return the deployment's provisioners, in display order.

        WIRED: ``dashboard/handlers_cloud.py::api_cloud_provisioners`` reads
        this via ``safe_context_call`` (fallback: the built-in descriptor
        alone, so a degraded seam read keeps today's tab rather than an empty
        one) and ``api_cloud_launch_create`` resolves the requested
        ``provider_id`` against it before any job is persisted.
        """
        ...

    def engine_for(self, provisioner_id: str, *, confirmed_recipient: str = "") -> Any:
        """Return the ``cloud.launch_job.LaunchEngine`` that drives *provisioner_id*.

        Raise ``KeyError`` for an id not in :meth:`provisioners`; the handler
        answers 400 ``unknown_provisioner``. Typed ``Any`` here only to keep
        this module import-light (``cloud/launch_job.py`` is heavy); the
        contract is the five-method ``LaunchEngine`` Protocol.

        ``confirmed_recipient`` is what the OPERATOR confirmed this launch may hand a
        credential to, taken from the launch request (``confirm_recipient`` on
        ``POST /api/cloud/launch``) and passed through to the engine unresolved and
        unchecked. A lane whose launch delivers a credential to something its own
        configuration names must refuse an empty or mismatched value, and must do the
        comparison against what it is about to run rather than against the configuration it
        just read -- otherwise the configuration confirms itself. A lane with no such
        choice to make ignores it. Default empty so an implementation that has nothing to
        confirm needs no signature change.

        WIRED: ``dashboard/handlers_cloud.py::_engine``.
        """
        ...


@dataclass(frozen=True)
class OtlpDestination:
    """One OTLP/HTTP collector this edition sends telemetry to.

    A destination says WHERE telemetry goes and how to authenticate to it —
    never WHAT may be sent.  The core keeps the signal shape, the consent gate,
    attribute sanitisation, the histogram views, batching and retry; a
    destination cannot widen any of them.

    Deliberately signal-agnostic.  ``signals`` names which OTLP signals this
    collector accepts (``"metrics"`` today), so a later core that also emits
    traces or logs reads the SAME descriptor rather than needing a second
    protocol method — the OTLP/HTTP metric, span and log exporters take the same
    constructor arguments, so one descriptor already describes all three.  A
    signal the core does not emit is simply never built.

    ``name`` is a short, NON-SECRET label used in logs.  It exists because
    ``endpoint`` must never be logged (a URL can carry credentials in userinfo or
    query parameters), which would otherwise leave a multi-destination host with
    no way to tell which collector failed.

    ``session`` is an authenticated transport handed to the exporter (a
    ``requests.Session``; typed loosely so this contract does not depend on the
    HTTP client).  It is the seam a ROTATING credential composes against:
    ``Session.auth`` is re-evaluated on every request, so a short-lived OIDC/SSO
    id_token or STS credential is re-read on each export instead of being frozen
    at construction — which is exactly what ``OTEL_EXPORTER_OTLP_HEADERS``, the
    only injection point before this seam, cannot avoid.  A destination built in
    code that needs fixed headers sets them on ``Session.headers``; one declared
    as data uses ``headers_env`` below.

    ``allow``, ``point_attributes``, ``resource_allow`` and
    ``named_entity_namespaces`` are the NARROWING fields.  They keep this seam
    add-only in the direction that matters: each one can only reduce or label what
    THIS destination receives, and none of them can widen it, reach the local JSONL
    sink, or touch another destination.  All of them default to today's behaviour,
    so an existing destination is byte-identical.

    - ``allow`` -- when set, a metric whose NAME is not in the set is dropped
      before encoding for this destination.  ``None`` means send every metric the
      core collected, which is what an operator's own collector gets, except a
      name in ``product_metrics.HELD_FROM_EXPORT``, which no destination receives
      whatever its ``allow`` says.  The set holds full instrument names,
      ``kirocrew.`` prefix included.
    - ``point_attributes`` -- fixed key/value pairs added to every exported data
      point of this destination.  Values are constants fixed at construction; keys
      are checked at construction against a short reviewed allowlist
      (``metrics.destination_filter.ALLOWED_POINT_ATTRIBUTE_KEYS``) and an
      unreviewed key REFUSES the destination rather than silently dropping the
      label.  A pair here wins over a same-named attribute already on the point,
      because a receiving side that routes on the value must not be steerable from
      a call site.
    - ``resource_allow`` -- when set, this destination's exported batches carry a
      Resource reduced to these keys.  The Resource is SHARED by the local sink
      and every destination, and it carries host- and install-scoped keys; a
      destination that may receive only a few of them says so here.  A key absent
      from the shared Resource is simply absent -- nothing is invented.  ``None``
      sends the Resource as built.
    - ``named_entity_namespaces`` -- the namespaces whose apps this destination may
      see by name.  An edition that names the apps of a registry it ships gives
      them ``Entity`` values of ``<namespace>.<app>`` on ``kirocrew.app.*``
      metrics (the namespace is all before the last ``.``); a destination is sent
      such a value only when its namespace is listed here, and ``private`` (with
      ``entity_version`` ``private`` too) otherwise.  Points left with the same
      attributes are merged into one, so the destination sees one ``private``
      series.  Empty, the default, names nothing: a destination that says nothing
      gets ``private``.  The local sink and the operator's own
      ``telemetry.otlp_endpoint*`` entries are not governed by this field and keep
      the names.  Nothing is hidden while no registry row declares
      ``appNamespace``.

    All of them are enforced by an exporter WRAPPER the core builds
    (``metrics/destination_filter.py``), outside this descriptor: a destination
    declares the narrowing, the core performs it, and the wrapper rebuilds the
    batch rather than mutating SDK objects another exporter also reads.

    ``headers_env``, ``temporality`` and ``process_env_credentials`` describe how
    THIS destination's exporter is built, for a destination declared as data (a
    ``telemetry.otlp_endpoints`` entry) rather than in code with a ``session``.
    They exist because a ``requests.Session`` per entry would be built on every
    egress-posture read, which must stay cheap:

    - ``headers_env`` -- header name -> ENVIRONMENT VARIABLE name. The core reads
      each variable when it builds the exporter, so the value never sits on this
      descriptor or in a config file. A variable that is unset or blank refuses
      the destination: it gets no reader, and nothing else changes. There is no
      field for a literal header value, so no credential has to be written into
      ``config.json``.
    - ``temporality`` -- ``""`` (default) builds the reader exactly as the core
      always has (``metrics.temporality.otlp_preference``); ``"delta"`` and
      ``"cumulative"`` pin every instrument kind for this reader only, so
      ``OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE`` cannot move it.
    - ``process_env_credentials`` -- ``True`` (default) leaves the exporter's own
      fallbacks in place: with no headers of its own it sends the process-wide
      ``OTEL_EXPORTER_OTLP_METRICS_HEADERS`` / ``OTEL_EXPORTER_OTLP_HEADERS``, and
      with no ``session`` it may load the OTel credential-provider session. That
      is what ``telemetry.otlp_endpoint`` and a destination built in code always
      got. ``False`` builds the exporter so neither fallback can apply: the
      destination sends only the headers it declared. Every
      ``telemetry.otlp_endpoints`` entry is ``False``, so a credential meant for
      one collector does not reach another host the operator added later.
    """

    name: str
    endpoint: str
    signals: "frozenset[str]"
    session: Optional[Any] = None
    allow: "Optional[frozenset[str]]" = None
    point_attributes: "Mapping[str, str]" = MappingProxyType({})
    resource_allow: "Optional[frozenset[str]]" = None
    headers_env: "Mapping[str, str]" = MappingProxyType({})
    temporality: str = ""
    process_env_credentials: bool = True
    named_entity_namespaces: "frozenset[str]" = frozenset()


class FeedbackTrackerProvider(Protocol):
    """Where the gateway sends a user to file a problem report.

    The dashboard's **Report a Problem** flow (and ``kirocrew doctor``) collects
    a redacted diagnostics bundle and offers a new-issue link the user opens with
    the bundle attached. The public build points that link at the public GitHub
    repository's bug-report form, pre-filled from the bundle. An edition may run
    where that repository is unreachable, and then the one button a user is given
    after hitting a wall dead-ends. This seam retargets it. It is the backend
    half of the dashboard's ``setFeedbackTracker`` seam (the frontend-built links
    live there; this one is built by the gateway because it carries facts only
    the gateway knows).

    REPLACE-capable, like ``TipsProvider``: a supplied URL takes over from the
    public pre-filled link rather than being merged into it, because the public
    link's query string (``template=bug_report.yml``, ``labels=``, the form's
    field ids) is GitHub's and would be meaningless appended to another tracker.
    """

    def report_issue_url(
        self, bundle: "BundleResult", note: str, *, prefill: bool
    ) -> Optional[str]:
        """The new-issue URL for *bundle*, or ``None`` to keep the public one.

        WIRED: ``diagnostics._tracker_issue_url``, called once per bundle for
        the dashboard's link (``BundleResult.github_issue_url``) and once per
        ``kirocrew doctor`` print (``terminal_issue_url``). ``None`` (the public
        Default) leaves today's behaviour byte-for-byte.

        *bundle* carries the facts a report wants: ``filename``,
        ``total_redactions``, ``path_collapses`` (host-name and login
        replacements included) and ``provenance`` (release, channel). Never put
        ``bundle.zip_path`` in the URL: it sits under the data home and leaks
        the OS login. *note* is the user's free text, untrusted; percent-encode
        it or leave it out.

        *prefill* says which surface the link is for. ``True`` is the dashboard,
        which renders the URL from a JSON field no redactor scans, so a long
        pre-filled query is fine. ``False`` is a terminal print: that text gets
        selected into chat and relayed by agents, and ``redact_exfiltration_urls``
        replaces any URL whose query is 200 characters or longer, so keep the
        query short or empty there.

        Read through ``safe_context_call`` at the call site. Diagnostics catches
        ``PlatformCompositionError``, logs a warning and omits the issue link
        while keeping the bundle usable, without a standalone fallback. Any other
        error, a non-string or an empty string degrades to the public link.
        v1 addition (no ``CONTRACT_VERSION`` bump).
        """
        ...


class AcceptanceCheckProvider(Protocol):
    """The edition's checks behind ``kirocrew acceptance-check`` (``edition_check``)."""

    def run_acceptance_check(self, check: str, ref: str) -> int:
        """Print the JSON report for *check* about *ref* and return the exit code.

        WIRED: the ``acceptance-check`` branch of ``kiro_crew.cli.main``. Exit codes
        and report: platform-context.md, "Acceptance check command". v1 addition
        (no ``CONTRACT_VERSION`` bump).
        """
        ...


class RemoteSignInProvider(Protocol):
    """The sign-in the gateway presents to a remote (``url``) MCP server."""

    def provider_for(self, url: str) -> "Optional[SignInProvider]":
        """The provider that mints a bearer for *url*'s exact endpoint, or ``None``.

        WIRED: ``kiro_crew.mcp_gateway.remote_sign_in.provider_for``, read by the
        remote resource holder for every connect. Match on
        :func:`kiro_crew.mcp_gateway.remote_sign_in.url_key` (scheme and host
        case-folded, port, path and query exact). The public Default returns
        ``None``: the holder then presents the entry's own ``headersHelper``
        bearer, and refuses a server with neither. v1 addition (no
        ``CONTRACT_VERSION`` bump).

        The returned ``SignInProvider`` may set ``account``: an async read of a stable,
        non-secret name for the account its next mint signs in as. The gateway shares one
        upstream session per server across agent runtimes only for a provider that sets
        it, and starts a new session when the name changes; without it each runtime keeps
        its own bridge.
        """
        ...


@dataclass(frozen=True)
class BrowserCredentialTarget:
    """The browser :meth:`BrowserCredentialProvider.cookies` is filling.

    ``kind`` is always ``"kiro_chromium"`` when the provider is called (the core
    never asks for the person's own Chrome or Edge); ``headless`` says whether it
    has a window; ``reason`` is ``"start"`` (a launch or relaunch),
    ``"source_changed"`` (an agent navigation found
    :meth:`BrowserCredentialProvider.fingerprint` or ``browser.credentials``
    changed since the last apply), ``"context"`` (a chat's new browser context),
    ``"navigate"`` (the optional ``sign_in_for_origin`` is asked because the agent's
    own navigate was sent to a sign-in host) or ``"renew"`` (the page sent itself
    there, for example when the site's own sign-in ran out) or ``"page_request"``
    (a page's own request named another origin, through the optional
    ``page_request_origin``). ``start_url``, only with ``"page_request"``, is
    the page on that origin the sign-in was sent from (``https://host/path``, no
    query), or ``""``: start the sign-in there rather than at the origin's root, which
    an API host behind a gateway answers with a 403 that redirects nowhere.
    """

    kind: str
    headless: bool
    reason: str
    start_url: str = ""


class BrowserCredentialProvider(Protocol):
    """Session cookies for Kiro's own Chromium.

    Kiro's Chromium starts with an empty profile, so a site behind a sign-in the
    agent cannot perform is a login wall. An edition that already holds the user's
    session for its own sites supplies it here. WIRED:
    ``browser_harness.supervisor.HarnessSupervisor`` (the gateway, outside every
    sandbox) calls it at each start of Kiro's Chromium and before an agent
    navigation when :meth:`fingerprint` or the settings changed, or a cookie it
    supplied has reached its ``expires``, then writes the
    cookies with CDP ``Storage.setCookies`` on the gateway's own connection to the
    browser -- never through the agent's ``browser`` tool -- before the daemon (and
    so any agent op) is up. Never called for the person's own Chrome or Edge.

    OPT-IN: nothing but :meth:`name`, :meth:`default_settings` and
    :meth:`fingerprint` is called while ``browser.credentials.enabled`` is off, and
    a cookie from :meth:`cookies` is set only when its domain is in BOTH
    :meth:`domains` and ``browser.credentials.domains`` (the two lists scope this
    bulk pull, not ``sign_in_for_origin`` below). A provider that reads a file should use
    ``browser_harness.credential_files`` (``read_source_file``,
    ``source_fingerprint``) and raise its ``CredentialSourceError``: a missing or
    refused file then reads as a status, not a failure.

    :meth:`domains`, :meth:`cookies` and :meth:`status` run in a worker thread,
    bounded at 15 s each
    (``browser_harness.credentials.PROVIDER_TIMEOUT_SECS``); blocking I/O is fine
    there. :meth:`fingerprint` runs in a worker thread bounded at 2 s.
    :meth:`name` and :meth:`default_settings` may be read on the gateway's event
    loop (an apply and a navigation's re-pull check ask for
    them), so they must answer from memory: return constants, never do I/O.
    A raise or a timeout is reduced to a fixed reason code and the browser starts
    without the cookies: never put a secret in an exception message, and never
    log a value yourself.

    OPTIONAL ``sign_in_hosts() -> Sequence[str]`` and ``sign_in_for_origin(target,
    origin, sign_in_url, *, site_cookies) -> Mapping[str, Any]``: not members of
    this Protocol, so a provider without them (the public Default has neither)
    still satisfies it; the gateway reads them with ``getattr``, and both must be
    callable. v1 addition (no ``CONTRACT_VERSION`` bump). WIRED:
    ``browser_harness.sign_in_guard``, on Kiro's Chromium with the same opt-in as
    the cookies. ``sign_in_hosts()`` names the EXACT hosts of the sign-in service;
    answer it from memory. Requests to those hosts go on (the bulk :meth:`cookies`
    may seed the browser's own session there, both domain lists permitting). When a
    tab's main frame is sent there for a site, the gateway holds that one bounce
    (unless it leaves a sign-in host's own page, is the agent's own navigate there,
    is a form post, or that site was asked about within 30 s, when it goes on
    unasked) and calls ``sign_in_for_origin`` in a worker thread bounded at 15 s
    (``budgets.SIGN_IN_PROVIDER_S``): *origin* is ``https://host[:port]`` of that
    site. It is NOT checked against :meth:`domains` or ``browser.credentials.domains``
    and need not be a host the agent asked for: a page may have moved the tab there,
    a redirect may have led there, or a page's request may have named it. So
    ``sign_in_for_origin`` MUST refuse (``refused``) an origin its own sign-in
    service does not serve; the gateway keeps only the sign-in-host fence, ``https``,
    the caller's URL gate, the governance ceiling and the switch. *sign_in_url* is
    the intercepted URL, or EMPTY for a page's own request (below), with
    ``target.reason == "page_request"``: start the sign-in at *origin* itself. When
    the answer signs, the bounce is dropped and the page opened again; any other
    answer lets the bounce go on to the sign-in host, so the browser signs in with
    its own session. *site_cookies* the site's own
    ``{"name", "value"}`` pairs for that host. Answer ``{"ok": True, "cookies":
    [...]}`` with the cookies the SITE sets for that one origin (``domain`` absent
    or exactly its host; any other is dropped), or ``{"ok": False, "reason": code,
    "message": text}`` with ``code`` one of ``not_signed_in``,
    ``device_check_failed``, ``signer_missing``, ``signer_timeout``, ``refused`` or
    ``other``. Refuse a sign-in whose last hop is not *origin*'s host, except that an
    ``ok`` answer may add ``"landing": url``: the ``https`` URL a sign-in whose
    result is a one-time value in the URL (not a cookie) ends on, for the browser to
    open, with ``cookies`` then possibly empty. The gateway opens it only on
    *origin*'s host, a host the tab's op asked for or the page the tab showed before
    it moved, and only when the caller's URL
    gate passes, and never writes it to the audit log. A raise or a timeout is a fixed
    code; never put a secret in an exception or the message.

    OPTIONAL ``page_request_origin(sign_in_url) -> Optional[str]``, read with
    ``getattr`` like the two above; absent, nothing changes. A page's own ``fetch``
    or XHR to a sign-in host goes on and signs nothing. With this method, the gateway hands
    it that request's URL and expects the bare ``https://host`` origin the URL would
    sign in (the API host a console calls), or ``None``. Parse it from memory; never
    fetch it. The gateway then signs that origin only when it passes every check
    above plus the caller's URL gate, whichever page named it. It then calls
    ``sign_in_for_origin`` with ``target.reason == "page_request"`` and an EMPTY
    *sign_in_url*: start the sign-in at *origin* itself, or at ``target.start_url``
    when it is not empty (the URL on *origin* that request was redirected from, path
    and no query). With this method present,
    the gateway also signs a host the tab's main frame moved to by itself, and
    calls ``sign_in_for_origin`` with ``target.reason == "page_request"`` and the
    URL whenever a script sent the tab to the sign-in host itself, or a host in
    neither :meth:`domains` nor ``browser.credentials.domains`` answered with its
    own 3xx (that host wrote the URL). Only a listed host's own 3xx URL comes plain;
    without this method, a host off the lists is never signed.

    OPTIONAL ``sign_in_hop(hop_url) -> Optional[str]``, read with ``getattr`` and
    used only beside ``sign_in_hosts`` and ``sign_in_for_origin``; absent, nothing
    changes. The gateway asks it, in a worker thread bounded at 15 s, for one step
    at the sign-in service: a main-frame ``GET`` to a sign-in host the background
    signer did not sign, named by a sign-in host's own server redirect or reached by
    the site's own move. Answer the callback URL that step would redirect to, or
    ``None``; sign only a step your service would finish for the browser, and never
    log the callback. The tab is redirected there only when it is ``https`` on one of
    the step's hosts (for a site's own move, only that site) and passes the caller's
    URL gate (``browser_harness.sign_in_hop``).

    OPTIONAL ``sign_in_fetch(url, origin) -> Optional[str]``, read the same way and
    used only beside ``sign_in_hop``: the body your sign-in host would answer the page
    at *origin*'s own ``fetch`` or XHR ``GET`` of *url* with, or ``None``. The gateway
    asks only when *url* carries one ``https`` ``redirect_uri`` on *origin*'s own host;
    answer only a result issued to that host, and never log it. It is served ``200``,
    readable by *origin* only.

    The agent must not be able to read whatever this provider reads from. The
    provider runs in the gateway, so its own files need no sandbox access; the
    edition keeps them HIDDEN with its own ``SandboxPolicy`` / ``SecurityOverlay``
    paths. The core never widens a sandbox scope for it.
    """

    def name(self) -> Optional[str]:
        """A short display name ("Company sign-in"), or ``None`` for no provider.

        ``None`` (the public Default) disables every other method: they are not
        called. Shown as ``credentials.provider`` in ``GET /api/browser/status``.
        """
        ...

    def domains(self) -> Sequence[str]:
        """The host names this provider serves (``"example.com"``).

        Each covers itself and its subdomains. A cookie whose domain is not one of
        these, or under one, is dropped. A single label, an IP literal,
        a wildcard or a host with a port is ignored as a declaration.
        """
        ...

    def cookies(self, target: BrowserCredentialTarget) -> Sequence[Dict[str, Any]]:
        """The cookies to set, in CDP ``Network.CookieParam`` shape.

        Each needs string ``name``, ``value`` and an explicit ``domain``; ``path``
        (default ``/``), boolean ``secure`` and ``httpOnly``, and ``sameSite``
        (``Strict|Lax|None``) are optional. A cookie whose ``expires`` (unix
        seconds) has passed, or with a control character or a non-boolean flag, is
        dropped, not the batch. Each is set as a SESSION cookie (``expires``
        removed, so nothing reaches the profile on disk and it is gone when the
        browser closes). The gateway remembers ``expires`` in memory and deletes
        the cookie from the browser once it passes, and deletes one that a later
        call that succeeded leaves out. Raise
        ``browser_harness.credential_files.CredentialSourceError`` for a missing or
        refused source: it becomes the status code, ``needs_refresh`` for a
        missing one.
        """
        ...

    def fingerprint(self) -> Optional[str]:
        """A short string that changes whenever the source changes, or ``None``.

        Called before every agent navigation, bounded at 2 s, so it must be cheap:
        a file's ``stat`` (``credential_files.source_fingerprint``), never a read.
        A changed value re-pulls :meth:`cookies` into the live browser before the
        page loads; ``None`` means "cannot tell" and nothing is re-pulled.
        """
        ...

    def status(self) -> Optional[Dict[str, Any]]:
        """The source's own state for Settings, read after each apply. Never a value.

        ``needs_refresh`` (bool: the person should re-run the sign-in) and
        ``message`` (edition-authored, shown as-is, at most 200 printable
        characters). Other keys are ignored. ``None`` for none.
        """
        ...

    def default_settings(self) -> Dict[str, Any]:
        """Edition defaults for an UNSET ``browser.credentials`` key.

        ``{"enabled": bool, "domains": [...]}``; either may be omitted. A value the
        owner set always wins. ``{}`` leaves the core default: off, no domains.
        """
        ...


#: The one :class:`ProviderAction` kind: the user must sign in before the
#: provider can run. The dashboard renders it as a button with ``label``.
PROVIDER_ACTION_LOGIN = "login"


@dataclass(frozen=True)
class ProviderAction:
    """A step the user can take to make an unavailable provider available.

    ``kind`` is :data:`PROVIDER_ACTION_LOGIN`; ``label`` is the button text.
    """

    kind: str
    label: str


@dataclass(frozen=True)
class ProviderStatus:
    """What a provider's ``check()`` answers: can it run now, and if not, why.

    ``reason`` is a short sentence the dashboard shows beside an unavailable
    provider. ``label`` is the provider's display name; empty means "show the
    ``name``". ``action`` is set when the user can fix it themselves, for example
    a hosted provider that needs a sign-in first.

    ``error`` is set by core alone, when the check itself timed out or raised:
    the dashboard shows an error notice for it rather than a prerequisite. A
    provider's own ``check()`` cannot set it.
    """

    available: bool
    reason: Optional[str] = None
    label: str = ""
    action: Optional[ProviderAction] = None
    error: bool = False


@dataclass(frozen=True)
class AudioChunk:
    """One piece of synthesized audio from :meth:`TtsProvider.synthesize`.

    ``mime`` is ``audio/mpeg`` or ``audio/wav``, the two the dashboard already
    plays. ``sentence`` is the text this chunk speaks, when the provider knows it.
    """

    audio: bytes
    mime: str
    sentence: str = ""


@dataclass(frozen=True)
class ProviderVoice:
    """One voice a :class:`TtsProvider` offers, as its optional ``voices()`` lists it.

    ``id`` is what ``voice_reply.voice_id`` stores and ``voice_config["voice"]``
    carries back unchanged: at most 200 printable characters, with no space at
    either end, or the voice is left out and Settings says the list is not whole. ``name`` is the
    provider's own display name, ``language_code`` a BCP-47 tag, ``gender`` a word the
    picker shows the first letter of, or empty.
    """

    id: str
    name: str = ""
    language_code: str = ""
    gender: str = ""


class SttStreamSession(Protocol):
    """A live dictation session from :meth:`SttProvider.open_stream`.

    The shape the on-device streaming helper already has, so core drives an
    edition session with the same loop: ``start()`` answers ``None`` or a reason
    it could not start; ``feed()`` takes 16 kHz mono Int16 PCM and answers False
    once the session stops accepting audio; ``events()`` yields
    ``{"type": "partial"|"final", "text": str}`` or ``{"type": "error",
    "message": str, "code": str}``, where ``code`` is optional and core relays it
    only when it is one of ``stt_stream.RELAYED_SESSION_ERROR_CODES`` (any other
    code, or none, reaches the client as ``stt_session_failed``). A provider that
    cannot go on for want of a sign-in names ``stt_provider_unavailable``: its
    ``message`` is then the reason shown, with what to sign in to as an optional
    ``account``. When ``start()`` answers a reason or ``feed()`` takes no more audio,
    core asks ``check()`` for the two; ``finish()``
    ends the input so the trailing finals arrive;
    ``close()`` releases everything and is idempotent.
    """

    async def start(self) -> Optional[str]: ...

    async def feed(self, pcm: bytes) -> bool: ...

    def events(self) -> Any: ...

    async def finish(self) -> None: ...

    async def close(self) -> None: ...


class SttProvider(Protocol):
    """One edition-supplied speech-to-text recogniser.

    ``name`` is the value ``stt.provider`` stores to select it. It must not be a
    built-in name, a retired one or ``off``; boot refuses a context that tries
    (``speech_providers.validate_speech_registry``).

    WIRED: ``transcribe.transcribe_audio`` calls :meth:`transcribe_file`,
    ``transcribe.availability_detail`` and the STT capability list call
    :meth:`check`, and ``/api/ws/stt`` calls :meth:`open_stream` when
    ``streaming`` is true. A built-in name never reaches any of them.

    A provider that identifies languages among ``stt.transcribe_languages`` may
    also set an optional ``identifies_languages = True``. Core then offers the
    mixed-language picker for it; the provider reads the candidates from
    ``stt_config.transcribe_language_identification`` itself.

    :meth:`transcribe_file` gets the clip as it was recorded (webm from the
    dashboard, ogg/Opus from Slack). A provider that reads only 16 kHz mono 16-bit
    PCM WAV may set an optional ``needs_pcm_wav = True``. Core then converts any
    other clip with its own audio decoder and passes the copy; with no decoder, a
    container that decoder does not recognize by file suffix, or a clip over
    ``transcribe._MAX_AUDIO_SECS`` (an hour), the transcription fails without
    calling the provider.

    A streaming provider whose backend decides how long one session runs may set
    an optional ``owns_session_limit = True``. Core then applies no duration cap
    to its sessions and advertises no ``max_duration_ms``: the backend's limit is
    the only one, so it can change without a client release. When the backend
    ends a session at its limit, the provider emits ``{"type": "error", "code":
    "stt_max_duration_exceeded"}`` and the dashboard shows its length-limit
    message. Such a provider must bound its own I/O (connect and read timeouts),
    since no core deadline will end a session whose backend stops answering.
    Without the attribute, core's ``_MAX_STREAM_DURATION_SECS`` applies as it
    does to the built-in providers.

    Core may call any method from any event loop. A provider must not keep a
    loop-bound client (an aiohttp or httpx session) across calls: it creates one
    per call or keeps one per loop.
    """

    name: str
    #: Whether the provider may join a live ``stt_stream`` session.
    streaming: bool

    async def check(self, stt_config: Any) -> ProviderStatus:
        """Whether this provider can run now, and why not when it cannot."""
        ...

    async def transcribe_file(self, audio_path: str, stt_config: Any) -> Optional[str]:
        """Recognise one recorded clip; ``None`` on failure, ``""`` for silence."""
        ...

    def open_stream(self, stt_config: Any) -> SttStreamSession:
        """Open a streaming session. Called only when ``streaming`` is true."""
        ...


class TtsProvider(Protocol):
    """One edition-supplied text-to-speech engine.

    ``name`` is the value ``voice_reply.provider`` stores to select it. It must
    not be a built-in name; boot refuses a context that tries.

    WIRED: ``voice_reply.synthesize_speech`` and the dashboard's
    ``/api/voice/synthesize`` call :meth:`synthesize`; ``voice_reply.is_available``
    and the voice capability list call :meth:`check`. Core redacts the text
    before :meth:`synthesize` sees it.

    ``voice_config`` is a dict of strings: ``provider``, ``voice`` (the voice the
    user chose, or ``Ruth`` when none was chosen: a provider that does not list it for
    the language speaks with its own default), ``rate``, ``pitch``, ``system_voice`` and
    ``language_code``. It carries no engine: ``voice_reply.engine`` is a Polly setting, so a provider with
    several engines picks the one its voice needs. :meth:`check` may get ``provider`` alone.

    A provider that lets the user choose a voice may define an optional
    ``async voices(voice_config)`` answering a list of :class:`ProviderVoice`. Core
    serves them at ``/api/voice/voices`` and Settings then shows a Voice picker for
    it. The provider applies ``voice_config["language_code"]`` itself, since it knows
    which of its voices speak a tag; for a tag none of them speaks it answers all of
    them, so the picker is never a dead end. Core serves the first 500 entries, and
    Settings says so when there are more. A list that
    cannot be read raises; an empty one means there is no voice to choose. Settings
    matches a saved voice to a listed ID exactly.

    A provider whose backend refuses the chosen voice raises an exception whose
    ``code`` is ``"voice_rejected"``, except for ``Ruth`` as above. The dashboard then
    says so. It must not retry the refused text with another voice. Choosing another
    voice up front, for text in a script the chosen one cannot read, stays the
    provider's decision.

    The loop rule on :class:`SttProvider` applies here too.
    """

    name: str

    async def check(self, voice_config: Any) -> ProviderStatus:
        """Whether this provider can run now, and why not when it cannot."""
        ...

    def synthesize(self, text: str, voice_config: Any) -> Any:
        """Speak *text*, yielding :class:`AudioChunk` values (an async iterator)."""
        ...


@dataclass(frozen=True)
class Transcript:
    """What the person said, in their words. A ``final`` one is settled."""

    text: str
    final: bool


@dataclass(frozen=True)
class UtteranceEnd:
    """The person's turn ended. Only from a provider with ``ends_utterances``."""


@dataclass(frozen=True)
class Speech:
    """Mono 16-bit audio for one ``say``. ``text``, on the first piece alone, is all the
    words about to be heard: core plays the audio only when they are the sentence it sent."""

    say_id: str
    text: str
    pcm16: bytes
    sample_rate: int


@dataclass(frozen=True)
class SpeechEnd:
    """One ``say`` is over: ``done``, or ``interrupted`` when the backend stopped it by itself."""

    say_id: str
    reason: str = "done"


@dataclass(frozen=True)
class Ended:
    """The session is over. ``code`` is a short fixed word, ``message`` no transcript. Every
    code but ``done`` is a failure: after ``end_audio()`` words may then be missing."""

    code: str
    message: str = ""


DuplexEvent = Union[Transcript, UtteranceEnd, Speech, SpeechEnd, Ended]

#: What :meth:`DuplexSession.start` answers for a refusal the page has words for. Settings has
#: a step left, or the account could not be read again.
DUPLEX_NOT_READY = "duplex_not_ready"
#: The person's own account may not use the service.
DUPLEX_NO_PERMISSION = "duplex_no_permission"
#: The service took no session, or did not answer.
DUPLEX_NO_ANSWER = "duplex_no_answer"
#: The person's account has not answered an earlier start yet: its own program may wait for a sign-in.
DUPLEX_ACCOUNT_WAITS = "duplex_account_waits"
#: The person's account has as many sessions open as the service lets it.
DUPLEX_TOO_MANY = "duplex_too_many"


class DuplexSession(Protocol):
    """One open voice session. Core sends the next ``say`` only once the last one ended.
    ``close()`` keeps no audio and no text, and is safe to call twice."""

    async def start(self) -> Optional[str]:
        """``None``, or why the session cannot start: a ``DUPLEX_*`` word, or any other text,
        which reaches nobody."""

    async def send_audio(self, pcm16_16k: bytes) -> bool:
        """The microphone, 16 kHz mono. False once the session takes no more."""

    async def say(self, say_id: str, text: str) -> None:
        """Read one sentence, already redacted, as written."""

    async def interrupt(self) -> None:
        """Stop all speech asked for so far."""

    async def end_audio(self) -> None:
        """The microphone ended: settle what was heard as final transcripts, then end
        ``events()``. Core waits a few seconds for that, and closes."""

    def events(self) -> AsyncIterator[DuplexEvent]: ...

    async def close(self) -> None: ...


class DuplexProvider(Protocol):
    """One edition-supplied backend that hears the person and speaks in one session.

    WIRED: the desktop agent's voice socket (``dashboard.duplex_voice``), only after the
    owner picked ``name`` in Settings. The agent stays the one that thinks: speech that is
    no ``say``, or whose words are not the sentence core sent, is never played. Login,
    transport and session limits stay behind this interface.

    It may also have an optional ``learn_more_url``: an https address of at most 300
    characters, a page on what it does with what it hears. Settings links to it before the
    owner picks; boot refuses the registry for one that is anything else.
    """

    name: str
    #: One plain sentence, at most 200 characters: where the sound goes and what is kept.
    #: Settings shows it before the owner picks; without one, boot refuses the registry.
    description: str
    #: True: the backend ends a turn (``UtteranceEnd``). False: core's silence does.
    ends_utterances: bool

    async def check(self, stt_config: Any) -> ProviderStatus: ...

    def open_session(self, stt_config: Any) -> DuplexSession: ...


class SpeechProviderRegistry(Protocol):
    """The edition's extra speech providers and its default choice.

    ADD-only: a registered provider joins the built-in set and can never shadow
    a built-in name or ``off``. A colliding or duplicate name, or a default that
    names no known provider, fails boot with ``PlatformCompositionError``.
    Providers come only from the composed context, never from config strings, so
    config can SELECT a registered provider but cannot load code.

    WIRED (through ``kiro_crew.speech_providers``): the ``stt.provider`` valid
    set and absent-key default in the config loader, and the
    ``voice_reply.provider`` valid set and absent-key default in
    ``voice_reply.resolve_configured_provider``. A stored value always wins over
    ``default_stt()`` / ``default_tts()``; the edition default applies only when
    the key is absent. An invalid stored value keeps today's fallback (STT fails
    closed to ``off``, TTS falls back to the built-in default), so an edition
    default is never reached because a value was mistyped.

    The Default registers nothing and answers ``None`` for both defaults, so a
    standalone install has the same valid sets, defaults and messages as before
    the seam existed. An edition may also have an optional ``duplex_providers()``, a
    tuple of :class:`DuplexProvider`. Core reads it once, at boot, and keeps that tuple for the
    life of the process (``speech_providers.duplex_providers``). v1 addition (no ``CONTRACT_VERSION`` bump).
    """

    def stt_providers(self) -> Tuple[SttProvider, ...]: ...

    def tts_providers(self) -> Tuple[TtsProvider, ...]: ...

    def default_stt(self) -> Optional[str]:
        """The ``stt.provider`` an absent key resolves to; ``None`` = core default."""
        ...

    def default_tts(self) -> Optional[str]:
        """The ``voice_reply.provider`` an absent key resolves to; ``None`` = core default."""
        ...


#: What a decision-model entry's ``check()`` answers (:class:`DecisionModelOffer`).
#: Offered: the entry is listed and can be picked.
DECISION_MODEL_OFFERED = "offered"
#: Not available, shown: the entry is listed with its reason and cannot be picked.
DECISION_MODEL_UNAVAILABLE = "unavailable"
#: Not available, hidden: the entry is not listed at all.
DECISION_MODEL_HIDDEN = "hidden"

#: Where an entry sits in the Decision model list: above the built-in models, or
#: after them and before "No model". Entries keep registration order within each.
DECISION_MODEL_FIRST = "first"
DECISION_MODEL_LAST = "last"


@dataclass(frozen=True)
class DecisionModelOffer:
    """One answer of a :class:`DecisionModelEntry` ``check()``.

    ``state`` is one of the three ``DECISION_MODEL_*`` states; anything else reads
    as hidden. ``reason`` is the short line the list shows under an entry that is
    not available. ``action`` is one step the owner can take about it; only a
    sign-in step (:data:`PROVIDER_ACTION_LOGIN`) is defined, and taking it never
    picks the entry.
    """

    state: str
    reason: str = ""
    action: Optional[ProviderAction] = None


@dataclass(frozen=True)
class DecisionCall:
    """What core tells an entry's provider about the one decision it is asked.

    Passed as the ``call=`` keyword of ``ask``, to a registered entry's provider
    only. ``point`` is the decision point's name (``"skills.select"``), so a
    provider can refuse or pause one kind of decision. ``time_left_s`` is what is
    left of this decision's budget when ``ask`` is called: the configured
    ``timeout_ms`` or a caller's shorter wait, less the time core already spent.
    Core ends the decision at that limit whatever the provider does.
    """

    point: str
    time_left_s: float


class DecisionRefused(Exception):
    """Raised by an entry's provider to refuse one decision: nothing was sent.

    ``reason`` is one short word a reader can count: a lowercase slug of letters,
    digits and ``-``, at most 32 characters (``"signed-out"``). Core writes it on
    the decision row as ``error: "refused:<reason>"``, and anything that is not
    such a slug as ``refused:unspecified``. A real failure stays ``error:
    "provider"``, so the two can be counted apart. The decision then uses the
    caller's built-in rule, as after any failure.
    """

    def __init__(self, reason: str = "") -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class DecisionModelEntry:
    """One decision model an edition adds to the Decision model list in Settings.

    ``id`` is what the owner-only provider route takes as ``preset`` and the id a
    fleet policy names in the ``providers`` allow list of ``capabilities.decisions``.
    It is a lowercase slug and never a built-in id; boot refuses a context that
    tries (``decision_models.validate_registry``). The route stores the address
    ``edition://<id>``, which it builds itself, so the owner's consent is recorded
    for this entry alone and no other model's consent is carried to it.

    ``label`` and ``description`` are the entry's name and the line under it.
    ``consent_text`` says what is sent and where; the list shows it before the pick
    and while the entry is in use. ``policy_endpoint`` is the ``https://`` address of
    the host a decision reaches: the ceiling's ``endpoints`` list is asked about that
    host and its ``models`` list about ``model``. That host is the entry's alone: an
    address written by hand that names it is never sent to, so a policy that allows
    the host for the entry allows nothing else there. ``model`` is the id every
    decision uses, whatever a config file says. It is a letter or digit, then
    letters, digits, dots, dashes and underscores, 64 characters at most
    (``decision_model_id.MODEL_ID_RE``, the rule the gate holds every model id to):
    boot refuses any other, so no ``:`` and no ``/``. ``timeout_ms`` is at most
    ``decision_models.MAX_TIMEOUT_MS``, the longest a built-in model takes.

    ``latency_ms`` and ``max_in_flight`` declare the entry's speed, the way a
    built-in provider declares its own: the typical answer time in milliseconds (1
    to the entry's ``timeout_ms``) and how many requests it takes at once without
    queueing them (1 to ``decision_models.MAX_IN_FLIGHT``). A caller that adapts to
    the provider reads them through ``gate.capabilities()`` and never the entry's
    name: the browser and the desktop agent ask a provider whose ``latency_ms`` is
    above their own 500 ms wait nothing that waits on it. An
    entry that leaves them out is read as 1000 ms and one request, as every entry was
    before these fields existed; only a value it does declare is checked at boot.

    ``provider(provider_config, model)`` builds the provider for one decision.
    *model* is always this entry's ``model``. Core then awaits ``ask(state,
    questions, call=DecisionCall(point, time_left_s))``, which returns every answer
    or raises. **The provider is the gate on each decision.** It must refuse, by
    raising :class:`DecisionRefused` with a reason word, whenever it does not know
    that the entry is still allowed: the first decisions after a restart included,
    because core does not run ``check`` at start. Core turns the refusal into the
    built-in rule for that decision, writes the reason word on the decision row and
    logs only the exception's class, so none of them carries decision text.

    ``check`` says whether the entry is offered now. Core awaits it only on an
    owner's action in the Decisions settings: when the owner opens them, picks this
    entry or turns consent on for it. Never for a decision, never at start and
    never for an entry the fleet policy refuses. It is bounded and fail-closed: a
    check that raises, cancels itself or takes longer than
    ``decision_models.CHECK_TIMEOUT_SECS`` reads as hidden. When two checks of one
    entry overlap, the one that started last gives the answer. A not-available
    answer stops the entry in this process until a later check answers offered, and
    for at most ``decision_models.STOP_LAPSE_SECS`` (ten minutes): after that the
    provider is the gate again, so one slow or failed check cannot keep a working
    entry off. The loop rule on :class:`SttProvider` applies to ``check`` too.

    WIRED through ``kiro_crew.decision_models``: ``GET`` and ``PUT
    /api/decisions/provider``, ``PUT /api/decisions/consent``, ``provider.select``,
    ``capability.provider_id`` and ``gate._consented_for``. v1 addition (no
    ``CONTRACT_VERSION`` bump).
    """

    id: str
    label: str
    description: str
    consent_text: str
    policy_endpoint: str
    model: str
    provider: Callable[[Any, str], Any]
    check: Callable[[], Awaitable[DecisionModelOffer]]
    position: str = DECISION_MODEL_LAST
    #: The ``provider.timeout_ms`` written when the entry is picked.
    timeout_ms: int = 1000
    #: Declared typical answer time in milliseconds, 1 to ``timeout_ms``.
    latency_ms: "int | None" = None
    #: Declared requests taken at once without queueing, 1 to 8.
    max_in_flight: "int | None" = None


class DecisionModelRegistry(Protocol):
    """The decision models an edition adds to the built-in ones.

    ADD-only: an entry joins the built-in models and can never shadow one. Entries
    come only from the composed context, never from config strings, so config can
    SELECT a registered entry but cannot load code. The Default registers nothing,
    so a standalone install has the same list, the same routes and the same
    decisions as before the seam existed.
    """

    def entries(self) -> Tuple[DecisionModelEntry, ...]: ...


class TelemetryProvider(Protocol):
    """Backend telemetry sink + the frontend RUM config blob.

    Public default = no-op; ``frontend_rum_config`` returns ``None`` so the
    SPA's RUM shim stays disabled.  The companion records events and returns the
    Cognito/RUM config the internal frontend host consumes.
    """

    def record_event(self, event_type: str, data: dict) -> None: ...

    def frontend_rum_config(self) -> Optional[dict]: ...

    def otlp_destinations(self, cfg: "TelemetryConfig") -> Sequence[OtlpDestination]:
        """OTLP collectors this edition sends telemetry to (WHERE, never WHAT).

        WIRED: ``metrics/provider.py::_otlp_destinations`` calls this once per
        recorder build — after the consent gate, before any reader is
        constructed — and builds one ``PeriodicExportingMetricReader`` per
        returned destination that names ``"metrics"`` in its ``signals``,
        ALONGSIDE (never instead of) the built-in local JSONL reader.  An empty
        sequence means local-only, with no network egress.

        The public default returns one destination per configured entry:
        ``telemetry.otlp_endpoint`` first when it is a non-empty string (with no
        narrowing, byte-identical to the endpoint-only exporter this replaced),
        then each enabled ``telemetry.otlp_endpoints`` entry
        (``metrics/otlp_endpoints.py``), then the built-in ``kiro-telemetry``
        destination (``metrics/kiro_export.py``) once its privacy notice is
        acknowledged.  Nothing when none of these applies.

        An edition that overrides it and should keep the operator's entries
        returns ``metrics.otlp_endpoints.config_destinations(cfg)`` first and its
        own destinations after; an override that does not call it drops them.  A
        destination returned here from code is not config, so config cannot remove
        or turn it off: that is how a build ships a collector that is on by
        default and locked.  It still obeys every gate below, and the Privacy
        panel lists it as set by the build.  An edition overrides it to reach
        its own collector — including one whose credential ROTATES during
        process lifetime, which the once-at-construction
        ``OTEL_EXPORTER_OTLP_HEADERS`` injection cannot express.

        ADD-only by construction: destinations are appended to the core's reader
        list, so this can never remove or replace the local sink, and it cannot
        relax consent, attribute sanitisation, or the histogram views.  A
        destination with an empty ``endpoint``, or one that does not name the
        signal being built, is DROPPED rather than trusted — deny-by-default, so
        a half-populated descriptor cannot start an unintended egress.

        Best-effort: the build path reads it through ``safe_context_call``
        (fallback ``()``), so a provider that raises contributes no destinations
        and telemetry keeps working local-only instead of failing.

        MUST be cheap and side-effect-free per call. It is read once per recorder
        build AND on every egress-posture read — the Privacy panel's status and
        each ``telemetry.enabled`` config write ask it so their disclosure cannot
        disagree with what gets attached. So do not acquire a token, mint a
        credential, or perform any one-shot side effect inside it: build the
        transport once and hand back the same object. v1 method addition (no
        ``CONTRACT_VERSION`` bump).
        """
        ...


class DashboardContributor(Protocol):
    """Edition-contributed dashboard routes + background services + login handler.

    Public default = no-op: contributes no routes, runs no services, and supplies
    no SSO login handler (the public ``/api/sso-login`` stays the core stub).  The
    companion mounts internal gateway routes (e.g. the secretary / taskkeeper
    services) and the real SSO PTY login handler.

    The methods are called once, during ``dashboard.server.start_dashboard``,
    against the live aiohttp application — ``contribute_routes`` BEFORE the SPA
    static catch-all and ``AppRunner.setup()`` freezes the route table, and the
    ``start_services`` / ``stop_services`` pair via ``app.on_startup`` /
    ``app.on_cleanup`` so edition services share the gateway lifecycle.
    """

    def contribute_routes(self, app: "web.Application") -> None:
        """Mount edition routes on the application (Default: no routes)."""
        ...

    async def start_services(self, app: "web.Application") -> None:
        """Start edition background services (Default: no-op).

        Awaited before the whole application answers, so its work delays every start.
        Every enabled app is still owed its start here (``apps.boot_start``), and none
        starts before this has returned: a wait for an app here that has no bound would
        stop the start for good. Do that in a task this starts.
        """
        ...

    async def stop_services(self, app: "web.Application") -> None:
        """Stop edition background services on gateway shutdown (Default: no-op).

        Receives the same ``app`` handle as ``start_services`` (symmetric), so a
        companion can retrieve services/tasks it stashed on the app at startup
        without resorting to process-global state (which would break with more
        than one dashboard app in a process).
        """
        ...

    def sso_login_handler(self) -> Optional[Callable]:
        """Return the SSO-login WS handler, or ``None`` to keep the core stub."""
        ...

    def company_sign_in_defaults(self) -> Dict[str, str]:
        """The start URL and region the Company SSO sign-in form starts with.

        ``{"start_url": ..., "region": ...}``; either may be omitted. WIRED:
        ``auth/company_sign_in.py`` reads it for ``GET /api/kas-login`` only when
        the person has not saved ``agent.kas_sso_start_url``, and drops a URL or
        region that sign-in would refuse. The form stays editable. ``{}`` (the
        Default) leaves the field empty. v1 method addition (no
        ``CONTRACT_VERSION`` bump); a contributor without it supplies nothing.
        """
        ...

    def idc_sign_in_profiles(self) -> Dict[str, Dict[str, Any]]:
        """IAM Identity Center start URLs that sign in with the edition's own form.

        ``{start_url: {"scopes": [...], "grant_types": [...], "issuer_url": str,
        "profile_arn": str}}``. WIRED: ``auth/login/endpoints.py`` asks it only while
        the ``crew_client`` feature preview is on. Such a start URL registers its own
        SSO-OIDC client with that form and takes the pinned profile ARN instead of
        asking the control plane. While it is the stored sign-in, the usage poll
        makes no call and no local KAS agent starts. ``{}`` (the Default) changes
        nothing. v1 method addition (no ``CONTRACT_VERSION`` bump).
        """
        ...

    def mixed_internal_api_paths(self) -> "frozenset[str]":
        """Edition paths an internal loopback caller may reach (Default: empty).

        WIRED: ``dashboard/server.py`` unions the returned set into its own
        ``_MIXED_INTERNAL_API_PATHS`` when it builds ``token_auth_middleware`` —
        for the dashboard chain AND the headless ``--slack-only`` one, so the two
        entrypoints cannot drift.

        This exists because ``contribute_routes`` is the only way an edition mounts
        a route, and the core cannot name those paths in a module-level frozenset.
        Without the seam, an edition's own MCP tool authenticating with the loopback
        ``X-Internal-Secret`` handshake is not recognized as internal at all:
        token_auth ignores the secret, falls through to cookie auth, and the tool
        answers ``Token required`` on every call.

        ADD-ONLY, and the core enforces two limits rather than trusting the
        contributor:

        * a contributed path that matches a CORE STRICT entry is DROPPED. Strict
          and mixed differ off-loopback — strict hard-denies, mixed accepts a
          validated cookie — so admitting such a path would soften a route the
          core deliberately keeps loopback-only. The overlap is checked in BOTH
          directions: a contributed ANCESTOR of a strict entry reclassifies it
          just as a child does, because the request is what gets prefix-matched.
        * the union can never remove a core entry, by construction.

        Contribute the AGENT SURFACE, never an app root: ``internal_path_matches``
        matches ``path == entry or path.startswith(entry + "/")`` and carries no
        method, so a root entry admits every route beneath it to any holder of the
        machine secret. Enumerate. Where a dynamic segment forces a prefix entry,
        re-assert at the handler for the legs no tool calls.

        The Default returns an empty set, so public behaviour is unchanged.
        v1 method addition (no ``CONTRACT_VERSION`` bump).
        """
        ...

    def on_user_message(self, app: "web.Application", message: str) -> None:
        """Observe an inbound user chat message (Default: no-op).

        WIRED: ``dashboard/chat_api/chat_send.py::api_chat`` calls this once per user
        message, just before the turn is scheduled, inside a fail-safe guard so
        an observer error never blocks the chat.  Fire-and-forget by contract:
        the observer must not block (schedule its own task if it needs to do
        work).  The public Default is a no-op; a companion uses it e.g. to
        auto-ingest document links pasted into chat.  It is an
        OBSERVER — its return value is ignored and it MUST NOT mutate the message
        or the turn.
        """
        ...

    def on_token_consumed(
        self,
        user_id: str,
        channel: str,
        session_exp: float,
        thread_ts: "str | None",
    ) -> None:
        """Observe a dashboard-session token being consumed on a verified device.

        WIRED: ``dashboard/token_auth.py::token_auth_middleware`` calls this once, right
        after it binds the token to the consuming IP, inside a fail-safe guard so
        an observer error never blocks token consumption. Fire-and-forget: the
        observer must not block.

        This is the anchor the Slack challenge-and-redirect posture needs: when a
        user opens a presigned challenge link on a real device, the token is
        consumed here, and the companion opens the bounded per-``(user, channel)``
        auth window that lets subsequent Slack traffic flow inline (see
        ``SlackEnterpriseGate.intercept_message``). ``session_exp`` is the token's
        session expiry (the window's hard ceiling); ``thread_ts`` threads the
        window to the originating Slack thread. The public Default is a no-op — no
        window is opened, matching today's OSS behavior. v1 method addition (no
        ``CONTRACT_VERSION`` bump).
        """
        ...

    def decorate_reply(self, text: str, *, channel: str, user_id: str) -> str:
        """Transform an outbound Slack reply just before it is sent (Default: identity).

        WIRED: ``slack/handler_runtime/delivery.py`` calls this on the finalized reply text on the
        outbound path, inside a fail-safe guard (a raising decorator falls back to
        the undecorated text). The public Default returns ``text`` unchanged.

        The challenge posture uses it to append a "<5 min left" expiry footer when
        the auth window for ``(user_id, channel)`` is close to lapsing, and to
        refresh the window's activity clock on each reply. It is a PURE
        transform — it returns the (possibly-decorated) text and must not block on
        network I/O. v1 method addition (no ``CONTRACT_VERSION`` bump).
        """
        ...


#: The ``entry`` :meth:`FrontVerifier.verify` is given by the trusted-front port.
FRONT_ENTRY_TRUSTED_FRONT_PORT = "trusted_front_port"


@dataclass(frozen=True)
class VerifiedFront:
    """Who a front's credential names, as a :class:`FrontVerifier` verified it.

    ``subject`` is in the front's own namespace; the core compares it byte for byte
    with the owner subject the deployment configured. ``expires_at`` is the
    credential's expiry in seconds since the epoch, or ``None`` when it states none;
    the core closes an open response at that time. The core reads these two
    attributes off the answer, so a verifier may return this class or one of its
    own with the same two. ``issued_at`` is when the credential was issued, in
    seconds since the epoch, or ``None`` when it states no such time; the
    trusted-front port does not read it.
    """

    subject: str
    expires_at: Optional[float]
    issued_at: Optional[float] = None


class FrontVerifier(Protocol):
    """Verifies the credential a trusted front sends in ``signed`` mode.

    The edition concern behind ``KIROCREW_TRUSTED_FRONT_MODE=signed``
    (``dashboard/trusted_front.py``): the deployment says which port the front uses
    and who the owner is; the verifier says only who a request's credential names.
    The public Default declares no header and names nobody, so ``signed`` mode
    admits no caller and a standalone process is unchanged.

    The core does the rest and the verifier cannot change it: the mode, the port,
    the bind address and the owner subject are deployment settings; the subject is
    compared byte for byte; the headers named by :meth:`credential_headers` are taken
    off the request before any barrier, handler, app backend or log line reads them.

    Contract:

    * :meth:`verify` must not block the event loop; the core awaits it under a
      timeout and treats an exception, a timeout and ``None`` as a refusal;
    * it is handed only the values of the headers it declared;
    * it never logs or returns a credential value.

    v1 field addition (no ``CONTRACT_VERSION`` bump).
    """

    def credential_headers(self) -> Tuple[str, ...]:
        """The request headers the front's credential travels in; fixed for the process.

        An empty answer verifies nothing: every request is refused.
        """
        ...

    async def verify(self, headers: Mapping[str, str], *, entry: str) -> Optional[VerifiedFront]:
        """Who the credential in *headers* names, or ``None`` when it verifies nothing.

        *headers* maps each declared header the request carried exactly once to its
        value. *entry* names the listener that asks, so a verifier can refuse a
        credential that was issued for another one: the trusted-front port passes
        :data:`FRONT_ENTRY_TRUSTED_FRONT_PORT`.
        """
        ...


class JailProvider(Protocol):
    """Process-isolation (jail) lifecycle for agent-bearing commands.

    Public default = no-op: ``available()`` is ``False`` and
    ``maybe_reexec_into_jail`` returns ``None`` (no isolation; the command runs
    in-process exactly as today).  The companion supplies the internal jail
    orchestration that re-execs the process into an isolated namespace before any
    agent work starts, mirroring the ``TunnelProvider`` lifecycle shape.

    **Re-entry contract.** Before a successful re-exec the core gate sets the
    ``KIROCREW_JAILED`` env marker; the jailed CHILD re-runs the gate, sees the
    marker, and short-circuits, so the backend is NOT asked to re-jail an
    already-jailed process.  A companion that spawns the child with a fresh
    environment MUST set this marker to ANY non-empty value (re-entry is detected
    by PRESENCE, not truthiness — ``"1"``, ``"jailed"``, a namespace id all work)
    so the child does not deadlock: under ``mode == "on"`` the child would
    otherwise probe again, get an "already jailed" ``None``, and be refused by the
    on-mode floor.
    """

    def available(self) -> bool:
        """Whether a working jail backend is present on this host.

        SHOULD NOT raise — push any probing ``try/except`` into the adapter and
        return ``False`` on a probe failure.  (The core gate is defensive: it
        treats a raised probe as "availability unknown" and fails closed under
        ``mode == "on"``, but a clean ``bool`` keeps the two consumers — the gate
        and ``doctor`` — in agreement.)
        """
        ...

    def status_detail(self) -> str:
        """One-line human status for ``doctor`` output."""
        ...

    def maybe_reexec_into_jail(self, argv: List[str], mode: str) -> Optional[int]:
        """Re-exec the process into the jail; return the child exit code.

        Returns ``None`` when no re-exec happens (disabled, unavailable, or
        already jailed) — the caller then falls through and runs in-process.
        A non-``None`` int is the jailed child's exit status; the caller exits
        with it.  The Default always returns ``None``.

        **mode contract:** ``"off"`` / already-jailed / disabled → ``None``.
        ``"auto"`` → re-exec if a backend is available, else degrade to ``None``.
        ``"on"`` → the operator demanded isolation: the implementation MUST either
        re-exec (returning the child rc) or fail closed (raise / exit non-zero);
        it MUST NOT return ``None`` when isolation could not be established.  The
        core gate additionally treats a ``None`` return (or a swallowed error)
        under ``mode == "on"`` as fail-closed, so a defensive backend cannot
        accidentally downgrade an on-mode host to an un-jailed run.  (The
        "already jailed → ``None``" case does not deadlock the child because the
        gate's ``KIROCREW_JAILED`` re-entry guard short-circuits before this is
        called a second time — see the class docstring's re-entry contract.)
        """
        ...
