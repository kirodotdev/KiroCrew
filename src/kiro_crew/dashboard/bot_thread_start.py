"""When a Bot's own thread may be re-opened before a message is sent in it.

A chat that runs a Bot reads that Bot's private memory, so its session starts only on an
identity the gateway has settled, and a turn settles it before its claim. The background
start leaves such a chat to its first turn for that reason. One case has nothing left to
settle: the Bot's own thread, coming back to a conversation it already had. Its slot key
carries the member's id, its record names the member, the store and the template it ran on,
and the config still resolves the thread's Bot to the same three. The start then makes the
claim the turn would make, on the record the turn would read, and writes no record. Any
difference, and any other chat that runs a Bot, is left to the first turn, which says why.
So is a thread whose channel servers are still coming up, which would miss their tools, and
the thread of a paused Bot, whose messages wait for Resume.

One other chat of a Bot starts early: the worker its thread opened as its spare
(``ready_worker``). It starts on the record its create vouched, while that record, the
thread and the config still agree on the Bot and its store.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig, ResolvedBindings
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot
    from kiro_crew.execution_context import ExecutionContext

logger = logging.getLogger(__name__)


def settled_execution(
    slot: _ChatSlot, cfg: KiroCrewConfig, bindings: ResolvedBindings
) -> ExecutionContext | None:
    """The record *slot*'s session may start on now, or None to leave it to its first turn.

    *bindings* are the ones the chat's turn would resolve
    (``resolve_session_agent_bindings``), whose ``execution_context`` is the session's
    record, or None for a conversation that has none yet. Blocking: reads the config's
    store declarations.
    """
    from kiro_crew import crew_pause, crewmate_harness
    from kiro_crew.execution_context import ExecutionContext, resolve_member_execution
    from kiro_crew.members import is_dispatchable_member_name, slug_from_dm_slot_key

    recorded = getattr(bindings, "execution_context", None)
    if not isinstance(recorded, ExecutionContext) or not recorded.member_id:
        return None
    # The key is the thread's address and no session can edit it; the record's line can be.
    if slug_from_dm_slot_key(slot.key) != recorded.member_id:
        return None
    if slot._app or recorded.app or recorded.selection_kind != "member":
        return None
    if recorded.memory_mode != "persistent" or (slot.memory_mode or "persistent") != "persistent":
        return None
    name = bindings.resolved_alias
    if not bindings.requested_resolved or not is_dispatchable_member_name(name):
        return None
    if crew_pause.holds_slot(slot):
        logger.info("Bot thread start: %s is paused", slot.key)
        return None
    if channel_servers_pending(cfg, name):
        logger.info("Bot thread start: %s waits for its channel servers", slot.key)
        return None
    try:
        now = resolve_member_execution(cfg, name)
        crewmate_harness.pinned_backend(cfg, name, "")  # raises for a pin that cannot start
    except Exception:  # noqa: BLE001 - the first turn tells the person what is wrong
        logger.debug("Bot thread start: %s does not resolve", slot.key, exc_info=True)
        return None
    same = (now.member_id, now.store, now.template_id) == (
        recorded.member_id,
        recorded.store,
        recorded.template_id,
    )
    return recorded if same else None


def settled_worker_execution(
    slot: _ChatSlot,
    creator: _ChatSlot | None,
    session_key: str,
    cfg: KiroCrewConfig,
    bindings: ResolvedBindings,
) -> ExecutionContext | None:
    """The record a Bot's spare worker may start on now, or None to leave it to its turn.

    The one other chat of a Bot whose identity has nothing left to settle: the worker its
    own thread opened as that thread's spare (``ready_worker``), before any message. Its
    record is the one the create wrote and vouched, and three sources must agree on it:
    the record a turn would read, this process's own vouched word on the session (which no
    session can write), and *creator*, the thread that created it, whose key names the
    same Bot (*session_key* is the worker's own). The
    config must still resolve that Bot to the same store, and the record must be the Bot's
    worker template on it. Anything else is left to the first turn. Blocking.
    """
    from kiro_crew import crew_pause, crewmate_harness
    from kiro_crew.execution_context import (
        ExecutionContext,
        member_config_for_id,
        read_vouched_session_execution,
        resolve_member_execution,
    )
    from kiro_crew.mate_worker import MATE_WORKER_AGENT
    from kiro_crew.members import slug_from_dm_slot_key

    recorded = getattr(bindings, "execution_context", None)
    if not isinstance(recorded, ExecutionContext) or not recorded.member_id:
        return None
    if recorded.selection_kind != "template" or recorded.template_id != MATE_WORKER_AGENT:
        return None
    if slot._app or recorded.app:
        return None
    if recorded.memory_mode != "persistent" or (slot.memory_mode or "persistent") != "persistent":
        return None
    vouched = read_vouched_session_execution(session_key)
    if vouched is None or (vouched.member_id, vouched.store, vouched.template_id) != (
        recorded.member_id,
        recorded.store,
        recorded.template_id,
    ):
        return None
    if (
        creator is None
        or creator.key != slot._created_by
        or slug_from_dm_slot_key(creator.key) != recorded.member_id
    ):
        return None
    if crew_pause.holds_slot(slot) or crew_pause.holds_slot(creator):
        logger.info("Bot worker start: %s is paused", slot.key)
        return None
    try:
        name, _member = member_config_for_id(cfg, recorded.member_id)
        if channel_servers_pending(cfg, name):
            logger.info("Bot worker start: %s waits for its channel servers", slot.key)
            return None
        now = resolve_member_execution(cfg, name)
        crewmate_harness.pinned_backend(cfg, name, "")  # raises for a pin that cannot start
    except Exception:  # noqa: BLE001 - the first turn tells the person what is wrong
        logger.debug("Bot worker start: %s does not resolve", slot.key, exc_info=True)
        return None
    same = (now.member_id, now.store) == (recorded.member_id, recorded.store)
    return recorded if same else None


def channel_servers_pending(cfg: KiroCrewConfig, bot: str) -> bool:
    """Whether a chat of the Bot named *bot* that starts now misses tools still coming up.

    A chat mounts its Bot's channel servers and bot messaging when its agent starts, and
    not again. The gateway starts both behind the saved chats, seconds after a page can
    open the thread. Each is a Feature Preview; with them off there is nothing to miss.
    """
    from kiro_crew.channel_host import boot, bot_messaging
    from kiro_crew.channel_host.app_previews import APP_PREVIEWS
    from kiro_crew.edition_locks import preview_on

    if preview_on(bot_messaging.PREVIEW_NAME, cfg):
        chat = bot_messaging.running()
        if chat is None or not chat.running():
            return True
    if any(preview_on(name, cfg) for name in {boot.PREVIEW_NAME, *APP_PREVIEWS.values()}):
        return not boot.granted_servers_listen(bot)
    return False


def seed_posture(state: DashboardState, slot: _ChatSlot, cfg: Any, execution: Any) -> None:
    """Give the thread its Bot's approval mode, as its turn does before it claims.

    Once per live slot and in memory only (``crewmate_approval.seed_for_turn``), so a turn
    that follows finds it done. Without it a session started here could read a posture the
    Bot's Profile does not give it.
    """
    from kiro_crew.dashboard.crewmate_approval import seed_for_turn

    seed_for_turn(state, slot, cfg, execution)
