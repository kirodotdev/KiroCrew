"""Unified LLM worker pool for Knowledge Library.

Provider-agnostic bounded pool of long-lived workers (CC or ACP).
Knowledge extraction and URL fetch use separate instances of this pool so their
workload policies and session state remain isolated.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
from abc import ABC, abstractmethod
from typing import Any, Callable, NoReturn, Optional

from kiro_crew import platform_compat
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_KIRO,
    POLICY_ID_BY_BACKEND,
    Routing,
    backend_from_stored,
    effort_config_option_id,
    effort_config_option_value,
    resolve_selected_backend,
    routing_for,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.agent_sdk.provider_identity import is_claude_code
from kiro_crew.agent_sdk.tool_gate import harness_sandbox_mode
from kiro_crew.agent_spec_injections import WRITE_BACK_CAUSE
from kiro_crew.config import live
from kiro_crew.config.fields import _safe_nonnegative_int
from kiro_crew.config.loader import read_merged_config_files
from kiro_crew.config.paths import config_dir
from kiro_crew.config.section_builders import coerce_extraction_pool_size
from kiro_crew.effort import (
    EFFORT_LEVELS,
    is_valid_effort,
)
from kiro_crew.json_line import parse_json_object_line
from kiro_crew.knowledge import extraction_backend as _extraction_pick
from kiro_crew.knowledge import llm_pool_reset as _worker_reset
from kiro_crew.sandbox import (
    cgroup_scope_argv,
    create_subprocess_limited,
    scrub_agent_subprocess_env,
    wrap_argv,
    wrap_argv_async,
)
from kiro_crew.unscoped_agents import remember_unscoped_agent

try:
    from kiro_crew.acp.client import AcpClient
except ImportError:
    AcpClient = None  # type: ignore[assignment,misc]

# Sweep-protection shield for AcpClient-backed workers. These are direct,
# long-lived AcpClient sessions (not SessionMap sessions / warm-pool providers),
# so the gateway's periodic orphan sweep can't see them via _collect_active_pids
# and would SIGKILL a *busy* worker mid-task as a false orphan ("ACP process
# exited (code=1)"). Registering the live PID here prevents that. Applied inline
# because this pool does NOT ride the shared kiro_crew.acp.worker_pool engine
# (which shields its workers by construction). Imported defensively so llm_pool
# stays importable standalone / in hermetic tests.
try:
    from kiro_crew.session_pid import register_protected_pid, unregister_protected_pid
except Exception:  # pragma: no cover - standalone / test fallback

    def register_protected_pid(pid: int) -> None:  # type: ignore[misc]
        return None

    def unregister_protected_pid(pid: int) -> None:  # type: ignore[misc]
        return None


logger = logging.getLogger(__name__)

# Backends ``_get_acp_backend`` already warned about; workers respawn often, so
# the fallback is logged once per backend per process.
_WARNED_UNSAFE_BACKENDS: set = set()

# Fire-and-forget tasks this module starts. The event loop keeps only a weak
# reference to a task, so one nothing else holds can be garbage-collected
# mid-run; each is held here until it finishes.
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()

DEFAULT_POOL_SIZE = 3
DEFAULT_TIMEOUT = 60.0
FETCH_TIMEOUT = 120.0
AGENT_NAME = "kirocrew-knowledge"
# Knowledge extraction is deliberately high-effort by default. URL fetching uses
# a separate pool and passes no explicit effort, so it retains provider default.
DEFAULT_EXTRACTION_EFFORT = "high"

# Seconds the pool may sit FULLY idle (no worker checked out) before it is
# scaled to zero — all workers shut down, freeing ~1GB of held process trees.
# Workers respawn lazily on the next acquire(). 0 keeps them warm indefinitely
# (the always-on behaviour).
DEFAULT_IDLE_TTL_SECS = 300.0

# Conversation-recycle thresholds for a checked-out worker.
#
# Pool workers are long-lived sessions, but every prompt they serve is
# self-contained: ``extractor.EXTRACTION_PROMPT`` inlines the whole chunk between
# per-call nonce markers, so no call depends on anything an earlier call said. The accumulating transcript is
# therefore pure cost — and once it reaches the backend's own ceiling the backend
# auto-compacts, which is a BILLED summarization turn over the entire transcript,
# repeated every few minutes for the rest of a large ingestion.
#
# Recycling the conversation first makes that never happen. The percentage is the
# real signal; the call count is the fallback for backends that report no context
# telemetry at all (a 0% reading is indistinguishable from an empty transcript).
WORKER_RECYCLE_PCT = 50.0
WORKER_RECYCLE_CALLS = 20


# Sandbox modes accepted by ``kiro_crew.sandbox.wrap_argv`` (see its docstring).
# An out-of-set value from config falls back to the safe default rather than
# reaching the subprocess wrapper as an unrecognised string.
_VALID_SANDBOX_MODES = frozenset({"auto", "standard", "strict", "cc", "off"})


def _read_config() -> dict:
    """Read the data home's config once; ``{}`` on any error.

    ``config_dir()`` resolves to ``~/.kiro/crew`` (or ``$KIROCREW_HOME``), so
    this reads ``<data home>/config.json`` with ``config.local.json`` merged over
    it, the way the loader merges the overlay.

    Synchronous disk read — call from a thread (e.g. ``asyncio.to_thread``) when
    on the event loop, then thread the returned dict into the pure parsers below
    so worker construction never blocks the loop.
    """
    try:
        home = config_dir()
        # config.local.json is an overlay whose keys win, as the loader merges it.
        data = read_merged_config_files(home / "config.json", home / "config.local.json")
        if data:
            # Coerce nested sections to dicts so the pure parsers' chained
            # ``.get(...).get(...)`` never hits a hand-edited leaf value
            # (e.g. ``{"agent": "acp"}``) and raises AttributeError.
            for key in ("agent", "knowledge"):
                if not isinstance(data.get(key, {}), dict):
                    data[key] = {}
            return data
    except Exception:
        pass
    return {}


def _section(data: dict, key: str) -> dict:
    """Return ``data[key]`` if it is a dict, else ``{}``.

    Parsers may be handed a raw dict (bypassing ``_read_config``'s coercion), so
    they guard each nested section independently to stay AttributeError-safe on
    hand-edited config like ``{"agent": "acp"}`` or ``{"knowledge": null}``.
    """
    section = data.get(key, {})
    return section if isinstance(section, dict) else {}


def _get_provider_type(config: Optional[dict] = None) -> str:
    """``agent.provider`` as the loader validates it: outside the schema enum is ``"acp"``.

    The pool reads raw ``config.json``; checking the same enum keeps a hand-edited
    value that every other reader sees as ``"acp"`` from picking this pool's worker.
    """
    from kiro_crew.config.schema import JSON_SCHEMA

    provider = _section(_read_config() if config is None else config, "agent").get("provider")
    allowed = JSON_SCHEMA["properties"]["agent"]["properties"]["provider"].get("enum", [])
    return provider if isinstance(provider, str) and provider in allowed else "acp"


def _get_sandbox_mode(config: Optional[dict] = None) -> str:
    """OS-level sandbox mode for knowledge-worker subprocesses.

    Knowledge workers are wrapped by the same ``wrap_argv`` OS-level sandbox the
    chat/Slack providers use, honouring the operator's ``agent.sandbox`` setting.

    Fallbacks distinguish two cases so a config ERROR can never silently disable
    sandboxing (fail-secure security control):
    - ``sandbox`` **absent/unset** -> ``"auto"``: the intended default, engages
      OS-level isolation and automatically defers to kiro-cli's own internal
      sandbox on macOS when it is enabled (kiro-cli >= 2.13).
    - ``sandbox`` **present but malformed/unrecognised** (typo, wrong type) ->
      ``"auto"``: fail SECURE. A garbage value is a misconfiguration, not an
      intent to run unsandboxed, so we re-enable KiroCrew's OS-level confinement
      rather than degrade to no isolation.
    """
    data = _read_config() if config is None else config
    mode = _section(data, "agent").get("sandbox")
    if mode is None:
        return "auto"  # unset -> intended default (OS-level isolation engaged)
    if isinstance(mode, str) and mode in _VALID_SANDBOX_MODES:
        return mode
    return "auto"  # present but malformed -> fail secure, never silently unsandboxed


def _get_harness_sandbox(config: Optional[dict] = None) -> object:
    """The ``agent.harness_sandbox`` floors as stored; ``tool_gate.harness_sandbox_mode`` judges them."""
    data = _read_config() if config is None else config
    return _section(data, "agent").get("harness_sandbox")


class KnowledgeHarnessUnavailable(RuntimeError):
    """The knowledge pool has no harness it can run here.

    The pool runs on a harness that honours its zero-tool spec and that it can
    reach: a client it spawns itself, the gateway's background runtime
    (:class:`SessionWorker`), or, in the gateway, a KAS process of its own. There is
    no Kiro CLI harness to fall back to any more, in any build. Otherwise (a backend
    no path can run, or KAS with no session manager to reach it through) it refuses
    before any process.
    """

    code = "knowledge_harness_unavailable"

    def __init__(self, reason: str) -> None:
        super().__init__(
            f"{self.code}: knowledge extraction cannot run here ({reason}). Run it "
            "from the gateway, or pick a harness for it (knowledge.extraction_backend) "
            "that can run here. Nothing runs on another harness in its place."
        )


class KnowledgeKiroCliSignedOut(KnowledgeHarnessUnavailable):
    """The pool's Kiro CLI worker cannot start or answer because Kiro CLI is signed out.

    The pool runs on Kiro CLI when it is picked, and in an ``oss`` build whenever
    no other path can run the chosen agent, so a gateway signed in only to KAS
    can still reach a signed-out Kiro CLI here.
    Every chunk then failed on its own, each one spawning Kiro CLI twice, so a
    long document outlived its caller's timeout and a short one was stored with
    no extraction. A subclass of the harness refusal so it takes the same path:
    the batch stops, the ingest job ends ``failed`` with this text and nothing is
    stored. An agent document is ingested in full when it is added again after
    sign-in; a watched-folder file reads ``failed`` with this text until a sweep reads it again.
    """

    code = "knowledge_kiro_cli_signed_out"

    def __init__(self) -> None:
        from kiro_crew.agent_sdk.host_auth import HOST_TERMINAL_NOTE
        from kiro_crew.kiro_cli_bundle import spawn_login_command

        # Skip the parent's LTS text: this is not a build refusal.
        RuntimeError.__init__(
            self,
            "Knowledge Library extraction needs Kiro CLI signed in when it runs on "
            "Kiro CLI. Kiro CLI is not signed in here, so nothing "
            f"was added. Run `{spawn_login_command()}` in a terminal on the gateway "
            "host, then add the document again (a watched-folder file is read again "
            "on its own). Documents already in the library stay "
            # Last, so a store that keeps 500 characters (a folder row's error)
            # loses only this hint, never the command.
            f"searchable. {HOST_TERMINAL_NOTE}",
        )


async def _kiro_cli_signed_out(exc: BaseException) -> bool:
    """Whether a Kiro CLI worker failed because Kiro CLI is signed out.

    kiro-cli's own words in the error are enough: the ACP layer's auth-failure
    check, which also knows an expired or invalid token. Otherwise ask the gateway's
    ``whoami`` check, which answers True only on an explicit "not logged in"
    and False outside the gateway, so an unrelated failure keeps its old path.
    """
    # The SDK's delegation, not kiro_crew.acp: the agent-sdk-boundary gate
    # refuses a new ACP import edge here.
    from kiro_crew.agent_sdk.drivers.acp import is_auth_failure_output
    from kiro_crew.kiro_prerequisite import kiro_signed_out_confirmed

    if any(cls.__name__ == "AcpAuthRequired" for cls in type(exc).__mro__):
        return True
    # A KAS model-gateway error keeps KAS's words (``acp/kas_gateway_errors.py``): an
    # ``HTTP 401`` the gateway answered is not a Kiro sign-in.
    error_type = getattr(exc, "kas_gateway_error", "")
    if isinstance(error_type, str) and error_type:
        return False
    if is_auth_failure_output(str(exc)):
        return True

    return await kiro_signed_out_confirmed()


class LLMPoolClosed(RuntimeError):
    """A send on a shut-down pool, or one its shutdown cut short.

    Not a failed item: the reply never comes, so an ingest must fail rather
    than store the chunk with no extraction.
    """

    def __init__(self) -> None:
        super().__init__("the LLM pool is shut down")


class KnowledgeSpecUnconfirmed(RuntimeError):
    """The worker's spec could not be confirmed to mount nothing, even after its repair.

    Not a failed item: every chunk would spawn a worker, repair the spec and be
    refused again, so the ingest fails with this message instead, and the pool
    refuses further starts for :data:`SPEC_REFUSAL_COOLDOWN_SECS`.
    """

    code = "knowledge_spec_unconfirmed"


#: How long a pool refuses to start a worker after :class:`KnowledgeSpecUnconfirmed`.
#: A spec that is still wrong after the repair is being rewritten by something
#: else, so retrying sooner only spawns a process to be refused again.
SPEC_REFUSAL_COOLDOWN_SECS = 600.0

#: The top-level keys the zero-tool guard (``acp.client_mcp_array.spec_is_toolless``)
#: judges, in the order a refusal names them.
_ZERO_TOOL_KEYS = (
    "tools",
    "allowedTools",
    "mcpServers",
    "hooks",
    "permissions",
    "toolsSettings",
    "includePowers",
)


def _mounting_keys(spec: object) -> list[str]:
    """The top-level keys that make *spec* mount something; names only, never values.

    For the refusal message only: the guard already refused the spec, and this
    names what it saw. A key counts when it is set to anything but an empty list
    or object (``False`` for ``includePowers``); ``tools`` and ``includeMcpJson``
    also count when they are not the exact values a zero-tool spec carries.
    """
    if not isinstance(spec, dict):
        return ["(not a JSON object)"]
    found = []
    for key in _ZERO_TOOL_KEYS:
        if key not in spec:
            if key == "tools":
                found.append("tools (missing)")
            continue
        value = spec[key]
        if key == "includePowers":
            if value is not False:
                found.append(key)
        elif not (isinstance(value, (list, dict)) and not value):
            found.append(key)
    if spec.get("includeMcpJson") is not False:
        found.append("includeMcpJson")
    return found


def _unconfirmed_spec_detail(client: Any) -> str:
    """Which file kiro-cli loaded for the worker, and what it mounts; names and keys only.

    Read after the refusal, for the message only, from the branch the confirmation
    took. With a prepared projection kiro-cli loaded the published skill-view alias,
    so the view and that alias file are named and the authored spec is not: it was
    not loaded, and rewriting it cannot change the answer. Without one kiro-cli
    loaded the spec the declared-name resolver returns (``session_agent_spec_path``,
    pins applied), which is named, or its ambiguity or pin error; a project spec of
    the same name is refused before the spawn (``acp.managed_agent_shadow``).
    Never raises.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.agent_files import KNOWLEDGE_AGENT_FILENAME

    parts: list[str] = []

    def judge(spec: object, label: str) -> bool:
        if spec is None:
            parts.append(f"{label} is missing or unreadable")
            return False
        keys = _mounting_keys(spec)
        if keys:
            parts.append(f"{label} sets {', '.join(keys)}")
            return False
        return True

    def read(path: Any) -> object:
        return _read_agent_spec(path, operation="knowledge_spec_refusal", source="unknown")

    try:
        agents_dir = agent_mod.kiro_agents_dir_path()
        installed = agents_dir / KNOWLEDGE_AGENT_FILENAME
        projection = getattr(client, "_native_skill_projection", None)
        if projection is not None:
            view_ok = judge(
                projection.specs.get(AGENT_NAME),
                f"the skill view Kiro Crew prepared from {installed}",
            )
            alias = projection.aliases.get(AGENT_NAME)
            if not alias:
                parts.append("the projection published no skill-view alias for it")
            else:
                path = agents_dir / f"{alias}.json"
                if not judge(read(path), f"the published skill-view alias {path}") and view_ok:
                    parts.append(
                        "the view Kiro Crew prepared mounts nothing, so that file was "
                        "rewritten after Kiro Crew published it, most likely by a tool that "
                        "rewrites the spec files in that directory when kiro-cli starts"
                    )
        else:
            # The file the confirmation judged: the declared-name resolver, with
            # ``agent.spec_pins`` applied, which may not be the installed file.
            try:
                resolved = agent_mod.session_agent_spec_path(AGENT_NAME)
            except ValueError as exc:
                parts.append(str(exc))
            else:
                if resolved is None:
                    parts.append(f"no readable spec resolves to {AGENT_NAME!r}")
                else:
                    label = "the installed spec" if resolved == installed else "the spec"
                    judge(read(resolved), f"{label} {resolved}")
    except Exception:
        logger.debug("AcpWorker: could not describe the unconfirmed spec", exc_info=True)
    if not parts:
        return (
            "no file mounts anything when read again, so another tool rewrote it while "
            "kiro-cli started"
        )
    return "; ".join(parts)


def _kiro_fallback(reason: str) -> NoReturn:
    """Where the pool once fell back to Kiro CLI: now always a named refusal.

    Every automatic move to Kiro CLI in this module goes through here. The Kiro CLI
    harness is removed (the docs/decisions entry that drops kiro-cli), so there is no
    harness to fall back to in any build: it raises
    :class:`KnowledgeHarnessUnavailable` with *reason*, as an LTS build always did.
    """
    raise KnowledgeHarnessUnavailable(reason)


def _kiro_pick_allowed() -> NoReturn:
    """A worker that would start on Kiro CLI again (a restart): always refused.

    No selection reaches Kiro CLI any more (a stored ``"kiro"`` reads as KAS), so a
    worker that holds that id is left over from before, and nothing starts it.
    """
    raise KnowledgeHarnessUnavailable("the Kiro CLI harness was removed; it runs on KAS")


def _get_acp_backend(
    config: Optional[dict] = None, *, sessions: Any = None, pick_key: Optional[str] = None
) -> str:
    """Configured ``agent.acp_backend``, through the one selection gate (H3),
    then narrowed to a backend this pool's zero-tool workers can trust.

    *pick_key* is the pool's own key under ``knowledge`` (the extraction pool's
    ``extraction_backend``): a value stored there is the selection instead, read by
    ``extraction_backend.selection``, and the rest below is unchanged.

    This pool's workers run a spec carrying ``"tools": []``, meant as a total
    ban, and construct their own ``AcpClient`` directly (not through a provider
    that already routes by backend). Two capability questions decide whether a
    resolved backend is safe to hand it, asked rather than enumerated so a
    backend that later earns both answers needs no change here:
    ``SessionCapabilities.honors_zero_tool_ban`` (kiro-cli/KAS natively, claude
    because a zero-tool session there mounts no tool at all, plus
    opencode/goose/deepseek/pi via ``AcpClient._deny_zero_tools``; not codex, whose
    ``AcpRuntime`` sessions refuse every permission request but still run some
    calls without asking) and ``.acp_client_spawnable`` (not
    kas/codex, which need ``AcpRuntime`` and have no arm in ``AcpClient._spawn``).
    A backend that passes the first and fails the second (KAS) is still returned
    when *sessions*, the gateway's session manager, runs its shared background
    runtime on it: the pool then runs each chunk there (:class:`SessionWorker`).
    In the gateway a ``"kas"`` pick also runs on a KAS process the pool owns.

    The pool reads raw ``config.json``, which never passed the loader's
    normalizer, so the stored vocabulary is translated first (``"kiro"`` reads as
    KAS, absent or ``""`` is the default) and an unselectable or malformed value
    degrades through the gate. A resolved value that fails either capability
    check above is refused (:func:`_kiro_fallback`): there is no Kiro CLI harness
    to fall back to.

    The refusal is logged at WARNING only when the user declared a backend. With
    none declared the default (KAS) is not something they chose, so it is a debug
    line instead of a warning in every process.
    """
    data = _read_config() if config is None else config
    pick = _extraction_pick.stored_pick(data, pick_key)
    if pick is None:
        selection = backend_from_stored(_section(data, "agent").get("acp_backend"))
    else:
        selection = _extraction_pick.selection(pick, data, sessions)
    resolved, refused = pool_landing(selection, pick, sessions)
    if refused is None:
        return resolved
    if refused == "zero_tool":
        _log_capability_fallback(
            resolved,
            selection is not None,
            "does not honor a zero-tool spec (honors_zero_tool_ban is False)",
        )
        return _kiro_fallback(f"{_label(resolved)} does not honor a zero-tool spec")
    _log_capability_fallback(resolved, selection is not None, "is not acp_client_spawnable")
    return _kiro_fallback(f"{_label(resolved)} cannot run the knowledge pool's client")


def pool_landing(
    selection: object, pick: object, sessions: Any, *, gateway: bool = False
) -> tuple[str, str | None]:
    """The backend the pool runs *selection* on, and which check refuses it, if any.

    :func:`_get_acp_backend`'s decision without its warnings and refusal, so a reader
    of which roles run what (``extraction_backend.runs_on``) gets the same answer:
    the selection gate, then ``"zero_tool"`` when the backend does not honor a
    zero-tool spec, or ``"client"`` when the pool can spawn no client for it and no
    runtime serves it. KAS needs ``AcpRuntime``: the background runtime's when it is
    on KAS (``SessionWorker``), else the pool's own in the gateway (``llm_pool_runtime``;
    *gateway* stands for the gateway when no session manager is at hand).
    """
    resolved = resolve_selected_backend(selection)
    if not capabilities_for(resolved).honors_zero_tool_ban:
        return resolved, "zero_tool"
    if not capabilities_for(resolved).acp_client_spawnable:
        own = _extraction_pick.own_runtime_runs(pick, resolved, sessions, gateway=gateway)
        if own or _session_path_serves(resolved, sessions):
            return resolved, None
        return resolved, "client"
    return resolved, None


def _session_path_serves(backend: str, sessions: Any) -> bool:
    """Whether *sessions*' shared background runtime runs on *backend*.

    The rule ``get_bg_session`` dispatches on (a backend in the runtime set gets a
    fresh session per call on one shared process), plus the backend that runtime
    spawns under, read the way it reads it. Only then can a :class:`SessionWorker`
    run a chunk on *backend*. ``None`` or an unreadable manager answers False, so
    the pool keeps its old path. Never raises.
    """
    if sessions is None:
        return False
    try:
        return (
            bool(sessions._bg_backend_supports_runtime())
            and sessions._configured_bg_backend() == backend
        )
    except Exception:
        logger.debug("Knowledge pool: background runtime unreadable", exc_info=True)
        return False


def _label(backend: str) -> str:
    """The policy id of *backend*, for messages (Kiro CLI is ``kiro``, not ``""``)."""
    return POLICY_ID_BY_BACKEND.get(backend, backend)


def _log_capability_fallback(resolved: str, declared: bool, reason: str) -> None:
    """Log a refused pool backend: a once-per-backend WARNING for a declared backend,
    a debug line for the undeclared default."""
    if not declared:
        logger.debug(
            "Knowledge pool: default acp_backend=%s %s; the pool does not run here",
            resolved,
            reason,
        )
        return
    if resolved in _WARNED_UNSAFE_BACKENDS:
        return
    _WARNED_UNSAFE_BACKENDS.add(resolved)
    logger.warning(
        "Knowledge pool: configured acp_backend=%s %s; the pool does not run here",
        resolved,
        reason,
    )


def _knowledge_spec_model() -> str | None:
    """The model pin the installer writes into the knowledge spec, or None for no pin.

    The same rule the installer applies (``knowledge.extraction_model`` →
    ``agent.model`` → ``"auto"``, ``kiro_crew.agent.knowledge_agent_model``), so
    a harness that reads no spec of Crew's runs the model kiro-cli would read
    from it. ``"auto"`` or a blank is no pin. Blocking (reads the config) and
    never raises; callers run it off the loop.
    """
    try:
        from kiro_crew.agent import knowledge_agent_model

        model = knowledge_agent_model()
    except Exception:
        logger.debug("knowledge model pin unreadable; no pin", exc_info=True)
        return None
    if not isinstance(model, str) or not model.strip() or model.strip() == "auto":
        return None
    return model.strip()


def _get_idle_ttl(config: Optional[dict] = None) -> float:
    """Seconds the pool may sit fully idle before scaling to zero.

    Reads ``knowledge.pool_idle_ttl_secs`` (default 300) with the config layer's
    coercion, so the TTL is ``cfg.knowledge.pool_idle_ttl_secs``. ``0`` disables
    the reaper (workers stay warm indefinitely).
    """
    data = _read_config() if config is None else config
    value = _section(data, "knowledge").get("pool_idle_ttl_secs")
    return float(_safe_nonnegative_int(value, int(DEFAULT_IDLE_TTL_SECS)))


def _get_workload_effort(
    config: dict,
    key: str,
    fallback: str,
) -> Optional[str]:
    """Resolve a pool's effort: explicit key → fallback.

    Resolution chain for the extraction pool (``key`` is
    ``"extraction_effort"``):

    1. the explicit ``knowledge.<key>`` pin — an operator's deliberate choice;
    2. *fallback* — ``DEFAULT_EXTRACTION_EFFORT`` (the pre-config hard
       default, kept as last resort); pass ``""`` to end on the provider/model
       default instead.

    The chain deliberately has NO role-policy leg: extraction effort is a
    Knowledge policy, independent of ``agent.role_efforts.background`` (which
    controls other background workers) — an unset key keeps the historical
    always-``high`` behavior rather than silently following a role change.
    A key present but invalid or typed-wrong also lands on *fallback* (the
    pre-config default), and logs — nothing silently changes cost.
    Pure: never raises, works on a raw (possibly hand-edited) config dict.
    """
    section = _section(config, "knowledge")
    raw = section.get(key)
    if isinstance(raw, str) and is_valid_effort(raw):
        return raw
    if raw not in (None, ""):
        logger.warning(
            "Ignoring invalid knowledge.%s: %r; using the default instead",
            key,
            raw,
        )
    return fallback if (isinstance(fallback, str) and is_valid_effort(fallback)) else None


def _get_pool_size(config: Optional[dict] = None) -> int:
    """Configured extraction pool size; defaults to ``DEFAULT_POOL_SIZE``.

    Reads ``knowledge.extraction_pool_size`` (default 3, clamped 1–10) with the
    config layer's coercion, so the width is ``cfg.knowledge.extraction_pool_size``.
    """
    data = _read_config() if config is None else config
    value = _section(data, "knowledge").get("extraction_pool_size", DEFAULT_POOL_SIZE)
    return coerce_extraction_pool_size(value, DEFAULT_POOL_SIZE)


def _normalize_effort(value: object) -> Optional[str]:
    """Return a valid explicit effort level, or ``None`` for provider default."""
    if value is None or value == "":
        return None
    if isinstance(value, str) and is_valid_effort(value):
        return value
    logger.warning("Ignoring invalid Knowledge worker effort: %r", value)
    return None


def _select_effort_level(requested: str, supported: list[str]) -> Optional[str]:
    """Select the highest advertised effort no higher than ``requested``."""
    supported_levels = {
        level for level in supported if isinstance(level, str) and is_valid_effort(level)
    }
    if not supported_levels:
        # An option offering ``off`` alone is the harness saying the current model
        # takes no level (goose, per model): a write there is accepted and reads
        # back as ``off``, so nothing is sent.
        if supported and all(level == "off" for level in supported):
            return None
        # Any other advertised option without a usable level is treated like a
        # lazy backend: attempt the requested value and let ACP confirm it.
        return requested
    requested_index = EFFORT_LEVELS.index(requested)
    eligible = [
        level
        for level in EFFORT_LEVELS
        if level in supported_levels and EFFORT_LEVELS.index(level) <= requested_index
    ]
    return eligible[-1] if eligible else None


async def _apply_effort_to(target: Any, backend: str, requested: str, *, who: str) -> str | None:
    """Apply *requested* effort on *target* (a client or a session) and return what was set.

    The one effort writer of this pool's workers (``AcpWorker._apply_effort``, and
    ``SessionWorker`` on each KAS session after its model is set). ``None`` means
    nothing was sent and the provider default applies: the backend has no channel
    for it, the option is not offered, no advertised level fits, or the write
    failed. *who* names the worker in the log lines.
    """
    try:
        via_config_option = capabilities_for(backend).effort_via_config_option
        if not via_config_option and not capabilities_for(backend).effort_via_slash_command:
            logger.warning(
                "%s: effort=%s unsupported on backend=%s; using provider default",
                who,
                requested,
                _label(backend),
            )
            return None
        # Resolved per backend, like every other effort site: writing the
        # wrong spelling draws "unknown config option", and the except
        # below turns that into "using provider default" without saying
        # why.
        effort_option = effort_config_option_id(backend)
        if via_config_option and not target.supports_config_option(effort_option):
            logger.warning("%s: effort=%s unsupported; using provider default", who, requested)
            return None
        # The harness's own spelling first, then the advertised fold: the
        # table answers a level this harness does not HAVE, and
        # ``_select_effort_level`` answers one the current model will not
        # take. Both are asked here so this site writes the same value as
        # the three other effort writers.
        requested = effort_config_option_value(backend, requested)
        supported = target.get_valid_effort_levels()
        if not isinstance(supported, list):
            supported = []
        effective = _select_effort_level(requested, supported)
        if effective is None:
            logger.warning(
                "%s: no supported effort at or below %s; using provider default",
                who,
                requested,
            )
            return None
        if via_config_option:
            await target.set_config_option(effort_option, effective)
        else:
            await target.send_command("/effort", args={"level": effective})
    except Exception:
        logger.warning(
            "%s: could not apply effort=%s; using provider default",
            who,
            requested,
            exc_info=True,
        )
        return None
    if effective != requested:
        logger.warning("%s: effort=%s downgraded to supported effort=%s", who, requested, effective)
    return effective


def _repair_agent_spec(tolerate_registered_injection: bool = False) -> bool:
    """Rewrite the installed :data:`AGENT_NAME` spec from its template if it drifted.

    True when the file was rewritten. *tolerate_registered_injection* leaves a file
    whose only change is an injection an edition-registered filter removes exactly
    alone (``repair_knowledge_agent_spec``). ``kiro_crew.agent`` is imported here,
    not at the top, because nothing else in this module needs it. Blocking: callers
    run it with ``asyncio.to_thread``.
    """
    from kiro_crew import agent as agent_mod

    return agent_mod.repair_knowledge_agent_spec(
        tolerate_registered_injection=tolerate_registered_injection
    )


class Worker(ABC):
    """Abstract base for a long-lived LLM worker."""

    # Prompts served since this worker's conversation was last reset. The pool
    # reads it to decide when the transcript has grown far enough to be worth
    # dropping (see WORKER_RECYCLE_CALLS). Declared at class level, not set in an
    # ``__init__``, so a subclass that does not chain up still has the counter
    # (``+=`` rebinds it per instance).
    calls_since_reset: int = 0

    @abstractmethod
    async def start(self) -> None:
        """Initialize/spawn the worker process."""

    @abstractmethod
    async def send_message(self, prompt: str, timeout: float = DEFAULT_TIMEOUT) -> str:
        """Send a prompt and return the text response."""

    @abstractmethod
    async def shutdown(self) -> None:
        """Gracefully destroy this worker."""

    @abstractmethod
    def is_alive(self) -> bool:
        """True if this worker can still process messages."""

    def context_pct(self) -> float:
        """Backend-reported context usage for this worker's conversation.

        ``0.0`` when the backend reports nothing (the pool then falls back to the
        call count), so a subclass with no telemetry needs no override.
        """
        return 0.0

    def resets_in_place(self) -> bool:
        """True when a reset keeps the process, so the pool can reset after every call."""
        return False

    @abstractmethod
    async def reset_conversation(self) -> None:
        """Drop the accumulated transcript, leaving the worker ready to serve.

        Must leave ``is_alive()`` true on success so the pool's dead-worker
        replacement path stays reserved for genuine deaths.
        """


class AcpWorker(Worker):
    """Long-lived AcpClient session with kirocrew-knowledge agent."""

    def __init__(
        self,
        *,
        sandbox_mode: Optional[str] = None,
        effort: Optional[str] = None,
        acp_backend: Optional[str] = None,
        backend_key: Optional[str] = None,
    ) -> None:
        self._client: Optional[AcpClient] = None
        # The pool's own harness key, which also decides the model (``worker_model``).
        self._backend_key = backend_key
        # Pre-resolved by the caller (off the event loop). ``None`` -> resolve
        # lazily in ``start`` (direct construction outside the pool / tests).
        self._sandbox_mode = sandbox_mode
        self._acp_backend = acp_backend
        self._effort = _normalize_effort(effort)
        self._effective_effort: Optional[str] = None
        # PID currently shielded from the gateway orphan sweep (see module note).
        self._protected_pid: Optional[int] = None
        # Set when a reset in place fails, so this worker goes back to restarts.
        self._in_place_failed = False
        # Bumped by shutdown(); a start that began before a bump spawns nothing.
        self._shutdowns = 0

    async def start(self) -> None:
        if AcpClient is None:
            raise RuntimeError("AcpClient not available (kiro_crew.acp.client not installed)")
        epoch = self._shutdowns
        # Drop any prior client before respawning. send_message re-runs start()
        # when the client is not ready (e.g. a stalled handshake left _session_id
        # None); without this the previous subprocess would be orphaned.
        if self._client is not None:
            # Release the old PID's shield before the process goes away, so a
            # respawn never leaves a dead PID registered.
            if self._protected_pid is not None:
                try:
                    unregister_protected_pid(self._protected_pid)
                except Exception:
                    logger.debug("AcpWorker: unregister protected pid failed", exc_info=True)
                self._protected_pid = None
            try:
                await self._client.shutdown()
            except Exception:
                logger.debug("AcpWorker: stale client shutdown failed", exc_info=True)
            self._client = None
        sandbox_mode = (
            self._sandbox_mode
            if self._sandbox_mode is not None
            else await asyncio.to_thread(_get_sandbox_mode)
        )
        acp_backend = (
            self._acp_backend
            if self._acp_backend is not None
            else await asyncio.to_thread(_get_acp_backend)
        )
        if acp_backend == ACP_BACKEND_KIRO:
            # A worker restarts with the backend it chose before (a recycle or a
            # stalled client), or a caller hands one in, so every start that would
            # run Kiro CLI asks the same LTS check as the first pick does.
            # In-memory; unchanged in an oss build.
            acp_backend = _kiro_pick_allowed()
        logger.info(
            "AcpWorker: starting with agent=%s backend=%s",
            AGENT_NAME,
            _label(acp_backend),
        )
        self._client, authored_before_spawn = await self._spawn_client(
            acp_backend, sandbox_mode, epoch
        )
        # A zero-tool spec must be CONFIRMED, not assumed. A backend that is not
        # routed through Routing.AGENT_SPEC relies on the session's consumed
        # projection (spec_zero_tools: the mirror's, or pi's mirror-less parse). If the spec was missing, malformed, or
        # shadowed by a project-level spec, that signal is false and every native
        # tool request would auto-approve, so this worker is shut down and refuses
        # before any prompt is sent: there is no harness to restart it on.
        if not (routing_for(acp_backend) is Routing.AGENT_SPEC or self._client.spec_zero_tools):
            logger.warning(
                "AcpWorker: backend=%s session did not confirm the zero-tool spec "
                '("tools": [] missing, malformed, or shadowed); refusing to start the worker',
                _label(acp_backend),
            )
            try:
                await self._client.shutdown()
            except Exception:
                logger.debug("AcpWorker: unsafe-backend client shutdown failed", exc_info=True)
            self._client = None
            _kiro_fallback(f"{_label(acp_backend)} did not confirm the zero-tool spec")
        # A backend routed through Routing.AGENT_SPEC (kiro) enforces "tools": []
        # natively but has no mirror, so spec_zero_tools cannot confirm it. The
        # harness resolves --agent against <cwd>/.kiro/agents before the global
        # directory, and this pool's cwd is a workspace under the data home, so a
        # project-level spec of the same name that carries tools would shadow the
        # installed one and auto-approve them for untrusted document text. With a
        # prepared projection the harness is launched as the view's published
        # alias, so the view and the alias file kiro-cli loads, read after start,
        # must both declare an empty list; the authored spec is not read there.
        # Without one (the rollback switch, or an alias that could not be taken)
        # the harness loads the named spec itself, so the authored spec is read
        # before the spawn and again after start, and both reads must declare an
        # empty list. A worker that cannot confirm the ban does not start: Kiro is
        # the last fallback.
        confirmed = routing_for(acp_backend) is not Routing.AGENT_SPEC or (
            await asyncio.to_thread(
                self._client.effective_spec_declares_zero_tools,
                authored_before_spawn=authored_before_spawn,
            )
        )
        if (
            not confirmed
            and not authored_before_spawn
            and getattr(self._client, "_native_skill_projection", None) is None
            and await asyncio.to_thread(self._viewless_spec_repaired)
        ):
            # No view was prepared (the projection is off, or its alias lock was
            # busy), so kiro-cli loaded the authored file, where the pre-spawn repair
            # left a registered injection for a view to drop. That file now declares
            # zero tools: start once more on it.
            try:
                await self._client.shutdown()
            except Exception:
                logger.debug("AcpWorker: viewless client shutdown failed", exc_info=True)
            self._client = None
            self._client, authored_before_spawn = await self._spawn_client(
                acp_backend, sandbox_mode, epoch
            )
            confirmed = await asyncio.to_thread(
                self._client.effective_spec_declares_zero_tools,
                authored_before_spawn=authored_before_spawn,
            )
        if not confirmed:
            logger.warning(
                'AcpWorker: agent=%s backend=%s spec does not declare "tools": []; '
                "refusing to start the worker",
                AGENT_NAME,
                _label(acp_backend),
            )
            try:
                await self._client.shutdown()
            except Exception:
                logger.debug("AcpWorker: unconfirmed-spec client shutdown failed", exc_info=True)
            client, self._client = self._client, None
            detail = await asyncio.to_thread(_unconfirmed_spec_detail, client)
            raise KnowledgeSpecUnconfirmed(
                f"{KnowledgeSpecUnconfirmed.code}: knowledge agent {AGENT_NAME!r} could not "
                "be confirmed to declare a zero-tool spec after Kiro Crew's repair "
                f"({detail}); refusing to run the knowledge pool without a confirmed tool "
                f"ban. {WRITE_BACK_CAUSE}, or remove or rename the file named here if you "
                "added it yourself; the pool tries again after "
                f"{int(SPEC_REFUSAL_COOLDOWN_SECS)} seconds, and a watched-folder file is "
                "read again on its own"
            )
        if self._backend_key and routing_for(acp_backend) is Routing.AGENT_SPEC:
            await _extraction_pick.align_spec_model(self._client, self._backend_key)
        await self._apply_effort()
        # Shield the live worker PID from the periodic orphan sweep for as long
        # as it runs. Paired with unregister in shutdown() and on respawn above.
        pid = getattr(self._client, "_pid", None)
        if isinstance(pid, int) and pid > 0:
            self._protected_pid = pid
            register_protected_pid(pid)
        else:
            self._protected_pid = None
        logger.info(
            "AcpWorker: ready (agent=%s, pid=%s)",
            AGENT_NAME,
            getattr(self._client, "_pid", "unknown"),
        )

    def _viewless_spec_repaired(self) -> bool:
        """Repair the authored spec without tolerance; True when it now declares zero tools.

        Judged by reading the file again, not by whether this call rewrote it:
        another worker starting at the same moment may have repaired it first.
        Blocking.
        """
        _repair_agent_spec()
        assert self._client is not None
        return bool(self._client.authored_spec_declares_zero_tools())

    async def _spawn_client(
        self, acp_backend: str, sandbox_mode: str, epoch: Optional[int] = None
    ) -> tuple[AcpClient, bool]:
        """Build the client for *acp_backend*, bring it up, and return it with the pre-spawn read.

        The installed spec is repaired from its template first
        (:func:`_repair_agent_spec`), on every backend, because every one of them
        resolves the agent by name from the shared agents directory, where another
        tool may have rewritten it since the boot rebuild. The confirmation in
        :meth:`start` still decides whether the worker runs.

        The client is stored as ``self._client`` before ``ensure_ready`` so a failed
        start still leaves it reachable. For a backend routed through
        ``Routing.AGENT_SPEC`` the authored spec is read BEFORE this client's
        ``ensure_ready`` spawns the harness, and the result is returned so the
        post-start confirmation can require both reads to agree when no projection
        was prepared. Any other backend returns False.

        The model pin follows the same split. A ``Routing.AGENT_SPEC`` harness reads
        the spec's own ``model`` (the installer resolves ``knowledge.extraction_model``
        → ``agent.model`` → ``"auto"`` into it), so nothing is passed and its
        construction is unchanged (a pick then switches it: ``align_spec_model``).
        Every other harness reads no spec of Crew's, so the pin ``worker_model``
        answers is handed to the client, whose startup model application scopes it
        to this backend (a model another harness serves falls back to the backend
        default rather than being sent).
        """
        # Only kiro-cli launches from the native skill projection's view, which is
        # built from the template when the file carries only a registered injection;
        # every other harness parses the file itself, so it still gets it rewritten.
        await asyncio.to_thread(_repair_agent_spec, routing_for(acp_backend) is Routing.AGENT_SPEC)
        if routing_for(acp_backend) is Routing.AGENT_SPEC:
            client = AcpClient(
                agent=AGENT_NAME,
                sandbox_mode=sandbox_mode,
                acp_backend=acp_backend,
                audit_source="subagent",
            )
        else:
            client = AcpClient(
                agent=AGENT_NAME,
                sandbox_mode=sandbox_mode,
                acp_backend=acp_backend,
                audit_source="subagent",
                model=await asyncio.to_thread(_extraction_pick.worker_model, self._backend_key),
            )
        if epoch is not None and self._shutdowns != epoch:
            raise RuntimeError("AcpWorker: shut down while starting; nothing spawned")
        self._client = client
        self._effective_effort = None
        authored_before_spawn = False
        if routing_for(acp_backend) is Routing.AGENT_SPEC:
            authored_before_spawn = await asyncio.to_thread(
                client.authored_spec_declares_zero_tools
            )
        try:
            await client.ensure_ready()
        except Exception as exc:
            if acp_backend == ACP_BACKEND_KIRO and await _kiro_cli_signed_out(exc):
                raise KnowledgeKiroCliSignedOut() from exc
            raise
        if epoch is not None and self._shutdowns != epoch:
            # shutdown() ran while ensure_ready() spawned the child: it had no process
            # to stop, so this start closes the client it just brought up.
            if self._client is client:
                self._client = None
            try:
                await client.shutdown()
            except Exception:
                logger.debug("AcpWorker: shut-down-while-starting client failed", exc_info=True)
            raise RuntimeError("AcpWorker: shut down while starting; nothing left running")
        return client, authored_before_spawn

    async def _apply_effort(self) -> None:
        """Apply the requested effort without breaking provider-default fallback.

        Which channel carries the change is a CAPABILITY question, asked off the
        client's own public ``backend`` string rather than an identity. Three
        outcomes follow: ``SessionCapabilities.effort_via_config_option`` sends
        ``session/set_config_option``, ``SessionCapabilities.effort_via_slash_command``
        sends the kiro-native ``/effort`` command, and a backend answering neither has
        no channel for the change, so the worker logs that the provider default
        applies and sends nothing.

        This pool's ``acp_backend`` is restricted by ``_get_acp_backend`` to a
        backend that answers both ``honors_zero_tool_ban`` and
        ``acp_client_spawnable`` True, and those do NOT all answer these capabilities
        the same way -- kiro takes the slash command, goose and opencode take the
        config option (``thinking_effort`` and ``effort``) -- which is exactly why
        they are asked here instead of an identity.
        ``test_agent_sdk_capabilities`` pins every member's answers, so a backend
        that later qualifies with different answers is caught there, not assumed to
        inherit an existing member's.
        """
        client = self._client
        if client is None or self._effort is None:
            return
        effective = await _apply_effort_to(
            client, getattr(client, "backend", ""), self._effort, who="AcpWorker"
        )
        if effective is not None:
            self._effective_effort = effective

    async def send_message(self, prompt: str, timeout: float = DEFAULT_TIMEOUT) -> str:
        if self._client is None or not self._client.is_ready:
            await self.start()
        assert self._client is not None
        try:
            return await self._client.send_message(prompt, timeout=timeout)
        except Exception as exc:
            # A timed-out turn is still running in the child, so a reused client
            # answers "Prompt already in progress". Prompts are self-contained,
            # so drop the client on any failure and let acquire respawn it.
            backend = getattr(self._client, "backend", None)
            await self.shutdown()
            # A signed-out bundled kiro-cli-chat opens sessions and then fails
            # every prompt as a connection error, so the start above cannot see
            # it. Ask only for that error, as the chat path does. Twin check:
            # AcpSessionProvider._connection_failure_is_signed_out in
            # acp/session_provider.py; keep the two in step.
            if (
                backend == ACP_BACKEND_KIRO
                and getattr(exc, "connection_failure", None) is True
                and await _kiro_cli_signed_out(exc)
            ):
                raise KnowledgeKiroCliSignedOut() from exc
            raise

    async def shutdown(self) -> None:
        self._shutdowns += 1
        if self._protected_pid is not None:
            try:
                unregister_protected_pid(self._protected_pid)
            except Exception:
                logger.debug("AcpWorker: unregister protected pid failed", exc_info=True)
            self._protected_pid = None
        if self._client is not None:
            try:
                await self._client.shutdown()
            except Exception:
                logger.debug("AcpWorker shutdown error", exc_info=True)
            self._client = None

    def is_alive(self) -> bool:
        return self._client is not None and self._client.is_process_alive()

    def context_pct(self) -> float:
        client = self._client
        if client is None:
            return 0.0
        try:
            return float(client.last_prompt_stats.context_pct)
        except (AttributeError, TypeError, ValueError):
            return 0.0

    # Dropping the conversation, in place on kiro: ``kiro_crew.knowledge.llm_pool_reset``.
    resets_in_place = _worker_reset.resets_in_place
    reset_conversation = _worker_reset.reset_conversation


#: Longest stream-json line :class:`CCWorker` reads; the ACP transports' ceiling
#: (``acp.transport_framing._STDOUT_BUFFER_LIMIT``, pinned equal by a test so
#: this module stays importable without the ACP client).
STDOUT_LINE_LIMIT = 10 * 1024 * 1024


class CCWorkerReplyError(RuntimeError):
    """The CLI answered this message with an error result."""


def _text_blocks(container: Any) -> list[str]:
    """The ``text`` of each text block in ``container["content"]``, skipping bad shapes."""
    content = container.get("content") if isinstance(container, dict) else None
    if not isinstance(content, list):
        return []
    return [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]


class CCWorker(Worker):
    """Long-lived external agent CLI subprocess using stream-json I/O."""

    def __init__(self, *, sandbox_mode: Optional[str] = None) -> None:
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._reader_task: Optional[asyncio.Task] = None  # type: ignore[type-arg]
        self._event_queue: asyncio.Queue[Optional[dict]] = asyncio.Queue()
        self._claude_bin: Optional[str] = None
        # The operator's ``agent.sandbox`` tier, pre-resolved by the pool off
        # the event loop -- the same argument, from the same reader
        # (``_get_sandbox_mode``), that ``AcpWorker`` takes. Every agent child
        # answers to the one configured tier, so this worker must receive it
        # rather than take ``wrap_argv``'s own default. ``None`` -> resolve
        # lazily in ``_spawn`` (direct construction outside the pool / tests).
        self._sandbox_mode = sandbox_mode

    async def start(self) -> None:
        self._claude_bin = shutil.which("claude")
        if not self._claude_bin:
            raise RuntimeError("claude CLI not found in PATH")
        await self._spawn()

    async def _spawn(self) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass
            self._reader_task = None
        try:
            await self._spawn_process()
        except BaseException:
            # The old reader is gone, so the old process can deliver nothing
            # any more: retire it, and the worker reads dead until a spawn
            # succeeds instead of being handed out to a caller it cannot answer.
            await self.shutdown()
            raise

    async def _spawn_process(self) -> None:
        assert self._claude_bin is not None
        cmd = [
            self._claude_bin,
            "-p",
            "--verbose",
            "--model",
            "haiku",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--permission-mode",
            "bypassPermissions",
        ]
        # Optional URL-fetch tool. Empty by default (no built-in remote fetch on a
        # vanilla machine). Users can opt in by setting KIROCREW_KNOWLEDGE_FETCH_TOOLS
        # to a comma-separated list of MCP tool names their backend exposes.
        fetch_tools = os.environ.get("KIROCREW_KNOWLEDGE_FETCH_TOOLS", "").strip()
        if fetch_tools:
            cmd += ["--allowedTools", fetch_tools]
        # Resolved per spawn into a LOCAL, never stored: ``_spawn`` also serves
        # the respawn paths (``send_message``'s recovery, ``reset_conversation``),
        # so a stored value would pin every later worker process to the tier read
        # at the first one. Same expression, same reader, same reason as
        # ``AcpWorker.start``.
        sandbox_mode = (
            self._sandbox_mode
            if self._sandbox_mode is not None
            else await asyncio.to_thread(_get_sandbox_mode)
        )
        # ``strip_python_env`` for the same reason every other agent spawn
        # passes it: this is a FOREIGN runtime, and any Python it reaches for
        # must not inherit Kiro Crew's interpreter paths.
        sandboxed = (
            await wrap_argv_async(cmd, mode=sandbox_mode, strip_python_env=True, _prepare=wrap_argv)
        )[0]
        wrapped = cgroup_scope_argv(sandboxed)  # cgroup DoS ceiling
        self._proc = await create_subprocess_limited(
            *wrapped,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            # Nothing reads it, and an unread pipe both holds what the CLI
            # writes (up to twice the raised ``limit`` below, per worker) and
            # stalls the CLI once it fills.
            stderr=asyncio.subprocess.DEVNULL,
            # Own process group, so the worker's descendants are reachable as a tree.
            # `claude -p` forks helpers (see spine/agent_runner.py's _terminate_group),
            # and without this the child lands in the gateway's OWN group -- which is
            # the one case platform_compat.kill_and_reap deliberately skips its group
            # kill for, so the reap below would degrade to a pid-scoped kill and
            # re-parent those helpers to init.
            #
            # BOTH args, spelled out explicitly, per the recipe in platform_compat:
            # on POSIX start_new_session calls setsid (so killpg reaps the group) and
            # creationflags=0 is a no-op; on Windows start_new_session is silently
            # ignored and CREATE_NEW_PROCESS_GROUP is what makes the child tree
            # `taskkill /T`-reapable. Not **unpacked from a dict -- that defeats
            # mypy's Popen overload resolution on the build fleet.
            start_new_session=platform_compat.IS_POSIX,
            creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
            # The agent enforcement point. This worker
            # runs with its permission prompts disabled and its inputs are
            # knowledge documents, so gateway-owned credentials must not be
            # readable inside it. The tier does not cover this: no tier below
            # ``strict`` scrubs the agent-denied keys, so the parent side is
            # where they are removed.
            env=scrub_agent_subprocess_env(),
            # A stream-json line carries a whole event, a fetched page echoed
            # back in a tool_result included; asyncio's 64 KiB default would
            # refuse it. Same ceiling as the ACP transports. stdout is the only
            # pipe, so it is the only reader this limit sizes.
            limit=STDOUT_LINE_LIMIT,
        )
        if wrapped == sandboxed:  # no scope: this agent runs under the gateway's own limits
            remember_unscoped_agent(getattr(self._proc, "pid", None))  # type: ignore[arg-type]
        self._event_queue = asyncio.Queue()
        self._reader_task = asyncio.create_task(self._stdout_reader())

    async def _stdout_reader(self) -> None:
        """Background task: read NDJSON lines from stdout into event queue.

        A line that is not a JSON object, or is over :data:`STDOUT_LINE_LIMIT`,
        is dropped and the read goes on; the reader ends only with the stream.
        """
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while True:
                try:
                    line = await self._proc.stdout.readline()
                except ValueError:
                    # Over the limit: asyncio has discarded what it buffered,
                    # and the rest of that line arrives as one more line that
                    # does not parse.
                    continue
                if not line:
                    break
                event = parse_json_object_line(line)
                if event is not None:
                    await self._event_queue.put(event)
        except Exception:
            # A read error ends the reader the same way the end of the stream does.
            pass
        finally:
            await self._event_queue.put(None)

    async def send_message(self, prompt: str, timeout: float = DEFAULT_TIMEOUT) -> str:
        if self._proc is None or self._proc.returncode is not None:
            await self._spawn()
        assert self._proc is not None and self._proc.stdin is not None

        stdin = self._proc.stdin
        msg = json.dumps({"type": "user", "message": {"role": "user", "content": prompt}})

        async def _deliver_and_collect() -> str:
            stdin.write((msg + "\n").encode())
            await stdin.drain()
            return await self._collect_response()

        # The queue may hold only this prompt's events, so the worker survives
        # a message only when its result event was consumed. Anything else (a
        # timeout, a dead reader, a reply that broke off, a cancelled caller)
        # leaves the rest of THIS reply queued, and the next prompt would read
        # it as its own: retire the process instead. The write and its drain
        # sit inside the same guard and the same timeout, because a prompt
        # over the pipe's high-water mark is already delivered while drain()
        # waits for the CLI to read it.
        settled = False
        try:
            reply = await asyncio.wait_for(_deliver_and_collect(), timeout=timeout)
            settled = True
            return reply
        except CCWorkerReplyError:
            settled = True  # the error result is the result event
            raise
        finally:
            if not settled:
                await self.shutdown()

    async def _collect_response(self) -> str:
        """Collect text from events until a result event arrives.

        A value of the wrong type is skipped at its own level. The real CLI's
        ``result`` is the final answer, a string, and is the reply whenever it
        is non-empty: the assistant turns before it may be narration around a
        tool call. The assistant text is joined only when the result carries
        no text of its own. A result with ``is_error: true`` fails this
        message.
        """
        text_parts: list[str] = []
        while True:
            event = await self._event_queue.get()
            if event is None:
                raise RuntimeError("CCWorker process died during message")

            event_type = event.get("type", "")

            if event_type == "assistant":
                text_parts.extend(_text_blocks(event.get("message")))

            elif event_type == "result":
                result = event.get("result")
                if event.get("is_error") is True:
                    detail = result if isinstance(result, str) else event.get("subtype", "")
                    raise CCWorkerReplyError(f"CLI reported an error result: {str(detail)[:500]}")
                if isinstance(result, str):
                    if result:
                        return result
                else:
                    text_parts.extend(_text_blocks(result))
                break

        return "".join(text_parts)

    async def shutdown(self) -> None:
        # Both handles are dropped before the first await, so the worker reads
        # dead from here on even when the reap itself is interrupted.
        reader, self._reader_task = self._reader_task, None
        proc, self._proc = self._proc, None
        if reader is not None:
            reader.cancel()
        if proc is not None:
            started = time.monotonic()
            outcome = ""
            try:
                await platform_compat.kill_and_reap(proc)
            except Exception as exc:
                outcome = f"error:{type(exc).__name__}"
                logger.debug("CCWorker shutdown error", exc_info=True)
            # One line per stop, success included: it is what a leftover kiro-cli
            # is matched against.
            outcome = outcome or ("exited" if proc.returncode is not None else "still_running")
            logger.log(
                logging.WARNING if outcome == "still_running" else logging.DEBUG,
                "child stop: what=knowledge_worker pid=%s outcome=%s waited=%.1fs",
                getattr(proc, "pid", None),
                outcome,
                time.monotonic() - started,
            )

    def is_alive(self) -> bool:
        # A reader that ended leaves nothing to deliver a reply, even while the
        # process itself is still running.
        reader = self._reader_task
        return (
            self._proc is not None
            and self._proc.returncode is None
            and (reader is None or not reader.done())
        )

    async def reset_conversation(self) -> None:
        """Respawn the CLI subprocess, discarding the accumulated transcript.

        The transcript lives only in the process's own stream-json conversation,
        so replacing the process is the reset. ``_spawn()`` cancels the old
        reader task and installs a fresh event queue, leaving the worker ready.
        """
        old = self._proc
        await self._spawn()
        if old is not None and old is not self._proc:
            try:
                await platform_compat.kill_and_reap(old)
            except Exception:
                logger.debug("CCWorker: stale process reap failed", exc_info=True)
        self.calls_since_reset = 0


async def _stop_workers(workers: list[Worker]) -> None:
    """Shut *workers* down at the same time, logging a failure instead of raising it.

    A worker's shutdown can wait on its child process (an ACP client gives the
    agent a moment to exit once stdin is closed), so stopping them one after
    another would make a pool's stop cost that wait once per worker.
    """
    for result in await asyncio.gather(*(w.shutdown() for w in workers), return_exceptions=True):
        if isinstance(result, Exception):
            logger.debug("Worker shutdown error", exc_info=result)


class LLMPool:
    """Bounded pool of long-lived LLM workers.

    Callers may bind a pool to one workload's effort profile. Extraction and URL
    fetch use separate instances so an effort setting cannot leak between them.
    If all workers are busy, callers wait on the semaphore.
    Dead workers are replaced transparently on acquire.
    """

    # When and why a worker last failed its zero-tool confirmation; while it is
    # fresh, ``_create_worker`` refuses without spawning (SPEC_REFUSAL_COOLDOWN_SECS).
    # Class-level so a pool built without ``__init__`` still has it.
    _spec_refusal: Optional[tuple[float, KnowledgeSpecUnconfirmed]] = None

    def __init__(
        self,
        pool_size: int = DEFAULT_POOL_SIZE,
        *,
        effort: Optional[str] = None,
        effort_key: Optional[str] = None,
        fallback_effort: str = "",
        config_pool_size_key: Optional[str] = None,
        sessions: Optional[Callable[[], Any]] = None,
        backend_key: Optional[str] = None,
    ):
        self._pool_size = pool_size
        # Extraction binds ``backend_key="extraction_backend"``; a pool without it
        # reads agent.acp_backend only. ``_running_pick`` is what its workers run.
        self._backend_key = backend_key
        self._running_pick: object = None
        # Returns the gateway's session manager (or None). Read per worker, so a
        # pool built before the manager exists still finds it. Without it a backend
        # the pool cannot spawn a client for falls back as before.
        self._sessions = sessions
        self._kas_runtime: Any = None  # The pool's own KAS process (``llm_pool_runtime``).
        self._effort = _normalize_effort(effort)
        # Workload-bound effort resolution: when ``effort_key`` is set, the
        # effort is re-resolved from the config read in ``start()`` (explicit
        # key → ``fallback_effort``), so the pool follows the operator's
        # config; a direct ``effort=`` arg is the pre-resolved
        # override for tests / pure construction.
        self._effort_key = effort_key
        self._fallback_effort = fallback_effort
        # Config keys override ``pool_size`` ONLY for the workload that owns
        # them: extraction binds ``config_pool_size_key="extraction_pool_size"``
        # while the fetch pool passes nothing, so knowledge.extraction_pool_size
        # cannot silently resize it (or the auto_research pool).
        self._config_pool_size_key = config_pool_size_key
        self._semaphore = asyncio.Semaphore(pool_size)
        self._workers: list[Worker] = []
        self._available: asyncio.Queue[int] = asyncio.Queue()
        self._started = False
        # Set by shutdown() for good: acquire() would otherwise respawn the pool.
        self._closed = False
        self._provider_type: str = ""
        self._config: dict = {}
        self._start_lock = asyncio.Lock()
        # Idle-TTL scale-to-zero (see DEFAULT_IDLE_TTL_SECS). Set from config in
        # start(); the reaper shuts all workers down once the pool has been fully
        # idle for longer than the TTL, and the next acquire() respawns lazily.
        self._idle_ttl: float = 0.0
        self._in_use: int = 0
        self._idle_since: Optional[float] = None
        self._reaper_task: Optional["asyncio.Task[None]"] = None
        # A width or harness-pick change waiting for a zero-TTL pool to go fully idle.
        self._resize_when_idle = False
        # The width the running workers were spawned at; ``_pool_size`` is the
        # configured width and the two differ while a resize is pending.
        self._running_width = pool_size
        # Workers a reaper is mid-way through shutting down (outside the lock).
        # Kept visible so a concurrent shutdown() that cancels the reaper can
        # still drain any workers it abandoned.
        self._reaping_workers: Optional[list[Worker]] = None
        # `_idle_ttl` / `_pool_size` are read from config in start(), so a config
        # write reaches them only through reconfigure(). Held on self because the
        # watcher keeps a bound method weakly.
        self._config_sub = live.subscribe(
            "knowledge.pool_idle_ttl_secs",
            "knowledge.extraction_pool_size",
            "knowledge.extraction_backend",
            callback=self._on_config_change,
            name="LLMPool",
        )

    async def _on_config_change(self, change: object) -> None:
        # The watcher already loaded this document, so adopt it rather than
        # reading the file a second time. The pool's getters read the raw
        # mapping, which is what ``to_dict()`` hands back.
        await self.reconfigure(getattr(change, "new").to_dict())

    async def reconfigure(self, config: Optional[dict] = None) -> None:
        """Adopt a new idle TTL and, at the next idle boundary, a new pool size or pick.

        *config* is the already-loaded document to adopt; without one the config
        is read off the loop, which is what a caller outside the watcher wants.

        The TTL is applied immediately: it is compared against a timestamp on each
        reaper tick, so replacing it changes when the pool next scales to zero. The
        reaper is (re-)armed or left to exit accordingly -- switching the TTL from 0
        to a positive value on a started pool starts a reaper that was never
        created, and switching it to 0 lets the running one stop reaping.

        The pool SIZE is not resized in place. Each worker holds a long-lived
        billed session and a resize mid-ingest would either kill a worker with a
        chunk in flight or spawn one nobody waits for, so the new size is picked up
        at the next idle boundary: the semaphore that ``_maybe_scale_to_zero``
        installs is built from ``_pool_size``, and the respawn on the next
        ``acquire`` uses it. An ingest already running keeps the width it started
        with. Only a pool that TRACKS the config key follows it -- a pool given a
        fixed width by its caller (the URL-fetch pool) keeps that width.

        A pool with NO idle TTL never reaches that boundary on its own, so a size
        change on such a pool is applied by recycling the workers the moment the
        pool is next fully idle (immediately, if it already is): the same
        teardown the reaper performs, minus the age check, so the very next
        ``acquire`` respawns at the new width.

        A reaper already running keeps its original poll interval; only the
        comparison it makes is live, so a shortened TTL takes effect within one
        tick of the old interval rather than instantly.
        """
        config = config if config is not None else await asyncio.to_thread(_read_config)
        async with self._start_lock:
            self._config = config
            self._idle_ttl = _get_idle_ttl(config)
            if self._config_pool_size_key is not None:
                self._pool_size = _get_pool_size(config)
            if not self._started:
                # The semaphore was sized at construction. A pool that has not
                # started yet holds no worker, so it can be resized in place --
                # and it MUST be, or the permits stay at the constructor's width
                # while start() spawns the new, smaller worker count and admits
                # more acquires than there are workers (a QueueEmpty on the
                # extraction path). The TTL needs no arming: start() reads it.
                self._semaphore = asyncio.Semaphore(self._pool_size)
                return
            if self._idle_ttl > 0 and self._reaper_task is None:
                self._reaper_task = asyncio.create_task(self._idle_reaper())
            # Compared against the RUNNING width, not this call's delta: a width
            # change that arrived while the TTL was positive (left to the reaper)
            # must still be applied when a later write drops the TTL to zero.
            moved = _extraction_pick.stored_pick(config, self._backend_key) != self._running_pick
            if self._idle_ttl <= 0 and (self._running_width != self._pool_size or moved):
                self._resize_when_idle = True
        if self._resize_when_idle and self._in_use == 0:
            await self._maybe_scale_to_zero(force=True)

    @property
    def provider_type(self) -> str:
        return self._provider_type

    async def start(self, *, should_stop: Callable[[], BaseException | None] | None = None) -> None:
        """Spawn all workers based on configured provider."""
        async with self._start_lock:
            if self._started:
                return
            if should_stop is not None and (refusal := should_stop()) is not None:
                raise refusal
            # Read config once, off the event loop, and reuse for every worker.
            config = await asyncio.to_thread(_read_config)
            self._provider_type = _get_provider_type(config)
            # A workload-specific config key (knowledge.extraction_pool_size)
            # overrides the constructor size ONLY when the pool declares that
            # key and the operator has explicitly set it in config.
            if self._config_pool_size_key is not None:
                configured_size = _get_pool_size(config)
                explicit = self._config_pool_size_key in _section(config, "knowledge")
                if explicit and configured_size != self._pool_size:
                    self._pool_size = configured_size
            # Workload-bound effort: resolve from the config already in hand.
            if self._effort_key is not None:
                self._effort = _normalize_effort(
                    _get_workload_effort(config, self._effort_key, self._fallback_effort)
                )
            # The permit count is derived from the width the workers are spawned
            # at below, whichever path set it (constructor, config override, or a
            # tracked reload before this start), so the two cannot disagree.
            self._semaphore = asyncio.Semaphore(self._pool_size)
            self._running_width = self._pool_size
            self._running_pick = _extraction_pick.stored_pick(config, self._backend_key)
            self._idle_ttl = _get_idle_ttl(config)
            self._config = config
            try:
                for i in range(self._pool_size):
                    worker = await self._create_worker()
                    self._workers.append(worker)
                    await self._available.put(i)
            except Exception:
                for w in self._workers:
                    try:
                        await w.shutdown()
                    except Exception:
                        # One worker's failed shutdown must not stop the others' cleanup.
                        pass
                self._workers.clear()
                self._available = asyncio.Queue()
                raise
            self._in_use = 0
            self._idle_since = time.monotonic()
            self._started = True
            if self._idle_ttl > 0 and self._reaper_task is None:
                self._reaper_task = asyncio.create_task(self._idle_reaper())
            logger.info(
                "LLMPool started: %d workers, provider=%s",
                self._pool_size,
                self._provider_type,
            )

    def _session_manager(self) -> Any:
        """The gateway's session manager, or None (no getter, or it raised)."""
        if self._sessions is None:
            return None
        try:
            return self._sessions()
        except Exception:
            logger.debug("LLMPool: session manager unreadable", exc_info=True)
            return None

    async def _create_worker(self) -> Worker:
        """Create and start a new worker based on provider type.

        The tier is read HERE, per construction, rather than taken from the
        value ``start`` resolved. A pool outlives many workers -- the idle
        reaper scales it to zero and ``acquire`` builds it back up, and a
        worker that dies is replaced -- so a value stored at start became the
        tier for every worker the pool ever built, and the operator's later
        ``agent.sandbox`` edit reached none of them. The config subscription
        does not cover this: it watches the pool-size keys and the harness pick only.

        Off the loop because the read stats and may re-parse ``config.json``,
        the same reason ``start`` offloads its own read.
        """
        refused = self._spec_refusal
        if refused is not None:
            if time.monotonic() - refused[0] < SPEC_REFUSAL_COOLDOWN_SECS:
                raise KnowledgeSpecUnconfirmed(str(refused[1]))
            self._spec_refusal = None
        sandbox_mode = await asyncio.to_thread(_get_sandbox_mode)
        if is_claude_code(self._provider_type):
            worker: Worker = CCWorker(sandbox_mode=sandbox_mode)
        else:
            sessions = self._session_manager()
            acp_backend = await asyncio.to_thread(
                _get_acp_backend, sessions=sessions, pick_key=self._backend_key
            )
            if capabilities_for(acp_backend).acp_client_spawnable:
                floors = await asyncio.to_thread(_get_harness_sandbox)
                worker = AcpWorker(
                    # A chat session's rule: agent.sandbox raised to the harness's floor.
                    sandbox_mode=harness_sandbox_mode(acp_backend, sandbox_mode, floors),
                    effort=self._effort,
                    acp_backend=acp_backend,
                    backend_key=self._backend_key,
                )
            else:
                # The background runtime's (``SessionWorker``) or the pool's own KAS process.
                from kiro_crew.knowledge.llm_pool_runtime import kas_worker

                worker = kas_worker(self, sessions, acp_backend)
        try:
            await worker.start()
        except KnowledgeSpecUnconfirmed as exc:
            # Logged once per refusal window; the starts it then refuses are silent.
            logger.warning("LLMPool: %s", exc)
            self._spec_refusal = (time.monotonic(), exc)
            raise
        return worker

    async def acquire(
        self, *, should_stop: Callable[[], BaseException | None] | None = None
    ) -> tuple[int, Worker]:
        """Acquire a worker from the pool. Blocks if all busy.

        Returns (worker_index, worker). Caller must release after use.
        Transparently restarts the pool if the idle reaper scaled it to zero,
        never after shutdown().
        """
        while True:
            if self._closed:
                raise LLMPoolClosed()
            if not self._started:
                if should_stop is not None and (refusal := should_stop()) is not None:
                    raise refusal
                await self.start(should_stop=should_stop)
            await self._semaphore.acquire()
            async with self._start_lock:
                if not self._started:
                    # The idle reaper scaled the pool to zero while we were
                    # blocked on the (now-discarded) semaphore. Do NOT release
                    # the fresh semaphore that replaced it — just restart and
                    # retry. The stale permit dies with the old semaphore.
                    continue
                # A held permit guarantees a matching index is already queued
                # (release() enqueues before releasing the permit), so this
                # never blocks.
                idx = self._available.get_nowait()
                self._in_use += 1
                self._idle_since = None
                worker = self._workers[idx]

            if not worker.is_alive():
                if should_stop is not None and (refusal := should_stop()) is not None:
                    self.release(idx)
                    raise refusal
                logger.warning("LLMPool: worker %d dead, replacing", idx)
                try:
                    await worker.shutdown()
                except Exception:
                    # A replacement is created below whatever the dead worker's shutdown does.
                    pass
                try:
                    new_worker = await self._create_worker()
                except Exception:
                    self.release(idx)
                    raise
                async with self._start_lock:
                    if self._started and idx < len(self._workers):
                        self._workers[idx] = new_worker
                        worker = new_worker
                        replaced = True
                    else:
                        replaced = False
                if not replaced:
                    # Pool was shut down / scaled to zero while we respawned.
                    # Discard the fresh worker and restart; the stale permit
                    # dies with the old semaphore (as in the reaped path above).
                    try:
                        await new_worker.shutdown()
                    except Exception:
                        # The fresh worker is discarded either way.
                        pass
                    continue

            return idx, worker

    def release(self, idx: int) -> None:
        """Return a worker to the pool and track the idle transition.

        Enqueues the index BEFORE releasing the semaphore so a held permit
        always implies an available index (acquire relies on this invariant).
        """
        self._available.put_nowait(idx)
        if self._in_use > 0:
            self._in_use -= 1
        if self._in_use == 0:
            self._idle_since = time.monotonic()
            if self._resize_when_idle:
                # A width or pick change waiting on a zero-TTL pool: recycle now that
                # nothing is in flight, so the next acquire spawns the new width.
                task = asyncio.get_running_loop().create_task(self._maybe_scale_to_zero(force=True))
                _BACKGROUND_TASKS.add(task)
                task.add_done_callback(_BACKGROUND_TASKS.discard)
        self._semaphore.release()

    async def _idle_reaper(self) -> None:
        """Scale the pool to zero after it sits fully idle past the TTL.

        Runs while the pool is started; exits once it scales the pool to zero
        (a fresh reaper is created by the next start()) or the pool is shut
        down. Cancelled by shutdown().
        """
        ttl = self._idle_ttl
        interval = min(ttl, 30.0) if ttl > 0 else 30.0
        while True:
            await asyncio.sleep(interval)
            if await self._maybe_scale_to_zero():
                return

    async def _maybe_scale_to_zero(self, *, force: bool = False) -> bool:
        """Shut down all workers iff the pool is fully idle past the TTL.

        With *force* the TTL and idle-age checks are skipped: the pool is recycled
        as soon as nothing is in flight, which is how a pending width change
        reaches a pool that has no idle TTL to bring it to this boundary.

        Returns True if the pool was reaped (or is already gone) — the caller
        (the reaper) should then exit. Returns False to keep polling. The
        worker teardown happens after the pool state is swapped out under the
        lock, so a concurrent acquire() observes ``_started is False`` and
        cleanly restarts rather than racing a half-torn-down pool.
        """
        async with self._start_lock:
            if not self._started:
                self._resize_when_idle = False
                return True
            if self._in_use != 0:
                return False
            if not force:
                if self._idle_ttl <= 0 or self._idle_since is None:
                    return False
                if (time.monotonic() - self._idle_since) < self._idle_ttl:
                    return False
            self._resize_when_idle = False
            workers = self._workers
            self._workers = []
            self._available = asyncio.Queue()
            self._semaphore = asyncio.Semaphore(self._pool_size)
            self._started = False
            self._in_use = 0
            self._idle_since = None
            self._reaper_task = None
            # Keep the workers visible to shutdown() so a concurrent shutdown()
            # that cancels us mid-teardown can still drain them.
            self._reaping_workers = workers

        try:
            await _stop_workers(workers)
        except asyncio.CancelledError:
            # shutdown() cancelled us mid-teardown; leave _reaping_workers set
            # so shutdown() drains the survivors, then finish cancelling.
            raise
        else:
            self._reaping_workers = None
        logger.info(
            "LLMPool: scaled to zero after %.0fs idle (%d workers freed)",
            self._idle_ttl,
            len(workers),
        )
        return True

    async def send(
        self,
        prompt: str,
        timeout: float = DEFAULT_TIMEOUT,
        *,
        should_stop: Callable[[], BaseException | None] | None = None,
    ) -> str:
        """Convenience: acquire a worker, send prompt, release, return response."""
        idx, worker = await self.acquire(should_stop=should_stop)
        if should_stop is not None and (refusal := should_stop()) is not None:
            self.release(idx)
            raise refusal
        try:
            return await worker.send_message(prompt, timeout=timeout)
        except KnowledgeSpecUnconfirmed as exc:
            # A worker can be refused mid-call (KAS judges each session); start the
            # same cooldown a refused start does, so the next acquire spawns nothing.
            if self._spec_refusal is None:
                logger.warning("LLMPool: %s", exc)
                self._spec_refusal = (time.monotonic(), exc)
            raise
        except Exception as exc:
            if self._closed:
                raise LLMPoolClosed() from exc
            raise
        finally:
            try:
                await self._maybe_recycle(idx, worker)
            finally:
                self.release(idx)

    # When a checked-out worker's conversation is dropped: ``kiro_crew.knowledge.llm_pool_reset``.
    _maybe_recycle = _worker_reset.maybe_recycle

    async def send_batch(self, prompts: list[str], timeout: float = DEFAULT_TIMEOUT) -> list[str]:
        """Send multiple prompts concurrently, bounded by pool size.

        Returns responses in same order as prompts.
        """
        if not prompts:
            return []

        results: list[str] = [""] * len(prompts)
        refused: list[BaseException] = []

        async def _do_one(idx: int, prompt: str) -> None:
            if refused:
                raise refused[0]
            try:
                results[idx] = await self.send(
                    prompt, timeout=timeout, should_stop=lambda: refused[0] if refused else None
                )
            except (KnowledgeHarnessUnavailable, KnowledgeSpecUnconfirmed, LLMPoolClosed) as exc:
                # Not a failed item: no prompt in the batch can run, and an empty
                # reply would let the ingest commit a document with no extraction.
                # gather raises the first one at once; queued items stop on it at
                # their next checkpoint, and turns already sent finish and release
                # their worker in send()'s finally. Nothing is cancelled.
                if not refused:
                    refused.append(exc)
                raise
            except Exception as e:
                logger.warning("LLMPool: batch item %d failed: %s", idx, e)
                results[idx] = ""

        tasks = [asyncio.ensure_future(_do_one(i, p)) for i, p in enumerate(prompts)]
        for task in tasks:
            # The items outlive a raised gather; retrieve each one's exception so
            # asyncio never logs it as unretrieved.
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
        await asyncio.gather(*tasks)
        return results

    async def shutdown(self) -> None:
        """Destroy all workers and stop the idle reaper; the pool stays closed."""
        self._closed = True
        task = self._reaper_task
        self._reaper_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 - reaper is being torn down
                pass
        # Swap state out under the lock (mirrors _maybe_scale_to_zero) so a
        # concurrent acquire() observes _started is False rather than racing a
        # half-cleared pool. Also drain any workers a just-cancelled reaper
        # abandoned mid-teardown (stashed on _reaping_workers).
        async with self._start_lock:
            workers = list(self._workers)
            if self._reaping_workers:
                workers.extend(self._reaping_workers)
            self._workers.clear()
            self._reaping_workers = None
            self._started = False
            self._in_use = 0
            self._idle_since = None
        await _stop_workers(workers)
        logger.info("LLMPool: all workers shut down")

    async def __aenter__(self) -> "LLMPool":
        await self.start()
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.shutdown()
