"""Why the loop watchdog held or ended the gateway, kept and told once.

The crash dump holds thread stacks and no reason. So every exit the watchdog's
daemon thread makes, and every tree it has the memory guard stop while it holds a
silent loop through a host memory stall, appends one JSON line to
``<data home>/diag/watchdog-reasons.jsonl`` first (:func:`append`): when, why
(``wedge``, ``memory_stall_nothing_left``, ``memory_stall_outer_bound`` or, for a
hold, ``memory_stall_stopping``), the budget, how long the loop was silent and how
much of that the process was paused, the PSI and free-memory reading, what the guard
stopped, what refused to die and what was left, the heaviest trees and their chats
and items, and the live thread count. The loop thread's stack is not here: the
crash dump already carries it (``LoopStallWatchdog._write_loop_stack``).

:func:`deliver` claims the file whole (one rename, so two gateways or two calls
never tell the same line twice), logs each record, and tells each chat that owned a
named tree through the memory guard's own seam, ``SessionManager.on_memory_guard_stop``:
one notice in the chat and, for a bound worker's own tree, one ``question`` report on
the item it was bound to then (``memory_guard_report``). A wedge with no memory stall
is logged only: no chat's tree is its cause. It runs at boot (the record of the
exit that ended the previous gateway) and after a held silence the loop recovered
from (:meth:`LoopStallWatchdog.take_reasons_pending`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import append_line, rename_with_retry

logger = logging.getLogger("kiro_crew.dashboard.loop_watchdog")

REASONS_FILE_NAME = "watchdog-reasons.jsonl"
#: The sandbox-masked diagnostics directory under the data home.
DIAG_DIR_NAME = "diag"
#: One line at most this long: the loop stack goes first, then a record is split into parts.
MAX_LINE_BYTES = 16 * 1024
#: Past this the file takes no more lines until it is claimed.
#: shortcut: a fixed cap; rotate if a host ever fills it between two boots.
MAX_FILE_BYTES = 1024 * 1024

WHY_WEDGE = "wedge"
WHY_NOTHING_LEFT = "memory_stall_nothing_left"
WHY_OUTER_BOUND = "memory_stall_outer_bound"
WHY_STOPPING = "memory_stall_stopping"


def reasons_path() -> Path:
    from kiro_crew.config.paths import config_dir
    from kiro_crew.owner_only_files import mkdirs_owner_only

    # In ``diag/``, which every sandbox mode masks (``sandbox_leaves``): the gateway
    # writes this file unsandboxed, so an agent must not be able to plant a link here.
    diag = config_dir() / DIAG_DIR_NAME
    mkdirs_owner_only(diag)
    return diag / REASONS_FILE_NAME


#: Serializes :func:`append`'s open-to-close with :func:`claim`'s rename, which run on
#: the watchdog's thread and an executor thread of the same gateway.
_SPOOL_LOCK = threading.Lock()

#: ``O_NOFOLLOW`` where the platform has it: a link in the file's place is refused.
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


_TREE_FIELDS = ("stopped", "failed", "left", "heaviest")


def _dump(record: dict[str, Any]) -> bytes:
    return json.dumps(record, separators=(",", ":"), default=str).encode() + b"\n"


def _lines(record: dict[str, Any]) -> list[bytes]:
    """*record* as lines of at most :data:`MAX_LINE_BYTES`, losing no tree.

    Trees are never dropped: a record too long for one line is
    split into parts that share its ``write`` id, each part carrying some of the
    trees, and :func:`merge_silences` puts the parts back together, so every chat
    that owned a tree is still told.
    """
    line = _dump(record)
    if len(line) <= MAX_LINE_BYTES:
        return [line]
    base = {**record, **{name: [] for name in _TREE_FIELDS}}
    out: list[bytes] = []
    part: dict[str, Any] = {**base, **{name: [] for name in _TREE_FIELDS}}
    for name in _TREE_FIELDS:
        for tree in record.get(name) or []:
            part[name].append(tree)
            if len(_dump(part)) > MAX_LINE_BYTES and sum(len(part[n]) for n in _TREE_FIELDS) > 1:
                part[name].pop()
                out.append(_dump(part))
                part = {**base, **{n: [] for n in _TREE_FIELDS}}
                part[name].append(tree)
    out.append(_dump(part))
    return out


def _owner_only(target: str, flags: int) -> int:
    """``append_line``'s opener: a new spool is born owner-only."""
    return os.open(target, flags, 0o600)


def append(record: dict[str, Any], path: Path) -> bool:
    """Append *record* as one line; whether it landed. Never raises. Any thread."""
    try:
        stamp = datetime.now(UTC)
        line = b"".join(
            _lines({"v": 1, "ts": stamp.isoformat(), "write": stamp.timestamp(), **record})
        )
        # Held from the size check to the close: a claim cannot rename the file
        # away while this write still holds it open.
        with _SPOOL_LOCK:
            try:
                if path.stat().st_size + len(line) > MAX_FILE_BYTES:
                    logger.warning("watchdog reason not kept: %s is full", path)
                    return False
            except FileNotFoundError:
                pass
            # O_NOFOLLOW, every byte or none, and a torn tail (a kill mid-write)
            # started on a fresh line: the repo's one append-a-record helper.
            append_line(path, line.decode().rstrip("\n"), opener=_owner_only)
        return True
    except Exception:
        logger.debug("watchdog reason could not be written", exc_info=True)
        return False


def claim(path: Path) -> list[dict[str, Any]]:
    """Take every record in *path* and remove it; ``[]`` when there is none. BLOCKING."""
    taken = path.with_name(f"{path.name}.claimed-{os.getpid()}-{time.monotonic_ns()}")
    try:
        # No append holds the file open once the rename is done (:data:`_SPOOL_LOCK`).
        with _SPOOL_LOCK:
            rename_with_retry(path, taken)
    except FileNotFoundError:
        return []
    out: list[dict[str, Any]] = []
    try:
        try:
            fd = os.open(taken, os.O_RDONLY | _NOFOLLOW)
        except OSError:
            return []  # a link in the file's place: nothing of ours to tell
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(MAX_FILE_BYTES + MAX_LINE_BYTES)
        for raw in data.splitlines():
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if isinstance(record, dict):
                out.append(record)
    finally:
        taken.unlink(missing_ok=True)
    return out


def _gb(mb: Any) -> str:
    return f"{(mb or 0) / 1024:.1f} GB"


def _reading(record: dict[str, Any]) -> str:
    parts = []
    if record.get("psi_full_avg10") is not None:
        parts.append(f"PSI full avg10 {record['psi_full_avg10']:.0f}")
    if record.get("free_gb") is not None:
        parts.append(f"~{record['free_gb']:.1f} GB free")
    return f" ({', '.join(parts)})" if parts else ""


def _trees_by_chat(record: dict[str, Any]) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    """``chat -> [(role, tree)]`` for every tree the record names; first role wins."""
    roles = [("stopped", "stopped"), ("failed", "failed"), ("left", "left")]
    if record.get("event") == "exit":
        roles.append(("heaviest", "running"))
    seen: set[str] = set()
    out: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for field_name, role in roles:
        for tree in record.get(field_name) or []:
            if not isinstance(tree, dict):
                continue
            key = tree.get("root") or json.dumps(
                [tree.get("label"), tree.get("rss_mb"), tree.get("owners")], default=str
            )
            if key in seen:
                continue
            seen.add(key)
            for chat in tree.get("owners") or []:
                if isinstance(chat, str) and chat:
                    out.setdefault(chat, []).append((role, tree))
    return out


_ROLE_WORDS = {
    "stopped": "Crew stopped",
    "failed": "Crew tried to stop, but could not end,",
    "left": "Still running:",
    "running": "Running then:",
}


def _whose(tree: dict[str, Any]) -> str:
    """Who started *tree*, as the guard's own notices say it: a tree several chats
    share names none of them (``session_memory_guard.shared_notice``)."""
    sharers = len(tree.get("owners") or [])
    if sharers > 1:
        return (
            f"which runs in the agent process this chat shares with {sharers - 1} other "
            "chat(s); Crew cannot tell which of them started it"
        )
    return "which this chat started"


def notice(record: dict[str, Any], trees: list[tuple[str, dict[str, Any]]]) -> str:
    """The one notice a chat gets about *record*, naming its own trees."""
    silent = float(record.get("silence_secs") or 0)
    if record.get("event") == "exit":
        head = (
            f"Crew restarted its gateway: the event loop stayed silent {silent:.0f}s while "
            f"host memory was stalling{_reading(record)}."
        )
    else:
        head = (
            f"Crew's gateway event loop was silent {silent:.0f}s while host memory was "
            f"stalling{_reading(record)}, so Crew stopped tool processes to let it recover."
        )
    lines = [
        f"{_ROLE_WORDS[role]} `{tree.get('label')}` ({_gb(tree.get('rss_mb'))}, "
        f"{tree.get('procs')} processes), {_whose(tree)}."
        for role, tree in trees
    ]
    return " ".join(
        [
            head,
            *lines,
            "The session keeps running. Run fewer heavy jobs at once, or cap their memory.",
        ]
    )


def summary(record: dict[str, Any], role: str, tree: dict[str, Any]) -> str:
    """The ``question`` report's summary on the worker's item."""
    verb = {
        "stopped": "stopped",
        "failed": "could not stop",
        "left": "left running",
        "running": "saw running",
    }[role]
    what = "restarted the gateway" if record.get("event") == "exit" else "held the gateway"
    return (
        f"loop watchdog: {what} through a host memory stall{_reading(record)}; {verb} "
        f"{tree.get('label')} ({_gb(tree.get('rss_mb'))}) of this worker; serialize or "
        "shrink the heavy step"
    )[:480]


def _log_line(record: dict[str, Any]) -> str:
    def names(field_name: str) -> str:
        return (
            ",".join(
                f"{t.get('label')}:{t.get('rss_mb')}MB:{'/'.join(t.get('owners') or [])}"
                for t in record.get(field_name) or []
                if isinstance(t, dict)
            )
            or "-"
        )

    return (
        f"loop watchdog reason: {record.get('event')} why={record.get('why')} "
        f"pid={record.get('pid')} at={record.get('ts')} budget={record.get('budget_secs')} "
        f"silence={record.get('silence_secs')} paused={record.get('paused_secs')}"
        f"{_reading(record)} guard={record.get('guard') or '-'} stopped={names('stopped')} "
        f"failed={names('failed')} left={names('left')} heaviest={names('heaviest')} "
        f"threads={record.get('threads')}"
    )


def merge_silences(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One record per silence: its last record, with every tree its records stopped
    or could not end, so each chat is told once per silence, not once per step."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for index, record in enumerate(records):
        groups.setdefault(str(record.get("silence") or f"#{index}"), []).append(record)
    merged: list[dict[str, Any]] = []
    for group in groups.values():
        last = next((r for r in reversed(group) if r.get("event") == "exit"), group[-1])
        # Every part of that last write: an oversized record was split into parts.
        parts = [r for r in group if r.get("write") == last.get("write")] or [last]
        out = dict(last)
        for field_name in ("left", "heaviest"):
            out[field_name] = [t for r in parts for t in (r.get(field_name) or [])]
        for field_name in ("stopped", "failed"):
            out[field_name] = [t for r in group for t in (r.get(field_name) or [])]
        merged.append(out)
    return merged


async def deliver(state: Any, path: Path | None = None) -> int:
    """Claim and tell every pending record; the number of chats told. Never raises."""
    try:
        target = path if path is not None else await asyncio.to_thread(reasons_path)
        records = await asyncio.to_thread(claim, target)
    except Exception:
        logger.warning("watchdog reasons could not be read", exc_info=True)
        return 0
    told = 0
    callback = getattr(getattr(state, "sessions", None), "on_memory_guard_stop", None)
    for record in records:
        logger.warning(_log_line(record))
    for record in merge_silences(records):
        if record.get("why") == WHY_WEDGE or callback is None:
            continue
        for chat, trees in _trees_by_chat(record).items():
            # The report goes on the item the chat was bound to when the tree was
            # seen; no item, or a shared tree, gets the notice only.
            reported = next(
                (
                    (role, tree)
                    for role, tree in trees
                    if tree.get("item") and len(tree.get("owners") or []) == 1
                ),
                None,
            )
            try:
                if reported is None:
                    callback(chat, notice(record, trees), None)
                else:
                    role, tree = reported
                    callback(chat, notice(record, trees), summary(record, role, tree), tree["item"])
                told += 1
            except Exception:
                logger.exception("watchdog reason could not be told to %s", chat)
    return told
