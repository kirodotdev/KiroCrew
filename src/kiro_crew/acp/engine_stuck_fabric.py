"""End a shared engine that answers nothing any more, so its chats go on elsewhere (Runtime Fabric only).

A process that is frozen or deadlocked never exits, so nothing on the death path sees it,
and one chat's unanswered request proves nothing about the 63 others on the engine. This
module watches an engine only while it owes an answer (``runtime_wire`` names each request
here), and judges the ENGINE, never a chat: one frame of any session starts it over. Two
verdicts, each over time in which the gateway itself was running (:func:`_watch`):

* **stopped**: its process is suspended (``platform_compat_stopped``) at
  :data:`STOPPED_READINGS` readings in a row, after :data:`QUIET_SECS` without a frame;
* **silent**: it left a probe unanswered for :data:`SILENT_SECS`, or for :data:`FLAT_SECS`
  while its whole process tree used no CPU. KAS only: it answers any request at once,
  also one it does not know, unless its one thread is held.

A busy engine is neither: it runs, it uses CPU, and it sends a frame well inside
:data:`SILENT_SECS`. The verdict declares the runtime dead, which every session on it
reads as it reads a killed engine. Its process tree is ended in the same step, with no
grace and no command in it going on (``platform_compat_tree_end``), and the lease table
places none of them again before it is gone (``FabricRuntimeOwnership.end_stuck``).
"""

from __future__ import annotations

import asyncio
import logging
import sys
import weakref
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from kiro_crew import platform_compat
from kiro_crew.acp.runtime_process_tree import _direct_children
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_CANCEL, METHOD_INITIALIZE, METHOD_PROMPT
from kiro_crew.platform_compat_stopped import process_is_stopped
from kiro_crew.platform_compat_tree_end import freeze_tree
from kiro_crew.runtime_ownership import authorize_runtime_kill, table
from kiro_crew.runtime_recovery_fabric import STUCK_REASON, name_stuck

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership

logger = logging.getLogger(__name__)

#: A method no engine has. KAS refuses it before it runs anything
#: (``test/fixtures/acp_frames/kas/commands-refused-live.jsonl``), and any answer will do.
PROBE_METHOD = "_kiro/crew/ping"

#: No frame for this long, with an answer owed, before the engine is looked at. A prompt
#: nobody cancelled may be a model thinking, so an engine that owes only those gets longer.
QUIET_SECS = 5.0
PROMPT_QUIET_SECS = 60.0
STOPPED_READINGS = 4
#: 120 s is what a busy engine gets to read its stdin (``fabric_runtime_wire``).
SILENT_SECS = 120.0
FLAT_SECS = 30.0
_POLL_SECS = 1.0


@dataclass
class _Watch:
    #: Request id -> whether it must be answered soon: any but a prompt nobody cancelled.
    asks: dict[int, bool] = field(default_factory=dict)
    task: asyncio.Task[None] | None = None
    last_read: float = 0.0
    #: Bytes of a frame whose end has not come (:func:`_partial_frame`).
    partial: int = 0
    quiet: float = 0.0
    stopped: int = 0
    cpu: int | None = None
    flat: float = 0.0
    probe: asyncio.Task[Any] | None = None
    unanswered: float = 0.0
    answers_probes: bool = False

    def start_over(self, last_read: float) -> None:
        self.last_read, self.quiet, self.stopped = last_read, 0.0, 0
        self.cpu, self.flat, self.unanswered = None, 0.0, 0.0


_watches: "weakref.WeakKeyDictionary[Any, _Watch]" = weakref.WeakKeyDictionary()


def note_ask(runtime: AcpRuntime, method: str, request_id: int) -> None:
    """*runtime* is being sent *method* as *request_id*: watch it until it answers."""
    if method in (PROBE_METHOD, METHOD_INITIALIZE):
        return
    watch = _watches.setdefault(runtime, _Watch())
    watch.asks[request_id] = method != METHOD_PROMPT
    if watch.task is None or watch.task.done():
        watch.task = asyncio.ensure_future(_watch(runtime, watch))


def note_notification(runtime: AcpRuntime, method: str, params: dict[str, Any]) -> None:
    """A cancelled prompt is owed its answer now."""
    watch = _watches.get(runtime)
    if watch is None or method != METHOD_CANCEL:
        return
    for request_id, session_id in runtime._routed_requests.items():
        if session_id == params.get("sessionId") and request_id in watch.asks:
            watch.asks[request_id] = True


def _partial_frame(runtime: AcpRuntime) -> int:
    """How much of a frame with no end yet stdout holds; -1 while a whole one waits for the
    reader. The start of a frame is progress once: an engine can stop in the middle of one."""
    if not runtime._reader_has_buffered_input():
        return 0
    held = runtime._process.stdout._buffer  # type: ignore[union-attr]
    return -1 if b"\n" in held else len(held)


async def _watch(runtime: AcpRuntime, watch: _Watch) -> None:
    """Judge *runtime* once a second while it owes an answer.

    A pass counts at most two polls of silence, so a host that slept or a gateway that
    stalled between two passes has not seen the engine silent for that long.
    """
    before = platform_compat.awake_now()
    while True:
        await asyncio.sleep(_POLL_SECS)
        now = platform_compat.awake_now()
        seen, before = min(now - before, 2 * _POLL_SECS), now
        owed = (runtime._pending_requests, runtime._routed_requests)
        watch.asks = {i: soon for i, soon in watch.asks.items() if any(i in o for o in owed)}
        pid = runtime.pid
        if not watch.asks or not runtime.is_alive() or pid is None:
            return
        partial, watch.partial = watch.partial, _partial_frame(runtime)
        grew = watch.partial < 0 or watch.partial > partial
        if runtime._last_read != watch.last_read or grew:
            watch.start_over(runtime._last_read)
            continue
        watch.quiet += seen
        soon = any(watch.asks.values())
        if watch.quiet < (QUIET_SECS if soon else PROMPT_QUIET_SECS):
            continue
        why = await _judge(runtime, watch, pid, seen, soon)
        # Read again: the readings left the loop, and a frame may have come meanwhile.
        if why and runtime.is_alive() and runtime._last_read == watch.last_read:
            sessions = len(runtime._session_queues)
            logger.warning("engine PID %s is stuck (%s); ending it for %d", pid, why, sessions)
            # A command the engine runs must not reach its next step as the tree ends. From
            # the mark on, every session's own teardown signals this tree too, so the whole
            # of it is frozen before and ended in the same step of the loop.
            frozen = await asyncio.to_thread(freeze_tree, pid, runtime._start_time)
            died, reason = not runtime.is_alive(), f"{STUCK_REASON}{why}"
            runtime._mark_dead(reason)
            if not died:  # else its own death came first and keeps its reason
                name_stuck(runtime, reason)
            if authorize_runtime_kill(runtime, reason=why, caller="engine_stuck_fabric"):
                frozen.end()
            cast("FabricRuntimeOwnership", table()).end_stuck(runtime)
            return


async def _judge(runtime: AcpRuntime, watch: _Watch, pid: int, seen: float, soon: bool) -> str:
    """Why the quiet engine is stuck, or ``""``."""
    kas = runtime.acp_backend == ACP_BACKEND_KAS
    if kas and (watch.probe is None or watch.probe.done()):
        watch.probe = asyncio.ensure_future(_probe(runtime, watch))
        watch.unanswered = 0.0
    else:
        watch.unanswered += seen
    stopped, cpu = await asyncio.to_thread(_readings, pid, runtime.sandbox_wrapped_by_crew, kas)
    watch.stopped = watch.stopped + 1 if stopped else 0
    watch.flat = watch.flat + seen if cpu is not None and cpu == watch.cpu else 0.0
    watch.cpu = cpu
    if watch.stopped >= STOPPED_READINGS:
        return "its process is stopped"
    # A probe alone convicts only an engine that has answered one.
    if kas and (soon or watch.answers_probes):
        if watch.unanswered >= SILENT_SECS:
            return f"no answer for {SILENT_SECS:g}s"
        if min(watch.unanswered, watch.flat) >= FLAT_SECS:
            return f"no answer and no CPU used for {FLAT_SECS:g}s"
    return ""


async def _probe(runtime: AcpRuntime, watch: _Watch) -> None:
    from kiro_crew.acp.session_handle_runtime_contract import AcpRequestTimeout, AcpRuntimeDead

    try:
        await runtime._send_and_await(PROBE_METHOD, {}, timeout=2 * SILENT_SECS, translate=False)
    except (AcpRequestTimeout, AcpRuntimeDead):
        return
    except Exception:  # noqa: BLE001 - a refusal is an answer
        logger.debug("engine probe refused", exc_info=True)
    watch.answers_probes = True


def _readings(pid: int, wrapped: bool, cpu: bool) -> tuple[bool, int | None]:
    """(Whether the engine is stopped, its tree's CPU time if *cpu*). Blocking.

    Crew's Linux sandbox leaves its launcher at *pid*, with the engine as its one child.
    The CPU is the tree's, so an engine that waits on a command it runs is not idle.
    """
    children = _direct_children(pid) if wrapped and sys.platform == "linux" else []
    stopped = process_is_stopped(children[0] if len(children) == 1 else pid)
    if not cpu or sys.platform == "darwin":  # no reading of a whole tree there
        return stopped, None
    return stopped, platform_compat.proc_subtree_sample(pid, rss=False).jiffies
