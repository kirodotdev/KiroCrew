"""The runtime fabric's half of :mod:`kiro_crew.turn_timing`, loaded only with the switch on.

:mod:`kiro_crew.turn_timing` keeps main's record, its ``turn_timing`` line and its
slow-preparation line. Each of its seams reads the switch and calls in here only when
it is on, so with the switch off a ``KIROCREW_TURN_TIMING=1`` line carries main's
fields and nothing else. With the switch on the line is main's, every field in main's
order, then the fields of :func:`line_fields`.

With the switch on the line adds:
``pre_claim_ms`` split into the eight ``pc_*_ms`` spans between the
:data:`PRE_CLAIM_MARKS`, which add up to it on a turn that passes every mark;
``start_place_wait_ms``, the turn's waits for a start place (:func:`place_wait`); and
the parts of ``session_new`` (:data:`FABRIC_PHASE_FIELDS`).

``t0_epoch_ms`` is the record's start in epoch ms and ``acp_sid`` the turn's ACP
session id, which join the line to the engine's ``kiro.log`` (the model's side of
a probe is read there). ``tools`` names each tool call the stream reported before the line, with when it
was first seen and how long until its terminal status: a sample, not every call of the turn. It holds
at most ``_MAX_TOOLS`` (16) calls, and only those announced before the line is written, at the turn's
first text or thinking chunk (or its end); ``tools_dropped`` counts the calls announced in that window
once 16 were held, and a call after the line is in neither, so the field is no denominator for a
turn's tool calls. ``steps`` names the awaits of the
runtime placement (``place.<await>``, in ``providers.chat_share``) and of the prompt build
(``prompt.<await>``, from ``claim_end`` to ``prompt_built``), each the ms since the group's
previous lap, summed by name; ``steps_dropped`` counts names past
``_MAX_STEPS``. ``loop_lag_n``, ``loop_lag_p50_ms``, ``loop_lag_max_ms`` and
``claim_lag_max_ms`` are the event loop's ``call_soon`` delay sampled every
100 ms over the turn and over its claim, and a person's (``sse``) preparation
logs ``turn_timing stage=prep_stacks`` lines (:mod:`kiro_crew.turn_timing_probe`).
``mcp_ready`` names each required server as configured, as ``tools=`` names a
server: a name holding a space or ``=`` would split a parser that splits on them.
"""

from __future__ import annotations

from time import time as _wall_clock
from typing import Any

from kiro_crew import platform_compat
from kiro_crew import turn_timing as _tt
from kiro_crew.constants import MAX_SHORT_STRING

#: The record field of a wait for a start place (``runtime_ownership_leases_fabric``).
START_PLACE_WAIT_FIELD = "start_place_wait_ms"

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

#: Provider start phase -> record field, for the phases main's table does not name: the
#: parts of ``session_new``.
FABRIC_PHASE_FIELDS = {
    # Parts of ``session_new``, timed by main's steps (``acp.runtime_session_create``,
    # ``session_new.rpc``, ``.mode`` and ``.mcp_ready``): the request itself, the mode
    # switch after it, and the wait for the session's MCP servers' reports.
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
    # session/new gate (server array, memory mode, steering documents, budget; main's
    # ``session_new.compose`` step), and registering the answered session before its
    # mode switch (queue, handle, watchdog, model and permission setup).
    "session_prep": "session_prep_ms",
    "session_register": "session_register_ms",
}


def begin(t0: float | None) -> None:
    """After main's :func:`kiro_crew.turn_timing.begin`: the record's wall-clock start
    and the loop-lag sampler."""
    rec = _tt._current.get()
    if rec is None:
        return
    # The wall clock is bound at import, so a test that freezes ``time`` keeps it.
    rec["t0_epoch"] = _wall_clock() - (0.0 if t0 is None else _tt.time.monotonic() - t0)
    from kiro_crew import turn_timing_probe

    turn_timing_probe.ensure_sampler()


def place_wait(wait_ms: float) -> None:
    """Add one wait for a start place to the turn, whatever the timing flag says, as
    main's :func:`kiro_crew.turn_timing.gate_acquired` adds its gates' waits: main's
    slow-preparation line lists every wait of the record, so it names this one too."""
    rec = _tt._current.get()
    if rec is None or rec["emitted"] or not _tt._owned(rec):
        return
    waits = rec["waits"]
    waits[START_PLACE_WAIT_FIELD] = round(waits.get(START_PLACE_WAIT_FIELD, 0.0) + wait_ms, 1)


def own_first_ready(readiness: Any, start: float) -> None:
    """Add ``mcp_own_first`` once for the required-server wait that began at *start*,
    and note when each required server is first seen ready (``mcp_ready``).

    It lands at the first record after which one of ``readiness.required`` is ready.
    *start* is the wait's ``platform_compat.awake_now()``; ``mcp_own_ready`` is read on that
    clock too, from before the wait began, so ``mcp_own_first`` is never the later one.
    With the switch off nothing is read.
    """
    if not _tt.ENABLED:
        return
    rec = _tt._current.get()
    if rec is None or rec["emitted"] or not _tt._owned(rec):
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
        _tt.phase("mcp_own_first", (platform_compat.awake_now() - start) * 1000.0)


#: The marks between the handler (``dispatched``) and the runner, in the order a
#: turn passes them; the line's ``start_marks`` gives each one present.
START_MARKS = ("turn_task_started", "background_admitted")

#: Most named steps one turn line carries; later ones are counted, not named.
_MAX_STEPS = 64


def lap_start(group: str) -> None:
    """Start timing the named awaits of *group* (``place``, ``prompt``) for this turn."""
    if not _tt.ENABLED:
        return
    rec = _tt._current.get()
    if rec is None or rec["emitted"] or not _tt._owned(rec):
        return
    rec.setdefault("laps", {})[group] = _tt.time.monotonic()


def lap(group: str, name: str) -> None:
    """Add the time since *group*'s last lap to the step ``<group>.<name>``.

    Called right after an await returns, so the step is that await plus the code
    between it and the one before. Steps are summed by name over the turn.
    """
    if not _tt.ENABLED:
        return
    rec = _tt._current.get()
    if rec is None or rec["emitted"] or not _tt._owned(rec):
        return
    laps = rec.get("laps", {})
    if group not in laps:
        return
    now = _tt.time.monotonic()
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


#: Most tool calls one turn line names; later ones are counted (``tools_dropped``), not named.
_MAX_TOOLS = 16


def tool_event(event: Any) -> None:
    """Time a tool call the turn's stream reports: first seen to its terminal status.

    A result that streams while the call still runs (``in_progress``) ends nothing.
    Keyed by the call's id in its bounded form (``liveness_key``); named ``<server>/<tool>`` for an MCP tool, else the tool
    name. The line's ``tools`` field gives each as ``name@start_ms+dur_ms``. Past
    :data:`_MAX_TOOLS` a call is not timed; its announcement (``tool_call``) adds one
    to ``tools_dropped``.
    """
    if not _tt.ENABLED:
        return
    from kiro_crew.acp._dispatch_parts.tool_call_provenance import liveness_key

    call_id = liveness_key(getattr(event, "tool_call_id", ""))
    kind = getattr(event, "kind", "")
    if not call_id or kind not in ("tool_call", "tool_call_update", "tool_result"):
        return
    rec = _tt._current.get()
    if rec is None or rec["emitted"] or not _tt._owned(rec):
        return
    tools = rec.setdefault("tools", {})
    now = round((_tt.time.monotonic() - rec["t0"]) * 1000.0, 1)
    entry = tools.get(call_id)
    if entry is None:
        if len(tools) >= _MAX_TOOLS:
            if kind == "tool_call":
                rec["tools_dropped"] = rec.get("tools_dropped", 0) + 1
            return
        server = getattr(event, "mcp_server_name", "") or ""
        name = getattr(event, "tool_name", "") or _tool_kind(getattr(event, "tool_kind", ""))
        full = f"{server}/{name}" if server else name
        entry = tools[call_id] = {"name": full[:MAX_SHORT_STRING], "start": now}
    from kiro_crew.agent_sdk.drivers.acp_vocab import TERMINAL_TOOL_STATUSES

    if "done" in entry:
        return
    status = getattr(event, "tool_status", "")
    if status in TERMINAL_TOOL_STATUSES:
        entry["done"] = True
        entry["end"] = now
    elif kind == "tool_result" and not status:
        # A result read back from kiro-cli's session file names no status: its time
        # stands until a terminal status or a later such result replaces it.
        entry["end"] = now


def note_attended(attended: bool) -> None:
    """Record whether this turn's slot is a person's (attended); only those take stacks."""
    if not _tt.ENABLED:
        return
    rec = _tt._current.get()
    if rec is not None and not rec["emitted"]:
        rec["attended"] = attended is True


def pool_call(func: Any) -> Any:
    """*func*, or for a timed turn a wrapper that times it in its pool thread.

    The wrapper records when the thread starts and ends the call; the turn line's
    ``steps`` then carry ``embed.queued`` (await to thread start) and
    ``embed.running``, and the call's own :func:`segment` laps (``msg.<name>``).
    With the switch off *func* itself comes back, so nothing is wrapped.
    """
    if not _tt.ENABLED:
        return func
    rec = _tt._current.get()
    if rec is None or rec["emitted"] or not _tt._owned(rec):
        return func
    submitted = _tt.time.monotonic()

    def _timed(*args: Any, **kwargs: Any) -> Any:
        started = _tt.time.monotonic()
        rec["seg_t"] = started
        try:
            return func(*args, **kwargs)
        finally:
            ended = _tt.time.monotonic()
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
    if not _tt.ENABLED:
        return
    rec = _tt._current.get()
    seg_t = None if rec is None else rec.get("seg_t")
    if rec is None or seg_t is None or rec["emitted"]:
        return
    now = _tt.time.monotonic()
    steps = rec.setdefault("steps", {})
    key = f"msg.{name}"
    if key in steps or len(steps) < _MAX_STEPS:
        steps[key] = round(steps.get(key, 0.0) + (now - seg_t) * 1000.0, 1)
    else:
        rec["steps_dropped"] = rec.get("steps_dropped", 0) + 1
    rec["seg_t"] = now


def prep_window_open() -> object:
    """Arm the stack captures of a person's session preparation; None when not armed."""
    if not _tt.ENABLED:
        return None
    rec = _tt._current.get()
    if rec is None or rec["emitted"] or not _tt._owned(rec) or rec.get("attended") is not True:
        return None
    from kiro_crew import turn_timing_probe

    return turn_timing_probe.prep_window_open(rec["slot"], rec["origin"], rec["task"])


def prep_window_close(window: object) -> None:
    """End the captures :func:`prep_window_open` armed; None is a no-op."""
    if window is None:
        return
    from kiro_crew import turn_timing_probe

    turn_timing_probe.prep_window_close(window)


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
    if not _tt.ENABLED:
        return
    rec = _tt._current.get()
    if rec is None or rec["emitted"] or not _tt._owned(rec):
        return
    from kiro_crew.crew_log.emit_state import session_id_of

    _tt.note(acp_sid=session_id_of(client) or "-")
    # The provider (``AcpProvider``) holds the session provider, which holds the runtime.
    runtime = getattr(client, "_runtime", None) or getattr(
        getattr(client, "_client", None), "_runtime", None
    )
    pid = getattr(runtime, "pid", None)
    if not isinstance(pid, int):
        return
    from kiro_crew.runtime_ownership import table

    rec["runtime_pid"] = pid
    _tt.note(
        runtime_pid=pid,
        runtime_sessions=len(table().lease_keys_on_pid(pid)),
        runtime_cpu0=_cpu_ticks(pid),
    )


def note_first_event() -> None:
    """The engine's CPU ticks at this turn's first event (see :func:`note_runtime`)."""
    if not _tt.ENABLED:
        return
    rec = _tt._current.get()
    if rec is None or rec["emitted"] or "runtime_pid" not in rec:
        return
    if "runtime_cpu1" not in rec.get("notes", {}):
        _tt.note(runtime_cpu1=_cpu_ticks(rec["runtime_pid"]))


def line_fields(rec: dict[str, Any]) -> list[str]:
    """The fabric's fields of *rec*'s ``turn_timing`` line, which main's ``_line``
    appends after its own.

    Main's :func:`kiro_crew.turn_timing.emit` writes the line and then runs its own
    slow-preparation check, as on main. ``t0_epoch_ms`` reads ``-`` for a record
    :func:`begin` did not see (one opened with the timing flag off).
    """
    marks = rec["marks"]
    waits = rec["waits"]
    phases = rec["phases"]

    def span(a: str, b: str) -> str:
        if a in marks and b in marks:
            return f"{marks[b] - marks[a]:.1f}"
        return "-"

    t0_epoch = rec.get("t0_epoch")
    parts = [
        f"t0_epoch_ms={t0_epoch * 1000.0:.0f}" if t0_epoch is not None else "t0_epoch_ms=-",
        *(
            f"{field}={span(start, end)}"
            for start, end, field in zip(
                PRE_CLAIM_MARKS[:-1], PRE_CLAIM_MARKS[1:], _PRE_CLAIM_FIELDS, strict=True
            )
        ),
        f"{START_PLACE_WAIT_FIELD}={waits.get(START_PLACE_WAIT_FIELD, 0.0):.1f}",
    ]
    for name, field in FABRIC_PHASE_FIELDS.items():
        parts.append(f"{field}={phases[name]:.1f}" if name in phases else f"{field}=-")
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
    parts.append(f"tools_dropped={rec.get('tools_dropped', 0)}")
    ready = dict(rec.get("mcp_ready", {}))
    parts.append("mcp_ready=" + (",".join(f"{k}:{v:.1f}" for k, v in ready.items()) or "-"))
    parts.append(
        "start_marks=" + (",".join(f"{k}:{marks[k]:.1f}" for k in START_MARKS if k in marks) or "-")
    )
    steps = dict(rec.get("steps", {}))
    parts.append("steps=" + (",".join(f"{k}:{v:.1f}" for k, v in steps.items()) or "-"))
    parts.append(f"steps_dropped={rec.get('steps_dropped', 0)}")
    from kiro_crew import turn_timing_probe

    now = _tt.time.monotonic()
    claim = None
    if "claim_start" in marks and "claim_end" in marks:
        claim = (rec["t0"] + marks["claim_start"] / 1000.0, rec["t0"] + marks["claim_end"] / 1000.0)
    parts.extend(turn_timing_probe.lag_fields(rec["t0"], claim, now))
    return parts


def stage_open() -> dict[str, Any] | None:
    """Open a record for one request that is not a turn (a chat create), or None.

    Its marks are ms since it opened; :func:`stage_emit` writes them as one
    ``turn_timing stage=<name>`` line. With timing off every call is a no-op.
    """
    if not _tt.ENABLED:
        return None
    return {"t0": _tt.time.monotonic(), "marks": {}}


def stage_mark(rec: dict[str, Any] | None, name: str) -> None:
    """Record ms since *rec* opened, first occurrence wins; None is a no-op."""
    if rec is None:
        return
    rec["marks"].setdefault(name, round((_tt.time.monotonic() - rec["t0"]) * 1000.0, 1))


def stage_emit(rec: dict[str, Any] | None, stage: str, slot_key: str) -> None:
    """Write *rec* as one line, in the order its marks were taken; None is a no-op."""
    if rec is None:
        return
    marks = " ".join(f"{name}_ms={ms:.1f}" for name, ms in rec["marks"].items())
    _tt.logger.info(
        "turn_timing stage=%s slot=%s total_ms=%.1f %s",
        stage,
        slot_key,
        (_tt.time.monotonic() - rec["t0"]) * 1000.0,
        marks,
    )
