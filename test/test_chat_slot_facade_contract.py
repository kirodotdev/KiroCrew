"""Characterize the storage and projection facade exposed by ``_ChatSlot``.

These contracts are deliberately observable from outside the slot.  Dashboard
callers replace several of its containers wholesale during replay, rewind, and
cleanup, while REST and WebSocket snapshots share the ordered ``to_dict``
projection.  A composed implementation must therefore keep consulting the
facade's current containers rather than retaining an initialization-time alias.
"""

from __future__ import annotations

from types import SimpleNamespace

from kiro_crew.dashboard import state as state_module
from kiro_crew.dashboard.chat_utils import chunk_generation
from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY, RESTORED_SEND_CHOSEN_KEY
from kiro_crew.dashboard.state import _ChatSlot

#: Contract: the wire keys of the ``to_dict`` projection, in order, that the REST and
#: WebSocket snapshots send and the dashboard reads. Adding, dropping or moving a
#: key changes what every client receives, so the record changes with it.
_TO_DICT_KEYS = (
    "key",
    "title",
    "agent",
    "agent_kind",
    "crew_mode_agent",
    "effective_agent",
    "model",
    # The owner's per-turn model-routing choice (the picker's "Auto (decision model)" entry).
    # Present on EVERY slot, so an absent key and "pinned by hand" are not the
    # same reading for a stale client.
    "jev_route",
    "model_withheld",
    "served_model",
    "engine_promoted_model",
    "reasoning_effort",
    "mode",
    "surface",
    "workspace",
    "project",
    # Remote-execution binding: present on EVERY slot, so the frontend can tell
    # "runs locally" from "the field is missing on an older gateway".
    "executor",
    "instance_id",
    # A cron run's transcript reopened read-only, also on every slot.
    "cron_run_read_only",
    # The row's identity, resolved server-side. `<instance_id>:<peer_key>` for a
    # remote-bound session, the slot key otherwise. The peer's own slot key is NOT
    # projected; this is what the sidebar needs from it.
    "row_identity",
    "artifact",
    "messages",
    # The greeting the welcome page draws while the chat has no row.
    "welcome_message",
    "running",
    "admission_queued",
    # The waiting turn's work id, which the row's Start now names.
    "admission_work_id",
    # The drained sends that waiting turn runs, by queue id, so the transcript finds their rows.
    "admission_queue_ids",
    # The row that waiting turn runs on, by `meta.mid`, which a requeued steer's row needs.
    "admission_row_mid",
    # The running turn still waits for a background-turn permit.
    "background_queued",
    # Epoch seconds the running run started.
    "run_started_ts",
    # Epoch seconds the running turn started, for the chat's live clock.
    "turn_started_ts",
    "wake_starting",
    # The running turn waits for a slow session start.
    "session_starting",
    # Turn identity beside `running`: the slot's monotonic turn counter and the
    # gateway process generation it is comparable within. The dashboard uses the
    # pair to match an idle row to its `chat_done` and history reply.
    "turn",
    "turn_gen",
    # The running turn's own project, which a mid-reply pick does not move.
    "turn_project",
    "turn_project_fallback",
    "compacting",
    "preparing",
    "preparing_text",
    "preparing_lang",
    "stop_declined",
    "queue_depth",
    "queue_held_depth",
    "stopping",
    "pending_approval",
    "pending_approval_info",
    "last_activity_ts",
    "last_agent_ts",
    "unread_ts",
    "unread_failed",
    "waiting_for_input",
    "last_conv_role",
    "needs_input",
    "needs_full_chat",
    "interrupted",
    "has_conversation",
    "interrupted_stale",
    "interrupted_by_error",
    "interrupted_by_sign_in",
    "resume_resends",
    "interrupted_below_wakes",
    "stop_state",
    "wait_state",
    "created",
    # This slot object's id, new on every build under a key: a failed close's
    # restore keeps it, a reopen elsewhere does not.
    "incarnation",
    "last_ts",
    "last_turn_ts",
    "last_message",
    "source_links",
    "source_links_total",
    "todo",
    "mcp_report",
    "has_options",
    "options_ts",
    "options",
    "prompt_preview",
    "trust",
    "trust_scope",
    "trust_reads",
    "chat_yolo_remaining_secs",
    "mode_own_pick",
    "trusted_patterns_count",
    "slack_linked",
    "slack_channel",
    "slack_thread_ts",
    "folder_id",
    "pinned",
    "mutes_opened",
    "muted",
    "source_links_off",
    "tags",
    "tags_revision",
    "color_index",
    "color_hex",
    "color_theme",
    "theme_consent",
    "theme_consent_sha",
    "memory_mode",
    "forked_from",
    "fork_point_mid",
    "fork_point_ts",
    "fork_direction",
    "linked_session_key",
    # The transcript's session key, derived by ``slot_history_key``; the
    # reopen-closed-session shortcut resumes by it.
    "history_key",
    "app",
    "origin",
    "created_by",
    "lineage_minted",
    "nest_parent",
    "attribution",
    "participants",
    "participants_dropped",
    "work_aggregate",
)


def test_facade_methods_consult_wholesale_replacement_containers() -> None:
    slot = _ChatSlot("replace-containers")
    original_messages = slot.messages
    original_pending = slot._pending
    original_queue = slot._queue
    original_context = slot._pending_context
    original_deferred = slot._deferred_notes
    original_approvals = slot._approval_futures
    original_questions = slot._question_pending

    messages: list[dict] = []
    pending: list[dict] = []
    queue: list[dict] = []
    pending_context: list[dict] = []
    deferred_notes = [{"content": "held", "context": {"content": "context"}}]
    approval_futures = {"approval-1": SimpleNamespace(done=lambda: False)}
    questions = {"question-1": {"blocking": True}}
    slot.messages = messages
    slot._pending = pending
    slot._queue = queue
    slot._pending_context = pending_context
    slot._deferred_notes = deferred_notes
    slot._approval_futures = approval_futures  # type: ignore[assignment]
    slot._question_pending = questions

    row = slot.append("assistant", "new row", ts="t1", broadcast=False)
    queue_id = slot.queue_append("queued row")
    context = {"content": "new context", "source": "test"}
    slot.append_pending_context(context)
    payload = slot.to_dict()

    assert slot.messages is messages and messages == [row]
    assert slot._pending is pending and pending == [row]
    assert slot._queue is queue and queue == [{"id": queue_id, "content": "queued row", "kind": ""}]
    assert slot._pending_context is pending_context and pending_context == [context]
    assert slot._deferred_notes is deferred_notes
    assert slot.deferred_context_count() == 1
    assert slot._approval_futures is approval_futures
    assert payload["pending_approval"] is True
    assert slot._question_pending is questions
    assert payload["needs_input"] is True

    assert original_messages == []
    assert original_pending == []
    assert original_queue == []
    assert original_context == []
    assert original_deferred == []
    assert original_approvals == {}
    assert original_questions == {}


def test_append_callbacks_observe_pretrim_publication_order(monkeypatch) -> None:
    monkeypatch.setattr(state_module, "_MAX_SLOT_MESSAGES", 2)
    slot = _ChatSlot("append-order")
    slot.messages = [
        {"role": "assistant", "content": "oldest", "cls": "", "ts": "t1"},
        {"role": "assistant", "content": "newer", "cls": "", "ts": "t2"},
    ]
    slot.total_messages = 2
    slot._disk_window_len = 2
    slot._question_pending = {
        "stateless": {"blocking": False},
        "blocking": {"blocking": True},
    }
    events: list[tuple[str, dict]] = []

    def on_questions_retired(key: str, retired: list[str]) -> None:
        events.append(
            (
                "retired",
                {
                    "key": key,
                    "retired": retired,
                    "contents": [message["content"] for message in slot.messages],
                    "pending": list(slot._pending),
                    "event": slot.event.is_set(),
                    "dirty": slot._dirty,
                    "total": slot.total_messages,
                    "questions": dict(slot._question_pending),
                },
            )
        )

    def on_message(key: str, message: dict) -> None:
        events.append(
            (
                "message",
                {
                    "key": key,
                    "message": message,
                    "contents": [item["content"] for item in slot.messages],
                    "pending_is_message": slot._pending == [message]
                    and slot._pending[0] is message,
                    "event": slot.event.is_set(),
                    "dirty": slot._dirty,
                    "total": slot.total_messages,
                },
            )
        )

    slot._on_question_retired = on_questions_retired
    slot._on_message = on_message

    row = slot.append(
        "user",
        "live",
        ts="t3",
        broadcast=True,
        broadcast_user=True,
    )

    assert [name for name, _snapshot in events] == ["retired", "message"]
    retired = events[0][1]
    assert retired == {
        "key": "append-order",
        "retired": ["stateless"],
        "contents": ["oldest", "newer"],
        "pending": [],
        "event": False,
        "dirty": False,
        "total": 2,
        "questions": {"blocking": {"blocking": True}},
    }
    published = events[1][1]
    assert published["key"] == "append-order"
    assert published["message"] is row
    assert published["contents"] == ["oldest", "newer", "live"]
    assert published["pending_is_message"] is True
    assert published["event"] is True
    assert published["dirty"] is True
    assert published["total"] == 3
    assert [message["content"] for message in slot.messages] == ["newer", "live"]
    assert slot.messages[-1] is row


def test_replay_append_does_not_retire_pending_questions() -> None:
    slot = _ChatSlot("replay-question")
    questions = {
        "stateless": {"blocking": False},
        "blocking": {"blocking": True},
    }
    retired: list[tuple[str, list[str]]] = []
    broadcasted: list[dict] = []
    slot._question_pending = questions
    slot._on_question_retired = lambda key, ids: retired.append((key, ids))
    slot._on_message = lambda _key, message: broadcasted.append(message)

    row = slot.append("nudge", "historical", ts="t1", broadcast=False)

    assert slot._question_pending is questions
    assert slot._question_pending == {
        "stateless": {"blocking": False},
        "blocking": {"blocking": True},
    }
    assert retired == []
    assert broadcasted == []
    assert slot.messages == [row]
    assert slot._pending == [row]


def test_queue_meta_ownership_and_mutations_preserve_enqueue_time() -> None:
    slot = _ChatSlot("queue-contract")
    appended_meta = {"source": "append"}
    appended_id = slot.queue_append("appended", meta=appended_meta)
    appended = next(item for item in slot._queue if item["id"] == appended_id)
    assert appended["meta"] is appended_meta
    appended_meta["after_enqueue"] = True
    assert appended["meta"]["after_enqueue"] is True

    inserted_meta = {"source": "insert"}
    inserted_id = slot.queue_insert(0, "inserted", meta=inserted_meta)
    inserted = next(item for item in slot._queue if item["id"] == inserted_id)
    assert inserted["meta"] == inserted_meta
    assert inserted["meta"] is not inserted_meta
    inserted_meta["source"] = "changed outside"
    assert inserted["meta"] == {"source": "insert"}

    slot._last_enqueue_ts = "enqueue-sentinel"
    assert slot.queue_edit_by_id(appended_id, "edited") is True
    assert slot._last_enqueue_ts == "enqueue-sentinel"
    assert slot.queue_promote_by_id(appended_id) is True
    assert slot._last_enqueue_ts == "enqueue-sentinel"
    assert slot.queue_remove_by_id(inserted_id) == "inserted"
    assert slot._last_enqueue_ts == "enqueue-sentinel"
    assert slot.queue_pop() is appended
    assert slot._last_enqueue_ts == "enqueue-sentinel"


def test_to_dict_key_order_and_single_source_scan(monkeypatch) -> None:
    slot = _ChatSlot("projection-contract")
    link = {
        "provider": "github",
        "number": 12,
        "url": "https://github.com/acme/widgets/pull/12",
        "kind": "change",
        "label": "acme/widgets#12",
    }
    calls: list[_ChatSlot] = []

    def source_links(current: _ChatSlot) -> list[dict]:
        calls.append(current)
        return [link]

    monkeypatch.setattr(_ChatSlot, "_pr_source_links", source_links)

    payload = slot.to_dict()

    assert tuple(payload) == _TO_DICT_KEYS
    assert calls == [slot]
    assert payload["turn"] == slot._turn_generation
    assert payload["turn_gen"] == chunk_generation()
    assert payload["source_links"] == [link]
    assert payload["source_links_total"] == 1


def test_queue_held_depth_counts_the_restored_cards_no_drain_starts() -> None:
    """A restored card waits for the person, so the frame says how many of the
    queued entries are held; a live entry and a chosen card are not."""
    slot = _ChatSlot("held-depth")
    slot._queue[:] = [
        {"id": "r1", "content": "restored", RESTORED_QUEUE_KEY: True},
        {"id": "r2", "content": "restored", RESTORED_QUEUE_KEY: True},
    ]

    payload = slot.to_dict()

    assert (payload["queue_depth"], payload["queue_held_depth"]) == (2, 2)

    slot._queue[1][RESTORED_SEND_CHOSEN_KEY] = True
    slot._queue.append({"id": "l1", "content": "live"})

    payload = slot.to_dict()

    assert (payload["queue_depth"], payload["queue_held_depth"]) == (3, 1)
