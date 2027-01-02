"""The KAS workflow router's chat of a run, reconnects and boot recovery.

Kiro Crew keeps no record of its runs: Kiro Agent has every run with its parent session,
and a run belongs to the chat whose session that parent is, or was. The router learns a
chat's session on its turns (``_parent_slot``); behind that, the session map's copy
(:mod:`kiro_crew.kas_workflows.chat_sessions`) answers for a chat that has had no turn since
the gateway started, and for a session the chat held before a rewind.

Each function here whose first parameter is ``self`` is a
:class:`~kiro_crew.kas_workflows.router.KasWorkflowRouter` method: the class binds it
by name (``recover_on_boot = _r_recovery.recover_on_boot``), so it reads and writes the
router's own state, and a patch of the method on the class or on an instance reaches
every caller. Nothing here redacts: ``reattach``, whose lines name runs and KAS's
errors, stays in ``router.py``, the module the security posture registry names as the
sink.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import weakref
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Collection

from kiro_crew.kas_workflows import router_reads as _r_reads
from kiro_crew.kas_workflows import wire
from kiro_crew.kas_workflows.chat_sessions import read_channel_chats
from kiro_crew.kas_workflows.router_base import (
    BOOT_RECOVERY_CONCURRENCY,
    BOOT_RECOVERY_MAX_CHATS,
    BOOT_RECOVERY_MAX_ROOTS,
    MARKER_TTL_SECS,
    MAX_PENDING_RECONNECTS,
    RECONNECT_INTERVAL_SECS,
    RECONNECT_MAX_TRIES,
    KasWorkflowError,
    _alive,
    session_binding,
)

if TYPE_CHECKING:
    from kiro_crew.kas_workflows.router import KasWorkflowRouter

#: The router's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.kas_workflows.router")


async def _ensure_chat_sessions(self: KasWorkflowRouter) -> None:
    """Copy the session map's chats once, off the loop; a failed read is tried again later.

    Once is enough: a chat that starts or changes its session after the copy does
    so on a turn, which names the session to the router first (``note_chat_session``).
    """
    if self._chat_sessions_read:
        return
    async with self._chat_sessions_lock:
        if self._chat_sessions_read or self._read_chat_sessions is None:
            return
        try:
            self._chat_sessions = await asyncio.to_thread(self._read_chat_sessions)
        except Exception:  # noqa: BLE001 -- a chat with no turn yet is found later
            logger.warning("session map unreadable; runs find their chats on their turns")
            return
        self._chat_sessions_read = True
        self.revision += 1


def _chat_of_session(self: KasWorkflowRouter, session_id: str) -> str | None:
    """The chat whose Kiro Agent session *session_id* is, or was, or None."""
    if not session_id:
        return None
    return self._parent_slot.get(session_id) or self._chat_sessions.chat_of(session_id)


def _chat_session_ids(self: KasWorkflowRouter, slot_key: str) -> list[str]:
    """*slot_key*'s Kiro Agent session ids, the current one first, then the earlier ones."""
    held = self._slot_binding.get(slot_key)
    ids = [held[1]] if held else []
    ids.extend(reversed([sid for sid, slot in self._parent_slot.items() if slot == slot_key]))
    ids.extend(self._chat_sessions.sessions_of(slot_key))
    return list(dict.fromkeys(ids))


def _undriven_live(self: KasWorkflowRouter, slot_key: str | None = None) -> list[str]:
    """Unfinished runs of this gateway's chats that no live process here drives."""
    out = []
    for wid in self.mirror:
        if self.mirror.status(wid) in wire.TERMINAL_RUN_STATUSES:
            continue
        chat = self.slot_of(wid)
        if chat is None or (slot_key is not None and chat != slot_key):
            continue
        if _alive(self._run_runtime.get(wid)) is None:
            out.append(wid)
    return out


def prepare_reconnect(self: KasWorkflowRouter, slot_key: str) -> str:
    """A single-use reconnect message for *slot_key*'s next turn."""
    now = self._clock()
    for token in [t for t, (_s, at) in self._reconnects.items() if at < now - MARKER_TTL_SECS]:
        self._reconnects.pop(token, None)
    while len(self._reconnects) >= MAX_PENDING_RECONNECTS:
        self._reconnects.pop(next(iter(self._reconnects)))
    token = secrets.token_hex(16)
    self._reconnects[token] = (slot_key, now)
    return f"Reconnect workflow runs (reconnect {token})"


def _take_reconnect(self: KasWorkflowRouter, slot_key: str, token: str) -> bool:
    held = self._reconnects.get(token)
    if held is None or held[0] != slot_key:
        return False
    self._reconnects.pop(token, None)
    return True


def spend_reconnect(self: KasWorkflowRouter, slot_key: str, message: str) -> None:
    """Spend the token of *slot_key*'s reconnect *message*, reattaching nothing.

    For a reconnect message whose turn runs while ``agent.kas_workflows`` is off:
    the routes refuse a reconnect then, so the message only uses up its token.
    """
    token = self.reconnect_token(message)
    if token is not None:
        self._take_reconnect(slot_key, token)


async def _reask_plans(
    self: KasWorkflowRouter, runtime: Any, workflow_id: str, sessions: list[str], cwd: str
) -> bool:
    """Load each step session holding a kept plan approval, in *cwd*, so KAS asks it again.

    The step's runtime is recorded first: the re-asked request arrives right
    after the load answers and must reach this router, not the runtime's
    auto-reject. The load replays the step's whole history, so the kept
    transcript starts over before it and is complete once it answers, under the
    same one-load-per-step guard as a step chat read. True when at least one
    load was accepted.
    """
    if not cwd:
        return False
    ref = weakref.ref(runtime)
    asked = False
    for session_id in sessions:
        self._route_step(session_id, ref)

        async def _load(session_id: str = session_id) -> None:
            step = self.mirror.run_for_step_session(session_id)
            if step is not None:
                self._step_transcripts.open(session_id, step, complete=False)
            answer = await self._call(
                runtime,
                wire.METHOD_SESSION_LOAD,
                {"sessionId": session_id, "cwd": cwd, "mcpServers": []},
            )
            self._step_transcripts.note_models(session_id, answer.get("configOptions"))
            self._step_transcripts.finish_replay(session_id, replayed=True)

        try:
            await _r_reads._load_once(self, workflow_id, session_id, _load)
        except KasWorkflowError:
            logger.info("plan approval step session did not load for %s", workflow_id)
            continue
        asked = True
    return asked


def schedule_reattach(self: KasWorkflowRouter, slot_key: str, provider: Any) -> None:
    """On an ordinary chat turn, re-attach that chat's undriven runs in the background."""
    if not self._undriven_live(slot_key):
        return
    binding = session_binding(provider)
    if binding is None:
        return
    runtime, session_id = binding

    async def _go() -> None:
        try:
            await self.reattach(slot_key, runtime, session_id)
        except Exception:  # noqa: BLE001 -- best effort; the dashboard retries
            logger.info("background workflow reattach failed for %s", slot_key)

    self._spawn(_go())


def slots_driven_by(self: KasWorkflowRouter, runtime: Any) -> frozenset[str]:
    """The chats of the unfinished runs routed to *runtime*, alive or not.

    Read when *runtime* dies, while the router still holds its routes, so the
    answer names the chats that death left with no process.
    """
    slots: set[str] = set()
    for wid, ref in self._run_runtime.items():
        if ref() is not runtime or self.mirror.status(wid) in wire.TERMINAL_RUN_STATUSES:
            continue
        chat = self.slot_of(wid)
        if chat is not None:
            slots.add(chat)
    return frozenset(slots)


def drives_a_run_under(self: KasWorkflowRouter, runtime: Any, session_id: str) -> bool:
    """Whether *runtime* drives a run, finished or not, whose parent session is *session_id*.

    That process then holds the turn Kiro Agent starts on *session_id* at the
    run's end, even on a first claim of the session: the dashboard's launch
    route starts a run on a chat's session without claiming it.
    """
    return any(
        ref() is runtime and self.mirror.parent_of(wid) == session_id
        for wid, ref in self._run_runtime.items()
    )


def due_reconnects(self: KasWorkflowRouter, only: Collection[str] | None = None) -> list[str]:
    """Chats whose undriven runs are due an automatic reconnect turn, marked tried.

    *only* limits the answer, and the tries it marks, to those chats.
    """
    now = self._clock()
    due = []
    # A chat no held run names has no reconnect left to count.
    slots = {self.slot_of(wid) for wid in self.mirror}
    for slot_key in [s for s in self._reconnect_tries if s not in slots]:
        self._reconnect_tries.pop(slot_key, None)
    for slot_key in sorted({chat for w in self._undriven_live() if (chat := self.slot_of(w))}):
        if only is not None and slot_key not in only:
            continue
        tries, last = self._reconnect_tries.get(slot_key, (0, 0.0))
        if tries >= RECONNECT_MAX_TRIES or now - last < RECONNECT_INTERVAL_SECS:
            continue
        self._reconnect_tries[slot_key] = (tries + 1, now)
        due.append(slot_key)
    return due


def reset_reconnect_tries(self: KasWorkflowRouter, slot_key: str) -> None:
    self._reconnect_tries.pop(slot_key, None)


def _boot_roots(open_folders: list[str], mapped_folders: list[str]) -> list[str]:
    """The project folders boot recovery lists, confined and once each. Blocking.

    The open chats' folders first, then the recent projects, then the session
    map's chat folders, at most :data:`BOOT_RECOVERY_MAX_ROOTS`.
    """
    from kiro_crew.kas_workflows.project_root import (
        allowed_project_roots,
        confine_project_dir,
        recent_project_dirs,
    )

    allowed = allowed_project_roots()
    roots: list[str] = []
    for folder in [*open_folders, *recent_project_dirs(), *mapped_folders]:
        root = confine_project_dir(folder, allowed)
        if root is not None and root not in roots:
            roots.append(root)
    if len(roots) > BOOT_RECOVERY_MAX_ROOTS:
        logger.info(
            "KAS workflow boot recovery: %d project folders over the %d listed",
            len(roots) - BOOT_RECOVERY_MAX_ROOTS,
            BOOT_RECOVERY_MAX_ROOTS,
        )
    return roots[:BOOT_RECOVERY_MAX_ROOTS]


async def _boot_candidates(
    self: KasWorkflowRouter, folders: Iterable[str]
) -> list[wire.RunSummary]:
    """This gateway's unfinished runs that no live process here drives, from KAS's lists.

    One ``_kiro/workflow/list`` per project folder on the query process, sent
    together so Kiro Agent serves them from one scan of its run store. A run is
    this gateway's when its parent is, or was, one of its chats' sessions; a run
    another client started has a parent no chat of this gateway ever held. The
    runs kept are folded into the mirror, so the chats' reconnects find them.
    """
    roots = await asyncio.to_thread(_boot_roots, list(folders), self._chat_sessions.folders())
    if not roots:
        return []
    reader = await self._reader()
    answers = await asyncio.gather(
        *(self._call(reader, wire.METHOD_LIST, {"workspacePaths": [root]}) for root in roots),
        return_exceptions=True,
    )
    found: dict[str, wire.RunSummary] = {}
    for root, answer in zip(roots, answers):
        if isinstance(answer, BaseException):
            if not isinstance(answer, Exception):
                raise answer
            logger.info("KAS workflow boot recovery: a project's runs could not be listed")
            logger.debug("boot list failed for %s", root, exc_info=answer)
            continue
        for summary in wire.parse_run_list(answer):
            wid = summary.workflow_id
            if (
                wid in found
                or summary.status in wire.TERMINAL_RUN_STATUSES
                or self._chat_of_session(summary.parent_session_id or "") is None
                or _alive(self._run_runtime.get(wid)) is not None
            ):
                continue
            found[wid] = summary
    if self.mirror.apply_summaries(found.values()):
        self.revision += 1
    return list(found.values())


async def recover_on_boot(
    self: KasWorkflowRouter,
    chat_exists: Callable[[str], bool],
    reconnect: Callable[[str], Awaitable[bool]],
    *,
    folders: Iterable[str] = (),
    channel_tabs: Mapping[str, str] | None = None,
    max_chats: int = BOOT_RECOVERY_MAX_CHATS,
    concurrency: int = BOOT_RECOVERY_CONCURRENCY,
) -> list[tuple[str, str, str]]:
    """Reattach this gateway's own interrupted runs, once, at startup.

    Kiro Agent lists every run of each known project folder (*folders*, the open
    chats', plus the recent projects and the session map's chat folders;
    :func:`_boot_candidates`), and only runs whose parent session is one of this
    gateway's chats are considered, so a run another client started is never taken
    over. KAS's ``_kiro/workflow/resumeAll`` is deliberately NOT used: it resumes
    every interrupted run in the process's scope, IDE and other clients' runs
    included. A listed run KAS reports ``paused`` has no live owner (a dead owner's
    run is reconciled to paused by the list itself); one still ``running`` has a
    live owner and is left alone.

    Runs are grouped by chat and each chat gets ONE *reconnect* (the
    same reconnect turn a process crash sends; it dispatches no model
    prompt), at most *concurrency* at a time and *max_chats* per boot, most
    recent first. A chat *chat_exists* says is gone is skipped, never recreated.

    *channel_tabs* maps a channel session key to the open tab bound to it
    (:func:`~kiro_crew.kas_workflows.chat_sessions.read_channel_chats`): a chat born on
    a channel launches its runs on that session, which the session map does not list
    among the dashboard chats, so its runs are found through the tab.

    Returns ``(workflowId, slot, outcome)`` per run considered; each is
    also logged.
    """
    await self._ensure_chat_sessions()
    if channel_tabs:
        try:
            extra = await asyncio.to_thread(read_channel_chats, channel_tabs)
        except Exception:  # noqa: BLE001 -- the chats' own turns still reattach them
            logger.warning("session map unreadable; channel chats' runs wait for their turns")
        else:
            merged = self._chat_sessions.with_chats(extra)
            if merged != self._chat_sessions:
                # A run's chat binding is published state: a client refreshes on a new revision.
                self.revision += 1
            self._chat_sessions = merged
    outcomes: list[tuple[str, str, str]] = []

    def note(wid: str, slot_key: str, outcome: str) -> None:
        outcomes.append((wid, slot_key, outcome))
        logger.info("KAS workflow boot recovery: run %s (chat %s) %s", wid, slot_key, outcome)

    by_chat: dict[str, list[str]] = {}
    newest: dict[str, str] = {}
    for summary in await self._boot_candidates(folders):
        wid = summary.workflow_id
        slot_key = self._chat_of_session(summary.parent_session_id or "") or ""
        if summary.status != wire.STATUS_PAUSED:
            # Running is the one other unfinished status: a live owner beats it.
            note(wid, slot_key, "skipped: a live owner still holds it")
            continue
        by_chat.setdefault(slot_key, []).append(wid)
        newest[slot_key] = max(newest.get(slot_key, ""), summary.created_at or "")

    chats = sorted(by_chat, key=lambda slot_key: newest[slot_key], reverse=True)
    for slot_key in chats[max_chats:]:
        for wid in by_chat[slot_key]:
            note(wid, slot_key, f"skipped: over the {max_chats}-chat boot cap")
    gate = asyncio.Semaphore(max(1, concurrency))

    async def one(slot_key: str) -> None:
        runs = by_chat[slot_key]
        if not chat_exists(slot_key):
            for wid in runs:
                note(wid, slot_key, "skipped: its chat no longer exists")
            return
        async with gate:
            # Counts as this chat's first automatic try, so the crash
            # pass does not send a second reconnect on top of this one.
            self._reconnect_tries[slot_key] = (1, self._clock())
            try:
                sent = await reconnect(slot_key)
            except Exception:  # noqa: BLE001 -- one chat must not stop the rest
                logger.info("KAS workflow boot reconnect failed for %s", slot_key)
                sent = False
        outcome = "reattached" if sent else "skipped: its chat could not take the turn"
        for wid in runs:
            note(wid, slot_key, outcome)

    await asyncio.gather(*(one(s) for s in chats[:max_chats]))
    return outcomes
