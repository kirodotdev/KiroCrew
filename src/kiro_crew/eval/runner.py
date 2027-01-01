"""Multi-session evaluation runner.

Runs scenarios against a KiroCrew instance, capturing responses and
scoring assertions. Each scenario gets a fresh memory directory with
optional profile seeding.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from contextlib import ExitStack, closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kiro_crew.agent_sdk import harness_id_tool_name, mcp_call_arguments
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    STOP_REASON_REFUSAL,
    RefusalHopText,
    classify_stop_reason,
)
from kiro_crew.channel_spec_hooks import SessionSpecGate
from kiro_crew.constants import DENY_CAUSE_POLICY, DENY_CAUSE_SURFACE_POLICY
from kiro_crew.deny_notice import host_reject_kwargs
from kiro_crew.eval.scenario import (
    Assertion,
    AssertionType,
    Scenario,
    SeedProfile,
    Session,
    ToolCall,
    Turn,
)
from kiro_crew.llm_helpers import _steer_host_deny, provider_model_pin_refused
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE
from kiro_crew.messaging.alternation_echo import drop_echo
from kiro_crew.permission_floor import (
    OUTCOME_PENDING_APPROVAL,
    OUTCOME_REJECTED_TRANSPORT_FLOOR,
    refusal_for,
)
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    LLMProvider,
)
from kiro_crew.sel import sel
from kiro_crew.skills import SkillsLoader
from kiro_crew.terminal_safe import safe_terminal_line

logger = logging.getLogger(__name__)


class ModelNotOffered(RuntimeError):
    """A session refused, at start, the model the run asked for, so it would run on the default.

    Scoring that session would credit the default with the named model's results,
    so the run stops before the first turn instead.
    """

    def __init__(self, model: str) -> None:
        super().__init__(f"{model} is not a model this backend offers")


#: What the model is told when the eval harness refuses a tool it does not know
#: to be read-only. The eval SURFACE refuses the call -- nothing about the call
#: itself was judged -- so the reason says what this surface permits, which is
#: what the surface-policy notice tells the model to read.
_EVAL_UNSAFE_TOOL_REASON = (
    "the eval harness runs tools read-only: only known read-only APIs and "
    "filesystem reads of non-sensitive paths are approved here, so every other "
    "tool call is refused"
)
#: The harness's own path check judged the call itself (a policy verdict).
#: "sensitive credential path" is the fixed wording ``deny_guidance`` keys the
#: secret-file remediation off, the same class the hook gate's own refusal
#: lands in, so the model gets the same guidance either way.
_EVAL_SENSITIVE_PATH_REASON = (
    "the eval harness refused this filesystem call: it accesses a sensitive credential path"
)
_EVAL_NO_PATH_REASON = (
    "the eval harness refused this filesystem call: no target path could be read "
    "from its input, and a filesystem call is only approved on a path the harness "
    "can check"
)


# ── Result types ──

#: A result's status. SKIP is a turn, session or scenario that defined assertions and
#: checked none (judge assertions without ``--judge``): nothing was shown to pass.
STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_SKIP = "SKIP"
#: Why a turn's assertions read FAIL when the turn raised before it could be checked.
TURN_ERRORED_NOTE = "the turn errored"
#: The same, when the backend cut the turn before the model finished its answer.
TURN_CUT_NOTE = "the turn did not finish"
#: The longest turn error a report or summary shows.
_ERROR_CHARS = 200


def _cut_error(stop_reason: str, no_result: bool) -> str:
    """The error of a turn that ended at *stop_reason*, or "" when the model finished it.

    A refusal is the model's own answer, so it is graded like any other. With *no_result*
    Kiro Crew made the completion itself, so its stop reason is no proof of a finish.
    """
    if no_result:
        return f"{TURN_CUT_NOTE} (the backend sent no result)"
    if stop_reason == STOP_REASON_REFUSAL or classify_stop_reason(stop_reason).is_success:
        return ""
    return f"{TURN_CUT_NOTE} (stop reason: {stop_reason})"


def results_status(turns: list[TurnResult]) -> str:
    """FAIL when a turn errored or an assertion failed; SKIP when nothing was checked
    but something was left out; PASS otherwise (a turn with no assertions passes)."""
    if any(t.error or not all(ok for _, ok in t.assertion_results) for t in turns):
        return STATUS_FAIL
    if any(t.not_run for t in turns) and not any(t.assertion_results for t in turns):
        return STATUS_SKIP
    return STATUS_PASS


@dataclass
class TurnResult:
    """Result of a single turn."""

    user_message: str
    agent_response: str
    tool_calls: list[str] = field(default_factory=list)
    #: The same calls with their server and arguments, which the tool assertions read.
    tool_call_records: list[ToolCall] = field(default_factory=list)
    assertion_results: list[tuple[Assertion, bool]] = field(default_factory=list)
    #: One entry per ``assertion_results`` entry: why a tool assertion failed when the
    #: turn's calls could not show the answer, else "".
    assertion_notes: list[str] = field(default_factory=list)
    elapsed_secs: float = 0.0
    #: Why the turn could not be graded: it raised, or it was cut before it finished.
    error: str = ""
    #: Assertions the turn defined but did not check: ``judge`` ones without ``--judge``.
    not_run: int = 0

    @property
    def status(self) -> str:
        return results_status([self])

    @property
    def passed(self) -> bool:
        return self.status == STATUS_PASS


@dataclass
class SessionResult:
    """Result of a single session."""

    name: str
    turns: list[TurnResult] = field(default_factory=list)

    @property
    def status(self) -> str:
        return results_status(self.turns)

    @property
    def passed(self) -> bool:
        return self.status == STATUS_PASS


@dataclass
class ScenarioResult:
    """Result of a complete scenario."""

    name: str
    description: str = ""
    dimensions: list[str] = field(default_factory=list)
    sessions: list[SessionResult] = field(default_factory=list)
    elapsed_secs: float = 0.0
    consolidation_failures: int = 0
    #: The config key that kept a session's rows unconsolidated because automatic
    #: memory writes are off (``memory.persistence_enabled`` or
    #: ``memory.writes_enabled``); empty when they are on.
    memory_writes_off: str = ""
    #: How many runs this result folds together (``merge_repeats``) and how many of
    #: them passed; ``passed`` is then true only when every run did (pass^k).
    runs: int = 1
    runs_passed: int = 0
    #: Each ``seed.lesson_writes`` write in order: ``id``, ``outcome``, ``retired``. Else ``None``.
    seed_writes: list[dict[str, Any]] | None = None

    @property
    def status(self) -> str:
        return results_status([t for s in self.sessions for t in s.turns])

    @property
    def passed(self) -> bool:
        return self.status == STATUS_PASS

    @property
    def not_run(self) -> int:
        return sum(t.not_run for s in self.sessions for t in s.turns)

    @property
    def total_assertions(self) -> int:
        return sum(len(t.assertion_results) for s in self.sessions for t in s.turns)

    @property
    def passed_assertions(self) -> int:
        return sum(
            1 for s in self.sessions for t in s.turns for _, ok in t.assertion_results if ok
        )

    @property
    def turn_errors(self) -> list[str]:
        """One printable line per turn that errored or was cut, naming its session."""
        return [
            f"{_printed(str(s.name))} turn {n}: {_printed(t.error)[:_ERROR_CHARS]}"
            for s in self.sessions
            for n, t in enumerate(s.turns, start=1)
            if t.error
        ]

    def summary(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "passed": self.passed,
            "assertions": f"{self.passed_assertions}/{self.total_assertions}",
            "sessions": len(self.sessions) // self.runs,
            "elapsed_secs": round(self.elapsed_secs, 2),
            "dimensions": self.dimensions,
        }
        if self.not_run:
            data["not_run"] = self.not_run
        if self.status == STATUS_SKIP:
            data["not_evaluated"] = True
        if errors := self.turn_errors:
            data["turn_errors"] = errors
        if self.runs > 1:
            data["runs"] = self.runs
            data["runs_passed"] = self.runs_passed
        if self.seed_writes is not None:
            data["seed_writes"] = [
                {**w, "id": _redacted(w["id"]), "retired": [_redacted(n) for n in w["retired"]]}
                for w in self.seed_writes
            ]
        return data


def merge_repeats(rounds: list[list[ScenarioResult]]) -> list[ScenarioResult]:
    """Fold several runs of the same scenarios into one result per scenario.

    *rounds* holds one result list per run, in the same scenario order. A merged
    scenario passes only when every run of it passed (pass^k), so one flaky run
    fails the scenario. Its sessions are the runs' sessions in order, each renamed
    ``run i: <name>``; the turn results are shared with the inputs, not copied.
    """

    merged: list[ScenarioResult] = []
    for runs in zip(*rounds):
        first = runs[0]
        merged.append(
            ScenarioResult(
                name=first.name,
                description=first.description,
                dimensions=first.dimensions,
                sessions=[
                    SessionResult(name=f"run {i}: {sr.name}", turns=sr.turns)
                    for i, run in enumerate(runs, start=1)
                    for sr in run.sessions
                ],
                elapsed_secs=sum(r.elapsed_secs for r in runs),
                consolidation_failures=sum(r.consolidation_failures for r in runs),
                memory_writes_off=next(
                    (r.memory_writes_off for r in runs if r.memory_writes_off), ""
                ),
                runs=len(runs),
                runs_passed=sum(1 for r in runs if r.passed),
                seed_writes=first.seed_writes,
            )
        )
    return merged


# ── Per-dimension scoring ──


def score_by_dimension(results: list[ScenarioResult]) -> dict[str, dict[str, Any]]:
    """Aggregate pass rates per evaluation dimension across scenarios.

    Scores at the scenario pass/fail level per dimension to avoid
    double-counting assertions when a scenario declares multiple dimensions.

    Returns a dict like:
        {"memory_recall": {"total": 5, "passed": 4, "rate": 0.8}, ...}
    """
    dim_stats: dict[str, dict[str, int]] = {}
    for r in results:
        if r.status == STATUS_SKIP:
            # Nothing in it was checked, so it is neither a pass nor a failure of the dimension.
            continue
        for dim in r.dimensions:
            stats = dim_stats.setdefault(dim, {"total": 0, "passed": 0})
            stats["total"] += 1
            stats["passed"] += int(r.passed)

    # Every entry is created by the loop above and immediately counted, so `total`
    # is at least 1 for each key and the division needs no zero guard.
    return {
        dim: {
            "total": s["total"],
            "passed": s["passed"],
            "rate": round(s["passed"] / s["total"], 3),
        }
        for dim, s in dim_stats.items()
    }


# ── Tool calls ──

#: What the report prints for a call no frame named.
UNNAMED_TOOL_LABEL = "(unnamed tool)"


def _event_identity(event: Any) -> tuple[str, str]:
    """``(tool, server)`` from fields the adapter wrote, never a title; ``tool`` is "" when
    none names it. An event that sets ``text`` is named by it, as a scripted one is.

    A harness id names the tool its backend states (``claude#Read``), or an MCP tool as
    ``@server/tool`` (opencode). Several splits (``|``) or claude's fused ``mcp__s__t``
    name no single tool.
    """
    name = event.text or event.tool_name
    server = event.mcp_server_name or ""
    stated = "" if name else harness_id_tool_name(event.harness_tool_id)
    if "|" in stated or stated.startswith("mcp__"):
        stated = ""
    if stated.startswith("@") and "/" in stated:
        stated_server, _, stated = stated[1:].partition("/")
        server = server or stated_server
    return name or stated, server


def _states_params(event: Any) -> bool:
    """Whether the event carries raw arguments, not the ``{}`` a call opens with."""
    return isinstance(event.raw_tool_params, dict) and bool(event.raw_tool_params)


@dataclass
class _OpenCall:
    """One call while its turn streams: ``name`` is "" until a frame names it, and
    ``source`` is the latest event that stated its arguments."""

    name: str
    server: str
    source: Any = None

    def record(self) -> ToolCall:
        args = None
        if self.source is not None:
            # An MCP call's transport envelope is unwrapped only when it names this call.
            args = (
                mcp_call_arguments(self.source, self.server, self.name)
                if self.name and self.server
                else self.source.raw_tool_params
            )
        return ToolCall(self.name or None, self.server, args)


class _TurnCalls:
    """The tool calls one turn made, in order. A ``tool_call_update`` or permission request
    with the same ``tool_call_id`` refines its call in place, never adding one."""

    def __init__(self) -> None:
        self._calls: list[_OpenCall] = []
        self._by_id: dict[str, _OpenCall] = {}

    def add(self, event: Any) -> str:
        """Record a ``tool_call`` event; return the name it states, "" when none."""
        call = _OpenCall(*_event_identity(event), event if _states_params(event) else None)
        self._calls.append(call)
        if event.tool_call_id:
            self._by_id[event.tool_call_id] = call
        return call.name

    def refine(self, event: Any) -> None:
        call = self._by_id.get(event.tool_call_id) if event.tool_call_id else None
        if call is None:
            return
        if not call.name:
            name, server = _event_identity(event)
            if name:
                call.name, call.server = name, call.server or server
        # An update restates the whole input as streamed so far, so the latest one wins.
        latest = event.kind == EVENT_TOOL_CALL_UPDATE or call.source is None
        if latest and _states_params(event):
            call.source = event

    def records(self) -> list[ToolCall]:
        return [call.record() for call in self._calls]


def _redacted(text: str) -> str:
    """*text* without credentials or exfiltration URLs, as the parsers treat a title."""
    from kiro_crew.security import redact

    return redact(text) if text else ""


def _printed(text: str) -> str:
    """*text* as the report prints it: redacted, one line, no terminal controls, and
    redacted again as rendered. The renderer drops a carriage return or a NUL, which
    the scan reads as content, so what stood on its two sides is one text after it."""
    return _redacted(safe_terminal_line(_redacted(text)))


def _tool_label(name: str) -> str:
    """A tool name as the report prints it (:func:`_printed`), or the placeholder."""
    return _printed(name) if name else UNNAMED_TOOL_LABEL


# ── Tool permission ──


def _check_fs_tool_target(raw: str) -> tuple[str, bool]:
    """Canonicalise a filesystem tool's target path and say whether it is sensitive.

    Both steps touch the filesystem (``resolve()`` walks symlinks, and so does the
    sensitive-path check), so ``EvalRunner._run_turn`` runs this with
    ``asyncio.to_thread``: the runner drives several scenario sessions on one loop.
    """
    from kiro_crew.security import is_sensitive_path

    resolved = str(Path(raw).expanduser().resolve())
    return resolved, is_sensitive_path(resolved)


# ── Profile seeding ──


def _seed_profile(ws: Path, seed: SeedProfile) -> list[dict[str, Any]] | None:
    """Write seed profile data into the workspace memory directory, ``lesson_writes`` through the
    lesson store. Returns its ``seed_writes`` (a retired non-entry by its rule) or ``None``."""
    memory = MemoryStore(workspace=ws)
    memory.init()
    if seed.preferences:
        memory.write_preferences(seed.preferences)
    if seed.projects:
        memory.write_projects(seed.projects)
    if seed.lessons:
        lessons_file = ws / "lessons.jsonl"
        with lessons_file.open("a", encoding="utf-8") as f:
            for rule in seed.lessons:
                entry = {"ts": "seed", "rule": rule, "category": "knowledge"}
                f.write(json.dumps(entry) + "\n")
    if seed.lesson_writes is None:
        return None
    from kiro_crew.eval.bench.lesson_effect import write_in_order
    from kiro_crew.vector_memory import VectorMemoryStore

    # Closed before the run opens the same file for its sessions.
    with closing(VectorMemoryStore(db_path=ws / "vector_memory.db")) as store:
        store.init()
        written = write_in_order(store.write_lesson, seed.lesson_writes)
    rule_of = {entry["id"]: entry["rule"] for entry in seed.lesson_writes}
    rows: list[dict[str, Any]] = []
    stored_by: dict[str, str] = {}  # each rule the store took as a new row, and its entry
    for name, result in written.items():
        retired = [stored_by.get(rule, rule) for rule in result.superseded]
        rows.append({"id": name, "outcome": result.outcome.value, "retired": retired})
        if result.outcome.value == "inserted" and name in rule_of:
            stored_by[rule_of[name].strip()] = name
    return rows


def _memory_writes_off_key() -> str:
    """The config key that turned automatic memory writes off, or ``""``.

    The consolidation pass refuses every span while it is off, which is the
    person's own setting, not a failed pass. Reads the config, so call it in a
    worker thread.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.memory_sections import memory_writes_off_key

    return memory_writes_off_key(KiroCrewConfig.load().memory) or ""


# ── Runner ──


ProviderFactory = Callable[[str], LLMProvider]

# Tools considered safe to auto-approve during eval (read-only).
# Fully-qualified names use exact match; ambiguous short names require
# additional path validation before approval.
# Compared as the server spells them, unfolded: a server's ``workspacesearch`` is
# another tool.
_SAFE_TOOL_EXACT: frozenset[str] = frozenset({"WorkspaceSearch"})
# The one MCP server the exact names are served by: a same-named tool on any other
# server is not the read this list approves.
_SAFE_TOOL_EXACT_SERVER = "builder-mcp"

_SAFE_TOOL_PREFIXES_FS: tuple[str, ...] = tuple(
    s.lower()
    for s in (
        "read_file",
        "search_workspace",
        "grep",
        "glob",
        "head",
        "tail",
    )
)

_SAFE_TOOL_PREFIXES_API: tuple[str, ...] = tuple(
    s.lower()
    for s in (
        "read_internal",
        "describe",
        "introspect",
        "web_search",
        "aws___search_documentation",
        "aws___read_documentation",
        "aws___recommend",
        "aws___list_regions",
        "aws___get_regional_availability",
    )
)


@dataclass
class EvalRunner:
    """Runs multi-session evaluation scenarios.

    Args:
        provider_factory: Callable that creates an LLMProvider for a session key.
            Signature: (session_key: str) -> LLMProvider
        workspace_dir: Optional base dir for memory. A temp dir is used if None.
        provider_kwargs: Extra keyword arguments passed to the factory for every
            scenario session. The memory-consolidation sessions do not get them.
    """

    provider_factory: ProviderFactory
    workspace_dir: Path | None = None
    judge_enabled: bool = False
    #: Extra keyword arguments for every scenario session's provider (for example
    #: ``agent`` and ``model_override``). Empty by default, so a factory that takes
    #: only a session key is called exactly as before.
    provider_kwargs: dict[str, Any] = field(default_factory=dict)
    #: The agent the permission gate judges each scenario session's calls as. Set
    #: to the agent ``provider_kwargs`` runs the sessions as, so that agent's own
    #: governance profile applies; empty judges them as the default agent.
    gate_agent: str = ""
    #: The model the run was asked for (``kirocrew eval --model``), or ``""`` for none
    #: and for ``auto``. A scenario session that refuses it at start stops the run
    #: (``ModelNotOffered``); a pin the caller did not ask for (the configured default,
    #: a crew member's own, kiro-cli's inherited default) is not judged here.
    requested_model: str = ""

    async def run_scenario(self, scenario: Scenario) -> ScenarioResult:
        """Run a single scenario with fresh state.

        Note: Not safe for concurrent use — mutates ``os.environ`` to set
        ``KIROCREW_WORKSPACE`` for the duration of the run.
        """
        if self.workspace_dir:
            return await self._run_scenario_in(self.workspace_dir, scenario)

        with tempfile.TemporaryDirectory(prefix="kirocrew_eval_") as tmp:
            return await self._run_scenario_in(Path(tmp), scenario)

    async def _run_scenario_in(self, ws: Path, scenario: Scenario) -> ScenarioResult:
        """Run scenario inside *ws*, wiring the memory loop between sessions."""
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.context import ContextBuilder
        from kiro_crew.eval.bench.lesson_budget import _reads_in_process
        from kiro_crew.history import ConversationLog, HistoryConsolidator
        from kiro_crew.history_consolidation import _cursor_moved
        from kiro_crew.learn import LessonStore
        from kiro_crew.session import SessionManager
        from kiro_crew.vector_memory import VectorMemoryStore

        config = KiroCrewConfig.load()
        memory = MemoryStore(workspace=ws)
        await asyncio.to_thread(memory.init)

        seed_writes = None  # what the seed's lesson writes did, for a seed with the field
        if scenario.seed:
            seed_writes = await asyncio.to_thread(_seed_profile, ws, scenario.seed)

        # Set env so providers share the same memory directory
        # NOTE: os.environ mutation is process-global — not safe for concurrent runs.
        old_ws = os.environ.get("KIROCREW_WORKSPACE")
        os.environ["KIROCREW_WORKSPACE"] = str(ws)

        session_mgr = None
        vector_store = None
        in_process = ExitStack()
        skills = None
        try:
            # Memory-loop components
            conv_log = ConversationLog(base_dir=ws)
            conv_log.init()
            lesson_store = LessonStore(base_dir=ws)
            vector_store = VectorMemoryStore(db_path=ws / "vector_memory.db")
            # Off the loop: init() tightens the DB and its sidecars to
            # owner-only — blocking file IO alongside the sqlite connect and
            # migrations (the Windows lockdown itself is now in-process).
            # This runs once per scenario, so a synchronous call would stall
            # the loop on every one.
            await asyncio.to_thread(vector_store.init)
            if seed_writes is not None:
                # The prompts read that store, in this process only, until the workspace is left.
                in_process.enter_context(_reads_in_process())
                memory.vector_store = vector_store

            # Wrap provider factory so all sessions share the same workspace root
            # (default factory creates per-session subdirs, which isolates memory)
            def shared_ws_factory(session_key: str, **kwargs: Any) -> LLMProvider:
                from kiro_crew.providers.acp import AcpProvider

                provider = self.provider_factory(session_key, **kwargs)
                if isinstance(provider, AcpProvider):
                    # Access private attribute directly to avoid modifying core provider
                    # files. TODO: add set_workspace() to AcpProvider.
                    if not (hasattr(provider, "_client") and hasattr(provider._client, "_work_dir")):
                        raise RuntimeError(
                            "AcpProvider internals changed — eval workspace override broken"
                        )
                    provider._client._work_dir = ws
                else:
                    logger.warning(
                        "Cannot override workspace for %s provider; "
                        "cross-session memory may not work.",
                        type(provider).__name__,
                    )
                return provider

            # SessionManager uses shared_ws_factory so consolidation sessions
            # also target the shared workspace.
            session_mgr = SessionManager(config, shared_ws_factory)
            await session_mgr.start_pool()

            consolidator = HistoryConsolidator(
                log=conv_log,
                memory=memory,
                sessions=session_mgr,
                lesson_store=lesson_store,
                vector_store=vector_store,
            )

            # Built in a worker thread (the constructor resolves every
            # `skills.extra_paths` root, which blocks on a slow or network
            # mount) and without the builtin sync: eval runs standalone with no
            # gateway to own it, so run the explicit seam in a worker thread
            # too (mirrors gateway startup). The loader targets a scenario-local
            # skills dir: eval must never write quarantines into the user's
            # real skills home, and a self-contained dir keeps scenarios
            # reproducible across machines. A failed sync must not fail the
            # scenario before it runs.
            skills = await asyncio.to_thread(
                lambda: SkillsLoader(skills_path=ws / "skills", install_builtins=False)
            )
            try:
                await asyncio.to_thread(skills.sync_builtins)
            except Exception:
                logger.warning(
                    "builtin-skill sync failed; continuing without synced "
                    "builtins", exc_info=True,
                )
            ctx_builder = ContextBuilder(
                memory=memory,
                lessons=lesson_store,
                skills=skills,
                conversation_log=conv_log,
            )

            result = ScenarioResult(
                name=scenario.name,
                description=scenario.description,
                dimensions=scenario.dimensions,
                seed_writes=seed_writes,
            )
            t0 = time.monotonic()

            for idx, session_def in enumerate(scenario.sessions):
                session_result = await self._run_session(
                    session_def, ws,
                    provider_factory=shared_ws_factory,
                    ctx_builder=ctx_builder if idx > 0 or seed_writes is not None else None,
                    ranked=seed_writes is not None,
                )
                result.sessions.append(session_result)

                # Persist turns into ConversationLog and consolidate before the next session
                log_key = f"eval_{session_def.name}"

                def _log_turns(key: str = log_key, turns: list = session_result.turns) -> None:
                    for turn in turns:
                        conv_log.append(key, "user", turn.user_message)
                        conv_log.append(key, "assistant", turn.agent_response)

                # Off the loop: an append takes the transcript's file lock, which on
                # the loop is one non-blocking try and a refusal in strict mode.
                # Awaited, so the pass below reads every row.
                await asyncio.to_thread(_log_turns)
                if idx == len(scenario.sessions) - 1:
                    # The memory loop runs between sessions: no later session reads
                    # what a pass after the last one would learn, so it is not billed
                    # and cannot be reported as memory a session missed.
                    continue
                try:
                    # Use _consolidate directly instead of maybe_consolidate because
                    # eval sessions are short (1-7 turns) and won't exceed the
                    # message threshold that maybe_consolidate checks. We need to
                    # force consolidation so cross-session memory is available.
                    # TODO: This bypasses offset tracking — use
                    # maybe_consolidate(log_key, force=True) when that API is
                    # available.
                    _, _, before = await asyncio.to_thread(consolidator._history_position, log_key)
                    # Read before the pass: the pass refuses while it is off, so a
                    # switch turned off mid-pass is not taken as its cause.
                    writes_off = await asyncio.to_thread(_memory_writes_off_key)
                    await consolidator._consolidate(log_key, include_history=True)
                    # A refused pass, or one whose extraction turn failed (an
                    # unusable or empty reply, a turn that raised inside the
                    # stream), returns normally without moving the consolidation
                    # cursor, so the next session gets no memory of these rows. A
                    # pass that moved it consolidated one budget-sized chunk.
                    left, _, after = await asyncio.to_thread(
                        consolidator._history_position, log_key
                    )
                    if left and not _cursor_moved(before, after):
                        if writes_off:
                            result.memory_writes_off = writes_off
                        else:
                            logger.warning(
                                "Consolidation left %d message(s) of %s unconsolidated",
                                left,
                                safe_terminal_line(log_key),
                            )
                            result.consolidation_failures += 1
                except Exception:
                    logger.warning(
                        "Consolidation failed for %s", safe_terminal_line(log_key), exc_info=True
                    )
                    result.consolidation_failures += 1
        finally:
            if session_mgr:
                await session_mgr.close_all()
            if vector_store:
                await asyncio.to_thread(vector_store.close)
            if skills:
                await asyncio.to_thread(skills.close)
            if old_ws is None:
                os.environ.pop("KIROCREW_WORKSPACE", None)
            else:
                os.environ["KIROCREW_WORKSPACE"] = old_ws
            in_process.close()

        result.elapsed_secs = time.monotonic() - t0
        return result

    async def run_scenarios(self, scenarios: list[Scenario]) -> list[ScenarioResult]:
        """Run multiple scenarios sequentially."""
        results = []
        for scenario in scenarios:
            result = await self.run_scenario(scenario)
            results.append(result)
            status = result.status
            # A log line reaches the console with `-v`, and scenario text can come from a
            # file someone else wrote: every value is shown through `safe_terminal_line`.
            logger.info(
                "%s %s — %s/%s assertions",
                status,
                safe_terminal_line(result.name),
                result.passed_assertions,
                result.total_assertions,
            )
        return results

    async def _run_session(
        self,
        session_def: Session,
        ws: Path,
        *,
        provider_factory: ProviderFactory | None = None,
        ctx_builder: Any = None,
        ranked: bool = False,
    ) -> SessionResult:
        """Run a single session — create provider, send turns, tear down."""
        factory = provider_factory or self.provider_factory
        session_key = f"eval_{session_def.name}_{time.monotonic_ns()}"
        provider = factory(session_key, **self.provider_kwargs)
        await provider.start()
        if self.requested_model and provider_model_pin_refused(provider):
            # The session stays on the backend default and says nothing; every
            # turn from here would be scored as the model that was asked for.
            await provider.shutdown()
            raise ModelNotOffered(self.requested_model)

        session_result = SessionResult(name=session_def.name)
        try:
            # Build memory context once, for the first turn; *ranked* ranks it by that turn.
            memory_context = ""
            if ctx_builder is not None:
                leading = session_def.turns[:1] if ranked else []
                memory_context = await asyncio.to_thread(
                    ctx_builder.build_session_context,
                    session_key=session_key,
                    memory_store=DEFAULT_MEMORY_STORE,
                    **{"query_text": turn.user for turn in leading},
                )

            for i, turn_def in enumerate(session_def.turns):
                # Prepend memory context to the session's first turn
                effective_turn = turn_def
                if i == 0 and memory_context:
                    effective_turn = Turn(
                        user=memory_context + turn_def.user,
                        assertions=turn_def.assertions,
                    )
                try:
                    turn_result = await self._run_turn(provider, effective_turn, session_key)
                    # Store the original user message for reporting (not the context-injected one)
                    turn_result.user_message = turn_def.user
                except Exception as exc:
                    logger.warning(
                        "Turn failed in %s: %s",
                        safe_terminal_line(session_def.name),
                        safe_terminal_line(str(exc)),
                    )
                    # Every assertion the turn would have checked counts as failed, so
                    # its scenario's score falls and a baseline comparison sees it.
                    checked, not_run = self._checked(turn_def.assertions)
                    turn_result = TurnResult(
                        user_message=turn_def.user,
                        agent_response="",
                        assertion_results=[(a, False) for a in checked],
                        assertion_notes=[TURN_ERRORED_NOTE] * len(checked),
                        error=str(exc),
                        not_run=not_run,
                    )
                session_result.turns.append(turn_result)
        finally:
            await provider.shutdown()

        return session_result

    def _checked(self, assertions: list[Assertion]) -> tuple[list[Assertion], int]:
        """The assertions this run checks, and how many it leaves out (judge ones
        without ``--judge``)."""
        checked = [a for a in assertions if self.judge_enabled or a.type != AssertionType.JUDGE]
        return checked, len(assertions) - len(checked)

    @staticmethod
    def _classify_safe_tool(event: Any) -> str:
        """Classify a tool permission request. Returns 'exact', 'prefix_fs', 'prefix_api', or 'unsafe'.

        Keys on the adapter-stamped identity (``mcp_identity_trusted``, ``tool_name``,
        ``mcp_server_name``), never on ``event.title``, which the model writes.  No
        trusted identity is 'unsafe' (fail closed).  An exact name matches only on
        ``_SAFE_TOOL_EXACT_SERVER``, and the prefixes match only a built-in: a tool
        name is chosen by whichever server serves it, so a served ``read_file`` or
        ``describe_x`` is not the read these lists mean.
        """
        if not event.mcp_identity_trusted:
            return "unsafe"
        stated = event.tool_name or ""
        tool_name = stated.strip().lower()
        if not tool_name:
            return "unsafe"
        server = event.mcp_server_name or ""

        if stated in _SAFE_TOOL_EXACT and server == _SAFE_TOOL_EXACT_SERVER:
            return "exact"
        if server:
            return "unsafe"
        if any(tool_name.startswith(p) for p in _SAFE_TOOL_PREFIXES_FS):
            return "prefix_fs"
        if any(tool_name.startswith(p) for p in _SAFE_TOOL_PREFIXES_API):
            return "prefix_api"
        return "unsafe"

    @staticmethod
    def _extract_path_from_input(tool_input: str) -> str:
        """Try to extract a file path from tool_input (JSON or plain text)."""
        if not tool_input:
            return ""
        try:
            data = json.loads(tool_input)
            if isinstance(data, dict):
                return data.get("path", "") or data.get("file", "") or data.get("target", "")
        except (json.JSONDecodeError, TypeError):
            pass
        # Fallback: look for path-like patterns
        for token in tool_input.split():
            if "/" in token and not token.startswith("http"):
                return token
        return ""

    async def _run_turn(
        self, provider: LLMProvider, turn_def: Turn, session_key: str,
    ) -> TurnResult:
        """Send a message and collect the response."""
        t0 = time.monotonic()
        text = ""
        error = ""
        refusal = RefusalHopText()
        calls = _TurnCalls()
        spec_gate = SessionSpecGate(provider, session_key)

        # A scenario's later turns run on the same session, so a turn can open
        # with the alternation placeholder (``drop_echo``).
        async for event in drop_echo(provider.stream(turn_def.user)):
            text = refusal.fold(event, text)
            if event.kind == EVENT_TEXT_CHUNK:
                text += event.text
            elif event.kind == EVENT_TOOL_CALL:
                name = calls.add(event)
                sel().log_tool_invocation(
                    session_key=session_key,
                    tool_name=_redacted(name),
                    outcome="invoked",
                    source="eval_runner",
                )
            elif event.kind == EVENT_TOOL_CALL_UPDATE:
                calls.refine(event)
            elif event.kind == EVENT_PERMISSION_REQUEST:
                calls.refine(event)
                # The agent spec's own PreToolUse hooks first, as on the other unattended turns.
                spec_refusal = await spec_gate.refusal(event) if spec_gate.gated else None
                reason: str | None
                if spec_refusal is not None:
                    reason = spec_refusal[0]
                else:
                    reason = await asyncio.to_thread(
                        refusal_for,
                        event,
                        session_key=session_key,
                        agent=self.gate_agent,
                        security_only=False,
                    )
                if reason is not None:
                    refuser = (
                        "permission gate" if spec_refusal is None else "agent's PreToolUse hooks"
                    )
                    logger.warning(
                        "Rejected tool by %s: %s", refuser, safe_terminal_line(str(event.title))
                    )
                    sel().log_tool_invocation(
                        session_key=session_key,
                        tool_name=event.title,
                        outcome="rejected_hook_deny",
                        source="eval_runner",
                        error="spec_hook" if spec_refusal is not None else "",
                    )
                    # Audit FIRST, then tell the model in-band that the HOST
                    # refused this (a rejected permission reaches it as
                    # kiro-cli's "User denied tool execution"), then answer the
                    # wire. The hook or the gate judged the call itself: a
                    # policy verdict, with its own reason so the class
                    # remediation can key off it.
                    reject_kwargs = host_reject_kwargs(event, reason)
                    await _steer_host_deny(
                        provider,
                        event,
                        reason,
                        cause=DENY_CAUSE_POLICY,
                        reason_sent=bool(reject_kwargs),
                    )
                    await provider.reject_tool(event.request_id, **reject_kwargs)
                    continue

                # An organisation's ``ask`` on a KAS web call (``web_ask_rule``): an
                # eval run has nobody to ask, so it is refused.
                from kiro_crew.web_ask_rule import unattended_refusal

                _web_refusal = unattended_refusal(event)
                if _web_refusal:
                    sel().log_tool_invocation(
                        session_key=session_key,
                        tool_name=event.title,
                        outcome="denied",
                        source="eval_runner",
                        error="web_ask_rule",
                    )
                    reject_kwargs = host_reject_kwargs(
                        event, _web_refusal, cause=DENY_CAUSE_SURFACE_POLICY
                    )
                    await _steer_host_deny(
                        provider,
                        event,
                        _web_refusal,
                        cause=DENY_CAUSE_SURFACE_POLICY,
                        reason_sent=bool(reject_kwargs),
                    )
                    await provider.reject_tool(event.request_id, **reject_kwargs)
                    continue

                safety = self._classify_safe_tool(event)
                # An approval is recorded under the identity it was granted on, not
                # the model's title.
                approved_name = (
                    f"@{event.mcp_server_name}/{event.tool_name}"
                    if event.mcp_server_name
                    else event.tool_name
                )
                if safety in ("exact", "prefix_api"):
                    # Known read-only API — approve without path check.
                    # Audit BEFORE the wire call (approve_tool can raise); the
                    # definitive row follows.
                    sel().log_tool_invocation(
                        session_key=session_key,
                        tool_name=approved_name,
                        outcome=OUTCOME_PENDING_APPROVAL,
                        source="eval_runner",
                    )
                    approval_sent = await provider.approve_tool(event.request_id)
                    sel().log_tool_invocation(
                        session_key=session_key,
                        tool_name=approved_name,
                        outcome=(
                            "approved"
                            if approval_sent is not False
                            else OUTCOME_REJECTED_TRANSPORT_FLOOR
                        ),
                        source="eval_runner",
                    )
                elif safety == "prefix_fs":
                    # Filesystem operation — deny-by-default path check
                    target = self._extract_path_from_input(event.tool_input or "")
                    sensitive = False
                    if target:
                        target, sensitive = await asyncio.to_thread(_check_fs_tool_target, target)
                    if target and not sensitive:
                        # Audit BEFORE the wire call (approve_tool can raise);
                        # the definitive row follows.
                        sel().log_tool_invocation(
                            session_key=session_key,
                            tool_name=approved_name,
                            outcome=OUTCOME_PENDING_APPROVAL,
                            source="eval_runner",
                        )
                        approval_sent = await provider.approve_tool(event.request_id)
                        sel().log_tool_invocation(
                            session_key=session_key,
                            tool_name=approved_name,
                            outcome=(
                                "approved"
                                if approval_sent is not False
                                else OUTCOME_REJECTED_TRANSPORT_FLOOR
                            ),
                            source="eval_runner",
                        )
                    else:
                        outcome = "rejected_sensitive" if target else "rejected_no_path"
                        logger.warning(
                            "Rejected tool (path check failed): %s",
                            safe_terminal_line(str(event.title)),
                        )
                        sel().log_tool_invocation(
                            session_key=session_key,
                            tool_name=event.title,
                            outcome=outcome,
                            source="eval_runner",
                        )
                        # The path check judged the call itself: a policy
                        # verdict, so the notice may name a sanctioned path.
                        _why = _EVAL_SENSITIVE_PATH_REASON if target else _EVAL_NO_PATH_REASON
                        reject_kwargs = host_reject_kwargs(event, _why)
                        await _steer_host_deny(
                            provider,
                            event,
                            _why,
                            cause=DENY_CAUSE_POLICY,
                            reason_sent=bool(reject_kwargs),
                        )
                        await provider.reject_tool(event.request_id, **reject_kwargs)
                else:
                    logger.warning(
                        "Rejected unsafe tool in eval: %s", safe_terminal_line(str(event.title))
                    )
                    sel().log_tool_invocation(
                        session_key=session_key,
                        tool_name=event.title,
                        outcome="rejected",
                        source="eval_runner",
                    )
                    # The SURFACE refuses a tool it does not know to be
                    # read-only; nothing about the call was judged, so the
                    # notice says what this harness permits instead of a
                    # sanctioned alternative the model should run.
                    reject_kwargs = host_reject_kwargs(
                        event, _EVAL_UNSAFE_TOOL_REASON, cause=DENY_CAUSE_SURFACE_POLICY
                    )
                    await _steer_host_deny(
                        provider,
                        event,
                        _EVAL_UNSAFE_TOOL_REASON,
                        cause=DENY_CAUSE_SURFACE_POLICY,
                        reason_sent=bool(reject_kwargs),
                    )
                    await provider.reject_tool(event.request_id, **reject_kwargs)
            elif event.kind == EVENT_COMPLETE:
                no_result = event.synthetic_completion or event.tool_interrupted
                error = _cut_error(event.stop_reason, no_result)
                break

        # kiro-cli's [STEERING steer-…] ack is protocol, not the response graded.
        from kiro_crew.messaging.driver import strip_steering_markers

        response = strip_steering_markers(text).strip()
        elapsed = time.monotonic() - t0

        records = calls.records()
        checked, not_run = self._checked(turn_def.assertions)
        # A cut turn's partial text and calls show neither what the model would have
        # said nor what it would not have, so none of its assertions is graded.
        verdicts = [
            (a, (False, TURN_CUT_NOTE) if error else a.verdict(response, records)) for a in checked
        ]

        return TurnResult(
            user_message=turn_def.user,
            agent_response=response,
            tool_calls=[r.name or "" for r in records],
            tool_call_records=records,
            assertion_results=[(a, ok) for a, (ok, _) in verdicts],
            assertion_notes=[note for _, (_, note) in verdicts],
            elapsed_secs=elapsed,
            error=error,
            not_run=not_run,
        )


# ── Reporting ──


#: How a report says why a judge assertion was not checked.
JUDGE_OFF_HINT = "not checked without --judge"


def not_evaluated_note(results: list[ScenarioResult]) -> str:
    """``", N not evaluated (...)"`` for the scenarios that checked nothing, else ""."""
    skipped = sum(1 for r in results if r.status == STATUS_SKIP)
    return f", {skipped} not evaluated (judge assertions {JUDGE_OFF_HINT})" if skipped else ""


def format_results(results: list[ScenarioResult]) -> str:
    """Format results as a human-readable report."""
    from kiro_crew.security import (
        CREDENTIAL_REDACTION_TAGS,
        REDACTED_CREDENTIAL_TAG,
        redact_credentials,
        redact_exfiltration_urls,
    )

    lines = ["# Eval Results", ""]
    total_pass = sum(1 for r in results if r.passed)
    lines.append(f"**{total_pass}/{len(results)} scenarios passed**{not_evaluated_note(results)}\n")

    # Per-dimension scorecard
    dims = score_by_dimension(results)
    if dims:
        lines.append("## Scorecard by Dimension\n")
        lines.append("| Dimension | Passed | Total | Rate |")
        lines.append("|-----------|--------|-------|------|")
        for dim, s in sorted(dims.items()):
            lines.append(f"| {dim} | {s['passed']} | {s['total']} | {s['rate']:.0%} |")
        lines.append("")

    for r in results:
        lines.append(f"## {r.status} {r.name}")
        if r.description:
            lines.append(f"_{r.description}_")
        lines.append(
            f"Assertions: {r.passed_assertions}/{r.total_assertions} | "
            f"Time: {r.elapsed_secs:.1f}s"
        )
        if r.runs > 1:
            lines.append(f"Runs passed: {r.runs_passed}/{r.runs} (a scenario passes when all do)")
        if r.dimensions:
            lines.append(f"Dimensions: {', '.join(r.dimensions)}")
        if r.seed_writes is not None:
            # Each outcome's count in first-seen order, then each retired lesson and its write.
            tally = Counter(write["outcome"] for write in r.seed_writes)
            counts = ", ".join(f"{count} {outcome}" for outcome, count in tally.items())
            pairs = [(old, write["id"]) for write in r.seed_writes for old in write["retired"]]
            gone = ", ".join(f"{_printed(old)} by {_printed(new)}" for old, new in pairs)
            lines.append(f"Seeded lessons: {counts or 'none'}{gone and '; retired: ' + gone}")
        if r.consolidation_failures > 0:
            lines.append(
                f"Warning: {r.consolidation_failures} consolidation failure(s) — "
                f"cross-session memory may be incomplete"
            )
        if r.memory_writes_off:
            lines.append(
                f"Note: automatic memory writes are off ({r.memory_writes_off}), "
                f"which stopped at least one consolidation pass"
            )
        lines.append("")

        for si, sr in enumerate(r.sessions):
            lines.append(f"### {sr.status} Session {si + 1}: {sr.name}")
            for ti, tr in enumerate(sr.turns):
                lines.append(f"  {tr.status} Turn {ti + 1}: `{tr.user_message[:60]}`")
                if tr.error:
                    lines.append(f"     Error: {_printed(tr.error)[:_ERROR_CHARS]}")
                if tr.tool_calls:
                    names = ", ".join(_tool_label(n) for n in tr.tool_calls[:5])
                    lines.append(f"     Tools: {names}")
                for i, (assertion, ok) in enumerate(tr.assertion_results):
                    a_status = "PASS" if ok else "FAIL"
                    label = _printed(assertion.label)[:50]
                    note = tr.assertion_notes[i] if i < len(tr.assertion_notes) else ""
                    lines.append(
                        f"     {a_status} {assertion.type.value}: "
                        f"`{label}`" + (f" ({note})" if note else "")
                    )
                if tr.not_run:
                    lines.append(f"     SKIP {tr.not_run} judge assertion(s): {JUDGE_OFF_HINT}")
                if tr.status == STATUS_FAIL:
                    snippet = tr.agent_response[:200].replace("\n", " ")
                    snippet, _ = redact_exfiltration_urls(snippet)
                    snippet, _ = redact_credentials(snippet)
                    # The line ends in the tag where the response read as one line first
                    # differs from the cut line, so a credential the cut split prints none
                    # of itself. No text from past the cut moves in when a tag is shorter
                    # than what it hides, which ``redact_and_truncate`` (redact, cut) lets in.
                    whole = _redacted(tr.agent_response.replace("\n", " "))
                    kept = len(os.path.commonprefix([snippet, whole]))
                    if kept < len(snippet):
                        tag = next(
                            (t for t in CREDENTIAL_REDACTION_TAGS if whole.startswith(t, kept)),
                            REDACTED_CREDENTIAL_TAG,
                        )
                        snippet = snippet[:kept] + tag
                    lines.append(f"     Response: {snippet}")
            lines.append("")

    return "\n".join(lines)
