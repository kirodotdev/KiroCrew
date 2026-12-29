"""Loop jobs: a plain nudge loop (``monitor_start`` with no subject) on the quiet-time schedule.

A loop job is a quiet-time ``every`` job of the second engine (:mod:`.idle`): it wakes its
chat N seconds after the end of the last turn it started, holds for any other turn, and
counts only wakes whose turn ran. Beside that timing it keeps a nudge loop's rules: its
target (:data:`TARGET_PREFIX`), which ``schedule list`` and an older build do not read as a
chat; its row in :data:`FILE_NAME`, which an older build never opens; its caps, stop file,
stand-downs, approval hold, boot pacing, memory hold and Run now; and the
``[auto-nudge cycle N]`` line. The whole contract is the "Loop jobs" bullet of
docs/system-specs/modules/channel-host.md.

Both its rows and ``idle.json`` have one writer (:meth:`Loops._transact`, :meth:`Loops.locked`),
a task a cancelled caller cannot end early: every change of a loop is decided under it on
the rows as they are, written, and only then seen.

A plain dashboard arm makes one while the schedule runs (``autonudge_service.schedule_bridge``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, TypeVar

from kiro_crew.scheduling import idle

if TYPE_CHECKING:
    from types import ModuleType

    from kiro_crew.autonudge_service.boot_pacer import BootPacer
    from kiro_crew.cron_service.model import CronJob
    from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation

logger = logging.getLogger(__name__)

T = TypeVar("T")
Rows = dict[str, dict[str, Any]]

#: What a loop job's target begins with; the chat's names follow, as in its inbox key.
TARGET_PREFIX = "wakes-loop:"
#: The loop rows, beside ``idle.json``.
FILE_NAME = "loops.json"
#: Today's ``monitor_start`` cycle cap for a plain loop (``mcp_tools._limits``).
DEFAULT_MAX_CYCLES = 24
#: The caller caps a loop takes: 0 (none) only from the owner's route, as today.
MAX_CYCLES_LIMIT = 1000
#: How long after the turn that spent its cap a loop stops (``timers._CAP_STOP_GRACE_SECS``;
#: the recorded decision "A loop at its cycle cap wakes within two minutes of a turn").
CAP_GRACE_SECS = 120.0
#: Where an arm came from.
ORIGINS = frozenset({"monitor_start", "workflow", "popover", "carried"})
#: The chat modes that take a wake only from a loop their own turn armed.
_SELF_ARM_MODES = frozenset({"crew", "member"})
#: How many times a released loop's owed wake asks for a run while one still holds its claim.
_WAKE_TRIES = 30


def _now() -> float:
    return time.time()


def _model() -> ModuleType:
    """The old engine's loop model, whose reasons, counts and clock a loop job keeps. Read
    when a loop job is, as the tool listing imports :mod:`.chat_wakes`."""
    from kiro_crew.autonudge_service import model

    return model


def target_of(chat: Conversation) -> str:
    """The target of a loop job of *chat*."""
    from kiro_crew.scheduling.chat_wakes import _KEY_PREFIX

    return TARGET_PREFIX + chat.inbox[len(_KEY_PREFIX) :]


def chat_of(target: object) -> Conversation | None:
    """The chat a loop job's *target* names, or None for any other target."""
    from kiro_crew.scheduling.chat_wakes import _KEY_PREFIX, conversation_in

    if not isinstance(target, str) or not target.startswith(TARGET_PREFIX):
        return None
    return conversation_in(_KEY_PREFIX + target[len(TARGET_PREFIX) :])


def is_loop(job: CronJob | None) -> bool:
    return job is not None and chat_of(job.target_session_key) is not None


def _ceiling() -> int:
    """The operator's runtime ceiling; the shipped one when it cannot be read, so a loop
    never runs uncapped because a policy read failed."""
    from kiro_crew.monitoring.limits import DEFAULT_RUNTIME_CEILING_SECS, runtime_ceiling_secs

    try:
        return int(runtime_ceiling_secs())
    except Exception:  # noqa: BLE001 - the shipped ceiling is the floor
        logger.debug("loop jobs: the runtime ceiling cannot be read", exc_info=True)
        return DEFAULT_RUNTIME_CEILING_SECS


@dataclass(frozen=True)
class LoopRow:
    """A loop job's own fields (:data:`FILE_NAME`)."""

    loop_id: str
    max_cycles: int = DEFAULT_MAX_CYCLES
    #: 0: none. A row that cannot say takes the runtime ceiling (:func:`row_of`).
    max_runtime_secs: int = 0
    stop_file: str = ""
    banner: str = ""
    #: Why it ended, or "" while it runs.
    stopped_reason: str = ""
    #: An approval the loop's turn waits on holds its next wake, since *held_since*.
    held: bool = False
    held_since: float = 0.0
    #: A wake came due while it was held: the person's answer wakes it at once.
    owed: bool = False
    #: Seconds of approval holds handed back to the runtime budget.
    held_secs: float = 0.0
    #: When the runtime budget counts from (a resume of a spent budget moves it), else 0:
    #: the job's own creation.
    runtime_from: float = 0.0
    #: Cycles in a row that got no model session, and that failed after their start.
    start_failures: int = 0
    failures: int = 0
    #: The chat's own turn armed it: the one proof a crew or member chat takes its wake on.
    self_armed: bool = False
    #: A resume cleared its stop reason and has not turned the job on yet: the one row with
    #: no reason that may still resume, so a resume cut off half way can be done again.
    resuming: bool = False
    #: Names the loop's text for an edit's stale check; a new one with each text written.
    goal_token: str = ""
    #: Counts the loop's text edits: a failure of a turn sent before the last edit is not
    #: charged to the new text.
    generation: int = 0
    #: The wake a text edit found pending, sent with the text before it: dropped when its
    #: chat takes it, also after a restart (:meth:`Loops.at_delivery`).
    stale_event: str = ""
    #: When its last wake started its turn, else 0.
    fired_at: float = 0.0
    origin: str = "monitor_start"
    #: The old engine's loop id it was carried from, else "", and what that row held when it
    #: was carried: a row still holding it at the next start was not run again since.
    legacy_id: str = ""
    legacy_mark: str = ""
    #: The old engine's loop of its chat this one replaced, written with the arm: that loop
    #: wakes nothing while this job is here (``schedule_bridge.replaced_own``).
    replaces: str = ""
    #: Another loop of its chat replaced it, and its removal has not landed yet
    #: (:meth:`Loops.retire`).
    replaced: bool = False


#: Each field's type, read from :class:`LoopRow` itself (its annotations are names).
_KINDS: dict[str, type] = {"str": str, "int": int, "float": float, "bool": bool}
_FIELD_TYPES = {name: _KINDS[str(kind)] for name, kind in LoopRow.__annotations__.items()}


def row_of(raw: object, job_id: str) -> LoopRow:
    """The row *raw* holds, field by field: a field missing or of another type takes its
    default, so an unreadable row never stops the loop. The loop id falls back to the
    job's id."""
    fields = raw if isinstance(raw, dict) else {}
    kept: dict[str, Any] = {}
    for name, kind in _FIELD_TYPES.items():
        value = fields.get(name)
        # bool is an int: a count, a cap or a time given as true is no number.
        if isinstance(value, bool) != (kind is bool):
            continue
        if kind is float and isinstance(value, (int, float)):
            kept[name] = float(value)
        elif isinstance(value, kind):
            kept[name] = value
    row = LoopRow(**{"loop_id": job_id, **kept})
    if not row.loop_id:
        row = replace(row, loop_id=job_id)
    if row.max_cycles < 0 or row.max_cycles > MAX_CYCLES_LIMIT:
        row = replace(row, max_cycles=DEFAULT_MAX_CYCLES)
    if "max_runtime_secs" not in kept or row.max_runtime_secs < 0:
        row = replace(row, max_runtime_secs=_ceiling())
    return row


def stop_of(row: LoopRow, wakes: int, elapsed: float) -> str:
    """Why a loop whose turns ran *wakes* times over *elapsed* awake seconds ends now, by its
    caps and its failure counts; "" while it runs. Pure."""
    model = _model()
    if row.max_cycles and wakes >= row.max_cycles:
        return str(model.CYCLE_CAP_REASON)
    if row.max_runtime_secs and elapsed >= row.max_runtime_secs:
        return str(model.RUNTIME_BUDGET_REASON)
    if row.start_failures >= model._START_FAILURE_STANDDOWN_AFTER:
        return str(model.SESSION_START_FAILURE_REASON)
    if row.failures >= model._CONSECUTIVE_FAILURE_STANDDOWN_AFTER:
        return str(model.CONSECUTIVE_FAILURE_REASON)
    return ""


class LoopRows:
    """The loop rows on disk, ``{job: fields}``. A file that could not be read, decoded or
    parsed is :attr:`unread`: its rows read as their defaults, and nothing writes over it
    until a read succeeds, so a passing fault never erases the rows it hid."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.rows: Rows = {}
        self.unread = False

    def load(self) -> None:
        """Blocking."""
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.unread = False
            return
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            self.unread = True
            logger.warning("loop jobs: %s cannot be read; their defaults hold", self._path)
            return
        self.unread = False
        self.rows = {str(job): row for job, row in data.items() if isinstance(row, dict)}

    def write(self, text: str) -> None:
        """Blocking. Raises ``OSError``."""
        from kiro_crew.atomic_write import atomic_write

        atomic_write(self._path, text, restrict_to_owner=True)


class Loops:
    """The loop jobs of one :class:`~.chat_wakes.ChatWakes`, which keeps their jobs; this
    keeps their rows, the loop rules, and what lives only in this process."""

    def __init__(self, wakes: ChatWakes) -> None:
        self._wakes = wakes
        self.store: LoopRows | None = None
        #: The one writer of the loop rows and of ``idle.json``.
        self._lock = asyncio.Lock()
        #: Per job, the object ``runtime_elapsed`` keeps its awake-clock anchor on.
        self._clocks: dict[str, SimpleNamespace] = {}
        #: Per held job, when its hold began on the awake clock (``platform_compat``).
        self._held_awake: dict[str, float] = {}
        #: Loop jobs that fired in this process: the first fire waits for the boot pacer.
        self._fired: set[str] = set()
        #: Jobs whose accepted Run now has not sent yet, and the events those runs sent.
        self._run_now: set[str] = set()
        self._released: set[str] = set()
        #: Per job, what ends its fire's wait for memory early: a Run now.
        self._memory_waits: dict[str, asyncio.Event] = {}
        #: The start-failure streak each job was deferred for already.
        self._deferred: dict[str, int] = {}
        #: Jobs another loop of their chat replaced whose removal has not landed yet.
        self._replaced: set[str] = set()
        #: Events dropped at delivery for a text edited since they were sent, until their
        #: end is told (:meth:`superseded`).
        self._stale: set[str] = set()
        #: The waiting wakes whose refusal by a crew or member tab is audited already.
        self._audited: set[str] = set()
        #: Per job, the stops of it run one at a time (:meth:`stop`), and so do its edits.
        self._stops: dict[str, asyncio.Lock] = {}
        self._edits: dict[str, asyncio.Lock] = {}
        #: The text generation each sent wake was sent with, the wake each job's chat is
        #: taking now, and the generation of each job's last wake that started its turn.
        #: In memory: across a restart, the row's ``stale_event`` holds what an edit found.
        self._sent_gen: dict[str, int] = {}
        self._taking: dict[str, str] = {}
        self._delivered_gen: dict[str, int] = {}
        self._pacer: BootPacer | None = None
        #: Told ``(job, event)`` after each change a person can see: ``added``, ``updated``,
        #: ``stopped``, ``held``, ``fired`` or ``removed`` (``autonudge_service.schedule_bridge``).
        self.watchers: list[Callable[[CronJob, str], None]] = []

    def load(self, directory: Path) -> None:
        """Read the rows beside the engine's store. Blocking."""
        store = LoopRows(directory / FILE_NAME)
        store.load()
        self.store = store

    def _tell(self, job: CronJob | None, event: str) -> None:
        if job is None:
            return
        for watch in list(self.watchers):
            try:
                watch(job, event)
            except Exception:  # noqa: BLE001 - a watcher must not break a loop's change
                logger.warning("loop jobs: a watcher of %s failed", event, exc_info=True)

    # ── The one writer ──

    async def locked(self, work: Callable[[], T]) -> T:
        """Run the blocking *work* in a thread under the one writer, to its end even when
        the caller is cancelled, so no other write lands in between."""

        async def run() -> T:
            async with self._lock:
                return await asyncio.to_thread(work)

        return await asyncio.shield(asyncio.ensure_future(run()))

    async def _transact(self, decide: Callable[[Rows, Rows], T]) -> T:
        """Under the one writer, *decide* edits copies of the loop rows and the quiet-time
        counts as they are now; what changed is written, then seen. Its answer, or
        ``OSError`` (also while the rows' file is unread). The rows are written before the
        counts, so an ``OSError`` from the counts leaves the rows written: only
        :meth:`resume` edits both, and its row says it may be done again."""
        store, counts = self.store, self._wakes.idle
        if store is None or counts is None:
            raise OSError("the loop rows are not loaded")

        async def run() -> T:
            async with self._lock:
                if store.unread:
                    await asyncio.to_thread(store.load)
                rows = {job: dict(fields) for job, fields in store.rows.items()}
                before = {job: dict(fields) for job, fields in counts.rows.items()}
                times = {job: dict(fields) for job, fields in before.items()}
                answer = decide(rows, times)
                # Only the counts *decide* edited, never a turn end that came meanwhile.
                edited = {job: row for job, row in times.items() if before.get(job) != row}
                if rows != store.rows:
                    if store.unread:
                        raise OSError("the loop rows cannot be read now")
                    await asyncio.to_thread(store.write, json.dumps(rows, sort_keys=True))
                    store.rows = rows
                if edited:
                    # As ``IdleRows.save`` writes it.
                    await asyncio.to_thread(
                        _write_counts, counts, _merged(counts.rows, before, edited)
                    )
                    counts.rows.update(_merged(counts.rows, before, edited))
                return answer

        return await asyncio.shield(asyncio.ensure_future(run()))

    async def _update(
        self, job_id: str, change: Callable[[LoopRow], dict[str, Any] | None]
    ) -> LoopRow | None:
        """Change *job_id*'s row by *change* (its new fields, or None for none), decided on
        the row as it is under the one writer. The row as written, or None."""

        def decide(rows: Rows, _times: Rows) -> LoopRow | None:
            row = row_of(rows.get(job_id), job_id)
            fields = change(row)
            if fields is not None:
                row = replace(row, **fields)
                rows[job_id] = asdict(row)
            return row if fields is not None else None

        return await self._transact(decide)

    # ── Reads ──

    def job(self, job_id: str | None) -> CronJob | None:
        cron = self._wakes.cron
        job = cron.get_job(job_id) if job_id and cron is not None else None
        return job if is_loop(job) else None

    def row(self, job_id: str) -> LoopRow:
        store = self.store
        return row_of(store.rows.get(job_id) if store is not None else None, job_id)

    def goal_token(self, job: CronJob) -> str:
        """What names *job*'s text for an edit's stale check: its row's token, or for a row
        written before tokens, one made from its id and text."""
        import hashlib

        return self.row(job.id).goal_token or (
            hashlib.sha256(f"{job.id}\0{job.message}".encode()).hexdigest()[:16]
        )

    def wakes(self, job_id: str) -> int:
        rows = self._wakes.idle
        return rows.wakes(job_id) if rows is not None else 0

    def _clock(self, job_id: str, start: float) -> SimpleNamespace:
        clock = self._clocks.setdefault(job_id, SimpleNamespace(created_ts=start))
        clock.created_ts = start
        return clock

    def _start(self, job: CronJob, row: LoopRow) -> float:
        return row.runtime_from or job.created_ts

    def held_for(self, job_id: str, row: LoopRow) -> float:
        """How long *row*'s hold has lasted on the awake clock, for release, resume and the
        budget alike; a hold begun before a restart is anchored once from its wall start."""
        from kiro_crew import platform_compat

        if not row.held:
            return 0.0
        began = self._held_awake.get(job_id)
        if began is None:
            waited = max(_now() - row.held_since, 0.0) if row.held_since else 0.0
            began = self._held_awake[job_id] = platform_compat.awake_now() - waited
        return max(platform_compat.awake_now() - began, 0.0)

    def elapsed(self, job_id: str, start: float) -> float:
        """Awake seconds since *start*, on the old engine's clock, less the approval holds
        handed back."""
        row = self.row(job_id)
        spent = float(_model().runtime_elapsed(self._clock(job_id, start), start))
        return max(spent - row.held_secs - self.held_for(job_id, row), 0.0)

    def stop_reason(self, job_id: str) -> str:
        """Why the loop job *job_id* ends now by its caps and counts; "" while it runs or
        when it is no loop job."""
        job = self.job(job_id)
        if job is None:
            return ""
        row = self.row(job_id)
        return stop_of(row, self.wakes(job_id), self.elapsed(job_id, self._start(job, row)))

    def waits(self, chat: Conversation, event_id: object) -> bool:
        """Whether a loop's waiting wake is set aside while the rows behind it go on: held for
        an approval, or refused by a crew or member tab (audited once per wake)."""
        job_id = idle.job_of(event_id)
        if job_id is None or self.job(job_id) is None:
            return False
        row = self.row(job_id)
        if row.held:
            return True
        state = self._wakes._orch.dashboard_state
        slot = state.get_slot(chat.tab) if state is not None else None
        if slot is None or admits(slot, {"self_armed": row.self_armed}):
            return False
        if isinstance(event_id, str) and event_id not in self._audited:
            self._audited.add(event_id)
            audit = audit_refused(chat.tab, slot, row.loop_id, row.self_armed)
            self._wakes._keep(asyncio.ensure_future(audit))
        return True

    def header(self, job_id: str) -> str:
        """The first line of the loop's next wake: ``[auto-nudge cycle N]``, and its
        budget line when it has a cap."""
        job = self.job(job_id)
        row = self.row(job_id)
        start = self._start(job, row) if job is not None else 0.0
        elapsed = self.elapsed(job_id, start) if job is not None else 0.0
        view = SimpleNamespace(
            cycle_count=self.wakes(job_id),
            max_cycles=row.max_cycles,
            max_runtime_secs=row.max_runtime_secs,
            created_ts=start,
            monitor=None,
        )
        # The budget line reads the time spent as now less the start.
        return str(_model().nudge_cycle_header(view, now=start + elapsed if start else None))

    def wake(self, chat: Conversation, event_id: object) -> dict[str, Any] | None:
        """What the Receiver needs for a signed loop event of *chat*: its cycle, loop id,
        first line, stop file, banner and whether its own turn armed it. None for any
        other event."""
        job_id = idle.job_of(event_id)
        job = self.job(job_id)
        if job is None or job_id is None or chat_of(job.target_session_key) != chat:
            return None
        row = self.row(job_id)
        if isinstance(event_id, str):
            self._taking[job_id] = event_id
        return {
            "job": job_id,
            "cycle": self.wakes(job_id) + 1,
            "loop_id": row.loop_id,
            "header": self.header(job_id),
            "stop_file": row.stop_file,
            "banner": row.banner,
            "self_armed": row.self_armed,
        }

    def released(self, event_id: object) -> bool:
        """Whether *event_id* was sent by a Run now: it skips the quiet release."""
        return isinstance(event_id, str) and event_id in self._released

    def _pending_of(self, job_id: str) -> str:
        """The wake of *job_id* sent and not ended yet: its pending event on disk, else one
        a fire of this process sent with an older text before it was claimed; else ""."""
        pending = self._wakes.pending
        event = pending.row(job_id).pending if pending is not None else ""
        if event:
            return str(event)
        now = self.row(job_id).generation
        sent = [e for e, gen in self._sent_gen.items() if idle.job_of(e) == job_id and gen <= now]
        return sent[-1] if sent else ""

    def superseded(self, job_id: str, event_id: str) -> bool:
        """Whether *event_id*, which ended, was dropped at delivery for a text edited since it
        was sent. It counts no wake, and a wake with the new text is sent now."""
        if event_id not in self._stale:
            return False
        self._stale.discard(event_id)
        self._wakes._keep(asyncio.ensure_future(self._wake_owed(job_id)))
        return True

    def settled(self, event_id: str) -> None:
        """The event *event_id* ran or was dropped: its marks go with it."""
        self._released.discard(event_id)
        self._audited.discard(event_id)
        self._sent_gen.pop(event_id, None)

    # ── Writes ──

    async def add(
        self,
        chat: Conversation,
        message: str,
        idle_secs: int,
        *,
        follows: Any,
        lends: Callable[[], bool] = lambda: True,
        self_armed: bool = False,
        max_cycles: int = DEFAULT_MAX_CYCLES,
        max_runtime_secs: int | None = None,
        unbounded: bool = False,
        stop_file: str = "",
        banner: str = "",
        origin: str = "monitor_start",
        loop_id: str = "",
        legacy_id: str = "",
        legacy_mark: str = "",
        replaces: str = "",
        carried: tuple[int, float, float] | None = None,
    ) -> dict[str, Any]:
        """Store a loop job of *chat*: ``{id, loop_id, next}``. *follows* is the arming turn's
        ``wake_rights.setter_follows``: the chat's mode (True), a listed sender's own right
        (``wake_rights.LISTED``) or none; a loop never has a right that turn lacked. *lends*
        is asked once the grant is signed, as ``ChatWakes.schedule`` asks it: a no stores the
        loop with no right. A runtime of 0 needs *unbounded* (the owner's route). *carried*
        is an old loop's ``(cycle count, next due, created)``, which the job keeps. Raises
        ``ValueError`` for a bad argument or a job that cannot be kept. Once its checks
        pass, an arm is done to its end even when its caller is cancelled, so no row is left
        without its job."""
        from kiro_crew.monitoring.limits import validate_runtime_secs
        from kiro_crew.scheduling.chat_wakes import wake_rights
        from kiro_crew.security import redact_credentials, redact_exfiltration_urls

        if not idle.SOONEST_SECS <= idle_secs <= idle.LATEST_SECS:
            raise ValueError(f"idle_secs must be {idle.SOONEST_SECS} to {idle.LATEST_SECS}")
        if not 0 <= max_cycles <= MAX_CYCLES_LIMIT:
            raise ValueError(f"max_cycles must be 0 to {MAX_CYCLES_LIMIT}")
        if origin not in ORIGINS:
            raise ValueError(f"unknown origin {origin!r}")
        runtime = (
            _ceiling()
            if max_runtime_secs is None
            else validate_runtime_secs(max_runtime_secs, allow_unbounded=unbounded)
        )
        # The store may be a service of somebody else: as a schedule's text.
        safe = redact_credentials(redact_exfiltration_urls(message)[0])[0]
        cron = await self._wakes._engine_for_write()
        return await asyncio.shield(
            asyncio.ensure_future(
                self._arm(
                    cron,
                    chat,
                    safe,
                    idle_secs,
                    follows=follows if follows == wake_rights.LISTED else follows is True,
                    lends=lends,
                    carried=carried,
                    row=LoopRow(
                        loop_id=loop_id or secrets.token_hex(4),
                        max_cycles=max_cycles,
                        max_runtime_secs=runtime,
                        stop_file=stop_file,
                        banner=banner,
                        self_armed=self_armed is True,
                        origin=origin,
                        legacy_id=legacy_id,
                        legacy_mark=legacy_mark,
                        replaces=replaces,
                        goal_token=secrets.token_hex(8),
                        runtime_from=float(carried[2]) if carried else 0.0,
                    ),
                )
            )
        )

    async def _arm(
        self,
        cron: Any,
        chat: Conversation,
        safe: str,
        idle_secs: int,
        *,
        follows: Any,
        lends: Callable[[], bool],
        row: LoopRow,
        carried: tuple[int, float, float] | None = None,
    ) -> dict[str, Any]:
        """:meth:`add`'s writes: the job built and signed, its row stored, then the job."""
        from kiro_crew.cron_service.schedule import compute_next_run_ts
        from kiro_crew.metrics.monitor_loops import record_loop_started
        from kiro_crew.scheduling import chat_wakes

        loop_id = row.loop_id
        async with self._wakes._lock:
            if self._wakes._stopping:
                raise ValueError("Kiro Crew is stopping. Nothing was set.")
            # As ``ChatWakes.schedule``: a chat deleted while this call ran gets no job,
            # which would stay due with every send refused.
            if not await self._wakes.reader.may_send(chat):
                raise ValueError("This chat was deleted. Nothing was set.")
            name = chat_wakes._NAME_PREFIX + secrets.token_hex(6)
            job = cron._build_job(
                name,
                safe,
                every_secs=idle_secs,
                target_session_key=target_of(chat),
                hide_in_chat=True,
                strict_schedule=True,
                # An older build errors at each fire (its target names no chat): no
                # streak of those may pause the loop for this build.
                auto_pause_after_failures=0,
            )
            # The quiet time keeps today's 15 s floor, as a schedule's does.
            job.schedule = replace(job.schedule, every_secs=int(idle_secs))
            await asyncio.to_thread(_check_size, chat, job.id, safe)
            job.header = await asyncio.to_thread(
                chat_wakes.wake_rights.sign_grant,
                chat.inbox,
                name,
                [safe, chat_wakes.time_rule(job)],
                follows=follows,
            )
            if not lends():
                # The arming turn lost its right while the grant was signed.
                job.header = chat_wakes.wake_rights.NO_GRANT
            jobs = {found.id for found in self.jobs_of(chat=None)}

            def arm(rows: Rows, times: Rows) -> bool:
                # The loop id is checked on the rows as they are under the writer.
                if any(row_of(rows.get(other), other).loop_id == loop_id for other in jobs):
                    return False
                rows[job.id] = asdict(row)
                if carried is not None:
                    times[job.id] = _carried_times(carried, int(idle_secs))
                return True

            # The row first, on disk, then the job: a job with no row would take the
            # defaults. A job the store refuses takes its row back with it.
            try:
                armed = await self._transact(arm)
            except OSError as exc:
                raise ValueError(
                    "this computer cannot keep the loop now. Nothing was set."
                ) from exc
            if not armed:
                raise ValueError(f"loop id {loop_id} is taken")
            try:
                await asyncio.to_thread(cron._persist_add_locked, job)
            except Exception as exc:
                await self.forget([job.id])
                raise ValueError(
                    "this computer cannot keep the loop now. Nothing was set."
                ) from exc
            cron._arm_timer()
        # Its budget counts from now, on the awake clock (``restart_runtime_clock``).
        _model().restart_runtime_clock(self._clock(job.id, job.created_ts))
        record_loop_started({"kind": "loop"})
        self._tell(job, "added")
        return {"id": job.id, "loop_id": loop_id, "next": compute_next_run_ts(job)}

    async def carry_again(
        self, job_id: str, message: str, wakes: int, due: float, *, mark: str
    ) -> None:
        """The old loop *job_id* was carried from runs again (resumed on an older build): the
        job takes its text and its count and deadline, and the row's new *mark*
        (``legacy_mark``) in the same write, so a row unchanged since is not taken twice.
        Raises ``OSError``."""
        job = self.job(job_id)
        if job is None:
            return
        if message != job.message:
            await self.edit(job_id, message=message)
        every = int(job.schedule.every_secs or 0)

        def take(rows: Rows, times: Rows) -> None:
            rows[job_id] = asdict(replace(row_of(rows.get(job_id), job_id), legacy_mark=mark))
            times[job_id] = _carried_times((wakes, due, 0.0), every)

        await self._transact(take)

    def jobs_of(self, chat: Conversation | None) -> list[CronJob]:
        """The loop jobs of *chat*, or of every chat, stopped ones included."""
        cron = self._wakes.cron
        if cron is None:
            return []
        return [
            job
            for job in cron.list_jobs(include_disabled=True)
            if (found := chat_of(job.target_session_key)) is not None
            and (chat is None or found == chat)
        ]

    async def forget(self, job_ids: list[str]) -> None:
        """Drop the rows of removed jobs."""
        for job in job_ids:
            self._clocks.pop(job, None)
            self._held_awake.pop(job, None)
            self._stops.pop(job, None)
            self._edits.pop(job, None)
            self._delivered_gen.pop(job, None)
            self._taking.pop(job, None)
            self._replaced.discard(job)
        self._stale = {event for event in self._stale if idle.job_of(event) not in job_ids}
        if self.store is None or self._wakes.idle is None:
            return
        try:
            await self._transact(lambda rows, _times: [rows.pop(job, None) for job in job_ids])
        except OSError as exc:
            logger.warning("loop jobs: rows of removed jobs not saved (%s)", exc.strerror)

    async def stop(
        self, job_id: str, reason: str, *, detail: str = "", saved_first: bool = False
    ) -> bool:
        """Disable *job_id*, keeping its first stop reason and recording the stop as the old
        engine does, once, when the job is off. Whether this stop wrote its reason.

        The stops of one job run one at a time, and only on a job still on: a stop whose
        disable did not land (a busy store, a cancelled caller) left its reason stored and the
        job on, and the next stop turns it off and records it with that first reason. Done to
        its end when its caller is cancelled, so a job turned off always has its record.

        *saved_first*: a person's pause, which turns the job off only once its reason is on
        disk, and else raises ``OSError`` with the job still on, so it can be pressed again.
        A loop's own end (its caps, its stop file) is turned off whatever the write did."""
        return await asyncio.shield(
            asyncio.ensure_future(self._stop(job_id, reason, detail, saved_first))
        )

    async def _stop(self, job_id: str, reason: str, detail: str, saved_first: bool) -> bool:
        async with self._stops.setdefault(job_id, asyncio.Lock()):
            job = self.job(job_id)
            cron = self._wakes.cron
            if job is None or cron is None or not job.enabled:
                return False  # Off already: the stop that turned it off recorded it.
            try:
                row = await self._update(
                    job_id,
                    lambda now: (
                        None
                        if now.stopped_reason
                        else {"stopped_reason": reason, "resuming": False}
                    ),
                )
            except OSError:
                if saved_first:
                    raise
                row = None
                logger.warning("loop jobs: the reason %s of %s is not saved", reason, job_id)
            await cron.enable_job_async(job_id, False)
            stored = row or self.row(job_id)
            await self._record_stop(job, stored, stored.stopped_reason or reason, detail)
            self._tell(self.job(job_id), "stopped")
            return row is not None

    async def resume(self, job_id: str, *, fresh: bool = True) -> bool:
        """Run a stopped loop job again, as the old engine's resume: holds and failure counts
        cleared, enabled only once that is on disk. Not with no stored reason, nor after its
        stop file while that file is there. *fresh* is a person's own resume (the old ``fresh_run``): each spent bound
        is reset on its own; without it both counts are kept, so a spent bound ends the loop
        again at its next fire.

        Until the job is on, the row says ``resuming``: a resume cut off half way (a count
        that was not written, a busy store, a cancelled caller) can be done again, though
        its reason is gone. False when it may not resume; ``OSError`` when it may and its
        rows could not be written."""
        job = self.job(job_id)
        cron = self._wakes.cron
        if job is None or cron is None:
            return False
        model = _model()
        # A loop its stop file finished runs again once the file is gone, as the old
        # engine's ``_stop_file_lifted`` lets it.
        stop_file = self.row(job_id).stop_file
        lifted = bool(stop_file) and not await asyncio.to_thread(_exists, stop_file)

        def decide(rows: Rows, times: Rows) -> float | None:
            """None: not resumable. Else the new start of a spent budget, or 0."""
            row = row_of(rows.get(job_id), job_id)
            if row.stopped_reason in model.FINISHED_LOOP_REASONS and not (
                lifted and row.stopped_reason == model.STOP_SENTINEL_REASON
            ):
                return None
            if not row.stopped_reason and not row.resuming:
                return None
            start = self._start(job, row)
            held_secs = row.held_secs + self.held_for(job_id, row)
            spent = float(model.runtime_elapsed(self._clock(job_id, start), start)) - held_secs
            wakes = int(times.get(job_id, {}).get("wakes", 0))
            restart = 0.0
            if fresh and (
                row.stopped_reason == model.CYCLE_CAP_REASON or 0 < row.max_cycles <= wakes
            ):
                times[job_id] = {**times.get(job_id, {"end": 0.0}), "wakes": 0}
            if fresh and (
                row.stopped_reason == model.RUNTIME_BUDGET_REASON
                or 0 < row.max_runtime_secs <= spent
            ):
                restart, held_secs = _now(), 0.0
            row = replace(row, stopped_reason="", held=False, held_since=0.0, owed=False)
            row = replace(row, held_secs=held_secs, start_failures=0, failures=0, resuming=True)
            rows[job_id] = asdict(replace(row, runtime_from=restart or row.runtime_from))
            return restart

        restart = await self._transact(decide)
        if restart is None:
            return False
        if restart:
            model.restart_runtime_clock(self._clock(job_id, restart))
        self._held_awake.pop(job_id, None)
        self._deferred.pop(job_id, None)
        await cron.enable_job_async(job_id, True)
        try:
            await self._update(job_id, lambda now: {"resuming": False} if now.resuming else None)
        except OSError:
            # The job is on; the mark only lets a resume of it be done again.
            logger.warning("loop jobs: %s resumed, its resume mark is not cleared", job_id)
        self._tell(self.job(job_id), "updated")
        return True

    def retiring(self, job_id: str) -> bool:
        """Whether another loop of *job_id*'s chat replaced it: it wakes nothing, no reader
        shows it, and it waits only for its removal (:meth:`retire`)."""
        if job_id in self._replaced:
            return True
        if self.job(job_id) is None:
            return False
        return self.row(job_id).replaced or self.replaced_by_job(self.row(job_id).loop_id)

    def marked(self, job_id: str) -> bool:
        """Whether *job_id*'s replacement is on disk: its own row, or the row of the job that
        replaced it. Then a restart keeps it hidden."""
        row = self.row(job_id)
        return row.replaced or self.replaced_by_job(row.loop_id)

    def replaced_by_job(self, loop_id: str) -> bool:
        """Whether a loop job's own arm named the loop *loop_id* as the one it replaced
        (``LoopRow.replaces``, written with that arm): a loop of the old engine, or another
        loop job."""
        return bool(loop_id) and any(
            self.row(job.id).replaces == loop_id for job in self.jobs_of(None)
        )

    async def retire(self, job_id: str) -> bool:
        """Remove *job_id*, which another loop of its chat replaced, with a ``replaced`` stop
        record. A removal that fails (a busy store) leaves it marked, here and in its row
        when that write lands: it wakes nothing, even after a restart, and each of its fires
        tries the removal again. Whether it went."""
        if self.job(job_id) is None:
            return False
        self._replaced.add(job_id)
        try:
            await self._update(job_id, lambda now: None if now.replaced else {"replaced": True})
        except OSError:
            logger.warning("loop jobs: %s is replaced only until a restart", job_id)
        try:
            return await self.cancel(job_id, reason="replaced")
        except Exception:  # noqa: BLE001 - it stays marked; its next fire tries again
            logger.warning("loop jobs: replaced %s stays until its removal lands", job_id)
            return False

    async def cancel(self, job_id: str, *, reason: str = "", detail: str = "") -> bool:
        """Remove the loop job *job_id* and its rows, as ``monitor_stop`` removes a loop. A
        running one removed with a *reason* writes the stop line and record, as the old
        engine's removal does. Done to its end when its caller is cancelled, so a removed
        job always has its record and its rows go with it."""
        return await asyncio.shield(asyncio.ensure_future(self._cancel(job_id, reason, detail)))

    async def _cancel(self, job_id: str, reason: str, detail: str) -> bool:
        cron = self._wakes.cron
        job = self.job(job_id)
        if job is None or cron is None:
            return False
        gone = await cron.remove_job_async(job_id, actor="agent", source="loop stop")
        if gone:
            if reason and job.enabled:
                await self._record_stop(job, self.row(job_id), reason, detail)
            # Told while its row and count are still here, so a watcher can say what went.
            self._tell(job, "removed")
            rows = self._wakes.idle
            if rows is not None and rows.forget(job_id):
                await self._wakes._save_idle()
            await self.forget([job_id])
        return gone

    async def run_now(self, job_id: str) -> bool:
        """Wake now, past the quiet release, the memory hold and an approval hold. False when
        a run in flight cannot be taken over.

        shortcut: the mark lives in this process; keep it in the row if it must outlive a
        restart."""
        cron = self._wakes.cron
        if self.job(job_id) is None or cron is None:
            return False
        waiting = self._memory_waits.get(job_id)
        if waiting is None and not cron.trigger_run(job_id):
            return False
        # Marked once the claim is taken, before the run can start.
        self._run_now.add(job_id)
        if waiting is not None:
            waiting.set()
        await self.release(job_id, wake=False)
        return True

    async def hold(self, job_id: str) -> None:
        """An approval its turn asked for went unanswered: its next wake waits, and the
        time it waits is handed back to its budget. Raises ``OSError`` when the hold could
        not be written."""
        from kiro_crew import platform_compat

        job = self.job(job_id)
        if job is None or not job.enabled:
            return  # A stopped loop has no next wake to hold.
        began = platform_compat.awake_now()
        if await self._update(
            job_id, lambda row: None if row.held else {"held": True, "held_since": _now()}
        ):
            self._held_awake[job_id] = began
            self._tell(self.job(job_id), "held")

    async def release(self, job_id: str, *, wake: bool = True) -> bool:
        """A person answered: the held loop wakes again, at once when a wake came due during
        the hold (*wake*; ``owed`` is in the row, so it outlives a restart). Raises
        ``OSError`` when the release could not be written. Done to its end even when its
        caller is cancelled, so a wake it owes is never cleared and left unstarted. Whether
        a hold ended, as its write decided it."""
        if self.job(job_id) is None:
            return False
        return await asyncio.shield(asyncio.ensure_future(self._release(job_id, wake)))

    async def _release(self, job_id: str, wake: bool) -> bool:
        def decide(rows: Rows, _times: Rows) -> bool | None:
            row = row_of(rows.get(job_id), job_id)
            if not row.held:
                return None
            held_secs = row.held_secs + self.held_for(job_id, row)
            rows[job_id] = asdict(
                replace(row, held=False, held_since=0.0, owed=False, held_secs=held_secs)
            )
            return row.owed

        owed = await self._transact(decide)
        if owed is None:
            return False
        self._held_awake.pop(job_id, None)
        if wake and owed:
            self._wakes._keep(asyncio.ensure_future(self._wake_owed(job_id)))
        self._tell(self.job(job_id), "updated")
        return True

    async def edit(
        self,
        job_id: str,
        *,
        message: str | None = None,
        idle_secs: int | None = None,
        banner: str | None = None,
        max_cycles: int | None = None,
        max_runtime_secs: int | None = None,
        expect_token: str | None = None,
    ) -> bool:
        """Change a loop's text, quiet time, banner or caps, as the old engine's update. The
        whole change is checked before anything is written, so a refused one changes
        nothing, and the edits of one job run one at a time. *expect_token* is the
        :meth:`goal_token` the editor read: another token there is the old engine's stale
        baseline. A new text or quiet time is signed again with the right its grant gives
        now and never more, and is written before the row's fields, so a fire never reads
        a cap the job refused. False when *job_id* is no loop job. Raises ``ValueError`` for
        a bad value, ``OSError`` when it could not be written."""
        from kiro_crew.monitoring.limits import validate_runtime_secs
        from kiro_crew.security import redact_credentials, redact_exfiltration_urls

        if idle_secs is not None and not idle.SOONEST_SECS <= idle_secs <= idle.LATEST_SECS:
            raise ValueError(f"idle_secs must be {idle.SOONEST_SECS} to {idle.LATEST_SECS}")
        if max_cycles is not None and not 0 <= max_cycles <= MAX_CYCLES_LIMIT:
            raise ValueError(f"max_cycles must be 0 to {MAX_CYCLES_LIMIT}")
        if max_runtime_secs is not None:
            validate_runtime_secs(max_runtime_secs, allow_unbounded=True)
        # An omitted text is None to the end, so the write keeps whatever text the job has
        # then, and an omitted quiet time likewise.
        safe = None
        if message is not None:
            safe = redact_credentials(redact_exfiltration_urls(message)[0])[0]
        async with self._edits.setdefault(job_id, asyncio.Lock()):
            job, cron = self.job(job_id), self._wakes.cron
            chat = chat_of(job.target_session_key) if job is not None else None
            if job is None or cron is None or chat is None:
                return False
            if expect_token is not None and (
                not expect_token or expect_token != self.goal_token(job)
            ):
                raise _model().AutoNudgeStaleBaseline(self.row(job_id).loop_id)
            moved = idle_secs is not None and int(idle_secs) != job.schedule.every_secs
            # shortcut: the cron store's own update keeps its 60 s floor, so a quiet time is
            # edited down to 60 s at the least (a text-only edit keeps any quiet time); give
            # the store a 15 s path if C3's popover edits need less.
            if moved and int(idle_secs or 0) < 60:
                raise ValueError("a loop's quiet time can be edited down to 60 seconds")
            retext = safe is not None and safe != job.message
            if safe is not None and retext:
                await asyncio.to_thread(_check_size, chat, job.id, safe)
            fields: dict[str, Any] = {
                name: value
                for name, value in (
                    ("banner", banner),
                    ("max_cycles", max_cycles),
                    ("max_runtime_secs", max_runtime_secs),
                )
                if value is not None
            }
            old_text, old_every = job.message, int(job.schedule.every_secs or 0)
            if retext or moved:
                await self._resign(
                    cron, chat, job_id, safe if retext else None, idle_secs if moved else None
                )
            try:
                await self._update(
                    job_id,
                    lambda row: (
                        {
                            **fields,
                            "goal_token": secrets.token_hex(8),
                            "generation": row.generation + 1,
                            "stale_event": self._pending_of(job_id) or row.stale_event,
                        }
                        if retext
                        else (fields or None)
                    ),
                )
            except BaseException:
                if retext or moved:
                    # The job's part of a change the row refused is taken back.
                    await self._resign(
                        cron,
                        chat,
                        job_id,
                        old_text if retext else None,
                        old_every if moved else None,
                    )
                raise
        self._tell(self.job(job_id), "updated")
        return True

    async def _resign(
        self, cron: Any, chat: Conversation, job_id: str, safe: str | None, every: int | None
    ) -> None:
        """Write *job_id*'s new text and quiet time (each None: kept as the job has it under
        the lock), signed again in the same write with the right its grant gives now."""
        from kiro_crew.scheduling import chat_wakes

        async with self._wakes._lock:
            now = self.job(job_id)
            if now is None:
                return
            said = [now.message, chat_wakes.time_rule(now)]
            follows = await asyncio.to_thread(
                chat_wakes.wake_rights.grant_follows, now.header, chat.inbox, now.name, said
            )
            schedule = now.schedule if every is None else replace(now.schedule, every_secs=every)
            text = now.message if safe is None else safe
            header = await asyncio.to_thread(
                chat_wakes.wake_rights.sign_grant,
                chat.inbox,
                now.name,
                [text, chat_wakes.time_rule(replace(now, message=text, schedule=schedule))],
                follows=follows,
            )
            edits: dict[str, Any] = {"header": header}
            if safe is not None:
                edits["message"] = safe
            if every is not None:
                edits["every_secs"] = every
            await cron.update_job_async(job_id, **edits)

    async def _wake_owed(self, job_id: str) -> None:
        """Start the wake a released hold owes, once the fire that skipped it lets its claim
        go."""
        cron = self._wakes.cron
        for _ in range(_WAKE_TRIES):
            if cron is None or self.job(job_id) is None or cron.trigger_run(job_id):
                return
            await asyncio.sleep(1)

    async def start_failed(self, job_id: str) -> None:
        """A cycle of it got no model session."""
        if self.job(job_id) is not None:
            await self._update(job_id, lambda row: {"start_failures": row.start_failures + 1})

    async def turn_failed(self, job_id: str, *, spent_limit: bool = False) -> None:
        """A cycle of it ended ``error`` or ``timeout`` after its start. A cycle sent before
        the text's last edit is not charged to the new text, as the old engine fences a
        failure by its loop's generation. *spent_limit*: the fault was a spent usage limit,
        which every cycle meets until it resets, so the whole streak is charged."""
        if self.job(job_id) is None:
            return
        sent = self._delivered_gen.get(job_id)
        streak = int(_model()._CONSECUTIVE_FAILURE_STANDDOWN_AFTER)

        def charge(row: LoopRow) -> dict[str, Any] | None:
            if sent is not None and sent != row.generation:
                return None
            return {"failures": max(row.failures + 1, streak if spent_limit else 0)}

        await self._update(job_id, charge)

    async def turn_landed(self, job_id: str) -> None:
        """A turn landed in its chat: both failure streaks start again."""
        if self.job(job_id) is None:
            return
        self._deferred.pop(job_id, None)
        await self._update(
            job_id,
            lambda row: (
                {"start_failures": 0, "failures": 0} if row.start_failures or row.failures else None
            ),
        )

    # ── The fire ──

    def running_now(self, job_id: str) -> bool:
        """Whether the fire of *job_id* under way is a Run now."""
        return job_id in self._run_now

    async def before_fire(self, job: CronJob, chat: Conversation, stop_at: float) -> bool:
        """Whether *job*'s fire may send now. False skips this run, or ended the loop.
        *stop_at* (monotonic) is when the run's time is up."""
        go = await self._may_fire(job, chat, stop_at)
        if not go:
            self._run_now.discard(job.id)
        return go

    def sent(self, job_id: str, event_id: str) -> None:
        """The fire of *job_id* sends *event_id*: a Run now's skips the quiet release, and the
        text generation it carries is kept for :meth:`at_delivery`. A fire that sends a
        pending event again keeps its first generation: the inbox keeps the first text an id
        was sent with."""
        self._sent_gen.setdefault(event_id, self.row(job_id).generation)
        if job_id in self._run_now:
            self._run_now.discard(job_id)
            self._released.add(event_id)

    async def _may_fire(self, job: CronJob, chat: Conversation, stop_at: float) -> bool:
        from kiro_crew.autonudge import enabled
        from kiro_crew.scheduling.chat_wakes import wake_rights

        if self.retiring(job.id):
            await self.retire(job.id)
            return False
        if not enabled():
            return False  # ``KIROCREW_AUTONUDGE=0`` holds every loop.
        if not await asyncio.to_thread(wake_rights.key_readable):
            # Unsigned, its wake would name no loop and count no cycle: it waits.
            logger.info("loop jobs: %s waits for the signing key", job.id)
            return False
        row = self.row(job.id)
        reason = await self._end_reason(job, chat, row)
        if reason:
            await self.stop(job.id, reason)
            return False
        manual = job.id in self._run_now

        def owe(rows: Rows, _times: Rows) -> bool:
            """Decided with a release under the one writer: a hold this fire skips is owed,
            and a release that came first lets the fire go."""
            now = row_of(rows.get(job.id), job.id)
            if now.held and not manual:
                rows[job.id] = asdict(replace(now, owed=True))
            return now.held and not manual

        try:
            held = await self._transact(owe)
        except OSError:
            logger.warning("loop jobs: %s owes a wake that is not saved", job.id)
            held = row.held and not manual
        if held:
            return False
        state = self._wakes._orch.dashboard_state
        slot = state.get_slot(chat.tab) if state is not None else None
        if slot is not None and not admits(slot, {"self_armed": row.self_armed}):
            # A crew or member chat takes only a loop it armed; nothing is sent.
            await audit_refused(chat.tab, slot, row.loop_id, row.self_armed)
            return False
        after = int(_model()._START_FAILURE_BACKOFF_AFTER)
        if (
            row.start_failures >= after
            and not manual
            and self._deferred.get(job.id) != row.start_failures
        ):
            # Once per streak value, then fire: the streak grows only on a fire.
            self._deferred[job.id] = row.start_failures
            delay = idle.backoff(
                row.start_failures - after, job.schedule.every_secs or idle.SOONEST_SECS
            )
            if time.monotonic() + delay >= stop_at:
                return False
            await asyncio.sleep(delay)
        if not manual and not await self._memory_admits(job.id, stop_at):
            return False
        if job.id not in self._fired:
            self._fired.add(job.id)
            pacer = self._boot_pacer()
            pacer.queue([job.id])
            try:
                await asyncio.wait_for(pacer.wait_turn(job.id), max(stop_at - time.monotonic(), 0))
            except asyncio.TimeoutError:
                return False
        # Stopped, removed or replaced while it waited.
        live = self.job(job.id)
        return live is not None and live.enabled and not self.retiring(job.id)

    async def _end_reason(self, job: CronJob, chat: Conversation, row: LoopRow) -> str:
        """Why the loop ends now: its stop file, its own structural error, its caps."""
        if row.stop_file:
            found: bool = await asyncio.to_thread(_exists, row.stop_file)
            if found:
                return str(_model().STOP_SENTINEL_REASON)
        state = self._wakes._orch.dashboard_state
        slot = state.get_slot(chat.tab) if state is not None else None
        if (
            slot is not None
            and getattr(slot, "_last_turn_structural_terminal", False) is True
            and getattr(slot, "_last_turn_structural_terminal_loop_id", "") == row.loop_id
        ):
            return str(_model().STRUCTURAL_TERMINAL_REASON)
        return self.stop_reason(job.id)

    async def at_delivery(self, chat: Conversation, job_id: str) -> bool:
        """Whether a waiting wake of *job_id* may still start its turn: the ends of
        :meth:`_end_reason` are read again, as the chat may have been busy since the fire.
        One that ended the loop stops it. A hold keeps the wake waiting (:meth:`waits`)."""
        job = self.job(job_id)
        if job is None or not job.enabled or self.retiring(job_id):
            return False
        row = self.row(job_id)
        reason = await self._end_reason(job, chat, row)
        if reason:
            await self.stop(job_id, reason)
            return False
        event = self._taking.pop(job_id, None)
        # Kept until the event is settled (:meth:`settled`): a chat that does not take it
        # now (busy, closed) is offered it again, and that try reads the same generation.
        sent = self._sent_gen.get(event) if event is not None else None
        stale = sent is not None and sent != row.generation
        if event is not None and (stale or event == row.stale_event):
            # Sent with a text since edited: dropped, counting no wake; a wake with the new
            # text is sent once its end clears the job's pending event (:meth:`superseded`).
            self._stale.add(event)
            return False
        self._delivered_gen[job_id] = row.generation
        try:
            await self._update(job_id, lambda _row: {"fired_at": _now()})
        except OSError:
            logger.warning("loop jobs: the fire time of %s is not saved", job_id)
        return True

    async def _memory_admits(self, job_id: str, stop_at: float) -> bool:
        """Whether the host's memory lets a turn start, waiting while it is critical and the
        run's time lasts (NU-A21). A Run now during the wait ends it."""
        from kiro_crew.autonudge_service import memory_hold

        wake = self._memory_waits.setdefault(job_id, asyncio.Event())
        try:
            while True:
                admitted, reason = await memory_hold.read_admission()
                if admitted or job_id in self._run_now:
                    return True
                wait = memory_hold.CRITICAL_HOLD_RECHECK_SECS
                if time.monotonic() + wait >= stop_at:
                    logger.info("loop jobs: a wake waits for memory (%s)", reason)
                    return False
                try:
                    await asyncio.wait_for(wake.wait(), wait)
                except asyncio.TimeoutError:
                    pass
        finally:
            self._memory_waits.pop(job_id, None)

    def _boot_pacer(self) -> BootPacer:
        from kiro_crew.autonudge_service.boot_pacer import BootPacer

        if self._pacer is None:
            self._pacer = BootPacer()
        return self._pacer

    async def after_turn(self, job_id: str) -> None:
        """A wake's turn ended. A spent cap stops it :data:`CAP_GRACE_SECS` later; every fire
        and delivery reads the cap meanwhile, so no further cycle runs."""
        from kiro_crew.metrics.monitor_loops import OUTCOME_DELIVERED, record_tick

        record_tick(SimpleNamespace(monitor=None), OUTCOME_DELIVERED)
        self._tell(self.job(job_id), "fired")
        reason = self.stop_reason(job_id)
        if not reason:
            return
        if reason != _model().CYCLE_CAP_REASON:
            await self.stop(job_id, reason)
            return

        async def at_grace() -> None:
            await asyncio.sleep(CAP_GRACE_SECS)
            if self.stop_reason(job_id) == reason:
                await self.stop(job_id, reason)

        self._wakes._keep(asyncio.create_task(at_grace(), name=f"loop-cap-{job_id}"))

    async def _record_stop(self, job: CronJob, row: LoopRow, reason: str, detail: str) -> None:
        from kiro_crew import autonudge_stop_log as stop_log
        from kiro_crew.config.paths import data_home
        from kiro_crew.metrics.monitor_loops import record_loop_stopped

        chat = chat_of(job.target_session_key)
        record = {
            "ts": round(_now(), 3),
            "loop_id": stop_log.safe_text(row.loop_id),
            "slot_key": stop_log.safe_text(chat.tab if chat is not None else ""),
            "kind": "loop",
            "target": "",
            "cycle_count": self.wakes(job.id),
            "max_cycles": row.max_cycles,
            "max_runtime_secs": row.max_runtime_secs,
            "ran_secs": int(self.elapsed(job.id, self._start(job, row))),
            "reason": stop_log.safe_text(reason),
            "detail": stop_log.safe_text(detail, stop_log.DETAIL_MAX_CHARS),
        }
        stop_log.log_record(record)
        await asyncio.to_thread(stop_log.append_record, data_home(), record)
        record_loop_stopped(record)


def admits(slot: Any, wake: dict[str, Any]) -> bool:
    """Whether the tab *slot* takes a loop's *wake*: a crew or member chat only from a loop
    its own turn armed, as the old engine's ``_dashboard_mode_admits``. The row is sealed, so
    its ``self_armed`` is the one proof needed."""
    if str(getattr(slot, "mode", "")) not in _SELF_ARM_MODES:
        return True
    return wake.get("self_armed") is True


async def audit_refused(slot_key: str, slot: Any, loop_id: str, self_armed: object) -> None:
    """SEL-record that a crew or member chat refused a loop's wake it did not arm, as the
    old engine's fire records it (``monitor_fire`` denied). The refusal stands whether or
    not the write lands."""
    from kiro_crew.sel import sel

    mode = str(getattr(slot, "mode", ""))
    try:
        await asyncio.to_thread(
            lambda: sel().log_tool_invocation(
                session_key=slot_key,
                source="autonudge",
                tool_name="monitor_fire",
                outcome="denied",
                error=f"{mode}-mode session refuses a wake it did not arm itself",
                metadata={"loop_id": loop_id, "self_armed_bit": self_armed is True},
            )
        )
    except Exception:  # noqa: BLE001 - auditing must never break the fire path
        logger.warning("loop jobs: the refusal audit of %s failed", loop_id, exc_info=True)


def _merged(live: Rows, before: Rows, edited: Rows) -> Rows:
    """The quiet-time counts *live* with the rows a transaction *edited* from *before*. A
    row removed meanwhile stays removed; a row whose turn ended meanwhile keeps that end,
    and that wake on top of the edited count."""
    out = dict(live)
    for job, row in edited.items():
        now, was = live.get(job), before.get(job)
        if was is not None and now is None:
            continue
        if was is not None and now is not None and now != was:
            ran = int(now.get("wakes", 0)) - int(was.get("wakes", 0))
            row = {**row, "end": now.get("end", 0.0), "wakes": int(row.get("wakes", 0)) + ran}
        out[job] = row
    return out


def _carried_times(carried: tuple[int, float, float], every: int) -> dict[str, Any]:
    """The quiet-time counts of an old loop's ``(cycle count, next due, created)``: its
    count, and the turn end its next due is a quiet time after (none when it has none)."""
    wakes, due, _created = carried
    return {"end": max(float(due) - every, 0.0) if due else 0.0, "wakes": max(int(wakes), 0)}


def _write_counts(counts: idle.IdleRows, rows: Rows) -> None:
    """Write *rows* to the quiet-time counts' file, as ``IdleRows.save`` writes it.
    Blocking."""
    from kiro_crew.atomic_write import atomic_write

    atomic_write(counts._path, json.dumps(rows, sort_keys=True), restrict_to_owner=True)


def _check_size(chat: Conversation, job_id: str, text: str) -> None:
    """Refuse a loop whose wake the inbox could never take: its largest event, signed, over
    the store's event limit, whether or not the signing key is readable now. Raises
    ``ValueError``."""
    from kiro_crew.portable_events.api import EVENT_MAX_BYTES
    from kiro_crew.scheduling.chat_wakes import wake_rights

    widest = f"{idle.ID_PREFIX}{job_id}_{10**12}"
    event = wake_rights.wake_event(chat.inbox, widest, 1e12, text, follows=True)
    # A SHA-256 signature in hex, as ``wake_rights._mac`` writes it.
    event["data"].setdefault("mac", "0" * 64)
    # As the store measures it (``portable_events.store``).
    raw = json.dumps(event, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if len(raw.encode()) > EVENT_MAX_BYTES:
        raise ValueError(f"the loop's text is too long for its inbox ({EVENT_MAX_BYTES} bytes)")


def _exists(path: str) -> bool:
    """Blocking."""
    try:
        return os.path.exists(path)
    except (OSError, ValueError):
        return False
