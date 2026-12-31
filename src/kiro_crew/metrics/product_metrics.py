"""``PRODUCT_METRICS`` -- the reviewed metric names a product destination may get.

The local JSONL sink and an operator's own collector receive everything the core
collects. A PRODUCT destination -- one that reports how Kiro Crew is used, back to
whoever builds it -- receives only the names below, carried by
``OtlpDestination.allow``. Everything else stays on the machine: most instruments
exist for local debugging, and the larger the exported set, the larger the privacy
question each release has to answer.

Two rules this set obeys, both enforced by ``test_product_metrics.py``:

* **Counters and gauges only.** A fixed-bucket histogram's buckets may not survive
  a receiving backend, so a distribution is exported as a bucket-labelled counter
  instead. An up/down counter is excluded for the same reason a gauge replaces it:
  "how many right now" is read from live state, not accumulated.
* **Every name is a real instrument.** Each entry is a full instrument name,
  ``kirocrew.`` prefix included, that some module actually declares. The test
  resolves each one against the declaring constant, so a typo or a renamed
  instrument fails there rather than silently exporting nothing.

Names are spelled as literals rather than imported from the declaring modules on
purpose. This set is read where a destination is BUILT, which is downstream of
``metrics.provider``; ``metrics.turns`` imports that module at module scope, so
importing the declaring constants from here would close an import cycle through
it. Keeping this module stdlib-only avoids the question entirely, and the test
does the import and asserts the two agree -- the same guarantee, one step later.

A name joins this set only in a reviewed change that also updates the exported-
metrics list in ``docs/guides/telemetry-otlp-export.md``.
"""

from __future__ import annotations

# Sessions, turns and session trees.
_SESSIONS = frozenset(
    {
        "kirocrew.session.started",
        "kirocrew.session.idle_expired",
        "kirocrew.subagent.spawned",
        "kirocrew.subagent.completed",
        "kirocrew.context.compactions",
        # Finished turns (metrics/turn_completed.py): closed outcome,
        # trigger_source, origin and harness only.
        "kirocrew.turn.completed",
        # Turns that hit the timeout ceiling: a closed `path` and two booleans.
        "kirocrew.turn.timeout.cause",
    }
)

# Crew sessions and session control (metrics/crew_log_export.py,
# metrics/session_control_calls.py). `agent_kind`, `actor`, `parent_kind` and
# `caller` fold anything outside their closed sets to `other`; `depth` and
# `nth` are fixed buckets.
_CREW = frozenset(
    {
        "kirocrew.crew.session.started",
        "kirocrew.crew.turn.started",
        "kirocrew.crew.session.tree.depth",
        "kirocrew.crew.session.tree.child",
        "kirocrew.crew.session_control.calls",
    }
)

# Work ledger and Crew Mode (metrics/work.py, metrics/crew_mode.py). Every
# attribute is a tuple-backed enum or a fixed bucket, with `other` as the
# remainder.
_WORK = frozenset(
    {
        "kirocrew.work.created",
        "kirocrew.work.item_closed",
        "kirocrew.work.dispatches",
        "kirocrew.work.reports",
        "kirocrew.crew_mode.turned_on",
        "kirocrew.crew_mode.new_chats",
        "kirocrew.crew_mode.runs_finished",
        "kirocrew.crew_mode.steers_per_run",
        "kirocrew.crew_mode.worker_waits",
    }
)

# Features: did this subsystem do its job, and how often.
_FEATURES = frozenset(
    {
        "kirocrew.cron.fires",
        "kirocrew.artifact.created",
        "kirocrew.workflow.runs",
        "kirocrew.approval.decisions",
        "kirocrew.autonudge.loops.started",
        "kirocrew.autonudge.loops.stopped",
        "kirocrew.autonudge.ticks",
        # A registered monitor kind or `other` (metrics/monitor_loops.py).
        "kirocrew.monitor.decisions",
        # Outcome folded by webhooks.metric_outcome.
        "kirocrew.webhook.requests",
        # Feature-use counters (metrics/feature_usage.py).
        "kirocrew.memory.recalled",
        "kirocrew.lesson.injected",
        "kirocrew.skill.lazy_load.count",
        # Entity is app_public_id: a built-in or store name, else `private`;
        # entity_version is app_public_version.
        "kirocrew.app.installed",
        "kirocrew.app.updated",
        "kirocrew.app.uninstalled",
        # Entity / entity_version as above; kind is the session_kind.
        "kirocrew.app.session_started",
        # Adds a turn's seconds; duration is app_duration_bucket.
        "kirocrew.app.run_time",
        # Adds a turn's credits when the backend billed any.
        "kirocrew.app.credits",
        "kirocrew.app.present",
        # Owner views only: sent through the owner-gated /api/telemetry/app-view.
        "kirocrew.app.opened",
        "kirocrew.app.foreground_time",
        # An app's own usage events (metrics/app_events.py): Entity / entity_version
        # as above, `event` and every other value from the closed lists the app
        # declares in its manifest's `telemetry` block, with `other` as the
        # remainder; `unit` on amount is one of telemetry_block.UNITS. Those lists
        # are each store app's own schema, not one this module's review covers:
        # telemetry_block bounds their shape (short identifiers, no credential-shaped
        # value), and only an app with a public store id records either name.
        "kirocrew.app.event",
        "kirocrew.app.amount",
        # At most one per app per UTC day or ISO week (metrics/app_days.py);
        # `use` is first/again.
        "kirocrew.app.active",
        "kirocrew.app.viewer_active",
        "kirocrew.app.active_week",
        # One finished turn of an app's session; outcome is TURN_OUTCOME_VALUES.
        "kirocrew.app.turns",
        "kirocrew.channel.message.received",
        # One per admitted dashboard chat turn; `mode` is a tuple-backed enum
        # of the approval-mode ids with `other` as the remainder.
        "kirocrew.approval_mode.turns",
        "kirocrew.ui.control.clicked",
        # First run, one count per finished step (metrics/feature_usage.py):
        # `step` and `action` are tuple-backed enums with `other` as the remainder.
        "kirocrew.onboarding.step",
        # Feature days (feature_days.py): at most one point per home, per feature,
        # per local day of use. `feature`, `use`, `age` and `days_28` are closed
        # lists with `other` as the remainder (feature_days.closed_point_attrs).
        "kirocrew.feature.used",
    }
)

# What is installed and switched on. Every one of these is an observable gauge
# read from live state at collection time.
_INVENTORY = frozenset(
    {
        "kirocrew.inventory.crons.active",
        "kirocrew.inventory.monitor_loops.active",
        "kirocrew.inventory.skills.installed",
        "kirocrew.inventory.memory.migrated",
        "kirocrew.inventory.knowledge.documents",
        "kirocrew.inventory.lessons",
        "kirocrew.inventory.mcp.servers",
        "kirocrew.inventory.config.toggle",
        "kirocrew.inventory.probe.failures",
        # Crewmates the person created; the count rides in the value.
        "kirocrew.inventory.members",
        # The selected dictation and reply provider (metrics/voice.py labels).
        "kirocrew.inventory.voice.provider",
    }
)

# Voice: dictation and spoken replies (metrics/voice.py). `provider` is a
# built-in name, `registered` for an edition's, or `other`; every other value is
# a tuple-backed enum or a fixed bucket. No transcript, reply text, voice id,
# language or error message is an attribute.
_VOICE = frozenset(
    {
        "kirocrew.voice.stt.started",
        "kirocrew.voice.stt.ended",
        "kirocrew.voice.stt.errors",
        "kirocrew.voice.unavailable",
        "kirocrew.voice.tts.replies",
    }
)

# In-product recommendations: feature tips, the Explore panel (milestones.py)
# and feature videos -- are they used, and does a recommended feature get used.
# Every attribute value is closed at its emit site: tip and video features are
# shipped doc names or Explore ids, milestone values are catalog keys, and
# milestone.reached{recommended_by} is one of tip / explore / video / several /
# none. No tip id, video id or timestamp is an attribute.
_RECOMMENDATIONS = frozenset(
    {
        "kirocrew.tips.feedback",
        "kirocrew.tips.context_pick",
        "kirocrew.tips.arm",
        "kirocrew.feature_video.status",
        "kirocrew.milestone.panel_opened",
        "kirocrew.milestone.starter_clicked",
        "kirocrew.milestone.reached",
        "kirocrew.milestone.skipped",
        "kirocrew.milestone.mark_all_done",
        "kirocrew.milestone.notice_shown",
        "kirocrew.milestone.features_completed",
    }
)

# Chat runtime sharing, the week of numbers that decides whether the preview
# goes on by default (metrics/chat_runtime_share.py). `tenants`, `delay` and `rss`
# are fixed buckets; every other value is a tuple-backed enum with `other` as
# the remainder. No session key, pid, path or model id is an attribute. Adoption
# itself is kirocrew.inventory.config.toggle{key=preview_chat_runtime_sharing}.
_CHAT_RUNTIME_SHARE = frozenset(
    {
        "kirocrew.chat_runtime_share.toggled",
        "kirocrew.chat_runtime_share.placed",
        "kirocrew.chat_runtime_share.processes",
        "kirocrew.chat_runtime_share.tenants",
        "kirocrew.chat_runtime_share.rss_sampled",
        "kirocrew.chat_runtime_share.reclaimed",
        "kirocrew.chat_runtime_share.process_died",
        "kirocrew.chat_runtime_share.turn_started",
        "kirocrew.chat_runtime_share.turn_ended",
        "kirocrew.chat_runtime_share.kas_queued",
        "kirocrew.kas.engine_install",
    }
)

# Decision calls (metrics/decision_calls.py): the sustained rate and the
# one-second bursts a hosted decision provider sizes per-user capacity from.
# `point` is a shipped decision point, `lane`, `provider_kind`, `outcome` and
# `at_least` are tuple-backed enums, each with `other` as the remainder. No
# session key, model id, endpoint, refusal reason or text is an attribute.
_DECISIONS = frozenset(
    {
        "kirocrew.decisions.calls",
        "kirocrew.decisions.burst",
    }
)

#: The v1 export allowlist: every metric a product destination may receive.
PRODUCT_METRICS: "frozenset[str]" = (
    _SESSIONS
    | _CREW
    | _WORK
    | _FEATURES
    | _INVENTORY
    | _VOICE
    | _RECOMMENDATIONS
    | _CHAT_RUNTIME_SHARE
    | _DECISIONS
)

#: Names held back from EVERY network destination until a privacy sign-off
#: clears what their points add up to. A PENDING name below only stays out of the
#: product allowlist, so a destination with no ``allow`` would still send it; a
#: held name is dropped for each destination ``provider._build_otlp_reader``
#: builds, whatever its ``allow`` says (none, a preset, or a list that names it),
#: by ``destination_filter.hold_back``. Only the local sink records it. Lifting a
#: hold is removing the name here, in the pull request that records the sign-off:
#: a maintainer's decision on that pull request (and adding it to
#: PRODUCT_METRICS, if it is to reach product destinations at all).
#:
#: Empty today: with nothing held, ``hold_back`` returns each exporter unwrapped.
HELD_FROM_EXPORT: "frozenset[str]" = frozenset()

# PENDING -- reviewed for export but NOT exportable yet. Each one joins
# PRODUCT_METRICS in the change that clears its reason, not before.
#
# Held on an OPEN attribute value, not on a missing instrument:
#   kirocrew.turn.tokens -- the instrument exists and the metric is wanted, but
#     its `model` attribute is the configured model id, which is not drawn from
#     any set this repo controls: on a non-Kiro backend it can be a provider
#     resource id, so its range is whatever that provider names and whatever the
#     person pointed the backend at. `provider` is configured the same way. Every
#     attribute value on an exported series has to come from a closed enum, so
#     this one waits for a bucketed or enumerated stand-in for those two. A
#     negative guard in test_product_metrics.py keeps it out, so putting it back
#     is a deliberate change rather than an edit nobody reads.
#
# Held on the instrument KIND:
#   kirocrew.turn.completed.duration -- every attribute is closed, but it is a
#     histogram, and this allowlist takes counters and gauges only. It joins
#     when the export path carries native histograms; until then the outcome
#     mix is read from kirocrew.turn.completed.
#   kirocrew.decisions.latency -- the same: closed attributes, histogram kind.
#     The call rate and outcome mix are read from kirocrew.decisions.calls.
#
# Held on a missing instrument -- a name here with no instrument would export
# nothing while reading as if it did:
#   kirocrew.knowledge.searched
#
# Held on a privacy sign-off, from every destination: HELD_FROM_EXPORT above.
#
# Held on the kind oracle:
#   kirocrew.crew.session.tree.roots -- an observable gauge declared outside
#     inventory_gauges / process_gauges, so the kind check would read it as a
#     counter. It joins once the test's gauge population includes it.
#
# Not proposed: kirocrew.crew_log.* is the crew log's own runtime health
# (queue depths, fold timings, lost writes). It stays on the machine.
