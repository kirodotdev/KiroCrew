# Metrics Telemetry Module

<!-- docs-lint: defines bytes_saved -->

## Overview

Local-first metrics telemetry built on the OpenTelemetry SDK (Apache-2.0 / CNCF).
The trunk is designed so future work is purely adding instrument calls at call
sites, never changing this plumbing. **Local recording is on by default**
(`telemetry.enabled: true`), bounded on disk by `retention_days` (default 30)
and `max_total_mb` (default 100). Nothing waits for an acknowledgement: Settings >
Privacy shows what is on (see "In-product privacy disclosure" below), and a start
(gateway, `kirocrew run`, `kirocrew chat`) prints the one-line stderr notice from
`metrics/notice.py` once per notice version while recording is on (stamp file
`usage_notice_shown` under the data home; a stored `dashboard.privacy_ack_version`
at or above the current version also counts as told). Export to an operator's own
destination never follows from the default: it
needs recording turned on explicitly (see "Export needs an explicit opt-in"
below). A value written in either config file wins over the default; the
heartbeat-off load rule keeps an install that turned the heartbeat off without
setting `telemetry.enabled` off, and `KIROCREW_TELEMETRY_DISABLED`, the old
heartbeat env opt-out, also holds the default recording off until
`telemetry.enabled` is written (`env_pin()` answers off and names it, and
`env_pin_is_soft()` marks it as a hold that a written value lifts, so the
collection route reports `env_pinned: false`, the Settings switch stays usable,
and `kirocrew telemetry status` says "Held off by" instead of "Pinned by"). Older
builds' first boot saved the whole `telemetry` section at its old defaults
(`enabled: false`, both caps `0`). That section loads as written: recording
stays off (it may be the user's off), and the caps stay `0`, because `0` is the
documented "no limit" and a stored `0` cannot be told apart from a chosen one.
Reading them as the new caps would delete metric shards the user kept. Both caps
are report-only rows in the superseded-defaults registry (see `config.md`), so
`kirocrew doctor` and `kirocrew config defaults` name them and the user can adopt
30 days / 100 MB. When off,
all metric call sites are cheap no-ops and nothing is written or exported,
byte-identical to no telemetry. Any instrument that needs durable state to
survive a process death — currently only the session-lifetime breadcrumb — must
gate that state on the same consent, and fail closed when consent cannot be
read, so this sentence stays literally true.

Source: the `src/kiro_crew/metrics/` package. The tables below cover the modules
that carry contract meaning; the package holds more (per-domain instrument modules
for sessions, turns, tool calls, DB, process and inventory gauges, plus
`temporality.py` and `events.py`), so read the directory rather than treating any
list here as the inventory. Tests: `test/metrics/`.

## Components

| File | Purpose |
|------|---------|
| `schema.py` | Namespace constants (`NS_CORE = "kirocrew."`, `NS_GENAI = "gen_ai."`, `NS_APP_PREFIX = "app."`) + `validate_name` / `validate_attrs` / `redact` guardrails. Documents the low-cardinality contract. |
| `recorder.py` | `MetricsRecorder` — facade over the OTEL `Meter`. Every metric passes namespace + privacy guardrails BEFORE reaching an instrument. Instrument-cache creation is lock-guarded (atomic check-then-create). Best-effort: a telemetry failure never propagates to the caller. `meter=None` = no-op recorder. |
| `provider.py` | Consent gate + process-global recorder (`get_recorder()`) + graceful `shutdown()` / `reset_for_testing()`. `get_recorder()` serves a memoized recorder and re-resolves the `telemetry.enabled` consent value every `_CONSENT_RECHECK_SECS` (30s), rebuilding when it moved — see "Recorder lifecycle & threading" below. Public consent surface: `env_pin()` / `TELEMETRY_ENV_VAR`. When enabled, wires a `PeriodicExportingMetricReader` to the local JSONL exporter. Installs **one `View` per instrument** from `histogram_bounds()` (`_HISTOGRAM_BUCKETS_MS` for millisecond instruments plus `_HISTOGRAM_BUCKETS_BY_UNIT` for the non-ms ones), each with its own `ExplicitBucketHistogramAggregation` boundaries (see below) — deliberately NOT a catch-all `instrument_type=Histogram` View. |
| `consent_pins.py` | The env-var pins and the export opt-in, re-exported by `provider.py` (still the import path and patch seam): `env_pin()` (`DO_NOT_TRACK`, `KIROCREW_TELEMETRY`, and `KIROCREW_TELEMETRY_DISABLED` holding the default off while `telemetry.enabled` is unwritten), `env_pin_is_soft()`, `pin_env_var()`, `_consent_enabled()` (the pin, else `telemetry.enabled`), `outbound_consented()` (see "Export needs an explicit opt-in"), and `_held_consent()`: an unparseable config file or a discarded `telemetry` section loads as defaults, so it may withdraw recording but never turn it on. |
| `recorder_build.py` | `_Build` (what one recorder build produced, installed under `provider._lock`) and `_agent_key()` (the `agent.acp_backend` / `agent.provider` pair the `kirocrew.harness` resource is read from). Re-exported by `provider.py`, still the import path. |
| `recorder_peek.py` | `recorder_if_built()`: the recorder for a caller that must neither build it nor wait for it, which is the latency middleware. Before the first build lands it answers a recorder that records nothing, takes no provider lock, and has one worker thread run that build. |
| `local_exporter.py` | `JsonlShardStore` holds the shard, rotation and retention logic below, keyed by a file-name prefix; the span sink (`tracing/exporter.py`, prefix `spans`) reuses it. `JsonlMetricExporter` — appends one JSON line per export cycle, each as its own gzip member, to `<dir>/metrics-YYYY-MM-DD-<pid>.jsonl.gz` (default dir `~/.kiro/crew/metrics`). One busy gateway wrote about 98.5 MB of plain lines a day, which kept about one day under the 100 MB default size cap; gzip writes about a tenth of that. The dashboard reads a gzip shard with `gzip_member_records` in `metrics/gzip_records.py`, a module of its own so that no MCP server's start-up imports load it. The reader keeps every complete member ahead of a short last one (a read during an append, or a torn tail) and skips a damaged or over-cap member by resuming at the next member header. Plain `.jsonl` shards an older build wrote are still read and still pruned. Per-PID single-writer shards keep append + rotation lock-free, so concurrent exporters do not lose DELTA cycles. A private `.metrics.lock` serializes only retention sweeps; pruning skips canonical shards owned by live PIDs or modified within the safety window. **Bounded retention (rec #14):** shards rotate before an append exceeds `max_total_mb`; closed/expired shards are pruned directly by age and oldest-first size. Pruning is throttled to at most once per 300s and fully best-effort. Dir mode is 0o700, file mode 0o600, and nothing egresses the host. Declares DELTA `preferred_temporality` for Counter/UpDownCounter/Histogram so daily aggregation is an element-wise sum across cycles/PIDs; the map itself lives in `metrics/temporality.py`, which owns it for the OTLP leg too (declaring it inline here is what let that leg ship CUMULATIVE for the same instruments with nothing failing). Observable counters are deliberately NOT mapped and would export CUMULATIVE: the delta baseline lives in the provider, which is rebuilt in-process on a telemetry consent change, so DELTA would re-emit the process-lifetime total once per rebuild. Nothing registers an observable counter today — the process CPU/GC readings and the inventory probe-failure count are lifetime-total GAUGES, which is what removed the last cumulative series — so the entry guards the next one; the aggregator still reduces cumulative streams window-relative (deterministic identity boundary + time-ordered legacy reset detection + first-in-window baseline) for the shards written before that switch. **Process identity:** each record is stamped once at resource level with `kirocrew.process.start_time` (`schema.RESOURCE_ATTR_PROCESS_START_TIME`) — the writing process's OS start-time token from `platform_compat.own_process_start_time()`, module-cached so provider rebuilds inside one process stamp the SAME value, and reboot-unique (Linux start ticks + boot UUID; macOS microsecond `proc_pidinfo` instant; Windows creation FILETIME). A read that cannot honor one-token-one-process (unreadable boot UUID, no `libproc`, 1s-only sources) emits NO token rather than an aliasable coarse one — a degraded token would merge lifetimes AND mute the reset heuristic that catches merges. The shard-filename PID plus this token identify a process beyond PID reuse, making the aggregator's cumulative reset detection deterministic. The stamp lands on the serialized JSONL line, never on the SDK `Resource` — that `Resource` also feeds the opt-in OTLP reader, and this host-local token must not egress. Fail-soft: when the platform read is unavailable the field is absent and the aggregator's legacy value heuristic applies. Resource level, not a metric attribute, so it never multiplies series cardinality. |
| `temporality.py` | Single owner of the instrument-kind -> temporality map, for the local sink AND the opt-in OTLP leg. `delta_preference()` returns a fresh DELTA map for Counter/UpDownCounter/Histogram (ObservableCounter deliberately absent, gauges never applicable); `otlp_preference()` returns it, or `None` to stand aside when `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE` is set. Exists because the map lived inline in `local_exporter.__init__` while `_build_otlp_reader` passed nothing, so the two destinations reported the same instruments DELTA on disk and CUMULATIVE on the wire with nothing failing. |
| `http_metrics.py` | Gateway HTTP observability (rec #1): `record_boot_to_ready()` (boot-to-ready histogram) + `make_route_latency_middleware()` (per-route latency, wired as the outermost middleware on both `start_dashboard`/`start_api_server`). Bounds `route_template` cardinality via `collect_route_templates()` (a snapshot taken once, on the first request) + `route_template()` (`__unknown__` fallback); clamps `method` to a fixed allowlist and `status_class` to `1xx`..`5xx`/`other`; `mark_session_control_path()` records the branch a session-control route took for the `path` attribute. Upgraded WebSocket connections and `text/event-stream` SSE responses are excluded because their handler elapsed time is connection/turn lifetime, not HTTP request latency. Best-effort — a telemetry failure never alters a response. |

## Recorder lifecycle & threading

`get_recorder()` returns a memoized recorder on a fast path guarded by a
monotonic clock (`_consent_recheck_due`): once a recorder exists it is handed back
directly until the recheck window elapses. Every `_CONSENT_RECHECK_SECS` (30s) the
call hands a consent check to a worker (`_schedule_consent_check_locked` ->
`_consent_worker`), which re-reads `telemetry.enabled` and rebuilds when it moved.
That is what makes `kirocrew config set telemetry.enabled true` — a write from a
SEPARATE process — take effect without a gateway restart. Inside the gateway the
wait is skipped by the config watcher: `watch_config()`, registered at gateway boot,
subscribes `_on_config_change` to the `telemetry` section, and any `telemetry.*`
write detaches the live recorder (`_detach`) so the next metric rebuilds from the new
values. The old provider's flush normally runs on a daemon thread (`provider_flush`);
if thread startup raises `RuntimeError`, the applier awaits an `asyncio.to_thread`
fallback, so the flush never runs on the event loop. The normal path does not wait:
a dashboard settings write waits for the applier, and a flush
waits on every OTLP export, which on a host with remote destinations ran past the
watcher's 10 s applier bound and held each write for 10 to 20 s. A config that cannot be READ
yields "no change" rather than `False`, so a transient read error never tears down a
working recorder; the worker stamps the recheck clock either way, so an unreadable
config cannot turn every metric call into a fresh file read.

**`get_recorder()` itself never reads config and never builds anything**, apart
from the very first build of the process, which has nothing to serve in the
meantime and holds `_lock` for its whole length. The route-latency middleware runs
on the event loop before each response goes out, so it asks
`recorder_peek.recorder_if_built()` instead: until a build has landed, that hands
the build to one worker thread, answers a recorder that records nothing and takes
no lock, even while another thread builds. So the first response of a start does
not wait for the build, and the requests answered before it lands are missing from
`kirocrew.gateway.request.duration`. A caller that decides something once from the
recorder (the crew-log subscriber) keeps `get_recorder()`. `KiroCrewConfig.load()` is a fingerprint-cache hit in the steady state
(~0.3ms) but a full read plus schema validation when the file actually changed
(~14ms), and the rebuild costs ~57ms of SDK import — neither belongs on the event
loop, which the route-latency middleware drives on every HTTP request. The
consequence to know: the recheck is eventual in BOTH directions. A change is
noticed at the window boundary and lands a thread hop later, which is immaterial
against the window it already sits behind. `_check_in_flight` keeps a busy window
from spawning one worker per request. It is set only after the worker's
thread was made and cleared in the worker's `finally`, so neither a crash
nor a thread that cannot start (thread exhaustion, interpreter shutdown, a test
refusing `start_new_thread`) strands the check: a set flag with no worker would skip
every later recheck for the life of the process. `_thread.start_new_thread` returns at
once; `Thread.start()` would wait, under `_lock`, until the new thread runs. The data
home is resolved on the
scheduling thread (`data_home()`) and the worker thread runs through
`config.paths.run_with_data_home`, so every read it makes (the config load, a rebuild)
uses that home and none reads `KIROCREW_HOME`: a variable cleared before the worker
reads cannot send it to the default home. The consent pins are handled the same way:
`consent_pins.bind_env_pins` snapshots `DO_NOT_TRACK`, `KIROCREW_TELEMETRY` and
`KIROCREW_TELEMETRY_DISABLED` on the scheduling thread, and every pin the worker
resolves answers from that snapshot, so a `KIROCREW_TELEMETRY=0` cleared in that gap
cannot turn recording on from `telemetry.enabled`.

Consent resolution is env-first: `env_pin()` reads `DO_NOT_TRACK`, then
`TELEMETRY_ENV_VAR` (`KIROCREW_TELEMETRY`), then `KIROCREW_TELEMETRY_DISABLED`
(a soft hold, see the Overview) and, when one is set, decides the effective state
regardless of the config flag; `_consent_enabled()` falls back to `telemetry.enabled`.

**`_lock` is never held across a provider or reader shutdown.**
`_take_provider_locked()` clears the globals under the lock and RETURNS the
provider; the flush happens after release. A provider shutdown joins each reader's
export thread (30s deadline) and, with `telemetry.otlp_endpoint` set, ends in a
synchronous network POST — holding the lock across it would stall `get_recorder()`
on lock ACQUISITION, and the route-latency middleware reaches `get_recorder()` on the
event loop for every HTTP request once a recorder was built. This applies to every path that reaches a
teardown, including the one that discards a superseded build.

**Which thread flushes depends on who dropped the recorder.** The consent worker
flushes on its own thread, after releasing the lock. `shutdown()` flushes on the
CALLER's thread, so process teardown observes completion. The config-watcher applier
instead detaches and starts a daemon flush, awaiting `asyncio.to_thread` only if
that thread cannot start. Neither path flushes under the lock.
Partially-constructed readers from a failed init are reaped off-thread the same way
(`_reap_readers_detached`), because a reader shutdown performs a final export.

**`_build_recorder()` writes no module state.** It returns a `_Build` tuple
(recorder, provider, resolved consent) that a caller installs under the lock via
`_install_locked()`, so only the install is a critical section. Consent is recorded
alongside the recorder even on a host that can never record (OTel absent), because
leaving it unset would make every recheck window see a difference and rebuild a
no-op recorder in a loop.

**A `_build_generation` counter makes a mid-build disable stick.** Each rebuild
captures the counter and rechecks it before installing; `_take_provider_locked()`
bumps it, so a disable that lands while a build is in flight is not undone by the
build finishing afterwards — the superseded build's provider is flushed (outside the
lock) and discarded instead. Every consent change starts its own worker rather than
skipping when one is already running: skipping would leave the recorded consent
updated while the recorder stayed a no-op, and the next recheck would then find no
difference and never retry.

**Only the FIRST build of a process is synchronous** (`_ever_built` is still
False), because there is no recorder to serve in the meantime and that path is not
a steady-state request path. Every later build is a REbuild and goes off-thread,
including one after `shutdown()` cleared the state — otherwise the config route's
own write would put the SDK import back on the event loop. `reset_for_testing()`
clears `_ever_built`, so a test's next build is synchronous and assertable without
polling. `shutdown()` bumps the generation but does not stop an already-running
consent worker, so `reset_for_testing()` also waits (bounded, `_RESET_WAIT_BOUND_SECS`)
for `_check_in_flight` to clear before returning — raising if the bound expires —
so a worker left running by an earlier test can never mutate module state
underneath the next one. That error carries the stack of each thread inside
`_consent_worker` (the step it is held in: config read, provider
flush or build), or states that none is at work, i.e. a flag left set with no worker
behind it, or a thread that does not run yet (`metrics/consent_worker_stacks.py`).

One consequence of the detached flush: while it is still in its join, a re-enable
can put a second exporter on the same per-PID shard, which the local exporter's
single-writer assumption does not cover. Both sides swallow their IO errors, so the
worst case is one dropped export cycle rather than a corrupt shard.

## Guardrails (contract C4)

- **Namespace**: core callers must use `kirocrew.*` or `gen_ai.*`; app callers
  must use `app.<app_id>.*` and cannot spoof the core/gen_ai namespaces
  (`validate_name` raises `ValueError`, the recorder swallows it, nothing is
  recorded).
- **Privacy**: string attribute values pass `redact()` — AKIA/ASIA keys,
  `SecretAccessKey=`, private-key headers, 40+ char hex, JWT shapes,
  `password=`/`token=` patterns, base64-encoded credential variants, and a
  Shannon-entropy heuristic all yield `"[REDACTED]"`. The first-party
  `kiro_crew.security` scrubbers (`redact_credentials`,
  `redact_exfiltration_urls` — both return `(cleaned, warnings)` tuples) are
  also consulted. Long non-suspicious strings are truncated to
  `MAX_ATTR_VALUE_LEN` (128). With Runtime Fabric on, a label made of letters,
  digits, spaces and `_ . : -` that came back unchanged is remembered
  (`schema_fabric._UNCHANGED`, at most 1,024; a full table starts over) and is not
  asked about again: its answer depends on its text alone. A label `redact()`
  changed is never remembered, and one with any other character is asked about at
  every count: a link's answer follows the hosts the platform trusts at that moment.
- **Cardinality**: metric names + attribute values must be low-cardinality
  constants; attribute count is capped at `MAX_ATTR_COUNT` (32). Instrument
  caches are keyed by name and never evicted.

## Configuration

`TelemetryConfig` in `config/sections_telemetry.py` (parsed by `config/loader_builders.py`; section `telemetry` in
`~/.kiro/crew/config.json`):

| Field | Default | Meaning |
|-------|---------|---------|
| `enabled` | `true` | Main switch for local recording. Off = no-op recorder, nothing written. Editable from the dashboard (Settings → Privacy) as well as the config file, `kirocrew config set`, and the env var; re-resolved live, so a change takes effect without a restart. |
| `local_dir` | `""` | JSONL shard dir; empty = `~/.kiro/crew/metrics`. `~` expansion supported. |
| `export_interval_seconds` | `60` | Flush interval (floored to 1). |
| `retention_days` | `30` | Prune shards older than this many days. `0` disables age pruning; an upgraded install that stored `0` keeps it (reported by `doctor` as a superseded default) (rec #14). |
| `max_total_mb` | `100` | Opportunistic directory budget; protected active writers can temporarily exceed it. `0` disables the size cap; an upgraded install that stored `0` keeps it (reported by `doctor` as a superseded default) (rec #14). |
| `personal_app_ids` | `true` | While a build destination lists `personal` in `named_entity_namespaces`, a personal app (installed, no public id) is labelled `personal.<16 hex>` instead of `private`: a random id kept in `<data home>/metrics_personal_app_ids.json` per app name and `installedAt` (`metrics/personal_app_ids.py`). Only that destination receives it, in that exact shape, at most 50 ids per UTC day (the rest `personal.other`); every other destination, `otlp_endpoint*` entries included, gets `private`. `false` keeps every personal app `private`. |
| `otlp_endpoint` | `""` | Opt-in OTLP/HTTP metrics endpoint (e.g. `http://localhost:4318/v1/metrics`). **Empty = no collector of your own (default).** When set, aggregated metrics are ALSO pushed to this collector in addition to the local JSONL sink; requires `pip install "opentelemetry-exporter-otlp-proto-http==1.44.0"` (rec #1). Metrics signal only (spans go to `traces_otlp_endpoint`), so `_build_otlp_reader` logs a WARNING (destination name only, never the URL) when the endpoint path ends in `/v1/traces` or `/v1/logs`, and still builds the reader. |
| `otlp_endpoints` | `[]` | Opt-in list of further OTLP/HTTP metrics destinations, each with its own headers, temporality and allowlist. See "OTLP endpoint entries" below. |
| `traces_enabled` | `false` | Record OpenTelemetry spans of agent turns to `~/.kiro/crew/traces`, independent of `enabled`. See [Traces](#traces-srckiro_crewtracing). |
| `traces_otlp_endpoint` | `""` | Opt-in OTLP/HTTP traces URL; read only while `traces_enabled` is on. |
| `traces_otlp_headers_secret` / `traces_otlp_headers_env` | `{}` | Headers for `traces_otlp_endpoint`, named by a Settings → Secrets entry or an environment variable; a missing one turns trace export off. |
| `traces_conductor_mode` | `"run"` | `run`: one trace per conductor round; `turn`: one trace per turn. |
| `accept_traceparent` | `false` | While tracing is on, a valid W3C `traceparent` on an authenticated `POST /v1/chat/completions` or `POST /api/hooks/agent` parents the turn under the caller's span. |
| `beacon_enabled` | `true` | The anonymous daily heartbeat. See "Anonymous outbound telemetry" below. |
| `beacon_endpoint` | the shipped CloudFront URL | HTTPS base URL of the heartbeat; empty sends nothing, a non-https value is cleared. |
| `plan_alert_pcts` | `[]` | Plan-credit percentages (above 0, at most 1000) at which to send one notification per plan period, read when the credit pill refreshes (`dashboard/handlers/plan_credit_alerts.py`). A reading with Kiro usage windows carries no monthly credits, so it sends none. Empty = no alerts. |
| `day_spike_factor` | `0` | One notification per day in the configured `timezone` (else the machine's) when today's credits reach this many times the mean of the last 7 days that used any (at least 3 such days, at least 5 credits today), read when the credit pill refreshes. 0 = off. |

Field validation (`TelemetryConfig.__post_init__`): `export_interval_seconds`
below 1 is floored to 1; negative `retention_days` / `max_total_mb` are clamped
to `0` (cap disabled) rather than being interpreted as "prune everything".

## Opt-in, retention bounds & egress (rec #14 / rec #1)

**Default posture — recorded locally, nothing leaves the host.**
`telemetry.enabled` defaults `true`, so metrics are recorded to the local JSONL
sink, capped at 30 days / 100 MB. With it off every metric call site is a cheap
no-op and no file is written — including the session-lifetime breadcrumb, which
is gated on the same consent and fails closed. Export needs an explicit opt-in
(see "Export needs an explicit opt-in"), and `otlp_endpoint` defaults empty and `otlp_endpoints` defaults to an
empty list, so **no data ever leaves the machine unless the operator explicitly
sets an OTLP endpoint** (or the build ships a collector of its own).

**Turning recording on (four equivalent ways; the same keys turn it off):**
- **Config flag:** set `"telemetry": {"enabled": true}` in `~/.kiro/crew/config.json`.
- **CLI:** `kirocrew config set telemetry.enabled true`.
- **Dashboard:** the recording switch in Settings → Privacy, which writes the same
  key through `PATCH /api/config/kirocrew` (`telemetry.enabled` is in
  `_EDITABLE_CONFIG`). That route refuses `true` with **HTTP 409** when
  any OTLP destination resolves (`telemetry.otlp_endpoint`, a
  `telemetry.otlp_endpoints` entry, or one the build ships): `_build_recorder` attaches an OTLP reader
  whenever the active telemetry provider supplies a destination — which the public
  default does for any non-empty endpoint — so enabling from a switch offered as
  local-only would start network egress. The endpoint is chosen in the config
  file, so that is where enabling on such a host is done. Disabling is always
  allowed — a narrower local choice always composes. An unreadable config also
  fails closed with a 409. A successful write reaches the recorder
  through the config-watcher applier (`watch_config` -> `_on_config_change` ->
  `_detach` plus a background flush), not through the route itself, so the value
  applies on the very next metric rather than at the next recheck.
- **Env var:** export `KIROCREW_TELEMETRY=1` (also accepts `true`/`yes`/`on`;
  `0`/`false`/`no`/`off` force-disables). The env var overrides the config flag
  and is handy for CI / containers / one-off debugging. It gates **local
  collection only** — it never enables network egress. Resolved by the public
  `provider.env_pin()` and consumed by `provider._consent_enabled()`.

None of these requires a gateway restart: `get_recorder()` re-resolves consent
every `_CONSENT_RECHECK_SECS` (30s) and rebuilds when it moved (see "Recorder
lifecycle & threading"). The gateway process is where the session/turn/HTTP
metrics are recorded; other kirocrew processes pick the value up on their own
recheck or at their next start.

**Any `telemetry.*` change rebuilds the recorder, not just `enabled`.**
`provider.watch_config()` registers one applier on the `telemetry` section, and its
callback detaches the recorder and flushes the old provider in the background — the next `get_recorder()` then builds a fresh
recorder from the new config. That covers the settings the 30s consent recheck
cannot see: the export cadence and every other value `_build_recorder` reads
once. The recheck itself compares three things against the live recorder:
`enabled`, the `agent` pair the harness label comes from (`_agent_key`), and a
sha256 of `telemetry.otlp_endpoint` plus `telemetry.otlp_endpoints`
(`_endpoints_key`). So a process with no config watcher (the MCP gateway
daemon, through `recheck_consent`) still drops the reader of a list entry that
was turned off or removed, within one window. Registration is
idempotent per process, so a re-entered boot path cannot stack appliers that each
rebuild. The rebuild is lazy by design — `shutdown()` only drops the memo, so the
~57ms of SDK import is paid on the next metric call rather than on the config
watcher's own thread.

Beacon fields are the exception: they are read once for the boot heartbeat, so a
change to them applies at the next start.

**External OTLP egress (opt-in, off by default):** egress destinations are
**pluggable**. `_build_recorder` asks the active `TelemetryProvider` for them via
`otlp_destinations(cfg)` and attaches one `PeriodicExportingMetricReader` per
returned destination that names the `"metrics"` signal (`provider._otlp_destinations`
resolves, `provider._build_otlp_reader` builds one reader). Each destination's
host must also pass the security policy's `capabilities.telemetry` `otlp_hosts`
list (`otlp_governance.governed_destinations` before the reader is built and `otlp_governance.gate_exporter` before each export; see [governance.md](governance.md)), and a
policy that pins `capabilities.telemetry` off drops every destination. The public
`DefaultTelemetryProvider` turns a non-empty `otlp_endpoint` into exactly one
destination, so a standalone build behaves as it
did when this module constructed that exporter itself. It then adds each
`otlp_endpoints` entry and the built-in `kiro-telemetry` destination
(`metrics/kiro_export.py`): the `PRODUCT_METRICS` preset to a fixed Kiro telemetry
endpoint, with `ClientType=kiro-crew` and `machineId` (the header's hash) on every point, a reduced resource (no
install id, pid, `os.type` or `host.*`), delta temporality, no process-wide OTel credentials,
and a session that adds only `x-kiro-machineid` (a hash of the install id). It is
the one destination that exports under the recording default
(`kiro_export.exported`, applied in `_build_recorder`): an operator entry still
needs `outbound_consented`, while this one needs only recording on. No
acknowledgement gates it: its points carry `ClientType`, the build version and a
hash of the install id, nothing that names a person (no user id, email or
account), and every off switch that stops recording stops it. The stored
`dashboard.privacy_ack_version` and `dashboard.kiro_telemetry_ack_version`, which
earlier builds wrote, still load but decide nothing here, and `_endpoints_key`
does not read them. It is not returned in an LTS build or on a CI runner; a
non-default `KIROCREW_HOME` gets it like any other home. The enable refusals (the
dashboard's `telemetry.enabled` PATCH and `kirocrew telemetry enable`) ask
`kiro_export.egress_needs_written_opt_in`, which ignores it, and the collection
status reports that as `enable_refused`. A written `telemetry.enabled: false`,
including the one builds before the recording default wrote into every new
config, stays off and is not asked about again. The test suite turns it off in `test/conftest.py`. Readers are appended AFTER
the local JSONL sink, so an edition can add destinations but can never remove or
replace the sink the dashboard reads, and it supplies no cadence — the export
interval stays `telemetry.export_interval_seconds`. Nor does it supply a
TEMPORALITY: `_build_otlp_reader` passes the same DELTA map the local sink uses
(`metrics.temporality.delta_preference`, the single owner for both sinks), so one
`MeterProvider`'s two destinations cannot describe the same instrument two
different ways. It passes NOTHING when
`OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE` is set, leaving that variable
in full control: the exporter applies an explicit dict ON TOP of whichever base
the variable chose (`OTLPMetricExporterMixin._get_temporality` in the
`otlp-proto-common` package — the reader lives there, not in the SDK tree or the
http exporter tree), so passing the map unconditionally would silently override an
operator who asked for CUMULATIVE.

A destination carries `name` (a non-secret label used in logs, because the
endpoint value never is), `endpoint`, `signals`, and optionally an
authenticated `session`. The session is why the seam exists: `requests`
re-evaluates `Session.auth` per request, so a credential that rotates during
process lifetime (an OIDC/SSO id_token, STS credentials) is re-read on every
export, where `OTEL_EXPORTER_OTLP_HEADERS` — the only injection point before this
seam — freezes into the exporter's session at construction and starts returning
401 once it rotates. A destination built in code carries static headers on
`Session.headers`; one declared as data names them in `headers_env` (below).

No exporter follows a redirect (`metrics/otlp_session.py`). The `otlp_hosts`
policy and the https rule check the configured endpoint only, so a 307/308 fails
that export (one ERROR, no header values, no retry) instead of resending the batch
and its headers to a host neither checked. A supplied `session` is shallow-copied:
the same class (so a subclass that signs requests still signs them) and the same
attributes, with its own `headers` dict, so neither the redirect rule nor the
exporter's header updates change the edition's object. The legacy entry gets the session the exporter would
load itself (the OTel credential-provider one, else a plain one); that loader is
private to the SDK, and if it is missing the legacy destination keeps exporting
through a plain no-redirect session, with one WARNING (naming the credential-provider
variable, when one is set, whose session was therefore not loaded). Every session
the exporter gets has an `auth`: its own (an edition's, or the credential-provider
session's) is kept, and one without gets an `auth` that applies only the endpoint
URL's own `user:password@` (what `requests` does with no `auth`), so `requests`
never reads `$NETRC` or `~/.netrc` for the collector's host. That login would
otherwise replace a configured `Authorization` header, or add one where none was
set. Proxy and CA settings from the environment still apply.

The method must be cheap and side-effect-free per call: it is read once per
recorder build AND on every egress-posture read (the Privacy panel's status, and
each `telemetry.enabled` config write), so an edition must build its transport
once rather than acquiring a credential inside it.

Filtering is deny-by-default: a destination with an empty `endpoint`, or one aimed
at a signal this core does not emit, is dropped rather than trusted. A provider
that raises contributes nothing and is reported at WARNING, and telemetry keeps
working local-only; the same is true when the platform context cannot be composed,
because for an egress seam "no destinations" is the closed state.

**The MCP gateway daemon resolves its provider without booting.** `gatewayd` never
runs `boot_platform` (it is not the composition process; see `app_call.py`), so on
a non-standalone profile `current_context()` raises there, and a recorder that
resolves destinations through it builds local-only (its log says
`platform context unavailable; OTLP egress disabled (local-only)`).
`gatewayd._prepare_telemetry` (from `main()`) builds the recorder before the event
loop starts, composing nothing: a standalone host resolves the lazy default context,
so its `telemetry.otlp_endpoint` is live from the first build, and the pool gauges
exist from startup. A consenting host then composes ONLY the edition's telemetry
provider on a background thread through `platform.bootstrap.compose_telemetry_provider`
(the same profile resolution, admission gate, contract check and security floor as
boot, shared with `bootstrap_context` through `_checked_companion`) and hands it to
`provider.use_telemetry_provider`. NO context is installed, so every other
`current_context()` reader in the daemon keeps the behavior it had (why the daemon
composes rather than receiving destinations from its parent is recorded in
`platform-context.md`, under `mcp_gateway/daemon/telemetry.py::_compose_and_apply`). Composition builds
the edition's whole context and keeps only `.telemetry`; because it is off the boot path
and the event loop, a slow edition never delays the daemon. Only when it adds a
destination the startup build lacked is the recorder dropped and rebuilt (on the
provider's worker thread); the pool gauges, read live, lose nothing.
**Accepted limit: the startup window is local-only.** Counters and histograms the
daemon records before that rebuild (`kirocrew.mcp.backend.acquire.duration`,
`kirocrew.mcp.lazy_load.*`, `kirocrew.mcp.warm_pool.acquire`) stay in the local sink
and are never exported, because the swap replaces the MeterProvider and the OTel SDK
cannot hand its cumulative state to a new one. On a non-standalone host that window
is the composition time (about 1 s measured on an edition install) plus the rebuild,
so a backend acquired in the first seconds after a daemon start is under-counted in
the exported series. Making the first acquire wait on composition would put the
edition's start-up cost on a session's first tool call, and replaying recorded points
would need a second store; neither is worth a one-second gap per daemon start.
An off-consent daemon composes nothing
and exports nothing; a later opt-in composes lazily in the off-loop rebuild, and a
factory that raises costs egress only. Consent is re-read only inside `get_recorder()`,
which the daemon otherwise calls only when a backend is acquired, so
`daemon/sweepers.py::_telemetry_consent_sweeper` forces a re-read
(`provider.recheck_consent`) every `gatewayd._CONSENT_SWEEP_SECS` (half of
`_CONSENT_RECHECK_SECS`, so 15 s): an idle daemon stops exporting within one tick plus
the config read of a withdrawal, inside the 30 s window. The tick forces the read
rather than calling `get_recorder()`, because that one rechecks only once a full
window has passed since the worker's last stamp, which lands after the tick that
started the read; a tick per window would re-read only every other tick (about 60 s).
The resource is the one every process builds (`_resource_attributes`), with the
daemon's own `process.pid`; its `kirocrew.process.*` gauges therefore start arriving
as one more process per install, which is the per-process design described under
"One publisher per install". Its resource carries `kirocrew.process.role=gatewayd`
(absent on every other process), so a query separates the daemon's series, for
example its own RSS as `kirocrew.process.memory.rss_bytes{kirocrew.process.role="gatewayd"}`,
from the main process's without joining on `process.pid`.

Install support with `pip install "opentelemetry-exporter-otlp-proto-http==1.44.0"`. If a destination is supplied
but the package extra is
not installed, telemetry
degrades to local-only with a warning instead of crashing. The OTLP exporter
sees the same data points as the local sink: the `MetricsRecorder` facade
sanitises attributes before they reach ANY reader, and call sites are required
to pass low-cardinality constants rather than prompts, content, tokens, paths or
user ids. That sanitisation is defence in depth over the requirement, not a
substitute for it, so egress is only as safe as the call sites feeding it.

**Bounded local retention (rec #14):** because recording is on by default, both
caps are on by default too (30 days, 100 MB). An upgraded install whose stored
`telemetry` section holds `0` keeps `0` (no limit), so an upgrade cannot delete
telemetry history the user kept; `kirocrew doctor` reports those as superseded
defaults. The two caps are independent:
- *Age cap* — `retention_days` (default `30`); shards whose mtime is older than
  that window are eligible for deletion.
- *Total-size cap* — `max_total_mb` (default `100`); before an append would
  exceed the live-shard budget, the exporter rotates that shard and opens a
  fresh canonical writer. Closed shards are then deleted oldest-first until the
  combined size is under budget. The active writer is retained; with
  multiple process-local writers, enforcement remains opportunistic rather than
  a strict instantaneous directory-wide byte ceiling. In the worst case, live
  protected shards can temporarily approach the number of active writers times
  `max_total_mb` before those writers rotate and closed shards become eligible
  for oldest-first deletion.
- Either cap is disabled by setting its value to `0`.
- Before the first destructive plan in each exporter process, retention emits
  one fixed, path-free warning and defers deletion for a full 300-second prune
  interval. Operators can set either cap to `0` during that window. The notice
  is process-local; there is no persistent migration marker or format to carry
  into future releases.
- Per-PID append + rotation are lock-free. A private cross-process
  `.metrics.lock` serializes only prune sweeps; contention skips pruning but
  never discards the DELTA payload already appended. Canonical shards owned by
  live PIDs or modified within the 300-second safety window are not deleted.
- Pruning is throttled (≤ once per 300s), runs only AFTER a successful append,
  and considers only regular files matching the exact generated grammar
  `metrics-YYYY-MM-DD-PID[-ROTATION_NS].jsonl.gz`, or `.jsonl` for the plain
  shards an older build wrote; broad-prefix lookalikes, invalid
  dates, symlinks, and the lock sidecar are excluded. It is fully best-effort —
  a rotation/prune failure is logged and swallowed, never breaking export.

**Must never be recorded as attribute values:** prompts, message/tool content, token counts,
filesystem paths, user ids, and secrets. `telemetry.otlp_endpoint` is
schema-sensitive so credential-bearing collector URLs are masked by config
API/UI consumers as well as omitted from logs.

That is a contract on call sites — they emit only low-cardinality enum-like
attribute values — backed at the `MetricsRecorder` facade by the `schema.py`
guardrails (see below), which redact a string matching a known credential shape,
or clearing the entropy backstop, to `"[REDACTED]"` before it reaches an
instrument. Namespace validation is exhaustive; attribute redaction is defence
in depth with a bounded reach (`schema.py` documents where the entropy backstop
can and cannot fire), so it narrows the blast radius of a call site that breaks
the contract rather than making one impossible.

Tests: `test/metrics/test_local_exporter.py` (retention: direct age cap,
oldest-first size cap, live-writer protection, live-shard rotation, non-blocking
prune lock, append survives prune contention, both-disabled,
broad-prefix/malformed shard lookalikes ignored, export-then-prune never raises),
`test/metrics/test_provider.py` (a disabled config yields a no-op recorder, the
retention defaults, env-var opt-in/opt-out,
OTLP `None` by default = no egress, OTLP reader built when endpoint set, degrade
when extra missing, plus `TestConsentRecheck`: out-of-band enable/disable, the
rebuild and the flush both off the calling thread, a mid-rebuild disable not
undone by the build, the hot path not reading config every call, an unreadable
config keeping the live recorder, `shutdown()` applying a change without waiting
out the window and without holding the lock across the flush, and the env pin
still winning after a config edit), `test/test_collection_status_endpoint.py`
(`GET /api/telemetry/collection`: effective state, env/overlay pins, endpoint
presence without the endpoint string),
`test/metrics/test_schema.py` (redaction / namespace).

The singleton `_consolidate` session maps to the bounded `consolidation` source
label through `messaging.link`'s exact-key table. Similarly prefixed keys such as
`_consolidateXYZ` and `_consolidate:123` remain `other`; this key is not a namespace.

### Resource attributes: what identifies a series (and what egresses)

The SDK `Resource` is the payload contract for both sinks: it labels every
series on the local JSONL line AND, when `otlp_endpoint` is set, everything
pushed to that collector. `_resource_attributes()` in `provider.py` is the
single place it is built, and every value there is either a closed set or an
explicit clamp, because a resource attribute is a label on EVERY series this
process exports — one unbounded value there multiplies every instrument.

| Attribute | Value | Bound |
|-----------|-------|-------|
| `service.name` | `kirocrew` | constant |
| `service.instance.id` | the persisted anonymous install id (`beacon.install_id`) | one per install |
| `process.pid` | `os.getpid()` | one per live process |
| `kirocrew.process.role` | `gatewayd` in the MCP gateway daemon (`provider.mark_gatewayd_process`, called by `gatewayd._prepare_telemetry` before its first build); ABSENT in every other process, so their resources are unchanged | one constant value |
| `kirocrew.harness` | the install's CONFIGURED default harness: global `agent.acp_backend` in its config spelling (any id in `ACP_BACKENDS_KNOWN`, for example `kiro`, `kas`, `claude`, `codex`), or `claude_code` when `agent.provider` is `claude_code` (`metrics/harness.py::set_configured`, read from the same config load as the `telemetry` section) | CLOSED: `ACP_BACKENDS_KNOWN` + `claude_code` / `unknown` / `other`; one value per process |
| `service.version` | build version, release-clamped via `beacon.release` | `major.minor.patch`, no build stamp |
| `os.type` | `linux` / `darwin` / `windows` | CLOSED, else `other` |
| `host.arch` | `amd64` / `arm64` / `x86` | CLOSED, else `other` |
| `process.runtime.name` | `cpython` / `pypy` / `jython` / `ironpython` | CLOSED, else `other` |
| `process.runtime.version` | `beacon.python_minor()` | `major.minor`, never the patch |
| `host.cpu.logical_count` | `os.cpu_count()` | small integer |

Two identities, deliberately separate. `service.instance.id` counts DEVICES: a
random UUID persisted on disk, never derived from hostname or username (which
on a corporate desktop routinely embed the employee's alias), and stable across
restarts so "this install over time" survives them. `process.pid` counts
PROCESSES: one install runs several telemetry-enabled processes at once (the
gateway plus spawned agents/apps each build their own recorder), and with an
install-scoped resource alone their gauges and cumulative counters would
interleave into one corrupted series at a backend. Collapsing the two would
report one machine's 6-8 processes as 6-8 machines.

**Why the install id may egress while `kirocrew.process.start_time` may not.**
The start-time token is a host-local process fingerprint that exists only to
make the aggregator's cumulative-reset detection deterministic; it has no
fleet-level question to answer, so it is stamped on the JSONL line and kept off
the `Resource` (see `local_exporter.py` above). The install id is the opposite:
it is the only thing that can answer "how many distinct devices", it is random
rather than derived, and it is the SAME id the beacon already sends. Note that
omitting the key does not yield an unlabelled resource — the SDK substitutes
its own per-process uuid4, i.e. a fresh series set per restart — so the choice
is between a stable anonymous id and per-restart churn, not between an id and
no id.

The id is MINTED in `_build_recorder()`'s live branch, immediately before the
resource is assembled, so the first export already carries it and no startup
window can leak the SDK's substitute. That branch runs only under consent True,
so an install with telemetry off creates nothing. Consequence to know: enabling
metrics is what creates the beacon's install-id file, even on a host that has
the beacon itself disabled.

Deliberately ABSENT: the distribution channel (the beacon's data-minimization
pass removed its channel field, because channel sharply narrows the crowd a
stable id hides in — stamping it on every metric payload would quietly undo
that decision) and an install type (no reliable detection today; a guessed
label would be confidently wrong). Both are guarded by a regression test.

Tests: `test/metrics/test_resource_attrs.py`.

### The `harness` label

Which agent harness ran the work, in one closed vocabulary owned by
`metrics/harness.py`. The values are DERIVED from
`agent_sdk/backends.py::ACP_BACKENDS_KNOWN` in their config spelling
(`backend_to_stored`, so kiro-cli is `kiro`), plus `claude_code` (the
`agent.provider == "claude_code"` seam, which wins over the backend id),
`unknown` (nothing to resolve at the emit point) and `other` (an id outside the
known set, for example one an edition registered). A harness added to
`ACP_BACKENDS_KNOWN` joins the set with no edit here. Two readings:

| Reading | Where | Value | Answers |
|---------|-------|-------|---------|
| `kirocrew.harness` | RESOURCE attribute, every series | the install's configured default (global `agent.acp_backend`) | how many installs chose which harness |
| `harness` | POINT attribute on `kirocrew.session.started`, `kirocrew.session.duration`, `kirocrew.turn.duration` and the usage family (`kirocrew.turn.tokens` / `credits` / `cost_usd`) | the session's EFFECTIVE harness, per-session and per-agent overrides included | sessions, lifetimes, turns and spend per harness |

**Refresh.** A resource is fixed for the life of a MeterProvider, so the
resource value is read in `_build_recorder()` from the same config load as the
`telemetry` section. `watch_config()` subscribes the rebuild to
`agent.acp_backend` and `agent.provider` as well as `telemetry`, so a change to
either drops the recorder and the next metric rebuilds with the new label (the
gateway; a short-lived process keeps the value it booted with). A process that
registers no watcher, such as the MCP gateway daemon, gets the same rebuild from
the consent recheck: the build records the raw `agent.acp_backend` /
`agent.provider` pair it read (`_built_agent_key`), and `_consent_worker`
rebuilds a live recorder when the pair on disk differs. Downstream that reads as
a new series set from the change on.

**Series bound.** The resource attribute adds no series inside a process: it
has one value per process, so it only partitions installs. The point attribute
multiplies `kirocrew.session.started` and `kirocrew.session.duration` by at most
the size of the set (`len(HARNESS_VALUES)`: the known backends plus three), and
in practice by the number of harnesses one install actually runs, usually 1 or 2
(the default plus a member override). On `kirocrew.turn.duration` and the usage
family, which already carry `model`, it is close to free: each harness serves its
own model ids (`model_id_namespace`), so `model` already mostly determines
`harness`, and the real growth is bounded by the (model, harness) pairs an
install runs, not by the product of both sets. A (model, provider) series splits
only for an id that more than one harness the install runs serves: kiro-cli and
KAS share the `acp` namespace, and an id such as `auto` is offered by several
harnesses. So the split is at most the number of harnesses the install runs
(usually 1 or 2), and never more than `len(HARNESS_VALUES)`. This bound is
derived from the code; no multi-harness export has been measured.

**Session duration.** The start records the harness twice: in memory
(`_start_harnesses`, written and popped with `_live_starts`) for a clean end, and
in the crumb for a crash backfill. A crumb written before the field existed, or
holding a value outside the set, reads as `unknown`.

Process-level metrics (gateway boot, HTTP requests, MCP pool, crew log health,
inventory gauges) have no session, so they carry only the resource attribute.

Tests: `test/metrics/test_harness_label.py`.

### Per-destination narrowing: the export allowlist, point attributes, resource

The table above is the resource EVERY sink gets, and the roster below is the
instrument set every sink gets. That is the right answer for the local JSONL sink
and for an operator's own collector: both are the operator's own machine talking
to the operator's own backend. It is the wrong answer for a destination that may
receive only part of it -- a product destination reporting how Kiro Crew is used,
whose exported set is a reviewed list rather than everything the process happens
to record.

So `OtlpDestination` carries four optional NARROWING fields. Each can only
reduce or label what THAT destination receives; none of them can widen anything,
reach the local sink, or touch another destination. All four default to no
narrowing, so a destination that sets none of them gets the full payload, less
the held names (`HELD_FROM_EXPORT`, dropped for every destination).

| Field | Default | What it does |
|-------|---------|--------------|
| `allow: frozenset[str] \| None` | `None` | A metric whose name is not in the set is dropped before encoding. `None` sends every metric collected except a name in `HELD_FROM_EXPORT`, which no destination receives whatever its `allow` says ([Held from export](#held-from-export)). Full instrument names, `kirocrew.` prefix included. |
| `point_attributes: Mapping[str, str]` | empty | Fixed pairs added to every exported data point of this destination. |
| `resource_allow: frozenset[str] \| None` | `None` | This destination's batches carry a `Resource` reduced to these keys. A key the shared resource does not set is simply absent. |
| `named_entity_namespaces: frozenset[str]` | empty | The namespaces whose `<namespace>.<app>` `Entity` values (apps from a registry the edition named) this destination may see. Any other namespaced `Entity` is sent as `private`, with that point's `entity_version`; empty names nothing. The local sink and `telemetry.otlp_endpoint*` entries keep names. `personal` is special: a `personal.*` value is sent only to a destination that lists it, only as `personal.<16 hex>` or `personal.other`, and the `otlp_endpoint*` entries do not keep it (`telemetry.personal_app_ids`). Counter points left with the same attributes are summed into one, so the destination sees one `private` series. |

`metrics/destination_filter.py` enforces all four as an exporter WRAPPER that
`_build_otlp_reader` puts around that destination's own exporter. The descriptor
declares the narrowing; the core performs it. Four properties follow from where
the wrapper sits:

- **Containment is structural.** A wrapper only ever sees batches handed to its
  own exporter. The local sink and every other destination read their own, and a
  destination that narrows nothing is handed the unwrapped exporter object -- there
  is no wrapper in its path to differ by.
- **Nothing shared is mutated.** A collected batch arrives as SDK dataclasses
  whose nested objects a sibling exporter may also hold, so every narrowed level
  is rebuilt with `dataclasses.replace` rather than assigned in place. That also
  keeps it correct as the SDK adds fields (such as `NumberDataPoint.exemplars`).
- **It fails closed.** If the narrowing itself raises, the batch is DROPPED and
  the first occurrence logs one WARNING (the rest are debug, because a per-minute
  reader would otherwise write a line per interval forever). Forwarding the
  unnarrowed batch is the one outcome that would turn a bug here into an egress
  of data the destination was never allowed.
- **Temporality stays a core decision.** The wrapper mirrors the wrapped
  exporter's `_preferred_temporality` and `_preferred_aggregation`, which
  `PeriodicExportingMetricReader` reads at construction -- answering `None` there
  would silently put that destination back on the SDK's CUMULATIVE default while
  the local sink stayed on DELTA.

**A point-attribute key is refused, not dropped.** Keys are checked at
construction against `destination_filter.ALLOWED_POINT_ATTRIBUTE_KEYS`
(`ClientType` and `machineId` today), and an unreviewed key raises. `_build_otlp_reader`
turns that into "this destination gets no reader", so the cost is one
destination's egress and local collection continues. Dropping the label instead
would publish a series the receiving side cannot route, with only a debug line to
say why. Keys are a reviewed non-secret set and are named in that log; attribute
VALUES are never logged, least of all beside an endpoint that may carry a
credential. On a key collision the destination's fixed value WINS over one
already on the point: the value is a constant fixed at construction and a
receiving side routes on it, so a call site must not be able to steer it.

`PRODUCT_METRICS` in `metrics/product_metrics.py` is the reviewed set a product
destination exports under. Names are spelled as literals there because
`metrics.turns` imports `metrics.provider` at module scope and the recorder reads
the set, so importing the declaring modules would close a cycle;
`test/metrics/test_product_metrics.py` resolves every name against its declaring
constant instead, and fails on a name with no instrument or on one that is a
histogram or an up/down counter. Counters and gauges only: a fixed-bucket
histogram's boundaries may not survive a receiving backend, so a distribution is
exported as a bucket-labelled counter.

Being a real counter is not sufficient. Every attribute value on an exported
series has to come from a closed enum, which the kind check cannot see, so a
metric carrying an open value is held out by name with its reason:
`kirocrew.turn.tokens` is wanted and its instrument exists, but its `model` value
is the configured model id, drawn from no set this repo controls -- on a non-Kiro
backend it can be a provider resource id, so its range is whatever that provider
names and whatever the person pointed the backend at. `provider` is configured
the same way. It waits for a bucketed or enumerated stand-in for those two. A negative test asserts each holdout stays
absent and that its name resolves to a real instrument, so the guard cannot pass
on a typo and putting a name back means deleting a line that states why it was
out.

<a id="held-from-export"></a>**Held from export.** `product_metrics.HELD_FROM_EXPORT`
names the metrics no network destination may receive until a privacy sign-off:
a maintainer's decision, recorded on the pull request that lifts the hold by
taking the name out of the set. `provider._build_otlp_reader` builds the reader
of every destination (the built-in Kiro destination, each
`telemetry.otlp_endpoint*` entry, each destination an edition supplies, the
collector an LTS build's policy names) and wraps its exporter last in
`destination_filter.hold_back`, which drops a held name before the
destination's own narrowing runs, so an `allow` of `None`, a preset and a list
that names it all send nothing of it. The local sink is not wrapped. The set is
empty today; with nothing held, `hold_back` returns each exporter unwrapped.
`test/metrics/test_held_from_export.py` pins both directions with a test-only
name.

Tests: `test/metrics/test_destination_filter.py` (one provider with the real local
sink plus narrowed and un-narrowed destinations attached at once: the allowed
metric only, the fixed attribute on every point, the reduced resource, both other
sinks untouched; then the nearby inputs -- an empty allowlist, an allowlist naming
an unknown metric, observable gauges, existing attributes preserved, a collision
on the fixed key, two destinations with different allowlists, a resource key the
build does not set, a refused key, and a raise inside the narrowing),
`test/metrics/test_product_metrics.py` (allowlist membership, instrument kind, the
open-attribute holdouts, and selftests that drive each rejection those checks rely
on).

### OTLP endpoint entries: `telemetry.otlp_endpoints`

Every OTLP destination built from config is an entry, parsed by
`metrics/otlp_endpoints.py` into one `OtlpDestination` each, in this order:

1. `telemetry.otlp_endpoint`, when non-empty: the first entry, named
   `telemetry.otlp_endpoint`, not validated and carrying no narrowing.
2. `telemetry.otlp_endpoints`: the operator's list. The loader keeps only the
   shape (a list of objects); each entry is checked when destinations resolve.

`DefaultTelemetryProvider.otlp_destinations` returns
`otlp_endpoints.config_destinations(cfg)`. A build that ships its own collector
returns it from its provider's `otlp_destinations`, after
`config_destinations(cfg)` so the operator's entries stay. That is the whole lock
mechanism: a destination code returns is not config, so no config value removes
or disables it, and no new seam is needed. `otlp_endpoints.label_sources` marks
each resolved destination `otlp_endpoint`, `otlp_endpoints` (equal to the
descriptor an operator entry produces, each entry matched once) or `provider`
(anything else, reported `locked`). Matching is by the whole descriptor, not the
name, so an operator entry that reuses a build collector's name cannot relabel it.

Entry keys: `name`, `endpoint` (required, `http(s)://` with a host, at most
`MAX_ENDPOINT_LEN` characters), `enabled` (a boolean; any other value refuses the
entry, so a mistyped opt-out never exports), `headers_env` (at most
`MAX_HEADERS` pairs), `temporality` (`""` / `cumulative` / `delta`), `allow`
(a list of names, or a preset name from `otlp_endpoints.ALLOW_PRESETS`:
`PRODUCT_METRICS`), `point_attributes`, `resource_allow`. A malformed entry,
including a shape no check anticipated, is skipped with one WARNING per process
naming the entry and the field, never a value; it never stops collection. The
warn-once memory keeps a 16-byte digest per warning, at most `MAX_WARNED` (256),
and clears when full, so config revisions that are later discarded do not
accumulate in a long-lived gateway. An
unknown `allow` preset refuses the entry: an allowlist must not fail open into
"send everything". At most `MAX_ENTRIES` (16) are read. These bounds are
arbitrary safety bounds on threads and retained memory, not tuned values.
There is no key for a literal header value: an entry carrying `headers` is
refused with a warning that points at `headers_env`, so no credential has to be
written into `config.json`, where the dashboard and the agent's settings
diagnosis can read the config.

Three fields on `OtlpDestination` carry what an entry needs at reader build:

- `headers_env` -- header name -> environment variable name, read by
  `_build_otlp_reader` when it builds the exporter. An unset or blank variable
  refuses that destination (no reader, one warning naming the variable), so a
  secret never sits on the descriptor or in `config.json`.
- `temporality` -- `""` keeps `temporality.otlp_preference()`; `delta`
  (`otel_delta_preset`) and `cumulative` (`cumulative_preset`) pin every
  instrument kind for that reader only, so the OTel variable cannot move it.
- `process_env_credentials` -- `True` (the default, and the legacy
  `otlp_endpoint` entry) leaves the exporter's fallbacks in place: with no headers
  of its own it sends `OTEL_EXPORTER_OTLP_METRICS_HEADERS` /
  `OTEL_EXPORTER_OTLP_HEADERS`, and with no `session` it may load the OTel
  credential-provider session. Every `otlp_endpoints` entry is `False`:
  `_build_otlp_reader` passes a header map that stays truthy when empty
  (`_OwnHeadersOnly`, because the exporter reads `headers or <env>`) and a plain
  `requests.Session`, so the entry sends only its `headers_env` headers. Those
  variables were set for one collector; without this, adding a second entry with
  no headers would send the first collector's credential to the second host.

Gates are unchanged and apply to every entry because every entry is a
destination: the consent gate in `_build_recorder` runs before any is resolved,
`otlp_governance.governed_destinations` applies the `otlp_hosts` check, and
`gate_exporter` re-checks each export. An LTS build blanks both local keys
in `_edition_locked_view` (`CONFIG_PATH_LOCKS` names both).

The config view masks the whole `telemetry.otlp_endpoints` value
(`core_config_view._masked_config_dict` masks every string under a container
marked sensitive), because entries can carry endpoint userinfo. The agent's
settings diagnosis (`change_cards_settings.non_default_settings`, behind
`diagnose_settings`) reports any path the schema marks sensitive, or that sits
inside a sensitive field, only as `{set: bool}` (`_schema_sensitive`, through
`config.validation._is_sensitive_path`), whatever its key names look like.

Disclosure: `otlp_egress_listing(cfg)` returns the labelled set before the policy
check, and `otlp_egress_active` is `bool()` of it. A configured entry is listed
even when its reader would be refused for a reason that can lift with no change by
the person (an unset `headers_env` variable, a host the policy refuses today).
`GET /api/telemetry/collection` returns it as `otlp_destinations: [{name, source,
locked}]` -- names only, never an endpoint or host -- and Settings -> Privacy lists
those names under its egress note.

Tests: `test/metrics/test_otlp_endpoint_list.py` (the legacy string unchanged,
parsing, refusals and bounds, a build-shipped destination next to operator
entries, the gates on it, reader headers and temporality, the disclosure listing,
and loopback wire tests: two destinations where the second is narrowed and
authenticated from the environment, and the OTel header variable reaching the
legacy entry but not a list entry), `test/test_change_cards_settings.py`
(the diagnosis withholds schema-sensitive fields), `test/test_config_patch_otlp_endpoints.py`
(a list entry and a build-shipped destination each refuse the enable; the list is
not PATCH-writable; the config view masks it).

## Instrumented signals

| Metric | Type | Attrs | Site |
|--------|------|-------|------|
| `kirocrew.acp.child_permission.denied` | counter | `surface` (`runtime` / `session_handle` / `subagent`), `reason` (closed denial reason) | `acp/runtime_host_requests.py::_audit_denied_off_loop`, `acp/session_handle_permissions.py::_audit_handle_reject`, and the subagent's permission narrator (`subagent_manager/run.py::_SubagentNarrator`); one point per backend-child permission request rejected before it can become a silent hang. |
| `kirocrew.acp.child_permission.routed` | counter | `surface` (`runtime`) | `acp/runtime_reader_loop.py` when a child permission request reaches the mode-parity pipeline. Together with `.denied`, this accounts for handled child permission requests. |
| `kirocrew.acp.dropped_frames` | counter | `method_class` (`permission` / `update` / `replay` / `other`) | `acp/runtime_frame_accounting.py::_note_dropped_frame`; counts unroutable ACP frames without exposing backend method names. A non-zero `permission` series is the hang-regression signal. `replay` is a turn replayed for a `session/load` (the KAS resume and the park before it, the KAS MCP re-injection reload) before its session is registered, which the load drops by design. A replay the engine does not mark (`_meta.kiro.replay`; kiro-cli marks none) is still counted `update`. kiro-cli's informational notices at session start that Crew does not read (`KAS_UNREAD_SESSION_START_NOTICES`) are not counted. |
| `kirocrew.acp.kiro_limited_requests` | counter | `cause` (`user_limit` / `model_load` / `gateway`), `outcome` (`retrying` / `failed`), `in_flight` (`0-1` / `2-4` / `5-9` / `10-19` / `20+` / `unknown`) | `acp/request_limit_gate.py::count_limited`; one point per request Kiro limited. `retrying` is a wait the engine announced and absorbs itself (`acp/kas_wait_notices.py::count_wait`, once per frame however many sessions share the engine), `failed` a Kiro prompt that ended on the limit (`acp/user_rate_limit_errors.py::pace_user_rate_limit`, and `count_gateway_limit` there for the organization's own gateway); one prompt can count under both. A wait of 2 s or less is not announced, so it is not counted. `in_flight` is the prompts this process had with Kiro at that moment, `unknown` with no gate installed. |
| `kirocrew.acp.skill_view.fallback` | counter | `outcome` (`loaded_after_retry` / `refused_unloaded` / `refused_unprepared` / `refused_superseded`) | `acp/runtime_mode_activation.py::_activate_mode_bracketed`; one point per `session/set_mode` that did not land on the freshly prepared skill-view alias first time: loaded after a forced reload, or the session start refused because the host never loaded it, no view could be prepared, or a concurrent start adopted a newer view of the agent (or began one that did not complete) while this one's `set_mode` was pending. More than a trickle of `refused_unloaded` or `refused_unprepared` means the host is not loading published aliases; `refused_superseded` means session starts overlapped an edit to the same agent's spec, or a newer preparation that did not complete. Starting again uses the new view when it offers the agent; when the new view refuses the agent, starts keep failing until the spec is fixed. |
| `kirocrew.turn.timeout.cause` | counter | `path` (`provider_timeout` / `dashboard_ceiling`), `awaiting_permission` (bool), `children_announced` (bool) | `_on_complete` in `dashboard/chat_turn/turn_stats.py` and `dashboard/turn_dispatch.py`; attributes the two timeout exits to a pending permission prompt and announced child work. |
| `kirocrew.session.idle_expired` | counter | `turn_active` (bool), `orphaned` (bool) | `session_cleanup.py`; emitted after an idle/orphan sweep successfully resets a session. |
| `kirocrew.session.runtime_reconcile` | counter | `unowned_alive`, `owned_dead`, `owned_alive`, `killed`, `would_kill`, `forgotten`, `leaked_untracked`, `leaked_rss_bytes`, each a bool (that count was non-zero) | `session_cleanup.py::_reconcile_runtimes_hook`, one point per runtime-reconcile pass whose reading is supported (`runtime_reconcile.py`, `as_counter_fields`). Each field is a bool rather than the count, so a byte sum or pid count does not open a new series on nearly every pass; the counts stay on the reading the dashboard serves. |
| `kirocrew.session.startup.duration` | histogram (ms) | `outcome` (`ready` / `cancelled` / `timeout` / `auth_required` / `error`, plus the named start failures listed in acp-client.md), `spawned` (bool), `channel` (conversation source), `backend` (harness id; Kiro CLI's `""` files as `kiro`) on both sites, + `phase` (`total` / `spawn_init` / `session_new` / `session_load` / `set_model`, and the steps inside the two session phases: `session_new.compose` / `.gate_wait` / `.rpc` / `.mode` / `.mcp_ready`, `session_load.compose` / `.rpc` / `.mode` / `.mcp_ready` / `.retry`, and the steps inside `compose`: `session_new.compose.mcp` / `.agents` / `.steering`, `session_load.compose.mcp` / `.agents`), `resumed` (bool) on the kiro path | Two sites. **`AcpClient`** (claude, the other `AcpClient`-spawned harnesses, and the knowledge pool's `AcpWorker`): `acp/client_start.py::AcpClient.ensure_ready()` — times cold-start (spawn + session init) and emits in a `finally` so every exit path is measured, with no `phase` attr; a client built with no session key files under `channel=unknown`. **kiro** (default): `providers/acp_runtime_start.py::_emit_kiro_startup_metric` — one `phase=total` point PLUS one point per internal phase; `spawned` is unconditionally `True` because `_start_kiro_runtime_impl` always spawns a fresh runtime (the warm fast-path returns before reaching either site and is NOT measured). `outcome` defaults to `"error"` so an unexpected exception is never mislabeled `"ready"`, and is `"cancelled"` when an `asyncio.CancelledError` ended a start that was not already failing (Stop, a closed chat, a reset), or `"timeout"` when that cancel is a caller's expired `kiro_crew/startup_deadline.py::startup_deadline` (both ready waits in `connections/mint.py` and `agent_sdk/drivers/acp.py::run_kiro_native_commands`). The dashboard's startup-fault count excludes `ready` and `cancelled`, as the turn fault rate excludes a cancelled turn, and counts `timeout`. Consumers MUST treat only the end-to-end point (`phase` absent or `total`) as a startup — the phase points are components of one startup. `channel` comes from `messaging.link::telemetry_channel_of`, a closed label set (an unrecognised key classifies as `other`, never the key itself) answering WHICH surface paid the cost; `resumed` separates the `session/load` path from `session/new`. `session_load` is recorded only when a resume was attempted, and `session_new` only when `create_session` actually ran, so a resumed startup never reports a near-zero `session_new`. A `<parent>.<step>` point is one step inside that parent, added to the provider's phase map by `acp/runtime_session_create.py::create_session` and `acp/runtime_session_load.py::load_session`: `compose` builds the request, `gate_wait` is the session-start gate (its lookup and its queue wait, of which `turn_timing`'s `session_new_wait_ms` is the queue part), `rpc` the request and its answer, `mode` the agent's activation and `mcp_ready` the MCP readiness wait; `session_load.retry` is the backoff between load attempts (`providers/acp_runtime_start.py::_load_session_with_retry`), and a load's other steps sum over its attempts. A `<parent>.compose.<step>` point is one step inside `compose`, added with `compose`, so an attempt that fails inside `compose` adds neither: `compose.mcp` builds the session's MCP server array (the pooled servers and a Bot's mounts), `compose.agents` the per-session agent payload (`acp/runtime_session_setup.py::_kas_custom_agents`, which a load builds only on Kiro Agent), and `session_new.compose.steering`, on a Bot's new session only, reads the documents its context records (a load reads none). `compose.agents` and `.steering` are near zero on Kiro CLI, which takes its agent and reads those documents at spawn (in `spawn_init`). The rest of `compose` is in none of the three. Each step runs inside its parent's window, so it never exceeds it. Every step after `compose` is added in a `finally`, so a failed start keeps the steps it entered. The rest of a parent is in no step: the handle setup between the answer and the mode, the KAS park before a load, a per-session host's own setup before the request is built, and the provider's own work (a respawn of a runtime that died during a resume included). `set_model` is the configured pin's write, except on a KAS start that sent the pin during its MCP wait (`providers/kas_start_pin.py`): there it is only the part of the pin's write that ran after `create_session` returned, without the effort write that follows it. |
| `kirocrew.chat.first_token.duration` | histogram (ms) | `channel`, `first_turn` (bool), `resumed` (bool) | `dashboard/chat_turn/turn_stats.py::_emit_ttft_metric`; user-message-to-first-visible-token latency for top-level user prompts. Own bucket family `_STARTUP_BUCKETS_MS`. |
| `kirocrew.session.pool.decision` | counter | `outcome` (`hit` / `miss_empty` / `bypass_member_capabilities` / `bypass_resume` / `bypass_stateless` / `bypass_member` / `bypass_desktop_agent` / `bypass_one_turn` / `bypass_app_launch` / `bypass_restricted_context` / `bypass_member_context` / `bypass_cwd` / `bypass_env` / `bypass_shared_scratch` / `bypass_remote_environment` / `bypass_backend_override` / `bypass_effort` / `bypass_crew_oauth_bridge` / `bypass_subagent_mcp` / `bypass_parent_denies` / `bypass_session_masks` / `bypass_spawn_policy` / `bypass_kas_jobs` / `bypass_model_at_launch` / `bypass_required_run` / `disabled` / `other`), `channel` | `session_parts/runtimes.py::SessionManager._record_pool_decision`, one point per `get_or_create` warm-pool decision. Exactly one reason is reported per decision — the disqualifiers form a disjunction, so branch order picks the reported reason, not the outcome. Deliberately a counter rather than an attribute on the startup histogram: "was the pool used" and "how long did startup take" are separate questions, and crossing them would multiply every phase series. `bypass_resume` quantifies how often a `resume_sid` disqualifies a session from the pool, and `bypass_shared_scratch` how often a dedicated subagent cold-starts to mount its parent's scratch. `bypass_model_at_launch` counts model-pinned chats on a harness that takes its model only at launch (`ACP_BACKENDS_MODEL_AT_LAUNCH`): the pooled process cannot switch, so it is discarded and the chat cold-starts on its pin. `bypass_crew_oauth_bridge` counts chats that cold-start because they would reach a Crew-owned Connection through the gateway bridge, which a pooled process (projected with no session key) does not carry. `bypass_desktop_agent` counts desktop agent chats, whose session tools a pooled process, which listed its tools for no session, does not hold. `bypass_session_masks` counts sessions whose edition `SandboxPolicy.session_masks` answer hides anything, which a process spawned for no session cannot carry. `bypass_spawn_policy` counts claude chats whose profile adds the sub-agent ask rules a pooled process, which asked the spawn policy for no session, does not carry (claude-code-provider.md). `bypass_kas_jobs` counts Kiro Agent chats that cold-start because they get background jobs, which a pooled session (started for no session key, so with jobs stated off) does not carry. `bypass_required_run` counts app runs that require a harness guarantee (a `required_pick`): the session-start check is made against the envelope Crew builds for that session, which a pooled child does not carry. Values are pinned by `session.POOL_DECISIONS`, which lists every reason `get_or_create` assigns (a test reads the assignments), so no reason folds into `other`. |
| `kirocrew.session.resume.outcome` | counter | `outcome` (`loaded` / `fallback_replay` / `no_session_file`), `channel` | `providers/acp_runtime_start.py::_emit_kiro_startup_metric`, emitted only when a resume was attempted. Distinguishes a lossless native resume from the degraded fallback (fresh `session/new` plus history replay on the Kiro Crew side, taken when `session/load` exhausts `_RESUME_MAX_ATTEMPTS` against a stale lock) and from a resume skipped because the session file was gone. |
| `kirocrew.session.duration` | histogram (ms) | `end_reason` (`reset` / `removed` / `unclaimed` / `destroyed` / `discarded` / `shutdown` / `retired` / `recycled` / `evicted` / `crashed`), `session_source` (via `messaging.link::telemetry_channel_of`), `harness` (the EFFECTIVE harness its start recorded; see "The `harness` label") | `metrics/sessions.py::record_session_ended` (or `record_sessions_ended` for a path that drains many keys at once) for every clean end; `metrics/sessions.py::backfill_crashed_sessions` for `crashed`. **Why the reason is passed in, never derived.** There is no single teardown funnel: `SessionLifecycleService` (its bodies in `session_lifecycle_parts/teardown.py` and `session_lifecycle_parts/fleet.py`) holds six end paths that each pop the registry themselves (`reset` / `remove` / `remove_if_unclaimed` / `destroy` / `discard_conversation` / `close_all`), and four more pop it outside all of those — `retire_kiro_identity_sessions` reports `retired` for the sessions it tears down on an identity change, `reload_provider_factory` reports `retired` too for the registry it clears on a provider switch (both are "this process is no longer the right host for these sessions", which is why they share a label rather than minting a second one), `session_compaction.py::CompactionCoordinator._recycle_held` reports `recycled` (context overflow replacing the provider in place), `session_background.py::recycle_heartbeat` also reports `recycled` (the background runtime replacing its own session at cycle end), and the two dead-provider evictions (`session_allocation_parts/eviction.py::_evict_stale_session` and the same liveness check inside `session_allocation_parts/get_or_create.py::get_or_create`) report `evicted`, except that a LIVE provider evicted at its claim because `agent.sandbox` is now stricter than its spawn tier reports `retired`, because that process is no longer the right host for it either. So each site states its own `end_reason`, the same contract `metrics/turns.py` holds its callers to. Every path calls this while it still holds the session registry lock, in the same event-loop tick as its `_sessions.pop`: the pop and the histogram record are both in-memory and both happen before the call's single suspension point, and a later call lets a racing cold start register a SUCCESSOR under the reused key whose record the predecessor's teardown then consumes. `reset` is a PATH label rather than a cause — the idle sweep and a slot reset both reach teardown through it, and the finer causes are already counted by `kirocrew.session.idle_expired` and `kirocrew.watchdog.recovery.outcome`; the other four are separate precisely because they never take the `reset` route. **EVERY registry removal must record an end, and that is a correctness requirement rather than a completeness one.** An unrecorded removal does not merely lose a sample: the crumb below survives it, so the next boot reports the session as `crashed` — a failure that never happened, injected into the one population this histogram exists to measure. Four such paths shipped unrecorded and were caught in review, which is why the gate for this is `test_every_registry_removal_records_an_end`, a fail-closed AST walk over every module that mutates the registry (recognising `pop`, `del` and `clear`) rather than a hand-kept list of method names that a new path silently escapes. **The crumb is what makes a crash countable.** A start time held only in memory dies with the process, which is exactly the population most worth measuring, because a crash runs no teardown path at all. So `record_session_started` drops one small JSON file under `<data home>/metrics/open-sessions/`, named by SHA-256 digest of the session key PLUS the writing pid and the start time, with the key stored inside (keys carry channel ids and slot names and are not filesystem-safe; `session_map.json` already holds every key in the same data home, so this is not new exposure). **The name identifies the writer and the generation, not just the key, and that is what makes every unlink here safe.** A session key is not unique across processes — `BACKGROUND_KEY` is a fixed constant, so a `kirocrew run` and the gateway hold the same key at the same time with a live session each — so while the name was the digest alone they shared one file, and whichever ended first unlinked the other's record; the locks in this module are THREAD locks and never spanned processes, so nothing here could have prevented it. With the writer and the generation in the name, a crumb can only ever be removed by the session that wrote it. Three consequences follow. A clean end unlinks the ONE generation it can name, and an end with no live table entry unlinks NOTHING — the files sharing that digest belong to other processes or earlier runs, and removing them is precisely the bug the name now prevents. A start that displaces a live generation of the same key, and an eviction under `_MAX_LIVE_SESSIONS`, must each reap the generation they orphan, because once the table forgets a generation nothing can ever name its file again; both ride the same awaited worker hop as the start's own write, so those unlinks stay off the event loop without opening a second cancellation window. And the backfill legitimately finds SEVERAL files for one key, each a distinct session judged on its own recorded owner. Whatever survives to the next boot is a session that never ended cleanly, which `backfill_crashed_sessions(started_before)` emits as `crashed` and unlinks; it is also the only reader of these files, so an unparseable crumb is reaped there rather than by an end unlinking blind. A crumb that exists but cannot be READ (an `OSError` other than `FileNotFoundError`) is kept with one DEBUG line naming the error class: its owner cannot be judged, so it waits for a later boot (`test_session_crumb_unreadable.py`). `started_before` is the calling process's own start time, so a crumb at or after it is left alone. **The crumb also records WHO owns it — the writing process's pid plus a per-process start identifier — and the backfill skips any crumb whose owner is still running.** The cutoff alone was not enough: it only ever protected THIS process's own crumbs, and `cli.py` and `eval/runner.py` each build their own session manager against the same data home, so a `kirocrew run` session started before the gateway booted was read as a crash. That both invented a sample and deleted the live crumb, losing the real crash that session might later suffer. The start identifier is what makes pid reuse safe: a recycled pid belongs to a different process and must not look like the owner, and that includes reuse of the CURRENT process's own pid — a container hands the gateway PID 1 on every restart, so a crashed predecessor's crumb arrives carrying this process's pid, and skipping it on the strength of the pid alone meant its crash was never emitted and its file never cleaned on any later boot either. **Liveness comes from `platform_compat.pid_exists`; the start identifier only refines it.** `get_process_start_id` returns None for any process the caller may not introspect, and its own contract says a None must NOT be read as a mismatch — using it as the liveness test would judge dead every owner it cannot introspect and reap live sibling sessions. The ownership check fails CLOSED — a live pid whose identity cannot be read counts as running, so an ambiguous crumb waits for a later boot rather than becoming a fabricated crash; losing a real crash sample costs one data point, inventing one corrupts the population this instrument reports. A crumb with no ownership recorded (written before this field existed) falls back to the cutoff alone. **A registration that never became a session is discarded, not ended:** `discard_session_start` pops the table entry and unlinks that generation's crumb WITHOUT emitting, for the cancellation window between inserting a session into the registry and finishing its start record — a session that never lived has no lifetime to report, and it must not be left as a crumb the next boot calls a crash. It is deliberately not an eleventh `end_reason`, because those describe how a live session ENDED. **Exactly-once accounting.** A crumb is consumed at most once, so the teardown paths — which are NOT mutually exclusive, the idle sweep calls `reset` — cannot double-count between them, and a backfilled session cannot be counted again on the boot after. The clean path deliberately reads neither the crumb nor the popped entry's `created_at`: consuming a DIFFERENT record than the crash path would let a clean end's leftover crumb be re-emitted as `crashed`, and `created_at` is reset when a provider is recycled in place, so it measures provider age rather than registry residency. **A crashed session's END time** is its transcript mtime (`<data home>/sessions/<stem>.jsonl`, appended as the conversation runs, so it is the last moment the session was observably alive and the honest post-hoc maximum). A session with no transcript — a subagent leaves only a replay log — yields no end time and is unlinked WITHOUT an emit rather than recorded as a 0ms lifetime: absence reads as "no data", a recorded zero renders as a real zero. **Two locks, split by what they may be held across.** `_live_lock` guards the in-memory start table ONLY and is never held across I/O, because every end takes it on the event loop; `_crumb_io_lock` orders the two worker-thread paths that touch crumb FILES — the writer, and the backfill's read-decide-unlink — and nothing on the loop may take it. Coupling them was a real stall: the backfill held one lock across a crumb read plus an unlink on a worker while a teardown waited for that same lock on the loop. The end path needs no crumb lock at all, because ownership already partitions the work — the backfill skips every crumb whose owner is live, so the crumbs a session ends in THIS process and the crumbs the backfill reaps are disjoint sets. It is also worth stating that these are THREAD locks and so never protected anything against a sibling PROCESS; that is exactly what the ownership field is for. The write itself runs on a worker thread (`asyncio.to_thread`) and is AWAITED while the caller still holds the session registry lock, which is what satisfies two constraints that look opposed: the syscalls never run on the event loop, where a slow or network-homed data home would stall every gateway task behind one session insertion, and nothing can interleave, because starts, ends and successors all serialise on that registry lock. Three earlier shapes each satisfied one and broke the other — a fire-and-forget pool write let a late writer delete a successor's crumb (an ended-key set, then a generation token compared before and after the write, both failed, because every check still acted on a path the successor SHARED), and writing inline fixed the ordering by putting filesystem I/O on the loop. Naming the file after its writer and generation is what finally removed that shared path, so the post-write check now removes only this writer's own file. The END path's unlink runs on a worker thread too, and is AWAITED there for the same reason the write is. Inline on the event loop it would be one syscall against the data home on the paths a person is waiting on -- closing a tab, resetting a slot, shutting the gateway down -- so on a slow or network-backed home that single `unlink` would park every gateway task behind whichever session happened to be closing, felt as the whole gateway freezing rather than as a metrics problem. Queued fire-and-forget it would be worse than slow: `shutdown_maintenance_executor` drains with `cancel_futures=True`, so at `close_all` -- when teardown is heaviest -- the unlink is dropped outright and a cleanly ended session's crumb survives to be back-filled as `crashed`, inflating the exact population this instrument measures. Awaiting a worker hop is the only shape that is both off the loop and never dropped. The same-tick rule the inline version protected is unaffected, on three counts: the registry pop and the histogram sample both happen BEFORE the function's only suspension point, so a teardown path still accounts for its session immediately after its `_sessions.pop`; every caller awaits while it still holds the session registry lock, which is the lock a racing cold start must take to register and map a SUCCESSOR; and the hop is awaited so nothing is fired blind. **Submitted is not started, so the hop is a BARE executor future awaited through `asyncio.shield`.** On a saturated executor the work item is still queued, and cancelling the await reaches the underlying `concurrent.futures.Future` through `futures._chain_future`'s `_call_check_cancel`, which cancels a work item that has not begun -- the same dropped-unlink failure that ruled out the maintenance pool, reached by a different queue. Shielding leaves the inner future alone, so nothing cancels the queued work and it runs when a thread frees up. Two details make abandoning it safe on the cancellation path, and both are why this is not the fire-and-forget shape the start path forbids. It is a Future and NOT a Task, so `runners._cancel_all_tasks` at loop teardown -- which iterates `all_tasks()` -- cannot reach it; shielding a `to_thread` COROUTINE would be wrong, because `shield` wraps a coroutine in a Task that teardown cancels, dropping a still-queued item all over again. And a worker finishing after the loop closed cannot raise "Event loop is closed", because `_chain_future._call_set_state` returns early when `dest_loop.is_closed()` instead of calling `call_soon_threadsafe`; the historical Windows failure was a start-path write never awaited at all, whereas here the normal path awaits to completion and only a cancellation abandons the future. Unlinking inline in the cancellation handler was tried and rejected in review: it fixed the drop but put a filesystem syscall back on the event loop, which is the thing this issue is about. The start path still must not use this shape, because its write has to be ORDERED under the caller's registry lock and so cannot be allowed to land late; an end's unlink can, because the crumb name encodes the writer and the generation, so a late unlink can only ever reach the file its own session wrote. If the executor is already shut down the hop cannot be scheduled at all, and the crumb is left to the boot backfill rather than unlinked on the loop -- reachable only once the loop itself is tearing down, and the backfill's ownership check means it is claimed only after this process is gone. **A cancellation at that hop is ABSORBED by all three end paths, and that is what makes the new suspension point safe to give a teardown.** The registry pop is the caller's point of no return: past it only the caller's remaining cleanup can finish the job, and `destroy` deletes the session-map entry in a `finally` BELOW its end call while `discard_conversation` and `reset` clear the resume SID on the line after the lock. Raising would exit those callers before that cleanup, leaving a permanently destroyed session's mapping behind for the next boot to resume -- a data-loss window the synchronous version did not have, because it had no suspension point there at all. A cancellation cannot undo a teardown, only leave it half done, so the correct answer is to let the teardown finish. That cancellation is genuinely DISCARDED rather than deferred -- a swallowed `CancelledError` is not re-delivered by asyncio, so the caller runs to completion unless something cancels it again -- which is the intended outcome rather than a side effect, because finishing a teardown that has already popped is exactly what the callers' `finally` blocks exist for. The consequence worth knowing is that a caller wanting a hard cap on teardown must impose it outside the pop, since a cancellation delivered after the pop is not honoured; no caller does today (every `close_all` await site is bare). The two guarantees sit in two places deliberately: whether a CALLER may be aborted is knowable only where its post-pop cleanup is known, so it lives in the end paths, while whether the UNLINK survives a cancelled hop is a property of the hop, so it lives in the helper. Two more consequences are worth stating. The sample is emitted BEFORE the hop, the opposite of `kirocrew.session.started`'s counter, because the risks are opposite: a cancelled start is rolled back and never existed, while an end cannot be rolled back (the pop has already consumed the only record of that generation), so emitting first is what keeps the sample under cancellation and what measures the lifetime at the pop rather than a worker round-trip later. And the four paths that pop MANY keys at once -- `close_all`, `drain_all_providers`, `retire_kiro_identity_sessions` and `reload_provider_factory` -- call `record_sessions_ended` instead, which pops the whole set under one `_live_lock` hold and unlinks it in ONE hop: a hop per key would put a cancellation point BETWEEN two keys, leaving every key after it popped but unrecorded, and on `close_all` (a path cancellation reaches by design) that would turn one orderly shutdown into a burst of fabricated crashes -- strictly worse than the on-loop unlink it replaced. `discard_session_start` is a coroutine for the same reason, and absorbs its cancellation for a second one too: its callers re-raise the failure that started the rollback on the very next line, so letting a cancellation escape would displace that failure with one of its own making. **The crumb is written only under telemetry consent**, checked fail-closed: it exists solely to feed this instrument, which is a no-op without consent, so writing one on an unopted host would persist state nothing can read against a documented default of collecting nothing. Bounded throughout: `_MAX_BACKFILL_EMITS` (2000) caps a runaway crumb directory while still unlinking everything it walks, and `_MAX_LIVE_SESSIONS` (4096) drops the oldest half of the table, unlinking each dropped generation's crumb as it goes — both cost samples, never memory. Own bucket family `_SESSION_BUCKETS_MS`. |
| `kirocrew.session.started` | counter | `session_source` (via `messaging.link::telemetry_channel_of`), `harness` (the session's EFFECTIVE harness, closed set below) | `metrics/sessions.py::record_session_started`, one increment per session admitted to the registry, called from the sites that insert into `_sessions` (`session_allocation.py` and `session_allocation_parts/get_or_create.py` cold-start and resume paths, `session_background.py`, and the compaction path that keeps a session alive) with the provider the entry was built around. `harness` is read off that provider by `metrics/harness.py::harness_of` (through `providers/acp.py::_provider_backend`, the shape check the session-map label uses), so a per-session or per-agent `acp_backend` override counts as its own harness; see "The `harness` label" below. The denominator the `kirocrew.session.duration` population is a subset of: not every registry removal records an end, so `started` counts admissions while `duration` counts the endings actually observed, and the gap between the two is itself readable. `session_source` is the SAME `telemetry_channel_of` derivation the duration histogram and `metrics/turns.py` use, so all three group by one bounded label set (an unrecognised key classifies as `other`, never the key itself). The increment and the `_live_starts` write are in-memory and therefore safe under the session registry lock; only the crumb touches disk, off-thread. |
| `kirocrew.turn.duration` | histogram (ms) | `outcome` (`ok` / `timeout` / `cancelled` / `tool_stall` / `stale_recover` / `stall_exhausted` / `error` / `unclassified`), `session_source` (via `messaging.link::telemetry_channel_of`), `model` + `provider` (omitted when the caller cannot resolve them), `harness` (the session's EFFECTIVE harness; always present, `unknown` when unresolved) | **`harness`** is resolved at each owner from the live provider that ran the turn: owner (1) reads it off `model_source`, owner (2) off the turn's `client`, both through `metrics/harness.py::harness_of`. Owner (1) also writes the same value onto the row it persists (the row's `harness` field), so the row store and the samples agree about it. **Two emit owners, at most one sample per turn.** Only a completed or timed-out turn is sampled: a dashboard turn that ends without EVENT_COMPLETE (Stop, the turn ceiling, process death, auth loss, a busy prompt, a session not found, a terminal or transient error) still writes its usage row (when it billed) with a synthetic `stop_reason` through `chat_turn/turn_stats.py::_persist_abnormal_turn_usage`, which passes `emit_metric=False` and emits no `kirocrew.turn.*` sample. On the complete path the sample is taken before the row's shielded persist, so a cancellation landing during the persist does not lose it. (1) `dashboard/handlers/usage.py::persist_token_record_async` — the call EVERY dispatch surface already makes once per turn at EVENT_COMPLETE, which is what makes cron, the heartbeat, memory consolidation, subagents, task-runner steps, workflow stages and the messaging channels present in this metric at all, so the page does not report the interactive median as the system's health. It reuses the built row's own `duration_ms`, so the row store and the histogram cannot disagree about one turn. (2) `dashboard/chat_turn/turn_stats.py::_emit_turn_metric`, called from `_on_complete` in the same file, which passes `emit_metric=False` to its persist call and emits itself — that persist sits behind `usage_has_billing`, so a turn that timed out having billed nothing writes no row and would otherwise lose its sample, and only this surface holds the EFFECTIVE session key (a linked channel conversation is attributed to its channel, not to the `slot.key` the row is filed under) and the spent-recovery-budget knowledge that labels `stall_exhausted`. `metrics/turns.py::turn_outcome` owns the mapping (`""`/`None`/`end_turn`/`stop`/`completed` → ok; the two watchdog stop reasons map to their own outcomes — checked BEFORE the `timeout` substring — so a recovered stall is never counted as a generic fault and the stall population stays visible; a stall arriving with its 3-attempt recovery budget already spent, or on a NESTED turn (`_prompt_depth > 0`) or a stale replay the person's newer intent vetoes (`stop_recovery.py::_stale_replay_vetoed`), neither of which the recovery branches re-queue — it dies with "please retry" — labels `stall_exhausted`, which IS a terminal fault to the aggregator, so the recovered-stall exclusion cannot hide a session that dies needing user action). `cancelled` is a user pressing Stop, matched by EXACT equality against `STOP_REASON_CANCELLED` so the watchdog's `"error: cancel unacked"` still reaches the error branch; folding it into `error` would put every deliberate cancel into `fault_rate`'s numerator, so it is excluded from the numerator while REMAINING in the denominator (the turn ran). `unclassified` marks a turn whose surface passed a bare `TurnUsage` and so had no stop reason to give; it is in neither the numerator nor the denominator of `fault_rate` (in the numerator it would invent a fault for every clean background turn; in the denominator alone it would dilute the rate towards zero as background traffic grows), and its count is readable as `outcome["unclassified"]`. One histogram powers turn latency p50/p90 AND fault rate. The value is `duration_ms or elapsed_ms`: the acp provider always reports `TurnUsage.duration_ms == 0` (only claude_code fills it), so the caller must pass the locally measured wall clock as `elapsed_ms` or nothing is ever emitted. A still-zero value skips the emit deliberately — absence renders as "no data", whereas a recorded 0 would render as a plausible 0ms p50. **What it measures:** the wall clock starts at turn start, so a turn parked on an interactive tool-approval prompt counts operator thinking time. No finer-grained source exists on the acp path, so this is "turn wall-clock", not pure model latency — a high p90 can mean slow approvals rather than a slow model. |
| `kirocrew.turn.tokens` | counter (token) | `direction` (`input` / `output`), `model` + `provider`, `harness` (the same value `kirocrew.turn.duration` carries) | Same two owners and the same exactly-once split as `kirocrew.turn.duration`, emitted from `metrics/turns.py::emit_turn_usage` off the same built row, so volume and latency describe one population. ONE instrument with a `direction` attribute rather than an `.input`/`.output` pair: the two series then carry an identical attribute set by construction (a `model` added to one cannot be forgotten on the other), the dashboard's counter path already reports every attribute combination under `by_attr`, and `direction` is a two-value enum so the cardinality cost is exactly 2x. **Positive-only.** Each backend fills only the dimensions it bills in; the kiro/acp backend reports zero for every token field, so emitting the zeros would publish a full series of them per turn and a recorded 0 reads as a measured zero rather than as "this backend does not report here". A negative value is also dropped — a monotonic counter cannot take it back. |
| `kirocrew.turn.credits` | histogram (credit) | `model` + `provider`, `harness` | The turn's billed amount on a credit-billing backend (kiro/acp). Emitted only when non-zero, which is what makes it mutually exclusive with `cost_usd` on a given host (`acp/types.py`: "Consumers read whichever is non-zero"). Two instruments rather than one with a `currency` attribute because credits and dollars are not the same quantity: percentiles over the union have no unit. Own bucket family `_CREDIT_BUCKETS` (0.025–2500), calibrated against 17,240 real per-turn rows (min 0.03, p10 0.076, p50 6.8, p90 53, p99 155, max 658). NOT in `_HISTOGRAM_BUCKETS_MS`, and claimed by name in `_aggregate` so it never reaches the `*_ms` surface — see the bucket-boundaries section. |
| `kirocrew.turn.cost_usd` | histogram (usd) | `model` + `provider`, `harness` | The same amount on a dollar-billing backend (claude_code / bedrock), same non-zero gate, same owners. Own bucket family `_USD_BUCKETS` (0.001–100). This is the one bucket array with no local calibration — a credit-billing host reports zero for every `cost_usd` row by construction — so it is sized from published per-token pricing against the observed token range and is worth re-checking once a dollar-billing host reports. Reported through `_amount_stats`, which keeps six decimals so a sub-cent turn does not round to `0.0`. |
| `kirocrew.tool.call.duration` | histogram (ms) | `tool_kind` (`read` / `fetch` / `search` / `edit` / `write` / `create` / `delete` / `move` / `execute` / `think` / `switch_mode` / `client_built_in` / `mcp` / `other`), `outcome` (`completed` / `failed` / `cancelled`) | **Round-trip latency of one tool call, keyed by kind and never by tool name.** The tool NAME is deliberately not an attribute: MCP names are unbounded (any installed server contributes its own) and the recorder caches one instrument per distinct attribute value with no eviction, so a name-valued label is a cardinality bomb. `tool_kind` is the ACP `kind` normalised by `metrics/tool_calls.py::classify_tool_kind` and pinned to the closed `TOOL_KINDS` set; the `kind` field arrives verbatim from the agent, so an unrecognised or agent-authored kind — including an empty one — folds to `other`, which is what stops a tool name minting a series. An MCP-served call is labelled `mcp` whatever kind it reported, decided by the trusted `_meta.kiro.mcpServerName` rather than the reported kind: an MCP server's kind vocabulary is its own, and "this call left the process over MCP" is the more useful fact than a builtin's finer verb. `outcome` carries exactly the three terminal ACP statuses — a non-terminal update (`pending` / `in_progress` / absent) records nothing and leaves the clock running, so no fourth value is reachable. A `<= 0` span skips the emit, the same rule `kirocrew.turn.duration` follows. A call whose start and terminal status arrive in one `tool_call` frame (`ACP_BACKENDS_SETTLED_TOOL_CALL`) is closed and counted with no sample, because the span between them is not the tool's. The clock is `time.perf_counter`, NOT `time.monotonic`: on Windows the latter advances in ~15.6ms ticks, so any call completing inside one tick measured exactly 0.0 and was dropped by that guard — which silently hid every sub-tick tool call on the platform, i.e. most cached reads. `perf_counter` is the highest-resolution monotonic clock available everywhere, so the guard keeps meaning "unmeasurable" rather than "fast". **Site: two parser layers, one registry, one sample per call.** There is no single choke point, because the two backends parse through different code: the shared builders in `acp/_dispatch_parts/session_update_parser.py` and `acp/_dispatch_parts/tool_result_events.py` (`_build_tool_call_event` starts the clock once the trusted MCP identity is resolved; `_build_tool_result_event` stamps the terminal status BEFORE its output parse can return None, so an output-less completion is still measured), where the scope arrives as `cache_scope` forwarded by the session handle (`acp/session_handle_updates.py`, `acp/session_handle_permissions.py`, `acp/session_handle_dispatch.py`) as the frame's `sessionId`; and `acp/client_tool_events.py::_extract_tool_call_update` with its result-extracting sibling, which shape the same frames inline and scope on the client's own `_session_id`. Every other surface consumes the emitted `AcpEvent` stream downstream of these two, so instrumenting both parsers covers all of them. The registry is keyed `scope|tool_call_id`, spelled exactly as `_dispatch`'s own tool-input cache key: a backend-assigned `toolCallId` is unique only WITHIN one backend session while one runtime hosts many, so the scope is what stops two sessions reusing an id from colliding, and a finish in the wrong scope never steals another session's entry. Both layers derive one frame's scope from the same session id, so whichever sees a frame second pops the entry the first opened and the call is sampled once rather than twice — the disjoint-parser assumption failing would then be a harmless miss instead of a double count. A start is idempotent per scoped id (the first start time and kind win, so a `tool_call_update` refinement cannot shrink the span), a finish with no matching start emits nothing, and the registry is bounded (`_MAX_OPEN_CALLS`, dropped wholesale on overflow: missing samples for in-flight calls, never a leak). The watchdog's `acp/liveness_tool_state.py::ToolCallState.dispatch_ts` is deliberately NOT reused — it is a single last-tool-wins slot, right for stall attribution but wrong for a histogram because interleaved calls overwrite each other, and it exists on only one of the two paths. Own bucket family `_TOOL_CALL_BUCKETS_MS`. The same pop also raises `Stats`' `tool_calls` count (before the `<= 0` guard, so an unmeasurable call still counts), which `kirocrew status` prints as Tool calls. Best-effort throughout: a tool call never fails because its telemetry did. |
| `kirocrew.crew.session_control.calls` | counter | `op` (`create` / `send` / `fork` / `stop` / `close` / `continue` / `broadcast` / `status` / `read_message` / `summary` / `retry` / `reload` / `rename` / `set_model` / `end_wait` / `adopt` / `release` / `generate_title` / `handoff` / `other`), `caller` (the `agent_kind` enum: `default` / `crewmate` / `conductor` / `pipeline_conductor` / `ledger_conductor` / `security_conductor` / `worker` / `mate_conductor` / `mate_worker` / `team_lead` / `dashboard_author` / `dashboard_manager` / `knowledge` / `research` / `heartbeat` / `lite` / `guest` / `other`), `outcome` (`ok` / `error`) | **Which session-control operations agents reach for, and how often they fail.** Session control is the set of MCP tools an agent uses to act on ANOTHER live conversation — open one, send into it, stop its turn, read its tail, adopt it, close it. People use the dashboard for all of that, so every caller here is an agent. `kirocrew.tool.call.duration` cannot answer the question: it labels a call by ACP `tool_kind` and labels an MCP-served call `mcp` whatever kind it claimed, which is the right trade there and the wrong grain here — it folds all nineteen verbs, every other MCP server's tools and their outcomes into one series. `op` is the TOOL's verb, not the route's path segment, so `/api/session-control/read` is `read_message` (the `session_read_message` tool) and `/set-model` is `set_model`: the question is which tool an agent reached for, and the tool verb is the stable name of the two. The route table is Kiro Crew's own, so the list is closed by construction rather than by trust, but `classify_op` still folds an unlisted value to `other` so a route added without a row cannot mint a series — `revive`, `history`, `set_color`, `set_note`, `queue`, `run_queued`, `crews` and `worker_capabilities` are registered routes the list deliberately does not name, and all eight land in `other`. `caller` is **derived** from `agent_files.OWNED_KIRO_AGENT_FILES` (file stem minus `kirocrew-`, `-` rewritten to `_`) rather than tabulated, so a new owned agent file joins the enum with no table to update and cannot fall silently into `other`; the bare `kirocrew` agent maps to `default`, and a Bot's pinned DM session is identified by its SLOT KEY's shape (`members.is_member_session_key`) because such a slot's `agent` field carries the Bot's own crew name and could only answer `other`. An agent name outside the owned set — a third-party agent, a user-authored template — is `other`: the raw name is free-form with no cardinality bound, and folding it before the recorder ever sees it is what keeps the series bounded. A BLANK agent on a resolved slot is `default`, not `other`: `_ChatSlot` takes `agent: str = ""` and an ordinary dashboard chat is minted without one, so the blank is what the largest caller population carries, and `crew_log/emit_session.py` already reads it that way (`agent or _DEFAULT_AGENT`). A caller whose slot could not be resolved AT ALL is `other` — same blank agent, different answer, and `classify_caller`'s `slot_found` is where that line is drawn. `outcome` is decided by the status the route answered with (below 400 is `ok`) or `error` for a handler that raised. Ceiling 20 × 18 × 2 = 720 series, and a backend that should not carry all of them can drop `outcome` from its dimensions. **Why not `kirocrew.gateway.request.duration`.** That histogram already covers the session-control paths, labelled `method` × `route_template` × `status_class` (plus `path`, the branch taken, on the five routes that can run on a crew), so per-route volume and per-route failures are readable there today and this counter is not the place to go for them. What no instrument carries is WHO called: it has no caller-identity label, and adding one would multiply every route in the gateway's bounded template set by eighteen rather than only the session-control ones. `caller` is the axis that makes this counter exist; `op` and `outcome` are the dimensions it is crossed with, because "which verbs does a conductor drive, and which of them fail for it" is one question rather than three. **Site: one wrapper per route, outside the auth gate.** `metrics/session_control_calls.py` holds the enums and the emit; `dashboard/handlers/session_control.py::_counted` wraps every registered `/api/session-control/` handler (`crews` and `worker_capabilities` import it from there) and is the ONLY emit site, so the deferred route binder calling a handler cannot count a call twice. The wrapper sits OUTSIDE the handler's own `_require_internal` / member gate deliberately: a caller refused there made a session-control call that failed, and a wrapper placed under the gate would not see it. A handler that raises is counted `error` and its exception re-raised untouched, so this only ever ADDS the count — the response, the status and the SEL audit line stay the handler's own. The `caller` classification reads LIVE STATE ONLY (the in-memory slot registry, via `get_slot` and then `caller_access.caller_slot_key`'s walk), so no disk read lands on a route an agent is waiting on, and an unresolvable caller is `other` rather than a failure. Best-effort throughout, behind `telemetry.enabled`: a disabled process holds a recorder with no meter and the emit returns before touching an instrument. |
| `kirocrew.decisions.calls` | counter | `point` (a `decisions.gate.DECISION_POINT_NAMES` point or `other`), `lane` (`endpoint` / `llm` / `other`), `provider_kind` (`hosted` / `local` / `session_llm` / `edition` / `other`), `outcome` (`ok` / `timeout` / `provider` / `refused` / `scrubbed` / `invalid` / `other`) | **How many decision calls an install sends, and how they end, so a hosted decision provider can size per-user capacity.** One increment for every row `gate.decide` writes to the decision log (its `_write`), counted BEFORE the row is built so a row that fails to build or append is still an attempted call; the three cheap refusals and a fleet-list refusal write no row and count nothing. `outcome` is the row's `error` folded by `metrics/decision_calls.py::outcome_for_error`: `refused:<word>` (an edition provider's refusal) is `refused` and the word is dropped, every `scrubbed:*` category is `scrubbed` (the gate refused before anything was sent), `invalid-result` is `invalid`, and an unknown category is `other`. `provider_kind` is the registry spec's `kind`, read off the same `decisions.provider.select` call `_oracle` makes, except that an edition's registered entry (`entry_spec`, id `edition:<id>`) is `edition` rather than `hosted`, because a capacity reader needs it apart; a selection that raises is `other`, so a label never changes which decisions run. `lane` is labelled by role, not by the persisted lane word (`jev`). No session digest, model id, endpoint, refusal word or text is an attribute. Ceiling 9 × 3 × 5 × 7 = 945 series. Best-effort behind `telemetry.enabled`; a metrics layer that raises never changes a decision (`gate._record_call_metric`). Exported in `PRODUCT_METRICS`. |
| `kirocrew.decisions.latency` | histogram (ms) | `point`, `provider_kind` (the `kirocrew.decisions.calls` sets) | Provider round-trip of each ANSWERED decision call (`outcome=ok`): the answering attempt's own `ask`, timed the moment it returns, so it excludes an earlier failed attempt of the session-LLM retry, gate validation and the wait for the decision task to resume. The row's `latency_ms` is the whole decision and can be larger; a failed call is not timed and a `<= 0` span skips the emit, the same rule `kirocrew.turn.duration` follows. Bucket family `_FAST_BUCKETS_MS` (0.5ms..60s): a hosted answer is ~100-200ms and the session-LLM lane runs up to its 60s ceiling. A histogram, so it reaches the local sink and an operator's collector but not a product destination (`product_metrics.py`, held on kind). |
| `kirocrew.decisions.burst` | counter | `provider_kind`, `at_least` (`ge_1` / `ge_2` / `ge_5` / `ge_10` / `ge_20` / `ge_50`) | **The peak one-second call rate, without a per-request export.** Each process cuts `time.monotonic()` into fixed one-second windows and counts the provider ATTEMPTS started in each, per `provider_kind` (`decision_calls.note_decision_started`, called by `decide` right after the provider is built and before its `ask` is awaited, so attempts are counted in the order they start). The session-LLM lane's one retry is a second attempt and is counted. Not counted: a scrub refusal and a provider that failed to build. Counted although nothing may leave the machine: an attempt the provider itself then stops locally (an edition provider's one-word refusal, a missing API key); `decisions.calls` says how each decision ended, but its `outcome` cannot tell whether a request left the machine (a local stop and a failed request both read `provider`). Known limit: if recording is turned off and back on within one second and no attempt starts while it is off, the window is not seen to close, so the first attempt after re-enabling can continue that second's count (at most one threshold step, in that one second). The counter measures gate dispatches, not outbound requests: a retry a provider makes inside its own `ask` (the SageMaker client's throttling retry in `impl_sagemaker.invoke_sync`) is not counted again, so under provider throttling it can undercount requests sent. When a window's count reaches a threshold in `BURST_THRESHOLDS`, this counter adds one with `at_least` naming it. The delta of `at_least=ge_N` over an export interval is how many one-second windows reached N attempts during that interval, and the highest N with a non-zero delta is a lower bound on the peak one-second dispatch rate reached around that interval. It gives no upper bound: attempts during a recorder rebuild, or before anything in the process built the recorder (the gateway builds it at boot, off the loop; `decision_calls._ready_recorder` never makes the first build), are skipped, a straddled second splits in two, and `ge_50` is open-ended. Size a provider's limits from the provider's own request telemetry, not from this counter. A window does not split at a collection, so the window that crossed a threshold can include attempts that started just before the interval began. A threshold counter rather than a peak gauge because every reader (the local sink and each OTLP destination) collects on its own schedule, so a peak that resets on read would differ per reader and one reader's reset would hide the burst from the rest; a counter is additive across readers, intervals and processes, works under both temporalities, and is emitted the moment a threshold is crossed, so no window is lost when a process goes quiet. Fixed windows, not sliding: a burst straddling a window boundary reads as two smaller seconds, an undercount of at most 2x, for one integer of state per provider kind. Exported in `PRODUCT_METRICS`. |
| `kirocrew.watchdog.action` | counter | `action` (`deferral` / `probe` / `cancel`), `verdict` (`working` / `dead` / `unknown` / `stuck_input`), `evidence_class` (`established_flat` / `mcp_flat` / `remote_flat` / `shell` / `shell_absent` / `platform_limited` / `wait` / `silence` / `degraded`), `window` (`narrowed` / `extended` / `working_cap` / `silence` / `standard`), `agent_override` (bool) | `acp/session_handle_watchdog.py::AcpSessionHandle._emit_watchdog_metric`, one point per watchdog DECISION in `_dispatch_events`: `deferral` from `_log_working_deferral` (rides its 10-min rate limit, so an hours-long WORKING build contributes a bounded handful of points, not one per tick), `probe` at the stale-probe send, `cancel` before `_end_stalled_tool`. `evidence_class` is `_watchdog_evidence_class` — a prefix/shape bucket of the free-form oracle evidence (pids/deltas/commands never emitted). `window` encodes the effective window selection: `narrowed` = a tool-branch evidence TAG reduced the suspect window below the build-scale default (90 min) — `established_flat` to the model-silent budget (minutes), `shell_absent` to the ordinary silence budget (`stale_window_secs`, 600s) because the shell command has no process to its name, `platform_limited` to the same `stale_window_secs` only when the tool layer classified the shell command prompt-shaped, `remote_flat` to `remote_flat_probe_secs` (off by default; opt-in) for an MCP tool blocked on its own remote call; `extended` = model-wait-branch `established_flat` extended the stale window from 600s (`stale_window_secs`) to 1800s (`model_silent_probe_secs`) for a non-streamed server-side think; `working_cap` = a WORKING reading the hard cap bounds (an opaque MCP tool's `mcp subtree active`, a Windows shell tool's tree reading, a model wait's) ran past `tool_stall_hard_cap_secs` and got the tool-stall cancel, or the stale probe on the model-wait branch; `silence` = a non-shell call's own per-call silence timer ran out (`acp/tool_silence.py`; its `evidence_class` is `silence` too, and its idle value is that call's silence, not the session's); `standard` = ordinary window in all other cases. `agent_override` is the per-agent watchdog-override BOOLEAN from the `WatchdogSettings` snapshot — deliberately NOT the agent name (free-form ⇒ cardinality bomb; per-agent joins happen via the row store's `agent` + `stop_reason` fields below). Guardrail query: `action=cancel, evidence_class=mcp_flat, window=standard` must not increase — the narrowed window may only affect `established_flat`, `shell_absent`, a prompt-shaped command's `platform_limited` and `remote_flat`. |
| `kirocrew.watchdog.idle.duration` | histogram (ms) | `action`, `evidence_class` | Same emit helper, same decision points; value = the branch's idle clock (`_tool_idle` / `_stale_idle`) at decision time, converted to ms at the emit site because the dashboard's generic aggregation reports a histogram under `*_ms` keys unless its emitting module declares a non-millisecond unit for it, and this one declares none (a seconds instrument would render 1000x off). Answers whether 900s is right for LLM-shaped stalls (idle-at-action distribution per evidence class). Own bucket family `_WATCHDOG_IDLE_BUCKETS_MS` (1s–4h, densest at the 300/900/3600-second window boundaries). |
| `kirocrew.watchdog.recovery.outcome` | counter | `mechanism` (`stale_recover` / `tool_stall` / `throttle` / `transient_5xx`), `outcome` (`recovered` / `exhausted`), `attempt_bucket` (1–3) | `dashboard/chat_turn/turn_stats.py::_emit_recovery_outcome`, derived from the per-slot retry budgets the stop-reason branches maintain (`slot._stale_recovery_retries` / `slot._tool_stall_retries`). `throttle` and `transient_5xx` count the interactive ladder's verbatim re-sends of a top-level turn after a pre-output provider error (`slot._turn_retries`, via `chat_turn/recovery.py::_turn_retry_outcomes`): `recovered` when the re-sent turn lands `ok`, `exhausted` when it still ends on the terminal error card, one point per mechanism the turn used. `exhausted` emits in the stall branches when a budget hits its cap ("start a new chat"); `recovered` emits at the budget-reset block when a turn completes with outcome `ok` while a stall budget is armed — the stall branches return early, so an armed budget reaching that reset is by construction a completed recovery cycle (gated on `ok` so a user cancel of the recovery turn never counts as a recovery). `attempt_bucket` clamps to the 3-attempt cap (closed enum, mirrors the CLI's `attempt_number_bucket`). Every stall `recovered` point is one prevented hang. Fault accounting for the exhausted case lives on the turn histogram, not here: the final turn of an exhausted cycle labels `stall_exhausted` (see `kirocrew.turn.duration`), so a dead session counts toward `fault_rate` while this counter stays pure mechanism telemetry. |
| `kirocrew.autonudge.loops.started` | counter | `kind` (`loop` / `monitor`) | Every inactive-to-active transition of a loop, so a start is counted for each active period and every stop below has a matching start. **Taken at the same commit point and from the same baseline as `kirocrew.autonudge.loops.stopped`** (`autonudge_service/store.py::_record_stops_committed`, which calls `_record_starts_committed`): an id active in the rows just written and absent from the last committed store is a start, the mirror of the stop diff. No mutation names this counter, so the prompt arm, the structured arm, a revival through `update` (a user resume, and the Issue Radar and Research Lab reconcilers re-arming an inactive loop on every pass), the restore after a failed session close, a replacement rollback that writes the displaced row back, and any activation path added later are all counted the same way, after their write has committed; `test_an_activation_path_that_never_names_the_counter_is_counted` pins that. A pause, a resume and a later stop therefore record two starts and two stops, and a re-save of a loop that was already active counts nothing. **A restart counts nothing:** `_load` seeds the baseline from the rows active on disk. A row `_load` resumes from the torn-deactivation shape (inactive, no stop reason, live deadline) was inactive on disk, so it counts once, at the first commit that writes it active, and its later stop is paired. A row `_load` could not parse is rewritten verbatim on every commit but never served, so it is skipped. A refused admission, a refused revival, a 409 on an existing record and a failed persist commit nothing and leave the counter untouched. `kind` is read from the same `autonudge_stop_log::_summary` the stop record carries: `monitor` when the row carries monitor state (a structured controller record, or a prompt loop whose probe gate watches a subject) and `loop` otherwise, so a start and its stop share one label. No loop id, slot key or target is an attribute. |
| `kirocrew.autonudge.ticks` | counter | `kind` (as above), `outcome` (`delivered` / `quiet` / `refused` / `failed`) | `autonudge_service/firing.py`, one point per tick that reached a verdict about spending a turn: the probe gate's quiet branch in `_timer` records `quiet`, and `_run_fire_cycle` records the other three immediately after the fire callback settles. **The ratio of `quiet` to `delivered` is the number to read** -- it says whether loops idle or work, and whether the probe gate is earning the subprocess it costs. `refused` (the callback declined: the slot was mid-turn) is kept apart from `failed` (the callback RAISED) because a refusal is the system working as designed while an exception is a defect, and folded together a wedged fire callback is indistinguishable from a busy session. A tick that returns before deciding about a turn -- a spent cycle cap, a stand-down, a hold for a person -- records NOTHING here: it decided about the loop, which `kirocrew.autonudge.loops.stopped` already reports, and counting it would put events that were never candidates for a turn into the denominator this ratio is read against. The `quiet` emit therefore sits INSIDE the `loop.active and loop.id in self._loops` guard: a terminal verdict ("the watched pull request merged") also answers quiet while having just deactivated the loop, so emitting above the guard would report one event twice, once as a tick and once as a stop. `refused` carries the same guard: a fire callback that removes the loop and then returns False (the session is gone, the channel is unsupported) is counted only as the stop. **What this counter does NOT observe:** a structured monitor record is driven by its own typed controller (`firing.py` hands it to `_on_monitor_tick` and returns) and reaches neither emit site, so it contributes nothing here; its per-tick verdict is `kirocrew.monitor.decisions`, which is the controller's own decision and the only honest reading of that path. The consequence to know before building a dashboard: within `ticks`, `kind=monitor` means a probe-gated PROMPT loop, a narrower population than `kind=monitor` on the started and stopped counters, so a per-loop rate must not be taken as `ticks` over `loops.started` for that kind. The quiet-to-delivered ratio is read inside `ticks` against its own population and is unaffected. A gated pull request watch on the Event service (`monitor_start(deliver: "events")`, only while `mcp_gateway.event_subscriptions.enabled` is on) is the same probe-gated loop run as a watch row, and counts here too, with `kind=monitor` (`events/mcp_watch_rows.py`, once each step is stored): `quiet` for a quiet tick, `delivered` when its wake's turn starts, `refused` when the inbox refuses the wake for good or no turn took it by the completion deadline, `failed` when the write of a wake step raised. A busy chat keeps the wake in its inbox, so one turn there is one `delivered`, where a loop counts a `refused` and then a `delivered`; `test/test_events_watch_tick_labels.py` pins each. `test/metrics/test_monitor_loop_counters.py` pins both: a structured record's tick records no point, and a terminal quiet verdict records a stop and no tick. |
| `kirocrew.autonudge.loops.stopped` | counter | `kind` (as above), `reason` (closed: `cycle_cap` / `runtime_budget` / `stop_sentinel` / `monitor_terminal` / `autonudge_stop` / `approval_stall` / `session_start_failures` / `consecutive_failures` / `structural_terminal` / `model_refused` / `claim_unsaved` / `interrupted_cycle` / `unverified_row` / `sentinel_dropped` / `verdict_stall` / `agent_turn_budget` / `token_budget` / `provider_error_budget` / `invalid_monitor_record` / `unsupported_monitor_version` / `completion_evidence_unavailable` / `session_unavailable` / `manual` / `user_stop` / `agent_stop` / `session_close` / `success` / `blocked` / `budget` / `target_unavailable` / `removed` / `unspecified` / `other`), `ran` (`lt_1h` / `1h_24h` / `gt_24h` / `other`) | The store's one commit point (`autonudge_service/store.py::_record_stops_committed`), from the same stop record the WARNING line and the stop file are written from (`autonudge_stop_log::stop_records`). **Exactly once per active-to-inactive transition, by construction:** a record exists only for a loop that was active in the previously committed store and is not active now, so a loop resumed and stopped again is counted twice here and twice in `loops.started`, so a second `autonudge_stop` on an already-stopped loop produces no record and no increment, a restart does not re-report a stop already counted, and the dozen paths that can stop a loop -- the cycle cap, a spent runtime budget, an unanswered approval, a restart mid-cycle, a user delete, a closed session, an agent's own call -- cannot double-count between them. **The stored reason never travels as itself:** it is model-authored on some paths and composed at the call site on others (`campaign_<status>`, `orphaned_worker`), so `metrics/monitor_loops.py::STOP_REASONS` maps it to the closed value above and anything unrecognised becomes `other`. **That table is BUILT from the constants and the enum that write those strings, never retyped beside them** -- the `*_REASON` constants in `autonudge_service/model.py`, the `MONITOR_STOP_*` constants in `monitoring/models.py`, the terminal `MonitorOutcome` a monitor row falls back to when it carries no stop reason of its own, and `autonudge_stop_log`'s two defaults. A new `MonitorOutcome` member is reported under its own name without an edit here; a new reason constant needs its row in `_PASSED_THROUGH_REASONS`, and the tests read every `*_REASON` and `MONITOR_STOP_*` constant off its module, so one left out fails there rather than being reported as `other`. **A structured monitor that stops on a provider verdict stores the observation's own reason code** (`pull_request_merged`, `pull_request_closed`, the `monitor_blocked` default), which is per-provider and not in that table; when the stored reason maps to `other` and the row is still present with a terminal `MonitorOutcome`, the counter reports that outcome instead (`metrics/monitor_loops.py::monitor_outcomes`), so a merged PR monitor reads `success` and a closed one `blocked`. A retyped table silently reported the one member it had missed as `other`, which is what this derivation prevents and what `test_every_stop_reason_constant_is_covered` and `test_every_terminal_outcome_is_covered` pin. A spent runtime budget is reported as `runtime_budget`, the same string the store, the WARNING line and the stop file carry, so one name finds it in all four places. One stored reason is reported under a different spelling, spelled out here because a reported value that differs from the stored string must be findable in one place: the legacy `approval_stalled` joins the structured spelling `approval_stall` under one value, because the two are the same event recorded by the two record shapes. `ran` is a counter with a closed bucket attribute rather than a histogram (RFC rule 2), with edges at 3600s and 86400s: `lt_1h` is a runtime under one hour, `1h_24h` is one hour up to but not including twenty-four, `gt_24h` is twenty-four hours or more. A row whose creation time was missing or unreadable yields `ran=other` rather than being folded into `lt_1h`, which would claim a short life there is no evidence for. The stop record's free-text `detail` is never read. |
| `kirocrew.monitor.decisions` | counter | `decision` (`no_change` / `record_only` / `wake_actionable` / `stop_success` / `stop_blocked` / `retry_provider` / `stop_budget` -- the members of `monitoring.models.MonitorDecision`), `kind` (a registered monitored kind: `github_pull_request` / `gitlab_merge_request` / `azure_devops_pull_request` / `bitbucket_pull_request` / `gh-pr` / `github_workflow_run`, else `other`) | `monitoring/decision.py::decide_monitor`, once per call, at the one place every path through the policy converges -- after the stall streak is folded, so what is counted is the verdict the caller acts on rather than an effect a later step may still replace. **The population is POLICY EVALUATIONS, which is narrower than every verdict a caller acts on:** `monitor_records.py::apply_monitor_probe` short-circuits some ticks to a verdict of its own (a record whose outcome is already written, a reading it refuses) without consulting the policy, and those are deliberately uncounted -- the series answers "the policy was asked, and this is what it said", which is what makes a rate over the decisions readable. `monitoring/shadow.py::run_shadow_probe` also asks the policy and is counted the same way; it has no caller in the gateway today, so every point on this series comes from a live monitor. A pure policy module may carry this because recording is an in-memory add that reads no clock, file or socket and swallows its own failures, so the module stays deterministic for its callers and its tests. `kind` is checked against `monitoring/registry.py`, the catalogue every boundary that gates a kind already reads, so a kind from a store row written by a newer gateway has no entry and is reported as `other`; the target, the objective and every fingerprint stay out. `metrics/monitor_loops.py::MONITOR_DECISION_VALUES` is DERIVED from `MonitorDecision` rather than restated beside it: a second hand-written copy of a seven-member enum could only ever catch a new decision by reporting it as `other` while reading as though someone had checked. |
| `kirocrew.context.section.duration` | histogram (ms) | `section` (one fixed label per assembled block: `preamble` / `profile` / `workspace` / `docs` / `steering` / `thread_history` / `stop_notes` / `memory` / `skills` / `lessons` / `provenance` / `finalize`, plus `episodic` from the `build_message` site), `custom` (bool) | Two sites, both first-turn only. `ContextBuilder.build_session_context` (`context_assembly/session_start.py`) emits one point per section from monotonic checkpoints taken as each block is appended; `ContextBuilder.build_message` (`context_assembly/turn_message.py`) emits `section=episodic` for the query-dependent episodic retrieval that runs as that method's sibling rather than one of its sections. **Why per-section:** the block is assembled AFTER the user's message arrives and the caller awaits it before dispatching the prompt, so every section lands directly on time-to-first-token; as one opaque interval the cost is unattributable and diagnosis degrades to guess-and-rebuild. The spread within a single build is the widest of any instrument here — string appends under a millisecond alongside a query-embedding section reaching seconds — which is why it takes `_FAST_BUCKETS_MS` (0.5ms..60s) rather than a startup ladder. `custom` is a bool rather than the agent name deliberately: a populated install has dozens of agents, and one series per agent per section would multiply series count for no diagnostic gain. Sections under 1ms are still recorded as points but omitted from the companion INFO line to keep it readable. |
| `kirocrew.db.query.duration` | histogram (ms) | `store` (`memory` / `knowledge` / `vector` / `history` / `other`), `op` (`search` / `read` / `write` / `delete` / `migrate` / `connect` / `other`), `outcome` (`ok` / `error`) | `metrics/db_metrics.py`; times logical SQLite store operations rather than SQL statements. Raw SQL and search terms never become attributes. |
| `kirocrew.crew_log.write.lost` | observable gauge (lifetime total) | `cause` (`dropped` / `overflowed` / `wake_dropped` / `other`) | `metrics/crew_log_health.py::register_crew_log_health_instruments`; entries the crew log never got, and fold wakes its queue could not hold. Every cause is detected on the crew log's APPEND thread or on a producer's own thread, and is already counted there (`WriterStats.dropped` / `.overflowed`, `crew_log/eager.py::dropped_wakes`), so this adds no call at those sites: one observable callback runs on the metrics reader's ticker thread, reads the three counters through `sys.modules` (importing nothing) and folds each delta into a monotonic total. A GAUGE whose reading is that process-lifetime total, not a counter, and for the reason the process CPU and GC readings became gauges: reading a total this module does not own can only be an async instrument, an observable counter would export CUMULATIVE, and `test_no_instrument_exports_cumulative` allows no cumulative series anywhere because one forces every consumer into stateful whole-hour aggregation. Declaring DELTA for it instead is the move `metrics/temporality.py` records as tried and reverted, since the delta baseline lives in the provider and a consent change rebuilds it. The loss RATE is the consumer's difference between two readings. The first live registration takes the BASELINE (it folds one reading through `write_lost_totals`, whose first accrual of a cause is the baseline, so a rebuilt provider adds nothing a collection would not), so losses accrued before telemetry was first enabled in this process are not reported while a loss before the reader's first collection is, and the totals are in memory only, so a restart re-counts nothing. `dropped` and `overflowed` are real holes in the log (a stuck disk vs a saturated one); `wake_dropped` is not, because the next read carries the fold forward, so it only means a dashboard saw the value late. |
| `kirocrew.crew_log.fold.apply` | counter | `scope` (`slot` / `session` / `other`), `fold` (the crew log's fold catalogue, `crew_log/projection_catalogue.py::FOLD_NAMES`: `status` / `usage` / `timeline` / `tools` / `approvals` / `subagents` / `class` / `outline` / `otel_usage` / `otel_session_tree` / `ledger` / `work` / `panel` / `agentic` / `mistakes` / `workstreams` / `worktree` / `custom` / `goal` / `objects` / `waiting` / `worker` / `workers` / `other`), `bucket` (`lt_10ms` / `lt_100ms` / `lt_1s` / `ge_1s`, bounds exclusive, so exactly 10ms is `lt_100ms`) | `crew_log/eager.py::_advance` and `::_advance_session` close each pass through `metrics/crew_log_health.py::note_fold_pass`. One point per fold the eager worker's own pass ADVANCED over one coalesced batch, on that worker's thread and nowhere else: every record site is a thread-local check that returns at once on another thread, so the same fold code reached from a dashboard read records nothing. A session pass walks one unit's file once for every session fold, so the duration is the pass's and is attributed to each fold that moved. A pass that advanced nothing records no apply, whether an unchanged live cell answered it, the read path refused it, or it raised, so `fold.start` above `fold.apply` is the share of eager folding that produced no value. READ THIS BEFORE READING THAT RATIO: when a dashboard read reaches a growing cell first, the read does the folding and the worker's pass behind it finds nothing changed, so that fold counts as a start and not as an apply; the pair describes eager folding, not all folding. The bucket measures the pass end to end, INCLUDING any wait for the per-cell fold lock, because a pass held up behind a reader is slow eager folding. The clock is read once when the pass closes, before any point is recorded, so every fold of one pass lands in the same bucket and a first recorder build is not part of the duration. A `bucket` counter rather than a histogram, per the no-new-histogram rule: the edges live in `crew_log_health.bucket_for` (shared with `savepoint.write`) and in this row, nowhere else. The `fold` catalogue has ONE owner, `crew_log/projection_catalogue.py::FOLD_NAMES`, read into a frozen set at import, so a fold the crew log gains is labelled with no edit here and the names above are the catalogue as it stands rather than a second copy that could drift. A second literal copy with a check that raised on drift would be reached through the fold surface's module-scope import of the metrics module, which would turn a forgotten label edit into a failed import of every dashboard read and session fold. |
| `kirocrew.crew_log.fold.start` | counter | `scope` (as above), `origin` (`warm` / `savepoint` / `cold` / `other`) | The branches that decide where a fold's starting state comes from, which are `crew_log/projection_session.py::_fold_attempt` and `crew_log/projection_slot_memo.py::_fold_slot_warm_locked`, leave a thread-local mark (`crew_log_health.note_fold_origin`), and the eager worker turns it into a point when it closes the pass. A mark rather than a record because two of those branches hold a per-cell fold lock and a first `get_recorder()` builds the telemetry provider synchronously, which would hold that lock against a waiting reader; the marks are keyed by scope because resolving a slot fold's units can fold a session log. Exactly one point per eager pass: a pass that folded twice after the file changed identity under it reports the origin it finally folded from, and a pass that raised before choosing one records nothing at all. Eager fold worker thread only, as `fold.apply` is. A rising `cold` share is what a savepoint that is no longer being kept looks like from the outside; `warm` includes a pass an unchanged live cell answered without folding anything, which is the case `fold.apply` leaves out. |
| `kirocrew.embed.queue_wait` / `.inference` | histograms (ms) | queue wait: none; inference: `chars_bucket` (`<=128` / `<=512` / `<=2000` / `<=6000` / `>6000`) | `embeddings_llama.py::_emit_embed_timing`; separates time waiting behind another embed from model inference time. |
| `kirocrew.telegram.api.duration` | histogram (ms) | `method` (Bot API method), `outcome` (`ok` / `timeout` / `rate_limited` / `error`) | `telegram/client_http.py::_record_api_duration`; awaited Bot API round-trip latency. |
| `kirocrew.mcp.backend.acquire.duration` | histogram (ms) | `warm` (bool — `not was_spawned`) | `mcp_gateway/daemon/diagnostics.py::_emit_backend_acquire_metric` — ensure_backend pre-flight + lazy-spawn paths; acquire-only duration captured before attach_stub/create_task overhead. |
| `kirocrew.mcp.lazy_load.count` / `.duration` | counter + histogram (ms) | `transport` (`stdio`) | `mcp_gateway/daemon/diagnostics.py::_emit_lazy_load_metrics` — legacy lazy-spawn path (also emits backend.acquire). |
| `kirocrew.mcp.warm_pool.acquire` | counter | `result` (`hit` / `miss`) | `mcp_gateway/prewarm.py::HotKeyStore.record_outcome` (emitted outside the lock). |
| `kirocrew.mcp_gateway.backends.live` | gauge (1) | `class` (`first_party` / `third_party` / `other`) | `metrics/mcp_gateway_gauges.py::register_mcp_gateway_gauges`, callbacks run only at reader collection and observe only in the process that called `bind_pool` (gatewayd, in `run_gatewayd`). Live pooled backend processes, read through `BackendPool.live_pooled_backends`: the same population the dashboard's pool snapshot (`BackendPool.metrics_snapshot_async`, served by `daemon/control.py`) counts, so the two saving figures agree. Draining backends (an old process finishing calls after a credential rotation) and connection-private backends (never shared) are excluded: no session can be pooled onto either. `class` is `first_party` for a name in `mcp_discovery_managed._MANAGED_SERVER_NAMES`, `third_party` for any other name, `other` when the name is missing; the name is dropped after classifying. `first_party` and `third_party` are always published (0 is a real reading), `other` only when non-zero. |
| `kirocrew.mcp_gateway.sessions.attached` | gauge (1) | `class` | Same module and population: the summed stub attachments (`Backend.refcount`) on those backends. `sessions.attached - backends.live` is the number of backend processes pooling avoided. One runtime opens one stub per server however many sessions it hosts, so this is a lower bound on sessions and the saving derived from it is a lower bound too. This gauge and `backends.live` read the population only (`read_pool(with_rss=False)`) and run no RSS probe, so one collection walks each backend's tree once, for `backends.rss_bytes`. |
| `kirocrew.mcp_gateway.backends.rss_bytes` | gauge (By) | `class` | Same module and population: summed current RSS of each backend through `mcp_gateway/pool.py::backend_rss_kb`, the probe the dashboard's pool snapshot uses (the backend pid AND its descendants, so a launcher that forks the real server is measured with it; KiB, exported as bytes). A pid with no reading (it died, or the platform has no `/proc` subtree walk: macOS and Windows) adds 0 and is skipped; a class where no backend could be read publishes nothing, a gap rather than a fake zero. `bytes_saved ~= (sessions.attached - backends.live) * backends.rss_bytes / backends.live`. gatewayd's own RSS is `kirocrew.process.memory.rss_bytes` where the resource has `kirocrew.process.role=gatewayd`; the main process's has no `kirocrew.process.role`. |
| `kirocrew.chat_runtime_share.toggled` | counter | `state` (`on` / `off`) | `dashboard/server_runtime/config_watch.py` live-config applier on `dashboard.feature_previews` -> `metrics/chat_runtime_share.py::record_toggled`: one count when the `chat_runtime_sharing` preview flips between two applied documents, from any writer (Settings, CLI, a hand edit). Both sides are read by `acp.chat_runtime_sharing.chat_runtime_sharing_enabled`, through `agent_sdk/chat_runtime_sharing.py`, the same reader the inventory gauge uses. Whether it is on NOW is `kirocrew.inventory.config.toggle{key=preview_chat_runtime_sharing}`. With the runtime fabric on, that reader answers on for both documents (sharing follows the fabric's switch, frozen at gateway start), so a gateway started on counts no flip, whichever preview is edited; the series only ever means a flip of the sharing in force. |
| `kirocrew.chat_runtime_share.placed` | counter | `outcome` (`spawned` / `joined` / `refused`), `reason` (`chat_sharing_ineligible_reason`'s branch names plus `native_subagents` and `auto_permission_mode`, `none` on a placement, `other`), `tenants` (`1` / `2` / `3` / `4-7` / `8-10` / `11+` after the placement, `none` on a refusal; with the runtime fabric on, `11-32` / `33-64` / `65+` replace `11+`), `tree` (`chat` / `bot`: whether the process serves a Bot's session tree, `none` on a refusal), `harness` (`metrics.harness.harness_for_backend` of the chat's backend; with `reason=harness_switched_off` it names the harness whose own switch is off) | `providers/chat_share.py`: `resolve_chat_share` counts a refusal (preview on, start refused); `ChatSharePlacement._accept` counts the confirmed placement, beside its WARNING line. Nothing counts while the preview is off: `resolve_chat_share` returns before either. |
| `kirocrew.chat_runtime_share.processes` / `.tenants` | gauge (1) | none | `metrics/chat_runtime_share.py::register_chat_runtime_share_gauges` (registered from `metrics/shared_process_gauges.py` beside the MCP gateway pool gauges), read at collection from `RuntimeOwnership.keyed_lease_counts`: live runtimes placed under a compatibility key (a `ChatRuntimeKey`; registration leases are keyed by the runtime itself and are left out), and the chat leases on them. `tenants - processes` is processes saved. Publishes nothing until this process has placed or refused a chat with the preview on, so no other process exports zeros. |
| `kirocrew.chat_runtime_share.rss_sampled` | counter | `tenants` (`2` / `3` / `4-7` / `8-10` / `11+`; with the runtime fabric on, `11-32` / `33-64` / `65+` replace `11+`), `rss` (`le_512m` / `le_1g` / `le_2g` / `le_4g` / `le_8g` / `gt_8g`, MiB, each edge inclusive) | `session_cleanup_spare.py::note_rss_measured`, called where the RSS watchdog tick first measures a pid's tree (`session_cleanup.py::_rss_threshold_check`, `session_cleanup_leftovers.py`), so a shared process is counted once per tick. Only pids holding two or more chat leases. No sample while `session.watchdog_rss_max_mb` is 0. |
| `kirocrew.chat_runtime_share.reclaimed` | counter | `reason` (`rss`, `age`, `unconfirmed_close`, `mcp_init`, `start_timeout`, `settings_unread`, `sign_in`) | `session_cleanup_spare.py::rss_limit_for`, when a shared process over its scaled ceiling is newly closed to joins (`RuntimeOwnership.close_to_joins` returned non-zero), once per process (`rss`; with the runtime fabric on `session_rss_drain_fabric.note_reading`, a process with one chat included); `FabricRuntimeOwnership._drained_for_age` past `max_age_secs` (`age`); `session_provider_shared.close_after_unconfirmed_close` after a co-tenant's unconfirmed close (`unconfirmed_close`); `chat_share_fabric._close_poisoned` after a join's session start failed MCP init (`mcp_init`) or timed out (`start_timeout`) there, or after any start whose engine could not read the organization's settings (`settings_unread`); `kas_mcp_lazy_sign_in_fabric.close_after_failed_sign_in` after a mid-session MCP sign-in a live session was shown did not finish (`sign_in`). The last five run with the runtime fabric on only. |
| `kirocrew.chat_runtime_share.process_died` | counter | `expected` (`true` / `false`), `tenants` (`0` / `1` / `2` / `3` / `4-7` / `8-10` / `11+` chat leases at death; with the runtime fabric on, `11-32` / `33-64` / `65+` replace `11+`) | `runtime_death.py::announce`, the one place every ACP runtime death is classified. `tenants` is the larger of the kill gate's live count and `RuntimeOwnership.held_leases_on_runtime` (by identity, alive or not), so a process the exit watcher reaped before `_mark_dead` still counts the chats it held. `expected=false, tenants>=2` is a shared crash; `tenants` is its blast radius. |
| `kirocrew.chat_runtime_share.turn_started` | counter | `tenants` (chat leases on the process when the prompt went out, `0` unless this turn's own session holds one of them: a subagent on its host chat's process or a background runtime reads `0`), `delay` (`le_1s` / `le_2s` / `le_5s` / `le_10s` / `le_20s` / `le_30s` / `le_60s` / `gt_60s`, each edge inclusive), `shared` (`true` when the process was placed by chat runtime sharing, `RuntimeOwnership.placed_by_sharing`, founder or joiner; `false` otherwise, preview off included), `harness` (`metrics/harness.py::harness_for_backend`, as on `kirocrew.turn.completed`) | `acp/session_handle_turn.py::_run_turn`: prompt written to the turn's first own event (a co-tenant's fanned `runtime_global` frame and a watchdog-synthesized terminal are skipped, so a turn the backend never answered records no start). `acp/client_turn.py::stream_events` counts the same span on the `AcpClient` arm (a claude, goose or deepseek chat that does not share, and every other per-process harness) with `tenants` `1` for a session the gateway registered (any channel, the one tenant of its own process: `runtime_ownership.acquire_session_lease` marks the client where a runtime-backed session takes its lease) and `0` for an unregistered one (a subagent, a worker-pool client), `shared=false`, skipping a synthesized terminal. Every ACP turn a provider streams. |
| `kirocrew.chat_runtime_share.turn_ended` | counter | `tenants` (as read at start), `outcome` (`metrics/turns.py::turn_outcome`, the classifier `kirocrew.turn.completed` uses), `harness` | Same function, once per turn at the first `EVENT_COMPLETE` it hands its consumer. `tool_stall` and `stale_recover` are the watchdog terminals. |
| `kirocrew.chat_runtime_share.kas_queued` | counter | `tenants` | `acp/session_handle_kas.py::_handle_kas_session_info` on a `session_info_update` with `_meta.kiro.kind == "queued"`: KAS parked the prompt behind another session's turn (`AgentExecutionWaitingForActiveSlot`). From engine 0.66.104 a chat turn never waits there, so on a shared process this stays at about zero. |
| `kirocrew.kas.engine_install` | counter | `outcome` (`installed` / `failed` / `host_unsupported`), `caller` (`spawn` / `dashboard` / `startup` / `other`) | `acp/kas_engine_install.py::install_pinned_engine`, one per download attempt that ran (an engine already present counts nothing). A failed spawn-time install fails that spawn; there is no relay fallback. |
| `kirocrew.skill.lazy_load.count` / `.duration` | counter + histogram (ms) | `hit` (bool); the counter also `skill` (closed, see the usage metrics section) | `skills_body_reads.py::load_skill` (bound as `SkillsLoader.load_skill`) via `_emit_lazy_load_metric` (best-effort; never breaks skill loading). Not for the bodies `skill_search` reads to match its terms (`skill_runtime/search.py::_body_matches`, inside `reads_are_not_loads`), which load no skill. |
| `kirocrew.voice.stt.started` | counter | `provider` | `metrics/voice.py::stt_session_begin`, from `dashboard/stt_stream.py` once a dictation socket passes its guards. Every attribute value of the `kirocrew.voice.*` family is a closed tuple in `metrics/voice.py`, and anything else maps to `other`; `provider` is a built-in name, `registered` for a provider an edition registered, or `other`. No transcript, reply text, voice id, language or error message is an attribute. |
| `kirocrew.voice.stt.ended` | counter | `provider`, `outcome` (`ok` / `error` / `timeout` / `refused`), `duration` (`lt_10s` / `10_60s` / `1_5m` / `5_15m` / `15_60m` / `gt_60m`), `first_partial` (`lt_500ms` / `500ms_1s` / `1_2s` / `2_5s` / `gt_5s` / `none`, measured from the socket opening), `transcript` (`nonempty` / `empty`) | `metrics/voice.py::stt_session_end`, called from the socket's single `stt_stream_end` audit, so each started session ends once. Latency is a bucket attribute on a counter, not a histogram, because a product destination takes counters and gauges only. |
| `kirocrew.voice.stt.errors` | counter | `provider`, `code` (`metrics/voice.py::STT_ERROR_CODES`) | `metrics/voice.py::observe_stt_frame`, one point per `error` frame the `/api/ws/stt` socket sends. |
| `kirocrew.voice.unavailable` | counter | `reason` (`forbidden_origin` / `stt_disabled` / `provider_off` / `streaming_off` / `provider_not_streaming` / `busy`) | `metrics/voice.py::record_stt_unavailable`, from `dashboard/stt_stream.py` when dictation is refused before a session starts. |
| `kirocrew.voice.tts.replies` | counter | `provider` (`system` / `polly` / `registered` / `other`), `outcome` (`ok` / `cancelled` / `busy` / `invalid` / `unavailable` / `sandbox_refused` / `error`), `first_audio` (the latency buckets above) | `metrics/voice.py::tts_request_end`, from `dashboard/chat_voice.py` once per answered `POST /api/voice/synthesize`. |
| `kirocrew.security.redaction.fail_closed` | counter | none | `security/redaction_structured/compat.py::_count_fail_closed`, one point each time credential redaction replaces a whole text because its detectors raised. Guarded against re-entry; a telemetry failure never breaks redaction. |
| `kirocrew.subagent.spawned` | counter | `concurrency` (int — the live running count INCLUDING this spawn, bounded by the manager's own concurrency cap, so a MAX over it is the high-water mark without a second instrument), `batched` (bool — the spawn is a member of a fan-out wave rather than a lone one) | `subagent_manager/admission/pump.py::_PumpMixin._log_spawned_impl` — the confirmed-start funnel, reached only after a spawn is admitted, so a rejected or never-started spawn is not counted (a promise an admission-time increment could not make). The `emit_counter` import is function-local, not module-level: `bind_component_globals` rebinds each `*_impl`'s `__globals__` to the owning namespace, where a module-level import here would not be visible. |
| `kirocrew.subagent.completed` | counter | `outcome` (`completed` / `failed` / `stopped` / `unknown` -- `SubagentInfo.outcome`'s own canonical three-way classification, restated as `metrics/events.py::SUBAGENT_OUTCOMES` because `metrics` sits below the sub-agent manager in the dependency order, and folded through `subagent_outcome` so a record whose outcome cannot be read lands on `unknown` rather than being guessed as `failed`) | `subagent_manager/terminal.py::TerminalCoordinator._record_terminal_metric`, called from `_report_terminal_impl` past the point its finalize claim has been granted. That point, rather than either crew-log closer, is what makes one increment per run true: the reaper and the run loop's own `finally` both race to report and exactly one is let through, whereas a counter on `subagent/completed` and a second on `subagent/failed` would count a run twice on the paths that reach both. Gated on `telemetry.enabled` alone and NOT on the crew-log emitter, so the population is not narrowed to installs that happen to keep a crew log. The `emit_counter` import is function-local for the reason the row above gives. |
| `kirocrew.subagent.dependency_waits` | counter | `kind` (the dependency signal kinds a run can wait on, `metrics/events.py::SUBAGENT_DEPENDENCY_WAIT_KINDS`: `rate_limited` / `concurrency_exceeded` / `dependency_unavailable` / `quota_exhausted` (with a known reset; no built-in adapter produces one today) / `other`), `scope` (the scope's family, the part before its first `:`: `provider` / `mcp_gateway` / `http` / `github` / `other`) | `subagent_manager/run_yields.py::_dependency_report_db`, one best-effort increment per dependency wait the coordinator accepted for a sub-agent run, in the park's database phase (on the store's writer thread in production) right after the `wait` verdict; a run parked again after its wake counts again. It counts accepted waits, not provider errors or released slots: a 5xx or the MCP gateway's capacity parks too, and an error that does not park (no durable queue, a `no_row`, `unpersisted` or `deadline` verdict, a terminal signal, the in-turn retry, a model fallback) is not counted. `scope` is the scope family, not always the dependency that refused: the built-in adapters run GitHub, then HTTP, then ACP, so a provider error whose text names GitHub or keeps an HTTP status can be `github` or `http`; the ACP adapter's scopes are `provider`, the infrastructure rung's `mcp_gateway`, and any other family folds to `other`. The `mcp_gateway` slice overlaps `kirocrew.recovery.attempts{layer="L1_tool_call"}`, which counts the rung's decisions (main chat included) rather than accepted waits. The parent chat's throttle recoveries are `kirocrew.watchdog.recovery.outcome{mechanism="throttle"}`. No unbounded scope value, no adapter text and no run id reaches an attribute. Unlike `kirocrew.subagent.spawned` and `kirocrew.subagent.completed`, it is not in `PRODUCT_METRICS`, so `metrics/schema_manifest.json` does not list it. Dependency waits of the runner lane (TaskRunner steps, workflow `ctx.agent()` calls) are not counted. `kirocrew.taskq.depth{state="waiting_dependency"}` is the sampled number of waiting rows (rowless holds not included, stop-recovery and runner-lane waits included), not a count of waits. |
| `kirocrew.webhook.requests` | counter | `outcome`, over two disjoint halves plus a remainder. Recorded runs (`webhooks.VALID_OUTCOMES`): `completed` / `degraded` / `timeout` / `error` / `rejected_capacity` / `unauthorized` / `disabled`, and for a connection's message `delivered` / `undelivered`. Refusals counted without a recorded run's outcome (`webhooks.METRIC_REFUSAL_OUTCOMES`): `throttled` (the per-source auth-failure throttle, or a connection over its send budget), `unavailable` (a store the endpoint must read is unreadable, or a destination agent could not be verified), `rejected_body` (the request's own content refused -- too large, unreadable, unparseable, or a field of the wrong type). Remainder: `other`. The halves are disjoint by construction and pinned by a test, so one request is never counted under both. No free text reaches an attribute -- the run's `detail`, `name`, hook id, session key and token id are all excluded. This extends RFC 6.4's list, which named only the recorded-run outcomes. | TWO emitters, both through `webhooks.py::count_request`, and neither is redundant. `WebhookRunStore.record` counts each recorded run, outside its own `try`, since the series counts the DECISION and not the history row. The webhook routes (`handlers/hooks.py::api_hooks_agent`, `handlers/webhook_connections.py::api_hooks_send` and the admission they share, `handlers/hooks_webhook_admission.py`) count the requests they turn away before a run exists, with an inline `count_request` immediately above each refusing `return` that records no run -- recording there is impossible or self-defeating (the unreadable store is what would be written; the throttle exists to stop doing work). Inline rather than through a shared helper because the error-code contract gate requires a literal `code` in a dict literal at the `json_response` site, which a helper taking the body as a parameter cannot provide; A connection's message refused before delivery also gets an `undelivered` history row (`log_refused_call`); that row is written with `counted=True` and adds nothing to the series, so the request stays under its refusal member. Completeness is guaranteed instead by `test_webhooks_request_counter.py::test_every_refusal_branch_is_counted`, which reads the function's syntax tree and fails if any answer reaches a caller without reaching the counter. The accepted path is NOT counted at admission: its run records its own terminal outcome later, and counting both would double-count it. |
| `kirocrew.inventory.webhooks.registered` | observable gauge | none | `metrics/inventory_gauges.py::read_registered_webhooks` -- entry count of the webhook callback registrations in `hooks.json`, reduced by `webhooks.registered_context_count`, the same owner the dashboard's listing and its id-addressed delete use, so the gauge cannot report a number no surface can confirm. The file is shared with the script-hook store, whose entries are not registrations and are not counted. A MISSING file is a genuine 0 (the steady state of an install that uses no webhooks); a file that is present and does not parse yields NO observation and increments `kirocrew.inventory.probe.failures{probe=webhooks}`, the same fault/gap split `crons.json` draws. `registered_context_count` reads it without logging, so a file that stays corrupt is reported at WARNING once, by the probe, not on every export interval. No hook id, session key or context summary is read -- each is agent-chosen free text, and the count rides in the value. |
| `kirocrew.cron.fires` | counter | `kind` (`agent` / `script` / `command` / `hook` — the dispatch shape; `script`, `command` and `hook` (an app's own `on_schedule`) bypass the model entirely, so this is the split between a job that costs tokens and one that costs none), `trigger` (`scheduled` / `manual`) | `cron_service/service/run_execution.py::_run_job_isolated` (bound as `CronService._run_job_isolated`), one increment per execution, emitted BEFORE the jitter sleep so a run cancelled during jitter still counts as fired. No job id, name, message or schedule string reaches the attributes. |
| `kirocrew.artifact.created` | counter | `kind` (the closed `ALLOWED_KINDS` set), `source` (the closed `ALLOWED_SOURCES` set), `kind_auto` (bool — the kind was inferred from the content rather than pinned by the caller) | `artifacts_writes.py::create` (bound as `ArtifactStore.create`), emitted after the write and its change notification, so a failed create contributes nothing. `kind` and `source` are exactly the values `_validate_kind` / `_validate_source` already close over, so no slug or free-form label can enter the series. |
| `kirocrew.workflow.runs` | counter | `authored` (bool — the run writes its own script from an intent instead of executing supplied source), `replay` (bool — a restart-subtree reusing cached agent results rather than re-calling the model) | `workflows/runner.py::WorkflowRunner.run`, the one place every run passes before executing anything, foreground or background (the background entry point drives this same method). Both attributes are booleans over run mode; no intent text, script or run id is emitted. |
| `kirocrew.work.created` | counter | `kind` (`goal` / `item`), `depth` (`0` / `1` / `2+` — the creating board's own depth) | `dashboard/handlers/work_ledger_conductor.py::api_work_ledger_record` via `_count_recorded`, after the write's `work/recorded` entry landed in the crew log, which is the point the route itself treats as the commit. `kind=goal` counts ONLY the goal write that opened the board (its committed header carries `goal_version == 1`); a reword, a round bump, a cap raise and an explicit `new_goal` are all later writes and count nothing, so the series reads as boards rather than as goal writes. `kind=item` is one minted item. Declared in `metrics/work.py`; no goal text, title, acceptance or item id is emitted. |
| `kirocrew.work.item_closed` | counter | `state` (`accepted` / `rejected` / `abandoned` — the ledger's terminal states, since `close` refuses `open`), `fails` (`0` / `1` / `2` / `3+`), `duration` (`le_10m` / `le_1h` / `le_4h` / `gt_4h`, each edge inclusive: 600 s / 3600 s / 14400 s from the item's `created_at` to its `closed_at`, beyond which `gt_4h`) | Same site, on `action=close`, from the committed item rather than from the request. A duration is a bucketed counter rather than a histogram so the distribution survives a backend that keeps no explicit buckets; the edges live in `metrics/work.py::DURATION_BUCKET_EDGE_SECS`. An unreadable or missing stamp yields `duration=other` rather than a plausible-looking zero. Counted at the close rather than in the crew log's `work` fold because that fold forgets a closed item once `WORK_CLOSED_WINDOW` newer ones close, keeping only a total — so `state`, `fails` and the duration exist only at the moment the close commits. |
| `kirocrew.work.dispatches` | counter | `target_kind` (`session` / `crew`) | Same site, on `action=bind` — the action that names the target — after that bind's `work/recorded` entry landed. Deliberately NOT on the `crew/dispatch` echo written just after it: that echo is best-effort and is skipped entirely for a board driven from a slot belonging to no crew, so counting on it would drop every dispatch such a board made. `session` is the only kind the bind builds; `crew` is declared because `crew_log/entry_types.py::CREW_TARGET_KINDS` names it, so a second target kind lands in its own series instead of in `other`. |
| `kirocrew.work.reports` | counter | `status` (`progress` / `done` / `blocked` / `question` / `reply` / `failed`; `reply` only while `work_ledger.remote_dispatch` is on), `reason` (`approval` / `needs_human` / `none` when the report named none) | `dashboard/handlers/work_ledger_worker.py::api_work_report`, after the report's `work/recorded` entry landed, from the committed item. A refused report — an unknown or closed item, a `done` carrying no evidence, a status outside the worker's vocabulary — returns before this point and contributes nothing. `reason` is carried as the literal `none` rather than omitted, so "no reason given" is distinguishable from a dropped attribute. `failed` is declared because `crew_log/entry_types.py::CREW_REPORT_STATUSES` names it; the ledger's worker half can commit only the others, so this route never emits it today. No summary or artifact text is emitted. |
| `kirocrew.crew_mode.turned_on` | counter | `via` (`switch` / `create`), `repeat` (bool — a conductor mode chat already existed) | `dashboard/chat_api/agent_switch.py::switch_slot_agent` after a committed switch from a non-conductor onto a conductor (`via=switch`), and `dashboard/chat_api/slot_create.py::api_chat_slot_create` for a new chat born on one (`via=create`). `repeat` is the repeat-use signal: true when the gateway already knew another conductor mode root. No session key, title or agent name is emitted. |
| `kirocrew.crew_mode.new_chats` | counter | `crew_mode` (bool) | `slot_create.py::api_chat_slot_create`, one per new chat. The share of new chats in conductor mode is `sum(kirocrew.crew_mode.turned_on) / sum(kirocrew.crew_mode.new_chats)` over a window. |
| `kirocrew.crew_mode.runs_finished` | counter | `state` (`accepted` / `rejected` / `abandoned`) | `dashboard/handlers/work_ledger_conductor.py::_count_crew_mode_run`, after an `action=close` on a board a conductor mode root owns landed in the crew log. A run is one crew member item a conductor mode chat dispatched. |
| `kirocrew.crew_mode.steers_per_run` | counter | `steers` (`0` / `1` / `2` / `3+`) | Same site: the closed item's own `steer` events, bucketed. A bucketed counter rather than a histogram so the distribution survives a backend with no explicit buckets. |
| `kirocrew.crew_mode.steers` | counter | `on_item` (bool — the steer landed as a `steer` event on a ledger item) | `dashboard/handlers/crew_workers.py::api_crew_worker_steer`, one per delivered person steer. No message text is emitted. |
| `kirocrew.crew_mode.worker_waits` | counter | `status` (`blocked` / `question`), `reason` (`approval` / `needs_human` / `none`) | `dashboard/handlers/work_ledger_worker.py::api_work_report`, after a committed report on a conductor mode board that says the crew member is stuck or needs the person. Other statuses count nothing here. No summary text is emitted. |
| `kirocrew.context.compactions` | counter | `success` (bool — whether the compaction ATTEMPT itself completed); `trigger` (`threshold` when context use crossed the auto-compact threshold, `idle` when `session.idle_compaction` compacted a quiet chat before its cache expired) | `session_compaction.py::CompactionCoordinator._fire_compact_callback`, one point per compaction that reached a verdict. Placed on this method rather than inside the callback because every compaction passes through here whether or not a surface registered a compact callback, and the early return below would otherwise drop exactly the surfaces that register none. The sum is compaction ATTEMPTS. `success` is deliberately NOT an effectiveness measure: the coordinator learns whether the backend finished the compaction, not how much context it actually freed, and no before/after context reading is taken, so a compaction can complete while reclaiming little. **The counter's `success` is also not the callback's.** `_recycle_held` fires this funnel with `success=True` because the SESSION now has headroom — which is what the callback needs to know — but it is reached exactly when an in-place `/compact` FAILED and the provider had to be replaced instead. Counting that as a successful compaction would report the failure mode as the success case, so the counter reports `False` there. The recycling marker is set for the whole of `_recycle_held` and popped only after this call, which is what separates the two populations at this point; `test_a_failed_compact_that_recycles_is_not_counted_successful` pins that ordering. |
| `kirocrew.mcp.reconnects` | counter | `pool` (bool — the connection is served a shared backend rather than a private one, after any hazard retreat) | `mcp_gateway/daemon/connection.py::_handle_connection`, one increment per reconnecting stub's replayed `initialize` the daemon receives: the first `initialize` on a Register that carries `reconnect` (which `stub_link._reconnect` sets, and which the daemon keeps out of the Register it retains, so a resource-subscription holder re-registering from it is not counted). That can exceed completed reconnects when a replay times out and is retried, or is then refused by the stub. The stub records no metric, so it never builds a recorder. Each increment is a bridge that died and was being rebuilt under a live session, so a rising rate is daemon instability that sessions are absorbing silently. The per-session reconnect ordinal and the stub's replay detail go to the stub's log line only, never the attributes. |
| `kirocrew.mcp_gateway.claims.unmatched` | counter | none | `mcp_gateway/daemon/identity.py::_warn_unmatched_claims`, on the daemon's heartbeat sweep, one per session it names at WARNING because its claim still matched no stub connection past the session start budget (300 s) although the gateway's agent binding for that session named an agent, so its stubs were owed (a confined session, whose servers run per chat, and a runtime that exited are not counted). A rising count is chats whose MCP servers never came. The session key and pid go to the log line only, never the attributes |
| `kirocrew.mcp_gateway.liveness.escalated_probes` | counter | `answered` (bool — the daemon replied to the longer probe after missing the fast 2 s ping) | `mcp_gateway/manager.py`, once per escalated liveness probe. `answered=true` is a loaded-but-alive daemon, the precursor to a kill cycle; `false` missed both probes |
| `kirocrew.mcp_gateway.liveness.escalated_latency_ms` | histogram (ms) | `process` (`gatewayd`) | `mcp_gateway/manager.py`, recorded only when the escalated probe was answered (a miss has no latency), so the `_LIVENESS_ESCALATED_TIMEOUT_SECS` bound can be checked against field data |
| `kirocrew.approval.decisions` | counter | `decision` (`allow` / `auto_approve` / `deny` — the gate's own bounded action constant), `security_deny` (bool — separates a hard security refusal from a policy-state deny) | `hook_runtime/hook_types.py::ToolHookResult._count`, called by the four result factories and nowhere else, so it fires exactly once per gate consultation. A surface that OVERRIDES the gate constructs a result directly (the chat runner downgrading an auto-approve to an interactive card, for instance) and is deliberately NOT counted: counting every construction would report one request as two decisions and keep a count for a verdict that was discarded. Counting from the factories rather than from `__post_init__` behind a flag is what removes the flag — it had no reader but the counter, so it was state carried purely to signal. Both attributes are bounded by construction — no deny reason, tool name or command reaches the recorder. |
| `kirocrew.adaptive.decisions` | counter | `action` (`decrease` / `increase` / `pause` / `probe` / `resume`) | `adaptive/controller.py::AdaptiveController.apply`; emitted only when adaptive concurrency changes a cap or pause state, not on hold/fixed ticks. |
| `kirocrew.shared_crew.start_now` | counter | `outcome` (`started` / `already_started` / `refused` / `failed`), `reason` (`none` / `not_queued` / `start_now_limit` / `memory_floor` / `owner_only` / `app_token` / `runtime_error`), `over` (`none` / `principal` / `crew` / `both`), `caller` (`dashboard` / `app` / `internal`) | `shared_crew/admission_start_now.py::record_attempt`, one per Start now attempt on a queued chat turn, granted or refused. No work id, slot or session key is emitted. |
| `kirocrew.sel.prune_failed.count` | counter | — | `heartbeat.py`; one point when the daily Security Event Log retention prune raises. |
| `kirocrew.taskq.depth` | histogram (1) | `state` (a `taskq.model` state name — the closed `model.STATES` set, terminals included: the sampler reads a bare `GROUP BY state`) | `dashboard/session_health.py::SessionHealthMonitor._sample_metrics`, one observation per state per health computation: the durable queue's depth as the sampler saw it. The aggregator's last/max reading per state is the gauge. |
| `kirocrew.taskq.oldest_wait_secs` | histogram (s) | — | same sampler; age of the oldest row still waiting for dispatch (`TaskStore.oldest_wait_secs`). |
| `kirocrew.taskq.completions` | counter | `outcome` (the terminal state name) | `taskq/store.py::TaskStore.transition` on every terminal write and `TaskStore.cancel`; the rate over it is the completion rate. |
| `kirocrew.taskq.effective_cap` | histogram (1) | `lane_kind` (`subagents`, `spawn_gate`, or a name a controller registers — code-bounded) | same sampler; the cap currently ENFORCED per lane, equal to the user maximum only when nothing is degraded. |
| `kirocrew.taskq.pressure_reason` | counter | `reason` (the controller's closed reason enum) | same sampler, one increment per health computation taken while a degrade reason is active. |
| `kirocrew.crew_log.savepoint.write` | counter | `kind` (`session` / `slot` / `other`), `outcome` (`written` / `failed`), `bucket` (`lt_10ms` / `lt_100ms` / `lt_1s` / `ge_1s`) | `crew_log/checkpoint.py::save` (`session`) and `::save_slot` (`slot`), one point per pass that actually offered a payload to the savepoint store — roughly once per 256 entries. A pass that returned before writing (no write earned yet, no witness, the unit removed, the lease contended, an unserializable state, every fold sitting at another boundary) records NOTHING: those are refusals, and counting them as failures would read as a failing disk. `outcome` compares what landed against what was OFFERED (`written == attempted`), not against the whole bundle — a session pass skips any fold whose boundary its witness does not certify, and holding the pass to those too would report a refusal as a failing disk. Whether the bundle may then CLAIM a savepoint is a stricter question answered separately in `save`. Both points are taken in a `finally`, so a raise through the store counts as `failed` rather than going unrecorded, and both are emitted after `release_lease` so the first (synchronous) recorder build cannot lengthen the window in which a removal of that unit is refused. `bucket` bands the store write itself from a `time.monotonic()` pair; both call sites are on the fold and read path, never a write thread. No unit id, slot key or fold name is an attribute. |
| `kirocrew.crew_log.eager.queue_depth` | gauge (observable) | — | `metrics/crew_log_health.py::read_eager_queue_depth` → `crew_log/eager.py::queue_depth`, the live `Queue.qsize()` read when a reader collects. A gauge from live state rather than an up/down counter, so a crash cannot leave it drifting. **Absent**, not zero, when this process has committed no eager entry: there is no fold thread and no queue, which is a different fact from an empty queue. The reader never calls `_ensure_worker`, so a telemetry collection cannot be the thing that starts the fold thread. |
| `kirocrew.crew_log.writer.buffered` | gauge (observable) | — | `metrics/crew_log_health.py::read_writer_buffered`, `WriterStats.buffered` plus `WriterStats.claimed` read live at collection — crew log entries the writer is holding, including the unattempted rest of a batch a pass has claimed (out of the buffer, so a hung write would otherwise read 0; a solo job's entry being written is in neither count, while a group commit's stay claimed until it returns), the backlog number that distinguishes a stale board from a wedged disk. Same two rules as the queue gauge: live state rather than an up/down counter, and **absent** rather than zero when no writer was built in this process (it reads the installed instance directly rather than through the accessor, which would build one). |
| `kirocrew.crew_log.bus.subscriber_error` | counter | `kind` (`fold_advanced` / `tree_advanced` / `other`) | `crew_log/bus.py::publish` and `::_call`, the two branches that swallow a subscriber's exception (mutually exclusive — `_call` serves only the baseline replay in `subscribe`, so one exception is never counted twice). Failure path only, and the count is what the log line cannot give: the publisher is told nothing by design (it has already done the fold), and a WARNING per failed event carries neither a rate nor a total, which is what an operator asks of a subscriber failing on every fold. The bus has no queue — an event with no subscriber is dropped by design — so there is no backlog to measure. **This is the one counter on this table a crew log WRITE thread can reach:** `tree_advanced` is published from the session-tree projection, which a `session/opened` or `session/spawned` job advances while the write-behind is running that job. Three things bound it — a subscriber that returns normally costs nothing at all, the raising path already formats and emits a WARNING that costs more than the counter beside it, and the counter resolves this module from `sys.modules` rather than importing it, so a write thread can never trigger the first load of the metrics facade. `fold_advanced` is published only from the eager fold worker. The exception text and the subscriber's identity never become attributes; a kind the enum has not been taught maps to `other`. |
| `kirocrew.host.procs_peak` / `kirocrew.host.fds_peak` / `kirocrew.host.rss_peak_mb` | histogram | — | names declared in `metrics/events.py` for the host budget's peaks since the previous sample. No code emits them yet, so they never appear in a shard. |
| `kirocrew.loop.lag_ms` | histogram (ms) | `process` (`gateway` / `gatewayd`) | `adaptive/controller.py::AdaptiveController._sample_and_tick`, one observation per controller sample: how late the `sample_secs` timer fired on the gateway event loop, the same number the controller feeds its `loop_lag` signal. The cap decreases and pauses that signal drives are logged at WARNING. |
| `kirocrew.recovery.attempts` | counter | `layer` (`L1_tool_call` … `L5_gateway`), `action` (`retry` / `escalate` / `notify` / `give_up`) | `recovery/ladder.py::RecoveryLadder.observe_failure`, one per decision. |
| `kirocrew.recovery.escalations` | counter | `from_layer`, `to_layer` | same, one per hand-up. |
| `kirocrew.recovery.duration_secs` | histogram (s) | `layer` | `RecoveryLadder.observe_success`: first failure of the run → the success that closed it. |
| `kirocrew.recovery.restarts` | counter | `layer` | `RecoveryLadder.record_restart` (the gatewayd watchdog after each respawn; backend/runtime rebuilds at their sites). |
| `kirocrew.gateway.boot.duration` | histogram (ms) | `server` (`dashboard` / `api`), `outcome` (`ready`) | `dashboard/server.py::start_dashboard` / `dashboard/server_runtime/api_entrypoint.py::start_api_server` — boot-to-ready: wall-clock from the server's `start_time` until `/api/ready` answers 200, with the chats on screen back and the others still coming, so a value cannot be compared with one of a build that waited for every chat, measured on the loop at that moment. Emitted via `metrics/http_metrics.py::record_boot_to_ready` in a worker thread (`diagnostics._kick_ready_records`), because the first use of the recorder waits for whichever thread is building it. Best-effort; never blocks startup. |
| `kirocrew.gateway.request.duration` | histogram (ms) | `method` (fixed HTTP-verb allowlist, else `OTHER`), `route_template` (matched aiohttp canonical TEMPLATE, e.g. `/api/artifacts/{slug}`, else `__unknown__`), `status_class` (`1xx`..`5xx` / `other`); `path` (`local` / `crew` / `placed` / `unknown`) on the five session-control routes that can run on a crew (`create`, `send`, `close`, `stop`, `read`) when their handler's mark reaches the middleware, and on no other route | `metrics/http_metrics.py::make_route_latency_middleware` — outermost gateway middleware on BOTH `start_dashboard` and `start_api_server`. The requests a start answers before its recorder is built are not recorded (`recorder_peek`). Times full in-gateway HTTP handling; upgraded WebSocket connections and `text/event-stream` SSE responses are excluded so connection/turn lifetime cannot pollute request latency. `path` separates the two costs one route template holds: `dashboard/handlers/session_control.py` marks it with `mark_session_control_path()` at the branch it takes (`crew` when the request names a crew, `placed` for a create the hub places on a crew, `local` otherwise), after marking `unknown` on entry, so a request the handler refuses before the branch, or a resend answered from its first reply, keeps `unknown` (a resend's time includes any wait for a first request still running). A request a middleware answers before the handler runs (an auth refusal), or hands to the handler as a copy (a request whose client-sent relay header was stripped), carries no `path`, like any other route. **Bounded cardinality** (see below). |
| `kirocrew.crew.session.started` | counter | `agent_kind` (closed: the owned agent-file stems, plus `default`, `crewmate`, `other`) | `metrics/crew_log_export.py::_otel_usage_diff`, from the crew log's `otel_usage` fold rather than from a session-lifecycle call site. Distinct from `kirocrew.session.started` above, which counts a gateway session allocation split by `session_source`: this one counts a crew LOG opening split by the kind of agent that opened it, and only for logs this process both wrote and could prove were opened after it installed the subscriber. Never over-counts across a restart; under-counts a session opened before install. |
| `kirocrew.crew.turn.started` | counter | `actor` (the crew log's own closed `ACTOR_VALUES` set), `agent_kind` (the same closed set as `kirocrew.crew.session.started`, for the session the turn ran in) | Same module and fold; one add per `turn/started` entry, derived as a delta against the last cumulative render this process exported for that session. On a session's first sight after a restart, a session this process resumed (its `session/opened` with `resumed=True` landed after install) is diffed against the fold's resume floor, the turn totals at that entry, so each turn after the resume counts once; any other session not opened after install is baselined, so its first delivery's turns are not counted. `agent_kind` is read from the fold's already-closed `opened_agent_kind`, never from the raw agent name, so turns run inside conductor and worker sessions can be counted apart. |
| `kirocrew.crew.export.lag` | histogram (ms) | — | Same module, `on_fold_advanced`; one observation per delivery an `_EXPORTERS` row actually handled, so the session-scoped deliveries for other folds that reach the same callback are not timed. Self-timing, so "the export is not slow" is read rather than asserted. SDK default boundaries for now — this instrument is deliberately absent from `_HISTOGRAM_BUCKETS_MS` until a real install's deliveries are measured. |
| `kirocrew.crew.session.tree.depth` | counter | `depth` (closed: `0`, `1`, `2`, `3+`) | Same module, from the crew log's `otel_session_tree` fold; one add per session this process can prove is new to it, bucketed by that session's BIRTH depth as `session/opened.depth` recorded it (`crew_log/otel_session_tree_fold.py::depth_observation` / `depth_bucket`). A counter per bucket label rather than a histogram, so the distribution survives backends that do not keep explicit histogram buckets. A session whose depth could not be established (the tree unseeded, the reading `incomplete`, a creator cited with no log, a cycle) carries no `depth` and is left OUT of the distribution rather than defaulted to 0, roots included, so it is never censored on one side only. |
| `kirocrew.crew.session.tree.child` | counter | `parent_kind` (the creator session's `agent_kind`, same closed set as `kirocrew.crew.session.started`), `nth` (closed: `1`, `2`, `3`, `4-7`, `8+`) | Same module and fold; one add per child session a creator makes, read from the `session/spawned` entries on the creator's own log. `nth` is the child's ordinal among its creator's children (`otel_session_tree_fold.py::nth_bucket_counts`). Creators with at least `k` children = the sum of adds at `nth >= k`, so the width distribution is read without waiting for a creator to end. Same never-over-count rule: a creator not provably new to this process is baselined on first sight. |
| `kirocrew.crew.session.tree.roots` | gauge | — | `crew_log/otel_session_tree_roots.py::register_session_tree_gauge`, registered from `provider.py` beside `register_inventory_gauges` / `register_process_gauges` and so collected on the reader's own thread. How many roots in the folded session tree have at least one child — the count of trees that actually branch, read by folding the in-memory tree once per collection (bounded by `TREE_UNIT_CAP`). A child counts while it holds a log of its own or a child with a log hangs under it: the node a creator's `session/spawned` places for a child with no log (its first turn not run yet, or its history deleted) does not count on its own, so a conductor drops out once no session the folded tree places under it still has a log. A reading the tree cannot give yields a gap, never a `0`, on the same condition the depth counter withholds an add. |
| `kirocrew.process.threads.python` | gauge | — | `metrics/process_gauges.py::register_process_gauges`, callbacks run only at reader collection (no polling threads). `threading.active_count()`. |
| `kirocrew.process.threads.os` | gauge | — | Same module; `platform_compat.process_thread_count(os.getpid())` — OS-level count that catches native pools (ggml, grpc) invisible to `threading`. Linux-only; None elsewhere (gap, not zero). |
| `kirocrew.process.open_fds` | gauge | — | Same module; delegates to `platform_compat.count_open_fds` (shared with gatewayd's zombie-diagnostic `fd_count`): `/proc/self/fd` or `/dev/fd` entry count minus the enumeration fd; Windows reports the kernel handle count (platform-dependent semantics). |
| `kirocrew.process.memory.rss_bytes` / `.peak_rss_bytes` | gauge (By) | — | Same module; delegate to `platform_compat.proc_rss_bytes` (current) / `proc_peak_rss_bytes` (high-water mark), both cross-platform. A 0 return maps to None: gap, never a fake zero sample. |
| `kirocrew.process.cpu.seconds` | gauge (s) | — | Same module; `platform_compat.proc_cpu_seconds` process-lifetime user+system CPU. An observable GAUGE, not a counter: as counters these four were the only CUMULATIVE series exported, and one cumulative series forces every consumer into whole-hour stateful aggregation. Listed in `process_gauges.LIFETIME_TOTAL_METRICS`, which the dashboard aggregator reads to reduce them window-relative rather than reporting a lifetime total as a current reading. A 0 return maps to None: gap, never a fake zero (which the reducer would take as a new baseline). |
| `kirocrew.process.gc.collections` / `.collected` / `.uncollectable` | gauge | `generation` (`0`/`1`/`2`) | Same module; `gc.get_stats()` per generation, process-lifetime totals reported as gauges (see the CPU row). Rules GC in/out of a leak diagnosis (rising uncollectable = reference cycles; flat collected with rising RSS = native leak). |
| `kirocrew.process.memory.rss_sampled` | histogram (By) | `process` | `adaptive/controller.py::AdaptiveController._emit_process_histograms`, one observation per controller sample, from the `HostSample.rss_mb` the loop already probes for its own decisions. A reading of `0.0` publishes nothing: `platform_compat.proc_rss_bytes` answers `0` on failure by contract rather than raising, so the probe's own `except` never fires and a failed read would otherwise enter a CUMULATIVE distribution as a fabricated zero that no later sample can correct — and a live process never has a true resident set of zero, so the strict predicate discards nothing real. The same quantity as the `rss_bytes` gauge above, kept as a SECOND instrument because merging a gauge across instances retains only min/max/mean — a fleet-wide p90 is not recoverable from it at any storage layer, while histograms sharing bucket boundaries merge element-wise. Recorded from the controller rather than from `process_gauges` because OTEL has no observable histogram: a histogram needs a caller on a timer, and this loop already is one. Own bucket family `_RSS_BUCKETS_BYTES`. |
| `kirocrew.process.cpu.utilization` | histogram (1) | `process` | Same emitter and cadence; share of the whole machine as a ratio where `1.0` is every logical core saturated. Computed client-side by `process_gauges.cpu_utilization` from two consecutive `HostSample.cpu_seconds` readings over the interval between the instants those two readings were TAKEN at, divided by `read_logical_cores()`. The instant is `HostSample.cpu_clock`, read inside `probe_host` beside the total rather than on the event loop after the worker thread resumes: the resumption delay varies from tick to tick so it does not cancel, and at the one-second floor of `controller_sample_secs` a few hundred milliseconds of it is a double-digit-percent error in a published value nothing downstream can correct. Computed here rather than downstream because `process.cpu.seconds` is a lifetime TOTAL: a consumer would have to difference consecutive samples per process lifetime and detect restarts to recover a rate, and once that gauge is merged across instances there is nothing left to difference. Returns a gap, never a fake zero, when either reading is `<= 0` (a failed probe reads `0.0`), the clock did not advance, the core count is unknown, or the total went backwards (two different processes). The first tick of a process has no predecessor and so publishes nothing. Values above `1.0` are NOT clamped — nothing samples the clock and the kernel's accounting at the same instant — which is why the bucket family carries a bound above saturation. Own bucket family `_CPU_RATIO_BUCKETS`. |
| `kirocrew.inventory.crons.active` | gauge | — | `metrics/inventory_gauges.py::register_inventory_gauges`, callbacks run only at reader collection. The enabled-count reduction is `cron.enabled_count_from_disk`, a module-level sibling of `unhealthy_jobs_from_disk` that returns `(count, loadable)` and is the single owner of that loop — `CronService.count_enabled_from_disk` calls it too and keeps only the count, so the probe cannot drift from what the scheduler considers enabled, and neither needs a running gateway. Deliberately NOT `list_jobs`: that re-arms the asyncio timer, which from a reader thread with no running loop raises AND cancels the live timer first, stopping every scheduled job. A missing store is a genuine `0` and no fault (a fresh install has no crons). A store that is present but unparseable yields a gap **and increments `probe.failures{probe="crons"}`** — `_read_job_records` calls that case a fault, and a silent gap would be indistinguishable from a host that stopped exporting, which is the confusion the counter exists to resolve. |
| `kirocrew.inventory.monitor_loops.active` | gauge | — | Same module; `autonudge.get_instance()` then a materialized `list(...)` snapshot of the loop registry counting `active`. The registry is mutated only under an `asyncio.Lock` on the event loop, which gives a reader thread no protection and cannot be acquired from it; the snapshot is safe anyway because each dict op is atomic under the GIL and a gauge stale by one loop is fine. `get_instance()` returning None (spawned agent process, unit test, auto-nudge off) yields a gap — a `0` there would be indistinguishable from a running service with none armed. |
| `kirocrew.inventory.skills.installed` | gauge | — | Same module; one module-global `SkillsLoader(install_builtins=False)` (`install_builtins=True` would make a metrics probe perform a content-hashing write sync). Listing is a recursive walk, so it is cached for `_EXPENSIVE_TTL_SECS` (300s) — five collection cycles on the default interval. A catalog still building (`catalog_status() == "building"`, the loader's first walk outran its cold wait and served a partial `[]`) is a gap and is not cached, so the next collection reads the finished count instead of a 0 kept for the TTL. Known limit: a skill change that invalidates the catalog between the probe's listing and its status read can still cache a 0 for the TTL, until the loader can return a listing and its completeness under one lock. With Runtime Fabric on the loader is `inventory_skills_fabric.WalkOnChangeSkillsLoader`, which walks again only after a change: it keeps its list while every folder the last walk could enter, every link and every `SKILL.md` carries the mark (times and inode) it had just before that walk. The files are asked because a skill copied in by hand moves neither the catalog generation nor the index epoch. A change shows as early as with a walk at every reading, a link's target and an edition's replaced root included. So does a skill whose folder could not be listed for a moment: a walk is kept only when it found the very files its marks saw. A folder changed within two seconds before a walk is walked once more, because one step of a file system's clock can hold two changes. Which app hides which skill is read at every reading. The marks are compared on the loader's worker, where a walk runs, so a folder that hangs holds up no reading. A reading that finds no change asks the path resolver nothing, so its child processes stay stopped: the folders an edition names are compared as they resolve, and only the build that follows a change screens them. One combined total, NOT a builtin/user split: builtins are copied onto disk into the same tree, so nothing in the listing distinguishes them and a split would be a guess. |
| `kirocrew.inventory.memory.migrated` | gauge | — | Same module; `memory.migrated` as 0/1. Reports the migration bit rather than a "memory enabled" switch because no such switch exists — the embedding provider is coerced to a real value on load, so memory is structurally always on and an "enabled" gauge could only read 1. The bit flips on the first boot that initialises vector memory, fresh installs included, so 1 is the healthy reading and a **0 on a live install is a fault**: vector memory never initialised, migration aborted before the flip, or the flag write was skipped on an unparseable `config.json`. That is what keeps it from being a rollout metric that goes quiet once a fleet converges. |
| `kirocrew.inventory.knowledge.documents` | gauge | — | Same module; the raw source count. Deliberately NOT a constant 1 under a magnitude-band attribute: the quasi-identifying argument for banding does not hold when the only destination is the operator's own collector describing their own machines, while the band costs a series per band, hides growth inside a band (the drift the gauge exists for), and fixes the boundaries at emit time — a backend can band a raw count at query time and cannot recover a count from a band. Counts the `sources` table, not `items` (an item is one chunk, so counting items would report a chunking artifact as a document count), via a **read-only** `sqlite3` URI guarded on `exists()`: constructing a `KnowledgeStore` would run schema init plus the writer-locked orphan migration and would CREATE the database on an install that never ingested anything. Cached 300s. Absent database yields a gap. |
| `kirocrew.inventory.lessons` | gauge | — | Same module; the raw lesson count of the global (V1) lesson store, same shape and rationale. Private Memory V2 crew-member lessons live only in each member's database and are not counted. Reads through one module-global `LessonStore`, whose own mtime cache makes a repeated read on an unchanged file a single `stat` — reused across ticks because that cache lives on the instance, and left uncached here because a second cache would add only staleness. An absent file is a genuine `0` (an install that never saved a lesson), unlike the knowledge database. |
| `kirocrew.inventory.mcp.servers` | gauge | `class` (`first_party` / `third_party`) | Same module; the roster merged from the agent config and `_load_mcp_json_by_source`, each name folded to its `mcp_utils.mcp_server_alias` form first as the MCP page's `list_servers` does (the rebuild mounts `npm:@playwright/mcp` as `playwright-mcp`, and the two are one server), classified against `mcp_discovery._MANAGED_SERVER_NAMES` — reused rather than restated, since a second name list here would drift silently the first time a managed server is added or renamed. **Server names are read to classify and then discarded: no name ever reaches an attribute.** A roster is user-chosen free-form text, so publishing it would be both a cardinality bomb and a disclosure of what the user has installed. An empty merged roster yields a gap: the loaders fail soft to `{}`, so empty cannot be told apart from an unwritten config, and the managed servers are always present once installed. |
| `kirocrew.inventory.config.toggle` | gauge | `key` (closed enum, `inventory_gauges.CONFIG_TOGGLES`) | Same module; each declared feature switch as 0/1. Config is read ONCE for the whole set, so the gauge costs one fingerprint-cached load per collection instead of one per key. `telemetry.enabled` is deliberately absent — this module only runs inside the consent gate, so it could report nothing but 1. `memory.migrated` is absent because it has its own gauge. A key whose field cannot be resolved is OMITTED rather than reported as 0 (a renamed config field must read as a missing series, never as a switch someone turned off); `test_every_declared_toggle_resolves_against_a_real_config` is what keeps that from being a silent hole. |
| `kirocrew.inventory.members` | gauge | — | Same module; `read_members`, the count of Bots the PERSON created on this install, reduced by `members.count_person_created_crewmates`. It walks the same rows `GET /api/members` builds (a dispatchable name with a resolvable slug) and counts the ones `members.is_person_created_crewmate` accepts, which is the roster's own `dashboard_created` rule (`source == "kirocrew"` AND a member id), so the gauge cannot drift from what the Bots page lists as made by the person. Bot itself (`source == "builtin"`), package-synced and app-made crews, legacy rows and the reserved `default` member are not counted: package-synced rows are the large majority of the raw roster on a busy host and would bury the number. Cost is one fingerprint-cached config load per collection, uncached like the config toggles. No name, slug or member id is published; the count rides in the value. An empty roster is a real 0. A config read that raises, or a half-read config (`_base_unreadable` or `_overlay_unreadable`), records a `members` probe failure and yields no observation: the loader keeps going on a file it cannot parse, so the Bots in that file would otherwise drop out and publish a false decrease. One case it cannot separate: a file that parses with a non-object `agents` value, which the loader reads as empty without marking it degraded, so it reads 0 like an install with no crews. |
| `kirocrew.inventory.voice.provider` | gauge | `kind` (`stt` / `tts`), `provider` (a built-in provider name, `registered` for one an edition registered, else `other`) | Same module, `read_voice_providers`; `1` per kind on the selected dictation provider (`stt.provider`) and reply provider (`voice_reply.provider` as `voice_reply.resolve_configured_provider` resolves it). Labels come from `metrics/voice.py::provider_label`. |
| `kirocrew.inventory.probe.failures` | gauge | `probe` (closed enum, `inventory_gauges.ALL_PROBES`) | Same module; times a probe raised, per probe. **Absent on a healthy install** — it publishes only once something has failed, so a healthy host adds no series, and roster assertions must exempt it (`_HEALTHY_ABSENT` in `test_otlp_wire_e2e.py`). It exists because absence has TWO readings that this family cannot afford to conflate: a missing series can mean the probe broke OR that the host stopped exporting, and distinguishing a drifted host from a dark host is the job these gauges were added to do. A broken probe therefore presents as data — the failure series is present and climbing, which a host that went dark cannot produce. The first failure per probe also logs at WARNING (a default install's journal keeps WARNING and above, so debug would be invisible on exactly the installs that need it); repeats drop to debug so a permanently broken probe cannot emit one WARNING per export interval for the process lifetime. An observable GAUGE whose reading is a process-lifetime total, declared in `inventory_gauges.LIFETIME_TOTAL_METRICS` (see the process CPU/GC rows): as an observable counter it was the last CUMULATIVE series exported, and one is enough to force every consumer into whole-hour stateful aggregation. |

All twenty-one registrations are wired in `provider.py::_build_recorder` (live path
only) and wrapped so a gauge failure can never disable telemetry as a whole. The
two families register in SEPARATE `try` blocks — they read entirely different
subsystems, and the process gauges must not go dark because, say, the skills tree
is unreadable. Each reader callback is individually guarded — a failing probe
yields a gap for that cycle, never an exporter error.

Because the inventory probes read subsystems rather than process counters, cost is
the binding constraint: a callback runs once per export interval **per reader**, so
an install with an OTLP destination configured enters them on two ticker threads
concurrently. Every probe is O(1) in-memory, a single small file parse, or
explicitly TTL-cached (`_ttl_cached`, whose produce call runs OUTSIDE its lock so a
second reader misses the cache rather than blocking on the first). A `None`
reading is cached like any other answer, so an install that can never answer does
not re-pay an expensive failing probe every cycle.

Scope of the `kirocrew.inventory.*` family: an operator's own collector sees only
the machines that operator configured, so an aggregate there describes one
operator's fleet. The same gauges are also in `PRODUCT_METRICS`, so the built-in
`kiro-telemetry` destination exports them from every install that records (see
"External OTLP egress" above); that stream, not an operator's collector, is the
one that answers product-wide questions. The anonymous install count still comes
from the beacon (see "Why it is NOT part of the OTEL trunk" below).

**One publisher per install (`mark_install_reporter`).** `_build_recorder` runs in
every process that touches telemetry, and an install runs several at once — the
gateway, `gatewayd`, spawned agents and apps (which is why the local exporter
shards per PID). That is correct for process-scoped instruments and WRONG for
install-scoped ones: each process would publish the same "this install has 14
crons" under its own resource, so an aggregate over installs counts one install
once per running process, and the bucketed gauges (whose shape is "publish 1, sum
by bucket") would make one install look like N. Deduplicating downstream would
work off the resource's install-scoped `service.instance.id`, but only as
query-time discipline every consumer has to remember (see below, where that trade
is what keeps this mechanism). So exactly one process publishes: the gateway
calls `inventory_gauges.mark_install_reporter()` during startup, and every callback
checks it at COLLECT time (not at registration), so it does not matter whether a
recorder was built before or after the claim. A process that never claims it
registers the same instruments and publishes nothing. The election is an EXPLICIT
call rather than inferred from, say, `autonudge.get_instance()` being non-None
(true only in the gateway today) — an inference stops holding the moment that
service's startup moves or becomes conditional, and the failure mode is inventory
silently disappearing.

That failure mode applies to the explicit call too, which is why the call SITE is
part of the contract: it sits in `GatewayOrchestrator.run()` at a point no branch
guards (`slack/gateway_runtime/service_boot.py::run`). A feature-flagged host does
the same damage an inference would: a claim made inside `_init_autonudge()`, which
returns early under `KIROCREW_AUTONUDGE=0`, would leave no process publishing
inventory at all. Nothing would report it, either: the callbacks return before
probing, so `probe.failures` stays empty and the whole subsystem reads like a host
that stopped exporting.
`test_reporter_claim_is_unconditional` parses the gateway and asserts the call is
reached from `run()` without passing through a conditional (`try` is allowed —
telemetry must never block boot).

The resource's persisted install-scoped id is the precondition for ever removing
this mechanism, and it is not by itself a replacement. An install CAN be
deduplicated downstream (`max by (install)` over its processes) — but that is
query-time discipline: the exported data would still contain one copy per process,
and a naively written fleet `sum` would read N times the truth. The election makes
the data correct at the point of emit, which no consumer has to remember. So
retiring it is a deliberate trade (fewer moving parts here, a rule every dashboard
must follow there), not something the identity settles on its own.

Scope of the guarantee: it elects one GATEWAY PROCESS, which is one install wherever
the product runs one gateway per data home. Two gateways sharing a data home on
different ports would both claim, because the dashboard's singleton is per port, not
per data home — a pre-existing property of that configuration that duplicates every
install-scoped fact, and one no flag can detect (a second gateway double-counts
whether or not it runs crons). A pod is not this case: it boots with its own
`KIROCREW_HOME` and copies no crons, sessions, or databases, so its inventory belongs
to a different install and publishing it is correct.

### The counters beside `stats.py`, and why they are not the same numbers

`stats.py`'s in-memory singleton already counts adjacent ground: `sessions_created`,
`subagents_spawned` and its tool-approval trio, all consumed by one dashboard
system handler. Those tallies are NOT merged into the counters above, and the
counters are not derived from them. The singleton is a process-local count that
resets on restart and answers "what has this gateway done since it came up"; the
instruments above are time-series carrying attributes, survive a restart, and
answer "what is the rate, broken down by shape". Merging them would mean giving
the singleton attributes and durability it has no consumer for.

The hazard the split creates is that the names are near-identical while the
POPULATIONS differ, so the two numbers can legitimately disagree and be read as a
bug. `kirocrew.approval.decisions` is the sharpest case: it counts gate VERDICTS,
every consultation including the auto-approves and denies that never surface to a
person, whereas the singleton's approval trio accrues on the surface where a human
acted. `kirocrew.subagent.spawned` fires on the confirmed-start funnel after
admission, so it excludes rejected spawns a request-time tally would include.
Each row above therefore states which population its counter measures; a
comparison across the two systems is only meaningful once those definitions are
read.

### Histogram bucket boundaries: per instrument, not shared

Boundaries live in two metric-name → boundaries maps in
`metrics/provider.py` — `_HISTOGRAM_BUCKETS_MS` for millisecond instruments and
`_HISTOGRAM_BUCKETS_BY_UNIT` for everything else — merged by
`histogram_bounds()`, from which one `View(instrument_name=…)` is built per
instrument. Ten families, each sized to its instrument's measured range:

| Family | Range | Unit | Instruments |
|---|---|---|---|
| `_FAST_BUCKETS_MS` | 0.5ms – 60s | ms | `gateway.request`, `db.query`, `mcp.backend.acquire`, `skill.lazy_load`, `context.section`, `telegram.api`, `embed.queue_wait`, `embed.inference`, `loop.lag_ms`, `mcp_gateway.liveness.escalated_latency_ms`, `decisions.latency` |
| `_STARTUP_BUCKETS_MS` | 1ms – 60s | ms | `session.startup`, `chat.first_token`, `mcp.lazy_load`, `gateway.boot` |
| `_TURN_BUCKETS_MS` | 1s – 1h | ms | `turn.duration`, `turn.completed.duration` |
| `_WATCHDOG_IDLE_BUCKETS_MS` | 1s – 4h | ms | `watchdog.idle` |
| `_TOOL_CALL_BUCKETS_MS` | 0.5ms – 1h | ms | `tool.call.duration` |
| `_SESSION_BUCKETS_MS` | 1s – 7d | ms | `session.duration` |
| `_CREDIT_BUCKETS` | 0.025 – 2500 | credit | `turn.credits` |
| `_USD_BUCKETS` | 0.001 – 100 | usd | `turn.cost_usd` |
| `_RSS_BUCKETS_BYTES` | 32MiB – 16GiB | By | `process.memory.rss_sampled` |
| `_CPU_RATIO_BUCKETS` | 0.001 – 1.25 | 1 | `process.cpu.utilization` |

`_TOOL_CALL_BUCKETS_MS` spans a sub-millisecond builtin read to a multi-minute
build in one instrument, so it keeps both ends: a `_FAST` ceiling would floor
every long shell command into the overflow bucket, and a `_TURN` floor would
collapse the entire builtin population onto boundary one. `_SESSION_BUCKETS_MS`
is the only family measured in hours and days — a speculative session removed
before its first turn lives seconds, while a dashboard tab left open across a
working week is ordinary — so it is densest from a minute to a few hours where
interactive sessions land, keeps sub-minute bounds because the short-lived
teardown paths (`unclaimed`, `destroyed`) are a real population, and carries a
7-day ceiling so a long-lived tab is not floored into overflow.

**Why the unit map is separate.** The dashboard's generic histogram aggregation
reports a statistic under `*_ms` keys unless the emitting module declares a
non-millisecond unit for that instrument, and the frontend formats those keys
with a millisecond suffix, so `_HISTOGRAM_BUCKETS_MS` membership is a claim that
the instrument really is milliseconds. A credit or a dollar amount registered
there would make both the claim and the rendered value wrong. The two billing
instruments are claimed BY NAME by `_aggregate` ahead of the generic branch and
reported inside the `turn` block via `_amount_stats`, under unit-neutral keys
(`p50`, `p90`, `total`, …) each carrying its own `unit` — claimed by name because
the turn block adds a per-model attribution split the generic surface has no
shape for, not for the unit.

The two sampled process histograms have no dedicated block to be claimed into, so
the generic branch handles their unit itself: it reads
`events.NON_MS_HISTOGRAM_UNITS` through `_non_ms_histogram_units()` and routes a
named instrument through `_amount_stats` instead of `stats()`. That mapping lives
with the emitter for the same reason `LIFETIME_TOTAL_METRICS` does — the module
that declares an instrument is the one that knows what its reading means — so no
unit is re-spelled by a reader. `test_provider_bucket_views.py` fails when an
entry in `_HISTOGRAM_BUCKETS_BY_UNIT` is missing from that mapping, which is what
keeps a new non-ms histogram from silently reaching the `*_ms` surface.
`_amount_stats` also rounds to six decimals rather than one, because a sub-cent
per-turn cost rounds to `0.0` at the duration family's precision.

Each amount also carries `by_model`: the same total split by the emitted `model`
attribute, as `{model, count, total, mean}` rows sorted by total descending. Without
it the attribute would be recorded by the emitters and then discarded at the one
place that reports the amount, leaving "which model spent this" unanswerable from
the API. Percentiles are deliberately NOT repeated per model — that would add a
bucket array per row to answer a distribution question nobody asks of a single
model — and the split is **never truncated**, the same rule (and reason) as the
`cost_breakdown.by_model` block below. A turn whose `model` was empty is counted
under `unknown` rather than dropped, so the rows always sum to the pooled `total`
beside them.

**How the completeness guard finds instruments.** An instrument missing from both
maps silently inherits OTEL's default 0–10000 boundaries.
`test/metrics/test_provider_bucket_views.py` does not rely on a `.duration`
name suffix alone, which is a convention rather than a property: a name scan
would miss `kirocrew.embed.queue_wait` / `kirocrew.embed.inference` (millisecond
histograms without the suffix) and by construction any non-duration one. Beside
the name scan, the guard walks the source by AST for `histogram(...)` calls,
reading each instrument's name and its `unit=` keyword, and a third scan covers
the sampler-cadence histograms named in `metrics/events.py` (loop lag, queue
depth, recovery duration). It asserts: every emitted histogram is registered in exactly
one map, every registered entry has an emit site, the ms map holds only
`unit="ms"` instruments, the unit map holds none, and no single name is emitted
with two different units.

**Exponential histograms are not usable here yet.** They would remove the
hand-tuned arrays, but the local JSONL shard is serialized with the SDK's
`to_json()`, and an exponential data point carries `scale`/`zero_count`/
`positive` instead of `bucket_counts`/`explicit_bounds`. The dashboard
aggregator classifies a point as a histogram by the presence of `bucket_counts`
and reads percentiles from `explicit_bounds`, so an exponential instrument would
be dropped from the payload entirely — a silent absence, which is worse than a
coarse bucket. Adopting them requires teaching the reader that shape first.

**Why not one shared array.** A single 1ms–60s array serving every histogram
through a catch-all `View(instrument_type=Histogram)` has a ceiling sized for
session startup, so a `kirocrew.turn.duration` sample (227589ms — an agent turn is a whole agent loop including tool
round-trips and any wait on an interactive approval) lands in the `+Inf`
overflow bucket. Since `_pct_from_buckets` can only report an overflow bucket's
LOWER bound, the aggregator returns `p50 == p90`: both `60000`, or both the
group's smallest sample once clipped into its exact `min`/`max` — an artifact
presented as a real latency, while `mean`/`max` (exact, from `sum`/`max`) stay
correct beside it. `p50 == p90` at or past the last bound is its signature. Instruments in
this system span six orders of magnitude (sub-ms pooled acquires to multi-minute
agent turns), so one array must sacrifice either fast-end resolution or slow-end
truth.

**Why there is no catch-all fallback.** The OTEL SDK applies EVERY matching
View, not the first. A per-instrument View plus a catch-all therefore publishes
the same metric name twice with different bounds. The SDK offers no negation in
View matching, so the catch-all had to be removed rather than narrowed.

**Boundary generations never merge.** Bounds are baked into each data point at
record time, so any boundary change makes the 14-day scan window straddle two
incompatible generations of one metric. `handlers/telemetry.py::_Hist` therefore
groups data points by their EXACT `explicit_bounds` and reports statistics from a
single group — **the one holding the newest data point**. Selection is by recency,
not volume: majority selection would let a stale generation keep winning while it
out-counted the new one, so right after a boundary change the old bounds would be
reported for up to the whole 14-day window — for `turn.duration` that means
continuing to serve the ceiling-pinned percentiles this grouping exists to remove,
while omitting the new samples. Recency makes the change take effect on the first
post-change sample; the reported population is then small but truthful, and
`count` says so. (`count` remains a tie-break for data points carrying no
`time_unix_nano`.) **Outcome tallies
are grouped too** — accumulated inside `_Hist` rather than alongside it, because
scoping only the buckets and count would leave the outcome breakdown summing
across generations: the page would show N turns beside an outcome bar totalling
more than N, and a `fault_rate` computed over a different population than the
latency next to it. `other_generations` (0 = a clean window; >0 = the window
straddles a boundary change and only the dominant generation is reported) and
`total_count` (samples across EVERY generation) are therefore returned by
`_Hist.stats()` itself, so they travel with every set of numbers they qualify —
the `startup` blocks, the `turn` block, each `other` histogram, and each
per-attribute split.

The dashboard renders the PAIR, not the generation count: it shows
"showing 1,134 of 2,926 samples" beside the affected figure. A generation count
is an internal unit a reader cannot convert into missing data, so "1 older
generation" left a truncated `n=1134` unreconcilable against the `2837 hit`
counter next to it, while the shown/total pair is directly comparable to both.
`other_generations` remains the structural fact (how many incompatible groups the
window holds) and stays in the response for diagnostics.

They are deliberately NOT pasted on by the response builder per block: a
builder that adds the field per block can miss one (the generic `other`
instruments), leaving a card that reports one generation's `n` beside a
full-window counter with nothing saying a generation was dropped. A statistic
and the caveat that makes it readable are one value, not two.

This is load-bearing, not defensive: the historical shared array and
`_TURN_BUCKETS_MS` have the SAME bucket-count length, so a length-only check
would merge them positionally — adding an older-layout sample from the old
`+Inf` bucket into the new `+Inf` bucket and reporting **p90 = 3,600,000ms (one
hour)**, while a 5s sample lands in a 5-minute bucket. Grouping also keeps
`count`/`sum`/`min`/`max` consistent with the percentiles; accumulating those
across generations while only one generation's buckets survived would describe a
mean over one population and percentiles over another.

**Completeness is therefore load-bearing.** With no catch-all, a histogram
missing from the map silently falls back to OTEL's default 10s-ceiling
boundaries — reintroducing the same class of bug. `test/metrics/
test_provider_bucket_views.py` scans the source for `kirocrew.*.duration` metric
names and fails when one has no map entry (and when a map entry has no emitting
call site). It also pins the no-duplicate-streams property and asserts the
227589ms regression sample does not overflow. **When adding a duration
histogram, add it to `_HISTOGRAM_BUCKETS_MS`.**

### Bounded cardinality of `kirocrew.gateway.request.duration` (rec #1)

The per-route latency label `route_template` is **never** the concrete request
path, query, id, or body — it is the aiohttp route TEMPLATE
(`/api/items/{item_id}`), whose `{…}` placeholders are constants baked into the
route table. The bounding is structural: `collect_route_templates(app)` snapshots
the finite set of registered templates once (lazily, on first request, after all
routes — including edition-contributed and post-middleware routes — are present),
and `route_template()` returns a value ONLY if it is a member of that frozen set;
anything else (an unmatched 404 aiohttp `SystemRoute`, or a template not in the
snapshot) collapses to the single sentinel `__unknown__`. Therefore the distinct
`route_template` label values are bounded by `len(known_templates) + 1`, a
constant fixed at capture that cannot grow with traffic. Combined with the fixed
`method` allowlist (≤ 8 values) and the fixed `status_class` domain (6 values),
total series are bounded by `(len(known_templates) + 1) × 8 × 6`. `path` takes
one of four constants and the middleware adds it only when a route marked it, so
it multiplies only the five session-control templates that mark it, each by at
most five: the four values, and no `path` on a request whose mark never reached
the middleware (the request-duration row names the cases). The test
`test/metrics/test_gateway_http_metrics.py::test_bounded_cardinality_under_many_distinct_ids`
proves this against real OTEL data points: 100 distinct ids yield exactly ONE
`route_template` value. **Privacy:** the only request-derived labels are
`method` / `route_template` / `status_class`, plus `path`, a constant naming the
branch a route took — no prompt, content, token, URL path,
query, user id, or secret is ever recorded, and every string label still passes
the recorder's `redact()` guardrail.

## Dashboard handler

`dashboard/handlers/telemetry.py` — `GET /api/telemetry/startup` scans the JSONL
shards (gzip `.jsonl.gz`, plus plain `.jsonl` from older builds) over ONE reporting window shared by every block of the payload. The window
is `?days=N` (rolling, ending now) or `?since=&until=` (a fixed range in epoch
seconds; the panel sends local midnights, so `until` is the midnight after the
last picked day), resolved by `usage.resolve_window`. A request naming no window
(the panel's `Default` choice, where it sits until the reader picks) uses
the default windows: the OTEL and context blocks cover
the last 14 days (`_WINDOW_DAYS`) and the spend block the last 7
(`SPEND_WINDOW_DAYS`); the payload says so with `window_default: true` and
`cost_window_days`. A named window drives every block, and is CLAMPED, never refused: a rolling `days` to at
least one day, the start to
`usage.MAX_WINDOW_DAYS` (90) before now, the end to now rounded up to the minute
(so a range running to "today" keeps one `until` between 5s polls), an inverted
range swapped, and a collapsed one widened to the day before its end. The panel's
custom picker offers start days back to `MAX_WINDOW_DAYS - 1` days before today,
so a picked range holds at most 90 whole dates, all inside the clamp. The
effective window is echoed as `window_days`, `window_start`/`window_end` (UTC
ISO-8601) and `window_rolling`, beside
`metrics_retention_days` (`telemetry.retention_days`, 0 disables age pruning;
`telemetry.max_total_mb` can still drop the oldest shards by size), which
the panel uses to say when OTEL figures cannot reach as far back as the window
and to title those cards with the span they do cover. The turn drill-down
(`/api/usage/turns`) is fetched over the echoed bounds, not the request, so it
lists exactly the turns its row summed.
Shard FILES are picked by their UTC day. With a named window each data point is
then kept only when its own `time_unix_nano` falls inside it (a point with no
timestamp keeps its shard's day); with no window every point in the picked
shards counts. The cache keys on the window, that mode, plus
the shard fingerprint; a
rolling window keys on its length, so the moving start costs no cache miss and
the 30s TTL bounds its drift. Aggregation is offloaded via `asyncio.to_thread`;
it aggregates the startup histogram into p50/p90 split by
cold/warm (`spawned` attr) + outcome + daily series, the turn histogram into a
`turn` block (stats + outcome counts + `fault_rate`), and generically surfaces
every other `kirocrew.*` metric (`other` list) so new emit call-sites appear
without a handler change. Scalar (non-histogram) metrics in `other` are
classified by the SDK's own JSON markers — a Sum's `data` block carries
`aggregation_temporality`/`is_monotonic`, a Gauge's carries neither. DELTA sums
keep summing across cycles/PIDs; CUMULATIVE sums and the lifetime-total gauges
named in `process_gauges.LIFETIME_TOTAL_METRICS` (process CPU/GC, whose newest
sample is a running total rather than a state) buffer
samples per (PID, process-identity, attrs) stream and reduce them time-ordered
after the scan (shard iteration order is not chronological). Routing both shapes
through one structure also keeps a lifetime total continuous across older
shards that recorded the same readings as observable counters. The identity half
of the key is the resource-level `kirocrew.process.start_time` token the
exporter stamps: a changed token for the same PID is a deterministic process
boundary, so a reused PID starts a fresh stream even when the new process's
first snapshot already exceeds the old maximum — the one shape value-based
detection cannot see — while an unchanged token across provider rebuilds
stitches the rebuild segments into one stream. Within an identity-keyed stream
a value below the running maximum is treated as shard garbage (one identity is
one OS process, whose counters are monotonic), never banked as a reset. Only a
STRING token counts as an identity: a corrupt shard carrying any other type
there reads as identity-less rather than minting a stream that mutes the
heuristic. Identity-less streams (legacy shards, or platforms without a
start-time read) reduce under the counter-RESET value heuristic — a snapshot
below the stream's own maximum marks a process boundary and banks the finished
segment, while re-emitted snapshots at/above the maximum are no-ops — so
provider rebuilds stay idempotent and legacy shards keep their exact
totals. Either way the stream's first in-window sample is subtracted as a
baseline so a process older than the window reports only in-window activity,
never its lifetime total (stream total = banked + live segment - baseline; add
across streams). Non-finite
scalars (json's Infinity/NaN literals) are rejected per point via one shared
coercion helper; gauges emit `kind: "gauge"` with `latest` (the newest sample,
never a sum). Gauge samples are keyed per exporting shard PID so
concurrent processes (gateway + MCP daemons) never collapse into one series: a
single-PID window keeps the plain shape, a multi-PID window reports the newest
process's reading as `latest` and a `pid=`-keyed `by_attr` breakdown. Every gauge
is observable, so each export cycle carries all of a process's current readings:
`by_attr` lists only the sets each process reported in its newest cycle of that gauge
(`telemetry_gauge_cycle.newest_cycle`), so a set with no current reading (a
dictation provider switched away from, an MCP gateway class with no backend left
or none it could measure) is not listed beside its replacement, while `latest`
keeps the rule above. Malformed
shard records degrade per-point (a garbage value skips that point, a garbage
timestamp sorts oldest) rather than failing the endpoint. Percentiles are interpolated from bucket counts (made
meaningful by the DELTA temporality + explicit-bucket View), then clipped into the
reported group's exact `min` and `max` when every data point in it carried an
ordered pair and its buckets hold a count (`telemetry_percentile_range.clipped`):
ten turns of 125-140 s in the (120 s, 180 s] bucket read inside the range their
row prints, not a p50 of 150 s, and an estimate already inside that range is
unchanged. The startup `daily` rows read the same `_Hist.stats()` figures. Security: the
user-configurable `telemetry.local_dir` and each shard pass `validate_file_path`
(sensitive-path check) before any read. Cross-process: metrics are emitted by
the ACP/gateway processes, so reading the durable shards is the only correct
path (an in-memory reservoir in the dashboard process would never see them).

**`GET /api/telemetry/collection`** (`api_collection_status`) is the small
companion route behind the recording switch. It reports the effective `enabled`
state, the metrics directory (`metrics_dir`), whether an env var (`env_pinned` /
`env_var`) or a `config.local.json` overlay (`overlay_override`) pins the setting,
and whether an OTLP endpoint is configured (`otlp_configured`). It is deliberately
separate from `/api/telemetry/startup`, which parses every metric shard in the
window to aggregate percentiles — far too much work for a panel that only needs to
know whether a switch is on. `otlp_configured` reports only THAT an endpoint
exists: the endpoint string never leaves `_telemetry_cfg()`, because it can carry
credentials in userinfo or query parameters. It is what lets the panel disable the
enable direction rather than offering a write that comes back 409, while leaving
disable available — which is where an opt-out matters most. Nothing on this route
is an egress control, so unlike the beacon there is no governance ceiling to
report.

**Both routes report the EFFECTIVE state, not the stored config flag.**
`_telemetry_cfg()` resolves consent the way the collector does — `env_pin()` from
`metrics/provider.py` overrides `telemetry.enabled` — so `enabled` on
`/api/telemetry/startup` and `/api/telemetry/collection` cannot read "off" while
metrics are being written, or "on" while nothing is. The pin comes from the
provider rather than a second read of the env var here, because two resolutions are
two things to keep in sync and a control that disagrees with the collector about
what "on" means is worse than no control. `env_pinned` is what lets the panel's
switch disable itself instead of offering a write the collector ignores.

**`other` histogram splits (`_OTHER_SPLIT_ATTRS`).** An `other` histogram also
carries a `splits` map (`"attr=value"` -> the same stats shape) for a NAMED set
of low-cardinality attributes — currently `warm` only. This exists so one side of
a split can be reported alone: the dashboard's cold-spawn figure is
`acquire.splits["warm=false"]`. Splitting on every attribute present was
rejected because `gateway.request.duration` carries method+route, which would
grow one sub-histogram per endpoint and force an arbitrary truncation cap on the
payload; a named boolean keeps the split two entries wide with no cap.

Note that `kirocrew.mcp.lazy_load.*` is NOT the cold-spawn signal even though its
name suggests it. It is emitted only from the legacy pre-`ensure_backend` spawn
path, which modern stubs never take, so it records nothing on a current
deployment (0 data points across 47 shards / 12 days observed) while real cold
spawns are recorded on the acquire histogram under `warm=false`. The instrument
stays because that legacy path can still execute for an old stub; the dashboard
does not read it.

**Startup phase gating.** Only the end-to-end startup point (`phase` absent, as
on the claude path, or `phase=total` from the kiro path) feeds the startup
totals — count, cold/warm split, outcome, daily series, and the bucket
distribution. Per-phase points are aggregated separately into
`startup.phases[]` (`{name, count, p50_ms, p90_ms, …}`). Counting them as
startups multiplies the startup count by the number of phases and sums several
unrelated latency distributions into one set of buckets, which renders as a
spurious multi-modal "distribution".

**Failures are reported as counts, not as success rates.** Both outcome
instruments are fail-closed — `AcpClient.ensure_ready` and
`AcpProvider._start_kiro_runtime` (`providers/acp_runtime_start.py`) each default their outcome to `error`
and overwrite it with `ready` only on the success path, and `_turn_outcome` maps
a real `stop_reason` — so a zero here is a measurement rather than an instrument
that cannot report bad news. What a *rate* over these populations cannot do is
survive rounding: a window of ~1400 startups makes one failed startup 99.93%,
which renders as a flawless `100%`. A rate had no reachable value between
"perfect" and a problem big enough to clear half a percent, and it saturated in
the direction that hides failure. A count has no such ceiling, so the page shows
the absolute number of non-`ready` startups and of non-`ok` turns. Where a rate
is still shown (turn fault rate, which answers a different question — faults per
unit of work), a non-zero value below the rounding threshold renders as `<1%`
and never in the success colour.

Both figures count *everything* outside the success value rather than naming the
failure values. Enumerating them (`error` + `timeout`) would exclude any third
outcome — `auth_required`, and the `unknown` that shards without the attribute
aggregate under — and put the displayed count and the rate beside it on two
different populations.

**`context` block.** The response also carries per-turn context-window
occupancy — `{turns, p50_pct, p90_pct, max_pct, sessions[]}` — sourced from the
per-turn token row store below, NOT from the OTEL shards: occupancy is a
per-session ratio and slot keys are unbounded-cardinality, which must not become
a metric label. `sessions[]` is EVERY session in the window ordered by peak
occupancy (bounded only by a payload backstop of 500), each reporting peak
plus the LATEST turn's identity (agent/model/surface) and absolute
used/window. Rows whose window is missing or zero are skipped rather than
defaulted. The block is `null` when no row carries the fields, and is served
independently of the `telemetry.enabled` switch because those rows are always
written (the panel therefore renders it even with OTEL export off).

**The panel's source.** `website/src/pages/TelemetryPanel.tsx` is the panel:
the window control, the tab choice, the off, empty and error states, and the
OTEL-shard figures (the health strip, the Latency and Startup tabs), which
format through its `fmtMs`. Beside it, `telemetryPanelModel.ts` holds the
payload types, the measured window (`PanelWindowCtx`) and `usePersistedChoice`;
`TelemetryPanelBlocks.tsx` the sortable `DataTable`, `Sums` and `Histogram`;
and `TelemetryPanelConversations.tsx` the Spend and Context tabs with the
formatters and colour thresholds only they read. Every other module imports
the panel, never an owner.

## Per-turn token usage row store

Separate from the OTEL histogram sink above (`~/.kiro/crew/metrics/`, DELTA
histograms for trends/alerting), the gateway also keeps a **per-turn row store**
for cost and context analytics: one JSON object per model-spending turn appended
to `<data home>/usage/tokens/YYYY-MM-DD.jsonl` (shards partitioned by the day in
the configured `timezone`, else the process's own zone: `usage_rows.usage_zone`,
which every usage reader cuts its days with, the CLI's `kirocrew usage` included).
A shard keeps the name the zone in force gave it when it was written, so a window's
shard choice reaches two days past each end (Wrapped's year does too), and the
readers keep only the rows whose own time is inside it. It is always on (not gated by `telemetry.enabled`) and never
egresses the host. Written by `dashboard/handlers/usage.py::persist_token_record`
(sync) / `persist_token_record_async` (the chat hot path — builds the record
on-loop, offloads the append via `asyncio.to_thread`); both are best-effort
(exceptions swallowed, no fsync). `stream_and_collect` returns only text, so a
turn run through it gets its row from its caller. A caller with no writer of its
own wraps the stream in `usage.py::turn_usage_row` (an app's agent turn and
one-shot, the crewmate lessons draft, the judge's own-session call and the memory
provider bench that reuses it, a sub-agent report injected into its parent's
session, the workflow authoring turn, a task run's lesson extraction): it reads
the turn's billing back off the provider and builds one row as the block exits,
on a return or an `Exception` (marked `delivered: false`), never on a cancel. A
non-`bg:` caller also marks the row with whether its caller got reply text (the
text it returns), so a caller that got none is `delivered: false`. The row's file
append runs on a held task the block's exit does not wait for. That read consumes
the total `stream_and_collect` published, so the block's `TurnUsageRead` holds it
for a later reader of the same turn (the sub-agent report's interaction event).
Aggregated for the dashboard by
`_parse_token_history` (30-day window, shard-fingerprint + 120s-TTL cache).
The Wrapped year totals (`usage_wrapped.year_totals`) read each shard once:
its rows are summed into fixed 15-minute UTC buckets, kept in memory under the
shard's (size, mtime_ns), and past days' buckets are kept in
`<data home>/usage/wrapped-YYYY.json` (`CACHE_VERSION` in the file; a
different version is a miss), so a restarted gateway reads only the shards that
changed. A bucket keeps only the rows' own fields (slot, agent, model, provider,
a `bg:` surface), so nothing on disk depends on the local zone, the model
aliases or the channel rules: each ask folds the buckets into local days and
weeks and derives model names and channels then. Slot classes are also kept in
`<data home>/usage/wrapped-classes.json` for the release that wrote them. The
dashboard asks for the totals only while the
Wrapped banner shows or Wrapped is open.

Each row (`_build_token_record`) carries:

| field | type | meaning |
|-------|------|---------|
| `_type` | str | always `"tokens"` (record discriminator) |
| `ts` | str | ISO-8601 local timestamp of the turn |
| `slot` | str | chat slot / session key |
| `provider` | str | LLM backend (`acp` / `claude_code` / `bedrock` / …), `""` if unknown |
| `model` | str | resolved model id for the turn; `"auto"` when the completed turn only exposes the Auto request, or the backend reported `auto` as the resolved id (a session on the default model, whose `_model` stays `""`); `""` if no model source is available. A billed row persisted with a blank model logs a WARNING (`_warn_unattributed_billing`) so the path that lost the model can be found; the provider-wrapper walk that resolves it is bounded at `wrapper_chain.WRAPPER_CHAIN_MAX_NODES` (64) |
| `input` / `output` | int | prompt / completion tokens (structurally `0` on the ACP backend — kiro-cli bills credits only) |
| `cache_create` / `cache_read` | int | cache-write / cache-read tokens |
| `cost` | float | provider-reported USD cost (`0.0` on ACP) |
| `credits` | float | kiro-cli per-turn credit spend (float-coerced) |
| `turns` | int | model calls the turn made (`TurnUsage.num_turns`); on kiro-cli counted from its per-call `_kiro.dev/metadata` frames (see acp-client "Per-call context readings"), `0` when the provider reports none |
| `duration_ms` | int | provider-reported turn duration (`0` on ACP) |
| `surface` | str | canonical dispatch/session source. Dashboard-backed turns derive the source from the effective session key through `telemetry_channel_of` (so linked Slack/Telegram sessions retain their transport); Task Runner writes `taskrunner`; other writers use their dispatch origin (`cron`, `subagent`, `monitor`, `heartbeat`, `webhook`, `workflow`, …); a background helper call writes `bg:<task>`. `""` if unset |
| `agent` | str | agent id resolved for the turn; `""` if unset |
| `context_used` | int | context-window tokens occupied after the turn (int-coerced) |
| `context_window` | int | served context-window size in tokens (int-coerced) |
| `context_sum` | int | the context-window occupancy after each of the turn's model calls, added up (`TurnUsage.context_sum_tokens`): the volume of context the turn's calls carried, cached or not. Measured per call on kiro-cli; `0` when the window is unknown or the provider reports no per-call reading. Not a billed token count |
| `stop_reason` | str | the turn's terminal stop reason read off the EVENT_COMPLETE event, or a synthetic reason on a dashboard turn that ended without one (`_persist_abnormal_turn_usage`: the caller's reason, else `cancelled`); `""` when the producer has none, e.g. a bare `TurnUsage` from `provider_last_turn_usage`. Free-form is fine HERE (the row store has no cardinality limit, unlike OTel attrs) — this is where per-agent stall analysis happens: joining `stop_reason` (`error: tool stall` / `stale_recover`) against the row's `agent` field attributes watchdog outcomes to free-form agent names retroactively |
| `delivered` | bool | whether the turn streamed any reply text (`_saw_text_chunk` at EVENT_COMPLETE), so a billed tool-only turn reads apart from one that answered. A backend control notice streamed as text (the claude adapter's `Compacting...`) counts as text; a quiet end on a terminal directive records `false`. Written by the dashboard's two write sites: the complete path (`turn_stats._on_complete`) and the abnormal-end seam (`_persist_abnormal_turn_usage`, from the same `_saw_text_chunk`), and by `turn_usage_row`: `false` on any of its rows whose turn raised and, on a return, whether a non-`bg:` caller's own caller got reply text. Every other writer leaves the key off, which means unknown, not undelivered |
| `transcript` | str | the key of the transcript the dashboard tab writes to (`slot_history_key(slot)`). A tab linked to another session (a task review, a workflow, a cron run) writes under a key its slot name cannot reach, and the row is the one record that outlives the tab, so this is how the Telemetry card finds a closed tab's transcript. Written by the dashboard's two write sites (the complete path and the abnormal-end seam); every other writer leaves the key off, and rows written before the field have none |
| `harness` | str | the effective harness of the session the turn ran on, in the `kirocrew.harness` vocabulary (`metrics.harness.harness_of(model_source)`, the same value that labels the turn samples): `kiro`, `kas`, `codex`, …, or `claude_code` on the Claude Code seam. It is what tells a Codex turn from a kiro-cli one, since both record `provider: acp`; Session Activity counts sessions by it (`usage_store._SHARD_COUNTED_HARNESSES`). Written by every writer that passes `model_source`; a writer that passes none, an unresolved harness (`unknown`), and rows written before the field leave the key off |
| `acp_session_id` | str | the ACP session the turn ran in (`crew_log.emit_state.session_id_of(model_source)`): one per conversation, where a cron job, a heartbeat or a channel thread reuses one `slot` for every run. Session Activity keys a row-counted session by it first (`usage_sessions._shard_sessions`). Written by every writer that passes `model_source`; a provider with no session yet, a writer that passes none, and rows written before the field leave the key off |
| `tool_calls` | int | how many tool calls the turn ran (`usage.read_tool_calls(model_source)`: the length of the provider's per-turn `last_prompt_stats.tool_calls`, which `AcpClient` fills and, on a shared runtime, `AcpSessionHandle`; the handle counts each call the session's own `tool_call` frames open once, so a frame repeating an id the turn counted, a native child's call, an ownerless fan-out copy and a sub-agent spawn the chat shows as the child's card add none). Session Activity adds it up per row-counted session, so a KAS session keeps its tool calls once the engine deletes its record. Written by every writer that passes `model_source`; a provider with no per-turn stats, a writer that passes none, and rows written before the field leave the key off |
| `reasoning_effort` | str | the reasoning effort the turn's caller asked its session for, under the name the chat slot and the sub-agent run record keep it. A dashboard chat turn writes the level its allocation carried at admission (`turn_stats._turn_effort`), so a level picked while the reply streams, which the session takes at the next turn, is on the next turn's row; a sub-agent run writes its per-spawn level when it is one the gateway knows (`get_reasoning_effort_values`). It is what was asked: a level a model does not offer is not what ran, and a level that comes from configuration alone (a crew's own, the `agent.role_efforts` pin, a workspace default) is not on the row. Every other writer, a turn that named no level, and rows written before the field leave the key off. Read by `kirocrew usage --by effort` (`usage_series._row_from`), which groups a row by it only when it has a level's shape (`chat_persistence._SAFE_EFFORT_RE`); any other value is unattributed |
| `task_kind` | str | the kind of work a sub-agent's spawn named (`spawn_run` `task_kind`), written by the sub-agent usage row only when it is on the closed list `config.sections.TASK_KINDS`. Every other writer, a spawn that named no kind, and rows written before the field leave the key off. Read by `kirocrew usage models --by-kind` (`usage_model_outcomes._kind_of`), which reads any other value as blank |
| `routed_tier` | str | the difficulty tier `model.route` put a sub-agent's start in (`SubagentInfo.routed_tier`, set once per run while `decisions.model_route_derive` is on), written by the sub-agent usage row only when it is one of `decisions.points.model_route.TIERS`. A start that was not routed, every other writer, and rows written before the field leave the key off. Read by `kirocrew usage models --by-tier` (`usage_model_outcomes.model_outcomes`), which reads any other value as blank |

The `surface` / `agent` / `context_used` / `context_window` / `context_sum` fields and
`stop_reason` are all **additive** — every field defaults (`""` / `0`) so existing
callers stay valid and shards predating a field (which lack its key) remain
parseable; readers must tolerate their absence.

The row carries no injection breakdown. `context_trace`, the one reader of
`ctx_blocks` and `phase`, is served from the crew log's `usage` projection; the same composition is recorded by `crew_log.emit
.on_context_composed` as `context/composed`, with the same block labels and the same
`phase`. Shards written earlier still carry both keys and stay parseable — nothing
reads them.
`context_used` / `context_window`
are read from the provider at the persist call site via
`usage.read_context_tokens(source)`, which calls the provider's public
`context_used_tokens()` / `context_window_tokens()` accessors
(`providers/base.py`, implemented for ACP in `providers/acp.py` +
`acp/session_provider.py`) behind `getattr` guards and returns `(0, 0)` on any
missing accessor or exception — so non-ACP providers and test doubles record
zeros and the analytics helper never breaks the turn it measures. `surface`
lets channel-backed turns and background dispatch surfaces (cron/subagent/
monitor/heartbeat/webhook/taskrunner/workflow) retain their canonical source;
`context_occupancy` normalizes the historical `task_runner` spelling to
`taskrunner` when rows are read. Zero-token surfaces (cron `script=`/`command=`
modes, heartbeat maintenance ticks) never call a model and must not write a row.

**The Bot's Usage reader.** The Usage card on the Profile tab's spend page
(`dashboard/handlers/member_usage.py`, `GET /api/members/{slug}/usage`) reads the
shards of its period (`usage_store._shards_in_window`, `bounded_records`, bad lines
skipped) and sums `credits`, `cost`, `turns`, `input` and `output` over the rows whose
`slot` is the Bot's thread slot, one of its bound worker sessions or a run key
(`cron:<id>`, `cron:<id>:…`) of a scheduled job bound to the Bot's `member_id`, or
whose `transcript` is such a run key (a reply typed in a tab linked to the job; rows
before 2026-11-13 carry no `transcript`), each row once, stamped inside
the period and at or after the thread binding's `created_ts`; it decides each figure
with `usage_series._report_cell`'s not-reported rule (crew-mode, Usage). It also
returns `last_used`, the newest counted row's time, chosen by the epoch `_parse_row_ts`
parses (never by comparing `ts` strings, whose offset changes at a DST change) and
written as UTC, `null` when no row counts, and `models`, the same rows' `credits` and
`cost` summed per `model_registry.canonicalize_for_provider(model, provider)` id (a
blank model one `""` entry), each pair decided by the same rule (crew-mode, Usage).

**Per-turn injection breakdown (`context/composed`).** Recorded in the crew log
rather than on this row (see above). Its `sources` are
produced by `context_blocks.split_blocks(prompt, user_chars=…)`, which attributes
the FINAL assembled prompt to the blocks that produced it by matching the bracket
markers the assembly emits (`[CRITICAL RULES`, `[Memory`, `[Skills:]`,
`[USER PROFILE]`, `[UI LANGUAGE]`, `[RESPONSE PREFERENCES`, `[CURRENT USER REQUEST`,
`[REPLY FORMAT RULES]`, …) rather than counting at each of the ~30 append sites.
Reading the OUTPUT means the attribution cannot drift from what was actually
sent. `_MARKERS` is deliberately kept in sync with EVERY opener the assembly can
emit — including the identity/session banners (`[USER PROFILE]`, `[UI LANGUAGE]`,
`[CHANNEL]`, `[INCOGNITO SESSION]`, `[TEMPORARY SESSION]`, the cancelled-turn
preamble), generated request-prefix openers assembled inside `build_message`
before the current request (`[THEME PERSONA]`, triggered `[Skill: …]` bodies,
and `[REPLY FORMAT RULES]`), and openers prepended AFTER `build_message` returns
(the re-injected `[Previous chat history for this tab …]`, `[Hook context]` — in
both emitted spellings, with and without the colon — and the `[System: …]`
regenerate line): a marker absent from `_MARKERS` does NOT surface as its own
bucket, it
folds into the PRECEDING recognised block and mislabels those bytes, so the set
must stay complete. The line-start openers are found in one pass of one pattern
built from `_MARKERS`, and the request header in a second, so no two markers may
match at one position (`test_every_opener_matches_exactly_one_marker`).

**Budget cuts beside the breakdown (`context/composed.omitted`).** Block sizes say how
big each block was, not whether a budget dropped anything to reach that size, and the
omission notice inside the prompt is read by the model alone. Each budget decision
that writes such a notice also calls `context_omissions.record` with the numbers the
notice states: the lesson rule and findings tiers (`render_lesson_tier`, and
`render_withheld_tier` for findings withheld as off-topic), the `pref.*` preference
facts, the preferences file past the protected-content ceiling, the background
admission pool (`admit_background`), a member briefing at its character cap, and folder
steering (a collection ceiling records that the section is incomplete; the section's
character cap and the member essentials envelope record the documents not loaded
whole). `_turn_build_prompt` (`chat_turn/prompt_assembly.py`) opens `context_omissions.collect()`
around `build_message`, and `_turn_dispatch_gates` writes the collected record as `omitted` on
that turn's `context/composed`. The collector is a `ContextVar`, so two sessions composing against
one store never see each other's numbers, and the composer's worker thread inherits it through
`copy_context`. Outside a collection `record` is a no-op. The record is bounded by
construction: `record` admits one entry per kind in `context_omissions.KINDS`, each a
reason from `REASONS` and at most four integers or the closed set of background
section names, which is exactly what the entry declares; the crew log refuses an
undeclared member, and that refusal would also lose the block sizes. Omitted text,
keys and rules are never recorded.

**Which lessons a turn carried (`usage/injections/`).** The lesson tiers are ranked
against the request, trimmed to a budget and filtered by topic, so the set a turn
received cannot be rebuilt from the store afterwards. `render_lesson_tier` (and
`render_withheld_tier`) also calls `injection_receipts.record` with the memory keys of
the rows it KEPT and the omitted count; `_turn_build_prompt` opens
`injection_receipts.collect()` beside `context_omissions.collect()`, and
`_turn_dispatch_gates`, right after `context/composed`, appends one JSON line to
`<data home>/usage/injections/YYYY-MM-DD.jsonl` (local day, owner-only): `ts`,
`session_key`, `turn_index` (the crew log ordinal), `user_msg_id` (the `meta.mid` of the row that opened the turn, frozen on entry;
empty on a synthetic turn), `model`, `agent`, `surface`, `phase`,
`memory_store`, `lessons`, `lessons_omitted`, `findings`, `findings_omitted`, and
`turn_lessons`: the keys `turn_lessons_block` adds to a message, a first message included, under
`memory.inject_lessons_per_turn` `enforce`. Under `shadow` that list stays empty
and the line carries an `inject_lessons_per_turn` stage field instead (`mode`,
`policy`, `would_add`, `would_drop`, `chars`, and `lessons`: each would-add key with
its `tier`, `source` and `created_at`; `policy` 2), on every turn it checks, first messages included, while the stage
caps allow; a line whose stage fields the caps all removed and that carries nothing
else is not written. Under `memory.lesson_topic_index` `shadow` a `session_start` line whose rule block left rules out carries a `lesson_topic_index` stage field (`mode`, `policy`, empty `would_add` / `would_drop`, `chars`: what `enforce` would add, and `topics`: up to 64 of `{id, count, members}`, `members` being 6-hex SHA-256 tags of the rule keys, at most 1,500 in all); its day counter counts the indexed rules as `would_add`, by store too. Its `stage-log.json` day counter also counts lines and
would-add keys by memory store (`stores`), past the caps. Only an admitted turn whose composition rendered a
lesson block writes a line, so a per-turn build that added none writes nothing: the
model still holds what the session's earlier lines recorded. Incognito and temporary sessions write nothing. The write runs on a worker
thread (no suspension point in the gate) and never fails the turn. Legacy JSONL lesson
rows have no key: a kept one is not named, and a cut one still counts in `*_omitted`. Lesson
text is never written. Purpose: scoring which lessons change behaviour.

A build that served lessons no line will name stamps its store instead, in
`<data home>/usage/injections/unreceipted/<store>` (one owner-only file per store holding a UTC
instant, replaced atomically so processes never drop each other's stamp; `default` for the
default store, a hashed name for a store whose name is not a plain file name; no lesson, no
session): `ContextBuilder.build_message`
opens a probe collection when none surrounds it (`injection_receipts.open_probe`; a
channel, cron, heartbeat, hook or CLI build) and, before it returns, calls
`note_served_without_receipt` with the resolved store, which stamps when the probe,
or a collection opened with `collect(recorded=False)` (an incognito or temporary
dashboard chat), recorded a `lessons`, `findings` or `turn_lessons` id; an incognito
`memory_recall` that delivered ids stamps too, and so does an agent's own `memory_recall`
answered with status 200 in any mode other than `auto` (`open` and every
`memory_recall_tools.MODES` mode, stamped once at the route's mode dispatch by
`memory_member._stamp_mode_recall`, since those modes write no outcome line); so does an
agent's own `learn_list` page (`GET /api/lessons` with internal auth and a session key) that
lists a keyed lesson, stamped by `cron_lessons._stamp_agent_page` after the page is built,
since a page writes no line; and so does a pinned memory send that carries a lesson whole
(`pinned_memory._send`, after a compaction or mid-turn), since the ranked block a receipt
names leaves that lesson out; and so does a lesson trigger's notice once it is delivered
(`memory.lesson_triggers: enforce`, stamped by `pre_tool_gate._stamp_trigger_notice`
after the steer went out), since a steer writes no line. The prompt build, a
`memory_recall` result, a `learn_list` page, a pinned memory send and a trigger's notice
each reach a model with a lesson. A stamp is written only while
`memory.dream` is `propose`, at most once per store every 600 s per process
(`UNRECEIPTED_EVERY_SECS`; a build while Dreaming is off does not use up that window), and never fails the build; the built prompt is the same
either way. Dreaming's `retire_unused` reads it (`unreceipted_at`).

A memory stage running under `shadow` or `enforce` adds one more field, named by
its kind in `injection_receipts.STAGE_KINDS` (today `rule_authority_order` and
`lesson_fold`): `{mode, policy, would_add, would_drop}`, ids
only; `lesson_fold` adds `pairs`, a list of `[leader, folded]` ids. A composition
that rendered no lesson tier but recorded a stage still writes a line, its lesson
lists empty. `relevance_rule` writes no field. A line with no stage record keeps
the bytes above exactly. Stage fields are capped with the kind-routing constants in
`<data home>/usage/injections/stage-log.json`: a per-UTC-day counter by kind and mode
(`lines`, `would_add`, `would_drop`), pruned past `COUNTER_DAYS_KEPT` days, counts
every field; the field itself is written on at most `SAMPLES_PER_DAY` lines a day,
`SAMPLES_TOTAL` lines and `SAMPLE_BYTES_CAP` bytes in all, and only for
`SHADOW_SAMPLE_WINDOW_SECS` after the stage first wrote one. A new policy version
restarts the window and the sample budget. Past a cap, or when the log cannot be
read or replaced, the line is written without the field; the second case logs one
warning naming the fields dropped. A shard append that fails logs one warning naming
the line's `phase` (`receipt` when it has none).

A stage field may also carry `control`: up to 20 ids of the block the stage keeps
(`lessons` for `rule_authority_order` and `lesson_fold`), picked when the first 4 bytes of SHA-256 over the session tag and
key, read as an integer and taken modulo 100, are below `CONTROL_PERCENT` (10) (`memory_shadow_trace.control_keys`), so every render
of one session picks the same rows. While any stage flag the shadow report lists
(`memory_shadow_report.STAGES`; not `kind_routing`, `lesson_fold`,
`rule_authority_order` or `relevance_rule`, which have no shadow mode) is on, two outcome
lines join the shards (`injection_receipts.OUTCOME_KINDS`): `phase: "recall"` with
the memory keys a tool `memory_recall` delivered (the lessons its lesson block
rendered, named through a private collection, then its facts), and `phase:
"learn_add"` with the stored lessons within cosine 0.85 of a person's `learn_add`
(read before the write). Each is `{ts, sk, phase, memory_store, <phase>: {mode:
"trace", policy, ids}}`, at most 20 ids, `policy` the trace version
(`TRACE_VERSION`, 2 since a recall line names its rank); a `recall` field also
carries `lessons`, how many leading ids are the lesson block, the rest its facts, `sk` the first 12 hex characters of
SHA-256 over the session key; never the query, the rule or the session key. They
take the stage-field per-day, total and byte caps, each kind its own budget,
counted over a rolling 14 days rather than a window that closes, so a stage turned
on later still sees outcomes; a capped outcome line is not written, and neither is one
the stage log cannot bound. A config load that could not read `config.json`,
`config.local.json` or the `memory` section whole (that read's own flags, not the
process-lifetime `degraded_sections`), and whose readable flags are all off, logs one
INFO line that no receipt was recorded. Incognito and temporary sessions write none.

**Current-request recency boundary.** Injected blocks are not the only proof that a
turn is contextual. A keyed warm provider session (`is_new_session=False`) carries
native conversation history even when this turn emits no Kiro Crew context block,
and a cold `session/load` resume carries restored native history when
`resumed=True`. Both paths mint `[REPLY FORMAT RULES]` (when interactive) and the
`[CURRENT USER REQUEST …]` header before the current turn so the user's text owns
EOF. Only a standalone call with no session key, no restored/native history, and
no injected blocks preserves the legacy raw-user-text-first shape with guidance
trailing; it has no older provider topic from which to regress.

A block owns the span from its opener up to **the earlier of** the next opener and
its OWN closer (`_CLOSERS`, keyed by the same labels — only the closers the
assembly actually emits are listed, so extending it is a data change rather than a
scanner edit). **A label with an opener in `_MARKERS` but no `_CLOSERS` entry keeps
the absorbing behaviour this table exists to remove**, so the two are kept in step
by grepping the assembly for `[End ` / `[END ` rather than by adding a closer only
when one is noticed. One opener can have MORE than one closer spelling — a hook
context is closed `[End of hook context]` by `context_assembly/turn_message.py` and `[End hook context]`
by `dashboard/chat_turn/turn_dispatch_gates.py` — and an entry covering one spelling silently leaves the other
block absorbing what follows it, so such a label carries an alternation rather than
whichever spelling was found first. The closer taken is the LAST match before the next opener, not the
first: a block's content can quote its own closer — a custom agent prompt that
documents the envelope it is injected into embeds `[END AGENT SYSTEM PROMPT]`
verbatim — and first-match would end the block at that quotation and book the rest
of its real body as `unclassified`. Last-match is right by construction, because
nothing of the block follows its real closer, so any earlier occurrence in range is
content. The closer search is bounded by the next opener, which is what
keeps a WRAPPER correct: `[SESSION CONTEXT` closes long after the memory family
opens inside it, never finds its own closer in range, and ends where it always did
— unbounded, it would swallow every block nested within. The blank line a block
emits right after its closer stays with that block, so a closed block does not
leave a two-character crumb behind it. Escaping matters in one place worth naming:
`[End of skill]` is a PREFIX of `[End of skills]`, so an unanchored closer would
let one loaded skill claim the whole skills index that follows it.
Characters that fall between a block's closer and the next opener therefore
surface as `unclassified`, as do leading bytes before the first marker. Without
closer awareness a span would run all the way to the next opener, which turns *unattributed* bytes into
*MIS-attributed* ones with no way for a reader to tell a genuinely large block from
a small one that had absorbed its neighbours. The trigger is ordinary rather than
exotic — the blocks between two openers are conditional (workspace identity and the
docs pointer are skipped for a custom agent, the memory family for a session sealed
from the user's memory), so their absence is exactly what lets an earlier block
absorb everything downstream of it. Measured on one real session, a ~470-character
`[USER PROFILE]` block was reported as 8,116.
The returned sizes sum EXACTLY to `len(prompt)` (closure); the user's
own text is carved into the `your_message` label using the exact `(start, end)`
span that `build_message` reports through its `user_span_out` out-parameter. That
span is authoritative because `build_message` is the only code that sees every
transform applied to the turn: a `HOOK_MODIFY` transform hook can REWRITE it
wholesale, marker neutralization rewrites forgeable boundary markers (changing the
length of anything ahead of the user's text), and the return path folds
`_MULTIBYTE_TABLE` punctuation over the whole message (`—` → `--`, `…` → `...`).
A caller measuring the pre-transform message cannot know the post-transform
offsets, so it passes the bounds of the user's text *within the text it hands
over* and `build_message` maps them forward. When a transform hook has replaced
the turn, the caller's bounds describe text that no longer exists, so the hook's
output is attributed to `your_message` in full — it IS the user's turn at that
point. Steps that PREPEND to the finished prompt after `build_message` returns
(the incognito/temporary notice, re-injected history, hook context, the
regenerate system line) slide that span, so the caller re-derives it once from the
length delta and **verifies the shifted slice still holds the same text**; if it
does not, the span is dropped and the reconstruction below is used rather than
persisting a wrong attribution. The legacy `user_chars` / `user_offset` reconstruction stays as the
fallback for callers that do not assemble through `build_message`.
Sizes are **characters, not tokens** — characters are exact, free
and tokenizer-independent, whereas the only tokenizer available here is OpenAI's
BPE, which would add a systematic unknown error against a Claude backend, and
comparing one turn against another (the whole point of the breakdown) wants an
exact unit rather than an approximate one. `phase` separates the one-off
session-start injection from the much smaller per-turn one so a reader never
pools the two populations.
**Non-finite floats are rejected at the single write chokepoint.**
`_write_token_record` dumps with `allow_nan=False` and, only on the resulting
`ValueError`, rewrites non-finite floats to `0.0` — so the common path pays no
per-turn scan. The guard lives there rather than per field because provider
floats (`cost_usd`, `credits`) reach the record unvalidated and a float is
exactly what a bad one looks like, so a type check cannot catch it. Without it,
`json.dumps` writes the bare tokens `NaN` / `Infinity`, which are **not** valid
JSON while `json.loads` still accepts them: one such row travels silently into a
`web.json_response` body no browser can parse, taking down every panel that
reads the store instead of losing one turn's numbers. `cost_breakdown`
additionally skips non-finite rows on read, because shards written before this
guard can already contain them. The same readers never let one row's bad number
fail the read: `_parse_token_history` reads a token or `cost` field that is not a
finite number (a null, a string, an int wider than a double) as 0;
`cost_breakdown` counts a row with no credits as a turn that billed none and
skips one whose `credits` is not a finite number, and `slot_spend` skips both,
all through `usage_spend._finite_number`. One row's bad name does not fail it
either: `_parse_token_history` reads a `model` or `provider` that is not a string
(a null, a number, a bool, a list, an object) as a missing one, so the row still
counts in the totals and the daily rows, and only the groupings by that name
leave it out.

**Subagent turns are excluded from both readers.** `usage.is_session_slot(slot)`
drops any row whose `telemetry_channel_of` is `subagent`, at the point the row is
READ rather than where it is grouped — so the window totals, the prior-period
deltas, `by_model`, `by_channel`, `by_category`, `by_purpose`, `by_folder`, the
context bands, the priciest
turn and the occupancy percentiles are all computed over one population and cannot
contradict each other. A subagent is a fragment of another session's turn rather
than a session with its own lifecycle, and its usage row carries no field pointing
back at the session that spawned it, so the row can be neither listed nor attributed.
The consequence is deliberate and worth stating: these totals are the totals of the
sessions the panel lists, NOT of the account.

**What a session's sub-agents spent is a separate part, read from its fold.** The
session's crew-log `usage` fold does attribute each child: a `subagent/*` closer bills
into `credits_by_source["subagent"]` in the log of the session that dispatched it, so a
child counts once, in that session. `cost_breakdown` therefore carries
`credits_subagents` beside each session's `credits`, and a window `credits_subagents`
beside its `credits`, summed over every session of the window, not only the listed
ones, through `telemetry_subagent_credits.subagent_credit_parts(slots)`. A row's slot
is mapped to the names its crew logs are filed under (`chat_utils.crew_log_slots_for`),
since a cron row says `cron:<job>` while its log says `cron-<job>`. Outside cron every
name with a unit is read and summed, since a workflow result tab published for a chat
files its own log beside the chat's; a cron key reads only its first name with a unit.
A per-run key with a live tab or persisted `cron_run: tab` marker never falls back to
its job tab's log, even when its own log has no units. Runs delivered to the job chat
still resolve to the job log, whose part is claimed once in caller order. Existence
checks use `projection.session_units_for_slot`, not succession ordering, so they do
not read every retained unit's opening record. A log whose last fold was too big
to keep (`slot_fold_over_ceiling`) reads `null` and is not primed again. The fold is read with `read_slot_projection(..., "usage", cold=False)`, so
a polled request never folds a session cold: a cell with nothing warm asks one
`slot_prime.schedule`, and while that prime is queued or running the answer is left out
of the cache, since the shard fingerprint cannot see the prime land. Several rows can
resolve to one crew log (every run of a stateless cron job reads its job tab's log), so
a log's part goes to the costliest of its rows and the others read `null`: a child
counts once. `null` is "Not reported", never 0: no crew log, a cold cell, a log another
row already carries, or a bucket whose `reported` is 0. The part covers the whole
session, not the window, because the fold keeps no time split.
`slot_spend` carries no such part: its one reader, the Sessions table, does not show it,
and it would cost a fold read per session on every poll. The `subagent` rows stay dropped, so no existing figure
moves, and a dollar view (`unit: "usd"`, or the nested `usd` block) carries `null`
because the fold bills children in credits, which also keeps a session listed in both
views of a mixed window from counting its children twice.

**Read side.** `usage.context_occupancy(days)` aggregates these rows into
per-turn occupancy percentiles plus a per-session peak ranking (own
shard-fingerprint + 30s-TTL cache, same contract as `_parse_token_history`), and
`handlers/telemetry.py` serves it as the `context` block of
`GET /api/telemetry/startup` (a plain module-scope import — `handlers.usage`
imports nothing from `dashboard.handlers` beyond its own `usage_*` owners, which
import nothing back, so there is no cycle to dodge).
`usage.context_trace(slot, days)` is the per-session drill-down, and it reads the
slot's `usage` PROJECTION rather than the shards. The fold's context part is one
fixed-size state that does not grow with the session (`projection_usage_measured`):
it never reads the log back, an entry that does not concern it returns the same
state object, and its worst case is bounded whatever the turn count: 31 full rows (the ring plus the start row), about 894 KB in memory, under the slot-fold cache's 995,342-byte member ceiling. What it renders, and so pushes, is slim: the newest turn whole and the chart's numbers for every other row, about 6 KB on a real session and at most about 20 KB. A past turn's whole panel is a separate read (below). The trace
returns what that state renders:

- `latest` -- the newest turn's one breakdown: Crew's five running sums (`ours`:
  message, memory, rules, skills, other) since the engine's context last restarted
  (a new unit or an engine compaction restarts them, a compaction from the
  compacting turn's own prompt; a `compaction/applied` the gateway ran in place,
  which the engine did not measure, keeps only what was composed after the newest
  turn that closed with an occupancy reading, so a deferred verdict keeps the
  prompt composed before it arrived), the engine's own categories when it measured the
  turn (`engine`, from the newest `context/measured`, last-wins, with its percent,
  counts, splits, window and media), its time to first output (`ttft_ms`), and the
  occupancy pair `context_used` / `context_window` from the newest `turn/completed`
  reading. A new unit resets that reading, because the previous session's
  occupancy says nothing about this one. When the engine did not measure the turn,
  `loop_chars` is the occupancy reading at `chars_per_token` less Crew's sums, with
  `loop_estimated` set.
- `trend` -- the newest 30 turns (`TREND_TURNS`, the panel's `MAX_CHART_TURNS`),
  oldest first, each as the chart's numbers only: its own `turn` ordinal, Crew's five sums, the agent
  loop's part (`loop`, measured turns only: the chart shows no estimate), the turn's own occupancy reading in tokens (`used`, 0 with none) and the row's `version`. The state keeps, per row, what that turn's own panel needs: its Kiro Crew blocks by name (at most `BLOCKS_PER_TURN`, 64, the composer's own most; a name under `TEXT_LIMIT`; the rest counted in `blocks_omitted`), a copy of its engine measurement (all 14 categories, the history split, list counts, the toolIO, workspace and memory splits, window, media and time to first output), and its own occupancy reading. `GET /api/telemetry/context-trace?slot=<key>&turn=<ordinal>` (`usage.context_turn_detail`, `projection_usage_measured.context_turn`) serves one kept row as a whole-turn view in `latest`'s shape (`turn_detail`), read from the in-memory fold state through `read_slot_state`, never from the log: `400 turn_invalid` unless `turn` is a positive ASCII integer, `404 turn_not_kept` once the turn has left the ring, and the same dashboard-only gate and app-caller 404 as the trace. The panel reads it when a past turn is picked and caches it by slot, ordinal and that row's `version` in the trace (`rowVersion`), which the fold stamps from a write counter (`row_writes`) every time it writes the row, so a turn sent again is re-read even when its numbers are unchanged and a new turn elsewhere re-reads nothing; while a changed row is re-read, the previous read of the same ordinal stays on screen, disclosures open. A pick belongs to its session: the tab is remounted per slot, so switching sessions opens the new one on its newest turn. Each ring
  row stores the ordinal it was closed at, so a slot with several session starts
  labels every row correctly. A turn sent again (a retry, a regenerate, an edit-resend of an earlier message) keeps its ordinal, and every row from that ordinal on (ring and start row) is dropped because the conversation was cut back to it, so no two rows carry one number and `turn_count` is the real count. The ordinal is read from the ordinal memo (`turn_memo`: the current unit's turn numbers in ordinal order, bounded at `CONTEXT_ORDINAL_MEMO_LIMIT`, 10,000, the slot's live message cap, so it reaches any turn a rewind can), never computed from turn numbers, which count durable transcript rows; a rewind past the ring keeps its ordinal and cuts every ring row after it, and a refused turn (`turn/refused`) takes an ordinal too, since it holds its number in the conversation; its previous attempt's measurement, time to first output and engine turn id are dropped until the new attempt reports its own.
- `start` -- the newest session-start turn's row, kept out of the ring because the
  panel lists it above the chart, with `figure`, the size its own panel heads with
  (the engine's characters when measured, else its occupancy reading in tokens).
- `revision` -- the fold revision the page was read at.
- `earlier` -- exactly how many turns precede the ring's first row, and
  `turn_count`, the one turn counter.

`turns`, `totals`, `injected_chars` and `user_chars` are built from that state for
the Session Breakdown tree, which reads them per sub-agent; each of `turns` is what
that kept turn sent, by block name, read from the state (`context_turn_blocks`), not
from the pushed value: `{phase, blocks, total_chars, ordinal, first_start}`. The state
keeps no per-turn time, model or reading for those rows, so they carry none, and the
page has no `engine_unknown` map. The occupancy pair `peak_context_used` / `context_window` is the
provider's own reading and the window it was measured against, both from the single
`turn/completed` closed in the last `days` that is the FULLEST: the highest `used` /
`window` ratio, which the tree turns into a fill ratio (`context_peak`). Fullest is
the ratio and not the largest `used`, because a model switch moves the window: 90k of
a 100k window is fuller than a later 200k of a 1M one. The comparison is integer-exact
by cross-multiplication, `>=` keeps the newest of equally full turns, and a reading
with no stated window is not a candidate. The state keeps the newest
`PEAK_READINGS` (200) dated readings for it (`peaks`), across units, the reach the
per-turn rows had; with none inside the span the pair is 0 and the newest non-zero
window `request/configured` stated in this unit (`conf_window`). `days` selects
nothing else and is echoed as `window_days`.
Block sizes are characters and the occupancy pair is tokens. A session recorded with
the crew log switched off reads empty -- this surface depends on that switch, which
is the one thing it is not independent of. Billing is not on this payload:
`slot_turn_usage` (below) is the per-turn reader for `credits` / `duration_ms`.

The engine measures a turn only when asked: every KAS `session/prompt` carries
`contextBreakdown: "summary"` and `ttft: true` in `_meta.kiro` (`kas_profile.PROMPT_META`).
Turns KAS starts on its own (its workflows) are not measured: Kiro Crew does not
enable KAS workflows today, and the session-level declaration
(`automaticTurnProfiling`) will be added when it does. Cron, sub-agent and task
turns open no crew-log turn, so a measurement written for one attaches nowhere and
never overwrites a parent's breakdown.

**How the panel draws it.** The chat Activity panel's Context Breakdown tab
(`website/src/pages/ContextBreakdownPanel.tsx`, `ContextEngineBreakdown.tsx`) shows the
picked turn first (the newest by default), as one breakdown in the style of a window: a headline, a bar, and
a flat list, zero rows hidden.

- Measured turn (`latest.engine` present): the headline is the request's characters
  and, when the engine reported its window, about how many tokens that is by the
  window reading. The bar is the request at full width, each part at the engine's
  own percent. Row 1 is always Kiro Crew (rules, memory, skills, session details: every
  Crew block outside the other three, such as the date, workspace, user, folder,
  replayed history and reply format), a group that
  can be folded and opens by default; then Your messages; then, largest first,
  Messages (the engine's history less Crew's blocks: replies, reasoning, summary and
  "Other text sent as you") and every other category the engine counted, each with its own
  split where it sent one. Engine-side rows are named apart from Crew's own: "Engine
  system prompt" (not Crew's rules) and "Skill list (engine)" (not Crew's skills).
  A line under the bar gives the window share.
- Turn not split (no `engine`): every row is in tokens at `chars_per_token`, marked
  `~`. Kiro Crew and Your messages are Crew's own sums; "Rest of the context" is the
  occupancy reading less that estimate, never below 0 (a warning says so when the
  estimate passes the total). The bar is drawn against the whole window. An info tip
  on "Rest of the context" names the session's harness (the `backend` of
  `GET /api/chat/slots/{slot}/selection-capabilities`, the route the model picker
  reads) and the place
  to get a split: Settings, the Agent Harness tab, the Kiro Agent choice, and says
  that new sessions then use Kiro Agent while this session keeps its current agent. On Kiro
  Agent the tip says the row is estimated because the engine has not measured the
  turn yet. A short tag beside the tip names which tip it is before any hover: "How
  to split it" on another harness, "Not measured yet" on the newest Kiro Agent turn,
  "Not measured" on a past one. When that route fails, its error is shown beside the trace's and the
  tip and its tag are left off, since the harness is not known. With no occupancy reading, the
  rows stay in characters and nothing else is claimed.

Below it, the trend: the `start` row ("Turn N · session start", its characters),
listed above the chart because its one-off size would pin a linear axis, then a
stacked-area chart of the `trend` rows (x = turn ordinals as the fold stored them,
y = characters; estimated tokens at `chars_per_token` instead when the panel is in
tokens, that is the newest turn is not split, has an occupancy reading, and no row
has a measured `loop`, so the chart and the rows above it share one unit), with a "Turns 1-N earlier" line from `earlier` that says when the
start row is one of them. Every column is a real button (arrow keys move the pick, `aria-pressed` marks it; below 12px a column, one plot-wide surface maps a click to the nearest turn), and the start row is a button too: picking one shows that turn's `detail` exactly as the newest turn is shown, the engine's own rows when the engine measured it and the estimated view otherwise (on Kiro Agent, "Estimated. The engine didn't measure this turn."), plus a disclosure listing the Kiro Crew blocks that turn sent, by name. The newest column shows `latest` itself. While a past turn is picked, a "Show latest turn (N)" button goes back to `latest`, and so do Escape and Home on a column: the newest turn may still be running and so not be a column yet, and without it nothing could undo a pick. Its bands are Crew's five categories and "Rest of the
context" (the measured `loop`; on a token chart, the row's own `used` less Crew's
estimated tokens, so each column reaches that turn's harness total; a turn with
no reading gets no such band and its column is drawn hatched, not as a drop, which
the caption then says), and the legend lists only the bands that are non-zero. When
the newest turn is not a column yet, a line under the chart says it is still running.
When the headline is in tokens but the chart counts characters (an unmeasured Kiro
Agent turn), a note under the headline says the unit changes. The blocks disclosure's
heading counts every block the turn sent and carries a chevron (right when closed,
down when open); the positive entries before the every-turn members are grouped into
one list row, plus `blocks_omitted`, whose line is styled as plain text. X-axis labels are strided from the measured plot width
(`axisLabelIndices`). Fills come from the `--ctx-cat-*` and `--ctx-eng-*` theme
tokens (`website/src/styles/design-tokens.css`). Grey (`--ctx-eng-loop`) is the
rest of the context in both the list and the chart, and the engine's own Other has
a pink of its own (`--ctx-eng-other`) wherever it is drawn, so the two never read
as one thing. An empty trace reads "not
recorded while the crew log is off" when the payload's `recording` is false, naming
the `.env` the gateway reads from the payload's `env_file` (sent only then), and the
"nothing recorded yet" copy otherwise.
`handlers/telemetry.py::api_context_trace`
serves it as `GET /api/telemetry/context-trace?slot=<session key>` (`400` when
`slot` is missing or blank). It is independent of the `telemetry.enabled` switch but
dependent on the crew log it reads (empty while `KIROCREW_CREW_LOG` is off). The
endpoint is **dashboard-only** because, unlike `/api/usage/turns`, this reader has
no row-ownership model: an app caller is refused outright with the standard
indistinguishable `404` (`code: not_found`) and the refusal is SEL-audited
(deny-by-default, App Kit §5.2). An app that needs its own turns' billing has
`/api/usage/turns`.

**Prompt as sent.** Under the selected turn's blocks, a "Prompt as sent" disclosure
shows the text that turn sent the agent (`PromptAsSent.tsx`), read each time it is
opened and never polled. The gateway keeps the text in process memory only
(`prompt_trace`): the dashboard runner names the turn just before the stream
(`prompt_trace.expect`; not for a restricted session, by its key or the slot's own
memory mode, nor with the crew log off),
and the provider's `EssentialDelivery` reports the text it hands the transport,
after the receipt swap ([providers](providers.md)). It keeps the newest
`MAX_TURNS` (8) prompts per crew-log unit, for at most `MAX_SESSIONS` (32) units
and `MAX_TOTAL_CHARS` in all, dropping the least recently written unit first and
logging one INFO line per dropped unit naming it and the cap (no text). A prompt longer than
`MAX_PROMPT_CHARS` (1M characters) keeps a marker in its turn's place instead of its
text (it counts no characters but holds a turn slot) and logs one INFO line naming
the turn. Every dashboard turn at a turn number, a slash command and an
agent-started turn included, drops that number's record and every later one before
it opens its stream (`prompt_trace.forget_from`, once in `_run_chat`, with the crew
log on), so a retry, a regenerate or a turn after a rewind that keeps no text shows
nothing rather than an earlier turn's. A restart forgets it and nothing is written to disk:
the opt-in wire recorder is the durable capture.
`GET /api/telemetry/prompt-as-sent?slot=<session key>&turn=<ordinal>`
(`handlers/prompt_as_sent.py`) joins the tab's ordinal to the composer's turn number
through the `usage` fold (`context_turn_number`, which answers only for the fold's
newest unit, because a slot that starts over counts its turn numbers from the start
again) and reads that unit's record (`newest_unit_in_succession`). It is
**owner-only**, as the Crew log is, because the text carries the conversation and a
crew member's own memory: an app caller gets the indistinguishable `404`
(`code: not_found`) with a SEL line, as `context-trace` refuses one, and any other
caller who is not the dashboard owner gets `403 owner_only`
(`require_owner_dashboard_request`), which the tab shows through `ErrorNotice`, headed by
its own sentence and with the agent hand-off. After
those, `400 slot_required` or `400 turn_invalid`, `404 too_long` for a turn whose
prompt was over the cap (the tab says it was too long to keep), and `404 not_kept`
once the record is gone. The text is masked on the way out
(`redact_exfiltration_urls`, then `redact_credentials`).

**Row-timestamp parsing has one owner.** `usage._parse_row_dt` (in `usage_store.py`) is the single
spelling for reading a stored row timestamp (`Z` rewritten to `+00:00` for
py3.10's `fromisoformat`; a naive stamp left naive so a caller's
`.timestamp()` reads it in local time); `_parse_row_ts` derives the epoch form,
and every shard/row reader in the usage handlers (`slot_spend`, `context_occupancy`,
`cost_breakdown`, `slot_turn_usage`, the token-history and transcript-day
readers) resolves timestamps through them. Two readers of the same rows must
not disagree about which rows a window contains. `_usage_number` is likewise
the one guard for copying a numeric field out of a row (bool is not a count;
ints are accepted directly because `math.isfinite` would overflow on an
oversized int; a non-finite float is dropped).

**Per-turn usage rows for one session.** `usage.slot_turn_usage(slot, days)` is
the per-turn drill-down under `slot_spend`'s aggregate: one row per turn, oldest
first by `ts` (whatever order the directory lists the daily shards in, and when a
change of the host's time zone puts a later turn in an earlier day's shard), with
`ts`, `model`, and the numeric fields named by `usage.TURN_USAGE_FIELDS`
(tokens in/out, cache create/read, `credits`, `cost`, `duration_ms`, and the
context meter pair), plus `delivered` when the row carries a boolean one (the
Spend drill-down marks a `false` turn "no reply"). A non-numeric or non-finite
field is dropped from its row, never the row itself.
The walk is `usage_rows.slot_turn_rows`, outside `kiro_crew.dashboard.handlers`:
`kirocrew chat --headless` sums a run's credits through it from the data home's shard
directory without importing that package
(`test/test_cli_chat_headless_credits_import.py` holds that in a fresh interpreter), and
`usage.slot_turn_usage` passes it the facade's shard lister and clock.
`handlers/telemetry.py::api_usage_turns` serves it as
`GET /api/usage/turns?slot=<session key>[&days=N | &since=&until=]` (`400` on a
missing slot; the window is read by the same `resolve_window` as the panel, so the
Spend table's drill-down lists the turns of the range its row summed, defaults to
`SPEND_WINDOW_DAYS`, and clamps to `MAX_WINDOW_DAYS` rather than refusing; the
response is `{slot, days, turns}`, with `days` the clamped length and no
start/end echo, because the drill-down already sends the bounds it measured). This is the endpoint an **app** is
granted through its manifest's `permissions.api` to account for what its own
agent slots cost — apps otherwise have no path to credits, and the shard files'
location and row shape stay this module's private contract. **App isolation is
ROW-level** (App Kit §5.2, deny-by-default): each row is stamped with the
owning app at write time (`_build_token_record`'s `app` field, threaded from
the turn's slot), and an app caller receives only rows stamped with its own
app — however the slot is named, and whether or not it is still live. A
live-slot ownership check was deliberately rejected: it leaks on slot-name
reuse (a recreated slot vouches for the previous owner's retained rows) and
denies an app its own completed sessions, which are exactly what an audit
reads. A foreign slot key answers `200` with no rows — indistinguishable from
a slot that never ran — and rows predating the stamp are invisible to app
callers. A **disabled app is refused outright** (`is_app_enabled`,
deny-by-default, the same gate the opt-in builtin routes wrap every handler
in): disable revokes read access, not only future writes. Every app-caller
decision is SEL-logged — including a malformed request's refusal — and SEL
plus the enablement probe run off-loop. The window is enforced **per row**,
not only per shard file (the oldest shard in a window covers a whole day);
a row whose timestamp cannot be parsed is excluded — accounting excludes
what it cannot date. Dashboard users (empty request app) read any slot; the
Telemetry panel's Spend table is the dashboard consumer — each session row
expands into its per-turn rows through this endpoint, which is where a
mid-session model switch or a single runaway turn becomes visible (an average
hides both). The Spend tab's first screen is a summary: KPI figures for the period (credits,
the change against the previous period, turns, per-turn cost, the priciest turn), then
bars for credits by origin, credits by model and the top sessions. A window whose turns
carry no credits but a dollar `cost` (a dollar-billed harness) is summed from `cost`
instead: `cost_breakdown` reports `unit: "usd"`, keeps every amount under its `credits`
key at four decimals, and the tab writes each amount as money under **Cost** labels.
Any credit-bearing session turn inside the window keeps it in credits; the window before
it is read in the same unit and leaves out its turns billed only in the other unit, so a
credit-billed week before a harness switch reads as no prior spend rather than as free
turns. A window holding both credit-billed and dollar-billed session turns is the
credits view with the same view over `cost` nested under `usd`, which the tab renders as
a second card. Each view counts only its own unit's turns (the dollar view keeps the turns
billed in dollars, the credits view the rest; a turn billed in both units would show on
both cards, and no harness writes one), the Context tab titles and links its rows from both
views' sessions, and the dollar card remembers its own state under the same keys with a
`:usd` suffix. The per-session
table sits under a **Full table** disclosure that starts closed and remembers its state
in `telemetry:spend-table-open`.
**What a session delivered.** For the 50 costliest conversations in the window,
`dashboard.handlers.usage_outcome` reads the conversation's own transcript (through the
derivation seam, `ConversationLog.derive_messages_chained_full_with_keys`, memoised by the
file's mtime and reread at most once a minute while the file keeps changing) and attaches an
`outcome` to each row that delivered something: `commits`, `lines_added`, `lines_removed`,
`prs`, and for the owner `merged`, `unchecked` and `per_merged`. `outcome_scan` on the cost
block says how many rows were read; a window that delivered nothing returns the block
unchanged. A row's command is the `command` argument in its `meta.input`, or its title when
there is none, since a long title can arrive cut short; a command that is only the shell
line that ran a script (`<shell> -c|-lc <script>` for `sh`, `bash` or `zsh`, as codex
records `/bin/zsh -lc '...'`) is read as that script when the script is quoted so that
the shell passes it on as written (single quotes, or double quotes holding no `$`,
backtick or backslash). A commit counts when a shell tool
row ran `git commit` and its `meta.output` holds git's `[branch sha]` summary line (the
statistics line under it gives the changed lines, read past any ` Author:` and ` Date:`
lines and, when git guessed who commits, its ` Committer:` line and the advice under it,
whose last line, `git commit --amend --reset-author`, is among the first 16 lines after
` Committer:`, comes below a `git config --global` command and is followed by one blank
line). A `git commit -q` prints no summary line, so a quiet commit is not counted: nothing
else in the row says which commit, if any, that call made.
An amend, a preview (`--dry-run` and the
formats that imply it: `--short`, `--porcelain`, `--long`, `-z`/`--null`) or any other
output does not count. Commands are read by the shared shell reader
(`security.shell_commands.read_commands`, the batch guard's own), so quoting is the shell's
and a here-document body is data; a command with a quote left open, or longer than 16,384
characters, counts nothing. A program word is named the way Windows runs it
(`program_name.windows_program_name`), so `git.exe`, `Git` and a full Windows path to
`git.exe` are `git`, and the same holds for `gh` and `glab`. An incognito or temporary transcript, or one whose line cannot be
read, is refused by the seam (`TranscriptWithheld`) and its row gets no outcome. The scan
records each delivering row's chain; `usage_outcome.respond_with_session_outcomes` then,
off the loop, takes the lock stems of every contributing chain in one sorted acquire, enters
each chain's `ConversationLog.publication_hold` in sorted transcript order, drops the outcome
of any it refuses from both spend units, and builds the `web.json_response` before any hold
is let go. A session tightened after its scan (a channel `!incognito`) is not published, and
none can be tightened while the response is built. A busy lock, or more than 256 transcripts
(`_PUBLICATION_HOLD_MAX`) across the chains, sends no outcome. No hold spans an await. The memo
keeps every transcript the chained read covered and asks each one's line on every poll
before it is served, because tightening a line keeps the mtime. A chain longer than 64
transcripts (`_MEMO_CHAIN_MAX`) is not memoised, so each poll reads it through the seam again.
A pull request counts when a row ran `gh pr create` or `glab mr create` and its output holds
the change's URL on its own line, parsed by `parse_source_url`, unless the output says the
pull request already exists. Each is counted once by sha or URL, and only inside the
window. `merged` is read from the chip-status cache (`get_cached_check_status`), never
refreshed here, so a URL the cache has not seen is `unchecked` rather than open, and a caller
that is not the dashboard owner gets no merge figures. `per_merged` is the session's spend
divided by `merged`. The Spend table shows the five columns only once a row has an outcome.
**Stamping boundary:** rows are stamped at the two write sites that can run
app-owned work — the dashboard chat runner (the slot's `_app`) and the
subagent completion path (`info.app`, an app-dispatched subagent's spend).
The task-runner, workflow, Slack and background-one-liner writers do not
stamp because those surfaces are not app-owned — an empty stamp there is the
correct value, not a gap. Webhook-session rows are currently unstamped and
therefore invisible to app callers; if webhook sessions gain app ownership,
that write site must stamp too. Same independence from the
`telemetry.enabled` switch as the context trace.

**One chat's spend since its first turn.** `handlers/telemetry_chat_spend.py` serves
`GET /api/usage/chat-spend?slot=<session key>` to the Crew log tab's Spend section
(`pages/chat/ChatSpendSection.tsx`). It reads the same per-turn rows with no window,
through `usage_row_tail.tail_slot_rows` over `usage_rows.slot_rows` (the walk under
`slot_turn_rows`): from one day before
the second a `chat-<seq>-<epoch>` key names, or ten years back for a key that names
none, so a total covers every turn since the chat began, across resets, model switches
and compactions, which the crew-log `usage` fold does not. The first read of a chat reads
those shards whole; a later one reads only the lines added since. `usage_row_tail` keeps,
per chat (its key, linked key and transcript) and shard, the stat of the file's path, the position
after the last whole line, that line's digest and the chat's own rows. A shard with the
same stat is not opened. One that grew is read from that position once the last line is
found where it was; any other change (truncated, rewritten, replaced, deleted) drops what
was kept of it and reads it whole. A last line with no newline yet is counted when it
parses and read again next time, and a shard whose read failed is not kept. The totals are
added up from the kept rows on every request, in the full walk's order, so the answer is the
one a full read gives. What can change without a new row is read every time: the sub-agent
part, and whether a cron run has its own tab. At most 64 chats and 32 MiB are kept, rows,
positions and keys counted; the least recently read chat is dropped first, and a chat over
the limit alone is read whole each time. Nothing is read at gateway start, and the read runs
in a worker thread. `slot_rows` passes each
whole row to its predicate so the reader also matches the persisted `transcript`
identity, using the live tab's `slot_history_key` when available and falling back to
name-only resolution by `slot_transcript_key` only when it is absent. The tab's
`linked_session_key` is normalized alongside it. A reused tab name therefore does
not include an old conversation's transcript when the live transcript differs.
Thus an ordinary dashboard tab named `slack_notes` includes its
`dashboard:slack_notes` transcript even though its name resembles a channel stem.
A named link such as `planning` resolves to `dashboard:planning`; a namespaced link
is already a transcript key. Thus a workflow result tab and its originating chat
include the same transcript's rows, while older rows still match their slot keys
through `spend_key_for_slot` and the linked chat's bare name. A linked `cron:<job>`
takes a run's `cron:<job>:<run>` rows only when the run has neither its own live tab
nor a persisted `cron_run: tab` marker. The unit is
`cost_breakdown`'s choice: `usd` only when the chat's turns billed dollars and no
credits (`usage_cost._billed`). A chat billed in both is the credits view with its
dollars beside it: `usd` holds the dollar total and each split row its own `usd`, so
every turn is counted once and every amount has a row. Each amount is kept by the
Spend tab's own rule for its view (`usage_cost._skip_spend_row`): a turn is counted
when either view keeps it, a row neither view keeps is dropped, and models and purposes are named as the Spend tab names them. The response
carries `credits`, `turns`, `credits_subagents` (the crew-log fold parts of every row
key the chat's turns carry, summed; `None` when none was reported) with `subagents_pending` while a first read of any of those folds is in flight, the measured part shown meanwhile (the
section asks again each second until it lands), the four token sums with
`tokens_reported`, and `by_model`, `by_agent` and `by_purpose` ranked by `rank_spend`,
every row of each. The route is dashboard-only: an app caller is refused with `404`
and SEL-audited, as the context trace refuses one. The project (sidebar folder) roll-up
the Spend tab's Folder grouping shows is not part of this answer. Turn-end and manual
spend refreshes use `refreshDashboardReads`: a refresh during an in-flight read owes
one more read after it settles, including during the first fetch.

**Where it renders.** The breakdown is a **per-session side-panel tab**
(`ViewKind` `context`, opened from the panel's `+` menu directly under Logs), not
a section of the global Telemetry page. It is a **developer surface**, listed
in the `+` menu's diagnostics group with Logs. The tab is scoped to the chat slot it was
opened from, which is why it carries no session picker: a per-turn drill-down that
first asks the reader to choose a session cannot say anything until they do, and
Logs — the other "what actually happened in THIS session" view — already sets the
precedent. It never polls: the tab reads once on mount (`refetchOnMount:
'always'`), then re-reads once per pushed `usage` `session_projection` frame
(coalesced per slot, `website/src/hooks/websocket/contextTraceRefresh.ts`) and once on
a socket reconnect, because
the trace gains a row per turn and a tab left open would otherwise go stale. The Telemetry page keeps the aggregate
`context` occupancy block only.

Both readers stay OUT of the OTEL metric pipeline for the same reason: occupancy
and the per-turn breakdown are per-session, per-turn detail, and slot keys are
unbounded-cardinality labels that must never become metric labels (the
`context_occupancy` docstring states the same rule). The bounded half — block
label → size, aggregated — is what could belong on a metric; this per-session
half is the drill-down.

`usage.cost_breakdown(days)` is the second reader, same cache contract, serving
the `cost` block of the same endpoint. It answers "where did the credits go"
from fields the row store already carries — no new instrumentation.

**A closed day is reduced once.** A shard named for a usage day before today never
grows again, so `usage_cost._shard_tables` reduces it once to `DayTable` chunks
(`telemetry_spend_day_table.py`): one entry per turn that counts in some unit, in file
order, as columns (stamp, amount per unit, context, flags) and small ids into per-table
name lists (session, model, channel, category, purpose, app, transcript), at most
`CHUNK_ROWS` rows to a chunk. The chunks are kept in
`<data home>/usage/tokens-derived/<day>.bin` (`telemetry_spend_day_cache.py`): a fixed
header, then one compressed frame per chunk, so the writer appends a frame and the reader
holds one, and no step holds a day. Every open adds the chunks' columns up
(`telemetry_spend_day_table.replay`) instead of parsing the shard. The pass adds row by
row in shard order and file order, as the raw pass did, so the totals are equal to the
last bit, and it serves the credits view and the dollar view beside it from the same
rows. The dollar mode that also counts turns no unit billed is added to only until a row
of the window bills credits, because only a window with no credits reads it. The open
day's shard, and any shard not named for a day, is parsed on every open, chunk by chunk,
and never kept. The file is derived and never the source of a number: it is used only
while its header parses and carries `SCHEMA_VERSION` and this build's `build_id`
(release, `HIGH_CONTEXT_TOKENS`, a digest of what the channel, category, purpose and model
classifiers answer for fixed probe keys and of the code that reduces a row, the process
zone), the shard still has the size and modification time it recorded, and the body has
the length and CRC-32 it recorded. Anything else is rebuilt from that one shard, never by
a scan wider than the window. A frame that fails after those checks (`CacheFault`: it does
not decode within `MAX_FRAME_BYTES`, or its table does not validate) drops the file and
repeats the pass, that day now from its shard; a failed write leaves the answer as before.
A nested dollar view handed the credits view's sums is neither looked up in nor kept in the
answer memo. A window of `days` reads the shards of `2 * days`, so the first open after an
upgrade, or of a wider range, builds the missing days once. Delete the directory at any
time. Bump `SCHEMA_VERSION` when a change alters a file's layout or what a row adds; an
edit to a classifier rule the probe keys do not reach needs the directory deleted. Tests:
`test/metrics/test_cost_day_partials.py` holds the answer equal to
`test/metrics/cost_breakdown_reference.py` (a frozen copy of the raw pass) over varied
stores, cold and warm, in small chunks, and through the startup route.

| sub-block | derivation |
|-----------|-----------|
| totals | `credits` summed over the window, plus the preceding window of equal length and the delta between them; `credits_subagents` beside them, never inside them (see "What a session's sub-agents spent" above) |
| `by_model` | per-`model` credits, share, credits-per-turn, and per-model delta vs the prior window. The share is sent twice: `share_pct`, a percentage to one decimal, and `share_ratio`, the row's credits over the window's total before either is rounded (null when the window has no spend), so a row whose rounded credits equal the rounded total still reads as a part. **Every model, never truncated** — a top-N cut hides exactly the cheap-model-creep this block exists to show. The stored model is keyed through `model_registry.canonicalize_for_provider` with the row's `provider`, the same reading the daily chart and the series use, so a model stored under two ids across a provider's id migration is one row |
| `by_channel` | same shape, keyed by `usage_store.usage_channel_of(slot, agent)`: `telemetry_channel_of(slot)`, except that a Bot's own chat (a `member-` slot in any layer spelling, or a `thread:` reply on one) and any turn whose `agent` is a Bot service agent (`kirocrew-mate-conductor`, `kirocrew-mate-worker`) read `bot`. Decided at read time, so stored rows keep their fields and past spend is relabelled with them. A conversation row's `channel` stays `telemetry_channel_of(slot)`, the transport the panel links by |
| `context_bands` | mean credits per turn bucketed by absolute `context_used`, which is what makes the cost/context relationship legible (a turn at 900k costs ~4.7x one at 100k) |
| `conversations` | EVERY session in the window (not a top-N), each with its `category`, the unollapsed `channel` beneath it, peak occupancy, span, per-turn growth rate, and a projected turns-to-compaction. Named `conversations` for payload compatibility; the entity is a session |
| `by_category` | same shape as `by_model`, keyed by `usage.session_category(slot)` — the taxonomy the panel groups by: `bg` for an unattended session (cron, heartbeat, task runner), otherwise the transport (`dashboard`, `telegram`, `slack`, …) |
| `by_purpose` | same shape as `by_model`, keyed by what the turn was for, a closed set read at view time with no change to any written row: a helper kind when the row's `surface` starts with `bg:`, read before the slot: `helper_title` for `bg:chat_title` or a task ending `auto_title`, `helper_summary` for `bg:session_summary`, `helper_memory` for `bg:consolidation`, `bg:skill_dedupe` and `bg:skill_merge`, and `helper` for every other task (tags, nav labels, folders) and for a row written before titles and summaries were stamped (`bg:bg_oneliner`), else `automation` when `usage.session_category(slot)` is `bg`, else `turn` for any other non-empty slot, else `unknown` for an empty slot. Only the `bg:` prefix is read from `surface`, because a historical row's surface can be wrong but non-empty. Subagent rows are excluded as for every other split, so the entries sum to `credits` |
| `advice` | measured recommendations from `telemetry_spend_advice.spend_advice`, largest measured share first (before the cap below), `[]` when none applies. Each is `{id, share_pct, ...}` with ids and numbers only; the dashboard words it. `high_context`: the share of the window's credits on turns whose `context_used` is at least 600k. `costly_model`: the share on the model with the highest credits per turn, listed only when a second model has 5 or more turns and costs at most half as much per turn. A share under 10% is left out, and a sub-agent row reaches none of it, as with every figure in this block. A share whose part is less than the window's total is sent as at most 99.9, and the dashboard words such a share, when it rounds up to the whole, as `99%`. The Spend table's Share column rounds each grouping row's `share_ratio` (see `by_model`) once and sorts by it: a part that would round up to the whole reads `99%`, a row with spend under half a percent reads `<1%`, and a window whose total rounds to 0 still shows its rows' shares. A row with no ratio, from an older gateway, is read from its rounded credits over the rounded total |
| `slot_spend` | INTERNAL hand-off, never sent: per-session current credits/turns and prior credits over ONE key set shared by both periods, built in the same single pass as everything else. The current period is read from `convos` (plus an empty key for rows with no slot), the prior one from a per-session prior-credits dict filled in the same loop. `usage._slot_spend` then keeps the empty key and the top `_COST_SLOT_SPEND_CAP` other sessions (ranked by current credits, then prior credits, then key); a key longer than `_COST_SLOT_KEY_MAX_CHARS` is never kept. Every other session's credits, turns and prior credits are summed into `unsorted`, so kept plus `unsorted` is every credit and turn in both periods. `telemetry_folder_spend._with_folder_spend` consumes it and drops it from the response |
| `by_folder` | added by the handler, not by `cost_breakdown`: same shape as `by_model` plus `folder_id`, keyed by the sidebar folder each session is filed in now, named by the sidebar breadcrumb (`FolderRepository.breadcrumb`, ` › `). The folder comes from the usage key's own live tab first: the key itself, the slot `state.spend_slot_by_session()` maps its exact `spend_key_for_slot` spelling to, or the exact tab `dashboard_slot_key` maps it to. For a per-run cron key, the run's persisted `cron_run: tab` transcript comes next. If that transcript does not represent its own tab, the live job tab answers through the `cron:<job>` alias or `dashboard_slot_key`; the persisted job transcript is the final fallback. Other keys use all live aliases before the transcript's `folder_id`. The transcript the key's rows recorded (`transcript`, kept in `slot_spend.transcripts` for the kept keys) is tried first, because a slot name does not always name its transcript: a task-review tab writes its linked task-runner key, and a dashboard tab can carry a channel-shaped name. Then come the key-shape rules (`chat_utils.usage_transcript_keys`, tried in order: the first candidate whose transcript exists is the answer even when it names no folder, and only a missing transcript moves on; a `cron:<job>` key reads `cron:<job>`; a per-run `cron:<job>:<run>` key reads its own transcript and then `cron:<job>`, and its own counts only when tagged `cron_run: tab`, because only a `new_chat_per_run` run that opened a tab of its own keeps its folder there, while a stateless run's ephemeral transcript or an agent's was shown in the job's tab; a `cron-<rest>` slot reads its own `slot_transcript_key` transcript first, then `cron:<rest>`, then `cron:<job>:<run>` for a run's tab `cron-<job>-<run>`, only moving on when a transcript does not exist, because a client-supplied dashboard slot name can start with `cron-`; any other `:` key reads itself; a slot name reads `slot_transcript_key`), all answered from one `list_sessions_indexed()` snapshot per roll-up, where a transcript exists when the listing has a row for it, and a `folder_id` longer than `MAX_HISTORY_FOLDER_ID_CHARS` (64) reads as no folder (`_bounded_folder_id`). The committed tree is read via `state.read_folders`. Each row counts only sessions filed directly in that folder. No folder, a deleted folder, an unreadable one, and the `unsorted` remainder (sessions past the cap or with an over-long key) all go to the empty-id Unfiled row. The `unsorted` remainder is added whenever it holds credits or turns, including turns with zero credits, and the Unfiled row then discloses it whole as `unsorted_credits` (rounded like every amount in the payload: to 0.1 for credits, to 4 places when `unit` is `usd`) and `unsorted_turns`, absent when it is empty. Under the Folder block the panel shows the direct-filing rule on its own line in body colour and, when the remainder is non-empty, one muted line with its credits and turns (with `unit: usd`, its amount as money, under a "Cost by folder" title, as the other blocks switch); the causes are explained in the Folder column tip, not in the note. A folder row whose path has a subfolder row in the payload is labelled `<path> (direct only)` in the bars and the table, and the table's Folder cells truncate to one line on phones with the full label in a `TruncatedText` tip. Closed-session titles read the transcript a slot's rows recorded (`transcripts`), else one transcript per key (`slot_transcript_key`), so a cron run does not take its job's title. In a window billed in both units the nested `usd` view has its own `slot_spend`, so the handler groups it the same way and that view carries its own `by_folder`. |

**Channel comes from the slot key, not from `surface`.** Writes derive
`surface` from the effective session identity, but older rows may contain a
wrong, non-empty value (for example a Telegram turn stamped `dashboard`). The
row format has no schema version or writer/trust marker that distinguishes those
legacy values from corrected writes. Cost/category attribution therefore keeps
the slot key authoritative; preferring a non-empty `surface` would silently
misattribute existing history. The stored slot/session key remains stable across
the write-side correction and is still the compatibility boundary for this
reader.

The dedicated `_consolidate` session retains the `consolidation` telemetry
channel and is grouped under `bg` in Spend, alongside `_bg` background work.

**Two origin columns, deliberately, and they are labelled apart.** The page shows
the session-origin dimension twice, derived two ways, because the two answer
different questions. Spend's **Origin** column (`session_category`, from the slot
key) answers WHICH SURFACE OWNS THE SESSION; the Context tab's **Turn surface**
column (the row's own `surface` field) answers WHICH CODE PATH RAN ONE TURN. So
the same unattended session reading `all background` on Spend and `heartbeat` on
Context is correct, not a disagreement, and the two column headers each carry a
tip naming their own derivation. The ruling that fixes this shape: **a trusted
`surface` may NOT introduce Spend attribution values that do not exist today, and
monitor spend stays booked to the conversation it nudged.** A monitor nudge exists
only to serve one conversation, so moving its credits into a separate `monitor`
bucket would make that conversation under-report what it actually cost — the one
number the Spend tab exists to give. The consequence is that the two vocabularies
are permanently different sets: `monitor` (`slack/gateway_runtime/nudge_channel_fire.py`) and `webhook`
(`handlers/hooks.py`) are written as row surfaces and are NOT members of
`TELEMETRY_CHANNELS`, and nothing in the read path compares one against the other.
Unifying them is therefore a product decision that has been made and declined, not
a cleanup: `test/metrics/test_telemetry_column_taxonomy.py` pins the two sets apart with
those two values as the known non-members, so a later unification has to confront
this ruling rather than discover it.

**A conversation's `title` is attached by the endpoint, from two sources in
order.** `cost_breakdown` names nothing; beside the rows it hands the endpoint
`transcripts`, the `transcript` key each slot's rows recorded, which the endpoint
removes before it responds.
`handlers/telemetry._with_conversation_titles` resolves the live slot's
`display_title` first, so a rename shows before it has been flushed; a session
with no live slot falls back to the `title` on its transcript's metadata line,
read through `ConversationLog.get_metadata` off the event loop and keyed by the
recorded transcript key, else by `slot_transcript_key(slot)`, which is what folds
a channel-born slot onto the channel's own transcript. The recorded key is what
names a closed tab linked to another session (a task review, a workflow, a cron
run), whose transcript sits under that session's key; one closed before its rows
carried the key keeps no title. Only an explicit metadata title counts: `list_sessions`
would answer with the first user message and then with the session key, which
turns a ranking label into prompt text and leaves no way to tell a named
conversation from an unnamed one. A row with neither source reports an absent
title rather than its key. A titled row whose session no open chat has carries
`closed: true`, and the page shows its title as plain text, because `?sid=` opens
only an open chat. Both sources pass the same two scanners on the way out, so
where a title came from cannot change what leaves the endpoint.

**The growth slope is fitted per segment, never across the window.** Occupancy
is a sawtooth: a compaction drops it back toward empty, and 7 of the 8
top-spending conversations measured carry one to four such drops. A secant from
the first turn to the last therefore crosses discontinuities and is dragged down
by every reset, understating the live rate by ~47x on real data — one 104-turn
conversation projected 795 turns of headroom while its current segment climbed
at 4%/turn, i.e. ~17 turns from compaction. Erring toward "plenty of room" is
the damaging direction for a figure whose only purpose is a warning, so the
slope is fitted on the stretch since the last fall larger than
`_COMPACTION_DROP_PCT` (sub-threshold drift is ordinary jitter in what counts
toward `context_used`, not a compaction). Growth and the projection are
**withheld** unless that CURRENT segment holds `_COST_MIN_GROWTH_TURNS` points —
a long conversation freshly past a compaction knows nothing about its new
trajectory, and withholding is the honest answer rather than extrapolating from
two or three points.

Tests: `test/test_usage.py` (`TestReadContextTokens`,
`TestBuildTokenRecordContextFields`,
`TestPersistTokenRecord*`), `test/metrics/test_context_occupancy.py`
(aggregation, skips, latest-turn wins, historical Task Runner spelling),
`test/metrics/test_session_subagent_credits.py` (the sub-agent part from a real
crew-log fold: both readers, "Not reported", one session per child, the dollar view,
the prime of a cold cell),
`test/metrics/test_cost_breakdown.py`
(channel attribution incl. the bare dashboard slot form, no-truncation,
prior-window deltas, band bucketing, post-compaction slope, growth
withholding, non-finite rejection), `test/test_dashboard_chat_token_usage.py` (effective
session source at the dashboard write site),
`test/test_turn_duration_task_runner.py` (canonical Task Runner writes),
`test/metrics/test_telemetry_titles.py`
(title redaction + cache purity, and the closed-conversation fallback: the
canonical transcript key, live-wins-over-persisted, one read per shared
transcript, and no title where the metadata line names none), and
`test/test_dashboard_chat_token_usage.py::TestTokenUsageSurface` (a closed
task-review tab titled through the transcript its row recorded), plus the
`context-trace` endpoint.

## Traces (`src/kiro_crew/tracing/`)

Native OpenTelemetry spans of agent turns, for #1643. Design record: the native
tracing RFC under `docs/request-for-change/`. This section covers what is built:
session turns, sub-agent runs, the surface roots of the engines that start turns,
workflow runs and conductor mode rounds, recorded to a local sink, and exported over
OTLP/HTTP when a collector is named. Tests: `test/tracing/`.

**Switch.** `telemetry.traces_enabled`, default `false`, independent of
`telemetry.enabled`. The switch (and, when on, the namespace file and vault key) is
read on a worker thread: `watch_config()` starts that read at gateway boot, and a
config write repeats it. The hook points, `traced` included, only call `peek()`, which
returns the state already resolved and never reads or awaits anything, so a turn adds
no suspension point before its prompt is written. A turn that starts before the boot
read finishes is not traced, nor is a process that never registers the watcher (the
`kirocrew chat` CLI). The service boot registers `watch_config()`: after a `telemetry.*` write that
moves `traces_enabled`, `retention_days`, `max_total_mb`, `traces_conductor_mode`, `accept_traceparent` or a `traces_otlp_*` key, the worker
thread applying it re-reads the switch at once, and any other write changes nothing. A process builds at most one tracer and
never shuts it down for a settings write: switched off, it is no longer served to new
turns, while a turn already streaming keeps ending its spans on it; switched back on,
the same tracer is served again with the new caps set on its sink. That keeps one
writer per shard and loses nothing a streaming turn records. Only `shutdown()` stops
it: the gateway's exit path (`slack/gateway_runtime/exit_path.py::_shutdown_and_exit`),
its in-place restart and the owner's `/kirocrew restart` call `flush_for_exit()`, a
bounded off-loop shutdown, through `pre_exec_stops.drain_queued_writes()`, because
`os._exit` and the exec skip the SDK's atexit flush. The second-signal force exit,
which cannot await, calls `flush_for_exit_blocking()`: the same shutdown on a daemon
thread, waited for up to `EXIT_FLUSH_SECS`. Both also wait, in that bound, for a
shutdown already flushing: the graceful exit's, when the second signal lands during
it. A build that fails constructs no export
thread: the namespace and key are read before the processor exists. Off means no
`opentelemetry.sdk.trace` import, no `TracerProvider` and no thread: each hook
costs one call returning `None`, pinned by
`test_off_imports_no_sdk_and_starts_no_thread`. On means one `TracerProvider`
(scope `kiro_crew`, resource `service.name` = `OTEL_SERVICE_NAME` or `kirocrew`,
plus `kirocrew.trace_ns`; metrics keep `kirocrew`) with a `BatchSpanProcessor` into
`tracing/exporter.py::JsonlSpanExporter`:
`<data home>/traces/spans-YYYY-MM-DD-<pid>.jsonl`, one `ReadableSpan.to_json` line
per span, pruned by `retention_days` / `max_total_mb` as a budget of its own. It is not
the process's global tracer provider. Both span processors run on
`tracing/provider.py::BATCH_LIMITS` (queue 2,048, batch 512, 5 s delay, 10 s export timeout), so no `OTEL_BSP_*`
variable changes them.

**Export** (`tracing/otlp.py`). Only while the switch is on. The endpoint is
`telemetry.traces_otlp_endpoint`, else `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, else
`OTEL_EXPORTER_OTLP_ENDPOINT` + `/v1/traces`; an LTS build ignores all three
(`edition_locks`, control `telemetry.otlp_hosts`). The URL must be `https://` unless
its host is loopback, and carries no userinfo, query or fragment. Headers follow
their endpoint's source: a config endpoint sends `traces_otlp_headers_secret`
(header → vault entry name, read with `SecretVault.get` at exporter build) and
`traces_otlp_headers_env` (header → variable), never the process-wide OTel header
variables; an environment endpoint sends `OTEL_EXPORTER_OTLP_TRACES_HEADERS`, else
`OTEL_EXPORTER_OTLP_HEADERS`. A header that cannot be read, or a config value that
is not an entry name (a literal), turns export off with one warning that names the
header and never a value or vault reference. The host passes the metrics signal's
policy path: `metrics/provider.py::trace_destination_permitted` at build
(`otlp_governance.governed_destinations`, SEL-audited) and `gate_trace_exporter` on
every export (`gate_exporter`, refused batches return `SpanExportResult.FAILURE`).
The first collector adds a second `BatchSpanProcessor` over `otlp.RemoteSpans`,
which drops `kirocrew.local.*` keys from spans and links and forwards to an
`OTLPSpanExporter` (http/protobuf, the `otlp` extra, 10 s timeout, its own
`requests.Session` with `max_redirects = 0`, so a 307/308 fails the export instead
of resending spans and headers to a host the gate never checked; built through
`metrics/otlp_session.export_session`, and with a no-op `auth` so `requests` never
reads `~/.netrc` for the collector's host). Header names, values and references are
checked against character sets and length bounds (no regex) that refuse anything
`requests` would refuse, and
`OTEL_EXPORTER_OTLP_*HEADERS` is parsed by `otlp._otel_env_headers`, not the SDK's
parser, because both of those log a rejected value verbatim. Behind that check,
the session (`otlp._export_session`) re-raises every `requests` error as the same
class with fixed text and replaces each response's reason phrase with the standard
one, so neither the SDK's failure log nor a collector echoing a header can put a
header value in a log line. Known limitation: a collector that echoes credentials
can cause them to appear in local logs. urllib3 logs a malformed response header
line verbatim, as a WARNING with its traceback, from inside the request, before
the session sees anything; closing that would need a process-wide filter on
urllib3's loggers, which every other HTTP client in the process shares, so it is
not done. The credential stays on this host and only a collector the operator
named can cause it. A config write swaps or clears that exporter without a new
thread; switched off, batches are dropped. A refused destination is retried on the
next write. The exit flush shuts the local processor down first.
`BatchProcessor` restarts both threads in every fork child; the sandbox probe runs
in a fresh interpreter, pinned with export on by
`test_the_sandbox_probe_stays_single_threaded_with_trace_export_on`.

**Where spans open.** `tracing/turns.py::traced` wraps the event stream in the two
functions every model turn passes through, `acp/session_provider_stream.py::stream` (bound as `AcpSessionProvider.stream`)
and `acp/client_turn.py::stream_events`, and hands the stream back untouched when
tracing is off. The tree, the same for every surface:

| Span | Parent | Carries |
|---|---|---|
| `invoke_agent <agent>` | none (the trace root), or the run it joins | correlation set, `gen_ai.agent.name`, model, spend, `error.type`; links when it roots several causes |
| `user.prompt` | turn | marker at prompt send |
| `chat` / `chat <model>` | turn | the turn's model work as one aggregate (`kirocrew.chat.aggregate`): model, spend, the three `langfuse.observation.*` keys |
| `execute_tool <tool>` | turn | `gen_ai.tool.name`, `kirocrew.tool_kind`, `kirocrew.tool_call_id`, `kirocrew.tool.outcome` |
| `turn.complete` | turn | marker at the stop reason, `kirocrew.stop_reason` |

Spend is `TurnUsage` from `EVENT_COMPLETE`, set on both `invoke_agent` and `chat`:
`kirocrew.usage.credits`, `kirocrew.usage.cost_usd`, `gen_ai.usage.input_tokens` /
`output_tokens` and `kirocrew.usage.model_calls`, each only when positive, plus
`kirocrew.usage.complete`. A turn that ends without `EVENT_COMPLETE` reads the
partial `last_prompt_stats` and is `complete=false`; a cancel is not an error.
`gen_ai.response.model` is the resolved id and never `auto`. `usage_details`
carries tokens when reported, else credits, never both.

**Tool spans** open and close in `metrics/tool_calls.py::note_tool_call_started` /
`record_tool_call_finished`, which both frame parsers call. A turn registers under
its ACP session id and the hook finds it by its scope, so one `toolCallId` in two
sessions is two spans. A start for a call that already ended (a `session/load`
replay) is dropped; a tool still open when its turn ends is ended with it. An MCP
call is named `mcp`, and so is any tool name spelled like an MCP one; with no
harness-authored name the tool kind stands in.

**Steps inside a turn.** Each is a child of the turn span and carries no spend.

| Span | Opened by | Carries |
|---|---|---|
| `kirocrew.step` | `TurnTrace.observe`: the first at the turn's start, the next at text after a tool group (the boundary the crew log derives in `chat_turn/stream_chunks.py`), the last ended with the turn | `kirocrew.step.index` (1-based), `kirocrew.step.derived=true` |
| `kirocrew.compaction` | `observe`, on this session's own `compaction_status` events (a fanned-out `runtime_global` frame is not the turn's): `started` to `completed`/`failed`, or zero-length at a result with no start seen | `kirocrew.compaction.outcome`; `failed` is an error |
| `kirocrew.approval` | `tracing/steps.py::approval_opened`/`approval_closed`, from the moment the prompt can be answered (`asked_now`, taken before a cancellable post) to its decision; a wait cancelled or failed with no answer is the host's (`policy`): the dashboard's `chat_turn/permission_prompt.py::_on_permission_prompt`, a channel's decider wait (`messaging/driver.py::TurnDriver._approve`), a sub-agent's tool prompt (`subagent_manager/run.py::_ApprovalPrompt`, under the child's own turn) and its spawn approval (`admission/pump.py`, under the parent's spawn tool span) | `kirocrew.approval.wait_ms`, `kirocrew.approval.decided_by` (`person`; `policy` when the host decided with no answer: undeliverable, no budget, cancelled, stopped; `timeout`; absent on a sub-agent tool prompt whose approver does not say who answered), `kirocrew.approval.outcome` (`approved`/`rejected`), `kirocrew.tool_call_id` |
| `kirocrew.steer` | `steps.steered`, zero-length: an interrupt where it is written (`acp/session_handle_steering.py::steer`, the funnel for kiro and Kiro Agent; `acp/client_turn_control.py::steer`), into the turn open on that ACP session; a sub-agent follow-up (`continuation.py::follow_up_run_impl`) into the run's open turn | `kirocrew.steer.mode` (`interrupt`, `follow_up`); never the text |

A tool the harness auto-approves never reaches Crew, so it has no approval span; nor
does a Crew policy that answers before a prompt is shown. The dashboard and channel
approvals find their turn through the root bound in the task that streams it.

**Queue wait and senders.** `SlotQueueRepository.queue_append` notes each entry's
append time in memory (`steps.note_queued`; not on the entry, whose dict shape is
compared wholesale). The drain (`queue_drain._start_next_queued_turn`) hands the
drained entries to the turn's task (`steps.drained`), and `bind_turn` takes them once
for a top-level turn: `kirocrew.queue.wait_ms`, from the oldest entry's append to the
drain, on the turn span only. A `session_send` or broadcast delivery
(`session_deliver._deliver_peer`, given the sender's session key by
`session_messaging.send_to_target`) names the sender's open `session_send` /
`session_broadcast` tool span, else its turn span: on the queued entry as
`meta.trace_sender` (`<trace id>:<span id>`), and in the context a turn started at once
copies. The receiving turn takes one link per sender. After a restart, entries keep
their senders and lose their wait.

**Workflow launch.** `pin_launcher` keeps the open `workflow_run` tool span (else the
launching turn), sets `kirocrew.launched_workflow_run_id` on it, and the run's anchor
links to it (`surfaces.root(links=)`); the run is a separate trace.

**Trace id.** `dashboard/chat_runner.py::_run_chat` binds `turn._recovery_turn_id`
through `dashboard/trace_binding.py::bind_turn` around the turn, and that id is the
trace id of each stream the same task opens; the n-th stream is `kirocrew.attempt=n`.
A task spawned inside the turn does not inherit it (the binding records its task), so
a background turn roots its own trace. A surface root (below) binds the turns of the
other engines; a turn none of them binds mints a random turn id per stream. A binding can instead name a run the turn joins
(`join=`, a `runs.RunRef`): the turn's spans then sit in that trace, under that run's
span, and wear the run root's `session.id`, while `kirocrew.turn_id` stays the turn's
own. Every span in a trace carries the root's `session.id`; a span's own session is
`kirocrew.session_key_hash`.

**Surface roots** (`tracing/surfaces.py`). Every engine that starts a turn outside
`_run_chat` opens the same root around it, `surfaces.root(trigger, ...)` or the
`surfaces.rooted(trigger)` decorator, so every root kind has one tree.
`kirocrew.trigger` is a closed vocabulary on every span of those turns:

| Trigger | Engine | Root |
|---|---|---|
| `channel` | `messaging/driver.py::TurnDriver.run`, plus `kirocrew.channel`: the renderer's `channel_type` when it is a channel namespace (`CHANNEL_SESSION_NAMESPACES`), so a reply in a dashboard-linked thread keeps its transport, else the session key's (`messaging/link.py::channel_namespace_of`) | the turn roots itself |
| `heartbeat` | `slack/gateway_runtime/heartbeat_turns.py`, each heartbeat task | the turn roots itself |
| `background` | `llm_helpers_parts/background_turns.py::run_bg_oneliner` and `background_turn` | the turn roots itself |
| `webhook` | `dashboard/handlers/hooks.py::_run_hook_inner` | the turn roots itself |
| `task` | `task_executor.py::execute_task` (one task-runner step) and `self_review` (its review turn) | the turn roots itself |
| `cron` | `cron_service/service/run_execution.py::_execute_with_timeout`, around the run's deadline | a run: anchor `cron <job kind>` keyed `(job id, marker_run)` with the root session `cron:<job id>`, the turns join it, `cron outcome <status>` with the roll-up |
| `workflow` | `workflows/runner.py::WorkflowRunner.run`, around the whole run | a run: anchor `workflow <name>` keyed `(run_id)` with the launching session as root session, phases and agent calls under it, `workflow outcome <status>` with the roll-up (below) |

Every prompt streamed inside one root is the next attempt of the same turn
(`kirocrew.attempt`), except where the engine starts a new turn with `turns.next_turn` (each
agent of a cron `agent_sequence`, so a sequence is several turns of one run), so a step's retries, a background one-liner's rejected-model
retry and a cron run's ACP and transient retries (which re-enter the callback) are
attempts 2 and on, not new traces. A script or command cron run streams no turn: the
root adds a `cron run <kind>` step span under the anchor, with
`kirocrew.run.status`, so the run has no `chat` span. The anchor is named by job kind,
never the job name; the job id is `kirocrew.cron.job_id` and the kind
`kirocrew.cron.job_kind`. A run's status is `finished`, `failed` (the callback raised
or recorded an error, or a deadline ended it), `cancelled` (a user cancel or shutdown)
or `skipped` (`run_never_started`: the payload never started). With fair admission on,
the dispatch runs in a task of its own, and `admitted_cron_dispatch` hands the root
to it (`turns.adopt_root`). A root opened inside another root bound in the
same task (a one-liner a dashboard turn awaits) owns its turns until it closes, then
the outer binding is back. Off, a root is one context-variable write.

**Inbound traceparent** (`tracing/inbound.py`). `telemetry.accept_traceparent`, default
`false`, read with the switch (`provider.accepts_traceparent()` never reads), lets a
service that calls Kiro Crew over HTTP put its turn in the caller's trace. Only two
routes read the header, `POST /v1/chat/completions` (`dashboard/openai_compat.py`) and
`POST /api/hooks/agent` (`dashboard/handlers/hooks.py`), and only after the caller has
authenticated, at the point the turn is about to start. `begin(headers)` binds nothing
unless the setting and tracing are both on and exactly one `traceparent` header was
sent; `ids.parse_traceparent` accepts only a version `00` value of 55 characters (four
`-` separated lowercase hex fields of 2, 32, 16 and 2 digits, the trace and parent ids
not all zero), and anything else is ignored with a debug line, never refused. The
sampled flag and `tracestate` are ignored: the gateway's own switch decides whether a
turn is recorded. `begin` mints the turn id, so the turn span's id
(`H(turn, turn_id, 1)`) is known before the turn runs, and the response carries
`traceparent` built from the caller's trace id and that span id, never an echo of the
request; the header names the first attempt, and nothing is sent with tracing off. The
turn takes the minted id through `claim_turn_id`, once: `dashboard/chat_turn/turn_entry.py::_turn_open`
for a dashboard turn, `surfaces.root` for a webhook turn that roots itself, and a
`/prompts get` expansion hands it on to the nested turn with `hand_back`, because the
outer turn returns before it binds a root and the nested one is the turn that produces
the reply. The bound turn joins the caller's span (`join_for`, a `runs.RunRef` of kind
`caller` that is never emitted as a span, with no root session, so the spans keep the
turn's own `session.id`) and `trace_binding.bind_turn` lets it override any join the
turn would otherwise take (a Bot or conductor round, a run); only the join is replaced,
so a conductor round's `rollup_key` stays and the round's roll-up still receives the
turn's spend. An attempt retried within the turn is another child of the caller's span
with the same `kirocrew.turn_id`. A turn that ends and queues a recovery turn is
different: the recovery turn mints its own turn id and runs outside the caller's trace.
Tests: `test/tracing/test_tracing_inbound.py`, `test_tracing_inbound_routes.py`,
`test/test_trace_inbound_prompt_expansion.py`.

**Workflow runs** (`tracing/workflows.py`). The `workflow` root above opens the anchor,
named by the script's `META["name"]`, and the outcome: `finished`, `failed` or
`cancelled`, from the run's own result. Between them:

- `phase <title>` per `phase_started`, read from its `phase_index` (the 1-based
  ordinal `EventStream` counts). It ends at the next phase or the run's end, because
  the DSL has no phase-end event, and carries `kirocrew.phase_index` and the roll-up
  of its calls. A parallel branch can open the next phase while another branch's call
  under this one still runs, so the span is exported once its last bound call is
  released (`release_agent`), still ending at the time the next phase began. The
  run's end exports the phase still open whatever is in flight; an earlier one waits
  for its calls, which the runner settles before the run ends.
- Each live `ctx.agent()` call is one turn under its phase (`bind_agent`, around the
  call's `agent_fn`, in the task that streams it). It is named
  `invoke_agent <phase>:<label>` (`<phase>:a<call_index>` when the script gives no
  `label=`, because the runner's fallback label is prompt text), carries
  `kirocrew.agent_id` (`a<call_index>`), and
  its schema re-asks are its attempts 2 and on. Its spend rolls up to its phase and
  to the run's outcome.
- A call replayed from a prior run's results (`replay_before`) streams no turn, so a
  resumed run emits no span for it. A rerun is a new `run_id`, so a new trace.
- A run authored from an intent (`start_from_intent`) has an `Authoring` phase first;
  the author's model turns are one call under it, `invoke_agent Authoring:author`,
  bound in the task the runner starts for the author.
- `WorkflowRunner.run_background` pins the launcher for the launching session
  (`pin_launcher`, by `turns.open_turn_of_session`) before the run is scheduled: its
  open `workflow_run` tool span, else the turn (see Workflow launch above).
- The completion turn: `workflow_startup`'s auto-turn starts it inside
  `delivering(run_id)`, or queues it with `meta.workflow_run_id`, which the queue
  drain hands over (`run_of`). `bind_turn` takes the run once (top-level turns
  only), joins its trace under the anchor and links to the launcher. It keeps its own
  `kirocrew.turn_id`. A retry of that turn (`_queue_recovery`) carries the same
  `meta.workflow_run_id` (`recovery_meta`, keyed by the turn id), so it joins the
  same run.

Every span of the run carries `kirocrew.workflow_run_id` and the launching session's
`session.id`; a run kind's outcome carries its anchor's keys. Names are script text:
collapsed to one line, passed whole through `validate_attrs`, then cut to 64
characters. Runs and launchers are kept in memory (the last
1,024), so after a restart a completion turn roots its own trace.

**Sub-agents** (`tracing/subagents.py`). The spawn gate
(`subagent_manager/admission/gate.py`) calls `pin_origin` on a spawn's first
admission pass, inside the parent's spawn tool call: it finds the parent's open turn
by its ACP session and keeps that turn's trace id, turn span id, the one open
`spawn_sub_agents` / `spawn_run` / `spawn_continue` tool span (the turn span when none
or several are open) and the trace's root session, keyed by the child's agent id.
`subagent_manager/run_lifecycle.py::_run_impl` binds each run with `bind_child`: a new
turn id under that spawn span, with `kirocrew.subagent_id` and
`kirocrew.parent_session_key_hash`. A blocking child ends inside its spawn span, which
then carries the children's roll-up; an async child runs on under a spawn span that
has already ended. A continuation (`conversation_key`) and a retry take the origin of
the run they continue, and are re-pinned under it, so their completion turn joins the
trace they ran in. A child moved onto a continuation trace still adds to its spawn
span's roll-up. Pins live in memory only: after a restart a child roots its
own trace.

**The completion turn.** `slack/gateway_runtime/subagent_injection.py` records which
runs each queued completion entry delivers (`note_delivery`, by queue id), the queue
drain hands the drained entries' runs to the turn's task (`delivered`), and
`bind_turn` takes them once (`take_causes`; a nested turn of the same task gets none).
A drain that delivers nothing clears the hand-over, so a turn never inherits causes an
earlier turn in the same task left untaken. A turn requeued by `_queue_recovery` (a
runtime death before output, say) delivers the same runs on its retry: the causes a
turn took are kept under its turn id, and `requeue` registers them under the retry's
queue id.
One run with a known origin: the turn joins its trace under the parent turn's span.
Several (a wave digest): the turn roots itself with one link per run, to that run's
last turn, or to its spawn span when none ended in this process.

**Run roots** (`tracing/runs.py`, RFC R2-R5), shared by every run kind:

| Helper | Does |
|---|---|
| `anchor` | emits a run's root as a zero-length span, ids `H(trace.<kind>, *key, cont)` / `H(<kind>, *key, cont)`; children parent to it by id, so nothing is held open |
| `outcome` | `<kind> outcome <status>` under the anchor, span id `H(<kind>.outcome, *key, cont, outcome_key)`, carrying a roll-up |
| `Rollup` | sums child turns' spend into `kirocrew.usage.{input_tokens,output_tokens,credits,cost_usd,turns}_total`, never `gen_ai.usage.*` |
| `segment` | where a run's next child goes: once its trace holds `SPAN_BUDGET` (2,000) spans or is `AGE_BUDGET_SECS` (6 days) old, a `<name> (cont N)` anchor in a new trace that links back, and every later child of the run goes there |

Span counts per trace are kept by `provider.start_span` in this process (bounded,
lost on restart). Anchors carry `kirocrew.run.kind`, `kirocrew.run.continuation` and,
on an outcome, `kirocrew.run.status`.

**Crew attributes** (`tracing/crew.py`). A dashboard turn on a conductor mode or Bot
conductor, or on one of their workers, nested `/prompts get` turns included, carries `kirocrew.crew.root` (hashed root slot
key), `kirocrew.crew.root_kind` (`conductor_mode` or `mate`) and, for a worker,
`kirocrew.crew.dispatcher` (hashed). The stamps come from
`crew_mode.live_stamp_rows`, the slot list's own rule, with no I/O. A worker bound to
a work item also carries `kirocrew.work.item_id`, `kirocrew.work.round` and
`kirocrew.work.conductor_hash`, read from the work ledger binding on a worker thread
before the turn binds. No goal, title, acceptance or other ledger text.

**Conductor mode rounds** (`tracing/work.py`). With `telemetry.traces_conductor_mode` `run`
(default), one round of a conductor's board (conductor mode or Bot) is one trace: a
`conductor_mode round N` anchor keyed `(conductor ledger key, goal key, round)`, where the goal
key is the header's `goal_id` (minted with the board and by each `new_goal`) or
`<generation>.<goal_items_base>` on a header from before it. The conductor's turns join
the anchor; each item open in the round has a `work_item <item id>` anchor under it,
keyed `(item id, generation, goal key, round)`, and its worker's turns join that; a turn
taken once the item's `closed_at` is at or before the current round's `round_started_at`
(both whole seconds) roots itself, as no later round re-emits a closed item. A
round's anchor links to the previous round's. `bind_turn` finds the anchor by reading
the board header (the worker's through its binding) on a worker thread, so nothing is
kept open and a restart re-derives the same ids; a turn a delivered run joins (a
sub-agent or workflow completion) keeps that join, and its spend goes to the round's
or item's roll-up all the same, the one roll-up that sums it (a conductor turn that
ends after its round advanced finds the round's roll-up closed, as any turn does).
Anchors are written
only by the ledger write
that brings their key into being, so nothing is written twice: the board's first
write, a goal write that changes the goal key or the round (it re-emits each item
still open under the new round, and ends the old round `conductor_mode outcome advanced`), and
an item's create. A `close` writes `work_item outcome <state>` with
`kirocrew.work.verdict`, `kirocrew.work.fails` and the item's roll-up. A round ends
once, at the goal write that moves the board on: `conductor_mode outcome closed` when no item is
open, `conductor_mode outcome advanced` when items carry over, with the conductor turns'
roll-up. Both outcome markers wait until the acting turn has ended
(`turns.after_turn`), so that turn's spend is in them. A write span sits in its acting
turn only when that turn is in the write's round trace; otherwise (the turn that opens
a round was bound before it) it goes under the item's or round's anchor with a link to
the turn. A round past its span budget or six days old (R5; its age is read from the
header's `round_started_at`, so it holds across a restart) moves to a `(cont N)` trace;
each item's anchor is emitted again under it, once per process, on first use. A round's
roll-up is keyed by its first anchor and an item's by the item itself, so an outcome
sums the whole run, round changes and rollovers included. Not covered: a board whose round began
while tracing was off has no anchor until its next round; a worker turn still streaming
when its item closes adds nothing to that item's roll-up; a goal's last round has no
round outcome, and keeps its roll-up entry, until a goal write moves the board on (the
ledger has no "goal finished" action). With `turn`, there are no
anchors and every turn roots itself.

**Ledger writes.** Every write whose `work/recorded` entry landed gets one
`kirocrew.work.<action>` span (`report` from a worker), from the routes that append it:
`_record_conductor_write` (every conductor action, remote and hand-back ones
included), the worker report, a remote crew's report, and a person's steer. Where it
sits is described above for `run` mode; with `turn`, it is in the acting turn, and
with none (a steer, a peer's report) alone in a trace of its own. It
carries ids, closed-vocabulary values and counts only: `kirocrew.work.action`,
`actor`, `item_id`, `round`, `generation`, `goal_id`, `state`, `verdict`, `fails`,
and on a report `status`, `reason` and the `pr` number. Never the goal, a title,
acceptance, decision, summary or artifact text.

**Reports, wakes and board health** (`tracing/work.py`). A worker report that never
reached its item (`undelivered_call_watch.record_undelivered_call`) is a
`kirocrew.work.report_undelivered` span under its item. A turn the conductor's
work-ledger watch delivers runs inside `work.patrol_turn`
(`slack/gateway_runtime/nudge_dashboard_fire.py`), which sets a one-shot mark the first
turn to bind claims: the mark follows the turn into the task fair admission runs it in,
and the turn's queue hand-off (`chat_turn/queue_cycle._hand_off_queue`) spends a mark it
never claimed (refused or cancelled before binding, or bound with tracing off), so a
queued turn it hands off to is not a patrol turn. `bind_turn` gives the patrol turn one link
per report span and undelivered event written on its board since the last such turn
(at most 64, the newest), so a wake that answers a batch names each report. The report
and worker-creation links are taken after the awaited crew reads, immediately before
root binding with no await between: a cancelled read leaves the links pending and the
patrol mark unclaimed. An ordinary read failure still binds and takes the links.
The worker report route queues its span's link after the authoritative record lands
and before the worker mirror append, but the board copy's eager publication can
still start a wake that binds during the trace call's thread hop and misses the link,
leaving it for the next patrol turn until a post-append, pre-publication hook closes
that window. A wake
steered into a turn already running adds no links (a span's links are fixed at its
start); those wait for the next patrol turn. A whole-board `work_ledger_read`, or
one filtered to `state=open` alone (the patrol's read: the counts are over open
items, which it keeps), puts counts on the reading turn's span: `kirocrew.work.open_items`, `stale_items`,
`orphaned_items`, `pending_overdue_items` and `undelivered_items`, the read's own
derived flags.

**Sessions** (`tracing/workers.py`). A `session_create` or `session_fork` the dashboard
serves (`work_dispatch` creates through the same route) is a `kirocrew.session.create`
/ `kirocrew.session.fork` span in the calling turn, and the new session's first traced
turn links to it once. A handoff is a `kirocrew.session.manager_change` span in the
calling turn, and a close's hand-back (`session_handoff.hand_back_on_close`) one per
session moved, each in a trace of its own. They carry `kirocrew.session.op` and keyed
hashes of the target, previous and new manager session keys
(`kirocrew.session.target_hash`, `previous_manager_hash`, `manager_hash`), never a title.
An adopt or release changes only the tree edge, so it is a
`kirocrew.session.parent_change` span with `kirocrew.session.op`,
`kirocrew.session.target_hash`, `kirocrew.session.previous_parent_hash` and
`kirocrew.session.parent_hash`, never the manager pair. A missing parent is omitted
(release has no new parent). Both kinds sit in the calling turn when one is traced,
otherwise in a trace of their own; they share one per-turn-attempt move counter.
A create outside a traced turn records nothing, and pending first-turn links are in
memory only.

**Deterministic ids** (`tracing/ids.py`, vectors in
`test/fixtures/tracing/id_conformance.json`):
`H(kind, p1..pn) = sha256("kirocrew.v1|" + ns + "|" + kind + "|" + esc(p1) + ... )`,
`esc` maps `%` to `%25` and `|` to `%7C`; a span id is the first 16 hex (the next 16
when those are zero), a run trace id the first 32 hex of `H("trace." + kind, ...)`.
`ns` is a random 128-bit namespace minted once at `<data home>/traces/namespace`.
A turn's trace id is the turn id itself when it is 32 hex, else
`H(trace.turn, turn_id)`.

| Span | span id inputs |
|---|---|
| `invoke_agent` | `turn, turn_id, attempt` |
| `chat`, `user.prompt`, `turn.complete` | that kind, `turn_id, attempt` |
| `execute_tool` | `tool, acp_session_id, tool_call_id` |
| `kirocrew.step`, `kirocrew.compaction`, `kirocrew.steer` | `step` / `compaction` / `steer`, `turn_id, attempt, n` (n counts that kind in the turn from 1) |
| `kirocrew.approval` | `approval, acp_session_id, tool_call_id` (the request id when there is none); a spawn approval `approval, subagent_id, request_id` |
| sub-agent `invoke_agent` | `turn, turn_id, attempt`, in the parent's trace under its spawn span |
| run anchor (`subagent`, `cron`, `workflow`) | `<kind>, *key, cont`; trace `trace.<kind>, *key, cont` |
| `<kind> outcome <status>` | `<kind>.outcome, *key, cont, outcome_key` |
| `cron run <kind>` step | `cron.step, *key, cont, run <kind>` |
| `phase <title>` | `workflow.phase, run_id, cont, phase_index` |
| workflow `invoke_agent` | `turn, turn_id, attempt`, turn id `H(workflow.agent, run_id, agent_id)`, under its phase |
| `conductor_mode round N` | `conductor_mode, conductor, goal key, round, cont`; trace `trace.conductor_mode`, the same inputs |
| `work_item <item id>` | `work_item, item id, generation, goal key, round, 1`, in its round's trace |
| `kirocrew.work.<action>` | `work, conductor, item id, action, event id`; `goal`: `work.goal, conductor, generation, goal_version`; alone, the trace is `trace.<the same>` |
| `kirocrew.work.report_undelivered` | `work, conductor, item id, report_undelivered, at` |
| `kirocrew.session.create` / `.fork` | `session.<op>, turn_id, attempt, target slot`, in the calling turn's trace |
| `kirocrew.session.manager_change` (handoff / hand-back) | in a turn: `session.manager_change, turn_id, attempt, ordinal, op, target, previous, manager`; alone (a close's hand-back): `session.manager_change, op, target, previous, manager`, trace `trace.<the same>` |
| `kirocrew.session.parent_change` (adopt / release) | in a turn: `session.parent_change, turn_id, attempt, ordinal, op, target, previous, parent`; alone: `session.parent_change, op, target, previous, parent`, trace `trace.<the same>` |

Manager and parent changes share the ordinal, counting all moves in the turn attempt
from 1. It is stored on the turn, so replaying the same moves re-derives the same ids.

**Correlation and the allowlist** (`tracing/correlation.py`). `ALLOWED_KEYS` is the
whole attribute vocabulary; anything else is dropped. Ids follow the hook
contract with a `kirocrew.` prefix: `kirocrew.turn_id`, `kirocrew.acp_session_id`,
`kirocrew.tool_call_id`, `kirocrew.subagent_id`, `kirocrew.work.item_id`,
`kirocrew.cron.job_id`, `kirocrew.workflow_run_id`, `kirocrew.launched_workflow_run_id`
and `kirocrew.agent_id` raw;
`kirocrew.parent_session_key_hash`, `kirocrew.crew.root`, `kirocrew.crew.dispatcher`
and `kirocrew.work.conductor_hash` hashed like the session key; `kirocrew.session_key_hash` and `session.id` a
keyed HMAC-SHA256 (32 hex) under `SecretVault.derive_subkey("trace-correlation")`;
the raw key under `kirocrew.local.session_key`, which only the local sink may keep.
Ids are shape-checked rather than run through `validate_attrs`, whose entropy test
would blank a backend's random tool call ids; every other string goes through
`validate_attrs`. Never on a span: prompt or completion text, tool arguments or
output, file paths, MCP server or tool names, exception messages, span events.

### Abnormal turn log (`tracing/turn_anomalies.py`)

Always on and independent of `telemetry.traces_enabled`. `watched` wraps the same
two stream functions as `traced` and times the turn from Crew's side: start, first
event, first model output (text, thought or tool call), the longest silence while
no tool runs and no user ask is open, and the end. A frame the shared runtime
fanned out to every session on its process (`runtime_global`: the sub-agent
roster, or an ownerless compaction, clear, agent-switch or steer echo) names no
owner, so for every recipient, the session it came from included, it neither ends
a silence nor counts as the turn's first event or in its event count. An MCP
registration frame is read whatever that flag says, since it also marks a lone
session's own sessionless frame. A normal turn writes nothing. A
turn logs one WARNING line, `turn-anomaly <json>`, when its first
output took over `FIRST_OUTPUT_SLOW_SECS` (30 s) or never came on a turn that ran
that long, its first output came in time but its first visible output (a text chunk
with more than whitespace, or a tool call; a thought does not count) took over that
or never came on a turn that ran that long (`slow_first_visible`), its longest model silence was over `MODEL_GAP_SLOW_SECS` (60 s), the
stream carried a `retry_wait` status, a model fallback or an MCP start failure, it
stopped on `timeout`, `stale_recover` or an `error:` reason, or the stream raised.
A watchdog completion carrying `stale_idle_secs` adds `stale_turn_end` to the
reasons and records the idle duration, without changing its `end_turn` stop reason.
A turn streamed inside `turn_anomalies.nobody_waits()`, in the task that entered it,
never gets `slow_first_visible`, because no person waits on its reply; every other
reason still applies to it. `background_turn` enters it around its caller's block
(memory consolidation, its judges, channel chat titles). A background one-liner
(`run_bg_oneliner`: dashboard chat titles, session summaries) does not, since a person
can wait on one (a session summary they asked for), so it keeps the reason. The mark is
read once as the turn's stream opens. A
line holds the session key, backend, model, the reasons, the timings in seconds,
event and tool-call counts (`first_output_s` counts a thought, `first_visible_s`
does not), notice counts, the stop reason and the exception class
name; never prompt text, tool data or an exception message. The line goes through
the normal logger, so in the gateway it lands in `gateway.log` (`grep turn-anomaly`
finds it), and that log's own rollover and owner-only mode bound and guard it; the
diagnostics bundle carries it with `gateway.log` when logs are included. One session
writes at most 5 lines a minute; its next line after that carries `suppressed: <n>`.
Tests: `test/tracing/test_turn_anomalies.py`.

A dashboard turn's preparation, the part before its stream opens, is outside
`watched`. `kiro_crew/turn_timing.py` keeps its per-turn record for every
top-level turn (the TTFT histogram's population) and every turn that carries a
monitor completion hook (`origin: "monitor"`; a structured monitor wake runs at
`_prompt_depth=1` in its own task) whether or not `KIROCREW_TURN_TIMING=1` is
set; the flag only adds the
per-turn INFO line. A nested `/prompts get` turn has no record of its own; its
stream opening is marked on its outer turn's record (`turn_timing.mark_hidden`),
because it streams that turn's reply. When the time from the record's start to
the stream opening, or to the turn's end for a turn that never opened one
(refused, stopped, failed, or cancelled by a gateway shutdown; a killed process
writes nothing), reaches `SLOW_PREPARATION_SECS` (60 s), `emit` writes one
`turn-anomaly` line through the same writer and per-slot rate limit with
`stage: "preparation"`, `reasons: ["slow_preparation"]`, the slot, the origin,
the outcome, `reached_provider`,
`preparation_s`, and `spans_s`, `waits_s` and `phases_s`: every span, start-gate
wait and provider start phase the turn reached, in seconds. `spans_s` is keyed
by each `turn_timing._SPANS` field without its `_ms` suffix, `waits_s` by each
recorded wait field without its `_ms` suffix, and `phases_s` by each phase name
as `turn_timing.phase` recorded it (such as `spawn_init`). The spans from
`dispatch_prep_ms` to `build_finish_ms` (`build_admission_ms`, `replay_ms`,
`inputs_ms`, `prewarm_ms` and `context_build_ms` between them) split
`build_prompt_ms`, so the line names the step a stalled turn waited in. Tests: `test/test_turn_timing.py`.

With the runtime fabric on, `kiro_crew/turn_timing_fabric.py` appends its own
fields to the `KIROCREW_TURN_TIMING=1` line, after main's (its module docstring
lists them). Its `tools` field is a sample, not a count of the turn's tool calls:
it names at most 16 calls (`_MAX_TOOLS`), only those announced before the line is
written at the turn's first text or thinking chunk, and `tools_dropped` counts
the calls announced in that window once 16 were held. A call after the line is in
neither, so neither field is a denominator for a turn's tool calls; a per-call
record is not kept. `start_place_wait_ms` is the turn's waits for a start place
(runtime-ownership.md, "A founding priced on the agent budget's room").
`turn_order_wait_ms` is the turn's wait for its place in the order of its engine
(session.md, "Turns sent to one engine together are prepared one after another").
Only a turn that waited has it, and `admit_prelude_ms` counts that time too.
Tests: `test/test_turn_timing_probe.py`.

## Circular-import rule

`metrics/provider.py` imports `config.loader` at module top; call sites reached
from inside `config.loader`'s import chain (e.g. `acp/client_start.py`) MUST import
`get_recorder` lazily (inside the function) so the provider is never loaded
during that chain.

## Anonymous outbound telemetry (`beacon.py`, `apps/install_receipt.py`)

There are now **five independent** telemetry paths. Keep them straight:

| Path | Purpose | Data | Egress | Switch |
|------|---------|------|--------|--------|
| OTEL metrics (`metrics/`) | Ops observability and product usage | DELTA histograms / counters / gauges | Local JSONL always; the `PRODUCT_METRICS` subset to the built-in `kiro-telemetry` destination (not in an LTS build or on CI); an operator's own OTLP collector only after an explicit opt-in | `telemetry.enabled` (**on**) |
| Token row store (`usage/tokens/`; derived per-day tables in `usage/tokens-derived/`) | Cost + context analytics | One row per model-spending turn | **Never** | always on |
| Injection receipts (`usage/injections/`) | Lesson precision scoring | One line per admitted turn that rendered a lesson tier: memory keys and counts, no text | **Never** | always on; skipped for incognito and temporary sessions |
| **Beacon (`beacon.py`)** | **Product analytics** | One anonymous ping per install per day | **Yes — to the Kiro Crew endpoint** | `telemetry.beacon_enabled` (**on**) |
| **Install receipt (`apps/install_receipt.py`)** | **Official app adoption** | One anonymous receipt after a successful official-catalog install/update | **Yes — to the same endpoint** | `telemetry.beacon_enabled` (**on**) |

`src/kiro_crew/beacon.py`, tests `test/test_beacon.py`. Fired from
`slack/gateway_runtime/process_entry.py::run_gateway` on a **detached daemon thread** (never awaited —
a 5s blocking `urllib` call must not delay boot or pin interpreter exit), and
skipped entirely under `--test-mode` so the offline E2E gate cannot egress.

### Why it is NOT part of the OTEL trunk

Four independently disqualifying reasons — do **not** "consolidate" them later:

1. **The privacy guardrail eats the payload.** `MetricsRecorder._guard()` runs
   every attribute through `schema.redact()`. A 64-char sha256 install id
   becomes `"[REDACTED]"` (40+-hex rule), so DAU would silently compute as 1.
   Ids that merely *survive* redaction are no better: `schema.py` mandates
   low-cardinality enum-like values and the instrument cache never evicts, so a
   per-machine id is precisely the "cardinality bomb" that contract prevents.
2. **OTLP egress is an extra.** `opentelemetry-exporter-otlp-proto-http` ships
   in `kirocrew[otlp]`, not the default dependency set, so a beacon riding it
   would measure only users who installed an optional extra.
3. **The two switches mean different things.** `telemetry.enabled` is local
   recording (plus the aggregated `PRODUCT_METRICS` export); `telemetry.beacon_enabled`
   is the anonymous heartbeat. Hanging the heartbeat off `telemetry.enabled`
   would make one switch stand for both, and a person who turns recording off
   would also lose the separate heartbeat choice, or the reverse.
4. **Shape mismatch.** OTEL carries pre-aggregated data points; DAU needs one
   row per install per day deduped at query time. Aggregating away the id makes
   DAU uncomputable.

The one thing it *does* share is the atomic create-once file pattern from
`handlers_system.py::_get_telemetry_salt` (`os.link`, owner-only mode,
in-memory fallback).

### What `DailyActiveInstances` means (and does not)

The metric is **`DailyActiveInstances`** — deliberately not "DAU" and not
"Installations". The distinction matters because it is easy to misread the number:

- It measures **activity, not installs.** The `install_id` is a *persistent
  identity* generated once at first run, not a per-install event counter. A copy
  that runs on ten days contributes to ten daily buckets with the same id;
  `COUNT(DISTINCT install_id)` **per day** therefore answers "how many copies ran
  today". Install *volume* is a separate metric (`NewInstallations`, from the
  `first_seen` bit, plus model-CDN first-fetch).
- It is **not DAU**, because the denominator is not a person and cannot be. There
  is no account system — only a random per-data-home id — so one operator on
  three machines counts as **3**, and three people sharing one machine count as
  **1**. Calling it DAU would invite the reader to treat "14" as 14 people.
- The over-count is **larger here than for a typical CLI**: Kiro Crew supports
  pods, worktree previews, and `KIROCREW_HOME` overrides, so one person on one
  machine easily has several data homes. Dev homes and CI are suppressed, but a
  user's own pods are not.

`Instance` is the honest middle: it names a *running thing* (not the act of
installing) without claiming to have resolved it to a human.

### The five fields (a fixed allowlist)

`payload()` is the only producer; there is no caller-supplied field, so the
shape cannot be widened from a call site.

| Field | Example | Why |
|-------|---------|-----|
| `id` | 32-char hex | Random UUID4. Dedup key for `COUNT(DISTINCT)`. |
| `v` | `0.1.2` | Version adoption. **Release only** — every build stamp is stripped by `release()`. |
| `py` | `3.12` | **Minor only.** Answers "when can the floor move off 3.10". |
| `dist` | `dmg` | Which install path users take. Clamped to a fixed set. Baked at build time (see below). |
| `first_seen` | `1`/`0` | One bit → new-install and "launched once, never again" rate. |

#### Four fields were REMOVED — do not re-add them

`chan` (release channel), `os`, `arch` and `gov` (governance posture) were part of
this payload and are gone. Each was individually low-cardinality and individually
defensible; the problem was **collective**. The install id is stable, so every
attribute on the request is correlated with every other, and channel + OS +
architecture + governance posture together partition the population far more
finely than any one of them suggests — a nightly, ARM, governed-and-verified
install is a small crowd to hide in even though no single field is identifying.

So the rule for this payload is not "is this value low-cardinality?" but **"how
much smaller does this make the crowd this install hides in?"** For all four the
answer was "too much for what it bought":

- **`chan`** — a nightly install is a small population by definition, which is
  exactly what makes it identifying when paired with a stable id. **This one is a
  real capability loss, not a relocation:** `release()` strips the prerelease label,
  so a nightly `0.1.2-nightly.<stamp>` and a stable `0.1.2` both send `v=0.1.2` and
  are indistinguishable on the wire. Channel-split adoption is no longer answerable
  from the beacon. It remains observable from the release feeds / CDN fetch counts
  (`feed/<channel>/latest-cli.json`), which are per-artifact and carry no install
  id — a better source for that question anyway.
- **`os` / `arch`** — the platform mix is answerable from download/CDN telemetry,
  which is per-artifact and carries no install id at all: a strictly better source
  for the same question.
- **`gov`** — governance adoption is an enterprise-fleet question, and a fleet
  operator knows their own posture. Correlating it with a stable id bought a
  number nobody was blocked on.

The client is authoritative: `beacon._fields()` returns exactly four keys (plus
`id`) and `test/test_beacon.py` asserts the key set, so a re-addition fails a test
rather than shipping quietly. `website/src/test/PrivacyPanel.test.tsx` asserts the
four names are **absent** from the user-facing disclosure for the same reason.

**Historical rows keep the old params.** Log lines already in S3 carry
`chan`/`os`/`arch`/`gov` forever, and un-upgraded clients keep sending them until
they update. That is harmless — the aggregator simply no longer reads them, so the
fields age out of the analysis without a migration.

#### Why `dist` is baked into the artifact

`dist` answers "which install path do users actually take", so it has to describe
the **artifact**, not the environment the artifact happens to run in.

Resolution order is **baked module → env var → `"source"`**:

1. `kiro_crew/_build_info.py`, generated by `scripts/stamp-distribution.sh` and
   written by each packaging path. Authoritative because it ships inside the
   artifact and a running install cannot change it. Imported once at module
   import into `beacon._BAKED_DISTRIBUTION` (an optional-dependency
   `try/except ImportError`, since the module exists only in a packaged
   artifact); that binding is also the seam tests patch, because writing a real
   file into the installed package is process-wide shared state that races under
   the default `-n auto`.
2. `KIROCREW_DISTRIBUTION`, kept as a build/test override.
3. `DEFAULT_DISTRIBUTION` (`"source"`), the correct answer for a git checkout,
   where the module is absent (and gitignored, so it is never committed).

The env var is deliberately the *weaker* source. It is inherited by every child
process and settable by anyone with a shell, so a stray export in a profile would
relabel that host's daily count. An unknown baked value falls through to the env
var rather than going on the wire, so a bad stamp can never emit an unclamped
value.

| Path | Where it stamps | Value |
|---|---|---|
| Wheel | `.github/workflows/build-wheel.yml`, before `python -m build` | `wheel` |
| macOS desktop | `packaging/build-desktop.sh` → `build_backend` | `dmg` |
| Linux desktop | `packaging/build-desktop.sh` → `build_backend` (re-stamped per `LINUX_TARGET_DISTS` target) | `appimage`, `deb`, `rpm` |
| Windows desktop | `packaging/build-desktop.sh` → `build_backend` | `nsis` |
| Container | `docker/Dockerfile`, after the wheel install | `docker` |
| Git checkout | nothing | `source` |

Three non-obvious constraints:

- The desktop stamp writes into the **installed** tree inside each backend
  bundle, not the repo. A universal macOS build produces two backends and both
  must carry it, and stamping `$ROOT` would leave the module in a developer's
  checkout.
- The container **re-stamps after installing the wheel**. The wheel it installs
  is already stamped `wheel`, so without the overwrite every container reports
  the wheel channel. It overwrites the module rather than setting the env var,
  because the baked value outranks the env var by design.
- The value is derived from the electron-builder **target**, not the host OS
  (`mac.target: dmg`, the Linux AppImage/deb/rpm targets, `win.target: nsis`). A Linux host
  also builds wheels, so branching on the host would mislabel them. The stamp is
  read by more than the beacon: `platform/update_capability.py` keys the
  externally-managed classes on it, so a desktop artifact that carries the wrong
  value is offered the CLI release feed and the wheel installer command.

The three tests that execute `stamp-distribution.sh` skip when bash cannot run
it, probed by actually invoking the script rather than by `shutil.which("bash")`:
Windows resolves that name to a WSL launcher stub which then fails and cannot
see a Windows path. `test_stamp_script_exists` is asserted unconditionally so a
deleted script still fails on a host without bash.

`test/test_beacon.py::TestDistributionStamp` pins the precedence, the clamp, the
gitignore entry, and that the script accepts every `KNOWN_DISTRIBUTIONS` value,
so adding a channel to the frozenset without teaching the script fails a test
instead of failing at release time.

#### Why `v` is clamped

`__version__` is **not** low-cardinality in the field. Dev and nightly builds
carry a per-build timestamp (`0.1.2-nightly.20260731t065756`,
`0.1.2.dev20260731065756`), so sending it raw both fingerprints and misleads:

* **It fragmented the one number the field exists to produce.** A real
  57-install `0.1.2` population reported as 35 plus a fringe of one-install
  series — which reads as adoption decay when nothing changed.
* **It was silently lossy.** The aggregator caps each breakdown at
  `BREAKDOWN_LIMIT` (25) per day. Past that, real low-install releases fall
  below the cut and vanish from **both** CloudWatch and the permanent rollup —
  and a long-tail release is exactly the one you most need to know is still
  running. The limit now queries `LIMIT+1` and **reports** truncation (log line
  plus a `truncated` key in the invocation result) instead of dropping quietly.
* **It was a fingerprint.** A near-unique per-build value combined with a stable
  install id picks out individual machines, which is precisely the correlated-
  attribute hazard the rest of the allowlist is designed to avoid.

The channel is **discarded**, not moved to a field of its own (see "Four fields
were REMOVED" above). `beacon.channel()` and its markers are deleted along with
it, so there is no dormant helper for a future call site to re-wire.

**Normalized on both sides.** `release()` clamps at the client, but a client only
stops sending raw stamps once it **upgrades**, and rows already in S3 keep them
forever. So the aggregator derives `v` from the raw `v` param in SQL
(`_VERSION_EXPR`) as well. That makes the metric correct for pre-clamp clients and
means re-aggregating a historical day yields the clean value. An unparseable stamp
becomes the single bounded bucket `unknown`, never a new metric.

**Anti-fingerprinting is a design constraint, not a side effect.** Every value
is a low-cardinality constant or coarse bucket, because the id is stable and
attributes on the same request are therefore correlated: enough precise
attributes (exact patch level, CPU count, RAM, timezone, uptime) would combine
into a quasi-unique identifier even though each is individually "anonymous".
Do not add precise numeric or high-cardinality fields.

**Never sent:** prompts, model output, file contents, paths, repo names,
credentials, hostname, username, IP. Notably it does **not** reuse
`handlers_system._get_owner_hash()` — that is `HMAC(salt, hostname + ":" +
username)`; it stays local-only, and sending it would change its character.

### Fail-open is the load-bearing contract

**No beacon failure may ever block, delay, or surface an error in a user action.**
A telemetry path that can fail a turn is worse than no telemetry, so this is
enforced structurally, not by care:

- **Boot is never delayed.** `run_gateway` starts `beacon.send` on a *detached
  daemon* thread and never joins or awaits it. Measured cost to the boot path
  with a beacon hanging 30s: **0.08 ms** (the thread spawn). `daemon=True` also
  means it cannot pin interpreter exit. `TestFailOpen` pins both, plus a source
  assertion against a refactor to `await asyncio.to_thread(...)`, which would
  silently reintroduce up to `HTTP_TIMEOUT_SECS` of boot delay.
- **Every failure returns `False` silently.** Verified across ten real modes:
  DNS failure, connection refused, TLS handshake failure, HTTP 500, HTTP 403
  (corporate block), socket timeout, captive-portal garbage bytes, malformed
  URL, network-unreachable, and disk-full on the stamp write.
- **Both filesystem probes are inside the guard.** `should_send()` and
  `payload()` touch the data home, so they run *inside* `send()`'s `try` — an
  unwritable home raises `PermissionError` from `config_dir()`, and a container
  whose UID has no passwd entry makes `Path.home()` raise **`RuntimeError`**
  (not `OSError`). Both are caught; the documented in-memory-id fallback is what
  engages.
- **`http.client.HTTPException` is named explicitly** in the except tuple: it
  subclasses `Exception` directly, so it is neither `OSError` nor `ValueError`.
  Without it, `http.client.InvalidURL` / `BadStatusLine` escaped into the daemon
  thread and `threading.excepthook` printed a traceback to gateway stderr on
  every boot.
- **Even an unexpected exception class is contained** — it dies inside the daemon
  thread and the main thread is unaffected.
- **`status()` never tracebacks.** A diagnostic has to be readable precisely when
  something is broken, so its probes are guarded too.

The one thing deliberately *not* swallowed is a stamp-write failure's
consequence: `_mark_sent()` runs only after a delivered request, so a failed send
retries later rather than silently losing the day.

### Default-ON with six suppressions

`telemetry.beacon_enabled` defaults **true** and gates the repo's only default-on
egress family: the heartbeat and official-app install receipts.
`telemetry_permitted()` suppresses both when `DO_NOT_TRACK` (reason code
`do_not_track`) or `KIROCREW_TELEMETRY_DISABLED` (`env_opt_out`) is truthy, an enterprise **governance ceiling** pins `capabilities.telemetry` off or an LTS build's edition lock holds it off (both `governance`),
the config toggle is false, the process looks like **CI**, `KIROCREW_HOME` is
**non-default** (dev home / pod / worktree preview). Nothing waits for an
acknowledgement: the first heartbeat goes at the first boot that passes these, and
`dashboard.privacy_acked`, which earlier builds wrote, is no longer read.
`beacon.should_send()` adds the heartbeat-only daily throttle; receipts are
event-based and do not use it.

Each suppression carries a stable `Verdict.code` from `beacon.REASONS` alongside the
English `reason`, so the dashboard can translate the outcome instead of printing an
operator diagnostic.

### Enterprise opt-out: the `capabilities.telemetry` governance scope

The Settings toggle, the CLI and the env var are all **operator** controls: a user
on the machine can flip any of them, and so can the agent for the first two. A
managed fleet often may not egress to a vendor endpoint at all, which needs a
control the running app **cannot** undo. That is the `capabilities.telemetry`
`SCOPE_CATALOG` capability row (`capability_default=True`, so policy-absence keeps
the documented default-on behavior for standalone users).

It is read from the trust-root `security_policy.json`, which lives in
`security._SENSITIVE_HOME_DIRS` (defined in `security/paths_lists.py`). The agent cannot
rewrite its own ceiling: the sandbox mounts the file read-only, and it stays readable
on purpose because `boot_platform()` resolves the ceiling inside the sandbox; only an
enforced harness's child has it withheld (see [security](security.md#os-level-sandbox-sandboxpy)). That is what makes this enterprise-*pinnable* where a `config.json` field
would only be a suggestion. Authoring is a normal capability block:

```json
{"version": 1, "boot": {"fail_closed": true},
 "capabilities": {"telemetry": {"enabled": false}}}
```

Enforced at **four** chokepoints — one send gate plus **every** write path to
`telemetry.beacon_enabled`, because any one alone is a half-control:

| Chokepoint | Behavior when pinned |
|---|---|
| `beacon.should_send()` | Refuses the send, reason `disabled by governance policy (capabilities.telemetry)` — ranked **above** the config flag so a managed host reports the policy, not the local value |
| `PATCH /api/config/kirocrew` | **403** on `telemetry.beacon_enabled=true`; writing `false` is always allowed (tightest-wins — a narrower local choice composes with the ceiling) |
| `kirocrew telemetry enable` | Exits **1** without writing config.json; `disable` still works |
| `kirocrew config set [--local] telemetry.beacon_enabled true` | Exits **1** without writing. Easy to miss: the *generic* setter reaches the same key, and `--local` writes `config.local.json`, which takes **precedence** over the base file — so leaving it ungated would make it the one remaining way to store `true` on a pinned host |

**Adding a fifth write path means adding a fifth gate.** The rule is that no path
may leave a pinned host storing `true`; `test_beacon.py::TestGenericConfigSetterIsGated`
and `test_config_patch.py` pin the existing ones.

Without the write refusals a pinned host could sit storing `beacon_enabled: true`
behind a toggle that does nothing — the same false-promise-on-a-privacy-control
failure the overlay check already guards against.

**Level-1 POLICY only.** The probe requires `layer == "policy"`, so a Level-2
*profile* pinning `capabilities.telemetry` does not suppress the beacon: the probe
runs from the boot thread with no session, and a bare not-permitted test would read
a transient deny-all-profile race as an administrator pin on an ungoverned host.
Full rationale in [governance.md](governance.md) → "Anonymous telemetry".

`beacon.is_governance_pinned_off()` is the public probe, surfaced as
`governance_override` on `GET /api/telemetry/beacon` and as the strongest of the
three "pinned" notes in the Privacy panel (it outranks the env-var and overlay
notes, which would otherwise offer remedies the ceiling makes pointless).

**It fails CLOSED** (`fail_closed=True`), like `capabilities.theme_install` and
`capabilities.publish`. The two dispositions look symmetric and are not: a wrong
DENY loses one heartbeat, but a wrong PERMIT **egresses from a fleet that
explicitly forbade egress** — breaking the exact promise the administrator was
given, on a payload that leaves the machine. `fail_closed` also makes
`governance_permits` audit the degrade as a critical SEL event, which is precisely
the condition under which a silent degrade-to-permit would be indefensible.

The probe distinguishes **two** failure sources, because conflating them produces a
different bug in each direction:

| Source | Identified by | Disposition |
|---|---|---|
| Evaluator could not answer (degrade, or the call/import itself died) | `reason` starts with `GOVERNANCE_ERROR_REASON` | **pinned** — fail closed |
| Evaluator answered, but from Level 2 | `layer == "profile"` | **not** a pin (see the policy-only note above) |

The second row is load-bearing: a transient deny-all-profile race on a host with no
policy at all arrives as an ordinary `Decision`, so no `except` can catch it, and
reading it as a pin would blame an administrator who does not exist.
`TestGovernancePin` pins all three outcomes.

**The enforcement decision is SEL-audited; the probe is not.** `should_send` passes
`audit_tool="beacon_send"`, routing through `vet_and_audit` so a suppressed
heartbeat lands a `governance_decision` record. `status()` passes `audit=False`
because it backs `GET /api/telemetry/beacon`, which the Privacy panel refetches —
auditing an inspection would flood the trail.

`is_default_home()` compares against `~/.kiro/crew` **directly, never against
`config_dir()`** — `config_dir()` *honors* `KIROCREW_HOME`, so comparing the two
always matches and the suppression would never fire (a real bug caught by
`TestDefaultHomeDetection`).

`kirocrew telemetry status | disable | enable` — `status` prints the exact
payload and never materializes an id (`install_id(create=False)`). Its numbered,
choose-one opt-out list leads with `kirocrew telemetry disable` because that choice
persists to `config.json` and survives a new shell. Each method is a separate visual
block: the environment override groups separately labelled macOS/Linux, PowerShell,
and Command Prompt syntax, followed by the equivalent config key.

`beacon.is_env_opted_out()` is the public probe for "the env var pins this off".
It exists so the dashboard can distinguish *off because the stored flag is false*
(a toggle can flip it) from *off because the environment says so* (a config write
would be accepted and then have no effect).

### In-product opt-out (Settings → Privacy toggle)

The GUI twin of `kirocrew telemetry disable`. It writes the **same** key —
`telemetry.beacon_enabled` via `PATCH /api/config/kirocrew` — so the two controls
cannot disagree and the choice survives restarts and upgrades.

- Only the **boolean** is dashboard-editable. `telemetry.beacon_endpoint` is
  deliberately absent from `_EDITABLE_CONFIG`: exposing it would let a dashboard
  caller redirect the heartbeat to an arbitrary host.
- `GET /api/telemetry/beacon` (`handlers/telemetry.py::api_beacon_status`) feeds
  the control. It returns the **stored** flag (`enabled`) *and* the **effective**
  verdict (`would_send` + `reason`), because the env var, a CI host, a
  non-default data home, or a `config.local.json` overlay each suppress sending
  independently of the flag. A privacy control that reads "on" while something
  else silences the beacon — or "off" while it still sends — is a false promise,
  so the panel states which one is in force.
- `env_override` reports specifically whether `KIROCREW_TELEMETRY_DISABLED` pins
  the state; when it does, the toggle is **disabled** rather than offering a
  write that cannot take effect.
- `overlay_override` does the same for a `config.local.json` entry.
  `config.local.json` deep-merges **over** `config.json` — the file the toggle
  writes — so an entry there would let the switch snap back to the overlay's
  value after a successful save. The endpoint reports it and the panel disables
  the toggle and names the file (the same case `kirocrew telemetry disable`
  detects and reports; see `cli_commands_telemetry._telemetry`). The probe is best-effort:
  a missing, unreadable, or malformed overlay reports "not pinned", since
  `enabled` already carries the authoritative effective value.
- The handler routes `KiroCrewConfig.load()` and the overlay probe through
  `asyncio.to_thread` — both stat/read files, and this runs on the aiohttp event
  loop, where a synchronous read stalls every other request behind it.
- The endpoint is read-only, never materializes an install id
  (`status(create=False)`), does not return the id itself, and fails **toward
  off** on an unreadable config — a diagnostic must not 500, and must never claim
  telemetry is on when that cannot be proven.

### In-product privacy disclosure

The dashboard discloses the default-on beacon without turning disclosure into a
consent flow:

- **No first-run screen.** First run is two chapters, Import setup then
  Customize (`shell/boot/firstRun.tsx`), with no Privacy chapter and no
  once-more showing of a changed notice for existing users. The theme boot
  payload carries no privacy fields, and nothing in the dashboard writes
  `dashboard.privacy_acked`, `dashboard.privacy_ack_version` or
  `dashboard.kiro_telemetry_ack_version`. The theme PUT route still accepts and
  stores them, so an older dashboard tab cannot fail, and the loader still reads
  them, so an older config loads; nothing decides anything from them except the
  start-up line in `metrics/notice.py`, which treats a stored version at or above
  the current `beacon.PRIVACY_NOTICE_VERSION` as already told. A written
  `telemetry.enabled: false` (an older build's default included) stays off and is
  not offered back.
- **Settings → Privacy** is the disclosure surface. It explains the
  default-on, at-most-daily beacon and its exact five fields: random
  installation id, app version, Python minor version, installation channel, and
  first-run flag. `PrivacyPanel.test.tsx` asserts both that all five are named and
  that the four **removed** fields are absent, so this copy cannot drift from
  `beacon.payload()` in either direction.
  It also states the excluded data, carries the **opt-out toggle** (above), and
  keeps the status/disable commands beneath it — the CLI remains documented
  because it is the only way to override a `config.local.json` overlay and the
  only control on a headless host.
- **Layout.** `website/src/pages/settings/PrivacyPanel.tsx` follows the
  Settings > Browser layout: the switches first, each with one line saying what
  it does, then one collapsed **Details** section (unmounted while closed).
  **Send anonymous usage heartbeat** (`telemetry.beacon_enabled`) covers the
  daily ping and the official-app install receipts; **Record metrics**
  (`telemetry.enabled`) records on this machine and, on a host with a metrics
  destination, names every collector it also sends to. A pinned switch (policy,
  env var, `config.local.json`) is disabled with one reason note; an operator
  destination refuses only the enable direction (409). Details holds the
  heartbeat and receipt fields, a Kiro telemetry row shown only when the build
  lists that destination (metrics tagged with a one-way hash of the
  installation ID, no account, email or user ID), what is never sent, what stays
  on the device, and the command line. The page gates nothing.
- **The start-up line.** `metrics/notice.py` prints one stderr line (and logs it
  at INFO) on a gateway, `kirocrew run` or `kirocrew chat` start while recording
  is on, once per notice version: it names Kiro telemetry where the build ships
  that destination and says how to turn usage data off. While a truthy
  `KIROCREW_TELEMETRY` pins recording on, it names `DO_NOT_TRACK=1` alone, because
  `kirocrew telemetry disable` cannot stop recording there. It is a disclosure, not a
  gate: nothing waits for it, and a failed print or stamp write changes nothing
  but whether it prints again. A gateway's stderr is queued, so the stamp waits
  until the line is written.
- **`kirocrew telemetry enable|disable`** write `telemetry.enabled` and
  `telemetry.beacon_enabled` only; they record no acknowledgement. With recording
  pinned on by `KIROCREW_TELEMETRY` (a shell, a service unit or an installed build
  can set it), `disable` still writes both, then says on stderr that recording stays on, which
  variable keeps it on, whether metrics are still sent, and that `DO_NOT_TRACK=1`
  stops it. It never prints "Nothing will be recorded or sent" there.
- The detail sections are single-sourced in `components/PrivacyDisclosure.tsx`
  (`PrivacyDisclosureSections`, `PrivacyCommandList`) and consumed by Settings >
  Privacy.
- **Export needs an explicit opt-in.** `_build_recorder` attaches an OTLP reader
  only when `provider.outbound_consented(cfg)` holds: recording was turned on
  explicitly (`KIROCREW_TELEMETRY` truthy, or `telemetry.enabled: true` written in
  a config file, read through `config.loader._stored_agent_value` with
  `section="telemetry"`). A recording default alone never permits export, and neither
  does a stored notice acknowledgement. The built-in `kiro-telemetry` destination
  is the one exception (see "External OTLP egress" above). The check
  runs only when a destination exists, so a local-only host reads nothing extra.
- **`DO_NOT_TRACK`.** A truthy value (`1`, `true`, `yes`, `on`) acts like
  `KIROCREW_TELEMETRY=0` plus `KIROCREW_TELEMETRY_DISABLED=1`: `env_pin()`
  answers False before reading `KIROCREW_TELEMETRY` (off wins) and
  `telemetry_permitted` refuses with `do_not_track`. `pin_env_var()` /
  `beacon.opt_out_env_var()` name it, so both Settings switches show it as the
  pin to unset.
- **Heartbeat-off load rule.** A config that writes `telemetry.beacon_enabled:
  false` and never sets `telemetry.enabled` loads with recording off, whatever
  the field default. No file is rewritten.
- The durable surface distinguishes local usage/context records from optional
  performance metrics. Performance metrics are on by default and recorded
  locally; the `PRODUCT_METRICS` subset also goes to the built-in `kiro-telemetry`
  destination where the build ships it, and the full set goes to an operator's
  own OTLP endpoint only when the operator configures one and turned recording on
  explicitly. It also carries the **recording switch** over
  `telemetry.enabled` — a second, independent control from the beacon toggle above
  — fed by `GET /api/telemetry/collection` and disabled when an env var, a
  `config.local.json` overlay, or a configured OTLP endpoint means the write
  cannot take effect (or would start egress).
- The panel renders a **stable `reason_code`** (`beacon.REASONS`), never the
  sibling `reason` string. `reason` is untranslated operator prose
  (`already sent today (2026-08-04)`) kept for logs and bug reports; interpolating
  it would put a developer diagnostic on screen in every dashboard language. An unrecognized
  code falls back to a generic translated note rather than rendering a raw key.
- These surfaces add no tracking and delay nothing. They only explain behavior
  and controls that already exist.

### Official-app install receipt (`apps/install_receipt.py`)

A successful `install_from_registry` call emits one best-effort receipt only when
the selected row came from the bundled or edition-contributed official catalog.
The row's `_registry` marker is the authoritative negative discriminator: a
user-configured external registry row is refused before dispatch. Local-path
installs and self-registration never call the sender. This provenance gate keeps
private/corporate app names on the host.

The sender mirrors the beacon's posture: the same endpoint, the factored shared
consent ladder (`telemetry.beacon_enabled`, `KIROCREW_TELEMETRY_DISABLED`, the
`capabilities.telemetry` ceiling, CI/test suppression, and non-default-home
suppression), a detached daemon thread, a 5-second timeout, and silent failure.
It intentionally does **not** share the beacon's daily throttle because each
successful app install is a separate event.

The exact GET route is:

```text
/b/1/install/<app-slug>?t=<token>&k=<fresh|update>&v=<release>
```

| Location/field | Contract |
|----------------|----------|
| `<app-slug>` | Public official-catalog identifier in the path. No custom-source or local app slug is eligible. |
| `t` | First 32 hex characters of `HMAC-SHA256(key=receipt_secret, msg=b"app-install:" + app_slug)`, where `receipt_secret` is a 64-hex random secret generated on first use, stored owner-only as `app_receipt_secret` under the data home, and **never transmitted anywhere** — deliberately independent of the beacon install id, which the collector already holds from every heartbeat and could otherwise use to recompute tokens for public slugs and link one installation's receipts across apps. Deterministic for one installation and app, different across apps, and joinable neither into an installed-app profile nor to any heartbeat row. If the secret cannot be read or created, no receipt is sent. |
| `k` | Exactly `fresh` or `update`, derived from whether the app was installed before the successful call. Updates must not inflate adoption rank. |
| `v` | Kiro Crew release normalized by `beacon.release()`; build stamps are removed. |

`test/test_install_receipt.py` mocks the network and pins every suppression,
token, URL, provenance, success-only, and fresh/update property. Beacon tests
remain the regression contract for the shared gate's original behavior.

#### Server-side `AppInstallations` rollup (infrastructure follow-up)

The telemetry-account owner must extend the existing CloudFront → S3 → Athena →
Lambda aggregation outside this repository. The product-side contract is:

1. Select only `/b/1/install/<slug>` rows with an official catalog slug, a
   32-character lowercase-hex `t`, `k` in `{fresh, update}`, and a normalized
   release `v`; retain the existing no-client-IP/no-User-Agent log projection.
2. For `k=fresh`, publish `AppInstallations` as the count of distinct `(app_slug,
   t)` pairs per UTC rollup window (equivalently `COUNT(DISTINCT t)` grouped by
   app slug). Duplicate delivery or reinstall from the same data home must not
   inflate the app's count.
3. Keep `k=update` in a separate update series; never add it to install rank.
   `v` may provide a bounded release breakdown, but is not part of uniqueness.
4. Feed only aggregate per-app results to catalog-ranking publication. Never
   expose or join raw tokens, and never join receipt rows to heartbeat ids.

The Athena query and aggregator Lambda live in the telemetry AWS account, so
that implementation and deployment are an explicit infra-account task outside
this repo.

### Cross-machine identity hazard

A snapshot restored onto a second machine must not clone the id — two hosts
sharing one would collapse into a single Daily Active Instance, and the copied
stamp would suppress the new host's sends.

This is guaranteed by **non-selection, NOT by a basename filter**, and the
distinction matters: `portability.EXPORT_EXCLUDE` and
`snapshot_components.NEVER_SNAPSHOT_FILES` are matched by BASENAME over the staged
`workspace/`, `plan_memory/` and `skills/` trees, so registering a beacon
filename there would silently drop any **user** file that happens to share the
name — real data loss on restore, in exchange for nothing. Root-level export
copies a hard-coded allowlist (`config.json`, `hooks.json`, `crons.json`,
`notifications.jsonl`, `project_dir`, `workspace_dir`) and snapshot staging
copies an explicit per-component list (`CORE_FILES`); neither names a beacon
file, so the root paths are never selected in the first place.

`TestSnapshotAndPortabilityRegistration` pins the whole property in both
directions: the names are absent from both filters, absent from the export
allowlist and `CORE_FILES`, and a workspace file sharing either name survives.

### Bounded, symlink-safe state reads

All beacon state goes through `_read_state()`, never `Path.read_text()`, with
three guards:

1. **Regular files only** (`lstat` + `S_ISREG`). `read_text` FOLLOWS symlinks, so
   a link at `beacon_install_id` pointing at `/dev/zero` made the read allocate
   unboundedly until OOM — inside the gateway's beacon thread. The check also
   rejects FIFOs (whose `open()` blocks forever) and device nodes, without ever
   opening them.
2. **Bounded length** (`_MAX_STATE_BYTES`, 4 KiB). Even a regular file can be
   enormous if a log is rotated onto the name.
3. **Lenient decode** (`errors="replace"`). A strict decode raises
   `UnicodeDecodeError`, which is a `ValueError` and **not** an `OSError`, so it
   escaped the callers' handlers and killed `kirocrew telemetry status`.

Anything unreadable returns `""`, which every caller already treats as
absent/corrupt — so the id regenerates rather than merely not crashing. The
`/dev/zero` and FIFO tests use a real thread timeout, because the failure mode is
"never returns", which a plain assertion cannot catch.

### Server side (telemetry account, us-west-2)

Zero application code — the access log **is** the data product:

```
client ─GET /b/1/<id>?v&py&dist&first_seen─> CloudFront E1YM983XX3ASBM
                                     │ CloudFront Function returns 204 at the edge
                                     ▼
        standard logging v2 → s3://kirocrew-beacon-logs (PERMANENT, tiered)
                                     ▼
              Athena kirocrew_analytics.beacon_logs (partition projection)
                                     ▼
        kirocrew-beacon-aggregator Lambda (daily 00:20 UTC) writes BOTH:
                    ├── CloudWatch KiroCrew/Product  → dashboard (~15-month view)
                    └── kirocrew_analytics.beacon_daily → PERMANENT record
```

**Metrics published.** `DailyActiveInstances`, `BeaconPings`, `NewInstallations`,
`ActiveByVersion`, `ActiveByPython`, `ActiveByDistribution`, and `ActiveByCountry`.
`ActiveByChannel` / `ActiveByOS` / `ActiveByArch` were removed with their source
fields; their historical CloudWatch points and rollup rows are left in place (the
data is real for the days it covers — deleting it would be rewriting history to
match a current schema).

**`country` is retained, and is the one field the client does not send.** It is
derived at the CloudFront edge and is coarse (a 2-letter code); the IP it comes
from is never written to storage, since the log delivery does not select `c-ip` at
all. Dropping it would mean removing `c-country` from the delivery's
`recordFields`, which shifts every column in the TSV — the Glue table's six columns
are positional, so new log lines would silently misparse (the `status = '204'`
filter would match nothing) until the table was migrated. Keeping the least
identifying field in the set was the better trade than a schema migration on a live
pipeline.

### Retention: S3/Athena is permanent, CloudWatch is a 15-month view

**CloudWatch cannot be the durable store.** Metric data is retained for at most
**15 months** and expires on a **rolling** basis (1-min → 15 days, 5-min → 63
days, 1-hour → 455 days), and that ceiling is not configurable. So the dashboard
is inherently a ~15-month window, by AWS design rather than by our choice.

The permanent record is therefore two things in S3:

- **Raw logs** — `s3://kirocrew-beacon-logs`. The lifecycle policy has **no
  `Expiration` on any rule**; objects only *transition* (Standard → Standard-IA
  at 90d → Glacier Instant Retrieval at 365d) to cut cost. Glacier **Flexible
  Retrieval / Deep Archive are deliberately avoided** — they require an async
  restore before a read, which would silently break the long-range Athena
  queries this design exists to support. Versioning is on; only *noncurrent*
  versions are pruned (365d).
- **Daily rollup** — `kirocrew_analytics.beacon_daily` (Parquet, stays in
  Standard forever). One small row per `(day, metric, dimension, value)`. This
  is what makes "permanent" *useful*: raw logs grow linearly forever, so a
  multi-year dashboard query would scan every line ever written, while the
  rollup keeps such queries fast and cheap.

`_persist_rollup()` is **idempotent** — it deletes the target day's rows before
inserting, so a backfill or a retry after a partial failure cannot double-count.
It runs **last** in the handler, after the CloudWatch puts, because CloudWatch is
best-effort presentation while the rollup is the durable store: a rollup failure
must surface as a Lambda invocation error (visible on the dashboard's error
widget) rather than being masked by an otherwise-successful metric write.

**Destructive-rewrite guard (do not remove).** That same idempotent delete makes
an empty query result *destructive*: it rewrites a day to nothing. A `if not
facts` check is **not** sufficient, because `DailyActiveInstances`, `BeaconPings`
and `NewInstallations` are appended **unconditionally** — as zeros — so an empty
day still reaches the delete with three all-zero rows.

A run that queries a partition whose logs do not exist reports `SUCCEEDED` with
no error and publishes zeros, so without a guard it would **wipe the rollup to zero
rows** — the durable record destroyed by a "successful" invocation. The guard skips
the rewrite unless at least one fact is non-zero (an all-zero day
carries no information, so skipping is lossless), and an empty partition logs an
explicit `WARNING` naming the partition, because a silent success is what makes
the failure hard to see.

**Object Lock is deliberately NOT enabled.** It would make the logs literally
undeletable, which sounds like "permanent" but is the wrong trade for a
privacy-sensitive dataset: it would also remove our own ability to purge after an
operator mistake, a schema error, or a future deletion obligation. The goal is
"retained indefinitely by policy", not "physically impossible to delete".

**The aggregator cannot delete the permanent record.** Its IAM policy grants
`s3:PutObject`/`s3:DeleteObject` on `kirocrew-beacon-logs/rollup/*` **only** —
raw-log access is read-only, so the component that consumes the history has no
permission to destroy it.

**No client IP is ever stored.** The log delivery's `recordFields` selects only
`date`, `time`, `cs-uri-stem`, `cs-uri-query`, `c-country`, `sc-status` —
`c-ip`, `x-forwarded-for`, User-Agent and Cookie are simply not delivered.
Verified against a real delivered log file. This is why the design uses a
Lambda-free CDN log path rather than CDN logging with default fields, and it is
what makes the "no IP" claim structural rather than a promise.

**Aggregator timestamp rule (load-bearing):** metrics are stamped at the
**end** of the target day, clamped to `now - 1min`. CloudWatch accepts
timestamps up to two weeks old but points **24h+ old can take 48 hours** to
become queryable, while <3h old are near-immediate. Stamping midnight-of-
yesterday from an 02:30 run put every point in the 48-hour bucket and the
dashboard rendered **empty** despite the data being accepted; the clamp is
needed because a same-day backfill's 23:59 is in the future and
`PutMetricData` rejects >2h ahead. Both failure modes were hit in development.

**Model CDN.** `embeddings_settings.py::_DEFAULT_MODEL_URL` points at
`kirocrew-models` (distribution E2UX23B48LKM6V, OAC-only bucket access). The
`_GGUF_SHA256` pin remains the sole integrity gate, so a tampered CDN object can
only fail verification. Because `ModelDownloadManager.ensure_model()` (`embeddings_download.py`) returns early when
`model_ready()`, a CDN request is a **first-install** signal, not a DAU signal —
the dashboard shows it as "downloads", deliberately separate from DAI.

### Crew assembly extents

`context_blocks.measure_prompt` reuses the existing marker classifier and an
authoritative user span to report exact characters and UTF-8 bytes at the
`crew_assembly` boundary. It scans the prompt for the block markers once and
sizes each block in both units from those hits.
`ContextBuilder.build_message` emits both through the
existing recorder as the histograms `kirocrew.context.block.chars` and `.bytes`
(units `chars` and `bytes`), with bounded `section`, `domain`, `boundary`
(`crew_assembly`) and `lifecycle` attributes. Their names are built with an
f-string, so neither bucket map in `metrics/provider.py` lists them and they
record on OTEL's default boundaries. Lifecycles are fresh,
warm, resume, reinjection and minimal; they describe composition, not proof of
provider receipt or retention. Domains distinguish request, contract, replay,
following-interaction guidance and background. Unknown marker gaps remain visible.
No body, source path, user identity, token conversion or cost is recorded.

The reading explicitly reports `native=UNKNOWN` and `external_mcp=UNKNOWN`.
Provider-owned history, resources, native prompts and external MCP serialization
cannot be measured from this string. Dashboard prefixes added after this boundary
remain covered by the existing final-prompt character classifier, not by a claim
that the assembly reading measured them. These extents are not full model input.
Synthetic Unicode fixtures assert both closure sums and request attribution.

### Crew assembly measurement gate

`ContextBuilder.build_message` skips `measure_prompt` when both its metrics
recorder and DEBUG logging are disabled. Attribution depends on the caller's
accurate `user_text_range`: Slack passes the actual user's slice after adding a
cancelled-turn restore prefix, so that prefix remains context rather than request
text. Character and UTF-8 byte totals describe Crew assembly only; native provider
inputs, external MCP schemas and actual model calling behavior remain unmeasured.

## Usage metrics: who started the work, and which features were used

These instruments answer what Kiro Crew is used for. Every attribute value is a
closed list defined in code and pinned by a test; an unknown value is `other`.
None carries an id, a name the operator chose, a path, a URL, a model id or text.

Shared attributes (`metrics/usage_attrs.py`):

| Attribute | Values | Source |
|---|---|---|
| `trigger_source` | `user`, `cron`, `heartbeat`, `monitor`, `subagent`, `workflow`, `webhook`, `app`, `agent`, `system`, `other` | stated by the code that starts the work; the dashboard maps its turn actor, and `user` needs a person's send that is not a restored queue row. A caller that states nothing records `other`, never `user` |
| `origin` | the 11 channel namespaces, `dashboard`, `cli`, `webhook`, `api`, `internal`, `other` | a rollup of `telemetry_channel_of`; a webhook names itself |
| `session_kind` | `chat`, `channel`, `cron`, `subagent`, `workflow_step`, `task_runner`, `heartbeat`, `background`, `other` | a rollup of `session_source` |

| Metric | Type | Attributes | Recorded at |
|---|---|---|---|
| `kirocrew.turn.completed` | counter | `outcome`, `trigger_source`, `origin`, `harness` | inside `emit_turn_duration`, so it counts the same turns as `kirocrew.turn.duration` with the same outcome (`metrics/turn_completed.py`) |
| `kirocrew.turn.completed.duration` | histogram (ms, turn buckets) | `outcome`, `trigger_source`, `harness` | same; only for a positive duration. Not in `PRODUCT_METRICS` yet: the allowlist takes counters and gauges only, and `kirocrew.turn.duration` carries open `model` and `provider` attributes that a destination cannot narrow away, since it filters by name |
| `kirocrew.session.started` | counter | adds `session_kind`, `trigger_source` | `record_session_started`; a key whose kind fixes the opener uses it, else the caller's or the running turn's trigger |
| `kirocrew.subagent.completed` | counter | adds `result`: `text` / `empty` / `none` | the terminal report, past the finalize claim |
| `kirocrew.autonudge.loops.stopped` | counter | adds `ended_by`: `agent_stop` / `user_stop` / `budget` / `subject_done` / `stalled` / `error` / `other` | the store's commit point; a fixed grouping of `reason` |
| `kirocrew.memory.recalled` | counter | `path`: `tool` / `context`; `hit` | an explicit recall after its receipt commits; each admitted turn's composition |
| `kirocrew.lesson.injected` | counter | `hit` | each admitted turn composed with a lesson tier |
| `kirocrew.skill.lazy_load.count` | counter | adds `skill`: a shipped skill id (nested ones by their path), `custom` or `other` | each on-demand skill body load; the duration histogram keeps `hit` alone |
| `kirocrew.app.task.completed` | counter, **deprecated** | `app`, `outcome` (kept in the manifest only) | nowhere: retired, no longer recorded. It counted Papyrus compiles; its manifest row stays `deprecated` so the name is never reused |
| `kirocrew.app.installed` | counter | `app`: `app_public_id`, a shipped built-in's `app.json` name, the name of an app whose install record says it came from the public store (`apps/store_origin.py`, read at install, so a later delist keeps it), `<namespace>.<name>` for an app from a registry whose edition row sets `appNamespace`, else `private`; `entity_version`: `app_public_version`, the app's version when it is `N.N.N` (at most four digits each), `other` for any other version, `private` when `app` is; `via`: `store` / `default` / `other` | the first successful `install_from_registry` of an app, after its provenance is written; `via=default` from the default-apps pass. An update is not counted |
| `kirocrew.app.updated` | counter | `app`, `entity_version` (the new version) and `via`, as on `kirocrew.app.installed` | a successful `install_from_registry` over an installed app, after its provenance is written (`store_origin.count_install`) |
| `kirocrew.app.uninstalled` | counter | `app` and `entity_version` (the removed version), read before the install record is removed; `keep_data`: `true` / `false` | `uninstall_app` once it commits; a `retired_builtin` cleanup is Crew's own removal and is not counted |
| `kirocrew.app.session_started` | counter | `app` and `entity_version` of the provider's `owning_app`, as on `kirocrew.app.installed`; `kind`: the session's `session_kind` (9 values) | `record_session_started`, right after it counts `kirocrew.session.started`, when the provider's trusted `owning_app` (the caller's slot app) is set; a failure here leaves `session.started` counted |
| `kirocrew.app.run_time` | counter, unit `s` | `app` and `entity_version` of the session's `owning_app`, as on `kirocrew.app.installed`; `duration`: `le_10s` / `le_1m` / `le_5m` / `le_15m` / `le_1h` / `le_4h` / `gt_4h` / `other`, the bucket of the rounded seconds (each edge in the lower bucket) | `emit_turn_duration`, from both turn callers (`_emit_turn_metric` and `_emit_turn_histogram`), when the live provider's `owning_app` is set; adds the turn's wall seconds rounded up; a turn with no duration adds nothing |
| `kirocrew.app.credits` | counter, unit `credit` | `app` and `entity_version` of the session's `owning_app`, as on `kirocrew.app.installed`; nothing else | `emit_turn_usage`, from both turn callers (`_emit_turn_metric` and `_emit_turn_histogram`), when the live provider's `owning_app` is set; adds the turn's credits, the value `kirocrew.turn.credits` records; zero, negative or non-finite credits add nothing |
| `kirocrew.app.present` | counter | `app` and `entity_version`, as on `kirocrew.app.installed`; `status`: `enabled` / `disabled` / `other`; `backend`: `none` (the manifest runs no `backend.entryPoint`), `running` / `stopped` (this gateway's tracked process), `other` | once per installed app per UTC day, from the gateway's background task `metrics/app_present.py`: first pass 10 minutes after start, then a check hourly and just after each UTC midnight; the day last recorded is the stamp `app_present_last_sent` beside the beacon's, so restarts the same day record once. While a network destination is attached the stamp is written when an export that carried the rows succeeds (`app_present.watch_exporter`, set on each network exporter by `provider._build_otlp_reader`), so a lost export is recorded again on the next hourly pass the same day, up to `MAX_PASSES_PER_DAY` passes, the last of which stamps at once; with no network destination it is written at once. No pass and no stamp while the recorder is off. Never on a request path |
| `kirocrew.app.opened` | counter | `app` and `entity_version`, resolved on the server from the app's name as on `kirocrew.app.installed` (never a version the page sent); `surface`: `page` / `popout` / `desktop` / `shortcut` / `other` | **owner views only**: `POST /api/telemetry/app-view` (`event=opened`), owner-gated like `ui-control`, once per mount of an app's page (`useAppViewMetrics`), once per Library `openCommand` launch (`desktop`), and once per press of one of the app's `desktop.shortcuts` that the desktop shell delivers (`shortcut`, `website/electron/app-window-host.js`; an app whose windows load from another crew is not reported). A non-owner's tabs are not counted, and neither are a Shared Crew teammate's: the gate admits them, but the route answers `204` without recording unless `is_host_owner_dashboard_request`. Unlike `session.started` |
| `kirocrew.app.foreground_time` | counter, unit `s` | `app` and `entity_version` as on `opened`; `surface`: `page` / `popout` / `other`; `duration`: the span's bucket, `le_10s` / `le_1m` / `le_5m` / `le_15m` / `le_1h` / `le_4h` / `gt_4h` / `other` | **owner views only**: the same route (`event=foreground`), once per span the page was visible (Page Visibility, and not behind another Crew's pane: `useLocalCrewHidden`), sent when it ends (hidden, another Crew in front, a zero-size viewport such as a `display:none` remote Crew pane frame, unmount, `pagehide`) with `keepalive`; adds the span's whole seconds, cut to 24 h; a span under 1 s adds nothing. A tab that is killed or crashes before `pagehide` sends nothing for its last span, so this undercounts and never overcounts |
| `kirocrew.app.active` | counter | `app` and `entity_version` as on `kirocrew.app.installed`; `use`: `first` (the first day this home counted the app) / `again` | at most once per app per UTC day, when the app is opened or shown, or a session or turn of its own runs (`metrics/app_days.py`), so a sum over one day is the number of installs that used the app |
| `kirocrew.app.viewer_active` | counter | `app`, `entity_version` | at most once per app per UTC day, on the owner's view of it (the `app.opened` and `app.foreground_time` sites) |
| `kirocrew.app.active_week` | counter | `app`, `entity_version` | at most once per app per ISO week (Monday, UTC) of use |
| `kirocrew.app.turns` | counter | `app`, `entity_version`; `outcome`: the `kirocrew.turn.completed` values | `emit_turn_duration`, for every finished turn of a session with a trusted `owning_app`, with or without a duration; also a dashboard turn that ends without a completion event and is not replayed (`_count_abnormal_app_turn`, at teardown). An abnormal end that queues a replay is not counted; the replay is. Side Chat and reply-thread turns are not counted, as they carry no `owning_app` |
| `kirocrew.channel.message.received` | counter | `channel`, `admitted`, `automation` | `run_channel_turn`, once admission decides |
| `kirocrew.approval_mode.turns` | counter | `mode`: `normal` / `trust_reads` / `approve_for_me` / `trust` / `yolo` / `other` | each admitted dashboard chat turn, in `_turn_dispatch_gates` beside the composition counters, so a refused dispatch is not counted. `mode` is the approval mode picked for that turn, read in the tool gate's order (`_turn_approval_mode`): `normal` for a Dashboard card's turn, which takes no grant, then `yolo` when a live grant reaches the chat, `trust` (the person's Trust or a live scoped grant), `trust_reads`, `approve_for_me` while the person's Approve for me pick is on and the engine supports it (the owner check is not re-run here, since its profile part reads files, so a turn that check holds off still counts as `approve_for_me`), else `normal`; `other` when the mode could not be read. A turn that passes the gates again (a refusal retry, a recovery, a replay) is counted again, as the composition counters beside it are. A turn in a channel-only session has no dashboard chat and is not counted |
| `kirocrew.ui.control.clicked` | counter | `control` (8 values) | `POST /api/telemetry/ui-control`, owner only, from the dashboard's option chips, question card and follow-up card |
| `kirocrew.onboarding.step` | counter | `step`: `start` / `import` / `tour` / `first_message` / `other`; `action`: `sign_in` / `kiro_cli` / `own_harness` / `skip` / `done` / `other` | one first-run step a person finished. `start` (the first page), `import` and `tour`: `POST /api/telemetry/onboarding-step`, owner only, from the first-run screens; `start` is counted only while `dashboard.onboarded` is false, and the dashboard reports `import` and `tour` only from a first-run chapter, never a replay, and never for an Import setup that passes by itself with nothing to import. `first_message`: `milestones`, when the `turns-sent` counter goes from 0 to 1, so it is not counted where a policy denies `capabilities.milestones` |
| `kirocrew.tips.feedback` | counter | `action`: `shown` / `ack` / `dismiss` / `snooze` / `helpful` / `expanded` / `optout` / `optin` / `other`; `source`: `curated` / `catalog` / `generated` / `exploratory` / `other`; `pick`: `context` / `rotation` / `holdout` / `other` (how the tip was chosen: `holdout` for a card tip picked on an install in the rotation's holdout arm; `other` while `dashboard.tips_contextual` is off, and for a card tip offered before a gateway restart, since the choice is remembered in memory only); `arm`: `treatment` / `holdout` / `other` (the install's tip-rotation arm when the reaction is saved, read from the install id and `dashboard.tips_rotation`; `other` for an exploratory tip, for the rotation switched off and for no install id); `feature`: a curated tip's id when the tip ships in `data/tips_curated.json` or is listed in the edition pool's `TipsPool.metric_tip_ids`, an exploratory tip's id when it ships in `data/tips_exploratory.json` or in the edition pool's `TipsPool.exploratory`, else the tip's doc when it is in `TIP_DOC_ALLOWLIST`, else `other` | `POST /api/tips/feedback`, after the tips state is saved (`tips_metrics.record_tip_feedback_metric`) |
| `kirocrew.tips.context_pick` | counter | `placement`: `card` / `thinking` / `other`; `signal`: `first_use` / `not_used` / `rate_limited` / `turn_draft` / `none` / `other`; `result`: `matched` / `no_match` / `other` | one point per NEW tip pick made with `dashboard.tips_contextual` on (not a re-serve): the card in `api_tips_next` (`tips_metrics.record_context_pick`), the Thinking row when its `shown` arrives with a `pick` (`tips_context.note_thinking_pick`); none while the setting is off |
| `kirocrew.tips.arm` | counter | `arm`: `treatment` / `holdout` / `other` | one point per `app_present` daily pass from `metrics/tips_arm.py` (so at least one per install per UTC day, repeated with the app rows on a day whose export was not confirmed, and counted by distinct install): the install's `tips_rotation` arm, so installs per arm are countable whether or not a tip was shown |
| `kirocrew.feature_video.status` | counter | `status`: `seen` / `dismissed` / `other`; `feature`: the video's feature key when it is an Explore feature id, an allowlisted doc or the stem of one, else `other` | `feature_videos.record_status`, after the status is saved |
| `kirocrew.milestone.*` (`panel_opened`, `starter_clicked`, `reached`, `skipped`, `mark_all_done`, `notice_shown`, `features_completed`) | counter | `group`, `milestone` (catalog keys, tier keys, `all`), `surface`, `send`, `via`; `reached` adds `recommended_by` | the Explore panel and the milestone hooks (`milestones.py`); every value is checked by `milestones.closed_attrs` at the emit site |
| `kirocrew.feature.used` | counter | `feature`: `install` or one of 20 counted features (`feature_days.COUNTED_FEATURES`), else `other`; `use`: `first` (the first day this home counted the feature) / `again`; `age`: the home's age at the use, `lt_15m` / `15m_1h` / `1h_1d` / `1d_2d` / `2d_7d` / `7d_30d` / `30d_90d` / `gt_90d` / `unknown`; `days_28`: local days of use in the 28 ending today, `1` / `2_3` / `4_7` / `8_14` / `15_28` / `unknown` | at most once per home, per feature, per local day, from hooks inside existing record helpers, counters and milestone operations (`feature_days.py`); in `PRODUCT_METRICS` and not in `BEHAVIORAL_METRICS`, so the Kiro destination sends it under the `kiro_crew` scope with these attribute names. See [Feature days](#feature-days) |

Recording is an in-memory add after the measured action commits, and a recording
failure never changes that action's result.

The attributes above are what the emit sites pass. The thirteen `kirocrew.app.*` lifecycle, session,
run-time, credits, presence and view rows, the `kirocrew.onboarding.step` row and the `kirocrew.tips.feedback`, `kirocrew.feature_video.status` and `kirocrew.milestone.*` rows are the behavioral metrics (`BEHAVIORAL_METRICS` in `metrics/behavioral_metrics.py`, a
subset of `PRODUCT_METRICS`). On the live provider `MetricsRecorder` creates them on
a second meter with scope `kiro.crew` (every other metric uses `kiro_crew`) and
reshapes their attributes on the way in, so every sink sees: `Feature` (`tips`,
`feature_video`, `milestone`, `app` or `onboarding`), `Activity` (the tip `action`, the video
`status`, the onboarding `action`, or the metric's last name segment), and `Entity` in place of `feature` /
`milestone` / `app` / `step`. Other keys are kept. The reshape renames keys and adds constants only,
so it cannot add a value the emit site did not close. A collector can then admit
user behavior by scope with no per-metric rule.

The once-per-period app rows keep their dates in the owner-only
`metrics_app_days.json` under the data home, keyed by the app's local name, which
never leaves the machine. Nothing is written or sent while usage data is off, and
a point is sent only after its date is on disk, so a lost write or export
undercounts. An install off UTC or restored from a backup follows the same limits
as [feature days](#feature-days). Two uses on either side of midnight UTC that
leave in one export are one delta point of value 2, which a reader of sums reads
as two installs. Two gateways on one data home can each count the same day.

### Recommendation attribution

`kirocrew.milestone.reached` carries `recommended_by`: which in-product
recommendation last pointed at a feature before its first use. Values: `tip`,
`explore`, `video`, `several` (more than one channel inside the window), `none`.

A tip `shown` or `ack`, an Explore `starter_clicked` and a feature video `seen`
each stamp the feature's milestone in the `recommended` field of
`milestones.json` (owner-only): a milestone id, a channel name and a timestamp,
nothing else. `RECOMMENDATION_TARGETS` in `milestones.py` maps a tip doc or a
video feature key to milestone ids; a key it does not list cannot be attributed.
A stamp counts for `RECOMMENDATION_WINDOW_S` (14 days) and is pruned after. When
a feature row is first reached the stamps are read and the row's record is
cleared. Only a reach by use (`via` `starter` or `organic`) or by following the
starter (`arrived`) is attributed; `backfill` and `manual` reaches, and every
usage tier, read `none`. The record never leaves the machine; only the label on
the reached point does. A stamp is written only while telemetry collection is on
(the recorder's `enabled`, failing closed), so a label never carries activity
from before consent.

Limits a reader of this attribute should know: it is last-touch within a window,
so it shows that a recommendation came before first use, not that it caused it.
A feature used before this record existed, or only through a path no hook counts,
reads `none`. A temporary session shows no tip and no feature video, and an
incognito session shows no feature video, so neither records those counters or
stamps for them. Tips in an incognito session are counted like any other
session's: incognito stops memory writes, and a counter is not memory.

### Feature days

`kirocrew.feature.used` (`feature_days.py`) says how often each feature is used
and how soon after a home first started: at most one point per home, per
feature, per local day of use. Every other feature counter counts events, so a
thousand uses on one install read like one use on a thousand installs.

**Exported.** The name is in `PRODUCT_METRICS`, so the built-in Kiro destination
sends it, a destination with no `allow` sends it, and one with its own `allow`
(a list or the preset) sends it only when that list admits it. The collector an
LTS build's policy names (`capabilities.telemetry.otlp_endpoint`,
`otlp_governance.policy_destination`) has no `allow`, so it receives it. It is
not in `BEHAVIORAL_METRICS`, so it keeps the four attribute names below and the
`kiro_crew` scope. The local sink records it. Points carry the four closed
attributes only, plus what a destination adds to every point (the Kiro
destination's `ClientType` and `machineId`).

**What it counts.** The 20 values of `COUNTED_FEATURES`, each recorded by a
hook in an existing record helper, counter or milestone operation: `chat`,
`bot_chat` and `crew_mode` (`milestones.record_user_turn`); `artifact_create`,
`schedule_create`, `parallel_chats` and `monitor_loop` (the `widgets`,
`scheduled-task`, `parallel-chats` and `pr-watch` milestones);
`own_harness` (a person's finished turn on a harness in
`ACP_BACKENDS_INDEPENDENT_SETUP` or Claude Code, inside `emit_turn_completed`);
`skill_custom` (a loaded skill labelled `custom`); `memory_recall` (an explicit
recall that returned memory); `lesson` (a turn composed with a lesson);
`schedule_run` (a job run starts); `subagent` (a spawn); `app_install` and
`app_open`; `workflow_run`; `channel_message` (an admitted message that is not
automation); `followup_card` (a click on a known agent-rendered control);
`voice_dictation` (a dictation session); `webhook` (a recorded run that reached
the agent, or a connection's message a chat took). `install` is sent once, when a new home is first counted. A value
joins the list only in the change that sends it.

**State.** `first_start`, `tracking_since` and `feature_days` in the owner-only
`milestones.json`, written in the milestones transaction, so two processes on one
home add one point a day per feature between them. `feature_days` keeps, per
feature, the local date first counted and the dates of use in the last 28 days
(a date one day ahead is kept for a time-zone step; a later one is dropped).

**Consent.** The three keys and every point are written only while usage data is
on, read when the queued operation is applied (the recorder's `enabled`, failing
closed, as for the recommendation stamp). An operation queued before an opt-out
writes and sends nothing, and a day with usage data off reads as a day without
use.

**Cost.** `record_feature` keeps a process-local set of the features already
counted today, so a feature queues at most one milestones write per local day per
process, however hot its path. A claim is kept only once its operation is on
disk. When the operation is not saved (the write fails, the milestones policy
drops the queue, the operation raises, or submitting it raises), its claim is
released (the op's `on_lost` hook, which `milestones._flush` and
`_drop_pending` call) and the process queues no feature-day operation for
`_RETRY_PAUSE_SECONDS` (60 s). The one exception is an event loop that refuses
to schedule the write, at shutdown or when the operating system refuses to start
a thread: the operation then stays queued, its claim is kept, and operations
queued after it in that process are not written until that write runs, which
after a shutdown is never. A disk that stays full or a `milestones.json` that
stays unreadable therefore costs about one locked write a minute, not one per
use (a few more when several threads use features at the moment the pause
starts, at most one per feature). Uses of any feature during the pause are not
counted, so a feature used only then is not counted that day; the next use after
the pause tries again. A write that replaced the
file and then reported a failure leaves the date on disk, so the next attempt
finds it and sends no second point for that day. Milestone operations without
the hook behave as before.

**Which home is new.** Each process reads the home once, at its first
milestones read, its first milestones lock or its first install id mint,
whichever comes first. It reads the home as new only when none of these existed
then: the install id file (a corrupt one too: only the call that replaces it
removes it, after the reading), `milestones.json` or its lock, `crons.json`, and
any `*.jsonl` in `sessions/` or `sessions/archive/` (a channel chat, an incognito
chat or a cron run leaves one); and usage data was on at that moment, read from
config as the recorder build reads it. A link or a leftover counts as existing.
A first gateway boot writes `memory.db`, `sessions/.index/`, `workspace/`,
`tasks/` and the config files before that reading, so none of them is in the
list.

Only a process that read the home as new sets `first_start`, at its first
counted operation, inside the milestones transaction (the cross-process lock and
read-modify-write). The first such process to count sets it and sends `install`;
every later operation, in any process, finds it set. So a home sends `install`
at most once, and exactly once when a process that read it as new counts
something, whichever process counts first and however close together they
start. The one exception is `milestones.json` deleted while a process that read
the home as new is still running: that process sets the start again and sends a
second `install`. A process that read the home as not new leaves `first_start`
as `{}`; until a process that read it as new sets the start, every point carries
`age=unknown`. A home that existed before reads as not new in
every process, so its start stays `{}` and it sends no `install`. `age` counts
from the deciding process's first counted operation; points sent before it carry
`age=unknown`. The install id file's modification time is not used to date an
older home: it would tell a collector an install date it does not otherwise see.

**Reading the sums.**

- `Σ{feature=X}` over one UTC day counts install-local-days, not distinct
  installs; over a week it is install-days.
- The `days_28` mix read on one day describes that day's users, weighted toward
  frequent ones. Read it per day, never summed over days.
- `Σ{feature=install}` counts only homes with a known start: use it as a
  denominator only against points whose `age` is not `unknown`.
- **A first-use timing read must leave out `age=unknown`.** A home that existed
  before the counter sends `use=first` on the first day it counts each feature,
  and `days_28=unknown` until it has counted for 28 days.
- A `use=first` point lost before an export is never resent, and a write that
  landed but reported a failure sends no point for that day, so first-use sums
  are a lower bound.

**Limits.** A home copied to a second machine shares its install id, so that
machine hash can send two points a day per feature. Deleting `milestones.json`
makes every feature `first` again, with `age=unknown` in a process started
after the deletion; a process still running that had read the home as new sets
the start again and sends a second `install`. A clock moved back reads
`age=unknown` while it is before the start, and a clock moved forward and back
can count a later date twice. A time-zone change can skip a local day. With
recording on and no product destination (a CI runner, or an LTS build whose
policy names no collector), or on a build that held the counter from every
destination, the state is written and nothing is sent, so a later export sees
only `again` for features already counted, and no `install`. An LTS build whose
policy names a collector sends the counter there. A process with no installed
platform context (the CLI) counts nothing. A fresh home whose every process that read it as new ends
before counting anything (a first boot stopped before the first use, then a
restart) sends no `install`: the next process finds the install id, reads the
home as not new, and the start stays undecided. A home used only by processes
that count nothing, with usage data off, reads as new when it left none of the
files above: what such use leaves (the config files, `memory.db`, `workspace/`) a
first boot writes too.

**On the dashboard.** `GET /api/telemetry/startup` reads the local shards and
answers a Shared Crew teammate as well as the owner. It lists this counter in
its `other` block, totals by attribute over the window, for both, as it lists
every other `kirocrew.*` counter. Its shard reader
(`dashboard/handlers/telemetry.py::_iter_metric_points`) drops every name in
`HELD_FROM_EXPORT` for everyone, so a held metric stays in the shard files only.
