"""The memory guard's step for a silent event loop (rfc-host-memory-guard.md §4.7).

The guard (``session_memory_guard``) runs on the event loop, so it cannot stop a
tree while the loop is the thing that is silent. The loop watchdog's daemon thread
then asks this module instead, without the loop:

* the loop side publishes the guard's inputs (:func:`publish`): the session runtimes
  and their spawn identities, the protected pids, who shares each runtime, the
  binding reader, and the notifier's tight and critical lines. Every guard pass
  publishes, and so does every notifier sample;
* :meth:`TreeHold.step` scans those runtimes' trees with the guard's own
  :func:`session_memory_guard.scan_host`, and while the guard's trigger holds
  (free memory under the critical line, or under the tight line with PSI ``full
  avg10`` at or over the guard's bar) stops the tree the guard would pick, one per
  step, with the guard's pinned ``stop``. A tree a step tried and could not end is
  not tried again in the same silence and does not count as left to stop.

Nothing here touches the loop or the guard's loop-side state: the stops are told to
their chats through the watchdog's reason record (``dashboard.watchdog_reasons``).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from kiro_crew import session_memory_guard as guard

logger = logging.getLogger("kiro_crew.session_memory_guard")


@dataclass(frozen=True)
class Inputs:
    """What one guard pass reads on the loop, kept for a step off it."""

    runtimes: dict[int, str]
    protected: frozenset[int]
    spawned: dict[int, str | None]
    tenants: dict[int, list[str]]
    acp_ids: dict[str, str]
    #: ``session key -> bound item`` (``manager.memory_guard_binding``): one file read.
    binding: Callable[[str], str | None] | None = None
    #: Engines only sub-agents hold. The chat told about a tree there may be bound to another
    #: item since it started the sub-agent, so no item gets a report.
    unheld: frozenset[int] = frozenset()
    #: When :func:`publish` kept these, on ``time.monotonic``; 0 when never published.
    at: float = 0.0


@dataclass
class _Published:
    inputs: Inputs | None = None
    #: The notifier's tight and critical lines in GB; 0 critical means the guard is off.
    pressure_gb: float = 0.0
    critical_gb: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)


_published = _Published()


def publish(inputs: Inputs | None = None, *, lines: tuple[float, float] | None = None) -> None:
    """Keep the newest inputs and/or ``(pressure_gb, critical_gb)``. Any thread."""
    with _published.lock:
        if inputs is not None:
            _published.inputs = replace(inputs, at=time.monotonic())
        if lines is not None:
            _published.pressure_gb, _published.critical_gb = lines


def published() -> tuple[Inputs | None, float, float]:
    with _published.lock:
        return _published.inputs, _published.pressure_gb, _published.critical_gb


def reset_published() -> None:
    """Forget everything published (tests)."""
    with _published.lock:
        _published.inputs = None
        _published.pressure_gb = _published.critical_gb = 0.0


def session_engines(manager: Any) -> list[tuple[str, Any, int]]:
    """``(ACP session id, runtime, runtime pid)`` of each live session of *manager*.

    The pid is the one the guard reads for the session (``session_runtime_pids``). The
    id is ``""`` before the session has one, and the runtime is None for a session that
    runs on a process of its own. A runtime no session entry holds (a sub-agent's
    companion, the background runtime, a process only a sub-agent's claim holds) follows
    as ``("", runtime, pid)``. On the loop.
    """
    found: list[tuple[str, Any, int]] = []
    for _key, pid, session in manager._cleanup_boundary().session_runtime_pids():
        client = getattr(getattr(session, "provider", None), "client", None)
        acp_id = getattr(client, "session_id", None)
        runtime = getattr(client, "_runtime", None)
        found.append((acp_id if isinstance(acp_id, str) else "", runtime, pid))
    found.extend(("", runtime, pid) for runtime, pid in manager._companion_runtimes())
    # A process only a sub-agent still holds: its principal's session is gone and it is
    # no companion, so the tenancy claim is the one record of it.
    from kiro_crew.runtime_ownership import RUNTIME_TENANCY

    seen = {pid for _id, _runtime, pid in found}
    found.extend(
        ("", runtime, pid)
        for runtime, pid in RUNTIME_TENANCY.claimed_session_runtimes()
        if pid not in seen
    )
    return found


def _claiming_chats(manager: Any, pid: int) -> list[str]:
    """Who to tell about a tree on *pid*, an engine no session entry holds.

    The chat each sub-agent with a live claim on it was started from
    (``manager.memory_guard_chat``), once each: the chat a tree on its own engine is told
    to. A sub-agent whose chat is not known stands for itself.
    """
    from kiro_crew.runtime_ownership import RUNTIME_TENANCY

    chat_of = getattr(manager, "memory_guard_chat", None) or (lambda key: key)
    keys = sorted(RUNTIME_TENANCY.tenant_keys_on_pid(pid))
    return list(dict.fromkeys(chat_of(key) or key for key in keys))


def inputs_of(manager: Any) -> Inputs:
    """Read the guard's inputs from *manager* now. On the loop, with no await between
    the reads, so no coroutine can change the maps in between.

    An engine only sub-agents hold (:func:`session_engines`) is read as a session's own is,
    so a tree on it can be stopped; the engine itself is protected. One that nobody claims,
    such as an idle companion, is protected and not read.
    """
    tenants: dict[int, list[str]] = {}
    unheld: set[int] = set()
    spawned: dict[int, str | None] = {}
    acp_ids: dict[str, str] = {}
    for key, pid, session in manager._cleanup_boundary().session_runtime_pids():
        tenants.setdefault(pid, []).append(key)
        client = getattr(getattr(session, "provider", None), "client", None)
        spawned[pid] = getattr(client, "_start_time", None)
        acp_id = getattr(client, "session_id", None)
        if isinstance(acp_id, str) and acp_id:
            acp_ids[key] = acp_id
    for _acp_id, runtime, pid in session_engines(manager):
        if pid not in tenants and (chats := _claiming_chats(manager, pid)):
            tenants[pid] = chats
            unheld.add(pid)
            spawned[pid] = getattr(runtime, "_start_time", None)
    runtimes = {pid: keys[0] for pid, keys in tenants.items()}
    protected = frozenset(
        set(runtimes)
        | manager._pool_pids()
        | manager._in_flight_pids()
        | manager._companion_runtime_pids()
        | {os.getpid()}
    )
    return Inputs(
        runtimes,
        protected,
        spawned,
        tenants,
        acp_ids,
        getattr(manager, "memory_guard_binding", None),
        frozenset(unheld),
    )


def fresh_lines(pressure_gb: float, critical_gb: float) -> tuple[float, float]:
    """Resolve the guard's lines against the current agents' memory limit."""
    # Zero also covers startup, before the notifier has published any lines.
    if critical_gb <= 0:
        return pressure_gb, critical_gb
    try:
        from kiro_crew import resource_status

        cfg = resource_status._load_config()
        if cfg is not None:
            return resource_status._resolve_thresholds(cfg)
    except Exception:  # noqa: BLE001 - the watchdog can use the last published lines
        logger.debug("Memory guard (loop silent): could not refresh memory lines", exc_info=True)
    return pressure_gb, critical_gb


def _free_gb(pressure: float, critical: float) -> float | None:
    """Cgroup-clamped free memory for these posture lines, None when unreadable."""
    from kiro_crew.resource_status import _read_posture_available_gb

    gb = _read_posture_available_gb(pressure, critical)
    return None if gb < 0 else gb


def posture_low(free_gb: Callable[[], float | None] | None = None) -> bool:
    """Whether free memory reads under the current tight line. Any thread."""
    _inputs, pressure, critical = published()
    pressure, critical = fresh_lines(pressure, critical)
    if critical <= 0:
        return False
    free = _free_gb(pressure, critical) if free_gb is None else free_gb()
    return free is not None and free < pressure


@dataclass(frozen=True)
class TreeNote:
    """One tree a step saw or stopped, as the reason record names it."""

    label: str
    tier: str
    rss_mb: int
    procs: int
    owners: tuple[str, ...]
    #: The one owner's bound item when the step read it, else None.
    item: str | None
    #: For a stop: processes ended (0 when it refused to die) and ``TERM``/``KILL``.
    ended: int | None = None
    signal: str | None = None
    #: ``<root pid>:<root start id>``: the tree's identity across the steps of a silence.
    root: str = ""

    def as_record(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "label": self.label,
            "tier": self.tier,
            "rss_mb": self.rss_mb,
            "procs": self.procs,
            "owners": list(self.owners),
            "item": self.item,
            "root": self.root,
        }
        if self.ended is not None:
            out["ended"] = self.ended
            out["signal"] = self.signal
        return out


@dataclass(frozen=True)
class Step:
    """What one step did: the trees it stopped and the ones still left to stop."""

    acts: bool
    stopped: tuple[TreeNote, ...] = ()
    failed: tuple[TreeNote, ...] = ()
    left: tuple[TreeNote, ...] = ()
    #: Why the guard does not act, when it does not.
    idle: str | None = None


def _note(c: guard.Candidate, inputs: Inputs, **extra: Any) -> TreeNote:
    told = tuple(
        guard.owners(
            inputs.tenants.get(c.runtime_pid, [c.session_key]), c.acp_session, inputs.acp_ids
        )
    )
    item = None
    if len(told) == 1 and inputs.binding is not None and c.runtime_pid not in inputs.unheld:
        try:
            item = inputs.binding(told[0])
        except Exception:  # noqa: BLE001 - an unreadable binding names no item
            item = None
    return TreeNote(
        c.label, c.tier, c.rss_mb, c.procs, told, item, root=f"{c.root_pid}:{c.root_start}", **extra
    )


def _without(c: guard.Candidate, chosen: guard.Candidate) -> guard.Candidate:
    """*c* less the members of *chosen*, measured from the members it keeps."""
    gone = set(chosen.targets)
    kept = tuple(m for m in c.members if (m.pid, m.start) not in gone)
    if len(kept) == len(c.members):
        return c
    label = c.label
    heaviest = max(kept, key=lambda m: m.rss_mb, default=None)
    if heaviest is not None and heaviest.names and c.tier != guard.TIER_TEST:
        # shortcut: argv0 as ``comm`` cuts it (15 bytes); read the argv if a longer
        # name matters here, where the trees could not be read again.
        label = guard._safe_label(heaviest.names[0].encode("ascii", errors="ignore"))
    return replace(
        c,
        label=label,
        rss_mb=int(sum(m.rss_mb for m in kept)),
        procs=len(kept),
        members=kept,
        targets=tuple(t for t in c.targets if t not in gone),
    )


class TreeHold:
    """The guard's off-loop step, one instance per watchdog; daemon thread only.

    All readers are injectable so tests drive it with no host reads.
    """

    def __init__(
        self,
        *,
        scan: Callable[
            [dict[int, str], frozenset[int], dict[int, str | None]], list[guard.Candidate] | None
        ] = guard.scan_host,
        stop: Callable[[guard.Candidate, frozenset[int]], tuple[int, str]] = guard.stop,
        can_stop: Callable[[], bool] = guard.can_stop_trees,
        free_gb: Callable[[], float | None] | None = None,
        psi: Callable[[], float | None] | None = None,
        state: Callable[[], tuple[Inputs | None, float, float]] = published,
        lines: Callable[[float, float], tuple[float, float]] | None = None,
    ) -> None:
        if psi is None:
            from kiro_crew.platform_compat_metrics import linux_memory_psi_full_avg10

            psi = linux_memory_psi_full_avg10
        self._scan, self._stop, self._can_stop = scan, stop, can_stop
        self._free_gb, self._psi, self._state = free_gb, psi, state
        self._lines = lines
        #: Root identities tried in this silence: never tried twice, never "left".
        self._tried: set[tuple[int, str]] = set()
        self.last_psi: float | None = None
        self.last_free_gb: float | None = None
        self.last_inputs_age: float | None = None

    def reset(self) -> None:
        """A new silence: every tree may be tried again, and no reading carries over."""
        self._tried.clear()
        self.last_psi = None
        self.last_free_gb = None
        self.last_inputs_age = None

    def reading(self) -> dict[str, Any]:
        """The last step's memory reading, for the reason record."""
        return {
            "psi_full_avg10": self.last_psi,
            "free_gb": self.last_free_gb,
            # How old the loop's last published snapshot was when the step read it.
            "inputs_age_secs": (
                None if self.last_inputs_age is None else round(self.last_inputs_age, 1)
            ),
        }

    def survey(self) -> tuple[TreeNote, ...]:
        """Every tree at or over the guard's floor, heaviest first; nothing stopped."""
        inputs, _p, _c = self._state()
        if inputs is None:
            return ()
        found = self._scan(inputs.runtimes, inputs.protected, inputs.spawned) or []
        ranked = sorted(
            (c for c in found if c.rss_mb >= guard.TREE_FLOOR_MB), key=lambda c: -c.rss_mb
        )
        return tuple(_note(c, inputs) for c in ranked)

    def _left(
        self,
        inputs: Inputs,
        chosen: guard.Candidate,
        ended: int,
        scanned: list[guard.Candidate],
    ) -> list[guard.Candidate]:
        """The trees still left to stop after *chosen*'s stop, heaviest first.

        Read again after every stop, whatever it returned (a tree can exit on its own
        before the signal, and a stop that raised may have ended some first): a shell
        or engine-child tree that held the stopped tree is measured with only the
        processes still alive, so none is listed twice.
        When the trees cannot be read, *scanned* stands, less *chosen*'s members only
        when the stop ended every one of them.
        """
        try:
            after = self._scan(inputs.runtimes, inputs.protected, inputs.spawned)
        except Exception as exc:  # noqa: BLE001 - the stop is told either way
            logger.info("Memory guard (loop silent): trees not read after the stop: %r", exc)
            after = None
        if after is None:
            gone = ended >= len(chosen.targets)
            after = [_without(c, chosen) if gone else c for c in scanned]
        rest = [
            c
            for c in after
            if (c.root_pid, c.root_start) not in self._tried
            and c.rss_mb >= guard.TREE_FLOOR_MB
            and c.tier in (guard.TIER_TEST, guard.TIER_TOOL, guard.TIER_ENGINE_CHILD)
        ]
        return sorted(rest, key=lambda c: -c.rss_mb)

    def step(self) -> Step:
        """Stop the one tree the guard would pick now; what was stopped and what is left.

        BLOCKING: a host-wide /proc scan and, for a stop, up to the guard's grace.
        """
        inputs, pressure, critical = self._state()
        if self._lines is not None:
            pressure, critical = self._lines(pressure, critical)
        try:
            self.last_psi = self._psi()
        except Exception:  # noqa: BLE001 - no reading is no PSI arm
            self.last_psi = None
        self.last_free_gb = (
            _free_gb(pressure, critical) if self._free_gb is None else self._free_gb()
        )
        self.last_inputs_age = (
            time.monotonic() - inputs.at if inputs is not None and inputs.at else None
        )
        # The notifier's own bar; imported here, not at module load, so the watchdog
        # does not import the notifier.
        from kiro_crew.notifications.resource_pressure import GUARD_PSI_FULL_AVG10

        if critical <= 0:
            return Step(False, idle="guard off")
        if inputs is None:
            return Step(False, idle="no guard inputs published")
        free, psi = self.last_free_gb, self.last_psi
        critical_now = free is not None and free < critical
        tight_psi = (
            free is not None and free < pressure and psi is not None and psi >= GUARD_PSI_FULL_AVG10
        )
        if not (critical_now or tight_psi):
            return Step(False, idle="guard trigger not held")
        if not self._can_stop():
            return Step(False, idle="host cannot stop trees")
        found = self._scan(inputs.runtimes, inputs.protected, inputs.spawned)
        if found is None:
            return Step(False, idle="host cannot read trees")
        open_ = [c for c in found if (c.root_pid, c.root_start) not in self._tried]
        chosen = guard.pick(open_, {}, time.monotonic())
        if chosen is None:
            return Step(True)
        self._tried.add((chosen.root_pid, chosen.root_start))
        # Owners and bound item read before the stop: the stop frees memory, the loop
        # may recover and rebind the worker meanwhile, and the report belongs to the
        # item the tree ran for.
        before = _note(chosen, inputs)
        try:
            ended, signal = self._stop(chosen, inputs.protected)
        except Exception:
            logger.warning("Memory guard (loop silent): stop raised", exc_info=True)
            ended, signal = 0, "-"
        note = replace(before, ended=ended, signal=signal)
        logger.warning(
            "Memory guard (loop silent): %s tier=%s session=%s root_pid=%d cmd=%s tree_rss_mb=%d "
            "procs=%d free_gb=%s psi_full_avg10=%s signal=%s",
            "stopped" if ended else "could not stop",
            chosen.tier,
            ",".join(note.owners),
            chosen.root_pid,
            chosen.label,
            chosen.rss_mb,
            chosen.procs,
            "-" if free is None else f"{free:.1f}",
            "-" if psi is None else f"{psi:.2f}",
            signal,
        )
        left = tuple(_note(c, inputs) for c in self._left(inputs, chosen, ended, open_))
        if ended:
            return Step(True, stopped=(note,), left=left)
        return Step(True, failed=(note,), left=left)
