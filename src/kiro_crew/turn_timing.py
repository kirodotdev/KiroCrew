"""Per-turn first-byte timing, logged when ``KIROCREW_TURN_TIMING=1``.

A bench aid for reading where a turn's time goes before its first model byte,
under load. One
record per top-level turn rides a context variable from the ``/api/chat``
handler into the turn task (``create_task`` copies the context, and the record
is a shared mutable object). The record is bound to the task that adopted it,
so only the turn's own task records gate waits and provider phases into it; a
task the turn starts (a warm-pool refill) inherits the context but skips the
record. The record opens at the handler
and is adopted at runner entry, not at the session claim, because the memory
preparation wait, the session dispatch lock and the worker-thread hops of turn
admission all sit before the claim. It is written to ``gateway.log`` as one
``turn_timing outcome=<outcome>`` line when the turn's first visible model
output arrives (``visible``), or when the turn ends without one
(``no_visible``, ``ended_at_open``, ``ended_at_slash_gate``). Every field is
on every line; a span the turn never reached reads ``-``. An SSE request also
logs one ``turn_timing stage=sse_first_frame`` line at its first content frame.

Gate waits come from ``start_priority.notify_start_queue``, which each of the
three start gates (cold-start, spawn admission, session/new) already calls at
acquire with ``(wait_ms, queue)``; provider phases come from the ``phases``
map of the provider start. Nothing is timed twice. Waits and phases are each
summed over the turn, which pays them twice when it claims a replacement
session. ``spawn_init_ms`` includes the spawn-admission wait and
``session_new_ms`` includes the session/new wait, so pure spawn time is
``spawn_init_ms - spawn_admission_wait_ms`` and pure session/new time is
``session_new_ms - session_new_wait_ms``.
``exec_q0`` and ``exec_q_claim`` are the default executor's (``mc-default``)
work-queue depth at turn start and at claim start.
``pre_claim_ms`` is also split into the eight ``pc_*_ms`` spans between the
:data:`PRE_CLAIM_MARKS`, which add up to it on a turn that passes every mark.

``t0_epoch_ms`` is the record's start in epoch ms and ``acp_sid`` the turn's ACP
session id, which join the line to the engine's ``kiro.log`` (the model's side of
a probe is read there). ``tools`` names each tool call the stream reported before the line, with when it
was first seen and how long until its terminal status. ``steps`` names the awaits of the session preparation (``prep.<await>``, in
``acp.runtime_session_create.create_session``) and of the runtime placement
(``place.<await>``, in ``providers.chat_share``) and of the prompt build
(``prompt.<await>``, from ``claim_end`` to ``prompt_built``), each the ms since the group's
previous lap, summed by name; ``steps_dropped`` counts names past
``_MAX_STEPS``. ``loop_lag_n``, ``loop_lag_p50_ms``, ``loop_lag_max_ms`` and
``claim_lag_max_ms`` are the event loop's ``call_soon`` delay sampled every
100 ms over the turn and over its claim, and a person's (``sse``) preparation
logs ``turn_timing stage=prep_stacks`` lines (:mod:`kiro_crew.turn_timing_probe`).
``mcp_ready`` names each required server as configured, as ``tools=`` names a
server: a name holding a space or ``=`` would split a parser that splits on them.

Count starts from ``turn_timing`` lines or ``acp_cold_start stage=spawn``
lines, never from the outer gate's ``session_cold_start stage=queue_wait``
lines: that gate logs only waits of ``START_QUEUE_LOG_MIN_MS`` or more.

The ``kiro_crew.turn_timing`` logger alone is set to INFO when enabled, so the
line appears at the default ``agent.log_level`` of WARNING without turning on
every other INFO line in the gateway, which would change the load being
measured. With the variable unset every record function returns after one
boolean test and the logger level is left alone.

Nothing here reaches a WebSocket or SSE frame: gate depth and wait reveal
other users' activity. Nothing records outside the flag either: an always-on
metric on this path would build the metrics recorder on the event loop at the
first spawn admission.
"""

from __future__ import annotations

import contextvars
import logging
import os
import time
from time import time as _wall_clock
from typing import Any

from kiro_crew import platform_compat

ENABLED = os.environ.get("KIROCREW_TURN_TIMING", "") == "1"

logger = logging.getLogger("kiro_crew.turn_timing")
if ENABLED:
    logger.setLevel(logging.INFO)

#: Start-queue name (``kiro_crew.start_priority``) -> record field.
_WAIT_FIELDS = {
    "cold-start": "cold_start_wait_ms",
    "spawn admission": "spawn_admission_wait_ms",
    "session/new": "session_new_wait_ms",
    "start place": "start_place_wait_ms",
}

#: The marks inside ``pre_claim_ms``, in the order a turn passes them
#: (``dashboard.chat_turn.turn_admission``); each adjacent pair is one span of the
#: line. A mark a turn did not pass leaves its two spans ``-``.
PRE_CLAIM_MARKS = (
    "dispatch_lock",
    "pre_claim_bindings",
    "pre_claim_owner",
    "pre_claim_execution",
    "pre_claim_mounts",
    "pre_claim_slot_saved",
    "pre_claim_session",
    "pre_claim_predecessor",
    "claim_start",
)
_PRE_CLAIM_FIELDS = (
    "pc_bindings_ms",
    "pc_owner_ms",
    "pc_execution_ms",
    "pc_mounts_ms",
    "pc_slot_save_ms",
    "pc_session_ms",
    "pc_predecessor_ms",
    "pc_tail_ms",
)

#: Provider start phase -> record field. ``session_load`` is a resume's
#: ``session/load``, logged beside ``session_new`` because a resume that falls
#: back to a new session pays both.
_PHASE_FIELDS = {
    "spawn_init": "spawn_init_ms",
    "session_load": "session_load_ms",
    "session_new": "session_new_ms",
    "set_model": "set_model_ms",
    # Parts of ``session_new`` (``acp.runtime_session_create``): the request itself,
    # the mode switch after it, and the wait for the managed MCP servers' reports.
    "session_new_rpc": "session_new_rpc_ms",
    "mode_switch": "mode_switch_ms",
    "mcp_wait": "mcp_wait_ms",
    # Inside ``mcp_wait``: from its start to the last of the session's own required
    # servers reporting (``acp.runtime_session_load._wait_managed_mcp``). The rest of
    # ``mcp_wait`` is the bounded waits after it (app servers, the first-prompt brief).
    "mcp_own_ready": "mcp_own_ready_ms",
    # From the start of the required-server wait (``acp.session_handle_mcp``) to the
    # first of those servers reporting ready; ``-`` when every one was ready at the start.
    "mcp_own_first": "mcp_own_first_ms",
    # The gateway's own parts of ``session_new``: building the request before the
    # session/new gate (server array, memory mode, steering documents, budget), and
    # registering the answered session before its mode switch (queue, handle,
    # watchdog, model and permission setup).
    "session_prep": "session_prep_ms",
    "session_register": "session_register_ms",
}

_current: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "kirocrew_turn_timing", default=None
)


def _default_executor_queue() -> int:
    """Items queued on the loop's default executor (``mc-default``), or -1."""
    try:
        import asyncio

        pool = getattr(asyncio.get_running_loop(), "_default_executor", None)
        queue = getattr(pool, "_work_queue", None)
        return int(queue.qsize()) if queue is not None else -1
    except Exception:
        return -1


def _owner_task() -> object | None:
    """The running task, or None outside a running loop."""
    try:
        import asyncio

        return asyncio.current_task()
    except RuntimeError:
        return None


def _owned(rec: dict[str, Any]) -> bool:
    """True when the caller runs in the task the record is bound to."""
    task = rec.get("task")
    return task is not None and task is _owner_task()


def now() -> float:
    """``time.monotonic()``, for a caller that opens the record later."""
    return time.monotonic()


def begin(slot_key: str, origin: str, t0: float | None = None) -> None:
    """Open a record for the turn about to start in this context."""
    if not ENABLED:
        return
    _current.set(
        {
            "t0": time.monotonic() if t0 is None else t0,
            # The wall clock is bound at import, so a test that freezes ``time`` keeps it.
            "t0_epoch": _wall_clock() - (0.0 if t0 is None else time.monotonic() - t0),
            "slot": slot_key,
            "origin": origin,
            "marks": {},
            "waits": {},
            "phases": {},
            "exec_q0": _default_executor_queue(),
            "emitted": False,
            "task": _owner_task(),
        }
    )
    from kiro_crew import turn_timing_probe

    turn_timing_probe.ensure_sampler()


def ensure(slot_key: str, origin: str) -> None:
    """Adopt the handler's record, or open one (queued, cron and drained turns).

    A record a runner already adopted belongs to an earlier turn whose task this
    one was started from, so it is never reused.
    """
    if not ENABLED:
        return
    rec = _current.get()
    if rec is None or rec["emitted"] or rec["slot"] != slot_key or "runner" in rec["marks"]:
        begin(slot_key, origin)
    else:
        rec["task"] = _owner_task()
    mark("runner")


def suspend() -> contextvars.Token[dict[str, Any] | None] | None:
    """Hide the open record from this context until :func:`resume`.

    For a turn that is not timed but runs in a timed turn's task and context (a
    nested ``/prompts get`` turn), so its gate waits and phases stay off the
    outer turn's line. ``None`` when timing is off or no record is open.
    """
    if not ENABLED or _current.get() is None:
        return None
    return _current.set(None)


def resume(token: contextvars.Token[dict[str, Any] | None] | None) -> None:
    """Give back the record :func:`suspend` hid; ``None`` is a no-op."""
    if token is not None:
        _current.reset(token)


def mark(name: str) -> None:
    """Record ms since the record opened, first occurrence wins."""
    if not ENABLED:
        return
    rec = _current.get()
    if rec is None or rec["emitted"]:
        return
    rec["marks"].setdefault(name, round((time.monotonic() - rec["t0"]) * 1000.0, 1))
    if name == "claim_start":
        rec.setdefault("exec_q_claim", _default_executor_queue())


def gate_acquired(queue: object, wait_ms: object) -> None:
    """Add one start-queue wait to the turn (called from ``notify_start_queue``)."""
    if not ENABLED:
        return
    if not isinstance(queue, str) or queue not in _WAIT_FIELDS:
        return
    if isinstance(wait_ms, bool) or not isinstance(wait_ms, (int, float)):
        return
    wait = float(wait_ms)
    rec = _current.get()
    if rec is None or rec["emitted"] or not _owned(rec):
        return
    field = _WAIT_FIELDS[queue]
    rec["waits"][field] = round(rec["waits"].get(field, 0.0) + wait, 1)


def phase(name: str, ms: float) -> None:
    """Add a provider start phase duration (it includes that phase's gate wait)."""
    if not ENABLED:
        return
    rec = _current.get()
    if rec is None or rec["emitted"] or not _owned(rec):
        return
    rec["phases"][name] = round(rec["phases"].get(name, 0.0) + float(ms), 1)


def own_first_ready(readiness: Any, start: float) -> None:
    """Add ``mcp_own_first`` once for the required-server wait that began at *start*,
    and note when each required server is first seen ready (``mcp_ready``).

    It lands at the first record after which one of ``readiness.required`` is ready.
    *start* is the wait's ``platform_compat.awake_now()``, so both are read on that clock.
    With the switch off nothing is read.
    """
    if not ENABLED:
        return
    rec = _current.get()
    if rec is None or rec["emitted"] or not _owned(rec):
        return
    ready = rec.setdefault("mcp_ready", {})
    pending = set(readiness.pending_names)
    for name in readiness.required:
        if name not in pending and name not in ready and len(ready) < _MAX_TOOLS:
            ready[name] = round((platform_compat.awake_now() - start) * 1000.0, 1)
    if rec.get("own_first_wait") == start:
        return
    if len(readiness.pending_names) < len(readiness.required):
        rec["own_first_wait"] = start
        phase("mcp_own_first", (platform_compat.awake_now() - start) * 1000.0)


#: The marks between the handler (``dispatched``) and the runner, in the order a
#: turn passes them; the line's ``start_marks`` gives each one present.
START_MARKS = ("turn_task_started", "background_admitted")

#: Most named steps one turn line carries; later ones are counted, not named.
_MAX_STEPS = 64


def lap_start(group: str) -> None:
    """Start timing the named awaits of *group* (``prep``, ``place``) for this turn."""
    if not ENABLED:
        return
    rec = _current.get()
    if rec is None or rec["emitted"] or not _owned(rec):
        return
    rec.setdefault("laps", {})[group] = time.monotonic()


def lap(group: str, name: str) -> None:
    """Add the time since *group*'s last lap to the step ``<group>.<name>``.

    Called right after an await returns, so the step is that await plus the code
    between it and the one before. Steps are summed by name over the turn.
    """
    if not ENABLED:
        return
    rec = _current.get()
    if rec is None or rec["emitted"] or not _owned(rec):
        return
    laps = rec.get("laps", {})
    if group not in laps:
        return
    now = time.monotonic()
    steps = rec.setdefault("steps", {})
    key = f"{group}.{name}"
    if key in steps or len(steps) < _MAX_STEPS:
        steps[key] = round(steps.get(key, 0.0) + (now - laps[group]) * 1000.0, 1)
    else:
        rec["steps_dropped"] = rec.get("steps_dropped", 0) + 1
    laps[group] = now


#: What the line names a tool by when the event carries no tool name: the event's
#: ``tool_kind`` when it is one of the ACP protocol's fixed ``ToolKind`` values, else
#: ``-``. Never the title: a harness's title can be the call's own argument (a shell
#: command, a path, a URL), and nothing of a call's input may reach the log.
_ACP_TOOL_KINDS = frozenset(
    {
        "read",
        "edit",
        "delete",
        "move",
        "search",
        "execute",
        "think",
        "fetch",
        "switch_mode",
        "other",
    }
)


def _tool_kind(kind: object) -> str:
    return f"kind:{kind}" if isinstance(kind, str) and kind in _ACP_TOOL_KINDS else "-"


#: Most tool calls one turn line names.
_MAX_TOOLS = 16


def tool_event(event: Any) -> None:
    """Time a tool call the turn's stream reports: first seen to its terminal status.

    Keyed by the call's id; named ``<server>/<tool>`` for an MCP tool, else the tool
    name. The line's ``tools`` field gives each as ``name@start_ms+dur_ms``.
    """
    if not ENABLED:
        return
    call_id = getattr(event, "tool_call_id", "") or ""
    kind = getattr(event, "kind", "")
    if not call_id or kind not in ("tool_call", "tool_call_update", "tool_result"):
        return
    rec = _current.get()
    if rec is None or rec["emitted"] or not _owned(rec):
        return
    tools = rec.setdefault("tools", {})
    now = round((time.monotonic() - rec["t0"]) * 1000.0, 1)
    entry = tools.get(call_id)
    if entry is None:
        if len(tools) >= _MAX_TOOLS:
            return
        server = getattr(event, "mcp_server_name", "") or ""
        name = getattr(event, "tool_name", "") or _tool_kind(getattr(event, "tool_kind", ""))
        entry = tools[call_id] = {"name": f"{server}/{name}" if server else name, "start": now}
    from kiro_crew.agent_sdk.drivers.acp_vocab import TERMINAL_TOOL_STATUSES

    done = kind == "tool_result" or getattr(event, "tool_status", "") in TERMINAL_TOOL_STATUSES
    if done and "end" not in entry:
        entry["end"] = now


def note_attended(attended: bool) -> None:
    """Record whether this turn's slot is a person's (attended); only those take stacks."""
    if not ENABLED:
        return
    rec = _current.get()
    if rec is not None and not rec["emitted"]:
        rec["attended"] = attended is True


def pool_call(func: Any) -> Any:
    """*func*, or for a timed turn a wrapper that times it in its pool thread.

    The wrapper records when the thread starts and ends the call; the turn line's
    ``steps`` then carry ``embed.queued`` (await to thread start) and
    ``embed.running``, and the call's own :func:`segment` laps (``msg.<name>``).
    With the switch off *func* itself comes back, so nothing is wrapped.
    """
    if not ENABLED:
        return func
    rec = _current.get()
    if rec is None or rec["emitted"] or not _owned(rec):
        return func
    submitted = time.monotonic()

    def _timed(*args: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        rec["seg_t"] = started
        try:
            return func(*args, **kwargs)
        finally:
            ended = time.monotonic()
            rec.pop("seg_t", None)
            # Nothing once the turn's line is written: an abandoned build can outlive
            # its awaiter, and the line it would add to is gone.
            if not rec["emitted"]:
                steps = rec.setdefault("steps", {})
                for key, ms in (
                    ("embed.queued", (started - submitted) * 1000.0),
                    ("embed.running", (ended - started) * 1000.0),
                ):
                    steps[key] = round(steps.get(key, 0.0) + ms, 1)

    return _timed


def segment(name: str) -> None:
    """Inside a call :func:`pool_call` wrapped: add the time since its previous
    segment (or its start) to the step ``msg.<name>``. Elsewhere a no-op."""
    if not ENABLED:
        return
    rec = _current.get()
    seg_t = None if rec is None else rec.get("seg_t")
    if rec is None or seg_t is None or rec["emitted"]:
        return
    now = time.monotonic()
    steps = rec.setdefault("steps", {})
    key = f"msg.{name}"
    if key in steps or len(steps) < _MAX_STEPS:
        steps[key] = round(steps.get(key, 0.0) + (now - seg_t) * 1000.0, 1)
    else:
        rec["steps_dropped"] = rec.get("steps_dropped", 0) + 1
    rec["seg_t"] = now


def prep_window_open() -> object:
    """Arm the stack captures of a person's session preparation; None when not armed."""
    if not ENABLED:
        return None
    rec = _current.get()
    if rec is None or rec["emitted"] or not _owned(rec) or rec.get("attended") is not True:
        return None
    from kiro_crew import turn_timing_probe

    return turn_timing_probe.prep_window_open(rec["slot"], rec["origin"], rec["task"])


def prep_window_close(window: object) -> None:
    """End the captures :func:`prep_window_open` armed; None is a no-op."""
    if window is None:
        return
    from kiro_crew import turn_timing_probe

    turn_timing_probe.prep_window_close(window)


def note(**fields: object) -> None:
    """Attach small scalar facts (is_new, resumed, priority)."""
    if not ENABLED:
        return
    rec = _current.get()
    if rec is None or rec["emitted"]:
        return
    rec.setdefault("notes", {}).update(fields)


def _cpu_ticks(pid: int) -> int:
    """utime + stime of *pid* from ``/proc/<pid>/stat``, or -1 where unreadable."""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return int(fields[11]) + int(fields[12])
    except (OSError, IndexError, ValueError):
        return -1


def note_runtime(client: object) -> None:
    """At the prompt's hand-off: which engine process runs this turn, how many
    sessions lease it, and its CPU ticks so far (``runtime_cpu0``; the first event
    adds ``runtime_cpu1``). Bench aid: a person's turn waiting inside a shared
    engine shows as many co-tenants and CPU spent between the two marks."""
    if not ENABLED:
        return
    rec = _current.get()
    if rec is None or rec["emitted"] or not _owned(rec):
        return
    from kiro_crew.crew_log.emit_state import session_id_of

    note(acp_sid=session_id_of(client) or "-")
    # The provider (``AcpProvider``) holds the session provider, which holds the runtime.
    runtime = getattr(client, "_runtime", None) or getattr(
        getattr(client, "_client", None), "_runtime", None
    )
    pid = getattr(runtime, "pid", None)
    if not isinstance(pid, int):
        return
    from kiro_crew.runtime_ownership import RUNTIME_OWNERSHIP

    rec["runtime_pid"] = pid
    note(
        runtime_pid=pid,
        runtime_sessions=len(RUNTIME_OWNERSHIP.lease_keys_on_pid(pid)),
        runtime_cpu0=_cpu_ticks(pid),
    )


def note_first_event() -> None:
    """The engine's CPU ticks at this turn's first event (see :func:`note_runtime`)."""
    if not ENABLED:
        return
    rec = _current.get()
    if rec is None or rec["emitted"] or "runtime_pid" not in rec:
        return
    if "runtime_cpu1" not in rec.get("notes", {}):
        note(runtime_cpu1=_cpu_ticks(rec["runtime_pid"]))


def emit(outcome: str) -> None:
    """Write the record once, then close it."""
    if not ENABLED:
        return
    rec = _current.get()
    if rec is None or rec["emitted"]:
        return
    rec["emitted"] = True
    marks = rec["marks"]
    waits = rec["waits"]
    phases = rec["phases"]
    notes = rec.get("notes", {})

    def span(a: str, b: str) -> str:
        if a in marks and b in marks:
            return f"{marks[b] - marks[a]:.1f}"
        return "-"

    def at(name: str) -> str:
        return f"{marks[name]:.1f}" if name in marks else "-"

    parts = [
        "turn_timing",
        f"outcome={outcome}",
        f"slot={rec['slot']}",
        f"origin={rec['origin']}",
        f"total_ms={(time.monotonic() - rec['t0']) * 1000.0:.1f}",
        f"t0_epoch_ms={rec['t0_epoch'] * 1000.0:.0f}",
        f"exec_q0={rec['exec_q0']}",
        f"exec_q_claim={rec.get('exec_q_claim', -1)}",
        f"handler_ms={at('dispatched')}",
        f"task_start_ms={span('dispatched', 'runner')}",
        f"pre_admit_ms={span('runner', 'admit_start')}",
        f"memory_wait_ms={span('admit_start', 'memory_ready')}",
        f"admit_prelude_ms={span('memory_ready', 'dispatch_lock')}",
        f"pre_claim_ms={span('dispatch_lock', 'claim_start')}",
        *(
            f"{field}={span(start, end)}"
            for start, end, field in zip(
                PRE_CLAIM_MARKS[:-1], PRE_CLAIM_MARKS[1:], _PRE_CLAIM_FIELDS, strict=True
            )
        ),
        f"claim_ms={span('claim_start', 'claim_end')}",
        f"build_prompt_ms={span('claim_end', 'prompt_built')}",
        f"dispatch_gates_ms={span('prompt_built', 'stream_open')}",
        f"first_event_ms={span('stream_open', 'first_event')}",
        f"first_visible_ms={at('first_visible')}",
    ]
    for field in _WAIT_FIELDS.values():
        parts.append(f"{field}={waits.get(field, 0.0):.1f}")
    for name, field in _PHASE_FIELDS.items():
        parts.append(f"{field}={phases[name]:.1f}" if name in phases else f"{field}=-")
    for key in ("is_new", "resumed", "priority"):
        parts.append(f"{key}={notes.get(key, '-')}")
    for key, value in sorted(notes.items()):
        if key not in ("is_new", "resumed", "priority"):
            parts.append(f"{key}={value}")
    # Copies, each taken in one step: a pool thread an abandoned build left running can
    # still add to these dicts while the line is built.
    tools = dict(rec.get("tools", {})).values()
    parts.append(
        "tools="
        + (
            ",".join(
                f"{t['name']}@{t['start']:.1f}+"
                + (f"{t['end'] - t['start']:.1f}" if "end" in t else "-")
                for t in tools
            )
            or "-"
        )
    )
    ready = dict(rec.get("mcp_ready", {}))
    parts.append("mcp_ready=" + (",".join(f"{k}:{v:.1f}" for k, v in ready.items()) or "-"))
    parts.append(
        "start_marks=" + (",".join(f"{k}:{marks[k]:.1f}" for k in START_MARKS if k in marks) or "-")
    )
    steps = dict(rec.get("steps", {}))
    parts.append("steps=" + (",".join(f"{k}:{v:.1f}" for k, v in steps.items()) or "-"))
    parts.append(f"steps_dropped={rec.get('steps_dropped', 0)}")
    from kiro_crew import turn_timing_probe

    now = time.monotonic()
    claim = None
    if "claim_start" in marks and "claim_end" in marks:
        claim = (rec["t0"] + marks["claim_start"] / 1000.0, rec["t0"] + marks["claim_end"] / 1000.0)
    parts.extend(turn_timing_probe.lag_fields(rec["t0"], claim, now))
    logger.info(" ".join(parts))


def stage_open() -> dict[str, Any] | None:
    """Open a record for one request that is not a turn (a chat create), or None.

    Its marks are ms since it opened; :func:`stage_emit` writes them as one
    ``turn_timing stage=<name>`` line. With timing off every call is a no-op.
    """
    if not ENABLED:
        return None
    return {"t0": time.monotonic(), "marks": {}}


def stage_mark(rec: dict[str, Any] | None, name: str) -> None:
    """Record ms since *rec* opened, first occurrence wins; None is a no-op."""
    if rec is None:
        return
    rec["marks"].setdefault(name, round((time.monotonic() - rec["t0"]) * 1000.0, 1))


def stage_emit(rec: dict[str, Any] | None, stage: str, slot_key: str) -> None:
    """Write *rec* as one line, in the order its marks were taken; None is a no-op."""
    if rec is None:
        return
    marks = " ".join(f"{name}_ms={ms:.1f}" for name, ms in rec["marks"].items())
    logger.info(
        "turn_timing stage=%s slot=%s total_ms=%.1f %s",
        stage,
        slot_key,
        (time.monotonic() - rec["t0"]) * 1000.0,
        marks,
    )


def sse_first_frame(slot_key: str) -> None:
    """The handler wrote this turn's first SSE content frame."""
    if not ENABLED:
        return
    rec = _current.get()
    if rec is None or rec.get("sse_logged"):
        return
    rec["sse_logged"] = True
    logger.info(
        "turn_timing stage=sse_first_frame slot=%s first_frame_ms=%.1f",
        slot_key,
        (time.monotonic() - rec["t0"]) * 1000.0,
    )
