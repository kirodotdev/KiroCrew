"""Per-turn first-byte timing: every turn's line when ``KIROCREW_TURN_TIMING=1``,
and a slow preparation's line always.

A bench aid for reading where a turn's time goes before its first model byte,
under load, and the record a slow turn's warning is cut from. One record
per top-level turn or monitor wake rides a context variable from the ``/api/chat``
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

Count starts from ``turn_timing`` lines or ``acp_cold_start stage=spawn``
lines, never from the outer gate's ``session_cold_start stage=queue_wait``
lines: that gate logs only waits of ``START_QUEUE_LOG_MIN_MS`` or more.

The ``kiro_crew.turn_timing`` logger alone is set to INFO when enabled, so the
line appears at the default ``agent.log_level`` of WARNING without turning on
every other INFO line in the gateway, which would change the load being
measured. With the variable unset the logger level is left alone and no
``turn_timing`` line is written.

The record itself is kept whatever the flag says: it is a few dict writes per
turn. When a turn's preparation -- from the record's start to its stream
opening, or to its end when it never opened one -- reaches
:data:`SLOW_PREPARATION_SECS`, :func:`emit` also writes one ``turn-anomaly``
WARNING line (``tracing.turn_anomalies.write``, so it shares that line's tag
and rate limit, keyed by slot) with ``reasons: ["slow_preparation"]`` and the same
spans, waits and phases in seconds. ``gateway.log`` keeps WARNING and above by
default, so this is the line that names where a stalled turn waited; a stream
anomaly is timed from the stream's start and never sees this part of the turn.

Nothing here reaches a WebSocket or SSE frame: gate depth and wait reveal
other users' activity. Nothing here records a metric either: an always-on
metric on this path would build the metrics recorder on the event loop at the
first spawn admission.
"""

from __future__ import annotations

import contextvars
import logging
import os
import time
from typing import Any

from kiro_crew.edition_locks import runtime_fabric_on

ENABLED = os.environ.get("KIROCREW_TURN_TIMING", "") == "1"

logger = logging.getLogger("kiro_crew.turn_timing")
if ENABLED:
    logger.setLevel(logging.INFO)

#: Start-queue name (``kiro_crew.start_priority``) -> record field.
_WAIT_FIELDS = {
    "cold-start": "cold_start_wait_ms",
    "spawn admission": "spawn_admission_wait_ms",
    "session/new": "session_new_wait_ms",
}

#: Provider start phase -> record field. ``session_load`` is a resume's
#: ``session/load``, logged beside ``session_new`` because a resume that falls
#: back to a new session pays both.
_PHASE_FIELDS = {
    "spawn_init": "spawn_init_ms",
    "session_load": "session_load_ms",
    "session_new": "session_new_ms",
    "set_model": "set_model_ms",
}

#: A turn whose preparation took at least this many seconds writes a
#: ``turn-anomaly`` line, flag or not. Above a cold start's spawn and
#: session/new on an idle host, and far below a stall someone has to stop.
SLOW_PREPARATION_SECS = 60.0

#: ``(field, from mark, to mark)`` for every span a line reports, in turn order.
#: A ``None`` from mark reads the to mark's offset from the record's start. The
#: spans from ``dispatch_prep_ms`` to ``build_finish_ms`` split
#: ``build_prompt_ms`` into the steps of ``_turn_dispatch_prep`` and
#: ``_turn_build_prompt``; a turn that skips the context build (a slash command,
#: an observe turn) reads ``-`` for them.
_SPANS = (
    ("handler_ms", None, "dispatched"),
    ("task_start_ms", "dispatched", "runner"),
    ("pre_admit_ms", "runner", "admit_start"),
    ("memory_wait_ms", "admit_start", "memory_ready"),
    ("admit_prelude_ms", "memory_ready", "dispatch_lock"),
    ("pre_claim_ms", "dispatch_lock", "claim_start"),
    ("claim_ms", "claim_start", "claim_end"),
    ("build_prompt_ms", "claim_end", "prompt_built"),
    ("dispatch_prep_ms", "claim_end", "dispatch_prep_done"),
    ("build_admission_ms", "dispatch_prep_done", "build_admitted"),
    ("replay_ms", "build_admitted", "replay_built"),
    ("inputs_ms", "replay_built", "store_ready"),
    ("prewarm_ms", "store_ready", "prewarmed"),
    ("context_build_ms", "prewarmed", "context_built"),
    ("build_finish_ms", "context_built", "prompt_built"),
    ("dispatch_gates_ms", "prompt_built", "stream_open"),
    ("first_event_ms", "stream_open", "first_event"),
    ("first_visible_ms", None, "first_visible"),
)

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
    _current.set(
        {
            "t0": time.monotonic() if t0 is None else t0,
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
    if ENABLED and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        turn_timing_fabric.begin(t0)


def ensure(slot_key: str, origin: str) -> None:
    """Adopt the handler's record, or open one (queued, cron and drained turns).

    A record a runner already adopted belongs to an earlier turn whose task this
    one was started from, so it is never reused.
    """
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
    outer turn's line. ``None`` when no record is open.
    """
    if _current.get() is None:
        return None
    return _current.set(None)


def resume(token: contextvars.Token[dict[str, Any] | None] | None) -> None:
    """Give back the record :func:`suspend` hid; ``None`` is a no-op."""
    if token is not None:
        _current.reset(token)


def mark_hidden(token: contextvars.Token[dict[str, Any] | None] | None, name: str) -> None:
    """:func:`mark` on the record :func:`suspend` hid behind *token*.

    The runner calls it for a nested ``/prompts get`` turn's ``stream_open``:
    that turn streams its outer turn's reply, so the outer turn prepared until
    then, not for its whole life. Only from the record's own task, which a
    nested turn shares; an untimed turn another task started never ends this
    record's preparation. ``None`` is a no-op.
    """
    rec = token.old_value if token is not None else None
    if not isinstance(rec, dict) or rec["emitted"] or not _owned(rec):
        return
    rec["marks"].setdefault(name, round((time.monotonic() - rec["t0"]) * 1000.0, 1))


def mark(name: str) -> None:
    """Record ms since the record opened, first occurrence wins."""
    rec = _current.get()
    if rec is None or rec["emitted"]:
        return
    rec["marks"].setdefault(name, round((time.monotonic() - rec["t0"]) * 1000.0, 1))
    if name == "claim_start":
        rec.setdefault("exec_q_claim", _default_executor_queue())


def gate_acquired(queue: object, wait_ms: object) -> None:
    """Add one start-queue wait to the turn (called from ``notify_start_queue``)."""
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
    rec = _current.get()
    if rec is None or rec["emitted"] or not _owned(rec):
        return
    rec["phases"][name] = round(rec["phases"].get(name, 0.0) + float(ms), 1)


def note(**fields: object) -> None:
    """Attach small scalar facts (is_new, resumed, priority)."""
    rec = _current.get()
    if rec is None or rec["emitted"]:
        return
    rec.setdefault("notes", {}).update(fields)


def _spans(marks: dict[str, float]) -> dict[str, float | None]:
    """Every :data:`_SPANS` field in ms, ``None`` for one the turn never reached."""
    out: dict[str, float | None] = {}
    for field, start, end in _SPANS:
        if end not in marks or (start is not None and start not in marks):
            out[field] = None
        else:
            out[field] = marks[end] - (marks[start] if start is not None else 0.0)
    return out


def emit(outcome: str) -> None:
    """Close the record once: its INFO line under the flag, and its slow
    preparation line whatever the flag says."""
    rec = _current.get()
    if rec is None or rec["emitted"]:
        return
    rec["emitted"] = True
    total_ms = (time.monotonic() - rec["t0"]) * 1000.0
    spans = _spans(rec["marks"])
    if ENABLED:
        logger.info(_line(rec, outcome, total_ms, spans))
    # A turn that opened its stream prepared until then (for a ``/prompts get``
    # turn, until its nested turn's stream opened: :func:`mark_hidden`); one
    # that never did prepared for its whole life (refused, stopped, failed, or
    # cancelled by a gateway shutdown).
    preparation_ms = rec["marks"].get("stream_open", total_ms)
    if preparation_ms >= SLOW_PREPARATION_SECS * 1000.0:
        _warn_slow_preparation(rec, outcome, preparation_ms, spans)


def _line(
    rec: dict[str, Any], outcome: str, total_ms: float, spans: dict[str, float | None]
) -> str:
    """The flag's ``turn_timing`` line: every field, ``-`` for a span not reached."""
    waits = rec["waits"]
    phases = rec["phases"]
    notes = rec.get("notes", {})
    parts = [
        "turn_timing",
        f"outcome={outcome}",
        f"slot={rec['slot']}",
        f"origin={rec['origin']}",
        f"total_ms={total_ms:.1f}",
        f"exec_q0={rec['exec_q0']}",
        f"exec_q_claim={rec.get('exec_q_claim', -1)}",
    ]
    for field, ms in spans.items():
        parts.append(f"{field}={ms:.1f}" if ms is not None else f"{field}=-")
    for field in _WAIT_FIELDS.values():
        parts.append(f"{field}={waits.get(field, 0.0):.1f}")
    for name, field in _PHASE_FIELDS.items():
        parts.append(f"{field}={phases[name]:.1f}" if name in phases else f"{field}=-")
    for key in ("is_new", "resumed", "priority"):
        parts.append(f"{key}={notes.get(key, '-')}")
    for key, value in sorted(notes.items()):
        if key not in ("is_new", "resumed", "priority"):
            parts.append(f"{key}={value}")
    if runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        parts.extend(turn_timing_fabric.line_fields(rec))
    return " ".join(parts)


def _seconds(ms: float) -> float:
    return round(ms / 1000.0, 1)


def _warn_slow_preparation(
    rec: dict[str, Any], outcome: str, preparation_ms: float, spans: dict[str, float | None]
) -> None:
    """Write the ``slow_preparation`` turn-anomaly line for *rec*.

    Only the spans the turn reached are listed, under their field names without
    ``_ms`` and in seconds like every other turn-anomaly timing. Best-effort: the
    turn has ended either way.
    """
    from kiro_crew.tracing import turn_anomalies  # lazy: loads the tracing package

    notes = rec.get("notes", {})
    record: dict[str, Any] = {
        "stage": "preparation",
        "reasons": ["slow_preparation"],
        "slot": str(rec["slot"])[:256],
        "origin": rec["origin"],
        "outcome": outcome,
        "reached_provider": "stream_open" in rec["marks"],
        "preparation_s": _seconds(preparation_ms),
        "spans_s": {
            field.removesuffix("_ms"): _seconds(ms) for field, ms in spans.items() if ms is not None
        },
        "waits_s": {
            field.removesuffix("_ms"): _seconds(ms) for field, ms in rec["waits"].items() if ms
        },
        "phases_s": {name: _seconds(ms) for name, ms in rec["phases"].items()},
        "exec_q0": rec["exec_q0"],
        "exec_q_claim": rec.get("exec_q_claim", -1),
    }
    for key in ("is_new", "resumed", "priority"):
        if key in notes:
            record[key] = notes[key]
    try:
        turn_anomalies.write(record)
    except Exception:
        logger.debug("slow preparation line failed", exc_info=True)


# The runtime fabric's timing points. Each returns at once with timing or the switch
# off (with *func* itself for ``pool_call``, None for ``prep_window_open`` and
# ``stage_open``); with both on it runs the same-named function of
# :mod:`kiro_crew.turn_timing_fabric`. ``fabric_mark`` and ``fabric_phase`` run this
# module's own :func:`mark` and :func:`phase` for a name main does not record, and
# ``fabric_start_step`` runs :func:`phase` for a step of main's session start.


def fabric_mark(name: str) -> None:
    if ENABLED and runtime_fabric_on():
        mark(name)


def fabric_phase(name: str, ms: float) -> None:
    if ENABLED and runtime_fabric_on():
        phase(name, ms)


#: Main's ``session_new`` steps (``acp.runtime_session_create._add_start_phase``) by
#: the fabric phase each one times: the request's preparation, the request, the mode
#: switch, and the wait for the session's MCP servers.
_FABRIC_START_STEPS = {
    "session_new.compose": "session_prep",
    "session_new.rpc": "session_new_rpc",
    "session_new.mode": "mode_switch",
    "session_new.mcp_ready": "mcp_wait",
}


def fabric_start_step(name: str, started: float) -> None:
    if ENABLED and runtime_fabric_on() and name in _FABRIC_START_STEPS:
        phase(_FABRIC_START_STEPS[name], (time.monotonic() - started) * 1000.0)


def own_first_ready(readiness: Any, start: float) -> None:
    if ENABLED and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        turn_timing_fabric.own_first_ready(readiness, start)


def lap_start(group: str) -> None:
    if ENABLED and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        turn_timing_fabric.lap_start(group)


def lap(group: str, name: str) -> None:
    if ENABLED and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        turn_timing_fabric.lap(group, name)


def tool_event(event: Any) -> None:
    if ENABLED and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        turn_timing_fabric.tool_event(event)


def note_attended(attended: bool) -> None:
    if ENABLED and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        turn_timing_fabric.note_attended(attended)


def pool_call(func: Any) -> Any:
    if ENABLED and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        return turn_timing_fabric.pool_call(func)
    return func


def segment(name: str) -> None:
    if ENABLED and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        turn_timing_fabric.segment(name)


def prep_window_open() -> object:
    if ENABLED and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        return turn_timing_fabric.prep_window_open()
    return None


def prep_window_close(window: object) -> None:
    if window is not None and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        turn_timing_fabric.prep_window_close(window)


def note_runtime(client: object) -> None:
    if ENABLED and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        turn_timing_fabric.note_runtime(client)


def note_first_event() -> None:
    if ENABLED and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        turn_timing_fabric.note_first_event()


def stage_open() -> dict[str, Any] | None:
    if ENABLED and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        return turn_timing_fabric.stage_open()
    return None


def stage_mark(rec: dict[str, Any] | None, name: str) -> None:
    if rec is not None and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        turn_timing_fabric.stage_mark(rec, name)


def stage_emit(rec: dict[str, Any] | None, stage: str, slot_key: str) -> None:
    if rec is not None and runtime_fabric_on():
        from kiro_crew import turn_timing_fabric  # noqa: PLC0415 -- on only

        turn_timing_fabric.stage_emit(rec, stage, slot_key)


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
