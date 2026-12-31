"""Production ``agent_fn`` for workflow ``ctx.agent()`` calls.

The runner takes an injected ``agent_fn(prompt, opts) -> result`` so it stays
testable with stubs and never spawns ``kiro-cli`` in tests. This module builds the
REAL one: it runs each workflow agent step through an actual model via the same
core primitive everything else uses — ``llm_helpers.stream_and_collect`` over a
provider from ``SessionManager``.

Execution model (matches the frozen contract in workflows/__init__.py):

* **default (subagent semantics):** each ``ctx.agent()`` call gets its OWN fresh,
  isolated session — keyed ``wf:{run_id}:{call_index}`` — so parallel calls don't
  share conversational state. The session is released (and reset) after the call.
* **``session=<key>`` (stateful):** the call reuses a caller-named session so a
  chain of steps shares context.

Structured output (``schema=``) is handled upstream by the runner via
``schema.run_with_schema`` — which calls this ``agent_fn`` as its text producer —
so this module only needs to return the model's text.

Kept out of the hot import path: ``SessionManager`` etc. are passed IN (the
gateway wires them at startup), so importing this module has no side effects.
It is an optional adapter the gateway supplies as ``agent_fn``, not an engine layer.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import time
from typing import Any, AsyncIterator, Awaitable, Callable, Optional

from kiro_crew.acp_backends import (
    backend_from_stored,
    requested_kiro_pick,
    selectable_backends,
    selectable_stored_backend_values,
)
from kiro_crew.agent_sdk.capabilities import capabilities_of
from kiro_crew.agent_sdk.drivers.acp import is_tool_interrupted_marker
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    STOP_REASON_CANCEL_UNACKED,
    STOP_REASON_CANCELLED,
    STOP_REASON_MAX_TURN_REQUESTS,
    classify_stop_reason,
)
from kiro_crew.agent_sdk.mcp_problems import UNATTENDED_MCP_WAIT_SECS, wait_for_declared_mcp
from kiro_crew.dashboard.workflow_step_mode import under_launch
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.effort import EFFORT_LEVELS, is_valid_effort
from kiro_crew.llm_helpers import (
    ToolApprovalPolicy,
    engine_attributed_model,
    provider_fallback_active,
    provider_last_turn_usage,
    provider_model_pin_partial,
    provider_model_pin_refused,
    stream_and_collect,
)
from kiro_crew.llm_helpers_parts.backend_errors import wide_fanout_transient_retries
from kiro_crew.security import StreamRedactor, redact
from kiro_crew.security.redaction_switch import always_scan
from kiro_crew.session_directive import strip_quoted_markers
from kiro_crew.unattended_fail_closed import unattended_kwargs
from kiro_crew.workflows import WorkflowStepInterrupted, shared_nodes
from kiro_crew.workflows.shared_nodes import acquire_step_session
from kiro_crew.workflows.step_hooks import open_step_hooks

logger = logging.getLogger(__name__)

# Signature the runner expects: async (prompt, opts) -> result.
AgentFn = Callable[[str, dict], Any]

# Per-step tool-call ceiling. Generous enough for any realistic agent step,
# but prevents infinite tool loops from prompt injection.
_MAX_TURNS_PER_STEP = 200

#: Stop reasons of a turn something outside the step ended: a session cancel
#: (the gateway stopping, a session reset) or a cancel the backend never acked.
#: A workflow never cancels its own step's turn -- a run cancel or a per-task
#: timeout cancels the awaiting task instead -- so text collected before one of
#: these is a cut-off answer, not the step's result.
_INTERRUPTED_STOP_REASONS = frozenset({STOP_REASON_CANCELLED, STOP_REASON_CANCEL_UNACKED})

#: The streamed text a step's transcript keeps, by the entry kind it keeps it as.
_TRANSCRIPT_TEXT_KINDS = {EVENT_TEXT_CHUNK: "text", EVENT_THINKING_CHUNK: "thinking"}


class StepStopWatch:
    """Records a step turn's stop reason; pass :meth:`on_complete` to ``stream_and_collect``.

    Shared by both executors. :meth:`raise_if_interrupted` raises
    :class:`WorkflowStepInterrupted` for an ``_INTERRUPTED_STOP_REASONS`` stop, and a
    plain ``RuntimeError`` naming the stop for any other stop that is not a normal
    end of turn (a request or output cap, a refusal, the ``error:`` family, the
    tool-stall watchdog's ``stalled`` stop included, an unknown reason, as
    ``classify_stop_reason`` reads them), so the step fails instead of recording
    the cut-off text as its result.

    A turn ``stream_and_collect`` stopped reading at ``_MAX_TURNS_PER_STEP`` tool
    calls ends with no completion; :meth:`observe` counts the calls since the last
    completion, so that turn fails as a request cap too.
    """

    def __init__(self) -> None:
        self.stop_reason = ""
        self._calls_since_complete = 0

    def on_complete(self, event: Any) -> None:
        self.stop_reason = str(getattr(event, "stop_reason", "") or "")

    def observe(
        self, on_event: Callable[[Any], Awaitable[None]]
    ) -> Callable[[Any], Awaitable[None]]:
        """*on_event*, counting tool calls as ``stream_and_collect`` does: a prompt that
        continues a refused one sends no completion before it, so it counts on."""

        async def _observe(event: Any) -> None:
            if event.kind == EVENT_TOOL_CALL:
                self._calls_since_complete += 1
            elif event.kind == EVENT_COMPLETE:
                self._calls_since_complete = 0
            await on_event(event)

        return _observe

    def raise_if_interrupted(self) -> None:
        if self._calls_since_complete > _MAX_TURNS_PER_STEP:
            self.stop_reason = STOP_REASON_MAX_TURN_REQUESTS
        if self.stop_reason in _INTERRUPTED_STOP_REASONS:
            raise WorkflowStepInterrupted(
                f"agent turn was stopped before it finished ({self.stop_reason})"
            )
        if not classify_stop_reason(self.stop_reason).is_success:
            raise RuntimeError(
                f"agent turn ended early, its text is incomplete ({self.stop_reason})"
            )


def step_text(refusals: list[str], text: str, opts: dict) -> str:
    """A step's text, led by its directive refusals unless the step has a ``schema=``.

    A ``schema=`` step's text is parsed as JSON, and a refusal line ahead of a
    scalar reply would fail that parse and spend the step's re-asks. There each
    refusal goes to the runner's ``_on_refusal`` in *opts*, which puts it on the
    run's event stream, and nothing is put in front of the text.

    Either way the text loses each line that only quotes a directive tool's marker:
    the model read it in the tool result, and it is protocol, not the step's answer.
    """
    text = strip_quoted_markers(text)
    if not refusals:
        return text
    if opts.get("schema") is None:
        return "\n\n".join([*refusals, text])
    logger.info("workflow step: refused %d person-only directive(s)", len(refusals))
    for refusal in refusals:
        opts["_on_refusal"](refusal)
    return text


def step_on_event(
    key: str, refusals: list[str], opts: dict, provider: Any
) -> Callable[[Any], Awaitable[None]]:
    """A step's ``stream_and_collect`` ``on_event``, shared by every executor path.

    It refuses person-only directives on *key* (``person_only_directive_refuser``)
    and tells the runner's ``_on_progress`` in *opts* the display title of each
    tool call the step starts, once per call id, for the run's ``agent_progress``.
    On a harness that names a call generically first and refines its title in a
    ``tool_call_update`` (``refines_tool_call_titles``, claude), the refined title
    of the newest call replaces it without counting another call.

    It also fills the call's ``_transcript`` (``step_transcripts``): reply text and
    reasoning, each redacted as a stream (released at any other frame, flushed at
    the turn's end or by the transcript's ``on_close`` when the call settles without
    one), and each tool call with its status and that same title. Every pass runs in
    full whatever the owner's redaction setting: a teammate reads the transcript,
    and its bound cuts it.
    """
    # Local import: the dashboard-side module is not loaded at this adapter's import time.
    from kiro_crew.dashboard.session_directive_apply import person_only_directive_refuser

    refuse = person_only_directive_refuser(key, refusals)
    report = opts.get("_on_progress")
    if report is None:
        return refuse
    transcript: Any = opts.get("_transcript")
    refines = capabilities_of(provider).refines_tool_call_titles
    started: set[str] = set()
    newest = ""
    streams: dict[str, StreamRedactor] = {}

    def _keep(event: Any, title: str, new_call: bool) -> None:
        if event.runtime_global:
            return  # another session's frame on a shared process, as the sub-agent card skips it
        kind = _TRANSCRIPT_TEXT_KINDS.get(event.kind)
        if event.kind in (EVENT_COMPLETE, EVENT_MODEL_FALLBACK) or (
            kind == "text" and is_tool_interrupted_marker(event.text)
        ):
            # What comes next is a continuation's or another model's answer, or the backend's
            # report of an interrupted tool: an entry of its own, so a steering note cut
            # before it does not take it in. The redactors flush what they hold.
            transcript.close()
        for other, stream in streams.items():
            if other != kind:
                # Any frame between two chunks is a boundary: release, never flush, so
                # a credential split around it is still read whole.
                transcript.add_text(other, stream.release_at_boundary(), tail=True)
        if kind is not None:
            if kind not in streams:
                streams[kind] = StreamRedactor()
            stream = streams[kind]
            # A sentence's last plain word goes with its chunk, as on the sub-agent card.
            transcript.add_text(kind, stream.feed(event.text or "") + stream.release_sentence_end())
        elif event.tool_call_id:
            transcript.tool(event.tool_call_id, title, event.tool_status, start=new_call)

    def _close() -> None:
        with always_scan():
            for kind, stream in streams.items():
                transcript.add_text(kind, stream.flush(), tail=True)

    if transcript is not None:
        transcript.close()  # an earlier attempt of this call (a dependency re-run) ends here
        transcript.on_close = _close

    async def _on_event(event: Any) -> None:
        nonlocal newest
        await refuse(event)
        call_id = event.tool_call_id
        new_call, title = False, ""
        if event.kind == EVENT_TOOL_CALL and call_id and call_id not in started:
            started.add(call_id)
            newest = call_id
            new_call, title = True, event.title or event.tool_name or ""
            report(title)
        elif refines and event.kind == EVENT_TOOL_CALL_UPDATE and event.title and call_id == newest:
            title = event.title
            report(title, new_call=False)
        if transcript is not None:
            with always_scan():
                _keep(event, title, new_call)

    return _on_event


class WorkflowSpawnRefused(Exception):
    """A ``ctx.agent()`` step the spawn policy, the cwd allowlist or its backend refuses."""


class WorkflowEffortInvalid(ValueError):
    """A ``ctx.agent(effort=...)`` value that is not a reasoning-effort level."""


def step_effort_kwargs(opts: dict) -> dict[str, str]:
    """The ``get_or_create`` kwargs that carry a step's ``effort=``, or ``{}``.

    An unset effort adds nothing, so the session resolves its effort exactly as
    a step that never named one. A set one must be a level from the shared
    vocabulary: anything else raises :class:`WorkflowEffortInvalid` and fails the
    step before a session is allocated, instead of running it at a default the
    script did not ask for.
    """
    effort = opts.get("effort")
    if effort is None or effort == "":
        return {}
    if not is_valid_effort(effort):
        raise WorkflowEffortInvalid(
            f"invalid effort {str(effort)[:64]!r}: expected one of {', '.join(EFFORT_LEVELS)}"
        )
    return {"reasoning_effort_override": effort}


def step_backend_kwargs(opts: dict) -> dict[str, str]:
    """The ``get_or_create`` kwargs that carry a step's ``backend=``, or ``{}``.

    Named as ``spawn_run(backend=)`` and ``config.json`` name a backend (``"kiro"``
    reads as KAS). Unset (``None`` or ``""``) adds nothing. A name this build cannot
    select (unknown, or denied by policy) raises :class:`WorkflowSpawnRefused`
    before a session is allocated: the provider factory would quietly move it to
    the floor backend instead.
    """
    name = opts.get("backend")
    backend = backend_from_stored(name)
    if backend is None:
        return {}
    selectable = selectable_backends()
    if not isinstance(backend, str) or backend not in selectable:
        raise WorkflowSpawnRefused(
            f"backend {name!r} is not available; choose one of "
            f"{selectable_stored_backend_values()}"
        )
    # "kiro" runs on KAS, as spawn_run(backend="kiro") does.
    return {"backend_override": requested_kiro_pick(backend, selectable) or backend}


def step_session_name(opts: dict) -> Optional[str]:
    """The step's ``session=`` name, scoped to its ``backend=`` and ``memory=``.

    A live session cannot change harness, so the same name on two backends must be
    two sessions. Memory is injected when a session starts, so a session started
    without it cannot take it on later: a ``memory=True`` step's name is its own
    session too. A step that names neither keeps its name, and so its key. The name
    keeps the spelling the step wrote (``"kiro"`` too, though it runs on KAS), so a
    named session never merges with another step's.
    """
    session, backend = opts.get("session"), opts.get("backend")
    if session is None:
        return None
    name = f"{session}@{backend}" if backend else session
    return f"{name}#memory" if opts.get("memory") is True else name


async def apply_step_effort(provider: Any, level: Optional[str]) -> None:
    """Push ``level`` onto a live session through ``provider.change_effort``.

    ``get_or_create`` applies ``reasoning_effort_override`` only when it starts a
    session, so a session that is already live needs the step's effort pushed.
    Nothing is pushed for an unset level or a provider without ``change_effort``.
    A level the session does not advertise (``accepts_effort_level`` returns
    False) is skipped, as a cold start drops it. A level the session's model
    refuses (``command_refused``) leaves the session at the effort it runs, as a
    cold start does; any other raise from ``change_effort`` propagates.
    """
    change_effort = getattr(provider, "change_effort", None)
    if not level or change_effort is None:
        return
    accepts = getattr(provider, "accepts_effort_level", None)
    if accepts is not None and not accepts(level):
        return
    try:
        await change_effort(level)
    except Exception as exc:
        if getattr(exc, "command_refused", False) is not True:
            raise
        logger.warning("step effort %r refused; the session keeps its effort: %s", level, exc)


def unnamed_step_agents(sessions: Any, *, can_claim_pool: bool = True) -> tuple[str, ...]:
    """The agents a step that names none can start as, for the spawn gate to vet.

    ``get_or_create(agent=None)`` claims a warm-pool process when one is queued,
    and that process runs the pool's agent (``session_pool._claim_from_pool``
    compares against ``_pool_agent``); otherwise it cold-starts the literal
    ``kirocrew`` (``providers/acp_runtime_start.py``), the name
    ``shared_nodes._DEDICATED_DEFAULT_AGENT`` records. Which one serves a step is
    decided after the gate, so the gate vets both. The pool's agent is a candidate
    only while the pool is sized or still holds a process: with no warm pool every
    unnamed step cold-starts, and vetting a name it cannot run as would refuse it
    for nothing. ``can_claim_pool=False`` is the same case for a leg whose session
    key can never claim a warm process (the pooled ``wf-pool:`` worker, a stateless
    key that always cold-starts), so only the cold-start agent is vetted.
    In-memory reads, no await.
    """
    pool_agent = getattr(sessions, "_pool_agent", "") or ""
    size = getattr(sessions, "_pool_size", 0)
    queue = getattr(sessions, "_warm_pool", None)
    warm = can_claim_pool and (
        (isinstance(size, int) and size > 0)
        or (isinstance(queue, asyncio.Queue) and not queue.empty())
    )
    pool_name = pool_agent if warm and isinstance(pool_agent, str) else ""
    return tuple(dict.fromkeys(a for a in (pool_name, shared_nodes._DEDICATED_DEFAULT_AGENT) if a))


async def vet_step_spawn(
    *,
    session_key: str,
    agent: Optional[str],
    cwd: Optional[str],
    app: str = "",
    sessions: Any = None,
    can_claim_pool: bool = True,
) -> Optional[str]:
    """Run the two spawn gates on one ``ctx.agent()`` step; return the cwd to launch in.

    A ``ctx.agent()`` step allocates a child agent session, so it is a spawn and it
    answers to the gates every other spawn entrypoint answers to: the
    ``capabilities.spawn`` ceiling of the PARENT surface, and the
    ``agent.subagent_cwd_allowed_roots`` allowlist for a caller-named launch
    directory. Both helpers get the arguments the subagent admission gate passes
    them. A step that names no agent (and whose run has no default) is vetted as
    every agent it can start as (:func:`unnamed_step_agents`, read off
    ``sessions``; ``can_claim_pool`` is false on the pooled ``wf-pool:`` leg, which
    never claims a warm process), so a ``capabilities.spawn.scopes.agents`` scope
    binds it as it binds a named one; the admission gate's later effective-agent check
    (``subagent_manager/run_turn.py``) plays that part for ``spawn_run``.

    ``session_key`` is the run's originating session (the parent surface the
    profile is resolved against). ``app`` is the calling app's identity, which binds
    that app's OWN profile -- precedence #1 in ``resolve_active_scope`` and the
    argument the admission gate threads; without it only the policy ceiling and the
    surface-bound profile apply, so an app-bound profile would be skipped. A run
    with no app identity passes ``""``, exactly as a non-app spawn does. ``cwd`` is
    the SCRIPT-supplied ``ctx.agent(cwd=)`` value; a run-level pin wired by the host
    is host configuration and is not re-checked. Raises ``WorkflowSpawnRefused``.

    A step that names no directory reaches NO ``await`` here, deliberately. A
    coroutine that returns without awaiting never yields to the loop, so the
    default path keeps the exact scheduling it had before this gate existed.
    Suspending unconditionally instead reorders the pooled fan-out: four gathered
    ``ctx.agent()`` calls each complete their hop before the next reaches the
    pool, so one warm worker serves all four and
    ``test_workflows_agent_pool.py::test_concurrent_calls_get_distinct_sessions``
    sees one session where it requires four.

    The governance decision therefore runs INLINE, as it does at every other
    chokepoint. It is the same call the synchronous PreToolUse host gate makes on
    every tool call, and ``ProfileStore._ensure_fresh`` documents that path as
    event-loop-reachable by design and never blocking: warm stores serve the
    pinned snapshot and a caller that cannot take the reload lock does not wait.
    Its directory fingerprint measured 57us at 5 profile files and 1.12ms at 200.
    The cwd leg IS offloaded -- a config load plus ``realpath``/``isdir``, the same
    work ``spawn_warm`` offloads -- and only when a directory was actually named.
    """
    # Function-local despite the advisory ``top-level-imports`` rule: importing
    # ``kiro_crew.subagent`` adds 133 modules and ~104ms to this module's import,
    # and ``kiro_crew.subagent`` imports ``kiro_crew.slack.format`` while
    # ``slack/gateway.py`` imports ``workflows/service.py`` (which imports this
    # module); that chain is acyclic only while ``slack/__init__`` stays lazy.
    from kiro_crew.subagent import _vet_spawn_governance, validate_cwd
    from kiro_crew.subagent_backend_guards import allowed_cwd_roots

    for name in (agent,) if agent else unnamed_step_agents(sessions, can_claim_pool=can_claim_pool):
        denial = _vet_spawn_governance(session_key, name, app=app)
        if denial:
            logger.warning("workflow agent step refused by governance: %s", denial)
            unnamed = "" if agent else f" (the step names no agent, so it may run as {name!r})"
            raise WorkflowSpawnRefused(f"spawn refused by governance: {denial}{unnamed}")
    if not cwd:
        return cwd

    def _validated() -> "tuple[str, str]":
        from kiro_crew.config.loader import KiroCrewConfig

        try:
            allowed_roots = allowed_cwd_roots(KiroCrewConfig.load())
        except Exception:
            # Fail closed, as the admission gate does: an unreadable config must
            # not re-enable an override an operator disabled with an empty list.
            allowed_roots = []
        return validate_cwd(cwd, allowed_roots)

    resolved, cwd_err = await asyncio.to_thread(_validated)
    if cwd_err:
        logger.warning("workflow agent step refused: invalid cwd")
        raise WorkflowSpawnRefused(f"spawn refused: {cwd_err}")
    return resolved


async def persist_step_usage_row(
    *,
    slot_key: str,
    model: str,
    provider: Any,
    agent: str,
    elapsed_ms: int,
) -> None:
    """Write ONE per-turn workflow usage row through the existing usage writer.

    Shared by both executors (``build_agent_fn`` and ``agent_pool``'s pooled and
    overflow legs). ``slot_key`` is the step session's real key (``wf:``,
    ``wf-pool:`` or ``wf-unpooled:``). ``provider`` doubles as ``model_source`` so
    the writer can name the model that ran when the caller resolved none.

    The row names the step's pin (*model*) only when the session serves it. It
    names the bare model when a pair pin half applied and the engine's target
    when the engine moved the prompt; it is blank while a fallback serves the
    step or when the session refused or withheld the pin, so the writer reads the
    model that ran from ``model_source``.

    Best-effort: it never breaks the run, but each guard is narrow so one failing
    read cannot silently drop the whole row. The import is function-local because
    kiro_crew.dashboard.handlers.usage pulls in the slack handler chain and can
    raise ImportError under some import orders; that is a wiring bug, so it warns.
    """
    try:
        from kiro_crew.dashboard.handlers.usage import (
            persist_token_record_async,
            read_context_tokens,
            read_effective_agent,
        )
    except ImportError:
        logger.warning(
            "workflow usage row skipped: usage handlers unimportable",
            exc_info=True,
        )
        return
    # Context occupancy is enrichment only. Guard it on its OWN so a
    # read failure degrades to (0, 0) instead of taking the row down.
    try:
        _used, _window = read_context_tokens(provider)
    except Exception:
        logger.debug("workflow context-token read failed", exc_info=True)
        _used, _window = 0, 0
    # Blank while a fallback serves the step or the session refused or withheld
    # the pin: the pin never ran, and model_source names what did. A
    # half-applied pair pin bills the bare model that ran, and an engine
    # fallback the model it moved to. Guarded on its own: a failing read keeps
    # the caller's model.
    try:
        model = (
            ""
            if provider_fallback_active(provider)
            or (model and provider_model_pin_refused(provider))
            else engine_attributed_model(
                (model and provider_model_pin_partial(provider)) or model, provider
            )
        )
    except Exception:
        logger.debug("workflow served-model read failed", exc_info=True)
    # Only the persist stays in a best-effort try: a write failure
    # must not break the workflow run, but nothing else hides here.
    try:
        await persist_token_record_async(
            slot_key,
            model,
            provider_last_turn_usage(provider),
            provider="acp",
            surface="workflow",
            agent=read_effective_agent(provider) or agent,
            context_used=_used,
            context_window=_window,
            elapsed_ms=elapsed_ms,
            model_source=provider,
            trigger="workflow",
        )
    except Exception:
        logger.debug("workflow usage row persist failed", exc_info=True)


@contextlib.asynccontextmanager
async def step_usage_row(
    *,
    slot_key: str,
    model: str,
    provider: Any,
    agent: str,
    turn_t0: float,
) -> AsyncIterator[None]:
    """Write the step turn's usage row (``persist_step_usage_row``) as its block exits.

    Written whether the turn returns or raises an ``Exception`` (a prompt the backend
    never finished, the pool's per-task bound), so a turn that was billed and then
    failed still reaches the Usage page; the exception propagates unchanged. A run
    cancel (``CancelledError``) writes none. *turn_t0* is the turn's
    ``time.monotonic()`` start.
    """

    async def _write() -> None:
        await persist_step_usage_row(
            slot_key=slot_key,
            model=model,
            provider=provider,
            agent=agent,
            elapsed_ms=int((time.monotonic() - turn_t0) * 1000),
        )

    try:
        yield
    except Exception:
        await _write()
        raise
    await _write()


def step_gate_app_kwargs(app: str) -> dict[str, Any]:
    """The ``stream_and_collect`` keyword a step of an app's run is judged with.

    A run an app started (``ExecutionContext.app``) has each step's tool calls judged
    by the gate under that app's own profile, so ``POLICY ∩ PROFILE`` binds them as it
    binds the app's own turns; a run nobody attributed to an app passes none.
    """
    return {"app": app} if app else {}


def step_limit_continue() -> str:
    """The ``request_limit_continue`` prompt both executors hand ``stream_and_collect``.

    Kiro's per-user limit can refuse any model call of a step. The step then goes on in
    its own session from what it has done, as a chat and a cron run do.
    """
    # Function-local for the reason given in ``vet_step_spawn``.
    from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG

    return _TRANSIENT_CONTINUE_MSG


def step_gate_agent(sessions: Any, key: str, requested: Optional[str]) -> str:
    """The agent the gate judges a step's tool calls as, so a profile bound to it applies.

    The agent the live session on *key* runs, when the session manager records one: a
    ``session=`` step can reuse a session another agent started. Otherwise the agent
    the step asked for, or ``""`` when it names none.
    """
    get_agent = getattr(sessions, "get_agent", None)
    live = get_agent(key) if callable(get_agent) else ""
    return live if isinstance(live, str) and live else requested or ""


def build_agent_fn(
    sessions: Any,
    *,
    run_id: str,
    default_agent: Optional[str] = None,
    default_model: Optional[str] = None,
    cwd: Optional[str] = None,
    extra_env: Optional[dict[str, str]] = None,
    memory_scope: Any = None,
    context_builder: Any = None,
    session_key: str = "",
    app: str = "",
) -> AgentFn:
    """Return an ``agent_fn`` that runs each workflow agent step through a model.

    ``sessions`` is a ``SessionManager``-like object exposing
    ``async get_or_create(key, *, agent, model, cwd, ...) -> (provider, *_)`` and
    ``release(key, *, cleanup=True)``. Injected so tests can pass a fake.

    ``extra_env`` is a run-level environment pin threaded into every spawned
    session, mirroring ``default_agent``/``default_model``/``cwd``. It is a
    per-run pin rather than a per-call override because ``WorkflowContext.agent()``
    exposes no ``env=`` parameter (that Protocol is frozen).
    """

    # Per-run, 0-based ephemeral session index (not a module-global, so each run
    # restarts at :0 as the ``wf:{run_id}:{call_index}`` contract documents).
    counter = itertools.count()

    async def agent_fn(prompt: str, opts: dict) -> Any:
        # Effort and spawn gates FIRST: a refused step must allocate no session,
        # touch no memory scope and consume no session index.
        effort_kwargs = step_effort_kwargs(opts)
        backend_kwargs = step_backend_kwargs(opts)
        step_cwd = await vet_step_spawn(
            session_key=session_key,
            agent=opts.get("agent") or default_agent,
            cwd=opts.get("cwd"),
            app=app,
            sessions=sessions,
            # An explicit backend cold-starts (``bypass_backend_override``).
            can_claim_pool=not backend_kwargs,
        )
        # Per-call isolated session by default; caller-named session when session=.
        session = step_session_name(opts)
        ephemeral = session is None
        key = session or f"wf:{run_id}:{next(counter)}"
        if memory_scope is not None:
            if session is not None:
                key = memory_scope.worker_key(f"named:{session}")
            if runtime_fabric_on():
                from kiro_crew.workflow_memory_fabric import prepare_step

                await prepare_step(
                    memory_scope,
                    context_builder,
                    key,
                    opts,
                    default_agent,
                    backend_kwargs,
                    session,
                    cwd=step_cwd or cwd,
                )
            else:
                await memory_scope.prepare(context_builder, key)
        if runtime_fabric_on():  # the step runs on a slot its run reserved
            from kiro_crew.workflow_memory_fabric import note_run_child

            note_run_child(key, run_id)

        # On a KAS chat's own process when it may host the step (shared_nodes),
        # else a process of its own as before.
        provider, is_new, _resumed = await acquire_step_session(
            sessions,
            key,
            parent_session_key=session_key,
            agent=opts.get("agent") or default_agent,
            model=opts.get("model") or default_model,
            cwd=step_cwd or cwd,
            extra_env=extra_env,
            effort_kwargs=effort_kwargs,
            backend_kwargs=backend_kwargs,
            named=not ephemeral,
            memory_scope=memory_scope,
            on_notice=opts.get("_on_notice"),
            **shared_nodes.owning_app_kwargs(app),
        )
        shared = shared_nodes.is_placed(key)
        try:
            if is_new:
                # Nobody can reconnect a slow MCP server for a step, so its first
                # prompt waits (bounded) for the agent spec's servers to report.
                await wait_for_declared_mcp(provider, UNATTENDED_MCP_WAIT_SECS)
            elif session is not None:
                # A live named session keeps the effort it started with; push
                # this step's effort onto it before the turn is sent.
                await apply_step_effort(provider, effort_kwargs.get("reasoning_effort_override"))
            # Wall clock for THIS agent turn only (not the whole workflow run):
            # acp leaves TurnUsage.duration_ms at 0, so without this the row's
            # duration_ms is a literal 0. Started after the session is ready and
            # the effort push so session setup is not charged to the turn.
            # The step's own prompt, which UserPromptSubmit gets; AgentSpawn and it
            # fire here, before the turn's clock, and PostToolUse and Stop in the turn.
            step_hooks = await open_step_hooks(
                provider,
                key,
                step_gate_agent(sessions, key, opts.get("agent") or default_agent),
                prompt,
                is_new=is_new,
                app=app,
                origin=session_key,
            )
            _turn_t0 = time.monotonic()
            from kiro_crew.messaging.identity import publish_turn_identity

            await publish_turn_identity(sessions, key)
            if memory_scope is not None:
                prompt = await memory_scope.prompt(
                    context_builder,
                    key,
                    prompt,
                    is_new=is_new,
                    provider=provider,
                    resumed=_resumed,
                    agent=opts.get("agent") or default_agent,
                    cwd=step_cwd or cwd,
                    include_memory=opts.get("memory") is True,
                )
            # A step is never a person's turn and no session applier reads its
            # stream, so a person-only directive it calls is refused out loud.
            prompt = await step_hooks.with_context(prompt)
            stop = StepStopWatch()
            refusals: list[str] = []
            # ── Per-turn usage row: attribute workflow spend. ──
            # One shared writer for both executors (see step_usage_row).
            # Written before the stop check: a turn cut off from outside still
            # spent what it spent.
            async with step_usage_row(
                slot_key=key,
                model=opts.get("model") or default_model or "",
                provider=provider,
                agent=opts.get("agent") or default_agent or "",
                turn_t0=_turn_t0,
            ):
                unattended = await unattended_kwargs()
                # The Hooks page's PreToolUse fires inside the stream, judged as the
                # step's agent and app (``step_hooks``).
                async with step_hooks.streaming():
                    turn = stream_and_collect(
                        provider,
                        prompt,
                        approval_policy=ToolApprovalPolicy.AUTO_APPROVE,
                        max_turns=_MAX_TURNS_PER_STEP,
                        transient_retries=wide_fanout_transient_retries(),
                        budget_key=key,
                        on_complete=stop.on_complete,
                        on_event=stop.observe(step_on_event(key, refusals, opts, provider)),
                        spec_hooks=step_hooks,
                        agent=step_gate_agent(sessions, key, opts.get("agent") or default_agent),
                        request_limit_continue=step_limit_continue(),
                        **step_gate_app_kwargs(app),
                        **unattended,
                    )
                    text = await under_launch(opts, turn)
            reply, text = text, step_text(refusals, text, opts)
            stop.raise_if_interrupted()
            # Stop hears the assistant's reply, not the refusal lines put before it.
            await step_hooks.stop(reply)
            # Apply canonical output redaction to prevent credential or
            # exfiltration-URL leakage into workflow results stored in history
            # or injected into parent chat.
            text = redact(text)
            if memory_scope is not None:
                await memory_scope.validate()
            return text
        finally:
            # Every successful acquire owns a lease, including stateful calls.
            # Returning it without cleanup keeps the named provider and history.
            # A step on its chat's process always ends its session there, so it
            # never idles on a process it does not own.
            try:
                sessions.release(key, cleanup=ephemeral)
                if ephemeral and (memory_scope is not None or shared):
                    await sessions.destroy(key)
            except Exception:  # noqa: BLE001 - cleanup must not mask the result
                logger.warning("workflow session lease release failed", exc_info=True)
            finally:
                shared_nodes.forget(key)

    return agent_fn
