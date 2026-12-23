"""Per-watch identity: several watches on one session slot (``routing.core`` part ``watches``).

Owner-approved behaviour change, active when ``routing_core.mode("watches")`` is
``on`` at service startup/load. Mode changes apply at the next start. Off (and with
this part in ``routing.fallback``) every caller takes today's path unchanged: one loop per slot, create-only 409s and default-patrol displacement exactly as
before. Shadow runs today's path and only records what the per-watch arm would have done.

A **watch** is one ``NudgeLoop`` row. Its identity (:func:`watch_identity`) is stable so a
re-arm finds its own watch instead of stacking a second one:

* ``work-ledger`` -- the conductor patrol (any loop whose monitor reads the work ledger,
  or a default patrol);
* ``pr:<owner/repo#n>`` -- a ``monitor_watch`` on a pull request; ``<kind>:<target>`` for
  any other structured monitor kind;
* ``prompt`` -- a ``monitor_start`` prompt loop.

The slot's first watch is its **legacy watch**: ``watch_id`` empty, stored in the store's
``"loops"`` list exactly as before. A watch armed beside it carries its ``watch_id`` and is
stored in a top-level ``"watches"`` list of the same file (``store.split_watch_rows``),
which a gateway predating this module never reads: it runs the legacy watch only and drops
the list on its next write, so the extra watches stop rather than fire unattended.

Every other per-watch field already exists on the row: owner (``self_armed``, the monitor's
``creation_surface``), subject (``watch``, ``monitor.kind``/``target``), next check
(``next_due_ts``), last observation, budget (``max_cycles``, ``max_runtime_secs``,
``monitor.budgets``), stop rule (``stopped_reason``, ``stop_sentinel_path``) and revision
(``config_generation``). Timers, the fire window and cycle claims are keyed by loop id, so
stopping one watch never touches a sibling's timer.

Turn admission stays one turn per session: :func:`admit_turn` is a per-slot, non-blocking
claim taken around the fire callback, so two watches due at once start exactly one turn and
the loser re-arms on its ordinary busy backoff.
"""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from copy import deepcopy
from typing import TYPE_CHECKING, Any, Callable, Iterable

from kiro_crew import routing_core

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService

logger = logging.getLogger("kiro_crew.autonudge")

PART = "watches"
WORK_LEDGER_WATCH = "work-ledger"
PROMPT_WATCH = "prompt"
#: Active rows one slot may hold under ``on``; stopped evidence does not consume capacity.
MAX_WATCHES_PER_SLOT = 4
#: Longest stored ``watch_id``; a longer stored value is cut, never trusted to grow.
MAX_WATCH_ID_CHARS = 200
#: The GitHub pull-request kind (``monitoring.registry.GITHUB_PULL_REQUEST``), spelled here
#: so this module stays import-light.
_PR_KIND = "github_pull_request"
_WORK_LEDGER_KIND = "work-ledger"


def mode(svc: Any = None) -> str:
    """The service's restart-bound mode; before load, read the configured mode."""
    captured = getattr(svc, "_watches_mode", None)
    return captured if isinstance(captured, str) else routing_core.mode(PART)


def watches_on(svc: Any) -> bool:
    return mode(svc) == "on"


def arms_stored_watches(svc: Any) -> bool:
    """Whether a load arms the store's ``"watches"`` rows (else they are held)."""
    return watches_on(svc)


def shadow_stats(svc: Any) -> dict[str, int]:
    """The shadow readings *svc*'s controller counted, ``"<today>-><per-watch>"`` -> n."""
    controller = controller_of(svc)
    return dict(controller.shadow_counts) if controller is not None else {}


def _shadow_record(svc: Any, key: str, detail: str, started: float) -> None:
    controller = controller_of(svc)
    if controller is not None:
        controller.shadow_counts[key] += 1
    logger.info(
        "AutoNudge watches shadow: %s (%s) in %.1fms",
        key,
        detail,
        (time.perf_counter() - started) * 1000.0,
    )


# ── identity ──


def monitor_watch_id(kind: str, target: str) -> str:
    kind, target = str(kind or ""), str(target or "")
    if kind == _WORK_LEDGER_KIND:
        return WORK_LEDGER_WATCH
    if kind == _PR_KIND:
        return f"pr:{target}"
    return f"{kind}:{target}"


_PR_URL = re.compile(r"^pr:https?://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)/?$", re.IGNORECASE)
_PR_SHORT = re.compile(r"^pr:([^/\s#]+)/([^/\s#]+)#(\d+)$")


def canonical_watch_id(watch_id: str) -> str:
    """*watch_id* in its comparison form: a GitHub PR, as a URL or ``pr:owner/repo#n``,
    becomes ``pr:owner/repo#n`` with owner and repo case-folded (GitHub names are
    case-insensitive); any other id unchanged. Used only to compare ids: a row keeps
    and shows the target as it was given."""
    text = str(watch_id or "").strip()
    match = _PR_URL.fullmatch(text) or _PR_SHORT.fullmatch(text)
    if match is None:
        return text
    owner, repo, number = match.groups()
    return f"pr:{owner.casefold()}/{repo.casefold()}#{number}"


def same_watch(a: str, b: str) -> bool:
    """Whether watch ids *a* and *b* name the same watch."""
    return canonical_watch_id(a) == canonical_watch_id(b)


def prompt_watch_id(watch: str, default_patrol: bool) -> str:
    """The watch a prompt-loop arm (``monitor_start``, the patrol) addresses."""
    if default_patrol or str(watch or "").strip() == WORK_LEDGER_WATCH:
        return WORK_LEDGER_WATCH
    return PROMPT_WATCH


def watch_identity(loop: Any) -> str:
    """*loop*'s stable watch id: its stored ``watch_id``, else derived from the row."""
    stored = getattr(loop, "watch_id", "")
    monitor = getattr(loop, "monitor", None)
    kind = str(getattr(monitor, "kind", "") or "") if monitor is not None else ""
    if (
        monitor is not None
        and not getattr(loop, "gate", False)
        and kind != _WORK_LEDGER_KIND
        and getattr(loop, "default_patrol", False) is not True
    ):
        # A structured watch's id follows its CURRENT subject, so a retarget
        # (``monitor_update`` target) is found again by an arm of the new target.
        return monitor_watch_id(kind, str(getattr(monitor, "target", "") or ""))
    if (
        kind == _WORK_LEDGER_KIND
        or getattr(loop, "default_patrol", False) is True
        or getattr(loop, "watch", "") == WORK_LEDGER_WATCH
    ):
        # Before the stored id: a prompt loop re-pointed at the ledger keeps the
        # ``watch_id`` it was stored under, but now answers to the ledger's.
        return WORK_LEDGER_WATCH
    if isinstance(stored, str) and stored:
        return stored
    if monitor is not None and not getattr(loop, "gate", False):
        return monitor_watch_id(kind, str(getattr(monitor, "target", "") or ""))
    return PROMPT_WATCH


def screen_closed(svc: Any, rows: list[Any], render: Callable[[object], str]) -> list[Any]:
    """The stored extra watches that may arm now, judged by each session's saved state.

    A close drops its slot's held rows only after it committed (``forget_held``); a
    failed write, a crash between the two, or an older build can still leave one on
    disk. So the decision is taken where a row becomes live, from the PERSISTED
    closed marker the close commits (``session_closed`` reads it; a reopen clears it):

    - closed: a row that would run is dropped and the store marked for a write; a
      stopped row (``active`` False) is kept, since it arms nothing and carries the
      watch's outcome, as the primary row's survives the same close;
    - open (loaded or not): it arms;
    - unknown (an unreadable or missing marker): it stays held, unarmed, and is
      logged; a row is never deleted on a state that could not be read.
    """
    resolver = getattr(svc, "_session_closed_resolver", None)
    if resolver is None:
        return rows
    from kiro_crew.autonudge_service.model import is_channel_key

    keep: list[Any] = []
    for raw in rows:
        slot = str(raw.get("slot_key") or "") if isinstance(raw, dict) else ""
        if not slot or is_channel_key(slot):
            keep.append(raw)
            continue
        try:
            closed = resolver(slot)
        except Exception:  # noqa: BLE001 - an unknown state holds the row
            closed = None
        if closed is False or _stopped(raw):
            keep.append(raw)
        elif closed is True:
            svc._store_dirty = True
            logger.info(
                "autonudge: watch %s on %s dropped: its session was closed",
                render(raw.get("id")),
                render(slot),
            )
        else:
            svc._store.held_watches.append(deepcopy(raw))
            logger.warning(
                "autonudge: watch %s on %s is held: its session's closed state could not "
                "be read; it will not run until a restart can read it",
                render(raw.get("id")),
                render(slot),
            )
    return keep


def _stopped(raw: Any) -> bool:
    # A stored row that arms nothing: its outcome is history a close keeps.
    return isinstance(raw, dict) and raw.get("active") is False


def warn_held(rows: list[Any], render: Callable[[object], str]) -> None:
    """Log one warning per stored watch a load holds because the part is not ``on``.

    Rollback visibility: with the core off, in shadow, or with ``watches`` in
    ``routing.fallback``, the store's extra watches are kept but never armed, and this
    is the one place that says so. Only the loop id, the watch id and the slot key are
    named (each through *render*, the loader's log-safe rendering); never raises.
    """
    for raw in rows:
        try:
            row = raw if isinstance(raw, dict) else {}
            logger.warning(
                "autonudge: watch %s (%s) on %s is held: the routing core is off; "
                "it will not run until routing.core is on",
                render(row.get("id")),
                render(row.get("watch_id")),
                render(row.get("slot_key")),
            )
        except Exception:  # noqa: BLE001 - a log line never fails a load
            continue


def loaded_watch_ok(loop: Any, *, from_watches: bool) -> bool:
    """Normalise a loaded row's ``watch_id``; False holds a ``"watches"`` row unarmed.

    A ``"loops"`` row is the legacy watch by where it is stored, so any ``watch_id`` it
    carries is cleared. A ``"watches"`` row without a usable id cannot be addressed.
    """
    raw = getattr(loop, "watch_id", "")
    if not from_watches:
        loop.watch_id = ""
        return True
    if not isinstance(raw, str) or not raw.strip():
        logger.warning("AutoNudge: holding stored watch %s -- it has no watch_id", loop.id)
        return False
    loop.watch_id = raw.strip()[:MAX_WATCH_ID_CHARS]
    return True


# ── slot lookups ──


class WatchController:
    """The slot -> watches view of one service's loop table, with its collaborators injected.

    Built once by the service at construction (``AutoNudgeService.__init__``): *rows* reads
    the live loop table, *is_channel_key* and *fold* are the slot-key rules ``_find_by_slot``
    uses, and *will_fire* is the per-row "its next tick fires a turn" predicate
    (``ledger_wake``'s). Nothing here looks up a service, a gateway or a config singleton.

    :meth:`drives` is this controller's ``LoopDrivesQuery``: the Runtime asks it whether a
    session's loops will drive its next turn, instead of importing the watch module.
    """

    def __init__(
        self,
        *,
        rows: Callable[[], Iterable[Any]],
        is_channel_key: Callable[[str], bool],
        fold: Callable[[str], str],
        will_fire: Callable[[Any], bool],
        mode: Callable[[], str],
    ) -> None:
        self._rows = rows
        self._is_channel_key = is_channel_key
        self._fold = fold
        self._will_fire = will_fire
        self._mode = mode
        #: Shadow readings, in memory only (:func:`shadow_stats`).
        self.shadow_counts: Counter[str] = Counter()
        #: Slot keys admitting a fire callback right now (:func:`admit_turn`).
        self.admitting: set[str] = set()
        self.admitting_shadow: set[str] = set()

    def find_all(self, slot_key: str) -> list[Any]:
        """Every row on *slot_key* (legacy watch first): exact match, else the fold."""
        rows = list(self._rows())
        found = [lp for lp in rows if lp.slot_key == slot_key]
        if not found and slot_key and not self._is_channel_key(slot_key):
            found = [
                lp
                for lp in rows
                if self._is_channel_key(lp.slot_key) and self._fold(lp.slot_key) == slot_key
            ]
        return sorted(found, key=lambda lp: 0 if not getattr(lp, "watch_id", "") else 1)

    def find_watch(self, slot_key: str, watch_id: str) -> Any:
        for lp in self.find_all(slot_key):
            if same_watch(watch_identity(lp), watch_id):
                return lp
        return None

    def drives(self, session_key: str) -> bool:
        """``LoopDrivesQuery``: whether an ACTIVE watch on *session_key* fires its next turn.

        Every watch under ``on``; the slot's legacy watch otherwise. Unreadable is False.
        """
        try:
            rows = self.find_all(session_key)
            if self._mode() != "on":
                rows = rows[:1]
            return any(getattr(lp, "active", False) is True and self._will_fire(lp) for lp in rows)
        except Exception:  # noqa: BLE001 - a query never fails its caller
            logger.debug("watches: drives(%s) unreadable", session_key, exc_info=True)
            return False


def controller_of(svc: Any) -> WatchController | None:
    """The controller the service was built with, or ``None`` (a test fake)."""
    found = getattr(svc, "_watches", None)
    return found if isinstance(found, WatchController) else None


def find_all(svc: Any, slot_key: str) -> list[Any]:
    """Every row on *slot_key* (legacy watch first). A service without a controller (a
    test fake) answers through ``get_by_slot``."""
    controller = controller_of(svc)
    if controller is not None:
        return controller.find_all(slot_key)
    getter = getattr(svc, "get_by_slot", None)
    one = getter(slot_key) if callable(getter) else None
    return [one] if one is not None else []


def find_watch(svc: Any, slot_key: str, watch_id: str) -> Any:
    for lp in find_all(svc, slot_key):
        if same_watch(watch_identity(lp), watch_id):
            return lp
    return None


def slot_rows(svc: Any, slot_key: str) -> list[Any]:
    """The rows a slot-scoped reader judges: every watch under ``on``, else the legacy row.

    Off answers exactly ``[get_by_slot(slot_key)]`` (or ``[]``), so a plural reader keeps
    today's reading byte for byte. Lookup errors propagate, as they did.
    """
    if watches_on(svc) and controller_of(svc) is not None:
        return find_all(svc, slot_key)
    getter = getattr(svc, "get_by_slot", None)
    one = getter(slot_key) if callable(getter) else None
    return [one] if one is not None else []


def legacy_row(svc: Any, slot_key: str) -> Any:
    rows = find_all(svc, slot_key)
    return rows[0] if rows else None


def current_row(svc: Any, binding: str, *, loop_id: str = "", watch: str = "") -> Any:
    """The row a stale-wake check compares a wake's loop id against.

    Off: the slot's one loop (``get_by_slot``), as today. On: the current row of the
    WAKE'S OWN watch (*watch*, else the identity of the row *loop_id* names), so a wake
    is judged against its watch and never against a sibling. With neither, the slot's
    legacy watch, as today. A wake whose row is gone has no current row.
    """
    if not watches_on(svc):
        return svc.get_by_slot(binding)
    rows = find_all(svc, binding)

    def of_watch(wid: str) -> Any:
        return next((lp for lp in rows if same_watch(watch_identity(lp), wid)), None)

    if watch:
        return of_watch(watch)
    if not loop_id:
        return rows[0] if rows else None
    for lp in rows:
        if getattr(lp, "id", None) == loop_id:
            return of_watch(watch_identity(lp))
    getter = getattr(svc, "get_by_id", None)
    row = getter(loop_id) if callable(getter) else None
    if row is None or not any(lp is row for lp in rows):
        return None
    return of_watch(watch_identity(row))


def resolve_target(
    svc: Any, binding: str, watch_id: str = "", *, wake_loop_id: str = ""
) -> tuple[Any, str]:
    """The row a stop or update addresses, and a refusal text when it cannot be chosen.

    A named watch must match in every mode. Off, an unnamed request uses ``get_by_slot``.
    On: a wake addresses only its own watch, even with an explicit name.
    One watch is the target as today, and several are refused by name -- a stop
    never ends every watch silently.
    """
    if not watches_on(svc) and not watch_id:
        return svc.get_by_slot(binding), ""
    rows = slot_rows(svc, binding)
    ids = ", ".join(watch_identity(lp) for lp in rows)
    if wake_loop_id:
        own = next((lp for lp in rows if lp.id == wake_loop_id), None)
        if own is None:
            return None, "The watch that delivered this wake is no longer on this session."
        if watch_id and not (same_watch(watch_identity(own), watch_id) or own.id == watch_id):
            return None, "A wake may change only its own watch; nothing was changed."
        return own, ""
    if watch_id:
        for lp in rows:
            if same_watch(watch_identity(lp), watch_id) or lp.id == watch_id:
                return lp, ""
        if not rows:
            return None, ""
        return None, f"No watch {watch_id!r} on this session; its watches are: {ids}."
    if len(rows) <= 1:
        return (rows[0] if rows else None), ""
    return None, (
        f"This session holds several watches ({ids}); pass watch_id to choose one. "
        "Nothing was changed."
    )


# ── arming ──


def _arm_outcome(
    existing: Any, *, replace_existing: bool, replace_stopped: bool, displaces_default: bool
) -> str:
    if existing is None:
        return "new"
    if displaces_default:
        return "displaced"
    if not replace_existing and (getattr(existing, "active", False) or not replace_stopped):
        return "refused"
    return "replaced"


def replace_target(rows: list[Any], watch_id: str) -> Any:
    """The row an explicit replace (``replace_existing=True``) ends under ``on``.

    A replace is a person's explicit action, so it keeps today's experience: it ends the
    slot's watch it stands for -- its own watch, else the slot's first watch that is not
    the conductor patrol -- and never stacks beside it. The patrol is ended only by an
    arm of the patrol itself, so a replace leaves it running.
    """
    own = next((lp for lp in rows if same_watch(watch_identity(lp), watch_id)), None)
    if own is not None or watch_id == WORK_LEDGER_WATCH:
        return own
    return next((lp for lp in rows if watch_identity(lp) != WORK_LEDGER_WATCH), None)


def placement(existing: Any, watch_id: str) -> str:
    """The new row's stored ``watch_id`` when it takes *existing*'s place."""
    return "" if not getattr(existing, "watch_id", "") else watch_id


def arm_existing(
    svc: AutoNudgeService, slot_key: str, watch_id: str, *, replace_existing: bool = False
) -> tuple[Any, str]:
    """Under ``on``: (the row the arm meets or ``None``, the new row's ``watch_id``).

    A create-only arm meets the row of *watch_id* only; a different watch arms beside it.
    An explicit replace meets :func:`replace_target`. The new row keeps the replaced row's
    placement; a first watch on an empty slot is the legacy watch (``""``); any other is
    stored beside it under *watch_id*. Every existing create-only, evidence, in-flight and
    stop rule then applies to the returned row only.
    """
    from kiro_crew.autonudge_service.model import MonitorUpdateConflict

    rows = find_all(svc, slot_key)
    if replace_existing:
        existing = replace_target(rows, watch_id)
    else:
        existing = next((lp for lp in rows if same_watch(watch_identity(lp), watch_id)), None)
    active_count = sum(bool(lp.active) for lp in rows)
    if not getattr(existing, "active", False) and active_count >= MAX_WATCHES_PER_SLOT:
        raise MonitorUpdateConflict(
            f"session already holds {active_count} active watches (the limit); stop one first"
        )
    if existing is not None:
        return existing, placement(existing, watch_id)
    if not rows:
        return None, ""
    return None, watch_id


def drop_held(svc: Any, slot_key: str) -> list[dict[str, Any]]:
    """Drop *slot_key*'s held watch rows (stored, never armed) from memory; the rows dropped.

    The slot match is the controller's: exact, else its fold, as ``find_all`` reads.
    A stopped row stays: it would never run, and it keeps the watch's outcome. The
    caller persists the drop.
    """
    store = getattr(svc, "_store", None)
    if store is None:
        return []
    held = list(getattr(store, "held_watches", None) or [])
    controller = controller_of(svc)
    fold = controller._fold if controller is not None else (lambda key: key)

    def on_slot(row: Any) -> bool:
        key = str(row.get("slot_key") or "") if isinstance(row, dict) else ""
        return (key == slot_key or fold(key) == fold(slot_key)) and not _stopped(row)

    dropped = [row for row in held if on_slot(row)]
    if dropped:
        store.held_watches = [row for row in held if not on_slot(row)]
    return dropped


def refuse_identity_collision(svc: Any, loop: Any, watch: str) -> None:
    """Raise when giving *loop* the subject *watch* would make it answer to a sibling's id.

    Only under ``on``; off, a slot holds one row. A named stop or update picks the
    first row with an id, so two rows sharing one would let it pick the wrong watch.
    """
    from kiro_crew.autonudge_service.model import MonitorUpdateConflict

    if not watches_on(svc):
        return
    wanted = prompt_watch_id(watch, bool(getattr(loop, "default_patrol", False)))
    if same_watch(wanted, watch_identity(loop)):
        return
    for row in find_all(svc, loop.slot_key):
        if row is not loop and same_watch(watch_identity(row), wanted):
            raise MonitorUpdateConflict(
                f"this session already has a {wanted!r} watch; stop or update that one"
            )


def refuse_resume_over_capacity(svc: AutoNudgeService, loop: Any) -> None:
    """Raise when resuming *loop* would push its slot past ``MAX_WATCHES_PER_SLOT``.

    Only under ``on``; off, a slot holds one row and nothing changes. Called under the
    service lock, before the row is touched, so a refused resume leaves it paused.
    """
    from kiro_crew.autonudge_service.model import MonitorUpdateConflict

    if not watches_on(svc):
        return
    active_count = sum(bool(lp.active) for lp in find_all(svc, loop.slot_key) if lp is not loop)
    if active_count >= MAX_WATCHES_PER_SLOT:
        raise MonitorUpdateConflict(
            f"session already holds {active_count} active watches (the limit); stop one first"
        )


def legacy_or_watch(
    svc: AutoNudgeService,
    slot_key: str,
    watch_id: str,
    *,
    replace_existing: bool,
    replace_stopped: bool,
    displaces: Any,
) -> tuple[Any, str | None]:
    """The arm path's lookup: ``(existing, new watch_id or None)``.

    ``None`` as the second value means today's path (off or shadow): *existing* is the
    slot's one loop. Shadow also records what the per-watch arm would have done;
    *displaces* answers the default-patrol displacement for a candidate row.
    """
    current = mode(svc)
    if current == "on":
        return arm_existing(svc, slot_key, watch_id, replace_existing=replace_existing)
    legacy = svc._find_by_slot(slot_key)
    if current == "shadow":
        started = time.perf_counter()
        try:
            today = _arm_outcome(
                legacy,
                replace_existing=replace_existing,
                replace_stopped=replace_stopped,
                displaces_default=bool(displaces(legacy)),
            )
            rows = find_all(svc, slot_key)
            target = (
                replace_target(rows, watch_id)
                if replace_existing
                else next((lp for lp in rows if same_watch(watch_identity(lp), watch_id)), None)
            )
            would = (
                "arm-beside"
                if target is None and legacy is not None
                else _arm_outcome(
                    target,
                    replace_existing=replace_existing,
                    replace_stopped=replace_stopped,
                    displaces_default=bool(displaces(target)),
                )
            )
            _shadow_record(svc, f"{today}->{would}", f"slot {slot_key} watch {watch_id}", started)
        except Exception:  # noqa: BLE001 - shadow never reaches the old path
            logger.debug("AutoNudge watches shadow failed", exc_info=True)
    return legacy, None


# ── turn admission ──


def admit_turn(svc: Any, loop: Any) -> tuple[bool, str]:
    """Claim *loop*'s slot for one fire callback: ``(admitted, key to release)``.

    Non-blocking: a held slot answers not admitted, which the fire path settles as a busy
    refusal (the watch re-arms on backoff), because a channel fire awaits its whole turn
    and a blocking lock would queue watches behind it. Off admits everything and claims
    nothing; shadow claims a shadow set and only counts what would have been refused.
    """
    current = mode(svc)
    controller = controller_of(svc)
    if current == "off" or controller is None:
        return True, ""
    key = str(getattr(loop, "slot_key", "") or "")
    if current == "shadow":
        try:
            held = controller.admitting_shadow
            if key in held:
                _shadow_record(
                    svc, "admitted->busy", f"slot {key} loop {loop.id}", time.perf_counter()
                )
                return True, ""
            held.add(key)
            return True, "shadow:" + key
        except Exception:  # noqa: BLE001 - shadow never reaches the old path
            return True, ""
    held = controller.admitting
    if key in held:
        logger.info(
            "AutoNudge: watch %s found its session admitting another watch's turn -- busy",
            loop.id,
        )
        return False, ""
    held.add(key)
    return True, key


def release_turn(svc: Any, key: str) -> None:
    controller = controller_of(svc)
    if not key or controller is None:
        return
    if key.startswith("shadow:"):
        controller.admitting_shadow.discard(key[len("shadow:") :])
        return
    controller.admitting.discard(key)


def busiest_watch(rows: list[Any]) -> Any:
    """The watch whose turn most recently fired: the one a turn's facts belong to.

    shortcut: the turn-end hook does not carry the delivering loop id, so the latest
    ``last_fire_ts`` stands in for it; upgrade when ``notify_turn_complete`` gets the id.
    """
    return max(rows, key=lambda lp: getattr(lp, "last_fire_ts", 0.0) or 0.0) if rows else None
