"""Idle hibernation: a resumable KAS session leaves its process before its idle timeout.

Its conversation stays on disk and the next message loads it back, so the sweep
ends the resident copy early: a person's chat and an app's session after an hour (the
default idle timeout), background work sooner. The idle timeout still decides the
session's expiry: the consolidation runs once it has passed, unless the session came
back first. A session no later start can resume keeps the idle timeout.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.config import KiroCrewConfig
from kiro_crew.metrics.usage_attrs import (
    _CURRENT_TRIGGER,
    TRIGGER_APP,
    TRIGGER_CRON,
    TRIGGER_USER,
)
from kiro_crew.session import SessionManager
from kiro_crew.session_idle_clock import (
    AUTOMATED_HIBERNATE_AFTER_SECS,
    HIBERNATE_AFTER_SECS,
    PERSON_HIBERNATE_AFTER_SECS,
    SHARED_HIBERNATE_AFTER_SECS,
)
from kiro_crew.session_parts.policy import _STATELESS_PREFIXES, CONSOLIDATE_KEY

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")  # the fabric's own behaviour

KEY = "dashboard:chat-hibernate"
TIMEOUT = 10_000
#: What a worker nobody named a server for carries.
LEAN = ("kirocrew-core", "kirocrew-work")


def _factory(*, kas: bool = True, shared: bool = False, servers: tuple[str, ...] = LEAN):
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        provider = AsyncMock()
        provider._client._shared_runtime = shared
        provider._client.backend = ACP_BACKEND_KAS if kas else ACP_BACKEND_CLAUDE
        provider.context_usage_pct = lambda: 0.0
        provider.has_active_turn = lambda: False
        provider.memory_mode = "persistent"
        report = McpSessionReport()
        report.begin_session([])
        report.record_declared({"mcpServers": {n: {} for n in servers}})
        provider.mcp_session_report = lambda: report
        return provider

    return factory


def _manager(**kw) -> tuple[SessionManager, list[str]]:
    expired: list[str] = []
    manager = SessionManager(KiroCrewConfig(), provider_factory=_factory(**kw))
    manager.on_session_expire = expired.append
    return manager, expired


async def _turn(
    manager: SessionManager, trigger: str | None = TRIGGER_USER, key: str = KEY
) -> None:
    previous = _CURRENT_TRIGGER.get()
    _CURRENT_TRIGGER.set(trigger)
    try:
        await manager.get_or_create(key)
        manager.release(key)
    finally:
        _CURRENT_TRIGGER.set(previous)


async def _idle_for(manager: SessionManager, secs: float, key: str = KEY) -> None:
    async with manager._lock:
        manager._sessions[key].last_used = time.monotonic() - secs


def _left(manager: SessionManager, secs: float, *, automated: bool = False) -> None:
    """KEY's hibernated record, as if its last activity was *secs* ago."""
    from kiro_crew.session_hibernate import Hibernated

    manager._cleanup.state.hibernated[KEY] = Hibernated(time.monotonic() - secs, automated)


@pytest.mark.asyncio
async def test_an_idle_kas_session_hibernates_without_expiring():
    manager, expired = _manager()
    await _turn(manager)
    await _idle_for(manager, PERSON_HIBERNATE_AFTER_SECS + 60)
    await manager._expire_idle(TIMEOUT)
    assert KEY not in manager._sessions, "the resident copy stayed past the hibernation"
    assert expired == [], "hibernation ran the expiry early"
    assert KEY in manager._cleanup.state.hibernated
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_hibernated_session_expires_once_its_idle_timeout_passes():
    manager, expired = _manager()
    await _turn(manager)
    await _idle_for(manager, PERSON_HIBERNATE_AFTER_SECS + 60)
    await manager._expire_idle(TIMEOUT)
    # The timeout passes with the session still away.
    _left(manager, TIMEOUT + 1)
    await manager._expire_idle(TIMEOUT)
    assert expired == [KEY]
    assert KEY not in manager._cleanup.state.hibernated
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_shortened_idle_timeout_expires_a_session_already_away():
    manager, expired = _manager()
    await _turn(manager)
    await _idle_for(manager, PERSON_HIBERNATE_AFTER_SECS + 60)
    await manager._expire_idle(TIMEOUT)
    assert KEY in manager._cleanup.state.hibernated and expired == []
    await manager._expire_idle(PERSON_HIBERNATE_AFTER_SECS + 30)
    assert expired == [KEY] and KEY not in manager._cleanup.state.hibernated
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_session_on_its_way_back_does_not_expire(monkeypatch):
    """Its message was sent in time, and its start waits in a queue past the timeout."""
    from kiro_crew.session_hibernate import note_left_early, return_note

    manager, expired = _manager()
    waiting = [KEY]
    monkeypatch.setattr(manager, "turn_waiting", lambda key: key in waiting)
    _left(manager, TIMEOUT + 60)
    note_left_early(KEY)
    await manager._expire_idle(TIMEOUT)
    assert expired == [] and KEY in manager._cleanup.state.hibernated
    assert return_note(KEY, has_history=True)
    waiting.clear()  # its start failed: the expiry it is owed still comes
    await manager._expire_idle(TIMEOUT)
    assert expired == [KEY]
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_lengthened_idle_timeout_holds_the_expiry_of_a_session_already_away():
    manager, expired = _manager()
    _left(manager, TIMEOUT + 60)
    await manager._expire_idle(TIMEOUT * 2)
    assert expired == [] and KEY in manager._cleanup.state.hibernated
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_hibernated_automated_session_expires_by_the_automated_timeout():
    manager, expired = _manager()
    manager._cfg.session.automated_idle_timeout_secs = 600
    _left(manager, 700, automated=True)
    await manager._expire_idle(TIMEOUT)
    assert expired == [KEY]
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_session_that_came_back_is_on_its_own_clock_again():
    manager, expired = _manager()
    await _turn(manager)
    await _idle_for(manager, PERSON_HIBERNATE_AFTER_SECS + 60)
    await manager._expire_idle(TIMEOUT)
    await _turn(manager)  # the next message brings it back
    _left(manager, TIMEOUT + 1)
    await manager._expire_idle(TIMEOUT)
    assert KEY in manager._sessions and expired == []
    assert KEY not in manager._cleanup.state.hibernated
    await manager.close_all()


@pytest.mark.asyncio
async def test_an_automated_turn_hibernates_after_a_short_window():
    manager, _expired = _manager()
    await _turn(manager, TRIGGER_CRON)
    await _idle_for(manager, AUTOMATED_HIBERNATE_AFTER_SECS + 1)
    await manager._expire_idle(TIMEOUT)
    assert KEY not in manager._sessions
    await manager.close_all()


@pytest.mark.asyncio
async def test_an_automated_turn_whose_engine_still_works_is_not_closed():
    """The engine keeps working after a cron or worker turn (a background shell, a
    KAS workflow): its frames keep the session resident through the window."""
    manager, _expired = _manager()
    await _turn(manager, TRIGGER_CRON)
    await _idle_for(manager, 5)
    manager._sessions[KEY].provider.session_activity_at = time.monotonic()
    await manager._expire_idle(TIMEOUT)
    assert KEY in manager._sessions
    await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kw", [{"kas": False}, {"memory_mode": "incognito"}, {"memory_mode": "temporary"}]
)
async def test_only_a_resumable_kas_session_hibernates(kw):
    manager, _expired = _manager(kas=kw.get("kas", True))
    await _turn(manager)
    # The memory mode comes from the session's execution record, set at the start.
    manager._sessions[KEY].provider.memory_mode = kw.get("memory_mode", "persistent")
    await _idle_for(manager, PERSON_HIBERNATE_AFTER_SECS + 60)
    await manager._expire_idle(TIMEOUT)
    assert KEY in manager._sessions
    await manager.close_all()


async def _left_after(manager: SessionManager, key: str, secs: float) -> bool:
    """Whether a sweep at *secs* idle seconds ends *key*, and not one just before."""
    await _idle_for(manager, secs - 30, key)
    await manager._expire_idle(TIMEOUT)
    assert key in manager._sessions, f"{key} left before {secs} idle seconds"
    await _idle_for(manager, secs + 30, key)
    await manager._expire_idle(TIMEOUT)
    return key not in manager._sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("trigger", [TRIGGER_USER, None])
async def test_rf_row_40_a_persons_chat_stays_for_an_hour(shared, trigger):
    """Back after 40 to 60 minutes, a person meets a live session, as on main. A turn
    that declared no starter is not judged automated."""
    manager, expired = _manager(shared=shared)
    await _turn(manager, trigger)
    assert await _left_after(manager, KEY, PERSON_HIBERNATE_AFTER_SECS)
    assert expired == []
    await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("trigger", [TRIGGER_USER, TRIGGER_APP, None])
async def test_rf_row_36_an_apps_session_stays_for_an_hour(shared, trigger):
    """The app is its session's user, whether its turns declare the app or nobody."""
    key = "notes-app-1"
    manager, expired = _manager(shared=shared)
    await _turn(manager, trigger, key)
    manager._sessions[key].provider.owning_app = "notes-app"
    assert await _left_after(manager, key, PERSON_HIBERNATE_AFTER_SECS)
    assert expired == []
    await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [False, True])
async def test_with_the_default_timeout_a_persons_chat_ends_as_on_main(shared):
    """At the default idle timeout the end is the ordinary expiry, not a hibernation."""
    manager, expired = _manager(shared=shared)
    timeout = KiroCrewConfig().session.timeout_secs
    await _turn(manager)
    await _idle_for(manager, timeout - 30)
    await manager._expire_idle(timeout)
    assert KEY in manager._sessions
    await _idle_for(manager, timeout + 30)
    await manager._expire_idle(timeout)
    assert KEY not in manager._sessions and expired == [KEY]
    assert manager._cleanup.state.hibernated == {}
    await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trigger", "key", "own"),
    [
        (TRIGGER_CRON, KEY, AUTOMATED_HIBERNATE_AFTER_SECS),
        (None, "subagent:kept-1", HIBERNATE_AFTER_SECS),
    ],
)
@pytest.mark.parametrize("shared", [False, True])
async def test_background_sessions_leave_sooner(trigger, key, own, shared):
    """A worker's or a wake's session, and a sub-agent kept for ``spawn_continue`` (its
    runs declare no trigger). On a shared process it costs megabytes and leaving costs a
    close on the busy node thread, so there it stays until 30 idle minutes."""
    manager, expired = _manager(shared=shared)
    manager.mark_continuable("subagent:kept-1")
    await _turn(manager, trigger, key)
    assert await _left_after(manager, key, SHARED_HIBERNATE_AFTER_SECS if shared else own)
    assert expired == []
    await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", [TRIGGER_USER, TRIGGER_CRON, None])
@pytest.mark.parametrize(
    "key", [*(f"{prefix}x-1" for prefix in _STATELESS_PREFIXES), CONSOLIDATE_KEY]
)
async def test_a_key_no_start_resumes_keeps_the_idle_timeout(key, trigger):
    """A side chat, a reply thread, a cron run: the next start skips the resume, so an
    early end would lose what the session was told. ``channel:`` keys are never swept."""
    manager, expired = _manager()
    await _turn(manager, trigger, key)
    await _idle_for(manager, TIMEOUT - 60, key)
    await manager._expire_idle(TIMEOUT)
    assert key in manager._sessions, f"{key} left before its idle timeout"
    assert key not in manager._cleanup.state.hibernated
    await _idle_for(manager, TIMEOUT + 60, key)
    await manager._expire_idle(TIMEOUT)
    if not key.startswith("channel:"):
        assert key not in manager._sessions and expired == [key]
    await manager.close_all()


@pytest.mark.asyncio
async def test_an_unreadable_continuable_answer_keeps_the_session(monkeypatch):
    manager, expired = _manager()
    key = "subagent:kept-1"
    await _turn(manager, None, key)

    def unreadable(folded):
        raise OSError(folded)

    monkeypatch.setattr(manager, "_is_continuable_key", unreadable)
    await _idle_for(manager, SHARED_HIBERNATE_AFTER_SECS + 60, key)
    await manager._expire_idle(TIMEOUT)
    assert key in manager._sessions and expired == []
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_session_with_background_work_is_never_hibernated():
    """A backgrounded command keeps running after the turn; hibernating the
    session would close it. Its age past the hold does not matter here: only the
    ordinary idle timeout (and the hold) may end it, as without hibernation."""
    manager, expired = _manager()
    await _turn(manager)
    manager._sessions[KEY].provider.background_launch = lambda: (7200.0, "npm run dev")
    await _idle_for(manager, PERSON_HIBERNATE_AFTER_SECS + 60)
    await manager._expire_idle(TIMEOUT)
    assert KEY in manager._sessions, "hibernation ended a session that owns background work"
    assert KEY not in manager._cleanup.state.hibernated
    assert expired == []
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_session_with_an_armed_monitor_is_never_hibernated(monkeypatch):
    """A monitor armed from the chat's slot keeps its session resident."""
    from kiro_crew import autonudge

    class _Service:
        def get_by_slot(self, slot):
            return SimpleNamespace(active=True) if slot == KEY.split(":", 1)[1] else None

    monkeypatch.setattr(autonudge, "get_instance", lambda: _Service())
    manager, expired = _manager()
    await _turn(manager)
    await _idle_for(manager, PERSON_HIBERNATE_AFTER_SECS + 60)
    await manager._expire_idle(TIMEOUT)
    assert KEY in manager._sessions, "hibernation ended a session with an armed monitor"
    assert expired == []
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_finished_monitor_holds_no_session(monkeypatch):
    """A monitor that reached its budget stays listed with its result; it wakes nobody."""
    from kiro_crew import autonudge

    service = SimpleNamespace(get_by_slot=lambda slot: SimpleNamespace(active=False))
    monkeypatch.setattr(autonudge, "get_instance", lambda: service)
    manager, expired = _manager()
    await _turn(manager)
    await _idle_past_hibernation(manager)
    assert KEY not in manager._sessions and expired == []
    await manager.close_all()


@pytest.fixture
def _choices(tmp_path, monkeypatch):
    """Session Environments reachable, with a choices store of this test's own."""
    from kiro_crew import session_environment as se
    from kiro_crew.coder.session_launch import SessionEnvironmentChoices

    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setenv(se.DEVELOPER_FLAG, "1")
    return SessionEnvironmentChoices(se.choices_path())


async def _idle_past_hibernation(manager: SessionManager) -> None:
    await _idle_for(manager, PERSON_HIBERNATE_AFTER_SECS + 60)
    await manager._expire_idle(TIMEOUT)


@pytest.mark.asyncio
async def test_a_session_working_in_a_remote_workspace_is_never_hibernated(monkeypatch):
    """Its runtime holds the guest worker and every command the worker runs, and
    ending the runtime stops them. It keeps the ordinary idle timeout, as with the
    fabric off."""
    from kiro_crew import session_environment as se

    monkeypatch.setitem(se._remote_workspaces, KEY, ("rfbox", "/home/user/work"))
    manager, expired = _manager()
    await _turn(manager)
    await _idle_past_hibernation(manager)
    assert KEY in manager._sessions, "hibernation ended a session working in a remote workspace"
    assert KEY not in manager._cleanup.state.hibernated
    await _idle_for(manager, TIMEOUT + 60)
    await manager._expire_idle(TIMEOUT)
    assert KEY not in manager._sessions and expired == [KEY], "its idle timeout still ends it"
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_session_whose_choice_binds_a_remote_profile_is_never_hibernated(_choices):
    _choices.set(KEY, "rfbox")
    manager, expired = _manager()
    await _turn(manager)
    await _idle_past_hibernation(manager)
    assert KEY in manager._sessions, "hibernation ended a session bound to a remote profile"
    assert expired == [] and KEY not in manager._cleanup.state.hibernated
    await manager.close_all()


@pytest.mark.asyncio
async def test_an_unreadable_choice_of_a_bound_session_keeps_it_resident(_choices):
    _choices.set(KEY, "rfbox")
    _choices.path.write_text("{not json", encoding="utf-8")
    manager, _expired = _manager()
    await _turn(manager)
    await _idle_past_hibernation(manager)
    assert KEY in manager._sessions, "an unreadable binding counted as local"
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_local_session_beside_a_remote_one_still_hibernates(_choices):
    """Only the bound chat is held: a local chat on the same gateway, with Session
    Environments on and another chat bound, still leaves its process."""
    _choices.set("dashboard:chat-remote", "rfbox")
    _choices.set(KEY, None)
    manager, expired = _manager()
    await _turn(manager)
    await _idle_for(manager, PERSON_HIBERNATE_AFTER_SECS + 60)
    await manager._expire_idle(TIMEOUT)
    assert KEY not in manager._sessions and expired == []
    assert KEY in manager._cleanup.state.hibernated
    await manager.close_all()


@pytest.mark.asyncio
async def test_an_unreadable_store_still_hibernates_a_session_never_bound(_choices):
    """Only a session whose bound marker remains counts as bound when the choices
    store cannot be read; a session never bound is local and leaves its process."""
    _choices.set("dashboard:chat-remote", "rfbox")
    _choices.path.write_text("{not json", encoding="utf-8")
    manager, expired = _manager()
    await _turn(manager)
    await _idle_past_hibernation(manager)
    assert KEY not in manager._sessions and expired == []
    assert KEY in manager._cleanup.state.hibernated
    await manager.close_all()


def _count_store_reads(monkeypatch) -> list[str]:
    from kiro_crew.coder.session_launch import SessionEnvironmentChoices

    reads: list[str] = []
    read = SessionEnvironmentChoices._read

    def counted(self):
        reads.append(str(self.path))
        return read(self)

    monkeypatch.setattr(SessionEnvironmentChoices, "_read", counted)
    return reads


@pytest.mark.asyncio
async def test_the_sweep_reads_no_choices_store_for_a_session_never_bound(_choices, monkeypatch):
    """The bound marker answers for a session never bound (one stat): the sweep,
    synchronous on the loop under the session lock, reads and parses the store only
    for a session that was bound."""
    _choices.set("dashboard:chat-remote", "rfbox")
    reads = _count_store_reads(monkeypatch)
    manager, expired = _manager()
    await _turn(manager)
    await _idle_past_hibernation(manager)
    assert KEY in manager._cleanup.state.hibernated and expired == []
    assert reads == [], f"the sweep read the choices store {len(reads)} times for a local chat"
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_scan_asks_no_hold_of_a_session_inside_its_window(_choices, monkeypatch):
    """A session not idle past its hibernation limit is not idle past the ordinary
    timeout either, so the scan judges it without asking a hold: a sweep over many
    busy chats probes none of them."""
    from kiro_crew import session_hibernate

    asked: list[str] = []
    keeps = session_hibernate.keeps_resident

    def counted(cleanup, key, session):
        asked.append(key)
        return keeps(cleanup, key, session)

    monkeypatch.setattr(session_hibernate, "keeps_resident", counted)
    _choices.set("dashboard:chat-remote", "rfbox")
    manager, expired = _manager()
    keys = [f"dashboard:chat-busy-{i}" for i in range(8)]
    for key in keys:
        await manager.get_or_create(key)
        manager.release(key)
    await manager._expire_idle(TIMEOUT)
    assert set(keys) <= set(manager._sessions) and expired == []
    assert asked == [], f"the scan asked the holds of {len(asked)} chats inside their window"
    await manager.close_all()


@pytest.mark.asyncio
async def test_a_hold_answered_in_memory_reads_no_disk(_choices, monkeypatch):
    """An armed monitor answers from memory, so the sweep never asks the remote
    workspace hold, the one that stats or reads the choices store, of its chat."""
    from kiro_crew import autonudge, session_hibernate

    class _Service:
        def get_by_slot(self, slot):
            return SimpleNamespace(active=True) if slot == KEY.split(":", 1)[1] else None

    asked: list[str] = []
    monkeypatch.setattr(autonudge, "get_instance", lambda: _Service())
    monkeypatch.setattr(session_hibernate, "workspace_hold", lambda key: asked.append(key))
    _choices.set("dashboard:chat-remote", "rfbox")
    manager, expired = _manager()
    await _turn(manager)
    await _idle_past_hibernation(manager)
    assert KEY in manager._sessions and expired == []
    assert asked == [], "the sweep asked the disk-reading hold of a chat its monitor holds"
    await manager.close_all()


@pytest.mark.asyncio
async def test_the_holds_that_read_files_run_off_the_loop_with_no_lock_held(monkeypatch):
    """A slow data home stalls neither the loop nor the session registry."""
    import threading

    from kiro_crew import session_hibernate

    manager, expired = _manager()
    loop_thread = threading.get_ident()
    asked: list[tuple[str, bool, bool]] = []

    def slow(name):
        def ask(*args):
            asked.append((name, threading.get_ident() == loop_thread, manager._lock.locked()))
            return name == "resumable"

        return ask

    monkeypatch.setattr(session_hibernate, "resumable", slow("resumable"))
    monkeypatch.setattr(session_hibernate, "workspace_hold", slow("workspace"))
    await _turn(manager)
    await _idle_past_hibernation(manager)
    assert asked == [("resumable", False, False), ("workspace", False, False)]
    assert KEY not in manager._sessions and expired == []
    await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize(
    ("trigger", "key"),
    [(TRIGGER_CRON, KEY), (None, "subagent:kept-1"), (TRIGGER_USER, KEY)],
    ids=["worker", "kept-sub-agent", "person"],
)
async def test_rf_row_12_a_session_holding_a_server_that_may_keep_state_stays(trigger, key, shared):
    """Its open page or login would end with the session, and no load brings it back, so
    it idles for main's timeout. A lean one leaves early (``test_background_sessions_leave
    _sooner``)."""
    manager, expired = _manager(shared=shared, servers=(*LEAN, "puppeteer"))
    manager.mark_continuable("subagent:kept-1")
    await _turn(manager, trigger, key)
    await _idle_for(manager, TIMEOUT - 60, key)
    await manager._expire_idle(TIMEOUT)
    assert key in manager._sessions and manager._cleanup.state.hibernated == {}
    await _idle_for(manager, TIMEOUT + 60, key)
    await manager._expire_idle(TIMEOUT)
    assert key not in manager._sessions and expired == [key]
    await manager.close_all()


def _reported(**fields: object) -> SimpleNamespace:
    report = McpSessionReport(**fields)
    report.begin_session([{"name": n} for n in fields.get("configured", ())])
    return SimpleNamespace(provider=SimpleNamespace(mcp_session_report=lambda: report))


def test_rf_row_12_what_counts_as_a_server_that_may_keep_state():
    from kiro_crew.session_hibernate import holds_tool_state

    assert not holds_tool_state(_reported())
    lean = _reported(configured=LEAN)
    assert not holds_tool_state(lean)
    # A server the engine started from a config of its own is on no list Crew sent.
    lean.provider.mcp_session_report().record_event("mcp_server_initialized", "from-mcp-json")
    assert holds_tool_state(lean)
    assert holds_tool_state(_reported(configured=(*LEAN, "slack")))
    many = _reported(configured=LEAN)
    many.provider.mcp_session_report().declared_omitted = 1
    assert holds_tool_state(many)
    assert not holds_tool_state(
        SimpleNamespace(provider=SimpleNamespace(mcp_session_report=lambda: None))
    )


@pytest.mark.asyncio
async def test_rf_row_12_an_unreadable_report_keeps_the_session():
    manager, _expired = _manager()
    await _turn(manager, TRIGGER_CRON)

    def unreadable():
        raise RuntimeError("no client")

    manager._sessions[KEY].provider.mcp_session_report = unreadable
    await _idle_for(manager, AUTOMATED_HIBERNATE_AFTER_SECS + 1)
    await manager._expire_idle(TIMEOUT)
    assert KEY in manager._sessions
    await manager.close_all()


@pytest.mark.asyncio
async def test_rf_row_60_a_session_back_early_is_told_once():
    from kiro_crew.session_hibernate import return_note

    manager, _expired = _manager()
    await _turn(manager, TRIGGER_CRON)
    assert return_note(KEY, has_history=True) == ""
    await _idle_for(manager, AUTOMATED_HIBERNATE_AFTER_SECS + 1)
    await manager._expire_idle(TIMEOUT)
    await _turn(manager)
    # A sweep between the return and its first prompt does not lose the note.
    await manager._expire_idle(TIMEOUT)
    assert "tool processes were stopped" in return_note(KEY, has_history=True)
    assert return_note(KEY, has_history=True) == ""
    await manager.close_all()


@pytest.mark.asyncio
async def test_rf_row_60_nothing_is_said_past_mains_timeout_or_to_a_new_conversation():
    from kiro_crew.session_hibernate import return_note

    manager, expired = _manager()
    for past_main in (True, False):
        await _turn(manager, TRIGGER_CRON)
        await _idle_for(manager, AUTOMATED_HIBERNATE_AFTER_SECS + 1)
        await manager._expire_idle(TIMEOUT)
        if past_main:
            _left(manager, TIMEOUT + 1)
            await manager._expire_idle(TIMEOUT)
            assert expired == [KEY] and return_note(KEY, has_history=True) == ""
        else:
            assert return_note(KEY, has_history=False) == ""
            assert return_note(KEY, has_history=True) == ""
    await manager.close_all()


@pytest.mark.asyncio
async def test_rf_row_60_an_ordinary_expiry_and_a_declined_reset_say_nothing(monkeypatch):
    from kiro_crew.session_hibernate import return_note

    manager, _expired = _manager()
    await _turn(manager, TRIGGER_CRON)
    await _idle_for(manager, TIMEOUT + 60)
    await manager._expire_idle(TIMEOUT)
    assert KEY not in manager._sessions and return_note(KEY, has_history=True) == ""
    await _turn(manager, TRIGGER_CRON)
    await _idle_for(manager, AUTOMATED_HIBERNATE_AFTER_SECS + 1)
    with monkeypatch.context() as patched:
        patched.setattr(manager, "reset", AsyncMock(return_value=False))
        await manager._expire_idle(TIMEOUT)
    assert return_note(KEY, has_history=True) == ""
    await manager.close_all()


def test_rf_row_60_the_first_prompt_back_carries_the_note_once(monkeypatch, tmp_path):
    """A resumed session's first prompt says it; the next one, and a chat that never left,
    do not. Off, no prompt asks."""
    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory import MemoryStore
    from kiro_crew.session_hibernate import note_left_early
    from kiro_crew.skills import SkillsLoader

    builder = ContextBuilder(
        MemoryStore(tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )

    def prompt(**kw) -> str:
        return builder.build_message("go on", session_key=KEY, agent="kirocrew", **kw)[0]

    said = "tool processes were stopped"
    assert said not in prompt(is_new_session=True, resumed=True)
    note_left_early(KEY)
    assert said in prompt(is_new_session=True, resumed=True)
    assert said not in prompt(is_new_session=False)
    note_left_early(KEY)
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC")
    assert said not in prompt(is_new_session=True, resumed=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("held_by", ["", "remote workspace", "no resume", "another session"])
async def test_live_work_reads_the_disk_facts_off_the_loop(monkeypatch, held_by):
    """A chat leaving a shared engine inside its turn asks them too, on a thread, and what
    it judged must still be the session when they answer."""
    import threading

    from kiro_crew import session_hibernate

    manager, _expired = _manager()
    await _turn(manager)
    loop_thread, threads = threading.get_ident(), []

    def workspace(_key):
        threads.append(threading.get_ident())
        if held_by == "another session":
            manager._sessions[KEY] = SimpleNamespace(provider=manager._sessions[KEY].provider)
        return held_by == "remote workspace"

    monkeypatch.setattr(session_hibernate, "workspace_hold", workspace)
    monkeypatch.setattr(session_hibernate, "resumable", lambda *_a: held_by != "no resume")
    session = manager._sessions[KEY]
    assert await session_hibernate.holds_live_work(manager, KEY) is bool(held_by)
    assert threads and loop_thread not in threads
    manager._sessions[KEY] = session
    await manager.close_all()
