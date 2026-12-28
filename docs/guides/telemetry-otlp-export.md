# Exporting Kiro Crew metrics over OTLP

Kiro Crew records its metrics through the OpenTelemetry SDK. By default they go
nowhere but this machine: a local JSONL sink under `~/.kiro/crew/metrics`, which
the dashboard's Telemetry panel reads. This page is about the other option —
pushing the same metrics to an **OpenTelemetry Collector**, and from there to
whatever backend you already run (Amazon CloudWatch, Datadog, or any service that
accepts OTLP).

Local recording is on by default; export to a collector of your own is not.
Sending metrics to it takes two separate decisions: an explicit opt-in to
collection, then egress. The one destination the public build ships is the
exception, described in [The Kiro telemetry destination](#the-kiro-telemetry-destination).

## Default posture

| | Default | What it means |
|---|---|---|
| `telemetry.enabled` | `true` | Metrics are recorded to the local JSONL sink. The default alone never permits export to your own collectors: that needs `"enabled": true` written in a config file, or `KIROCREW_TELEMETRY=1`. The public build's `kiro-telemetry` destination is the exception (see below). Turning it off (`false`, `KIROCREW_TELEMETRY=0`, `DO_NOT_TRACK=1`, or `kirocrew telemetry disable`) makes metric call sites cheap no-ops. |
| `telemetry.otlp_endpoint` | `""` (empty) | Nothing leaves the machine. Local JSONL sink only. |
| `telemetry.otlp_endpoints` | `[]` (empty) | Same: no extra collectors. See [Several collectors](#several-collectors-otlp_endpoints). |
| OTLP exporter package | installed | A base dependency. Installing it starts no egress. |

Collection and egress to your own collector are deliberately separate switches.
Collection gives you the local sink and the Telemetry panel and does **not** send
anything to a collector of yours. That egress needs the endpoint set *and*
collection turned on explicitly rather than by default.

The local sink is never replaced by OTLP — it is additive. When you configure an
endpoint you get both readers, so the dashboard keeps working and you keep a
local copy.

## Turning it on

### 1. Install the exporter

The exporter is a base dependency, so a current install already has it. An
install from before it became one can add it. From a source checkout, install the
declared extra without replacing the editable Kiro Crew install:

```bash
pip install -e ".[otlp]"
```

For an existing install, install the extra's pinned distribution directly:

```bash
pip install "opentelemetry-exporter-otlp-proto-http==1.44.0"
```

The project is not published on the default package index, so
`pip install "kirocrew[otlp]"` is not a supported command. The exporter uses
**OTLP over HTTP only** — there is no gRPC exporter, so your collector needs its
OTLP receiver's `http` protocol enabled (port 4318 by convention, not 4317).

If the exporter package is missing but an endpoint is configured, Kiro Crew logs
a warning and stays local-only rather than failing to start.

### 2. Opt in to collection explicitly

Recording is on by default, but a default never permits export: write the
switch yourself. Either edit `~/.kiro/crew/config.json`:

```json
{
  "telemetry": {
    "enabled": true,
    "otlp_endpoint": "http://localhost:4318/v1/metrics"
  }
}
```

or set the environment variable, which overrides the config flag in both
directions and is the convenient form for containers and one-off debugging:

```bash
KIROCREW_TELEMETRY=1 kirocrew gateway
```

**`otlp_endpoint` is the full signal URL, including `/v1/metrics`.** It is passed
to the exporter as-is; no path is appended for you. `http://localhost:4318` alone
will not work.

### 3. Confirm egress started

On startup the gateway logs the local sink and, separately, the fact that metrics
are leaving the machine:

```
telemetry enabled; local JSONL sink at /home/you/.kiro/crew/metrics (otlp=on)
telemetry OTLP export active; metrics leave this machine (telemetry.otlp_endpoint)
```

The second line is the one to look for. The endpoint value is never logged — only
the destination name — so a credential embedded in the URL does not end up in the
journal.

### Several collectors: `otlp_endpoints`

`telemetry.otlp_endpoints` is a list. Each entry is its own destination with its
own exporter, so two collectors can receive different things. When
`otlp_endpoint` is also set, it is the first destination and keeps working exactly
as above; the list adds to it.

```json
{
  "telemetry": {
    "enabled": true,
    "otlp_endpoints": [
      {
        "name": "ops",
        "endpoint": "https://collector.example.com/v1/metrics",
        "headers_env": {"Authorization": "OPS_OTLP_AUTH"}
      },
      {
        "name": "product",
        "endpoint": "https://metrics.example.org/v1/metrics",
        "temporality": "delta",
        "allow": "PRODUCT_METRICS",
        "point_attributes": {"ClientType": "desktop"},
        "resource_allow": ["service.name", "service.version"]
      }
    ]
  }
}
```

| Key | Required | What it does |
|---|---|---|
| `endpoint` | yes | Full `http://` or `https://` signal URL, `/v1/metrics` included. |
| `name` | no | Shown in logs and in Settings -> Privacy instead of the URL. Letters, digits, `.`, `_`, `-`; at most 64 characters. Defaults to `otlp_endpoints.<index>`. |
| `enabled` | no | `false` turns the entry off. A disabled entry is not checked. |
| `headers_env` | no | Header name -> environment variable name. The value is read from the gateway's environment when the exporter is built, so a secret is never in `config.json`. If the variable is unset or blank, that entry sends nothing and a warning names the variable. There is no key for a literal header value: an entry with a `headers` key is skipped with a warning that points here. |
| `temporality` | no | `""` (the default described in [Temporality](#temporality-the-setting-that-decides-whether-your-backend-accepts-the-data)), `"cumulative"` or `"delta"`. A value here pins every instrument kind for this entry only, and `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE` does not move it. `"delta"` is the OpenTelemetry delta preset: counters and histograms delta, up-down counters cumulative. |
| `allow` | no | A list of full metric names, or the preset name `"PRODUCT_METRICS"` (the reviewed list in `src/kiro_crew/metrics/product_metrics.py`). Without it the entry gets every metric except a held one: a name in `HELD_FROM_EXPORT` (`src/kiro_crew/metrics/product_metrics.py`) reaches no destination, whatever its `allow` says. An unknown preset name refuses the entry rather than sending everything. |
| `point_attributes` | no | Fixed labels added to every data point of this entry. Keys come from a reviewed set (`ClientType` and `machineId` today); values are short constants (letters, digits, `.`, `_`, `-`). |
| `resource_allow` | no | Keep only these resource keys on this entry's batches. |

An entry sends only the headers it names in `headers_env`. The process-wide
`OTEL_EXPORTER_OTLP_METRICS_HEADERS` / `OTEL_EXPORTER_OTLP_HEADERS` variables, and
the OpenTelemetry credential-provider variable, apply to `otlp_endpoint` only. A list entry with no `headers_env` sends no
authentication at all, so a credential you set for one collector never reaches a
second host you add later. To send the same credential to a list entry, name its
variable in that entry's `headers_env`.

A malformed entry is skipped with one warning that names the entry and the field,
never a value, and the other entries keep working. At most 16 entries are read;
the bound only stops a pasted list from starting hundreds of export threads.

Every entry goes through the same gates as `otlp_endpoint`: nothing is sent while
collection is off (`telemetry.enabled`, `KIROCREW_TELEMETRY`), a policy's
`capabilities.telemetry` `otlp_hosts` list decides which hosts may receive
metrics, and Settings -> Privacy lists every entry by name as a place metrics go.
An entry counts there even while it sends nothing for a reason that can clear on
its own, such as an unset `headers_env` variable. The list, like `otlp_endpoint`,
can only be set in `config.json`, not from the dashboard.

#### LTS build: the policy names the collector

In an LTS build your `telemetry.otlp_endpoint` and `telemetry.otlp_endpoints`
are ignored. The admin's security policy names the collector instead, as
`capabilities.telemetry.otlp_endpoint`, and metrics go there (still only while
collection is on). With no endpoint in the policy, no metrics leave the machine.
The LTS build also sends no daily heartbeat, install receipt or
feedback survey.

#### Collectors a build ships

A build of Kiro Crew can ship a collector of its own. It does so in code, through
its telemetry provider (`TelemetryProvider.otlp_destinations`), not as an entry in
your `config.json`. The public build ships one, `kiro-telemetry`, described in
[The Kiro telemetry destination](#the-kiro-telemetry-destination). What that means for you:

- Your own entries still work next to it, as long as the build keeps them (the
  public provider's list is `otlp_endpoints.config_destinations(cfg)`, which a
  build's provider is expected to return first).
- Config cannot remove or turn it off, and an entry of yours cannot repoint it.
  Settings -> Privacy lists it as included by the build.
- It never bypasses the gates above. Turning collection off stops it, and a
  policy can refuse its host.

An LTS build ignores `otlp_endpoint` and `otlp_endpoints` from local
config; collectors the build ships still
apply, under the policy.

#### The Kiro telemetry destination

The public build sends the reviewed [`PRODUCT_METRICS`](#the-product_metrics-preset)
list to the Kiro telemetry endpoint (`https://telemetry.us-east-1.kiro.dev/v1/metrics`),
next to any collector of your own. It is listed as `kiro-telemetry` in Settings ->
Privacy and in `kirocrew telemetry status`.

Unlike your own collectors, it exports whenever recording is on, by default or
by choice: no `"enabled": true` has to be written, and nothing waits for a notice
to be acknowledged. The data points carry a hash of the install id and nothing
that names you (see below). The exception is the sign-in request, which is sent
with your sign-in token and links this install's usage to your Kiro account
([The sign-in event](#the-sign-in-event-the-one-request-that-names-you)). Settings -> Privacy shows that it is on, and a start
prints one line saying so, once per notice version.

It does not stop the Settings switch or `kirocrew telemetry enable` from turning
recording on. Only your own collectors do that.

| Host | Sent? |
|---|---|
| Recording on (by default or by choice) | Yes |
| An upgrade that had turned the heartbeat off, `"enabled": false` or a non-bool value, `kirocrew telemetry disable`, `KIROCREW_TELEMETRY=0`, or `DO_NOT_TRACK=1` | No: recording is off |
| A policy's `otlp_hosts` list that does not permit `telemetry.us-east-1.kiro.dev` | No |
| LTS build (the policy names the collector, or none) | No: not part of that build's list |
| CI runner (`CI`, `GITHUB_ACTIONS`, ...) | No: not listed, same rule as the daily heartbeat |
| A non-default `KIROCREW_HOME` (a dev home, a pod, a worktree preview) | Yes, by the same rules as any other home; the daily heartbeat still skips it |

A written `"enabled": false` stays off, including the one builds before recording
was on by default wrote into every new config. Kiro Crew does not ask about it
again; turn recording on in Settings -> Privacy or with `kirocrew telemetry enable`.

Each data point carries `ClientType=kiro-crew` and `machineId`, the same
SHA-256 of the install id that every request carries as `x-kiro-machineid`
(the endpoint does not copy the header onto the points it stores, and a point
with no identity is dropped before product analytics). The batch's resource keeps
only service name and version, Python runtime, `kirocrew.harness` and
`kirocrew.process.role`: no install id, no pid, no OS type, nothing under `host.*`.
No sign-in token or other credential is sent with these batches. The process-wide `OTEL_EXPORTER_OTLP_*` header,
credential and certificate variables are never applied to it.

##### The sign-in event: the one request that names you

One request is the exception. After a Google or GitHub sign-in from the
dashboard on the same machine (the loopback sign-in) saves its token, Kiro Crew
sends ONE request with two data points to the same endpoint. It is sent only
while this destination is sending (recording on, by the same rules as the table
above), only while the `otlp_hosts` policy in force at the moment of the send
permits `telemetry.us-east-1.kiro.dev` (asked per send, so a policy installed
while Kiro Crew runs stops it at once), only when the sign-in page returned its
analytics device ID, and at most once per sign-in. Both points go out together
or neither does.

| What | Value |
|---|---|
| Header `Authorization` | `Bearer` and the Kiro access token that sign-in just saved. The endpoint turns it into its own pseudonymized user id, which is what lets either point name your Kiro account. |
| Header `x-kiro-profile-arn` | The profile ARN that came with that token. The endpoint needs it to check a Google or GitHub token; without it the request is refused. |
| Header `x-kiro-machineid` | The same install-id hash as every request |
| `kirocrew.auth.signed_in` | `Feature` = `auth`, `Activity` = `signed_in`, `amplitude_device_id` (the sign-in page's own analytics device ID, unchanged), `ClientType` = `kiro-crew`, `machineId`. Links the sign-in page visit to your Kiro account. |
| `kirocrew.auth.identified` | `Feature` = `auth`, `Activity` = `identified`, `ClientType` = `kiro-crew`, `machineId`; no `amplitude_device_id`. Product analytics then keys it on this install's `machineId`, the key every other Crew metric from this install is keyed on, so it **links this install's Kiro Crew usage, before and after the sign-in, to your Kiro account**. |
| Resource | `service.name` and `service.version` only |

After this request, your Kiro Crew product metrics from this install are no
longer anonymous in product analytics: they are attributed to the Kiro account
that signed in (on a shared install, the account that signed in last). The
metrics themselves still carry no token, account or e-mail; the link is made
on the receiving side from this one signed request.

The sign-in page adds its device ID only when Kiro Crew asks for it
(`state_ext=amp1` on the sign-in URL) and the page has a device ID to give,
which a browser without analytics consent does not. The device ID is held in
memory for this one request; it is not saved with the token and not logged. No
other destination, including your own collectors and the local metrics files,
receives either point: neither is recorded by the metrics recorder, and neither
is in `PRODUCT_METRICS`. A failed or slow send does not delay or fail the
sign-in. The organization sign-in, Builder ID, IAM Identity Center and the
device-code sign-in send nothing.

### Other settings worth knowing

| Key | Default | Notes |
|---|---|---|
| `telemetry.export_interval_seconds` | `60` | Applies to both readers. |
| `telemetry.local_dir` | `~/.kiro/crew/metrics` | Local JSONL shard directory. |
| `telemetry.retention_days` | `30` | `0` never prunes by age. |
| `telemetry.max_total_mb` | `100` | `0` never prunes by size. |

## Temporality: the setting that decides whether your backend accepts the data

Counters can be exported two ways. **Cumulative** sends the running total every
interval; **delta** sends only what changed since the last export. Backends
disagree about which they want, and sending the wrong one is the most common
reason metrics arrive but look wrong — a cumulative counter graphed as a rate, or
a delta counter treated as a total that appears to reset constantly.

Kiro Crew exports **delta** by default, for counters, up-down counters and
histograms alike. That is the same encoding its local JSONL sink uses, so both
destinations describe the same instrument the same way; it is also the cheaper
one, because a cumulative histogram re-sends every bucket of every series on
every interval whether or not anything happened, while an idle delta series sends
nothing at all.

To match a backend that wants something else, set the standard OpenTelemetry
variable. When it is set, Kiro Crew passes no preference of its own and the
setting is in full control:

```bash
# Cumulative — the OpenTelemetry default. CloudWatch, Prometheus-style backends.
OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=CUMULATIVE

# Delta — what Datadog and most product-analytics ingests expect. Equivalent
# to the unset default for every instrument Kiro Crew currently emits (the
# unset default also maps up-down counters to delta; this value keeps them
# cumulative, and Kiro Crew emits none).
OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=DELTA

# Delta for counters and histograms, cumulative for up-down counters.
OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=LOWMEMORY
```

Set it in the gateway's environment, not the collector's — it governs how Kiro
Crew *encodes* what it sends.

Two things are unaffected by this setting, and knowing that saves debugging time:

- **Gauges have no temporality at all.** Every instrument reporting a
  point-in-time reading (thread counts, memory, CPU and GC totals, install
  inventory, the probe-failure count) is a gauge, so the preference does not
  apply to them. Nothing Kiro Crew exports is a cumulative sum, which is what
  lets a consumer aggregate one datapoint at a time instead of holding
  whole-hour state per host.
- **The local JSONL sink always uses delta** for counters and histograms,
  whatever this variable says. It is a separate reader with its own encoding, and
  the dashboard aggregator depends on it.

### If you already export these metrics

These five instruments are gauges that hold lifetime totals, under these
names:

- `kirocrew.process.cpu.seconds`
- `kirocrew.process.gc.collections`
- `kirocrew.process.gc.collected`
- `kirocrew.process.gc.uncollectable`
- `kirocrew.inventory.probe.failures`

Each reading is the total since the exporting process started, carried as a
gauge rather than a monotonic sum. Do not apply a counter function (`rate()`,
`increase()`, delta-from-cumulative) to them: take the difference between
consecutive samples instead.

Handle a restart the way you would for any gauge you difference: **clamp negative
increments to zero**. `service.instance.id` identifies the INSTALL, not the
process, so a restart does not automatically start a new series at your backend —
and if the new process happens to reuse the old PID (the kernel wraps through
`pid_max`), the resource labels are identical while the totals begin again near
zero, so one consecutive-sample difference across that boundary comes out
negative. That is one datapoint at a restart boundary, not a corrupted series, and
a clamp is the standard treatment.

Kiro Crew's own dashboard is not exposed to this: the local JSONL exporter stamps
each record with the writing process's OS start-time token, and the aggregator
keys each stream by (PID, that token), so a reused PID lands in a brand-new
stream. The token is deliberately host-local and reboot-unique, so it never leaves
the machine — which is why an OTLP consumer has to do the clamp instead.

You can also convert temporality inside the collector with the
`cumulativetodelta` processor, which is the better lever when one collector feeds
two backends that disagree.

## Collector configuration

The examples below are collector configs. Point Kiro Crew at the collector's OTLP
HTTP receiver and let the collector fan out.

**Distribution matters.** The `otelcol` core distribution ships the OTLP receiver
and a small set of exporters. The vendor exporters below (`awsemf`, `datadog`)
are only in **`otelcol-contrib`**. Using core and wondering why an exporter is
"unknown type" is the usual first mistake.

**These samples are illustrative, not tracked.** Vendor exporter options change
with collector and vendor releases that this repository does not follow, so treat
each vendor's own collector documentation as authoritative and these blocks as a
starting shape. What is stable — and what this page actually owns — is the Kiro
Crew side: the two consent switches, the full-signal-URL requirement, and the
temporality preference.

### Shared receiver

Every example starts here:

```yaml
receivers:
  otlp:
    protocols:
      http:
        endpoint: 127.0.0.1:4318
```

Bind to `127.0.0.1` when the collector runs on the same host as the gateway. A
`0.0.0.0` bind accepts metrics from anywhere on the network and needs its own
authentication story.

### Amazon CloudWatch

The `awsemf` exporter writes CloudWatch Embedded Metric Format, which turns each
metric into a CloudWatch metric via a log group.

```yaml
exporters:
  awsemf:
    region: us-west-2
    namespace: KiroCrew
    log_group_name: /kirocrew/metrics

service:
  pipelines:
    metrics:
      receivers: [otlp]
      exporters: [awsemf]
```

Use `CUMULATIVE` temporality with this path. Credentials come from the
collector's own environment via the standard AWS chain, so the collector needs
`logs:PutLogEvents` and `logs:CreateLogStream` on that log group.

### Datadog

```yaml
exporters:
  datadog:
    api:
      key: ${env:DD_API_KEY}
      site: datadoghq.com

processors:
  # Datadog expects delta counters. Convert here if you would rather not set the
  # temporality preference on every gateway.
  cumulativetodelta: {}

service:
  pipelines:
    metrics:
      receivers: [otlp]
      processors: [cumulativetodelta]
      exporters: [datadog]
```

Set `DD_API_KEY` in the collector's environment rather than inlining it.

### Any other OTLP-compatible backend

Most analytics and observability services accept OTLP/HTTP directly. Forward with
`otlphttp` and add whatever authentication header that service documents:

```yaml
exporters:
  otlphttp/vendor:
    endpoint: https://otlp.example-vendor.com
    headers:
      authorization: ${env:VENDOR_API_KEY}

service:
  pipelines:
    metrics:
      receivers: [otlp]
      exporters: [otlphttp/vendor]
```

Check that vendor's documentation for three things, because they vary: the exact
endpoint (some want the base URL and append `/v1/metrics` themselves, others want
the full signal path), the header name, and the temporality they expect.

One pipeline can also carry several exporters, which is the reason to run a
collector at all rather than pointing the gateway straight at a vendor.

## What gets exported

The OTLP reader shares one meter provider with the local JSONL sink, so every
`kirocrew.*` instrument the process records is exported — counters, histograms
and gauges alike. The full roster lives under "Instrumented signals" in
[`../system-specs/modules/metrics.md`](../system-specs/modules/metrics.md). The
gauge families are these two:

- **`kirocrew.process.*`** — this process's own resource behavior: Python and OS
  thread counts, open file descriptors, current and peak RSS, cumulative CPU
  seconds, and per-generation GC counters. This family also carries histograms
  (sampled RSS and CPU utilization).
- **`kirocrew.inventory.*`** — what this install has configured: active cron jobs,
  armed monitor loops, installed skills, whether memory has been migrated,
  knowledge-source and lesson counts, MCP server counts by class, and a
  fixed set of feature switches. Plus `kirocrew.inventory.probe.failures`, which is
  absent on a healthy host and appears only when a probe cannot read its source —
  that is how you tell a broken probe from a host that stopped exporting, since
  both otherwise look like a missing series.

One threshold is worth knowing when you set alerts on the counts, because it is
the product's own limit rather than a round number: `200` is the point the lesson
store starts pruning. The gauges publish the raw number and leave the banding to
your queries, so you can move that line without a Kiro Crew change.

Resource attributes identify the sending process and are attached to every
series, so they are what you group by. `service.name` is always `kirocrew`.

### A destination can receive less than everything

The paragraph above describes the destination you configure: `otlp_endpoint`
sends your own collector every instrument the process records, under the full
resource, with no attribute Kiro Crew added on its way out. That is unchanged and
is what this guide is about.

A destination is also allowed to receive only PART of that. `OtlpDestination`
carries three optional fields. An `otlp_endpoints` entry sets them with the keys
of the same names, and a build that assembles its own destination can set them
too (a build can also set a fourth, `named_entity_namespaces`, below):

- `allow` -- only metrics whose name is in this set are sent. Unset means
  everything, which is what your endpoint gets.
- `point_attributes` -- fixed key/value pairs added to every data point of that
  destination. The reviewed keys today are `ClientType` and `machineId`.
- `resource_allow` -- that destination's batches carry a resource reduced to these
  keys, so a destination that may see only `service.name` and `service.version`
  does not receive `service.instance.id`.

A build can name the apps of a registry it ships, as `<namespace>.<name>` in `Entity`.
A destination receives those values only when it lists the namespace in
`named_entity_namespaces`; a destination that says nothing is sent `private`. Your
`otlp_endpoints` entries and the local JSONL sink see every name. Nothing is named
unless the build declares the registry.

A personal app (one with no store id) is `private` too, unless the build's own
destination lists `personal` in `named_entity_namespaces`. Then that destination,
and only that one, receives `personal.<16 hex>`: a random id made on your machine
the first time the app is seen, never derived from its name, path or URL. Your
`otlp_endpoints` entries get `private`. At most 50 ids a day are sent; the rest are
`personal.other`. Turn it off with `telemetry.personal_app_ids: false`.

Three things to take from this if you operate a collector:

- **Your destination is not affected by another one.** Each destination's
  narrowing is applied to its own exporter, so nothing another destination
  declares can add an attribute to, or remove a metric from, what reaches yours.
- **The local JSONL sink is never narrowed.** It records everything the process
  collected, under the full resource, which is what makes it the place to check
  what was actually measured on a machine.
- **A narrowing can only reduce.** None of the three fields can add a metric, relax
  the consent gate, or bypass the attribute sanitiser; a destination that sets
  none of them behaves exactly as this guide describes.

### The `PRODUCT_METRICS` preset

`"allow": "PRODUCT_METRICS"` sends only the reviewed names below, from
`src/kiro_crew/metrics/product_metrics.py`. Each is a counter or a gauge, and
every attribute value on it comes from a closed set. Histograms,
`kirocrew.process.*` and `kirocrew.turn.tokens` are not in it.

| Group | Metrics (`kirocrew.` prefix omitted) |
|---|---|
| Sessions and turns | `session.started`, `session.idle_expired`, `subagent.spawned`, `subagent.completed`, `context.compactions`, `turn.completed`, `turn.timeout.cause` |
| Crew sessions | `crew.session.started`, `crew.turn.started`, `crew.session.tree.depth`, `crew.session.tree.child`, `crew.session_control.calls` |
| Work ledger and conductor mode | `work.created`, `work.item_closed`, `work.dispatches`, `work.reports`, `crew_mode.turned_on`, `crew_mode.new_chats`, `crew_mode.runs_finished`, `crew_mode.steers_per_run`, `crew_mode.worker_waits` |
| Features | `cron.fires`, `artifact.created`, `workflow.runs`, `approval.decisions`, `autonudge.loops.started`, `autonudge.loops.stopped`, `autonudge.ticks`, `monitor.decisions`, `webhook.requests`, `memory.recalled`, `lesson.injected`, `skill.lazy_load.count`, `app.installed`, `app.updated`, `app.uninstalled`, `app.session_started`, `app.run_time`, `app.credits`, `app.present`, `app.opened`, `app.foreground_time`, `channel.message.received`, `approval_mode.turns`, `ui.control.clicked`, `onboarding.step`, `feature.used` |
| Inventory (gauges) | `inventory.crons.active`, `inventory.monitor_loops.active`, `inventory.skills.installed`, `inventory.memory.migrated`, `inventory.knowledge.documents`, `inventory.lessons`, `inventory.mcp.servers`, `inventory.config.toggle`, `inventory.probe.failures`, `inventory.members`, `inventory.voice.provider` |
| Voice | `voice.stt.started`, `voice.stt.ended`, `voice.stt.errors`, `voice.unavailable`, `voice.tts.replies` |
| Recommendations | `tips.feedback`, `tips.context_pick`, `tips.arm`, `feature_video.status`, `milestone.panel_opened`, `milestone.starter_clicked`, `milestone.reached`, `milestone.skipped`, `milestone.mark_all_done`, `milestone.notice_shown`, `milestone.features_completed` |
| Chat runtime sharing | `chat_runtime_share.toggled`, `chat_runtime_share.placed`, `chat_runtime_share.processes`, `chat_runtime_share.tenants`, `chat_runtime_share.rss_sampled`, `chat_runtime_share.reclaimed`, `chat_runtime_share.process_died`, `chat_runtime_share.turn_started`, `chat_runtime_share.turn_ended`, `chat_runtime_share.kas_queued`, `kas.engine_install` |
| Decision calls | `decisions.calls`, `decisions.burst` |

`feature.used` counts days of use, not uses: at most one point per home, per
feature, per local day, with `feature` (one of the counted features, `install`
once for a new home, or `other`), `use` (`first` / `again`), `age` (the home's
age at the use, in buckets, or `unknown`) and `days_28` (days of use in the 28
ending today, in buckets, or `unknown`) ([metrics spec](../system-specs/modules/metrics.md#feature-days)).

Retired: `app.task.completed` (Papyrus compiles) is not sent. Its manifest row
stays, marked `deprecated`, and the name is not reused; a collector can still
receive it from an older build.

`PRODUCT_METRICS` groups its names by the question they answer. One group covers
in-product recommendations (feature tips, the Explore panel, feature videos):

| Metric | Attributes |
|---|---|
| `kirocrew.tips.feedback` | `Feature` = `tips`, `Activity` (the action: `shown` / `ack` / `dismiss` / `snooze` / `helpful` / `expanded` / `optout` / `optin` / `other`), `Entity` (a shipped curated or exploratory tip id, an exploratory tip id the edition pool serves, an edition tip id the edition lists in `TipsPool.metric_tip_ids`, a shipped feature doc name, or `other`), `source` (`curated` / `catalog` / `generated` / `exploratory` / `other`), `pick` (`context` / `rotation` / `holdout` / `other`: how the tip was chosen; `holdout` for a card tip picked on an install kept out of the tip rotation; `other` while contextual tips are off, and for a tip offered before a gateway restart), `arm` (`treatment` / `holdout` / `other`: the install's tip-rotation arm when the reaction is saved, `other` for the one-line tips and for an install with the rotation off or no install id) |
| `kirocrew.tips.context_pick` | `placement` (`card` / `thinking` / `other`), `signal` (`first_use` / `not_used` / `rate_limited` / `turn_draft` / `none` / `other`), `result` (`matched` / `no_match` / `other`). One point per new pick made with `dashboard.tips_contextual` on; none while it is off |
| `kirocrew.tips.arm` | `arm` (`treatment` / `holdout` / `other`). At least one point per install per UTC day (sent with the app rows of the daily app-presence pass), shown a tip or not: `holdout` is the 20% of installs, chosen by a fixed hash of the install id, that keep the weighted-random card pick; `treatment` rotates the card tips; `other` is `dashboard.tips_rotation` off or an install with no id. It is the count of installs per arm that the tip reactions are divided by |
| `kirocrew.feature_video.status` | `Feature` = `feature_video`, `Activity` (the status: `seen` / `dismissed` / `other`), `Entity` (a shipped feature key or `other`) |
| `kirocrew.milestone.starter_clicked`, `.skipped` | `Feature` = `milestone`, `Activity` = the last name segment, `Entity` (a catalog milestone id, `all` or `other`), `surface`, and `send` on `starter_clicked` |
| `kirocrew.milestone.reached` | `Feature` = `milestone`, `Activity` = `reached`, `Entity` (a catalog milestone id), `group`, `via`, `recommended_by` (`tip` / `explore` / `video` / `several` / `none`) |
| `kirocrew.milestone.panel_opened`, `.mark_all_done`, `.notice_shown`, `.features_completed` | `Feature` = `milestone`, `Activity` = the last name segment, plus `group` on `notice_shown` and `via` on `features_completed` |

`kirocrew.tips.context_pick` and `kirocrew.tips.arm` are plain counters on the `kiro_crew` scope, with their attributes as listed. The other nine are the behavioral metrics (`BEHAVIORAL_METRICS` in
`src/kiro_crew/metrics/behavioral_metrics.py`), with nine more from the features
group, `kirocrew.app.installed`, `kirocrew.app.updated`,
`kirocrew.app.uninstalled`, `kirocrew.app.session_started`, `kirocrew.app.run_time`,
`kirocrew.app.credits`, `kirocrew.app.present`, `kirocrew.app.opened` and `kirocrew.app.foreground_time`: `Feature` = `app`, `Activity` = the last name segment,
`Entity` (a shipped built-in's or a store app's name, `<namespace>.<name>` for an app from a registry the build names, else `private`),
`entity_version` (that app's version when it is `N.N.N`, `other` for a pre-release
or build suffix, `private` for a private app), and `via` (`store` / `default` /
`other`) on `installed` and `updated`, `keep_data` (`true` / `false`) on
`uninstalled`, `kind` (the session's `session_kind`) on `session_started`, counted
beside `kirocrew.session.started` when the session's provider is owned by an app.
`run_time` (unit `s`) adds each finished turn's wall seconds,
rounded up, in a session an app owns, with `duration`, that turn's bucket
(`le_10s` / `le_1m` / `le_5m` / `le_15m` / `le_1h` / `le_4h` / `gt_4h` /
`other`); a turn with no duration adds nothing. `credits` (unit `credit`) adds
each finished turn's credits in a session an app owns, with no other
attribute; a turn that billed no credits (zero, or a backend that bills in
dollars) adds nothing. `present` counts each installed
app once per UTC day, with `status` (`enabled` / `disabled` / `other`) and
`backend` (`none` / `running` / `stopped` / `other`). `opened` carries `surface` (`page` / `popout` / `desktop` / `shortcut` / `other`), and
`surface` (`page` / `popout` / `other`) and `duration` (`le_10s`, `le_1m`, `le_5m`,
`le_15m`, `le_1h`, `le_4h`, `gt_4h`, `other`) on `foreground_time`, whose value is
the seconds an app page was visible (unit `s`, spans under 1 s not counted, one
span cut to 24 h). `opened` and `foreground_time` count **owner views only**: the
dashboard sends them (and the desktop app sends `opened` for a press of an app's
desktop shortcut) through the owner-only `POST /api/telemetry/app-view`, so a
non-owner's or a Shared Crew teammate's tabs add nothing, while `session.started` and the turn metrics count
every session. Do not divide one population by the other. Each records one thing a person
or an app did. They are exported under the instrumentation scope `kiro.crew`, so a
collector can admit user behavior by scope without taking the inventory gauges.
Every other metric uses the scope `kiro_crew`. `Feature` and `Activity` are
constants or values the emit site already closed; `Entity` carries the closed
target id that earlier releases sent as `feature` or `milestone`.

`kirocrew.onboarding.step`, from the features group, is a behavioral metric too.
It counts each first-run step a person finished: `Feature` = `onboarding`,
`Entity` (the step: `start` / `import` / `tour` / `first_message` / `other`) and
`Activity` (how it ended: `sign_in` / `kiro_cli` / `own_harness` / `skip` on
`start`; `done` / `skip` on `import` and `tour`; `done` on `first_message`; else
`other`). On `import`, `done` means the person ran an import, whatever it brought
in, and `skip` means they left without running one. `start` is first run's first page, shown only where first run asks for
a sign-in or a harness. The dashboard owner's tab reports the first three steps
through the owner-only `POST /api/telemetry/onboarding-step`, and the gateway
counts `first_message` when the install's first message is sent, except where a
policy denies `capabilities.milestones`. An Import setup that passes by itself
because nothing was found to import is not counted. Each step is counted once per
install, with one exception: a skipped first page saves nothing, so it is asked
again on the next load and counted again until first run is finished. Like every
metric here it is recorded only while recording is on.

The voice group (`src/kiro_crew/metrics/voice.py`) answers what a speech
provider's own backend cannot: which provider each install uses, and how
dictation and spoken replies end. `provider` is a built-in name, `registered` for
a provider an edition registers through the speech seam, or `other`. Latency and
length are bucket attributes, because the preset takes no histograms.

| Metric | Attributes |
|---|---|
| `kirocrew.inventory.voice.provider` | `kind` (`stt` / `tts`), `provider`; value 1 |
| `kirocrew.voice.stt.started` | `provider` |
| `kirocrew.voice.stt.ended` | `provider`, `outcome` (`ok` / `error` / `timeout` / `refused` / `other`), `duration` (`lt_10s` … `gt_60m`), `first_partial` (`lt_500ms` … `gt_5s` / `none`), `transcript` (`nonempty` / `empty`) |
| `kirocrew.voice.stt.errors` | `provider`, `code` (a dictation error code or `other`) |
| `kirocrew.voice.unavailable` | `reason` (`forbidden_origin` / `stt_disabled` / `provider_off` / `streaming_off` / `provider_not_streaming` / `busy` / `other`) |
| `kirocrew.voice.tts.replies` | `provider`, `outcome` (`ok` / `cancelled` / `busy` / `invalid` / `unavailable` / `sandbox_refused` / `error`), `first_audio` (`lt_500ms` … `gt_5s` / `none`) |

The chat runtime sharing group (`src/kiro_crew/metrics/chat_runtime_share.py`)
answers whether the `chat_runtime_sharing` preview is ready to be on by default:
who turned it on, what it saved, whether a shared chat's turn starts later, and
how many chats one crash takes down. Adoption is
`kirocrew.inventory.config.toggle{key=preview_chat_runtime_sharing}`. `tenants` is
the chat lease count on the process (`0` / `1` / `2` / `3` / `4-7` / `8-10` /
`11+`; `8-10` holds the default per-process cap of 10); `2` and up is a shared
process. Releases before this split reported every count from 4 up as `4+`.

| Metric | Attributes |
|---|---|
| `kirocrew.chat_runtime_share.toggled` | `state` (`on` / `off`) |
| `kirocrew.chat_runtime_share.placed` | `outcome` (`spawned` / `joined` / `refused`), `reason` (a refusal branch name or `none`), `tenants` (after the placement, or `none` on a refusal), `tree` (`chat` / `bot`, or `none` on a refusal), `harness` (the chat's harness; `reason=harness_switched_off` is that harness's own switch off; `reason=auto_permission_mode` is a claude chat in Auto permission mode, kept on its own process) |
| `kirocrew.chat_runtime_share.processes`, `.tenants` | none; gauges over live processes placed by sharing, so `tenants - processes` is processes saved |
| `kirocrew.chat_runtime_share.rss_sampled` | `tenants`, `rss` (`le_512m` … `gt_8g`); one per shared process per RSS watchdog tick |
| `kirocrew.chat_runtime_share.reclaimed` | `reason` (`rss`) |
| `kirocrew.chat_runtime_share.process_died` | `expected` (`true` / `false`), `tenants` |
| `kirocrew.chat_runtime_share.turn_started` | `tenants`, `delay` (`le_1s` … `gt_60s`, prompt written to first event), `shared` (`true` / `false`: whether the process was placed by sharing; every unshared turn, preview off included, reads `false`), `harness` |
| `kirocrew.chat_runtime_share.turn_ended` | `tenants`, `outcome` (the `kirocrew.turn.completed` outcome set), `harness` |
| `kirocrew.chat_runtime_share.kas_queued` | `tenants` |
| `kirocrew.kas.engine_install` | `outcome` (`installed` / `failed` / `host_unsupported`), `caller` (`spawn` / `dashboard` / `startup` / `other`) |

None carries a tip id, a video id, a timestamp or tip text. `recommended_by` is
computed on the machine from a 14-day local record and only the label is sent;
the record itself stays in the owner-only milestones state file. The rules are
in [`../system-specs/modules/metrics.md`](../system-specs/modules/metrics.md),
"Recommendation attribution".

The decision calls group (`src/kiro_crew/metrics/decision_calls.py`) gives a
hosted decision provider what it needs to size per-user capacity: the sustained
call rate, the peak one-second rate, and how calls end. `decisions.calls` counts
every decision call that reaches the gate's log write, the row the local
decision log records, counted before the append: a row the log drops (its daily
size cap, a write error) still counts, and a refusal that returns before the
write counts nothing. `decisions.burst` counts the seconds in which at least N calls started.
Each point marks one threshold crossed: some one-second window reached N
attempts. Take the increase of each `at_least` series over an interval (for a
delta counter, the sample itself; for a cumulative counter, a reset-aware
increase such as PromQL `increase()`, because a recorder rebuild, for example
after a retention change, starts the counters again from zero). Prefer delta
export for burst queries: a series is first exported at its first crossing, with
no zero point before it, so a cumulative backend that does not ingest the
series' start time as a zero (Prometheus without created-timestamp zero
ingestion, for one) reads that first crossing as the baseline, and `increase()`
reports no crossing until a second one arrives. The increase of a series counts thresholds crossed during the interval; the
window that crossed one can include attempts that started just before the
interval began, because a window does not split at a collection. So the highest
`at_least` with a non-zero increase is a lower bound on the peak one-second attempt
rate reached around that interval: twelve attempts in one second cross `ge_10`
but not `ge_20`, and `ge_50` has no upper bound. It can also miss attempts: a
burst that straddles a second boundary splits across two windows, attempts made
while the recorder is being rebuilt, or before anything in the process has built
it (the gateway builds it at boot), are skipped, and a retry a provider makes
inside its own call is never counted. Read it as a lower bound on how bursty an
install's decisions are, not as a quota: size a provider's limits from the
provider's own request telemetry. Only attempts made while telemetry is on count
toward a window. Call latency is the histogram
`kirocrew.decisions.latency`, which is not in the preset.

| Metric | Attributes |
|---|---|
| `kirocrew.decisions.calls` | `point` (a decision point this build ships, or `other`), `lane` (`endpoint` / `llm` / `other`), `provider_kind` (`hosted` / `local` / `session_llm` / `edition` / `other`), `outcome` (`ok` / `timeout` / `provider` / `refused` / `scrubbed` / `invalid` / `other`) |
| `kirocrew.decisions.burst` | `provider_kind`, `at_least` (`ge_1` / `ge_2` / `ge_5` / `ge_10` / `ge_20` / `ge_50`) |

Neither carries a session, a model id, an endpoint address, a provider's refusal
reason or any decision text.

### Metric schema contract

Dashboards and queries downstream are built on the names, units and attribute
values above, and they keep reading data from older releases. So the exported
schema is append-only: a metric, an attribute key or an attribute value can be
added, but never removed, renamed or given a new meaning. A metric's kind,
unit, instrumentation scope and temporality never change either. To change one
of those, add a metric under a new name and deprecate the old one.

`src/kiro_crew/metrics/schema_manifest.json` lists every metric in
`PRODUCT_METRICS`: its kind, unit, scope, temporality, attribute keys and, where
the code closes them, the allowed attribute values. A key with no `values` list
is pinned as a key, but its values come from a catalog or a bucket function
rather than a closed list in code. The file is generated from the code; do not
edit values by hand.

Two tests in `test/metrics/test_metrics_schema.py` enforce the rule:

- The code must match the manifest. A metric, key or value the code adds without
  a manifest update fails, so every addition shows up in review. A metric, key
  or value the code stops sending fails until it is marked deprecated.
- The manifest must only grow against its copy at the base commit. A removed or
  renamed row, a removed key or value, or a changed kind, unit, scope or
  temporality fails, even when the manifest was regenerated.

CI also runs `scripts/check_metrics_schema_history.py` in its own job, Metric
Schema Only Grows. It applies the same only-grows rule against the manifest at the pull
request's merge base, with no package install, so the check does not depend on
the test run finding a base commit. It loads the rule from the base commit, so
a change cannot loosen the rule and drop a row at once. To run it locally:

```bash
METRICS_SCHEMA_BASE="$(git merge-base HEAD origin/main)" \
  python3 scripts/check_metrics_schema_history.py
```

To add a metric, key or value: change the code, then regenerate the manifest
and commit it in the same pull request.

```bash
python test/metrics_schema_helpers.py --write
```

To retire something, stop sending it and mark it in the manifest. The generator
keeps these marks when it regenerates:

| Retiring | Mark |
|---|---|
| A metric | set the row's `"status"` to `"deprecated"` |
| An attribute key | add `"status": "deprecated"` to the key's entry |
| An attribute value | move it from the key's `values` to its `deprecated_values` |

A deprecated name, key or value is never used again for something else.

### Before you build a per-host dashboard

Kiro Crew sets `service.instance.id` explicitly to a random, persisted install
identifier, so group by that attribute to distinguish machines and follow an
install across gateway restarts. It is not derived from a hostname or username.
`process.pid` is a separate resource attribute: it prevents the gateway, agents,
and app processes on one install from interleaving their per-process gauges.

That process attribute means an individual series normally turns over when a
restart receives a different PID even though the install identity stays stable.
For longitudinal host panels, aggregate the relevant process series by
`service.instance.id`; for lifetime-total gauges, also treat a new PID as a reset.
If the data home is unwritable and the install-id mint fails, Kiro Crew omits its
explicit id and the SDK may fall back to a per-process identity, so cross-restart
continuity is unavailable on that broken host.

### What these can and cannot tell you

They describe **the machines you run and have opted in**, and nothing wider.
Export needs an explicit opt-in and an endpoint, and OTLP additionally needs the
optional exporter package,
so an aggregate over these gauges is a statement about your own fleet — useful
for spotting a host that stopped scheduling crons or whose skills tree drifted,
not a measurement of how a feature is used in general. Kiro Crew's own install
analytics are a separate, deliberately unrelated channel (`beacon.py`), for
reasons its docstring sets out.

One practical consequence: `kirocrew.inventory.*` comes from the **gateway process
only**, while `kirocrew.process.*` comes from every telemetry-enabled process
(gateway, MCP gateway daemon, spawned agents). Install-level facts are identical
across those processes, so publishing them from each one would count a single host
once per process. If you see process metrics from a host but no inventory metrics,
the gateway on that host is not running or not exporting — that is the signal, not
a gap in collection.

### Traces have their own settings

This page covers the **metrics** signal. Traces are a separate switch and
endpoint: see [telemetry-otlp-traces.md](telemetry-otlp-traces.md). Pointing
`otlp_endpoint` at a `/v1/traces` or `/v1/logs` URL sends metrics there, which the
collector rejects; the gateway logs a warning naming the destination when the
endpoint's path is one of those routes. There are no log records.

### What is deliberately not exported

Reading these metrics should not tell you what a user is working on:

- **No MCP server names.** The MCP gauge publishes two counts, `first_party` and
  `third_party`. Server names are read to classify and then discarded, because a
  roster is user-chosen text — unbounded as a label and revealing as data.
- **No knowledge or lesson content.** Those two gauges publish a count and nothing
  else: no source titles, paths, or text, and no per-document attributes. The count
  is deliberately raw rather than banded — the destination is your own collector
  describing your own machines, and a band would hide exactly the growth the gauge
  is there to show.
- **No paths, endpoints, prompts, message content, or session identifiers**
  anywhere in a metric name or attribute value.
- **A subsystem that cannot answer produces no data point** rather than a zero.
  A missing series means "could not read"; a `0` means a real zero. If a series
  you expect is absent, that is the gauge telling you something.

## Verifying it end to end

### Automated

```bash
pytest test/metrics/test_otlp_wire_e2e.py
```

Two tiers. The first drives a real build through a real exporter and asserts the
instrument roster, resource-attribute fidelity, attribute values, and
temporality. The second stands up an in-process OTLP receiver on loopback,
exports to it with the real OTLP exporter, and decodes the protobuf — that tier
skips unless the OTLP exporter package is installed.

### Against a real collector

The automated tiers stop at the process boundary: they prove what Kiro Crew
serializes and puts on the wire, not what a collector does with it. Closing that
last gap needs a collector binary and outbound network, so it is a manual step —
and one worth doing once against whatever collector you actually run, rather than
against a stand-in.

Point a collector at Kiro Crew using the [Shared receiver](#shared-receiver)
config above, and give it an exporter you can read directly instead of a vendor
backend, so the payload is inspectable:

```yaml
exporters:
  # `debug` ships in every collector distribution; `file` needs a distribution
  # that bundles the contrib file exporter (the standard `otelcol` build does).
  debug:
    verbosity: detailed

service:
  pipelines:
    metrics:
      receivers: [otlp]
      exporters: [debug]
```

Then start the gateway with `otlp_endpoint` set to that collector, wait one export
interval, and read what arrived. Expect the `kirocrew.process.*` and
`kirocrew.inventory.*` gauges, any other `kirocrew.*` instruments the process has
recorded since start, and the resource attributes described above.

Some instruments are legitimately absent and their silence is not a failure: the
Linux-only OS thread gauge `kirocrew.process.threads.os` on macOS and Windows
(`kirocrew.process.open_fds` is present on all three, a descriptor count on Linux
and macOS and a handle count on Windows), and the knowledge, MCP, and
monitor-loop gauges on an install that has never ingested a document, configured a
server, or armed a loop. `kirocrew.inventory.probe.failures` is the series that
distinguishes a probe that broke from a source that is simply not there.

If you fetch a collector binary rather than using one you already run, verify it
against the checksums published with that release; each release also publishes
cosign `.sig` and `.pem` files, which are the stronger check and worth using if you
are vendoring the binary into your own infrastructure.

### By hand, with no collector at all

The quickest smoke test is to watch the local sink, which is fed by the same
recorder:

```bash
KIROCREW_TELEMETRY=1 kirocrew gateway
# after one export interval (60s by default)
ls ~/.kiro/crew/metrics/
latest="$(ls -t ~/.kiro/crew/metrics/metrics-*.jsonl | head -1)"
tail -n 1 "$latest" | python3 -m json.tool | head -40
```

If instruments appear there but not at your backend, the problem is the endpoint,
the collector, or temporality — not collection.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| No `telemetry OTLP export active` line | `otlp_endpoint` empty, or the OTLP exporter package is not installed — check for the warning naming the missing package. |
| `telemetry export waits for an explicit opt-in to recording` | Recording is on by default, and a default does not permit export. Write `"enabled": true` under `telemetry` in `config.json`, or set `KIROCREW_TELEMETRY=1`. |
| `OTLP exporter init failed` warning | Malformed endpoint. The message deliberately omits the URL, since it can carry a credential. |
| Local shards fill, nothing at the backend | Endpoint missing `/v1/metrics`, collector on 4317 (gRPC) instead of 4318 (HTTP), or the collector's `http` protocol not enabled. |
| `points at an OTLP traces route` warning | The endpoint ends in `/v1/traces` (or `/v1/logs`). This setting exports metrics only, so a trace backend such as Langfuse receives nothing. Traces use `telemetry.traces_otlp_endpoint`; see [Traces have their own settings](#traces-have-their-own-settings). |
| Metrics arrive but counters look like resets | Temporality mismatch. See the temporality section. |
| `unknown type: "awsemf"` at collector startup | Running the core `otelcol`; vendor exporters need `otelcol-contrib`. |
| One expected series is absent | That probe could not read its source. Absence is a gap, never a zero. |
| Nothing recorded at all | Collection is off: `telemetry.enabled` is `false`, `KIROCREW_TELEMETRY` is `0`, or `DO_NOT_TRACK` is set. |
