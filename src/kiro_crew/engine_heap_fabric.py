"""How full a shared KAS engine's JavaScript heap is, for the fabric's placement.

Up to 64 chats share one node process and so one V8 heap. The host's memory can be
plentiful while that heap is full, and then every chat on the engine ends at once. The
lease table (:mod:`kiro_crew.runtime_ownership_leases_fabric`) therefore asks
:meth:`EngineHeap.admits` before it places a chat on an engine, and founds a sibling when
the estimate says no. The cap of leases is unchanged: this only stops earlier.

The estimate, measured on KAS 0.66.179 (1 to 64 chats an engine, nine kinds of history,
heap limits of 560 to 8,240 MiB)::

    BASE_MIB + sessions x (SESSION_MIB + TURN_MIB) + the history each still carries

It stopped every mix that ended an engine and it is on the careful side: 64 long text
chats fit an engine at its default limit, about 48 fit when each carries 100 screenshots.
The engine's heap flag is not raised: 64 text chats use a tenth of the default, and a
higher limit left up to 1.3 GiB more resident after a burst.

A history is the part of the engine's own ``messages.jsonl`` a compaction has not replaced
(:class:`_History`); the whole file can be ten times that. Every history is read off the loop
(:meth:`EngineHeap.measure`, awaited before a placement), so the placement itself reads
memory only. A placement waits for the history its own start loads; the look at the sessions
already open (:meth:`EngineHeap._look_at_all`) may take seconds on a busy gateway, so no
placement waits for one past its first :data:`_LOOK_WAIT_SECS`: the last readings serve.
Fabric-only: main's path never imports this module.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Iterable

from kiro_crew.cpu_lane import outliving_task

if TYPE_CHECKING:
    from kiro_crew.runtime_ownership_leases_fabric import _Entry

logger = logging.getLogger("kiro_crew.runtime_ownership")

_MIB: Final = 1024 * 1024
#: What an engine's heap holds before its first chat, with room for a collection to run in.
BASE_MIB: Final = 230.0
#: What an open session holds beside its history.
SESSION_MIB: Final = 2.4
#: The room one running turn takes. Every session counts it: all may send at once.
TURN_MIB: Final = 12.0

#: A history file up to this size counts whole, unread, at two heap bytes a byte.
_SMALL_FILE_BYTES: Final = _MIB
#: How long after one look at the sessions already on an engine the next one may begin.
_RESIDENT_REFRESH_SECS: Final = 5.0
#: How far into such a look a placement waits for it: a look on a quiet host ends sooner.
_LOOK_WAIT_SECS: Final = 0.5
#: How long a start that holds no lease yet keeps its session named.
_ARRIVING_SECS: Final = 600.0

#: V8's own rule for a 64-bit process with no heap flag: half the memory it may use, at
#: most 2 GiB, or 4 GiB from 15 GiB of memory on.
_LARGE_HOST_MIB: Final = 15 * 1024
_HEAP_CAP_MIB: Final = 2048.0
_LARGE_HEAP_CAP_MIB: Final = 4096.0

#: What a compaction appends: a row that voids every row before it; the summary follows.
_COMPACTED: Final = (b'"tombstone"', b'"summarization"')
_COMPACTED_ROW_BYTES: Final = 4096


def default_heap_mib(memory_mib: float) -> float:
    """The heap limit V8 gives a node process that may use *memory_mib*."""
    cap = _LARGE_HEAP_CAP_MIB if memory_mib >= _LARGE_HOST_MIB else _HEAP_CAP_MIB
    return min(cap, memory_mib / 2)


def _engine_memory_mib(pid: object) -> float:
    """The memory *pid* may use: the host's, or its own cgroup's line where that is lower,
    as node reads it. 0 when the host cannot be read. Blocking."""
    from kiro_crew import platform_compat
    from kiro_crew.sandbox import read_cgroup_int

    memory = float(platform_compat.host_total_mib() or 0)
    if memory <= 0 or not platform_compat.IS_LINUX or not isinstance(pid, int):
        return max(memory, 0.0)
    try:
        rows = Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").splitlines()
    except OSError:
        return memory
    own = next((row[len("0::") :] for row in rows if row.startswith("0::")), "")
    if own.startswith("/"):
        for leaf in ("memory.max", "memory.high"):
            line = read_cgroup_int(Path("/sys/fs/cgroup", own.lstrip("/"), leaf))
            if line:
                memory = min(memory, line / _MIB)
    return memory


def _heap_bytes(value: object) -> int:
    """What the strings of a parsed row take in V8: one byte a character, UTF-16 once a
    string holds one outside ASCII."""
    if isinstance(value, str):
        return len(value if value.isascii() else value.encode("utf-16-le", "surrogatepass"))
    if isinstance(value, dict):
        return sum(_heap_bytes(v) for v in value.values())
    if isinstance(value, list):
        return sum(_heap_bytes(v) for v in value)
    return 0


def _voids_what_came_before(row: bytes) -> bool:
    if len(row) > _COMPACTED_ROW_BYTES or not all(mark in row for mark in _COMPACTED):
        return False
    try:
        payload = json.loads(row).get("payload")
    except (ValueError, AttributeError, RecursionError):
        return False
    return (
        isinstance(payload, dict)
        and payload.get("type") == "tombstone"
        and payload.get("kind") == "summarization"
    )


@dataclass
class _History:
    """One session's record: how far it was read, and the heap bytes still carried."""

    path: Path
    read_to: int = 0
    live: int = 0
    size: int = 0

    def refresh(self) -> None:
        """Read what the engine appended since the last look. Blocking."""
        size = self.path.stat().st_size
        if size < self.read_to:  # rewritten shorter: read it again
            self.read_to = self.live = 0
        self.size = size
        if size <= _SMALL_FILE_BYTES:
            return
        with self.path.open("rb") as record:
            record.seek(self.read_to)
            for row in record:
                if not row.endswith(b"\n"):
                    break  # half written: the next look takes it whole
                self.read_to += len(row)
                if _voids_what_came_before(row):
                    self.live = 0
                    continue
                if row.isascii():
                    self.live += len(row)
                    continue
                try:
                    self.live += _heap_bytes(json.loads(row))
                except (ValueError, RecursionError):  # not JSON, or nested too deep to walk
                    self.live += 2 * len(row)

    @property
    def mib(self) -> float:
        return (2 * self.size if self.size <= _SMALL_FILE_BYTES else self.live) / _MIB


#: Session id -> its history; None for a session with no record on disk.
_Histories = dict[str, "_History | None"]


def _read_histories(known: dict[str, _History | None], reading: threading.Lock) -> _Histories:
    """Each session's history as it is now; None where it has none on disk. Blocking.

    The engine's store has one folder a workspace. They are listed once for all of *known*
    and never searched: a session writes its record at its first request, so hundreds may
    have none yet, and each entry listed gives up the interpreter lock."""
    from kiro_crew.config.paths import kiro_sessions_dir

    workspaces: list[str] | None = None
    found: _Histories = {}
    for session_id, history in known.items():
        try:
            if history is None and _is_session_id(session_id):
                if workspaces is None:
                    with os.scandir(kiro_sessions_dir().parent) as store:
                        workspaces = [folder.path for folder in store]
                records = (Path(at, session_id, "messages.jsonl") for at in workspaces)
                if path := next((record for record in records if record.is_file()), None):
                    history = _History(path)
            if history is not None:
                with reading:
                    history.refresh()
        except OSError:
            history = None  # gone with its session, or no store yet
        found[session_id] = history
    return found


def _is_session_id(session_id: str) -> bool:
    return session_id.startswith("sess_") and session_id[5:].replace("-", "").isalnum()


@dataclass
class EngineHeap:
    """The table's readings: each session's history and each engine's heap limit."""

    #: Session id -> its history; those of sessions no engine holds go at each full look.
    histories: dict[str, _History] = field(default_factory=dict)
    #: Session key -> the session id its start loads, and when that was last said.
    arriving: dict[str, tuple[str, float]] = field(default_factory=dict)
    #: Engine pid -> its heap limit in MiB (0: unknown, so it is never called full).
    limits: dict[int, float] = field(default_factory=dict)
    #: Every history together: what :meth:`admits` asks first.
    _all_mib: float = 0.0
    #: When the last look at every open session ended, or the one going on began.
    _looked_at: float = float("-inf")
    _look: asyncio.Future[_Histories] | None = None
    #: The engines last answered full, so each is logged once.
    _full: set[int] = field(default_factory=set)
    #: One reader of a record at a time, in the worker threads.
    _reading: threading.Lock = field(default_factory=threading.Lock)

    async def measure(
        self, entries: Iterable[_Entry], session_key: str = "", session_id: str = ""
    ) -> None:
        """Bring the readings up to date before a placement of *session_key*, whose start
        loads *session_id* (empty: a new session). A file that cannot be read counts as no
        history: an estimate never fails a start."""
        now = time.monotonic()
        if session_key and session_id:
            self.arriving[session_key] = (session_id, now)
        elif session_key:
            self.arriving.pop(session_key, None)
        shared = [e for e in entries if _is_kas(e.runtime)]
        pids = {pid for e in shared if (pid := _pid(e.runtime))}
        if self._look is None and now - self._looked_at >= _RESIDENT_REFRESH_SECS:
            self._look_at_all(shared, pids, now, session_id)
        look, waited_until = self._look, self._looked_at + _LOOK_WAIT_SECS
        for pid in pids - self.limits.keys():
            memory = await asyncio.to_thread(_engine_memory_mib, pid)
            self.limits[pid] = default_heap_mib(memory)
        if session_id:
            own = {session_id: self.histories.get(session_id)}
            self._take(await asyncio.to_thread(_read_histories, own, self._reading))
        if look is not None and (left := waited_until - time.monotonic()) > 0:
            await asyncio.wait({look}, timeout=left)

    def _look_at_all(self, shared: list[_Entry], pids: set[int], now: float, own: str) -> None:
        """Begin one look at every session on an engine or on its way to one, but *own*, which
        its start reads itself. It ends in :meth:`_looked` whether or not a placement still
        waits for it."""
        self._looked_at = now
        on = {key for e in shared for key in e.leases.values()}
        self.arriving = {  # with no KAS engine too: another harness's starts name theirs
            key: (sid, at)
            for key, (sid, at) in self.arriving.items()
            if key in on or now - at < _ARRIVING_SECS
        }
        wanted = {sid for e in shared for sid in _sessions_on(e.runtime)}
        wanted |= {sid for sid, _at in self.arriving.values()}
        self.histories = {s: h for s, h in self.histories.items() if s in wanted}
        self.limits = {p: v for p, v in self.limits.items() if p in pids}
        self._full &= pids
        if known := {sid: self.histories.get(sid) for sid in wanted if sid != own}:
            # Every placement's look, whichever start begins it.
            self._look = outliving_task(asyncio.to_thread(_read_histories, known, self._reading))
            self._look.add_done_callback(self._looked)

    def _looked(self, look: asyncio.Future[_Histories]) -> None:
        self._look, self._looked_at = None, time.monotonic()
        if look.cancelled():
            return
        if (error := look.exception()) is not None:
            logger.warning("the look at the open sessions' histories failed", exc_info=error)
            return
        self._take(look.result())

    def _take(self, found: _Histories) -> None:
        self.histories.update({sid: h for sid, h in found.items() if h is not None})
        for sid in [sid for sid, history in found.items() if history is None]:
            self.histories.pop(sid, None)
        self._all_mib = sum(h.mib for h in self.histories.values())

    def note_engine(self, runtime: Any) -> None:
        """Read a new engine's heap limit, before any start can join it. No wait, so nothing
        comes between its launch and its place in the table: a few lines of ``/proc``."""
        if _is_kas(runtime) and (pid := _pid(runtime)):
            with contextlib.suppress(OSError, ValueError):
                self.limits[pid] = default_heap_mib(_engine_memory_mib(pid))

    def _loads(self, session_key: str) -> str:
        return self.arriving.get(session_key, ("", 0.0))[0]

    def _carried(self, session_id: str) -> float:
        history = self.histories.get(session_id)
        return 0.0 if history is None else history.mib

    def estimate_mib(self, entry: _Entry) -> float:
        """What *entry*'s engine may need with every chat on it running.

        Counts the sessions the engine holds (sub-agents and one whose close went
        unanswered included) and the starts placed on it that have no session yet. One whose
        session just opened counts twice until its start ends: too much, never too little."""
        sessions = _sessions_on(entry.runtime)
        sessions |= {sid for key in entry.leases.values() if (sid := self._loads(key))}
        entry.starting(time.monotonic())  # drops the starts past their window
        new = sum(1 for lease in entry.minted_at if not self._loads(entry.leases[lease]))
        count = max(len(sessions) + new, len(entry.leases))
        carried = sum(self._carried(sid) for sid in sessions)
        return BASE_MIB + count * (SESSION_MIB + TURN_MIB) + carried

    def admits(self, entry: _Entry, session_key: str = "") -> bool:
        """Whether one more session, *session_key*'s, fits the heap of *entry*'s engine. An
        engine nobody is on takes any chat: a sibling would hold no more. Memory only."""
        pid = _pid(entry.runtime)
        limit = self.limits.get(pid, 0.0)
        if limit <= 0 or not entry.leases:
            return True
        most = len(_sessions_on(entry.runtime)) + len(entry.leases) + 1
        if BASE_MIB + most * (SESSION_MIB + TURN_MIB) + self._all_mib <= limit:
            return True  # with every history there is on it: nothing to add up
        used = self.estimate_mib(entry)
        needs = SESSION_MIB + TURN_MIB + self._carried(self._loads(session_key))
        if used + needs <= limit:
            self._full.discard(pid)
            return True
        if pid not in self._full:
            self._full.add(pid)
            logger.info(
                "runtime_ownership outcome=heap_full pid=%s leases=%d used_mib=%.0f "
                "needs_mib=%.0f limit_mib=%.0f",
                pid,
                len(entry.leases),
                used,
                needs,
                limit,
            )
        return False


def _is_kas(runtime: Any) -> bool:
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    return getattr(runtime, "acp_backend", None) == ACP_BACKEND_KAS


def _pid(runtime: Any) -> int:
    pid = getattr(runtime, "pid", None)
    return pid if isinstance(pid, int) else 0


def _sessions_on(runtime: Any) -> set[str]:
    """The ids of the sessions *runtime*'s engine holds."""
    return {
        *getattr(runtime, "_session_queues", ()),
        *getattr(runtime, "_unconfirmed_teardowns", ()),
    }


#: What a node process prints as its heap runs out: the line itself, and the native frame
#: under it. Every line is looked at as it comes, since the frames push the line itself out
#: of the few an engine's death keeps.
_HEAP_FULL_MARKS: Final = ("JavaScript heap out of memory", "V8::FatalProcessOutOfMemory")
#: The runtime attribute naming the process that said so.
_HEAP_FULL_PID: Final = "_heap_full_pid"


def note_stderr(runtime: Any, line: str) -> None:
    """Remember that *runtime*'s process ends because its heap is full, when *line* says so."""
    if any(mark in line for mark in _HEAP_FULL_MARKS):
        setattr(runtime, _HEAP_FULL_PID, _pid(runtime))


def heap_full_reason(runtime: Any, reason: str) -> str:
    """*reason*, an engine's exit, with the cause named when its heap was full. Crew's own
    words, so a session that records nothing of its engine's output has them too."""
    if not _pid(runtime) or getattr(runtime, _HEAP_FULL_PID, None) != _pid(runtime):
        return reason
    logger.warning("runtime_ownership outcome=engine_heap_full pid=%s", _pid(runtime))
    return f"{reason}: the engine's JavaScript heap was full"
