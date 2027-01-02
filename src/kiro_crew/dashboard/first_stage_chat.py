"""The saved chats of a staged start, read before the rest of the gateway is loaded.

After the page and the session list a person waits for the chat they left open, or for the
one they click. Reading a saved chat takes two fifths of what the gateway loads: its state, the
transcripts, the restore's own step for one chat and the handler that answers. This module
imports that and nothing else, and every start imports it ahead of the rest, so the order a
boot image keeps begins with it (:mod:`kiro_crew.gateway_imports`).

**One state.** :func:`open_state` makes the ``DashboardState`` this gateway has for its whole
life. ``start_dashboard`` takes it and attaches the services (``attach_services``), so a chat
built here is the chat everything later works on, and none is built twice
(:func:`screen_restore.begin`).

**One answer.** :func:`read_page` is the route's own handler, run on this module's names
(``_facade_compose.borrow``), behind the redaction audience. The owner's redaction setting is
published before the state exists, so the text is the one the whole application gives.

**What is not answered here** (:func:`is_back`): a chat that is not coming back, whose answer
needs the whole application, and a Bot's and a channel's chat, which the start's passes can
still change.
"""

from __future__ import annotations

import asyncio
import json  # noqa: F401 -- read by the borrowed functions, as each name below marked so
import logging
import math  # noqa: F401
import time
from typing import TYPE_CHECKING, Any, cast

from aiohttp import web

from kiro_crew._facade_compose import borrow
from kiro_crew.config.paths import data_home
from kiro_crew.dashboard import display_verdicts  # noqa: F401
from kiro_crew.dashboard import (
    boot_tabs,
    first_stage_list,
    owed_tabs,
    screen_restore,
    short_list_boot,
)
from kiro_crew.dashboard import short_list_store as store
from kiro_crew.dashboard.chat_api import slot_detail as _owner_slot_detail
from kiro_crew.dashboard.chat_api.slot_detail import (  # noqa: F401
    SLOT_DETAIL_PAGE_BYTE_BUDGET,
    _append_unflushed_tail,
    _append_unflushed_tail_from_offset,
    _bounded_page_suffix,
    _bounded_slot_page,
    _context_reading,
    _context_snapshot_fields,
    _context_snapshot_fields_inner,
    _durable_prefix_counter,
    _DurablePrefixMismatch,
    _finite_number,
    _is_answered_permission,
    _load_redacted,
    _oldest_over_byte_budget,
    _same_persisted_body,
    _slot_detail,
    _snapshot_slot_window,
)
from kiro_crew.dashboard.chat_delivery import queue_view  # noqa: F401
from kiro_crew.dashboard.chat_persistence import (  # noqa: F401
    _FLUSH_SNAPSHOT_RETRIES,
    _TRANSIENT_ROLES,
    _attach_variants,
    remember_unknown_row_fields,
)
from kiro_crew.dashboard.chat_utils import (  # noqa: F401
    _UNOWED_WINDOW_ROLES,
    SLOT_DETAIL_MAX_LIMIT,
    _collapse_wire_rows,
    _live_child_instance,
    _prepare_messages,
    _redact_for_display,
    _redact_meta_for_role,
    chunk_generation,
    effective_session_key,
    history_corpus_unreadable,
    slot_history_key,
)
from kiro_crew.dashboard.full_chat_waits import waits_on_question_only  # noqa: F401
from kiro_crew.dashboard.redaction_audience import redaction_audience_middleware
from kiro_crew.dashboard.slot_ownership import deny_app_slot_access, slot_not_found  # noqa: F401
from kiro_crew.dashboard.slot_projection import stop_declined_armed  # noqa: F401
from kiro_crew.dashboard.slot_queue_repository import refused_durable_ids  # noqa: F401
from kiro_crew.dashboard.state import (  # noqa: F401
    DashboardState,
    SessionsToCome,
    _load_notifications,
    durable_row_count,
    parse_cls_meta,
)
from kiro_crew.history import carry_provenance  # noqa: F401
from kiro_crew.history import ConversationLog
from kiro_crew.history_index import loaded_rules_marker
from kiro_crew.history_projection import TranscriptRevisionChanged  # noqa: F401
from kiro_crew.jsonl_util import OversizedRecord, SplitlinesBoundaryRecord  # noqa: F401
from kiro_crew.security import (  # noqa: F401
    redact_credentials,
    redact_exfiltration_urls,
    redaction_switch,
)
from kiro_crew.session_directive import default_row_cls  # noqa: F401

if TYPE_CHECKING:
    from kiro_crew.dashboard._types import CronService, LessonStore, SessionManager

# What building a chat, reading it and listing them import where they need it. Until the
# rest of the gateway is loaded no thread but the loop's may import (``gateway_imports``),
# and the loop loads these a module at a time rather than inside an answer.
# isort: split
from kiro_crew import (  # noqa: E402,F401
    _durable_vouch,
    autonudge,
    autonudge_authz,
    autonudge_provider_trust,
    autonudge_selfarm,
    crewmate_prune_migration,
    gate_walk,
    history_page_index,
    ledger_wake,
    link_screen_memo,
    provider_check_settings,
    reply_language,
    session_context_scope,
    slack_manifest,
    subagent_persistence,
    vector_memory,
    work_ledger,
    worker_trigger_skills,
)
from kiro_crew.agent_sdk import chat_runtime_sharing, kas_machine  # noqa: E402,F401
from kiro_crew.apps import hidden_sessions  # noqa: E402,F401
from kiro_crew.browser_harness import live_hub  # noqa: E402,F401
from kiro_crew.crew_log import (  # noqa: E402,F401
    bus,
    eager,
    emit,
    fold_delta,
    read_budget,
    session_tree_projection,
    slot_prime,
)
from kiro_crew.dashboard import (  # noqa: E402,F401
    approve_for_me,
    archived_prefix,
    change_cards,
    chat_folders_paths,
    crew_api_slot_chat_id,
    crew_tool_data,
    decision_card_face,
    display_floor,
    engine_subagent_record,
    file_index,
    guide_runs,
    mcp_oauth_provenance,
    prompt_above,
    responsive_chat,
    restart_resume,
    session_activity,
    session_notice_marks,
    slack_session_list,
    slot_detail_delta,
    slot_kept_rows,
    slot_page_read,
    tag_vocabulary_read,
    transcript_snapshot,
    wire_render,
)
from kiro_crew.dashboard.session_control_parts import delivery_containment  # noqa: E402,F401
from kiro_crew.decisions import impl_llm  # noqa: E402,F401
from kiro_crew.eventlog import service  # noqa: E402,F401
from kiro_crew.messaging import driver  # noqa: E402,F401
from kiro_crew.metrics import crew_log_health  # noqa: E402,F401
from kiro_crew.notifications import bridge_slack, bridge_transport  # noqa: E402,F401
from kiro_crew.security import _child_realpath  # noqa: E402,F401
from kiro_crew.security.redaction_structured import engine, stream  # noqa: E402,F401
from kiro_crew.shared_crew import attribution  # noqa: E402,F401

# The handlers' logger, by name: the borrowed functions log as theirs do.
logger = logging.getLogger("kiro_crew.dashboard.chat_handlers")


async def open_state(owner_id: str) -> DashboardState:
    """The state of this gateway, with its saved chats known and none built yet.

    Raises what the start raises for a tag vocabulary that cannot be read.
    """
    # First: what a chat shows asks this process for the setting, never the file.
    await asyncio.to_thread(redaction_switch.publish_in_force)
    log = ConversationLog()
    await asyncio.to_thread(log.init)
    state = DashboardState(
        sessions=cast("SessionManager", SessionsToCome()),
        crons=cast("CronService", None),
        lessons=cast("LessonStore", None),
        start_time=time.time(),
        conversation_log=log,
        owner_id=owner_id,
        # Off-loop: a file no trim has reached can be far past its cap.
        notifications=await asyncio.to_thread(_load_notifications),
    )
    state.begin_slot_list_rebuild()
    # A chat is built against both: a tag that is not in the vocabulary is dropped from it.
    await asyncio.gather(asyncio.to_thread(state.load_folders), asyncio.to_thread(state.load_tags))
    boot_tabs.kick(state, all_of_it=False)
    return state


async def is_back(state: DashboardState, key: str) -> bool:
    """Whether the saved chat *key* has its slot, once it is built if it is still coming."""
    if screen_restore.waits_for_passes(key):
        return False
    found = await owed_tabs.wait_for_tab(state, key, owed_tabs.OPEN_WAIT_SECONDS)
    return found == owed_tabs.BUILT


async def read_page(request: web.Request, state: DashboardState) -> web.StreamResponse:
    """What ``GET /api/chat/slots/{slot}`` answers *request* with, on *state*."""

    async def read(request: web.Request) -> web.StreamResponse:
        return await _slot_detail(request, state)

    return cast(web.StreamResponse, await redaction_audience_middleware(request, read))


def _note_owner_focus(_request: web.Request, _state: Any, _key: str) -> None:
    """The chat's pull request chips are read with the person's own tools, by the whole
    gateway: its page reads the chat again once its socket is open."""


async def list_from_transcripts(state: DashboardState) -> first_stage_list.FirstList | None:
    """The session list for a start that cannot use the saved rows, or not all of them, short
    of the older chats in a large home; ``None`` when the open tabs are not known in time."""
    await state.owed_slot_keys_known.wait()
    log = state.conversation_log
    assert log is not None  # ``open_state`` gave it one
    path = store.path_in(log._dir)
    saved = await asyncio.to_thread(lambda: store.read(path, loaded_rules_marker()))
    first = await asyncio.to_thread(store.pinned_or_filed, path)
    left = await short_list_boot.last_rows(
        state, log, saved, (), most=short_list_boot.FIRST_ROWS, first=first
    )
    if left is None:
        return None
    return await asyncio.to_thread(first_stage_list.answer, data_home(), left)


# The borrowed functions read this module's names, as the handlers' copies read theirs.
borrow(globals(), (_owner_slot_detail,))
