"""Reconnecting a chat's workflow run after the engine it shared with others died.

Every process KAS starts in a project claims the runs a dead process left there, and only
the claimer may resume one. With the runtime fabric on, a shared engine's other chats come
back on new engines within seconds, so one of those claims the run before the run's own
chat reconnects, and that chat's reconnect is refused.

So the chat goes to the claimer: KAS names it in the run's beat file, and the chat's next
start is placed on that engine (:func:`aim`). A chat that already sits on another engine
cannot move there. It gets one more reconnect once the claim has lapsed
(:data:`CLAIM_LAPSE_SECS`), when any engine may take the run. Fabric-only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable, Collection
from typing import Any

from kiro_crew import runtime_recovery_fabric
from kiro_crew.config.paths import kiro_home
from kiro_crew.runtime_death import RuntimeDeath

logger = logging.getLogger(__name__)

DeathListener = Callable[[object, RuntimeDeath], None]

#: How long after the first reconnect pass the second one runs. KAS counts a claim whose
#: beat nothing renews as stale after 135 s (``kas_workflows.router_base``: 4.5 beats of
#: 30 s), and claims a dead engine's run as soon as a new engine starts; the first pass is
#: itself 45 s after the crash. It must also pass ``RECONNECT_INTERVAL_SECS`` (120 s), the
#: least time between two tries for one chat, by more than the first pass can take to
#: record its try: both passes are timed from the crash.
CLAIM_LAPSE_SECS = 180.0

_WORKFLOW_ID_RE = re.compile(r"wf_[0-9A-Za-z_-]{1,120}")


async def aim(state: Any, router: Any, slot_key: str) -> None:
    """Place *slot_key*'s next start on the engine that claimed its runs. Never raises."""
    from kiro_crew.dashboard.chat_utils import effective_session_key

    try:
        slot = state.get_slot(slot_key)
        runs = router._undriven_live(slot_key)
        if slot is None or not runs:
            return
        claimers = await asyncio.to_thread(claimers_of, runs)
        if claimers:
            runtime_recovery_fabric.aim(effective_session_key(slot), claimers)
    except Exception:  # noqa: BLE001 -- the reconnect still goes out, placed as any start
        logger.info("the claimer of a chat's workflow run could not be read", exc_info=True)


def claimers_of(workflow_ids: Collection[str]) -> frozenset[int]:
    """The process ids that hold *workflow_ids*, from KAS's beat files. Blocking.

    A beat names the engine and its parent; the parent is the launcher Kiro Crew spawned
    when one stands in front of the engine.
    """
    pids: set[int] = set()
    for wid in workflow_ids:
        if not _WORKFLOW_ID_RE.fullmatch(wid):
            continue
        for path in (kiro_home() / "sessions").glob(f"*/workflows/{wid}/run.beat"):
            try:
                beat = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(beat, dict):
                named = (beat.get("pid"), beat.get("parentPid"))
                pids.update(pid for pid in named if type(pid) is int and pid > 1)
    return frozenset(pids)


def with_second_pass(
    state: Any, first: DeathListener, cancel: Callable[[], None]
) -> tuple[DeathListener, Callable[[], None]]:
    """The crash listener *first* and its *cancel*, with a second pass of the same shape
    :data:`CLAIM_LAPSE_SECS` after its own.

    A chat whose first reconnect took has a run some process drives, so it gets no second
    turn (``KasWorkflowRouter.due_reconnects``).
    """
    from kiro_crew.dashboard import kas_workflow_triggers as triggers

    def later(delay: float, callback: Callable[[], None]) -> asyncio.TimerHandle:
        return asyncio.get_running_loop().call_later(delay + CLAIM_LAPSE_SECS, callback)

    second, cancel_second = triggers._death_listener(state, schedule=later)

    def on_death(runtime: object, death: RuntimeDeath) -> None:
        first(runtime, death)
        second(runtime, death)

    def cancel_both() -> None:
        cancel()
        cancel_second()

    return on_death, cancel_both
