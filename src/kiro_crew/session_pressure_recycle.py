"""Idle session pressure recycle: free memory that many small idle chats hold together.

Design: ``docs/request-for-change/rfc-idle-session-pressure-recycle.md``. Only acts
when ``session.pressure_recycle`` is on, where the memory guard found no tree to
stop and no session is over the idle RSS recycle's size.

:func:`observe` advances an EPISODE on every notifier sample. It starts once the
guard trigger has held for ``session.pressure_recycle_hold_secs`` with no tree
found, lets each sample take one pass, and ends once the posture is out of tight
and critical and the stall figure is at most ``session.pressure_recycle_stop_psi``.
A pass recycles at most one session through the RSS recycle's ``reset`` call. It
flushes no deferred notes: their hold is on the dashboard slot, which ``reset``
does not touch.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from kiro_crew import session_cleanup_leftovers as _leftovers
from kiro_crew.messaging.link import canonical_key, is_channel_session_key
from kiro_crew.resource_status import POSTURE_CRITICAL, POSTURE_TIGHT
from kiro_crew.session_background_hold import background_hold_secs
from kiro_crew.session_idle_clock import last_activity

logger = logging.getLogger("kiro_crew.session_pressure_recycle")

DEFAULT_HOLD_SECS = 60
DEFAULT_MIN_IDLE_SECS = 1800
DEFAULT_STOP_PSI = 5.0

#: Two tenants whose idle ages fall in the same whole second tie, and the larger
#: tree goes first.
_TIE_SECS = 1.0


@dataclass(slots=True)
class PressureRecycleState:
    """Owned by the session manager; touched only on the event loop thread."""

    #: When the guard trigger last started holding without a break, or None.
    armed_since: float | None = None
    #: Whether an episode is running.
    episode: bool = False
    #: The pass in flight, so a slow pass never overlaps the next sample's.
    task: asyncio.Task[Any] | None = None
    #: Sessions recycled by this layer since the gateway started.
    recycled: int = 0
    #: The dashboard's running turn keys, admitted or not yet on a session; None
    #: until the dashboard wires it.
    turn_keys: Callable[[], frozenset[str]] | None = None


@dataclass(frozen=True, slots=True)
class Settings:
    enabled: bool
    hold_secs: float
    min_idle_secs: float
    stop_psi: float


@dataclass(frozen=True, slots=True)
class Tenant:
    """One session on a runtime, as a pass sees it."""

    key: str
    pid: int
    idle_secs: float
    #: Whether this session alone passes every candidate rule (RFC §4.2).
    candidate: bool
    session: Any = None


def settings_of(cfg: Any) -> Settings:
    """The layer's settings, read live from ``cfg.session`` so a change needs no restart."""
    section = getattr(cfg, "session", None)
    return Settings(
        enabled=bool(getattr(section, "pressure_recycle", False)),
        hold_secs=float(getattr(section, "pressure_recycle_hold_secs", DEFAULT_HOLD_SECS)),
        min_idle_secs=float(
            getattr(section, "pressure_recycle_min_idle_secs", DEFAULT_MIN_IDLE_SECS)
        ),
        stop_psi=float(getattr(section, "pressure_recycle_stop_psi", DEFAULT_STOP_PSI)),
    )


def episode_over(posture: str, stall: float | None, stop_psi: float) -> bool:
    """Whether a running episode ends on this sample (RFC §4.1).

    An unreadable stall figure (no PSI, as on macOS) leaves the posture alone to
    decide, so an episode cannot outlive the pressure that started it.
    """
    if posture in (POSTURE_TIGHT, POSTURE_CRITICAL):
        return False
    return stall is None or stall <= stop_psi


def advance(
    state: PressureRecycleState,
    settings: Settings,
    *,
    armed: bool | None,
    posture: str,
    stall: float | None,
    now: float,
) -> bool:
    """Move the episode state for one sample; True when this sample should take a pass.

    A pass on a sample that would START an episode still has to find the guard's
    pass empty before the episode begins (:func:`run_pass`). *armed* None is a
    sample that measured nothing; it changes no state and takes no pass.
    """
    if not settings.enabled:
        if state.episode:
            logger.info("Pressure recycle: switched off, episode ended")
        state.armed_since, state.episode = None, False
        return False
    if armed is None:
        return False
    if armed:
        if state.armed_since is None:
            state.armed_since = now
    else:
        state.armed_since = None
    if state.episode and episode_over(posture, stall, settings.stop_psi):
        state.episode = False
        logger.info(
            "Pressure recycle: episode ended (posture=%s stall=%s, %d recycled so far)",
            posture,
            "-" if stall is None else f"{stall:.1f}",
            state.recycled,
        )
        return False
    if state.episode:
        return True
    return state.armed_since is not None and now - state.armed_since >= settings.hold_secs


def attempt_order(
    tenants: Iterable[Tenant], sizes: dict[int, int] | None = None
) -> list[tuple[Tenant, list[Tenant]]]:
    """The sessions a pass tries, in order, each with its runtime's other tenants.

    A runtime counts only when every session on it is a candidate. Runtimes that
    host one session come first, idle longest first, ties to the larger tree
    (*sizes*, by runtime pid). A shared runtime comes after, idle longest first by
    its most recently used tenant, and offers only its idle-longest session: its
    sessions go one per pass, so the process exits after the last (RFC §4.3).
    """
    by_pid: dict[int, list[Tenant]] = {}
    for tenant in tenants:
        by_pid.setdefault(tenant.pid, []).append(tenant)
    sizes = sizes or {}
    singles: list[Tenant] = []
    shared: list[tuple[float, Tenant, list[Tenant]]] = []
    for pid, group in by_pid.items():
        if not all(t.candidate for t in group):
            continue
        if len(group) == 1:
            singles.append(group[0])
            continue
        oldest = max(group, key=lambda t: t.idle_secs)
        newest_idle = min(t.idle_secs for t in group)
        shared.append((newest_idle, oldest, group))
    singles.sort(key=lambda t: (-(t.idle_secs // _TIE_SECS), -sizes.get(t.pid, 0)))
    shared.sort(key=lambda row: -row[0])
    order: list[tuple[Tenant, list[Tenant]]] = [(t, [t]) for t in singles]
    order.extend((oldest, group) for _idle, oldest, group in shared)
    return order


def tied_single_pids(order: list[tuple[Tenant, list[Tenant]]]) -> set[int]:
    """Runtime pids of single-tenant runtimes whose idle age ties another's.

    Only these need a tree measurement to be ordered.
    """
    seconds: dict[float, list[int]] = {}
    for tenant, group in order:
        if len(group) == 1:
            seconds.setdefault(tenant.idle_secs // _TIE_SECS, []).append(tenant.pid)
    return {pid for pids in seconds.values() if len(pids) > 1 for pid in pids}


def _turn_keys(manager: Any) -> frozenset[str]:
    """The dashboard's running turn keys, canonical. Any failed read raises."""
    read = getattr(getattr(manager, "_pressure_recycle", None), "turn_keys", None)
    return frozenset(canonical_key(k) for k in read()) if read is not None else frozenset()


def _gathered(manager: Any, cleanup: Any, settings: Settings, now: float) -> list[Tenant]:
    """Every live session's tenant row. Called under the manager's lock; synchronous."""
    persistent = cleanup._deps.get_persistent_keys()
    channel_prefix = cleanup._deps.get_channel_prefix()
    # The idle sweep's own exemptions and holds (background jobs, workflows).
    held = cleanup._idle_exempt_keys()
    turns = _turn_keys(manager)
    hold = background_hold_secs(manager._cfg)
    limit = int(settings.min_idle_secs)
    rows: list[Tenant] = []
    for key, pid, session in cleanup.session_runtime_pids():
        own = _leftovers.holds_own_runtime(pid, session)
        if own is False:
            continue  # another process has the number: no tenant of the runtime on it
        idle = max(0.0, now - float(last_activity(session, limit)))
        launch = cleanup._harness_background_launch(session)
        candidate = not (
            key in persistent
            or key.startswith(channel_prefix)
            or is_channel_session_key(key)
            or key in held
            or canonical_key(key) in turns
            or not own
            or session.semaphore.locked()
            or cleanup._injection_pending(key)
            or idle < settings.min_idle_secs
            or (launch is not None and launch[0] <= hold)
        )
        rows.append(Tenant(key, pid, idle, candidate, session))
    return rows


def guard_found_tree(manager: Any) -> bool:
    """Whether the guard's last pass chose a tree (or a job) to stop. Unknown is yes."""
    state = getattr(manager, "_memory_guard", None)
    found = getattr(state, "last_found", None)
    return found is not False


def observe(
    manager: Any, status: Any, *, armed: bool | None, stall: float | None, guard: Any
) -> None:
    """One notifier sample, on the event loop thread. Never raises.

    *guard* is what the notifier's hand-off to the memory guard returned this
    sample (its pass's task), or None when the trigger did not hold.
    """
    try:
        state: PressureRecycleState = manager._pressure_recycle
        settings = settings_of(manager._cfg)
        now = manager._cleanup_boundary()._deps.monotonic()
        take = advance(
            state,
            settings,
            armed=armed,
            posture=str(getattr(status, "decision_posture", "")),
            stall=stall,
            now=now,
        )
        if not take or (state.task is not None and not state.task.done()):
            return
        state.task = asyncio.get_running_loop().create_task(
            run_pass(manager, status, armed=armed is True, stall=stall, guard=guard)
        )
    except Exception:
        logger.debug("Pressure recycle: sample not handled", exc_info=True)


async def run_pass(
    manager: Any, status: Any, *, armed: bool, stall: float | None, guard: Any
) -> bool:
    """One pass: at most one recycle. Never raises; True when a session was recycled."""
    try:
        return await _pass(manager, status, armed=armed, stall=stall, guard=guard)
    except Exception:
        logger.exception("Pressure recycle: pass failed")
        return False


async def _pass(manager: Any, status: Any, *, armed: bool, stall: float | None, guard: Any) -> bool:
    state: PressureRecycleState = manager._pressure_recycle
    if armed:
        if isinstance(guard, asyncio.Future):
            await asyncio.shield(guard)
        if guard_found_tree(manager):
            return False  # a tree to stop goes to the guard first
    settings = settings_of(manager._cfg)
    if not settings.enabled:
        return False
    if not state.episode:
        state.episode = True
        logger.warning(
            "Pressure recycle: episode started (posture=%s stall=%s, guard found no tree)",
            getattr(status, "decision_posture", "?"),
            "-" if stall is None else f"{stall:.1f}",
        )
    cleanup = manager._cleanup_boundary()
    loop = asyncio.get_running_loop()
    async with manager._lock:
        tenants = _gathered(manager, cleanup, settings, cleanup._deps.monotonic())
    order = attempt_order(tenants)
    if not order:
        logger.info("Pressure recycle: no idle session to recycle this pass")
        return False
    from kiro_crew import session_cleanup_spare as _spare

    measure = await _spare.build_rss_measure(cleanup, loop)
    executor = cleanup._deps.get_maintenance_executor()
    sizes: dict[int, int] = {}
    for pid in tied_single_pids(order):
        sizes[pid] = await loop.run_in_executor(executor, measure, pid)
    if sizes:
        order = attempt_order(tenants, sizes)
    for tenant, group in order:
        if await _recycle(manager, cleanup, tenant, group, status, stall, measure, sizes):
            state.recycled += 1
            return True
    return False


def holds_open_ledger_item(key: str) -> bool:
    """Whether *key* is a worker bound to an open work-ledger item. BLOCKING.

    The conductor has no reset path of its own, so such a worker is not
    recycled until its item is terminal. Read through the slot-retention seam the
    idle sweep uses. Any failed read answers True.
    """
    try:
        from kiro_crew.dashboard import slot_retention  # deferred: the ledger seam

        return bool(slot_retention.crew_bound_on_disk(key))
    except Exception:  # noqa: BLE001 - an unknown binding keeps the session
        logger.debug("Pressure recycle: ledger read failed for %s", key, exc_info=True)
        return True


async def _recycle(
    manager: Any,
    cleanup: Any,
    tenant: Tenant,
    group: list[Tenant],
    status: Any,
    stall: float | None,
    measure: Any,
    sizes: dict[int, int],
) -> bool:
    """Try one session; True when it was recycled. Its runtime's tenants are re-checked."""
    loop = asyncio.get_running_loop()
    rss = sizes.get(tenant.pid)
    if rss is None:
        try:
            rss = await loop.run_in_executor(
                cleanup._deps.get_maintenance_executor(), measure, tenant.pid
            )
        except Exception:
            rss = None
    # A free semaphore only proves a parent's own turn ended: its sub-agents
    # keep running on the runtime, so every tenant is asked, as late as possible.
    for member in group:
        if await cleanup._has_attached_subagents(member.key):
            logger.debug("Pressure recycle: %s has attached sub-agent work; skipping", member.key)
            return False
    for member in group:
        if await asyncio.to_thread(holds_open_ledger_item, member.key):
            logger.debug("Pressure recycle: %s holds an open work item; skipping", member.key)
            return False

    def changed() -> bool:
        """Read in ``reset``'s lock hold, so a reset that waited for the lock is refused
        once the layer is off, the episode ended, a tenant fails the gathered
        check, or a tenant was bound to an open work item meanwhile."""
        try:
            live = settings_of(manager._cfg)
            if not live.enabled or not manager._pressure_recycle.episode:
                return True
            now = cleanup._deps.monotonic()
            rows = {t.key: t for t in _gathered(manager, cleanup, live, now) if t.pid == tenant.pid}
            if set(rows) != {m.key for m in group} or any(
                rows[m.key].session is not m.session or not rows[m.key].candidate for m in group
            ):
                return True
            return any(holds_open_ledger_item(m.key) for m in group)
        except Exception:  # noqa: BLE001 - an unreadable answer keeps the session
            return True

    recycled = await manager.reset(
        tenant.key,
        expect_session=tenant.session,
        skip_if_busy=True,
        skip_if_injecting=True,
        refuse_if=changed,
    )
    if not recycled:
        return False
    logger.warning(
        "Pressure recycle: session=%s idle_secs=%d tree_rss_mb=%s tenants=%d posture=%s "
        "available_gb=%.1f stall=%s",
        tenant.key,
        int(tenant.idle_secs),
        "-" if rss is None else rss,
        len(group),
        getattr(status, "decision_posture", "?"),
        float(getattr(status, "available_gb", 0.0) or 0.0),
        "-" if stall is None else f"{stall:.1f}",
    )
    cleanup._deps.stats_factory().inc_session_cleaned()
    minutes = int(tenant.idle_secs // 60)
    await manager._fire_recycle_callback(
        tenant.key,
        reason=f"memory pressure (idle {minutes} min, session.pressure_recycle)",
    )
    return True


def snapshot(manager: Any) -> dict[str, Any] | None:
    """``{"enabled", "episode", "recycled"}`` for the resource status, or None when
    the layer is off and has recycled nothing."""
    state = getattr(manager, "_pressure_recycle", None)
    if state is None:
        return None
    enabled = settings_of(getattr(manager, "_cfg", None)).enabled
    if not enabled and not state.recycled:
        return None
    return {"enabled": enabled, "episode": enabled and state.episode, "recycled": state.recycled}
