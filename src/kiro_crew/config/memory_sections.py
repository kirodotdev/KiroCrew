"""Sections for what Kiro Crew keeps and derives across sessions.

Owns the DTOs, defaults and field coercion for ``memory``, ``knowledge``,
``skills``, ``session_summary`` and the named ``memory_stores`` records, plus the
raw-dict merge a store override applies over the top-level ``memory`` section.
``config.sections`` re-exports every name; this module never imports it, the
loader, schema or validation.
"""

from __future__ import annotations

import unicodedata as _unicodedata
from dataclasses import dataclass, field

from kiro_crew.config.fields import _meta, field_default
from kiro_crew.effort import EFFORT_LEVELS


def _warn_once_per_read(msg: str, *args: object) -> None:
    """Log a section check's WARNING once per disk read of the config files.

    ``load()`` builds :class:`SkillsConfig` and :class:`SessionSummaryConfig` on every
    call, cached document or not, so their checks log through the warn-once set the
    loader clears on each read, ``sections_agent_fields._warn_agent_field_once``. It
    is imported at call time: ``fields`` is this module's only config import at module
    scope, and a value that passes its check logs nothing.
    """
    from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

    _warn_agent_field_once(msg, *args)


#: Ceiling of ``memory.startup_recall_timeout_secs``. The dashboard's early embed
#: keeps its own allowance above it, so a build never outwaits the embed it joined.
STARTUP_RECALL_TIMEOUT_MAX_SECS = 10.0

#: Floor of ``memory.history_idle_hours`` on load: the same 0.5 hours the dashboard's
#: settings write clamps to, so a hand-edited file cannot go lower.
HISTORY_IDLE_HOURS_MIN = 0.5

#: ``memory.kind_routing`` values; :mod:`kiro_crew.memory_kind_routing` says what each does.
#: Any other stored value, ``shadow`` included, reads as the default (``kind_routing_mode_from``).
KIND_ROUTING_MODES = ("off", "enforce")

#: ``memory.pref_kind_routing`` values; :mod:`kiro_crew.memory_pref_kind_routing` says what each does.
PREF_KIND_ROUTING_MODES = ("off", "shadow", "enforce")

#: Longest ``memory.extraction_instructions`` kept on load; the rest is dropped so one
#: pasted page cannot crowd the transcript out of the consolidation prompt.
EXTRACTION_INSTRUCTIONS_MAX_CHARS = 2000

#: ``memory.lesson_origin_gate`` values; :mod:`kiro_crew.memory_origin_gate` says what each does.
#: Any other stored value, ``shadow`` included, reads as the default (``lesson_origin_gate_mode_from``).
LESSON_ORIGIN_GATE_MODES = ("off", "enforce")
#: ``memory.fact_origin_gate`` values; :mod:`kiro_crew.memory_fact_origin_gate` says what each does.
#: Any other stored value, ``shadow`` included, reads as the default (``fact_origin_gate_mode_from``).
FACT_ORIGIN_GATE_MODES = ("off", "enforce")

#: ``memory.lesson_tier_policy`` values; :mod:`kiro_crew.memory_tier_policy` says what each does.
LESSON_TIER_POLICY_MODES = ("off", "shadow", "enforce")
#: ``memory.lesson_fold`` values; :mod:`kiro_crew.memory_lesson_fold` says what each does.
LESSON_FOLD_MODES = ("off", "enforce")

#: ``memory.pinned_memory`` values; :mod:`kiro_crew.pinned_memory` says what each does.
PINNED_MEMORY_MODES = ("off", "enforce")

#: ``memory.rule_authority_order`` values; :mod:`kiro_crew.memory_rule_authority` says what each does.
RULE_AUTHORITY_ORDER_MODES = ("off", "enforce", "newest_first")
#: ``memory.relevance_rule`` values; :mod:`kiro_crew.memory_relevance_rule` says what each does.
#: Any other stored value, ``shadow`` included, reads as the default (``relevance_rule_mode_from``).
RELEVANCE_RULE_MODES = ("off", "enforce")

#: Memory stages whose ``shadow`` mode was removed once ``enforce`` became the
#: default. The config check reads a stored ``shadow`` on any of them as ``enforce``
#: before its enum check, so an old config loads with no warning.
SHADOW_RETIRED_STAGES = (
    "kind_routing",
    "lesson_fold",
    "rule_authority_order",
    "relevance_rule",
    "lesson_origin_gate",
    "fact_origin_gate",
    "member_lesson_dedup",
)

#: ``memory.member_lesson_dedup`` values; :mod:`kiro_crew.memory_lesson_dedup` says what each does.
#: Any other stored value, ``shadow`` included, reads as the default (``member_lesson_dedup_mode_from``).
MEMBER_LESSON_DEDUP_MODES = ("off", "enforce")

#: ``memory.lesson_topic_index`` values; :mod:`kiro_crew.memory_lesson_topic_index`
#: says what each does.
LESSON_TOPIC_INDEX_MODES = ("off", "shadow", "enforce")
#: ``memory.inject_lessons_per_turn`` values. ``shadow`` sends nothing and records
#: what ``enforce`` would send (``context_assembly.store_admission.turn_lessons_block``).
INJECT_LESSONS_PER_TURN_MODES = ("off", "shadow", "enforce")
#: ``memory.lesson_triggers`` values; :mod:`kiro_crew.lesson_triggers` says what each does.
LESSON_TRIGGERS_MODES = ("off", "shadow", "enforce")

#: ``memory.dream`` values; :mod:`kiro_crew.memory_dream` says what each does.
DREAM_MODES = ("off", "propose")

#: ``memory.consolidation_selection`` values; :mod:`kiro_crew.history_consolidation_selection`
#: says what each does.
CONSOLIDATION_SELECTION_MODES = ("newest", "relevance")

#: ``memory.embedding_provider`` values. ``ollama_http`` selects the Ollama server
#: backend in :mod:`kiro_crew.embeddings_ollama`.
OLLAMA_HTTP_PROVIDER = "ollama_http"
EMBEDDING_PROVIDERS = ("llama_cpp", OLLAMA_HTTP_PROVIDER)
OLLAMA_DEFAULT_URL = "http://127.0.0.1:11434"
#: ``memory.ollama_auth`` values. Any other value stops the backend rather than
#: reading as ``"none"``, so a misspelt scheme never sends unsigned requests.
OLLAMA_AUTH_SCHEMES = ("none", "aws_sigv4")
OLLAMA_DEFAULT_AWS_SERVICE = "execute-api"


#: ``memory.provider.mode`` values; :mod:`kiro_crew.memory_provider.resolver` says what each does.
MEMORY_PROVIDER_MODES = ("builtin", "replace", "augment")
#: ``memory_stores.<name>.provider_mode`` values.
STORE_PROVIDER_MODES = ("inherit", "builtin")
MEMORY_PROVIDER_TIMEOUT_DEFAULT_SECS = 3.0
MEMORY_PROVIDER_TIMEOUT_MAX_SECS = 10.0


#: ``memory.index.mode`` values; :mod:`kiro_crew.memory_index.store_index` says what each does.
MEMORY_INDEX_MODES = ("off", "shadow", "on")
MEMORY_INDEX_EXACT_ROWS_DEFAULT = 20_000


@dataclass
class MemoryIndexConfig:
    """The memory index recall reads candidates from (``memory_index/``)."""

    mode: str = field(
        default="on",
        metadata=_meta(
            "Memory Index Mode",
            "'on' answers recall from an index beside each store, and reads every "
            "memory until the index is ready. 'off' reads every memory. 'shadow' builds "
            "the index but answers from the full read, to compare the two.",
            enum=list(MEMORY_INDEX_MODES),
        ),
    )
    backend: str = field(
        default="local",
        metadata=_meta(
            "Memory Index Backend",
            "Which index backend serves the stores. 'local' keeps the index in files "
            "beside each store; 'exact' is the reference scan.",
        ),
    )
    exact_rows: int = field(
        default=MEMORY_INDEX_EXACT_ROWS_DEFAULT,
        metadata=_meta(
            "Memory Index Exact Rows",
            "Below this many stored vectors a store's vector search compares every "
            "vector instead of an approximate graph.",
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> MemoryIndexConfig:
        """Normalize: anything unreadable is the default (on)."""
        if not isinstance(section, dict):
            return cls()
        mode, backend, exact_rows = (
            section.get("mode"),
            section.get("backend"),
            section.get("exact_rows"),
        )
        if isinstance(exact_rows, bool) or not isinstance(exact_rows, int) or exact_rows < 0:
            exact_rows = MEMORY_INDEX_EXACT_ROWS_DEFAULT
        return cls(
            mode=mode if mode in MEMORY_INDEX_MODES else "on",
            backend=backend.strip() if isinstance(backend, str) and backend.strip() else "local",
            exact_rows=exact_rows,
        )


@dataclass
class MemoryProviderConfig:
    """Which memory provider answers. Written only by ``PUT /api/memory/provider``."""

    mode: str = field(
        default="builtin",
        metadata=_meta(
            "Memory Provider Mode",
            "'builtin' uses Crew's own memory. 'replace' hands all learned memory to "
            "the provider named by memory.provider.id; Crew's own memory stays on disk "
            "untouched and comes back when switched back. 'augment' keeps Crew's own "
            "memory and adds the provider as a read-only source. Changed only from "
            "the owner's PUT /api/memory/provider, and applies to new chats.",
            enum=list(MEMORY_PROVIDER_MODES),
        ),
    )
    id: str = field(
        default="",
        metadata=_meta(
            "Memory Provider",
            "The provider in use, as 'app:<app id>/<provider id>'. Kept after a switch "
            "back to 'builtin' so chats that started on the provider stay on it.",
        ),
    )
    timeout_secs: float = field(
        default=MEMORY_PROVIDER_TIMEOUT_DEFAULT_SECS,
        metadata=_meta(
            "Memory Provider Timeout",
            "Seconds a chat's first message waits for the provider's memory before "
            "the chat starts with a 'memory unavailable' notice (0.5 to 10).",
        ),
    )
    switched_at: float = field(
        default=0.0,
        metadata=_meta(
            "Memory Provider Switched At",
            "When the mode or provider last changed (epoch seconds). Chats created "
            "before it keep the provider they started with.",
        ),
    )
    stop_learning_ack: bool = field(
        default=False,
        metadata=_meta(
            "Memory Provider Learning Stop Acknowledged",
            "The owner accepted that automatic learning stops in 'replace' mode "
            "because the provider takes no consolidation input.",
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> MemoryProviderConfig:
        """Normalize: anything unreadable is the built-in default."""
        if not isinstance(section, dict):
            return cls()
        mode = section.get("mode")
        provider_id = section.get("id")
        timeout = section.get("timeout_secs")
        switched = section.get("switched_at")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            timeout = MEMORY_PROVIDER_TIMEOUT_DEFAULT_SECS
        if isinstance(switched, bool) or not isinstance(switched, (int, float)):
            switched = 0.0
        return cls(
            mode=mode if mode in MEMORY_PROVIDER_MODES else "builtin",
            id=provider_id.strip() if isinstance(provider_id, str) else "",
            timeout_secs=min(MEMORY_PROVIDER_TIMEOUT_MAX_SECS, max(0.5, float(timeout))),
            switched_at=max(0.0, float(switched)),
            stop_learning_ack=section.get("stop_learning_ack") is True,
        )


@dataclass
class MemoryConfig:
    embedding_provider: str = field(
        default="llama_cpp",
        metadata=_meta(
            "Embedding Provider",
            "Vector embedding backend (always-on). 'llama_cpp' runs the model in-process "
            "via vendored llama-cpp-python. 'ollama_http' sends memory and knowledge text "
            "to the Ollama server at memory.ollama_url; set memory.ollama_model and "
            "memory.embedding_dim to match its model. Legacy configs with 'ollama' or "
            "'none' are auto-migrated to 'llama_cpp'. Switching changes the vector "
            "space, so stored embeddings are regenerated in the background.",
            enum=list(EMBEDDING_PROVIDERS),
            restart=True,
        ),
    )
    embedding_dim: int = field(
        default=1024,
        metadata=_meta(
            "Embedding Dimension",
            "Dimensionality of embedding vectors. Changing it changes the vector "
            "space, so every stored embedding must be regenerated -- applied by the "
            "Settings embedding-model action, not by a plain config write.",
            restart=True,
        ),
    )
    ollama_url: str = field(
        default=OLLAMA_DEFAULT_URL,
        metadata=_meta(
            "Ollama URL",
            "Base URL of the Ollama server used when embedding_provider is "
            "'ollama_http'. A loopback address keeps text on this machine; any other "
            "host needs ollama_allow_remote and an https:// URL. Credentials, query "
            "strings and redirects are refused.",
            restart=True,
        ),
    )
    ollama_model: str = field(
        default="",
        metadata=_meta(
            "Ollama Embedding Model",
            "Name of the embedding model the Ollama server serves, as listed by its "
            "/api/tags (for example 'nomic-embed-text'). Required for 'ollama_http'. "
            "It names the vector space, so changing it regenerates stored embeddings.",
            restart=True,
        ),
    )
    ollama_allow_remote: bool = field(
        default=False,
        metadata=_meta(
            "Allow Remote Ollama Server",
            "Permit a non-loopback memory.ollama_url. Memory and knowledge text then "
            "leaves this machine, so it is off by default and the URL must use https://.",
            restart=True,
        ),
    )
    ollama_auth: str = field(
        default="none",
        metadata=_meta(
            "Ollama Request Signing",
            "How requests to memory.ollama_url are authenticated. 'none' sends them "
            "as they are. 'aws_sigv4' signs every request with AWS Signature Version 4, "
            "for a server behind an IAM-authorized endpoint such as API Gateway; "
            "credentials come from the AWS default chain or memory.ollama_aws_profile "
            "and need the botocore package. A request that cannot be signed is not sent.",
            enum=list(OLLAMA_AUTH_SCHEMES),
            restart=True,
        ),
    )
    ollama_aws_region: str = field(
        default="",
        metadata=_meta(
            "Ollama AWS Region",
            "Region the 'aws_sigv4' signature is scoped to (for example 'us-west-2'). "
            "Empty uses AWS_REGION, then AWS_DEFAULT_REGION; with none of them set the "
            "backend sends nothing.",
            restart=True,
        ),
    )
    ollama_aws_service: str = field(
        default=OLLAMA_DEFAULT_AWS_SERVICE,
        metadata=_meta(
            "Ollama AWS Service",
            "Service name the 'aws_sigv4' signature is scoped to. 'execute-api' is "
            "API Gateway; 'lambda' is a Lambda function URL.",
            restart=True,
        ),
    )
    ollama_aws_profile: str = field(
        default="",
        metadata=_meta(
            "Ollama AWS Profile",
            "Named AWS profile whose credentials sign 'aws_sigv4' requests. Empty uses "
            "the default credential chain. Only the name is stored, never a secret.",
            restart=True,
        ),
    )
    embedding_threads: int = field(
        default=4,
        metadata=_meta(
            "Embedding Threads",
            "CPU threads for an explicit memory query or user-started re-embedding. "
            "Defaults to 4, capped one core below the CPUs this process may run on -- "
            "never below one thread, so a single-core host still embeds -- to leave the "
            "event loop a core wherever there is one to spare, and 6 where the process "
            "may use 12 or more CPUs; 4 means that default, "
            "so 4 cannot be pinned where the process may use 4 or fewer, or 12 or "
            "more CPUs (there a 4 runs 6; set 3 or 5 to stay low). Any other "
            "setting is honoured up to that count, which a CPU-set restriction "
            "(--cpuset-cpus, taskset) narrows; a CFS quota (--cpus, cpu.max) "
            "lowers the default the same way but not a value you set. "
            "All memory stores share one "
            "model and inference worker. "
            "V2 message context does not run an embedding search; V1 retains "
            "its session-start retrieval.",
        ),
    )
    embedding_bulk_threads: int = field(
        default=1,
        metadata=_meta(
            "Embedding Threads (bulk)",
            "CPU threads for BACKGROUND corpus embedding — the re-embed sweep that "
            "gives imported memories semantic reach, plus imports and consolidation — "
            "as opposed to a query you are waiting on. Defaults to 1: nothing waits on "
            "this work (those rows are keyword-searchable meanwhile), so it is tuned to "
            "use fewer resources rather than finish early. Both classes share one "
            "inference worker; waiting interactive queries take priority. 0 means "
            "inherit Embedding Threads. Explicit settings are honoured up to "
            "the CPUs this process may run on.",
        ),
    )
    embedding_bulk_duty: float = field(
        default=0.2,
        metadata=_meta(
            "Embedding Duty Cycle (bulk)",
            "Fraction of wall time a background embedding sweep targets for computing. "
            "At the default 0.2 the shared worker targets an idle interval four times "
            "as long as each bulk inference. Parallel stores share this pacing; "
            "interactive queries can interrupt the idle interval. "
            "The sweep resumes across restarts, so it need not finish in one session. "
            "A target rather than a ceiling: one unusually slow row is capped at a "
            "30-second pause and so runs hotter than the configured share. 1.0 runs "
            "flat out. Clamped to [0.05, 1.0]; a sweep a user explicitly starts from "
            "Settings is never paced.",
        ),
    )
    embedding_idle_evict_secs: int | str = field(
        default="auto",
        metadata=_meta(
            "Unload Embedding Model When Idle (seconds)",
            "Seconds without any embedding before the embedding model is unloaded "
            "from memory. The next search or memory write loads it again, which takes "
            "a few seconds. 0 keeps the model loaded. 'auto' (the default) is 600 on "
            "a machine with 16 GiB of memory or less, where opening, typing in or "
            "sending to a chat and any channel message load the model again before "
            "it is needed, and 3600 elsewhere. A number you set is always kept.",
        ),
    )
    embedding_weight_repack: bool = field(
        default=True,
        metadata=_meta(
            "Repack Embedding Model Weights",
            "Keep a CPU-optimised second copy of the embedding model's weights, which "
            "makes background embedding faster. Where that copy is made, as on Apple "
            "Silicon Macs, turning it off saves about 450 MB while the model is loaded; "
            "background embedding gets slower, and new vectors differ very slightly from "
            "ones already stored. On x86_64 Linux the shipped model gets no second copy, "
            "so this changes nothing there. Applies the next time the model loads.",
        ),
    )
    embedding_child_process: bool = field(
        default=False,
        metadata=_meta(
            "Run Embeddings in a Child Process",
            "Load the embedding model and run inference in a separate low-priority "
            "process, so embedding work never competes with the gateway itself. Off "
            "by default: the model runs inside the gateway. The child cannot yet stop "
            "a long background embedding when you ask for one, so a search or prompt "
            "can wait behind it and fall back to keyword results; turn it on only if "
            "the gateway itself is slow under embedding load. If the child cannot "
            "start, the model loads inside the gateway instead. Takes effect at the "
            "next model load.",
        ),
    )
    consolidation_write_child_process: bool = field(
        default=False,
        metadata=_meta(
            "Run Consolidation Memory Writes in a Child Process",
            "Run the memory writes that history consolidation makes (extracted facts, "
            "episodes and lessons) in a separate low-priority process, so they never "
            "compete with turn context building for the gateway's interpreter lock. "
            "Off by default: the writes run inside the gateway. Takes effect at the "
            "next consolidation pass.",
        ),
    )
    recall_pool_processes: int = field(
        default=0,
        metadata=_meta(
            "Recall Worker Processes",
            "Number of child processes that answer the memory reads of a turn's context "
            "(facts, episodes, lessons), so several sessions can build their context at "
            "the same time instead of taking turns on the gateway's interpreter lock. "
            "0 (the default) keeps those reads inside the gateway. Each process holds its "
            "own copy of the store's search data, so it uses memory in proportion to the "
            "store; see Recall Worker Memory Limit. If a process cannot start or fails, "
            "the read runs in the gateway instead. Takes effect within a second.",
        ),
    )
    recall_pool_worker_max_mb: int = field(
        default=3072,
        metadata=_meta(
            "Recall Worker Memory Limit (MB)",
            "Memory limit for one recall worker process. A worker is not started while "
            "less than this is free on the host, and a worker whose resident memory "
            "passes it after a read exits and is replaced by the next read. Only used "
            "when Recall Worker Processes is above 0.",
        ),
    )
    embed_model_url: str = field(
        default="",
        metadata=_meta(
            "Embedding Model URL",
            "Override HTTPS URL for the embedding model GGUF download (mirrored/airgapped "
            "deployments). Empty uses the public Kiro Crew CDN default; the "
            "KIROCREW_EMBED_MODEL_URL env var wins over both. The download is "
            "sha256-verified regardless of source.",
        ),
    )
    embed_model_path: str = field(
        default="",
        metadata=_meta(
            "Embedding Model Path",
            "Absolute path to a local GGUF embedding model to use INSTEAD of the bundled "
            "Qwen3-Embedding-0.6B. When set, the default model is never downloaded or "
            "installed, so a custom model survives a default-model version change. Set "
            "embedding_dim to the model's output width. Changing the model changes the "
            "vector space, so stored embeddings are regenerated automatically. The "
            "KIROCREW_EMBED_MODEL_PATH env var wins over this.",
            restart=True,
        ),
    )
    embed_model_id: str = field(
        default="",
        metadata=_meta(
            "Embedding Model ID",
            "Optional label for a custom model. The vector-space identity is "
            "'<label>:sha256:<digest>' of the model file's bytes, so different models "
            "of identical name and size are always told apart; this key cannot pin or "
            "override that identity. Applying a model from the dashboard writes the "
            "resulting id together with embed_model_stamp.",
            restart=True,
        ),
    )
    embed_model_stamp: list[int] = field(
        default_factory=list,
        metadata=_meta(
            "Embedding Model File Stamp",
            "Managed file identity for verified custom weights: device, inode, byte size, "
            "modification nanoseconds and change nanoseconds. An empty list means unverified.",
        ),
    )
    embed_rebuild_generation: str = field(
        default="",
        metadata=_meta(
            "Embedding Rebuild Generation",
            "Managed explicit-apply request identity. Stores acknowledge it only after "
            "invalidating their previous vectors; empty preserves ordinary upgrade behavior.",
        ),
    )
    embed_model_legacy_ids: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Embedding Model Legacy IDs",
            "Managed compatibility labels mapped to embed_model_id and embed_model_stamp. "
            "Preserves matching stored vectors across restarts; cleared when the model identity changes.",
        ),
    )
    semantic_confidence_threshold: float = field(
        default=0.8,
        metadata=_meta(
            "Semantic Confidence Threshold",
            "Minimum similarity score for semantic search results.",
        ),
    )
    episodic_dedup_threshold: float = field(
        default=0.88,
        metadata=_meta(
            "Episodic Dedup Threshold",
            "Similarity threshold for deduplicating episodic memories.",
        ),
    )
    episodic_max_results: int = field(
        default=8,
        metadata=_meta("Episodic Max Results", "Maximum episodic memory results per query."),
    )
    episodic_max_count: int = field(
        default=10_000,
        metadata=_meta(
            "Episodic Max Count",
            "V1 episodic storage cap. V2 retains memories without automatic capacity eviction.",
        ),
    )
    decay_rates: dict[str, float] = field(
        default_factory=dict,
        metadata=_meta(
            "Memory Decay Rates",
            "V1 only; V2 recall scores do not decay with age. "
            "Per-tag episodic recency decay rates, per day (retrieval score factor "
            "exp(-rate * days_old)). Keys are memory tags (case-insensitive); the "
            "reserved 'default' key replaces the built-in 0.03 for memories matching "
            "no configured tag. A memory carrying several configured tags uses the "
            "slowest (smallest) rate, so a broad tag can never age out a "
            "long-retention one. 0 means never ages out of retrieval ranking; 1 "
            "drops a memory out of retrieval within about a day. Ranking only: "
            "episodic_max_count cap eviction (lowest importance, then oldest) "
            "still applies regardless of decay rate. Values are clamped to 0..10; "
            "non-numeric values are ignored with a logged warning.",
        ),
    )
    semantic_keys: list[str] = field(
        default_factory=list,
        metadata=_meta("Semantic Keys", "Keys to index for semantic search."),
    )
    session_affinity: float = field(
        default=0.0,
        metadata=_meta(
            "V2 Session Affinity",
            "V2 only. Additive boost for memories from the current conversation "
            "in recall ranking (0 = disabled; 0.10 = recommended). When a query "
            "is ambiguous, same-session episodes score higher than identically "
            "relevant episodes from other sessions. The boost is a flat lift added "
            "after the recency term, only to entries already admitted on relevance, "
            "so it can rank a same-session entry above one from another session "
            "that scores up to 0.10 higher. Clamped to 0..0.10.",
        ),
    )
    recency_boost: float = field(
        default=0.0,
        metadata=_meta(
            "V2 Recency Boost",
            "V2 only. Maximum multiplicative boost for recent memories in recall "
            "ranking, falling off hyperbolically: half at 7 days, a third at 14 "
            "days (0 = disabled, preserving the default "
            "age-neutral ranking; 0.15 = a 15% boost for today's entries). A recent "
            "entry can outrank an older one that scores up to (1 + boost) times "
            "higher. Clamped to 0..1.",
        ),
    )
    history_idle_hours: float = field(
        default=3.0,
        metadata=_meta(
            "History Idle Hours",
            "Hours of inactivity before history consolidation.",
        ),
    )
    history_max_days: int = field(
        default=365,
        metadata=_meta("History Max Days", "Maximum days of history to retain."),
    )
    backup_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Automatic Memory Backups",
            "Take a daily rotating copy of every active memory store: the default "
            "store, named V1 stores and member V2 stores. This does not delete active "
            "memories.",
        ),
    )
    backup_keep: int = field(
        default=7,
        metadata=_meta(
            "Memory Backups Kept",
            "How many backups to keep per store after an automatic or requested backup. "
            "Values below 1 are treated as 1 so retention cannot empty the directory.",
        ),
    )
    persistence_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Persistence Enabled",
            "Global switch for persistent memory. Off: no automatic memory "
            "writes (lessons, consolidation extraction, task-runner lessons) "
            "and no stored memory/lessons injected into new sessions; "
            "within-conversation context is unaffected. Explicit dashboard "
            "edits and deletions stay available.",
        ),
    )
    writes_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Memory Writes Enabled",
            "Off: no automatic memory writes (lessons, consolidation extraction, "
            "task-runner lessons), the same writers Persistence Enabled stops, "
            "while stored memory and lessons are still injected into new sessions "
            "and memory_recall still answers. Incognito is unaffected. Explicit "
            "dashboard edits and deletions stay available.",
        ),
    )
    lesson_extraction_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Lesson Extraction Enabled",
            "Off: history consolidation and the task runner save no extracted "
            "lessons; every other memory write, learn_add and injection carry on.",
        ),
    )
    repeated_failures_notice: bool = field(
        default=False,
        metadata=_meta(
            "Weekly Repeated-Failures Note",
            "On: at most once a week, when an agent tool failure kept coming back "
            "during the last seven days, the bell gets one note that links to the "
            "Repeated failures card on the Memory page. Off by default; nothing is "
            "written to memory either way.",
        ),
    )
    show_lesson_sweep_notice: bool = field(
        default=False,
        metadata=_meta(
            "Show Removed-Lesson Notice in Chat",
            "On: when a new lesson makes the agent remove an older one that contradicts "
            "it, the chat that saved the new lesson shows a line naming both. Off by "
            "default; the agent is still told either way.",
        ),
    )
    kind_routing: str = field(
        default="enforce",
        metadata=_meta(
            "Consolidation Kind Routing",
            "Whether consolidation tags each project.* fact with a kind (fact, event "
            "or state) in one small extra model call and what it does with it. "
            "'enforce' (default) skips a state item (the status of tracked work, "
            "such as a code change under review, a ticket, a CI run or a branch, or "
            "a next step, a count or a worktree path) and writes facts and events "
            "as before. 'off' makes no extra call and writes every fact. A stored "
            "'shadow' reads as 'enforce'. Stored facts are never changed.",
            enum=list(KIND_ROUTING_MODES),
        ),
    )
    pref_kind_routing: str = field(
        default="off",
        metadata=_meta(
            "Preference Kind Routing",
            "Whether consolidation's pref.* and user.* facts get the same state check "
            "as project.* ones, so the status of tracked work is not stored as a fact "
            "about you. 'off' (default) keeps today's prompt and writes. 'shadow' "
            "writes every fact as before and, in one small extra model call after "
            "the writes, only counts within fixed size caps which ones would be "
            "skipped. 'enforce' tells consolidation that pref.* and user.* are only "
            "for your own preferences and who you are, and skips a state item. Facts "
            "you save yourself, the preferences file and stored facts are never "
            "changed.",
            enum=list(PREF_KIND_ROUTING_MODES),
        ),
    )
    extraction_instructions: str = field(
        default="",
        metadata=_meta(
            "Consolidation Instructions",
            "Free text, in your own words, that steers what history consolidation "
            "extracts: what to keep (for example 'keep build commands') and what never "
            "to store (for example 'never store customer names'). Empty (default) "
            "keeps today's prompt. It guides the model and is not a filter: it cannot "
            "change the answer format or the fixed rules, it does not touch memory "
            "that is already stored, and it never applies to facts you save "
            "yourself. Text past 2000 characters is ignored.",
        ),
    )
    lesson_origin_gate: str = field(
        default="enforce",
        metadata=_meta(
            "Lesson Origin Gate",
            "Whether a lesson learned from turns no person sent (another session's "
            "message, an auto-nudge, a cron or heartbeat run) may become a standing "
            "rule. 'enforce' (default) stores such a lesson as an on_topic finding, "
            "never dropping it, and gives an agent-triggered learn_add its own source. "
            "'off' lets such a lesson keep the tier it was given. A stored 'shadow' "
            "reads as 'enforce'. "
            "A span with a message from you keeps its tiers; judging each lesson by "
            "your own words is memory.lesson_tier_policy. Stored lessons are never "
            "changed. Whether a kirocrew learn add run counts as an agent's is "
            "decided by a best-effort check, not a boundary; on Windows it reads "
            "only the environment Kiro Crew gives an agent's processes.",
            enum=list(LESSON_ORIGIN_GATE_MODES),
        ),
    )
    fact_origin_gate: str = field(
        default="enforce",
        metadata=_meta(
            "Fact Origin Gate",
            "Whether facts about you (pref.* and user.* keys, and the preferences "
            "file) may be learned from turns no person sent (another session's "
            "message, an auto-nudge, a cron or heartbeat run). 'enforce' (default) "
            "does not write or delete those facts, or change the preferences file, "
            "from such turns. 'off' writes them as before. A stored 'shadow' reads "
            "as 'enforce'. Project facts, episodes and stored facts are never "
            "changed.",
            enum=list(FACT_ORIGIN_GATE_MODES),
        ),
    )
    defer_unattended_consolidation: bool = field(
        default=False,
        metadata=_meta(
            "Wait for Your Message to Consolidate",
            "On: an automatic consolidation pass over turns with no message from you "
            "(only automation, cron or heartbeat runs, or another session's messages) "
            "waits until a pass that includes one of your messages, and runs anyway "
            "once 120 rows are waiting or the oldest waiting row is 24 hours old. Off "
            "(default) consolidates as before. A manual consolidate and "
            "messaging-channel sessions are never deferred. Nothing waits while "
            "memory.fact_origin_gate or memory.lesson_origin_gate is enforce "
            "(the default of both, so set both to off to use this).",
        ),
    )
    batch_preference_passes: bool = field(
        default=False,
        metadata=_meta(
            "Batch Preference Passes",
            "On: the per-turn memory pass over a chat waits for 300 new messages instead "
            "of 30, and makes no model call over messages none of which you sent (only "
            "automation, cron or heartbeat runs, or another session's messages). The "
            "idle and session-end passes still read those messages, so what they hold is "
            "learned then; a chat over 5 MB gets that pass after a turn, before its oldest "
            "messages are archived. Off (default) runs the pass every 30 messages. "
            "Messaging-channel sessions wait for 300 messages and are never skipped.",
        ),
    )
    lesson_tier_policy: str = field(
        default="off",
        metadata=_meta(
            "Lesson Tier Policy",
            "Which tier a new lesson from consolidation gets. 'off' (default) keeps "
            "today's prompt and writes. 'shadow' writes every lesson as before, asks "
            "the model for your own words behind each 'always' lesson in one extra "
            "small call after the writes, and only counts, within fixed size caps, "
            "which new lessons the policy would store as on_topic findings, and how "
            "often you later teach one of them again. 'enforce' asks for those words "
            "in the consolidation prompt and stores a lesson as an on_topic finding "
            "unless they are in one of your messages and say what the rule says "
            "(with no embedding model, no lesson stays standing). "
            "Your own learn_add and dashboard writes, and stored lessons, are never "
            "changed.",
            enum=list(LESSON_TIER_POLICY_MODES),
        ),
    )
    lesson_fold: str = field(
        default="enforce",
        metadata=_meta(
            "Lesson Fold",
            "Whether the session-start rule block leaves out near-duplicate rules "
            "(same scope and tier, and the same text or stored vectors at cosine "
            "0.95 or more). 'enforce' (default) keeps the first copy of each rule "
            "(yours first, then newest) and says how many were folded; learn_list "
            "still shows all. 'off' keeps every copy. A stored 'shadow' reads as "
            "'enforce'. Rules you taught are never folded and no stored lesson is "
            "changed.",
            enum=list(LESSON_FOLD_MODES),
        ),
    )
    pinned_memory: str = field(
        default="enforce",
        metadata=_meta(
            "Pinned Memory",
            "Keeps the memories pinned to a chat in front of its agent for the "
            "whole chat; ask the agent in a chat to pin one. 'enforce' (default) "
            "keeps and sends them. 'off' sends and changes none; the pins "
            "already kept in each chat stay.",
            enum=list(PINNED_MEMORY_MODES),
        ),
    )
    lesson_topic_index: str = field(
        default="off",
        metadata=_meta(
            "Lesson Topic Index",
            "Whether the session-start rule block is followed by a short index of "
            "the rules its budget left out: one line per topic (its top words and "
            "rule count), at most 1,500 characters, and a hint to call memory_recall "
            "with a topic's words. 'off' (default) adds nothing. 'shadow' adds "
            "nothing either and records, in the local injection receipts, the index "
            "'enforce' would add. 'enforce' adds it. Topics come from stored vectors "
            "and categories; no model is called. The rule block itself is unchanged.",
            enum=list(LESSON_TOPIC_INDEX_MODES),
        ),
    )
    rule_authority_order: str = field(
        default="enforce",
        metadata=_meta(
            "Rule Authority Order",
            "How the session-start rule block orders its rules. 'enforce' (default) "
            "lists rules saved as yours (learn_add, dashboard, CLI) first, then rules "
            "inferred from sessions; inside each group the relevance order holds. "
            "'off' keeps the relevance order. 'newest_first' is 'enforce' with your "
            "5 most recently saved or changed standing rules at the head of the "
            "block, newest first; the other rules keep their order. "
            "A stored 'shadow' reads as 'enforce'. "
            "With memory.lesson_origin_gate at 'off', a learn_add an agent made "
            "on its own counts as yours. The rule "
            "budget is unchanged and no stored lesson is changed.",
            enum=list(RULE_AUTHORITY_ORDER_MODES),
        ),
    )
    member_lesson_dedup: str = field(
        default="enforce",
        metadata=_meta(
            "Private Lesson Dedup",
            "Whether a private memory store folds a consolidation lesson into a "
            "stored copy of the same rule (same scope and tier, the same text, or "
            "stored vectors at cosine 0.95 or more). 'enforce' (default) skips a "
            "textual copy and retires a new near-copy with a saved revision before a "
            "dashboard turn has been given it, when the stored rule it copies is "
            "yours or newer; a near-copy of an older inferred rule is kept. 'off' "
            "writes every lesson as before, and turning the flag off restores the "
            "rows it retired. A stored 'shadow' reads as 'enforce'. Lessons you "
            "taught are never folded.",
            enum=list(MEMBER_LESSON_DEDUP_MODES),
        ),
    )
    relevance_rule: str = field(
        default="enforce",
        metadata=_meta(
            "Relevance Rule",
            "Which word matches let past findings, task facts and the activity "
            "block (projects, history) into a new session. 'enforce' (default) "
            "counts only words of 3 or more letters or digits and two-character "
            "pairs of Chinese, Japanese or Korean text, and admits a task fact "
            "only with the evidence the private store already asks for. 'off' "
            "restores the old blocks, where any shared word counts, even one of 1 "
            "or 2 letters. A stored 'shadow' reads as 'enforce'. The rule block is "
            "unchanged and no stored row is changed.",
            enum=list(RELEVANCE_RULE_MODES),
        ),
    )
    dream: str = field(
        default="off",
        metadata=_meta(
            "Dreaming",
            "Whether an offline pass looks over stored lessons and facts for "
            "copies, near-copies, work status, old untagged rules and experiences "
            "no chat used for 30 days, while no chat turn is running. 'off' (default) schedules and reads nothing. 'propose' "
            "runs at most once a day per store, 200 rows and 10 minutes at a time, "
            "and writes an approval list (kirocrew memory dream list); nothing in "
            "it is applied, and lessons you taught are never proposed for change.",
            enum=list(DREAM_MODES),
        ),
    )
    consolidation_selection: str = field(
        default="newest",
        metadata=_meta(
            "Consolidation Row Selection",
            "Which stored facts consolidation shows the model when they are too many "
            "for its table. 'newest' (default) shows the most recently updated ones, as "
            "before. 'relevance' shows the facts that match the conversation, the "
            "newest, recent lessons and a slice that rotates through the rest, so old "
            "facts can be updated or retired too.",
            enum=list(CONSOLIDATION_SELECTION_MODES),
        ),
    )
    inject_memory: bool = field(
        default=True,
        metadata=_meta(
            "Inject Memory Context",
            "Inject the stored memory block (preferences, the memory activity "
            "index and recent-session snippets) into new-session context. "
            "On-demand memory_recall is unaffected.",
        ),
    )
    inject_lessons: bool = field(
        default=True,
        metadata=_meta(
            "Inject Lessons Context",
            "Inject the learned-corrections and user-profile blocks into " "new-session context.",
        ),
    )
    inject_lessons_per_turn: str = field(
        default="off",
        metadata=_meta(
            "Lessons Per Message",
            "On each message, a new session's first included, add up to three stored lessons "
            "that match it and have not been shown in the session yet. The session-start block "
            "holds only what fits its budget; this adds the rest as the topic "
            "reaches them. 'off' (default) adds nothing. 'shadow' adds nothing "
            "either and records, in the local injection receipts, which lessons "
            "'enforce' would add. 'enforce' adds them. A stored true reads as "
            "'enforce' and false as 'off'. Requires inject_lessons.",
            enum=list(INJECT_LESSONS_PER_TURN_MODES),
        ),
    )
    lesson_triggers: str = field(
        default="off",
        metadata=_meta(
            "Lesson Triggers",
            "Check a lesson that carries a trigger (a tool name and an argument "
            "pattern) at the tool call it is about. 'shadow' shows nothing and "
            "records each match for the shadow report. 'enforce' shows the lesson "
            "once per session at a matching call. 'off' (default) skips the check. "
            "A trigger never refuses or allows a call; a PreToolUse hook refuses one.",
            enum=list(LESSON_TRIGGERS_MODES),
        ),
    )
    inject_activity: bool = field(
        default=True,
        metadata=_meta(
            "Inject Memory Activity",
            "Inject the recent activity block (active projects, daily history (14 full "
            "days, then decayed summaries and counts to day 180), task facts and "
            "relevant past episodes) into new-session context as a "
            "budgeted background block. Off: only preferences and the activity index "
            "ship at session start and older material is read through memory_recall. "
            "Requires inject_memory.",
        ),
    )
    startup_recall_timeout_secs: float = field(
        default=1.0,
        metadata=_meta(
            "Session-Start Recall Wait (seconds)",
            "How long a new dashboard chat's first message waits for its own "
            "embedding, which the dashboard starts ahead of the session-start build, "
            "beside session startup when the chat has to start its session. The "
            "embedding ranks the memory activity and lessons the session starts with "
            "by meaning; past the wait they are ranked by keyword. 0 turns the early "
            "embedding off, and the build embeds the message itself, as on other "
            "surfaces. Clamped to [0, 10].",
        ),
    )
    migrated: bool = field(
        default=False,
        metadata=_meta("Migrated", "Whether memory has been migrated to vector store."),
    )
    provider: MemoryProviderConfig = field(
        default_factory=MemoryProviderConfig,
        metadata=_meta(
            "Memory Provider",
            "Which memory answers: Crew's own (default) or a provider an installed app "
            "serves. See memory.provider.mode.",
        ),
    )
    index: MemoryIndexConfig = field(
        default_factory=MemoryIndexConfig,
        metadata=_meta(
            "Memory Index",
            "Whether recall reads candidates from an index instead of every memory. "
            "See memory.index.mode.",
        ),
    )


#: Default artifact kinds eligible for Knowledge Library auto-ingest. These are
#: the substantial-document kinds whose content the KB file reader can extract
#: (routed through the same reader as folders/uploads): markdown/text/json read
#: as text, and html goes through HTML prose extraction. ``widget`` is excluded
#: -- widgets/dashboards are UI, not documents (and a remote widget round-trips
#: back to kind="widget" via the publish/clone unwrap, so this also skips cloned
#: widgets). ``svg`` is excluded because ``.svg`` is not in
#: ``FileReader.SUPPORTED``.
DEFAULT_AUTO_INGEST_ARTIFACT_KINDS = ["markdown", "text", "html", "json"]


def memory_writes_off_key(memory: object) -> str | None:
    """The config key that stops automatic memory writes, or None when writes run.

    ``memory.persistence_enabled`` stops writes and injection together;
    ``memory.writes_enabled`` stops writes alone. Every automatic writer gates on
    this one answer, so the two switches cover the same writers. Read with
    ``getattr`` so a partial config stand-in that predates a key counts it as on.
    """
    if not getattr(memory, "persistence_enabled", True):
        return "memory.persistence_enabled"
    if not getattr(memory, "writes_enabled", True):
        return "memory.writes_enabled"
    return None


def kind_routing_mode_from(raw: object) -> str:
    """A stored ``memory.kind_routing``, or the field default for anything unknown.

    ``shadow`` is not one of :data:`KIND_ROUTING_MODES`, so a stored one reads as
    the default rather than turning the stage off.
    """
    if isinstance(raw, str) and raw in KIND_ROUTING_MODES:
        return raw
    return str(field_default(MemoryConfig, "kind_routing"))


def pref_kind_routing_mode_from(raw: object) -> str:
    """A stored ``memory.pref_kind_routing``, or the field default for anything unknown."""
    if isinstance(raw, str) and raw in PREF_KIND_ROUTING_MODES:
        return raw
    return str(field_default(MemoryConfig, "pref_kind_routing"))


def extraction_instructions_from(raw: object) -> str:
    """A stored ``memory.extraction_instructions`` ready for the prompt, or ``""``.

    Anything that is not text reads as empty, so a wrong-typed key behaves like an
    absent one. A Unicode space, line or paragraph separator (category ``Zs``, ``Zl``
    or ``Zp``, such as a no-break space, the ideographic space a Japanese IME types or
    U+2028) parts two words, so it is kept as a plain space or newline. Every other
    character ``str.isprintable()`` refuses is dropped except newline and tab: control
    characters (U+000B, U+000C and U+0085 among them, though they end a line), format
    characters and the rest (:func:`_instruction_char`). The text is trimmed and cut
    to :data:`EXTRACTION_INSTRUCTIONS_MAX_CHARS`.
    """
    if not isinstance(raw, str):
        return ""
    text = "".join(_instruction_char(c) for c in raw)
    return text.strip()[:EXTRACTION_INSTRUCTIONS_MAX_CHARS].strip()


def _instruction_char(c: str) -> str:
    """What *c* adds to the instructions: itself, a plain space or newline, or nothing."""
    if c in "\n\t" or c.isprintable():
        return c
    category = _unicodedata.category(c)
    if category == "Zs":
        return " "
    if category in ("Zl", "Zp"):
        return "\n"
    return ""


def lesson_origin_gate_mode_from(raw: object) -> str:
    """A stored ``memory.lesson_origin_gate``, or the field default for anything unknown.

    ``shadow`` is not one of its modes, so a stored one reads as the default.
    """
    if isinstance(raw, str) and raw in LESSON_ORIGIN_GATE_MODES:
        return raw
    return str(field_default(MemoryConfig, "lesson_origin_gate"))


def fact_origin_gate_mode_from(raw: object) -> str:
    """A stored ``memory.fact_origin_gate``, or the field default for anything unknown.

    ``shadow`` is not one of its modes, so a stored one reads as the default.
    """
    if isinstance(raw, str) and raw in FACT_ORIGIN_GATE_MODES:
        return raw
    return str(field_default(MemoryConfig, "fact_origin_gate"))


def lesson_tier_policy_mode_from(raw: object) -> str:
    """A stored ``memory.lesson_tier_policy``, or the field default for anything unknown."""
    if isinstance(raw, str) and raw in LESSON_TIER_POLICY_MODES:
        return raw
    return str(field_default(MemoryConfig, "lesson_tier_policy"))


def lesson_fold_mode_from(raw: object) -> str:
    """A stored ``memory.lesson_fold``, or the field default for anything unknown.

    ``shadow`` is not one of its modes, so a stored one reads as the default.
    """
    if isinstance(raw, str) and raw in LESSON_FOLD_MODES:
        return raw
    return str(field_default(MemoryConfig, "lesson_fold"))


def pinned_memory_mode_from(raw: object) -> str:
    """A stored ``memory.pinned_memory``, or the field default for anything unknown."""
    if isinstance(raw, str) and raw in PINNED_MEMORY_MODES:
        return raw
    return str(field_default(MemoryConfig, "pinned_memory"))


def lesson_topic_index_mode_from(raw: object) -> str:
    """A stored ``memory.lesson_topic_index``, or the field default for anything unknown."""
    if isinstance(raw, str) and raw in LESSON_TOPIC_INDEX_MODES:
        return raw
    return str(field_default(MemoryConfig, "lesson_topic_index"))


def rule_authority_order_mode_from(raw: object) -> str:
    """A stored ``memory.rule_authority_order``, or the field default for anything unknown.

    ``shadow`` is not one of its modes, so a stored one reads as the default.
    """
    if isinstance(raw, str) and raw in RULE_AUTHORITY_ORDER_MODES:
        return raw
    return str(field_default(MemoryConfig, "rule_authority_order"))


def member_lesson_dedup_mode_from(raw: object) -> str:
    """A stored ``memory.member_lesson_dedup``, or the field default for anything unknown.

    ``shadow`` is not one of its modes, so a stored one reads as the default.
    """
    if isinstance(raw, str) and raw in MEMBER_LESSON_DEDUP_MODES:
        return raw
    return str(field_default(MemoryConfig, "member_lesson_dedup"))


def relevance_rule_mode_from(raw: object) -> str:
    """A stored ``memory.relevance_rule``, or the field default for anything unknown.

    ``shadow`` is not one of its modes, so a stored one reads as the default.
    """
    if isinstance(raw, str) and raw in RELEVANCE_RULE_MODES:
        return raw
    return str(field_default(MemoryConfig, "relevance_rule"))


def inject_lessons_per_turn_mode_from(raw: object) -> str:
    """A stored ``memory.inject_lessons_per_turn``, or the field default for anything unknown.

    The setting was a boolean before it had a shadow mode, so a stored ``true``
    reads as ``enforce`` and ``false`` as ``off``.
    """
    if raw is True:
        return "enforce"
    if raw is False:
        return "off"
    if isinstance(raw, str) and raw in INJECT_LESSONS_PER_TURN_MODES:
        return raw
    return str(field_default(MemoryConfig, "inject_lessons_per_turn"))


def lesson_triggers_mode_from(raw: object) -> str:
    """A stored ``memory.lesson_triggers``, or the field default for anything unknown."""
    if isinstance(raw, str) and raw in LESSON_TRIGGERS_MODES:
        return raw
    return str(field_default(MemoryConfig, "lesson_triggers"))


def dream_mode_from(raw: object) -> str:
    """A stored ``memory.dream``, or the field default for anything unknown."""
    if isinstance(raw, str) and raw in DREAM_MODES:
        return raw
    return str(field_default(MemoryConfig, "dream"))


def consolidation_selection_mode_from(raw: object) -> str:
    """A stored ``memory.consolidation_selection``, or the field default for anything unknown."""
    if isinstance(raw, str) and raw in CONSOLIDATION_SELECTION_MODES:
        return raw
    return str(field_default(MemoryConfig, "consolidation_selection"))


def lesson_extraction_enabled(memory: object) -> bool:
    """Whether automatic lesson extraction may save lessons.

    False when ``memory.lesson_extraction_enabled`` is off, or when automatic
    writes are off as a whole.
    """
    return memory_writes_off_key(memory) is None and bool(
        getattr(memory, "lesson_extraction_enabled", True)
    )


def _coerce_embedding_provider(raw: str) -> str:
    """Normalize legacy or unknown embedding_provider values.

    Embeddings are always-on: a value in :data:`EMBEDDING_PROVIDERS` is kept and
    every other one coerces to the field's default, ``"llama_cpp"``. Old configs may
    carry ``"ollama"`` (a different, retired runtime) or ``"none"`` (the disabled
    setting); both are transparently upgraded, never mapped to ``"ollama_http"``,
    because that would send an existing install's text to a server it may not
    run. Unknown values also coerce so a config file from a newer/older
    version never crashes.
    """
    if raw in EMBEDDING_PROVIDERS:
        return raw
    return field_default(MemoryConfig, "embedding_provider")


@dataclass
class KnowledgeConfig:
    """Knowledge Library ingestion settings.

    Embedding/retrieval settings live under :class:`MemoryConfig` (shared with
    the memory subsystem via ``create_embedder_from_config``); this section
    holds Knowledge-Library-specific ingestion toggles.
    """

    auto_ingest_artifacts: bool = field(
        default=False,
        metadata=_meta(
            "Auto-Ingest Artifacts",
            "Automatically ingest content-bearing local artifacts (markdown/text "
            "documents you save and iterate) into the Knowledge Library so they "
            "become searchable, keep them in sync as the artifact changes, and "
            "remove them from the Library when the artifact is deleted. They "
            "appear as a single aggregate 'Artifacts' source. Off by default: "
            "every ingested chunk costs an LLM extraction call, so a library "
            "grows and spends only once you ask for it.",
        ),
    )
    auto_ingest_artifact_kinds: list[str] = field(
        default_factory=lambda: list(DEFAULT_AUTO_INGEST_ARTIFACT_KINDS),
        metadata=_meta(
            "Auto-Ingest Artifact Kinds",
            "Artifact kinds eligible for auto-ingest. Defaults to substantial "
            "document kinds (markdown, text, html, json); widget is excluded "
            "(UI/dashboards, not documents) and svg has no reader support.",
        ),
    )
    max_ingest_file_mb: float = field(
        default=100.0,
        metadata=_meta(
            "Max Ingest File Size (MB)",
            "Per-file size cap for Knowledge Library ingestion. Oversized files "
            "are skipped with a WARNING naming the file instead of being chunked "
            "-- chunking a very large file (e.g. a tens-of-MB CSV->MD conversion) "
            "is CPU-bound and previously hung gateway startup. Set 0 to disable "
            "the cap.",
        ),
    )
    embed_timeout_secs: float = field(
        default=10.0,
        metadata=_meta(
            "Embed Timeout (seconds)",
            "Retained for config compatibility; it bounds no call. The "
            "Knowledge-Library embedder runs in-process (llama.cpp), so there is "
            "no per-request timeout for this value to apply to.",
        ),
    )
    embed_content_budget: int = field(
        default=0,
        metadata=_meta(
            "Embed Content Budget (chars)",
            "Safety bound (chars) on chunk content folded into an item embedding. "
            "0 or unset keeps the built-in default (a generous backstop for "
            "pathological un-chunked input); raise/lower only to tune truncation.",
        ),
    )
    pool_idle_ttl_secs: int = field(
        default=300,
        metadata=_meta(
            "Pool Idle TTL (secs)",
            "Seconds the document-extraction worker pool may sit fully idle "
            "before it is scaled to zero (all workers shut down, freeing ~1GB "
            "of held process trees); the next ingest respawns them lazily. "
            "0 keeps the workers warm indefinitely.",
        ),
    )
    auto_add_documents: bool = field(
        default=False,
        metadata=_meta(
            "Auto-Add Documents",
            "Let the agent add documents it comes across during normal work to the "
            "Global library, so every chat can search them later. The agent reads the "
            "document with its own tools, under your approval, and hands over the "
            "text -- Kiro Crew fetches nothing itself, so the doc-ingest host "
            "allowlist below does not apply. Added documents appear in a single "
            "aggregate 'Auto-added' source you can remove in one click. Off by "
            "default: the Global library should only hold what you asked it to hold. "
            "This does not cover a bot's own library, which other bots' searches leave "
            "out: a bot can add documents there even when this is off. "
            "Renamed from auto_ingest_doc_links, which is still accepted.",
        ),
    )
    folder_ingest_chunk_budget: int = field(
        default=300,
        metadata=_meta(
            "Folder Ingest Chunk Budget",
            "Chunks a folder you add by hand may ingest per watcher sweep. Adding "
            "a source-code repository discovers thousands of files, and each "
            "chunk costs an LLM extraction call on a pool of billed sessions, so "
            "an unpaced first scan can spend a large amount unattended. Nothing "
            "is skipped: newest files land first and the rest continue on later "
            "sweeps. Higher than the auto-ingest budget because you asked for the "
            "folder explicitly. 0 removes the bound; a per-source chunk_budget "
            "property overrides it for one folder.",
        ),
    )
    dedup_every_n_sweeps: int = field(
        default=12,
        metadata=_meta(
            "De-duplicate Every N Sweeps",
            "Run a full duplicate-collapsing pass every Nth watcher sweep. The "
            "per-write gate refuses a byte-identical document, but only a full "
            "pass catches a near-duplicate (the same document edited slightly "
            "between two sources) or duplicates that already existed. At the "
            "default 300s sweep interval, 12 is roughly hourly. 0 disables it.",
        ),
    )
    doc_ingest_hosts: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Doc-Ingest Host Allowlist",
            "Exact hostnames whose pages Kiro Crew ITSELF may fetch and ingest: "
            "a web-page source added under Knowledge -> Add Source. https only, "
            "port 443, no subdomain matching; the host must resolve to public "
            "addresses and a redirect may not leave it. "
            "Empty = fetch nothing (SSRF-safe deny-by-default). This governs only "
            "that server-fetch path -- it does NOT gate 'Auto-Add Documents' "
            "above, where the agent has already fetched the content under its own "
            "approval and Kiro Crew fetches nothing. Applying it there would make "
            "the feature ingest nothing on a default config while its toggle "
            "reads on.",
        ),
    )
    sweep_chunk_budget: int = field(
        default=500,
        metadata=_meta(
            "Global Sweep Chunk Budget",
            "Maximum chunks ingested across ALL sources in a single watcher "
            "sweep. Each chunk costs one LLM extraction call, so this is the "
            "primary global cost control. Once reached, remaining sources are "
            "deferred to the next sweep. "
            "0 removes the bound.",
        ),
    )
    import_chunk_budget: int = field(
        default=0,
        metadata=_meta(
            "Explicit Import Chunk Budget",
            "Maximum chunks ingested through the EXPLICIT one-shot import paths "
            "(a single-file add, an agent-driven add, a direct text ingest, and "
            "remote sync) within a rolling ~60s window -- the cross-file cost "
            "ceiling those paths lack, since they are many independent calls "
            "with no scan boundary the way a watcher sweep has. Each chunk costs "
            "an LLM extraction call. When the window is exhausted the next import "
            "is REFUSED with a reason rather than silently truncated, so a "
            "deliberate import never loses part of a file. A single file stays "
            "bounded by the 50-chunk per-file cap independently. 0 (the default) "
            "removes the bound -- opt in by setting it (e.g. 500, matching "
            "sweep_chunk_budget) so this changes nothing until you choose it. "
            "LIMITATION if you enable it: reservation is worst-case -- each "
            "in-flight import books the 50-chunk per-file maximum up front and "
            "reconciles to the real count only when it finishes, so several "
            "concurrent imports throttle below the nominal number you set here "
            "until that accounting is refined. Set it with that headroom in "
            "mind.",
        ),
    )
    embed_rate_limit: int = field(
        default=120,
        metadata=_meta(
            "Embedding Rate Limit (items/min)",
            "Maximum embedding generations per minute across all sources. "
            "Back-pressures the ingestion pipeline when a large backlog builds "
            "up, preventing memory/CPU saturation from parallel embed batches. "
            "0 removes the bound.",
        ),
    )
    extraction_backend: str = field(
        default="",
        metadata=_meta(
            "Extraction Harness",
            "Agent harness the document-extraction LLM pool runs on, in "
            "agent.acp_backend's vocabulary (Kiro CLI is 'kiro'). Empty is "
            "Default: the pool reads agent.acp_backend, except that a stored 'kiro' "
            "runs Kiro CLI here even where chats run it on KAS. A pick moves only "
            "this pool, never chats, background turns or Research Lab, and one "
            "that cannot run a tool-less worker falls back as agent.acp_backend "
            "does. With a pick, an empty extraction_model runs that harness's own "
            "default model. A change applies at the next idle boundary.",
        ),
    )
    extraction_model: str = field(
        default="",
        metadata=_meta(
            "Extraction Model",
            "LLM model used for document extraction and summarization. Empty "
            "uses the default model (agent.model; with extraction_backend set, that "
            "harness's own default). Set to a specific model id "
            "(e.g. 'claude-haiku-4.5') to use a cheaper model for extraction "
            "without changing your chat default.",
        ),
    )
    extraction_pool_size: int = field(
        default=3,
        metadata=_meta(
            "Extraction Pool Size",
            "Number of concurrent LLM workers for document extraction. More "
            "workers = faster ingestion but higher peak cost. Each worker holds "
            "a long-lived session. A change applies at the next idle boundary: "
            "the pool keeps its current width until it scales to zero, so an "
            "ingest already running is never resized under it.",
        ),
    )
    extraction_effort: str = field(
        default="",
        metadata=_meta(
            "Extraction Effort",
            "Reasoning effort for the document-extraction LLM pool. Empty "
            "runs the default high. Only applies on reasoning-capable models. "
            "A change applies at the pool's next idle boundary.",
            enum=["", *EFFORT_LEVELS],
        ),
    )


def _read_auto_add_documents(knowledge_data: dict) -> bool:
    """Read the auto-add-documents toggle, honouring the older spelling.

    Accepts the older ``auto_ingest_doc_links`` spelling so an existing config's
    value carries over instead of silently reverting to the default on upgrade.
    Canonical spelling is ``auto_add_documents``, which is what ``save()`` writes,
    so a save/load round-trip settles on it.

    Absent both keys it reads the field's default, OFF: auto-ingest is opt-in, so a
    config that never mentioned it must not start adding documents.
    """
    for key in ("auto_add_documents", "auto_ingest_doc_links"):
        if key in knowledge_data:
            return bool(knowledge_data.get(key))
    return field_default(KnowledgeConfig, "auto_add_documents")


@dataclass
class MemoryStoreConfig:
    owner_member_id: str = field(
        default="",
        metadata=_meta("Owner Member ID", "Immutable member identity stored in this database."),
    )
    owner_member: str = field(
        default="",
        metadata=_meta("Owner Member", "Display label of the Bot owning this memory store."),
    )
    former_owner: str = field(
        default="",
        metadata=_meta(
            "Former Owner",
            "The name the deleted bot that left this kept member store showed; display only.",
        ),
    )
    memory_version: int = field(
        default=1,
        metadata=_meta("Memory Version", "1 for existing memory; 2 for member memory."),
    )
    description: str = field(
        default="",
        metadata=_meta("Description", "Human-readable purpose of this memory store."),
    )
    embedding_provider: str = field(
        default="",
        metadata=_meta(
            "Embedding Provider",
            "Override embedding backend for this store. Empty inherits from top-level memory "
            "(embeddings are always-on; per-store disable is not supported).",
            enum=["", "llama_cpp"],
        ),
    )
    provider_mode: str = field(
        default="inherit",
        metadata=_meta(
            "Memory Provider Mode",
            "'inherit' follows memory.provider; 'builtin' keeps this store on Crew's "
            "own memory whatever memory.provider says.",
            enum=list(STORE_PROVIDER_MODES),
        ),
    )


@dataclass
class SkillsConfig:
    max_triggered: int = field(
        default=0,
        metadata=_meta(
            "Max Triggered",
            "Maximum number of skills a single message may flag as relevant (≥0). "
            "Each match injects that skill's full content, unless the skill sets "
            "inject_on_trigger: false (pointer-only; requires max_triggered > 0 to "
            "have any effect). Defaults to 0 (disabled): the agent discovers skills "
            "from a short name/purpose index and skill_search using short keywords. "
            "Search loads confined project bodies safely; $skillname loads a named skill. "
            "Set to a positive integer to re-enable "
            "per-turn word-overlap trigger matching.",
        ),
    )
    # ── Skill index mode ──
    lazy_load: bool = field(
        default=True,
        metadata=_meta(
            "Lazy Skill Injection",
            "When true (the default), show a bounded usage-ranked index of on-demand "
            "skills, each with its path, plus a line naming the families the index "
            "leaves out. Set to false for the shorter entry that names eight skills "
            "and points at skill_search for the rest. Both order their rows the same "
            "way: the user's own skills (user-created, extra_paths, trusted project, "
            "mapped) take up to six of the first eight places, the rest of those "
            "eight go to the highest-ranked remaining skills of either kind, so a "
            "shipped skill with real usage keeps its name. Both modes use the "
            "same Crew background budget, independent of model window size, and neither "
            "applies to an agent with its own skill:// mapping, which gets a bounded "
            "directory of mapped skills with complete search, paginated listing and exact "
            "reads on demand. Required pinned instructions share an explicit startup "
            "capacity; explicit loading and trigger gates are preserved.",
        ),
    )
    # ── Skill allowances (0 = the built-in default) ──
    index_budget_chars: int = field(
        default=0,
        metadata=_meta(
            "Skill Index Budget",
            "Characters the startup skill index may use to name on-demand skills with "
            "their descriptions. 0 (the default) keeps the built-in 24,750. A larger "
            "value lists more skills at session start, up to a ceiling of 5% of the "
            "model window (200,000 characters on a 1M window), never below 24,750. "
            "The security policy's skill_budgets.index_budget_chars wins over this.",
        ),
    )
    project_always_budget_chars: int = field(
        default=0,
        metadata=_meta(
            "Project Always-On Skill Budget",
            "Characters a trusted project's always: true skill bodies share at session "
            "start. 0 (the default) keeps the built-in 24,750; a body that does not "
            "fit is left out and named with a pointer. Each body is still read up to "
            "24,750 bytes, so a larger one is left out at any value. Clamped like "
            "index_budget_chars. The security policy's "
            "skill_budgets.project_always_budget_chars wins over this.",
        ),
    )
    # ── Auto skill creation ──
    # All fields default to OFF so upgrades are zero-impact. Enable via
    # ``kirocrew config set skills.auto_create_from_sessions true`` or the
    # dashboard Settings → Skills toggle.
    auto_create_from_sessions: bool = field(
        default=False,
        metadata=_meta(
            "Auto-Create Skills",
            "When true, analyze each session after completion and synthesize a reusable "
            "SKILL.md when the session demonstrates a recurring procedure — one a future "
            "session, working on a different target, would run again. Candidates are staged "
            "for review (see approval_required) rather than going live, and live under "
            "skills/auto/ so they never collide with hand-authored skills. Disabled by "
            "default; enable in Settings → Skills.",
        ),
    )
    auto_refine_on_deviation: bool = field(
        default=False,
        metadata=_meta(
            "Auto-Refine Skills",
            "When true, update an existing auto-created skill if the agent succeeds "
            "via a different tool sequence than documented. Requires "
            "auto_create_from_sessions. Disabled by default.",
        ),
    )
    auto_min_tool_calls: int = field(
        default=5,
        metadata=_meta(
            "Auto Min Tool Calls",
            "Minimum tool calls in a session for it to qualify for skill extraction "
            "(≥2). Lower values produce more skills but reduce quality.",
        ),
    )
    auto_similarity_threshold: float = field(
        default=0.85,
        metadata=_meta(
            "Auto Similarity Threshold",
            "Skip creation when an existing skill's description has keyword overlap "
            "≥ this fraction with the synthesized description (0.0-1.0). Prevents "
            "near-duplicate skills. Used as the lexical fallback when the dedupe "
            "judge is unavailable, and as a safety net after the judge returns a "
            "NEW verdict.",
            min=0.0,
            max=1.0,
        ),
    )
    # ── Staged approval + lifecycle (v2) ──
    approval_required: bool = field(
        default=True,
        metadata=_meta(
            "Skill Approval Required",
            "When true, auto-generated skill candidates land in a pending queue for "
            "human review instead of going live. New prose-only skills may auto-publish "
            "when this is false; skills that bundle scripts, and any update to an "
            "existing skill, ALWAYS require approval regardless of this flag. The "
            "exception is auto_refine_on_deviation (off by default): when on, it "
            "rewrites a live auto-generated skill in place without review.",
        ),
    )
    max_auto_skills: int = field(
        default=100,
        metadata=_meta(
            "Max Auto Skills",
            "Hard cap (backstop) on the number of live auto-generated skills. When "
            "exceeded, the least-valuable (by recency + frequency) are archived — "
            "never hard-deleted — down to the cap (≥1).",
        ),
    )
    stale_after_days: int = field(
        default=30,
        metadata=_meta(
            "Skill Stale After (days)",
            "An auto-skill with no recorded use for this many days is marked stale "
            "(≥1). Never-used skills younger than this window are exempt (grace floor).",
        ),
    )
    archive_after_days: int = field(
        default=90,
        metadata=_meta(
            "Skill Archive After (days)",
            "An auto-skill inactive for this many days is archived (recoverable, "
            "never deleted). Must be ≥ stale_after_days.",
        ),
    )
    pending_ttl_days: int = field(
        default=30,
        metadata=_meta(
            "Pending Skill TTL (days)",
            "Unapproved skill candidates older than this are auto-cleaned from the "
            "pending queue (≥1).",
        ),
    )
    generate_scripts: bool = field(
        default=True,
        metadata=_meta(
            "Generate Skill Scripts",
            "When true, deterministic procedures may generate a validated Python "
            "helper script alongside the SKILL.md. Script-bearing skills always "
            "require approval.",
        ),
    )
    judge_model: str = field(
        default="auto",
        metadata=_meta(
            "Skill Judge Model",
            "Model used for the dedupe judge and the advisory pending review. "
            'Defaults to "auto" to inherit the account\'s governed model; the '
            "value only gates whether the judge runs (any truthy value enables "
            "it) — the judge turn itself runs on the shared background session.",
        ),
    )
    extra_paths: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Extra Skill Paths",
            "Additional directories to scan for skills. Supports ~ expansion. "
            "Skills from extra_paths are read-only (trigger matching + loading). "
            "Local skills (~/.kiro/crew/skills/ by default) take precedence on a duplicate name. "
            "A skill folder linked into the skills directory from an outside "
            "location is not followed through the link; to load it, add the "
            "target's parent directory here. Otherwise it is skipped and a "
            "warning naming the target is logged.",
        ),
    )
    project_skills_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Project Skills",
            "Whether a chat session may load skills from its own project's "
            "<project>/.kiro/skills directory. Enabled by default, but a project's "
            "skills are still only loaded after the operator grants that specific "
            "directory trust, because a SKILL.md enters the agent's context and can "
            "instruct it to run anything. Set false to make project skills "
            "impossible regardless of any grant already recorded.",
        ),
    )

    def __post_init__(self) -> None:
        if self.max_triggered < 0:
            _warn_once_per_read("max_triggered %d < 0, using 0", self.max_triggered)
            object.__setattr__(self, "max_triggered", 0)
        if self.auto_min_tool_calls < 2:
            _warn_once_per_read("auto_min_tool_calls %d < 2, using 2", self.auto_min_tool_calls)
            object.__setattr__(self, "auto_min_tool_calls", 2)
        if not 0.0 <= self.auto_similarity_threshold <= 1.0:
            threshold = field_default(SkillsConfig, "auto_similarity_threshold")
            _warn_once_per_read(
                "auto_similarity_threshold %.2f out of range [0.0, 1.0], using %.2f",
                self.auto_similarity_threshold,
                threshold,
            )
            object.__setattr__(self, "auto_similarity_threshold", threshold)
        if self.auto_refine_on_deviation and not self.auto_create_from_sessions:
            _warn_once_per_read(
                "auto_refine_on_deviation requires auto_create_from_sessions; "
                "disabling auto_refine_on_deviation"
            )
            object.__setattr__(self, "auto_refine_on_deviation", False)
        if self.max_auto_skills < 1:
            _warn_once_per_read("max_auto_skills %d < 1, using 1", self.max_auto_skills)
            object.__setattr__(self, "max_auto_skills", 1)
        if self.stale_after_days < 1:
            _warn_once_per_read("stale_after_days %d < 1, using 1", self.stale_after_days)
            object.__setattr__(self, "stale_after_days", 1)
        if self.archive_after_days < self.stale_after_days:
            _warn_once_per_read(
                "archive_after_days %d < stale_after_days %d, using stale_after_days",
                self.archive_after_days,
                self.stale_after_days,
            )
            object.__setattr__(self, "archive_after_days", self.stale_after_days)
        if self.pending_ttl_days < 1:
            _warn_once_per_read("pending_ttl_days %d < 1, using 1", self.pending_ttl_days)
            object.__setattr__(self, "pending_ttl_days", 1)


@dataclass
class SessionSummaryConfig:
    """Intent-level session summaries shown in the chat right panel.

    Summarizing spends tokens on a turn the user did not ask to pay for, so every
    field defaults to off/conservative and the feature is inert until ``enabled``.
    """

    enabled: bool = field(
        default=False,
        metadata=_meta(
            "Session Summaries",
            "When true, summarize each session by intent after a turn completes so "
            "the chat right panel can show what the session is about, what has "
            "happened, and what to do next. Costs tokens on turns that change the "
            "session; an unchanged session is served from cache for free. Disabled "
            "by default; enable in Settings.",
        ),
    )
    min_user_turns: int = field(
        default=2,
        metadata=_meta(
            "Minimum User Turns",
            "Skip summarization until the session has at least this many user "
            "messages (>=1). A one-exchange session has no intent structure worth "
            "extracting, and the session title already covers it.",
        ),
    )
    regenerate_after_turns: int = field(
        default=1,
        metadata=_meta(
            "Regenerate Every N Turns",
            "How many completed turns must pass before the summary is rebuilt "
            "(>=1). 1 keeps the panel current at the cost of one pass per turn; "
            "raise it to trade freshness for tokens. A cached summary whose "
            "session has not changed is never rebuilt regardless of this value.",
        ),
    )
    max_intents: int = field(
        default=50,
        metadata=_meta(
            "Maximum Intents",
            "Safety ceiling on intents stored per session (>=1). Trimming runs "
            "before the summary is saved, so whatever exceeds this is dropped "
            "from the record rather than hidden -- the panel itself withholds "
            "nothing, rendering every intent it receives and collapsing all but "
            "the most recently touched one. The ceiling therefore sits high "
            "enough that reaching it is unusual rather than routine.",
        ),
    )
    max_constraints: int = field(
        default=50,
        metadata=_meta(
            "Maximum Project Notes",
            "Safety ceiling on session-level operational notes -- the recurring facts "
            "about how this project is run (>=0). Whatever exceeds this is dropped "
            "from the record rather than hidden: how many are worth writing at all "
            "is governed by the generation prompt, and the panel bounds the expanded "
            "list's height rather than its length. Durable cross-session preferences "
            "belong in lessons rather than here.",
        ),
    )
    assistant_excerpt_chars: int = field(
        default=400,
        metadata=_meta(
            "Assistant Excerpt Size",
            "Characters kept from each end of an assistant message when building "
            "the summarization input (>=80). Each user message is capped at its "
            "first 4,000 characters, and kept whole up to that cap unless the whole "
            "input exceeds the fixed 40,000-character summary input limit -- user "
            "messages carry intent and are small -- while assistant output is "
            "excerpted because it holds the progress detail but dominates the "
            "transcript. Past that limit, middle turns are dropped and any turn is "
            "cut to about 5,000 characters per end, so larger values stop helping.",
        ),
    )

    def __post_init__(self) -> None:
        if self.min_user_turns < 1:
            _warn_once_per_read("min_user_turns %d < 1, using 1", self.min_user_turns)
            object.__setattr__(self, "min_user_turns", 1)
        if self.regenerate_after_turns < 1:
            _warn_once_per_read(
                "regenerate_after_turns %d < 1, using 1", self.regenerate_after_turns
            )
            object.__setattr__(self, "regenerate_after_turns", 1)
        if self.max_intents < 1:
            _warn_once_per_read("max_intents %d < 1, using 1", self.max_intents)
            object.__setattr__(self, "max_intents", 1)
        if self.max_constraints < 0:
            _warn_once_per_read("max_constraints %d < 0, using 0", self.max_constraints)
            object.__setattr__(self, "max_constraints", 0)
        if self.assistant_excerpt_chars < 80:
            _warn_once_per_read(
                "assistant_excerpt_chars %d < 80, using 80",
                self.assistant_excerpt_chars,
            )
            object.__setattr__(self, "assistant_excerpt_chars", 80)


def resolve_memory_store_config(
    top_level_memory: dict,
    store_overrides: dict,
) -> dict:
    """Deep-merge store overrides onto top-level memory defaults.

    Merge happens at the raw dict level BEFORE dataclass construction.
    A store that only sets embedding_provider inherits all other memory
    settings from the top-level config, not from MemoryConfig defaults.
    """
    merged = dict(top_level_memory)
    for key, value in store_overrides.items():
        if key == "description":
            continue  # description is store-only metadata, not a memory setting
        if value != "" and value is not None:
            merged[key] = value
    return merged
