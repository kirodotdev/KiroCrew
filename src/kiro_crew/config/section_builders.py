"""Build a ``config.json`` section's DTO from its raw dict, one frame per section.

The loader's ``build_config`` hands every builder the section it already
extracted and degraded; a builder reads that dict through
``sections.SectionReader``, which resolves an omitted key and a coercer's
fallback to the default declared on the DTO's field (the few deliberate
departures are listed in the config spec), and returns a fresh dataclass, so a
load never shares a mutable value with another load. Builders are grouped by the
module that owns their section's DTO.

This module holds 27 of the loader's ``_build_*`` helpers. Four stay in
``config.loader`` because their placement is pinned there: agent (the
harness-parity review scope), session (its pool-size fallback reads the
loader's ``DEFAULT_POOL_SIZE`` at call time), telemetry (the metrics spec names
the loader as its parser) and dashboard (the feature map cites the loader's
``folder_sort`` read). Sections with no helper are built inline in
``build_config`` or by their DTO's own constructor. A name this module reads is
patched here, not on the loader. This module imports neither the loader nor
schema/validation.
"""

from __future__ import annotations

import math
from typing import Any

# Computer-use ceilings come from the feature's constants module rather than
# being re-spelled here (docs/system-specs/common/code-style.md: no hardcoded
# values in business logic); its defaults are the ComputerUseConfig fields'.
# ``computer_use.types`` is deliberately dependency-free — it imports nothing from
# ``kiro_crew`` — so this cannot create an import cycle with the config package, and the
# ``computer_use`` package's ``__init__`` pulls in only ``platform_compat`` /
# ``executors`` (both stdlib-only), never ``config``.
from kiro_crew.computer_use.types import MAX_SCREENSHOT_MAX_PX as _CU_MAX_SCREENSHOT_MAX_PX
from kiro_crew.computer_use.types import MAX_TEXT_LIMIT as _CU_MAX_TEXT_LIMIT
from kiro_crew.computer_use.types import MAX_TREE_DEPTH_LIMIT as _CU_MAX_TREE_DEPTH
from kiro_crew.computer_use.types import MAX_TREE_NODES_LIMIT as _CU_MAX_TREE_NODES
from kiro_crew.computer_use.types import MIN_SCREENSHOT_MAX_PX as _CU_MIN_SCREENSHOT_MAX_PX
from kiro_crew.config import sections as _sections
from kiro_crew.config.fields import (
    _coerce_int,
    _safe_bool,
    _safe_dict,
    _safe_float,
    _safe_int,
    _safe_list,
    _safe_nonnegative_float,
    _safe_nonnegative_int,
    _safe_str,
    field_default,
)
from kiro_crew.config.integration_sections import (
    ComputerUseConfig,
    InstancesConfig,
    McpConfig,
    McpEventSubscriptionsConfig,
    McpGatewayConfig,
    McpResourceSubscriptionsConfig,
    PublishConfig,
    TunnelConfig,
    _resolve_cwd_use,
    _resolve_cwd_use_launch,
    _resolve_stub_overrides,
    _resolve_stub_roster,
    _resolve_stub_servers,
)
from kiro_crew.config.memory_sections import (
    HISTORY_IDLE_HOURS_MIN,
    STARTUP_RECALL_TIMEOUT_MAX_SECS,
    KnowledgeConfig,
    MemoryConfig,
    MemoryIndexConfig,
    MemoryProviderConfig,
    SessionSummaryConfig,
    SkillsConfig,
    _coerce_embedding_provider,
    _read_auto_add_documents,
    consolidation_selection_mode_from,
    dream_mode_from,
    extraction_instructions_from,
    fact_origin_gate_mode_from,
    inject_lessons_per_turn_mode_from,
    kind_routing_mode_from,
    lesson_fold_mode_from,
    lesson_origin_gate_mode_from,
    lesson_tier_policy_mode_from,
    lesson_topic_index_mode_from,
    lesson_triggers_mode_from,
    member_lesson_dedup_mode_from,
    pinned_memory_mode_from,
    pref_kind_routing_mode_from,
    relevance_rule_mode_from,
    rule_authority_order_mode_from,
)
from kiro_crew.config.sections import (
    CODE_CHANNEL_APPROVAL_ASK,
    CODE_CHANNEL_APPROVAL_MODES,
    CODE_CHANNEL_DEFAULT_MAX,
    DEDUP_EVERY_N_SWEEPS_MAX,
    EMBED_RATE_LIMIT_MAX,
    EXTRACTION_POOL_SIZE_MAX,
    EXTRACTION_POOL_SIZE_MIN,
    FOLDER_INGEST_CHUNK_BUDGET_MAX,
    IMPORT_CHUNK_BUDGET_MAX,
    SLACK_TRANSPORT_RELAY,
    SLACK_TRANSPORT_SOCKET,
    SWEEP_CHUNK_BUDGET_MAX,
    THRESHOLD_PCT_MIN,
    CodeChannelDefaultsConfig,
    ComputerUseDesktopAgentConfig,
    ComputerUseLiveConfig,
    DiscordConfig,
    FeishuConfig,
    IMessageConfig,
    SectionReader,
    SignalConfig,
    SlackConfig,
    SlackSharedAccessConfig,
    SttConfig,
    TeamsConfig,
    TelegramConfig,
    WakaTimeConfig,
    WebexConfig,
    WeComConfig,
    WeixinConfig,
    WhatsAppConfig,
    _coerce_int_ids,
    _coerce_opaque_str_ids,
    _coerce_session_folder,
    _coerce_str_ids,
    _coerce_whatsapp_groups,
    _parse_telegram_accounts,
    _threshold_pct,
    _validate_allowed_users,
    _validate_telegram_activation,
    _validate_tracking_channels,
    _validated_stt_model,
    _validated_stt_provider,
    coerce_effort,
    shared_user_ids,
)
from kiro_crew.config.service_sections import (
    CRON_MAX_WORKERS_MAX,
    CRON_MAX_WORKERS_MIN,
    CronConfig,
    CronHistoryConfig,
    HeartbeatConfig,
    MessagingConfig,
    MonitoringConfig,
    PowerConfig,
    TaskRunnerConfig,
    WatchdogConfig,
    WorkLedgerConfig,
    normalize_low_battery_pct,
    normalize_on_battery,
)
from kiro_crew.effort import is_valid_effort
from kiro_crew.instances.constants import DEFAULT_CONNECT_TIMEOUT_SECS as _DEFAULT_CONNECT_TIMEOUT
from kiro_crew.instances.constants import DEFAULT_MINT_TIMEOUT_SECS as _DEFAULT_MINT_TIMEOUT
from kiro_crew.instances.crew_ref import clean_crew_ref

# Runtime-budget policy and coercion live in the monitoring limits leaf module,
# keeping the section builders free of duplicated bounds.
from kiro_crew.monitoring.limits import coerce_budget_notice_pct, coerce_runtime_ceiling

# The speech-to-text bounds come from the package that owns them, so a tuning
# knob cannot be clamped past what the session accepts; its defaults are the
# SttConfig fields'. No cycle: the only config dependency anywhere under
# ``kiro_crew.stt`` is the leaf ``config.paths``, never this module.
from kiro_crew.stt.limits import MAX_IDLE_EVICT_SECS as _STT_IDLE_EVICT_SECS_MAX
from kiro_crew.stt.limits import MAX_INTERVAL_MS as _STT_INTERVAL_MS_MAX
from kiro_crew.stt.limits import MAX_TIMEOUT_SECS as _STT_MAX_TIMEOUT_SECS
from kiro_crew.stt.limits import MIN_IDLE_EVICT_SECS as _STT_IDLE_EVICT_SECS_MIN
from kiro_crew.stt.limits import MIN_PARTIAL_INTERVAL_MS as _STT_MIN_PARTIAL_INTERVAL_MS
from kiro_crew.stt.limits import MIN_SILENCE_MS as _STT_MIN_SILENCE_MS
from kiro_crew.stt.limits import MIN_TIMEOUT_SECS as _STT_MIN_TIMEOUT_SECS
from kiro_crew.work_vocab import WORK_MAX_DEPTH_MAX, WORK_MAX_DEPTH_MIN, coerce_dispatch_tags

# ---------------------------------------------------------------------------
# Service sections (DTOs in ``config.service_sections``).
# ---------------------------------------------------------------------------


def _build_taskrunner_config(taskrunner_data: dict) -> TaskRunnerConfig:
    section = SectionReader(TaskRunnerConfig, taskrunner_data)
    argv = section.get("test_command")
    return TaskRunnerConfig(
        # Only a literal true turns it on: Task Runner ships off on a new install.
        enabled=section.get("enabled") is True,
        max_parallel_steps=section.get("max_parallel_steps"),
        workspace_dir=str(section.get("workspace_dir")),
        # All or nothing: dropping one bad element would run a different command.
        test_command=(
            list(argv)
            if isinstance(argv, list) and all(isinstance(a, str) and a for a in argv)
            else []
        ),
        require_verification=section.get("require_verification") is True,
    )


def _idle_reset_minutes(raw: object, default: int) -> int:
    """``messaging.idle_reset_minutes`` floored at 0 (off), as ``MessagingConfig`` holds it."""
    return max(0, _coerce_int(raw, default))


def _daily_reset_hour(raw: object, default: int) -> int:
    """``messaging.daily_reset_hour``: an hour of the day, anything else -1 (off)."""
    hour = _coerce_int(raw, default)
    return hour if 0 <= hour <= 23 else -1


def _build_messaging_config(messaging_data: dict) -> MessagingConfig:
    section = SectionReader(MessagingConfig, messaging_data)
    return MessagingConfig(
        use_transport=bool(section.get("use_transport")),
        dm_scope=str(section.get("dm_scope")),
        idle_reset_minutes=section.read(
            "idle_reset_minutes", _idle_reset_minutes, unclamped=_coerce_int
        ),
        daily_reset_hour=section.read("daily_reset_hour", _daily_reset_hour, unclamped=_coerce_int),
        queue_mode=str(section.get("queue_mode")),
    )


def _build_cron_config(cron_data: dict) -> CronConfig:
    section = SectionReader(CronConfig, cron_data)
    return CronConfig(
        sign_in_notice=section.read("sign_in_notice", _safe_bool),
        max_workers=section.read(
            "max_workers", _safe_int, CRON_MAX_WORKERS_MIN, CRON_MAX_WORKERS_MAX
        ),
    )


def _build_cron_history_config(cron_history_data: dict) -> CronHistoryConfig:
    section = SectionReader(CronHistoryConfig, cron_history_data)
    return CronHistoryConfig(
        cron_summary_cap=section.read("cron_summary_cap", _safe_int),
        cron_trace_cap_kb=section.read("cron_trace_cap_kb", _safe_int),
        cron_max_records_per_job=section.read("cron_max_records_per_job", _safe_int),
        cron_max_index_records=section.read("cron_max_index_records", _safe_int),
    )


def _build_heartbeat_config(heartbeat_data: dict) -> HeartbeatConfig:
    section = SectionReader(HeartbeatConfig, heartbeat_data)
    default_deliver = str(section.get("default_deliver")).strip().lower()
    if default_deliver not in ("slack", "dashboard"):
        default_deliver = section.default("default_deliver")
    return HeartbeatConfig(
        default_deliver=default_deliver,
        keep_backoff=section.read("keep_backoff", _safe_bool),
    )


def _build_monitoring_config(data: dict, prefer_structured_arming: bool) -> MonitoringConfig:
    section = SectionReader(MonitoringConfig, data)
    return MonitoringConfig(
        prefer_structured_arming=prefer_structured_arming,
        # Only a JSON ``true`` turns it on.
        require_system_cli=section.get("require_system_cli") is True,
        max_runtime_secs=coerce_runtime_ceiling(section.get("max_runtime_secs")),
        budget_notice_pct=coerce_budget_notice_pct(section.get("budget_notice_pct")),
    )


def _build_power_config(power_data: dict) -> PowerConfig:
    section = SectionReader(PowerConfig, power_data)
    return PowerConfig(
        on_battery=normalize_on_battery(section.get("on_battery")),
        low_battery_pct=normalize_low_battery_pct(section.get("low_battery_pct")),
    )


def _positive_window(value: object, default: float) -> float:
    """A watchdog probe window: a positive number, else the field default.

    Unlike the silence timers below, these windows have no "0 = off" reading:
    the dispatch loop keeps waiting only while the idle time is within the
    window, so a stored 0 or negative is a zero-second window that probes
    (``session/cancel``) every silent model wait once ``check_after_secs``
    passes, instead of disabling the probe the way 0 does for its sibling
    fields. Fall back to the shipped default rather than clamp to a floor,
    so an operator who meant "off" gets the documented window, not an
    immediate probe. ``SectionReader.read`` reports the substitution because
    the caller passes ``unclamped=_safe_float``.
    """
    result = _safe_float(value, default)
    return result if result > 0 else default


def _build_watchdog_config(watchdog_data: dict) -> WatchdogConfig:
    section = SectionReader(WatchdogConfig, watchdog_data)
    return WatchdogConfig(
        check_after_secs=section.read("check_after_secs", _safe_float),
        stale_window_secs=section.read(
            "stale_window_secs", _positive_window, unclamped=_safe_float
        ),
        tool_stall_suspect_secs=section.read(
            "tool_stall_suspect_secs", _positive_window, unclamped=_safe_float
        ),
        tool_stall_hard_cap_secs=section.read(
            "tool_stall_hard_cap_secs", _positive_window, unclamped=_safe_float
        ),
        model_silent_probe_secs=section.read(
            "model_silent_probe_secs", _positive_window, unclamped=_safe_float
        ),
        remote_flat_probe_secs=section.read("remote_flat_probe_secs", _safe_float),
        builtin_tool_silence_secs=section.read("builtin_tool_silence_secs", _safe_float),
        mcp_network_silence_secs=section.read("mcp_network_silence_secs", _safe_float),
        mcp_stdio_silence_secs=section.read("mcp_stdio_silence_secs", _safe_float),
        subagent_silence_secs=section.read("subagent_silence_secs", _safe_float),
        wellness_sample_secs=section.read("wellness_sample_secs", _safe_float),
    )


def _positive_gb(data: dict, key: str) -> float:
    """``work_ledger.<key>`` as a positive finite number, else the field default.

    Named for the two estimates; the retire timeout (minutes) reads the same way.
    """
    default = float(field_default(WorkLedgerConfig, key))
    value = _safe_float(data.get(key, default), default)
    return value if value > 0 else default


def _build_work_ledger_config(work_ledger_data: dict) -> WorkLedgerConfig:
    return WorkLedgerConfig(
        max_depth=_work_ledger_max_depth(work_ledger_data),
        remote_dispatch=_safe_bool(work_ledger_data.get("remote_dispatch"), False),
        remote_dispatch_memory_gb=_positive_gb(work_ledger_data, "remote_dispatch_memory_gb"),
        remote_dispatch_disk_gb=_positive_gb(work_ledger_data, "remote_dispatch_disk_gb"),
        remote_dispatch_retire_minutes=_positive_gb(
            work_ledger_data, "remote_dispatch_retire_minutes"
        ),
        remote_dispatch_tags=list(
            coerce_dispatch_tags(work_ledger_data.get("remote_dispatch_tags"))
        ),
    )


def _work_ledger_max_depth(work_ledger_data: dict) -> int:
    default = field_default(WorkLedgerConfig, "max_depth")
    if "max_depth" not in work_ledger_data:
        return default
    raw = work_ledger_data["max_depth"]
    depth = _safe_int(raw, -1)  # -1 is below the floor, so an unreadable value is refused
    # Refused, not clamped: a clamped cap would read as configured while allowing a
    # different number of levels. The default applies and the log says why, once per
    # disk read of the config files: ``load()`` runs this on every call.
    if isinstance(raw, bool) or not (WORK_MAX_DEPTH_MIN <= depth <= WORK_MAX_DEPTH_MAX):
        _sections._warn_agent_field_once(
            "Config: work_ledger.max_depth %r is not an integer from %d to %d; using %d",
            raw,
            WORK_MAX_DEPTH_MIN,
            WORK_MAX_DEPTH_MAX,
            default,
        )
        return default
    return depth


# ---------------------------------------------------------------------------
# Memory sections (DTOs in ``config.memory_sections``).
# ---------------------------------------------------------------------------


def _history_idle_hours(section: SectionReader) -> float:
    """``memory.history_idle_hours`` as a finite number of hours, never below the floor.

    Consumers multiply it by 3600, so a stored string repeats and ``None`` raises.
    A number read from an older file (``"3"`` included) is kept; one that is not a
    positive finite number takes the default, and a positive one below
    ``HISTORY_IDLE_HOURS_MIN`` is raised to it. Either change is logged once per disk
    read of the config files, since ``load()`` runs this on every call.
    """
    raw = section.get("history_idle_hours")
    default = float(section.default("history_idle_hours"))
    hours = _safe_float(raw, -1.0)  # -1 is below zero, so an unreadable value is refused
    if hours <= 0:
        _sections._warn_agent_field_once(
            "Config: memory.history_idle_hours %r is not a positive number; using %s",
            raw,
            default,
        )
        return default
    if hours < HISTORY_IDLE_HOURS_MIN:
        _sections._warn_agent_field_once(
            "Config: memory.history_idle_hours %r is below %s; using %s",
            raw,
            HISTORY_IDLE_HOURS_MIN,
            HISTORY_IDLE_HOURS_MIN,
        )
        return HISTORY_IDLE_HOURS_MIN
    return hours


def _embedding_idle_evict_secs(raw: object) -> int | str:
    """``"auto"``, or a stored number of seconds the operator chose.

    The same reading as ``embeddings_settings.embedding_idle_evict_secs``, which the
    evictor uses: a non-negative number is kept (``0`` never unloads; capped at a
    year), and anything else, ``"auto"`` included, is ``"auto"``, which picks by
    machine size at run time.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw < 0:
        return "auto"
    return min(int(raw), 365 * 24 * 3600)


def _build_memory_config(memory_data: dict) -> MemoryConfig:
    section = SectionReader(MemoryConfig, memory_data)
    return MemoryConfig(
        embedding_provider=_coerce_embedding_provider(section.get("embedding_provider")),
        embedding_dim=section.get("embedding_dim"),
        ollama_url=section.read("ollama_url", _safe_str),
        ollama_model=section.read("ollama_model", _safe_str),
        ollama_allow_remote=section.read("ollama_allow_remote", _safe_bool),
        ollama_auth=section.read("ollama_auth", _safe_str),
        ollama_aws_region=section.read("ollama_aws_region", _safe_str),
        ollama_aws_service=section.read("ollama_aws_service", _safe_str),
        ollama_aws_profile=section.read("ollama_aws_profile", _safe_str),
        embedding_threads=section.read("embedding_threads", _safe_int, 1, 256),
        # 0 is the documented "inherit embedding_threads" sentinel, so the
        # floor is 0 rather than 1 — clamping it to 1 would erase a
        # deliberate opt-in to the interactive pool.
        embedding_bulk_threads=section.read("embedding_bulk_threads", _safe_int, 0, 256),
        embedding_bulk_duty=section.read("embedding_bulk_duty", _safe_float, 0.05, 1.0),
        embedding_idle_evict_secs=_embedding_idle_evict_secs(
            section.get("embedding_idle_evict_secs")
        ),
        embedding_weight_repack=section.read("embedding_weight_repack", _safe_bool),
        embedding_child_process=section.read("embedding_child_process", _safe_bool),
        consolidation_write_child_process=section.read(
            "consolidation_write_child_process", _safe_bool
        ),
        repeated_failures_notice=section.read("repeated_failures_notice", _safe_bool),
        show_lesson_sweep_notice=section.read("show_lesson_sweep_notice", _safe_bool),
        recall_pool_processes=section.read("recall_pool_processes", _safe_int, 0, 8),
        recall_pool_worker_max_mb=section.read(
            "recall_pool_worker_max_mb", _safe_int, 256, 1024 * 1024
        ),
        embed_model_url=section.get("embed_model_url"),
        embed_model_path=section.get("embed_model_path"),
        embed_model_id=section.get("embed_model_id"),
        embed_model_stamp=section.get("embed_model_stamp"),
        embed_model_legacy_ids=section.get("embed_model_legacy_ids"),
        embed_rebuild_generation=section.get("embed_rebuild_generation"),
        semantic_confidence_threshold=section.read(
            "semantic_confidence_threshold", _safe_float, 0.0, 1.0
        ),
        episodic_dedup_threshold=section.read("episodic_dedup_threshold", _safe_float, 0.0, 1.0),
        episodic_max_results=section.read("episodic_max_results", _safe_int, 1, None),
        # Floor of 1, not 0. A normal write keeps the row it writes either way, so a
        # cap of 0 behaves as 1 there: `_enforce_episodic_cap` tombstones every older
        # active V1 row, which is what a cap that small means. A merge-only write is
        # where 0 differs: `active_count >= 0` holds on an empty store, so every one
        # is refused as at-capacity and the ledger import can never index anything.
        episodic_max_count=section.read("episodic_max_count", _safe_int, 1, None),
        decay_rates=(
            dr
            if isinstance(dr := section.get("decay_rates"), dict)
            else section.default("decay_rates")
        ),
        semantic_keys=section.get("semantic_keys"),
        session_affinity=section.read("session_affinity", _safe_float, lo=0.0, hi=0.10),
        recency_boost=section.read("recency_boost", _safe_float, lo=0.0, hi=1.0),
        history_idle_hours=_history_idle_hours(section),
        history_max_days=section.read("history_max_days", _safe_nonnegative_int),
        backup_enabled=section.read("backup_enabled", _safe_bool),
        backup_keep=section.read("backup_keep", _safe_int, 1, None),
        persistence_enabled=section.read("persistence_enabled", _safe_bool),
        writes_enabled=section.read("writes_enabled", _safe_bool),
        lesson_extraction_enabled=section.read("lesson_extraction_enabled", _safe_bool),
        kind_routing=kind_routing_mode_from(section.get("kind_routing")),
        pref_kind_routing=pref_kind_routing_mode_from(section.get("pref_kind_routing")),
        extraction_instructions=extraction_instructions_from(
            section.get("extraction_instructions")
        ),
        lesson_fold=lesson_fold_mode_from(section.get("lesson_fold")),
        pinned_memory=pinned_memory_mode_from(section.get("pinned_memory")),
        lesson_topic_index=lesson_topic_index_mode_from(section.get("lesson_topic_index")),
        lesson_origin_gate=lesson_origin_gate_mode_from(section.get("lesson_origin_gate")),
        lesson_tier_policy=lesson_tier_policy_mode_from(section.get("lesson_tier_policy")),
        fact_origin_gate=fact_origin_gate_mode_from(section.get("fact_origin_gate")),
        defer_unattended_consolidation=section.read("defer_unattended_consolidation", _safe_bool),
        rule_authority_order=rule_authority_order_mode_from(section.get("rule_authority_order")),
        member_lesson_dedup=member_lesson_dedup_mode_from(section.get("member_lesson_dedup")),
        relevance_rule=relevance_rule_mode_from(section.get("relevance_rule")),
        dream=dream_mode_from(section.get("dream")),
        consolidation_selection=consolidation_selection_mode_from(
            section.get("consolidation_selection")
        ),
        inject_memory=section.read("inject_memory", _safe_bool),
        inject_lessons=section.read("inject_lessons", _safe_bool),
        inject_lessons_per_turn=inject_lessons_per_turn_mode_from(
            section.get("inject_lessons_per_turn")
        ),
        lesson_triggers=lesson_triggers_mode_from(section.get("lesson_triggers")),
        inject_activity=section.read("inject_activity", _safe_bool),
        startup_recall_timeout_secs=section.read(
            "startup_recall_timeout_secs", _safe_float, 0.0, STARTUP_RECALL_TIMEOUT_MAX_SECS
        ),
        migrated=section.get("migrated"),
        provider=MemoryProviderConfig.from_raw(memory_data.get("provider")),
        index=MemoryIndexConfig.from_raw(memory_data.get("index")),
    )


def coerce_extraction_pool_size(raw: object, default: int) -> int:
    """``knowledge.extraction_pool_size`` clamped to 1..10; the extraction pool reads it here."""
    return max(
        EXTRACTION_POOL_SIZE_MIN, _safe_nonnegative_int(raw, default, EXTRACTION_POOL_SIZE_MAX)
    )


def _build_knowledge_config(knowledge_data: dict) -> KnowledgeConfig:
    section = SectionReader(KnowledgeConfig, knowledge_data)
    return KnowledgeConfig(
        auto_ingest_artifacts=bool(section.get("auto_ingest_artifacts")),
        auto_ingest_artifact_kinds=[
            k for k in section.get("auto_ingest_artifact_kinds") if isinstance(k, str)
        ],
        # A JSON number only (no numeric string), >= 0, and finite in bytes too:
        # readers multiply it by 1 MiB. ``_safe_float`` answers -1 for a bool,
        # NaN, Infinity or an int too large for a float.
        max_ingest_file_mb=(
            mb
            if isinstance(section.get("max_ingest_file_mb"), (int, float))
            and (mb := _safe_float(section.get("max_ingest_file_mb"), -1.0)) >= 0
            and math.isfinite(mb * 1024 * 1024)
            else section.default("max_ingest_file_mb")
        ),
        embed_timeout_secs=section.read("embed_timeout_secs", _safe_float),
        embed_content_budget=section.read("embed_content_budget", _safe_int),
        pool_idle_ttl_secs=section.read("pool_idle_ttl_secs", _safe_nonnegative_int),
        auto_add_documents=_read_auto_add_documents(knowledge_data),
        folder_ingest_chunk_budget=section.read(
            "folder_ingest_chunk_budget", _safe_nonnegative_int, FOLDER_INGEST_CHUNK_BUDGET_MAX
        ),
        dedup_every_n_sweeps=section.read(
            "dedup_every_n_sweeps", _safe_nonnegative_int, DEDUP_EVERY_N_SWEEPS_MAX
        ),
        doc_ingest_hosts=[
            str(h) for h in section.get("doc_ingest_hosts") if isinstance(h, str) and h.strip()
        ],
        sweep_chunk_budget=section.read(
            "sweep_chunk_budget", _safe_nonnegative_int, SWEEP_CHUNK_BUDGET_MAX
        ),
        import_chunk_budget=section.read(
            "import_chunk_budget", _safe_nonnegative_int, IMPORT_CHUNK_BUDGET_MAX
        ),
        embed_rate_limit=section.read(
            "embed_rate_limit", _safe_nonnegative_int, EMBED_RATE_LIMIT_MAX
        ),
        extraction_backend=str(section.get("extraction_backend")).strip(),
        extraction_model=str(section.get("extraction_model")).strip(),
        extraction_pool_size=section.read(
            "extraction_pool_size", coerce_extraction_pool_size, unclamped=_safe_nonnegative_int
        ),
        extraction_effort=coerce_effort(section.get("extraction_effort")),
    )


def _build_skills_config(skills_data: dict) -> SkillsConfig:
    section = SectionReader(SkillsConfig, skills_data)
    return SkillsConfig(
        max_triggered=section.read("max_triggered", _safe_int),
        lazy_load=section.read("lazy_load", _safe_bool),
        index_budget_chars=section.read("index_budget_chars", _safe_int),
        project_always_budget_chars=section.read("project_always_budget_chars", _safe_int),
        auto_create_from_sessions=section.read("auto_create_from_sessions", _safe_bool),
        auto_refine_on_deviation=section.read("auto_refine_on_deviation", _safe_bool),
        auto_min_tool_calls=section.read("auto_min_tool_calls", _safe_int),
        auto_similarity_threshold=section.read("auto_similarity_threshold", _safe_float),
        approval_required=section.read("approval_required", _safe_bool),
        max_auto_skills=section.read("max_auto_skills", _safe_int),
        stale_after_days=section.read("stale_after_days", _safe_int),
        archive_after_days=section.read("archive_after_days", _safe_int),
        pending_ttl_days=section.read("pending_ttl_days", _safe_int),
        generate_scripts=section.read("generate_scripts", _safe_bool),
        judge_model=str(section.get("judge_model") or section.default("judge_model")),
        extra_paths=[p for p in _safe_list(section.get("extra_paths")) if isinstance(p, str)],
        # Security off-switch: malformed values must not become truthy
        # through Python coercion (for example, the string "false").
        project_skills_enabled=section.get("project_skills_enabled") is True,
    )


def _build_session_summary_config(session_summary_data: dict) -> SessionSummaryConfig:
    section = SectionReader(SessionSummaryConfig, session_summary_data)
    return SessionSummaryConfig(
        enabled=bool(section.get("enabled")),
        min_user_turns=section.read("min_user_turns", _safe_int),
        regenerate_after_turns=section.read("regenerate_after_turns", _safe_int),
        max_intents=section.read("max_intents", _safe_int),
        max_constraints=section.read("max_constraints", _safe_int),
        assistant_excerpt_chars=section.read("assistant_excerpt_chars", _safe_int),
    )


# ---------------------------------------------------------------------------
# Integration sections (DTOs in ``config.integration_sections``).
# ---------------------------------------------------------------------------


def _build_mcp_config(mcp_data: dict) -> McpConfig:
    """Build the ``mcp`` section in its own frame (see the compound-section rule)."""
    section = SectionReader(McpConfig, mcp_data)
    return McpConfig(
        # Kept as authored strings — validation (absolute-only, ``~`` expansion,
        # dedup) belongs to the consumer, kiro_crew.env.augmented_path, so the ONE
        # gate the built-in directories already pass applies to these too instead
        # of a second rule drifting here. Non-strings ARE dropped: the field is
        # typed list[str] and to_dict() round-trips it verbatim into the saved
        # config.
        extra_path_dirs=[
            d for d in _safe_list(section.get("extra_path_dirs")) if isinstance(d, str)
        ],
        # ABSENT takes the documented default (on): an ``autoApprove`` the owner
        # wrote is respected, and nobody has to name this key to get that. Opting
        # out takes a real ``false``; a value of the wrong type is removed by the
        # schema validator before this runs, so it reads as absent and the default
        # applies rather than a guess at what the text meant.
        honour_auto_approve=section.get("honour_auto_approve") is True,
        # Opt-in, off by default: only a real ``true`` turns the write fence on.
        protect_kiro_permission_rules=section.get("protect_kiro_permission_rules") is True,
    )


def _name_list(value: Any) -> list[str]:
    """The non-blank strings of *value* when it is a list, stripped; else ``[]``."""
    if not isinstance(value, list):
        return []
    return [s.strip() for s in value if isinstance(s, str) and s.strip()]


def _entry_list(value: Any) -> list[str]:
    """Every entry of *value* when it is a list, stripped, a non-string as ``""``; else
    ``[]``. Nothing is dropped, so the reader's own check sees a bad entry."""
    if not isinstance(value, list):
        return []
    return [s.strip() if isinstance(s, str) else "" for s in value]


def _build_mcp_gateway_config(mcp_gateway_data: dict) -> McpGatewayConfig:
    section = SectionReader(McpGatewayConfig, mcp_gateway_data)
    # An unreadable resource_subscriptions value takes every default; the cap never drops below 0.
    subscriptions_data = mcp_gateway_data.get("resource_subscriptions")
    if not isinstance(subscriptions_data, dict):
        subscriptions_data = {}
    subscriptions = SectionReader(McpResourceSubscriptionsConfig, subscriptions_data)
    _spawn_min = section.read("spawn_concurrency_min", _safe_int, 1)
    _spawn_max = section.read("spawn_concurrency_max", _safe_int, _spawn_min)
    return McpGatewayConfig(
        enabled=section.read("enabled", _safe_bool),
        # Absent -> True so installs that never configured this keep
        # rendering. A malformed value cannot be distinguished here: the
        # schema validator REMOVES an invalid value before the loader
        # parses (see config/validation.py ``_apply_field_default``), so a
        # hand-edited ``"false"`` arrives as absent and resolves to True,
        # with a warning logged naming the field. ``_safe_bool`` is
        # belt-and-braces for a schema gap, not the acting guard — the
        # acting guard against a truthy string is the validator, since
        # ``bool("false")`` is True. The write path is where an opt-out is
        # actually enforced: the endpoint rejects any non-boolean body.
        apps_enabled=section.read("apps_enabled", _safe_bool),
        # ON by default. The forwarded set is a strict subset of the
        # hashed set and gatewayd re-hashes the sidecar at spawn,
        # forwarding nothing on mismatch, so a forwarded key is one every
        # co-tenant of that backend declared identically. With it off, one
        # ordinary declared key costs the whole server its pooling.
        #
        # A malformed value never reaches this call: ``config.validation``
        # type-checks first and ``_apply_field_default`` strips a non-boolean so
        # the dataclass default applies, which is why the log says "using
        # default". The fallback here is defence in depth for a bypassed
        # validator, and it is that same field default.
        forward_declared_env=section.read("forward_declared_env", _safe_bool),
        socket_path=str(section.get("socket_path")),
        overlay_dir=str(section.get("overlay_dir")),
        idle_timeout_secs=section.read("idle_timeout_secs", _safe_int, 10),
        # 0 is meaningful (re-resolve every pass), so the floor is 0 and
        # not the usual "at least something" clamp.
        resolve_once_refresh_hours=section.read("resolve_once_refresh_hours", _safe_int, 0),
        max_backends=section.read("max_backends", _safe_int, 1),
        # Admission keys. Clamps mirror the dataclass defaults: floor
        # >= 1, ceiling >= floor, initial inside the band; 0 keeps the
        # "auto" meaning on the host-budget ceilings.
        spawn_concurrency_min=_spawn_min,
        spawn_concurrency_max=_spawn_max,
        spawn_concurrency_initial=section.read(
            "spawn_concurrency_initial", _safe_int, _spawn_min, _spawn_max
        ),
        spawn_queue_wait_secs=section.read("spawn_queue_wait_secs", _safe_int, 1),
        initialize_timeout_secs=section.read("initialize_timeout_secs", _safe_int, 1),
        host_budget_max_procs=section.read("host_budget_max_procs", _safe_int, 0),
        host_budget_max_rss_mb=section.read("host_budget_max_rss_mb", _safe_int, 0),
        host_budget_max_fds=section.read("host_budget_max_fds", _safe_int, 0),
        poolable_servers=[s for s in section.get("poolable_servers") if isinstance(s, str)],
        stub_servers=_resolve_stub_servers(mcp_gateway_data),
        # The operator's deviations, kept ALONGSIDE the resolved set above
        # rather than folded away: ``stub_servers`` here is already the
        # effective answer, so a writer that wants to record a new
        # decision needs to see which ones are decisions and which came
        # from the roster. Shares the resolver with the runtime so a
        # non-bool value is dropped in exactly one place.
        stub_overrides=_resolve_stub_overrides(mcp_gateway_data),
        cwd_use=_resolve_cwd_use(mcp_gateway_data),
        cwd_use_launch=_resolve_cwd_use_launch(mcp_gateway_data),
        # The file's own roster, carried so ``save()`` can put it back
        # instead of flattening it to the effective set above. See the
        # field's own comment for why that flattening is a data loss.
        _stub_roster=_resolve_stub_roster(mcp_gateway_data),
        # Hand-editable list of env NAMES; keep only strings and drop
        # blanks so a stray null or nested object cannot reach the
        # hashing layer as a key. Not deduplicated here — every consumer
        # builds a frozenset from it.
        pool_identity_env=[
            s.strip() for s in section.get("pool_identity_env") if isinstance(s, str) and s.strip()
        ],
        prewarm_count=section.read("prewarm_count", _safe_int, 0),
        # Server names: only a list of non-blank strings counts, so a stray
        # string or object keeps nothing alive.
        keep_alive_servers=_name_list(section.get("keep_alive_servers")),
        read_buffer_limit_bytes=section.read("read_buffer_limit_bytes", _safe_int, 1024),
        response_spill_threshold_bytes=section.read("response_spill_threshold_bytes", _safe_int, 0),
        resource_subscriptions=McpResourceSubscriptionsConfig(
            enabled=subscriptions_data.get("enabled") is True,
            max_pinned_backends=subscriptions.read("max_pinned_backends", _safe_int, 0),
            event_service=subscriptions_data.get("event_service") is True,
            wake_window_secs=subscriptions.read(
                "wake_window_secs",
                # One day: a larger value (nanoseconds typed for seconds) overflows the
                # wake timer's deadline, so it falls back to the default like a negative.
                lambda value, default: _safe_nonnegative_float(value, default, hi=86400.0),
            ),
            # 0 means no daily limit, so a negative falls back to the default
            # instead of clamping to 0 and lifting the limit.
            wakes_per_day=subscriptions.read("wakes_per_day", _safe_nonnegative_int),
            remote_enabled=subscriptions_data.get("remote_enabled") is True,
        ),
        event_subscriptions=McpEventSubscriptionsConfig(
            enabled=_section_dict(mcp_gateway_data, "event_subscriptions").get("enabled") is True,
        ),
    )


def _section_dict(data: dict, name: str) -> dict:
    """*data*'s sub-section *name*, or ``{}`` when it is not an object."""
    value = data.get(name)
    return value if isinstance(value, dict) else {}


def _build_instances_config(
    connect_timeout_raw: object, instances_data: dict, mint_timeout_raw: object
) -> InstancesConfig:
    section = SectionReader(InstancesConfig, instances_data)
    return InstancesConfig(
        enabled=bool(section.get("enabled")),
        crew_reads_enabled=bool(section.get("crew_reads_enabled")),
        pane_relay=bool(section.get("pane_relay")),
        warm_set_cap=section.read("warm_set_cap", _safe_int),
        default_destination=clean_crew_ref(section.get("default_destination")),
        tunnel_base_port=section.read("tunnel_base_port", _safe_int),
        ssh_compression=bool(section.get("ssh_compression")),
        connect_timeout_secs=(
            _safe_float(connect_timeout_raw, _DEFAULT_CONNECT_TIMEOUT)
            if connect_timeout_raw is not None
            else None
        ),
        mint_timeout_secs=(
            _safe_float(mint_timeout_raw, _DEFAULT_MINT_TIMEOUT)
            if mint_timeout_raw is not None
            else None
        ),
        max_recovery_attempts=section.read("max_recovery_attempts", _safe_int),
        recover_backoff_max_secs=section.read("recover_backoff_max_secs", _safe_float),
        probe_failure_threshold=section.read("probe_failure_threshold", _safe_int),
        managed_env_endpoint=section.read("managed_env_endpoint", _safe_str),
        managed_env_start_url=section.read("managed_env_start_url", _safe_str),
        managed_env_profile_arn=section.read("managed_env_profile_arn", _safe_str),
        managed_env_scopes=_entry_list(section.get("managed_env_scopes")),
        managed_env_ssh_region=section.read("managed_env_ssh_region", _safe_str),
        managed_env_kas_endpoint=section.read("managed_env_kas_endpoint", _safe_str),
        managed_env_kas_control_plane_endpoint=section.read(
            "managed_env_kas_control_plane_endpoint", _safe_str
        ),
        managed_env_kas_region=section.read("managed_env_kas_region", _safe_str),
        managed_env_box_token_path=section.read("managed_env_box_token_path", _safe_str),
        managed_env_box_env_drop=_name_list(section.get("managed_env_box_env_drop")),
    )


def _build_tunnel_config(tunnel_data: dict) -> TunnelConfig:
    section = SectionReader(TunnelConfig, tunnel_data)
    return TunnelConfig(
        enabled=bool(section.get("enabled")),
        name_mode=str(section.get("name_mode")),
        name_override=str(section.get("name_override")),
        relay_enabled=_relay_enabled(section.get("relay_enabled")),
        relay_lease_url=str(section.get("relay_lease_url") or ""),
        relay_lease_credential=str(section.get("relay_lease_credential") or ""),
        relay_lease_token_type=str(section.get("relay_lease_token_type") or ""),
        # A value the person did not give (absent, null, empty or blank) leases from
        # us-east-1; any value they gave must be a known Region, or the relay refuses
        # and sends nothing.
        relay_lease_region=_text_or_empty(section.get("relay_lease_region")),
        relay_handle_email_domains=_handle_email_domains(section.get("relay_handle_email_domains")),
        # Only the JSON boolean ``true`` turns the viewer's dev settings on: a string
        # or a number left by a hand edit keeps them off rather than reading as truthy.
        relay_viewer_enabled=section.get("relay_viewer_enabled") is True,
        **_relay_viewer_targets(section),
    )


def _text_or_empty(raw: object) -> str:
    """``""`` for absent or null, else the value as text, so a given ``false`` is refused."""
    return "" if raw is None else str(raw)


def _relay_enabled(raw: object) -> bool | None:
    """``tunnel.relay_enabled`` as stored: ``True``, ``False`` or unset (``None``).

    Unset lets the Crew's credential decide (``remote_control.hosting``). A string
    or a number left by a hand edit reads as off, never as truthy or as unset.
    """
    if raw is None or isinstance(raw, bool):
        return raw
    return False


def _handle_email_domains(raw: object) -> list[str]:
    """The non-empty domain strings in *raw*, trimmed and lower-cased, first spelling kept.

    A non-list reads as empty, and an entry that is not a string or holds an ``@``
    is dropped, so a hand edit can only label fewer people by their handle.
    """
    domains: list[str] = []
    for item in _safe_list(raw):
        if not isinstance(item, str):
            continue
        domain = item.strip().lower()
        if domain and "@" not in domain and domain not in domains:
            domains.append(domain)
    return domains


def _relay_viewer_targets(section: SectionReader) -> dict[str, str]:
    """The viewer's control plane URL, credential reference and Crew domain, "" for a bad reference.

    The URL carries the person's sign-in, so it is held to the lease URL's rule:
    https://, or http:// only for a loopback port-forward. A value that breaks it is
    kept as set, with a warning, so the viewer refuses it as not set up instead of
    reading it as empty (the built-in control plane); every reader checks it again.
    The credential setting
    names where a credential is and never holds one, so a value that is not
    secret://NAME or an absolute path is dropped, and the warning does not repeat
    it. Imported here, not at module load, so config load pulls in no relay
    client code while both are empty. Each warning is logged once per disk read of the
    config files, since ``load()`` runs this on every call.
    """
    url = str(section.get("relay_viewer_cps_url") or "").strip()
    ref = str(section.get("relay_viewer_credential") or "").strip()
    if url or ref:
        from kiro_crew.relay_client.lease import credential_reference_problem, lease_url_problem

        problem = lease_url_problem(url) if url else None
        if problem is not None:
            _sections._warn_agent_field_once(
                "tunnel.relay_viewer_cps_url ignored: %s",
                problem.replace("lease service", "control plane"),
            )
        if ref and credential_reference_problem(ref) is not None:
            _sections._warn_agent_field_once(
                "tunnel.relay_viewer_credential ignored: it must be secret://NAME or the "
                "absolute path of a file holding the credential, never the credential itself"
            )
            ref = ""
    # No format check: the viewer compares hosts against it exactly, so a value
    # that is not the relay's domain matches no address and lists no Crew. A
    # parsed host is lower-case ASCII, so only an ASCII value is lower-cased.
    domain = str(section.get("relay_viewer_relay_domain") or "").strip()
    if domain.isascii():
        domain = domain.lower()
    prefix = str(section.get("relay_viewer_oidc_scope_prefix") or "").strip()
    if prefix:
        from kiro_crew.auth.login.endpoints import OIDC_SCOPE_PREFIX_RE

        if OIDC_SCOPE_PREFIX_RE.fullmatch(prefix) is None:
            _sections._warn_agent_field_once(
                "tunnel.relay_viewer_oidc_scope_prefix ignored: it must be lower-case "
                "letters and underscores"
            )
            prefix = ""
    return {
        "relay_viewer_cps_url": url,
        "relay_viewer_credential": ref,
        "relay_viewer_oidc_scope_prefix": prefix,
        "relay_viewer_relay_domain": domain,
    }


def _build_publish_config(_dests_raw: list, publish_data: dict) -> PublishConfig:
    section = SectionReader(PublishConfig, publish_data)
    return PublishConfig(
        allowed_destinations=[d for d in _dests_raw if isinstance(d, str) and d],
        relocate_roots=[
            r for r in section.get("relocate_roots") if isinstance(r, str) and r.strip()
        ],
    )


def _build_computer_use_config(computer_use_data: dict) -> ComputerUseConfig:
    section = SectionReader(ComputerUseConfig, computer_use_data)
    return ComputerUseConfig(
        max_tree_nodes=section.read("max_tree_nodes", _safe_int, 1, _CU_MAX_TREE_NODES),
        max_tree_depth=section.read("max_tree_depth", _safe_int, 1, _CU_MAX_TREE_DEPTH),
        text_limit=section.read("text_limit", _safe_int, 1, _CU_MAX_TEXT_LIMIT),
        attach_screenshot=section.read("attach_screenshot", _safe_bool),
        screenshot_max_px=section.read(
            "screenshot_max_px", _safe_int, _CU_MIN_SCREENSHOT_MAX_PX, _CU_MAX_SCREENSHOT_MAX_PX
        ),
        screenshot_jpeg_quality=section.read("screenshot_jpeg_quality", _safe_int, 1, 100),
        # Default False: a missing or unparseable value must mean "do not
        # draw on the operator's screen", never the reverse.
        cursor_motion=section.read("cursor_motion", _safe_bool),
        # Default False for the same reason: an unreadable value sends the whole tree.
        refresh_diff=section.read("refresh_diff", _safe_bool),
        live=ComputerUseLiveConfig.from_raw(computer_use_data.get("live")),
        desktop_agent=ComputerUseDesktopAgentConfig.from_raw(
            computer_use_data.get("desktop_agent")
        ),
    )


# ---------------------------------------------------------------------------
# Messaging channels (DTOs in ``config.sections``).
# ---------------------------------------------------------------------------


def _build_slack_config(slack_data: dict) -> SlackConfig:
    section = SectionReader(SlackConfig, slack_data)
    return SlackConfig(
        session_folder=_coerce_session_folder(section.get("session_folder")),
        allowed_users=_validate_allowed_users(section.get("allowed_users")),
        tracking_channels=_validate_tracking_channels(section.get("tracking_channels")),
        open_channels=[c for c in section.get("open_channels") if isinstance(c, str)],
        command=section.get("command"),
        setup_guide_url=str(section.get("setup_guide_url") or "").strip(),
        forward_to_agent_callback=str(
            section.get("forward_to_agent_callback") or section.default("forward_to_agent_callback")
        ).strip(),
        # A set field that config.json stores as a list: an omitted key is the field
        # default as built, and a stored value that is not a list trusts no bot.
        trusted_bot_ids=(
            {b for b in _safe_list(slack_data["trusted_bot_ids"]) if isinstance(b, str)}
            if "trusted_bot_ids" in slack_data
            else section.default("trusted_bot_ids")
        ),
        trusted_bot_turn_limit=section.read("trusted_bot_turn_limit", _safe_int, lo=1),
        allowed_enterprise_ids=[
            e
            for e in section.get("allowed_enterprise_ids")
            if isinstance(e, str) and (e.startswith("E") or e.startswith("T"))
        ],
        reactions={
            k: v
            for k, v in _safe_dict(section.get("reactions")).items()
            if isinstance(k, str) and (v is None or (isinstance(v, str) and v))
        },
        reactions_enabled=bool(section.get("reactions_enabled")),
        use_tunnel_url=bool(section.get("use_tunnel_url")),
        show_thinking=bool(section.get("show_thinking")),
        show_timing_footer=bool(section.get("show_timing_footer")),
        # Anything but the literal "relay" is the Crew's own socket, as before.
        transport=(
            SLACK_TRANSPORT_RELAY
            if section.get("transport") == SLACK_TRANSPORT_RELAY
            else SLACK_TRANSPORT_SOCKET
        ),
        dm_single_session=bool(section.get("dm_single_session")),
        # Default True: a missing or non-boolean value keeps the built-in page.
        home_tab_builtin=section.read("home_tab_builtin", _safe_bool),
        home_tab_sessions_per_kind=section.read("home_tab_sessions_per_kind", _safe_int),
        sessions_limit=section.read("sessions_limit", _safe_int),
        # Default False: a missing or unparseable value must mean "open no
        # thread", never the reverse.
        auto_link_sessions=section.read("auto_link_sessions", _safe_bool),
        # Default False: a missing or unparseable value keeps Slack conversations
        # out of the session list, as an unset key does.
        show_in_session_list=section.read("show_in_session_list", _safe_bool),
        # Default False for all three: an unparseable value must never declare the
        # app an agent, open code channels or let a code channel dispatch work.
        agent_sessions=section.read("agent_sessions", _safe_bool),
        code_channel_dispatch=section.read("code_channel_dispatch", _safe_bool),
        code_channels=section.read("code_channels", _safe_bool),
        # Default False for both: an unparseable value must never let a Slack thread
        # dispatch work, nor admit a public channel's members to what it shows.
        thread_conductor=section.read("thread_conductor", _safe_bool),
        thread_conductor_public_channels=section.read(
            "thread_conductor_public_channels", _safe_bool
        ),
        # Only a real boolean is a choice: anything else reads as unset, which opens
        # no Conductor thread and leaves new code channels to the earlier key.
        conductor_mode=mode if isinstance(mode := section.get("conductor_mode"), bool) else None,
        # Default False: an unparseable value must never add user scopes or PKCE.
        slack_mcp=section.read("slack_mcp", _safe_bool),
        code_channel_defaults=_build_code_channel_defaults(slack_data.get("code_channel_defaults")),
        shared_access=_build_shared_access(slack_data.get("shared_access")),
    )


def _build_shared_access(raw: object) -> SlackSharedAccessConfig:
    """``slack.shared_access``: switches on only for a literal ``true``, ids well-formed."""
    data = _safe_dict(raw)
    return SlackSharedAccessConfig(
        enabled=data.get("enabled") is True,
        user_ids=shared_user_ids(data.get("user_ids")),
        verify_with_slack=data.get("verify_with_slack") is True,
    )


def _code_channel_default_str(raw: object) -> str | None:
    """A stored default as a trimmed string, or ``None`` for unset/invalid.

    ``None`` is the one "no default" spelling: an empty string, a non-string and
    an over-long value all read as unset rather than as a value that would then
    fail every lookup downstream.
    """
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if not value or len(value) > CODE_CHANNEL_DEFAULT_MAX:
        return None
    return value


def _build_code_channel_defaults(raw: object) -> CodeChannelDefaultsConfig:
    """``slack.code_channel_defaults`` with every field normalized.

    A non-object reads as all-unset. An effort outside the shared level ladder is
    dropped (``None``) rather than kept: the session layer would refuse it anyway,
    and keeping it would make the settings page show a level nothing applies.
    """
    data = _safe_dict(raw)
    effort = _code_channel_default_str(data.get("reasoning_effort"))
    return CodeChannelDefaultsConfig(
        folder=_code_channel_default_str(data.get("folder")),
        agent=_code_channel_default_str(data.get("agent")),
        model=_code_channel_default_str(data.get("model")),
        reasoning_effort=effort if is_valid_effort(effort) else None,
        approval_mode=_code_channel_approval_mode(data.get("approval_mode")),
        conductor_mode=True if data.get("conductor_mode") is True else None,
    )


def _code_channel_approval_mode(raw: object) -> str | None:
    """A stored approval mode that changes anything (``trust_reads`` / ``trust``).

    ``ask`` is the default, so it reads as unset like every other "no default"
    spelling; an unknown value reads as unset too -- the fail-safe direction, a
    channel that asks -- rather than as a posture nobody chose.
    """
    value = _code_channel_default_str(raw)
    if value in CODE_CHANNEL_APPROVAL_MODES and value != CODE_CHANNEL_APPROVAL_ASK:
        return value
    return None


def _threshold_pair(section: SectionReader) -> tuple[int, int]:
    """A channel's ``(soft, hard)`` context thresholds, each change reported by ``read``.

    The soft read is bounded by the hard value, which is what the DTO's
    ``_normalize_threshold_pair`` would pull it down to, so a soft above hard warns.
    """
    hard = section.read("hard_threshold_pct", _threshold_pct, unclamped=_safe_int)
    soft = section.read("soft_threshold_pct", _safe_int, THRESHOLD_PCT_MIN, hard)
    return soft, hard


def _owner_user_id(raw: object) -> int:
    """A channel owner's numeric user id, or 0 (no owner) for anything but a positive int.

    Fail closed: a string, a boolean or a group id (negative) names nobody.
    """
    return raw if type(raw) is int and raw > 0 else 0


def _owner_text(raw: object) -> str:
    """A channel owner's identity string, or empty (no owner) for a non-string."""
    return raw.strip() if isinstance(raw, str) else ""


def _build_telegram_config(telegram_data: dict) -> TelegramConfig:
    section = SectionReader(TelegramConfig, telegram_data)
    return TelegramConfig(
        session_folder=_coerce_session_folder(section.get("session_folder")),
        enabled=bool(section.get("enabled")),
        bot_token=str(section.get("bot_token")),
        allowed_user_ids=_coerce_int_ids(section.get("allowed_user_ids")),
        owner_user_id=_owner_user_id(section.get("owner_user_id")),
        soft_threshold_pct=section.read("soft_threshold_pct", _threshold_pct, unclamped=_safe_int),
        show_thinking=bool(section.get("show_thinking")),
        allow_forum=bool(section.get("allow_forum")),
        voice_replies=bool(section.get("voice_replies")),
        forum_activation=_validate_telegram_activation(
            str(section.get("forum_activation") or section.default("forum_activation"))
        ),
        allowed_forum_chat_ids=_coerce_int_ids(section.get("allowed_forum_chat_ids")),
        max_text_inject_kb=section.read("max_text_inject_kb", _safe_int, 1),
        # The parser reads raw JSON entries, so it is handed only a stored value;
        # an omitted key is the field default as built.
        accounts=(
            _parse_telegram_accounts(telegram_data["accounts"])
            if "accounts" in telegram_data
            else section.default("accounts")
        ),
    )


def _build_weixin_config(weixin_data: dict) -> WeixinConfig:
    section = SectionReader(WeixinConfig, weixin_data)
    soft, hard = _threshold_pair(section)
    return WeixinConfig(
        session_folder=_coerce_session_folder(section.get("session_folder")),
        enabled=bool(section.get("enabled")),
        token=str(section.get("token")),
        account_id=str(section.get("account_id")),
        base_url=str(section.get("base_url") or section.default("base_url")),
        dm_policy=str(section.get("dm_policy") or section.default("dm_policy")),
        allowed_user_ids=_coerce_opaque_str_ids(section.get("allowed_user_ids")),
        owner_user_id=_owner_text(section.get("owner_user_id")),
        soft_threshold_pct=soft,
        hard_threshold_pct=hard,
    )


def _build_whatsapp_config(whatsapp_data: dict) -> WhatsAppConfig:
    section = SectionReader(WhatsAppConfig, whatsapp_data)
    soft, hard = _threshold_pair(section)
    return WhatsAppConfig(
        session_folder=_coerce_session_folder(section.get("session_folder")),
        enabled=bool(section.get("enabled")),
        dm_policy=str(section.get("dm_policy") or section.default("dm_policy")),
        allowed_wa_ids=_coerce_str_ids(section.get("allowed_wa_ids")),
        groups=_coerce_whatsapp_groups(section.get("groups")),
        db_path=str(section.get("db_path")),
        soft_threshold_pct=soft,
        hard_threshold_pct=hard,
        # _safe_bool, not bool(): a hand-edited "false" must not turn on a billed service.
        auto_reply_to_voice=section.read("auto_reply_to_voice", _safe_bool),
    )


def _build_discord_config(discord_data: dict) -> DiscordConfig:
    section = SectionReader(DiscordConfig, discord_data)
    return DiscordConfig(
        session_folder=_coerce_session_folder(section.get("session_folder")),
        enabled=bool(section.get("enabled")),
        bot_token=str(section.get("bot_token")),
        # Discord user IDs are numeric snowflakes that exceed 2^53 —
        # keep them as strings (JSON round-trip safe, matches the
        # transport's string comparison).
        allowed_user_ids=_coerce_str_ids(section.get("allowed_user_ids")),
        # One snowflake through the list coercer, so a non-digit value is
        # dropped to "" (no explicit owner) rather than kept.
        owner_id=(_coerce_str_ids([section.get("owner_id")]) or [""])[0],
        allowed_thread_ids=_coerce_str_ids(section.get("allowed_thread_ids")),
        allowed_channel_ids=_coerce_str_ids(section.get("allowed_channel_ids")),
        auto_thread=bool(section.get("auto_thread")),
        soft_threshold_pct=section.read("soft_threshold_pct", _threshold_pct, unclamped=_safe_int),
        reactions_enabled=bool(section.get("reactions_enabled")),
        show_thinking=bool(section.get("show_thinking")),
        show_timing_footer=bool(section.get("show_timing_footer")),
    )


def _build_webex_config(webex_data: dict) -> WebexConfig:
    section = SectionReader(WebexConfig, webex_data)
    soft, hard = _threshold_pair(section)
    return WebexConfig(
        session_folder=_coerce_session_folder(section.get("session_folder")),
        enabled=bool(section.get("enabled")),
        bot_token=str(section.get("bot_token")),
        allowed_emails=(
            [e for e in section.get("allowed_emails") if isinstance(e, str) and e]
            if isinstance(section.get("allowed_emails"), list)
            else section.default("allowed_emails")
        ),
        owner_email=_owner_text(section.get("owner_email")),
        # Group spaces are a SECURITY decision, so the read is as explicit
        # as the write: a field the loader forgets is not merely lost, it
        # silently reverts to the safe default on the next restart while
        # the settings panel keeps showing the saved value it read from
        # config.json — the operator sees an enabled space allow-list and
        # the gateway answers nobody.
        allow_group_rooms=bool(section.get("allow_group_rooms")),
        allowed_room_ids=[
            r for r in _safe_list(section.get("allowed_room_ids")) if isinstance(r, str) and r
        ],
        reply_in_thread=bool(section.get("reply_in_thread")),
        wdm_base=str(section.get("wdm_base") or section.default("wdm_base")),
        soft_threshold_pct=soft,
        hard_threshold_pct=hard,
    )


def _build_imessage_config(imessage_data: dict) -> IMessageConfig:
    section = SectionReader(IMessageConfig, imessage_data)
    soft, hard = _threshold_pair(section)
    return IMessageConfig(
        session_folder=_coerce_session_folder(section.get("session_folder")),
        enabled=bool(section.get("enabled")),
        db_path=str(section.get("db_path")),
        allowed_handles=[
            h for h in _safe_list(section.get("allowed_handles")) if isinstance(h, str) and h
        ],
        service=str(section.get("service") or section.default("service")),
        soft_threshold_pct=soft,
        hard_threshold_pct=hard,
    )


def _build_signal_config(signal_data: dict) -> SignalConfig:
    """The ``signal`` section, its identities read the way the channel reads them.

    ``signal_cli.identifiers.coerce_identifier`` is the channel's own reading of a
    number or ACI, so config and the channel cannot disagree about an entry; the
    full shape check and its warning stay with the channel
    (``signal_cli.transport.warn_unusable_entries``). Imported only when there is an
    identity to read, so loading config with no Signal account pulls in no
    ``signal_cli`` module; an empty value reads as ``""`` either way.
    """
    section = SectionReader(SignalConfig, signal_data)
    account: object = section.get("account")
    numbers = _safe_list(section.get("allowed_numbers"))
    if account or numbers:
        from kiro_crew.signal_cli.identifiers import coerce_identifier

        account = coerce_identifier(account)
        numbers = [n for n in map(coerce_identifier, numbers) if n]
    return SignalConfig(
        session_folder=_coerce_session_folder(section.get("session_folder")),
        enabled=section.read("enabled", _safe_bool),
        account=str(account or ""),
        allowed_numbers=numbers,
        soft_threshold_pct=section.read("soft_threshold_pct", _threshold_pct),
        hard_threshold_pct=section.read("hard_threshold_pct", _threshold_pct),
    )


def _build_teams_config(teams_data: dict) -> TeamsConfig:
    section = SectionReader(TeamsConfig, teams_data)
    soft, hard = _threshold_pair(section)
    return TeamsConfig(
        session_folder=_coerce_session_folder(section.get("session_folder")),
        enabled=bool(section.get("enabled")),
        app_id=str(section.get("app_id")),
        # Secret is env-only (MICROSOFT_APP_PASSWORD). Never sourced from
        # config.json, which the agent can read — keeps the Azure Bot
        # credential out of any agent-readable file.
        app_password=section.default("app_password"),
        tenant_id=str(section.get("tenant_id")),
        allowed_emails=(
            [e for e in section.get("allowed_emails") if isinstance(e, str) and e]
            if isinstance(section.get("allowed_emails"), list)
            else section.default("allowed_emails")
        ),
        owner_id=_owner_text(section.get("owner_id")),
        soft_threshold_pct=soft,
        hard_threshold_pct=hard,
    )


def _build_wecom_config(wecom_data: dict) -> WeComConfig:
    section = SectionReader(WeComConfig, wecom_data)
    soft, hard = _threshold_pair(section)
    return WeComConfig(
        session_folder=_coerce_session_folder(section.get("session_folder")),
        # _safe_bool, not bool(): `bool("false")` is True, so a JSON string
        # would read the operator's "off" as "on" -- enabling a channel,
        # or opening it to every org member, from a config value that says the
        # opposite. A non-bool must read as the default, not as truthy.
        enabled=section.read("enabled", _safe_bool),
        allowed_users=[
            u
            for u in _safe_list(section.get("allowed_users"))
            if isinstance(u, dict) and u.get("userid")
        ],
        allow_all_users=section.read("allow_all_users", _safe_bool),
        ws_url=str(section.get("ws_url")),
        soft_threshold_pct=soft,
        hard_threshold_pct=hard,
    )


def _build_feishu_config(feishu_data: dict) -> FeishuConfig:
    section = SectionReader(FeishuConfig, feishu_data)
    soft, hard = _threshold_pair(section)
    return FeishuConfig(
        enabled=section.read("enabled", _safe_bool),
        allowed_open_ids=_coerce_opaque_str_ids(section.get("allowed_open_ids")),
        # Shape-safe coercion rather than bool() / a raw comprehension:
        # the schema type check already substitutes the default for a
        # wrong-typed value, and these helpers keep the guarantee local
        # to the parse (and dedupe + strip the opaque ou_/oc_ ids).
        allow_group=section.read("allow_group", _safe_bool),
        allowed_group_ids=_coerce_opaque_str_ids(section.get("allowed_group_ids")),
        soft_threshold_pct=soft,
        hard_threshold_pct=hard,
        session_folder=_coerce_session_folder(section.get("session_folder")),
    )


def _build_wakatime_config(wakatime_data: dict) -> WakaTimeConfig:
    section = SectionReader(WakaTimeConfig, wakatime_data)
    return WakaTimeConfig(
        enabled=bool(section.get("enabled")),
        api_base_url=str(section.get("api_base_url") or section.default("api_base_url")),
        send_heartbeats=section.read("send_heartbeats", _safe_bool),
        oauth_client_id=str(section.get("oauth_client_id") or section.default("oauth_client_id")),
    )


# ---------------------------------------------------------------------------
# Speech-to-text (DTO and degradation rules in ``config.sections``).
# ---------------------------------------------------------------------------


def _build_stt_config(stt_data: dict) -> SttConfig:
    section = SectionReader(SttConfig, stt_data)
    return SttConfig(
        enabled=section.read("enabled", _safe_bool),
        # The raw value, not ``section.get``: an ABSENT key must reach the
        # resolver as ``None`` so it takes the edition's default
        # (``default_stt_provider``) rather than the field's ``local``.
        provider=_validated_stt_provider(stt_data.get("provider")),
        model=_validated_stt_model(
            section.get("model"),
            custom_path=section.get("custom_model_path"),
            custom_sha256=section.get("custom_model_sha256"),
        ),
        custom_model_path=_sections._validated_stt_custom_path(section.get("custom_model_path")),
        custom_model_sha256=_sections._validated_stt_custom_sha256(
            section.get("custom_model_sha256")
        ),
        language_code=section.get("language_code"),
        # Reached through the module rather than re-exported: the loader facade's
        # import list from `sections` is a frozen pre-split snapshot
        # (test_config_module_boundaries), so a new name must not join it.
        polish=section.read("polish", _safe_bool),
        streaming=section.read("streaming", _safe_bool),
        silence_ms=section.read(
            "silence_ms", _safe_int, lo=_STT_MIN_SILENCE_MS, hi=_STT_INTERVAL_MS_MAX
        ),
        partial_interval_ms=section.read(
            "partial_interval_ms",
            _safe_int,
            lo=_STT_MIN_PARTIAL_INTERVAL_MS,
            hi=_STT_INTERVAL_MS_MAX,
        ),
        idle_evict_secs=section.read(
            "idle_evict_secs", _safe_int, lo=_STT_IDLE_EVICT_SECS_MIN, hi=_STT_IDLE_EVICT_SECS_MAX
        ),
        threads=_sections._validated_stt_threads(section.get("threads")),
        endpointing=section.read("endpointing", _safe_bool),
        submit_on_release=section.read("submit_on_release", _safe_bool),
        slide_to_send=section.read("slide_to_send", _safe_bool),
        dictation_panel=section.read("dictation_panel", _safe_bool),
        dictation_note=section.read("dictation_note", _safe_bool),
        timeout_secs=section.read(
            "timeout_secs", _safe_int, lo=_STT_MIN_TIMEOUT_SECS, hi=_STT_MAX_TIMEOUT_SECS
        ),
        transcribe_region=section.get("transcribe_region"),
        transcribe_profile=section.get("transcribe_profile"),
        transcribe_vocabulary=_sections._validated_transcribe_vocabulary(
            section.get("transcribe_vocabulary")
        ),
        transcribe_languages=_sections._validated_transcribe_languages(
            section.get("transcribe_languages")
        ),
    )
