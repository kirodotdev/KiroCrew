"""A dispatched worker no person has opened makes no summary or consolidation call.

``dashboard/quiet_workers.py``; the consolidation half is
``HistoryConsolidator.quiet_worker``. A person's own chat has no binding and is
untouched; a worker a person opened is an ordinary chat again.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew import quiet_consolidation_fabric
from kiro_crew.config.loader import KiroCrewConfig, SessionSummaryConfig
from kiro_crew.dashboard import chat_summary, quiet_workers, slot_retention
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.dashboard.websocket_hub import SLOT_PATCH_WS_FLAG
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.session_map import SessionMap
from kiro_crew.work_ledger_writes import _write_binding

# Quiet workers are Runtime Fabric behaviour; with it off every chat is ordinary.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

WORKER = "chat-quiet-w1"
PERSON = "chat-person-1"


def _bind(slot_key: str) -> None:
    _write_binding(slot_key, "chat-cond", "it_0000abcd")


def _consolidator(tmp_path, **kw) -> tuple[ConversationLog, HistoryConsolidator]:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    memory = MagicMock()
    sessions = SimpleNamespace(_session_map=SessionMap())
    cons = HistoryConsolidator(
        log=log, memory=memory, sessions=sessions, migrated=True, history_idle_secs=3600, **kw
    )
    # What the dashboard installs at startup.
    quiet_consolidation_fabric.install_worker_check(cons, quiet_workers.has_binding)
    return log, cons


def _rows(log: ConversationLog, key: str, n: int = 40) -> None:
    for i in range(n):
        log.append(key, "user" if i % 2 == 0 else "assistant", f"m{i}")


class TestConsolidation:
    def test_unopened_worker_counts_nothing_to_consolidate(self, tmp_path):
        log, cons = _consolidator(tmp_path)
        _bind(WORKER)
        _rows(log, f"dashboard:{WORKER}")
        _rows(log, f"dashboard:{PERSON}")
        assert cons._count_rows(f"dashboard:{WORKER}", None)[:2] == (40, 0)
        assert cons._count_rows(f"dashboard:{PERSON}", None)[:2] == (40, 40)

    def test_opened_worker_and_the_setting_consolidate_again(self, tmp_path):
        log, cons = _consolidator(tmp_path)
        _bind(WORKER)
        _rows(log, f"dashboard:{WORKER}")
        quiet_consolidation_fabric.note_person_opened(cons, f"dashboard:{WORKER}", set)
        assert cons._count_rows(f"dashboard:{WORKER}", None)[:2] == (40, 40)

    def test_restart_seed_skips_an_unopened_worker(self, tmp_path):
        log, cons = _consolidator(tmp_path)
        _bind(WORKER)
        _rows(log, f"dashboard:{WORKER}", 3)
        _rows(log, f"dashboard:{PERSON}", 3)
        found = cons._scan_unconsolidated_transcripts()
        assert f"dashboard:{PERSON}" in found
        assert f"dashboard:{WORKER}" not in found

    def test_session_end_finds_nothing_for_an_unopened_worker(self, tmp_path):
        log, cons = _consolidator(tmp_path)
        _bind(WORKER)
        _rows(log, f"dashboard:{WORKER}", 3)
        assert cons._session_end_eligibility(f"dashboard:{WORKER}")[1] == 0

    def test_opening_drops_the_quiet_clean_stamp_and_tracks_the_key(self, tmp_path):
        _, cons = _consolidator(tmp_path)
        key = f"dashboard:{WORKER}"
        cons._idle_clean[key] = ("stamp", 0)  # recorded from the quiet answer
        quiet_consolidation_fabric.note_person_opened(cons, key, set)
        assert key not in cons._idle_clean
        assert key in cons._last_activity


class _State:
    def __init__(self, log):
        self.conversation_log = log
        self.sessions = object()
        self.consolidator = None
        self._slots: dict[str, _ChatSlot] = {}
        self._person_opened_slots: set[str] = set()
        self._work_bound_slots: set[str] = set()
        self._foreground_slots: dict[int, str] = {}
        self._background_tasks: set = set()
        self.last_focused_slot = ""
        self.restoring_open_slots = False
        self.pushed: list[str] = []

    def get_slot(self, key):
        return self._slots.get(key)

    def push_session_summary(self, key):
        self.pushed.append(key)

    def flush_slot_now(self, slot):
        return None


_REPLY = (
    '{"intents": [{"title": "t", "ranges": [[1, 2]], "status": "completed"}], "constraints": []}'
)


@pytest.fixture
def summary_env(tmp_path, monkeypatch):
    log = ConversationLog(base_dir=tmp_path / "sessions")
    slot = _ChatSlot(WORKER)
    slot._last_stop_reason = "end_turn"
    turns = []
    for i in range(3):
        turns += [{"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": f"a{i}"}]
    slot.messages = turns
    for m in turns:
        log.append(slot_history_key(slot), m["role"], m["content"])
    state = _State(log)
    state._slots[WORKER] = slot
    calls: list[str] = []

    async def fake(*args, **kwargs):
        calls.append("summary")
        return _REPLY

    monkeypatch.setattr(chat_summary, "run_bg_oneliner", fake)
    cfg = KiroCrewConfig()
    cfg.session_summary = SessionSummaryConfig(enabled=True)
    return state, slot, calls, cfg


@pytest.mark.asyncio
class TestSummary:
    async def test_unopened_worker_gets_no_summary(self, summary_env):
        state, slot, calls, cfg = summary_env
        _bind(WORKER)
        assert await chat_summary.generate_session_summary(state, slot, cfg=cfg) is False
        assert calls == []
        assert WORKER in state._work_bound_slots

    async def test_a_person_chat_is_summarized_as_before(self, summary_env):
        state, slot, calls, cfg = summary_env
        assert await chat_summary.generate_session_summary(state, slot, cfg=cfg) is True
        assert calls == ["summary"]

    async def test_opening_the_worker_summarizes_it(self, summary_env, monkeypatch):
        state, slot, calls, cfg = summary_env
        _bind(WORKER)
        monkeypatch.setattr(chat_summary.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
        slot_retention.note_foreground(state, 1, WORKER)
        assert WORKER in state._person_opened_slots
        await asyncio.gather(*list(state._background_tasks))
        assert calls == ["summary"]
        assert await quiet_workers.unopened_worker(state, slot) is False

    async def test_a_worker_on_screen_across_a_restart_is_summarized_once_restored(
        self, summary_env, monkeypatch
    ):
        """The dashboard reports it before the restore built the slot, and not again; the
        restored slot carries no stop reason."""
        state, slot, calls, cfg = summary_env
        slot._last_stop_reason = ""
        _bind(WORKER)
        monkeypatch.setattr(chat_summary.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
        del state._slots[WORKER]
        slot_retention.note_foreground(state, 1, WORKER)
        assert WORKER not in state._person_opened_slots
        state._slots[WORKER] = slot
        quiet_workers.note_shown_are_open(state)
        await asyncio.gather(*list(state._background_tasks))
        assert calls == ["summary"]
        quiet_workers.note_shown_are_open(state)
        assert not [t for t in state._background_tasks if not t.done()], "once"

    async def test_a_worker_left_again_before_the_restore_is_over_was_still_opened(
        self, summary_env, monkeypatch
    ):
        from kiro_crew.dashboard import owed_tabs

        state, slot, calls, cfg = summary_env
        _bind(WORKER)
        monkeypatch.setattr(chat_summary.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
        del state._slots[WORKER]
        state.restoring_open_slot_keys = frozenset({WORKER})
        state.owed_slot_keys_known = asyncio.Event()
        state.owed_slot_keys_known.set()
        state.restore_front_keys = []
        slot_retention.note_foreground(state, 1, WORKER)
        slot_retention.note_foreground(state, 1, None)
        state._slots[WORKER] = slot
        owed_tabs.settle(state, WORKER)
        await asyncio.sleep(0)
        assert WORKER in state._person_opened_slots
        await asyncio.gather(*list(state._background_tasks))
        assert calls == ["summary"]

    async def test_opening_a_worker_whose_turn_ended_badly_makes_no_summary(
        self, summary_env, monkeypatch
    ):
        state, slot, calls, cfg = summary_env
        slot._last_stop_reason = "cancelled"
        _bind(WORKER)
        monkeypatch.setattr(chat_summary.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
        slot_retention.note_foreground(state, 1, WORKER)
        await asyncio.gather(*list(state._background_tasks))
        assert calls == []

    async def test_a_worker_on_screen_is_never_unopened(self, summary_env):
        """However its slot came back, a chat on screen is not held as an unread one."""
        state, slot, _calls, _cfg = summary_env
        _bind(WORKER)
        state._foreground_slots[1] = WORKER
        assert await quiet_workers.unopened_worker(state, slot) is False


def test_opening_tells_the_consolidator(tmp_path):
    _, cons = _consolidator(tmp_path)
    state = _State(ConversationLog(base_dir=tmp_path / "s2"))
    state.consolidator = cons
    state._slots[PERSON] = _ChatSlot(PERSON)
    quiet_workers.note_person_opened(state, PERSON)
    assert f"dashboard:{PERSON}" in cons._fabric_person_opened


def test_a_focus_before_the_restore_built_the_slot_still_reaches_the_consolidator(tmp_path):
    _, cons = _consolidator(tmp_path)
    state = _State(ConversationLog(base_dir=tmp_path / "s2"))
    state.consolidator = cons
    quiet_workers.note_person_opened(state, WORKER)  # the restore has not built it yet
    assert f"dashboard:{WORKER}" in cons._fabric_person_opened
    assert WORKER not in state._person_opened_slots
    state._slots[WORKER] = _ChatSlot(WORKER)
    quiet_workers.note_person_opened(state, WORKER)
    assert WORKER in state._person_opened_slots


# -- frames ------------------------------------------------------------------------------


class _FakeWS(dict):
    """A dashboard-user socket that records what it was sent."""

    def __init__(self) -> None:
        super().__init__(_is_dashboard_user=True)
        self.closed = False
        self.sent: list[str] = []

    __hash__ = object.__hash__

    def __eq__(self, other: object) -> bool:
        return self is other

    async def send_str(self, msg: str) -> None:
        self.sent.append(msg)

    def types(self) -> list[str]:
        import json

        return [json.loads(m)["type"] for m in self.sent]


def _dash_state(tmp_path):
    from unittest.mock import AsyncMock

    from kiro_crew.dashboard.state import DashboardState

    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    sessions.remove = AsyncMock()
    return DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path / "convo"),
    )


def _socket(state, *, capable=True, watch=()):
    ws = _FakeWS()
    state.register_ws(ws, owner=True)
    state.set_chunk_scope_capable(ws, capable)
    ws[SLOT_PATCH_WS_FLAG] = capable  # a dashboard tab declares both
    if capable:
        state.set_chunk_watch(ws, list(watch))
    return ws


async def _settle(state) -> None:
    pending = [t for t in list(state._background_tasks) if not t.done()]
    if pending:
        await asyncio.gather(*pending)


def _turn(state, slot: str) -> None:
    state.broadcast_ws("chat_message", {"slot": slot, "role": "assistant", "content": "x"})
    state.broadcast_ws("tool_call", {"slot": slot, "tool": "Shell", "tool_call_id": "t1"})
    state.broadcast_ws("chat_done", {"slot": slot})
    state.broadcast_ws_owners(
        "session_projection",
        {"session_id": "u", "slot": f"dashboard:{slot}", "name": "status", "value": {}},
    )


@pytest.mark.asyncio
class TestFrames:
    async def test_a_tab_that_never_showed_a_worker_gets_none_of_its_turn(self, tmp_path):
        state = _dash_state(tmp_path)
        quiet_workers.note_bound(state, WORKER)
        ws = _socket(state)
        _turn(state, WORKER)
        _turn(state, PERSON)
        await _settle(state)
        assert ws.types() == ["chat_message", "tool_status", "chat_done", "session_projection"]

    async def test_a_tab_that_showed_the_worker_gets_it_from_then_on(self, tmp_path):
        state = _dash_state(tmp_path)
        quiet_workers.note_bound(state, WORKER)
        state._slots[WORKER] = _ChatSlot(WORKER)
        ws = _socket(state)
        state.set_chunk_watch(ws, [WORKER])
        state.set_chunk_watch(ws, [])  # switched away: still a tab that has shown it
        _turn(state, WORKER)
        await _settle(state)
        assert ws.types() == ["chat_message", "tool_status", "chat_done", "session_projection"]

    async def test_a_socket_without_the_capability_gets_everything(self, tmp_path):
        state = _dash_state(tmp_path)
        quiet_workers.note_bound(state, WORKER)
        legacy = _socket(state, capable=False)
        _turn(state, WORKER)
        await _settle(state)
        assert legacy.types() == ["chat_message", "tool_call", "chat_done", "session_projection"]

    async def test_a_panel_that_scopes_streams_alone_still_hears_a_worker_finish(self, tmp_path):
        # The Crew Companion: chunk_scope.1, no slot_patch, an empty watch. It times a
        # turn from chat_status to chat_done, so a held chat_done reads as a failure.
        state = _dash_state(tmp_path)
        quiet_workers.note_bound(state, WORKER)
        panel = _socket(state)
        panel[SLOT_PATCH_WS_FLAG] = False
        state.broadcast_ws("chat_status", {"slot": WORKER, "text": "working"})
        state.broadcast_ws("chat_message", {"slot": WORKER, "role": "error", "content": "x"})
        state.broadcast_ws("chat_done", {"slot": WORKER})
        await _settle(state)
        assert panel.types() == ["chat_status", "chat_message", "chat_done"]

    async def test_a_socket_forgets_a_shown_chat_once_it_closed(self, tmp_path):
        from kiro_crew.dashboard.ws_quiet_scope import SEEN_WS_KEY

        state = _dash_state(tmp_path)
        ws = _socket(state)
        state._slots["chat-open"] = _ChatSlot("chat-open")
        for i in range(50):
            state.set_chunk_watch(ws, ["chat-open", f"chat-gone-{i}"])
        state.set_chunk_watch(ws, [])
        assert ws[SEEN_WS_KEY] == {"chat-open"}

    async def test_an_unopened_workers_ask_still_reaches_the_tab(self, tmp_path):
        # A crew member's approval always alerts the person.
        state = _dash_state(tmp_path)
        quiet_workers.note_bound(state, WORKER)
        ws = _socket(state)
        for role in ("permission", "elicitation"):
            state.broadcast_ws(
                "chat_message",
                {"slot": WORKER, "role": role, "content": "?", "meta": {"request_id": "r"}},
            )
        state.broadcast_ws(
            "chat_message",
            {"slot": WORKER, "role": "permission", "content": "?", "meta": {"resolved": "x"}},
        )
        state.broadcast_ws("approval_resolved", {"id": "r", "approved": True, "slot": WORKER})
        await _settle(state)
        assert ws.types() == ["chat_message", "chat_message", "approval_resolved"]

    async def test_a_capable_socket_holds_back_before_its_first_watch(self, tmp_path):
        # A tab that has not sent its first chunk_watch gets no worker turn.
        state = _dash_state(tmp_path)
        quiet_workers.note_bound(state, WORKER)
        ws = _FakeWS()
        ws[SLOT_PATCH_WS_FLAG] = True
        state.register_ws(ws, owner=True)
        state.set_chunk_scope_capable(ws, True)
        _turn(state, WORKER)
        await _settle(state)
        assert ws.types() == []
        ack = state.set_chunk_watch(ws, [WORKER])
        assert ack == {"slots": [WORKER], "catchup": []}
        _turn(state, WORKER)
        await _settle(state)
        assert ws.types() == ["chat_message", "tool_call", "chat_done", "session_projection"]


@pytest.mark.asyncio
async def test_the_startup_seed_reads_every_binding(tmp_path):
    state = _State(ConversationLog(base_dir=tmp_path / "s"))
    _bind(WORKER)
    _, state.consolidator = _consolidator(tmp_path)
    quiet_consolidation_fabric.install_worker_check(state.consolidator, None)  # type: ignore[arg-type]
    await quiet_workers.startup_seed({"state": state})
    await asyncio.gather(*list(state._background_tasks))
    assert state._work_bound_slots == {WORKER}
    assert state.consolidator._fabric_worker_check is quiet_workers.has_binding


def test_without_a_worker_check_no_session_is_a_worker(tmp_path):
    log, cons = _consolidator(tmp_path)
    quiet_consolidation_fabric.install_worker_check(cons, None)  # type: ignore[arg-type]
    _bind(WORKER)
    _rows(log, f"dashboard:{WORKER}")
    assert cons._count_rows(f"dashboard:{WORKER}", None)[:2] == (40, 40)


@pytest.mark.asyncio
async def test_the_noted_slots_do_not_outgrow_the_open_chats(tmp_path, monkeypatch):
    state = _State(ConversationLog(base_dir=tmp_path / "s"))
    monkeypatch.setattr(quiet_workers, "_MAX_OPENED", 3)
    for n in range(20):
        key = f"chat-{n}-w"
        state._slots = {key: _ChatSlot(key)}  # the one before it closed
        quiet_workers.note_bound(state, key)
        quiet_workers.note_person_opened(state, key)
    await asyncio.gather(*list(state._background_tasks))
    assert key in state._work_bound_slots and len(state._work_bound_slots) <= 3
    assert key in state._person_opened_slots and len(state._person_opened_slots) <= 3


def test_the_opened_chats_kept_are_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(quiet_workers, "_MAX_OPENED", 3)
    monkeypatch.setattr(quiet_consolidation_fabric, "_MAX_OPENED", 3)
    log, cons = _consolidator(tmp_path)
    state = _State(log)
    state.consolidator = cons
    for i in range(6):
        slot = _ChatSlot(f"chat-{i}")
        slot._turn_admission_reserved = True  # no summary now
        state._slots = {slot.key: slot}  # the earlier ones closed
        quiet_workers.note_person_opened(state, slot.key)
    assert len(state._person_opened_slots) <= 3 and "chat-5" in state._person_opened_slots
    opened = quiet_consolidation_fabric._opened(cons)
    assert len(opened) <= 3 and "dashboard:chat-5" in opened


def test_an_open_worker_stays_opened_however_many_chats_are_opened_after_it(tmp_path, monkeypatch):
    monkeypatch.setattr(quiet_workers, "_MAX_OPENED", 3)
    monkeypatch.setattr(quiet_consolidation_fabric, "_MAX_OPENED", 3)
    log, cons = _consolidator(tmp_path)
    state = _State(log)
    state.consolidator = cons
    for key in (WORKER, *(f"chat-{i}" for i in range(6))):
        slot = _ChatSlot(key)
        slot._turn_admission_reserved = True  # no summary now
        state._slots = {k: s for k, s in state._slots.items() if k == WORKER} | {key: slot}
        quiet_workers.note_person_opened(state, key)
    assert f"dashboard:{WORKER}" in quiet_consolidation_fabric._opened(cons)
    assert len(quiet_consolidation_fabric._opened(cons)) <= 3


@pytest.mark.asyncio
async def test_a_released_workers_key_is_an_ordinary_chats_again(tmp_path):
    from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric

    state = _State(None)
    fabric.note_bind(state, "bind", WORKER, False)
    assert await quiet_workers.unopened_worker(state, SimpleNamespace(key=WORKER)) is True
    fabric.note_bind(state, "release", WORKER, False)
    assert await quiet_workers.unopened_worker(state, SimpleNamespace(key=WORKER)) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("frames", "heard"),
    [
        (
            [
                ("chat_message", {"role": "mcp_oauth", "meta": {"card_owned": True}}),
                ("chat_message_update", {"meta": {"card_owned": True, "completed": True}}),
                ("chat_done", {}),
            ],
            ["chat_message", "chat_message_update"],
        ),
        (
            [("chat_message", {"role": "error", "content": "x"}), ("chat_done", {})] * 2
            + [("chat_done", {})],
            ["chat_message", "chat_done"] * 2,
        ),
        ([("chat_done", {"needs_input": True})], ["chat_done"]),
        (
            [
                ("chat_message", {"role": "error", "meta": {"kind": "transient_retry"}}),
                ("chat_message", {"role": "mcp_oauth", "meta": {}}),
                ("chat_done", {}),
            ],
            [],
        ),
    ],
    ids=["a-connections-sign-in", "a-failed-turn", "a-question", "a-retry"],
)
async def test_an_unopened_workers_alerts_reach_every_tab(tmp_path, frames, heard):
    state = _dash_state(tmp_path)
    quiet_workers.note_bound(state, WORKER)
    ws = _socket(state)
    for msg_type, data in frames:
        state.broadcast_ws(msg_type, {"slot": WORKER, **data})
    await _settle(state)
    assert ws.types() == heard
