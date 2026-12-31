"""Tell the owning chat, and its conductor, when the kernel's OOM killer ends a tool.

The memory guard (``session_memory_guard``) stops a tree before the host runs out.
When it is too late and the kernel's out-of-memory killer ends a process instead,
the agent only sees its command die with SIGKILL. ``ResourcePressureNotifier`` reads
each kill from ``kernel_oom_log`` on its probe thread and hands it here, on the loop
(rfc-host-memory-guard.md §4.4, kernel kills):

a victim the kernel log names (``/dev/kmsg``) is matched by pid and ``comm`` to a
member of a tree a recent guard pass saw (``MemoryGuardState.seen``). With no readable
kernel log, a rise of the kernel's kill count names no victim, so it is logged and no
chat is told: a guess would tell a chat a false cause.

Each match gets one log line, one notice in the owning chat and, when that chat is a
bound worker on a runtime it does not share, one ``question`` report on its item
through ``on_memory_guard_stop``, as a guard stop does. A kill matching nothing is
logged once; nothing else is told, since no session can be named.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from kiro_crew.kernel_oom_log import OomKill
from kiro_crew.session_memory_guard import (
    MemoryGuardState,
    Seen,
    _gb,
    _safe_label,
    remember,
)

logger = logging.getLogger("kiro_crew.session_memory_guard")

_ADVICE = (
    "The session keeps running. Before running it again, cap its memory (for example "
    "`prlimit --as=<bytes> -- <command>`) or run fewer heavy jobs at once."
)


def request(manager: Any, kills: list[OomKill], unnamed: int) -> asyncio.Task[Any]:
    """Schedule :func:`note_kernel_oom` on the loop and keep the task alive until done."""
    state: MemoryGuardState = manager._memory_guard
    task = asyncio.get_running_loop().create_task(note_kernel_oom(manager, kills, unnamed))
    state.oom_tasks.add(task)
    task.add_done_callback(state.oom_tasks.discard)
    return task


async def note_kernel_oom(manager: Any, kills: list[OomKill], unnamed: int) -> None:
    """Match each kill to a seen tree member and tell its session. Never raises."""
    try:
        await _note(manager, kills, unnamed)
    except Exception:
        logger.exception("Memory guard: kernel OOM report failed")


async def _note(manager: Any, kills: list[OomKill], unnamed: int) -> None:
    state: MemoryGuardState = manager._memory_guard
    # A view past its TTL names nobody: drop those before matching.
    remember(state, [], time.monotonic())
    found: list[tuple[Seen, OomKill]] = []
    for kill in kills:
        item = state.seen.get(kill.pid)
        if item is not None and kill.comm[:15] in item.member.names:
            del state.seen[kill.pid]
            found.append((item, kill))
            continue
        logger.warning(
            "Memory guard: kernel OOM killer killed pid=%d cmd=%s anon_rss_mb=%d session=- "
            "(no Crew tool process the guard saw)",
            kill.pid,
            _safe_label(kill.comm.encode("ascii", errors="ignore")),
            kill.anon_rss_mb,
        )
    if unnamed:
        # The count names no victim, and guessing one would tell a chat a false cause.
        logger.warning(
            "Memory guard: kernel OOM killer killed %d process(es); the kernel log is not "
            "readable, so no chat can be told which",
            unnamed,
        )
    if not found:
        return
    callback = getattr(manager, "on_memory_guard_stop", None)
    for item, kill in found:
        label = _safe_label(kill.comm.encode("ascii", errors="ignore"))
        rss_mb = max(kill.anon_rss_mb, int(item.member.rss_mb))
        sharers = list(item.told)
        logger.warning(
            "Memory guard: kernel OOM killer killed pid=%d cmd=%s rss_mb=%d session=%s "
            "tenants=%d limit=%s",
            item.member.pid,
            label,
            rss_mb,
            sharers[0] if sharers else "-",
            len(sharers),
            "cgroup" if kill.memcg else "host",
        )
        if callback is None or not sharers:
            continue
        cause = "Crew's agent memory limit was reached" if kill.memcg else "Host memory ran out"
        head = (
            f"{cause}, and the kernel's out-of-memory killer ended "
            f"`{label}` ({_gb(rss_mb)}), which {{who}} started."
        )
        if len(sharers) > 1:
            text = (
                f"{head.format(who='a chat on this agent process')} {_ADVICE} It ran in the "
                f"agent process this chat shares with {len(sharers) - 1} other chat(s), and "
                "Crew cannot tell which of them started it, so each of them gets this notice."
            )
            for key in sharers:
                callback(key, text, None)
            continue
        notice = f"{head.format(who='this chat')} {_ADVICE}"
        if item.item is None:
            # Unbound when seen, or its binding unknown: no item can be named.
            callback(sharers[0], notice, None)
            continue
        summary = (
            f"kernel OOM killer: killed {label} ({_gb(rss_mb)}) this worker started"
            f"{' at a memory cgroup limit' if kill.memcg else ''}; the worker keeps running"
        )
        callback(sharers[0], notice, summary, item.item)
