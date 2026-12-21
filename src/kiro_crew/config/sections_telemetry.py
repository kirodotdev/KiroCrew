"""The ``telemetry`` and ``wakatime`` sections, and the usage-beacon endpoint default.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit as _urlsplit

from kiro_crew.config.fields import _meta

# Default endpoint for the anonymous usage beacon (see kiro_crew/beacon.py).
# Lives here with the other config defaults so beacon.py adds no import edge
# into the config package. Setting the field to "" disables the beacon outright.
_DEFAULT_BEACON_ENDPOINT = "https://d175o3ylxqum0e.cloudfront.net"

# Disk bounds for the local metric recorder, which is on by default.
DEFAULT_METRICS_RETENTION_DAYS = 30
DEFAULT_METRICS_MAX_TOTAL_MB = 100


@dataclass
class TelemetryConfig:
    """Metrics telemetry settings.

    Default ON for local recording: a local-first JSONL sink under
    ``~/.kiro/crew/metrics`` records how the app is used, bounded on disk by the
    ``retention_days`` and ``max_total_mb`` defaults below. Every user is told in
    the dashboard's Privacy chapter (or by a one-line notice on a CLI or headless
    start) and can turn it off there, in Settings > Privacy, with ``kirocrew
    telemetry disable``, ``KIROCREW_TELEMETRY=0`` or ``DO_NOT_TRACK=1``. A value
    written in either config file wins over the default, and an install that
    turned the heartbeat off without setting this switch loads as off. When off,
    metric call sites are cheap no-ops and no metrics are written or sent. While
    recording is on, the public build's Kiro telemetry destination
    (``metrics/kiro_export.py``) exports product usage metrics with no further
    opt-in; an operator's own OTLP destinations need recording turned on
    explicitly (see ``metrics.consent_pins.outbound_consented``).
    """

    enabled: bool = field(
        default=True,
        metadata=_meta(
            "Enabled",
            "Main switch for usage metrics. On by default: a local-first JSONL "
            "sink in the data directory (~/.kiro/crew/metrics by default) records "
            "how long things take and how "
            "often features are used (no prompts, files or credentials). While it "
            "is on, the public build also sends product usage metrics to Kiro "
            "telemetry with a hashed install ID; Settings > Privacy lists where "
            "metrics go. Your own OTLP collectors need this switch turned on "
            "explicitly. Turn it off here, in Settings > Privacy, with kirocrew "
            "telemetry disable, KIROCREW_TELEMETRY=0 or DO_NOT_TRACK=1. When off, "
            "metric call sites are no-ops and no metrics are written or sent.",
        ),
    )
    local_dir: str = field(
        default="",
        metadata=_meta(
            "Local Metrics Dir",
            "Directory for local JSONL metric shards. Empty = metrics in the data "
            "directory (~/.kiro/crew/metrics by default). "
            "Supports ~ expansion.",
        ),
    )
    export_interval_seconds: int = field(
        default=60,
        metadata=_meta(
            "Export Interval (s)",
            "How often the local exporter flushes aggregated metrics to disk (>=1).",
        ),
    )
    # Non-zero defaults because recording is on by default: an uncapped
    # recorder grows on disk without end. 30 days covers the Telemetry panel's
    # 14-day window with room to spare. 100 MB is about 9 days of a heavy user's
    # shards (one measured busy host wrote about 11 MB a day), so on such a host
    # the size cap, not the age cap, sets how far back the panel reaches.
    retention_days: int = field(
        default=DEFAULT_METRICS_RETENTION_DAYS,
        metadata=_meta(
            "Retention (days)",
            "Prune local JSONL metric shards older than this many days on each "
            f"export cycle. Default {DEFAULT_METRICS_RETENTION_DAYS}. 0 disables "
            "age-based pruning. Bounds on-disk telemetry growth.",
        ),
    )
    max_total_mb: int = field(
        default=DEFAULT_METRICS_MAX_TOTAL_MB,
        metadata=_meta(
            "Max Total Size (MB)",
            "Opportunistic directory budget for local metric shards. Closed shards "
            "are pruned oldest-first; protected active writers can temporarily exceed "
            f"the budget. Default {DEFAULT_METRICS_MAX_TOTAL_MB}. 0 disables the "
            "size cap.",
        ),
    )
    personal_app_ids: bool = field(
        default=True,
        metadata=_meta(
            "Personal App Ids",
            "Label each personal app (one with no store id) in app metrics with a "
            "random id made on this machine, personal.<16 hex>, instead of private. "
            "Only a destination your build lists for it receives the id, at most 50 "
            "a day; every other destination still gets private. The id never holds "
            "the app's name, path or URL. Off: every personal app is private.",
        ),
    )
    otlp_endpoint: str = field(
        default="",
        metadata=_meta(
            "OTLP Endpoint",
            "Opt-in OpenTelemetry OTLP/HTTP metrics endpoint (e.g. "
            "http://localhost:4318/v1/metrics). EMPTY = no collector of your "
            "own (default). When set, aggregated metrics are ALSO pushed to this "
            "collector in addition to the local JSONL sink; requires the "
            "OTLP exporter from the otlp package extra to be installed. Kept "
            "for compatibility: when set it is the first entry of the "
            "OTLP Endpoints list below.",
            sensitive=True,
        ),
    )
    otlp_endpoints: list[dict[str, Any]] = field(
        default_factory=list,
        metadata=_meta(
            "OTLP Endpoints",
            "Opt-in list of OpenTelemetry OTLP/HTTP metrics collectors, each its "
            "own destination, sent to IN ADDITION to the local JSONL sink and to "
            "OTLP Endpoint above. EMPTY = no collector of your own (default). Each entry "
            "is {endpoint, name, enabled, headers_env, temporality, allow, "
            "point_attributes, resource_allow}: endpoint is an http(s) URL; "
            "headers_env maps a header name to an environment variable that holds "
            "its value, so no secret is stored here (there is no key for a literal "
            "header value, and an entry with one is skipped). An entry sends only "
            "those headers: the OTEL_EXPORTER_OTLP_HEADERS variables apply to "
            "OTLP Endpoint above, not to these entries. temporality "
            "is '' (core default), 'cumulative' or 'delta'; allow is a list of "
            "metric names or the preset 'PRODUCT_METRICS', and without it the "
            "collector gets every metric except a held one (no destination gets "
            "those); point_attributes adds fixed labels "
            "from a reviewed key set (ClientType); resource_allow keeps only the "
            "named resource keys. Set enabled to false to turn an entry off. "
            "Every entry obeys the 'enabled' switch above and the "
            "capabilities.telemetry otlp_hosts policy. A malformed entry is "
            "skipped with a warning. See docs/guides/telemetry-otlp-export.md.",
            sensitive=True,
        ),
    )
    traces_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Traces Enabled",
            "Record OpenTelemetry traces of agent turns: one trace per turn, "
            "with the model, credits, tokens where reported, and one span per "
            "tool call. Off by default, and off loads nothing. When on, spans "
            "go to a local JSONL sink under ~/.kiro/crew/traces by default, pruned by the "
            "Retention and Max Total Size settings above, which the traces "
            "directory gets as its own budget; they leave the host only when "
            "Traces OTLP Endpoint below (or OTEL_EXPORTER_OTLP_TRACES_ENDPOINT / "
            "OTEL_EXPORTER_OTLP_ENDPOINT) names a collector. Never records prompt "
            "or reply text, tool arguments or output, file paths, or MCP server "
            "and tool names. Independent of the metrics 'enabled' switch.",
        ),
    )
    traces_otlp_endpoint: str = field(
        default="",
        metadata=_meta(
            "Traces OTLP Endpoint",
            "Opt-in OTLP/HTTP traces URL, the full path included (e.g. "
            "https://cloud.langfuse.com/api/public/otel/v1/traces or "
            "https://xray.us-east-1.amazonaws.com/v1/traces). EMPTY = spans stay "
            "on this host (default). Read only while Traces Enabled is on; then "
            "it wins over the OTEL_EXPORTER_OTLP_TRACES_ENDPOINT and "
            "OTEL_EXPORTER_OTLP_ENDPOINT variables. Must be https:// unless the "
            "host is loopback, and carries no user:password or query. Obeys the "
            "capabilities.telemetry otlp_hosts policy, and an LTS build "
            "ignores it. Requires the otlp package extra.",
            sensitive=True,
        ),
    )
    traces_otlp_headers_secret: dict[str, str] = field(
        default_factory=dict,
        metadata=_meta(
            "Traces OTLP Headers (vault)",
            "Header name -> the name of a Settings -> Secrets entry holding that "
            'header\'s whole value, e.g. {"Authorization": "LANGFUSE_OTLP_AUTH"} '
            "where the entry holds 'Basic <base64 public:secret>', or an X-Ray "
            "API key as 'Bearer <key>'. Read when the exporter is built; no value "
            "is stored here or logged. An entry that is missing, or a value that "
            "is not an entry name, turns export off. Sent to Traces OTLP Endpoint "
            "only, never to an endpoint from the environment.",
            # Masked wherever config values are shown or logged: a credential
            # pasted here by mistake must not reach a load warning.
            sensitive=True,
        ),
    )
    traces_otlp_headers_env: dict[str, str] = field(
        default_factory=dict,
        metadata=_meta(
            "Traces OTLP Headers (environment)",
            "Header name -> the environment variable holding its value, as "
            "headers_env does for a metrics destination. Read when the exporter "
            "is built, never logged; an unset variable turns export off. Sent to "
            "Traces OTLP Endpoint only.",
            sensitive=True,
        ),
    )
    traces_conductor_mode: str = field(
        default="run",
        metadata=_meta(
            "Traces: conductor mode Shape",
            "How a conductor's work in conductor mode or a Bot is traced while Traces "
            "Enabled is on. 'run' (default): one trace per round, a 'conductor_mode "
            "round N' root with the conductor's turns and one 'work_item' span per item "
            "holding its worker's turns, so a round reads as one waterfall. "
            "'turn': every turn is its own trace, joined by the shared "
            "kirocrew.crew.root and kirocrew.work.item_id attributes.",
            enum=["run", "turn"],
        ),
    )
    accept_traceparent: bool = field(
        default=False,
        metadata=_meta(
            "Traces: join the caller's trace",
            "While Traces Enabled is on, a W3C 'traceparent' header on an authenticated "
            "POST /v1/chat/completions or POST /api/hooks/agent request parents the turn "
            "it starts under the caller's span, so the turn's trace id is the caller's, "
            "and the response carries a 'traceparent' header for the turn span. A header "
            "that is not a valid version 00 value is ignored. The caller's sampled flag "
            "never turns recording on, and nothing is returned while tracing is off. "
            "Off (default): the header is ignored.",
        ),
    )
    beacon_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Anonymous Usage Beacon",
            "Anonymous daily heartbeat so maintainers can see how many "
            "copies are actively running, which versions are in use, and "
            "which distribution channels they came from. Sends "
            "EXACTLY five fields, at most once per day: a random installation "
            "id, app release (major.minor.patch only — build stamps are "
            "stripped), Python minor version, distribution channel, and a "
            "first-run bit. NEVER sends prompts, "
            "model output, file contents, paths, repo names, credentials, "
            "hostname, username, IP address, operating system, CPU "
            "architecture, release channel, or governance posture. "
            "Automatically suppressed in CI "
            "and for a non-default KIROCREW_HOME. Opt out with "
            "KIROCREW_TELEMETRY_DISABLED=1 or by turning this off; an "
            "enterprise policy can also pin it off via the "
            "capabilities.telemetry governance scope, which this switch cannot "
            "override. Independent "
            "of the 'enabled' switch above, which records local usage metrics "
            "and, in the public build, also sends product usage metrics to Kiro "
            "telemetry; a configured export destination of your own gets them "
            "only after recording was turned on explicitly.",
        ),
    )
    plan_alert_pcts: list[float] = field(
        default_factory=list,
        metadata=_meta(
            "Plan Credit Alert Percentages",
            "Percentages of your plan's credits (for example [50, 80, 100]) at which "
            "to send one notification per plan period when the credits used cross "
            "them. Empty = no alerts. Values must be above 0 and at most 1000; "
            "others are ignored. Needs the dashboard open, since the reading is "
            "taken when the credit pill refreshes.",
        ),
    )
    day_spike_factor: float = field(
        default=0.0,
        metadata=_meta(
            "Daily Credit Spike Factor",
            "Send one notification a day when the credits you have used today are at "
            "least this many times your average over the recent days you used any "
            "(for example 3). 0 = off. Needs three such days and at least 5 credits "
            "today. Needs the dashboard open, since the check runs when the credit "
            "pill refreshes, and a refresh whose reading is another sign-in's is skipped.",
        ),
    )
    beacon_endpoint: str = field(
        default=_DEFAULT_BEACON_ENDPOINT,
        metadata=_meta(
            "Beacon Endpoint",
            "HTTPS base URL that receives the anonymous heartbeat. EMPTY = no "
            "beacon is ever sent, regardless of the toggle above. Must be "
            "https:// (a plaintext heartbeat would reveal which hosts run this "
            "software to any on-path observer); a non-https value is cleared.",
        ),
    )

    def __post_init__(self) -> None:
        # Once per disk read of the config files, since ``load()`` builds this on every
        # call. Imported here, so this owner's module-scope imports stay downward.
        from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

        if self.export_interval_seconds < 1:
            _warn_agent_field_once(
                "export_interval_seconds %d < 1, using 1", self.export_interval_seconds
            )
            object.__setattr__(self, "export_interval_seconds", 1)
        if self.retention_days < 0:
            _warn_agent_field_once(
                "retention_days %d < 0, using 0 (no age pruning)", self.retention_days
            )
            object.__setattr__(self, "retention_days", 0)
        if self.max_total_mb < 0:
            _warn_agent_field_once("max_total_mb %d < 0, using 0 (no size cap)", self.max_total_mb)
            object.__setattr__(self, "max_total_mb", 0)
        # Fail CLOSED on an unusable beacon endpoint: clear it rather than send
        # the heartbeat in plaintext or defer a parse failure to the send path.
        # Enforced here so the invariant holds for every consumer of the config.
        # A startswith("https://") test is NOT sufficient — it accepts a host
        # containing whitespace, which urlopen then rejects with
        # http.client.InvalidURL from deep inside the beacon thread. Parse it the
        # same way the send path does, and require a whitespace-free netloc.
        endpoint = self.beacon_endpoint.strip()
        if endpoint:
            try:
                parts = _urlsplit(endpoint)
                usable = (
                    parts.scheme == "https"
                    and bool(parts.netloc)
                    and not any(c.isspace() for c in parts.netloc)
                )
            except ValueError:
                usable = False
            if not usable:
                _warn_agent_field_once(
                    "beacon_endpoint is not a usable https:// URL; beacon disabled"
                )
                endpoint = ""
        if endpoint != self.beacon_endpoint:
            object.__setattr__(self, "beacon_endpoint", endpoint)


@dataclass
class WakaTimeConfig:
    enabled: bool = field(
        default=False,
        metadata=_meta(
            "Enabled",
            "Enable the WakaTime integration (send coding-activity heartbeats "
            "and read back stats). Requires the WAKATIME_API_KEY credential "
            "stored in the dashboard secrets vault.",
            tags=["wakatime"],
        ),
    )
    api_base_url: str = field(
        default="",
        metadata=_meta(
            "API Base URL",
            "Override the WakaTime API base URL for a self-hosted, "
            "API-compatible backend (Wakapi, Hackatime). Empty uses the public "
            "WakaTime API at https://wakatime.com/api/v1.",
            tags=["wakatime"],
        ),
    )
    send_heartbeats: bool = field(
        default=False,
        metadata=_meta(
            "Send coding-activity heartbeats",
            "Send a heartbeat to WakaTime after each agent turn that edited "
            "files or ran a command, so your Kiro Crew coding time shows up in "
            "WakaTime alongside your editor. Off by default: sending activity "
            "outward is a separate opt-in from reading your own stats. Requires "
            "the WakaTime integration to be enabled. Covers dashboard chat and "
            "dashboard-linked Slack threads; the other messaging channels "
            "(Telegram, Discord, Teams, WhatsApp and the rest), the task "
            "runner, subagents, installed apps, and the standalone kirocrew "
            "chat CLI each run their own turn loop and do not emit heartbeats "
            "yet. Incognito and temporary sessions never send one: they keep "
            "no record of the chat, and a heartbeat is an external record of "
            "it.",
            tags=["wakatime"],
        ),
    )
    oauth_client_id: str = field(
        default="",
        metadata=_meta(
            "OAuth Client ID",
            "WakaTime OAuth app client ID, from https://wakatime.com/apps. "
            "Required to read stats, summaries, and durations after WakaTime "
            "makes API keys write-only on 1 November 2026. The matching client "
            "secret and the user's access and refresh tokens are stored in the "
            "secrets vault, not here. Empty keeps the integration on API-key "
            "auth, which still works before the cutoff and for self-hosted "
            "backends.",
            tags=["wakatime"],
        ),
    )
